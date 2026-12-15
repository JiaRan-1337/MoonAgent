from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .storage import atomic_write_json, locked_store


def _profile_dir(config=None) -> Path:
    from .config import CONFIG_DIR

    return CONFIG_DIR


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
        raise RuntimeError(f"记忆文件无法读取，已停止写入以保护原始数据: {path}") from exc


def save_episodes(episodes: list[dict], config=None) -> None:
    path = episodes_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"version": 1, "episodes": episodes[-MAX_EPISODES:]})


def _next_memory_id(episodes: list[dict]) -> str:

    existing = {e.get("id") for e in episodes}
    base = int(time.time() * 1000)
    for attempt in range(1000):
        candidate = f"ep{(base + attempt) % 10_000_000:07d}"
        if candidate not in existing:
            return candidate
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

    content = (content or "").strip()
    if not content:
        raise ValueError("记忆内容为空")
    if kind not in EPISODE_KINDS:
        kind = "fact"

    episodes = load_episodes(config)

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

    import hashlib

    return hashlib.sha256(
        json.dumps(entry, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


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
    atomic_write_json(episodes_path(config), {"version": 1, "episodes": episodes})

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
        return sorted(episodes, key=lambda e: (-e.get("importance", 3), -e.get("ts", 0)))[:limit]
    terms = re.findall(r"[\w-]+", query.lower())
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
