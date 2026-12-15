"""Session persistence: save and restore conversation transcripts.

Transcripts live in the project's ``sessions/`` directory (see
``config.SESSIONS_DIR``), so a whole agent setup is self-contained in one folder.

When a role card ("hero") is active, its transcripts are isolated in a
per-hero subdirectory so different personas never mix:

    sessions/
    ├── _default/          # no hero selected
    │   └── *.json
    └── architect/         # hero slug "architect"
        └── *.json
"""

from __future__ import annotations

from functools import lru_cache
import json
import time
from pathlib import Path

from .storage import atomic_write_json
from .agent import Session
from .config import SESSIONS_DIR

HISTORY_DIR = SESSIONS_DIR
MAX_SESSIONS = 200
DEFAULT_BUCKET = "_default"


def _bucket_dir(hero_slug: str | None = None) -> Path:
    """Directory holding sessions for a hero (or the default bucket)."""
    slug = hero_slug or DEFAULT_BUCKET
    if Path(slug).name != slug or slug in (".", ".."):
        raise ValueError("无效的会话分组名")
    return HISTORY_DIR / slug


def _ensure_dir(hero_slug: str | None = None) -> Path:
    directory = _bucket_dir(hero_slug)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _slug(text: str, limit: int = 40) -> str:
    keep = "".join(c if c.isalnum() or c in "-_" else "-" for c in text)
    keep = "-".join(filter(None, keep.split("-")))
    return (keep[:limit] or "session").lower()


def save_session(
    session: Session,
    path: Path | None = None,
    *,
    hero_slug: str | None = None,
) -> Path:
    directory = _ensure_dir(hero_slug)
    if path is None:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(session.created_at))
        path = directory / f"{stamp}-{_slug(session.title)}.json"
    payload = {
        "version": 1,
        "saved_at": time.time(),
        "hero": hero_slug,
        **session.to_dict(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, payload)
    _prune(directory)
    return path


def load_session(path: str | Path) -> Session:
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"会话文件不存在: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    session = Session.from_dict(data)
    # Restore any timestamps if the file was written by an older version.
    session.created_at = data.get("created_at", session.created_at)
    return session


def _read_meta(f: Path) -> dict | None:
    try:
        st = f.stat()
        meta = _cached_meta(f, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        return dict(meta) if meta else None
    except OSError:
        return None




@lru_cache(maxsize=512)
def _cached_meta(f, inode, modified, changed, size):
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    messages = data.get("messages", [])
    user_count = sum(1 for m in messages if m.get("role") == "user")
    return {
        "path": str(f),
        "name": f.name,
        "title": data.get("title", "未命名"),
        "hero": data.get("hero"),
        "messages": len(messages),
        "turns": user_count,
        "saved_at": data.get("saved_at", f.stat().st_mtime),
    }


def list_sessions(
    limit: int = 20,
    *,
    hero_slug: str | None = None,
    all_heroes: bool = False,
) -> list[dict]:
    """List saved sessions, newest first.

    By default only the given hero's bucket is listed (``hero_slug=None`` means
    the default bucket). Pass ``all_heroes=True`` to scan every bucket.
    """
    if all_heroes:
        files: list[Path] = []
        if HISTORY_DIR.is_dir():
            for bucket in HISTORY_DIR.iterdir():
                if bucket.is_dir():
                    files.extend(bucket.glob("*.json"))
                elif bucket.suffix == ".json":
                    # Sessions saved before per-hero buckets existed.
                    files.append(bucket)
    else:
        directory = _ensure_dir(hero_slug)
        files = list(directory.glob("*.json"))

    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    items: list[dict] = []
    for f in files:
        meta = _read_meta(f)
        if meta is None:
            continue
        # Infer the hero from the parent directory for older files.
        if meta.get("hero") is None and f.parent != HISTORY_DIR:
            bucket = f.parent.name
            meta["hero"] = None if bucket == DEFAULT_BUCKET else bucket
        items.append(meta)
        if len(items) >= limit:
            break
    return items


def latest_session_path(hero_slug: str | None = None) -> Path | None:
    items = list_sessions(limit=1, hero_slug=hero_slug)
    return Path(items[0]["path"]) if items else None


def delete_session(path: str | Path) -> bool:
    p = Path(path).expanduser()
    if p.is_file() and p.parent.parent == HISTORY_DIR:
        p.unlink()
        return True
    return False


def _prune(directory: Path, keep: int = MAX_SESSIONS) -> None:
    files = sorted(
        directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
