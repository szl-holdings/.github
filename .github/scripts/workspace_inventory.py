#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Read-only census of agent workspaces on one host (szl.workspace-inventory/v1).

Lists each direct child of the given roots, plus git checkouts nested up to
three levels down, with its git origin (credentials stripped), HEAD, dirty
count and newest file time. Writes nothing except the optional --output file.
It observes copies; GitHub ``main`` stays the only source of truth for code.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SCHEMA = "szl.workspace-inventory/v1"
CRED = re.compile(r"^(https?://)[^/@]+@")
MAX_FILES_SCANNED = 20000


def _git(path: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                              timeout=15, env={**os.environ, "GIT_TERMINAL_PROMPT": "0",
                                               "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def repo_slug(url: str | None) -> str | None:
    if not url:
        return None
    url = CRED.sub(r"\1", url.strip())
    match = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else url


def newest_mtime(path: Path) -> str | None:
    newest, seen = 0.0, 0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__")]
        for name in filenames:
            seen += 1
            if seen > MAX_FILES_SCANNED:
                break
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                continue
        if seen > MAX_FILES_SCANNED:
            break
    if not newest:
        return None
    return datetime.fromtimestamp(newest, timezone.utc).strftime("%Y-%m-%d")


def describe(path: Path) -> dict:
    top = _git(path, "rev-parse", "--show-toplevel")
    is_root = top is not None and Path(top).resolve() == path.resolve()
    row = {"path": str(path), "kind": "checkout" if is_root else "folder",
           "newest_file": newest_mtime(path)}
    if is_root:
        status = _git(path, "status", "--porcelain")
        row.update({"repo": repo_slug(_git(path, "remote", "get-url", "origin")),
                    "head": _git(path, "rev-parse", "HEAD"),
                    "branch": _git(path, "rev-parse", "--abbrev-ref", "HEAD"),
                    "dirty_paths": None if status is None else len(status.splitlines()),
                    "unpushed_commits": _count(_git(path, "rev-list", "--count", "--branches",
                                                    "--not", "--remotes"))})
    return row


def _count(value: str | None) -> int | None:
    return int(value) if value is not None and value.isdigit() else None


def nested_checkouts(root: Path, depth: int = 3) -> list[Path]:
    found = []
    for dirpath, dirnames, _ in os.walk(root):
        rel_depth = len(Path(dirpath).relative_to(root).parts)
        if ".git" in dirnames and rel_depth >= 2:
            found.append(Path(dirpath))
        if rel_depth >= depth:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules")]
    return found


def collect(roots: list[Path], host: str) -> dict:
    rows, seen = [], set()
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
            rows.append(describe(child))
            seen.add(child.resolve())
        for nested in nested_checkouts(root):
            if nested.resolve() not in seen:
                rows.append(describe(nested))
                seen.add(nested.resolve())
    by_repo = defaultdict(list)
    no_github = []
    for row in rows:
        if row["kind"] != "checkout":
            continue
        if row.get("repo") and re.fullmatch(r"[^/\s]+/[^/\s]+", row["repo"]):
            by_repo[row["repo"]].append(row)
        else:
            no_github.append(row["path"])
    duplicates = {repo: {"checkouts": len(items),
                         "distinct_heads": len({i.get("head") for i in items}),
                         "dirty_checkouts": sum(1 for i in items if i.get("dirty_paths")),
                         "paths": sorted(i["path"] for i in items)}
                  for repo, items in sorted(by_repo.items()) if len(items) > 1}
    return {"schema": SCHEMA, "host": host, "roots": [str(r) for r in roots],
            "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")
            .replace("+00:00", "Z"),
            "summary": {"entries": len(rows),
                        "checkouts": sum(1 for r in rows if r["kind"] == "checkout"),
                        "folders": sum(1 for r in rows if r["kind"] == "folder"),
                        "repos_with_duplicate_checkouts": len(duplicates),
                        "checkouts_without_github_origin": len(no_github),
                        "dirty_checkouts": sum(1 for r in rows if r.get("dirty_paths")),
                        "checkouts_with_unpushed_commits":
                            sum(1 for r in rows if r.get("unpushed_commits"))},
            "duplicate_checkouts": duplicates, "without_github_origin": sorted(no_github),
            "entries": rows,
            "scope": "READ_ONLY_OBSERVATION_NOT_AUTHORITY"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--host", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = collect(args.roots, args.host)
    text = json.dumps(report, indent=1, sort_keys=True)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
        print(json.dumps(report["summary"], sort_keys=True))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
