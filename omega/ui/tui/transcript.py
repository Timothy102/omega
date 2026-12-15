"""The conversation: your messages on the right, the agent's prose on the
left, and everything it did folded into single lines between them."""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Markdown, Static

from ... import events, session, trace
from .. import format
from .activity import Activity, Row, edits

_PAINT_EVERY = 0.08
_MAX_REPLAYED = 200


class Bubble(Horizontal):
    DEFAULT_CSS = """
    Bubble { height: auto; align-horizontal: right; margin: 0 0 1 8; }
    Bubble > Static { width: auto; max-width: 100%; background: $shade-2; padding: 1 2; }
    """

    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text

    def compose(self) -> ComposeResult:
        yield Static(self._text, markup=False)


class Prose(Markdown):
    """Streams as rendered Markdown, repainting a few times a second."""

    DEFAULT_CSS = """
    Prose { height: auto; margin: 0; padding: 0; background: transparent; }
    Prose MarkdownH1, Prose MarkdownH2, Prose MarkdownH3 {
        color: $foreground; text-style: bold; background: transparent;
        content-align: left middle; border: none; margin: 0 0 1 0; padding: 0;
    }
    Prose MarkdownFence, Prose MarkdownFence > Label { background: $shade-1; }
    Prose MarkdownFence { margin: 0 0 1 0; padding: 1 2; }
    Prose MarkdownFence > Label { padding: 0; }
    """

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self._waiting = ""
        self._timer: Timer | None = None

    def add(self, text: str) -> None:
        self._waiting += text
        if self._timer is None:
            self._timer = self.set_timer(_PAINT_EVERY, self.flush)

    def flush(self) -> None:
        text, self._waiting, self._timer = self._waiting, "", None
        if text:
            self.append(text)


class Empty(Static):
    DEFAULT_CSS = "Empty { height: 100%; content-align: center middle; text-align: center; }"


class Transcript(VerticalScroll):
    DEFAULT_CSS = """
    Transcript { height: 1fr; padding: 0 2; scrollbar-size-vertical: 1; }
    Transcript > .end { margin-bottom: 1; }
    Transcript > .note { margin-bottom: 1; color: $text-muted; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._prose: Prose | None = None
        self._activity: Activity | None = None
        self._agents: dict[str, Activity] = {}
        self._turn: list[Activity] = []  # what the current turn has done

    def on_mount(self) -> None:
        self.anchor()

    def _add(self, widget: Widget) -> None:
        self.query(Empty).remove()
        self.mount(widget)

    def show_empty(self, where: str) -> None:
        tips = (("shift+tab", "plan before building"), ("@", "point at a file"), ("/mcp", "your integrations"),
                ("enter", "while it works, steer it"))
        rows = "\n".join(f"[$accent]{key:>9}[/]  [dim]{what:<26}[/]" for key, what in tips)
        self.mount(Empty(f"[bold]What are we building?[/]\n[dim]{format.esc(where)}[/]\n\n{rows}"))

    def clear(self) -> None:
        self._break()
        self._agents.clear()
        self._turn = []
        self.remove_children()

    def jump_to_end(self) -> None:
        self.anchor()

    # ---- prose -----------------------------------------------------------

    def user(self, text: str) -> None:
        self._break()
        self._add(Bubble(text))
        self.anchor()

    def prose(self, delta: str) -> None:
        if self._prose is None:
            if not delta.strip():
                return
            self._break()
            self._prose = Prose()
            self._add(self._prose)
        self._prose.add(delta)

    def done(self, text: str) -> None:
        if self._prose is None and text.strip():
            self.prose(text)
        self._break()

    def note(self, markup: str) -> None:
        self._break()
        self._add(Static(markup, classes="note"))

    def dim(self, text: str) -> None:
        self.note(format.esc(text))

    def _break(self) -> None:
        if self._prose is not None:
            self._prose.flush()
        if self._activity is not None:
            self._activity.finish()
        self._prose = self._activity = None

    def finish_turn(self, seconds: float, cost: float, show_diff: Callable[[], None]) -> None:
        """One line to close a turn: how long, what changed, what it cost."""
        self._break()
        changed = edits(self._turn)
        self._turn = []
        if seconds < 5 and not changed:
            return
        took = f"{seconds:.0f}s" if seconds < 60 else f"{seconds // 60:.0f}m {seconds % 60:.0f}s"
        bits = [took, *([changed] if changed else []), *([f"${cost:.2f}"] if cost >= 0.005 else [])]
        self._add(Row(f"[dim]─ {' · '.join(bits)}{' · see diff' if changed else ''}[/]",
                      show_diff if changed else lambda: None, classes="end"))

    # ---- what it did -----------------------------------------------------

    def tool_start(self, ev: events.ToolStart) -> None:
        if ev.name == "subagent":
            return
        if ev.subagent_id:
            if ev.subagent_id in self._agents:
                self._agents[ev.subagent_id].start(ev)
            return
        if self._activity is None:
            self._break()
            self._activity = Activity()
            self._turn.append(self._activity)
            self._add(self._activity)
        self._activity.start(ev)

    def tool_end(self, ev: events.ToolEnd) -> None:
        for activity in (self._activity, *self._agents.values()):
            if activity is not None and any(c.call_id == ev.call_id for c in activity.calls):
                activity.end(ev)
                return

    def agent_start(self, ev: events.SubagentSpawned) -> None:
        self._break()
        before = self.children[-1] if self.children else None
        if isinstance(before, Activity) and before.agent:
            before.styles.margin = 0  # agents started together sit together
        self._agents[ev.subagent_id] = activity = Activity(ev)
        self._turn.append(activity)
        self._add(activity)

    def agent_done(self, ev: events.SubagentDone) -> None:
        if ev.subagent_id in self._agents:
            self._agents[ev.subagent_id].finish(ev)

    # ---- stored sessions -------------------------------------------------

    def replay(self, history: list[dict[str, Any]], ctx: trace.Replay) -> None:
        shown = history[-_MAX_REPLAYED:]
        while shown and shown[0].get("role") != "user":
            shown = shown[1:]
        if len(shown) < len(history):
            self.dim(f"{len(history) - len(shown)} earlier messages not shown")
        results = {str(m.get("tool_call_id")): str(m.get("content", "")) for m in shown if m.get("role") == "tool"}
        for message in shown:
            text = str(message.get("content") or "")
            if message.get("role") == "user":
                if text.startswith(session.INTERRUPTED):
                    self.dim("interrupted")
                elif not session.is_marker(message):
                    self.user(text)
            elif message.get("role") == "assistant":
                if text:
                    self.prose(text)
                for call in message.get("tool_calls") or []:
                    self._replay_call(call, results, ctx)
        self._break()

    def _replay_call(self, call: dict[str, Any], results: dict[str, str], ctx: trace.Replay) -> None:
        fn, call_id = call.get("function") or {}, str(call.get("id", ""))
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        name, result = str(fn.get("name", "")), results.get(call_id, "")
        self._break_prose()
        self.tool_start(events.ToolStart(call_id, name, format.describe_call(name, args if isinstance(args, dict)
                                                                             else {})))
        self.tool_end(ctx.tool_ends.get(call_id) or events.ToolEnd(
            call_id, name, result[:4000], 0.0, False, result_chars=len(result),
            outcome=format.describe_outcome(name, result, 0.0, False, None, len(result))))

    def _break_prose(self) -> None:
        if self._prose is not None:
            self._break()


def age(since: float) -> str:
    return format.relative_age(time.time() - since) if since else ""
