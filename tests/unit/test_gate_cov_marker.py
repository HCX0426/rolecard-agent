"""覆盖率该不该重跑：marker 记的是**输入面的内容指纹**，不是某个提交号。

归属：被测的是 `dev-skills/scripts/gate.py` 的 runner，本文件只在项目的 manifest 与夹具上跑它。
runner 本体的单测在 dev-skills 的 `tests/`
（超时、看门狗、临时目录重定向、读数分槽都在那边）；这里只留
「本项目的清单会不会让它误判」这类用例。

这条防的是「覆盖率那条线假绿」：判据问的是「自上次覆盖率实跑以来，覆盖率的输入面有没有
变」，答错的两个方向代价不对称 —— 多跑一趟是几分钟，少跑一趟是安全网消失。

判据换过一次实现（迁移到声明式门禁时），从"git 探 HEAD + 工作树"换成"对输入面算内容
hash"，两次的**不变式**完全相同，所以这里的用例照着不变式写、不照着实现写：

  * 输入面 = `src/` + `tests/` + `pyproject.toml`（数据是三者共同产出的）；
  * 未提交、未跟踪、已暂存的改动一律算"变了"（git 那一族看不见未跟踪文件，内容 hash
    天生看得见 —— 这正是换实现的理由）；
  * 干净且内容没变 ⇒ 跳过（省时间的那一半不能丢）；
  * marker 缺失 / 读不出 / 算不出指纹 ⇒ **保守跑**，绝不静默当成"没改动"。

旧实现在 git 上有两个现形过的盲区（中文路径被 `core.quotepath` 转义成八进制、
stdout 在 GBK 控制台被截断），内容 hash 这条路整个绕开它们 —— 用例里保留"改了什么就
重跑什么"的语义断言，不再保留那两条只能靠 CI 复现的形状。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tests.unit.conftest import skip_without_gate

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev-skills" / "scripts" / "gate.py"
pytestmark = skip_without_gate


def _load():
    # 按文件路径加载：pytest 的 pythonpath 只有 src，脚本目录不在上面
    # （与 test_scratch_db 同一个方式）。
    spec = importlib.util.spec_from_file_location("gate_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load() if SCRIPT.is_file() else None


def _cfg(**over: object) -> dict:
    """清单里声明的输入面（与 `gate-manifest.json` 的 `coverage_inputs` 同形）。"""
    cfg = {"prefixes": ["src/", "tests/"], "files": ["pyproject.toml"]}
    cfg.update(over)
    return cfg


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """一个最小输入面：src 一个文件、tests 一个文件、pyproject 一份。"""
    root = tmp_path / "repo"
    for rel, body in (
        ("src/app.py", "VALUE = 1\n"),
        ("tests/test_app.py", "def test_x():\n    assert True\n"),
        ("pyproject.toml", "[tool.coverage.report]\nfail_under = 90\n"),
        ("README.md", "docs\n"),
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def _marker(root: Path) -> Path:
    return root / "build" / ".cov-last-sha"


def _record(root: Path) -> None:
    """把"这一趟实跑过"记下来 —— 就是 runner 在覆盖率步绿了之后做的那件事。"""
    unchanged, current = gate._coverage_unchanged(root, _cfg(), _marker(root))  # noqa: SLF001
    assert unchanged is False, "首次（无 marker）必须判成「要跑」"
    assert current is not None
    gate._write_coverage_marker(_marker(root), current)  # noqa: SLF001


def _unchanged(root: Path) -> bool:
    unchanged, _ = gate._coverage_unchanged(root, _cfg(), _marker(root))  # noqa: SLF001
    return unchanged


def test_clean_inputs_at_the_same_fingerprint_still_skip(repo: Path) -> None:
    """省时间那一半还得保住：实跑过一次、什么都没动 ⇒ 跳过（否则每次全量都白跑一趟）。"""
    _record(repo)
    assert _unchanged(repo) is True


def test_dirty_src_forces_a_rerun(repo: Path) -> None:
    """**这条就是缺陷本尊**（`R28-27`）：实跑过之后改了 src 却没提交 ⇒ 必须重跑。"""
    _record(repo)
    (repo / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    assert _unchanged(repo) is False, "未提交的 src 改动被判成「没变化」，那一趟覆盖率是假绿"


def test_untracked_new_file_in_src_counts(repo: Path) -> None:
    """未跟踪的新文件也算：`git diff` 那一族看不见它（与 dist 同步那条同一个盲区）。"""
    _record(repo)
    (repo / "src" / "brand_new.py").write_text("NEW = 1\n", encoding="utf-8")
    assert _unchanged(repo) is False, "净增一个 src 新文件而覆盖率不重跑"


def test_docs_only_change_still_skips(repo: Path) -> None:
    """只改 docs 同样跳过：判据是输入面，不是「文件动没动」。"""
    _record(repo)
    (repo / "README.md").write_text("docs only\n", encoding="utf-8")
    assert _unchanged(repo) is True


def test_test_only_change_forces_a_rerun(repo: Path) -> None:
    """只改 tests/ 也必须重跑 —— 2026-11-04 现测补的洞（当时**红**）。

    现形方式不是"少跑一趟"，是全量门禁**红在一件已经修好的事上**：给一行降级代码补了用例，
    覆盖率那步却因"src 没变"被跳过，下一步的改动行覆盖率拿**上一趟**的 `.coverage` 判它
    仍未覆盖 —— 报"去补用例"，而用例已经在那儿了。

    方向上更该警惕的是**假绿**：把某个覆盖某行的用例删掉、src 不动，旧数据会说"已覆盖"，
    改动行覆盖率就静默放行。
    """
    _record(repo)
    (repo / "tests" / "test_app.py").write_text(
        "def test_x():\n    assert True\n\n\ndef test_y():\n    assert True\n", encoding="utf-8"
    )
    assert _unchanged(repo) is False, "只改了 tests/ 就跳过覆盖率 ⇒ 下一步拿旧数据判新用例"


def test_pyproject_counts_because_it_declares_the_measurement(repo: Path) -> None:
    """`pyproject.toml` 在输入面里：覆盖率口径（omit / fail_under / 并行开关）声明在那儿，
    口径一动，上一趟的数据就不再是同一件事的量。"""
    _record(repo)
    (repo / "pyproject.toml").write_text(
        "[tool.coverage.report]\nfail_under = 95\n", encoding="utf-8"
    )
    assert _unchanged(repo) is False


def test_missing_marker_is_conservative(repo: Path) -> None:
    """没有 marker（首次 / CI / 清过 build/）一律跑。"""
    assert not _marker(repo).exists()
    unchanged, current = gate._coverage_unchanged(repo, _cfg(), _marker(repo))  # noqa: SLF001
    assert unchanged is False
    assert current is not None, "算得出指纹却丢了它，调用方就没法在绿了之后记账"


def test_garbage_marker_is_conservative(repo: Path) -> None:
    """marker 里是别的东西（换实现时残留、被手工改过）⇒ 不匹配 ⇒ 跑。"""
    _marker(repo).parent.mkdir(parents=True, exist_ok=True)
    _marker(repo).write_text("deadbeef", encoding="utf-8")
    assert _unchanged(repo) is False


def test_undetectable_inputs_are_conservative(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """算指纹时 IO 出错 = 不确定 = 跑，绝不静默当成「没改动」（fail-safe 那条纪律）。"""
    _record(repo)

    def _boom(*_a: object, **_k: object) -> None:
        raise OSError("disk on fire")

    monkeypatch.setattr(Path, "read_bytes", _boom)
    unchanged, current = gate._coverage_unchanged(repo, _cfg(), _marker(repo))  # noqa: SLF001
    assert unchanged is False
    assert current is None, "算不出来时不许把半份指纹交给调用方去记账"


def test_empty_input_surface_is_still_a_fingerprint(repo: Path) -> None:
    """输入面为空（前缀写错、目录被删）也照样算出指纹 —— 它不是"算不出来"。

    区分这两件事很重要：空指纹 = "这些地方现在什么都没有"，比"不确定"更强；
    真不确定（IO 错）才返回 None。混成一个会让"目录被删"变成永久重跑。
    """
    _record(repo)
    assert gate._coverage_inputs_hash(repo, {"prefixes": [], "files": []}) is not None  # noqa: SLF001
