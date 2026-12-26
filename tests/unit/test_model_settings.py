"""模型配置服务（core/model_settings/ 包）的单元测试。

覆盖代码审查修复的不变量（H5/M2/M8）与拆层后的三条新纪律：

  * **一把 key 只有一个家**：同一 (供应商, 端点) 下的多个模型共用一条 `model_provider`，
    省略 api_key = 保留组里已存的（不是"这行没 key"）；组里最后一个模型被删 = 组随 key 一起消失。
  * **用途是派生的**：`usage`/`used_by` 来自 `service_endpoint` 引用行，`save_chat_pool`
    写它即定义它 —— 模型页不再有可写的用途列。
  * **能力位三态**：省略 = 保留库里已存的（含"没测过"），不是回落到默认值。
  * **搬层无损**：旧库的 N 行折叠成 M 个组时，模型行、key、默认与回退顺序一个都不能变少。
"""

from __future__ import annotations

import http.server
import socketserver
import threading
import urllib.request

import pytest

import rolecard_agent.config as config_module
from rolecard_agent.config import (
    DEFAULT_MAGPIE_BASE_URL,
    MAGPIE_DEFAULT_PORT,
    ModelBackend,
    Settings,
    magpie_port,
    magpie_probe,
    magpie_settings_path,
)
from rolecard_agent.core.model_settings import (
    UNASSIGNED_USAGE,
    ModelSettingsError,
    ModelSettingsService,
    migrate_to_provider_layers,
    provider_catalog,
    provider_default_base_url,
    provider_key_hint,
    unmanaged_backend_columns,
    validate_base_url,
)
from rolecard_agent.core.model_settings.rules import MIN_NUM_CTX, ModelNotFound, mask_key
from rolecard_agent.core.storage.migrations import MIGRATION_PLAN, SHAPE_TABLES
from rolecard_agent.storage.db import bootstrap, connect, reconcile_columns

# 这台实例的主人 = 默认那份（M2d）：模型凭据组现在有归属，读写都要交出它是谁。
OWNER = "local-user"


def _conn() -> object:
    c = connect(":memory:")
    bootstrap(c, enabled_domains=(), plan=MIGRATION_PLAN)
    return c


# --------------------------------------------------------------------------- #
# H5: effective_settings 不复活被删的 env 后端
# --------------------------------------------------------------------------- #


def test_effective_settings_falls_back_to_env_before_seed() -> None:
    env = Settings(
        model_backends={
            "local": ModelBackend(
                provider="ollama",
                model="qwen2.5:7b",
                base_url="http://localhost:11434",
                api_key="ollama",
            ),
        },
        model_default="local",
        model_fallbacks=[],
    )
    svc = ModelSettingsService(_conn())
    # 表空（首启前）→ 直接退回 env 对象，不做任何合并。
    eff = svc.effective_settings(env, user_id=OWNER)
    assert eff is env


def test_effective_settings_does_not_revive_deleted_env_backend() -> None:
    env = Settings(
        model_backends={
            "local": ModelBackend(
                provider="ollama",
                model="qwen2.5:7b",
                base_url="http://localhost:11434",
                api_key="ollama",
            ),
            # env 仍提供 ghost —— 但操作员已在 UI 删掉它。
            "ghost": ModelBackend(
                provider="openai",
                model="gpt-4o",
                base_url="https://api.openai.com/v1",
                api_key="sk-x",
            ),
        },
        model_default="local",
        model_fallbacks=[],
    )
    svc = ModelSettingsService(_conn())
    svc.seed_from_env(env, user_id=OWNER)  # 首启：env 后端进表
    # 操作员删除 ghost（重存为只剩 local）。
    svc.save(
        default="local",
        backends=[
            {
                "name": "local",
                "provider": "ollama",
                "model": "qwen2.5:7b",
                "base_url": "http://localhost:11434",
                "api_key": "ollama",
                "usage": "chat",
            }
        ],
        user_id=OWNER,
    )
    eff = svc.effective_settings(env, user_id=OWNER)
    # 关键：env 里还有 ghost，但表已删 → 绝不复活。
    assert "ghost" not in eff.model_backends
    assert set(eff.model_backends) == {"local"}
    assert eff.model_default == "local"


# --------------------------------------------------------------------------- #
# M2: 对话默认后端必须落在 chat 用途行
# --------------------------------------------------------------------------- #


def test_save_rejects_non_chat_default() -> None:
    svc = ModelSettingsService(_conn())
    with pytest.raises(ModelSettingsError, match="必须是 chat 用途"):
        svc.save(
            default="emb",
            backends=[
                {"name": "emb", "provider": "ollama", "model": "bge-m3", "usage": "embedding"},
                {"name": "chat", "provider": "ollama", "model": "qwen2.5:7b", "usage": "chat"},
            ],
            user_id=OWNER,
        )


