# storage 层

**业务表**的 repository：一张张具体表（会话线程、角色卡、记忆、同步行）的 SQL 只住这里。

## 入口

- `db.py:55` 的 `connect(path) -> sqlite3.Connection`：建连接、上 PRAGMA、把 `sqlite3.Row` 设成默认行工厂。
- `db.py:311` 的 `connect_threadlocal(path) -> ThreadLocalConnection`：每线程一条连接（`:169` 的类，支持上下文管理）。
- `db.py:559` 的 `bootstrap(conn, enabled_domains=(), *, plan=None) -> list[str]`：建表/补列的唯一入口，
  返回执行过的步骤名。**`plan=None` 只对新建空库合法**——已有库不带 plan 会被
  `_require_plan_for_existing_db`（`:532`）拦下，防止静默改线上结构。
- `threads.py:240` 的 `create_thread`、`:265` 的 `ensure_thread`、`:364` 的 `thread_row`、
  `:395` 的 `session_list_rows`、`:131` 的 `delete_thread_everywhere`、`:560` 的 `restore_thread_backup`。

## 职责

管：具体业务表的 DDL 定位、行级读写、列对齐（`reconcile_columns`，`:684`）、删除前的 JSONL 备份
（`dump_before_delete`，`:476`）、健康探针（`db_health`，`:735`）、故障注入（`inject_fault`，仅供测试）。

不管：
- **后端引擎**（连接池策略、schema 版本与迁移执行、检查点修剪）→ `../core/README.md` 的 `storage` 子包。
- **保留策略**（多少条、留几天）→ `../core/retention.py`。
- 任何业务判据（谁能看到谁的行）→ 由调用方把 `user_id` 传进来，本层不判身份。

判据：只认一张**具体业务表**的形状与写点 → 归这里；跨表的引擎机械 → 归 `core.storage`。
两个包在各自 `__init__.py` 里互相指路，避免打开一个时不知道另一个存在。

## 依赖

- 依赖：**零仓内依赖**（只用 stdlib `sqlite3`，包内三个文件只互引 `db.SqlConnection`）。
- 被依赖：`api`、`domains`、`features`、`core`、`roles`、`base`。
- 本层是**最底层**，改签名的影响面是全仓——改之前 `rg -n "storage\.db import|from \.\.storage" src/rolecard_agent` 找齐调用点。

## 接口

本包 `__init__.py` 只有 docstring，**没有 `__all__`**，按文件导入：

- `db`：`connect`、`connect_threadlocal`、`ThreadLocalConnection`、`bootstrap`、`reconcile_columns`、
  `db_health`、`table_columns`、`quote_ident`、`schema_files`、`core_schema_path`、`roles_schema_path`、
  `domain_schema_path`、`dump_rows_to_jsonl`、`dump_before_delete`、`trim_backups`、`repair_stranded_rebuild`、
  `inject_fault` / `clear_faults`（测试专用）、`StorageUnreadable`（库文件读不了时的专用异常）
- `threads`：`create_thread`、`ensure_thread`、`thread_row`、`thread_exists`、`thread_display_state`、
  `session_list_rows`、`delete_thread_everywhere`、`rename_thread_id`、`delete_threads_for_user`、
  `touch_thread`、`message_count`、`bump_message_count`、`set_model` / `set_mode` / `set_title` /
  `set_current_role`、`insert_imported_thread` / `update_imported_thread`、`restore_thread_backup`
- `sync_rows`：`rows_for_user`、`thread_ids_for_user`、`rows_for_threads`、`delete_rows_for_user`
- `sync_requests`：`saved_result`、`remember_result`

## 测试

归属（7 个文件）：

`pytest tests/unit/test_baseline_declared_shape.py tests/unit/test_db_epoch.py tests/unit/test_schema_generation.py -q`
`pytest tests/unit/test_session_delete_backup.py tests/unit/test_sync_plan.py tests/unit/test_thread_repository.py tests/unit/test_threadlocal_close.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
