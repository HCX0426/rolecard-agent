"""ui 这一族的判据：壳/页面/产物上的界面与接线（runtime 按主题再细分）。

收：应用图标多帧带 alpha、重载后两半复位、新开窗外送、IPC sender 锁、退出冒烟、
产物里的称谓与混指词。不收：几何常数与夹取数学（那是 `single_source` 的单一真值判据）。
执行顺序由 registry.CHECKS 唯一决定，本文件只回答"这一族住哪"。
"""

from __future__ import annotations

import ast
import re

from ..checks_audit import _BANNED_USER_VISIBLE
from ..core import (
    ROOT,
    fails,
    out,
    parse_ast,
    read_text,
)
from ._shared import _png_corner_alphas


def check_app_icon_frames() -> None:
    """应用图标必须是**多帧 + 带 alpha**（`R102` 归档后由用户报的"桌面图标有白底"换来）。

    装机版快捷方式的图标取自 exe 内嵌的那份 `shell/build/icon.ico`，而它从壳选型那次起
    就没人重生成过：**只有一帧 256、四角全不透明**（源图是"圆角方块摆在白画布上"的展示图，
    外圈留白被原样烙进来，右下角还带着生成器水印）。16/32/48 全靠硬缩，托盘与任务栏因此发糊。
    产物由 `scripts/tools/make_app_icon.py` 生成，这条只验结果，三格都判：
      · 帧数与档位：至少 6 帧，且 16/32/48/256 都在；
      · 每帧必须是 PNG 编码且 **color type = 6（RGBA）** —— 没有 alpha 通道就不可能透明；
      · 母图 `shell/app-icon-master.png` 必须在（图标要能重生成，不是手画的孤品）。
    """
    ico = ROOT / "shell" / "build" / "icon.ico"
    master = ROOT / "shell" / "app-icon-master.png"
    if not ico.exists():
        out("app icon is multi-frame RGBA", False, f"图标不在：{ico}")
        fails.append(f"app icon missing: {ico}")
        return
    data = ico.read_bytes()
    problems: list[str] = []
    if len(data) < 6 or int.from_bytes(data[2:4], "little") != 1:
        out("app icon is multi-frame RGBA", False, "不是 ICO（类型字段不是 1）")
        fails.append("shell/build/icon.ico is not an ICO")
        return
    count = int.from_bytes(data[4:6], "little")
    sizes: list[int] = []
    for i in range(count):
        e = data[6 + 16 * i : 22 + 16 * i]
        if len(e) < 16:
            break
        w = 256 if e[0] == 0 else e[0]
        h = 256 if e[1] == 0 else e[1]
        off = int.from_bytes(e[12:16], "little")
        ln = int.from_bytes(e[8:12], "little")
        sizes.append(min(w, h))
        blob = data[off : off + ln]
        if blob[:8] != b"\x89PNG\r\n\x1a\n":
            problems.append(f"{w}px 帧不是 PNG（读不到 alpha 通道）")
        elif len(blob) < 26 or blob[25] != 6:
            problems.append(f"{w}px 帧的 PNG color type 不是 6（RGBA），没有 alpha 通道")
        else:
            # 第四格：光"有 alpha 通道"挡不住白底 —— 通道在、四角全不透明照样是白底。
            # 阈值 16 是给圆角那圈抗锯齿留的余地（实测装机那份 32px 帧四角 alpha=1，
            # 而带白底那版是 255）；判据读的是**角**，不是"平均透明度"那种会被整图摊平的数。
            corners = _png_corner_alphas(blob)
            if corners is None:
                problems.append(f"{w}px 帧的角像素读不出（非 8bit/RGBA/无隔行？不能当成干净）")
            elif max(corners) >= 16:
                problems.append(f"{w}px 帧四角 alpha={corners} —— 白底回来了")
    if len(set(sizes)) < 6:
        problems.append(f"只有 {len(set(sizes))} 档帧，至少要 6 档")
    missing = sorted({16, 32, 48, 256} - set(sizes))
    if missing:
        problems.append(f"缺档位 {missing}")
    if not master.exists():
        problems.append(f"母图不在：{master.relative_to(ROOT)}")
    ok = not problems
    out(
        "app icon is multi-frame RGBA",
        ok,
        f"{len(set(sizes))} 档帧（{sorted(set(sizes))}），全部 PNG-RGBA"
        if ok
        else "；".join(problems),
    )
    if problems:
        fails.append(
            "app icon is not a clean multi-frame RGBA set: "
            + "；".join(problems)
            + " —— 重跑 .venv-ocr\\Scripts\\python.exe scripts/tools/make_app_icon.py"
        )


