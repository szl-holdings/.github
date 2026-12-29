"""Fail-closed regression tests for Hub inventory, pagination and scorecard reads."""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = Path(__file__).resolve().parent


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
        "organization_inventory": {"label": "MEASURED", "verified": True,
                                   "totals_reconciled": True,
                                   "expected_totals": {"spaces": 1, "models": 1, "datasets": 1},
                                   "observed_totals": {"spaces": 1, "models": 1, "datasets": 1}},
        "public_not_running": 0, "public_runtime_unknown": 0,
        "public_runtime_unavailable": 0, "public_runtime_unproven": 0,
        "public_confirmed_not_running": 0,
        "missing_stamp": 0, "missing_backlink": 0, "missing_license": 0,
        "private_license_unavailable": 0, "license_from_card": 0,
    }
    for kind in ("spaces", "models", "datasets"):
        summary.update({
            f"{kind}_total": 1, f"{kind}_missing_stamp": 0,
            f"{kind}_missing_backlink": 0, f"{kind}_card_unreadable": 0,
            f"{kind}_missing_license": 0, f"{kind}_private_license_unavailable": 0,
            f"{kind}_license_from_card": 0,
        })
    return {"schema": "szl.governance.hf_probe/v1", "hf_org": "SZLHOLDINGS",
            "summary": summary, "assets": assets}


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
                ({"orgs": [{"name": None, "roleInOrg": "read"}]}, 200, False),
        ):
            with self.subTest(status=status, verified=verified), patch.object(
                    prober, "hub_get", return_value=(body, status)):
                auth = prober.organization_auth("SZLHOLDINGS", "test-only")
                self.assertEqual(auth["verified"], verified)
                self.assertNotIn("name", auth)
        missing = prober.organization_auth("SZLHOLDINGS", None)
        self.assertFalse(missing["verified"])

    @patch.object(prober, "hub_get", return_value=(None, 0))
    def test_public_listing_without_identity_cannot_be_complete(self, _hub):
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

    def test_malformed_pagination_fails_closed(self):
        def fake_get(_url, _token, raw=False, headers_out=None):
            headers_out.update({"Link": '<https://huggingface.co/api/models?cursor=x>; rel="next'})
            return [{"id": "SZLHOLDINGS/one", "private": False}], 200
        with patch.object(prober, "hub_get", side_effect=fake_get):
            rows, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertEqual(len(rows), 1)  # Diagnostic partial rows are retained by the reader.
        self.assertFalse(coverage["listing_complete"])
        self.assertIn("malformed", coverage["listing_error"])
        with patch.object(prober, "list_repos", return_value=(rows, 200, coverage)):
            probed_rows, summary = prober.probe("models", "SZLHOLDINGS", None, False)
        self.assertEqual(probed_rows, [])
        self.assertFalse(summary["listing_complete"])

    def test_duplicate_inventory_and_ambiguous_link_fail_closed(self):
        duplicate = [{"id": "SZLHOLDINGS/one", "private": False},
                     {"id": "SZLHOLDINGS/one", "private": False}]
        with patch.object(prober, "hub_get", return_value=(duplicate, 200)):
            rows, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertEqual(len(rows), 2)
        self.assertFalse(coverage["listing_complete"])
        self.assertIn("duplicate", coverage["listing_error"])
        valid = '<https://huggingface.co/api/models?cursor=a>; rel="next"'
        for header in (valid + ", malformed", valid + ", " + valid.replace("cursor=a", "cursor=b")):
            with self.subTest(header=header):
                with self.assertRaises(ValueError):
                    prober.next_link({"Link": header})

    def test_organization_totals_are_validated_and_may_be_public_only(self):
        body = {"name": "SZLHOLDINGS", "numModels": 0, "numDatasets": 0, "numSpaces": 0}
        with patch.object(prober, "hub_get", return_value=(body, 200)):
            totals, evidence = prober.organization_inventory_totals("szlholdings", "test-only")
        self.assertEqual(totals, {"models": 0, "datasets": 0, "spaces": 0})
        self.assertTrue(evidence["verified"])
        for malformed in ({"name": None}, {"name": "SZLHOLDINGS", "numModels": "176"},
                          {"name": "SZLHOLDINGS", "numModels": 1, "numDatasets": 1}):
            with self.subTest(malformed=malformed), patch.object(
                    prober, "hub_get", return_value=(malformed, 200)):
                self.assertFalse(prober.organization_inventory_totals("SZLHOLDINGS", None)[1]["verified"])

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

    def test_malformed_link_never_certifies_end_of_inventory(self):
        def one_page(_url, _token, raw=False, headers_out=None):
            if headers_out is not None:
                headers_out["Link"] = (
                    '<https://huggingface.co/api/models?cursor=second; rel="next"'
                )
            return [{"id": "SZLHOLDINGS/one", "private": False}], 200

        with patch.object(prober, "hub_get", side_effect=one_page):
            _, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertFalse(coverage["listing_complete"])
        self.assertEqual(coverage["listing_error"], "malformed Hub pagination Link")

    def test_foreign_owner_never_completes_requested_listing(self):
        def one_page(_url, _token, raw=False, headers_out=None):
            return [{"id": "OTHER/foreign", "private": False}], 200

        with patch.object(prober, "hub_get", side_effect=one_page):
            _, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertFalse(coverage["listing_complete"])
        self.assertEqual(coverage["listing_error"],
                         "repository owner differs from requested organization")

        def case_preserved_page(_url, _token, raw=False, headers_out=None):
            return [{"id": "szlholdings/owned", "private": False}], 200

        with patch.object(prober, "hub_get", side_effect=case_preserved_page):
            rows, _, coverage = prober.list_repos("models", "SZLHOLDINGS", None)
        self.assertTrue(coverage["listing_complete"])
        self.assertEqual(rows[0]["id"], "szlholdings/owned")

    def test_governance_keywords_without_backlink_cannot_pass(self):
        with patch.object(prober, "list_repos", return_value=([
                {"id": "SZLHOLDINGS/keyword-only", "private": False}], 200, {
                "label": "MEASURED", "listing_complete": True,
                "listing_pages": 1, "listing_rows": 1})), patch.object(
                prober, "card_text", return_value=(
                    "governance model and organization documentation", "MEASURED")):
            _, summary = prober.probe("models", "SZLHOLDINGS", None, True)
        self.assertEqual(summary["models_missing_stamp"], 0)
        self.assertEqual(summary["models_missing_backlink"], 1)

        report = healthy_report()
        report["assets"][1]["has_backlink"] = False
        report["summary"]["models_missing_backlink"] = 1
        incomplete_aggregate = copy.deepcopy(report)
        incomplete_aggregate["summary"]["missing_backlink"] = 0
        report["summary"]["missing_backlink"] = 1
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, incomplete_aggregate))
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE
                            for row in board.findings))
        report["summary"]["missing_stamp"] = 0
        board = scorecard.Board()
        scorecard.audit_hf_report(board, report)
        stamp = next(row for row in board.findings
                     if row["check"] == "hf.governance_stamp_present")
        self.assertEqual(stamp["state"], "FAIL")
        self.assertEqual(stamp["label"], scorecard.MEASURED)

    def test_401_artifact_cannot_award_three_measured_hf_scores(self):
        artifact = {"assets": [], "summary": {
            "label": "UNAVAILABLE", "listing_status": 401, "token_present": True,
            "missing_license": 0, "missing_stamp": 0, "public_not_running": 0}}
        board = scorecard.Board()
        scorecard.audit_hf_report(board, artifact)
        self.assertEqual(len(board.findings), 3)
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE for row in board.findings))
        self.assertEqual(board.score()["measured_checks"], 0)

    def test_missing_backlink_fails_both_stamp_gate_and_probe_exit(self):
        report = healthy_report()
        report["assets"][1]["has_backlink"] = False
        report["summary"]["models_missing_backlink"] = 1
        report["summary"]["missing_backlink"] = 1
        board = scorecard.Board()
        self.assertTrue(scorecard.audit_hf_report(board, report))
        self.assertIn("hf.governance_stamp_present", {row["check"] for row in board.drift()})
        assets = {kind: [{"id": f"SZLHOLDINGS/{kind}-one", "private": False,
                          "cardData": {"license": "apache-2.0"}}]
                  for kind in ("spaces", "models", "datasets")}
        assets["spaces"][0]["runtime"] = {"stage": "RUNNING"}

        def fake_card(kind, _repo_id, _token):
            prefix = {"spaces": "spaces/", "datasets": "datasets/", "models": ""}[kind]
            return ((f"governance evidence https://huggingface.co/{prefix}SZLHOLDINGS/{kind}-one"
                     if kind != "models" else "governance evidence"), "MEASURED")

        with tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, {key: "" for key in ("HF_ORG_TOKEN", "HF_ORG_TOKEN1",
                                                "HF_TOKEN", "HF_WRITE_TOKEN")}), patch.object(
                prober, "organization_auth", return_value={
                    "label": "MEASURED", "verified": True, "organization_role": "read"}), patch.object(
                prober, "list_repos", side_effect=lambda kind, _org, _token: (
                    assets[kind], 200, {"label": "MEASURED", "listing_complete": True,
                                        "listing_pages": 1, "listing_rows": 1})), patch.object(
                prober, "card_text", side_effect=fake_card), patch.object(
                prober, "organization_inventory_totals", return_value=(
                    {"spaces": 1, "models": 1, "datasets": 1},
                    {"label": "MEASURED", "verified": True})):
            out = Path(directory) / "hf.json"
            argv = ["hf_space_prober.py", "--out-json", str(out),
                    "--out-md", str(Path(directory) / "hf.md")]
            with patch.object(sys, "argv", argv):
                self.assertEqual(prober.main(), 1)
            report = json.loads(out.read_text())
            self.assertEqual(report["summary"]["missing_backlink"], 1)
            self.assertEqual(report["summary"]["read_state"], "COMPLETE")

    def test_unrelated_backlink_cannot_satisfy_asset_binding(self):
        text = "governance https://huggingface.co/SZLHOLDINGS/other"
        self.assertFalse(prober.has_own_backlink("models", "SZLHOLDINGS/actual", text))
        self.assertTrue(prober.has_own_backlink(
            "models", "SZLHOLDINGS/actual", "https://huggingface.co/SZLHOLDINGS/actual"))
        self.assertTrue(prober.has_own_backlink(
            "spaces", "SZLHOLDINGS/actual", "https://github.com/szl-holdings/actual"))
        self.assertFalse(prober.has_own_backlink(
            "spaces", "OTHERORG/actual", "https://github.com/OTHERORG/actual"))
        self.assertFalse(prober.has_own_backlink(
            "spaces", "SZLHOLDINGS/actual", "https://github.com/szl-holdings/actual-extra"))

    def test_hub_backlink_is_bound_to_asset_kind(self):
        expected = {
            "models": "https://huggingface.co/SZLHOLDINGS/actual",
            "spaces": "https://huggingface.co/spaces/SZLHOLDINGS/actual",
            "datasets": "https://huggingface.co/datasets/SZLHOLDINGS/actual",
        }
        for kind, correct_url in expected.items():
            for url in expected.values():
                self.assertEqual(
                    prober.has_own_backlink(kind, "SZLHOLDINGS/actual", url),
                    url == correct_url)

    def test_complete_nonempty_healthy_report_scores(self):
        board = scorecard.Board()
        self.assertTrue(scorecard.audit_hf_report(board, healthy_report()))
        self.assertEqual(board.score()["measured_checks"], 4)
        self.assertFalse(board.drift())

    def test_foreign_asset_owner_cannot_score(self):
        for mutate in (
                lambda report: report.pop("hf_org"),
                lambda report: report.update(hf_org="OTHERORG"),
                lambda report: report.update(schema="szl.governance.hf_probe/v0"),
                lambda report: report.pop("schema"),
                lambda report: report["assets"][0].update(repo_id="OTHER/foreign")):
            report = healthy_report()
            mutate(report)
            board = scorecard.Board()
            self.assertFalse(scorecard.audit_hf_report(board, report))
            self.assertTrue(all(finding["label"] == scorecard.UNAVAILABLE
                                for finding in board.findings))
            self.assertEqual(board.score()["measured_checks"], 0)
            self.assertFalse(board.drift())

    def test_coherent_foreign_organization_cannot_score(self):
        report = healthy_report()
        report["hf_org"] = "OTHERORG"
        for asset in report["assets"]:
            asset["repo_id"] = asset["repo_id"].replace("SZLHOLDINGS/", "OTHERORG/")
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(
            board, report, expected_hf_org="SZLHOLDINGS"))
        self.assertEqual(board.score()["measured_checks"], 0)
        self.assertEqual(board.score()["unresolved_checks"], 3)
        self.assertEqual(len(board.findings), 3)

        expected = healthy_report()
        expected["hf_org"] = "szlholdings"
        board = scorecard.Board()
        self.assertTrue(scorecard.audit_hf_report(
            board, expected, expected_hf_org="SZLHOLDINGS"))

    def test_boolean_inventory_counters_cannot_score(self):
        report = healthy_report()
        inventory = report["summary"]["organization_inventory"]
        for kind in ("spaces", "models", "datasets"):
            report["summary"]["read_coverage"][kind]["listing_rows"] = True
            report["summary"][f"{kind}_total"] = True
            inventory["expected_totals"][kind] = True
            inventory["observed_totals"][kind] = True
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        self.assertEqual(board.score()["measured_checks"], 0)

    def test_unreconciled_organization_inventory_cannot_score(self):
        report = healthy_report()
        report["summary"]["organization_inventory"]["expected_totals"]["models"] = 2
        report["summary"]["organization_inventory"]["totals_reconciled"] = False
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        self.assertEqual(board.score()["measured_checks"], 0)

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
        report["summary"]["missing_backlink"] = 0
        for row in report["assets"]:
            for key in ("card_label", "has_stamp", "has_backlink"):
                row.pop(key)
        board = scorecard.Board()
        self.assertFalse(scorecard.audit_hf_report(board, report))
        card_rows = [row for row in board.findings if row["check"] != "hf.public_spaces_running"]
        self.assertTrue(all(row["label"] == scorecard.UNAVAILABLE for row in card_rows))
        self.assertEqual(board.score()["measured_checks"], 1)

    @patch.object(prober, "hub_get", return_value=(None, 0))
    def test_skip_cards_main_does_not_manufacture_card_counters(self, _hub):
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

    @patch.object(prober, "hub_get", return_value=(None, 401))
    def test_main_writes_failure_evidence_and_exits_nonzero_for_401(self, _hub):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                prober, "list_repos", return_value=([], 401, {
                    "label": "UNAVAILABLE", "listing_complete": False,
                    "listing_pages": 0, "listing_rows": 0})):
            out = Path(directory) / "hf.json"
            argv = ["hf_space_prober.py", "--skip-cards", "--out-json", str(out),
                    "--out-md", str(Path(directory) / "hf.md")]
            with patch.object(sys, "argv", argv), patch("sys.stdout", new_callable=io.StringIO) as log:
                self.assertEqual(prober.main(), 1)
            self.assertNotIn("0 spaces", log.getvalue())
            self.assertIn("UNKNOWN spaces", log.getvalue())
            for kind in prober.OVERVIEW_COUNTS:
                self.assertIn(f"{kind} http=401 public=UNKNOWN observed=UNKNOWN", log.getvalue())
            summary = json.loads(out.read_text())["summary"]
            self.assertEqual(summary["read_state"], "UNAVAILABLE")
            self.assertFalse(summary["listing_complete"])
            self.assertNotIn("missing_stamp", summary)
            self.assertNotIn("public_not_running", summary)

    def test_inventory_comparison_is_diagnostic_only(self):
        def listing(kind, _org, _token):
            assets = [
                {"id": f"SZLHOLDINGS/{kind}-{label}", "private": private,
                 "runtime": {"stage": "RUNNING"}, "cardData": {"license": "mit"}}
                for label, private in (("one", False), ("hidden", True))
            ]
            return assets, 200, {"label": "MEASURED", "listing_complete": True,
                                 "listing_pages": 1, "listing_rows": len(assets)}

        for expected, comparison, rc in (
                (1, "PUBLIC_ONLY_MATCH", 1), (2, "TOTAL_MATCH", 0),
                (3, "MISMATCH", 1), (None, "UNAVAILABLE", 1)):
            totals = {} if expected is None else {k: expected for k in prober.OVERVIEW_COUNTS}
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                out = Path(directory) / "hf.json"
                argv = ["hf_space_prober.py", "--skip-cards", "--out-json", str(out),
                        "--out-md", str(Path(directory) / "hf.md")]
                auth = {"label": "MEASURED", "verified": True, "organization_role": "read"}
                inventory = {"verified": bool(totals), "expected_totals": totals}
                with patch.object(sys, "argv", argv), patch.dict(
                        os.environ, {"HF_ORG_TOKEN": "test-only-value"}), patch.object(
                        prober, "organization_auth", return_value=auth), patch.object(
                        prober, "list_repos", side_effect=listing), patch.object(
                        prober, "organization_inventory_totals", return_value=(totals, inventory)), \
                        patch("sys.stdout", new_callable=io.StringIO) as log:
                    self.assertEqual(prober.main(), rc)
                report = json.loads(out.read_text())
                summary = report["summary"]
                self.assertEqual(summary["read_state"], "COMPLETE" if rc == 0 else "UNAVAILABLE")
                self.assertEqual(summary["organization_inventory"]["totals_reconciled"], rc == 0)
                self.assertNotIn("hidden", log.getvalue())
                self.assertNotIn("test-only-value", log.getvalue())
                for kind in prober.OVERVIEW_COUNTS:
                    self.assertIn(f"{kind} http=200 public=1 observed=2", log.getvalue())
                    self.assertEqual(summary["read_coverage"][kind]["overview_comparison"], comparison)
                if rc:
                    board = scorecard.Board()
                    self.assertFalse(scorecard.audit_hf_report(board, report))
                    self.assertEqual(board.score()["measured_checks"], 0)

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
