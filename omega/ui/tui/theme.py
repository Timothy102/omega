"""The look: near-black, one hot colour, no boxes. The hot colour marks what
is yours: your words, your line, the row you are on. `/theme light` is the
same design on paper; `/theme system` (the default) follows the OS."""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import sys

from pygments.token import Token
from textual.highlight import HighlightTheme
from textual.theme import Theme

CHOICES = ("system", "dark", "light")
DEFAULT = "system"
_UTF8 = 0x08000100


def _theme(name: str, *, dark: bool, hot: str, ink: str, page: str, code: str, raised: str, rule: str,
           success: str, error: str, warning: str) -> Theme:
    return Theme(name=name, dark=dark, primary=hot, accent=hot, secondary=ink, foreground=ink,
                 background=page, surface=page, panel=page, success=success, error=error, warning=warning,
                 variables={
                     "rule": rule, "code": code, "raised": raised,
                     "block-cursor-foreground": hot, "block-cursor-background": raised,
                     "block-cursor-text-style": "none",
                     "block-cursor-blurred-foreground": ink, "block-cursor-blurred-background": raised,
                     "input-selection-background": rule,
                     "screen-selection-background": rule,
                     "scrollbar": rule, "scrollbar-hover": hot, "scrollbar-active": hot,
                     "scrollbar-background": page, "scrollbar-background-hover": page,
                     "scrollbar-background-active": page, "scrollbar-corner-color": page})


THEMES = (
    _theme("dark", dark=True, hot="#ff5a1f", ink="#f2f2ef", page="#0b0c0c", code="#131515", raised="#1c1e1e",
           rule="#333737", success="#8fd694", error="#ff4d5e", warning="#ffc247"),
    _theme("light", dark=False, hot="#d43d00", ink="#151716", page="#fbfaf7", code="#f3f1ec", raised="#ebe8e1",
           rule="#cfcbc2", success="#1c7a3a", error="#c4162a", warning="#8a5a00"),
)


def _macos_theme() -> str | None:
    path = ctypes.util.find_library("CoreFoundation")
    if not path:
        return None
    cf = ctypes.CDLL(path)
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFPreferencesCopyAppValue.restype = ctypes.c_void_p
    cf.CFPreferencesCopyAppValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    any_app = ctypes.c_void_p.in_dll(cf, "kCFPreferencesAnyApplication")
    key = cf.CFStringCreateWithCString(None, b"AppleInterfaceStyle", _UTF8)
    if not key:
        return None
    val = None
    try:
        val = cf.CFPreferencesCopyAppValue(key, any_app)
        if not val:
            return "light"
        buf = ctypes.create_string_buffer(32)
        if cf.CFStringGetCString(val, buf, len(buf), _UTF8):
            return "dark" if buf.value.decode("utf-8", "ignore").lower() == "dark" else "light"
        return "light"
    finally:
        if val:
            cf.CFRelease(val)
        cf.CFRelease(key)


def system_theme() -> str:
    """Return 'light' or 'dark' to match the OS/terminal appearance."""
    if sys.platform == "darwin":
        try:
            detected = _macos_theme()
            if detected is not None:
                return detected
        except Exception:
            pass
    colorfgbg = os.environ.get("COLORFGBG", "")
    if ";" in colorfgbg:
        try:
            bg = int(colorfgbg.rsplit(";", 1)[-1])
            return "light" if bg == 7 or bg >= 9 else "dark"
        except ValueError:
            pass
    return "dark"


def normalize(choice: object) -> str:
    return choice if isinstance(choice, str) and choice in CHOICES else DEFAULT


def resolve(choice: object) -> str:
    picked = normalize(choice)
    return system_theme() if picked == "system" else picked


class Ink(HighlightTheme):
    """Code in ink: structure hot, strings green, comments faint, names plain."""

    STYLES = {
        Token.Comment: "$foreground 50%",
        Token.Keyword: "$accent",
        Token.Operator.Word: "$accent",
        Token.Name.Decorator: "$accent",
        Token.Name.Function: "bold",
        Token.Name.Class: "bold",
        Token.Literal.String: "$success",
        Token.Literal.Number: "$warning",
        Token.Generic.Inserted: "$success",
        Token.Generic.Deleted: "$error",
        Token.Generic.Heading: "bold",
        Token.Generic.Subheading: "$foreground 50%",
    }


_NAMED = {"green": "$success", "red": "$error", "yellow": "$warning", "cyan": "dim", "blue": "$accent"}


def tint(markup: str) -> str:
    """`ui.format` writes terminal colour names; these are this theme's."""
    return re.sub(rf"(?<!\\)(\[/?(?:bold )?)({'|'.join(_NAMED)})\]", lambda m: f"{m[1]}{_NAMED[m[2]]}]", markup)
