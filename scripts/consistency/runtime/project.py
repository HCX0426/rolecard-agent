"""project 这一族的判据：仓库结构与事实面（runtime 按主题再细分）。

收：数据根目录进 `.gitignore`、`/api/health` 的数据根、全局安全规则必须写在代码里、
里程碑号两处一致、v1/v2 边界。不收：门禁清单与编码（`gate_io`）、单一真值（`single_source`）。
执行顺序由 registry.CHECKS 唯一决定，本文件只回答"这一族住哪"。
"""

from __future__ import annotations

import re

from ..core import ROOT, fails, out, read_text
from ._shared import _data_root_write_dirs

#: 数据根下"会被应用写字"的目录必须整目录进 `.gitignore`（`R102-76`）。
#:
#: 开发态的数据根就是仓库的 `data/`（`base/paths.py::_platform_data_root` 故意如此），
#: 所以任何新落进那一格的目录，只要没被忽略，就会被下一次 `git add` 当成源码带进库 ——
#: 而 `data/workspace` 是 `fs_write` 工具的默认根、`retention-backups` 是被删审计行与
#: 命令原文的 JSONL，两格内容都是真实用户数据。
#: 例外必须写理由，且例外本身也被数：登记了却不再对应代码里的目录 ⇒ 红（防豁免名单变垃圾桶）。
_DATA_ROOT_EXEMPT: dict[str, str] = {
    "sqlite": "按后缀逐类忽略（*.db / -wal / -shm / -journal / *.bak / *.trace.jsonl），"
    "`.gitkeep` 与 `_stale-dev-snapshot-*/` 各有专门条目 —— 这一格是刻意分开的",
}


