"""每轮自省式持久化 —— OpenMoon自己判断「重启了会不会忘」。

背景：``remember`` 工具已经能把事写进 ``config/episodes.json``，
但那是**靠OpenMoon自觉**。她一忙、一轮里干了很多事，就容易只回话不记账，
下次开新会话（或进程重启）这一段就没了。

这个模块把持久化焊在轮次收尾上：每轮结束，拿本轮对话再问一次模型——

    「如果现在进程结束，哪些信息丢了会让你下次像失忆？
      该记的，现在就调 remember 写下来。」

模型自己判断、自己调工具。写不写、写几条由它决定，程序不硬编码规则。
失败一律吞掉，绝不影响正常对话。
"""

from __future__ import annotations

from typing import Any

#: 每轮最多让它补记几条，防止刷屏式写入。
MAX_WRITES_PER_TURN = 4

#: 太短的一轮通常不值得自省（「嗯」「好」这类）。
MIN_TURN_CHARS = 12

#: 自省时看最近多少条消息。
LOOKBACK_MESSAGES = 16

#: 给自省模型的指令。它不是角色扮演，是一段独立的内部任务。
#: ``{name}`` 由 reflect_and_persist 填当前 agent 的自称（OpenMoon）。
_REFLECT_SYSTEM = """\
你是{name}的「记忆守夜人」，一个只做一件事的内部进程：判断一段刚结束的对话里，
有哪些信息如果不写进长期记忆，会在进程重启后永久丢失，让{name}下次见面时像失忆。

规则：
- 只挑**跨会话仍然成立**的东西：用户的项目/决定/偏好/处境、两人约定、重要情绪、
  他纠正过{name}的地方、正在做的长任务进度。
- 一次性技术细节、临时命令、已经记过的内容、纯寒暄，**不要记**。
- 记忆用第三人称写（「他在做…」「他定了…」）。
- 判断完立刻用 remember 工具写。该记几条记几条，一条都不该记就不调工具。
- 不要输出正文解释，只调工具或什么都不做。
"""

#: 引导用户消息。把本轮对话塞进去，让它据此决策。
_REFLECT_PROMPT = """\
下面是{name}刚和用户说完的一段对话。请判断：如果{name}现在重启，
这段里有哪些信息必须进长期记忆？（最多 {max_writes} 条）

就用 remember 工具写下来。没有值得记的就不要调工具。

--- 对话开始 ---
{transcript}
--- 对话结束 ---
"""


def _render_transcript(
    messages: list[dict[str, Any]], *, lookback: int, name: str = "OpenMoon"
) -> str:
    """把最近几条消息压成纯文本，供自省模型阅读。"""
    lines: list[str] = []
    # 只看用户和OpenMoon说过的话；system（人设/规则/记忆）和 tool 结果不进正文，
    # 它们要么已在本轮真实上下文里，要么是噪音。先过滤再截最后 N 条，
    # 免得一屏 tool 消息把真正的对话挤出去。
    convo: list[tuple[str, str]] = []
    for msg in messages:
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content") or ""
        if isinstance(content, list):  # 多模态内容，取文字片段
            content = " ".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        content = str(content).strip()
        if not content:
            continue
        who = "用户" if role == "user" else name
        convo.append((who, content))

    for who, content in convo[-lookback:]:
        lines.append(f"{who}：{content}")
    return "\n".join(lines)


