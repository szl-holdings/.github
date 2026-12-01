#!/usr/bin/env python3
"""Offline and functional contract for the Space URL mapping in the responsive estate audit.

The audit inventory (`scripts/audit_responsive_estate_v3.mjs`) must probe every
public Space on the host that Space actually serves from. Static-SDK Spaces
serve from the `*.static.hf.space` host; every other SDK serves from the
plain `*.hf.space` host. Probing the plain host for a static Space measures
a URL the product never serves (measured 2026-11-30:
SZLHOLDINGS/szl-brand-campaign 404 on the plain host, 200 on the static host).
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_responsive_estate_v3.mjs"


class SpaceUrlSourceContract(unittest.TestCase):
    """Source-level contract; runs everywhere Python runs, no Node required."""

    def setUp(self) -> None:
        self.source = SCRIPT.read_text(encoding="utf-8")

    def test_two_verdict_source_contract(self) -> None:
        self.assertIn("export function aggregateVerdict", self.source)
        self.assertIn("availabilityVerdict", self.source)
        self.assertIn("responsiveVerdict", self.source)
        self.assertIn("NOT_MEASURED", self.source)
        self.assertIn("availabilityNotMeasuredCount", self.source)
        self.assertIn("responsiveNotMeasuredCount", self.source)

    def test_space_url_is_exported_and_sdk_aware(self) -> None:
        self.assertIn("export function spaceUrl", self.source)
        self.assertIn('=== "static"', self.source)
        self.assertIn(".static.hf.space", self.source)
        self.assertIn(".hf.space", self.source)

    def test_inventory_passes_sdk_into_space_url(self) -> None:
        self.assertIn("spaceUrl(String(item.id), item.sdk)", self.source)

    def test_plain_host_remains_the_default_for_non_static_sdks(self) -> None:
        # The ternary must keep the plain host as the fallback, so docker,
        # gradio, streamlit and unknown SDKs keep their measured URL.
        self.assertIn(': `${normalized}.hf.space`;', self.source)


@unittest.skipUnless(shutil.which("node"), "node runtime unavailable; GitHub runners and CI provide Node 22")
class SpaceUrlFunctionalContract(unittest.TestCase):
    """Functional checks executed against the real exported function."""

    def run_node(self, expression: str) -> dict:
        program = (
            "import { spaceUrl } from " + json.dumps(SCRIPT.as_uri()) + ";\n"
            "console.log(JSON.stringify({" + expression + "}));"
        )
        result = subprocess.run(
            ["node", "--input-type=module", "-e", program],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = result.stdout.strip().splitlines()[-1]
        return json.loads(payload)

    def test_static_sdk_maps_to_the_static_host(self) -> None:
        got = self.run_node('static: spaceUrl("SZLHOLDINGS/szl-brand-campaign", "static")')
        self.assertEqual(got["static"], "https://szlholdings-szl-brand-campaign.static.hf.space/")

    def test_static_sdk_matching_is_case_insensitive(self) -> None:
        got = self.run_node('mixed: spaceUrl("SZLHOLDINGS/szl-brand-campaign", "Static")')
        self.assertEqual(got["mixed"], "https://szlholdings-szl-brand-campaign.static.hf.space/")

    def test_docker_and_gradio_map_to_the_plain_host(self) -> None:
        got = self.run_node('docker: spaceUrl("SZLHOLDINGS/lyte", "docker"), gradio: spaceUrl("SZLHOLDINGS/killinchu", "gradio")')
        self.assertEqual(got["docker"], "https://szlholdings-lyte.hf.space/")
        self.assertEqual(got["gradio"], "https://szlholdings-killinchu.hf.space/")

    def test_unknown_sdk_keeps_the_plain_host(self) -> None:
        got = self.run_node('nullsdk: spaceUrl("SZLHOLDINGS/ayllu", null)')
        self.assertEqual(got["nullsdk"], "https://szlholdings-ayllu.hf.space/")

    def test_name_normalization_is_preserved(self) -> None:
        got = self.run_node('norm: spaceUrl("SZLHOLDINGS/some_name v2", null)')
        self.assertEqual(got["norm"], "https://szlholdings-some-name-v2.hf.space/")


class AggregateVerdictFunctionalContract(unittest.TestCase):
    """Functional contract for the exported two-verdict aggregation helper.

    Runs only where Node is available; the source-contract class above still
    proves the two-verdict tokens everywhere Python runs.
    """

    @unittest.skipUnless(shutil.which("node"), "node is required for functional verdict tests")
    def test_aggregate_verdict_never_turns_not_measured_into_pass(self) -> None:
        expression = (
            "import { aggregateVerdict } from " + json.dumps(SCRIPT.as_uri()) + "; "
            "console.log(JSON.stringify(["
            "aggregateVerdict([]), "
            "aggregateVerdict(['PASS', 'PASS']), "
            "aggregateVerdict(['PASS', 'NOT_MEASURED']), "
            "aggregateVerdict(['PASS', 'FAIL']), "
            "aggregateVerdict(['NOT_MEASURED', 'NOT_MEASURED'])"
            "]));"
        )
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", expression],
            text=True, capture_output=True, check=True, cwd=str(ROOT),
        )
        self.assertEqual(json.loads(completed.stdout.strip()), [
            "NOT_MEASURED", "PASS", "NOT_MEASURED", "FAIL", "NOT_MEASURED",
        ])

    @unittest.skipUnless(shutil.which("node"), "node is required for functional verdict tests")
    def test_audit_script_reports_both_verdict_counts(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("availabilityPassCount", source)
        self.assertIn("responsiveNotMeasuredCount", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
