"""What the agent did between two pieces of prose: one quiet sentence that
opens into the calls behind it. A subagent is the same thing with a name."""
from __future__ import annotations

import re
import time
from collections.abc import Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Static

from ... import events
from .. import format
from . import theme

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

_NOUN = {"bash": ("ran", "command"), "web_fetch": ("opened", "page"), "read": ("read", "file"),
         "recall": ("checked memory", ""), "remember": ("saved to memory", ""), "web_search": ("searched the web", ""),
         "find_tools": ("looked up tools", ""), "ask_user": ("asked you", ""), "bash_status": ("checked jobs", "")}
_NOW = {"read": "reading", "grep": "searching", "glob": "searching", "bash": "running", "edit": "editing",
        "write": "writing", "call_tool": "using", "web_fetch": "opening", "web_search": "searching the web for"}


def spinner() -> str:
    return SPINNER[int(time.monotonic() * 12) % len(SPINNER)]


def target(ev: events.ToolStart) -> str:
    return format.call_args(ev.name, ev.args_preview)


def path_of(ev: events.ToolStart) -> str:
    return re.sub(r":\d+\+\S*$| \(\d+ chars\)$", "", target(ev))


def failed(end: events.ToolEnd | None) -> bool:
    return end is not None and end.outcome.startswith("→ error")


def changes(end: events.ToolEnd | None) -> tuple[int, int]:
    """Lines added and removed, read back from the outcome."""
    numbers = [int(n) for n in re.findall(r"(\d+) (?:addition|removal|line)", end.outcome)] if end else []
    return (numbers + [0, 0])[0], (numbers + [0, 0])[1]


def now(ev: events.ToolStart) -> str:
    return f"{_NOW.get(ev.name, ev.name.replace('_', ' '))} {target(ev)}".strip()


def sentence(calls: list[events.ToolStart], ends: dict[str, events.ToolEnd]) -> str:
    """`Read 4 files, searched 3 times, edited loop.py +12 −3, ran 2 commands`"""
    groups: dict[str, list[events.ToolStart]] = {}
    for call in calls:
        kind = {"glob": "grep", "write": "edit"}.get(call.name, call.name)
        groups.setdefault(kind, []).append(call)
    parts = []
    for kind, group in groups.items():
        n = len(group)
        if kind == "grep":
            parts.append("searched" if n == 1 else f"searched {n} times")
        elif kind == "edit":
            parts.append("edited " + _edits(group, ends))
        elif kind == "call_tool":
            servers = dict.fromkeys(target(c).split(":", 1)[0] for c in group)
            parts.append(f"used {', '.join(map(format.esc, servers))}" + (f" ×{n}" if n > 1 else ""))
        elif kind == "read" and len({path_of(c) for c in group}) == 1:
            parts.append(f"read {_name(path_of(group[0]))}")
        elif kind == "read":
            parts.append(f"read {len({path_of(c) for c in group})} files")
        elif kind == "bash" and n == 1:
            parts.append(f"ran {format.esc(format.truncate_right(target(group[0]).splitlines()[0], 60))}")
        else:
            verb, noun = _NOUN.get(kind, (kind.replace("_", " "), ""))
            parts.append(f"{verb} {n} {noun}{'s' if n > 1 else ''}" if noun else verb + (f" ×{n}" if n > 1 else ""))
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def _name(path: str) -> str:
    return format.esc(path.rsplit("/", 1)[-1])


def edits(activities: list[Activity]) -> str:
    """Every file changed across these, agents' work included."""
    ends = {call_id: end for a in activities for call_id, end in a.ends.items()}
    done = [c for a in activities for c in a.calls
            if c.name in ("edit", "write") and c.call_id in ends and not failed(ends[c.call_id])]
    return _edits(done, ends) if done else ""


def _edits(group: list[events.ToolStart], ends: dict[str, events.ToolEnd]) -> str:
    files: dict[str, list[int]] = {}
    for call in group:
        added, removed = changes(ends.get(call.call_id))
        row = files.setdefault(path_of(call), [0, 0])
        row[0], row[1] = row[0] + added, row[1] + removed
    shown = [
        f"[not dim]{_name(p)}[/]" + (f" [not dim $success]+{a}[/]" if a else "")
        + (f" [not dim $error]−{r}[/]" if r else "")
        for p, (a, r) in list(files.items())[:3]]
    return ", ".join(shown) + (f" and {len(files) - 3} more" if len(files) > 3 else "")


class Row(Static, can_focus=True):
    """A line that does something on click or enter."""

    DEFAULT_CSS = """
    Row { height: auto; text-wrap: nowrap; text-overflow: ellipsis; }
    Row:hover { text-style: bold; }
    Row:focus { text-style: underline; }
    """
    BINDINGS = [Binding("enter", "press", show=False)]

    def __init__(self, markup: str, press: Callable[[], None], *, classes: str | None = None) -> None:
        super().__init__(markup, classes=classes)
        self._press = press

    def on_click(self) -> None:
        self._press()

    def action_press(self) -> None:
        self._press()


