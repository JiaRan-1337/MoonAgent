"""Per-profile query aliases; persist pairs, never the whole input."""

import re, json
from .storage import store_lock, atomic_write_json
from .profile import episodes_path


def path(cfg):
    return episodes_path(cfg).with_name("query_aliases.json")


def load(p):
    try:
        return json.loads(p.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}


def observe(cfg, text):
    if len(text) > 512:
        return
    text = text.strip().casefold()
    pair = re.fullmatch(
        r"(?:以后|我说的|我说)?[「“]?([a-z一-鿿]{2,14})[」”]?\s*(?:指的是|就是指|是指|也叫|打错了，应该是)\s*[「“]?([a-z一-鿿]{2,14})[」”]?[。！! ]*",
        text,
    )
    pairs = {}
    if pair and not any(x in text for x in ("不是", "不等于", "不要")):
        pairs[pair[1]] = pair[2]
    tokens = set(re.findall(r"(?<![a-z0-9_])[a-z]{5,14}(?![a-z0-9_])", text))
    if tokens and not pair:
        from .symbolic_memory import _index

        db = episodes_path(cfg)
        if not db.exists():
            return
        st = db.stat()
        data, _ = _index(db, (st.st_ino, st.st_mtime_ns, st.st_size))
        vocab = {
            w
            for ep in data
            for tag in ep.get("tags", [])
            for w in re.findall(r"[a-z]{5,14}", tag.casefold())
        }
        for w in tokens - vocab:
            choices = {w[:i] + w[i + 1] + w[i] + w[i + 2 :] for i in range(len(w) - 1)} & vocab
            if len(choices) == 1:
                pairs[w] = choices.pop()
    if not pairs:
        return
    p = path(cfg)
    with store_lock(p):
        state = load(p)
        for a, b in pairs.items():
            if a == b:
                continue
            old = state.get(a, {})
            if old.get("explicit") and not pair:
                continue
            count = old.get("count", 0) if old.get("target") == b else 0
            state[a] = dict(target=b, count=2 if pair else min(count + 1, 2), explicit=bool(pair))
        atomic_write_json(p, dict(list(state.items())[-512:]))


def expand(cfg, q, words):
    for a, v in load(path(cfg)).items():
        if v["count"] < 2:
            continue
        b = v["target"]
        for key, val in ((a, b), (b, a)):
            if key in words if key.isascii() else key in q:
                words.add(val)