def test_chat_pool_rejects_unknown_backend() -> None:
    """对话序列只能写模型页已有的行（凭空造引用 = 指向不存在的模型）。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="chat",
        backends=[
            {"name": "emb", "provider": "ollama", "model": "bge-m3", "usage": "embedding"},
            {"name": "chat", "provider": "ollama", "model": "qwen2.5:7b", "usage": "chat"},
        ],
        user_id=OWNER,
    )
    with pytest.raises(ModelSettingsError, match="不在模型页配置里"):
        svc.save_chat_pool(["ghost"], user_id=OWNER)
    # 空序列也不行：那等于把对话彻底关掉，而界面上没有任何地方说得通。
    with pytest.raises(ModelSettingsError, match="不能为空"):
        svc.save_chat_pool([], user_id=OWNER)
    # 已存在的行**可以**被加进对话序列 —— 它原本"用于嵌入"不构成障碍：一行模型服务谁是
    # 服务页的决定，不是行上写死的属性（拆层前的死循环正是 usage 自己定义了自己）。
    svc.save_chat_pool(["chat", "emb"], user_id=OWNER)
    assert svc.list_fallbacks(user_id=OWNER) == ["emb"]


def test_save_prunes_stale_fallbacks_when_backends_shrink() -> None:
    """缩容保存（fallbacks 缺省 = 保留当前值）不得被陈旧链卡死（smoke 12/13 → 13/13）。

    旧链引用的 b 被删除后，"保留当前链"只能修剪为存活子集 —— 运行时
    `resolve_fallbacks` 本就丢弃未知名字，保存时对齐同一语义。
    """
    svc = ModelSettingsService(_conn())
    svc.save(
        default="a",
        backends=[
            {"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"},
            {"name": "b", "provider": "ollama", "model": "m-b", "usage": "chat"},
        ],
        fallbacks=["b"],
        user_id=OWNER,
    )
    assert svc.list_fallbacks(user_id=OWNER) == ["b"]
    svc.save(
        default="a",
        backends=[{"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"}],
        user_id=OWNER,
    )  # 缩容：b 没了，链缺省保留 → 修剪后为空，保存成功
    assert svc.list_fallbacks(user_id=OWNER) == []


# --------------------------------------------------------------------------- #
# R26-01: 旧整表 PUT 会静默清零"它没写"的那些列
# --------------------------------------------------------------------------- #


def _row_values(conn: object, name: str) -> dict[str, object]:
    row = conn.execute("SELECT * FROM model_backend WHERE name = ?", (name,)).fetchone()  # type: ignore[attr-defined]
    assert row is not None
    return dict(row)  # `sqlite3.Row` 直接 dict() 就是"列名 → 值"


def _backend(svc: ModelSettingsService, name: str) -> dict[str, object]:
    return next(b for b in svc._raw_backends(user_id=OWNER) if str(b["name"]) == name)


def test_save_preserves_the_sampling_penalties_it_does_not_manage() -> None:
    """审计里那条实测复现：`set_sampling` 之后再走一次整表 `save()`，惩罚列不许消失。

    `save()` 写的是 `DELETE FROM model_backend` + 一份手写列清单的 INSERT，所以清单外的列
    过去会被静默清零 —— 而它**不会红**：`num_ctx` 在清单里，活着；只有惩罚三档没了。
    """
    svc = ModelSettingsService(_conn())
    svc.save(
        default="a",
        backends=[{"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"}],
        user_id=OWNER,
    )
    svc.set_sampling("a", {"repeat_penalty": 1.25, "frequency_penalty": 0.1}, user_id=OWNER)
    assert svc.sampling("a", user_id=OWNER)["repeat_penalty"] == 1.25  # 前置条件：确实设上了

    svc.save(
        default="a",
        backends=[
            {
                "name": "a",
                "provider": "ollama",
                "model": "m-a",
                "usage": "chat",
                "num_ctx": 8192,
            }
        ],
        user_id=OWNER,
    )
    after = svc.sampling("a", user_id=OWNER)
    assert (after["repeat_penalty"], after["frequency_penalty"]) == (1.25, 0.1), after
    # 同一行里"它管理的"列照常按请求覆盖 —— 保留不是"整行不动"。
    assert _backend(svc, "a")["num_ctx"] == 8192


def test_save_carries_over_any_column_it_does_not_manage() -> None:
    """机制而不是那三个名字：给表加一列全新的、`save()` 不认识的，它也必须原样留着。

    这条是上面那条的**通用面** —— 只补三个列名等于把同一个坑留给下一列（R26-04 抓的是同一族）。
    """
    conn = _conn()
    svc = ModelSettingsService(conn)
    svc.save(
        default="a",
        backends=[{"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"}],
        user_id=OWNER,
    )
    conn.execute("ALTER TABLE model_backend ADD COLUMN something_new REAL")  # type: ignore[attr-defined]
    conn.execute(  # type: ignore[attr-defined]
        "UPDATE model_backend SET something_new = 0.75 WHERE name = 'a'"
    )
    conn.commit()  # type: ignore[attr-defined]

    assert "something_new" in unmanaged_backend_columns(conn)
    svc.save(
        default="a",
        backends=[{"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"}],
        user_id=OWNER,
    )
    assert _row_values(conn, "a")["something_new"] == 0.75


def test_save_rejects_explicit_unknown_fallback() -> None:
    """显式给的链仍严格校验：指向不存在的后端要大声拒绝（手滑不能静默吞掉）。"""
    svc = ModelSettingsService(_conn())
    with pytest.raises(ModelSettingsError, match="不在已配置的模型列表里"):
        svc.save(
            default="a",
            backends=[{"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"}],
            fallbacks=["ghost"],
            user_id=OWNER,
        )


# --------------------------------------------------------------------------- #
# M8: base_url SSRF 校验
# --------------------------------------------------------------------------- #


def test_validate_base_url_rejects_bad_scheme() -> None:
    with pytest.raises(ModelSettingsError, match="必须包含协议"):
        validate_base_url("localhost:11434")
    with pytest.raises(ModelSettingsError, match="仅支持 http/https"):
        validate_base_url("file:///etc/passwd")
    with pytest.raises(ModelSettingsError, match="仅支持 http/https"):
        validate_base_url("gopher://evil")
    with pytest.raises(ModelSettingsError, match="缺少主机名"):
        validate_base_url("http://")


def test_validate_base_url_accepts_http_and_https_and_none() -> None:
    assert validate_base_url(None) is None
    assert validate_base_url("") is None
    assert validate_base_url("http://localhost:11434") == "http://localhost:11434"
    assert validate_base_url("https://api.openai.com/v1") == "https://api.openai.com/v1"


def test_validate_base_url_trims_full_endpoint_to_api_root() -> None:
    # 用户从文档抄完整接口地址是常态：留着尾巴会让客户端再拼一次路径。
    assert (
        validate_base_url("http://127.0.0.1:3425/v1/chat/completions") == "http://127.0.0.1:3425/v1"
    )
    assert (
        validate_base_url("https://api.deepseek.com/v1/responses") == "https://api.deepseek.com/v1"
    )
    assert validate_base_url("http://127.0.0.1:3425/v1/completions") == "http://127.0.0.1:3425/v1"


def test_validate_base_url_trims_anthropic_and_gemini_tails() -> None:
    # 网关是多协议的：Anthropic 走 `/v1/messages`，Gemini 走 `:generateContent`。
    # 只裁尾巴，不推断 base 该不该带 `/v1` —— 那由用户在 URL 里写。
    assert (
        validate_base_url("https://api.anthropic.com/v1/messages") == "https://api.anthropic.com/v1"
    )
    assert (
        validate_base_url("https://api.anthropic.com/v1/messages/count_tokens")
        == "https://api.anthropic.com/v1"
    )
    assert (
        validate_base_url(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent"
        )
        == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro"
    )


def test_validate_base_url_keeps_lookalike_paths() -> None:
    # 只认精确后缀：自建端点里的相似路径不能被砍。
    assert (
        validate_base_url("http://127.0.0.1:3425/v1/completions-v2")
        == "http://127.0.0.1:3425/v1/completions-v2"
    )
    assert validate_base_url("https://api.openai.com/v1/beta") == "https://api.openai.com/v1/beta"


def test_provider_catalog_offers_magpie_gateway() -> None:
    # 目录里缺这条，接本机网关就只能填「OpenAI 兼容」，界面上分不出是谁的调用。
    entry = next(p for p in provider_catalog() if p["id"] == "magpie")
    assert entry["style"] == "openai"
    assert entry["needs_key"] is True
    # 端点不写第二遍：目录里那份必须就是常量本身（与 siliconflow 同一条口径）。
    assert entry["default_base_url"] == DEFAULT_MAGPIE_BASE_URL


def test_magpie_port_reads_gateway_settings(tmp_path, monkeypatch) -> None:
    """端口问网关自己的 settings.json，而不是本项目写死一个数字。

    magpie 的用户可以在设置里换端口；写死 3425 的话，那些人一改端口，本项目就指向一个
    没人监听的地址 —— 而界面上看不出来（它只是一个填好的输入框）。
    """
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)  # 这一条钉的是 home 那一支
    monkeypatch.setattr("rolecard_agent.config.Path.home", lambda: tmp_path)
    (tmp_path / ".config" / "magpie").mkdir(parents=True)
    (tmp_path / ".config" / "magpie" / "settings.json").write_text(
        '{"port": 4000}', encoding="utf-8"
    )
    assert magpie_port() == 4000


def test_magpie_port_falls_back_to_documented_default(tmp_path, monkeypatch) -> None:
    """没有 port 字段 / 文件不存在 / 内容坏掉，一律退回文档里的缺省 3425。

    网关没装的人也会看到这个供应商条目（只是连不上），所以这条路径必须是"能用"而不是报错。
    """
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr("rolecard_agent.config.Path.home", lambda: tmp_path)
    assert magpie_port() == MAGPIE_DEFAULT_PORT  # 文件都没有
    (tmp_path / ".config" / "magpie").mkdir(parents=True)
    settings = tmp_path / ".config" / "magpie" / "settings.json"
    settings.write_text('{"theme": "dark"}', encoding="utf-8")
    assert magpie_port() == MAGPIE_DEFAULT_PORT  # 没有 port 字段
    settings.write_text("not json", encoding="utf-8")
    assert magpie_port() == MAGPIE_DEFAULT_PORT  # 半损坏
    settings.write_text('{"port": 0}', encoding="utf-8")
    assert magpie_port() == MAGPIE_DEFAULT_PORT  # 越界端口不能当端点用


def test_magpie_settings_path_prefers_xdg_config_home(tmp_path, monkeypatch) -> None:
    """官方 integrating.md §1：设了 `XDG_CONFIG_HOME` 就认它，否则 `~/.config`。

    网关的用户可以把配置目录挪走（XDG 的标准用法）；不认这个变量的话，那些人一改端口，
    本项目就去一个**不存在**的文件里找 `port`，然后安静地用 3425 连一个没人监听的地址。
    """
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert magpie_settings_path() == xdg / "magpie" / "settings.json"

    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setattr("rolecard_agent.config.Path.home", lambda: tmp_path)
    # Windows 上 `.config` 就在用户目录下，**不**换成 `%APPDATA%`（magpie 自己不这么放）。
    assert magpie_settings_path() == tmp_path / ".config" / "magpie" / "settings.json"


def test_magpie_port_reads_xdg_directory_before_home(tmp_path, monkeypatch) -> None:
    """XDG 优先于 home：两边都写了端口时，取的是 XDG 那份。"""
    home, xdg = tmp_path / "home", tmp_path / "xdg"
    (home / ".config" / "magpie").mkdir(parents=True)
    (home / ".config" / "magpie" / "settings.json").write_text('{"port": 4000}', encoding="utf-8")
    (xdg / "magpie").mkdir(parents=True)
    (xdg / "magpie" / "settings.json").write_text('{"port": 9999}', encoding="utf-8")
    monkeypatch.setattr("rolecard_agent.config.Path.home", lambda: home)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert magpie_port() == 9999


class _FakeHello:
    """`urllib` 的替身：只回一段字节，其余行为由用例决定。"""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHello:
        return self

    def __exit__(self, *_: object) -> bool:
        return False


def _hello_server(body: bytes) -> tuple[int, socketserver.TCPServer]:
    """真起一个只答这一个 body 的 HTTP 服务 → (端口, server)。

    用真端口而不是再做一个 opener 替身：这条要问的是"**代理有没有被绕过**"，而绕过发生在
    `urllib` 与 socket 之间 —— 替身替换掉的那一层正是被问的东西，替身就什么也答不上来。
    """

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的约定名
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:  # 别往测试输出里打访问日志
            return

    serve = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=serve.serve_forever, daemon=True).start()
    return int(serve.server_address[1]), serve


def test_magpie_probe_only_accepts_the_gateway_that_says_it_is_magpie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`/api/hello` 答 `{"name":"magpie"}` 才算在线；别的都算"不是网关"。

    占着同一个端口的可能是任何东西（开发服务器、别的应用的调试端口）。没有这一步，
    用户看到的是"连上了，但模型列表莫名其妙"，而界面上没有任何线索指向"对端不是 magpie"。
    """
    calls: list[urllib.request.Request] = []
    bodies: list[bytes] = [b'{"name": "magpie", "version": "0.4.1"}']
    statuses: list[int] = [200]

    class _Opener:
        def open(self, req: urllib.request.Request, timeout: float = 0) -> _FakeHello:
            calls.append(req)
            assert timeout <= 1.0, f"探活超时必须是 1 秒以内，实际 {timeout}"
            return _FakeHello(bodies[0], statuses[0])

    # 换的是**模块级 opener**（`_MAGPIE_PROBE_OPENER`）：它只在导入时构造一次，所以
    # patch `build_opener` 已经不起作用 —— 那条路连真实网络。这里换成整只 opener 替身。
    # 替身收的是 `Request` 而不是 URL：探活带不带应用 key 只能在这一层问得出来。
    monkeypatch.setattr("rolecard_agent.config._MAGPIE_PROBE_OPENER", _Opener())
    assert magpie_probe("http://127.0.0.1:3425/v1") is True
    # base_url 带不带 `/v1` 都问同一个 `/api/hello`（它挂在根上，不在 OpenAI 兼容层里）。
    assert magpie_probe("http://127.0.0.1:3425") is True
    assert [r.full_url for r in calls] == ["http://127.0.0.1:3425/api/hello"] * 2
    # 探活也是本项目打给网关的调用，不带 key 就会被记到 SDK 的 User-Agent 名下。
    # 网关接受任意 key，所以这条只能靠请求头钉住，行为上验不出来。
    assert [r.get_header("Authorization") for r in calls] == ["Bearer magpie-rolecard"] * 2
    # 探活是纯 GET：`Request` 上多带一份 body 会让网关把它当成别的东西。
    assert [r.data for r in calls] == [None, None]

    # 官方形状是 `{name, version}` 两格都要有：只回 name 的占位服务若被当成网关，
    # 故障会推迟到拉目录那一步才炸，界面上看不出"对端不是 magpie"。
    for body in (
        b'{"name": "something-else"}',
        b"[]",
        b"not json",
        b'{"version": "1"}',
        b'{"name": "magpie"}',
    ):
        bodies[0] = body
        assert magpie_probe("http://127.0.0.1:3425/v1") is False, body

    # 非 200 同样不算：`urllib` 对 4xx/5xx 会抛，但那条路不该是唯一防线 ——
    # 有的服务回 200 之外的状态码却仍给一段 JSON。
    bodies[0] = b'{"name": "magpie", "version": "0.4.1"}'
    statuses[0] = 503
    assert magpie_probe("http://127.0.0.1:3425/v1") is False
    statuses[0] = 200
    assert magpie_probe("http://127.0.0.1:3425/v1") is True


