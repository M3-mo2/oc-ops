"""Tests for the optional opencode serve HTTP client against an in-process fake server."""
from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ocops import opencode_http
from ocops.opencode_http import OpenCodeHTTP

USERNAME = "opencode"
PASSWORD = "s3cret"

DOC = {
    "openapi": "3.1.0",
    "paths": {
        "/session": {"get": {}},
        "/session/{sessionID}/message": {"get": {}},
        "/session/{sessionID}/abort": {"post": {}},
        "/session/{sessionID}/permissions": {"get": {}},
    },
}

SESSIONS = [{"id": "ses_1", "title": "demo"}]
MESSAGES = [
    {
        "info": {
            "id": "msg_1",
            "role": "assistant",
            "time": {"created": 1000, "completed": 1001},
        },
        "parts": [
            {"type": "text", "text": "hello world", "time": {"start": 1000, "end": 1005}},
            {"type": "tool", "tool": "read", "state": {"status": "completed"}},
        ],
    }
]
PERMISSIONS = [{"id": "perm_1", "sessionID": "ses_1", "type": "bash"}]


class FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, status: int, payload=None) -> None:
        body = json.dumps(payload if payload is not None else {"error": "nope"}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        state = self.server.state  # type: ignore[attr-defined]
        if not state.get("require_auth", True):
            return True
        expected = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        if self.headers.get("Authorization") == f"Basic {expected}":
            return True
        self._send(401, {"error": "unauthorized"})
        return False

    def _route(self, method: str) -> None:
        if not self._check_auth():
            return
        state = self.server.state  # type: ignore[attr-defined]
        path = self.path.split("?", 1)[0]

        if method == "GET" and state.get("doc_path") and path == state["doc_path"]:
            self._send(200, DOC)
            return

        if path in ("/session", "/session/ses_1/message", "/session/ses_1/permissions"):
            if state.get("fail"):
                self._send(500, {"error": "boom"})
                return
            if state.get("slow"):
                time.sleep(state["slow"])
            if path == "/session":
                self._send(200, SESSIONS)
            elif path.endswith("/message"):
                self._send(200, MESSAGES)
            else:
                self._send(200, PERMISSIONS)
            return

        if method == "POST" and path == "/session/ses_1/abort":
            if state.get("fail"):
                self._send(500, {"error": "boom"})
                return
            if state.get("slow"):
                time.sleep(state["slow"])
            self._send(200, {"ok": True})
            return

        self._send(404, {"error": "not found"})

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._route("POST")


@pytest.fixture
def fake_server():
    state = {"doc_path": "/doc", "fail": False, "slow": 0.0, "require_auth": True}
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
    server.daemon_threads = True
    server.state = state  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield {"url": f"http://{host}:{port}", "state": state, "server": server}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


async def test_discover_and_parse(fake_server):
    url = fake_server["url"]
    async with OpenCodeHTTP(url, password=PASSWORD) as client:
        assert client.doc_path == "/doc"
        assert client.paths["sessions"] == "/session"
        assert client.paths["messages"] == "/session/{sessionID}/message"
        assert client.paths["abort"] == "/session/{sessionID}/abort"
        assert client.paths["permissions"] == "/session/{sessionID}/permissions"

        sessions = await client.list_sessions()
        assert sessions == SESSIONS

        messages = await client.get_messages("ses_1")
        assert messages == MESSAGES

        perms = await client.permissions("ses_1")
        assert perms == PERMISSIONS

        assert await client.abort("ses_1") is True

        progress = await client.latest_progress("ses_1")
        assert progress["last_text"] == "hello world"
        assert progress["last_tool"] == "read"
        assert progress["last_ts"] == 1005


async def test_password_from_env(fake_server, monkeypatch):
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", PASSWORD)
    async with OpenCodeHTTP(fake_server["url"]) as client:
        assert await client.list_sessions() == SESSIONS


async def test_wrong_password_never_raises(fake_server):
    async with OpenCodeHTTP(fake_server["url"], password="wrong") as client:
        assert client.doc_path is None
        assert await client.list_sessions() == []
        assert await client.get_messages("ses_1") == []
        assert await client.permissions("ses_1") == []
        assert await client.abort("ses_1") is False


async def test_http_500_never_raises(fake_server):
    fake_server["state"]["fail"] = True
    async with OpenCodeHTTP(fake_server["url"], password=PASSWORD) as client:
        assert client.doc_path == "/doc"
        assert await client.list_sessions() == []
        assert await client.get_messages("ses_1") == []
        assert await client.permissions("ses_1") == []
        assert await client.abort("ses_1") is False
        assert await client.latest_progress("ses_1") == {
            "last_text": None,
            "last_tool": None,
            "last_ts": None,
        }


async def test_timeout_never_raises(fake_server):
    fake_server["state"]["slow"] = 0.4
    async with OpenCodeHTTP(fake_server["url"], password=PASSWORD, timeout=0.1) as client:
        assert client.doc_path == "/doc"
        assert await client.list_sessions() == []
        assert await client.get_messages("ses_1") == []
        assert await client.abort("ses_1") is False


async def test_doc_fallback_to_openapi_json(fake_server):
    fake_server["state"]["doc_path"] = "/openapi.json"
    async with OpenCodeHTTP(fake_server["url"], password=PASSWORD) as client:
        assert client.doc_path == "/openapi.json"
        assert await client.list_sessions() == SESSIONS


def test_probe_cli(fake_server, capsys, monkeypatch):
    monkeypatch.delenv("OPENCODE_SERVER_PASSWORD", raising=False)
    rc = opencode_http.main(
        ["probe", "--url", fake_server["url"], "--password", PASSWORD, "--timeout", "1"]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "/doc" in out
    assert "sessions: /session" in out
    assert "messages: /session/{sessionID}/message" in out
    assert "abort: /session/{sessionID}/abort" in out
