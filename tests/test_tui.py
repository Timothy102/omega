"""The app as a user drives it: type, watch, interrupt, steer, go back."""
import asyncio

import pytest

import omega.ui.tui as tui
from omega import config, context, events, inbox, loop, mcp, session, tools, trace
from omega.ui import graph
from omega.ui.tui import prefs, theme
from omega.ui.tui.activity import Activity, sentence
from omega.ui.tui.transcript import Headline

PROVIDER = config.Provider("p", "http://x", "K")
CFG = config.Config(roles={r: config.Role("m", PROVIDER, 1000, None, "a") for r in ("main", "plan", "discuss")},
                    models={"a": config.Model("a", "m", "p", 1000), "b": config.Model("b", "n", "p", 1000)},
                    providers={"p": PROVIDER})


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    monkeypatch.setattr(tui, "HISTORY", tmp_path / "history")
    monkeypatch.setattr(prefs, "PATH", tmp_path / "ui.json")
    monkeypatch.setattr(tools, "SESSION_ID", None)
    monkeypatch.setattr(mcp, "servers", dict)
    inbox.drain()
    sess = session.Session.new(str(tmp_path))
    yield tui.OmegaApp(CFG, sess, "build", sess.history)
    inbox.drain()


def script(monkeypatch, turn):
    async def run_turn(cfg, history, mode, emit, model=None):
        await turn(history, emit)
    monkeypatch.setattr(loop, "run_turn", run_turn)


async def send(app, pilot, text):
    app.composer.prompt.put(text)
    await pilot.press("enter")
    await pilot.pause()


async def test_a_message_typed_while_working_waits_and_can_be_taken_back(app, monkeypatch):
    release = asyncio.Event()

    async def turn(_history, _emit):
        await release.wait()
    script(monkeypatch, turn)
    async with app.run_test(size=(140, 40)) as pilot:
        await send(app, pilot, "go")
        assert app.working
        await send(app, pilot, "use tabs")
        assert [i.text for i in inbox.pending()] == ["use tabs"]
        await pilot.press("escape")
        assert app.composer.prompt.text == "use tabs" and app.working
        await pilot.press("escape", "escape")
        await pilot.pause()
        assert not app.working
        release.set()


async def test_news_from_the_background_wakes_an_idle_agent(app, monkeypatch):
    woken = []

    async def turn(history, _emit):
        woken.append(history[-1]["content"])
    script(monkeypatch, turn)
    async with app.run_test(size=(140, 40)) as pilot:
        inbox.push("[background] agent x finished.", "x")
        await pilot.pause()
        assert woken == ["[background] agent x finished."]
        assert not app.query(Headline)


async def test_text_that_looks_like_markup_is_shown_as_typed(app, monkeypatch):
    nasty = "fix [/] and [bold red] in a[0] \\[x"

    async def turn(_history, _emit):
        emit = app._draw  # `emit` would hide a drawing error
        emit(events.ToolStart("1", "bash", f"bash  $ {nasty}"))
        emit(events.ToolEnd("1", "bash", nasty, 0.1, False, outcome=f"→ error: {nasty}"))
        emit(events.SubagentSpawned("s", "fast", nasty, "glm"))
        emit(events.TextDelta(nasty))
        emit(events.Error(nasty))
    script(monkeypatch, turn)
    async with app.run_test(size=(140, 40)) as pilot:
        await send(app, pilot, nasty)
        for activity in app.query(Activity):
            activity.toggle()
        await pilot.pause(0.3)
        await pilot.pause(0.2)
        assert len(app.query(Activity)) == 2


async def test_switching_sessions_moves_everything_to_the_other_one(app, monkeypatch):
    other = session.Session.new(app.sess.cwd)
    other.history = [{"role": "user", "content": "earlier work"}, {"role": "assistant", "content": "done"}]
    other.model_override = "b"
    other.save()
    async with app.run_test(size=(140, 40)) as pilot:
        app.open_session(other.id)
        await pilot.pause(0.3)
        assert (tools.SESSION_ID, app.model_alias) == (other.id, "b")
        assert len(app.query(Headline)) == 1


