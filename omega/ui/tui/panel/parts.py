"""Pieces every tab is made of."""
from __future__ import annotations

from pathlib import Path

from textual.message import Message

from ... import format

_BLOCKS = "▁▂▃▄▅▆▇█"


class RunCommand(Message):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text


class Mention(Message):
    """Put this file in the message being typed."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path


def section(title: str, width: int, note: str = "") -> str:
    label, tail = title.upper(), f" {note}" if note else ""
    return f"[bold]{label}[/] [$rule]{'─' * max(1, width - len(label) - len(tail) - 1)}[/][dim]{format.esc(tail)}[/]"


def spread(left: str, right: str, width: int) -> str:
    """One line with a value at its far end. Plain text in, so it can be measured."""
    left = format.truncate_right(left, max(1, width - len(right) - 1))
    return f"{format.esc(left)}{' ' * max(1, width - len(left) - len(right))}[dim]{format.esc(right)}[/]"


def spark(values: list[int], width: int) -> str:
    """All of it, however long: each column is the peak of its stretch."""
    n = min(width, len(values))
    shown = [max(values[i * len(values) // n:(i + 1) * len(values) // n]) for i in range(n)]
    top = max(shown, default=0) or 1
    return "".join(_BLOCKS[min(7, v * 8 // top)] for v in shown)


def stacked(parts: list[tuple[str, int]], limit: int, width: int) -> str:
    """(colour, size) side by side on a track `limit` long."""
    out, filled = "", 0
    for color, size in parts:
        cells = min(width - filled, max(1, round(size / limit * width))) if size else 0
        out, filled = out + f"[{color}]{'█' * cells}[/]", filled + cells
    return out + f"[$raised]{'█' * (width - filled)}[/]"
