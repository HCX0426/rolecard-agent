# contracts 层

API 响应的**形状声明**：纯 pydantic 模型，零仓内依赖。生成物 + 少量手写视图。

## 入口

- `response_models.py`（2291 行，**生成物，不要手改**）：从 OpenAPI 契约自动生成，生成器是
  `scripts/tools/gen_response_models.py`（`--check` 防漂移），接线是 `scripts/tools/wire_response_models.py`。
  改形状的流程是「改路由的 `response_model` → 重跑生成器」，不是改这个文件。
- `handwritten_models.py`（258 行，**手写**）：生成器覆盖不到的诊断/运维类视图，15 个类
  `MemoryRowView` `MemoryReportView` `MemoryConsolidatedView` `DistillOutcomeView` `ProbeOutcomeView`
  `MagpieModelInfoView` `ModelCatalogView` `ConnectivityProbeView` `ServiceCheckView`
  `ServiceProbeItemView` `ServiceProbeView` `McpTestResultView` `CleanupResultView`
  `DomainRecordView` `SettingsMemoryView`。

## 职责

管：HTTP 响应的字段、类型、默认值、校验规则。判据只有一条：**这个形状会出现在响应体里吗**。

不管：路由、依赖注入、业务判据（见 `../api/README.md`）、域语义（见 `../domains/README.md`）。

**为什么单独一层**：`domains` 内的路由也要引用这些模型，而分层契约禁止 `domains → api`。
放 `api` 里域够不着；放 `base` 里违反「零业务知识」准入判据。所以夹在 `api` 与 `domains` 之间，
只做形状、不做逻辑。

## 依赖

- 依赖：仅第三方 `pydantic`。**零仓内依赖**（`pyproject.toml` 的 `[tool.importlinter]` 卡着）。
- 被依赖：`api`（`routers/` 下 16 个 router 模块里 15 个引用，只有 `appearance.py` 不引用）。目前仓里
  **没有**具体域目录，将来域内路由会引用它——这正是本层存在的理由。
- 本层是全仓唯一允许「无业务知识但被业务层引用」的层，所以改动的影响面最大——
  删或改一个模型的字段，先 `rg -n "ModelName" src/rolecard_agent` 找齐引用点。

## 接口

本包 `__init__.py` 只有 docstring，**没有 `__all__`**，以文件内定义为准：

- `handwritten_models.<Name>`（上列 15 个，均为 `pydantic.BaseModel` 子类）
- `response_models.<Name>`（生成物，名字由 OpenAPI 的 schema 名决定；用之前先 `rg` 确认存在）

新增手写视图的判据：生成器读不到（不是从路由的 `response_model` 推出来的）、且只被一处用。

## 测试

`pytest tests/unit/test_response_models_fallbacks.py -q`（生成物缺字段时的兜底行为）

漂移自检：`python scripts/tools/gen_response_models.py --check`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
