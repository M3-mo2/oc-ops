# Code review — oc-ops (round 1)

## 1. Summary and conformance with `docs/SPEC.md`

The repository implements the milestones described in `docs/SPEC.md`:

- **M1 / T01**: `ocops.events` parses opencode NDJSON into canonical `Event` values; `ocops.opencode_cli`
  builds/launches `opencode run --format json`, captures stdout/stderr/status in a run directory, supports
  stop/timeout/process-group kill, and writes `meta.json`/`status.json`.
- **M2 / T02**: `ocops.store` persists tasks/events in SQLite; `ocops.bridge` scans run directories, ingests
  events with per-task byte offsets, maps statuses, and detects stuck tasks; `ocops.cli` provides
  `task run|list|show|stop` and `sync`; `ocops.github` queries PR/check status via `gh` or REST.
- **M3 / T03**: `ocops.telegram` implements the aiogram 3 bot with pure HTML renderers, inline keyboards,
  owner/throttle/error middlewares, callbacks, an FSM `/new` flow, a notifier with card debouncing and
  notification batching, scoped command menus, descriptions, and message reactions.
- **M4 / T04**: `ocops.opencode_http` is an optional OpenAPI-discovering client for `opencode serve` with a
  `probe` CLI; `deploy/` contains systemd user units, an env template, and an install script.
- Tests and lint are green, and no module outside `ocops.telegram` imports aiogram/Telegram.

**What matches SPEC well:** the non-goal of not forking opencode is respected; argv is built without a shell;
run directories and canonical event kinds match the documented contract; allow-listed Telegram actions exist;
`ocops/telegram` is isolated; ruff/pytest are green.

**Where the implementation diverges from SPEC / design:**

- SPEC says opencode 1.19.6 may buffer NDJSON until exit and that **live progress must not rely on tailing the
  file**, recommending `opencode serve` or process state. The bridge's stuck detection still relies solely on
  event/status timestamps, while `runjob` never refreshes status during a run; `opencode_http` is not wired
  into the live path at all.
- The documented run-dir layout includes `stdout.log`, but `runjob` redirects stdout straight into
  `events.jsonl` and never writes `stdout.log`; `last_event_at` is also never updated live.
- `/continue <id> <text>` creates a brand-new session instead of continuing the task's session, despite
  `opencode_cli` supporting `-s`/`-c`.
- `/diff` has no producer (`diff.patch`/`diff.txt`/`changes.diff` are never written, and opencode NDJSON does
  not normally contain git diffs); `/pr` and `/ci` require `task.branch`, but `/new` never sets a branch, so
  these buttons normally report "not found" for bot-created tasks.
- DESIGN-BOT asks for notifications on first edit / PR opened / CI result change; the sync loop only
  notifies on task status transitions, and CI is never polled in the background.
- `OCOPS_DB` shown in README/env.example is ignored by the bot's `Settings` (`db_path` only maps from
  `DB_PATH`), and `stuck_after_s`/`default_model` settings are unused. This can split the bot and bridge
  across two different SQLite databases.

## 2. Top 10 concrete issues

### 1. [HIGH] Every task running longer than 5 minutes is falsely marked stuck

- **Where:** `src/ocops/bridge.py:164-173`, `src/ocops/runjob.py:55-59`, `src/ocops/opencode_cli.py:378-381`
- **Why it fails in production:** SPEC notes that opencode 1.19.6 may flush no JSON lines until the run ends.
  `spawn_detached` sets `status.json.last_event_at` once at launch, `runjob` never updates it or writes a
  heartbeat, and `bridge` falls back to `status.json` mtime only when `last_event_at` is `None` (it is not).
  After `STUCK_AFTER_S=300`, any healthy long-running task is marked `stuck`; a real stuck task is therefore
  indistinguishable from a normal long run.
- **Concrete fix:** Have `runjob` update a heartbeat/status timestamp periodically while the child is alive,
  and have the bridge verify process liveness (for example `/proc/<pid>`, `os.kill(pid, 0)`, or process start
  time) before declaring stuck. Optionally integrate `OpenCodeHTTP.latest_progress` for live activity, as SPEC
  recommends.

### 2. [HIGH] Production runs two independent sync writers against the same run dirs/SQLite

- **Where:** `deploy/ocops-bridge.service:10`, `src/ocops/telegram/bot.py:1078-1091`, `src/ocops/live.py:95-101`,
  `src/ocops/bridge.py:126-145`
- **Why it fails in production:** `ocops-bridge.service` runs `ocops sync` (`sync_forever`), while the bot's
  non-fake startup also starts `sync_loop` calling `sync_once`. Both processes read/write the same
  `run_dir/offset` files and SQLite database concurrently. This causes duplicate event ingestion (if both
  read the same pre-offset bytes), duplicate `task.stuck` events, duplicate notifications, and SQLite lock or
  transaction conflicts. The documented architecture has the bridge as the store/spool writer and the bot as a
  reader.
