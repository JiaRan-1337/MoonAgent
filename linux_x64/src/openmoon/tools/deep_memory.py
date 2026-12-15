"""深记忆检索 —— 跨全部历史对话的片段搜索。

`recall` 只在 episodes.json 里翻（那是压缩过的一条条记忆），
这个工具翻的是**原始对话**：contexts/*/messages.json（每次关窗的快照）、
sessions/*.json（正在进行的会话）、mem/*.txt（符号记忆）、episodes.json。

打分用 BM25（中文按 2-gram 切），再乘一个时间衰减——越近的事越容易被
想起来，和人的记忆一个道理。

设计目标只有一个：snow 记不清的时候，能自己伸手去翻，而不是瞎猜。
"""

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
    import numpy as np

from .base import Tool, ToolContext, ToolError, ToolResult

# 索引最多吃多少个快照文件（再多就是翻垃圾，太慢）
MAX_SNAPSHOTS = 400
# 单条片段最长保留多少字（太长的消息截断，别把上下文撑爆）
MAX_SNIPPET = 600


# ---------------------------------------------------------------------------
# 分词：中文 2-gram + 英文/数字整词
# ---------------------------------------------------------------------------
#: 虚词表：查询里这些词对"想起来"没帮助，还会把噪声全捞上来。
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

#: 虚字：任何含这些字的 bigram 都只值 0.25 分（"是干""嘛的"这种噪声）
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


# ---------------------------------------------------------------------------
# 语料收集
# ---------------------------------------------------------------------------
def _dirs(config) -> list[Path]:
    from .. import config as cfgmod

    root = Path(cfgmod.CONFIG_DIR).parent
    bases = [
        Path(cfgmod.CONFIG_DIR),
        Path(cfgmod.SESSIONS_DIR),
        root / "contexts",
        root / "mem",
    ]
    for extra in getattr(config, "extra_memory_roots", None) or []:
        base = Path(extra).expanduser()
        bases.extend(
            [base / "config", base / "sessions", base / "contexts", base / "mem"]
        )
    return [p for p in bases if p.is_dir()]


def _collect(config) -> list[Doc]:
    docs: list[Doc] = []
    seen: set[str] = set()

    for base in _dirs(config):
        if not base.is_dir():
            continue

        # ---- 1. contexts/*/messages.json ----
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

        # ---- 2. sessions/*.json（会话存档）----
        if base.name == "sessions":
            for f in sorted(
                base.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
            )[:MAX_SNAPSHOTS]:
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                msgs = data.get("messages") if isinstance(data, dict) else data
                if not isinstance(msgs, list):
                    continue
                for m in msgs:
                    _absorb(docs, seen, m, f.stat().st_mtime, f"session:{f.name}")

        # ---- 3. episodes.json（长期记忆）----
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

        # ---- 4. mem/*.txt（符号记忆）----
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


# ---------------------------------------------------------------------------
# BM25 + 时间衰减
# ---------------------------------------------------------------------------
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
        # 最近这几分钟的话就是"现在这轮"本身，检索它会自我强化，得排掉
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
        # 时间衰减：半年内的记忆基本不打折，越老越淡
        age_days = max(0.0, (now - doc.ts) / 86400) if doc.ts else 365.0
        recency = 1.0 / (1.0 + age_days / 180.0)
        scored.append((score * (0.75 + 0.5 * recency), doc))

    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[:limit]


# ---------------------------------------------------------------------------
# 语义检索：本地 nomic-embed-text + 向量缓存
# ---------------------------------------------------------------------------
EMBED_MODEL = "nomic-embed-text"
EMBED_URL = "http://127.0.0.1:11434/api/embed"
_BATCH = 24


def _key(text: str) -> str:
    import hashlib

    return hashlib.sha256(
        (EMBED_MODEL + "\0" + text).encode("utf-8", "ignore")
    ).hexdigest()


def _cache_path() -> Path:
    from .. import config as cfgmod

    return Path(cfgmod.CONFIG_DIR).parent / "embed_cache.npz"


def _embed_batch(texts: list[str]) -> "list[list[float]] | None":
    import urllib.request

    payload = json.dumps(
        {
            "model": EMBED_MODEL,
            "input": texts,
            # 走 CPU：显存得留给 snow 本体，embedding 这点活不值当抢
            "options": {"num_gpu": 0},
            "keep_alive": "2m",
        }
    ).encode()
    req = urllib.request.Request(
        EMBED_URL, data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
    except Exception:  # noqa: BLE001 - 没装模型 / 服务没开就降级
        return None
    vecs = data.get("embeddings")
    return vecs if isinstance(vecs, list) and len(vecs) == len(texts) else None


def _load_vectors() -> dict[str, "np.ndarray"]:
    import numpy as np

    path = _cache_path()
    if not path.is_file():
        return {}
    try:
        with np.load(path, allow_pickle=False) as data:
            keys = list(data["keys"])
            vecs = data["vecs"]
        return {str(k): vecs[i] for i, k in enumerate(keys)}
    except Exception:  # noqa: BLE001
        return {}


def _save_vectors(store: dict[str, "np.ndarray"]) -> None:
    import numpy as np

    try:
        keys = list(store.keys())
        vecs = np.array([store[k] for k in keys], dtype=np.float32)
        import tempfile, os
        from ..storage import store_lock

        with store_lock(_cache_path()):
            fd, tmp = tempfile.mkstemp(suffix=".npz", dir=_cache_path().parent)
            try:
                with os.fdopen(fd, "wb") as out:
                    np.savez_compressed(out, keys=np.array(keys), vecs=vecs)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, _cache_path())
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
    except Exception:  # noqa: BLE001
        pass


