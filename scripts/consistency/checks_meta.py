"""meta 主题这一族判据（P3-9 按主题细分，从 checks.py 平移，正文一字未改）。

按主题拆出；执行顺序由 registry.CHECKS 唯一决定，本模块只回答"这一族住哪"。
行为等价由门禁实跑全部 CHECKS 证明。
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
import sys
import tomllib

from .core import (
    ROOT,
    YamlSubsetError,
    fails,
    iter_files,
    out,
    parse_ast,
    parse_ast_ex,
    parse_ast_strict,
    read_text,
    simple_yaml,
    warns,
)

#: 一行里出现 python 调用的形状。**分母**用它（容器内的 `python -c` 也要算一个面）。
#: 判"是不是宿主机面"另见函数内的 job 上下文判断。
_PY_INVOCATION = re.compile(r"\bpython3?(?:\.exe)?\b")


def check_stale_identifiers() -> None:
    """Renamed keys / old project names must not survive outside the archive."""
    stale = [
        "langgraph-health-agent",
        "langgraph==1.2.6",
        "langchain-ollama==0.2.0",
        "chromadb==0.6.0",
        "OBS_REDACT_TEXT",
        "只保留三个里程碑",
    ]
    allowed = {
        # 判据自己的名单就住在**本模块**（`checks_meta.py`）里 —— 自扫描会把这份名单
        # 当成命中，豁免它。名单从 checks.py 搬来时这一格必须跟着改：豁免指向的是
        # "名单住哪"，不是那个旧文件名，指错了就变成自己红自己（P3-9 细分时实测到）。
        ROOT / "scripts" / "consistency" / "checks_meta.py",
    }
    archive = ROOT / "docs" / "archive"
    suffixes = {".md", ".py", ".toml", ".sql", ".cfg", ".ini", ".example"}
    candidates = [*iter_files(*suffixes), ROOT / ".gitignore", ROOT / ".gitattributes"]
    for path in candidates:
        if not path.exists() or path in allowed or archive in path.parents:
            continue
        text = read_text(path)
        for token in stale:
            if token in text:
                warns.append(f"{path.relative_to(ROOT)} still mentions {token!r}")
    out("stale identifiers", not warns, f"{len(warns)} hit(s)" if warns else "clean")
    fails.extend(warns)


def _imported_modules(code: str) -> list[str]:
    """从一段 `python -c` 的串里只取**被 import 的模块名**（走 AST，不是正则）。

    为什么走 AST（P3-9「解析器 AST/tomllib 化」）：正则版**两度把一条正确诊断说成两条**——
    `from rolecard_agent.config import DEFAULT_SILICONFLOW_BASE_URL` 里那个 `DEFAULT_…`
    是被导入的**符号**而不是模块，靠 `import` 后面那段模式去"绕开"它，绕法本身还要再
    猜一层（`;` `)` 换行、`as` 别名、逗号续行……每加一种写法就多一处猜错）。而 AST 里
    `ImportFrom.module` 与 `Import.names` 是**两种节点**，模块与符号在结构上是分开的，
    不需要猜：from-import 只认 `node.module`，裸 import 只认 `alias.name`。
    `from . import x` 这种（`node.module is None`、level>0）是相对导入，按"不给模块名"跳过。

    顺序仍不承载意义，去重排序与旧版一致 —— 免得调用方把"两个名字换了个位"读成行为变化。
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        # 调用方喂进来的是 **ci.yml 里 `-c` 后面的整段**，带着缩进与 shell/YAML 的外层
        # 引号括号（`… -c "import os")"`）—— 正则版能"透过"这些噪声匹配，AST 不行。
        # 所以先做一次**保守归一化**再解析：去缩进 + 剥掉最外层配对的引号/圆括号。
        normalized = code.strip()
        while len(normalized) >= 2 and normalized[0] in "\"'" and normalized[-1] in "\"')":
            # 只剥"确实成对"的那一层，且不剥到内容里自己的引号里去
            if normalized[-1] in "\"'" and normalized[0] == normalized[-1]:
                normalized = normalized[1:-1].strip()
            elif normalized[-1] == ")":
                normalized = normalized[:-1].strip()
            else:
                break
        try:
            tree = ast.parse(normalized)
        except SyntaxError:
            # **不能静默返回 []**：那等于"解析失败 ⇒ 判绿"，而这条尺子的存在意义就是
            # "宿主机 import 项目包必须红" —— 解析不出就当没看见，恰恰把它变成了摆设
            # （第一版 AST 化就是这么把一支必红的用例变绿的）。解析不了就**如实回一个
            # 让调用方判红的信号**：返回原始串里像模块名的那一段，交上层继续判。
            m = re.search(r"\bfrom\s+([A-Za-z_][\w.]*)\s+import\b", code)
            return [m.group(1)] if m else []
    mods: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module:  # 相对导入（level>0 且 module 为空）没有可判的模块名
                mods.append(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                mods.append(alias.name)
    return sorted(set(mods))


def check_ci_host_python_stdlib_only(
    ci_path: pathlib.Path | None = None,
    report: bool = True,
    root: pathlib.Path | None = None,
) -> list[str]:
    """CI 里在 **runner 宿主机**上跑的 `python3` 只许碰标准库。

    为什么有这条（10-03 我自己写出来的红）：`R102-39` 把"别在 ci.yml 里抄第二份
    `DEFAULT_SILICONFLOW_BASE_URL`"改成"从 `config.py` 现读"，方向是对的，但落地写成了
    宿主机 `python3 -c "…from rolecard_agent.config import…"`，还在注释里断言"runner 的
    python3 只做标准库 import，装不装依赖无关" —— **那句是假的**：`config.py` 模块级
    `from pydantic import …`，宿主机上没有 pydantic ⇒ 镜像臂红在 `ModuleNotFoundError:
    No module named 'pydantic'`，而它前面四问全过，症状看着像"云端后端存不进去"。

    同族第三次（`R28-53` 镜像漏装依赖、`R28-61` 读不出就静默跳过），所以是尺子而不是第三句注释。
    判据的形状：**"唯一事实面"不许带"只有装了依赖的机器才成立"的前提** —— 要读项目的东西就在
    被测的那个容器里读（`docker exec`）。分母一并上屏（宿主 N 处 / 容器内 M 处），因为
    "一条都没扫到"与"扫到了都干净"长得一模一样（`R102` 轮那条分母为 0 的教训）。

    **2026-12-25 扩面**：容器臂退役后 `python3 -c` 在 ci.yml 里一处不剩，分母归零——这条尺子
    按原形状会变成"扫不到任何东西"的恒红（不是恒绿，但同样没在量东西）。而宿主机上**仍有三处**
    裸 `python3` 直接跑脚本（门禁 runner 与两条审计脚本），那才是今天真正的宿主机面。
    于是判据从"只看 `-c` 的那段串"改成"**看宿主机跑了什么**"：`-c` 走 AST 解析串，
    `python3 xxx.py` 则读那个脚本的模块级 import，只放行标准库与**同目录兄弟模块**。
    裸 `python3` 是唯一口径——本仓所有装过依赖的臂都写 `python` 或 `.venv*/Scripts/python.exe`
    （ci.yml 的注释里已把这条约定写明），所以不需要逐 job 判断有没有 setup-python。

    `root` 只是让「脚本形态」那一半可测：夹具里的脚本不在仓库根下，路径解不开就等于没测到。
    """
    problems: list[str] = []
    stdlib = set(sys.stdlib_module_names)
    base = root if root is not None else ROOT
    ci = ci_path if ci_path is not None else ROOT / ".github" / "workflows" / "ci.yml"
    host_hits: list[tuple[int, str]] = []
    host_lines = 0
    container = 0

    def _script_imports(script: pathlib.Path) -> list[str]:
        """读脚本的模块级 import；同目录兄弟模块（无包结构）不算外部依赖。"""
        try:
            tree = ast.parse(read_text(script))
        except SyntaxError:
            return []
        siblings = {p.stem for p in script.parent.glob("*.py")}
        mods: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods.append(node.module)
            elif isinstance(node, ast.Import):
                mods.extend(a.name for a in node.names)
        return [m for m in mods if m.split(".")[0] not in siblings]

    if not ci.exists():
        problems.append("找不到 .github/workflows/ci.yml，这条没法判")
    else:
        for lineno, line in enumerate(read_text(ci).splitlines(), 1):
            if line.lstrip().startswith("#"):
                # 注释里可以**谈**这个写法（这条尺子自己的由来就写在 ci.yml 的注释里），
                # 它不是要执行的命令。第一版没跳过注释 ⇒ 把那句注释读成一次真 import，
                # 当场假阳 —— 判据读错方向比不读更坏。
                continue
            # 宿主机口径是裸 `python3`；但**分母**要认所有形态，否则容器里那句
            # `docker exec rc python -c …` 会连"这里有个 python 面"都不算，分母凭空缩水。
            if not _PY_INVOCATION.search(line):
                continue
            if "docker exec" in line:
                container += 1
                continue
            host_lines += 1
            if " -c" in line:
                mods = _imported_modules(line.split("-c", 1)[1])
            else:
                # `python3 <脚本>`：读脚本自己的 import。路径解析不出（占位符、变量）就只记分母。
                found = re.search(r"python3\s+(\S+\.py)", line)
                script = base / found.group(1) if found else None
                mods = _script_imports(script) if script and script.exists() else []
            for mod in mods:
                top = mod.split(".")[0]
                if top not in stdlib:
                    host_hits.append((lineno, top))
        if host_hits:
            problems.extend(
                f"ci.yml:{ln} 在宿主机上 import 了非标准库 `{mod}`" for ln, mod in host_hits
            )
        elif host_lines == 0 and container == 0:
            # 分母为 0：一处宿主机 python 都没扫到。这与"扫到了、都干净"长得一模一样，所以它自己出声
            # （`R102` 轮那条"恒绿尺子的分母是 0"的教训）。
            problems.append("ci.yml 里一处宿主机 python 都没扫到 ⇒ 这条没在量任何东西")

    if not report:
        return problems
    if problems:
        out("ci host python imports", False, "; ".join(problems)[:240])
        fails.append(f"ci.yml host-side python is not stdlib-only: {problems}")
    else:
        out(
            "ci host python imports",
            True,
            f"宿主机侧 {host_lines} 处引用全在标准库内；"
            f"容器内 {container} 处（那是被测环境，不计）",
        )
    return problems


# NOTE: check_python_pin was removed (2026-09-17) together with .python-version / uv.lock.
# The repo now manages dependencies with .venv + pip only; the Python floor lives solely in
# pyproject.toml's requires-python, and check_pyproject() already verifies it parses.
def check_version_parity() -> None:
    """整个仓库只有**一个**版本号，四处声明必须相等。

    从前这里比的是两对（`pyproject`↔`API_VERSION`、`shell`↔`frontend`），于是"0.3.0 与 0.1.0
    并存"看起来像设计。它确实是当时的设计（后端与壳各自发布），但**10-01 用户拍板合并**：
    "合并，归一化"。三条理由里最硬的一条是今天现学的 —— 那行明细印成
    `py=0.3.0 api=0.3.0 shell=0.1.0 frontend=0.1.0`，**同一轮取证里第三次被当成缺陷报上来**，
    一行需要读者先知道"这是两件事"才看得懂的输出，本身就是一处会反复产生误判的事实面。

    合并之后各处的含义：`pyproject` = `API_VERSION` = 两份 `package.json` 的 version，
    四处声明必须相等。
    安装包文件名与"下载桌面壳"那张卡读 `shell/package.json`，`/api/health` 与 OpenAPI 读
    `API_VERSION` —— 从这一版起这两个号**是同一个数**，所以"屏幕上的应用是哪一版"只有一个答案。
    代价如实记：以后只改壳（托盘、窗口行为）也要推后端那一格版本号，`/api/health` 里的号
    不再是"后端代码换没换"的信号 —— 那一问现在由 `build.sha` 回答（`R28-56` 那格构建指纹），
    恰好不需要版本线替它说话。
    """

    def grep_version(text: str, pattern: str) -> str | None:
        # re.M 是必需的：三条模式都锚在 `^` 上，没有 MULTILINE 时除了文件第一行什么都匹配不到
        # —— 写这条检查的人当场就被自己的正则骗过一次（pyproject 读成 None）。
        found = re.search(pattern, text, flags=re.M)
        return found.group(1) if found else None

    py = grep_version(
        read_text((ROOT / "pyproject.toml"), errors="strict"),
        r'^version = "([^"]+)"',
    )
    api = grep_version(
        read_text((ROOT / "src/rolecard_agent/api/main.py"), errors="strict"),
        # 读的是 `API_VERSION` 那个常量（`R28-26`）：这里是 `version="x.y.z"`，
        # 恰好只盖住 FastAPI 那一处，而 `/api/health` 里还有一份手写副本在正则外面。
        # 两处现在合成一份，检查也跟着读那一份。
        r'^API_VERSION = "([^"]+)"',
    )
    shell = grep_version(
        read_text((ROOT / "shell/package.json"), errors="strict"),
        r'"version":\s*"([^"]+)"',
    )
    front = grep_version(
        read_text((ROOT / "frontend/package.json"), errors="strict"),
        r'"version":\s*"([^"]+)"',
    )
    bad: list[str] = []
    places = {
        "pyproject": py,
        "API_VERSION": api,
        "shell/package.json": shell,
        "frontend/package.json": front,
    }
    # 一格读不到也算不一致：从前 `grep_version` 返回 None 时两两比较会"两边都 None 所以相等"，
    # 于是把一个声明**删掉**能让这条绿 —— 结构与形状都变了却报"版本一致"。
    missing = sorted(name for name, value in places.items() if not value)
    if missing:
        bad.append(f"读不到版本声明：{missing}（读不到不算一致，None==None 会假绿）")
    distinct = sorted({value for value in places.values() if value})
    if len(distinct) > 1:
        detail_pairs = "、".join(f"{name}={value}" for name, value in places.items())
        bad.append(f"四处声明不是同一个号：{detail_pairs}（10-01 起合并成一条线）")

    # 安装脚本里**不许出现任何版本号字面量**（`R28-26` 的另一半）：它原来有两条硬编码的
    # `0.1.0`，其中"installer 进程退干净没有"那条匹配的是 `rolecard-agent-0.1.0*` ——
    # 升版本后它匹配不到任何东西，于是那个检查**永远通过**（而不是永远失败）。
    # 结构上盖不住的检查就要求文件里没有副本可漂，这比对齐两份更稳。
    ps1_raw = read_text(ROOT / "scripts/install_package.ps1")
    # 只查**代码行**：PowerShell 的 `#` 注释里写"从前这里是 0.1.0"是这件东西存在的理由，
    # 不是可漂的副本。剥注释这件事本身就是这条检查的一半价值。
    ps1 = "\n".join(line for line in ps1_raw.splitlines() if not line.lstrip().startswith("#"))
    # `(?![\d.])` 是为了不把 `http://127.0.0.1:8000` 里的 "127.0.0" 当成版本号读出来 ——
    # 第一版就被它骗过一次（报的版本字面量里有 127.0.0）。
    literals = sorted({m.group(0) for m in re.finditer(r"(?<![\d.])\d+\.\d+\.\d+(?![\d.])", ps1)})
    if literals:
        bad.append(
            f"install_package.ps1 里出现了版本号字面量 {literals} —— 版本从 shell/package.json 现读"
        )

    # 明细只印**一个号**加"四处都读到了"这句话。从前它印四个数（`py=0.3.0 api=0.3.0
    # shell=0.1.0 frontend=0.1.0`），同一轮取证里被指着报过三次"版本在漂而门禁绿" ——
    # 一行需要读者先知道"这是两条线"才看得懂的输出，自己就是一处会反复产生误判的事实面。
    # 10-01 用户拍板合并成一条线，所以从这一版起它本来就该只印一个数。
    detail = (
        f"一个号 {distinct[0] if len(distinct) == 1 else '?'}，"
        f"四处声明（pyproject / API_VERSION / shell / frontend）全部读到且相等"
        "｜安装包名与下载卡读 shell/package.json，/api/health 读 API_VERSION —— 同一个数"
    )
    out("version parity", not bad, "; ".join(bad) if bad else detail)
    if bad:
        fails.append(f"version claims out of sync: {bad}")


def check_update_feed() -> None:
    """自动更新的 feed 三处必须指同一个仓库，且发布链真的产清单（设计稿《更新机制与OCR随包》§3.3）。

    为什么需要：`electron-builder.yml` 的 `publish`（壳的 electron-updater 读它）、
    `config.py` 的 `update_repo` 默认值（网页的 `/api/update-check` 读它）、`.env.example`
    里那行示例值 —— 这是**同一个事实（"最新版本住在哪个仓库"）的三个家**。B5 那张自相矛盾
    的架构图就是"同一事实两个家，某个下午对不上"；这里三个家，对不上的症状是"网页说无更新、
    壳说检查失败"或反之，而两边都不报错。

    另一半（比"三处相等"更要命）：electron-updater 找的是 Release 里的 **latest.yml**，
    缺它的症状不是报错而是"永远查不到更新" —— 又一支静默失效的防线。所以顺带钉发布链
    真的把 latest.yml 产出来（electron-builder.yml 里 nsis 不许被加 `differentialPackage: false`
    那类会关掉清单的开关），且 `ci.yml` 的打包臂要把它打进 artifact。beta/预发布入口已
    退役：版本闸必须拒绝带预发布段的 tag，否则稳定用户会被推到 beta。

    2026-12-25 起发布链回来了，但**不是** 2026-12-23 删掉的那份 `release.yml`（它带子模块与
    ghcr，本仓早就零子模块、也没有容器形态了）：tag 触发 `ci.yml` 的那一条臂。打包一律
    `--publish never`，上传由「发布到 GitHub Release」一步统一做（`gh release create` 幂等，
    `gh release upload` 覆盖上传）。不让 electron-builder 自己 publish 是因为它的并发上传会
    竞争建 Release（v0.7.2 就撞出过两个同 tag 的 Release）。于是这条断言也要补齐另一半 ——
    从前只钉"清单产得出来"，因为上传那一步不存在；现在钉"上传那一步真的被接上"，
    否则症状同样是静默的：清单产了、artifact 也传了，而 **Release 里没有它**，
    消费端的自动更新永远看不到新版本。

    第四块骨头（2026-12-25，与发布链同一轮）是 **`SHA256SUMS`**：不签名的代价由它补一半。
    发布链与校验和都按 PyYAML 读出的真实 `run` 代码判定：先剥掉 PowerShell 行/块注释，
    再把引号里的文本遮掉后识别真正的命令，避免"注释或报错文案里提一句"就喂绿。打包命令必须
    带 `--publish never` 且实际命令里不许出现 `--publish always`；tag 路径必须真实执行
    `gh release create` 与 `gh release upload`，上传内容必须包含 `latest.yml`。校验和还另认
    `Set-Content … SHA256SUMS`、`Get-FileHash -Algorithm SHA256` 与同一上传 step 的资产接线。
    上传那半单独一条：清单生成了却没挂上 Release，与 latest.yml 没挂上是同一种静默死法。
    """
    problems: list[str] = []

    yml_path = ROOT / "shell" / "electron-builder.yml"
    if not yml_path.exists():
        problems.append("shell/electron-builder.yml 不见了")
        publish = None
    else:
        # 只切 `publish:` 那一段喂 simple_yaml —— 整份 yml 它读不动（extraResources 的
        # `- from:` / 更深缩进的 `to:` 是它子集之外的混合形状）。切法：从 `publish:` 那行起，
        # 收到下一个**顶格**（缩进 0）非注释行为止，整段去掉公共缩进后解析。
        raw = read_text(yml_path, errors="strict").splitlines()
        block: list[str] = []
        inside = False
        for line in raw:
            stripped = line.strip()
            if stripped.startswith("#") or not stripped:
                continue
            top_indent = len(line) - len(line.lstrip(" "))
            if not inside:
                if stripped == "publish:" and top_indent == 0:
                    inside = True
                    block.append("publish:")
                continue
            if top_indent == 0:
                break  # 下一个顶格键：publish 段结束
            block.append(line)
        if not inside:
            problems.append("electron-builder.yml 没有 publish 段（壳拿不到 feed）")
            publish = None
        else:
            try:
                publish = simple_yaml("\n".join(block)).get("publish")
            except YamlSubsetError as exc:
                problems.append(f"electron-builder.yml 的 publish 段读不出来：{exc}")
                publish = None
    feed_repo = None
    if isinstance(publish, dict):
        if publish.get("provider") != "github":
            problems.append(f"publish.provider={publish.get('provider')!r}，不是 github")
        owner, repo = publish.get("owner"), publish.get("repo")
        if owner and repo:
            feed_repo = f"{owner}/{repo}"
        else:
            problems.append("publish 缺 owner 或 repo")
    else:
        problems.append("electron-builder.yml 没有 publish 段（壳拿不到 feed）")

    # config.py 里 UPDATE_REPO 的默认值：读 AST 找 `update_repo` 那个字段的默认，不在文本里
    # 猜（与 check_version_parity 用 tomllib 同一条理由：形状变了正则静默 None = 恒绿）。
    cfg_repo = None
    cfg_path = ROOT / "src" / "rolecard_agent" / "config.py"
    if cfg_path.exists():
        tree = parse_ast_strict(cfg_path, errors="strict")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == "update_repo"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                cfg_repo = node.value.value
    if cfg_repo is None:
        problems.append("config.py 里读不到 update_repo 的默认值（形状变了？尺子不许静默绿）")

    example_repo = None
    example = ROOT / ".env.example"
    if example.exists():
        for line in read_text(example, errors="strict").splitlines():
            if line.startswith("UPDATE_REPO="):
                example_repo = line.split("=", 1)[1].strip()
    if example_repo is None:
        problems.append(".env.example 里没有 UPDATE_REPO 这一行（config contract 之外的显式点名）")

    values = {
        "electron-builder.publish": feed_repo,
        "config.update_repo": cfg_repo,
        ".env.example": example_repo,
    }
    present = {v for v in values.values() if v}
    if len(present) > 1:
        problems.append(f"三处 feed 仓库不是同一个：{values}")

    # 清单要产得出来（yml 不许关掉差量清单）。
    if yml_path.exists():
        yml_text = read_text(yml_path, errors="strict")
        if re.search(r"(?m)^\s*differentialPackage:\s*false", yml_text):
            problems.append("electron-builder.yml 写了 differentialPackage:false，会停掉清单")
        # 当前打包固定 `--publish never`，这个字段不参与发布；保留它是为了将来若恢复
        # electron-builder publisher 时不落回默认 draft（scheme.json 写明默认会建 draft）。
        # 真正建 Release 的 `gh release create` 默认就是 published，不写 draft。
        if not re.search(r"(?m)^\s{2}releaseType:\s*release\s*$", yml_text):
            problems.append(
                "electron-builder.yml 的 publish 段没写 `releaseType: release`："
                "若将来恢复 builder publisher，默认 draft 会让访客看不见"
            )
    # 2026-12-25 起 ci.yml 是唯一发布臂，两条触发路都 `--publish never` 打包，tag 那条路再由
    # 唯一的「发布到 GitHub Release」步骤建 Release 并上传。触发器、写权限仍是 workflow 级
    # 结构；打包/上传与资产接线交给 `_release_wiring` 读真实 `run` 代码，注释无法喂绿。
    ci_text = read_text((ROOT / ".github" / "workflows" / "ci.yml"), errors="strict")
    if not re.search(r"(?m)^\s+push:\s*$", ci_text) or not re.search(
        r"(?m)^\s+-\s*['\"]?v\*", ci_text
    ):
        problems.append("ci.yml 的 on: 里没有 push.tags v*：推 tag 不触发打包，Release 永远空着")
    if not re.search(r"(?m)^permissions:\s*\n(?:\s*#.*\n)*\s+contents:\s*write\s*$", ci_text):
        problems.append("ci.yml 缺 `permissions: contents: write`：建 Release 缺了死在 403")
    problems.extend(_release_wiring(ci_text))

    # ④ `SHA256SUMS` 那条腿：按 YAML 结构读 step、再按真实代码判语句，不按全文子串判
    # （理由见 docstring 末段）。读不动 ci.yml 就等于这条腿没在量东西，所以解析失败直接红
    # （与 `_imported_modules` 里"解析失败不许静默返回 []"同一条纪律）。
    sums = _sha256sums_wiring(ci_text)
    problems.extend(sums)

    # 壳的依赖：electron-updater 必须在 shell/package.json 的 dependencies（不是 devDependencies
    # —— 它是运行期 require 的，打进 asar 的那份靠它）。
    pkg_path = ROOT / "shell" / "package.json"
    if pkg_path.exists():
        pkg = json.loads(read_text(pkg_path, errors="strict"))
        if "electron-updater" not in (pkg.get("dependencies") or {}):
            problems.append("electron-updater 不在 shell 的 dependencies（运行期 require 不到）")

    out(
        "update feed parity",
        not problems,
        "; ".join(problems)
        if problems
        else (
            f"三处 feed 同指 {cfg_repo}｜latest.yml 由 ci.yml 产出并在正式 tag 上发布"
            "｜预发布 tag 被版本闸拒绝"
            "｜updater 在 dependencies"
        ),
    )
    if problems:
        fails.append(f"update feed out of sync: {problems}")


def _ci_steps(ci_text: str) -> list[dict]:
    """把 ci.yml 读成「全部 step」的扁平列表（每个 job 的 steps，dict 形状）。

    PyYAML 在门禁里是可用的（`requirements/requirements.lock` 里由开发族带进来，本机与 CI
    装同一把锁），但**顶层 `on:` 会被读成布尔键 `True`**（YAML 1.1 的 `on` = true）——
    这里不读 `on:`，所以不影响；读 jobs 只需要字符串键。
    """
    import yaml  # 局部 import：这条判据是唯一需要真 YAML 的地方，别让整个模块为它付费

    doc = yaml.safe_load(ci_text)
    if not isinstance(doc, dict):
        raise ValueError("ci.yml 顶层不是映射")
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict):
        raise ValueError("ci.yml 没有 jobs 映射")
    steps: list[dict] = []
    for job in jobs.values():
        if isinstance(job, dict):
            for step in job.get("steps") or []:
                if isinstance(step, dict):
                    steps.append(step)
    return steps


