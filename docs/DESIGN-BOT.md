# Telegram bot — design brief (the showpiece)

The bot is the product. It must look and feel like a polished control room, not a script that dumps text.

## Research first (mandatory, do this before coding)
1. Read https://core.telegram.org/bots/api-changelog and list the newest Bot API version available, then pick at
   least **4 features** that are genuinely useful for task monitoring and say why. Candidates to verify (some may
   or may not be allowed for bots / in private chats):
   - expandable blockquotes in HTML parse mode: `<blockquote expandable>...</blockquote>`
   - `LinkPreviewOptions(is_disabled=True)` to keep cards clean
   - `setMessageReaction` (👀 on seen, ✅ done, ❌ failed) — check whether bots may set them in private chats
   - `message_effect_id` on the final "done" message (private chats only, fixed effect ids) — verify list
   - `reply_parameters` / threads (`message_thread_id`) in forum groups
   - `setMyCommands` with scopes (`BotCommandScopeChat`, `BotCommandScopeAllPrivateChats`), `MenuButtonCommands`
   - `sendChatAction` typing/upload + `ChatActionSender`
   - checklists / tables? only if supported by the installed aiogram (verify `aiogram.__version__`).
2. Pin `aiogram` to the latest 3.x that installs on Python 3.12 and note the exact version in `pyproject.toml`.
3. Anything from the research that does not work with the installed aiogram version must not be used; document
   decisions in `docs/DESIGN-BOT.md`.

## UX rules
- **One card per task**, edited in place (`editMessageText`) — no message spam. A live task card:
  title + status badge (⏳ running / ✅ done / ❌ failed / ⏹ stopped / ⚠️ stuck), repo@branch, host, model,
  elapsed `mm:ss`, step count, tokens/cost, last text or last tool call one-liner truncated to 80 chars.
- Inline keyboard, using `CallbackData` factories (not raw strings):
  row1: `🔄 Refresh` `📜 Log` `📄 Diff`
  row2: `⏹ Stop` `▶️ Continue`
  row3: `🔀 PR` `🧪 CI`
  destructive actions ask for confirmation via `answerCallbackQuery(show_alert)` or a confirm callback
  (`stop:confirm`), never one-tap irreversible.
- `/tasks` shows a paginated list (5 per page, page buttons) with status emoji and elapsed; each row is a button
  that opens that task card.
- `/new` starts an FSM flow: repo (inline picker from watched repos) → title → prompt; confirm inline; on success
  replies with the new task card and pins it in the chat.
- **Notifications** (owner chat only): task started, first edit / PR opened, stuck (no event for > 5 min),
  finished (with duration + cost), failed (with last 3 error lines), CI result change. Coalesce: max 1 edit per 2 s
  per card, notification batching for multiple events in < 5 s.
- Commands menu (`setMyCommands`) + `/help` card explaining every button.
- HTML escaping everywhere; `<code>` for ids/paths, `<blockquote expandable>` for logs and diffs.
- Errors from callbacks always answered (`answerCallbackQuery`), with `show_alert=True` only for real failures.

## Implementation rules
- aiogram 3.x, Router-per-feature, middlewares: `OwnerOnly` (chat.id == OWNER_ID from settings), `ErrorReporter`
  (logs + toast), `Throttle` (callback flood).
- DI: pass `Store`, `Backend` (FakeBackend in tests), `Settings` through `Dispatcher["store"]` workflow_data.
- Notifications come from a `Notifier` class: an asyncio queue consumed by one worker that renders + sends/edits.
- All rendering lives in `render.py` as pure functions (`render_task_card(task, events) -> str`), testable without
  Telegram objects.
- Tests: `tests/test_bot_render.py` (cards, escaping, pagination), `tests/test_bot_handlers.py` (callbacks with a
  fake bot/update or by calling handler functions directly with a temp sqlite store + FakeBackend).
- No blocking calls on the event loop (sqlite is fast; anything else via `asyncio.to_thread`).