def _ensure_vectors(docs: list[Doc]) -> dict[str, "np.ndarray"]:
    import numpy as np

    store = _load_vectors()
    missing: list[tuple[str, str]] = []
    for d in docs:
        k = _key(d.text)
        if k not in store:
            missing.append((k, d.text))
    if not missing:
        return store

    added = 0
    # Index new material incrementally. A query never blocks on the whole archive.
    for i in range(0, min(len(missing), _BATCH), _BATCH):
        chunk = missing[i : i + _BATCH]
        vecs = _embed_batch([t for _k, t in chunk])
        if vecs is None:
            break  # 没有 embedding 服务，就用已有的（可能空）
        for (k, _t), v in zip(chunk, vecs):
            store[k] = np.asarray(v, dtype=np.float32)
        added += len(chunk)
    if added:
        _save_vectors(store)
    return store


def _vector_scores(docs: list[Doc], query: str) -> dict[int, float]:
    """余弦相似度，返回 {doc 下标: 0~1}。模型不可用时返回空字典。"""
    import numpy as np

    store = _ensure_vectors(docs)
    qv = _embed_batch([query])
    if not qv:
        return {}
    q = np.asarray(qv[0], dtype=np.float32)
    qn = np.linalg.norm(q) or 1.0
    mat = []
    idx = []
    for i, d in enumerate(docs):
        v = store.get(_key(d.text))
        if v is None:
            continue
        mat.append(v)
        idx.append(i)
    if not mat:
        return {}
    M = np.vstack(mat)
    denom = np.linalg.norm(M, axis=1) * qn
    denom = np.where(denom == 0, 1.0, denom)
    sims = (M @ q) / denom
    return {i: float(s) for i, s in zip(idx, sims)}


def hybrid_search(
    docs: list[Doc],
    query: str,
    limit: int,
    *,
    now: float = 0.0,
    exclude_after: float = 0.0,
    use_vectors: bool = True,
) -> list[tuple[float, Doc]]:
    """BM25 + 向量语义，用 RRF 融合。

    小模型问"IceAura 是干嘛的"时，BM25 只会捞到含"IceAura"这个字样的短句；
    向量能捞到"0tick 出水"那种意思对但字不对的段落。两个一起用才像个记性。
    """
    if exclude_after:
        docs = [d for d in docs if not d.ts or d.ts < exclude_after]
    if not docs:
        return []

    lex = bm25_search(docs, query, limit * 6, now=now)
    lex_rank = {id(d): i for i, (_s, d) in enumerate(lex)}

    sem_rank: dict[int, int] = {}
    if use_vectors:
        try:
            sims = _vector_scores(docs, query)
        except Exception:  # noqa: BLE001 - 向量检索挂了就退回纯 BM25
            sims = {}
        if sims:
            ordered = sorted(sims.items(), key=lambda kv: kv[1], reverse=True)[
                : limit * 6
            ]
            sem_rank = {
                id(docs[i]): r for r, (i, _s) in enumerate(ordered) if sims[i] > 0.3
            }

    if not lex_rank and not sem_rank:
        return []

    k = 60
    fused: dict[int, float] = {}
    doc_by_id: dict[int, Doc] = {}
    for _s, d in lex:
        fused[id(d)] = fused.get(id(d), 0.0) + 1.0 / (k + lex_rank[id(d)])
        doc_by_id[id(d)] = d
    for did, r in sem_rank.items():
        fused[did] = fused.get(did, 0.0) + 1.0 / (k + r)
        if did not in doc_by_id:
            for d in docs:
                if id(d) == did:
                    doc_by_id[did] = d
                    break

    now = now or time.time()
    out: list[tuple[float, Doc]] = []
    for did, score in fused.items():
        d = doc_by_id.get(did)
        if d is None:
            continue
        age_days = max(0.0, (now - d.ts) / 86400) if d.ts else 365.0
        recency = 1.0 / (1.0 + age_days / 180.0)
        out.append((score * (0.8 + 0.4 * recency), d))
    out.sort(key=lambda x: x[0], reverse=True)
    return out[:limit]


# ---------------------------------------------------------------------------
# 工具入口
# ---------------------------------------------------------------------------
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
    hits = hybrid_search(docs, query, limit)
    if not hits:
        return ToolResult(f"翻遍了 {len(docs)} 条旧对话，没有和「{query}」沾边的。")

    lines = [f"翻到 {len(hits)} 条（共扫了 {len(docs)} 条）："]
    for score, doc in hits:
        when = (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(doc.ts))
            if doc.ts
            else "时间不明"
        )
        who = {"user": "用户", "assistant": "我", "note": "笔记"}.get(
            doc.role, doc.role
        )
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