def _strip_powershell_comments(text: str) -> str:
    """剥掉 PowerShell 行注释与块注释，引号内的 `#` / `<#` 不当注释。

    保持原文长度与换行位置不变：后面用同一偏移量从「脱注释正文」取路径字面量、从
    「遮蔽字符串后的骨架」识别命令，两份切片不会错位。
    """
    chars = list(text)
    i = 0
    quote: str | None = None
    in_block = False
    n = len(text)
    while i < n:
        ch = text[i]
        if in_block:
            if ch == "#" and i + 1 < n and text[i + 1] == ">":
                chars[i] = chars[i + 1] = " "
                i += 2
                in_block = False
            else:
                if ch not in "\r\n":
                    chars[i] = " "
                i += 1
            continue
        if quote == "'":
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if quote == '"':
            if ch == "`" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch == "`" and i + 1 < n:
            i += 2
            continue
        if ch == "<" and i + 1 < n and text[i + 1] == "#":
            chars[i] = chars[i + 1] = " "
            i += 2
            in_block = True
            continue
        if ch == "#":
            while i < n and text[i] not in "\r\n":
                chars[i] = " "
                i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        i += 1
    return "".join(chars)


def _mask_powershell_strings(text: str) -> str:
    """把 PowerShell 引号字符串遮成空格（保留长度和换行），只留代码骨架。"""
    chars = list(text)
    i = 0
    quote: str | None = None
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is None:
            if ch == "`" and i + 1 < n:
                i += 2
                continue
            if ch in ("'", '"'):
                quote = ch
                chars[i] = " "
            i += 1
            continue
        if ch not in "\r\n":
            chars[i] = " "
        if ch == "`" and i + 1 < n:
            if text[i + 1] not in "\r\n":
                chars[i + 1] = " "
            i += 2
            continue
        if ch == quote:
            if i + 1 < n and text[i + 1] == quote:
                if text[i + 1] not in "\r\n":
                    chars[i + 1] = " "
                i += 2
                continue
            quote = None
        i += 1
    return "".join(chars)


