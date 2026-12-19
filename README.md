# oc-ops — control room for opencode coding agents

A small Python project that puts **opencode** (the coding agent CLI) under remote control:

- **bridge** (per host): launches `opencode run --format json` tasks, records events/state in SQLite, detects stuck tasks.
- **bot** (aiogram): lists tasks, live status card with inline buttons, stop/continue/diff/PR/CI, notifications.
- **SDK**: `ocops.events`, `ocops.store`, `ocops.backend` (protocol + FakeBackend), `ocops.bridge`.

## Layout
```
src/ocops/events.py      raw NDJSON -> canonical Event
src/ocops/store.py       SQLite: tasks + events
src/ocops/backend.py     Backend protocol + FakeBackend
src/ocops/opencode_cli.py   (T01) spawn opencode run --format json
src/ocops/opencode_http.py  (T04) optional opencode serve client
src/ocops/bridge.py         (T02) per-host daemon: watch, poll, stuck detection, GitHub status
src/ocops/cli.py            (T02) `ocops task run ...`
src/ocops/telegram/         (T03) aiogram bot: bot.py, keyboards.py, render.py, notifier.py
```

## Conventions
- Python >= 3.11, ruff line length 110, pytest (`asyncio_mode = auto`).
- `src/core`-style discipline from bwbot: pure logic testable without opencode or Telegram; the bot takes a
  `Store` + `Backend` and is tested with `FakeBackend`.
- Commits authored `MoHaMeD <macrogemini27@gmail.com>`.