def test_magpie_probe_swallows_every_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """连不上/超时/怪异常一律 False，**绝不往外抛**：网关没起是常态，不是错误。

    调用方是设置页 —— 这条路径上抛一次，用户看到的就是"拉取模型列表失败"，
    而真实情况只是"magpie 没开"。
    """

    class _Boom:
        def open(self, req: urllib.request.Request, timeout: float = 0) -> _FakeHello:
            raise OSError("connection refused")

    monkeypatch.setattr("rolecard_agent.config._MAGPIE_PROBE_OPENER", _Boom())
    assert magpie_probe("http://127.0.0.1:3425/v1") is False


def test_magpie_probe_opener_never_goes_through_a_system_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """探的是本机回环，**不许经手系统代理**（与 `base/outbound` 的 `trust_env=False` 同一口径）。

    这条从前是"在函数体里建一个空 ProxyHandler"顺带保证的；现在 opener 提到了模块级只建一次，
    那个保证就挪到了构造点上 —— 挪走了就得单独钉住，否则有人图省事改成 `urlopen` 也没人拦。

    **行为钉，不是形状钉**：`build_opener(ProxyHandler({}))` 会把那个 handler 对象从
    `opener.handlers` 里**摘掉**（它只拿实例的类型去跳过默认 handler，再按 `proxies` 生成
    `http_open` 之类的分发方法），所以"数一下 handlers 里有没有 ProxyHandler"永远数到 0，
    而代理实际上确实被绕过了。这里改问真正的问题：**设了假代理，回环还通不通**。
    """
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # 一个必然连不上的假代理
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    port, serve = _hello_server(b'{"name": "magpie"}')
    try:
        # 走模块级 opener（探活真用的那一只），而不是临时新建 —— 新建的就测不到构造点。
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/hello",
            headers={"Authorization": f"Bearer {config_module.MAGPIE_APP_KEY}"},
        )
        with config_module._MAGPIE_PROBE_OPENER.open(req, timeout=2) as res:
            assert res.read() == b'{"name": "magpie"}'
    finally:
        serve.shutdown()
        serve.server_close()


