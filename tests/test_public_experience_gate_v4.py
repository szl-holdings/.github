#!/usr/bin/env python3
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_public_experience_v4.py"

GOOD_HTML = '''<!doctype html><html lang="en"><head>
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<style>
html,body{overflow-x:clip} a,button{min-height:44px}
:focus-visible{outline:3px solid currentColor}
input{font-size:16px}
body{padding-left:env(safe-area-inset-left)}
@media(max-width:720px){main{display:block}}
@media(prefers-reduced-motion:reduce){*{animation:none!important}}
</style></head><body>
<a class="skip-link" href="#main">Skip</a><main id="main"><h1>Demo</h1>
<a href="#a">A</a><a href="#b">B</a><button>One</button><button>Two</button>
<input aria-label="Search"><select aria-label="Mode"><option>All</option></select>
</main></body></html>'''


class PublicExperienceGateTests(unittest.TestCase):
    def run_gate(self, html: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "index.html"
            path.write_text(textwrap.dedent(html), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(CHECKER), str(path)],
                text=True,
                capture_output=True,
                check=False,
            )

    def test_known_good_mobile_contract_passes(self) -> None:
        result = self.run_gate(GOOD_HTML)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASSED", result.stdout)

    def test_missing_mobile_and_accessibility_contract_fails(self) -> None:
        result = self.run_gate(
            '<!doctype html><html><head></head><body><h2>No main</h2></body></html>'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("viewport", result.stdout)
        self.assertIn("visible keyboard focus", result.stdout)
        self.assertIn("reduced-motion", result.stdout)


class AnnotatorTwoVerdictTests(unittest.TestCase):
    """The v4 annotator must carry the two-verdict domains and never turn
    missing evidence into PASS."""

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "annotate_public_experience_v4", ROOT / "scripts" / "annotate_public_experience_v4.py"
        )
        assert spec is not None and spec.loader is not None
        cls.annotator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.annotator)

    def source(self, **extra) -> dict:
        base: dict = {"surfaceCount": 3, "passCount": 2, "failCount": 1}
        base.update(extra)
        return base

    def build(self, source: dict) -> dict:
        return self.annotator.build_report(source, "0" * 64)

    def test_verdict_block_is_present_and_domains_stay_separate(self) -> None:
        report = self.build(self.source(
            availabilityPassCount=2, availabilityFailCount=1, availabilityNotMeasuredCount=0,
            responsivePassCount=1, responsiveFailCount=1, responsiveNotMeasuredCount=1,
        ))
        self.assertEqual(report["verdicts"]["availability"]["status"], "FAIL")
        self.assertEqual(report["verdicts"]["responsive"]["status"], "FAIL")
        partial = self.build(self.source(
            availabilityPassCount=2, availabilityFailCount=0, availabilityNotMeasuredCount=1,
            responsivePassCount=3, responsiveFailCount=0, responsiveNotMeasuredCount=0,
        ))
        self.assertEqual(partial["verdicts"]["availability"]["status"], "NOT_MEASURED")
        self.assertEqual(partial["verdicts"]["responsive"]["status"], "PASS")

    def test_missing_verdict_counts_read_not_measured_never_pass(self) -> None:
        report = self.build(self.source())
        self.assertEqual(report["verdicts"]["availability"]["status"], "NOT_MEASURED")
        self.assertEqual(report["verdicts"]["responsive"]["status"], "NOT_MEASURED")

    def test_responsive_failures_do_not_change_reachability(self) -> None:
        report = self.build(self.source(
            availabilityPassCount=3, availabilityFailCount=0, availabilityNotMeasuredCount=0,
            responsivePassCount=2, responsiveFailCount=1, responsiveNotMeasuredCount=0,
        ))
        self.assertEqual(report["criteria"]["runtime_reachability"]["status"], "PASS")
        self.assertEqual(report["criteria"]["responsive_viewports"]["status"], "FAIL")
        self.assertEqual(report["measuredBrowserStatus"], "FAIL")

    def test_unreachable_surface_does_not_change_responsive_verdict(self) -> None:
        report = self.build(self.source(
            availabilityPassCount=2, availabilityFailCount=1, availabilityNotMeasuredCount=0,
            responsivePassCount=3, responsiveFailCount=0, responsiveNotMeasuredCount=0,
        ))
        self.assertEqual(report["criteria"]["runtime_reachability"]["status"], "FAIL")
        self.assertEqual(report["criteria"]["responsive_viewports"]["status"], "PASS")
        self.assertEqual(report["measuredBrowserStatus"], "FAIL")

    def test_combined_only_failure_continues_to_block(self) -> None:
        # The normalizer records page runtime errors in the combined outcome.
        counts = dict(
            availabilityPassCount=3, availabilityFailCount=0, availabilityNotMeasuredCount=0,
            responsivePassCount=3, responsiveFailCount=0, responsiveNotMeasuredCount=0,
        )
        failed = self.build(self.source(**counts))
        self.assertEqual(failed["measuredBrowserStatus"], "FAIL")
        complete = self.build(self.source(passCount=3, failCount=0, **counts))
        self.assertEqual(complete["measuredBrowserStatus"], "PASS")
        self.assertEqual(complete["disposition"], "HOLD")
        self.assertEqual(complete["criteria"]["investor_diligence_clarity"]["status"], "UNAVAILABLE")

    def test_missing_domain_with_zero_combined_failures_stays_unmeasured(self) -> None:
        report = self.build(self.source(passCount=3, failCount=0))
        self.assertEqual(report["criteria"]["runtime_reachability"]["status"], "NOT_MEASURED")
        self.assertEqual(report["criteria"]["responsive_viewports"]["status"], "NOT_MEASURED")
        self.assertEqual(report["measuredBrowserStatus"], "NOT_MEASURED")

    def test_boolean_combined_counts_are_invalid(self) -> None:
        counts = {"surfaceCount": 1, "passCount": 1, "failCount": 0}
        for field, value in counts.items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.build(self.source(**{**counts, field: bool(value)}))

    def test_boolean_domain_counters_do_not_establish_a_measurement(self) -> None:
        combined = {"surfaceCount": 1, "passCount": 1, "failCount": 0}
        for prefix in ("availability", "responsive"):
            counts = {
                prefix + "PassCount": 1,
                prefix + "FailCount": 0,
                prefix + "NotMeasuredCount": 0,
            }
            for field, value in counts.items():
                with self.subTest(field=field):
                    report = self.build(self.source(**combined, **{**counts, field: bool(value)}))
                    self.assertEqual(report["verdicts"][prefix]["status"], "NOT_MEASURED")

    def test_inconsistent_verdict_counts_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.build(self.source(
                availabilityPassCount=1, availabilityFailCount=0, availabilityNotMeasuredCount=0,
            ))