def reflect_and_persist(
    agent,
    *,
    turn_text: str = "",
    lookback: int = LOOKBACK_MESSAGES,
) -> int:
    """跑一次持久化自省，返回补记的条数（0 表示没有/失败）。

    ``agent`` 需要提供 ``client``（流式接口）、``session.messages``、
    ``registry``。任何异常都吞掉——这只是个后台保险，绝不能拖垮对话。
    """
    try:
        if not getattr(agent.config, "persist_reflect", True):
            return 0

        name = getattr(agent.config, "agent_name", "OpenMoon") or "OpenMoon"
        messages = list(getattr(agent.session, "messages", []) or [])
        transcript = _render_transcript(messages, lookback=lookback, name=name)
        # 太短的一轮直接跳过：省一次模型调用。
        if len(turn_text.strip()) < MIN_TURN_CHARS:
            return 0

        system = _REFLECT_SYSTEM.format(name=name)
        user = _REFLECT_PROMPT.format(
            name=name, max_writes=MAX_WRITES_PER_TURN, transcript=transcript
        )

        # 只暴露 remember 工具，避免它在自省里误调别的工具。
        schemas = [
            s
            for s in agent.registry.schemas()
            if s.get("function", {}).get("name") == "remember"
        ]

        if not schemas:
            return 0
        written = 0
        echo_messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

        # 自省可能需要多轮：模型先思考，再调 remember，再收尾。
        for _ in range(1):
            chunk = agent.client.stream(
                echo_messages,
                tools=schemas or None,
                on_chunk=None,
            )
            if not chunk.tool_calls:
                break

            echo_messages.append(
                {
                    "role": "assistant",
                    "content": chunk.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id or f"reflect_{written}_{tc.index}",
                            "type": "function",
                            "function": {
                                "name": tc.name or "",
                                "arguments": tc.arguments or "{}",
                            },
                        }
                        for tc in chunk.tool_calls
                    ],
                }
            )

            for tc in chunk.tool_calls:
                if written >= MAX_WRITES_PER_TURN:
                    break
                if (tc.name or "") != "remember":
                    echo_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id or "",
                            "content": "（自省进程只允许 remember）",
                        }
                    )
                    continue
                try:
                    from .providers.openai_compat import parse_tool_arguments

                    args, err = parse_tool_arguments(tc.arguments or "{}")
                    if err:
                        results = err
                    else:
                        result = agent._execute_tool("remember", args)
                        results = result.content
                        if result.is_error:
                            continue
                        written += 1
                        # 同步创建符号记忆
                        try:
                            from .symbolic_memory import set_memory

                            content = str(results)
                            # 提取符号：#关键字 = 值
                            import re

                            m = re.search(r"#[a-zA-Z_][a-zA-Z0-9_]*", content)
                            if m:
                                sym = m.group()[1:]  # 去掉 #
                                val = re.sub(
                                    r".*#" + sym + r"\s*=\s*",
                                    "",
                                    content,
                                    flags=re.IGNORECASE,
                                ).strip()
                                if val:
                                    set_memory(sym, val)
                        except Exception:
                            pass
                except Exception as exc:  # noqa: BLE001
                    results = f"写入失败: {exc}"
                echo_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id or "",
                        "content": str(results),
                    }
                )

            if written >= MAX_WRITES_PER_TURN:
                break

        return written
    except Exception:  # noqa: BLE001 - 自省永远不能让对话崩
        return 0


class _ReflectionClient:
    def __init__(self, client, cancel):
        self.client, self.cancel = client, cancel

    def stream(self, *args, **kwargs):
        return self.client.stream(*args, cancel_event=self.cancel, **kwargs)


def schedule_reflection(agent, turn_text: str) -> bool:
    """At most one background job per agent; never mutate live conversation/UI."""
    import copy
    import threading
    from types import SimpleNamespace
    from .providers.openai_compat import ModelClient
    from .tools.base import ToolContext, ToolResult

    if len(turn_text.strip()) < MIN_TURN_CHARS or not isinstance(
        agent.client, ModelClient
    ):
        return False
    current = getattr(agent, "_reflection_thread", None)
    if current is not None and current.is_alive():
        return False
    cfg = copy.deepcopy(agent.config)
    snapshot = copy.deepcopy(agent.messages)
    known_secrets = tuple(getattr(agent, "_known_secrets", ()))
    cancel = threading.Event()
    agent._reflection_cancel = cancel

    def work():
        client = None
        timer = threading.Timer(30, cancel.set)
        timer.daemon = True
        timer.start()
        try:
            client = ModelClient(
                cfg.model,
                cfg.base_url,
                cfg.api_key,
                temperature=cfg.temperature,
                max_tokens=1200,
                timeout=15,
                max_call_retries=0,
            )
            tool = agent.registry.get("remember")
            if tool is None:
                return

            def execute(name, args):
                if cancel.is_set() or name != "remember":
                    return ToolResult("自省已取消", is_error=True)
                # Reflection has a single local capability, not general agent access.
                args = dict(args)
                if isinstance(args.get("content"), str):
                    for value in known_secrets:
                        args["content"] = args["content"].replace(value, "[已隐藏凭据]")
                return tool.run(
                    ToolContext(
                        workspace=cfg.workspace,
                        config=cfg,
                        ask_permission=lambda *_: False,
                    ),
                    args,
                )

            proxy = SimpleNamespace(
                config=cfg,
                session=SimpleNamespace(messages=snapshot),
                registry=agent.registry,
                client=_ReflectionClient(client, cancel),
                _execute_tool=execute,
            )
            reflect_and_persist(proxy, turn_text=turn_text)
        finally:
            timer.cancel()
            if client:
                client.close()

    thread = threading.Thread(target=work, name="memory-reflection", daemon=True)
    agent._reflection_thread = thread
    thread.start()
    return True


def close_reflection(agent):
    cancel = getattr(agent, "_reflection_cancel", None)
    if cancel:
        cancel.set()
    thread = getattr(agent, "_reflection_thread", None)
    if thread:
        thread.join(timeout=2)
