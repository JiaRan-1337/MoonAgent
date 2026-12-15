from .base import ToolRegistry
from .deep_memory import build_deep_memory_tools
from .filesystem import build_fs_tools
from .memory import build_memory_tools
from .shell import build_shell_tools
from .web import build_web_tools


def build_default_registry(config):
    registry = ToolRegistry()
    registry.extend(build_fs_tools())
    registry.extend(build_memory_tools())
    registry.extend(build_deep_memory_tools())
    registry.extend(build_web_tools())
    if config.enable_shell:
        registry.extend(build_shell_tools())
    return registry
