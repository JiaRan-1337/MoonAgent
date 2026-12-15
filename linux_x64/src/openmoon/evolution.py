"""Local counterfactual replay. Store event features, never execute a recorded call."""

import json
import os
import secrets
from pathlib import Path
from . import handoff
from .storage import atomic_write_json, store_lock

RULES = {"先读再改": "edit_file", "先读再写": "write_file"}
HELP = (
    "进化 纠错 先读再改 或 进化 纠错 先读再写（针对上次任务）｜进化 状态｜进化 批准 编号｜进化 回滚"
)


def file(config):
    return handoff.location(config).with_name("evolution.json")


def load(path):
    if not path.exists():
        return {"history": [], "active": [], "pending": None}
    return json.loads(path.read_text(encoding="utf8"))


def hits(events, rule):
    return [e for e in events if e["tool"] == RULES[rule] and e["unread"] and not e["blocked"]]


def command(config, text):
    path = file(config)
    with store_lock(path):
        state = load(path)
        active = state["active"]
        p = state["pending"]
        history = state["history"]
        match text.split():
            case ["进化", "纠错", rule] if rule in RULES:
                if rule in active:
                    return "规则已启用"
                if not history or not hits(history[-1], rule):
                    return "上次任务没有对应操作，未生成规则"
                other = [
                    (i, e)
                    for i, events in enumerate(reversed(history[:-1]), 1)
                    for e in hits(events, rule)
                ]
                count = sum(e["ok"] for _, e in other)
                example = next((f"倒数{i + 1}轮 {e['tool']}" for i, e in other if e["ok"]), "无")
                key = secrets.token_hex(4)
                report = f"{rule}：上轮可拦 {len(hits(history[-1], rule))} 次；另回放 {len(history) - 1} 轮，额外命中 {len(other)} 次，其中原工具成功 {count} 次（潜在误拦示例：{example}）。只模拟拦截，不预测最终结果。进化 批准 {key}"
                state["pending"] = {"id": key, "rule": rule, "report": report}
                reply = report
            case ["进化", "批准", key] if p and key == p["id"]:
                active.append(p["rule"])
                state["pending"] = None
                reply = "下轮启用 " + p["rule"] + "，只影响对应文件工具，不限制 shell"
            case ["进化", "回滚"] if active:
                reply = "已撤销 " + active.pop()
                state["pending"] = None
            case ["进化", "状态"]:
                return f"已记录 {len(history)} 轮，启用：{active}；" + (
                    p["report"] if p else "无待批准规则"
                )
            case ["进化", "批准", _]:
                return "编号无效或任务已更新，请重新纠错"
            case _:
                return HELP
        atomic_write_json(path, state)
        return reply


class Trace:
    def __init__(self, config):
        self.config = config
        self.events = []
        self.read = set()
        self.changes = []
        self.active = load(file(config))["active"]

    def invoke(self, name, args, execute, error):
        if name not in ("read_file", "edit_file", "write_file", "run_command"):
            return execute(name, args)
        target = None
        if name != "run_command" and isinstance(args.get("path"), str):
            target = os.path.abspath(Path(self.config.workspace) / args["path"])
        unread = target not in self.read and not (
            name == "write_file" and target and not os.path.lexists(target)
        )
        blocked = unread and any(RULES[r] == name for r in self.active)
        result = (
            error("个人规则：本轮请先 read_file 读取同一路径，再修改。", is_error=True)
            if blocked
            else execute(name, args)
        )
        ok = not result.is_error
        self.events.append(dict(tool=name, unread=unread, blocked=blocked, ok=ok))
        if name == "run_command":
            self.read.clear()
        elif ok and target:
            if name == "read_file":
                self.read.add(target)
            else:
                self.read.discard(target)
                self.changes.append(Path(target).name)
        return result

    def finish(self, redact):
        path = file(self.config)
        with store_lock(path):
            state = load(path)
            state["history"] = (state["history"] + [self.events[-256:]])[-64:]
            state["pending"] = None
            atomic_write_json(path, state)
        changed = handoff.excerpt(redact(", ".join(self.changes[-5:])), 140) or "无"
        commands = [e["ok"] for e in self.events if e["tool"] == "run_command"]
        return f"文件工具成功写入（最近5个）：{changed}；命令成功 {sum(commands)}/{len(commands)}；未确认验收"
