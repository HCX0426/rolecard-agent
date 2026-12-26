"""角色主动开口（features/reachout/ 包）的单元测试。

钉住四件事：两级授权（总闸 / 角色开关）、三层抑制（间隔 / 静默时段 / 未读堆积）、
生成必须过 guard（fail-closed：被拦不发）、调度一轮的落库与留痕。
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.config import Settings
from rolecard_agent.core.common.workspace import resolve_task_dir
from rolecard_agent.core.memory import add_item
from rolecard_agent.core.proactive.proactive_state import DEFAULT_AFFINITY_THRESHOLD, get_state
from rolecard_agent.core.watch import file_watch as fw
from rolecard_agent.features import reachout as svc
from rolecard_agent.features.reachout import ReachoutScheduler
from rolecard_agent.roles.models import RoleCard
from rolecard_agent.roles.service import RoleNotFound

_UTC = UTC


ME = DEFAULT_USER_ID  # 这台实例的主人在测试里的名字（M2b 之后每次读写都要说清为谁）


def _role(reachout_enabled: bool = True) -> RoleCard:
    return RoleCard(
        role_id="active",
        role_name="主动角色",
        system_prompt="你是通用助手。",
        reachout_enabled=reachout_enabled,
    )


def _settings(**kw: object) -> Settings:
    return Settings(reachout_interval_minutes=kw.pop("reachout_interval_minutes", 60), **kw)


def _now() -> tuple[datetime, datetime]:
    """间隔档用 CURRENT_TIMESTAMP（真实 UTC），now_utc 必须与之对得上；但 now_local 强制
    落到非静默时刻（本地 14:00）—— 否则 23:00–08:00 跑整套 tick/blocked 用例会误命中静默档
    而集体失败。要单独测静默行为的用例自带显式 quiet_local（见 _blocked_by_quiet_hours 等）。
    """
    real_utc = datetime.now(UTC)
    safe_local = (
        datetime.now().astimezone().replace(tzinfo=None, hour=14, minute=0, second=0, microsecond=0)
    )
    return real_utc, safe_local


def _seed_last(conn, role_id: str, minutes_ago: int) -> None:
    ts = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text, state, created_at) "
        "VALUES (?, ?, ?, 'read', ?)",
        (role_id, "x", "旧消息", ts),
    )
    conn.commit()


# ------------------------------------------------------------------ 抑制判定


def test_mark_read_transitions_state(conn) -> None:
    conn.execute("INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('a', 'x', '嗨')")
    conn.commit()
    rid = conn.execute("SELECT id FROM agent_reachout").fetchone()["id"]
    assert svc.mark_read(conn, int(rid), user_id=DEFAULT_USER_ID) is True  # unread → read
    # 已读再标 = **幂等成功**（收件箱列的是"未读+最近历史"，点已读条目是正常路径）。
    # 以前这里返回 False，与"记录不存在"混成一谈，用户看到的就是"主动消息不存在"的谎话。
    assert svc.mark_read(conn, int(rid), user_id=DEFAULT_USER_ID) is True
    assert svc.mark_read(conn, 999_999, user_id=DEFAULT_USER_ID) is False  # 真没有这条才是 False
    rows = conn.execute("SELECT state FROM agent_reachout").fetchall()
    assert rows[0]["state"] == "read"


def test_quiet_gate_is_none_when_all_clear(conn) -> None:
    utc, local = _now()
    assert svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why is None


def test_blocked_while_that_conversation_is_talking(conn) -> None:
    """用户正在那条主动会话里回话（她的图在跑）⇒ 这次不插话（审计 #12）。

    判据是"那条会话的写入锁正被持有"，不是"最后一条消息过了多久"：后者在她答完、
    用户还没回的间隙里也是 False，而那同样不该再冒一句。
    """
    from rolecard_agent.core.common.thread_locks import (
        release_thread,
        try_thread_write,
    )

    utc, local = _now()
    role = _role()
    tid = svc.proactive_thread_id(role.role_id, user_id=ME)
    assert try_thread_write(tid, timeout=0.0)
    try:
        reason = svc.quiet_gate(role, _settings(), conn, now_utc=utc, now_local=local).why
        assert reason and "正在对话" in reason
    finally:
        release_thread(tid)
    assert svc.quiet_gate(role, _settings(), conn, now_utc=utc, now_local=local).why is None


def test_blocked_by_interval(conn) -> None:
    _seed_last(conn, "active", minutes_ago=10)  # 间隔 60 分钟，10 分钟前刚开口
    utc, local = _now()
    reason = svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why
    # 数字带 ±12% 抖动，所以钉"报了分钟数 + 没有未读就不提退避"，不钉 60。
    assert reason is not None and "分钟" in reason
    assert "退避" not in reason


def _seed_lane_activity(conn, role_id: str, minutes_ago: float) -> None:
    """给那条角色的主动会话盖一个"最后一次**用户侧**活动"的时刻（毫秒精度，
    与生产写它的语句同格式：`touch_user_activity` 两列一起刷）。

    只推 updated_at 的形状（= 投递）由 `test_delivery_touch_alone_keeps_the_streak` 单独钉。
    """
    ts = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, updated_at, "
        "user_activity_at) "
        "VALUES (?, 'u1', ?, ?, ?) "
        "ON CONFLICT(thread_id) DO UPDATE SET updated_at = excluded.updated_at, "
        "user_activity_at = excluded.user_activity_at",
        (svc.proactive_thread_id(role_id, user_id=ME), role_id, ts, ts),
    )
    conn.commit()


def test_delivery_touch_alone_keeps_the_streak(conn) -> None:
    """投递只推 updated_at，**不许**抹掉退避计数（2026-10-30 引擎审计 #2 的回归钉）。

    旧实现拿 updated_at 当锚点：每投一条成功就把她自己那句话"晚一点"，
    streak 恒 0、指数退避在正常角色上永不生效 —— 最该退避的"她连发三条没人回"
    被完全豁免。锚点换成 user_activity_at 后：线建好（created_at 兜底）之后
    连投三条，三条都悬着。
    """
    lane = svc.proactive_thread_id("active", user_id=ME)  # 与 _seed_lane_activity 同形：id 按主人算
    old = (datetime.now(UTC) - timedelta(minutes=300)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, created_at, updated_at) "
        "VALUES (?, 'u1', 'active', ?, ?)",
        (lane, old, old),
    )
    conn.commit()
    for m in (200, 150, 100):
        ts = (datetime.now(UTC) - timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text, state, created_at, user_id)"
            " VALUES ('active', '主动角色', ?, 'unread', ?, ?)",
            (f"第 {m} 分的那句", ts, ME),
        )
    conn.commit()
    # 模拟投递成功对 updated_at 的副作用（deliver 里的 touch_thread）：锚点列不动。
    now_ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    conn.execute("UPDATE session_thread SET updated_at = ? WHERE thread_id = ?", (now_ts, lane))
    conn.commit()
    utc, local = _now()
    gate = svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local)
    assert gate.streak == 3, (
        f"三条悬着而 updated_at 刚被投递推走 —— streak={gate.streak}，"
        "锚点又用回 updated_at 了（审计 #2 的形状回来了）"
    )


def test_a_reply_just_given_also_counts_as_having_spoken(conn) -> None:
    """她刚在对话里回过一句（那条回复**不进 reachout 表**）⇒ 这一轮该等用户说话。

    用户 09-26 报的形状：13:52 她答完"累了就别硬撑…"，一分钟后又"主动"冒一句说起唱歌，
    而用户一个字都还没回 —— 原先的锚点只看 `agent_reachout`，那侧"上次开口"还是几小时前，
    间隔档于是形同虚设；素材那侧又把她刚说的当成分界，只能另找由头 ⇒ "不管刚才聊了什么"。
    """
    _seed_last(conn, "active", minutes_ago=300)  # 上次**主动**开口是 5 小时前（间隔 60 分钟，早过）
    _seed_lane_activity(conn, "active", minutes_ago=1)  # 但她在对话里刚回过话
    utc, local = _now()
    reason = svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why
    assert reason is not None and "说话" in reason


def test_stale_conversation_does_not_block_a_proactive_line(conn) -> None:
    """反面对照：会话最后一次活动是 5 小时前 ⇒ 这条闸不该拦她（否则主动开口就此消失）。"""
    _seed_lane_activity(conn, "active", minutes_ago=300)
    utc, local = _now()
    assert svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why is None


def test_blocked_by_quiet_hours(conn) -> None:
    utc = datetime(2026, 9, 18, 5, 0, tzinfo=_UTC)
    local = datetime(2026, 9, 18, 0, 30)  # 本地 00:30 = 静默时段
    reason = svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why
    assert reason is not None and "静默" in reason


# ---------------------------------------------------------------- S-8：静默的出口


def test_quiet_status_quotes_the_same_sentence_the_gate_uses(conn) -> None:
    """界面那句原因与闸门那句**必须同源**（同一个函数算出来的），并且给的时刻要说得通。

    这条断的是"两处的话迟早对不上"：分两段实现，就会有一句"不足 66 分钟"配一个 40 分钟后的
    时刻 —— 用户看一眼就再也不信这个界面，而那一格的全部意义就是让人信。
    """
    _seed_last(conn, "active", minutes_ago=10)
    utc, local = _now()
    st = _settings()
    row = svc.quiet_status([_role()], st, conn, now_utc=utc, now_local=local)[0]
    reason = svc.quiet_gate(_role(), st, conn, now_utc=utc, now_local=local).why
    assert reason is not None and row["why"] == reason
    minutes = int(re.search(r"不足 (\d+) 分钟", reason).group(1))
    nxt = datetime.fromisoformat(str(row["next_ok_at"])).astimezone(_UTC)
    left = (nxt - utc).total_seconds() / 60.0
    # 给的时刻必须与那句"不足 N 分钟"对得上（同源判据的另一半）
    assert 0 < left <= minutes + 1, f"还剩 {left:.1f} 分，说要等 {minutes} 分"


def test_quiet_status_says_ready_in_the_positive(conn) -> None:
    """没被挡住时 `why=None` = "她现在随时能开口"，界面要写成肯定句而不是空白。"""
    utc, local = _now()
    row = svc.quiet_status([_role()], _settings(), conn, now_utc=utc, now_local=local)[0]
    assert row["why"] is None and row["next_ok_at"] is None
    assert row["streak"] == 0 and row["unread"] == 0


def test_quiet_status_only_lists_roles_allowed_to_open(conn) -> None:
    """没开主动资格的角色**不该出现在这一格里** —— 出现就等于承诺"她本来会来找你"。"""
    utc, local = _now()
    rows = svc.quiet_status(
        [_role(reachout_enabled=False), _role()], _settings(), conn, now_utc=utc, now_local=local
    )
    assert [r["role_id"] for r in rows] == ["active"]


def test_quiet_hours_point_at_the_next_morning(conn) -> None:
    """静默时段那一格给的是**当地 08:00**（换算回 UTC），不是"不知道"。

    凌晨那一段（00:30）落到**当天** 08:00，夜里那一段（23:30）必须落到**明天** —— 拿
    "今天 08:00"当答案会给出一个已经过去的时刻，界面就成了"下一次大约 08:00"而那时她早该说话了。
    """
    cst = timezone(timedelta(hours=8))
    roles, st = [_role()], _settings()

    def at_local(local: datetime) -> dict[str, object]:
        return svc.quiet_status(roles, st, conn, now_utc=local.astimezone(UTC), now_local=local)[0]

    assert at_local(datetime(2026, 9, 17, 20, 30, tzinfo=cst))["why"] is None, "20:30 不该算静默"

    early = at_local(datetime(2026, 9, 18, 2, 30, tzinfo=cst))
    assert early["why"] is not None and "静默" in early["why"]
    morning = datetime.fromisoformat(str(early["next_ok_at"])).astimezone(cst)
    assert (morning.hour, morning.day) == (8, 18), morning

    late = at_local(datetime(2026, 9, 17, 23, 30, tzinfo=cst))
    assert late["why"] is not None and "静默" in late["why"]
    nxt = datetime.fromisoformat(str(late["next_ok_at"]))
    assert nxt.astimezone(cst).day == 18, f"23:30 之后要等到**明天**早上，给的是 {nxt}"
    assert nxt > datetime(2026, 9, 17, 15, 30, tzinfo=_UTC), "给出的时刻必须在现在之后"


def test_scheduler_reports_a_quiet_reason_once_per_change(conn) -> None:
    """留痕只在**原因变了的那一跳**：每 tick 一条会把轨迹刷满，而重复的同一句不带新信息。"""
    tracer = _Tracer()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="不该发")),
        conn=conn,
        tracer=tracer,  # type: ignore[arg-type]
    )
    _seed_last(conn, "active", minutes_ago=5)  # 刚说过话 ⇒ 间隔档拦住
    utc, local = _now()
    for _ in range(3):
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
    quiet = [e for e in tracer.events if getattr(e, "event", "") == "reachout_quiet"]
    assert len(quiet) == 1, "同一句原因只该报一次"
    assert "距上次说话不足" in str(quiet[0].detail["why"])
    # 原因换了（这次是"随时能开口"）要另报一条 ready，别让人以为它还在静默
    conn.execute("DELETE FROM agent_reachout")
    conn.commit()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert [getattr(e, "event", "") for e in tracer.events].count("reachout_ready") == 1


def test_blocked_by_unread_backlog(conn) -> None:
    for i in range(svc.MAX_UNREAD_PER_ROLE):
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('active', 'x', ?)",
            (f"未读 {i}",),
        )
    conn.commit()
    utc, local = _now()
    # interval=0 先放行间隔层，单独验证未读堆积这一层
    reason = svc.quiet_gate(
        _role(),
        _settings(reachout_interval_minutes=0),
        conn,
        now_utc=utc,
        now_local=local,
    ).why
    assert reason is not None and "未读" in reason


# ------------------------------------------------------------------ 生成（guard 纪律）


class _FakeModel:
    def __init__(self, reply: AIMessage) -> None:
        self._reply = reply
        self.prompt: list | None = None

    def invoke(self, prompt: list, **kwargs: object) -> AIMessage:
        self.prompt = prompt
        return self._reply


def test_generate_returns_text_and_uses_persona_memory(conn) -> None:
    role = _role()
    model = _FakeModel(AIMessage(content="你今天还好吗？"))
    draft = svc.generate_reachout_text(role, model, _settings(), conn)
    assert draft.text == "你今天还好吗？" and draft.why == ""
    joined = "".join(str(m.content) for m in model.prompt or [])
    assert role.system_prompt in joined  # 人设进系统提示词


def test_generate_drops_guarded_output(conn) -> None:
    """guard fail-closed：被拦下的输出**不发**（而不是过滤后发），且原因为 `guard`。"""
    role = _role()
    model = _FakeModel(AIMessage(content="我建议你服用阿莫西林，一次两粒。"))
    draft = svc.generate_reachout_text(role, model, _settings(), conn)
    assert draft.text is None and draft.why == "guard"


def test_generate_ignores_empty_reply(conn) -> None:
    """空正文的原因必须是 `empty_output`，不能和"被 guard 拦下"混成同一个 None。

    真机实测过这条通路：qwen3-vl 会把整段 token 预算花在思考上、`done_reason=length`
    而正文为空（同一条 prompt 三次里两次如此）。混进 guard 那一类，就永远没人去修它。
    """
    model = _FakeModel(AIMessage(content="   "))
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn)
    assert draft.text is None and draft.why == "empty_output"


# ----------------------------------------------------- 开口上下文：去重与"别指着空记忆说事"


def _prompt_text(model: _FakeModel) -> str:
    return "".join(str(m.content) for m in model.prompt or [])


def test_reachout_prompt_shows_what_it_already_said(conn) -> None:
    """E1 去重：该角色最近说过的原文要进 prompt，并明令别重复。

    没有这一层时每次开口都是"从零现编"—— 实测同一天连发四条"花海/阳光/亮晶晶"，
    症状不是模型差，是上下文里压根没有"我刚说过这些"。
    """
    role = _role()
    for text in ("今天花海真漂亮", "阳光正好呢"):
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text, state) VALUES (?, ?, ?, 'read')",
            (role.role_id, role.role_name, text),
        )
    conn.commit()
    model = _FakeModel(AIMessage(content="新的一条"))
    svc.generate_reachout_text(role, model, _settings(), conn, role_id=role.role_id)
    joined = _prompt_text(model)
    assert "今天花海真漂亮" in joined and "阳光正好呢" in joined
    assert "别重复" in joined


def test_recent_context_is_isolated_per_role(conn) -> None:
    """per-role 铁律在这里同样成立：别人的主动历史不能变成"我说过的话"。"""
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text) "
        "VALUES ('other', '别人', '那是别人说的')"
    )
    conn.commit()
    model = _FakeModel(AIMessage(content="嗨"))
    svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    assert "那是别人说的" not in _prompt_text(model)


def test_open_topics_reach_every_tier_not_only_the_fifth(conn) -> None:
    """「未收尾话题」是**素材**，不该只在一个由头那一档才读得到。

    09-30 的生产读数：`role_proactive_state.open_threads_at` 至今是 NULL（那发扫描从没起跑），
    因为它挂在整条链最弱那一档（timer）之下，而 9/9 次通过闸门的开口都落在 affection ——
    于是哪怕手里有"你说到一半"的清单，affection 开口时也被整份丢掉。
    """
    role = _role()
    model = _FakeModel(AIMessage(content="对了，你下周体检，结果出来记得跟我说。"))
    svc.generate_reachout_text(
        role,
        model,
        _settings(),
        conn,
        role_id=role.role_id,
        mode="general",
        open_topics=["下周要体检，结果出来跟你说"],
    )
    joined = _prompt_text(model)
    assert "下周要体检，结果出来跟你说" in joined
    assert "别硬接" in joined, "给了素材就得给退路：接不上不如不接（硬找话头比不找更假）"


def test_exclusive_tiers_do_not_get_a_second_thread(conn) -> None:
    """recall / file_event 两档的指令是"只说这一件"，再塞第二个话头就是让一条消息干两件事。"""
    role = _role()
    model = _FakeModel(AIMessage(content="你放的那份报告我看了。"))
    svc.generate_reachout_text(
        role,
        model,
        _settings(),
        conn,
        role_id=role.role_id,
        mode="file_event",
        file_list="体检报告.pdf",
        open_topics=["下周要体检，结果出来跟你说"],
    )
    joined = _prompt_text(model)
    assert "体检报告.pdf" in joined
    assert "下周要体检" not in joined


def test_affection_tier_tick_carries_cached_open_topics(conn) -> None:
    """走真调度那一遍：由头**仍然是 affection**（这条改的是素材，不是档位），但提示词里
    要带着上一轮扫出来的清单 —— 档位取舍要等样本，这里钉的是"别再丢掉算过的东西"。
    """
    role = _role()
    utc, local = _now()
    svc.save_open_threads(conn, role.role_id, ["下周要体检，结果出来跟你说"], user_id=ME, now=utc)
    conn.execute(
        "UPDATE role_proactive_state SET affinity = ? WHERE role_id = ?",
        (DEFAULT_AFFINITY_THRESHOLD + 1.0, role.role_id),
    )
    conn.commit()
    model = _FakeModel(AIMessage(content="你下周体检的事，我一直记着。"))
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([role]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert "下周要体检，结果出来跟你说" in _prompt_text(model)
    row = conn.execute("SELECT fired_by FROM agent_reachout ORDER BY id DESC LIMIT 1").fetchone()
    assert row["fired_by"] == "affection", row["fired_by"]


def test_empty_memory_does_not_claim_long_term_memory(conn) -> None:
    """E3：记忆槽为空时，指令不再写"结合关于用户的长期记忆"（指着空槽说话=假契约）。"""
    model = _FakeModel(AIMessage(content="嗨"))
    svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    assert "长期记忆" not in _prompt_text(model)


def test_memory_present_restores_the_memory_clause(conn) -> None:
    role = _role()
    add_item(conn, user_id=ME, bucket=role.role_id, text="用户喜欢猫")
    model = _FakeModel(AIMessage(content="嗨"))
    svc.generate_reachout_text(role, model, _settings(), conn, role_id=role.role_id)
    joined = _prompt_text(model)
    assert "长期记忆" in joined and "用户喜欢猫" in joined


def test_recall_mode_without_memory_refuses_to_fake_the_past(conn) -> None:
    """recall 档在没记忆时必须换成"不假装记得往事"的指令。

    它的字面意思就是"提起一件之前答应过的事"，而素材只有一坨（可能为空的）记忆 ——
    对着空记忆说这句话，是在**要求模型捏造**（"角色只负责解读不捏造"，
    见 `docs/架构总览.md` §5 第 4 条）。
    """
    model = _FakeModel(AIMessage(content="嗨"))
    svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active", mode="recall")
    joined = _prompt_text(model)
    assert "不要假装记得" in joined
    assert "之前聊过或答应的事" not in joined


def test_generate_handles_block_shaped_reply(conn) -> None:
    """P1-8 回归：分块形态的回复不能变成 Python repr 冒给用户。

    多模态/流式模型的 `content` 常是块列表。旧实现 `str(getattr(reply, "content", ""))`
    于是把 `[{'type': 'text', 'text': '…'}]` 这一串送进 guard、再送进用户收件箱 ——
    guard 认不出这是承诺性话术（该拦的拦不住），用户看到的是一坨数据结构。
    """
    model = _FakeModel(AIMessage(content=[{"type": "text", "text": "今天过得怎么样？"}]))
    text = svc.generate_reachout_text(_role(), model, _settings(), conn).text
    assert text == "今天过得怎么样？"
    assert "type" not in (text or "") and "[" not in (text or "")


# ------------------------------------------------------------------ 调度一轮


class _Roles:
    def __init__(self, roles: list[RoleCard]) -> None:
        self._roles = roles

    def scoped(self, user_id: str) -> _Roles:
        """调度器会问"替哪个主人挑人开口"（§4.1 的实例级身份）。桩不区分主人。"""
        return self

    def list_roles(self) -> list[RoleCard]:
        return self._roles

    def get(self, role_id: str) -> RoleCard:
        """补投要按 role_id 取回卡（`R26-40` ②）。与真服务同一份合同：找不到就抛。

        桩必须跟着真签名走 —— 少一个方法在这里会表现成"补投静默不发生"，
        而那种症状没人会往"测试桩缺方法"上想。
        """
        for role in self._roles:
            if role.role_id == role_id:
                return role
        raise RoleNotFound(role_id)


def _scheduler(conn, roles: list[RoleCard], model) -> ReachoutScheduler:
    return ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles(roles),  # type: ignore[arg-type]
        model_resolver=lambda _name: model,
        conn=conn,
        tracer=_Tracer(),
    )


class _Tracer:
    def __init__(self) -> None:
        self.events: list[object] = []

    def emit(self, event: object) -> None:
        self.events.append(event)


def test_tick_once_enables_role_and_respects_fields(conn) -> None:
    model = _FakeModel(AIMessage(content="嗨"))
    scheduler = _scheduler(conn, [_role(reachout_enabled=True)], model)
    utc, local = _now()
    made = scheduler.tick_once(now_utc=utc, now_local=local)
    assert made == 1
    rows = conn.execute("SELECT role_id, state FROM agent_reachout").fetchall()
    assert rows[0]["role_id"] == "active"
    assert rows[0]["state"] == "unread"  # 新开口默认未读（红点来源）


def test_tick_once_respects_master_switch(conn) -> None:
    off = _settings(reachout_enabled=False)
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: off,
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="不该发")),
        conn=conn,
        tracer=_Tracer(),
    )
    assert scheduler.tick_once() == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM agent_reachout").fetchone()["n"] == 0


def test_tick_once_skips_roles_without_permission(conn) -> None:
    model = _FakeModel(AIMessage(content="嗨"))
    scheduler = _scheduler(conn, [_role(reachout_enabled=False)], model)
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM agent_reachout").fetchone()["n"] == 0


def test_an_empty_generation_leaves_a_trace_saying_why(conn) -> None:
    """空正文不能"静悄悄地少说一句" —— 必须留痕，且原因与 guard 拦下分得开。

    真机实测：qwen3-vl 会把整段 token 预算花在思考上、`done_reason=length` 而正文为空
    （同一条 prompt 三次里两次如此）。改造前 `generate_reachout_text` 对此返回裸 None，
    调度器 `continue`，轨迹里**什么也没有** —— 于是"她最近不找我了"这个症状没有任何地方
    能看出是模型坏了还是护栏在正常工作。
    """
    tracer = _Tracer()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role(reachout_enabled=True)]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="   ")),
        conn=conn,
        tracer=tracer,
    )
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
    skipped = [e for e in tracer.events if getattr(e, "event", "") == "reachout_skipped"]
    assert len(skipped) == 1
    assert skipped[0].detail["why"] == "empty_output"


# --------------------------------------------------------------- 主动会话（回得来的那条路）


def test_tick_delivers_into_the_proactive_thread(conn) -> None:
    """主动开口除了进收件箱，还要投进"该角色的主动会话"—— 否则用户回不了话。"""
    seen: list[tuple[str, str]] = []

    # 生产里调度器替**本机主人**开口（这台实例默认 = local-user），而 conftest 的 `conn`
    # 只种了 'u1' —— 主动线程的归属要按主人写，主人不在 app_user 里就是外键当场失败。
    # 这里补齐演示身份（与核心库 `ensure_identity_row` 同一份），否则"投递建会话行"
    # 这一半永远测不到（B2 之后线程 id 带身份，假投递必须用真的主人）。
    conn.execute(
        "INSERT INTO tenant (tenant_id, display_name) VALUES ('local', '本机') "
        "ON CONFLICT(tenant_id) DO NOTHING"
    )
    conn.execute(
        "INSERT INTO app_user (user_id, tenant_id, display_name) VALUES (?, 'local', '本机主人') "
        "ON CONFLICT(user_id) DO NOTHING",
        (ME,),
    )
    conn.commit()

    def _deliver(role: RoleCard, text: str) -> str:
        seen.append((role.role_id, text))
        # 真实投递（bootstrap.deliver_proactive）会顺手建会话行；这里照同一份合同建。
        tid = svc.proactive_thread_id(role.role_id, user_id=ME)
        conn.execute(
            "INSERT INTO session_thread (thread_id, user_id, current_role_id, title)"
            " VALUES (?, ?, ?, ?)",
            (tid, ME, role.role_id, svc.proactive_thread_title(role.role_name)),
        )
        conn.commit()
        return tid

    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="今天腰还酸吗")),
        conn=conn,
        tracer=_Tracer(),
        deliver=_deliver,
    )
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert seen == [("active", "今天腰还酸吗")]

    items = svc.list_reachouts(conn, user_id=DEFAULT_USER_ID)["items"]
    assert items[0]["thread_id"] == svc.proactive_thread_id("active", user_id=ME)


def test_tick_persists_the_repeat_score_of_what_was_said(conn) -> None:
    """复读分跟消息一起落库（N4 ①）：分布要跨启动攒，落不到行里就永远只活在当次日志。"""
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="今天腰还酸吗")),
        conn=conn,
        tracer=_Tracer(),
    )
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    row = conn.execute("SELECT repeat_score FROM agent_reachout").fetchone()
    score = row["repeat_score"] if row is not None else None
    assert score is not None, "主动开口没落复读分 —— ⑥ 分布永远攒不出样本"
    assert 0.0 <= float(score) <= 1.0


def test_old_messages_without_a_thread_are_not_links(conn) -> None:
    """跳转目标只在会话**真的存在**时给出。

    这个功能上线之前落库的主动消息没有对应的线程，前端若照着 id 跳，用户看到的是一句
    "加载历史失败" —— 宁可退回到"只能标记已读"。
    """
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('old', '旧角色', '很久以前')"
    )
    conn.commit()
    assert svc.list_reachouts(conn, user_id=DEFAULT_USER_ID)["items"][0]["thread_id"] is None


def test_deliver_failure_keeps_the_inbox_message_and_is_traced(conn) -> None:
    """投递炸了不能把消息一起吞掉：用户仍看得见那条，只是暂时点不进会话（要留痕）。"""

    def _boom(_role: RoleCard, _text: str) -> str:
        raise RuntimeError("checkpoint busy")

    tracer = _Tracer()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="嗨")),
        conn=conn,
        tracer=tracer,
        deliver=_boom,
    )
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert conn.execute("SELECT COUNT(*) AS n FROM agent_reachout").fetchone()["n"] == 1
    events = [getattr(e, "event", "") for e in tracer.events]
    assert "reachout_deliver_failed" in events


def test_a_message_that_missed_the_thread_is_delivered_on_a_later_tick(conn) -> None:
    """投递失败**不是丢了**：下一 tick 补上，并把 `delivered_at` 写上（`R26-40` ②）。

    真实成因是"那条会话正在对话中"（一轮可能跑几十秒到几分钟，本地模型更久），此时
    `deliver_proactive` 拿不到写锁就放弃 —— 而收件箱那一行**已经先落了**。没有补投，
    气泡里有这句、点进会话却没有，用户读到的是"她说的话我找不到了"。
    从前那句"调度器下一轮还会再问"是错的：下一轮是**重新生成一句新话**，这句就此失踪。
    """
    busy = {"value": True}
    tries: list[str] = []

    def _deliver(role: RoleCard, text: str) -> str | None:
        """只回答"投进去了没有"：真实落库由 `deliver_proactive` 负责（上面那条用例验它），
        这条验的是**调度器**在第一次没投成之后会不会再试一次。"""
        tries.append(text)
        if busy["value"]:
            return None  # 那条会话正在对话中
        return svc.proactive_thread_id(role.role_id, user_id=ME)

    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="今天腰还酸吗")),
        conn=conn,
        tracer=_Tracer(),
        deliver=_deliver,
    )
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    missed = conn.execute("SELECT delivered_at FROM agent_reachout").fetchone()["delivered_at"]
    assert missed is None, "没投进去就不该写 delivered_at —— 那正是补投要认的欠账"

    busy["value"] = False
    # 同一时刻再 tick：上一句刚把间隔锚点推过，闸门会拦住新开口，所以这一轮**只**做补投。
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
    assert tries == ["今天腰还酸吗", "今天腰还酸吗"], "补投要投原来那句，不是让它再生成一句"
    late = conn.execute("SELECT delivered_at FROM agent_reachout").fetchone()["delivered_at"]
    assert late is not None, "补投没发生 —— 那句话就永久停在收件箱里了"


def test_only_recent_and_undismissed_rows_are_worth_redelivering(conn) -> None:
    """补投的三条限定各挡一类骚扰：太旧的、划掉的，都不补（`R26-40` ②）。

    "看过（read）"**不在**排除项里 —— 读过不等于那句话进了会话，而那正是用户点进去
    发现"她说的没有"的那一族。划掉（dismissed）才是"他不想看"。
    """
    recent = (datetime.now(UTC) - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
    stale = (datetime.now(UTC) - timedelta(minutes=90)).strftime("%Y-%m-%d %H:%M:%S")

    def _add(text: str, when: str, state: str) -> None:
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text, state, created_at)"
            " VALUES ('active', 'x', ?, ?, ?)",
            (text, state, when),
        )

    _add("欠着的一句", recent, "unread")
    _add("看过但没回", recent, "read")
    _add("划掉的一句", recent, "dismissed")
    _add("太久以前", stale, "unread")
    conn.commit()

    rows = svc.undelivered_reachouts(conn, user_id=ME, within_minutes=30, limit=10)
    assert [r["text"] for r in rows] == ["欠着的一句", "看过但没回"]

    svc.mark_delivered(conn, int(rows[0]["id"]))
    left = svc.undelivered_reachouts(conn, user_id=ME, within_minutes=30, limit=10)
    assert [r["text"] for r in left] == ["看过但没回"], "写过 delivered_at 的不该再出现"


def test_without_a_deliverer_the_inbox_still_works(conn) -> None:
    """没接投递接缝（纯内核装配 / 单测）时主动消息照发 —— 两级是可选叠加，不是前置条件。"""
    scheduler = _scheduler(conn, [_role()], _FakeModel(AIMessage(content="嗨")))
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1


def test_mark_role_read_clears_the_whole_bundle(conn) -> None:
    """跳进主动会话 = 那一摞都算读过：一次标完，别留"半已读"骗红点数字。"""
    for text in ("一", "二"):
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('a', 'x', ?)", (text,)
        )
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('b', 'y', '别人的')"
    )
    conn.commit()

    assert svc.mark_role_read(conn, "a", user_id=DEFAULT_USER_ID) == 2
    assert svc.list_reachouts(conn, user_id=DEFAULT_USER_ID)["unread"] == 1  # 别的角色不受影响
    assert svc.mark_role_read(conn, "a", user_id=DEFAULT_USER_ID) == 0  # 再标一次没有变化


def test_tick_once_continues_after_role_failure(conn) -> None:
    """一个角色（生成抛错）不阻塞其它角色，且错误留痕。"""
    roles = [_role(), RoleCard(**{**_role().model_dump(), "role_id": "second"})]

    class _Pick:
        def __init__(self) -> None:
            self.n = 0

        def __call__(self, _name: str | None) -> object:
            self.n += 1
            if self.n == 1:
                raise RuntimeError("模型挂了")
            return _FakeModel(AIMessage(content="我还在"))

    pick = _Pick()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles(roles),  # type: ignore[arg-type]
        model_resolver=pick,
        conn=conn,
        tracer=_Tracer(),
    )
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert conn.execute("SELECT COUNT(*) AS n FROM agent_reachout").fetchone()["n"] == 1


# ------------------------------------------------- 关系驱动触发源（架构总览 §5）


def _now_local() -> datetime:
    return datetime.now(UTC).astimezone()


def _seed_state(conn, role_id: str, affinity: float = 0.0) -> None:
    conn.execute(
        "INSERT INTO role_proactive_state "
        "(user_id, role_id, affinity, last_interaction_utc) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(user_id, role_id) DO UPDATE SET affinity = excluded.affinity",
        (DEFAULT_USER_ID, role_id, affinity, datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()


def test_trigger_affection_fires_at_threshold(conn) -> None:
    _seed_state(conn, "active", DEFAULT_AFFINITY_THRESHOLD)
    state = get_state(conn, "active", user_id=ME)
    utc, _ = _now()
    got = svc.trigger_affection(_role(), state, _settings(), now_utc=utc)
    assert got == "affection"


def test_trigger_affection_silent_when_low(conn) -> None:
    state = get_state(conn, "active", user_id=ME)  # affinity 0
    utc, _ = _now()
    got = svc.trigger_affection(_role(), state, _settings(), now_utc=utc)
    assert got is None


def test_proactive_state_is_scoped_per_person(conn) -> None:
    """状态主键 (user_id, role_id)：两个身份可以各存一份状态，谁也看不见谁的。

    角色卡今天主键仍是全局唯一的 role_id，所以这份"同名卡"只能直接写库构造 —— 这正是
    role_card 主键改成 (user_id, role_id) 那天会自然出现的形状（B2 就是为它换的表）。
    三个断言：各读各的、A 写不影响 B、proactive_thread_id 也带身份。
    """
    from rolecard_agent.core.proactive.proactive_state import (
        record_interaction,
        save_state,
    )

    other = "u1"
    a = get_state(conn, "she", user_id=ME)
    b = get_state(conn, "she", user_id=other)
    assert a.affinity == 0.0 and b.affinity == 0.0
    a.affinity = 2.5
    save_state(conn, a, user_id=ME)
    record_interaction(conn, "she", user_id=other, now=datetime.now(UTC))
    assert get_state(conn, "she", user_id=ME).affinity == 2.5, "B 的一次交互改到 A 的状态了"
    assert get_state(conn, "she", user_id=other).affinity == 0.2
    # 线程 id 带身份：同一个角色，两个人的主动会话不是同一条。
    assert svc.proactive_thread_id("she", user_id=ME) != svc.proactive_thread_id(
        "she", user_id=other
    )


def test_trigger_time_pattern_fires_on_modal_hour(conn) -> None:
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    for _ in range(3):
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text, created_at) "
            "VALUES ('active','x','hi',?)",
            (ts,),
        )
    conn.commit()
    # 历史记录的本地小时 == 当前本地小时 → 众数即当前小时，样本足够。
    got = svc.trigger_time_pattern(_role(), conn, user_id=DEFAULT_USER_ID, now_local=_now_local())
    assert got == "time_pattern"


def test_trigger_time_pattern_silent_without_history(conn) -> None:
    got = svc.trigger_time_pattern(_role(), conn, user_id=DEFAULT_USER_ID, now_local=_now_local())
    assert got is None


def test_trigger_recall_fires_when_role_memory_present(conn) -> None:
    add_item(conn, user_id=ME, bucket="active", text="用户上周说想学吉他。")
    got = svc.trigger_recall(_role(), conn, user_id=ME, now_local=_now_local())
    assert got == "recall"


def test_trigger_recall_silent_without_memory(conn) -> None:
    got = svc.trigger_recall(_role(), conn, user_id=ME, now_local=_now_local())
    assert got is None


def test_trigger_recall_respects_role_toggle(conn) -> None:
    """回忆触发受 per-role 开关闸门：关掉后即使有专属记忆也不触发。"""
    add_item(conn, user_id=ME, bucket="active", text="用户上周说想学吉他。")
    role = RoleCard(**{**_role().model_dump(), "recall_enabled": False})
    assert svc.trigger_recall(role, conn, user_id=ME, now_local=_now_local()) is None
    # 开关开着则照常触发（对照）
    assert svc.trigger_recall(_role(), conn, user_id=ME, now_local=_now_local()) == "recall"


def test_trigger_time_pattern_respects_role_toggle(conn) -> None:
    """时段规律触发受 per-role 开关闸门：关掉后即使众数命中当前小时也不触发。"""
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    for _ in range(3):
        conn.execute(
            "INSERT INTO agent_reachout (role_id, role_name, text, created_at) "
            "VALUES ('active','x','hi',?)",
            (ts,),
        )
    conn.commit()
    role = RoleCard(**{**_role().model_dump(), "time_pattern_enabled": False})
    assert (
        svc.trigger_time_pattern(role, conn, user_id=DEFAULT_USER_ID, now_local=_now_local())
        is None
    )
    assert (
        svc.trigger_time_pattern(_role(), conn, user_id=DEFAULT_USER_ID, now_local=_now_local())
        == "time_pattern"
    )


def test_tick_once_runs_affection_trigger_and_bumps_affinity(conn) -> None:
    _seed_state(conn, "active", DEFAULT_AFFINITY_THRESHOLD)
    model = _FakeModel(AIMessage(content="嗨，想你啦"))
    scheduler = _scheduler(conn, [_role()], model)
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    state = get_state(conn, "active", user_id=ME)
    assert state.affinity > DEFAULT_AFFINITY_THRESHOLD  # 开口后关系数值 +增量


def test_generate_recall_mode_uses_role_memory(conn) -> None:
    """回忆触发的生成必须读该角色的专属记忆（per-role 隔离），而不是全局记忆。"""
    add_item(conn, user_id=ME, bucket="active", text="专属记忆：他养了只猫。")
    role = _role()
    model = _FakeModel(AIMessage(content="我记得你养了猫。"))
    text = svc.generate_reachout_text(
        role, model, _settings(), conn, role_id="active", mode="recall"
    ).text
    assert text == "我记得你养了猫。"
    joined = "".join(str(m.content) for m in model.prompt or [])
    assert "他养了只猫" in joined  # 角色专属记忆进提示词


def test_list_reachouts_filters_by_role(conn) -> None:
    """收件箱可按角色过滤（架构总览 §5：按角色卡隔离查看历史）。"""
    conn.execute("INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('a','甲','找过你')")
    conn.execute("INSERT INTO agent_reachout (role_id, role_name, text) VALUES ('b','乙','也找过')")
    conn.commit()
    all_rows = svc.list_reachouts(conn, user_id=DEFAULT_USER_ID)
    assert len(all_rows["items"]) == 2
    only_a = svc.list_reachouts(conn, user_id=DEFAULT_USER_ID, role_id="a")
    assert len(only_a["items"]) == 1
    assert only_a["items"][0]["role_id"] == "a"
    # 未读数也按角色收敛
    assert only_a["unread"] == 1
    assert all_rows["unread"] == 2


# ------------------------------------------------------------------ 文件事件触发（架构总览 §5）


def _fw_settings(task_dir: Path, **kw: object) -> Settings:
    return Settings(
        file_watch_enabled=kw.pop("file_watch_enabled", True),
        workspace_dir=str(task_dir),
        reachout_interval_minutes=kw.pop("reachout_interval_minutes", 60),
        **kw,
    )


def _file_scheduler(conn, roles: list[RoleCard], model, task_dir: Path, **skw: object):
    settings = _fw_settings(task_dir, **skw)
    tracer = _Tracer()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: settings,
        roles=_Roles(roles),  # type: ignore[arg-type]
        model_resolver=lambda _name: model,
        conn=conn,
        tracer=tracer,
    )
    return scheduler, settings, tracer


def _prime_baseline(conn, settings: Settings, task_dir: Path, when: datetime) -> None:
    """在调度器之外先建好基线（免得 tick 的 timer 基线触发先开口搅局）。"""
    fw.clear_state(conn)
    assert fw.check_changes(conn, resolve_task_dir(settings, conn), now_utc=when) is None


def test_quiet_gate_interval_exempt_for_file_event_only(conn) -> None:
    _seed_last(conn, "active", minutes_ago=10)  # 间隔 60 分钟内
    utc, local = _now()
    # 常规：被间隔挡住
    assert svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why is not None
    # file_event：豁免间隔档（素材门控）
    gate = svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local, file_event=True)
    assert gate.why is None


def test_quiet_gate_file_event_still_respects_quiet_hours(conn) -> None:
    utc = datetime(2026, 9, 18, 5, 0, tzinfo=_UTC)
    local = datetime(2026, 9, 18, 0, 30)  # 本地 00:30 = 静默时段
    reason = svc.quiet_gate(
        _role(), _settings(), conn, now_utc=utc, now_local=local, file_event=True
    ).why
    assert reason is not None and "静默" in reason  # 用户级护栏不豁免


def test_generate_file_event_mode_injects_change_list(conn) -> None:
    role = _role()
    model = _FakeModel(AIMessage(content="看到你把报告放进目录啦？"))
    text = svc.generate_reachout_text(
        role,
        model,
        _settings(),
        conn,
        role_id="active",
        mode="file_event",
        file_list="- 新增：报告.md",
    ).text
    assert text == "看到你把报告放进目录啦？"
    joined = "".join(str(m.content) for m in model.prompt or [])
    assert "报告.md" in joined  # 素材清单进提示词
    assert "不得编造文件内容" in joined  # 口吻指令带防编造纪律


def test_format_change_list_caps_and_marks_truncated() -> None:
    events = [fw.FileEvent(op="add", path=f"f{i}.txt") for i in range(12)]
    text = svc._format_change_list(events, truncated=True)
    assert "f0.txt" in text and "f9.txt" in text
    assert "f10.txt" not in text  # 第 11 条起只进总数
    assert "等共 12 项" in text and "部分快照" in text
    assert svc._format_change_list(None) == ""


def test_tick_file_event_bypasses_interval_and_records_trigger(conn, tmp_path: Path) -> None:
    task_dir = tmp_path / "wd"
    task_dir.mkdir()
    model = _FakeModel(AIMessage(content="目录里有新文件？"))
    scheduler, settings, tracer = _file_scheduler(conn, [_role()], model, task_dir)
    utc, local = _now()
    _prime_baseline(conn, settings, task_dir, utc)
    (task_dir / "季度报告.md").write_text("x", encoding="utf-8")
    _seed_last(conn, "active", minutes_ago=10)  # 常规会被间隔挡住
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    joined = "".join(str(m.content) for m in model.prompt or [])
    assert "季度报告.md" in joined
    sent = [e for e in tracer.events if getattr(e, "event", "") == "reachout_sent"]
    assert sent and sent[-1].detail["trigger"] == "file_event"
    # 由头还得**落库**：日志每次启动都被 `flags:"w"` 覆盖，而 `R26-09` 要问的是
    # "哪一由头驱动过一次被接住的开口" —— 只活在 tracer 里就等于没有数据。
    # 按正文取那一行：这一轮之前 `_seed_last` 还插过一条旧的（它没有由头，正是 NULL 的形状）。
    landed = conn.execute(
        "SELECT fired_by FROM agent_reachout WHERE text = '目录里有新文件？'"
    ).fetchone()
    assert landed["fired_by"] == "file_event"
    # 消费后基线推进：无新变化则下一轮静默（间隔此刻为 10 分钟前刚开口 → 被挡）
    assert fw.pending_count(conn) == 0


def test_tick_file_event_pending_survives_quiet_hours(conn, tmp_path: Path) -> None:
    task_dir = tmp_path / "wd"
    task_dir.mkdir()
    model = _FakeModel(AIMessage(content="不该在静默时段发"))
    scheduler, settings, tracer = _file_scheduler(conn, [_role()], model, task_dir)
    utc, local = _now()
    _prime_baseline(conn, settings, task_dir, utc)
    (task_dir / "a.txt").write_text("x", encoding="utf-8")
    quiet_local = datetime(2026, 9, 18, 0, 30)  # 本地 00:30
    made = scheduler.tick_once(now_utc=utc, now_local=quiet_local)
    assert made == 0
    assert fw.pending_count(conn) == 1  # 事件挂起，基线未推进
    assert not [e for e in tracer.events if getattr(e, "event", "") == "file_watch_advance"]


def test_tick_file_event_respects_role_toggle(conn, tmp_path: Path) -> None:
    task_dir = tmp_path / "wd"
    task_dir.mkdir()
    model = _FakeModel(AIMessage(content="不该发"))
    role = RoleCard(**{**_role().model_dump(), "file_watch_enabled": False})
    scheduler, settings, _tracer = _file_scheduler(conn, [role], model, task_dir)
    utc, local = _now()
    _prime_baseline(conn, settings, task_dir, utc)
    (task_dir / "a.txt").write_text("x", encoding="utf-8")
    _seed_last(conn, "active", minutes_ago=10)  # 角色闸门关 → 无豁免 → 被间隔挡
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
    assert fw.pending_count(conn) == 1  # 全局事件不丢，等着被消费或过期
    # 对照：开关开着的同一事件即触发
    on = _file_scheduler(conn, [_role()], _FakeModel(AIMessage(content="发")), task_dir)
    assert on[0].tick_once(now_utc=utc, now_local=local) == 1


def test_tick_file_event_shared_by_multiple_roles(conn, tmp_path: Path) -> None:
    task_dir = tmp_path / "wd"
    task_dir.mkdir()
    roles = [_role(), RoleCard(**{**_role().model_dump(), "role_id": "second"})]
    model = _FakeModel(AIMessage(content="目录有动静"))
    scheduler, settings, _tracer = _file_scheduler(conn, roles, model, task_dir)
    utc, local = _now()
    _prime_baseline(conn, settings, task_dir, utc)
    (task_dir / "b.txt").write_text("x", encoding="utf-8")
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 2  # 同一事件两个角色各说一句
    rows = conn.execute("SELECT role_id FROM agent_reachout ORDER BY id").fetchall()
    assert [r["role_id"] for r in rows] == ["active", "second"]
    assert fw.pending_count(conn) == 0  # 本轮消费 → 基线推进


def test_tick_file_watch_globally_off_is_inert(conn, tmp_path: Path) -> None:
    task_dir = tmp_path / "wd"
    task_dir.mkdir()
    model = _FakeModel(AIMessage(content="嗨"))
    scheduler, settings, tracer = _file_scheduler(
        conn, [_role()], model, task_dir, file_watch_enabled=False
    )
    utc, local = _now()
    (task_dir / "a.txt").write_text("x", encoding="utf-8")
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1  # timer 基线行为照旧
    assert fw.load_state(conn) is None  # 完全不扫描、不留状态
    assert not [e for e in tracer.events if getattr(e, "event", "") == "file_watch_advance"]


def test_thread_lines_reach_the_prompt(conn) -> None:
    """用户在桌宠上回的话必须进下一条的上下文 —— 不给她看，她就复读自己那条旧台词。"""
    model = _FakeModel(AIMessage(content="跑完记得拉伸一下。"))
    svc.generate_reachout_text(
        _role(),
        model,
        _settings(),
        conn,
        role_id="active",
        thread_lines=svc.format_thread_lines(
            [("用户", "刚跑完步，坐下歇会儿。"), ("你", "辛苦啦")]
        ),
    )
    joined = _prompt_text(model)
    assert "刚跑完步，坐下歇会儿。" in joined
    assert "还没有接过话" in joined


def test_unanswered_lines_stops_at_her_own_last_utterance() -> None:
    """素材只取"她最后说过话之后"那一截 —— 答过的话不能再当由头（见 test_bootstrap 同名场景）。"""
    assert svc.unanswered_lines([("用户", "想你了")]) == [("用户", "想你了")]
    # 她已经答过 → 空：这次开口不能把同一句再回一遍
    assert svc.unanswered_lines([("用户", "想你了"), ("你", "我也想")]) == []
    # 分界线之后又攒了新话 → 只留新的那些，且保持时间正序
    assert svc.unanswered_lines(
        [("你", "旧台词"), ("用户", "刚跑完步"), ("你", "辛苦啦"), ("用户", "你在哪呢")]
    ) == [("用户", "你在哪呢")]
    # 全是她说的 / 空表 → 空
    assert svc.unanswered_lines([("你", "一句"), ("你", "两句")]) == []
    assert svc.unanswered_lines([]) == []


def test_unreplied_lines_is_the_other_half_of_the_same_cut() -> None:
    """两刀切在同一个位置，所以**永远只有一刀非空**：最后说的是他就前一刀有货，是她就后一刀。

    这条钉的是"互补"而不是各自的行为：宿主靠 `if asked:` 二选一，两刀同时非空就会把
    自相矛盾的指令一起喂给她（一段说"挑一件回应"，另一段说"别另起话题"）。
    """
    assert svc.unreplied_lines([("用户", "想你了")]) == []
    assert svc.unreplied_lines([("用户", "想你了"), ("你", "我也想")]) == [("你", "我也想")]
    assert svc.unreplied_lines([("你", "一句"), ("你", "两句")]) == [("你", "一句"), ("你", "两句")]
    assert svc.unreplied_lines([]) == []
    for rows in (
        [("用户", "想你了")],
        [("用户", "想你了"), ("你", "我也想")],
        [("你", "旧台词"), ("用户", "刚跑完步"), ("你", "辛苦啦"), ("用户", "你在哪呢")],
        [("你", "一句"), ("你", "两句")],
    ):
        assert bool(svc.unanswered_lines(rows)) != bool(svc.unreplied_lines(rows)), rows
    assert svc.unanswered_lines([]) == [] and svc.unreplied_lines([]) == []


def test_unreplied_lines_tells_her_she_is_the_one_waiting() -> None:
    """她悬着那一截的措辞必须是"他没回"，不能复用"你还没接过话"那一段。

    两个方向共用一段措辞就会自相矛盾：09-26 用户报的"也不管之前的内容"，根因正是她那一侧
    什么都没有，于是只能另找由头。
    """
    out = svc.format_unreplied_lines([("你", "累了就别硬撑，好好睡一觉。")])
    assert "累了就别硬撑" in out
    assert "还没有回" in out and "别转头说起一件不相干的事" in out
    assert "还没有接过话" not in out
    # 格式化器不切刀（与 `format_thread_lines` 同一分工）：空正文的那句不该产出一段上下文。
    rows = [("用户", "在吗"), ("你", "   ")]
    assert svc.format_unreplied_lines(svc.unreplied_lines(rows)) == ""


def test_thread_lines_are_empty_when_she_has_the_last_word() -> None:
    """他那一句答过之后就不再当由头（`format_thread_lines` 那一刀为空）。"""
    rows = [("你", "外头降温了，穿上外套。"), ("用户", "想你了"), ("你", "我也想你")]
    assert svc.format_thread_lines(svc.unanswered_lines(rows)) == ""


def test_format_thread_lines_keeps_the_tail_in_order() -> None:
    """只留最后几条、按时间正序；全空白不该产出一段空上下文。"""
    rows = [("你" if i % 2 == 0 else "用户", f"第{i}条") for i in range(10)]
    out = svc.format_thread_lines(rows, limit=3)
    assert "第7条" in out and "第9条" in out
    assert "第6条" not in out
    assert out.index("第7条") < out.index("第9条")
    assert svc.format_thread_lines([("用户", "   ")]) == ""


class _ScriptedModel:
    """按脚本依次吐出回复，并记下每次收到的 prompt（重生那条测试要看第二次的指令）。

    `usages` 给定时第 n 次调用带上第 n 份用量 —— 账要按调用次数列，一次重生就是两份。
    """

    def __init__(self, replies: list[str], usages: list[dict] | None = None) -> None:
        self._replies = list(replies)
        self._usages = list(usages or [])
        self.prompts: list[list] = []

    def invoke(self, prompt: list, **kwargs: object) -> AIMessage:
        self.prompts.append(prompt)
        content = self._replies.pop(0) if self._replies else ""
        usage = self._usages.pop(0) if self._usages else None
        return AIMessage(content=content, usage_metadata=usage)


_PRIOR = (
    "（指尖轻点裙摆，忽然歪头笑出声）哎呀，今天的乐土风铃草开得正盛呢♪ "
    "要是被花粉困扰的话……记得好好看看我的眼睛哦，这样就能在花雨里找到回家的路啦♪"
)
_NEW = "风也有颜色哦，你猜猜——此刻越过乐土的那阵，是不是带着花瓣的粉？♪"


def _seed_prior(conn, role_id: str = "active") -> None:
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text, state) "
        "VALUES (?, '主动角色', ?, 'read')",
        (role_id, _PRIOR),
    )
    conn.commit()


def test_reachout_regenerates_once_when_the_draft_echoes_her_own_line(conn) -> None:
    """草稿与她旧话逐字相同 ⇒ 换指令重来一次，发的是第二条。"""
    _seed_prior(conn)
    model = _ScriptedModel([_PRIOR, _NEW])
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    assert draft.text == _NEW
    assert len(model.prompts) == 2, "只该重生一次"
    second = "".join(str(m.content) for m in model.prompts[1])
    assert "换个说法" in second and "乐土风铃草" in second, "重生的指令要说清哪句不算数"
    assert draft.score < svc.REGEN_SCORE


def test_reachout_stays_silent_when_both_drafts_echo(conn) -> None:
    """两次都一样 ⇒ **宁可不说**（`why="repeat"`），而不是把复读发进收件箱。"""
    _seed_prior(conn)
    model = _ScriptedModel([_PRIOR, _PRIOR])
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    assert draft.text is None and draft.why == "repeat"
    assert draft.score > svc.DROP_SCORE
    assert len(model.prompts) == 2, "重生一次就收工，不许无限重试"
    assert conn.execute("SELECT COUNT(*) c FROM agent_reachout").fetchone()["c"] == 1, "不该落库"


def test_failed_regeneration_keeps_the_first_draft(conn) -> None:
    """重生失败（空正文）时**保留第一条**：第一条只是"像她自己"，不是坏内容。

    因为重生的故障吞掉一条本来能发的话，是我们亏 —— 用户读到的会是"她不找我了"。
    """
    _seed_prior(conn)
    model = _ScriptedModel([_PRIOR, ""])
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    assert draft.text == _PRIOR and draft.why == ""
    assert len(model.prompts) == 2


def test_ordinary_draft_costs_exactly_one_call(conn) -> None:
    """普通内容一次调用就够：闸门不能变成"每次都多问一遍"的税。"""
    _seed_prior(conn)
    model = _ScriptedModel([_NEW])
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    assert draft.text == _NEW and len(model.prompts) == 1
    assert draft.score < svc.REGEN_SCORE


def test_no_role_id_means_no_scoring_corpus(conn) -> None:
    """没给 role_id（全局口吻）时无从取"她最近说过什么" ⇒ 不判，也不炸。"""
    model = _ScriptedModel([_PRIOR])
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn)
    assert draft.text == _PRIOR and draft.score == 0.0
    assert len(model.prompts) == 1


def test_reachout_costs_are_booked_per_call(conn) -> None:
    """主动开口花的 token 进账，重生一次就是两次调用（审计「云端 token 与成本累计」）。

    这条是「复读要量化」那道闸门的配套：闸门说"太像就重来一次"，那笔钱必须看得见，
    否则"为了不复读而把每天的双倍调用悄悄加上去"没人会注意到。
    （`_ScriptedModel` 的 `usages` 一份对应一次调用。）
    """
    _seed_prior(conn)
    model = _ScriptedModel(
        [_PRIOR, _NEW],
        [
            {"input_tokens": 800, "output_tokens": 40, "total_tokens": 840},
            {"input_tokens": 820, "output_tokens": 25, "total_tokens": 845},
        ],
    )
    draft = svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    row = conn.execute("SELECT * FROM token_usage_day").fetchone()
    assert row["calls"] == 2 and row["prompt_tokens"] == 1620 and row["completion_tokens"] == 65
    assert draft.tokens == 840 + 845, "草稿要带回这一次开口一共花了多少（审计里那行 tokens）"


def test_reachout_books_a_call_even_when_the_model_reports_nothing(conn) -> None:
    """后端没报用量也要记下"发生过一次调用"（unreported 那一列），否则账上看着是免费。"""
    model = _ScriptedModel([_NEW])
    svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    row = conn.execute("SELECT calls, unreported FROM token_usage_day").fetchone()
    assert row["calls"] == 1 and row["unreported"] == 1


def test_task_text_names_the_template_explicitly(conn) -> None:
    """实测 8/8 条以（动作）开头、正文一半以「哎呀，今天的」起头、字数挤在窄带 ——
    指令里要点名这件事，而且**按 §8.2 第 2 条改正写**：给"该怎么写"，不是只列"别怎么写"。

    2026-09-23 又改了一次：那条"要写动作就放句中"配上末尾那句"没说的动作和神态用（）包起来"，
    实测把主动会话推成 20 句里 15 句以（开头（同一条卡在普通对话里是 0%）—— 于是
    改成直接禁止旁白，这里钉的就是**新**那四条。
    """
    model = _FakeModel(AIMessage(content="嗨"))
    svc.generate_reachout_text(_role(), model, _settings(), conn, role_id="active")
    joined = _prompt_text(model)
    assert "上一条的开头几个字这次不要用" in joined
    assert "长度由内容决定" in joined
    assert "结尾换一种句式收" in joined
    assert "只写你会说出口的那句话" in joined
    # 旧写法里那两句"教她写（）"的不能悄悄回来。
    assert "动作和神态用（）包起来" not in joined
    assert "一个动作起头" not in joined


def test_quiet_minutes_grows_with_unreplied_and_jitters_deterministically() -> None:
    """退避按"她说了而他没回"的条数翻倍；抖动**按 (角色, 上次说话时刻) 确定**，不是每 tick 重摇。

    为什么钉"确定性"：调度器每 30 秒问一次"够久了吗"。若阈值每次重算都不同，
    "哪一刻够格"就成了一场抽签 —— 测试钉不住，真机上还会抖出谁也复现不了的时机。
    """
    seed = "active|2026-09-22T00:00:00+00:00"
    plain = svc._quiet_minutes(60, 0, seed)
    assert 60 * 0.88 <= plain <= 60 * 1.12, "抖动只能 ±12%"
    assert svc._quiet_minutes(60, 0, seed) == plain, "同一个种子必须算出同一个数"
    assert svc._quiet_minutes(60, 1, seed) == plain * svc.BACKOFF_GROWTH
    assert svc._quiet_minutes(60, 0, "other|" + seed.split("|", 1)[1]) != plain, "换角色要换节奏"
    assert svc._quiet_minutes(60, 0, seed.replace("00:00", "00:01")) != plain, "换开口时刻也要换"


def test_backoff_counts_the_lines_he_never_replied_to(conn) -> None:
    """退避看"她开口之后他回没回话"，**不看未读状态**；这条把"退避真的进了闸门"钉住。

    09-26 换掉计数的那一处：`mark_all_read` 的口径是他拍的"点进对话界面就算都看过"，于是
    未读数只要打开过一次控制台就归零 —— 最该退避的"她连发三条没人回"在库里恰是 unread=0。
    改成比时刻之后，"回过话"这件事由那条会话的 `updated_at` 说了算，划行、读收件箱都抹不掉。
    """
    _seed_last(conn, "active", minutes_ago=100)  # 她 100 分钟前主动冒的那句
    _seed_lane_activity(conn, "active", minutes_ago=200)  # 他最后一次动静在**那之前** ⇒ 悬着 1 条
    utc, local = _now()
    gate = svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local)
    # 退避**不再写进那句话**（`R26-45`：长句在 206px 的抽屉里从中间折行，界面上它改成主句旁边
    # 一枚徽章）。所以这条钉的是徽章那个数 + 被拉长的间隔，而不是句子里有没有"退避"两个字。
    assert gate.streak == 1, gate
    minutes = int(re.search(r"不足 (\d+) 分钟", str(gate.why)).group(1))
    assert minutes > 100, f"1 条没回 ⇒ 要等 ~120 分钟，读数却只有 {minutes}（退避没进闸门）"

    _seed_lane_activity(conn, "active", minutes_ago=70)  # 他 70 分钟前回过话 ⇒ 悬着的那条归零
    assert svc.quiet_gate(_role(), _settings(), conn, now_utc=utc, now_local=local).why is None, (
        "回过话之后不该继续退避（锚点回到 70 分钟前，基础 60 分钟那一档已经过了）"
    )


# --------------------------------------------------------------- 第五个由头：未收尾话题


class _TwoFaceModel:
    """一个模型两用：扫描那一问回 `OPEN …`，生成那一问回一句人话。

    为什么得分脸：扫描与开口都走 `model_resolver` 给的同一个模型。一份答复通吃两种问法，
    测出来的就是"扫描结果污染了正文"或反之，接线的对错根本读不出来。
    """

    def __init__(self, topics: list[str], reply: str = "嗨，在忙什么？") -> None:
        self.topics = topics
        self.reply = reply
        self.scan_calls = 0
        self.gen_calls = 0
        self.last_gen_prompt: list | None = None

    def invoke(self, prompt: object, **kwargs: object) -> AIMessage:
        text = (
            prompt
            if isinstance(prompt, str)
            else " ".join(
                str(getattr(m, "content", ""))
                for m in prompt  # type: ignore[union-attr]
            )
        )
        if "OPEN <" in text:  # 只有扫描那份指令里有这个格式示例
            self.scan_calls += 1
            body = "\n".join(f"OPEN {t}" for t in self.topics) if self.topics else "NONE"
            return AIMessage(content=body)
        self.gen_calls += 1
        self.last_gen_prompt = prompt
        return AIMessage(content=self.reply)


def _thread_scheduler(conn, model: object, lines: str) -> ReachoutScheduler:
    return ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role(reachout_enabled=True)]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),
        thread_lines=lambda _rid: lines,
    )


def _joined(prompt: list | None) -> str:
    return " ".join(str(getattr(m, "content", "")) for m in prompt or [])


def test_open_threads_replaces_the_generic_timer_and_are_cached(conn) -> None:
    """扫到东西 ⇒ 由头从"timer"升级成"open_thread"，而那几件原样进生成指令。"""
    model = _TwoFaceModel(["下周体检的结果"])
    utc, local = _now()
    scheduler = _thread_scheduler(conn, model, "- 用户：我下周要体检")
    made = scheduler.tick_once(now_utc=utc, now_local=local)
    assert made == 1
    assert model.scan_calls == 1 and model.gen_calls == 1
    assert "下周体检的结果" in _joined(model.last_gen_prompt)
    state = get_state(conn, "active", user_id=ME)
    assert "下周体检的结果" not in state.open_threads, "用过就该清掉（见下面那条消费用例）"
    assert state.open_threads_scan_at is not None, "扫过要记时刻，否则下一 tick 又问一遍"


def test_open_threads_scan_is_decoupled_from_the_trigger_chain(conn) -> None:
    """扫描与档位解耦：affection 命中时照样扫描，扫到话题则口吻升级为 open_thread。

    曾经把扫描挂在整条链最弱的 timer 档之下，而 affection 触顶 + recall 冷却让 timer
    在生产上不可达 —— 一次扫描都没发生过（真库 `open_threads_at` 为 NULL）。解耦后
    「读缓存」每档都做（那是 R26-03 注释的本意），「花一次调用扫描」也不再被档位遮蔽，
    但仍受 90 分钟缓存 + 「本角色没有在飞的生成」两道闸约束。
    """
    model = _TwoFaceModel(["下周体检的结果"])
    utc, local = _now()
    _seed_state(conn, "active", DEFAULT_AFFINITY_THRESHOLD)  # affection 命中（不再落到 timer）
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role(reachout_enabled=True)]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),
        thread_window=lambda _rid: "- 用户：我下周要体检",  # 生产接的是 proactive_recent_window
    )
    made = scheduler.tick_once(now_utc=utc, now_local=local)
    assert made == 1
    # 解耦的铁证：affection 命中（没有 timer 兜底），扫描仍然发生了
    assert model.scan_calls == 1, "affection 命中时也必须扫描 —— 扫描不再挂在 timer 下"
    assert model.gen_calls == 1
    # 口吻升级为 open_thread，且 affection 的 record_interaction 照常执行（口吻变了，关系值照涨）
    assert "下周体检的结果" in _joined(model.last_gen_prompt)
    state = get_state(conn, "active", user_id=ME)
    assert state.affinity > DEFAULT_AFFINITY_THRESHOLD, "口吻升级不吃掉 affection 的增长"
    assert state.open_threads == (), "扫出的话题被这句用掉了"


def test_batch_read_leaves_seen_but_not_opened(conn) -> None:
    """批量刷已读只写 `seen_at`：它证明"进过那条界面"，不证明"一条条点开看过"。

    两条路必须分开留痕（`S-2` 当初为了不留假证据干脆什么都不写，代价是"看过"这件事在库里
    成了空白，结局度量把正在会话里说话的人也数成"没看"）。`read_at` 只属于单条点开。
    """
    svc.record_reachout(conn, _role(), "第一条", user_id=DEFAULT_USER_ID)
    svc.record_reachout(conn, _role(), "第二条", user_id=DEFAULT_USER_ID)
    assert svc.mark_all_read(conn, user_id=DEFAULT_USER_ID) == 2
    rows = conn.execute("SELECT read_at, seen_at FROM agent_reachout ORDER BY id").fetchall()
    assert [r["read_at"] for r in rows] == [None, None], "批量不该留下'单独点开过'的假证据"
    assert all(r["seen_at"] for r in rows), "但'看见过'总得留一条痕"
    # 再来一次批量不该把时刻挪到第二次（COALESCE：留最早那一次）
    first = rows[0]["seen_at"]
    svc.record_reachout(conn, _role(), "第三条", user_id=DEFAULT_USER_ID)
    assert svc.mark_role_read(conn, "active", user_id=DEFAULT_USER_ID) == 1
    again = conn.execute("SELECT seen_at FROM agent_reachout ORDER BY id LIMIT 1").fetchone()
    assert again["seen_at"] == first, "已见过的行不该被下一次批量刷改时刻"


def test_quiet_status_reads_each_number_once(conn) -> None:
    """同一份负载里那几个数只能各查一次 —— 否则"话里说连着 2 条"和旁边那个 `streak` 能不一致。

    09-26 自己埋的坑：`quiet_status` 先调 `_gate`（内部已算过 streak/unread），又把两个数
    各查一遍填进 payload。两次查询之间被插一条开口，界面就成了自相矛盾的一句话，而这一格
    存在的全部意义是让人信。这条用例数的是**语句次数**，不是值 —— 值一致但多读一遍也红。
    """

    class _Counting:
        def __init__(self, inner: object) -> None:
            self._inner = inner
            self.streak_reads = 0

        def execute(self, sql: str, params: object = ()) -> object:
            if "julianday(created_at)" in sql:
                self.streak_reads += 1
            return self._inner.execute(sql, params)  # type: ignore[attr-defined]

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

    _seed_last(conn, "active", minutes_ago=10)
    # 那条线得存在，否则 `_unreplied_streak` 直接短路返回 0，一次都不查（那是另一条口径：
    # "没建立线 = 不知道他回没回"，见 `_unreplied_streak` 的 docstring）
    _seed_lane_activity(conn, "active", minutes_ago=200)
    utc, local = _now()
    wrapped = _Counting(conn)
    rows = svc.quiet_status([_role(), _role()], _settings(), wrapped, now_utc=utc, now_local=local)
    assert len(rows) == 2
    assert wrapped.streak_reads == 2, f"两个角色读了 {wrapped.streak_reads} 次 streak"


def test_a_reachout_without_a_known_trigger_stays_unknown(conn) -> None:
    """没传由头时那一列必须是 **NULL**，不是空串也不是某个默认源。

    这一列上线之前的老行就是这个形状。读侧（`reachout_outcomes.py` 第 ④ 项）把它们单列一档，
    前提是它们"没被替别人编一个由头" —— 落成 `''` 或 `'timer'` 就会把"不知道"混进真实分布里。
    """
    svc.record_reachout(conn, _role(), "她主动冒的一句", user_id=DEFAULT_USER_ID)
    assert conn.execute("SELECT fired_by FROM agent_reachout").fetchone()["fired_by"] is None


def test_dismissing_a_reachout_keeps_the_row_so_outcomes_can_be_measured(conn) -> None:
    """R26-14 / S-2：划掉一条主动消息 = 软删，行与三个时刻都留在库里。

    从前这是 `DELETE`，而且主动消息**不进 audit_log** —— 于是"她冒了话而用户把它划掉"
    这一种结局查无痕迹，接话率 / 看了不接 / 自说自话连击数三种口径一个都算不出来。
    """
    from rolecard_agent.features.reachout import delete_reachout, mark_read

    svc.record_reachout(conn, _role(), "她主动冒的一句", user_id=DEFAULT_USER_ID)
    rid = int(str(conn.execute("SELECT MAX(id) AS i FROM agent_reachout").fetchone()["i"]))
    assert mark_read(conn, rid, user_id=DEFAULT_USER_ID) is True
    got = conn.execute("SELECT read_at FROM agent_reachout WHERE id=?", (rid,)).fetchone()
    assert got["read_at"], "已读要留下第一次被读到的时刻"
    assert delete_reachout(conn, rid, user_id=DEFAULT_USER_ID) is True

    row = conn.execute(
        "SELECT state, dismissed_at FROM agent_reachout WHERE id=?", (rid,)
    ).fetchone()
    assert row["state"] == "dismissed" and row["dismissed_at"], "行不该被物理删掉"
    # 划掉的不再出现在收件箱里（用户视角"没了"），但证据还在
    assert svc.list_reachouts(conn, user_id=DEFAULT_USER_ID)["items"] == []  # type: ignore[index]
    assert conn.execute("SELECT COUNT(*) c FROM agent_reachout").fetchone()["c"] == 1
    # 再划一次 = False（幂等靠状态判，不靠"行还在不在"）
    assert delete_reachout(conn, rid, user_id=DEFAULT_USER_ID) is False


def test_used_topics_are_consumed_so_they_drive_only_one_open(conn) -> None:
    """R26-11 第二条：这批话题被这句话用掉了就要清空。

    缓存寿命 90 分钟 > 开口基线间隔 60 分钟，而原先没有任何清除路径 ⇒ 同一条"下周体检"
    可以在两次开口里各冒一次，用户读到的就是"她为同一件事找了我两次"。清空但**保留时刻**：
    既不再重复冒，也不会下一秒又花一次模型调用。
    """
    from rolecard_agent.core.proactive.proactive_state import save_open_threads

    utc, local = _now()
    save_open_threads(
        conn,
        "active",
        ["下周体检的结果"],
        user_id=ME,
        now=utc - timedelta(minutes=5),
    )
    model = _TwoFaceModel(["这条不该被再扫一遍"], reply="体检怎么样了？")
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role(reachout_enabled=True)]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),
        thread_lines=lambda _rid: "- 用户：我下周要体检",
    )
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert "下周体检的结果" in _joined(model.last_gen_prompt)
    state = get_state(conn, "active", user_id=ME)
    assert state.open_threads == (), state.open_threads
    assert state.open_threads_scan_at is not None
    assert model.scan_calls == 0, "缓存没过期就不该再问模型"


def test_a_failed_scan_does_not_shut_the_source_down_for_90_minutes(conn) -> None:
    """R26-11 第一条：扫描抛一下就等于把这一源关掉一个缓存周期，那是把抖动当成答案。

    这条同时暴露了原先的一处死代码：`find_open_threads` 自己把异常吞成 `[]`，所以调度器
    那个 `try/except` 永远进不去，而"失败"与"没扫到"在库里长得一模一样。现在两者分开
    （`None` vs `[]`），失败**不写扫描时刻** ⇒ 下一个 tick 还会重试；这一轮照常开口
    （只少一个由头），异常也不往上抛给调度线程。
    """

    class _BoomModel:
        def __init__(self) -> None:
            self.calls = 0

        def invoke(self, prompt: object, **kwargs: object) -> AIMessage:
            self.calls += 1
            if "OPEN <" in str(prompt):
                raise RuntimeError("connection reset")
            return AIMessage(content="嗨，在忙什么？")

    model = _BoomModel()
    utc, local = _now()
    scheduler = _thread_scheduler(conn, model, "- 用户：我下周要体检")  # type: ignore[arg-type]
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1  # 照常开口
    state = get_state(conn, "active", user_id=ME)
    assert state.open_threads_scan_at is None, "失败也写时刻 = 一次抖动关掉这一源 90 分钟"
    assert state.open_threads == ()
    assert model.calls == 2, "一次扫描 + 一次开口正文"

    conn.execute("DELETE FROM agent_reachout")  # 解掉间隔档，模拟"下一个 tick 到了"
    scheduler.tick_once(now_utc=utc, now_local=local)
    assert model.calls >= 4, "下一个 tick 必须重试，而不是把『没扫到』当成结论"


def test_a_fresh_cache_is_used_without_spending_another_call(conn) -> None:
    """这一源的全部代价在那一次模型调用上：缓存没过期就**一个字节都不该问**。"""
    from rolecard_agent.core.proactive.proactive_state import save_open_threads

    utc, local = _now()
    save_open_threads(
        conn,
        "active",
        ["猫绝育约上了没"],
        user_id=ME,
        now=utc - timedelta(minutes=5),
    )
    model = _TwoFaceModel(["这条不该被扫出来"])
    made = _thread_scheduler(conn, model, "- 用户：随便说点什么").tick_once(
        now_utc=utc, now_local=local
    )
    assert made == 1
    assert model.scan_calls == 0, "90 分钟窗口内重复扫描 = 每个 tick 多花一次调用"
    assert "猫绝育约上了没" in _joined(model.last_gen_prompt)
    assert "这条不该被扫出来" not in _joined(model.last_gen_prompt)


def test_an_expired_cache_is_rescanned(conn) -> None:
    from rolecard_agent.core.proactive.proactive_state import save_open_threads

    utc, local = _now()
    stale_at = utc - timedelta(minutes=svc.OPEN_THREADS_REFRESH_MINUTES + 1)
    save_open_threads(conn, "active", ["旧话题"], user_id=ME, now=stale_at)
    model = _TwoFaceModel(["新扫出来的话题"])
    _thread_scheduler(conn, model, "- 用户：最近事挺多").tick_once(now_utc=utc, now_local=local)
    assert model.scan_calls == 1
    # 扫出来那句被这一轮用掉了 ⇒ 消费掉（见上面那条 R26-11 第二条的用例）。
    # 这里要验的是"过期会重扫"，所以看提示词里有没有，而不是看缓存里还剩什么。
    assert "新扫出来的话题" in _joined(model.last_gen_prompt)
    assert get_state(conn, "active", user_id=ME).open_threads == ()


def test_nothing_open_still_speaks_but_says_nothing_about_topics(conn) -> None:
    """扫不出东西是**常态**（设计稿：宁可漏报不要凑数）：照常开口，只是不提任何"没说完的事"，
    并且把"扫过、没有"写进缓存 —— 不然下一个 tick 又去问一遍。"""
    model = _TwoFaceModel([])
    utc, local = _now()
    scheduler = _thread_scheduler(conn, model, "- 用户：今天还行")
    made = scheduler.tick_once(now_utc=utc, now_local=local)
    assert made == 1
    assert model.scan_calls == 1
    joined = _joined(model.last_gen_prompt)
    assert "未收尾" not in joined and "OPEN" not in joined
    state = get_state(conn, "active", user_id=ME)
    assert state.open_threads == () and state.open_threads_scan_at is not None


def test_no_thread_lines_means_no_scan_at_all(conn) -> None:
    """宿主没给"你们最近聊过什么"（离线、图还没建）⇒ 不花这一次调用，也不报错。"""
    model = _TwoFaceModel(["不该被扫"])
    utc, local = _now()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role(reachout_enabled=True)]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),
    )
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert model.scan_calls == 0


def test_the_scan_reads_the_window_even_when_the_unanswered_tail_is_empty(conn) -> None:
    """第五由头的素材是"最近一窗"，不是"没接住那截"（09-26 轮 R26-03）。

    生产上后者在她每次开口之后必然为空 —— 那不是"这次没话可说"，而是**这一源从没启动过**
    （真库 `open_threads_at` 至今为 NULL）。所以这一条要的是：开口素材为空的同时，扫描照发。
    """
    model = _TwoFaceModel(["下周体检的结果"])
    utc, local = _now()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role(reachout_enabled=True)]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),
        thread_lines=lambda _rid: "",  # 她已经接过话：开口素材为空
        thread_window=lambda _rid: "- 用户：我下周要体检，结果出来跟你说\n- 你：好，我等你说",
    )
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert model.scan_calls == 1, "窗口非空却没扫 = 这一源仍然被「没接住」那把锁锁着"
    assert "下周体检的结果" in _joined(model.last_gen_prompt)


def test_affection_toggle_frees_the_rest_of_the_chain(conn) -> None:
    """affinity 触顶之后，只有关掉这一档，排在它后面的由头才轮得到（R26-23）。

    这条同时是"第五由头在生产上可达"的正证：四档全关 ⇒ `fired` 落到链尾的 timer ⇒ 扫描发生。
    """
    from rolecard_agent.core.proactive.proactive_state import save_state

    utc, local = _now()
    state = get_state(conn, "active", user_id=ME)
    state.affinity = DEFAULT_AFFINITY_THRESHOLD + 4.0
    state.last_interaction_utc = utc
    save_state(conn, state, user_id=ME)

    on = _role()
    off = RoleCard(**{**_role().model_dump(), "affinity_enabled": False})
    assert svc.trigger_affection(on, state, _settings(), now_utc=utc) == "affection"
    assert svc.trigger_affection(off, state, _settings(), now_utc=utc) is None

    quiet = RoleCard(
        **{
            **off.model_dump(),
            "recall_enabled": False,
            "time_pattern_enabled": False,
            "file_watch_enabled": False,
        }
    )
    model = _TwoFaceModel(["猫绝育约上了没"])
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([quiet]),  # type: ignore[arg-type]
        model_resolver=lambda _n: model,
        conn=conn,
        tracer=_Tracer(),
        thread_lines=lambda _rid: "",
        thread_window=lambda _rid: "- 用户：下个月要给猫做绝育",
    )
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    assert model.scan_calls == 1, "其余几档关掉之后，链尾那一档必须真的轮得到"


def test_recall_cools_down_after_it_actually_spoke(conn) -> None:
    """回忆档一天最多用一次：它的判据（有没有 active 记忆）只会越来越真，不冷却就永久命中。"""
    from rolecard_agent.core.proactive.proactive_state import record_recall_open

    add_item(conn, user_id=ME, bucket="active", text="用户下周要体检")
    local = _now_local()
    assert svc.trigger_recall(_role(), conn, user_id=ME, now_local=local) == "recall"

    record_recall_open(conn, "active", user_id=ME, now=local)
    assert svc.trigger_recall(_role(), conn, user_id=ME, now_local=local) is None, (
        "刚以回忆开过口，该让位"
    )
    later = local + timedelta(hours=svc.RECALL_COOLDOWN_HOURS + 1)
    assert svc.trigger_recall(_role(), conn, user_id=ME, now_local=later) == "recall"


def test_an_unsent_recall_does_not_burn_the_cooldown(conn) -> None:
    """模型没产出正文（`draft.text is None`）不该消耗回忆额度 —— 用户看到的是她没说话，
    而不是"她今天已经回忆过一次了"。冷却的锚点必须只跟着**真的发出去**那一句走。"""
    model = _FakeModel(AIMessage(content=""))
    utc, local = _now()
    add_item(conn, user_id=ME, bucket="active", text="用户下周要体检")
    scheduler = _scheduler(conn, [_role()], model)
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
    assert get_state(conn, "active", user_id=ME).recall_at is None, (
        "没发出去却记了冷却 = 静默关掉这一档一天"
    )


def test_the_open_thread_task_offers_a_way_out() -> None:
    """指令里必须留着"这些都过去了就别硬接"那条退路 —— 硬找话头比不找更假。"""
    text = svc._task_text("open_thread", "", has_memory=True, open_topics=["体检结果", "猫绝育"])
    assert "体检结果" in text and "猫绝育" in text
    assert "都已经过去" in text and "别硬接" in text


def test_open_threads_stale_only_by_age_or_never_scanned() -> None:
    """ "从没扫过"与"扫了但没结果"必须分得开：后者在过期之前不该再花一次调用。"""
    from rolecard_agent.core.proactive.proactive_state import ProactiveState

    now = datetime.now(_UTC)
    assert svc.open_threads_stale(ProactiveState(role_id="x"), now=now) is True
    scanned_empty = ProactiveState(role_id="x", open_threads_scan_at=now - timedelta(minutes=10))
    assert svc.open_threads_stale(scanned_empty, now=now) is False
    old = ProactiveState(
        role_id="x",
        open_threads_scan_at=now - timedelta(minutes=svc.OPEN_THREADS_REFRESH_MINUTES),
    )
    assert svc.open_threads_stale(old, now=now) is True


def test_stop_joins_the_scheduler_thread(conn) -> None:
    """stop() 必须等线程真的退出（2026-10-04 审查快照的停机竞态条目）。

    从前只置旗不 join：优雅退出路径上 Runtime.shutdown 紧跟着做 WAL checkpoint 与
    close，调度线程可能正持另一线程连接写库。置旗会让 `Event.wait` 立刻醒来，
    join 应当在远小于一个 tick（30s）的时间内返回。
    """
    model = _FakeModel(AIMessage(content="嗨"))
    scheduler = _scheduler(conn, [_role(reachout_enabled=True)], model)
    scheduler.start()
    import time as _time

    t0 = _time.perf_counter()
    scheduler.stop(join_timeout=10)
    elapsed = _time.perf_counter() - t0
    assert elapsed < 10, "stop() 没等到线程退出"
    assert not scheduler._thread.is_alive(), "join 之后线程还活着"


def test_stop_cancels_pending_generation_cooperatively(conn) -> None:
    """置旗后的 tick 不再发起生成：正在评估的角色主动收手，join 才等得到头。"""
    model = _FakeModel(AIMessage(content="嗨"))
    scheduler = _scheduler(conn, [_role(reachout_enabled=True)], model)
    scheduler.stop()  # 只置旗，不 start —— tick_once 内部应看到旗子直接收手
    utc, local = _now()
    made = scheduler.tick_once(now_utc=utc, now_local=local)
    assert made == 0, "置旗后的 tick 不该产出任何开口"


# -- 默认（异步）形状：生成出循环的专属用例 --------------------------------------
#
# 存量用例全部传 `inline_generation=True` 要回同步旧形（旧语义由它们守）；这一组钉的是
# **新的默认形状**：tick 只判定与入队，生成在独立单 worker 池里跑。
# 收尾纪律（接手实测过的 0xC0000005）：池线程必须先收干净再交还 fixture —— 池线程还在
# 写库时 `conn` teardown 会在 **C 层**打出 access violation，断言与 `-x` 都拦不住它。


def _blocking_resolver(gate: threading.Event, entered: threading.Event, model: object) -> Any:
    """模型解析：进池线程先亮牌、再卡在 gate 上 —— 模拟"本地 8B 一次几十秒"。"""

    def resolve(_name: str | None) -> object:
        entered.set()
        assert gate.wait(10), "测试没放行：生成卡超时（gate 泄漏？）"
        return model

    return resolve


def _async_scheduler(
    conn, roles: list[RoleCard], model: object, gate: threading.Event, entered: threading.Event
) -> ReachoutScheduler:
    """构造**默认**（异步）形状：不传 `inline_generation` —— 那正是被测对象。"""
    return ReachoutScheduler(
        settings_provider=lambda: _settings(),
        roles=_Roles(roles),  # type: ignore[arg-type]
        model_resolver=_blocking_resolver(gate, entered, model),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )


def _drain(scheduler: ReachoutScheduler) -> None:
    """放行后把池收干净（可重复调用）：fixture 关连接之前，池线程必须已经退干净。

    **不许 cancel_futures**：排队中的那一笔是被测对象（"放行后每角色各一条、A 先 B 后"），
    取消它等于把断言要的那行直接吞掉 —— 槽位不还、行不落，红得还看不出是谁的错。
    先 `wait_idle` 等任务收尾（done 回调归还槽位），再 join 线程。
    """
    assert scheduler.wait_idle(15), f"池没收干净，槽位还占着：{scheduler._queued}"
    scheduler._gen_pool.shutdown(wait=True)


def test_async_tick_enqueues_without_waiting_for_generation(conn) -> None:
    """tick 不等生成：模型还卡着时 tick 必须已经返回，放行后消息照常落库（不阻塞 + 不丢）。

    这条是验收"tick P95 <200ms"的硬性质版（单支用例留足 CI 抖动余量，但"比生成短一个
    量级"是硬的）：旧形状下模型卡住 = 整个调度线程陪它等，评估/补投/下一拍全部冻结。
    """
    gate, entered = threading.Event(), threading.Event()
    scheduler = _async_scheduler(
        conn, [_role()], _FakeModel(AIMessage(content="嗨")), gate, entered
    )
    try:
        utc, local = _now()
        t0 = time.monotonic()
        made = scheduler.tick_once(now_utc=utc, now_local=local)
        elapsed = time.monotonic() - t0
        assert made == 1, "判定与入队发生在 tick 内"
        assert elapsed < 1.0, f"tick 等了生成 {elapsed:.2f}s —— 生成应卡在池里"
        assert entered.wait(5), "池线程没开跑（提交没生效？）"
        # 模型还卡着：消息当然还没落库 —— "tick 返回 ≠ 已完成"的可观察面。
        assert conn.execute("SELECT COUNT(*) FROM agent_reachout").fetchone()[0] == 0

        gate.set()
        _drain(scheduler)
        rows = conn.execute("SELECT role_id FROM agent_reachout").fetchall()
        assert [r["role_id"] for r in rows] == ["active"], "放行后消息照常落库"
    finally:
        gate.set()
        _drain(scheduler)


def test_async_keeps_evaluating_other_roles_while_one_is_generating(conn) -> None:
    """A 卡在生成里时，B 的判定与入队**照常发生** —— 这正是"开口时机漂移"要治的病。

    旧形状：A 的几十秒把 tick 钉死，B 的条件判定排在 A 说完之后；新形状里同一段时间的
    第二个 tick 照常跑 —— B 入队成功即为证据。收尾顺带钉两条纪律：
    A 在飞时自己再触发一次**不重复入队**（per-role 去重）；放行后每角色各一条、
    A 先 B 后（单 worker 按入队序串行，`_queued` 队位在 finally 里归还）。
    """
    gate, entered = threading.Event(), threading.Event()
    second = RoleCard(
        role_id="second", role_name="第二角色", system_prompt="x", reachout_enabled=True
    )
    scheduler = _async_scheduler(
        conn, [_role(), second], _FakeModel(AIMessage(content="嗨")), gate, entered
    )
    try:
        # B 先按间隔档压住（刚"说过话"）：第一拍只有 A 该出手。
        _seed_last(conn, "second", minutes_ago=5)
        utc, local = _now()
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1  # A 入队并卡住
        assert entered.wait(5), "池线程没开跑"

        # 让 B 恰好在这一拍之间变成熟（删掉那条压档）：A 还卡在生成里。
        conn.execute("DELETE FROM agent_reachout WHERE role_id = 'second'")
        conn.commit()
        # A 在飞时自己再触发 → per-role 队位挡下；B 则被判定并入队 —— 评估没被 A 冻结。
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
        with scheduler._queued_guard:
            assert scheduler._queued == {"active", "second"}, scheduler._queued

        gate.set()
        _drain(scheduler)
        rows = [
            r["role_id"]
            for r in conn.execute("SELECT role_id FROM agent_reachout ORDER BY id").fetchall()
        ]
        assert rows == ["active", "second"], f"每角色一条且按入队序：{rows}"
    finally:
        gate.set()
        _drain(scheduler)


def test_stop_drains_the_pool_and_releases_every_slot(conn) -> None:
    """stop 后台收干净：排队的被取消（不落库），在飞的自己收尾，槽位与线程一个不留。

    取消路径正是 done 回调存在的理由 —— 被取消的任务**永远不会执行**，收尾若挂在任务
    自己身上，槽位就永久占死（下一个进程周期这个角色再也不会开口）。
    """
    gate, entered = threading.Event(), threading.Event()
    second = RoleCard(
        role_id="second", role_name="第二角色", system_prompt="x", reachout_enabled=True
    )
    scheduler = _async_scheduler(
        conn, [_role(), second], _FakeModel(AIMessage(content="嗨")), gate, entered
    )
    try:
        # 第一拍 A 卡在生成里；B 压档不触发。
        _seed_last(conn, "second", minutes_ago=5)
        utc, local = _now()
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
        assert entered.wait(5), "池线程没开跑"

        # 第二拍 B 成熟入队（排在 A 后面，单 worker 还没轮到它）。
        conn.execute("DELETE FROM agent_reachout WHERE role_id = 'second'")
        conn.commit()
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
        with scheduler._queued_guard:
            assert scheduler._queued == {"active", "second"}, scheduler._queued

        scheduler.stop()  # 取消排队的 B，在飞的 A 放它自己收尾
        gate.set()
        assert scheduler.wait_idle(15), f"槽位没收干净：{scheduler._queued}"
        scheduler._gen_pool.shutdown(wait=True)
        with scheduler._queued_guard:
            assert scheduler._queued == set(), f"取消的槽位泄漏：{scheduler._queued}"
        rows = [
            r["role_id"]
            for r in conn.execute("SELECT role_id FROM agent_reachout ORDER BY id").fetchall()
        ]
        assert rows == ["active"], f"取消的不落库、在飞的照落：{rows}"
        assert not any(t.is_alive() for t in scheduler._gen_pool._threads), "stop 之后池线程没退净"
    finally:
        gate.set()
        _drain(scheduler)


def test_in_flight_row_is_not_redelivered_by_the_next_tick(conn) -> None:
    """池线程刚落库、还没 `mark_delivered` 的那一行，补投不许碰 —— 否则同句进会话两遍。

    窗口是真的：`record_reachout`（commit）与 `mark_delivered` 之间隔着投递本身，
    补投的查询正好扫得到它。判据 = 角色在 `_queued` 内就跳过；投不成的行
    `delivered_at` 仍空，队位归还后的下一拍照投。
    """
    gate = threading.Event()  # 卡住投递，把窗口撑开
    entered = threading.Event()  # 池线程进了 deliver
    calls: list[str] = []

    def _deliver(role: object, text: str) -> str:
        calls.append(text)
        entered.set()
        gate.wait(10)
        return "thread-9"

    scheduler = ReachoutScheduler(
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="今天腰还酸吗")),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
        deliver=_deliver,
    )
    try:
        utc, local = _now()
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
        assert entered.wait(5), "池线程没进投递"
        row = conn.execute("SELECT delivered_at FROM agent_reachout").fetchone()
        assert row["delivered_at"] is None, "行已落库、投递未收口 —— 补投的查询正看得见它"

        # 同一时刻再拍：补投必须被在飞队位挡下（上一行就是它要补的欠账）。
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 0
        assert calls == ["今天腰还酸吗"], f"在飞的行被补投重了一份：{calls}"

        gate.set()
        assert scheduler.wait_idle(15)
        scheduler._gen_pool.shutdown(wait=True)
        assert len(calls) == 1, f"收口后不该再多投：{calls}"
        late = conn.execute("SELECT delivered_at FROM agent_reachout").fetchone()
        assert late["delivered_at"] is not None, "池线程自己那一投没写回 delivered_at"
    finally:
        gate.set()
        _drain(scheduler)


def test_file_event_is_not_replayed_for_a_role_waking_mid_flight(conn, tmp_path: Path) -> None:
    """上一批素材还在池里飞时，下一拍不许把同一批事件再播给刚醒的角色。

    `check_changes` 对挂起事件是**原样再报**（基线没推），所以异步形状下"生成几十秒"
    会让同一变化跨拍存活 —— 同步形状一个 tick 内就消费完，没有这个窗口。判据：
    醒来的第二个角色开口只能是别的由头（timer），事件消费权仍归在飞的那一批，
    收尾后基线照推（`pending_count` 归零）。
    """
    task_dir = tmp_path / "wd"
    task_dir.mkdir()
    gate, entered = threading.Event(), threading.Event()
    # B 第一拍**不在候选里**（file_event 豁免间隔档，_seed_last 压不住它）：靠开关中途放进来。
    second = RoleCard(
        role_id="second", role_name="第二角色", system_prompt="x", reachout_enabled=False
    )
    roles = [_role(), second]
    settings = _fw_settings(task_dir)
    scheduler = ReachoutScheduler(
        settings_provider=lambda: settings,
        roles=_Roles(roles),  # type: ignore[arg-type]
        model_resolver=_blocking_resolver(
            gate, entered, _FakeModel(AIMessage(content="目录有动静"))
        ),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )
    try:
        utc, local = _now()
        _prime_baseline(conn, settings, task_dir, utc)
        (task_dir / "季度报告.md").write_text("x", encoding="utf-8")
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1  # 只有 A：B 关着
        assert entered.wait(5), "池线程没开跑"

        # A 还在飞（基线未推、事件仍挂起），B 此刻被打开 —— 它面对的是一批"没人消费完"的旧事件。
        roles[1] = RoleCard(**{**second.model_dump(), "reachout_enabled": True})
        scheduler.tick_once(now_utc=utc, now_local=local)

        gate.set()
        _drain(scheduler)
        fired = {
            r["role_id"]: r["fired_by"]
            for r in conn.execute("SELECT role_id, fired_by FROM agent_reachout").fetchall()
        }
        assert fired.get("active") == "file_event", fired
        assert fired.get("second") != "file_event", f"同一批事件被跨拍重播了：{fired}"
        assert fw.pending_count(conn) == 0, "在飞那批收尾后基线没推（事件白挂着）"
    finally:
        gate.set()
        _drain(scheduler)


# -- 调度循环保命性（tick 抛错 → 留痕 → 下一拍仍跑）--------------------------------
#
# 「调度循环绝不能被一个错误打死」此前是**没有机器守护**的保命性质 —— 容错分支恰好
# 就是覆盖率缺口。`tick_interval` 测试缝让 `_loop` 的节拍可注入毫秒级，否则这条用例
# 要真等两个 30s 拍。


def test_loop_survives_a_throwing_tick_and_keeps_polling(conn, monkeypatch) -> None:
    """tick 抛错不杀循环：留一行 `reachout_tick_error`（带异常文本），下一拍照常跑。

    判据不是"循环没崩"（线程死了 `stop` 也看不出来），而是"抛错之后**又进了一次**
    tick" —— 用调用计数钉住；异常文本进 detail 是"角色找你了你却点不开"那族故障
    唯一的现场线索。
    """
    tracer = _Tracer()
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="嗨")),
        conn=conn,
        tracer=tracer,  # type: ignore[arg-type]
        tick_interval=0.02,
    )
    calls = {"n": 0}

    def flaky_tick(**_kw: object) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("桩里炸一下")
        return 0

    monkeypatch.setattr(scheduler, "tick_once", flaky_tick)
    scheduler.start()
    deadline = time.monotonic() + 5.0
    while calls["n"] < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    scheduler.stop(join_timeout=5)

    assert calls["n"] >= 2, "第一拍抛错后循环没再进第二拍 —— 保命性质破了"
    errors = [e for e in tracer.events if getattr(e, "event", "") == "reachout_tick_error"]
    assert errors, "抛错没留痕"
    assert "桩里炸一下" in str(errors[0].detail["error"]), errors[0].detail


def test_wait_idle_reports_timeout(conn) -> None:
    """放行前池没空 —— `wait_idle` 到时限如实返回 False（不是永远阻塞，也不是谎报收干净）。"""
    gate, entered = threading.Event(), threading.Event()
    scheduler = _async_scheduler(
        conn, [_role()], _FakeModel(AIMessage(content="嗨")), gate, entered
    )
    try:
        utc, local = _now()
        assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
        assert entered.wait(5)
        assert scheduler.wait_idle(timeout=0.2) is False, "生成还卡着，不该说收干净"
    finally:
        gate.set()
        _drain(scheduler)


def test_retry_tolerates_a_broken_catalog_read(conn) -> None:
    """补投查欠账时库/盘临时坏了 → 这一轮不补、返回 0，而不是把 tick 带崩。

    2026-10-30 起还要**留痕**：从前静默 return 0，"补投永远没跑"与"没有欠投"
    不可区分 —— 后端架构审计抓的正是这个不一致。
    """
    tracer = _Tracer()
    boom = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="x")),
        conn=conn,
        tracer=tracer,  # type: ignore[arg-type]
        deliver=lambda _r, _t: "thread-1",
    )
    orig = boom._conn

    class _BadCatalog:
        def execute(self, *_a: object, **_k: object) -> object:
            raise sqlite3.Error("catalog busy")

    object.__setattr__(boom, "_conn", _BadCatalog())
    try:
        assert boom._retry_undelivered(ME) == 0
    finally:
        object.__setattr__(boom, "_conn", orig)
    failed = [e for e in tracer.events if getattr(e, "event", "") == "reachout_retry_failed"]
    assert failed, "补投链路坏了没留痕 —— 静默 return 0 的旧形状回来了"
    assert "catalog busy" in str(getattr(failed[0], "detail", {}))


def test_retry_skips_deleted_cards_and_busy_threads_without_crashing(conn) -> None:
    """补投三分支：卡被删（RoleNotFound）跳过、会话正忙（deliver 回 None）留待下拍、
    投递抛异常只留痕不回滚别的角色 —— 三条都不能把补投整体打死。"""
    utc, _local = _now()
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text, state, created_at, user_id)"
        " VALUES ('active','主动角色','欠着的一句','unread',?,?)",
        ((utc - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"), ME),
    )
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text, state, created_at, user_id)"
        " VALUES ('active','主动角色','会忙的一句','unread',?,?)",
        ((utc - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"), ME),
    )
    conn.execute(
        "INSERT INTO agent_reachout (role_id, role_name, text, state, created_at, user_id)"
        " VALUES ('ghost','幽灵','卡没了','unread',?,?)",
        ((utc - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"), ME),
    )
    conn.commit()

    seen: list[str] = []
    tracer = _Tracer()

    def _deliver(role: object, text: str) -> str | None:
        seen.append(text)
        if text == "会忙的一句":
            return None  # 那条会话正在对话中
        if text == "欠着的一句":
            raise RuntimeError("投递炸了")  # 只留痕，别拖住别的
        return "thread-1"

    # 'ghost' 卡在 _Roles 里没有 → get 抛 RoleNotFound → 跳过。
    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]  只注册 active，ghost 找不到
        model_resolver=lambda _n: _FakeModel(AIMessage(content="x")),
        conn=conn,
        tracer=tracer,  # type: ignore[arg-type]
        deliver=_deliver,
    )
    fixed = scheduler._retry_undelivered(ME)
    assert fixed == 0, "两笔都该没补成（一笔抛、一笔忙），ghost 找不到"
    assert "ghost" not in "".join(seen)
    fails = [e for e in tracer.events if getattr(e, "event", "") == "reachout_deliver_failed"]
    assert fails, "投递抛异常没留痕"


def test_tick_recall_lands_the_message_and_burns_the_cooldown(conn) -> None:
    """recall 档真的落话时记冷却锚点（那一档的"说过一次了"只在这一刻成立）。"""
    add_item(conn, user_id=ME, bucket="active", text="用户上周说想学吉他。")
    scheduler = _scheduler(conn, [_role()], _FakeModel(AIMessage(content="你吉他学得咋样了")))
    utc, local = _now()
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1
    row = conn.execute("SELECT fired_by FROM agent_reachout WHERE role_id='active'").fetchone()
    assert row["fired_by"] == "recall"
    assert get_state(conn, "active", user_id=ME).recall_at is not None


def test_tick_bails_quietly_when_the_role_read_breaks(conn, monkeypatch) -> None:
    """读角色时库/盘坏了 → 这一轮不开口、返回 0，**不退整个调度**（下一轮重试）。"""

    class _BrokenRoles:
        def scoped(self, _user_id: str) -> _BrokenRoles:
            return self

        def list_roles(self) -> list[RoleCard]:
            raise sqlite3.OperationalError("database is locked")

    scheduler = ReachoutScheduler(
        inline_generation=True,
        settings_provider=lambda: _settings(),
        roles=_BrokenRoles(),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="不该发")),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )
    assert scheduler.tick_once() == 0


def test_tick_tolerates_an_unreadable_task_dir(conn, monkeypatch) -> None:
    """素材门控扫描时目录不可达 → 这一拍静默（事件不丢、下一拍重试），不把 tick 带崩。"""
    import rolecard_agent.features.reachout.scheduler as sched_mod

    task_dir = Path(".")
    monkeypatch.setattr(
        sched_mod,
        "check_changes",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("盘没挂好")),
    )
    scheduler, _settings_, _tracer = _file_scheduler(
        conn, [_role()], _FakeModel(AIMessage(content="目录有动静")), task_dir
    )
    utc, local = _now()
    # 判据是"没抛出来"：目录坏了这一拍不开口没关系，把调度打死才是事故。
    assert scheduler.tick_once(now_utc=utc, now_local=local) == 1


def test_pool_job_exception_is_traced_not_swallowed(conn) -> None:
    """池任务整体抛异常 → done 回调原样报 0（不推基线）且留 `reachout_failed` 一行。"""
    boom = ReachoutScheduler(
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="嗨")),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )

    def _explode(**_kw: object) -> int:
        raise RuntimeError("落库炸了")

    boom._generate_and_deliver = _explode  # type: ignore[method-assign]
    utc, local = _now()
    try:
        assert boom.tick_once(now_utc=utc, now_local=local) == 1
        assert boom.wait_idle(10), "任务没收尾"
        boom._gen_pool.shutdown(wait=True)
        errors = [e for e in boom._tracer.events if getattr(e, "event", "") == "reachout_failed"]
        assert errors, "池里的异常没留痕（池里无声消失比失败更难查）"
        assert conn.execute("SELECT COUNT(*) FROM agent_reachout").fetchone()[0] == 0
    finally:
        boom._gen_pool.shutdown(wait=True)


def test_submit_after_pool_close_returns_the_slot(conn) -> None:
    """关池与入队撞车的窄窗口：submit 抛 RuntimeError 时当场撤账，不给角色留永久占位。

    留着槽位 = 这个角色**再也不会开口**（每拍都被自己的幽灵队位挡下），而这正是
    那条永不复现的"她突然不说话了"的形态。
    """
    scheduler = ReachoutScheduler(
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="嗨")),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )
    scheduler.stop()  # 置旗 + 关池
    # 只留"池已关"这一个事实，绕开 tick 顶部的停机判据（生产里这就是 stop 与入队之间
    # 那点微秒级的撞车窗口）。
    scheduler._stopping = lambda: False  # type: ignore[method-assign]
    try:
        assert scheduler.tick_once() == 0
        assert scheduler._queued == set(), f"submit 失败没撤账：{scheduler._queued}"
    finally:
        scheduler._gen_pool.shutdown(wait=True)


# -- 时间列解析：两个调用点必须同一条判据（审计 P2，2026-12-27） ---------------------


def test_the_two_timestamp_call_sites_agree_on_malformed_input() -> None:
    """畸形串的行为**必须**一致 —— 这是"挪进 `base/`"存在的理由。

    从前 `features/reachout/triggers._parse_reachout_ts` 与
    `core/proactive/proactive_state._parse_ts` 是逐字相同的两条语句，分布在两个互不
    相识的层里：下一轮只改一处完全可能（一边补 `.strip()`、另一边没补），同一个库列
    就在两个调用点被解释成两种时刻。

    断言"两边都抛 `ValueError`"而不是"两边都给 `None`"：`strptime` 的异常自带"输入
    是什么形状"，吞成 `None` 会让调用点分不清"这一列是空的"与"这一列的值读不懂"。
    需要降级的调用点（`core/watch/file_watch.py`、`core/memory/__init__.py`）自己
    `except ValueError` —— 它们的降级策略本来就不同，所以策略留在调用点。
    """
    from rolecard_agent.core.proactive.proactive_state import _parse_ts
    from rolecard_agent.features.reachout.triggers import _parse_reachout_ts

    for raw in ("", None, 0):
        assert _parse_ts(raw) is None
        assert _parse_reachout_ts(raw) is None

    for raw in ("2026-12-27 06:30:00", "2026-01-01 00:00:00"):
        assert _parse_ts(raw) == _parse_reachout_ts(raw)
        parsed = _parse_ts(raw)
        assert parsed is not None and parsed.tzinfo is not None, "必须带时区，否则跨族比较静默算错"

    for raw in ("not-a-time", "2026-12-27", "2026/12/27 06:30:00"):
        with pytest.raises(ValueError):
            _parse_ts(raw)
        with pytest.raises(ValueError):
            _parse_reachout_ts(raw)


def test_parse_and_format_round_trip_through_one_format_constant() -> None:
    """读侧与写侧引同一个 `SQLITE_UTC_FORMAT`：写进去再读回来必须是同一个时刻。

    这条钉的是 `_fmt_ts` 那句注释记的实测事故：写侧传本地时刻、读侧按 UTC 解，
    `recall_at` 静默偏移 8 小时、冷却把回忆档多关一整天还不报错。
    """
    from rolecard_agent.base.timestamps import parse_sqlite_utc
    from rolecard_agent.core.proactive.proactive_state import _fmt_ts, _parse_ts

    moment = datetime(2026, 12, 27, 6, 30, 0, tzinfo=UTC)
    assert _fmt_ts(moment) == "2026-12-27 06:30:00"
    assert _parse_ts(_fmt_ts(moment)) == moment
    # 本地时刻先转 UTC：同一个物理时刻不该因为调用方用了 `datetime.now()` 而偏移
    local = moment.astimezone()
    assert parse_sqlite_utc(_fmt_ts(local)) == moment


def test_generation_job_abandons_before_generating_when_stopped(conn) -> None:
    """还没开跑的池任务看见停机旗就原样放弃（一条都不发，也不推任何账）。"""
    scheduler = ReachoutScheduler(
        settings_provider=lambda: _settings(),
        roles=_Roles([_role()]),  # type: ignore[arg-type]
        model_resolver=lambda _n: _FakeModel(AIMessage(content="嗨")),
        conn=conn,
        tracer=_Tracer(),  # type: ignore[arg-type]
    )
    scheduler._stop.set()
    try:
        produced = scheduler._generation_job(
            _role(), ME, "timer", "general", [], "", datetime.now(UTC)
        )
        assert produced == 0
        assert conn.execute("SELECT COUNT(*) FROM agent_reachout").fetchone()[0] == 0
    finally:
        scheduler._gen_pool.shutdown(wait=True)
