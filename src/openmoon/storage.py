"""Private, atomic persistence and cross-process read/modify/write locking."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import tempfile
import threading
from pathlib import Path

_LOCK = threading.RLock()
_LOCAL = threading.local()


def atomic_write_text(path: str | Path, text: str, *, mode: int = 0o600) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        if hasattr(os, "O_DIRECTORY"):
            dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def atomic_write_json(path: str | Path, data) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


@contextlib.contextmanager
def store_lock(path: str | Path):
    """Same-path nesting is safe; flock also serializes separate agent processes."""
    key = str(Path(path).resolve())
    with _LOCK:
        held = getattr(_LOCAL, "held", set())
        if key in held:
            yield
            return
        p = Path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.name == "posix":
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            elif os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            _LOCAL.held = held | {key}
            yield
        finally:
            _LOCAL.held = held
            os.close(fd)


def locked_store(path_factory):
    """Decorate a store operation; resolve its config argument by signature."""
    import inspect

    def decorate(fn):
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            config = signature.bind(*args, **kwargs).arguments.get("config")
            with store_lock(path_factory(config)):
                return fn(*args, **kwargs)

        return wrapped

    return decorate
