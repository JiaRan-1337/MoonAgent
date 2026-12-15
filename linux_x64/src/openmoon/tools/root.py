"""Elevated (root) command execution and the sudo credential store.

Design notes
------------
The user explicitly asked for a persistent, file-based sudo password so the
model can run privileged commands unattended. That is inherently the weakest
link in the chain, so this module keeps the consequences visible rather than
hidden:

* The password lives in ``config/sudo_pass`` with ``chmod 600`` and a warning
  banner written into the file itself.
* The password is **never** placed on the command line (where it would show up
  in ``ps``). It is piped to ``sudo -S`` over stdin.
* Every use is reported back to the caller as a tool result, so the transcript
  records exactly which commands ran as root.
* A ``OPENMOON_SUDO_PASS`` environment variable is supported as a way to avoid
  the file entirely.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .base import Tool, ToolContext, ToolError, ToolResult
from ..process import run_process
from ..storage import atomic_write_text

MAX_OUTPUT = 60_000

#: Patterns that are refused even with root, because they are destructive in a
#: way that corrupts the machine and cannot be undone by re-running something.
REFUSED_EVEN_AS_ROOT = (
    "rm -rf /",
    "rm -rf /*",
    "rm -rf --no-preserve-root /",
    "mkfs",
    ":(){:|:&};:",
    "dd if=/dev/zero of=/dev/sd",
    "dd if=/dev/zero of=/dev/nvme",
    "dd if=/dev/zero of=/dev/vd",
    "> /dev/sda",
    "> /dev/nvme",
)

SUDO_PASS_ENV = "OPENMOON_SUDO_PASS"


def sudo_pass_file(config=None) -> Path:
    """Location of the persisted sudo password."""
    from ..config import CONFIG_DIR

    explicit = getattr(config, "sudo_pass_file", None) if config else None
    return Path(explicit).expanduser() if explicit else CONFIG_DIR / "sudo_pass"


@dataclass
class SudoCredential:
    password: str
    source: str  # "env" | "file"


def load_sudo_credential(config=None) -> SudoCredential | None:
    """Read the sudo password from the environment or the config file."""
    env_value = os.environ.get(SUDO_PASS_ENV)
    if env_value:
        return SudoCredential(env_value, "env")

    path = sudo_pass_file(config)
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None

    # Strip the warning banner: only the last non-comment, non-blank line is
    # treated as the password.
    candidates = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not candidates:
        return None
    return SudoCredential(candidates[-1], "file")


def save_sudo_password(password: str, config=None) -> Path:
    """Persist the sudo password with restrictive permissions."""
    path = sudo_pass_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    banner = (
        "# openmoon sudo 密码\n"
        "#\n"
        "# ⚠ 警告：本文件以明文保存你的 sudo 密码。\n"
        "#   任何能读到本文件的进程或用户，等同于获得这台机器的 root 权限。\n"
        "#   请确保权限为 600，且不要把本文件提交进任何仓库。\n"
        "#\n"
        "# 如果需要更安全的做法：删除本文件，改用环境变量\n"
        "#   export OPENMOON_SUDO_PASS='...'\n"
        "# 这样密码只存在于当前 shell 的进程内存中。\n"
        "#\n"
        "# 最后一行是实际密码：\n"
    )
    atomic_write_text(path, banner + password + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def clear_sudo_password(config=None) -> bool:
    path = sudo_pass_file(config)
    if path.is_file():
        # Overwrite before unlinking so the secret does not linger on disk.
        try:
            path.write_text("\0" * 64, encoding="utf-8")
        except OSError:
            pass
        path.unlink()
        return True
    return False


def sudo_status(config=None) -> dict:
    """Report how (and whether) root access is currently configured."""
    cred = load_sudo_credential(config)
    path = sudo_pass_file(config)
    info = {
        "available": cred is not None,
        "source": cred.source if cred else None,
        "file": str(path),
        "file_exists": path.is_file(),
        "file_mode": None,
        "warn_insecure": False,
    }
    if path.is_file():
        try:
            mode = path.stat().st_mode & 0o777
            info["file_mode"] = oct(mode)
            info["warn_insecure"] = mode & 0o077 != 0
        except OSError:
            pass
    return info


def _verify_with_sudo(cred: SudoCredential, timeout: int = 15) -> bool:
    """`sudo -S -v` validates and caches the credential without running anything."""
    try:
        proc = subprocess.run(
            ["sudo", "-S", "-p", "", "-v"],
            input=cred.password + "\n",
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _truncate(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return f"{head}\n\n... [输出过长，已截断 {len(text) - limit} 字符] ...\n\n{tail}"


def run_sudo(
    ctx: ToolContext,
    command: str,
    cwd: str | None = None,
    timeout: int | None = None,
    reason: str = "",
) -> ToolResult:
    """Run a command as root via sudo.

    The password is delivered on stdin, never as a command-line argument.
    """
    config = ctx.config
    if config is not None and not getattr(config, "allow_root", True):
        raise ToolError(
            "root 执行已被配置禁用 (allow_root: false)。"
            "如需开启，在 config/config.yaml 中设置 allow_root: true"
        )

    # Absolute prohibitions — enforced identically to plain run_command, and
    # never relaxed by the presence of root privileges.
    from .shell import check_forbidden

    refusal = check_forbidden(command)
    if refusal:
        raise ToolError(refusal)

    supplied = getattr(ctx, "root_password", "")
    if getattr(ctx, "execution_permission", "ask") == "root" and not supplied:
        raise ToolError("root 模式必须在确认窗口输入密码")
    cred = SudoCredential(supplied, "本次输入") if supplied else load_sudo_credential(config)
    if cred is None:
        raise ToolError(
            "没有可用的 sudo 密码。请任选一种方式提供：\n"
            "  1. 在会话中运行 /sudo set   （写入 config/sudo_pass，明文保存）\n"
            "  2. export OPENMOON_SUDO_PASS='...'  （只存内存，更安全）"
        )

    # Explicit confirmation: root commands are never silently executed.
    detail = f"以 root 身份执行:\n  {command}"
    if reason:
        detail += f"\n\n模型给出的理由: {reason}"
    detail += f"\n\n密码来源: {cred.source}"
    confirm = getattr(ctx, "ask_permission", None)
    if confirm is None or not confirm("以 root 执行命令", detail):
        raise ToolError("用户拒绝以 root 执行该命令")

    workdir = Path(cwd).expanduser() if cwd else Path(ctx.workspace)
    if not workdir.is_absolute():
        workdir = Path(ctx.workspace) / workdir
    if not workdir.is_dir():
        raise ToolError(f"工作目录不存在: {workdir}")

    limit = int(timeout or (config.root_timeout if config else 300))
    argv = ["sudo", "-S", "-p", "", "bash", "-c", command]

    try:
        proc = run_process(
            argv,
            input=cred.password + "\n",
            shell=False,
            cwd=str(workdir),
            timeout=limit,
            cancel_event=ctx.cancel_event,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(f"root 命令超时 ({limit}s): {command}")
    except OSError as exc:
        raise ToolError(f"无法执行 sudo: {exc}") from exc

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""

    # A failed credential shows up as a sudo auth error on stderr.
    if proc.returncode != 0 and (
        "incorrect password" in stderr.lower()
        or "sorry, try again" in stderr.lower()
        or "no password was provided" in stderr.lower()
    ):
        raise ToolError(
            "sudo 认证失败：密码可能不正确。\n"
            "请用 /sudo set 重新设置，或检查环境变量 OPENMOON_SUDO_PASS。"
        )

    parts: list[str] = []
    if stdout.strip():
        parts.append(_truncate(stdout.rstrip()))
    if stderr.strip():
        parts.append("[stderr]\n" + _truncate(stderr.rstrip()))
    parts.append(f"[退出码 {proc.returncode}]")
    parts.append("[以 root 执行]")
    return ToolResult("\n".join(parts), exit_code=proc.returncode)


def verify_sudo(config=None) -> ToolResult:
    """Check the stored credential without running a real command."""
    cred = load_sudo_credential(config)
    if cred is None:
        raise ToolError("没有可用的 sudo 密码（未设置文件，也没有 OPENMOON_SUDO_PASS）")
    ok = _verify_with_sudo(cred)
    if ok:
        return ToolResult(f"sudo 凭据有效（来源: {cred.source}）")
    return ToolResult(f"sudo 凭据无效或已过期（来源: {cred.source}）", is_error=True)


def build_root_tools() -> list[Tool]:
    return [
        Tool(
            name="run_sudo",
            description=(
                "以 root 身份执行 shell 命令（通过 sudo）。"
                "适用于需要提权的操作：系统服务管理、包安装、修改 /etc 配置、"
                "挂载、查看受保护文件等。\n"
                "普通命令请用 run_command；只有确实需要 root 时才用本工具。\n"
                "每次调用都需要用户确认，并会在对话中记录。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "要以 root 执行的命令",
                    },
                    "reason": {
                        "type": "string",
                        "description": "为什么需要 root（会展示给用户确认）",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "工作目录，默认项目根目录",
                    },
                    "timeout": {"type": "integer", "description": "超时秒数，默认 300"},
                },
                "required": ["command"],
            },
            handler=run_sudo,
            dangerous=True,
            aliases=["sudo", "root", "run_as_root"],
        ),
        Tool(
            name="check_sudo",
            description=(
                "检查当前 sudo 凭据是否可用（不执行任何真实操作）。"
                "在执行重要 root 操作前可用它先确认密码有效性。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda ctx: verify_sudo(ctx.config),
            aliases=["sudo_check", "verify_sudo"],
        ),
    ]
