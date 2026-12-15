"""Bounded multi-file calls; every operation still uses the normal dispatcher."""

import json
import re

from .receipts import receipt
from .tools.base import ToolResult

NAME = "file_batch"
SCHEMA = {
    "type": "function",
    "function": {
        "name": NAME,
        "description": "批量小文件，按序返回。每项 [路径] 读或 [路径,唯一原文,新文] 改。先读后改，可在修改末尾追加读取复查，同轮随后调用 run_command 跑测试（前项失败也会运行）。失败即停，不回滚。",
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 24,
                    "items": {"type": "array", "items": {"type": "string"}},
                }
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    },
}


def available(query, schemas):
    names = {s["function"]["name"] for s in schemas if "function" in s and "name" in s["function"]}
    return (
        NAME not in names
        and {"read_file", "edit_file"} <= names
        and bool(
            re.search(
                r"批量|多个文件|多文件|多份|跨文件|批处理|修复|重构|multi.file|refactor|batch|\d+\s*个文件",
                query,
                re.I,
            )
        )
    )


RESTORE = "show_all_tools"


def wants_focus(query):
    return bool(
        re.search(r"多文件|多个文件|批量|修复.{0,12}(复查|验证|测试)|multi.file|batch", query, re.I)
    )


def focused(schemas):
    """Small repair menu. Keep the shell contract and allow immediate expansion."""
    if any(s.get("function", {}).get("name") == RESTORE for s in schemas):
        return [*schemas, SCHEMA]
    shell = [s for s in schemas if s.get("function", {}).get("name") == "run_command"]
    return [
        *shell,
        SCHEMA,
        {
            "type": "function",
            "function": {
                "name": RESTORE,
                "description": "展开所有工具：搜索、分页、写入、目录、记忆等",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        },
    ]


def run(args, invoke):
    rows = args.get("items") if isinstance(args, dict) else None
    if (
        not isinstance(rows, list)
        or set(args) != {"items"}
        or not 1 <= len(rows) <= 24
        or any(
            not isinstance(r, list)
            or len(r) not in (1, 3)
            or not all(isinstance(v, str) for v in r)
            or not r[0]
            or (len(r) == 3 and not r[1])
            for r in rows
        )
    ):
        return ToolResult("需 1-24 项 [路径] 或 [路径,非空原文,新文]，均未执行", is_error=True)
    output = []
    for index, row in enumerate(rows, 1):
        name = "read_file" if len(row) == 1 else "edit_file"
        params = dict(zip(("path", "old_string", "new_string"), row))
        result = invoke(name, params)
        text = receipt(name, result)
        if result.is_error:
            return ToolResult(
                json.dumps(
                    dict(done=output, failed=index, error=text, skipped=len(rows) - index),
                    ensure_ascii=False,
                ),
                is_error=True,
            )
        if name == "read_file":
            from .code_view import unpack

            lines = text.split("\n")
            if re.fullmatch(r".+ \(显示 1-[0-9]{1,9}\)", lines[0]):
                parsed = unpack(lines)
                if parsed:
                    text = "\n".join(parsed[2])
        output.append(text)
        if sum(map(len, output)) > 24000 and index < len(rows):
            return ToolResult(
                json.dumps(dict(done=output, resume=index + 1), ensure_ascii=False), is_error=True
            )
    return ToolResult(json.dumps(output, ensure_ascii=False, separators=(",", ":")))
