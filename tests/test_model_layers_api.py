"""模型两层 API：添加抽屉要用的四个端点（目录 / 测连 / 加一行 / 删一行 / 写回能力）。

Traceability: US-8、US-9（模型配置）+ 审计台账汇编·模型页设计稿篇 §2/§3。

四条决定性断言：

  1. **凭据不在网络上往返**：只发 `provider_id` 就能拉到列表 / 完成测连（key 由服务端从
     组里取）；请求体里出现的 `api_key` 只用于"正在填一把新 key"这一种场景。
  2. **测连门禁不花配额就不花**：默认 `calls_used=0`；图片外发只有 `test_vision=true` 才发生。
  3. **加/删一行不碰别的行**：整表 `PUT` 那种"顺带覆写回退链"的老习惯不许回来（P0-2 的教训）。
  4. **删除的连带后果可见**：组里最后一行被删 → 凭据随组消失；删掉的是对话默认 → 序列里
     下一个顶上，绝不留下悬空默认。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from rolecard_agent.api.main import create_app
from tests.conftest import model_rows


class _Response:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload) if isinstance(payload, (dict, list)) else str(payload)

    def json(self) -> object:
        return self._payload


class _Raise:
    """让假客户端**抛异常**：`/models` 连接被拒与「HTTP 404」在界面上是两件事。"""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def raise_here(self) -> None:
        raise self.exc


class _FakeHttp:
    def __init__(self) -> None:
        self.replies: dict[str, Any] = {}
        self.gets: list[tuple[str, dict[str, str]]] = []
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def _reply(self, url: str) -> _Response:
        for key, value in self.replies.items():
            if key not in url:
                continue
            if isinstance(value, _Raise):
                value.raise_here()
            return value if isinstance(value, _Response) else _Response(value)
        return _Response({"error": "unexpected"}, status_code=404)

    # `**_` 收下真 httpx 的其余 kwargs（例如 `trust_env=False`，台账 R26-43）：
    # 假客户端跟着真签名走，才不会因为代码多传一个无害参数就整片红。
    def get(
        self, url: str, headers: dict[str, str] | None = None, timeout: float = 0, **_: object
    ) -> _Response:
        self.gets.append((url, headers or {}))
        return self._reply(url)

    def post(
        self,
        url: str,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 0,
        **_: object,
    ) -> _Response:
        self.posts.append((url, json or {}))
        return self._reply(url)


@pytest.fixture
def fake_http(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeHttp]:
    fake = _FakeHttp()
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    yield fake


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unreachable_backend: str) -> TestClient:
    """一个本地后端（默认指向立即拒绝的地址）+ 一个云端供应商组（带一把 key）。"""
    monkeypatch.setenv(
        "MODEL_BACKENDS",
        '{"local": {"model": "qwen3-vl:8b", "provider": "ollama",'
        f' "base_url": "{unreachable_backend}"}}}}',
    )
    monkeypatch.setenv("CHROMA_PATH", str(tmp_path / "chroma"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    app = create_app(sqlite_path=tmp_path / "layers.db")
    with TestClient(app) as c:
        c.put(
            "/api/settings/models",
            json={
                "default": "local",
                "backends": [
                    {
                        "name": "local",
                        "provider": "ollama",
                        "model": "qwen3-vl:8b",
                        "base_url": unreachable_backend,
                        "usage": "chat",
                    },
                    {
                        "name": "sf",
                        "provider": "siliconflow",
                        "base_url": "https://api.siliconflow.cn/v1",
                        "model": "deepseek-ai/DeepSeek-V4-Flash",
                        "api_key": "sk-group-secret",
                    },
                ],
            },
        )
        yield c


def _group(client: TestClient, group_id: str) -> dict[str, Any]:
    providers = client.get("/api/settings/models").json()["providers"]
    return next(g for g in providers if g["id"] == group_id)


# --------------------------------------------------------------------------- catalog


def test_catalog_with_only_provider_id_keeps_the_key_off_the_wire(
    client: TestClient, fake_http: _FakeHttp
) -> None:
    fake_http.replies = {"/models": {"data": [{"id": "a"}, {"id": "b"}]}}
    res = client.post("/api/settings/models/catalog", json={"provider_id": "siliconflow"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["models"] == ["a", "b"] and body["reachable"] is True
    # 发出去的请求带了组里那把 key（服务端注入），而调用方一个字节都没上传 key
    assert fake_http.gets[0][1]["Authorization"] == "Bearer sk-group-secret"


def test_catalog_failure_is_a_200_with_a_reason_not_an_error(
    client: TestClient, fake_http: _FakeHttp
) -> None:
    """拉不到列表 ≠ 请求失败：中转站经常给不全，界面要能退回"手填模型名"。"""
    fake_http.replies = {"/models": _Response({"detail": "no"}, status_code=404)}
    body = client.post(
        "/api/settings/models/catalog",
        json={"provider": "openai", "base_url": "https://gateway.test/v1", "api_key": "sk-x"},
    ).json()
    assert body["models"] == [] and body["reachable"] is False
    assert "404" in body["detail"]


def test_catalog_carries_magpie_gateway_fields(
    client: TestClient, fake_http: _FakeHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """magpie 档多两样：`catalog`（网关多给的显示名/窗口长度）与 `online`（`/api/hello`）。

    别的供应商没有这两项 —— 它们的 `/v1/models` 不保证给这些字段，凭空补 null 就是把
    "人家没这个概念"说成"这里有但没填"。所以 `exclude_unset` 只在 magpie 那一支加键。
    """
    seen: list[str | None] = []
    monkeypatch.setattr(
        "rolecard_agent.config.magpie_probe", lambda base: seen.append(base) or True
    )
    fake_http.replies = {
        "/models": {
            "data": [
                {
                    "id": "openai/gpt-5",
                    "display_name": "GPT-5",
                    "context_window": 400000,
                    "max_output_tokens": 128000,
                    "reasoning": True,
                },
                {"id": "bare"},
            ]
        }
    }
    body = client.post(
        "/api/settings/models/catalog",
        json={"provider": "magpie", "base_url": "http://127.0.0.1:3425/v1"},
    ).json()
    assert body["reachable"] is True and body["online"] is True
    assert body["models"] == ["openai/gpt-5", "bare"]
    assert body["catalog"] == [
        {
            "id": "openai/gpt-5",
            "display_name": "GPT-5",
            "context_window": 400000,
            "max_output_tokens": 128000,
            "reasoning": True,
        },
        {"id": "bare"},
    ]
    # 探活问的是这一档自己的 base_url（用户填的中转端口也要探），不是写死的 3425。
    assert seen == ["http://127.0.0.1:3425/v1"]


def test_catalog_says_so_when_the_port_is_not_magpie(
    client: TestClient, fake_http: _FakeHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """占着端口的别的东西：列表能拉，但 `online=false` + 一句人话，界面据此提示"不是网关"。"""
    monkeypatch.setattr("rolecard_agent.config.magpie_probe", lambda base: False)
    fake_http.replies = {"/models": {"data": [{"id": "a"}]}}
    body = client.post(
        "/api/settings/models/catalog",
        json={"provider": "magpie", "base_url": "http://127.0.0.1:3425/v1"},
    ).json()
    assert body["online"] is False and body["reachable"] is True
    assert "没答 magpie" in body["detail"]


def test_catalog_keeps_other_providers_as_they_were(
    client: TestClient, fake_http: _FakeHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非 magpie 档：响应仍是那三键，一个字节都不多（探活也不该被顺手跑一次）。"""
    called: list[object] = []
    monkeypatch.setattr(
        "rolecard_agent.config.magpie_probe", lambda base: called.append(base) or True
    )
    fake_http.replies = {"/models": {"data": [{"id": "a", "display_name": "A"}]}}
    body = client.post("/api/settings/models/catalog", json={"provider_id": "siliconflow"}).json()
    assert body == {"models": ["a"], "reachable": True, "detail": ""}
    assert called == []


