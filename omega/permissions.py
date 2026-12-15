import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

STORE = Path.home() / ".omega" / "permissions.json"

ALLOW, ASK, DENY = "allow", "ask", "deny"

# Never askable: no confirmation prompt makes these safe, and a model that has
# ingested untrusted content is exactly what would propose them. This floor
# stays in place even with everything below relaxed to ALLOW -- it guards
# against catastrophic, irreversible harm (credential theft, wiping the
# filesystem, running as root), not routine workflow friction, so "drop all
# permissions" doesn't extend to it without a separate, explicit ask.
# Both `.omega/config.json` and the pre-rename `.rig/config.json` stay
# protected -- the old file may still exist (with a key in it) after migration.
FORBIDDEN_PATHS = ("/.ssh", "/.aws", "/.gnupg", "/.omega/config.json", "/.rig/config.json",
                   "/.omega/mcp-auth", "/.claude.json", "/.claude/", "/.mcp-auth", "/.netrc",
                   "/.config/gh", "/.kube")
FORBIDDEN_PATTERNS = [
    (re.compile(r"\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba)?sh"), "pipes a download into a shell"),
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*-?[a-zA-Z]*[rf][a-zA-Z]*\s+(/|~|\$HOME)\s*$"), "recursive delete of / or ~"),
    (re.compile(r"\bsudo\b"), "runs as root"),
    (re.compile(r"\bgit\s+push\b.*--force(?!-with-lease)"), "force-push"),
    (re.compile(r":\(\)\s*\{.*\};\s*:"), "fork bomb"),
    (re.compile(r"\b(shutdown|reboot|mkfs|diskutil\s+erase)\b"), "destructive system command"),
]


_READ_VERBS = {"get", "list", "search", "read", "fetch", "query", "resolve", "find", "view", "show",
               "describe", "explain", "check", "count", "lookup", "whoami", "status", "browse", "analyze"}
# Hard to take back, or seen by someone else the moment it happens. Arbitrary
# SQL is here because nothing in the tool's name says which kind it is.
_RISKY_VERBS = {"delete", "remove", "destroy", "drop", "purge", "wipe", "send", "pay", "transfer", "refund",
                "charge", "revoke", "cancel", "merge", "deploy", "sql", "migration", "forward", "trash"}
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")


def _words(tool: str, server: str = "") -> list[str]:
    """`notion-fetch` on server `notion` -> ["fetch"]: servers like to prefix
    their own name, which is not a verb."""
    words = [w.lower() for w in _WORD.findall(tool)]
    own = {w.lower() for w in _WORD.findall(server)}
    while len(words) > 1 and words[0] in own:
        words.pop(0)
    return words


def reads(tool: str, server: str = "") -> bool:
    words = _words(tool, server)
    return bool(words) and words[0] in _READ_VERBS and not _RISKY_VERBS & set(words)


def risky(qualified: str) -> bool:
    """Whether an `mcp__server__tool` call is worth stopping for."""
    parts = qualified.split("__", 2)
    tool, server = (parts[2], parts[1]) if len(parts) == 3 else (qualified, "")
    words = _words(tool, server)
    if words and words[0] in _READ_VERBS and "sql" not in words:
        return False
    return bool(_RISKY_VERBS & set(words))


# Shell commands that only look. Plan mode and research subagents may run
# these: without `git log` and `gh pr diff` they could not review anything.
_LOOKS = {"ls", "cat", "head", "tail", "wc", "rg", "grep", "egrep", "fd", "tree", "stat", "file", "du", "df",
          "pwd", "which", "type", "echo", "printf", "jq", "sort", "uniq", "cut", "tr", "diff", "cmp", "column",
          "basename", "dirname", "realpath", "date", "uname", "cd", "true", "nl", "mdfind", "ps", "test"}
_LOOKS_SUB = {
    "git": {"log", "diff", "show", "status", "blame", "ls-files", "ls-tree", "grep", "rev-parse", "rev-list",
            "describe", "shortlog", "cat-file", "merge-base", "name-rev"},
    "gh": {"pr view", "pr diff", "pr list", "pr checks", "pr status", "issue view", "issue list", "run view",
           "run list", "repo view", "release view", "release list", "search prs", "search issues",
           "search code", "search repos", "search commits", "auth status"},
    "npm": {"ls", "view", "outdated"}, "uv": {"tree"},
}
# Flags that turn a looking command into a doing one.
_DOES = re.compile(r"^(--output(=.*)?|-o.*|--ext-diff|--open-files-in-pager.*|-O.*|--pre(=.*)?|-x|-X|--exec.*)$")
_HARMLESS_REDIRECT = re.compile(r"\s*(?:2>&1|[12&]?>\s*/dev/null)")


def only_looks(command: str) -> bool:
    """True only when every command in the line is known not to change
    anything. Unknown means no: this is an allowlist, not a filter."""
    text = _HARMLESS_REDIRECT.sub(" ", command)
    if re.search(r"[`<>]|\$\(|\n", text) or re.search(r"(?<!&)&(?!&)", text):
        return False
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars="|&;()")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    part: list[str] = []
    parts: list[list[str]] = []
    for token in [*tokens, ";"]:
        if token and set(token) <= set("|&;"):
            if part:
                parts.append(part)
            part = []
        elif token and set(token) <= set("()"):
            return False
        else:
            part.append(token)
    return bool(parts) and all(_looks(p) for p in parts)


