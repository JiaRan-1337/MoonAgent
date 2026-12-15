"""当贝 AI 客户端 —— 自定义协议，免费额度。

当贝的接口不是 OpenAI 兼容的：
  - URL: https://ai-api.dangbei.net/ai-search/chatApi/v2/chat
  - 认证走 header: token / sign / nonce / timestamp / appType ...
  - 响应是 SSE，每行 `data: {...}`，取 `content` 字段累加
  - 不支持标准 function calling

所以这里做两件事：
  1. 按当贝协议发请求、流式收 content。
  2. 为了和 openmoon 的 Agent 循环兼容，暴露一个和 ModelClient 一样的
     `stream()` / `complete()` 接口——但 tools 走「prompt 里教它吐 JSON」，
     由调用方（agent）自行解析。这个类只负责把文字流回来。

⚠️ token/sign/nonce/timestamp 是抓包得来的死值，会过期。
   过期后当贝会返回错误，需要重新抓包更新下面这几个默认值，
   或者写进 config。目前（2026-09）实测可用。
"""

from __future__ import annotations

import json
import threading
import queue
import re
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

from .openai_compat import StreamChunk, ToolCallDelta, RequestCancelled

# ---- 抓包默认值（过期需更新）----
DEFAULT_TOKEN = "ef75a91cef804fbd8c0cad879c6f723c"
DEFAULT_SIGN = "1E4CB8F9460C69D32E99381F1761998D"
DEFAULT_NONCE = "RyoNIXX0ZqBv37npzcTDK"
DEFAULT_TIMESTAMP = "1789207891"

DANGBEI_URL = "https://ai-api.dangbei.net/ai-search/chatApi/v2/chat"

#: 当贝可用的模型（供 /switch 或 /model 列举）
DANGBEI_MODELS = [
    "qwen3-235b-a22b",
    "deepseek-r1",
    "deepseek-v3",
    "doubao-1.5-pro",
    "kimi-k2",
    "glm-4-plus",
    "ernie-4.0",
    "qwen3-32b",
    "qwen3-8b",
]

#: 从模型输出里抓「工具调用 JSON」。当贝没有原生 tools，只能靠约定：
#: 模型按 system prompt 要求吐 {"tool":"名字","args":{...}}，这里解析出来。
_TOOL_CALL_RE = re.compile(
    r'\{[^{}]*"tool"\s*:\s*"([^"]+)"\s*,\s*"args"\s*:\s*(\{.*?\})\s*\}',
    re.S,
)


def _extract_tool_calls(text: str) -> list[ToolCallDelta]:
    """把文本里的工具调用 JSON 抽成 ToolCallDelta 列表。"""
    if not text or '"tool"' not in text:
        return []
    calls: list[ToolCallDelta] = []
    for i, m in enumerate(_TOOL_CALL_RE.finditer(text)):
        name = m.group(1)
        try:
            json.loads(m.group(2))  # 校验 args 是合法 JSON
        except json.JSONDecodeError:
            continue
        calls.append(
            ToolCallDelta(
                index=i,
                id=f"dangbei_{int(time.time() * 1000)}_{i}",
                name=name,
                arguments=m.group(2),
            )
        )
    return calls


