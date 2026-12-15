from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

from .base import Tool, ToolContext, ToolError, ToolResult

MAX_SNAPSHOTS = 400
MAX_SNIPPET = 600


STOP_ZH = {
    "我",
    "你",
    "他",
    "她",
    "它",
    "的",
    "了",
    "是",
    "吗",
    "呢",
    "啊",
    "吧",
    "呀",
    "说",
    "跟",
    "和",
    "与",
    "也",
    "就",
    "都",
    "还",
    "在",
    "有",
    "个",
    "那",
    "这",
    "之前",
    "以前",
    "上次",
    "记得",
    "记不",
    "不得",
    "忘记",
    "忘了",
    "干什",
    "什么",
    "怎么",
    "为什",
    "告诉",
    "讲过",
    "提过",
    "那个",
    "这个",
    "我们",
    "你们",
    "他们",
    "一下",
    "一个",
    "那个",
    "干嘛",
    "你还",
    "是干",
    "嘛的",
    "是做",
    "是什",
    "么的",
    "怎么",
    "为什",
    "有没",
    "没有",
    "不是",
    "就是",
    "知道",
}

STOP_EN = {
    "the",
    "a",
    "an",
    "is",
    "are",
    "was",
    "were",
    "to",
    "of",
    "and",
    "in",
    "on",
    "for",
    "it",
    "that",
    "this",
    "you",
    "i",
    "me",
    "my",
}

STOP_CH = set("的了是我你他她它在和就也都还有这那个吗呢啊吧呀呢么什怎")


def tokenize_weighted(text: str, *, drop_stop: bool = False) -> list[tuple[str, float]]:
    """切成 (词, 权重)。

    英文/数字词算专有名词，权重 2.0——"iceaura" 比"干活"值钱得多。
    纯中文 bigram 权重 1.0，含虚字的降到 0.25。
    """
    raw = text or ""
    out: list[tuple[str, float]] = []
    for word in re.findall(r"[a-z0-9_]+", raw.lower()):
        if drop_stop and word in STOP_EN:
            continue
        out.append((word, 2.0))
    for run in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(run) == 1:
            if drop_stop and run in STOP_ZH:
                continue
            out.append((run, 1.0 if run not in STOP_CH else 0.2))
            continue
        for i in range(len(run) - 1):
            gram = run[i : i + 2]
            if drop_stop and gram in STOP_ZH:
                continue
            w = 0.25 if (gram[0] in STOP_CH or gram[1] in STOP_CH) else 1.0
            out.append((gram, w))
    return out


def tokenize(text: str, *, drop_stop: bool = False) -> list[str]:
    return [t for t, _ in tokenize_weighted(text, drop_stop=drop_stop)]


@dataclass
class Doc:
    ts: float
    source: str
    role: str
    text: str


def _dirs(config) -> list[Path]:
    from .. import config as cfgmod

    root = Path(cfgmod.CONFIG_DIR).parent
    bases = [
        Path(cfgmod.CONFIG_DIR),
        Path(cfgmod.SESSIONS_DIR),
        root / "contexts",
        root / "mem",
    ]
    return [p for p in bases if p.is_dir()]


