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

## Run it
```bash
# 1. Python environment (Python 3.11+)
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'        # or: uv venv .venv && uv pip install -e '.[dev]'

# 2. Environment file (no secrets are committed)
mkdir -p ~/.ocops
cp deploy/env.example ~/.ocops/env
$EDITOR ~/.ocops/env                     # BOT_TOKEN, OWNER_ID, OCOPS_DB, OPENCODE_SERVER_PASSWORD, GITHUB_TOKEN
set -a; . ~/.ocops/env; set +a

# 3. Run a task (fake backend for a quick demo, omit --fake for opencode)
.venv/bin/ocops task run --fake --repo . --prompt "say OK" --title "demo"
.venv/bin/ocops task list
.venv/bin/ocops sync --once              # bridge scans ~/.ocops/tasks/* into SQLite

# 4. Start the Telegram bot (aiogram, long polling)
.venv/bin/python -m ocops.telegram

# 5. Optional: probe a running `opencode serve` HTTP API
.venv/bin/python -m ocops.opencode_http probe --url http://127.0.0.1:4096

# 6. Install as systemd user services (bridge + bot)
./deploy/install.sh
systemctl --user start ocops-bridge ocops-bot
systemctl --user status ocops-bridge ocops-bot
journalctl --user -u ocops-bridge -u ocops-bot -f
```

## How the bridge/bot talk
```
bridge (per host) watches ~/.ocops/tasks/<id>/ and writes SQLite tasks/events + spool JSONL
SQLite store is the shared snapshot of task status, session id, elapsed time and events
bot (Telegram, aiogram) reads the store + spool and renders one editable card per task
inline buttons call allow-listed actions (refresh/log/diff/stop/continue/pr/ci) on the backend
bridge notices state changes and updates the store, so the bot's next refresh shows them
```

## Conventions
- Python >= 3.11, ruff line length 110, pytest (`asyncio_mode = auto`).
- `src/core`-style discipline from bwbot: pure logic testable without opencode or Telegram; the bot takes a
  `Store` + `Backend` and is tested with `FakeBackend`.
- Commits authored `MoHaMeD <macrogemini27@gmail.com>`.