- **Concrete fix:** Choose one writer. Either the bot only reads the store/spool written by the bridge, or the
  bot runs the sync loop only when no bridge is running. Add a cross-process lock (e.g. `flock` on a lock file)
  around sync and make offset updates atomic and tied to the inserted event batch.

### 3. [HIGH] One `sqlite3` connection is shared across threads/event loop without synchronization

- **Where:** `src/ocops/store.py:71-76`, `src/ocops/live.py:101`, `src/ocops/opencode_cli.py:186`
- **Why it fails in production:** `Store` opens a single connection with `check_same_thread=False` and no
  lock. `sync_loop` runs `sync_once` in `asyncio.to_thread` while bot handlers and the notifier call the same
  `Store` on the event-loop thread; `RunHandle._read` can also call `add_event` from its reader thread. SQLite
  connections are not safe for concurrent use this way, so interleaved `execute`/`commit` calls can raise
  `cannot start a transaction within a transaction`, `database is locked`, or silently mix transactions.
- **Concrete fix:** Use a per-thread/per-operation connection (or a single dedicated DB worker thread) and set
  `PRAGMA busy_timeout`; if keeping one connection, guard every method with a `threading.RLock` and ensure
  compound operations are transactional. Never share one connection between the loop and `to_thread` workers.

### 4. [HIGH] Bot ignores the documented `OCOPS_DB` setting and can use a different database than CLI/bridge

- **Where:** `src/ocops/telegram/config.py:12`, `deploy/env.example:5`, `src/ocops/cli.py:31`
- **Why it fails in production:** README and `deploy/env.example` instruct users to set `OCOPS_DB`, and the
  CLI/bridge read `OCOPS_DB`. Pydantic Settings field `db_path` maps to `DB_PATH`, not `OCOPS_DB`, so the bot
  silently falls back to `~/.ocops/ocops.sqlite3` (verified with `OCOPS_DB=/tmp/...`). If the user configured a
  custom DB path, the bot shows no tasks from the bridge and writes to a different database. Similarly,
  `Settings.stuck_after_s` and `Settings.default_model` are never used (bot hard-codes env/default model and
  bridge uses its own 300s constant).
- **Concrete fix:** Add a Pydantic validation alias/`AliasChoices("OCOPS_DB", "DB_PATH")` (or rename the field
  to `ocops_db`), and wire `stuck_after_s`/`default_model` into the bridge/backend or remove them. Add a
  config test that sets `OCOPS_DB` and asserts the resolved path.

### 5. [HIGH] Stop is unsafe and unreliable: stale PID reuse, false success, and stopped overwritten as failed

- **Where:** `src/ocops/live.py:59-74`, `src/ocops/cli.py:224-277`, `src/ocops/telegram/bot.py:773-810`,
  `src/ocops/runjob.py:57-59`, `src/ocops/bridge.py:73-77`
- **Why it fails in production:** `status.json` keeps `pid` after the task ends. `CliBackend.stop` and
  `task stop` do not check that the task is still running or that the PID still belongs to the task, so after
  Linux PID reuse they can signal an unrelated process (and a process group). `CliBackend.stop` returns `True`
  after sending SIGTERM without waiting for exit, and CLI stop silently swallows kill failures, so the bot
  marks a still-running task `stopped`. Meanwhile `runjob` waits for the killed child, sees a negative exit
  code, and writes `status.json` as `failed`; the bridge only protects existing terminal states when the new
  status is `pending`/`running` (`bridge.py:76`), so a `stopped` task can flip back to `failed`.
- **Concrete fix:** Record PID plus process start time (or a stop-request marker) and verify identity before
  signaling; only allow stopping `running`/`stuck` tasks. Signal the process group, wait, escalate to SIGKILL,
  and report success only after exit. Make `runjob` check a stop marker and preserve `stopped`, and make the
  bridge never overwrite store terminal states (`done`/`failed`/`stopped`) with a stale status file.

### 6. [HIGH] Logs, diffs, and notification batches exceed Telegram's 4096-character limit

- **Where:** `src/ocops/telegram/render.py:193-220`, `src/ocops/telegram/render.py:223-261`,
  `src/ocops/telegram/notifier.py:185-204`, `src/ocops/telegram/bot.py:145-181`
