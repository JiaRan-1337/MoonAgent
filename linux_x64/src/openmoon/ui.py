"""Interactive terminal UI for openmoon, built on prompt_toolkit + rich."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from .agent import TurnStats
from .config import INPUT_HISTORY_FILE, ensure_dirs
from .tools.base import ToolResult

#: 代码块高亮主题：跟着月白这套冷色走
_CODE_THEME = "nord"


def build_slash_commands(
    agent_name: str = "OpenMoon",
    *,
    local_model: bool = False,
) -> list[tuple[str, str]]:
    """按当前 agent 生成命令表。

    文案要跟着 agent_name 走，云端专属的 /switch
    （当贝免费模型互切）在本地模型形态下直接收起来。
    """
    name = agent_name or "OpenMoon"
    cmds: list[tuple[str, str]] = [
        ("/help", "显示帮助"),
        ("/new", "开始新会话（清空上下文）"),
        ("/clear", "清空当前上下文"),
        ("/history", "查看历史消息数量与 token 估算"),
        ("/cd", "切换工作目录：/cd <路径> · /cd 查看当前 · /cd - 回启动目录"),
        ("/tools", "列出可用工具"),
        ("/mcp", "查看 MCP 服务器状态"),
        ("/model", "查看或切换当前模型 (/model <name>)"),
    ]
    if not local_model:
        cmds.append(("/switch", "主模型与当贝免费模型互切 (/switch · dangbei <模型>)"))
    cmds += [
        ("/config", "显示当前配置与文件路径"),
        ("/rules", "查看底层规则 (config/rules.md)"),
        ("/sudo", "sudo 密码：/sudo set · /sudo check · /sudo clear · /sudo status"),
        ("/access", "全盘访问：/access on|off · /access guard on|off"),
        ("/profile", f"{name} 对用户的长期观察记录：/profile · /profile reset"),
        ("/skills", f"{name} 的技能清单：/skills · /skills <名称> 查看内容"),
        (
            "/memory",
            "长期记忆：/memory · /memory search <词> · /memory forget <id> · /memory reset",
        ),
        ("/save", "保存当前会话"),
        ("/dump", "把本窗上下文快照到 contexts/（退出时也会自动存）"),
        ("/contexts", "列出已存的上下文快照"),
        ("/sessions", "列出已保存会话"),
        ("/resume", "载入最近的会话"),
        ("/auto", "切换自动批准模式 (auto-approve)"),
        ("/verbose", "切换是否显示模型思考过程"),
        ("/exit", "退出 (也可用 Ctrl-D)"),
    ]
    return cmds


#: 默认命令表（OpenMoon本体，云端模型）
SLASH_COMMANDS = build_slash_commands()


class SlashCompleter(Completer):
    def __init__(self, commands: list[tuple[str, str]] | None = None):
        self.commands = commands if commands is not None else SLASH_COMMANDS

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/") or " " in text:
            return
        for cmd, desc in self.commands:
            if cmd.startswith(text):
                yield Completion(cmd, start_position=-len(text), display_meta=desc)


class RichHandler:
    """Renders agent events to the terminal（工作区：全量，不静音）。"""

    def __init__(self, console: Console, *, verbose: bool = False):
        self.console = console
        self.verbose = verbose
        self._streamed_any = False
        self._reasoning_open = False
        self._delta_open = False
        self._confirm_fn = None

    # -- event callbacks --------------------------------------------------
    def on_assistant_text(self, text: str, *, streaming: bool = True) -> None:
        if streaming:
            if not self._delta_open:
                self.console.print()
                self._delta_open = True
            self.console.print(
                text, end="", markup=False, highlight=False, soft_wrap=True
            )
        elif self._delta_open:
            self.console.print()
            self._delta_open = False
        elif text:
            self.console.print(Markdown(text, code_theme=_CODE_THEME))

    def on_reasoning(self, text: str) -> None:
        if not self.verbose:
            return
        self.console.print(
            Panel(Text(text, style="dim italic"), title="思考", border_style="grey37")
        )

    def on_tool_start(self, name: str, arguments: dict[str, Any]) -> None:
        preview = _format_args(arguments)
        self.console.print(f"[highlight]▶ {name}[/highlight][dim]{preview}[/dim]")

    def on_tool_end(self, name: str, result: ToolResult, elapsed: float) -> None:
        icon = "[err]✗[/err]" if result.is_error else "[ok]✓[/ok]"
        lines = result.content.count("\n") + 1
        self.console.print(f"  {icon} [dim]{name} · {lines} 行 · {elapsed:.2f}s[/dim]")
        if self.verbose or result.is_error:
            body = result.content
            if len(body) > 2000:
                body = body[:1000] + "\n... [省略] ...\n" + body[-1000:]
            style = "err" if result.is_error else "dim"
            self.console.print(Panel(Text(body, style=style), border_style=style))

    def on_notice(self, text: str, level: str = "info") -> None:
        colors = {"info": "accent", "warn": "highlight", "error": "err"}
        color = colors.get(level, "accent")
        prefix = {"info": "ℹ", "warn": "⚠", "error": "✗"}.get(level, "ℹ")
        self.console.print(f"[{color}]{prefix} {text}[/{color}]")

    def on_turn_end(self, reason: str) -> None:
        self._streamed_any = False
        if self._delta_open:
            self.console.print()
            self._delta_open = False

    def confirm(self, action: str, detail: str) -> bool:
        if self._confirm_fn is not None:
            return self._confirm_fn(action, detail)
        return False


class QuietHandler:
    """聊天区窗口用的渲染器 —— 纯输出面，只写OpenMoon的话。

    聊天区是「只给OpenMoon用」的地方：用户不看工具、不看思考，就看OpenMoon说话。
    所以这里把所有中间过程吞掉，只把最终答复**追加写进一个文件**
    （chat.out），由 moon-say / moon-1 那边 tail -f 出来显示。

    注意：这里不碰主终端的 console——主终端是工作区，聊天区是另一个窗口，
    两个输出面必须分家，否则聊天区的字会漏到工作区里（之前就是这么错的）。
    """

    def __init__(self, out_path, console: Console | None = None):
        #: 聊天区的落盘位置。moon-say 用 tail -f 读它。
        self.out_path = Path(out_path)
        self.console = console  # 仅在错误兜底时用，通常为 None
        self._confirm_fn = None
        self._streamed_any = False

    def _emit(self, text: str) -> None:
        """把一条完整答复追加到聊天区文件。"""
        try:
            self.out_path.parent.mkdir(parents=True, exist_ok=True)
            with self.out_path.open("a", encoding="utf-8") as f:
                f.write("\n" + text.rstrip() + "\n")
                f.flush()
        except Exception:  # noqa: BLE001 — 写不出去不能拖垮 agent
            pass

    def on_assistant_text(self, text: str, *, streaming: bool = True) -> None:
        # streaming 模式下会被反复回调（增量），只在收尾那一次落盘。
        if streaming:
            return
        self._emit(text)

    def on_reasoning(self, text: str) -> None:  # noqa: D401 — 静音
        pass

    def on_tool_start(self, name: str, arguments: dict[str, Any]) -> None:
        pass

    def on_tool_end(self, name: str, result: ToolResult, elapsed: float) -> None:
        pass

    def on_notice(self, text: str, level: str = "info") -> None:
        # 聊天区只出OpenMoon的话；错误也不往里塞。
        pass

    def on_turn_end(self, reason: str) -> None:
        self._streamed_any = False
        # 聊天区给一行分隔：moon-1 那边是裸 tail -f，没有标记就分不清
        # 「OpenMoon还没说完」和「这一轮早完了、在后台磨别的」。
        if reason not in ("interjection", "challenge"):
            self._emit("· 轮次结束")

    def confirm(self, action: str, detail: str) -> bool:
        if self._confirm_fn is not None:
            return self._confirm_fn(action, detail)
        return True


def _format_args(arguments: dict[str, Any], limit: int = 120) -> str:
    if not arguments:
        return ""
    parts = []
    for k, v in arguments.items():
        s = str(v).replace("\n", "⏎")
        parts.append(f"{k}={s[:60]}")
    joined = ", ".join(parts)
    return f" ({joined[:limit]})" if joined else ""


def _stats_line(stats: TurnStats) -> str:
    bits = [f"{stats.iterations} 轮迭代"]
    if stats.tool_calls:
        bits.append(f"{stats.tool_calls} 次工具调用")
    if stats.total_tokens:
        bits.append(f"{stats.total_tokens} tokens")
    bits.append(f"{stats.elapsed:.1f}s")
    if stats.compressions:
        bits.append(f"压缩 {stats.compressions} 次")
    return " · ".join(bits)


def build_prompt_session(
    commands: list[tuple[str, str]] | None = None,
) -> PromptSession:
    ensure_dirs()
    kb = KeyBindings()

    @kb.add("c-c")
    def _(event):  # noqa: ANN001
        """Abort the current input line."""
        event.app.current_buffer.reset()

    from .theme import current_theme_name, accent_hex

    name = current_theme_name()
    prompt_color = accent_hex() if name == "moon" else "ansibrightcyan"
    style = Style.from_dict({"prompt": f"{prompt_color} bold"})
    return PromptSession(
        history=FileHistory(str(INPUT_HISTORY_FILE)),
        completer=SlashCompleter(commands),
        key_bindings=kb,
        style=style,
        complete_while_typing=True,
    )
