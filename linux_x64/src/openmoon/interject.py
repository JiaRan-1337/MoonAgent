"""插话通道：一个命名管道，让OpenMoon在说话时也能收到用户的实时输入。

设计（方案 B · 双窗口）：
- 主程序启动时创建/打开一个 FIFO（默认 ~/.local/share/openmoon/input.fifo）。
- 用户在另一个小终端里跑 `moon-say`，往里写一行 `SAY\\t<文字>`。
- OpenMoon每一轮请求模型之前，把 FIFO 里堆积的插话抽出来，追加进上下文。
  不打断当前生成，但下一次开口就接住用户的话——两个人同时在线。
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

DEFAULT_FIFO = Path.home() / ".local" / "share" / "openmoon" / "input.fifo"

#: 插话行前缀。区分"插话"与将来可能的其它控制消息。
SAY_PREFIX = "SAY\t"


class InterjectionChannel:
    """非阻塞读取插话 FIFO 的小封装。

    FIFO 以只读 + 非阻塞方式打开，读不到数据时立刻返回空列表，绝不阻塞
    模型轮次。写端（moon-say）退出或 FIFO 被删都不会让读端抛异常。
    """

    def __init__(self, path: os.PathLike | str | None = None):
        self.path = Path(path) if path else DEFAULT_FIFO
        self._fd: int | None = None
        self._buffer = b""
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    def ensure(self) -> None:
        """确保 FIFO 存在，并以非阻塞只读方式打开。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            os.mkfifo(self.path, 0o600)
        info = self.path.lstat()
        if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("插话路径必须是当前用户拥有的 FIFO")
        if self._fd is None:
            self._fd = os.open(
                self.path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
            )

    # ------------------------------------------------------------------
    def poll(self) -> list[str]:
        """抽走所有待读插话，返回纯文本列表（已剥掉前缀、去空行）。"""
        with self._lock:
            if self._fd is None:
                return []
            while True:
                try:
                    chunk = os.read(self._fd, 4096)
                except (BlockingIOError, OSError):
                    break
                if not chunk:
                    break
                self._buffer += chunk
                if len(self._buffer) > 1_000_000:
                    self._buffer = b""
                    raise ValueError("插话超过 1 MB 限制")
            lines = self._buffer.split(b"\n")
            self._buffer = lines.pop()
            messages = []
            for raw in lines:
                text = raw.decode("utf-8", "replace")
                if text.startswith(SAY_PREFIX):
                    text = text[len(SAY_PREFIX) :]
                if text.strip():
                    messages.append(text.strip())
            return messages

    # ------------------------------------------------------------------
    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
