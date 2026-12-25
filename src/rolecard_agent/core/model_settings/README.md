# model_settings（模型配置）

模型配置的读 / 写 / 合成 / 迁移。**`effective_settings` 是「这一轮用哪份配置」的唯一咽喉。**
本包由 1624 行的单文件模块按职责拆开（2026-10-04 审查快照 P1-6），导出面与拆分前逐字相同。

## 入口

- 包级：`__init__.py` 的 `__all__`（35 个名字，见下「接口」）。调用方**只认这一份导出**，
  不 import 包内 mixin —— `rg` 实测：`core/model_settings/` 之外没有任何模块引用 `service` / `read` / `save` / `write` / `effective` / `rows` 的文件路径。
- 装配：`core/bootstrap.py:52` 导入、`:452` 建 `ModelSettingsService(conn)`、`:457` `seed_from_env`、`:458` `normalize_providers`、
  `:465` `effective_settings` 交给 `assembler.build_graph`。
- 运行期合成：`core/assembler.py:217`（每轮图重建时调 `effective_settings`）。
- 迁移：`core/storage/migrations.py:37` 的 `shape.model_backend_provider_layers` 步骤调 `migrate_to_provider_layers`。
- HTTP：`api/routers/settings_models.py`（读写主入口）、`api/routers/services.py`（服务端点页签）、`api/routers/sync.py`、
  `api/routers/sessions.py`、`api/routers/local_service.py`、`api/deps.py:155`（`AppContext.model_settings`）。
- 探测：`core/probes/model_probe.py`、`core/probes/service_probe.py`、`core/telemetry/probes.py`（都只用 `client_style` 这类规则函数）。

## 职责

管：`model_provider`（凭据层）与 `model_backend`（模型层）两张表的全部读写、两层之间的归一、
`effective_settings` 的合成、旧形态到两层的搬层迁移，以及供应商目录/别名/端点校验这些规则。

不管：**真的去发请求**（能力探测在 `core/probes`，模型解析在 `core/models/model_resolver.py`）、
**UI 的呈现取舍**（前端）、**谁在用它**（`user_id` 由调用方交进来，本包不推断当前用户）、
**`usage` 列的写入**（派生只读，唯一写入口是「服务」页签的 `service_endpoint` 引用行）。

## 依赖

- 依赖（实测 `rg -n '^from rolecard_agent' src/rolecard_agent/core/model_settings`）：`config`（`ModelBackend`、`Settings`、`MAX_FALLBACKS`、
  三个默认端点常量）、`storage.db`（`SqlConnection`、`quote_ident`）、`base.identity.DEFAULT_USER_ID`、`base.observability.logline`。
- 被依赖（实测 `rg -n 'model_settings' src/rolecard_agent --glob '*.py'`，排除本包）：`core.bootstrap`、`core.assembler`、
  `core.agent.graph`、`core.storage.migrations`、`core.probes.{model_probe,service_probe}`、`core.telemetry.probes`、
  `api.deps`、`api.errors`、`api.routers.{settings,services,sync,sessions,local_service,health,roles}`。
- 包内只许**单向**：`service` → 四个 mixin → `rows` / `rules`；`migration` 只依赖 `rules`（`__init__.py` docstring 钉的）。

## 接口

包级导出（抄自 `__init__.py::__all__`）：

- 服务：`ModelSettingsService`（`service.py`），四个 mixin 装成一张表：
  `_ReadMixin`（`read.py`）、`_SaveMixin`（`save.py`）、`_WriteMixin`（`write.py`）、`_EffectiveMixin`（`effective.py`）。
- 服务方法（定义处签名）：`save(*, user_id, default, backends, fallbacks=None)`、`group_for(*, user_id, group_id=None, provider=None, base_url=None)`、
  `add_model(*, user_id, model, provider=None, base_url=None, api_key=None, group_id=None, name=None, num_ctx=None, supports_vision=None, supports_tools=None)`、
  `set_num_ctx(name, num_ctx, *, user_id)`、`set_sampling(name, values, *, user_id)`、`sampling(name, *, user_id)`、
  `set_capabilities(name, given, *, user_id)`、`remove_model(name, *, user_id)`、`normalize_providers()`、`seed_from_env(env_settings, *, user_id)`、
  `effective_settings(env_settings, *, user_id) -> Settings`、`list_backends(*, user_id)`、`list_providers(*, user_id)`、
  `default_backend(*, user_id)`、`list_fallbacks(*, user_id)`、`save_chat_pool(names, *, user_id)`、
  `stored_api_key` / `stored_group_key` / `has_key_for_endpoint`。
- 规则（`rules.py`）：`ModelSettingsError`、`validate_base_url`、`normalize_provider`、`client_style`、`is_keyless_provider`、
  `provider_default_base_url`、`provider_key_hint`、`provider_catalog`、`provider_label`、`mask_key`；
  常量 `MODEL_PROVIDERS`、`PROVIDER_ALIASES`、`KEYLESS_PROVIDERS`、`BACKEND_USAGES`、`CHAT_CATEGORY`、
  `UNASSIGNED_USAGE`、`USAGE_DISPLAY_ORDER`。
- 行与列（`rows.py`）：`SAVE_MANAGED_COLUMNS`、`backend_is_local`、`declared_model_names`、`unmanaged_backend_columns`；
  包内私用但对外导出的 `_backend_from_row` / `_capability_of` / `_opt_int` / `_opt_float` / `_tri_state` /
  `_vision_of` / `_tools_of` / `_derived_usage` / `_sorted_usages` / `_value_columns` / `_kind_of_names`。
- 迁移（`migration.py`）：`endpoint_key(provider, base_url) -> tuple[str, str | None]`、`migrate_to_provider_layers(conn) -> int`。

## 测试

按文件反查（`rg -l 'model_settings' tests`），本包自己判据的文件：

`pytest tests/unit/test_model_settings.py tests/unit/test_model_ownership.py tests/unit/test_model_probe.py tests/unit/test_service_endpoints.py -q`
`pytest tests/unit/test_deep_health.py tests/unit/test_identity_scoping.py tests/unit/test_audit_trail.py tests/unit/test_stale_reference_paths.py -q`
`pytest tests/test_model_settings_api.py tests/integration/test_legacy_schema_upgrade.py tests/integration/test_cloud_only_shape.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`。
