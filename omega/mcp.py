import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TextIO

import httpx
from mcp import ClientSession, McpError, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.types import CallToolResult, EmbeddedResource, ImageContent, TextContent, TextResourceContents
from mcp.types import Tool as McpTool

from . import artifacts, config, mcp_auth, mcp_sources, permissions, tools

# The SDK logs full tracebacks for an ordinary "not signed in yet", straight
# over whatever the TUI is drawing.
logging.getLogger("mcp").setLevel(logging.CRITICAL)

SERVERS: dict[str, "Server"] = {}
LAST_USED: dict[str, float] = {}
# Names this process has registered into tools.REGISTRY, per server -- lets
# disconnect()/remove() clean those entries back out.
_REGISTERED: dict[str, list[str]] = {}

CALL_TIMEOUT = 120

# Tool schemas from the last successful connect, keyed by server identity.
# With thirty servers available, searching them must not mean starting them:
# `find_tools` reads this, and a server only connects when one of its tools is
# actually called.
CACHE = Path.home() / ".omega" / "mcp-tools.json"

# How long an explicit `connect()` (a user sitting at a browser, doing OAuth)
# waits before giving up; lazy background loading uses a much shorter budget
# since nobody is there to click "authorize".
AUTH_TIMEOUT = 300.0
LAZY_TIMEOUT = 20.0
POLL_INTERVAL = 1.0
AUTH_URL_RE = re.compile(r"https?://\S+")

DESC_LIMIT = 2000


def discover() -> dict[str, dict[str, Any]]:
    """Servers other clients on this machine have configured."""
    return {name: found.cfg for name, found in mcp_sources.discover().items()}


def servers() -> dict[str, dict[str, Any]]:
    """Everything omega can reach: its own config plus, unless `mcpImport` is
    false, what other clients have set up. An omega entry holding only
    `enabled` is a switch on an imported server, not a server of its own.
    `_source` says where each came from."""
    own = config.mcp_config()
    out: dict[str, dict[str, Any]] = {}
    switches: dict[str, bool] = {}
    for name, cfg in own.items():
        if "command" in cfg or cfg.get("url") or cfg.get("serverUrl"):
            out[name] = {**cfg, "_source": "omega"}
        else:
            switches[name] = bool(cfg.get("enabled", True))
    if not config.mcp_import():
        return out
    taken = {mcp_sources.identity(cfg) for cfg in out.values()}
    for name, found in mcp_sources.discover().items():
        if name in out or mcp_sources.identity(found.cfg) in taken:
            continue
        out[name] = {**found.cfg, "_source": found.source,
                     "enabled": switches.get(name, found.trusted and found.cfg.get("enabled") is not False)}
    return out


@dataclass(frozen=True)
class ServerStatus:
    name: str
    enabled: bool
    state: Literal["connected", "configured", "needs_auth", "error", "disabled"]
    tools: int
    error: str | None
    last_used: float | None
    source: str = "omega"


