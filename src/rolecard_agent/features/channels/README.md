# features/channels

外部聊天渠道（QQ 官方机器人等"消息进门"的那一族）。与 `features/reachout/` 互补：
那边是"她主动说"，这边是"别人从别的地方跟她说话"。共同纪律：表在内核 schema
（`core/schema.sql`），SQL 在功能自己手里，宿主经 `register_background` 接线，
内核不认识任何具体渠道。

## 入口

- `binding.py`：`bound_thread`、`ensure_channel_session`（外部身份 ↔ 会话的绑定）。
- `qq.py`：`QQInbound`、`parse_event`、`send_path`、`outbound_body` 与后台循环。

## 职责

管：外部事件的解析/鉴权、身份到会话的绑定、出站消息体的构造与投递。

不管：
- 对话流本身 → `core/agent/` 与 `api/routers/sessions.py`。
- 主动开口 → `features/reachout/`。

## 依赖

- 依赖：`base`、`storage`、`core`（宿主注入的调用口）、`config`。
- 被依赖：`api/main.py`（`register_background` 启停）。

## 接口

以 `binding.py`、`qq.py` 定义处为准：`bound_thread`、`ensure_channel_session`、
`QQInbound`、`parse_event`、`send_path`、`outbound_body`。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_channel_qq.py -q
```
