# rolecard-agent

[![coverage](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/HCX0426/rolecard-agent/main/docs/coverage-badge.json)](docs/gate-readings.json)

**角色卡即配置的 Agent 运行时**：人设、示例对话、可用工具白名单与知识范围都写在一张卡里，
运行时热切换且历史不丢；领域能力由使用者自建并显式注册。
本地 Ollama 或任意 OpenAI 兼容云端皆可驱动，带 Web 控制台与 Electron 桌面壳，
**单机自用**：装在自己机器上，只绑 `127.0.0.1`，不上公网。
门禁现值见 [docs/gate-readings.json](docs/gate-readings.json)（自动写入，本页不抄数字）。

- **换角色不换历史**：每个角色有自己那条对话线，切过去是接着聊，不是重开；历史落在 SQLite 检查点里，刷新页面也还在。
- **工具与知识可插拔**：领域插件显式注册，**域常开、角色卡的工具白名单即唯一边界**（2026-10-24 权限模型收口后的口径）；RAG 检索作为内核工具挂载。
- **数据不出机器**：对话、记忆、知识库与审计全部落在本地 SQLite + Chroma，没有任何遥测外发。
- **模型随便换**：默认对接本机 Ollama（`qwen3-vl:8b`，8GB 显存可跑），也可以接任意 OpenAI 兼容云端 —— 不装 Ollama 是完整可用的一等形态。
- **可靠抽取**：上传报告自动走 schema 约束 + 确定性校验 + 原文锚定 + 第二模型交叉验证，
  只有两模型一致的项才入库，其余进「待确认」由人裁决。
- **可辩护的工程纪律**：文档与代码不同步这件事由机器盯着，不靠自觉（见「工程纪律」一节）。

---

## 快速开始

**只想看看它长什么样？** Windows 上双击 `install.bat`（自动建 venv、装依赖、建表），
再双击 `start.bat`，浏览器打开 `http://127.0.0.1:8000/` 即可对话（这个端口被占时用环境变量
`RUN_API_PORT` 换一个；装机版不用管，壳自己会往上找空闲端口）。
不装 Ollama 也是完整可用的一等形态 —— 在「设置」页加一个 OpenAI 兼容后端即可。

**要完整走一遍（含门禁与开发依赖）：**

```bash
# 1. 环境与依赖（Python ≥ 3.13，锁安装）
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/requirements.lock

# 2. 建表 + 初始化内置角色
.\.venv\Scripts\python.exe scripts/init_db.py

# 3. 一致性自检（文档与代码是否同步，退出码可用于 CI）
.\.venv\Scripts\python.exe scripts/check_consistency.py

# 4. 启动（控制台 + 流式对话）
.\.venv\Scripts\python.exe scripts/run_api.py
#    打开 http://127.0.0.1:8000/ —— 新建会话即可对话；换端口用环境变量 RUN_API_PORT
```

> 建环境的完整口径（pip 升级、Ollama 本地模型、`.env`、锁怎么维护、提交钩子启用）见
> `CONTRIBUTING.md` §8.2 与 §7，这里不抄第二份。
> 默认角色「通用助手」带基础内核工具（联网、工作区文件读写、多模型比对、知识库检索），
> 刻意不接领域工具；领域能力在资料页自建域、再把对应工具勾进角色白名单。出厂域包与域角色
> 已随 2026-11-07 删除，默认常驻只有通用助手（2026-10-31 拍板，域角色仅 `--seed-domain-roles` 显式种）。
> 改了前端再构建：`cd frontend && npm ci && npm run build`（普通演示不需要 node，dist 已入库）。
> 开发态三件套（后端 + 前端热更新 + 桌面壳一条命令）：`powershell -NoProfile -File scripts/dev.ps1`。
> 类 Unix：`python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements/requirements.lock`；
> Windows 上也可双击根目录的 `install.bat` 一键装机。

---

## 界面预览

