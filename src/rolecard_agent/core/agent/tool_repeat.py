"""工具循环的计数（从 `nodes.py` 抽出，2026-12-27）。

为什么单独一个文件：它只沿消息序列往回数「同一个工具 + 同一份参数」出现了几次，
不调模型、不跑工具、不读 `KernelContext`。此前埋在 `nodes.py` 里，而 `test_nodes.py`
只断言 `execute_tools` 吐 `TOOL_LOOP_BREAK` —— 计数本身（往回数到哪儿停、工具结果行
算不算间隔）从来没被直接测过。

口径写在这里，因为它是这组函数的全部难点：**只沿最近的连续工具循环回溯**
（AI 带该调用 → Tool 结果 → AI 带该调用 → …）。遇到不带该调用的 AI 消息、或用户消息就停 ——
那之后属于新的用户意图，同样一次调用不该被算成循环。

为什么必须熔断（审查报告 P0-1 的配套）：实测 8B 模型在「插件停用」用例里会幻觉式地反复
调用同一个被拒工具，每次约 12s，一直转到步数上限（300 秒白转，评测 authz-001）。熔断不是
修模型，是给**一轮对话**一个可预期的上界 —— 所以那句回话要模型**停手去回答**，不是让它换个工具再试。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import ToolMessage

MAX_REPEATED_TOOL_CALLS = 3

TOOL_LOOP_BREAK = (
    f"检测到循环：同一个工具（同参数）已连续调用 {MAX_REPEATED_TOOL_CALLS} 次。"
    "不要再调用任何工具 —— 直接回答用户，说明当前做不到这件事与原因。"
)


def _call_key(call: Any) -> tuple[str, str]:
    """一次调用的身份：工具名 + **规范化后**的参数。

    参数走 `json.dumps(sort_keys=True)`：字典顺序不是语义，`{"a":1,"b":2}` 与
    `{"b":2,"a":1}` 是同一次调用。`default=str` 兜住不可 JSON 化的值（日期、Path 等）——
    不兜的话这里会抛异常，而它跑在工具执行前，异常会盖掉本来的循环检测。
    """
    return (
        str(call.get("name", "")),
        json.dumps(call.get("args") or {}, sort_keys=True, default=str),
    )


def consecutive_same_calls(messages: list[Any], call: dict[str, Any]) -> int:
    """最近（含本次）连续多少次要求调用「同一个工具 + 同一份参数」。

    返回 ≥1（本次本身算一次）。调用方拿它与 `MAX_REPEATED_TOOL_CALLS` 比。

    **`messages` 的末条应当就是本次调用所在的那条消息**：`execute_tools` 传的是
    `state["messages"]`，末条是模型刚产出的、带着这些 `tool_calls` 的 AIMessage。函数从
    倒数第二条往回数、末条只看作"本次"；调用方若传了不含本次的历史，本次会被算两遍。
    """
    key = _call_key(call)
    count = 1
    for message in reversed(messages[:-1]):
        if isinstance(message, ToolMessage):
            continue  # 工具结果行：循环的"间隔"，跳过继续往回数
        tool_calls = getattr(message, "tool_calls", None) or []
        if key in {_call_key(c) for c in tool_calls}:
            count += 1
            continue
        break  # 出现了别的意图（用户消息 / 不带该调用的 AI 轮）→ 停止回溯
    return count
