"""aiogram 3 bot: commands, inline cards, callbacks, FSM and notifications."""
from __future__ import annotations

import asyncio
import contextlib
import html
import inspect
import logging
import os
import time
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    CallbackQuery,
    ErrorEvent,
    LinkPreviewOptions,
    MenuButtonCommands,
    Message,
    ReactionTypeEmoji,
)

from ..backend import Backend, FakeBackend, TaskSpec
from ..events import Event
from ..store import Store, TaskRow
from .config import Settings
from .keyboards import (
    NewConfirmCB,
    NewRepoCB,
    TaskCB,
    confirm_stop_keyboard,
    new_confirm_keyboard,
    repo_picker_keyboard,
    task_keyboard,
    task_list_keyboard,
)
from .notifier import Notifier
from .render import (
    PAGE_SIZE,
    render_ci,
    render_diff,
    render_help,
    render_log,
    render_pr,
    render_task_card,
    render_task_list,
)

log = logging.getLogger(__name__)

LINK_OPTIONS = LinkPreviewOptions(is_disabled=True)

BOT_COMMANDS: list[tuple[str, str]] = [
    ("start", "Start the control room"),
    ("help", "Explain commands and buttons"),
    ("tasks", "List tasks"),
    ("task", "Show a task card"),
    ("stop", "Stop a task (with confirmation)"),
    ("continue", "Continue a task with new instructions"),
    ("diff", "Show the task diff"),
    ("pr", "Show pull request status"),
    ("ci", "Show CI status"),
    ("new", "Create a new task"),
    ("hosts", "List known hosts"),
    ("settings", "Show non-secret settings"),
    ("cancel", "Cancel the current flow"),
]

BOT_DESCRIPTION = "oc-ops control room for opencode coding agents: live task cards, logs and CI on Telegram."
BOT_SHORT_DESCRIPTION = "Control your opencode coding agents from Telegram."


class NewTask(StatesGroup):
    repo = State()
    title = State()
    prompt = State()
    confirm = State()


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _event_chat_id(event: Any) -> int | None:
    chat = getattr(event, "chat", None)
    if chat is not None:
        return getattr(chat, "id", None)
    message = getattr(event, "message", None)
    if message is not None:
        chat = getattr(message, "chat", None)
        if chat is not None:
            return getattr(chat, "id", None)
    user = getattr(event, "from_user", None)
    if user is not None:
        return getattr(user, "id", None)
    return None


def _is_callback(event: Any) -> bool:
    return isinstance(event, CallbackQuery) or (
        hasattr(event, "data") and hasattr(event, "message") and hasattr(event, "id")
    )


def _callback_location(callback: Any) -> tuple[int, int] | None:
    message = getattr(callback, "message", None)
    if message is None:
        return None
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    message_id = getattr(message, "message_id", None)
    if chat_id is None or message_id is None:
        return None
    return int(chat_id), int(message_id)


def _command_args(message: Any, command: CommandObject | None = None) -> list[str]:
    if command is not None and getattr(command, "args", None):
        return str(command.args).split()
    text = getattr(message, "text", None) or ""
    parts = text.split()
    return parts[1:] if parts else []


def _command_rest(message: Any, command: CommandObject | None = None) -> str:
    if command is not None and getattr(command, "args", None) is not None:
        return str(command.args or "").strip()
    text = getattr(message, "text", None) or ""
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


async def _send_text(
    bot: Any,
    chat_id: int,
    text: str,
    reply_markup: Any | None = None,
) -> Any:
    return await bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
        link_preview_options=LINK_OPTIONS,
    )


async def _edit_text(
    bot: Any,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Any | None = None,
) -> None:
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            link_preview_options=LINK_OPTIONS,
        )
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc).lower():
            log.warning("edit_message_text failed: %s", exc)
    except Exception as exc:  # noqa: BLE001
        if "not modified" not in str(exc).lower():
            log.warning("edit_message_text failed: %s", exc)


