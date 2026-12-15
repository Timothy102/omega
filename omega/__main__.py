import asyncio
import os
import sys
from typing import Any

from . import config, mcp, migrate, session, skills, subagent, tools, trace
from .config import Config
from .memory import consolidate
from .ui import plain

console = plain.console


async def main() -> None:
    argv = sys.argv[1:]
    # `--help`/`-h`/`help` used to fall through every check below and run a
    # real agent turn with the literal prompt "--help" -- handle them (and
    # `--version`) before any other dispatch, config.load() included, so a
    # broken or missing config never blocks either.
    if argv and argv[0] in ("-h", "--help", "help"):
        return console.print(_usage_text(), markup=False, highlight=False)
    if argv and argv[0] == "--version":
        return console.print(f"omega {_version()}")
    # Dispatch subcommands BEFORE config.load(): it exits when no API key is
    # set, which made `omega setup` -- the flow that sets the key -- unreachable.
    if argv and argv[0] == "setup":
        from .setup_server import serve
        return serve()
    if argv and argv[0] == "keys":
        from . import keys
        raise SystemExit(keys.main(argv[1:]))
    if argv and argv[0] == "onboard":
        from . import onboarding
        wrote = await onboarding.run()
        if not wrote:
            return console.print("[dim]onboarding cancelled -- no config written.[/dim]")
        return
    if argv and argv[0] == "sessions":
        # `sessions` lists and exits; silently swallowing further flags made
        # `omega sessions --resume X` look like it had done something.
        extra = [a for a in argv[1:] if a != "--"]
        if extra:
            console.print(f"[yellow]note:[/yellow] `sessions` only lists — "
                          f"ignoring {' '.join(extra)}")
            if "--resume" in extra:
                i = extra.index("--resume")
                sid = extra[i + 1] if i + 1 < len(extra) else "<id>"
                console.print(f"      to open it:  [bold]omega --resume {sid}[/bold]")
        return console.print(session.render_list())
    if argv and argv[0] == "memory":
        # gc needs config.load(), unlike setup/sessions above -- keep it local
        # to this branch instead of moving it above the flag-parsing section.
        cfg = config.load()
        if len(argv) > 1 and argv[1] == "gc":
            console.print(await consolidate.run(cfg, "project", force=True))
            console.print(await consolidate.run(cfg, "global", force=True))
        else:
            console.print("usage: omega memory gc")
        return
    if argv and argv[0] == "models":
        if len(argv) > 1 and argv[1] == "check":
            from . import models_check
            return console.print(await models_check.run(config.load()))
        return console.print(_render_models_table(config.load()))
    if argv and argv[0] == "skills":
        return _render_skills(argv[1:])
    if argv and argv[0] == "connections":
        return await _connections(argv[1:])
    if argv and argv[0] == "eval":
        from .eval import cli as eval_cli
        return await eval_cli.main(argv[1:])
    if argv and argv[0] == "trace":
        return _trace(argv[1:])
    if argv and argv[0] == "update":
        return await _update()
    if argv and argv[0] == "doctor":
        return _render_doctor()

    # `resume`/`continue` are aliases for `--resume <id>`/`--continue`: rewrite
    # argv into the flag form and fall through to the normal parsing below so
    # every downstream behaviour (mode, model, MCP) stays in one place. Both
    # branches either `return` or produce a recognized `--resume`/`--continue`
    # flag -- the token can never fall through and become literal prompt text.
    if argv and argv[0] == "resume":
        rewritten = await _resume_command(argv[1:])
        if rewritten is None:
            return
        argv = rewritten
    if argv and argv[0] == "continue":
        argv = ["--continue", *argv[1:]]

    # Parse every flag up front so order never matters.
    flags = {a for a in argv if a.startswith("-")}
    use_mcp, yolo = "--mcp" in flags, "--yolo" in flags
    want_plan = bool(flags & {"--plan", "-p"})
    want_continue = bool(flags & {"--continue", "-c"})
    resume_id = None
    if "--resume" in argv:
        i = argv.index("--resume")
        if i + 1 >= len(argv):
            return console.print("[red]--resume needs a session id[/red] "
                                 "(see `omega sessions`)")
        resume_id = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    model_arg = None
    if "--model" in argv:
        i = argv.index("--model")
        if i + 1 >= len(argv):
            return console.print("[red]--model needs an alias or model id[/red] "
                                 "(see `omega models`)")
        model_arg = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    argv = [a for a in argv
            if a not in ("--mcp", "--yolo", "--plan", "-p", "--continue", "-c")]
    # Anything else that still looks like a flag at the front is a typo, not a
    # prompt -- silently absorbing it into `" ".join(argv)` is how `--help`
    # ended up being sent to the model as literal text.
    if argv and argv[0].startswith("-"):
        console.print(f"[red]omega: unknown flag {argv[0]!r}[/red]")
        return console.print(_usage_text(), markup=False, highlight=False)

    cfg = config.load()
    # First run (no config file) or an unusable `main` role: config.load()
    # itself no longer exits for a missing key (that check is lazy), so this
    # is the one place that must decide between a short interactive setup and
    # the old hard-exit -- never leave it to whatever call happens to touch
    # the key deep inside a turn.
    if not config.CONFIG_PATH.exists() or not cfg.role("main").provider.has_key:
        if yolo or not sys.stdin.isatty():
            _ = cfg.role("main").provider.api_key  # raises the helpful SystemExit
        else:
            from . import onboarding
            wrote = await onboarding.run()
            if not wrote:
                _ = cfg.role("main").provider.api_key  # raises the helpful SystemExit
            cfg = config.load()
    subagent.CFG = cfg
    # --model overrides both `main` and `plan` for this session; resolved
    # against the catalog now so a typo is reported before any turn runs.
    model_alias = cfg.resolve_alias(model_arg) if model_arg else None
    if not yolo and sys.stdin.isatty():
        tools.CONFIRM = plain.confirm
        tools.ASK_USER = plain.ask_user

    sess = None
    if want_continue:
        sess = session.latest()
        if sess is None:
            return console.print("[dim]no session for this directory[/dim]")
    elif resume_id:
        sess = session.load(resume_id)
    # Deferred: the TUI shows this in-transcript instead of on the console
    # (printed before app.run_async() would just scroll away under the TUI).
    resumed_note = None
    if sess:
        resumed_note = (f"resumed {sess.id} — {sess.turns} turns, "
                        f"{len(sess.history)} messages · {sess.cwd}")

    # An explicit --plan must win over the stored mode: silently ignoring a
    # read-only flag is a safety bug, not a papercut.
    mode = "plan" if want_plan else (sess.mode if sess else "build")

    if use_mcp:
        with console.status("[dim]connecting MCP servers…[/dim]"):
            for name, status in (await mcp.load()).items():
                console.print(f"[dim]  {name}: {status}[/dim]")

    if sess is None:
        sess = session.Session.new(mode=mode)
    if model_alias:
        sess.model_override = model_alias
    tools.SESSION_ID = sess.id
    history = sess.history
    session.mark_resumed(history)

    prompt = " ".join(argv).strip()
    # A one-shot prompt always uses ui/plain.py, even from a real terminal;
    # the TUI only replaces the bare interactive REPL.
    if not prompt and sys.stdin.isatty() and sys.stdout.isatty():
        from .ui.tui import OmegaApp
        app = OmegaApp(cfg, sess, mode, history, model_alias=sess.model_override)
        if not yolo:
            tools.CONFIRM = app.confirm
            tools.ASK_USER = app.ask_user
        await app.run_async()
        await _consolidate_on_close(cfg)
        return

    if resumed_note:
        console.print(f"[dim]{resumed_note}[/dim]")
        if sess.cwd != os.getcwd():
            console.print(f"[yellow]{session.cwd_mismatch_note(sess.cwd)}[/yellow]")
        plain.print_resume_tail(history)

    # No prompt on argv and stdin isn't a terminal: read it from there, so
    # `echo "fix the tests" | omega` works instead of only piping into a REPL
    # that no longer exists for this invocation.
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()

    if prompt:
        await plain.run_prompt(cfg, history, prompt, mode, sess, model=sess.model_override)
        await _consolidate_on_close(cfg)
        return

    console.print("[dim]omega: no prompt given and not an interactive terminal[/dim]")


