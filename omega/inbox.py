"""Messages waiting for the agent: what the user typed while it was working,
and news from background jobs and agents.

`loop.run_agent` drains it between rounds, so a correction lands on the next
step instead of after the turn. When the agent is idle the UI takes over:
`ON_PUSH` tells it there is something to wake up for."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

ON_PUSH: Callable[[], None] | None = None


@dataclass(frozen=True)
class Item:
    text: str
    source: str  # "user", or the id of the job or agent it came from


_items: list[Item] = []


def push(text: str, source: str = "user") -> None:
    _items.append(Item(text, source))
    if ON_PUSH is not None:
        ON_PUSH()


def drain() -> list[Item]:
    items = _items[:]
    _items.clear()
    return items


def take_back() -> str | None:
    """The user's last unread message, returned for editing."""
    last = next((i for i in reversed(_items) if i.source == "user"), None)
    if last is not None:
        _items.remove(last)
    return last.text if last else None


def pending() -> list[Item]:
    return _items[:]


def forget(source: str) -> None:
    """Drop news the agent has already read for itself."""
    _items[:] = [i for i in _items if i.source != source]
