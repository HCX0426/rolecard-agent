"""版本单源 + 一键改号 + CHANGELOG 草稿（2026-10-04 审查快照「版本四处手抄」那一格）。

**单源是 `pyproject.toml` 的 `version`**，另外三处是派生：`api/main.py` 的 `API_VERSION`、
`shell/package.json`、`frontend/package.json`。派生的意思是"只许从这里来" —— 从前四处各写
一遍、靠 `version parity` 那条尺子事后对齐；尺子能抓住漂，但抓不住"改的时候漏了一处"
这件事本身，0.3.0 就是这么过来的。

为什么仍要一个脚本而不是"运行时读包元数据"：`importlib.metadata.version()` 读的是**安装时**
的元数据，改完 `pyproject` 不重装就还是旧号 —— 那等于把"漂"从四个文件搬进解释器缓存里，
门禁只会更难判。两份 `package.json` 更没法运行时派生（npm 与 electron-builder 直接读文件）。
所以这里选的是**机械写入 + 尺子事后核对**：写入路径只有一条命令，核对路径还是那条尺子。

CHANGELOG 是**机械草稿 + 人工编辑**：从提交信息按约定式前缀归类（feat→新增、fix→修复、
perf/refactor→变更，其余前缀不进草稿但计数），起点是 `CHANGELOG.md` 上一次被改动的提交
（没有 tag 时），所以"这一版改了什么"不用人去翻 `git log`。草稿是给发布者省事的，
**不是**给使用者看的成品 —— 提交信息写给改动者，发布说明写给用的人。

还有一处是**产物的名字**：`config/artifact-name-vectors.json`。它是 Python 与 TS 两份解析
实现（`core/artifacts.py` 与 `shell/main/updateCacheCleanup.ts`）唯一的共同判据，其中一条
断言是"现网产物名必须在表里"。那条尺子 0.7.5 之前一直是发布者手工补行维持绿的 ——
手工补意味着"忘了补"等于"这条判据在本次版本上没被走到"，而它仍然是绿的。现在这一行由
本命令一起写（名字用 `artifacts.artifact_name()` 拼，与 `electron-builder.yml` 同一条式子）。

用法：

    python scripts/tools/bump_version.py --check        # 四处是不是同一个号（只读）
    python scripts/tools/bump_version.py 0.4.0          # 改号 + 插一节 CHANGELOG 草稿
    python scripts/tools/bump_version.py 0.5.1-rc.1    # 预发布号（仅版本格式；beta 发布通道已退役）
    python scripts/tools/bump_version.py 0.4.0 --dry-run

写完请跑 `scripts/check_consistency.py`（`version parity` 与 `changelog` 两条尺子都在那里）。
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: 产物名向量表（相对仓库根）。改号时顺带登记本次安装包名，见模块 docstring。
VECTORS = "config/artifact-name-vectors.json"

#: Keep a Changelog 的六节（顺序即渲染顺序）；草稿只用得上其中三节。
_SECTIONS = ("新增", "变更", "弃用", "移除", "修复", "安全")

#: 约定式提交前缀 → Keep a Changelog 的节。**刻意只映射这四个**：`docs`/`chore`/`ci`/`test`
#: 是改动者的杂事，不是使用者看得见的变化 —— 把它们倒进发布说明，等于让读者在噪音里找变化。
#: （它们不进草稿，但会被计数并在结尾报一句"另有 N 条未列入"，免得读者以为历史只有这些。）
_SECTION_OF_PREFIX = {
    "feat": "新增",
    "fix": "修复",
    "perf": "变更",
    "refactor": "变更",
}

_PREFIX_RE = re.compile(r"^([a-z]+)(?:\([^)]*\))?!?:")

_CHANGELOG = "CHANGELOG.md"
_RELEASE_RE = re.compile(r"(?m)^## \[([^\]]+)\]")

CHANGELOG_HEADER = """# 变更史

