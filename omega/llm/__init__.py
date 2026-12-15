"""One streaming interface over two wire formats, with retries and fallback.

Prompt caching shapes everything here. Providers cache a request's longest
unchanged prefix, so history is only ever appended to, and nothing that varies
by round goes in front of it. omega once put a live ledger in the system prompt
and paid full price for 90% of 200M input tokens before anyone noticed."""
from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

import anthropic
import openai
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from ..config import Role
from ..session import Message

PhaseState = Literal["waiting", "thinking", "streaming"]
FallbackInfo = tuple[str, str, str]
StreamEvent = (tuple[Literal["text", "reasoning"], str] | tuple[Literal["tool"], "ToolCall"]
              | tuple[Literal["done"], "Turn"] | tuple[Literal["phase"], PhaseState]
              | tuple[Literal["fallback"], FallbackInfo])
Schemas = list[dict[str, Any]] | None
Backend = Callable[[Role, list[Message], Schemas], AsyncIterator[StreamEvent]]

# Names one conversation, so a router keeps sending it to the provider that
# already holds its cache. Each subagent sets its own.
CONVERSATION: ContextVar[str] = ContextVar("omega_conversation", default="")

LLM_MAX_ATTEMPTS = 3
LLM_RETRY_BASE_DELAY = 1.0
# No chunk for this long means the connection is dead, not that the model is
# thinking: both backends send something at least every few seconds.
IDLE_TIMEOUT = 300.0
_RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}
# Tests replace this to skip the waits.
_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


class StreamCutOff(Exception):
    """The stream ended without saying why. Read as a normal ending, it turns
    half an answer into a finished one."""


_API_ERRORS = (openai.APIError, anthropic.APIError, StreamCutOff)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""

    def args(self) -> dict[str, Any]:
        try:
            parsed = json.loads(self.arguments or "{}")
        except json.JSONDecodeError as e:
            raise ValueError(f"bad arguments for {self.name}: {e}") from None
        if not isinstance(parsed, dict):
            raise ValueError(f"bad arguments for {self.name}: expected an object, got {type(parsed).__name__}")
        return parsed


@dataclass
class Turn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    # The whole prompt, cached part included, on both backends.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cache_creation_tokens: int = 0
    # Opaque reasoning the same model needs back on later rounds.
    thinking: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""

    def as_message(self) -> Message:
        msg: Message = {"role": "assistant", "content": self.text or None}
        if self.tool_calls:
            msg["tool_calls"] = [{"id": c.id, "type": "function",
                                  "function": {"name": c.name, "arguments": c.arguments or "{}"}}
                                 for c in self.tool_calls]
        if self.thinking:
            msg["thinking"] = self.thinking
        if self.model:
            msg["model"] = self.model
        return msg


# ---- clients -----------------------------------------------------------------

_clients: dict[str, AsyncOpenAI] = {}
_anthropic_clients: dict[str, AsyncAnthropic] = {}


def client_for(role: Role) -> AsyncOpenAI:
    p = role.provider
    if p.name not in _clients:
        _clients[p.name] = AsyncOpenAI(base_url=p.base_url, api_key=p.api_key, max_retries=0)
    return _clients[p.name]


def _anthropic_client_for(role: Role) -> AsyncAnthropic:
    p = role.provider
    if p.name not in _anthropic_clients:
        _anthropic_clients[p.name] = AsyncAnthropic(api_key=p.api_key, base_url=p.base_url or None, max_retries=0)
    return _anthropic_clients[p.name]


# ---- errors ------------------------------------------------------------------


def _status(exc: BaseException) -> int | None:
    return exc.status_code if isinstance(exc, openai.APIStatusError | anthropic.APIStatusError) else None


def _is_retryable(exc: BaseException) -> bool:
    status = _status(exc)
    if status == 402:
        # OpenRouter reserves credit per request in flight, so a burst of
        # parallel agents can bounce off a balance that is actually fine.
        return "in-flight" in str(exc) or "in flight" in str(exc)
    if status is not None:
        return status in _RETRYABLE_STATUS
    return isinstance(exc, openai.APIConnectionError | anthropic.APIConnectionError | StreamCutOff)


def is_overflow(exc: BaseException) -> bool:
    """The prompt no longer fits the model's window."""
    text = str(exc).lower()
    return _status(exc) in (400, 413) and any(
        s in text for s in ("context length", "context_length", "too long", "maximum context", "context window"))


def explain(exc: BaseException) -> str:
    """An API failure in words that say what to do about it."""
    status = _status(exc)
    if status == 402:
        return "Out of credits with this provider. Top up, or pick another model with /model."
    if status in (401, 403):
        return f"The provider rejected the API key (HTTP {status}). Check it with `omega keys`."
    if status == 429:
        return "The provider is rate-limiting this key. Wait a moment, or pick another model with /model."
    return f"{type(exc).__name__}: {exc}"


def _retry_delay(attempt: int, exc: BaseException) -> float:
    if isinstance(exc, openai.APIStatusError | anthropic.APIStatusError):
        try:
            return float(exc.response.headers["retry-after"])
        except (KeyError, ValueError):
            pass
    base = LLM_RETRY_BASE_DELAY * (2.0 ** (attempt - 1))
    return base + random.uniform(0, base * 0.5)


# ---- streaming ---------------------------------------------------------------


def _backend_for(role: Role) -> Backend:
    from . import anthropic_wire, openai_wire
    native = getattr(role.provider, "type", "openai") == "anthropic"
    return anthropic_wire.stream if native else openai_wire.stream


async def _with_idle_timeout(events: AsyncIterator[StreamEvent]) -> AsyncIterator[StreamEvent]:
    it = events.__aiter__()
    while True:
        try:
            yield await asyncio.wait_for(it.__anext__(), IDLE_TIMEOUT)
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise StreamCutOff(f"no data for {IDLE_TIMEOUT:.0f}s") from None


async def _stream_with_retries(role: Role, messages: list[Message], tools: Schemas) -> AsyncIterator[StreamEvent]:
    """Retries only while nothing has been shown: after that, starting over
    would repeat text and re-run tools, so the failure has to surface."""
    for attempt in range(1, LLM_MAX_ATTEMPTS + 1):
        shown = False
        try:
            async for ev in _with_idle_timeout(_backend_for(role)(role, messages, tools)):
                shown = shown or ev[0] in ("text", "tool")
                yield ev
            return
        except _API_ERRORS as exc:
            if shown or attempt == LLM_MAX_ATTEMPTS or not _is_retryable(exc):
                raise
            yield "phase", "waiting"
            await _sleep(_retry_delay(attempt, exc))


async def stream(role: Role, messages: list[Message], tools: Schemas = None,
                 fallback: Role | None = None) -> AsyncIterator[StreamEvent]:
    """Yields text and tool calls as they complete, then one ("done", Turn).

    A tool call is yielded the moment its arguments are complete, so it can
    start running while the model is still writing the next one. If the model
    stays unavailable and nothing was shown yet, `fallback` takes over."""
    shown = False
    try:
        async for ev in _stream_with_retries(role, messages, tools):
            shown = shown or ev[0] in ("text", "tool")
            yield ev
    except _API_ERRORS as exc:
        if shown or fallback is None or is_overflow(exc):
            raise
        yield "phase", "waiting"
        yield "fallback", (role.model, fallback.model,
                           f"HTTP {_status(exc)}" if _status(exc) else type(exc).__name__)
        async for ev in _stream_with_retries(fallback, messages, tools):
            yield ev
