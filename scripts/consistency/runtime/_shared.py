"""runtime 这一族的共享读取器（三处以上判据共用的「世界」，各自唯一定义）。

判词不在这里：本模块只回答「仓库里现在长什么样」，判红判绿由调用它的判据决定。
多一个候选进来前先问：它是三条以上判据共用的世界观吗？不是就留在自己那族里。
"""

from __future__ import annotations

import ast

from ..core import ROOT, parse_ast_strict, read_text
from ._ast import _path_chain_parts


def _data_root_write_dirs() -> dict[str, str]:
    """从**代码**里数出数据根下会写字的目录名（不看文件系统：文件系统里躺着的全是被忽略的运行时件）。"""
    dirs: dict[str, str] = {}
    paths_py = ROOT / "src" / "rolecard_agent" / "base" / "paths.py"
    tree = parse_ast_strict(paths_py, errors="strict")
    fn = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "data_paths"),
        None,
    )
    if fn is None:  # pragma: no cover - 推导处改名时先当红
        return dirs
    for node in ast.walk(fn):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                continue
            parts = _path_chain_parts(value)
            if parts:
                dirs[parts[0]] = f"base/paths.py::data_paths[{key.value}]"
    db_py = ROOT / "src" / "rolecard_agent" / "storage" / "db.py"
    for node in ast.walk(parse_ast_strict(db_py, errors="strict")):
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "RETENTION_BACKUP_DIRNAME" not in names:
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            dirs[value.value] = "storage/db.py::RETENTION_BACKUP_DIRNAME"
    # P2 错误签名的落盘目录（base/error_signatures.py）：目录名同样以常量存在，
    # 尺子按同款形状数到它 —— 运行时往数据根写的每一个目录都必须被 gitignore 管住。
    es_py = ROOT / "src" / "rolecard_agent" / "base" / "error_signatures.py"
    for node in ast.walk(parse_ast_strict(es_py, errors="strict")):
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "ERROR_DIRNAME" not in names:
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            dirs[value.value] = "base/error_signatures.py::ERROR_DIRNAME"
    return dirs


def _png_corner_alphas(blob: bytes, limit: int = 512) -> list[int] | None:
    """读一张 PNG 的**四个角**的 alpha（只用标准库：zlib 解压 + 逐行反过滤）。

    为什么自己解而不是引 PIL：主 `.venv` 里没有 PIL（那是 `.venv-ocr` 才有的重依赖），
    而这条断言跑在每一次门禁与 CI 上 —— 为一格判据把图像库拖进运行树，正是本仓反对的那种换法。

    只读非隔行、8bit、color type 6 的图（图标就是这么生成的），别的形状一律返回 `None`
    让调用方**出声**而不是猜。`limit` 是给单边像素数的兜底，防着有人把一个巨型图塞进 ICO。
    """
    import zlib

    if blob[:8] != b"\x89PNG\r\n\x1a\n" or len(blob) < 33:
        return None
    width = int.from_bytes(blob[16:20], "big")
    height = int.from_bytes(blob[20:24], "big")
    depth, ctype, _compress, _filter, interlace = blob[24], blob[25], blob[26], blob[27], blob[28]
    if depth != 8 or ctype != 6 or interlace != 0:
        return None
    if not (0 < width <= limit and 0 < height <= limit):
        return None
    idat = bytearray()
    pos = 33
    while pos + 8 <= len(blob):
        ln = int.from_bytes(blob[pos : pos + 4], "big")
        kind = blob[pos + 4 : pos + 8]
        if kind == b"IEND":
            break
        if kind == b"IDAT":
            idat += blob[pos + 8 : pos + 8 + ln]
        pos += 12 + ln
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    bpp, stride = 4, width * 4
    need = (stride + 1) * height
    if len(raw) < need:
        return None

    def paeth(a: int, b: int, c: int) -> int:
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        return a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)

    out = bytearray()
    prev = bytearray(stride)
    for y in range(height):
        base = y * (stride + 1)
        ft = raw[base]
        line = bytearray(raw[base + 1 : base + 1 + stride])
        if ft == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 0xFF
        elif ft == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 0xFF
        elif ft == 3:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + ((a + prev[x]) >> 1)) & 0xFF
        elif ft == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                c = prev[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + paeth(a, prev[x], c)) & 0xFF
        elif ft != 0:
            return None
        out += line
        prev = line
    idx = [0, (width - 1) * 4, (height - 1) * stride, height * stride - 4]
    return [out[i + 3] for i in idx]


def _crlf_exempt_globs() -> set[str]:
    """`.gitattributes` 里明写了 `eol=crlf` 的那些 glob。

    09-26 干净克隆实测抓出来的自相矛盾：`.gitattributes` 末尾写着
    "Kept as-is / *.bat text eol=crlf / *.ps1 text eol=crlf"，而这条检查只看字节 ——
    于是在**克隆**里 `scripts/*.ps1` 判红，在作者工作树里判绿（他的文件是手写的 LF，
    从没被 checkout 覆写过）。规矩只能有一个来源：这里跟着 `.gitattributes` 走，
    不再抄一份扩展名清单（只认按文件名匹配的 glob，如 `*.ps1`）。
    """
    attr = ROOT / ".gitattributes"
    if not attr.exists():
        return set()
    globs: set[str] = set()
    for line in read_text(attr, errors="strict").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "eol=crlf" not in text:
            continue
        globs.add(text.split()[0])
    return globs
