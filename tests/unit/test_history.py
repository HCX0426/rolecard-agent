"""深度注入落点：`depth_insert_at` 的直接测试。

这个函数从 `nodes.py` 抽出来时**零覆盖**（2026-12-27 审计实测：`rg depth_insert_at tests` 为空），
而它守的是一条只在特定轮次才炸的不变式 —— "上一轮调过工具"时插错位置，供应商就 400。
零覆盖意味着这条不变式一直没被任何东西钉住，改一行就可能悄悄失效。
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from rolecard_agent.core.agent.history import depth_insert_at


def _ai(text: str) -> AIMessage:
    return AIMessage(content=text)


def _human(text: str) -> HumanMessage:
    return HumanMessage(content=text)


def _tool_call_ai(text: str = "") -> AIMessage:
    return AIMessage(content=text, tool_calls=[{"name": "t", "args": {}, "id": "c1"}])


def test_depth_counts_back_from_the_end() -> None:
    """`depth=1` 落在最后一条之前 —— 这是"贴在第 N 轮回复上方"的常规形状。"""
    history = [_human("一"), _ai("二"), _human("三"), _ai("四")]
    assert depth_insert_at(history, 1) == 3
    assert depth_insert_at(history, 2) == 2


def test_depth_beyond_length_clamps_to_the_front() -> None:
    """depth 比历史还长 ⇒ 落到最前面（不许算出负下标或越界）。"""
    history = [_human("一"), _ai("二")]
    assert depth_insert_at(history, 99) == 0


def test_zero_depth_means_after_the_last_message() -> None:
    """`depth=0` = 插在末尾之后（落点等于长度）。"""
    history = [_human("一"), _ai("二")]
    assert depth_insert_at(history, 0) == 2


def test_never_splits_a_tool_group() -> None:
    """落点若会拆散"发起工具调用的 AI 消息 + 紧随其后的 ToolMessage"，就向前退。

    这是整个函数存在的理由：中间插一条 system 等于亲手造非法序列，供应商 400，
    而且只在"上一轮调过工具"这一轮才复现。
    """
    history = [
        _human("问"),
        _tool_call_ai(),  # 带 tool_calls 的 AI
        ToolMessage(content="结果", tool_call_id="c1"),
        _ai("答"),
    ]
    # depth=4 = 最前面（human 之前），天然合法。
    assert depth_insert_at(history, 4) == 0
    # depth=3 = 落在 tool_call_ai 之前 —— 它前面是 human，合法。
    assert depth_insert_at(history, 3) == 1
    # depth=2 = 落在 ToolMessage 之前 = 拆组 ⇒ 退到 1（工具组之前）。
    assert depth_insert_at(history, 2) == 1
    # depth=1 = 落在最后一条 AI 之前。判据是「前一条带 tool_calls」或「当前是 ToolMessage」，
    # 这里前一条是 ToolMessage（不带 tool_calls）、当前是 AIMessage ⇒ 不算拆组，落在 3。
    # 这一条钉住的是判据的**实际边界**：ToolMessage 之后插入是允许的，只有 ToolMessage
    # **之前**插入才会被拒（那会把工具组切开）。
    assert depth_insert_at(history, 1) == 3


def test_falls_back_to_the_very_front_when_no_legal_gap_exists() -> None:
    """整条历史都是工具组（没有合法缝隙）⇒ 退化成 0，而不是抛错或返回非法位置。

    位置差一点可以接受，发出去的序列永远合法才是硬要求。
    """
    history = [
        _tool_call_ai(),
        ToolMessage(content="结果", tool_call_id="c1"),
    ]
    assert depth_insert_at(history, 1) == 0


def test_system_message_at_the_front_is_a_legal_landing_spot() -> None:
    """开头是 system 时，落点 0 合法（system 之后插入不拆任何组）。"""
    history = [SystemMessage(content="你是…"), _human("问"), _ai("答")]
    # depth=2 落在 human 之前（system 与 human 之间）—— 合法缝隙，不必退。
    assert depth_insert_at(history, 2) == 1
    # depth=3 = 落在 system 之前（0）—— 也是合法位置。
    assert depth_insert_at(history, 3) == 0
