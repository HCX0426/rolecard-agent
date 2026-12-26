# core/plugins

域清单与工具代数（`tool_epoch`）—— 域的运行时登记面。
2026-10-24 权限模型收口后**域常开**：`plugin` 表退化为"注册了哪些域"的清单
（`enabled` 列退役不再读写），角色卡的工具白名单是唯一边界（模型依旧不能改自己的白名单）。
`kernel_meta.tool_epoch` 保留且更重要：它是"工具集在会话存活期间变过没有"的唯一信号，
由 `assembler.rebuild` 在换装临界区 bump 一次，C14 漂移检测据此把历史 tool_calls 降级
为"未启用"而不是炸。

## 入口

- `__init__.py`：`PluginService`、`seed_plugin_rows`、`PluginError` / `UnknownPlugin`。
- `mcp_store.py`：`validate_server`、`create` 等 MCP server 的持久化读写。

## 职责

管：域注册清单、MCP server 台账、`tool_epoch` 的语义。

不管：
- 角色卡上勾选哪些工具 → `roles`（白名单即唯一边界）。
- 具体工具的装配与执行 → `core/tools`。

## 依赖

- 依赖：`base`、`storage`、`config`。
- 被依赖：`core/bootstrap.py`、`core/tools`、`api`（MCP 路由）。

## 接口

以 `__init__.py` 与 `mcp_store.py` 定义处为准：`PluginService`、`seed_plugin_rows`、
`validate_server`、`create`、`PluginError`、`UnknownPlugin`。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/test_mcp_api.py -q
```
