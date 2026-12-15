"""Slash commands. Each is one function; `/help` and the suggestions are read
from this table."""
from __future__ import annotations

import asyncio
import difflib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ... import checkpoint, compact, export, inbox, subagent, verify
from ...memory import consolidate
from . import theme
from .modals import ConfirmScreen, ConnectionsScreen, DiffScreen, SessionsScreen
from .panel.memory import MemoryScreen

if TYPE_CHECKING:
    from .app import OmegaApp

Run = Callable[["OmegaApp", str], Awaitable[None]]
EFFORTS = ("low", "medium", "high", "xhigh")


@dataclass(frozen=True)
class Command:
    about: str
    run: Run


COMMANDS: dict[str, Command] = {}


def command(name: str, about: str) -> Callable[[Run], Run]:
    def add(run: Run) -> Run:
        COMMANDS[f"/{name}"] = Command(about, run)
        return run
    return add


async def dispatch(app: OmegaApp, text: str) -> None:
    name, _, arg = text.partition(" ")
    found = COMMANDS.get("/help" if name == "?" else name)
    if found is None:
        close = difflib.get_close_matches(name, COMMANDS, n=1)
        app.say(f"no command {name}" + (f", did you mean {close[0]}?" if close else ""))
        return
    await found.run(app, arg.strip())


@command("new", "start a fresh session")
async def _new(app: OmegaApp, _arg: str) -> None:
    app.action_new_session()


@command("sessions", "go back to an earlier session")
async def _sessions(app: OmegaApp, _arg: str) -> None:
    rows = await app.other_sessions()
    if not rows:
        app.say("no other sessions in this folder")
    elif chosen := await app.push_screen_wait(SessionsScreen(rows)):
        app.open_session(chosen)


@command("build", "make changes")
async def _build(app: OmegaApp, _arg: str) -> None:
    app.set_mode("build")


@command("plan", "read and plan, change nothing")
async def _plan(app: OmegaApp, _arg: str) -> None:
    app.set_mode("plan")


@command("discuss", "think it through together")
async def _discuss(app: OmegaApp, _arg: str) -> None:
    app.set_mode("discuss")


@command("model", "switch model")
async def _model(app: OmegaApp, arg: str) -> None:
    if arg:
        app.set_model(arg)
    else:
        await app.choose_model()


@command("effort", " | ".join(EFFORTS))
async def _effort(app: OmegaApp, arg: str) -> None:
    if arg not in EFFORTS:
        app.say(f"/effort takes {', '.join(EFFORTS)}")
    else:
        app.set_effort(arg)


@command("mcp", "integrations: sign in, switch on and off")
async def _mcp(app: OmegaApp, _arg: str) -> None:
    await app.push_screen_wait(ConnectionsScreen())


@command("agents", "what each agent is doing; /agents stop <id>")
async def _agents(app: OmegaApp, arg: str) -> None:
    if arg.startswith("stop "):
        agent_id = arg.removeprefix("stop ").strip()
        app.say(f"stopped {agent_id}" if subagent.stop(agent_id) else f"no running agent {agent_id}")
        return
    app.say("\n".join(f"{r.id}  {r.kind}  {'working' if r.busy else 'finished'}  "
                      f"{' '.join(str(r.history[0]['content']).split())[:80] if r.history else ''}"
                      for r in subagent.RUNS.values()) or "no agents yet")


@command("diff", "everything changed in this session")
async def _diff(app: OmegaApp, _arg: str) -> None:
    text = await asyncio.to_thread(checkpoint.diff, app.sess.id, cwd=app.sess.cwd)
    await app.push_screen_wait(DiffScreen(None, "changes in this session", diff_text=text))


@command("undo", "take back the last turn's file changes, or the last n")
async def _undo(app: OmegaApp, arg: str) -> None:
    steps = int(arg) if arg.isdigit() else 1
    what = "the last turn's file changes" if steps == 1 else f"the file changes of the last {steps} turns"
    if await app.push_screen_wait(ConfirmScreen("undo", {}, f"take back {what}?")):
        app.say(await asyncio.to_thread(checkpoint.undo, app.sess.id, steps, cwd=app.sess.cwd))


@command("verify", "run this project's checks now")
async def _verify(app: OmegaApp, _arg: str) -> None:
    checks = await asyncio.to_thread(verify.detect, app.sess.cwd)
    results = await asyncio.to_thread(verify.run, checks, app.sess.cwd) if checks else []
    app.say("\n".join(f"{'✓' if r.ok else '✗'} {r.check.name}" for r in results) or "no checks found here")


@command("compact", "shrink the conversation to a summary")
async def _compact(app: OmegaApp, _arg: str) -> None:
    if app.working:
        app.say("not while a turn is running")
        return
    app.say(await compact.compact(app.cfg, app.history) or "nothing to compact")


@command("cost", "tokens and money so far")
async def _cost(app: OmegaApp, _arg: str) -> None:
    app.say(app.meter.report())


@command("export", "save the conversation as Markdown")
async def _export(app: OmegaApp, arg: str) -> None:
    app.say(f"saved {export.write(app.history, app.sess.id, arg or None)}")


@command("memory-gc", "tidy up saved memories")
async def _memory_gc(app: OmegaApp, _arg: str) -> None:
    for scope in ("project", "global"):
        app.say(await consolidate.run(app.cfg, scope, force=True))


@command("theme", " | ".join(theme.CHOICES))
async def _theme(app: OmegaApp, arg: str) -> None:
    if arg in theme.CHOICES:
        app.set_theme_choice(arg)
    else:
        app.say(f"/theme takes {', '.join(theme.CHOICES)}")


@command("context", "what is filling the window, and the cost")
async def _context(app: OmegaApp, _arg: str) -> None:
    app.action_tab("context")


@command("files", "every file used here")
async def _files(app: OmegaApp, _arg: str) -> None:
    app.action_tab("files")


@command("memory", "what omega remembers, as a graph")
async def _memory(app: OmegaApp, _arg: str) -> None:
    tab = app.details.memory
    await app.push_screen_wait(MemoryScreen(tab.cwd, tab.since))


@command("git", "changes and recent commits")
async def _git(app: OmegaApp, _arg: str) -> None:
    app.action_tab("git")


@command("help", "this list")
async def _help(app: OmegaApp, _arg: str) -> None:
    rows = [(name, c.about) for name, c in COMMANDS.items()]
    keys = [("enter", "send; while working, goes in at the next step"), ("esc", "take back, clear, or stop"),
            ("shift+enter", "new line"), ("shift+tab", "switch mode"), ("ctrl+o", "model"),
            ("ctrl+n", "new session"), ("ctrl+b", "sessions on the left"),
            ("ctrl+g", "context, files, memory and git on the right"),
            ("click a ▸ line", "see every step behind it"), ("ctrl+d", "quit")]
    app.say("\n".join(f"{a:<16}{b}" for a, b in [*rows, ("", ""), *keys]))


@command("quit", "leave")
async def _quit(app: OmegaApp, _arg: str) -> None:
    inbox.drain()
    app.exit()