class Call(Row):
    """One tool call; opens to show what it returned."""

    def __init__(self, start: events.ToolStart, end: events.ToolEnd | None) -> None:
        super().__init__("", self.toggle)
        self.start, self.end, self.open = start, end, False
        self.paint()

    def toggle(self) -> None:
        self.open = not self.open
        self.paint()

    def paint(self) -> None:
        mark = (f"[$accent]{spinner()}[/]" if self.end is None else "[$error]✗[/]" if failed(self.end) else "[dim]·[/]")
        outcome = self.end.outcome.removeprefix("→ ").splitlines()[0] if self.end and self.end.outcome else ""
        detail = target(self.start)
        head = detail if self.open else " ".join(detail.split())
        lines = [f"{mark} {format.esc(format.display_name(self.start.name))} [dim]{format.esc(head)}[/]"]
        if failed(self.end):
            lines.append(f"    [$error]{format.esc(outcome)}[/]")
        elif outcome:
            lines[0] += f"  [dim]— {format.esc(outcome)}[/]"
        if self.open and self.end is not None:
            for line in format.preview_lines(self.start.name, self.end.result_preview, limit=40):
                style = format.diff_style(line) if self.start.name in format.DIFF_RESULT_TOOLS else "dim"
                lines.append(theme.tint(f"    [{style}]") + f"{format.esc(line)}[/]")
        self.update("\n".join(lines))


class Activity(Vertical):
    DEFAULT_CSS = """
    Activity { height: auto; margin-bottom: 1; }
    Activity > .calls { height: auto; display: none; border-left: solid $rule; padding-left: 1; margin: 0 0 0 1; }
    Activity.-open > .calls { display: block; }
    """

    def __init__(self, agent: events.SubagentSpawned | None = None) -> None:
        super().__init__()
        self.agent = agent
        self.calls: list[events.ToolStart] = []
        self.ends: dict[str, events.ToolEnd] = {}
        self.done: events.SubagentDone | None = None
        self.closed = False
        self._started = time.monotonic()
        self._took = 0.0
        self._head = Row("", self.toggle)
        self._rows: dict[str, Call] = {}
        self._body = Vertical(classes="calls")

    def compose(self) -> ComposeResult:
        yield self._head
        yield self._body

    def on_mount(self) -> None:
        self._timer = self.set_interval(0.1, self.paint, pause=not self.running)
        self.paint()

    @property
    def running(self) -> bool:
        if self.agent is not None:
            return self.done is None and not self.closed
        return any(c.call_id not in self.ends for c in self.calls) and not self.closed

    # ---- events ----------------------------------------------------------

    def start(self, ev: events.ToolStart) -> None:
        self.calls.append(ev)
        if self.has_class("-open"):
            self._add_row(ev)
        self._changed()

    def end(self, ev: events.ToolEnd) -> None:
        self.ends[ev.call_id] = ev
        if ev.call_id in self._rows:
            self._rows[ev.call_id].end = ev
        self._changed()

    def finish(self, ev: events.SubagentDone | None = None) -> None:
        """Nothing more is coming; a call without a result was interrupted."""
        self.done, self.closed = ev, True
        self._changed()

    def _changed(self) -> None:
        self._took = time.monotonic() - self._started
        if not self.is_mounted:
            return
        (self._timer.resume if self.running else self._timer.pause)()
        self.paint()

    def toggle(self) -> None:
        self.toggle_class("-open")
        for call in self.calls:
            if call.call_id not in self._rows:
                self._add_row(call)
        self.paint()

    def _add_row(self, ev: events.ToolStart) -> None:
        self._rows[ev.call_id] = row = Call(ev, self.ends.get(ev.call_id))
        self._body.mount(row)

    # ---- drawing ---------------------------------------------------------

    def current(self) -> str:
        call = next((c for c in reversed(self.calls) if c.call_id not in self.ends), None)
        return " ".join(now(call).split()) if call else ""

    def paint(self) -> None:
        self._head.update(self._agent_line() if self.agent else self._line())
        for row in self._rows.values():
            row.paint()

    def _line(self) -> str:
        finished = [c for c in self.calls if c.call_id in self.ends or self.closed]
        said = sentence(finished, self.ends)
        if self.running:
            said = f"{said}[dim] · [/]" if said else ""
            return f"[$accent]{spinner()}[/] [dim]{said}[/]{format.esc(self.current())}"
        arrow = "▾" if self.has_class("-open") else "▸"
        return f"[dim]{arrow} {said}{self._seconds()}[/]{self._failures()}"

    def _agent_line(self) -> str:
        assert self.agent is not None
        mark = (f"[$accent]{spinner()}[/]" if self.running else
                "[$success]✓[/]" if self.done and self.done.ok else "[$error]✗[/]")
        who = " ".join(filter(None, (self.agent.tier, self.agent.model)))
        steps = f" · {format._plural(len(self.calls), 'step')}" if self.calls else ""
        doing = f" · {format.esc(self.current())}" if self.running and self.current() else ""
        took = time.monotonic() - self._started if self.running else self._took
        return (f"{mark} [bold]{format.esc(who)}[/] {format.esc(self.agent.task_preview[:90])}"
                f"[dim]{steps} · {took:.0f}s{doing}[/]{self._failures() if self.running else ''}")

    def _seconds(self) -> str:
        took = max((e.duration_s for e in self.ends.values()), default=0.0)
        return f" · {took:.0f}s" if took >= 2 else ""

    def _failures(self) -> str:
        n = sum(failed(e) for e in self.ends.values())
        return f" [$error]· {n} failed[/]" if n else ""
