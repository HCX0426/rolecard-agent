# api 层

HTTP 绑定：路由、中间件、鉴权、访问档、SSE 成帧、错误翻译、诊断导出。**只做协议，不做业务。**

## 入口

- 装配：`main.py:183` 的 `create_app(sqlite_path=None, *, model, model_factory, tracer, limiter_clock) -> FastAPI`。
- 请求期注入：`deps.py:65` 的 `AppContext`（内核 `Runtime` 的读穿视图，可变量只有一份）、
  `deps.py:210` 的 `get_context`、`deps.py:221` 的 `get_actor`、`deps.py:48` 的 `get_thread`。
- 路由：`routers/` 下 16 个模块各导出一个 `router`，由 `create_app` 逐个 `include_router`。

## 职责

管：URL → 依赖 → 服务调用 → 响应模型这一段；访问档判定（`access.classify` / `access.allowed`）、
凭据解析（`auth.resolve_actor`）、限流（`ratelimit.Limiter`）、请求体上限（`body_cap.BodyCapMiddleware`）、
事件流成帧（`chat.sse` / `chat.chat_events`）、消息视图（`message_view.serialize_message`）、
错误翻译（`errors.register_error_handlers`）、崩溃现场导出（`diagnostics.build_diagnostics_zip`）。

不管：任何 SQL、任何业务判据、任何域专名。本层 import 具体域的接缝**当前为零**——
`scripts/consistency/checks_domain.py:112` 的 `api domain seams` 那把尺子盯着，登记名单为空；
域的路由由 `DomainSpec.router_contrib` 交回来挂载，见 `../domains/README.md`。
响应形状不在本层定义，见 `../contracts/README.md`。

## 依赖

- 依赖：`domains`、`features`、`core`、`roles`、`rag`、`contracts`、`base`、`storage`、`config`。
- 被依赖：无（分层图的最上端）。
- 方向契约在 `pyproject.toml` 的 `[tool.importlinter]`。

## 接口

本包 `__init__.py` 为空，没有 `__all__`，对外以文件为入口：

- `main.create_app(...) -> FastAPI`
- `deps.AppContext`：字段 `runtime`、`actor`、`_user_id`；方法 `for_request(request) -> AppContext`
- `deps.get_thread(conn, thread_id, *, user_id)`（不存在或不是你的都 404）
- `access.classify(path, method="GET") -> str`、`access.allowed(path, method, *, ip, authenticated, enforce, role, roles_in_effect=False) -> bool`、`access.allowed_hosts(raw) -> frozenset[str]`
- `auth.resolve_actor(*, authorization, api_key, settings) -> Actor`、`auth.client_ip(headers, *, peer="", trusted=()) -> str`、`auth.auth_required(*, mode, ip, path, exempt, method="GET") -> bool`
- `ratelimit.Limiter(per_minute, *, clock=None)`、`body_cap.BodyCapMiddleware(app, *, limit)`
- `chat.sse(event) -> str`、`chat.chat_events(graph, *, graph_input, config, role_summary, tracer=None, usage_recorder=None, after_turn=None)`
- `message_view.serialize_message(message, call_args=None)`、`message_view.expand_to_turns(messages, ids) -> list[str]`
- `errors.register_error_handlers(app) -> None`、`diagnostics.install_unhandled_recorder(app) -> None`、`diagnostics.build_diagnostics_zip(request=None, sqlite_path=None) -> bytes`

## 测试

归属（本层自己判据，共 20 个文件）：

`pytest tests/unit/test_api_errors.py tests/unit/test_appearance_api.py tests/unit/test_body_cap.py tests/unit/test_build_info.py -q`
`pytest tests/unit/test_card_import.py tests/unit/test_chat_epoch.py tests/unit/test_data_export_api.py tests/unit/test_deep_health.py -q`
`pytest tests/unit/test_diagnostics_export.py tests/unit/test_domains_error_paths.py tests/unit/test_error_recorder_wiring.py tests/unit/test_fault_injection.py -q`
`pytest tests/unit/test_health_data_root.py tests/unit/test_knowledge_manage_api.py tests/unit/test_local_origin_guard.py tests/unit/test_ratelimit.py -q`
`pytest tests/unit/test_response_models_seed_surface.py tests/unit/test_route_access.py tests/unit/test_serialize_message.py tests/unit/test_settings_runtime.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
