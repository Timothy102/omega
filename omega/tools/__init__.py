"""The tool registry and the one path every tool call takes.

`run` is a short pipeline: resolve -> decode -> authorize -> execute -> fit.
The tools themselves live beside this file, one module per kind, and register
on import (see the bottom)."""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from .. import events, hooks, permissions
from ..config import HookRule
from ..events import Option
from ..llm import ToolCall

ToolArgs = dict[str, Any]
ToolFn = Callable[..., Any]
Params = dict[str, Any]

# JSON Schema atoms shared by every tool module.
S: Params = {"type": "string"}
I: Params = {"type": "integer"}
B: Params = {"type": "boolean"}


@dataclass(frozen=True)
class ToolEntry:
    fn: ToolFn
    locks_path: str | None
    mutates: bool
    deferred: bool
    schema: dict[str, Any]


REGISTRY: dict[str, ToolEntry] = {}

# The most that re-enters the model's context from one call, whatever the tool.
MAX_INLINE_CHARS = 32_000

# Set by the UI. None means nobody is there to ask (scripted / --yolo).
CONFIRM: Callable[[str, ToolArgs, str], Awaitable[bool]] | None = None
ASK_USER: Callable[[str, list[Option], bool], Awaitable[str]] | None = None
# One prompt on screen at a time, however many calls run in parallel.
prompt_lock = asyncio.Lock()

# Set per session and per turn by the UI and `loop.run_turn`.
SESSION_ID: str | None = None
HOOK_RULES: dict[str, list[HookRule]] = {}
EMIT: Callable[[events.Event], None] | None = None
TAINTED = False

_path_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

# What plan mode, discuss mode and research subagents may call. `bash` and
# `call_tool` are in it because `_looks_only` holds them to commands and MCP
# tools that change nothing.
READ_ONLY = {"read", "grep", "glob", "bash", "bash_status", "recall", "subagent", "find_tools", "call_tool",
             "fetch_result", "list_artifacts", "ask_user", "skill", "web_search", "web_fetch"}

# Results that are already bounded, page themselves, or must stay whole.
_INLINE = {"read", "write", "edit", "remember", "supersede", "link", "ask_user", "save_artifact",
           "update_artifact", "fetch_result", "list_artifacts", "skill", "find_tools"}

_OFFLOAD_RE = re.compile(r"saved as artifact ([0-9a-f]{8})")


def set_tainted(value: bool) -> None:
    global TAINTED
    TAINTED = value


# ---- registry ----------------------------------------------------------------


def tool(name: str, description: str, params: Params, required: list[str],
         locks_path: str | None = None, mutates: bool = False) -> Callable[[ToolFn], ToolFn]:
    def wrap(fn: ToolFn) -> ToolFn:
        REGISTRY[name] = ToolEntry(
            fn=fn, locks_path=locks_path, mutates=mutates, deferred=False,
            schema={"type": "function", "function": {
                "name": name, "description": description,
                "parameters": {"type": "object", "properties": params, "required": required}}})
        return fn
    return wrap


def schemas(names: set[str] | None = None) -> list[dict[str, Any]]:
    """Deferred tools stay out: they are reached through find_tools/call_tool
    instead of costing tokens, and cache stability, on every request."""
    return [t.schema for n, t in REGISTRY.items() if not t.deferred and (names is None or n in names)]


def deferred() -> dict[str, ToolEntry]:
    return {n: t for n, t in REGISTRY.items() if t.deferred}


# ---- text --------------------------------------------------------------------


def truncate(text: str, limit: int = MAX_INLINE_CHARS) -> str:
    """Head and tail: failing output puts the error at the end."""
    if len(text) <= limit:
        return text
    head, tail = int(limit * 0.6), int(limit * 0.4)
    return f"{text[:head]}\n... [truncated {len(text) - head - tail} chars from the middle] ...\n{text[-tail:]}"


