"""Regenerate docs/images: `uv run python scripts/screenshots.py`.

The app, tools, diffs, checks and git are real and run on a throwaway repo in a
throwaway home directory. Only the model's replies are scripted, so this needs
no API key and shows nothing of yours. Needs Google Chrome to turn SVG into PNG."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "docs" / "images"
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
HOME = Path(tempfile.mkdtemp(prefix="omega-shots-")).resolve()
REPO = HOME / "code" / "shortlinks"

# Set before omega is imported: its modules read the home directory on import.
os.environ.update(HOME=str(HOME), OMEGA_CONFIG=str(HOME / ".omega/config.json"),
                  OMEGA_UI_PREFS=str(HOME / ".omega/ui.json"), PYTHONDONTWRITEBYTECODE="1",
                  GIT_AUTHOR_NAME="Demo", GIT_AUTHOR_EMAIL="demo@example.com",
                  GIT_COMMITTER_NAME="Demo", GIT_COMMITTER_EMAIL="demo@example.com")

LINKS = '''"""Short links that stop working after a while."""
from dataclasses import dataclass


@dataclass
class Link:
    code: str
    target: str
    expires_at: float | None = None


class Store:
    def __init__(self) -> None:
        self._links: dict[str, Link] = {}

    def add(self, link: Link) -> None:
        self._links[link.code] = link

    def resolve(self, code: str, now: float) -> str | None:
        link = self._links.get(code)
        return link.target if link else None
'''
TESTS = '''from links import Link, Store


def test_a_link_resolves():
    store = Store()
    store.add(Link("a1", "https://example.com"))
    assert store.resolve("a1", now=0) == "https://example.com"
'''
NEW_TEST = '''

def test_an_expired_link_does_not_resolve():
    store = Store()
    store.add(Link("a1", "https://example.com", expires_at=100))
    assert store.resolve("a1", now=99) == "https://example.com"
    assert store.resolve("a1", now=100) is None
'''
OLD_BODY = "        return link.target if link else None\n"
NEW_BODY = '''        if link is None or (link.expires_at is not None and now >= link.expires_at):
            return None
        return link.target
'''
PROMPT = "Expired links still redirect. Fix it and add a test."
ANSWER = """Expired links now return nothing instead of redirecting.

