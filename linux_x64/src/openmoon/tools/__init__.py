"""Tool implementations and registry."""

from .base import Tool, ToolContext, ToolError, ToolRegistry, ToolResult
from .deep_memory import build_deep_memory_tools
from .filesystem import build_fs_tools
from .memory import build_memory_tools
from .root import (
    build_root_tools,
    clear_sudo_password,
    load_sudo_credential,
    save_sudo_password,
    sudo_status,
    verify_sudo,
)
from .shell import build_shell_tools
from .web import build_web_tools

__all__ = [
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "ToolResult",
    "build_fs_tools",
    "build_deep_memory_tools",
    "build_memory_tools",
    "build_root_tools",
    "build_shell_tools",
    "build_web_tools",
    "build_default_registry",
    "save_sudo_password",
    "clear_sudo_password",
    "load_sudo_credential",
    "sudo_status",
    "verify_sudo",
]


def build_default_registry(config=None) -> ToolRegistry:
    """Assemble the built-in tool set, honouring config switches."""
    registry = ToolRegistry()
    registry.extend(build_fs_tools())
    registry.extend(build_memory_tools())
    registry.extend(build_deep_memory_tools())
    if config is None or getattr(config, "enable_shell", True):
        registry.extend(build_shell_tools())
    if config is None or getattr(config, "allow_root", True):
        registry.extend(build_root_tools())
    registry.extend(build_web_tools())
    return registry
