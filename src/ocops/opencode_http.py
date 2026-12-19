"""Optional async HTTP client for a running ``opencode serve`` (v1.19.x).

The server exposes an OpenAPI document (``/doc``, ``/openapi.json`` or ``/api/doc``).
We discover it first and derive the session/message/permission/abort paths from the
document instead of guessing endpoints. Every method is defensive: timeouts are short
and no exception is ever raised into a handler.

Run the probe helper against a live server to see the paths it found::

    python -m ocops.opencode_http probe --url http://127.0.0.1:4096 \
        --password "$OPENCODE_SERVER_PASSWORD"
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
from typing import Any, Self
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

DOC_CANDIDATES = ("/doc", "/openapi.json", "/api/doc")
ROLES = ("sessions", "messages", "permissions", "abort")
DEFAULT_TIMEOUT = 5.0

_PARAM_RE = re.compile(r"\{[^}]+\}")
_HAS_PARAM_RE = re.compile(r"/\{[^}]+\}")


def _classify_paths(paths: dict[str, Any]) -> dict[str, str]:
    """Map OpenAPI path templates to the four roles we use. Never raises."""
    found: dict[str, str] = {}
    global_permissions: str | None = None
    for raw_path in paths:
        if not isinstance(raw_path, str):
            continue
        path = raw_path if raw_path.startswith("/") else "/" + raw_path
        low = path.lower().rstrip("/") or "/"
        has_param = bool(_HAS_PARAM_RE.search(low))
        if low.endswith("/abort") and has_param and "abort" not in found:
            found["abort"] = path
        elif low.endswith(("/message", "/messages")) and has_param:
            found.setdefault("messages", path)
        elif "permission" in low:
            if has_param:
                found.setdefault("permissions", path)
            else:
                global_permissions = global_permissions or path
        elif re.search(r"(^|/)sessions?$", low) and not has_param:
            found.setdefault("sessions", path)
    if "permissions" not in found and global_permissions:
        found["permissions"] = global_permissions
    return {role: found[role] for role in ROLES if role in found}


def _as_list(data: Any, keys: tuple[str, ...]) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _iter_parts(message: Any):
    if not isinstance(message, dict):
        return
    parts = message.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict):
                yield part
        return
    part = message.get("part")
    if isinstance(part, dict):
        yield part
        return
    yield message


def _progress_from_messages(messages: list[Any]) -> dict[str, Any]:
    last_text: str | None = None
    last_tool: str | None = None
    last_ts: int | None = None

    def bump(ts: int | None) -> None:
        nonlocal last_ts
        if ts is None:
            return
        last_ts = ts if last_ts is None else max(last_ts, ts)

    for message in messages:
        if not isinstance(message, dict):
            continue
        info = message.get("info") if isinstance(message.get("info"), dict) else {}
        role = info.get("role") or message.get("role")
        if isinstance(role, str) and role.lower() == "user":
            continue
        msg_time = info.get("time") if isinstance(info.get("time"), dict) else {}
        msg_ts = (
            _as_int(message.get("timestamp"))
            or _as_int(message.get("ts"))
            or _as_int(msg_time.get("completed"))
            or _as_int(msg_time.get("created"))
        )
        bump(msg_ts)
        for part in _iter_parts(message):
            ptype = str(part.get("type") or "").lower()
            ptime = part.get("time") if isinstance(part.get("time"), dict) else {}
            bump(
                _as_int(part.get("timestamp"))
                or _as_int(ptime.get("end"))
                or _as_int(ptime.get("start"))
                or msg_ts
            )
            if ptype == "text" or ("text" in part and ptype not in ("reasoning", "thinking")):
                text = part.get("text")
                if isinstance(text, str) and text:
                    last_text = text
            if ptype == "tool" or "tool" in part:
                tool = part.get("tool") or part.get("name")
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                if not tool:
                    tool = state.get("tool")
                if isinstance(tool, str) and tool:
                    last_tool = tool

    return {"last_text": last_text, "last_tool": last_tool, "last_ts": last_ts}


def _format_path(template: str, session_id: str) -> str:
    encoded = quote(session_id, safe="")
    return _PARAM_RE.sub(lambda _m: encoded, template, count=1)


class OpenCodeHTTP:
    """Async client for ``opencode serve`` with OpenAPI discovery."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:4096",
        password: str | None = None,
        username: str = "opencode",
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_base = self.base_url
        self.username = username
        self.password = password if password is not None else os.environ.get("OPENCODE_SERVER_PASSWORD")
        self.timeout = timeout
        self.doc_path: str | None = None
        self.doc: dict[str, Any] | None = None
        self.paths: dict[str, str] = {}
        self._discovered: bool | None = None
        self._client: httpx.AsyncClient | None = None

    # ---- lifecycle
    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            auth = httpx.BasicAuth(self.username, self.password) if self.password else None
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                auth=auth,
                timeout=httpx.Timeout(self.timeout),
                headers={"Accept": "application/json"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:  # noqa: BLE001
                logger.debug("closing opencode client failed: %s", exc)
            self._client = None

    async def __aenter__(self) -> Self:
        await self.discover()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ---- discovery
    async def discover(self) -> bool:
        if self._discovered is not None:
            return self._discovered
        self._discovered = False
        client = self._get_client()
        for candidate in DOC_CANDIDATES:
            try:
                resp = await client.get(candidate)
            except Exception as exc:  # noqa: BLE001
                logger.debug("opencode doc probe %s failed: %s", candidate, exc)
                continue
            if resp.status_code != 200:
                logger.debug("opencode doc probe %s -> HTTP %s", candidate, resp.status_code)
                continue
            try:
                doc = resp.json()
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict):
                continue
            self.doc_path = candidate
            self.doc = doc
            self.paths = _classify_paths(doc["paths"])
            self._resolve_api_base(candidate, doc["paths"])
            self._discovered = True
            logger.info(
                "opencode OpenAPI discovered at %s (paths: %s)",
                candidate,
                ", ".join(f"{k}={v}" for k, v in self.paths.items()) or "none",
            )
            return True
        logger.warning("opencode OpenAPI document not found on %s", self.base_url)
        return False

    def _resolve_api_base(self, doc_path: str, spec_paths: dict[str, Any]) -> None:
        prefix = doc_path.rsplit("/", 1)[0] if doc_path.count("/") > 1 else ""
        if not prefix:
            self.api_base = self.base_url
            return
        if self.base_url.endswith(prefix):
            self.api_base = self.base_url
            return
        spec_names = [p for p in spec_paths if isinstance(p, str)]
        if spec_names and all(p.startswith(prefix + "/") or p == prefix for p in spec_names):
            self.api_base = self.base_url
        else:
            self.api_base = self.base_url + prefix

    async def _ensure(self) -> bool:
        if self._discovered is None:
            return await self.discover()
        return bool(self._discovered)

    def _path(self, role: str) -> str | None:
        return self.paths.get(role)

    async def _request(
        self, method: str, path: str, *, json_body: Any = None
    ) -> tuple[bool, Any]:
        try:
            client = self._get_client()
            url = self.api_base + path
            resp = await client.request(method, url, json=json_body)
            if resp.status_code >= 400:
                logger.debug("opencode %s %s -> HTTP %s", method, path, resp.status_code)
                return False, None
            try:
                return True, resp.json()
            except ValueError:
                return True, None
        except Exception as exc:  # noqa: BLE001
            logger.debug("opencode %s %s failed: %s", method, path, exc)
            return False, None

    # ---- API
    async def list_sessions(self) -> list[Any]:
        try:
            if not await self._ensure():
                return []
            path = self._path("sessions")
            if not path:
                return []
            ok, data = await self._request("GET", path)
            if not ok:
                return []
            return _as_list(data, ("data", "sessions", "items"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("list_sessions failed: %s", exc)
            return []

    async def get_messages(self, session_id: str) -> list[Any]:
        try:
            if not await self._ensure() or not session_id:
                return []
            template = self._path("messages")
            if not template:
                return []
            ok, data = await self._request("GET", _format_path(template, session_id))
            if not ok:
                return []
            return _as_list(data, ("data", "messages", "items"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("get_messages failed: %s", exc)
            return []

    async def abort(self, session_id: str) -> bool:
        try:
            if not await self._ensure() or not session_id:
                return False
            template = self._path("abort")
            if not template:
                return False
            ok, _data = await self._request("POST", _format_path(template, session_id))
            return bool(ok)
        except Exception as exc:  # noqa: BLE001
            logger.debug("abort failed: %s", exc)
            return False

    async def permissions(self, session_id: str) -> list[Any]:
        try:
            if not await self._ensure():
                return []
            template = self._path("permissions")
            if not template:
                return []
            is_session_path = bool(_PARAM_RE.search(template))
            path = _format_path(template, session_id) if is_session_path and session_id else template
            ok, data = await self._request("GET", path)
            if not ok:
                return []
            items = _as_list(data, ("data", "permissions", "items"))
            if not is_session_path and session_id:
                items = [
                    item
                    for item in items
                    if not isinstance(item, dict)
                    or item.get("sessionID") in (None, session_id)
                ]
            return items
        except Exception as exc:  # noqa: BLE001
            logger.debug("permissions failed: %s", exc)
            return []

    async def latest_progress(self, session_id: str) -> dict[str, Any]:
        empty: dict[str, Any] = {"last_text": None, "last_tool": None, "last_ts": None}
        try:
            messages = await self.get_messages(session_id)
            if not messages:
                return empty
            return _progress_from_messages(messages)
        except Exception as exc:  # noqa: BLE001
            logger.debug("latest_progress failed: %s", exc)
            return empty


# ---- probe CLI
async def _probe(args: argparse.Namespace) -> int:
    async with OpenCodeHTTP(
        base_url=args.url,
        password=args.password,
        username=args.username,
        timeout=args.timeout,
    ) as client:
        print(f"url: {args.url}")
        print(f"openapi: {client.doc_path or '-'}")
        for role in ROLES:
            print(f"{role}: {client.paths.get(role) or '-'}")
        return 0 if client.doc_path else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ocops.opencode_http")
    sub = parser.add_subparsers(dest="cmd", required=True)
    probe = sub.add_parser("probe", help="discover and print opencode serve API paths")
    probe.add_argument("--url", default="http://127.0.0.1:4096")
    probe.add_argument("--username", default="opencode")
    probe.add_argument("--password", default=None)
    probe.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "probe":
        return asyncio.run(_probe(args))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
