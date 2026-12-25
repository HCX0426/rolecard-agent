"""single-source 这一族的判据：同一件事的拼法/常量只许有一处真值（runtime 按主题再细分）。

收：产物路径、登记字面量、外观默认值、桌宠几何与命中外扩、夹取数学、本机服务端口、
依赖分层、updater 失败读数的主人。不收：界面接线（`ui`）、编码与门禁清单（`gate_io`）。
执行顺序由 registry.CHECKS 唯一决定，本文件只回答"这一族住哪"。
"""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys

from ..core import (
    ROOT,
    fails,
    out,
    parse_ast,
    read_text,
)
from ._ast import _div_chain_parts, _js_block_body


def check_artifact_single_source() -> None:
    """产物路径与安装包名的拼法只许有一处（`core/artifacts.py`），配置侧必须与它一致。

    为什么立这条（10-01，打包链台账 `R28-59`）：`build/sidecar/rolecard-backend` 从前由六个
    文件各拼一遍，装后那条 `_internal\\frontend\\dist` 由三个脚本各拼一遍，安装包名模式由四个
    地方各写一遍。漂移不会喊：`artifactName` 改了只有装机脚本那条会红，而下载卡按 glob 找 ——
    它会安静地判断"没有可下载的包"，界面于是**照设计**不渲染入口，缺陷长得像正常行为
    （"没有产物就不画死按钮"是刻意的，所以这个假象没有人会怀疑）。

    两半：**(a)** 谁都不许在自己的码里重新拼那几条路径（按字面形状找，不看文件名）；
    **(b)** 不能 import Python 的那两侧（`install_package.ps1` / `electron-builder.yml` /
    `ci.yml`）写的字面量必须与这里的常量**同形** —— 它们天生只能抄，那就每次对一遍。
    """
    sys.path.insert(0, str(ROOT / "src"))
    from rolecard_agent.core import artifacts  # noqa: PLC0415

    owner = "src/rolecard_agent/core/artifacts.py"
    banned = {
        '"build" / "sidecar': "用 artifacts.sidecar_bundle(root)",
        '"resources" / "rolecard-backend"': "用 artifacts.installed_backend_bundle",
        '"_internal" / "frontend"': "用 artifacts.installed_dist(root)",
        '"Programs" / "rolecard-agent"': "用 artifacts.installed_dir(local_appdata)",
        '"rolecard-agent-*.exe"': "用 artifacts.ARTIFACT_GLOB",
        '"rolecard-backend.exe"': '用 f"{artifacts.BACKEND_NAME}.exe"',
        '"win-unpacked"': "用 artifacts.unpacked_backend(release_dir)",
    }
    # 读的是 **AST 里的字符串常量**，不是原文（与 `single-source literals` 同一个取向）：
    # 注释里提一嘴"落在 build/sidecar 里"是这件东西的存在理由，不是第二处拼法。按原文比，
    # 这把尺子第一趟就红在自己的注释与自己的禁令表上 —— "新写的尺子把它防的毛病带进实现"
    # 这一形状本轮第三次（`R28-27` / `R28-31` / `R28-34`）。
    # 只豁免两格：出处文件本体（它当然要有这些字面量）与本文件（一把尺子必须能说出它禁什么）。
    exempt = {owner, pathlib.Path(__file__).relative_to(ROOT).as_posix()}
    offenders: list[str] = []
    for base in (ROOT / "src", ROOT / "scripts"):
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel in exempt:
                continue
            tree = parse_ast(path)
            if tree is None:
                continue
            for node in ast.walk(tree):
                haystack: list[str] = []
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    haystack.append(node.value)
                elif isinstance(node, ast.BinOp):
                    joined = _div_chain_parts(node)
                    if len(joined) > 1:
                        haystack.append(" / ".join(joined))
                for text in haystack:
                    for literal, remedy in banned.items():
                        if literal in text:
                            line = getattr(node, "lineno", 0)
                            offenders.append(f"{rel}:{line} 重拼了 {literal} —— {remedy}")
    if offenders:
        out("artifact single source", False, "; ".join(offenders[:4]))
        fails.append(f"artifact paths re-spelled: {offenders[:6]}")
        return

    # (b) 配置侧同形检查
    problems: list[str] = []
    builder = ROOT / "shell" / "electron-builder.yml"
    if builder.exists():
        text = read_text(builder)
        name_line = re.search(r"^\s*artifactName:\s*(\S+)\s*$", text, flags=re.M)
        if not name_line or not name_line.group(1).startswith(f"{artifacts.APP_NAME}-"):
            problems.append(
                f"electron-builder.yml 的 artifactName 不以 {artifacts.APP_NAME}- 开头"
                f"（读到 {name_line.group(1) if name_line else '没有这一行'}）"
            )
        to_line = re.search(r"^\s*to:\s*(\S+)\s*$", text, flags=re.M)
        if to_line and to_line.group(1) != artifacts.BACKEND_NAME:
            problems.append(
                f"electron-builder 的 extraResources to={to_line.group(1)}"
                f" ≠ {artifacts.BACKEND_NAME}"
            )
    ps1_path = ROOT / "scripts" / "install_package.ps1"
    ps1_raw = read_text(ps1_path)

    def ps1_shape(variable: str) -> str | None:
        """`$X = Join-Path … "一段路径"` 里引号内那段的**归一形状**（反斜杠折叠、小写）。"""
        match = re.search(rf"^\${variable}\s*=.*?\"([^\"]+)\"", ps1_raw, flags=re.M | re.S)
        if not match:
            return None
        return re.sub(r"\\+", "/", match.group(1)).lower()

    def expected(*parts: str) -> str:
        return "/".join(part.lower() for part in parts)

    got_exe = ps1_shape("installedExe")
    want_exe = expected(*artifacts.INSTALL_SUBDIR, f"{artifacts.APP_NAME}.exe")
    if got_exe is None:
        problems.append("读不到 install_package.ps1 里的 $installedExe 那条 Join-Path")
    elif got_exe != want_exe:
        problems.append(f"装后 exe={got_exe} 与出处不同形（应为 {want_exe}）")
    got_backend = ps1_shape("bUILT")
    want_backend = expected(
        "build",
        artifacts.SIDECAR_DIR.split("/")[1],
        artifacts.BACKEND_NAME,
        f"{artifacts.BACKEND_NAME}.exe",
    )
    if got_backend is not None and got_backend != want_backend:
        problems.append(f"ps1 里「刚构建那份」= {got_backend} 与出处不同形（应为 {want_backend}）")
    ci = read_text(ROOT / ".github" / "workflows" / "ci.yml")
    globs = set(re.findall(rf"{artifacts.APP_NAME}-[^\s'\"]*\.exe", ci))
    if globs and not all(re.match(rf"^{artifacts.APP_NAME}-[\w.*-]+\.exe$", g) for g in globs):
        problems.append(f"ci.yml 里的安装包模式与出处不同形：{sorted(globs)}")
    out(
        "artifact single source",
        not problems,
        f"路径与名字只有一处拼法；配置侧 {artifacts.APP_NAME} / {artifacts.BACKEND_NAME} 同形"
        if not problems
        else "; ".join(problems[:4]),
    )
    if problems:
        fails.append(f"artifact literals drift: {problems}")


