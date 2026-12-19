"""Inline keyboards and callback-data factories."""
from __future__ import annotations

from collections.abc import Iterable

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .render import PAGE_SIZE, STATUS_EMOJI, _task_elapsed, format_elapsed


class TaskCB(CallbackData, prefix="t"):
    action: str
    id: str


class NewRepoCB(CallbackData, prefix="nr"):
    repo: str


class NewConfirmCB(CallbackData, prefix="nc"):
    choice: str


def _button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def task_keyboard(task_id: str, status: str | None = None) -> InlineKeyboardMarkup:
    row1 = [
        _button("🔄 Refresh", TaskCB(action="refresh", id=task_id).pack()),
        _button("📜 Log", TaskCB(action="log", id=task_id).pack()),
        _button("📄 Diff", TaskCB(action="diff", id=task_id).pack()),
    ]
    row2 = [
        _button("⏹ Stop", TaskCB(action="stop", id=task_id).pack()),
        _button("▶️ Continue", TaskCB(action="cont", id=task_id).pack()),
    ]
    row3 = [
        _button("🔀 PR", TaskCB(action="pr", id=task_id).pack()),
        _button("🧪 CI", TaskCB(action="ci", id=task_id).pack()),
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row1, row2, row3])


def confirm_stop_keyboard(task_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _button("✅ Yes, stop", TaskCB(action="stop_ok", id=task_id).pack()),
                _button("↩️ Cancel", TaskCB(action="refresh", id=task_id).pack()),
            ]
        ]
    )


def task_list_keyboard(tasks: Iterable[object], page: int = 0) -> InlineKeyboardMarkup | None:
    items = list(tasks)
    if not items:
        return None
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(int(page), pages - 1))
    start = page * PAGE_SIZE
    rows: list[list[InlineKeyboardButton]] = []
    for task in items[start : start + PAGE_SIZE]:
        tid = str(getattr(task, "id", ""))
        status = str(getattr(task, "status", None) or "pending")
        emoji = STATUS_EMOJI.get(status, "•")
        title = getattr(task, "title", None) or "untitled"
        elapsed = format_elapsed(_task_elapsed(task))
        label = f"{emoji} {title} · {elapsed}"
        if len(label) > 60:
            label = label[:59] + "…"
        rows.append([_button(label, TaskCB(action="refresh", id=tid).pack())])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(_button("⬅️ Prev", TaskCB(action="page", id=str(page - 1)).pack()))
    if page < pages - 1:
        nav.append(_button("Next ➡️", TaskCB(action="page", id=str(page + 1)).pack()))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def repo_picker_keyboard(repos: Iterable[str]) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    for repo in repos:
        if not repo:
            continue
        label = repo if len(repo) <= 48 else "…" + repo[-47:]
        rows.append([_button(f"📁 {label}", NewRepoCB(repo=repo).pack())])
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


def new_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _button("✅ Create task", NewConfirmCB(choice="yes").pack()),
                _button("❌ Cancel", NewConfirmCB(choice="no").pack()),
            ]
        ]
    )
