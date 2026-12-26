"""工具循环计数 `consecutive_same_calls`（2026-12-27 从 `nodes.py` 抽出时补）。

此前 `test_nodes.py` 只断言 `execute_tools` 吐 `TOOL_LOOP_BREAK`，计数本身从没被直接测过：
往回数到哪儿停、工具结果行算不算间隔、参数顺序算不算同一次 —— 这三条才是熔断的全部逻辑，
断言一句"吐了那句话"是覆盖不到它们的。
"""

from __future__ import annotations

import datetime

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from rolecard_agent.core.agent.tool_repeat import (
    MAX_REPEATED_TOOL_CALLS,
    TOOL_LOOP_BREAK,
    consecutive_same_calls,
)

CALL = {"name": "search", "args": {"q": "x"}, "id": "1"}


def _ai(*calls: dict) -> AIMessage:
    return AIMessage(content="", tool_calls=list(calls))


def _tool() -> ToolMessage:
    return ToolMessage(content="ok", tool_call_id="1")


def test_首次调用算一次():
    assert consecutive_same_calls([], CALL) == 1
    assert consecutive_same_calls([HumanMessage(content="找一下")], CALL) == 1


def test_工具结果行不算间隔_循环一路数上去():
    history = [
        HumanMessage(content="找"),
        _ai(CALL),
        _tool(),
        _ai(CALL),
        _tool(),
        _ai(CALL),  # 本次：调用方总是把它放在末尾，函数从倒数第二条往回数
    ]
    assert consecutive_same_calls(history, CALL) == 3
    assert MAX_REPEATED_TOOL_CALLS <= 3, "三条就是熔断线，这条与常量必须一致"


def test_参数顺序不同算同一次_值不同算不同():
    # 调用方把**本次**放在 `messages` 末尾（`execute_tools` 就是这么调的），函数从倒数第二条
    # 往回数；所以这里的历史必须是 […, 本次] 的形状。
    history = [_ai({"name": "search", "args": {"q": "x"}, "id": "9"}), _ai(CALL)]
    assert consecutive_same_calls(history, CALL) == 2
    # 参数值不同就是不同的调用，哪怕工具名一样。
    other = {"name": "search", "args": {"q": "y"}, "id": "3"}
    assert consecutive_same_calls([_ai(CALL), _ai(other)], other) == 1


def test_换工具或换意图就停_不跨用户回合累加():
    # 中间那条 AI 轮调的是别的工具 → 那之后属于新意图，不再往回数。
    history = [
        _ai(CALL),
        _tool(),
        _ai({"name": "fetch", "args": {}, "id": "2"}),
        _tool(),
        _ai(CALL),
    ]
    assert consecutive_same_calls(history, CALL) == 1


def test_用户消息截断循环计数():
    history = [
        _ai(CALL),
        _tool(),
        HumanMessage(content="换个说法再找"),
        _ai(CALL),
        _tool(),
        _ai(CALL),
    ]
    assert consecutive_same_calls(history, CALL) == 2, "用户插进来之后不该再把上一段算上"


def test_不可序列化的参数不抛异常():
    # 它跑在工具执行前，抛异常会盖掉本来的循环检测。
    call = {"name": "wait", "args": {"until": datetime.date(2026, 12, 27)}, "id": "1"}
    assert consecutive_same_calls([], call) == 1


def test_熔断回话让模型停手而不是换工具():
    assert "不要再调用任何工具" in TOOL_LOOP_BREAK
    assert str(MAX_REPEATED_TOOL_CALLS) in TOOL_LOOP_BREAK