控制台六个页签（**2026-10-30 IA**）：唯一出处是 `frontend/src/App.tsx` 的 `TABS` 注册表，
每页职责与端点组见 `docs/前端设计.md` §3。
（截图 2026-10-30 随 IA 重排重拍；重拍工具：`scripts/tools/render_readme_shots.py`。
页签结构此后未变；2026-12 的拆包与深色/主题改造没有重拍，所以**细节配色**与现行版本可能有出入。）

| 对话 | 资料 | 角色卡 |
| --- | --- | --- |
| ![对话页](docs/assets/console-chat.png) | ![资料页](docs/assets/console-data.png) | ![角色卡页](docs/assets/console-roles.png) |

| 记忆 | 工具 | 设置 |
| --- | --- | --- |
| ![记忆页](docs/assets/console-memory.png) | ![工具页](docs/assets/console-tools.png) | ![设置页](docs/assets/console-settings.png) |

---

## 装到自己机器上

**两种装法，都只绑 `127.0.0.1`**（2026-12-23 起不再有容器 / 公网那一档）：

- **源码开发态**：`install.bat` → `start.bat`，见上面的「快速开始」。
- **装机版**：`shell/` 是 Electron 桌宠壳，`npm run package` 打出随包后端的 NSIS 安装包。
  **别的机器不用自己打**：直接去 [Releases](https://github.com/HCX0426/rolecard-agent/releases)
  下载最新的 `rolecard-agent-<版本>-x64.exe` 装上即可。

> 没有容器、没有反向代理、没有公网服务端。仓库里也不再保留这些形态的配置：
> 需要"多人从别的机器连进来"时，本项目不是那个东西（见「已知边界」）。
> **发版与自动更新走同一条路**：维护者推 `v*` tag → GitHub Actions 打出安装包并建 Release
> （同一次里把 `latest.yml` 一起传上去）→ 已装好的机器点「检查更新」就能拿到这一版。
> 没签名，所以首次安装会撞 SmartScreen「未知发布者」，点「更多信息 → 仍要运行」。
> **下完先验一遍**：每个 Release 都挂着一份 `SHA256SUMS`（`sha256sum` 的格式，一行一个产物）。
> PowerShell 里一行 `Get-FileHash .\rolecard-agent-<版本>-x64.exe -Algorithm SHA256`，
> 拿结果与那份清单里对应的那一行比（大小写不敏感）。一致 = 手上这份就是那次构建产出的字节，
> 传输途中没坏、也没被人换过。
> **不签名是明确的取舍，不是遗漏**：证书与时间戳服务的成本，跟"这台机器上装一次"的收益
> 不对等，于是接受 SmartScreen 那一步，用校验和补上"这文件是不是我要的那个"。
> 想在本机试打一发而不发版：Actions 里手动跑「打包臂」，产物只在 artifact 里。

---

## 架构一页

![架构总览](docs/assets/architecture.svg)

<sub>分层：客户端 → 接入层 → 内核 harness → 能力（RAG / 文档摄取）→ 域装配点 → 外部依赖。
核心约束：`core/` 内不出现任何领域专有名词（机器校验）；检索是内核能力，领域只声明作用域；
工具经「域在注册清单 → 角色白名单」两阶段过滤后才 bind 给模型 —— 看不到即调不到。</sub>

**域开发**：三步流程与边界不变式见 `docs/开发流程.md`「怎么加一个领域插件」。

---

## 工程纪律

这一节想说明的是**约束由机器守着**，而不是文档里写着一句「要保持同步」。

- **规模**：`git ls-files` 实算约 16.1 万行 —— 业务代码 3.69 万、测试 5.33 万、
  前端源码 4.04 万、门禁与取证脚本 2.28 万、其余 0.80 万（**业务代码只占 22.8%**）。
- **一致性核查**：`scripts/check_consistency.py` 跑一组自定义断言（判据表在
  `scripts/consistency/registry.py` 的 `CHECKS`，条数以它输出的 `assertions:` 行为准 ——
  一个判据函数可以出多条断言，别把函数数当条数），
  阶段末门禁快档（普通 push 不触发 CI）。它守的是「文档与代码不同步」这件事本身：
  文档链接可达、版本号四处一致、读数不进散文、依赖方向不倒挂、能力矩阵与实际路由对得上。
- **依赖方向**：`import-linter` 机器校验分层不被绕过。`core/` 内不出现任何领域专有名词，
  这条同样由断言盯着，不是靠 code review 的自觉。
- **覆盖率三档**：全局阈值 / 单文件地板 / 改动行门槛 —— 三把尺子各有盲区且互不重叠，
  所以三档并存。三个数字只有一处出处（`pyproject.toml` 的 `fail_under` 与同表的两个地板），
  这里不抄数字。
- **AI 辅助开发的边界**：本仓大量使用 AI 编程工具（Codex）生成代码 —— 这一点写在最前面，
  因为它是这个仓库工作方式的一部分，不是需要藏起来的事。分工是：**架构决策、门禁设计、
  边界取舍由人定**（本页的每条「为什么」都是人写的）；AI 负责按这些约束写实现；
  人做验证 —— 一致性断言、覆盖率三档与依赖契约就是「AI 写的代码也逃不出这三张网」的落地形态。
  一条约束有没有机器在守，比一段代码是谁写的更值得问。
- **一条判断标准**：一条约束有没有机器在守。如果它只写在文档里，那它迟早漂；
  有断言盯着，它才是真约束。反过来，**一条只会绿的检查比没有检查更糟** —— 它给你虚假的安心。

---

## 关键设计决策

只列**能讲清取舍与代价**的几条，细节在 `docs/架构总览.md`。

| 决策 | 选择 | 代价 |
| --- | --- | --- |
| 工具权限怎么收口 | 在 `bind_tools` **之前**按角色白名单裁剪工具表，未授权工具对模型完全不可见 | 白名单是唯一边界，因此换角色必须重建工具表 —— 用 `tool_epoch` 代际号兜住跨版本恢复 |
| 用不用 LangGraph | 用：检查点现成、步数上限是图的一部分、状态合并语义有明确契约 | 它的 async checkpointer 不适用（`SqliteSaver` 的 async 版会抛 `NotImplementedError`），所以内核刻意做成同步 |
| 内核同步还是异步 | 同步 | 长任务占线程；换来的是编排层没有隐藏的 await 边界 |
| 流式用 SSE 还是 WebSocket | SSE：单向为主，走普通 HTTP，天然穿透代理、自动重连 | 只能服务端推，所以「停止生成」走另一条 HTTP 端点而不是复用同一条流 |
| 领域能力怎么扩 | `domains/<name>/` 自建 + `SPEC` 显式注册，目录枚举自动派生 | 新域要重打 sidecar 才进安装包；换来的是「运行时域集合绝不暴露给模型」这条不变式成立 |
| 覆盖率的度量 | 三档并存（全局 / 单文件 / 改动行） | 门禁步骤更多；换来的是「只看全局均值」看不见的局部退化照样拦得住 |

---

## 已知边界（已验证 vs 未验证）

这一节刻意写得保守 —— 能跑和能扛量级是两件事。

**已在本机验证**：一键装依赖 + 建表 + 起服务的完整链路；一致性断言本机实跑通过；
前后端 dist 与源码同步；命令执行审批的一次性令牌；路径穿越三重收敛；上传解压双闸；
限流与来源标识护栏；健康探活与深度探活分离。

**未验证 / 尚未关闭**（不因为写在这里就变成做完了）：

- **多进程部署**：不打算做。当前是单机 SQLite 全局锁，换 Postgres checkpointer 只为支持多进程——
  而这个项目就是「一台机器、一个进程」的形态。
- **嵌入模型效果对比**：未实测（TF-IDF 词法降级路径已实现并可跑）。
- **多用户 / 并发 / 多租户隔离**：只支持**单实例内按 `user_id` 的身份隔离**
  （角色卡、会话/检查点、记忆、收件箱、模型凭据、对话模型序列；见
  `docs/架构总览.md` §4.1 与 `tests/integration/test_two_identities.py`）。不做公网 SaaS
  多租户、跨机器同步或多进程部署；知识库/上传、插件与运行环境覆盖、审计、OCR/embedding/rerank
  能力端点仍是设备级。这不是高并发、公网多租户的生产形态 —— 一个工程纪律完整的**单机自用 Agent**。

---

## 里程碑

| # | 内容 | 状态 |
| --- | --- | --- |
| **M1** | 对话内核：状态图、按角色 bind_tools、SQLite 检查点、可观测 | ✅ |
| **M2** | 角色卡 CRUD + 两阶段工具过滤 + 审计（「启停」现役语义 = 角色工具白名单） | ✅ |
| **M3** | 领域插件（出厂域包 2026-11-07 已删，域改为用户自建） | ✅ |
| **M4** | FastAPI 接入层 + SSE 流式对话 + 聊天 UI | ✅ |
| **M5** | 控制台前端工程化（六页签，dist 由 FastAPI 托管） | ✅ |

各里程碑的详细内容、v2.x 系列、A–D 阶段与未测表面见 `docs/架构总览.md` §4。

---

## 质量与运维

- **门禁**：全部分档与清单字段见 `dev-skills/skills/quality-gates/SKILL.md`，本仓的分档节奏见
  [docs/开发流程.md](docs/开发流程.md)「门禁」节，步骤表只写在 `gate-manifest.json`（本页不复述）。
  两条单源：覆盖率阈值 90% 在 `pyproject.toml`（`fail_under`），读数在
  [docs/gate-readings.json](docs/gate-readings.json)（门禁自动写入，本页不复述读数）。
- **安全边界**：路径穿越三重收敛、上传解压双闸、XFF 伪造链防护、命令执行审批（一次性令牌）、
  限流、来源标识护栏；密钥只写不回读，凭据不进审计与日志。
- **运维接口**：`/api/health`（免鉴权探活，编排器用）与 `/api/health/deep`（真依赖逐项，
  operator 凭据）刻意分开；`/api/metrics` 输出 Prometheus 文本（只数事件名，不含用户文本）。
- **依赖**：锁安装（`requirements/requirements.lock`，镜像住 `requirements/`），
  `pyproject.toml` 是唯一事实来源；OCR 依赖独立 venv。

---

## 文档

| 文件 | 内容 |
| --- | --- |
| [`docs/README.md`](docs/README.md) | **全部文档的登记处**（含新人阅读顺序与术语表入口） |
| [`docs/架构总览.md`](docs/架构总览.md) | 单一事实源：定位/双壳 · 技术栈 · 模块地图 · 关键不变式 · 安全模型 |
| [`docs/需求与验收标准.md`](docs/需求与验收标准.md) | PRD、用户故事、评测集设计、v1/v2 边界 |
| [`docs/前端设计.md`](docs/前端设计.md) | 前端分层/组件约定 · IA · 深色/响应式 |
| [`docs/开发流程.md`](docs/开发流程.md) | 本仓流程手册：设计先行四步 + 环境与命令 + 单条打包臂（tag 发 Release / 手动只产 artifact） + 壳与打包链 + 本机安装（通用机制见 `dev-skills/`） |
| [`docs/架构审计索引.md`](docs/架构审计索引.md) | 历史审查台账的编号索引（台账本身已删，编号仍可解析） |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 本仓契约：铁律、不可改清单、接口契约、评测集格式、环境准备 |

---

## 免责声明

本项目为技术学习与工程实践作品，演示数据全部虚构。
领域能力由使用者自建，本仓不自带任何行业专属内容。
