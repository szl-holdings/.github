"""Fail-closed regression tests for Hub inventory, pagination and scorecard reads."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".github" / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


prober = load("hf_space_prober")
scorecard = load("governance_scorecard")


class HubReadHonestyTests(unittest.TestCase):
    def test_non_200_never_becomes_empty_success(self):
        with patch.object(prober, "list_repos", return_value=([], 401, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": 0, "listing_rows": 0})):
            rows, summary = prober.probe("models", "SZLHOLDINGS", None, False)
        self.assertEqual(rows, [])
        self.assertEqual(summary["listing_status"], 401)
        self.assertFalse(summary["listing_complete"])

    def test_unexpected_empty_org_is_unavailable(self):
        with patch.object(prober, "list_repos", return_value=([], 200, {
                "label": "MEASURED", "listing_complete": True,
                "listing_pages": 1, "listing_rows": 0})):
            rows, summary = prober.probe("models", "SZLHOLDINGS", None, False)
        self.assertEqual(rows, [])
        self.assertFalse(summary["listing_complete"])
        self.assertIn("unexpected empty", summary["listing_error"])

    def test_listing_follows_same_origin_next_cursor(self):
        second = "https://huggingface.co/api/models?cursor=opaque"
        responses = [([{"id": "SZLHOLDINGS/one"}], 200, {"Link": f'<{second}>; rel="next"'}),
                     ([{"id": "SZLHOLDINGS/two"}], 200, {})]
        def fake_get(_url, _token, raw=False, headers_out=None):
            body, status, headers = responses.pop(0)
            if headers_out is not None:
                headers_out.update(headers)
            return body, status

        with patch.object(prober, "hub_get", side_effect=fake_get) as get:
            rows, status, coverage = prober.list_repos("models", "SZLHOLDINGS", "token")
        self.assertEqual(status, 200)
        self.assertEqual(len(rows), 2)
        self.assertTrue(coverage["listing_complete"])
        self.assertEqual(coverage["listing_pages"], 2)
        self.assertEqual(get.call_args_list[1].args[0], second)

    def test_off_origin_or_looping_cursor_fails_closed(self):
        def one_page(_url, _token, raw=False, headers_out=None):
            if headers_out is not None:
                headers_out.update(headers)
            return [{"id": "x"}], 200

        headers = {"Link": '<https://example.invalid/api/models>; rel="next"'}
        with patch.object(prober, "hub_get", side_effect=one_page):
            _, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertFalse(coverage["listing_complete"])
        self.assertIn("unsafe Hub pagination origin", coverage["listing_error"])
        headers = {"Link": '<https://huggingface.co/api/models?cursor=same>; rel="next"'}
        with patch.object(prober, "hub_get", side_effect=one_page):
            _, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertFalse(coverage["listing_complete"])

    def test_401_artifact_cannot_award_three_measured_hf_scores(self):
        artifact = {"assets": [], "summary": {
            "label": "UNAVAILABLE", "listing_status": 401, "token_present": True,
            "missing_license": 0, "missing_stamp": 0, "public_not_running": 0}}
        board = scorecard.Board()
        scorecard.audit_hf_report(board, artifact)
        self.assertEqual(len(board.findings), 3)
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE for row in board.findings))
        self.assertEqual(board.score()["measured_checks"], 0)

    def test_complete_nonempty_healthy_report_scores(self):
        coverage = {kind: {"listing_complete": True, "listing_rows": 1}
                    for kind in ("spaces", "models", "datasets")}
        report = {"summary": {
            "listing_complete": True, "read_coverage": coverage, "cards_checked": True,
            "public_not_running": 0, "missing_stamp": 0, "missing_license": 0,
            "spaces_card_unreadable": 0, "models_card_unreadable": 0,
            "datasets_card_unreadable": 0}}
        board = scorecard.Board()
        self.assertTrue(scorecard.audit_hf_report(board, report))
        self.assertEqual(board.score()["measured_checks"], 4)
        self.assertFalse(board.drift())

    def test_unreadable_cards_fail_even_with_zero_legacy_counts(self):
        coverage = {kind: {"listing_complete": True, "listing_rows": 1}
                    for kind in ("spaces", "models", "datasets")}
        report = {"summary": {
            "listing_complete": True, "read_coverage": coverage, "cards_checked": True,
            "public_not_running": 0, "missing_stamp": 0, "missing_license": 0,
            "spaces_card_unreadable": 0, "models_card_unreadable": 1,
            "datasets_card_unreadable": 0}}
        board = scorecard.Board()
        scorecard.audit_hf_report(board, report)
        self.assertIn("hf.card_read_coverage", {row["check"] for row in board.drift()})
        card_scores = {row["check"]: row for row in board.findings
                       if row["check"] in ("hf.governance_stamp_present", "hf.license_declared")}
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE
                            for row in card_scores.values()))

    def test_skipped_cards_cannot_score_stamp_or_license(self):
        coverage = {kind: {"listing_complete": True, "listing_rows": 1}
                    for kind in ("spaces", "models", "datasets")}
        report = {"summary": {
            "listing_complete": True, "read_coverage": coverage, "cards_checked": False,
            "public_not_running": 0}}
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        card_rows = [row for row in board.findings if row["check"] != "hf.public_spaces_running"]
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE for row in card_rows))
        self.assertEqual(board.score()["measured_checks"], 1)

    def test_skip_cards_main_does_not_manufacture_card_counters(self):
        assets = [{"id": "SZLHOLDINGS/one", "private": False,
                   "cardData": {"license": "apache-2.0"}}]
        with tempfile.TemporaryDirectory() as directory, patch.object(
                prober, "list_repos", return_value=(assets, 200, {
                    "label": "MEASURED", "listing_complete": True,
                    "listing_pages": 1, "listing_rows": 1})):
            out = Path(directory) / "hf.json"
            argv = ["hf_space_prober.py", "--skip-cards", "--dry-run",
                    "--out-json", str(out), "--out-md", str(Path(directory) / "hf.md")]
            with patch.object(sys, "argv", argv):
                self.assertEqual(prober.main(), 0)
            summary = json.loads(out.read_text())["summary"]
            self.assertFalse(summary["cards_checked"])
            self.assertNotIn("missing_stamp", summary)

    def test_main_writes_failure_evidence_and_exits_nonzero_for_401(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                prober, "list_repos", return_value=([], 401, {
                    "label": "UNAVAILABLE", "listing_complete": False,
                    "listing_pages": 0, "listing_rows": 0})):
            out = Path(directory) / "hf.json"
            argv = ["hf_space_prober.py", "--skip-cards", "--out-json", str(out),
                    "--out-md", str(Path(directory) / "hf.md")]
            with patch.object(sys, "argv", argv):
                self.assertEqual(prober.main(), 1)
            summary = json.loads(out.read_text())["summary"]
            self.assertEqual(summary["read_state"], "UNAVAILABLE")
            self.assertFalse(summary["listing_complete"])
            self.assertNotIn("missing_stamp", summary)
            self.assertNotIn("public_not_running", summary)

    def test_scorecard_strict_unknown_exits_nonzero_for_failed_hf_report(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                scorecard, "audit_org"), patch.object(
                scorecard, "audit_repos", return_value={"repos_total": 1}), patch.dict(
                os.environ, {"SCORECARD_TOKEN": "test-only"}):
            bad = Path(directory) / "bad.json"
            bad.write_text(json.dumps({"summary": {
                "listing_complete": False, "read_coverage": {}}}))
            argv = ["governance_scorecard.py", "--hf-report", str(bad),
                    "--strict-unknown", "--out-json", str(Path(directory) / "gh.json"),
                    "--out-md", str(Path(directory) / "gh.md")]
            with patch.object(sys, "argv", argv):
                self.assertEqual(scorecard.main(), 1)


if __name__ == "__main__":
    unittest.main()
