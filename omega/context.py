"""What is filling the context window, and what is worth clearing out."""
from __future__ import annotations

import json

from . import instructions, ledger, loop, memory, prompts, skills, tools
from .compact import FOLDED
from .session import Message

Parts = dict[str, int]  # name -> characters


def fixed(mode: str) -> Parts:
    """What is sent before the conversation starts."""
    system, allowed = loop.MODES[mode]
    # Not `context()` itself: its first caller decides what the cache holds,
    # and that has to be a turn.
    whole = len(system) + len(prompts.context.__wrapped__())
    own = {"project rules": len(instructions.system_block()), "skills": len(skills.system_block()),
           "memory": len(memory.preamble())}
    return {"instructions": max(0, whole - sum(own.values())),
            "tool list": len(json.dumps(tools.schemas(allowed))), **own}


def conversation(history: list[Message]) -> Parts:
    out = {"your messages": 0, "replies": 0, "tool results": 0}
    name = {"user": "your messages", "assistant": "replies", "tool": "tool results"}
    for m in history:
        if m.get("role") in name:
            out[name[m["role"]]] += len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or ""))
    return out


def scale(parts: Parts, used: int) -> Parts:
    """Characters to tokens, made to add up to what the provider counted."""
    total = sum(parts.values()) or 1
    return {name: round(size * used / total) for name, size in parts.items() if size}


def biggest(history: list[Message], limit: int = 5) -> list[ledger.Entry]:
    """The tool results taking the most room."""
    kept = [e for e in ledger.entries(history) if not e.result.startswith(FOLDED)]
    return sorted(kept, key=lambda e: -len(e.result))[:limit]
