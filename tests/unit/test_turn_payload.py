"""一轮用户消息的请求形状与构造（`api/routers/_turn_payload.py`，2026-12-27 抽出时补）。

这两件跑在**每一次发送**的入口上，而此前 `tests/` 里没有任何一处直接调用它们
（`test_nodes.py` 里那条是复刻、不是调用）。两条口径因此从来没被钉住：

  * 空消息且没图 = 无效轮次，必须在校验期就拒 —— 否则"点发送无事发生"；
  * 纯图零字是**合法**的（用户只发一张图），但必须带上 `has_image`，内核靠它判"这一轮含图"。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from rolecard_agent.api.routers._turn_payload import (
    EMPTY_TURN_DETAIL,
    IMAGE_B64_LIMIT,
    ChatMessage,
    user_message,
)
from rolecard_agent.api.routers.sessions._history import EditMessageBody
from rolecard_agent.config import Settings

DATA_URL = "data:image/png;base64,AAA"


def test_空消息且没图_校验期就拒():
    with pytest.raises(ValidationError, match="message 为空且未附图片"):
        ChatMessage(thread_id="t", message="   ")


def test_纯图零字是合法轮次():
    body = ChatMessage(thread_id="t", message="", image=DATA_URL)
    assert body.message == ""
    assert body.image == DATA_URL


def test_校验器必须能看到图片字段_不能是字段级校验器():
    """回归锁：`field_validator("message")` 按声明顺序跑，那时 `info.data` 里还没有 `image`
    （实测空 dict），纯图零字会被当成空消息拒掉 —— 用户只发一张图就是 422。"""
    # 纯空白正文 + 有图：必须过。换成字段级校验器这条会红。
    assert ChatMessage(thread_id="t", message="  \n ", image=DATA_URL).message == "  \n "


def test_图片上限按_base64_放大_且与配置同源():
    # 上限不是抄来的数字：原始上限的唯一出处是 config.Settings.max_image_bytes。
    expected = int(Settings.model_fields["max_image_bytes"].default) * 4 // 3
    assert expected == IMAGE_B64_LIMIT


def test_纯文本消息不带图():
    msg = user_message("你好", None, created_at="2026-12-27T00:00:00Z")
    assert msg.content == "你好"
    assert msg.additional_kwargs == {"created_at": "2026-12-27T00:00:00Z"}


def test_带图消息是多模态块_并打上_has_image():
    # has_image 不是给供应商看的，是给内核判"这一轮含图"用的。
    msg = user_message("看图", DATA_URL, created_at="2026-12-27T00:00:00Z")
    assert isinstance(msg.content, list)
    assert msg.content[0] == {"type": "text", "text": "看图"}
    assert msg.content[1] == {"type": "image_url", "image_url": {"url": DATA_URL}}
    assert msg.additional_kwargs["has_image"] is True
    assert msg.additional_kwargs["created_at"] == "2026-12-27T00:00:00Z"


# ------------------------------------------------------------------ 编辑重生成的请求体
# `EditMessageBody` 与 `ChatMessage` 是**同一条判据的两处入口**（发送 / 编辑）。编辑那条从前
# 是 `field_validator("content")`，而字段校验器按声明顺序跑 —— `content` 排在 `image` 前面，
# 跑到那里 `image` 还没解析，于是"清空文字、只保留原图"的编辑被当成空消息 422 拒掉，而同一
# 形状的 /api/chat 请求是放行的。下面三条钉住：放行、照旧拒、以及两处文案同源。


def test_编辑请求_纯图零字是合法的():
    body = EditMessageBody(message_id="m1", content="", image=DATA_URL)
    assert body.content == ""
    assert body.image == DATA_URL


def test_编辑请求_既没字也没图仍然拒():
    """别把判据改没了：两样都空仍然是无效编辑（纯空白也一样）。"""
    with pytest.raises(ValidationError, match="message 为空且未附图片"):
        EditMessageBody(message_id="m1", content="", image=None)
    with pytest.raises(ValidationError, match="message 为空且未附图片"):
        EditMessageBody(message_id="m1", content="  \n ", image="   ")


def test_两条入口的判据文案同源():
    """两处必须拿**同一句**话 —— 同一个毛病被拒成两种说法，就是又开了第二个事实面。

    比对的是抛出来的文本本身，而不是"两边各自匹配某个正则"：文案各自改写时后者仍然会绿，
    而那正是要防的漂移。
    """
    with pytest.raises(ValidationError) as chat_exc:
        ChatMessage(thread_id="t", message="")
    with pytest.raises(ValidationError) as edit_exc:
        EditMessageBody(message_id="m1", content="")

    def first_message(exc: ValidationError) -> str:
        return str(exc.errors()[0]["msg"])

    assert first_message(chat_exc.value) == first_message(edit_exc.value)
    assert EMPTY_TURN_DETAIL in first_message(edit_exc.value)
