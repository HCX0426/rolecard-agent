# 贡献指南（适用于人，也适用于模型）

> **通用流程不在本文件重复**：原则、验证纪律（门禁分层）、提交记录、教训沉淀一律见
> `dev-skills/AGENTS.md`。本文件只写本仓专属的契约 —— 铁律、TODO 粒度、不可改清单、
> 接口契约、评测集格式、环境准备。

## 0. 这份文档为什么存在

本仓的**骨架由强模型一次性写好，细节由多个较弱或免费的模型分批补全**。弱模型在代码库里
最典型的失败方式不是"写不出来"，而是**局部正确、全局漂移**：签名被悄悄改了、约束被绕过了、
两个文件对同一个概念用了不同定义。下面这些规则的唯一目的就是让任何一次局部修改都无法
破坏全局。动手之前先读完第 1 节和第 4 节（通用原则见 `dev-skills/AGENTS.md` §1）。

---

## 1. 铁律（违反即拒绝合并）

只列**本仓特有**的六条；通用纪律（做减法、单处权威、提交纪律）见
`dev-skills/AGENTS.md` §1 与 §4。本仓另行加严的两条，落点在这里：
不新增第三方依赖（要加先在本 PR 说清为什么，锁面见 §8.5）；不提交密钥
（`scripts/tools/scan_secrets.py` 是 `--full` 门禁的「密钥扫描」步）。不删 TODO 却不实现
见 §7 DoD 第一条。

| # | 规则 | 为什么 |
| --- | --- | --- |
| 1 | **不改公共函数签名**（名字、参数、返回类型） | 签名是文件之间唯一的契约。改了它，别的文件就静默错位 |
| 2 | **不改 `src/rolecard_agent/core/agent/prompts.py` 的 `GLOBAL_SAFETY_PROMPT`，也不改它的拼接顺序** | 顺序反了 = 安全层静默失效，而且不会有任何报错 |
| 3 | **不改表结构与列名** | 改了要动 DDL、模型、服务三层，且已入库数据会失配 |
| 4 | **不在 `domains/` 下定义 user / tenant** | 它们是内核概念，只存在 `src/rolecard_agent/core/schema.sql` |
| 5 | **不让 LLM 调用 `switch_role` 或插件启停** | 自我授权：让被约束方改自己的权限边界 |
| 6 | **不把异常堆栈返回给调用方** | 堆栈只进日志；对外只给 error code + 可读消息 |

---

## 2. 工作流：测试先行

本仓**先写测试，再写实现**（方法论见 `dev-skills/skills/test-driven-development/SKILL.md`；
测试文件长什么样，照 `tests/unit/test_prompts.py` 开头那段范式抄）。编码内循环是本仓的顺序：

```
1. 读目标文件的 docstring —— 不变量与契约都写在那里
2. 写 / 补测试，把期望行为写成断言
3. 实现，直到测试变绿
4. 只跑受影响测试（≈2s）
5. 提交 —— 静态三连（ruff check / ruff format --check / mypy）与 dist 重建由 `.githooks/pre-commit`
   当场跑，不用手抄一遍
6. 阶段末：python scripts/check_consistency.py —— 它不挂 hook，输出单独落盘、单独读退出码
```

**两道闸各管一段，别互相替**：提交瞬间由 `.githooks/pre-commit` 拦（动了 .py 跑 ruff 三连 +
mypy，改了前端源码重建 `frontend/dist` 并同提交；机制与顺序的权威说明在它的头部注释）；
"文档与代码不同步 / 旧命名残留"这一族的**第一尺子**是 `python scripts/check_consistency.py`
（它不挂 hook —— 秒级以上的判据挂进去只会被绕过），阶段末由门禁快档（含一致性步）与
CI 承接。门禁怎么跑、四层怎么分工见 `docs/开发流程.md`「门禁」节。

