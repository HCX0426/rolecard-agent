"""从前端源码生成「目录 → 文件」清单，喂给 `docs/前端设计.md` 的分层一节。

为什么要有这个脚本（2026-12-27）：那一节是**手抄**的目录树，实测漏了 12+ 个真实文件，
文档里只好自己加一句"判断某个界面存不存在时不要信这张表"。一句话把整份文档的
可信度都让掉了 —— 接手的人第一眼看到的就是它。手抄的东西必然漂，改成生成：

    python scripts/tools/build_frontend_map.py --write    # 重写文档里那一段
    python scripts/tools/build_frontend_map.py --check    # 门禁用：与源码不一致就红

**只列目录与文件名**，不列说明：说明是给人读的、会过时，文件名与所在目录是事实。
哪些文件"值得解释"由 `docs/前端设计.md` 正文那几条约定去讲，不塞进这张表。
"""

from __future__ import annotations

import argparse
import pathlib
import sys

for _stream in (sys.stdout, sys.stderr):
    # 与 runner 同一条纪律：Windows 控制台是 GBK，不重配就会在打 ✓/❌ 时抛编码错。
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "frontend" / "src"
DOC = ROOT / "docs" / "前端设计.md"

BEGIN = "<!-- frontend-map:begin（由 scripts/tools/build_frontend_map.py 生成，勿手改） -->"
END = "<!-- frontend-map:end -->"

#: 不进清单的东西：测试与快照不是"接手要看的地图"，进地图只会把信号埋掉。
SKIP_SUFFIXES = (".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")


def _entries(dir_: pathlib.Path) -> list[str]:
    """一个目录下该列的东西：子目录名（带 `/`）+ 源文件名。排序稳定，测试文件跳过。"""
    out: list[str] = []
    for child in sorted(dir_.iterdir(), key=lambda p: p.name):
        if child.name.startswith("."):
            continue
        if child.is_dir():
            out.append(f"{child.name}/")
            continue
        if child.name.endswith(SKIP_SUFFIXES):
            continue
        if child.suffix not in (".ts", ".tsx", ".css"):
            continue
        out.append(child.name)
    return out


def render() -> str:
    """把 `frontend/src` 递归渲染成清单。

    **每一层都展开**（2026-12-27 修）：第一版只展开顶层与 `components/` 的下一层，
    于是 `lib/` 里新增一个文件清单纹丝不动 —— 尺子等于瞎的。现在整棵树都列，
    代价是清单长一些，换来"文件增删必被发现"。
    """
    lines = [BEGIN, "", "```", "frontend/src/"]

    def walk(dir_: pathlib.Path, depth: int) -> None:
        indent = "  " * depth
        for name in _entries(dir_):
            lines.append(f"{indent}{name}")
        for sub in sorted(p for p in dir_.iterdir() if p.is_dir() and not p.name.startswith(".")):
            walk(sub, depth + 1)

    walk(SRC, 1)
    lines += ["```", "", END]
    return "\n".join(lines)


def _replace_block(text: str, block: str) -> str:
    start = text.find(BEGIN)
    end = text.find(END)
    if start < 0 or end < 0 or end < start:
        raise SystemExit(f"❌ {DOC} 里找不到生成块标记：需要 {BEGIN} … {END}")
    return text[:start] + block + text[end + len(END) :]


def main() -> int:
    parser = argparse.ArgumentParser(description="生成/校验前端目录清单")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="重写文档里那一段")
    mode.add_argument("--check", action="store_true", help="只校验，不一致就红")
    args = parser.parse_args()

    text = DOC.read_text(encoding="utf-8")
    want = render()
    have = text[text.find(BEGIN) : text.find(END) + len(END)] if BEGIN in text else ""
    if args.write:
        DOC.write_text(_replace_block(text, want), encoding="utf-8")
        print(f"✓ 已重写 {DOC.relative_to(ROOT)} 的前端目录清单")
        return 0
    if have != want:
        print(f"❌ {DOC.relative_to(ROOT)} 的前端目录清单与源码不一致 —— 跑 `--write` 重生成")
        return 1
    print("✓ 前端目录清单与源码一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
