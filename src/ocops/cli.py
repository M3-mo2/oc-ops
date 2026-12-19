"""CLI entry point for ocops: run/list/show/stop tasks, sync run dirs."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Any

from .backend import FakeBackend, TaskSpec
from .bridge import sync_forever, sync_once
from .events import (
    ERROR,
    REASONING,
    STEP_FINISH,
    STEP_START,
    TEXT,
    TOOL_CALL,
    TOOL_RESULT,
    Event,
)
from .store import Store


def _db_path(args: argparse.Namespace) -> Path:
    raw = getattr(args, "db", None) or os.environ.get("OCOPS_DB") or str(Path.home() / ".ocops" / "ocops.sqlite3")
    return Path(raw).expanduser()


def _tasks_dir() -> Path:
    raw = os.environ.get("OCOPS_TASKS_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".ocops" / "tasks"


def _new_task_id() -> str:
    return "t_" + secrets.token_hex(3)


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _event_to_raw(ev: Event) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": ev.ts,
        "sessionID": ev.session_id or "ses_fake",
    }
    if ev.kind == STEP_START:
        return {**base, "type": "step_start", "part": {"type": "step-start"}}
    if ev.kind == TEXT:
        return {**base, "type": "text", "part": {"type": "text", "text": ev.text or ""}}
    if ev.kind in (TOOL_CALL, TOOL_RESULT):
        status = "completed" if ev.kind == TOOL_RESULT else "running"
        part = {
            "type": "tool",
            "tool": ev.tool or "tool",
            "state": {"status": status, "input": ev.args or {}},
        }
        if ev.text:
            part["state"]["output"] = ev.text
        return {**base, "type": "tool", "part": part}
    if ev.kind == STEP_FINISH:
        return {
            **base,
            "type": "step_finish",
            "part": {
                "type": "step-finish",
                "tokens": ev.tokens or {},
                "cost": ev.cost if ev.cost is not None else 0,
            },
        }
    if ev.kind == REASONING:
        return {**base, "type": "reasoning", "part": {"type": "reasoning", "text": ev.text or ""}}
    if ev.kind == ERROR:
        return {**base, "type": "error", "part": {"type": "error", "message": ev.text or ""}}
    return {**base, "type": ev.kind, "part": {"type": ev.kind, "text": ev.text or ""}}


def _run_fake(spec: TaskSpec, events_path: Path) -> int:
    backend = FakeBackend()
    result = backend.start(spec)
    lines: list[str] = []
    while True:
        ev = backend.advance(result.task_id)
        if ev is None:
            break
        lines.append(json.dumps(_event_to_raw(ev), ensure_ascii=False))
    events_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


def _cmd_task_run(args: argparse.Namespace) -> int:
    task_id = _new_task_id()
    host = socket.gethostname()
    tasks_dir = _tasks_dir()
    run_dir = tasks_dir / task_id
    run_dir.mkdir(parents=True, exist_ok=False)
    now = time.time()
    prompt = str(args.prompt)
    title = args.title or prompt.strip().splitlines()[0][:80] or task_id

    prompt_path = run_dir / "prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    args.model = args.model or os.environ.get("OCOPS_DEFAULT_MODEL") or "forge/deepseek-v4.1-flash"
    meta = {
        "id": task_id,
        "title": title,
        "repo": str(args.repo),
        "branch": args.branch,
        "host": host,
        "model": args.model,
        "prompt_path": str(prompt_path),
        "created_at": now,
    }
    _write_json(run_dir / "meta.json", meta)
    status: dict[str, Any] = {
        "status": "pending",
        "exit_code": None,
        "session_id": None,
        "pid": None,
        "started_at": now,
        "ended_at": None,
        "last_event_at": now,
    }
    _write_json(run_dir / "status.json", status)
    (run_dir / "stdout.log").touch()
    (run_dir / "stderr.log").touch()

    model = args.model or os.environ.get("OCOPS_DEFAULT_MODEL") or "forge/deepseek-v4.1-flash"
    args.model = model
    spec = TaskSpec(
        prompt=prompt,
        repo=str(args.repo),
        branch=args.branch,
        title=title,
        model=model,
    )

    if args.fake:
        _run_fake(spec, run_dir / "events.jsonl")
        ended = time.time()
        status.update(
            {
                "status": "done",
                "exit_code": 0,
                "session_id": "ses_fake",
                "ended_at": ended,
                "last_event_at": ended,
            }
        )
        _write_json(run_dir / "status.json", status)
    else:
        try:
            from .opencode_cli import spawn_detached
        except ImportError as exc:
            print(f"opencode backend unavailable: {exc}", file=sys.stderr)
            return 1
        try:
            spawn_detached(spec, run_dir)
        except Exception as exc:  # noqa: BLE001 - report any launch failure cleanly
            print(f"failed to launch task: {exc}", file=sys.stderr)
            return 1

    store = Store(_db_path(args))
    try:
        sync_once(store, tasks_dir, host)
    finally:
        store.close()
    print(task_id)
    return 0


def _cmd_task_list(args: argparse.Namespace) -> int:
    store = Store(_db_path(args))
    try:
        tasks = store.list_tasks(status=args.status)
    finally:
        store.close()
    for task in tasks:
        print(f"{task.id}\t{task.status}\t{task.title}")
    return 0


def _print_events(store: Store, task_id: str, limit: int) -> None:
    events = store.events(task_id, limit=1_000_000)
    if limit > 0:
        events = events[-limit:]
    for event_id, ev in events:
        text = (ev.text or "").replace("\n", " ").strip()
        print(f"{event_id}\t{ev.kind}\t{text}")


def _cmd_task_show(args: argparse.Namespace) -> int:
    store = Store(_db_path(args))
    try:
        task = store.get_task(args.id)
        if task is None:
            print(f"task not found: {args.id}", file=sys.stderr)
            return 1
        print(f"id: {task.id}")
        print(f"title: {task.title}")
        print(f"status: {task.status}")
        print(f"repo: {task.repo}")
        print(f"branch: {task.branch}")
        print(f"host: {task.host}")
        print(f"model: {task.model}")
        print(f"session_id: {task.session_id}")
        print(f"pid: {task.pid}")
        print(f"run_dir: {task.run_dir}")
        print(f"exit_code: {task.exit_code}")
        _print_events(store, task.id, args.events)
    finally:
        store.close()
    return 0


def _cmd_task_stop(args: argparse.Namespace) -> int:
    store = Store(_db_path(args))
    try:
        task = store.get_task(args.id)
        if task is None:
            fallback = _tasks_dir() / args.id / "status.json"
            if not fallback.is_file():
                print(f"task not found: {args.id}", file=sys.stderr)
                return 1
            pid = None
            status_path: Path | None = fallback
        else:
            pid = task.pid
            status_path = Path(task.run_dir) / "status.json" if task.run_dir else None
        if status_path is not None and status_path.is_file():
            try:
                st = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                st = {}
            if isinstance(st, dict) and st.get("pid") is not None:
                try:
                    pid = int(st["pid"])
                except (TypeError, ValueError):
                    pass
        if not pid:
            print(f"no pid for task: {args.id}", file=sys.stderr)
            return 1
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
        now = time.time()
        if task is not None:
            store.set_status(args.id, "stopped", ended_at=now)
        if status_path is not None and status_path.is_file():
            try:
                st = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                st = {}
            if not isinstance(st, dict):
                st = {}
            st["status"] = "stopped"
            st["ended_at"] = now
            try:
                _write_json(status_path, st)
            except OSError:
                pass
    finally:
        store.close()
    print(f"stopped {args.id}")
    return 0


def _cmd_events(args: argparse.Namespace) -> int:
    store = Store(_db_path(args))
    try:
        task = store.get_task(args.id)
        if task is None:
            print(f"task not found: {args.id}", file=sys.stderr)
            return 1
        _print_events(store, task.id, args.limit)
    finally:
        store.close()
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    store = Store(_db_path(args))
    host = args.host or socket.gethostname()
    tasks_dir = _tasks_dir()
    try:
        if args.once:
            count = sync_once(store, tasks_dir, host)
            print(count)
            return 0
        sync_forever(
            store,
            tasks_dir,
            host,
            interval=args.interval,
            on_change=lambda kind, task_id: print(f"{kind}\t{task_id}", flush=True),
        )
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
    return 0


def _add_db(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", default=argparse.SUPPRESS, help="SQLite database path")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ocops", description="Control room CLI for ocops tasks")
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (default: $OCOPS_DB or ~/.ocops/ocops.sqlite3)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    task = sub.add_parser("task", help="manage tasks")
    _add_db(task)
    tsub = task.add_subparsers(dest="task_cmd", required=True)

    p_run = tsub.add_parser("run", help="start a task")
    _add_db(p_run)
    p_run.add_argument("--repo", required=True)
    p_run.add_argument("--prompt", required=True)
    p_run.add_argument("--title", default=None)
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--branch", default=None)
    p_run.add_argument("--fake", action="store_true", help="use FakeBackend (no opencode process)")
    p_run.set_defaults(func=_cmd_task_run)

    p_list = tsub.add_parser("list", help="list tasks")
    _add_db(p_list)
    p_list.add_argument("--status", default=None)
    p_list.set_defaults(func=_cmd_task_list)

    p_show = tsub.add_parser("show", help="show a task and its events")
    _add_db(p_show)
    p_show.add_argument("id")
    p_show.add_argument("--events", type=int, default=20)
    p_show.set_defaults(func=_cmd_task_show)

    p_stop = tsub.add_parser("stop", help="stop a running task")
    _add_db(p_stop)
    p_stop.add_argument("id")
    p_stop.set_defaults(func=_cmd_task_stop)

    p_events = sub.add_parser("events", help="show task events")
    _add_db(p_events)
    p_events.add_argument("id")
    p_events.add_argument("--limit", type=int, default=50)
    p_events.set_defaults(func=_cmd_events)

    p_sync = sub.add_parser("sync", help="sync run dirs into the store")
    _add_db(p_sync)
    p_sync.add_argument("--once", action="store_true")
    p_sync.add_argument("--interval", type=float, default=2.0)
    p_sync.add_argument("--host", default=None)
    p_sync.set_defaults(func=_cmd_sync)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
