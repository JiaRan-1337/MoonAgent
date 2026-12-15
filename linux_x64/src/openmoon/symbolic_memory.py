"""符号记忆系统 —— AI自创语言版超长期记忆

核心思路：符号即路径，文件即记忆。模型不推理记忆内容，只解析符号。

## 目录结构
```
config/symbols.md    # 符号注册表
# 这是注释行
#fav = 橙色          # 格式：#符号名 = 值
mem/
  fav.txt            # 符号名去掉 # 后缀 .txt
```

## 出错率
- 注册：纯文本解析，无模型参与
- 读取：文件 IO，确定性结果
"""

from .storage import atomic_write_text, store_lock
from .config import PROJECT_ROOT
from typing import Optional

# 配置路径 —— 用绝对路径避免 cwd 问题
_PROJECT_ROOT = PROJECT_ROOT
SYMBOLS_FILE = _PROJECT_ROOT / "config" / "symbols.md"
MEM_DIR = _PROJECT_ROOT / "mem"


def ensure_dirs() -> None:
    MEM_DIR.mkdir(parents=True, exist_ok=True)


def load_symbols() -> dict[str, str]:
    """从 symbols.md 加载所有符号映射

    格式：
    - 注释行：以 # 开头（包括 # 后面有空格或中文）
    - 定义行：#符号名 = 值（#后面紧跟字母数字下划线）
    返回 {符号名: 值}，如 {"fav": "橙色"}
    """
    import re

    symbols: dict[str, str] = {}
    if not SYMBOLS_FILE.exists():
        return symbols

    with SYMBOLS_FILE.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            # 跳过空行
            if not line:
                continue
            # 解析定义行：# 后面紧跟字母/下划线开头的是符号定义
            m = re.match(r"^#\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(.+)$", line)
            if m:
                key = m.group(1)
                value = m.group(2).strip()
                symbols[key] = value
    return symbols


def save_symbols(symbols: dict[str, str]) -> None:
    """将符号映射写回 symbols.md（保留注释）"""
    ensure_dirs()
    lines = []
    import re

    if SYMBOLS_FILE.exists():
        for line in SYMBOLS_FILE.read_text(encoding="utf-8").splitlines(keepends=True):
            if not re.match(r"^#\s*[a-zA-Z_][a-zA-Z0-9_]*\s*=", line):
                lines.append(line)
    for key, value in symbols.items():
        _validate_key(key)
        lines.append(f"#{key} = {value.replace(chr(10), ' ')}\n")
    atomic_write_text(SYMBOLS_FILE, "".join(lines))


def _validate_key(key):
    import re

    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key):
        raise ValueError("无效的符号名")


def get_symbol_value(key: str) -> Optional[str]:
    """获取单个符号的值"""
    symbols = load_symbols()
    return symbols.get(key)


def get_memory_text(key: str) -> Optional[str]:
    """读取 mem/符号名.txt 的完整内容（支持长文本记忆）"""
    _validate_key(key)
    mem_file = MEM_DIR / f"{key}.txt"
    if mem_file.exists():
        return mem_file.read_text(encoding="utf-8")
    return None


def set_memory(key: str, value: str) -> None:
    """设置符号值和对应文件内容"""
    _validate_key(key)
    with store_lock(SYMBOLS_FILE):
        symbols = load_symbols()
        symbols[key] = value
        ensure_dirs()
        atomic_write_text(MEM_DIR / f"{key}.txt", value)
        save_symbols(symbols)


def scan_for_new_symbols(text: str) -> list[str]:
    """扫描文本，找出未注册的符号

    返回 [新符号名, ...]
    """
    import re

    matches = re.findall(r"#([a-zA-Z_][a-zA-Z0-9_]*)", text)
    registered = set(load_symbols().keys())
    new = [m for m in matches if m not in registered]
    return list(set(new))


if __name__ == "__main__":
    # 测试
    symbols = load_symbols()
    print("已加载符号:", symbols)
    for k, v in symbols.items():
        mem = get_memory_text(k)
        print(f"  #{k} = {v}, mem={mem!r}")