def check_pet_reload_state_replay() -> None:
    """重载后壳页两半回到同一起点：壳侧 did-finish-load 复位 + 页面挂载 pull 首值（A-7）。

    （A-7，2026-11-04）整页 reload（F5、错误页按钮等）把渲染端连锅端掉：新页面挂载时
    **默认收起、面板零位**，而壳侧
    `petIsExpanded` / `lastPanelShift` 会活过这一代不复位 —— 后果各自可数：

      * 残留 `petIsExpanded=true` ⇒ 「摊着别自动动」那几道闸门（吸边恢复、自动收起、
        停靠恢复）一直按住，`placePet` 还把非零位移推给一张收起的页；
      * 残留旧 `lastPanelShift` ⇒ `sendPanelShift` 的同值去重把**下一次展开**的真发送
        吃掉，页面停在 0，面板贴屏边那一截被切（去重只该防同代内重发）。

    判据钉两半，缺任一半都算复发：

      1. 壳侧 `did-finish-load` 复位块在场，且两条复位**逐字连续**（只复位一条 = 只修半边）；
      2. 页面挂载仍 pull 三个首值 —— 这半边是既有实现，index.ts 注释许过「页面 pull 首值、
         push 收变更」的愿，从此由尺子盯，不靠记性。

    第 2 半为什么扫**两个文件**（2026-12-27）：这三处 pull 的样板已收进
    `frontend/src/hooks/useShellFlag.ts`（形状完全相同的三份合并，`pick` 回调里逐字调那三个
    方法）。只认 `PetPage.tsx` 的话，收进 hook 就等于判据把实现弄丢了 —— 尺子该跟着机制走，
    不该反过来钉死实现放在哪个文件。但**放宽必须有边界**：三个方法必须真在
    `useShellFlag` 里被调用，否则把调用删了、只在别处留一句注释也能骗过它。
    """
    win_rel = "shell/main/windows.ts"
    pet_rel = "frontend/src/pages/PetPage.tsx"
    flag_rel = "frontend/src/hooks/useShellFlag.ts"

    texts: dict[str, str] = {}
    offenders: list[str] = []
    for rel in (win_rel, pet_rel, flag_rel):
        p = ROOT / rel
        if not p.exists():
            offenders.append(f"{rel} 不存在（尺子的输入丢了）")
            continue
        texts[rel] = read_text(p)

    if win_rel in texts:
        win = texts[win_rel]
        if 'win.webContents.on("did-finish-load"' not in win:
            offenders.append(
                f"{win_rel} 没有 did-finish-load 复位钩子（重载=换代，壳侧两条真相要归零）"
            )
        reset_block = "petIsExpanded = false;\n    lastPanelShift = 0;\n  });"
        if reset_block not in win:
            offenders.append(f"{win_rel} 的复位块不是「两条逐字连续」（少一条 = 只修半边）")

    if pet_rel in texts:
        page = texts[pet_rel]
        flag = texts.get(flag_rel, "")
        for method, why in (
            ("petContentVisible", "内容旗子首值不再 pull"),
            ("petVoiceEnabled", "语音旗子首值不再 pull"),
            ("petPanelAutoHideMs", "自动收起秒数首值不再 pull"),
        ):
            # 样板在页面上就地写，或在 hook 里写 —— 两处都算，但都必须真是一次调用。
            # 两种写法都认：`bridge.x()` 与 `bridge.x!()`（后者是收进 `pick` 回调后为了消掉
            # "可能是 undefined"的断言；判据认的是**调用**，不是写法）。
            calls = (f".{method}()", f".{method}!()")
            if not any(c in page or c in flag for c in calls):
                offenders.append(f"{pet_rel}：{why}（.{method}()）")

    out(
        "pet reload state replay",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "did-finish-load 复位两条逐字在场；页面挂载 pull 三个首值",
    )
    if offenders:
        fails.append(f"pet reload state replay: {offenders}")


