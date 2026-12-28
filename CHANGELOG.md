# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [0.5.0] - 2026-12-28

### Added
- New terminal UI: one column, activity folded into single lines, sessions behind ctrl+b, and a side panel (ctrl+g) for context, files, the memory graph and git.
- Steering: type while the agent works and it reads the message at its next step.
- Dark and light themes that follow the OS by default (`/theme system`).
- Model picker with each lab's logo, prices and context sizes; `omega models check` compares the catalog with the providers' live listings.
- Every MCP server Claude Code has is available by default; sign in with `/mcp`.
- Sessions get names.

### Changed
- Engine rewrite: a prompt prefix that never changes, so caching holds; tools as small modules; subagents that always report back and can be resumed.
- Gemini 4 Neon is the default model on OpenRouter, and the catalog has the newest models per lab.
- The README now says plainly that file edits and shell commands run without asking.

### Fixed
- `/undo`, `/diff`, automatic checks and the review pass silently did nothing in a repo where `.omega/` is gitignored, which omega itself does when it first saves a project memory.
- Typing `/memory` and pressing enter opens the memory graph instead of completing to `/memory-gc`.

## [0.4.0] - 2026-09-11

### Added
- Multiline TUI composer (`TextArea`): line numbers after wrap, current-line highlight, Enter to send, Shift+Enter for newline, `@` file mentions. Starts one line tall and grows with content.
- Native macOS composer (`NSTextView`): real caret, click-to-place, drop/paste chips, `@` workspace mentions.
- `omega keys` and OS-keychain secret storage so API keys no longer live in `config.json`.
- Catalog aliases: spark, astra, sol, terra, luna, grok.

### Changed
- Top-level agent cap is 1000 rounds (subagents stay 12 / 6).
- Local `read` no longer taints the turn; only remote MCP content does.
- Transcript and status-bar formatting.

## [0.3.0] - 2026-09-03

The v2 rebuild: a from-scratch harness architecture, a Textual TUI, and the
project's rename from `rig` to `omega`.

### Added
- Harness v2: event pipeline, artifact offload, memory graph, `ask_user`, and a plain-text UI fallback (9e4b9f6)
- Textual TUI, built up over several passes: core UI (d84f86a), thinking state, onboarding wizard, honest tool-call lines, sidebar rework (cc805cd)
- Native Anthropic backend alongside OpenAI, with a model catalog and picker, plus onboarding (c5ca438)
- Connections manager: integration catalog and lazy MCP connect (823aeb7)
- Git tab: repository discovery and recent commits via `gitlog` (de6f9d2)
- Context engineering, reliability improvements, an eval harness with example tasks, and bundled skills (7764a4e)

### Changed
- Renamed the project from `rig` to `omega` (ae35441)
- Stricter typing, shared UI formatting helpers, stdin prompt support (639f00a)
- CLI now warns when a subcommand ignores trailing flags (29b3309)
- Point a new user at `omega setup` when no API key is configured (e17fd8f)

### Fixed
- Stopped conflating long-term memory with the conversation (848ae6f)

### Documentation
- README and packaging cleanup: real clone URL, MIT licence, packaging ignores (46c87d0, 802c0e7)
