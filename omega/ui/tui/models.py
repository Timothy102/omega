"""`/model`: the labs across the top, the chosen lab's models below."""
from __future__ import annotations

from math import sqrt
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, HorizontalScroll, Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from ... import catalog
from ...config import Model
from .. import format
from . import logo
from .modals import DIALOG_CSS

_BAR = 8
_TOP_PRICE = max(out for _in, out in catalog.PRICES.values())


class _Lab(Static):
    DEFAULT_CSS = """
    _Lab { width: 11; height: 5; text-align: center; color: $foreground 50%; border-bottom: heavy $background; }
    _Lab:hover { color: $foreground; }
    _Lab.-on { color: $foreground; text-style: bold; border-bottom: heavy $accent; }
    """

    def __init__(self, lab: str, index: int) -> None:
        super().__init__()
        self._lab, self._index = lab, index

    def on_mount(self) -> None:
        mark = logo.draw(self.app, self._lab, 6, 3) if self._lab else Content("\n ✎ \n")
        self.update(Content.assemble(mark, "\n", catalog.LABS.get(self._lab, "Yours")))

    def on_click(self) -> None:
        self.screen.query_one(OptionList).focus()
        if isinstance(self.screen, ModelPickerScreen):
            self.screen.show(self._index)


class ModelPickerScreen(ModalScreen[str | None]):
    """Returns the chosen alias, or None on cancel."""

    DEFAULT_CSS = DIALOG_CSS + """
    ModelPickerScreen { align: center bottom; }
    ModelPickerScreen #dialog { max-width: 100%; padding: 1 4; }
    ModelPickerScreen #labs { height: 5; margin-top: 1; scrollbar-size: 0 0; }
    ModelPickerScreen #choice { height: auto; min-height: 9; margin-top: 1; }
    ModelPickerScreen #mark { width: 18; height: 7; margin: 1 0 0 1; }
    ModelPickerScreen #models { width: 1fr; height: auto; max-height: 16; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "dismiss(None)", show=False),
        Binding("left,shift+tab", "move(-1)", show=False, priority=True),
        Binding("right,tab", "move(1)", show=False, priority=True)]

    def __init__(self, models: dict[str, Model], current: str | None) -> None:
        super().__init__()
        self.models = models
        self.current = current
        self.labs = catalog.grouped({a: m.model for a, m in models.items()})
        self.at = next((i for i, (_lab, aliases) in enumerate(self.labs) if current in aliases), 0)

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("[bold]Choose a model[/]  [dim]← → lab · ↑ ↓ model · enter to use it[/]")
            with HorizontalScroll(id="labs", can_focus=False):
                for i, (lab, _aliases) in enumerate(self.labs):
                    yield _Lab(lab, i)
            with Horizontal(id="choice"):
                yield Static(id="mark")
                yield OptionList(id="models")

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()
        self.call_after_refresh(self.show, self.at)

    def show(self, index: int) -> None:
        self.at = index
        lab, aliases = self.labs[index]
        for i, tile in enumerate(self.query(_Lab)):
            tile.set_class(i == index, "-on")
            if i == index:
                tile.scroll_visible(animate=False)
        self.query_one("#mark", Static).update(logo.draw(self.app, lab, 14, 7))
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options([Option(self._row(a), id=a) for a in aliases])
        options.highlighted = aliases.index(self.current) if self.current in aliases else 0

    def action_move(self, step: int) -> None:
        self.show((self.at + step) % len(self.labs))

    def _row(self, alias: str) -> str:
        """`where` matters: it is whose key gets spent."""
        m, entry = self.models[alias], catalog.BY_ALIAS.get(alias)
        mark = "[$accent]●[/]" if alias == self.current else " "
        alt = [p for p in catalog.providers_for(alias) if p != m.provider]
        where = format.esc(m.provider + (f" (or {', '.join(alt)})" if alt else ""))
        size = f"{m.context // 1000}k" if m.context < 1_000_000 else f"{m.context / 1_048_576:.0f}M"
        cost = ""
        if entry:
            full = max(1, round(_BAR * sqrt(entry.price[1] / _TOP_PRICE)))
            cost = (f"[$accent]{'▰' * full}[/][$rule]{'▱' * (_BAR - full)}[/]  "
                    f"{f'${entry.price[0]:.3g}':>6} in {f'${entry.price[1]:.3g}':>6} out")
        return (f"{mark} [b]{format.esc(entry.name if entry else m.model):<22}[/] [dim]{format.esc(alias):<15}[/]"
                f"[dim]{size:>5}[/]  {cost}\n"
                f"  [dim]{format.esc(entry.purpose) + ' · ' if entry else ''}{where}[/]")

    def on_option_list_option_selected(self, message: OptionList.OptionSelected) -> None:
        self.dismiss(message.option_id)
