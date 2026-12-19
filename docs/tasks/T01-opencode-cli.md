# T01 — `opencode_cli.py`: run tasks through `opencode run --format json`

Owns: `src/ocops/opencode_cli.py`, `tests/test_opencode_cli.py`, `tests/fixtures/*` (add what you capture).
Do NOT edit `events.py`, `store.py`, `backend.py`, `telegram/` (other tasks own them).

## Requirements
1. `build_cmd(spec: TaskSpec, session_id: str | None = None, continue_session: bool = False) -> list[str]`:
   returns argv starting with the opencode binary (`$OCOPS_OPENCODE_BIN` or `opencode` on PATH):
   `run <prompt> --format json [--title T] [--model M]`; when continuing: `-s <id> -c` (and `--fork` when
   `spec.fork`), never interpolate untrusted text into a shell string (list argv only).
2. `class RunHandle`: `task_id, pid, proc, run_dir, jsonl_path, stderr_path, status_path`; `wait()`, `stop()`
   (SIGTERM then SIGKILL after 10 s, also kills children: start the child in its own process group).
3. `launch(spec, run_dir, *, store=None, on_event=None) -> RunHandle`: creates the run dir, writes `meta.json` and
   `status.json` per docs/ARCHITECTURE.md, spawns the process with stdout piped in a reader thread that writes
   `events.jsonl` line by line (flush each line) and calls `on_event(Event)` for each parsed line; stderr -> file;
   exit code -> `status.json` as `done` (0) / `failed` (non-zero).
4. `parse_transcript(path)` reads a finished `events.jsonl` -> list[Event] (uses `events.parse_line`).
5. Timeouts: `launch(..., timeout_s=...)` kills the process group and marks `stopped`.
6. Tests (pytest): use a **fake opencode script** (a tiny python file written to tmp_path that prints the fixture
   lines from `tests/fixtures/ndjson_probe_1_19_6.jsonl`, then sleeps/exits with a chosen code) via
   `OCOPS_OPENCODE_BIN`. Cover: argv building (incl. `-s/-c/--fork/--model/--title`), events.jsonl written with 3
   events, on_event called 3 times, exit 0 -> status done, exit 3 -> failed, timeout -> stopped, stop() kills the
   process group.
7. Keep `ruff check src tests` clean; add no dependency.

## Also capture a tool-event fixture (optional but valuable)
If you can run `/home/zerops/.opencode/bin/opencode run --format json ...` quickly, capture one transcript where the
agent uses a tool (e.g. "read README.md and say its first line") into `tests/fixtures/ndjson_tool_1_19_6.jsonl` and
make `events.parse_event` handle it (you may only ADD a test asserting the parse; put a TODO comment if a fix in
events.py is needed and tell the PR body). Do not block on this if the provider is slow.

## Finish
Run `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"` (or use the repo's existing venv), `ruff check`,
`pytest -q`. Commit as `MoHaMeD <macrogemini27@gmail.com>`, branch `task/t01-cli`, push, open a draft PR, poll CI via
GitHub API (token in `/home/zerops/.gh_token`, never print it) until green, put the run id in the PR body.
Final line: `=== TASK T01 END ===`.
