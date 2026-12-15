"""Bounded per-workspace telemetry and read-only shortcuts. No model calls."""

import json
import re
import hashlib
from pathlib import Path
import time
from itertools import groupby
from . import handoff
from .storage import atomic_write_json, store_lock


def compact_log(text):
    if len(text) < 512:
        return text
    out = []
    for line, group in groupby(text.splitlines(keepends=True)):
        n = sum(1 for _ in group)
        marker = f"[相同一行连续 {n} 次]\n" + line
        out.append(marker if n >= 4 and len(marker) < n * len(line) else line * n)
    return "".join(out)


def dedup(block):
    # Conservative semantic equivalents; never delete stored memories.
    out = []
    seen = set()
    for line in block.split("\n"):
        if line.startswith("- ["):
            key = re.sub(r"\s+· \d{4}-\d\d-\d\d.*$", "", line)
            for a, b in [
                ("员工训练", "员工培训"),
                ("减少 Token", "降低 Token"),
                ("节省 Token", "降低 Token"),
                ("使用体验", "用户体验"),
                ("离线运行", "本地离线执行"),
                ("尽可能", "尽量"),
            ]:
                key = key.replace(a, b)
            key = re.sub("(?i)tokens?", "Token", key).rstrip("。")
            if key in seen:
                continue
            seen.add(key)
        out.append(line)
    from .memory_vectors import filter_block

    return filter_block("\n".join(out))


def _reuse_outputs(sent):
    """Reference only complete outputs still visible in this request."""
    calls = {}
    originals = {}
    logs = {}
    for i, m in enumerate(sent):
        for c in m.get('tool_calls') or []:
            fn = c.get('function') or {}
            calls[c.get('id')] = fn.get('name'), fn.get('arguments')
        text = m.get('content')
        cid = m.get('tool_call_id')
        if m.get('role') != 'tool' or not cid or not isinstance(text, str) or len(text) < 512:
            continue
        name, args = calls.get(cid, (None, None))
        if not name or name == 'read_file' or text.startswith(('[model_tool_error]', '[interceptor_error]')):
            continue
        key = name, text
        shell = name == 'run_command'
        if shell and not text.startswith('[interceptor_success]'):
            continue
        prefix = '[interceptor_success] ' if shell else ''
        if key in originals:
            sent[i] = dict(m, content=f'{prefix}本次完整输出与调用 {originals[key]} 逐字相同')
            continue
        if shell and isinstance(args, str):
            lines = text.split('\n')
            if args in logs:
                ref, old = logs[args]
                head = tail = 0
                limit = min(len(lines), len(old))
                while head < limit and lines[head] == old[head]:
                    head += 1
                while tail < limit - head and lines[-1-tail] == old[-1-tail]:
                    tail += 1
                middle = lines[head:len(lines)-tail]
                patch = (f'{prefix}与调用 {ref} 相比，保留原输出前 {head} 行和后 {tail} 行，'
                         f'中间替换为以下 {len(middle)} 行（按换行符分割）：\n' + '\n'.join(middle))
                if len(patch) < len(text) // 2:
                    sent[i] = dict(m, content=patch)
                    continue
            logs[args] = cid, lines
        originals[key] = cid
    return sent


def _number_view(text):
    """Keep exact source and positional anchors, including blank lines."""
    header, sep, body = text.partition('\n')
    match = re.fullmatch(r'.+ \(显示 ([0-9]{1,9})-([0-9]{1,9})\)', header)
    if not sep or not match:
        return text
    start, end = map(int, match.groups())
    rows = body.split('\n')
    suffix = []
    if rows[-1] == f'[还有内容，请从 offset={end + 1} 继续读取]':
        suffix.append(rows.pop())
    if len(rows) < 32 or end - start + 1 != len(rows):
        return text
    result = [header + '（每8行标一次行号，空行计入）']
    for idx, row in enumerate(rows):
        number, tab, source = row.partition('\t')
        if not tab or number != str(start + idx):
            return text
        result.append(row if idx % 8 == 0 else source)
    candidate = '\n'.join(result + suffix)
    return candidate if len(candidate) < len(text) else text


