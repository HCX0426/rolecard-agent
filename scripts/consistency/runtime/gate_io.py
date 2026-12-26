"""gate / io 这一族的判据：门禁清单、编码、错误面与出厂白名单（runtime 按主题再细分）。

收：换行符、`.ps1` 编码、控制台编码、`gate-manifest.json` 步骤清单、`ApiError` 的 kind、
raise/assert 里的路径、updater beta 入口退役、角色白名单可解析。
不收：界面接线（`ui`）、单一真值（`single_source`）、仓库结构（`project`）。
执行顺序由 registry.CHECKS 唯一决定，本文件只回答"这一族住哪"。
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
import sys

from ..core import (
    ROOT,
    fails,
    iter_files,
    out,
    parse_ast_ex,
    parse_ast_strict,
    read_text,
    warns,
)
from ._ast import _top_level_args
from ._shared import _crlf_exempt_globs

#: `frontend/public` 里算"文本"的扩展名。其余（图片 / 字体 / `.moc3`）是二进制，
#: 里面偶然出现 `\r\n` 字节序列不算缺陷。
_PUBLIC_TEXT_SUFFIXES = frozenset(
    {".json", ".txt", ".md", ".csv", ".html", ".svg", ".xml", ".js", ".css"}
)


def check_line_endings() -> None:
    """Everything under src/ tests/ scripts/ **and frontend/public/** must be LF, **except**
    what `.gitattributes` deliberately keeps as CRLF.

    为什么 `frontend/public/` 也在分母里（2026-12-27 补）：`vite` 把 `public/` **原样字节
    复制**进 `dist/`，不经过任何规范化。仓库里存 LF，工作区那几份一旦被写成 CRLF，每次
    `npm run build` 之后 `dist/` 里就多出几个"已修改"、`git diff` 却是空的文件 —— 于是
    「dist 入库同步」这道门禁在**源码一字未改**时红，红的却是换行符。实测代价：一轮夜间
    优化里它连续造出四次假红和四次纯 chore 提交。它们原先落在扫描范围之外，所以谁也没
    拦下来。

    33 files were CRLF on the first real lint run, because PowerShell's Set-Content and
    several Windows editors default to CRLF. Mixed line endings become whole-file diffs on
    CI and make `ruff format --check` fail for reasons unrelated to the change
    (C22). .gitattributes prevents it happening again.
    """
    import fnmatch  # noqa: PLC0415

    exempt = _crlf_exempt_globs()
    offenders: list[str] = []
    skipped = 0
    # `frontend/public` 只看**文本类**扩展名：图片、字体、`.moc3` 是二进制，其中偶然出现
    # `\r\n` 字节序列会误报（与上面 `__pycache__` 那条同一条理由）。
    for base, suffixes in (
        ("src", None),
        ("tests", None),
        ("scripts", None),
        ("frontend/public", _PUBLIC_TEXT_SUFFIXES),
    ):
        for path in (ROOT / base).rglob("*"):
            if "__pycache__" in path.parts:
                continue  # 字节码是二进制：其中偶然出现 \r\n 字节序列会造成误报
            if not path.is_file():
                continue
            if suffixes is not None and path.suffix.lower() not in suffixes:
                continue
            if any(fnmatch.fnmatch(path.name, glob) for glob in exempt):
                skipped += 1
                continue  # .gitattributes 说了"这类就按 CRLF 检出"，那它不是缺陷
            if b"\r\n" in path.read_bytes():
                offenders.append(str(path.relative_to(ROOT)))
    note = f"（按 .gitattributes 豁免 {skipped} 个：{'/'.join(sorted(exempt)) or '无'}）"
    detail = f"CRLF in: {offenders}" if offenders else f"all LF {note}"
    out("line endings", not offenders, detail)
    if offenders:
        fails.append(f"CRLF line endings found: {offenders}")


def check_ps1_encoding() -> None:
    """带非 ASCII 的 `.ps1` 必须是 **UTF-8 with BOM**。

    为什么：`开发流程.md` 教的是 `powershell -File scripts\\install_package.ps1`，而 Windows
    PowerShell 5.1 对**没有 BOM** 的文件按 ANSI 代码页解码（这台机器是 GBK）。中文注释被读成
    半个字符时，尾字节会把紧随其后的 ASCII 一起吞掉，于是报一句跟真因毫无关系的
    `MissingEndCurlyBrace`。实测 2026-09-30：同一份装机脚本在 5.1 下解析失败、在 pwsh 7 下正常
    （7 默认按 UTF-8 读）—— 也就是"能不能装上"取决于用哪个 shell，这种依赖只能由尺子挡掉。
    纯 ASCII 的文件豁免：哪种代码页读出来都一样，不必强加 BOM。
    """
    offenders: list[str] = []
    for path in iter_files(".ps1"):
        raw = path.read_bytes()
        if all(byte < 128 for byte in raw):
            continue
        if raw[:3] != b"\xef\xbb\xbf":
            offenders.append(str(path.relative_to(ROOT)))
    detail = (
        f"non-ASCII without BOM: {offenders}"
        if offenders
        else "带非 ASCII 的 .ps1 全部带 BOM（5.1 与 pwsh 读出同一份）"
    )
    out("ps1 encoding", not offenders, detail)
    if offenders:
        fails.append(f".ps1 lacks a UTF-8 BOM, PowerShell 5.1 will misread it: {offenders}")


def check_console_encoding() -> None:
    """每个 `scripts/*.py` 入口：会打出 GBK 装不下的字符，就必须自己重配 stdout 编码。

    这条是 `R26-24` 的**收口**而不是重复发现它：那次只修了 `gate.py`，而同一族的
    `build_sidecar.py` 一路漏着 —— 症状最坏的那种：PyInstaller 已经全部成功、225 MB 产物
    都落盘了，收尾那句带对勾 emoji 的 print 在 GBK 控制台上抛 `UnicodeEncodeError` ⇒ 退出码 1，
    看起来像"打包失败"。（09-25 深夜实测撞上。）

    口径用"能不能被 gbk 编码"判，而不是抄一份 emoji 清单：中文本身 GBK 装得下，
    炸的从来是对勾、播放三角、秒表这类 emoji —— 只盯 emoji 清单会漏，只盯"有没有中文"会全是误报。
    而且只看**真被打出来的字符串**（AST 里 `print(...)` 的实参）：注释与文档串里的 emoji
    永远不会进控制台，按全文算会误伤三个本来就安全的脚本。
    """
    import ast  # noqa: PLC0415

    def _printed_literals(tree: ast.AST) -> list[str]:
        out_: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id != "print":
                continue
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                for part in ast.walk(arg):
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        out_.append(part.value)
                    elif isinstance(part, ast.FormattedValue) and isinstance(
                        part.format_spec, ast.Constant
                    ):
                        out_.append(str(part.format_spec.value))
        return out_

    offenders: list[str] = []
    scripts = sorted((ROOT / "scripts").rglob("*.py"))
    for path in scripts:
        tree = parse_ast_strict(path, errors="strict")
        literals = _printed_literals(tree)
        if not literals:
            continue
        try:
            "".join(literals).encode("gbk")
            continue  # 打出来的东西全在 GBK 里：这个脚本在任何 codepage 下都不会因 print 而崩
        except UnicodeEncodeError:
            pass
        if "reconfigure" not in read_text(path, errors="strict"):
            offenders.append(path.name)
    detail = (
        f"会 print GBK 装不下的字符而没重配编码：{offenders}"
        if offenders
        else f"{len(scripts)} 个脚本入口对齐"
    )
    out("console encoding", not offenders, detail)
    if offenders:
        fails.append(f"scripts print non-GBK characters without reconfiguring stdout: {offenders}")


#: raise/assert 里的路径引用：至少读出这么多条，否则判红（读法塌了不许静默绿）。
#: 现网实测 2026-11-03：src/ 388 条 raise/assert、其中 310 条带字符串，路径引用 4 条。
#: 下限取 2 是因为这个数天然小（只有"指挥读者去改哪个文件"的那几条才写路径）；
#: 判"读法坏了"靠的是下面 `_MIN_RAISE_NODES`，两条分工不同。
_MIN_PATH_REFS = 2


_MIN_RAISE_NODES = 120


def check_error_message_paths_resolve() -> None:
    """`raise` / `assert` 文本里指出的源码路径，必须在磁盘上存在。

    为什么只管 raise/assert、不管注释与 docstring（2026-11-03 审查 A3）：那一轮量出
    仓里 **21 处**写着 `core/migrations.py`，而那个文件从来不存在（步骤清单 P1-6 拆包后
    住在 `core/storage/migrations.py`）。但**不能**把尺子做成"全文扫路径"—— 实测那会抓到
    13 种"失踪"，其中一批是**合法的历史叙述**（`R102-59` 从 `core/reachout.py` 拆出…：
    拆分当时它确实在 core，后来才迁 features，把它"改正"成 features 反而把历史改错了，
    我这轮差点就这么干了）。散文里的旧名字是记录，报错文本里的旧名字是指令。

    判据只认**指令**：raise/assert 的字符串是运行时递给排障者的"你该去哪儿改"，指着
    一个不存在的文件，症状就是"照着报错文本找不到东西"——那两句正好是 P1-6 之后唯一
    会在此类事故里被人读到的文本（`db.py:552` 数据库打不开、`db.py:671` 补列器拦下
    NOT NULL 无默认列）。两条实测都指错，现已改正。

    读法三条，任一不满足判红（不用"扫到 0 条"当通过）：
      * raise/assert 节点数 < `_MIN_RAISE_NODES` ⇒ AST 读法塌了（现网 388）；
      * 路径引用数 < `_MIN_PATH_REFS` ⇒ 要么被人删了、要么正则不认新形状，两者都该问；
      * 路径的候选落点按三种形制试：`src/rolecard_agent/<tok>`、仓库根 `<tok>`、`src/<tok>`
        （与文档里两种写法同源）。f-string 里的字面片段也算（ast 的 Constant 位置天然覆盖）。
    """
    offenders: list[str] = []
    refs = 0
    nodes = 0
    path_pat = re.compile(
        r"(?<![\w/.-])((?:[a-z_][a-z0-9_]*/){1,6}[a-z_][a-z0-9_]*\.(?:py|sql))(?![\w-])"
    )
    for file in sorted((ROOT / "src").rglob("*.py")):
        rel = file.relative_to(ROOT).as_posix()
        tree, exc = parse_ast_ex(file)
        if tree is None:
            offenders.append(f"{rel} 解析失败（{type(exc).__name__}），这条尺子看不见它")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Raise, ast.Assert)):
                continue
            nodes += 1
            for sub in ast.walk(node):
                if not (isinstance(sub, ast.Constant) and isinstance(sub.value, str)):
                    continue
                for m in path_pat.finditer(sub.value):
                    tok = m.group(1)
                    refs += 1
                    cands = (
                        ROOT / "src" / "rolecard_agent" / tok,
                        ROOT / tok,
                        ROOT / "src" / tok,
                    )
                    if not any(c.exists() for c in cands):
                        offenders.append(f"{rel}:{node.lineno} 指向不存在的 {tok}")
    if nodes < _MIN_RAISE_NODES:
        offenders.insert(
            0, f"只读出 {nodes} 条 raise/assert（下限 {_MIN_RAISE_NODES}）—— AST 读法坏了"
        )
    if refs < _MIN_PATH_REFS:
        offenders.insert(0, f"只读出 {refs} 条路径引用（下限 {_MIN_PATH_REFS}）—— 判据形状变了？")
    out(
        "error message paths resolve",
        not offenders,
        "; ".join(offenders[:4])
        if offenders
        else f"{refs} 条报错文本里的路径全部存在（扫 {nodes} 条 raise/assert）",
    )
    if offenders:
        fails.append(f"error messages point at missing files: {offenders}")