def _collect(config) -> list[Doc]:
    docs: list[Doc] = []
    seen: set[str] = set()

    for base in _dirs(config):
        if not base.is_dir():
            continue

        ctx_dirs = (
            sorted(
                [p for p in base.glob("*") if p.is_dir()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:MAX_SNAPSHOTS]
            if base.name == "contexts"
            else []
        )
        for d in ctx_dirs:
            mf = d / "messages.json"
            if not mf.is_file():
                continue
            ts = _dir_ts(d)
            try:
                msgs = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(msgs, list):
                continue
            for m in msgs:
                _absorb(docs, seen, m, ts, f"context:{d.name}")

        if base.name == "sessions":
            for f in sorted(base.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[
                :MAX_SNAPSHOTS
            ]:
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                msgs = data.get("messages") if isinstance(data, dict) else data
                if not isinstance(msgs, list):
                    continue
                for m in msgs:
                    _absorb(docs, seen, m, f.stat().st_mtime, f"session:{f.name}")

        ep_file = base / "episodes.json"
        if ep_file.is_file():
            try:
                eps = json.loads(ep_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                eps = []
            items = eps if isinstance(eps, list) else eps.get("episodes", [])
            for ep in items:
                if not isinstance(ep, dict):
                    continue
                text = ep.get("content", "")
                if not text or text in seen:
                    continue
                seen.add(text)
                docs.append(
                    Doc(
                        ts=_parse_ts(ep.get("created")),
                        source=f"记忆:{ep.get('id', '?')}",
                        role=ep.get("kind", "fact"),
                        text=text,
                    )
                )

        if base.name == "mem":
            for f in base.glob("*.txt"):
                try:
                    text = f.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if text and text not in seen:
                    seen.add(text)
                    docs.append(
                        Doc(
                            ts=f.stat().st_mtime,
                            source=f"符号:{f.stem}",
                            role="note",
                            text=text,
                        )
                    )

    return docs


def _absorb(docs: list[Doc], seen: set[str], m, ts: float, source: str) -> None:
    if not isinstance(m, dict):
        return
    role = m.get("role", "")
    if role in ("system", "tool"):
        return
    text = m.get("content")
    if not isinstance(text, str) or not text.strip():
        return
    text = text.strip()[:MAX_SNIPPET]
    key = f"{role}|{text}"
    if key in seen:
        return
    seen.add(key)
    docs.append(Doc(ts=ts, source=source, role=role, text=text))


def _dir_ts(d: Path) -> float:
    meta = d / "meta.json"
    if meta.is_file():
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            if data.get("dumped_at"):
                return float(data["dumped_at"])
        except (OSError, ValueError, TypeError):
            pass
    try:
        return d.stat().st_mtime
    except OSError:
        return 0.0


def _parse_ts(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return time.mktime(time.strptime(value[:19], fmt))
            except ValueError:
                continue
    return 0.0


def bm25_search(
    docs: list[Doc],
    query: str,
    limit: int,
    *,
    now: float = 0.0,
    exclude_after: float = 0.0,
) -> list[tuple[float, Doc]]:
    q_weighted = tokenize_weighted(query, drop_stop=True) or tokenize_weighted(query)
    if not q_weighted:
        return []
    q_counts: Counter = Counter()
    for _t, _w in q_weighted:
        q_counts[_t] += _w

    if exclude_after:
        docs = [d for d in docs if not d.ts or d.ts < exclude_after]
    n = len(docs)
    if not n:
        return []
    doc_tokens = [tokenize_weighted(d.text) for d in docs]
    avgdl = sum(len(t) for t in doc_tokens) / n or 1.0

    df: Counter = Counter()
    for toks in doc_tokens:
        for t in {t for t, _ in toks}:
            df[t] += 1

    k1, b = 1.4, 0.75
    now = now or time.time()
    scored: list[tuple[float, Doc]] = []

    for doc, toks in zip(docs, doc_tokens):
        if not toks:
            continue
        tf: Counter = Counter()
        for t, w in toks:
            tf[t] += w
        score = 0.0
        for term, qn in q_counts.items():
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf[term] + k1 * (1 - b + b * len(toks) / avgdl)
            score += idf * (tf[term] * (k1 + 1) / denom) * qn
        if score <= 0:
            continue
        age_days = max(0.0, (now - doc.ts) / 86400) if doc.ts else 365.0
        recency = 1.0 / (1.0 + age_days / 180.0)
        scored.append((score * (0.75 + 0.5 * recency), doc))

    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[:limit]


def memory_search(
    ctx: ToolContext,
    query: str,
    limit: int = 8,
    days: int = 0,
) -> ToolResult:
    """Search every stored conversation fragment for a query."""
    query = (query or "").strip()
    if not query:
        raise ToolError("给个查询词")

    docs = _collect(ctx.config)
    if not docs:
        return ToolResult("翻了一遍，一个字的存档都没找到。")

    if days and days > 0:
        cutoff = time.time() - days * 86400
        docs = [d for d in docs if not d.ts or d.ts >= cutoff]

    limit = max(1, min(int(limit or 8), 30))
    hits = bm25_search(docs, query, limit)
    if not hits:
        return ToolResult(f"翻遍了 {len(docs)} 条旧对话，没有和「{query}」沾边的。")

    lines = [f"翻到 {len(hits)} 条（共扫了 {len(docs)} 条）："]
    for score, doc in hits:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(doc.ts)) if doc.ts else "时间不明"
        who = {"user": "用户", "assistant": "OpenMoon", "note": "笔记"}.get(doc.role, doc.role)
        text = doc.text.replace("\n", " ")
        if len(text) > 300:
            text = text[:300] + "…"
        lines.append(f"- [{when}][{who}] {text}  ({doc.source})")
    return ToolResult("\n".join(lines))


def build_deep_memory_tools() -> list[Tool]:
    return [
        Tool(
            name="memory_search",
            description=(
                "在全部历史对话、关窗快照、长期记忆里做全文检索，返回原始片段和时间。\n"
                "**记不清、拿不准、对方说「你忘了」「我们之前说过」的时候先用它。**\n"
                "不要凭印象瞎猜——查到了照着说，查不到就直说没查到。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "要查的关键词或短句，中文直接写，不用分词",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回几条，默认 8，最多 30",
                    },
                    "days": {
                        "type": "integer",
                        "description": "只查最近多少天，0=不限",
                    },
                },
                "required": ["query"],
            },
            handler=memory_search,
            aliases=["deep_recall", "搜索记忆", "翻记忆"],
        )
    ]
