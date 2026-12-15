"""Shell command execution tool."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

from ..process import run_process
from .base import Tool, ToolContext, ToolError, ToolResult

MAX_OUTPUT = 60_000

PROTECTED_SYSTEM_DIRS = {
    "/",
    "/boot",
    "/etc",
    "/usr",
    "/lib",
    "/lib64",
    "/bin",
    "/sbin",
    "/var",
    "/sys",
    "/proc",
    "/dev",
    "/opt",
    "/root",
    "/home",
}

BLOCK_REASONS = {
    "root delete": "禁止递归删除系统目录。",
    "disk destroy": "这是被绝对禁止的磁盘/分区破坏操作。",
    "fork bomb": "这是被绝对禁止的 fork bomb（资源耗尽攻击）。",
    "priv esc": "这是被绝对禁止的提权或持久化后门操作。",
    "perm damage": "这是被绝对禁止的系统权限破坏操作。",
}

_SHELL_SPLIT = re.compile(r"(?:&&|\|\||;|\||\n)")


def _strip_wrappers(tokens: list[str]) -> list[str]:
    """Drop privilege/session wrappers so the real command is analysed."""
    wrappers = {
        "sudo",
        "doas",
        "env",
        "nohup",
        "setsid",
        "time",
        "command",
        "exec",
        "nice",
        "ionice",
        "stdbuf",
    }
    out = list(tokens)
    while out:
        head = os.path.basename(out[0])
        if head in wrappers:
            out.pop(0)
            while out and (out[0].startswith("-") or "=" in out[0].split("=")[0]):
                out.pop(0)
            continue
        break
    return out


def _analyse_segment(segment: str) -> str | None:
    """Return a refusal category for one command segment, else None."""
    segment = segment.strip()
    if not segment:
        return None

    compact = re.sub(r"\s+", "", segment)
    if compact.startswith(":(){") and ":|:" in compact and "};:" in compact:
        return "fork bomb"
    if re.search(r":\s*\(\s*\)\s*\{\s*:?\s*\|\s*:?\s*&\s*;?\s*\}", segment):
        return "fork bomb"

    if re.search(r">\s*/dev/(sd|nvme|vd|hd|mmcblk)", segment):
        return "disk destroy"
    if re.search(r"\bdd\b.*\bof=/dev/(sd|nvme|vd|hd|mmcblk)", segment):
        return "disk destroy"
    if re.search(r"\bdd\b.*\b(if=/dev/(zero|urandom|random)).*\bof=/dev/", segment):
        return "disk destroy"

    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    tokens = _strip_wrappers(tokens)
    if not tokens:
        return None

    cmd = os.path.basename(tokens[0])
    args = tokens[1:]

    if cmd in {"mkfs", "wipefs", "fdisk", "parted", "mkswap"} or cmd.startswith("mkfs."):
        return "disk destroy"
    if cmd in {"shred", "blkdiscard"} and any(a.startswith("/dev/") for a in args):
        return "disk destroy"
    if cmd == "dd" and any(a.startswith("of=/dev/") for a in args):
        return "disk destroy"

    if cmd == "rm":
        recursive = False
        targets: list[str] = []
        end_of_opts = False
        for a in args:
            if end_of_opts:
                targets.append(a)
                continue
            if a == "--":
                end_of_opts = True
                continue
            if a.startswith("--"):
                name = a[2:]
                if name in ("recursive", "dir"):
                    recursive = True
                elif name == "no-preserve-root":
                    return "root delete"
                continue
            if a.startswith("-") and len(a) > 1:
                flags = a[1:]
                if "r" in flags or "R" in flags:
                    recursive = True
                if "f" in flags:
                    pass
                continue
            targets.append(a)

        if recursive:
            for t in targets:
                norm = os.path.normpath(t)
                if norm in ("/", "/*") or t.rstrip("/") == "":
                    return "root delete"
                if t.startswith("/") and "/*" in t:
                    if os.path.normpath(t.split("/*")[0]) in PROTECTED_SYSTEM_DIRS:
                        return "root delete"
                if norm in PROTECTED_SYSTEM_DIRS:
                    return "root delete"

    if cmd == "find":
        roots = [a for a in args if not a.startswith("-")]
        hit_protected = any(os.path.normpath(r) in PROTECTED_SYSTEM_DIRS for r in roots)
        if hit_protected and any(a == "-delete" or a == "-exec" and "rm" in args for a in args):
            return "root delete"

    if cmd in {"chmod", "chown", "chattr"}:
        recursive = any((a.startswith("-") and ("R" in a or "r" in a)) for a in args)
        protected = [
            a
            for a in args
            if not a.startswith("-") and os.path.normpath(a) in PROTECTED_SYSTEM_DIRS
        ]
        if recursive and protected:
            return "perm damage"

    joined = " ".join(args)
    for secret in (
        "/etc/sudoers",
        "/etc/passwd",
        "/etc/shadow",
        "authorized_keys",
        "/etc/sudoers.d",
    ):
        if secret in joined and (
            ">>" in segment
            or ">" in segment
            or cmd in {"tee", "sed", "echo", "cp", "mv", "install"}
        ):
            return "priv esc"

    return None


def check_forbidden(command: str) -> str | None:
    compact = re.sub(r"\s+", "", command)
    if compact.startswith(":(){") and ":|:" in compact and "};:" in compact:
        return "操作被安全策略阻止：资源耗尽风险"
    for segment in _SHELL_SPLIT.split(command):
        category = _analyse_segment(segment)
        if category:
            return "操作被安全策略阻止：" + BLOCK_REASONS.get(category, category)
    return None


def _truncate(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return f"{head}\n\n... [输出过长，已截断 {len(text) - limit} 字符] ...\n\n{tail}"


def run_command(
    ctx: ToolContext,
    command: str,
    cwd: str | None = None,
    timeout: int | None = None,
) -> ToolResult:
    """Execute a shell command in the workspace."""
    if ctx.config is not None and not getattr(ctx.config, "enable_shell", True):
        raise ToolError("shell 工具已被配置禁用 (enable_shell: false)")

    refusal = check_forbidden(command)
    if refusal:
        raise ToolError(refusal)

    workdir = Path(cwd).expanduser() if cwd else Path(ctx.workspace)
    if not workdir.is_absolute():
        workdir = Path(ctx.workspace) / workdir
    if not workdir.is_dir():
        raise ToolError(f"工作目录不存在: {workdir}")

    if not workdir.resolve().is_relative_to(Path(ctx.workspace).resolve()):
        raise ToolError("目录不在工作区内")
    if not ctx.request_permission("执行命令", f"{workdir}\n{command}"):
        raise ToolError("用户拒绝执行该命令")

    limit = int(timeout or (ctx.config.shell_timeout if ctx.config else 120))
    try:
        proc = run_process(
            command,
            shell=True,
            cwd=str(workdir),
            timeout=limit,
            cancel_event=ctx.cancel_event,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(f"命令超时 ({limit}s): {command}")
    except OSError as exc:
        raise ToolError(f"命令执行失败: {exc}") from exc

    parts: list[str] = []
    if proc.stdout.strip():
        parts.append(_truncate(proc.stdout.rstrip()))
    if proc.stderr.strip():
        parts.append("[stderr]\n" + _truncate(proc.stderr.rstrip()))
    parts.append(f"[退出码 {proc.returncode}]")
    body = "\n".join(parts)
    # 命令跑完了就不算工具错误：退出码非 0 是命令自己的结果（grep 无匹配、
    # 测试失败、管道返回 1 都常见），正文里已经写着 [退出码 N]。
    return ToolResult(body, exit_code=proc.returncode)


def build_shell_tools() -> list[Tool]:
    return [
        Tool(
            name="run_command",
            description=(
                "所有普通命令走本地拦截器。先读回执首标记 interceptor_success/error 和输出；模型中断后核对回执，勿盲目重跑。"
                "interceptor_error 只表示拦截器没把命令跑起来；命令跑完的退出码写在正文 [退出码 N]，非 0（grep 无匹配、测试失败等）是正常结果。"
                "仅传 command 时可用 @scan [目录] 统计文件、@check 编译 src 后跑 pytest，返回摘要。"
                "破坏性命令需要用户确认。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的命令"},
                    "cwd": {
                        "type": "string",
                        "description": "工作目录，默认项目根目录",
                    },
                    "timeout": {"type": "integer", "description": "超时秒数，默认 120"},
                },
                "required": ["command"],
            },
            handler=run_command,
            dangerous=True,
            aliases=["bash", "shell", "exec", "terminal"],
        )
    ]
