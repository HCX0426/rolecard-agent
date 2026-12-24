# core.ingest（上传与入库）

一条写链：用户传进来的文件 → 落盘 → 解析成文本 → 建检索索引 → 留一条台账。

## 入口

- 上传主路径：`upload_service.persist_upload(...)` 落盘，`submit_processing(...)` 交给线程池，
  `process_upload(...)` 在池里跑完整条链；`api/routers/console.py` 与 `api/routers/sessions.py`
  调的是这一组。
- 台账状态机：`ingestion.IngestionService`（`create` / `advance` / `record_failure` / `get` /
  `find_by_hash`）。它**不解析、不建索引**，只推状态；`core/bootstrap.py` 与
  `core/assembler.py` 各持一份实例。
- 知识来源投影：`knowledge_sources.KnowledgeSourceStore`，由 `bootstrap` / `assembler` 建，
  `api` 侧读它算「这份资料现在在不在库里」。
- 孤儿盘点：`uploads.scan_orphans` / `remove_orphans` / `referenced_paths`，由
  `api/routers/console.py` 在维护接口里调。
- 作用域导入：`upload_service.process_scope_import` / `submit_scope_import`，整包导入走这条。

## 职责

管：上传文件的落盘命名与去重（`persist_upload` 的哈希短路）、解析结果缓存
（`uploads.parsed_text_path`）、台账的合法状态迁移与重试语义、孤儿文件盘点回收、
知识来源投影表、以及「同一文件重复上传」的幂等。

不管：**OCR 与结构化解析**（那是域的工作，跑完回调 `advance` / `record_failure`）；
**检索索引本体**（`../rag` 的 `KnowledgeBase`）；**业务表的 SQL**（`../../storage`）；
**域报告行**（域引用本表 `ingestion_task_id`，方向是域指向这里，不是这里指向域）。

## 依赖

- 依赖：`storage.db.SqlConnection`（唯一外部依赖，全部 SQL 走它）、标准库 `sqlite3` / `uuid`。
- 被依赖：`core.bootstrap`、`core.assembler`、`api.deps`、`api.errors`、`api.routers.console`、
  `api.routers.sessions`、`domains.spec`、`domains.registry`。层序在 `pyproject.toml` 的
  `[tool.importlinter]`。

## 接口

从定义处抄：

- `ingestion.IngestionService`、`ingestion.IngestionError`、`ingestion.IngestionNotFound`、
  `ingestion.IngestionBadStatus`
- `ingestion` 常量：`INGESTION_PENDING` / `PARSED` / `EXTRACTED` / `INDEXED` / `FAILED`、
  `INGESTION_STATUSES`
- `upload_service.persist_upload(...)`、`process_upload(...)`、`ingest_upload(...)`、
  `submit_processing(...)`、`process_scope_import(...)`、`submit_scope_import(...)`、
  `terminal_outcome(p) -> UploadOutcome | None`、`processing_outcome(p) -> UploadOutcome`、
  `is_running(task_id) -> bool`
- `upload_service` 异常与值对象：`UploadRejected`、`UploadUnreadable`、`UploadOutcome`、`PersistedUpload`
- `uploads.parsed_text_path(target) -> Path`、`normalize(path) -> str`、
  `referenced_paths(source_files) -> set[str]`、`scan_orphans(upload_dir, referenced) -> OrphanReport`、
  `remove_orphans(upload_dir, report) -> tuple[int, int]`、`OrphanFile`、`OrphanReport`
- `knowledge_sources.KnowledgeSourceStore`

**`extracted` 是瞬态**：上传端点按 parsed → extracted → indexed 连续推进，不要写
`WHERE status = 'extracted'` 这类查询，它查不到任何持久化的行（原因见 `ingestion.py` 里
`_INGESTION_TRANSITIONS` 上方的注释）。

## 测试

- 单子包：`pytest tests/unit -q -k "ingestion or upload or knowledge_sources or scope_import"`
- 具体文件：`tests/unit/test_ingestion.py`、`test_upload_service_split.py`、
  `test_upload_service_failpaths.py`、`test_upload_pool_epoch.py`、`test_knowledge_sources.py`、
  `test_scope_import.py`、`test_domain_spec.py`
- 接口层：`tests/test_uploads_api.py`、`tests/test_sessions_api.py`
- 断言口径：状态迁移只走合法边、失败留 `last_error` 不留半成品报告行、同哈希不重复落盘。
