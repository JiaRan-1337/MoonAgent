from __future__ import annotations

from .base import Tool, ToolContext, ToolError, ToolResult


def remember(
    ctx: ToolContext,
    content: str,
    kind: str = "fact",
    importance: int = 3,
    tags: str = "",
) -> ToolResult:
    """Store one durable memory."""
    from ..profile import EPISODE_KINDS
    from ..profile import remember as _remember

    content = (content or "").strip()
    if not content:
        raise ToolError("记忆内容不能为空")
    if len(content) > 2000:
        raise ToolError(f"记忆太长了（{len(content)} 字），请压缩到 2000 字以内")

    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    entry = _remember(
        content,
        ctx.config,
        kind=kind,
        tags=tag_list,
        importance=importance,
    )
    kind_label = EPISODE_KINDS.get(entry.get("kind", "fact"), "事")
    return ToolResult(f"记住了（{kind_label}，重要度 {entry.get('importance')}）：{content}")


def recall(
    ctx: ToolContext, query: str = "", limit: int | None = None, offset: int = 0
) -> ToolResult:
    """Search durable memories."""
    from ..profile import load_episodes, search_episodes

    query = (query or "").strip()
    if query.startswith("M/"):
        from ..symbolic_memory import resolve_coordinate

        hits = resolve_coordinate(query, ctx.config)
    elif query.startswith("ep") and query[2:].isdigit():
        hits = [ep for ep in load_episodes(ctx.config) if ep.get("id") == query]
    elif not query:
        all_eps = load_episodes(ctx.config)
        if not all_eps:
            return ToolResult("我还没记下什么事。")
        hits = search_episodes("", ctx.config, limit=max(1, min(limit or 10, 50)))
    else:
        from ..symbolic_memory import page

        result = page(ctx.config, query, max(0, offset), limit=limit)
        return ToolResult(result or "没有更多相关记忆。")

    if not hits:
        return ToolResult(f"想不起来和「{query}」有关的事。")

    lines = []
    for ep in hits:
        seen = ep.get("times_seen", 1)
        suffix = f"（提过 {seen} 次）" if seen > 1 else ""
        lines.append(
            f"- [{ep.get('kind', 'fact')}] {ep.get('content', '')}"
            f"  · {ep.get('created', '')}{suffix}"
        )
    return ToolResult("\n".join(lines))


def forget(ctx: ToolContext, episode_id: str) -> ToolResult:
    """Delete a memory by id."""
    from ..profile import forget as _forget

    if _forget(episode_id, ctx.config):
        return ToolResult(f"忘掉了 {episode_id}")
    raise ToolError(f"找不到 id 为 {episode_id} 的记忆")


def build_memory_tools() -> list[Tool]:
    return [
        Tool(
            name="remember",
            description="仅在用户明确要求时保存长期记忆，不得保存凭据。",
            dangerous=True,
            parameters={
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "要记住的内容，一句话说清，2000 字以内。",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["fact", "event", "decision", "feeling"],
                        "description": "fact=事实 · event=发生过的事 · decision=定下的约定 · feeling=情绪片段",
                    },
                    "importance": {
                        "type": "integer",
                        "description": "重要度 1-5，5 最重要。默认 3",
                    },
                    "tags": {
                        "type": "string",
                        "description": "逗号分隔的标签，方便以后检索，如「项目,偏好」",
                    },
                },
                "required": ["content"],
            },
            handler=remember,
            aliases=["memorize", "note", "记住"],
        ),
        Tool(
            name="recall",
            description=(
                "检索长期记忆。想知道以前聊过什么、之前说过什么时使用。\n"
                "不传 query 则返回最重要的一批记忆。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，留空则返回全部重要记忆"},
                    "limit": {"type": "integer", "minimum": 1, "description": "可选条数上限"},
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "跳过已读条数；query 可传 ep 编号取原文",
                    },
                },
                "required": [],
            },
            handler=recall,
            aliases=["search_memory", "memory", "回忆"],
        ),
        Tool(
            name="forget",
            description="删除一条记忆（需要记忆的 id）。用在记错或用户要求忘掉某事时。",
            parameters={
                "type": "object",
                "properties": {
                    "episode_id": {"type": "string", "description": "记忆的 id，如 ep1234567"},
                },
                "required": ["episode_id"],
            },
            handler=forget,
            dangerous=True,
            aliases=["delete_memory"],
        ),
    ]
