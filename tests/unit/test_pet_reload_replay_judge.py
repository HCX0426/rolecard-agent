"""一致性尺子 `check_pet_reload_state_replay` 的造仓测试（2026-12-27 放宽扫两个文件时补）。

这条判据原先只认 `PetPage.tsx`。把三处 pull 样板收进 `hooks/useShellFlag.ts` 之后，
只认页面的写法就等于把实现弄丢了 —— 所以放宽成「页面或 hook 里都算」。**放宽必须有边界**：
把 hook 里的调用删掉、只留一句注释，也必须红。这条测试就是那个边界的锁。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from consistency.runtime import ui  # noqa: E402

WIN = (
    'win.webContents.on("did-finish-load", () => {\n'
    "    petIsExpanded = false;\n"
    "    lastPanelShift = 0;\n"
    "  });\n"
)
CALLS = ("petContentVisible", "petVoiceEnabled", "petPanelAutoHideMs")


def _repo(tmp_path: pathlib.Path, page: str, hook: str) -> pathlib.Path:
    for rel, body in (
        ("shell/main/windows.ts", WIN),
        ("frontend/src/pages/PetPage.tsx", page),
        ("frontend/src/hooks/useShellFlag.ts", hook),
    ):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return tmp_path


def _run(monkeypatch, root: pathlib.Path) -> list[str]:
    fails: list[str] = []
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(ui, "ROOT", root)
    monkeypatch.setattr(ui, "fails", fails)
    monkeypatch.setattr(ui, "read_text", lambda p: pathlib.Path(p).read_text(encoding="utf-8"))
    monkeypatch.setattr(ui, "out", lambda label, ok, detail="": seen.append((label, ok)))
    ui.check_pet_reload_state_replay()
    return fails


def test_页面就地写三处调用_绿(tmp_path, monkeypatch):
    page = "".join(f"bridge.{c}()\n" for c in CALLS)
    assert _run(monkeypatch, _repo(tmp_path, page, "")) == []


def test_收进_hook_也算_绿(tmp_path, monkeypatch):
    hook = "".join(f"() => bridge.{c}!()\n" for c in CALLS)
    assert _run(monkeypatch, _repo(tmp_path, "// 页面里只有 useShellFlag(...)\n", hook)) == []


def test_hook_里少了调用_必须红(tmp_path, monkeypatch):
    """放宽的边界：删掉调用、只留注释也想过，就红。"""
    hook = "// 以前这里调过 petContentVisible / petVoiceEnabled / petPanelAutoHideMs\n"
    fails = _run(monkeypatch, _repo(tmp_path, "", hook))
    assert fails, "hook 里一个调用都没有却判绿 ⇒ 这条判据被注释骗过去了"
    assert any("petContentVisible" in line for line in fails)


def test_壳侧复位块少一条_必须红(tmp_path, monkeypatch):
    page = "".join(f"bridge.{c}()\n" for c in CALLS)
    root = _repo(tmp_path, page, "")
    (root / "shell/main/windows.ts").write_text(
        'win.webContents.on("did-finish-load", () => {\n    petIsExpanded = false;\n  });\n',
        encoding="utf-8",
    )
    assert _run(monkeypatch, root), "只复位一条（只修半边）必须红"


def test_输入文件缺失_必须红(tmp_path, monkeypatch):
    root = _repo(tmp_path, "", "")
    (root / "frontend/src/hooks/useShellFlag.ts").unlink()
    assert _run(monkeypatch, root), "尺子的输入丢了不能静默判绿"
