"""Canonical event model for everything opencode emits.

`opencode run --format json` writes NDJSON: one JSON object per line, e.g. (captured from opencode 1.19.6):

    {"type":"step_start","timestamp":1797647323464,"sessionID":"ses_...","part":{"type":"step-start",...}}
    {"type":"text","timestamp":1797647323464,"sessionID":"ses_...","part":{"type":"text","text":"OK",...}}
    {"type":"step_finish","timestamp":...,"sessionID":"ses_...","part":{"reason":"stop","tokens":{...},"cost":0}}

The raw object is always kept in `Event.raw` so a schema change only means touching this module.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

# canonical kinds
STEP_START = "step.start"
STEP_FINISH = "step.finish"
TEXT = "text"
TOOL_CALL = "tool.call"
TOOL_RESULT = "tool.result"
REASONING = "reasoning"
ERROR = "error"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Event:
    kind: str
    ts: int                      # epoch milliseconds (0 when missing)
    session_id: str | None = None
    text: str | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    tokens: dict[str, Any] = field(default_factory=dict)
    cost: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def _tool_event(obj: dict[str, Any], part: dict[str, Any], ts: int, sid: str | None) -> Event:
    name = part.get("tool") or part.get("name") or obj.get("tool")
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    status = str(state.get("status") or part.get("status") or "").lower()
    kind = TOOL_RESULT if status in ("completed", "error", "done") else TOOL_CALL
    text = None
    out = state.get("output") or state.get("error")
    if isinstance(out, str):
        text = out
    return Event(kind=kind, ts=ts, session_id=sid, tool=name, args=dict(state.get("input") or {}),
                 text=text, raw=obj)


def parse_event(obj: dict[str, Any]) -> Event:
    """Map one raw opencode JSON object to a canonical Event. Never raises."""
    if not isinstance(obj, dict):
        return Event(kind=UNKNOWN, ts=0, raw={"_non_object": repr(obj)[:200]})
    ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), int) else 0
    part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
    sid = obj.get("sessionID") or part.get("sessionID")
    t = str(obj.get("type") or "")
    pt = str(part.get("type") or "")
    if t == "step_start" or pt == "step-start":
        return Event(kind=STEP_START, ts=ts, session_id=sid, raw=obj)
    if t == "step_finish" or pt == "step-finish":
        return Event(kind=STEP_FINISH, ts=ts, session_id=sid,
                     tokens=dict(part.get("tokens") or {}),
                     cost=float(part["cost"]) if isinstance(part.get("cost"), (int, float)) else None,
                     raw=obj)
    if t == "text" or pt == "text":
        return Event(kind=TEXT, ts=ts, session_id=sid, text=str(part.get("text") or ""), raw=obj)
    if t in ("reasoning", "thinking") or pt in ("reasoning", "thinking"):
        return Event(kind=REASONING, ts=ts, session_id=sid,
                     text=str(part.get("text") or part.get("reasoning") or ""), raw=obj)
    if "tool" in t or "tool" in pt:
        return _tool_event(obj, part, ts, sid)
    if t in ("error", "session.error") or pt == "error":
        return Event(kind=ERROR, ts=ts, session_id=sid,
                     text=str(obj.get("error") or part.get("text") or part.get("message") or ""), raw=obj)
    return Event(kind=UNKNOWN, ts=ts, session_id=sid, raw=obj)


def parse_line(line: str) -> Event | None:
    """Parse one NDJSON line; blank lines return None, garbage returns an UNKNOWN event."""
    line = line.strip()
    if not line:
        return None
    try:
        return parse_event(json.loads(line))
    except Exception:  # noqa: BLE001
        return Event(kind=UNKNOWN, ts=0, raw={"_garbage": line[:500]})
