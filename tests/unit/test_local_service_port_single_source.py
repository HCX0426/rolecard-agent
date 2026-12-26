"""一致性尺子 `check_local_service_port_single_source` 的造仓测试。

这条尺子扫的是 `src/` 与 `scripts/` 里 11434 只许出现在 `config.py`，而它自己就是
唯一读它的地方 —— 有人把端口抄回第二处时，除了整仓门禁没有别的东西会红。所以三臂都要钉住
（本仓老规矩：只测 deny 那一半的护栏救不了任何人）：

  * 抄到第二处 ⇒ 红（就是当初五个各写各的主人的形状）；
  * 归属文件里没有这个端口 ⇒ 也红（单源被删 = 机制空转，不能因为「一处都没有」就绿）；
  * 只有归属文件写着它 ⇒ 绿（否则一条恒红的尺子也能「发现」问题）。

尺子用模块级 `ROOT`，所以造仓靠 monkeypatch 模块上的名字，与
`test_consistency_walk_pruning.py` 换 `core.ROOT` 是同一个手法。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from consistency.runtime import single_source as ss  # noqa: E402

OWNER = "src/rolecard_agent/config.py"


def _repo(tmp_path: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    """造一个临时仓。

    尺子要算「自己相对仓根的路径」（自指豁免），所以把判据文件原样复制进仓里 ——
    真仓库里它就在 `scripts/consistency/runtime/`，造仓也照这个位置放。
    """
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode("utf-8"))
    self_rel = pathlib.Path(ss.__file__).relative_to(ROOT)
    mirror = tmp_path / self_rel
    mirror.parent.mkdir(parents=True, exist_ok=True)
    mirror.write_bytes(pathlib.Path(ss.__file__).read_bytes())
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "scripts").mkdir(exist_ok=True)
    return tmp_path


def _run(monkeypatch, root: pathlib.Path) -> tuple[list[str], list[str]]:
    """跑尺子，返回 (判红的说明, 追加到 fails 的行)。"""
    fails: list[str] = []
    seen: list[tuple[str, bool]] = []
    self_rel = pathlib.Path(ss.__file__).relative_to(ROOT)
    monkeypatch.setattr(ss, "ROOT", root)
    # 自指豁免靠 `__file__` 相对 `ROOT` 算，换根时必须一起换，否则 relative_to 抛 ValueError。
    monkeypatch.setattr(ss, "__file__", str(root / self_rel))
    monkeypatch.setattr(ss, "fails", fails)
    monkeypatch.setattr(
        ss,
        "read_text",
        lambda p: pathlib.Path(p).read_text(encoding="utf-8"),
    )
    monkeypatch.setattr(ss, "out", lambda label, ok, detail="": seen.append((label, ok)))
    ss.check_local_service_port_single_source()
    return [label for label, ok in seen if not ok], fails


def test_端口只写在归属文件里_必须绿(tmp_path, monkeypatch):
    root = _repo(tmp_path, {OWNER: 'DEFAULT_LOCAL_SERVICE_BASE_URL = "http://127.0.0.1:11434"\n'})
    red, fails = _run(monkeypatch, root)
    assert red == [] and fails == []


def test_抄到第二处_必须红并点名那一处(tmp_path, monkeypatch):
    root = _repo(
        tmp_path,
        {
            OWNER: 'DEFAULT_LOCAL_SERVICE_BASE_URL = "http://127.0.0.1:11434"\n',
            "src/rolecard_agent/rag/probe.py": 'FALLBACK = "http://127.0.0.1:11434"\n',
            "scripts/probe_models.py": 'URL = "http://localhost:11434"\n',
        },
    )
    red, fails = _run(monkeypatch, root)
    assert red, "端口抄回第二处却没判红 ⇒ 这把尺子是摆设"
    assert fails, "判红必须进 fails，否则整趟门禁照样绿"
    detail = fails[0]
    assert "src/rolecard_agent/rag/probe.py" in detail
    assert "scripts/probe_models.py" in detail


def test_归属文件里反而没有端口_必须红(tmp_path, monkeypatch):
    root = _repo(
        tmp_path,
        {
            OWNER: "DEFAULT_LOCAL_SERVICE_BASE_URL = None\n",
            "scripts/probe_models.py": 'URL = "http://127.0.0.1:11434"\n',
        },
    )
    red, fails = _run(monkeypatch, root)
    assert red
    # 「单源被删」要说清楚，而不是只报那个抄它的脚本 —— 否则读的人去改错文件。
    assert any("单源被删" in line for line in fails), fails


def test_scripts_里的脚本同样算抄第二处(tmp_path, monkeypatch):
    """`src/` 绿不代表 `scripts/` 绿：取证探针那一族就是写在 scripts/ 下的。"""
    root = _repo(
        tmp_path,
        {
            OWNER: 'X = "http://127.0.0.1:11434"\n',
            "scripts/tools/probe_ocr.py": 'BASE = "http://127.0.0.1:11434"\n',
        },
    )
    red, fails = _run(monkeypatch, root)
    assert red and "scripts/tools/probe_ocr.py" in fails[0]
