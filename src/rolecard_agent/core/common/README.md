# common（跨机制公用骨架）

不属于任何单一机制、但被多个机制共用的底层原语：工作区边界、token 账、线程锁、线程池、
周期任务、消息时钟、审批状态机、复读度量。**按主题收口（P3-7），单向依赖，包内无环。**

## 入口

本包 `__init__.py` 只有一句 docstring，**没有 `__all__`**，以文件为入口：

- 目录边界：`core/tools/files.py:35`、`core/tools/run.py:51` 取 `workspace.make_dir_resolver` /
  `resolve_task_dir` / `resolve_within`；`api/routers/workspace.py:25` 用 `from ... import workspace` 直接调 `browse_tree`。
- 审批：`core/bootstrap.py:48` 建 `ApprovalService` 并 `sweep_interrupted`；`api/deps.py:25` 暴露成
  `AppContext.approvals`；`core/tools/run.py:49` 在执行前查审批。
- 线程锁：`core/agent/turn.py:41`（一轮对话持有）、`features/proactive.py:38`（主动开口抢写）、
  `features/sync.py:37` 与 `features/sync_service.py:31`（同步写）、`core/sessions/session_service.py:30`。
- 线程池：`api/chat.py:33`、`core/agent/nodes.py:43`、`core/ingest/upload_service.py:37`、
  `core/memory/memory_distill.py:30`、`features/channels/qq.py:53`、`features/reachout/scheduler.py:28`。
- token 账：`core/agent/turn.py:53`、`api/chat.py:34`、`api/routers/sessions.py:48`、`features/reachout/triggers.py:31`。
- 复读：`core/agent/nodes.py:42`（出口抹除）、`features/reachout/triggers.py:25`（记分）、
  `core/memory/memory_distill.py:29`（相似度）。
- 周期任务：`features/reachout/scheduler.py:27` 继承 `PeriodicTask`。

## 职责

管：跨机制共用、且**换一个机制语义也不变**的八件原语 ——
`workspace`（任务目录授权边界 + 单层目录浏览）、`usage`（token 账）、`thread_locks`（进程内线程写锁与停表）、
`pools`（命名线程池 + contextvar 跨线程传播）、`periodic`（固定间隔 daemon 骨架）、
`clock`（消息时间戳唯一出口）、`approvals`（`command_approval` 状态机）、
`anti_repeat`（复读度量与拦截同一把尺子）。

不管：**任何机制的策略与执行本体**。审批只记状态不跑命令（执行在 `core/tools/run.py`）；
锁只保证互斥、不决定"什么算一轮"（在 `core/agent/turn.py`）；线程池只管怎么提交、不管
worker 数与关闭时机（各站点本地决定）；时钟只管消息这一族时间戳，库表列不走这里
（出口在前端 `lib/quiet.ts::formatUtcNaive`）；复读只给度量与文本变换，不决定何时重生成。
本包也不认识任何具体域、不写业务表 SQL。

## 依赖

- 依赖（实测 `rg -n '^from rolecard_agent' src/rolecard_agent/core/common`）：`config.Settings`（`workspace`）、
  `storage.db.SqlConnection`（`workspace`/`usage`/`approvals`）、`base.identity.DEFAULT_USER_ID`（`usage`）、
  `base.observability`（`usage` 的 `TraceEvent`；`thread_locks` 的 `logline`；`periodic` 的 `Tracer`）、
  `base.scopes.current_role_id`（`workspace.make_dir_resolver` 内的延迟导入，避环）。
- 被依赖（实测 `rg -n 'core\.common' src/rolecard_agent --glob '*.py'`）：`core.bootstrap`、`core.agent.{turn,state,nodes}`、
  `core.tools.{files,run}`、`core.sessions.session_service`、`core.ingest.upload_service`、`core.memory.memory_distill`、
  `api.{chat,deps,errors}`、`api.routers.{sessions,workspace}`、`features.sync`、`features.sync_service`、
  `features.proactive`、`features.channels.qq`、`features.reachout.{triggers,quiet,scheduler}`。
