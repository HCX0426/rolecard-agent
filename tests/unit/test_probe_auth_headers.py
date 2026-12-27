"""`ProbeTarget.auth_headers`：凭据只在真用得上的时候才出门。

（AST 实测：这条在 tests/ 里零命中）

为什么这条判据存在 —— 实现的注释原话：

    # Ollama 不需要 key；给了也不发（多带一个 Authorization 头等于把凭据交给本地端口）。

这句话说的是一个**静默的泄露面**：用户在服务页给某个本地后端填过 key（可能是手滑，
也可能是先填云端再改成本地），探测时如果照常带 `Authorization: Bearer …`，那把 key
就随着每一次探测打到本机端口上 —— 而本机端口是**任何本机进程都能监听**的地方。
这条测试钉的就是「native 一律不发」，以及它的反面「云端必须发」不能被顺手删掉。
"""

from __future__ import annotations

from rolecard_agent.core.probes.model_probe import ProbeTarget


def _target(provider: str, *, key: str | None = "sk-test-123456") -> ProbeTarget:
    return ProbeTarget(provider=provider, base_url="http://127.0.0.1:11434", api_key=key, model="m")


class TestNoKeyMeansNoHeader:
    def test_a_missing_key_sends_nothing(self) -> None:
        assert _target("siliconflow", key=None).auth_headers() == {}

    def test_an_empty_key_sends_nothing(self) -> None:
        # 空串与 None 同义：都不该拼出一个 `Bearer ` 这种半截头。
        assert _target("siliconflow", key="").auth_headers() == {}


class TestNativeNeverGetsTheKey:
    def test_a_native_backend_with_a_key_still_sends_nothing(self) -> None:
        # 这一条是整条判据的核心：本地端口不配拿到凭据。
        assert _target("ollama").auth_headers() == {}

    def test_the_style_comes_from_the_provider_not_the_key(self) -> None:
        # 换个本地供应商也一样 —— 判的是 style 不是 provider 字符串本身。
        t = _target("ollama")
        assert t.style == "native"
        assert t.auth_headers() == {}


class TestCloudDoesSendIt:
    def test_a_cloud_backend_sends_a_bearer_header(self) -> None:
        # 反面也要钉：只钉「native 不发」的话，把整个函数改成恒返回 {} 也能过。
        headers = _target("siliconflow").auth_headers()
        assert headers == {"Authorization": "Bearer sk-test-123456"}

    def test_the_header_shape_is_bearer(self) -> None:
        headers = _target("openai").auth_headers()
        assert headers.get("Authorization", "").startswith("Bearer ")

    def test_only_one_header_is_sent(self) -> None:
        # 探测是只读的：不许顺手带出别的头（比如组织 id、自定义 endpoint 之类）。
        assert set(_target("siliconflow").auth_headers()) == {"Authorization"}


class TestTheKeyIsNotMangled:
    def test_a_key_with_odd_characters_is_passed_verbatim(self) -> None:
        # 不做 strip / 不截断：探测发出去的 key 必须与存下来的一字不差，
        # 否则「探测说可用、真跑 401」这种对不上的事故就来了。
        weird = "sk-a b/+=:."
        t = _target("siliconflow", key=weird)
        assert t.auth_headers() == {"Authorization": f"Bearer {weird}"}