- **Why it fails in production:** `render_log` renders up to 50 events at 200 chars each (well over 4096),
  and `render_diff` embeds the entire diff. `_send_text`/`_edit_text` do no length check, and `Notifier`
  joins multiple notification blocks into one message. Telegram rejects messages over 4096 characters, so
  `/diff`, `Log`, and busy notification batches fail to send/edit (the edit error is only logged), leaving
  users with stale cards or "no output".
- **Concrete fix:** Bound rendered HTML to the Telegram limit (accounting for tags/entities), truncate with a
  clear marker, split long diffs/logs into multiple messages or send the full payload as a document; split
  notification batches so each message is under the limit.

### 7. [MED] `/continue` starts a brand-new session instead of continuing the task

- **Where:** `src/ocops/telegram/bot.py:425-467`, `src/ocops/live.py:51-57`, `src/ocops/backend.py:12-33`
- **Why it fails in production:** `cmd_continue` calls `_start_task` with a new `TaskSpec`, and neither
  `TaskSpec` nor `CliBackend.start`/`spawn_detached` carries `session_id`/`continue_session`; `Clibackend`
  always calls `spawn_detached(spec, run_dir)`, which calls `build_cmd(spec)` without session flags. The user's
  follow-up loses all prior conversation context and starts a fresh task, even though
  `opencode_cli.build_cmd` already supports `-s`/`-c`.
- **Concrete fix:** Extend `TaskSpec`/`Backend.start` (or add a backend `continue` method) with
  `session_id`/`continue_session`/`fork`, pass `task.session_id` from the bot/CLI, and thread it through
  `spawn_detached`/`runjob` into `build_cmd(spec, session_id=..., continue_session=True)`.

### 8. [MED] Repo picker embeds full paths in callback data, breaking the 64-byte Telegram limit

- **Where:** `src/ocops/telegram/keyboards.py:17-19`, `src/ocops/telegram/keyboards.py:85-94`
- **Why it fails in production:** `NewRepoCB(repo=repo).pack()` stores the entire repository path in
  `callback_data`. Telegram limits callback data to 64 bytes; realistic absolute repo paths plus the prefix and
  field name can exceed that, causing `sendMessage`/`editMessageText` to reject the `/new` repo picker or
  making the button unusable for long/Unicode paths.
- **Concrete fix:** Put a short opaque key in callback data (e.g., index or short hash) and resolve it
  server-side against the watched-repos list (or use a compact truncated/hashed repo id with a lookup table).

### 9. [MED] Bot restart replays "started"/"event" notifications for historical tasks

- **Where:** `src/ocops/live.py:98-118`
- **Why it fails in production:** On the first loop iteration `seen` is empty. For every task not in `seen`,
  if `age > 10s` it calls `on_change("started", t.id)` regardless of status (including already `done`,
  `failed`, `stuck` tasks), and if younger it calls `on_change("event", ...)`. With the production bot this
  sends a burst of "Task started" notifications/card updates for old tasks on every bot restart. The loop also
  only inspects `list_tasks(limit=50)`, so tasks outside the newest 50 never get transition notifications.
- **Concrete fix:** Initialize `seen` from the current store snapshot on startup without emitting callbacks;
  afterward emit only genuine transitions (and only `started` for tasks that were pending/absent and are now
  running). Prefer using the bridge's transition list/spool, or paginate/list all relevant active tasks.

### 10. [MED] Short 24-bit task IDs and `exist_ok=True` silently reuse run directories

- **Where:** `src/ocops/live.py:54`, `src/ocops/cli.py:42-43`, `src/ocops/opencode_cli.py:273`,
  `src/ocops/opencode_cli.py:361-362`
- **Why it fails in production:** Task IDs are `t_` + 3 bytes (`secrets.token_hex(3)`), so birthday collisions
  become likely as history grows (roughly 3% at 1,000 tasks, ~50% near 5,000). `spawn_detached` and `launch`
  create the run dir with `mkdir(exist_ok=True)`, so a collision silently reuses the existing task's
  `meta.json`/`status.json`/`prompt.txt` and appends to its `events.jsonl`, corrupting two tasks instead of
  failing (the CLI path uses `exist_ok=False`, but the bot/live path does not).
- **Concrete fix:** Use 128-bit IDs (`uuid4().hex` or `secrets.token_hex(8+)`) and create the run directory
  with `exist_ok=False`, retrying on collision/`FileExistsError`; never append into an existing run dir.

### Additional lower-priority observations

- **Notifier debounce starvation:** `Notifier._run` resets `_dirty[task] = now + debounce_s` on every card
  update (`notifier.py:103-115`). Continuously streaming tasks keep postponing the edit forever instead of
  limiting edits to one per 2 seconds; track first-dirty/last-sent instead.
