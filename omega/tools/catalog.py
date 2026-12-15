"""find_tools, call_tool: the way to every MCP tool without listing them all
in the prompt."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from . import I, S, ToolArgs, ToolEntry, deferred, invoke, signature, tool

_FULL = 4  # matches shown with their parameters; the rest get one line


def _tokens(text: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", spaced.lower()) if len(w) > 1}


def rank(query: str, tools: dict[str, ToolEntry]) -> list[str]:
    """Rare words decide, and a word in the name outweighs one in the
    description: "create linear issue" must not lose to every tool whose blurb
    happens to say "create"."""
    docs = {n: (_tokens(n.removeprefix("mcp__")), _tokens(t.schema["function"].get("description") or ""))
            for n, t in tools.items()}
    weight = {w: math.log(1 + len(docs) / (1 + sum(w in a or w in b for a, b in docs.values())))
              for w in _tokens(query)}
    scores = {n: sum(v * (3 * (w in name) + (w in about)) for w, v in weight.items())
              for n, (name, about) in docs.items()}
    return sorted((n for n, s in scores.items() if s > 0), key=lambda n: -scores[n])


@tool("find_tools", "Search the tools of every connected integration (Linear, Notion, Slack, Sentry, ...) by "
      "what you want to do. Returns exact names and parameters for call_tool. An empty query lists the servers.",
      {"query": S, "limit": I}, ["query"])
async def _find_tools(query: str, limit: int = 10) -> str:
    from .. import mcp
    await mcp.ensure_loaded()
    tools = deferred()
    names = rank(query, tools)[:limit]
    if not names:
        # Never a dead end: say what there is, and what is missing and why.
        return f"{'No tool matches ' + repr(query) + '. ' if query else ''}Integrations: {mcp.summary_line()}"
    found = "\n\n".join(_describe(n, tools[n], full=i < _FULL) for i, n in enumerate(names))
    return found + _unreachable(query)


def _unreachable(query: str) -> str:
    """A server named in the query that cannot answer it, or the model takes
    its absence from the matches to mean the integration does not exist."""
    from .. import mcp
    named = [f"{name} needs sign-in: the user can do that with /mcp" if st.state == "needs_auth" else
             f"{name} is not reachable: {(st.error or 'unknown error')[:120]}"
             for name, st in mcp.status().items()
             if st.state in ("needs_auth", "error") and _tokens(name) & _tokens(query)]
    return "\n\n" + "\n".join(named) if named else ""


def _describe(name: str, entry: ToolEntry, full: bool) -> str:
    fn = entry.schema["function"]
    about = " ".join((fn.get("description") or "").split())
    if not full:
        return f"{name}: {about[:120]}"
    return f"{name}\n  {about[:600]}\n  arguments: {signature(fn.get('parameters') or {})}"


@tool("call_tool", "Call an integration's tool by the exact name find_tools gave.",
      {"name": S, "arguments": {"type": "object"}}, ["name"], mutates=True)
async def _call_tool(name: str, arguments: ToolArgs | None = None) -> str:
    from .. import mcp
    if name not in deferred():
        await mcp.ensure_loaded()
    entry = deferred().get(name)
    if entry is None:
        close = rank(name, deferred())[:5]
        return f"error: no tool named {name!r}.{' Closest: ' + ', '.join(close) if close else ''}"
    return await invoke(entry.fn, _as_declared(arguments or {}, entry))


def _as_declared(arguments: ToolArgs, entry: ToolEntry) -> ToolArgs:
    """Decode values sent as JSON strings where the tool declares a structure."""
    props: dict[str, Any] = entry.schema["function"]["parameters"].get("properties") or {}
    out = dict(arguments)
    for key, value in arguments.items():
        if isinstance(value, str) and props.get(key, {}).get("type") in ("array", "object"):
            try:
                out[key] = json.loads(value)
            except json.JSONDecodeError:
                pass
    return out
