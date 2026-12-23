"""受影响路由选择器：dev-skills 通用门禁（dev-skills/scripts/gate.py）的项目侧半边。

通用 runner 在给了 ``--affected-from <base>`` 时，对每个标了 ``affected`` 的步骤
调用本脚本（gate-manifest.json 顶层 affected.selector），消费它的**一行**输出：

    <kind>\t<文件或 *>\t<为什么>

  * kind=skip   → 该步跳过（判定为不必跑）
  * kind=subset → 步命令里的 ``{affected}`` 占位符替换成文件清单
  * kind=full   → 占位符替换成空（跑全量）

解析失败/选择器出错一律按 full 保守处理（只许更慢不许更弱）——所以本脚本把
一切意外收敛成一行 full，退出码恒 0。

项目里有两个**各自独立**的面要路由（逐字平移自迁移前的项目门禁脚本：
plan_backend_pytest 与 plan_dependency_audit），而 runner 只认一行输出、一套
kind（对所有 affected 步一视同仁）。这里把两份判定保守合并：

  * pytest=skip 且依赖审计=skip → skip（两步都有据可跳）；
  * pytest=skip 但依赖审计要跑  → full（skip 会把审计一起跳掉 = 变弱，不许）；
  * pytest=subset              → subset。依赖审计步的命令**不含** ``{affected}``
    （audit_deps.py 不收位置参数），所以子集文件只进 pytest；依赖审计面没动时
    审计会随路由照跑一趟 = 变慢不变弱；
  * 其余 → full。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Windows 上子进程管道的 stdout 默认按 ANSI 代码页（GBK）编码，中文 why 会以 GBK
# 落进管道，而 runner 以 utf-8 解码（errors=replace）→ 乱码。统一重配成 utf-8。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def _git(*args: str) -> str:
    """git 查询：失败就抛（调用方按"不确定 = 保守跑"处理，绝不静默当成"没改动"）。

    ``encoding="utf-8"`` 不是可选的：本仓有中文文件名，git 吐出来的是 UTF-8，而
    Windows 上 ``text=True`` 默认按 GBK 解 —— 解码在读子进程输出的那个线程里抛
    UnicodeDecodeError，主线程只会拿到一份被截断的 stdout（实测 09-25 就在
    ``diff --name-only`` 上中招）。

    ``-c core.quotepath=false`` 是同一条病的另一半（2026-10-09 由 CI 现场照出，
    run 37852226595）：这个配置在 Linux 上默认 **true**（Git for Windows 默认 false），
    true 时 git 把非 ASCII 路径输出成带双引号的八进制转义，于是
    ``p.startswith("src/")`` 对中文路径永远判假。关掉它对 ASCII 路径毫无影响。
    """
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} -> {proc.returncode}")
    return proc.stdout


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

    给 `base` 时问 **base..HEAD 的提交面**（2026-10-31 排程教义的 CI 形态）：
    runner 上工作树永远是干净的（代码已提交），工作树口径恒回空清单。base 解不开
    （浅克隆没有那个 sha）`_git` 抛，调用方按全量处理。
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
#: 探测手法与 `select_affected` 的第二层匹配同一条：问测试文件的**内容**，不问文件名。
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
        **没有任何测试文件提及**这些名字或根目录词：真零耦合才敢整步跳。提及到一支
        ⇒ subset 只跑耦合的那几支。
      * **subset** —— 只改了 `src/rolecard_agent/**.py` 与/或 `tests/**.py`，
        `select_affected` 能挑出非空清单（挑不出照旧 full，五条保守判据一字未动）。
      * **full** —— 其余一切（含 `changed is None` 的 git 失败档、空清单档）。
    与覆盖率跳过判据同一条铁律：**探测失误只许让门禁更慢，不许让它更弱** ——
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
        # 塞给 pytest 是收集期 "file not found" 红。按盘上枚举（`tests` 参数）过滤一遍。
        present = [p for p in changed if p in set(tests)]
        if not present:
            # 只剩"删掉的文件"：没有东西可跑，而"删测试"这件事本身要全套看着才踏实。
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
            # 2026-10-10 补的第二层匹配：词干同名覆盖不了"模块名与测试名不同形"的那一族
            # （`message_view.py` 的测试叫 `test_serialize_message.py`，全文里明明 import
            # 着它）。先按**内容**问一遍：哪个测试文件 import 了改动的模块。import 语义里
            # 没有 `src.` 前缀（PYTHONPATH 指到 src/ 里面）—— 不剥掉这个前缀内容匹配
            # 永远 False。
            dotted = path.removesuffix(".py").replace("/", ".").removeprefix("src.")
            hits = [
                t
                for t in tests
                # 存在性守卫：`tests` 可能是用例手喂的假清单，盘上没有那份文件时
                # 读不得也不算命中。
                if (ROOT / t).is_file()
                and dotted in (ROOT / t).read_text(encoding="utf-8", errors="replace")
            ]
            if not hits:
                return [], f"{path} 找不到同名测试（映射零命中）—— 宁可慢不可漏，全量"
        picked.update(hits)
    # 改到的测试文件本身一定要跑（按词干匹配可能匹配不到它自己）。
    picked.update(p for p in changed if p.startswith("tests/") and p.endswith(".py"))
    chosen = sorted(picked)
    if len(chosen) > len(tests) * _MAX_AFFECTED_SHARE:
        return [], f"映射出 {len(chosen)}/{len(tests)} 个文件，省不下多少 —— 全量"
    return chosen, f"改了 {len(src)} 个模块 → 跑 {len(chosen)}/{len(tests)} 个测试文件"


def plan_dependency_audit(changed: list[str] | None) -> tuple[bool, str]:
    """依赖审计这一步要不要跑：`(跑?, 为什么)`（2026-10-31 排程教义的"改哪查哪"半边）。

    OSV 问的是**锁面**（requirements/**.lock|.txt + pyproject 的 extras + 约束文件）上
    那些版本的漏洞状态 —— 依赖声明一个字没改，答案就不可能变。判据与 `select_affected`
    的第一条同味：**碰了锁面之外的任何文件不算数**——只要改动里有锁面文件就全跑
    （宁多跑）；问不出（changed None / 清单为空）也全跑。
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="门禁受影响路由选择器：输出一行 <kind>\\t<文件或 *>\\t<为什么>"
    )
    parser.add_argument(
        "--base",
        default=None,
        help="改动面基线（给定=diff base..HEAD 提交面口径；缺省=工作树口径）",
    )
    args = parser.parse_args()
    try:
        changed = _changed_paths(args.base)
        tests = _test_files()
        pytest_kind, picked, pytest_why = plan_backend_pytest(changed, tests)
        audit_run, audit_why = plan_dependency_audit(changed)
        if pytest_kind == "skip":
            if audit_run:
                # kind=skip 会把所有 affected 步一起跳：审计要跑就不能发 skip，退全量。
                print(f"full\t*\t{pytest_why}；但{audit_why}—— skip 会连审计一起跳，退全量")
            else:
                print(f"skip\t*\t{pytest_why}；{audit_why}")
        elif pytest_kind == "subset":
            note = pytest_why
            if not audit_run:
                note += f"；{audit_why}（审计步无 {{affected}} 占位，随路由照跑=变慢不变弱）"
            print(f"subset\t{' '.join(picked)}\t{note}")
        else:
            print(f"full\t*\t{pytest_why}")
    except Exception as exc:  # 任何意外都收敛成保守全量（runner 侧也另有兜底）
        print(f"full\t*\t选择器内部异常（{exc!r}）—— 保守全量")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
