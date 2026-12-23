"""门禁把子进程临时目录搬进仓内每趟命名空间 —— 这条判据钉两件事，各对应一发实测假红。

背景（2026-11-04）：受限启动上下文里跑门禁时，系统 `%TEMP%` 间歇性不可写 ——
`shell updater 清理判据` 7 臂全栽 `EPERM: mkdtemp`，下一趟 `前端 vitest` 收集前
死在 `EPERM: open vitest-coverage-*.lock`。判据依赖"系统 TEMP 此刻可不可写"
与代码无关，是环境掷骰子。修复 = `_redirect_temp_for_children(root)`：TMPDIR/TEMP/TMP
指向 `build/tmp/gate-<pid>`（atexit 清扫），并在 `main()` 第一个 spawn 之前调用。

机制住在通用 runner（`dev-skills/scripts/gate.py`）里 —— 它不是本项目专属的形状，
任何在受限上下文里跑的门禁都会撞上。

两条断言对应两个可能被后人拆掉的点：
1. **环境真的被改了**（改函数体成 no-op → 红）；
2. **main() 真的调了它**（注释掉调用 → 红）—— 函数本身写得再对，没人调也是零。
第 2 条最初用源码子串匹配写，变异测试当场打脸：把调用**注释掉**后字面量还在
注释里、照样命中，绿的 —— 换成 AST（注释不进语法树）才算数。

第 1 条走**子进程探针**而不是本进程直接调：新 runner 在模块导入时就给 stdout/stderr
套了 `reconfigure`，直接 `exec_module` 会改掉 pytest 自己的捕获流（后面每个用例的输出
都跟着遭殃）。探针让"环境被改"与"门禁进程的输出流"各自独立。
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "dev-skills" / "scripts" / "gate.py"


def _probe(script: str) -> dict:
    """在子进程里跑一段探针代码，回传它看见的 json（stdout 被 runner 改过编码，故走 stderr）。"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stderr.strip().splitlines()[-1])


def test_redirect_points_all_three_keys_inside_the_per_run_namespace():
    """TEMP/TMP/TMPDIR 三键都落进 `build/tmp/gate-<本进程pid>`，目录真实存在。"""
    seen = _probe(
        "import importlib.util, json, os, pathlib, sys\n"
        f"spec = importlib.util.spec_from_file_location('gate_probe', r'{GATE}')\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        f"mod._redirect_temp_for_children(pathlib.Path(r'{ROOT}'))\n"
        "keys = ('TMPDIR', 'TEMP', 'TMP')\n"
        "out = {k: os.environ.get(k) for k in keys}\n"
        "out['_dir_exists'] = pathlib.Path(out['TEMP']).is_dir()\n"
        "out['_pid'] = os.getpid()\n"
        "sys.stderr.write(json.dumps(out) + chr(10))\n"
    )
    for key in ("TMPDIR", "TEMP", "TMP"):
        value = seen.get(key) or ""
        # 三键全设：python 认 TMPDIR>TEMP>TMP、node 在 Windows 认 TEMP>TMP，
        # 漏任何一键，另一端仍落到系统 TEMP（= 那两发假红的原地）。
        assert value, f"{key} 没被改：仍是系统临时目录"
        assert Path(value).parent == ROOT / "build" / "tmp", f"{key} 没落进仓内：{value!r}"
        # 每趟一个命名空间：名字里带的是**改环境那个进程**的 pid（并发两趟不撞 lock 文件名）。
        assert Path(value).name == f"gate-{seen['_pid']}", f"{key} 没带每趟命名空间：{value!r}"
    assert seen["_dir_exists"], f"本趟临时目录没建成：{seen['TEMP']}"
    assert seen["TMPDIR"] == seen["TEMP"] == seen["TMP"], "三键必须指同一个目录"


def test_redirect_leaves_the_environment_alone_when_it_cannot_create_the_dir() -> None:
    """建不成目录就**不动环境**（直接返回）：门禁不能因为"临时目录没建成"就不起跑。

    用只读形状造失败很脆，这里直接拿一个不存在的父路径当项目根 —— `mkdir(parents=True)`
    在 Windows 上对"盘符不存在"必然抛 OSError，且不需要改权限。
    """
    seen = _probe(
        "import importlib.util, json, os, pathlib, sys\n"
        f"spec = importlib.util.spec_from_file_location('gate_probe2', r'{GATE}')\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "before = {k: os.environ.get(k) for k in ('TMPDIR', 'TEMP', 'TMP')}\n"
        "mod._redirect_temp_for_children(pathlib.Path(r'Z:/no-such-drive-for-gate'))\n"
        "after = {k: os.environ.get(k) for k in ('TMPDIR', 'TEMP', 'TMP')}\n"
        "sys.stderr.write(json.dumps({'same': before == after}) + chr(10))\n"
    )
    assert seen["same"], "建不成目录却改了环境：首个子进程会落进一个不存在的 TEMP"


def test_main_invokes_the_redirect_before_the_first_possible_spawn():
    """`main()` 必须**以真实调用**（非注释）在第一个 spawn 之前执行该重定向。

    用 AST 而非源码子串：子串匹配会把注释掉的调用也当命中（变异测试实测过这一枪：
    仅注释调用仍全绿）。基线是 `_load_manifest`：新 runner 里它紧跟重定向、且它自己
    就可能往 stdout 打错误行；晚于任何一处 spawn = 首个子进程仍继承系统 TEMP。
    """
    tree = ast.parse(GATE.read_text(encoding="utf-8"))
    main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = [n for n in ast.walk(main_fn) if isinstance(n, ast.Call)]

    def callee(call: ast.Call) -> str:
        fn = call.func
        if isinstance(fn, ast.Name):
            return fn.id
        return getattr(fn, "attr", "")

    redirect_lines = [c.lineno for c in calls if callee(c) == "_redirect_temp_for_children"]
    assert redirect_lines, "main() 里没有 _redirect_temp_for_children() 的真实调用"
    spawn_names = {
        "_load_manifest",
        "_git",
        "_run_popen",
        "_run_step",
        "_run_one",
        "_run_selector",
        "_run_parallel",
        "_arm_watchdog",
    }
    spawn_lines = [c.lineno for c in calls if callee(c) in spawn_names]
    assert spawn_lines, "main() 里找不到任何 spawn/读取点，判据基线变了，先重审"
    assert min(redirect_lines) < min(spawn_lines), (
        "重定向必须排在第一个 spawn 之前："
        f"redirect@{min(redirect_lines)} 不早于最早 spawn@{min(spawn_lines)}"
    )
