"""Prompt-only filtering; never mutate long-term storage."""

import math, re
from difflib import SequenceMatcher


from threading import Lock, Thread
from time import monotonic
from collections import OrderedDict

_ready = OrderedDict()
_lock = Lock()
_busy = False
_retry_at = 0.0


def _warm(texts):
    global _busy, _retry_at
    raw = None
    try:
        from .tools.deep_memory import _embed_batch

        raw = _embed_batch(list(texts))
        if (
            raw
            and len(raw) == len(texts)
            and all(v and all(math.isfinite(x) for x in v) and any(v) for v in raw)
        ):
            with _lock:
                _ready[texts] = raw
                if len(_ready) > 8:
                    _ready.popitem(last=False)
            return
    except Exception:
        pass
    finally:
        with _lock:
            if texts not in _ready:
                _retry_at = monotonic() + 60
            _busy = False


def vectors(texts):
    global _busy
    with _lock:
        raw = _ready.get(texts)
        if raw is None and not _busy and monotonic() >= _retry_at:
            _busy = True
            Thread(target=_warm, args=(texts,), daemon=True).start()
    if not raw:
        # Offline fallback: normalized character bigrams over synonym concepts.
        from collections import Counter

        rows = []
        for text in texts:
            for left, right in [
                ("运行任务", "执行任务"),
                ("自动化处理", "自动处理"),
                ("尽可能", "尽量"),
                ("优先使用", "优先采用"),
                ("减少开销", "降低开销"),
            ]:
                text = text.replace(left, right)
            rows.append(Counter(zip(text, text[1:])))
        keys = set().union(*rows)
        raw = [[row[k] for k in keys] for row in rows]
    result = []
    for v in raw:
        norm = math.sqrt(sum(y * y for y in v))
        result.append(tuple(x / norm for x in v))
    return result


def signature(s):
    return re.findall(
        r"[a-zA-Z0-9_./-]+|不|禁止|无|没|别|否|拒绝|开启|关闭|启用|停用|允许|仅|必须|增加|减少|降低|提高|删除|保留|前|后|先|再|去掉|上限|下限|从|到|[<>≤≥]",
        s,
    )


def filter_block(block, embed=None):
    lines = block.split("\n")
    entries = []
    for i, line in enumerate(lines):
        m = re.match(r"^- (\[[^]]+\])\s*(.+?)(?:\s+· \d{4}-.*)?$", line)
        if m and 10 <= len(m[2]) <= 512:
            entries.append((i, m[1], m[2]))
    if not 2 <= len(entries) <= 32:
        return block
    try:
        vec = (embed or vectors)(tuple(t for _, _, t in entries))
        drop = set()
        for j, (i, tag, t) in enumerate(entries):
            for k, (idx, cat, other) in enumerate(entries[:j]):
                if idx in drop or tag != cat or signature(t) != signature(other):
                    continue
                if SequenceMatcher(None, t, other).ratio() < 0.65:
                    continue
                if sum(x * y for x, y in zip(vec[j], vec[k], strict=True)) >= 0.985:
                    drop.add(i)
                    break
        return "\n".join(line for i, line in enumerate(lines) if i not in drop)
    except Exception:
        return block
