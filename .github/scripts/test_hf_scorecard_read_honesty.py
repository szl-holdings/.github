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

ROOT = Path(__file__).resolve().parents[2]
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


def healthy_asset(kind: str) -> dict:
    row = {
        "repo_id": f"SZLHOLDINGS/{kind}-one", "kind": kind, "private": False,
        "license": "apache-2.0", "license_source": "index", "label": "MEASURED",
        "card_label": "MEASURED", "card_bytes": 100, "has_stamp": True,
        "has_backlink": True,
    }
    if kind == "spaces":
        row.update(stage="RUNNING", hardware="cpu-basic", sdk="docker", running=True,
                   public_and_running=True, runtime_detail_status=200)
    return row


def healthy_report() -> dict:
    assets = [healthy_asset(kind) for kind in ("spaces", "models", "datasets")]
    coverage = {kind: {"listing_complete": True, "listing_rows": 1}
                for kind in ("spaces", "models", "datasets")}
    summary = {
        "listing_complete": True, "read_coverage": coverage, "cards_checked": True,
        "authentication": {"label": "MEASURED", "verified": True,
                           "http_status": 200, "organization_role": "read"},
        "public_not_running": 0, "public_runtime_unknown": 0,
        "public_runtime_unavailable": 0, "public_runtime_unproven": 0,
        "public_confirmed_not_running": 0,
        "missing_stamp": 0, "missing_license": 0,
        "private_license_unavailable": 0, "license_from_card": 0,
    }
    for kind in ("spaces", "models", "datasets"):
        summary.update({
            f"{kind}_total": 1, f"{kind}_missing_stamp": 0,
            f"{kind}_missing_backlink": 0, f"{kind}_card_unreadable": 0,
            f"{kind}_missing_license": 0, f"{kind}_private_license_unavailable": 0,
            f"{kind}_license_from_card": 0,
        })
    return {"summary": summary, "assets": assets}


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
        responses = [([{"id": "SZLHOLDINGS/one", "private": False}], 200, {"Link": f'<{second}>; rel="next"'}),
                     ([{"id": "SZLHOLDINGS/two", "private": False}], 200, {})]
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

    def test_extended_link_parameters_and_combined_relations_follow_cursor(self):
        second = "https://huggingface.co/api/models?cursor=opaque"
        responses = [([{"id": "SZLHOLDINGS/one", "private": False}], 200, {
            "Link": f'<https://huggingface.co/api/models?cursor=old>; rel="prev", '
                    f'<{second}>; type="application/json"; rel="alternate next"'}),
                     ([{"id": "SZLHOLDINGS/two", "private": False}], 200, {})]
        def fake_get(_url, _token, raw=False, headers_out=None):
            body, status, headers = responses.pop(0)
            if headers_out is not None:
                headers_out.update(headers)
            return body, status
        with patch.object(prober, "hub_get", side_effect=fake_get):
            rows, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertEqual(len(rows), 2)
        self.assertTrue(coverage["listing_complete"])
        self.assertEqual(coverage["listing_pages"], 2)

    def test_authenticated_organization_coverage_is_explicit(self):
        for body, status, verified in (
                (None, 401, False),
                ({"orgs": []}, 200, False),
                ({"orgs": [{"name": "szlholdings", "roleInOrg": "read"}]}, 200, True),
                ({"orgs": [{"name": "SZLHOLDINGS"}]}, 200, False),
        ):
            with self.subTest(status=status, verified=verified), patch.object(
                    prober, "hub_get", return_value=(body, status)):
                auth = prober.organization_auth("SZLHOLDINGS", "test-only")
                self.assertEqual(auth["verified"], verified)
                self.assertNotIn("name", auth)
        missing = prober.organization_auth("SZLHOLDINGS", None)
        self.assertFalse(missing["verified"])

    def test_public_listing_without_identity_cannot_be_complete(self):
        assets = [{"id": "SZLHOLDINGS/one", "private": False,
                   "cardData": {"license": "apache-2.0"}}]
        with tempfile.TemporaryDirectory() as directory, patch.object(
                prober, "list_repos", return_value=(assets, 200, {
                    "label": "MEASURED", "listing_complete": True,
                    "listing_pages": 1, "listing_rows": 1})), patch.object(
                prober, "organization_auth", return_value={
                    "label": "UNAVAILABLE", "verified": False,
                    "detail": "no HF organization credential supplied"}):
            out = Path(directory) / "hf.json"
            argv = ["hf_space_prober.py", "--skip-cards", "--out-json", str(out),
                    "--out-md", str(Path(directory) / "hf.md")]
            with patch.object(sys, "argv", argv):
                self.assertEqual(prober.main(), 1)
            summary = json.loads(out.read_text())["summary"]
            self.assertTrue(summary["listing_complete"])
            self.assertEqual(summary["read_state"], "UNAVAILABLE")
        report = healthy_report()
        report["summary"].pop("authentication")
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        self.assertEqual(board.score()["measured_checks"], 0)

    def test_off_origin_redirect_cannot_receive_hub_authorization(self):
        handler = prober.HubRedirectHandler()
        with self.assertRaises(prober.urllib.error.URLError):
            handler.redirect_request(None, None, 302, "Found", {},
                                     "https://example.invalid/collect")
        destination = handler.redirect_request
        self.assertTrue(callable(destination))
        self.assertEqual(prober.hub_get("https://example.invalid/api/models", "secret"), (None, 0))

    def test_malformed_nested_asset_and_empty_card_fail_closed(self):
        with patch.object(prober, "list_repos", return_value=([
                {"id": "SZLHOLDINGS/bad", "cardData": []}], 200, {
                    "label": "MEASURED", "listing_complete": True,
                    "listing_pages": 1, "listing_rows": 1})):
            rows, summary = prober.probe("models", "SZLHOLDINGS", None, False)
        self.assertEqual(rows, [])
        self.assertFalse(summary["listing_complete"])
        with patch.object(prober, "hub_get", return_value=("   ", 200)):
            self.assertEqual(prober.card_text("models", "SZLHOLDINGS/empty", None)[1], "UNKNOWN")
        with patch.object(prober, "hub_get", return_value=(None, 500)):
            self.assertEqual(prober.card_text("models", "SZLHOLDINGS/error", None)[1], "UNAVAILABLE")

    def test_malformed_license_cannot_be_declared(self):
        for malformed in ({"name": "not-a-license"}, ["apache-2.0"], True, "   "):
            with self.subTest(malformed=malformed), patch.object(
                    prober, "list_repos", return_value=([{
                        "id": "SZLHOLDINGS/bad-license", "private": False,
                        "cardData": {"license": malformed}}], 200, {
                        "label": "MEASURED", "listing_complete": True,
                        "listing_pages": 1, "listing_rows": 1})):
                rows, summary = prober.probe("models", "SZLHOLDINGS", None, False)
                self.assertEqual(rows, [])
                self.assertFalse(summary["listing_complete"])
                self.assertIn("malformed license", summary["listing_error"])

        report = healthy_report()
        report["assets"][1]["license"] = {"name": "not-a-license"}
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        self.assertEqual(board.score()["measured_checks"], 0)

    def test_missing_or_nonboolean_visibility_cannot_be_scored_public(self):
        report = healthy_report()
        report["assets"][0].pop("private")
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        with patch.object(prober, "list_repos", return_value=([
                {"id": "SZLHOLDINGS/missing-visibility"}], 200, {
                    "label": "MEASURED", "listing_complete": True,
                    "listing_pages": 1, "listing_rows": 1})):
            _, summary = prober.probe("models", "SZLHOLDINGS", None, False)
        self.assertFalse(summary["listing_complete"])

    def test_off_origin_or_looping_cursor_fails_closed(self):
        def one_page(_url, _token, raw=False, headers_out=None):
            if headers_out is not None:
                headers_out.update(headers)
            return [{"id": "SZLHOLDINGS/x", "private": False}], 200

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
        board = scorecard.Board()
        self.assertTrue(scorecard.audit_hf_report(board, healthy_report()))
        self.assertEqual(board.score()["measured_checks"], 4)
        self.assertFalse(board.drift())

    def test_contradictory_or_truncated_assets_cannot_score(self):
        truncated = healthy_report()
        truncated["assets"] = []
        stamp_counter = healthy_report()
        stamp_counter["assets"][1]["has_stamp"] = False
        stamp_counter["summary"]["models_missing_stamp"] = 1
        inventory_counter = healthy_report()
        inventory_counter["summary"]["read_coverage"]["models"]["listing_rows"] = 2
        runtime_counter = healthy_report()
        runtime_counter["assets"][0]["stage"] = "PAUSED"
        for label, report in {"truncated": truncated, "stamp": stamp_counter,
                              "inventory": inventory_counter, "runtime": runtime_counter}.items():
            with self.subTest(case=label):
                board = scorecard.Board()
                self.assertFalse(scorecard.audit_hf_report(board, report))
                self.assertEqual(board.score()["measured_checks"], 0)
                self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE
                                    for row in board.findings))

    def test_unreadable_cards_fail_even_with_zero_legacy_counts(self):
        report = healthy_report()
        report["assets"][1].update(card_label="UNAVAILABLE", has_stamp=False, has_backlink=False)
        report["summary"].update(models_card_unreadable=1, models_missing_stamp=0,
                                 models_missing_backlink=0)
        board = scorecard.Board()
        scorecard.audit_hf_report(board, report)
        self.assertIn("hf.card_read_coverage", {row["check"] for row in board.drift()})
        card_scores = {row["check"]: row for row in board.findings
                       if row["check"] in ("hf.governance_stamp_present", "hf.license_declared")}
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE
                            for row in card_scores.values()))

    def test_skipped_cards_cannot_score_stamp_or_license(self):
        report = healthy_report()
        report["summary"]["cards_checked"] = False
        for key in ("missing_stamp", "missing_license", "private_license_unavailable",
                    "license_from_card"):
            report["summary"].pop(key)
        for row in report["assets"]:
            for key in ("card_label", "has_stamp", "has_backlink"):
                row.pop(key)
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

    def test_unavailable_runtime_exits_nonzero_and_retains_evidence(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                prober, "list_repos", return_value=([
                    {"id": "SZLHOLDINGS/denied", "private": False}], 200, {
                        "label": "MEASURED", "listing_complete": True,
                        "listing_pages": 1, "listing_rows": 1})), patch.object(
                prober, "hub_get", return_value=(None, 403)):
            out = Path(directory) / "hf.json"
            argv = ["hf_space_prober.py", "--kinds", "spaces", "--skip-cards",
                    "--out-json", str(out), "--out-md", str(Path(directory) / "hf.md")]
            with patch.object(sys, "argv", argv):
                self.assertEqual(prober.main(), 1)
            report = json.loads(out.read_text())
            self.assertEqual(report["summary"]["public_runtime_unavailable"], 1)
            self.assertEqual(report["assets"][0]["runtime_detail_status"], 403)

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
