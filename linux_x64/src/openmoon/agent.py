"""The agent loop: model -> tool calls -> results -> model, until done.

This module is UI-agnostic. It reports progress through an ``EventHandler``
protocol so the CLI (or any other front-end) can render it however it likes.
"""

from __future__ import annotations

import inspect
import copy
import itertools
import json
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .config import Config
from .context import (
    COMPRESS_PROMPT,
    apply_compression,
    build_compress_input,
    collapse_old_tool_results,
    history_tokens,
    estimate_tokens,
)
from .prompts import build_system_prompt
from . import handoff, receipts, economy, local_ops
from .providers.openai_compat import ModelClient, RequestCancelled, parse_tool_arguments
from .storage import atomic_write_text
from .tools.base import ToolContext, ToolRegistry, ToolResult

MAX_TOOL_RESULT_CHARS = 24_000

#: 超过这个字符数的工具输出会落盘，上下文只留头尾。
#: 截断会丢信息（变傻），落盘不会——需要细节时用 read_file 带 offset 读全文。
TOOL_SPILL_THRESHOLD = 4_000
TOOL_SPILL_HEAD = 1_600
TOOL_SPILL_TAIL = 1_200
TOOL_SPILL_DIR = Path(tempfile.gettempdir()) / "openmoon_tools"


def _gc_spill_dir(max_files: int = 200) -> None:
    try:
        files = sorted(TOOL_SPILL_DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime)
        for old in files[:-max_files]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def spill_tool_output(content: str, compact=False) -> str:
    """超长工具输出落盘，上下文只保留头尾 + 文件路径。"""
    total = len(content)
    try:
        TOOL_SPILL_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        _gc_spill_dir()
        path = TOOL_SPILL_DIR / f"{int(time.time() * 1000)}_{secrets.token_hex(3)}.txt"
        atomic_write_text(path, content)
    except OSError:
        keep = TOOL_SPILL_HEAD + TOOL_SPILL_TAIL
        return (
            content[:keep]
            + f"\n\n... [工具输出过长（{total} 字符），已裁剪到前 {keep} 字符]"
        )

    if compact:
        return f'{total} 字符，全文 {path}（read_file 分页）\n{content[:850]}\n…\n{content[-350:]}'
    head = content[:TOOL_SPILL_HEAD]
    tail = content[-TOOL_SPILL_TAIL:] if total > TOOL_SPILL_TAIL else ""
    omitted = total - len(head) - len(tail)
    return (
        f"{head}\n\n... [中间省略 {omitted} 字符。全文已保存到 {path}，"
        f"需要细节就用 read_file 带 offset/limit 读它，或用 grep_search 搜它] ...\n\n{tail}"
    )


class FanoutHandler:
    """一个事件喂两个输出面 —— 工作区拿全量，聊天区只拿对话。

    这是"工作区永远有思考过程、聊天区只装对话"的关键。之前 out 是二选一：
    后台插话轮次要么全走静音（工作区丢思考），要么全走工作区（聊天区丢对话）。
    扇出后两个窗口同时收事件，各自决定显示什么：

    - work（工作区 RichHandler）：收**全部**事件，思考/工具/对话一个不少，
      工作区任何时候都不静音。
    - chat（聊天区 QuietHandler）：自己只挑对话吐出来，工具/思考它内部吞掉。

    不 import ui 模块，靠鸭子类型——两边都只要实现 EventHandler 那几个回调。
    """

    def __init__(self, work: "EventHandler", chat: "EventHandler | None" = None):
        self.work = work
        self.chat = chat

    def on_assistant_text(self, text: str, *, streaming: bool = True) -> None:
        self.work.on_assistant_text(text, streaming=streaming)
        if self.chat is not None:
            self.chat.on_assistant_text(text, streaming=streaming)

    def on_reasoning(self, text: str) -> None:
        self.work.on_reasoning(text)
        if self.chat is not None:
            self.chat.on_reasoning(text)

    def on_tool_start(self, name: str, arguments: dict[str, Any]) -> None:
        self.work.on_tool_start(name, arguments)
        if self.chat is not None:
            self.chat.on_tool_start(name, arguments)

    def on_tool_end(self, name: str, result: ToolResult, elapsed: float) -> None:
        self.work.on_tool_end(name, result, elapsed)
        if self.chat is not None:
            self.chat.on_tool_end(name, result, elapsed)

    def on_notice(self, text: str, level: str = "info") -> None:
        self.work.on_notice(text, level)
        if self.chat is not None:
            self.chat.on_notice(text, level)

    def on_turn_end(self, reason: str) -> None:
        self.work.on_turn_end(reason)
        if self.chat is not None:
            self.chat.on_turn_end(reason)

    def confirm(self, action: str, detail: str) -> bool:
        # 权限确认永远走工作区——聊天区不弹窗，后台轮次也不抢终端。
        fn = getattr(self.work, "confirm", None)
        return bool(fn(action, detail)) if fn is not None else True


