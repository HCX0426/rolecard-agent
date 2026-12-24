# scripts/ 目录索引

> 本目录分三层（2026-10-05 脚本分层那一刀落的结构），顶层只留**门禁与 CI 每趟要跑、
> 或被代码按路径消费**的入口；其余按性质下沉：
>
> - **顶层** —— 门禁步骤、CI 步骤、README 快速开始、装机链与运行时消费的入口（改动需谨慎，路径被多处引用）；
> - [`tools/`](tools/) —— 长期工具：低频但会一直用的（评测、量尺、打包配套、索引重建）；
> - [`forensics/`](forensics/) —— 取证件：一次性探针与现场取证脚本，服务于某一轮审计/事故的验收，留存供复跑；
> - [`js/`](js/) —— Node 驱动族：headless Chrome / 桌面壳的 UI 冒烟与截图。
>
> 纪律：新脚本先问"它是门禁的一步吗？"—— 不是就进 tools/ 或 forensics/，别让顶层重新长胖。
> 取证脚本一律走库副本（scratch_db 那条纪律），一行都不写真库。

## 顶层（门禁 / CI / 装机链 / 运行时消费）

> 通用集自带的可选判据脚本（凭据扫描、覆盖率判据、偶发取证、契约导出）总表在
> `dev-skills/skills/quality-gates/SKILL.md` §6 与 `dev-skills/skills/openapi-contract/SKILL.md`；
> 本表只记本仓自己的包装与适配层。

| 脚本 | 用途 |
|---|---|
| `gate-manifest.json`（项目根） | 分层门禁的**步骤表**（本仓唯一的步骤与读数出处；字段含义、档位语义见 `dev-skills/skills/quality-gates/SKILL.md` §1、§3，本页不复述）。runner 是通用集 `dev-skills/scripts/gate.py` |
| `scripts/gate_affected.py` | 门禁的受影响路由选择器（改动路径 → 跑哪些步 / 交哪些 pytest 文件） |
| `scripts/pytest_with_evidence.py` | pytest 红跑取证包装层，快档与覆盖率档共用 |
| `scripts/check_consistency.py` | 一致性断言（账本哈希、写事务、豁免表、分层…），数量以运行时 `assertions:` 行为准 |
| `scripts/consistency/` | 上面的判据本体包（core 状态 / checks 正文 / registry 顺序表）；2026-10-07 拆包第一刀，按主题细分是后续刀 |
| `scripts/check_import_layers.py` | 依赖方向契约（import-linter）的运行包装 |
| `scripts/check_bundle_parity.py` | 随包后端 import↔bundle parity + spec 收包清单 |
| `scripts/check_dist_sync.py` | frontend/dist 入库同步检查（本机与 CI 共用一份实现） |
| `coverage-checks.json`（项目根） | 分模块地板与改动行覆盖率的判据；runner 是通用层 `dev-skills/scripts/coverage_checks.py` 的 `floor` / `diff` 子命令，报告由 `pytest_with_evidence.py` 覆盖率档顺带产出 `build/coverage.json` |
| `scripts/check_root_purity.py` | 真库纯度检查：找出被当成用户数据留下的测试夹具行 |
| `scripts/baseline.py` | 产出 build/baseline.json（全项目"当前有多少"的唯一口径）+ 库列漂移 --check |
| `scripts/init_db.py` | 建 SQLite 库 + 播种（README 快速开始第 2 步） |
| `scripts/run_api.py` | 启动管理控制台 + 流式对话服务（README 快速开始第 4 步） |
| `scripts/smoke_check.py` | 全功能冒烟（离线项 + 末尾两项真机：UI 冒烟 / 桌面壳退出，`SMOKE_SKIP_UI=1` 或没装 node 时跳过；项数以脚本自报为准），全量门禁末步 |
| `scripts/probe_readme_quickstart.py` | 把 README 快速开始原样执行一次（文档可跑性门禁） |
| `scripts/build_sidecar.py` | 打随包后端（PyInstaller onedir → build/sidecar/） |
| `scripts/ocr_worker.py` | OCR 子进程 worker，**必须**在独立 .venv-ocr 里跑 |
| `scripts/install_package.ps1` | 本机装机链：备份→装包→图标→ purity 检查 |