**任何判据的输出都不许和 `| grep`、`&&` 串在同一条命令里再决定要不要提交**：判据单独落盘、单独读
退出码（`python scripts/check_consistency.py > build/cons.log 2>&1; echo exit=$?`）。通用口径
「判据的退出码必须单独读」见 `dev-skills/docs/code-standards.md`「宣称完成前的证据口径」。
本仓的证据是 09-30 两次把红的推上了 `main`，同一条形状：一次 `... | grep FAIL && git commit`
（`grep` **找到**失败行时返回 0，"检查没过"被翻译成"可以提交"），一次
`... | grep assertions: && git add && git commit && git push`（抓到计数行就返回 0，没看它是 38 还是 39）。

**风险改动走分支 PR 自审（2026-10-26 拍板）**：装配根 / 公开契约 / 进程生命周期 /
依赖面 / 门禁本体这五族的改动，先推分支开 PR（自己批自己合），CI 绿再进 main——
main 上的红是全员可见的坏状态，PR 是"让 CI 先看一眼"的最便宜形态。模板在
`.github/pull_request_template.md`（改了什么 / 怎么验的 / 风险族 / 回写清单）；
文案、读数、单个用例级的小改仍直推。

---

## 3. TODO 粒度规约

**一个 TODO = 一个可独立验证的行为。** 不要写"实现整个服务层"。

```python
# TODO(m1): 按角色白名单过滤工具列表
#   in : tools: list[BaseTool], role: RoleCard, enabled_domains: set[str]
#   out: list[BaseTool]  —— 只留下「已启用插件」∩「角色白名单」内的工具
#   done-when: tests/unit/test_registry.py::test_whitelist_filters_before_bind 通过
```

判断标准：**如果一条 TODO 需要读超过两个文件才能开始做，它就太粗了。**

---

## 4. 不可改清单

| 路径 | 为什么不能动 |
| --- | --- |
| `src/rolecard_agent/core/agent/prompts.py` | 安全规则的唯一来源与拼接顺序 |
| `src/rolecard_agent/core/schema.sql` | 内核数据契约（identity / session / plugin / audit） |
| `src/rolecard_agent/roles/schema.sql` | 角色卡数据契约 |
| `src/rolecard_agent/core/agent/guard.py` 的 `check()` 契约 | 硬拦截的接口；改语义会让 fail-closed 失效 |
| `pyproject.toml` 的 `[tool.*]` 段 | 工具链配置；改了全仓库行为都会变 |
| `scripts/check_consistency.py` 的断言集合 | 护栏本身；要放宽必须单独说明理由 |

**可以改**：任何文件的**函数体**、docstring 里的错别字、新增测试、新增 TODO。

---

## 5. 接口契约（HTTP，M4）

统一前缀 `/api`。**所有响应都是 JSON；错误一律走下面的统一结构。**

**端点面不在这里抄清单**（2026-10-26 收口）：事实源是 `app.openapi()` → 入库副本
`frontend/openapi.json`，门禁「openapi 契约同步」步每次对账（漂移 = 红），前端类型
`frontend/src/api/schema.gen.ts` 由它生成。本节那张老端点表里有三条（`/api/plugins*`、
`/api/upload`、`/api/session/role`）**已经退役**——正是"markdown 抄第二份端点清单"
的下场；要问现在有什么端点，问契约文件。

### 统一错误结构

```json
{ "detail": "这一轮还在跑 —— 先按「停止」或等它说完，再改这段历史。" }
```

- 唯一的正文组装点：`src/rolecard_agent/api/errors.py::error_response`（中间件四个返回点、
  `HTTPException` 与异常族 handler 全走它；换正文形状不换头语义——401 的
  `WWW-Authenticate`、429 的 `Retry-After` 原样带上）。
- `detail` 两种形状：字符串（业务错误，中文）或 FastAPI 422 的数组（校验错误）——
  前端 `readableDetail` 认这两种，形状判据钉在 `tests/test_error_contract.py`
  （TestClient 侧）与 `tests/integration/test_api_surface.py`（httpx ASGI 接缝侧）。
- 异常族 → 状态码注册表也在 `src/rolecard_agent/api/errors.py`（`_FAMILIES`），码是判据不是习惯：
  404/409/403/400/500 的每条理由跟着那行代码；存储层环境型故障（磁盘满/写锁）
  单独翻 503。判据用例随 `check_consistency` 的审计族检查一起跑。
