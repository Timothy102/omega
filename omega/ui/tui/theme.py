"""The TUI's look, in three flavours picked with `/theme` and remembered in
~/.omega/ui.json.

`system` (the default) paints no colours of its own: every surface is the
terminal's own background, text is its foreground, and the accents are its
16-colour palette, so omega looks like any other program in that terminal --
light in a light terminal, dark in a dark one, and always in the user's own
palette. `light` and `dark` are Textual's painted palettes for anyone whose
terminal disagrees with how they want omega to look."""
from __future__ import annotations

import os
import re
import select
import sys
import termios
import time
import tty

from textual.theme import Theme

CHOICES = ("system", "light", "dark")
DEFAULT = "system"

SYSTEM_THEME = Theme(
    name="omega-system",
    ansi=True,
    primary="ansi_blue",
    secondary="ansi_cyan",
    warning="ansi_yellow",
    error="ansi_red",
    success="ansi_green",
    accent="ansi_blue",
    foreground="ansi_default",
    background="ansi_default",
    surface="ansi_default",
    panel="ansi_default",
    boost="ansi_default",
    dark=True,
    variables={
        "ansi-background": "ansi_default",
        "ansi-foreground": "ansi_default",
        "border": "ansi_blue",
        "border-blurred": "ansi_bright_black",
        "block-cursor-foreground": "ansi_bright_white",
        "block-cursor-background": "ansi_blue",
        "block-cursor-blurred-foreground": "ansi_default",
        "block-cursor-blurred-background": "ansi_bright_black",
        "input-cursor-background": "ansi_default",
        "input-cursor-foreground": "ansi_default",
        "input-cursor-text-style": "reverse",
        "input-selection-background": "ansi_blue",
        "input-selection-foreground": "ansi_bright_white",
        "screen-selection-background": "ansi_blue",
        "screen-selection-foreground": "ansi_bright_white",
        "scrollbar": "ansi_bright_black",
        "scrollbar-hover": "ansi_bright_black",
        "scrollbar-active": "ansi_blue",
        "scrollbar-background": "ansi_default",
        "scrollbar-background-hover": "ansi_default",
        "scrollbar-background-active": "ansi_default",
        "scrollbar-corner-color": "ansi_default",
    },
)

_TEXTUAL_THEME = {"system": SYSTEM_THEME.name, "light": "textual-light", "dark": "textual-dark"}

# Pygments styles for rich's `Markdown` code fences and `Syntax` blocks. The
# system flavour's `ansi_dark` is rich's palette-only style: no painted block
# background, so a code fence sits flat on the terminal like everything else.
_CODE = {"system": "ansi_dark", "light": "default", "dark": "monokai"}


def normalize(choice: object) -> str:
    return choice if isinstance(choice, str) and choice in CHOICES else DEFAULT


def textual_theme(choice: str) -> str:
    return _TEXTUAL_THEME[normalize(choice)]


def rule_color(choice: str) -> str:
    """Hairlines. Without a known background, the grey every palette has."""
    shaded = shade(normalize(choice), 0.16)
    return "ansi_bright_black" if shaded == "transparent" else shaded


def code_theme(choice: str) -> str:
    return _CODE[normalize(choice)]


def current_code_theme(app: object) -> str:
    """The code theme for whichever app a widget is mounted in -- the
    onboarding wizard and any test harness app fall back to the system look."""
    return code_theme(str(getattr(app, "theme_choice", DEFAULT)))


RGB = tuple[int, int, int]
BACKGROUND: RGB | None = None  # the terminal's, once `detect` has asked


def detect() -> None:
    """Ask the terminal for its background colour (OSC 11), so shading can be
    a step away from it in either direction. Silent terminals get no shading."""
    global BACKGROUND
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    fd = sys.stdin.fileno()
    before = termios.tcgetattr(fd)
    answer = b""
    try:
        tty.setcbreak(fd)
        os.write(sys.stdout.fileno(), b"\x1b]11;?\x1b\\")
        deadline = time.monotonic() + 0.15
        while not answer.endswith((b"\x07", b"\x1b\\")):
            if not select.select([fd], [], [], max(0.0, deadline - time.monotonic()))[0]:
                break
            answer += os.read(fd, 64)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, before)
    found = re.search(rb"rgb:([0-9a-f]+)/([0-9a-f]+)/([0-9a-f]+)", answer, re.I)
    if found:
        red, green, blue = (int(part[:2], 16) for part in found.groups())
        BACKGROUND = red, green, blue


def shade(choice: str, amount: float) -> str:
    """The background moved `amount` of the way towards its text colour."""
    base = {"light": (224, 224, 224), "dark": (18, 18, 18)}.get(choice, BACKGROUND)
    if base is None:
        return "transparent"
    towards = 0 if sum(base) > 382 else 255
    return "#" + "".join(f"{round(c + (towards - c) * amount):02x}" for c in base)
