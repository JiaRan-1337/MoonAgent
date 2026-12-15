"""月光 TUI —— openmoon 的全屏终端界面（Textual）。

和 cli.py 的分工：cli 是老的 prompt_toolkit + rich 逐行流，这个是整套重画的
全屏界面。同一个 Agent、同一套工具、同一份配置，只换脸。

设计取向：Operate 界面的克制 —— 层级靠留白和字重，不靠边框；一条消息一张框
是卡片病，这里一条不用。颜色全套走 theme.py 的 moon 调色板。
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Markdown, Static, TextArea
from rich.markup import escape
from rich.text import Text

from .agent import Agent, TurnStats
from .config import ensure_dirs
from .theme import MOON


# ---------------------------------------------------------------------------
# 一个调色板，全文件只用这里的色
# ---------------------------------------------------------------------------
INK = "#0b0e16"  # 底
INK_2 = "#121728"  # 抬起来的一层（用户消息、输入框）
LINE = "#232b42"  # 分隔线
TEXT = "#dfe7ff"  # 正文
MUTED = "#7b87ab"  # 次要（对底 5.1:1）
FAINT = "#586183"  # 极次要（对底 3.2:1，只给非正文）
ACCENT = MOON["accent"]  # #9fb8ff 主色
HILITE = MOON["highlight"]  # #c3a6ff
OK = MOON["ok"]  # #6ef0c8
ERR = MOON["err"]  # #ff7a9e


CSS = f"""
Screen {{
    background: {INK};
    color: {TEXT};
    layers: base modal;
}}

/* 拖选高亮：默认是半透明纯蓝，压在这套配色上发灰，换成主色的淡调 */
Screen > .screen--selection {{
    background: {ACCENT} 42%;
    color: {TEXT};
}}

#topbar {{
    height: 1;
    background: {INK};
}}
#brand {{
    width: auto;
    padding: 0 0 0 2;
    background: {INK};
}}
#meta {{
    width: 1fr;
    padding: 0 2 0 0;
    background: {INK};
    color: {FAINT};
    text-align: right;
}}

#rule-top {{ height: 1; background: {LINE}; }}

#log {{
    background: {INK};
    padding: 1 2 1 2;
    scrollbar-size-vertical: 1;
    scrollbar-color: {LINE};
    scrollbar-color-hover: {FAINT};
    scrollbar-color-active: {ACCENT};
    scrollbar-background: {INK};
}}

#composer {{
    height: auto;
    background: {INK_2};
    padding: 1 2 1 2;
    margin: 0;
    border-top: solid {LINE};
}}
#composer-row {{
    height: auto;
}}

/* ---- 思考条：紫色小子 + 一行滚动 ---- */
#thinkbar {{
    height: 1;
    display: none;
    margin: 0 0 1 0;
}}
#think-dot {{
    width: 2;
    height: 1;
    color: {HILITE};
}}
#think-stream {{
    width: 1fr;
    height: 1;
    margin: 0 0 0 2;
    color: {MUTED};
}}
#think-panel {{
    height: auto;
    max-height: 12;
    display: none;
    background: #161c2e;
    border-left: wide {HILITE};
    padding: 0 2;
    margin: 0 0 1 0;
    color: {MUTED};
    scrollbar-size-vertical: 1;
    scrollbar-color: {LINE};
    scrollbar-background: transparent;
}}
#think-body {{
    height: auto;
    width: 1fr;
    background: transparent;
    color: {MUTED};
}}

#input {{
    /* 不自己上底色，整块交给 #composer 的 INK_2，免得输入框和底板之间出现断层 */
    background: {INK_2};
    color: {TEXT};
    border: none;
    padding: 0;
    height: auto;
    max-height: 8;
    width: 1fr;
}}
#input:focus {{
    background: {INK_2};
    border: none;
}}
#input > .text-area--cursor-line {{
    /* 光标行别再单独铺一层色，整块统一，位置靠光标块本身指示 */
    background: {INK_2};
}}
#input > .text-area--cursor {{
    background: {ACCENT};
    color: {INK};
}}

.empty {{
    height: auto;
    margin: 3 0 0 3;
    background: {INK};
}}
.empty-mark {{ color: {ACCENT}; }}
.empty-line {{ color: {TEXT}; }}

