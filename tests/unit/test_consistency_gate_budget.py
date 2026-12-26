"""`--full` 的 5 分钟上限：文档里那条命令必须自带 `--deadline-minutes 5`。

（`checks_runtime.check_gate_full_commands_carry_budget`）

为什么这条判据存在（2026-12-27）：`--full` 当时实测 69.2s，但没有任何东西拦着它变慢 ——
往里面塞一步分钟级重活，下一趟照样打印"全绿"，只是要等十几分钟，而用户的口径是
「全量门禁只在大重构和发新版本时跑，一般不超过 5 分钟才对」。runner 早就有
`--deadline-minutes`（到点打现场退出 3），缺的只是**文档里那行命令把它漏掉**。

两臂都钉：命令行不带预算 ⇒ 红；带了 ⇒ 绿。只有后一臂时，一个恒绿的尺子也能"通过"。
另外钉住射程 —— 散文里提一嘴 `gate.py --full` 不算命令，否则这条尺子会把每篇提到
全量档的文档都判红，人只好给它加豁免，那才是真的失守。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from consistency import core  # noqa: E402
from consistency.runtime import gate_io  # noqa: E402


def _world(tmp_path: Path, body: str) -> tuple[bool, str]:
    """在临时世界里造一份 docs/开发流程.md，跑一次尺子，返回 (是否全绿, 报错文本)。"""
    doc = tmp_path / "docs" / "开发流程.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(body, encoding="utf-8")
    real_root = core.ROOT
    real_gate_root = gate_io.ROOT
    core.ROOT = tmp_path
    gate_io.ROOT = tmp_path
    core.fails.clear()
    core._file_walk_cache.clear()
    try:
        gate_io.check_gate_full_commands_carry_budget()
        return not core.fails, "\n".join(core.fails)
    finally:
        core.ROOT = real_root
        gate_io.ROOT = real_gate_root
        core.fails.clear()
        core._file_walk_cache.clear()


def test_命令不带预算要红(tmp_path: Path) -> None:
    ok, text = _world(
        tmp_path,
        "| 大重构 | `.venv\\Scripts\\python.exe dev-skills/scripts/gate.py "
        "--manifest gate-manifest.json --full` | 一分钟出头 |\n",
    )
    assert not ok, "不带 --deadline-minutes 的 --full 命令被放行了"
    assert "开发流程.md:1" in text


def test_命令带预算就绿(tmp_path: Path) -> None:
    ok, text = _world(
        tmp_path,
        "| 大重构 | `.venv\\Scripts\\python.exe dev-skills/scripts/gate.py "
        "--manifest gate-manifest.json --full --deadline-minutes 5` | 一分钟出头 |\n",
    )
    assert ok, text


def test_散文里提到全量档不在射程内(tmp_path: Path) -> None:
    """`gate.py --full` 出现在解释性句子里（不是可敲的命令）时不该判红。"""
    ok, text = _world(
        tmp_path,
        "| 大重构 | `.venv\\Scripts\\python.exe dev-skills/scripts/gate.py "
        "--manifest gate-manifest.json --full --deadline-minutes 5` | 一分钟出头 |\n"
        "CI 不跑什么：全部由本机 `gate.py --full` 逐字覆盖（见上一节）。\n",
    )
    assert ok, text


def test_扫描面为空要红而不是静默全绿(tmp_path: Path) -> None:
    """一行 --full 命令都扫不到时，空集会算成全绿 —— 这条必须自己说出来。"""
    ok, text = _world(tmp_path, "# 这里一条命令都没有\n")
    assert not ok
    assert "扫描面" in text or "0 条" in text
