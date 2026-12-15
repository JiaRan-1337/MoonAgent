from __future__ import annotations

import re

_WS = re.compile(r"[ \t\u3000]+")

_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")


def to_single_line(text: str) -> str:
    """把一段回复压成单行（代码块/表格除外）。"""
    if not text or "\n" not in text:
        return text

    lines = text.split("\n")
    out: list[str] = []
    for line in lines:
        if _in_fence(out) or _TABLE_SEP.match(line):
            out.append(line)
            continue
        out.append(_WS.sub(" ", line.strip()).strip())

    if _in_fence(out):
        return text

    joined = " ".join(part for part in out if part)
    return _WS.sub(" ", joined).strip()


def _in_fence(lines: list[str]) -> bool:
    """判断这些行是否停在未闭合的 ``` 代码块里。"""
    fences = sum(1 for ln in lines if ln.lstrip().startswith("```"))
    return fences % 2 == 1
