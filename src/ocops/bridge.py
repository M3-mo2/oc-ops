"""Bridge daemon: scan run dirs, sync the SQLite store, detect stuck tasks."""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .events import Event, parse_line
from .store import Store

STUCK_AFTER_S = 300


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _ts_seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if val > 1e12:
        val /= 1000.0
    return val


def _read_offset(path: Path) -> int:
    try:
        return max(0, int(path.read_text(encoding="utf-8").strip() or "0"))
    except (OSError, ValueError):
        return 0


def _write_offset(path: Path, offset: int) -> None:
    try:
        path.write_text(str(offset), encoding="utf-8")
    except OSError:
        pass


def _pid_alive(pid: Any) -> bool:
    """True when the recorded pid still exists (best effort; same-host only)."""
    try:
        n = int(pid)
        if n <= 0:
            return False
        os.kill(n, 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _sync_task(store: Store, run_dir: Path, host: str) -> tuple[int, list[tuple[str, str]]]:
    meta_path = run_dir / "meta.json"
    if not meta_path.is_file():
        return 0, []
    meta = _read_json(meta_path)
    if not meta:
        return 0, []

    task_id = str(meta.get("id") or run_dir.name)
    existing = store.get_task(task_id)
    prev_status = existing.status if existing else None

    status_path = run_dir / "status.json"
    st = _read_json(status_path) if status_path.is_file() else {}
    status = str(st.get("status") or prev_status or "pending")

    exit_code: int | None = None
    raw_exit = st.get("exit_code")
    if raw_exit is not None and not isinstance(raw_exit, bool):
        try:
            exit_code = int(raw_exit)
        except (TypeError, ValueError):
            exit_code = None
    if exit_code is not None and status not in ("done", "failed", "stopped"):
        status = "done" if exit_code == 0 else "failed"

    if existing is not None:
        if existing.status == "stuck" and status == "running":
            status = "stuck"
        elif existing.status in ("done", "failed", "stopped") and status in ("pending", "running"):
            status = existing.status

    created_at = _ts_seconds(meta.get("created_at"))
    if created_at is None:
        created_at = existing.created_at if existing else time.time()

    status_lea = _ts_seconds(st.get("last_event_at"))
    lea_values = [
        v for v in (existing.last_event_at if existing else None, status_lea) if v is not None
    ]

    pid: int | None = None
    raw_pid = st.get("pid")
    if raw_pid is not None and not isinstance(raw_pid, bool):
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            pid = None
    if pid is None and existing is not None:
        pid = existing.pid

    started_at = _ts_seconds(st.get("started_at"))
    if started_at is None and existing is not None:
        started_at = existing.started_at
    ended_at = _ts_seconds(st.get("ended_at"))
    if ended_at is None and existing is not None:
        ended_at = existing.ended_at

    fields: dict[str, Any] = {
        "id": task_id,
        "title": str(meta.get("title") or task_id),
        "repo": meta.get("repo"),
        "branch": meta.get("branch"),
        "host": meta.get("host") or host,
        "model": meta.get("model"),
        "status": status,
        "session_id": st.get("session_id") or (existing.session_id if existing else None),
        "pid": pid,
        "run_dir": str(run_dir),
        "exit_code": exit_code if exit_code is not None else (existing.exit_code if existing else None),
        "created_at": created_at,
        "started_at": started_at,
        "ended_at": ended_at,
    }
    if lea_values:
        fields["last_event_at"] = max(lea_values)

    store.upsert_task(**fields)

    events_path = run_dir / "events.jsonl"
    offset_path = run_dir / "offset"
    added = 0
    if events_path.is_file():
        try:
            data = events_path.read_bytes()
        except OSError:
            data = b""
        offset = _read_offset(offset_path)
        if offset > len(data):
            offset = 0
        if offset < len(data):
            chunk = data[offset:].decode("utf-8", errors="replace")
            for line in chunk.splitlines():
                ev = parse_line(line)
                if ev is None:
                    continue
                store.add_event(task_id, ev)
                added += 1
            _write_offset(offset_path, len(data))

    current = store.get_task(task_id)
    assert current is not None

    if added and current.status == "stuck":
        store.set_status(task_id, "running")
        current = store.get_task(task_id)
        assert current is not None

    changes: list[tuple[str, str]] = []
    started = (existing is None and current.status not in ("done", "failed", "stopped")) or (
        prev_status == "pending" and current.status == "running"
    )
    if started:
        changes.append(("started", task_id))
    if added:
        changes.append(("event", task_id))

    if current.status == "running":
        last_activity = current.last_event_at
        if last_activity is None:
            last_activity = status_lea
        if last_activity is None and status_path.is_file():
            try:
                last_activity = status_path.stat().st_mtime
            except OSError:
                last_activity = None
        if (
            not _pid_alive(current.pid)
            and last_activity is not None
            and time.time() - last_activity > STUCK_AFTER_S
        ):
            now_ms = int(time.time() * 1000)
            ev = Event(
                kind="task.stuck",
                ts=now_ms,
                text="no activity for 5m",
                raw={"kind": "task.stuck", "ts": now_ms, "text": "no activity for 5m"},
            )
            store.add_event(task_id, ev)
            store.set_status(task_id, "stuck")
            current = store.get_task(task_id)
            assert current is not None
            changes.append(("stuck", task_id))
            added += 1

    if current.status in ("done", "failed") and current.status != prev_status:
        changes.append((current.status, task_id))
    if current.status == "stuck" and prev_status != "stuck" and ("stuck", task_id) not in changes:
        changes.append(("stuck", task_id))

    return added, changes


def _sync_all(store: Store, runs_dir: Path, host: str) -> tuple[int, list[tuple[str, str]]]:
    total = 0
    changes: list[tuple[str, str]] = []
    base = Path(runs_dir)
    if not base.is_dir():
        return 0, []
    for run_dir in sorted(base.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "meta.json").is_file():
            continue
        added, task_changes = _sync_task(store, run_dir, host)
        total += added
        changes.extend(task_changes)
    return total, changes


def sync_once(store: Store, runs_dir: Path, host: str) -> int:
    """Scan all run dirs once, ingest new events, update statuses; return new event count."""
    total, _ = _sync_all(store, Path(runs_dir), host)
    return total


def sync_forever(
    store: Store,
    runs_dir: Path,
    host: str,
    interval: float = 2.0,
    on_change: Callable[[str, str], None] | None = None,
) -> None:
    """Poll run dirs forever, invoking ``on_change(kind, task_id)`` for transitions."""
    try:
        while True:
            _, changes = _sync_all(store, Path(runs_dir), host)
            if on_change is not None:
                for kind, task_id in changes:
                    on_change(kind, task_id)
            time.sleep(interval)
    except KeyboardInterrupt:
        return
