"""Python symbol lookup and lossless line deltas for numbered tool output."""

import ast
import re
from difflib import SequenceMatcher
from functools import lru_cache


@lru_cache(maxsize=12)
def symbols(source):
    tree = ast.parse(source)
    found = []

    def walk(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            name = prefix
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                found.append((name, start, child.end_lineno))
                name += "."
            walk(child, name)

    walk(tree)
    return tuple(found)


def select(source, name):
    items = symbols(source)
    if name == "*":
        return "\n".join(f"{n} {a}-{b}" for n, a, b in items[:300]) or "没有定义"
    matches = [
        (n, a, b)
        for n, a, b in items
        if n == name or ("." not in name and n.split(".")[-1] == name)
    ]
    if len(matches) != 1:
        raise ValueError("未找到唯一符号，请用 * 查看索引或用限定名")
    _, a, b = matches[0]
    return a, b


def unpack(lines):
    m = re.fullmatch(r"(.+) \(显示 (\d+)-(\d+)\)", lines[0])
    if not m:
        return None
    start = int(m[2])
    out = []
    for n, line in enumerate(lines[1:], start):
        if not line.startswith(f"{n}\t"):
            return None
        out.append(line.split("\t", 1)[1])
    return (m[1], start, out) if start + len(out) - 1 == int(m[3]) else None


def edits(old, new):
    return [
        (i, j, new[a:b])
        for op, i, j, a, b in SequenceMatcher(None, old, new).get_opcodes()
        if op != "equal"
    ]


def delta(base, lines):
    a, b = unpack(base[1]), unpack(lines)
    if not a or not b or a[:2] != b[:2]:
        return None
    start = a[1]
    ops = edits(a[2], b[2])
    chunks = []
    for i, j, values in ops:
        chunks.append(f"原行 {start + i} 起删除 {j - i} 行，插入 {len(values)} 行：")
        chunks.extend("+" + v for v in values)
    return (
        lines[0] + f"\n相对读取 {base[0]}（按原行号倒序应用）\n" + ("\n".join(chunks) or "无变化")
    )
