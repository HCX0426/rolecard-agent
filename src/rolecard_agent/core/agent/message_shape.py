"""消息形状判定（从 `nodes.py` 抽出，2026-12-27）。

为什么单独一个文件：这六件事只读消息对象上的字段，不调模型、不碰图、不碰工具，也不读
`KernelContext` —— 给一个消息进来、给一个判词或字符串出去。此前它们埋在 `nodes.py` 里，
想验证"只有图零字算不算空响应"要先把整张图装起来。

两条口径写在这里，因为它们是这组函数被分开的理由：

  * **判据看原始形状，不看压平后的串**。`content` 可能是 `str`，也可能是多模态块列表；
    `text_of()` 压平会把"只有图、零字"的一轮误判成空响应。
  * **分块不是消息**。`AIMessageChunk` 是 `AIMessage` 的子类但 `type` 不同，检查点序列化与
    历史回放都按消息类型分流 —— 所以流结束后必须搬成一条普通 `AIMessage` 再提交。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk


def message_has_image(message: Any) -> bool:
    """这条消息是否携带图片：多模态 content 块（type=image_url/image），或
    `_user_message` 打的 `additional_kwargs.has_image` 标记。两条都认，兼容不同供应商形态。"""
    if (getattr(message, "additional_kwargs", None) or {}).get("has_image"):
        return True
    content = getattr(message, "content", None)
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and (
                part.get("type") in ("image_url", "image") or "image_url" in part
            ):
                return True
    return False


def history_has_image(messages: Sequence[Any]) -> bool:
    """本轮模型**实际能看到**的历史里是否含图片——决定要不要注入图像接地规则。
    用裁剪后的 history 判定，而不是全量 state：图已被裁掉时规则不该白占额度。"""
    return any(message_has_image(m) for m in messages)


def latest_image_data_url(messages: Sequence[Any]) -> str | None:
    """从历史里取**最近一条**带图消息的 data URL（反向图搜的输入）。找不到 → None。
    兼容两种形态：`image_url.url` 块，或 additional_kwargs 里直接存的 image 字符串。"""
    for m in reversed(list(messages)):
        content = getattr(m, "content", None)
        if isinstance(content, list):
            for part in reversed(content):
                if isinstance(part, dict) and part.get("type") in ("image_url", "image"):
                    url = (part.get("image_url") or {}).get("url")
                    if isinstance(url, str) and url:
                        return url
    return None


def has_output(message: Any) -> bool:
    """这一轮到底**产出了东西**没有 —— 空响应那两条判据的共同出处（`R28-06`）。

    算产出的三种，各有各的下游：能给用户看的正文（多模态里的非文本块**本身就是**产出，
    不看它带不带 `text`）、能驱动下一步的 `tool_calls`（`route_after_model` 只认它）、
    能在思考面板里回放的 `reasoning_content`（`message_view` 随消息一起回吐，正文空的
    思考轮点得开）。

    不算产出的：空白正文（全空格/换行 = 界面什么都不显示）、`invalid_tool_calls`
    （参数被截断的半成品 —— 路由看不见它，`convert_to_openai_messages` 又把它整个丢掉，
    下一轮模型连"上次想调什么"都看不到；落库就是一个点开什么都没有的气泡）。

    形状不用防：`content` 由 pydantic 校验成 `str | list[str | dict]`（实测传 int/dict 直接
    ValidationError），所以这里只认这几支。判据看的是**原始形状**，不是 `text_of()` 压平后的
    串 —— 走那条会把"只有图、零字"的一轮误杀成空响应。
    """
    content = getattr(message, "content", None)
    for part in content if isinstance(content, list) else [content]:
        if isinstance(part, dict):
            if part.get("type") != "text" or str(part.get("text") or "").strip():
                return True
        elif isinstance(part, str) and part.strip():
            return True
    if getattr(message, "tool_calls", None):
        return True
    return bool((getattr(message, "additional_kwargs", None) or {}).get("reasoning_content"))


def empty_stream_detail(message: Any, blocks: int) -> str:
    """给日志的形状描述（界面那句人话由 `turn.EMPTY_STREAM_DETAIL` 负责）。

    两种空在日志里必须分得开：一个是"流是空的"，一个是"跑了、烧了 token、没吐东西"。
    后者带 `finish_reason` —— 现场那条就是 `length`，它同时说明**别去换问法**（换什么问法
    都会烧满预算），要动的是生成长度或模型本身。
    """
    reason = (getattr(message, "response_metadata", None) or {}).get("finish_reason") or "未知"
    invalid = len(getattr(message, "invalid_tool_calls", None) or [])
    tail = f"，另有 {invalid} 个残缺的工具调用" if invalid else ""
    return (
        f"模型返回了空响应（来了 {blocks} 个块，正文空、无工具调用、无思考{tail}，"
        f"finish_reason={reason}）"
    )


def plain_message(chunk: AIMessageChunk) -> AIMessage:
    """分块 → 一条普通的 AI 消息（搬字段，不是转类型）。

    `AIMessageChunk` 是 `AIMessage` 的子类，看着能直接用 —— 但它的 `type` 是
    `"AIMessageChunk"`，而检查点序列化与历史回放都按消息类型分流，存进去就是界面上一个
    认不出来的行。langchain-core 1.6 没有 `.message` 那个属性，所以自己搬。
    """
    return AIMessage(
        content=chunk.content,
        additional_kwargs=dict(chunk.additional_kwargs or {}),
        response_metadata=dict(chunk.response_metadata or {}),
        tool_calls=list(chunk.tool_calls or []),
        invalid_tool_calls=list(chunk.invalid_tool_calls or []),
        usage_metadata=chunk.usage_metadata,
        name=chunk.name,
    )