async def _resume_command(rest: list[str]) -> list[str] | None:
    """`omega resume [id]`. With an id (or prefix), rewrite to `--resume
    <id> ...` and let the caller fall through to the normal flow. With none,
    list this directory's sessions and, on a TTY, offer a numbered pick --
    returns None once this call has fully handled the request (nothing left
    to resume, or the user cancelled)."""
    if rest and not rest[0].startswith("-"):
        return ["--resume", rest[0], *rest[1:]]

    cwd = os.getcwd()
    rows = [s for s in session.all_sessions() if s.cwd == cwd][:20]
    if not rows:
        console.print("[dim]no sessions for this directory[/dim]")
        return None
    console.print(session.render_list(cwd=cwd, numbered=True))
    if not sys.stdin.isatty():
        return None
    try:
        answer = (await asyncio.to_thread(
            input, f"resume which? (1-{len(rows)}, or an id; blank to cancel): ")).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not answer:
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(rows):
        return ["--resume", rows[int(answer) - 1].id, *rest]
    matches = [s for s in rows if s.id.startswith(answer)]
    if len(matches) == 1:
        return ["--resume", matches[0].id, *rest]
    console.print(f"[red]no session matches {answer!r}[/red]")
    return None


def _trace(argv: list[str]) -> None:
    if not argv:
        return console.print("[red]usage: omega trace <session-id> [--tools] [--json][/red]")
    sess = session.load(argv[0])
    text = trace.render_timeline(sess.id, tools_only="--tools" in argv[1:],
                                 raw_json="--json" in argv[1:])
    console.print(text, markup="--json" not in argv[1:], highlight=False)


