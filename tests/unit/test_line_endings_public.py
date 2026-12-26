"""一致性尺子 `check_line_endings` 覆盖 `frontend/public` 的那一半（2026-12-27 补）。

为什么加这半：`vite` 把 `public/` 原样字节复制进 `dist/`，仓库里存 LF、工作区那几份一旦
写成 CRLF，每次 `npm run build` 之后 `dist/` 里就多出几个"已修改"、`git diff` 却是空的
文件 —— 「dist 入库同步」于是在源码一字未改时红。这轮夜里它连续造出四次假红。

两臂都要钉（本仓老规矩）：文本资产 CRLF ⇒ 红；**二进制里偶然出现的 `\\r\\n` 字节不算**
—— 后者若不加，`frontend/public` 一进分母，所有 png / moc3 都会误报。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from consistency.runtime import gate_io  # noqa: E402


def _repo(tmp_path: pathlib.Path, files: dict[str, bytes]) -> pathlib.Path:
    for base in ("src", "tests", "scripts"):
        (tmp_path / base).mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
    return tmp_path


def _run(monkeypatch, root: pathlib.Path) -> list[str]:
    fails: list[str] = []
    monkeypatch.setattr(gate_io, "ROOT", root)
    monkeypatch.setattr(gate_io, "fails", fails)
    monkeypatch.setattr(gate_io, "_crlf_exempt_globs", lambda: ("*.bat", "*.ps1"))
    monkeypatch.setattr(gate_io, "out", lambda *a, **k: None)
    gate_io.check_line_endings()
    return fails


def test_public_里的文本资产写成_crlf_必须红(tmp_path, monkeypatch):
    root = _repo(tmp_path, {"frontend/public/st-cards/a.v1.json": b'{\r\n  "x": 1\r\n}\r\n'})
    fails = _run(monkeypatch, root)
    assert fails, "public 里的文本资产被 vite 原样复制进 dist，CRLF 必须拦"
    assert "a.v1.json" in fails[0]


def test_public_里的二进制不算_偶然的_crlf_字节不误报(tmp_path, monkeypatch):
    # png / moc3 里偶然出现 \r\n 字节序列不是缺陷。
    root = _repo(tmp_path, {"frontend/public/pets/a/sprite.png": b"\x89PNG\r\n\x1a\n\x00"})
    assert _run(monkeypatch, root) == []


def test_public_里的文本资产是_lf_绿(tmp_path, monkeypatch):
    root = _repo(tmp_path, {"frontend/public/x.svg": b"<svg>\n</svg>\n"})
    assert _run(monkeypatch, root) == []
