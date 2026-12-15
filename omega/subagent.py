"""Agents that work for the main agent and report back.

More than half of all subagent runs used to return "(hit max rounds)" and
nothing else. Now a run that hits a limit spends its last round reporting, one
that crashes returns what it had, and any of them can be continued by id."""
from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field

from . import events, inbox, llm, prompts, tools
from .config import Config, Role
from .session import Message

CFG: Config | None = None
EMIT: events.Emit | None = None
MODE = "build"

ROUNDS = 40
SECONDS = 900.0
MAX_PARALLEL = 8


@dataclass(frozen=True)
class Kind:
    role: str
    system: str
    reads_only: bool = True


KINDS = {
    "fast": Kind("subagent_fast", prompts.EXPLORE),
    "mid": Kind("subagent_mid", prompts.EXPLORE),
    "worker": Kind("main", prompts.WORKER, reads_only=False),
    "verify": Kind("subagent_mid", prompts.REVIEW),
}


@dataclass
class Run:
    id: str
    kind: str
    role: Role
    title: str = ""
    history: list[Message] = field(default_factory=list)
    task: asyncio.Task[str] | None = None

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()


RUNS: dict[str, Run] = {}
_slots = asyncio.Semaphore(MAX_PARALLEL)

# Not the parent's news: a subagent's prose is its return value, and its model
# and phase would overwrite the main agent's on screen.
_PRIVATE = (events.TextDelta, events.ThinkingDelta, events.Done, events.Phase, events.ModelUsed)


def _allowed(kind: Kind) -> set[str]:
    """Agents do not nest, and never interrupt the user."""
    names = tools.READ_ONLY if kind.reads_only else {n for n, t in tools.REGISTRY.items() if not t.deferred}
    return names - {"subagent", "ask_user"}


async def _work(cfg: Config, run: Run, task: str, emit: events.Emit, rounds: int = ROUNDS) -> str:
    from .loop import Agent
    kind = KINDS[run.kind]
    llm.CONVERSATION.set(f"{tools.SESSION_ID or 'omega'}-{run.id}")
    run.history.append({"role": "user", "content": task})
    emit(events.SubagentSpawned(subagent_id=run.id, tier=run.kind,
                                task_preview=run.title or " ".join(task.split())[:200],
                                model=run.role.alias or run.role.model))
    system = prompts.REVIEW if run.kind == "verify" else f"{kind.system}\n\n{prompts.context()}"
    agent = Agent(cfg, run.role, system, run.history, _allowed(kind),
                  lambda e: None if isinstance(e, _PRIVATE) else emit(e),
                  max_rounds=rounds, max_seconds=SECONDS, subagent_id=run.id, tier=run.kind)
    ok = False
    result = "stopped by the user"
    try:
        async with _slots:
            result = await agent.run()
        ok = True
    except Exception as e:
        result = f"error: {llm.explain(e)}\n{_so_far(run.history)}"
    finally:
        emit(events.SubagentDone(subagent_id=run.id, summary_preview=" ".join(result.split())[:200], ok=ok))
    return result


def _so_far(history: list[Message]) -> str:
    said = [str(m["content"]) for m in history if m.get("role") == "assistant" and m.get("content")]
    return "What it had found before failing:\n" + "\n".join(said[-5:]) if said else "It had found nothing yet."


@tools.tool(
    "subagent",
    "Give a task to another agent; returns its report. kind: 'fast' for lookups and wide searches, 'mid' for "
    "reasoning across files, 'worker' to make changes (build mode only). background=true returns at once and "
    "you are told when it finishes. `resume` continues an earlier agent by id, with its context intact.",
    {"title": {**tools.S, "description": "2 to 5 words the user sees, e.g. 'Find redirect callers'"},
     "task": tools.S, "kind": {"type": "string", "enum": ["fast", "mid", "worker"]},
     "model": {**tools.S, "description": "a configured model alias; omit for the kind's default"},
     "background": tools.B, "resume": tools.S},
    ["title", "task"])
async def _subagent(task: str, kind: str = "fast", model: str = "", background: bool = False,
                    resume: str = "", title: str = "") -> str:
    if CFG is None:
        return "error: subagent not wired"
    run = RUNS.get(resume)
    if resume and (run is None or run.busy):
        state = "is still working" if run else "does not exist"
        return f"error: agent {resume!r} {state}. Agents: {', '.join(RUNS) or 'none'}"
    if run is None:
        if model and model not in CFG.models:
            return f"error: no model {model!r}. Configured: {', '.join(sorted(CFG.models))}"
        run = Run(secrets.token_hex(3), kind, CFG.model(model) if model else CFG.role(KINDS[kind].role))
    run.title = title or run.title
    if not KINDS[run.kind].reads_only and MODE != "build":
        return "error: a worker changes things, which is not permitted in this mode. Use 'fast' or 'mid'."
    RUNS[run.id] = run
    emit = EMIT or (lambda _e: None)
    run.task = asyncio.create_task(_work(CFG, run, task, emit))
    if background:
        run.task.add_done_callback(lambda t: _report(run.id, t))
        return f"agent {run.id} is working in the background. You will be told when it finishes; carry on."
    try:
        return f"{await run.task}\n[agent {run.id}; pass resume={run.id!r} to continue it]"
    except asyncio.CancelledError:
        run.task.cancel()
        raise


def _report(agent_id: str, task: asyncio.Task[str]) -> None:
    if not task.cancelled():
        inbox.push(f"[background] agent {agent_id} finished.\n{task.result()}", agent_id)


def stop(agent_id: str) -> bool:
    run = RUNS.get(agent_id)
    return bool(run and run.task and run.task.cancel())


async def review(cfg: Config, request: str, diff: str, emit: events.Emit) -> str:
    """"OK", or a numbered list of problems. Never raises."""
    run = Run(secrets.token_hex(3), "verify", cfg.role(KINDS["verify"].role), "Review the changes")
    return await _work(cfg, run, f"Request:\n{request}\n\nDiff:\n{tools.truncate(diff, 60_000)}", emit, rounds=10)
