"""回复格式：把换行压成空格。

用户要的格式很简单 —— 说话就一行，句子之间用空格断开，不要换行。
提示词里说了没用（模型还是会分行），所以在 agent 出口这里做成硬的。

规则：
* 行内空白（缩进、连续空格）压成一个空格
* 换行 → 空格
* 首尾空白去掉
* 反引号里的代码片段和 markdown 表格不碰（改了就是破坏内容）
"""

from __future__ import annotations

import re

#: 行内连续空白（含全角空格），压成一个半角空格。
_WS = re.compile(r"[ \t\u3000]+")

#: markdown 表格分隔行，例如 |---|---| —— 这种行不动。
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
        # 围栏没闭合（流式中途），保守处理：先把已有内容原样拼回去。
        return text

    joined = " ".join(part for part in out if part)
    return _WS.sub(" ", joined).strip()


def _in_fence(lines: list[str]) -> bool:
    """判断这些行是否停在未闭合的 ``` 代码块里。"""
    fences = sum(1 for ln in lines if ln.lstrip().startswith("```"))
    return fences % 2 == 1
