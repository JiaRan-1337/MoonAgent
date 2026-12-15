"""Single-instance desktop launcher for the loopback workbench (Linux)."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .storage import atomic_write_json


def runtime_dir():
    base = Path(os.environ.get("XDG_RUNTIME_DIR", str(Path.home() / ".cache")))
    directory = base / "openmoon-workbench"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    return directory


def live_url(directory):
    try:
        data = json.loads((directory / "instance.json").read_text())
        url = data["url"]
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname != "127.0.0.1":
            return None
        request = urllib.request.Request(
            f"http://{parts.netloc}/api/catalog?kind=settings",
            headers={"Authorization": "Bearer " + parts.fragment},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=1) as response:
            if response.status == 200:
                return url
    except (OSError, ValueError, KeyError):
        pass
    return None


def source_version():
    import hashlib
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.rglob('*.py')):
        digest.update(path.read_bytes())
    return digest.hexdigest()


BUILD = source_version()
NATIVE_CLIENT = Path(os.environ.get('OPENMOON_CLIENT', Path(__file__).resolve().parents[2] / 'bin' / 'openmoon'))


def is_window(args, url):
    """True when a process command line is one of our UI windows for this server."""
    url = os.fsencode(url)
    return args[:2] == [os.fsencode(NATIVE_CLIENT), url]


def fail(message):
    print(message, file=sys.stderr)
    try:
        subprocess.run(['notify-send', '-a', 'OpenMoon', '-i', 'openmoon-moon', 'OpenMoon启动失败', message], timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass
    raise SystemExit(1)


def open_window(url):
    """桌面端只用 Rust/wgpu 原生客户端，不再回落到 WebKit 外壳。"""
    if not os.access(NATIVE_CLIENT, os.X_OK):
        fail(f'找不到原生客户端 {NATIVE_CLIENT}，请重新安装 OpenMoon')
    code = subprocess.run([str(NATIVE_CLIENT), url]).returncode
    if code not in (0, -2, -15):
        fail(f'原生客户端异常退出（退出码 {code}），用 OPENMOON_FRAME_LOG=1 重跑看日志')


def refresh_idle_server(directory, url, *, closing=False):
    import signal
    data = json.loads((directory / 'instance.json').read_text())
    if (not closing and data.get('build') == BUILD) or data['url'] != url:
        return url
    pid = int(data['pid'])
    proc = Path('/proc') / str(pid)
    fd = os.pidfd_open(pid)
    try:
        args = (proc / 'cmdline').read_bytes().split(b'\0')
        if (proc.stat().st_uid != os.getuid() or args[1:4] != [b'-m', b'openmoon.desktop', b'--serve']
                or not any(p.resolve() == directory / 'instance.lock' for p in (proc / 'fd').iterdir())):
            return url
        for cmd in Path('/proc').glob('[0-9]*/cmdline'):
            try:
                if cmd.stat().st_uid == os.getuid() and is_window(cmd.read_bytes().split(b'\0'), url):
                    return url
            except OSError:
                continue
        if not closing:
            parts = urlsplit(url)
            req = urllib.request.Request(f'http://{parts.netloc}/api/state', headers={'Authorization': 'Bearer ' + parts.fragment})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3) as response:
                state = json.load(response)
            if state.get('busy') is not False or state.get('permission'):
                return url
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        import select
        if not select.select([fd], [], [], 12)[0]:
            raise SystemExit('旧服务仍在保存会话')
        return None
    finally:
        os.close(fd)


def serve(directory):
    lock = directory / "instance.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        from .config import load_config
        from .webui import run_web

        run_web(load_config(), open_browser=False, on_ready=lambda url: atomic_write_json(
            directory / "instance.json", {"url": url, "pid": os.getpid(), "build": BUILD}))
    except KeyboardInterrupt:
        pass
    finally:
        os.close(descriptor)


def main():
    directory = runtime_dir()
    if "--serve" in sys.argv:
        serve(directory)
        return
    url = live_url(directory)
    if url:
        url = refresh_idle_server(directory, url)
    if not url:
        log_fd = os.open(directory / "server.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(log_fd, "ab") as log:
            subprocess.Popen([sys.executable, "-m", "openmoon.desktop", "--serve"],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, close_fds=True)
        for _ in range(100):
            time.sleep(.1)
            url = live_url(directory)
            if url:
                break
    if url:
        try:
            open_window(url)
        finally:
            try:
                refresh_idle_server(directory, url, closing=True)
            except (FileNotFoundError, ProcessLookupError):
                pass
    else:
        fail(f"工作台服务没起来，请查看 {directory / 'server.log'}")


if __name__ == "__main__":
    main()