- `links.py`: `resolve` ignored `expires_at`. It now checks it, and a link stops working at the exact second it expires.
- `tests/test_links.py`: a new test covers one second before expiry and the moment itself."""

# One entry per model round: what it says, and the tools it calls.
ROUNDS: list[tuple[str, list[tuple[str, dict[str, object]]]]] = [
    ("I'll look at how links are resolved.", [
        ("grep", {"pattern": "expires_at", "path": "."}),
        ("read", {"path": "links.py"}),
        ("read", {"path": "tests/test_links.py"})]),
    ("`resolve` never looks at `expires_at`. Fixing that and adding a test.", [
        ("edit", {"path": "links.py", "old": OLD_BODY, "new": NEW_BODY}),
        ("write", {"path": "tests/test_links.py", "content": TESTS + NEW_TEST})]),
    ("", [("bash", {"command": "python -m pytest -q"})]),
    (ANSWER, []),
]


def git(*args: str) -> None:
    subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True)


def build_world() -> None:
    (REPO / "tests").mkdir(parents=True)
    (HOME / ".omega").mkdir()
    git("init", "-b", "main")
    (REPO / ".gitignore").write_text(".omega/\n__pycache__/\n.pytest_cache/\n")
    (REPO / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    (REPO / "links.py").write_text(LINKS)
    git("add", ".")
    git("commit", "-m", "Short links with an expiry date")
    (REPO / "tests/test_links.py").write_text(TESTS)
    git("add", ".")
    git("commit", "-m", "Test that a link resolves")
    git("checkout", "-b", "fix-expiry")
    os.chdir(REPO)


async def fake_stream(role, messages, tools=None, fallback=None):  # type: ignore[no-untyped-def]
    from omega import llm
    if tools is None:  # naming the session
        yield "text", "Expired links"
        yield "done", llm.Turn(text="Expired links")
        return
    n = sum(m["role"] == "assistant" for m in messages)
    text, calls = ROUNDS[min(n, len(ROUNDS) - 1)]
    for word in text.split(" "):  # at a model's pace, so the app paints as it would
        await asyncio.sleep(0.02)
        yield "text", f"{word} "
    made = [llm.ToolCall(f"c{n}{i}", name, json.dumps(args)) for i, (name, args) in enumerate(calls)]
    for call in made:
        yield "tool", call
    size = sum(len(json.dumps(m)) for m in [*messages, *tools]) // 4
    yield "done", llm.Turn(text=text, tool_calls=made, prompt_tokens=size, completion_tokens=180,
                           cached_tokens=size * 9 // 10 if n else 0)


def remember_things() -> None:
    from omega.memory import store
    ids = [store.write_node("project", kind, title, body, cwd=str(REPO)) for kind, title, body in [
        ("entity", "Link store", "In-memory store in links.py, keyed by code."),
        ("decision", "Expiry is checked on read", "No background job deletes expired links."),
        ("fact", "Times are Unix seconds", "now and expires_at are floats, UTC."),
        ("preference", "Tests live in tests/", "One file per module, plain pytest."),
        ("open_question", "Custom codes?", "Whether users may choose their own code.")]]
    for a, b, relation in [(1, 0, "part_of"), (2, 1, "relates_to"), (3, 0, "relates_to"), (4, 0, "relates_to")]:
        store.add_edge("project", ids[a], ids[b], relation, cwd=str(REPO))


PAGES: dict[str, tuple[Path, int, int]] = {}


def save(app, name: str) -> None:  # type: ignore[no-untyped-def]
    svg = app.export_screenshot(title="omega")
    # Chrome uses the local monospace font: the web font lacks some glyphs.
    svg = re.sub(r"@font-face \{.*?\}", "", svg, flags=re.S).replace("Fira Code", "Menlo")
    w, h = (int(float(x)) + 1 for x in re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())  # type: ignore[union-attr]
    page = HOME / f"{name}.html"
    page.write_text(f"<meta charset=utf-8><style>body{{margin:0}}svg{{display:block;width:{w}px}}</style>{svg}")
    PAGES[name] = page, w, h


def render() -> None:
    """All at once, each with its own profile: Chrome is the slow part."""
    running = {name: subprocess.Popen(
        [CHROME, "--headless", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1.5",
         "--no-first-run", "--default-background-color=00000000", f"--user-data-dir={HOME / 'chrome' / name}",
         f"--window-size={w},{h}", f"--screenshot={OUT / name}.png", page.as_uri()],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for name, (page, w, h) in PAGES.items()}
    try:
        for name, chrome in running.items():
            if chrome.wait(timeout=45):
                raise SystemExit(f"Chrome failed on {name}")
            print(OUT / f"{name}.png")
    finally:
        for chrome in running.values():
            chrome.kill()


async def main() -> None:
    build_world()
    from omega import config, llm, onboarding, session, tools
    from omega.ui.tui import OmegaApp, prefs
    from omega.ui.tui.commands import dispatch
    llm.stream = fake_stream
    onboarding._save({"providers": {"openrouter": {**onboarding._OPENROUTER.provider, "apiKey": "demo"}},
                      "models": onboarding._OPENROUTER.catalog,
                      "roles": {r: {"alias": "gemini" if r in ("main", "plan", "subagent_mid") else "glm"}
                                for r in ("main", "plan", "subagent_fast", "subagent_mid", "compact", "memory")}})
    cfg = config.load()
    remember_things()

    async def shoot(theme: str, size: tuple[int, int], shots) -> None:  # type: ignore[no-untyped-def]
        prefs.save({"theme": theme, "details": size[0] >= 150})
        sess = session.Session.new(str(REPO))
        tools.SESSION_ID = sess.id
        app = OmegaApp(cfg, sess, "build", sess.history)
        async with app.run_test(size=size) as pilot:
            app.composer.prompt.put(PROMPT)
            await pilot.press("enter")
            await pilot.pause(0.5)
            while app.working:
                await pilot.pause(0.2)
            await pilot.pause(1)
            await shots(app, pilot)

    async def say(app, pilot, text: str) -> None:  # type: ignore[no-untyped-def]
        app.run_worker(dispatch(app, text))
        await pilot.pause(1)

    async def dark(app, pilot) -> None:  # type: ignore[no-untyped-def]
        save(app, "session")
        for command, name in (("/diff", "diff"), ("/model", "models"), ("/memory", "memory")):
            await say(app, pilot, command)
            save(app, name)
            await pilot.press("escape")
            await pilot.pause(0.3)

    async def light(app, pilot) -> None:  # type: ignore[no-untyped-def]
        save(app, "light")

    await shoot("dark", (150, 40), dark)
    git("checkout", "--", ".")
    await shoot("light", (110, 34), light)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(main())
        render()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