async def _run(cmd: list[str], *, merge_stderr: bool = False) -> str:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE)
    out, _ = await proc.communicate()
    return out.decode(errors="replace")


def _installed_from_pypi(tool_list: str) -> bool:
    """`uv tool list --show-version-specifiers` prints e.g.
    `omega-code v0.3.0 [required:  git+https://github.com/...]` for a git
    install, and no `[required: ...]` annotation for a PyPI one. Defaults to
    the PyPI path when `omega-code` isn't a `uv tool` at all."""
    for line in tool_list.splitlines():
        if line.startswith("omega-code"):
            return "git+" not in line
    return True


async def _update() -> None:
    listing = await _run(["uv", "tool", "list", "--show-version-specifiers"])
    target = "omega-code" if _installed_from_pypi(listing) \
        else "git+https://github.com/Timothy102/omega.git@main"
    console.print(f"[dim]uv tool install --force {target}[/dim]")
    install_out = await _run(["uv", "tool", "install", "--force", target], merge_stderr=True)
    console.print(install_out, markup=False, highlight=False)
    try:
        new_version = await _run(["omega", "--version"])
    except FileNotFoundError:
        new_version = f"omega {_version()}"
    console.print(new_version.strip() or f"omega {_version()}")


def _doctor_checks() -> list[tuple[str, bool, str]]:
    """(label, ok, detail) rows for `omega doctor`."""
    import shutil
    import stat

    rows: list[tuple[str, bool, str]] = []
    py_ok = sys.version_info >= (3, 11)
    rows.append(("python >= 3.11", py_ok, f"{sys.version_info.major}.{sys.version_info.minor}"))

    for tool in ("rg", "git", "node", "npx", "uv"):
        path = shutil.which(tool)
        rows.append((tool, path is not None, path or "not found"))

    cfg_ok, cfg_detail = True, "no config file yet"
    cfg: Config | None = None
    if config.CONFIG_PATH.exists():
        try:
            cfg = config.load()
            cfg_detail = f"{len(cfg.models)} models, {len(cfg.providers)} providers"
        except Exception as e:
            cfg_ok, cfg_detail = False, f"{type(e).__name__}: {e}"
    rows.append(("config valid", cfg_ok, cfg_detail))

    if cfg is not None:
        for name, provider in sorted(cfg.providers.items()):
            rows.append((f"provider key: {name}", provider.has_key,
                        provider.key_source if provider.has_key else "missing"))
        plaintext = [n for n, p in sorted(cfg.providers.items()) if p.api_key_literal]
        rows.append(("keys out of config.json", not plaintext,
                    "all by reference" if not plaintext
                    else f"{', '.join(plaintext)} stored in plaintext "
                         f"-- run `omega keys migrate`"))

    if config.CONFIG_PATH.exists():
        mode = stat.S_IMODE(config.CONFIG_PATH.stat().st_mode)
        rows.append(("config permissions (0600)", mode == 0o600, oct(mode)))

    return rows


