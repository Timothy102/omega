"""web_search, web_fetch."""
from __future__ import annotations

from html.parser import HTMLParser
from typing import Any

import httpx

from . import S, set_tainted, tool

# A cheap model drives OpenRouter's hosted search and writes up what it found.
SEARCH_MODEL = "openai/gpt-6-luna"
_SEARCH = """Search the web and report what you find on: {query}

For each useful page give its title, URL, date if shown, and the facts or short quotes that bear on the \
query. Include numbers, versions and names exactly. Say plainly if the pages disagree or do not answer it. \
No preamble, no advice."""


def _untrusted(source: str, body: str) -> str:
    set_tainted(True)
    return f'<untrusted source="{source}">\n{body}\n</untrusted>'


@tool("web_search", "Search the web. Returns findings with their source URLs; open one with web_fetch for the "
      "full page.", {"query": S}, ["query"])
async def _web_search(query: str) -> str:
    from .. import config
    provider = config.load().providers.get("openrouter")
    key = provider.api_key if provider else ""
    if provider is None or not key:
        return ("error: web_search needs an OpenRouter key (`omega keys set openrouter`). "
                "If you know the address, web_fetch works without one.")
    async with httpx.AsyncClient(timeout=90) as client:
        r = await client.post(f"{provider.base_url}/responses", headers={"Authorization": f"Bearer {key}"}, json={
            "model": SEARCH_MODEL, "input": _SEARCH.format(query=query), "max_tool_calls": 3,
            "tools": [{"type": "openrouter:web_search", "parameters": {"engine": "parallel", "max_results": 6}}]})
    if r.status_code != 200:
        return f"error: search failed with HTTP {r.status_code}: {r.text[:300]}"
    text, sources = _read_search(r.json())
    if not text:
        return f"error: the search returned nothing for {query!r}"
    return _untrusted("web_search", text + ("\n\nPages seen:\n" + "\n".join(sources) if sources else ""))


def _read_search(data: dict[str, Any]) -> tuple[str, list[str]]:
    text: list[str] = []
    sources: dict[str, None] = {}
    for item in data.get("output") or []:
        for source in (item.get("action") or {}).get("sources") or []:
            if source.get("url"):
                sources[source["url"]] = None
        if item.get("type") == "message":
            text += [part.get("text", "") for part in item.get("content") or []]
    return "\n".join(filter(None, text)), list(sources)


@tool("web_fetch", "Fetch a URL as readable text. For a page that needs JavaScript or a login, use the browser "
      "or the matching integration instead.", {"url": S}, ["url"])
async def _web_fetch(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; omega)", "Accept": "text/markdown, text/html;q=0.9, */*;q=0.5"}
    async with httpx.AsyncClient(follow_redirects=True, timeout=30, headers=headers) as client:
        r = await client.get(url)
    if r.status_code >= 400:
        return f"error: HTTP {r.status_code} from {r.url}"
    kind = r.headers.get("content-type", "")
    if not any(k in kind for k in ("text", "json", "xml", "javascript", "yaml")):
        return f"error: {r.url} is {kind or 'not text'}; download it with curl if you need the file"
    body = html_to_text(r.text) if "html" in kind else r.text
    return _untrusted(str(r.url), body.strip() or "(the page has no text without JavaScript)")


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head", "iframe"}
    BLOCK = {"p", "div", "section", "article", "br", "tr", "ul", "ol", "table", "pre", "blockquote", "main"}
    BEFORE = {"h1": "\n\n# ", "h2": "\n\n## ", "h3": "\n\n### ", "h4": "\n\n#### ", "li": "\n- ",
              "td": " | ", "th": " | "}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.hidden = 0
        self.pre = 0
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.hidden += 1
        self.pre += tag == "pre"
        if tag == "a":
            self.links.append(dict(attrs).get("href") or "")
            self.out.append("[")
        self.out.append(self.BEFORE.get(tag) or ("\n" if tag in self.BLOCK else ""))

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.hidden = max(0, self.hidden - 1)
        self.pre -= tag == "pre" and self.pre > 0
        if tag == "a" and self.links:
            href = self.links.pop()
            self.out.append(f"]({href})" if href.startswith("http") else "]")
        if tag in self.BLOCK or tag in ("h1", "h2", "h3", "h4"):
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.out.append(data if self.pre else " ".join(data.split()) + " " * data[-1:].isspace())


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    lines = [line.rstrip() for line in "".join(parser.out).replace("[]", "").splitlines()]
    return "\n".join(line for i, line in enumerate(lines) if line or (i and lines[i - 1]))
