"""花钱/出机那三发探测原语（`probe_chat` / `probe_tool_capability` / `probe_vision_with_image`）。

与 `test_model_probe.py` 的分工：那一份钉 `probe()` 的**门禁**（不点名就不花钱、目录声明
了模态就不再发图）；这一份直接打在三个原语上，钉它们**自己的**返回值口径。这些口径在
`probe()` 的用例里只能间接看到一臂，一旦原语改了判据，`probe()` 那几条仍然可能绿。

三条承重的口径：

  1. **失败是 `None` 不是 `False`**（`probe_chat` 例外，它问的是"这把 key 还能不能花"，
     `bool` 是它的返回值类型）：写回 `False` 有代价 —— `call_model` 从此不给这个模型绑
     工具，一个健康模型被一次连不上误标成"不支持"，比不测更难查；
  2. **有内容但没调工具 = 不知道**，只有"又没内容又没 tool_calls"才算确定的否；
  3. **全部走假 httpx**，一次真请求都不发（视觉那条尤其：它发的是图片，是红线动作）。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from rolecard_agent.core.probes import model_probe
from rolecard_agent.core.probes.model_probe import (
    ProbeTarget,
    probe_chat,
    probe_tool_capability,
    probe_vision_with_image,
)


class _Response:
    """假响应：`payload` 给 `Exception` 时 `json()` 抛它（模拟"返回不是 JSON"）。"""

    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = (
            json.dumps(payload, ensure_ascii=False)
            if isinstance(payload, (dict, list))
            else str(payload)
        )

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _Fake:
    """只替掉 `httpx.post`（三个原语都只发 POST），`get` 留着不动。"""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.reply: _Response | Exception = _Response({"choices": []})

    def post(
        self,
        url: str,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 0,
        **kwargs: object,
    ) -> _Response:
        self.posts.append((url, json or {}, headers or {}))
        self.kwargs = kwargs
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> _Fake:
    import httpx

    stub = _Fake()
    monkeypatch.setattr(httpx, "post", stub.post)
    return stub


def _target(**over: Any) -> ProbeTarget:
    base = {
        "provider": "siliconflow",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key": "sk-shared",
        "model": "Qwen/Qwen3-VL-30B-A3B-Instruct",
    }
    base.update(over)
    return ProbeTarget(**base)  # type: ignore[arg-type]


def _choices(message: object) -> _Response:
    return _Response({"choices": [{"message": message}]})


# ------------------------------------------------------------------ probe_chat


def test_probe_chat_success_spends_exactly_one_minimal_call(fake: _Fake) -> None:
    fake.reply = _choices({"content": "通"})
    assert probe_chat(_target()) == (True, "")
    url, body, headers = fake.posts[0]
    assert url == "https://api.siliconflow.cn/v1/chat/completions"
    # 只读、扣极少量配额：这两格是"这一发有多便宜"的唯一保证。
    assert body["max_tokens"] == 64 and body["temperature"] == 0
    assert "tools" not in body  # 工具要额外点名，连通性探测不许顺手带上
    assert headers == {"Authorization": "Bearer sk-shared"}
    # 带凭据的请求不许经手系统代理（R26-43），由 `base/outbound` 补的 kwargs。
    assert fake.kwargs["trust_env"] is False


def test_probe_chat_quota_error_is_a_false_with_the_backend_sentence(fake: _Fake) -> None:
    """欠费只有真请求问得出来（`/models` 照回 200）—— 这句话要原样带给调用方。"""
    fake.reply = _Response({"error": "余额不足"}, status_code=402)
    ok, error = probe_chat(_target())
    assert ok is False
    assert error.startswith("HTTP 402：") and "余额不足" in error


def test_probe_chat_network_failure_is_a_false_not_an_exception(fake: _Fake) -> None:
    import httpx

    fake.reply = httpx.ConnectTimeout("timed out")
    assert probe_chat(_target()) == (False, "ConnectTimeout: timed out")


def test_probe_chat_rejects_a_200_without_choices(fake: _Fake) -> None:
    """端点回了 200，但 `choices` 不是列表 —— 光能连上不代表能对话，这句要原样带给用户。

    形状判据在 `_chat_completion` 里（不是 `probe_chat` 自己判），所以这条同时钉住
    "连通性探测也走同一份形状校验"：别为了只看 HTTP 码而在 `probe_chat` 里另起一条请求。
    """
    fake.reply = _Response({"choices": "nope"})
    ok, error = probe_chat(_target())
    assert ok is False and error == "返回里没有 choices"


# ------------------------------------------------------- probe_tool_capability


def test_probe_tool_capability_yes_means_tool_calls_in_the_reply(fake: _Fake) -> None:
    fake.reply = _choices({"tool_calls": [{"id": "c1", "type": "function"}]})
    assert probe_tool_capability(_target()) == (True, "")
    _url, body, _headers = fake.posts[0]
    assert body["tools"][0]["function"]["name"] == "probe_get_time"
    assert body["tool_choice"] == "auto"


def test_probe_tool_capability_no_is_reserved_for_an_empty_reply(fake: _Fake) -> None:
    """确定的否只有一种：**又没内容又没 tool_calls**（某些云端 VLM 一附工具就返回空）。"""
    fake.reply = _choices({"tool_calls": [], "content": None})
    assert probe_tool_capability(_target()) == (False, "")
    fake.reply = _choices({"content": ""})
    assert probe_tool_capability(_target()) == (False, "")


def test_probe_tool_capability_answered_without_the_tool_is_unknown(fake: _Fake) -> None:
    """有内容没调工具 = 不知道：它完全可以只是直接回答。写回 False 会误杀能用的模型。"""
    fake.reply = _choices({"content": "现在下午三点，不过我没调工具。"})
    assert probe_tool_capability(_target()) == (None, "")


def test_probe_tool_capability_transport_and_shape_failures_are_unknown(fake: _Fake) -> None:
    """连不上、超时、500、返回不是 JSON —— 一条都不是"不支持"，全是 `None` + 原因。"""
    import httpx

    cases: list[tuple[object, str]] = [
        (httpx.ReadTimeout("read timed out"), "ReadTimeout"),
        (_Response({"detail": "boom"}, status_code=500), "HTTP 500"),
        (_Response(ValueError("no json")), "返回不是 JSON"),
        (_Response({"data": []}), "返回里没有 choices"),
    ]
    for reply, marker in cases:
        fake.reply = reply  # type: ignore[assignment]
        verdict, error = probe_tool_capability(_target())
        assert verdict is None, (marker, verdict)
        assert marker in error, (marker, error)


# --------------------------------------------------- probe_vision_with_image


def test_probe_vision_with_image_uploads_the_miniature_and_reads_the_answer(fake: _Fake) -> None:
    fake.reply = _choices({"content": "红色"})
    assert probe_vision_with_image(_target()) == (True, "")
    _url, body, _headers = fake.posts[0]
    content = body["messages"][0]["content"]
    kinds = [part["type"] for part in content]
    assert kinds == ["text", "image_url"]
    url = content[1]["image_url"]["url"]
    # 发出去的必须是那张现场构造的 16×16 纯色图，不是任何用户内容。
    assert url.startswith("data:image/png;base64,")
    assert url.split(",", 1)[1] == model_probe._MINIATURE_PNG
    assert "tools" not in body  # 视觉探测不带工具：两件事各花各的配额


def test_probe_vision_with_image_rejected_image_reports_the_backend_sentence(fake: _Fake) -> None:
    """端点拒收图片（4xx）时，用户拿到的是后端那句话，而不是一句笼统的"失败"。

    ⚠️ 现状读数（已上报，未改实现）：这里返回的是 `None`，而 `probe_vision_with_image` 的
    docstring 说"不收 = HTTP 4xx，确定的否"（`False`）。两者不一致 —— 本用例钉**现状**，
    这样将来要么改实现、要么改文档，都会在这里显形。
    """
    fake.reply = _Response({"error": "image input is not supported"}, status_code=400)
    verdict, error = probe_vision_with_image(_target())
    assert verdict is None  # 文档承诺 False；现状是"不知道"
    assert error.startswith("HTTP 400：") and "not supported" in error


def test_probe_vision_with_image_transport_failure_is_unknown(fake: _Fake) -> None:
    import httpx

    fake.reply = httpx.ConnectTimeout("timed out")
    assert probe_vision_with_image(_target()) == (None, "ConnectTimeout: timed out")


def test_probe_vision_with_image_silent_reply_is_a_no_without_a_reason(fake: _Fake) -> None:
    """收下了图却一声不吭 → `False`；这是"回了话"的否定面，不是异常，所以原因串为空。

    同时钉住 `_message_of` 的收敛：`message` / `content` 形状不对时不许抛，只能落到"没回话"。
    """
    fake.reply = _choices({"content": "   "})
    assert probe_vision_with_image(_target()) == (False, "")
    fake.reply = _Response({"choices": ["not-a-dict"]})
    assert probe_vision_with_image(_target()) == (False, "")


def test_probe_vision_with_image_tolerates_a_multimodal_reply_shape(fake: _Fake) -> None:
    """有些端点把回答也回成 part 列表 —— 它确实是"回了话"，不该被读成沉默。"""
    fake.reply = _choices({"content": [{"type": "text", "text": "red"}]})
    assert probe_vision_with_image(_target()) == (True, "")


# --------------------------------------------------------------- 三个一起：不发真请求


def test_all_three_primitives_are_offline_and_always_one_post(fake: _Fake) -> None:
    fake.reply = _choices({"content": "ok"})
    probe_chat(_target())
    probe_tool_capability(_target())
    probe_vision_with_image(_target())
    assert len(fake.posts) == 3
    assert all(url.endswith("/chat/completions") for url, _b, _h in fake.posts)