def _render_doctor() -> None:
    from rich.table import Table
    table = Table(box=None)
    for col in ("CHECK", "", "DETAIL"):
        table.add_column(col)
    for label, ok, detail in _doctor_checks():
        mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
        table.add_row(label, mark, detail)
    console.print(table)


def _version() -> str:
    import importlib.metadata
    try:
        return importlib.metadata.version("omega-code")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0-dev"


def _usage_text() -> str:
    return (
        "omega -- a fast, small coding agent for your terminal\n\n"
        "usage:\n"
        "  omega [prompt] [flags]           one-shot, or bare for the interactive TUI\n"
        "  omega <subcommand> [args]\n\n"
        "subcommands:\n"
        "  sessions                list saved sessions\n"
        "  resume [id]              resume a session (prefix works; no id -- pick from a list)\n"
        "  continue                 resume this directory's last session\n"
        "  models                   show the model catalog and role defaults\n"
        "  models check             diff the catalog against live provider listings\n"
        "  skills                   list available skills\n"
        "  memory gc                consolidate memory now\n"
        "  connections [...]        manage MCP servers\n"
        "  eval [...]               run the eval harness (see `omega eval --help`)\n"
        "  trace <id>               print a session's event trace (--tools, --json)\n"
        "  update                   update omega to the latest release\n"
        "  keys [...]               show, store, or migrate provider API keys\n"
        "  doctor                   check your environment and config\n"
        "  setup                    browser-based setup wizard\n"
        "  onboard                  terminal setup wizard\n\n"
        "flags:\n"
        "  --plan, -p               read-only planning mode\n"
        "  --model <alias>          override the model for this session\n"
        "  --continue, -c           resume this directory's last session\n"
        "  --resume <id>            resume a specific session (id prefix works)\n"
        "  --yolo                   skip permission prompts\n"
        "  --mcp                    connect all MCP servers eagerly at startup\n"
        "  --version                print the version and exit\n"
        "  -h, --help, help         show this message"
    )