def _powershell_command_segments(cleaned: str) -> list[tuple[str, str, int]]:
    """按语句/管道边界切 `run`，返回 `(正文, 遮蔽字符串后的骨架, 起始偏移)`。

    反引号续行（含 `npm run package` 与 `gh release upload` 的常见多行写法）不切；
    引号里的分隔符也被遮罩，不会把 `throw "a; b"` 切出一段伪命令。
    """
    masked = _mask_powershell_strings(cleaned)
    segments: list[tuple[str, str, int]] = []
    start = 0
    i = 0
    n = len(masked)

    def emit(end: int) -> None:
        skeleton = masked[start:end]
        if skeleton.strip():
            segments.append((cleaned[start:end], skeleton, start))

    while i < n:
        ch = masked[i]
        cut = 0
        if ch in "\r\n":
            newline_end = i + (2 if ch == "\r" and i + 1 < n and masked[i + 1] == "\n" else 1)
            prev = i - 1
            while prev >= start and masked[prev] in " \t":
                prev -= 1
            if prev >= start and masked[prev] == "`":
                i = newline_end
                continue
            cut = newline_end - i
        elif ch in ";{}":
            cut = 1
        elif ch == "|":
            cut = 2 if i + 1 < n and masked[i + 1] == "|" else 1
        elif ch == "&" and i + 1 < n and masked[i + 1] == "&":
            cut = 2
        if cut:
            emit(i)
            i += cut
            start = i
        else:
            i += 1
    emit(n)
    return segments


