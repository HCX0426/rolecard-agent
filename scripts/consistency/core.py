"""尺子的共享状态与遍历助手 —— 所有判据模块从这里拿"世界"。

刻意只有这几样：全局结算面（fails/warns/passed 与 out）、仓库文件遍历
（IGNORED_DIRS 剪枝 + 缓存）、注释剥离。多一个进来的候选都要先问：
"它是三处以上判据共用的世界观吗？"——不是就留在自己的判据模块里。
"""

from __future__ import annotations

import ast
import os
import pathlib
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]  # 本文件住 scripts/consistency/，比旧位置深一层

fails: list[str] = []
warns: list[str] = []
passed = 0


#: 遍历时要剪掉的目录名（精确匹配的那批）。
IGNORED_DIRS = {
    ".git",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".idea",
    ".vscode",
    "data",
    "node_modules",
    # `build/` 是本地脚手架（sidecar 解包、安装包、日志、临时克隆），`.gitignore` 整目录挡着。
    # 09-26 干净克隆彩排时我在 build/ci-clone 里放了一份仓库副本，两条检查立刻把**副本**里
    # 的脚本当成待检文件判红 —— 与 C24 那次"把 site-packages 数成项目代码"同一族：
    # 尺子必须只看这一个世界。
    "build",
    # `out`/`release`（`R102-35`）：shell 的构建产物目录，各自 .gitignore 挡着 —— 从前
    # 判据读进 gitignore 的构建树，同一份码在干净 clone 打 427、在本机打 446。
    "out",
    "release",
    # `.audit/`：审计过程件的临时目录（2026-11-01 复建）。它是**过程**不是判据 ——
    # 尺子扫到它就会把过程件当活文档判（实测：审计产出里的"引用了已改名的模块"当场判红，
    # 而那份结论的归宿是活文档，不是这个临时目录）。它连 `.gitignore` 都不该进：
    # 结论落在活文档里，过程不留档 —— 与 11-01 删历史台账同一条纪律。
    ".audit",
    # `dev-skills/`：通用技能集的 submodule（2026-12-22 挂载）。它是**另一个仓库**，
    # 引用的是它自己的 AGENTS.md / LESSONS.md / SKILL.md，本仓的根上并没有这些文件 ——
    # 不剪掉就会把 24 条"跨仓相对路径"判成死链（实撞）。与 build/ci-clone 那条同族：
    # 尺子必须只看这一个世界，submodule 的工作树不在其中。
    "dev-skills",
}


_file_walk_cache: dict[tuple[Any, ...], list[pathlib.Path]] = {}


#: 目录名的**前缀**规则：与 `.gitignore` 的 `.venv*/` 同一条纪律，逐名点名不行（见下面注释）。
IGNORED_DIR_PREFIXES = (".venv",)


def _prune(dirnames: list[str]) -> list[str]:
    """剪掉不该进的子树：精确名 + `.venv` 前缀。**唯一出处**，两处遍历都调它。"""
    return [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(IGNORED_DIR_PREFIXES)]