#: 只许在**一处**出现的那些字面量：`值 → 唯一归属文件`（`R28-13`/`R28-14` 的结构性收口）。
#: 读的是 AST 里的字符串常量，**docstring 不算**：说明性文字里写死模型名是刻意的
#: （`core/agent/nodes.py` 那段"同一台机 qwen3-vl:8b 关掉连接后 0.30s"记的是当时那台机器上那个
#: 模型的实测），而**默认值/字典里再抄一份就是第二个事实面** —— 换默认值时它静静留在原地，
#: 症状是"改了没生效"，正是本仓这一轮抓了三次的同一族。
SINGLE_SOURCE_LITERALS = {
    "https://api.siliconflow.cn/v1": "src/rolecard_agent/config.py",
    "qwen3-vl:8b": "src/rolecard_agent/config.py",
    # 毫秒 touch 的唯一出处（`R102-62`）：从前抄在 7 处，精度依据只活在注释里 ——
    # 谁把它"顺手改简单"成 CURRENT_TIMESTAMP（秒级），侧栏同秒去歧就静默失效。
    "strftime('%Y-%m-%d %H:%M:%f', 'now')": "src/rolecard_agent/storage/threads.py",
}


def check_single_source_literals() -> None:
    """每个登记的字面量，代码里只许出现在它归属的那一个文件里。"""
    # 按文件收集"非 docstring 的字符串常量"命中的字面量。docstring 的识别方式：它是
    # `ast.Expr` 语句的值 —— 与"写在字典里的值"在 AST 上是两种位置，不是靠肉眼判的。
    #
    # **扫 `src/` 也扫 `scripts/`**（10-01，`R28-14` 的①）：从前只扫 src，于是那把管"唯一出处"
    # 的尺子正好看不见三份取证脚本各抄一遍同一个端点 —— 尺子的范围就是它的盲区。
    # 例外只有一个：**本文件自己**（它的表里必然写着那些字面量，把扫描者算进去等于永远红，
    # 与 `artifact single source` 豁免归属者与自身同一处理）。
    # **扫描根 = git 跟踪的全部文本件**（`R102-39`）：从前按目录名（src/scripts）+ `.py` 划界，
    # shell/、tests/、packaging/、.github/ 全在界外 —— 四臂变异当场证明"抄进 tests/ 三条全绿"，
    # 而真实照不见的那一份就住在 .github/workflows/ci.yml（已在它的使用现场改为 config 现读）。
    # 两类豁免，各写明理由：
    #   * 本文件自己（它的登记表里必然写着那些字面量，自指）；
    #   * **测试件**（`*.test.*` / tests 目录）：mock 载荷里的字面量是刻意的自足，
    #     让测试 import 生产常量等于让被测物替测试背书。
    # `-c core.quotepath=false` 是**这条尺子在 Linux 上的形状修正**（与 `gate.py` 的 `_git()`、
    # `scan_secrets.py` 的 `-z` 同一根因，2026-10-09 CI 现场量出）：CI 的 `core.quotepath`
    # 默认 **true**，git 会把非 ASCII 路径输出成带双引号的八进制转义 ⇒ 这一族文件"看着在
    # tracked 里、其实 `(ROOT / rel).exists()` 永远假"，被 `if ... .exists()` 静默丢掉。
    # 今天恰好为 0 命中（本仓非 ASCII 路径都是 `.md`，不在这些扩展名里）—— 那是巧合，
    # 不是安全：任何一份中文命名的 `.py`/`.toml` 一进来，这条判据就会静默看不见它。
    tracked = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "ls-files",
            "*.py",
            "*.yml",
            "*.yaml",
            "*.ts",
            "*.tsx",
            "*.js",
            "*.toml",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    ).stdout.splitlines()
    scanned = [ROOT / rel for rel in tracked if rel and (ROOT / rel).exists()] or [
        p for root in ("src", "scripts") for p in (ROOT / root).rglob("*.py")
    ]
    self_rel = pathlib.Path(__file__).relative_to(ROOT).as_posix()
    holders: dict[str, set[str]] = {}
    for path in sorted(scanned):
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        is_test = (
            rel == self_rel or "/tests/" in f"/{rel}" or rel.startswith("tests/") or ".test." in rel
        )
        if is_test:
            continue
        # 一次 parse、一次读盘（2026-12-24 提速）：原来同一份文本先无条件 parse 一遍、
        # 再读一遍、`.py` 又 parse 一遍 —— 本条是全仓最贵的一格，实测 3.11s。
        #
        # **解析失败照旧跳过，包括非 Python 的 yml/ts/toml**：原文那道无条件 parse 排在
        # `path.suffix == ".py"` 分支**之前**，所以 `.github/workflows/ci.yml` 这类文本件
        # 几乎必然在上面就 `continue` 了，下面 `else` 那半边（按原文找）是**取不到输入的死
        # 分支**。今天实测本仓这条分支命中 0 次。这里保留同样的口径：`parse_ast` 返回
        # `None` 就跳过。放开它会让那些文本件当场被算成"抄写者"—— 那是判据口径变更，
        # 不是提速，得单独决定（见交接说明）。
        tree = parse_ast(path)
        if tree is None:
            continue
        text = read_text(path)
        hits: set[str] = set()
        if path.suffix == ".py":
            docstrings = {
                id(node.value)
                for node in ast.walk(tree)
                if isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            }
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in docstrings
                ):
                    hits.update(lit for lit in SINGLE_SOURCE_LITERALS if lit in node.value)
        else:
            # 非 Python 的文本件（yml/ts/js/toml…）按原文找：它们没有 docstring 的概念，
            # 而且**注释里的出现同样算数** —— 注释也是一处"可读到的事实"。
            hits.update(lit for lit in SINGLE_SOURCE_LITERALS if lit in text)
        if hits:
            holders[rel] = hits

    offenders: list[str] = []
    for lit, owner in SINGLE_SOURCE_LITERALS.items():
        where = sorted(name for name, hits in holders.items() if lit in hits)
        extra = [name for name in where if name != owner]
        if owner not in where:
            offenders.append(f"{lit} 在归属文件 {owner} 里反而没有了（现出现在 {where}）")
        elif extra:
            offenders.append(f"{lit} 被抄进 {extra}（唯一归属应是 {owner}）")
    out(
        "single-source literals",
        not offenders,
        "; ".join(offenders[:3])
        if offenders
        else f"{len(SINGLE_SOURCE_LITERALS)} 个字面量各自只在一处（docstring 里的实测出处不计）",
    )
    if offenders:
        fails.append(f"duplicated single-source literals: {offenders}")


