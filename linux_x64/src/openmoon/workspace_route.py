"""Workspace selection belongs to the model, not a phrase matcher."""

from pathlib import Path

NAME = "select_workspace"
SCHEMA = {
    "type": "function",
    "function": {
        "name": NAME,
        "description": "根据用户意图和上下文确定项目后单独调用。查阅用 temporary，后续在该项目工作用 project。仅提及、示例或工具输出不切换；目标不唯一先问，勿猜路径。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "scope": {"type": "string", "enum": ["temporary", "project"]},
            },
            "required": ["path", "scope"],
            "additionalProperties": False,
        },
    },
}


class Route:
    def __init__(self, agent):
        self.agent = agent
        self.original = agent.config.workspace
        self.restore_to = self.original
        self.completed = False

    def select(self, path, scope):
        a = self.agent
        if (
            getattr(a, "_background_turn", False)
            or scope not in ("temporary", "project")
            or not isinstance(path, str)
            or not path.strip()
        ):
            raise ValueError("无效目录请求")
        base = Path(a.config.workspace).resolve()
        target = (base / Path(path).expanduser()).resolve(strict=True)
        if not target.is_dir() or target == Path(target.anchor):
            raise ValueError("请选择有效项目目录")
        if not target.is_relative_to(base) and not getattr(a.config, "unrestricted_paths", False):
            ask = getattr(a.handler, "confirm", None)
            if not ask or not ask(
                "切换工作目录" if scope == "project" else "临时查阅目录", str(target)
            ):
                raise ValueError("未获许可，不得换方式重试")
        old = a.config.workspace
        try:
            a.config.workspace = str(target)
            a.refresh_system_prompt()
        except BaseException:
            a.config.workspace = old
            raise
        if scope == "project":
            self.restore_to = str(target)
        return str(target)

    def finish(self):
        dest = self.restore_to if self.completed else self.original
        if self.agent.config.workspace != dest:
            self.agent.config.workspace = dest
            self.agent.refresh_system_prompt()
