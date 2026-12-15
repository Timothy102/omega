import asyncio

import pytest

from omega import permissions, tools
from omega.llm import ToolCall


def call(name, **args):
    import json
    return ToolCall("id", name, json.dumps(args))


@pytest.mark.asyncio
async def test_plan_mode_actually_blocks_bash(tmp_path):
    """Regression: filtering schemas only HID the tool; run() executed it anyway."""
    sentinel = tmp_path / "breach.txt"
    result = await tools.run(call("bash", command=f"touch {sentinel}"),
                             allowed=tools.READ_ONLY)
    assert "not permitted" in result
    assert not sentinel.exists()


@pytest.mark.asyncio
async def test_subagent_cannot_reach_mutating_tools():
    allowed = tools.READ_ONLY - {"subagent"}
    for name in ("write", "edit", "bash"):
        args = {"write": {"path": "x", "content": "c"}, "edit": {"path": "x", "old": "a", "new": "b"},
                "bash": {"command": "touch x"}}[name]
        assert "not permitted" in await tools.run(call(name, **args), allowed=allowed)


@pytest.mark.asyncio
async def test_bash_timeout_kills_the_process_group(approve_all, tmp_path):
    """Regression: subprocess.run killed only the shell; children survived."""
    sentinel = tmp_path / "orphan.txt"
    result = await tools.run(call(
        "bash", command=f"(sleep 5; touch {sentinel}) & echo started", timeout=1))
    assert "timed out" in result
    await asyncio.sleep(6)
    assert not sentinel.exists(), "backgrounded child survived the timeout"


@pytest.mark.asyncio
async def test_bash_surfaces_exit_code_alongside_output(approve_all):
    """Regression: exit code only appeared when output was empty."""
    result = await tools.run(call("bash", command="echo compiled; exit 7"))
    assert "compiled" in result and "[exit 7]" in result


@pytest.mark.asyncio
async def test_stderr_survives_a_flood_of_stdout(approve_all):
    """Regression: head-only truncation dropped exactly the error message."""
    result = await tools.run(call(
        "bash", command="for i in $(seq 1 6000); do echo padpadpadpad; done; "
                        "echo FATAL_MARKER >&2; exit 1"))
    assert "FATAL_MARKER" in result and "[exit 1]" in result


@pytest.mark.asyncio
async def test_bash_timeout_is_clamped(approve_all):
    assert "timed out after 1s" in await tools.run(
        call("bash", command="sleep 4", timeout=0))


def test_truncate_keeps_head_and_tail():
    text = "S" * 100 + "M" * 5000 + "E" * 100
    out = tools.truncate(text, 400)
    assert out.startswith("S") and out.endswith("E") and "truncated" in out


