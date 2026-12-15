"""OmegaApp: puts the pieces together, turns events into calls on them, and
runs turns. What things look like lives in the widgets."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, cast

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Resize
from textual.screen import ModalScreen
from textual.widgets import Static
from textual.worker import Worker

from ... import config, events, gitlog, inbox, loop, mcp, session, subagent, titles, tools, trace
from .. import composer as mentions
from .. import format
from ..meter import Meter
from . import prefs, theme
from .commands import COMMANDS, dispatch
from .composer import Composer, Prompt, Suggestion
from .history import InputHistory
from .modals import AskUserScreen, ConfirmScreen, ModelPickerScreen
from .rail import Rail
from .sidebar import Sidebar
from .status import LiveStatus
from .transcript import Transcript, age

_ROLE = {"build": "main", "plan": "plan", "discuss": "discuss"}
# Columns the conversation keeps before a panel is allowed beside it.
_MIN_WIDTH = {"rail": 100, "details": 130}
_LONG_TURN = 20.0


class OmegaApp(App[None]):
    theme_choice = theme.DEFAULT  # read by get_css_variables before __init__ has run
    CSS = """
    #main { width: 1fr; }
    #column { max-width: 110; height: 1fr; }
    #centre { align-horizontal: center; height: 1fr; }
    #header { height: 1; margin-top: 1; padding: 0 2; margin-bottom: 1; text-style: dim;
              text-wrap: nowrap; text-overflow: ellipsis; }
    """
    BINDINGS = [
        Binding("ctrl+c", "interrupt", show=False, priority=True),
        Binding("ctrl+d", "quit", show=False, priority=True),
        Binding("ctrl+n", "new_session", show=False, priority=True),
        Binding("ctrl+o", "pick_model", show=False, priority=True),
        Binding("ctrl+b", "panel('rail')", show=False, priority=True),
        Binding("ctrl+g", "panel('details')", show=False, priority=True),
        Binding("shift+tab", "cycle_mode", show=False, priority=True),
        Binding("end", "jump_end", show=False),
    ]

    def __init__(self, cfg: config.Config, sess: session.Session, mode: str,
                 history: list[dict[str, Any]], model_alias: str | None = None) -> None:
        super().__init__()
        self.cfg, self.sess, self.mode, self.history = cfg, sess, mode, history
        self.model_alias = model_alias
        self.meter = Meter()
        self.files: list[str] = []
        self._turn: Worker[None] | None = None
        self._prefs = prefs.load()
        self.theme_choice = theme.normalize(self._prefs.get("theme"))
        self.register_theme(theme.SYSTEM_THEME)
        self.theme = theme.textual_theme(self.theme_choice)

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Rail(id="rail")
            with Vertical(id="main"):
                with Horizontal(id="centre"), Vertical(id="column"):
                    yield Static("", id="header")
                    yield Transcript(id="transcript")
                    yield LiveStatus(id="live")
                    yield Composer(self._suggest, id="composer")
            yield Sidebar(self.sess, self.meter, id="details")

    def on_mount(self) -> None:
        from . import HISTORY  # read now, so a test can point it elsewhere
        self._input_history = InputHistory(HISTORY)
        inbox.ON_PUSH = self._on_inbox
        self._show_session()
        self._layout()
        self.call_after_refresh(self.refresh_panels)  # now every panel exists
        self.run_worker(self._index_files, thread=True)
        self.run_worker(mcp.ensure_loaded())  # so the first search does not wait for it

    def on_unmount(self) -> None:
        inbox.ON_PUSH = None

    # ---- the parts ---------------------------------------------------------

    @property
    def transcript(self) -> Transcript:
        return self.query_one(Transcript)

    @property
    def composer(self) -> Composer:
        return self.query_one(Composer)

    @property
    def details(self) -> Sidebar:
        return self.query_one(Sidebar)

    @property
    def live(self) -> LiveStatus:
        return self.query_one(LiveStatus)

    @property
    def working(self) -> bool:
        return self._turn is not None

    def say(self, text: str) -> None:
        self.transcript.dim(text)

    def get_css_variables(self) -> dict[str, str]:
        return {**super().get_css_variables(), "rule": theme.rule_color(self.theme_choice),
                "shade-1": theme.shade(self.theme_choice, 0.035), "shade-2": theme.shade(self.theme_choice, 0.07),
                "shade-3": theme.shade(self.theme_choice, 0.11)}

    def set_theme_choice(self, choice: str) -> None:
        self.theme_choice = theme.normalize(choice)
        self.theme = theme.textual_theme(self.theme_choice)
        self._remember("theme", self.theme_choice)

    def _remember(self, key: str, value: object) -> None:
        self._prefs[key] = value
        prefs.save(self._prefs)

    # ---- layout ------------------------------------------------------------

    def on_resize(self, event: Resize) -> None:
        self._layout(event.size.width)  # self.size is still the old one here

    def _layout(self, width: int | None = None) -> None:
        width = self.size.width if width is None else width
        for panel, wanted in (("rail", True), ("details", False)):
            show = bool(self._prefs.get(panel, wanted)) and width >= _MIN_WIDTH[panel]
            self.query_one(f"#{panel}").display = show

    def action_panel(self, panel: str) -> None:
        widget = self.query_one(f"#{panel}")
        if not widget.display and self.size.width < _MIN_WIDTH[panel]:
            self.notify(f"Needs a window at least {_MIN_WIDTH[panel]} columns wide")
            return
        self._remember(panel, not widget.display)
        self._layout()

    # ---- sessions ----------------------------------------------------------

    def _show_session(self) -> None:
        transcript = self.transcript
        if self.history:
            replay = trace.replay_context(self.sess.id)
            self.meter.totals.update(replay.usage_totals)
            transcript.replay(self.history, replay)
            self.say(f"last active {age(self.sess.updated)} ago" if self.sess.updated else "resumed")
            if self.sess.cwd != os.getcwd():
                self.say(session.cwd_mismatch_note(self.sess.cwd))
        else:
            transcript.show_empty(format.abbrev_cwd(self.sess.cwd))
        self._refresh()
        self.refresh_panels()
        self.composer.prompt.focus()

    def open_session(self, session_id: str | None) -> None:
        if self.working:
            self.notify("Stop the running turn first (esc)")
            return
        self.sess = session.load(session_id) if session_id else session.Session.new(self.sess.cwd, self.mode)
        tools.SESSION_ID = self.sess.id
        if session_id:
            self.mode, self.model_alias = self.sess.mode, self.sess.model_override
        else:
            self.sess.model_override = self.model_alias
        self.history = self.sess.history
        session.mark_resumed(self.history)
        self.meter = Meter()
        self.run_worker(self.details.use(self.sess, self.meter))
        self.transcript.clear()
        self._show_session()

    async def other_sessions(self) -> list[session.Session]:
        rows = await asyncio.to_thread(session.all_sessions)
        return [s for s in rows if s.cwd == self.sess.cwd and s.id != self.sess.id][:40]

    def on_rail_open(self, message: Rail.Open) -> None:
        self.open_session(message.session_id)

    def action_new_session(self) -> None:
        self.open_session(None)

    def refresh_panels(self) -> None:
        self.run_worker(self.query_one(Rail).refresh_sessions(self.sess), group="rail", exclusive=True)
        self.run_worker(self._header(), group="header", exclusive=True)
        self.details.refresh_git()

    async def _header(self) -> None:
        repo = next((d for d in (Path(self.sess.cwd), *Path(self.sess.cwd).parents) if (d / ".git").exists()), None)
        branch = await asyncio.to_thread(gitlog._branch, repo) if repo else ""
        title = format.truncate_right(titles.of(self.sess), 60) if self.history else "New session"
        self.query_one("#header", Static).update(
            f"[b not dim]{format.esc(title)}[/]  " + format.esc("  ".join(filter(None, (
                format.abbrev_cwd(self.sess.cwd), branch)))))

    # ---- mode, model, effort -----------------------------------------------

    def role(self) -> config.Role:
        return self.cfg.model(self.model_alias) if self.model_alias else self.cfg.role(_ROLE[self.mode])

    def _refresh(self) -> None:
        try:
            role = self.role()
        except KeyError as e:
            self.composer.show_state(self.mode, str(e), None, 0, self.meter.cost)
            return
        last = self.meter.context
        self.composer.show_state(self.mode, role.alias or role.model, role.effort,
                                 last.used / role.context if last else 0.0, self.meter.cost)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._refresh()

    def action_cycle_mode(self) -> None:
        if isinstance(self.screen, ModalScreen):
            self.screen.focus_previous()
            return
        modes = list(loop.MODES)
        self.set_mode(modes[(modes.index(self.mode) + 1) % len(modes)])

    def set_model(self, name: str) -> None:
        try:
            self.model_alias = self.sess.model_override = self.cfg.resolve_alias(name)
        except SystemExit as e:
            self.say(str(e))
            return
        self._refresh()

    async def choose_model(self) -> None:
        if alias := await self.push_screen_wait(ModelPickerScreen(self.cfg.models, self.role().alias)):
            self.set_model(alias)

    def action_pick_model(self) -> None:
        self.run_worker(self.choose_model())

    def set_effort(self, effort: str) -> None:
        role = self.role()
        role.effort = effort
        if role.alias in self.cfg.models:
            self.cfg.models[role.alias].effort = effort
        self._refresh()

    # ---- typing ------------------------------------------------------------

    def _index_files(self) -> None:
        self.files = mentions.list_workspace_files(self.sess.cwd)

    def _suggest(self, text: str, cursor: int) -> list[Suggestion]:
        if text.startswith("/") and " " not in text and "\n" not in text:
            return [(name, c.about) for name, c in COMMANDS.items() if name.startswith(text)]
        found = mentions.mention_query(text, cursor)
        return [(path, "") for path in mentions.rank_files(self.files, found.query)] if found else []

    def on_prompt_submitted(self, message: Prompt.Submitted) -> None:
        self._input_history.append(message.text)
        if message.text == "?" or message.text.split()[0] in COMMANDS:
            self.run_worker(dispatch(self, message.text))
        else:
            inbox.push(message.text)

    def on_prompt_escaped(self) -> None:
        prompt = self.composer.prompt
        if prompt.text:
            prompt.clear()
        elif taken := inbox.take_back():
            prompt.put(taken)
            self._show_queue()
        else:
            self.action_interrupt()

    def on_prompt_history(self, message: Prompt.History) -> None:
        prompt = self.composer.prompt
        step = self._input_history.next if message.forward else self._input_history.prev
        if (line := step(prompt.text)) is not None:
            prompt.put(line)

    def _show_queue(self) -> None:
        self.composer.show_queue([i.text for i in inbox.pending() if i.source == "user"])

    # ---- turns -------------------------------------------------------------

    def _on_inbox(self) -> None:
        """Every message arrives through the inbox: a running turn reads it at
        its next step, and an idle agent wakes up for it."""
        if self.working:
            self._show_queue()
            return
        for item in inbox.drain():
            self.history.append({"role": "user", "content": item.text})
            self._delivered(item.text, item.source)
        self._turn = self.run_worker(self._run_turn())

    def _delivered(self, text: str, source: str) -> None:
        if source == "user":
            self.transcript.user(text)
        else:
            self.say(f"agent {source} finished in the background" if source in subagent.RUNS else text)

    async def _run_turn(self) -> None:
        interrupted = False
        spent = self.meter.cost
        self.refresh_panels()
        if not self.sess.title:
            self.run_worker(self._name_session(self.sess), exit_on_error=False)
        try:
            await loop.run_turn(self.cfg, self.history, mode=self.mode, emit=self.emit, model=self.model_alias)
        except asyncio.CancelledError:
            interrupted = True
        except Exception as e:
            self.emit(events.Error(message=f"{type(e).__name__}: {e}"))
        finally:
            took = self.live.elapsed
            self.emit(events.Phase("idle"))
            self.transcript.finish_turn(took, self.meter.cost - spent, self._show_diff)
            if interrupted:
                self.say("stopped")
            try:
                self.sess.close_turn(self.history, self.mode, interrupted)
            except Exception as e:
                self.emit(events.Error(f"could not save the session: {e}"))
            self._turn = None
            self._show_queue()
            self.refresh_panels()
            if took > _LONG_TURN and not self.app_focus:
                self.bell()
        # What arrived too late for the turn that just ended. After a stop,
        # only the user may start the agent again.
        if any(i.source == "user" or not interrupted for i in inbox.pending()):
            self._on_inbox()

    def _show_diff(self) -> None:
        self.run_worker(dispatch(self, "/diff"))

    async def _name_session(self, sess: session.Session) -> None:
        sess.title = await titles.ask(self.cfg, sess.first_prompt(4000))
        if not self.working:  # otherwise the end of the turn saves it
            sess.save()
        self.refresh_panels()

    def action_interrupt(self) -> None:
        if self._turn is not None:
            self._turn.cancel()

    async def action_quit(self) -> None:
        if self.composer.prompt.text:
            self.composer.prompt.action_delete_right()
            return
        if self._turn is not None:
            self._turn.cancel()
            await asyncio.gather(self._turn.wait(), return_exceptions=True)
        self.exit()

    def action_jump_end(self) -> None:
        self.transcript.jump_to_end()

    # ---- events ------------------------------------------------------------

    def emit(self, ev: events.Event) -> None:
        trace.append(self.sess.id, ev, self.sess.turns)
        try:
            self._draw(ev)
        except Exception as e:  # a drawing bug must not end the model's turn
            self.log.error(e)

    def _draw(self, ev: events.Event) -> None:
        transcript = self.transcript
        self.details.record(ev)
        match ev:
            case events.Phase(state=state):
                self.live.phase(state)
            case events.ThinkingDelta(text=text):
                self.live.thinking(text)
            case events.TextDelta(text=text):
                transcript.prose(text)
            case events.Done(text=text):
                transcript.done(text)
            case events.ToolStart():
                transcript.tool_start(ev)
            case events.ToolEnd():
                transcript.tool_end(ev)
            case events.SubagentSpawned():
                transcript.agent_start(ev)
            case events.SubagentDone():
                transcript.agent_done(ev)
            case events.Delivered(text=text, source=source):
                self._delivered(text, source)
                self._show_queue()
            case events.Usage():
                self.meter.add(ev)
                self._refresh()
            case events.Compacted(note=note):
                self.sess.compactions += not note.startswith("compaction skipped")
                transcript.dim(note)
            case events.Fallback(from_model=before, to_model=after, reason=reason):
                transcript.dim(f"{before} failed, using {after}: {reason}")
            case events.MemoryWrite():
                transcript.note(format.memory_write(ev).strip())
            case events.MemoryConsolidated():
                transcript.note(format.memory_consolidated(ev).strip())
            case events.Verified():
                transcript.note(format.verified(ev))
            case events.JobStarted():
                transcript.note(format.job_started(ev))
            case events.JobFinished():
                transcript.note(format.job_finished(ev))
            case events.Error():
                transcript.note(format.error(ev))

    # ---- questions from the agent --------------------------------------------

    async def confirm(self, name: str, args: dict[str, Any], why: str) -> bool:
        return cast(bool, await self.push_screen_wait(ConfirmScreen(name, args, why)))

    async def ask_user(self, question: str, options: list[events.Option], multi_select: bool) -> str:
        return cast(str, await self.push_screen_wait(AskUserScreen(question, options, multi_select)))