async def _edit_callback(
    bot: Any,
    callback: Any,
    text: str,
    reply_markup: Any | None = None,
) -> None:
    location = _callback_location(callback)
    if location is None:
        return
    chat_id, message_id = location
    await _edit_text(bot, chat_id, message_id, text, reply_markup)


async def _safe_answer(bot: Any, callback: Any, text: str | None = None, show_alert: bool = False) -> None:
    callback_id = getattr(callback, "id", None)
    if callback_id is None:
        return
    try:
        await bot.answer_callback_query(
            callback_query_id=callback_id,
            text=text,
            show_alert=show_alert,
        )
    except Exception:
        log.exception("answer_callback_query failed")


async def _react(bot: Any, chat_id: int, message_id: int, emoji: str) -> None:
    with contextlib.suppress(Exception):
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji=emoji)],
        )


def _get_events(store: Store, backend: Backend, task_id: str, limit: int = 50) -> list[Event]:
    try:
        events = [ev for _, ev in store.events(task_id, limit=limit)]
    except Exception:  # noqa: BLE001
        events = []
    if events:
        return events
    try:
        return list(backend.events(task_id))
    except Exception:  # noqa: BLE001
        return []


async def _send_card(
    bot: Any,
    chat_id: int,
    task: TaskRow,
    events: list[Event],
    notifier: Notifier | None = None,
) -> Any:
    sent = await _send_text(
        bot,
        chat_id,
        render_task_card(task, events),
        task_keyboard(task.id, task.status),
    )
    message_id = getattr(sent, "message_id", None)
    if message_id is not None:
        if notifier is not None:
            notifier.register_card(task.id, chat_id, int(message_id))
        status = task.status
        emoji = {"done": "✅", "failed": "❌", "stopped": "⏹", "stuck": "⚠️"}.get(status)
        if emoji:
            await _react(bot, chat_id, int(message_id), emoji)
    return sent


async def _read_diff_file(path: Path) -> str | None:
    try:
        if await asyncio.to_thread(path.exists):
            return await asyncio.to_thread(path.read_text, errors="replace")
    except Exception:
        log.debug("could not read diff file %s", path, exc_info=True)
    return None

async def _load_diff(store: Store, backend: Backend, task: TaskRow) -> str:
    if task.run_dir:
        for name in ("diff.patch", "diff.txt", "changes.diff"):
            value = await _read_diff_file(Path(task.run_dir) / name)
            if value is not None:
                return value
    for ev in reversed(_get_events(store, backend, task.id, limit=200)):
        text = getattr(ev, "text", None) or ""
        if "diff --git" in text or "diff --" in text:
            return str(text)
        if getattr(ev, "tool", None) == "diff" and text:
            return str(text)
    return ""


async def _github_status(name: str, task: TaskRow) -> dict[str, Any] | None:
    if not task.repo or not task.branch:
        return None
    try:
        from .. import github as gh
    except Exception:  # noqa: BLE001
        return None
    fn = getattr(gh, name, None)
    if fn is None and name == "ci_summary":
        fn = getattr(gh, "pr_status", None)
    if fn is None:
        return None
    try:
        if inspect.iscoroutinefunction(fn):
            result = await fn(task.repo, task.branch)
        else:
            result = await asyncio.to_thread(fn, task.repo, task.branch)
        if inspect.isawaitable(result):
            result = await result
        return result if isinstance(result, dict) else None
    except Exception:
        log.exception("github status lookup failed")
        return None


def _watched_repos(store: Store) -> list[str]:
    try:
        tasks = store.list_tasks(limit=500)
    except Exception:  # noqa: BLE001
        return []
    repos = sorted({t.repo for t in tasks if t.repo})
    return repos