def _render_models_table(cfg: Config) -> str:
    """Grouped by capability tier, not alphabetically -- a flat A-Z list of
    eighteen aliases answers "what exists" but never "which one should I
    use". ROUTE is the provider whose key pays, with alternates in
    parentheses when the same model is reachable more than one way."""
    from . import catalog

    role_defaults: dict[str, list[str]] = {}
    for role_name, role in cfg.roles.items():
        # A role may be configured by raw model id instead of alias, in which
        # case `role.alias` is None and the column silently stayed empty --
        # map the id back to whichever alias serves it.
        alias = role.alias
        if not alias and role.model:
            alias = next((a for a, m in cfg.models.items() if m.model == role.model), None)
        if alias:
            role_defaults.setdefault(alias, []).append(role_name)

    lines: list[str] = [f"{'ALIAS':<16}{'ROUTE':<30}{'CONTEXT':>9}{'$/MTOK':>14}"
                        f"  {'DEFAULT FOR':<26}WHAT IT'S FOR"]
    for lab, aliases in catalog.grouped({a: m.model for a, m in cfg.models.items()}):
        lines.append("")
        lines.append(f"[dim]{catalog.LABS.get(lab, 'Yours')}[/dim]")
        for alias in aliases:
            m = cfg.models[alias]
            entry = catalog.BY_ALIAS.get(alias)
            alt = [p for p in catalog.providers_for(alias) if p != m.provider]
            route = m.provider + (f" (or {', '.join(alt)})" if alt else "")
            price = catalog.price_label(alias)
            ctx = (f"{m.context // 1000}k" if m.context < 1_000_000
                   else f"{m.context / 1_048_576:.1f}M")
            roles = ", ".join(sorted(role_defaults.get(alias, [])))
            purpose = f"{entry.name}: {entry.purpose}" if entry else m.model
            lines.append(f"{alias:<16}{route:<30}{ctx:>9}{price:>13} "
                         f"  {roles:<26}[dim]{purpose}[/dim]")
    return "\n".join(lines)


def _render_skills(argv: list[str]) -> None:
    from rich.table import Table

    if argv and argv[0] == "show":
        if len(argv) < 2:
            return console.print("[red]usage: omega skills show <name>[/red]")
        body = skills.load_body(argv[1])
        if body is None:
            return console.print(f"[red]no skill named {argv[1]!r}[/red]")
        return console.print(body)

    table = Table(box=None)
    for col in ("NAME", "SOURCE", "DESCRIPTION"):
        table.add_column(col)
    for s in skills.catalog():
        table.add_row(s.name, s.source, s.description)
    console.print(table)


def _fmt_last_used(ts: float | None) -> str:
    if ts is None:
        return "-"
    import datetime
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _connections_rows() -> list[tuple[str, str, str, str, str, str]]:
    """(name, state, tools, auth, source, last used), built from
    integrations.overview() -- omega's own servers plus what's importable from
    the catalog or Claude Code but isn't configured yet."""
    from . import integrations
    rows: list[tuple[str, str, str, str, str, str]] = []
    for r in integrations.overview():
        state = r["state"]
        if r["source"] == "catalog" and not r["verified"]:
            state = f"{state} (unverified)"
        rows.append((r["name"], state, str(r["tools"]) if r["state"] == "connected" else "-",
                    r["auth"] or "-", r["source"], _fmt_last_used(r["last_used"])))
    return rows


async def _connections(argv: list[str]) -> None:
    from rich.table import Table

    if not argv:
        table = Table(box=None)
        for col in ("NAME", "STATE", "TOOLS", "AUTH", "SOURCE", "LAST USED"):
            table.add_column(col)
        for row in _connections_rows():
            table.add_row(*row)
        return console.print(table)

    sub, rest = argv[0], argv[1:]

    if sub == "catalog":
        from . import integrations
        by_category: dict[str, list[Any]] = {}
        for i in integrations.CATALOG.values():
            by_category.setdefault(i.category, []).append(i)
        for category in sorted(by_category):
            console.print(f"\n[bold]{category}[/bold]")
            for i in sorted(by_category[category], key=lambda x: x.key):
                tag = "" if i.verified else " [dim]unverified[/dim]"
                console.print(f"  [bold]{i.key:<20}[/bold] {i.blurb}{tag}")
        return

    if sub == "add":
        return await _connections_add(rest)

    if sub in ("connect", "test"):
        if not rest:
            return console.print(f"[red]usage: omega connections {sub} <name>[/red]")
        name = rest[0]
        st = await mcp.connect(name)
        if sub == "test":
            await mcp.disconnect(name)
        if st.state == "needs_auth":
            console.print(f"[yellow]{name}: needs auth[/yellow] -- open {st.error} to "
                          f"authorise, then run `omega connections connect {name}` again")
        elif st.state == "connected":
            console.print(f"[green]{name}: connected[/green] ({st.tools} tools)")
        else:
            console.print(f"[red]{name}: {st.state}[/red]" + (f" -- {st.error}" if st.error else ""))
        return

    if sub in ("enable", "disable"):
        if not rest:
            return console.print(f"[red]usage: omega connections {sub} <name>[/red]")
        name = rest[0]
        try:
            await mcp.enable(name, sub == "enable")
        except KeyError:
            return console.print(f"[red]no such server {name!r}[/red] (see `omega connections`)")
        console.print(f"[green]{name}: {'enabled' if sub == 'enable' else 'disabled'}[/green]")
        return

    if sub == "remove":
        if not rest:
            return console.print("[red]usage: omega connections remove <name>[/red]")
        await mcp.remove(rest[0])
        console.print(f"[green]{rest[0]}: removed[/green]")
        return

    console.print(f"[red]unknown `omega connections {sub}`[/red] -- add, connect, enable, "
                  f"disable, remove, test, catalog")