# M/ is a logical address in the current profile, never a filesystem path from input.
def coordinate(ep):
    import hashlib

    stamp = str(ep.get("created", ""))
    digest = hashlib.blake2s((stamp + "\0" + ep["content"]).encode(), digest_size=5).hexdigest()
    return f"M/{ep['id']}:{digest}"


def resolve_coordinate(query, config):
    from .profile import load_episodes

    matches = [ep for ep in load_episodes(config) if coordinate(ep) == query]
    return matches if len(matches) == 1 else []


def map_for(config, query):
    import re
    from .profile import load_episodes
    from .handoff import excerpt

    q = query.casefold().strip()[:500]
    if len(q) < 2:
        return ""
    terms = set(re.findall(r"[a-z0-9_]{3,}|(?=([一-鿿]{2}))", q)) - {""}
    terms.update(re.findall(r"[a-z0-9_]{3,}", q))
    ranked = []
    for ep in load_episodes(config):
        if not re.fullmatch(r"ep[0-9]+", ep.get("id", "")):
            continue
        text = ep["content"].casefold()
        tags = [x for x in ep.get("tags", []) if len(x) >= 2]
        hits = [x for x in tags if x.casefold() in q]
        words = [x for x in terms if x in text]
        if not hits and len(words) < 3 and not (len(q) >= 4 and q in text):
            continue
        ranked.append(
            (len(hits) * 5 + len(words), ep.get("ts", 0), ep, hits + tags + sorted(words))
        )
    out = []
    seen = set()
    for _, _, ep, keys in sorted(ranked, key=lambda x: x[:2], reverse=True):
        summary = excerpt(ep["content"], 10000)
        if summary in seen:
            continue
        seen.add(summary)
        short = summary[:56] + ("…" if len(summary) > 56 else "")
        keywords = excerpt(",".join(list(dict.fromkeys(keys))[:3]), 24)
        out.append(f"{coordinate(ep)}|{ep.get('created', '')[:16]}|#{keywords}|{short}")
        if len(out) == 2:
            break
    return "\n".join(out)


# Hot inverted index. Keep only in RAM; atomic replacement invalidates all entries.
from functools import lru_cache
import re


def _grams(text):
    return {text[i : i + 2] for i in range(len(text) - 1) if not text[i : i + 2].isspace()}


@lru_cache(maxsize=3)
def _index(path, version):
    import json

    data = json.loads(path.read_text(encoding="utf8"))["episodes"]
    postings = {}
    for i, ep in enumerate(data):
        for g in _grams((ep["content"] + " " + " ".join(ep.get("tags", []))).casefold()):
            postings.setdefault(g, set()).add(i)
    return data, postings


ALIASES = (
    ("排版", "格式化", "分段"),
    ("检索", "搜索", "查找"),
    ("token", "tokens", "toekn"),
    ("交接", "handoff"),
    ("离线", "断网"),
)
STOP = set(
    "怎么 如何 之前 这个 那个 需要 我们 给我 什么 记得 帮我 现在 还有 问题 一下 相关 关于 可以 里面 希望 一个 进行 继续".split()
)


def terms(query, config=None):
    q = query.casefold().strip()
    parts = re.findall(r"[a-z0-9_]+|[一-鿿]+", q)
    words = {w for w in parts if len(w) > 1 and w not in STOP}
    for group in ALIASES:
        if any((x in words if x.isascii() else x in q) for x in group):
            words.update(group)
    from .aliases import expand
    expand(config,q,words)
    return words


