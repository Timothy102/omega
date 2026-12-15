"""The details panel on the right: session, git, connections. ctrl+g."""
from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.events import Click, Resize
from textual.widgets import Collapsible, ContentSwitcher, Static

from ... import events, gitlog, session
from .. import format
from ..meter import Meter
from .activity import failed, path_of, target

TAB_IDS = ["tab-session", "tab-git", "tab-connections"]
TAB_LABELS = {"tab-session": "session", "tab-git": "git", "tab-connections": "connections"}
_TAB_GAP = 3

_STATUS_COLOR = {"M": "$warning", "A": "$success", "D": "$error", "R": "$warning", "?": "dim"}

_STATE_GLYPH = {
    "connected": ("●", "$success"),
    "configured": ("○", "dim"),
    "needs_auth": ("⚠", "$warning"),
    "error": ("✗", "$error"),
    "disabled": ("⊘", "dim"),
}


def _section(title: str, width: int) -> str:
    label = title.upper()
    bar = "─" * max(1, width - len(label) - 1)
    return f"[bold]{label}[/bold] [$rule]{bar}[/$rule]"


def _rule(width: int) -> str:
    return f"[$rule]{'─' * max(1, width)}[/$rule]"


def _kv(rows: list[tuple[str, str]]) -> list[str]:
    """Aligned `label   value` lines: dim labels in one column, values in
    the next, and a value's own newlines continue under the value column."""
    if not rows:
        return []
    col = max(len(label) for label, _ in rows) + 2
    lines = []
    for label, value in rows:
        first, *rest = value.split("\n")
        lines.append(f"[dim]{label.ljust(col)}[/dim]{first}")
        lines.extend(f"{' ' * col}{line}" for line in rest)
    return lines


def _context_bar(used: int, limit: int, cells: int = 5) -> str:
    """`▰▰▱▱▱▱▱▱ 10.4k / 1.0M · 1%` -- at least one cell fills as soon as
    anything has been used, so a near-empty context window doesn't read as a
    dead bar."""
    if limit <= 0:
        return f"{'▱' * cells} {format.fmt_num(used)} / –"
    pct = used / limit
    filled = max(1, round(pct * cells)) if used > 0 else 0
    filled = min(cells, filled)
    bar = "▰" * filled + "▱" * (cells - filled)
    return f"{bar} {format.fmt_num(used)} / {format.fmt_num(limit)} · {pct * 100:.0f}%"


def _files_block(files: dict[str, set[str]], limit: int = 15) -> str:
    if not files:
        return "[dim](none)[/dim]"
    rows = []
    for path, kinds in list(files.items())[:limit]:
        mark = "".join(sorted(kinds)).ljust(2)
        color = "$warning" if "W" in kinds else "$accent"
        rows.append(f"[{color}]{mark}[/{color}] {format.esc(path)}")
    more = len(files) - limit
    text = "\n".join(rows)
    if more > 0:
        text += f"\n[dim]+{more} more[/dim]"
    return text


class SessionTab(VerticalScroll):
    """Model, money, files touched, memory: what this session has used."""

    def __init__(self, sess: session.Session, meter: Meter, touched: set[str], id: str | None = None) -> None:
        super().__init__(id=id)
        self.sess, self.meter, self._touched = sess, meter, touched
        self._body = Static("")
        self._model = ""
        self._tools: Counter[str] = Counter()
        self._files: dict[str, set[str]] = {}
        self._opening: dict[str, tuple[str, str]] = {}  # call id -> path, R or W, until it succeeds
        self._servers: set[str] = set()

    def compose(self) -> ComposeResult:
        yield self._body

    def on_mount(self) -> None:
        self.paint()

    def on_resize(self, _event: Resize) -> None:
        self.paint()

    def record(self, ev: events.Event) -> None:
        match ev:
            case events.ModelUsed(alias=alias, model=model, subagent_id=None):
                self._model = f"[bold]{format.esc(alias or model)}[/]  [dim]{format.esc(model)}[/]"
            case events.ToolStart(name=name):
                self._tools[name] += 1
                if name in ("read", "write", "edit"):
                    self._opening[ev.call_id] = (path_of(ev), "R" if name == "read" else "W")
                elif name == "call_tool":
                    self._servers.add(target(ev).split(":", 1)[0])
            case events.ToolEnd():
                opened = self._opening.pop(ev.call_id, None)
                if opened and not failed(ev):
                    self._files.setdefault(opened[0], set()).add(opened[1])
                    if opened[1] == "W":
                        self._touched.add(str((Path(self.sess.cwd) / Path(opened[0]).expanduser()).resolve()))
            case events.Usage():
                pass
            case _:
                return
        self.paint()

    def paint(self) -> None:
        width, last = self.size.width or 28, self.meter.context
        memory = (self._tools["recall"], self._tools["remember"] + self._tools["supersede"] + self._tools["link"])
        rows = [("model", self._model or "[dim]not used yet[/]"),
                ("context", _context_bar(last.used if last else 0, last.limit if last else 0)),
                ("cost", f"${self.meter.cost:.2f}  [dim]{self.meter.cached:.0%} of input cached[/]"),
                ("memory", f"{memory[0]} read · {memory[1]} saved"),
                ("tools", str(self._tools.total()))]
        if self._servers:
            rows.append(("mcp", format.esc(", ".join(sorted(self._servers)))))
        self._body.update("\n".join([*_kv(rows), "", _section("files", width), _files_block(self._files)]))


