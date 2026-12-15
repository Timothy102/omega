"""What happens after the model says it is done with a change: run the
project's checks, then have another model read the diff. Either can send the
turn back for another pass."""
from __future__ import annotations

import asyncio
import os

from . import checkpoint, events, subagent, tools, verify
from .config import Config
from .session import Message

MAX_FIXES = 2
REVIEW_MIN_LINES = 30


class Finisher:
    def __init__(self, cfg: Config, turn_number: int, emit: events.Emit) -> None:
        self.cfg, self.turn, self.emit = cfg, turn_number, emit
        self.fixes = 0
        self.reviewed = False
        self.checked_diff = ""

    async def feedback(self, history: list[Message]) -> tuple[str, str]:
        """(message that reopens the turn, note to append to the answer)."""
        if tools.SESSION_ID is None:
            return "", ""
        diff = await asyncio.to_thread(checkpoint.diff, tools.SESSION_ID, since_turn=self.turn)
        # Judged by what is on disk. Guessing from command text counted every
        # `2>&1` as an edit and ran the test suite after plain questions.
        if not _changed_lines(diff) or diff == self.checked_diff:
            return "", ""
        self.checked_diff = diff
        failures = await self._verify()
        if failures and self.fixes < MAX_FIXES:
            self.fixes += 1
            return (f"{failures}\n\nFix this if your change caused it. If it was already failing or is "
                    f"unrelated, leave it and say so."), ""
        if failures:
            return "", f"\n\n[verification] still failing after {MAX_FIXES} fix attempt(s):\n{failures}"
        return await self._review(history, diff), ""

    async def _verify(self) -> str:
        checks = verify.resolve(os.getcwd(), self.cfg.verify_checks) if self.cfg.verify_auto else []
        if not checks:
            return ""
        self.emit(events.Phase("verifying"))
        results = await asyncio.to_thread(verify.run, checks, os.getcwd())
        self.emit(events.Verified(results_summary=verify.summarize(results), ok=all(r.ok for r in results)))
        return "\n\n".join(f"[verification] {r.check.name}: exit {r.exit_code}\n{r.tail}"
                           for r in results if not r.ok)

    async def _review(self, history: list[Message], diff: str) -> str:
        if not self.cfg.review_auto or self.reviewed or _changed_lines(diff) <= REVIEW_MIN_LINES:
            return ""
        self.reviewed = True
        request = next((str(m["content"]) for m in reversed(history)
                        if m.get("role") == "user" and not str(m.get("content")).startswith("[")), "")
        verdict = await subagent.review(self.cfg, request, diff, self.emit)
        ok = verdict.strip().upper().startswith("OK") or verdict.startswith("error:")
        return "" if ok else f"[review] {verdict}\n\nFix what is right in this review and ignore what is not."


def _changed_lines(diff: str) -> int:
    return sum(line.startswith(("+", "-")) and not line.startswith(("+++", "---")) for line in diff.splitlines())
