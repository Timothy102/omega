"""The left rail: start something new, see which agents are working, go back
to an earlier session."""
from __future__ import annotations

import asyncio
import re
from functools import partial

from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Static

from ... import session, subagent
from .. import format
from .activity import Row, spinner
from .transcript import age

_SHOWN = 40
_TITLE = 24
_PULL = re.compile(r"https?://github\.com/[^/\s]+/([^/\s]+)/(?:pull|issues)/(\d+)\S*")
_URL = re.compile(r"https?://(?:www\.)?(\S+)")


def title(s: session.Session) -> str:
    """The first words that say something: `backend#5229`, not
    `https://github.com/dr-e…`."""
    def short(link: re.Match[str]) -> str:
        return "/".join(link[1].rstrip("/").split("/")[-3:])
    text = _URL.sub(short, _PULL.sub(r"\1#\2 ", s.first_prompt(400))).lstrip("❯>#- ")
    return format.truncate_right(text, _TITLE)


class Rail(Vertical):
    DEFAULT_CSS = """
    Rail { width: 32; border-right: solid $rule; padding: 0 1; }
    Rail .title { text-style: dim; margin-top: 1; }
    Rail #agents { height: auto; display: none; }
    Rail #agents.-on { display: block; }
    Rail #sessions { height: 1fr; scrollbar-size-vertical: 1; }
    Rail #sessions > .-current { text-style: bold; color: $accent; }
    """

    class Open(Message):
        """A session to switch to; None starts a new one."""

        def __init__(self, session_id: str | None) -> None:
            super().__init__()
            self.session_id = session_id

    def compose(self) -> ComposeResult:
        yield Row("[$accent]+[/] New session  [dim]ctrl+n[/]", lambda: self._open(None))
        yield Static("", id="agents", classes="title")
        yield Static("Sessions", classes="title")
        yield VerticalScroll(id="sessions")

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
        listing = self.query_one("#sessions", VerticalScroll)
        async with listing.batch():
            await listing.remove_children()
            await listing.mount(*(Row(
                f"{format.esc(title(s).ljust(_TITLE))} [dim]{age(s.updated):>4}[/]", partial(self._open, s.id),
                classes="-current" if s.id == current.id else None) for s in rows))


def _task(run: subagent.Run) -> str:
    return " ".join(str(run.history[0]["content"]).split())[:20] if run.history else ""
