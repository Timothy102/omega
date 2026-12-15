"""Tokens and money spent in a session, per model, agents included."""
from __future__ import annotations

from .. import events
from ..eval import prices
from . import format

Totals = dict[str, dict[str, int]]


class Meter:
    def __init__(self, totals: Totals | None = None) -> None:
        self.totals: Totals = totals or {}
        self.context: events.Usage | None = None  # the main agent's latest round

    def add(self, ev: events.Usage) -> None:
        row = self.totals.setdefault(ev.alias or "?",
                                     {"prompt": 0, "completion": 0, "cache_read": 0, "cache_write": 0})
        row["prompt"] += ev.prompt_tokens
        row["completion"] += ev.completion_tokens
        row["cache_read"] += ev.cache_read
        row["cache_write"] += ev.cache_write
        if ev.subagent_id is None:
            self.context = ev

    @staticmethod
    def _price(alias: str, row: dict[str, int]) -> float | None:
        return prices.estimate_cost(alias, row["prompt"], row["completion"], row["cache_read"], row["cache_write"])

    @property
    def cost(self) -> float:
        return sum(self._price(alias, row) or 0.0 for alias, row in self.totals.items())

    @property
    def cached(self) -> float:
        """Share of all input that came from the cache."""
        sent = sum(row["prompt"] for row in self.totals.values())
        return sum(row["cache_read"] for row in self.totals.values()) / sent if sent else 0.0

    def report(self) -> str:
        if not self.totals:
            return "nothing spent yet"
        lines = []
        for alias, row in sorted(self.totals.items()):
            price = self._price(alias, row)
            lines.append(f"{alias}: {format.fmt_num(row['prompt'])} in ({format.fmt_num(row['cache_read'])} cached), "
                         f"{format.fmt_num(row['completion'])} out · "
                         f"{'price unknown' if price is None else f'${price:.4f}'}")
        return "\n".join([*lines, f"total: ${self.cost:.4f}"])
