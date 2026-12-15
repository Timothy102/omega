"""Reading back, and building up, artifacts."""
from __future__ import annotations

from . import I, S, tool


def _session() -> str:
    from .. import tools
    if tools.SESSION_ID is None:
        raise RuntimeError("no active session")
    return tools.SESSION_ID


@tool("fetch_result", "Read more of a large result that was saved as an artifact. To find something in it, "
      "grep the file path shown beside the id instead of paging.",
      {"id": S, "offset": I, "limit": I}, ["id"])
def _fetch_result(id: str, offset: int = 0, limit: int = 0) -> str:
    from .. import artifacts
    return artifacts.fetch(_session(), id, offset, limit or artifacts.PAGE_CHARS)


@tool("list_artifacts", "List this session's artifacts: id, kind, size, title.", {}, [])
def _list_artifacts() -> str:
    from .. import artifacts
    return "\n".join(f"{r['id']}  {r['kind']}  {r['size']} chars  {r['title']}"
                     for r in artifacts.list_artifacts(_session())) or "(no artifacts this session)"


@tool("save_artifact", "Keep long-form content you are building up (a plan, a report) so you need not repeat "
      "it; returns an id to update later.",
      {"title": S, "content": S}, ["title", "content"], mutates=True)
def _save_artifact(title: str, content: str) -> str:
    from .. import artifacts
    return f"saved artifact {artifacts.save(_session(), content, title, 'authored')} ({len(content)} chars)"


@tool("update_artifact", "Replace the whole content of an artifact made with save_artifact.",
      {"id": S, "content": S}, ["id", "content"], mutates=True)
def _update_artifact(id: str, content: str) -> str:
    from .. import artifacts
    return artifacts.update(_session(), id, content)