- **堆栈只进日志不进返回值**（铁律）：响应里绝不出现堆栈、SQL、文件路径。

---

## 6. 评测集用例格式

用例存放在 `tests/eval/cases/*.json`（目录由 `scripts/tools/run_eval.py --cases` 指定，
一个文件一个领域）。**断言必须是确定性的，不允许引入 LLM 当裁判。**

> **当前状态（2026-11-07 起，`7a3a5f5d`）**：出厂的两个域包（health / finance）连同它们的
> 评测资产已物理删除，`tests/eval/cases/` 这个目录**此刻不存在**——域清单完全归用户，
> 用例由用户自建域时补。`run_eval.py` 找不到用例会打印「未找到评测用例」并非零退出，
> 这是当前预期，不是回归。下面是格式契约，域删了格式没变。

```json
{
  "id": "<域>-001",
  "path": "tool_selection",
  "role_id": "<用例自建的角色>",
  "enabled_domains": ["<域>"],
  "input": "<这一问必须能且只能由目标工具回答>",
  "expect_tools": ["<该调的域工具>"],
  "expect_absent_tools": ["<最容易被误调的近邻工具>"],
  "assertions": [
    {"kind": "answer_contains_value", "value": 0.0, "tolerance": 0.01},
    {"kind": "answer_contains_marker", "marker": "<该出现的口径标记>"}
  ],
  "notes": "<为什么这条值这个数 / 这个标记必须原样出现>"
}
```

`path` 取值（**每一类都要有用例**）：
`tool_selection` / `no_tool` / `multi_tool` / `authz_denied` / `guard_blocked` / `no_data` / `role_fidelity`

`role_fidelity` 用确定性断言描述"像不像那个角色"：回答**不该出现什么**（诊断口吻、省略未校验标记）
以及**该用什么口径**。主观描述没有通过率，"不该出现什么"有。

`assertions[].kind` 取值：
`tool_called` / `tool_not_called` / `answer_contains_value` / `answer_contains_marker` / `blocked`

**两条硬性纪律：**

1. **先冻结用例，再改 prompt。** 任何为了让某条用例变绿而改 prompt 的动作，都要单独记录 —— 否则就是把测试当成了实现的一部分。
2. **留一组 holdout（20~30%）**，调优期间不看，最后才跑。没有 holdout 的通过率没有意义。

---

## 7. 完成定义（DoD）

「跑通测试、读退出码」这一档通用口径不在这里写 —— 证据口径见
`dev-skills/docs/code-standards.md`「宣称完成前的证据口径」，本仓的门禁命令与分档节奏见
`docs/开发流程.md`「门禁」节。
本仓另有四条自己加的：

- [ ] 目标文件的 TODO 已实现，且 TODO 注释已删除（不是注释掉）
- [ ] 有对应的单元测试或评测用例，且**在改动之前就是红的**
- [ ] 没有改动第 4 节的任何文件
- [ ] 提交信息符合 Conventional Commits（`feat:` / `fix:` / `docs:` / `test:` / `refactor:` / `chore:`）
- [ ] 已启用本地 git 钩子（一次性：`git config core.hooksPath .githooks`）—— 两道即时拦截：
      A 组静态三连（动了 .py 时）+ B 组 `frontend/dist` 重建（改了前端源码时，dist 必须与源码
      同一次提交）。机制与顺序的权威说明在 `.githooks/pre-commit` 头部注释，这里不抄第二份。
      **没建 `.venv` 就提交会被拒**（2026-12-22，报告 P1-3）：静态检查这道闸跑不了的时候
      从前会静默跳过 —— 跳过等于这道闸不存在。先按 8.2 建好环境再提交，没有绕过的口子。

---

## 8. 环境准备

### 8.1 结论：三层环境，各管一段

| 环境 | 用途 | Python | 何时需要 |
| --- | --- | --- | --- |
| `.venv` | 主服务（M1~M4 全部） | 3.13 | **现在** |
| `.venv-ocr` | RapidOCR 独立环境 | 3.13 | v2.2 |
| 容器 | 部署 | — | v2.4 |