/* ---- Markdown 渲染（回复正文） ---- */
Markdown {{
    background: {INK};
    color: {TEXT};
}}
MarkdownH1 {{ color: {TEXT}; text-style: bold; }}
MarkdownH2 {{ color: {HILITE}; text-style: bold; }}
MarkdownH3 {{ color: {ACCENT}; text-style: bold; }}
MarkdownBlockQuote {{ color: {MUTED}; }}
MarkdownFence {{ background: #12151f; color: #cfd8f5; }}
MarkdownBullet {{ color: {ACCENT}; }}
MarkdownTable {{ color: {TEXT}; }}

/* ---- 对话条目 ---- */
.msg-user {{
    background: #1a2138;
    color: {TEXT};
    border-left: wide {ACCENT};
    padding: 0 1 0 1;
    margin: 1 0 0 0;
    width: 100%;
}}
.msg-interject {{
    border-left: wide {HILITE};
    color: {HILITE};
}}
.msg-say {{
    color: {TEXT};
    margin: 1 0 0 3;
    padding: 0;
    background: {INK};
}}
.tool-line {{
    color: {MUTED};
    padding: 0 0 0 4;
    margin: 1 0 0 0;
}}
.tool-end {{
    color: {FAINT};
    padding: 0 0 0 4;
    margin: 0;
}}
.think-line {{
    color: {FAINT};
    padding: 0 0 0 4;
    margin: 1 0 0 0;
    text-style: italic;
}}
.notice {{
    color: {HILITE};
    padding: 0 0 0 3;
    margin: 1 0 0 0;
}}
.stats {{
    color: {FAINT};
    padding: 0 0 0 3;
    margin: 1 0 1 0;
}}

/* ---- 输入区 ---- */
#prompt-mark {{
    width: 2;
    height: 1;
    color: {ACCENT};
    content-align: left middle;
}}

