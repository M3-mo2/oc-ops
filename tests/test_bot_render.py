from ocops.events import STEP_FINISH, STEP_START, TEXT, Event
from ocops.store import TaskRow
from ocops.telegram.keyboards import TaskCB, task_keyboard
from ocops.telegram.render import (
    render_diff,
    render_help,
    render_log,
    render_task_card,
    render_task_list,
)


def make_task(task_id="t_abc123", title="Fix bug", status="running", **overrides):
    data = {
        "id": task_id,
        "title": title,
        "repo": "/home/me/project",
        "branch": "main",
        "host": "host-1",
        "model": "provider/model",
        "status": status,
        "session_id": "ses_1",
        "pid": 42,
        "run_dir": None,
        "exit_code": None,
        "created_at": 1000.0,
        "started_at": 1000.0,
        "ended_at": 1125.0,
        "last_event_at": 1100.0,
    }
    data.update(overrides)
    return TaskRow(**data)


def test_card_has_title_status_repo_elapsed():
    task = make_task()
    events = [
        Event(kind=STEP_START, ts=1),
        Event(kind=TEXT, ts=2, text="working on it"),
        Event(kind=STEP_FINISH, ts=3, tokens={"total": 123}, cost=0.0042),
    ]
    text = render_task_card(task, events)
    assert "Fix bug" in text
    assert "⏳" in text
    assert "/home/me/project" in text
    assert "02:05" in text
    assert "123 tokens" in text
    assert "working on it" in text


def test_card_escapes_html_from_events_and_title():
    task = make_task(title="<b>title</b>")
    events = [Event(kind=TEXT, ts=1, text="<b>prompt</b> & <script>x</script>")]
    text = render_task_card(task, events)
    assert "&lt;b&gt;prompt&lt;/b&gt;" in text
    assert "<b>prompt</b>" not in text
    assert "&lt;script&gt;" in text
    assert "&lt;b&gt;title&lt;/b&gt;" in text


def test_card_truncates_last_activity_to_80_chars():
    task = make_task()
    long_text = "x" * 200
    text = render_task_card(task, [Event(kind=TEXT, ts=1, text=long_text)])
    line = next(line for line in text.splitlines() if line.startswith("💬"))
    assert len(line) <= len("💬 ") + 80


def test_pagination_shows_five_on_page_zero_and_next():
    tasks = [make_task(task_id=f"t_{i}", title=f"Task {i}") for i in range(7)]
    page0 = render_task_list(tasks, 0)
    assert "Task 0" in page0
    assert "Task 4" in page0
    assert "Task 5" not in page0
    assert "Task 6" not in page0
    assert "next" in page0.lower()

    page1 = render_task_list(tasks, 1)
    assert "Task 5" in page1 and "Task 6" in page1
    assert "Task 0" not in page1
    assert "prev" in page1.lower()


def test_empty_task_list():
    text = render_task_list([], 0)
    assert "No tasks yet" in text


def test_log_uses_expandable_blockquote_and_escapes():
    events = [
        Event(kind=TEXT, ts=1, text="<b>hi</b>"),
        Event(kind="tool.call", ts=2, tool="read", text=None),
    ]
    text = render_log(events)
    assert "<blockquote expandable>" in text
    assert "&lt;b&gt;hi&lt;/b&gt;" in text
    assert "<b>hi</b>" not in text
    assert "tool=read" in text


def test_log_empty_events():
    assert "no events yet" in render_log([])


def test_diff_escapes_and_uses_expandable_blockquote():
    text = render_diff("+ <script>alert(1)</script>\n- old")
    assert "<blockquote expandable>" in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "<script>" not in text
    assert "no diff available" in render_diff("")


def test_help_explains_commands_and_buttons():
    text = render_help()
    for token in ("/tasks", "/new", "/stop", "Refresh", "Log", "Diff", "Stop", "Continue", "PR", "CI"):
        assert token in text


def test_task_callback_factory_and_keyboard_rows():
    assert TaskCB(action="refresh", id="t_1").pack() == "t:refresh:t_1"
    markup = task_keyboard("t_1", "running")
    assert len(markup.inline_keyboard) == 3
    assert [btn.text for btn in markup.inline_keyboard[0]] == ["🔄 Refresh", "📜 Log", "📄 Diff"]
    assert [btn.text for btn in markup.inline_keyboard[1]] == ["⏹ Stop", "▶️ Continue"]
    assert [btn.text for btn in markup.inline_keyboard[2]] == ["🔀 PR", "🧪 CI"]
