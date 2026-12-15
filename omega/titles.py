"""A name for a session: the model's once it has run, a tidied first line of
the prompt until then."""
from __future__ import annotations

import re

from . import llm, session
from .config import Config

_ASK = """Name this coding session in 2 to 5 words, like a tab title: what is being worked on, not how or \
that someone asked. Keep PR and ticket numbers. Sentence case, no quotes, no full stop. Reply with the name only.

<messages_from_the_user>
{prompt}
</messages_from_the_user>"""
_PULL = re.compile(r"https?://github\.com/[^/\s]+/([^/\s]+)/(?:pull|issues)/(\d+)[^\s,]*")
_URL = re.compile(r"https?://(?:www\.)?([^\s,]+)")
_FILLER = re.compile(r"^(?:(?:ok(?:ay)?|so|hey|listen(?: up)?|please|now|can you|could you|help me(?: to)?|"
                     r"i (?:need|want) (?:you )?(?:to)?|we (?:are gonna|are going to|want to|need to))\b[\s,.:–-]*)+",
                     re.I)


def _short(link: re.Match[str]) -> str:
    return "/".join(link[1].rstrip("/").split("/")[-2:])


def tidy(prompt: str) -> str:
    text = " ".join(_URL.sub(_short, _PULL.sub(r" \1#\2 ", prompt)).split()).lstrip("❯>#-* ")
    text = _FILLER.sub("", text) or text
    text = text.replace(" ,", ",")
    return text if "#" in text.split(" ")[0] else text[:1].upper() + text[1:]


def of(sess: session.Session) -> str:
    return sess.title or tidy(sess.first_prompt(400))


def digest(history: list[session.Message]) -> str:
    """Openers are often just a link; the next messages say what it was about."""
    said = [str(m.get("content") or "") for m in history if m.get("role") == "user" and not session.is_marker(m)]
    return "\n---\n".join(text[:1500] for text in said[:3])


async def ask(cfg: Config, prompt: str) -> str:
    llm.CONVERSATION.set("")
    text = ""
    async for kind, payload in llm.stream(cfg.role("subagent_fast"),
                                          [{"role": "user", "content": _ASK.format(prompt=prompt[:4000])}]):
        if kind == "text":
            text += str(payload)
    name = " ".join(text.split()).strip("\"'.*")
    return name if 0 < len(name) <= 60 else ""
