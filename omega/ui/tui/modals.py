"""Modal screens: the permission-confirm prompt, the ask_user dialog, the
model/session pickers, and diff/checkpoint views."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.highlight import highlight
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ... import catalog, events, gitlog, mcp, permissions, session, titles
from ...config import Model
from .. import format
from . import theme

_FILE_CHARS = 200_000
DIALOG_CSS = """
Vertical#dialog {
    width: 100%;
    max-width: 96;
    height: auto;
    max-height: 80%;
    padding: 1 0;
    border-top: heavy $accent;
    background: $background;
}
"""


def _what(args: dict[str, Any]) -> str:
    """Everything being approved, not the first 200 characters of it."""
    main = args.get("command") or args.get("path")
    if main:
        return str(main)
    inner = args.get("arguments")
    rows = [f"{k}: {v}" for k, v in inner.items()] if isinstance(inner, dict) else []
    return "\n".join([str(args.get("name") or ""), *rows]).strip()


class ConfirmScreen(ModalScreen[bool]):
    """y/n/a, default deny. Sits at the bottom so the reason stays in view."""

    DEFAULT_CSS = DIALOG_CSS + """
    ConfirmScreen { align: center bottom; }
    ConfirmScreen #detail { height: auto; max-height: 16; margin-top: 1; }
    ConfirmScreen #answers { margin-top: 1; link-style: none; }
    """
    BINDINGS = [
        Binding("y", "answer(True)", "Allow", show=True),
        Binding("n", "answer(False)", "Deny", show=True),
        Binding("a", "answer_always", "Always", show=True),
        Binding("escape", "answer(False)", "Deny", show=False),
    ]

    def __init__(self, name: str, args: dict[str, Any], why: str) -> None:
        super().__init__()
        self.tool_name = name
        self.tool_args = args
        self.why = why
        self.detail = format.esc(_what(args))

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(f"[bold]Allow {self.tool_name}?[/]  [dim]{format.esc(self.why)}[/dim]")
            if self.detail:
                yield VerticalScroll(Static(self.detail), id="detail")
            yield Static("[@click=screen.answer(True)][b]y[/] allow[/]   "
                         "[@click=screen.answer(False)][b]n[/] deny[/]   "
                         "[@click=screen.answer_always][b]a[/] always allow this", id="answers")

    def action_answer(self, allow: bool) -> None:
        self.dismiss(allow)

    def action_answer_always(self) -> None:
        permissions.remember(permissions.rule_for(self.tool_name, self.tool_args), permissions.ALLOW)
        self.dismiss(True)


class OptionToggled(Message):
    """A row in an `_AskOptionList` was toggled with space (multi_select only)."""

    def __init__(self, index: int) -> None:
        self.index = index
        super().__init__()


class _AskOptionList(OptionList):
    BINDINGS = [*OptionList.BINDINGS, Binding("space", "toggle_option", show=False)]

    def action_toggle_option(self) -> None:
        if self.highlighted is not None:
            self.post_message(OptionToggled(self.highlighted))


class AskUserScreen(ModalScreen[str]):
    """Mirrors `ui.plain.ask_user`'s contract: returns the selected label(s)
    joined by ", ", free text, or "(no answer)"."""

    DEFAULT_CSS = DIALOG_CSS + """
    AskUserScreen { align: center bottom; }
    AskUserScreen #options { height: auto; max-height: 16; margin-top: 1; }
    AskUserScreen #freetext { margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, question: str, options: list[events.Option], multi_select: bool) -> None:
        super().__init__()
        self.question = question
        self.options = options
        self.multi_select = multi_select
        self.selected: set[int] = set()

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(f"[bold]{format.esc(self.question)}[/]")
            yield _AskOptionList(*self._render_options(), id="options")
            yield Input(placeholder="or type your own answer", id="freetext")

    def on_mount(self) -> None:
        if self.options:
            self.query_one("#options", _AskOptionList).focus()
        else:
            self.query_one("#freetext", Input).focus()

    def _render_options(self) -> list[Option]:
        rendered = []
        for i, opt in enumerate(self.options):
            label = opt.get("label", "")
            desc = opt.get("description", "")
            mark = "✓ " if i in self.selected else "  "
            text = f"{mark}{label}" + (f" — {desc}" if desc else "")
            rendered.append(Option(text, id=f"opt-{i}"))
        return rendered

    def _refresh_marks(self) -> None:
        options = self.query_one("#options", _AskOptionList)
        for i in range(len(self.options)):
            label = self.options[i].get("label", "")
            desc = self.options[i].get("description", "")
            mark = "✓ " if i in self.selected else "  "
            text = f"{mark}{label}" + (f" — {desc}" if desc else "")
            options.replace_option_prompt(f"opt-{i}", text)

    def on_option_toggled(self, message: OptionToggled) -> None:
        if not self.multi_select:
            return
        if message.index in self.selected:
            self.selected.discard(message.index)
        else:
            self.selected.add(message.index)
        self._refresh_marks()

    def on_option_list_option_selected(self, message: OptionList.OptionSelected) -> None:
        if self.multi_select and self.selected:
            labels = [self.options[i].get("label", "") for i in sorted(self.selected)]
            self.dismiss(", ".join(labels))
        else:
            self.dismiss(self.options[message.option_index].get("label", ""))

    def on_input_submitted(self, message: Input.Submitted) -> None:
        self.dismiss(message.value or "(no answer)")

    def action_cancel(self) -> None:
        self.dismiss("(no answer)")


