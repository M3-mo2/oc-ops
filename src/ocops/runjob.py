# ruff: noqa: BLE001, S110, S112
"""Detached job runner: `python -m ocops.runjob <run_dir> -- <argv...>`.

Spawns the command with stdout redirected straight into <run_dir>/events.jsonl (no pipes: the parent may exit),
waits for it, then writes the final status.json. Safe to run under setsid/nohup.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv or len(argv) < 3:
        print("usage: python -m ocops.runjob <run_dir> -- <cmd...>", file=sys.stderr)
        return 2
    sep = argv.index("--")
    run_dir = Path(argv[0]).expanduser()
    cmd = argv[sep + 1:]
    meta = _read_json(run_dir / "meta.json")
    status = _read_json(run_dir / "status.json")
    repo = meta.get("repo")
    cwd = str(Path(repo).expanduser()) if repo else None
    events_fh = (run_dir / "events.jsonl").open("ab")
    stderr_fh = (run_dir / "stderr.log").open("ab")
    env = os.environ.copy()
    if cwd:
        # some CLIs (opencode included) resolve their project root from $PWD, not getcwd()
        env["PWD"] = cwd
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=events_fh, stderr=stderr_fh,
                                start_new_session=True, cwd=cwd, env=env)
    except Exception as exc:
        stderr_fh.write(f"failed to spawn: {exc}\n".encode())
        stderr_fh.close()
        events_fh.close()
        status.update({"status": "failed", "exit_code": 127, "ended_at": time.time()})
        _write_json(run_dir / "status.json", status)
        return 1
    status.update({"status": "running", "pid": proc.pid})
    _write_json(run_dir / "status.json", status)

    def _heartbeat() -> None:
        while proc.poll() is None:
            time.sleep(15)
            if proc.poll() is None:
                cur = _read_json(run_dir / "status.json")
                cur["last_event_at"] = time.time()
                _write_json(run_dir / "status.json", cur)

    threading.Thread(target=_heartbeat, name="ocops-heartbeat", daemon=True).start()
    code = proc.wait()
    ended = time.time()
    status.update({"status": "done" if code == 0 else "failed", "exit_code": code, "ended_at": ended})
    if not status.get("session_id"):
        try:
            with (run_dir / "events.jsonl").open("r", encoding="utf-8", errors="replace") as fh:
                for _ in range(100):
                    line = fh.readline()
                    if not line:
                        break
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    sid = obj.get("sessionID") or (obj.get("part") or {}).get("sessionID")
                    if sid:
                        status["session_id"] = sid
                        break
        except Exception:
            pass
    _write_json(run_dir / "status.json", status)
    try:
        events_fh.close()
        stderr_fh.close()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