#: 生产侧 `new ApiError(0, …)` 至少要有这么多处，读出来少于它就判红。
#: 2026-12-25 实测生产代码共 5 处，其中 3 处 status=0；下限取 4，给正常合并留余地，
#: 同时挡住"解析器塌了 → 一个都没读到 → 全绿"（本仓 consistency 家族的既有纪律：
#: 读不出输入不等于通过）。
_MIN_ZERO_STATUS_CALLS = 4


def check_zero_status_apierror_has_kind() -> None:
    """`new ApiError(0, …)` 必须带第三个实参（kind），生产代码里一处不许漏。

    为什么立这条（2026-11-03 审查 A1）：`status = 0` 这一个值同时装着**两件不同的事**
    —— 断网/后端没起、前端等到超时（后端很可能还在跑）。
    于是唯一出口 `describeError` 只能按 status 分档，那一档给的
    "网络错误：后端连不上，请确认服务已启动" 对**超时**是反话：上传/抽取到点时后端
    已经把文件落了盘、还在建索引（`api/index.ts:74-78` 的立论写得很清楚），这句话
    催用户去重启服务并照着"假失败"再点一次。措辞住在抛出方、语义却只有抛出方知道
    —— 所以语义必须由抛出方标出来，而不是让下游猜。

    判据（与 `single-source literals` 同一取向：读 AST 之外的**结构**，不数原文）：
      * 生产代码（`frontend/src/**` 的 .ts/.tsx，**排除测试件与 dist**）里每一处
        `new ApiError(` 的**第一个实参**若是字面 `0`，就必须有第三个实参且含
        `"timeout"` / `"network"` 之一；
      * 顶层逗号切分（模板串与嵌套括号不吃进去），不是正则一刀切；
      * 读出的调用数 < `_MIN_ZERO_STATUS_CALLS` ⇒ 判红（解析器塌了不许当通过）；
      * 测试件豁免：mock 载荷是自足的假数据，而 `errors.test.ts` 里**故意**留了一条
        不带 kind 的用例，那是在测"分不清就不赌"这一路。
    """
    root = ROOT / "frontend" / "src"
    offenders: list[str] = []
    calls = 0
    zero_calls = 0
    for path in sorted(root.rglob("*")):
        if path.suffix not in (".ts", ".tsx") or not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if ".test." in rel or "dist" in path.parts:
            continue
        text = read_text(path)
        pos = 0
        while True:
            i = text.find("new ApiError(", pos)
            if i < 0:
                break
            pos = i + len("new ApiError(")
            # 括号配对取实参表（模板串里的括号不算，所以按引号状态跳过）
            depth = 1
            quote = ""
            j = pos
            while j < len(text) and depth > 0:
                ch = text[j]
                if quote:
                    if ch == quote:
                        quote = ""
                elif ch in "\"'`":
                    quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                j += 1
            if depth != 0:
                offenders.append(f"{rel} 有一处 new ApiError( 括号不配对，这条尺子读不动它")
                continue
            args = _top_level_args(text[pos : j - 1])
            calls += 1
            if args and args[0] == "0":
                zero_calls += 1
                kind = args[2] if len(args) >= 3 else ""
                if '"timeout"' not in kind and '"network"' not in kind:
                    line = text[:i].count("\n") + 1
                    offenders.append(f"{rel}:{line} status=0 却没标 kind（实参 {len(args)} 个）")
    if calls < _MIN_ZERO_STATUS_CALLS:
        offenders.insert(
            0, f"只读出 {calls} 处 new ApiError（下限 {_MIN_ZERO_STATUS_CALLS}）—— 读法坏了"
        )
    out(
        "status=0 ApiError has kind",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        # 两个数各说各的：`calls` 是扫到的全部抛点，其中 status=0 的才需要 kind。
        # 写成 "5/8 处都标了 kind" 会让人以为有 3 处漏标 —— 读数的措辞也算文案。
        else f"{calls} 处 new ApiError 里 {zero_calls} 处是 status=0，全部标了 kind",
    )
    if offenders:
        fails.append(f"ApiError(0) without kind: {offenders}")


