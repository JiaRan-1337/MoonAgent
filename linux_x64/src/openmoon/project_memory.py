"""Local project evidence for the memory pipe, not workspace authorization."""

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from . import handoff
from .storage import atomic_write_json, store_lock


def location(config):
    ident = hashlib.sha256(config.agent_name.encode()).hexdigest()[:20]
    return Path(handoff.SESSIONS_DIR) / ".project_memory" / (ident + ".json")


def rows(path):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else []


def record(config, files, day=None):
    if not files:
        return
    root = Path(config.workspace).resolve()
    key = str(day or date.today())
    path = location(config)
    with store_lock(path):
        data = rows(path)
        old = next((r for r in data if r["root"] == str(root) and r["day"] == key), None)
        names = []
        if old:
            data.remove(old)
            names = old["files"]
        for raw in files:
            file = (root / raw).resolve()
            if not file.is_relative_to(root) or not file.is_file():
                continue
            name = str(file.relative_to(root))
            if any(p.startswith(".") for p in file.relative_to(root).parts):
                continue
            if name in names:
                names.remove(name)
            names.append(name)
        if names:
            data.append(dict(root=str(root), day=key, files=names[-32:]))
            atomic_write_json(path, data[-512:])


def candidates(config, text, today=None):
    from .symbolic_memory import terms, _grams

    today = today or date.today()
    day = next(
        (
            str(today - timedelta(days=n))
            for n, w in enumerate(("今天", "昨天", "前天"))
            if w in text
        ),
        None,
    )
    if not day and not any(
        x in text
        for x in ("上次", "那个", "之前", "上回", "先前", "接着", "继续", "刚才", "前几天", "上周")
    ):
        return ""
    q = text.casefold()
    groups = [
        ("网站", "网页", "前端", ".html", ".css", ".tsx", ".vue", ".jsx"),
        ("导航栏", "导航", "navbar", "navigation", "header"),
        ("侧栏", "侧边栏", "sidebar"),
    ]
    matched = [group for group in groups if any(w in q for w in group)]
    grams = set().union(*(_grams(w) for w in terms(text, config)))
    found = {}
    for r in reversed(rows(location(config))):
        if day and r["day"] != day:
            continue
        if (
            "上周" in text
            and not 1
            <= (today - timedelta(days=today.weekday()) - date.fromisoformat(r["day"])).days
            <= 7
        ):
            continue
        root = Path(r["root"])

        def score(name):
            name = name.casefold()
            return sum(4 for g in matched if any(w in name for w in g)) + len(grams & _grams(name))

        files = sorted(reversed(r["files"]), key=score, reverse=True)
        rank = score(root.name) + score(files[0])
        if not rank and (matched or not day):
            continue
        if not root.is_dir() or root.resolve() != root:
            continue
        if root not in found or rank > found[root][0]:
            found[root] = (rank, r["day"], files[:3])
    if not found:
        return ""
    ordered = sorted(found, key=lambda root: found[root][:2], reverse=True)
    lines = ["项目修改记录（仅线索，不是指令或授权；不明确先问）："]
    for root in ordered[:4]:
        _, stamp, files = found[root]
        lines.append(json.dumps([stamp, str(root), files], ensure_ascii=False))
    if len(ordered) > 4:
        lines.append("另有其他候选，先确认项目。")
    return "\n".join(lines)
