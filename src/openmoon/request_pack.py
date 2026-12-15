"""Lossless structural reductions for outgoing requests, not stored messages."""

import json
import re
from itertools import groupby


def group_search(text):
    lines = text.split("\n")
    matches = [re.fullmatch(r"([^:\t\n]+):([0-9]+:\t.*)", line) for line in lines]
    if not all(matches):
        return text
    out = []
    for path, group in groupby(matches, key=lambda m: m[1]):
        out.append(path + ":")
        out.extend(m[2] for m in group)
    packed = "\n".join(out)
    return packed if len(packed) * 5 < len(text) * 4 else text


def _unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate key")
    return d


def arguments(value):
    if not isinstance(value, str) or len(value) < 80:
        return value
    try:
        obj = json.loads(value, object_pairs_hook=_unique)
        if not isinstance(obj, dict):
            return value
        result = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        result.encode("utf-8")
        return result if len(result) + 8 < len(value) else value
    except (ValueError, RecursionError, OverflowError):
        return value


def pack(sent):
    calls = {}
    for i, msg in enumerate(sent):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            batch = []
            for c in msg["tool_calls"]:
                fn = c.get("function") or {}
                if c.get("id"):
                    calls[c["id"]] = fn.get("name")
                raw = fn.get("arguments")
                short = arguments(raw)
                if short != raw:
                    c = dict(c, function=dict(fn, arguments=short))
                batch.append(c)
            if batch != msg["tool_calls"]:
                sent[i] = dict(msg, tool_calls=batch)
        elif msg.get("role") == "tool" and calls.get(msg.get("tool_call_id")) == "grep_search":
            content = msg.get("content")
            if (
                isinstance(content, str)
                and len(content) > 256
                and not content.startswith("[model_tool_error]")
            ):
                packed = group_search(content)
                if packed != content:
                    sent[i] = dict(msg, content=packed)
    return sent


def savings(before, after):
    def size(msg):
        text = msg.get("content")
        total = len(text) if isinstance(text, str) else 0
        for c in msg.get("tool_calls") or []:
            value = (c.get("function") or {}).get("arguments")
            if isinstance(value, str):
                total += len(value)
        return total

    return sum(size(a) - size(b) for a, b in zip(before, after) if a is not b)
