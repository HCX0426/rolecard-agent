"""runtime 这一族的 AST / 文本解析助手（唯一定义处，判据模块按「谁在用谁 import」接线）。

这里只收**纯函数**：输入一段 AST 或一段源码，输出结构化结果，不碰 ROOT、不写 fails/out。
判据的判词不在这里 —— 它们住在 `single_source` / `ui` / `gate_io` / `project`。
"""

from __future__ import annotations

import ast


def _div_chain_parts(node: ast.AST) -> list[str]:
    """一条 `X / "a" / "b"` 链上的字符串片段，按原序带回引号。

    pathlib 把每一段拆成**各自独立的常量**，所以只比单个常量永远看不见产物目录那种两段
    拼法 —— M5 那发变异第一版就是这么蒙混过关的（它正是这条尺子要防的那一类"两处各拼一遍"）。
    （示例故意不写那串真实字面量：这条判据的自指豁免只认自己的定义文件，写在助手文件里
    就变成"尺子被自己的举例判红"。）
    """
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _div_chain_parts(node.left) + _div_chain_parts(node.right)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [f'"{node.value}"']
    return []


def _path_chain_parts(node: ast.expr) -> list[str]:
    """拆 `root / "sqlite" / "app.db"` 这种链，返回**从里到外**的字符串段。

    不能靠 `ast.walk` 取"第一个常量"：那是 BFS，`app.db` 会排在 `sqlite` 前面。
    """
    parts: list[str] = []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        if isinstance(node.right, ast.Constant) and isinstance(node.right.value, str):
            parts.append(node.right.value)
        node = node.left
    return parts[::-1]


def _top_level_args(call: str) -> list[str]:
    r"""把 `a, b \`x\`, f(1,2)` 这样的实参表按**顶层逗号**切开（括号与引号内不算）。"""
    args: list[str] = []
    depth = 0
    quote = ""
    cur: list[str] = []
    for ch in call:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'`":
            quote = ch
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    args.append("".join(cur))
    return [a.strip() for a in args]


def _js_block_body(text: str, from_index: int) -> str:
    """取 `from_index` 之后**第一个** `{…}` 的内容（嵌套算进去，字符串/模板串里的不算）。

    为什么不用正则：要判的是"这个 catch 的函数体**里**有没有 notify"。正则一刀切会把
    注释也算进去，而模板串里的 `${...}` 会骗过括号配对 —— 两种错的方向都不可控。
    """
    i = text.find("{", from_index)
    if i < 0:
        return ""
    depth = 0
    quote = ""
    j = i
    while j < len(text):
        ch = text[j]
        if quote:
            if ch == quote and text[j - 1] != "\\":
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1 : j]
        j += 1
    return ""