def check_updater_beta_retired() -> None:
    """beta/预发布入口退役后，壳、托盘与页面都不许再留一条必 404 的选项。

    背景（2026-12-26 审计）：旧 beta 档让 updater 读 beta.yml 并开 allowPrerelease，而
    electron-builder 对 GitHub 只产 latest.yml、镜像 GenericProvider 又不做 404 回退，
    beta 档在镜像下必 404。单机自用定位下退役 beta，不再维护第二套 feed：
      1. `updater.ts` 用 `updateFeedback.ts` 的两个常量固定 latest / allowPrerelease=false，
         且常量的值就是 latest / false（类型检查看不出值被改回 beta）；
      2. 旧通道入口的代码形状在 updater / tray / 前端类型 / 更新卡里绝迹；
      3. 任一输入文件读不到 ⇒ 判红（读法塌了不许静默绿）。
    """
    paths = {
        "updater": ROOT / "shell" / "main" / "updater.ts",
        "feedback": ROOT / "shell" / "main" / "updateFeedback.ts",
        "tray": ROOT / "shell" / "main" / "tray.ts",
        "shellBridge": ROOT / "frontend" / "src" / "lib" / "shell.ts",
        "updateCard": ROOT / "frontend" / "src" / "components" / "UpdatePrefsCard.tsx",
    }
    offenders: list[str] = []
    sources: dict[str, str] = {}
    for label, path in paths.items():
        if not path.exists():
            offenders.append(f"{path.relative_to(ROOT).as_posix()} 不存在（这条尺子的输入丢了）")
            continue
        sources[label] = read_text(path)
    if offenders:
        out("updater beta retired", False, "; ".join(offenders))
        fails.append(f"updater beta inputs missing: {offenders}")
        return

    required = (
        (
            "updater",
            "autoUpdater.channel = UPDATER_FEED_CHANNEL;",
            "updater.ts 没把通道固定到 UPDATER_FEED_CHANNEL（latest）",
        ),
        (
            "updater",
            "autoUpdater.allowPrerelease = UPDATER_ALLOW_PRERELEASE;",
            "updater.ts 没把 allowPrerelease 固定到 UPDATER_ALLOW_PRERELEASE（false）",
        ),
        (
            "feedback",
            'export const UPDATER_FEED_CHANNEL = "latest" as const;',
            "updateFeedback.ts 的 UPDATER_FEED_CHANNEL 不是 latest",
        ),
        (
            "feedback",
            "export const UPDATER_ALLOW_PRERELEASE = false;",
            "updateFeedback.ts 的 UPDATER_ALLOW_PRERELEASE 不是 false",
        ),
    )
    for label, needle, message in required:
        if needle not in sources[label]:
            offenders.append(message)

    forbidden = (
        ("updater", "export type UpdaterChannel", "updater.ts 仍保留 UpdaterChannel 类型"),
        ("updater", "prefs.channel", "updater.ts 仍读取 prefs.channel"),
        ("updater", 'o.channel === "beta"', "updater.ts 仍保留 beta 偏好解析"),
        ("tray", "灰度 beta（预发布也收）", "托盘仍保留 beta 通道选项"),
        ("tray", "updater.setPrefs({ channel:", "托盘仍能写 channel 偏好"),
        ("shellBridge", 'channel: "stable" | "beta"', "前端 ShellBridge 仍暴露 beta 通道字段"),
        ("updateCard", "beta.yml", "更新卡仍宣称 beta.yml"),
        ("updateCard", "灰度通道", "更新卡仍显示灰度通道"),
    )
    for label, needle, message in forbidden:
        if needle in sources[label]:
            offenders.append(message)

    out(
        "updater beta retired",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "beta 入口已退役：固定 latest / allowPrerelease=false，托盘与页面无通道切换",
    )
    if offenders:
        fails.append(f"updater beta retired: {offenders}")


