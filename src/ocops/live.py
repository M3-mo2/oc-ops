# ruff: noqa: BLE001, S110
"""Real wiring: Backend that spawns `opencode run --format json`, and the store sync loop for the bot."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .backend import StartResult, TaskSpec
from .bridge import sync_once
from .store import Store


def tasks_dir() -> Path:
    raw = os.environ.get("OCOPS_TASKS_DIR")
    return Path(raw).expanduser() if raw else Path.home() / ".ocops" / "tasks"


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


class CliBackend:
    """Backend that really launches opencode into ~/.ocops/tasks/<id>/ and tracks the process."""

    def __init__(self, store: Store, runs_dir: Path | None = None, host: str | None = None) -> None:
        self.store = store
        self.runs_dir = runs_dir or tasks_dir()
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.host = host or socket.gethostname()
        self._procs: dict[str, subprocess.Popen[bytes]] = {}

    # ---- Backend protocol
    def start(self, spec: TaskSpec) -> StartResult:
        from .opencode_cli import spawn_detached

        task_id = "t_" + secrets.token_hex(3)
        run_dir = self.runs_dir / task_id
        spawn_detached(spec, run_dir)
        return StartResult(task_id=task_id, pid=None, session_id=None)

    def stop(self, task_id: str) -> bool:
        proc = self._procs.get(task_id)
        pid = proc.pid if proc is not None else None
        if pid is None:
            st = _read_json(self.runs_dir / task_id / "status.json") or {}
            pid = st.get("pid")
        if not pid:
            return False
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except Exception:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except Exception:
                return False
        return True

    def events(self, task_id: str):
        from .events import parse_line

        path = self.runs_dir / task_id / "events.jsonl"
        out = []
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                ev = parse_line(line)
                if ev is not None:
                    out.append(ev)
        except Exception:
            pass
        return out

    def status(self, task_id: str) -> str:
        st = _read_json(self.runs_dir / task_id / "status.json") or {}
        return str(st.get("status") or "unknown")


async def sync_loop(store: Store, runs_dir: Path, host: str,
                    on_change: Callable[[str, str], None], interval: float = 1.5) -> None:
    """Poll run dirs, write to the store, and report transitions to the notifier."""
    seen: dict[str, tuple[str, int]] = {}
    # Prime silently: whatever exists at startup is history, not news.
    try:
        await asyncio.to_thread(sync_once, store, runs_dir, host)
        for t in store.list_tasks(limit=50):
            seen[t.id] = (t.status, store.last_event_id(t.id))
    except Exception:
        pass
    while True:
        try:
            await asyncio.to_thread(sync_once, store, runs_dir, host)
            for t in store.list_tasks(limit=50):
                cur = (t.status, store.last_event_id(t.id))
                old = seen.get(t.id)
                if old is None:
                    # New to this loop: only announce if it is NOT the task the bot itself just started
                    # (the bot already queues a "started" note for those).
                    age = time.time() - (t.created_at or 0)
                    if age > 10:
                        on_change("started", t.id)
                    else:
                        on_change("event", t.id)
                elif old[0] != t.status:
                    kind = t.status if t.status in ("done", "failed", "stopped", "stuck") else "event"
                    on_change(kind, t.id)
                elif old[1] != cur[1]:
                    on_change("event", t.id)
                seen[t.id] = cur
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(interval)