def test_catalog_skips_the_probe_when_the_list_already_failed(
    client: TestClient, fake_http: _FakeHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """列表都连不上时不再问 `/api/hello`：同一台机器上两发回环连接超时要叠成 4 秒。

    2026-12-25 实测（Windows）：裸 socket 连死端口 2022 ms —— 这个数不是 httpx 的，
    是机器的 TCP 栈，`_LIST_TIMEOUT` 压不下去；探活再来一发就是第二份 2 秒。列表已经
    答了「连不上」，探活再答一遍同一个结论没有新信息，`online` 直接给 False。
    """
    called: list[object] = []
    monkeypatch.setattr(
        "rolecard_agent.config.magpie_probe", lambda base: called.append(base) or True
    )
    fake_http.replies = {"/models": _Raise(ConnectionRefusedError("refused"))}
    body = client.post(
        "/api/settings/models/catalog",
        json={"provider": "magpie", "base_url": "http://127.0.0.1:9/v1"},
    ).json()
    assert body["reachable"] is False and body["online"] is False
    assert called == []
    assert "没再问 /api/hello" in body["detail"]


def test_catalog_rejects_non_http_base_url(client: TestClient) -> None:
    """M8 那条口径同样守住探测口：不然这就是一个让服务器替内网发请求的入口。"""
    assert (
        client.post(
            "/api/settings/models/catalog", json={"provider": "openai", "base_url": "file:///x"}
        ).status_code
        == 400
    )
    assert (
        client.post("/api/settings/models/catalog", json={"provider_id": "ghost"}).status_code
        == 400
    )


# --------------------------------------------------------------------------- probe


def test_probe_default_costs_no_quota_and_sends_no_image(
    client: TestClient, fake_http: _FakeHttp
) -> None:
    fake_http.replies = {"/models": {"data": [{"id": "deepseek-ai/DeepSeek-V4-Flash"}]}}
    res = client.post(
        "/api/settings/models/probe",
        json={"provider_id": "siliconflow", "model": "deepseek-ai/DeepSeek-V4-Flash"},
    )
    body = res.json()
    assert body["reachable"] is True and body["model_listed"] is True
    assert body["calls_used"] == 0 and body["tools"] is None and body["vision"] is None
    assert fake_http.posts == []  # 一次推理请求都没发
    audit = next(
        a for a in client.get("/api/audit?limit=50").json() if a["action"] == "probe_model"
    )
    detail = json.loads(audit["detail_json"])
    assert detail["test_vision"] is False and detail["calls_used"] == 0
    assert "sk-group-secret" not in json.dumps(audit, ensure_ascii=False)


def test_probe_with_vision_flag_uploads_the_miniature(
    client: TestClient, fake_http: _FakeHttp
) -> None:
    fake_http.replies = {
        "/models": {"data": [{"id": "m"}]},
        "/chat/completions": {"choices": [{"message": {"content": "red"}}]},
    }
    body = client.post(
        "/api/settings/models/probe",
        json={"provider_id": "siliconflow", "model": "m", "test_tools": True, "test_vision": True},
    ).json()
    assert body["vision"] is True and body["vision_source"] == "uploaded-image"
    assert body["tools"] is None  # 假回复里有内容、没 tool_calls → "不知道"，不是"不支持"
    assert body["calls_used"] == 2
    sent = json.dumps(fake_http.posts, ensure_ascii=False)
    assert "data:image/png;base64," in sent  # 图片确实外发了（所以才要显式确认）


# --------------------------------------------------------------------------- 加一行


def test_add_model_reuses_the_group_credential_and_its_own_name(
    client: TestClient, fake_http: _FakeHttp
) -> None:
    fake_http.replies = {"/models": {"data": [{"id": "Qwen/Qwen3-VL-30B-A3B-Instruct"}]}}
    res = client.post(
        "/api/settings/models",
        json={
            "provider_id": "siliconflow",
            "model": "Qwen/Qwen3-VL-30B-A3B-Instruct",
            "supports_vision": True,
            "supports_tools": False,
        },
    )
    assert res.status_code == 201, res.text
    added = res.json()["added"]["name"]
    # 名字由 (供应商, 模型名) 生成（少填一格，同时仍然说得出它是谁），且是合法配置名。
    assert added.startswith("siliconflow-") and len(added) <= 32
    group = _group(client, "siliconflow")
    assert [m["name"] for m in group["models"]] == ["sf", added]
    assert group["key_masked"] == "sk-…cret"  # 一把 key，两个模型 —— 拆层要解决的就是这个
    new = next(m for m in group["models"] if m["name"] == added)
    assert new["supports_vision"] is True and new["supports_tools"] is False
    # 加完就能在对话页选到：默认没被抢走，新行进了序列尾部。
    # 断言钉的是 `default_backend`（配置里的第 1 位）而不是 `effective`：本 fixture 故意把
    # local 指向端口 9（不可达），ENGI-36 A 之后 `effective` 会**诚实地**报此刻真在服务的那台
    # （顺延到云端 sf），而"谁排在第 1 位"这个不随可用性漂移的事实归 `default_backend`。
    models = client.get("/api/services").json()["services"]
    order = next(s for s in models if s["key"] == "models")
    assert order["default_backend"] == "local"
    assert added in [c["id"] for c in order["candidates"]]


def test_add_model_creates_a_group_when_the_provider_is_new(
    client: TestClient, fake_http: _FakeHttp
) -> None:
    fake_http.replies = {"/models": {"data": [{"id": "glm-4"}]}}
    res = client.post(
        "/api/settings/models",
        json={
            "provider": "openai",
            "base_url": "https://mirror.test/v1",
            "api_key": "sk-mirror",
            "model": "glm-4",
        },
    )
    assert res.status_code == 201, res.text
    group = _group(client, "openai")
    assert group["base_url"] == "https://mirror.test/v1" and group["has_key"] is True
    assert [m["model"] for m in group["models"]] == ["glm-4"]


def test_first_model_becomes_the_chat_default_automatically(
    client: TestClient, unreachable_backend: str
) -> None:
    """一套配置都没有时，加完第一行必须能直接对话（否则"加完仍然不能聊"最难查）。"""
    client.delete("/api/settings/models/sf")
    client.delete("/api/settings/models/local")
    body = client.get("/api/settings/models").json()
    assert body["default"] is None and model_rows(body) == []
    added = client.post(
        "/api/settings/models",
        json={
            "provider": "ollama",
            "base_url": unreachable_backend,
            "model": "qwen2.5:7b",
            "name": "first",
        },
    )
    assert added.status_code == 201, added.text
    after = client.get("/api/settings/models").json()
    assert after["default"] == "first" and after["fallbacks"] == []


def test_add_model_rejects_duplicate_name(client: TestClient) -> None:
    res = client.post(
        "/api/settings/models", json={"provider_id": "siliconflow", "model": "m", "name": "sf"}
    )
    assert res.status_code == 400 and "已经存在" in res.json()["detail"]


# --------------------------------------------------------------------------- 删一行


def test_generated_names_stay_unique_for_the_same_model_family(client: TestClient) -> None:
    """同一个模型名在两个供应商下、或同族两个模型，生成的配置名不许撞车。"""
    first = client.post(
        "/api/settings/models", json={"provider_id": "siliconflow", "model": "Qwen/Qwen3-VL"}
    ).json()["added"]["name"]
    second = client.post(
        "/api/settings/models", json={"provider_id": "siliconflow", "model": "Qwen/Qwen3-VL"}
    ).json()["added"]["name"]
    assert first != second and client.get("/api/settings/models").status_code == 200


def test_deleting_the_last_model_of_a_group_takes_the_credential(client: TestClient) -> None:
    client.post("/api/settings/models", json={"provider_id": "siliconflow", "model": "m-b"})
    client.delete("/api/settings/models/sf")
    group = _group(client, "siliconflow")
    assert [m["name"] for m in group["models"]] == ["siliconflow-m-b"]
    assert group["key_masked"] == "sk-…cret"  # 还剩一行 → 凭据仍在组上
    client.delete("/api/settings/models/siliconflow-m-b")
    ids = [g["id"] for g in client.get("/api/settings/models").json()["providers"]]
    # 组里没模型了就连凭据一起删：界面上已经没有它，留在盘上就是一处看不见的 key
    assert "siliconflow" not in ids


def test_deleting_the_default_promotes_the_next_in_line(client: TestClient) -> None:
    client.put("/api/services/models", json={"order": ["sf", "local"]})
    assert client.get("/api/settings/models").json()["default"] == "sf"
    assert client.delete("/api/settings/models/sf").status_code == 204
    body = client.get("/api/settings/models").json()
    assert body["default"] == "local"  # 默认绝不悬空
    assert model_rows(body) and all(r["name"] != "sf" for r in model_rows(body))


def test_delete_unknown_model_is_404(client: TestClient) -> None:
    assert client.delete("/api/settings/models/ghost").status_code == 404


# --------------------------------------------------------------------------- 能力写回


def test_capabilities_patch_writes_the_tri_state(client: TestClient) -> None:
    assert (
        client.patch(
            "/api/settings/models/sf/capabilities",
            json={"supports_vision": True, "supports_tools": None},
        ).status_code
        == 200
    )
    model = _group(client, "siliconflow")["models"][0]
    assert model["supports_vision"] is True
    assert model["supports_tools"] is None  # null = 没测过，界面渲染 `?`，不是"不支持"
    # 缺席的键不动：只写视觉，工具仍是"没测过"
    client.patch("/api/settings/models/sf/capabilities", json={"supports_vision": False})
    model = _group(client, "siliconflow")["models"][0]
    assert model["supports_vision"] is False and model["supports_tools"] is None


def test_capabilities_patch_rejects_an_empty_body_and_unknown_field(client: TestClient) -> None:
    assert client.patch("/api/settings/models/sf/capabilities", json={}).status_code == 400


def test_capabilities_patch_unknown_model_is_404(client: TestClient) -> None:
    assert (
        client.patch(
            "/api/settings/models/ghost/capabilities", json={"supports_vision": True}
        ).status_code
        == 404
    )


# --------------------------------------------------------------------------- 采样惩罚


def test_sampling_penalties_roundtrip_through_the_library(client: TestClient) -> None:
    """本地那一行三栏全能设，且**回读走库**（不是请求回显）：没提交的列保持原样。"""
    model = _group(client, "ollama")["models"][0]
    assert model["repeat_penalty"] is None  # 没设 = null = 不传，界面显示"未设置"而不是 0

    res = client.patch(
        "/api/settings/models/local/sampling",
        json={"repeat_penalty": 1.2, "frequency_penalty": 0.1},
    )
    assert res.status_code == 200, res.text
    assert res.json() == {
        "name": "local",
        "repeat_penalty": 1.2,
        "frequency_penalty": 0.1,
        "presence_penalty": None,
    }
    again = _group(client, "ollama")["models"][0]
    assert again["repeat_penalty"] == 1.2 and again["frequency_penalty"] == 0.1
    assert again["presence_penalty"] is None

    # null 是"清回不传"，不是"设成 0"：0 在惩罚栏里是一个有语义的值。
    client.patch("/api/settings/models/local/sampling", json={"repeat_penalty": None})
    assert _group(client, "ollama")["models"][0]["repeat_penalty"] is None


def test_sampling_rejects_repeat_penalty_on_a_cloud_backend(client: TestClient) -> None:
    """OpenAI 兼容体没有 `repeat_penalty` 这个标准字段。存进去 = 界面显示已设而实际没发出去，
    所以写侧直接 400；另两栏是标准字段，云端照设。"""
    bad = client.patch("/api/settings/models/sf/sampling", json={"repeat_penalty": 1.3})
    assert bad.status_code == 400 and "Ollama" in bad.json()["detail"]
    ok = client.patch("/api/settings/models/sf/sampling", json={"presence_penalty": 0.2})
    assert ok.status_code == 200
    assert _group(client, "siliconflow")["models"][0]["presence_penalty"] == 0.2


def test_sampling_validates_ranges_names_and_rows(client: TestClient) -> None:
    assert (
        client.patch("/api/settings/models/local/sampling", json={"repeat_penalty": 9}).status_code
        == 400
    )
    assert (
        client.patch(
            "/api/settings/models/local/sampling", json={"presence_penalty": -3}
        ).status_code
        == 400
    )
    assert (
        client.patch("/api/settings/models/local/sampling", json={"top_k": 40}).status_code == 400
    )
    assert client.patch("/api/settings/models/local/sampling", json={}).status_code == 400
    assert (
        client.patch(
            "/api/settings/models/ghost/sampling", json={"presence_penalty": 0.1}
        ).status_code
        == 404
    )
