"""Shorten only unambiguous successful local tool acknowledgements."""

import re

from .handoff import enabled


def receipt(name, result):
    text = result.content
    if result.is_error or not enabled() or not isinstance(text, str):
        return text
    if name == "run_command" and text == "[退出码 0]":
        return "exit 0"
    if name == "run_command":
        from .local_ops import compact_log

        return compact_log(text)
    if name == "write_file" and re.fullmatch(r"已(创建|覆盖) .+ \(\d+ 字符, \d+ 行\)", text):
        return "created" if text.startswith("已创建") else "overwritten"
    if name == "edit_file":
        match = re.fullmatch(r"已修改 .+ \(替换 ([1-9]\d{0,5}) 处\)", text)
        if match:
            return "edited " + match[1]
    return text