def _page_view(text, pages, cid):
    # Only cite complete, still visible pages. Never trust path/mtime alone.
    from .code_view import unpack
    rows = text.split('\n')
    footer = ''
    if re.fullmatch(r'\[还有内容，请从 offset=[0-9]+ 继续读取\]', rows[-1]):
        footer = '\n' + rows.pop()
    if not rows or not re.fullmatch(r'.+ \(显示 [0-9]{1,9}-[0-9]{1,9}\)', rows[0]):
        return None
    parsed = unpack(rows)
    if not parsed:
        return None
    path, start, lines = parsed
    stop = start + len(lines)
    if footer and footer != f'\n[还有内容，请从 offset={stop} 继续读取]':
        return None
    prior = pages.setdefault(path, [])
    for ref, first, old in reversed(prior[-8:]):
        lo, hi = max(first, start), min(first + len(old), stop)
        if hi - lo < 8 or lines[lo-start:hi-start] != old[lo-first:hi-first]:
            continue
        marker = f'[{lo}-{hi-1} 行与读取 {ref} 对应源码逐字相同]'
        patch = '\n'.join(rows[:1+lo-start] + [marker] + rows[1+hi-start:]) + footer
        if len(patch) * 4 < len(text) * 3:
            return patch
    prior.append((cid, start, lines))
    return None


def read_view(messages):
    # Only shrink the outgoing copy. Both versions must still be in context.
    sent = list(messages)
    calls = {}
    bases = {}
    pages = {}
    for i, m in enumerate(messages):
        for c in m.get("tool_calls") or []:
            f = c.get("function", {})
            if f.get("name") == "read_file" and c.get("id"):
                calls[c["id"]] = f.get("arguments")
        text = m.get("content")
        if m.get("role") != "tool" or not isinstance(text, str) or len(text) < 512:
            continue
        raw = calls.get(m.get("tool_call_id"))
        if not isinstance(raw, str):
            continue
        try:
            args = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(args, dict) or not args.get("path"):
            continue
        key = json.dumps(args, sort_keys=True)
        lines = text.split("\n")
        base = bases.get(key)
        if base:
            from .code_view import delta

            patch = delta(base, lines)
            if patch and len(patch) < len(text) * 0.75:
                sent[i] = dict(m, content=patch)
                continue
        if base and len(lines) == len(base[1]):
            changes = [f"{j}: {v}" for j, v in enumerate(lines, 1) if v != base[1][j - 1]]
            summary = f"相对同参数读取 {base[0]} 的变化（输出行号，其余不变）：\n" + (
                "\n".join(changes) or "无变化"
            )
            if len(summary) < len(text) // 2:
                sent[i] = dict(m, content=summary)
                continue
        patch = _page_view(text, pages, m['tool_call_id'])
        if patch:
            sent[i] = dict(m, content=patch)
            continue
        bases[key] = (m["tool_call_id"], lines)
        short = _number_view(text)
        if short != text:
            sent[i] = dict(m, content=short)
    from .request_pack import pack
    return pack(_reuse_outputs(sent))


def candidate(name, args):
    if name != "list_dir" or not isinstance(args, dict) or set(args) - {"path", "depth"}:
        return None
    path = args.get("path", ".")
    depth = args.get("depth", 1)
    if (
        not isinstance(path, str)
        or not re.fullmatch(r"\.|[\w-]+(?:/[\w-]+)*", path)
        or len(path) > 100
    ):
        return None
    if type(depth) != int or not 1 <= depth <= 2:
        return None
    return {"path": path, "depth": depth}


def sid(args):
    return hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()[:10]


def statefile(config):
    return handoff.location(config).with_name("local_ops.json")


def load(path):
    return (
        json.loads(path.read_text(encoding="utf8"))
        if path.exists()
        else {"tasks": [], "skills": {}}
    )


