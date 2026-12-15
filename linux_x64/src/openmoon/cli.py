"""Command-line entry point for openmoon."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from prompt_toolkit.formatted_text import ANSI

from . import __version__
from .agent import Agent
from .config import (
    CHAT_OUT_FILE,
    CONFIG_FILE,
    RULES_FILE,
    PROJECT_ROOT,
    PRESETS,
    SESSIONS_DIR,
    Config,
    ensure_dirs,
    load_config,
    load_rules,
    write_default_config,
)
from .context import history_tokens
from .mcp import MCPManager
from .providers.openai_compat import ModelClient
from .providers.dangbei import DangbeiClient, DANGBEI_MODELS
from .interject import InterjectionChannel
from .session_store import (
    list_sessions,
    load_session,
    latest_session_path,
    save_session,
)
from .theme import ansi_prompt
from .tools import build_default_registry
from .tools.root import (
    clear_sudo_password,
    save_sudo_password,
    sudo_status,
    verify_sudo,
)
from .ui import QuietHandler, RichHandler, build_prompt_session, _stats_line

BANNER = """[accent]openmoon[/accent] [dim]v{version}[/dim]  [dim]·[/dim]  [white]{model}[/white]
[dim]{base_url}[/dim]
[dim]工作目录: {workspace}[/dim]
[dim]输入 /help 查看命令，Ctrl-D 退出[/dim]"""


DEFAULT_RULES_TEMPLATE = """\
# agent 底层规则
#
# 本文件内容会作为最高优先级拼进 system prompt，对每次对话生效。
# 只写真正的规则；注释行以 # 开头，同样会被送入模型，请按需删除。

