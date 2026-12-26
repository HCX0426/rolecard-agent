# core/sessions

会话行的内核服务与对话素材纯函数：`session_service.py` 管一行会话的读写与模式解析，
`thread_transcript.py` 把 `(说话人, 原文)` 切成 prompt 素材（主动开口与桌宠都复用它）。

## 入口

- `session_service.py:44` 的 `resolve_agent_mode`，以及 `get_row` / `exists` /
  `display_row` / `list_rows`：会话行的内核读口。
- `thread_transcript.py`：`format_recent_window`、`format_thread_lines`、
  `unanswered_lines`、`unreplied_lines` 等纯函数。

## 职责

管：会话行的内核读写、agent 模式解析、把历史切成 prompt 素材。

不管：
- 会话的 HTTP 路由与 SSE → `api/routers/sessions.py`。
- 主动会话 id 的生成 → `core/proactive/proactive_thread.py`。

## 依赖

- 依赖：`base`、`storage`、`roles`、`config`。
- 被依赖：`features/reachout/`（re-export 了 transcript 的纯函数）、`api/routers/`、`core/agent/`。

## 接口

`resolve_agent_mode`、`get_row`、`exists`、`display_row`、`list_rows`、`role_name_of`
及 `thread_transcript.py` 内各纯函数（签名以定义处为准）。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_session_delete_backup.py -q
```
