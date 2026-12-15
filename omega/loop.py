"""The agent loop: ask the model, run the tools it calls, repeat."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, cast

from . import checkpoint, compact, events, inbox, llm, prompts, session, subagent, tools
from .config import Config, Role
from .finish import Finisher
from .guard import RepeatGuard
from .llm import ToolCall, Turn
from .session import Message
from .ui import format

MAX_ROUNDS = 1000

MODES: dict[str, tuple[str, set[str] | None]] = {
    "build": (prompts.BUILD, None),
    "plan": (prompts.PLAN, tools.READ_ONLY),
    "discuss": (prompts.DISCUSS, tools.READ_ONLY),
}


@dataclass
class _Running:
    call: ToolCall
    task: asyncio.Task[tuple[str, float]]


@dataclass
class Agent:
    """One conversation being worked on: the main turn, or a subagent."""
    cfg: Config
    role: Role
    system: str
    history: list[Message]
    allowed: set[str] | None = None
    emit: events.Emit = lambda _e: None
    max_rounds: int = MAX_ROUNDS
    max_seconds: float = float("inf")
    subagent_id: str | None = None
    tier: str | None = None
    finisher: Finisher | None = None
    guard: RepeatGuard = field(default_factory=RepeatGuard)

    async def run(self) -> str:
        self.emit(events.ModelUsed(alias=self.role.alias, model=self.role.model,
                                   provider=self.role.provider.name, subagent_id=self.subagent_id))
        try:
            text = await self._rounds()
        finally:
            self.emit(events.Phase("idle"))
        self.emit(events.Done(text))
        return text

    async def _rounds(self) -> str:
        deadline = time.monotonic() + self.max_seconds
        nudged = False
        for n in range(self.max_rounds):
            # Out of budget is not out of work: one last round to report.
            spent = ("time" if time.monotonic() > deadline else "rounds" if n == self.max_rounds - 1 and n else "")
            if spent:
                self._say(prompts.WRAP_UP.format(limit=spent))
            turn = await self._round(final=bool(spent))
            if turn.tool_calls and not spent:
                continue
            if not turn.text.strip() and not nudged and not spent:
                nudged = True
                self._say(prompts.EMPTY)
                continue
            if self._read_inbox():
                continue
            reopen, note = await self.finisher.feedback(self.history) if self.finisher else ("", "")
            if not reopen:
                return turn.text + note
            self._say(reopen)
        return "(stopped without an answer)"

    async def _round(self, final: bool = False) -> Turn:
        self._read_inbox()
        turn, running = await self._ask(tools.schemas(self.allowed), final)
        self._append(turn.as_message())
        if running:
            self.emit(events.Phase("tools"))
            try:
                # In the order asked, each shown as soon as it lands.
                results = await asyncio.gather(*(self._settle(r) for r in running))
            except BaseException:
                await _cancel(running)
                # Every call needs an answer or the saved history is invalid.
                for r in running:
                    self._append(_tool_message(r.call, _partial(r)))
                raise
            for r, text in zip(running, results, strict=True):
                self._append(_tool_message(r.call, text))
        await self._account(turn)
        return turn

    async def _ask(self, schemas: list[dict[str, object]], final: bool) -> tuple[Turn, list[_Running]]:
        try:
            return await self._stream(schemas, final)
        except Exception as e:
            if not llm.is_overflow(e):
                raise
            note = await compact.compact(self.cfg, self.history, keep_last=4)
            if note is None:
                raise
            self.emit(events.Compacted(note))
            return await self._stream(schemas, final)

    async def _stream(self, schemas: list[dict[str, object]], final: bool) -> tuple[Turn, list[_Running]]:
        running: list[_Running] = []
        turn: Turn | None = None
        fallback = self.cfg.model(self.role.fallback_alias) if self.role.fallback_alias else None
        self.emit(events.Phase("waiting"))
        shown = False
        try:
            # The schemas stay even when no call will be honoured: dropping
            # them would change the cached prefix.
            async for kind, payload in llm.stream(self.role, [{"role": "system", "content": self.system},
                                                              *self.history], schemas, fallback=fallback):
                if kind == "phase":
                    self.emit(events.Phase(cast(Literal["waiting", "thinking", "streaming"], payload)))
                elif kind == "reasoning":
                    self.emit(events.ThinkingDelta(cast(str, payload)))
                elif kind == "fallback":
                    self.emit(events.Fallback(*cast(tuple[str, str, str], payload)))
                elif kind == "text":
                    if not shown:
                        self.emit(events.Phase("streaming"))
                    shown = True
                    self.emit(events.TextDelta(cast(str, payload)))
                elif kind == "tool" and not final:
                    running.append(self._start(cast(ToolCall, payload)))
                elif kind == "done":
                    turn = cast(Turn, payload)
        except BaseException:
            await _cancel(running)
            raise
        assert turn is not None, "llm.stream always ends with a 'done' event"
        if final:
            turn.tool_calls = []
        return turn, running

    def _start(self, call: ToolCall) -> _Running:
        blocked = self.guard.blocked(call)
        if blocked:
            self.emit(events.RetryBlocked(name=call.name, attempts=blocked[1]))
        self.emit(events.ToolStart(call_id=self._shown_id(call), name=call.name, args_preview=_preview(call),
                                   subagent_id=self.subagent_id, tier=self.tier, path=_path(call)))
        return _Running(call, asyncio.create_task(self._execute(call, blocked[0] if blocked else None)))

    async def _execute(self, call: ToolCall, blocked: str | None) -> tuple[str, float]:
        started = time.monotonic()
        result = blocked or self._judge(call, await tools.run(call, allowed=self.allowed))
        return result, time.monotonic() - started

    def _judge(self, call: ToolCall, result: str) -> str:
        return self.guard.record(call, result, tools.is_error_result(result))

    async def _settle(self, r: _Running) -> str:
        text, took = await r.task
        offloaded, artifact = tools.offload_info(text)
        size = format.result_char_count(text, offloaded)
        self.emit(events.ToolEnd(
            call_id=self._shown_id(r.call), name=r.call.name, result_preview=text[:4000],
            duration_s=took, offloaded=offloaded, artifact_id=artifact, result_chars=size,
            outcome=format.describe_outcome(r.call.name, text, took, offloaded, artifact, size)))
        return text

    def _shown_id(self, call: ToolCall) -> str:
        """Some providers number calls from zero in every conversation, so two
        agents' calls would share a row on screen."""
        return f"{self.subagent_id}:{call.id}" if self.subagent_id else call.id

    async def _account(self, turn: Turn) -> None:
        used = (turn.prompt_tokens + turn.completion_tokens) or compact.estimate_tokens(
            [{"role": "system", "content": self.system}, *self.history, *tools.schemas(self.allowed)])
        self.emit(events.Usage(prompt_tokens=turn.prompt_tokens, completion_tokens=turn.completion_tokens,
                               used=used, limit=self.role.context, cache_read=turn.cached_tokens,
                               cache_write=turn.cache_creation_tokens, subagent_id=self.subagent_id,
                               alias=self.role.alias))
        if not turn.tool_calls:
            return
        try:
            note = await compact.relieve(self.cfg, self.history, used, self.role.context)
        except Exception as e:
            note = f"compaction skipped: {type(e).__name__}"
        if note:
            self.emit(events.Compacted(note))

    # ---- history ---------------------------------------------------------

    def _append(self, message: Message) -> None:
        self.history.append(message)
        if self.subagent_id is None and tools.SESSION_ID is not None:
            try:
                session.log_message(tools.SESSION_ID, message)
            except OSError:
                pass  # a log that exists to survive crashes must not cause one

    def _say(self, text: str) -> None:
        self._append({"role": "user", "content": text})

    def _read_inbox(self) -> bool:
        """Only the main agent hears the user and the background."""
        items = inbox.drain() if self.subagent_id is None else []
        for item in items:
            self._say(item.text)
            self.emit(events.Delivered(text=item.text, source=item.source))
        return bool(items)