- 始终用简体中文回答。
- 回答先给结论，再给必要的细节，不要长篇铺垫。
- 不确定的事情要直说，不要编造 API、路径或事实。
"""


# ----------------------------------------------------------------------
# Argument parsing
# ----------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="openmoon",
        description="轻量级命令行 AI Agent：工具调用 + 流式输出 + MCP 支持",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  openmoon                          交互式对话\n"
            "  openmoon -p deepseek              使用 DeepSeek 预设\n"
            '  openmoon "修复这个 bug"           单次执行后退出\n'
            "  openmoon --auto                   自动批准文件写入与命令执行\n"
            "  openmoon init                     生成默认配置文件\n"
            "  openmoon sessions                 列出已保存会话\n"
            "  openmoon resume                   继续最近一次会话\n"
        ),
    )
    p.add_argument("prompt", nargs="*", help="一次性任务描述（省略则进入交互模式）")
    p.add_argument(
        "-v", "--version", action="version", version=f"openmoon {__version__}"
    )
    p.add_argument("-m", "--model", help="模型名称")
    p.add_argument("-u", "--base-url", dest="base_url", help="API base URL")
    p.add_argument("-k", "--api-key", dest="api_key", help="API Key")
    p.add_argument("-p", "--preset", choices=sorted(PRESETS), help="服务商预设")
    p.add_argument("-c", "--config", help="指定配置文件路径")
    p.add_argument("-C", "--cwd", help="工作目录（默认当前目录）")
    p.add_argument("--auto", action="store_true", help="自动批准所有危险操作")
    p.add_argument("--no-shell", action="store_true", help="禁用 shell 命令工具")
    p.add_argument(
        "--sudo-pass",
        metavar="PASSWORD",
        help="本次运行使用的 sudo 密码（不写盘，仅存内存）",
    )
    p.add_argument(
        "--no-root",
        action="store_true",
        help="禁用 run_sudo 提权工具",
    )
    p.add_argument(
        "--unrestricted",
        action="store_true",
        help="允许读写工作目录之外的任意路径（全盘访问）",
    )
    p.add_argument(
        "--no-path-guard",
        action="store_true",
        help="关闭敏感路径确认（配合 --unrestricted 即完全无限制）",
    )
    p.add_argument("--max-iterations", type=int, help="单轮最大迭代次数")
    p.add_argument("--temperature", type=float, help="采样温度")
    p.add_argument("--max-tokens", type=int, help="单次回复最大 token")
    p.add_argument("--verbose", action="store_true", help="显示模型思考过程与工具输出")
    p.add_argument("--debug", action="store_true", help="出错时打印完整堆栈")
    p.add_argument("--print-tools", action="store_true", help="列出工具后退出")
    p.add_argument(
        "--list-models", action="store_true", help="列出模型服务可用模型后退出"
    )
    p.add_argument("--save-session", action="store_true", help="退出时保存会话")
    p.add_argument("--tui", action="store_true", help="用全屏终端界面（月光 TUI）")
    p.add_argument("--web", action="store_true", help="启动本地浏览器工作台")
    p.add_argument("--web-port", type=int, default=0, help="工作台端口，默认自动分配")
    p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p.add_argument("--resume", metavar="FILE", help="从会话文件恢复")
    return p


# ----------------------------------------------------------------------
# Sub-commands
# ----------------------------------------------------------------------


def cmd_init(console: Console, args) -> int:
    ensure_dirs()
    target = Path(args.config) if args.config else CONFIG_FILE
    try:
        path = write_default_config(target)
    except FileExistsError:
        console.print(f"[highlight]配置文件已存在: {target}[/highlight]")
        return 1
    console.print(f"[ok]已生成配置文件:[/ok] {path}")

    # Also seed the rules file so users have something to edit.
    if not RULES_FILE.exists():
        RULES_FILE.write_text(DEFAULT_RULES_TEMPLATE, encoding="utf-8")
        console.print(f"[ok]已生成规则文件:[/ok] {RULES_FILE}")

    console.print(
        "\n接下来设置 API Key（任选其一）:\n"
        "  1. 编辑上面的文件，填写 [accent]api_key[/accent]\n"
        "  2. 设置环境变量 [accent]export OPENMOON_API_KEY=sk-...[/accent]\n"
    )
    return 0


def cmd_sessions(console: Console) -> int:
    items = list_sessions(all_heroes=True)
    if not items:
        console.print("[dim]暂无已保存的会话[/dim]")
        return 0
    table = Table(title="已保存的会话", show_lines=False)
    table.add_column("#", style="dim", width=3)
    table.add_column("标题", style="white")
    table.add_column("角色", style="magenta")
    table.add_column("轮次", justify="right", style="cyan")
    table.add_column("消息", justify="right", style="dim")
    table.add_column("保存时间", style="dim")
    for i, item in enumerate(items, 1):
        import time as _t

        table.add_row(
            str(i),
            item["title"][:42],
            item.get("hero") or "—",
            str(item["turns"]),
            str(item["messages"]),
            _t.strftime("%m-%d %H:%M", _t.localtime(item["saved_at"])),
        )
    console.print(table)
    console.print("[dim]用 `openmoon resume` 继续最近一次会话[/dim]")
    return 0


# ----------------------------------------------------------------------
# Session controller
# ----------------------------------------------------------------------


class App:
    def __init__(self, config: Config, console: Console, args):
        self.console = console
        self.args = args
        self.config = config
        self.mcp = MCPManager()
        self.registry = build_default_registry(config)
        self.verbose = bool(args.verbose)
        # 工作区渲染器：思考/工具/对话全显示，任何时候都不静音。
        # 聊天区的输出由 agent 扇出去（见 FanoutHandler），不在这儿镜像。
        self.handler = RichHandler(console, verbose=self.verbose)
        # 启动时的目录，/cd - 回到这里
        self._start_workspace = str(config.workspace)
        # 记住「主模型」配置，/switch 切到免费模型后能切回来。
        self._main_model = config.model
        self._main_base_url = config.base_url
        self._main_api_key = config.api_key
        self._dangbei_model = DANGBEI_MODELS[0]
        self._backend = "main"  # "main" | "dangbei"
        self.client = ModelClient(
            model=config.model,
            base_url=config.base_url,
            api_key=config.api_key,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            max_call_retries=config.max_call_retries,
            retry_base_delay=config.retry_base_delay,
        )

        # 角色卡机制已废弃：OpenMoon就是OpenMoon本人，不挂任何可替换人格卡。
        ensure_dirs()
        self.hero_library = None
        self.hero = None

        self.agent = Agent(config, self.client, self.registry, handler=self.handler)

        # Wire up the interactive permission prompt.
        self.prompt = None
        self.handler._confirm_fn = self._confirm

        # 插话通道：让OpenMoon在说话时也能收到用户的实时输入（方案 B · 双窗口）。
        # 只在交互模式下启用；建管道并把读取器挂到 agent 上。
        self.interject: InterjectionChannel | None = None
        self.interject_thread = None
        self._interject_stop = None
        if not args.prompt:
            try:
                self.interject = InterjectionChannel()
                self.interject.ensure()
                self._interjection_queue = deque()
                self._interjection_lock = threading.Lock()
                self.agent.interjection_source = self._poll_interjections
                # 聊天区渲染器：OpenMoon全部的话都写进 chat.out，moon-1 那边 tail。
                # 挂上后 agent 就扇出——工作区照样收全量（思考/工具/对话），
                # 聊天区只出对话。一个脑子、两个输出面，前台后台都同步。
                self.agent.set_chat_handler(QuietHandler(CHAT_OUT_FILE))
                # 后台监听：闲时一有插话就当正常输入起一整轮（方案 C）。
                self._interject_stop = threading.Event()
                self.interject_thread = threading.Thread(
                    target=self._interject_worker,
                    name="moon-interject",
                    daemon=True,
                )
                self.interject_thread.start()
            except OSError:  # noqa: BLE001 — 通道失败不该挡住主流程
                self.interject = None
                self.interject_thread = None

        self._mcp_errors: list[str] = []

    # ------------------------------------------------------------------
    def _poll_interjections(self):
        with self._interjection_lock:
            self._interjection_queue.extend(self.interject.poll())
            items = list(self._interjection_queue)
            self._interjection_queue.clear()
            return items

    def _interject_worker(self) -> None:
        stop = self._interject_stop
        while stop is not None and not stop.is_set():
            with self._interjection_lock:
                try:
                    self._interjection_queue.extend(self.interject.poll())
                except Exception:
                    pass
                # Obtain the same turn lock before draining. The foreground
                # either owns the queue's contents or we own the entire turn.
                acquired = bool(self._interjection_queue) and self.agent._busy.acquire(
                    blocking=False
                )
                text = ""
                if acquired:
                    text = "\n".join(self._interjection_queue)
                    self._interjection_queue.clear()
            if acquired:
                self.agent._background_turn = True
                try:
                    self.agent._run_locked(text)
                except Exception as exc:
                    self.agent.out.on_notice(f"插话失败: {exc}", "warn")
                finally:
                    self.agent._background_turn = False
                    self.agent._busy.release()
            stop.wait(0.4)

    # ------------------------------------------------------------------
    def _build_main_client(self) -> "ModelClient":
        return ModelClient(
            model=self._main_model,
            base_url=self._main_base_url,
            api_key=self._main_api_key,
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
            max_call_retries=self.config.max_call_retries,
            retry_base_delay=self.config.retry_base_delay,
        )

    def _handle_switch(self, arg: str) -> None:
        """在「主模型（付费中转）」和「当贝（免费）」之间切换。

        用法：
          /switch              主 <-> 当贝 来回切
          /switch main         切回主模型
          /switch dangbei      切到当贝
          /switch dangbei <模型>  切到当贝并指定模型，如 /switch dangbei kimi-k2
          /switch status       看当前用的哪边
        """
        arg = arg.strip()
        sub = arg.split(maxsplit=1)
        head = sub[0].lower() if sub else ""
        rest = sub[1].strip() if len(sub) > 1 else ""

        if head in ("", "toggle"):
            target = "main" if self._backend == "dangbei" else "dangbei"
        elif head in ("main", "deepseek", "付费"):
            target = "main"
        elif head in ("dangbei", "db", "免费", "free"):
            target = "dangbei"
        elif head == "status":
            self.console.print(
                f"当前后端: [accent]{self._backend}[/accent]  "
                f"模型: [accent]{self.client.model}[/accent]"
            )
            self.console.print(
                f"[dim]主模型 {self._main_model}  ·  当贝 {self._dangbei_model}[/dim]"
            )
            return
        else:
            self.console.print(
                "[highlight]用法: /switch [main|dangbei|status] "
                "或 /switch dangbei <模型名>[/highlight]"
            )
            return

        if target == "main":
            self.client = self._build_main_client()
            self._backend = "main"
            self.console.print(
                f"已切回主模型 [accent]{self._main_model}[/accent]（按量计费）"
            )
        else:
            if rest:
                self._dangbei_model = rest
            self.client = DangbeiClient(
                model=self._dangbei_model,
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
            )
            self._backend = "dangbei"
            self.console.print(
                f"已切到当贝 [accent]{self._dangbei_model}[/accent]（免费）\n"
                f"[dim]可用: {' · '.join(DANGBEI_MODELS)}[/dim]\n"
                "[highlight]提示：当贝不支持原生工具调用，"
                "工具调用改由文本解析，稳定性略降。[/highlight]"
            )

        # 把新 client 挂到 agent 上，并刷新 system prompt。
        self.agent.client = self.client
        self.agent.refresh_system_prompt()

    # ------------------------------------------------------------------
    def switch_hero(self, hero) -> None:
        """已废弃：OpenMoon不挂角色卡。保留空实现只为兼容旧调用点。"""
        return

    # ------------------------------------------------------------------
    def setup(self) -> None:
        if self.config.mcp_servers:
            with self.console.status("[accent]连接 MCP 服务器…[/accent]"):
                self.mcp.connect_all(self.config.mcp_servers)
            self._mcp_errors = list(self.mcp.errors)
            for tool in self.mcp.tools():
                self.registry.register(tool)

    def _confirm(self, action: str, detail: str) -> bool:
        if self.config.auto_approve and action != "以 root 执行命令":
            return True
        if self.prompt is None:
            return False
        self.console.print()
        self.console.print(
            Panel(
                Text(detail, style="white"),
                title=f"[highlight]需要确认：{action}[/highlight]",
                border_style="highlight",
            )
        )
        try:
            answer = (
                self.prompt.prompt(
                    ANSI(f"{ansi_prompt()}允许吗? [y/N/a=全部允许] \x1b[0m")
                )
                .strip()
                .lower()
            )
        except (KeyboardInterrupt, EOFError):
            return False
        if answer == "a":
            self.config.auto_approve = True
            self.console.print("[highlight]已开启自动批准模式[/highlight]")
            return True
        return answer in ("y", "yes")

    # ------------------------------------------------------------------
    def run_once(self, text: str) -> int:
        self.console.print()
        self.agent.run(text)
        stats = self.agent.session.stats
        self.console.print(f"\n[dim]· {_stats_line(stats)}[/dim]")
        return 0

    def run_interactive(self) -> int:
        self.prompt = build_prompt_session(self._slash_commands())
        self._print_banner()
        if self._mcp_errors:
            for err in self._mcp_errors:
                self.console.print(f"[highlight]⚠ MCP: {err}[/highlight]")

        from .theme import accent_ansi

        while True:
            try:
                text = self.prompt.prompt(ANSI(f"{accent_ansi(True)}☾ › \x1b[0m"))
            except KeyboardInterrupt:
                continue
            except EOFError:
                self.console.print("\n[dim]再见[/dim]")
                break

            text = text.strip()
            if not text:
                continue
            if text.startswith("/"):
                if self._handle_command(text):
                    break
                continue

            try:
                self.console.print()
                self.agent.run(text)
                stats = self.agent.session.stats
                self.console.print(f"\n[dim]· {_stats_line(stats)}[/dim]\n")
            except KeyboardInterrupt:
                self.console.print("\n[highlight]⚠ 已中断[/highlight]\n")
            except Exception as exc:  # noqa: BLE001
                if self.args.debug:
                    raise
                self.console.print(f"[err]✗ {exc}[/err]\n")

        if self.args.save_session and self.agent.session.messages:
            path = save_session(self.agent.session)
            self.console.print(f"[dim]会话已保存: {path}[/dim]")
        # 退出快照: 把本窗全部上下文落到 contexts/
        try:
            from .dumpcontext import clear_live_context, dump_context

            if self.agent.session.messages:
                dp = dump_context(
                    self.agent.session,
                    reason="exit",
                    extra={
                        "model": self.config.model,
                        "workspace": str(self.config.workspace),
                    },
                )
                if dp:
                    self.console.print(f"[dim]本窗上下文已快照: {dp}[/dim]")
            # 正规快照已落盘, 清掉看门狗留下的活跃残片, 免得下次接续重复。
            clear_live_context()
        except Exception:  # noqa: BLE001
            pass
        if self._interject_stop is not None:
            self._interject_stop.set()
        if self.interject is not None:
            self.interject.close()
        return 0

    def _print_banner(self) -> None:
        # 外壳自带启动画面时（OpenMoon的启动器），把这份压掉，别打两遍。
        if os.environ.get("OPENMOON_BANNER", "").strip().lower() in (
            "off",
            "0",
            "no",
            "none",
            "quiet",
        ):
            return
        from .theme import accent_hex

        self.console.print(
            Panel(
                BANNER.format(
                    version=__version__,
                    model=self.config.model,
                    base_url=self.config.base_url,
                    workspace=self.config.workspace,
                ),
                border_style=accent_hex(),
            )
        )
        n_tools = len(self.registry)
        mcp_note = (
            f" · {len(self.mcp.clients)} 个 MCP 服务器" if self.mcp.clients else ""
        )
        self.console.print(
            f"[dim]{n_tools} 个工具{mcp_note}"
            + (" · 自动批准已开启" if self.config.auto_approve else "")
            + "[/dim]"
        )
        if self.interject is not None:
            self.console.print(
                "[dim]聊天区：跑 [accent]moon-1[/accent] 开一个聊天窗口"
                "（或 [accent]moon-say[/accent]），对话走那边，工作区留在这儿[/dim]\n"
            )

    # ------------------------------------------------------------------
    def _slash_commands(self) -> list[tuple[str, str]]:
        """当前 agent 的命令表（本地模型形态下文案和可用项都跟着走）。"""
        from .ui import build_slash_commands

        base = (self.config.base_url or "").lower()
        local = "127.0.0.1" in base or "localhost" in base or "0.0.0.0" in base
        return build_slash_commands(
            getattr(self.config, "agent_name", "OpenMoon") or "OpenMoon",
            local_model=local,
        ) + [('/benchmark', '本地用量统计；/benchmark live 运行计费的隔离 A/B 测试')]

    def _handle_cd(self, arg: str) -> None:
        """切换工具执行的工作目录。"""
        if not arg:
            self.console.print(f"[dim]当前工作目录:[/dim] {self.config.workspace}")
            return
        start_dir = getattr(self, "_start_workspace", self.config.workspace)
        raw = arg.strip().strip('"').strip("'")
        if raw == "-":
            target = Path(start_dir)
        else:
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = Path(self.config.workspace) / target
        try:
            target = target.resolve()
        except OSError:
            target = target.absolute()
        if not target.is_dir():
            self.console.print(f"[highlight]不是目录: {target}[/highlight]")
            return
        self.config.workspace = str(target)
        try:
            os.chdir(target)
        except OSError as exc:
            self.console.print(f"[highlight]切换失败: {exc}[/highlight]")
            return
        self.console.print(f"[ok]工作目录已切换:[/ok] {target}")

    def _handle_command(self, text: str) -> bool:
        """Handle a slash command. Returns True when the app should exit."""
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/exit", "/quit", "/q"):
            if self.args.save_session and self.agent.session.messages:
                path = save_session(self.agent.session)
                self.console.print(f"[dim]会话已保存: {path}[/dim]")
            return True

        if cmd == '/benchmark':
            self.agent.run(text)
            return False

        if cmd == "/help":
            table = Table(show_header=False, box=None, padding=(0, 2))
            table.add_column(style="cyan", no_wrap=True)
            table.add_column(style="white")

            for c, d in self._slash_commands():
                table.add_row(c, d)
            self.console.print(table)

        elif cmd in ("/new", "/clear"):
            self.agent.reset()
            self.console.print("[ok]已清空上下文，开始新会话[/ok]")

        elif cmd == "/cd":
            self._handle_cd(arg)

        elif cmd == "/history":
            msgs = self.agent.messages
            tokens = history_tokens(msgs)
            roles: dict[str, int] = {}
            for m in msgs:
                roles[m.get("role", "?")] = roles.get(m.get("role", "?"), 0) + 1
            detail = ", ".join(f"{k}: {v}" for k, v in roles.items())
            pct = 100 * tokens / max(1, self.config.compress_threshold)
            self.console.print(
                f"消息总数 [accent]{len(msgs)}[/accent] ({detail})\n"
                f"估算 tokens [accent]{tokens}[/accent] / 压缩阈值 "
                f"{self.config.compress_threshold} ([highlight]{pct:.0f}%[/highlight])"
            )

        elif cmd == "/tools":
            table = Table(title=f"可用工具 ({len(self.registry)})")
            table.add_column("名称", style="cyan", no_wrap=True)
            table.add_column("说明", style="white")
            table.add_column("来源", style="dim")
            for tool in sorted(self.registry.all(), key=lambda t: t.name):
                source = (
                    "MCP" if tool.name in {t.name for t in self.mcp.tools()} else "内置"
                )
                desc = tool.description.split("\n")[0][:70]
                table.add_row(tool.name, desc, source)
            self.console.print(table)

        elif cmd == "/mcp":
            lines = self.mcp.summary()
            if lines:
                self.console.print("已连接:")
                for line in lines:
                    self.console.print(f"  [ok]✓[/ok] {line}")
            else:
                self.console.print("[dim]没有已连接的 MCP 服务器[/dim]")
            for err in self._mcp_errors:
                self.console.print(f"  [err]✗[/err] {err}")

        elif cmd == "/model":
            if not arg:
                self.console.print(f"当前模型: [accent]{self.config.model}[/accent]")
                self.console.print("[dim]用法: /model <名称> 切换模型[/dim]")
            else:
                self.config.model = arg
                self.client.model = arg
                self.agent.refresh_system_prompt()
                self.console.print(f"已切换到模型 [accent]{arg}[/accent]")

        elif cmd == "/switch":
            self._handle_switch(arg)

        elif cmd == "/hero":
            self.console.print(
                "[dim]角色卡已废弃。OpenMoon就是OpenMoon，不挂任何人设卡。[/dim]"
            )

        elif cmd == "/sudo":
            self._handle_sudo(arg)

        elif cmd == "/access":
            self._handle_access(arg)

        elif cmd == "/profile":
            self._handle_profile(arg)

        elif cmd == "/skills":
            self._handle_skills(arg)

        elif cmd == "/memory":
            self._handle_memory(arg)

        elif cmd == "/config":
            self.console.print(
                f"[dim]项目根目录:[/dim] {PROJECT_ROOT}\n"
                f"[dim]配置文件:  [/dim] {CONFIG_FILE}"
                + (
                    "  [ok](已加载)[/ok]"
                    if CONFIG_FILE.is_file()
                    else "  [highlight](不存在，用 openmoon init 生成)[/highlight]"
                )
                + f"\n[dim]规则文件:  [/dim] {RULES_FILE}"
                + (
                    "  [ok](已加载)[/ok]"
                    if RULES_FILE.is_file()
                    else "  [highlight](不存在)[/highlight]"
                )
                + f"\n[dim]会话目录:  [/dim] {SESSIONS_DIR}\n"
            )
            data = self.config.to_dict()
            data["mcp_servers"] = [
                {
                    "name": s.name,
                    "transport": s.transport,
                    "command": s.command,
                    "url": s.url,
                }
                for s in self.config.mcp_servers
            ]
            for key in ("api_key",):
                if data.get(key):
                    data[key] = data[key][:6] + "…" + data[key][-4:]
            self.console.print_json(json.dumps(data, ensure_ascii=False))

        elif cmd == "/rules":
            rules = load_rules()
            if not rules:
                self.console.print(
                    f"[highlight]规则文件为空或不存在: {RULES_FILE}[/highlight]\n"
                    "[dim]写入内容后会拼进 system prompt，对该 agent 每次对话生效。[/dim]"
                )
            else:
                self.console.print(
                    Panel(
                        Text(rules, style="white"),
                        title=f"[accent]底层规则 · {RULES_FILE}[/accent]",
                        border_style="cyan",
                    )
                )
                self.console.print(
                    "[dim]修改该文件后，用 /rules 查看；新会话或 /new 后生效。[/dim]"
                )

        elif cmd == "/save":
            if not self.agent.session.messages:
                self.console.print("[highlight]当前没有可保存的内容[/highlight]")
            else:
                path = save_session(self.agent.session)
                self.console.print(f"[ok]已保存:[/ok] {path}")

        elif cmd == "/dump":
            from .dumpcontext import dump_context

            if not self.agent.session.messages:
                self.console.print("[highlight]当前没有可快照的上下文[/highlight]")
            else:
                path = dump_context(self.agent.session, reason="manual")
                self.console.print(f"[ok]本窗上下文已快照:[/ok] {path}")

        elif cmd == "/contexts":
            from .dumpcontext import list_contexts

            items = list_contexts(limit=10)
            if not items:
                self.console.print("[dim]暂无上下文快照（进程退出时自动生成）[/dim]")
            for i, item in enumerate(items, 1):
                when = item.get("dumped_at_iso", item.get("name", ""))
                reason = item.get("reason", "?")
                n = item.get("message_count", "?")
                self.console.print(
                    f"  {i}. [white]{when}[/white] "
                    f"[dim]({reason}, {n} 条)[/dim]  {item['name']}"
                )

        elif cmd == "/sessions":
            items = list_sessions()
            if not items:
                self.console.print("[dim]暂无已保存的会话[/dim]")
            for i, item in enumerate(items[:10], 1):
                self.console.print(
                    f"  {i}. [white]{item['title'][:50]}[/white] "
                    f"[dim]({item['turns']} 轮)[/dim]"
                )

        elif cmd == "/resume":
            self._resume()

        elif cmd == "/auto":
            self.config.auto_approve = not self.config.auto_approve
            state = "开启" if self.config.auto_approve else "关闭"
            self.console.print(
                f"[highlight]自动批准已{state}[/highlight]"
                + (" — 危险操作将直接执行" if self.config.auto_approve else "")
            )

        elif cmd == "/verbose":
            self.verbose = not self.verbose
            self.handler.verbose = self.verbose
            self.console.print(
                f"[dim]详细输出已{'开启' if self.verbose else '关闭'}[/dim]"
            )

        else:
            self.console.print(f"[highlight]未知命令: {cmd}[/highlight]（试试 /help）")
        return False

    def _handle_sudo(self, arg: str) -> None:
        """Handle /sudo: set, check, clear, or show status."""
        sub = (arg or "").split(maxsplit=1)
        action = sub[0].lower() if sub and sub[0] else "status"
        value = sub[1].strip() if len(sub) > 1 else ""

        if action in ("status", "st"):
            info = sudo_status(self.config)
            state = (
                f"[ok]可用[/ok]（来源: {info['source']}）"
                if info["available"]
                else "[highlight]未配置[/highlight]"
            )
            self.console.print(f"sudo 凭据: {state}")
            if info["file_exists"]:
                mode = info["file_mode"] or "?"
                warn = (
                    "  [err]⚠ 权限过于开放，其他用户可读！建议 chmod 600[/err]"
                    if info["warn_insecure"]
                    else "  [ok](权限正常)[/ok]"
                )
                self.console.print(f"密码文件: {info['file']}  模式: {mode}{warn}")
            self.console.print(
                f"[dim]提权工具: {'已启用' if self.config.allow_root else '已禁用'}"
                f" · 确认策略: {self.config.root_confirm}[/dim]"
            )
            self.console.print(
                "[dim]用法: /sudo set <密码> · /sudo check · /sudo clear[/dim]"
            )

        elif action in ("set", "s"):
            if value:
                # Inline password on the command line.
                os.environ["OPENMOON_SUDO_PASS"] = value
                self.console.print(
                    "[ok]本次运行的 sudo 密码已设置（仅存内存，不写盘）[/ok]"
                )
            else:
                if self.prompt is None:
                    self.console.print(
                        "[highlight]当前不是交互模式，请用 /sudo set <密码>[/highlight]"
                    )
                    return
                try:
                    value = self.prompt.prompt(
                        ANSI(f"{ansi_prompt()}请输入 sudo 密码: \x1b[0m"),
                        is_password=True,
                    ).strip()
                except (KeyboardInterrupt, EOFError):
                    self.console.print("[dim]已取消[/dim]")
                    return
                if not value:
                    self.console.print("[highlight]密码为空，已取消[/highlight]")
                    return
                path = save_sudo_password(value, self.config)
                try:
                    path.chmod(0o600)
                except OSError:
                    pass
                self.console.print(f"[ok]已保存到[/ok] {path}")
                self.console.print(
                    "[err]⚠ 密码以明文保存在该文件中，权限 600。[/err]\n"
                    "[dim]任何能读到该文件的进程都等同于获得 root。"
                    "若担心，改用环境变量 OPENMOON_SUDO_PASS 并删除此文件。[/dim]"
                )

            ok = verify_sudo(self.config)
            if ok.is_error:
                self.console.print(f"[err]{ok.content}[/err]")
            else:
                self.console.print(f"[ok]{ok.content}[/ok]")

        elif action in ("check", "c", "test"):
            result = verify_sudo(self.config)
            color = "red" if result.is_error else "green"
            self.console.print(f"[{color}]{result.content}[/{color}]")

        elif action in ("clear", "del", "remove", "unset"):
            cleared = clear_sudo_password(self.config)
            os.environ.pop("OPENMOON_SUDO_PASS", None)
            if cleared:
                self.console.print("[ok]已删除密码文件并清除环境变量[/ok]")
            else:
                self.console.print("[dim]密码文件不存在；环境变量已清除[/dim]")

        else:
            self.console.print(
                f"[highlight]未知子命令: {action}[/highlight]\n"
                "[dim]用法: /sudo set <密码> · /sudo check · /sudo clear · /sudo status[/dim]"
            )

    def _handle_memory(self, arg: str) -> None:
        """Show / search / delete OpenMoon's durable long-term memories."""
        from .profile import (
            EPISODE_KINDS,
            forget as _forget,
            load_episodes,
            memory_summary,
            reset_memory,
            search_episodes,
        )

        parts = (arg or "").split(maxsplit=1)
        action = parts[0].lower() if parts and parts[0] else "show"
        value = parts[1].strip() if len(parts) > 1 else ""

        if action in ("reset", "clear"):
            reset_memory(self.config)
            self.console.print("[ok]长期记忆已清空[/ok]")
            return

        if action in ("search", "find", "s"):
            if not value:
                self.console.print(
                    "[highlight]用法: /memory search <关键词>[/highlight]"
                )
                return
            hits = search_episodes(value, self.config, limit=20)
            if not hits:
                self.console.print(f"[dim]没有和「{value}」有关的记忆[/dim]")
                return
            for ep in hits:
                self.console.print(
                    f"  [accent]{ep.get('id', '')}[/accent] "
                    f"[dim][{EPISODE_KINDS.get(ep.get('kind', 'fact'), '事')}][/dim] "
                    f"{ep.get('content', '')}"
                )
            return

        if action in ("forget", "del", "rm"):
            if not value:
                self.console.print("[highlight]用法: /memory forget <id>[/highlight]")
                return
            if _forget(value, self.config):
                self.console.print(f"[ok]已忘掉 {value}[/ok]")
            else:
                self.console.print(
                    f"[highlight]找不到 id 为 {value} 的记忆[/highlight]"
                )
            return

        # default: show
        summary = memory_summary(self.config)
        if not summary["total"]:
            self.console.print(
                "[dim]还没有记忆。OpenMoon会在对话中自己记下重要的事。[/dim]"
            )
            return

        kinds = " · ".join(
            f"{EPISODE_KINDS.get(k, k)} {v}" for k, v in summary["by_kind"].items()
        )
        self.console.print(
            f"共 [accent]{summary['total']}[/accent] 条记忆  [dim]{kinds}[/dim]"
        )
        self.console.print()

        episodes = sorted(
            load_episodes(self.config),
            key=lambda e: (-e.get("importance", 3), -e.get("ts", 0)),
        )
        for ep in episodes[:25]:
            stars = "★" * ep.get("importance", 3)
            seen = ep.get("times_seen", 1)
            extra = f" [dim](提过 {seen} 次)[/dim]" if seen > 1 else ""
            self.console.print(
                f"  [dim]{ep.get('id', '')}[/dim] [highlight]{stars}[/highlight] "
                f"{ep.get('content', '')}"
                f" [dim]· {ep.get('created', '')}[/dim]{extra}"
            )
        if len(episodes) > 25:
            self.console.print(f"  [dim]… 还有 {len(episodes) - 25} 条[/dim]")

        self.console.print(
            f"\n[dim]记忆文件: {summary['path_md']}[/dim]\n"
            "[dim]这些记忆每次对话都会注入，所以OpenMoon换新对话也记得。[/dim]"
        )

    def _handle_skills(self, arg: str) -> None:
        """List OpenMoon's skills, or show one skill's full content."""
        from .skills import load_skills, skills_dir

        lib = load_skills(self.config)
        directory = skills_dir(self.config)

        if not len(lib):
            self.console.print(
                f"[dim]还没有技能。技能目录: {directory}[/dim]\n"
                "[dim]新建一个 .md 文件即可，例如 skills/整理日志.md[/dim]\n"
                "[dim]格式参考 skills/_template.md（下划线开头的文件不会被加载）[/dim]"
            )
            return

        target = (arg or "").strip()
        if target:
            skill = lib.get(target)
            if skill is None:
                self.console.print(
                    f"[highlight]找不到技能 '{target}'[/highlight]\n"
                    f"[dim]可用: {', '.join(lib.names())}[/dim]"
                )
                return
            try:
                content = skill.path.read_text(encoding="utf-8")
            except OSError as exc:
                self.console.print(f"[err]读取失败: {exc}[/err]")
                return
            self.console.print(
                Panel(
                    Markdown(content, code_theme="nord"),
                    title=f"[accent]{skill.name} · {skill.path}[/accent]",
                    border_style="cyan",
                )
            )
            return

        table = Table(title=f"OpenMoon的技能 ({len(lib)})", show_lines=False)
        table.add_column("#", style="dim", width=3)
        table.add_column("技能", style="cyan", no_wrap=True)
        table.add_column("说明", style="white")
        table.add_column("文件", style="dim", no_wrap=True)
        for i, skill in enumerate(lib.all(), 1):
            table.add_row(
                str(i),
                skill.name,
                skill.summary or "-",
                skill.path.name if skill.path else "-",
            )
        self.console.print(table)
        self.console.print(
            f"[dim]目录: {directory}[/dim]\n"
            "[dim]这些技能的名称和说明已注入OpenMoon的上下文；"
            "她需要时会自己 read_file 读取内容。[/dim]\n"
            "[dim]用 /skills <名称> 查看某个技能的完整内容。[/dim]"
        )
        for err in lib.errors:
            self.console.print(f"[highlight]⚠ {err}[/highlight]")

    def _handle_profile(self, arg: str) -> None:
        """Show OpenMoon's long-term observations about 用户."""
        from .profile import profile_md_path, profile_summary, reset_profile

        action = (arg or "").split()[0].lower() if arg.strip() else "show"

        if action in ("reset", "clear"):
            reset_profile(self.config)
            self.console.print("[ok]长期观察记录已清空[/ok]")
            return

        summary = profile_summary(self.config)
        if summary["turns"] == 0:
            self.console.print(
                "[dim]还没有观察记录。多聊几轮，OpenMoon会慢慢记下你的说话方式。[/dim]"
            )
            return

        self.console.print(
            f"共观察 [accent]{summary['turns']}[/accent] 轮对话"
            f" · 记录词条 {summary['terms']} 个"
            f" · 特别笔记 {summary['notes']} 条"
        )
        if summary["top_terms"]:
            terms = "、".join(f"{t}({c})" for t, c in summary["top_terms"])
            self.console.print(f"\n[dim]高频用词:[/dim] {terms}")
        if summary["topics"]:
            topics = "、".join(f"{t}({c}次)" for t, c in summary["topics"])
            self.console.print(f"[dim]关注话题:[/dim] {topics}")
        self.console.print(
            f"\n[dim]完整记录: {profile_md_path(self.config)}[/dim]\n"
            "[dim]这些内容每轮都会注入 system prompt，让OpenMoon的语气越来越像你。[/dim]"
        )

    def _handle_access(self, arg: str) -> None:
        """Handle /access: toggle full-disk access and the sensitive-path guard."""
        parts = (arg or "").split()
        action = parts[0].lower() if parts else "status"
        target = parts[1].lower() if len(parts) > 1 else ""

        if action in ("status", "st", ""):
            up = self.config.unrestricted_paths
            guard = self.config.guard_sensitive_paths
            scope = "可访问整台电脑" if up else "限制在工作目录内"
            self.console.print(
                f"全盘访问: {'[ok]已开启[/ok]' if up else '[highlight]已关闭[/highlight]'}"
                f"（文件操作{scope}）"
            )
            self.console.print(
                f"敏感路径确认: {'[ok]开启[/ok]' if guard else '[err]已关闭[/err]'}"
                + ("" if guard else "  [err]⚠ 私钥/凭据/其他用户数据将不再拦截[/err]")
            )
            self.console.print(
                f"[dim]提权工具: {'已启用' if self.config.allow_root else '已禁用'}"
                "[/dim]"
            )
            self.console.print("[dim]用法: /access on|off · /access guard on|off[/dim]")
            return

        if action in ("on", "enable", "yes"):
            self.config.unrestricted_paths = True
            self.console.print(
                "[ok]已开启全盘访问[/ok]：文件工具可读写工作目录之外的路径。"
            )
            return

        if action in ("off", "disable", "no"):
            self.config.unrestricted_paths = False
            self.console.print("[ok]已关闭全盘访问[/ok]：文件操作限制在工作目录内。")
            return

        if action == "guard":
            if target in ("on", "enable", "yes"):
                self.config.guard_sensitive_paths = True
                self.console.print("[ok]已开启敏感路径确认[/ok]")
            elif target in ("off", "disable", "no"):
                self.config.guard_sensitive_paths = False
                self.console.print(
                    "[err]⚠ 已关闭敏感路径确认[/err]：agent 现在读写 ~/.ssh、"
                    "浏览器 cookie、其他用户目录等都不会再询问。"
                )
            else:
                self.console.print("[highlight]用法: /access guard on|off[/highlight]")
            return

        self.console.print(
            f"[highlight]未知子命令: {action}[/highlight]\n"
            "[dim]用法: /access on|off · /access guard on|off[/dim]"
        )

    def _resume(self) -> None:
        path = latest_session_path(None)
        if path is None:
            self.console.print("[highlight]没有可恢复的会话[/highlight]")
            return
        try:
            session = load_session(path)
        except Exception as exc:  # noqa: BLE001
            self.console.print(f"[err]载入失败: {exc}[/err]")
            return
        self.agent.session = session
        self.agent.refresh_system_prompt()
        self.console.print(
            f"[ok]已恢复会话:[/ok] {session.title} "
            f"([dim]{len(session.messages)} 条消息[/dim])"
        )


