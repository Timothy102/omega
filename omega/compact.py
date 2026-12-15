"""Keeping a long conversation inside the window, gentlest step first.

1. fold:    old tool results become one-line stubs pointing at saved files.
            Nothing is lost.
2. compact: old rounds become a written summary plus the exact ledger of what
            was called. The reasoning is lost.

Both rewrite the cached prefix, which costs a full-price round, so each waits
for real pressure and then frees a lot at once."""
from __future__ import annotations

import json
from typing import cast

from . import artifacts, ledger, llm, prompts, tools
from .config import Config
from .llm import Turn
from .session import Message

COMPACT_AT = 0.75
KEEP_LAST = 12

FOLD_AT_TOKENS = 100_000
FOLD_AT = 0.4          # of the window, when that is smaller
FOLD_MIN_SHARE = 0.25  # not worth a cache rewrite for less
FOLD_KEEP_LAST = 16
FOLD_MIN_CHARS = 1_000
FOLDED = "[earlier result, folded]"

_SUMMARY_INPUT_CHARS = 120_000


def estimate_tokens(messages: list[Message]) -> int:
    return sum(len(json.dumps(m)) for m in messages) // 4


def safe_split(history: list[Message], keep_last: int) -> int:
    """Where to cut so no tool result loses the call it answers: anywhere but
    in front of a `tool` message. 0 means there is nowhere."""
    for i in range(max(0, len(history) - keep_last), 0, -1):
        if history[i].get("role") != "tool":
            return i
    return 0


def _drop_thinking(history: list[Message]) -> None:
    """Signed reasoning is bound to the exact text before it, which changed."""
    for m in history:
        m.pop("thinking", None)


def fold(history: list[Message], used: int, limit: int) -> str | None:
    if tools.SESSION_ID is None or used < min(FOLD_AT_TOKENS, limit * FOLD_AT):
        return None
    skills = {e.call_id for e in ledger.entries(history) if e.tool == "skill"}
    stale = [m for m in history[:-FOLD_KEEP_LAST]
             if m.get("role") == "tool" and m["tool_call_id"] not in skills
             and len(str(m.get("content"))) > FOLD_MIN_CHARS]
    freed = sum(len(str(m["content"])) for m in stale) // 4
    if freed < used * FOLD_MIN_SHARE:
        return None
    for m in stale:
        text = str(m["content"])
        _, artifact = tools.offload_info(text)
        artifact = artifact or artifacts.save(tools.SESSION_ID, text, kind="folded")
        m["content"] = (f"{FOLDED} {' '.join(text.split())[:120]} … saved as artifact {artifact} — "
                        f"fetch_result({artifact}) or grep {artifacts.path(tools.SESSION_ID, artifact)}")
    _drop_thinking(history)
    return f"folded {len(stale)} old results (~{freed // 1000}k tokens)"


async def compact(cfg: Config, history: list[Message], keep_last: int = KEEP_LAST) -> str | None:
    """Replace all but the recent messages, in place. None if it could not."""
    cut = safe_split(history, keep_last)
    if cut == 0:
        return None
    older, recent = history[:cut], history[cut:]
    transcript = "\n\n".join(f"[{m.get('role')}] {str(m['content'])[:1500]}" for m in older if m.get("content"))
    summary = ""
    async for kind, payload in llm.stream(
            cfg.role("compact" if "compact" in cfg.roles else "main"),
            [{"role": "system", "content": prompts.COMPACT},
             {"role": "user", "content": tools.truncate(transcript, _SUMMARY_INPUT_CHARS)}]):
        if kind == "done":
            summary = cast(Turn, payload).text
    if not summary.strip():
        return None

    calls = ledger.entries(older)
    skills = [e.result for e in calls if e.tool == "skill" and not tools.is_error_result(e.result)]
    note = "\n\n".join([
        "[Summary of earlier conversation]", summary,
        "[Action ledger: already done, do not repeat; read a result back by its artifact id]",
        "\n".join(e.line() for e in calls) or "(no tool calls)",
        *(["[Skills still in force]", *dict.fromkeys(skills)] if skills else [])])
    _drop_thinking(recent)
    history[:] = [{"role": "user", "content": note}, *recent]
    return f"compacted {len(older)} messages → summary"


async def relieve(cfg: Config, history: list[Message], used: int, limit: int) -> str | None:
    """Take whichever step the pressure calls for; returns what was done."""
    if limit <= 0:
        return None
    return fold(history, used, limit) or (await compact(cfg, history) if used >= limit * COMPACT_AT else None)
