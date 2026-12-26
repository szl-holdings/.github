#!/usr/bin/env python3
"""Offline regressions for current-run evidence, including the real July sample."""
from __future__ import annotations

import json
import pathlib
import os
import subprocess
import sys
import tempfile
import unittest

import hf_a11oy_singleton_attempt as gate

ROOT = pathlib.Path(__file__).resolve().parents[2]
HISTORICAL = ROOT / "reports/hf-estate-upgrade-latest.json"


class AttemptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.candidate = pathlib.Path(self.tmp.name) / "candidate.json"
        self.binding = {
            "controller": "a" * 40, "run_id": "51643693597", "attempt": "2",
            "expected_source": "b" * 40, "publish": True, "verifier_exit": "0",
        }
        self.fresh = {
            "schema": gate.SCHEMA, "organization": "SZLHOLDINGS",
            "generation": self.binding["controller"], "github_run_id": self.binding["run_id"],
            "github_run_attempt": self.binding["attempt"],
            "expected_github_source_sha": self.binding["expected_source"], "publish": True,
            "canonical_flagship_space": {
                "repo_id": "SZLHOLDINGS/a11oy", "sha": "c" * 40, "stage": "RUNNING",
                "expected_github_source_sha": self.binding["expected_source"],
                "private": False, "sdk": "docker", "dockerfile_present": True,
            },
            "clone_absence": {name: True for name in gate.CLONES},
            "critical_route_results": [{"path": name, "status": 200} for name in sorted(gate.ROUTES)],
            "summary": {"error": 0, "warning": 0}, "inventory_counts": {"spaces": 95},
        }

    def write(self, report: dict) -> None:
        self.candidate.write_text(json.dumps(report), encoding="utf-8")

    def result(self, **overrides):
        return gate.finalize(self.candidate, **(self.binding | overrides))

    def failure(self, reason, exit_code=2, **overrides):
        report, code = self.result(**overrides)
        self.assertEqual(code, exit_code)
        self.assertEqual(report["schema"], gate.FAILED_SCHEMA)
        self.assertEqual(report["outcome"], "FAILED")
        self.assertEqual(report["failure_reason"], reason)
        self.assertEqual(report["github_run_id"], self.binding["run_id"])
        self.assertEqual(report["github_run_attempt"], self.binding["attempt"])
        self.assertFalse(set(report) & {"inventory_counts", "clone_absence",
                                        "canonical_flagship_space", "actions"})
        return report

    def test_july_tracked_report_cannot_be_used_after_auth_failure(self):
        old = HISTORICAL.read_bytes()
        self.candidate.write_bytes(old)
        self.failure("VERIFIER_NONZERO", verifier_exit="2")
        self.assertEqual(HISTORICAL.read_bytes(), old)
        self.assertEqual(self.candidate.read_bytes(), old)

    def test_july_report_rejected_even_if_verifier_returns_zero(self):
        self.candidate.write_bytes(HISTORICAL.read_bytes())
        self.failure("REPORT_BINDING_MISMATCH")

    def test_fresh_success(self):
        self.write(self.fresh)
        report, code = self.result()
        self.assertEqual(code, 0)
        self.assertEqual(report, self.fresh | {"outcome": "SUCCEEDED", "verifier_exit": 0})

    def test_nonzero_overrides_even_current_success_bytes(self):
        self.write(self.fresh)
        self.failure("VERIFIER_NONZERO", exit_code=1, verifier_exit="1")

    def test_skipped_verifier(self):
        self.write(self.fresh)
        self.failure("VERIFIER_NOT_RUN", verifier_exit="")

    def test_early_source_failure(self):
        report = self.failure("VERIFIER_NOT_RUN", verifier_exit="", expected_source="")
        self.assertIsNone(report["expected_github_source_sha"])

    def test_missing_report(self):
        self.failure("REPORT_MISSING")

    def test_malformed_and_nonfinite_report(self):
        for malformed in ("{", "[] not JSON", '{"x":NaN}', '{"x":1e309}', '{"x":1,"x":2}'):
            with self.subTest(malformed=malformed):
                self.candidate.write_text(malformed, encoding="utf-8")
                self.failure("REPORT_INVALID")

    def test_wrong_run_attempt_source_controller_mode_schema(self):
        for key, value in (
            ("github_run_id", "2"), ("github_run_attempt", "1"), ("generation", "d"*40),
            ("expected_github_source_sha", "e"*40), ("publish", False), ("publish", 1),
            ("schema", "szl.hf-estate-upgrade-report/v1"), ("organization", "OTHER"),
        ):
            with self.subTest(key=key, value=value):
                self.write(self.fresh | {key: value})
                self.failure("REPORT_BINDING_MISMATCH")

    def test_missing_required_fields(self):
        for key in ("github_run_id", "github_run_attempt", "generation"):
            with self.subTest(key=key):
                self.write({k: v for k, v in self.fresh.items() if k != key})
                self.failure("REPORT_BINDING_MISMATCH")

    def test_failure_summary_not_success(self):
        for value in (False, 1, "0", None):
            with self.subTest(value=value):
                self.write(self.fresh | {"summary": {"error": value}})
                self.failure("REPORT_NOT_SUCCESSFUL")

    def test_canonical_mismatch(self):
        self.write(self.fresh | {"canonical_flagship_space":
                                  self.fresh["canonical_flagship_space"] | {"stage": "BUILDING"}})
        self.failure("REPORT_CANONICAL_UNVERIFIED")

    def test_incomplete_clone_or_route_check(self):
        for modified in ({"clone_absence": {}}, {"critical_route_results": []},
                         {"clone_absence": {k: 1 for k in gate.CLONES}}):
            with self.subTest(modified=modified):
                self.write(self.fresh | modified)
                self.failure("REPORT_EVIDENCE_INCOMPLETE")

    def test_invalid_exit(self):
        for value in ("0; exit", "999", "-1", "00x"):
            with self.subTest(value=value):
                self.failure("INVALID_VERIFIER_EXIT", verifier_exit=value)

    def test_cli_current_attempt_output_and_exit(self):
        self.candidate.write_bytes(HISTORICAL.read_bytes())
        output = pathlib.Path(self.tmp.name) / "report.json"
        step_output = pathlib.Path(self.tmp.name) / "step-output"
        env = os.environ.copy() | {
            "GITHUB_SHA": self.binding["controller"],
            "GITHUB_RUN_ID": self.binding["run_id"],
            "GITHUB_RUN_ATTEMPT": self.binding["attempt"],
            "GITHUB_OUTPUT": str(step_output),
        }
        cmd = [sys.executable, str(pathlib.Path(gate.__file__)),
               "--candidate", str(self.candidate), "--output", str(output),
               "--expected-source", self.binding["expected_source"],
               "--publish", "true", "--verifier-exit", "2"]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(step_output.read_text(), "exit_code=2\noutcome=FAILED\n")
        report = json.loads(output.read_text())
        self.assertEqual(report["failure_reason"], "VERIFIER_NONZERO")
        self.assertNotIn("inventory_counts", report)
        original = output.read_bytes()
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(output.read_bytes(), original)

    def test_workflow_consumes_only_adjudicated_attempt(self):
        text = (ROOT / ".github/workflows/hf-estate-upgrade.yml").read_text(encoding="utf-8")
        self.assertNotIn("hf-estate-upgrade-latest.json", text)
        self.assertIn("--candidate \"$report_dir/candidate.json\"", text)
        self.assertIn('--output "$report_dir/report.json"', text)
        helper = (ROOT / ".github/scripts/hf_a11oy_singleton_steps.py").read_text(encoding="utf-8")
        self.assertIn("hf_a11oy_singleton_steps.py manifest", text)
        self.assertIn('return manifest(report_dir(), a.expected_sha)', helper)
        self.assertIn("steps.finalize.outputs.exit_code", text)
        self.assertIn("steps.finalize.outcome == 'success'", text)
        self.assertIn("steps.manifest.outcome == 'success'", text)
        self.assertNotIn("persist-issue", text)
        self.assertNotIn('"issue"', helper)
        self.assertIn("github.run_attempt", text)


if __name__ == "__main__":
    unittest.main()