def test_save_rejects_bad_base_url() -> None:
    svc = ModelSettingsService(_conn())
    with pytest.raises(ModelSettingsError, match="仅支持 http/https"):
        svc.save(
            default="local",
            backends=[
                {
                    "name": "local",
                    "provider": "ollama",
                    "model": "qwen2.5:7b",
                    "base_url": "file:///etc/passwd",
                    "usage": "chat",
                }
            ],
            user_id=OWNER,
        )


def test_num_ctx_roundtrip_and_validation() -> None:
    """上下文窗口（num_ctx）：落库/回读/过小拒绝；单列 set_num_ctx 同规则。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="a",
        backends=[
            {
                "name": "a",
                "provider": "ollama",
                "model": "qwen3-vl:8b",
                "usage": "chat",
                "num_ctx": 8192,
            },
        ],
        user_id=OWNER,
    )
    rows = svc.list_backends(user_id=OWNER)
    assert rows[0]["num_ctx"] == 8192

    # 太小（<512）大声拒绝，不落半套配置
    with pytest.raises(ModelSettingsError, match="不得小于 512"):
        svc.save(
            default="a",
            backends=[{"name": "a", "provider": "ollama", "model": "m", "num_ctx": 128}],
            user_id=OWNER,
        )

    # 单列写入：正常 / 清除回落 / 未知名称 KeyError
    svc.set_num_ctx("a", 16384, user_id=OWNER)
    assert svc.list_backends(user_id=OWNER)[0]["num_ctx"] == 16384
    svc.set_num_ctx("a", None, user_id=OWNER)
    assert svc.list_backends(user_id=OWNER)[0]["num_ctx"] is None
    with pytest.raises(ModelNotFound):
        svc.set_num_ctx("ghost", 4096, user_id=OWNER)
    with pytest.raises(ModelSettingsError, match="不得小于 512"):
        svc.set_num_ctx("a", 100, user_id=OWNER)


def test_both_num_ctx_write_paths_read_the_same_floor_constant() -> None:
    """两条写路径的阈值必须来自**同一个** `MIN_NUM_CTX` —— 改常量就该两边一起变。

    为什么钉文案而不是只钉常量值：常量存在这件事代码里看得见，但"两处都**引用**它"
    只有行为断言能证明。漏改一处的后果是一个入口能存进去、另一个入口存不进去的配置
    （同一份库，两种事实面）。

    文案**故意不合并**（各留各的措辞，见 `rules.MIN_NUM_CTX` 的注释）：整表保存那条
    要说是哪个模型的行错了，逐项修改那条的调用方已经知道是哪一个。所以这里断言的是
    "两条文案里都出现 `str(MIN_NUM_CTX)`"，而不是两条文案相等。
    """
    assert MIN_NUM_CTX == 512  # 出厂值：改这个数要连下面两条文案一起想
    svc = ModelSettingsService(_conn())
    svc.save(
        default="a",
        backends=[{"name": "a", "provider": "ollama", "model": "m", "usage": "chat"}],
        user_id=OWNER,
    )

    with pytest.raises(ModelSettingsError) as save_err:
        svc.save(
            default="a",
            backends=[
                {
                    "name": "a",
                    "provider": "ollama",
                    "model": "m",
                    "num_ctx": MIN_NUM_CTX - 1,
                }
            ],
            user_id=OWNER,
        )
    with pytest.raises(ModelSettingsError) as set_err:
        svc.set_num_ctx("a", MIN_NUM_CTX - 1, user_id=OWNER)

    # 恰好等于下限是**合法**的：阈值是 `<`，不是 `<=`
    svc.set_num_ctx("a", MIN_NUM_CTX, user_id=OWNER)
    assert svc.list_backends(user_id=OWNER)[0]["num_ctx"] == MIN_NUM_CTX

    assert str(MIN_NUM_CTX) in str(save_err.value)
    assert str(MIN_NUM_CTX) in str(set_err.value)


def test_capability_flags_roundtrip_and_defaults() -> None:
    """后端能力位（supports_vision/supports_tools）：显式落库回读；缺省按 vision=0/tools=1。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="vl",
        backends=[
            {
                "name": "vl",
                "provider": "siliconflow",
                "model": "Qwen3-VL",
                "usage": "chat",
                "api_key": "sk-x",
                "supports_vision": True,
                "supports_tools": False,
            },
        ],
        user_id=OWNER,
    )
    row = svc.list_backends(user_id=OWNER)[0]
    assert row["supports_vision"] is True
    assert row["supports_tools"] is False

    # 不传能力位 → 默认（不支持视觉、支持工具），与历史行为一致
    svc.save(
        default="plain",
        backends=[{"name": "plain", "provider": "ollama", "model": "m", "usage": "chat"}],
        user_id=OWNER,
    )
    row2 = svc.list_backends(user_id=OWNER)[0]
    assert row2["supports_vision"] is False
    assert row2["supports_tools"] is True


# --------------------------------------------------------------------------- #
# 拆层①：一把 key 只有一个家
# --------------------------------------------------------------------------- #


