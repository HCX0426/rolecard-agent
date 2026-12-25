"""`dev-skills/scripts/gate.py` 那台"读数机"的测试：它安静地少一个键，比它报错更坏。

归属：被测的是 `dev-skills/scripts/gate.py` 的 runner，本文件只在项目的 manifest 与夹具上跑它。
runner 本体的单测在 dev-skills 的 `tests/`
（超时、看门狗、临时目录重定向、读数分槽都在那边）；这里只留
「本项目的清单会不会让它误判」这类用例。

为什么单给这段写用例（与 `test_bundle_parity.py` 同一个理由）：它防的是**读数静默烂掉**
（审计 `R28-55` 的第二次收口 `R28-64`）。而它已经以两种互不相同的方式失败过一次 ——
pytest 的 quiet 是累加的，命令行再补一个 `-q` 就是 verbosity −2，那行 `N passed` 连同失败时的
`FAILED tests/...` 一起被吞；vitest 的输出被 pipe 也照样带 ANSI，`Tests  336 passed` 在字节上
读不出 336。两种故障的**症状都是"少一个键"**，而少一个键与"这一档本来不量它"长得一模一样：
门禁全绿、数字的家一路停在旧值。所以这里钉的是四件事：命令行的形状、剥色之后再匹配、
"没跑"与"跑了没量到"必须分成两种落点、以及**分槽的纯度**（快数与慢数不许住进同一份
文件 —— 拍板"数字移出散文"的另一半，判据见 `test_fast_steps_leave_the_canon_slot_alone`）。

读数声明现在住在 `gate-manifest.json` 的每步 `readings` 里（旧 runner 的 `_READING_PATTERNS`
已随迁移删除），槽名 → 路径由顶层 `readings_files` 给。所以夹具也从"改模块全局变量"变成
"把真清单里的那一步 + 一份临时根目录喂进去"：**清单就是口径**，测试和 runner 读同一份。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.conftest import skip_without_gate

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "gate-manifest.json"
pytestmark = skip_without_gate


def _load_gate():
    path = ROOT / "dev-skills" / "scripts" / "gate.py"
    spec = importlib.util.spec_from_file_location("gate_under_test", str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _step(name: str) -> dict:
    """按名字取清单里的那一步（读数声明跟着步骤走，不再有第二份表）。"""
    for step in _manifest()["steps"]:
        if step["name"] == name:
            return step
    raise AssertionError(f"清单里没有这一步：{name}")


def _files() -> dict:
    return _manifest()["readings_files"]


def _write(
    gate, tmp_path: Path, name: str, output: str, ok: bool = True, head_only: bool = False
) -> None:
    gate._write_readings(_step(name), output, ok, tmp_path, _files(), head_only)  # noqa: SLF001


def _read(tmp_path: Path, slot: str = "scratch") -> dict:
    """读一个槽：默认 scratch（用例数/head 住那边），入库槽显式点名。"""
    return json.loads((tmp_path / _files()[slot]).read_text(encoding="utf-8"))


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch):
    """掐掉真实 git（读数机不该依赖仓库状态才有测试意义）。"""
    mod = _load_gate()
    monkeypatch.setattr(mod, "_git", lambda *a: "0123456789abcdef")
    return mod


def test_pytest_steps_do_not_stack_quiet_flags() -> None:
    """`addopts` 已经有一个 `-q`，命令里再补一个就会把汇总行整个吞掉（实测中招过）。"""
    addopts = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'addopts = "-q' in addopts, "pyproject 的 addopts 形状变了，这条用例的前提要重看"
    pytest_steps = [s for s in _manifest()["steps"] if s["name"].startswith("pytest")]
    assert pytest_steps, "门禁里找不到 pytest 步骤"
    for step in pytest_steps:
        assert "-q" not in step["command"], (
            f"{step['command']} 又补了一个 -q：与 addopts 叠成 verbosity -2，汇总行会消失"
        )


def test_reading_slots_must_be_declared_and_keys_must_be_unique() -> None:
    """读数声明自洽：槽必须在 `readings_files` 里有落点，键全局唯一。

    槽名打错（`canonical` 对 `canon`）= 这条读数静默不落盘，和"这档不量它"一模一样；
    同一个键声明进两个槽 = 两处互相覆盖，README 对哪个都可能是错的那个。
    """
    files = set(_files())
    seen: dict[str, str] = {}
    for step in _manifest()["steps"]:
        for reading in step.get("readings") or []:
            slot = reading.get("slot", "scratch")
            assert slot in files, f"{step['name']} 的读数槽 {slot!r} 没在 readings_files 里声明"
            key = reading["key"]
            assert key not in seen, f"读数键 {key} 同时出现在 {seen[key]} 与 {step['name']}"
            seen[key] = step["name"]
    assert {"backend_tests", "coverage_percent", "frontend_tests"} <= set(seen)


def test_vitest_summary_is_read_even_though_it_is_colored(gate, tmp_path: Path) -> None:
    # 取自实测的那一行：vitest 被 pipe 也照样上色，数字前后都是转义序列。
    prefix = "\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m"
    colored = prefix + "336 passed\x1b[39m\x1b[90m (336)\x1b[39m\n"
    _write(gate, tmp_path, "前端 vitest", colored)
    assert _read(tmp_path)["frontend_tests"] == "336"


def test_pytest_summary_yields_the_passed_count(gate, tmp_path: Path) -> None:
    out = "1319 passed, 1 skipped, 3 deselected in 134.56s\n"
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", out)
    data = _read(tmp_path)
    assert data["backend_tests"] == "1319"
    # 口径钉在这里：读的是**通过**数，不是 collect-only 的收集数（两者差的正是那条 skip）。
    # 时间戳带 UTC 偏移：同一份文件可能被两个时区的机器写，不带偏移就读不出"哪台机器量的"。
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}", data["backend_tests_at"]), (
        f"读数时间戳丢了时区偏移：{data['backend_tests_at']!r}"
    )


def test_a_step_that_ran_but_matched_nothing_leaves_a_marker(gate, tmp_path: Path) -> None:
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1326 passed, 1 skipped in 190s\n")
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "没有数字的一份输出\n")
    data = _read(tmp_path)
    assert "backend_tests_unreadable" in data
    assert data["backend_tests"] == "1326"  # 记号只说"这次没量到"，不抹掉上一次的真读数


def test_a_step_that_never_ran_is_left_alone(gate, tmp_path: Path) -> None:
    cov = "Required test coverage of 85% reached. Total coverage: 91.89%\n"
    _write(gate, tmp_path, "pytest(覆盖率)", cov)
    _write(gate, tmp_path, "前端 vitest", "Tests  336 passed (336)\n")
    canon = _read(tmp_path, "canon")
    scratch = _read(tmp_path)
    assert canon["coverage_percent"] == "91.89"  # 并发/分档跑：后一趟没跑那一步就不该动它的键
    assert "coverage_percent_unreadable" not in canon
    assert scratch["frontend_tests"] == "336"


def test_the_assertion_count_is_not_a_reading() -> None:
    """「一致性有几条断言」不许进读数机：那串数里含比对 README 这一条自己，是**自指**。

    README 漂 ⇒ 那条断言红 ⇒ 读到的数少 1 ⇒ 那句变成两处错；把它改对，下一趟又回到原值。
    10-01 实测打过一轮这个转圈（台账 `R28-69`），所以这一格退回门禁输出，谁都不抄。
    """
    keys = {r["key"] for s in _manifest()["steps"] for r in s.get("readings") or []}
    assert "consistency_assertions" not in keys
    # 判据本体住 consistency 包；按主题细分（P3-9 第二刀）后它搬进了 `checks_docs.py`，
    # 而 `checks.py` 只剩兼容聚合面 —— 所以按**族模块逐个找**，别写死某一个文件名，
    # 免得下一刀搬家又把这条用例变成找不到（本趟正是这样红过一次）。
    pkg = ROOT / "scripts" / "consistency"
    body = ""
    for candidate in sorted(pkg.glob("checks_*.py")):
        text = candidate.read_text(encoding="utf-8")
        if "def check_readme_headline_numbers" in text:
            start = text.index("def check_readme_headline_numbers")
            body = text[start : start + 3000]
            break
    assert body, "没在任何 checks_* 模块里找到 check_readme_headline_numbers"
    assert '"consistency_assertions"' not in body, "README 那条比对又去读自指的条数了"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "一致性 4" not in readme and "一致性 1" not in readme, "README 首屏又抄回那串自指的数"


def test_readings_paths_move_off_the_tracked_file_on_a_runner(tmp_path: Path) -> None:
    """`GATE_READINGS_SCRATCH` 置位时入库槽搬进 build/（CI/第二台机器的语义）。

    本机 win32 与 GitHub 的 Linux runner 各量各的，两边都对。入库那份记的是
    "哪台机器量的那一次"，让第二个机器覆盖它，等于两份事实互相把对方判成漂移。
    落点改写住 `main()`（`readings_files` 是顶层声明、在进程内一次性算出来），
    所以这里走真 CLI 跑一趟，而不是调某个函数 —— 只测函数不测调用点等于没测。
    """
    script = tmp_path / "cov.py"
    script.write_text(
        "print('Required test coverage of 90% reached. Total coverage: 91.89%')\n", encoding="utf-8"
    )
    manifest = {
        "readings_files": {"canon": "docs/gate-readings.json"},
        "steps": [
            {
                "name": "cov",
                "command": f'"{sys.executable}" "{script}"',
                "mode": "fast",
                "readings": [
                    {
                        "pattern": "Total coverage:\\s*([\\d.]+)%",
                        "key": "coverage_percent",
                        "slot": "canon",
                        "badge": True,
                    }
                ],
            }
        ],
    }
    (tmp_path / "gate-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    runner = ROOT / "dev-skills" / "scripts" / "gate.py"
    env = {**os.environ, "GATE_READINGS_SCRATCH": "1"}
    proc = subprocess.run(
        [
            sys.executable,
            str(runner),
            "--manifest",
            str(tmp_path / "gate-manifest.json"),
            "--step",
            "cov",
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "build" / "gate-readings.json").exists(), proc.stdout
    assert not (tmp_path / "docs").exists(), "env 置位时 runner 的任何一槽都不许碰入库那份"
    # badge 跟随槽文件同目录（不再有第二处硬编码落点）。
    assert (tmp_path / "build" / "coverage-badge.json").exists(), proc.stdout


def test_slot_shape_is_the_one_downstream_rulers_already_read() -> None:
    """读数文件的**键形状**是跨实现的契约，不是 runner 的私有细节。

    旧 runner 写出的形状已经沉淀在三个地方：`docs/gate-readings.json` 的在库内容、
    `scripts/consistency/checks_meta.py` 读的 `coverage_percent`，以及开发者手册里
    "覆盖率家族进 docs/gate-readings.json" 那句话。迁移换实现时最容易丢的正是这种
    "没人声明、但有人在读"的形状 —— 嵌套成 `_red_at: {key: ts}` 之后文件照样合法 JSON、
    门禁照样绿，只是红痕再没有尺子读得出来。所以这里钉的是**平铺**：

      * 记号是 `<key>_red_at`（不是某个容器的子键）；
      * 平台键名由项目在 manifest 里声明（`platform_key`），runner 的缺省形状
        `<key>_platform` 不该套到一个已经在用的名字上。
    """
    reading = _step("pytest(覆盖率)")["readings"][0]
    assert reading.get("platform_key") == "coverage_platform", (
        "覆盖率平台键名必须与 docs/gate-readings.json 里的在库键一致，"
        "否则 checks_meta 那边读的是一个永远不会被写的名字"
    )
    tracked = json.loads((ROOT / "docs" / "gate-readings.json").read_text(encoding="utf-8"))
    assert "coverage_platform" in tracked, "在库读数里已经没有 coverage_platform 了，这条前提要重看"


def test_fast_steps_leave_the_canon_slot_alone(gate, tmp_path: Path) -> None:
    """分槽的**主体判据**：快档的任何一步都不许写入库槽 —— 它每被写一次，工作树就脏一次。

    churn 的根（每绿跑必写的 head、每键 `_at`）现在全在 scratch；入库槽只由覆盖率那一步
    （全量档，且 src 有改动时才真跑）动。读数键连带的记号（`_unreadable`/`_red_at`）跟着
    各自的键走 —— 快数的记号不许落回入库文件。
    """
    _write(gate, tmp_path, "ruff", "All checks passed!\n")
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1319 passed, 1 skipped in 134.56s\n")
    _write(gate, tmp_path, "前端 vitest", "Tests  336 passed (336)\n")
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "没有数字的一份输出\n")
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1 failed, 957 passed in 158.34s\n", ok=False)
    assert not (tmp_path / _files()["canon"]).exists(), (
        "快档跑完入库槽根本不该存在 —— 它被写出来的那一刻就是一笔纯数字提交的开始"
    )
    scratch = _read(tmp_path)
    assert scratch["backend_tests"] == "1319"
    assert "backend_tests_unreadable" in scratch  # 记号跟着键住进同一个槽
    assert "backend_tests_red_at" in scratch  # 红跑留痕也在 scratch
    assert scratch["frontend_tests"] == "336"
    assert scratch["head"] == "0123456789ab"


def test_the_badge_follows_the_slot_and_never_the_producing_tree(gate, tmp_path: Path) -> None:
    """单元测试**不许**把假覆盖率写进生产的 `docs/coverage-badge.json`（2026-11-04 现形）。

    现场（哨兵实验三次坐实，不是推理）：把 badge 置成 `99.99%`，单跑
    `pytest tests/unit/test_gate_readings.py`（**完全不涉及覆盖率那步**）之后它变成
    `91.89%` —— 正是下面两条用例里那份假夹具的数。根因是"入库位置"有**两处声明**：
    夹具能把读数槽搬到 tmp，可 badge 的落点在 runner 里曾是硬编码的
    `ROOT / "docs" / "coverage-badge.json"` —— 同一个目录事实抄了两遍，夹具只盖得住其中一遍。

    所以这里要的不是"badge 内容对"，而是**落点派生自槽文件**（`slot_file.with_name(...)`）：
    把根目录换成 tmp 之后 badge 必须落在 tmp 里，生产那份一字节都不许动。用 73.31 这个跟
    任何既有夹具/读数都不同的数，防止"碰巧等于旧值"让断言假绿。
    """
    prod = ROOT / "docs" / "coverage-badge.json"
    before = prod.read_bytes() if prod.exists() else None

    _write(gate, tmp_path, "pytest(覆盖率)", "Total coverage: 73.31%\n")

    stubbed_badge = (tmp_path / _files()["canon"]).with_name("coverage-badge.json")
    assert stubbed_badge.exists(), (
        "badge 没跟着槽文件落进 tmp ⇒ 它的落点是另一处独立声明，测试会直接写生产文件"
    )
    badge = json.loads(stubbed_badge.read_text(encoding="utf-8"))
    assert badge["message"] == "73.31%", f"badge 没量到这一趟的数：{badge}"

    after = prod.read_bytes() if prod.exists() else None
    assert after == before, "单元测试改写了生产的 coverage-badge.json —— 入库落点又硬编码了一遍"


def test_slots_never_leak_into_each_other(gate, tmp_path: Path) -> None:
    """两槽的**纯度**：快数（用例数/head/记号）与慢数（覆盖率家族）不许住进同一份文件。

    分槽的判据是"多久变一次"，没有机器看门（README 那头只认链接、不读值）—— 两槽的
    边界由这条用例钉住：哪天有人给快键换槽或给入库槽添快键，这里当场红。
    """
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1319 passed, 1 skipped in 134.56s\n")
    _write(gate, tmp_path, "pytest(覆盖率)", "Total coverage: 91.89%\n")
    canon = _read(tmp_path, "canon")
    scratch = _read(tmp_path)
    coverage_family = {"coverage_percent", "coverage_percent_at", "coverage_platform"}
    assert canon == {
        "coverage_percent": "91.89",
        "coverage_percent_at": canon["coverage_percent_at"],
        "coverage_platform": sys.platform,
    }, f"入库槽只许住覆盖率家族，多了：{sorted(set(canon) - coverage_family)}"
    assert scratch["backend_tests"] == "1319" and scratch["head"] == "0123456789ab"
    assert "coverage_percent" not in scratch and "coverage_platform" not in scratch


def test_a_failed_step_produces_no_reading_but_leaves_a_red_mark(gate, tmp_path: Path) -> None:
    """红掉的那一步**不算量到了**：`1 failed, 957 passed` 里那个 957 会被同一个正则读走。

    10-01 实测撞到的：一次 chroma 偶发失败把 `backend_tests` 从 1326 洗成 957，而 README 那一格
    才是对的 —— 于是这条守卫差一点反过来把人对的那一格判成漂移。

    R102-36 半条（10-03 收）：红跑不写值，但要留"这一步红过"的痕 —— 从前静默退场，
    旧读数被钉在原地而没有任何一格说明最近一趟是红的。
    """
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1326 passed, 1 skipped in 190s\n")
    _write(
        gate,
        tmp_path,
        "pytest(-x, 无覆盖率)",
        "1 failed, 957 passed, 1 skipped in 158.34s\n",
        ok=False,
    )
    data = _read(tmp_path)
    assert data["backend_tests"] == "1326", "失败那一步的半截数字不该盖掉上一次的真读数"
    assert "backend_tests_unreadable" not in data, "问题不在输出格式，别打'没量到'的记号"
    assert data["backend_tests_red_at"], "红跑必须留痕：否则旧值被钉住而没人知道（R102-36 半条）"


def test_a_green_write_clears_the_red_mark(gate, tmp_path: Path) -> None:
    """红被绿取代才算翻篇（`R102-36` 半条）：记号只回答"最近一趟红没红"。

    下一次这个键量到新值时必须清掉 `_red_at` —— 否则它会一直喊狼来了，第二次就没人看。
    """
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1 failed, 957 passed\n", ok=False)
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1330 passed, 1 skipped in 190s\n")
    data = _read(tmp_path)
    assert data["backend_tests"] == "1330"
    assert "backend_tests_red_at" not in data, "绿跑量到新值后红痕必须清掉"


def test_evidence_retry_does_not_poison_the_count(gate, tmp_path: Path) -> None:
    """取证放行的那趟**量不到全量数**：不写这个键，旧值连旧 `_at` 一起留着。

    现场（10-04 实测，输入照抄那次门禁的 stdout）：chroma 偶发命中在册签名 → 首跑带
    `-x` 截断在 `1 failed, 1139 passed`，二跑只跑那一个文件打出 `32 passed`，两行**都
    不是全量**（真值 1524 这趟根本没出现）。读数机从前取匹配的最后一条，把
    `backend_tests` 洗成 32 —— 一致性拿它去比 README 1524，把**对的**那一格判漂。
    读数的诚实性在时间戳上：这趟没量到就不动 `_at`，下一趟干净绿跑刷新；`head` 照常
    更新（这一步确实绿了，只是这个键没数）。
    """
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1524 passed, 1 skipped in 60.1s\n")
    before = _read(tmp_path)
    assert before["backend_tests"] == "1524"

    evidence_output = (
        "⚠️  fast 档首跑红，且失败形状命中在册的 chroma 偶发（`R102-41`）。"
        "重跑那 1 个文件一次取证：['tests/unit/test_rag.py']\n"
        "1 failed, 1139 passed, 1 skipped in 58.75s\n"
        "⚠️  FLAKY-RECORDED：同一批文件二跑绿。这一趟按「未知」放行。\n"
        "32 passed in 2.05s\n"
    )
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", evidence_output)
    after = _read(tmp_path)
    assert after["backend_tests"] == "1524", "取证子集的 32 不许盖掉上一趟的全量读数"
    assert after["backend_tests_at"] == before["backend_tests_at"], "没量到就不许挪时间戳"
    assert after["head"] == "0123456789ab", "head 照常更新：这一步确实绿了"
    assert "backend_tests_unreadable" not in after, (
        "这不是'输出格式读不出'，是'这趟没量到' —— 打 unreadable 记号会让一致性去红，"
        "而取证放行本来就该按未知通过"
    )


def test_affected_subset_does_not_poison_the_count(gate, tmp_path: Path) -> None:
    """受影响子集那趟**量不到全量数**：与取证放行同一处理（不写值、不挪时间戳）。

    同族的现场刚出过一次（上一条用例）：子集跑的 `N passed` 与全量的数长得一模一样，
    读错就是把 README 那一格**对的**数判成漂。加了"受影响用例选择"之后，快档在改了 src/
    时默认只跑一部分文件 —— 那条路的输出里带 `[AFFECTED-SUBSET]` 记号，读数机必须认它。
    """
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", "1595 passed, 1 skipped in 80.0s\n")
    before = _read(tmp_path)
    subset_output = (
        "[AFFECTED-SUBSET] 这一趟只跑 7 个受影响文件（fast 档）—— 全量读数这趟不刷新\n"
        "42 passed, 1 skipped in 6.10s\n"
    )
    _write(gate, tmp_path, "pytest(-x, 无覆盖率)", subset_output, head_only=True)
    after = _read(tmp_path)
    assert after["backend_tests"] == "1595", "子集的 42 不许盖掉上一趟的全量读数"
    assert after["backend_tests_at"] == before["backend_tests_at"], "没量到就不许挪时间戳"
    assert after["head"] == "0123456789ab", "head 照常更新：这一步确实绿了"
    assert "backend_tests_unreadable" not in after, (
        "这不是'输出格式读不出'：打 unreadable 记号会让一致性去红，而子集绿本来就该按未知通过"
    )
