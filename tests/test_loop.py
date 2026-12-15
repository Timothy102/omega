"""The agent loop's promises, each of which has been broken in a real session."""
import asyncio
import json

import pytest

from omega import artifacts, checkpoint, compact, events, inbox, llm, loop, subagent, tools, verify
from omega.llm import ToolCall, Turn


class Provider:
    name = "fake"


class Role:
    context, model, alias, fallback_alias, provider = 1_000_000, "fake-model", "fake", None, Provider()


class Cfg:
    roles: dict = {}
    models: dict = {}
    hooks: dict = {}
    verify_auto, verify_checks, review_auto = True, None, True

    def role(self, _name):
        return Role()

    def model(self, _alias):
        return Role()


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "DIR", tmp_path)
    monkeypatch.setattr(loop.session, "DIR", tmp_path)
    monkeypatch.setattr(tools, "SESSION_ID", "s1")
    monkeypatch.setattr(subagent, "CFG", Cfg())
    monkeypatch.setattr(subagent, "MODE", "build")
    inbox.drain()


@pytest.fixture
def model(monkeypatch):
    """Answers each request with the next scripted turn; keeps the requests."""
    sent: list = []

    def script(*turns):
        queue = list(turns)

        async def stream(role, messages, schemas=None, fallback=None):
            sent.append(json.loads(json.dumps(messages)))
            turn = queue.pop(0) if len(queue) > 1 else queue[0]
            turn = turn() if callable(turn) else turn
            for call in turn.tool_calls:
                yield "tool", call
            if turn.text:
                yield "text", turn.text
            yield "done", Turn(turn.text, list(turn.tool_calls), prompt_tokens=100, completion_tokens=20)
        monkeypatch.setattr(llm, "stream", stream)
        return sent
    return script


def call(name, id="c1", **args):
    return Turn(tool_calls=[ToolCall(id, name, json.dumps(args))])


def agent(history=None, **kw):
    seen: list = []
    return loop.Agent(Cfg(), Role(), "SYS", history if history is not None else [{"role": "user", "content": "go"}],
                      emit=seen.append, **kw), seen


async def test_every_request_extends_the_one_before(model, tmp_path):
    """The cache only holds while nothing already sent changes."""
    (tmp_path / "f.txt").write_text("hi")
    sent = model(call("read", path=str(tmp_path / "f.txt")), call("glob", id="c2", pattern="*.txt"), Turn("done"))
    a, _ = agent()
    assert await a.run() == "done"
    for before, after in zip(sent, sent[1:], strict=False):
        assert after[:len(before)] == before


async def test_out_of_rounds_still_reports(model, tmp_path):
    (tmp_path / "f.txt").write_text("hi")
    turns = [call("read", path=str(tmp_path / "f.txt"))] * 2
    sent = model(*turns, Turn("what I found so far", turns[0].tool_calls))
    a, seen = agent(max_rounds=3)
    assert await a.run() == "what I found so far"
    assert "out of rounds" in sent[-1][-1]["content"]
    assert sum(isinstance(e, events.ToolStart) for e in seen) == 2


async def test_a_crashed_subagent_returns_what_it_had(model, tmp_path):
    (tmp_path / "f.txt").write_text("hi")

    def crash():
        raise RuntimeError("provider down")
    first = call("read", path=str(tmp_path / "f.txt"))
    first.text = "The bug is in f.txt"
    model(first, crash)
    result = await subagent._subagent("find the bug")
    assert "provider down" in result and "The bug is in f.txt" in result


async def test_a_background_agent_reports_to_the_inbox_and_can_be_resumed(model):
    sent = model(Turn("first report"), Turn("second report"))
    started = await subagent._subagent("look", background=True)
    agent_id = started.split()[1]
    await subagent.RUNS[agent_id].task
    await asyncio.sleep(0)
    item, = inbox.drain()
    assert item.source == agent_id and "first report" in item.text
    assert "second report" in await subagent._subagent("and then?", resume=agent_id)
    assert [m["content"] for m in sent[-1][1:]] == ["look", "first report", "and then?"]