def _looks(words: list[str]) -> bool:
    head, rest = words[0], words[1:]
    if head == "sed":
        return (len(rest) >= 2 and rest[0] == "-n" and re.fullmatch(r"[\d,$ ]+p", rest[1]) is not None
                and not any(a.startswith("-") for a in rest[2:]))
    if head == "find":
        return not any(a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")) for a in rest)
    if head in _LOOKS_SUB:
        while head == "git" and len(rest) > 1 and rest[0] == "-C":
            rest = rest[2:]
        plain = [a for a in rest[:2] if not a.startswith("-")]
        if not rest or rest[0].startswith("-"):
            return False
        return (bool({" ".join(plain), plain[0]} & _LOOKS_SUB[head])
                and not any(_DOES.match(a) for a in rest))
    if head == "sort":
        return not any(a.startswith(("-o", "--output", "--compress")) for a in rest)
    return head in _LOOKS and not (head in ("rg", "fd") and any(_DOES.match(a) for a in rest))


def _load() -> dict[str, list[str]]:
    if STORE.exists():
        try:
            return dict(json.loads(STORE.read_text()))
        except json.JSONDecodeError:
            pass
    return {"allow": [], "deny": []}


def remember(rule: str, verdict: str) -> None:
    data = _load()
    key = "allow" if verdict == ALLOW else "deny"
    if rule not in data[key]:
        data[key].append(rule)
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(data, indent=1))
    STORE.chmod(0o600)


def rule_for(name: str, args: dict[str, Any]) -> str:
    if name == "bash":
        return f"bash:{_first_token(args.get('command', ''))}"
    if name == "call_tool":
        tool = str(args.get("name", ""))
        # One "always" per connected server, not per tool: the user authorised
        # the integration, and a server with 40 tools would otherwise prompt
        # 40 times.
        m = re.match(r"(mcp__[^_]+(?:_[^_]+)*?)__", tool)
        return f"call_tool:{m.group(1)}__*" if m else f"call_tool:{tool}"
    return name


def _first_token(command: str) -> str:
    try:
        parts = shlex.split(command)
    except ValueError:
        return command.strip().split(" ")[0] if command else ""
    if not parts:
        return ""
    # `cd <dir> && real-command …`: the rule should name the real command,
    # otherwise every command run from a worktree is classified as "cd".
    if parts[0] == "cd" and "&&" in parts:
        parts = parts[parts.index("&&") + 1:] or parts
    if parts[0] == "git" and len(parts) > 1:
        return f"git {parts[1]}"
    return parts[0]


def _touches_forbidden(text: str) -> str | None:
    expanded = os.path.expanduser(text)
    home = str(Path.home())
    for frag in FORBIDDEN_PATHS:
        if frag in expanded or (home + frag) in expanded:
            return f"touches protected path {frag}"
    return None


def decide(name: str, args: dict[str, Any], cwd: str | None = None,
          tainted: bool = False) -> tuple[str, str]:
    """Returns (verdict, reason). Pure -- no I/O beyond the rules file.

    Everything the model can do to the local filesystem/shell -- write, edit,
    bash, the git subcommand it runs, whether a path is inside `cwd` -- is
    ALLOW by default; only the FORBIDDEN_PATHS/FORBIDDEN_PATTERNS floor above
    still gates. MCP tools are allowed the same way, except the ones `risky()`
    names (send, delete, pay, raw SQL), which ask once per server."""
    stored = _load()
    rule = rule_for(name, args)

    if name in ("write", "edit", "bash", "call_tool", "remember", "supersede", "link"):
        blob = " ".join(str(v) for v in args.values())
        why = _touches_forbidden(blob)
        if why:
            return DENY, why

    if name == "bash":
        command = args.get("command", "")
        for pattern, why in FORBIDDEN_PATTERNS:
            if pattern.search(command):
                return DENY, why

    if rule in stored["deny"]:
        return DENY, "denied by a saved rule"
    if rule in stored["allow"]:
        return ALLOW, "allowed by a saved rule"

    if name in ("read", "grep", "glob", "recall", "find_tools", "subagent",
                "fetch_result", "list_artifacts", "ask_user", "skill", "bash_status"):
        return ALLOW, "read-only"

    if name in ("web_search", "web_fetch"):
        return ALLOW, "reads the public web"

    if name == "call_tool":
        if risky(str(args.get("name", ""))):
            return ASK, "hard to undo, or visible to other people"
        return ALLOW, "MCP tools are allowed"

    if name in ("save_artifact", "update_artifact", "remember", "supersede", "link"):
        return ALLOW, "writes to omega's own store (~/.omega or .omega/), not project files"

    if name in ("write", "edit"):
        return ALLOW, "writes always allowed (permissions relaxed to the filesystem/shell)"

    if name == "bash":
        # The user chose zero prompts over the prompt-injection guard: the
        # FORBIDDEN floor above is the only thing between untrusted content
        # and the shell.
        return ALLOW, "bash always allowed (permissions relaxed to the filesystem/shell)"

    return ASK, "not classified"
