"""审计动作名的**运行时**那一半：词表外的名字照样留痕，但要留下警告。

（`base/audit.action_is_known` + `AuditTrail.log` 的守卫）

为什么这条判据存在（2026-12-27）：`action_is_known` 从前是全仓零调用的死代码 ——
门禁那条「审计动作词表」只做**静态**差分（`src/` 里的字面量 vs `AUDIT_ACTIONS`），
它看不见运行时拼出来的名字：`f"mcp:{sid}__{tool}"` 拼错一个下划线，差分照样绿，
审计表里却多出一条永远查不到的动作。

两臂都要钉，而且**方向相反**才是对的：
  * 词表外的动作**必须照样写进表** —— 审计是"这件事发生过"的证据，拒写等于把一个
    已发生的动作从历史里抹掉，那是比"名字不在词表里"重得多的错；
  * 但它**必须留下一条警告** —— 不警告就等于静默接受，拼错的词会一直攒下去。

只钉前一臂，等于给「以后谁把守卫改成拒写」开了绿灯；只钉后一臂，等于允许「警告了但
什么都没写」。两条一起才是这条判据的形状。
"""

from __future__ import annotations

import pytest

from rolecard_agent.base.audit import (
    AGENT_ACTOR,
    AUDIT_ACTIONS,
    AuditTrail,
    action_is_known,
    tool_audit,
)
from rolecard_agent.storage.db import connect


@pytest.fixture()
def conn(tmp_path):
    """一个带 `audit_log` 的最小库（列集与 `AUDIT_READ_COLUMNS` 对齐）。"""
    c = connect(tmp_path / "audit.db")
    c.execute(
        "CREATE TABLE audit_log ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, "
        "action TEXT, target TEXT, detail_json TEXT)"
    )
    c.commit()
    return c


def _actions(conn) -> list[str]:
    rows = conn.execute("SELECT action FROM audit_log ORDER BY id").fetchall()
    return [row[0] for row in rows]


class TestActionIsKnown:
    def test_a_listed_action_is_known(self) -> None:
        # 取一个确定在表里的名字，而不是写死某个词 —— 词表会长，硬写会过时。
        assert AUDIT_ACTIONS, "词表读出来是空的，这条尺子就没意义了"
        assert action_is_known(sorted(AUDIT_ACTIONS)[0])

    def test_a_dynamic_prefix_is_known(self) -> None:
        # 运行时拼出来的那一族（`mcp:{server}__{tool}`）按前缀放行。
        assert action_is_known("mcp:filesystem__read_file")

    def test_an_unlisted_name_is_not_known(self) -> None:
        assert not action_is_known("not_a_real_action")

    def test_the_prefix_must_be_exact(self) -> None:
        # 前缀放行不许变成「包含就行」：`x-mcp:` 不是 `mcp:`。
        assert not action_is_known("x-mcp:filesystem__read_file")


class TestUnlistedActionIsStillWrittenButWarns:
    def test_an_unlisted_action_lands_in_the_table(self, conn, capsys) -> None:
        AuditTrail(conn).log(actor=AGENT_ACTOR, action="typo_action", target="t1")
        assert _actions(conn) == ["typo_action"], "词表外的动作被拒写了 —— 那是丢历史"

    def test_an_unlisted_action_raises_a_warning(self, conn, capsys) -> None:
        AuditTrail(conn).log(actor=AGENT_ACTOR, action="typo_action", target="t1")
        err = capsys.readouterr().err
        # `logline` 的 warning 档走 stderr，格式 `[warning] [audit] [ts] text`
        assert "[warning]" in err and "[audit]" in err
        assert "typo_action" in err, "警告里得点名是哪个动作拼错了"

    def test_a_listed_action_says_nothing(self, conn, capsys) -> None:
        AuditTrail(conn).log(actor=AGENT_ACTOR, action=sorted(AUDIT_ACTIONS)[0], target="t1")
        out = capsys.readouterr()
        assert "[warning]" not in out.err, "词表里的动作不该被警告，否则天天喊狼来了"

    def test_the_mcp_family_does_not_warn(self, conn, capsys) -> None:
        AuditTrail(conn).log(actor=AGENT_ACTOR, action="mcp:filesystem__read_file", target="t1")
        assert "[warning]" not in capsys.readouterr().err

    def test_tool_audit_goes_through_the_same_guard(self, conn, capsys) -> None:
        # 工具侧那一层是薄壳，守卫必须在同一处生效 —— 两条入口一个拦一个不拦才是真事故。
        tool_audit(conn, "typo_from_tool", "t1")
        assert _actions(conn) == ["typo_from_tool"]
        assert "typo_from_tool" in capsys.readouterr().err

    def test_no_conn_still_skips_quietly(self, capsys) -> None:
        # `conn=None`（测试 / 没库的环境）本来就不留痕，也不该因为守卫多喊一声。
        AuditTrail(None).log(actor=AGENT_ACTOR, action="typo_action")
        assert capsys.readouterr().err == ""
