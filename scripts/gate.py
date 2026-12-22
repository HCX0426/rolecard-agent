"""分层门禁：平时迭代用 --fast，提交/发布前用全量。

为什么存在（用户 2026-09-18：「每次都要跑全量吗？有计时吗？」）：
  * 全量门禁（含真机冒烟）一次 **6~8 分钟**，每次小改都跑是纯浪费 —— 大部分失败
    ruff/mypy/单测 30 秒内就能暴露；
  * 没有**每步计时**，慢了也不知道慢在哪、该优化谁。本脚本每步打印耗时并汇总。

用法：
  python scripts/gate.py --fast   # ruff + mypy + 单测(-x, 无覆盖率) + 一致性 + 前端 test
                                  #   （本机实测约 2 分钟，见下方实测记录）
  python scripts/gate.py          # 全量：上面(单测换成一趟带覆盖率) + 前端 test/build
                                  #   + dist 入库同步 + README 可跑性 + 随包后端 parity + 真机冒烟
                                  #   覆盖率那趟只在 src/、tests/ 或 pyproject.toml 变更时跑
                                  #   （_COVERAGE_INPUT_PREFIXES / _COVERAGE_INPUT_FILES，见下；
                                  #   没碰这些自动跳过 ≈ 省 97s）

任何一步失败即停（后续步骤不再跑），但已跑完步骤的耗时仍会打印。

真模型/真机用例带 `live` 标记，**两层门禁都不跑**（`pyproject.toml` 的 addopts 已含
`-m 'not live'`）：一次 8B 抽取比其余 640 个用例加起来还贵，且结果随模型版本漂移。
要跑它们：`pytest -m live`；跑完整冒烟但跳过浏览器那段：`SMOKE_SKIP_UI=1`。

实测记录（2026-12-22，本机 Windows，`.venv` + pip）：
  * fast 层 + **受影响子集**（只改 src/ 与/或 tests/ 时）135.0s：ruff 0.3 / mypy 3.5 /
    mypy scripts 4.5 / mypy(linux) 4.8 / 依赖方向 0.9 / pytest 97.1 / consistency 10.8 /
    前端 vitest 15.4 / eslint 2.8 / openapi 契约 3.5；pytest 仍占约 72%。
  * fast 层 + **全量 pytest**（改了 scripts/、docs/ 等 `_AFFECTED_CONTENT_ROOTS` 之外的文件时）
    256.5s：pytest 134.8 / consistency 28.7 / 前端 vitest 39.9 / eslint 13.0 /
    openapi 7.9 / 响应模型 23.4 / mypy 三档 13.1 / ruff 1.2 / 依赖方向 1.0 / parity 3.0。
    **两个档位都要标，只写一个会让人拿另一个场景的读数对不上**（报告 P1-1）。
    实测波动：同机两次 full 档分别 257.9s（pytest 248.2s，一个 xdist worker 崩溃后重跑）
    与 256.5s；subset 那次 135.0s。
  * 历史：2026-09-19 测得 fast 层 83.8s（ruff 1.0 / mypy 6.2 / pytest 73.7 / consistency 3.0）；
    提速前同一套 pytest 是 199s —— 最慢的 `test_records_api` 一条用例（真 8B 抽取）独占 117s。
    现在它离线跑（模型后端指向死端口 + 断言收紧到确定的 502），lifespan 的启动预热
    （真 POST /api/generate，把 8B 钉进显存）由 conftest 统一关闭；离线冒烟 13 项 98s → 10s。
  * **pytest-xdist 并行反而更慢**（-n auto 56.6s vs 46.9s）：大量用例各自起临时
    chroma/sqlite，worker 复制导入与建库的开销吃掉了并行收益 —— 别再试；
  * 剩下的 pytest 时间里最大的两块：两条指向死端口的抽取用例各 ~7s（langchain 客户端对
    连接失败重试两遍，约 4s/次 —— 减它需要给模型客户端加"重试次数"配置，为测试速度
    改生产默认不值得），其余是 ~640 个用例各自的建库/装配开销。
  * 更快的迭代方式是**只跑相关测试文件**（单文件 ≈ 2s），gate.py 是提交前的最低门槛。
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from venv_python import venv_python as _venv_python

ROOT = Path(__file__).resolve().parents[1]
COV_MARKER = ROOT / "build" / ".cov-last-sha"


PY = _venv_python()

# 步骤名带中文与「▶」，而 Windows 控制台默认 codepage 是 GBK：不重配编码，脚本在**第一个 print**
# 就抛 UnicodeEncodeError 退场，一步都没跑（实测在 git-bash 里中招；输出 pipe 给 tail 时
# 退出码被 tail 吃掉，于是看起来像成功）。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

# Windows 下 npm 是 .cmd，subprocess 直调 "npm" 解析不到会抛 WinError 2（FileNotFoundError）。
NPM = "npm.cmd" if platform.system() == "Windows" else "npm"

# (名称, 命令, 模式) —— "both"=快/全量都跑; "fast"=仅快门禁; "full"=仅全量
# 覆盖率那趟只在 full 跑，且 _coverage_inputs_changed() 为 False 时跳过（见 main）。
STEPS: list[tuple[str, list[str], str]] = [
    ("ruff", [PY, "-m", "ruff", "check", "."], "both"),
    # 三档 mypy 各用各的缓存目录（`--cache-dir`）。并发共写一份 `.mypy_cache` 是 2026-10-08
    # CI 红的那一发的形状：静态组三发**同时冷启动**（CI 缓存 miss）共写一个目录，
    # `mypy scripts/` 在 1.0s 抛 INTERNAL ERROR（编译器崩溃，不是类型错），另两档同一棵树却
    # 39.6s 干净通过。本机 Windows 上 4 轮并发压不出来（本地 venv 是 mypy 2.3.1、锁里 pin 的
    # 是 2.4.0 —— 本地绿根本没过 CI 用的那台编译器），但"多个写者共写一份缓存"这件事本身
    # 就不成立，不必先定罪再拆。ci.yml 的缓存 `path: .mypy_cache` 整目录收，子目录照缓存。
    ("mypy", [PY, "-m", "mypy", "--cache-dir", ".mypy_cache/src"], "both"),
    # scripts/ 是 2957 行**取证尺子**，从前只过 ruff 不过 mypy（09-26 轮 R26-21）。
    # 补上第一天就抓到两个运行时已经坏了的脚本（seed_demo_data / run_eval 调
    # `make_embedder` 少两个必填关键字参数 ⇒ 一跑就 TypeError），见那一轮台账 S-6 行。
    ("mypy scripts/", [PY, "-m", "mypy", "scripts/", "--cache-dir", ".mypy_cache/scripts"], "both"),
    # Linux 档的类型检查。容器跑的就是 Linux（Dockerfile `python:3.13-slim`），而本机
    # 门禁只查 win32 档 —— CI 第一发就红在这上面（`ctypes.WinDLL` 在 Linux 档没有、
    # POSIX 分支的 `type: ignore` 在 Linux 档成了 unused）。“本机绿”而“容器里红”属于
    # 同一个假绿家族，两边一起查才关得掉。
    (
        "mypy(linux 档)",
        [PY, "-m", "mypy", "--platform", "linux", "--cache-dir", ".mypy_cache/linux"],
        "both",
    ),
    # 依赖方向契约（import-linter，判据与豁免纪律在 pyproject 的 [tool.importlinter]）。
    # 同进程跑而不是直接调 CLI：契约名是中文的，子进程按 GBK 写管道、这一步按 UTF-8 解
    # 就会成一串问号，而 src 布局还要先把 src 放进 sys.path（两件事都在包装脚本里做掉）。
    ("依赖方向", [PY, "scripts/check_import_layers.py"], "both"),
    # shell/（Electron 壳）此前全程无人检查：它有 `npm run typecheck` 但门禁只 cd frontend。
    ("shell typecheck", [NPM, "run", "typecheck"], "full"),
    # 升级缓存清理判据（用户 10-13 的规矩）。typecheck 守不住它 —— 类型对、逻辑反是常态，
    # 而删错了的代价是用户重下一整个安装包或把没装的下载删掉。shell 没有测试框架，
    # 这个脚本用真实临时目录跑一轮读数（条数由脚本自己打印，注释不复制）、红就 exit 1
    # （先 build 再跑，见 shell/package.json）。
    ("shell updater 清理判据", [NPM, "run", "test:cleanup"], "full"),
    # 桌宠趴边几何（2026-11-01 修"Live2D 桌宠趴边看不见"）。typecheck 同样守不住它：
    # 边的式子写反（right/left 互换）**类型全对**，而代价是"趴边后屏幕上零像素"——
    # 用户看到的就是一只不见了，只有真机量得出来，而真机又最容易把"hover 得到"误当
    # "看得见"（这次就误判过一轮）。这步钉的是**左右两条边**的读数 + "内容充满时必须
    # 等于旧常数 132"那条安全阀，外加"纵向不再产出边"的两条 `dockEdgeFor` 读数。
    # ⚠ 这条注释从前写的是"三条边"和"旧常数 132/140"：bottom 那一条连同它的 140 已在
    # 11-01 随纵向吸边一起删掉（用户拍「底下和上都不需要隐藏」），而注释没跟着改。
    # 条数也不再写死 —— 读数从 12 涨到 16 就是这行撒谎的原因，见 ci.yml 同处。
    ("shell 桌宠趴边几何", [NPM, "run", "test:dock"], "full"),
    # 更新反馈判据（2026-11-03 审查 A-6/A-8）。同样是 typecheck 守不住的那一类：
    # "同一次失败弹两条 toast"与"下载失败被冒名成检查失败"都是**类型全对、语义错**。
    # 它测判据本身（`updateFeedback.ts`），接线那一半由 consistency 的
    # 「updater failure readout has one owner」盯着 —— 两边问的是不同的问题，缺一不可。
    ("shell 更新反馈判据", [NPM, "run", "test:feedback"], "full"),
    # 导航护栏 + 控制台地址归一（2026-11-04 审查 A-2）。这支是四支里**唯一防"整包不可用"**
    # 的：`R102-73` 那次护栏把自家合法终态拦死，装完机控制台停在「正在打开控制台…」，
    # 而当时仓库里没有任何测试钉这个纯函数 —— 判据错一路进了安装包，靠用户肉眼发现。
    # typecheck 同样守不住它（`return false` 与 `return true` 类型一模一样）。
    ("shell 导航护栏判据", [NPM, "run", "test:navigation"], "full"),
    # **不在命令行再补 `-q`**：`pyproject.toml` 的 `addopts` 已经带了一个 `-q`，而 pytest 的
    # quiet 是累加的 —— 两个 `-q` 就是 verbosity -2，会把最后那行 `1320 passed in 177.31s`
    # 连同失败时的 `FAILED tests/...` 一起吞掉（实测：本仓整份输出到 `[100%]` 就直接收尾）。
    # 第一版门禁就是这么写的，于是"从输出里读后端用例数"那条读数**永远读不到**，而失败步骤
    # 也只报"这一步红了"报不出是哪条用例 —— 两件事是同一个根。
    (
        # 快档也套上"红跑取证"（`R102-41`）：10-03 这一档第一次报出同一签名，而它没有二跑日志
        # —— 同一发偶发原先只在覆盖率档装了监控。判据与签名清单两档共用一份。
        "pytest(-x, 无覆盖率)",
        [PY, "scripts/pytest_with_evidence.py", "--lane", "fast"],
        "fast",
    ),
    ("consistency", [PY, "scripts/check_consistency.py"], "both"),
    ("baseline --check", [PY, "scripts/baseline.py", "--check"], "full"),
    (
        # 同一趟 pytest，包了一层"红跑取证"（`R102-41`）：只有失败命中在册的 chroma 偶发
        # 签名时才重跑那批文件一次，且重跑**为取证不为转绿**（首跑日志原样留着、屏幕上
        # 大声标 FLAKY-RECORDED）。判据与签名清单在 scripts/pytest_with_evidence.py。
        # 步骤名**不含阈值数字**（2026-10-07 抬阈值时摘的）：它是身份（读数键、CI_SKIP
        # 成员），政策归 pyproject 的 fail_under —— 数字住在名字里，每抬一次都要同步改
        # 三处身份，漏一处就断（读数键查主、CI 跳过表照旧按名匹配）。
        "pytest(覆盖率)",
        [PY, "scripts/pytest_with_evidence.py", "--lane", "coverage"],
        "full",
    ),
    (
        # 分模块地板紧跟覆盖率那一步（数据是它刚写的 `build/.coverage`）。名字与覆盖率步同前缀，
        # 与它同进退：CI 不跑覆盖率（CI_SKIP 含覆盖率步），地板也整步跳过 —— 没有数据的
        # 判据在 CI 上只会是噪音。配置缺失/文件跌破都由 scripts/coverage_floor.py 自己判红。
        "覆盖率分模块地板",
        [PY, "scripts/coverage_floor.py"],
        "full",
    ),
    (
        # 改动行覆盖率（diff-cover）排在地板之后：两步共用覆盖率那步刚写的 `build/.coverage`。
        # 基线 origin/main，与覆盖率步同进 CI_SKIP —— CI 上没有覆盖率数据，这步只是噪音。
        "改动行覆盖率",
        [PY, "scripts/diff_coverage.py"],
        "full",
    ),
    # 快档也跑前端计数（2026-10-04 审查快照"读数漂移窗"那条的落地）：readings 的
    # `frontend_tests` 从前只在全量档刷新 —— 加了前端用例而几天不跑全量，读数（scratch 槽）
    # 就静静停在旧数（实测现场：读数 355 停在 10-03，真实 359，差了两天，是撞上别的事才查
    # 出来的）。翻成 both 之后**每趟快档都把它对到现值**：前端用例与读数都随每趟走。
    # CI 档不受影响（`CI_SKIP` 已点名它 + 前端 tsc+build，CI 的前端各归专属 job）；
    # 本机代价约 +10s（vitest 热跑实测 9.7s）—— 这一格买的就是漂移当场红。
    # `npm test` 从 2026-12-21 起是纯 `vitest run`（不带 --coverage）：门禁快档与
    # CI 每次 push 都跑这条，覆盖率插桩与文件锁不该按默认档收；要量覆盖率显式跑
    # `npm run test:coverage`。计数读数形状（`Tests N passed`）两档一致，无需改判据。
    ("前端 vitest", [NPM, "test"], "both"),
    # 前端 ESLint（P8，2026-10-26）：hooks 依赖数组那族错误 tsc 管不着（类型对、逻辑反
    # 是常态）。both 进快档 —— --cache 热跑实测个位数秒；冷跑 ~17s 也远小于预算。
    # CI 档跳过（CI_SKIP 点名）：frontend job 的 `npm run build` 已含同一条 `npm run lint`。
    ("前端 eslint", [NPM, "run", "lint"], "both"),
    # 全量档不重复 lint（`npm run build` 自带一遍；P3-4）：`build:no-lint` 只做
    # tsc + vite，快档/CI 的 `前端 eslint` 那一步照旧守着，全量档少跑一遍。
    ("前端 tsc+build", [NPM, "run", "build:no-lint"], "full"),
    # README 的"快速开始"是 US-6 硬门槛（干净环境 ≤3 条命令）的唯一载体，此前没有任何
    # 尺子看着它 —— 落档时实测第 7 步那条裸 uvicorn 在 src 布局下必挂（R28-36）。
    # 这条探针把文档里的启动命令**原样执行一次**并等 /api/health（数据根走临时目录）。
    # 判据只有一份实现（`R28-31`：此前 CI 与本机各写一条 git 命令，CI 那条还看不见未跟踪文件）：
    ("dist 入库同步", [PY, "scripts/check_dist_sync.py"], "full"),
    # OpenAPI 契约漂移（P1，2026-10-25）：入库的 frontend/openapi.json 必须 == 现导出的
    # app.openapi()。both 进快档 —— 判据是纯离线对比（不连网、不起服务），秒级；契约漂移
    # 与 dist 漂移同一族（"源码是新的、类型是旧的"且不报任何错），快档设防才拦得住。
    # 前端 schema.gen.ts 的再生成由开发者本地跑 `npm run api:types`，与契约副本同一次提交。
    ("openapi 契约同步", [PY, "scripts/tools/export_openapi.py", "--check"], "both"),
    # 响应模型与运行时形状同步（P1 自动化的另一半）：生成物
    # src/rolecard_agent/api/response_models.py 是"从运行时真实返回反推"的，端点返回一变
    # 它就过期。both 进快档：纯离线（起一次 app 打几个只读端点），秒级。
    ("响应模型同步", [PY, "scripts/tools/gen_response_models.py", "--check"], "both"),
    ("README 可跑性", [PY, "scripts/probe_readme_quickstart.py"], "full"),
    # 文档命令块可跑性（P14，2026-10-26）：CONTRIBUTING §2/§8 的登记块，形状臂
    # （引用路径存在）+ 执行臂（venv 落临时目录、init_db 数据根隔离）。full 档：
    # 执行臂真建 venv（~10s），快档不付这笔。首跑就抓到两个真伤
    # （init_db 顶层 import 先于 _ensure_importable 炸 / cmd 裸 python 9009）。
    ("文档命令可跑性", [PY, "scripts/probe_docs_commands.py"], "full"),
    # 随包后端的 import↔bundle parity（R28-34）。只在 full：它量的是**产物**，快档没有产物。
    # `build/sidecar/` 不存在时脚本自己返回 0 并打出"没打过包不是负面"（与"未知不拦"同一条判据），
    # 所以这一条不会因为"这轮没打包"而假红 —— 但它一旦有包就必查。
    # 10-01 挪进快档：它新加了**不需要产物**的那半段（spec 的收包清单 ↔ src 的懒加载），
    # 那一半正是 M2 那发变异（把一族从清单里摘掉）唯一的探测器，只在 full 档跑等于"打完才醒"。
    ("随包后端 parity", [PY, "scripts/check_bundle_parity.py"], "both"),
    # **依赖漏洞扫描**（ENGI-15 ①，2026-10-07 锁文件落地后接线）：`audit_deps.py` 出网问
    # OSV，所以它**不进快档**（本仓"测试全离线"的铁律），mode=full 落在本地全量档与
    # `--ci`（--ci 是 full 减 CI_SKIP，而它**刻意不在 CI_SKIP**）。判据在
    # dependency-audit-allowlist.json：新出现的告警 = 红；
    # 在册豁免带"上游已给修复版本"前提，前提消失会**反过来红**（豁免不是永久通行证）。
    # 退出码 fail-closed：扫不成（断网/接口变更）退 2，门禁同样红 —— 扫不成不等于干净。
    # 2026-10-31 排程教义：走「改哪查哪」路由的趟里，这一步**按锁面改没改决定跑不跑**
    # （plan_dependency_audit；新增披露的时刻归 lock-refresh 月臂与发版全量闸），没给
    # base 的手动趟与本机全量档照跑。
    ("依赖审计", [PY, "scripts/tools/audit_deps.py"], "full"),
    # **npm 侧依赖漏洞扫描**（2026-11-01 补上）：此前这一格**只扫 Python**（pip-audit），
    # npm 侧一把尺子都没有 —— minimatch 的 DoS（GHSA-g3hv-75wg-m249，10-30 披露）在本仓
    # 躺了两天没人发现，直到 Dependabot 的**月报**把它推出来。披露是时刻发生的，
    # Dependabot 是月节奏，两者之间的窗口太长。
    # 机制与 pip 侧同款：扫锁文件、对照同一张在册豁免表、新披露 = 红、在册豁免带
    # "上游还没给修复版本"的前提（前提消失时反过来红）、fail-closed（扫不成退 2，
    # 门禁同样红 —— 扫不成不等于干净）。
    # 同样**不进快档**（出网问 advisory 库，撞"测试全离线"那条铁律），mode=full 落在
    # 本地全量档与 `--ci`。注意它强制走官方 registry：本机默认的腾讯云镜像**不实现**
    # npm 的 audit 端点（实测 `[NOT_IMPLEMENTED]`）。
    ("npm 依赖审计", [PY, "scripts/tools/audit_deps_npm.py"], "full"),
    # **密钥扫描**（审查快照（2026-10-04）#ENGI-15 ②，可选档但本仓已接）：`scan_secrets.py`
    # 包装 gitleaks，扫的是**由 git 名单圈出的影子树**（tracked + 未忽略的未跟踪 = 本次要发的
    # 那份源码；2026-10-09 订正 —— 从前这里写的是"只扫当前工作树（`--no-git`，离线可跑）"，
    # 而 `--no-git` 其实是**盘上全扫、根本不看 .gitignore**，注释与代码互相矛盾了半年）。
    # 不碰网络历史。**不进快档**（与 ① 同一条「测试全离线」
    # 铁律），mode=full 落在本地全量档与 `--ci`（--ci 是 full 减 CI_SKIP，而它**刻意不在
    # CI_SKIP**）—— 每次 push 的 CI 红线从这条起成立。退出码 fail-closed：gitleaks 装不到 /
    # 定不出名单 / 扫不成（断网）都退 2，门禁同样红 —— 扫不成不等于干净。放行判据集中在
    # `.gitleaks.toml`（本仓经 git grep 全量核查，tracked 文件里没有任何真密钥，allowlist 只为
    # 挡默认规则对良性内容：.env.example 空值、文档示例 endpoint、CI 假 token、data URL、
    # 测试 fixture 的误报）。
    ("密钥扫描", [PY, "scripts/tools/scan_secrets.py"], "full"),
    ("真机冒烟", [PY, "scripts/smoke_check.py"], "full"),
    # 「README 数字收尾」这一步已随拍板"数字移出散文"整个删除：README 不再抄数 ⇒ 没有
    # 数要"收尾"，反向断言（首屏不许有数 + 引用必须在）本就排在 `consistency` 里、不依赖
    # 覆盖率/vitest 之后才写进读数 —— R28-73 那条"晚一趟"的病灶连根没了。
]


def _git(*args: str) -> str:
    """git 查询：失败就抛（调用方按"不确定 = 保守跑"处理，绝不静默当成"没改动"）。

    `encoding="utf-8"` 不是可选的：本仓有中文文件名，git 吐出来的是 UTF-8，而 Windows 上
    `text=True` 默认按 GBK 解 —— 解码在**读子进程输出的那个线程**里抛 UnicodeDecodeError，
    主线程只会拿到一份被截断的 stdout（实测 09-25 就在 `diff --name-only` 上中招）。
    截断不是"少几行"：`_coverage_inputs_changed()` 会拿着半份清单判断要不要跑覆盖率，
    那是一次静默失效。

    `-c core.quotepath=false` 是**同一条病的另一半**（2026-10-09 由 CI 现场照出，
    run 37852226595）：这个配置在 Linux 上默认 **true**（Git for Windows 默认 false），true 时
    git 把非 ASCII 路径输出成**带双引号的八进制转义** —— `"data/lore/01-\345\237\272…"`。
    于是 `p.startswith("src/")` 对中文路径**永远判假**：改动清单里那些文件既不算"改了 src"、
    也不算"改了别的"，而是直接从判据眼里消失。`_coverage_inputs_changed()` 中招就是覆盖率被静默跳过
    （= 变弱，正是本函数上面那段注释不许发生的事）。本机复现不出来，只在 CI 上发作 ——
    关掉它对 ASCII 路径毫无影响，所以这是一处零成本的收口。
    """
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        # 60s 上限（2026-10-09）：`_git` 是全部门禁里**唯一没有超时**的 subprocess，而它跑在
        # 每一步之前（改动清单、覆盖率跳过判据、dist 同步、parity…）。git 在坏 lockfile/超大
        # 未跟踪树/凭据助手弹窗上就是能吊住不动的 —— 那正好是"每步预算都界得住，整趟却照样
        # 被杀"的形状（run 37823819338）。超时抛 TimeoutExpired，调用方各有兜底：
        # `_changed_paths` 的兜底是 None→保守全量，覆盖率跳过判据的兜底是 True→照跑覆盖率 ——
        # 全是**变慢不变弱**，而"吊死整条 job"是变没证据。
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {proc.returncode}")
    return proc.stdout


#: 覆盖率数据的**输入面**（跳过判据问的就是"这些动过没有"）。
#: 为什么不止 `src/`（2026-11-04 现形）：覆盖率量的是 src/，可那份**数据**是
#: `src/` + `tests/` + `pyproject.toml`（口径声明在那儿）共同产出的。从前判据只看
#: `src/`，于是"给某行补了用例、src 不动"这一格被跳过覆盖率，而下一步的改动行覆盖率
#: 拿**上一趟**的旧数据判它 → 红在一条已经修好的改动上，还教人"去补用例"（用例已在）。
#: 同一格的反方向更危险：删掉一支用例、src 不动 ⇒ 旧数据说"已覆盖" ⇒ **假绿**。
_COVERAGE_INPUT_PREFIXES = ("src/", "tests/")
_COVERAGE_INPUT_FILES = frozenset({"pyproject.toml"})


def _touches_coverage_inputs(paths: list[str]) -> bool:
    """这批改动路径里有没有覆盖率的输入。"""
    return any(p.startswith(_COVERAGE_INPUT_PREFIXES) or p in _COVERAGE_INPUT_FILES for p in paths)


def _coverage_inputs_changed() -> bool:
    """自**上次覆盖率实跑**以来，覆盖率的输入面有没有变。没变 ⇒ 那趟是纯重跑，可跳过。

    判据修过三个盲区，都朝"宁可多跑"一侧倒：
      * 2026-09-28：原版兜底看「最近一个提交」，于是「提交 src 改动 → 再提交一个纯 docs
        的」就把 src 的改动遮住了 —— 装前全量门禁静默跳过覆盖率，而那恰是十次打包规矩里
        唯一必须实跑它的时刻。改为记录**上次覆盖率实跑时的 HEAD**（marker 在 build/，不入库）。
      * `R28-27`（09-29）：`last == head` 那条短路从前排在查工作树**之前**，于是"改 src
        不提交再跑一次"照样返回跳过。修法是**换顺序**：工作树先算。
      * 2026-11-04：输入面从 `src/` 扩到 `src/ + tests/ + pyproject.toml`（上面那段）。
    marker 缺失（首次 / CI / 清过 build/）一律保守跑；git 挂了等任何不确定也一律 True
    —— fail-safe 不变，绝不因探测失误而悄悄削弱覆盖率安全网（具体那条线是多少见
    pyproject 的 ``fail_under``，本函数不读它）。

    扫描**复用** `_changed_paths()` 而不是自己再写一遍 `diff` + `ls-files`：从前这两处
    各写同一个扫描，`_changed_paths` 的 docstring 自称「与 `_src_changed` 同一口径」
    （那是重命名**之前**的旧名，此处保留原话以免改了名之后这句话变成无主语）—— 而
    "同一口径"当时是靠人手动维持的，正是本仓反复在抓的形状。现在口径由**调用关系**保证
    （这里只调它一次），不再靠记得。它也已经支持 `base..HEAD` 与路径归一，正是这里要的
    两种问法。
    """
    try:
        head = _git("rev-parse", "HEAD").strip()
        # 未提交（含已暂存）与未跟踪：两条都要，Vite 那类"净增新命名产物"的形状同理。
        dirty = _touches_coverage_inputs(_changed_paths())
        if COV_MARKER.exists():
            last = COV_MARKER.read_text(encoding="utf-8").strip()
            if last == head:
                return dirty  # HEAD 没动：工作树里有没有输入面改动就是全部判据
            if last:
                return dirty or _touches_coverage_inputs(_changed_paths(base=last))
        # 没有 marker（首次 / CI / 清过 build/）：保守跑一趟并从此留下基准。
        return True
    except Exception:
        return True


#: 受影响用例选择（2026-10-04 快照的 CI 压缩方案第 ⑤ 步）。
#:
#: 为什么只在改了 src/ 时挑，且**挑不出来就退回全量**：这一步买的是一分钟量级的本地反馈，
#: 代价是"少跑的那些文件里可能有一条本来会红"。所以判据全部朝保守一侧倒 ——
#: 任何一处不确定（git 查不动、改了横切面、模块找不到同名测试、挑出来的比例太高）
#: 都退回全量。这条纪律与 `_coverage_inputs_changed()` 同一条：
#: **探测失误只许让门禁更慢，不许让它更弱**。
_SRC_PREFIX = "src/rolecard_agent/"
#: 地基包：上下各层都 import 它们，"改了它只跑同名的测试"是错的（`base/paths` 一次改动
#: 就牵动装配、打包、OCR 三条线）。
_FOUNDATION_PREFIXES = ("src/rolecard_agent/base/", "src/rolecard_agent/storage/")
#: 固定常跑集：与改动无关、但守的正是"全仓性质"的那几支，且便宜（<1s）。
_ALWAYS_RUN_TESTS = ("tests/unit/test_import_floor.py",)
#: 挑出来超过这个比例就不挑了：省不下多少，还白白换来一次"我到底跑全了没有"的疑问。
_MAX_AFFECTED_SHARE = 0.6
#: **机器自己写的东西不算"你改了什么"**。`docs/gate-readings.json` 是门禁每跑完一步就写的
#: 读数文件（入库槽）：它必然出现在改动清单里，而它按规矩属于"src/ 与 tests/ 之外"⇒ 一律退回全量。
#: 实测第一趟演示就是这么退回全量的（工作树里只有它 + 一处 src 改动），也就是说
#: 没有这一格，这条特性**永远不会生效** —— 单元用例量不到，只有真跑一趟才看得见。
#: scratch 槽（`build/gate-readings-scratch.json`）在 gitignore 的 build/ 下，根本进不了
#: `git status`/`ls-files` 的清单，不用列。
_MACHINE_ARTIFACTS = frozenset({"docs/gate-readings.json"})


def _changed_paths(base: str | None = None) -> list[str]:
    """改动清单：工作树（未提交含已暂存 + 未跟踪），或给定 `base` 时问提交面。

    现在是**唯一**那份路径扫描 —— `_coverage_inputs_changed()` 与"改哪查哪"两条判据
    都调它（从前各写一遍，口径靠人维持）。`_git` 失败会抛，调用方按"不确定 = 保守"处理，
    不在这里吞掉。

    给 `base` 时换一种问法：**base..HEAD 的提交面**（2026-10-31 排程教义的 CI 形态）。
    runner 上工作树永远是干净的（代码已提交），工作树口径恒回空清单 —— "改哪查哪"
    在 CI 上只能问历史。base 解不开（浅克隆没有那个 sha）`_git` 抛，同上按全量处理。
    """
    if base:
        changed = _git("diff", "--name-only", f"{base}..HEAD").splitlines()
        return [p.strip().replace("\\", "/") for p in changed if p.strip()]
    changed = _git("diff", "--name-only", "HEAD").splitlines()
    changed += _git("ls-files", "--others", "--exclude-standard").splitlines()
    return [p.strip().replace("\\", "/") for p in changed if p.strip()]


def _test_files() -> list[str]:
    return sorted(
        str(p.relative_to(ROOT)).replace("\\", "/") for p in ROOT.glob("tests/**/test_*.py")
    )


#: 「改哪查哪」的内容面（2026-10-31 用户拍板的排程教义）：这些目录没有 `src/` 模块，
#: 后端用例不 import 它们 —— 但**有几支用例直接读它们**（openapi 面、壳产物、引用对账）。
#: 所以这一族改动不整步跳过，而是按**提及耦合**挑用例：改了 `frontend/openapi.json`
#: 就跑读它的 `test_api_surface`，改了 `docs/架构审计索引.md` 就跑对账引用的那几支。
#: 探测手法与 `select_affected` 的第二层匹配同一条：问测试文件的**内容**，不问文件名
#: （`message_view.py` 的测试叫 `test_serialize_message.py` —— 名字会骗人，import 不会）。
_AFFECTED_CONTENT_ROOTS = ("frontend/", "docs/", "shell/")


def _coupled_tests(changed: list[str], tests: list[str]) -> list[str]:
    """改动文件与测试文件的耦合探测：测试文本里出现过改动文件的**名字**或它的**根目录词**。

    根目录词那一路兜 rglob 读者（`test_frontend_contract` 遍历整个 frontend/src，不会点名
    每个文件，但它的源码里句句写着 "frontend"）。提及不到任何用例 = 这族改动与后端测试
    真的零耦合，调用方才允许 skip。太短的名字（`x.md`）不参与匹配，免得 "api" 这种
    四个字的词把每张测试都点亮；`docs`/`shell` 两个四字词是目录名，单独放行。
    """
    names = {Path(p).name for p in changed} | {p.split("/")[0] for p in changed}
    hits: list[str] = []
    for t in tests:
        path = ROOT / t
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(name in text for name in names if len(name) > 4 or name in {"docs", "shell"}):
            hits.append(t)
    return hits


def plan_backend_pytest(changed: list[str] | None, tests: list[str]) -> tuple[str, list[str], str]:
    """后端 pytest 这一步的最终形状：`("full"|"subset"|"skip", 文件清单, 为什么)`。

    三档的判据与出处：
      * **skip** —— 改动全部落在 `_AFFECTED_CONTENT_ROOTS`（frontend/docs/shell）且
        **没有任何测试文件提及**这些名字或根目录词：真零耦合才敢整步跳（CI 的 gate 臂
        与 Windows 分片都跳）。提及到一支 ⇒ subset 只跑耦合的那几支。
      * **subset** —— 只改了 `src/rolecard_agent/**.py` 与/或 `tests/**.py`，
        `select_affected` 能挑出非空清单（挑不出照旧 full，五条保守判据一字未动）。
      * **full** —— 其余一切（含 `changed is None` 的 git 失败档、空清单档）。
    与 `_coverage_inputs_changed()` 同一条铁律：**探测失误只许让门禁更慢，不许让它更弱** ——
    默认值永远是 full，skip/subset 都得"问得出且问得准"才成立。
    """
    if changed is None:
        return "full", [], "git 查询失败：不确定就保守跑"
    changed = [p for p in changed if p not in _MACHINE_ARTIFACTS]
    if not changed:
        return "full", [], "没有改动面可问（空清单不是'没东西要跑'，是'不知道'）"
    if all(p.startswith(_AFFECTED_CONTENT_ROOTS) for p in changed):
        coupled = _coupled_tests(changed, tests)
        if not coupled:
            roots = "、".join(sorted({p.split("/")[0] + "/" for p in changed}))
            return "skip", [], f"改动全在 {roots} 里，没有任何用例提及它们"
        picked = sorted(set(_ALWAYS_RUN_TESTS) | set(coupled))
        why = f"内容面改动 {len(changed)} 个文件 → 提及耦合 {len(coupled)} 支用例"
        return "subset", picked, why
    # 只改了用例自己（tests/**.py，且没碰 conftest —— conftest 是收集面的横切件）：
    # 跑被改的那几支 + 常跑集就够，整套后端在等一个没发生的 src 改动。
    only_tests = all(p.startswith("tests/") for p in changed)
    if only_tests and not any(Path(p).name == "conftest.py" for p in changed):
        # 改动清单里有**删掉**的用例文件也照样出现在 `git diff --name-only` 里 —— 把它们
        # 塞给 pytest 是收集期 "file not found" 红。按盘上枚举（`tests` 参数）过滤一遍，
        # 与 select_affected 第二层匹配的 `(ROOT / t).is_file()` 守卫同一个道理。
        present = [p for p in changed if p in set(tests)]
        if not present:
            # 只剩"删掉的文件"：没有东西可跑，而"删测试"这件事本身要全套看着才踏实
            # （别的用例可能 import 被删的那份 helper）。宁可慢，不可漏。
            return "full", [], "动的测试文件都已不在盘上（纯删除）——按全量"
        picked = sorted((set(_ALWAYS_RUN_TESTS) | set(present)) & set(tests))
        return "subset", picked, f"只动了 {len(present)} 个用例文件——跑被改的那些"
    picked, why = select_affected(changed, tests)
    if not picked:
        return "full", [], why
    return "subset", picked, why


def select_affected(changed: list[str], tests: list[str]) -> tuple[list[str], str]:
    """把改动的文件映射成"该跑哪些测试文件"；**空列表 = 退回全量**（理由写在第二项里）。

    判据按保守程度排（任一命中即全量）：
      1. 改动里有 `src/` 与 `tests/` 之外的东西（pyproject、conftest、CI 工作流…）——
         那些文件能影响整套用例的收集与运行方式；
      2. 改的是 `src/rolecard_agent/` 下的**包顶层模块**（`config.py` 这类）—— 谁都可能 import；
      3. 改的是地基包 `base/` 或 `storage/`—— 同上，只是理由更具体；
      4. 某个改动模块**找不到同名测试**（零命中）—— 这正是"宁可慢不可漏"那一句；
      5. 挑出来的文件超过全集六成 —— 省不下多少。

    这条路的产出过去**只有本地 `--fast` 用**；2026-10-31 排程教义把它推到 CI 的 push 档
    （`--affected-from <base>` 提供提交面），CI 与全量档在**没给 base** 时仍跑全套。
    读数在两种形态下都从不采信子集（见 `_write_readings` 里 `AFFECTED-SUBSET` 那一支）。
    """
    # 先摘掉机器自己写的文件（读数是门禁每步在写的，不是"你在改的代码"）。
    changed = [p for p in changed if p not in _MACHINE_ARTIFACTS]
    src = sorted(p for p in changed if p.startswith(_SRC_PREFIX) and p.endswith(".py"))
    if not src:
        return [], "工作树里没有 src/ 的改动（受影响选择只在改了 src/ 时生效）"
    outside = sorted(
        p for p in changed if not p.startswith(_SRC_PREFIX) and not p.startswith("tests/")
    )
    if outside:
        return [], f"改动里有 src/ 与 tests/ 之外的文件（{outside[0]}）—— 横切面，全量"
    # `src/rolecard_agent/<mod>.py` 只有两段斜杠；再深一层才是子包里的模块。
    shallow = [p for p in src if p.count("/") == 2]
    if shallow:
        return [], f"改的是 {shallow[0]}（包顶层模块，谁都可能 import）—— 全量"
    foundation = [p for p in src if p.startswith(_FOUNDATION_PREFIXES)]
    if foundation:
        return [], f"改的是 {foundation[0]}（地基包，上下各层都 import）—— 全量"
    picked: set[str] = set(_ALWAYS_RUN_TESTS)
    for path in src:
        stem = Path(path).stem
        hits = [t for t in tests if stem in Path(t).name]
        if not hits:
            # 2026-10-10 补的第二层匹配（用户问"为什么小修一次这么慢"后量的）：词干同名
            # 覆盖不了"模块名与测试名不同形"的那一族 —— 实测 148 个 src 模块里 62 个
            # 命中不了（`message_view.py` 的测试叫 `test_serialize_message.py`，全文里
            # 明明 import 着它）。先按**内容**问一遍：哪个测试文件 import 了改动的模块
            # （import 语句里带着完整模块路径，比文件名诚实）；有就跑那些，仍然零才退全量。
            # import 语义里没有 `src.` 前缀（PYTHONPATH 指到 src/ 里面）—— 不剥掉这个
            # 前缀内容匹配永远 False（我在取证探针里已经犯过一次一模一样的错，这次别再犯）。
            dotted = path.removesuffix(".py").replace("/", ".").removeprefix("src.")
            hits = [
                t
                for t in tests
                # 存在性守卫：`_TESTS` 可能是**用例手喂的假清单**（test_gate_affected 就
                # 这么喂），盘上没有那份文件时读不得也不算命中 —— 那条用例钉的判据
                # （零命中退全量）必须原样成立。
                if (ROOT / t).is_file()
                and dotted in (ROOT / t).read_text(encoding="utf-8", errors="replace")
            ]
            if not hits:
                return [], f"{path} 找不到同名测试（映射零命中）—— 宁可慢不可漏，全量"
        picked.update(hits)
    # 改到的测试文件本身一定要跑（按词干匹配可能匹配不到它自己，例如改了
    # `test_ocr_bundled_worker.py` 而没改任何 `ocr*` 模块）。
    picked.update(p for p in changed if p.startswith("tests/") and p.endswith(".py"))
    chosen = sorted(picked)
    if len(chosen) > len(tests) * _MAX_AFFECTED_SHARE:
        return [], f"映射出 {len(chosen)}/{len(tests)} 个文件，省不下多少 —— 全量"
    return chosen, f"改了 {len(src)} 个模块 → 跑 {len(chosen)}/{len(tests)} 个测试文件"


def _affected_pytest_command(base: list[str], changed: list[str] | None) -> tuple[list[str], str]:
    """快档那趟 pytest 的命令：能挑就挑（并在输出里留下 `AFFECTED-SUBSET` 记号）。

    `changed` 由 `main()` 在**开跑之前**取一次（`None` = 没取到）。不在这里现取，是因为
    门禁自己每跑完一步就往读数文件里写 —— 边跑边取会把机器刚写的文件读成"你改的东西"。

    skip 档由调用方（`_resolve`）先问 `plan_backend_pytest` 拦下；这里只处理 full/subset。
    """
    kind, picked, why = plan_backend_pytest(changed, _test_files())
    if kind == "subset" and picked:
        return [*base, "--affected-subset", *picked], f"受影响子集：{why}"
    if kind == "skip":
        # 调用方本该先拦下 skip；走到这里按"没拦成"处理 —— 保守跑全量，绝不当"跳过"执行。
        return base, f"全量（skip 档不该走到命令拼装：{why}）"
    return base, f"全量（{why}）"


def plan_dependency_audit(changed: list[str] | None) -> tuple[bool, str]:
    """依赖审计这一步要不要跑：`(跑?, 为什么)`（2026-10-31 排程教义的"改哪查哪"半边）。

    OSV 问的是**锁面**（requirements/**.lock|.txt + pyproject 的 extras + 约束文件）上
    那些版本的漏洞状态 —— 依赖声明一个字没改，答案就不可能变（唯一例外：OSV 数据库
    本身新增了披露，那是 lock-refresh 月臂与发版全量闸的时刻，不是每次 push 的）。
    判据与 `select_affected` 的第一条同味：**碰了锁面之外的任何文件不算数**——只要
    改动里有锁面文件就全跑（宁多跑）；问不出（changed None / 清单为空）也全跑。
    没给 `--affected-from` 的档位（本机全量、CI 手动 dispatch）不走这条路——调用方
    只在 routing 生效时问这里（与 `_pytest_routing` 同一条接线纪律）。
    """
    if changed is None:
        return True, "git 查询失败：不确定就保守跑"
    if not changed:
        return True, "没有改动面可问（空清单不是'没东西要审'，是'不知道'）"
    touched = [p for p in changed if _is_dependency_surface(p)]
    if touched:
        return True, f"锁面动过（{touched[0]} 等 {len(touched)} 个文件）"
    return False, "改动没碰任何依赖声明面（requirements/**.lock|.txt / pyproject / constraints）"


def _is_dependency_surface(path: str) -> bool:
    """一个改动文件是不是"依赖声明面"。名单与 `checks_install.LOCK_SURFACES` 同源一族：
    requirements 目录的锁与 txt、pyproject（extras 的界写在那）、config/constraints-*.txt。
    两族**判据本身**也在面内：豁免表（allowlist）改了 = 放行行为变了、审计脚本改了 =
    问法变了 —— 这两种改动恰恰最需要拿审计真跑一遍来验自己。
    """
    if path.startswith("requirements/") and (path.endswith(".lock") or path.endswith(".txt")):
        return True
    if path.startswith("config/") and "constraints" in path and path.endswith(".txt"):
        return True
    if path == "config/dependency-audit-allowlist.json":
        return True
    if path == "scripts/tools/audit_deps.py":
        return True
    # npm 侧（2026-11-01 补）：两把 npm 锁面与它们各自的 package.json（overrides 写在那）
    # 同样在面内 —— npm 锁面动过就该问一次 npm 的 advisory 库。
    if path in ("shell/package-lock.json", "frontend/package-lock.json"):
        return True
    if path in ("shell/package.json", "frontend/package.json"):
        return True
    if path == "scripts/tools/audit_deps_npm.py":
        return True
    return path == "pyproject.toml"


def _cwd_for(name: str) -> Path | None:
    """步骤跑在哪个目录按名字前缀定（比在元组里再加一个字段少一处噪声）。第一版
    我把 shell 那步写成"全局 npm run typecheck"，于是它在仓库根跑、根本没有这个
    script —— 报错的样子像"壳的类型检查挂了"，其实是步目录错了。"""
    if name.startswith("前端"):
        return ROOT / "frontend"
    if name.startswith("shell"):
        return ROOT / "shell"
    return None


#: 每一步的墙钟上限（秒）。2026-10-09 装的，根因是那两趟 **"什么都没报错"的 cancel**：
#: 一个步骤吊住不动 → runner 把整个 job 杀在预算上 → GitHub 对 cancelled job **不上传日志**
#: （run 37804463056 与 37815831250 连续两趟，现场两次都拿不回来，只能从相邻臂倒推）。
#: 挂死必须变成**这一步的红**（带 ⏱ 与点名信息、整趟照常打出汇总、日志照常上传），而不是
#: 整条 job 陪葬。数值 2026-10-27 按 P9 ② 用**CI 绿趟实测**整体收敛过一轮（见各条目注释；
#: 读数源：run 40482204044 / 40494499664 / 40492052781 三趟 `--ci` + 发布闸全量 run
#: 40469897043）：口径沿"响应模型同步"那格的先例 —— 上限 ≈ 实测热跑的 3~5 倍，冷启动
#: 抖动由余量吃，真到上限的那一步就是坏了。**预算的两个例外**：脚本内部自带硬超时的步骤
#: （依赖审计 600s / 密钥扫描 300s / 真机冒烟的健康等待），上限必须 ≥ 内部超时，否则
#: "内部超时的那条红"会被预算先掐死 —— 那种红才是带完整现场的红。
DEFAULT_STEP_TIMEOUT = 900.0
STEP_TIMEOUTS: dict[str, float] = {
    # 秒级步（实测 0.1~2.3s）：给到 60s ≈ 25×，纯粹防挂死，不是防慢。
    "ruff": 60.0,
    "依赖方向": 60.0,
    # mypy 三档：CI 热缓存 1.6~2.3s，全量档冷跑实测 21.6~26.7s（发布闸那趟）——
    # 上限按**冷跑的 7 倍**取 180：mypy 没有内部超时，慢与挂死只能靠这一层分辨。
    "mypy": 180.0,
    "mypy scripts/": 180.0,
    "mypy(linux 档)": 180.0,
    "shell typecheck": 180.0,
    # 下面四步同一个形状：一次 tsc 全量 build + 若干条纯函数读数，本机实测墙钟
    # 0.3 ~ 1.6s（cleanup 1.6 / dock 0.3 / feedback 1.4 / navigation 1.3），同档 180。
    # ⚠ **条数不在这里写**：从前这四行各写一个死数（十二、十三、十五、二十二），其中两个
    # 已经和真实读数不符（dock 实际 16、navigation 实际 24）—— 注释复制了一份本来就会变的
    # 读数，而那条读数脚本自己每次都会打印。要省字不能靠撒谎，只能靠不复制。
    # 不登记就掉进 DEFAULT 900，而"查不到 = 上限静默失效"是本仓认过的缺陷形状，不是可接受
    # 的默认（`_step_timeout` 用 `dict.get(name, DEFAULT)`，不报错）；三份名单由
    # consistency 的「gate step lists aligned」对账。
    "shell updater 清理判据": 180.0,
    "shell 桌宠趴边几何": 180.0,
    "shell 更新反馈判据": 180.0,
    "shell 导航护栏判据": 180.0,
    # pytest 快档：三趟绿 run 实测 77.4 / 82.4 / 84.2s，360 ≈ 4.3×（xdist 满载抖动那回
    # 的教训在 22c267d：慢是真实存在的形状，但 900 的上限从未被健康趟用过一半）。
    "pytest(-x, 无覆盖率)": 360.0,
    "consistency": 120.0,  # 实测 9.6~12.3s，120 ≈ 10×（断言数还会长，留足）
    "baseline --check": 120.0,  # 实测 3.0~4.3s
    # 覆盖率档只跑在全量：实测 212.3s（发布闸），900 ≈ 4.2×。
    "pytest(覆盖率)": 900.0,
    "覆盖率分模块地板": 120.0,
    "改动行覆盖率": 120.0,
    "前端 vitest": 420.0,
    "前端 eslint": 300.0,  # --cache 热跑个位数秒，冷跑 ~17s（10-26 实测）；给足首趟余量
    "前端 tsc+build": 600.0,
    "dist 入库同步": 120.0,
    # 响应模型同步从默认 900 收回（P9 ②，2026-10-26）：P1b 第二批扩了采样面
    # （28→33 端点 × 2 采样 × 每采样建一次 app）后本机实测 80.9 / 89.6s（两趟）。
    # 300s ≈ 热跑的 3.3×：冷 runner 的抖动由余量吃，再往上顶穿就是真坏。
    # （CI 读数 29.8~34.7s，与本机同量级 —— 这格的口径已被三趟绿 run 复核。）
    "响应模型同步": 300.0,
    # openapi 契约同步此前掉进默认 900（表里没这条目），实测 2.4~3.0s —— 补上条目。
    "openapi 契约同步": 120.0,
    # 脚本内部等 90s 健康 + 起停收尾：实测 3.6~4.8s，但**内部等待本身就是预算的一部分**
    # —— 健康等满 90s 的那趟是"后端起得慢"的真实形状，240 ≥ 2.6×内部等待。
    "README 可跑性": 240.0,
    "文档命令可跑性": 120.0,  # 执行臂两处 venv（~10s）+ init_db（~5s），实测 4.4~5.5s
    "随包后端 parity": 120.0,  # 实测 0.5~0.7s；120 纯防挂死（要解包比对）
    "依赖审计": 700.0,  # 脚本内 pip-audit 硬超时 600s，这里留善后余量（实测 2.5~5.7s）
    # npm 那一臂同形：`audit_deps_npm.py:87` 内部硬超时 600s，本机实测 3.8s。
    # 从前表里**没这一格**（普查 STEP_TIMEOUTS 时量出来的），于是一路掉进 DEFAULT 900 ——
    # 与「openapi 契约同步」那格的注释记的是同一族缺陷。由 consistency 的
    # 「gate step lists aligned」钉住：新增步骤忘登记 = 红，不再靠人记得。
    "npm 依赖审计": 700.0,
    "密钥扫描": 420.0,  # 脚本内 gitleaks 硬超时 300s + 首跑下载（实测 1.3~1.8s）
    "真机冒烟": 900.0,
}


def _step_timeout(name: str) -> float:
    # 快档的 pytest 那一步到 `_run` 手里时带着"｜受影响子集…"的显示后缀（`_resolve` 加的），
    # 直接查表会掉进 DEFAULT —— 查不到不报错，只是每步上限**静默失效**。先摘掉后缀再查。
    return STEP_TIMEOUTS.get(name.split("｜", 1)[0], DEFAULT_STEP_TIMEOUT)


def _timeout_note(budget: float) -> str:
    """挂死当红时补的那句 —— 它存在的意义就是**别再丢现场**：红一步带日志上传，
    而不是把整条 job 吊到预算外被杀（cancelled job 不传日志，连续两趟现场是这么丢的）。"""
    return (
        f"\n（这一步在 {budget:.0f}s 上限里没跑完 —— 按挂死当红。截止此刻的输出原样留在上方；"
        "宁可红一步，不要让整条 job 被杀后什么都不剩。）\n"
    )


def _budgeted(step_timeout: float, remaining: float | None) -> float:
    """单步真正可用的墙钟：步自身上限与**全局剩余**取小（CI 传 `--deadline-minutes`）。
    `remaining=None`（本机默认）→ 只受步上限管。下限 1s：剩余哪怕只够一步开个头，
    也要跑出一次**带日志的红**，而不是无声跳过。
    """
    if remaining is None:
        return step_timeout
    return max(min(step_timeout, remaining), 1.0)


def _remaining_seconds(started: float, deadline: float | None) -> float | None:
    """全局墙钟还剩多少秒；`deadline=None` → None（不约束）。

    住在函数里而不是散在循环里：静态并发组**进池前算一次**、串行步**开跑前各算一次**，
    两处共用这同一条"从趟开始起算"的口径，别让第二处自己再拿 `time.monotonic()` 起算。
    """
    if deadline is None:
        return None
    return max(deadline - (time.perf_counter() - started), 0.0)


#: 挂死时看门狗要能点名"此刻在跑哪一步"。runner 在 job 预算上杀进程时 GitHub 不传日志，
#: 而**步级的 timeout 管不到步骤之外的无界调用**（`_git()` 没有超时、读数落盘、导入替身
#: …）。run 37823819338 就是这么证明的：deadline 21 分钟、每步预算全界得住，job 照样被
#: 杀在 25 分钟上、现场照样丢 —— 挂死根本不在步的等待里。所以最后这道防线必须是一把
#: **独立的刀**：看门狗线程到点自己打出汇总并 `os._exit`，主线程哪怕焊死也拦不住它留现场。
_ACTIVE: set[subprocess.Popen[str]] = set()
_ACTIVE_LOCK = threading.Lock()
#: 主循环开步前写这一步的名字；看门狗读它来点名。字符串赋值在 CPython 下原子，够用。
_CURRENT: list[str] = ["（还没开步）"]


#: 看门狗结束进程的那把刀。单列成变量只为测试能换掉它 —— 默认 `os._exit` 是真必须的
#: （触发场景 = 主线程卡在无界调用上，`SystemExit` 走不到解释器），而它连正在跑本脚本的
#: pytest 一起带走，用例不换掉就没法断言"它打了什么"。
_WATCHDOG_EXIT = os._exit

#: 打现场的时间上限（秒）。到点**照样退**，见 `_arm_watchdog` 里那一段为什么这是整件事的要点。
_SCENE_BUDGET_SECONDS = 10.0


def _emit(line: str = "") -> None:
    """看门狗唯一的出口写法（单独成函数只为测试能把它换成一个会堵的替身）。"""
    print(line, flush=True)


def _arm_watchdog(started: float, deadline: float, timings: list[tuple[str, float]]) -> None:
    """到点把现场打在 stdout 上然后**自己**结束进程（退 3）。

    为什么非 `os._exit` 不可：触发场景就是主线程卡在某个无界调用上，`SystemExit` 要等主
    线程回到解释器 —— 那等于没有。

    为什么现场要放进**另一个线程里限时等**（10-09 第四趟换来的，这条是本机制的要点）：
    run 37830147312 带着 21 分钟的 deadline 照样被杀在 25 分钟，说明看门狗到点**没能退出**。
    它当时做的每件事都可能把自己卡在那儿：① `print(flush=True)` 往 runner 的日志管道写 ——
    管道没人消化就是**阻塞在 write 里**，而"打现场"这件事自己堵住，恰恰是三趟里唯一还没
    排除的形状；② 收孩子前那句惰性 import 也可能排在主线程握着的 import 锁后面。
    所以现在的形状是：**打现场尽力而为、最多等十秒，退出这条路上一个可阻塞的调用都不留**。
    宁可丢掉栈那一行，也要换来 job 自己结束 —— `failure` 会上传日志（前面已经打出的每一步
    输出、以及"此刻在跑哪一步"全都在），而等下去是 `cancelled` + 什么都没剩。
    那句惰性 import **留着**：它在一条"可以被放弃"的线程里，卡住也只是丢掉收孩子这一步，
    不再拖住退出；而上膛就取实测要 454ms、还会把 15 个 app 模块拖进门禁进程，不值。
    """
    if deadline <= 0:
        return

    def _scene() -> None:
        _emit(
            f"\n⛔ 被全局墙钟掐停（{deadline / 60:.1f} 分钟，起算于开跑第一行）。"
            f"此刻在跑：{_CURRENT[0]}"
        )
        main_id = threading.main_thread().ident
        frame = sys._current_frames().get(main_id) if main_id is not None else None
        if frame is not None:
            _emit("   主线程卡在这一行（这就是挂点，别再从相邻臂倒推）：")
            for line in traceback.format_stack(frame):
                _emit("   " + line.rstrip().replace("\n", "\n   "))
        _emit("=" * 52)
        _emit("门禁计时汇总（被掐停的这趟）")
        _emit("=" * 52)
        for name, dt in timings:
            _emit(f"  {name:24} {dt:6.1f}s")
        _emit("  ❌ 失败步骤：全局墙钟（被掐停）")

    def _kill_children() -> None:
        with _ACTIVE_LOCK:
            victims = list(_ACTIVE)
        for popen in victims:
            with contextlib.suppress(Exception):
                # 走 `_terminate_step`：它里面那句惰性 import 现在**允许**存在 —— 这条线程
                # 整个可以被放弃（join 超时就走），卡住只丢"收孩子"这一步，不再拖住退出。
                _terminate_step(popen)

    def _report_then_kill() -> None:
        """现场 + 收孩子都在**这一条**线程里 —— 它卡住也无所谓，见 `_watch`。

        顺序刻意：先打再收，收孩子会往管道回话，把证据搅浑。
        """
        _scene()
        _kill_children()

    def _watch() -> None:
        while True:
            left = deadline - (time.perf_counter() - started)
            if left <= 0:
                break
            time.sleep(min(left, 1.0))
        reporter = threading.Thread(target=_report_then_kill, name="gate-scene", daemon=True)
        reporter.start()
        reporter.join(_SCENE_BUDGET_SECONDS)
        # 下面这三行**不许有任何可能阻塞的东西**（不 print、不 import、不等锁）：这一行的
        # 唯一职责是"无论如何把进程结束掉"。前面那发 join 有超时，所以它顶多晚到十秒。
        # 现场全丢也认 —— `failure` 至少把**已经打出来的每一步输出**留下来，而等下去是
        # `cancelled` + 什么都没剩（run 37830147312 实测：带看门狗仍被杀在 25 分钟）。
        _WATCHDOG_EXIT(3)

    threading.Thread(target=_watch, name="gate-watchdog", daemon=True).start()


def _terminate_step(proc: subprocess.Popen[str]) -> None:
    """把挂死的一步**整棵树**收掉。只 `terminate()` 外壳不够 —— 本仓实测过两次"杀了外壳、
    真后端原地活着答了二十分钟"（`probe_readme_quickstart` 与 `run_api` 各一发）。实现只有
    一份（`core/tools/run.py`，POSIX 走 killpg、Windows 走 taskkill /T），这里与那两处同
    一个 src 布局写法：不假设装过。

    看门狗也用这一个函数（10-09 定过一次"上膛时就取实现"，实测代价 454ms + 把 15 个 app
    模块拖进门禁进程，撤了）—— 撤得掉的理由是形状变了：现在收孩子跑在一条**可以被放弃**
    的线程里（`_arm_watchdog` 的 join 超时），这句 import 排在主线程的 import 锁后面也只
    丢"收孩子"这一步，不再拖住退出。留孤儿的后果（下一次 push 自己会撞上）比看门狗不退出
    的后果（现场又丢一次）轻，排序就是这么定的。
    """
    sys.path.insert(0, str(ROOT / "src"))
    from rolecard_agent.core.tools.run import terminate_process_tree  # noqa: PLC0415

    terminate_process_tree(proc)


def _redirect_temp_for_children() -> None:
    """把本趟所有子进程的临时目录搬进仓内 `build/tmp/gate-<pid>`，退场时整棵清掉。

    为什么（2026-11-04 两发实测假红）：门禁在受限启动上下文里跑时，系统 `%TEMP%`
    **间歇性不可写** —— `shell updater 清理判据` 7 个臂全栽在
    `EPERM: mkdtemp '…\\AppData\\Local\\Temp\\…'`（同臂前台跑通过；把 TEMP 指进
    工作区立即 15/15 绿），下一趟 `前端 vitest` 又在**收集任何用例之前**死在
    `EPERM: open '…Temp\\vitest-coverage-*.lock'`（2.9s 退出，正常 11~35s）。两次
    红都与代码无关，只与"这个系统位置此刻可不可写"有关 —— 判据被环境掷骰子，
    就会训练人忽略红（不反映代码好坏的失败比没有检查更坏）。

    还顺手收掉一个**真**撞点（与沙箱无关）：vitest 的 coverage lock 按配置算哈希，
    而门禁会并发跑（`_write_readings` docstring 记着"我这边一次 --fast，同时另一
    次 --ci 还在跑"）—— 两趟会撞 `%TEMP%` 下同一个 lock 文件名；每趟一个 PID
    命名空间之后，这个撞点不存在了。

    为什么改**一处环境变量**就够、而不是三个 spawn 点各改一遍（不可多套逻辑）：
    `_run` 是 `{**os.environ, …}` 拷贝、`_run_captured` 与 `_git` 压根不传 env ——
    三个点都继承本进程环境，本函数改的就是它。再给某一处加 `env=` 参数，就是给
    同一决定造第二个出口。

    落 `build/` 的理由：gitignored（`git status` / `_changed_paths` / dist-sync 都
    不看它），且门禁自己就往里写（读数 scratch、覆盖率报告），可写是它的日常。
    建不成目录就**不动环境**（直接返回）：门禁不能因为"临时目录没建成"就不起跑。
    """
    base = ROOT / "build" / "tmp"
    try:
        base.mkdir(parents=True, exist_ok=True)
        # 上一趟被硬杀（job 超时 / 断电）时 atexit 没跑 ⇒ 这里只增不减，顺手清 24h
        # 前的遗骸（门禁单趟有墙钟，24h 还在的只可能是死进程的）。best-effort。
        for entry in base.iterdir():
            try:
                if (
                    entry.name.startswith("gate-")
                    and entry.is_dir()
                    and time.time() - entry.stat().st_mtime > 24 * 3600
                ):
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue  # 与死进程的清扫撞车：谁先删完都算清干净
        run = base / f"gate-{os.getpid()}"
        run.mkdir(exist_ok=True)
    except OSError:
        return
    for key in ("TMPDIR", "TEMP", "TMP"):
        os.environ[key] = str(run)
    atexit.register(shutil.rmtree, run, ignore_errors=True)


def _run_captured(
    name: str,
    cmd: list[str],
    cwd: Path | None = None,
    timeout: float | None = None,
    remaining: float | None = None,
) -> tuple[bool, float, str]:
    """并发组专用的运行器：**捕获**输出、跑完一次打出（流式打印并发会互相穿插）。

    与 `_run` 同一个返回契约（ok, 秒数, 完整输出），只是 io 模式不同。超时语义同 `_run`：
    到点红给这一步、带上截止此刻的输出，不 traceback、不吊整条 job。静态组的 `remaining`
    在**进池前算一次**（五并发共用同一个剩余预算 —— 它们本来就同时跑，不该各拿一份全额）。
    """
    print(f"\n▶ {name}（并发）", flush=True)
    t0 = time.perf_counter()
    budget = _budgeted(timeout if timeout is not None else _step_timeout(name), remaining)
    try:
        # `Popen + communicate(timeout)` 而不是 `subprocess.run(timeout=...)`：要的那个
        # 孩子句柄只有前者给得到 —— 看门狗到点要能把它收掉（`communicate` 自己会并发读
        # 两路管道，不存在主线程干等的死锁问题，这正是 `subprocess.run` 内部的做法）。
        popen = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            # **必须独立成组**：到点 `_terminate_step` 在 POSIX 上走 killpg，孩子若还住在
            # 继承来的组里，那一刀连 bash + `timeout` + gate.py 自己一起杀（2026-10-09
            # run 37842997481 的现场：起服务后 2 秒整步 SIGKILL，被杀名单里连外层 `timeout`
            # 都在）。Windows 上这条是 no-op（走 taskkill 按树），所以本机永远照不出来。
            start_new_session=os.name != "nt",
        )
        with _ACTIVE_LOCK:
            _ACTIVE.add(popen)
        stdout: str | None = None
        stderr: str | None = None
        try:
            stdout, stderr = popen.communicate(timeout=budget)
        except subprocess.TimeoutExpired:
            # communicate 超时后孩子还活着；先收树再二次 communicate 把管道里的余货清掉。
            _terminate_step(popen)
            with contextlib.suppress(Exception):
                stdout, stderr = popen.communicate(timeout=15)
            dt = time.perf_counter() - t0
            partial = (stdout or "") if isinstance(stdout, str) else ""
            output = partial + _timeout_note(budget)
            print(output, end="", flush=True)
            print(f"  ⏱ {name}: {dt:.1f}s ❌（步超时上限 {budget:.0f}s）", flush=True)
            return False, dt, output
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE.discard(popen)
    except OSError as exc:  # 命令本身起不来（找不到解释器之类）—— 也算这一步的红
        dt = time.perf_counter() - t0
        print(f"  ⏱ {name}: {dt:.1f}s ❌（起不来：{exc}）", flush=True)
        return False, dt, f"起不来：{exc}\n"
    dt = time.perf_counter() - t0
    output = (stdout or "") + (stderr or "")
    code = popen.returncode
    print(output, end="", flush=True)
    print(f"  ⏱ {name}: {dt:.1f}s {'✅' if code == 0 else '❌'}", flush=True)
    return code == 0, dt, output


def _run(
    name: str,
    cmd: list[str],
    cwd: Path | None = None,
    timeout: float | None = None,
    remaining: float | None = None,
) -> tuple[bool, float, str]:
    """跑一步，返回 (是否通过, 秒数, 该步的完整输出)。

    输出**边跑边打在控制台上，同时留一份在内存里**（第三个返回值）—— 留这一份只为了
    一件事：把 README 首屏那几个数变成"这一步刚才量出来的"，而不是"某人上次手抄的"。
    流式打印不能丢（长步骤静默几分钟会被当成挂死），所以自己按行读而不是 capture_output。

    `remaining` 是**全局剩余**（`--deadline-minutes` 设的墙钟；None = 不约束）。步的预算取
    `_budgeted(步上限, remaining)`：就算每一步都在自己的上限里慢慢走，总量也不许越过 runner
    预算（那两次"什么都没报错的 cancel"就是这么烧掉的 —— 预算死在 job 上时 GitHub 不传日志，
    现场没了；预算死在步上时这是一次带日志的红）。到点**整棵树**收掉（只 terminate 外壳是
    本仓实测过两次的孤儿后端形状），已打出的输出原样保留。
    """
    print(f"\n▶ {name}", flush=True)
    t0 = time.perf_counter()
    budget = _budgeted(timeout if timeout is not None else _step_timeout(name), remaining)
    collected: list[str] = []
    timed_out = False
    _CURRENT[0] = name.split("｜", 1)[0]  # 看门狗点名用（快档那步带显示后缀，摘掉）
    # 子进程的 stdout 编码锁成 UTF-8（2026-10-10 根目录整理那一轮顺手收口）：我们按
    # `encoding="utf-8"` 读（本仓文件名全是中文，git/pytest 的输出都是 UTF-8），但子进程自己
    # 的 stdout 编码跟着**它的**控制台走 —— GBK 控制台上的 `python -c "print('中文')"` 吐的是
    # GBK 字节，被这边按 UTF-8 解就成了每字一个替换符，"挂死前留现场"那段输出变成乱码
    # （test_gate_step_timeout 在干净 HEAD 上就能复现）。PYTHONIOENCODING 对 python/pytest
    # 子进程一把锁死；对 node 等非 python 步骤是无害的未知变量。
    step_env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else str(ROOT),
        env=step_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        # 同上：这条也是会走 `_terminate_step`（killpg）的孩子，必须自己成组。
        start_new_session=os.name != "nt",
    ) as proc:
        with _ACTIVE_LOCK:
            _ACTIVE.add(proc)  # 挂死时看门狗要能收掉**活着的孩子**，不是只退自己

        # 读流必须与等待**并发**。主线程 `wait(timeout)` 而没人读管道 = 经典死锁：子进程
        # 写满几 KB 的管道缓冲后阻塞在 write 上，wait 会**把超时当挂死等到点** —— pytest 那
        # 一步的输出远超管道容量，这把尺子会把正常慢读成挂死。读泵放线程里，主线程只持 deadline。
        def _pump() -> None:
            for line in proc.stdout or ():
                print(line, end="", flush=True)
                collected.append(line)

        reader = threading.Thread(target=_pump, daemon=True)
        reader.start()
        code: int | None
        try:
            code = proc.wait(timeout=budget)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_step(proc)  # 整棵树：外壳收了、真后端原地活着是本仓实测过两次的孤儿形状
            code = -1
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE.discard(proc)
        # 到点后管道的 EOF 由杀进程树保证；join 给足 10s，读不完的部分随 daemon 线程收。
        reader.join(timeout=10.0)
    dt = time.perf_counter() - t0
    if timed_out:
        note = _timeout_note(budget)
        print(note, end="", flush=True)
        collected.append(note)
        print(f"  ⏱ {name}: {dt:.1f}s ❌（步超时上限 {budget:.0f}s）", flush=True)
        return False, dt, "".join(collected)
    print(f"  ⏱ {name}: {dt:.1f}s {'✅' if code == 0 else '❌'}", flush=True)
    return code == 0, dt, "".join(collected)


def _for_display(path: Path) -> str:
    """读数文件在屏幕上怎么称呼：能相对仓库根就用相对路径，**跨盘符就用绝对路径**。

    为什么不是直接 `os.path.relpath`：Windows 上两个盘之间没有相对路径可言，`relpath` 抛
    `ValueError`（不是 `OSError`）—— 而这一句住在"写不了读数不该让门禁失败"那个 `try` 里，
    兜的偏偏只有 `OSError`。CI 的 Windows 臂就是这么红的：runner 的检出在 `D:`、临时目录在
    `C:`，于是一句**纯打印**把整趟用例带崩（2026-10-08 实测，本机照不出：仓库与 temp 同盘）。
    这条路径本来就是"给人看一眼写在哪"的，展示不了相对形状就退回绝对形状 —— 它没有任何
    一句是在判据上，不值得为它把门禁弄红。
    """
    try:
        return os.path.relpath(path, ROOT)
    except ValueError:
        return str(path)


def _readings_paths() -> tuple[Path, Path]:
    """读数**两槽**的落点：入库槽（慢数）在前，scratch 槽（快数）在后。

    分槽的判据只有一条 —— **这格数多久变一次**（哪些键归哪槽见 `_write_readings` 的
    `slot_of`）。这是拍板"数字移出散文"的另一半：README 改成引用不抄数之后，若读数本身
    还整份入库，快档每跑一趟（head、用例数、各自的 `_at` 必刷新）工作树照样每轮弄脏、
    纯数字提交照旧 —— 实测一个会话 13+ 笔"读数收尾"，其中不少是把一个还对的数改成另一个
    还对的数。所以快家当搬去 gitignore 的 scratch，覆盖率家族（只有全量档量它、src 没动时
    整步跳过）留下入库 —— 它才是"入库不吵"的。

    入库槽**入库**的理由（09-30 第六条规矩）：尺子的判据里不许有 gitignore 的东西 —— 判据
    读到暂存区，问的就不再是"这格数是不是真的"，而是"这台机器上有没有这个文件"；放 `docs/`
    而不是 `build/` 只为了干净克隆里它必须在（README 链接它，`coverage-threshold` 尺子读它）。

    但 **runner 上不许写入库那份**（10-01 那发 CI 红换来的，`R28-74`）：覆盖率是**按平台**
    的数 —— 本机 win32 与 GitHub 的 Linux runner 各量各的（win32/posix 那两条分支各自执行
    不了对方的行），让第二个机器覆盖入库那份，等于两份都对的数互相把对方判成漂移。所以
    `GATE_READINGS_SCRATCH=1`（ci.yml 里设）时入库槽落点换成 gitignore 的 `build/`：runner
    照样量、照样在自己那趟里自我比对，只是不碰共同记录。scratch 槽永远在 `build/` ——
    它存在的意义就是不入库。
    """
    if os.environ.get("GATE_READINGS_SCRATCH"):
        committed = ROOT / "build" / "gate-readings.json"
    else:
        committed = ROOT / "docs" / "gate-readings.json"
    return committed, ROOT / "build" / "gate-readings-scratch.json"


#: 入库槽（覆盖率家族；README 链接它，`coverage-threshold` 那条尺子读它）与
#: scratch 槽（后端/前端用例数、head 与各自的记号 —— 本机的"上一趟量到了什么"）。
READINGS, READINGS_SCRATCH = _readings_paths()
_READING_PATTERNS = {
    # (读哪个步骤, 正则, 存成什么名)
    "pytest(-x, 无覆盖率)": (r"(\d+) passed", "backend_tests"),
    "pytest(覆盖率)": (r"Total coverage:\s*([\d.]+)%", "coverage_percent"),
    "前端 vitest": (r"Tests\s+(\d+) passed", "frontend_tests"),
    # **一致性那把尺子有几条，不在这里读，也不在 README 抄**（10-01 撞到的自指）：那 45 条里
    # 含"比对 README 这一条"自己 —— README 一漂就有一条红，读到的"过了几条"立刻少 1，于是那句
    # 数变成两处错；把它改对，下一趟又回到原值。就算改读 `passed + failed` 也还在打转：
    # 那个键只在**全绿的那一趟**才写得动（红了就不写，见 `_write_readings`），而它红的原因恰恰是
    # 它自己。所以这一格退回它本来该在的地方 —— 门禁输出，散文不抄（`docs/开发流程.md` 那条规矩）。
}


#: 读 ANSI/VT 转义序列。读正则**前先剥色**：vitest 即便输出被 pipe 也照样上色，那行
#: `Tests  336 passed` 在字节上是 `\x1b[2m Tests \x1b[22m \x1b[1m\x1b[32m336 passed\x1b[39m…`，
#: 于是"数字前有两个空格"这种写法永远读不到（10-01 实测：`--only 前端` 跑完落的是
#: `frontend_tests_unreadable`）。颜色是呈现层的事，读数不该依赖它。
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _load_slot(path: Path) -> dict[str, object]:
    """读一个槽的现值；坏了当没有 —— 下一次整份重写，不跟它争。"""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return dict(loaded) if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_readings(outputs: dict[str, str], ok: bool) -> None:
    """把这一步量到的数**分槽**并进两份读数文件（落点见 `_readings_paths`）。

    分槽是拍板"数字移出散文"的另一半：README 那头改成引用不抄数之后，这一头的键按
    "多久变一次"分两家 —— 覆盖率家族住**入库槽**（README 链接它、`coverage-threshold`
    尺子读它），后端/前端用例数与 head 住 **scratch 槽**。住在入库文件里的快数，每刷新
    一次就是一笔纯数字提交；搬走之后，入库槽只在全量档真的重量了覆盖率时才动，工作树
    平时是干净的。scratch 槽没有机器读者（拿读数比 README 的旧尺子已随对读时期退役），
    它就是本机的"上一趟量到了什么"。

    **红了就没有读数**：一条失败的 pytest 那一步照样打 `1 failed, 957 passed in 158.34s`，
    同一个正则会乐呵呵把那半截跑完的 957 读走 —— 实测 10-01：一次 chroma 偶发失败把
    `backend_tests` 从 1326 洗成 957。所以红跑**不写值**、也不打"没量到"的记号（那一步
    确实跑了、也确实有汇总行，问题不在输出格式上）——**但要留下"这一步红过"这个事实**
    （`R102-36` 半条，10-03 收）：从前的红跑静默退场，旧读数被钉在原地而**没有任何一格
    说明最近一趟是红的**。记号是 `<key>_red_at`；只有等这个键再量到新值（绿跑）才清掉
    它 —— 红被绿取代才算翻篇。

    调用点是**一步一份**（每步跑完立刻并一次，不是整趟结束再一起写）：一趟中途断掉，
    前几步量到的数已经落盘，不用整趟白跑陪葬。"consistency 与读数的先后"那层关系随
    对读尺子退役一并消失 —— 它不再读这里写的任何键；`coverage-threshold` 读的覆盖率
    排在它**后面**才量，那格的当趟拦阻由 pytest 自己的 `fail_under` 负责（读数 ≥ 阈值
    那条尺子退为下一趟的复核，晚一趟的缝隙有人兜底）。

    第三类是**绿了但量不到**（10-04 撞出来的）：chroma 偶发命中在册签名时二跑取证、按未知
    放行（`pytest_with_evidence.py` 的 FLAKY-RECORDED），但首跑带 `-x` 已截断、二跑只跑
    子集 —— 全量那条汇总行这趟根本没打出来。读数机如果照常取匹配，会把子集的数（实测 32）
    写进去。这一档的处理是"不写这个键"：旧值连旧 `_at` 一起留着（诚实性在时间戳上），
    下一趟干净绿跑刷新；head 照常更新 —— 这一步确实绿了。受影响子集（AFFECTED-SUBSET）
    完全同一处理 —— 同族现场已经出过一次，加"受影响选择"不许顺手制造第二个。

    **合并而不是整体覆盖** —— 第一版是覆盖，当场就撞出后果：门禁会并发跑（我这边一次
    `--fast`，同时另一次 `--ci` 还在跑），后写那趟没量覆盖率那个键，于是把先写那趟的读数
    **整份抹掉**。"只写我量到的"这件事，只有落成合并才成立。

    每个键带自己的测量时刻（`<key>_at`）：覆盖率来自 full/ci 那趟、后端测试数本趟就有，
    两件事不该共用一个时间戳。
    """
    committed = _load_slot(READINGS)
    scratch = _load_slot(READINGS_SCRATCH)
    slots: dict[Path, dict[str, object]] = {READINGS: committed, READINGS_SCRATCH: scratch}
    added: dict[Path, list[str]] = {READINGS: [], READINGS_SCRATCH: []}

    def slot_of(key: str) -> Path:
        # 一格数住哪个槽，判据只有"多久变一次"（见 `_readings_paths`）：快档每跑一趟都要
        # 刷新的（用例数与 head，连带各自的 `_at`/记号）落 scratch，其余（覆盖率家族）入库。
        if key == "head" or key.startswith(("backend_tests", "frontend_tests")):
            return READINGS_SCRATCH
        return READINGS

    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
    if not ok:
        # 红跑：不写值、不碰 head，只给这一步的键落"红过"记号（合并写盘，见 docstring）。
        for step, (_pattern, key) in _READING_PATTERNS.items():
            if step in outputs:
                path = slot_of(f"{key}_red_at")
                slots[path][f"{key}_red_at"] = stamp
                added[path].append(f"{key}（红）")
    else:
        slots[READINGS_SCRATCH]["head"] = _git("rev-parse", "HEAD").strip()[:12]
        for step, (pattern, key) in _READING_PATTERNS.items():
            if step not in outputs:
                continue  # 这一趟没跑那一步（档位不含它，或前一步红了就停）：不判、也不抹旧读数
            path = slot_of(key)
            data = slots[path]
            stripped = _ANSI.sub("", outputs[step])
            if "FLAKY-RECORDED" in stripped:
                # **取证放行的那趟量不到这个键**：首跑带 `-x`、偶发即截断（`1 failed,
                # 1139 passed` 不是全量），二跑只重跑命中在册签名的那几个文件（`32 passed`
                # 是子集）—— 两行都读不得（10-04 实测把 backend_tests 洗成 32）。全量没
                # 跑完 = 这一趟没量到：旧值与旧 `_at` 原样留着，也不打"没量到"的记号 ——
                # 这一步绿了，只是这个键这趟没数。`head` 照常更新（见上）。
                added[path].append(f"{key}（取证放行未量，沿用上一趟）")
                continue
            if "AFFECTED-SUBSET" in stripped:
                # 受影响子集跑：这一趟只跑了一部分文件，`N passed` 当然不是全套的数。
                # 与取证放行**同一处理**（不写值、不碰 `_at`，下一趟干净的绿跑自然刷新）。
                added[path].append(f"{key}（受影响子集未量，沿用上一趟）")
                continue
            hits = re.findall(pattern, stripped)
            if not hits:
                # **跑过却没量到**是另一件事，而且是有信息量的那一件：这一步的輸出格式变了
                # （或它的命令行参数把汇总行吞了）。落下记号 —— 少一个键必须比多一个键响，
                # 第一版就是少一个 `backend_tests` 键而全绿，那个数从此没人看。
                data[f"{key}_unreadable"] = stamp
                continue
            data[key] = hits[-1]
            data[f"{key}_at"] = stamp
            data.pop(f"{key}_unreadable", None)
            data.pop(f"{key}_red_at", None)  # 绿跑量到新值：红被取代，记号清掉
            added[path].append(key)
            if key == "coverage_percent":
                # 覆盖率是**按平台**的数（runner 的 Linux 与本机 win32 各执行不了对方那半条分支），
                # 所以这个键必须带着"是哪台机器量的"，否则另一台机器的数会被读成"覆盖率掉了"。
                data["coverage_platform"] = sys.platform
                # README 的覆盖率徽章（shields endpoint 格式）在同一现场生成 —— 与 gate-readings
                # 共命运：只有真量到才刷新，红的/子集的/取证放行的趟都不碰它。它**只在本机全量档**
                # 落入库槽（scratch 槽是 runner 的，公开 badge 的数来自入库那台）。
                # `hits[-1]` 是 str（float() 在这吃它没问题）；从 `data[key]` 取会拿到 object
                # 类型（CI 冷缓存 mypy 实测，2026-10-09）。
                if path is READINGS:
                    coverage_value = hits[-1]
                    badge = {
                        "schemaVersion": 1,
                        "label": "coverage",
                        "message": f"{coverage_value}%",
                        "color": "brightgreen" if float(coverage_value) >= 90.0 else "yellow",
                    }
                    # 落点**派生自入库槽**（`path.with_name`），不是再写一遍 `ROOT/"docs"`：
                    # 从前这里硬编码第二个"入库位置"，于是同一个目录事实有两处声明 ——
                    # 测试把 `READINGS` stub 到 tmp 之后，读数机老老实实落 tmp，badge 却
                    # 照写生产文件（2026-11-04 哨兵实验：单跑 `test_gate_readings.py` 把
                    # 装机 badge 从 99.99% 改成夹具的 91.89%，而 gate-readings.json 安然
                    # 不动 ⇒ 两个本该同现场生成的数互相矛盾）。
                    # `test_the_badge_follows_the_stubbed_slot_and_never_the_producing_tree`
                    # 钉的就是这一条。顺带修掉 runner 那一格：`GATE_READINGS_SCRATCH=1` 时
                    # 入库槽落 `build/`，badge 现在跟着落 `build/` —— 覆盖率是按平台的数
                    # （`R28-74`），Linux runner 本就不该覆盖本机那枚公开徽章。
                    (path.with_name("coverage-badge.json")).write_text(
                        json.dumps(badge, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                        newline="\n",
                    )

    for path, data, notes in (
        (READINGS, committed, added[READINGS]),
        (READINGS_SCRATCH, scratch, added[READINGS_SCRATCH]),
    ):
        payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        try:
            unchanged = path.exists() and path.read_text(encoding="utf-8") == payload
            if not unchanged and (data or path.exists()):
                # 内容没变就不重写；**空槽且盘上没有**也不写 —— 这一趟一步快数都没量到时
                # （比如 --only ruff 的绿跑，head 都没轮到），不该凭空落一份 "{}" 出来。
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(payload, encoding="utf-8", newline="\n")
            if notes:
                what = "读数已并入" if ok else "红跑留痕已记下"
                print(f"  {what} {_for_display(path)}：{', '.join(notes)}", flush=True)
        except OSError as exc:  # 写不了读数不该让门禁失败
            print(f"  （读数没落盘：{exc}）", flush=True)


# CI 档跳过的步骤：要么要 node/浏览器/真机环境（前端与壳各有专属 job、冒烟要本机 Chrome），
# "dist 入库同步"在 CI 上由 frontend job 跑**同一个脚本**（那个 job 才装 node、才真的重建）；
# 覆盖率档自 2026-10-04 起也跳过（审查快照的 CI 门禁条目 + 用户拍板）：此前 --ci 把 fast 与
# coverage **两趟** pytest 全跑（同一套 1490 条用例每次 push 重复一遍），正是 CI 门禁臂两次
# 顶穿 20 分钟的直接构成。现在 CI 只留单趟（无覆盖率），覆盖率档移到本机全量档与夜间臂。
# 名单而不是标志位：加一步新检查时默认进 CI，除非在这里点名跳过 —— 漏跑的代价比多跑大。
CI_SKIP = frozenset(
    {
        "shell typecheck",
        # 与 shell typecheck 同一条理由：要 node + 先 build（tsc 出 out/），gate --ci 那趟
        # 不装 node；由 frontend job 里紧邻「壳 typecheck」的那一步跑同一个 npm script。
        "shell updater 清理判据",
        # 与 shell typecheck 同一条理由：要 node + 先 build（tsc 出 out/）。桌宠趴边几何那步
        # 跑的是同一个 npm script（`npm run test:dock`），由 frontend job 里那块一起跑。
        "shell 桌宠趴边几何",
        # 与上两条同一条理由：要 node + 先 build。这一步的 npm script
        # （`npm run test:feedback`）由 frontend job 里那块一起跑。
        "shell 更新反馈判据",
        # 与上几条同一条理由：要 node + 先 build。npm script 是 `npm run test:navigation`，
        # 由 frontend job 里那块一起跑（A-2 那支防的是"整包不可用"，最该在 CI 上有位）。
        "shell 导航护栏判据",
        # 与 shell typecheck 同一条理由：要 **node**（npm audit 问 advisory 库），
        # 而 gate --ci 那趟不装 node；由 frontend job 里紧邻「壳 typecheck」的那一步
        # 跑同一个脚本（`scripts/tools/audit_deps_npm.py`）。
        "npm 依赖审计",
        "前端 vitest",
        "前端 eslint",
        "前端 tsc+build",
        "dist 入库同步",
        "真机冒烟",
        "pytest(覆盖率)",
        "覆盖率分模块地板",
        "改动行覆盖率",
    }
)


def main() -> int:
    parser = argparse.ArgumentParser(description="分层门禁（带每步计时）")
    # `--fast` 与 `--ci` 互斥（报告 P1-2）：两者同给时，`_will_run` 会把 CI_SKIP 先减掉、
    # 再被 --fast 按档位过滤 —— 结果是既不是快档也不是 CI 档的第三种行为，且没有任何提示。
    # 显式互斥之后，同给是一个**用法错误**（argparse 退出码 2 + 一句人话），不是静默叠加。
    level = parser.add_mutually_exclusive_group()
    level.add_argument(
        "--fast",
        action="store_true",
        help="只跑快速层（本机实测约 2 分钟，见文件头实测记录）",
    )
    level.add_argument(
        "--ci",
        action="store_true",
        help="CI 档：全量层但跳过需要 node/浏览器/真机/覆盖率档的步骤（单趟 pytest，无覆盖率）",
    )
    parser.add_argument(
        "--only",
        metavar="步骤名子串",
        help="只跑名字含这个子串的步骤：补读一个数时不必等整趟（读数是按键合并的）",
    )
    parser.add_argument(
        "--full-tests",
        action="store_true",
        help="快档也跑全套用例（关掉受影响选择；提交前那趟建议带上）",
    )
    parser.add_argument(
        "--affected-from",
        metavar="BASE",
        default=None,
        help="改动面改问 `BASE..HEAD` 的提交清单（CI 用；runner 上工作树恒干净，"
        "工作树口径永远问不出东西）。给了它 --ci 档也走「改哪查哪」路由：只动 src 深"
        "模块→受影响子集，只动 frontend/docs/shell→提及耦合的那几支（没人提及→整步跳），"
        "问不出→全量。不给（本机默认）→ 只 --fast 生效，--ci/全量跑全套——与从前一致。",
    )
    parser.add_argument(
        "--deadline-minutes",
        type=float,
        default=None,
        help="整趟的墙钟预算：到点前门禁自己收摊并报红（CI 传 runner timeout 减几分钟）。"
        "存在的理由：runner 杀 job 时 GitHub **不上传日志** —— 连续两趟挂死的现场就是这么丢的；"
        "死在自己的 deadline 上则是一次**带完整汇总的红**。不设 = 只受每步上限管（本机默认）。",
    )
    parser.add_argument(
        "--pytest-plan",
        metavar="BASE",
        default=None,
        help="只回答一个问题不跑东西：BASE..HEAD 这组改动下，后端 pytest 该跑 full、"
        "subset 还是 skip。打印 `<kind>\\t<文件清单>\\t<为什么>`（制表符三段）后退出 0 —— "
        "CI 的 changes 臂与 gate 步问的是**同一份判据**（本文件 plan_backend_pytest），"
        "不在 YAML 里抄第二份名单。",
    )
    args = parser.parse_args()

    # 子进程的临时目录要在**第一个 spawn 之前**定下来（下面 `--pytest-plan` 那支的
    # `_git` 与正常路径的 `_changed_paths` 都算第一个 spawn）。只改这一处就覆盖
    # 三个 spawn 点（它们全继承本进程环境，见 `_redirect_temp_for_children` 的 docstring）。
    _redirect_temp_for_children()

    if args.pytest_plan:
        try:
            changed = _changed_paths(base=args.pytest_plan)
        except Exception:
            changed = None
        kind, picked, why = plan_backend_pytest(changed, _test_files())
        # 三段制表符：CI 的 changes 臂按 `IFS=$'\t' read` 拆。文件清单给 Windows 分片用
        # （`--shard i/4 --affected-subset <files>`，交集语义在 pytest_with_evidence 里收口）。
        print(f"{kind}\t{' '.join(picked)}\t{why}", flush=True)
        return 0

    # 墙钟从 `main()` 的第一行起算，**排在第一个 git 调用之前**：从前 `started` 在这里往下
    # 四十行（守卫、读数键检查之后），于是 `_changed_paths()` 那第一批 `_git()` —— 全门禁里
    # 唯一没有超时的 subprocess —— 整个跑在预算外。run 37823819338 的"每步预算都界得住、
    # 趟却照样被杀在 25 分钟"就是这么留出门缝的。现在看门狗先上膛，后面任何无界卡死都会
    # 换来一次**带主线程栈的红**。
    timings: list[tuple[str, float]] = []
    failures: list[str] = []
    started = time.perf_counter()
    # 全局墙钟的**总秒数**（`--deadline-minutes` 没设 = None = 不约束，本机默认只受每步上限
    # 管）。它存在只为一件事：runner 杀 job 时 GitHub **不上传日志**（连续两趟挂死的现场就
    # 是这么丢的），而这趟自己到点收摊会打出**完整汇总 + 失败步骤点名** —— 现场留得下来。
    # 之后所有步共用 `_remaining_seconds(started, deadline)` 这一条口径，别让第二处自己起表。
    deadline = args.deadline_minutes * 60.0 if args.deadline_minutes else None
    if deadline is not None:
        _arm_watchdog(started, deadline, timings)

    # 受影响选择的改动清单：**开跑前**取一次。门禁自己每跑完一步就往读数槽写读数（入库
    # 那份 `docs/gate-readings.json`；scratch 槽在 gitignore 的 build/ 下、进不了清单），
    # 边跑边取会把机器刚写的文件当成"你改的东西"（实测第一趟演示就是这么退回全量的）。
    # 取不到（不是 git 工作树、git 挂了）记 None —— 下游按"不确定 = 全量"处理。
    # `--affected-from BASE` 时问的是提交面（CI：工作树恒干净，见 _changed_paths 的 base 支）。
    try:
        _changed_at_start: list[str] | None = _changed_paths(base=args.affected_from)
    except Exception:
        _changed_at_start = None

    # 「改哪查哪」的生效面（2026-10-31 排程教义）：--ci 档要 `--affected-from` 给得出
    # 提交面才路由（没给 = 与从前逐字一致：全套）；--fast 档本机照旧认工作树。
    # 这份结果给**循环的 skip 判定**用；命令拼装走 `_affected_pytest_command`（另一处
    # 对同一份 `_changed_at_start` 的纯函数调用 —— 输入只取一次，两问必同答）。
    _pytest_routing: tuple[str, list[str], str] | None = None
    # 依赖审计的默认=跑：只有路由生效（--ci+--affected-from 或本机 --fast）才问判据。
    _dep_audit_runs: bool = True
    _dep_audit_why = "没走「改哪查哪」路由：照跑"
    if (args.ci and args.affected_from) or (args.fast and not args.full_tests):
        _pytest_routing = plan_backend_pytest(_changed_at_start, _test_files())
        _dep_audit_runs, _dep_audit_why = plan_dependency_audit(_changed_at_start)

    # 读数的键按**步骤名**挂钩，而步骤名会改（改名/合并/删步）：写错的键从此永不命中，
    # 却长得像"这一趟没跑那一步"（见 _write_readings）—— 于是一条读数静静消失、门禁照绿。
    # 这一步先挡住，比事后从 README 的数不对倒查回来便宜得多。
    unknown_patterns = sorted(set(_READING_PATTERNS) - {name for name, _, _ in STEPS})
    if unknown_patterns:
        print(f"❌ _READING_PATTERNS 引用了不存在的步骤：{unknown_patterns}", flush=True)
        return 2

    # 同一个形状的第二格（10-02 轮 `R102-38`）：`--only` 的子串打错时循环一步都不进，
    # 而末尾那句"✅ 全部通过"只看 `failures` —— 于是**零步也报绿**。补读一个数的人
    # 拿到的是"绿"，实际什么都没跑，比红贵得多。
    #
    # 同族第三格（10-03 终局序列当场撞出）：子串**命中**了名字，但那一步被档位过滤
    # （`pytest(-x, 无覆盖率)` 是 fast 档，默认 full 档不带它）—— 循环照样一步不进、
    # 照样报绿。实测：`gate.py --only "pytest(-x"` 0.0s 打出"✅ 全部通过"、退出 0。
    # 修法不是再补一个条件，而是让守卫与循环共用同一条"这趟会不会跑"的判据：
    # 零步（无论哪种零法）一律可乐回 2，并说清怎么把它真的跑起来。
    def _will_run(name: str, mode: str) -> bool:
        if args.only and args.only not in name:
            return False
        if args.ci and name in CI_SKIP:
            return False  # CI 档不跑 node/真机那几步（它们各有专属 job 或要本机环境）
        if args.fast:
            return mode in ("fast", "both")
        if args.ci:
            return True  # CI 档到这儿只剩"档位"一层：不按快/全量筛
        return mode in ("full", "both")

    if args.only and not any(_will_run(name, mode) for name, _, mode in STEPS):
        matched = [name for name, _, _ in STEPS if args.only in name]
        print(f"❌ --only「{args.only}」这趟一步都不会跑（零步不许当通过）", flush=True)
        if matched:
            print(f"   命中了：{'、'.join(matched)} —— 但当前档位不会跑它", flush=True)
            print("   fast 档步骤加 --fast；全量档步骤不加旗（默认）", flush=True)
            print("   CI 跳过的步骤别加 --ci", flush=True)
        else:
            print("   现有步骤：" + "、".join(name for name, _, _ in STEPS), flush=True)
        return 2

    # （`timings`/`failures`/`started`/`deadline` 只在 `main()` 顶上那一份里定义与起表，
    #  这里不再重开一份：重开会把 `started` 推到守卫之后，看门狗与各步剩余各读各的表。）
    # 先算出这一趟真正会跑的步骤（档位过滤只有这一处判据，循环与 --only 守卫共用它）。
    runnable = [(name, cmd, mode) for name, cmd, mode in STEPS if _will_run(name, mode)]

    # 头部的静态五步（ruff + 三档 mypy + 依赖方向）互不依赖、输出互不读，**并发跑**
    # （2026-10-04 审查快照的 CI 门禁条目②）：三遍 mypy 在 runner 上是 60-120s 的串行
    # 冷启动，并发 + 缓存后归到一路。静态组各自捕获输出、跑完再打（并发流式打印会互相穿插）。
    #
    # **试过、被数据否决的一步**（2026-10-07 实测，当天改完当天退回）：把 pytest（独立线程、
    # 流式）与前端计数也拉进这趟并发 —— 想法是"让它们藏在 mypy 那 29s 底下"。实测**反而更慢**：
    # 整趟 142s → 254s，pytest 88s → 244s、vitest 9s → 61s、随包 parity 1.3s → 16.6s
    # （本机 16GB 且常态 70% 占用：三档 mypy + pytest -n 4 + node 同时跑是明显超额认购，
    # 抢 CPU 的代价远大于重叠省下的那点时间）。所以这一格保持"静态组并发、其余串行"，
    # 不为纸面上的重叠去抢 CPU。要再动它，先在**满载**的机器上量一遍再说话。
    _STATIC_HEAD = ("ruff", "mypy", "mypy scripts/", "mypy(linux 档)", "依赖方向")

    def _cov_lane_skipped(name: str) -> bool:
        """覆盖率那条：本地全量档"没碰 src/ 就跳过"（CI 档已在 `CI_SKIP` 里整步跳过 ——
        2026-10-04 起覆盖率移到本机全量档与夜间臂：从前这里写着"CI 必跑"，是被审查快照的
        CI 门禁条目修订掉的（双趟 pytest 是 CI 预算顶穿的主因，`R28-24`）。"""
        return (
            (not args.fast)
            and (not args.ci)
            and name.startswith("pytest(覆盖率")
            and not _coverage_inputs_changed()
        )

    def _resolve(name: str, cmd: list[str]) -> tuple[str, list[str]]:
        """一步最终的（显示名，命令行）—— 受影响用例选择只在这一处发生。

        拼装委托给 `_affected_pytest_command`（`test_门禁拼出来的命令行形状` 钉的就是它），
        这里只决定"这一步该不该问"；skip 档由循环先拦、根本走不到这里。
        """
        if _pytest_routing is not None and name.startswith("pytest(-x"):
            run_cmd, note = _affected_pytest_command(cmd, _changed_at_start)
            return f"{name}｜{note}", run_cmd
        return name, cmd

    head = [e for e in runnable if e[0] in _STATIC_HEAD]
    # 并发组只有**凑得齐两个**才成立；凑不齐时静态步不许从名单里消失。
    # 这一格是 2026-10-09 拿 `--only "mypy(linux"` 实测撞出来的第四种"零步当绿"：
    # 从前写的是 `rest = [非静态]`，于是 `head` 只剩一步时并发不启动、那一步又不在 `rest` 里
    # —— **一步被选中、零步实际跑过、末尾照样"✅ 全部通过"**。上面那道 `--only` 守卫拦不住
    # 它：守卫问的是"这趟会不会跑"，而这里的账是"分组的名单漏了人"，两回事。
    # 所以名单只有一份（`runnable`），并发跑过的那几步在串行循环里按 `parallel_ran` 跳过。
    parallel_ran = len(head) >= 2
    if parallel_ran:
        # 失败语义不变：整组跑完后**按序**处理结果，任何一步红 → 不再启动后面的步骤
        # （后面的步骤在同一个问题上只会重复失败）。
        # 并发五步共用**同一份**剩余预算（它们同时跑，各拿一份全额等于允许总量翻倍）。
        head_remaining = _remaining_seconds(started, deadline)
        with ThreadPoolExecutor(max_workers=len(head)) as pool:
            outcomes = list(
                pool.map(
                    lambda e: _run_captured(e[0], e[1], _cwd_for(e[0]), remaining=head_remaining),
                    head,
                )
            )
        for (name, _cmd, _mode), (ok, dt, output) in zip(head, outcomes, strict=True):
            timings.append((name, dt))
            _write_readings({name: output}, ok)
            if not ok:
                failures.append(name)
        if not failures:
            print(f"  ⏱ 静态组（{'、'.join(n for n, _, _ in head)}）并发完成", flush=True)

    rest = [e for e in runnable if not (parallel_ran and e[0] in _STATIC_HEAD)]
    # **失败即停**：静态组红了就不再往下走（后面几步在同一个问题上只会重复失败）。
    # 这一格从前漏着 —— 静态组红了 `rest` 照样跑（ruff 报个错还要把整套用例烧完），是"加并发组"
    # 那次留下的缝：`break` 只跳出了**结算循环**，没挡住后面的步骤。文档写着"任何一步失败即停"，
    # 而那句话没有判据看着 —— 这半句就是被判据抓住之前的样子。
    if failures:
        print(
            f"  ⏭️  失败即停：后续 {len(rest)} 步不再跑（{'、'.join(n for n, _, _ in rest)}）",
            flush=True,
        )
        rest = []

    for name, cmd, _mode in rest:
        # 覆盖率那条：本地全量档"没碰 src/ 就跳过"（判据在 `_cov_lane_skipped`）。
        if _cov_lane_skipped(name):
            print(f"\n▶ {name}：跳过（src/ 无改动）", flush=True)
            timings.append((name, 0.0))
            continue
        # 「改哪查哪」的 skip 档（2026-10-31 排程教义）：改动全在 frontend/docs/shell 里，
        # 后端用例与它们零耦合（判据与出处：plan_backend_pytest）。跳过**大声打出来** ——
        # 一声不吭的跳过就是"没跑到被读成全绿"那一族（`.gitleaks.toml` 死表的教训）。
        # 读数不刷新也不留记号：这一步**没跑**，与"跑了没量到"是两种落点（见 _write_readings）。
        if (
            _pytest_routing is not None
            and _pytest_routing[0] == "skip"
            and name.startswith("pytest(-x")
        ):
            print(f"\n▶ {name}：跳过（{_pytest_routing[2]}）", flush=True)
            timings.append((name, 0.0))
            continue
        # 依赖审计的「改哪查哪」（2026-10-31 排程教义）：OSV 答的是锁面版本的问题，
        # 锁面没动答案不会变（新增披露归月臂与发版全量闸的时刻）。跳过大声打出来。
        if name == "依赖审计" and not _dep_audit_runs:
            print(f"\n▶ {name}：跳过（{_dep_audit_why}）", flush=True)
            timings.append((name, 0.0))
            continue
        # 步骤跑在哪个目录按名字前缀定（比在元组里再加一个字段少一处噪声）。第一版
        # 我把 shell 那步写成"全局 npm run typecheck"，于是它在仓库根跑、根本没有这个
        # script —— 报错的样子像"壳的类型检查挂了"，其实是步目录错了。
        cwd = _cwd_for(name)
        display, run_cmd = _resolve(name, cmd)
        ok, dt, output = _run(
            display, run_cmd, cwd, remaining=_remaining_seconds(started, deadline)
        )
        timings.append((name, dt))
        # **一步一份，跑完立刻落**（不是整趟结束后一次性写）：否则同一趟里排在后面的
        # `consistency` 比的是**上一趟**的读数 —— 加了六条用例要跑两趟门禁才看得见。
        _write_readings({name: output}, ok)
        if not ok:
            failures.append(name)
            break  # 失败即停：后面的步骤在同一个问题上只会重复失败
        if name.startswith("pytest(覆盖率"):
            # 记下"覆盖率这次是在哪个 HEAD 上实跑的"：`_coverage_inputs_changed` 的判据靠它，
            # 纯 docs 的后续提交才不会再把 src 的改动遮住。写不了 marker 只会让
            # 下次多跑一趟覆盖率，不是错误。
            with contextlib.suppress(Exception):
                COV_MARKER.parent.mkdir(parents=True, exist_ok=True)
                COV_MARKER.write_text(_git("rev-parse", "HEAD").strip(), encoding="utf-8")
    total = time.perf_counter() - started
    print("\n" + "=" * 52)
    print("门禁计时汇总")
    print("=" * 52)
    for name, dt in timings:
        print(f"  {name:24} {dt:6.1f}s")
    tier = "fast" if args.fast else "ci" if args.ci else "full"
    if args.only:
        tier += f"，只跑「{args.only}」"
    print(f"  {'总计':24} {total:6.1f}s（模式：{tier}）")
    if failures:
        print(f"  ❌ 失败步骤：{'、'.join(failures)}")
        return 1
    print("  ✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
