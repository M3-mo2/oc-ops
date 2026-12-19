from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from ocops import github


def _write_fake_gh(directory: Path, body: str) -> Path:
    script = directory / "gh"
    script.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def test_pr_status_and_ci_summary_via_gh(tmp_path, monkeypatch):
    payload = {
        "number": 12,
        "url": "https://github.com/o/r/pull/12",
        "state": "OPEN",
        "statusCheckRollup": [
            {"status": "COMPLETED", "conclusion": "SUCCESS"},
            {"status": "COMPLETED", "conclusion": "FAILURE"},
            {"status": "IN_PROGRESS", "conclusion": None},
            {"state": "PENDING"},
        ],
    }
    _write_fake_gh(tmp_path, f"print({json.dumps(json.dumps(payload))})\n")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))

    result = github.pr_status("o/r", "feature")
    assert result == {
        "pr": 12,
        "url": "https://github.com/o/r/pull/12",
        "state": "OPEN",
        "checks": {"success": 1, "failure": 1, "pending": 2},
    }
    assert github.ci_summary("o/r", "feature") == result


def test_pr_status_returns_none_on_gh_failure(tmp_path, monkeypatch):
    _write_fake_gh(tmp_path, "raise SystemExit(2)\n")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    assert github.pr_status("o/r", "missing") is None
    assert github.ci_summary("o/r", "missing") is None


def test_pr_status_without_gh_or_token_returns_none(tmp_path, monkeypatch):
    empty = tmp_path / "bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    assert github.pr_status("o/r", "feature") is None


def test_pr_status_rest_fallback(monkeypatch):
    class FakeResp:
        def __init__(self, status_code: int, data):
            self.status_code = status_code
            self._data = data

        def json(self):
            return self._data

    seen: list[str] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.headers = kwargs.get("headers", {})

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str, params=None):
            seen.append(url)
            if url.endswith("/pulls"):
                return FakeResp(
                    200,
                    [{"number": 5, "html_url": "https://x/5", "state": "open", "head": {"sha": "abc"}}],
                )
            if url.endswith("/check-runs"):
                return FakeResp(
                    200,
                    {
                        "check_runs": [
                            {"status": "completed", "conclusion": "success"},
                            {"status": "in_progress", "conclusion": None},
                        ]
                    },
                )
            if url.endswith("/status"):
                return FakeResp(200, {"statuses": [{"state": "failure"}]})
            return FakeResp(404, {})

    monkeypatch.setattr(github.shutil, "which", lambda _name: None)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(github.httpx, "Client", FakeClient)

    result = github.pr_status("o/r", "feature")
    assert result == {
        "pr": 5,
        "url": "https://x/5",
        "state": "open",
        "checks": {"success": 1, "failure": 1, "pending": 1},
    }
    assert any(url.endswith("/pulls") for url in seen)


def test_pr_status_never_raises_on_timeout(monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda _name: "/usr/bin/gh")

    def boom(*args, **kwargs):
        raise github.subprocess.TimeoutExpired(cmd="gh", timeout=10)

    monkeypatch.setattr(github.subprocess, "run", boom)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert github.pr_status("o/r", "feature") is None
