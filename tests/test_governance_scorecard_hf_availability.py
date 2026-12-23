"""The scorecard must not score vacuous PASSes over an unlisted HF estate.

Regression for the 2026-12-23 estate-governance-scorecard run: the HF org
listing returned HTTP 401, the prober honestly wrote a zero-asset report,
and the scorecard still recorded hf.public_spaces_running,
hf.governance_stamp_present and hf.license_declared as MEASURED PASS on
that empty inventory (score 32/43, unresolved=0).
"""
from __future__ import annotations

import sys
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / ".github" / "scripts" / "governance_scorecard.py"
SPEC = spec_from_file_location("governance_scorecard", MODULE_PATH)
assert SPEC and SPEC.loader
scorecard = module_from_spec(SPEC)
sys.modules[SPEC.name] = scorecard
SPEC.loader.exec_module(scorecard)


def board_findings(hf_report):
    board = scorecard.Board()
    scorecard.add_hf_findings(board, hf_report)
    return board.findings


class HfAvailabilityTests(unittest.TestCase):
    def test_unavailable_listing_is_never_a_measured_pass(self):
        # Byte-shaped like the real 2026-12-23 probe report: listing 401.
        report = {
            "schema": "szl.governance.hf_probe/v1",
            "generated_at": "2026-12-23T19:21:27Z",
            "hf_org": "SZLHOLDINGS",
            "summary": {
                "label": "UNAVAILABLE",
                "license_from_card": 0,
                "listing_status": 401,
                "missing_license": 0,
                "missing_stamp": 0,
                "private_license_unavailable": 0,
                "public_not_running": 0,
                "token_present": True,
            },
            "assets": [],
            "receipt_state": "UNSIGNED_HONEST",
        }
        findings = board_findings(report)
        by_check = {f["check"]: f for f in findings}
        self.assertEqual(len(findings), 3)
        for check in ("hf.public_spaces_running",
                      "hf.governance_stamp_present",
                      "hf.license_declared"):
            self.assertEqual(by_check[check]["state"], "UNAVAILABLE",
                             f"{check} must not pass on an unlisted estate")
            self.assertEqual(by_check[check]["label"], "UNAVAILABLE")
        board = scorecard.Board()
        scorecard.add_hf_findings(board, report)
        self.assertEqual(board.drift(), [])
        self.assertEqual(len(board.unresolved()), 3)
        score = board.score()
        # The vacuous passes must leave the measured score entirely.
        self.assertEqual(score["earned"], 0)
        self.assertEqual(score["possible"], 0)
        self.assertEqual(score["unresolved_checks"], 3)
        self.assertIn("listing_status=401", by_check["hf.public_spaces_running"]["detail"])

    def test_completed_listing_scores_measured(self):
        report = {
            "schema": "szl.governance.hf_probe/v1",
            "summary": {
                "spaces_total": 7,
                "models_total": 20,
                "datasets_total": 11,
                "spaces_public": 7,
                "public_not_running": 0,
                "public_runtime_unknown": 0,
                "public_confirmed_not_running": 0,
                "missing_stamp": 1,
                "missing_license": 0,
            },
            "assets": [],
        }
        board = scorecard.Board()
        scorecard.add_hf_findings(board, report)
        by_check = {f["check"]: f for f in board.findings}
        self.assertEqual(by_check["hf.public_spaces_running"]["state"], "PASS")
        self.assertEqual(by_check["hf.public_spaces_running"]["label"], "MEASURED")
        self.assertEqual(by_check["hf.governance_stamp_present"]["state"], "FAIL")
        self.assertEqual(by_check["hf.license_declared"]["state"], "PASS")
        self.assertEqual(len(board.unresolved()), 0)

    def test_completed_zero_space_listing_is_honest_measured_pass(self):
        report = {
            "summary": {
                "spaces_total": 0,
                "models_total": 4,
                "datasets_total": 2,
                "public_not_running": 0,
                "missing_stamp": 0,
                "missing_license": 0,
            },
            "assets": [],
        }
        board = scorecard.Board()
        scorecard.add_hf_findings(board, report)
        by_check = {f["check"]: f for f in board.findings}
        self.assertEqual(by_check["hf.public_spaces_running"]["state"], "PASS")
        self.assertEqual(by_check["hf.public_spaces_running"]["label"], "MEASURED")

    def test_partial_kind_completion_cannot_score_cross_kind_totals(self):
        # Spaces listed fine but the models listing failed: the spaces control
        # stays measured while the cross-kind stamp/license totals are
        # incomplete and must be reported as unavailable.
        report = {
            "summary": {
                "label": "UNAVAILABLE",
                "listing_status": 401,
                "spaces_total": 7,
                "spaces_public": 7,
                "public_not_running": 0,
                "missing_stamp": 0,
                "missing_license": 0,
            },
            "assets": [],
        }
        findings = board_findings(report)
        by_check = {f["check"]: f for f in findings}
        self.assertEqual(by_check["hf.public_spaces_running"]["label"], "MEASURED")
        self.assertEqual(by_check["hf.public_spaces_running"]["state"], "PASS")
        self.assertEqual(by_check["hf.governance_stamp_present"]["state"], "UNAVAILABLE")
        self.assertEqual(by_check["hf.license_declared"]["state"], "UNAVAILABLE")

    def test_absent_report_reports_all_three_unresolved(self):
        findings = board_findings(None)
        self.assertEqual(len(findings), 3)
        for f in findings:
            self.assertEqual(f["label"], "UNKNOWN")
            self.assertEqual(f["state"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
