"""Filesystem tools: read, write, edit, glob, grep, ls."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

from .base import Tool, ToolContext, ToolError, ToolResult
from ..storage import atomic_write_text, store_lock

MAX_READ_BYTES = 400_000
MAX_GREP_RESULTS = 200
IGNORED_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "target",
    ".idea",
    ".vscode",
    ".next",
    ".turbo",
}


#: Locations that are sensitive enough to warrant a confirmation prompt even
#: when unrestricted path access is enabled. Used only when
#: ``config.guard_sensitive_paths`` is true.
SENSITIVE_PATH_PATTERNS = (
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/sudoers",
    "/etc/ssh/ssh_host_",
    "/root/",
    "/proc/kcore",
    "/dev/mem",
    "/dev/kmem",
)

SENSITIVE_HOME_ENTRIES = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".docker/config.json",
    ".netrc",
    ".git-credentials",
    ".bash_history",
    ".zsh_history",
    ".config/sudo_pass",
    ".config/gh",
    ".mozilla",
    ".config/google-chrome",
    ".config/chromium",
    ".password-store",
    ".openmoon/sudo_pass",
)


def _config_flag(ctx: ToolContext, name: str, default: bool) -> bool:
    if ctx.config is None:
        return default
    return bool(getattr(ctx.config, name, default))


def _is_sensitive(target: Path, ctx: ToolContext) -> str | None:
    """Return a short reason if this path is sensitive, else None."""
    if not _config_flag(ctx, "guard_sensitive_paths", True):
        return None

    resolved = str(target)
    for pattern in SENSITIVE_PATH_PATTERNS:
        if resolved.startswith(pattern) or resolved == pattern.rstrip("/"):
            return f"系统敏感位置 {pattern}"

    # Our own sudo password file, wherever the project lives.
    try:
        from ..config import CONFIG_DIR

        if target == CONFIG_DIR / "sudo_pass":
            return "本 agent 的 sudo 密码文件"
    except Exception:  # noqa: BLE001 - never fail a read over this check
        pass

    home = Path.home()
    try:
        rel = target.relative_to(home)
    except ValueError:
        rel = None
    if rel is not None:
        rel_str = str(rel)
        for entry in SENSITIVE_HOME_ENTRIES:
            if rel_str == entry or rel_str.startswith(entry + "/"):
                return f"用户私密数据 ~/{entry}"

    # Other users' home directories.
    parts = target.parts
    if len(parts) > 2 and parts[1] == "home" and parts[2] != home.name:
        return f"其他用户的家目录 /home/{parts[2]}"

    for extra in getattr(ctx.config, "sensitive_paths", None) or []:
        if str(target).startswith(str(Path(extra).expanduser())):
            return f"配置中标记的敏感路径 {extra}"
    return None


def _resolve(ctx: ToolContext, path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(ctx.workspace) / p
    try:
        return p.resolve()
    except OSError as exc:
        raise ToolError(f"无法解析路径 {path}: {exc}") from exc


def _outside_workspace(ctx: ToolContext, target: Path) -> bool:
    try:
        target.relative_to(Path(ctx.workspace).resolve())
        return False
    except ValueError:
        return True


def _guard(
    ctx: ToolContext,
    target: Path,
    action: str,
    *,
    dangerous: bool,
    write: bool = False,
) -> None:
    """Enforce path policy, then ask for confirmation when warranted.

    Policy:
    * Inside the workspace: writes/edits follow the normal confirmation flow.
    * Outside the workspace: allowed when ``unrestricted_paths`` is true,
      otherwise refused with an actionable message.
    * Sensitive locations always ask (unless ``guard_sensitive_paths`` is off).
    """
    unrestricted = _config_flag(ctx, "unrestricted_paths", False)

    if _outside_workspace(ctx, target) and not unrestricted:
        raise ToolError(
            f"路径在工作目录之外: {target}\n"
            "  当前只允许操作工作目录内的文件。\n"
            "  如需访问整台电脑，请任选一种方式开启全盘访问：\n"
            "    1. 会话中运行 /access on\n"
            "    2. 在 config/config.yaml 中设置 unrestricted_paths: true\n"
            "    3. 启动时加 --unrestricted"
        )

    needs_confirm = dangerous
    reason = _is_sensitive(target, ctx)
    if reason:
        needs_confirm = True

    if needs_confirm:
        detail = f"{action}: {target}"
        if reason:
            detail += f"\n\n⚠ 这是敏感位置：{reason}"
        if not ctx.request_permission(action, detail):
            raise ToolError(f"用户拒绝了对 {target} 的{action}操作")


# --------------------------------------------------------------------------
# read_file
# --------------------------------------------------------------------------


def read_file(
    ctx: ToolContext,
    path: str,
    offset: int = 1,
    limit: int | None = None,
    symbol: str | None = None,
) -> ToolResult:
    """Read a text file with 1-based line numbering."""
    target = _resolve(ctx, path)
    _guard(ctx, target, "读取文件", dangerous=False)
    if not target.exists():
        raise ToolError(f"文件不存在: {target}")
    if target.is_dir():
        raise ToolError(f"{target} 是目录，请使用 list_dir")
    import stat

    if not stat.S_ISREG(target.stat().st_mode):
        raise ToolError("只支持读取普通文件")
    if symbol:
        from ..code_view import select
        if target.suffix not in ('.py','.pyi') or target.stat().st_size>2_000_000:
            raise ToolError('符号索引只支持 2MB 以内的 Python 文件')
        try:
            source=target.read_text(encoding='utf8')
            selected=select(source,symbol)
        except (OSError,ValueError,SyntaxError,RecursionError) as e:
            raise ToolError(f'索引失败：{e}') from e
        if isinstance(selected,str): return ToolResult(selected)
        a,b=selected
        if b-a>=5000: raise ToolError(f'符号过长，请分段读取 {a}-{b}')
        body='\n'.join(f'{n}\t{v}' for n,v in enumerate(source.split('\n')[a-1:b],a))
        if len(body)>MAX_READ_BYTES: raise ToolError(f'请分段读取 {a}-{b}')
        return ToolResult(f'{target} (显示 {a}-{b})\n'+body)
    start = max(1, int(offset))
    count = min(5000, max(1, int(limit))) if limit is not None else 5000
    lines, used, more = [], 0, False
    try:
        with target.open(encoding="utf-8", errors="replace") as stream:
            for n, line in enumerate(stream, 1):
                if n < start:
                    continue
                if len(lines) >= count or used >= MAX_READ_BYTES:
                    more = True
                    break
                line = line.rstrip("\n\r")
                if len(line) > MAX_READ_BYTES:
                    line = line[:MAX_READ_BYTES] + " [单行过长，已截断]"
                lines.append(f"{n}\t{line}")
                used += len(line)
    except OSError as exc:
        raise ToolError(f"读取失败: {exc}") from exc
    suffix = f"\n[还有内容，请从 offset={start + len(lines)} 继续读取]" if more else ""
    return ToolResult(
        f"{target} (显示 {start}-{start + len(lines) - 1})\n"
        + "\n".join(lines)
        + suffix
    )


def write_file(ctx: ToolContext, path: str, content: str) -> ToolResult:
    """Create or overwrite a file."""
    target = _resolve(ctx, path)
    exists = target.exists()
    action = "覆盖" if exists else "创建"
    _guard(ctx, target, f"{action}文件", dangerous=True, write=True)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            target,
            content,
            mode=(target.stat().st_mode & 0o777) if target.exists() else 0o600,
        )
    except OSError as exc:
        raise ToolError(f"写入失败: {exc}") from exc
    nlines = content.count("\n") + (0 if content.endswith("\n") else 1)
    verb = "已覆盖" if exists else "已创建"
    return ToolResult(f"{verb} {target} ({len(content)} 字符, {nlines} 行)")


def edit_file(
    ctx: ToolContext,
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> ToolResult:
    """Exact string replacement inside a file."""
    target = _resolve(ctx, path)
    if not target.is_file():
        raise ToolError(f"文件不存在: {target}")
    _guard(ctx, target, "修改文件", dangerous=True, write=True)
    if not old_string:
        raise ToolError("old_string 不允许为空")
    text = target.read_text(encoding="utf-8", errors="strict")
    original_stat = target.stat()
    count = text.count(old_string)
    if count == 0:
        raise ToolError("未找到要替换的文本 (old_string)，请先 read_file 确认原文")
    if count > 1 and not replace_all:
        raise ToolError(
            f"old_string 在文件中出现 {count} 次，不唯一。"
            "请提供更多上下文使其唯一，或设置 replace_all=true"
        )
    updated = (
        text.replace(old_string, new_string)
        if replace_all
        else text.replace(old_string, new_string, 1)
    )
    with store_lock(target):
        if target.read_text(encoding="utf-8") != text:
            raise ToolError("文件在读取后被修改，请重新读取再编辑")
        atomic_write_text(target, updated, mode=original_stat.st_mode & 0o777)
    return ToolResult(f"已修改 {target} (替换 {count if replace_all else 1} 处)")


def list_dir(ctx: ToolContext, path: str = ".", depth: int = 1) -> ToolResult:
    """List directory entries as a tree."""
    target = _resolve(ctx, path)
    _guard(ctx, target, "列出目录", dangerous=False)
    if not target.exists():
        raise ToolError(f"目录不存在: {target}")
    if not target.is_dir():
        raise ToolError(f"{target} 不是目录")
    max_depth = max(1, min(int(depth), 4))
    lines: list[str] = []
    count = 0
    limit = 500

    def walk(d: Path, prefix: str, level: int) -> None:
        nonlocal count
        if level > max_depth or count >= limit:
            return
        try:
            entries = sorted(d.iterdir(), key=lambda e: (e.is_file(), e.name.lower()))
        except OSError:
            return
        for entry in entries:
            if count >= limit:
                lines.append(f"{prefix}... (截断)")
                return
            if entry.name in IGNORED_DIRS:
                continue
            if entry.is_dir():
                lines.append(f"{prefix}{entry.name}/")
                count += 1
                walk(entry, prefix + "  ", level + 1)
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                lines.append(f"{prefix}{entry.name}  ({_human(size)})")
                count += 1

    lines.append(f"{target}/")
    walk(target, "  ", 1)
    return ToolResult("\n".join(lines) if lines else f"{target}/ (空)")


def glob_files(ctx: ToolContext, pattern: str, path: str = ".") -> ToolResult:
    """Find files by glob pattern."""
    root = _resolve(ctx, path)
    _guard(ctx, root, "查找文件", dangerous=False)
    if not root.is_dir():
        raise ToolError(f"目录不存在: {root}")
    matches: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
        for fn in filenames:
            full = Path(dirpath) / fn
            rel = full.relative_to(root)
            if fnmatch.fnmatch(fn, pattern) or fnmatch.fnmatch(str(rel), pattern):
                matches.append(str(rel))
                if len(matches) >= 300:
                    break
        if len(matches) >= 300:
            break
    if not matches:
        return ToolResult(f"未找到匹配 {pattern} 的文件 (在 {root})")
    matches.sort()
    return ToolResult(f"在 {root} 找到 {len(matches)} 个匹配:\n" + "\n".join(matches))


def grep_search(
    ctx: ToolContext,
    pattern: str,
    path: str = ".",
    glob: str | None = None,
    ignore_case: bool = False,
    context_lines: int = 0,
) -> ToolResult:
    """Regex search across files."""
    root = _resolve(ctx, path)
    _guard(ctx, root, "搜索文件内容", dangerous=False)
    if not root.exists():
        raise ToolError(f"路径不存在: {root}")
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        raise ToolError(f"正则表达式无效: {exc}") from exc

    files: list[Path] = []
    if root.is_file():
        files = [root]
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
            for fn in filenames:
                if glob and not fnmatch.fnmatch(fn, glob):
                    continue
                files.append(Path(dirpath) / fn)

    results: list[str] = []
    hits = 0
    for f in files:
        if ctx.cancel_event is not None and ctx.cancel_event.is_set():
            raise ToolError("搜索已取消")
        resolved = f.resolve()
        if _outside_workspace(ctx, resolved) and not _config_flag(
            ctx, "unrestricted_paths", False
        ):
            continue
        if _is_sensitive(resolved, ctx):
            continue  # Sensitive files require an explicit read_file confirmation.
        try:
            if not resolved.is_file() or f.stat().st_size > 2_000_000:
                continue
            text = f.read_text(encoding="utf-8", errors="ignore")
        except (OSError, ValueError):
            continue
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if rx.search(line):
                hits += 1
                rel = f.relative_to(root) if root.is_dir() else f.name
                if context_lines:
                    lo = max(0, i - context_lines)
                    hi = min(len(lines), i + context_lines + 1)
                    block = [
                        f"{j + 1}{'-' if j == i else ':'}\t{lines[j]}"
                        for j in range(lo, hi)
                    ]
                    results.append(f"{rel}:\n" + "\n".join(block))
                else:
                    results.append(f"{rel}:{i + 1}:\t{line}")
                if hits >= MAX_GREP_RESULTS:
                    results.append(f"... 结果截断于 {MAX_GREP_RESULTS} 条")
                    return ToolResult("\n".join(results))
    if not results:
        return ToolResult(f"未找到匹配 /{pattern}/ 的内容")
    return ToolResult("\n".join(results))


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f}TB"


def build_fs_tools() -> list[Tool]:
    return [
        Tool(
            name="read_file",
            description=(
                "读取文本文件内容，返回带行号的结果。"
                "支持 offset/limit 分页读取大文件。修改文件前应先用本工具查看原文。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径（相对或绝对）"},
                    "symbol": {"type":"string","description":"Python 优先传函数、类或类.方法名；* 查看符号索引。替代分页。"},
                    "offset": {
                        "type": "integer",
                        "description": "起始行号，从 1 开始，默认 1",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "读取的最大行数，默认读到结尾",
                    },
                },
                "required": ["path"],
            },
            handler=read_file,
            aliases=["read", "cat", "view_file"],
        ),
        Tool(
            name="write_file",
            description=(
                "创建新文件或整体覆盖已有文件。若只需修改少量内容，优先用 edit_file。"
                "写入为危险操作，可能需要用户确认。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"},
                    "content": {"type": "string", "description": "要写入的完整内容"},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
            dangerous=True,
            aliases=["write", "create_file"],
        ),
        Tool(
            name="edit_file",
            description=(
                "在文件中做精确字符串替换。old_string 必须在文件中唯一（除非 replace_all=true），"
                "且应与原文完全一致（含缩进）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"},
                    "old_string": {"type": "string", "description": "要被替换的原文"},
                    "new_string": {"type": "string", "description": "替换后的新内容"},
                    "replace_all": {
                        "type": "boolean",
                        "description": "是否替换所有匹配项，默认 false",
                    },
                },
                "required": ["path", "old_string", "new_string"],
            },
            handler=edit_file,
            dangerous=True,
            aliases=["edit", "replace"],
        ),
        Tool(
            name="list_dir",
            description="以树状列出目录内容，用于了解项目结构。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "目录路径，默认当前目录"},
                    "depth": {"type": "integer", "description": "递归深度 1-4，默认 1"},
                },
                "required": [],
            },
            handler=list_dir,
            aliases=["ls", "list_directory", "tree"],
        ),
        Tool(
            name="glob_files",
            description="按通配符查找文件，例如 **/*.py、src/**/*.ts。",
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "glob 模式，如 *.py"},
                    "path": {
                        "type": "string",
                        "description": "搜索根目录，默认当前目录",
                    },
                },
                "required": ["pattern"],
            },
            handler=glob_files,
            aliases=["glob", "find_files"],
        ),
        Tool(
            name="grep_search",
            description="在文件内容中做正则搜索，返回匹配行（含文件名与行号）。",
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "正则表达式"},
                    "path": {"type": "string", "description": "搜索路径，默认当前目录"},
                    "glob": {"type": "string", "description": "文件名过滤，如 *.py"},
                    "ignore_case": {"type": "boolean", "description": "是否忽略大小写"},
                    "context_lines": {
                        "type": "integer",
                        "description": "显示上下文字行数",
                    },
                },
                "required": ["pattern"],
            },
            handler=grep_search,
            aliases=["grep", "search_content", "ripgrep"],
        ),
    ]