def _silicon(row: dict[str, object]) -> dict[str, object]:
    return {
        "name": str(row["name"]),
        "provider": str(row["provider"]),
        "base_url": row.get("base_url"),
        "model": str(row["model"]),
        "usage": str(row.get("usage", "chat")),
    }


def test_same_endpoint_shares_one_credential_group() -> None:
    """两个模型同一个端点 = 一个组、一把 key（用户："为啥不用供应商和模型名组成一个键"）。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="vl",
        backends=[
            {
                "name": "chat",
                "provider": "siliconflow",
                "model": "DeepSeek-V4",
                "api_key": "sk-shared",
                "usage": "chat",
            },
            {
                "name": "vl",
                "provider": "siliconflow",
                "usage": "chat",
                "base_url": "https://api.siliconflow.cn/v1",
                "model": "Qwen3-VL-30B",
            },
        ],
        user_id=OWNER,
    )
    groups = svc.list_providers(user_id=OWNER)
    assert len(groups) == 1, "同一端点被拆成两组 = key 又有两个家"
    assert groups[0]["provider"] == "siliconflow"
    assert [m["name"] for m in groups[0]["models"]] == ["chat", "vl"]
    # 两行都"有 key"，因为 key 属于组；掩码也来自组。
    assert {b["has_key"] for b in svc.list_backends(user_id=OWNER)} == {True}
    assert {b["key_masked"] for b in svc.list_backends(user_id=OWNER)} == {groups[0]["key_masked"]}


def test_omitted_key_keeps_the_group_key_for_a_new_model() -> None:
    """在已有供应商下再加一个模型不必重输凭据（这正是拆层要解决的日常动作）。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="chat",
        backends=[
            {
                "name": "chat",
                "provider": "siliconflow",
                "model": "m-a",
                "api_key": "sk-1",
                "usage": "chat",
            }
        ],
        user_id=OWNER,
    )
    assert svc.has_key_for_endpoint("siliconflow", "https://api.siliconflow.cn/v1", user_id=OWNER)
    svc.save(
        default="chat",
        backends=[
            _silicon(
                {
                    "name": "chat",
                    "provider": "siliconflow",
                    "base_url": "https://api.siliconflow.cn/v1",
                    "model": "m-a",
                }
            ),
            _silicon(
                {
                    "name": "second",
                    "provider": "siliconflow",
                    "base_url": "https://api.siliconflow.cn/v1",
                    "model": "m-b",
                }
            ),
        ],
        user_id=OWNER,
    )
    assert [str(g["api_key"]) for g in svc._provider_rows(user_id=OWNER)] == ["sk-1"]  # noqa: SLF001
    # 空串 = 清除，且一次清掉整组（不会出现"半组模型没 key"的状态）。
    svc.save(
        default="chat",
        backends=[
            {
                **_silicon(
                    {
                        "name": "chat",
                        "provider": "siliconflow",
                        "base_url": "https://api.siliconflow.cn/v1",
                        "model": "m-a",
                    }
                ),
                "api_key": "",
            },
            _silicon(
                {
                    "name": "second",
                    "provider": "siliconflow",
                    "base_url": "https://api.siliconflow.cn/v1",
                    "model": "m-b",
                }
            ),
        ],
        user_id=OWNER,
    )
    assert [str(g["api_key"]) for g in svc._provider_rows(user_id=OWNER)] == ["None"]  # noqa: SLF001


def test_group_disappears_with_its_last_model() -> None:
    """删掉组里最后一个模型 = 这个端点不再存在，key 随组一起消失（不留看不见的凭据）。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="chat",
        backends=[
            {
                "name": "chat",
                "provider": "siliconflow",
                "model": "m-a",
                "api_key": "sk-1",
                "usage": "chat",
            },
            {
                "name": "extra",
                "provider": "siliconflow",
                "model": "m-b",
                "base_url": "https://api.siliconflow.cn/v1",
                "usage": "chat",
            },
        ],
        user_id=OWNER,
    )
    assert len(svc.list_providers(user_id=OWNER)) == 1
    svc.save(
        default="chat",
        backends=[{"name": "chat", "provider": "ollama", "model": "m-local", "usage": "chat"}],
        user_id=OWNER,
    )
    assert [g["provider"] for g in svc.list_providers(user_id=OWNER)] == ["ollama"]
    assert svc.list_providers(user_id=OWNER)[0]["has_key"] is False


def test_local_provider_never_stores_a_key() -> None:
    """Ollama 组一律不存 key：历史上测试与种子往里塞过占位串，界面因此谎报"已存凭据"。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="local",
        backends=[
            {
                "name": "local",
                "provider": "ollama",
                "model": "qwen3-vl:8b",
                "api_key": "ollama",
                "usage": "chat",
            }
        ],
        user_id=OWNER,
    )
    group = svc.list_providers(user_id=OWNER)[0]
    assert group["has_key"] is False and group["key_masked"] is None
    assert group["needs_key"] is False


def test_needs_key_is_bool_and_equal_across_catalog_and_group() -> None:
    """`R102-16`：同一契约键在**目录行**（下拉用）与**分组行**（卡片用）上必须同型同值。

    从前目录行发 "0"/"1" 字符串、分组行发布尔 —— JS 里 "0" 是 truthy，"换供应商"那一屏
    会把 Ollama 判成"要 key"（`AddModelDrawer` 曾经 `=== "1"` 判定）。这条并排钉住两处：
    类型都是布尔、值必须相等 —— 变异（把任一处改回字符串）⇒ 本条红。
    """
    svc = ModelSettingsService(_conn())
    svc.save(
        default="local",
        backends=[{"name": "local", "provider": "ollama", "model": "m-local", "usage": "chat"}],
        user_id=OWNER,
    )
    catalog = {str(p["id"]): p for p in provider_catalog()}
    for group in svc.list_providers(user_id=OWNER):
        pid = str(group["provider"])
        assert isinstance(catalog[pid]["needs_key"], bool), f"目录行 {pid} 的 needs_key 不是布尔"
        assert isinstance(group["needs_key"], bool), f"分组行 {pid} 的 needs_key 不是布尔"
        assert catalog[pid]["needs_key"] == group["needs_key"], f"{pid} 两处 needs_key 不同值"
    # 再落一个具体值：Ollama 两边都不得索要 key（字符串时代的 "0" 正是这条的破法）。
    assert catalog["ollama"]["needs_key"] is False


# --------------------------------------------------------------------------- #
# 拆层②：用途派生自引用行
# --------------------------------------------------------------------------- #