def check_appearance_single_source() -> None:
    """外观默认值与「JS 往 <html> 上写哪几条内联」只许一处真值。

    为什么需要这把尺子（2026-11-03 归一化那轮的现形）：透明度在 JS 里算成**三档**
    （bg / glass / glassSoft），`applyAlpha` 把三条都写成 `<html>` 的内联样式；内联样式
    压过 `.dark` 选择器，于是 index.css 里给深色准备的那组档位（92% / 97%）**从写下来
    那一天起一次都没生效过**。同族第二处：CSS 写 `--bg-dim: 0.35`、JS 兜底写 0.25，而
    JS 总把兜底值写进内联 —— 用户历来看到的都是 0.25，那行 0.35 也是死码。两处都只有
    真浏览器实测才看得出，tsc / eslint / vitest 全都看不见（vitest 里 `.css` 导入被桩成
    空串，在那儿比字面值会写成一条**永远通过**的断言 —— 比没有检查更坏）。

    判据五条，任一取不到输入即判红（"扫不到"不等于"通过"）：

      1. JS 常量与 CSS 字面值逐一对齐：`BG_DIM_DEFAULT` ↔ `--bg-dim`、
         `BG_BLUR_DEFAULT` ↔ `--bg-blur`、`SOLID_DEFAULT` ↔ `--bg-solid`
         （后者由 appearance.ts 里 `ALPHA_MAX - ALPHA_DEFAULT` 现算，不抄字面量）；
      2. JS 与首帧脚本**都不许**再写 `--bg-alpha` / `--glass-alpha` / `--glass-alpha-soft`
         这三条内联 —— 层次是 CSS 的事，JS 一写就把主题档盖死（本条正是那次的回归锁）；
      3. `.dark` 块必须调 `--glass-offset`（否则"深色档位"这个说法又变成死码）；
      4. 首帧脚本与 appearance.ts 各自**只做一条** `--bg-solid` 赋值（多一条就回到三真值）；
      5. 首帧的 `--accent` 兜底色必须等于**默认角色**在 `accent.ts` 里的那档
         （2026-11-04 补：跨 CSS/TS 边界互 import 不了，只能钉；详见函数内第 5 段）。


    刻意不在范围：`frontend/dist`（构建产物，源头红它必红）；测试件（自足的假数据）。
    """
    ts_rel = "frontend/src/lib/appearance.ts"
    css_rel = "frontend/src/index.css"
    html_rel = "frontend/index.html"
    accent_rel = "frontend/src/lib/accent.ts"
    offenders: list[str] = []

    def _read(rel: str) -> str | None:
        p = ROOT / rel
        if not p.exists():
            offenders.append(f"{rel} 不存在（尺子的输入丢了）")
            return None
        return read_text(p)

    ts = _read(ts_rel)
    css = _read(css_rel)
    html = _read(html_rel)
    accent = _read(accent_rel)
    if ts is None or css is None or html is None or accent is None:
        out("appearance single source", False, "; ".join(offenders))
        fails.append(f"appearance single source inputs missing: {offenders}")
        return

    def _js_num(name: str) -> float | None:
        m = re.search(rf"export const {name} = ([\d.]+);", ts or "")
        if m:
            return float(m.group(1))
        # SOLID_DEFAULT 不写死：它是 `ALPHA_MAX - ALPHA_DEFAULT` 的表达式，现算
        if name == "SOLID_DEFAULT":
            hi = re.search(r"export const ALPHA_MAX = ([\d.]+);", ts or "")
            lo = re.search(r"export const ALPHA_DEFAULT = ([\d.]+);", ts or "")
            if hi and lo:
                return float(hi.group(1)) - float(lo.group(1))
        offenders.append(f"appearance.ts 里找不到 {name} 的数字字面值")
        return None

    def _css_num(var_name: str, block: str) -> str | None:
        """取某个块（`:root` / `.dark`）里 `--x: 值;` 的值。按括号配对切块，不靠行数。"""
        m = re.search(rf"{re.escape(block)}\s*\{{(?P<body>.*?)\n\}}", css or "", re.S)
        if not m:
            offenders.append(f"index.css 里找不到 {block} 块")
            return None
        one = re.search(rf"{re.escape(var_name)}:\s*([^;]+);", m.group("body"))
        if not one:
            offenders.append(f"index.css 的 {block} 里没有 {var_name}")
            return None
        return one.group(1).strip()

    # 1) JS 常量 ↔ CSS 字面值
    for js_name, css_var, unit in (
        ("BG_DIM_DEFAULT", "--bg-dim", ""),
        ("BG_BLUR_DEFAULT", "--bg-blur", "px"),
        ("SOLID_DEFAULT", "--bg-solid", ""),
    ):
        jv = _js_num(js_name)
        cv = _css_num(css_var, ":root")
        if jv is None or cv is None:
            continue
        cv_num = cv.rstrip(unit).strip() if unit else cv
        try:
            if float(cv_num) != jv:
                offenders.append(f"{js_name}={jv} 与 index.css {css_var}={cv} 不一致")
        except ValueError:
            offenders.append(f"index.css 的 {css_var}={cv} 不是个数（尺子读不动 = 判红，不算通过）")

    # 2) 不许再由 JS 写这三条内联（层次归 CSS）
    banned = ("--bg-alpha", "--glass-alpha", "--glass-alpha-soft")
    for rel, text in ((ts_rel, ts), (html_rel, html)):
        hit = [v for v in banned if f'setProperty("{v}"' in text or f"'{v}'" in text]
        if hit:
            offenders.append(f"{rel} 又把这些写成了内联样式（会盖死 .dark）：{hit}")

    # 3) 深色档位必须真有人读
    m_dark = re.search(r"\.dark\s*\{(?P<body>.*?)\n\}", css, re.S)
    dark_body = m_dark.group("body") if m_dark else ""
    if "--glass-offset" not in dark_body:
        offenders.append("index.css 的 .dark 里没有 --glass-offset（深色档位又会是死码）")

    # 4) --bg-solid 两侧各只赋值一次
    for rel, text, pat in (
        (ts_rel, ts, r'setProperty\("--bg-solid"'),
        (html_rel, html, r'setProperty\("--bg-solid"'),
    ):
        n = len(re.findall(pat, text))
        if n != 1:
            offenders.append(f"{rel} 里 --bg-solid 赋值出现 {n} 次（应为 1）")

    # 5) 首帧的 --accent 兜底色必须等于**默认角色**的 accent（2026-11-04 归一）
    #    `--accent` 有两处独立声明：`index.css :root`（首帧、JS 挂上之前的兜底）与
    #    `accent.ts` 的 `BUILTIN_ACCENTS`（React 起来后按当前角色注入）。首帧脚本**不写**
    #    --accent（实测 html 里零命中），所以首帧那一格完全靠 CSS 兜底 ——
    #    而它兜的该是**默认角色那一档**：无角色信息时用户第一眼看到的就是默认角色的温度。
    #    两边不等 ⇒ 首帧一个色、挂载翻成另一个色（闪变，像素可见，正是本轮在治的漂移）。
    #    跨 CSS/TS 边界互相 import 不了（Vite 不给 CSS 做 JS 插值），属"只能钉"档 ——
    #    与 `.sql` 里那个引用不了 Python 常量的 `DEFAULT 'local-user'` 同一族。
    #    要查的那个 role_id 不硬编码在尺子里：import 后端 `DEFAULT_ROLE_ID` 现取，
    #    "默认角色是谁"仍由 `roles/seed.py` 单点声明，这里只是消费。
    sys.path.insert(0, str(ROOT / "src"))
    from rolecard_agent.roles.seed import DEFAULT_ROLE_ID  # noqa: PLC0415

    css_accent = _css_num("--accent", ":root")
    m_default = re.search(rf'^\s*{re.escape(DEFAULT_ROLE_ID)}:\s*"([^"]+)"', accent, re.M)
    if css_accent is None:
        pass  # 输入读不出已由 _css_num 记进 offenders
    elif m_default is None:
        offenders.append(
            f"accent.ts 的 BUILTIN_ACCENTS 里找不到默认角色 {DEFAULT_ROLE_ID!r} 那条"
            "（首帧兜底无从比对 = 判红，不算通过）"
        )
    else:
        css_hex, ts_hex = css_accent.strip().lower(), m_default.group(1).strip().lower()

        def _norm_hex(h: str) -> str:
            # 只比 3/6 位 hex，且按 `expandHex` 的口径把 #abc 展成 #aabbcc 再比
            # （否则 `#b0a` 与 `#bb00aa` 这两个同一个色会被判成不一致 = 假红）。
            return "#" + "".join(c * 2 for c in h[1:]) if len(h) == 4 else h

        if _norm_hex(css_hex) != _norm_hex(ts_hex):
            offenders.append(
                f"首帧 --accent({css_hex}) 与 accent.ts 默认角色 "
                f"{DEFAULT_ROLE_ID}({ts_hex}) 不一致 ⇒ 挂载时角色色会闪变"
            )

    out(
        "appearance single source",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "JS 兜底值与 index.css 字面值对齐；透明度只写一条内联；.dark 的档位有人读；"
        "首帧 --accent = 默认角色色",
    )

    if offenders:
        fails.append(f"appearance drift: {offenders}")