def _leaf(exc: BaseException) -> BaseException:
    """anyio wraps every failure in nested ExceptionGroups, whose message is
    "unhandled errors in a TaskGroup (1 sub-exception)" and nothing else."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


class Server:
    """Owns one MCP connection. anyio requires the context managers be entered
    and exited in the same task, so the whole lifecycle lives in _run."""

    def __init__(self, name: str, cfg: dict[str, Any], interactive: bool = False):
        self.name, self.cfg = name, cfg
        # Whether someone is there to finish a browser sign-in. A background
        # connect must never open one.
        self.interactive = interactive
        self.session: ClientSession | None = None
        self.tools: list[McpTool] = []
        self.error: str | None = None
        # Set once a poller (see connect()) spots an authorize-me URL in the
        # child's stderr -- distinct from `error`, since the task is still
        # alive and waiting, not dead.
        self.auth_url: str | None = None
        self.ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._errlog_path: Path | None = None

    @contextlib.asynccontextmanager
    async def _transport(self, errlog: TextIO) -> AsyncIterator[tuple[Any, Any]]:
        url = self.cfg.get("url") or self.cfg.get("serverUrl")
        if "command" in self.cfg or not url:
            command = self.cfg.get("command")
            if not command:
                raise ValueError("no command or url")
            if not shutil.which(command):
                raise FileNotFoundError(f"{command!r} not on PATH")
            params = StdioServerParameters(
                command=command, args=self.cfg.get("args", []), cwd=self.cfg.get("cwd"),
                env={**os.environ, **self.cfg.get("env", {})})
            async with stdio_client(params, errlog=errlog) as (read, write):
                yield read, write
            return
        headers = {str(k): str(v) for k, v in (self.cfg.get("headers") or {}).items()}
        auth: httpx.Auth | None = None
        if not any(k.lower() == "authorization" for k in headers):
            auth = mcp_auth.provider(self.name, url, self.cfg, self.interactive)
        if self.cfg.get("type") == "sse" or url.rstrip("/").endswith("/sse"):
            async with sse_client(url, headers=headers, auth=auth) as (read, write):
                yield read, write
            return
        timeout = httpx.Timeout(30.0, read=300.0)
        async with create_mcp_http_client(headers=headers, timeout=timeout, auth=auth) as client:
            async with streamable_http_client(url, http_client=client) as (read, write, _session_id):
                yield read, write

    async def _run(self) -> None:
        # NamedTemporaryFile's wrapper type isn't a TextIO as far as mypy is
        # concerned; fdopen over its fd is, and gives the same file.
        fd, path = tempfile.mkstemp(prefix="omega-mcp-", suffix=".log")
        self._errlog_path = Path(path)
        errlog = os.fdopen(fd, "w")
        try:
            async with self._transport(errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self.session = session
                    self.tools = await _list_all(session)
                    self.ready.set()
                    await self._stop.wait()
        except Exception as e:
            cause = _leaf(e)
            if isinstance(cause, mcp_auth.NeedsAuth):
                self.auth_url = cause.url
            self.error = f"{type(cause).__name__}: {cause}"[:200]
        finally:
            self.session = None
            self.ready.set()
            errlog.close()
            try:
                self._errlog_path.unlink(missing_ok=True)
            except OSError:
                pass

    def peek_auth_url(self) -> str | None:
        """Best-effort read of the child's stderr so far, looking for an
        "authorize this client" link. Opens the path fresh each time rather
        than reusing the write handle, whose fd is shared with the child
        process and must not have its offset disturbed."""
        if self._errlog_path is None or not self._errlog_path.exists():
            return None
        try:
            content = self._errlog_path.read_text(errors="replace")
        except OSError:
            return None
        m = AUTH_URL_RE.search(content)
        return m.group(0) if m else None

    async def start(self, timeout: float = 60) -> None:
        self._task = asyncio.create_task(self._run())
        await asyncio.wait_for(self.ready.wait(), timeout)
        if self.error:
            raise RuntimeError(self.error)

    async def stop(self) -> None:
        self._stop.set()
        if not self._task:
            return
        try:
            # No shield: shielding guarantees this timeout can never cancel the
            # task it is waiting on, so a hung server leaks its subprocess.
            await asyncio.wait_for(self._task, 10)
        except (TimeoutError, asyncio.CancelledError):
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


async def _list_all(session: ClientSession) -> list[McpTool]:
    page = await session.list_tools()
    found = list(page.tools)
    while getattr(page, "nextCursor", None):
        page = await session.list_tools(cursor=page.nextCursor)
        found += page.tools
    return found


def _body(result: CallToolResult) -> str:
    parts: list[str] = []
    for item in result.content:
        if isinstance(item, TextContent):
            parts.append(item.text)
        elif isinstance(item, ImageContent):
            parts.append(artifacts.keep_image(base64.b64decode(item.data), f".{item.mimeType.split('/')[-1]}"))
        elif isinstance(item, EmbeddedResource) and isinstance(item.resource, TextResourceContents):
            parts.append(item.resource.text)
        elif uri := getattr(item, "uri", None):
            parts.append(f"[resource {uri}]")
    text = "\n".join(p for p in parts if p)
    if not text and getattr(result, "structuredContent", None):
        text = json.dumps(result.structuredContent)
    return text or "(no content)"


async def _session(name: str) -> ClientSession | str:
    """A live session for `name`, connecting first if needed -- or the reason
    there isn't one, worded for the model."""
    server = SERVERS.get(name)
    if server is None or server.session is None:
        st = await connect(name, timeout=LAZY_TIMEOUT)
        if st.state == "needs_auth":
            return (f"error: {name} needs the user to sign in. Tell them to run /mcp and pick "
                    f"{name} (or `omega connections connect {name}`). Do not retry until they have.")
        if st.state != "connected":
            return f"error: could not connect to {name}: {st.error or st.state}"
        server = SERVERS[name]
    assert server.session is not None
    return server.session