- **Stored `task.stuck` kind is lost on read:** `Store.events` ignores the selected `kind` column and
  re-parses `payload` (`store.py:115-128`); bridge `task.stuck` payload lacks `type`, so `parse_event` returns
  `unknown` and log/card rendering loses the stuck event.
- **Unused/unproduced features:** `_load_diff` looks for files nothing writes (`bot.py:265-277`); `/pr` and
  `/ci` silently do nothing when `task.branch` is `None` (`bot.py:280-282`), which is always the case for
  `/new` tasks; `OpenCodeHTTP.discover` permanently caches `_discovered=False` after a temporary outage
  (`opencode_http.py:201-233`).
- **CLI empty prompt crash:** `args.title or prompt.strip().splitlines()[0]` raises `IndexError` for an empty
  or whitespace-only `--prompt` (`cli.py:107`).

## 3. Test coverage gaps

- **`live.py` / detached execution:** no tests for `spawn_detached`, `runjob` (status/session parsing,
  spawn failure, missing repo, heartbeat/stuck behavior), `CliBackend` start/stop/events/status, or
  `sync_loop` (including the first-pass historical-notification bug, status transitions, and exceptions).
- **Concurrency and locking:** no tests for concurrent store access from multiple threads/processes, two
  sync writers, or SQLite lock/transaction behavior.
- **Store:** no direct unit tests for `Store` (`upsert_task`, `set_status`, `add_event`, `events`,
  `last_event_id`, foreign-key cascade, WAL, payload re-parsing of task-level events).
- **Notifier:** no tests for debouncing, batching windows, worker lifecycle, card registration, reaction
  failures, message-length limits, or bot-absent behavior. `Notifier` is only checked for existence.
- **Bot handlers:** `test_bot_handlers.py` does not cover `cb_log`, `cb_diff`, `cb_pr`, `cb_ci`, `cb_page`,
  `cb_cont`, `cb_new_repo`, or the command handlers `cmd_task`, `cmd_stop`, `cmd_continue`, `cmd_diff`,
  `cmd_pr`, `cmd_ci`, `cmd_hosts`, `cmd_settings`, `cmd_cancel`; `Throttle`, `ErrorReporter`,
  `errors_handler`, and real aiogram dispatch/filter wiring are untested. Owner middleware is tested only with
  fake objects.
- **Rendering:** no tests for `render_notification`, `render_pr`, `render_ci`, multi-step token/cost
  accumulation, Telegram length limits, out-of-range/invalid page values, or keyboard pagination/confirm
  callbacks beyond the basic task card.
- **Events:** tests cover fixtures and garbage only; no coverage for tool.call vs tool.result transitions,
  reasoning/error shapes, non-object JSON, missing/float/bool timestamps, or unknown event types.
- **opencode_cli:** `spawn_detached`/`runjob` are untested; no tests for stop/exit status races, partial NDJSON
  lines, timeout+store interaction, duplicate run directories, or `launch` failure cleanup.
- **Bridge:** no tests for partial/partial-UTF8 lines at offset boundaries, duplicate ingestion/crash between
  insert and offset write, `stopped` being overwritten by `failed`, `task.stuck` round-tripping through
  `Store.events`, non-UTF8 files, multiple simultaneous tasks, or status preservation matrix.
- **GitHub:** no tests for REST auth/header/query details, non-200/401/404/rate-limit responses, malformed JSON,
  pagination, multiple PRs, branch names with slashes, HTTP exceptions, or neutral/cancelled/skipped buckets.
- **opencode_http:** no tests for discovery retry after transient failure, `/api/doc` API-base resolution,
  global permission filtering, malformed OpenAPI docs, non-JSON 200 responses, closed client reuse, or any
  integration with the bot/live progress path.
- **Config/deploy/e2e:** no test that env vars from `deploy/env.example` (especially `OCOPS_DB`, `OWNER_ID`)
  map into `Settings`; deploy units/install script are untested; `test_e2e.py` builds a synthetic run dir and
  does not exercise `CliBackend -> spawn_detached -> runjob -> bridge -> notifier/bot` end to end.

## 4. Verification output

Environment note: `.venv` existed with runtime dependencies but did not contain `ruff`/`pytest`; I installed
the declared dev extra into it with `uv pip install --python .venv/bin/python -e '.[dev]'` before running the
commands below. No source files were modified.

- `.venv/bin/ruff check src tests`
  - Exact result: `All checks passed!`
  - Counts: **0 errors, 0 warnings**, exit code 0.
- `.venv/bin/pytest -q`
  - Exact result tail: `57 passed in 7.23s`
  - Counts: **57 passed, 0 failed, 0 skipped, 0 errors**, exit code 0; 1 warning
    (`PytestDeprecationWarning`: `asyncio_default_fixture_loop_scope` unset from `pytest-asyncio`).
