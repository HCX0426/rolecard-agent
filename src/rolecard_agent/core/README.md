# core（内核）

装配好的运行时 + 对话图 + 全部通用机制：本层不认识任何具体域、任何产品功能。

## 入口

- 装配：`bootstrap.py` 的 `build_runtime(*, domains, query_services_factory, registry_factory,
  proactive_factory, sqlite_path=None, env_settings=None, model=None, model_factory=None,
  tracer=None) -> Runtime`。四个必填参数刻意没有默认值：给默认就等于允许宿主「忘了接」而没有声音。
- 运行时容器：`bootstrap.py:154` 的 `class Runtime`。可变量（`state` / `knowledge` / `registry`）
  只有这一份；读穿一律走 `rt.assembly.conn` 这类容器直读，本对象不再多一层转调门面。
- 图与热重建：`assembler.py` 的 `build_graph(rt, model, registry, eff)`、`rebuild(rt) -> None`；
  装配产物容器 `Assembly`、`RuntimeKernel`（协议）、`build_knowledge`、`assemble_registry`。
- 一轮对话：`agent/turn.py` 的 `run_turn`（产出结构化轮次事件，不知道 HTTP、不知道 SSE）。

## 职责

管：装配顺序（建库 → 播种 → 服务实例化 → 知识库/注册表/图）、图的两节点循环、工具代数、
模型配置合成、会话/记忆/上传/主动开口的机制实现、保留策略、更新检查、构建信息。

不管：HTTP 与鉴权（`../api`）、响应形状（`../contracts`）、角色卡服务（`../roles`）、
知识库检索本体（`../rag`）、一张张业务表的 SQL（`../storage`）、零业务原语（`../base`）。
域的知识以**工厂**传进来（`query_services_factory` / `registry_factory` / `proactive_factory`），
本层不认识任何具体域，见 `../domains/README.md`。

## 依赖

- 依赖：`roles`、`rag`、`base`、`storage`、`config`。
- 被依赖：`api`、`domains`、`features`。
- 方向契约在 `pyproject.toml` 的 `[tool.importlinter]`。

## 包内子包

顶层文件：`bootstrap.py`（装配）、`assembler.py`（图/热重建）、`runtime_settings.py`（运行期设置）、
`retention.py`（`run_retention(conn, settings, *, backup_dir) -> dict[str, int]`、`prune_retention_tables`）、
`artifacts.py`（`sidecar_bundle` / `sidecar_exe` / `installed_dir` / `artifact_name` / `parse_artifact_name`）、
`build_info.py`（`read_build_info() -> BuildInfo`）、`update_check.py`（`check_update`）。

| 子包 | 管什么 | 入口文件 |
|---|---|---|
| `agent` | 对话图：两节点循环、轮次事件、系统提示拼装、思考捕获、输出侧守卫 | `turn.py`、`nodes.py`、`graph.py`、`guard.py` |
| `common` | 跨机制公用骨架：工作区、token 账、线程锁、线程池、周期任务、时钟、审批状态机、复读拦截 | `workspace.py`、`approvals.py`、`periodic.py` |
| `domain` | 域查询服务抽象与通用领域数据服务（core 侧，向下无依赖） | `domain_service.py`、`domain_data.py` |
| `ingest` | 上传 → 解析 → 建索引整条写链、孤儿文件盘点回收、知识来源投影表、任务台账 | `upload_service.py`、`ingestion.py` |
| `memory` | 跨会话记忆：条目表 `role_memory_item` + AI 可调用的写入工具 + 蒸馏 | `__init__.py`、`memory_distill.py` |
| `model_settings` | 模型配置的读/写/合成/迁移，`effective_settings` 是「这份配置是谁的」唯一咽喉 | `service.py`、`effective.py` |
| `models` | 服务端点目录、角色级模型解析、多模型共识比对 | `services.py`、`model_resolver.py`、`consensus.py` |
| `plugins` | MCP server 接入的存储与合并 | `mcp_store.py` |
| `proactive` | 主动开口的机制件：时间轴、确定性会话身份、per-role 状态、未收尾话题 | `timeline.py`、`open_threads.py` |
| `probes` | 真发最小请求的能力探测、就绪深探、模型页「测试连接」门禁 | `model_probe.py`、`readiness.py` |
| `sessions` | 会话线程 service 与 `(说话人, 原文)` → prompt 素材的纯函数 | `session_service.py`、`thread_transcript.py` |
| `storage` | **后端引擎**：schema 迁移编排、检查点修剪（业务表 SQL 在 `../storage`） | `migrations.py`、`checkpointer.py` |
| `telemetry` | 本机推理服务地址探测（要读供应商目录，所以留在 core） | `probes.py` |
| `tools` | 工具层：注册表与两段过滤、`run_command`、联网、工作区文件、MCP 通道、内核内置工具 | `registry.py`、`run.py`、`builtin.py` |
| `watch` | 父进程看门狗、任务目录变化侦测 | `parent_watch.py`、`file_watch.py` |

子包的 `__init__.py` 多是占位 docstring（`core.X 子包（P3-7 按主题收口，单向依赖，无内部环）`），
`core/tools/__init__.py` 没有 docstring——**子包各管什么以上表为准**。深入某个子包时读它的入口文件头
docstring，那里有完整设计说明。

## 接口

本包 `__init__.py` 为空，没有 `__all__`，以定义处签名为准：

- `bootstrap.build_runtime(...) -> Runtime`、`bootstrap.Runtime`
- `assembler.Assembly`、`assembler.build_knowledge(...)`、`assembler.assemble_registry(...)`、
  `assembler.RuntimeKernel`、`assembler.build_graph(...)`、`assembler.rebuild(rt) -> None`
- `retention.run_retention(conn, settings, *, backup_dir) -> dict[str, int]`、`retention.prune_retention_tables`
- `build_info.read_build_info() -> BuildInfo`、`update_check.check_update(...)`
- `artifacts.sidecar_bundle(...)`、`sidecar_exe(...)`、`installed_dir(...)`、`artifact_name(...)`、`parse_artifact_name(...)`

## 测试

归属 59 个 `tests/unit/test_*.py`。按子包反查（`rg -l "rolecard_agent\.core" tests/unit` 命中 84 个，多出的是顺带 import）：

- 全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
- 单子包：`pytest tests/unit -q -k "<子包名>"`（子包名见上面表格）