**为什么 OCR 必须单独一个环境**：OCR 引擎会拉入 `opencv`（本机实测 113 MB）、`onnxruntime` 与一批
二进制依赖，装进主环境会显著拖慢每次依赖解析，并让主服务的升级被它锁住。它本来就该是独立进程。
（2026-10-02 换后端时订正：从前这里写的是"`paddleocr` 会拉 `paddlex`…与主环境的 numpy 版本主张
冲突"——那条**被迫**的理由在 RapidOCR 上已不成立（它的 numpy 约束与主环境兼容，主环境本来就有
onnxruntime）。现在维持隔离的两条理由是选择：运行树不该带这一族；随包形态按设计不含 OCR。
现行完整口径以 `requirements/requirements-ocr.txt` 开头那一段为准，别在两处各写一套。）

### 8.2 主环境：`.venv` + pip + 锁安装（2026-10-07 拍板「上锁文件」）

> 历史：曾推荐 uv 并提交 `uv.lock`（2026-09-17 弃用——本机无 uv、锁死资产）；此后一段时间
> 版本不锁是刻意取舍，范围镜像 + `dependency parity` 保证包集合一致，版本漂移由 CI 每次
> 重装暴露。**那段取舍已废止**：无锁时代的真代价是「fresh install 不可重现」——CI 装到的
> 版本与本机、与上周各不相同，坏在传递依赖的升级上时无人能指认。现在的口径：**镜像管
> "要什么"，锁管"装什么"** —— `requirements*.txt` 仍是唯一事实来源 pyproject 的 pip 安装
> 镜像（dependency parity 看着），`pip-compile` 从它们产出两把锁：
> `requirements/requirements.lock`（运行时五族 + dev，README / CI 三臂用）、`requirements/requirements-runtime.lock`
> （纯运行时五族，install.bat / Dockerfile 用）。改了 requirements*.txt **必须重新 compile**
> 刷新锁，`lockfile parity` 尺子逐约束比对（镜像的每条约束 ∈ 锁的 pin）会当场红。
> ⚠️ 刷新后若头部被本机 pip 配置写进 `--index-url`/`--trusted-host`，删掉再提交——锁不钉镜像源。
>
> **安装器可以不同，锁必须同一把（2026-10-10）**：CI 四个 arm 改用
> `uv pip install --system -r <锁>` 提速 —— 本机对照实测冷装 pip 303.9s vs uv 27.8s（约
> 11×），包集逐条比对零缺包零版本差异，uv 装出的 venv 上 pytest / 一致性 70/70 /
> `create_app` 全部真跑通。**本地开发路径（README / install.bat / Dockerfile / 你自己的
> `.venv`）仍用 pip**：锁的契约本来就是"pip 装得上"，`lock-refresh` 那两条验证作业也照旧
> 用 pip（那是它的职责）。那条决议钉的是**锁这个产物与"按锁安装"**，安装器不是契约面 ——
> 那条决策的备注里原话就是「其定案理由『本机无 uv』已不成立」。`installer scope parity`
> 那条尺子认的是"被认识的安装器 verb"（`_INSTALL_VERBS`），换第三个安装器时它会红，
> 提醒你把 verb 登记进去 —— 不要让它靠子串侥幸通过。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip

.\.venv\Scripts\python.exe -m pip install -r requirements/requirements.lock
# （锁覆盖运行时五族 + dev，含 pyinstaller / pip-tools / packaging；缺族的的历史教训
#   记在 Dockerfile 注释与 installer scope parity 尺子里 —— 锁治版本漂，不治漏装一族）

