# api/routers（HTTP 路由分包）

`main.py` 曾经内联的端点按**"谁会一起改"**拆成 router 模块，每组导出一个 `router`
（或如 settings 组那样一个聚合壳 + 若干子模块）。本文件是这层的薄索引：只回答"改哪个
端点去哪个文件、靠什么测"，不复述各端点的语义（那些住模块 docstring 与端点自己的
docstring）。

## 入口

- 装配：`api/main.py` 的 `create_app()` 按固定顺序 `app.include_router(...)`；settings 组
  只在那里出现一次（`app.include_router(settings_router.router)`），组内的顺序由
  `settings.py` 决定。
- 访问分级：`api/access.py` 的清单按 `(method, path)` 分类；新端点没进清单就落 `OPERATOR`
  （最严档），`tests/unit/test_route_access.py` 会枚举全部实时路由核对。
- 共享状态：一律走 `api.deps.get_context` / `get_actor` 依赖注入，不靠闭包、不 import 宿主。

## 设置组（2026-12-25 拆自 1159 行的 `settings.py`）

| 模块 | 一句话职责 | 端点入口 | 测试 |
|---|---|---|---|
| `settings.py` | **聚合壳**：按原顺序 `include_router` 四个子路由 + 再导出全部名字 | `settings.router` | `tests/unit/test_single_sources.py`、`tests/unit/test_settings_runtime.py`、`tests/unit/test_route_access.py` |
| `settings_models.py` | 模型页：读 / 整表保存 / 逐行改（上下文、采样、能力位）/ 增删、供应商目录。**`api_key` 只写不回读** | `/api/settings/models*`、`/api/settings/model-providers` | `tests/test_model_settings_api.py`、`tests/test_model_layers_api.py`、`tests/test_model_ownership_api.py`、`tests/unit/test_model_settings.py` |
| `settings_probes.py` | 问一次端点：拉模型目录、测连与能力探测、提示词改写。**都不落配置** | `/api/settings/models/catalog`、`/api/settings/models/probe`、`/api/prompt/enhance` | `tests/unit/test_model_probe.py`、`tests/test_api.py` |
| `settings_runtime.py` | 运行环境页签：env 只读分组视图 + 可编辑子集的在线覆盖；**密钥只回掩码** | `/api/settings/runtime` | `tests/unit/test_settings_runtime.py`、`tests/unit/test_runtime_settings.py`、`tests/test_settings_hygiene.py`、`tests/unit/test_config_env_contract.py` |
| `settings_memory.py` | 跨会话记忆：开关与节奏、整桶文本、逐条增删改、合并与模型整理 | `/api/settings/memory*` | `tests/test_api.py`、`tests/test_distill_api.py`、`tests/integration/test_two_identities.py` |

契约面（两个文件都不许手改，改端点后跑生成器）：`frontend/openapi.json` 由
`scripts/tools/export_openapi.py` 导出，`frontend/src/api/schema.gen.ts` 由它生成；
响应模型的接线表在 `scripts/tools/wire_response_models.py` 的 `WIRING`（改端点所在文件
要同步那一行，`tests/unit/test_response_models_seed_surface.py` 会核对文件存在）。

## 职责边界（settings 组各模块"不管什么"）

- `settings_models.py` **不管**探活与目录拉取（`settings_probes.py`）、env 只读视图
  （`settings_runtime.py`）、记忆（`settings_memory.py`）；也**不管**真的去发请求
  （`core/probes`）和热重建怎么实现（`ctx.rebuild_runtime` 属于宿主 `create_app`）。
- `settings_probes.py` **不管**模型行的增删改 —— 探测结论由界面确认后另走 capabilities
  写回；它也**不写审计以外的任何状态**（`/api/prompt/enhance` 连审计都不写）。
- `settings_runtime.py` **不管**模型后端与服务引用（`settings_models.py` / `services.py`）、
  记忆与提示词；密钥名单不在这里列第二遍，只引用 `config.SECRET_FIELD_NAMES`。
- `settings_memory.py` **不管**记忆的存储与渲染（`core/memory/`）、提取与整理算法
  （`core/memory/memory_distill.py`）、运行环境页签。

## 依赖

- 各模块只依赖：`fastapi` / `pydantic`（路由与 body）、`api.auth`、`api.deps`（注入的
  `AppContext`）、`contracts/`（响应模型）、以及自己那块 `core/` 服务
  （`core/model_settings`、`core/runtime_settings`、`core/probes`、`core/memory`）。
- 反向依赖只有一处：`settings.py` 依赖四个子模块；子模块**不** import 聚合壳（无环）。
- 除 `settings.py` 外，本目录任何模块都不 import `api/main.py`（宿主依赖方向单向）。

## 接口

- 每个模块导出 `router: APIRouter`；`settings_probes.py` 另导出 `enhance_router` ——
  `/api/prompt/enhance` 在原文件里排在**所有** settings 端点之后，注册顺序影响
  `app.routes` 的次序，所以它单独成 router，由聚合壳最后挂载。
- `settings.py` 的 `__all__` 再导出全部 body 类、端点函数与 `runtime_payload` /
  `_SECRET_FIELDS` / `_display`：历史消费者与测试按包名点它们（`test_single_sources`
  钉 `_SECRET_FIELDS is config.SECRET_FIELD_NAMES`）。

## 加端点 / 改端点的规矩

1. **新建或扩充对应模块，不要写回 `settings.py`**（它只该有 `include_router` 与再导出）。
2. 新端点要进 `api/access.py` 的清单（否则落最严档，且 `test_route_access` 的
   "清单里每条都得匹配到路由"那半边会红）。
3. 有 `response_model` 的端点要同步 `wire_response_models.py` 的 `WIRING`，再跑
   `export_openapi.py` + 前端 `npm run api:types`，三处同一次提交。
4. 跑 `tests/unit/test_route_access.py`、`tests/unit/test_frontend_contract.py`、
   `tests/unit/test_response_models_seed_surface.py` 三条契约用例。

## 验证

```powershell
.venv\Scripts\python.exe -m pytest tests/unit -q -o addopts="" -n 4 -m "not duplicated"
.venv\Scripts\python.exe scripts\tools\export_openapi.py --check
.venv\Scripts\python.exe scripts\check_consistency.py
.venv\Scripts\ruff.exe check src\rolecard_agent\api\routers
```
