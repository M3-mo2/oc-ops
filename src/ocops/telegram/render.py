"""Pure HTML renderers for the Telegram bot. No Telegram objects required."""
from __future__ import annotations

import html
import math
from collections.abc import Iterable
from typing import Any

PAGE_SIZE = 5

STATUS_EMOJI = {
    "pending": "🕒",
    "running": "⏳",
    "done": "✅",
    "failed": "❌",
    "stopped": "⏹",
    "stuck": "⚠️",
}


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _truncate(value: str, limit: int = 80) -> str:
    value = _one_line(value)
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _as_events(events: Iterable[Any] | None) -> list[Any]:
    out: list[Any] = []
    for item in events or []:
        if isinstance(item, tuple) and len(item) == 2:
            item = item[1]
        if item is not None:
            out.append(item)
    return out


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def _task_elapsed(task: Any) -> float:
    elapsed = getattr(task, "elapsed", None)
    if elapsed is not None:
        try:
            return float(elapsed)
        except (TypeError, ValueError):
            pass
    started = getattr(task, "started_at", None)
    if not started:
        return 0.0
    ended = getattr(task, "ended_at", None)
    import time

    return max(0.0, float((ended or time.time()) - started))


def _last_activity(events: list[Any]) -> str:
    for ev in reversed(events):
        kind = getattr(ev, "kind", "")
        text = getattr(ev, "text", None)
        tool = getattr(ev, "tool", None)
        if kind == "text" and text:
            return _truncate(str(text))
        if kind == "tool.call":
            return _truncate(str(tool or "tool"))
        if kind == "tool.result":
            if tool and text:
                return _truncate(f"{tool}: {text}")
            if tool:
                return _truncate(str(tool))
            if text:
                return _truncate(str(text))
        if kind == "error" and text:
            return _truncate(f"error: {text}")
        if kind == "reasoning" and text:
            return _truncate(str(text))
    return ""


def render_task_card(task: Any, events: Iterable[Any] | None = None) -> str:
    evs = _as_events(events)
    status = str(getattr(task, "status", None) or "pending")
    emoji = STATUS_EMOJI.get(status, "•")
    title = _esc(getattr(task, "title", None) or "untitled")
    tid = _esc(getattr(task, "id", "") or "")
    repo = getattr(task, "repo", None) or "—"
    branch = getattr(task, "branch", None)
    repo_line = _esc(f"{repo}@{branch}" if branch else str(repo))
    host = _esc(getattr(task, "host", None) or "—")
    model = _esc(getattr(task, "model", None) or "—")
    elapsed = format_elapsed(_task_elapsed(task))

    steps = 0
    tokens = 0
    cost = 0.0
    for ev in evs:
        kind = getattr(ev, "kind", None)
        if kind == "step.start":
            steps += 1
        elif kind == "step.finish":
            ev_tokens = getattr(ev, "tokens", None) or {}
            if isinstance(ev_tokens, dict):
                total = ev_tokens.get("total")
                if isinstance(total, (int, float)):
                    tokens = int(total)
            ev_cost = getattr(ev, "cost", None)
            if isinstance(ev_cost, (int, float)):
                cost += float(ev_cost)

    lines = [
        f"<b>{emoji} {title}</b>",
        f"<code>{tid}</code> · {emoji} <b>{_esc(status)}</b>",
        f"📦 {repo_line}",
        f"🖥 {host} · 🤖 {model}",
        f"⏱ {elapsed} · 🪜 {steps} steps · 🪙 {tokens} tokens · 💵 ${cost:.4f}",
    ]
    last = _last_activity(evs)
    if last:
        lines.append(f"💬 {_esc(last)}")
    return "\n".join(lines)


def render_task_list(tasks: Iterable[Any], page: int = 0) -> str:
    items = list(tasks)
    pages = max(1, math.ceil(len(items) / PAGE_SIZE))
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 0
    page = max(0, min(page, pages - 1))

    if not items:
        return "<b>📋 Tasks</b>\n<i>No tasks yet.</i>"

    start = page * PAGE_SIZE
    chunk = items[start : start + PAGE_SIZE]
    lines = [f"<b>📋 Tasks</b> <i>page {page + 1}/{pages}</i>"]
    for number, task in enumerate(chunk, start=start + 1):
        status = str(getattr(task, "status", None) or "pending")
        emoji = STATUS_EMOJI.get(status, "•")
        title = _esc(getattr(task, "title", None) or "untitled")
        tid = _esc(getattr(task, "id", "") or "")
        elapsed = format_elapsed(_task_elapsed(task))
        lines.append(f"{number}. {emoji} <b>{title}</b> · <code>{tid}</code> · ⏱ {elapsed}")

    nav: list[str] = []
    if page > 0:
        nav.append("← prev")
    if page < pages - 1:
        nav.append("next →")
    if nav:
        lines.append(" · ".join(nav))
    return "\n".join(lines)


def render_help() -> str:
    return (
        "<b>🤖 oc-ops control room</b>\n\n"
        "<b>Commands</b>\n"
        "<code>/tasks</code> — paginated task list (5 per page)\n"
        "<code>/task &lt;id&gt;</code> — open a live task card\n"
        "<code>/stop &lt;id&gt;</code> — stop a task (asks to confirm)\n"
        "<code>/continue &lt;id&gt; &lt;text&gt;</code> — start a follow-up run\n"
        "<code>/diff &lt;id&gt;</code> — show the task diff\n"
        "<code>/pr &lt;id&gt;</code> — show pull request status\n"
        "<code>/ci &lt;id&gt;</code> — show CI checks\n"
        "<code>/new</code> — create a task (repo → title → prompt → confirm)\n"
        "<code>/hosts</code> — list known hosts\n"
        "<code>/settings</code> — show non-secret settings\n"
        "<code>/cancel</code> — cancel the current /new flow\n\n"
        "<b>Task card buttons</b>\n"
        "🔄 <b>Refresh</b> — re-render the card in place\n"
        "📜 <b>Log</b> — expandable event log\n"
        "📄 <b>Diff</b> — expandable diff\n"
        "⏹ <b>Stop</b> — ask for confirmation before stopping\n"
        "▶️ <b>Continue</b> — how to continue the task\n"
        "🔀 <b>PR</b> — pull request status\n"
        "🧪 <b>CI</b> — checks summary\n"
    )