.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts\check_consistency.py
```

### 8.3 OCR 独立环境：`.venv-ocr`（OCR 引擎必须隔离）

```powershell
python -m venv .venv-ocr
.\.venv-ocr\Scripts\python.exe -m pip install -U pip
.\.venv-ocr\Scripts\python.exe -m pip install -r requirements/requirements-ocr.txt
# 主服务通过 OCR_PYTHON=/path/to/.venv-ocr/Scripts/python.exe 调用（默认自动发现）
```

### 8.4 国内网络（很实际的一条）

OCR 那一份会拉 `onnxruntime` 与 `opencv` 两个大轮子（合计 150 MB 级），直连 PyPI 会慢到让人以为卡死：

```powershell
# pip 走清华镜像（onnxruntime / opencv 这类大轮子直连 PyPI 极慢）：
pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple
```

### 8.5 依赖的单一事实来源

- **`pyproject.toml` 是唯一事实来源**（`dependencies` + 四组 extras：`api` / `rag` / `cloud` / `dev`）。
- `requirements*.txt` 是 **pip 安装镜像**，按范围拆开：`requirements/requirements.txt` 只含 v1 内核，
  `-api` 接入层 / `-rag` 向量检索 / `-cloud` 云端 provider / `-dev` 开发工具 / `-ocr` RapidOCR（独立环境）。
  `scripts/check_consistency.py` 会断言每一组 extras 与对应镜像文件的**约束逐条一致**，改了一边不改另一边会被拦下。
- **锁文件（2026-10-07 起）**：`requirements/requirements.lock` 与 `requirements/requirements-runtime.lock` 由
  `pip-compile` 从镜像产出（刷新：`.venv\Scripts\python.exe -m piptools compile --output-file=requirements/requirements.lock requirements/requirements.txt requirements/requirements-api.txt requirements/requirements-rag.txt requirements/requirements-cloud.txt requirements/requirements-mcp.txt requirements/requirements-dev.txt`，runtime 锁去掉 dev 那份；生成后删掉本机 pip 配置写进来的 `--index-url`/`--trusted-host` 两行）。
  CI / 镜像 / 打包臂只从锁安装；镜像与锁的覆盖关系钉在 `check_consistency.py` 的
  `LOCK_SURFACES`，由 `lockfile parity` 尺子逐约束对账。
- **数据库有迁移，别再写"删库重建"**（本条 2026-09-25 订正"v1 不做迁移"；2026-10-02 再订正：
  下面三句教的是上一代机制——2026-10-02 订正）。现行机制分两层：
   ① **列级迁移全部声明驱动**：`src/rolecard_agent/storage/db.py::reconcile_columns` 按
  `src/rolecard_agent/core/schema.sql` 与 `src/rolecard_agent/domains/*/schema.sql` 的声明补列
  （**核心表与域表都覆盖**），bootstrap
  在跑 DDL 前后各调一次。加列通常**只改 schema 声明一处**，不用手写 ALTER。
  ② 补列器补不了的**形状迁移**住 `src/rolecard_agent/core/storage/migrations.py` 的步骤清单
  （`PRE_DDL_STEPS` / `SHAPE_STEPS`，`Step(id, check, run)` 自带幂等检查与顺序），经
  `MIGRATION_PLAN` → `bootstrap(plan=…)` 交进去；`storage/db.py` 不认识任何业务表名，
  也没有 `_migrate` 那一段了（2026-10-04 P1-6 split-brain 收口）。步数与 ALTER 条数以该文件为准，
  别在这里抄数字。
  **仍然要三处一起改的只剩一种**：`src/rolecard_agent/core/model_settings/migration.py::migrate_to_provider_layers`
  里那份 `model_backend__layers` 内联 DDL（它抄了 schema 的十列，漏改它会在老库搬层时炸
  `no such column`）——分叉已由一致性断言 `shape migration DDL` 看住，改列时两边
  一起改、改漏当场红。"从老形状库跑 bootstrap 再比列集合"的测试在
  `tests/integration/test_legacy_schema_upgrade.py`。

### 8.6 不要做的事

- ❌ 不要把 OCR 依赖装进 `.venv`
- ❌ 不要把 `.venv` 当部署产物（部署走容器）
- ❌ 不要在两处维护依赖清单（依赖只在 `pyproject.toml` + 镜像 `requirements*.txt` 里维护；
  两把锁 `requirements/requirements.lock` / `requirements/requirements-runtime.lock` 是 `pip-compile` 的**产物**，
  改了镜像必须重新 compile 刷新——手改锁文件等于伪造事实面，`lockfile parity` 尺子会红）
- ❌ 不要绕过锁安装（CI / 镜像 / 打包臂只从锁装；安装器用 pip 还是 uv 都行——见 §8.2
  「安装器可以不同，锁必须同一把」）
