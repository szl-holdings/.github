#!/usr/bin/env python3
"""MEGAA doctrine adopt-test harness (A1/A2/A3). PROPOSE-ONLY, inert.

Validates production doctrine artifacts and DEMONSTRATES fail-closed behavior:
a missing, malformed, stale, or mismatched receipt must FAIL, never pass.
Stdlib only. Exit 0 only if every fail-closed test passes.
"""
import json
import sys
from datetime import datetime, timedelta, timezone

STALE_DAYS = 30
SHA1_RE = r"^[0-9a-f]{40}$"
SHA256_RE = r"^[0-9a-f]{64}$"


class Fail(Exception):
    pass


def _need(d, keys):
    for k in keys:
        if k not in d or d[k] in (None, "", []):
            raise Fail("missing field: %s" % k)


def _ts_ok(ts, max_age_days=STALE_DAYS):
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        raise Fail("malformed ts_utc: %r" % ts)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - t > timedelta(days=max_age_days):
        raise Fail("stale receipt: %s older than %dd" % (ts, max_age_days))


def validate_launch_review(doc):
    """A1: launch-review.json (SRE/PRR gate)."""
    if not isinstance(doc, dict):
        raise Fail("launch-review not an object")
    _need(doc, ["unit", "slo", "capacity", "monitoring", "evals", "rollback", "evidence_links", "ts_utc"])
    _need(doc["slo"], ["target", "error_budget"])
    _need(doc["capacity"], ["proven", "load_test_ref"])
    if doc["capacity"]["proven"] is not True:
        raise Fail("capacity not proven")
    _need(doc["monitoring"], ["p95", "p99", "dashboard_ref"])
    _need(doc["evals"], ["safety_sli", "regression_ref"])
    _need(doc["rollback"], ["rehearsed", "ref"])
    if doc["rollback"]["rehearsed"] is not True:
        raise Fail("rollback not rehearsed")
    if not doc["evidence_links"]:
        raise Fail("no evidence links")
    _ts_ok(doc["ts_utc"])
    return "launch-review OK: %s" % doc["unit"]


def validate_build_receipts(lines):
    """A2: append-only build-receipts.jsonl; one-query traceability, fail-closed."""
    import re
    last_ts = None
    n = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        n += 1
        try:
            d = json.loads(line)
        except Exception:
            raise Fail("malformed jsonl record #%d" % n)
        _need(d, ["source_sha", "pr_or_change", "build_actions", "tests", "artifact_sha256", "deployment_target", "ts_utc"])
        if not re.match(SHA1_RE, str(d["source_sha"])):
            raise Fail("mismatched source_sha in record #%d" % n)
        if not re.match(SHA256_RE, str(d["artifact_sha256"])):
            raise Fail("mismatched artifact_sha256 in record #%d" % n)
        if not d["tests"]:
            raise Fail("record #%d has no test receipts" % n)
        _ts_ok(d["ts_utc"], max_age_days=365)
        if last_ts and d["ts_utc"] < last_ts:
            raise Fail("append-only violated: ts went backwards at record #%d" % n)
        last_ts = d["ts_utc"]
    if n == 0:
        raise Fail("empty build-receipts chain")
    return "build-receipts OK: %d records traced" % n


def validate_release_policy(doc):
    """A3: releases.json + SBOM/VEX policy."""
    import re
    if not isinstance(doc, dict) or "releases" not in doc or not doc["releases"]:
        raise Fail("no releases in policy")
    for r in doc["releases"]:
        _need(r, ["version", "branch", "support_eol", "api_stability", "sbom", "vex", "digest_sha256"])
        if r["branch"] not in ("feature", "production", "ltsb"):
            raise Fail("unknown branch class: %r" % r["branch"])
        if not re.match(SHA256_RE, str(r["digest_sha256"])):
            raise Fail("mismatched release digest for %s" % r["version"])
        try:
            eol = datetime.fromisoformat(str(r["support_eol"]).replace("Z", "+00:00"))
        except Exception:
            raise Fail("malformed support_eol for %s" % r["version"])
        if eol.tzinfo is None:
            eol = eol.replace(tzinfo=timezone.utc)
        if eol < datetime.now(timezone.utc):
            raise Fail("release %s past EOL" % r["version"])
    return "release-policy OK: %d releases" % len(doc["releases"])


def _self_test():
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    good_lr = {
        "unit": "szl-frontier-deck", "slo": {"target": 0.999, "error_budget": 0.01},
        "capacity": {"proven": True, "load_test_ref": "run/4471"},
        "monitoring": {"p95": 0.4, "p99": 1.1, "dashboard_ref": "dash/9"},
        "evals": {"safety_sli": 0.95, "regression_ref": "eval/reg-12"},
        "rollback": {"rehearsed": True, "ref": "drill/3"},
        "evidence_links": ["wl/commit/abc"], "ts_utc": now,
    }
    good_br = json.dumps({
        "source_sha": "a" * 40, "pr_or_change": "PR #194", "build_actions": ["build"],
        "tests": ["pytest: 61 passed"], "artifact_sha256": "b" * 64,
        "deployment_target": "hf-space/a11oy", "ts_utc": now,
    })
    good_rp = {"releases": [{
        "version": "0.2.0", "branch": "production",
        "support_eol": (datetime.now(timezone.utc) + timedelta(days=200)).isoformat()[:10],
        "api_stability": True, "sbom": "sbom.cdx.json", "vex": "vex.cdx.json",
        "digest_sha256": "c" * 64,
    }]}
    cases = [
        ("A1 valid passes", lambda: validate_launch_review(good_lr), True),
        ("A1 missing receipt fails", lambda: validate_launch_review({**good_lr, "evidence_links": []}), False),
        ("A1 unrehearsed rollback fails", lambda: validate_launch_review({**good_lr, "rollback": {"rehearsed": False, "ref": "x"}}), False),
        ("A1 stale fails", lambda: validate_launch_review({**good_lr, "ts_utc": "2026-01-01T00:00:00Z"}), False),
        ("A1 malformed fails", lambda: validate_launch_review("not-a-dict"), False),
        ("A2 valid passes", lambda: validate_build_receipts([good_br]), True),
        ("A2 malformed jsonl fails", lambda: validate_build_receipts(["{not json"]), False),
        ("A2 mismatched sha fails", lambda: validate_build_receipts([json.dumps({**json.loads(good_br), "artifact_sha256": "zz"})]), False),
        ("A2 no tests fails", lambda: validate_build_receipts([json.dumps({**json.loads(good_br), "tests": []})]), False),
        ("A3 valid passes", lambda: validate_release_policy(good_rp), True),
        ("A3 past-EOL fails", lambda: validate_release_policy({"releases": [{**good_rp["releases"][0], "support_eol": "2020-01-01"}]}), False),
        ("A3 bad digest fails", lambda: validate_release_policy({"releases": [{**good_rp["releases"][0], "digest_sha256": "nope"}]}), False),
    ]
    failures = 0
    for name, fn, expect_pass in cases:
        try:
            fn()
            ok = expect_pass
            print("PASS %-34s -> allowed" % name if expect_pass else "BUG   %-34s -> allowed" % name)
        except Fail as e:
            ok = not expect_pass
            print("PASS %-34s -> fail-closed (%s)" % (name, e) if not expect_pass else "BUG   %s wrongly failed: %s" % (name, e))
        if not ok:
            failures += 1
    return failures


if __name__ == "__main__":
    bad = _self_test()
    if bad:
        print("ADOPT_TEST: %d defect(s) - harness broken" % bad)
        sys.exit(1)
    print("ADOPT_TEST: ALL FAIL-CLOSED TESTS PASS")