- 包内无环：各文件之间**互不 import**，只共享标准库与上面那五个模块。

## 接口

- `workspace`：`resolve_task_dir(settings, conn, role_id=None) -> Path`、`resolve_within(root, rel_path, *, error_cls, what) -> Path`、
  `make_dir_resolver(settings, conn) -> Callable[[], Path]`、`browse_tree(raw) -> dict[str, object]`、
  `load_task_dir` / `save_task_dir` / `clear_task_dir`、`load_role_dir` / `save_role_dir` / `clear_role_dir`。
- `usage`：`TokenUsage(prompt, completion, reasoning)`、`parse_usage(reply) -> TokenUsage | None`、
  `usage_from_metadata(meta) -> TokenUsage | None`、`record_usage(conn, *, backend, usage=None, calls=1, day=None, user_id=None, tracer=None) -> bool`、
  `daily_usage(conn, *, day=None, user_id=None) -> list[dict]`、`usage_days(conn, *, limit=14, user_id=None) -> list[dict]`、`local_day(now=None) -> str`。
- `thread_locks`：`ThreadBusy(RuntimeError)`、`thread_write(thread_id, *, timeout=None)`（上下文管理器）、
  `try_thread_write(thread_id, *, timeout=0.0) -> bool`、`release_thread`、`thread_is_busy`、`any_turn_busy`、
  `try_extraction` / `end_extraction`、`request_stop` / `stop_requested` / `clear_stop`、
  `inflight_begin` / `inflight_append` / `inflight_replace` / `inflight_end` / `inflight_text`。
- `pools`：`make_pool(name, max_workers) -> ThreadPoolExecutor`、`submit_with_context[T](pool, fn, /, *args, **kwargs) -> Future[T]`（`__all__` 就这两个）。
- `periodic`：`PeriodicTask(*, name, tick_interval, tracer, error_event, node, join_timeout=35.0)`；方法 `start()` / `stop(*, join_timeout=None)`；
  子类实现 `tick_once()`。
- `clock`：`TS_FORMAT`、`utc_now() -> str`、`parse_message_ts(ts) -> datetime`。
- `approvals`：`ApprovalService(conn)`，方法 `submit(command, *, cwd=None, role_id=None, role_name=None, thread_id=None)`、
  `decide(approval_id, decision, *, token=None)`、`finish(approval_id, result)`、`status_of`、`latest`、`get`、`list_rows(status=None, limit=200, *, include_token=True)`；
  模块级 `sweep_interrupted(conn) -> int`；异常 `ApprovalNotFound` / `ApprovalAlreadyDecided` / `ApprovalUnauthorised`。
- `anti_repeat`：`NGRAM = 4`、`normalize(text)`、`grams(text, *, n=NGRAM)`、`dice(a, b)`、`jaccard(a, b)`、
  `repeat_score(draft, priors)`、`clean_repeated_spans(texts) -> list[str]`。

## 测试

按文件反查（`rg -l 'core\.common' tests`），本包自己判据的文件：

`pytest tests/unit/test_workspace.py tests/unit/test_usage.py tests/unit/test_clock.py tests/unit/test_thread_locks.py -q`
`pytest tests/unit/test_thread_locks_table.py tests/unit/test_inflight_turn.py tests/unit/test_turn_stop.py tests/unit/test_anti_repeat.py -q`
`pytest tests/unit/test_approvals.py tests/unit/test_approval_terminal.py tests/unit/test_approval_race.py tests/unit/test_run_command.py -q`
`pytest tests/integration/test_write_lock_contention.py -q`

`pools` 与 `periodic` 没有同名测试文件，覆盖散在 `test_reachout_scheduled.py` 与各调用方的用例里。
全量：`pytest tests/unit -q -n 4 -m "not duplicated"`。