def check_window_open_wiring() -> None:
    """新开窗外送只走 `windowOpenVerdict` 这一个判据（A-10：http/https → 系统浏览器）。

    （A-10，2026-11-04）`setWindowOpenHandler` 从前**一律 deny**：注入被挡住，真人点的
    合法外链也一起死。修成"判据一种、外送一处、其余仍拦"，但**行为改对了 ≠ 接线不会
    再退**（改回全拦不报编译错、测试也只测纯函数），所以钉四点：

      1. 判据本体还在 `navigation.ts`（与 `navigationVerdict` 同家）；
      2. index.ts 逐字走判据 + 逐字 `shell.openExternal`（缺任一半 = 白名单没接上/裸外送）；
      3. index.ts **不许内联 scheme 判断**（`protocol === "http:"` 出现在接线层 = 第二套逻辑）；
      4. 导航护栏测试真跑 `windowOpenVerdict`（判据绿但没人测 = 空尺子）。
    """
    nav_rel = "shell/main/navigation.ts"
    idx_rel = "shell/main/index.ts"
    test_rel = "shell/scripts/test-navigation-guard.cjs"

    texts: dict[str, str] = {}
    offenders: list[str] = []
    for rel in (nav_rel, idx_rel, test_rel):
        p = ROOT / rel
        if not p.exists():
            offenders.append(f"{rel} 不存在（尺子的输入丢了）")
            continue
        texts[rel] = read_text(p)

    if nav_rel in texts and "export function windowOpenVerdict(" not in texts[nav_rel]:
        offenders.append(f"{nav_rel} 缺 windowOpenVerdict 判据本体")

    if idx_rel in texts:
        idx = texts[idx_rel]
        if 'if (windowOpenVerdict(url) === "open-external")' not in idx:
            offenders.append(f"{idx_rel} 没走 windowOpenVerdict（改回全拦=外链又全死）")
        if "shell.openExternal(url)" not in idx:
            offenders.append(f"{idx_rel} 没有 shell.openExternal（判了 open-external 却没外送）")
        if 'protocol === "http:"' in idx or 'protocol === "https:"' in idx:
            offenders.append(f"{idx_rel} 内联了 scheme 判断（判据该只在 navigation.ts 一处）")

    if test_rel in texts and "windowOpenVerdict(" not in texts[test_rel]:
        offenders.append(f"{test_rel} 没覆盖 windowOpenVerdict（判据绿但没人测）")

    out(
        "window open wiring",
        not offenders,
        "; ".join(offenders[:5])
        if offenders
        else "判据在 navigation.ts；index.ts 走判据+openExternal 不内联；测试有覆盖",
    )
    if offenders:
        fails.append(f"window open wiring: {offenders}")


