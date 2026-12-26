# base 层

内核与所有上层共享的**零业务知识**原语：文本取值、来源标记、路径发现、观测出口、身份、审计咽喉。

## 入口

- 路径与数据根：`paths.py`（`repo_root`、`bundle_root`、`user_data_root`、`data_paths`、`path_from_config`、`bundled_ocr_worker`）。
- 观测：`observability.py`（`Tracer` 协议、`TraceEvent`、`LocalTracer`、`NullTracer`、`make_tracer`、`logline`、`redact`、`timer`）。
- 文本：`text.py:26` 的 `text_of(message) -> str`；`markers.py` 的 `UNVERIFIED_MARKER` / `AI_TEXT_MARKER`。
- 时间：`timestamps.py` 的 `parse_sqlite_utc(raw) -> datetime | None` 与 `SQLITE_UTC_FORMAT`
  —— sqlite `CURRENT_TIMESTAMP` 列的**唯一**解析口径（空值给 `None`，畸形串抛 `ValueError`）。
- 身份：`identity.py:120` 的 `resolve_identity(conn, actor_id, *, fallback)`。
- 身份常量：`app_identity.py` 的 `APP_NAME`——**全仓唯一零 import 模块**，什么都不许 import。

## 职责

管：不属任何域、任何流程的「谁都要问一遍」的原语。准入判据只有两条（写在本包 `__init__.py`）：
① 只依赖 stdlib / 第三方 / `config` / `storage`；② 说的不是某一个域或某一条流程的事。

不管：业务表 SQL（见 `../storage/README.md`）、内核流程与装配（见 `../core/README.md`）、任何域或 API 语义。
这些件从前住在 `core`，于是 `rag` / `roles` 想用一个 `text_of` 就得反向 import 内核，
`core ↔ rag`、`core ↔ roles` 两条双向边就是这样长出来的——下沉到本层后上层依赖下层是唯一方向。

## 依赖

- 依赖：`storage`、`config`。
- 被依赖：`api`、`domains`、`features`、`core`、`roles`、`rag`。
- 新增一格的时机：当你正准备写「从 core 里借一个原语」的那个 import 时。

## 接口

本包 `__init__.py` 只有 docstring，没有 `__all__`，以各文件定义为准。有 `__all__` 的只有
`outbound.py`（`get`、`post`）与 `error_signatures.py`：

- `text.text_of(message: Any) -> str`
- `timestamps.parse_sqlite_utc(raw: object) -> datetime | None`、`timestamps.SQLITE_UTC_FORMAT`
- `paths.is_frozen() -> bool`、`paths.repo_root() -> Path`、`paths.bundle_root() -> Path`、`paths.user_data_root() -> Path`、`paths.data_paths() -> dict[str, Path]`、`paths.path_from_config(value) -> Path`、`paths.bundled_ocr_worker()`
- `observability.Tracer`（协议，方法 `emit(event: TraceEvent) -> None`，实现方**永不抛异常**）、`observability.make_tracer(settings) -> Tracer`
- `error_signatures.record(exc) -> str`、`error_signatures.recent_signatures() -> dict[str, float]`
- `audit.AuditTrail(conn=None)`、`audit.tool_audit(...)`、`audit.read_audit_page(conn, *, limit, before_id=None)`
- `probes.vision_capability(base_url, model, *, use_cache=True) -> bool | None`、`probes.ollama_reachable(base_url) -> bool`
- `metrics.EventCounts`、`scopes.current_knowledge_scopes()`、`scopes.current_role_id()`
- `outbound.get(url, **kwargs)`、`outbound.post(url, **kwargs)`

## 测试

归属（共 13 个文件）：

`pytest tests/unit/test_consensus.py tests/unit/test_data_root.py tests/unit/test_error_signatures.py tests/unit/test_identity_scoping.py -q`
`pytest tests/unit/test_logline.py tests/unit/test_metrics.py tests/unit/test_observability.py tests/unit/test_ocr_bundled_worker.py -q`
`pytest tests/unit/test_ollama_probes.py tests/unit/test_paths.py tests/unit/test_rag.py tests/unit/test_reachout_scheduled.py -q`
`pytest tests/unit/test_text_of.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
