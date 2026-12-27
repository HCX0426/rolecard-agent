"""主动开口的「最近说过什么」两条取数（AST 实测：此前一次都没被调用或读取过）。

这两条是**同一批行**（`agent_reachout` 里她自己主动说过的原文）的两种用法，混用会出错：

  * `recent_reachout_lines` —— 渲染给她**看**：带指令措辞（"别重复"）、每条截 120 字。
  * `recent_own_texts` —— 喂给打分器的**语料**：全量原文，不截断。

两条各自的存在理由都写在 docstring 里，这里按那些理由钉住：
  1. 没有这一层，每次开口都是从零现编（实测同一天连发四条"花海/阳光/亮晶晶"）；
  2. 截断了就量不出整句复读 —— 反过来说，语料若被截，`repeat_score` 会把一条 300 字的
     逐字复读算成"只像一半"，该拦的不拦。
"""

from __future__ import annotations

from typing import Any

import pytest

from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.features.reachout import triggers
from rolecard_agent.features.reachout.triggers import (
    recent_own_texts,
    recent_reachout_lines,
)
from rolecard_agent.storage.db import bootstrap, connect

ME = DEFAULT_USER_ID
ROLE = "active"
OTHER_ROLE = "someone-else"
OTHER_USER = "not-me"


@pytest.fixture
def conn() -> Any:
    c = connect(":memory:")
    bootstrap(c, enabled_domains=())
    try:
        yield c
    finally:
        c.close()


def _seed(
    conn: Any,
    *texts: str,
    role_id: str = ROLE,
    user_id: str = ME,
) -> None:
    """按给定顺序落行（id 自增 = 时间序，两条判据都只按 id 排）。"""
    for text in texts:
        conn.execute(
            "INSERT INTO agent_reachout (role_id, user_id, role_name, text) VALUES (?, ?, ?, ?)",
            (role_id, user_id, ROLE, text),
        )
    conn.commit()


# --------------------------------------------------------- recent_reachout_lines


def test_recent_reachout_lines_are_rendered_oldest_first_with_the_ban_instruction(
    conn: Any,
) -> None:
    """正常臂：指令 + 按**时间正序**的条目，每条 `- 原文`。

    取的是"最近几条"（`ORDER BY id DESC LIMIT`），但渲染必须翻回正序：这份文本是给她读的
    上下文，"你上一条说了什么"紧挨着最末尾才自然；倒序摆出来，模型最先看到的是最旧的
    那句，最近的反而压在末尾（实测里她会照着**最上面**那句的句式继续写）。
    """
    _seed(conn, "第一句", "第二句", "第三句")
    text = recent_reachout_lines(conn, ROLE, user_id=ME)
    header, _, lines = text.partition("\n")
    assert "别重复" in header and "沿用它们的句式" in header
    assert lines.splitlines() == ["- 第一句", "- 第二句", "- 第三句"]


def test_recent_reachout_lines_is_empty_when_nothing_was_said(conn: Any) -> None:
    """边界（空表）：整段是**空串**，连指令一起不给。

    这里不能返回"只有指令、没有条目"的那半段：那等于指着空清单说"别重复下面这些"，
    模型只能把它当成人设的一部分去猜（同一个坑的另一面：记忆为空时指令不提"长期记忆"）。
    """
    assert recent_reachout_lines(conn, ROLE, user_id=ME) == ""


def test_recent_reachout_lines_keeps_only_the_latest_five(conn: Any) -> None:
    """边界：默认上限 `RECENT_CONTEXT_LIMIT = 5`，超出部分按**旧→新**方向丢掉。"""
    _seed(conn, *[f"第{i}句" for i in range(7)])
    lines = recent_reachout_lines(conn, ROLE, user_id=ME).splitlines()[1:]
    assert triggers.RECENT_CONTEXT_LIMIT == 5
    assert lines == ["- 第2句", "- 第3句", "- 第4句", "- 第5句", "- 第6句"]


def test_recent_reachout_lines_clips_each_line_and_drops_surrounding_space(conn: Any) -> None:
    """**判据存在的理由**：每条截 120 字（提示预算）+ 两侧空白去掉。

    不截的后果不是"上下文变长"而是**配额被一句话吃掉**：她的主动开口是整段散文，一条就能
    有几百字，五条原文会把这次调用的输入预算挤满（本地 8B 的上下文窗口本来就紧）。
    而截断位置必须落在条目**内层**：120 是"看得够认出句式"的长度，不是整段的上限。
    """
    long_text = "（她轻轻把窗帘拉开）" + "花海" * 100  # 远超 120 字
    _seed(conn, f"   {long_text}   ")
    (line,) = recent_reachout_lines(conn, ROLE, user_id=ME).splitlines()[1:]
    assert line == f"- {long_text.strip()[:120]}"
    assert len(line) == 2 + 120


