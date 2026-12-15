"""openmoon - a lightweight CLI AI agent with tool calling and MCP support."""

__version__ = "0.1.0"

from .agent import Agent, Session, TurnStats
from .config import Config, load_config
from .providers.openai_compat import ModelClient
from .tools.base import Tool, ToolContext, ToolRegistry, ToolResult

__all__ = [
    "__version__",
    "Agent",
    "Session",
    "TurnStats",
    "Config",
    "load_config",
    "ModelClient",
    "Tool",
    "ToolContext",
    "ToolRegistry",
    "ToolResult",
]
