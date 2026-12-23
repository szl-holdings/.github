#!/usr/bin/env python3
"""Behavioural tests for repo_hygiene_check. Plain asserts, no pytest dependency."""

import json
import tempfile
from pathlib import Path

import repo_hygiene_check as gate

POLICY = {
    "schema": "szl.repo-policy/v1",
    "tiers": {
        "product-service": {"required_files": ["README.md", "LICENSE", "CODEOWNERS"],
                            "require_tests": True},
        "library/package": {"required_files": ["README.md"]},
        "mirror/stub": {"required_files": []},
    },
    "exempt_tiers": ["mirror/stub"],
}

FULL = {"repo": "ok", "tier": "product-service", "archived": False, "needs_review": False,
        "readme": True, "license": True, "codeowners": True, "security": True,
        "contributing": True, "ci": True, "tests": True}


def run(**overrides):
    row = dict(FULL)
    row.update(overrides)
    return gate.evaluate(row, POLICY)


def test_archived_never_fails():
    row = run(archived=True, license=False, tests=False)
    assert row["status"] == "SKIP" and row["reason"] == "archived", row


def test_unknown_tier_fails():
    row = run(tier="UNKNOWN")
    assert row["status"] == "FAIL" and row["reason"] == "unclassified tier", row


def test_tier_absent_from_policy_fails():
    row = run(tier="brand-new-tier")
    assert row["status"] == "FAIL" and row["reason"] == "tier not in policy", row


def test_exempt_tier_skips():
    row = run(tier="mirror/stub", readme=False)
    assert row["status"] == "SKIP" and row["reason"] == "exempt tier", row


def test_clean_row_passes():
    row = run()
    assert row["status"] == "PASS" and row["evidence"] == [], row


def test_missing_artefact_fails_with_evidence():
    row = run(codeowners=False, tests=False)
    assert row["status"] == "FAIL", row
    assert row["evidence"] == ["CODEOWNERS", "tests"], row


def test_needs_review_warns_but_keeps_evidence():
    row = run(needs_review=True, license=False)
    assert row["status"] == "WARN", row
    assert row["evidence"] == ["LICENSE"], row


def test_unevaluated_requirement_is_reported_not_assumed():
    policy = {"schema": "x", "tiers": {"t": {"require_manifest": True}}}
    row = gate.evaluate({"repo": "r", "tier": "t"}, policy)
    assert row.get("unevaluated") == ["require_manifest"], row
    assert row["status"] == "PASS", row


def test_checkout_probe_sees_files_and_ci():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "README.md").write_text("x", encoding="utf-8")
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / ".github" / "workflows" / "ci.yml").write_text("on: push", encoding="utf-8")
        (root / "tests").mkdir()
        flags = gate.probe_checkout(root)
        assert flags["README.md"] is True and flags["ci"] is True and flags["tests"] is True, flags
        row = gate.evaluate_checkout(root, "r", "product-service", POLICY)
        assert row["status"] == "FAIL", row
        assert row["evidence"] == ["CODEOWNERS", "LICENSE"], row


def test_report_is_deterministic_and_sorted():
    rows = [gate.evaluate({"repo": n, "tier": "library/package", "readme": True}, POLICY)
            for n in ("zeta", "alpha")]
    ordered = sorted(rows, key=lambda r: r["repo"])
    assert [r["repo"] for r in ordered] == ["alpha", "zeta"], ordered
    again = gate.evaluate({"repo": "alpha", "tier": "library/package", "readme": True}, POLICY)
    assert json.dumps(again, sort_keys=True) == json.dumps(rows[1], sort_keys=True), again


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
            else:
                print(f"ok   {name}")
    raise SystemExit(1 if failures else 0)