async def _connections_add(rest: list[str]) -> None:
    import shlex

    from . import integrations

    if not rest:
        return console.print("[red]usage: omega connections add <catalog-key|name> "
                             "[--url U | --cmd \"...\"] [--env K=V ...][/red]")
    name = rest[0]
    url = cmd = None
    env: dict[str, str] = {}
    i = 1
    while i < len(rest):
        a = rest[i]
        if a == "--url" and i + 1 < len(rest):
            url, i = rest[i + 1], i + 2
        elif a == "--cmd" and i + 1 < len(rest):
            cmd, i = rest[i + 1], i + 2
        elif a == "--env" and i + 1 < len(rest):
            k, _, v = rest[i + 1].partition("=")
            env[k] = v
            i += 2
        else:
            i += 1

    catalog = integrations.CATALOG.get(name)
    spec: dict[str, Any] = {}
    if catalog is not None:
        spec["catalog"] = catalog.key
        if catalog.transport == "remote" and catalog.url:
            spec["url"] = catalog.url
        elif catalog.command:
            import os
            cmdline = [c.replace("<cwd>", os.getcwd()) for c in catalog.command]
            spec["command"], spec["args"] = cmdline[0], cmdline[1:]

    if url:
        spec["url"] = url
        spec.pop("command", None)
        spec.pop("args", None)
    if cmd:
        parts = shlex.split(cmd)
        spec["command"], spec["args"] = parts[0], parts[1:]
        spec.pop("url", None)
    if env:
        spec["env"] = env

    if not spec.get("command") and not spec.get("url"):
        return console.print("[red]give --url, --cmd, or a known catalog key[/red] "
                             "(see `omega connections catalog`)")

    mcp.add(name, spec)
    hint = ""
    if catalog and catalog.auth == "oauth":
        hint = f" -- run `omega connections connect {name}` to authorise"
    elif catalog and catalog.env and not env:
        hint = f" -- needs env: {', '.join(catalog.env)} (rerun with --env K=V)"
    console.print(f"[green]{name}: added[/green]{hint}")


async def _consolidate_on_close(cfg: Config) -> None:
    # A provider error here must never block exit -- consolidation is a
    # courtesy, not a precondition for closing the session.
    try:
        for scope in ("project", "global"):
            summary = await consolidate.run(cfg, scope, force=False)
            if summary:
                console.print(f"[dim]{summary}[/dim]")
    except Exception:
        pass


async def _main_guarded() -> None:
    try:
        await main()
    finally:
        await mcp.shutdown()


def cli() -> None:
    migrate.run()
    # uvicorn owns its own event loop, so the daemon must start before
    # asyncio.run() below.
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        from .server.app import main as serve_main
        args = sys.argv[2:]
        port = int(args[args.index("--port") + 1]) if "--port" in args else 7777
        return serve_main(port=port)
    try:
        asyncio.run(_main_guarded())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    cli()
