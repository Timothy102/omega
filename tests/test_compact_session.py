import json

from omega import compact, session
from omega.llm import Turn


def agentic_history(rounds=8):
    """The real shape of an agentic turn: exactly ONE user message, at index 0."""
    h = [{"role": "user", "content": "do the thing"}]
    for i in range(rounds):
        h += [{"role": "assistant", "content": None,
               "tool_calls": [{"id": f"c{i}", "type": "function",
                               "function": {"name": "read", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 400},
              {"role": "assistant", "content": f"step {i} done"}]
    return h


def orphans(history):
    ids = {c["id"] for m in history for c in (m.get("tool_calls") or [])}
    return [m["tool_call_id"] for m in history
            if m.get("role") == "tool" and m.get("tool_call_id") not in ids]


def test_estimate_tokens_is_monotonic():
    small = [{"role": "user", "content": "hi"}]
    assert compact.estimate_tokens(small) < compact.estimate_tokens(small * 20)


def test_repair_removes_unanswered_tool_calls():
    h = [{"role": "user", "content": "x"},
         {"role": "assistant", "tool_calls": [{"id": "a"}]}]
    assert len(session.repair(h)) == 1


def test_repair_keeps_answered_tool_calls():
    h = [{"role": "user", "content": "x"},
         {"role": "assistant", "tool_calls": [{"id": "a"}]},
         {"role": "tool", "tool_call_id": "a", "content": "ok"}]
    assert len(session.repair(list(h))) == 3


def test_session_round_trips_through_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.history = agentic_history(2)
    s.save()
    back = session.load(s.id)
    assert back.history == s.history and back.cwd == str(tmp_path)


def test_load_tolerates_unknown_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.save()
    raw = json.loads((tmp_path / f"{s.id}.json").read_text())
    raw["a_field_from_the_future"] = 1
    (tmp_path / f"{s.id}.json").write_text(json.dumps(raw))
    assert session.load(s.id).id == s.id


def test_latest_never_crosses_projects(tmp_path, monkeypatch):
    """Regression: fell back to any project's newest session, so the model
    would reason about project A while bash ran in project B."""
    monkeypatch.setattr(session, "DIR", tmp_path)
    other = session.Session.new(cwd="/somewhere/else")
    other.history = [{"role": "user", "content": "other project"}]
    other.save()
    assert session.latest(cwd=str(tmp_path / "elsewhere")) is None


def test_append_writes_history_and_jsonl_line(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.append({"role": "user", "content": "hi"})
    s.append({"role": "assistant", "content": "hello"})

    assert s.history == [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    lines = (tmp_path / f"{s.id}.jsonl").read_text().splitlines()
    assert [json.loads(l) for l in lines] == s.history


def test_log_message_appends_without_a_session_object(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    session.log_message("sess-1", {"role": "user", "content": "a"})
    session.log_message("sess-1", {"role": "assistant", "content": "b"})
    lines = (tmp_path / "sess-1.jsonl").read_text().splitlines()
    assert [json.loads(l) for l in lines] == [
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]


def test_close_turn_writes_jsonl_when_shorter_than_history(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    history = agentic_history(1)
    s.close_turn(history, "build", interrupted=False)

    logged = [json.loads(l) for l in s.jsonl_path.read_text().splitlines()]
    assert logged == history


def test_close_turn_is_a_noop_on_jsonl_already_caught_up(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    history = [{"role": "user", "content": "x"}]
    s.append(history[0])
    before = s.jsonl_path.read_text()
    s.close_turn(history, "build", interrupted=False)
    assert s.jsonl_path.read_text() == before


def test_load_recovers_from_jsonl_after_a_mid_turn_crash(tmp_path, monkeypatch):
    """The .json snapshot only reflects the last completed turn; a hand-built
    .jsonl with more messages simulates a crash mid-turn -- load() must
    rebuild history from it, repair() any dangling tool call, and report the
    recovery via Session.recovered."""
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.history = [{"role": "user", "content": "do the thing"}]
    s.save()

    crashed_history = [
        {"role": "user", "content": "do the thing"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c0", "type": "function",
                         "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c0", "content": "file contents"},
        {"role": "assistant", "content": "step 0 done"},
        {"role": "user", "content": "now do another thing"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "bash", "arguments": "{}"}}]},
    ]
    with s.jsonl_path.open("w") as f:
        for msg in crashed_history:
            f.write(json.dumps(msg) + "\n")

    back = session.load(s.id)
    # The trailing assistant turn's tool call was never answered when the
    # process died -- repair() must drop it, same as any other resume.
    assert back.history == crashed_history[:-1]
    assert back.recovered == len(crashed_history) - 1


def test_load_ignores_a_truncated_trailing_jsonl_line(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.save()
    with s.jsonl_path.open("w") as f:
        f.write(json.dumps({"role": "user", "content": "a"}) + "\n")
        f.write(json.dumps({"role": "assistant", "content": "b"}) + "\n")
        f.write('{"role": "user", "content": "trunc')  # crash mid-write, no fsync

    back = session.load(s.id)
    assert back.history == [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert back.recovered == 2


def test_load_does_not_recover_when_jsonl_is_not_ahead(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.history = agentic_history(1)
    s.save()
    with s.jsonl_path.open("w") as f:
        f.write(json.dumps(s.history[0]) + "\n")

    back = session.load(s.id)
    assert back.recovered == 0
    assert back.history == s.history


def test_recovered_field_is_not_persisted_to_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.save()
    raw = json.loads((tmp_path / f"{s.id}.json").read_text())
    assert "recovered" not in raw


def test_session_list_rows_never_wrap(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DIR", tmp_path)
    s = session.Session.new(cwd=str(tmp_path))
    s.history = [{"role": "user", "content": "x" * 400}]
    s.save()
    import shutil
    width = shutil.get_terminal_size((80, 24)).columns
    assert all(len(line) < width for line in session.render_list().splitlines())


# ---- ledger-first compaction -------------------------------------------------


class FakeProvider:
    name = "fake-provider"


class FakeRole:
    context = 1_000_000
    model = "fake-model"
    alias = None
    provider = FakeProvider()


class FakeCfg:
    roles: dict = {"main": None}

    def role(self, name):
        return FakeRole()


def _scripted_summary(text, sink=None):
    async def stream(role, messages, tools=None):
        if sink is not None:
            sink.append(messages)
        yield "done", Turn(text=text)
    return stream


def compaction_history(rounds=8, result="x" * 400):
    h = [{"role": "user", "content": "do the thing"}]
    for i in range(rounds):
        h += [{"role": "assistant", "content": None,
               "tool_calls": [{"id": f"c{i}", "type": "function",
                               "function": {"name": "read",
                                            "arguments": json.dumps({"path": f"/f{i}.txt"})}}]},
              {"role": "tool", "tool_call_id": f"c{i}", "content": result},
              {"role": "assistant", "content": f"step {i} done"}]
    return h


def test_mark_resumed_replaces_previous_marker():
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hey"}]
    session.mark_resumed(history)
    session.mark_resumed(history)
    markers = [m for m in history if str(m["content"]).startswith(session.RESUME_PREFIX)]
    assert len(markers) == 1 and history[-1] is markers[0]
    assert "2 messages" in history[-1]["content"]
    empty: list = []
    session.mark_resumed(empty)
    assert empty == []
