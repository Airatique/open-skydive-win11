# open-skydive

A Mac app for computer use by voice. Local Parakeet speech recognition hears the task, a small agent loop plans it and takes steers, and Dexter-1 moves the mouse.

## Boundary with dexter

Dexter is the one pinned git submodule, at `dexter/`. `uv sync` installs `dexter-interfaces`, `dexter-client` and `dexter-adapter-mac` from it as editable path dependencies. The Dexter session, its input and its permissions live in dexter. Never copy them here. Import them. A change dexter needs goes to dexter first, then the pin moves here.

To bump the pin:

1. Run `git -C dexter fetch && git -C dexter checkout <commit>`.
2. Run `git add dexter` and commit the new gitlink.
3. Run `uv sync`, `uv run pytest` and `uv run lint-imports`.

## Boundary with steel-agent

steel-agent is private and is not part of this repo. Logic taken from it is copied into `src/open_skydive/agent/`, cut to the desktop parts the demo needs, and reviewed function by function. Its prompts, browser tools, planner, service protocols, tracing and pointer code stay out.

## Import rules

import-linter enforces these in `uv run lint-imports`: `open_skydive` never imports `steel_agent`, `steel_vla_client`, `steel_vla_protocol` or `agent_protocol`.

## Working here

- Use `uv` for everything and `click` for CLIs.
- Code style is in `CONTRIBUTING.md`.
- After every change, run `uv run pre-commit run --files <touched files>` and fix what it reports.
- AppKit calls run on the main thread.
- A live run posts real mouse and key events on this Mac. Never start one while other work is open on the screen it acts on.
- Task docs live in `docs/tasks/`.
