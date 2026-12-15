"""grep, glob. Both are ripgrep."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import I, S, tool

# An explicit --glob overrides .gitignore in ripgrep, so these are named too.
_SKIP = [f"--glob=!**/{d}/**" for d in (".git", "node_modules", ".venv", "__pycache__", ".next")]
_TIMEOUT = 60
_MAX_FILES = 200


def _rg(args: list[str], cwd: str | None = None) -> tuple[str, str]:
    """(stdout, note). A slow or partly failing search still has results worth
    returning; the note says why they may be incomplete."""
    try:
        r = subprocess.run(["rg", "--color=never", *args], capture_output=True, text=True,
                           timeout=_TIMEOUT, cwd=cwd, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise RuntimeError("ripgrep (rg) is not installed; use bash with grep or find instead") from None
    except subprocess.TimeoutExpired as e:
        partial = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return partial, f"[stopped after {_TIMEOUT}s; narrow the path for complete results]"
    if r.returncode >= 2:
        reason = r.stderr.strip()[:300]
        if not r.stdout:
            raise RuntimeError(f"ripgrep failed: {reason}")
        return r.stdout, f"[some paths could not be searched: {reason}]"
    return r.stdout, ""


@tool("grep", "Search file contents by regex (ripgrep; respects .gitignore). Returns path:line:text. "
      "`context` adds that many lines around each match.",
      {"pattern": S, "path": S, "glob": S, "context": I}, ["pattern"])
def _grep(pattern: str, path: str = ".", glob: str = "", context: int = 0) -> str:
    args = ["--line-number", "--with-filename", "--no-heading", "--max-columns=400", "--max-columns-preview"]
    if glob:
        args += [f"--glob={glob}", *_SKIP]
    if context:
        args.append(f"--context={context}")
    found, note = _rg([*args, "-e", pattern, "--", str(Path(path).expanduser())])
    return "\n".join(filter(None, [found.strip() or "(no matches)", note]))


def find_files(pattern: str, path: str) -> list[str]:
    """Newest first. A pattern without a slash matches at any depth."""
    full = Path(pattern).expanduser()
    root = Path(path).expanduser()
    if full.is_absolute():
        fixed = next((i for i, part in enumerate(full.parts) if set(part) & set("*?[{")), len(full.parts) - 1)
        root, pattern = Path(*full.parts[:fixed]), str(Path(*full.parts[fixed:]))
    if not root.is_dir():
        raise FileNotFoundError(f"no directory {root}")
    found, _ = _rg(["--files", "--hidden", "--sortr=modified", f"--glob={pattern}", *_SKIP], cwd=str(root))
    return [str(root / line) for line in found.splitlines()]


@tool("glob", "Find files by name pattern, newest first. `*.py` matches at any depth; absolute patterns work.",
      {"pattern": S, "path": S}, ["pattern"])
def _glob(pattern: str, path: str = ".") -> str:
    hits = find_files(pattern, path)
    more = [f"[{len(hits) - _MAX_FILES} more; narrow the pattern]"] if len(hits) > _MAX_FILES else []
    return "\n".join([*hits[:_MAX_FILES], *more]) or "(no matches)"
