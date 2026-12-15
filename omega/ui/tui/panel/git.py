"""What changed in the working tree, and the last commits."""
from __future__ import annotations

from pathlib import Path

from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.events import Click
from textual.widgets import Collapsible, Static

from .... import gitlog
from ... import format
from .parts import section

_STATUS_COLOR = {"M": "$warning", "A": "$success", "D": "$error", "R": "$warning", "?": "dim"}


class _ChangeRow(Static, can_focus=True):
    """One `git status` row: focusable, opens the file's diff on enter/click."""

    DEFAULT_CSS = """
    _ChangeRow { height: 1; }
    _ChangeRow:focus { text-style: underline; }
    """
    BINDINGS = [Binding("enter", "activate", show=False)]

    def __init__(self, repo: gitlog.Repo, change: gitlog.Change) -> None:
        color = _STATUS_COLOR.get(change.status, "dim")
        counts = ""
        if change.status == "M" and (change.added or change.removed):
            counts = f"  [dim]+{change.added} −{change.removed}[/dim]"
        elif change.status == "A" and change.added:
            counts = f"  [dim]+{change.added}[/dim]"
        super().__init__(f"[{color}]{change.status}[/{color}]  {format.esc(change.path)}{counts}")
        self.repo = repo
        self.path = change.path

    def on_click(self, event: Click) -> None:
        self.action_activate()

    def action_activate(self) -> None:
        from ..modals import DiffScreen
        self.app.push_screen(DiffScreen(self.repo, self.path))


class GitTab(VerticalScroll):
    def __init__(self, cwd: str, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._cwd = cwd

    def on_mount(self) -> None:
        self.mount(Static("[dim]looking for repositories…[/]"))

    async def refresh_tab(self) -> None:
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
        width = max(20, self.scrollable_content_region.width)
        dirty = "  [$warning]●[/] [dim]dirty[/dim]" if repo.dirty else ""
        self.mount(Static(f"[bold]{format.esc(repo.name)}[/bold]  "
                          f"[dim]{format.esc(repo.branch)}[/dim]{dirty}"))
        self.mount(Static(section("changes", width)))
        if not changes:
            self.mount(Static("[dim]  (clean)[/dim]"))
        else:
            for change in changes:
                self.mount(_ChangeRow(repo, change))
        history_body = "\n".join(
            f"[$accent]{format.esc(c.short_sha)}[/$accent]  "
            f"[dim]{format.esc(c.age)}  {format.esc(c.subject)}[/dim]" for c in commits
        ) or "[dim](no commits)[/dim]"
        self.mount(Collapsible(Static(history_body), title="HISTORY", collapsed=True))
