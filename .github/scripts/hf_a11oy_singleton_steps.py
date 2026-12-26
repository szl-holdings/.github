#!/usr/bin/env python3
"""Bound helper steps for .github/workflows/hf-estate-upgrade.yml.

Moves the workflow's former inline shell/Python bodies into one reviewed,
hash-pinned source so the control-plane effect boundary can declare them.
Effects: local reads/writes under the checkout and RUNNER_TEMP and the GitHub
step files; persist-issue edits/creates/reopens one deterministic issue in
GITHUB_REPOSITORY through the gh CLI (GH_TOKEN = github.token, issues:write).
credential-check only tests that HF_ORG_TOKEN is non-empty; it never prints it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

BT = chr(96)
FENCE = BT * 3
RETIRED = re.compile(
    r"hf_estate_upgrade\.py|hf_estate_canonicalize\.py|hf_estate_single_canonical_v2\.py"
    r"|select-newest-a11oy-source|duplicate_repo\("
)
# This workflow, this helper, and the regression tests intentionally contain
# retired names as negative assertions.
SELF_EXCLUDED = {"hf-estate-upgrade.yml", "hf_a11oy_singleton_steps.py"}


def executable_sources(root: Path) -> list[Path]:
    wf = [p for p in (root / ".github/workflows").glob("*.yml")
          if p.is_file() and p.name not in SELF_EXCLUDED]
    py = [p for p in (root / ".github/scripts").glob("*.py")
          if p.is_file() and not p.name.startswith("test_") and p.name not in SELF_EXCLUDED]
    return sorted(wf + py)


def contract_scan(root: Path) -> int:
    hits = []
    for path in executable_sources(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            if RETIRED.search(line):
                hits.append(f"{path.relative_to(root)}:{n}:{line.strip()}")
    for h in hits:
        print(h)
    if hits:
        print("::error::Clone migration or recreation logic still exists in executable sources.")
        return 2
    return 0


def drift_report_check(report_path: Path) -> int:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    errors = report.get("errors") or report.get("drift_errors") or []
    if errors:
        print(f"Canonical byte parity failed: {errors}")
        return 2
    print(json.dumps({"status": report.get("status") or "checker-exit-zero"}, indent=2))
    return 0


def summary(report_path: Path, finalize_outcome: str, summary_path: Path) -> int:
    with summary_path.open("a", encoding="utf-8") as out:
        out.write("## Canonical A11oy verification\n\n")
        if finalize_outcome != "success" or not report_path.exists():
            out.write("FAILED: no adjudicated report for this attempt.\n")
            return 0
        report = json.loads(report_path.read_text(encoding="utf-8"))
        out.write(f"- Current attempt: {report['github_run_id']}/{report['github_run_attempt']}\n")
        out.write(f"- Outcome: **{report['outcome']}**\n")
        if report["outcome"] != "SUCCEEDED":
            out.write(f"- Failure reason: {report['failure_reason']}\n")
            return 0
        canonical = report.get("canonical_flagship_space") or {}
        policy = report.get("singleton_policy", {})
        rows = [
            ("Space", canonical.get("repo_id", "UNKNOWN")),
            ("Hub revision", canonical.get("sha", "UNKNOWN")),
            ("Runtime", canonical.get("stage", "UNKNOWN")),
            ("GitHub source", report.get("expected_github_source_sha", "UNKNOWN")),
            ("Clone creation enabled", policy.get("clone_creation_enabled")),
            ("Clone adoption enabled", policy.get("clone_adoption_enabled")),
        ]
        for label, value in rows:
            out.write(f"- {label}: {BT}{value}{BT}\n")
        out.write("\n| Historical clone | Absent |\n|---|---|\n")
        for repo_id, absent in report.get("clone_absence", {}).items():
            out.write(f"| {BT}{repo_id}{BT} | {BT}{absent}{BT} |\n")
        out.write(f"\n{FENCE}json\n")
        out.write(json.dumps(report.get("summary", {}), indent=2))
        out.write(f"\n{FENCE}\n")
    return 0


COMPILED = [
    ".github/scripts/hf_a11oy_singleton_verify.py",
    ".github/scripts/hf_a11oy_singleton_attempt.py",
    ".github/scripts/test_hf_a11oy_singleton_attempt.py",
    ".github/scripts/test_hf_a11oy_singleton_verify.py",
    ".github/scripts/hf_module_drift_check.py",
    ".github/scripts/hf_a11oy_singleton_steps.py",
    ".github/scripts/test_hf_a11oy_singleton_steps.py",
]
TESTS = [
    ".github/scripts/test_hf_a11oy_singleton_verify.py",
    ".github/scripts/test_hf_a11oy_singleton_attempt.py",
    ".github/scripts/test_hf_a11oy_singleton_steps.py",
]
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ISSUE_MARKER = "<!-- szl-hf-single-a11oy-report -->"


def _append(var: str, line: str) -> None:
    target = os.environ.get(var)
    if not target:
        raise SystemExit(f"{var} is not set")
    with open(target, "a", encoding="utf-8") as out:
        out.write(line + "\n")


def report_dir() -> Path:
    return Path(os.environ["RUNNER_TEMP"]) / (
        f"hf-singleton-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}")


def mode() -> int:
    publish = "true"
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event == "pull_request":
        publish = "false"
    if event == "workflow_dispatch" and (os.environ.get("PUBLISH_INPUT") or "true") != "true":
        publish = "false"
    _append("GITHUB_OUTPUT", f"publish={publish}")
    return 0


def bind_source(repo: Path) -> int:
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    expected = proc.stdout.strip()
    if proc.returncode != 0 or not SHA_RE.match(expected):
        print("::error::Could not resolve exact protected A11oy main revision.")
        return 2
    _append("GITHUB_OUTPUT", f"sha={expected}")
    _append("GITHUB_ENV", f"A11OY_EXPECTED_GITHUB_SHA={expected}")
    _append("GITHUB_STEP_SUMMARY", f"Expected protected A11oy main: {BT}{expected}{BT}")
    return 0


def credential_check() -> int:
    if not os.environ.get("HF_ORG_TOKEN"):
        print("::error::No Hugging Face organization write credential is configured")
        return 2
    return 0


def contract(root: Path) -> int:
    for cmd in ([sys.executable, "-m", "py_compile", *COMPILED],
                *([sys.executable, t] for t in TESTS),
                ["git", "diff", "--check"]):
        rc = subprocess.run(cmd, cwd=root).returncode
        if rc != 0:
            print(f"::error::contract step failed: {' '.join(map(str, cmd))} (exit {rc})")
            return rc
    return contract_scan(root)


def _gh(*args: str, capture: bool = False) -> str:
    proc = subprocess.run(["gh", *args], check=True, text=True,
                          capture_output=capture)
    return proc.stdout if capture else ""


def persist_issue(report: Path, title: str, outcome: str, expected_sha: str) -> int:
    if not report.is_file():
        raise SystemExit(f"missing adjudicated report: {report}")
    repo = os.environ["GITHUB_REPOSITORY"]
    run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    body = "\n".join([
        ISSUE_MARKER,
        "# Single governed A11oy Space",
        "",
        f"- Current attempt outcome: **{outcome}** (attempt {os.environ['GITHUB_RUN_ATTEMPT']})",
        "",
        f"- Run: {run_url}",
        f"- Verifier revision: {BT}{os.environ['GITHUB_SHA']}{BT}",
        f"- Expected A11oy source: {BT}{expected_sha}{BT}",
        "",
        f"{FENCE}json",
        report.read_text(encoding="utf-8").rstrip("\n"),
        FENCE,
        "",
    ])
    body_file = report.parent / "issue.md"
    body_file.write_text(body, encoding="utf-8")
    listed = json.loads(_gh("issue", "list", "--repo", repo, "--state", "all",
                            "--search", f"{title} in:title", "--json", "number,title",
                            capture=True) or "[]")
    numbers = [str(i["number"]) for i in listed if i.get("title") == title]
    if numbers:
        number = numbers[0]
        _gh("issue", "edit", number, "--repo", repo, "--body-file", str(body_file))
        state = _gh("issue", "view", number, "--repo", repo, "--json", "state", "--jq", ".state",
                    capture=True).strip()
        if outcome == "FAILED" and state == "CLOSED":
            _gh("issue", "reopen", number, "--repo", repo)
    else:
        _gh("issue", "create", "--repo", repo, "--title", title, "--body-file", str(body_file))
    return 0


def enforce(exit_code: str, outcome: str) -> int:
    code = exit_code.strip()
    if outcome != "success" or not code:
        code = "2"
    try:
        value = int(code)
    except ValueError:
        value = 2
    if value != 0:
        print(f"::error::Canonical-A11oy verification failed with exit {value}")
        return value
    print("Canonical A11oy is current, byte-aligned, public, Docker-backed, RUNNING, "
          "route-verified, and clone-free.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="hf-estate-upgrade bound steps")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("contract-scan")
    c.add_argument("--root", type=Path, default=Path("."))
    d = sub.add_parser("drift-report-check")
    d.add_argument("--report", type=Path, required=True)
    s = sub.add_parser("summary")
    s.add_argument("--report", type=Path, required=True)
    s.add_argument("--finalize-outcome", default=os.environ.get("FINALIZE_OUTCOME", ""))
    s.add_argument("--summary-out", type=Path,
                   default=Path(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull)))
    sub.add_parser("mode")
    b = sub.add_parser("bind-source")
    b.add_argument("--repo", type=Path, required=True)
    sub.add_parser("credential-check")
    k = sub.add_parser("contract")
    k.add_argument("--root", type=Path, default=Path("."))
    i = sub.add_parser("persist-issue")
    i.add_argument("--title", default=os.environ.get("REPORT_ISSUE_TITLE", ""))
    i.add_argument("--outcome", default=os.environ.get("ATTEMPT_OUTCOME", ""))
    i.add_argument("--expected-sha", default=os.environ.get("EXPECTED_SHA", ""))
    e = sub.add_parser("enforce")
    e.add_argument("--exit-code", default=os.environ.get("FINALIZE_EXIT", ""))
    e.add_argument("--outcome", default=os.environ.get("FINALIZE_OUTCOME", ""))
    a = parser.parse_args(argv)
    if a.cmd == "mode":
        return mode()
    if a.cmd == "bind-source":
        return bind_source(a.repo)
    if a.cmd == "credential-check":
        return credential_check()
    if a.cmd == "contract":
        return contract(a.root)
    if a.cmd == "persist-issue":
        if not a.title:
            raise SystemExit("REPORT_ISSUE_TITLE is required")
        return persist_issue(report_dir() / "report.json", a.title, a.outcome, a.expected_sha)
    if a.cmd == "enforce":
        return enforce(a.exit_code, a.outcome)
    if a.cmd == "contract-scan":
        return contract_scan(a.root)
    if a.cmd == "drift-report-check":
        return drift_report_check(a.report)
    return summary(a.report, a.finalize_outcome, a.summary_out)


if __name__ == "__main__":
    sys.exit(main())