def _powershell_expression_end(masked: str, start: int) -> int:
    """从赋值等号后找表达式结尾；括号内的换行不算结束。"""
    depth = 0
    i = start
    while i < len(masked):
        ch = masked[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth:
            depth -= 1
        if depth == 0 and ch == ";":
            return i
        if depth == 0 and ch in "\r\n":
            width = 2 if ch == "\r" and i + 1 < len(masked) and masked[i + 1] == "\n" else 1
            prev = i - 1
            while prev >= start and masked[prev] in " \t":
                prev -= 1
            if prev >= start and masked[prev] == "`":
                i += width
                continue
            return i
        i += 1
    return len(masked)


def _powershell_assignments(
    cleaned: str,
) -> dict[str, list[tuple[int, str, str]]]:
    """收集 `$var = …` / `$var += …`，供 `gh release upload … @assets` 反查资产列表。"""
    masked = _mask_powershell_strings(cleaned)
    found: dict[str, list[tuple[int, str, str]]] = {}
    for match in re.finditer(r"(?<![$\w])\$([A-Za-z_][\w:]*)\s*(\+=|=)(?!=)", masked):
        end = _powershell_expression_end(masked, match.end())
        name = match.group(1).casefold()
        found.setdefault(name, []).append(
            (match.start(), cleaned[match.end() : end].strip(), masked[match.end() : end])
        )
    return found


def _command_probe(full: str, skeleton: str) -> tuple[str, str]:
    """去掉行首赋值与调用符 `&`，让 `$r = gh …` / `& npm …` 也能认出命令头。"""
    prefix = re.match(r"^\s*(?:\$[A-Za-z_][\w:]*\s*(?:\+=|=)\s*)?(?:&\s*)?", skeleton)
    offset = prefix.end() if prefix else 0
    return full[offset:], skeleton[offset:]


_PACKAGE_COMMAND = re.compile(
    r"^(?:(?:npm|pnpm|yarn)(?:\.cmd)?\s+(?:run\s+)?package"
    r"|(?:npx(?:\s+(?:--yes|-y))?|pnpm\s+exec|yarn\s+dlx)\s+electron-builder(?:\.cmd)?"
    r"|(?:[^\s]*[\\/])?electron-builder(?:\.cmd)?)(?=\s|$)",
    re.IGNORECASE,
)
_GH_RELEASE_COMMAND = re.compile(r"^gh(?:\.exe)?\s+release\s+(create|upload)\b", re.IGNORECASE)
_PUBLISH_NEVER = re.compile(r"(?i)(?:^|\s)--publish(?:=|\s+)[\"']?never(?=[\"'\s]|$)")
_PUBLISH_ALWAYS = re.compile(r"(?i)(?:^|\s)--publish(?:=|\s+)[\"']?always(?=[\"'\s]|$)")
_VARIABLE_REF = re.compile(r"[@$]([A-Za-z_][\w:]*)")


def _uploaded_assets(
    full: str,
    skeleton: str,
    assignments: dict[str, list[tuple[int, str, str]]],
    command_start: int,
) -> tuple[bool, bool]:
    """返回一次 upload 的 `(带 latest.yml, 带 SHA256SUMS)`，支持 `@assets` 间接引用。"""
    latest = "latest.yml" in full.casefold()
    sums = "sha256sums" in full.casefold()
    pending = {name.casefold() for name in _VARIABLE_REF.findall(skeleton)}
    seen: set[str] = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for position, expression, expression_skeleton in assignments.get(name, []):
            if position >= command_start:
                continue
            lower = expression.casefold()
            latest = latest or "latest.yml" in lower
            sums = sums or "sha256sums" in lower
            pending.update(ref.casefold() for ref in _VARIABLE_REF.findall(expression_skeleton))
    return latest, sums


def _release_wiring(ci_text: str) -> list[str]:
    """按真实 `run` 代码核对打包固定 `--publish never`，且上传只走 gh release。"""
    try:
        steps = _ci_steps(ci_text)
    except Exception as exc:  # noqa: BLE001 —— 读不动就是红，不许静默绿
        return [f"ci.yml 解析失败：{exc}（发布链接线没法判）"]
    if not steps:
        return ["ci.yml 里一个 step 都没读到（发布链接线在空转）"]

    packages: list[str] = []
    has_create = False
    has_upload = False
    upload_has_latest = False
    for step in steps:
        script = step.get("run")
        if not isinstance(script, str):
            continue
        cleaned = _strip_powershell_comments(script)
        assignments = _powershell_assignments(cleaned)
        for full, skeleton, start in _powershell_command_segments(cleaned):
            probe_full, probe_skeleton = _command_probe(full, skeleton)
            if _PACKAGE_COMMAND.match(probe_skeleton):
                packages.append(probe_full.strip())
            gh = _GH_RELEASE_COMMAND.match(probe_skeleton)
            if not gh:
                continue
            if gh.group(1).casefold() == "create":
                has_create = True
            else:
                has_upload = True
                latest, _ = _uploaded_assets(probe_full, probe_skeleton, assignments, start)
                upload_has_latest = upload_has_latest or latest

    problems: list[str] = []
    if not packages:
        problems.append(
            "ci.yml 没有真实执行打包命令（`npm run package` / `electron-builder`）："
            "Release 永远没有安装包"
        )
    else:
        always = [cmd for cmd in packages if _PUBLISH_ALWAYS.search(cmd)]
        missing_never = [cmd for cmd in packages if not _PUBLISH_NEVER.search(cmd)]
        if always:
            problems.append(
                "ci.yml 的真实打包命令仍带 `--publish always`："
                "上传必须只走 `gh release create/upload`"
            )
        elif missing_never:
            problems.append(
                "ci.yml 的打包命令没带 `--publish never`："
                "electron-builder 可能自行发布并并发建重复 Release"
            )
    if not has_create:
        problems.append("ci.yml 没有真实执行 `gh release create`：tag 推送不会建 Release")
    if not has_upload:
        problems.append(
            "ci.yml 没有真实执行 `gh release upload`：安装包与 `latest.yml` 没上传到 Release"
        )
    elif not upload_has_latest:
        problems.append(
            "ci.yml 的 `gh release upload` 没接上 `latest.yml`：自动更新 feed 不在 Release 里"
        )
    version_gate = next(
        (
            step
            for step in steps
            if isinstance(step.get("name"), str)
            and "版本闸" in step["name"]
            and isinstance(step.get("run"), str)
        ),
        None,
    )
    if version_gate is None:
        problems.append("ci.yml 没有版本闸 step：预发布 tag 会被当正式版发布（beta 通道已退役）")
    else:
        gate_code = _strip_powershell_comments(version_gate["run"])
        if not re.search(r"\$want\s+-match\s+['\"]-['\"]", gate_code):
            problems.append(
                "ci.yml 版本闸没有拒绝带预发布段的 tag：beta 已退役，"
                "v0.1.0-beta.1 会被当成正式版推给稳定用户"
            )
        elif "throw" not in gate_code:
            problems.append("ci.yml 版本闸识别了预发布 tag 却没有 throw 中止")
    return problems


def _sha256sums_wiring(ci_text: str | None = None) -> list[str]:
    """`SHA256SUMS` 的生成、哈希来源与 Release 接线是否真在 ci.yml 的 run 代码里。"""
    problems: list[str] = []
    ci_path = ROOT / ".github" / "workflows" / "ci.yml"
    if ci_text is None:
        if not ci_path.exists():
            return [f"{ci_path.relative_to(ROOT).as_posix()} 不见了（这条尺子的输入丢了）"]
        ci_text = read_text(ci_path, errors="strict")
    try:
        steps = _ci_steps(ci_text)
    except Exception as exc:  # noqa: BLE001 —— 读不动就是红，不许静默绿
        return [f"ci.yml 解析失败：{exc}（SHA256SUMS 那条腿没法判）"]
    if not steps:
        return ["ci.yml 里一个 step 都没读到（SHA256SUMS 那条腿在空转）"]

    gen = up = hash_ok = False
    for step in steps:
        script = step.get("run")
        if not isinstance(script, str):
            continue
        cleaned = _strip_powershell_comments(script)
        assignments = _powershell_assignments(cleaned)
        for full, skeleton, start in _powershell_command_segments(cleaned):
            probe_full, probe_skeleton = _command_probe(full, skeleton)
            if re.match(r"^Set-Content\b", probe_skeleton, re.IGNORECASE) and (
                "sha256sums" in probe_full.casefold()
            ):
                gen = True
            if re.search(r"\bGet-FileHash\b", probe_skeleton, re.IGNORECASE) and re.search(
                r"(?i)-Algorithm\s+[\"']?SHA256\b", probe_full
            ):
                hash_ok = True
            gh = _GH_RELEASE_COMMAND.match(probe_skeleton)
            if gh and gh.group(1).casefold() == "upload":
                _, has_sums = _uploaded_assets(probe_full, probe_skeleton, assignments, start)
                up = up or has_sums

    if not gen:
        problems.append(
            "ci.yml 没有生成 SHA256SUMS 的语句（`Set-Content … SHA256SUMS`）："
            "发布资产没有校验和，不签名的那一半代价就没被补上"
        )
    if not hash_ok:
        problems.append("ci.yml 里没有 `Get-FileHash -Algorithm SHA256`：SHA256SUMS 的哈希来源不对")
    if not up:
        problems.append(
            "ci.yml 没有 `gh release upload … SHA256SUMS`：清单生成了却没挂上 Release，"
            "下载的人拿不到它"
        )
    return problems


def check_changelog() -> None:
    """当前版本必须在 `CHANGELOG.md` 里有一节 —— "tag 与 CHANGELOG 节共存"的本地代理。

    2026-10-04 快照「版本四处手抄、无 CHANGELOG」那一格的验收是"bump 0.4.0 后四处一致
    门禁绿；tag 与 CHANGELOG 节共存"。tag 那一半归发布链（2026-12-25 起推 `v*` tag 触发
    `ci.yml` 发 Release；这条尺子不查 git 里有没有 tag —— 门禁要能在没克隆完整历史的
    环境里跑），能在门禁里判的是另一半：**改了号就得有那一节**。没有这条尺子，
    `bump_version.py` 生成的草稿只是"好心"，而好心拦不住"只改号、不写变更史" ——
    847 条提交零变更史就是这么长出来的。

    判据只问三件文件级事实（不猜语义、不检查文笔）：文件在、有 `## [Unreleased]`
    这个落点、有当前 `pyproject` 版本那一节。
    """
    path = ROOT / "CHANGELOG.md"
    problems: list[str] = []
    pyproject = ROOT / "pyproject.toml"
    version = None
    if pyproject.exists():
        # 走 tomllib 而不是 `re.search(r'^version = "…"')`（P3-9「tomllib 化」）：
        # 正则要求**行首零缩进**且恰好是双引号 —— 版本一旦缩进、换单引号、或别的表里
        # 先出现一个 `version = …`，它要么匹配错那一格，要么干脆匹配不到而**静默返回
        # None**（于是这一条"版本必须有 CHANGELOG 节"就变成了恒绿 —— 判据变摆设，
        # 与 `_imported_modules` AST 化那次是同一个坑）。按 TOML 结构读 `[project].version`
        # 才是在问"这一格的值"，而不是在文本里找一个长得像的行。
        try:
            parsed = tomllib.loads(read_text(pyproject, errors="strict"))
            version = parsed.get("project", {}).get("version")
        except (tomllib.TOMLDecodeError, OSError):
            version = None
    if not path.exists():
        problems.append("CHANGELOG.md 不见了（版本改了却没有变更史）")
    else:
        text = read_text(path, errors="strict")
        if not re.search(r"(?m)^## \[Unreleased\]", text):
            problems.append("`## [Unreleased]` 那一节不见了（新条目没有落点）")
        released = re.findall(r"(?m)^## \[([^\]]+)\]", text)
        if version and version not in released:
            problems.append(
                f"当前版本 {version} 在 CHANGELOG 里没有节（现有的：{released or '无'}）"
                " —— 跑 scripts/tools/bump_version.py 会连草稿一起生成"
            )
    ok = not problems
    out(
        "changelog",
        ok,
        "; ".join(problems[:3])
        if problems
        else f"当前版本 {version} 有节，`## [Unreleased]` 在（机械草稿 + 人工编辑）",
    )
    if not ok:
        fails.append(f"changelog missing: {problems}")


def check_coverage_threshold() -> None:
    """覆盖率阈值只有一处（pyproject 的 ``fail_under``），三份活文档抄它，读数不许低于它。

    三数分工：全局平均 90（``pyproject.toml`` 的 ``fail_under``，本尺子管）、分模块地板 85
    与改动行 95（``coverage-checks.json`` 的 ``floor`` / ``diff``，由 ``dev-skills`` 通用层
    runner 管；这里不抄第二份数值）。

    覆盖率基线补完、阈值从 85 抬到 90 那一刀先盘点了这个数字住过几处家：配置、门禁步骤名、
    读数键、测试断言、散文 —— 抬一次要同步改七八处，漏一处就是静默漂。那一刀把身份与政策
    分了家（步骤名不再带数字：名字是身份，政策只归 ``fail_under``；断言由测试逼着改在配置
    那一处），剩三份散文由这条尺子管：

    ① README / 架构总览 / 开发流程里每个「阈值 N%」或「覆盖率≥N%」短语必须等于配置，
       **每个文件至少命中一处** —— 整个短语被删掉同样红：尺子失去主体，比数字错更难发现
       （形状上正是"缺一个键"与"这档本来不量"长得一样那一族）；
    ② 上一趟读数的 ``coverage_percent`` 不许低于阈值 —— "先落基线读数再定新阈值"这句
       规矩的机器化：线抬到读数之上，当场红，不必等下一次覆盖率实跑才发现判据立错了。

    两臂变异照红：只改散文的数字 → ①红；改配置到高于现读数的值 → ①②都红。
    读数文件不存在则②跳过（没跑过门禁不是缺陷，与"未知不拦"同一条纪律）。

    已知的假阳性面，记在这里而不是等人当缺陷报：README 若出现与覆盖率无关的「阈值 N%」
    （比如某个演示参数），这条也会要求它等于 ``fail_under`` —— 那时红是提醒来收窄这条
    规则，而不是悄悄放行。归档文档不扫：历史记录保持原样是原则。
    """
    problems: list[str] = []
    threshold: int | None = None
    pyproject = ROOT / "pyproject.toml"
    if pyproject.exists():
        cfg = tomllib.loads(read_text(pyproject, errors="strict"))
        threshold = cfg.get("tool", {}).get("coverage", {}).get("report", {}).get("fail_under")
    if threshold is None:
        # 配置里没有这一格是确认的负面：coverage.py 缺 fail_under 等于不设防，而命令行里
        # 那份副本早被"不许有第二份"的判据禁掉了 —— 所以这里必须响，不能当未知跳过。
        problems.append("pyproject 的 [tool.coverage.report] 没有 fail_under（阈值静默消失）")
    else:
        pattern = re.compile(r"阈值\s*(\d+)%|覆盖率≥\s*(\d+)%")
        for rel in ("README.md", "docs/架构总览.md", "docs/开发流程.md"):
            path = ROOT / rel
            if not path.exists():
                problems.append(f"{rel} 不见了（里面抄着覆盖率阈值）")
                continue
            hits = [g1 or g2 for g1, g2 in pattern.findall(read_text(path))]
            if not hits:
                problems.append(f"{rel} 里找不到阈值短语（尺子失去主体 —— 是短语变了形吗）")
            bad = sorted({h for h in hits if int(h) != int(threshold)})
            if bad:
                problems.append(
                    f"{rel} 写的阈值 {bad} 与 pyproject 的 fail_under {threshold} 不一致"
                )
        readings_path = ROOT / "docs" / "gate-readings.json"
        if readings_path.exists():
            try:
                readings = json.loads(read_text(readings_path, errors="strict"))
            except ValueError:
                problems.append("gate-readings.json 读不出 JSON（产物坏了，另说）")
            else:
                cov = readings.get("coverage_percent")
                if cov is not None and float(cov) < float(threshold):
                    problems.append(
                        f"上一趟读数覆盖率 {cov}% 低于阈值 {threshold}%"
                        "（线抬到读数之上了 —— 先补用例把读数抬过线，或把线降回去）"
                    )
    ok = not problems
    out(
        "coverage threshold",
        ok,
        "; ".join(problems[:4])
        if problems
        else f"阈值 {threshold}% 单源于 pyproject，三份散文各至少一处且一致，读数高于它",
    )
    if not ok:
        fails.append(f"coverage threshold: {problems}")


#: 「这一轮在为谁」的**隐式读取点登记处**（2026-10-04 审查快照"身份显式化"那一格的尺子）。
#: 键 = `文件::所属函数`（**不写行号**：行号会随任何一次编辑漂，名字不会）。
#: 判据只认 `active_user_id(...)` 这一种调用形状 —— 它是那枚 ContextVar 唯一的读侧，
#: 而它的 `fallback` 实参就是"没绑过就悄悄用实例主人"这件事发生的地方。
#:
#: **从 5 条收到 3 条（快照验收"调用点 ≤3"达标）**，收掉的两条按"身份显式随 state 走"改：
#:   ① `features/proactive.py::chat_memory` → `memory_provider` 第三个参数显式收
#:      `state["user_id"]`（图从 state 现传，没传 = 直连门面/老线程，落实例主人 ——
#:      与从前回落语义逐字节相同）；
#:   ② `core/bootstrap.py::build_graph` 的 `settings_resolver` → 签名改
#:      `Callable[[str | None], Settings]`，owner 由 `_turn_backend` 从 state 取了现传。
#: 收拢时**尺子自己作证了它在工作**：代码改完、名单未改的那一刻跑一致性，stale 臂精确点名
#: 这两条（`build_graph` / `chat_memory`）而"未登记"臂是空的 —— 即搬动没有引入新的隐式读。
#:
#: 留下的 3 条都是**结构上挪不动**的（各写清为什么）：
#:   * `core/agent/graph.py` 那两个 `bound_user(...)` 不算在内 —— 那是**绑**的一侧，不是读；
#:   * `api/main.py::_host_registry_factory`：域工具对模型必须看起来**零参数**（否则模型能
#:     自己填"我是谁"），所以工具的 `current_user` 只能是装配期定下的零参闭包，运行期现问；
#:   * `core/models/model_resolver.py::resolve_role_model`：凭据按本轮主人取（M2d），且它带
#:     `user_id` 显式入参给跨线程调用方 —— **只有没传且没绑**才走这里；
#:   * `core/memory/::make_memory_tool.memory_save`：工具签名里刻意没有 user_id（同上那条
#:     零参纪律），调用方（tools 节点）手里有 state 却没法塞进工具入参 —— 这是①收拢后
#:     **唯一**留下的现问点，也是"为什么不直接改图入口就完事"的答案。
#:
#: 判据两臂都红：多一处即红（隐式读身份不许扩散），登记了而调用已不在也红（连"为什么"
#: 一并删，不许留死条目 —— 与 `api domain seams` 的"清单里没有死条目"同纪律）。
IDENTITY_IMPLICIT_READS: dict[str, str] = {
    "src/rolecard_agent/api/main.py::_host_registry_factory": "工具对模型零参",
    "src/rolecard_agent/core/models/model_resolver.py::resolve_role_model": "凭据按本轮主人取",
    "src/rolecard_agent/core/memory/__init__.py::make_memory_tool.memory_save": (
        "工具签名里没有 user_id"
    ),
}


def _enclosing_func(tree: ast.Module) -> dict[int, str]:
    """每个节点的** enclosing 函数链**（`a.b` 形式，模块级记 `<module>`）。

    从节点往上走 parent 链，遇到函数就收名字，最后倒序拼接：嵌套函数（工具闭包、
    节点闭包）会带上外层，`make_memory_tool.memory_save` 这种就是靠它认出来的。

    两遍 `ast.walk` 改成一遍（2026-12-24）：原来先 walk 一遍建 parent 表、再 walk 一遍
    对**每个节点**沿 parent 链往上走 —— 单条树实测 2.02s / 155 次调用，而 `src/**` 的树
    动辄几千节点，每条链都要重走一遍外层。这里改成一个 DFS：进节点时把"当前所在的函数名"
    压栈，`id(node)` 直接记成 `".".join(stack)`。结果与原来**逐节点等价**（同样的链、
    同样的 `<module>` 兜底），但每个节点只被访问一次、每个名字只被拼一次。
    """
    # 显式栈（不用递归）：`a + a + a + …` 这种左深链能有几千层，递归版会在长表达式上
    # 撞 RecursionError —— 那是"提速把判据跑挂"的典型翻车法。
    out_map: dict[int, str] = {id(tree): "<module>"}
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, chain = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                # 函数**自己**那个节点算外层（原来的 parent 链是从它往上走，不数它自己），
                # 只有它的孩子（参数、默认值、函数体）才把它的名字算进链里。
                out_map[id(child)] = chain or "<module>"
                stack.append((child, f"{chain}.{child.name}" if chain else child.name))
            else:
                out_map[id(child)] = chain or "<module>"
                stack.append((child, chain))
    return out_map


def check_identity_implicit_reads_are_registered() -> None:
    """`active_user_id` 的每一处调用都得在登记名单里（身份不许继续隐式传播）。

    为什么立这把尺子：这一族缺陷的症状不是报错，是**悄悄换了一个人** —— 请求期漏了图入口
    的绑定，那条路径就读别人的记忆、花别人的 key，而它跑得很好。10-05 实测整套用例共
    触发回落 18 次，逐条归因后**没有一次是现行缺陷**（10 次是测试故意自证、6 次是后台
    调度器替实例主人冒话=设计如此、2 次是测试直接调工具函数不经图节点）；所以这一格的
    价值不在"修一个 bug"，在于**把扩散钉住**：以后谁再新加一处隐式读身份，必须来说清
    为什么这根管子只能这样接。

    判据用 AST 找**调用**（`ast.Call` 的函数名是 `active_user_id`），不是 grep 文本：
    本仓那几处 docstring/注释里提"active_user_id(实例主人)"是必要的说明，按文本数会把
    解释者数成越层者（`audit action vocabulary` 与 `api holds no sql` 都栽过一次，
    改法都是"读 AST 的常量/调用位置"）。
    两臂都要红：出现没登记的红；登记了而那处调用已经不在，也红。
    反向防空转：一条都没扫到 = 这个函数被改名或删了，尺子不该安静地绿。
    """
    src = ROOT / "src" / "rolecard_agent"
    found: dict[str, str] = {}
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        # 定义那一侧自己不算（`base/identity.py` 里的 def 与被包住的实现不是"读"）。
        if rel.endswith("base/identity.py"):
            continue
        tree = parse_ast(path)
        if tree is None:
            continue
        funcs = _enclosing_func(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Name):
                name = fn.id
            elif isinstance(fn, ast.Attribute):
                name = fn.attr
            else:
                name = ""
            if name != "active_user_id":
                continue
            found[f"{rel}::{funcs[id(node)]}"] = rel

    unregistered = sorted(k for k in found if k not in IDENTITY_IMPLICIT_READS)
    stale = sorted(k for k in IDENTITY_IMPLICIT_READS if k not in found)
    hollow = not found
    ok = not unregistered and not stale and not hollow
    if hollow:
        detail = "src 里一处 `active_user_id` 调用都没扫到（函数被改名/删除？判据在空转）"
    elif ok:
        detail = f"{len(found)} 处隐式读身份全在登记内"
    else:
        detail = f"未登记：{unregistered}；登记过时：{stale}"
    out("identity implicit reads registered", ok, detail)
    if unregistered:
        fails.append(
            "active_user_id() called outside the registered seams: "
            f"{unregistered}（登记处见 check_consistency.IDENTITY_IMPLICIT_READS；"
            "新加一处隐式读身份要先说清为什么不能显式传）"
        )
    if stale:
        fails.append(
            f"identity implicit-read registry is stale: {stale} —— 那几处调用已经不在，"
            "把登记与它的'为什么'一起删掉，别留死条目"
        )
    if hollow:
        fails.append(
            "identity-implicit-reads check is hollow: no active_user_id() call found in src"
        )


def check_session_thread_write_seam() -> None:
    """`session_thread` 的写 SQL 只许住在 storage 层（`R102-05` 第二步的尺子）。

    这条表从前有七个写入者：`api/routers/sessions.py`（5 处）、`core/sync.py`（2，该模块
    后迁 `features/`）、
    `core/reachout/inbox.py`（后迁 `features/`）、`core/memory/memory_distill.py`、
    `roles/service.py` 与已删除的 `api/routers/sync.py` 各 1 —— 而它的每一条写都有道理（毫秒
    `updated_at` 是为了侧栏同秒能分先后、`title` 的 `COALESCE` 是"只兜第一次"、
    `distilled_at_seq` 是游标不是计数）。
    道理散在七处，就等于哪一处都没有：`R102-62` 抄 7 遍的那条 SQL 是同一件事。

    判据只数**代码里的字符串常量**（与 `audit action vocabulary` 同一条纪律：注释里提到
    "从前有七处"不该把自己数成第八处）。允许的两份是 `storage/threads.py`（产品写链）与
    `storage/db.py`（形状迁移与身份重命名 —— 那是 schema 的事，不是会话的事）。
    反向还有一臂：repository 里必须**真的**躺着这些写点，不然"只许住在这里"会被掏空成
    一条永不说话的判据。
    """
    seam = {"src/rolecard_agent/storage/threads.py", "src/rolecard_agent/storage/db.py"}
    markers = ("INSERT INTO session_thread", "UPDATE session_thread", "DELETE FROM session_thread")
    offenders: list[str] = []
    in_seam = 0
    for path in sorted((ROOT / "src" / "rolecard_agent").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = parse_ast(path)
        if tree is None:
            continue
        found = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and any(marker in node.value for marker in markers)
        ]
        if not found:
            continue
        if rel in seam:
            in_seam += len(found)
        else:
            offenders.extend(f"{rel}:{line}" for line in found)

    hollow = in_seam < 5
    ok = not offenders and not hollow
    detail = (
        f"repository 里 {in_seam} 条写语句，登记接缝外 0 条"
        if ok
        else (
            f"越层写 session_thread：{offenders}"
            if offenders
            else f"接缝被掏空：repository 里只剩 {in_seam} 条写语句（<5）"
        )
    )
    out("session_thread write seam", ok, detail)
    if offenders:
        fails.append(
            "session_thread is written outside the storage repository: "
            f"{offenders}（写链唯一出处见 storage/threads.py）"
        )
    if hollow:
        fails.append(
            "session_thread write seam is hollow: storage/threads.py must hold the "
            "write statements it claims to own"
        )


#: 评测脚本（`scripts/tools/run_eval.py`）打过的 API 路径前缀 —— 这把尺子只盯这一个消费者。
#: 为什么是"消费者清单"而不是"全局扫所有脚本"：脚本里出现一个字符串不等于它在调 API
#: （日志文案、注释、示例都长这样）。真正会出事的是**驱动真实 API 的评测/冒烟脚本**
#: —— 它调错端点时不会崩，只会安静地全红（本仓 2026-10-27 的实况：评测集 0/11，
#: 报错是"Host 不是回环地址"与"HTTP 405"，而不是"端点没了"）。
_EVAL_HARNESS = "scripts/tools/run_eval.py"


def _path_literal(node: ast.AST) -> str | None:
    """从 AST 节点里取出路径字面量；f-string 还原成 `{}` 占位的形状。

    **f-string 必须一起看**：评测脚本打的多是 `f"/api/session/{thread_id}/messages"`
    这样的动态路径 —— 只认 `ast.Constant` 的话，这把尺子会**看不见它们**，于是
    "端点退役"那一类漂移从它眼皮底下走过去（2026-10-27 实测：改造后尺子报绿，
    而脚本里明明还留着退役的 `/api/plugins/.../toggle`）。占位段一律抹成 `{}`，
    与路由表侧用同一个 `_norm` 抹平，两边就能对上。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def check_eval_harness_api_paths() -> None:
    """评测脚本打过的 API 路径必须真实存在（端点退役 = 评测全红且没人知道）。

    **病根（2026-10-27 实查，不是推测）**：`run_eval.py` 一直打 `/api/plugins/{d}/toggle`，
    那个端点在 2026-10-24 的"域常开"改造里**退役**了 —— 域一律常开，工具可见性改由
    角色的 `tool_whitelist` 决定。评测脚本没跟着改，于是每一趟评测的 11 条用例
    全部死在**对齐那一步**（先是来源护栏 403，改成回环后是 405），通过率恒为 0%，
    而报告本身照常生成 —— 一份"0% 通过率"的报告躺在 docs/eval/ 里没人当回事。

    为什么这类漂移必须由机器拦：端点退役是**有意**的架构决定，但**忘记改调用方**
    不是。调用方的错不会让任何测试红（评测要真模型才跑得动），只会让指标恒为 0。

    判据：从 `src/rolecard_agent/api/` 的路由装饰器里抽出全部路径字面量，
    再把评测脚本里出现的 `/api/...` 字面量（带 f-string 的按前缀截断）逐条对账。
    对不上的红 —— **不许"看着差不多"放行**：端点路径差一个词就是 404/405。

    为什么用**静态字面量**而不是建 app 跑一遍：建 app 要装依赖、跑播种、几百毫秒到
    数秒，而尺子要跟着每次 push 跑；而且静态抽出来的路径与运行时 app.routes 是同一份
    事实（路由装饰器的字面量就是路由的来源）。
    """
    api_dir = ROOT / "src" / "rolecard_agent" / "api"
    known: set[str] = set()
    for path in sorted(api_dir.rglob("*.py")):
        tree = parse_ast(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if func.attr not in {"get", "post", "put", "patch", "delete"}:
                continue
            for arg in node.args:
                raw = _path_literal(arg)
                if raw is not None and raw.startswith("/api/"):
                    known.add(raw)
                # 多行装饰器里路径写在 `response_model=` 之后的位置参数 —— 同上处理。

    harness = ROOT / _EVAL_HARNESS
    if not harness.exists():
        out("eval harness api paths", True, f"{_EVAL_HARNESS} 不存在（跳过）")
        return
    tree, exc = parse_ast_ex(harness)
    if tree is None:
        # 文案照旧：`exc` 里那句带行列号的语法错是这条判据输出的一部分。
        out("eval harness api paths", False, f"{_EVAL_HARNESS} 解析失败：{exc}")
        fails.append(f"eval harness api paths: {_EVAL_HARNESS} 解析失败：{exc}")
        return

    called: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr not in {"get", "post", "put", "patch", "delete"}:
            continue
        for arg in node.args:
            raw = _path_literal(arg)
            if raw is not None and raw.startswith("/api/"):
                called.add(raw)

    # f-string 路径（`f"/api/roles/{role_id}"`）按"去掉占位段"后的前缀对账 ——
    # 占位段的位置用 `{}` 记着，比对时两侧都抹平。
    def _norm(p: str) -> str:
        return re.sub(r"\{[^}]*\}", "{}", p)

    known_norm = {_norm(p) for p in known}
    unknown = sorted(p for p in called if _norm(p) not in known_norm)
    ok = not unknown
    detail = (
        f"评测脚本打的 {len(called)} 条路径全在路由表内（api 层共 {len(known)} 条）"
        if ok
        else f"这些路径在 api 层不存在（端点退役或写错）：{unknown}"
    )
    out("eval harness api paths", ok, detail)
    if unknown:
        fails.append(
            "eval harness api paths: 评测脚本打了不存在的端点 "
            f"{unknown} —— 端点退役后调用方没跟着改，评测会安静地全红"
        )
