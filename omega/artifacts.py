"""Big tool results, and documents the agent is building, kept as files.

A result over the threshold reaches the model as a preview, an id and a path:
it can page the rest with fetch_result, or search the file with grep."""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any

from .tools import truncate

DIR = Path.home() / ".omega" / "sessions"

Meta = dict[str, Any]

# Set from 1,400 real offloads: at the old 4k, 85% of them were under 20k and
# were simply read back in full one round later.
OFFLOAD_THRESHOLD = 20_000
PREVIEW_CHARS = 4_000
PAGE_CHARS = 24_000


def _dir(session_id: str) -> Path:
    return DIR / session_id / "artifacts"


def path(session_id: str, artifact_id: str) -> Path:
    return _dir(session_id) / f"{artifact_id}.txt"


def _meta_path(session_id: str, artifact_id: str) -> Path:
    return _dir(session_id) / f"{artifact_id}.meta.json"


def _read_meta(file: Path) -> Meta:
    try:
        return dict(json.loads(file.read_text()))
    except (OSError, ValueError):
        return {}


def save(session_id: str, content: str, title: str | None = None, kind: str = "offload",
         artifact_id: str | None = None) -> str:
    artifact_id = artifact_id or secrets.token_hex(4)
    _dir(session_id).mkdir(parents=True, exist_ok=True)
    path(session_id, artifact_id).write_text(content)
    meta = _meta_path(session_id, artifact_id)
    now = time.time()
    tmp = meta.with_suffix(".tmp")
    tmp.write_text(json.dumps({"title": title or "", "kind": kind, "created": now, **_read_meta(meta),
                               "updated": now, "char_count": len(content)}, indent=1))
    tmp.replace(meta)
    return artifact_id


def update(session_id: str, artifact_id: str, content: str) -> str:
    if not _meta_path(session_id, artifact_id).exists():
        return f"error: no artifact {artifact_id!r} in session {session_id!r}"
    save(session_id, content, artifact_id=artifact_id)
    return f"updated artifact {artifact_id}"


def fetch(session_id: str, artifact_id: str, offset: int = 0, limit: int = PAGE_CHARS) -> str:
    file = path(session_id, artifact_id)
    if not file.exists():
        return f"error: no artifact {artifact_id!r} in session {session_id!r}"
    content = file.read_text()
    end = min(offset + limit, len(content))
    more = f"[chars {offset}-{end} of {len(content)}; next_offset={end}]" if end < len(content) else "[end]"
    return f"{content[offset:end]}\n{more}"


def list_artifacts(session_id: str) -> list[Meta]:
    rows = [(f.name.removesuffix(".meta.json"), _read_meta(f)) for f in sorted(_dir(session_id).glob("*.meta.json"))]
    return [{"id": artifact_id, "title": m.get("title", ""), "kind": m.get("kind", "offload"),
             "size": m.get("char_count", 0), "created": m.get("created", 0)} for artifact_id, m in rows if m]


def offload_if_large(text: str, session_id: str, threshold: int = OFFLOAD_THRESHOLD,
                     preview_limit: int = PREVIEW_CHARS) -> str:
    if len(text) <= threshold:
        return text
    artifact_id = save(session_id, text)
    return (f"{truncate(text, preview_limit)}\n"
            f"[full output: {len(text)} chars, saved as artifact {artifact_id} — fetch_result({artifact_id}) "
            f"pages it, or grep {path(session_id, artifact_id)}]")


def keep_image(data: bytes, suffix: str) -> str:
    """Store a copy and return the marker `llm` turns into an actual image. A
    copy, because the marker is resolved again on every later round."""
    from . import tools
    folder = _dir(tools.SESSION_ID or "no-session")
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{secrets.token_hex(4)}{suffix}"
    file.write_bytes(data)
    return f"[image {file}]"
