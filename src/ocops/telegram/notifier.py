"""Async notifier: debounces card edits and coalesces notifications."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import LinkPreviewOptions, ReactionTypeEmoji

from ..backend import Backend
from ..events import Event
from ..store import Store, TaskRow
from .config import Settings
from .keyboards import task_keyboard
from .render import render_notification, render_task_card

log = logging.getLogger(__name__)

DONE_EMOJI = {
    "running": "👀",
    "done": "✅",
    "failed": "❌",
    "stopped": "⏹",
    "stuck": "⚠️",
}


class Notifier:
    """One asyncio queue consumed by a single worker.

    Card updates are debounced per task (default 2 s) and plain notifications are
    batched in a short window (default 5 s) before being sent to the owner chat.
    """

    def __init__(
        self,
        *,
        store: Store,
        backend: Backend,
        settings: Settings,
        bot: Any | None = None,
        debounce_s: float = 2.0,
        batch_window_s: float = 5.0,
    ) -> None:
        self.store = store
        self.backend = backend
        self.settings = settings
        self.bot = bot
        self.debounce_s = debounce_s
        self.batch_window_s = batch_window_s
        self.queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self._cards: dict[str, tuple[int, int]] = {}
        self._last_render: dict[str, str] = {}
        self._dirty: dict[str, float] = {}
        self._pending_notes: list[tuple[str, str, dict[str, Any]]] = []
        self._flush_at: float | None = None

    def attach_bot(self, bot: Any) -> None:
        self.bot = bot

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="ocops-notifier")

    async def stop(self) -> None:
        if self._worker is None:
            return
        self._worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._worker
        self._worker = None

    def register_card(self, task_id: str, chat_id: int, message_id: int) -> None:
        self._cards[task_id] = (int(chat_id), int(message_id))

    def card_location(self, task_id: str) -> tuple[int, int] | None:
        return self._cards.get(task_id)

    def queue_card_update(self, task_id: str) -> None:
        self.queue.put_nowait(("card", task_id))

    def notify(self, kind: str, task_id: str, **extra: Any) -> None:
        self.queue.put_nowait(("notify", (kind, task_id, extra)))

    async def _run(self) -> None:
        while True:
            try:
                await self._loop_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("notifier worker error (continuing)")
                await asyncio.sleep(1.0)

    async def _loop_once(self) -> None:
        while True:
            now = time.monotonic()
            deadlines = list(self._dirty.values())
            if self._flush_at is not None:
                deadlines.append(self._flush_at)
            timeout: float | None = None
            if deadlines:
                timeout = max(0.0, min(deadlines) - now)
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=timeout)
            except TimeoutError:
                await self._flush_due(time.monotonic())
                continue
            kind, payload = item
            now = time.monotonic()
            if kind == "card":
                self._dirty[payload] = now + self.debounce_s
            elif kind == "notify":
                if self._flush_at is None:
                    self._flush_at = now + self.batch_window_s
                self._pending_notes.append(payload)
            await self._flush_due(now)

    async def _flush_due(self, now: float) -> None:
        due_cards = [tid for tid, when in self._dirty.items() if when <= now]
        for tid in due_cards:
            self._dirty.pop(tid, None)
            await self._edit_card(tid)
        if self._flush_at is not None and self._flush_at <= now:
            notes = self._pending_notes
            self._pending_notes = []
            self._flush_at = None
            await self._send_notes(notes)

    def _task_events(self, task_id: str) -> list[Event]:
        try:
            events = [ev for _, ev in self.store.events(task_id, limit=50)]
        except Exception:  # noqa: BLE001
            events = []
        if events:
            return events
        try:
            return list(self.backend.events(task_id))
        except Exception:  # noqa: BLE001
            return []

    async def _edit_card(self, task_id: str) -> None:
        if self.bot is None:
            return
        task = self.store.get_task(task_id)
        if task is None:
            return
        text = render_task_card(task, self._task_events(task_id))
        markup = task_keyboard(task.id, task.status)
        location = self._cards.get(task_id)
        opts = LinkPreviewOptions(is_disabled=True)
        render_key = text + "|" + repr(markup)
        if location is not None and self._last_render.get(task_id) == render_key:
            return
        try:
            if location is not None:
                chat_id, message_id = location
                await self.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=markup,
                    link_preview_options=opts,
                )
                self._last_render[task_id] = render_key
            elif self.settings.owner_id:
                sent = await self.bot.send_message(
                    chat_id=self.settings.owner_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=markup,
                    link_preview_options=opts,
                )
                message_id = getattr(sent, "message_id", None)
                chat_id = getattr(getattr(sent, "chat", None), "id", None) or self.settings.owner_id
                if message_id is not None:
                    self.register_card(task_id, int(chat_id), int(message_id))
                self._last_render[task_id] = render_key
            await self._react(task, location)
        except TelegramBadRequest as exc:
            if "not modified" in str(exc).lower():
                self._last_render[task_id] = render_key
                return
            log.warning("notifier card edit failed for %s: %s", task_id, exc)
        except Exception:
            log.exception("notifier card edit failed for %s", task_id)

    async def _react(self, task: TaskRow, location: tuple[int, int] | None = None) -> None:
        if self.bot is None or location is None:
            return
        emoji = DONE_EMOJI.get(task.status)
        if not emoji:
            return
        chat_id, message_id = location
        with contextlib.suppress(Exception):
            await self.bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )

    async def _send_notes(self, notes: list[tuple[str, str, dict[str, Any]]]) -> None:
        if self.bot is None or not self.settings.owner_id or not notes:
            return
        blocks: list[str] = []
        for kind, task_id, _extra in notes:
            task = self.store.get_task(task_id)
            if task is None:
                continue
            blocks.append(render_notification(kind, task, self._task_events(task_id)))
        if not blocks:
            return
        try:
            await self.bot.send_message(
                chat_id=self.settings.owner_id,
                text="\n\n".join(blocks),
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            log.info("notifier sent %d notification(s): %s", len(notes),
                     ", ".join(f"{k}:{t}" for k, t, _ in notes))
        except Exception:
            log.exception("notifier notification send failed")