class _ChangeRow(Static, can_focus=True):
    """One `git status` row: focusable, opens the file's diff on enter/click."""

    DEFAULT_CSS = """
    _ChangeRow { height: 1; }
    _ChangeRow:focus { text-style: underline; }
    """
    BINDINGS = [Binding("enter", "activate", show=False)]

    def __init__(self, repo: gitlog.Repo, change: gitlog.Change, touched: bool) -> None:
        color = _STATUS_COLOR.get(change.status, "dim")
        counts = ""
        if change.status == "M" and (change.added or change.removed):
            counts = f"  [dim]+{change.added} −{change.removed}[/dim]"
        elif change.status == "A" and change.added:
            counts = f"  [dim]+{change.added}[/dim]"
        mark = " [$accent]●[/$accent]" if touched else ""
        super().__init__(f"[{color}]{change.status}[/{color}]  {format.esc(change.path)}{counts}{mark}")
        self.repo = repo
        self.path = change.path

    def on_click(self, event: Click) -> None:
        self.action_activate()

    def action_activate(self) -> None:
        from .modals import DiffScreen
        self.app.push_screen(DiffScreen(self.repo, self.path))


class GitTab(VerticalScroll):
    def __init__(self, cwd: str, *, touched: set[str] | None = None, id: str | None = None) -> None:
        super().__init__(id=id)
        self._cwd = cwd
        self._touched = touched if touched is not None else set()

    def on_mount(self) -> None:
        self.mount(Static("[dim]loading…[/dim]"))
        self.refresh_repos()

    def refresh_repos(self) -> None:
        self.run_worker(self._load(), exclusive=True)

    def _is_touched(self, repo: gitlog.Repo, path: str) -> bool:
        return str((repo.path / path).resolve()) in self._touched

    async def _load(self) -> None:
        repos = await gitlog.discover_repos_async(Path(self._cwd))
        await self.remove_children()
        if not repos:
            self.mount(Static(f"[dim]no git repositories under {format.esc(self._cwd)}[/dim]"))
            return
        for i, repo in enumerate(repos):
            if i:
                self.mount(Static(""))
            await self._mount_repo(repo)

    async def _mount_repo(self, repo: gitlog.Repo) -> None:
        changes = await gitlog.working_tree_async(repo)
        commits = await gitlog.recent_commits_async(repo, limit=10)
        width = self.size.width or 28
        dirty = "  [$warning]●[/] [dim]dirty[/dim]" if repo.dirty else ""
        self.mount(Static(f"[bold]{format.esc(repo.name)}[/bold]  "
                          f"[dim]{format.esc(repo.branch)}[/dim]{dirty}"))
        self.mount(Static(_section("changes", width)))
        if not changes:
            self.mount(Static("[dim]  (clean)[/dim]"))
        else:
            for change in changes:
                self.mount(_ChangeRow(repo, change, touched=self._is_touched(repo, change.path)))
        history_body = "\n".join(
            f"[$accent]{format.esc(c.short_sha)}[/$accent]  "
            f"[dim]{format.esc(c.age)}  {format.esc(c.subject)}[/dim]" for c in commits
        ) or "[dim](no commits)[/dim]"
        self.mount(Collapsible(Static(history_body), title="HISTORY", collapsed=True))