# ----------------------------------------------------------------------
# main
# ----------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from .theme import build_theme

    # highlight=False：关掉 rich 的自动高亮，否则数字/关键词会被强行刷成
    # 默认的青色黄色，在月白这套冷色里特别脏。
    console = Console(theme=build_theme(), highlight=False)

    # Sub-commands handled before full config loading.
    if argv and argv[0] == "init":
        parser = build_parser()
        args = parser.parse_args(argv[1:])
        return cmd_init(console, args)
    if argv and argv[0] in ("sessions", "ls-sessions"):
        return cmd_sessions(console)

    parser = build_parser()
    args = parser.parse_args(argv)

    overrides: dict[str, Any] = {}
    if args.preset:
        overrides.update(PRESETS[args.preset])
        if args.preset == "ollama" and not args.api_key:
            overrides.setdefault("api_key", "ollama")
    for src, dst in (
        (args.model, "model"),
        (args.base_url, "base_url"),
        (args.api_key, "api_key"),
        (args.max_iterations, "max_iterations"),
        (args.temperature, "temperature"),
        (args.max_tokens, "max_tokens"),
    ):
        if src is not None:
            overrides[dst] = src
    if args.auto:
        overrides["auto_approve"] = True
    if args.no_shell:
        overrides["enable_shell"] = False
    if args.no_root:
        overrides["allow_root"] = False
    if args.unrestricted:
        overrides["unrestricted_paths"] = True
    if args.no_path_guard:
        overrides["guard_sensitive_paths"] = False
    if args.cwd:
        overrides["workspace"] = str(Path(args.cwd).expanduser().resolve())

    # A password given on the command line stays in this process's environment
    # only: it is never written to disk and never enters the transcript.
    if args.sudo_pass:
        os.environ["OPENMOON_SUDO_PASS"] = args.sudo_pass

    if args.config:
        import yaml

        cfg_path = Path(args.config).expanduser()
        if not cfg_path.is_file():
            console.print(f"[err]配置文件不存在: {cfg_path}[/err]")
            return 1
        overrides = {**(yaml.safe_load(cfg_path.read_text()) or {}), **overrides}

    config = load_config(overrides)

    if (
        not config.api_key
        and "localhost" not in config.base_url
        and "127.0.0.1" not in config.base_url
    ):
        console.print(
            "[highlight]⚠ 未检测到 API Key[/highlight]\n"
            "  请设置： [accent]export OPENMOON_API_KEY=sk-...[/accent]\n"
            "  或运行： [accent]openmoon init[/accent] 生成配置文件\n"
            "  或指定： [accent]openmoon -k sk-...[/accent]\n"
        )

    if args.print_tools:
        registry = build_default_registry(config)
        table = Table(title=f"内置工具 ({len(registry)})")
        table.add_column("名称", style="cyan")
        table.add_column("说明", style="white")
        for tool in sorted(registry.all(), key=lambda t: t.name):
            table.add_row(tool.name, tool.description.split("\n")[0][:80])
        console.print(table)
        return 0

    if args.list_models:
        client = ModelClient(
            config.model,
            config.base_url,
            config.api_key,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            max_call_retries=config.max_call_retries,
            retry_base_delay=config.retry_base_delay,
        )
        try:
            for name in client.list_models():
                console.print(name)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[err]✗ {exc}[/err]")
            return 1
        return 0

    if args.web:
        from .webui import run_web

        try:
            run_web(config, port=args.web_port, open_browser=not args.no_browser)
        except KeyboardInterrupt:
            pass
        except Exception as exc:  # noqa: BLE001
            if args.debug:
                raise
            console.print(f"[err]✗ {exc}[/err]")
            return 1
        return 0

    if args.tui:
        from .tui import run_tui

        try:
            run_tui(config, verbose=args.verbose)
        except KeyboardInterrupt:
            pass
        except Exception as exc:  # noqa: BLE001
            if args.debug:
                raise
            console.print(f"[err]✗ {exc}[/err]")
            return 1
        return 0

    app = App(config, console, args)
    app.setup()

    # 退出快照: moon 进程关闭时, 把本窗上下文存到 Agent 根下 contexts/
    # 除了信号/atexit, 还起一个看门狗线程持续刷盘 —— SIGKILL 抓不到信号,
    # 但至少留有近实时的一份, 下次启动能接上。
    try:
        from .dumpcontext import install_dump_hook

        install_dump_hook(
            lambda: app.agent.session,
            get_messages=lambda: list(app.agent.session.messages),
            extra={
                "model": getattr(config, "model", None),
                "workspace": str(getattr(config, "workspace", "")),
            },
            quiet=False,
        )
    except Exception:  # noqa: BLE001
        pass

    if args.resume:
        try:
            app.agent.session = load_session(args.resume)
            console.print(f"[ok]已载入会话:[/ok] {app.agent.session.title}")
        except Exception as exc:  # noqa: BLE001
            console.print(f"[err]载入失败: {exc}[/err]")
            return 1

    if args.prompt:
        text = " ".join(args.prompt)
        try:
            return app.run_once(text)
        except KeyboardInterrupt:
            console.print("\n[highlight]⚠ 已中断[/highlight]")
            return 130
        except Exception as exc:  # noqa: BLE001
            if args.debug:
                raise
            console.print(f"[err]✗ {exc}[/err]")
            return 1
        finally:
            app.agent.close()
            app.mcp.close()

    try:
        return app.run_interactive()
    finally:
        app.agent.close()
        app.mcp.close()


if __name__ == "__main__":
    sys.exit(main())
