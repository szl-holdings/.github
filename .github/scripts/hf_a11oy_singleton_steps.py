#!/usr/bin/env python3
"""Bound helper steps for .github/workflows/hf-estate-upgrade.yml.

Moves the workflow's former inline shell/Python bodies into one reviewed,
hash-pinned source so the control-plane effect boundary can declare them.
Effects: local reads/writes under the checkout and RUNNER_TEMP and the GitHub
step files only. fetch-a11oy performs one anonymous, credential-free read of the
public canonical A11oy repository and pins the exact protected main SHA; there
is no GitHub write path (the former issue mirror was removed so the workflow
needs only contents: read). manifest binds run id, run attempt, verifier SHA,
expected source SHA and the sha256 of every evidence file into the payload.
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


def drift(repo_root: Path, expected_sha: str, report: Path) -> int:
    """Run the byte-parity check against the pinned A11oy tree.

    The allowlist is data inside the fetched A11oy tree (repo_root), resolved
    at runtime so it is never mistaken for a file of this repository.
    """
    if not SHA_RE.match(expected_sha or ""):
        print("::error::No pinned A11oy revision for the parity check.")
        return 2
    report.parent.mkdir(parents=True, exist_ok=True)
    allow = repo_root / ".github" / "hf-module-drift-allow.json"
    checker = Path(__file__).resolve().with_name("hf_module_drift_check.py")
    cmd = [sys.executable, str(checker), "--repo-root", str(repo_root),
           "--github-repo", "szl-holdings/a11oy", "--hf-repo", "SZLHOLDINGS/a11oy",
           "--github-ref", expected_sha, "--hf-ref", "main",
           "--allow", str(allow), "--report-out", str(report)]
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        print(f"::error::Canonical byte parity checker failed (exit {rc}).")
        return rc
    return drift_report_check(report)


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
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
A11OY_REMOTE = "https://github.com/szl-holdings/a11oy.git"
EVIDENCE_ARTIFACT = "hf-canonical-a11oy-evidence"
MANIFEST_SCHEMA = "szl.hf-canonical-a11oy.evidence-manifest.v1"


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
    # Test suites are invoked directly by the workflow so the repository
    # contract verifier can see their execution path.
    for cmd in ([sys.executable, "-m", "py_compile", *COMPILED],
                ["git", "diff", "--check"]):
        rc = subprocess.run(cmd, cwd=root).returncode
        if rc != 0:
            print(f"::error::contract step failed: {' '.join(map(str, cmd))} (exit {rc})")
            return rc
    return contract_scan(root)


def _git(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ASKPASS": "true"}
    env.pop("GITHUB_TOKEN", None)
    env.pop("GH_TOKEN", None)
    return subprocess.run(["git", "-c", "credential.helper=", *args], cwd=cwd, env=env,
                          capture_output=True, text=True)


def fetch_source(dest: Path, remote: str = A11OY_REMOTE) -> int:
    """Anonymously fetch the exact protected-main revision of canonical A11oy.

    Fails closed when the destination is not empty (no stale-tree reuse), when
    main cannot be resolved to one 40-hex SHA, or when main moves between the
    ls-remote pin and the fetch. No credential is ever presented.
    """
    if dest.exists() and any(dest.iterdir()):
        print(f"::error::A11oy source destination is not empty: {dest}")
        return 2
    ls = _git(["ls-remote", "--exit-code", remote, "refs/heads/main"])
    lines = [ln.split("\t") for ln in ls.stdout.splitlines() if ln.strip()]
    if ls.returncode != 0 or len(lines) != 1 or lines[0][1:] != ["refs/heads/main"] \
            or not SHA_RE.match(lines[0][0]):
        print("::error::Could not pin exact protected A11oy main revision.")
        return 2
    pinned = lines[0][0]
    dest.mkdir(parents=True, exist_ok=True)
    for args in (["init", "-q", str(dest)],
                 ["-C", str(dest), "fetch", "--no-tags", "-q", remote,
                  "+refs/heads/main:refs/remotes/origin/main"]):
        if _git(args).returncode != 0:
            print("::error::A11oy source fetch failed.")
            return 2
    fetched = _git(["-C", str(dest), "rev-parse", "refs/remotes/origin/main"]).stdout.strip()
    if fetched != pinned:
        print("::error::A11oy main moved between pin and fetch; refusing a mixed source.")
        return 2
    if _git(["-C", str(dest), "checkout", "-q", "--detach", pinned]).returncode != 0:
        print("::error::Could not check out pinned A11oy revision.")
        return 2
    head = _git(["-C", str(dest), "rev-parse", "HEAD"]).stdout.strip()
    if head != pinned:
        print("::error::Checked-out A11oy revision does not match the pin.")
        return 2
    return 0


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(rdir: Path, expected_sha: str) -> int:
    """Bind this attempt's evidence into an immutable in-payload manifest.

    The artifact name is static; run id, attempt, verifier SHA, expected
    source SHA and per-file sha256 live inside the payload, so any replay of an
    older attempt's files is detectable from the bytes alone.
    """
    report_path = rdir / "report.json"
    if not report_path.is_file():
        print("::error::missing adjudicated report; no manifest for this attempt.")
        return 2
    report = json.loads(report_path.read_text(encoding="utf-8"))
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    if str(report.get("github_run_id")) != run_id or str(report.get("github_run_attempt")) != attempt:
        print("::error::report run/attempt does not match the current attempt.")
        return 2
    if not SHA_RE.match(expected_sha or "") or report.get("expected_github_source_sha") != expected_sha:
        print("::error::report source binding does not match the pinned A11oy revision.")
        return 2
    files = {}
    for name in ("report.json", "drift.json"):
        p = rdir / name
        files[name] = {"sha256": _sha256(p), "bytes": p.stat().st_size} if p.is_file() else None
    payload = {
        "schema": MANIFEST_SCHEMA,
        "artifact": EVIDENCE_ARTIFACT,
        "github_repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "github_run_id": run_id,
        "github_run_attempt": attempt,
        "github_sha": os.environ.get("GITHUB_SHA", ""),
        "expected_github_source_sha": expected_sha,
        "outcome": report.get("outcome"),
        "files": files,
    }
    out = rdir / "evidence-manifest.json"
    if out.exists():
        print("::error::evidence manifest already exists for this attempt; refusing overwrite.")
        return 2
    data = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    out.write_text(data, encoding="utf-8")
    digest = _sha256(out)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(f"- Evidence manifest sha256: {BT}{digest}{BT} "
                     f"(run {run_id} attempt {attempt})\n")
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
    dr = sub.add_parser("drift")
    dr.add_argument("--repo-root", type=Path, required=True)
    dr.add_argument("--expected-sha", default=os.environ.get("EXPECTED_SHA", ""))
    f = sub.add_parser("fetch-a11oy")
    f.add_argument("--dest", type=Path, required=True)
    m = sub.add_parser("manifest")
    m.add_argument("--expected-sha", default=os.environ.get("EXPECTED_SHA", ""))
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
    if a.cmd == "drift":
        return drift(a.repo_root, a.expected_sha, report_dir() / "drift.json")
    if a.cmd == "fetch-a11oy":
        return fetch_source(a.dest)
    if a.cmd == "manifest":
        return manifest(report_dir(), a.expected_sha)
    if a.cmd == "enforce":
        return enforce(a.exit_code, a.outcome)
    if a.cmd == "contract-scan":
        return contract_scan(a.root)
    if a.cmd == "drift-report-check":
        return drift_report_check(a.report)
    return summary(a.report, a.finalize_outcome, a.summary_out)


if __name__ == "__main__":
    sys.exit(main())
