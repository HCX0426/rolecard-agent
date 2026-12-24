# rolecard-agent 开发规则

## 通用规则

- 必读并遵守 `dev-skills/AGENTS.md`（submodule：通用开发技能集 —— 原则、提交纪律、
  根路径、技能清单都在那儿，本文件不重复）。
- 分工边界见 `dev-skills/docs/project-integration.md` §4、§7：通用机制进 `dev-skills/`，
  领域逻辑、路径与命令适配留在本仓。

## 项目专属规则

- 开发流程详见 `docs/开发流程.md`（四步流、环境与命令、CI 三臂 + 前置路径判定 + 一个手动打包 job、
  壳与打包链、发布线）。
- 架构边界与数据流：`docs/架构总览.md`；前端矩阵与组件契约：`docs/前端设计.md`。
- 需求与验收口径：`docs/需求与验收标准.md`；术语：`docs/术语表.md`。
- 铁律、不可改清单、接口契约、评测集格式、环境准备：`CONTRIBUTING.md`。
- 用户可见文案与 UI 用词：口径见 `docs/前端设计.md` §1.1「称呼与性别」，闸本体是
  `scripts/consistency/checks_audit.py` 的 `_BANNED_USER_VISIBLE`。

## 事实源

- 代码、测试、配置、`gate-manifest.json` 是事实源（判据与文档边界见通用规则那份）。
  本仓的门禁步骤表只写在 `gate-manifest.json` 一处，别在脚本文件头或散文里抄第二份。

## 模块地图

- 后端 10 个模块（含 `config.py`）的入口 / 职责 / 依赖 / 接口 / 测试：`src/rolecard_agent/README.md`（一张表）。
- **改某个模块前先读该模块的 `README.md`**；模块删除时它的 README 同删。
- 本文件只管「改之前读哪份」；代码视角的模块表在上面的 README，功能视角（模块 ↔ 能力 ↔ 里程碑）在
  `docs/架构总览.md` §3，两边不互抄。

## 门禁

- 命令与分档节奏（默认 / `--full` / `--ci` / 发布闸）的唯一出处：`docs/开发流程.md`「门禁」节；
  runner 用法与清单字段见 `dev-skills/skills/quality-gates/SKILL.md`。这里不抄第二份命令。
  本仓未声明 `scale`，全量只由 `--full` 触发。
- 步骤表与耗时读数只写在 `gate-manifest.json` 一处。
- 本仓 pre-commit 是手写 `.githooks/pre-commit`，不接 `precommit-gate.py`，故**没有**
  `precommit-manifest.json`（通用层文档提到的那个文件在本仓不存在）；两组的组成与顺序只在
  脚本头部注释里写一份，这里不抄。