def render_log(events: Iterable[Any] | None) -> str:
    evs = _as_events(events)
    if not evs:
        return "<b>📜 Log</b>\n<i>no events yet</i>"
    lines: list[str] = []
    used = 0
    budget = 3500
    window = evs[-50:]
    shown = 0
    for ev in window:
        kind = str(getattr(ev, "kind", None) or "?")
        text = getattr(ev, "text", None)
        tool = getattr(ev, "tool", None)
        bits: list[str] = []
        if tool:
            bits.append(f"tool={tool}")
        if text:
            bits.append(str(text))
        payload = _truncate(" ".join(bits), limit=200)
        line = f"<code>{_esc(kind)}</code>"
        if payload:
            line += " " + _esc(payload)
        if used + len(line) + 1 > budget:
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1
    omitted = len(window) - shown
    if omitted > 0:
        lines.append(f"<i>… {omitted} more events</i>")
    body = "\n".join(lines)
    return f"<b>📜 Log</b>\n<blockquote expandable>{body}</blockquote>"


def render_diff(text: str | None) -> str:
    value = str(text or "").strip()
    if not value:
        return "<b>📄 Diff</b>\n<i>no diff available</i>"
    return f"<b>📄 Diff</b>\n<blockquote expandable><code>{_esc(value)}</code></blockquote>"


def render_notification(kind: str, task: Any, events: Iterable[Any] | None = None) -> str:
    evs = _as_events(events)
    title = _esc(getattr(task, "title", None) or "untitled")
    tid = _esc(getattr(task, "id", "") or "")
    duration = format_elapsed(_task_elapsed(task))
    cost = 0.0
    for ev in evs:
        if getattr(ev, "kind", None) == "step.finish":
            ev_cost = getattr(ev, "cost", None)
            if isinstance(ev_cost, (int, float)):
                cost += float(ev_cost)
    head = {
        "started": "⏳ <b>Task started</b>",
        "stuck": "⚠️ <b>Task stuck</b>",
        "done": "✅ <b>Task done</b>",
        "failed": "❌ <b>Task failed</b>",
        "ci": "🧪 <b>CI changed</b>",
    }.get(kind, f"🔔 <b>{_esc(kind)}</b>")
    lines = [
        head,
        f"<b>{title}</b> · <code>{tid}</code>",
        f"⏱ {duration} · 💵 ${cost:.4f}",
    ]
    if kind == "failed":
        errors: list[str] = []
        for ev in evs:
            text = getattr(ev, "text", None)
            if getattr(ev, "kind", None) == "error" and text:
                errors.extend(str(text).splitlines())
        for ev in reversed(evs):
            if len(errors) >= 3:
                break
            text = getattr(ev, "text", None)
            if text and "error" in str(text).lower():
                errors.extend(str(text).splitlines())
        tail = [ln for ln in errors if ln.strip()][-3:]
        if tail:
            lines.append("<blockquote expandable>" + _esc("\n".join(tail)) + "</blockquote>")
    return "\n".join(lines)


def render_pr(task: Any, info: dict[str, Any] | None) -> str:
    repo = _esc(getattr(task, "repo", None) or "—")
    branch = _esc(getattr(task, "branch", None) or "—")
    title = _esc(getattr(task, "title", None) or "untitled")
    lines = [f"<b>🔀 PR</b> · {title}", f"📦 {repo}@{branch}"]
    if not info:
        lines.append("<i>No pull request found.</i>")
        return "\n".join(lines)
    pr = info.get("pr")
    url = info.get("url")
    state = info.get("state")
    lines.append(f"#{_esc(pr if pr is not None else '?')} · <b>{_esc(state or 'unknown')}</b>")
    if url:
        lines.append(f"<code>{_esc(url)}</code>")
    checks = info.get("checks")
    if isinstance(checks, dict):
        lines.append(
            "✅ {success} · ❌ {failure} · ⏳ {pending}".format(
                success=_esc(checks.get("success", 0)),
                failure=_esc(checks.get("failure", 0)),
                pending=_esc(checks.get("pending", 0)),
            )
        )
    return "\n".join(lines)


def render_ci(task: Any, info: dict[str, Any] | None) -> str:
    repo = _esc(getattr(task, "repo", None) or "—")
    branch = _esc(getattr(task, "branch", None) or "—")
    title = _esc(getattr(task, "title", None) or "untitled")
    lines = [f"<b>🧪 CI</b> · {title}", f"📦 {repo}@{branch}"]
    if not info:
        lines.append("<i>No CI status available.</i>")
        return "\n".join(lines)
    checks = info.get("checks") if isinstance(info, dict) else None
    if isinstance(checks, dict):
        lines.append(
            "✅ {success} · ❌ {failure} · ⏳ {pending}".format(
                success=_esc(checks.get("success", 0)),
                failure=_esc(checks.get("failure", 0)),
                pending=_esc(checks.get("pending", 0)),
            )
        )
    for key, value in info.items():
        if key == "checks":
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            lines.append(f"<code>{_esc(key)}</code>: {_esc(value)}")
    return "\n".join(lines)
