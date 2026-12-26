# core/memory

跨会话记忆：条目表 `role_memory_item` + AI 可直接调用的写入工具 + 自动提取状态机。
一条事实是**一行**，不是一坨文本：带 `source`（manual/chat/proactive/extract/seed）、
`pinned`、`hit_count` / `last_hit_at`、`importance` 三档，于是"这条过期了 / 被取代了 /
别再用"才有意义，错事实不会永远粘滞。

## 入口

- `__init__.py`：`list_items`、`ranked_active`、`clamp_importance`、`memory_for_turn` 等
  （注入路径的唯一口径，对话页/主动开口/桌宠共用）。
- `memory_distill.py`：`DISTILL_POOL` 与 `after_turn`（提取状态机：取行 → 历史 → 游标 →
  在飞闸 → 提取 → 留痕 → 归还）。

## 职责

管：条目的读写与显著性排序、每轮注入哪些条目、提取节奏与后台池。

不管：
- 检索式注入 → 缓做（同一 SQLite 库上的视图、永不双模式、永不第二存储；解锁条件见
  `docs/开发流程.md`「缓做 / 不做」）。
- 记忆页 UI 与逐条操作路由 → `api/routers/settings_memory.py`。

## 依赖

- 依赖：`base`、`storage`、`roles`、`config`。
- 被依赖：`core/agent`（每轮注入）、`api/routers/settings_memory.py`、`api/routers/sessions.py`
  （提取钩子）。

## 接口

以 `__init__.py` 与 `memory_distill.py` 定义处为准：`list_items`、`ranked_active`、
`clamp_importance`、`memory_for_turn`、`after_turn`、`DISTILL_POOL`、`pending_humans`。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_memory_distill.py -q
```
