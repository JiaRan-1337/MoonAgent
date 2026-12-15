"""退出快照 —— OpenMoon被关掉时, 把这一窗的上下文全存下来。

为什么要这个:
    OpenMoon的记忆靠 remember/recall, 那是"长期记忆"。
    但一窗对话里的**全部上下文**(完整消息流、系统提示、感官日志)没有落盘,
    进程一关就没了 —— 下次开新窗想"调取刚才聊了什么"是拿不到的。

这个模块补的就是这一层:
    moon 进程退出时(正常退、Ctrl-C、被杀、SIGHUP),
    在 Agent 项目根下 contexts/ 里建一个带时间戳的目录,
    把这一窗的所有上下文写进去。

目录结构:
    contexts/
    └── 20260924-170500/
        ├── meta.json       # 退出方式/时间/模型/工作区/统计
        ├── messages.json   # 完整消息流(这就是"窗口内上下文")
        ├── session.json    # session 元数据(标题/创建时间)

用法(在 cli 退出前):
    from .dumpcontext import install_dump_hook
    install_dump_hook(lambda: app_ref.agent.session, extra=...)

它是幂等的: 同一个进程即使多次触发(信号 + atexit), 也只 dump 一次。
"""

from __future__ import annotations

import atexit
import copy
import hashlib
import uuid
from .storage import atomic_write_text
import json
import os
import shutil
import signal
import time
from pathlib import Path
from typing import Any, Callable

#: 一个进程只 dump 一次
_DUMPED = False
_DUMPED_PATH = None


def _contexts_dir() -> Path:
    """contexts/ 放在 Agent 项目根下。"""
    try:
        from .config import PROJECT_ROOT

        return PROJECT_ROOT / "contexts"
    except Exception:  # noqa: BLE001
        return Path.cwd() / "contexts"


def dump_context(
    session: Any,
    *,
    reason: str = "exit",
    extra: dict[str, Any] | None = None,
) -> Path | None:
    """把一窗上下文落到 contexts/<时间戳>/。

    幂等: 已经 dump 过就返回上次的目录, 不重复写。
    """
    global _DUMPED, _DUMPED_PATH
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    root = _contexts_dir()
    target = root / f"{stamp}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    if _DUMPED:
        return _DUMPED_PATH

    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None

    messages = copy.deepcopy(getattr(session, "messages", []) or [])
    title = getattr(session, "title", "新会话")
    created_at = getattr(session, "created_at", time.time())

    # 1. 完整消息流 —— 这就是"窗口内上下文"本体
    try:
        atomic_write_text(
            target / "messages.json", json.dumps(messages, ensure_ascii=False, indent=2)
        )
    except OSError:
        pass

    # 2. session 元数据
    try:
        atomic_write_text(
            target / "session.json",
            json.dumps(
                {"title": title, "created_at": created_at, "messages": len(messages)},
                ensure_ascii=False,
                indent=2,
            ),
        )
    except OSError:
        pass

    # 4. meta
    meta: dict[str, Any] = {
        "version": 1,
        "dumped_at": time.time(),
        "dumped_at_iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "reason": reason,
        "pid": os.getpid(),
        "title": title,
        "message_count": len(messages),
    }
    # 模型 / 工作区之类, 尽力而为
    try:
        from .config import PROJECT_ROOT

        meta["project_root"] = str(PROJECT_ROOT)
    except Exception:  # noqa: BLE001
        pass
    if extra:
        meta.update(extra)
    try:
        atomic_write_text(
            target / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2)
        )
    except OSError:
        pass

    _DUMPED = True
    _DUMPED_PATH = target
    return target


def install_dump_hook(
    get_session: Callable[[], Any],
    *,
    extra: dict[str, Any] | None = None,
    quiet: bool = False,
    get_messages: Callable[[], list[dict]] | None = None,
) -> None:
    """装好退出快照钩子。

    覆盖:
      - atexit         正常退出 / sys.exit
      - SIGINT/SIGTERM/SIGHUP   Ctrl-C / kill / 终端关闭
      - 看门狗线程       SIGKILL / 崩溃 / 父终端被强杀 —— 信号抓不到的那种

    ``get_session`` 拿一个带 messages 的对象(正常路径)。
    ``get_messages`` 直接拿一份消息列表的副本 —— 给看门狗线程用: 被 SIGKILL
    时进程说没就没, 没机会跑任何 handler, 所以只能让另一个线程先把内容
    周期性刷到磁盘, 最后那一下 kill 至多丢掉几秒。
    """

    def do_dump(reason: str) -> None:
        try:
            session = get_session()
        except Exception:  # noqa: BLE001
            return
        if not session or not getattr(session, "messages", None):
            return
        path = dump_context(session, reason=reason, extra=extra)
        if path and not quiet:
            try:
                print(f"\n[快照] 本窗上下文已存: {path}")
            except Exception:  # noqa: BLE001
                pass

    atexit.register(lambda: do_dump("atexit"))

    def _handler(signum, frame):  # noqa: ANN001
        name = {
            signal.SIGINT: "SIGINT",
            signal.SIGTERM: "SIGTERM",
            getattr(signal, "SIGHUP", None): "SIGHUP",
        }.get(signum, f"signal-{signum}")
        do_dump(name)
        # 恢复默认处理, 让进程按原语义退出
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            # 非主线程等情况装不上, 忽略
            pass

    # ---- SIGKILL / 崩溃兜底: 后台线程持续刷盘 ----
    # SIGKILL 抓不到, 崩溃也可能来不及跑 atexit。所以让一个 daemon 线程
    # 每隔几秒把当前上下文写进"活跃快照", 进程怎么死都留有近实时的一份。
    if get_messages is not None:
        _install_watchdog(get_messages, get_session, extra=extra, quiet=quiet)


