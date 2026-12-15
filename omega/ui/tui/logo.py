"""The labs' own logos: the real image where the terminal can show one inside
text (Ghostty, kitty), coloured blocks everywhere else.

The image travels once; after that a logo is ordinary text. Each cell is the
placeholder character with its row and column as accents, and the text colour
says which image: https://sw.kovidgoyal.net/kitty/graphics-protocol/#unicode-placeholders"""
from __future__ import annotations

import base64
import os
import struct
import zlib
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from textual.color import Color
from textual.content import Content
from textual.style import Style

if TYPE_CHECKING:
    from textual.app import App

_DIR = Path(__file__).parent.parent / "logos"
_CELL = "\U0010eeee"
_PLACE = [chr(c) for c in (0x305, 0x30d, 0x30e, 0x310, 0x312, 0x33d, 0x33e, 0x33f, 0x346, 0x34a, 0x34b, 0x34c,
                           0x350, 0x351, 0x352, 0x357)]
_FIRST_ID = 0x0A0E00
_CHUNK = 4096
_ids: dict[tuple[Path, int, int], int] = {}


def _has_images() -> bool:
    env = os.environ
    return "TMUX" not in env and (env.get("TERM_PROGRAM", "").lower() == "ghostty" or "kitty" in env.get("TERM", ""))


def draw(app: App[object], lab: str, cols: int, rows: int) -> Content:
    """The lab's logo filling `cols` x `rows` cells; nothing for an unknown lab."""
    path = _DIR / ("dark" if app.current_theme.dark else "light") / f"{lab}.png"
    if not lab or not path.exists():
        return Content("")
    if app.is_headless or not _has_images():
        return _blocks(path, cols, rows, app.theme_variables["background"])
    if (path, cols, rows) not in _ids:
        _ids[path, cols, rows] = _FIRST_ID + len(_ids)
        _send(app, path, _ids[path, cols, rows], cols, rows)
    style = Style(foreground=Color.parse(f"#{_ids[path, cols, rows]:06x}"))
    return Content("\n").join(
        Content.styled("".join(_CELL + _PLACE[y] + _PLACE[x] for x in range(cols)), style) for y in range(rows))


def _send(app: App[object], path: Path, image: int, cols: int, rows: int) -> None:
    if app._driver is None:
        return
    data = base64.b64encode(path.read_bytes()).decode()
    head = f"a=T,U=1,q=2,f=100,i={image},c={cols},r={rows},"
    for at in range(0, len(data), _CHUNK):
        more = int(at + _CHUNK < len(data))
        app._driver.write(f"\x1b_G{head}m={more};{data[at:at + _CHUNK]}\x1b\\")
        head = ""


def _blocks(path: Path, cols: int, rows: int, background: str) -> Content:
    base = Color.parse(background)
    if rows == 1:
        r, g, b, _ = _average(path, 0, 0, 1, 1)
        return Content.styled("●".ljust(cols), Style(foreground=Color(r, g, b)))

    def at(x: int, y: int) -> Color:
        r, g, b, a = _average(path, x / cols, y / rows / 2, (x + 1) / cols, (y + 1) / rows / 2)
        return base.blend(Color(r, g, b), a / 255, 1)

    return Content("\n").join(
        Content.assemble(*(("▀", Style(foreground=at(x, 2 * y), background=at(x, 2 * y + 1))) for x in range(cols)))
        for y in range(rows))


@cache
def _average(path: Path, left: float, top: float, right: float, bottom: float) -> tuple[int, int, int, int]:
    size, pixels = _pixels(path)
    spots = [pixels[y][x * 4:x * 4 + 4] for y in range(int(top * size), int(bottom * size))
             for x in range(int(left * size), int(right * size))]
    weight = sum(p[3] for p in spots) or 1
    r, g, b = (sum(p[i] * p[3] for p in spots) // weight for i in range(3))
    return r, g, b, weight // len(spots)


@cache
def _pixels(path: Path) -> tuple[int, list[bytes]]:
    """Our own logo files only: square, 8-bit RGBA, not interlaced."""
    raw, at, packed = path.read_bytes(), 8, b""
    while at < len(raw):
        length, kind = struct.unpack(">I4s", raw[at:at + 8])
        if kind == b"IDAT":
            packed += raw[at + 8:at + 8 + length]
        at += length + 12
    size = struct.unpack(">I", raw[16:20])[0]
    flat, stride, above, out = zlib.decompress(packed), size * 4, bytes(size * 4), []
    for y in range(size):
        method, *line = flat[y * (stride + 1):(y + 1) * (stride + 1)]
        for i in range(stride):
            a, b, c = (line[i - 4], above[i], above[i - 4]) if i >= 4 else (0, above[i], 0)
            line[i] = (line[i] + (0, a, b, (a + b) // 2, _paeth(a, b, c))[method]) & 255
        above = bytes(line)
        out.append(above)
    return size, out


def _paeth(a: int, b: int, c: int) -> int:
    guess = a + b - c
    return min((a, b, c), key=lambda v: abs(guess - v))
