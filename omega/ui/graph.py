"""A small node graph drawn with characters: where things go, then how they
look. Knows nothing about what the nodes mean."""
from __future__ import annotations

import math
from dataclasses import dataclass

from textual.content import Content

Link = tuple[int, int]
Spot = tuple[int, int]  # column, row

_DOTS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))  # braille, by row then column
_STEPS = 120


@dataclass(frozen=True)
class Node:
    label: str
    glyph: str
    style: str


def layout(count: int, links: list[Link], width: int, height: int) -> list[Spot]:
    """Linked nodes pull together, all nodes push apart. Starts from a circle,
    so the same graph always lands the same way."""
    if count == 0:
        return []
    points = [[math.cos(2.4 * i) * math.sqrt(i + 0.5), math.sin(2.4 * i) * math.sqrt(i + 0.5)] for i in range(count)]
    for step in range(_STEPS):
        force = [[-0.02 * x, -0.02 * y] for x, y in points]
        for i in range(count):
            for j in range(i):
                dx, dy = points[i][0] - points[j][0], points[i][1] - points[j][1]
                push = 1 / (dx * dx + dy * dy + 0.01)
                for k, sign in ((i, 1), (j, -1)):
                    force[k][0] += sign * dx * push
                    force[k][1] += sign * dy * push
        for a, b in links:
            for axis in (0, 1):
                pull = (points[b][axis] - points[a][axis]) * 0.4
                force[a][axis] += pull
                force[b][axis] -= pull
        heat = 0.5 * (1 - step / _STEPS)
        for point, (fx, fy) in zip(points, force, strict=True):
            size = math.hypot(fx, fy) or 1.0
            point[0] += fx / size * min(size, heat)
            point[1] += fy / size * min(size, heat)
    return _fit(points, width, height)


def _fit(points: list[list[float]], width: int, height: int) -> list[Spot]:
    """Fill the box, one node to a row where there is room, so labels do not
    run into each other."""
    xs = [p[0] for p in points]
    room = max(1, width - 1 - min(18, width // 3))  # labels hang off to the right
    span = (max(xs) - min(xs)) or 1.0
    order = sorted(range(len(points)), key=lambda i: points[i][1])
    rows = {i: round((n + 0.5) * height / len(order) - 0.5) for n, i in enumerate(order)}
    return [(round((p[0] - min(xs)) / span * room) if len(points) > 1 else room // 2,
             min(height - 1, rows[i])) for i, p in enumerate(points)]


def draw(nodes: list[Node], links: list[Link], spots: list[Spot], width: int, height: int,
         chosen: int | None = None) -> Content:
    cells: dict[Spot, tuple[str, str]] = {}
    for hot in (False, True):  # the chosen node's links go on top
        dots: dict[Spot, int] = {}
        for a, b in links:
            if (chosen in (a, b)) is hot:
                _line(dots, spots[a], spots[b])
        cells |= {at: (chr(0x2800 + bits), "$accent" if hot else "$foreground 35%") for at, bits in dots.items()}
    for node, at in zip(nodes, spots, strict=True):
        cells[at] = (node.glyph, node.style)
    for i, (node, (x, y)) in enumerate(zip(nodes, spots, strict=True)):
        taken = [sx for sx, sy in spots if sy == y and sx > x]
        room = (min(taken) if taken else width) - x - 3
        label = node.label if len(node.label) <= room else node.label[:max(0, room - 1)] + "…"
        style = f"bold {node.style}" if i == chosen else node.style
        if room > 2:
            cells |= {(x + 1 + n, y): (c, style) for n, c in enumerate(f" {label} ")}
    rows = [Content.assemble(*(cells.get((x, y), (" ", "")) for x in range(width))) for y in range(height)]
    return Content("\n").join(rows)


def _line(dots: dict[Spot, int], a: Spot, b: Spot) -> None:
    (x0, y0), (x1, y1) = ((x * 2, y * 4 + 2) for x, y in (a, b))
    steps = max(abs(x1 - x0), abs(y1 - y0), 1)
    for n in range(steps + 1):
        x, y = x0 + round((x1 - x0) * n / steps), y0 + round((y1 - y0) * n / steps)
        cell = (x // 2, y // 4)
        dots[cell] = dots.get(cell, 0) | _DOTS[y % 4][x % 2]
