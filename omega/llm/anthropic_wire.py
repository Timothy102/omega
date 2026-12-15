"""Anthropic's Messages API."""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from ..config import Role
from ..session import Message
from . import Schemas, StreamEvent, ToolCall, Turn, images

# "default" picks Anthropic's recommended fallback per refusal category.
_BETAS = ["server-side-fallback-2026-07-01"]
_MAX_TOKENS = 64000
_CACHED = {"cache_control": {"type": "ephemeral"}}
_CACHED_1H = {"cache_control": {"type": "ephemeral", "ttl": "1h"}}


async def stream(role: Role, messages: list[Message], tools: Schemas) -> AsyncIterator[StreamEvent]:
    from .. import llm
    turn = Turn(model=role.model)
    calls: dict[int, ToolCall] = {}
    thinking = False
    async with llm._anthropic_client_for(role).beta.messages.stream(**_request(role, messages, tools)) as events:
        async for event in events:
            if event.type == "content_block_start":
                block = event.content_block
                now = block.type in ("thinking", "redacted_thinking")
                if now != thinking:
                    thinking = now
                    yield "phase", "thinking" if now else "streaming"
                if block.type == "tool_use":
                    calls[event.index] = ToolCall(id=block.id, name=block.name)
            elif event.type == "content_block_delta":
                delta = event.delta
                if delta.type == "thinking_delta" and delta.thinking:
                    yield "reasoning", delta.thinking
                elif delta.type == "text_delta":
                    turn.text += delta.text
                    yield "text", delta.text
                elif delta.type == "input_json_delta" and event.index in calls:
                    calls[event.index].arguments += delta.partial_json
            elif event.type == "content_block_stop" and event.index in calls:
                call = calls.pop(event.index)
                turn.tool_calls.append(call)
                yield "tool", call
        final = await events.get_final_message()
    _finish(turn, final, role)
    yield "done", turn


def _finish(turn: Turn, final: Any, role: Role) -> None:
    usage = final.usage
    turn.cached_tokens = usage.cache_read_input_tokens or 0
    turn.cache_creation_tokens = getattr(usage, "cache_creation_input_tokens", 0) or 0
    # input_tokens counts only what missed the cache.
    turn.prompt_tokens = usage.input_tokens + turn.cached_tokens + turn.cache_creation_tokens
    turn.completion_tokens = usage.output_tokens
    turn.thinking = [b.model_dump() for b in final.content if b.type in ("thinking", "redacted_thinking")]
    reason = str(final.stop_reason or "")
    turn.finish_reason = {"max_tokens": "length", "tool_use": "tool_calls"}.get(reason, reason)
    if final.stop_reason == "refusal":
        note = "\n[request declined by the model's safety classifiers"
        served_by = getattr(final, "model", "") or ""
        if served_by and served_by != role.model:
            note += f"; fallback model {served_by} was tried but also declined"
        turn.text += note + "]"


# ---- request -----------------------------------------------------------------


def _request(role: Role, messages: list[Message], tools: Schemas) -> dict[str, Any]:
    has_system = bool(messages) and messages[0].get("role") == "system"
    history = _history(messages[1:] if has_system else messages, role)
    _mark_cache(history)
    request: dict[str, Any] = {"model": role.model, "max_tokens": _MAX_TOKENS, "messages": history,
                               "betas": _BETAS, "fallbacks": "default"}
    if has_system and messages[0].get("content"):
        # Tools render before the system prompt, so this one mark caches both.
        request["system"] = [{"type": "text", "text": str(messages[0]["content"]), **_CACHED_1H}]
    if tools:
        request["tools"] = [_tool(t.get("function", t)) for t in tools]
    # Fable always thinks and rejects the setting; the others need it.
    if role.model.startswith("claude") and not role.model.startswith("claude-fable"):
        request["thinking"] = {"type": "adaptive"}
    if role.effort:
        request["output_config"] = {"effort": role.effort}
    return request


def _tool(fn: dict[str, Any]) -> dict[str, Any]:
    return {"name": fn["name"], "description": fn.get("description", ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}}}


def _mark_cache(history: list[dict[str, Any]]) -> None:
    """Mark the last two user messages. The last is what the next round reads;
    the one before covers a round with so many parallel results that the
    previous mark falls outside the 20 blocks a lookup walks back."""
    for m in [m for m in history if m["role"] == "user" and m["content"]][-2:]:
        m["content"][-1] = {**m["content"][-1], **_CACHED}


def _tool_id(tool_id: str) -> str:
    """Other providers emit ids like `read:12`, which Anthropic rejects."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", tool_id)


def _history(history: list[Message], role: Role) -> list[dict[str, Any]]:
    """Results of one round share a single user message, as the API requires."""
    out: list[dict[str, Any]] = []
    previous = ""
    for m in history:
        kind = str(m.get("role"))
        if kind == "assistant":
            out.append({"role": "assistant", "content": _assistant(m, role)})
        elif kind == "tool" and previous == "tool":
            out[-1]["content"].append(_result(m))
        elif kind == "tool":
            out.append({"role": "user", "content": [_result(m)]})
        elif kind == "user":
            out.append({"role": "user", "content": [{"type": "text", "text": str(m.get("content") or "")}]})
        previous = kind
    return out


def _assistant(m: Message, role: Role) -> list[dict[str, Any]]:
    # Thinking is signed for the model that produced it and no other.
    content = list(m.get("thinking") or []) if m.get("model") == role.model else []
    if m.get("content"):
        content.append({"type": "text", "text": str(m["content"])})
    for call in m.get("tool_calls") or []:
        try:
            arguments = json.loads(call["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            arguments = {}
        content.append({"type": "tool_use", "id": _tool_id(call["id"]), "name": call["function"]["name"],
                        "input": arguments})
    return content


def _result(m: Message) -> dict[str, Any]:
    text = str(m.get("content") or "")
    pictures = [{"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}}
                for kind, data in images.find(text)]
    return {"type": "tool_result", "tool_use_id": _tool_id(m["tool_call_id"]),
            "content": [{"type": "text", "text": text}, *pictures] if pictures else text}
