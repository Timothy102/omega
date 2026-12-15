"""The MCP servers Claude Code has on this machine, so omega has them too.

Precedence, first wins: this project, then global, then enabled plugins.
omega's own config beats all of them -- see `mcp.servers()`.

A `.mcp.json` checked into a repo runs commands its author chose, so it is
listed but stays off until Claude Code, or the user here, has approved it."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HOME = Path.home()

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


@dataclass(frozen=True)
class Found:
    cfg: dict[str, Any]
    source: str
    trusted: bool = True


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _block(data: dict[str, Any], key: str = "mcpServers") -> dict[str, dict[str, Any]]:
    block = data.get(key)
    if not isinstance(block, dict):
        return {}
    return {str(k): v for k, v in block.items() if isinstance(v, dict)}


def _expand(node: Any, extra: dict[str, str]) -> Any:
    """`${VAR}` and `${VAR:-default}`, as Claude Code expands them. An unset
    variable is left in place, so the server fails with its name visible."""
    if isinstance(node, dict):
        return {k: _expand(v, extra) for k, v in node.items()}
    if isinstance(node, list):
        return [_expand(v, extra) for v in node]
    if not isinstance(node, str):
        return node

    def repl(m: re.Match[str]) -> str:
        value = extra.get(m.group(1)) or os.environ.get(m.group(1))
        return value if value is not None else (m.group(2) if m.group(2) is not None else m.group(0))

    return _VAR.sub(repl, node)


def identity(cfg: dict[str, Any]) -> str:
    """The same server under two names is one server: a remote one is its URL
    (including when it is reached through an `npx mcp-remote <url>` proxy), a
    local one its command line."""
    url = cfg.get("url") or cfg.get("serverUrl")
    args = [str(a) for a in cfg.get("args") or []]
    if not url and any("mcp-remote" in a for a in args):
        url = next((a for a in args if a.startswith(("http://", "https://"))), None)
    if url:
        return str(url).rstrip("/").lower()
    return " ".join([str(cfg.get("command", "")), *args])


def _claude_plugins() -> dict[str, Found]:
    enabled = _json(HOME / ".claude" / "settings.json").get("enabledPlugins") or {}
    installed = _json(HOME / ".claude" / "plugins" / "installed_plugins.json").get("plugins") or {}
    out: dict[str, Found] = {}
    for plugin, entries in installed.items():
        if not enabled.get(plugin) or not entries:
            continue
        root = Path(str(entries[0].get("installPath", "")))
        raw = _json(root / ".mcp.json")
        servers = _block(raw) or {k: v for k, v in raw.items()
                                  if isinstance(v, dict) and ("command" in v or "url" in v)}
        servers = servers or _block(_json(root / ".claude-plugin" / "plugin.json"))
        for name, cfg in servers.items():
            out.setdefault(name, Found(_expand(cfg, {"CLAUDE_PLUGIN_ROOT": str(root)}),
                                       f"claude plugin {plugin.split('@')[0]}"))
    return out


def discover(cwd: str | None = None) -> dict[str, Found]:
    here = Path(cwd or os.getcwd()).resolve()
    claude = _json(HOME / ".claude.json")
    layers: list[dict[str, Found]] = []

    projects = claude.get("projects")
    projects = projects if isinstance(projects, dict) else {}
    # Deepest project first: the closest scope is the most specific.
    for directory in (here, *here.parents):
        scoped = projects.get(str(directory))
        if isinstance(scoped, dict):
            layers.append({n: Found(_expand(c, {}), "claude project")
                           for n, c in _block(scoped).items()})
        # Only what Claude Code already had approved by name counts as trusted.
        approved = set((scoped or {}).get("enabledMcpjsonServers") or []) if isinstance(scoped, dict) else set()
        repo = _block(_json(directory / ".mcp.json"))
        if repo:
            layers.append({n: Found(_expand(c, {}), ".mcp.json", trusted=n in approved)
                           for n, c in repo.items()})
        if directory == HOME:
            break

    layers.append({n: Found(_expand(c, {}), "claude") for n, c in _block(claude).items()})
    layers.append(_claude_plugins())

    out: dict[str, Found] = {}
    seen: set[str] = set()
    for layer in layers:
        for name, found in layer.items():
            key = identity(found.cfg)
            if not key or key in seen:
                continue
            seen.add(key)
            out[_unique(name, out)] = found
    return out


def _unique(name: str, taken: dict[str, Found]) -> str:
    # `__` separates server from tool in `mcp__<server>__<tool>`.
    base = re.sub(r"[^A-Za-z0-9-]+", "-", name).strip("-").lower() or "server"
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}-{n}", n + 1
    return candidate
