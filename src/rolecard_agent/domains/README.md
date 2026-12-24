# domains

**域的插件接缝**：每个域用一份 `SPEC` 自描述，装配点只读声明、从不点域名。当前仓里**零个具体域目录**，
只有接缝本身。

## 入口

- `spec.py:155` 的 `DomainSpec`（frozen dataclass）：一个域的全部自描述内容，字段即契约——
  `id`（必须与目录名逐字相等，也是 plugin 表的 `plugin_id`）、`tool_factory`、
  `query_service_factory`、`seed_roles`、`write_tool_names`、`router_contrib`。
- `registry.py:136` 的 `build_registry(...) -> ToolRegistry`：装配点。把内核工具与每个域的
  `tool_factory` 结果拼成一个工具注册表。
- `registry.py:91` 的 `discover_specs(root=None) -> tuple[DomainSpec, ...]`：扫目录枚举所有域；
  缺 `SPEC` 或 `id != 目录名` 时**启动即红**，不会静默跳过。
- `registry.py:116` 的 `build_query_services(conn) -> dict[str, DomainQueryService]`、
  `:107` 的 `domain_seed_roles()`。

## 职责

管：域的发现与校验、工具注册表装配、查询服务映射、种子角色汇总、域路由的挂载点。

不管：
- 域**内部**实现（工具、查询、路由体）→ 各自 `domains/<name>/`，本包只认 `SPEC` 这层皮。
- HTTP 协议细节 → `../api/README.md`；响应形状 → `../contracts/README.md`。
- 内核工具本体 → `../core/README.md` 的 `tools` 子包。

**新增一个域的完整动作**：建 `domains/<name>/` 并导出 `SPEC`。`registry` / `api/main` /
`bootstrap` / `roles/seed` 一行不改。缺 `SPEC`、`id` 与目录名不符都会在 `discover_specs()` 就红。
运行期开关是**操作员动作**（写 plugin 表），永不暴露成 LLM 工具。

两条硬纪律：
- `domains → api` 的反向 import **不存在**，由 `scripts/consistency/checks_domain.py` 的
  `api domain seams` 盯着（登记名单为空）。
- `write_tool_names` 声明的是**不可重试**的写工具；谁能安全重试是工具的性质，不是宿主的知识。

## 依赖

- 依赖：`core`、`roles`、`rag`、`base`、`storage`、`config`。
- 被依赖：`api`（`main.create_app` 调 `discover_specs` + `build_registry` + `build_query_services`）。
- 本包是全仓**唯一的域扩展点**，改 `DomainSpec` 的字段等于改所有域的契约——
  加字段必须给默认值，否则每个 `SPEC` 都要跟着改。

## 接口

`__init__.py` 为空；`registry.py:279` 有 `__all__`：

- `registry.__all__ = ['DOMAINS', 'DomainSpec', 'build_query_services', 'build_registry', 'discover_specs', 'domain_seed_roles']`
- `spec.DomainSpec(id, tool_factory, query_service_factory=None, seed_roles=(), write_tool_names=frozenset(), router_contrib=None)`
- `spec.RouterHost`（协议）：`conn`、`tracer`、`app_state`、`settings`、`ocr_candidates()`
- `spec.ActorLike`（协议）：只要求有 `id`
- `spec.RouterDeps(get_context, get_actor, query_services)`、`spec.RouterContrib`、`spec.DomainToolContext`

## 测试

`pytest tests/unit/test_domain_spec.py tests/unit/test_roles_seed.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
