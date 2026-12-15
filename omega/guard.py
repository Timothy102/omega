"""Stops a model repeating a call that keeps failing the same way."""
from __future__ import annotations

import json

from .llm import ToolCall

WARN_AT = 2
BLOCK_AT = 3
# A shell command may fail twice for honest reasons: a port not free yet, a
# service still starting.
BLOCK_BASH_AT = 4

_NOTE = ("\n[harness] this exact call has failed {n} times with the same error. Do not retry it unchanged: "
         "read the error, change the arguments, try a different tool, or ask the user.")


class RepeatGuard:
    def __init__(self) -> None:
        self._fails: dict[tuple[str, str], list[str]] = {}

    @staticmethod
    def _key(call: ToolCall) -> tuple[str, str]:
        try:
            return call.name, json.dumps(call.args(), sort_keys=True, default=str)
        except ValueError:
            return call.name, call.arguments

    def blocked(self, call: ToolCall) -> tuple[str, int] | None:
        """(message, failures) if this call should not run again."""
        fails = self._fails.get(self._key(call), [])
        if len(fails) < (BLOCK_BASH_AT if call.name == "bash" else BLOCK_AT) - 1:
            return None
        return (f"error: blocked — identical call already failed {len(fails)} times: {fails[-1]}. "
                f"Change the arguments or ask the user."), len(fails)

    def record(self, call: ToolCall, result: str, failed: bool) -> str:
        """Note the outcome; returns the result, with a warning if it repeats."""
        key = self._key(call)
        if not failed:
            self._fails.pop(key, None)
            return result
        reason = result[:200]
        streak = self._fails.setdefault(key, [])
        if streak and streak[-1] != reason:
            streak.clear()
        streak.append(reason)
        return result + _NOTE.format(n=len(streak)) if len(streak) >= WARN_AT else result
