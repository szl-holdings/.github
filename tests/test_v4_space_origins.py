import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("v4_controller", ROOT / "scripts/v4_criteria_controller.py")
ctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctl)


class SpaceOriginTests(unittest.TestCase):
    surface = {"name": "A11oy", "space_id": "SZLHOLDINGS/a11oy", "kind": "hf_space", "priority": 1}
    api = "https://huggingface.co/api/spaces/SZLHOLDINGS/a11oy"
    host = "https://szlholdings-a11oy.hf.space"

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
        with patch.object(ctl, "fetch", side_effect=[self.metadata(), (200, html, self.host + "/", "text/html")]) as fetch:
            row = ctl.measure_surface(self.surface)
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
            with self.subTest(response=response), patch.object(ctl, "fetch", return_value=response) as fetch:
                row = ctl.measure_surface(self.surface)
                self.assertEqual(fetch.call_count, 1)
                self.assertIsNone(row["http_reachable"]["value"])
                self.assertIsNone(row["title"]["value"])
                self.assertIsNone(row["url"])
                self.assertEqual(row["space_resolution"]["http_status"], response[0])

    def test_app_redirect_and_non_html_are_not_static_evidence(self):
        for final_url, mime, reason in [("https://huggingface.co/login", "text/html", "off_origin_response"),
                                        (self.host, "application/json", "non_html_response")]:
            with self.subTest(reason=reason), patch.object(ctl, "fetch", side_effect=[
                    self.metadata(), (200, "<title>Not the app HTML</title>", final_url, mime)]):
                row = ctl.measure_surface(self.surface)
                self.assertEqual(row["title"], {"value": None, "reason": reason})

    def test_existing_website_target_keeps_its_single_fetch(self):
        row = {"url": "https://a11oy.net", "name": "Proof", "kind": "website"}
        with patch.object(ctl, "fetch", return_value=(200, "<title>Proof</title>", row["url"], "text/html")) as fetch:
            observed = ctl.measure_surface(row)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(observed["title"]["value"], "Proof")
