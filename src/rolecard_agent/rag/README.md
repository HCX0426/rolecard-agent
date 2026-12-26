# rag

知识库：文档解析与 OCR、切块、向量化、检索与重排、以及给内核用的 `search_knowledge` 工具。

> 最后更新：2026-12-27（本批：词法降级打分从 `retriever._search_lexical` 抽到
> `_lexical_scoring.py`，补单测 `tests/unit/test_lexical_scoring.py`）。

## 入口

- `retriever.py` 的 `KnowledgeBase`：知识库的唯一门面（建集合、入库、检索、删除、统计）。
- `retriever.py` 的 `make_search_tool(kb, *, tracer=None) -> BaseTool`：把 KB 包成内核工具
  `search_knowledge`。**检索是内核能力**——调用时按角色授权 scope，模型永远不能点名集合。
- `parser.py:55` 的 `parse_document(path, *, ocr_python=None, backend=None) -> str`：任意文档 → 纯文本。
- `ocr.py:309` 的 `select_ocr_backend(settings, *, order, endpoints, ...)`：按顺序挑 OCR 后端。
- `text_and_models.py`：切块与嵌入/重排模型实现（由 `retriever.py` 兼容重导出）。
- `_lexical_scoring.py` 的 `score_terms` / `normalize_distances`：词法降级路的打分与归一化
  （纯函数，`retriever._search_lexical` 调用）。

## 职责

管：解析（PDF/DOCX/图片等）、OCR 后端选择与降级、切块与嵌入/重排模型
（`text_and_models.py`）、Chroma 集合与检索编排、检索打分与相关性下限、`Hit` 结构、
维度不匹配的翻译（`KnowledgeDimensionMismatch`）。

不管：
- 打分公式的数学本身 → `_lexical_scoring.py` 只算 `text` / `df` / `N` 三元组的分数，
  **不管**取回、集合、`Hit` 组装与降级留痕（那些在 `retriever._search_lexical` 里）。
- 上传编排与入库事务 → `../core/README.md` 的 `ingest` 子包（`upload_service.py` 调本包）。
- 谁可以检索什么 → 由调用方按角色 scope 判，本包只认传进来的 scope。
- 知识的生命周期策略（清理、保留）→ 调用方；本包只提供删除接口。

**版本说明**：`rag/__init__.py` 里那句 `# v2 scope (v2.1) - NOT part of v1. See README version plan.`
指向的「README version plan」**在仓里不存在**（本文件是唯一 `rag/README.md`，没有 version plan 章节）。
这句话是历史遗留，读到时忽略即可——功能上 v2 知识库已经接进 `api/main.py` 与 `core/assembler.py`。

## 依赖

- 依赖：`base`（`observability`、`paths`、`probes`）、`config`。
- 被依赖：`api`（`deps.py`、`main.py`）、`core`（`assembler.py`、`bootstrap.py`、`ingest/upload_service.py`）、
  `domains`（`registry.py`、`spec.py`）。
- **本包不依赖 `core`**：`core` 反过来依赖本包，方向不能倒。要复用内核逻辑，把它下沉到 `base`。

## 接口

`rag/__init__.py` 只有一行注释，**没有 `__all__`**（`errors.py:24` 有：`["OcrUnavailable", "ParseError"]`），按文件导入：

- `retriever.KnowledgeBase`、`retriever.make_search_tool(kb, *, tracer=None) -> BaseTool`
- `retriever.chunk_text(text, *, size, overlap) -> list[str]`（兼容重导出，定义处 `text_and_models`）、
  `retriever.Hit`、`retriever.SourceProjection`（协议）
- `retriever.make_embedder(...)`、`retriever.make_reranker(...)`（兼容重导出）；实现类 `Embedder`（基类）、`HashEmbedder`、
  `ChromaDefaultEmbedder`、`SiliconFlowEmbedder`、`SiliconFlowReranker`
- `retriever.EmbedError`、`retriever.KnowledgeDimensionMismatch`
- `text_and_models.chunk_text`、`make_embedder`、`make_reranker`、`Embedder`、`EmbedError` 等定义处
- `_lexical_scoring.score_terms(text, df, n_total) -> float`（BM25 式 idf 变体）、
  `_lexical_scoring.normalize_distances(scores) -> list[float]`（`1 - score / best`，
  空输入与 `best <= 0` 都返回空列表）—— 内部件，仓外不引用
- `parser.parse_document(path, *, ocr_python=None, backend=None) -> str`
- `ocr.select_ocr_backend(...)`；`ocr.OcrBackend`（协议）、`LocalRapidOcrBackend`、`VisionModelBackend`、`CloudApiBackend`
- `errors.OcrUnavailable`（`ParseError` 的子类，调用方 catch `ParseError` 即可覆盖两种失败）

## 测试

归属（7 个文件）：

`pytest tests/unit/test_knowledge_lifecycle.py tests/unit/test_ocr_error_paths.py tests/unit/test_ocr_size_limit.py -q`
`pytest tests/unit/test_parser.py tests/unit/test_rag_size.py tests/unit/test_upload_service_failpaths.py -q`

词法打分的数学约定（idf 方向、tf 次线性、`best <= 0` 不产 nan）与 `_search_lexical` 的
`Hit` 形状回归：`pytest tests/unit/test_lexical_scoring.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
