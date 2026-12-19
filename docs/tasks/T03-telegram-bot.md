# T03 — the Telegram bot (aiogram 3) — the showpiece

Owns: everything under `src/ocops/telegram/` and `docs/DESIGN-BOT.md`, plus `tests/test_bot_*.py`.
Do NOT edit files outside those (other tasks own them). Use `ocops.store.Store`, `ocops.events.Event`,
`ocops.backend.FakeBackend` as they are in `main`.

## Mandatory research (do it first, document it in docs/DESIGN-BOT.md)
Read https://core.telegram.org/bots/api-changelog; list the newest Bot API version; pick >= 4 modern features that
are supported by the aiogram you install (`aiogram.__version__`) and genuinely improve the bot (expandable
blockquotes, LinkPreviewOptions, reactions, message effects, commands scopes/menu button, topics, ChatActionSender,
etc.). Verify what actually works for bots in private chats. Pin the aiogram version you tested in `pyproject.toml`
(only edit the `aiogram>=...` line) and say why in DESIGN-BOT.md. Do not use anything unverified.

## Build
Structure: `config.py` (pydantic-settings: BOT_TOKEN, OWNER_ID, DB_PATH, OCOPS_DIR, STUCK_AFTER_S), `render.py`
(pure HTML functions: `render_task_card(task, events)`, `render_task_list(tasks, page)`, `render_help()`,
`render_log(events)`, `render_diff(text)` — escape everything, `<code>`, `<blockquote expandable>`),
`keyboards.py` (`TaskCB(CallbackData, prefix="t")` actions refresh/log/diff/stop/stop_ok/cont/pr/ci/page, list
pagination keyboard, confirm-stop keyboard, repo picker for /new), `notifier.py` (asyncio queue + worker, debounce
edits 2 s per card, coalesce notifications), `bot.py` (`create_dispatcher(settings, store, backend)`, handlers:
`/start /help /tasks /task /stop /continue /diff /pr /ci /new /cancel /hosts /settings`, callbacks, error handler,
OwnerOnly middleware, Throttle, commands menu via setMyCommands, bot description via setMyDescription /
setMyShortDescription; `main()` run_polling), `__main__.py` (`python -m ocops.telegram`).
Behaviour rules from docs/DESIGN-BOT.md are binding: one edited card per task, inline keyboard rows
(Refresh/Log/Diff | Stop/Continue | PR/CI), stop needs a confirm tap, `/new` FSM (repo -> title -> prompt -> confirm),
`/tasks` paginated 5/page, notifications for started / stuck / done / failed with cost+duration, callback answers.

## Tests (no network!)
`tests/test_bot_render.py`: card contains title, status emoji, repo, elapsed; HTML escaping of `<b>` in a prompt;
pagination 7 tasks -> page 0 shows 5 + "next"; expandable blockquote for logs; empty events -> "no events yet".
`tests/test_bot_handlers.py`: temp sqlite Store + FakeBackend; call handler functions directly (pass a fake
`Message`/`CallbackQuery`-like object or use aiogram's `MockedBot`/`FeedUpdate` helper if available in the installed
version) to assert: `/tasks` sends the list; callback `t:refresh:<id>` edits the card; `t:stop:<id>` asks to confirm
and only `t:stop_ok:<id>` calls backend.stop; OwnerOnly blocks another chat id; `/new` FSM walks repo->title->
prompt->confirm and creates the task in store.

## Finish
`ruff check` + `pytest -q` green; commit as `MoHaMeD <macrogemini27@gmail.com>`, branch `task/t03-bot`, draft PR,
poll CI via GitHub API (`/home/zerops/.gh_token`) until green, put run id + the research summary (Bot API version,
chosen features) in the PR body. Final line: `=== TASK T03 END ===`.