def iter_files(*suffixes: str) -> list[pathlib.Path]:
    """Repo files, skipping environments, caches and generated data.

    结果按 suffix 集合缓存，且遍历时**原地剪枝** IGNORED_DIRS 子树：8 个检查各调一次、
    每次全量 rglob（frontend/node_modules 几万文件照走，只是最后被过滤）曾把整份脚本
    拖到 17s（门禁耗时盘点）。目录在单次运行内不会变，缓存 + 剪枝都是纯收益。
    """
    # 键带 ROOT：测试会 `core.ROOT = tmp_path` 换世界，只按后缀缓存会把上一个世界的
    # 路径列表交给新世界（`tests/unit/test_consistency_walk_pruning.py` 手工 clear，
    # 其余换世界的测试没有 —— 与其要求每个调用方记得清，不如让键自己分得开）。
    key = (ROOT, tuple(sorted(suffixes)))
    cached = _file_walk_cache.get(key)
    if cached is not None:
        return cached
    found: list[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        # 原地剪枝：巨树（node_modules / .venv / data …）整个不进入，而不是进入后再过滤。
        dirnames[:] = _prune(dirnames)
        for name in filenames:
            if suffixes and pathlib.Path(name).suffix not in suffixes:
                continue
            found.append(pathlib.Path(dirpath) / name)
    _file_walk_cache[key] = found
    return found


# ------------------------------------------------------- 会话级读盘缓存
#
# 为什么有这一层：8 个判据模块各扫各的，同一份 `src/**` 被反复 rglob + `read_text` +
# `ast.parse`（2026-12-24 实测一次跑完 8460 次 read_text / 3057 次 ast.parse / 350 万次
# `ast.walk`，12.2s）。它们问的是**同一个世界的同一个文件**，答案在单次运行内不会变 ——
# 每次重读只是把同一句话再说一遍。
#
# 三个不许省的设计：
#   * **键是绝对路径**（不是相对 `ROOT` 的路径）：`tests/unit/test_consistency_walk_pruning.py`
#     等直接 `core.ROOT = tmp_path` 换世界，而换世界之后 `ROOT / "src"` 已经是另一个
#     **绝对路径** ⇒ 键自然不同，不需要额外"检测 ROOT 变了就清缓存"的机关
#     （`iter_files` 的键里也补了 `ROOT`，同理）。
#   * **键里带 mtime+size**：同一路径在**同一进程**里被改写（生成器写索引、测试写夹具）
#     时自动失效。所以 `parse_ast_cached` 返回的树**不是**"本次运行的唯一真相"，跨调用
#     只读、不许改节点属性 —— 全仓没有改 AST 的写法（`rg '\.lineno ='` 零命中），
#     但下一个人要改就先读这段。
#   * **解析失败与"文件不存在"也缓存**：`checks_*` 里 `try: ast.parse(...) except
#     SyntaxError: continue` 的形状有二十多处，失败同样是确定答案，重算它只是把同一份
#     SyntaxError 再抛一遍。

_read_cache: dict[tuple[Any, ...], str] = {}
_ast_cache: dict[tuple[Any, ...], tuple[ast.Module | None, Exception | None]] = {}


def _stamp(path: pathlib.Path) -> tuple[Any, ...]:
    """(绝对路径, mtime_ns, size) —— 缓存键里"这是什么文件、哪一版"。"""
    try:
        stat = path.stat()
    except OSError:
        # 不存在：只按路径缓存（`None` 结果），下次真出现时 mtime 变了自然会重算。
        return (path, 0, -1)
    return (path, stat.st_mtime_ns, stat.st_size)


def read_text(path: pathlib.Path, *, errors: str = "ignore") -> str:
    """`path.read_text(encoding="utf-8", errors=...)`，按 (path, mtime, size) 会话缓存。

    只支持判据实际用的那一种编码 —— 想读别的编码就先扩展这里，别在调用点各写一份
    `encoding=`（那会把缓存切成两半，还会让人以为"缓存没生效"）。
    """
    key = (*_stamp(path), errors)
    cached = _read_cache.get(key)
    if cached is not None:
        return cached
    text = path.read_text(encoding="utf-8", errors=errors)
    _read_cache[key] = text
    return text


def parse_ast(path: pathlib.Path, *, errors: str = "ignore") -> ast.Module | None:
    """`ast.parse(read_text(path))`，会话缓存；解析不了返回 `None`（调用方 `continue`）。

    返回 `None` 而不是抛异常，是为了让二十多处 `try/except SyntaxError: continue` 退化成
    `if tree is None: continue` —— 判据语义不变（坏文件照样跳过），但同一个坏文件只解析
    一次，也不再制造一层异常开销。
    """
    return _parse_cached(path, errors)[0]


def parse_ast_ex(
    path: pathlib.Path, *, errors: str = "ignore"
) -> tuple[ast.Module | None, Exception | None]:
    """同 `parse_ast`，但把解析异常一并交回。

    只有**失败要报出来**的那几格用它（`eval harness api paths` 把 SyntaxError 的原文写进
    `fails`）。返回 `None` 让它们自己编一句"解析失败"会丢掉 `exc` 里那句具体的语法错
    位置 —— 文案是判据输出的一部分，提速不该顺手改掉它。
    """
    return _parse_cached(path, errors)


def _parse_cached(path: pathlib.Path, errors: str) -> tuple[ast.Module | None, Exception | None]:
    key = (*_stamp(path), errors)
    if key in _ast_cache:
        return _ast_cache[key]
    try:
        tree: ast.Module | None = ast.parse(read_text(path, errors=errors))
        exc: Exception | None = None
    except (SyntaxError, ValueError) as err:
        tree = None
        exc = err
    _ast_cache[key] = (tree, exc)
    return tree, exc


def parse_ast_strict(path: pathlib.Path, *, errors: str = "ignore") -> ast.Module:
    """同 `parse_ast`，但解析失败**照旧抛**（那几格原本就没有 `except`）。

    只给"必须解析出来，否则这条判据没法给出结论"的调用点用（`base/paths.py` 的数据根、
    `config.py` 的默认值这类）。把它们的异常吞成 `None` 是**判据语义变更**：原来解析
    不出来会当场炸，改成跳过就是"读不到 ⇒ 判绿"，正是本仓反复踩的那族恒绿形状。
    """
    tree, exc = _parse_cached(path, errors)
    if tree is None:
        raise exc  # type: ignore[misc]  # 走到这里 exc 必非 None（tree/exc 同时赋值）
    return tree


#: 任务口径里的两个名字（`read_text_cached` / `parse_ast_cached`）。留成别名而不是另写一份：
#: 两个名字指同一个函数，调用点写哪个都不会把缓存切成两半。
read_text_cached = read_text
parse_ast_cached = parse_ast


def strip_comments(text: str) -> str:
    """Remove SQL (`--`) and Python (`#`) comment lines and trailing comments.

    Needed by the domain-isolation check: prose *about* a concept must not be mistaken for
    a definition *of* it. Writing "there is no user table here" kept tripping it.
    """
    lines = []
    for line in text.splitlines():
        if line.lstrip().startswith(("--", "#")):
            continue
        lines.append(line.split("--", 1)[0].split("#", 1)[0])
    return "\n".join(lines)


def out(label: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    print(f"{'OK  ' if ok else 'FAIL'} {label}{(' :: ' + detail) if detail else ''}")


# --------------------------------------------------------------- YAML subset


class YamlSubsetError(ValueError):
    """文件用了本读法之外的 YAML（锚点/流式/块标量……）—— 宁可大声说不行，不要猜。"""


def _strip_comment(line: str) -> str:
    """去掉行尾 `#` 注释，但认引号（字符串里的 `#` 是数据不是注释）。"""
    out_chars: list[str] = []
    quote: str | None = None
    for ch in line:
        if quote:
            out_chars.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            out_chars.append(ch)
            continue
        if ch == "#":
            break
        out_chars.append(ch)
    return "".join(out_chars).rstrip()


def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _parse_block(lines: list[tuple[int, str]], indent: int) -> Any:
    """解析缩进 >= indent 的那一段（映射或序列）。"""
    # 同一个累加器先当 dict、遇到 `- ` 再变 list —— 这两个形状在运行期互斥（同一层不可能
    # 又是映射又是序列），但静态上是一个名字两种类型，所以按 Any 累加、出参由调用方判形状。
    result: Any = {}
    i = 0
    while i < len(lines):
        line_indent, text = lines[i]
        if line_indent < indent:
            break
        if line_indent > indent:
            raise YamlSubsetError(f"unexpected indentation: {text!r}")
        if text.startswith("- "):
            if not isinstance(result, list):
                if result:
                    raise YamlSubsetError("mapping and list mixed at the same level")
                result = []
            item = text[2:].strip()
            # YAML 自己的规矩：`key: value` 的冒号后面要有空格（或到行尾）。没有就是数据——
            # `8000:8000` 是**端口映射这一个标量**，不是映射。判错会把 `expose: ["8000"]`
            # 读成 `{"8000": "8000"}`，端口那条尺子读到的形状整个不对。
            if not item.startswith(('"', "'")) and (": " in item or item.endswith(":")):
                key, _, val = item.partition(":")
                result.append({key.strip(): _scalar(val)})
            else:
                result.append(_scalar(item))
            i += 1
            continue
        key, sep, val = text.partition(":")
        if not sep:
            raise YamlSubsetError(f"expected 'key:' : {text!r}")
        key = key.strip()
        body = val.strip()
        if body:
            # 流式（`{a: 1}` / `[1, 2]`）、锚点别名（`&x` / `*x`）、块标量（`|` / `>`）
            # 都不在子集里 —— **必须大声抛**：把它们当标量静默收下，等于读出一个错的值
            # 还报告正常，比读不出来更坏（这条尺子要防的正是"配了没用"那一族）。
            if body[0] in "{[" or body.startswith(("&", "*", "|", ">")):
                raise YamlSubsetError(f"flow/anchor/block scalar not supported: {text!r}")
            result[key] = _scalar(body)
            i += 1
            continue
        children: list[tuple[int, str]] = []
        j = i + 1
        while j < len(lines) and lines[j][0] > indent:
            children.append(lines[j])
            j += 1
        if not children:
            result[key] = None
        else:
            child_indent = min(c[0] for c in children)
            result[key] = _parse_block(children, child_indent)
        i = j
    return result


def simple_yaml(text: str) -> dict:
    """读一个**YAML 子集**文档（缩进映射 / 标量序列 / 引号标量 / `#` 注释）成嵌套 dict。

    为什么不引 PyYAML：它不在任何 requirements 里 —— 判据 import 它会**本机绿（.venv 恰好
    有）、CI 红（按 requirements 装）**，正是 P2-25 给能力矩阵记过的那个陷阱。为了让一条
    *尺子*跑起来而加依赖不值当，何况要解析的文件只用到 YAML 的一成。

    **刻意不支持**：锚点/别名、流式 `{a: 1}`、块标量（`|` / `>`）、多文档。哪天真需要，
    诚实的做法是**把 PyYAML 进 requirements 然后删掉本函数**，而不是悄悄把它长大。
    """
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = _strip_comment(raw)
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        lines.append((indent, stripped.strip()))
    if not lines:
        return {}
    root = _parse_block(lines, min(i for i, _ in lines))
    if not isinstance(root, dict):
        raise YamlSubsetError("document root must be a mapping")
    return root