def check_gate_step_lists_aligned() -> None:
    """`gate-manifest.json` 的步骤清单必须自洽（新增步骤忘了登记 = 红）。

    来历（2026-11-03）：门禁迁到声明式清单之前，步骤清单 `STEPS`、每步上限表
    `STEP_TIMEOUTS`、CI 跳过集 `CI_SKIP` 是**同一批步骤名的三处声明**，`dict.get(name,
    DEFAULT)` 查不到不报错、只是那一步的上限**静默失效**；往 full 档加 `shell 更新反馈
    判据` 时就漏登记过一次，顺手还量出 `npm 依赖审计` 一路拿着 DEFAULT 跑。三处声明现已
    合成一处（清单的 `steps` 数组），那一族的病根随声明形状一起消失 —— 但**每一处仍然
    可以单独漏**，所以判据跟着搬家，不跟着消失。

    分工先说清，免得这里长成第二份校验器：通用 runner（`dev-skills/scripts/gate.py` 的
    `_load_manifest`）已经在**每次跑门禁时**校验 name 唯一、mode 合法、布尔开关类型、
    readings 结构 —— 那些错会让门禁当场退出，不需要尺子再抄一遍。剩下**没人兜**的只有
    runner 用 `setdefault` / `if "command" in step` 静默放过的两处，正是本条要钉的：
      1. 步骤没有 `command` —— 普通步在 `_run_step` 里会 KeyError 崩在半路；
      2. 步骤没有显式 `timeout` —— 静默掉进 runner 的 DEFAULT，每步上限失效。

    读法上的两条老教训照旧适用：空集算出来的"没问题"与真没问题长得一模一样，所以
    **先断言步骤清单非空**再算缺口；判据走 `json` 而不是正则/AST 扒文本，注释与说明文字
    进不了读数。

    清单自身完整就是这一格的全部判据：name 唯一 / mode / 开关类型由 runner 每次跑门禁时校验，
    这里不抄第二遍。本仓 CI 只剩 tag 打包臂、不跑门禁，也不再声明 `ci_skip`。
    """
    manifest = ROOT / "gate-manifest.json"
    offenders: list[str] = []
    if not manifest.exists():
        out("gate step lists aligned", False, "gate-manifest.json 不存在（这条尺子的输入丢了）")
        fails.append("gate-manifest.json missing for step-list check")
        return
    try:
        data = json.loads(read_text(manifest, errors="strict"))
    except (OSError, json.JSONDecodeError) as exc:
        out("gate step lists aligned", False, f"gate-manifest.json 读不动：{exc}")
        fails.append(f"gate-manifest.json unreadable: {exc}")
        return
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        offenders.append("steps 读出 0 条 —— 读法坏了，空集会把下面算成全绿")
        steps: list[dict] = []
    else:
        steps = [s for s in raw_steps if isinstance(s, dict)]
        if len(steps) != len(raw_steps):
            offenders.append(f"steps 里有 {len(raw_steps) - len(steps)} 项不是对象")

    if not offenders:
        # 契约步（type=contract/compare）自带命令形态，不要求 command 字段。
        for step in steps:
            name = step.get("name", "（无名步）")
            if "command" not in step and step.get("type") not in ("contract", "compare"):
                offenders.append(f"步骤「{name}」没有 command（_run_step 会 KeyError 崩在半路）")
            if "timeout" not in step:
                offenders.append(f"步骤「{name}」没有 timeout（每步上限静默掉进 DEFAULT）")
            elif not isinstance(step["timeout"], (int, float)) or isinstance(step["timeout"], bool):
                offenders.append(f"步骤「{name}」的 timeout 不是数字：{step['timeout']!r}")
    names = [str(s.get("name", "")) for s in steps]
    out(
        "gate step lists aligned",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else f"{len(names)} 步全带 command 与显式 timeout"
        "（name 唯一 / mode / 开关类型由 runner 每次跑门禁时校验，这里不抄第二遍）",
    )
    if offenders:
        fails.append(f"gate step lists drift: {offenders}")