def test_usage_is_derived_from_service_references() -> None:
    """`used_by` 就是 service_endpoint 的引用集；从对话序列里摘掉一行 ≠ 删掉这行配置。"""
    conn = _conn()
    svc = ModelSettingsService(conn)
    svc.save(
        default="a",
        backends=[
            {"name": "a", "provider": "ollama", "model": "m-a", "usage": "chat"},
            {"name": "b", "provider": "ollama", "model": "m-b", "usage": "chat"},
        ],
        user_id=OWNER,
    )
    assert [b["usage"] for b in svc.list_backends(user_id=OWNER)] == ["chat", "chat"]
    conn.execute(
        "INSERT INTO service_endpoint (category, id, kind, ref_backend, enabled, sort_order, "
        "builtin) VALUES ('embedding', 'b', 'cloud', 'b', 1, 0, 0)"
    )
    conn.commit()
    by_name = {str(b["name"]): b for b in svc.list_backends(user_id=OWNER)}
    assert by_name["b"]["used_by"] == ["chat", "embedding"]

    svc.save_chat_pool(["a"], user_id=OWNER)  # b 退出对话，但仍服务嵌入
    assert svc.default_backend(user_id=OWNER) == "a"
    assert svc.list_fallbacks(user_id=OWNER) == []
    by_name = {str(b["name"]): b for b in svc.list_backends(user_id=OWNER)}
    assert by_name["b"]["usage"] == "embedding"
    assert by_name["b"]["used_by"] == ["embedding"]
    # 关键：行还在，配置没变小 —— 只是"用于对话"这件事没了。
    assert set(by_name) == {"a", "b"}
    assert svc.effective_settings(
        Settings(model_backends={}), user_id=OWNER
    ).model_backends.keys() == {
        "a",
        "b",
    }


def test_unassigned_model_is_not_mistaken_for_a_chat_backend() -> None:
    """刚加进来、还没被任何服务引用的行 = `unassigned`，不进对话可选列表。"""
    conn = _conn()
    svc = ModelSettingsService(conn)
    conn.execute(
        "INSERT INTO model_provider (id, provider, base_url, api_key, sort_order) "
        "VALUES ('deepseek', 'deepseek', 'https://api.deepseek.com/v1', 'sk-x', 0)"
    )
    conn.execute(
        "INSERT INTO model_backend (name, provider_id, model, sort_order) "
        "VALUES ('fresh', 'deepseek', 'deepseek-chat', 0)"
    )
    conn.commit()
    row = svc.list_backends(user_id=OWNER)[0]
    assert row["usage"] == UNASSIGNED_USAGE
    assert row["used_by"] == []
    # 服务页的模型推理候选按 usage=='chat' 过滤：它不该出现，但配置本身仍然可读。
    assert [b["name"] for b in svc.list_backends(user_id=OWNER) if b["usage"] == "chat"] == []
    assert svc.default_backend(user_id=OWNER) is None


# --------------------------------------------------------------------------- #
# 拆层③：能力位三态（NULL = 没测过，界面要渲染成 `?`）
# --------------------------------------------------------------------------- #


def test_capability_is_a_tri_state_and_survives_an_omitted_save() -> None:
    """省略能力位 = 库里是什么就还是什么（探测结论与"没测过"都不能被无关保存改掉）。"""
    conn = _conn()
    svc = ModelSettingsService(conn)
    svc.save(
        default="vl",
        backends=[
            {
                "name": "vl",
                "provider": "siliconflow",
                "model": "Qwen3-VL",
                "api_key": "sk-x",
                "usage": "chat",
                "supports_vision": True,
            }
        ],
        user_id=OWNER,
    )
    assert svc.list_providers(user_id=OWNER)[0]["models"][0]["supports_vision"] is True
    # 另起一行"从没测过"的（NULL）：新添加流程就是这个状态，界面要渲染成 `?`。
    conn.execute(
        "INSERT INTO model_provider (id, provider, base_url, api_key, sort_order) "
        "VALUES ('openai', 'openai', 'https://api.openai.com/v1', 'sk-k', 1)"
    )
    conn.execute(
        "INSERT INTO model_backend (name, provider_id, model, sort_order) "
        "VALUES ('unprobed', 'openai', 'gpt-x', 1)"
    )
    conn.commit()
    models = {m["name"]: m for g in svc.list_providers(user_id=OWNER) for m in g["models"]}
    assert models["unprobed"]["supports_vision"] is None
    assert models["unprobed"]["supports_tools"] is None
    # 运行时那侧必须有确定值：未探测 = 放行（与 P1-2"只拦确定的否"同一条纪律）。
    rows = {str(b["name"]): b for b in svc.list_backends(user_id=OWNER)}
    assert rows["unprobed"]["supports_vision"] is False
    assert rows["unprobed"]["supports_tools"] is True

    svc.save(
        default="vl",
        backends=[
            {"name": "vl", "provider": "siliconflow", "model": "Qwen3-VL-32B", "usage": "chat"},
            {
                "name": "unprobed",
                "provider": "openai",
                "model": "gpt-x",
                "usage": "chat",
                "base_url": "https://api.openai.com/v1",
            },
        ],
        user_id=OWNER,
    )
    models = {m["name"]: m for g in svc.list_providers(user_id=OWNER) for m in g["models"]}
    assert models["vl"]["supports_vision"] is True  # 没提交这一列 → 探测结论仍在
    assert models["unprobed"]["supports_vision"] is None  # NULL 也没被悄悄写成"不支持"


# --------------------------------------------------------------------------- #
# 拆层④：搬层无损（旧库 → 两层 + chat 引用）
# --------------------------------------------------------------------------- #

_LEGACY_DDL = """
CREATE TABLE model_provider (
    id TEXT PRIMARY KEY, provider TEXT NOT NULL, label TEXT, base_url TEXT,
    api_key TEXT, sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE service_endpoint (
    category TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'cloud',
    ref_backend TEXT, enabled INTEGER NOT NULL DEFAULT 1, sort_order INTEGER NOT NULL DEFAULT 0,
    builtin INTEGER NOT NULL DEFAULT 0, user_id TEXT, PRIMARY KEY (category, id)
);
-- 上面这行 user_id 列：与"经 `_migrate` 走完形状迁移后的新表"同形（B1b 加的列，仅 chat
-- 引用行带主人；能力行 NULL = 设备级）。真实升级路径里这一列由 `_migrate` 的 DROP+重建
-- （老形态）或手写 ADD COLUMN（引用形态）保证存在，这里镜像成同一形状才不会把"迁移写列"
-- 误测成"迁移失败"。
CREATE TABLE kernel_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TIMESTAMP);
CREATE TABLE model_backend (
    name TEXT PRIMARY KEY, provider TEXT NOT NULL, base_url TEXT, model TEXT NOT NULL,
    api_key TEXT, sort_order INTEGER NOT NULL DEFAULT 0, usage TEXT NOT NULL DEFAULT 'chat',
    num_ctx INTEGER, supports_vision INTEGER NOT NULL DEFAULT 0,
    supports_tools INTEGER NOT NULL DEFAULT 1
);
"""


