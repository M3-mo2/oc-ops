"""Run opencode tasks through `opencode run --format json` and capture their run dir.

Run dir layout (see docs/ARCHITECTURE.md):

    <run_dir>/meta.json      task metadata snapshot
    <run_dir>/status.json    live/final status: status, exit_code, session_id, pid, timestamps
    <run_dir>/events.jsonl   raw NDJSON lines emitted by opencode
    <run_dir>/stdout.log     raw stdout stream
    <run_dir>/stderr.log     raw stderr stream
    <run_dir>/prompt.txt     the prompt handed to opencode
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .backend import TaskSpec
from .events import Event, parse_line

logger = logging.getLogger(__name__)


def _opencode_bin() -> str:
    return os.environ.get("OCOPS_OPENCODE_BIN") or "opencode"


def _provider() -> str:
    return os.environ.get("OCOPS_MODEL_PROVIDER", "forge")


def build_cmd(spec: TaskSpec, session_id: str | None = None, continue_session: bool = False) -> list[str]:
    """Build the argv for an opencode run. Never builds a shell string."""
    cmd: list[str] = [_opencode_bin(), "run", spec.prompt, "--format", "json"]
    if spec.title:
        cmd += ["--title", spec.title]
    if spec.model:
        # `ocops` stores the bare model id (e.g. "deepseek-v4.1-flash"); opencode needs provider/model.
        model = spec.model if "/" in spec.model else f"{_provider()}/{spec.model}"
        cmd += ["--model", model]
    if continue_session:
        if session_id:
            cmd += ["-s", session_id]
        cmd.append("-c")
        if getattr(spec, "fork", False):
            cmd.append("--fork")
    return cmd


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


def parse_transcript(path: str | Path) -> list[Event]:
    """Read a finished events.jsonl file into canonical Events."""
    events: list[Event] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        ev = parse_line(line)
        if ev is not None:
            events.append(ev)
    return events


class RunHandle:
    def __init__(
        self,
        task_id: str,
        proc: subprocess.Popen[bytes],
        run_dir: Path,
        *,
        store: Any = None,
        on_event: Callable[[Event], None] | None = None,
        started_at: float | None = None,
    ) -> None:
        self.task_id = task_id
        self.proc = proc
        self.pid = proc.pid
        self.run_dir = run_dir
        self.jsonl_path = run_dir / "events.jsonl"
        self.stderr_path = run_dir / "stderr.log"
        self.stdout_path = run_dir / "stdout.log"
        self.status_path = run_dir / "status.json"
        self._store = store
        self._on_event = on_event
        self._started_at = started_at if started_at is not None else time.time()
        self._status: dict[str, Any] = {
            "status": "running",
            "exit_code": None,
            "session_id": None,
            "pid": self.pid,
            "started_at": self._started_at,
            "ended_at": None,
            "last_event_at": None,
        }
        self._lock = threading.Lock()
        self._stop_requested = False
        self._timed_out = False
        self._finalized = False
        self._timer: threading.Timer | None = None
        self._reader = threading.Thread(target=self._read, name=f"ocops-reader-{task_id}", daemon=True)
        self._stderr_fh: Any = None

    # ---- status helpers
    def _save_status(self) -> None:
        with self._lock:
            snapshot = dict(self._status)
        _write_json(self.status_path, snapshot)

    @property
    def status(self) -> str:
        with self._lock:
            return str(self._status["status"])

    @property
    def exit_code(self) -> int | None:
        with self._lock:
            code = self._status["exit_code"]
            return int(code) if isinstance(code, int) else None

    def _start_reader(self, stderr_fh: Any) -> None:
        self._stderr_fh = stderr_fh
        self._reader.start()

    def _set_timeout(self, timeout_s: float) -> None:
        self._timer = threading.Timer(timeout_s, self._on_timeout)
        self._timer.daemon = True
        self._timer.start()

    def _on_timeout(self) -> None:
        with self._lock:
            if self._finalized:
                return
            self._timed_out = True
        self._kill_group(signal.SIGTERM)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._kill_group(signal.SIGKILL)

    def _kill_group(self, sig: int) -> None:
        try:
            os.killpg(os.getpgid(self.pid), sig)
        except (ProcessLookupError, PermissionError):
            try:
                self.proc.send_signal(sig)
            except (ProcessLookupError, PermissionError):
                pass

    def _read(self) -> None:
        fh = self.proc.stdout
        try:
            with self.jsonl_path.open("a", encoding="utf-8") as jsonl, \
                    self.stdout_path.open("a", encoding="utf-8") as raw_out:
                if fh is not None:
                    for raw_line in iter(fh.readline, b""):
                        line = raw_line.decode("utf-8", errors="replace")
                        raw_out.write(line)
                        raw_out.flush()
                        jsonl.write(line)
                        jsonl.flush()
                        ev = parse_line(line)
                        if ev is not None:
                            self._handle_event(ev)
        finally:
            if fh is not None:
                try:
                    fh.close()
                except OSError as exc:
                    logger.debug("failed to close stdout: %s", exc)
            self.proc.wait()
            self._finalize()

    def _handle_event(self, ev: Event) -> None:
        now = time.time()
        with self._lock:
            self._status["last_event_at"] = now
            if ev.session_id and not self._status.get("session_id"):
                self._status["session_id"] = ev.session_id
        self._save_status()
        if self._store is not None:
            try:
                self._store.add_event(self.task_id, ev, now=now)
            except Exception as exc:  # noqa: BLE001
                logger.warning("store.add_event failed for %s: %s", self.task_id, exc)
        if self._on_event is not None:
            try:
                self._on_event(ev)
            except Exception as exc:  # noqa: BLE001
                logger.warning("on_event callback failed for %s: %s", self.task_id, exc)

    def _finalize(self) -> None:
        with self._lock:
            if self._finalized:
                return
            self._finalized = True
            code = self.proc.returncode
            if self._timed_out or self._stop_requested:
                status = "stopped"
            elif code == 0:
                status = "done"
            else:
                status = "failed"
            self._status["status"] = status
            self._status["exit_code"] = code
            self._status["ended_at"] = time.time()
        if self._timer is not None:
            self._timer.cancel()
        self._save_status()
        if self._stderr_fh is not None:
            try:
                self._stderr_fh.close()
            except OSError as exc:
                logger.debug("failed to close stderr: %s", exc)
        if self._store is not None:
            try:
                self._store.set_status(
                    self.task_id,
                    status,
                    exit_code=code,
                    ended_at=self._status["ended_at"],
                    pid=self.pid,
                    session_id=self._status.get("session_id"),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("store.set_status failed for %s: %s", self.task_id, exc)

    # ---- public API
    def wait(self, timeout: float | None = None) -> int:
        """Wait for the process (and its reader thread) to finish; return exit code."""
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        if self._reader.is_alive() and threading.current_thread() is not self._reader:
            self._reader.join(timeout=timeout)
        return self.proc.returncode

    def stop(self, grace: float = 10.0) -> None:
        """Stop the whole process group: SIGTERM, then SIGKILL after `grace` seconds."""
        with self._lock:
            if self._finalized:
                return
            self._stop_requested = True
        self._kill_group(signal.SIGTERM)
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self._kill_group(signal.SIGKILL)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if self._reader.is_alive() and threading.current_thread() is not self._reader:
            self._reader.join(timeout=5)


def launch(
    spec: TaskSpec,
    run_dir: str | Path,
    *,
    store: Any = None,
    on_event: Callable[[Event], None] | None = None,
    timeout_s: float | None = None,
    session_id: str | None = None,
    continue_session: bool = False,
) -> RunHandle:
    """Create a run dir, write meta/status, spawn opencode and capture output."""
    run_path = Path(run_dir)
    run_path.mkdir(parents=True, exist_ok=True)
    task_id = run_path.name
    started_at = time.time()

    prompt_path = run_path / "prompt.txt"
    prompt_path.write_text(spec.prompt, encoding="utf-8")

    meta = {
        "id": task_id,
        "title": spec.title or "",
        "repo": spec.repo,
        "branch": spec.branch,
        "host": socket.gethostname(),
        "model": spec.model,
        "prompt_path": str(prompt_path),
        "created_at": started_at,
    }
    _write_json(run_path / "meta.json", meta)

    cmd = build_cmd(spec, session_id=session_id, continue_session=continue_session)
    status_path = run_path / "status.json"
    initial_status = {
        "status": "running",
        "exit_code": None,
        "session_id": session_id,
        "pid": None,
        "started_at": started_at,
        "ended_at": None,
        "last_event_at": None,
    }
    _write_json(status_path, initial_status)

    stderr_fh = (run_path / "stderr.log").open("ab")
    repo_dir = Path(spec.repo) if spec.repo else None
    cwd = str(repo_dir) if repo_dir is not None and repo_dir.is_dir() else None
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=stderr_fh,
        start_new_session=True,
        cwd=cwd,
    )
    handle = RunHandle(task_id, proc, run_path, store=store, on_event=on_event, started_at=started_at)
    handle._status["pid"] = proc.pid
    initial_status["pid"] = proc.pid
    _write_json(status_path, initial_status)

    if store is not None:
        try:
            existing = store.get_task(task_id)
            if existing is None:
                store.upsert_task(
                    id=task_id,
                    title=meta["title"] or task_id,
                    repo=spec.repo,
                    branch=spec.branch,
                    host=meta["host"],
                    model=spec.model,
                    status="running",
                    session_id=session_id,
                    pid=proc.pid,
                    run_dir=str(run_path),
                    created_at=started_at,
                    started_at=started_at,
                )
            else:
                store.set_status(
                    task_id, "running", pid=proc.pid, run_dir=str(run_path),
                    started_at=started_at, session_id=session_id,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("store bookkeeping failed for %s: %s", task_id, exc)

    handle._start_reader(stderr_fh)
    if timeout_s is not None:
        handle._set_timeout(timeout_s)
    return handle


def spawn_detached(spec: TaskSpec, run_dir: str | Path) -> int:
    """Start `python -m ocops.runjob <run_dir> -- <opencode argv>` detached; returns the runner pid.

    stdout of opencode goes straight into events.jsonl (no pipes), so the caller may exit immediately and the
    task keeps running and still gets finalized by the runner.
    """
    import sys

    run_path = Path(run_dir)
    run_path.mkdir(parents=True, exist_ok=True)
    task_id = run_path.name
    now = time.time()
    prompt_path = run_path / "prompt.txt"
    prompt_path.write_text(spec.prompt, encoding="utf-8")
    meta = {
        "id": task_id,
        "title": spec.title or "",
        "repo": spec.repo,
        "branch": spec.branch,
        "host": socket.gethostname(),
        "model": spec.model,
        "prompt_path": str(prompt_path),
        "created_at": now,
    }
    _write_json(run_path / "meta.json", meta)
    _write_json(run_path / "status.json", {
        "status": "pending", "exit_code": None, "session_id": None, "pid": None,
        "started_at": now, "ended_at": None, "last_event_at": now,
    })
    cmd = build_cmd(spec, spec.session_id, spec.continue_session)
    proc = subprocess.Popen(
        [sys.executable, "-m", "ocops.runjob", str(run_path), "--", *cmd],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return proc.pid
