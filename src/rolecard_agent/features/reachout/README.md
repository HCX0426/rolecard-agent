# features/reachout

角色主动开口（架构计划 B）：角色在**不由用户发消息**的时刻主动来找用户。
两级授权（AND，缺一不可）：全局总闸 `REACHOUT_ENABLED`（每 tick 热读）与角色卡
`reachout_enabled`（默认 False = 出厂静默）。

## 入口

- `__init__.py` 的 re-export 面（与拆分前逐字一致的公共 API）是绝大多数调用方的入口。
- `scheduler.py` 的 `ReachoutScheduler`、`TICK_SECONDS`：由 `api/main.py` 的 lifespan 建好并
  `register_background("reachout", …)` 启停。
- `quiet.py` 的 `quiet_gate` / `quiet_status`：静默判据与界面读数（`S-8`）。
- `inbox.py` 的 `list_reachouts` / `mark_all_read` / `record_reachout` 等：收件箱读写。
- `triggers.py` 的 `trigger_affection` / `trigger_recall` / `trigger_time_pattern` /
  `generate_reachout_text`：触发评估与单轮生成。

## 职责

管：什么时候开口（间隔 / 静默时段 / 堆积上限三道闸）、开口内容（安全 guard fail-closed）、
收件箱投递与已读、欠投补投。

不管：
- 主动会话的 id / 标题 / 建行 → `core/proactive/proactive_thread.py`（内核与接入层都要用，
  留在功能包里就得让 core 反向 import 功能）；本包仍从那里 re-export，旧命名空间逐字可用。
- 把 `(说话人, 原文)` 切成 prompt 素材的纯函数 → `core/sessions/thread_transcript.py`。
- 对话流的检查点与 SSE → `core/agent/` 与 `api/routers/sessions.py`。

## 依赖

- 依赖：`base`（`identity` / `observability`）、`core`（`proactive` / `sessions` 的共用件）、
  `storage`（`agent_reachout` 等表）、`roles`、`config`。
- 被依赖：`api`（收件箱与静默状态路由）、`features`（CLI/桌宠桥）。
- 分层：`features` 在 `core` 之上；本包不反向被 `core` import（那两件共用件已迁去 core）。

## 接口

公共 API 见 `__init__.py` 的 `__all__`，按族分：

- 调度：`ReachoutScheduler`、`TICK_SECONDS`
- 静默：`Gate`、`quiet_gate`、`quiet_status`、`MAX_UNREAD_PER_ROLE`、`QUIET_HOURS_START/END`
- 收件箱：`list_reachouts`、`mark_read`、`mark_role_read`、`mark_all_read`、`record_reachout`、
  `mark_delivered`、`undelivered_reachouts`、`prune_inbox`、`delete_reachout`、`clear_inbox`、
  `clear_all_inboxes`
- 触发与生成：`trigger_affection`、`trigger_recall`、`trigger_time_pattern`、`ReachoutDraft`、
  `generate_reachout_text`、`recent_own_texts`、`recent_reachout_lines`、`open_threads_stale`

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_reachout.py -q
```

旁证：`tests/unit/test_reachout_outcomes.py`、`tests/unit/test_reachout_ownership.py`、
`tests/unit/test_reachout_scheduled.py`。全量：`pytest tests/unit -q -n 4 -m "not duplicated"`。
