"""End-to-end smoke test: FakeBackend -> bridge.sync_once -> card render -> stop.

Skips cleanly when T01/T02/T03 are not present in the current branch so this
branch can stay green before the integration merge.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from ocops.backend import FakeBackend, TaskSpec
from ocops.store import Store

bridge = pytest.importorskip("ocops.bridge")

FIXTURE = Path(__file__).parent / "fixtures" / "ndjson_probe_1_19_6.jsonl"


def _make_run_dir(runs_dir: Path, task_id: str, spec: TaskSpec, host: str) -> tuple[Path, str]:
    run_dir = runs_dir / task_id
    run_dir.mkdir(parents=True, exist_ok=True)
    lines = [ln for ln in FIXTURE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    first = json.loads(lines[0])
    session_id = str(first.get("sessionID") or "ses_fake")
    now = time.time()

    prompt_path = run_dir / "prompt.txt"
    prompt_path.write_text(spec.prompt, encoding="utf-8")
    meta = {
        "id": task_id,
        "title": spec.title or task_id,
        "repo": spec.repo,
        "branch": spec.branch,
        "host": host,
        "model": spec.model,
        "prompt_path": str(prompt_path),
        "created_at": now,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    status = {
        "status": "running",
        "exit_code": None,
        "session_id": session_id,
        "pid": 424242,
        "started_at": now,
        "ended_at": None,
        "last_event_at": now,
    }
    (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    (run_dir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return run_dir, session_id


def test_fake_task_card_and_callback_stop(tmp_path):
    render = pytest.importorskip("ocops.telegram.render")

    store = Store(tmp_path / "ocops.sqlite3")
    backend = FakeBackend()
    host = "test-host"
    spec = TaskSpec(prompt="read README.md and say OK", repo=str(tmp_path / "repo"), title="T04 e2e demo")

    result = backend.start(spec)
    task_id = result.task_id
    runs_dir = tmp_path / "runs"
    _make_run_dir(runs_dir, task_id, spec, host)

    try:
        new_events = bridge.sync_once(store, runs_dir, host)
        assert new_events >= 3

        task = store.get_task(task_id)
        assert task is not None
        assert task.title == "T04 e2e demo"
        assert task.status == "running"

        events = [ev for _id, ev in store.events(task_id)]
        assert len(events) >= 3

        card = render.render_task_card(task, events)
        assert "T04 e2e demo" in str(card)

        # Simulate the inline-button stop callback (t:stop_ok:<id>).
        assert backend.stop(task_id) is True
        store.set_status(task_id, "stopped", ended_at=time.time())

        stopped = store.get_task(task_id)
        assert stopped is not None
        assert stopped.status == "stopped"
        assert backend.status(task_id) == "stopped"
    finally:
        store.close()
