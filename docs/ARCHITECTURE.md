# Architecture

## Modules and owners
| Module | Owner task | Responsibility |
|---|---|---|
| `ocops/events.py` | scaffold (done) | `parse_line`/`parse_event`: raw NDJSON dict -> `Event(kind, ts, session_id, text, tool, args, tokens, cost, raw)` |
| `ocops/store.py` | scaffold (done) | SQLite: `tasks`, `events` tables, `Store` API |
| `ocops/backend.py` | scaffold (done) | `TaskSpec`, `StartResult`, `Backend` Protocol, `FakeBackend` |
| `ocops/opencode_cli.py` | T01 | build argv, spawn `opencode run --format json`, capture stdout NDJSON + stderr + exit code into a run dir, expose `RunHandle` |
| `ocops/bridge.py` | T02 | per-host sync loop: scan run dirs, insert events, state machine, stuck detection, GitHub PR/CI probe |
| `ocops/github.py` | T02 | `gh` or REST status for a task's PR (checks conclusions) |
| `ocops/cli.py` | T02 | `ocops task run|list|show|stop|sync` ; `ocops events <id>` |
| `ocops/telegram/*` | T03 | aiogram 3 bot: cards, keyboards, notifications, commands, FSM |
| `ocops/opencode_http.py` | T04 | optional `opencode serve` HTTP client (OpenAPI from the running server) |
| `deploy/` | T04 | systemd units for bridge + bot, `.env.example` |

## Contracts (do not change without updating SPEC)
- `Event.kind` values: `step.start`, `step.finish`, `text`, `tool.call`, `tool.result`, `reasoning`, `error`,
  `unknown` (+ task-level kinds produced by the bridge: `task.started`, `task.done`, `task.failed`, `task.stuck`).
- Task statuses: `pending | running | done | failed | stopped | stuck`.
- Run dir layout `~/.ocops/tasks/<task_id>/`:
  - `meta.json`: `{"id","title","repo","branch","host","model","prompt_path","created_at"}`
  - `events.jsonl`: raw NDJSON lines as emitted by opencode
  - `stderr.log`, `stdout.log`: raw streams
  - `status.json`: `{"status","exit_code","session_id","pid","started_at","ended_at","last_event_at"}`
- Bot commands: `/tasks`, `/task <id>`, `/stop <id>`, `/continue <id> <text>`, `/diff <id>`, `/pr <id>`,
  `/ci <id>`, `/new`, `/hosts`, `/settings`, `/help`, `/cancel`.
- Callback data factory: `TaskCB(action, id)` with actions: `refresh, log, diff, stop, cont, pr, ci, page`.
