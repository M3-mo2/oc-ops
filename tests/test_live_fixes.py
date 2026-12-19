from __future__ import annotations

import json
import os
import time

from ocops.bridge import sync_once
from ocops.events import Event
from ocops.store import Store
from ocops.telegram.config import Settings
from ocops.telegram.render import render_log


def _run_dir(tmp_path, task_id, status):
    d = tmp_path / task_id
    d.mkdir(parents=True)
    old = time.time() - 3600
    (d / "meta.json").write_text(
        json.dumps({"id": task_id, "title": "t", "repo": "/tmp/x", "host": "h", "created_at": old})
    )
    (d / "status.json").write_text(json.dumps(status))
    (d / "events.jsonl").write_text("")
    return d


def test_running_task_with_live_pid_is_not_stuck(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    old = time.time() - 3600
    _run_dir(tmp_path, "t_live", {
        "status": "running", "pid": os.getpid(), "started_at": old, "last_event_at": old,
    })
    sync_once(store, tmp_path, "h")
    assert store.get_task("t_live").status == "running"


def test_running_task_with_dead_pid_is_stuck(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    old = time.time() - 3600
    _run_dir(tmp_path, "t_dead", {
        "status": "running", "pid": 999999, "started_at": old, "last_event_at": old,
    })
    sync_once(store, tmp_path, "h")
    assert store.get_task("t_dead").status == "stuck"
    store.close()


def test_render_log_stays_under_telegram_limit():
    events = [Event(kind="text", ts=i, text="x" * 300) for i in range(50)]
    out = render_log(events)
    assert len(out) < 4096
    assert "more events" in out


def test_settings_accepts_ocops_db(monkeypatch):
    monkeypatch.setenv("OCOPS_DB", "/tmp/custom.sqlite3")
    s = Settings(_env_file=None)
    assert s.db_path == "/tmp/custom.sqlite3"


def test_build_cmd_prefixes_bare_model(monkeypatch):
    from ocops.backend import TaskSpec
    from ocops.opencode_cli import build_cmd

    cmd = build_cmd(TaskSpec(prompt="p", repo="/tmp", model="deepseek-v4.1-flash"))
    assert cmd[cmd.index("--model") + 1] == "forge/deepseek-v4.1-flash"
    cmd2 = build_cmd(TaskSpec(prompt="p", repo="/tmp", model="other/m"))
    assert cmd2[cmd2.index("--model") + 1] == "other/m"