def check_pet_geometry_single_source() -> None:
    """桌宠几何常数跨 shell/frontend 只许一份：前端 @shell 别名 import 壳的唯一出处。

    （A-9，2026-11-04 归一化）：`PetPage.tsx` 的 `HIT_SLACK_X` 从前**手抄** `132`，
    注释自认"数值抄自 shell/main/windows.ts，两处各有注释钉着对方" —— 壳改色片尺寸
    时前端照旧用旧数，正是"改了没生效"那族的病根（2026-10-29 栽过一次）。收成 import
    后壳推导前端自动跟，但**改回手抄不会有任何编译错误**，所以立这把尺子。
    判据四个接点，任一取不到输入即判红（"扫不到"不等于"通过"，与 appearance 同族）：

      1. 壳侧唯一出处还在：`petDockGeometry.ts` 导出 `LEGACY_SIDE_TUCK`；
      2. 前端经 `@shell/petDockGeometry` import 它，且 `HIT_SLACK_X` 的赋值行**逐字**
         等于 `LEGACY_SIDE_TUCK`（换成任何数字字面量 = 手抄，当场红）；
      3. vite 与 vitest 两份 config 都 import 共用的 `./shell-alias` —— 只挂一份 =
         构建与测试两套解析，别名接线本身也不许双份；
      4. tsconfig `paths` 有 `@shell/*`（JSON import 不进 JS 常量，只能钉）。
    """
    owner_rel = "shell/main/petDockGeometry.ts"
    pet_rel = "frontend/src/pages/PetPage.tsx"
    alias_rel = "frontend/shell-alias.ts"
    cfg_rels = ("frontend/vite.config.ts", "frontend/vitest.config.ts")
    tsconfig_rel = "frontend/tsconfig.json"

    texts: dict[str, str] = {}
    offenders: list[str] = []
    for rel in (owner_rel, pet_rel, alias_rel, *cfg_rels, tsconfig_rel):
        p = ROOT / rel
        if not p.exists():
            offenders.append(f"{rel} 不存在（尺子的输入丢了）")
            continue
        texts[rel] = read_text(p)

    # 每个子串都必须带边界（= / 空格 / 引号），否则 `LEGACY_SIDE_TUCK_MOVED` 这种
    # 保留前缀的改名会包含原串 —— 2026-11-04 M5 变异就是这么骗过第一版尺子的。
    if owner_rel in texts and "export const LEGACY_SIDE_TUCK =" not in texts[owner_rel]:
        offenders.append(f"{owner_rel} 不再导出 LEGACY_SIDE_TUCK（唯一出处搬家了，尺子要跟）")

    if pet_rel in texts:
        pet = texts[pet_rel]
        if "import { LEGACY_SIDE_TUCK, PET_HOT_PAD } from '@shell/petDockGeometry';" not in pet:
            offenders.append(f"{pet_rel} 没有经 @shell/petDockGeometry import LEGACY_SIDE_TUCK")
        if "const HIT_SLACK_X = LEGACY_SIDE_TUCK;" not in pet:
            offenders.append(
                f"{pet_rel} 的 HIT_SLACK_X 赋值行不是逐字的 "
                "`const HIT_SLACK_X = LEGACY_SIDE_TUCK;`（改回字面量 = 手抄复发）"
            )

    if alias_rel in texts:
        a = texts[alias_rel]
        if "export const shellAlias =" not in a or "'@shell/'" not in a or "shell/main/" not in a:
            offenders.append(f"{alias_rel} 丢了 @shell → shell/main 的别名接线")

    for rel in cfg_rels:
        if rel not in texts:
            continue
        cfg = texts[rel]
        if 'from "./shell-alias"' not in cfg or "alias: shellAlias }" not in cfg:
            offenders.append(f"{rel} 没用共用别名（要直接 import ./shell-alias，不许自带一份）")

    if tsconfig_rel in texts and '"@shell/*"' not in texts[tsconfig_rel]:
        offenders.append(f"{tsconfig_rel} 没有 @shell/* paths（tsc 与 vite 的解析会分家）")

    out(
        "pet geometry single source",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "HIT_SLACK_X 直接引用壳的 LEGACY_SIDE_TUCK；vite/vitest/tsconfig 三处接同一别名",
    )
    if offenders:
        fails.append(f"pet geometry single source: {offenders}")


