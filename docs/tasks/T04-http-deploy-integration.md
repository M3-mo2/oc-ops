# T04 — opencode `serve` client (optional live status), deploy units, end-to-end test

Owns: `src/ocops/opencode_http.py`, `deploy/*`, `tests/test_http.py`, `tests/test_e2e.py`, README "Run" section.
Do NOT edit `events.py`, `store.py`, `backend.py`, `telegram/*`, `bridge.py`, `cli.py`, `opencode_cli.py`.

## Requirements
1. `opencode_http.py`: an async `httpx` client for a running `opencode serve` (v1.19.x):
   - Discover the OpenAPI document from the server at startup (try `/doc`, `/openapi.json`, `/api/doc`; log which
     worked) and keep the discovered base; **probe first, never guess blindly** — write a small
     `python -m ocops.opencode_http probe --url http://127.0.0.1:4096 --password ...` helper that prints the paths
     found (sessions/messages/permissions/abort), so the schema is verified against the real server.
   - Basic auth (`username` default "opencode", password from `$OPENCODE_SERVER_PASSWORD` or arg).
   - Methods: `list_sessions()`, `get_messages(session_id)`, `abort(session_id)`, `permissions(session_id)` (if the
     paths exist; return [] otherwise), all defensive (timeouts 5 s, never raise into handlers; return None/[]).
   - `latest_progress(session_id) -> {"last_text","last_tool","last_ts"}` for live card updates.
2. `deploy/`: `ocops-bridge.service`, `ocops-bot.service` (systemd user units, `Restart=always`,
   `EnvironmentFile=%h/.ocops/env`), `deploy/env.example` (BOT_TOKEN, OWNER_ID, OCOPS_DB, OPENCODE_SERVER_PASSWORD,
   GITHUB_TOKEN), `deploy/install.sh` (copies units, daemon-reload --user, enable). No secrets in files.
3. `tests/test_http.py`: spin a tiny `http.server` in-process on 127.0.0.1 returning a fake `/doc` + a sessions
   list + messages; assert client parses and never raises on 500/timeout.
4. `tests/test_e2e.py`: with temp Store + FakeBackend + fake run dir: start fake task -> bridge.sync_once -> render
   the card (if telegram.render importable; use pytest.importorskip if T03 is not merged yet) -> callback stop ->
   status stopped. Must pass with only main's files plus yours (use `pytest.importorskip("ocops.bridge")` guards so
   your PR is green even if T01/T02/T03 are not merged yet; the final integration run happens after the merge).
5. README: a "Run it" section (venv, `pip install -e '.[dev]'`, env file, `ocops task run ...`, `python -m
   ocops.telegram`, systemd units), and a 5-line "How the bridge/bot talk" diagram in text.

## Finish
`ruff check` + `pytest -q` green; commit as `MoHaMeD <macrogemini27@gmail.com>`, branch `task/t04-http-deploy`,
draft PR, poll CI via GitHub API (`/home/zerops/.gh_token`) until green, put run id in PR body.
Final line: `=== TASK T04 END ===`.
