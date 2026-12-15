from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = (
    Path(
        os.environ.get("OPENMOON_HOME")
        or (
            Path(os.environ.get("LOCALAPPDATA") or Path.home())
            / ("OpenMoon" if os.name == "nt" else ".openmoon")
        )
    )
    .expanduser()
    .resolve()
)
CONFIG_DIR = PROJECT_ROOT / "config"
SESSIONS_DIR = PROJECT_ROOT / "sessions"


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
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)
    agent_name: str = "OpenMoon"
    model: str = ""
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    max_tokens: int = 8192
    temperature: float = 0.0
    max_iterations: int = 100
    stall_limit: int = 0
    goal_nudge: int = 0
    auto_memory_search: bool = False
    auto_approve: bool = False
    compress_threshold: int = 60_000
    keep_recent_messages: int = 8
    reply_single_line: bool = False
    enable_shell: bool = False
    shell_timeout: int = 120
    max_call_retries: int = 4
    retry_base_delay: float = 3.0
    workspace: str = field(default_factory=lambda: os.getcwd())

    unrestricted_paths: bool = False
    guard_sensitive_paths: bool = True
    sensitive_paths: list[str] = field(default_factory=list)


def load_config():
    path = CONFIG_DIR / "mcp.json"
    servers = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return Config(
        mcp_servers=[MCPServerConfig.from_dict(k, v) for k, v in servers.items()],
        model=os.getenv("OPENMOON_MODEL", "").strip(),
        base_url=os.getenv("OPENMOON_BASE_URL", "").strip(),
        api_key=os.getenv("OPENMOON_API_KEY", "").strip(),
    )
