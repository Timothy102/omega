"""Native OAuth for remote MCP servers: one browser click, then never again.

Replaces proxying every remote server through `npx mcp-remote`, which cost a
node process per server and a cold npm start per session."""
from __future__ import annotations

import asyncio
import html
import json
import re
import socket
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)
from pydantic import AnyUrl

DIR = Path.home() / ".omega" / "mcp-auth"
CALLBACK_TIMEOUT = 300.0


class NeedsAuth(Exception):
    """Raised instead of opening a browser nobody asked for."""

    def __init__(self, url: str) -> None:
        super().__init__("needs sign-in")
        self.url = url


class Store:
    """One 0600 JSON file per server. Holds what the SDK's own storage
    protocol forgets: when the token expires and where to refresh it. Without
    those two a restarted client treats an expired token as valid, gets a 401,
    and sends the user back to the browser instead of refreshing."""

    def __init__(self, name: str) -> None:
        self.path = DIR / f"{re.sub(r'[^A-Za-z0-9._-]', '_', name)}.json"

    def read(self) -> dict[str, Any]:
        try:
            return dict(json.loads(self.path.read_text()))
        except (OSError, ValueError):
            return {}

    def write(self, **fields: Any) -> None:
        data = {**self.read(), **fields}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps(data))
        tmp.replace(self.path)

    async def get_tokens(self) -> OAuthToken | None:
        raw = self.read().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        expires = time.time() + tokens.expires_in if tokens.expires_in else None
        self.write(tokens=tokens.model_dump(mode="json", exclude_none=True), expires_at=expires)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self.read().get("client")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.write(client=client_info.model_dump(mode="json", exclude_none=True))


class Provider(OAuthClientProvider):
    async def _initialize(self) -> None:
        await super()._initialize()
        assert isinstance(self.context.storage, Store)
        saved = self.context.storage.read()
        self.context.token_expiry_time = saved.get("expires_at")
        if saved.get("server"):
            self.context.oauth_metadata = OAuthMetadata.model_validate(saved["server"])
        if saved.get("resource"):
            self.context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(saved["resource"])

    async def _handle_token_response(self, response: Any) -> None:
        await super()._handle_token_response(response)
        assert isinstance(self.context.storage, Store)
        server, resource = self.context.oauth_metadata, self.context.protected_resource_metadata
        self.context.storage.write(
            server=server.model_dump(mode="json", exclude_none=True) if server else None,
            resource=resource.model_dump(mode="json", exclude_none=True) if resource else None)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _page(text: str) -> bytes:
    body = (f"<!doctype html><meta charset=utf-8><title>omega</title><body style='font:16px -apple-system,"
            f"sans-serif;display:grid;place-items:center;height:90vh'><p>{html.escape(text)}</p>").encode()
    return (b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)


async def _wait_for_callback(port: int) -> tuple[str, str | None]:
    got: asyncio.Future[tuple[str, str | None]] = asyncio.get_running_loop().create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = (await reader.readline()).decode(errors="replace").split(" ")
        query = parse_qs(urlsplit(line[1]).query) if len(line) > 1 else {}
        code, error = query.get("code", [""])[0], query.get("error", [""])[0]
        if code or error:
            writer.write(_page("Connected. You can close this tab." if code else f"Sign-in failed: {error}"))
        else:
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        if not got.done():
            if code:
                got.set_result((code, query.get("state", [None])[0]))
            elif error:
                got.set_exception(RuntimeError(f"sign-in failed: {error}"))

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    async with server:
        return await asyncio.wait_for(got, CALLBACK_TIMEOUT)


def provider(name: str, url: str, cfg: dict[str, Any], interactive: bool) -> Provider:
    store = Store(name)
    preset = cfg.get("oauth") or {}
    # The redirect URI is fixed at registration time, so a stored client keeps
    # the port it registered with.
    saved = (store.read().get("client") or {}).get("redirect_uris") or []
    port = int(preset.get("callbackPort") or (urlsplit(saved[0]).port if saved else 0) or _free_port())
    path = "/callback"
    redirect = f"http://localhost:{port}{path}"
    if preset.get("clientId") and not saved:
        store.write(client={"client_id": preset["clientId"], "redirect_uris": [redirect],
                            "token_endpoint_auth_method": "none"})

    async def on_redirect(auth_url: str) -> None:
        if not interactive:
            raise NeedsAuth(auth_url)
        await asyncio.to_thread(webbrowser.open, auth_url)

    async def on_callback() -> tuple[str, str | None]:
        return await _wait_for_callback(port)

    metadata = OAuthClientMetadata(
        client_name="omega", redirect_uris=[AnyUrl(saved[0] if saved else redirect)],
        grant_types=["authorization_code", "refresh_token"], response_types=["code"],
        token_endpoint_auth_method="none")
    return Provider(url, metadata, store, on_redirect, on_callback, CALLBACK_TIMEOUT)