def offload_info(result: str) -> tuple[bool, str | None]:
    m = _OFFLOAD_RE.search(result)
    return (bool(m), m.group(1) if m else None)


def is_error_result(text: str) -> bool:
    return text.startswith("error:") or ("<untrusted" in text and '"error"' in text)


def signature(schema: Params, limit: int = 3000) -> str:
    """A tool's parameters as a compact TypeScript-ish type.

    Keeps every parameter at about a third the size of the JSON Schema. Listing
    bare names made the model guess, and "Input validation error" was the most
    common integration failure in real sessions."""
    defs = {**(schema.get("definitions") or {}), **(schema.get("$defs") or {})}

    def render(node: Any, depth: int) -> str:
        if not isinstance(node, dict) or depth > 6:
            return "any"
        if isinstance(node.get("$ref"), str):
            return render(defs.get(node["$ref"].rsplit("/", 1)[-1], {}), depth + 1)
        if "const" in node:
            return json.dumps(node["const"])
        if isinstance(node.get("enum"), list):
            return " | ".join(json.dumps(v) for v in node["enum"][:40])
        for key, joint in (("anyOf", " | "), ("oneOf", " | "), ("allOf", " & ")):
            if isinstance(node.get(key), list):
                return joint.join(dict.fromkeys(render(v, depth + 1) for v in node[key]))
        kind = node.get("type")
        if isinstance(kind, list):
            return " | ".join(map(str, kind))
        if kind == "array":
            inner = render(node.get("items"), depth + 1)
            return f"({inner})[]" if " " in inner else f"{inner}[]"
        props = node.get("properties")
        if not isinstance(props, dict) or not props:
            return str(kind or "any")
        required = set(node.get("required") or [])
        return "{ " + ", ".join(field(n, props[n], n in required, depth)
                                for n in sorted(props, key=lambda n: n not in required)) + " }"

    def field(name: str, prop: Any, required: bool, depth: int) -> str:
        note = " ".join(str(prop.get("description") or "").split()) if isinstance(prop, dict) else ""
        return (f"{name}{'' if required else '?'}: {render(prop, depth + 1)}"
                + (f" /* {note[:140]} */" if note and depth < 2 else ""))

    text = render(schema, 0)
    return text if len(text) <= limit else text[:limit] + " …"


# ---- the pipeline ------------------------------------------------------------


class Refused(Exception):
    """Ends a call with a message for the model instead of a result."""


async def run(call: ToolCall, allowed: set[str] | None = None) -> str:
    """`allowed` is enforced here, not just left out of the schema list: a model
    can still emit a call to a tool it was never shown."""
    try:
        call = _resolve(call)
        if allowed is not None and call.name not in allowed:
            raise Refused(f"tool {call.name!r} is not permitted in this mode "
                          f"(allowed: {', '.join(sorted(allowed))})")
        entry = REGISTRY.get(call.name)
        if entry is None:
            raise Refused(f"unknown tool {call.name!r}. Available: {', '.join(sorted(allowed or _visible()))}")
        args = _decode(call, entry)
        if allowed is not None and "write" not in allowed:
            _looks_only(call.name, args)
        await _authorize(call.name, args)
        result = await _execute(entry, call.name, args)
    except Refused as e:
        return f"error: {e}"
    except Exception as e:
        return f"error: {type(e).__name__}: {e}"
    return _fit(call.name, result)


def _visible() -> set[str]:
    return {n for n, t in REGISTRY.items() if not t.deferred}


def _resolve(call: ToolCall) -> ToolCall:
    """Having read a name in find_tools, models often call it directly. That is
    clear enough to honour."""
    if not call.name.startswith("mcp__"):
        return call
    return replace(call, name="call_tool",
                   arguments=json.dumps({"name": call.name, "arguments": call.args()}))


