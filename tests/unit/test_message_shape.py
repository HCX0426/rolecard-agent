"""`core/agent/message_shape.py` 的形状判定（2026-12-27 从 `nodes.py` 抽出时补）。

为什么值得单独测：这六件事原先埋在 `nodes.py` 里，想验证"只有图零字算不算空响应"要先把
整张图装起来。抽出来之后，这里只喂消息对象，钉的是三条以前靠整仓门禁兜的口径：

  * `has_output` 看**原始形状**，不走 `text_of()` 压平 —— 否则"只有图、零字"的一轮会被
    误杀成空响应（`R28-06` 现场那条）。
  * `plain_message` 必须产出 `type == "AIMessage"`，分块类型直接落库就是界面上认不出的行。
  * `empty_stream_detail` 要把两种空分得开（流是空的 / 烧满预算没吐东西）。
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from rolecard_agent.core.agent.message_shape import (
    empty_stream_detail,
    has_output,
    history_has_image,
    latest_image_data_url,
    message_has_image,
    plain_message,
)


def _img(url: str = "data:image/png;base64,AAA") -> dict:
    return {"type": "image_url", "image_url": {"url": url}}


def test_只有图零字算产出():
    """R28-06 现场：多模态里非文本块本身就是产出，别看它带不带 text。"""
    assert has_output(HumanMessage(content=[_img()]))
    assert has_output(AIMessage(content=[{"type": "image", "source": {}}]))


def test_空白正文不算产出_但工具调用与思考算():
    assert not has_output(AIMessage(content="   \n\t"))
    assert not has_output(AIMessage(content=""))
    assert has_output(AIMessage(content="", tool_calls=[{"name": "x", "args": {}, "id": "1"}]))
    assert has_output(AIMessage(content="", additional_kwargs={"reasoning_content": "想过"}))


def test_残缺的工具调用不算产出():
    """参数被截断的半成品：路由看不见、序列化丢掉，落库就是个点开空白的气泡。"""
    message = AIMessage(content="")
    message.invalid_tool_calls = [{"name": "x", "args": "{", "id": "1", "error": "截断"}]
    assert not has_output(message)


def test_图片判定认块也认标记():
    assert message_has_image(HumanMessage(content=[_img()]))
    assert message_has_image(HumanMessage(content="看图", additional_kwargs={"has_image": True}))
    assert not message_has_image(HumanMessage(content="纯文字"))
    assert not history_has_image([HumanMessage(content="纯文字")])
    assert history_has_image([HumanMessage(content="纯文字"), HumanMessage(content=[_img()])])


def test_取最近一条带图消息的地址():
    older, newer = _img("data:image/png;base64,OLD"), _img("data:image/png;base64,NEW")
    messages = [
        HumanMessage(content=[older]),
        HumanMessage(content="中间一句"),
        HumanMessage(content=[newer]),
    ]
    assert latest_image_data_url(messages) == "data:image/png;base64,NEW"
    assert latest_image_data_url([HumanMessage(content="没有图")]) is None


def test_分块必须搬成普通消息():
    chunk = AIMessageChunk(content="你好", additional_kwargs={"reasoning_content": "想过"})
    message = plain_message(chunk)
    # 实测（langchain-core 1.6）：`AIMessageChunk.type` 返回的就是 `"AIMessageChunk"`，
    # 普通消息才是短名 `"ai"`。检查点与历史回放按这个字段分流，分块直接落库就是界面上
    # 一个认不出来的行 —— 这就是 `plain_message` 存在的理由。
    assert chunk.type == "AIMessageChunk", "前提变了：分块不再自称分块类型"
    assert message.type == "ai", "分块类型直接落库 = 界面上认不出来的行"
    assert type(message) is AIMessage
    assert message.content == "你好"
    assert message.additional_kwargs["reasoning_content"] == "想过"


def test_空流描述带上结束原因():
    """两种空要在日志里分得开：带 finish_reason=length 说明别去换问法，要动生成长度。"""
    message = AIMessage(content="", response_metadata={"finish_reason": "length"})
    detail = empty_stream_detail(message, blocks=3)
    assert "finish_reason=length" in detail
    assert "3 个块" in detail