def check_pet_hit_pad_single_source() -> None:
    """光标命中外扩 PET_HOT_PAD 跨壳/前端只许一份（A-9b，2026-11-04 归一）。

    同一条谓词、同一个矩形算过两遍：页面 `reportHotRects` 对色片报的就是内容框，
    壳 `petCursorOnPainted` 拿它 ±pad 判"光标在不在画了像素的地方"（这道闸是
    `setIgnoreMouseEvents` 的转发闸，**跑在页面判定之前**），前端 `PetPage.onPaintedUi/
    onPet` 再拿同一框 ±pad 判一次（发梢、投影按 `alpha > 10` 量，比眼睛看到的紧）。从前
    两处各写一个 6（壳注 DWM 1~3px 不可见边、页面注半透明余量），而改回手抄**没有任何
    编译错误**：壳的闸在前，页面侧的数一大，多出来的那圈事件根本到不了（死带）；数一小
    则收到也白收 —— 必须同值、只住一处。接点取不到输入即红（"扫不到 ≠ 通过"）：

      1. 唯一出处在纯层 `petDockGeometry.ts`（前端 import 不进 electron 文件）；
      2. `windows.ts` 使用共享常量，且没有本地 `const PET_HOT_PAD`；
      3. `PetPage.tsx` 经 `@shell` 合并 import 行拿到它，且整词 `CONTENT_HIT_PAD`
         已绝迹、无本地 `const PET_HOT_PAD`（旧名残本 / 手抄复发都当场红）。
    """
    owner_rel = "shell/main/petDockGeometry.ts"
    win_rel = "shell/main/windows.ts"
    pet_rel = "frontend/src/pages/PetPage.tsx"

    texts: dict[str, str] = {}
    offenders: list[str] = []
    for rel in (owner_rel, win_rel, pet_rel):
        p = ROOT / rel
        if not p.exists():
            offenders.append(f"{rel} 不存在（尺子的输入丢了）")
            continue
        texts[rel] = read_text(p)

    if owner_rel in texts and "export const PET_HOT_PAD = 6" not in texts[owner_rel]:
        offenders.append(
            f"{owner_rel} 不再有 export const PET_HOT_PAD = 6（唯一出处搬家了，尺子要跟）"
        )

    if win_rel in texts:
        win = texts[win_rel]
        if "PET_HOT_PAD" not in win:
            offenders.append(f"{win_rel} 不再使用共享的 PET_HOT_PAD")
        if "const PET_HOT_PAD" in win:
            offenders.append(f"{win_rel} 本地又定义了 PET_HOT_PAD（两处写，壳改页面不跟）")

    if pet_rel in texts:
        pet = texts[pet_rel]
        if "import { LEGACY_SIDE_TUCK, PET_HOT_PAD } from '@shell/petDockGeometry';" not in pet:
            offenders.append(f"{pet_rel} 没经合并 import 行拿到 PET_HOT_PAD（@shell 接线丢了）")
        if "CONTENT_HIT_PAD" in pet:
            offenders.append(f"{pet_rel} 还留着 CONTENT_HIT_PAD 手抄名（与壳不同步 → 转发闸死带）")
        if "const PET_HOT_PAD" in pet:
            offenders.append(f"{pet_rel} 本地又定义了 PET_HOT_PAD（A-9 病根复发）")

    out(
        "pet hit pad single source",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "PET_HOT_PAD 只住 petDockGeometry，windows/PetPage 都 import、无本地与旧名残本",
    )
    if offenders:
        fails.append(f"pet hit pad single source: {offenders}")