def check_ipc_sender_guard() -> None:
    """壳侧每条 IPC 通道都有 sender 锁：19 条走 fromOwnWindow，renderer-ready 自带更严那道（A-3）。

    （A-3，2026-11-04）页面渲染的是第三方角色卡（AI 生成内容）：`sandbox: true` 挡的是
    node，挡不住"页面里的脚本把桥方法挨个调一遍"。参数不可信各 handler 本来就有纪律，
    而**谁在说话**这道从前只有 `shell:renderer-ready` 有。判据钉三件事：

      1. helper `fromOwnWindow` 在场，且**两扇窗都算**（只留一半 = 另一扇窗的 IPC 全死）；
      2. 逐通道过：注册处到下一个注册处之间的片段必须带锁行；`shell:renderer-ready`
         例外但不是免检 —— 它必须带自己那道更严的（只认控制台）；
      3. 全局账：锁行数 == 注册数 - 1（防"锁跑出通道外"凑数，也给新通道留对账基准）。

    判据按**注册本身**分段，将来加通道自动纳入，不维护通道清单。
    """
    idx_rel = "shell/main/index.ts"
    p = ROOT / idx_rel
    if not p.exists():
        out("ipc sender guard", False, f"{idx_rel} 不存在（尺子的输入丢了）")
        fails.append("ipc sender guard: [输入文件丢失]")
        return

    src = read_text(p)
    offenders: list[str] = []

    if "function fromOwnWindow(" not in src:
        offenders.append("缺 fromOwnWindow 定义")
    else:
        if "id === mainWin.webContents.id" not in src:
            offenders.append("fromOwnWindow 不认控制台窗")
        if "id === petWin.webContents.id" not in src:
            offenders.append("fromOwnWindow 不认桌宠窗（那扇的 IPC 会全死）")

    matches = list(re.finditer(r'ipcMain\.(?:handle|on)\("([^"]+)"', src))
    if not matches:
        offenders.append("index.ts 里一个 ipcMain 注册都找不到（输入变了？）")
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(src)
        seg = src[m.start() : end]
        channel = m.group(1)
        if channel == "shell:renderer-ready":
            if "event.sender.id !== mainWin.webContents.id" not in seg:
                offenders.append("shell:renderer-ready 没有自己的更严 sender 校验")
        elif "if (!fromOwnWindow(event)) return;" not in seg:
            offenders.append(f"{channel} 没上 fromOwnWindow 锁")

    guards = src.count("if (!fromOwnWindow(event)) return;")
    if guards != len(matches) - 1:
        offenders.append(f"锁行 {guards} ≠ 注册 {len(matches)} - 1（锁跑出通道外 / 有通道漏锁）")

    out(
        "ipc sender guard",
        not offenders,
        "; ".join(offenders[:6])
        if offenders
        else f"注册 {len(matches)} 条：19 条 fromOwnWindow + renderer-ready 自带严锁",
    )
    if offenders:
        fails.append(f"ipc sender guard: {offenders}")


def check_quit_smoke_restore() -> None:
    """退出冒烟：失败也必须先回写探针再收场（A 系列延续，2026-11-04）。

    `process.exit()` **不执行 finally** —— 失败分支在 `try` 里就地 `exit(1)`，`finally`
    里"探针只活在这一轮里"的回写（`fs.writeFileSync(MAIN_JS, original)`）就永远不会跑，
    坏探针烙进 `out/main/main.js`：脚本 129 行的防污染段正是这类事故的前科（上轮崩在
    finally 之前，产物尾部留过**两枚**探针）。判据钉三件事：

      1. 本轮 `try` 窗口（`let killed` → `} finally {`）内 **零** `process.exit`；
      2. 失败分支记旗（`failed = true;`），栈外 `if (failed) process.exit(1);` 收场 ——
         rc=1 不丢（静默绿比红危险）；
      3. `finally` 仍回写 `MAIN_JS`。
    """
    rel = "scripts/js/shell_quit_smoke.js"
    p = ROOT / rel
    if not p.exists():
        out("quit smoke restore", False, f"{rel} 不存在（尺子的输入丢了）")
        fails.append("quit smoke restore: [输入文件丢失]")
        return

    src = read_text(p)
    offenders: list[str] = []

    try_i = src.find("let killed = false;")
    finally_i = src.find("} finally {")
    if try_i < 0 or finally_i <= try_i:
        offenders.append(f"{rel} 结构锚丢了（let killed / }} finally {{）——尺子的输入变了？")
    else:
        window = src[try_i:finally_i]
        if "process.exit(" in window:
            offenders.append("try→finally 之间仍有 process.exit（不跑 finally，探针回写缺席）")
        if "failed = true;" not in window:
            offenders.append("失败分支没记旗（failed = true）")
        after = src[finally_i:]
        if "if (failed) process.exit(1);" not in after:
            offenders.append("缺 if (failed) process.exit(1)（失败会静默绿）")

    if "fs.writeFileSync(MAIN_JS, original);" not in src:
        offenders.append("finally 不再回写探针（探针会留在构建产物里）")

    out(
        "quit smoke restore",
        not offenders,
        "; ".join(offenders)
        if offenders
        else "try 窗口零 exit：先回写探针，出栈后按旗收场（rc=1 不丢）",
    )
    if offenders:
        fails.append(f"quit smoke restore: {offenders}")


