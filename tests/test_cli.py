from __future__ import annotations

import json
import signal

from ocops import cli


def test_cli_fake_run_creates_dirs_and_lists(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("OCOPS_TASKS_DIR", raising=False)
    monkeypatch.delenv("OCOPS_DB", raising=False)
    db = tmp_path / "db.sqlite3"
    repo = tmp_path / "repo"
    repo.mkdir()

    rc = cli.main(
        ["--db", str(db), "task", "run", "--repo", str(repo), "--prompt", "say hi", "--fake"]
    )
    out = capsys.readouterr().out.strip()
    assert rc == 0
    task_id = out.splitlines()[-1]
    assert task_id.startswith("t_")
    assert len(task_id) == 8

    run_dir = home / ".ocops" / "tasks" / task_id
    assert run_dir.is_dir()
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["id"] == task_id
    assert meta["repo"] == str(repo)
    status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "done"
    assert status["exit_code"] == 0
    assert (run_dir / "events.jsonl").is_file()
    assert len((run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()) == 4

    rc = cli.main(["--db", str(db), "task", "list"])
    listed = capsys.readouterr().out
    assert rc == 0
    assert task_id in listed
    assert "done" in listed

    rc = cli.main(["--db", str(db), "task", "show", task_id, "--events", "2"])
    shown = capsys.readouterr().out
    assert rc == 0
    assert task_id in shown
    assert "status: done" in shown


def test_cli_uses_env_db_and_tasks_dir(tmp_path, monkeypatch, capsys):
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("OCOPS_TASKS_DIR", str(tasks_dir))
    db = tmp_path / "env.sqlite3"
    monkeypatch.setenv("OCOPS_DB", str(db))
    repo = tmp_path / "repo"
    repo.mkdir()

    rc = cli.main(["task", "run", "--repo", str(repo), "--prompt", "hello", "--fake"])
    task_id = capsys.readouterr().out.strip().splitlines()[-1]
    assert rc == 0
    assert (tasks_dir / task_id / "meta.json").is_file()

    rc = cli.main(["sync", "--once"])
    assert rc == 0
    assert capsys.readouterr().out.strip().isdigit()


def test_cli_task_stop_sends_sigterm_to_process_group(tmp_path, monkeypatch, capsys):
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("OCOPS_TASKS_DIR", str(tasks_dir))
    db = tmp_path / "db.sqlite3"
    run_dir = tasks_dir / "t_stop01"
    run_dir.mkdir(parents=True)
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": "t_stop01",
                "title": "stop me",
                "repo": "/repo",
                "branch": None,
                "host": "h",
                "model": None,
                "prompt_path": str(run_dir / "prompt.txt"),
                "created_at": 1700000000.0,
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "status.json").write_text(
        json.dumps(
            {
                "status": "running",
                "exit_code": None,
                "session_id": None,
                "pid": 424242,
                "started_at": 1700000000.0,
                "ended_at": None,
                "last_event_at": None,
            }
        ),
        encoding="utf-8",
    )

    assert cli.main(["--db", str(db), "sync", "--once"]) == 0
    capsys.readouterr()

    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(cli.os, "killpg", lambda pid, sig: calls.append((pid, sig)))

    rc = cli.main(["--db", str(db), "task", "stop", "t_stop01"])
    assert rc == 0
    assert calls == [(424242, signal.SIGTERM)]
    assert "t_stop01" in capsys.readouterr().out

    from ocops.store import Store

    store = Store(db)
    try:
        task = store.get_task("t_stop01")
        assert task is not None and task.status == "stopped"
    finally:
        store.close()
    status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "stopped"


def test_cli_task_stop_missing_task(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OCOPS_DB", str(tmp_path / "db.sqlite3"))
    rc = cli.main(["task", "stop", "t_missing"])
    assert rc == 1
    assert "not found" in capsys.readouterr().err
