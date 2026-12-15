"""What omega remembers, as a graph: this project's notes and the ones that
follow you everywhere, joined to whatever they were linked with."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.events import Click, Resize
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Static

from .... import events
from ....memory import store
from ... import format, graph
from ..activity import Row
from ..modals import DIALOG_CSS
from .parts import RunCommand, section

_GLYPH = {"fact": "●", "preference": "♥", "decision": "◆", "entity": "○", "file_note": "■", "open_question": "?"}
_SHOWN = 40
_Found = tuple[list[store.Node], list[graph.Link], list[tuple[int, int, str]]]


def _load(cwd: str) -> _Found:
    """Each scope is a node too, holding its memories together."""
    nodes: list[store.Node] = []
    named: list[tuple[int, int, str]] = []
    links: list[graph.Link] = []
    hubs = []
    for scope, label in (("project", Path(cwd).name), ("global", "everywhere")):
        found = store.all_nodes(scope, cwd=cwd) if store.db_exists(scope, cwd) else []
        if not found:
            continue
        hub = len(nodes)
        hubs.append(hub)
        nodes.append({"id": "", "title": label, "type": "", "body": "", "scope": scope, "last_accessed": 0.0})
        for node in sorted(found, key=lambda n: -n["importance"])[:_SHOWN]:
            links.append((hub, len(nodes)))
            nodes.append({**node, "scope": scope})
        at = {n["id"]: i for i, n in enumerate(nodes) if n["id"]}
        named += [(at[a], at[b], relation) for a, b, relation in store.all_edges(scope, cwd) if a in at and b in at]
    if len(hubs) == 2:
        links.append((hubs[0], hubs[1]))
    return nodes, links + [(a, b) for a, b, _ in named], named


class Graph(Static, can_focus=True):
    BINDINGS = [Binding("down,right", "step(1)", show=False), Binding("up,left", "step(-1)", show=False)]

    class Chosen(Message):
        def __init__(self, index: int) -> None:
            super().__init__()
            self.index = index

    def __init__(self) -> None:
        super().__init__()
        self._dots: list[graph.Node] = []
        self._links: list[graph.Link] = []
        self._spots: list[graph.Spot] = []
        self.chosen: int | None = None

    def show(self, nodes: list[graph.Node], links: list[graph.Link]) -> None:
        if links != self._links or len(nodes) != len(self._dots):
            self.chosen = None
        self._dots, self._links = nodes, links
        self._place()

    def on_resize(self, _event: Resize) -> None:
        self._place()

    def _place(self) -> None:
        if self.size.width and self.size.height:
            self._spots = graph.layout(len(self._dots), self._links, *self.size)
            self._paint()

    def _paint(self) -> None:
        self.update(graph.draw(self._dots, self._links, self._spots, *self.size, self.chosen))

    def _choose(self, index: int) -> None:
        self.chosen = index
        self._paint()
        self.post_message(self.Chosen(index))

    def action_step(self, by: int) -> None:
        if self._spots:
            order = sorted(range(len(self._spots)), key=lambda i: self._spots[i][1])
            at = order.index(self.chosen) if self.chosen is not None else -1 if by > 0 else 0
            self._choose(order[(at + by) % len(order)])

    def on_click(self, event: Click) -> None:
        """The row decides, then the nearest node to the left: labels count."""
        near = [(abs(y - event.y) * 100 + abs(event.x - x), i) for i, (x, y) in enumerate(self._spots)]
        if near and min(near)[0] < 200:
            self._choose(min(near)[1])


class MemoryView(Vertical):
    """The graph and the note picked in it. Fills whatever holds it."""

    DEFAULT_CSS = """
    MemoryView Graph { height: 1fr; min-height: 8; margin: 1 0; }
    MemoryView #note { height: auto; max-height: 40%; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._since = 0.0
        self._found: _Found = ([], [], [])

    def compose(self) -> ComposeResult:
        yield Static(id="count")
        yield Graph()
        yield VerticalScroll(Static(id="text"), id="note")

    async def load(self, cwd: str, since: float) -> None:
        self._since = since
        self._found = nodes, links, named = await asyncio.to_thread(_load, cwd)
        notes = [n for n in nodes if n["id"]]
        used = sum(self._used(n) for n in notes)
        self.query_one("#count", Static).update(
            f"[bold]{len(notes)} memories[/]  [dim]{len(named)} links[/]"
            + (f"  [$accent]{used} used so far[/]" if used else ""))
        view = self.query_one(Graph)
        view.display = bool(notes)
        view.show([graph.Node(n["title"], _GLYPH.get(n["type"], "◉"),
                              "$accent" if self._used(n) else "$foreground" if n["id"] else "$foreground 60%")
                   for n in nodes], links)
        if view.chosen is None:
            self.query_one("#text", Static).update(
                "[dim]Click a note, or use the arrow keys.[/]" if notes
                else "[dim]Nothing saved yet. Tell omega to remember something.[/]")

    def _used(self, node: store.Node) -> bool:
        return bool(node["id"]) and max(node["last_accessed"] or 0, node.get("created") or 0) >= self._since

    def on_graph_chosen(self, message: Graph.Chosen) -> None:
        nodes, _, named = self._found
        node = nodes[message.index]
        width = max(20, self.size.width)
        if not node["id"]:
            inside = sum(n["scope"] == node["scope"] for n in nodes) - 1
            about = "notes about this project" if node["scope"] == "project" else "notes that apply everywhere"
            self.query_one("#text", Static).update(f"[bold]{format.esc(node['title'])}[/]\n[dim]{inside} {about}[/]")
            return
        facts = [node["type"].replace("_", " "), f"{node['confidence']:.0%} sure",
                 f"{format.relative_age(time.time() - node['updated'])} old",
                 f"recalled {node['access_count']}×"]
        lines = [section("note", width), f"[bold]{format.esc(node['title'])}[/]",
                 f"[dim]{' · '.join(facts)}[/]", "", format.esc(node["body"])]
        for a, b, relation in named:
            if message.index in (a, b):
                other = nodes[b if a == message.index else a]["title"]
                way = "→" if a == message.index else "←"
                lines.append(f"[$accent]{way} {relation.replace('_', ' ')}[/] {format.esc(other)}")
        self.query_one("#text", Static).update("\n".join(lines))


class MemoryTab(Vertical):
    def __init__(self, cwd: str, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.use(cwd)

    def use(self, cwd: str) -> None:
        self.cwd, self.since = cwd, time.time()

    def compose(self) -> ComposeResult:
        yield MemoryView()
        yield Row("[$accent]/memory[/]  [dim]open it large[/]", self._enlarge)

    def _enlarge(self) -> None:
        self.post_message(RunCommand("/memory"))

    def record(self, ev: events.Event) -> bool:
        return isinstance(ev, events.ToolEnd) and ev.name in ("recall", "remember", "supersede", "link")

    async def refresh_tab(self) -> None:
        await self.query_one(MemoryView).load(self.cwd, self.since)


class MemoryScreen(ModalScreen[None]):
    """`/memory`: the graph with room to breathe."""

    DEFAULT_CSS = DIALOG_CSS + """
    MemoryScreen { align: center bottom; }
    MemoryScreen #dialog { max-width: 100%; height: 80%; padding: 1 4; }
    """
    BINDINGS = [Binding("escape,q", "dismiss", show=False)]

    def __init__(self, cwd: str, since: float) -> None:
        super().__init__()
        self._cwd, self._since = cwd, since

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield MemoryView()

    async def on_mount(self) -> None:
        await self.query_one(MemoryView).load(self._cwd, self._since)
        self.query_one(Graph).focus()
