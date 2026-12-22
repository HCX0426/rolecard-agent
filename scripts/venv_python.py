"""本平台 venv 解释器的**唯一**解析实现（2026-10-30 壳与脚本审计 #7：此前 gate.py 与
两个探针各写一份逐字等价的候选列表，后两份 docstring 还互相宣称「与 gate.py 同一
判据」——判据三处维护，改一处漏两处正是本仓反复抓的漂移族）。

为什么不能写死 Windows 那条路径：CI 的 Linux runner 上没有 `.venv/Scripts/python.exe`，
每一步都会以"文件不存在"失败（`bin/python` 才是那边的形状），而那副模样看起来像
"门禁跑了、全红"。同理，runner 上通常压根没有 `.venv` 目录 —— 依赖是直接装进系统
python 的，这时用 `sys.executable` 才是对的，而不是硬凑一个不存在的虚拟环境。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


#: `venv_python(require_venv=True)` 找不到 venv 时抛的。钩子用它把"没有 venv 就静默
#: 跳过静态检查"（报告 P1-3）变成"明确拒绝提交 + 一句人话"。
class NoVenv(RuntimeError):
    pass


def venv_python(*, require_venv: bool = False) -> str:
    """按平台找虚拟环境里那个解释器，找不到就退回**调用方自己用的那个**。

    `require_venv=True`：找不到就抛 `NoVenv` 而不是退回 `sys.executable`。CI 与
    `gate.py` 要的是"退回"（runner 上依赖直接装进系统 python，那里根本没有 `.venv`）；
    **本机提交钩子**要的是"必须找到"——没有 venv 时跳过 ruff/mypy 等于这道闸不存在。
    """
    for candidate in (
        ROOT / ".venv" / "Scripts" / "python.exe",  # Windows
        ROOT / ".venv" / "bin" / "python",  # Linux / macOS
    ):
        if candidate.exists():
            return str(candidate)
    if require_venv:
        raise NoVenv(
            "没找到 .venv（本机的 Python 依赖不在系统 python 里）。"
            "先跑 scripts/dev.ps1 建好虚拟环境，再提交；"
            "不想用钩子时显式 `git commit --no-verify`（这一步会留下记录）。"
        )
    return sys.executable


if __name__ == "__main__":
    # 命令行入口（pre-commit 钩子用）：`python scripts/venv_python.py --require-venv`
    # 把解释器路径打到 stdout，找不到 venv 时非零退出 + 一句人话打到 stderr。
    # 没有这个入口，钩子要么再手抄一份候选列表（P1-3 要消灭的正是这个），
    # 要么 import 一个模块再把它的副作用当结果用 —— 两者都绕开了"唯一出处"。
    import argparse as _argparse

    _parser = _argparse.ArgumentParser(description="打印本平台 venv 解释器路径")
    _parser.add_argument(
        "--require-venv",
        action="store_true",
        help="找不到 .venv 时报错退出（默认退回当前解释器）",
    )
    _args = _parser.parse_args()
    try:
        print(venv_python(require_venv=_args.require_venv))
    except NoVenv as _exc:
        print(str(_exc), file=sys.stderr)
        raise SystemExit(2) from None
