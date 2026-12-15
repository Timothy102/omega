"""bash, bash_status, and the background jobs behind them."""
from __future__ import annotations

import asyncio
import os
import secrets
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import events, inbox
from . import B, I, S, tool

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600

# A session's job logs live under <JOBS_DIR>/<session id>/jobs/<job id>.log.
JOBS_DIR = Path.home() / ".omega" / "sessions"


@dataclass
class Job:
    id: str
    command: str
    proc: subprocess.Popen[bytes]
    log: Path
    exit_code: int | None = None

    @property
    def finished(self) -> bool:
        return self.exit_code is not None

    def report(self) -> str:
        state = f"finished, exit {self.exit_code}" if self.finished else f"running (pid {self.proc.pid})"
        return f"job {self.id}: {state}\n{_tail(self.log)}\n[log: {self.log}]"


_JOBS: dict[str, Job] = {}


@tool("bash", "Run a shell command; returns its combined output. There is no terminal, so it cannot prompt. "
      "Use background=true for anything that keeps running (a server, a watcher) or takes minutes: it returns "
      "a job id at once, and you are told when the job ends, so carry on with other work meanwhile.",
      {"command": S, "timeout": {**I, "description": f"seconds, default {DEFAULT_TIMEOUT}, max {MAX_TIMEOUT}"},
       "background": B}, ["command"], mutates=True)
async def _bash(command: str, timeout: int = DEFAULT_TIMEOUT, background: bool = False) -> str:
    if background:
        return _start_job(command)
    timeout = max(1, min(int(timeout), MAX_TIMEOUT))
    # Its own session, so a timeout or a cancel reaches every child and not
    # just the shell.
    proc = await asyncio.create_subprocess_shell(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True)
    assert proc.stdout is not None
    output = bytearray()

    async def drain(stream: asyncio.StreamReader) -> int:
        while chunk := await stream.read(65536):
            output.extend(chunk)
        return await proc.wait()

    try:
        code = await asyncio.wait_for(drain(proc.stdout), timeout)
        note = f"[exit {code}]" if code else ""
    except TimeoutError:
        await asyncio.to_thread(_kill_group, proc.pid)
        note = (f"(timed out after {timeout}s; process group killed. Pass a longer timeout, or "
                f"background=true if it is meant to keep running)")
    except asyncio.CancelledError:
        _signal(proc.pid, signal.SIGKILL)
        raise
    return "\n".join(filter(None, [output.decode(errors="replace").strip(), note])) or "(no output, exit 0)"


def _signal(group: int, sig: signal.Signals) -> bool:
    try:
        os.killpg(group, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _kill_group(group: int) -> None:
    if _signal(group, signal.SIGTERM):
        time.sleep(0.5)
        _signal(group, signal.SIGKILL)


# ---- background jobs ---------------------------------------------------------


def _start_job(command: str) -> str:
    from .. import tools
    job_id = secrets.token_hex(3)
    log = JOBS_DIR / (tools.SESSION_ID or "no-session") / "jobs" / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
    job = _JOBS[job_id] = Job(job_id, command, proc, log)
    emit = tools.EMIT or (lambda _e: None)
    emit(events.JobStarted(id=job_id, command=command))
    threading.Thread(target=_watch, args=(job, emit, asyncio.get_running_loop()), daemon=True).start()
    return f"started background job {job_id} (pid {proc.pid}). You will be told when it ends. Log: {log}"


def _watch(job: Job, emit: events.Emit, loop: asyncio.AbstractEventLoop) -> None:
    job.exit_code = job.proc.wait()
    note = f"[background] `{job.command[:200]}` ended.\n{job.report()}"
    try:
        loop.call_soon_threadsafe(emit, events.JobFinished(id=job.id, exit_code=job.exit_code))
        loop.call_soon_threadsafe(inbox.push, note, job.id)
    except RuntimeError:
        pass  # the app has already closed


def _tail(path: Path, lines: int = 40) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:]) or "(no output yet)"
    except OSError:
        return "(no output yet)"


def list_jobs() -> list[dict[str, Any]]:
    return [{"id": j.id, "command": j.command, "finished": j.finished, "exit_code": j.exit_code,
             "pid": j.proc.pid} for j in _JOBS.values()]


@tool("bash_status", "Check background jobs: state, exit code and the end of the output. Without an id, lists "
      "them all. `wait` blocks up to that many seconds for the job to end; use it instead of polling.",
      {"id": S, "wait": I}, [])
async def _bash_status(id: str = "", wait: int = 0) -> str:
    if not id:
        return "\n".join(f"{j.id}  {'exit ' + str(j.exit_code) if j.finished else 'running'}  {j.command[:100]}"
                         for j in _JOBS.values()) or "(no background jobs)"
    job = _JOBS.get(id)
    if job is None:
        return f"error: no background job {id!r}. Jobs: {', '.join(_JOBS) or 'none'}"
    deadline = time.monotonic() + min(wait, MAX_TIMEOUT)
    while not job.finished and time.monotonic() < deadline:
        await asyncio.sleep(0.2)
    if job.finished:
        inbox.forget(job.id)
    return job.report()