def test_legacy_db_moves_into_two_layers_without_losing_config() -> None:
    """三行旧数据（两行同一把 key）→ 两个组、一把 key、chat 顺序与默认一个不变。"""
    conn = connect(":memory:")
    conn.executescript(_LEGACY_DDL)
    conn.executescript(
        "INSERT INTO model_backend (name, provider, base_url, model, api_key, sort_order, "
        "usage, num_ctx, supports_vision, supports_tools) VALUES "
        "('vl',  'siliconflow', 'https://api.siliconflow.cn/v1', 'Qwen3-VL', 'sk-shared', 1, "
        " 'chat', NULL, 1, 0),"
        "('chat','siliconflow', 'https://api.siliconflow.cn/v1', 'DeepSeek', 'sk-shared', 0, "
        " 'chat', NULL, 0, 1),"
        "('local','ollama', 'http://localhost:11434', 'qwen3-vl:8b', NULL, 2, 'chat', 8192, 1, 1);"
    )
    conn.execute("INSERT INTO kernel_meta (key, value) VALUES ('model_default', 'local')")
    conn.execute("INSERT INTO kernel_meta (key, value) VALUES ('model_fallbacks', '[\"chat\"]')")
    conn.commit()

    # 与生产同一步序：形状迁移先补列再搬层（`core/storage/migrations.py` 的 step 顺序就是这个），
    # 所以搬层之后那些组是**有主人**的 —— 老库里没有归属这回事，它们落进列默认值那份。
    # `skip=SHAPE_TABLES` 是第一遍补列的规矩（`model_backend` 那些列由整表重建负责）。
    assert "model_provider.user_id" in reconcile_columns(conn, skip=SHAPE_TABLES)
    assert migrate_to_provider_layers(conn) == 2
    assert migrate_to_provider_layers(conn) == 0  # 幂等：搬过就不再搬

    svc = ModelSettingsService(conn)
    groups = {str(g["id"]): g for g in svc._provider_rows(user_id=OWNER)}  # noqa: SLF001
    assert len(groups) == 2, "同一端点的两行必须归成一个组"
    assert groups["siliconflow"]["api_key"] == "sk-shared"
    assert [b["name"] for b in svc.list_backends(user_id=OWNER)] == ["chat", "vl", "local"]
    # 默认与回退顺序照搬：local 仍是第 1 位，chat 第二（旧链），vl 跟在后面。
    assert svc.default_backend(user_id=OWNER) == "local"
    assert svc.list_fallbacks(user_id=OWNER) == ["chat", "vl"]
    # 旧列的三行用途都在：都是 chat；能力位与 num_ctx 原样跟行。
    by_name = {str(b["name"]): b for b in svc.list_backends(user_id=OWNER)}
    assert by_name["vl"]["supports_vision"] is True and by_name["vl"]["supports_tools"] is False
    assert by_name["local"]["num_ctx"] == 8192
    # kernel_meta 里的第二处默认/回退链被清掉（事实面只剩引用行的顺序）。
    left = conn.execute(
        "SELECT key FROM kernel_meta WHERE key IN ('model_default','model_fallbacks')"
    ).fetchall()
    assert left == []


def test_a_declared_column_without_a_reader_fails_loud(conn: object) -> None:
    """S-1 的那道守卫：加进 `ModelBackend` 却没写读取器 ⇒ 当场抛，不是静默读成 None。

    从前"加一列要动 7 处"里最坏的一处就是读侧：漏了不报错，只是那一列永远是 None，
    症状是"设了但看不见"。现在它变成一条明确的错误。
    """
    from rolecard_agent.config import ModelBackend
    from rolecard_agent.core.model_settings import _value_columns

    bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)  # type: ignore[attr-defined]
    conn.execute("ALTER TABLE model_backend ADD COLUMN new_thing REAL")  # type: ignore[attr-defined]
    conn.commit()  # type: ignore[attr-defined]
    ModelBackend.model_fields["new_thing"] = ModelBackend.model_fields["num_ctx"]
    try:
        with pytest.raises(ModelSettingsError, match="没写怎么读它"):
            _value_columns(conn)
    finally:
        ModelBackend.model_fields.pop("new_thing", None)


def test_only_declared_value_columns_need_readers() -> None:
    """`R102-28` 的边界，口径收窄后的两面各钉一次。

    判据管的是**声明进 `ModelBackend` 的值列**（上面那条：漏读取器当场抛）。**只加在
    schema.sql 的列不走这条** —— 它们是 `unmanaged_backend_columns` 的范围：原样携带、
    不读不写，是仓库有意支持的形态（R26-04 的携带机制，见上面那条 `carries_over…`）。
    从前那句"加列必须走 `_COLUMN_READERS`"比判据宽，红在宣称不在行为 —— 这条把边界钉住。
    """
    from rolecard_agent.core.model_settings import _value_columns, unmanaged_backend_columns

    conn = _conn()
    conn.execute("ALTER TABLE model_backend ADD COLUMN top_p REAL")  # type: ignore[attr-defined]
    conn.commit()  # type: ignore[attr-defined]
    _value_columns(conn)  # 不抛：它不是**声明的值列**
    assert "top_p" in unmanaged_backend_columns(conn)


def test_effective_settings_carries_every_value_column_from_the_row(conn: object) -> None:
    """表里的值列要**原样**进 `ModelBackend`（S-1 的等价性那一半）。

    上面那条用 `_value_columns` 钉"缺 reader 会抛"；这条钉"值真的流过去了" —— 把构造从
    手写十一个字段换成 `_backend_from_row` 之后，读错列、用错转换器都会在这里现形。
    （刻意**不**在这里模拟"加一列"：pydantic v2 里往 `model_fields` 塞一个字段不会让构造
    真的接受它，那样写出来的是一条假绿。真加列的那条路由上面 `_value_columns` 守着。）
    """
    svc = ModelSettingsService(conn)  # type: ignore[arg-type]
    svc.save(
        user_id=OWNER,
        default="x",
        backends=[
            {
                "name": "x",
                "provider": "ollama",
                "base_url": "http://localhost:11434",
                "model": "qwen3:8b",
                "api_key": None,
                "usage": "chat",
            }
        ],
    )
    # 采样惩罚与能力位不在 `save()` 的入参里（各有自己的写入点），所以直接写库。
    conn.execute(  # type: ignore[attr-defined]
        "UPDATE model_backend SET num_ctx = 8192, supports_vision = 1, supports_tools = 0,"
        " repeat_penalty = 1.25, frequency_penalty = 0.1, presence_penalty = 0.2"
        " WHERE name = 'x'"
    )
    conn.commit()  # type: ignore[attr-defined]

    backend = svc.effective_settings(Settings(), user_id=OWNER).backend("x")
    assert backend.num_ctx == 8192
    assert backend.supports_vision is True and backend.supports_tools is False
    assert (backend.repeat_penalty, backend.frequency_penalty, backend.presence_penalty) == (
        1.25,
        0.1,
        0.2,
    )


# --------------------------------------------------------------------------- #
# P3-11: 端点/key 留空 = 用**这一档**的默认值，不是 SDK 自己的默认值
# --------------------------------------------------------------------------- #


def test_provider_default_base_url_only_knows_the_catalog() -> None:
    """目录里的档有默认端点；目录外的自定义网关没有（返回 None，不替用户编一个）。"""
    assert provider_default_base_url("magpie") == DEFAULT_MAGPIE_BASE_URL
    assert provider_default_base_url("openai") == "https://api.openai.com/v1"
    assert provider_default_base_url("my-own-gateway") is None


