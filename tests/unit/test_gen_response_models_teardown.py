"""生成器采样期的临时根**建了就得收**（2026-12-23 那批 `%TEMP%` 残留的最大来源）。

为什么单独立一个文件：这条契约不属于"样本面锚点"（那个文件要跑十几秒的真种子，判据在
端点形状上）。这里只问一件事 —— `gen_response_models.pinned_sample_env()` 退出之后，
① 它钉的环境键回到进入前的值，② 它建出来的临时根一个不剩，③ 连跑两次不留累积。

不打端点、不建 app：钉的是收尾机制本身，秒级。
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
_GEN = ROOT / "scripts" / "tools" / "gen_response_models.py"


def _load_gen():
    spec = importlib.util.spec_from_file_location("grm_teardown_under_test", str(_GEN))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["grm_teardown_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_采样期临时根退出后一个不剩() -> None:
    """`pinned_sample_env()` 退出后：临时根被删，钉住的环境键逐字还原。"""
    grm = _load_gen()
    keys = grm._PINNED_ENV
    before = {k: os.environ.get(k) for k in keys}
    os.environ["SQLITE_PATH"] = "sentinel-sqlite"
    os.environ["DATA_ROOT"] = "sentinel-data-root"
    sentinel = {k: os.environ.get(k) for k in keys}
    try:
        with grm.pinned_sample_env():
            # 进来先快照（sentinel 要留住），临时根惰性建一次
            assert os.environ["SQLITE_PATH"] == "sentinel-sqlite"
            root = grm._sample_tmpdir()
            assert root.is_dir(), f"临时根没建出来：{root}"
            os.environ["SQLITE_PATH"] = str(root / "gen-models.db")
            os.environ["DATA_ROOT"] = str(root / "data-root")
            os.environ["SHELL_RELEASE_DIR"] = "sentinel-release"
        assert not root.exists(), f"临时根没被收掉：{root}"
        assert grm._SAMPLE_TMPDIR is None, "采样临时根句柄没清 —— 下一次会另建一个"
        assert grm._SAMPLE_CLIENT is None, "采样客户端没清"
        for key in keys:
            assert os.environ.get(key) == sentinel[key], (
                f"{key} 没还原：{os.environ.get(key)!r} != {sentinel[key]!r}"
            )
    finally:
        grm.close_sample_client()
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_连跑两次不累积目录() -> None:
    """幂等：第二趟建的是新根、第一趟的根已经不在 —— 从前这里是每趟留一个。"""
    grm = _load_gen()
    before = {k: os.environ.get(k) for k in grm._PINNED_ENV}
    roots: list[pathlib.Path] = []
    try:
        for _ in range(2):
            with grm.pinned_sample_env():
                roots.append(grm._sample_tmpdir())
        assert roots[0] != roots[1], f"两趟拿到同一个根：{roots[0]}"
        gone = [str(r) for r in roots if r.exists()]
        assert not gone, f"跑完还有根留着：{gone}"
    finally:
        grm.close_sample_client()
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