def _tool_message(call: ToolCall, text: str) -> Message:
    return {"role": "tool", "tool_call_id": call.id, "content": text}


def _partial(r: _Running) -> str:
    done = r.task.done() and not r.task.cancelled() and r.task.exception() is None
    return r.task.result()[0] if done else "error: interrupted by the user before it finished"


async def _cancel(running: list[_Running]) -> None:
    for r in running:
        r.task.cancel()
    await asyncio.gather(*(r.task for r in running), return_exceptions=True)


def _path(call: ToolCall) -> str:
    try:
        return str(call.args().get("path") or "")
    except Exception:
        return ""


def _preview(call: ToolCall) -> str:
    try:
        return format.describe_call(call.name, call.args())
    except Exception:
        return ""


async def ask(cfg: Config, prompt: str, emit: events.Emit | None = None) -> str:
    """One question outside any session: how setup proves the install works."""
    return await Agent(cfg, cfg.role("main"), prompts.BUILD, [{"role": "user", "content": prompt}],
                       emit=emit or (lambda _e: None)).run()


async def run_turn(cfg: Config, history: list[Message], mode: str = "build",
                   emit: Callable[[events.Event], None] | None = None, model: str | None = None) -> str:
    """One user turn. `history` already ends with the user's message."""
    emit = emit or (lambda _e: None)
    tools.set_tainted(False)
    tools.EMIT = subagent.EMIT = emit
    tools.HOOK_RULES = cfg.hooks
    subagent.CFG, subagent.MODE = cfg, mode
    llm.CONVERSATION.set(tools.SESSION_ID or "")
    system, allowed = MODES[mode]

    finisher = None
    turn_number = sum(1 for m in history if m.get("role") == "user")
    if mode == "build" and tools.SESSION_ID is not None:
        saved = await asyncio.to_thread(checkpoint.create, tools.SESSION_ID, turn_number)
        if saved is not None:
            emit(events.Checkpoint(turn=saved.turn, id=saved.id))
            finisher = Finisher(cfg, turn_number, emit)

    role = cfg.model(model) if model else cfg.role("main" if mode == "build" else "plan")
    return await Agent(cfg, role, f"{system}\n\n{prompts.context()}", history, allowed, emit,
                       finisher=finisher).run()
