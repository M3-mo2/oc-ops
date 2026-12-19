# oc-ops — SPEC

Control room and **SDK** for opencode coding agents: see every task your agents run on your hosts, get notified on
Telegram, control them from inline buttons/commands.

## Non goals (for v0.1)
- No fork of opencode, no modified opencode source. We talk to it through its own contracts:
  `opencode run --format json` (NDJSON transcripts) and, optionally, `opencode serve` HTTP API.
- No arbitrary shell from Telegram. Only allow-listed operations: list/show/stop/continue/diff/pr/ci.

## Verified facts about opencode 1.19.6 (the version on the host 10.19.184.7)
- `opencode run "..." --format json [-m provider/model] [--title T] [-s ses_id] [--continue] [--fork]
  [--attach http://host:port] [--dir PATH] [--agent NAME]` prints **raw JSON events** (NDJSON), one per line.
- Observed event shapes (see `tests/fixtures/ndjson_probe_1_19_6.jsonl`):
  - `{"type":"step_start","timestamp":...,"sessionID":"ses_...","part":{"type":"step-start", ...}}`
  - `{"type":"text","timestamp":...,"sessionID":"...","part":{"type":"text","text":"OK",...}}`
  - `{"type":"step_finish","timestamp":...,"sessionID":"...","part":{"reason":"stop","tokens":{...},"cost":0}}`
  - The session id is `sessionID` on the top-level object (and inside `part`).
- In 1.19.6 the JSON lines may only be flushed when the run ends (a 6-minute probe wrote 0 bytes until the end) —
  so **live progress must not rely on tailing the file**: use `opencode serve` (sessions/messages) or the process
  state. The NDJSON file stays the canonical transcript/resume key.
- Other subcommands available: `serve`, `attach <url>`, `session`, `export <sessionID>`, `stats`, `github`, `acp`.
- `serve` listens on 127.0.0.1:4096 by default and takes a password (`--password` / `OPENCODE_SERVER_PASSWORD`).

## Architecture (see docs/ARCHITECTURE.md)
```
Host(s):  [opencode run]  ->  run dir (~/.ocops/tasks/<id>/{meta,status,events.jsonl})
                      \__ bridge daemon  -> SQLite store  -> spool JSONL (new events, status changes)
Telegram: bot (aiogram) <- spool (tail or ssh) + store snapshot -> cards, inline keyboards, notifications
```

## Milestones
- **M1**: event model + `opencode run --format json` runner + tests (T01)
- **M2**: store-backed bridge + CLI (`ocops task run/list/show/stop`) + GitHub CI status (T02)
- **M3**: Telegram bot — the showpiece (aiogram 3, inline keyboards, live cards, notifications) (T03)
- **M4**: optional `serve` client, deploy units (systemd), integration test + README (T04)

## Definition of done for M1–M4
`pytest` + `ruff` green in CI, a demo script runs a FakeBackend task through store → bridge → bot renderer,
README documents install/run, and nothing in `src/ocops` imports Telegram except `ocops/telegram`.
