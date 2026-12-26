"""送给模型的历史序列裁剪与深度注入落点（从 `nodes.py` 抽出，2026-12-27）。

为什么单独一个文件：这两件事只依赖消息的形状与 `base.text.text_of`，与图执行、
模型调用、工具运行都不沾 —— 是纯序列逻辑，值得按输入/输出直接测。此前它们埋在
1100 行的 `nodes.py` 里，改一处要通读整张图才知道有没有波及。

核心不变式：**绝不向供应商发出非法的消息序列**。`AIMessage(tool_calls=[...])`
与紧随其后的 `ToolMessage` 必须同进同出；`ToolMessage` 不能做历史起点；`SystemMessage`
由内核每次自己拼在最前面，历史里不能再留一条。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import SystemMessage, ToolMessage

from rolecard_agent.base.text import text_of


def _can_start_history(message: Any) -> bool:
    """这条消息能否作为送给模型的**历史起点**。

    ToolMessage 不行：它必须紧跟在带 `tool_calls` 的 AIMessage 之后，单独出现会被供应商
    判为非法消息序列（400），比"超窗"更难排查。SystemMessage 也不行：内核每次都在最前面
    自己拼一条，历史里再留一条就变成两条系统消息。
    """
    return not isinstance(message, (ToolMessage, SystemMessage))


def trim_history(messages: Sequence[Any], max_chars: int) -> tuple[list[Any], int]:
    """从最近往回保留历史，直到字符预算用完。返回 `(保留的消息, 丢弃的条数)`。

    ## 为什么必须做

    `state["messages"]` 只增不减（`add_messages` 的语义），而 `call_model` 把它**全量**
    拼进 prompt。单条消息有 8000 字上限，**轮次却没有上限** —— 几十轮之后必然超出后端
    上下文窗口，用户拿到的是一句"模型调用失败"，无从判断是历史太长。

    ## 截断点为什么不能随便选

    只按预算切会把历史切在任意位置：一旦起点落在 ToolMessage 上，就等价于"扔掉了发起
    这次调用的 AIMessage、却留下了结果"，消息序列不再合法，多数供应商会直接 400。
    所以按预算定出起点之后要**向前回退**（把更多上下文包含进来）到工具组的头部
    —— 宁可多留几条，也不发出非法序列，而且绝不会丢掉最后一条消息。

    `max_chars <= 0` = 不裁剪（显式关闭，供调试与"我很确定不会超窗"的场景）。
    """
    if max_chars <= 0 or not messages:
        return list(messages), 0
    total = 0
    start = len(messages)
    for i in range(len(messages) - 1, -1, -1):
        size = len(text_of(messages[i])) + 16  # +16：给角色/结构开销留个粗略余量
        if total + size > max_chars and start < len(messages):
            break
        total += size
        start = i
    # 回退到工具组头部：ToolMessage 必须与发起它的 AIMessage 同进同出。
    while start > 0 and not _can_start_history(messages[start]):
        start -= 1
    if not _can_start_history(messages[start]):
        # 只可能发生在首条本身非法（外部手工构造 / 迁移过来的历史）。这时**向前**推进到
        # 最近的一个合法位置：宁可多丢几条，也不把非法序列发出去。
        # 从 `start` 往后扫而不是从 0 扫 —— 往前找会重新把已丢弃的旧消息拉回来，破坏预算。
        advanced = next(
            (i for i in range(start, len(messages)) if _can_start_history(messages[i])), None
        )
        if advanced is None:
            return list(messages), 0
        start = advanced
    return list(messages[start:]), start


def depth_insert_at(history: Sequence[Any], depth: int) -> int:
    """深度注入的落点：倒数第 `depth` 条**之前**，必要时向前退到不会拆散工具消息组的位置。

    为什么落点要挑：`AIMessage(tool_calls=[...])` 与它后面那些 `ToolMessage` 必须严格相邻，
    中间插一条系统消息就等价于亲手造出非法消息序列（供应商 400，且只在"上一轮调过工具"
    这一轮才复现 —— 最难查的那种）。所以只允许落在"上一条不是发起工具调用的 AI 消息、
    下一条不是 ToolMessage"的位置；一路退到 0 都找不到，就退化成贴在开头那条 system 之后
    （位置差一点，但发出去的序列永远合法）。
    """
    index = max(0, min(len(history) - depth, len(history)))
    while index > 0:
        prev = history[index - 1]
        cur = history[index] if index < len(history) else None
        splits_tool_group = bool(getattr(prev, "tool_calls", None)) or isinstance(cur, ToolMessage)
        if not splits_tool_group:
            return index
        index -= 1
    return 0
