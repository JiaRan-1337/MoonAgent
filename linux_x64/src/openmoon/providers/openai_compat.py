"""OpenAI-compatible chat completions client with streaming.

Works against any service exposing the ``/v1/chat/completions`` API:
OpenAI, DeepSeek, Moonshot, DashScope(compat), Zhipu, SiliconFlow, Ollama,
LM Studio, OpenRouter, vLLM, ... only ``base_url`` needs to change.
"""

from __future__ import annotations

import json
import time
import queue
from ..token_audit import measured
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from openai import (
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    OpenAI,
    RateLimitError,
)


@dataclass
class ToolCallDelta:
    index: int
    id: str | None = None
    name: str | None = None
    arguments: str = ""


@dataclass
class StreamChunk:
    """One incremental piece of a model response."""

    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCallDelta] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None


class RequestCancelled(Exception):
    """Cooperative cancellation, never a retryable transport error."""


class IncompleteResponse(RuntimeError):
    """A response ended without a valid terminal event; never execute its tools."""


class ModelClient:
    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        timeout: float = 300.0,
        max_call_retries: int = 4,
        retry_base_delay: float = 3.0,
    ):
        self._request_slot = threading.Semaphore(1)
        self.model = model
        self.base_url = base_url
        self.max_tokens = max_tokens
        self.temperature = temperature
        # Throttling backoff: relays share a busy upstream pool, so a 429 means
        # "wait", not "give up". 3s→6s→12s→24s covers a typical busy window.
        self.max_call_retries = max_call_retries
        self.retry_base_delay = retry_base_delay
        key = api_key or "not-needed"  # local servers accept any non-empty key
        self.client = OpenAI(
            base_url=base_url, api_key=key, timeout=timeout, max_retries=0
        )  # SDK retries are too fast to help; we back off ourselves

    # ------------------------------------------------------------------
    def _build_kwargs(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        stream: bool,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
        }
        # Relays may enable Claude thinking implicitly. Leave sampling to Claude.
        if self.temperature is not None and "claude" not in self.model.lower():
            kwargs["temperature"] = self.temperature
        if self.max_tokens:
            kwargs["max_tokens"] = self.max_tokens
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if stream:
            kwargs["stream_options"] = {"include_usage": True}
        return kwargs

    # ------------------------------------------------------------------
    def _retryable(self, exc: Exception) -> bool:
        """Whether this error is worth waiting-and-retrying.

        Relays throttle in two shapes: a proper 429 (RateLimitError) and —
        sloppier — a 5xx/200 whose body says 上游请求失败/请求过于频繁. Both
        mean "the relay's upstream pool is busy", not "your request is wrong",
        so both deserve a backoff instead of killing the whole turn.
        """
        if isinstance(exc, RateLimitError):
            return True
        if isinstance(exc, APIConnectionError):
            return True
        if isinstance(exc, APIStatusError):
            return exc.status_code in (408, 429, 500, 502, 503, 504)
        text = str(exc)
        return any(
            k in text
            for k in (
                "请求过于频繁",
                "上游请求失败",
                "稍后重试",
                "rate limit",
                "too many requests",
            )
        )

    def _retry_delays(self) -> list[float]:
        base = max(0.0, float(getattr(self, "retry_base_delay", 3.0)))
        attempts = max(0, min(8, int(getattr(self, "max_call_retries", 4))))
        # 3s → 6s → 12s → 24s by default: long enough to outlive a busy
        # upstream pool, short enough that a turn still feels alive.
        return [min(60.0, base * (2**i)) for i in range(attempts)]

    def _create_with_retry(
        self,
        kwargs: dict[str, Any],
        *,
        on_wait: Callable[[float, int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ):
        """create() with backoff for throttling and transient upstream errors."""
        delays = self._retry_delays()
        last_exc: Exception | None = None
        for attempt, delay in enumerate([0.0] + delays):
            if delay:
                if on_wait:
                    on_wait(delay, attempt)
                if cancel_event is not None:
                    if cancel_event.wait(delay):
                        raise RequestCancelled()
                else:
                    time.sleep(delay)
            if cancel_event is not None and cancel_event.is_set():
                raise RequestCancelled()
            try:
                try:
                    return self.client.chat.completions.create(**kwargs)
                except Exception as exc:  # noqa: BLE001
                    # `stream_options` is not supported everywhere - one clean
                    # retry without it before treating this as a real failure.
                    if (
                        "stream_options" in kwargs
                        and isinstance(exc, APIStatusError)
                        and exc.status_code in (400, 422)
                        and "stream_options" in str(exc)
                    ):
                        kwargs.pop("stream_options", None)
                        return self.client.chat.completions.create(**kwargs)
                    raise
            except Exception as exc:  # noqa: BLE001
                if not self._retryable(exc) or attempt >= len(delays):
                    raise _friendly_error(exc) from exc
                last_exc = exc
        raise _friendly_error(last_exc)  # pragma: no cover - loop always returns

    # ------------------------------------------------------------------
    @measured
    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_chunk: Callable[[StreamChunk], None] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> StreamChunk:
        """Consume an SDK stream with bounded buffering and prompt cancellation.

        The I/O worker never calls UI callbacks or executes tools. Cancellation
        discards its output and closes its stream, including one arriving late.
        A per-client slot prevents an accumulation of abandoned HTTP requests.
        """
        kwargs = self._build_kwargs(messages, tools, stream=True)
        cancel = cancel_event or threading.Event()
        stopped = threading.Event()
        events: queue.Queue = queue.Queue(maxsize=128)
        response = []

        class CombinedCancel:
            def is_set(self):
                return cancel.is_set() or stopped.is_set()

            def wait(self, delay):
                deadline = time.monotonic() + delay
                while not self.is_set():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    stopped.wait(min(0.1, left))
                return True

        combined = CombinedCancel()

        def put(kind, value):
            while not stopped.is_set() and not cancel.is_set():
                try:
                    events.put((kind, value), timeout=0.1)
                    return
                except queue.Full:
                    pass

        def produce():
            slot = getattr(self, "_request_slot", None)
            acquired = False
            resp = None
            try:
                if slot is not None:
                    while not stopped.is_set() and not cancel.is_set():
                        if slot.acquire(timeout=0.1):
                            acquired = True
                            break
                    if not acquired:
                        return
                if cancel.is_set() or stopped.is_set():
                    return
                resp = self._create_with_retry(
                    kwargs,
                    cancel_event=combined,
                    on_wait=lambda delay, attempt: put("wait", (delay, attempt)),
                )
                response.append(resp)
                if cancel.is_set() or stopped.is_set():
                    return
                for raw in resp:
                    if cancel.is_set() or stopped.is_set():
                        return
                    put("raw", raw)
                put("done", None)
            except Exception as exc:
                put("error", exc)
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                if acquired:
                    slot.release()

        threading.Thread(target=produce, name="model-stream", daemon=True).start()
        acc = StreamChunk()
        tool_buf: dict[int, ToolCallDelta] = {}
        content_parts, reasoning_parts = [], []
        try:
            while True:
                if cancel.is_set():
                    raise RequestCancelled()
                try:
                    kind, value = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                if kind == "error":
                    raise _friendly_error(value) from value
                if kind == "done":
                    break
                if kind == "wait":
                    if on_chunk:
                        delay, attempt = value
                        on_chunk(
                            StreamChunk(
                                reasoning=f"[限流退避] 第 {attempt} 次重试，等待 {delay:.0f}s…"
                            )
                        )
                    continue
                chunk = _parse_chunk(value, tool_buf)
                content_parts.append(chunk.content)
                reasoning_parts.append(chunk.reasoning)
                if chunk.finish_reason:
                    acc.finish_reason = chunk.finish_reason
                if chunk.usage:
                    acc.usage = chunk.usage
                if on_chunk:
                    on_chunk(chunk)
            if cancel.is_set():
                raise RequestCancelled()
            if not acc.finish_reason:
                raise IncompleteResponse("模型流意外结束，未执行未完成的工具调用")
            if tool_buf and acc.finish_reason not in ("tool_calls", "stop"):
                raise IncompleteResponse(
                    f"工具参数未完成 ({acc.finish_reason})，未执行"
                )
            acc.content = "".join(content_parts)
            acc.reasoning = "".join(reasoning_parts)
            acc.tool_calls = [tool_buf[i] for i in sorted(tool_buf)]
            return acc
        finally:
            stopped.set()
            if response:

                def close_response():
                    try:
                        response[0].close()
                    except Exception:
                        pass

                threading.Thread(target=close_response, daemon=True).start()

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------
    @measured
    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> StreamChunk:
        """Non-streaming completion (used for context compression/summaries)."""
        kwargs = self._build_kwargs(messages, tools, stream=False)
        resp = self._create_with_retry(kwargs)

        choice = resp.choices[0]
        msg = choice.message
        out = StreamChunk(
            content=msg.content or "",
            reasoning=getattr(msg, "reasoning_content", "") or "",
            finish_reason=choice.finish_reason,
        )
        extracted = _extract_usage(getattr(resp, "usage", None))
        if extracted:
            out.usage = extracted
        for tc in msg.tool_calls or []:
            out.tool_calls.append(
                ToolCallDelta(
                    index=0,
                    id=tc.id,
                    name=tc.function.name,
                    arguments=tc.function.arguments or "",
                )
            )
        return out

    # ------------------------------------------------------------------
    def list_models(self) -> list[str]:
        try:
            page = self.client.models.list()
            return sorted(m.id for m in page.data)
        except Exception as exc:  # noqa: BLE001
            raise _friendly_error(exc) from exc


def _extract_usage(usage: Any) -> dict[str, int] | None:
    """Normalise a usage object across API dialects.

    Some relays (e.g. airrelay-style gateways) report real numbers in
    ``input_tokens`` / ``output_tokens`` while leaving the standard
    ``prompt_tokens`` / ``completion_tokens`` at 0, and vice versa. Prefer
    whichever pair is non-zero so token stats stay meaningful.
    """
    if usage is None:
        return None

    def num(name: str) -> int:
        value = (
            usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
        )
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    prompt = num("prompt_tokens") or num("input_tokens")
    completion = num("completion_tokens") or num("output_tokens")
    total = num("total_tokens") or (prompt + completion)
    if not (prompt or completion or total):
        return None
    details = {}
    for key, detail_key in [('prompt_tokens_details','cached_tokens'), ('input_tokens_details','cached_tokens'), ('completion_tokens_details','reasoning_tokens'), ('output_tokens_details','reasoning_tokens')]:
        obj = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        value = obj.get(detail_key) if isinstance(obj, dict) else getattr(obj, detail_key, None)
        if isinstance(value, int):
            details[detail_key] = value
    return {
        **details,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


def _parse_chunk(raw: Any, tool_buf: dict[int, ToolCallDelta]) -> StreamChunk:
    chunk = StreamChunk()

    # Usage can arrive on a standalone chunk (no choices) or attached to the
    # final chunk that also carries choices - handle both.
    extracted = _extract_usage(getattr(raw, "usage", None))
    if extracted:
        chunk.usage = extracted

    if not getattr(raw, "choices", None):
        return chunk

    choice = raw.choices[0]
    delta = choice.delta
    if delta is not None:
        if getattr(delta, "content", None):
            chunk.content = delta.content
        reasoning = getattr(delta, "reasoning_content", None) or getattr(
            delta, "reasoning", None
        )
        if reasoning:
            chunk.reasoning = reasoning
        for tc in getattr(delta, "tool_calls", None) or []:
            idx = tc.index if tc.index is not None else 0
            slot = tool_buf.setdefault(idx, ToolCallDelta(index=idx))
            if tc.id:
                slot.id = tc.id
            fn = getattr(tc, "function", None)
            if fn is not None:
                if fn.name:
                    slot.name = (slot.name or "") + fn.name
                if fn.arguments:
                    slot.arguments += fn.arguments
            chunk.tool_calls.append(slot)
    if choice.finish_reason:
        chunk.finish_reason = choice.finish_reason
    return chunk


def parse_tool_arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """Parse a tool_call arguments string, tolerating common malformations."""
    raw = (raw or "").strip()
    if not raw:
        return {}, None
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value, None
        return {"value": value}, None
    except json.JSONDecodeError:
        pass
    # Some models wrap arguments in markdown fences.
    cleaned = raw
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        cleaned = cleaned.rsplit("```", 1)[0]
    try:
        value = json.loads(cleaned.strip())
        if isinstance(value, dict):
            return value, None
    except json.JSONDecodeError:
        pass
    # Try to salvage the outermost JSON object.
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            value = json.loads(cleaned[start : end + 1])
            if isinstance(value, dict):
                return value, None
        except json.JSONDecodeError:
            pass
    return {}, f"无法解析工具参数 JSON: {raw[:200]}"


def _friendly_error(exc: Exception) -> Exception:
    if isinstance(exc, AuthenticationError):
        return RuntimeError(
            "认证失败 (401)：API Key 无效或未设置。\n"
            "  请设置环境变量 OPENMOON_API_KEY，或运行 `openmoon init` 写入配置文件。"
        )
    if isinstance(exc, RateLimitError):
        return RuntimeError("触发限流 (429)：请稍后重试或检查配额。")
    if isinstance(exc, APIConnectionError):
        return RuntimeError(
            f"无法连接到 {getattr(exc, 'request', None) and ''}模型服务。\n"
            "  请检查 base_url 是否正确、网络是否可达。"
        )
    if isinstance(exc, APIStatusError):
        detail = ""
        try:
            detail = exc.response.text[:300]
        except Exception:  # noqa: BLE001
            pass
        return RuntimeError(f"服务返回错误 {exc.status_code}: {detail or exc.message}")
    return exc
