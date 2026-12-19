import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from ocops.backend import TaskSpec
from ocops.events import STEP_FINISH, STEP_START, TEXT, Event
from ocops.opencode_cli import build_cmd, launch, parse_transcript

FIX = Path(__file__).parent / "fixtures" / "ndjson_probe_1_19_6.jsonl"


def write_fake_opencode(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake_opencode.py"
    script.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def fixture_body() -> str:
    return f"""
import os, sys, subprocess, time
lines = open({str(FIX)!r}, encoding="utf-8").read().splitlines()
for line in lines:
    print(line, flush=True)
child_pid_file = os.environ.get("FAKE_CHILD_PID_FILE")
if child_pid_file:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(child_pid_file, "w") as fh:
        fh.write(str(child.pid))
sleep = float(os.environ.get("FAKE_SLEEP", "0"))
if sleep:
    time.sleep(sleep)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def make_spec(**kw) -> TaskSpec:
    base = {"prompt": "hello world", "repo": str(Path.cwd())}
    base.update(kw)
    return TaskSpec(**base)


def test_build_cmd_default_and_env(monkeypatch, tmp_path):
    monkeypatch.delenv("OCOPS_OPENCODE_BIN", raising=False)
    cmd = build_cmd(make_spec())
    assert cmd == ["opencode", "run", "hello world", "--format", "json"]

    monkeypatch.setenv("OCOPS_OPENCODE_BIN", "/opt/opencode")
    cmd = build_cmd(make_spec(title="My title", model="prov/model"))
    assert cmd == [
        "/opt/opencode", "run", "hello world", "--format", "json",
        "--title", "My title", "--model", "prov/model",
    ]


def test_build_cmd_continue_and_fork(monkeypatch):
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", "oc")
    spec = make_spec(title="T", model="m")
    spec.fork = True
    cmd = build_cmd(spec, session_id="ses_123", continue_session=True)
    assert cmd[:5] == ["oc", "run", "hello world", "--format", "json"]
    assert cmd[cmd.index("-s") + 1] == "ses_123"
    assert "-c" in cmd
    assert "--fork" in cmd
    # not continuing -> no session flags
    cmd2 = build_cmd(spec, session_id="ses_123", continue_session=False)
    assert "-s" not in cmd2 and "-c" not in cmd2 and "--fork" not in cmd2


def test_build_cmd_fork_requires_flag(monkeypatch):
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", "oc")
    cmd = build_cmd(make_spec(), session_id="ses_1", continue_session=True)
    assert "-s" in cmd and "-c" in cmd and "--fork" not in cmd


def test_launch_captures_events_and_marks_done(monkeypatch, tmp_path):
    script = write_fake_opencode(tmp_path, fixture_body())
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    monkeypatch.setenv("FAKE_EXIT", "0")
    run_dir = tmp_path / "t_abc"
    seen: list[Event] = []
    handle = launch(make_spec(title="Demo", model="m1"), run_dir, on_event=seen.append)
    code = handle.wait()
    assert code == 0
    assert handle.status == "done"
    assert handle.exit_code == 0
    assert handle.task_id == "t_abc"
    assert handle.pid > 0
    assert handle.jsonl_path == run_dir / "events.jsonl"
    assert handle.stderr_path.exists() and handle.status_path.exists()

    lines = handle.jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert [e.kind for e in parse_transcript(handle.jsonl_path)] == [STEP_START, TEXT, STEP_FINISH]
    assert len(seen) == 3
    assert seen[1].text == "OK"

    status = json.loads(handle.status_path.read_text())
    assert status["status"] == "done"
    assert status["exit_code"] == 0
    assert status["pid"] == handle.pid
    assert status["session_id"] == "ses_d73decc31ffer3BthTWnG1ndL6"
    assert status["ended_at"] is not None
    assert status["last_event_at"] is not None

    meta = json.loads((run_dir / "meta.json").read_text())
    assert meta["id"] == "t_abc"
    assert meta["title"] == "Demo"
    assert meta["repo"] == str(Path.cwd())
    assert meta["model"] == "m1"
    assert Path(meta["prompt_path"]).read_text(encoding="utf-8") == "hello world"
    assert (run_dir / "stdout.log").exists()


def test_launch_nonzero_exit_is_failed(monkeypatch, tmp_path):
    script = write_fake_opencode(tmp_path, fixture_body())
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    monkeypatch.setenv("FAKE_EXIT", "3")
    run_dir = tmp_path / "t_fail"
    handle = launch(make_spec(), run_dir)
    assert handle.wait() == 3
    assert handle.status == "failed"
    assert handle.exit_code == 3
    status = json.loads(handle.status_path.read_text())
    assert status["status"] == "failed"
    assert status["exit_code"] == 3


def test_launch_timeout_marks_stopped(monkeypatch, tmp_path):
    script = write_fake_opencode(tmp_path, fixture_body())
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    monkeypatch.setenv("FAKE_SLEEP", "30")
    run_dir = tmp_path / "t_timeout"
    handle = launch(make_spec(), run_dir, timeout_s=0.5)
    handle.wait(timeout=15)
    assert handle.status == "stopped"
    status = json.loads(handle.status_path.read_text())
    assert status["status"] == "stopped"


def test_stop_kills_process_group(monkeypatch, tmp_path):
    script = write_fake_opencode(tmp_path, fixture_body())
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    monkeypatch.setenv("FAKE_SLEEP", "60")
    pid_file = tmp_path / "child.pid"
    monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file))
    run_dir = tmp_path / "t_stop"
    handle = launch(make_spec(), run_dir)

    deadline = time.time() + 10
    while not pid_file.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert pid_file.exists(), "fake child did not start"
    child_pid = int(pid_file.read_text())

    handle.stop(grace=5)
    assert handle.status == "stopped"
    assert handle.proc.poll() is not None
    for _ in range(50):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("child process survived stop()")


def test_stop_escalates_to_sigkill(monkeypatch, tmp_path):
    body = """
import os, signal, sys, time
open(os.environ["FAKE_PID_FILE"], "w").write(str(os.getpid()))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(60)
"""
    script = write_fake_opencode(tmp_path, body)
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    pid_file = tmp_path / "pid"
    monkeypatch.setenv("FAKE_PID_FILE", str(pid_file))
    handle = launch(make_spec(), tmp_path / "t_kill")
    deadline = time.time() + 5
    while not pid_file.exists() and time.time() < deadline:
        time.sleep(0.05)
    handle.stop(grace=0.3)
    assert handle.proc.poll() is not None
    assert handle.status == "stopped"


def test_stderr_captured(monkeypatch, tmp_path):
    body = """
import sys
print("boom", file=sys.stderr, flush=True)
sys.exit(1)
"""
    script = write_fake_opencode(tmp_path, body)
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    handle = launch(make_spec(), tmp_path / "t_err")
    handle.wait()
    assert "boom" in handle.stderr_path.read_text(encoding="utf-8")
    assert handle.status == "failed"


def test_launch_with_store(monkeypatch, tmp_path):
    from ocops.store import Store

    script = write_fake_opencode(tmp_path, fixture_body())
    monkeypatch.setenv("OCOPS_OPENCODE_BIN", str(script))
    store = Store(tmp_path / "state.db")
    try:
        handle = launch(make_spec(title="Stored"), tmp_path / "t_store", store=store)
        handle.wait()
        task = store.get_task("t_store")
        assert task is not None
        assert task.status == "done"
        assert task.exit_code == 0
        assert task.title == "Stored"
        assert len(store.events("t_store")) == 3
    finally:
        store.close()


def test_parse_transcript_missing_file(tmp_path):
    path = tmp_path / "none.jsonl"
    path.write_text("not json\n\n", encoding="utf-8")
    evs = parse_transcript(path)
    assert len(evs) == 1
    assert evs[0].kind == "unknown"


def test_tool_event_fixture_parses():
    tool_fix = Path(__file__).parent / "fixtures" / "ndjson_tool_1_19_6.jsonl"
    evs = parse_transcript(tool_fix)
    assert [e.kind for e in evs] == [STEP_START, "tool.result", STEP_FINISH]
    assert evs[1].tool == "read"
    assert evs[1].args.get("filePath", "").endswith("README.md")
    assert evs[1].text and "oc-ops" in evs[1].text
    assert evs[1].session_id == evs[0].session_id