@pytest.mark.asyncio
async def test_edit_requires_a_unique_match(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("alpha\nalpha\n")
    assert "3 times" in await tools.run(call("edit", path=str(f), old="a", new="b")) \
        or "appears" in await tools.run(call("edit", path=str(f), old="alpha", new="b"))
    f.write_text("solo\n")
    assert "edited" in await tools.run(call("edit", path=str(f), old="solo", new="duo"))
    assert f.read_text() == "duo\n"
    assert "not found" in await tools.run(call("edit", path=str(f), old="zzz", new="y"))


@pytest.mark.asyncio
async def test_grep_distinguishes_no_matches_from_bad_regex(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n")
    assert "no matches" in await tools.run(call("grep", pattern="zzz", path=str(tmp_path)))
    assert "error" in await tools.run(call("grep", pattern="[unclosed", path=str(tmp_path)))


@pytest.mark.asyncio
async def test_reading_a_local_file_outside_cwd_does_not_taint(tmp_path):
    """Local files are the user's own (worktree edits, /tmp pastes). Only
    remote MCP content taints; tainting on any read outside cwd used to
    force a bash confirm on every worktree turn."""
    tools.set_tainted(False)
    out = await tools.run(call("read", path="/etc/hosts", limit=1))
    assert "error" not in out.lower() or "hosts" in out.lower()
    assert tools.TAINTED is False
    bash_out = await tools.run(call("bash", command="echo hi"))
    assert "hi" in bash_out
    assert "confirmation" not in bash_out


@pytest.mark.asyncio
async def test_concurrent_asks_for_the_same_rule_prompt_only_once():
    """Regression: both calls computed their ASK verdict before either
    prompt was answered, so choosing "always" on the first still left the
    second waiting on its own (stale) prompt instead of reusing the rule.

    bash no longer ASKs (permissions relaxed to the shell); `call_tool` is
    the remaining ASK surface, and one "always" covers the whole MCP server.
    """
    prompted = []

    async def confirm_always(name, args, why):
        prompted.append(args["name"])
        permissions.remember(permissions.rule_for(name, args), permissions.ALLOW)
        return True
    tools.CONFIRM = confirm_always

    import json
    await asyncio.gather(
        tools.run(ToolCall("a", "call_tool",
                           json.dumps({"name": "mcp__somedb__write_row", "arguments": {}}))),
        tools.run(ToolCall("b", "call_tool",
                           json.dumps({"name": "mcp__somedb__delete_row", "arguments": {}}))),
    )

    assert len(prompted) == 1


# ---- what models get wrong, and what they should hear back -------------------


async def test_wrong_arguments_are_answered_with_the_signature():
    result = await tools.run(call("call_tool", arguments={}))
    assert "missing name" in result and "name: string" in result


async def test_a_list_sent_as_a_json_string_is_decoded():
    from omega.tools.catalog import _as_declared
    entry = tools.ToolEntry(lambda: "", None, False, True, {"function": {"parameters": {
        "properties": {"ids": {"type": "array"}, "title": {"type": "string"}}}}})
    assert _as_declared({"ids": "[1, 2]", "title": "[draft]"}, entry) == {"ids": [1, 2], "title": "[draft]"}


async def test_a_near_miss_edit_shows_the_closest_lines(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("def total(items):   \n    return sum(items)\n")
    assert "edited" in await tools.run(call("edit", path=str(f), old="def total(items):\n    return sum(items)",
                                            new="def total(xs):\n    return sum(xs)"))
    miss = await tools.run(call("edit", path=str(f), old="    return sum(ys)", new="x"))
    assert "return sum(xs)" in miss


async def test_timed_out_command_keeps_its_output():
    result = await tools.run(call("bash", command="echo progress; sleep 5", timeout=1))
    assert "progress" in result and "timed out" in result


def test_only_looks_is_an_allowlist():
    from omega.permissions import only_looks
    for ok in ("git log --oneline -5 | head", "rg foo src && ls -la", "gh pr diff 12", "cat a 2>/dev/null",
               "git -C /tmp/x status", "sed -n 1,20p f.py", "find . -name '*.py'"):
        assert only_looks(ok), ok
    for bad in ("echo hi > f", "git push", "git log; rm -rf x", "cat $(rm x)", "find . -delete", "python x.py",
                "ls & rm x", "git diff --output=f", "sort -o f f", "gh pr merge 1", "rg --pre sh x", "git branch -D x",
                "sed -i s/a/b/ f", "ls\nrm x", "(rm x)", "FOO=1 rm x", "sed -n 1,2p f -i"):
        assert not only_looks(bad), bad


def test_risky_mcp_tools_ask_and_the_rest_do_not():
    from omega.permissions import ALLOW, ASK, decide
    for name, verdict in (("mcp__linear__list_issues", ALLOW), ("mcp__linear__save_issue", ALLOW),
                          ("mcp__notion__notion-search", ALLOW), ("mcp__slack__slack_send_message", ASK),
                          ("mcp__linear__delete_comment", ASK), ("mcp__supabase__execute_sql", ASK),
                          ("mcp__axiosm__send_bulk", ASK), ("mcp__linear__get_diff", ALLOW)):
        assert decide("call_tool", {"name": name})[0] == verdict, name