#: 活跃快照目录名。它不是历史快照, 只是"当前这窗正在写的那一份"。
ACTIVE_DIR = "_active"

#: 看门狗刷盘间隔(秒)。
WATCHDOG_INTERVAL = 3.0


def _active_dir() -> Path:
    return _contexts_dir() / f"{ACTIVE_DIR}-{os.getpid()}"


def _watchdog_loop(get_messages, get_session, *, extra, quiet) -> None:
    """后台线程: 周期性把当前上下文刷进 contexts/_active/。"""
    target = _active_dir()
    last_digest = None
    while True:
        try:
            messages = copy.deepcopy(get_messages() or [])
            serialized = json.dumps(messages, ensure_ascii=False, indent=2)
            digest = hashlib.sha256(serialized.encode()).digest()
            if messages and digest != last_digest:
                target.mkdir(parents=True, exist_ok=True)
                atomic_write_text(
                    target / "messages.json",
                    json.dumps(messages, ensure_ascii=False, indent=2),
                )
                meta = {
                    "version": 1,
                    "live": True,
                    "pid": os.getpid(),
                    "updated_at": time.time(),
                    "updated_at_iso": time.strftime(
                        "%Y-%m-%d %H:%M:%S", time.localtime()
                    ),
                    "message_count": len(messages),
                }
                if extra:
                    meta.update(extra)
                atomic_write_text(
                    target / "meta.json",
                    json.dumps(meta, ensure_ascii=False, indent=2),
                )
                last_digest = digest
        except Exception:  # noqa: BLE001 - 看门狗绝不能让主进程崩
            pass
        time.sleep(WATCHDOG_INTERVAL)


def _install_watchdog(get_messages, get_session, *, extra, quiet) -> None:
    import threading

    t = threading.Thread(
        target=_watchdog_loop,
        args=(get_messages, get_session),
        kwargs={"extra": extra, "quiet": quiet},
        name="openmoon-context-watchdog",
        daemon=True,  # 主进程一退, 它自动没了
    )
    t.start()


def latest_live_context() -> dict | None:
    """读活跃快照 —— 进程被杀时留下的那一份, 供下次启动接续。"""
    candidates = [
        p for p in _contexts_dir().glob("_active*") if (p / "messages.json").is_file()
    ]
    if not candidates:
        return None
    d = max(candidates, key=lambda p: (p / "messages.json").stat().st_mtime)
    mp = d / "messages.json"
    if not mp.is_file():
        return None
    try:
        messages = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not messages:
        return None
    meta = {}
    if (d / "meta.json").is_file():
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
    return {"messages": messages, "meta": meta, "dir": str(d)}


def clear_live_context() -> None:
    """正常退出的路径上, 清掉活跃快照 —— 正规快照已落盘, 这份是残留。"""
    d = _active_dir()
    if d.is_dir():
        try:
            shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def latest_snapshot_block(limit: int = 24, name: str | None = None) -> str:
    """把最近一次快照的对话尾部渲染成一段文本, 注入 system prompt。

    优先用 contexts/ 下的历史快照; 没有就退回活跃快照(上次被杀的那份)。
    只取用户和自己说过的话, 不取 tool 结果 —— 那是噪音, 而且会撑爆 prompt。

    ``name`` 是 assistant 侧的署名（默认「OpenMoon」）。
    """
    speaker = name or "OpenMoon"
    messages: list[dict] = []
    when = ""
    latest = latest_context_dir()
    if latest is not None:
        mp = latest / "messages.json"
        if mp.is_file():
            try:
                messages = json.loads(mp.read_text(encoding="utf-8"))
                when = latest.name
            except (OSError, json.JSONDecodeError):
                messages = []
    if not messages:
        live = latest_live_context()
        if live:
            messages = live["messages"]
            when = live["meta"].get("updated_at_iso", "上次被杀时")

    convo: list[str] = []
    for msg in messages:
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        content = str(content).strip()
        if not content:
            continue
        who = "用户" if role == "user" else speaker
        convo.append(f"{who}：{content[:200]}")
    if not convo:
        return ""
    tail = convo[-limit:]
    return (
        "\n# 上一窗的尾巴（自动接续，上次关掉前的对话快照）\n"
        f"快照时间: {when}\n"
        "这不是新话题，是我上次被关掉前正在说的话。接着聊就行，别当成新指令。\n"
        + "\n".join(tail)
        + "\n"
    )


def list_contexts(limit: int = 20) -> list[dict]:
    """列出已存的上下文快照, 新的在前。"""
    root = _contexts_dir()
    if not root.is_dir():
        return []
    items: list[dict] = []
    for d in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        meta = {}
        mp = d / "meta.json"
        if mp.is_file():
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                meta = {}
        items.append({"dir": str(d), "name": d.name, **meta})
        if len(items) >= limit:
            break
    return items


def latest_context_dir() -> Path | None:
    """最近一次的上下文目录, 方便"接着上次聊"。"""
    items = list_contexts(limit=1)
    return Path(items[0]["dir"]) if items else None
