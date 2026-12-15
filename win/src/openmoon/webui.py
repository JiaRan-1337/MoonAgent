"""Loopback-only workbench. No additional Python dependencies.

A single agent owns one active conversation. All mutations are serialized; model
and MCP work stay off the HTTP threads. Browser credentials live in memory, never
in query strings, cookies, or localStorage. The old CLI/TUI remain independent.
"""

from __future__ import annotations

import copy
import json
import mimetypes
import secrets
import threading
import time
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .agent import Agent
from .session_store import list_sessions, load_session, save_session
from .storage import atomic_write_json

ASSETS = Path(__file__).with_name("web")
MAX_BODY = 2 * 1024 * 1024


class Workbench:
    def __init__(self, config, *, demo=False, preferences=None):
        from .workbench_settings import WorkbenchPreferences, default_appearance

        self.preferences = preferences or WorkbenchPreferences(None)
        self.preferences.apply_connection(config)
        self.appearance = self.preferences.data.get("appearance", default_appearance())
        self.execution_permission = self.preferences.data.get("execution_permission", "ask")
        self._root_password_once = ""
        self.config = config
        saved = self.preferences.data.get("workspace")
        if saved and Path(saved).is_dir():
            config.workspace = saved
        self.browser_root = Path(config.workspace).resolve()
        self.demo = demo
        self._demo_memories = [
            {
                "id": "demo-memory",
                "content": "界面不堆砌功能介绍，优先保留工作空间。",
                "tags": ["界面", "偏好"],
                "kind": "decision",
                "importance": 4,
            }
        ]
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.revision = 0
        self.items = []
        self.pending = []
        self.permission = None
        self.permission_event = threading.Event()
        self.permission_answer = False
        self.busy = False
        self.ready = demo
        self.starting = False
        self.closing = False
        self.error = ""
        self.title = "新对话"
        self.session_path = None
        self.agent = None
        self.mcp = None
        self.worker = None
        self._assistant_id = None
        self._reasoning_id = None
        self._tool_ids = []
        self.started = 0.0
        self.last_reason = ""
        self._memory_dirty = False
        self.mcp_errors = []
        if demo:
            self._demo_items()

    def touch(self):
        with self.changed:
            self.revision += 1
            self.changed.notify_all()

    def start_agent(self):
        with self.lock:
            if self.starting or self.agent:
                return
            self.starting = True
            threading.Thread(target=self.initialize, daemon=True).start()

    def initialize(self):
        from .mcp.client import MCPManager
        from .providers.openai_compat import ModelClient
        from .tools import build_default_registry

        try:
            registry = build_default_registry(self.config)
            client = ModelClient(
                model=self.config.model,
                base_url=self.config.base_url,
                api_key=self.config.api_key,
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
                max_call_retries=self.config.max_call_retries,
                retry_base_delay=self.config.retry_base_delay,
            )
            self.mcp = MCPManager()
            self.mcp.connect_all(self.config.mcp_servers)
            self.mcp_errors = list(self.mcp.errors)
            for tool in self.mcp.tools():
                registry.register(tool)
            with self.lock:
                self.agent = Agent(self.config, client, registry, handler=self)
                self.agent.interjection_source = self.drain
                self.ready = True
                self.touch()
        except Exception as exc:
            with self.lock:
                self.error = str(exc)
                self.item("notice", text=f"初始化失败：{exc}", level="error")
                self.touch()

        finally:
            with self.lock:
                self.starting = False
                self.touch()

    def item(self, kind, **data):
        row = {"id": secrets.token_hex(8), "kind": kind, "time": time.time(), **data}
        self.items.append(row)
        self.touch()
        return row

    def find(self, ident):
        return next((i for i in reversed(self.items) if i["id"] == ident), None)

    def on_assistant_text(self, text, *, streaming=True):
        with self.lock:
            row = self.find(self._assistant_id)
            if not row:
                row = self.item("assistant", text="", streaming=True)
                self._assistant_id = row["id"]
            if streaming:
                row["text"] += text
            else:
                row["text"] = text
                row["streaming"] = False
                self._assistant_id = None
            self.touch()

    def on_reasoning(self, text):
        with self.lock:
            row = self.find(self._reasoning_id)
            if not row:
                row = self.item("reasoning", text="")
                self._reasoning_id = row["id"]
            row["text"] = (row["text"] + text)[-120000:]
            self.touch()

    def on_tool_start(self, name, arguments):
        with self.lock:
            row = self.item("tool", name=name, arguments=arguments, status="running", output="")
            self._tool_ids.append(row["id"])
            self._reasoning_id = None

    def on_tool_end(self, name, result, elapsed):
        with self.lock:
            row = next(
                (
                    self.find(i)
                    for i in self._tool_ids
                    if self.find(i) and self.find(i)["name"] == name
                ),
                None,
            )
            if row:
                self._tool_ids.remove(row["id"])
                output = str(getattr(result, "content", ""))
                row.update(
                    status="error" if getattr(result, "is_error", False) else "done",
                    output=output[:120000],
                    truncated=len(output) > 120000,
                    elapsed=elapsed,
                )
            self.touch()

    def on_notice(self, text, level="info"):
        with self.lock:
            self.item("notice", text=text, level=level)

    def on_turn_end(self, reason):
        with self.lock:
            self.last_reason = reason
            self.touch()

    def confirm(self, action, detail):
        with self.lock:
            self.permission_answer = False
            self.permission_event.clear()
            ident = secrets.token_hex(12)
            root = action == "以 root 身份执行命令"
            self.permission = {"id": ident, "action": action, "detail": detail, "root": root}
            self.touch()
        self.permission_event.wait(180)
        with self.lock:
            answer = self.permission_answer
            if root:
                self._root_password_once = ""
            self.permission = None
            self.touch()
            return answer and not self.closing

    def confirm_root(self, action, detail):
        if not self.confirm(action, detail):
            return ""
        with self.lock:
            password, self._root_password_once = self._root_password_once, ""
            return password

    def drain(self):
        with self.lock:
            result, self.pending = self.pending, []
            self.touch()
            return result

    def snapshot(self, after=-1):
        if after >= 0 and self.busy:
            time.sleep(0.08)  # Coalesce token bursts; at most ~12 browser updates/s.
        with self.changed:
            if after == self.revision and not self.closing:
                self.changed.wait(20)
            stats = asdict(self.agent.session.stats) if self.agent else {}
            return {
                "revision": self.revision,
                "ready": self.ready,
                "needs_setup": not self.ready and not self.starting,
                "error": self.error,
                "busy": self.busy,
                "title": self.title,
                "items": copy.deepcopy(self.items),
                "session_path": self.session_path,
                "model": self.config.model,
                "workspace": str(self.config.workspace),
                "pending": len(self.pending),
                "stats": stats,
                "started": self.started,
                "reason": self.last_reason,
                "demo": self.demo,
                "mcp_errors": self.mcp_errors,
                "appearance": copy.deepcopy(self.appearance),
                "execution_permission": self.execution_permission,
                "root_prompt": bool(self.permission and self.permission.get("root")),
                "permission": copy.deepcopy(self.permission),
            }

    def idle(self):
        if self.busy:
            raise ValueError("请先停止当前任务")
        if not self.ready:
            raise ValueError("Agent 尚未就绪")

    def send(self, text):
        text = str(text).strip()
        if not text or len(text) > 180000:
            raise ValueError("消息为空或超过 180,000 字符")
        with self.lock:
            if not self.ready or self.closing:
                raise ValueError("Agent 尚未就绪")
            self.item("user", text=text, interjection=self.busy)
            if self.busy:
                self.pending.append(text)
                self.touch()
                return
            self.busy = True
            self.started = time.time()
            self._assistant_id = self._reasoning_id = None
            if self.title == "新对话":
                self.title = text.splitlines()[0][:48]
            self.worker = threading.Thread(target=self._run, args=(text,), daemon=True)
            self.worker.start()
            self.touch()

    def _run(self, text):
        try:
            if self.demo:
                for chunk in ("这是离线预览。", "界面交互已接通；正式模式会调用本机 Agent。"):
                    time.sleep(0.25)
                    self.on_assistant_text(chunk)
                self.on_assistant_text(
                    "这是离线预览。界面交互已接通；正式模式会调用本机 Agent。", streaming=False
                )
            else:
                with self.lock:
                    if self._memory_dirty:
                        self.agent.refresh_system_prompt()
                        self._memory_dirty = False
                self.agent.run(text)
                while True:
                    with self.lock:
                        if not self.pending or self.closing or self.agent._interrupt.is_set():
                            break
                        tail = "\n\n".join(self.drain())
                    self.agent.run(tail)
        except Exception as exc:
            self.on_notice(str(exc), "error")
        finally:
            with self.lock:
                if self.agent:
                    try:
                        self.agent.session.title = self.title
                        self.session_path = str(
                            save_session(
                                self.agent.session,
                                Path(self.session_path) if self.session_path else None,
                            )
                        )
                    except Exception as exc:
                        self.item("notice", text=f"会话保存失败：{exc}", level="error")
                if self.pending:
                    self.item("notice", text="尚有插话未执行，请重新发送。", level="warn")
                self.pending.clear()
                for row in self.items:
                    if row.get("streaming"):
                        row["streaming"] = False
                    if row.get("status") == "running":
                        row["status"] = "cancelled"
                self._tool_ids.clear()
                self.busy = False
                self.permission = None
                self.touch()

    def cancel(self):
        with self.lock:
            self.permission_answer = False
            self.permission_event.set()
            if self.agent:
                self.agent.interrupt()
            self.touch()

    def sessions(self):
        if self.demo:
            return [
                {"path": "demo", "title": "工作台界面整理", "turns": 3, "saved_at": time.time()}
            ]
        return list_sessions(limit=200)

    def checked_session(self, path):
        if not isinstance(path, str) or path not in {s["path"] for s in self.sessions()}:
            raise ValueError("会话不存在")
        return Path(path)

    def restore(self, session):
        self.items = []
        self._assistant_id = self._reasoning_id = None
        calls = {}
        for m in session.messages:
            role = m.get("role")
            content = m.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content:
                self.item(role, text=content, streaming=False)
            if role == "assistant":
                for call in m.get("tool_calls", []):
                    fn = call.get("function", {})
                    calls[call.get("id")] = fn
            if role == "tool":
                fn = calls.get(m.get("tool_call_id"), {})
                self.item(
                    "tool",
                    name=fn.get("name", "tool"),
                    arguments=fn.get("arguments", ""),
                    output=str(content or "")[:120000],
                    status="history",
                )

    def action(self, op, body):
        if op == "models":
            from .workbench_settings import fetch_models, resolve_credentials

            with self.lock:
                endpoint, key = resolve_credentials(self.config, body)
            return {"models": fetch_models(endpoint, key)}
        with self.lock:
            if op == "set-workspace":
                self.idle()
                target = self.browse(body["path"])["path"]
                previous = self.config.workspace
                self.config.workspace = target
                try:
                    if self.agent:
                        self.agent.refresh_system_prompt()
                except Exception:
                    self.config.workspace = previous
                    raise
                self.touch()
                return {"ok": True, "workspace": target}
            if op == "memory-edit":
                from .profile import edited_memory, memory_revision, update_episode

                ident = body.get("id")
                if not isinstance(ident, str) or not ident:
                    raise ValueError("缺少记忆 ID")
                args = (body.get("content"), body.get("tags"), body.get("revision"))
                if self.demo:
                    matches = [i for i, row in enumerate(self._demo_memories) if row["id"] == ident]
                    if not matches:
                        raise ValueError("这条记忆已不存在")
                    index = matches[0]
                    updated = edited_memory(self._demo_memories[index], *args)
                    self._demo_memories[index] = updated
                else:
                    updated = update_episode(ident, *args, config=self.config)
                    self._memory_dirty = True
                self.touch()
                return {"ok": True, "memory": {**updated, "revision": memory_revision(updated)}}
            if op == "language":
                language = body.get("language")
                if language not in ("zh-CN", "en", "ja", "ru"):
                    raise ValueError("Invalid language")
                self.preferences.update(language=language)
                return {"ok": True}
            if op == "appearance":
                from .workbench_settings import validate_appearance

                appearance = validate_appearance(body)
                self.preferences.update(appearance=appearance)
                self.appearance = appearance
                self.touch()
                return {"ok": True}
            if op == "execution-permission":
                mode = body.get("mode")
                if mode not in ("ask", "allow", "root"):
                    raise ValueError("权限模式无效")
                if mode == "root" and not getattr(self.config, "allow_root", False):
                    raise ValueError("配置中已禁用 root 权限")
                self.preferences.update(execution_permission=mode)
                self.execution_permission = mode
                self.touch()
                return {"ok": True}
            if op == "root-password":
                password = body.get("password")
                if (
                    not self.permission
                    or not self.permission.get("root")
                    or body.get("id") != self.permission.get("id")
                ):
                    raise ValueError("该 root 确认已失效")
                if not isinstance(password, str) or not password or len(password) > 4096:
                    raise ValueError("root 密码无效")
                self._root_password_once = password
                self.permission_answer = True
                self.permission_event.set()
                return {"ok": True}
            if op == "send":
                self.send(body.get("text", ""))
            elif op == "cancel":
                self.cancel()
            elif op == "permission":
                if not self.permission or body.get("id") != self.permission["id"]:
                    raise ValueError("该确认已失效")
                if self.permission.get("root") and body.get("allow") is True:
                    raise ValueError("root 执行必须提交密码")
                self.permission_answer = body.get("allow") is True
                self.permission_event.set()
            elif op == "new":
                self.idle()
                if self.agent:
                    self.agent.reset()
                self.items = []
                self.title = "新对话"
                self.session_path = None
                self._assistant_id = self._reasoning_id = None
            elif op == "load":
                self.idle()
                if self.demo:
                    self._demo_items()
                else:
                    path = self.checked_session(body.get("path"))
                    session = load_session(path)
                    self.agent.session = session
                    self._memory_dirty = True
                    self.session_path = str(path)
                    self.title = session.title
                    self.restore(session)
            elif op == "rename":
                self.idle()
                title = str(body.get("title", "")).strip()[:100]
                if not title:
                    raise ValueError("请输入会话名称")
                if not self.demo:
                    path = self.checked_session(body.get("path"))
                    data = json.loads(path.read_text())
                    data["title"] = title
                    atomic_write_json(path, data)
                    if str(path) == self.session_path:
                        self.agent.session.title = self.title = title
                else:
                    self.title = title
            elif op == "delete":
                self.idle()
                if not self.demo:
                    path = self.checked_session(body.get("path"))
                    path.unlink()
                    if str(path) == self.session_path:
                        self.agent.reset()
                        self.items = []
                        self.title = "新对话"
                        self.session_path = None
            elif op == "settings":
                if self.busy or self.starting:
                    raise ValueError("请等待当前任务完成")
                model = str(body.get("model", "")).strip()
                workspace = Path(str(body.get("workspace", ""))).expanduser().resolve()
                temp = float(body.get("temperature", 0))
                tokens = int(body.get("max_tokens", 4096))
                if not model or len(model) > 200 or not workspace.is_dir():
                    raise ValueError("请检查模型名称与工作目录")
                if not (0 <= temp <= 2 and 256 <= tokens <= 131072):
                    raise ValueError("温度范围 0–2，输出上限范围 256–131072")
                from .providers.openai_compat import ModelClient
                from .workbench_settings import resolve_credentials

                endpoint, key = resolve_credentials(self.config, body)
                replacement = None
                if self.agent:
                    replacement = ModelClient(
                        model=model,
                        base_url=endpoint,
                        api_key=key,
                        temperature=temp,
                        max_tokens=tokens,
                        max_call_retries=self.config.max_call_retries,
                        retry_base_delay=self.config.retry_base_delay,
                    )
                connection = {
                    "model": model,
                    "base_url": endpoint,
                    "api_key": key,
                    "temperature": temp,
                    "max_tokens": tokens,
                }
                try:
                    self.preferences.update(connection=connection, workspace=str(workspace))
                except Exception:
                    if replacement:
                        replacement.close()
                    raise
                self.config.model, self.config.workspace = model, str(workspace)
                self.config.temperature, self.config.max_tokens = temp, tokens
                self.config.base_url, self.config.api_key = endpoint, key
                if self.agent:
                    previous = self.agent.client
                    self.agent.client = replacement
                    self.agent.refresh_system_prompt()
                    previous.close()
                elif not self.demo:
                    self.error = None
                    self.start_agent()
            else:
                raise ValueError("未知操作")
            self.touch()
            return {"ok": True}

    def catalog(self, kind, query=""):
        if kind == "settings":
            return {
                "model": self.config.model,
                "workspace": str(self.config.workspace),
                "temperature": self.config.temperature,
                "max_tokens": self.config.max_tokens,
                "base_url": self.config.base_url,
                "has_key": bool(self.config.api_key),
            }
        if kind == "appearance":
            return copy.deepcopy(self.appearance)
        if self.demo:
            rows = {
                "tools": [
                    {
                        "name": n,
                        "description": d,
                        "dangerous": danger,
                        "parameters": {"type": "object"},
                    }
                    for n, d, danger in [
                        ("read_file", "读取文本文件，支持分页。", False),
                        ("edit_file", "精确替换文件内容。", True),
                        ("run_command", "执行工作目录内的命令。", True),
                    ]
                ],
                "skills": [
                    {
                        "name": "impeccable",
                        "slug": "impeccable",
                        "summary": "界面设计",
                        "size": 8192,
                    }
                ],
                "memory": copy.deepcopy(self._demo_memories),
                "mcp": [],
            }.get(kind, [])
        elif kind == "tools":
            rows = (
                [
                    {
                        "name": t.name,
                        "description": t.description,
                        "dangerous": t.dangerous,
                        "parameters": t.parameters,
                    }
                    for t in self.agent.registry.all()
                ]
                if self.agent
                else []
            )
        elif kind == "skills":
            from .skills import load_skills

            rows = [
                {"name": s.name, "slug": s.slug, "summary": s.summary, "size": s.size}
                for s in load_skills(self.config).all()
            ]
        elif kind == "memory":
            from .profile import load_episodes

            rows = load_episodes(self.config) or []
        elif kind == "mcp":
            clients = {c.name: c for c in self.mcp.clients} if self.mcp else {}
            rows = [
                {
                    "name": s.name,
                    "transport": s.transport,
                    "status": (
                        "disabled"
                        if not s.enabled
                        else "connected"
                        if s.name in clients
                        else "error"
                        if self.ready
                        else "connecting"
                    ),
                    "tools": len(clients[s.name].tools) if s.name in clients else 0,
                }
                for s in self.config.mcp_servers
            ]
        else:
            raise ValueError("未知目录")
        if kind == "memory":
            from datetime import datetime

            from .profile import memory_revision

            def recorded(row):
                if row.get("created"):
                    return str(row["created"]).replace("T", " ")[:16]
                try:
                    return datetime.fromtimestamp(float(row["ts"])).strftime("%Y-%m-%d %H:%M")
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    return ""

            rows = [
                {**row, "recorded": recorded(row), "revision": memory_revision(row)}
                for row in reversed(rows)
            ]
            rows.sort(key=lambda row: row["recorded"], reverse=True)
        return [r for r in rows if query.casefold() in json.dumps(r, ensure_ascii=False).casefold()]

    def browse(self, value=""):
        current = Path(self.config.workspace).resolve()
        target = Path(value or current).resolve()
        home = Path.home().resolve()
        root = home if current.is_relative_to(home) and not self.demo else self.browser_root
        if not current.is_relative_to(root):
            root = current
        if not target.is_relative_to(root) or not target.is_dir():
            raise ValueError("不在可浏览目录内")

        def allowed(name):
            return (
                not name.startswith(".")
                and name not in {"config", "sessions", "contexts", "backups"}
                and not any(
                    k in name.lower() for k in ("secret", "password", "credential", "sudo_pass")
                )
            )

        if any(not allowed(part) for part in target.relative_to(root).parts):
            raise ValueError("该目录不可浏览")
        outside = not target.is_relative_to(current)
        rows = []
        for item in target.iterdir():
            if not allowed(item.name) or item.is_symlink():
                continue
            directory = item.is_dir()
            if not directory and not item.is_file():
                continue
            path = item if directory or outside else item.relative_to(current)
            rows.append(dict(name=item.name, path=str(path), directory=directory))
        rows.sort(key=lambda row: (not row["directory"], row["name"].casefold()))
        return dict(
            path=str(target),
            parent=str(target.parent) if target != root else "",
            current=target == current,
            outsideWorkspace=outside,
            entries=rows,
        )

    def files(self, relative="", preview=False, page=None):
        root = Path(self.config.workspace).resolve()
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError("文件不在当前工作目录内")
        forbidden = {
            ".git",
            ".ssh",
            ".gnupg",
            ".aws",
            ".azure",
            "config",
            "sessions",
            "contexts",
            "backups",
        }
        parts = path.relative_to(root).parts
        if any(
            p in forbidden
            or p.startswith(".env")
            or any(x in p.lower() for x in ("secret", "password", "sudo_pass", "credential"))
            for p in parts
        ):
            raise ValueError("该路径不提供界面预览")
        if preview:
            if not path.is_file() or (size := path.stat().st_size) > 50 * 1024 * 1024:
                raise ValueError("仅预览不超过 50 MB 的文本文件")
            chunk = 32 * 1024
            start = 0 if page is None else page * chunk
            if start < 0 or start >= max(size, 1):
                raise ValueError("预览位置无效，请重新打开文件")
            end = size if page is None else min(size, start + chunk)
            with path.open("rb") as stream:
                stream.seek(start)
                raw = stream.read(end - start + 3)
            left, right = 0, end - start
            if start:
                while left < min(3, len(raw)) and raw[left] & 0xC0 == 0x80:
                    left += 1
            while right < len(raw) and raw[right] & 0xC0 == 0x80:
                right += 1
            raw = raw[left:right]
            if b"\0" in raw:
                raise ValueError("无法预览二进制文件")
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError("文件不是 UTF-8 文本") from None
            return {"path": str(path.relative_to(root)), "text": text, "more": end < size}
        if not path.is_dir():
            raise ValueError("目录不存在")
        children = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
        rows = []
        for p in children:
            if p.is_symlink() or p.name.startswith(".") or p.name in forbidden:
                continue
            if any(x in p.name.lower() for x in ("secret", "password", "sudo_pass", "credential")):
                continue
            rows.append({"name": p.name, "path": str(p.relative_to(root)), "directory": p.is_dir()})
            if len(rows) >= 400:
                break
        return {"path": str(path.relative_to(root)), "entries": rows}

    def close(self):
        self.closing = True
        self.cancel()
        if self.worker:
            self.worker.join(timeout=5)
        if self.agent:
            self.agent.close()
        if self.mcp:
            self.mcp.close()

    def _demo_items(self):
        self.items = []
        self.title = "工作台界面整理"
        self.item("user", text="把工具执行记录收进右侧，聊天区只保留对话。文件预览也放在一起。")
        self.item(
            "tool",
            name="read_file",
            arguments={"path": "src/openmoon/tui.py", "limit": 80},
            status="done",
            elapsed=0.04,
            output='1  class MoonApp(App):\n2      TITLE = "OpenMoon"\n3      ENABLE_COMMAND_PALETTE = False',
        )
        self.item(
            "tool",
            name="edit_file",
            arguments={"path": "src/openmoon/web/workbench.css"},
            status="done",
            elapsed=0.12,
            output="已更新布局与窄屏断点。",
        )
        self.item(
            "assistant",
            text="已分开。对话留在中间，执行记录在右侧按时间排列。\n\n工具参数与返回内容默认折叠；点开记录就能查看。文件预览和执行记录共用侧栏，不会挤占输入区。\n\n```css\n.workspace {\n  grid-template-columns: 248px minmax(0, 1fr);\n}\n```\n\n窄屏下，侧栏会改成抽屉。",
            streaming=False,
        )


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, workbench):
        self.workbench = workbench
        self.token = secrets.token_urlsafe(32)
        super().__init__(address, Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *args):
        pass  # Never log credentials, filenames or conversation content.

    def reply(self, value, status=200, mime="application/json; charset=utf-8"):
        raw = (
            json.dumps(value, ensure_ascii=False).encode()
            if not isinstance(value, bytes)
            else value
        )
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authorized(self):
        expected = urlsplit(self.server.origin).netloc
        if self.headers.get("Host") != expected:
            self.reply({"error": "Invalid host"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin and origin != self.server.origin:
            self.reply({"error": "Cross-origin request denied"}, 403)
            return False
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not secrets.compare_digest(token, self.server.token):
            self.reply({"error": "请通过本机启动入口打开工作台"}, 401)
            return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        if not url.path.startswith("/api/"):
            if self.headers.get("Host") != urlsplit(self.server.origin).netloc:
                self.reply({"error": "Invalid host"}, 403)
                return
            name = "index.html" if url.path == "/" else url.path.lstrip("/")
            path = (ASSETS / name).resolve()
            if not path.is_relative_to(ASSETS.resolve()) or not path.is_file():
                self.reply({"error": "Not found"}, 404)
                return
            payload = path.read_bytes()
            if name == "index.html":
                language = self.server.workbench.preferences.data.get("language")
                if language in ("en", "ja", "ru"):
                    payload = payload.replace(b'lang="zh-CN"', f'lang="{language}"'.encode(), 1)
            self.reply(
                payload, mime=mimetypes.guess_type(path)[0] or "application/octet-stream"
            )
            return
        if not self.authorized():
            return
        q = parse_qs(url.query)
        value = lambda key, default="": q.get(key, [default])[0]
        w = self.server.workbench
        try:
            if url.path == "/api/state":
                snapshot = w.snapshot(int(value("after", "-1")))
                with w.lock:
                    raw = json.dumps(snapshot, ensure_ascii=False).encode()
                self.reply(raw)
            elif url.path == "/api/sessions":
                self.reply(w.sessions())
            elif url.path == "/api/catalog":
                self.reply(w.catalog(value("kind"), value("q")))
            elif url.path == "/api/browse":
                self.reply(w.browse(value("path")))
            elif url.path == "/api/files":
                self.reply(w.files(value("path"), value("preview") == "1", int(value("page", "0"))))
            elif url.path == "/api/export":
                with w.lock:
                    rows = [
                        {"role": i["kind"], "content": i.get("text", "")}
                        for i in w.items
                        if i["kind"] in ("user", "assistant")
                    ]
                    self.reply({"title": w.title, "messages": rows})
            elif url.path == "/api/skill":
                if w.demo:
                    self.reply({"text": "# Impeccable\n\n界面设计技能 · 离线预览"})
                else:
                    from .skills import load_skills

                    skill = load_skills(w.config).get(value("slug"))
                    if not skill or not skill.path:
                        raise ValueError("技能不存在")
                    self.reply({"text": skill.path.read_text(encoding="utf-8")[:200000]})
            else:
                self.reply({"error": "Not found"}, 404)
        except (ValueError, OSError, TypeError) as exc:
            self.reply({"error": str(exc)}, 400)
        except Exception:
            self.reply({"error": "读取失败，请检查本机数据"}, 500)

    def do_POST(self):
        if not self.authorized():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("请求大小超限")
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                raise ValueError("仅接受 JSON 请求")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("请求格式错误")
            op = urlsplit(self.path).path.removeprefix("/api/")
            self.reply(self.server.workbench.action(op, body))
        except (ValueError, OSError, TypeError) as exc:
            self.reply({"error": str(exc)}, 400)
        except Exception:
            self.reply({"error": "操作失败，原会话仍保留"}, 500)


def run_web(config, *, port=0, open_browser=True, demo=False, on_ready=None):
    from .config import CONFIG_DIR
    from .skills import skills_dir
    from .workbench_settings import WorkbenchPreferences

    if not demo:
        skills_dir(config)
    preferences = WorkbenchPreferences(None if demo else CONFIG_DIR / "workbench.json")
    workbench = Workbench(config, demo=demo, preferences=preferences)
    server = Server(("127.0.0.1", port), workbench)
    url = server.origin + "/#" + server.token
    print("OpenMoon 工作台已启动，关闭此窗口退出。", flush=True)
    if on_ready:
        on_ready(url)
    if not demo:
        if config.model and config.base_url:
            workbench.start_agent()
    if open_browser:
        if not webbrowser.open(url):
            print(f"请在本机浏览器打开：{url}", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        workbench.close()
