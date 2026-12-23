# rolecard-agent 开发规则

## 通用规则

- 必读并遵守 `dev-skills/AGENTS.md`（submodule：通用开发技能集 —— 原则、验证纪律、
  提交记录、教训沉淀、模块文档边界都在那儿，本文件不重复）。
- 分工边界见 `dev-skills/docs/project-integration.md` §4、§7：通用机制进 `dev-skills/`，
  领域逻辑、路径与命令适配留在本仓。

## 项目专属规则

- 开发流程详见 `docs/开发流程.md`（四步流、环境与命令、CI 四臂、壳与打包链、发布线）。
- 架构边界与数据流：`docs/架构总览.md`；前端矩阵与组件契约：`docs/前端设计.md`。
- 需求与验收口径：`docs/需求与验收标准.md`；术语：`docs/术语表.md`。
- 铁律、不可改清单、接口契约、评测集格式、环境准备：`CONTRIBUTING.md`。
- 用户可见文案与 UI 用词：见 `docs/前端设计.md` 的用词表，一致性判据会拦混指词。

## 事实源

- 代码、测试、配置、`gate-manifest.json` 是事实源（判据与文档边界见通用规则那份）。
  本仓的门禁步骤表只写在 `gate-manifest.json` 一处，别在脚本文件头或散文里抄第二份。

## 门禁

- 默认档（日常迭代）：`python dev-skills/scripts/gate.py --manifest gate-manifest.json`
- 全量（删改公开配置/API 形状、动前端数据面、发布前）：
  `python dev-skills/scripts/gate.py --manifest gate-manifest.json --full`
- CI（全量减清单里 `ci_skip` 的步）：
  `python dev-skills/scripts/gate.py --manifest gate-manifest.json --ci`
- 清单里的步骤命令写裸 `python`：本机先把 `.venv\Scripts` 放到 `PATH` 前，
  CI runner 上依赖直接装进系统 python。
