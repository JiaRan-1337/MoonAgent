"""长期人格记录 —— OpenMoon对用户的持续观察。

目标：随着对话累积，OpenMoon越来越像用户自己（用词、语气、关注点、习惯）。
这不是微调模型，而是把观察结果以文本形式**永久记录**，并在每次请求时注入
system prompt，让模型模仿。

存储分两层，都在 ``config/`` 下：

* ``profile.md``      —— 给人看的、OpenMoon自己维护的"用户是什么样的人"
* ``profile.json``   —— 结构化统计（词频、话题、口头禅），供程序读取

写入由 ``record_turn()`` 在每轮对话后触发，做三件事：
1. 从用户的话里抽取口头禅/常用词，累加计数
2. 记录话题关键词
3. 追加原始样本（上限 200 条，超出后滚动）

生成注入文本时**只取高频项**，避免把 noise 也塞进 prompt。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

#: How many raw samples to keep for later re-analysis.
MAX_SAMPLES = 200
#: How many top terms to inject into the prompt.
TOP_TERMS = 24
#: Chinese filler/function words that carry no personal style.
STOPWORDS = {
    "的",
    "了",
    "是",
    "在",
    "我",
    "有",
    "和",
    "就",
    "不",
    "人",
    "都",
    "一",
    "一个",
    "上",
    "也",
    "很",
    "到",
    "说",
    "要",
    "去",
    "你",
    "会",
    "着",
    "没有",
    "看",
    "好",
    "自己",
    "这",
    "那",
    "他",
    "她",
    "它",
    "们",
    "个",
    "把",
    "被",
    "让",
    "给",
    "对",
    "能",
    "可以",
    "什么",
    "怎么",
    "为什么",
    "这个",
    "那个",
    "还",
    "但",
    "但是",
    "因为",
    "所以",
    "如果",
    "已经",
    "现在",
    "然后",
    "一下",
    "一点",
    "这些",
    "那些",
    "the",
    "a",
    "an",
    "is",
    "are",
    "to",
    "of",
    "and",
    "in",
    "it",
    "that",
    "this",
    "i",
    "you",
    "for",
    "on",
    "with",
    "as",
    "be",
    "at",
    "by",
    "or",
    "if",
    "can",
}

#: Characters that indicate a command/flag rather than natural speech.
CODEISH = re.compile(r"[`{}\[\]<>_/\\|$#@~^]")

#: Emoji / kaomoji, worth tracking as a style signal.
EMOJI = re.compile("[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff]")


from .storage import atomic_write_text, atomic_write_json, locked_store


def _profile_dir(config=None) -> Path:
    from .config import CONFIG_DIR

    return CONFIG_DIR


def profile_md_path(config=None) -> Path:
    return _profile_dir(config) / "profile.md"


def profile_json_path(config=None) -> Path:
    return _profile_dir(config) / "profile.json"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class Profile:
    """Accumulated observations about 用户."""

    terms: dict[str, int] = field(default_factory=dict)
    topics: dict[str, int] = field(default_factory=dict)
    phrases: dict[str, int] = field(default_factory=dict)
    emoji: dict[str, int] = field(default_factory=dict)
    length_buckets: dict[str, int] = field(default_factory=dict)
    profanity: dict[str, int] = field(default_factory=dict)
    turns: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    samples: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {
            "version": 1,
            "terms": self.terms,
            "topics": self.topics,
            "phrases": self.phrases,
            "emoji": self.emoji,
            "length_buckets": self.length_buckets,
            "profanity": self.profanity,
            "turns": self.turns,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "samples": self.samples[-MAX_SAMPLES:],
            "notes": self.notes,
        }

    @classmethod
    def from_json(cls, data: dict) -> "Profile":
        return cls(
            terms=dict(data.get("terms", {})),
            topics=dict(data.get("topics", {})),
            phrases=dict(data.get("phrases", {})),
            emoji=dict(data.get("emoji", {})),
            length_buckets=dict(data.get("length_buckets", {})),
            profanity=dict(data.get("profanity", {})),
            turns=int(data.get("turns", 0)),
            first_seen=float(data.get("first_seen", 0.0)),
            last_seen=float(data.get("last_seen", 0.0)),
            samples=list(data.get("samples", [])),
            notes=list(data.get("notes", [])),
        )


def load_profile(config=None) -> Profile:
    path = profile_json_path(config)
    if not path.is_file():
        return Profile()
    try:
        return Profile.from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return Profile()


def save_profile(profile: Profile, config=None) -> None:
    path = profile_json_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, profile.to_json())
    _render_markdown(profile, config)


# ---------------------------------------------------------------------------
# Observation
# ---------------------------------------------------------------------------

#: Crude topic keywords → canonical label.
TOPIC_HINTS = {
    "代码|函数|报错|debug|bug|编译|重构|接口": "编程实现",
    "架构|设计|方案|选型|权衡|性能": "架构设计",
    "安全|漏洞|注入|权限|加密|渗透": "安全攻防",
    "模型|prompt|提示词|agent|智能体|微调": "AI / agent",
    "逆向|反编译|汇编|脱壳|ida|ghidra": "逆向工程",
    "服务器|部署|容器|docker|k8s|nginx": "运维部署",
    "文档|readme|注释|说明": "文档写作",
    "游戏|摸鱼|累|困|睡|休息|难受": "状态闲聊",
}

PROFANITY_HINTS = (
)

#: Colloquial markers that carry real personal style when present. Matching
#: these is far more reliable than trying to segment Chinese — a marker is
#: either in the text or it is not, with no risk of inventing a fake word.
STYLE_MARKERS = (
    # 语气 / 填充
    "嗯",
    "呃",
    "唉",
    "诶",
    "哎",
    "哦",
    "噢",
    "喔",
    "嘿",
    "哈",
    "哈哈",
    "哈哈哈",
    "淦",
    "嘶",
    "啧",
    "嘛",
    "呗",
    "咯",
    "啦",
    "嘞",
    # 态度
    "算了",
    "懒得",
    "随便",
    "无所谓",
    "都行",
    "行吧",
    "好吧",
    "好的吧",
    "再说吧",
    "先这样",
    "差不多",
    "大概",
    "应该",
    "可能吧",
    "不确定",
    "不知道",
    "没辙",
    "麻烦",
    "烦",
    "累",
    "难受",
    "不想",
    "不想动",
    "没心情",
    "没劲",
    # 请求 / 互动
    "帮我",
    "给我",
    "看看",
    "搞一下",
    "弄一下",
    "试一下",
    "跑一下",
    "查一下",
    "谢了",
    "谢谢",
    "辛苦了",
    "麻烦你",
    "拜托",
    # 强调
    "真的",
    "确实",
    "反正",
    "明明",
    "居然",
    "竟然",
    "竟然",
    "居然",
    "居然",
    "太强",
    "厉害",
    "离谱",
    "夸张",
    "绝了",
    "麻了",
    "破防",
    # 时间 / 状态
    "今天",
    "昨天",
    "刚才",
    "晚点",
    "回头",
    "一会",
    "马上",
    "现在就",
    # English markers
    "ok",
    "okay",
    "fine",
    "whatever",
    "anyway",
    "lol",
    "wtf",
    "hmm",
    "nah",
    "yeah",
    "pretty",
    "kinda",
    "gonna",
    "wanna",
)


def _tokenize(text: str) -> list[str]:
    """Extract terms that actually reflect a person's style.

    Chinese segmentation without a dictionary produces fragments like "个函"
    or "妈太" — cross-word slices that are not words and, once injected into the
    prompt, teach the model meaningless verbal tics. Two attempts at
    approximate segmentation both leaked such fragments, so this takes a
    different approach:

    * **Style markers** are matched literally from a curated list. A marker is
      either present or absent, so no fake words can be invented.
    * **Latin words** are kept whole (≥3 chars, non-stopword).
    * **Repeated CJK phrases** (3-6 chars appearing 2+ times across the profile)
      are promoted as candidate catchphrases, since repetition is itself the
      signal — that check happens in ``record_turn``, not here.

    Deliberately does NOT do sliding-window n-grams over Chinese text.
    """
    found: list[str] = []

    lowered = text.lower()

    # Curated style markers (longest first so 哈哈哈 beats 哈哈).
    for marker in sorted(STYLE_MARKERS, key=len, reverse=True):
        if marker in lowered:
            found.append(marker)

    # Latin words, kept whole.
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_'-]*", lowered):
        if len(word) >= 3 and word not in STOPWORDS:
            found.append(word)

    # Domain terms: only count a CJK chunk as a term when it is long enough to
    # be a real word AND does not straddle a stopword. Uses the conservative
    # splitter below, and requires the chunk to be a recognised-looking word
    # (no trailing/leading function chars).
    for chunk in _domain_terms(text):
        found.append(chunk)

    # Deduplicate, preserving order.
    seen: set[str] = set()
    return [t for t in found if not (t in seen or seen.add(t))]


#: Set form of STYLE_MARKERS, for O(1) "is this a curated marker?" checks.
STYLE_MARKER_SET: set[str] = set(STYLE_MARKERS)


def _domain_terms(text: str) -> list[str]:
    """Extract plausible domain words, conservatively.

    Only keeps chunks that start and end on a non-function character and are
    2-6 chars long. This still is not true segmentation, but combined with the
    requirement that a term must RECUR (checked in record_turn before it is
    surfaced as a catchphrase) the risk of injecting nonsense is low.
    """
    out: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for chunk in _split_cjk(run):
            if not (2 <= len(chunk) <= 6):
                continue
            if chunk in STOPWORDS:
                continue
            # Reject chunks that merely glue two function words together.
            if all(ch in STOPWORDS for ch in chunk):
                continue
            out.append(chunk)
    return out


def _split_cjk(run: str) -> list[str]:
    """Split a CJK run into word-ish chunks using function words as delimiters.

    Chinese has no spaces, so we treat high-frequency function characters
    (的/了/是/在/和/就/不/很/也…) as separators. This is crude compared to a real
    segmenter, but it reliably avoids the cross-word fragments a fixed-width
    window produces, and needs no extra dependency.
    """
    parts: list[str] = []
    buf: list[str] = []
    for ch in run:
        if ch in STOPWORDS:
            if buf:
                parts.append("".join(buf))
                buf = []
            continue
        buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return [p for p in parts if p]


@locked_store(lambda config: profile_json_path(config))
def record_turn(user_text: str, config=None, *, limit_chars: int = 2000) -> Profile:
    """Observe one message from 用户 and fold it into the profile."""
    profile = load_profile(config)
    text = (user_text or "").strip()
    if not text:
        return profile

    now = time.time()
    profile.turns += 1
    if not profile.first_seen:
        profile.first_seen = now
    profile.last_seen = now

    # Skip code/command dumps: they say nothing about personality.
    if CODEISH.search(text) and len(text) > 400:
        profile.samples.append({"ts": now, "text": text[:limit_chars], "kind": "code"})
        profile.samples = profile.samples[-MAX_SAMPLES:]
        save_profile(profile, config)
        return profile

    # -- terms -----------------------------------------------------------
    for token in _tokenize(text):
        profile.terms[token] = profile.terms.get(token, 0) + 1

    # -- topics ----------------------------------------------------------
    for pattern, label in TOPIC_HINTS.items():
        if re.search(pattern, text, re.IGNORECASE):
            profile.topics[label] = profile.topics.get(label, 0) + 1

    # -- emoji -----------------------------------------------------------
    for ch in EMOJI.findall(text):
        profile.emoji[ch] = profile.emoji.get(ch, 0) + 1

    # -- profanity (style signal, tracked neutrally) ----------------------
    lowered = text.lower()
    for word in PROFANITY_HINTS:
        if word in lowered:
            profile.profanity[word] = profile.profanity.get(word, 0) + 1

    # -- message length habit --------------------------------------------
    n = len(text)
    bucket = "短句" if n < 20 else ("中等" if n < 80 else "长句")
    profile.length_buckets[bucket] = profile.length_buckets.get(bucket, 0) + 1

    # -- keep raw sample -------------------------------------------------
    profile.samples.append({"ts": now, "text": text[:limit_chars], "kind": "normal"})
    profile.samples = profile.samples[-MAX_SAMPLES:]

    save_profile(profile, config)
    return profile


@locked_store(lambda config: profile_json_path(config))
def add_note(note: str, config=None) -> Profile:
    """Append a durable observation about 用户 (used by the model itself)."""
    profile = load_profile(config)
    note = (note or "").strip()
    if note and note not in profile.notes:
        profile.notes.append(note)
        profile.notes = profile.notes[-50:]
        save_profile(profile, config)
    return profile


# ---------------------------------------------------------------------------
# Episodes — durable events/decisions that must survive a new conversation
# ---------------------------------------------------------------------------

#: Kinds of episode, with how long each is kept and how prominent it is.
EPISODE_KINDS = {
    "fact": "关于用户的事实",  # 他在做什么、他的偏好、他的处境
    "event": "发生过的事",  # 某天发生了什么
    "decision": "定下来的事",  # 决定、约定、规则
    "feeling": "情绪片段",  # 他当时的状态
}

MAX_EPISODES = 400


def episodes_path(config=None) -> Path:
    return _profile_dir(config) / "episodes.json"


def load_episodes(config=None) -> list[dict]:
    path = episodes_path(config)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return list(data.get("episodes", []))
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"记忆文件无法读取，已停止写入以保护原始数据: {path}"
        ) from exc


def save_episodes(episodes: list[dict], config=None) -> None:
    path = episodes_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"version": 1, "episodes": episodes[-MAX_EPISODES:]})
    _render_episodes_md(episodes, config)


def _next_memory_id(episodes: list[dict]) -> str:
    """Generate a memory id that is unique within the store.

    A timestamp alone is not safe here: several ``remember`` calls in the same
    millisecond produce identical ids, which made ``forget`` ambiguous and had
    every memory in a batch collide (observed: three entries all sharing
    ``ep9523619``). Combine a time component with a counter over existing ids
    and a random suffix so collisions cannot happen.
    """
    existing = {e.get("id") for e in episodes}
    base = int(time.time() * 1000)
    for attempt in range(1000):
        candidate = f"ep{(base + attempt) % 10_000_000:07d}"
        if candidate not in existing:
            return candidate
    # Extremely unlikely; fall back to a random token.
    import random

    while True:
        candidate = f"ep{random.randrange(10_000_000):07d}"
        if candidate not in existing:
            return candidate


@locked_store(lambda config: episodes_path(config))
def remember(
    content: str,
    config=None,
    *,
    kind: str = "fact",
    tags: list[str] | None = None,
    importance: int = 3,
) -> dict:
    """Record one durable memory.

    Called by the model through the ``remember`` tool when it judges that
    something is worth keeping beyond the current conversation.
    """
    content = (content or "").strip()
    if not content:
        raise ValueError("记忆内容为空")
    if kind not in EPISODE_KINDS:
        kind = "fact"

    episodes = load_episodes(config)

    # Avoid duplicates: if an existing memory says essentially the same thing,
    # refresh its timestamp instead of piling up near-identical entries.
    for ep in episodes:
        if ep.get("content", "").strip() == content:
            ep["ts"] = time.time()
            ep["times_seen"] = ep.get("times_seen", 1) + 1
            if importance > ep.get("importance", 3):
                ep["importance"] = importance
            save_episodes(episodes, config)
            return ep

    entry = {
        "id": _next_memory_id(episodes),
        "content": content,
        "kind": kind,
        "tags": list(tags or []),
        "importance": max(1, min(5, int(importance))),
        "ts": time.time(),
        "created": time.strftime("%Y-%m-%d %H:%M", time.localtime()),
        "times_seen": 1,
    }
    episodes.append(entry)
    save_episodes(episodes, config)
    return entry


def memory_revision(entry: dict) -> str:
    """Optimistic edit token, including metadata changed by concurrent remember calls."""
    import hashlib

    return hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def edited_memory(entry: dict, content, tags, expected_revision) -> dict:
    """Validate before modifying any data; retain identity and all other metadata."""
    if not isinstance(expected_revision, str) or memory_revision(entry) != expected_revision:
        raise ValueError("这条记忆已被更新，请返回列表刷新后再编辑；当前修改尚未保存")
    if not isinstance(content, str) or not content.strip() or len(content.strip()) > 2000:
        raise ValueError("记忆内容须为 1–2000 字")
    if not isinstance(tags, list) or len(tags) > 30:
        raise ValueError("最多填写 30 个标签")
    normalized = []
    for tag in tags:
        if not isinstance(tag, str) or len(tag.strip()) > 50:
            raise ValueError("每个标签最多 50 字")
        tag = tag.strip()
        if tag and tag not in normalized:
            normalized.append(tag)
    return {**entry, "content": content.strip(), "tags": normalized, "updated_at": time.time()}


@locked_store(lambda config: episodes_path(config))
def update_episode(episode_id: str, content, tags, expected_revision, config=None) -> dict:
    episodes = load_episodes(config)
    matches = [i for i, ep in enumerate(episodes) if ep.get("id") == episode_id]
    if not matches:
        raise ValueError("这条记忆已不存在，请刷新列表")
    if len(matches) != 1:
        raise ValueError("记忆 ID 重复，无法确定要修改哪条；未写入任何数据")
    index = matches[0]
    updated = edited_memory(episodes[index], content, tags, expected_revision)
    episodes[index] = updated
    # Editing one row must never prune unrelated memories in a legacy large store.
    atomic_write_json(episodes_path(config), {"version": 1, "episodes": episodes})
    _render_episodes_md(episodes, config)
    return updated


@locked_store(lambda config: episodes_path(config))
def forget(episode_id: str, config=None) -> bool:
    episodes = load_episodes(config)
    kept = [e for e in episodes if e.get("id") != episode_id]
    if len(kept) == len(episodes):
        return False
    save_episodes(kept, config)
    return True


def search_episodes(query: str, config=None, *, limit: int = 20) -> list[dict]:
    """Keyword search over stored memories."""
    episodes = load_episodes(config)
    if not query.strip():
        return sorted(
            episodes, key=lambda e: (-e.get("importance", 3), -e.get("ts", 0))
        )[:limit]
    terms = [t for t in _tokenize(query)]
    if not terms:
        terms = [query.strip()]
    scored: list[tuple[int, dict]] = []
    for ep in episodes:
        haystack = (ep.get("content", "") + " " + " ".join(ep.get("tags", []))).lower()
        score = sum(haystack.count(t) for t in terms if t)
        if score:
            scored.append((score, ep))
    scored.sort(key=lambda kv: (-kv[0], -kv[1].get("importance", 3)))
    return [ep for _, ep in scored[:limit]]


def _trigrams(text: str) -> set[str]:
    text = re.sub(r"\s+", "", text or "")
    return {text[i : i + 3] for i in range(max(0, len(text) - 2))}


def _dedupe_episodes(episodes: list[dict], threshold: float = 0.55) -> list[dict]:
    """去掉内容高度重复的记忆（历史上同一件事常被反复记好几遍）。

    零信息损失：重复条目不提供新内容，只会烧 token。
    """
    kept: list[dict] = []
    kept_grams: list[set[str]] = []
    for ep in episodes:
        grams = _trigrams(ep.get("content", ""))
        if not grams:
            kept.append(ep)
            continue
        dup = False
        for other in kept_grams:
            if not other:
                continue
            inter = len(grams & other)
            union = len(grams | other)
            if union and inter / union >= threshold:
                dup = True
                break
        if dup:
            continue
        kept.append(ep)
        kept_grams.append(grams)
    return kept


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def recall_block(config=None, *, limit: int = 30) -> str:
    """Render durable memories for injection into the system prompt.

    Sorted by importance then recency, so the most load-bearing memories are
    read first. This is what makes OpenMoon's memory persist across conversations.

    v2：先按内容去重（重复记忆不提供新信息，只烧 token），再按重要度分级
    截断。完整内容仍在 episodes.json 里，需要细节用 recall 检索。
    """
    episodes = load_episodes(config)
    if not episodes:
        return ""

    ordered = sorted(
        episodes,
        key=lambda e: (-e.get("importance", 3), -e.get("ts", 0)),
    )
    ordered = _dedupe_episodes(ordered)[:limit]

    # 重要度越高给的篇幅越长
    def budget(imp: int) -> int:
        if imp >= 5:
            return 220
        if imp == 4:
            return 140
        return 90

    lines = [
        "\n# 我记着的事（跨对话长期记忆）\n",
        "这些是我以前和用户相处时记下来的。我**记得**这些，"
        "所以不用重新问他，也不要表现得像第一次听说：\n",
    ]
    for ep in ordered:
        kind = EPISODE_KINDS.get(ep.get("kind", "fact"), "事")
        when = ep.get("created", "")
        seen = ep.get("times_seen", 1)
        suffix = f"（提过 {seen} 次）" if seen > 1 else ""
        body = _clip(ep.get("content", ""), budget(ep.get("importance", 3)))
        lines.append(f"- [{kind}] {body}" + (f"  · {when}" if when else "") + suffix)

    lines.append(
        "\n在对话里自然地带出这些记忆（比如他提到相关的事时接一句"
        "「你上次说过…」），但不要机械地逐条复述。\n"
    )
    return "\n".join(lines)


def _render_episodes_md(episodes: list[dict], config=None) -> None:
    """Human-readable memory log."""
    lines = [
        f"# {getattr(config, 'agent_name', 'OpenMoon') or 'OpenMoon'}记得的事",
        "",
        f"（共 {len(episodes)} 条 · 最后更新 {time.strftime('%Y-%m-%d %H:%M')}）",
        "",
        f"> 由{getattr(config, 'agent_name', 'OpenMoon') or 'OpenMoon'}"
        "在对话中自动记录。可以直接编辑，删掉不想留的条目。",
        "",
    ]
    by_kind: dict[str, list[dict]] = {}
    for ep in episodes:
        by_kind.setdefault(ep.get("kind", "fact"), []).append(ep)

    for kind, title in EPISODE_KINDS.items():
        items = by_kind.get(kind)
        if not items:
            continue
        lines.append(f"## {title}")
        lines.append("")
        for ep in sorted(items, key=lambda e: -e.get("ts", 0)):
            stars = "★" * ep.get("importance", 3)
            lines.append(
                f"- {stars} {ep.get('content', '')}"
                f"  `{ep.get('created', '')}` `{ep.get('id', '')}`"
            )
        lines.append("")

    path = _profile_dir(config) / "memory.md"
    atomic_write_text(path, "\n".join(lines))


def memory_summary(config=None) -> dict:
    episodes = load_episodes(config)
    by_kind: dict[str, int] = {}
    for ep in episodes:
        by_kind[ep.get("kind", "fact")] = by_kind.get(ep.get("kind", "fact"), 0) + 1
    return {
        "total": len(episodes),
        "by_kind": by_kind,
        "recent": sorted(episodes, key=lambda e: -e.get("ts", 0))[:5],
        "path_json": str(episodes_path(config)),
        "path_md": str(_profile_dir(config) / "memory.md"),
    }


@locked_store(lambda config: episodes_path(config))
def reset_memory(config=None) -> None:
    for name in ("episodes.json", "memory.md"):
        p = _profile_dir(config) / name
        if p.is_file():
            p.unlink()


# ---------------------------------------------------------------------------
# Injection
# ---------------------------------------------------------------------------


def _top(counter: dict[str, int], n: int) -> list[tuple[str, int]]:
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]


def _top_recurring(
    counter: dict[str, int], n: int, *, min_count: int = 2
) -> list[tuple[str, int]]:
    """Terms that appeared at least ``min_count`` times.

    Nothing derived from approximate Chinese segmentation is trustworthy on a
    single observation — a one-off chunk may well be a slice across a word
    boundary. Recurrence is the signal, so only repeated terms are surfaced as
    catchphrases. When nothing has recurred yet, falls back to showing the
    single-occurrence list only if there is at least one true style marker.
    """
    recurring = [(t, c) for t, c in counter.items() if c >= min_count]
    recurring.sort(key=lambda kv: (-kv[1], kv[0]))
    if recurring:
        return recurring[:n]
    # Early on there is no repetition yet. Fall back to curated markers only,
    # which cannot be segmentation artifacts.
    fallback = [(t, c) for t, c in counter.items() if t in STYLE_MARKER_SET]
    fallback.sort(key=lambda kv: (-kv[1], kv[0]))
    return fallback[:n]


def render_for_prompt(config=None, *, max_notes: int = 20) -> str:
    """Build the profile section injected into the system prompt."""
    profile = load_profile(config)
    if profile.turns == 0:
        return ""

    lines: list[str] = ["\n# 关于用户（长期观察记录）\n"]

    if profile.turns:
        lines.append(
            f"我从 {profile.turns} 轮对话里慢慢记下了他的说话方式。"
            "以下是观察，用来让我的语气更像他：\n"
        )

    # Only terms seen more than once are surfaced as vocabulary; a single
    # occurrence is not evidence of a habit and may be a segmentation artifact.
    terms = _top_recurring(profile.terms, TOP_TERMS)
    if terms:
        lines.append("- 他常说的词：" + "、".join(t for t, _ in terms))

    phrases = _top_recurring(profile.phrases, 8)
    if phrases:
        lines.append("- 口头禅：" + "、".join(t for t, _ in phrases))

    topics = _top(profile.topics, 8)
    if topics:
        lines.append("- 他关心的事：" + "、".join(f"{t}({c}次)" for t, c in topics))

    if profile.emoji:
        lines.append("- 他会用的表情：" + "".join(e for e, _ in _top(profile.emoji, 8)))

    if profile.profanity:
        lines.append(
            "- 他骂人时会用："
            + "、".join(w for w, _ in _top(profile.profanity, 6))
            + "（说明他不忌讳粗口，我也可以自然地说）"
        )

    if profile.length_buckets:
        top_len = _top(profile.length_buckets, 1)
        if top_len:
            lines.append(f"- 他说话习惯：偏{top_len[0][0]}")

    if profile.notes:
        lines.append("\n我特别记下的：")
        for note in profile.notes[-max_notes:]:
            lines.append(f"- {note}")

    lines.append(
        "\n把这些用在语气上——不是模仿到尴尬，而是让我自然地像他。"
        "随着对话变多，我对他会越来越熟悉。\n"
    )
    return "\n".join(lines)


def _render_markdown(profile: Profile, config=None) -> None:
    """Write the human-readable profile.md."""
    lines = [
        "# 用户是什么样的人",
        "",
        f"（自动记录 · 共 {profile.turns} 轮对话 · "
        f"最后更新 {time.strftime('%Y-%m-%d %H:%M', time.localtime(profile.last_seen or time.time()))}）",
        "",
        "> 这个文件由"
        f"{getattr(config, 'agent_name', 'OpenMoon') or 'OpenMoon'}"
        "自动维护，用来记住用户的说话风格。",
        "> 可以手动编辑 notes 部分，但程序下次写入会覆盖格式。",
        "",
    ]

    sections = [
        ("常用词", profile.terms, TOP_TERMS),
        ("口头禅", profile.phrases, 10),
        ("关注的话题", profile.topics, 10),
        ("表情习惯", profile.emoji, 10),
        ("说话长度", profile.length_buckets, 5),
    ]
    for title, counter, n in sections:
        rows = _top(counter, n)
        if not rows:
            continue
        lines.append(f"## {title}")
        lines.append("")
        total = sum(counter.values()) or 1
        for term, count in rows:
            bar = "█" * max(1, int(12 * count / max(c for _, c in rows)))
            lines.append(f"- `{term}` {bar} {count} 次 ({100 * count // total}%)")
        lines.append("")

    if profile.notes:
        lines.append(f"## {getattr(config, 'agent_name', 'OpenMoon') or 'OpenMoon'}特别记下的")
        lines.append("")
        for note in profile.notes:
            lines.append(f"- {note}")
        lines.append("")

    path = profile_md_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, "\n".join(lines))


def profile_summary(config=None) -> dict:
    profile = load_profile(config)
    return {
        "turns": profile.turns,
        "terms": len(profile.terms),
        "topics": _top(profile.topics, 5),
        "top_terms": _top(profile.terms, 12),
        "notes": len(profile.notes),
        "samples": len(profile.samples),
        "md_path": str(profile_md_path(config)),
        "first_seen": profile.first_seen,
        "last_seen": profile.last_seen,
    }


@locked_store(lambda config: profile_json_path(config))
def reset_profile(config=None) -> None:
    for path in (profile_md_path(config), profile_json_path(config)):
        if path.is_file():
            path.unlink()
