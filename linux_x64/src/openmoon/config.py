"""Configuration loading for openmoon.

Layout (everything lives inside the project by default):

    <project>/
    ├── config/
    │   ├── config.yaml        # 主配置（模型、工具、MCP…）
    │   ├── rules.md           # 底层规则 / 自定义 system prompt
    │   └── input_history      # 输入历史（prompt_toolkit）
    └── sessions/              # 会话记录

Resolution order for config values (later wins):
1. Built-in defaults
2. <project>/config/config.yaml
3. ~/.openmoon/config.yaml           (legacy global, kept for compatibility)
4. ./openmoon.yaml  (project-local, i.e. the CWD you run from)
5. Environment variables (OPENMOON_*)
6. CLI flags
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import yaml


def _find_project_root() -> Path:
    """Locate the project root that owns config/ and sessions/.

    Prefers OPENMOON_ROOT, then walks up from this file looking for a sibling
    ``config/`` directory, and finally falls back to the current directory.
    """
    env_root = os.environ.get("OPENMOON_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()

    # src/openmoon/config.py -> project root is three levels up.
    candidate = Path(__file__).resolve().parent.parent.parent
    if (candidate / "config").is_dir() or (candidate / "pyproject.toml").is_file():
        return candidate

    return Path.cwd()


PROJECT_ROOT = _find_project_root()

#: Where all settings live.
CONFIG_DIR = Path(os.environ.get("OPENMOON_CONFIG_DIR", PROJECT_ROOT / "config"))
#: Where conversation transcripts live.
SESSIONS_DIR = Path(os.environ.get("OPENMOON_SESSIONS_DIR", PROJECT_ROOT / "sessions"))
CONFIG_FILE = CONFIG_DIR / "config.yaml"
RULES_FILE = CONFIG_DIR / "rules.md"
INPUT_HISTORY_FILE = CONFIG_DIR / "input_history"

#: 聊天区（只给OpenMoon输出用的窗口）的落盘文件。
#: QuietHandler 往这儿追加OpenMoon的话，moon-say / moon-1 用 tail -f 展示。
CHAT_OUT_FILE = Path(
    os.environ.get("OPENMOON_CHAT_OUT", CONFIG_DIR.parent / "sessions" / "chat.out")
)

#: Legacy location, still read (but no longer written) for compatibility.
LEGACY_DIR = Path(os.environ.get("OPENMOON_HOME", Path.home() / ".openmoon"))
LEGACY_CONFIG = LEGACY_DIR / "config.yaml"

#: Older names for the main config, checked in the project root.
LOCAL_CONFIG_NAMES = ("openmoon.yaml", "openmoon.yml", ".openmoon.yaml")

#: Back-compat aliases (some modules import GLOBAL_CONFIG).
GLOBAL_CONFIG = CONFIG_FILE

# Config keys that may be overridden by an environment variable.
ENV_MAP = {
    "OPENMOON_MODEL": "model",
    "OPENMOON_BASE_URL": "base_url",
    "OPENMOON_API_KEY": "api_key",
    "OPENMOON_MAX_TOKENS": "max_tokens",
    "OPENMOON_TEMPERATURE": "temperature",
}


def ensure_dirs() -> None:
    """Create config/ and sessions/ if they do not exist yet."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


def load_rules() -> str:
    """Read the user-authored base rules (config/rules.md).

    Returns an empty string when the file is absent, so the agent simply uses
    its built-in prompt.
    """
    if not RULES_FILE.is_file():
        return ""
    try:
        return RULES_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@dataclass
class MCPServerConfig:
    """A single MCP server definition."""

    name: str
    transport: str = "stdio"  # "stdio" | "sse"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    enabled: bool = True
    # 工具过滤：include_tools 非空时只暴露白名单里的工具；
    # exclude_tools 在结果里剔除。用于压大工具集的 prompt 开销。
    include_tools: list[str] = field(default_factory=list)
    exclude_tools: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, name: str, data: dict[str, Any]) -> "MCPServerConfig":
        return cls(
            name=name,
            transport=data.get("transport", "stdio"),
            command=data.get("command"),
            args=list(data.get("args", [])),
            env={k: str(v) for k, v in (data.get("env") or {}).items()},
            url=data.get("url"),
            enabled=bool(data.get("enabled", True)),
            include_tools=[str(x) for x in (data.get("include_tools") or [])],
            exclude_tools=[str(x) for x in (data.get("exclude_tools") or [])],
        )


