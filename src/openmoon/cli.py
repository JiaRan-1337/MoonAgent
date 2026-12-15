import argparse
import sys
from getpass import getpass
from pathlib import Path
from urllib.parse import urlsplit

from .agent import Agent, NullHandler
from .config import load_config
from .providers.openai_compat import ModelClient
from .tools import build_default_registry


class Terminal(NullHandler):
    def confirm(self, action, detail):
        return input(f"\n{action}: {detail}\n允许？[y/N] ").strip().lower() == "y"

    def on_notice(self, text, level="info"):
        print(text, file=sys.stderr)

    def on_assistant_text(self, text, *, streaming=True):
        print(text, end="", flush=True)

    def on_turn_end(self, reason):
        print()


def main():
    parser = argparse.ArgumentParser(prog="openmoon", description="OpenMoon CLI")
    parser.add_argument("--shell", action="store_true", help="允许申请执行本机命令，每次需确认")
    parser.add_argument("--self-test", action="store_true", help="离线自检")
    parser.add_argument("--cli", action="store_true", help="使用命令行")
    args = parser.parse_args()
    config = load_config()
    if not args.cli and not args.self_test:
        from .webui import run_web

        config.enable_shell = True
        run_web(config)
        return
    if args.self_test:
        from tempfile import TemporaryDirectory

        from .providers.openai_compat import StreamChunk
        from .storage import atomic_write_text

        class Offline:
            def stream(self, messages, **kwargs):
                return StreamChunk(content="ok", finish_reason="stop")

        with TemporaryDirectory() as folder:
            config.workspace = folder
            atomic_write_text(Path(folder) / "样例.txt", "OpenMoon")
            agent = Agent(config, Offline(), build_default_registry(config))
            try:
                result = agent._execute_tool("read_file", {"path": "样例.txt"})
                if result.is_error or "OpenMoon" not in result.content:
                    raise RuntimeError(result.content)
                if agent.run("hello") != "ok":
                    raise RuntimeError("offline conversation failed")
            finally:
                agent.close()
        print("OpenMoon offline test OK")
        return
    print("OpenMoon  ·  0.1.0     /exit 退出")
    try:
        if not config.base_url:
            config.base_url = input("兼容服务地址：").strip()
        address = urlsplit(config.base_url)
        if (
            not address.hostname
            or address.username
            or address.query
            or address.fragment
            or not (
                address.scheme == "https"
                or (
                    address.scheme == "http"
                    and address.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
        ):
            input("请输入 HTTPS 地址或本地 HTTP 地址。回车退出。")
            return
        config.model = config.model or input("模型名称：").strip()
        if not config.model:
            return
        if not config.api_key:
            config.api_key = getpass("API Key（仅本次使用）：").strip()
        if not config.api_key:
            return
        folder = input(f"工作目录 [回车使用 {config.workspace}]：").strip().strip('"')
        if folder:
            path = Path(folder).expanduser().resolve()
            if not path.is_dir():
                input("目录不存在。回车退出。")
                return
            config.workspace = str(path)
    except (EOFError, KeyboardInterrupt):
        return
    config.enable_shell = args.shell
    client = ModelClient(
        config.model, config.base_url, config.api_key, max_tokens=config.max_tokens
    )
    agent = Agent(config, client, build_default_registry(config), handler=Terminal())
    try:
        while True:
            text = input("OpenMoon > ").strip()
            if text == "/exit":
                break
            if text:
                agent.run(text)
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        agent.close()