class SpaceOriginTests(unittest.TestCase):
    surface = {"name": "A11oy", "space_id": "SZLHOLDINGS/a11oy", "kind": "hf_space", "priority": 1}
    api = "https://huggingface.co/api/spaces/SZLHOLDINGS/a11oy"
    host = "https://szlholdings-a11oy.hf.space"

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "v4_criteria_controller", ROOT / "scripts" / "v4_criteria_controller.py"
        )
        assert spec is not None and spec.loader is not None
        cls.controller = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.controller)

    def metadata(self, **changes):
        body = {"id": self.surface["space_id"], "private": False, "host": self.host,
                "runtime": {"stage": "RUNNING"}, **changes}
        return 200, json.dumps(body), self.api, "application/json"

    def test_nine_targets_are_space_ids(self):
        rows = json.loads((ROOT / "surfaces/v4_surfaces.json").read_text())["surfaces"]
        self.assertEqual([r.get("space_id") for r in rows[:9]],
                         ["SZLHOLDINGS/" + n for n in ("a11oy", "killinchu", "terra", "sentra", "counsel",
                          "finance", "vessels", "lyte", "david-leads")])
        self.assertTrue(all(r["kind"] == "hf_space" for r in rows[:9]))

    def test_reads_provider_declared_app_root(self):
        html = "<html><title>Observed application</title><meta name='viewport'></html>"
        with patch.object(self.controller, "fetch", side_effect=[self.metadata(), (200, html, self.host + "/", "text/html")]) as fetch:
            row = self.controller.measure_surface(self.surface)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [self.api, self.host])
        self.assertEqual(row["url"], self.host)
        self.assertEqual(row["title"]["value"], "Observed application")
        self.assertEqual(row["overflow"]["reason"], "needs_browser")

    def test_resolution_failure_never_becomes_an_app_observation(self):
        cases = [(401, "hub", self.api, "text/html"), (404, "", self.api, "text/html"),
                 (200, "invalid", self.api, "text/plain"), self.metadata(private=True),
                 self.metadata(id="elsewhere/another"), self.metadata(host="https://huggingface.co/spaces/X/Y"),
                 self.metadata(runtime={"stage": "SLEEPING"})]
        for response in cases:
            with self.subTest(response=response), patch.object(self.controller, "fetch", return_value=response) as fetch:
                row = self.controller.measure_surface(self.surface)
                self.assertEqual(fetch.call_count, 1)
                self.assertIsNone(row["http_reachable"]["value"])
                self.assertIsNone(row["title"]["value"])
                self.assertIsNone(row["url"])
                self.assertEqual(row["space_resolution"]["http_status"], response[0])

    def test_app_redirect_and_non_html_are_not_static_evidence(self):
        for final_url, mime, reason in [("https://huggingface.co/login", "text/html", "off_origin_response"),
                                        (self.host + ".invalid/", "text/html", "off_origin_response"),
                                        (self.host + "@example.invalid/", "text/html", "off_origin_response"),
                                        (self.host + ":8042/", "text/html", "off_origin_response"),
                                        (self.host, "application/json", "non_html_response")]:
            with self.subTest(reason=reason), patch.object(self.controller, "fetch", side_effect=[
                    self.metadata(), (200, "<title>Not the app HTML</title>", final_url, mime)]):
                row = self.controller.measure_surface(self.surface)
                self.assertEqual(row["title"], {"value": None, "reason": reason})

    def test_existing_website_target_keeps_its_single_fetch(self):
        row = {"url": "https://a11oy.net", "name": "Proof", "kind": "website"}
        with patch.object(self.controller, "fetch", return_value=(200, "<title>Proof</title>", row["url"], "text/html")) as fetch:
            observed = self.controller.measure_surface(row)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(observed["title"]["value"], "Proof")


if __name__ == "__main__":
    unittest.main(verbosity=2)
