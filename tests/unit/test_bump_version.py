"""版本单源改号工具（`scripts/tools/bump_version.py`）的行为。

它是一件**会改真文件**的工具，所以判据放在"改完之后四处是不是同一个号、CHANGELOG 有没有
多出正确的一节"上，而不是看它打印了什么。仓库根可注入（`main(root=…)`），于是整条命令能在
一个 tmp 假仓库里跑完 —— 只能在真仓库上跑的写入路径没法测。
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import shutil
import sys

import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "tools" / "bump_version.py"
_spec = importlib.util.spec_from_file_location("bump_version_under_test", str(_SCRIPT))
assert _spec and _spec.loader
bv = importlib.util.module_from_spec(_spec)
sys.modules["bump_version_under_test"] = bv
_spec.loader.exec_module(bv)

_CHANGELOG = """# 变更史

## [Unreleased]

## [0.3.0] - 2026-01-01

### 新增
- 旧的一节
"""

#: 向量表的**真实排版**：条目一行一条，最后一条没有尾逗号。照抄成 `json.dumps(indent=2)`
#: 的话，夹具与真文件不是一个形状 —— 而"登记只多一行"这条判据恰恰只在真排版下成立。
_VECTORS_TEXT = """{
  "_why": [
    "安装包名的解析口径，仓库里有**两份实现**……",
    "同一天还量出第二处分叉：0.5.1-beta.1"
  ],
  "vectors": [
    { "name": "rolecard-agent-0.3.0-x64.exe", "version": "0.3.0", "arch": "x64" },
    { "name": "rolecard-agent-0.5.1-beta.1-x64.exe", "version": "0.5.1-beta.1", "arch": "x64" },
    { "name": "rolecard-agent-0.4.2.exe", "version": null }
  ]
}
"""

_VECTORS = json.loads(_VECTORS_TEXT)


def _fake_repo(root: pathlib.Path, version: str = "0.3.0") -> pathlib.Path:
    """最小可判的假仓库：四处声明 + 一份 CHANGELOG + 产物名向量表（带真的 `core/artifacts.py`）。

    向量登记那条路径 import 的是 `core/artifacts.py`（名字的式子只许有一处），所以假仓库里
    得有一份真的源码 —— 复制而不是照抄，照抄出来的式子就不再是"同一个事实"了。
    """
    (root / "src/rolecard_agent/api").mkdir(parents=True)
    (root / "src/rolecard_agent/core").mkdir(parents=True)
    shutil.copy(
        _SCRIPT.parents[2] / "src/rolecard_agent/core/artifacts.py",
        root / "src/rolecard_agent/core",
    )
    (root / "src/rolecard_agent/__init__.py").write_text("", encoding="utf-8")
    (root / "src/rolecard_agent/core/__init__.py").write_text("", encoding="utf-8")
    (root / "shell").mkdir(parents=True)
    (root / "frontend").mkdir(parents=True)
    (root / "config").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "rolecard-agent"\nversion = "{version}"\n', encoding="utf-8"
    )
    (root / "src/rolecard_agent/api/main.py").write_text(
        f'API_VERSION = "{version}"\napp = FastAPI(version=API_VERSION)\n', encoding="utf-8"
    )
    (root / "shell/package.json").write_text(
        f'{{\n  "name": "rolecard-shell",\n  "version": "{version}",\n  "main": "main.js"\n}}\n',
        encoding="utf-8",
    )
    (root / "frontend/package.json").write_text(
        f'{{\n  "name": "rolecard-frontend",\n  "version": "{version}",\n  "type": "module"\n}}\n',
        encoding="utf-8",
    )
    (root / "CHANGELOG.md").write_text(_CHANGELOG, encoding="utf-8")
    (root / bv.VECTORS).write_text(_VECTORS_TEXT, encoding="utf-8")
    return root


def test_一条命令把四处声明一起改掉(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    result = bv.bump(repo, "0.4.0", date="2026-10-07", sections={"新增": ["feat: 新东西"]})
    assert sorted(result["changed"]) == sorted(
        [
            "pyproject.toml",
            "src/rolecard_agent/api/main.py",
            "shell/package.json",
            "frontend/package.json",
            "CHANGELOG.md",
            bv.VECTORS,
        ]
    )
    assert set(bv.collect(repo).values()) == {"0.4.0"}, "四处必须都跟着走"
    # 派生处只动那个号，周围一个字符都不许碰（json 里还有别的键、py 里还有别的行）。
    assert '"main": "main.js"' in (repo / "shell/package.json").read_text(encoding="utf-8")
    assert "app = FastAPI(version=API_VERSION)" in (
        repo / "src/rolecard_agent/api/main.py"
    ).read_text(encoding="utf-8")


def test_本次产物名被登记进向量表(tmp_path: pathlib.Path) -> None:
    """向量表里那条"现网产物名必须在表里"的断言，从前靠发布者手补 —— 忘了补等于判据没走到。"""
    repo = _fake_repo(tmp_path)
    bv.bump(repo, "0.4.0", date="2026-10-07", sections={"新增": ["feat: 一"]})
    table = json.loads((repo / bv.VECTORS).read_text(encoding="utf-8"))
    names = [v["name"] for v in table["vectors"]]
    assert "rolecard-agent-0.4.0-x64.exe" in names
    entry = next(v for v in table["vectors"] if v["name"] == "rolecard-agent-0.4.0-x64.exe")
    assert (entry["version"], entry["arch"]) == ("0.4.0", "x64")
    # 原条目一条不许丢，说明段也不许被碰 —— `_why` 里本来就有与条目同形的字符串
    assert len(names) == len(_VECTORS["vectors"]) + 1
    assert table["_why"] == _VECTORS["_why"]
    assert names[: len(_VECTORS["vectors"])] == [v["name"] for v in _VECTORS["vectors"]]


def test_向量登记是幂等的(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    bv.bump(repo, "0.4.0", date="2026-10-07", sections={"新增": ["feat: 一"]})
    assert bv.register_vector(repo, "0.4.0") is False, "第二次不许再塞一行"
    table = json.loads((repo / bv.VECTORS).read_text(encoding="utf-8"))
    assert [v["name"] for v in table["vectors"]].count("rolecard-agent-0.4.0-x64.exe") == 1


def test_dry_run_不落盘(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    before = (repo / bv.VECTORS).read_text(encoding="utf-8")
    result = bv.bump(repo, "0.4.0", date="2026-10-07", sections={}, dry_run=True)
    assert result["vector_added"] is True, "预演也要报出'这次会加一行'"
    assert (repo / bv.VECTORS).read_text(encoding="utf-8") == before


def test_向量登记只多一行_不重排整张表(tmp_path: pathlib.Path) -> None:
    """登记一个新版本只该多一行，不该把整张表重排。

    从前的写法是整表 `json.loads` + `json.dumps(indent=2)`：一跑就把每条单行条目压成
    六行展开式。2026-12-27 实测 `0.7.6` 那次 `config/artifact-name-vectors.json` 变了
    131 行，全是排版 —— 表是给人读的，条目一行一条正是它的样子。
    """
    repo = _fake_repo(tmp_path)
    path = repo / bv.VECTORS
    before = path.read_text(encoding="utf-8")
    assert bv.register_vector(repo, "0.4.0") is True
    after = path.read_text(encoding="utf-8")

    before_lines = before.splitlines()
    after_lines = after.splitlines()
    assert len(after_lines) == len(before_lines) + 1, "只该多一行"
    # 除"数组最后一条"（它要补尾逗号）与收尾两行外，原有每一行逐字还在、顺序也没变
    keep = len(before_lines) - 3
    assert after_lines[:keep] == before_lines[:keep], "原有条目被重排了"
    assert after_lines[keep] == before_lines[keep] + ",", "原最后一条应补上尾逗号"
    # 新条目紧接在原最后一条之后（不带尾逗号 —— 它成了新的末尾）
    assert after_lines[keep + 1].strip() == (
        '{ "name": "rolecard-agent-0.4.0-x64.exe", "version": "0.4.0", "arch": "x64" }'
    )
    assert after_lines[-2].strip() == "]"
    assert after_lines[-1].strip() == "}"
    # 说明段一个字符都不许动
    assert json.loads(after)["_why"] == json.loads(before)["_why"]


def test_向量表不在就当场报错而不是跳过(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    (repo / bv.VECTORS).unlink()
    with pytest.raises(bv.VersionPlaceMissing):
        bv.register_vector(repo, "0.4.0")


def test_新节插在_Unreleased_之后且在旧节之前(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    bv.bump(repo, "0.4.0", date="2026-10-07", sections={"修复": ["fix: 修好了"]})
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert bv.release_versions(text) == ["Unreleased", "0.4.0", "0.3.0"], "最新版在最上面"
    assert "## [0.4.0] - 2026-10-07" in text
    assert "### 修复\n- fix: 修好了" in text


def test_重复跑同一个号是幂等的(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    bv.bump(repo, "0.4.0", date="2026-10-07", sections={"新增": ["feat: 一"]})
    again = bv.bump(repo, "0.4.0", date="2026-10-07", sections={"新增": ["feat: 二"]})
    assert again["already"] is True and again["changed"] == []
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert text.count("## [0.4.0]") == 1, "第二次不许再插一节"


def test_人工编辑过的节不被机械草稿覆盖(tmp_path: pathlib.Path) -> None:
    """发布者会把草稿改写成给使用者看的话 —— 再跑一次命令不许把那些话抹掉。"""
    repo = _fake_repo(tmp_path)
    hand = _CHANGELOG.replace(
        "## [Unreleased]", "## [Unreleased]\n\n## [0.4.0] - 2026-10-07\n\n- 人写的一句话"
    )
    (repo / "CHANGELOG.md").write_text(hand, encoding="utf-8")
    bv.bump(repo, "0.4.0", date="2026-10-07", sections={"新增": ["feat: 机械的"]})
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "人写的一句话" in text and "机械的" not in text


def test_读不到声明就当场报错而不是跳过(tmp_path: pathlib.Path) -> None:
    """静默跳过是这族缺陷的老形状：少读一处，两边都是 None 反而更绿。"""
    repo = _fake_repo(tmp_path)
    (repo / "shell/package.json").write_text('{\n  "name": "rolecard-shell"\n}\n', encoding="utf-8")
    with pytest.raises(bv.VersionPlaceMissing):
        bv.collect(repo)


def test_不是_x_y_z_的号当场拒绝(tmp_path: pathlib.Path) -> None:
    repo = _fake_repo(tmp_path)
    with pytest.raises(ValueError):
        bv.bump(repo, "v0.4", sections={})


def test_归类只认四个约定式前缀() -> None:
    assert bv.classify("feat(形态): 能力矩阵") == "新增"
    assert bv.classify("fix: 修好了") == "修复"
    assert bv.classify("perf(db): 快了一点") == "变更"
    assert bv.classify("refactor: 拆开了") == "变更"
    # 改动者的杂事不进发布说明 —— 但会被计数（下一条用例）。
    assert bv.classify("chore(读数收尾): 刷数") is None
    assert bv.classify("docs(账本): 收账") is None
    assert bv.classify("没有前缀的一句话") is None


def test_未列入的提交会被计数(tmp_path: pathlib.Path) -> None:
    block = bv.render_section("0.4.0", "2026-10-07", {"新增": ["feat: 一"]}, skipped=7)
    assert "另有 7 条" in block, "不列入不等于假装那段历史没有变化"


def test_草稿在真仓库上跑得动() -> None:
    """真仓库上取一次草稿：判据是它不抛、结构对 —— 起点那一格（tag / 上次改 CHANGELOG）
    正是最容易在真环境里算错的地方（假仓库里没有 git）。"""
    root = _SCRIPT.parents[2]
    sections, skipped = bv.draft_sections(root, bv.draft_anchor(root))
    assert isinstance(sections, dict) and isinstance(skipped, int)
    assert all(isinstance(items, list) for items in sections.values())
    assert set(sections) <= set(bv._SECTIONS)  # noqa: SLF001 - 判据本身就要问那张表


def test_预发布号收进门槛_p10beta(tmp_path: pathlib.Path) -> None:
    """P10④ 的前置：beta feed 要真 prerelease tag，改号命令必须吃得下连字符段。"""
    repo = _fake_repo(tmp_path)
    bv.bump(repo, "0.5.1-beta.1", date="2026-10-28", sections={"新增": ["feat: 灰度"]})
    assert set(bv.collect(repo).values()) == {"0.5.1-beta.1"}, "四处同一个字面串"
    text = bv.changelog_path(repo).read_text(encoding="utf-8")
    assert "## [0.5.1-beta.1] - 2026-10-28" in text
    with pytest.raises(ValueError):
        bv.bump(repo, "0.5.1 beta.1", sections={})
    with pytest.raises(ValueError):
        bv.bump(repo, "0.5.1-", sections={})
