# T02 — bridge daemon + CLI + GitHub status

Owns: `src/ocops/bridge.py`, `src/ocops/cli.py`, `src/ocops/github.py`, `tests/test_bridge.py`,
`tests/test_cli.py`, `tests/test_github.py`.
Do NOT edit `events.py`, `store.py`, `backend.py`, `telegram/`, `opencode_cli.py` (other tasks own them; assume its
public API from docs/tasks/T01-opencode-cli.md — import lazily inside functions so your tests can use a fake).

## Requirements
1. `bridge.sync_once(store: Store, runs_dir: Path, host: str) -> int`: for every `runs_dir/*/` with `meta.json`:
   upsert a task row, read `status.json`, append new lines of `events.jsonl` to `store.add_event` (track a byte
   offset per task in a small sidecar `offset` or compare `store.last_event_id` by counting lines), map process
   exit to `done`/`failed`; returns number of new events.
2. **Stuck detection**: a `running` task whose `last_event_at` (or status.json mtime) is older than
   `STUCK_AFTER_S = 300` becomes `stuck` (store event kind `task.stuck` is not in events.py: insert a synthetic
   `Event(kind="task.stuck", ts=now_ms, text="no activity for 5m")` via `store.add_event`), and returns to `running`
   when a new event arrives.
3. `bridge.sync_forever(store, runs_dir, host, interval=2.0, on_change=None)` loop; `on_change(kind, task_id)`
   callback for `started|event|done|failed|stuck` (the bot/notifier uses it; tests check the calls).
4. `github.py`: `pr_status(repo: str, branch: str) -> dict | None` and `ci_summary(repo, branch)` using `gh` CLI if
   present (json output) else GitHub REST with `$GITHUB_TOKEN`; returns `{"pr": n, "url": ..., "state": ...,
   "checks": {"success": n, "failure": n, "pending": n}}`; never raises (None on unknown), timeout 10 s.
5. `cli.py` (argparse, entry `ocops`): 
   - `ocops task run --repo PATH --prompt TEXT [--title T] [--model M] [--branch B]` -> creates a run dir under
     `~/.ocops/tasks/<id>/` (id = `t_` + 6 hex), writes meta/status, starts `opencode_cli.launch` (import lazily),
     prints the task id. `--fake` uses FakeBackend and writes the same run dir shape (for demos/tests).
   - `ocops task list [--status S]`, `ocops task show <id> [--events N]`, `ocops task stop <id>` (SIGTERM process
     group from status.json pid), `ocops sync [--once]`, `ocops serve` is NOT here.
   - `--db` / `$OCOPS_DB` default `~/.ocops/ocops.sqlite3`.
6. Tests with tmp_path: fake run dir with 2 NDJSON lines + status.json -> sync_once inserts task + events; a
   running task with an old mtime becomes stuck and recovers; cli `--fake` run creates dirs and lists it.

## Auth / safety
Never print tokens; no shell=True; argv lists only.

## Finish
`ruff check` + `pytest -q` green locally; commit as `MoHaMeD <macrogemini27@gmail.com>`, branch `task/t02-bridge`,
draft PR, poll CI via GitHub API (`/home/zerops/.gh_token`) until green, put run id in PR body.
Final line: `=== TASK T02 END ===`.
