"""The look: near-black, one hot colour, no boxes. The hot colour marks what
is yours: your words, your line, the row you are on. `/theme light` is the
same design on paper."""
from __future__ import annotations

import re

from pygments.token import Token
from textual.highlight import HighlightTheme
from textual.theme import Theme

CHOICES = ("dark", "light")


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


def normalize(choice: object) -> str:
    return choice if isinstance(choice, str) and choice in CHOICES else CHOICES[0]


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