def test_recent_reachout_lines_only_reads_this_roles_own_words(conn: Any) -> None:
    """**判据存在的理由**：按 (role_id, user_id) 取 —— 别的角色 / 别人收件箱里的话不许混进来。

    混进来的错法比"少一条"糟得多：她会拿**另一个角色**的口癖当自己的（跨角色串扰），
    或者把**别人**收件箱里的内容当"我说过的话"复述给当前用户（多租户 B2 的越权读）。
    两臂分开落行，只差一列，正好把"过滤条件漏了哪一列"钉出来。
    """
    _seed(conn, "我的话")
    _seed(conn, "另一个角色说的", role_id=OTHER_ROLE)
    _seed(conn, "别人收件箱里的", user_id=OTHER_USER)
    text = recent_reachout_lines(conn, ROLE, user_id=ME)
    assert text.splitlines()[1:] == ["- 我的话"]
    assert "另一个角色说的" not in text and "别人收件箱里的" not in text
    # 别的角色那条线自己读得到（不是行没落进去，而是过滤对了）
    assert "另一个角色说的" in recent_reachout_lines(conn, OTHER_ROLE, user_id=ME)


# ------------------------------------------------------------- recent_own_texts


def test_recent_own_texts_are_plain_texts_oldest_first(conn: Any) -> None:
    """正常臂：纯原文列表（无 `- `、无指令措辞），按时间正序，两侧空白去掉。"""
    _seed(conn, "  第一句  ", "第二句")
    assert recent_own_texts(conn, ROLE, user_id=ME) == ["第一句", "第二句"]


def test_recent_own_texts_is_empty_when_nothing_was_said(conn: Any) -> None:
    """边界（无记录）：空表，不是 `[""]`。

    空串元素会让打分器的语料多出一个"空文档"：它的 n-gram 集为空，Dice 分母随之为 0，
    算出来的相似度要么 0 要么炸 —— 无论哪种，都不是"她没说过话"该有的读数。
    """
    assert recent_own_texts(conn, ROLE, user_id=ME) == []


def test_recent_own_texts_keeps_the_whole_text_untruncated(conn: Any) -> None:
    """**判据存在的理由**：全量原文，**不截断** —— 与 `recent_reachout_lines` 的唯一分界。

    docstring 原话："截断了就量不出整句复读"。真库那次最狠的现场是一条 88 字逐字相同，
    正好卡在 120 以内；再长一点的复读（散文式开口常见）一旦被截到 120，两边就只剩
    相同的前缀，`repeat_score` 算出来的 Dice 会掉到门槛以下 —— 该换指令重生、甚至该
    不投递的那一条就发出去了。这条同时对照另一个函数：同一个 300 字，那边截、这边不截。
    """
    long_text = "（她凑近屏幕）" + "今天的花海亮晶晶" * 40
    assert len(long_text) > 300
    _seed(conn, long_text)
    assert recent_own_texts(conn, ROLE, user_id=ME) == [long_text]
    rendered = recent_reachout_lines(conn, ROLE, user_id=ME)
    assert len(rendered.splitlines()[1]) == 2 + 120


def test_recent_own_texts_drops_blank_rows(conn: Any) -> None:
    """边界（字段缺失的等价形态）：只有空白的行不进语料。

    `text` 是 NOT NULL 但可以是空串/空格（历史行、迁移来的行）。保留它等于给打分器一个
    零 gram 的文档；而在"她这一轮是不是在复读"这个问题上，空白行既不算证据也不算反证。
    """
    _seed(conn, "真话", "   ", "")
    assert recent_own_texts(conn, ROLE, user_id=ME) == ["真话"]


def test_recent_own_texts_uses_the_scoring_corpus_budget(conn: Any) -> None:
    """边界：默认上限 = `BG_LIMIT`（100），按旧→新方向丢；且同样只读本角色本人那一份。"""
    assert triggers.BG_LIMIT == 100
    _seed(conn, *[f"第{i}句" for i in range(105)])
    _seed(conn, "别的角色", role_id=OTHER_ROLE)
    texts = recent_own_texts(conn, ROLE, user_id=ME)
    assert len(texts) == 100
    assert texts[0] == "第5句" and texts[-1] == "第104句"
    assert "别的角色" not in texts