def lookup(config, query, exact=False):
    from .profile import episodes_path
    from collections import Counter

    path = episodes_path(config)
    try:
        st = path.stat()
    except FileNotFoundError:
        return []
    data, index = _index(path, (st.st_ino, st.st_mtime_ns, st.st_size))
    q = query.casefold().strip()
    words = terms(q,config)
    votes = Counter()
    grams = set()
    for word in words:
        grams.update(_grams(word) - STOP)
    for gram in grams:
        votes.update(index.get(gram, ()))
    ranks = []
    for i, n in votes.items():
        ep = data[i]
        body = ep["content"].casefold()
        tags = [t.casefold() for t in ep.get("tags", []) if len(t) > 1 and t.casefold() not in STOP]
        tag = any(t in q or t in words for t in tags)
        literal = q in body or q in tags
        if exact and not literal:
            continue
        direct_hits = sum(w in body for w in words)
        if not (literal or tag or direct_hits):
            if n < 2:
                continue
            # One changed character, or a substantial contiguous subphrase.
            if not any(
                len(w) >= 4
                and (
                    any(w[j : j + 4] in body for j in range(len(w) - 3))
                    or (len(w) >= 5 and len(_grams(w) & _grams(body)) >= len(_grams(w)) - 2)
                )
                for w in words
            ):
                continue
        ranks.append((literal, tag, direct_hits, n, ep.get("ts", 0), i))
    seen = set()
    out = []
    for *_, i in sorted(ranks, reverse=True):
        body = " ".join(data[i]["content"].split())
        if body and body not in seen:
            out.append(data[i])
            seen.add(body)
    return out


def page(config, query, offset=0, budget=1800, limit=None):
    from .handoff import excerpt

    hits = lookup(config, query)
    lines = []
    used = 0
    words = terms(query,config)
    for ep in hits[offset:]:
        body = excerpt(ep["content"], 100000)
        if len(body) > 120:
            lower = body.casefold()
            pos = next(
                (lower.find(w) for w in sorted(words, key=lambda w: (-len(w), w)) if w in lower), 0
            )
            start = max(0, min(pos - 36, len(body) - 120))
            body = (
                ("…" if start else "")
                + body[start : start + 120]
                + ("…" if start + 120 < len(body) else "")
            )
        line = f"{ep.get('id', '')} {body}"
        if lines and (used + len(line) > budget or (limit and len(lines) >= limit)):
            break
        lines.append(line)
        used += len(line) + 1
    end = offset + len(lines)
    if end < len(hits):
        lines.append(f"共{len(hits)}条，余{len(hits) - end}条：recall 用同一查询 offset={end}")
    return "\n".join(lines)


def direct(config, text):
    from .handoff import excerpt

    m = re.fullmatch(
        r"(?:帮我)?(?:查一下记忆|查记忆|搜索记忆|查看记忆|查找记忆)[：: ]*([^，。！？,!?\n]{2,64})[？?。]?|(?:你)?还记得(?:我之前说的|我说的)?([^，。！？,!?\n]{2,32})吗[？?]?",
        text.strip(),
    )
    if not m:
        return None
    q = (m[1] or m[2]).strip()
    if any(x in q for x in ("然后", "并且", "顺便", "分析", "总结", "解释", "帮我", "为什么")):
        return None
    hits = lookup(config, q)
    if not hits:
        return None if m[2] else "长期记忆里没找到这个关键词。"
    return "\n\n".join(f"{e.get('created', '')} · {excerpt(e['content'], 600)}" for e in hits)


def hint(config, text):
    hits = lookup(config, text)
    if not hits:
        return ""
    from .handoff import excerpt

    words = sorted(terms(text,config), key=lambda w: (-len(w), w))
    # Bound automatic hints only. Manual recall retains the full ranking.
    from .handoff import enabled
    extra = 0
    if enabled() and len(hits) > 8:
        extra = len(hits) - 8
        hits = hits[:8]
    width = 64 if extra else max(24, min(100, 1800 // len(hits) - 12))
    out = []
    for ep in hits:
        body = excerpt(ep["content"], 100000)
        lower = body.casefold()
        pos = next((lower.find(w) for w in words if w in lower), 0)
        start = max(0, min(pos - width // 3, len(body) - width))
        frag = (
            ("…" if start else "")
            + body[start : start + width]
            + ("…" if start + width < len(body) else "")
        )
        out.append(f"{ep.get('id', '')} {frag}")
    if extra:
        out.append(f"…另有 {extra} 条，按需 recall")
    return "\n".join(out)