class ConnectionsTab(VerticalScroll):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._header = Static("")
        self._body = Static("[dim]loading…[/dim]")

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._body

    def on_mount(self) -> None:
        self.refresh_status()

    def refresh_status(self) -> None:
        self._header.update(_section("connections", self.size.width or 28))
        self.run_worker(self._load(), exclusive=True)

    async def _load(self) -> None:
        from ... import mcp
        try:
            statuses = await asyncio.to_thread(mcp.status)
        except Exception:
            self._body.update("[dim]no integrations connected[/dim]")
            return
        if not statuses:
            self._body.update("[dim]no integrations connected[/dim]")
            return
        lines = []
        for name, st in sorted(statuses.items()):
            glyph, color = _STATE_GLYPH.get(st.state, ("●", "dim"))
            bits = [f"[{color}]{glyph}[/{color}] {format.esc(name)}"]
            if st.state == "connected":
                bits.append(f"[dim]{st.tools} tools[/dim]")
                if st.last_used:
                    bits.append(f"[dim]· used {format.relative_age(time.time() - st.last_used)} ago[/dim]")
            elif st.state == "configured":
                bits.append("[dim]connects on first use[/dim]")
            elif st.state == "needs_auth":
                bits.append("[dim]sign in with /mcp[/dim]")
            elif st.state == "error":
                bits.append(f"[dim]{format.esc((st.error or '')[:60])}[/dim]")
            lines.append("  ".join(bits))
        self._body.update("\n".join(lines))


class _TabStrip(Static):
    """The panel's own flat tab row -- `SESSION  GIT  CONNECTIONS` with the
    active one in bold. Click a label to switch."""

    DEFAULT_CSS = """
    _TabStrip { height: 2; }
    """

    def __init__(self, on_pick: Callable[[str], None]) -> None:
        super().__init__()
        self._active = TAB_IDS[0]
        self._spans: list[tuple[int, int, str]] = []
        self._on_pick = on_pick

    def set_active(self, tab_id: str) -> None:
        self._active = tab_id
        self._repaint()

    def on_mount(self) -> None:
        self._repaint()

    def on_resize(self, event: Resize) -> None:
        self._repaint()

    def on_click(self, event: Click) -> None:
        for start, end, tab_id in self._spans:
            if start <= event.x < end:
                self._on_pick(tab_id)
                return

    def _repaint(self) -> None:
        width = self.size.width or 28
        parts, self._spans, x = [], [], 0
        for tab_id in TAB_IDS:
            label = TAB_LABELS[tab_id].upper()
            style = "bold" if tab_id == self._active else "dim"
            parts.append(f"[{style}]{label}[/{style}]")
            self._spans.append((x, x + len(label), tab_id))
            x += len(label) + _TAB_GAP
        self.update((" " * _TAB_GAP).join(parts) + "\n" + _rule(width))


class Sidebar(Container):
    DEFAULT_CSS = """
    Sidebar { width: 40; background: $background; padding: 1 1 0 1; }
    Sidebar ContentSwitcher { height: 1fr; margin-top: 1; }
    """

    def __init__(self, sess: session.Session, meter: Meter, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._touched: set[str] = set()
        self._session = SessionTab(sess, meter, self._touched, id=TAB_IDS[0])
        self._git = GitTab(sess.cwd, touched=self._touched, id=TAB_IDS[1])
        self._connections = ConnectionsTab(id=TAB_IDS[2])
        self._strip = _TabStrip(self._pick)

    def compose(self) -> ComposeResult:
        yield self._strip
        with ContentSwitcher(initial=TAB_IDS[0]):
            yield self._session
            yield self._git
            yield self._connections

    def _pick(self, tab_id: str) -> None:
        self.query_one(ContentSwitcher).current = tab_id
        self._strip.set_active(tab_id)

    async def use(self, sess: session.Session, meter: Meter) -> None:
        self._touched.clear()
        await self._session.remove()
        self._session = SessionTab(sess, meter, self._touched, id=TAB_IDS[0])
        await self.query_one(ContentSwitcher).mount(self._session)
        self._pick(TAB_IDS[0])

    def record(self, ev: events.Event) -> None:
        self._session.record(ev)
        if isinstance(ev, events.ToolEnd) and ev.name in ("find_tools", "call_tool"):
            self._connections.refresh_status()

    def refresh_git(self) -> None:
        if self.display:
            self._git.refresh_repos()
            self._connections.refresh_status()
