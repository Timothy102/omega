"""The one live line above the composer: what is happening, for how long, and
how to stop it."""
from __future__ import annotations

import time

from textual.widgets import Static

from .. import format
from .activity import spinner

_VERB = {"waiting": "Thinking", "thinking": "Thinking", "streaming": "Writing", "tools": "Working",
         "verifying": "Checking the changes"}


class LiveStatus(Static):
    DEFAULT_CSS = """
    LiveStatus { height: 1; display: none; margin-bottom: 1; padding: 0 2; text-wrap: nowrap; text-overflow: ellipsis; }
    LiveStatus.-on { display: block; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._phase = "idle"
        self._since = 0.0
        self._thought = ""

    def on_mount(self) -> None:
        self._timer = self.set_interval(0.1, self._paint, pause=True)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._since

    def phase(self, state: str) -> None:
        if self._phase == "idle":
            self._since = time.monotonic()
        if state in ("waiting", "streaming", "tools"):
            self._thought = ""
        self._phase = state
        self.set_class(state != "idle", "-on")
        (self._timer.pause if state == "idle" else self._timer.resume)()
        self._paint()

    def thinking(self, text: str) -> None:
        self._thought = (self._thought + text)[-400:]

    def _paint(self) -> None:
        # The last full line of thought reads better than a tail cut mid-word.
        thought = next((line.strip(" *#") for line in reversed(self._thought.splitlines()) if line.strip(" *#")), "")
        tail = f"  {format.esc(thought)}" if thought else ""
        self.update(f"[$accent]{spinner()} {_VERB.get(self._phase, 'Working')}[/] "
                    f"[dim]{self.elapsed:.0f}s · esc to stop{tail}[/]")