def test_provider_key_hint_is_the_public_gateway_name_only() -> None:
    """「可直接用的 key」只有本机网关有；别的档一律 None（要用户自己的凭据）。"""
    assert provider_key_hint("magpie") == "magpie-rolecard"
    assert provider_key_hint("openai") is None
    assert provider_key_hint("ollama") is None


def test_blank_endpoint_and_key_fall_back_to_the_catalog_row() -> None:
    """审计实测的那条：库里存 NULL/NULL 的网关行，运行时必须仍打到网关、仍按应用名记账。

    从前 `endpoint_key` 把 NULL 当目录默认端点算（界面与用量账认作网关），`_backend_from_row`
    却原样透传 None —— langchain-openai 于是落到它自己的 `api.openai.com` 并抛
    `Missing credentials`。两张事实面必须给同一个答案。
    """
    svc = ModelSettingsService(_conn())
    svc.save(
        default="gw",
        backends=[
            {"name": "gw", "provider": "magpie", "model": "group/cheap-first", "usage": "chat"}
        ],
        user_id=OWNER,
    )
    backend = svc.effective_settings(Settings(), user_id=OWNER).backend("gw")
    assert backend.base_url == DEFAULT_MAGPIE_BASE_URL
    assert backend.api_key == "magpie-rolecard"


def test_pasted_full_endpoint_url_matches_existing_credentials_group() -> None:
    """粘贴完整接口 URL（…/v1/chat/completions）必须命中已存凭据组，不新建无 key 组。

    从前 endpoint_key 只 strip()，而 validate_base_url 才裁后缀；于是保存时归一、
    查组时不归一，deeepseek 已有 key 却命中不到，save 又建出 deepseek-2 无 key 组。
    """
    from rolecard_agent.core.model_settings.migration import endpoint_key

    assert endpoint_key("deepseek", "https://api.deepseek.com/v1/chat/completions") == endpoint_key(
        "deepseek", "https://api.deepseek.com/v1"
    )
    svc = ModelSettingsService(_conn())
    svc.save(
        default="deepseek",
        backends=[
            {
                "name": "deepseek",
                "provider": "deepseek",
                "model": "deepseek-chat",
                "usage": "chat",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-existing",
            }
        ],
        user_id=OWNER,
    )
    svc.save(
        default="deepseek-pasted",
        backends=[
            {
                "name": "deepseek-pasted",
                "provider": "deepseek",
                "model": "deepseek-chat",
                "usage": "chat",
                "base_url": "https://api.deepseek.com/v1/chat/completions",
            }
        ],
        user_id=OWNER,
    )
    effective = svc.effective_settings(Settings(), user_id=OWNER)
    assert effective.backend("deepseek-pasted").api_key == "sk-existing"


def test_explicit_endpoint_and_key_win_over_the_catalog_row() -> None:
    """用户自己填了就照用户的：兜底只补空位，不覆盖已存的值。"""
    svc = ModelSettingsService(_conn())
    svc.save(
        default="gw",
        backends=[
            {
                "name": "gw",
                "provider": "magpie",
                "model": "m",
                "base_url": "http://192.168.1.9:3425/v1",
                "api_key": "magpie-other-box",
                "usage": "chat",
            }
        ],
        user_id=OWNER,
    )
    backend = svc.effective_settings(Settings(), user_id=OWNER).backend("gw")
    assert backend.base_url == "http://192.168.1.9:3425/v1"
    assert backend.api_key == "magpie-other-box"


def test_seed_from_env_writes_the_gateway_name_instead_of_a_null_key() -> None:
    """env 播种同理：env 里没写 key 的网关行要落 `magpie-rolecard`，落 NULL 会 401 在第一次对话。"""
    env = Settings(
        model_backends={
            "gw": ModelBackend(provider="magpie", model="group/cheap-first", base_url=None),
        },
        model_default="gw",
        model_fallbacks=[],
    )
    svc = ModelSettingsService(_conn())
    assert svc.seed_from_env(env, user_id=OWNER) == 1
    # key 存在凭据组上（同一端点的多个模型共用一把），所以读的是组那一行。
    group = svc.list_providers(user_id=OWNER)[0]
    assert group["provider"] == "magpie" and group["has_key"] is True
    assert group["key_masked"] and group["key_masked"].endswith("card")
    runtime = svc.effective_settings(Settings(), user_id=OWNER).backend("gw")
    assert runtime.api_key == "magpie-rolecard"


# -- 凭据掩码：全仓唯一实现（审计 P0，2026-12-27） -----------------------------------


def test_mask_key_short_keys_are_all_dots() -> None:
    """≤8 字符**全打点**：`raw[:3]…raw[-4:]` 对 7 字符的 key 会把整个 key 拼回来。

    这条守的是"宁可少显示一个字符，也不把可用的凭据还原出来"（审查报告 L2）。
    8 是边界而不是巧合：9 字符的 key 掩码成 3+1+4 = 8 个可见字符，正好比原文短一位。
    """
    for raw in ("a", "sk", "abcdefgh"):
        assert mask_key(raw) == "•" * len(raw), raw
    # 空串走的是"没配"那一臂（`if not raw`），不是"全打点 0 个" —— 见下面那条 None 的用例。
    assert mask_key("") is None


def test_mask_key_long_keys_keep_three_and_four() -> None:
    """≥9 字符：首三 + `…` + 尾四（引用行与 model_backend 共用这一份，输出必须逐字相同）。"""
    assert mask_key("sk-123456") == "sk-…3456"  # 9 字符：最短的"不整把拼回来"那一档
    assert mask_key("sk-abcdefcret") == "sk-…cret"
    # 与 `tests/test_model_layers_api.py` 里那条端点级断言（"sk-…cret"）同一个期望值。
    assert mask_key("sk-super-secret") == "sk-…cret"


def test_mask_key_passes_none_through() -> None:
    """没配 key 的引用行必须是 `None` 而不是空串 —— 前端靠它区分"没配"与"配了空"。"""
    assert mask_key(None) is None


def test_the_two_call_sites_cannot_drift_apart() -> None:
    """引用行与 model_backend 的掩码**必须**是同一份实现。

    从前它们各有一份函数体逐字相同的副本，两份 docstring 各自写着"与对方同一纪律" ——
    那正是判据会漂移的告示。掩码是凭据防泄漏的唯一闸门：改一处漏一处 = 密钥回明文。
    断言 `EndpointConfig.to_api` 与 `mask_key` 对同一输入给出逐字相同的输出，且该模块
    里**不再有**第二份实现。
    """
    from rolecard_agent.core.models import services as services_module

    assert not hasattr(services_module, "_mask_key"), "引用行又长出了第二份掩码实现"
    cfg = services_module.EndpointConfig(
        id="e",
        label="L",
        kind="cloud",
        base_url="https://x/v1",
        api_key="sk-super-secret",
        model="m",
        enabled=True,
        builtin=False,
    )
    assert cfg.to_api()["key_masked"] == mask_key("sk-super-secret") == "sk-…cret"
