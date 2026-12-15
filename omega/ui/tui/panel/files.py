"""Every file this session touched, then the ones this project's sessions
keep coming back to. Opening one shows its changes, or the file."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from textual.containers import VerticalScroll
from textual.widgets import Static

from .... import checkpoint, events, files, session
from ... import format
from ..activity import Row, changes, failed, path_of
from ..modals import DiffScreen, FileScreen
from .parts import Mention, section


@dataclass
class _Use:
    reads: int = 0
    edits: int = 0
    added: int = 0
    removed: int = 0


class FilesTab(VerticalScroll):
    def __init__(self, sess: session.Session, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.use(sess)

    def use(self, sess: session.Session) -> None:
        self.sess = sess
        self.touched: dict[Path, _Use] = {}
        self._opening: dict[str, events.ToolStart] = {}  # until the call succeeds
        self._library: list[files.Known] | None = None

    def record(self, ev: events.Event) -> bool:
        if isinstance(ev, events.ToolStart) and ev.name in ("read", "edit", "write"):
            self._opening[ev.call_id] = ev
        elif isinstance(ev, events.ToolEnd) and (start := self._opening.pop(ev.call_id, None)) and not failed(ev):
            use = self.touched.setdefault(self._full(start.path or path_of(start)), _Use())
            if start.name == "read":
                use.reads += 1
            else:
                added, removed = changes(ev)
                use.edits, use.added, use.removed = use.edits + 1, use.added + added, use.removed + removed
            return True
        return False

    def _full(self, path: str) -> Path:
        return (Path(self.sess.cwd) / Path(path).expanduser()).resolve()

    async def refresh_tab(self) -> None:
        if self._library is None:
            self._library = await asyncio.to_thread(self._load_library)
        width = max(20, self.scrollable_content_region.width)
        groups = (("changed", [(p, u) for p, u in self.touched.items() if u.edits]),
                  ("read", [(p, u) for p, u in self.touched.items() if not u.edits]))
        rows: list[Static] = []
        for title, found in groups:
            if found:
                rows.append(Static(section(title, width, str(len(found)))))
                rows += [self._row(p, self._counts(u), width) for p, u in reversed(found)]
                rows.append(Static(""))
        if known := [k for k in self._library if k.path not in self.touched]:
            rows.append(Static(section("often used here", width, "sessions")))
            rows += [self._row(k.path, f"[dim]{len(k.sessions)}[/]", width) for k in known]
        async with self.batch():
            await self.remove_children()
            await self.mount(*(rows or [Static("[dim]No files opened yet.[/]")]))

    def _load_library(self) -> list[files.Known]:
        return files.library([s for s in session.all_sessions() if s.cwd == self.sess.cwd and s.id != self.sess.id])

    @staticmethod
    def _counts(use: _Use) -> str:
        if not use.edits:
            return f"[dim]×{use.reads}[/]" if use.reads > 1 else ""
        return " ".join(filter(None, [f"[$success]+{use.added}[/]" if use.added else "",
                                      f"[$error]−{use.removed}[/]" if use.removed else ""]))

    def _row(self, path: Path, counts: str, width: int) -> Row:
        root = Path(self.sess.cwd).resolve()
        where = str(path.parent.relative_to(root)) if path.is_relative_to(root) else format.abbrev_cwd(str(path.parent))
        plain = len(re.sub(r"\[[^\]]*\]", "", counts))
        name = format.truncate_right(path.name, width - plain - 2)
        room = width - plain - len(name) - 3
        folder = "" if where == "." or room < 4 else where if len(where) <= room else "…" + where[1 - room:]
        gap = " " * max(1, width - len(name) - 1 - len(folder) - plain)
        return Row(f"{format.esc(name)} [dim]{format.esc(folder)}[/]{gap}{counts}", partial(self._open, path))

    def _open(self, path: Path) -> None:
        self.app.run_worker(self._show(path))

    async def _show(self, path: Path) -> None:
        use = self.touched.get(path)
        if use and use.edits:
            text = await asyncio.to_thread(checkpoint.diff, self.sess.id, cwd=self.sess.cwd)
            mine = [part for part in re.split(r"(?m)^(?=diff --git )", text)
                    if (head := re.match(r"diff --git a/.* b/(.*)", part)) and str(path).endswith(f"/{head[1]}")]
            if mine:
                await self.app.push_screen_wait(DiffScreen(None, path.name, diff_text="".join(mine)))
                return
        if await self.app.push_screen_wait(FileScreen(path)):
            self.post_message(Mention(path))
