#!/usr/bin/env python3
"""Adjudicate one CI attempt without importing Hub clients or using credentials."""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "szl.hf-a11oy-singleton-report/v1"
FAILED_SCHEMA = "szl.hf-a11oy-singleton-attempt-failure/v1"
SHA = re.compile(r"[0-9a-f]{40}")
POSITIVE_ID = re.compile(r"[1-9][0-9]*")
CLONES = {f"SZLHOLDINGS/a11oy-clone-{i}" for i in range(1, 5)}
ROUTES = {"/", "/api/a11oy/readyz", "/api/build-info",
          "/api/a11oy/v1/brain/capabilities", "/holographic"}


def unique_keys(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value: str) -> Any:
    raise ValueError("non-finite JSON constant")



def finalize(candidate: Path, *, controller: str, run_id: str, attempt: str,
             expected_source: str, publish: bool, verifier_exit: str) -> tuple[dict[str, Any], int]:
    """Never present a candidate as current unless execution and bindings agree."""
    if not SHA.fullmatch(controller) or not POSITIVE_ID.fullmatch(run_id) or not POSITIVE_ID.fullmatch(attempt):
        raise ValueError("invalid trusted GitHub attempt identity")
    binding = {
        "generation": controller,
        "github_run_id": run_id,
        "github_run_attempt": attempt,
        "expected_github_source_sha": expected_source if SHA.fullmatch(expected_source) else None,
        "publish": publish,
    }

    def failed(reason: str, code: int = 2) -> tuple[dict[str, Any], int]:
        return ({
            "schema": FAILED_SCHEMA,
            **binding,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "outcome": "FAILED",
            "failure_reason": reason,
            "verifier_exit": code,
        }, code)

    if not verifier_exit:
        return failed("VERIFIER_NOT_RUN")
    if not verifier_exit.isascii() or not verifier_exit.isdecimal() or len(verifier_exit) > 3:
        return failed("INVALID_VERIFIER_EXIT")
    code = int(verifier_exit)
    if not 0 <= code <= 255:
        return failed("INVALID_VERIFIER_EXIT")
    if code:
        # An old or partial success candidate is never evidence for a failed execution.
        return failed("VERIFIER_NONZERO", code)
    if binding["expected_github_source_sha"] is None:
        return failed("EXPECTED_SOURCE_UNAVAILABLE")
    try:
        report = json.loads(candidate.read_text(encoding="utf-8"),
                            object_pairs_hook=unique_keys, parse_constant=reject_constant)
        # JSON exponent overflow can parse as Infinity without parse_constant.
        json.dumps(report, allow_nan=False)
    except FileNotFoundError:
        return failed("REPORT_MISSING")
    except (OSError, UnicodeError, ValueError):
        return failed("REPORT_INVALID")
    if (not isinstance(report, dict) or report.get("schema") != SCHEMA
            or report.get("organization") != "SZLHOLDINGS"
            or any(report.get(key) != value for key, value in binding.items())
            or report.get("publish") is not publish):
        return failed("REPORT_BINDING_MISMATCH")
    summary = report.get("summary")
    if (not isinstance(summary, dict) or type(summary.get("error")) is not int
            or summary["error"] != 0):
        return failed("REPORT_NOT_SUCCESSFUL")
    canonical = report.get("canonical_flagship_space")
    if (not isinstance(canonical, dict) or canonical.get("repo_id") != "SZLHOLDINGS/a11oy"
            or canonical.get("expected_github_source_sha") != expected_source
            or canonical.get("stage") != "RUNNING"
            or canonical.get("private") is not False or canonical.get("sdk") != "docker"
            or canonical.get("dockerfile_present") is not True
            or not isinstance(canonical.get("sha"), str) or not SHA.fullmatch(canonical["sha"])):
        return failed("REPORT_CANONICAL_UNVERIFIED")
    absence = report.get("clone_absence")
    routes = report.get("critical_route_results")
    if (not isinstance(absence, dict) or set(absence) != CLONES
            or any(value is not True for value in absence.values())
            or not isinstance(routes, list) or len(routes) != len(ROUTES)
            or any(not isinstance(row, dict) or not isinstance(row.get("path"), str)
                   or type(row.get("status")) is not int or row["status"] != 200 for row in routes)
            or {row["path"] for row in routes} != ROUTES):
        return failed("REPORT_EVIDENCE_INCOMPLETE")
    # This is an attempt receipt, not independent verification of the live observations.
    return {**report, "outcome": "SUCCEEDED", "verifier_exit": 0}, 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--expected-source", default="")
    parser.add_argument("--publish", choices=("true", "false"), required=True)
    parser.add_argument("--verifier-exit", default="")
    args = parser.parse_args()
    report, code = finalize(
        args.candidate, controller=os.environ["GITHUB_SHA"],
        run_id=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"],
        expected_source=args.expected_source, publish=args.publish == "true",
        verifier_exit=args.verifier_exit,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as out:
        out.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        out.write(f"exit_code={code}\n")
        out.write(f"outcome={report['outcome']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