async def test_effort_and_model_apply_to_the_next_turn(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await send(app, pilot, "/model b")
        await pilot.pause(0.2)
        await send(app, pilot, "/effort high")
        await pilot.pause(0.2)
        assert (app.role().model, app.role().effort) == ("n", "high")


async def test_a_command_typed_in_full_beats_longer_ones(app):
    async with app.run_test(size=(140, 40)):
        assert [name for name, _ in app._suggest("/memory", 7)] == ["/memory", "/memory-gc"]


def test_a_burst_of_calls_reads_as_one_sentence():
    calls = [events.ToolStart("1", "read", "read  a/x.py:10+20"), events.ToolStart("2", "read", "read  a/x.py"),
             events.ToolStart("3", "grep", "grep  /q/  in a  (*)"), events.ToolStart("4", "edit", "edit  a/x.py")]
    ends = {"4": events.ToolEnd("4", "edit", "", 0.1, False, outcome="→ Updated with 12 additions and 1 removal")}
    said = sentence(calls, ends)
    assert said.startswith("Read x.py, searched, edited ") and "+12" in said and "−1" in said


async def test_a_stored_session_shows_the_same_activity(app):
    history = [{"role": "user", "content": "go"},
               {"role": "assistant", "content": "Looking.", "tool_calls": [
                   {"id": "1", "function": {"name": "read", "arguments": '{"path": "x.py"}'}}]},
               {"role": "tool", "tool_call_id": "1", "content": "code"},
               {"role": "assistant", "content": "Done."}]
    async with app.run_test(size=(140, 40)) as pilot:
        app.transcript.replay(history, trace.Replay())
        await pilot.pause(0.2)
        assert [len(a.calls) for a in app.query(Activity)] == [1]


async def test_the_rail_gives_way_in_a_narrow_window(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("ctrl+b")
        assert app.query_one("#rail").display
        await pilot.resize_terminal(80, 30)
        await pilot.pause()
        assert not app.query_one("#rail").display


async def test_the_files_tab_remembers_across_a_restart(app, tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    trace.append(app.sess.id, events.ToolStart("1", "edit", "edit  a.py", path=str(tmp_path / "a.py")), 1)
    trace.append(app.sess.id, events.ToolEnd("1", "edit", "", 0.1, False, outcome="→ Updated with 2 additions"), 1)
    async with app.run_test(size=(160, 40)) as pilot:
        app.action_tab("files")
        await pilot.pause(0.3)
        assert [(p.name, u.added) for p, u in app.details._files.touched.items()] == [("a.py", 2)]


def test_every_node_gets_its_own_spot():
    for count in (1, 2, 12, 40):
        spots = graph.layout(count, [(0, i) for i in range(1, count)], 44, 24)
        assert all(0 <= x < 44 and 0 <= y < 24 for x, y in spots)
    assert len(set(graph.layout(12, [(0, i) for i in range(1, 12)], 44, 24))) == 12


def test_context_parts_add_up_to_what_the_provider_counted():
    parts = context.scale({"a": 300, "b": 100, "c": 0}, 80)
    assert parts == {"a": 60, "b": 20}


def test_theme_defaults_to_system_and_respects_colorfgbg(monkeypatch):
    monkeypatch.setattr(theme.sys, "platform", "linux")
    monkeypatch.setenv("COLORFGBG", "0;15")
    assert theme.normalize(None) == "system"
    assert theme.resolve(None) == "light"
    monkeypatch.setenv("COLORFGBG", "15;0")
    assert theme.resolve("system") == "dark"
    assert theme.resolve("light") == "light"


async def test_theme_command_and_system_sync(tmp_path, monkeypatch):
    current = ["light"]
    monkeypatch.setattr(theme, "system_theme", lambda: current[0])
    monkeypatch.setattr(session, "DIR", tmp_path)
    monkeypatch.setattr(tui, "HISTORY", tmp_path / "history")
    monkeypatch.setattr(prefs, "PATH", tmp_path / "ui.json")
    monkeypatch.setattr(tools, "SESSION_ID", None)
    monkeypatch.setattr(mcp, "servers", dict)
    app = tui.OmegaApp(CFG, session.Session.new(str(tmp_path)), "build", [])
    async with app.run_test(size=(140, 40)) as pilot:
        assert app.theme == "light"
        current[0] = "dark"
        app._sync_system_theme()
        assert app.theme == "dark"
        await send(app, pilot, "/theme light")
        await pilot.pause(0.2)
        assert app.theme == "light" and prefs.load()["theme"] == "light"
        current[0] = "dark"
        app._sync_system_theme()
        assert app.theme == "light"  # explicit choice ignores system flips
        await send(app, pilot, "/theme system")
        await pilot.pause(0.2)
        assert app.theme == "dark" and prefs.load()["theme"] == "system"