## tools/（长期工具，低频）

| 脚本 | 用途 |
|---|---|
| `scripts/tools/backup_data_root.py` | 装机前把在用数据根整体备份成 zip |
| `scripts/tools/audit_deps.py` | 依赖漏洞扫描（对照带复查条件的在册豁免） |
| `scripts/tools/build_audit_index.py` | 生成 docs/架构审计索引.md（编号当身份，位置只是存放地） |
| `scripts/tools/build_ocr_worker.py` | 打随包 OCR worker（PyInstaller onedir） |
| `scripts/tools/bump_version.py` | 版本单源改号（pyproject → 另三处）+ CHANGELOG 草稿生成 |
| `scripts/tools/make_app_icon.py` | 重生成应用图标（多帧 RGBA .ico） |
| `scripts/tools/make_pet_sheet.py` | 生成随包桌宠形象素材（sprite.png + pack.json） |
| `scripts/tools/measure_latency.py` | 首字/完整回答 P95 量尺（自起隔离实例） |
| `scripts/tools/persona_meter.py` | 活人感客观度量（只读、不跑模型） |
| `scripts/tools/persona_chat_sim.py` | 日常闲聊八轮仿真（真模型、库副本） |
| `scripts/tools/persona_ab.py` | 活人感 A/B（同模型同历史，只差一个改动） |
| `scripts/tools/run_eval.py` | 评测跑批（可复现通过率基线 + 数据引用正确率） |
| `scripts/tools/seed_demo_data.py` | 给演示库注入虚构演示数据 |
| `scripts/tools/render_readme_shots.py` | README 六页签截图驱动（自起隔离后端 + 全新演示库 + headless Chrome） |
| `scripts/tools/reachout_outcomes.py` | 主动开口"结局"度量（接话率/连击/看了不接） |
| `scripts/tools/scan_secrets.py` | 密钥扫描（本仓的扫描范围与豁免在此；规则本身随本仓代码走） |
| `scripts/tools/export_openapi.py` | 导出 FastAPI OpenAPI schema，供前端类型生成 |
| `scripts/tools/gen_response_models.py` | 从运行时真实返回反推响应模型（"能自动就都自动"那一半） |

## forensics/（取证件：一次性探针与现场取证）

| 脚本 | 用途 |
|---|---|
| `scripts/forensics/scratch_db.py` | 把真库复制成可写副本 —— 一切实验脚本的共用底座 |
| `scripts/forensics/chroma_flake_evidence.py` | chroma 偶发的现场取证（命中签名那一刻钉证据） |
| `scripts/forensics/probe_chat_ui.py` | 对话页拆分的真机交互探针驱动 |
| `scripts/forensics/probe_cross_window_sync.py` | 双窗同步两种界面算法的落后量实测 |
| `scripts/forensics/probe_data_source_switch.py` | 数据源切换 + 上行同步端到端（两实例） |
| `scripts/forensics/probe_open_threads_reach.py` | 未收尾话题的可达性验收（生产读数出处） |
| `scripts/forensics/probe_package_artifact.py` | 打包后不装自证"这一包是这一版"（三路判据） |
| `scripts/forensics/probe_startup_timing.py` | 启动各步耗时分布（build_runtime 逐段打点，真库副本） |
| `scripts/forensics/probe_rag_index_memory.py` | RAG 索引内存档位读数（**零调用方但不可删**：`src/rolecard_agent/rag/retriever.py` 的三处读数以它的 JSON 留档为出处，别按死文件扫掉） |

## js/（Node 驱动族）

| 脚本 | 用途 |
|---|---|
| `scripts/js/ui_smoke.js` | 真机 UI 冒烟（smoke_check 的 UI 段与手动两用） |
| `scripts/js/shell_quit_smoke.js` | 桌面壳关窗收起的真机冒烟 |
| `scripts/js/probe_chat_ui.js` | headless Chrome 交互步骤（probe_chat_ui.py 的驱动） |
| `scripts/js/render_readme_shots.js` | 控制台六页签逐页截图（render_readme_shots.py 的驱动） |
| `scripts/js/ui_data_source_switch.js` | 数据源切换的界面步骤驱动 |
