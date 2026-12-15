"""Chat Completions: OpenAI, OpenRouter and everything compatible."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import openai

from ..config import Role
from ..session import Message
from . import CONVERSATION, Schemas, StreamCutOff, StreamEvent, ToolCall, Turn, images

_CACHED = {"cache_control": {"type": "ephemeral"}}
# OpenRouter caches most models by itself; these need to be told where.
_NEEDS_BREAKPOINTS = ("anthropic/", "google/")
# Models that answered "no image input", learned per process.
_blind: set[str] = set()


async def stream(role: Role, messages: list[Message], tools: Schemas) -> AsyncIterator[StreamEvent]:
    from .. import llm
    request = _request(role, messages, tools)
    try:
        chunks = await llm.client_for(role).chat.completions.create(**request)
    except openai.APIStatusError as e:
        if role.model in _blind or "image" not in str(e).lower():
            raise
        _blind.add(role.model)
        chunks = await llm.client_for(role).chat.completions.create(**_request(role, messages, tools))

    turn = Turn(model=role.model)
    calls = _Calls(turn)
    reasoning: dict[int, dict[str, Any]] = {}
    thinking = False
    ended = False
    async for chunk in chunks:
        if getattr(chunk, "usage", None):
            # Arrives last, with no choices.
            _read_usage(turn, chunk.usage)
            ended = True
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        turn.finish_reason = choice.finish_reason or turn.finish_reason
        delta = choice.delta
        if not delta:
            continue
        _merge_reasoning(reasoning, getattr(delta, "reasoning_details", None))
        thought = getattr(delta, "reasoning", None) or getattr(delta, "reasoning_content", None)
        if thought:
            if not thinking:
                yield "phase", "thinking"
            thinking = True
            yield "reasoning", thought
        if delta.content:
            if thinking:
                yield "phase", "streaming"
            thinking = False
            turn.text += delta.content
            yield "text", delta.content
        for piece in delta.tool_calls or []:
            for done in calls.add(piece):
                yield "tool", done

    if not (ended or turn.finish_reason):
        raise StreamCutOff("the stream ended before the model finished")
    for done in calls.finish():
        yield "tool", done
    turn.thinking = [reasoning[i] for i in sorted(reasoning)]
    yield "done", turn


# ---- request -----------------------------------------------------------------


def _request(role: Role, messages: list[Message], tools: Schemas) -> dict[str, Any]:
    router = "openrouter" in (getattr(role.provider, "base_url", "") or "")
    request: dict[str, Any] = {"model": role.model, "messages": _wire_messages(role, messages, router),
                               "stream": True, "stream_options": {"include_usage": True}}
    if tools:
        request |= {"tools": tools, "tool_choice": "auto"}
    effort = getattr(role, "effort", None)
    if router:
        extra: dict[str, Any] = {}
        if CONVERSATION.get():
            extra["session_id"] = CONVERSATION.get()
        if effort:
            extra["reasoning"] = {"effort": effort}
        if extra:
            request["extra_body"] = extra
    elif effort:
        request["reasoning_effort"] = effort
    return request


def _wire_messages(role: Role, messages: list[Message], router: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: list[tuple[str, str]] = []
    for m in messages:
        if seen and m.get("role") != "tool":
            out.append(_image_message(seen))
            seen = []
        sent = {k: v for k, v in m.items() if k not in ("thinking", "model")}
        if router and m.get("thinking") and m.get("model") == role.model:
            sent["reasoning_details"] = m["thinking"]
        out.append(sent)
        if m.get("role") == "tool" and role.model not in _blind:
            seen += images.find(str(m.get("content") or ""))
    if seen:
        out.append(_image_message(seen))
    if router and role.model.startswith(_NEEDS_BREAKPOINTS):
        _mark_cache(out)
    return out


def _image_message(found: list[tuple[str, str]]) -> dict[str, Any]:
    """This format has no images in tool results, so they follow as a message."""
    return {"role": "user", "content": [
        {"type": "text", "text": "[the image(s) from the tool results above]"},
        *({"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}} for kind, data in found)]}


def _mark_cache(messages: list[dict[str, Any]]) -> None:
    """The system prompt, and the newest message with text to hang a mark on."""
    last = next((i for i in range(len(messages) - 1, 0, -1) if messages[i].get("content")), 0)
    for i in {0, last}:
        content = messages[i].get("content")
        if isinstance(content, str) and content:
            messages[i] = {**messages[i], "content": [{"type": "text", "text": content, **_CACHED}]}


# ---- response ----------------------------------------------------------------


def _read_usage(turn: Turn, usage: Any) -> None:
    details = getattr(usage, "prompt_tokens_details", None)
    turn.prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
    turn.completion_tokens = getattr(usage, "completion_tokens", 0) or 0
    turn.cached_tokens = getattr(details, "cached_tokens", 0) or 0
    turn.cache_creation_tokens = getattr(details, "cache_write_tokens", 0) or 0


def _merge_reasoning(into: dict[int, dict[str, Any]], details: Any) -> None:
    """Fragments share an index: text fields concatenate, the rest is last seen."""
    for d in details or []:
        merged = into.setdefault(int(d.get("index", len(into))), {})
        for key, value in d.items():
            if key in ("text", "summary", "data") and isinstance(value, str):
                merged[key] = merged.get(key, "") + value
            elif value is not None:
                merged[key] = value


class _Calls:
    """Assembles tool calls from fragments, releasing each once it is complete:
    when a later one begins, or when the stream ends."""

    def __init__(self, turn: Turn) -> None:
        self.turn = turn
        self.open: dict[int, ToolCall] = {}

    def _release(self, indexes: list[int]) -> list[ToolCall]:
        done = [self.open.pop(i) for i in indexes]
        self.turn.tool_calls += done
        return done

    def add(self, piece: Any) -> list[ToolCall]:
        done: list[ToolCall] = []
        current = self.open.get(piece.index)
        if current and piece.id and piece.id != current.id and not current.id.startswith("call_"):
            # Some providers reuse an index for the next call.
            done += self._release([piece.index])
        if piece.index not in self.open:
            done += self._release(sorted(i for i in self.open if i < piece.index))
            made = f"call_{len(self.turn.tool_calls) + len(self.open)}"
            self.open[piece.index] = ToolCall(id=piece.id or made, name="")
        call = self.open[piece.index]
        call.id = piece.id or call.id
        if piece.function:
            call.name += piece.function.name or ""
            call.arguments += piece.function.arguments or ""
        return done

    def finish(self) -> list[ToolCall]:
        if self.turn.finish_reason == "length":
            # Cut off mid-call: these arguments are half a JSON document.
            cut = [i for i, c in self.open.items() if not _parses(c.arguments)]
            names = [self.open.pop(i).name or f"index {i}" for i in cut]
            if names:
                self.turn.text += (f"\n[turn truncated by token limit; dropped incomplete "
                                   f"tool call(s): {', '.join(names)}]")
        return self._release(sorted(self.open))


def _parses(arguments: str) -> bool:
    try:
        json.loads(arguments or "{}")
        return True
    except json.JSONDecodeError:
        return False
