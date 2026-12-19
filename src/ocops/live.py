# ruff: noqa: BLE001, S110, S112
"""Real wiring: Backend that spawns `opencode run --format json`, and the store sync loop for the bot."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import threading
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
        from .opencode_cli import build_cmd

        task_id = "t_" + secrets.token_hex(3)
        run_dir = self.runs_dir / task_id
        run_dir.mkdir(parents=True, exist_ok=False)
        now = time.time()
        title = (spec.title or "").strip() or (spec.prompt.strip().splitlines() or [task_id])[0][:80]
        (run_dir / "prompt.txt").write_text(spec.prompt, encoding="utf-8")
        _write_json(run_dir / "meta.json", {
            "id": task_id, "title": title, "repo": spec.repo, "branch": spec.branch,
            "host": self.host, "model": spec.model, "prompt_path": str(run_dir / "prompt.txt"),
            "created_at": now,
        })
        status = {"status": "running", "exit_code": None, "session_id": None, "pid": None,
                  "started_at": now, "ended_at": None, "last_event_at": now}
        _write_json(run_dir / "status.json", status)

        cmd = build_cmd(spec)
        repo = Path(spec.repo).expanduser() if spec.repo else None
        cwd = str(repo) if repo and repo.is_dir() else None
        events_fh = (run_dir / "events.jsonl").open("wb")
        stderr_fh = (run_dir / "stderr.log").open("ab")
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=events_fh, stderr=stderr_fh,
                                start_new_session=True, cwd=cwd)
        status["pid"] = proc.pid
        _write_json(run_dir / "status.json", status)
        self._procs[task_id] = proc
        threading.Thread(target=self._wait, args=(task_id, proc, run_dir, events_fh, stderr_fh),
                         name=f"ocops-wait-{task_id}", daemon=True).start()
        return StartResult(task_id=task_id, pid=proc.pid, session_id=None)

    def _wait(self, task_id: str, proc: subprocess.Popen[bytes], run_dir: Path, events_fh: Any,
              stderr_fh: Any) -> None:
        try:
            code = proc.wait()
        except Exception:
            code = -1
        finally:
            for fh in (events_fh, stderr_fh):
                try:
                    fh.close()
                except Exception:
                    pass
        st = _read_json(run_dir / "status.json") or {}
        ended = time.time()
        st.update({"status": "done" if code == 0 else "failed", "exit_code": code, "ended_at": ended})
        # the NDJSON carries the session id on every line; keep the first one for --continue
        if not st.get("session_id"):
            try:
                with (run_dir / "events.jsonl").open("r", encoding="utf-8", errors="replace") as fh:
                    for _ in range(50):
                        line = fh.readline()
                        if not line:
                            break
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        sid = obj.get("sessionID") or (obj.get("part") or {}).get("sessionID")
                        if sid:
                            st["session_id"] = sid
                            break
            except Exception:
                pass
        _write_json(run_dir / "status.json", st)
        self._procs.pop(task_id, None)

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