@dataclass
class Config:
    model: str = "gpt-4o-mini"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    max_tokens: int = 8192
    temperature: float = 0.0
    #: 人格文件（相对 config/ 的路径，或绝对路径）。
    persona_file: str | None = None
    agent_name: str = "OpenMoon"
    # Agent behaviour
    max_iterations: int = 100
    #: 连续多少轮「只调同一组工具、没有任何新进展」就掐断本轮。0 = 关闭。
    stall_limit: int = 0
    #: 续跑 nudge：小模型干一步就想收工。>0 时允许在「已动过工具但提前汇报」
    #: 的情况下补几条"继续"提示，最多这么多次。0 = 关闭（云端模型不需要）。
    goal_nudge: int = 0
    #: 自动记忆检索：问句里出现"记得/上次/说过"之类词时，先 BM25 翻一遍
    #: 历史对话，把命中片段塞进上下文。小模型不会自己想起来去翻。
    auto_memory_search: bool = False
    extra_memory_roots: list[str] = field(default_factory=list)
    auto_approve: bool = False
    # Context management: compress the transcript once it exceeds this many
    # estimated tokens.
    compress_threshold: int = 60_000
    keep_recent_messages: int = 8
    # Output style: collapse reply newlines into spaces (one-line replies).
    reply_single_line: bool = False
    # ---- 每轮持久化自省 ----
    #: 轮末自动问模型「重启会不会忘」，让它把该留的信息写进长期记忆。
    #: 关掉就退回「只在模型主动调 remember 时才记」。
    persist_reflect: bool = False
    profile_enabled: bool = False
    # Tools
    enable_shell: bool = True
    shell_timeout: int = 120
    #: 模型调用撞限流/上游忙时的退避重试：最多重试次数与首次等待秒数。
    #: 中转的上游池饱和时，429 意味着"等一等"而不是"放弃这一轮"。
    max_call_retries: int = 4
    retry_base_delay: float = 3.0
    workspace: str = field(default_factory=lambda: os.getcwd())
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)

    # ---- Elevated access ----
    #: Allow the `run_sudo` tool to execute commands as root.
    allow_root: bool = False
    #: Default timeout for root commands (seconds).
    root_timeout: int = 300
    #: Explicit path to the sudo password file (default config/sudo_pass).
    sudo_pass_file: str | None = None
    #: Which action requires confirmation for root commands:
    #: "always" | "first" | "never"
    root_confirm: str = "always"

    # ---- Full-disk access ----
    #: When true, filesystem tools may read/write anywhere on the machine
    #: instead of being kept inside the workspace.
    unrestricted_paths: bool = False
    #: Keep a confirmation prompt for known-sensitive locations (SSH keys,
    #: credentials, other users' homes, /etc/shadow, ...). Set false to remove
    #: even that guard.
    guard_sensitive_paths: bool = True
    #: Extra path prefixes that always require confirmation.
    sensitive_paths: list[str] = field(default_factory=list)


    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:  # pragma: no cover - surface to user
        raise SystemExit(f"配置文件解析失败 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"配置文件格式错误 {path}: 顶层必须是映射")
    return data


def load_config(cli_overrides: dict[str, Any] | None = None) -> Config:
    """Load configuration from all sources."""
    merged: dict[str, Any] = {}

    # 1. Project config/ directory (the primary location).
    merged = _deep_merge(merged, _load_yaml(CONFIG_FILE))

    # 2. Legacy ~/.openmoon/config.yaml, so existing setups keep working.
    if LEGACY_CONFIG.is_file() and LEGACY_CONFIG != CONFIG_FILE:
        legacy = _load_yaml(LEGACY_CONFIG)
        if legacy:
            # Project config wins over legacy: merge legacy in first.
            merged = _deep_merge(legacy, merged)

    # 3. openmoon.yaml in the current working directory.
    for name in LOCAL_CONFIG_NAMES:
        candidate = Path.cwd() / name
        if candidate.is_file():
            merged = _deep_merge(merged, _load_yaml(candidate))
            break

    for env_key, cfg_key in ENV_MAP.items():
        if env_key in os.environ:
            merged[cfg_key] = os.environ[env_key]

    if cli_overrides:
        merged = _deep_merge(
            merged, {k: v for k, v in cli_overrides.items() if v is not None}
        )

    known = {f for f in Config.__dataclass_fields__}
    kwargs: dict[str, Any] = {}
    for k, v in merged.items():
        if k in known:
            kwargs[k] = v

    # Coerce numeric env values (they arrive as strings).
    for k in (
        "max_tokens",
        "max_iterations",
        "compress_threshold",
        "keep_recent_messages",
        "shell_timeout",
        "stall_limit",
        "goal_nudge",
    ):
        if k in kwargs and isinstance(kwargs[k], str):
            try:
                kwargs[k] = int(kwargs[k])
            except ValueError:
                pass
    if "temperature" in kwargs and isinstance(kwargs["temperature"], str):
        try:
            kwargs["temperature"] = float(kwargs["temperature"])
        except ValueError:
            pass

    raw_servers = merged.get("mcp_servers") or {}
    servers: list[MCPServerConfig] = []
    if isinstance(raw_servers, dict):
        for name, data in raw_servers.items():
            if isinstance(data, dict):
                servers.append(MCPServerConfig.from_dict(name, data))
    elif isinstance(raw_servers, list):
        for data in raw_servers:
            if isinstance(data, dict) and data.get("name"):
                servers.append(MCPServerConfig.from_dict(data["name"], data))
    kwargs["mcp_servers"] = servers

    cfg = Config(**kwargs)
    for key in (
        "max_tokens",
        "max_iterations",
        "compress_threshold",
        "keep_recent_messages",
        "shell_timeout",
        "max_call_retries",
        "stall_limit",
        "goal_nudge",
    ):
        value = getattr(cfg, key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"配置 {key} 必须是整数")
    if cfg.keep_recent_messages < 1 or cfg.shell_timeout < 1:
        raise ValueError("keep_recent_messages 和 shell_timeout 必须大于 0")
    if cfg.max_tokens < 0 or cfg.compress_threshold < 0 or cfg.max_call_retries < 0:
        raise ValueError("token 限制、压缩阈值和重试次数不能为负数")
    for key in (
        "auto_approve",
        "persist_reflect",
        "enable_shell",
        "allow_root",
        "unrestricted_paths",
        "guard_sensitive_paths",
        "auto_memory_search",
    ):
        if not isinstance(getattr(cfg, key), bool):
            raise ValueError(f"配置 {key} 必须是布尔值 true/false")

    return cfg


def write_default_config(path: Path | None = None, *, force: bool = False) -> Path:
    """Write a commented starter config file."""
    target = path or GLOBAL_CONFIG
    if target.exists() and not force:
        raise FileExistsError(str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(DEFAULT_CONFIG_TEMPLATE, encoding="utf-8")
    return target


DEFAULT_CONFIG_TEMPLATE = """\
# openmoon 配置文件
# 位置: ~/.openmoon/config.yaml  (或项目根目录的 openmoon.yaml)

# ---- 模型接入 (OpenAI 兼容接口) ----
model: gpt-4o-mini
base_url: https://api.openai.com/v1
api_key: ""            # 建议改用环境变量 OPENMOON_API_KEY
max_tokens: 8192
temperature: 0.0

# ---- Agent 行为 ----
max_iterations: 100     # 单轮任务最多迭代次数
auto_approve: false     # true = 不再询问即执行写文件/命令

# ---- 上下文管理 ----
compress_threshold: 60000   # 估算 token 超过此值触发压缩
keep_recent_messages: 8     # 压缩时原样保留的最近消息数

# ---- 每轮持久化自省 ----
# true = 每轮结束后自动问一次「重启会不会忘」，把该留的信息写进长期记忆。
# 关掉就退回「只在模型主动调 remember 时才记」。
persist_reflect: false

# ---- 工具 ----
enable_shell: true
shell_timeout: 120
# workspace: /path/to/dir   # 默认为启动时的工作目录

# ---- MCP 服务器 ----
# mcp_servers:
#   filesystem:
#     transport: stdio
#     command: npx
#     args: ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
#   remote:
#     transport: sse
#     url: http://localhost:3001/sse
"""


# Common provider presets, used by `openmoon --preset <name>`.
PRESETS: dict[str, dict[str, Any]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "moonshot": {"base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-plus",
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
    },
    "ollama": {"base_url": "http://localhost:11434/v1", "model": "qwen2.5:7b"},
    "lmstudio": {"base_url": "http://localhost:1234/v1", "model": "local-model"},
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
    },
}
