from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from ocops.backend import FakeBackend, TaskSpec
from ocops.events import TEXT, Event
from ocops.store import Store
from ocops.telegram.bot import (
    NewTask,
    OwnerOnly,
    cb_new_confirm,
    cb_refresh,
    cb_stop,
    cb_stop_ok,
    cmd_new,
    cmd_tasks,
    create_dispatcher,
    fsm_prompt,
    fsm_repo,
    fsm_title,
    setup_bot_commands,
)
from ocops.telegram.config import Settings
from ocops.telegram.keyboards import NewConfirmCB, TaskCB


class FakeBot:
    def __init__(self):
        self._mid = 100
        self.sent = []
        self.edited = []
        self.answered = []
        self.reactions = []
        self.pinned = []
        self.commands_calls = []
        self.description_calls = []
        self.short_description_calls = []
        self.menu_calls = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        self._mid += 1
        return SimpleNamespace(
            message_id=self._mid,
            chat=SimpleNamespace(id=kwargs["chat_id"]),
        )

    async def edit_message_text(self, **kwargs):
        self.edited.append(kwargs)

    async def answer_callback_query(self, **kwargs):
        self.answered.append(kwargs)

    async def set_message_reaction(self, **kwargs):
        self.reactions.append(kwargs)

    async def pin_chat_message(self, **kwargs):
        self.pinned.append(kwargs)

    async def set_my_commands(self, commands, **kwargs):
        self.commands_calls.append({"commands": commands, **kwargs})

    async def set_my_description(self, **kwargs):
        self.description_calls.append(kwargs)

    async def set_my_short_description(self, **kwargs):
        self.short_description_calls.append(kwargs)

    async def set_chat_menu_button(self, **kwargs):
        self.menu_calls.append(kwargs)


def fake_message(text="", chat_id=1, message_id=1):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=chat_id),
        message_id=message_id,
    )


def fake_callback(data, chat_id=1, message_id=50, callback_id="cb-1"):
    return SimpleNamespace(
        id=callback_id,
        data=data,
        from_user=SimpleNamespace(id=chat_id),
        message=SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=message_id),
    )


@pytest.fixture
def settings(tmp_path):
    return Settings(
        bot_token="123456:TEST",
        owner_id=1,
        db_path=str(tmp_path / "store.sqlite3"),
        ocops_dir=str(tmp_path),
        stuck_after_s=300,
    )


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "store.sqlite3")
    yield db
    db.close()


@pytest.fixture
def backend():
    return FakeBackend()


def seed_task(store, task_id="t_seed001", title="Seed task", status="running"):
    store.upsert_task(
        id=task_id,
        title=title,
        repo="/repo",
        branch="main",
        host="h1",
        model="m1",
        status=status,
        created_at=1000.0,
        started_at=1000.0,
        ended_at=1125.0,
        last_event_at=1000.0,
    )
    store.add_event(task_id, Event(kind=TEXT, ts=1000, text="hello"))
    return task_id


async def test_tasks_command_sends_list(store, backend, settings):
    seed_task(store, title="Visible task")
    bot = FakeBot()
    await cmd_tasks(fake_message("/tasks"), bot, store)
    assert bot.sent
    sent = bot.sent[-1]
    assert "Visible task" in sent["text"]
    assert "Tasks" in sent["text"]
    assert sent["reply_markup"] is not None


async def test_refresh_callback_edits_card(store, backend, settings):
    tid = seed_task(store, title="Card task")
    bot = FakeBot()
    data = TaskCB(action="refresh", id=tid)
    callback = fake_callback(data.pack())
    await cb_refresh(callback, data, bot, store, backend)
    assert bot.edited
    edited = bot.edited[-1]
    assert "Card task" in edited["text"]
    assert edited["chat_id"] == 1
    assert edited["message_id"] == 50
    assert bot.answered and bot.answered[-1]["callback_query_id"] == "cb-1"