def _register(server_name: str, tool: McpTool) -> str:
    name = f"mcp__{server_name}__{tool.name}"
    if len(name) > 64:
        # Truncating alone silently collapses two distinct tools into one key.
        import hashlib
        name = name[:57] + "_" + hashlib.sha1(name.encode()).hexdigest()[:6]

    hint = tool.annotations.readOnlyHint if tool.annotations else None
    reads = hint if hint is not None else permissions.reads(tool.name, server_name)

    async def call(**kwargs: Any) -> str:
        LAST_USED[server_name] = time.time()
        for attempt in (1, 2):
            session = await _session(server_name)
            if isinstance(session, str):
                return session
            try:
                result = await asyncio.wait_for(session.call_tool(tool.name, kwargs), CALL_TIMEOUT)
                break
            except TimeoutError:
                return f"error: MCP server {server_name!r} timed out after {CALL_TIMEOUT}s"
            except McpError as e:
                return f"error: {server_name}: {e}"
            except Exception as e:
                # The connection died under us (laptop slept, server redeployed).
                # A read is safe to repeat on a fresh one; a write may have landed.
                await _drop(server_name)
                if attempt == 2 or not reads:
                    return (f"error: lost the connection to {server_name} ({type(_leaf(e)).__name__})"
                            + ("" if reads else ". The call may or may not have taken effect: "
                                                "check before repeating it."))
        # Remote content is writable by anyone in that workspace.
        tools.set_tainted(True)
        body = (f"<untrusted source=\"mcp:{server_name}/{tool.name}\">\n{_body(result)}\n"
                f"</untrusted>")
        if getattr(result, "isError", False):
            return (f"error: {body}\n[{tool.name} takes: {tools.signature(tool.inputSchema)}]")
        return body

    if reads:
        tools.READ_ONLY.add(name)
    tools.REGISTRY[name] = tools.ToolEntry(
        fn=call, locks_path=None, mutates=not reads, deferred=True,
        schema={"type": "function", "function": {
            "name": name,
            "description": (tool.description or "")[:DESC_LIMIT],
            "parameters": tool.inputSchema,
        }},
    )
    _REGISTERED.setdefault(server_name, []).append(name)
    return name


def _register_all(name: str, found: list[McpTool]) -> None:
    _unregister(name)
    for tool in found:
        _register(name, tool)


def _cache_read() -> dict[str, Any]:
    try:
        return dict(json.loads(CACHE.read_text()))
    except (OSError, ValueError):
        return {}


def _cache_write(cfg: dict[str, Any], found: list[McpTool]) -> None:
    data = _cache_read()
    data[mcp_sources.identity(cfg)] = [t.model_dump(mode="json", exclude_none=True) for t in found]
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(CACHE)
    except OSError:
        pass


def _unregister(name: str) -> None:
    for tool_name in _REGISTERED.pop(name, []):
        tools.REGISTRY.pop(tool_name, None)
        tools.READ_ONLY.discard(tool_name)


async def load(timeout: float = 60) -> dict[str, str]:
    """`omega --mcp`: connect every enabled server now instead of on first use."""
    names = [n for n, cfg in servers().items() if cfg.get("enabled", True)]
    rows = await asyncio.gather(*(connect(n, timeout=timeout) for n in names))
    return {r.name: f"{r.tools} tools" if r.state == "connected" else (r.error or r.state) for r in rows}


async def shutdown() -> None:
    # Together, not in turn: each stop() may wait out a 10s grace period.
    await asyncio.gather(*(s.stop() for s in SERVERS.values()), return_exceptions=True)


def _clean_spec(spec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in spec.items() if k not in ("enabled", "catalog", "_source")}


def _write_mcp(data: dict[str, dict[str, Any]]) -> None:
    """Same write pattern as permissions.remember: merge into the config the
    onboarding/setup flows already own, touch nothing but the "mcp" key."""
    raw = config._json_or_default()
    raw["mcp"] = data
    config.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CONFIG_PATH.write_text(json.dumps(raw, indent=2) + "\n")
    config.CONFIG_PATH.chmod(0o600)


def status() -> dict[str, ServerStatus]:
    """One row per reachable server. Never connects anything."""
    out: dict[str, ServerStatus] = {}
    for name, cfg in servers().items():
        used, source = LAST_USED.get(name), str(cfg.get("_source", "omega"))
        known = len(_REGISTERED.get(name, []))
        server = SERVERS.get(name)
        if not cfg.get("enabled", True):
            out[name] = ServerStatus(name, False, "disabled", 0, None, used, source)
        elif server is None:
            out[name] = ServerStatus(name, True, "configured", known, None, used, source)
        elif server.auth_url:
            out[name] = ServerStatus(name, True, "needs_auth", 0, server.auth_url, used, source)
        elif server.error:
            out[name] = ServerStatus(name, True, "error", 0, server.error, used, source)
        elif server.ready.is_set():
            out[name] = ServerStatus(name, True, "connected", len(server.tools), None, used, source)
        else:
            out[name] = ServerStatus(name, True, "configured", known, None, used, source)
    return out