def check_bundled_copy() -> None:
    """已构建的 `frontend/dist` 里不许出现写死的女性称谓（09-28 轮 `R28-44` 的事后闸）。

    为什么这条查产物而不是查源码：**压缩后的 JS 里没有注释** —— 源码里那些「她在打字」
    多半是给我们自己看的说明，只有产物里出现的字才是用户真看得见的。所以这个信号是精确的，
    不需要一台 JSX AST 解析器去猜"这行是不是注释"。
    它今天就有价值：B 类改完之后我自己在 `ChatToolbar` 漏了一句「会打开她自己的那条对话」，
    是**浏览器里看一眼**才发现的（grep 的样式没覆盖"她自己"）。这条把"看一眼"变成尺子。
    新的合法用法（比如某个角色的名字里带"她"）出现时，把它加进 `_BUNDLED_COPY_ALLOWED` 并写理由。
    """
    assets = sorted((ROOT / "frontend" / "dist" / "assets").glob("*.js"))
    if not assets:
        out("bundled copy", True, "还没有构建产物，跳过（不是负面）")
        return
    hits: list[str] = []
    for path in assets:
        text = read_text(path)
        for token in _BUNDLED_GENDERED:
            if token in _BUNDLED_COPY_ALLOWED:
                continue
            at = text.find(token)
            if at >= 0:
                snippet = text[max(0, at - 24) : at + 24].replace("\n", " ")
                hits.append(f"{path.name}: …{snippet}…")
    out(
        "bundled copy",
        not hits,
        "; ".join(hits[:3]) if hits else f"{len(assets)} 个产物 chunk 里没有写死的女性称谓",
    )
    if hits:
        fails.append(f"gendered copy shipped in frontend/dist: {hits[:4]}")


_BUNDLED_GENDERED = ("她", "她们")


#: 产物里允许出现的女性称谓（键 = 那串字，值 = 为什么允许）。目前是空的。
_BUNDLED_COPY_ALLOWED: frozenset[str] = frozenset()


def check_vocabulary() -> None:
    """界面上的"后端/服务"不再一词三层（红：确证的混指；warn：裸「后端」的残余计数）。"""
    hits: list[str] = []
    soft = 0

    assets = sorted((ROOT / "frontend" / "dist" / "assets").glob("*.js"))
    for path in assets:
        text = read_text(path)
        for token in _BANNED_USER_VISIBLE:
            at = text.find(token)
            if at >= 0:
                snippet = text[max(0, at - 26) : at + 26].replace("\n", " ")
                hits.append(f"{path.name}: …{snippet}…")
            soft += text.count("后端")

    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = parse_ast(path)
        if tree is None:
            continue
        docs = {
            id(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        }
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docs:
                continue  # docstring 是给开发者看的，那里「后端」仍然精确
            for token in _BANNED_USER_VISIBLE:
                if token in node.value:
                    hits.append(f"{rel}:{node.lineno} …{node.value[:34]}…")
            soft += node.value.count("后端")

    out(
        "ui vocabulary",
        not hits,
        "; ".join(hits[:3])
        if hits
        else (
            f"产物 {len(assets)} 个 chunk + src 的字符串常量里都没有"
            f" {len(_BANNED_USER_VISIBLE)} 个混指词（裸「后端」还剩 {soft} 处，只数不拦）"
        ),
    )
    if hits:
        fails.append(f"mixed-layer wording shipped to users: {hits[:4]}")
