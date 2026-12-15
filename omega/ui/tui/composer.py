"""Where you type. Always live: while the agent works, enter hands your
message to it for its next step."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.events import Key
from textual.message import Message
from textual.widgets import Static, TextArea

from ... import catalog
from .. import composer as mentions
from .. import format
from . import logo

Suggestion = tuple[str, str]  # what to insert, what it is
_SHOWN = 8
_CELLS = 8  # in the context gauge
_MODE_STYLE = {"plan": "$warning", "discuss": "$success"}


class Prompt(TextArea):
    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class Escaped(Message):
        pass

    class History(Message):
        def __init__(self, forward: bool) -> None:
            super().__init__()
            self.forward = forward

    BINDINGS = [
        *TextArea.BINDINGS,
        Binding("shift+enter,alt+enter,ctrl+j", "newline", show=False, priority=True),
        Binding("alt+left", "cursor_word_left", show=False),
        Binding("alt+right", "cursor_word_right", show=False),
        Binding("alt+d", "delete_word_right", show=False),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", soft_wrap=True, compact=True, highlight_cursor_line=False, **kwargs)
        self.suggest: Suggest | None = None

    def put(self, text: str) -> None:
        self.text = text
        self.move_cursor(self.document.end)

    def action_newline(self) -> None:
        self.insert("\n")

    @property
    def cursor_index(self) -> int:
        row, column = self.cursor_location
        return sum(len(line) + 1 for line in self.text.split("\n")[:row]) + column

    async def _on_key(self, event: Key) -> None:
        # Before TextArea, which would type the newline or move the caret.
        if self._handle(event.key):
            event.stop()
            event.prevent_default()
            return
        await super()._on_key(event)

    def _handle(self, key: str) -> bool:
        choosing = self.suggest is not None and self.suggest.open
        if choosing and self.suggest is not None and key in ("up", "down"):
            self.suggest.move(1 if key == "down" else -1)
        elif choosing and self.suggest is not None and key in ("tab", "enter"):
            return self.suggest.accept(self) or self._handle_plain(key)
        elif choosing and self.suggest is not None and key == "escape":
            self.suggest.show([])
        else:
            return self._handle_plain(key)
        return True

    def _handle_plain(self, key: str) -> bool:
        if key == "enter":
            text = self.text.strip()
            self.clear()
            if text:
                self.post_message(self.Submitted(text))
        elif key == "escape":
            self.post_message(self.Escaped())
        elif key == "up" and self.cursor_at_first_line or key == "down" and self.cursor_at_last_line:
            self.post_message(self.History(forward=key == "down"))
        else:
            return False
        return True


class Suggest(Static):
    """Commands after `/`, files after `@`."""

    DEFAULT_CSS = """
    Suggest { height: auto; display: none; margin: 0 1; padding: 1 1 0 1;
              text-wrap: nowrap; text-overflow: ellipsis; }
    Suggest.-on { display: block; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._hits: list[Suggestion] = []
        self._at = 0

    @property
    def open(self) -> bool:
        return bool(self._hits)

    def show(self, hits: list[Suggestion]) -> None:
        if hits != self._hits:
            self._hits, self._at = hits, 0
        self.set_class(bool(hits), "-on")
        self._paint()

    def move(self, step: int) -> None:
        self._at = (self._at + step) % len(self._hits)
        self._paint()

    def accept(self, prompt: Prompt) -> bool:
        """False when it was already typed in full, so enter sends it."""
        value = self._hits[self._at][0]
        self.show([])
        if value.startswith("/"):
            if prompt.text.strip() == value:
                return False
            prompt.put(f"{value} ")
        else:
            text, cursor = mentions.insert_mention(prompt.text, prompt.cursor_index, value)
            prompt.text = text
            before = text[:cursor].split("\n")
            prompt.move_cursor((len(before) - 1, len(before[-1])))
        return True

    def _paint(self) -> None:
        first = max(0, self._at - _SHOWN + 1)
        wide = max((len(v) for v, _ in self._hits), default=0)
        self.update("\n".join(
            f"[{'bold $accent' if i == self._at else 'default'}]{format.esc(value.ljust(wide))}[/]  "
            f"[dim]{format.esc(about)}[/]"
            for i, (value, about) in list(enumerate(self._hits))[first:first + _SHOWN]))


class Composer(Vertical):
    DEFAULT_CSS = """
    Composer { height: auto; }
    Composer #queue { height: auto; display: none; padding: 0 2; margin-bottom: 1; color: $text-muted; }
    Composer #queue.-on { display: block; }
    Composer #box { height: auto; margin: 0 2 1 2; padding-top: 1; border-top: heavy $accent; }
    Composer Prompt { height: auto; max-height: 12; background: transparent; border: none; padding: 0; }
    Composer Prompt .text-area--placeholder { text-style: dim; }
    Composer #bar { height: 1; margin-top: 1; }
    Composer #mode { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    Composer #model { width: auto; }
    Composer #bar Static { link-style: none; link-color: $foreground; }
    """

    def __init__(self, suggest: Callable[[str, int], list[Suggestion]], *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._suggest_for = suggest
        self.prompt = Prompt(id="prompt", placeholder="Ask anything, / for commands, @ for files")
        self.suggest = self.prompt.suggest = Suggest()

    def compose(self) -> ComposeResult:
        yield Static("", id="queue")
        yield self.suggest
        with Vertical(id="box"):
            yield self.prompt
            with Horizontal(id="bar"):
                yield Static("", id="mode")
                yield Static("", id="model")

    def on_text_area_selection_changed(self) -> None:
        self._refresh()

    def on_text_area_changed(self) -> None:
        self._refresh()

    def _refresh(self) -> None:
        self.suggest.show(self._suggest_for(self.prompt.text, self.prompt.cursor_index))

    def show_queue(self, texts: list[str]) -> None:
        widget = self.query_one("#queue", Static)
        widget.set_class(bool(texts), "-on")
        widget.update("\n".join([*(f"↳ {format.esc(' '.join(t.split())[:120])}" for t in texts),
                                 "[dim]goes in at the next step · esc to take it back[/]"]))

    def show_state(self, mode: str, model: str, effort: str | None, used: float, cost: float) -> None:
        style = _MODE_STYLE.get(mode, "$foreground")
        self.query_one("#mode", Static).update(
            f"[{style}][@click=app.cycle_mode]{mode} ▾[/][/]  [dim]shift+tab[/]")
        full = min(_CELLS, max(1, round(used * _CELLS))) if used else 0
        color = "$warning" if used > 0.6 else "$foreground 60%"
        window = f"[{color}]{'▰' * full}[/][$rule]{'▱' * (_CELLS - full)}[/] [{color}]{used:.0%}[/]"
        mark = logo.draw(self.app, catalog.lab_of(model, model), 2, 1)
        self.query_one("#model", Static).update(Content.assemble(mark, " " if mark else "", Content.from_markup(
            f"[@click=app.pick_model]{format.esc(model)} ▾[/]" + (f" [dim]{effort}[/]" if effort else "")
            + f"  [@click=app.tab('context')]{window}[/]" + (f"  [dim]${cost:.2f}[/]" if cost >= 0.005 else ""))))
