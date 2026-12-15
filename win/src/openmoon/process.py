"""Bounded subprocess output, process-group timeout and cooperative cancellation."""

from __future__ import annotations

import locale
import os
import signal
import subprocess
import threading
import time


def run_process(
    command,
    *,
    cwd=None,
    shell=False,
    timeout=120,
    input=None,
    cancel_event=None,
    max_output=60_000,
):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().endswith(("_API_KEY", "_TOKEN", "_PASSWORD"))
    }
    proc = subprocess.Popen(
        command,
        env=env,
        cwd=cwd,
        shell=shell,
        stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=(os.name == "posix"),
    )
    buffers = [bytearray(), bytearray()]
    sizes = [0, 0]

    def drain(stream, index):
        try:
            while True:
                part = stream.read(8192)
                if not part:
                    break
                sizes[index] += len(part)
                buffers[index].extend(part)
                if len(buffers[index]) > max_output:
                    del buffers[index][max_output // 2 : -max_output // 2]
        finally:
            stream.close()

    readers = [
        threading.Thread(target=drain, args=(s, i), daemon=True)
        for i, s in enumerate((proc.stdout, proc.stderr))
    ]
    for thread in readers:
        thread.start()

    def write_input():
        try:
            proc.stdin.write(input.encode("utf-8"))
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            proc.stdin.close()

    if input is not None:
        threading.Thread(target=write_input, daemon=True).start()
    deadline = time.monotonic() + max(0.1, float(timeout))
    failure = None
    try:
        while proc.poll() is None or any(t.is_alive() for t in readers):
            if cancel_event is not None and cancel_event.is_set():
                failure = "命令已取消；操作可能已经产生部分副作用，请检查后再重试"
                break
            if time.monotonic() >= deadline:
                failure = f"命令超时 ({timeout}s)"
                break
            time.sleep(0.05)
    except BaseException:
        _kill_group(proc)
        proc.wait()
        raise
    if failure:
        _kill_group(proc)
    proc.wait()
    for thread in readers:
        thread.join(timeout=1)
    if failure:
        raise RuntimeError(failure)

    def decode(data):
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode(locale.getpreferredencoding(False), "replace")

    def decoded(index):
        body = buffers[index]
        if sizes[index] > max_output:
            mid = max_output // 2
            return (
                decode(body[:mid])
                + f"\n[省略 {sizes[index] - len(body)} 字节]\n"
                + decode(body[mid:])
            )
        return decode(body)

    return subprocess.CompletedProcess(command, proc.returncode, decoded(0), decoded(1))


def _kill_group(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            try:
                subprocess.run(
                    [
                        os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe"),
                        "/PID",
                        str(proc.pid),
                        "/T",
                        "/F",
                    ],
                    capture_output=True,
                    timeout=5,
                )
            finally:
                if proc.poll() is None:
                    proc.kill()
    except ProcessLookupError:
        pass