async def test_stop_asks_confirm_and_only_stop_ok_calls_backend(store, backend, settings):
    result = backend.start(TaskSpec(prompt="do it", repo="/repo", title="Backend task"))
    tid = result.task_id
    seed_task(store, task_id=tid, title="Backend task")

    bot = FakeBot()
    stop_data = TaskCB(action="stop", id=tid)
    await cb_stop(fake_callback(stop_data.pack()), stop_data, bot, store, backend)

    assert backend.status(tid) == "running"
    assert store.get_task(tid).status == "running"
    assert bot.edited
    markup = bot.edited[-1]["reply_markup"]
    callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert TaskCB(action="stop_ok", id=tid).pack() in callbacks
    assert bot.answered

    ok_data = TaskCB(action="stop_ok", id=tid)
    await cb_stop_ok(fake_callback(ok_data.pack()), ok_data, bot, store, backend)
    assert backend.status(tid) == "stopped"
    assert store.get_task(tid).status == "stopped"
    assert "stopped" in bot.edited[-1]["text"].lower()


async def test_owner_only_blocks_other_chat(settings):
    bot = FakeBot()
    middleware = OwnerOnly()
    calls = []

    async def handler(event, data):
        calls.append(event.chat.id if hasattr(event, "chat") else event.from_user.id)
        return "ok"

    allowed = await middleware(handler, fake_message(chat_id=1), {"settings": settings, "bot": bot})
    assert allowed == "ok"
    assert calls == [1]

    blocked = await middleware(handler, fake_message(chat_id=2), {"settings": settings, "bot": bot})
    assert blocked is None
    assert calls == [1]

    callback = fake_callback(TaskCB(action="refresh", id="x").pack(), chat_id=2)
    blocked_cb = await middleware(handler, callback, {"settings": settings, "bot": bot})
    assert blocked_cb is None
    assert calls == [1]
    assert bot.answered[-1]["show_alert"] is True


async def test_new_fsm_walks_repo_title_prompt_confirm(store, backend, settings):
    bot = FakeBot()
    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=1, user_id=1)
    state = FSMContext(storage=storage, key=key)

    await cmd_new(fake_message("/new"), state, bot, store, settings)
    assert await state.get_state() == NewTask.repo.state
    assert bot.sent

    await fsm_repo(fake_message("/tmp/repo"), state, bot)
    assert await state.get_state() == NewTask.title.state

    await fsm_title(fake_message("Fix tests"), state, bot)
    assert await state.get_state() == NewTask.prompt.state

    await fsm_prompt(fake_message("Please fix <b>tests</b>"), state, bot)
    assert await state.get_state() == NewTask.confirm.state

    confirm = NewConfirmCB(choice="yes")
    callback = fake_callback(confirm.pack())
    await cb_new_confirm(callback, confirm, state, bot, store, backend)

    assert await state.get_state() is None
    tasks = store.list_tasks()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.title == "Fix tests"
    assert task.repo == "/tmp/repo"
    assert task.status == "running"
    assert task.id in backend.tasks
    assert bot.pinned
    assert any("Fix tests" in call["text"] for call in bot.sent)


async def test_new_fsm_cancel_does_not_create(store, backend, settings):
    bot = FakeBot()
    state = FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=1, user_id=1),
    )
    await cmd_new(fake_message("/new"), state, bot, store, settings)
    await fsm_repo(fake_message("/tmp/repo"), state, bot)
    await fsm_title(fake_message("T"), state, bot)
    await fsm_prompt(fake_message("P"), state, bot)
    confirm = NewConfirmCB(choice="no")
    await cb_new_confirm(fake_callback(confirm.pack()), confirm, state, bot, store, backend)
    assert store.list_tasks() == []
    assert await state.get_state() is None


async def test_setup_commands_description_and_menu(settings):
    bot = FakeBot()
    await setup_bot_commands(bot, settings)
    names = [cmd.command for call in bot.commands_calls for cmd in call["commands"]]
    assert "tasks" in names and "new" in names
    assert len(bot.commands_calls) >= 2
    assert bot.description_calls
    assert bot.short_description_calls
    assert bot.menu_calls


def test_create_dispatcher_wires_workflow_data(settings, store, backend):
    dp = create_dispatcher(settings, store, backend)
    assert dp["store"] is store
    assert dp["backend"] is backend
    assert dp["settings"] is settings
    assert dp["notifier"] is not None
