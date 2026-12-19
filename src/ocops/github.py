"""GitHub PR and CI status via the ``gh`` CLI or the GitHub REST API."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import Any

import httpx

API_BASE = "https://api.github.com"
TIMEOUT_S = 10


def _check_bucket(item: Any) -> str:
    if not isinstance(item, dict):
        return "pending"
    conclusion = str(item.get("conclusion") or "").strip().lower()
    state = str(item.get("state") or "").strip().lower()
    status = str(item.get("status") or "").strip().lower()

    if conclusion in ("success", "successful", "neutral", "skipped"):
        return "success"
    if conclusion in (
        "failure",
        "failed",
        "cancelled",
        "canceled",
        "timed_out",
        "action_required",
        "startup_failure",
        "error",
    ):
        return "failure"

    for value in (state, status):
        if value in ("success", "successful"):
            return "success"
        if value in ("failure", "failed", "error"):
            return "failure"
    return "pending"


def _build(number: Any, url: Any, state: Any, rollup: Any) -> dict[str, Any] | None:
    if number is None:
        return None
    checks = {"success": 0, "failure": 0, "pending": 0}
    if isinstance(rollup, list):
        for item in rollup:
            checks[_check_bucket(item)] += 1
    try:
        pr_number = int(number)
    except (TypeError, ValueError):
        return None
    return {
        "pr": pr_number,
        "url": url,
        "state": state,
        "checks": checks,
    }


def _via_gh(repo: str, branch: str) -> dict[str, Any] | None:
    exe = shutil.which("gh")
    if not exe:
        return None
    cmd = [
        exe,
        "pr",
        "view",
        branch,
        "--repo",
        repo,
        "--json",
        "number,url,state,statusCheckRollup",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return _build(
        data.get("number"),
        data.get("url"),
        data.get("state"),
        data.get("statusCheckRollup"),
    )


def _via_rest(repo: str, branch: str) -> dict[str, Any] | None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        return None
    owner = repo.split("/", 1)[0] if "/" in repo else ""
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        with httpx.Client(timeout=TIMEOUT_S, headers=headers) as client:
            resp = client.get(
                f"{API_BASE}/repos/{repo}/pulls",
                params={"state": "all", "head": f"{owner}:{branch}", "per_page": 1},
            )
            if resp.status_code != 200:
                return None
            pulls = resp.json()
            if not isinstance(pulls, list) or not pulls:
                return None
            pr = pulls[0]
            if not isinstance(pr, dict):
                return None
            number = pr.get("number")
            url = pr.get("html_url")
            state = pr.get("state")
            sha = (pr.get("head") or {}).get("sha") if isinstance(pr.get("head"), dict) else None

            rollup: list[dict[str, Any]] = []
            if sha:
                checks_resp = client.get(
                    f"{API_BASE}/repos/{repo}/commits/{sha}/check-runs",
                    params={"per_page": 100},
                )
                if checks_resp.status_code == 200:
                    payload = checks_resp.json()
                    if isinstance(payload, dict):
                        for item in payload.get("check_runs") or []:
                            rollup.append(
                                {
                                    "status": item.get("status"),
                                    "conclusion": item.get("conclusion"),
                                }
                            )
                status_resp = client.get(
                    f"{API_BASE}/repos/{repo}/commits/{sha}/status",
                    params={"per_page": 100},
                )
                if status_resp.status_code == 200:
                    payload = status_resp.json()
                    if isinstance(payload, dict):
                        for item in payload.get("statuses") or []:
                            rollup.append({"state": item.get("state")})
            return _build(number, url, state, rollup)
    except Exception:  # noqa: BLE001 - contract is to never raise
        return None


def pr_status(repo: str, branch: str) -> dict[str, Any] | None:
    """Return PR + check summary for ``branch`` in ``repo``; ``None`` if unknown."""
    if not repo or not branch:
        return None
    try:
        result = _via_gh(repo, branch)
        if result is not None:
            return result
        return _via_rest(repo, branch)
    except Exception:  # noqa: BLE001 - contract is to never raise
        return None


def ci_summary(repo: str, branch: str) -> dict[str, Any] | None:
    """Return the CI/PR summary using the same probe as :func:`pr_status`."""
    return pr_status(repo, branch)
