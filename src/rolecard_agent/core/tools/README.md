# core/tools（工具层）

模型能调用的全部工具在这里构造、注册与过滤：注册表 + 两段过滤、命令执行、联网、工作区文件、MCP 通道、内核内置工具。

## 入口

- 对外：`__init__.py` **为空、无 `__all__`**，一律按文件导入，例如 `from rolecard_agent.core.tools.registry import ToolRegistry`。
  唯一以包名导入的位置是 `api/routers/approvals.py:28` 的 `from rolecard_agent.core.tools import run as run_tools`。
- 装配（`domains/registry.py:191` 起）：`make_kernel_tools` / `make_file_tools` / `make_run_tool` / `make_web_tools`
  逐个建工具，再 `ToolRegistry.register` 登记；MCP 在 `domains/registry.py:271` 走 `load_mcp_tools`。
- 一轮对话里由 `core/agent/nodes.py` 的 `execute_tools(state, ctx)` 调用（注册表经 `core/agent/graph.py` 的 `build_kernel` 注入）。
- 审批执行：`api/routers/approvals.py` 调 `run.run_approval_execution`，进程退出路径调 `run.shutdown_approval_executor`。

## 职责

管：工具对象的构造与注册（`ToolRegistry` / `ToolSpec`）、绑定前的两段过滤、工作区路径边界与审计、
命令执行与超时杀进程树、SSRF 与正文截断、MCP server 适配与失败隔离、内核只读工具（`list_domains` / `list_roles`）。

不管：**模型侧如何调用工具、重试、复读拦截、结果回填 prompt —— 在 `core/agent/nodes.py`**；
审批状态机本体在 `core/common/approvals.py`；任务目录解析在 `core/common/workspace.py`；
知识库检索工具属 `rag/`（不在本子包）；具体域的业务工具由域自己 `register`，本子包只给壳。

## 依赖

实测 `rg -n "from \.\.|from rolecard_agent" src/rolecard_agent/core/tools`：

- 子包内：`errors.py` 被同包 3 处 import（`files.py:36` / `run.py:52` / `web.py:41`）；`registry` / `builtin` / `mcp` 互不 import。
- 依赖 `base`：`audit`（`tool_audit`、`AGENT_ACTOR`、`AuditTrail`）、`observability.logline`、
  `scopes`（`run.py:417` 延迟导入 `current_role_id`、`web.py:380` 延迟导入 `current_turn_image`）。
- 依赖 `core.common`：`workspace`（`make_dir_resolver` / `resolve_within` / `resolve_task_dir`）、`approvals`、`pools.make_pool`。
- 依赖 `config`：`Settings`、`McpServerConfig`；依赖 `storage.db.SqlConnection`。
- 外部：`langchain_core.tools`（`BaseTool` / `tool`）、`httpx`、`trafilatura`、`ddgs`、`tavily`、`pydantic.PrivateAttr`、
  `langchain_mcp_adapters`（未装则 warning 跳过，见 `mcp.py:41` 的 `_adapters_installed`）。
- 被依赖：`core.agent.graph`、`core.agent.nodes`、`core.assembler`、`core.bootstrap`、
  `api.deps`、`api.main`、`api.routers.approvals`、`api.routers.mcp`、`domains.registry`。

## 接口

以定义处签名为准：

- `registry.ToolSpec`（frozen dataclass）：字段 `name` / `tool` / `domain: str | None = None` / `idempotent: bool = False`
  （`idempotent` 是执行器的重试开关，默认 False = 不可重试）
- `registry.filter_specs(specs, *, enabled_domains, role_whitelist) -> list[ToolSpec]` —— 纯函数；阶段 1 按启用域、阶段 2 按角色白名单
- `registry.ToolRegistry`：`register(tool, *, domain=None, idempotent=False) -> ToolSpec`（重名抛 `ValueError`，不覆盖）、
  `register_many(...)`、`get(name) -> BaseTool | None`、`is_idempotent(name) -> bool`、`names() -> list[str]`、
  `specs() -> list[ToolSpec]`、`select(*, enabled_domains=(), role_whitelist=None) -> list[BaseTool]`（按名字排序，稳定）
- `errors.ToolExecutionError(Exception)` —— 预料内失败的可读错误基类，执行器透传原文
- `builtin.make_kernel_tools(*, roles: RoleReader, current_user: Callable[[], str], enabled_domains: DomainsLike = ()) -> list[BaseTool]`
  产出 `list_domains` / `list_roles` 两个只读工具（刻意不含 `switch_role`：防自授权；不含 `search_knowledge`：属 `rag/`）
- `files.make_file_tools(*, settings, conn=None, dir_resolver=None) -> list` —— 产出 `fs_read` / `fs_write` / `fs_list`；
  `__all__ = ["FsToolError", "make_file_tools"]`
- `run.execute_command(command: str, cwd: Path, *, timeout_seconds: float) -> RunResult`、
  `run.run_approval_execution(approval_id: int, *, settings, conn) -> None`、
  `run.make_run_tool(*, settings, conn=None, approvals=None, dir_resolver=None) -> BaseTool`、
  `run.shutdown_approval_executor() -> None`、`run.terminate_process_tree(proc) -> None`、`run.RunCommandError`
- `web.make_web_tools(*, settings) -> list` —— 产出 `web_search` / `web_fetch`；`__all__ = ["WebToolError", "make_web_tools"]`
- `mcp.load_mcp_tools(servers: list[McpServerConfig], *, conn=None) -> list[BaseTool]`、`mcp.AuditedMcpTool`、
  `mcp._fetch_one` / `mcp._run_async`（`api/routers/mcp.py:144` 用这两个下划线接口探活）

## 测试

实测归属 11 个测试文件（`rg -n '^\s*(from|import) rolecard_agent\.core\.tools' tests/` 命中 18 个文件：
其中 6 个只在夹具里借 `ToolRegistry` 归 agent 侧，1 个是 `tests/conftest.py`。
注意 `rg -l 'core\.tools'` 会把 `langchain_core.tools` 也算进来，别用它计数）：

`pytest tests/unit/test_registry.py tests/unit/test_builtin_tools.py tests/unit/test_run_command.py -q`
`pytest tests/unit/test_terminate_process_tree.py tests/unit/test_web_and_file_tools.py tests/unit/test_workspace.py -q`
`pytest tests/unit/test_mcp.py tests/unit/test_mcp_tool_layer.py tests/test_mcp_api.py -q`
`pytest tests/unit/test_approval_terminal.py tests/test_approvals_api.py -q`

断言要点：重名注册抛 `ValueError`；`filter_specs` 两段过滤各自生效、`domain=None` 的内核工具在阶段 1 幸存；
`is_idempotent` 对未注册名字返回 False；`fs_*` 越界路径被拒、超限写入整笔拒绝；`web_fetch` 拒回环与私网；
`execute_command` 超时后整棵进程树被杀；`load_mcp_tools` 单 server 失败不拖垮其余。

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`。