class EventHandler(Protocol):
    """Callbacks the agent emits while working."""

    def on_assistant_text(self, text: str, *, streaming: bool = True) -> None: ...
    def on_reasoning(self, text: str) -> None: ...
    def on_tool_start(self, name: str, arguments: dict[str, Any]) -> None: ...
    def on_tool_end(self, name: str, result: ToolResult, elapsed: float) -> None: ...
    def on_notice(self, text: str, level: str = "info") -> None: ...
    def on_turn_end(self, reason: str) -> None: ...


class NullHandler:
    """Default no-op handler."""

    def on_assistant_text(self, text: str, *, streaming: bool = True) -> None: ...
    def on_reasoning(self, text: str) -> None: ...
    def on_tool_start(self, name: str, arguments: dict[str, Any]) -> None: ...
    def on_tool_end(self, name: str, result: ToolResult, elapsed: float) -> None: ...
    def on_notice(self, text: str, level: str = "info") -> None: ...
    def on_turn_end(self, reason: str) -> None: ...


@dataclass
class TurnStats:
    iterations: int = 0
    tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed: float = 0.0
    compressions: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class Session:
    """Mutable conversation state, separate from the loop that drives it."""

    messages: list[dict[str, Any]] = field(default_factory=list)
    title: str = "新会话"
    created_at: float = field(default_factory=time.time)
    stats: TurnStats = field(default_factory=TurnStats)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "created_at": self.created_at,
            "messages": copy.deepcopy(self.messages),
            "stats": dict(vars(self.stats)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        return cls(
            messages=data.get("messages", []),
            title=data.get("title", "新会话"),
            created_at=data.get("created_at", time.time()),
            stats=TurnStats(
                **{
                    k: v
                    for k, v in data.get("stats", {}).items()
                    if k in TurnStats.__dataclass_fields__
                }
            ),
        )


class Agent:
    """Drives the model/tool conversation loop."""

    def __init__(
        self,
        config: Config,
        client: ModelClient,
        registry: ToolRegistry,
        *,
        handler: EventHandler | None = None,
        session: Session | None = None,
    ):
        self.config = config
        self.client = client
        self.registry = registry
        self.handler: EventHandler = handler or NullHandler()
        #: 聊天区专用的渲染器（静音版：只出答复，不出工具/思考）。
        #: 有它的时候就扇出：工作区拿全量，聊天区只拿对话。为 None 则所有
        #: 输出走 self.handler。见 out 属性。
        self.chat_handler: EventHandler | None = None
        #: 扇出器：把同一条事件同时喂给工作区与聊天区（见 FanoutHandler）。
        self._fanout = FanoutHandler(self.handler, None)
        self.session = session or Session()
        self._system_prompt = ""
        self.refresh_system_prompt()
        self._pending_reasoning = ""
        #: Optional 实时插话源：一个无参 callable，返回自上次调用以来用户
        #: 通过插话窗口送入的新消息列表。在每轮请求模型前抽取一次。
        self.interjection_source: Callable[[], list[str]] | None = None
        #: 忙碌锁。一轮运行期间持有；后台插话线程据此判断OpenMoon是否闲着。
        #: 闲时插话起一整轮，忙时只塞进当前上下文——两条路都由这把锁分开。
        self._busy = threading.Lock()
        #: 插话打断标志。流式生成/工具执行中途收到插话时置位，当前这次
        #: 生成会主动掐断，优先回到插话上——这是"插话最高优先"的开关。
        self._interrupt = threading.Event()
        #: 是否正跑后台插话轮次（影响权限确认走不走交互提示）。
        self._background_turn = False

    # ------------------------------------------------------------------
    @property
    def is_busy(self) -> bool:
        """OpenMoon当前是否正在跑一轮（含工具执行）。"""
        locked = self._busy.acquire(blocking=False)
        if locked:
            self._busy.release()
        return not locked

    # ------------------------------------------------------------------
    @property
    def out(self) -> EventHandler:
        """本轮输出发往哪里 —— 一个脑子、两个输出面，永远同时喂两边。

        - 工作区（self.handler）：收**全部**事件，思考/工具/对话一个不少。
          任何时候都不静音，所以工作区永远看得到完整过程。
        - 聊天区（self.chat_handler）：内部只挑对话吐出来，工具/思考它吞掉。
          于是聊天区窗口干净，只有OpenMoon的话，前台后台都同步。

        扇出（FanoutHandler）保证两边都拿到事件；前台轮次和后台插话轮次
        的唯一区别只是 __background_turn（影响权限确认要不要弹窗），
        输出面完全一致。上下文、工具、记忆全程共用同一份。
        """
        if self.chat_handler is not None:
            return self._fanout
        return self.handler

    # ------------------------------------------------------------------
    @property
    def messages(self) -> list[dict[str, Any]]:
        return self.session.messages

    def set_hero(self, hero) -> None:
        """已废弃：OpenMoon就是OpenMoon本人，不挂角色卡。保留空实现只为兼容旧调用点。"""
        return

    def refresh_system_prompt(self) -> None:
        self._system_prompt = build_system_prompt(self.config, self.registry)
        # 当贝这类「无原生 function calling」的后端：把工具 schema 也写进
        # system prompt，并教它用约定 JSON 调工具。
        from .providers.dangbei import DangbeiClient

        if isinstance(self.client, DangbeiClient):
            self._system_prompt += self._dangbei_tool_block()
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = self._system_prompt

    def _dangbei_tool_block(self) -> str:
        """给当贝后端补一段工具调用说明 + 完整 schema。"""
        schemas = self.registry.schemas() or []
        if not schemas:
            return ""
        lines = [
            "\n# 工具调用（重要）\n",
            "这个后端不支持原生 function calling。要调用工具时，",
            "只输出一个 JSON 对象，不要包 markdown、不要加解释：\n",
            '{"tool": "工具名", "args": {参数对象}}\n',
            "一次只调一个。调完会收到结果，再继续。",
            "可以给最终答案时，直接输出普通文本即可。\n",
            "\n可用工具及参数：\n",
        ]
        for s in schemas:
            fn = s.get("function", s)
            name = fn.get("name", "")
            desc = (fn.get("description", "") or "").split("\n")[0][:80]
            params = fn.get("parameters", {})
            props = (params or {}).get("properties", {}) or {}
            required = set((params or {}).get("required", []) or [])
            arg_bits = [
                f"{k}{'(必填)' if k in required else ''}: "
                f"{(v or {}).get('type', 'any')}"
                for k, v in props.items()
            ]
            arg_str = ", ".join(arg_bits) if arg_bits else "无"
            lines.append(f"- {name}: {desc}  参数: {arg_str}")
        return "\n".join(lines) + "\n"

    def _ensure_system(self) -> None:
        if not self.messages or self.messages[0].get("role") != "system":
            self.messages.insert(0, {"role": "system", "content": self._system_prompt})
        else:
            self.messages[0]["content"] = self._system_prompt

    def reset(self) -> None:
        if not self._busy.acquire(blocking=False):
            raise RuntimeError("当前轮次尚未停止，请取消后再清空会话")
        try:
            self.session = Session()
            self._interrupt.clear()
        finally:
            self._busy.release()

    def interrupt(self) -> None:
        """请求中断当前这一轮（流式请求会在下一个 chunk 处停）。"""
        self._interrupt.set()

    def set_handler(self, handler: EventHandler) -> None:
        self.handler = handler
        self._fanout.work = handler

    def set_chat_handler(self, chat: EventHandler | None) -> None:
        """挂上聊天区渲染器（只出对话）。挂上后 out 就扇出到两个窗口。"""
        self.chat_handler = chat
        self._fanout.chat = chat

    # ------------------------------------------------------------------
    def _maybe_compress(self, schemas=None) -> None:
        """Summarise old history when it grows past the configured threshold."""
        threshold = self.config.compress_threshold
        if threshold <= 0:
            return
        # 无条件先做一次轻量折叠：把较早的工具输出压到 1200 字符以内，
        # 最近 keep_recent 条不动。滚动压缩比"等爆了再压"便宜得多，
        # 而且每次只压超长的，正常情况下几乎不触发。
        collapsed = collapse_old_tool_results(
            self.messages, keep_recent=self.config.keep_recent_messages
        )
        if collapsed:
            self.out.on_notice(f"已精简 {collapsed} 条历史工具输出")
        used = history_tokens(self.messages) + estimate_tokens(
            json.dumps(self.registry.schemas() if schemas is None else schemas, ensure_ascii=False)
        )
        if used < threshold:
            return

        # Second pass: ask the model for a running summary.
        body = self.messages[1:] if self.messages else []
        if len(body) <= self.config.keep_recent_messages:
            return
        transcript = build_compress_input(body)
        if not transcript.strip():
            return
        self.out.on_notice("正在压缩历史上下文…")
        try:
            result = self._stream_request(
                [
                    {
                        "role": "user",
                        "content": COMPRESS_PROMPT.format(history=transcript),
                    }
                ],
                tools=None,
            )
        except RequestCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - compression is best-effort
            self.out.on_notice(f"上下文压缩失败，已跳过: {exc}", "warn")
            return
        summary = (result.content or "").strip()
        if not summary:
            return
        self.session.messages = apply_compression(
            self.messages, summary, self.config.keep_recent_messages
        )
        self.session.stats.compressions += 1
        self.out.on_notice(
            f"上下文已压缩 (摘要 {len(summary)} 字，现约 "
            f"{history_tokens(self.messages)} tokens)"
        )

    # ------------------------------------------------------------------
    def _execute_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if name != 'run_command':
            return self._dispatch_tool(name, arguments)
        try:
            cmd = arguments.get('command')
            result = None
            if isinstance(cmd, str) and local_ops.is_shortcut(cmd):
                if set(arguments) != {'command'}:
                    return ToolResult('[interceptor_error] 快捷指令仅支持 command', is_error=True)
                result = local_ops.shortcut(self.config, cmd, self._dispatch_tool)
            if result is None:
                result = self._dispatch_tool(name, arguments)
            if result.is_error and result.exit_code:
                # 命令确实跑完了，只是退出码非 0 —— 那是命令自己的结果，不是拦截器出错。
                result = ToolResult(result.content, exit_code=result.exit_code)
            status = 'interceptor_error' if result.is_error else 'interceptor_success'
            return ToolResult(
                f'[{status}] {result.content}', is_error=result.is_error, exit_code=result.exit_code
            )
        except (RequestCancelled, KeyboardInterrupt):
            raise
        except Exception as exc:
            return ToolResult(f'[interceptor_error] {type(exc).__name__}，执行状态未知，先核实再重试', is_error=True)

    def _dispatch_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        tool = self.registry.get(name)
        if tool is None:
            return ToolResult(
                f"未知工具 '{name}'。可用工具: {', '.join(self.registry.names())}",
                is_error=True,
            )

        mode = getattr(self.handler, "execution_permission", "ask")
        ask_permission = self._ask_permission
        if mode == "allow":
            ask_permission = lambda action, detail: action != "以 root 执行命令"
        elif mode == "root":
            ask_permission = lambda action, detail: True
        ctx = ToolContext(
            workspace=self.config.workspace,
            config=self.config,
            ask_permission=ask_permission,
            approve_all=(self.config.auto_approve or mode == "allow"),
            cancel_event=self._interrupt,
        )
        ctx.execution_permission = mode
        if mode == "root":
            def root_permission(action, detail):
                asker = getattr(self.handler, "confirm_root", None)
                if asker is None:
                    return False
                password = asker(action, detail)
                if not password:
                    return False
                ctx.root_password = password
                return True
            ctx.ask_permission = root_permission
        self.out.on_tool_start(name, arguments)
        started = time.monotonic()
        try:
            result = tool.run(ctx, arguments)
        finally:
            if hasattr(ctx, "root_password"):
                ctx.root_password = ""
        elapsed = time.monotonic() - started

        result.content = self.redact_secrets(result.content, verify_candidates=False)
        if (handoff.enabled() and name in ('glob_files', 'grep_search', 'list_dir')
                and not result.is_error and len(result.content) > 3200):
            result = ToolResult(spill_tool_output(result.content, compact=True))
        elif len(result.content) > TOOL_SPILL_THRESHOLD:
            result = ToolResult(
                spill_tool_output(result.content),
                is_error=result.is_error,
                exit_code=result.exit_code,
            )
        self.out.on_tool_end(name, result, elapsed)
        return result

    def _ask_permission(self, action: str, detail: str) -> bool:
        if self.config.auto_approve and action != "以 root 执行命令":
            return True
        # 后台插话轮次：此刻没有主窗口 prompt 可弹，弹了会抢终端。
        # 没有确认界面时拒绝危险操作，而不是提升后台权限。
        if getattr(self, "_background_turn", False):
            self.out.on_notice(f"后台轮次无法确认，已拒绝：{action}", "warn")
            return False
        asker = getattr(self.handler, "confirm", None)
        if asker is None:
            return False
        return bool(asker(action, detail))

    def _translate_reply(self, chunk) -> None:
        """默认保留段落和代码缩进，只有显式开启单行模式才压缩。"""
        if not getattr(self.config, "reply_single_line", False):
            return
        try:
            from .text_style import to_single_line
        except Exception:  # noqa: BLE001
            return

        if chunk.content:
            chunk.content = to_single_line(chunk.content)

        for tc in chunk.tool_calls or []:
            if tc.arguments:
                continue  # 工具参数不碰，JSON 里的换行有语义

    #: 问句里出现这些词，就认定"对方在问记忆里的东西"，先替他翻一遍。
    _MEMORY_TRIGGER = re.compile(
        r"记得|记不记得|还记得|忘了|忘记|上次|之前说|以前说|说过|聊过|提过|跟你讲|和你讲"
    )

    def _auto_memory_recall(self, text: str, limit: int = 4) -> str:
        """Quick BM25 pass over stored transcripts; returns formatted snippets."""
        if not self._MEMORY_TRIGGER.search(text):
            return ""
        from .tools.deep_memory import _collect, hybrid_search

        docs = _collect(self.config)
        if not docs:
            return ""
        query = self._MEMORY_TRIGGER.sub(" ", text).strip() or text
        hits = hybrid_search(docs, query, limit + 4, exclude_after=time.time() - 120)
        # 把"就是这句话本身"的片段剔掉——自己搜自己没意义
        bare = text.strip()
        hits = [(s, d) for s, d in hits if bare and bare not in d.text][:limit]
        if not hits:
            return ""
        lines: list[str] = []
        for _score, doc in hits:
            when = (
                time.strftime("%Y-%m-%d", time.localtime(doc.ts))
                if doc.ts
                else "日期不明"
            )
            who = {"user": "用户", "assistant": "我", "note": "笔记"}.get(
                doc.role, doc.role
            )
            body = doc.text.replace("\n", " ")[:220]
            lines.append(f"- [{when}][{who}] {body}")
        return "\n".join(lines)

    def _observe_user(self, text: str) -> None:
        """Fold this message into the long-term personality profile."""
        if not getattr(self.config, "profile_enabled", True):
            return
        try:
            from .profile import record_turn

            # Never let the secret phrase become training data for the persona
            # or end up quoted back into a saved session.
            record_turn(self.redact_secrets(text), self.config)
        except Exception:  # noqa: BLE001 - observation must never break a turn
            pass

    def redact_secrets(self, text: str, *, verify_candidates: bool = True) -> str:
        """Redact configured API credentials before storage."""
        if not text:
            return text
        known = set(getattr(self, "_known_secrets", set()))
        api_key = getattr(self.config, "api_key", "")
        if api_key and len(api_key) >= 6:
            known.add(api_key)
        self._known_secrets = known
        for secret in sorted(known, key=len, reverse=True):
            text = text.replace(secret, "[已隐藏凭据]")
        return text

    def _stream_request(self, messages, tools=None, on_chunk=None):
        kwargs = {"tools": tools, "on_chunk": on_chunk}
        if "cancel_event" in inspect.signature(self.client.stream).parameters:
            kwargs["cancel_event"] = self._interrupt
        if self._interrupt.is_set():
            raise RequestCancelled()
        result = None
        try:
            result = self.client.stream(copy.deepcopy(messages), **kwargs)
        finally:
            try:
                from . import project_cost
                project_cost.add(self.config,self.session.created_at,getattr(result,'usage',None),result is None)
            except Exception as exc:
                self.out.on_notice(f'项目用量未保存：{type(exc).__name__}', 'warn')
        if self._interrupt.is_set():
            raise RequestCancelled()
        return result

    def close(self) -> None:
        self.interrupt()
        from .persist import close_reflection

        close_reflection(self)
        close = getattr(self.client, "close", None)
        if close:
            close()

    def _drain_interjections(self) -> int:
        """把插话窗口送入的新消息追加进会话上下文，返回追加条数。

        由 self.interjection_source 提供（通常读 FIFO）。没有消息时是空操作。
        插话是"同时在线"——不打断当前生成，而是让下一轮开口就接住用户的话。
        """
        if self.interjection_source is None:
            return 0
        try:
            lines = self.interjection_source()
        except Exception as exc:  # noqa: BLE001 — 插话通道坏了不该拖垮整轮
            self.out.on_notice(f"插话通道读取失败: {exc}", "warn")
            return 0
        count = 0
        for line in lines:
            text = self.redact_secrets(line.strip())
            if not text:
                continue
            self.session.messages.append({"role": "user", "content": text})
            self.out.on_notice(f"收到插话：{text}", "info")
            count += 1
        return count

    def run(
        self, user_input: str, *, on_stream: Callable[[str], None] | None = None
    ) -> str:
        """Run one full turn: append the user message and loop until the model stops.

        The loop is deliberately flat:

            stream -> (assistant message) -> execute tools -> append results -> stream ...

        so a tool result is always committed to the transcript *before* the next
        request is made.
        """
        with self._busy:
            return self._run_locked(user_input, on_stream=on_stream)

    def _run_locked(
        self, user_input: str, *, on_stream: Callable[[str], None] | None = None
    ) -> str:
        """One transactional conversation loop; tools always have paired results."""
        self._interrupt.clear()
        self._ensure_system()
        user_input = self.redact_secrets(user_input)
        if not user_input.strip():
            return ""
        from .workspace_route import Route
        route = Route(self)
        try:
            return Agent._run_in_workspace(self, user_input, route, on_stream=on_stream)
        finally:
            route.finish()

    def _run_in_workspace(self, user_input: str, route, *, on_stream=None) -> str:
        from . import workspace_route
        text = user_input.strip()
        try:
            from .aliases import observe
            observe(self.config, text)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass
        try:
            if text.split(maxsplit=1)[:1] == ['/benchmark']:
                from .benchmark import report
                reply = report(self, text)
            elif text == '查看交接':
                reply = (handoff.load(self.config) or '当前工作区暂无交接。') if handoff.enabled() else '交接已关闭。'
            elif text == '任务用量' or text.startswith('离线技能'):
                reply = local_ops.command(self.config, text, self._execute_tool)
            else:
                shortcut = self._execute_tool('run_command', {'command': text}) if local_ops.is_shortcut(text) else None
                if shortcut is not None:
                    reply = self.redact_secrets(shortcut.content, verify_candidates=False)
                    self.messages.extend([{'role': 'user', 'content': self.redact_secrets(text)},
                                          {'role': 'assistant', 'content': reply}])
                else:
                    reply = local_ops.automatic(self.config, text, self._execute_tool)
                if reply is None and handoff.enabled():
                    from .symbolic_memory import direct
                    reply = direct(self.config, text)
                    if reply is not None:
                        reply = self.redact_secrets(reply, verify_candidates=False)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            reply = f'本地操作失败：{type(exc).__name__}'
        if reply is not None:
            self.session.stats = TurnStats(compressions=self.session.stats.compressions)
            self.out.on_assistant_text(reply, streaming=False)
            self.out.on_turn_end('completed')
            return reply
        from . import evolution
        trace = evolution.Trace(self.config)
        if user_input.strip() == '进化' or user_input.startswith('进化 '):
            reply = evolution.command(self.config, user_input)
            self.messages.extend([dict(role='user', content=user_input), dict(role='assistant', content=reply)])
            self.out.on_assistant_text(reply, streaming=False)
            self.out.on_turn_end('completed')
            return reply
        repair_expanded = False
        question = user_input
        task = local_ops.Task()
        last_test = ''
        note = ''
        if handoff.enabled() and handoff.resume(question):
            note = handoff.load(self.config)
        memory_hint = ''
        from . import project_memory
        if handoff.enabled():
            try:
                projects = project_memory.candidates(self.config, question)
                if projects:
                    note = self.redact_secrets(projects, verify_candidates=False)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        self._observe_user(user_input)
        if not note:
            try:
                if handoff.enabled():
                    from .symbolic_memory import hint
                    memory_hint = hint(self.config, question)
                if not memory_hint and getattr(self.config, 'auto_memory_search', False):
                    memory_hint = (self._auto_memory_recall(user_input) or '')[:48]
                if memory_hint:
                    memory_hint = self.redact_secrets(memory_hint, verify_candidates=False)
            except Exception as exc:
                self.out.on_notice(f'记忆检索跳过：{type(exc).__name__}', 'warn')
        self.messages.append({"role": "user", "content": user_input})
        if self.session.title == "新会话":
            self.session.title = user_input.strip().splitlines()[0][:40]
        stats = TurnStats(compressions=self.session.stats.compressions)
        start = time.monotonic()
        final_parts = []
        request_active = False
        last_command = ""
        reason = "completed"
        repeat_sig, repeat_count = None, 0
        nudge_budget = max(0, getattr(self.config, "goal_nudge", 0))
        nudges = 0
        from .providers.dangbei import DangbeiClient
        menu = economy.Menu(self.registry.schemas(), question, not isinstance(self.client, DangbeiClient) and self.config.max_iterations != 1)
        max_iterations = self.config.max_iterations
        iterations = (
            itertools.count(1) if max_iterations <= 0 else range(1, max_iterations + 1)
        )
        try:
            for iteration in iterations:
                stats.iterations = iteration
                if self._interrupt.is_set():
                    raise RequestCancelled()
                if '…' in memory_hint:
                    menu.open.add('memory')
                schemas = menu.schemas()
                from . import file_batch
                batch_enabled = (handoff.enabled() and not isinstance(self.client, DangbeiClient)
                                 and file_batch.available(question, schemas))
                focused = (batch_enabled and not repair_expanded and max_iterations != 1
                           and file_batch.RESTORE not in self.registry.names()
                           and file_batch.wants_focus(question))
                if focused:
                    schemas = file_batch.focused(schemas)
                elif batch_enabled:
                    schemas = [*schemas, file_batch.SCHEMA]
                if not focused and not getattr(self, '_background_turn', False) and not isinstance(self.client, DangbeiClient):
                    schemas = [*schemas, workspace_route.SCHEMA]
                self._maybe_compress(schemas)
                self._drain_interjections()
                pending = []
                streamed = []
                streamed_reasoning = []
                # A provider without native tool calling must parse its full JSON
                # before presenting content; do not stream its raw tool envelope.
                from .providers.dangbei import DangbeiClient

                can_stream = not isinstance(self.client, DangbeiClient)

                def on_chunk(piece):
                    if self._interrupt.is_set():
                        raise RequestCancelled()
                    new = self._peek_and_drain()
                    if new:
                        pending.extend(new)
                        raise RequestCancelled()
                    if piece.reasoning:
                        streamed_reasoning.append(piece.reasoning)
                        self.out.on_reasoning(piece.reasoning)
                    if piece.content and can_stream:
                        delta = piece.content
                        if getattr(self.config, "reply_single_line", False):
                            delta = (
                                delta.replace("\r\n", " ")
                                .replace("\n", " ")
                                .replace("\r", " ")
                            )
                        streamed.append(delta)
                        self.out.on_assistant_text(delta, streaming=True)
                        if on_stream:
                            on_stream(delta)

                try:
                    current = next((m.get('content') for m in reversed(self.messages) if m.get('role')=='user'), None)
                    sent = handoff.request_messages(self.messages, note, memory_hint) if current == user_input else self.messages
                    if handoff.enabled():
                        view = local_ops.read_view(sent)
                        from .request_pack import savings
                        task.saved += savings(sent, view)
                        sent = view
                    task.calls += 1
                    request_active = True
                    chunk = self._stream_request(sent, schemas or None, on_chunk)
                    request_active = False
                except (RequestCancelled, KeyboardInterrupt):
                    request_active = False
                    partial = self.redact_secrets(
                        "".join(streamed), verify_candidates=False
                    )
                    if partial:
                        self.out.on_assistant_text(partial, streaming=False)
                        self.messages.append(
                            {"role": "assistant", "content": partial + "\n[生成已中断]"}
                        )
                        final_parts.append(partial)
                    if pending and not self._interrupt.is_set():
                        for text in pending:
                            self.messages.append(
                                {"role": "user", "content": self.redact_secrets(text)}
                            )
                        self.out.on_notice("已停止旧回答，处理插话", "info")
                        continue
                    raise RequestCancelled()
                except Exception:
                    partial = self.redact_secrets(
                        "".join(streamed), verify_candidates=False
                    )
                    if partial:
                        self.out.on_assistant_text(partial, streaming=False)
                        self.messages.append(
                            {
                                "role": "assistant",
                                "content": partial + "\n[网络中断，回答未完成]",
                            }
                        )
                        final_parts.append(partial)
                    raise
                task.usage(chunk.usage)
                if chunk.usage:
                    stats.prompt_tokens += chunk.usage.get("prompt_tokens", 0)
                    stats.completion_tokens += chunk.usage.get("completion_tokens", 0)
                if chunk.reasoning and not streamed_reasoning:
                    self.out.on_reasoning(chunk.reasoning)
                self._translate_reply(chunk)
                text = self.redact_secrets(chunk.content or "", verify_candidates=False)
                done = bool(re.search(r"\bDONE\s*$", text, re.I))
                if nudge_budget:
                    text = re.sub(r"\s*\bDONE\s*$", "", text, flags=re.I)
                if text:
                    final_parts.append(text)
                    self.out.on_assistant_text(text, streaming=False)
                    if on_stream and not streamed:
                        on_stream(text)
                if not chunk.tool_calls:
                    if text:
                        self.messages.append({"role": "assistant", "content": text})
                    if chunk.finish_reason == "length":
                        self.out.on_notice(
                            "回答达到模型输出长度限制，内容可能不完整", "warn"
                        )
                    if self._drain_interjections():
                        continue
                    if nudge_budget > nudges and stats.tool_calls and not done:
                        nudges += 1
                        self.messages.append(
                            {
                                "role": "user",
                                "content": "检查任务是否完成；未完成请继续，已完成请回答并以 DONE 结尾。",
                            }
                        )
                        continue
                    break
                calls = [
                    {
                        "id": tc.id or f"call_{secrets.token_hex(8)}",
                        "type": "function",
                        "function": {
                            "name": tc.name or "",
                            "arguments": tc.arguments or "{}",
                        },
                    }
                    for tc in chunk.tool_calls
                ]
                # Repair duplicate IDs before anything is committed.
                ids = set()
                for call in calls:
                    if call["id"] in ids:
                        call["id"] = f"call_{secrets.token_hex(8)}"
                    ids.add(call["id"])
                sig = tuple(
                    (c["function"]["name"], c["function"]["arguments"]) for c in calls
                )
                repeat_count = repeat_count + 1 if sig == repeat_sig else 1
                repeat_sig = sig
                self.messages.append(
                    {"role": "assistant", "content": text or None, "tool_calls": calls}
                )
                pending = []
                loop_guard = repeat_count >= 5
                for call in calls:
                    pending.extend(self._peek_and_drain())
                    if self._interrupt.is_set() or pending or loop_guard:
                        result = ToolResult(
                            "调用未执行：用户取消、插话或重复调用保护", is_error=True
                        )
                    else:
                        fn = call["function"]
                        args, err = parse_tool_arguments(fn["arguments"])
                        if err:
                            result = ToolResult(err, is_error=True)
                        else:
                            try:
                                if fn['name'] == workspace_route.NAME:
                                    if len(calls) != 1:
                                        raise ValueError('切换目录请单独调用，勿并行执行其他工具')
                                    target = route.select(**args)
                                    note = memory_hint = ''
                                    trace = evolution.Trace(self.config)
                                    last_test = ''
                                    task.examples.clear()
                                    result = ToolResult('当前工作目录：' + target)
                                elif any(c['function']['name']==workspace_route.NAME for c in calls):
                                    result = ToolResult('目录切换必须单独执行，本次未运行', is_error=True)
                                elif focused and fn['name'] == file_batch.RESTORE:
                                    repair_expanded = True
                                    menu.open.update(menu.groups.values())
                                    result = ToolResult('已展开，下次请求可用')
                                elif batch_enabled and fn['name'] == file_batch.NAME:
                                    def invoke_file(name, params):
                                        pending.extend(self._peek_and_drain())
                                        if pending or self._interrupt.is_set():
                                            return ToolResult('已中断，未执行', is_error=True)
                                        item = trace.invoke(name, params, self._execute_tool, ToolResult)
                                        task.observe(name, params, not item.is_error)
                                        if name == 'edit_file' and not item.is_error:
                                            try:
                                                project_memory.record(self.config, [params['path']])
                                            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                                                self.out.on_notice('项目修改记录未保存', 'warn')
                                        return item
                                    result = file_batch.run(args, invoke_file)
                                elif menu.groups and fn['name'] == economy.LOAD:
                                    ok = menu.expand(args)
                                    result = ToolResult('loaded' if ok else 'unknown group', is_error=not ok)
                                else:
                                    result = trace.invoke(fn["name"], args, self._execute_tool, ToolResult)
                            except (KeyboardInterrupt, RequestCancelled):
                                self._interrupt.set()
                                result = ToolResult(
                                    "工具已中断；请检查副作用后决定是否重试",
                                    is_error=True,
                                )
                            except Exception as exc:
                                result = ToolResult(f"工具失败: {exc}", is_error=True)
                            stats.tool_calls += 1
                            task.observe(fn.get("name"), args, not result.is_error)
                            if fn.get("name") == "run_command":
                                raw = args.get("command") if isinstance(args, dict) else None
                                if isinstance(raw, str) and raw.strip():
                                    last_command = " ".join(raw.split())[:160]
                            if handoff.enabled() and not result.is_error and fn['name'] in ('edit_file','write_file'):
                                try:
                                    project_memory.record(self.config, [args['path']])
                                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                                    self.out.on_notice('项目修改记录未保存', 'warn')
                            if fn.get('name') == 'run_command':
                                summary = handoff.test_summary(result.content)
                                if summary:
                                    last_test = ('命令异常：' if result.is_error or result.exit_code else '') + summary
                    body = receipts.receipt(call.get('function', {}).get('name'), result)
                    if result.is_error and not body.startswith(('[interceptor_success]', '[interceptor_error]')):
                        body = '[model_tool_error] ' + body
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": body,
                        }
                    )
                for text in pending:
                    self.messages.append(
                        {"role": "user", "content": self.redact_secrets(text)}
                    )
                if self._interrupt.is_set():
                    raise RequestCancelled()
                if loop_guard:
                    reason = "loop_guard"
                    self.out.on_notice(
                        "检测到连续重复调用，已停止，未重复执行本批工具", "warn"
                    )
                    break
            else:
                reason = "max_iterations"
                self.out.on_notice(f"已达到最大迭代次数 ({max_iterations})", "warn")
            if reason in ("max_iterations", "loop_guard"):
                request_active = True
                summary = self._stream_request(
                    self.messages
                    + [
                        {
                            "role": "user",
                            "content": "工具调用已停止。请直接总结已完成、未完成以及下一步，不要声称未执行的操作已成功。",
                        }
                    ]
                )
                request_active = False
                if summary.content:
                    final_parts.append(summary.content)
                    self.messages.append(
                        {"role": "assistant", "content": summary.content}
                    )
                    self.out.on_assistant_text(summary.content, streaming=False)
        except (RequestCancelled, KeyboardInterrupt):
            reason = "interrupted"
            self.out.on_notice("本轮已取消", "warn")
        except Exception as exc:
            reason = "error"
            source = 'model_request_error' if request_active else 'agent_error'
            detail = self.redact_secrets(" ".join(str(exc).split())[:200], verify_candidates=False)
            notice = f'[{source}] {type(exc).__name__}' + (f': {detail}' if detail else '')
            if last_command:
                notice += f'；最近命令 {last_command}'
            if stats.tool_calls:
                notice += f'；本轮已执行 {stats.tool_calls} 次工具调用，未重放'
            if last_command or stats.tool_calls:
                self.messages.append({'role': 'assistant', 'content': notice})
            self.out.on_notice(notice, 'error')
        finally:
            stats.elapsed = time.monotonic() - start
            stats.compressions = self.session.stats.compressions
            self.session.stats = stats
            try:
                task.save(self.config, stats, reason)
                missing = task.calls - task.known
                suffix = f' · {missing} 次用量未知' if missing else ''
                if task.cache:
                    suffix += f' · 已报缓存命中 {sum(task.cache)}（{len(task.cache)}/{task.calls} 次有数据）'
                if task.saved:
                    suffix += f' · 请求累计少传 {task.saved} 字符'
                if task.calls:
                    self.out.on_notice(f'本轮已知 Token：输入 {stats.prompt_tokens} · 输出 {stats.completion_tokens}{suffix}', 'info')
            except Exception as exc:
                self.out.on_notice(f'用量未保存: {exc}', 'warn')
            final_text = "\n".join(final_parts)
            snapshot = ''
            try:
                snapshot = trace.finish(lambda t: self.redact_secrets(t, verify_candidates=False))
            except Exception as exc:
                self.out.on_notice(f'轨迹未保存: {exc}', 'warn')
            if handoff.enabled():
                try:
                    handoff.save(self.config, question, final_text, reason, self.messages,
                                 lambda t: self.redact_secrets(t, verify_candidates=False), snapshot=snapshot, tests=last_test)
                except Exception as exc:
                    self.out.on_notice(f"交接未保存: {exc}", "warn")
            route.completed = reason == "completed"
            self.out.on_turn_end(reason)
        if reason == "completed" and getattr(self.config, "persist_reflect", True):
            from .persist import schedule_reflection

            schedule_reflection(self, final_text)
        return final_text

    def _peek_and_drain(self) -> list[str]:
        """轮末抽一次插话；没有则返回空。"""
        if self.interjection_source is None:
            return []
        try:
            return [t.strip() for t in self.interjection_source() if t.strip()]
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------
    def run_interjection_turn(self, text: str) -> str:
        """由后台线程调用：闲时收到插话，当作一次正常输入跑一整轮。

        忙碌时忽略（当前那轮会自己 drain 到）。锁没抢到就直接返回，
        绝不阻塞后台线程，也不会和主轮次并发写上下文。
        """
        if not self._busy.acquire(blocking=False):
            return ""
        self._background_turn = True
        try:
            return self._run_locked(text)
        except Exception as exc:  # noqa: BLE001 — 后台轮次出错不该拖垮主程序
            self.out.on_notice(f"插话轮次失败: {exc}", "warn")
            return ""
        finally:
            self._background_turn = False
            self._busy.release()
