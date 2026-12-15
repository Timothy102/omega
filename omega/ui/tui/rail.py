"""The left rail: start something new, see which agents are working, go back
to an earlier session."""
from __future__ import annotations

import asyncio
import time
from functools import partial
from itertools import groupby

from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Static

from ... import session, subagent, titles
from .. import format
from .activity import Row, spinner
from .transcript import age

_SHOWN = 40
_TITLE = 25


def _when(updated: float) -> str:
    midnight = time.mktime((*time.localtime()[:3], 0, 0, 0, 0, 0, -1))
    return next((name for name, days in (("Today", 0), ("This week", 6), ("This month", 29))
                 if updated >= midnight - days * 86400), "Older")


class Rail(Vertical):
    DEFAULT_CSS = """
    Rail { width: 34; background: $shade-1; padding: 1 1 0 1; }
    Rail .title { text-style: dim; margin-top: 1; }
    Rail #agents { height: auto; display: none; }
    Rail #agents.-on { display: block; }
    Rail #sessions { height: 1fr; scrollbar-size-vertical: 1; }
    Rail #sessions > Row { padding: 0 1; }
    Rail #sessions > .title { padding: 0 1; }
    Rail #sessions > .-current { background: $shade-3; text-style: bold; }
    """

    class Open(Message):
        """A session to switch to; None starts a new one."""

        def __init__(self, session_id: str | None) -> None:
            super().__init__()
            self.session_id = session_id

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._sessions = VerticalScroll(id="sessions")

    def compose(self) -> ComposeResult:
        yield Row(" [$accent]+[/] New session  [dim]ctrl+n[/]", lambda: self._open(None))
        yield Static("", id="agents", classes="title")
        yield self._sessions

    def on_mount(self) -> None:
        self.set_interval(0.2, self._paint_agents)

    def _open(self, session_id: str | None) -> None:
        self.post_message(self.Open(session_id))

    def _paint_agents(self) -> None:
        busy = [run for run in subagent.RUNS.values() if run.busy]
        widget = self.query_one("#agents", Static)
        widget.set_class(bool(busy), "-on")
        if busy:
            widget.update("\n".join(["Agents", *(
                f"[$accent]{spinner()}[/] {run.kind} [dim]{format.esc(_task(run))}[/]" for run in busy)]))

    async def refresh_sessions(self, current: session.Session) -> None:
        rows = [s for s in await asyncio.to_thread(session.all_sessions) if s.cwd == current.cwd][:_SHOWN]
        if current.history and current.id not in {s.id for s in rows}:
            rows.insert(0, current)
        listing = self._sessions
        if not listing.is_mounted:  # the app asks again once it is
            return
        async with listing.batch():
            await listing.remove_children()
            for name, group in groupby(rows, key=lambda s: _when(s.updated)):
                await listing.mount(Static(name, classes="title"), *(self._row(s, current) for s in group))

    def _row(self, s: session.Session, current: session.Session) -> Row:
        name = format.truncate_right(titles.of(s), _TITLE).ljust(_TITLE)
        return Row(f"{format.esc(name)} [dim]{age(s.updated):>4}[/]", partial(self._open, s.id),
                   classes="-current" if s.id == current.id else None)


def _task(run: subagent.Run) -> str:
    return run.title or (" ".join(str(run.history[0]["content"]).split())[:24] if run.history else "")