class Task:
    def __init__(self):
        self.calls = 0
        self.known = 0
        self.cache = []
        self.examples = {}
        self.saved = 0

    def usage(self, data):
        if not data:
            return
        if all(isinstance(data.get(k), int) for k in ("prompt_tokens", "completion_tokens")):
            self.known += 1
        details = data.get("prompt_tokens_details")
        cached = data.get(
            "cached_tokens", details.get("cached_tokens") if isinstance(details, dict) else None
        )
        if isinstance(cached, int):
            self.cache.append(cached)

    def observe(self, name, args, ok):
        a = candidate(name, args)
        if a:
            k = sid(a)
            self.examples[k] = (a, ok and self.examples.get(k, (None, True))[1])

    def save(self, config, stats, reason):
        path = statefile(config)
        row = dict(
            at=time.strftime("%m-%d %H:%M"),
            status=reason,
            calls=self.calls,
            missing=self.calls - self.known,
            inp=stats.prompt_tokens,
            out=stats.completion_tokens,
            cache=sum(self.cache) if len(self.cache) == self.calls else None,
            seconds=round(stats.elapsed, 2),
            chars=self.saved,
        )
        with store_lock(path):
            state = load(path)
            state["tasks"] = (state["tasks"] + [row])[-100:]
            skills = state["skills"]
            for k, (a, ok) in self.examples.items():
                s = skills.setdefault(k, dict(args=a, passes=0, active=False))
                s["samples"] = (s.get("samples", []) + [[a, bool(ok and reason == "completed")]])[
                    -4:
                ]
                if not ok:
                    s.update(passes=0, active=False)
                elif reason == "completed":
                    s["passes"] += 1
                    if s["passes"] >= 2 and not s.get("disabled") and not validate(s, a):
                        from .offline_recipe import build

                        if not s.get("program"):
                            s["program"] = build(path, k, a).name
                        s["active"] = True
            while len(skills) > 128:
                victim = next(
                    (key for key, v in skills.items() if not v["active"] and not v.get("disabled")),
                    None,
                )
                if victim is None:
                    break
                del skills[victim]
            atomic_write_json(path, state)


def command(config, text, execute):
    if text == "任务用量":
        rows = load(statefile(config))["tasks"][-10:]
        return (
            "\n".join(
                f"{r['at']} {r['status']} · {r['calls']} 次主请求 · 已知输入/输出 {r['inp']}/{r['out']} · 用量缺失 {r['missing']} 次 · 缓存 {r['cache'] if r['cache'] is not None else '未知'} · {r['seconds']}s · 请求缩减 {r['chars']} 字符"
                for r in reversed(rows)
            )
            or "暂无任务记录"
        )
    if text != "离线技能" and not text.startswith("离线技能 "):
        return None
    path = statefile(config)
    with store_lock(path):
        state = load(path)
        skills = state["skills"]
        if text == "离线技能":
            return (
                "\n".join(
                    f"{k} 列目录 {v['args']} · {'启用' if v['active'] else '停用' if v.get('disabled') else '待验证'}"
                    for k, v in skills.items()
                    if v["passes"] >= 2
                )
                or "暂无技能，两个独立完成轮次成功列出同一目录后生成。"
            )
        parts = text.split()
        if len(parts) != 3 or parts[1] not in ("批准", "运行", "停用"):
            return "用法：离线技能 批准/运行/停用 编号"
        action, k = parts[1:]
        s = skills.get(k)
        if not s or s["passes"] < 2:
            return "无有效候选"
        args = candidate("list_dir", s["args"])
        if not args or sid(args) != k:
            return "参数校验失败"
        if action == "批准":
            error = validate(s, args)
            if error:
                return error
        if action != "运行":
            s["disabled"] = action == "停用"
            s["active"] = action == "批准"
            atomic_write_json(path, state)
            return "已启用" if s["active"] else "已停用"
        if not s["active"]:
            return "请先批准"
    result = execute("list_dir", args)
    from .offline_recipe import accepted

    try:
        valid = not result.is_error and accepted(config, args, result.content)
    except OSError:
        valid = False
    if not valid:
        with store_lock(path):
            state = load(path)
            if k in state["skills"]:
                state["skills"][k].update(active=False, passes=0)
                atomic_write_json(path, state)
    return result.content if valid or result.is_error else "目录结果未通过验收，技能已停用。"


def validate(s, args):
    samples = s.get("samples", [])[-2:]
    if len(samples) != 2 or not all(
        ok and candidate("list_dir", sample) == args for sample, ok in samples
    ):
        return "最近两轮样本未通过回放"
    if any(
        candidate(tool, invalid)
        for tool, invalid in [
            ("list_dir", dict(args, depth=5)),
            ("list_dir", dict(args, path="..")),
            ("run_command", args),
        ]
    ):
        return "反例验证失败"