def check_data_root_dirs_gitignored() -> None:
    """`data/<运行时目录>/*` 必须在 `.gitignore` 里，例外要带理由（`R102-76`，批 24 的尺子）。

    两臂都判：新目录没被忽略 ⇒ 红；豁免名单里留着一格代码里已经不写的目录 ⇒ 也红。
    """
    dirs = _data_root_write_dirs()
    if not dirs:
        out(
            "data root dirs are gitignored",
            False,
            "从代码里一个目录都没数出来（data_paths 改名了？）",
        )
        fails.append("data-root ruler is hollow: no directory was enumerated from base/paths.py")
        return
    lines = [
        ln.strip()
        for ln in read_text((ROOT / ".gitignore"), errors="strict").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    ungoverned = [
        name
        for name in dirs
        if name not in _DATA_ROOT_EXEMPT
        and not any(line in {f"data/{name}", f"data/{name}/*"} for line in lines)
    ]
    stale = [name for name in _DATA_ROOT_EXEMPT if name not in dirs]
    ok = not ungoverned and not stale
    detail = (
        f"现数 {len(dirs)} 格（豁免 {len(_DATA_ROOT_EXEMPT)}）：" + ", ".join(sorted(dirs))
        if ok
        else f"没被忽略：{ungoverned}；豁免已失效：{stale}"
    )
    out("data root dirs are gitignored", ok, detail)
    if ungoverned:
        fails.append(
            "data-root runtime dirs are not gitignored (dev root IS the repo's data/): "
            f"{ungoverned} —— 用户数据会被下一次 git add 带进库"
        )
    if stale:
        fails.append(
            f"exemption list entries no longer match a code-declared dir: {stale}"
            "（豁免要跟着实况走）"
        )


def check_safety_prompt() -> None:
    """The global safety rules must be *defined in code*, not just described in prose.

    They used to exist only in the archived design doc, while `需求与验收标准.md` US-4
    treated them as a shipped requirement. Safety-critical code is deliberately not
    delegated (CONTRIBUTING section 1).
    """
    path = ROOT / "src" / "rolecard_agent" / "core" / "agent" / "prompts.py"
    text = read_text(path, errors="strict") if path.exists() else ""
    has_const = bool(re.search(r"^GLOBAL_SAFETY_PROMPT\s*=", text, flags=re.M))
    has_builder = "def build_system_prompt" in text
    has_rules = "禁止输出任何疾病诊断" in text
    ok = has_const and has_builder and has_rules
    out("safety prompt", ok, f"const={has_const} builder={has_builder} rules={has_rules}")
    if not ok:
        fails.append("GLOBAL_SAFETY_PROMPT is not concretely defined in core/agent/prompts.py")


def check_milestone_alignment() -> None:
    """里程碑号在 README 与 `架构总览` 两处必须一致。

    **为什么是对账两份活文档而不是"计划 + README"**（2026-11-01 改）：从前这把尺子读
    `docs/archive/审计台账汇编.md`（历史台账）当"计划"——于是**归档件成了尺子的数据源**，
    删不掉也搬不动。删掉归档的那一刻这把尺子就崩（实测：脚本当场 FileNotFoundError）。
    现在的事实源是两份**活文档**：README 的里程碑表（对外口径）与 `架构总览` §4
    （里程碑状态，内部口径）—— 两者都是"现状"，本就该互相印证；历史台账该只做历史。

    判据形状：README 的表格行 `| **M3** |` 与架构总览里的**基座号段声明** `M1–M5`。
    文档里另有两套同形编号（§4.1 那条 A–D 阶段的 M1–M8、§3 里那条 M1~M6），
    混进来会让这把尺子永远红 —— 所以只认"基座（M…–M…）"这一句。
    两边必须同形，且**不许为空**（空 = 两边都把里程碑表删了 = 这把尺子失效）。
    """
    readme_text = read_text((ROOT / "README.md"), errors="strict")
    overview_text = read_text((ROOT / "docs" / "架构总览.md"), errors="strict")
    readme_ids = set(re.findall(r"\|\s*\*\*M(\d)\*\*", readme_text))
    overview_ids: set[str] = set()
    for lo, hi in re.findall(r"基座（M(\d)\s*[–\-~]\s*M(\d)", overview_text):
        overview_ids.update(str(n) for n in range(int(lo), int(hi) + 1))
    ok = readme_ids == overview_ids and bool(readme_ids)
    detail = f"README={sorted(readme_ids)} 总览基座={sorted(overview_ids)}"
    out("milestone alignment", ok, detail)
    if not ok:
        fails.append(f"milestone ids differ between README and 架构总览: {detail}")


def check_v1_v2_boundary() -> None:
    """M4 delivers the HTTP API and the single-page UI *inside v1*; M5 delivers the
    engineering-grade frontend inside v1 too (pulled forward from v2.3).

    So no live document may still advertise them as a v2 roadmap item. This rule exists
    because pulling scope forward left exactly such a leftover behind twice.
    """
    scanned = ("README.md", "docs/需求与验收标准.md")
    offenders: list[str] = []
    for name in scanned:
        path = ROOT / name
        if not path.exists():
            continue
        for lineno, line in enumerate(read_text(path, errors="strict").splitlines(), 1):
            if "v2." not in line:
                continue
            if "接入层" in line or "单页" in line or "工程化前端" in line:
                offenders.append(f"{name}:{lineno}")
    out(
        "v1/v2 boundary",
        not offenders,
        str(offenders) if offenders else "API + single-page UI stay in v1",
    )
    if offenders:
        fails.append(f"API / single-page UI still advertised as v2: {offenders}")


def check_health_data_root() -> None:
    """/api/health 报 `data_root`，且只准问 `user_data_root()`（A-4）。

    （A-4，2026-11-04）09-24 之后世界上有两份数据根（仓库 `data/` 与安装态系统目录），
    外加 `DATA_ROOT` 整体搬家（M4）—— 并存的世界里"探活绿着但数据不对"要能从 health
    这一格直接归因到目录。判据钉四件事：

      1. import 带上 `user_data_root`（少了 = 运行时 NameError，health 500 = 容器永远
         unhealthy，比缺一格信息重得多）；
      2. health() 返回体里逐字 `"data_root": str(user_data_root()),`；
      3. API 层**不碰**第二套解析（`repo_root() / "data"`、`_platform_data_root` 都是
         另写一份规则 —— 忽略 `DATA_ROOT` 覆盖正是这条要消灭的病）；
      4. 行为半边有人测（`tests/unit/test_health_data_root.py` 钉逐字相等 + 覆盖跟走）。
    """
    rel = "src/rolecard_agent/api/main.py"
    p = ROOT / rel
    test_rel = "tests/unit/test_health_data_root.py"
    if not p.exists():
        out("health data root", False, f"{rel} 不存在（尺子的输入丢了）")
        fails.append("health data root: [输入文件丢失]")
        return

    src = read_text(p)
    offenders: list[str] = []

    if "from rolecard_agent.base.paths import console_dist_dir, user_data_root" not in src:
        offenders.append(f"{rel} import 没带上 user_data_root（health 会 500）")

    start = src.find('@app.get("/api/health")')
    end = src.find("dist_dir = console_dist_dir()")
    if start < 0 or end <= start:
        offenders.append(f"{rel} 找不到 health 段（输入变了？）")
    else:
        region = src[start:end]
        if '"data_root": str(user_data_root()),' not in region:
            offenders.append("health() 没报 data_root（归因不到目录）")
        if 'repo_root() / "data"' in region or "_platform_data_root" in region:
            offenders.append("health 内联了第二套数据根解析（会忽略 DATA_ROOT 覆盖）")

    if "_platform_data_root" in src:
        offenders.append(f"{rel} 碰了 paths 的内部推导（API 层只准走 user_data_root）")

    t = ROOT / test_rel
    if not t.exists():
        offenders.append(f"{test_rel} 缺失（行为半边没人测）")
    else:
        tsrc = read_text(t)
        if 'body["data_root"]' not in tsrc or "user_data_root()" not in tsrc:
            offenders.append(f"{test_rel} 没钉 data_root == user_data_root()")

    out(
        "health data root",
        not offenders,
        "; ".join(offenders)
        if offenders
        else "health 报 data_root 且只问 user_data_root；行为测试在场",
    )
    if offenders:
        fails.append(f"health data root: {offenders}")
