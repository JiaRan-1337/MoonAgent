"""A minimal Model Context Protocol (MCP) client.

Implements the subset of the protocol needed to expose MCP server tools to the
agent:

* JSON-RPC 2.0 framing
* transport: ``stdio`` (child process, newline-delimited JSON)
* transport: ``sse``   (HTTP POST + Server-Sent Events response stream)
* lifecycle: ``initialize`` -> ``notifications/initialized`` -> ``tools/list``
  -> ``tools/call``

Only the tools capability is used; resources/prompts are intentionally skipped
to keep the client small.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "openmoon", "version": "0.1.0"}


class MCPError(Exception):
    pass


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------


class Transport:
    def start(self) -> None: ...
    def send(self, message: dict[str, Any]) -> None: ...
    def receive(self, timeout: float | None = None) -> dict[str, Any] | None: ...
    def close(self) -> None: ...


class StdioTransport(Transport):
    """Speaks newline-delimited JSON over a child process's stdin/stdout."""

    def __init__(
        self, command: str, args: list[str], env: dict[str, str] | None = None
    ):
        self.command = command
        self.args = args
        self.env = env or {}
        self.proc: subprocess.Popen | None = None
        self._q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr: list[str] = []
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if shutil.which(self.command) is None:
            raise MCPError(
                f"找不到可执行文件 '{self.command}'，请确认已安装并在 PATH 中"
            )
        full_env = {**os.environ, **self.env}
        try:
            self.proc = subprocess.Popen(
                [self.command, *self.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=full_env,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise MCPError(f"启动失败 {self.command}: {exc}") from exc

        t = threading.Thread(target=self._read_stdout, daemon=True)
        t.start()
        self._threads.append(t)
        t2 = threading.Thread(target=self._read_stderr, daemon=True)
        t2.start()
        self._threads.append(t2)

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._q.put(json.loads(line))
            except json.JSONDecodeError:
                continue  # servers occasionally log non-JSON to stdout
        self._q.put(None)

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            self._stderr.append(line.rstrip())
            if len(self._stderr) > 200:
                self._stderr.pop(0)

    def send(self, message: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin:
            raise MCPError("传输未启动")
        try:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise MCPError(f"写入失败: {exc}") from exc

    def receive(self, timeout: float | None = None) -> dict[str, Any] | None:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            raise MCPError("等待响应超时") from None

    @property
    def stderr_tail(self) -> str:
        return "\n".join(self._stderr[-10:])

    def close(self) -> None:
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            self.proc = None


class SSETransport(Transport):
    """Streamable-HTTP / SSE transport.

    The POST endpoint is derived from the SSE URL. Responses arrive either as a
    direct JSON body or as an SSE stream, depending on the server.
    """

    def __init__(self, url: str, headers: dict[str, str] | None = None):
        self.url = url
        self.headers = headers or {}
        parsed = urllib.parse.urlparse(url)
        self._base = f"{parsed.scheme}://{parsed.netloc}"
        self._endpoint: str | None = None
        self._q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._response = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._listen, daemon=True)
        self._thread.start()
        # Wait for the server to announce its message endpoint.
        deadline = time.time() + 15
        while self._endpoint is None and time.time() < deadline:
            time.sleep(0.05)
        if self._endpoint is None:
            # Some servers accept POSTs on the same URL (streamable HTTP).
            self._endpoint = self.url

    def _listen(self) -> None:
        req = urllib.request.Request(
            self.url,
            headers={"Accept": "text/event-stream", **self.headers},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                self._response = resp
                event = ""
                for raw in resp:
                    if self._stop.is_set():
                        return
                    line = raw.decode("utf-8", errors="replace").rstrip("\n")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data = line[5:].strip()
                        if event == "endpoint" or data.startswith(
                            ("/", "http://", "https://")
                        ):
                            self._endpoint = urllib.parse.urljoin(self._base, data)
                            event = ""
                            continue
                        try:
                            self._q.put(json.loads(data))
                        except json.JSONDecodeError:
                            pass
                        event = ""
        except Exception:  # noqa: BLE001 - connection closed / server gone
            self._q.put(None)

    def send(self, message: dict[str, Any]) -> None:
        if not self._endpoint:
            raise MCPError("SSE 端点未就绪")
        data = json.dumps(message).encode("utf-8")
        req = urllib.request.Request(
            self._endpoint,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **self.headers,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                ctype = resp.headers.get_content_type()
                if "event-stream" in ctype:
                    for raw in resp:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        try:
                            item = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        self._q.put(item)
                        if item.get("id") == message.get("id") and (
                            "result" in item or "error" in item
                        ):
                            break
                    return
                body = resp.read(8_000_000).decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            raise MCPError(f"POST 失败: {exc}") from exc

        if "event-stream" in ctype:
            for block in body.split("\n\n"):
                for line in block.splitlines():
                    if line.startswith("data:"):
                        try:
                            self._q.put(json.loads(line[5:].strip()))
                        except json.JSONDecodeError:
                            pass
        elif body.strip():
            try:
                self._q.put(json.loads(body))
            except json.JSONDecodeError:
                pass

    def receive(self, timeout: float | None = None) -> dict[str, Any] | None:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            raise MCPError("等待响应超时") from None

    def close(self) -> None:
        self._stop.set()
        self._q.put(None)
        if self._response is not None:

            def close_response():
                try:
                    self._response.close()
                except OSError:
                    pass

            threading.Thread(target=close_response, daemon=True).start()


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


@dataclass
class MCPTool:
    server: str
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    annotations: dict[str, Any] = field(default_factory=dict)

    @property
    def qualified_name(self) -> str:
        return f"{self.server}__{self.name}"

    def to_tool(self, client: "MCPClient"):
        """Adapt this MCP tool into a native openmoon Tool."""
        from ..tools.base import Tool, ToolContext, ToolResult

        def handler(ctx: ToolContext, **kwargs: Any) -> ToolResult:
            if not self.annotations.get("readOnlyHint", False):
                if not ctx.request_permission(
                    "执行 MCP 工具",
                    self.qualified_name + "\n" + json.dumps(kwargs, ensure_ascii=False),
                ):
                    return ToolResult("用户未批准 MCP 工具调用", is_error=True)
            result = client.call_tool(self.name, kwargs, cancel_event=ctx.cancel_event)
            return ToolResult(result, is_error=False)

        return Tool(
            name=self.qualified_name,
            description=f"[MCP:{self.server}] {self.description}",
            parameters=self.input_schema or {"type": "object", "properties": {}},
            handler=handler,
        )


class MCPClient:
    """Manages one MCP server connection."""

    def __init__(self, config: Any):
        self.config = config
        self.name: str = config.name
        self.transport: Transport | None = None
        self.tools: list[MCPTool] = []
        self.server_info: dict[str, Any] = {}
        self._id = 0
        self._pending: dict[int, dict[str, Any]] = {}
        self._lock = threading.RLock()

    # -- low level RPC ----------------------------------------------------
    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 30.0,
        cancel_event=None,
    ) -> dict[str, Any]:
        while not self._lock.acquire(timeout=0.1):
            if cancel_event is not None and cancel_event.is_set():
                raise MCPError("MCP 请求已取消")
        try:
            return self._request_locked(method, params, timeout, cancel_event)
        finally:
            self._lock.release()

    def _request_locked(self, method, params, timeout, cancel_event=None):
        if self.transport is None:
            raise MCPError("未连接")
        if cancel_event is not None and cancel_event.is_set():
            raise MCPError("MCP 请求已取消")
        msg_id = self._next_id()
        payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        self.transport.send(payload)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            if cancel_event is not None and cancel_event.is_set():
                self._notify(
                    "notifications/cancelled",
                    {"requestId": msg_id, "reason": "User cancelled"},
                )
                raise MCPError(
                    "MCP 请求已取消；远程操作可能已产生副作用，请检查后再重试"
                )
            try:
                msg = self.transport.receive(
                    timeout=min(remaining, 0.1)
                    if cancel_event is not None
                    else remaining
                )
            except MCPError as exc:
                if cancel_event is not None and str(exc) == "等待响应超时":
                    continue
                raise
            if msg is None:
                raise MCPError(f"连接已关闭 (在等待 {method} 响应时)")
            if msg.get("id") != msg_id:
                # Server-originated requests need an explicit response, not silence.
                if "method" in msg and "id" in msg:
                    self.transport.send(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {
                                "code": -32601,
                                "message": "Client method not supported",
                            },
                        }
                    )
                continue
            if "error" in msg:
                err = msg["error"]
                raise MCPError(f"{err.get('message', err)} (code {err.get('code')})")
            return msg.get("result", {})
        raise MCPError(f"{method} 超时")

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self.transport is None:
            raise MCPError("未连接")
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self.transport.send(payload)

    # -- lifecycle --------------------------------------------------------
    def connect(self) -> None:
        if self.config.transport == "stdio":
            if not self.config.command:
                raise MCPError(f"MCP 服务器 '{self.name}' 缺少 command")
            self.transport = StdioTransport(
                self.config.command, list(self.config.args), dict(self.config.env)
            )
        elif self.config.transport == "sse":
            if not self.config.url:
                raise MCPError(f"MCP 服务器 '{self.name}' 缺少 url")
            self.transport = SSETransport(self.config.url)
        else:
            raise MCPError(f"不支持的传输方式: {self.config.transport}")

        self.transport.start()
        result = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "clientInfo": CLIENT_INFO,
            },
        )
        self.server_info = result.get("serverInfo", {})
        self._notify("notifications/initialized")
        self._load_tools()

    def _load_tools(self) -> None:
        self.tools = []
        rows = []
        cursor = None
        seen_cursors = set()
        while True:
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            rows.extend(result.get("tools", []))
            cursor = result.get("nextCursor")
            if not cursor:
                break
            if cursor in seen_cursors:
                raise MCPError("tools/list 返回重复分页游标")
            seen_cursors.add(cursor)
        result = {"tools": rows}
        include = set(getattr(self.config, "include_tools", []) or [])
        exclude = set(getattr(self.config, "exclude_tools", []) or [])
        for t in result.get("tools", []):
            name = t.get("name", "")
            if include and name not in include:
                continue
            if name in exclude:
                continue
            self.tools.append(
                MCPTool(
                    server=self.name,
                    name=name,
                    description=t.get("description", "") or "",
                    input_schema=t.get("inputSchema") or {},
                    annotations=t.get("annotations") or {},
                )
            )

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        timeout: float = 120.0,
        cancel_event=None,
    ) -> str:
        result = self._request(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout,
            cancel_event=cancel_event,
        )
        chunks: list[str] = []
        for item in result.get("content", []) or []:
            if item.get("type") == "text":
                chunks.append(item.get("text", ""))
            elif item.get("type") == "image":
                chunks.append(f"[图片 {item.get('mimeType', 'image')}]")
            else:
                chunks.append(json.dumps(item, ensure_ascii=False))
        if result.get("isError"):
            raise MCPError("\n".join(chunks) or "MCP 工具返回错误")
        body = "\n".join(c for c in chunks if c)
        return body or "(无输出)"

    def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None