/* ---- 确认弹窗 ---- */
ConfirmScreen {{
    align: center middle;
    background: {INK} 70%;
}}
#confirm-box {{
    width: 64;
    height: auto;
    background: {INK_2};
    border: round {LINE};
    padding: 1 2;
}}
#confirm-title {{ color: {TEXT}; text-style: bold; margin-bottom: 1; }}
#confirm-detail {{ color: {MUTED}; margin-bottom: 1; }}
#confirm-hint {{ color: {FAINT}; }}
ConfirmScreen Button {{ margin-right: 2; }}
"""


# ---------------------------------------------------------------------------
# 输入框：Enter 发送，Shift+Enter / Ctrl+J 换行
# ---------------------------------------------------------------------------
class Composer(TextArea):
    class Submitted(Message):
        def __init__(self, text: str) -> None:
            self.text = text
            super().__init__()

    BINDINGS = [
        Binding("enter", "submit", "发送", show=False),
        Binding("shift+enter", "newline", "换行", show=False),
        Binding("ctrl+j", "newline", "换行", show=False),
        Binding("ctrl+p", "command", "命令", show=False),
        Binding("ctrl+k", "wipe", "清屏", show=False),
    ]

    async def _on_key(self, event) -> None:  # noqa: ANN001
        """TextArea 自己在 _on_key 里吞回车，binding 拦不住，只能在这儿截。"""
        try:
            if event.key == "enter":
                event.stop()
                event.prevent_default()
                self.action_submit()
                return
            if event.key in ("shift+enter", "ctrl+j"):
                event.stop()
                event.prevent_default()
                self._insert_break()
                return
            await super()._on_key(event)
        except Exception:  # noqa: BLE001
            # 输入法在边界上会把 TextArea 的 key 处理踩炸，别让整个界面陪葬
            ch = getattr(event, "character", "") or ""
            if ch and all(ord(c) >= 32 and ord(c) != 127 for c in ch):
                try:
                    self.insert(ch)
                except Exception:  # noqa: BLE001
                    pass
            try:
                event.stop()
                event.prevent_default()
            except Exception:  # noqa: BLE001
                pass

    def action_submit(self) -> None:
        text = self.text.rstrip("\n")
        if text.strip():
            self.post_message(self.Submitted(text))

    def _insert_break(self) -> None:
        # 必须走 _replace_via_keyboard：insert() 不动光标，下一行会跑到最前面
        self._replace_via_keyboard("\n", *self.selection)

    def action_newline(self) -> None:
        self._insert_break()

    def action_command(self) -> None:
        self.post_message(CommandPalette.Open())

    def action_wipe(self) -> None:
        self.post_message(CommandPalette.Wipe())

    def clear_input(self) -> None:
        self.text = ""


class CommandPalette(Message):
    """不是 widget，只是个消息壳，方便路由。"""

    class Open(Message):
        pass

    class Wipe(Message):
        pass


# ---------------------------------------------------------------------------
# 权限确认
# ---------------------------------------------------------------------------
class ConfirmScreen(ModalScreen[str]):
    """返回值三种：yes / no / all（all = 本次会话后面都不再问）。"""

    BINDINGS = [
        Binding("y", "yes", "同意", show=False),
        Binding("a", "all", "全部批准", show=False),
        Binding("n", "no", "拒绝", show=False),
        Binding("escape", "no", "拒绝", show=False),
        Binding("enter", "yes", "同意", show=False),
    ]

    def __init__(self, action: str, detail: str) -> None:
        super().__init__()
        self._action = action
        self._detail = detail

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self._action, id="confirm-title", markup=False)
            yield Static(self._detail[:1200], id="confirm-detail", markup=False)
            yield Static(
                "[b]y[/b] 同意   [b]a[/b] 全部批准   [b]n[/b]/Esc 拒绝",
                id="confirm-hint",
            )

    def _done(self, answer: str) -> None:
        self.dismiss(answer)

    def action_yes(self) -> None:
        self._done("yes")

    def action_all(self) -> None:
        self._done("all")

    def action_no(self) -> None:
        self._done("no")


class HelpScreen(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "close", "关闭"), Binding("enter", "close", "关闭")]

    def __init__(self, commands: list[tuple[str, str]]) -> None:
        super().__init__()
        self._commands = commands

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static("命令", id="confirm-title")
            body = "\n".join(f"{name:<10}{desc}" for name, desc in self._commands)
            yield Static(body, id="confirm-detail", markup=False)
            yield Static("Esc 关闭", id="confirm-hint")

    def action_close(self) -> None:
        self.dismiss(True)


# ---------------------------------------------------------------------------
# 把 Agent 的事件翻译成界面动作
# ---------------------------------------------------------------------------
class TuiHandler:
    """EventHandler 的一个实现：更新工作区，不打印任何东西。"""

    def __init__(self, app: "MoonApp") -> None:
        self.app = app

    def on_assistant_text(self, text: str, *, streaming: bool = True) -> None:
        self.app.ui(self.app.say, text, streaming=streaming)

    def on_reasoning(self, text: str) -> None:
        self.app.ui(self.app.think, text)

    def on_tool_start(self, name: str, arguments: dict[str, Any]) -> None:
        self.app.ui(self.app.tool_start, name, arguments)

    def on_tool_end(self, name: str, result: Any, elapsed: float) -> None:
        self.app.ui(self.app.tool_end, name, result, elapsed)

    def on_notice(self, text: str, level: str = "info") -> None:
        self.app.ui(self.app.notice, text, level)

    def on_turn_end(self, reason: str) -> None:
        self.app.ui(self.app.turn_end, reason)

    def confirm(self, action: str, detail: str) -> bool:
        return self.app.ask_permission(action, detail)


# ---------------------------------------------------------------------------
# 主应用
# ---------------------------------------------------------------------------
HELP_TEXT = [
    ("/help", "命令清单"),
    ("/new", "新会话"),
    ("/clear", "清空上下文"),
    ("/model", "查看模型 /model <名> 切换"),
    ("/cd", "切换工作目录 /cd <路径>"),
    ("/tools", "工具清单"),
    ("/skills", "技能清单"),
    ("/memory", "长期记忆"),
    ("/verbose", "折叠或展开思考"),
    ("/save", "保存会话"),
    ("/exit", "退出"),
]


class MoonApp(App[None]):
    CSS = CSS
    TITLE = "OpenMoon"
    ENABLE_COMMAND_PALETTE = False
    # 鼠标拖选文字要能选（Textual 默认开，这里写死别被上层改掉）
    ALLOW_SELECT = True

    BINDINGS = [
        Binding("ctrl+d", "quit", "退出", show=False),
        Binding("ctrl+c", "cancel_or_quit", "中断", show=False),
        Binding("f1", "help", "帮助", show=False),
        Binding("ctrl+o", "toggle_think", "展开思考", show=False),
        Binding("ctrl+y", "copy", "复制选中", show=False),
    ]

    def __init__(self, config, *, verbose: bool = False) -> None:
        super().__init__()
        self.config = config
        self.verbose = verbose
        self._busy = False
        self._status = ""
        self._turn_start = 0.0
        self._tool_t0: dict[str, float] = {}
        self._pending_tools: list[str] = []
        #: 忙碌时用户打进来的话，等 agent 来抽
        self._pending: list[str] = []
        self._pending_lock = threading.Lock()

        # 思考条：累积的思考全文 + marquee 游标 + 动画帧
        self._thoughts = ""
        self._think_marq = 0
        self._think_frame = 0
        self._thinking = False

        # Agent 在延迟到 mount 里建，避免 import 期就把 MCP 全拉起来
        self.agent: Agent | None = None
        self.handler = TuiHandler(self)

    # -- 组装 ------------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static(self._brand(), id="brand")
            yield Static(self._meta(), id="meta")
        yield Static("", id="rule-top")
        with VerticalScroll(id="log"):
            with Vertical(classes="empty"):
                yield Static("☾", classes="empty-mark")
                yield Static("说吧", classes="empty-line")
        with Vertical(id="composer"):
            with VerticalScroll(id="think-panel"):
                yield Static("", id="think-body", markup=False)
            with Horizontal(id="thinkbar"):
                yield Static("✦", id="think-dot")
                yield Static("", id="think-stream")
            with Horizontal(id="composer-row"):
                yield Static("❯", id="prompt-mark")
                yield Composer(id="input")

    def _brand(self) -> Text:
        t = Text()
        t.append(" ☾ ", style=f"bold {ACCENT}")
        t.append("OpenMoon", style=f"bold {TEXT}")
        return t

    def _meta(self) -> Text:
        from pathlib import Path

        ws = str(getattr(self.config, "workspace", "") or "")
        home = str(Path.home())
        if ws.startswith(home):
            ws = "~" + ws[len(home) :]
        model = getattr(self.config, "model", "?")
        t = Text()
        t.append(model, style=MUTED)
        t.append("  ", style=FAINT)
        t.append(ws, style=FAINT)
        t.append("  " + time.strftime("%H:%M"), style=FAINT)
        if self._status:
            t.append("  " + self._status, style=HILITE)
        return t

    def _refresh_topbar(self) -> None:
        try:
            self.query_one("#meta", Static).update(self._meta())
        except Exception:  # noqa: BLE001
            pass

    def on_mount(self) -> None:
        self.query_one("#input", Composer).focus()
        # 日志区一律不吃焦点：点一下它就打不进字，是界面最烦的毛病
        try:
            self.query_one("#log", VerticalScroll).can_focus = False
        except Exception:  # noqa: BLE001
            pass
        n_tools = len(getattr(self.agent, "registry", []) or []) if self.agent else 0
        self._set_hint(f"{n_tools} 个工具就绪")
        self.set_timer(4.0, lambda: self._set_hint(None))
        self.set_interval(20.0, self._refresh_topbar)
        # 思考条动画：80ms 一帧，小子转、文字滚
        self.set_interval(0.08, self._tick_thinking)
        # 焦点守卫：输入法把焦点搞丢时自动抢回来，不然敲半天没反应像死机
        self.set_interval(0.4, self._guard_focus)

    def _guard_focus(self) -> None:
        if len(self.screen_stack) > 1:  # 弹窗自己在管焦点
            return
        try:
            composer = self.query_one("#input", Composer)
        except Exception:  # noqa: BLE001
            return
        if self.focused is composer:
            return
        self._refocus()

    def on_key(self, event) -> None:  # noqa: ANN001
        """焦点被拽走时把打字抢回输入框，别让他敲了半天发现没进去。"""
        if len(self.screen_stack) > 1:  # 有弹窗，交给弹窗
            return
        composer = self.query_one("#input", Composer)
        if self.focused is composer:
            return
        ch = getattr(event, "character", "") or ""
        # 输入法一次提交多个字符时 is_printable 会判假，这里只看字节本身
        if ch and all(ord(c) >= 32 and ord(c) != 127 for c in ch):
            composer.focus()
            composer.insert(ch)
            event.stop()
            event.prevent_default()

    def banner(self) -> None:  # 保留名字，兼容旧调用
        pass

    # -- 跨线程转投 ------------------------------------------------------
    def ui(self, fn, *args, **kwargs) -> None:
        """事件可能来自 agent 的 worker 线程；统一转回 UI 线程。"""
        if threading.current_thread() is threading.main_thread():
            try:
                fn(*args, **kwargs)
            except Exception:  # noqa: BLE001 - 界面别被渲染异常拖死
                pass
        else:
            self.call_from_thread(self._safe_ui, fn, args, kwargs)

    def _safe_ui(self, fn, args, kwargs) -> None:
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            pass

    # -- 往对话流里追加 --------------------------------------------------
    def _append(self, widget) -> None:
        log = self.query_one("#log", VerticalScroll)
        # Markdown 默认可聚焦，点一下就抢走输入焦点 —— 统一关掉
        try:
            widget.can_focus = False
        except Exception:  # noqa: BLE001
            pass
        log.mount(widget)
        log.scroll_end(animate=False)

    def _mount_empty(self) -> None:
        log = self.query_one("#log", VerticalScroll)
        log.mount(
            Vertical(
                Static("☾", classes="empty-mark"),
                Static("说吧", classes="empty-line"),
                classes="empty",
            )
        )

    def _drop_empty(self) -> None:
        try:
            for w in self.query(".empty"):
                w.remove()
        except Exception:  # noqa: BLE001
            pass

    def say(self, text: str, *, streaming: bool = False) -> None:
        if not text:
            return
        self._stop_thinking()
        self._drop_empty()
        widget = getattr(self, "_reply_widget", None)
        if streaming:
            if widget is None:
                self._reply_text = ""
                widget = Markdown("", classes="msg-say")
                self._reply_widget = widget
                self._append(widget)
            self._reply_text += text
            widget.update(self._reply_text)
        elif widget is not None:
            widget.update(text)
            self._reply_widget = None
            self._reply_text = ""
        else:
            self._append(Markdown(text, classes="msg-say"))

    def user_say(self, text: str, *, interjection: bool = False) -> None:
        self._drop_empty()
        if interjection:
            self._append(
                Static(f"插话  {text}", classes="msg-user msg-interject", markup=False)
            )
        else:
            self._append(Static(text, classes="msg-user", markup=False))

    def think(self, text: str) -> None:
        """流式思考：累积全文，思考条上滚最新的一段。"""
        if not text:
            return
        self._thoughts += text
        if not self._thinking:
            self._thinking = True
            self._think_marq = 0
            try:
                self.query_one("#thinkbar").styles.display = "block"
            except Exception:  # noqa: BLE001
                pass
        # 展开着（或者开了 /verbose）就实时刷新面板
        try:
            panel = self.query_one("#think-panel")
            if self.verbose and panel.styles.display == "none":
                panel.styles.display = "block"
            if panel.styles.display != "none":
                self._think_body().update(self._thoughts)
                panel.scroll_end(animate=False)
        except Exception:  # noqa: BLE001
            pass

    def _think_body(self) -> Static:
        return self.query_one("#think-body", Static)

    def _stop_thinking(self) -> None:
        self._thinking = False
        try:
            self.query_one("#thinkbar").styles.display = "none"
        except Exception:  # noqa: BLE001
            pass
        if not self.verbose:  # 一轮结束后收起来，别一直占着输入区
            try:
                self.query_one("#think-panel").styles.display = "none"
            except Exception:  # noqa: BLE001
                pass

    def _tick_thinking(self) -> None:
        """紫色小子在转，思考内容一行快速往右滚。"""
        if not self._thinking:
            return
        try:
            dot = self.query_one("#think-dot", Static)
            stream = self.query_one("#think-stream", Static)
        except Exception:  # noqa: BLE001
            return

        self._think_frame += 1
        frames = "✦✧✶✧"
        dot.update(Text(frames[self._think_frame % 4], style=f"bold {HILITE}"))

        body = " ".join(self._thoughts.split())
        if not body:
            return
        avail = max(16, self.size.width - 9)
        if len(body) <= avail:
            self._think_marq = 0
            stream.update(Text(body, style=MUTED))
            return
        span = len(body) - avail
        self._think_marq += 2
        if self._think_marq > span:
            self._think_marq = 0
        stream.update(
            Text(body[self._think_marq : self._think_marq + avail], style=MUTED)
        )

    def toggle_think(self) -> None:
        try:
            panel = self.query_one("#think-panel")
        except Exception:  # noqa: BLE001
            return
        if panel.styles.display == "none":
            try:
                self._think_body().update(self._thoughts or "（这一轮还没吐思考）")
            except Exception:  # noqa: BLE001
                pass
            panel.styles.display = "block"
            # 展开后直接看到最新的一段，滚轮/方向键往上翻以前的
            self.call_after_refresh(lambda: panel.scroll_end(animate=False))
        else:
            panel.styles.display = "none"

    def on_click(self, event) -> None:  # noqa: ANN001
        """点思考条 = 展开/收起完整思考。"""
        wid = getattr(getattr(event, "widget", None), "id", "")
        if wid in ("think-dot", "think-stream"):
            self.toggle_think()

    def tool_start(self, name: str, arguments: dict[str, Any]) -> None:
        self._drop_empty()
        self._tool_t0[name] = time.monotonic()
        arg = ""
        if arguments:
            first = next(iter(arguments.items()))
            v = str(first[1]).replace("\n", "⏎")
            arg = f"  {first[0]}={v[:48]}"
        self._append(Static(f"↳ {name}{arg}", classes="tool-line", markup=False))

    def tool_end(self, name: str, result: Any, elapsed: float) -> None:
        ok = not getattr(result, "is_error", False)
        mark = "✓" if ok else "✗"
        color = OK if ok else ERR
        content = getattr(result, "content", "") or ""
        lines = content.count("\n") + 1
        detail = f"{lines} 行" if lines > 1 else "1 行"
        if not ok:
            first = content.strip().splitlines()[0][:90] if content.strip() else "失败"
            detail = first
        self._append(
            Static(
                f"[{color}]{mark}[/] [{FAINT}]{escape(name)} · {escape(detail)} · {elapsed:.2f}s[/]",
                classes="tool-end",
            )
        )

    #: agent 会为插话播两条 notice，界面上已经有一条紫色的插话块了，不再重复
    _ECHO = ("收到插话：", "插话优先，已打断当前生成")

    def notice(self, text: str, level: str = "info") -> None:
        if text.startswith(self._ECHO):
            return
        color = (
            ERR if level in ("err", "error") else (HILITE if level == "warn" else FAINT)
        )
        self._append(
            Static(f"[{color}]{escape(text)}[/]", classes="notice", markup=True)
        )

    def turn_end(self, reason: str) -> None:
        self._stop_thinking()
        if reason in ("interjection", "challenge"):
            return
        stats: TurnStats | None = getattr(
            getattr(self.agent, "session", None), "stats", None
        )
        if stats is not None:
            bits = [f"{stats.elapsed:.1f}s"]
            if stats.tool_calls:
                bits.append(f"{stats.tool_calls} 次工具")
            if stats.total_tokens:
                bits.append(f"{stats.total_tokens} tokens")
            self._append(Static(f"[{FAINT}]{' · '.join(bits)}[/]", classes="stats"))
        self._set_hint(None)

    # -- 状态（顶栏右侧，不再单占一行） ----------------------------------
    def _set_hint(self, text: str | None) -> None:
        self._status = (text or "").strip()
        self._refresh_topbar()

    # -- 权限 ------------------------------------------------------------
    def ask_permission(self, action: str, detail: str) -> bool:
        box: dict[str, str] = {}
        done = threading.Event()

        def show() -> None:
            def cb(answer: str | None) -> None:
                box["answer"] = answer or "no"
                done.set()

            self.push_screen(ConfirmScreen(action, detail), callback=cb)

        self.ui(show)
        deadline = time.monotonic() + 300
        while not done.wait(timeout=0.1):
            if time.monotonic() >= deadline or (
                self.agent and self.agent._interrupt.is_set()
            ):
                self.ui(
                    lambda: (
                        self.screen.dismiss("no")
                        if isinstance(self.screen, ConfirmScreen)
                        else None
                    )
                )
                break
        answer = box.get("answer", "no")
        self.ui(lambda: self.query_one("#input", Composer).focus())
        if answer == "all":
            self.config.auto_approve = True
            self.ui(self.notice, "已开启自动批准，之后不再问", "warn")
            return True
        return answer == "yes"

    # -- 一轮对话 --------------------------------------------------------
    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        text = event.text.strip()
        self.query_one("#input", Composer).clear_input()
        if not text:
            return
        if text.startswith("/"):
            self.run_command(text)
            return
        # 正在跑：这句话就是插话，直接打断当前这一轮
        self.start_turn(text)

    def start_turn(self, text: str) -> None:
        if self._busy:
            self.interject(text)
            return
        if self.agent is None:
            self.notice("agent 还没起来", "err")
            return
        self._busy = True
        self._reply_widget = None
        self._reply_text = ""
        self._turn_start = time.monotonic()
        self._thoughts = ""
        self._think_marq = 0
        self._think_frame = 0
        self.user_say(text)
        self._set_hint("在想…")
        text = text
        self.run_worker(
            lambda: self._turn_worker(text),
            name="turn",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def interject(self, text: str) -> None:
        """忙碌时收到的话：先排队，agent 会在下一个 chunk / 下一个工具调用前抽走，
        抽到就掐掉当前生成，带着这句话重新开口。"""
        with self._pending_lock:
            self._pending.append(text)
        self.user_say(text, interjection=True)
        self._set_hint("插话中…")

    def _drain_typed(self) -> list[str]:
        """给 agent 的 interjection_source 用，可能在 worker 线程里被调。"""
        with self._pending_lock:
            if not self._pending:
                return []
            items = list(self._pending)
            self._pending.clear()
            return items

    def _turn_worker(self, text: str) -> None:
        try:
            self.agent.run(text)  # type: ignore[union-attr]
        except KeyboardInterrupt:
            self.ui(self.notice, "已中断", "warn")
        except Exception as exc:  # noqa: BLE001
            self.ui(self.notice, f"出错了：{exc}", "err")
        finally:
            self._busy = False
            self.ui(self._stop_thinking)
            # 冲线时刚好排进来的话：这一轮已经结束，没机会被 drain，补开一轮
            with self._pending_lock:
                leftover = " ".join(self._pending).strip()
                self._pending.clear()
            if leftover:
                self.ui(self.start_turn, leftover)

    # -- 斜杠命令 --------------------------------------------------------
    def run_command(self, text: str) -> None:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        self.user_say(text)

        if cmd in ("/exit", "/quit", "/q"):
            self.exit()
        elif cmd == "/help":
            self.push_screen(HelpScreen(HELP_TEXT), callback=self._refocus)
        elif cmd in ("/clear", "/new"):
            if self._busy and self.agent is not None:
                self.agent.interrupt()
                self.notice("已请求取消，请本轮停止后再清空", "warn")
                return
            if self.agent is not None:
                self.agent.reset()
            self.query_one("#log", VerticalScroll).remove_children()
            self._mount_empty()
            self.notice("上下文已清空", "info")
        elif cmd == "/model":
            if self._busy:
                self.notice("请先停止当前轮次再切换模型", "warn")
                return
            if arg and self.agent is not None:
                self.config.model = arg
                self.agent.client.model = arg  # type: ignore[attr-defined]
                self.agent.refresh_system_prompt()
                self._refresh_topbar()
                self.notice(f"模型切到 {arg}", "info")
            else:
                self.notice(f"当前模型 {self.config.model}", "info")
        elif cmd == "/cd":
            if self._busy:
                self.notice("请先停止当前轮次再切换目录", "warn")
                return
            import os

            target = arg or os.path.expanduser("~")
            try:
                os.chdir(os.path.expanduser(target))
                self.config.workspace = os.getcwd()
                self.agent.refresh_system_prompt()
                self._refresh_topbar()
                self.notice(f"工作目录 {os.getcwd()}", "info")
            except OSError as exc:
                self.notice(f"切不过去：{exc}", "err")
        elif cmd == "/tools":
            reg = getattr(self.agent, "registry", None)
            names = sorted(t.name for t in reg.all()) if reg else []
            self.notice(f"{len(names)} 个工具：" + "  ".join(names), "info")
        elif cmd == "/skills":
            from .skills import load_skills

            lib = load_skills(self.config)
            self.notice(lib.render_for_prompt() or "没有技能", "info")
        elif cmd == "/memory":
            from .profile import load_episodes

            eps = load_episodes(self.config) or []
            if not eps:
                self.notice("还没记下什么", "info")
            else:
                top = sorted(eps, key=lambda e: -int(e.get("importance", 0)))[:6]
                body = "  ".join((e.get("content") or "")[:40] for e in top)
                self.notice(f"{len(eps)} 条记忆：{body}", "info")
        elif cmd == "/verbose":
            self.verbose = not self.verbose
            self.notice(f"思考过程 {'开' if self.verbose else '关'}", "info")
        elif cmd == "/save":
            try:
                from .session_store import save_session

                path = save_session(self.agent.session)  # type: ignore[union-attr]
                self.notice(f"已保存 {path}", "info")
            except Exception as exc:  # noqa: BLE001
                self.notice(f"保存失败：{exc}", "err")
        else:
            self.notice(f"没这个命令：{cmd}（F1 看清单）", "warn")

    # -- 复制 ------------------------------------------------------------
    def _selected_text(self) -> str | None:
        try:
            return self.screen.get_selected_text()
        except Exception:  # noqa: BLE001
            return None

    def _clip(self, text: str) -> bool:
        """写系统剪贴板：X11 先走 xsel/xclip，兜底用终端 OSC 52。"""
        for cmd in (
            ("xsel", "-ib"),
            ("xclip", "-selection", "clipboard"),
            ("wl-copy",),
        ):
            if shutil.which(cmd[0]) is None:
                continue
            try:
                proc = subprocess.run(
                    list(cmd),
                    input=text.encode("utf-8"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
                if proc.returncode == 0:
                    return True
            except Exception:  # noqa: BLE001
                continue
        try:
            self.copy_to_clipboard(text)  # OSC 52，终端支持时也够用
            return True
        except Exception:  # noqa: BLE001
            return False

    def _copy_selection(self, *, quiet: bool = False) -> bool:
        text = self._selected_text()
        if not text or not text.strip():
            if not quiet:
                self.notify("没选中东西", severity="warning", timeout=1.5)
            return False
        if self._clip(text):
            if not quiet:
                self.notify(f"已复制 {len(text)} 字", timeout=1.5)
            return True
        self.notify("复制失败：剪贴板写不进去", severity="error", timeout=3)
        return False

    def action_copy(self) -> None:
        self._copy_selection()

    def on_text_selected(self, event) -> None:  # noqa: ANN001
        """松手即复制——拖完直接 Ctrl+Shift+V 就能贴，不用再按任何键。"""
        self._copy_selection(quiet=True)

    def on_mouse_down(self, event) -> None:  # noqa: ANN001
        """右键点一下 = 复制当前选区（终端不会为 TUI 弹右键菜单，只能自己做）。"""
        if getattr(event, "button", 0) != 3:
            return
        self._copy_selection()
        # 右键同点会触发 Screen 的「点一下清选区」，把它拆掉，让选区留着
        try:
            self.screen._select_state = None
            self.screen._mouse_down_offset = None
        except Exception:  # noqa: BLE001
            pass
        event.stop()
        event.prevent_default()

    # -- 快捷键 ----------------------------------------------------------
    def _refocus(self, _result: object = None) -> None:
        try:
            self.query_one("#input", Composer).focus()
        except Exception:  # noqa: BLE001
            pass

    def action_toggle_think(self) -> None:
        self.toggle_think()
        self._refocus()

    def action_help(self) -> None:
        self.push_screen(HelpScreen(HELP_TEXT), callback=self._refocus)

    def on_command_palette_open(self, event: CommandPalette.Open) -> None:
        self.push_screen(HelpScreen(HELP_TEXT), callback=self._refocus)

    def on_command_palette_wipe(self, event: CommandPalette.Wipe) -> None:
        self.query_one("#log", VerticalScroll).remove_children()
        self._mount_empty()
        self.query_one("#input", Composer).focus()

    def action_cancel_or_quit(self) -> None:
        if self._busy and self.agent is not None:
            self.agent.interrupt()
            self.notice("打断这一轮", "warn")
        self.query_one("#input", Composer).focus()


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def run_tui(config, *, verbose: bool = False) -> None:
    """给 cli.py 调：先建好 Agent 和 MCP，再把这个界面交出去。"""
    from .agent import Agent
    from .mcp.client import MCPManager
    from .providers.openai_compat import ModelClient
    from .tools import build_default_registry

    ensure_dirs()
    registry = build_default_registry(config)
    client = ModelClient(
        model=config.model,
        base_url=config.base_url,
        api_key=config.api_key,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        max_call_retries=config.max_call_retries,
        retry_base_delay=config.retry_base_delay,
    )
    mcp = MCPManager()
    mcp_errors: list[str] = []
    if getattr(config, "mcp_servers", None):
        # TUI 一进去就接管屏幕，连接过程得先在外面说一声
        from rich.console import Console

        Console().print("[dim]连接 MCP 服务器…[/dim]")
        mcp.connect_all(config.mcp_servers)
        mcp_errors = list(mcp.errors)
        for tool in mcp.tools():
            registry.register(tool)

    app = MoonApp(config, verbose=verbose)
    app.agent = Agent(config, client, registry, handler=app.handler)
    for error in mcp_errors:
        # Preserve startup errors; console is not yet owned by Textual.
        from rich.console import Console

        Console().print(f"MCP 连接失败: {error}", markup=False)
    # 输入框里回车 = 插话：agent 在流式回调里每隔一个 chunk 抽一次，
    # 抽到就掐断当前生成，带着这句话重新开口。
    app.agent.interjection_source = app._drain_typed
    from .dumpcontext import install_dump_hook

    install_dump_hook(
        lambda: app.agent.session,
        get_messages=lambda: list(app.agent.messages),
        quiet=True,
    )
    try:
        app.run()
    finally:
        app.agent.close()
        mcp.close()