class ModelPickerScreen(ModalScreen[str | None]):
    """`/model` with no argument: pick a catalog alias. Returns the chosen
    alias, or None on cancel."""

    DEFAULT_CSS = DIALOG_CSS + """
    ModelPickerScreen { align: center bottom; }
    ModelPickerScreen #models { height: auto; max-height: 24; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, models: dict[str, Model], current: str | None) -> None:
        super().__init__()
        self.models = models
        self.current = current
        # Rows and aliases are built together: headers are rows with no
        # alias, so the selected index always maps back correctly.
        self.rows: list[Option] = []
        self.aliases: list[str | None] = []
        self._build_rows()

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("[bold]Choose a model[/]  "
                         "[dim]alias · where it runs · context · $/Mtok in-out[/dim]")
            yield OptionList(*self.rows, id="models")

    def on_mount(self) -> None:
        option_list = self.query_one("#models", OptionList)
        option_list.focus()
        if self.current in self.aliases:
            option_list.highlighted = self.aliases.index(self.current)

    def _build_rows(self) -> None:
        for label, aliases in catalog.grouped(sorted(self.models)):
            self.rows.append(Option(f"[dim]{format.esc(label)}[/dim]",
                                    disabled=True))
            self.aliases.append(None)
            for alias in aliases:
                self.rows.append(Option(self._row(alias), id=f"model-{alias}"))
                self.aliases.append(alias)

    def _row(self, alias: str) -> str:
        """One model line. `where` is the point of this screen: the provider
        actually configured for this alias, plus any other route that could
        serve it, so it is obvious which key is being spent."""
        m = self.models[alias]
        entry = catalog.BY_ALIAS.get(alias)
        mark = "[b]›[/b]" if alias == self.current else " "
        alt = [p for p in catalog.providers_for(alias) if p != m.provider]
        also = f" (or {', '.join(alt)})" if alt else ""
        where = f"{format.esc(m.provider)}[dim]{also.ljust(34 - len(m.provider))}[/dim]"
        price = catalog.price_label(alias)
        ctx = f"{m.context // 1000}k" if m.context < 1_000_000 else f"{m.context / 1_048_576:.1f}M"
        return (f"{mark} [b]{format.esc(alias):<15}[/b]{where}"
                f"{ctx:>6}{price:>14}\n"
                f"   [dim]{format.esc(entry.purpose if entry else m.model)}[/dim]")

    def on_option_list_option_selected(self, message: OptionList.OptionSelected) -> None:
        chosen = self.aliases[message.option_index]
        if chosen is not None:
            self.dismiss(chosen)

    def action_cancel(self) -> None:
        self.dismiss(None)


class DiffScreen(ModalScreen[None]):
    """`git diff -- <path>`, opened from a Git-tab change row -- or, with
    `diff_text` given directly, `/diff`'s checkpoint diff (no `gitlog` fetch,
    `repo` unused)."""

    DEFAULT_CSS = DIALOG_CSS + """
    DiffScreen { align: center bottom; }
    DiffScreen #dialog { max-width: 100%; padding: 1 4; }
    DiffScreen #diff-body { height: auto; max-height: 34; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "close", show=False), Binding("q", "close", show=False)]

    def __init__(self, repo: gitlog.Repo | None, path: str, diff_text: str | None = None) -> None:
        super().__init__()
        self._repo = repo
        self._path = path
        self._diff_text = diff_text

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(f"[bold]{self._path}[/bold]  [dim]esc to close[/dim]")
            yield VerticalScroll(Static("[dim]loading…[/dim]"), id="diff-body")

    def on_mount(self) -> None:
        if self._diff_text is not None:
            self.run_worker(self._show(self._diff_text), exclusive=True)
        else:
            self.run_worker(self._load(), exclusive=True)

    async def _load(self) -> None:
        assert self._repo is not None
        text = await gitlog.diff_async(self._repo, self._path)
        await self._show(text)

    async def _show(self, text: str) -> None:
        body = self.query_one("#diff-body", VerticalScroll)
        await body.remove_children()
        if not text:
            await body.mount(Static("[dim](no diff)[/dim]"))
            return
        await body.mount(Static(highlight(text, language="diff", theme=theme.Ink)))

    def action_close(self) -> None:
        self.dismiss(None)