def check_clamp_single_source() -> None:
    """工作区夹取的数学只住在 `petDockGeometry.clampRectToWorkArea`（A-11 归一）。

    （A-11，2026-11-04）同一条式子 `x = min(max(x, work.x), work.x + max(0, work.w − w))`
    在审计时有**三份近亲写法**：`state.ts` 的 `clampToWorkArea`、`windows.ts`
    `petAnchorFor` 的行内八行、`flushRect` 只夹 y 的标量化半份 —— 改一处不跟另外两处，
    正是"多套逻辑"的形状。归一后三处都改调纯函数，任一份回来都判红：

      1. 纯层唯一定义还在（`export function clampRectToWorkArea(` 带括号收边界）；
      2. x 式数学本体在纯层里**恰好一次**（0 = 搬家了、2 = 纯层内也长双胞胎）；
      3. 旧写法的字面特征在两个调用文件里一个都不许在 —— 每个子串带边界
         （A-9 的 M5 教训：`clampToWorkAreaExtra` 这类保留前缀的改名会包含原串）；
      4. 两个调用点逐字改调新函数，且 dock 测试真的在跑它（判据绿但没人测 = 空尺子）。
    """
    pet_rel = "shell/main/petDockGeometry.ts"
    win_rel = "shell/main/windows.ts"
    st_rel = "shell/main/state.ts"
    test_rel = "shell/scripts/test-pet-dock-geometry.cjs"

    texts: dict[str, str] = {}
    offenders: list[str] = []
    for rel in (pet_rel, win_rel, st_rel, test_rel):
        p = ROOT / rel
        if not p.exists():
            offenders.append(f"{rel} 不存在（尺子的输入丢了）")
            continue
        texts[rel] = read_text(p)

    if pet_rel in texts:
        pet = texts[pet_rel]
        if "export function clampRectToWorkArea(" not in pet:
            offenders.append(f"{pet_rel} 缺 clampRectToWorkArea 唯一定义")
        x_math = "Math.min(Math.max(rect.x, work.x), maxX)"
        n_x = pet.count(x_math)
        if n_x != 1:
            offenders.append(f"{pet_rel} 工作区夹取 x 式出现 {n_x} 次（须恰好 1）")

    if win_rel in texts:
        win = texts[win_rel]
        for bad, why in (
            ("Math.min(Math.max(next.x", "petAnchorFor 的行内夹取回来了"),
            ("work.y + Math.max(0, work.height - size.height)", "flushRect 的 y 向旧式回来了"),
            ("function clampToWorkArea", "旧私有双胞胎的名字出现在 windows"),
        ):
            if bad in win:
                offenders.append(f"{win_rel}：{why}（{bad!r}）")
        if "clampRectToWorkArea(next, workArea)" not in win:
            offenders.append(f"{win_rel} 的 petAnchorFor 没改调 clampRectToWorkArea")
        if "{ ...size, x: rect.x, y: rect.y }, work).y" not in win:
            offenders.append(f"{win_rel} 的 flushRect 没改调 clampRectToWorkArea")

    if st_rel in texts:
        st = texts[st_rel]
        for bad, why in (
            ("function clampToWorkArea", "state 里的旧私有双胞胎回来了"),
            ("Math.min(Math.max(rect.x, workArea.x)", "state 的行内旧式回来了"),
        ):
            if bad in st:
                offenders.append(f"{st_rel}：{why}（{bad!r}）")
        if "clampRectToWorkArea(" not in st:
            offenders.append(f"{st_rel} 没调用 clampRectToWorkArea")
        if 'from "./petDockGeometry"' not in st:
            offenders.append(f"{st_rel} 没从 ./petDockGeometry import")

    if test_rel in texts and "clampRectToWorkArea" not in texts[test_rel]:
        offenders.append(f"{test_rel} 没覆盖 clampRectToWorkArea（判据绿但没人测）")

    out(
        "clamp single source",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "夹取唯一定义在纯层；windows/state 三份旧写法归零；dock 测试有读数",
    )
    if offenders:
        fails.append(f"clamp single source: {offenders}")


