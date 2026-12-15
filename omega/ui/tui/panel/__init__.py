"""The panel on the right, ctrl+g: context, files, memory, git. Tabs hear every
event but only draw while someone is looking."""
from __future__ import annotations

from collections.abc import Callable

from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.events import Click, Resize
from textual.widgets import ContentSwitcher, Static

from .... import events, session
from ...meter import Meter
from .context import ContextTab
from .files import FilesTab
from .git import GitTab
from .memory import MemoryTab

TABS = ("context", "files", "memory", "git")
_GAP = 3


class _Strip(Static):
    DEFAULT_CSS = "_Strip { height: 2; }"

    def __init__(self, pick: Callable[[str], None]) -> None:
        super().__init__()
        self._pick, self.active = pick, TABS[0]

    def paint(self) -> None:
        names = (" " * _GAP).join(f"[{'bold $accent' if t == self.active else 'dim'}]{t}[/]" for t in TABS)
        self.update(f"{names}\n[$rule]{'─' * max(1, self.size.width)}[/]")

    def on_resize(self, _event: Resize) -> None:
        self.paint()

    def on_click(self, event: Click) -> None:
        end = 0
        for tab in TABS:
            end += len(tab) + _GAP
            if event.x < end:
                self._pick(tab)
                return


class Details(Vertical):
    DEFAULT_CSS = """
    Details { width: 46; padding: 1 2 0 1; }
    Details ContentSwitcher { height: 1fr; margin-top: 1; }
    Details VerticalScroll { scrollbar-size-vertical: 1; scrollbar-gutter: stable; }
    """

    def __init__(self, sess: session.Session, meter: Meter, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._window = ContextTab(sess, meter, id="context")
        self._files = FilesTab(sess, id="files")
        self._memory = MemoryTab(sess.cwd, id="memory")
        self._git = GitTab(sess.cwd, id="git")
        self._strip = _Strip(self.pick)

    def compose(self) -> ComposeResult:
        yield self._strip
        with ContentSwitcher(initial=TABS[0]):
            yield self._window
            yield self._files
            yield self._memory
            yield self._git

    @property
    def memory(self) -> MemoryTab:
        return self._memory

    @property
    def active(self) -> str:
        return self._strip.active

    def pick(self, tab: str) -> None:
        self._strip.active = tab
        self._strip.paint()
        self.query_one(ContentSwitcher).current = tab
        self.redraw()

    def use(self, sess: session.Session, meter: Meter, past: list[events.Event]) -> None:
        self._window.use(sess, meter)
        self._files.use(sess)
        self._memory.use(sess.cwd)
        for ev in past:
            self.record(ev, quiet=True)
        self.redraw()

    def record(self, ev: events.Event, quiet: bool = False) -> None:
        for name, tab in (("context", self._window), ("files", self._files), ("memory", self._memory)):
            if tab.record(ev) and name == self.active and not quiet:
                self.redraw()

    def redraw(self) -> None:
        if self.display and self.is_mounted:
            # After layout: what a tab draws depends on how wide it came out.
            self.call_after_refresh(self._draw)

    @work(group="tab", exclusive=True, exit_on_error=False)
    async def _draw(self) -> None:
        tabs: dict[str, ContextTab | FilesTab | MemoryTab | GitTab] = {
            "context": self._window, "files": self._files, "memory": self._memory, "git": self._git}
        await tabs[self.active].refresh_tab()

    def on_resize(self, _event: Resize) -> None:
        self.redraw()
