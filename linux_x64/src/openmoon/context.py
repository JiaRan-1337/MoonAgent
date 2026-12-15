"""Context window management: token estimation and history compression."""

from __future__ import annotations

import json
import re
from typing import Any

# Rough heuristic: CJK characters are ~1 token each, Latin ~4 chars/token.
# 用一条正则替代逐字符 ord()+any() 遍历：长历史下快一个数量级。
_CJK_RE = re.compile(
    "[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]"
)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return cjk + max(1, other // 3)


def message_tokens(msg: dict[str, Any]) -> int:
    total = 4  # per-message framing overhead
    content = msg.get("content")
    if isinstance(content, str):
        total += estimate_tokens(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                total += estimate_tokens(part.get("text", ""))
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", {})
        total += estimate_tokens(fn.get("name", ""))
        total += estimate_tokens(fn.get("arguments", ""))
        total += 8
    return total


def history_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(message_tokens(m) for m in messages)


def truncate_tool_result(content: str, limit: int = 8000) -> str:
    """Cap an oversized tool result, keeping head and tail."""
    if estimate_tokens(content) <= limit:
        return content
    keep = limit * 3  # chars
    head = content[: keep // 2]
    tail = content[-keep // 2 :]
    return f"{head}\n\n... [已省略中间 {len(content) - keep} 字符] ...\n\n{tail}"


def collapse_old_tool_results(
    messages: list[dict[str, Any]], keep_recent: int = 6, limit: int = 1200
) -> int:
    """Shrink tool outputs in older turns, preserving the most recent ones.

    Returns the number of messages that were compacted.
    """
    tool_indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if len(tool_indexes) <= keep_recent:
        return 0
    compacted = 0
    for i in tool_indexes[:-keep_recent] if keep_recent > 0 else tool_indexes:
        content = messages[i].get("content")
        if not isinstance(content, str):
            continue
        if estimate_tokens(content) <= limit:
            continue
        messages[i]["content"] = truncate_tool_result(content, limit)
        compacted += 1
    return compacted


COMPRESS_PROMPT = """你是一个上下文压缩器。请把下面的对话历史压缩成一份简洁的摘要，供另一个 AI 在后续工作中继续使用。

要求：
1. 保留：用户的目标与需求、已完成的动作与结论、关键文件路径、重要代码/命令、未解决的问题、用户的明确偏好或约束。
2. 丢弃：寒暄、重复的探索过程、已经无关的中间输出。
3. 用条目式中文输出，控制在 400 字以内。
4. 只输出摘要正文，不要任何前言或解释。

待压缩的对话历史：
---
{history}
---"""


def build_compress_input(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        content = m.get("content")
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "") for p in content if isinstance(p, dict)
            )
        content = (content or "").strip()
        if role == "user":
            lines.append(f"[用户] {content}")
        elif role == "assistant":
            if content:
                lines.append(f"[助手] {content}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                lines.append(
                    f"[调用工具] {fn.get('name')}({fn.get('arguments', '')[:300]})"
                )
        elif role == "tool":
            lines.append(f"[工具结果] {content[:400]}")
    return "\n".join(lines)


def apply_compression(
    messages: list[dict[str, Any]], summary: str, keep_recent: int
) -> list[dict[str, Any]]:
    """Replace the middle of the history with a summary message.

    The system prompt and the last ``keep_recent`` messages are preserved, and
    the transcript is cut on a turn boundary so no orphan ``tool`` message ends
    up without its preceding assistant ``tool_calls`` message.
    """
    if not messages:
        return messages
    system = [m for m in messages[:1] if m.get("role") == "system"]
    body = messages[len(system) :]

    # Walk backwards collecting a suffix that starts at a user/assistant turn
    # with no dangling tool_call ids.
    keep_recent = max(1, int(keep_recent))
    cut = max(0, len(body) - keep_recent)
    while cut > 0 and body[cut].get("role") == "tool":
        cut -= 1

    summary_msg = {
        "role": "user",
        "content": (
            "[上下文摘要] 以下是本次会话较早部分的压缩摘要，"
            "请把它当作已发生的事实继续工作：\n\n" + summary
        ),
    }
    return system + [summary_msg] + body[cut:]


def render_messages(messages: list[dict[str, Any]]) -> str:
    """Debug helper: pretty-print the transcript."""
    return json.dumps(messages, ensure_ascii=False, indent=2)