def is_shortcut(text):
    return bool(re.match(r'^@(scan|check)(?:\s|$)', text.strip()))


def shortcut(config, text, execute):
    from .tools.base import ToolResult

    text = text.strip()
    if not re.match(r'^@(scan|check)(?:\s|$)', text):
        return None
    if text == '@check':
        py = './.venv/bin/python' if (Path(config.workspace) / '.venv/bin/python').is_file() else 'python'
        steps = [('编译', f'{py} -m compileall -q src'), ('测试', f'{py} -m pytest -q')]
    else:
        match = re.fullmatch(r'@scan(?: +([\w-]+(?:/[\w-]+)*|\.))?', text)
        if not match:
            return ToolResult('用法：@scan [相对目录] 或 @check', is_error=True)
        folder = match[1] or '.'
        root = Path(config.workspace).resolve()
        target = (root / folder).resolve()
        if not target.is_relative_to(root) or not target.is_dir():
            return ToolResult('目录不存在或超出工作区', is_error=True)
        # Count locally before shell output truncation; propagate traversal errors.
        cmd = ("python -I -c 'import os,sys; "
               "print(sum(len(files) for _,_,files in os.walk(sys.argv[1], "
               "onerror=lambda e: sys.exit(str(e)))))' ./" + folder)
        steps = [('统计', cmd)]

    for label, cmd in steps:
        result = execute('run_command', {'command': cmd})
        if result.is_error or getattr(result, 'exit_code', 0):
            return ToolResult(f'{label}失败：{result.content[-1200:]}', is_error=True)
    output = result.content.removesuffix('[退出码 0]').strip()
    if label == '统计':
        if not output.isdecimal():
            return ToolResult('统计结果异常', is_error=True)
        return ToolResult(f'{folder}：{output} 个文件')
    return ToolResult('编译、测试通过。' + (output.splitlines()[-1][:200] if output else ''))


def automatic(config, text, execute):
    if text.rstrip("。？?") in ("项目成本", "项目花了多少钱", "项目总用量", "项目总成本"):
        from .project_cost import report

        return report(config)
    text = text.strip().rstrip("。？?！!")
    if handoff.enabled():
        count = re.fullmatch(r'(?:帮我|请)?(?:统计|数一下|看看)?\s*(当前目录|工作区|项目目录|[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*)\s*(?:目录)?(?:下|里|里面)?(?:一共|总共)?(?:有多少个?文件|的文件总数)', text)
        if count:
            folder = count[1] if count[1].isascii() else '.'
            result = execute('run_command', {'command': '@scan ' + folder})
            return result.content.removeprefix('[interceptor_success] ') + ('（含子目录）' if not result.is_error else '')
    if text in ("上次做到哪了", "上次做到哪儿了", "上次进度", "上次做了什么", "上次做到哪里了"):
        return (handoff.load(config) or "暂无交接。") if handoff.enabled() else "交接已关闭。"
    if text in (
        "这次用了多少token",
        "上次用了多少token",
        "最近用了多少token",
        "看看用量",
    ) or text.lower() in ("上次用了多少 token", "这次用了多少 token"):
        report = command(config, "任务用量", execute)
        return report if "最近" in text or text == "看看用量" else report.splitlines()[0]
    if text in ("学会了什么", "有哪些离线技能", "你学会了什么"):
        return command(config, "离线技能", execute)
    match = re.fullmatch(
        r"(?:帮我|请)?(?:看看|查看|列出|看下|看一下)\s*(?:(当前|项目|工作区)|([\w-]+(?:/[\w-]+)*))?\s*(?:的)?目录(?:结构)?(?:\s*([12])层)?",
        text,
    )
    if not match:
        return None
    args = candidate("list_dir", dict(path=match[2] or ".", depth=int(match[3] or 1)))
    if not args:
        return None
    k = sid(args)
    s = load(statefile(config))["skills"].get(k)
    if not s or not s.get("active") or s.get("disabled") or s["args"] != args:
        return None
    return command(config, "离线技能 运行 " + k, execute)