async def _start_task(
    store: Store,
    backend: Backend,
    *,
    prompt: str,
    repo: str,
    title: str | None = None,
    branch: str | None = None,
    model: str | None = None,
    notifier: Notifier | None = None,
    session_id: str | None = None,
    continue_session: bool = False,
) -> TaskRow:
    now = time.time()
    clean_title = (title or "").strip() or (prompt.strip().splitlines() or ["untitled"])[0][:80]
    model = (model or os.environ.get("OCOPS_DEFAULT_MODEL") or "forge/deepseek-v4.1-flash").strip()
    spec = TaskSpec(prompt=prompt, repo=repo, branch=branch, title=clean_title, model=model,
                    session_id=session_id, continue_session=continue_session)
    result = await asyncio.to_thread(backend.start, spec)
    store.upsert_task(
        id=result.task_id,
        title=clean_title,
        repo=repo,
        branch=branch,
        host=None,
        model=model,
        status="running",
        session_id=result.session_id,
        pid=result.pid,
        created_at=now,
        started_at=now,
        last_event_at=now,
    )
    task = store.get_task(result.task_id)
    if task is None:
        raise RuntimeError("task was not stored")
    if notifier is not None:
        notifier.notify("started", task.id)
    return task


async def _require_task(store: Store, bot: Any, chat_id: int, task_id: str) -> TaskRow | None:
    task = store.get_task(task_id)
    if task is None:
        await _send_text(bot, chat_id, f"❌ Task <code>{_esc(task_id)}</code> not found.")
    return task


async def cmd_start(message: Message, bot: Any, settings: Settings) -> None:
    await _send_text(bot, message.chat.id, "👋 <b>oc-ops control room</b>\n\n" + render_help())


async def cmd_help(message: Message, bot: Any, settings: Settings) -> None:
    await _send_text(bot, message.chat.id, render_help())


