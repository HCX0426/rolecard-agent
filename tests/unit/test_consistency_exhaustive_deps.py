"""`exhaustive-deps` 豁免必须写理由（`checks_docs.check_exhaustive_deps_exemptions_say_why`）。

2026-12-27 实测全仓 9 处豁免，口径三种写法，其中一处**一个字的理由都没有**。
没理由的豁免最贵：下一个人不知道它为什么在，只能照抄或花半天重推一遍 —— 而它保护
的往往是一条真不变式（写错了就是每渲染重跑一次请求、或每拍量一次布局）。

两臂都钉：没有中文理由 ⇒ 红；写了 ⇒ 绿。只有后一臂时，一个恒绿的尺子也能"通过"。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from consistency import checks_docs, core  # noqa: E402


def _world(tmp_path: Path, rel: str, body: str):
    """在临时世界里造一个前端源文件，跑一次尺子，返回 (是否全绿, 报错文本)。"""
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    real_root = core.ROOT
    real_docs_root = checks_docs.ROOT
    core.ROOT = tmp_path
    checks_docs.ROOT = tmp_path
    core.fails.clear()
    core._file_walk_cache.clear()
    try:
        checks_docs.check_exhaustive_deps_exemptions_say_why()
        return not core.fails, "\n".join(core.fails)
    finally:
        core.ROOT = real_root
        checks_docs.ROOT = real_docs_root
        core.fails.clear()
        core._file_walk_cache.clear()


def test_没写理由的豁免要红(tmp_path: Path) -> None:
    ok, text = _world(
        tmp_path,
        "frontend/src/pages/X.tsx",
        "useEffect(() => { void f(); }, [a]); // eslint-disable-line react-hooks/exhaustive-deps\n",
    )
    assert not ok, "没理由的豁免被放行了"
    assert "frontend/src/pages/X.tsx:1" in text


def test_写了中文理由就绿(tmp_path: Path) -> None:
    ok, text = _world(
        tmp_path,
        "frontend/src/pages/Y.tsx",
        "// 稳定 ref：对象本身永不变，写进依赖只会每渲染重建。\n"
        "useEffect(() => { void f(); }, [a]); // eslint-disable-line react-hooks/exhaustive-deps\n",
    )
    assert ok, text


def test_测试文件不在射程内(tmp_path: Path) -> None:
    """测试里的豁免不扫：那里为了桩替身放宽依赖很常见，不该逼着每条都写理由。"""
    ok, text = _world(
        tmp_path,
        "frontend/src/pages/Y.test.tsx",
        "useEffect(() => {}, []); // eslint-disable-line react-hooks/exhaustive-deps\n",
    )
    assert ok, text


def test_别的规则豁免不归这条管(tmp_path: Path) -> None:
    ok, text = _world(
        tmp_path,
        "frontend/src/pages/Z.tsx",
        "// eslint-disable-next-line react-refresh/only-export-components\n",
    )
    assert ok, text
