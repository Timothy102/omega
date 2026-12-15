"""How full the window is, with what, and what it has cost."""
from __future__ import annotations

import asyncio
from collections import Counter

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static

from .... import compact, context, events
from ....session import Session
from ... import format
from ...meter import Meter
from ..activity import Row, target
from .parts import RunCommand, section, spark, spread, stacked

_COLOR = {"instructions": "$foreground 25%", "tool list": "$foreground 35%", "project rules": "$foreground 45%",
          "skills": "$foreground 55%", "memory": "$foreground 65%", "your messages": "$accent",
          "replies": "$foreground", "tool results": "$warning"}


class ContextTab(VerticalScroll):
    def __init__(self, sess: Session, meter: Meter, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.sess, self.meter = sess, meter
        self._tools: Counter[str] = Counter()
        self._servers: Counter[str] = Counter()
        self._fixed: dict[str, context.Parts] = {}

    def compose(self) -> ComposeResult:
        yield Static(id="window")
        yield Row("[$accent]/compact[/]  [dim]summarise it now[/]", self._compact, classes="compact")
        yield Static(id="spent")

    def _compact(self) -> None:
        self.post_message(RunCommand("/compact"))

    def use(self, sess: Session, meter: Meter) -> None:
        self.sess, self.meter = sess, meter
        self._tools.clear()
        self._servers.clear()

    def record(self, ev: events.Event) -> bool:
        if isinstance(ev, events.ToolStart):
            self._tools[ev.name] += 1
            if ev.name == "call_tool":
                self._servers[target(ev).split(":", 1)[0]] += 1
        return isinstance(ev, (events.Usage, events.Compacted))

    async def refresh_tab(self) -> None:
        mode = self.sess.mode
        if mode not in self._fixed:
            self._fixed[mode] = await asyncio.to_thread(context.fixed, mode)
        width = max(20, self.scrollable_content_region.width)
        self.query_one("#window", Static).update("\n".join(self._window(self._fixed[mode], width)))
        self.query_one(".compact").display = self.meter.context is not None
        self.query_one("#spent", Static).update("\n".join(self._spent(width)))

    def _window(self, fixed: context.Parts, width: int) -> list[str]:
        last = self.meter.context
        if last is None or not last.limit:
            return ["[dim]Fills in after the first reply.[/]"]
        num = format.fmt_num
        parts = context.scale({**fixed, **context.conversation(self.sess.history)}, last.used)
        folds = round(min(compact.FOLD_AT_TOKENS, last.limit * compact.FOLD_AT))
        ahead = (f"old results fold away at {num(folds)}" if last.used < folds
                 else f"gets summarised at {num(round(last.limit * compact.COMPACT_AT))}")
        lines = [f"[bold]{last.used / last.limit:.0%} full[/]  [dim]{num(last.used)} of {num(last.limit)}[/]",
                 stacked([(_COLOR[name], size) for name, size in parts.items()], last.limit, width),
                 f"[dim]{ahead}[/]", ""]
        for name, size in sorted(parts.items(), key=lambda p: -p[1]):
            share = f"{num(size):>6} {size / last.used:>4.0%}"
            lines.append(f"[{_COLOR[name]}]■[/] " + spread(name, share, width - 2))
        if len(self.meter.rounds) > 2:
            lines += ["", section("growth", width, f"{len(self.meter.rounds)} rounds"),
                      f"[$accent]{spark(self.meter.rounds, width)}[/]"]
        if big := context.biggest(self.sess.history):
            lines += ["", section("biggest results", width)]
            for e in big:
                call = " ".join(format.describe_call(e.tool, e.args).split())
                lines.append(spread(call, f"~{num(len(e.result) // 4)}", width))
        return [*lines, ""]

    def _spent(self, width: int) -> list[str]:
        if not self.meter.totals:
            return []
        lines = ["", section("spent", width, f"${self.meter.cost:.2f}")]
        for alias, row in sorted(self.meter.totals.items(), key=lambda r: -r[1]["prompt"]):
            price = self.meter.price(alias)
            money = "?" if price is None else f"${price:.2f}"
            sent, got = format.fmt_num(row["prompt"]), format.fmt_num(row["completion"])
            lines.append(spread(alias, f"{sent} in  {got} out  {money}", width))
        lines.append(spread("read from cache", f"{self.meter.cached:.0%}", width))
        for title, counts in (("tools used", self._tools), ("integrations", self._servers)):
            if counts:
                lines += ["", section(title, width, str(counts.total()))]
                lines += [spread(name.replace("_", " "), str(n), width) for name, n in counts.most_common(6)]
        return lines
