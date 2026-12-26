# core/storage

**后端引擎层**：连接建立、schema 迁移、检查点修剪。具体一张张**业务表**的 SQL 在
`rolecard_agent/storage`（`storage/db.py`、`storage/threads.py` 等）。

两个包名字接近、职责不同（2026-12-22 定的）：**打开这一包时顺手看一眼那边**，别把业务 SQL
写进来。名字撞车这件事本身就是个坑，写在这里比让人自己踩一次强。

## 入口

- `checkpointer.py` 的 `ensure_checkpoint_clock(conn)`：检查点时间列与索引就位（老库补列）。
- `checkpointer.py` 的 `make_checkpointer(...)`：装配 LangGraph 检查点器并挂 `ObservedLock`
  （写锁等待可观测 —— `ObservedLock` 记的是"等锁等了多久"，超时前能看见）。
- `checkpointer.py` 的 `compact_backlog_once(conn)` / `reclaim_if_fragmented(...)` /
  `truncate_wal_at_boot(conn)`：积压压缩、碎片回收、启动时截 WAL。
- `migrations.py` 的 `Step` 与各 `_run_*` 步骤：按 `applies(conn)` 幂等地补列、去重、回填。

## 职责

管：连接怎么建、schema 怎么往前挪、检查点怎么修剪、空间怎么回收。

不管：
- **具体业务表的 SQL** → `rolecard_agent/storage/`（本包只碰 schema 与检查点自己的表）。
- 领域数据的读写语义（谁有权读哪个角色） → 各模块自己的 service。
- 请求期的事务收口 → `api/` 的调用方（本包只保证自己那几步幂等）。

## 依赖

- 依赖：`storage`（连接与业务表就位之后本包才动 schema）、`base`（观测与审计）。
- 被依赖：`core/bootstrap.py`（启动序列：建库 → 迁移 → 检查点 → 回收）。
- 与 `storage` 的分层：`storage` 在下（提供连接与表），本包在其上（用连接改 schema）。

## 接口

- `ensure_checkpoint_clock(conn: SqlConnection) -> None`
- `make_checkpointer(conn: SqlConnection) -> SqliteSaver`（**收连接不收路径**：调用方决定何时开关，
  同一连接还撑着内核的表 —— SQLite 不能让两个写者抢一个文件）
- `compact_backlog_once(conn: SqlConnection) -> int`（返回压缩条数）
- `reclaim_if_fragmented(conn, *, min_free_pages=...)` / `truncate_wal_at_boot(conn: SqlConnection) -> int`
- `migrations.Step`（`name` + `applies` + 执行体）与 `dedupe_pending_approvals(conn)`、
  `dedupe_ingestion_tasks(conn)`

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_checkpoint_lock_wait.py -q
.venv\Scripts\python.exe -m pytest tests/unit/test_schema_generation.py -q
```

旁证（归 `rag` / `memory`，但覆盖本包的回收与游标迁移）：
`tests/unit/test_rag_size.py`、`tests/unit/test_memory_distill.py::test_cursor_migration_adds_the_column`
