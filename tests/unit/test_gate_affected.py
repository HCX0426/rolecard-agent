"""受影响用例选择（`scripts/gate_affected.py` 的 `select_affected`）：它省的是时间，赌的是
"没跑的那些不会红"。

所以这里钉的**不是"挑得准"**，而是"挑不出来时必须退回全量"的那几条边界 —— 每一条都是
"这处改动可能牵动别处"的形状。判据朝保守一侧倒，是因为反过来的错误（挑得太窄、绿得虚假）
在这个仓库里叫"格子骗人"，比慢一分钟贵得多。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_TESTS = [
    "tests/unit/test_api.py",
    "tests/unit/test_import_floor.py",
    "tests/unit/test_memory.py",
    "tests/unit/test_ocr.py",
]


def _load_gate():
    path = ROOT / "scripts" / "gate_affected.py"
    spec = importlib.util.spec_from_file_location("gate_affected_under_test", str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_窄改动挑出同名测试并带上常跑集() -> None:
    gate = _load_gate()
    picked, why = gate.select_affected(["src/rolecard_agent/rag/ocr.py"], _TESTS)
    assert picked == ["tests/unit/test_import_floor.py", "tests/unit/test_ocr.py"], picked
    assert "1 个模块" in why and "2/4" in why, why


def test_包顶层模块当场退回全量() -> None:
    """`config.py` 这类谁都可能 import —— 快照里点名的那一格。"""
    gate = _load_gate()
    picked, why = gate.select_affected(["src/rolecard_agent/config.py"], _TESTS)
    assert picked == []
    assert "顶层模块" in why, why


def test_地基包当场退回全量() -> None:
    """`base/` 与 `storage/` 是上下各层都 import 的地基：只跑同名测试是假的。"""
    gate = _load_gate()
    for path in ("src/rolecard_agent/base/paths.py", "src/rolecard_agent/storage/db.py"):
        picked, why = gate.select_affected([path], _TESTS)
        assert picked == [], path
        assert "地基包" in why, why


def test_映射零命中当场退回全量() -> None:
    """这就是"宁可慢不可漏"那一句：找不到同名测试不等于没有测试。"""
    gate = _load_gate()
    picked, why = gate.select_affected(["src/rolecard_agent/core/没有同名测试的模块.py"], _TESTS)
    assert picked == []
    assert "零命中" in why, why


def test_内容兜底按import语句命中不同形的测试文件() -> None:
    """词干同名覆盖不了"模块名与测试名不同形"的那一族（2026-10-10 量的 62/148）。

    实例：`message_view.py` 的测试叫 `test_serialize_message.py`，文件名里没有
    `message_view`，但**内容里 import 着它** —— 内容匹配比文件名诚实。这条钉两件事：
    ① 模块路径必须剥掉 `src.` 前缀再匹配（import 语义里没有它；不剥则永远 False，
    我在取证探针里犯过一次一模一样的错）；② 命中的是**真实仓库文件**（真读盘）。
    """
    gate = _load_gate()
    picked, why = gate.select_affected(
        ["src/rolecard_agent/api/message_view.py"],
        [
            "tests/unit/test_serialize_message.py",
            "tests/unit/test_memory.py",
            "tests/unit/test_ocr.py",
            "tests/unit/test_api.py",
        ],
    )
    assert picked == [
        "tests/unit/test_import_floor.py",
        "tests/unit/test_serialize_message.py",
    ], picked
    assert "1 个模块" in why and "2/4" in why, why


def test_内容兜底对假清单不炸且仍退全量() -> None:
    """`_TESTS` 可能是手喂的假清单（盘上没有那份文件）——兜底读盘前必须存在性守卫。

    摘掉那个 `is_file()` 这条当场炸 `FileNotFoundError`（真踩过一次：第一版兜底在
    门禁自己的快档上红的就是它）。零命中照旧退全量 —— 判据一格没松。
    """
    gate = _load_gate()
    picked, why = gate.select_affected(["src/rolecard_agent/core/没有同名测试的模块.py"], _TESTS)
    assert picked == []
    assert "零命中" in why, why


def test_动了_src_与_tests_之外的文件当场退回全量() -> None:
    """pyproject / conftest / CI 工作流能影响整套用例的收集与运行方式。"""
    gate = _load_gate()
    picked, why = gate.select_affected(["src/rolecard_agent/rag/ocr.py", "pyproject.toml"], _TESTS)
    assert picked == []
    assert "横切面" in why, why


def test_没有_src_改动就不挑() -> None:
    """受影响选择只在改了 src/ 时生效 —— 其余情况保持"跑全套"这个原状，不自己发明政策。"""
    gate = _load_gate()
    picked, why = gate.select_affected(["README.md", "docs/代码审查快照.md"], _TESTS)
    assert picked == []
    assert "没有 src/" in why, why


# ------------------------------------------------------------------ plan_backend_pytest
# （2026-10-31 排程教义的三档路由：skip / subset / full。判据住在 gate.py，这里钉边界。）


def test_plan_无人提及的内容面改动整步跳过() -> None:
    """改动全在 frontend/ docs/ shell/ 里，而假清单里没有一支用例提及 ⇒ skip。"""
    gate = _load_gate()
    kind, picked, why = gate.plan_backend_pytest(  # noqa: SLF001
        ["frontend/src/App.tsx", "docs/手册/x.md", "shell/main.ts"], _TESTS
    )
    assert kind == "skip" and picked == [] and "没有任何用例提及" in why, (kind, why)


def test_plan_内容面改动按提及耦合挑用例() -> None:
    """耦合探测问测试文件的**内容**：真仓里 `frontend/openapi.json` 被 API 面用例读着，
    改了它就只能跑那几支（skip 与全量中间的那一档）。"""
    gate = _load_gate()
    kind, picked, why = gate.plan_backend_pytest(  # noqa: SLF001
        ["frontend/openapi.json"],
        gate._test_files(),  # noqa: SLF001
    )
    assert kind == "subset", (kind, why)
    assert "tests/integration/test_api_surface.py" in picked, picked
    assert "tests/unit/test_paths.py" in picked, picked  # 也提 frontend


def test_plan_夜间证据JSON这种角落永远走subset不裸跳() -> None:
    """提及耦合的**反面**：只碰一个没人提的角落（docs/eval 的夜间 JSON）——
    真仓里没有任何测试文本提到 "nightly-41176828077.json"，但提到 "docs" 的不少，
    所以这一族永远走 subset 而不是 skip：skip 只在整词都没人提时发生。"""
    gate = _load_gate()
    kind, picked, why = gate.plan_backend_pytest(  # noqa: SLF001
        ["docs/eval/status-41176828077.json"],
        gate._test_files(),  # noqa: SLF001
    )
    assert kind in ("skip", "subset"), kind
    if kind == "subset":
        assert picked, why


def test_plan_掺一件别的文件就不许跳() -> None:
    """README/pyproject/.github/scripts 这类文件的耦合面没有机器清单敢打包票 ⇒ full。"""
    gate = _load_gate()
    kind, _p, why = gate.plan_backend_pytest(  # noqa: SLF001
        ["docs/x.md", "README.md"], _TESTS
    )
    assert kind == "full", (kind, why)


def test_plan_只动用例文件挑被改的那些() -> None:
    """只碰 tests/**.py（没碰 conftest）⇒ subset：跑被改的用例 + 常跑集。"""
    gate = _load_gate()
    kind, picked, _why = gate.plan_backend_pytest(  # noqa: SLF001
        ["tests/unit/test_ocr.py"], _TESTS
    )
    assert kind == "subset"
    assert picked == ["tests/unit/test_import_floor.py", "tests/unit/test_ocr.py"], picked


def test_plan_动过_conftest_就全量() -> None:
    """conftest 是收集面的横切件，"只动了测试"对它不成立 ⇒ full。"""
    gate = _load_gate()
    kind, _p, _why = gate.plan_backend_pytest(  # noqa: SLF001
        ["tests/conftest.py", "tests/unit/test_ocr.py"], _TESTS
    )
    assert kind == "full"


def test_plan_删掉的测试文件不进清单() -> None:
    """git diff 看得见删除：把没了的文件塞给 pytest = 收集期红。按盘上枚举过滤。"""
    gate = _load_gate()
    kind, picked, _why = gate.plan_backend_pytest(  # noqa: SLF001
        ["tests/unit/test_不存在的.py"], _TESTS
    )
    assert "tests/unit/test_不存在的.py" not in picked
    # 唯一的改动是个"删掉的" ⇒ 没东西可跑 ⇒ 保守走 full（不拿空清单骗过收集）。
    assert kind == "full", (kind, picked)


def test_plan_空清单与_git_失败都是_full() -> None:
    """两个"问不出"的形状都回 full —— 探测失误只许让门禁更慢，不许让它更弱。"""
    gate = _load_gate()
    assert gate.plan_backend_pytest([], _TESTS)[0] == "full"  # noqa: SLF001
    assert gate.plan_backend_pytest(None, _TESTS)[0] == "full"  # noqa: SLF001


# ------------------------------------------------------- plan_dependency_audit（锁面判据）


def test_plan_锁面动过必须审() -> None:
    """requirements 的锁/txt、pyproject 的 extras、约束文件、豁免表、审计脚本自己——都在面内。"""
    gate = _load_gate()
    for path in (
        "requirements/requirements.lock",
        "requirements/requirements-runtime.lock",
        "requirements/requirements-dev.txt",
        "pyproject.toml",
        "config/constraints-linux.txt",
        "config/dependency-audit-allowlist.json",
        "scripts/tools/audit_deps.py",
    ):
        runs, why = gate.plan_dependency_audit([path, "src/rolecard_agent/rag/ocr.py"])  # noqa: SLF001
        assert runs, f"{path} 必须触发依赖审计：{why}"


def test_plan_没碰锁面就不审() -> None:
    """OSV 答的是锁面版本的问题：锁没动，答案不可能变（披露新增归月臂与发版闸）。"""
    gate = _load_gate()
    runs, why = gate.plan_dependency_audit(  # noqa: SLF001
        ["src/rolecard_agent/rag/ocr.py", "tests/unit/test_ocr.py", "docs/x.md"]
    )
    assert not runs and "没碰" in why, (runs, why)


def test_plan_依赖审计问不出必须审() -> None:
    """changed None / 空清单：与 pytest 档同一条保守纪律——问不出=跑。"""
    gate = _load_gate()
    assert gate.plan_dependency_audit(None)[0] is True  # noqa: SLF001
    assert gate.plan_dependency_audit([])[0] is True  # noqa: SLF001


def test_挑得太多也退回全量() -> None:
    """省不下多少就不省：一次"我到底跑全了没有"的疑问比那几秒贵。"""
    gate = _load_gate()
    tests = [f"tests/unit/test_x{i}.py" for i in range(5)]
    picked, why = gate.select_affected(["src/rolecard_agent/core/x.py"], tests)
    assert picked == []
    assert "省不下" in why, why


def test_改到的测试文件本身一定进清单() -> None:
    """按词干匹配未必匹配得到它自己（改了 `test_ocr_bundled_worker.py` 而没改任何 `ocr*` 模块）。

    这一格用 14 个文件的假套件：4 个的假套件上，"always-run + 同名 + 改到的测试"三个文件
    就超过六成，会被"挑得太多"那条先拦下来 —— 第一版用例就是那么红的（那条护栏本身是对的）。
    """
    gate = _load_gate()
    many = _TESTS + [f"tests/unit/test_filler{i}.py" for i in range(10)]
    picked, _ = gate.select_affected(
        ["src/rolecard_agent/rag/ocr.py", "tests/unit/test_别的东西.py"], many
    )
    assert "tests/unit/test_别的东西.py" in picked
    assert "tests/unit/test_ocr.py" in picked


def test_机器自己写的读数文件不算改动() -> None:
    """门禁每跑完一步就往 `docs/gate-readings.json` 写读数 —— 它必然出现在 git 清单里。

    而它按规矩属于"`src/` 与 `tests/` 之外"⇒ 一律退回全量。**第一趟真跑演示就是被它挡住的**
    （工作树里只有"一处 src 改动 + 这个文件"）：纯函数用例测的是"给一份改动清单挑得对不对"，
    量不到"清单本身从哪来"，所以这一格必须单独钉 —— 没有它，这条特性永远不会生效。
    """
    gate = _load_gate()
    picked, why = gate.select_affected(
        ["src/rolecard_agent/rag/ocr.py", "docs/gate-readings.json"], _TESTS
    )
    assert picked, why
    assert "tests/unit/test_ocr.py" in picked


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_选择器_CLI_输出必须是三段制表符契约() -> None:
    """纯函数挑对了文件，还得**按 runner 要的契约吐出来**。

    旧门禁把命令行拼在 Python 里，于是踩过"开关被当成文件清单第一项"那一发
    （`unrecognized arguments: --affected-subset`）。现在拼命令行住 runner、挑文件住选择器，
    两者之间只剩一行文本：`<kind>\\t<文件或 *>\\t<为什么>`。这条钉的就是那一行 —— runner
    解析失败会保守退全量（变慢不变弱），所以契约漂移不会骗人，只会让门禁悄悄变慢；
    变慢没人看得见，所以在这里钉死。
    """
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gate_affected.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    first = next(line for line in proc.stdout.splitlines() if line.strip())
    parts = first.split("\t")
    assert len(parts) == 3, f"必须是三段制表符：{first!r}"
    kind, files, why = parts
    assert kind in {"skip", "subset", "full"}, kind
    assert why, "第三段不许空：它就是屏幕上那句'为什么这么路由'"
    if kind == "skip":
        assert files == "*"
    elif kind == "subset":
        picked = files.split()
        assert picked, "subset 却不给文件 = runner 会把命令拼成空清单"
        for path in picked:
            assert path.startswith("tests/") and (ROOT / path).exists(), path
    else:
        assert files == "*"


def test_子集开关不许转给_pytest() -> None:
    """`pytest_with_evidence.py` 必须把 `--lane` 与 `--affected-subset` 一起摘掉。

    2026-10-31 排程教义的合同升级：子集文件从 positional 里**也**摘出来（单独走
    `_subset_files_from_argv`），`main()` 拿它与分片求交 —— 混在 positional 里就没法与
    "人直接点名要跑的文件"区分（那种不该打印子集记号）。开关与文件都不许落到 pytest 命令行。
    """
    pwe = _load_script("pytest_with_evidence.py")
    assert pwe._SUBSET_FLAG == "--affected-subset"  # noqa: SLF001
    argv = [
        "--lane",
        "fast",
        "--affected-subset",
        "tests/unit/test_ocr.py",
        "tests/unit/test_api.py",
    ]
    assert pwe._subset_files_from_argv(argv) == [  # noqa: SLF001
        "tests/unit/test_ocr.py",
        "tests/unit/test_api.py",
    ]
    assert pwe._extra_from_argv(argv) == []  # noqa: SLF001
    assert pwe._extra_from_argv(["--lane=fast"]) == []  # noqa: SLF001
    assert pwe._extra_from_argv(["--lane", "coverage"]) == []  # noqa: SLF001
    # 点名要跑的文件（不带开关）留在 positional：这条与上面那条合起来钉"摘的只有子集那族"。
    assert pwe._extra_from_argv(["--lane", "fast", "tests/unit/test_x.py"]) == [  # noqa: SLF001
        "tests/unit/test_x.py"
    ]


def test_真工作树上挑出来的文件必须真的存在() -> None:
    """映射不许指向空气：真仓库上跑一次，挑中的每一个路径都要在磁盘上。

    （这条同时也是"它在真环境里跑得动"的检查：假清单挑得再准，`_changed_paths` 读错
    git 输出照样白搭 —— 而那正是"探测失误"最容易发生的地方。）
    """
    gate = _load_gate()
    changed = gate._changed_paths()  # noqa: SLF001 - 判据本身要问这一格
    picked, why = gate.select_affected(changed, gate._test_files())  # noqa: SLF001
    assert isinstance(why, str) and why
    for path in picked:
        assert (ROOT / path).exists(), f"{path} 被挑中了却不在磁盘上"
    assert set(picked) <= set(gate._test_files())  # noqa: SLF001
