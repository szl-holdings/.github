#!/usr/bin/env python3
"""Estate Spaces watchdog: keep-awake ping plus restart repair for org Spaces.

Doctrine: fail-closed, measured truth, receipts, never manufacture green.
Kimi-estate-ops advisory (2026-11-30) incorporated: HEAD keep-awake pings,
inter-restart pacing, 429/5xx backoff, hourly cadence, ping failures fail
the run.

Exit codes:
  0  every public Space was RUNNING (and pinged OK) or repaired to RUNNING / BUILDING
  1  any Space remains non-RUNNING, or transport errors, or ping failures
  2  configuration error (missing Hugging Face token)

The watchdog records the exact per-Space state before and after any action.
It never reports success for a Space it could not read back.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

TOKEN_KEYS = ("HF_WRITE_TOKEN", "HF_ORG_TOKEN", "HF_ORG_TOKEN1", "HF_TOKEN")
CALL_SLEEP_SECONDS = 1.0
RESTART_SPACING_SECONDS = 30
RETRY_BACKOFF = (5, 15, 45)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
RESTART_POLL_ATTEMPTS = 6
RESTART_POLL_WAIT_SECONDS = 10
ACCEPTABLE_POST_RESTART = {"RUNNING", "BUILDING"}
HF_API = "https://huggingface.co"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_token() -> str:
    for key in TOKEN_KEYS:
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    return ""


class HfError(Exception):
    """A measured transport or API failure. Never swallowed."""


def _send(request, timeout: int, label: str):
    last_error = None
    for attempt, wait in enumerate((0,) + RETRY_BACKOFF):
        if attempt:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_STATUS and attempt < len(RETRY_BACKOFF):
                last_error = f"HTTP {exc.code} (retryable)"
                continue
            return exc.code, exc.read()
        except Exception as exc:  # transport failure, DNS, timeout
            last_error = str(exc)
    raise HfError(f"{label}: {last_error or 'unreachable'}")


def http_get(url: str, token: str, timeout: int = 60):
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": "Bearer " + token,
            "User-Agent": "estate-spaces-watchdog/1.1",
        },
    )
    return _send(request, timeout, f"GET {url}")


def http_post(url: str, token: str, timeout: int = 60):
    request = urllib.request.Request(
        url,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "User-Agent": "estate-spaces-watchdog/1.1",
        },
    )
    return _send(request, timeout, f"POST {url}")


def list_public_spaces(org: str, token: str) -> list:
    status, raw = http_get(f"{HF_API}/api/spaces?author={org}&limit=1000", token)
    if status != 200:
        raise HfError(f"list spaces HTTP {status}")
    spaces = json.loads(raw.decode("utf-8"))
    public = []
    for space in spaces:
        repo_id = space.get("id") or ""
        if repo_id == f"{org}/README":
            continue
        if space.get("private"):
            continue
        public.append(space)
    return public


def space_stage(repo_id: str, token: str) -> str:
    status, raw = http_get(f"{HF_API}/api/spaces/{repo_id}", token)
    if status != 200:
        raise HfError(f"detail {repo_id} HTTP {status}")
    detail = json.loads(raw.decode("utf-8"))
    runtime = detail.get("runtime") or {}
    return str(runtime.get("stage") or "UNKNOWN")


def space_url(repo_id: str) -> str:
    owner, name = repo_id.split("/", 1)
    slug = re.sub(r"[^a-z0-9-]+", "-", f"{owner}-{name}".lower()).strip("-")
    return f"https://{slug}.hf.space"


def ping(url: str) -> tuple:
    """Keep-awake request: HEAD first, GET fallback for servers that do not
    implement HEAD (measured 2026-11-30: 5 estate Spaces answer HEAD with 501).
    Returns (status, method); status 0 means transport failure."""
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, "HEAD"
    except urllib.error.HTTPError as exc:
        if exc.code not in (405, 501):
            return exc.code, "HEAD"
    except Exception:
        pass  # transport failure on HEAD; retry with GET
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, "GET"
    except urllib.error.HTTPError as exc:
        return exc.code, "GET"
    except Exception:
        return 0, "GET"


def restart(repo_id: str, token: str) -> int:
    status, _ = http_post(f"{HF_API}/api/spaces/{repo_id}/restart", token)
    if status not in (200, 201, 202):
        raise HfError(f"restart {repo_id} HTTP {status}")
    return status


def write_receipt(path: str, receipt: dict) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(receipt, handle, indent=1)
        handle.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=os.environ.get("HF_ORG", "SZLHOLDINGS"))
    parser.add_argument("--receipt", default="reports/spaces-watchdog/spaces-watchdog.json")
    parser.add_argument("--max-restarts", type=int, default=10,
                        help="fail-closed safety cap on restart calls per run")
    args = parser.parse_args()

    token = resolve_token()
    if not token:
        print("FATAL: no token in " + "/".join(TOKEN_KEYS), file=sys.stderr)
        return 2

    receipt = {
        "generated_at": now_iso(),
        "org": args.org,
        "spaces_total": 0,
        "running": 0,
        "pinged": 0,
        "ping_failures": 0,
        "repaired": 0,
        "restart_pending_build": [],
        "still_not_running": [],
        "ping_failed_spaces": [],
        "errors": [],
        "per_space": [],
    }

    try:
        spaces = list_public_spaces(args.org, token)
    except HfError as exc:
        receipt["errors"].append(str(exc))
        receipt["exit_code"] = 1
        write_receipt(args.receipt, receipt)
        print(json.dumps(receipt, indent=1))
        return 1

    receipt["spaces_total"] = len(spaces)
    restarts = 0

    for space in spaces:
        repo_id = space.get("id")
        if not repo_id:
            continue
        entry = {"repo_id": repo_id, "stage_before": None, "action": None, "stage_after": None}
        try:
            entry["stage_before"] = space_stage(repo_id, token)
        except HfError as exc:
            receipt["errors"].append(str(exc))
            receipt["per_space"].append(entry)
            continue
        time.sleep(CALL_SLEEP_SECONDS)

        if entry["stage_before"] == "RUNNING":
            receipt["running"] += 1
            status, method = ping(space_url(repo_id))
            entry["action"] = "ping"
            entry["ping_status"] = status
            entry["ping_method"] = method
            if 200 <= status < 500:
                receipt["pinged"] += 1
            else:
                receipt["ping_failures"] += 1
                receipt["ping_failed_spaces"].append(f"{repo_id}:{status}")
        else:
            if restarts >= args.max_restarts:
                receipt["still_not_running"].append(repo_id)
                entry["action"] = "restart-capped"
            else:
                if restarts:
                    time.sleep(RESTART_SPACING_SECONDS)
                restarts += 1
                entry["action"] = "restart"
                try:
                    restart(repo_id, token)
                    for _ in range(RESTART_POLL_ATTEMPTS):
                        time.sleep(RESTART_POLL_WAIT_SECONDS)
                        stage = space_stage(repo_id, token)
                        if stage in ACCEPTABLE_POST_RESTART:
                            entry["stage_after"] = stage
                            break
                    if entry["stage_after"] == "RUNNING":
                        receipt["repaired"] += 1
                    elif entry["stage_after"] == "BUILDING":
                        receipt["restart_pending_build"].append(repo_id)
                    else:
                        receipt["still_not_running"].append(repo_id)
                except HfError as exc:
                    receipt["errors"].append(str(exc))
                    receipt["still_not_running"].append(repo_id)
            time.sleep(CALL_SLEEP_SECONDS)
        receipt["per_space"].append(entry)

    failed = bool(receipt["still_not_running"]) or bool(receipt["errors"]) or bool(receipt["ping_failures"])
    receipt["exit_code"] = 1 if failed else 0
    write_receipt(args.receipt, receipt)
    print(json.dumps(receipt, indent=1))
    return receipt["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