async def cmd_tasks(
    message: Message,
    bot: Any,
    store: Store,
    command: CommandObject | None = None,
) -> None:
    args = _command_args(message, command)
    page = 0
    if args:
        try:
            page = int(args[0])
        except ValueError:
            page = 0
    tasks = store.list_tasks(limit=500)
    pages = max(1, (len(tasks) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    await _send_text(bot, message.chat.id, render_task_list(tasks, page), task_list_keyboard(tasks, page))


async def cmd_task(
    message: Message,
    bot: Any,
    store: Store,
    backend: Backend,
    command: CommandObject | None = None,
    notifier: Notifier | None = None,
) -> None:
    args = _command_args(message, command)
    if not args:
        await _send_text(bot, message.chat.id, "Usage: <code>/task &lt;id&gt;</code>")
        return
    task = await _require_task(store, bot, message.chat.id, args[0])
    if task is None:
        return
    await _send_card(bot, message.chat.id, task, _get_events(store, backend, task.id), notifier)


async def cmd_stop(
    message: Message,
    bot: Any,
    store: Store,
    command: CommandObject | None = None,
) -> None:
    args = _command_args(message, command)
    if not args:
        await _send_text(bot, message.chat.id, "Usage: <code>/stop &lt;id&gt;</code>")
        return
    task = await _require_task(store, bot, message.chat.id, args[0])
    if task is None:
        return
    await _send_text(
        bot,
        message.chat.id,
        f"⚠️ Stop <b>{_esc(task.title)}</b> (<code>{_esc(task.id)}</code>)?\nTap confirm to stop the task.",
        confirm_stop_keyboard(task.id),
    )


async def cmd_continue(
    message: Message,
    bot: Any,
    store: Store,
    backend: Backend,
    command: CommandObject | None = None,
    notifier: Notifier | None = None,
) -> None:
    rest = _command_rest(message, command)
    parts = rest.split(maxsplit=1)
    if len(parts) < 2:
        await _send_text(
            bot,
            message.chat.id,
            "Usage: <code>/continue &lt;id&gt; &lt;text&gt;</code>",
        )
        return
    task_id, text = parts[0], parts[1].strip()
    task = await _require_task(store, bot, message.chat.id, task_id)
    if task is None:
        return
    try:
        new_task = await _start_task(
            store,
            backend,
            prompt=text,
            repo=task.repo or "",
            title=f"Continue: {task.title}",
            branch=task.branch,
            model=task.model,
            notifier=notifier,
            session_id=task.session_id,
            continue_session=bool(task.session_id),
        )
    except Exception:
        log.exception("continue failed for %s", task.id)
        await _send_text(bot, message.chat.id, "❌ Failed to start the follow-up task.")
        return
    await _send_card(
        bot,
        message.chat.id,
        new_task,
        _get_events(store, backend, new_task.id),
        notifier,
    )


async def cmd_diff(
    message: Message,
    bot: Any,
    store: Store,
    backend: Backend,
    command: CommandObject | None = None,
) -> None:
    args = _command_args(message, command)
    if not args:
        await _send_text(bot, message.chat.id, "Usage: <code>/diff &lt;id&gt;</code>")
        return
    task = await _require_task(store, bot, message.chat.id, args[0])
    if task is None:
        return
    diff = await _load_diff(store, backend, task)
    await _send_text(bot, message.chat.id, render_diff(diff), task_keyboard(task.id, task.status))


async def cmd_pr(
    message: Message,
    bot: Any,
    store: Store,
    command: CommandObject | None = None,
) -> None:
    args = _command_args(message, command)
    if not args:
        await _send_text(bot, message.chat.id, "Usage: <code>/pr &lt;id&gt;</code>")
        return
    task = await _require_task(store, bot, message.chat.id, args[0])
    if task is None:
        return
    info = await _github_status("pr_status", task)
    await _send_text(bot, message.chat.id, render_pr(task, info), task_keyboard(task.id, task.status))


async def cmd_ci(
    message: Message,
    bot: Any,
    store: Store,
    command: CommandObject | None = None,
) -> None:
    args = _command_args(message, command)
    if not args:
        await _send_text(bot, message.chat.id, "Usage: <code>/ci &lt;id&gt;</code>")
        return
    task = await _require_task(store, bot, message.chat.id, args[0])
    if task is None:
        return
    info = await _github_status("ci_summary", task)
    if info is None:
        info = await _github_status("pr_status", task)
    await _send_text(bot, message.chat.id, render_ci(task, info), task_keyboard(task.id, task.status))


async def cmd_new(message: Message, state: FSMContext, bot: Any, store: Store, settings: Settings) -> None:
    await state.clear()
    await state.set_state(NewTask.repo)
    repos = _watched_repos(store)
    await _send_text(
        bot,
        message.chat.id,
        "📁 <b>New task</b>\nSend a repository path or pick one below.\n<i>/cancel to abort.</i>",
        repo_picker_keyboard(repos),
    )


async def cmd_cancel(message: Message, state: FSMContext, bot: Any) -> None:
    current = await state.get_state()
    await state.clear()
    text = "❌ Cancelled." if current else "Nothing to cancel."
    await _send_text(bot, message.chat.id, text)


async def cmd_hosts(message: Message, bot: Any, store: Store) -> None:
    try:
        tasks = store.list_tasks(limit=500)
    except Exception:  # noqa: BLE001
        tasks = []
    hosts = sorted({t.host for t in tasks if t.host})
    if not hosts:
        body = "<i>No hosts seen yet.</i>"
    else:
        body = "\n".join(f"• <code>{_esc(host)}</code>" for host in hosts)
    await _send_text(bot, message.chat.id, f"<b>🖥 Hosts</b>\n{body}")


async def cmd_settings(message: Message, bot: Any, settings: Settings) -> None:
    text = "\n".join(
        [
            "<b>⚙️ Settings</b>",
            f"owner_id: <code>{_esc(settings.owner_id)}</code>",
            f"db_path: <code>{_esc(settings.db_path)}</code>",
            f"ocops_dir: <code>{_esc(settings.ocops_dir)}</code>",
            f"stuck_after_s: <code>{_esc(settings.stuck_after_s)}</code>",
        ]
    )
    await _send_text(bot, message.chat.id, text)


async def cb_new_repo(
    callback: CallbackQuery,
    callback_data: NewRepoCB,
    state: FSMContext,
    bot: Any,
) -> None:
    repo = (callback_data.repo or "").strip()
    if not repo:
        await _safe_answer(bot, callback, "Invalid repository", show_alert=True)
        return
    await state.update_data(repo=repo)
    await state.set_state(NewTask.title)
    await _safe_answer(bot, callback, f"Repo selected: {repo}")
    await _edit_callback(
        bot,
        callback,
        f"📁 Repo: <code>{_esc(repo)}</code>\n✏️ Send a title for the task:",
        None,
    )


async def fsm_repo(message: Message, state: FSMContext, bot: Any) -> None:
    repo = (message.text or "").strip()
    if not repo:
        await _send_text(bot, message.chat.id, "Please send a repository path.")
        return
    await state.update_data(repo=repo)
    await state.set_state(NewTask.title)
    await _send_text(
        bot,
        message.chat.id,
        f"📁 Repo: <code>{_esc(repo)}</code>\n✏️ Send a title for the task:",
    )


async def fsm_title(message: Message, state: FSMContext, bot: Any) -> None:
    title = (message.text or "").strip()
    if not title:
        await _send_text(bot, message.chat.id, "Please send a title.")
        return
    await state.update_data(title=title)
    await state.set_state(NewTask.prompt)
    await _send_text(
        bot,
        message.chat.id,
        f"🏷 Title: <b>{_esc(title)}</b>\n📝 Now send the prompt:",
    )


async def fsm_prompt(message: Message, state: FSMContext, bot: Any) -> None:
    prompt = (message.text or "").strip()
    if not prompt:
        await _send_text(bot, message.chat.id, "Please send a prompt.")
        return
    await state.update_data(prompt=prompt)
    await state.set_state(NewTask.confirm)
    data = await state.get_data()
    repo = str(data.get("repo") or "")
    title = str(data.get("title") or "")
    preview = prompt if len(prompt) <= 600 else prompt[:599] + "…"
    text = (
        "<b>🧾 Confirm new task</b>\n"
        f"📦 <code>{_esc(repo)}</code>\n"
        f"🏷 <b>{_esc(title)}</b>\n\n"
        f"<blockquote expandable>{_esc(preview)}</blockquote>"
    )
    await _send_text(bot, message.chat.id, text, new_confirm_keyboard())


async def cb_new_confirm(
    callback: CallbackQuery,
    callback_data: NewConfirmCB,
    state: FSMContext,
    bot: Any,
    store: Store,
    backend: Backend,
    notifier: Notifier | None = None,
) -> None:
    if callback_data.choice != "yes":
        await state.clear()
        await _safe_answer(bot, callback, "Cancelled")
        await _edit_callback(bot, callback, "❌ New task cancelled.", None)
        return
    data = await state.get_data()
    repo = str(data.get("repo") or "").strip()
    title = str(data.get("title") or "").strip()
    prompt = str(data.get("prompt") or "").strip()
    if not (repo and title and prompt):
        await state.clear()
        await _safe_answer(bot, callback, "Incomplete task data", show_alert=True)
        return
    try:
        task = await _start_task(
            store,
            backend,
            prompt=prompt,
            repo=repo,
            title=title,
            notifier=notifier,
        )
    except Exception:
        log.exception("new task failed")
        await _safe_answer(bot, callback, "Failed to start task", show_alert=True)
        return
    await state.clear()
    await _safe_answer(bot, callback, "Task created")
    location = _callback_location(callback)
    if location is not None:
        chat_id, message_id = location
        await _edit_callback(
            bot,
            callback,
            f"✅ Created <code>{_esc(task.id)}</code>",
            None,
        )
    else:
        chat_id = _event_chat_id(callback) or callback.from_user.id
        message_id = None
    events = _get_events(store, backend, task.id)
    sent = await _send_card(bot, chat_id, task, events, notifier)
    sent_id = getattr(sent, "message_id", None)
    if sent_id is not None:
        with contextlib.suppress(Exception):
            await bot.pin_chat_message(chat_id=chat_id, message_id=int(sent_id))
    _ = message_id


async def cb_refresh(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
    backend: Backend,
    notifier: Notifier | None = None,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    events = _get_events(store, backend, task.id)
    await _edit_callback(
        bot,
        callback,
        render_task_card(task, events),
        task_keyboard(task.id, task.status),
    )
    location = _callback_location(callback)
    if location is not None:
        chat_id, message_id = location
        if notifier is not None:
            notifier.register_card(task.id, chat_id, message_id)
        await _react(bot, chat_id, message_id, "👀")
    await _safe_answer(bot, callback, "Refreshed")


async def cb_log(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
    backend: Backend,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    events = _get_events(store, backend, task.id)
    await _edit_callback(bot, callback, render_log(events), task_keyboard(task.id, task.status))
    await _safe_answer(bot, callback, "Log")


async def cb_diff(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
    backend: Backend,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    diff = await _load_diff(store, backend, task)
    await _edit_callback(bot, callback, render_diff(diff), task_keyboard(task.id, task.status))
    await _safe_answer(bot, callback, "Diff")


async def cb_stop(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
    backend: Backend,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    events = _get_events(store, backend, task.id)
    text = render_task_card(task, events) + "\n\n⚠️ <b>Stop this task?</b>"
    await _edit_callback(bot, callback, text, confirm_stop_keyboard(task.id))
    await _safe_answer(bot, callback, "Confirm stop")


async def cb_stop_ok(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
    backend: Backend,
    notifier: Notifier | None = None,
) -> None:
    task_id = callback_data.id
    try:
        stopped = await asyncio.to_thread(backend.stop, task_id)
    except Exception:
        log.exception("backend.stop failed for %s", task_id)
        stopped = False
    if not stopped:
        await _safe_answer(bot, callback, "Could not stop task", show_alert=True)
        return
    now = time.time()
    task = store.get_task(task_id)
    if task is not None:
        store.set_status(task_id, "stopped", ended_at=now)
        task = store.get_task(task_id) or task
    await _safe_answer(bot, callback, "Stopped")
    if task is not None:
        events = _get_events(store, backend, task.id)
        await _edit_callback(
            bot,
            callback,
            render_task_card(task, events),
            task_keyboard(task.id, task.status),
        )
        location = _callback_location(callback)
        if location is not None:
            chat_id, message_id = location
            if notifier is not None:
                notifier.register_card(task.id, chat_id, message_id)
            await _react(bot, chat_id, message_id, "⏹")


async def cb_cont(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    await _safe_answer(bot, callback, f"Use /continue {task.id} <text>")


async def cb_pr(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    info = await _github_status("pr_status", task)
    await _edit_callback(bot, callback, render_pr(task, info), task_keyboard(task.id, task.status))
    await _safe_answer(bot, callback, "PR")


async def cb_ci(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
) -> None:
    task = store.get_task(callback_data.id)
    if task is None:
        await _safe_answer(bot, callback, "Task not found", show_alert=True)
        return
    info = await _github_status("ci_summary", task)
    if info is None:
        info = await _github_status("pr_status", task)
    await _edit_callback(bot, callback, render_ci(task, info), task_keyboard(task.id, task.status))
    await _safe_answer(bot, callback, "CI")


async def cb_page(
    callback: CallbackQuery,
    callback_data: TaskCB,
    bot: Any,
    store: Store,
) -> None:
    try:
        page = int(callback_data.id)
    except (TypeError, ValueError):
        page = 0
    tasks = store.list_tasks(limit=500)
    pages = max(1, (len(tasks) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    await _edit_callback(
        bot,
        callback,
        render_task_list(tasks, page),
        task_list_keyboard(tasks, page),
    )
    await _safe_answer(bot, callback, f"Page {page + 1}")


class OwnerOnly(BaseMiddleware):
    async def __call__(self, handler: Any, event: Any, data: dict[str, Any]) -> Any:
        settings = data.get("settings")
        owner = getattr(settings, "owner_id", None) if settings is not None else None
        chat_id = _event_chat_id(event)
        if owner is None or chat_id != owner:
            bot = data.get("bot")
            if _is_callback(event) and bot is not None:
                with contextlib.suppress(Exception):
                    await bot.answer_callback_query(
                        callback_query_id=event.id,
                        text="Not authorized",
                        show_alert=True,
                    )
            return None
        return await handler(event, data)


class Throttle(BaseMiddleware):
    def __init__(self, interval: float = 0.5) -> None:
        self.interval = interval
        self._last: dict[int, float] = {}

    async def __call__(self, handler: Any, event: Any, data: dict[str, Any]) -> Any:
        if not _is_callback(event):
            return await handler(event, data)
        user = getattr(event, "from_user", None)
        key = getattr(user, "id", None) or _event_chat_id(event) or 0
        now = time.monotonic()
        if now - self._last.get(int(key), 0.0) < self.interval:
            bot = data.get("bot")
            if bot is not None:
                with contextlib.suppress(Exception):
                    await bot.answer_callback_query(
                        callback_query_id=event.id,
                        text="Slow down",
                    )
            return None
        self._last[int(key)] = now
        return await handler(event, data)


class ErrorReporter(BaseMiddleware):
    async def __call__(self, handler: Any, event: Any, data: dict[str, Any]) -> Any:
        try:
            return await handler(event, data)
        except Exception:
            log.exception("handler failed")
            bot = data.get("bot")
            if bot is not None:
                with contextlib.suppress(Exception):
                    if _is_callback(event):
                        await bot.answer_callback_query(
                            callback_query_id=event.id,
                            text="Something went wrong",
                            show_alert=True,
                        )
                    else:
                        chat_id = _event_chat_id(event)
                        if chat_id is not None:
                            await bot.send_message(
                                chat_id=chat_id,
                                text="❌ Something went wrong.",
                                parse_mode=ParseMode.HTML,
                                link_preview_options=LINK_OPTIONS,
                            )
            return None


async def errors_handler(event: ErrorEvent, bot: Any, settings: Settings | None = None) -> None:
    log.error("unhandled error", exc_info=event.exception)
    try:
        update = event.update
        if update.callback_query is not None:
            await _safe_answer(bot, update.callback_query, "Something went wrong", show_alert=True)
        elif update.message is not None:
            await _send_text(bot, update.message.chat.id, "❌ Something went wrong.")
    except Exception:
        log.exception("error handler failed")


async def setup_bot_commands(bot: Any, settings: Settings) -> None:
    commands = [BotCommand(command=name, description=desc) for name, desc in BOT_COMMANDS]
    scopes: list[Any] = [BotCommandScopeDefault(), BotCommandScopeAllPrivateChats()]
    if settings.owner_id:
        scopes.append(BotCommandScopeChat(chat_id=settings.owner_id))
    for scope in scopes:
        try:
            await bot.set_my_commands(commands, scope=scope)
        except Exception:
            log.exception("set_my_commands failed for %s", scope)
    try:
        await bot.set_my_description(description=BOT_DESCRIPTION)
    except Exception:
        log.exception("set_my_description failed")
    try:
        await bot.set_my_short_description(short_description=BOT_SHORT_DESCRIPTION)
    except Exception:
        log.exception("set_my_short_description failed")
    try:
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except Exception:
        log.exception("set_chat_menu_button failed")


def create_dispatcher(settings: Settings, store: Store, backend: Backend) -> Dispatcher:
    notifier = Notifier(store=store, backend=backend, settings=settings)
    dp = Dispatcher(
        storage=MemoryStorage(),
        store=store,
        backend=backend,
        settings=settings,
        notifier=notifier,
    )
    dp["store"] = store
    dp["backend"] = backend
    dp["settings"] = settings
    dp["notifier"] = notifier

    dp.message.outer_middleware(OwnerOnly())
    dp.callback_query.outer_middleware(OwnerOnly())
    dp.message.outer_middleware(ErrorReporter())
    dp.callback_query.outer_middleware(ErrorReporter())
    dp.callback_query.outer_middleware(Throttle())

    dp.errors.register(errors_handler)

    commands = Router(name="commands")
    commands.message.register(cmd_start, CommandStart())
    commands.message.register(cmd_help, Command("help"))
    commands.message.register(cmd_tasks, Command("tasks"))
    commands.message.register(cmd_task, Command("task"))
    commands.message.register(cmd_stop, Command("stop"))
    commands.message.register(cmd_continue, Command("continue"))
    commands.message.register(cmd_diff, Command("diff"))
    commands.message.register(cmd_pr, Command("pr"))
    commands.message.register(cmd_ci, Command("ci"))
    commands.message.register(cmd_new, Command("new"))
    commands.message.register(cmd_cancel, Command("cancel"))
    commands.message.register(cmd_hosts, Command("hosts"))
    commands.message.register(cmd_settings, Command("settings"))

    callbacks = Router(name="callbacks")
    callbacks.callback_query.register(cb_refresh, TaskCB.filter(F.action == "refresh"))
    callbacks.callback_query.register(cb_log, TaskCB.filter(F.action == "log"))
    callbacks.callback_query.register(cb_diff, TaskCB.filter(F.action == "diff"))
    callbacks.callback_query.register(cb_stop, TaskCB.filter(F.action == "stop"))
    callbacks.callback_query.register(cb_stop_ok, TaskCB.filter(F.action == "stop_ok"))
    callbacks.callback_query.register(cb_cont, TaskCB.filter(F.action == "cont"))
    callbacks.callback_query.register(cb_pr, TaskCB.filter(F.action == "pr"))
    callbacks.callback_query.register(cb_ci, TaskCB.filter(F.action == "ci"))
    callbacks.callback_query.register(cb_page, TaskCB.filter(F.action == "page"))
    callbacks.callback_query.register(cb_new_repo, NewRepoCB.filter())
    callbacks.callback_query.register(cb_new_confirm, NewConfirmCB.filter())

    fsm = Router(name="fsm")
    fsm.message.register(fsm_repo, StateFilter(NewTask.repo))
    fsm.message.register(fsm_title, StateFilter(NewTask.title))
    fsm.message.register(fsm_prompt, StateFilter(NewTask.prompt))

    dp.include_router(commands)
    dp.include_router(callbacks)
    dp.include_router(fsm)

    async def on_startup(bot: Bot, settings: Settings, notifier: Notifier) -> None:
        await setup_bot_commands(bot, settings)
        notifier.attach_bot(bot)
        notifier.start()

    async def on_shutdown(notifier: Notifier) -> None:
        await notifier.stop()

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    return dp


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN is required")
    store = Store(Path(settings.db_path).expanduser())
    fake = os.environ.get("OCOPS_FAKE", "0") == "1"
    backend: Any
    if fake:
        backend = FakeBackend()
    else:
        from ..live import CliBackend

        backend = CliBackend(store)
    dispatcher = create_dispatcher(settings, store, backend)
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )
    if not fake:
        async def _start_sync(notifier: Notifier) -> None:
            from ..live import sync_loop, tasks_dir

            def on_change(kind: str, task_id: str) -> None:
                if kind in ("started", "done", "failed", "stopped", "stuck"):
                    notifier.notify(kind, task_id)
                else:
                    notifier.queue_card_update(task_id)

            asyncio.create_task(sync_loop(store, tasks_dir(), backend.host, on_change),
                                name="ocops-sync-loop")

        dispatcher.startup.register(_start_sync)
    try:
        dispatcher.run_polling(bot)
    finally:
        store.close()