class DangbeiClient:
    """当贝聊天客户端，接口形状对齐 ModelClient。"""

    def __init__(
        self,
        model: str = "qwen3-235b-a22b",
        *,
        token: str = DEFAULT_TOKEN,
        sign: str = DEFAULT_SIGN,
        nonce: str = DEFAULT_NONCE,
        timestamp: str = DEFAULT_TIMESTAMP,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        timeout: float = 180.0,
        **_: Any,
    ):
        self.model = model
        self.token = token
        self.sign = sign
        self.nonce = nonce
        self.timestamp = timestamp
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self._ssl = ssl.create_default_context()
        self._request_slot = threading.Semaphore(1)
        # TLS verification must never be disabled for credential-bearing traffic.

    # ------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "token": self.token,
            "sign": self.sign,
            "nonce": self.nonce,
            "timestamp": self.timestamp,
            "appType": "7",
            "appVersion": "1.3.9",
            "client-ver": "1.0.2",
            "lang": "zh",
            "Origin": "https://ai.dangbei.com",
            "Referer": "https://ai.dangbei.com/",
            "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36",
        }

    def _payload(self, question: str) -> bytes:
        cid = str(int(time.time() * 1000))
        payload = {
            "stream": True,
            "botCode": "AI_SEARCH",
            "conversationId": cid,
            "question": question,
            "model": self.model,
            "chatOption": {
                "searchKnowledge": False,
                "searchAllKnowledge": False,
                "searchSharedKnowledge": False,
            },
            "knowledgeList": [],
            "anonymousKey": "",
            "uuid": cid,
            "chatId": cid,
            "files": [],
            "reference": [],
            "role": "user",
            "status": "local",
            "content": question,
            "userAction": "",
            "agentId": "",
        }
        return json.dumps(payload).encode("utf-8")

    def _chat_stream(self, question: str, cancel_event=None, responses=None):
        """按当贝协议流式拿 content 片段。"""
        req = urllib.request.Request(
            DANGBEI_URL,
            data=self._payload(question),
            headers=self._headers(),
            method="POST",
        )
        with urllib.request.urlopen(
            req, timeout=self.timeout, context=self._ssl
        ) as resp:
            if responses is not None:
                responses.append(resp)
            if cancel_event is not None and cancel_event.is_set():
                return
            for raw_line in resp:
                if cancel_event is not None and cancel_event.is_set():
                    return
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                content = chunk.get("content", "")
                if isinstance(content, str) and content:
                    yield content

    # ------------------------------------------------------------------
    def stream(self, messages, tools=None, on_chunk=None, *, cancel_event=None):
        cancel = cancel_event or threading.Event()
        stop = threading.Event()
        events = queue.Queue(maxsize=128)
        responses = []

        class Combined:
            def is_set(self):
                return cancel.is_set() or stop.is_set()

        combined = Combined()

        def put(kind, value):
            while not combined.is_set():
                try:
                    events.put((kind, value), timeout=0.1)
                    return
                except queue.Full:
                    pass

        def produce():
            acquired = False
            try:
                while not combined.is_set():
                    if self._request_slot.acquire(timeout=0.1):
                        acquired = True
                        break
                if not acquired or combined.is_set():
                    return
                for piece in self._chat_stream(
                    _flatten_messages(messages), combined, responses
                ):
                    put("piece", piece)
                put("done", None)
            except Exception as exc:
                put("error", exc)
            finally:
                if acquired:
                    self._request_slot.release()

        threading.Thread(target=produce, daemon=True).start()
        parts = []
        try:
            while True:
                if cancel.is_set():
                    raise RequestCancelled()
                try:
                    kind, value = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                if kind == "error":
                    raise RuntimeError(f"当贝请求失败: {value}") from value
                if kind == "done":
                    break
                parts.append(value)
                if on_chunk:
                    on_chunk(StreamChunk())  # poll interruption, never display raw JSON
            content = "".join(parts)
            calls = _extract_tool_calls(content)
            if calls:
                content = _TOOL_CALL_RE.sub("", content).strip()
            return StreamChunk(
                content=content,
                tool_calls=calls,
                finish_reason="tool_calls" if calls else "stop",
            )
        finally:
            stop.set()
            if responses:

                def close_response():
                    try:
                        responses[0].close()
                    except OSError:
                        pass

                threading.Thread(target=close_response, daemon=True).start()

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> StreamChunk:
        return self.stream(messages, tools)

    def list_models(self) -> list[str]:
        return list(DANGBEI_MODELS)


def _flatten_messages(messages: list[dict[str, Any]]) -> str:
    """把对话历史压成一段纯文本——当贝不吃 role 数组。"""
    parts: list[str] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        label = {
            "system": "【系统】",
            "user": "【用户】",
            "assistant": "【助手】",
            "tool": "【工具】",
        }.get(role, f"【{role}】")
        parts.append(f"{label}\n{content}")
    return "\n\n".join(parts)
