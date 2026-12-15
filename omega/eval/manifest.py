from dataclasses import dataclass
from typing import Any

from .. import compact, events
from ..session import Message


@dataclass(frozen=True)
class ToolCallRecord:
    name: str
    duration_s: float
    result_chars: int

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "duration_s": round(self.duration_s, 3),
                "result_chars": self.result_chars}


@dataclass(frozen=True)
class RoundRecord:
    index: int
    prompt_tokens: int | None
    completion_tokens: int | None
    cache_tokens: int
    estimated_tokens: int
    tool_calls: tuple[ToolCallRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index, "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens, "cache_tokens": self.cache_tokens,
            "estimated_tokens": self.estimated_tokens,
            "tool_calls": [c.to_dict() for c in self.tool_calls],
        }


@dataclass(frozen=True)
class DriftPoint:
    round: int
    estimated: int
    actual: int

    @property
    def drift(self) -> int:
        return self.actual - self.estimated

    @property
    def drift_pct(self) -> float | None:
        return (self.drift / self.actual) if self.actual else None

    def to_dict(self) -> dict[str, Any]:
        return {"round": self.round, "estimated": self.estimated, "actual": self.actual,
                "drift": self.drift, "drift_pct": self.drift_pct}


@dataclass(frozen=True)
class ContextManifest:
    rounds: tuple[RoundRecord, ...]
    system_chars: int
    drift: tuple[DriftPoint, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rounds": [r.to_dict() for r in self.rounds],
            "system_chars": self.system_chars,
            "drift": [d.to_dict() for d in self.drift],
        }


def build_manifest(evs: list[events.Event], system: str, schemas: list[dict[str, Any]],
                   initial_history: list[Message], final_history: list[Message]) -> ContextManifest:
    """Per-round telemetry from the events a run emitted plus the history it
    built: each round appends one assistant message and one per tool call."""
    overhead = compact.estimate_tokens([{"role": "system", "content": system}, *schemas])
    rounds: list[RoundRecord] = []
    sent = len(initial_history)
    calls: list[ToolCallRecord] = []
    for ev in evs:
        if isinstance(ev, events.ToolEnd):
            calls.append(ToolCallRecord(ev.name, ev.duration_s, ev.result_chars))
        elif isinstance(ev, events.Usage) and ev.subagent_id is None:
            estimated = overhead + compact.estimate_tokens(final_history[:sent])
            rounds.append(RoundRecord(len(rounds), ev.prompt_tokens, ev.completion_tokens, ev.cache_read,
                                      estimated, tuple(calls)))
            sent += 1 + len(calls)
            calls = []
    drift = tuple(DriftPoint(r.index, r.estimated_tokens, r.prompt_tokens) for r in rounds if r.prompt_tokens)
    return ContextManifest(tuple(rounds), len(system), drift)
