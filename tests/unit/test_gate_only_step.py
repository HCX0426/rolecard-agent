"""零步当绿（`R102-38` 那族）：什么都没跑却打印「✓ 门禁全过」。

症状是这条用例存在的全部理由：选出来的步骤列表为空 ⇒ 循环一步不进 ⇒ 末尾那句
"✓ 门禁全过"照样打出来、退出码 0。补读数的人拿着"绿"去改文档，而实际上一个数都没重量 ——
与 `R28-64` 那族"少一个键长得像这一档本来不量它"是同一件事，只是这一次连读数都不写。

旧 runner 上有三种零法（打错 `--only` 的名字 / 名字命中但被档位过滤 / 并发组只命中一步
却被分组账漏掉），新 runner 把选择收窄成两条：

* `--step` 打错名字 → 回 1，并把清单里有的步骤名甩出来；
* 整档选不出任何步骤（清单全是 full 步、却按 fast 跑）→ 回 2，说清"没有任何东西被验证"。

两条都钉同一件事：**零步不许长得像绿**。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "dev-skills" / "scripts" / "gate.py"
PY = sys.executable


def _run(tmp_path: Path, steps: list[dict], *flags: str) -> subprocess.CompletedProcess:
    manifest = tmp_path / "gate-manifest.json"
    manifest.write_text(json.dumps({"steps": steps}, ensure_ascii=False), encoding="utf-8")
    return subprocess.run(
        [PY, str(GATE), "--manifest", str(manifest), *flags],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )


def test_a_typo_in_step_is_a_loud_failure_not_green(tmp_path: Path) -> None:
    proc = _run(
        tmp_path,
        [{"name": "一致性", "command": f'"{PY}" -c "pass"'}],
        "--step",
        "不存在的那一步xyz",
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "无此步骤" in proc.stdout and "一致性" in proc.stdout, (
        f"红了要说清红在哪、并把现有步骤名甩出来：{proc.stdout}"
    )
    assert "门禁全过" not in proc.stdout


def test_hitting_a_step_this_tier_filters_out_is_not_green(tmp_path: Path) -> None:
    """命中 ≠ 会跑：清单里只有 fast 步、却按 full 档跑 —— 零步依旧不许当通过。

    实测现场（旧 runner）：`--only "pytest(-x"`（fast 档步骤、不加 `--fast`）0.0s 打出
    "✅ 全部通过"、退出 0，一个数都没重量。
    """
    ran = tmp_path / "ran.txt"
    script = tmp_path / "s.py"
    script.write_text(f"open({str(ran)!r}, 'w').write('x')\n", encoding="utf-8")
    proc = _run(
        tmp_path, [{"name": "一致性", "command": f'"{PY}" "{script}"', "mode": "fast"}], "--full"
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "没有任何东西被验证" in proc.stdout, proc.stdout
    assert "一致性" in proc.stdout, "要说清清单里本来有哪些步骤"
    assert not ran.exists(), "零步不许真跑"
    assert "门禁全过" not in proc.stdout


@pytest.mark.parametrize("flags", [(), ("--fast",), ("--full",), ("--ci",)])
def test_真实清单在任何档位都选得出步骤(tmp_path: Path, flags: tuple[str, ...]) -> None:
    """反向对照：守卫不许把正常档位也判成零步。

    跑真清单的 `--list`（不真跑东西）：四个档位都必须是"≥1 步"。这一条同时兜住
    "清单被人改错 mode、整档选空"的形状 —— 那种改动在本地会立刻红，而不是等到 CI。
    """
    proc = subprocess.run(
        [PY, str(GATE), "--manifest", str(ROOT / "gate-manifest.json"), "--list", *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    first = proc.stdout.splitlines()[0]
    count = int(first.split("，")[1].split(" ")[0])
    assert count >= 1, f"{flags} 档选不出步骤：{first}"