本文件按 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 组织，版本号遵循
[语义化版本](https://semver.org/lang/zh-CN/)。

> **它是机械草稿加人工编辑的产物**：`scripts/tools/bump_version.py` 从提交信息按约定式前缀
> 生成一节草稿，发布前由人改写成给使用者看的话 —— 提交信息是写给改动者的，不是给用的人看的。
> 版本号的**唯一出处是 `pyproject.toml`**（另外三处由那条命令派生），四处一致性由
> `scripts/check_consistency.py` 的 `version parity` 与 `changelog` 两条尺子把着。

## [Unreleased]
"""


class VersionPlaceMissing(RuntimeError):
    """某一处的版本声明读不到 —— 不跳过、不猜，当场报出来。

    静默跳过是这族缺陷的老形状：少读一处，`None` 与 `None` 相等，尺子反而更绿。
    """


@dataclass(frozen=True)
class Place:
    """一处版本声明：文件 + 定位它那个号的正则（**第 1 个捕获组必须是号本身**）。"""

    path: str
    pattern: re.Pattern[str]
    what: str

    def read(self, root: Path) -> str:
        text = (root / self.path).read_text(encoding="utf-8")
        found = self.pattern.search(text)
        if found is None:
            raise VersionPlaceMissing(f"{self.path} 里找不到版本声明（{self.what}）")
        return found.group(1)

    def rewrite(self, root: Path, new: str) -> bool:
        """把这处的号改成 `new`；返回是否真的改了（幂等：已经是它就是 False）。"""
        path = root / self.path
        text = path.read_text(encoding="utf-8")
        found = self.pattern.search(text)
        if found is None:
            raise VersionPlaceMissing(f"{self.path} 里找不到版本声明（{self.what}）")
        if found.group(1) == new:
            return False
        start, end = found.span(1)
        path.write_text(text[:start] + new + text[end:], encoding="utf-8", newline="")
        return True


#: 四处声明。顺序即打印顺序；第一处是**源**，其余是派生。
PLACES: tuple[Place, ...] = (
    Place("pyproject.toml", re.compile(r'(?m)^version = "([^"]+)"'), "单源"),
    Place(
        "src/rolecard_agent/api/main.py",
        re.compile(r'(?m)^API_VERSION = "([^"]+)"'),
        "/api/health 与 OpenAPI 读的那个号",
    ),
    Place("shell/package.json", re.compile(r'(?m)^\s*"version":\s*"([^"]+)"'), "桌面壳/安装包名"),
    Place("frontend/package.json", re.compile(r'(?m)^\s*"version":\s*"([^"]+)"'), "前端包"),
)


def collect(root: Path) -> dict[str, str]:
    """四处现在各是什么号（读不到就抛，不返回半份）。"""
    return {place.path: place.read(root) for place in PLACES}


def drifted(places: dict[str, str]) -> bool:
    return len(set(places.values())) > 1


def classify(subject: str) -> str | None:
    """一条提交信息落到哪一节；不属于这四类前缀（或没有前缀）→ None。"""
    found = _PREFIX_RE.match(subject.strip())
    return _SECTION_OF_PREFIX.get(found.group(1)) if found else None


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else ""


def draft_anchor(root: Path) -> str | None:
    """草稿的起点：最近的 tag；没有 tag 就退回"`CHANGELOG.md` 上一次被改动的那笔提交"。

    为什么退回这一格而不是"仓库第一次提交"：本仓起步时没有 tag，若一路回溯到 847 条提交，
    草稿会把整部历史倒进一节里，读者等于没有变更史。上一次改 CHANGELOG 的地方正是上一版
    的分界点，所以它就是"这一版改了什么"的天然起点（也正因为如此，这条命令**必须**
    与 `CHANGELOG.md` 同笔提交，否则起点会落在自己身上）。
    """
    tag = _git(root, "describe", "--tags", "--abbrev=0").strip()
    if tag:
        return tag
    sha = _git(root, "log", "-1", "--format=%H", "--", _CHANGELOG).strip()
    return sha or None


def draft_sections(root: Path, since: str | None) -> tuple[dict[str, list[str]], int]:
    """从提交信息归类出一节草稿；返回（分节条目，未列入的提交数）。"""
    rev = f"{since}..HEAD" if since else "HEAD"
    subjects = [line for line in _git(root, "log", rev, "--pretty=format:%s").splitlines() if line]
    sections: dict[str, list[str]] = {}
    skipped = 0
    for subject in subjects:
        section = classify(subject)
        if section is None:
            skipped += 1
            continue
        sections.setdefault(section, []).append(subject)
    return sections, skipped


def render_section(
    version: str, date: str, sections: dict[str, list[str]], skipped: int = 0
) -> str:
    lines = [f"## [{version}] - {date}"]
    for name in _SECTIONS:
        items = sections.get(name) or []
        if not items:
            continue
        lines.append(f"### {name}")
        lines.extend(f"- {item}" for item in items)
    if len(lines) == 1:
        lines.append("- （没有从提交信息里归类出条目 —— 发布前手写这一节）")
    if skipped:
        lines.append(f"\n<!-- 草稿：另有 {skipped} 条 docs/chore/ci/test 类提交未列入 -->")
    return "\n".join(lines) + "\n"


def release_versions(text: str) -> list[str]:
    return _RELEASE_RE.findall(text)


def insert_section(text: str, version: str, block: str) -> str:
    """把新版本那一节插在 `## [Unreleased]` 之后（最新版在最上面）。

    已经有这个号的节就**原样不动**：那一节可能已经被人改写成给使用者看的话了，
    机械覆盖等于把人工编辑抹掉（幂等的那一半比"能重复跑"更重要）。
    """
    if version in release_versions(text):
        return text
    marker = "## [Unreleased]"
    at = text.find(marker)
    if at < 0:
        raise VersionPlaceMissing(f"{_CHANGELOG} 里没有 `{marker}` 那一节，不知道新版插哪")
    end = text.find("\n", at)
    head, tail = text[: end + 1], text[end + 1 :]
    return f"{head}\n{block}{tail}"


def changelog_path(root: Path) -> Path:
    return root / _CHANGELOG


def _artifacts_module(root: Path) -> Any:
    """按 `root` 解析出的源码树导入 `core.artifacts` —— 安装包名不许在这份脚本里再写一遍式子。

    第二份式子就是这条链上的老病：名字的形状一旦有两处写法，改一处漏一处等于有一侧静默失效。
    这里刻意 import 而不是照抄 f-string；`root` 可注入，所以假仓库里同样能测。
    """
    src = str(root / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from rolecard_agent.core import artifacts  # noqa: PLC0415 - 路径按注入的 root 现拼

    return artifacts


def register_vector(root: Path, version: str, *, dry_run: bool = False) -> bool:
    """把本次的安装包名登记进向量表；返回是否真的加了（幂等：已在表里就 False）。

    **读表是为了判重与校验，写盘是往 `vectors` 数组末尾插一行** —— 不是整表重排。
    整表 `json.dumps` 会把每条压成六行的展开式，一跑就 diff 一百多行（2026-12-27 实测
    `0.7.6` 那次 `config/artifact-name-vectors.json` 变了 131 行，全是排版）；这张表是
    给人读的，条目一行一条正是它的样子。

    为什么不做**全文**文本替换：`_why` 那几段说明里本来就有「0.5.1-beta.1」这类
    **与条目同形**的字符串，按文本找锚点迟早会插到说明里去 —— 那不会红，只会让说明被
    悄悄改坏。所以插点只认 `"vectors": [` 之后那一串、最后一个 `}` 的位置，用
    `json` 解析出来的条目数对账：插入前后解析结果必须正好多一条。

    表不在就抛：静默跳过等于"这次版本的判据又没被走到"，而它仍然是绿的 —— 正是要防的形状。
    """
    import json

    path = root / VECTORS
    if not path.exists():
        raise VersionPlaceMissing(f"产物名向量表不见了：{VECTORS}")
    table = json.loads(path.read_text(encoding="utf-8"))
    vectors = table.get("vectors")
    if not isinstance(vectors, list) or not vectors:
        raise VersionPlaceMissing(f"{VECTORS} 里没有 vectors 那一串条目")

    artifacts = _artifacts_module(root)
    name = artifacts.artifact_name(version)
    parsed = artifacts.parse_artifact_name(name)
    if parsed is None:
        # 拼出来的名字自己都读不出 ⇒ 登进去只会让"两侧同口径"这条判据失去意义
        raise VersionPlaceMissing(f"拼出的产物名 {name} 解析不回来 —— 式子与向量表形状对不上")
    if any(entry.get("name") == name for entry in vectors):
        return False
    if dry_run:
        return True

    text = path.read_text(encoding="utf-8")
    new_line = f'    {{ "name": "{name}", "version": "{parsed[0]}", "arch": "{parsed[1]}" }}'
    updated = _insert_vector_line(text, new_line, expected_count=len(vectors) + 1)
    path.write_text(updated, encoding="utf-8", newline="")
    return True


def _insert_vector_line(text: str, new_line: str, *, expected_count: int) -> str:
    """往 `vectors` 数组末尾插一行单行条目；插入后解析回来对账，数目不对就抛。

    判据放在"解析回来数一数"上而不是"字符串改对了没有"：后者只能证明我改了自己想改的
    那一处，证明不了这张表还是一张能读的表。
    """
    import json

    start = text.find('"vectors"')
    if start < 0:
        raise VersionPlaceMissing(f"{VECTORS} 里找不到 vectors 那一串条目")
    # 数组的闭括号：从 `"vectors"` 往后第一个顶格 `]` —— 说明段里没有顶格 `]`。
    end = text.find("\n  ]", start)
    if end < 0:
        raise VersionPlaceMissing(f"{VECTORS} 的 vectors 数组找不到结尾")
    body = text[start:end]
    # 最后一条的结尾：最后一个 `}`。原最后一条**没有**尾逗号（它是 JSON 数组的末尾），
    # 新条目要成为新的末尾 —— 所以给原末尾补逗号，新条目不带逗号。
    last = body.rfind("}")
    if last < 0:
        raise VersionPlaceMissing(f"{VECTORS} 的 vectors 是空数组，没有可接的位置")
    head = text[: start + last + 1]
    if not head.rstrip().endswith(","):
        head = head.rstrip() + ","
    updated = head + "\n" + new_line + text[start + last + 1 :]

    parsed = json.loads(updated)
    if len(parsed["vectors"]) != expected_count:
        raise VersionPlaceMissing(
            f"往 {VECTORS} 插了一行，但解析回来是 {len(parsed['vectors'])} 条"
            f"（应为 {expected_count}）—— 插入位置不对，别让它静默坏掉"
        )
    return updated


def ensure_changelog(root: Path) -> str:
    path = changelog_path(root)
    if not path.exists():
        path.write_text(CHANGELOG_HEADER, encoding="utf-8", newline="")
    return path.read_text(encoding="utf-8")


def bump(
    root: Path,
    new: str,
    *,
    date: str | None = None,
    sections: dict[str, list[str]] | None = None,
    skipped: int = 0,
    dry_run: bool = False,
) -> dict[str, Any]:
    """改号 + 插一节 CHANGELOG。`sections=None` 时从提交信息现取（测试里直接喂）。"""
    # 预发布号（P10④ 引入）：`0.5.1-beta.1` 这种 semver 连字符段。beta 发布通道已于
    # 2026-12-26 退役（CI 版本闸会拒绝预发布 tag），这里保留版本号格式能力以兼容历史
    # 与正式版号规则，不再对应任何自动更新 feed。
    # 四处都写**同一个字面串**（pyproject 的 PEP 440 会把它规范化成 0.5.1b1 再消费，
    # 但文件里的字面串不动，version parity 尺子比的还是字符串）。
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", new):
        raise ValueError(f"版本号得是 x.y.z 或 x.y.z-预发布段（收到 {new!r}）")
    before = collect(root)
    if set(before.values()) == {new}:
        return {"changed": [], "version": new, "already": True, "sections": {}}
    if sections is None:
        sections, skipped = draft_sections(root, draft_anchor(root))
    changed = [place.path for place in PLACES if not dry_run and place.rewrite(root, new)]
    block = render_section(new, date or dt.date.today().isoformat(), sections, skipped)
    if not dry_run:
        text = ensure_changelog(root)
        updated = insert_section(text, new, block)
        if updated != text:
            changelog_path(root).write_text(updated, encoding="utf-8", newline="")
            changed.append(_CHANGELOG)
    # 名字由 `new` 现拼，与四处写入的先后无关；放最后只是让"四处写成功了才谈产物名"读起来顺。
    vector_added = register_vector(root, new, dry_run=dry_run)
    if vector_added and not dry_run:
        changed.append(VECTORS)
    return {
        "changed": changed,
        "version": new,
        "already": False,
        "sections": sections,
        "vector_added": vector_added,
        "vector_name": _artifacts_module(root).artifact_name(new),
    }


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="版本单源改号 + CHANGELOG 草稿")
    parser.add_argument("version", nargs="?", help="新版本号，如 0.4.0")
    parser.add_argument("--check", action="store_true", help="只报四处现在各是什么号")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要发生什么")
    parser.add_argument("--date", default=None, help="CHANGELOG 节上的日期（默认今天）")
    args = parser.parse_args(argv)

    # `root` 可注入是为了让用例拿一个 tmp 目录当仓库跑整条命令 —— 版本改写是要动真文件的，
    # 一条只能在真仓库上跑的写入路径没法测（而它恰恰是最不该靠"我看着跑对了"的那类）。
    root = root or Path(__file__).resolve().parents[2]
    places = collect(root)
    current = places["pyproject.toml"]

    if args.check or not args.version:
        for place in PLACES:
            mark = "源  " if place.path == "pyproject.toml" else "派生"
            print(f"  {mark} {places[place.path]:>8}  {place.path}  # {place.what}")
        if drifted(places):
            print(f"四处不是同一个号：{sorted(set(places.values()))}", file=sys.stderr)
            return 1
        print(f"四处一致：{current}")
        return 0

    result = bump(root, args.version, date=args.date, dry_run=args.dry_run)
    if result["already"]:
        print(f"四处已经是 {args.version}，没动任何文件")
        return 0
    verb = "会改" if args.dry_run else "已改"
    print(f"{verb}：{args.version}（原 {current}）")
    for name in result["changed"]:
        print(f"  - {name}")
    if result.get("vector_added"):
        print(f"  {'会加' if args.dry_run else '已加'}：{VECTORS} 登记 {result['vector_name']}")
    else:
        print(f"  {VECTORS} 里已有本次产物名，未重复登记")
    for section, items in (result["sections"] or {}).items():
        print(f"  CHANGELOG 草稿 · {section}：{len(items)} 条")
    if not args.dry_run:
        after = collect(root)
        if drifted(after):
            print(f"改完仍然不一致：{after}", file=sys.stderr)
            return 1
        print(
            "四处已一致 —— 别忘了跑 scripts/check_consistency.py；"
            "再跑 scripts/tools/export_openapi.py 重导出契约副本"
            "（openapi.json 的 info.version 跟着 API_VERSION 走，"
            "不重导出门禁「openapi 契约同步」必红 —— 0.5.1-beta.1 实测）"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