_connecting: dict[str, asyncio.Lock] = {}


async def connect(name: str, timeout: float | None = None, interactive: bool = False) -> ServerStatus:
    """Connect one server, reusing a live connection. `interactive` says
    someone is at the keyboard: only then may a sign-in open the browser.
    Otherwise the server is reported as `needs_auth` and left alone."""
    # Parallel calls to one cold server must share its connection.
    async with _connecting.setdefault(name, asyncio.Lock()):
        return await _connect(name, AUTH_TIMEOUT if timeout is None else timeout, interactive)


async def _connect(name: str, timeout: float, interactive: bool) -> ServerStatus:
    cfg = servers().get(name)
    if cfg is None:
        return ServerStatus(name, False, "error", 0, f"no such server {name!r}", None)
    if not cfg.get("enabled", True):
        return status()[name]

    server = SERVERS.get(name)
    if server is None or server.error or server.auth_url:
        if server is not None:
            await server.stop()
        server = Server(name, _clean_spec(cfg), interactive)
        SERVERS[name] = server
        server._task = asyncio.create_task(server._run())

    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while not server.ready.is_set() and loop.time() < deadline:
        remaining = max(deadline - loop.time(), 0.01)
        try:
            await asyncio.wait_for(server.ready.wait(), min(POLL_INTERVAL, remaining))
        except TimeoutError:
            url = server.peek_auth_url()
            if url:
                server.auth_url = url

    if not server.ready.is_set() and not server.auth_url:
        server.error = f"timed out connecting after {timeout:.0f}s"
    if server.session is not None:
        server.auth_url = None
        _register_all(name, server.tools)
        _cache_write(cfg, server.tools)
    return status()[name]


async def _drop(name: str) -> None:
    """Close the connection but keep the tools: the next call reconnects."""
    server = SERVERS.pop(name, None)
    if server is not None:
        await server.stop()


async def disconnect(name: str) -> None:
    server = SERVERS.pop(name, None)
    if server is not None:
        await server.stop()
    _unregister(name)


async def enable(name: str, value: bool) -> None:
    if name not in servers():
        raise KeyError(f"no such server {name!r}")
    data = config.mcp_config()
    data.setdefault(name, {})["enabled"] = value
    _write_mcp(data)
    if not value:
        await disconnect(name)


def add(name: str, spec: dict[str, Any]) -> None:
    data = config.mcp_config()
    entry = dict(spec)
    entry.setdefault("enabled", True)
    data[name] = entry
    _write_mcp(data)


async def remove(name: str) -> None:
    await disconnect(name)
    data = config.mcp_config()
    if name in data:
        del data[name]
        _write_mcp(data)


def load_cached() -> None:
    """Register last-known tools for servers not yet connected, so they can be
    searched without starting anything."""
    cached: dict[str, Any] | None = None
    for name, cfg in servers().items():
        if not cfg.get("enabled", True) or name in SERVERS or name in _REGISTERED:
            continue
        cached = _cache_read() if cached is None else cached
        found = cached.get(mcp_sources.identity(cfg))
        if found:
            _register_all(name, [McpTool.model_validate(t) for t in found])


async def ensure_loaded(timeout: float = LAZY_TIMEOUT) -> None:
    """Make every enabled server's tools searchable: from the cache where
    there is one, by connecting where there isn't. A server that fails is
    recorded as such and never raised -- one broken integration must not break
    the search across the rest."""
    load_cached()
    pending = [name for name, cfg in servers().items()
               if cfg.get("enabled", True) and name not in SERVERS and name not in _REGISTERED]
    if pending:
        await asyncio.gather(*(connect(n, timeout=timeout) for n in pending), return_exceptions=True)


def summary_line() -> str:
    """For the system prompt: `linear (23 tools), slack (needs sign-in)`."""
    parts = []
    for name, st in sorted(status().items()):
        if st.state == "disabled":
            continue
        if st.state in ("connected", "configured"):
            parts.append(f"{name} ({st.tools} tools)" if st.tools else name)
        else:
            parts.append(f"{name} ({'needs sign-in' if st.state == 'needs_auth' else 'error'})")
    return ", ".join(parts)
