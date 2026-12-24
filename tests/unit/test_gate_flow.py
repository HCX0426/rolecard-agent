"""门禁的**控制流**：失败即停与并发边界。

为什么单给这段写用例（与 `test_gate_readings.py` 同一个理由）：这一段的错法全都**不报错**。
"静态组红了但后面的步骤照跑"是白烧几分钟（CI 上白烧几分钟 ×2 计费的 Windows 分钟）；
"pytest 与静态组其实没并发"是白等 15-30s —— 两种都是"门禁看起来正常、只是慢/只是多"，
而**没有人会为此报 bug**。所以判据钉在这里：

* 失败即停那条缝是**真的发生过**的：加了并发组之后 `break` 只跳出了结算循环，
  `rest` 照样跑（ruff 报个错还要把整套用例烧完），而文档里写着"任何一步失败即停"。

**这里曾经还有两条用例，连同它们守的东西一起删了**：一条"pytest 与静态组真的并发"的
握手用例 —— 2026-10-07 实测把 pytest 也拉进并发反而更慢（整趟 142s → 254s：pytest 88s →
244s、vitest 9s → 61s，本机 16GB 且常态 70% 占用，三档 mypy + pytest -n 4 + node 是明显
超额认购），那条路当天退回；一条"读数在读数生产者之后才轮到 consistency"的先后用例 ——
它守的是对读时期"consistency 拿读数比 README"的形状，那把尺子随"数字移出散文"改成
反向守卫（不读值），这层先后从此没有消费者。"能并发"不等于"该并发"—— 要再动那一格，
先在满载机器上量一遍。

runner 已换成通用层的 `dev-skills/scripts/gate.py`（步骤由 `gate-manifest.json` 声明），
所以这里的"步骤表"改成**临时清单**：用 tmp 目录写一份 manifest，跑真 runner。

runner 本体的超时、看门狗与临时目录重定向由 `dev-skills/tests/test_gate_watchdog.py` 覆盖；
本文件只钉本项目 manifest 语义下的控制流。
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
GATE = ROOT / "dev-skills" / "scripts" / "gate.py"
PY = sys.executable


def _manifest(tmp_path: pathlib.Path, steps: list[dict]) -> pathlib.Path:
    path = tmp_path / "gate-manifest.json"
    path.write_text(json.dumps({"steps": steps}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _script(tmp_path: pathlib.Path, name: str, body: str) -> str:
    """写一个小脚本文件、返回能直接进 shell 的命令。

    不走 `python -c "..."`：Windows 的 `shell=True` 是 cmd，`-c` 里再嵌引号/括号要过
    两套转义，脆到会为了"用例本身写错"而红 —— 而这条用例要判的是门禁，不是转义。
    """
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return f'"{PY}" "{path}"'


def _run(tmp_path: pathlib.Path, steps: list[dict], *flags: str) -> subprocess.CompletedProcess:
    manifest = _manifest(tmp_path, steps)
    return subprocess.run(
        [PY, str(GATE), "--manifest", str(manifest), *flags],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )


def test_静态组红了就不再跑后面的步骤(tmp_path: pathlib.Path) -> None:
    """`rest` 里那一步**必须没被启动**：用"它会不会留下一个文件"当判据。

    现场：`break` 落在结算循环里，只跳过了"处理剩下的并发结果"，没挡住后面的串行步骤。
    症状是 ruff 报个错、门禁照样把整套用例烧完（本地 15s~90s，CI 上更贵），
    而输出最后仍报红 —— 所以**没有人会发现多跑的那几步**。
    """
    ran = tmp_path / "consistency-ran.txt"
    proc = _run(
        tmp_path,
        [
            {
                "name": "ruff",
                "command": _script(tmp_path, "ruff.py", "raise SystemExit(1)\n"),
                "parallel": True,
            },
            {"name": "mypy", "command": _script(tmp_path, "mypy.py", "pass\n"), "parallel": True},
            {
                "name": "pytest",
                "command": _script(tmp_path, "pytest.py", "print(1)\n"),
                "mode": "fast",
            },
            {
                "name": "consistency",
                "command": _script(
                    tmp_path, "consistency.py", f"open({str(ran)!r}, 'w').write('x')\n"
                ),
            },
        ],
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert not ran.exists(), "静态组已经红了，consistency 不该再跑（失败即停那条缝又开了）"
    assert "ruff" in proc.stdout, proc.stdout


def test_并发组失败时把它的输出补上(tmp_path: pathlib.Path) -> None:
    """并发跑不边跑边打（多步输出互相穿插等于没有输出），所以失败后必须补打一次。

    否则 CI 上只看到一行 `✗ name 失败`，真因留在被丢弃的 stdout 里。
    """
    proc = _run(
        tmp_path,
        [
            {
                "name": "lint",
                "command": _script(
                    tmp_path, "lint.py", "print('E501 line too long')\nraise SystemExit(1)\n"
                ),
                "parallel": True,
            },
        ],
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "E501 line too long" in proc.stdout, proc.stdout
