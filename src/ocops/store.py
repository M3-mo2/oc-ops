"""SQLite state shared by the bridge daemon, the CLI and the Telegram bot."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .events import Event

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    repo        TEXT,
    branch      TEXT,
    host        TEXT,
    model       TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending|running|done|failed|stopped|stuck
    session_id  TEXT,
    pid         INTEGER,
    run_dir     TEXT,
    exit_code   INTEGER,
    created_at  REAL NOT NULL,
    started_at  REAL,
    ended_at    REAL,
    last_event_at REAL
);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    ts        INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    payload   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);
"""


@dataclass
class TaskRow:
    id: str
    title: str
    repo: str | None
    branch: str | None
    host: str | None
    model: str | None
    status: str
    session_id: str | None
    pid: int | None
    run_dir: str | None
    exit_code: int | None
    created_at: float
    started_at: float | None
    ended_at: float | None
    last_event_at: float | None

    @property
    def elapsed(self) -> float:
        if not self.started_at:
            return 0.0
        return (self.ended_at or time.time()) - self.started_at


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---- tasks
    def upsert_task(self, **fields: Any) -> None:
        cols = list(fields.keys())
        marks = ",".join("?" for _ in cols)
        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "id")
        sql = f"INSERT INTO tasks ({','.join(cols)}) VALUES ({marks}) ON CONFLICT(id) DO UPDATE SET {updates}"
        self.db.execute(sql, [fields[c] for c in cols])
        self.db.commit()

    def get_task(self, task_id: str) -> TaskRow | None:
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return TaskRow(**dict(row)) if row else None

    def list_tasks(self, status: str | None = None, limit: int = 30) -> list[TaskRow]:
        if status:
            rows = self.db.execute("SELECT * FROM tasks WHERE status=? ORDER BY created_at DESC LIMIT ?",
                                   (status, limit)).fetchall()
        else:
            rows = self.db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [TaskRow(**dict(r)) for r in rows]

    def set_status(self, task_id: str, status: str, **extra: Any) -> None:
        sets = ["status=?"] + [f"{k}=?" for k in extra]
        self.db.execute(f"UPDATE tasks SET {','.join(sets)} WHERE id=?",
                        [status, *extra.values(), task_id])
        self.db.commit()

    # ---- events
    def add_event(self, task_id: str, ev: Event, now: float | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO events (task_id, ts, kind, payload) VALUES (?,?,?,?)",
            (task_id, ev.ts, ev.kind, json.dumps(ev.raw, ensure_ascii=False)),
        )
        self.db.execute("UPDATE tasks SET last_event_at=? WHERE id=?", (now or time.time(), task_id))
        self.db.commit()
        return int(cur.lastrowid)

    def events(self, task_id: str, limit: int = 50, after_id: int = 0) -> list[tuple[int, Event]]:
        rows = self.db.execute(
            "SELECT id, ts, kind, payload FROM events WHERE task_id=? AND id>? ORDER BY id LIMIT ?",
            (task_id, after_id, limit),
        ).fetchall()
        from .events import parse_event
        out = []
        for r in rows:
            try:
                raw = json.loads(r["payload"])
            except Exception:  # noqa: BLE001
                raw = {}
            out.append((int(r["id"]), parse_event(raw)))
        return out

    def last_event_id(self, task_id: str) -> int:
        row = self.db.execute("SELECT COALESCE(MAX(id),0) AS m FROM events WHERE task_id=?", (task_id,)).fetchone()
        return int(row["m"]) if row else 0

    def close(self) -> None:
        self.db.close()
