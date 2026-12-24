# rolecard_agent 后端模块索引

十个模块，每个模块一份 `README.md`（入口 / 职责 / 依赖 / 接口 / 测试五节）。
**改哪个模块，先读哪个模块的 README**——它足够让一个新 agent 只加载这一份就开始干活。

分层（`pyproject.toml` 的 `[tool.importlinter]` 卡着方向，只能向下）：

```
api → domains → features → core → {roles | rag} → base → storage → config
contracts：只被 api 与 domains 引用，零仓内依赖
```

## 模块表

| 模块 | 一句话职责 | 入口文件 | 测试命令 |
|---|---|---|---|
| `api` | HTTP 绑定：路由、鉴权、限流、SSE、错误翻译 | `api/main.py` 的 `create_app` | `pytest tests/unit/test_route_access.py -q` |
| `domains` | 域的插件接缝：`SPEC` 自描述 + 装配，仓里零个具体域 | `domains/spec.py` 的 `DomainSpec` | `pytest tests/unit/test_domain_spec.py -q` |
| `features` | 内核之上的产品功能：主动开口、同步、桌宠、QQ 渠道、备份 | `features/proactive.py` 的 `build_gateway` | `pytest tests/unit/test_sync_service.py -q` |
| `core` | 装配好的运行时 + 对话图 + 全部通用机制（14 个子包） | `core/bootstrap.py` 的 `build_runtime` | `pytest tests/unit/test_bootstrap.py -q` |
| `roles` | 角色卡：内置播种、按主人隔离的读写、会话角色绑定 | `roles/service.py` 的 `RoleCardService` | `pytest tests/unit/test_roles_service.py -q` |
| `rag` | 知识库：解析/OCR、切块、嵌入、检索重排、`search_knowledge` | `rag/retriever.py` 的 `KnowledgeBase` | `pytest tests/unit/test_knowledge_lifecycle.py -q` |
| `base` | 零业务原语：路径、观测、文本、身份、审计、出站 | `base/paths.py`、`base/observability.py` | `pytest tests/unit/test_paths.py -q` |
| `storage` | 业务表 repository：一张张具体表的 SQL 只住这里 | `storage/db.py` 的 `connect` / `bootstrap` | `pytest tests/unit/test_thread_repository.py -q` |
| `contracts` | API 响应形状声明（生成物 + 13 个手写视图） | `contracts/response_models.py`（生成物） | `pytest tests/unit/test_response_models_fallbacks.py -q` |
| `config.py` | 单一 `Settings`（pydantic）+ 环境变量解析，零仓内依赖 | `config.py` 的 `Settings` | `pytest tests/unit/test_settings_runtime.py -q` |

各模块的完整测试文件清单在该模块 README 的「测试」节；全量是
`pytest tests/unit -q -n 4 -m "not duplicated"`。

## 新增模块的检查清单

1. 建目录，包内只放**同一层职责**的东西；跨层的东西不要塞进来。
2. 写这个目录的 `README.md`——五节齐全，入口/职责/依赖/接口/测试都要能从代码里对上。
3. 若模块有对外门面，在 `__init__.py` 加 `__all__`（没有门面就只写 docstring，别造假接口）。
4. 加测试，并在 `README.md` 的「测试」节写清文件路径与命令。
5. 在上面的「模块表」登记一行。
6. 在 `pyproject.toml` 的 `[tool.importlinter]` layers 里给它定位，跑一次分层检查。

**模块删除时，它的 `README.md` 同删**，并同步删掉本表的对应行。

## 与功能视角文档的分工

本文件只写**代码视角**（目录 ↔ 职责 ↔ 依赖）。模块 ↔ 用户能力、里程碑与数据流的对应关系在
`docs/架构总览.md`；改一个功能要知道它落在哪几个模块，去那里查。两者不互抄。