async def test_workers_are_refused_in_plan_mode(monkeypatch):
    monkeypatch.setattr(subagent, "MODE", "plan")
    assert "not permitted" in await subagent._subagent("edit it", kind="worker")


async def test_what_the_user_types_mid_turn_lands_on_the_next_step(model, tmp_path):
    (tmp_path / "f.txt").write_text("hi")

    def interject():
        inbox.push("use tabs, not spaces")
        return call("read", path=str(tmp_path / "f.txt"))
    sent = model(interject, Turn("ok, tabs"))
    a, seen = agent()
    await a.run()
    assert sent[1][-1] == {"role": "user", "content": "use tabs, not spaces"}
    assert any(isinstance(e, events.Delivered) for e in seen)


async def test_interrupting_leaves_every_call_answered(model):
    model(call("bash", command="sleep 30"))
    a, _ = agent()
    task = asyncio.create_task(a.run())
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert a.history[-1]["role"] == "tool" and "interrupted" in a.history[-1]["content"]


async def test_the_same_failing_call_is_warned_then_blocked(model):
    failing = [call("read", id=f"c{i}", path="/no/such/file") for i in range(3)]
    model(*failing, Turn("giving up"))
    a, seen = agent()
    await a.run()
    results = [m["content"] for m in a.history if m["role"] == "tool"]
    assert "[harness]" not in results[0] and "failed 2 times" in results[1]
    assert results[2].startswith("error: blocked")
    assert sum(isinstance(e, events.RetryBlocked) for e in seen) == 1


async def test_checks_run_only_when_files_changed_and_failures_reopen_the_turn(model, monkeypatch):
    check = verify.Check("pytest", "pytest", "test")
    outcomes = [verify.Result(check, False, 1, "boom"), verify.Result(check, True, 0, "ok")]
    monkeypatch.setattr(verify, "resolve", lambda *_: [check])
    monkeypatch.setattr(verify, "run", lambda *_: [outcomes.pop(0)])
    diffs = ["", "+a\n", "+b\n"]
    monkeypatch.setattr(checkpoint, "diff", lambda *_, **__: diffs.pop(0))

    model(Turn("nothing to do"))
    a, _ = agent()
    a.finisher = loop.Finisher(Cfg(), 1, lambda _e: None)
    assert await a.run() == "nothing to do" and len(outcomes) == 2

    sent = model(Turn("changed it"), Turn("fixed it"))
    a, _ = agent()
    a.finisher = loop.Finisher(Cfg(), 1, lambda _e: None)
    assert await a.run() == "fixed it" and not outcomes
    assert "boom" in sent[-1][-1]["content"]


def _long(rounds, size):
    history = [{"role": "user", "content": "go"}]
    for i in range(rounds):
        history += [{"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "bash", "arguments": '{"command":"ls"}'}}]},
            {"role": "tool", "tool_call_id": f"c{i}", "content": f"result {i} " + "y" * size}]
    return history


def test_folding_keeps_every_byte_reachable():
    history = _long(60, 10_000)
    assert compact.fold(history, 50_000, 1_000_000) is None
    assert "folded" in compact.fold(history, 150_000, 1_000_000)
    _, artifact = tools.offload_info(history[2]["content"])
    assert artifacts.path("s1", artifact).read_text().startswith("result 0 ")
    assert history[-1]["content"].startswith("result 59 ") and len(history[-1]["content"]) > 9_000


async def test_one_long_turn_can_be_compacted(model):
    model(Turn("we were fixing the parser"))
    history = _long(20, 100)
    assert await compact.compact(Cfg(), history)
    assert "fixing the parser" in history[0]["content"] and "bash(" in history[0]["content"]
    assert history[1]["role"] == "assistant"
    called = {c["id"] for m in history for c in m.get("tool_calls") or []}
    assert {m["tool_call_id"] for m in history if m["role"] == "tool"} == called