#: updater.ts 里"一次失败只有一个读数主人"的落点（2026-11-03 审查 A-8）。
#: 每项 = 上游调用名；它的 `.catch` 体内不许再出现下面这两个动作。
_UPDATER_CATCH_SITES = ("checkForUpdates", "downloadUpdate")


_UPDATER_FORBIDDEN_IN_CATCH = ("options.notify(", "setState(")


def check_updater_failure_readout_has_one_owner() -> None:
    """失败读数与状态读数只有 `error` 监听器一个主人（盯**接线**，跨 TS）。

    为什么判据搬进 `updateFeedback.ts`、能被 node 直测之后，还要这条（Python 读 TS 原文）：
    判据测试只能证明"判据本身算得对"，**证明不了 `updater.ts` 真在用它**。那两条
    `.catch` 里有没有人把 `notify`/`setState` 再加回来，判据测试一个字都看不见 ——
    而"先 emit 再 throw"这件事住在 electron-updater 的编译产物里，升级那个包、或有人
    "顺手把失败也写进状态行"，双弹就复活。这正是 A-8 的原发形状（同一次失败两条同名
    toast）。尺子因此同时盯两侧：判据对不对（shell 那边有测试）、接线有没有绕过它（这条）。

    判据三条，任一不满足判红（"看不见"不等于"通过"）：
      1. `checkForUpdates()` / `downloadUpdate()` 的 `.catch` **函数体内**不许出现
         `options.notify(` 或 `setState(`；
      2. `updateFeedback.ts` 导出的判据函数在 `updater.ts` 里**各有真实调用点**
         （导出了没人调 = 判据空转，线上走的还是旧逻辑而测试全绿）；
      3. 两个输入文件读不到、两处上游调用一个都找不到、或某个 catch 的函数体抠不出
         内容 ⇒ 判红（读法塌了不许静默绿）。

    注释过滤是**行首启发式**（`//`、`/*`、续行 `*`）：误判方向是假红（块注释中间那行
    没对齐也会被当代码），不是假绿 —— 宁可多报，因为漏报就是这条尺子存在的理由。

    为什么 Python 再读一遍 TS、而不是让壳那边的测试顺手管：两边问的是**不同的问题**。
    `test-update-feedback.cjs` 证"判据算得对"（给定上下文，该不该弹、弹哪一阶段）；
    这条证"接线没绕过判据"（那两个 catch 里没有第二个主人、判据函数真被调用）。
    判据测试对这两件事**一个字都看不见** —— 它 import 的是 `updateFeedback.js`，
    不看 `updater.ts`。两条都必要，缺一不可。
    （gate 的 full 档确实跑 `npm run test:cleanup` / `test:dock`，接线也在那里被
    `check_consistency` 覆盖到同一把门禁 —— 这条不是为了"多一处要人记得跑"。）
    """
    updater = ROOT / "shell" / "main" / "updater.ts"
    feedback = ROOT / "shell" / "main" / "updateFeedback.ts"
    offenders: list[str] = []
    for p in (updater, feedback):
        if not p.exists():
            offenders.append(f"{p.relative_to(ROOT).as_posix()} 不存在（这条尺子的输入丢了）")
    if offenders:
        out("updater failure readout has one owner", False, "; ".join(offenders))
        fails.append(f"updater readout inputs missing: {offenders}")
        return

    text = read_text(updater)
    fb_text = read_text(feedback)

    checked = 0
    for call in _UPDATER_CATCH_SITES:
        pos = 0
        while True:
            i = text.find(f"{call}()", pos)
            if i < 0:
                break
            pos = i + len(call) + 2
            catch_at = text.find(".catch(", i)
            if catch_at < 0 or catch_at - i > 200:
                offenders.append(f"{call}() 之后找不到紧邻的 .catch —— 吞 rejection 那一条不成立")
                continue
            checked += 1
            body = _js_block_body(text, catch_at)
            if not body.strip():
                offenders.append(f"{call}().catch 的函数体抠不出内容（读法塌了，不判通过）")
                continue
            code = "\n".join(
                line for line in body.splitlines() if not line.strip().startswith(("//", "*", "/*"))
            )
            for bad in _UPDATER_FORBIDDEN_IN_CATCH:
                if bad in code:
                    line = text[:catch_at].count("\n") + 1
                    offenders.append(
                        f"shell/main/updater.ts:{line} {call}().catch 里有 {bad} —— "
                        "读数出现第二个主人"
                    )
    if checked == 0:
        offenders.append("两处上游调用一个都没找到 —— 接线形状变了，这条尺子已看不见它要防的东西")

    wanted = {
        "failureOf",
        "failureTitle",
        "advanceStageOnDownload",
        "isCheckTerminal",
        "shouldHandoffQuitToInstall",
    }
    exported = set(re.findall(r"^export (?:function|const) (\w+)", fb_text, re.M))
    missing_export = sorted(wanted - exported)
    if missing_export:
        offenders.append(f"updateFeedback.ts 少了这些导出：{missing_export}")
    for name in sorted(wanted & exported):
        if len(re.findall(rf"\b{name}\(", text)) == 0:
            offenders.append(f"{name} 被导出但 updater.ts 一次都没调（判据空转）")

    out(
        "updater failure readout has one owner",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else f"{checked} 处 .catch 只记日志；{len(wanted)} 条判据各有调用点",
    )
    if offenders:
        fails.append(f"updater readout owners: {offenders}")


