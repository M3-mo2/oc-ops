"""Backend protocol + a FakeBackend for tests and demos (no opencode process needed)."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Protocol

from .events import STEP_FINISH, STEP_START, TEXT, TOOL_CALL, Event


@dataclass
class TaskSpec:
    prompt: str
    repo: str
    branch: str | None = None
    title: str | None = None
    model: str | None = None
    mode: str = "auto"           # opencode --agent value / "auto"
    session_id: str | None = None
    continue_session: bool = False


@dataclass
class StartResult:
    task_id: str
    pid: int | None = None
    session_id: str | None = None


class Backend(Protocol):
    def start(self, spec: TaskSpec) -> StartResult: ...
    def stop(self, task_id: str) -> bool: ...
    def events(self, task_id: str) -> list[Event]: ...
    def status(self, task_id: str) -> str: ...


class FakeBackend:
    """Scripted backend: one task produces a short, deterministic event stream."""

    def __init__(self) -> None:
        self.tasks: dict[str, dict] = {}

    def start(self, spec: TaskSpec) -> StartResult:
        tid = "t_" + uuid.uuid4().hex[:8]
        self.tasks[tid] = {"spec": spec, "status": "running", "events": [], "step": 0}
        return StartResult(task_id=tid)

    def advance(self, task_id: str) -> Event | None:
        t = self.tasks[task_id]
        t["step"] += 1
        step = t["step"]
        now = int(time.time() * 1000)
        script = [STEP_START, TEXT, TOOL_CALL, STEP_FINISH]
        if step > len(script):
            t["status"] = "done"
            return None
        kind = script[step - 1]
        ev = Event(kind=kind, ts=now, session_id="ses_fake",
                   text="OK" if kind == TEXT else None,
                   tool="read" if kind == TOOL_CALL else None)
        t["events"].append(ev)
        if kind == STEP_FINISH:
            t["status"] = "done"
        return ev

    def stop(self, task_id: str) -> bool:
        if task_id in self.tasks:
            self.tasks[task_id]["status"] = "stopped"
            return True
        return False

    def events(self, task_id: str) -> list[Event]:
        return list(self.tasks[task_id]["events"])

    def status(self, task_id: str) -> str:
        return self.tasks[task_id]["status"]
