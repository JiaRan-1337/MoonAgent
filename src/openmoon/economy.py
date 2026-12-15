"""Per-turn progressive MCP disclosure. Execution stays in Agent."""

import os

from .handoff import enabled

LOAD = "load_tool_group"


class Menu:
    def __init__(self, schemas, query, active=True):
        self.full = schemas or []
        self.open = set()
        self.groups = {}
        names = [s.get("function", {}).get("name", "") for s in self.full]
        if (
            not active
            or not enabled()
            or LOAD in names
            or os.getenv("OPENMOON_LAZY_TOOLS", "1") == "0"
        ):
            return
        for name in names:
            if "__" in name:
                self.groups[name] = name.split("__", 1)[0]
        if len(self.groups) < 10:
            self.groups.clear()
        builtin = {
            "web": ("web_search", "fetch_url"),
            "memory": ("recall", "remember", "forget", "memory_search"),
            "changes": ("edit_file", "write_file"),
        }
        if len(names) >= 8:
            for group, tools in builtin.items():
                for name in tools:
                    if name in names:
                        self.groups[name] = group
                        if name in query:
                            self.open.add(group)
        hints = {
            "web": ("联网", "网页", "查资料", "搜索", "http", "最新", "调研"),
            "memory": ("记忆", "记住", "之前", "上次", "忘", "长期", "回忆"),
            "changes": (
                "写",
                "修改",
                "改",
                "修",
                "开发",
                "制作",
                "实现",
                "做",
                "优化",
                "创建",
                "新增",
                "重构",
                "代码",
                "继续",
            ),
            "chrome": ("浏览器", "网页调试", "网页截图"),
            "vision": ("看图", "看屏幕", "截图", "ocr"),
            "draw": ("画图", "生图"),
            "context7": ("查文档", "官方文档"),
        }
        for g in self.groups.values():
            import re

            if re.search(
                r"(?<![a-z0-9])" + re.escape(g.lower()) + r"(?![a-z0-9])", query.lower()
            ) or any(k in query.lower() for k in hints.get(g, ())):
                self.open.add(g)

    def schemas(self):
        pending = sorted(set(self.groups.values()) - self.open)
        if not pending:
            return self.full
        visible = [
            s
            for s in self.full
            if self.groups.get(s.get("function", {}).get("name")) not in pending
        ]
        return visible + [
            {
                "type": "function",
                "function": {
                    "name": LOAD,
                    "description": "按需加载工具组，下次请求可用。web 联网，memory 记忆，changes 修改文件，其余按组名。",
                    "parameters": {
                        "type": "object",
                        "properties": {"group": {"type": "string", "enum": pending}},
                        "required": ["group"],
                        "additionalProperties": False,
                    },
                },
            }
        ]

    def expand(self, args):
        g = args.get("group") if isinstance(args, dict) else None
        if g not in self.groups.values():
            return False
        self.open.add(g)
        return True
