"""`tests/unit/` 的共用件：目前只有一个**门禁 runner 调用器**（两个 gate 用例文件共用）。

为什么不放进 `tests/conftest.py`：那份管的是应用侧夹具（离线铁律、chroma 泄漏、心跳、
模板库），跟"把一份临时清单喂给 `dev-skills/scripts/gate.py` 并收下它的进程结果"是两件事；
而且它每次会话都要 import 一遍，这个调用器只有那两个文件用得上。

为什么必须收成一份：两个文件各抄一份 `_run` 正是本仓反复收口的"同一条判据住两处"的
形状 —— 改一处 runner 调用口径（超时、编码、`cwd`）就得记得改两处，漏改的那份只会在
某台机器上红。

本文件没有 fixture，只有模块级函数，风格与 `tests/conftest.py` 的 `model_rows` 一致。
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
GATE = ROOT / "dev-skills" / "scripts" / "gate.py"
skip_without_gate = pytest.mark.skipif(
    not GATE.is_file(),
    reason="dev-skills 子模块未检出（公开仓 CI 不拉私有子模块）",
)


def run_gate(tmp_path: pathlib.Path, steps: list[dict], *flags: str) -> subprocess.CompletedProcess:
    """写一份临时清单、跑真 runner，把进程结果原样交回。

    `steps` 就是 `gate-manifest.json` 里 `steps` 那一段的形状（`name` / `command` /
    `mode` / `parallel` …）；`*flags` 原样转给 runner（`--step` / `--fast` / `--full` …）。
    `cwd` 落在 `tmp_path`：用例判的是"清单说了什么就选什么"，不是在真仓里跑一遍。

    口径（300s 超时、utf-8 + `errors=replace`）只在这里声明一次：改它的时候不会漏掉
    另一个文件 —— `tests/unit/test_gate_flow.py` 与 `tests/unit/test_gate_only_step.py`
    都是它的调用方。
    """
    manifest = tmp_path / "gate-manifest.json"
    manifest.write_text(json.dumps({"steps": steps}, ensure_ascii=False), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(GATE), "--manifest", str(manifest), *flags],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
