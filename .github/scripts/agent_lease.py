#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""One writer per repo branch: atomic agent leases stored as git refs.

A lease is an orphan commit (empty tree) whose message is the lease JSON, held
at ``refs/leases/<repo>/<branch-slug>`` in a lease store (a git remote).
Creation uses ``git push --force-with-lease=<ref>:`` which the server applies
only if the ref does not exist, so two agents can never both win a claim.
Takeover of an expired lease and release are compare-and-swap on the exact
commit the caller read. Leases are coordination, not authorization: holding
one grants no permission the writer did not already have. UNSIGNED.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys

SCHEMA = "szl.agent-lease/v1"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,199}$")
FIELD = re.compile(r"^[\x20-\x7e]{1,200}$")
MAX_TTL_MINUTES = 24 * 60


class LeaseError(Exception):
    def __init__(self, code: str, detail: dict | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail or {}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def ref_for(repo: str, branch: str) -> str:
    if not NAME.match(repo) or ".." in repo:
        raise LeaseError("INVALID_REPO")
    if not BRANCH.match(branch) or ".." in branch or branch.endswith((".", "/", ".lock")) \
            or "//" in branch or "--" in branch:
        raise LeaseError("INVALID_BRANCH")
    return f"refs/leases/{repo}/{branch.replace('/', '--')}"


def _git(store: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    # Inherit the caller's environment so its git credential helper still works.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
           "GIT_AUTHOR_NAME": "agent-lease", "GIT_AUTHOR_EMAIL": "lease@invalid",
           "GIT_COMMITTER_NAME": "agent-lease", "GIT_COMMITTER_EMAIL": "lease@invalid"}
    proc = subprocess.run(["git", "-C", store, *args], capture_output=True, text=True,
                          env=env, timeout=60)
    if check and proc.returncode != 0:
        raise LeaseError("GIT_FAILED", {"args": args[:2], "stderr": proc.stderr.strip()[-300:]})
    return proc


def read(store: str, remote: str, ref: str) -> tuple[str, dict] | None:
    out = _git(store, "ls-remote", remote, ref).stdout.split()
    if not out:
        return None
    sha = out[0]
    _git(store, "fetch", "-q", "--no-tags", remote, f"+{ref}:refs/lease-cache/{sha}")
    message = _git(store, "cat-file", "commit", sha).stdout.split("\n\n", 1)[1]
    try:
        lease = json.loads(message)
    except ValueError as exc:
        raise LeaseError("LEASE_UNPARSEABLE", {"sha": sha}) from exc
    if lease.get("schema") != SCHEMA:
        raise LeaseError("LEASE_SCHEMA_MISMATCH", {"sha": sha})
    return sha, lease


def _expired(lease: dict, now: datetime) -> bool:
    try:
        return datetime.fromisoformat(lease["expires_at"].replace("Z", "+00:00")) <= now
    except (KeyError, ValueError, AttributeError):
        return True


def _push(store: str, remote: str, ref: str, new: str, expect: str) -> bool:
    proc = _git(store, "push", "--porcelain", f"--force-with-lease={ref}:{expect}", remote,
                f"{new}:{ref}" if new else f":{ref}", check=False)
    return proc.returncode == 0


def claim(store: str, remote: str, *, repo: str, branch: str, task: str, writer: str,
          host: str, ttl_minutes: int, reviewer: str = "", now: datetime | None = None) -> dict:
    for label, value in (("task", task), ("writer", writer), ("host", host)):
        if not FIELD.match(value):
            raise LeaseError(f"INVALID_{label.upper()}")
    if reviewer and not FIELD.match(reviewer):
        raise LeaseError("INVALID_REVIEWER")
    if reviewer and reviewer == writer:
        raise LeaseError("REVIEWER_MUST_DIFFER_FROM_WRITER")
    if not 1 <= ttl_minutes <= MAX_TTL_MINUTES:
        raise LeaseError("INVALID_TTL")
    now = now or _now()
    ref = ref_for(repo, branch)
    lease = {"schema": SCHEMA, "repo": repo, "branch": branch, "task_id": task,
             "writer": writer, "host": host, "reviewer": reviewer or None,
             "claimed_at": _iso(now), "expires_at": _iso(now + timedelta(minutes=ttl_minutes)),
             "signed": "UNSIGNED"}
    body = json.dumps(lease, sort_keys=True)
    sha = _git(store, "commit-tree", EMPTY_TREE, "-m", body).stdout.strip()
    if _push(store, remote, ref, sha, ""):
        return {"status": "CLAIMED", "ref": ref, "sha": sha, "lease": lease}
    current = read(store, remote, ref)
    if current is None:
        raise LeaseError("CLAIM_RACE_RETRY", {"ref": ref})
    old_sha, held = current
    if held.get("task_id") == task and held.get("writer") == writer:
        if _push(store, remote, ref, sha, old_sha):
            return {"status": "RENEWED", "ref": ref, "sha": sha, "lease": lease}
        raise LeaseError("CLAIM_RACE_RETRY", {"ref": ref})
    if not _expired(held, now):
        raise LeaseError("HELD", {"ref": ref, "holder": held})
    if _push(store, remote, ref, sha, old_sha):
        return {"status": "TOOK_OVER_EXPIRED", "ref": ref, "sha": sha, "lease": lease,
                "previous": held}
    raise LeaseError("CLAIM_RACE_RETRY", {"ref": ref})


def release(store: str, remote: str, *, repo: str, branch: str, task: str, writer: str) -> dict:
    ref = ref_for(repo, branch)
    current = read(store, remote, ref)
    if current is None:
        return {"status": "NOT_HELD", "ref": ref}
    sha, held = current
    if held.get("task_id") != task or held.get("writer") != writer:
        raise LeaseError("NOT_LEASE_HOLDER", {"ref": ref, "holder": held})
    if not _push(store, remote, ref, "", sha):
        raise LeaseError("RELEASE_RACE_RETRY", {"ref": ref})
    return {"status": "RELEASED", "ref": ref, "previous": held}


def list_leases(store: str, remote: str, now: datetime | None = None) -> list[dict]:
    now = now or _now()
    rows = []
    for line in _git(store, "ls-remote", remote, "refs/leases/*").stdout.splitlines():
        sha, ref = line.split("\t", 1)
        current = read(store, remote, ref)
        if current:
            rows.append({"ref": ref, "sha": sha, "expired": _expired(current[1], now),
                         **current[1]})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", required=True, help="local git repo used for objects")
    parser.add_argument("--remote", default="origin", help="lease store remote or URL")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("claim", "release", "check"):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True)
        p.add_argument("--branch", required=True)
        if name != "check":
            p.add_argument("--task", required=True)
            p.add_argument("--writer", required=True)
        if name == "claim":
            p.add_argument("--host", required=True)
            p.add_argument("--ttl-minutes", type=int, default=120)
            p.add_argument("--reviewer", default="")
    sub.add_parser("list")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "claim":
            result = claim(args.store, args.remote, repo=args.repo, branch=args.branch,
                           task=args.task, writer=args.writer, host=args.host,
                           ttl_minutes=args.ttl_minutes, reviewer=args.reviewer)
        elif args.cmd == "release":
            result = release(args.store, args.remote, repo=args.repo, branch=args.branch,
                             task=args.task, writer=args.writer)
        elif args.cmd == "check":
            ref = ref_for(args.repo, args.branch)
            current = read(args.store, args.remote, ref)
            result = ({"status": "FREE", "ref": ref} if current is None else
                      {"status": "EXPIRED" if _expired(current[1], _now()) else "HELD",
                       "ref": ref, "sha": current[0], "lease": current[1]})
        else:
            result = {"status": "LISTED", "leases": list_leases(args.store, args.remote)}
    except LeaseError as exc:
        print(json.dumps({"status": exc.code, **exc.detail}, sort_keys=True))
        return 3 if exc.code == "HELD" else 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