def check_local_service_port_single_source() -> None:
    """本机推理服务端口（11434）在 src/ 与 scripts/ 里只许出现在 config.py。

    两个主机形制（`localhost` 与 `127.0.0.1`）并存的那段时间，"默认地址"在仓库里有五个
    各写各的主人：种子、模型页提示、探针兜底、模型探测兜底、OCR 兜底 —— 归一的难点从来
    不是替换那几行，而是**下次有人抄第二遍时没人拦**。判据因此长这样：

      * 扫 `src/` 与 `scripts/`：两处都能 import 包、都有条件用常量（取证探针本来就现读
        config，它的注释自己写着端点那一族同病）；
      * 归属文件缺失同样判红：单源被删 = 机制空转，与"配置缺失"那一族同款；
      * **Electron 壳与 .bat 刻意不在范围**：跨语言拿不到 Python 常量，那是启动侧自己的
        默认（独立事实面）；散文与测试同理 —— 测试里的载荷是自足的假数据。
      * 主机形制（为什么是 127.0.0.1 不是 localhost）的理由只写在常量旁边，这里不重复第二份。
    """
    owner = "src/rolecard_agent/config.py"
    self_rel = pathlib.Path(__file__).relative_to(ROOT).as_posix().replace("\\", "/")
    offenders: list[str] = []
    owner_has = False
    for pkg in ("src", "scripts"):
        for path in sorted((ROOT / pkg).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix().replace("\\", "/")
            if rel == self_rel:
                continue  # 本文件的表里必然写着这个端口（自指，同 single-source 的豁免）
            try:
                text = read_text(path)
            except OSError:
                continue
            if "11434" not in text:
                continue
            if rel == owner:
                owner_has = True
            else:
                offenders.append(rel)
    if not owner_has:
        offenders.insert(0, f"{owner} 里反而没有了 11434（单源被删 = 机制空转）")
    out(
        "local service port single source",
        not offenders,
        "; ".join(offenders[:4])
        if offenders
        else f"11434 只在 {owner}（口径与理由都在常量注释里）",
    )
    if offenders:
        fails.append(f"local service port duplicated: {offenders}")


def check_dependency_layering() -> None:
    """src/ 里 import 的每一个第三方发行版，必须在六份 requirements 之一直接声明。

    为什么单独立这条（2026-09-28 轮 R28-11）：那天实锤的是"层漏了"——当时的部署形态与 CI 没装
    `requirements/requirements-cloud.txt`，症状是配任何 OpenAI 兼容端点保存即 500，
    而本机 .venv 恰好装过所以门禁看不见。这条检查防的是同族的另一半：**import 了但哪层都没声明** ——
    `httpx`（4 处顶层 import）与 `typing_extensions`（core/agent/state.py）当时全靠
    langchain-core / pydantic 的传递依赖兜住；传递兜住时不报错，某天上游收窄约束
    就静默断（agent 取证时实测过 langchain-core 1.6.3 的 Requires-Dist 确实带着 httpx）。

    判据：AST 扫 `src/**/*.py` 的全部 import（含函数内的 lazy import —— 那条路径被触发
    同样 500），顶层模块名去 stdlib、去第一方后，归一化（下划线→连字符）后必须在
    **运行层**的 `requirements/requirements*.txt` 里声明 —— dev 层（含 PyInstaller；它从前独占
    `requirements-package.txt`，2026-10-07 锁文件落地时并进 dev）不进随包运行树，
    生产 import 靠它们兜等于没兜（httpx 当时正是"只有 dev 声明 + langchain-core 传递"
    的双侥幸）。
    声明侧不读 pyproject：依赖 parity 那条已保证 pyproject 与 requirements 一致，这里
    只对一份事实面。import 名 ≠ 发行版名的（如 `import tavily` ← `tavily-python`）走
    显式别名表 —— 新映射缺了就红，把表补上即可，别名表本身就是"模块↔发行版"的登记处。
    """
    # import 名 → 发行版名 的已知差异。命中别名后仍按发行版名去声明集里找。
    import_dist_aliases = {"tavily": "tavily-python"}

    declared: set[str] = set()
    # 只有**运行层**能给 src 的 import 背书：dev 层（连带 PyInstaller）不在随包运行树里。
    non_runtime = {"requirements/requirements-dev.txt"}
    for req in sorted(ROOT.glob("requirements/requirements*.txt")):
        if req.name in non_runtime:
            continue
        for line in read_text(req, errors="strict").splitlines():
            name = line.split("#", 1)[0].strip()
            if not name:
                continue
            # 去掉 extras / 版本约束 / 环境标记 / 续行残片，只留发行版名
            name = re.split(r"[<>=!;\[\s]", name, maxsplit=1)[0].strip().lower().replace("_", "-")
            if name:
                declared.add(name)

    first_seen: dict[str, str] = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = parse_ast(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    first_seen.setdefault(alias.name.split(".")[0], rel)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                first_seen.setdefault(node.module.split(".")[0], rel)

    stdlib: frozenset[str] = getattr(sys, "stdlib_module_names", frozenset())
    undeclared = sorted(
        mod
        for mod in first_seen
        if mod not in stdlib
        and mod != "rolecard_agent"
        and import_dist_aliases.get(mod, mod).lower().replace("_", "-") not in declared
    )
    out(
        "dependency layering",
        not undeclared,
        f"{len(first_seen)} 个第三方/第一方顶层模块，{len(undeclared)} 个未声明",
    )
    if undeclared:
        fails.append(
            "src imports not declared in any requirements/requirements*.txt: "
            + ", ".join(f"{m} ({first_seen[m]})" for m in undeclared[:8])
        )