#: 全量档（`--full`）的整趟墙钟预算，分钟。**用户口径（2026-12-27）**：全量门禁只在大重构
#: 与发新版本时跑，且「一般不超过 5 分钟才对」。它是写死的常量而不是清单里可调的旋钮 ——
#: 旋钮一可调，下一个人就会为了让某一趟变绿把它改成 20，而用户的耐心没有变。
#: 发布档（`scripts/gate_release.py`）不在这一条里：它本来就是分钟级以上的那一档。
FULL_TIER_BUDGET_MINUTES = 5


def check_gate_full_commands_carry_budget() -> None:
    """文档里教人跑 `--full` 的每一行命令，都必须自带整趟墙钟预算。

    来历（2026-12-27）：三档分完之后，`--full` 的 69.2s 只是**当时的读数**，没有任何东西
    拦着它变慢 —— 加一步"顺带再跑一遍覆盖率"、或把真机冒烟从 `release` 改回普通步，整趟
    就悄悄越过用户那条「一般不超过 5 分钟」，而下一趟仍会打印"全绿"。runner 本身早就有
    `--deadline-minutes`（到点打现场后退出 3），缺的只是**别处把它漏掉**：漏掉的那一行
    命令没有任何上限，跑多久都叫"通过"。

    为什么钉文档而不是钉清单的 `timeout`：`timeout` 是**单步上限**，不是耗时。本仓
    `pytest` 那步的 `timeout` 是 360s 而实际 33s —— 拿它当"这步很贵"的判据会误伤一堆
    正常步（实测第一次就是这么红错的）。命令是唯一的**入口**，钉住入口就钉住了整趟。

    发布档命令（含 `gate_release.py`）不在射程内：它自己有 `--budget-minutes`（默认 25
    分钟），且它本来就该跑十几分钟。
    """
    # 射程只算**可复制执行的命令行**，不算散文里提一嘴的 `gate.py --full`：
    # 判据要拦的是"照着这行敲下去"的那条，散文提到 `--full` 没有可执行面。
    pat = re.compile(r"gate\.py[^\n`]*--full")
    command_hint = re.compile(r"\bpython\b|\.venv")
    budget = f"--deadline-minutes {FULL_TIER_BUDGET_MINUTES}"
    offenders: list[str] = []
    scanned = 0
    # 扫描面 = 仓根的几份入口文档 + docs/（递归）。dev-skills/ 不在射程内：它是独立的
    # 通用层仓，它自己的 SKILL.md 讲通用口径，预算常量属于本仓。
    entry = {"AGENTS.md", "CONTRIBUTING.md", "README.md"}
    for path in iter_files(".md"):
        rel = path.relative_to(ROOT)
        if rel.parts[0] != "docs" and rel.as_posix() not in entry:
            continue
        for lineno, line in enumerate(read_text(path, errors="replace").splitlines(), 1):
            if not pat.search(line) or not command_hint.search(line):
                continue
            scanned += 1
            if budget in line:
                continue
            offenders.append(f"{path.relative_to(ROOT)}:{lineno} 教人跑 --full 却没带 `{budget}`")
    if scanned == 0:
        offenders.append(
            "扫到的 --full 命令为 0 条 —— 空集会把这条算成全绿，先查扫描面"
            "（本仓 docs/开发流程.md 的档位表里有一行）"
        )

    out(
        "gate full commands carry budget",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else f"{scanned} 行 --full 命令全带 {budget}（到点退出 3，不假装通过）",
    )
    if offenders:
        fails.append(f"gate full commands without budget: {offenders}")