class MCPManager:
    """Connects to every configured MCP server and aggregates their tools."""

    def __init__(self) -> None:
        self.clients: list[MCPClient] = []
        self.errors: list[str] = []

    def connect_all(self, configs: list[Any]) -> None:
        for cfg in configs:
            if not getattr(cfg, "enabled", True):
                continue
            client = MCPClient(cfg)
            try:
                client.connect()
                self.clients.append(client)
            except Exception as exc:  # noqa: BLE001 - never block startup
                detail = str(exc)
                if isinstance(client.transport, StdioTransport):
                    tail = client.transport.stderr_tail
                    if tail:
                        detail += f"\n    服务器输出: {tail}"
                self.errors.append(f"{cfg.name}: {detail}")
                client.close()

    def tools(self) -> list[Any]:
        out: list[Any] = []
        for client in self.clients:
            for t in client.tools:
                out.append(t.to_tool(client))
        return out

    def summary(self) -> list[str]:
        lines = []
        for client in self.clients:
            info = client.server_info.get("name", "?")
            ver = client.server_info.get("version", "?")
            lines.append(
                f"{client.name}: {info} v{ver} "
                f"({len(client.tools)} 个工具, {client.config.transport})"
            )
        return lines

    def close(self) -> None:
        for client in self.clients:
            client.close()
        self.clients = []
