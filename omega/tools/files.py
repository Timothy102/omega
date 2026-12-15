"""read, write, edit."""
from __future__ import annotations

import difflib
import shutil
from pathlib import Path

from . import MAX_INLINE_CHARS, B, I, S, tool

IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

# Room for the line-number gutter's page footer under the inline cap.
_PAGE_CHARS = MAX_INLINE_CHARS - 400
_DIFF_LINES = 40


@tool("read", "Read a file as numbered lines, a page at a time (the footer gives the next offset). Also "
      "lists a directory, and shows you an image (png, jpg, gif, webp). `offset` is how many lines to skip.",
      {"path": S, "offset": I, "limit": I}, ["path"])
def _read(path: str, offset: int = 0, limit: int = 2000) -> str:
    p = Path(path).expanduser()
    if p.is_dir():
        names = sorted(f"{c.name}/" if c.is_dir() else c.name for c in p.iterdir())
        return f"{p} is a directory with {len(names)} entries:\n" + "\n".join(names[:500])
    if not p.exists():
        raise FileNotFoundError(f"{p}{_did_you_mean(p)}")
    if p.suffix.lower() in IMAGES:
        from ..artifacts import keep_image
        return keep_image(p.read_bytes(), p.suffix.lower())
    return _page(p.read_text(errors="replace").splitlines(), max(offset, 0), limit)


def _page(lines: list[str], offset: int, limit: int) -> str:
    chosen = lines[offset:offset + limit]
    width = len(str(offset + len(chosen)))
    out: list[str] = []
    size = 0
    for number, line in enumerate(chosen, offset + 1):
        row = f"{number:>{width}}\t{line}"
        size += len(row) + 1
        if out and size > _PAGE_CHARS:
            break
        out.append(row)
    end = offset + len(out)
    if end < len(lines):
        out.append(f"[lines {offset + 1}-{end} of {len(lines)}; continue with offset={end}]")
    return "\n".join(out) or ("(empty file)" if not lines else f"(past the end: {len(lines)} lines)")


def _did_you_mean(p: Path) -> str:
    """The nearest real sibling, or a file of the same name further down."""
    if p.parent.is_dir():
        close = difflib.get_close_matches(p.name, [c.name for c in p.parent.iterdir()], n=3, cutoff=0.6)
        if close:
            return ". Did you mean " + ", ".join(str(p.parent / c) for c in close) + "?"
    if shutil.which("rg"):
        from .search import find_files
        found = find_files(p.name, ".")[:3]
        if found:
            return ". A file of that name is at " + ", ".join(found)
    return ""


@tool("write", "Write a file, creating parent directories. For a change to an existing file prefer `edit`.",
      {"path": S, "content": S}, ["path", "content"], locks_path="path", mutates=True)
def _write(path: str, content: str) -> str:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return f"wrote {len(content.splitlines())} lines ({len(content)} chars) to {p}"


@tool("edit", "Replace an exact string in a file. `old` must appear once, unless replace_all is true. Do not "
      "include the line numbers `read` adds.",
      {"path": S, "old": S, "new": S, "replace_all": B}, ["path", "old", "new"],
      locks_path="path", mutates=True)
def _edit(path: str, old: str, new: str, replace_all: bool = False) -> str:
    p = Path(path).expanduser()
    text = p.read_text()
    if not old:
        raise ValueError("`old` is empty; use write to create a file")
    if old not in text:
        old = _same_but_for_trailing_space(text, old)
    n = text.count(old)
    if n > 1 and not replace_all:
        at = [str(i) for i, _ in enumerate(text.splitlines(), 1)
              if "\n".join(text.splitlines()[i - 1:]).startswith(old.strip("\n"))]
        raise ValueError(f"string appears {n} times{f' (lines {chr(44).join(at[:8])})' if at else ''}; add "
                         f"surrounding lines to make it unique, or pass replace_all")
    updated = text.replace(old, new)
    p.write_text(updated)
    return f"edited {p}{f' ({n} places)' if n > 1 else ''}\n{_diff(text, updated)}"


def _same_but_for_trailing_space(text: str, old: str) -> str:
    """The file's own spelling of `old` if only trailing whitespace differs and
    it matches once; otherwise an error showing the closest lines, which saves
    the re-read that a bare "not found" always led to."""
    lines, want = text.splitlines(), [w.rstrip() for w in old.strip("\n").splitlines()]
    starts = [i for i in range(len(lines) - len(want) + 1)
              if [line.rstrip() for line in lines[i:i + len(want)]] == want]
    if len(starts) == 1 and want:
        return "\n".join(lines[starts[0]:starts[0] + len(want)])
    raise ValueError(f"string not found.{_closest(lines, want)}")


def _closest(lines: list[str], want: list[str]) -> str:
    anchor = max(want, key=lambda w: len(w.strip()), default="").strip()
    near = difflib.get_close_matches(anchor, [line.strip() for line in lines], n=1, cutoff=0.6) if anchor else []
    if not near:
        return " Nothing in the file is close to it; read the file again."
    at = next(i for i, line in enumerate(lines) if line.strip() == near[0])
    first = max(0, at - 3)
    return " The closest lines are:\n" + "\n".join(
        f"{i}\t{line}" for i, line in enumerate(lines[first:at + 4], first + 1))


def _diff(before: str, after: str) -> str:
    """What the edit changed, so the model can check it without re-reading."""
    body = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=2))[2:]
    if len(body) > _DIFF_LINES:
        body = [*body[:_DIFF_LINES], f"... [{len(body) - _DIFF_LINES} more diff lines]"]
    return "\n".join(body)