#: 刻意**只走审批门、不进出厂白名单**的工具（`R102-37` 的拍板，2026-10-12）。
#:
#: `run_command` 的"批准语义"不属于开箱即用的对话轮：出厂角色白名单一律不含它，
#: 命令要跑必须过「设置——命令执行」的审批档（`core/common/approvals.py`）。
#: 反向差集（declared - wanted）因此对它是**预期内命中**，不是死工具的证据。
#: 但豁免必须自带判据 —— 它在 `check_role_whitelists_resolve` 里被三只钉子看着：
#: 声明在场、审计词表在场、出厂白名单不碰它。任一失守即红。
APPROVAL_GATED_TOOLS: frozenset[str] = frozenset({"run_command"})


def check_role_whitelists_resolve() -> None:
    """Every tool name in a built-in role's whitelist must resolve to a declared tool.

    The built-in role's whitelist listed `list_domains` / `list_roles` while
    `core/tools/builtin.py` was still an empty docstring - a permission list pointing at
    nothing, which reads as working code (技术评审与决策.md 「实现对齐核查」B1).

    ## 声明面只认 `@tool("...")`

    此前这里还加了两条"宽松兜底"：`def (\\w+)\\(` 和 `"([a-z][a-z0-9_]{2,})"`。后者的意思是
    "文件里出现过的任何小写字符串字面量都算已声明工具" —— 于是这个断言几乎恒真，
    白名单写错名字也照样绿。**一个永远不会失败的检查最危险的地方在于它给出的是假信心**
    （代码审查报告（第二轮）L4）。工具名在代码里只有一个权威声明处：`@tool("name")`。
    """
    sys.path.insert(0, str(ROOT / "src"))
    from rolecard_agent.domains.registry import domain_seed_roles  # noqa: PLC0415
    from rolecard_agent.roles.seed import BUILTIN_ROLES  # noqa: PLC0415

    self_rel = pathlib.Path(__file__).relative_to(ROOT).as_posix()
    declared: set[str] = set()
    for path in iter_files(".py"):
        if "tests" in path.parts:
            continue
        if path.relative_to(ROOT).as_posix() == self_rel:
            continue  # 本文件 docstring 里的 `@tool("name")` 是讲解，不是声明（`R102-37` 幻影）
        declared |= set(re.findall(r'@tool\("(\w+)"\)', read_text(path)))

    # 域种子角色（各域 `DomainSpec.seed_roles` 聚合，2026-10-04 起住在域自己包里）与
    # 内置角色同样随代码出厂：白名单写错名字要在这里大声失败，反向覆盖（声明了却没人
    # 引用）也要把它们的引用算进去。
    wanted: set[str] = set()
    for role in (*BUILTIN_ROLES, *domain_seed_roles()):
        wanted |= set(role.tool_whitelist or [])

    missing = sorted(wanted - declared)
    detail = (
        f"unresolved: {missing} (declared: {sorted(declared)})"
        if missing
        else f"{len(wanted)} names resolve against {len(declared)} declared tools"
    )
    out("role whitelists", not missing, detail)
    if missing:
        fails.append(f"built-in role whitelists name undeclared tools: {missing}")
    # 反向覆盖（`R102-37` 订正：原来注释许诺"死工具也大声失败"，代码只在 wanted 整体为空
    # 时才红 —— 那是一支**从不输出的空转臂**。真反向判（declared - wanted 非空即红）会先
    # 照到 `run_command`：它是审批门的工具面，出厂白名单**刻意**不含它（批准语义不属于
    # 开箱即用的对话轮）。**拍板（2026-10-12）：维持"只走审批门"，收成显式豁免** ——
    # 豁免不是死缓，三只钉子看着它（任一失守即红）：
    #   ① 豁免的工具必须真实声明（`@tool("...")` 在场）—— 删了工具忘了删豁免，当天红；
    #   ② 豁免的工具必须在审计动作词表里 —— 审批门的工具面必须留痕，词表删词即红；
    #   ③ 豁免的工具不得出现在任何出厂白名单里 —— 哪天决定开箱给它，豁免就过期了。
    from rolecard_agent.base.audit import AUDIT_ACTIONS  # noqa: PLC0415

    gated = APPROVAL_GATED_TOOLS
    undeclared_gated = sorted(gated - declared)
    unlogged_gated = sorted(gated - AUDIT_ACTIONS)
    leaked_gated = sorted(gated & wanted)
    gated_problems = (
        [f"豁免工具未声明: {undeclared_gated}" if undeclared_gated else ""]
        + [f"豁免工具不在审计词表: {unlogged_gated}" if unlogged_gated else ""]
        + [f"豁免工具已进出厂白名单（豁免过期）: {leaked_gated}" if leaked_gated else ""]
    )
    gated_problems = [p for p in gated_problems if p]
    if gated_problems:
        fails.extend(f"approval-gated tool exemption invalid: {p}" for p in gated_problems)
        out("role whitelist coverage", False, "; ".join(gated_problems))
    else:
        unused = sorted(declared - wanted - gated)
        if declared and not wanted:
            fails.append("tools are declared but no built-in role references any of them")
            out("role whitelist coverage", False, "no whitelist references any declared tool")
        elif unused:
            warns.append(
                f"role whitelist coverage: 出厂白名单没人引用的工具 {unused}"
                " —— 是死工具还是刻意只走审批门，需要一次拍板（R102-37）"
            )
        else:
            out(
                "role whitelist coverage",
                True,
                f"反向差集只余刻意豁免的审批门工具 {sorted(gated)}（三只钉子在场）",
            )
