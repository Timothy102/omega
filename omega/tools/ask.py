"""ask_user."""
from __future__ import annotations

from typing import Any

from . import B, S, prompt_lock, tool

_QUESTION = {
    "type": "object", "required": ["question"],
    "properties": {
        "question": {**S, "description": "one short question in plain English, no internal names or jargon"},
        "options": {"type": "array", "items": {"type": "object", "required": ["label"],
                                               "properties": {"label": S, "description": S}}},
        "multi_select": B}}


@tool("ask_user", "Ask the user something only they can decide. They see one question at a time, so put each "
      "decision in its own entry instead of packing several into one. Never ask what you could look up.",
      {"questions": {"type": "array", "items": _QUESTION}}, ["questions"])
async def _ask_user(questions: list[dict[str, Any]]) -> str:
    from .. import tools
    if tools.ASK_USER is None:
        return ("error: ask_user requires an interactive session; omega is running non-interactively. "
                "State your assumption and proceed instead.")
    answers = []
    async with prompt_lock:
        for q in questions:
            reply = await tools.ASK_USER(q["question"], q.get("options") or [], bool(q.get("multi_select")))
            answers.append(reply if len(questions) == 1 else f"{q['question']}\n→ {reply}")
    return "\n\n".join(answers)
