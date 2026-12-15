"""One exact line per tool call, derived from history.

Used when history is compacted: a summary is good at intent and bad at detail,
and without the record an agent repeats work it has already done. It is not put
in the prompt while the calls themselves are still in view."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from . import tools
from .session import Message
from .ui import format

LINE_CHARS = 300


@dataclass(frozen=True)
class Entry:
    tool: str
    args: dict[str, Any]
    result: str
    call_id: str

    def line(self) -> str:
        described = format.describe_call(self.tool, self.args).removeprefix(self.tool).strip()
        _, artifact = tools.offload_info(self.result)
        line = " ".join(f"{self.tool}({described or json.dumps(self.args, default=str)}) → {self.result}".split())
        line = line if len(line) <= LINE_CHARS else line[:LINE_CHARS - 1] + "…"
        return f"- {line}" + (f" [artifact {artifact}]" if artifact and artifact not in line else "")


def entries(history: list[Message]) -> list[Entry]:
    calls = {c["id"]: c["function"] for m in history for c in m.get("tool_calls") or []}
    out = []
    for m in history:
        fn = calls.get(m.get("tool_call_id")) if m.get("role") == "tool" else None
        if fn is None:
            continue
        try:
            args = dict(json.loads(fn.get("arguments") or "{}"))
        except (ValueError, TypeError):
            args = {}
        out.append(Entry(fn["name"], args, str(m.get("content") or ""), m["tool_call_id"]))
    return out
