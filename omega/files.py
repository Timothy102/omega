"""Which files a project's sessions keep coming back to."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from . import ledger, session

_TOOLS = ("read", "edit", "write")


@dataclass
class Known:
    path: Path
    sessions: set[str] = field(default_factory=set)
    edits: int = 0
    last: float = 0.0

    @property
    def weight(self) -> float:
        """Often used, changed rather than read, and lately."""
        return (len(self.sessions) + self.edits) / (1 + (time.time() - self.last) / (30 * 86400))


def library(sessions: list[session.Session], limit: int = 15) -> list[Known]:
    found: dict[Path, Known] = {}
    for s in sessions:
        for call in ledger.entries(s.history):
            if call.tool not in _TOOLS or "path" not in call.args:
                continue
            try:
                path = (Path(s.cwd) / Path(str(call.args["path"])).expanduser()).resolve()
            except (ValueError, RuntimeError):
                continue
            known = found.setdefault(path, Known(path))
            known.sessions.add(s.id)
            known.edits += call.tool != "read"
            known.last = max(known.last, s.updated)
    ranked = sorted(found.values(), key=lambda k: -k.weight)
    return [k for k in ranked if k.path.is_file()][:limit]