def _decode(call: ToolCall, entry: ToolEntry) -> ToolArgs:
    """Parse arguments, undoing the two mistakes models make most: sending a
    list or object as a JSON string, and leaving out a required field."""
    params = entry.schema["function"]["parameters"]
    props: Params = params.get("properties") or {}
    args = call.args()
    for name, value in args.items():
        if isinstance(value, str) and props.get(name, {}).get("type") not in (None, "string"):
            try:
                args[name] = json.loads(value)
            except json.JSONDecodeError:
                pass
    missing = [n for n in params.get("required") or [] if n not in args]
    unknown = [n for n in args if n not in props]
    if missing or unknown:
        problem = " and ".join([f"missing {', '.join(missing)}"] * bool(missing)
                               + [f"unknown argument {', '.join(unknown)}"] * bool(unknown))
        raise Refused(f"{call.name}: {problem}. It takes {signature(params)}")
    return args


def _looks_only(name: str, args: ToolArgs) -> None:
    if name == "bash" and (args.get("background") or not permissions.only_looks(str(args.get("command", "")))):
        raise Refused("that command is not permitted in this mode, which only allows ones known to change "
                      "nothing (ls, cat, rg, git log/diff/show, gh pr view/diff, ...), with no redirection "
                      "or substitution.")
    if name == "call_tool":
        target = REGISTRY.get(str(args.get("name", "")))
        if target is not None and target.mutates:
            raise Refused(f"{args['name']} changes things, which is not permitted in this mode.")


async def _authorize(name: str, args: ToolArgs) -> None:
    verdict, why = permissions.decide(name, args, tainted=TAINTED)
    if verdict == permissions.ASK:
        if CONFIRM is None:
            raise Refused(f"{name} requires confirmation ({why}) but omega is running non-interactively. "
                          f"Re-run in a terminal, or narrow the command.")
        async with prompt_lock:
            # Decided again: a sibling call may have just been answered "always".
            verdict, why = permissions.decide(name, args, tainted=TAINTED)
            if verdict == permissions.ASK and not await CONFIRM(name, args, why):
                raise Refused("denied by user")
    if verdict == permissions.DENY:
        raise Refused(f"refused -- {why}. This is a hard limit; do not retry it or work around it. "
                      f"Tell the user instead.")


async def _execute(entry: ToolEntry, name: str, args: ToolArgs) -> str:
    cwd = os.getcwd()
    if rules := HOOK_RULES.get("pre_tool", []):
        blocked, why = await asyncio.to_thread(hooks.run_pre, rules, name, args, cwd)
        if blocked:
            raise Refused(f"blocked by hook: {why}")
    path = args.get(entry.locks_path) if entry.locks_path else None
    if path:
        async with _path_locks[str(Path(path).expanduser().resolve())]:
            result = await invoke(entry.fn, args)
    else:
        result = await invoke(entry.fn, args)
    if rules := HOOK_RULES.get("post_tool", []):
        appended = await asyncio.to_thread(hooks.run_post, rules, name, args, cwd, result)
        result = f"{result}\n{appended}" if appended else result
    return result


async def invoke(fn: ToolFn, args: ToolArgs) -> str:
    if inspect.iscoroutinefunction(fn):
        return cast(str, await fn(**args))
    return cast(str, await asyncio.to_thread(fn, **args))


def _fit(name: str, result: str) -> str:
    """Anything too big to read at once becomes a file plus a preview."""
    if name not in _INLINE and SESSION_ID is not None:
        from .. import artifacts
        result = artifacts.offload_if_large(result, SESSION_ID)
    if len(result) <= MAX_INLINE_CHARS:
        return result
    marker = (f"\n[inline result capped at {MAX_INLINE_CHARS} chars; narrow "
              f"the query or page with offset/limit for more]")
    return result[:MAX_INLINE_CHARS - len(marker)] + marker


from . import ask, catalog, files, results, search, shell, web  # noqa: E402

__all__ = ["ask", "catalog", "files", "results", "search", "shell", "web"]
