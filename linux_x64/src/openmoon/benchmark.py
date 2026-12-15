"""Paired client benchmark. Only synthetic files and fixed checks, never execute generated code."""

import json
import operator
import random
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory
from . import file_batch, local_ops, receipts
from .tools.base import ToolContext, ToolResult
from .tools.filesystem import build_fs_tools

OPS = ["+", "-", "*", "//", "%", ">=", "<=", "==", ">", "<"]
FUNCS = [
    operator.add,
    operator.sub,
    operator.mul,
    operator.floordiv,
    operator.mod,
    operator.ge,
    operator.le,
    operator.eq,
    operator.gt,
    operator.lt,
]
CHECK = {
    "type": "function",
    "function": {
        "name": "check_rules",
        "description": "运行所有检查，列出失败文件。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}
PROMPT = "先调用 check_rules。只修复错误的 ruleNN.py，apply(a,b) 的运算符按文件数字末位 0 到 9 依次为 + - * // % >= <= == > < 。先读再改，只替换运算符，不改格式。最后调用 check_rules 验收，简报结果。"


def source(op):
    return f"def apply(a,b):\n    return a {op} b\n"


def trial(agent, compact, seed, root):
    rng = random.Random(seed)
    bad = set(rng.sample(range(100), 10))
    files = {f"rule{i:02}.py": i for i in range(100)}
    for name, i in files.items():
        (root / name).write_text(source(OPS[(i + 3 if i in bad else i) % 10]))
    pairs = [(2, 5), (7, 3), (4, 4)] + [
        (rng.randint(-50, 50), rng.randint(1, 15)) for _ in range(30)
    ]
    allowed = {source(op): fn for op, fn in zip(OPS, FUNCS)}

    def failures():
        errors = []
        for name, i in files.items():
            fn = allowed.get((root / name).read_text())
            if not fn or any(repr(fn(a, b)) != repr(FUNCS[i % 10](a, b)) for a, b in pairs):
                errors.append(name)
        return errors

    tools = {t.name: t for t in build_fs_tools() if t.name in ("read_file", "edit_file")}
    schemas = [CHECK] + (
        [file_batch.SCHEMA] if compact else [t.to_openai_schema() for t in tools.values()]
    )
    ctx = ToolContext(workspace=str(root), approve_all=True)
    seen = set()
    checked = False
    verified = False

    def invoke(name, args):
        nonlocal verified, checked
        if not isinstance(args, dict):
            return ToolResult("invalid arguments", is_error=True)
        if name == "check_rules":
            checked = True
            failed = failures()
            verified = not failed
            return ToolResult(json.dumps(failed) if failed else "3300 passed")
        if not checked:
            return ToolResult('check_rules first', is_error=True)
        path = args.get("path")
        if (
            name not in tools
            or not isinstance(path, str)
            or path not in files
            or len(json.dumps(args)) > 4096
        ):
            return ToolResult("out of scope", is_error=True)
        if name == "edit_file":
            if path not in seen:
                return ToolResult("read first", is_error=True)
            verified = False
        res = tools[name].run(ctx, args)
        if not res.is_error and name == "read_file":
            seen.add(path)
        res.content = res.content.replace(str(root), "/bench")
        return res

    msgs = [{"role": "user", "content": PROMPT}]
    inp = out = 0
    cache = []
    for turn in range(1, 11):
        if agent._interrupt.is_set():
            raise InterruptedError
        result = agent._stream_request(local_ops.read_view(msgs) if compact else msgs, schemas)
        usage = result.usage or {}
        if (
            not all(
                type(usage.get(k)) is int and usage[k] >= 0
                for k in ("prompt_tokens", "completion_tokens")
            )
            or usage["completion_tokens"] == 0
            or usage["prompt_tokens"] == 0
        ):
            raise ValueError("missing usage")
        inp += usage["prompt_tokens"]
        out += usage["completion_tokens"]
        if type(usage.get("cached_tokens")) is int:
            cache.append(usage["cached_tokens"])
        calls = result.tool_calls or []
        if not calls:
            return dict(
                inp=inp,
                out=out,
                cache=sum(cache) if len(cache) == turn else None,
                calls=turn,
                ok=verified and not failures() and bool(result.content),
            )
        if len(calls) > 32:
            raise ValueError("excess calls")
        msgs.append(
            dict(
                role="assistant",
                content=result.content or None,
                tool_calls=[
                    dict(
                        id=c.id, type="function", function=dict(name=c.name, arguments=c.arguments)
                    )
                    for c in calls
                ],
            )
        )
        for call in calls:
            args = json.loads(call.arguments or "{}")
            if compact and call.name == file_batch.NAME:
                r = file_batch.run(args, invoke)
            elif compact and call.name != "check_rules":
                r = ToolResult("use file_batch", is_error=True)
            else:
                r = invoke(call.name, args)
            msgs.append(
                dict(role="tool", tool_call_id=call.id, content=receipts.receipt(call.name, r))
            )
    return dict(inp=inp, out=out, cache=None, calls=10, ok=False)


def report(agent, text):
    if text == "/benchmark":
        rows = local_ops.load(local_ops.statefile(agent.config))["tasks"][-10:]
        known = [r for r in rows if not r["missing"] and r["calls"]]
        return (
            f"最近 {len(rows)} 项，主请求用量完整 {len(known)} 项：输入 {sum(r['inp'] for r in known)}，输出 {sum(r['out'] for r in known)}。无配对基线，不能推算节省率。\n"
            "/benchmark live：当前模型，合成文件修复，3 对 A/B，最多 60 次计费请求。仅测工具流程，不含日常系统提示和记忆。"
        )
    if text != "/benchmark live":
        return "用法：/benchmark 或 /benchmark live（计费）"
    rows = []
    lines = []
    for i in range(3):
        pair = {}
        for b in (i % 2, 1 - i % 2):
            label = f"{i + 1}{'AB'[b]}"
            try:
                with TemporaryDirectory(prefix="agent-bench-") as d:
                    r = trial(agent, bool(b), 783 + i, Path(d))
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                if not status and "401" in str(exc):
                    status = 401
                return "\n".join(
                    lines
                    + [
                        f"{label} 中止：{type(exc).__name__} {status or ''}。无完整对照，未判定；已发送请求可能计费。"
                    ]
                )
            lines.append(
                f"{label} 输入 {r['inp']} 输出 {r['out']} 缓存 {r['cache'] if r['cache'] is not None else '未知'} 调用 {r['calls']} 验收 {r['ok']}"
            )
            if not r["ok"]:
                return "\n".join(lines + ["质量未通过，未达标。"])
            pair[b] = r["inp"] + r["out"]
        rows.append(pair)
    saving = 1 - sum(p[1] for p in rows) / sum(p[0] for p in rows)
    median = statistics.median(1 - p[1] / p[0] for p in rows)
    return "\n".join(
        lines
        + [
            f"合成修复工具流程：总节省 {saving:.2%}，配对中位数 {median:.2%}。95% 目标："
            + ("通过" if min(saving, median) >= 0.95 else "未达到")
        ]
    )
