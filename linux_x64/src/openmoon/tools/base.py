"""Tool base classes and registry."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable


class ToolError(Exception):
    """Raised by a tool when it cannot complete its work."""


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    #: 进程退出码（只有真正跑过命令的工具有）。非 0 只是命令自己的退出状态，
    #: 不是工具/拦截器出错——grep 没匹配、管道返回 1 都属正常。
    exit_code: int | None = None

    def to_message_content(self) -> str:
        return self.content


@dataclass
class ToolContext:
    """Runtime state handed to every tool invocation."""

    workspace: str
    config: Any = None
    ask_permission: Callable[[str, str], bool] | None = None
    approve_all: bool = False
    session: Any = None
    cancel_event: Any = None

    def request_permission(self, action: str, detail: str) -> bool:
        if self.approve_all:
            return True
        if self.ask_permission is None:
            return False
        return bool(self.ask_permission(action, detail))


@dataclass
class Tool:
    """A callable capability exposed to the model."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    dangerous: bool = False
    aliases: list[str] = field(default_factory=list)

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def run(self, ctx: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        try:
            from jsonschema import Draft202012Validator

            if not isinstance(arguments, dict):
                return ToolResult("工具参数必须是 JSON 对象", is_error=True)
            errors = sorted(
                Draft202012Validator(self.parameters).iter_errors(arguments),
                key=lambda e: str(list(e.path)),
            )
            if errors:
                return ToolResult("参数校验失败: " + errors[0].message, is_error=True)
            if (
                self.dangerous
                and self.name
                not in {"run_command", "run_sudo", "write_file", "edit_file"}
                and not ctx.request_permission("执行危险工具", self.name)
            ):
                return ToolResult("用户未批准工具调用", is_error=True)
            result = self.handler(ctx, **arguments)
        except ToolError as exc:
            return ToolResult(str(exc), is_error=True)
        except TypeError as exc:
            return ToolResult(f"参数错误: {exc}", is_error=True)
        except Exception as exc:  # noqa: BLE001 - tools must never crash the loop
            return ToolResult(f"{type(exc).__name__}: {exc}", is_error=True)
        if isinstance(result, ToolResult):
            return result
        if isinstance(result, str):
            return ToolResult(result)
        return ToolResult(json.dumps(result, ensure_ascii=False, indent=2))


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._alias: dict[str, str] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool
        for alias in tool.aliases:
            self._alias[alias] = tool.name

    def extend(self, tools: list[Tool]) -> None:
        for t in tools:
            self.register(t)

    def get(self, name: str) -> Tool | None:
        if name in self._tools:
            return self._tools[name]
        real = self._alias.get(name)
        if real:
            return self._tools.get(real)
        return None

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values()]

    def remove(self, name: str) -> None:
        self._tools.pop(name, None)
        self._alias = {a: n for a, n in self._alias.items() if n != name}

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return self.get(name) is not None
