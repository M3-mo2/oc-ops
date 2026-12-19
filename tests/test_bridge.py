from __future__ import annotations

import json
import os
import time
from pathlib import Path

from ocops import bridge
from ocops.store import Store

LINE_TEXT = json.dumps(
    {
        "type": "text",
        "timestamp": 1700000000000,
        "sessionID": "ses_test",
        "part": {"type": "text", "text": "hello"},
    }
)
LINE_STEP = json.dumps(
    {
        "type": "step_start",
        "timestamp": 1700000001000,
        "sessionID": "ses_test",
        "part": {"type": "step-start"},
    }
)


def make_run(
    runs_dir: Path,
    task_id: str,
    *,
    lines: list[str] | None = None,
    status: str = "running",
    exit_code: int | None = None,
    last_event_at: float | None = None,
    mtime: float | None = None,
) -> Path:
    run_dir = runs_dir / task_id
    run_dir.mkdir(parents=True)
    meta = {
        "id": task_id,
        "title": f"task {task_id}",
        "repo": "/tmp/repo",
        "branch": "main",
        "host": "test-host",
        "model": None,
        "prompt_path": str(run_dir / "prompt.txt"),
        "created_at": time.time(),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    status_data = {
        "status": status,
        "exit_code": exit_code,
        "session_id": "ses_test",
        "pid": None,
        "started_at": time.time(),
        "ended_at": None,
        "last_event_at": last_event_at,
    }
    status_path = run_dir / "status.json"
    status_path.write_text(json.dumps(status_data), encoding="utf-8")
    if lines is not None:
        (run_dir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime is not None:
        os.utime(status_path, (mtime, mtime))
    return run_dir


def test_sync_once_inserts_task_and_events(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    make_run(runs_dir, "t_abc123", lines=[LINE_STEP, LINE_TEXT])

    n = bridge.sync_once(store, runs_dir, "test-host")

    assert n == 2
    task = store.get_task("t_abc123")
    assert task is not None
    assert task.title == "task t_abc123"
    assert task.repo == "/tmp/repo"
    assert task.run_dir == str(runs_dir / "t_abc123")
    events = store.events("t_abc123")
    assert len(events) == 2
    assert [ev.kind for _, ev in events] == ["step.start", "text"]

    assert bridge.sync_once(store, runs_dir, "test-host") == 0
    assert len(store.events("t_abc123")) == 2
    store.close()


def test_sync_once_picks_up_appended_events(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    run_dir = make_run(runs_dir, "t_abc123", lines=[LINE_TEXT])
    assert bridge.sync_once(store, runs_dir, "test-host") == 1

    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(LINE_STEP + "\n")
    assert bridge.sync_once(store, runs_dir, "test-host") == 1
    assert len(store.events("t_abc123")) == 2
    store.close()


def test_sync_once_maps_exit_code_to_done_and_failed(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    make_run(runs_dir, "t_done01", status="running", exit_code=0)
    make_run(runs_dir, "t_fail01", status="running", exit_code=3)

    bridge.sync_once(store, runs_dir, "test-host")

    done = store.get_task("t_done01")
    failed = store.get_task("t_fail01")
    assert done is not None and done.status == "done"
    assert failed is not None and failed.status == "failed"
    assert failed.exit_code == 3
    store.close()


def test_stuck_detection_and_recovery(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    old = time.time() - bridge.STUCK_AFTER_S - 60
    run_dir = make_run(runs_dir, "t_stuck1", status="running", mtime=old)

    added = bridge.sync_once(store, runs_dir, "test-host")
    assert added == 1
    task = store.get_task("t_stuck1")
    assert task is not None and task.status == "stuck"
    rows = store.db.execute(
        "SELECT kind, payload FROM events WHERE task_id=? ORDER BY id", ("t_stuck1",)
    ).fetchall()
    assert [r["kind"] for r in rows] == ["task.stuck"]
    assert json.loads(rows[0]["payload"])["text"] == "no activity for 5m"

    assert bridge.sync_once(store, runs_dir, "test-host") == 0
    assert store.get_task("t_stuck1").status == "stuck"

    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(LINE_TEXT + "\n")
    added = bridge.sync_once(store, runs_dir, "test-host")
    assert added == 1
    task = store.get_task("t_stuck1")
    assert task is not None and task.status == "running"
    store.close()


def test_stuck_uses_status_last_event_at(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    old = time.time() - bridge.STUCK_AFTER_S - 10
    make_run(runs_dir, "t_stuck2", status="running", last_event_at=old, mtime=time.time())

    bridge.sync_once(store, runs_dir, "test-host")
    task = store.get_task("t_stuck2")
    assert task is not None and task.status == "stuck"
    store.close()


def test_sync_forever_callbacks(tmp_path, monkeypatch):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    make_run(runs_dir, "t_run001", lines=[LINE_TEXT])
    make_run(runs_dir, "t_done01", status="done", exit_code=0, lines=[LINE_TEXT])

    calls: list[tuple[str, str]] = []

    def fake_sleep(_interval: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(bridge.time, "sleep", fake_sleep)
    bridge.sync_forever(store, runs_dir, "test-host", interval=0.01, on_change=lambda k, i: calls.append((k, i)))

    assert ("started", "t_run001") in calls
    assert ("event", "t_run001") in calls
    assert ("done", "t_done01") in calls
    store.close()


def test_sync_forever_stuck_callback(tmp_path, monkeypatch):
    store = Store(tmp_path / "db.sqlite3")
    runs_dir = tmp_path / "runs"
    old = time.time() - bridge.STUCK_AFTER_S - 60
    make_run(runs_dir, "t_stuck3", status="running", mtime=old)
    calls: list[tuple[str, str]] = []

    def fake_sleep(_interval: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(bridge.time, "sleep", fake_sleep)
    bridge.sync_forever(store, runs_dir, "test-host", interval=0.01, on_change=lambda k, i: calls.append((k, i)))

    assert ("stuck", "t_stuck3") in calls
    store.close()