class FileScreen(ModalScreen[bool]):
    """One file, read-only. True asks for it to be mentioned in the message."""

    DEFAULT_CSS = DIALOG_CSS + """
    FileScreen { align: center bottom; }
    FileScreen #dialog { max-width: 100%; padding: 1 4; }
    FileScreen #file-body { height: auto; max-height: 34; margin-top: 1; }
    """
    BINDINGS = [Binding("escape,q", "dismiss(False)", show=False), Binding("a", "dismiss(True)", show=False)]

    def __init__(self, path: Path) -> None:
        super().__init__()
        self._path = path

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(f"[bold]{format.esc(self._path.name)}[/]  [dim]a add to message · esc close[/]")
            yield VerticalScroll(Static(self._read()), id="file-body")

    def _read(self) -> Content:
        try:
            with self._path.open(errors="replace") as f:
                return highlight(f.read(_FILE_CHARS), path=str(self._path), theme=theme.Ink)
        except OSError as e:
            return Content(f"cannot open it: {e.strerror}")


class SessionsScreen(ModalScreen[str | None]):
    """`/sessions`: pick one of this cwd's recent sessions to resume.
    Returns the chosen session id, or None on cancel."""

    DEFAULT_CSS = DIALOG_CSS + """
    SessionsScreen { align: center bottom; }
    SessionsScreen #sessions-list { height: auto; max-height: 24; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, sessions: list[session.Session]) -> None:
        super().__init__()
        self._sessions = sessions

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("[bold]Resume a session[/]")
            yield OptionList(*self._render_options(), id="sessions-list")

    def on_mount(self) -> None:
        self.query_one("#sessions-list", OptionList).focus()

    def _render_options(self) -> list[Option]:
        rendered = []
        for s in self._sessions:
            ago = format.relative_age(time.time() - s.updated) if s.updated else "?"
            text = f"{format.esc(format.truncate_right(titles.of(s), 60)):<62}[dim]{ago:>4} ago  {s.turns:>3} turns[/]"
            rendered.append(Option(text, id=f"sess-{s.id}"))
        return rendered

    def on_option_list_option_selected(self, message: OptionList.OptionSelected) -> None:
        self.dismiss(self._sessions[message.option_index].id)

    def action_cancel(self) -> None:
        self.dismiss(None)


_STATE = {"connected": ("●", "$success"), "configured": ("○", "$foreground"), "needs_auth": ("!", "$warning"),
          "error": ("✗", "$error"), "disabled": ("–", "dim")}


class ConnectionsScreen(ModalScreen[None]):
    """`/mcp`: every integration, with sign-in and an on/off switch."""

    DEFAULT_CSS = DIALOG_CSS + """
    ConnectionsScreen { align: center bottom; }
    ConnectionsScreen #servers { height: auto; max-height: 24; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", show=False),
                Binding("space", "switch", show=False, priority=True)]

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("[bold]Integrations[/]  [dim]enter connect or sign in · space on/off · esc close[/]")
            yield OptionList(id="servers")
            yield Static("", id="message")

    def on_mount(self) -> None:
        self._paint()
        self.query_one("#servers", OptionList).focus()

    def _paint(self) -> None:
        self._rows = sorted(mcp.status().values(), key=lambda s: s.name)
        servers = self.query_one("#servers", OptionList)
        at = servers.highlighted or 0
        servers.clear_options()
        servers.add_options([Option(self._row(s), id=s.name) for s in self._rows])
        servers.highlighted = min(at, len(self._rows) - 1) if self._rows else None

    @staticmethod
    def _row(s: mcp.ServerStatus) -> str:
        mark, color = _STATE[s.state]
        about = {"connected": f"{s.tools} tools", "needs_auth": "press enter to sign in", "disabled": "off",
                 "configured": f"{s.tools} tools, connects when used" if s.tools else "connects when used",
                 "error": " ".join((s.error or "failed").split())[:60]}[s.state]
        return f"[{color}]{mark}[/] {format.esc(s.name):<28} [dim]{format.esc(about)}  {format.esc(s.source)}[/]"

    def _say(self, text: str) -> None:
        self.query_one("#message", Static).update(f"[dim]{format.esc(text)}[/]")

    def on_option_list_option_selected(self, message: OptionList.OptionSelected) -> None:
        self.run_worker(self._connect(self._rows[message.option_index]), exclusive=True)

    async def _connect(self, server: mcp.ServerStatus) -> None:
        self._say(f"connecting {server.name}; finish any sign-in in the browser")
        if server.state == "disabled":
            await mcp.enable(server.name, True)
        now = await mcp.connect(server.name, interactive=True)
        self._say(f"{server.name}: {now.tools} tools" if now.state == "connected"
                  else f"{server.name}: {now.error or now.state}")
        self._paint()

    def action_switch(self) -> None:
        at = self.query_one("#servers", OptionList).highlighted
        if at is not None:
            self.run_worker(self._switch(self._rows[at]), exclusive=True)

    async def _switch(self, server: mcp.ServerStatus) -> None:
        await mcp.enable(server.name, server.state == "disabled")
        self._paint()
