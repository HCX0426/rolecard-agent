"""`scripts/gate_release.py` 的选步与根推导测试。

它没有别的兜底：零步或点名写错时，若悄悄退出 0，发布前那趟就会「全过」而什么都没跑。
"""

from __future__ import annotations

import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "gate_release.py"


def _load():
    spec = importlib.util.spec_from_file_location("gate_release_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


gate_release = _load()


def _manifest(tmp_path: pathlib.Path, steps: list[dict]) -> pathlib.Path:
    path = tmp_path / "gate-manifest.json"
    path.write_text(json.dumps({"steps": steps}, ensure_ascii=False), encoding="utf-8")
    return path


def test_root_is_manifest_dir_not_script_dir(tmp_path):
    manifest = _manifest(tmp_path, [])
    assert gate_release._root_of(manifest) == tmp_path.resolve()
    assert gate_release._runner_of(tmp_path).parts[-3:] == ("dev-skills", "scripts", "gate.py")


def test_no_release_steps_is_an_error_not_a_silent_pass(tmp_path):
    manifest = _manifest(tmp_path, [{"name": "ruff", "mode": "both"}])
    steps, why = gate_release.plan_release_steps(manifest, [])
    assert steps is None
    assert "release" in why


def test_only_picks_a_subset_and_keeps_manifest_order(tmp_path):
    manifest = _manifest(
        tmp_path,
        [
            {"name": "覆盖率", "release": True},
            {"name": "ruff", "mode": "both"},
            {"name": "真机冒烟", "release": True},
        ],
    )
    steps, why = gate_release.plan_release_steps(manifest, ["真机冒烟", "覆盖率"])
    assert why == ""
    assert [s["name"] for s in steps] == ["覆盖率", "真机冒烟"]


def test_unknown_name_lists_what_is_available(tmp_path):
    manifest = _manifest(tmp_path, [{"name": "覆盖率", "release": True}])
    steps, why = gate_release.plan_release_steps(manifest, ["真机冒烟"])
    assert steps is None
    assert "真机冒烟" in why and "覆盖率" in why


def test_repo_manifest_declares_release_steps():
    """本仓的清单必须真有发布档步，否则 gate_release.py 一跑就红。"""
    steps = gate_release.release_steps(ROOT / "gate-manifest.json")
    assert steps, "gate-manifest.json 里一个 release 步都没有"
    names = {s["name"] for s in steps}
    # 覆盖率是最贵也最容易被误塞回 --full 的一步，点名钉住。
    assert any("覆盖率" in n for n in names)
    # release 步若不在 full 档，发布档与 --full 会各跑一遍。
    assert all(s.get("mode") == "full" for s in steps)


def test_budget_stops_the_run_and_zero_means_unlimited():
    """整趟墙钟预算：到点必须停，`0` 表示显式不限。

    单步超时只掐单步 —— 十步的 `timeout` 相加超过一小时，每一步都在超时边缘时，
    没有整趟预算的发布档要跑一小时以上才知道结束。这条判据钉住那个出口存在，
    以及「0 = 不限」不被误读成「0 秒 = 立刻停」。
    """
    assert gate_release.budget_exhausted(600, 0.0, 601.0) is True
    assert gate_release.budget_exhausted(600, 0.0, 599.0) is False
    # 边界：正好等于预算不算用尽（下一行才停），否则零耗时的第一步会被误杀。
    assert gate_release.budget_exhausted(600, 0.0, 600.0) is False
    assert gate_release.budget_exhausted(0, 0.0, 10_000.0) is False
    assert gate_release.budget_exhausted(-1, 0.0, 10_000.0) is False


def test_default_budget_leaves_room_for_the_measured_whole_run():
    """默认预算要容得下实测整趟（约 11 分钟），否则正常发版会被自己的预算掐停。"""
    assert gate_release.DEFAULT_BUDGET_SECONDS >= 11 * 60
