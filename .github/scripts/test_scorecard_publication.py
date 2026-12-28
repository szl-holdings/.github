#!/usr/bin/env python3
"""Offline regression tests for the real reusable Scorecard workflow.

The publication verifier is extracted from parsed YAML and executed verbatim,
without credentials, a provider request, or a Scorecard container. Structural
tests inspect the actual YAML and the existing effect analyzer's observations.
They do not grant effect-policy admission or fabricate publication receipts.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from collections import Counter

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/reusable-scorecard.yml"
SPEC = importlib.util.spec_from_file_location(
    "scorecard_publication_effect_gate",
    ROOT / ".github/scripts/control_plane_effect_gate.py",
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Effect checker could not be loaded.")
gate = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = gate
SPEC.loader.exec_module(gate)

EXPECTED_GUARD = (
    "inputs.publish-results && "
    "github.repository_owner == 'szl-holdings' && "
    "github.event.repository.visibility == 'public' && "
    "toJSON(github.event.repository.fork) == 'false' && "
    "github.ref_protected && "
    "github.ref == format('refs/heads/{0}', github.event.repository.default_branch) && "
    "contains(fromJSON('[\"push\", \"schedule\", \"workflow_dispatch\"]'), github.event_name)"
)
EXPECTED_EXPRESSION = "${{ " + EXPECTED_GUARD + " }}"
PINNED_ACTIONS = [
    "step-security/harden-runner@a0aec960f8e7f7f2a0335a089fb53d28a4bedeab",
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "ossf/scorecard-action@23f22cd43608bae7a1f1fa2603d7314dee9538a5",
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
    "github/codeql-action/upload-sarif@915412ff23e8b7659517e607487dbeae018f2934",
]


def actual_workflow():
    source = WORKFLOW.read_text(encoding="utf-8")
    document, _ = gate.parse_workflow_yaml(source)
    return source, document


class PublicationOutcomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, document = actual_workflow()
        cls.script = document["jobs"]["verify-publication"]["steps"][0]["run"]
        cls.bash = shutil.which("bash")
        if cls.bash is None:
            raise RuntimeError("These offline workflow tests require cloud Linux/bash.")

    def run_verifier(self, required, published, *, analysis="success", raw=False,
                     omit_required=False, omit_published=False):
        # Supply no inherited credentials or provider configuration.
        environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "ANALYSIS_RESULT": analysis,
        }
        if not omit_required:
            environment["PUBLICATION_REQUIRED_JSON"] = required if raw else json.dumps(required)
        if not omit_published:
            environment["RESULTS_PUBLISHED_JSON"] = published if raw else json.dumps(published)
        return subprocess.run(
            [self.bash, "-e", "-o", "pipefail", "-c", self.script],
            env=environment, capture_output=True, text=True, timeout=10, check=False,
        )

    def test_required_accepts_only_actual_boolean_or_exact_true_string(self):
        for required in (True, "true"):
            for published in (True, "true"):
                with self.subTest(required=required, published=published):
                    result = self.run_verifier(required, published)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_required_refuses_false_and_missing_provider_output(self):
        for required in (True, "true"):
            for published in (False, "false", None, ""):
                with self.subTest(required=required, published=published):
                    self.assertNotEqual(self.run_verifier(required, published).returncode, 0)
            self.assertNotEqual(
                self.run_verifier(required, None, omit_published=True).returncode, 0
            )

    def test_not_required_allows_absent_or_false_without_claiming_publication(self):
        for required in (False, "false"):
            for published in (False, "false", None, ""):
                with self.subTest(required=required, published=published):
                    result = self.run_verifier(required, published)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertNotIn("results_published=true", result.stdout)
            self.assertEqual(
                self.run_verifier(required, None, omit_published=True).returncode, 0
            )

    def test_not_required_rejects_unexpected_successful_publication(self):
        for required in (False, "false"):
            for published in (True, "true"):
                with self.subTest(required=required, published=published):
                    self.assertNotEqual(self.run_verifier(required, published).returncode, 0)

    def test_invalid_required_values_never_become_a_truthiness_decision(self):
        for value in (None, "", 0, 1, [], {}, "TRUE", "False", " true", "false ", "0", "1"):
            with self.subTest(value=value):
                self.assertNotEqual(self.run_verifier(value, True).returncode, 0)
        self.assertNotEqual(
            self.run_verifier(None, True, omit_required=True).returncode, 0
        )

    def test_invalid_provider_values_fail_in_both_contexts(self):
        for required in (True, False):
            for value in (0, 1, [], {}, "TRUE", "False", " true", "false ", "0", "1"):
                with self.subTest(required=required, value=value):
                    self.assertNotEqual(self.run_verifier(required, value).returncode, 0)

    def test_invalid_json_is_not_accepted_as_a_boolean_string(self):
        for value in ("True", "FALSE", "{", '"true" trailing', "$(exit 0)", "true\nfalse"):
            with self.subTest(value=value):
                self.assertNotEqual(
                    self.run_verifier("true", value, raw=True).returncode, 0
                )
                self.assertNotEqual(
                    self.run_verifier(value, "true", raw=True).returncode, 0
                )

    def test_failed_cancelled_skipped_or_missing_analysis_cannot_turn_green(self):
        for state in ("failure", "cancelled", "skipped", "", "pending"):
            for required in (True, False):
                with self.subTest(state=state, required=required):
                    self.assertNotEqual(
                        self.run_verifier(required, True, analysis=state).returncode, 0
                    )

    def test_400_or_transient_failure_false_output_still_blocks_required_publication(self):
        # The provider may warn and return success on 503/network errors.
        # Its results_published=false is sufficient to reject that outcome.
        result = self.run_verifier("true", "false", analysis="success")
        self.assertNotEqual(result.returncode, 0)

    def test_shell_metacharacters_are_parsed_as_data(self):
        result = self.run_verifier(True, 'true"; print("fabricated receipt"); #')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("fabricated receipt", result.stdout)


class WorkflowSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source, cls.document = actual_workflow()

    def test_exact_existing_publication_conditions_are_used_at_both_sites(self):
        analysis = self.document["jobs"]["analysis"]
        action = next(step for step in analysis["steps"] if step.get("id") == "scorecard")
        self.assertEqual(analysis["outputs"]["publication_required"], EXPECTED_EXPRESSION)
        self.assertEqual(action["with"]["publish_results"], EXPECTED_EXPRESSION)
        self.assertEqual(action["with"]["fail_on_publish_error"], "true")
        self.assertEqual(
            self.document["on"]["workflow_call"]["inputs"]["publish-results"]["type"],
            "boolean",
        )

    def test_one_invocation_and_only_analysis_can_request_oidc(self):
        jobs = self.document["jobs"]
        self.assertEqual(set(jobs), {"analysis", "verify-publication", "code-scanning"})
        sites = [
            (name, step) for name, job in jobs.items() for step in job["steps"]
            if step.get("uses", "").startswith("ossf/scorecard-action@")
        ]
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0][0], "analysis")
        self.assertEqual(
            [name for name, job in jobs.items()
             if job.get("permissions", {}).get("id-token") == "write"],
            ["analysis"],
        )
        self.assertEqual(self.document["permissions"], {"contents": "read"})
        self.assertEqual(jobs["verify-publication"]["permissions"], {})
        self.assertEqual(jobs["analysis"]["permissions"],
                         {"contents": "read", "actions": "read", "id-token": "write"})
        self.assertEqual(jobs["code-scanning"]["permissions"],
                         {"actions": "read", "contents": "read", "security-events": "write"})

    def test_verifier_runs_after_analysis_and_uses_json_serialized_real_outputs(self):
        analysis = self.document["jobs"]["analysis"]
        verification = self.document["jobs"]["verify-publication"]
        self.assertEqual(analysis["outputs"]["results_published"],
                         "${{ steps.scorecard.outputs.results_published }}")
        self.assertEqual(
            self.document["on"]["workflow_call"]["outputs"]["results_published"]["value"],
            "${{ jobs.analysis.outputs.results_published }}",
        )
        self.assertEqual(verification["needs"], "analysis")
        self.assertEqual(verification["if"], "${{ always() }}")
        self.assertEqual(len(verification["steps"]), 1)
        step = verification["steps"][0]
        self.assertEqual(step["env"], {
            "ANALYSIS_RESULT": "${{ needs.analysis.result }}",
            "PUBLICATION_REQUIRED_JSON":
                "${{ toJSON(needs.analysis.outputs.publication_required) }}",
            "RESULTS_PUBLISHED_JSON":
                "${{ toJSON(needs.analysis.outputs.results_published) }}",
        })
        self.assertNotIn("${{", step["run"])
        self.assertNotIn("uses", step)

    def test_pinned_actions_and_sarif_survive_strict_publication_failure(self):
        jobs = self.document["jobs"]
        uses = [step["uses"] for job in jobs.values() for step in job["steps"]
                if "uses" in step]
        self.assertEqual(uses, PINNED_ACTIONS)
        analysis_steps = jobs["analysis"]["steps"]
        self.assertEqual(analysis_steps[0]["with"], {"egress-policy": "audit"})
        self.assertEqual(analysis_steps[1]["with"], {"persist-credentials": "false"})
        artifact = analysis_steps[-1]
        self.assertEqual(artifact["if"], "${{ always() }}")
        self.assertEqual(artifact["with"], {
            "name": "scorecard-results", "path": "results.sarif",
            "if-no-files-found": "error", "retention-days": "7",
        })
        upload = jobs["code-scanning"]
        self.assertEqual(upload["needs"], "analysis")
        self.assertEqual(upload["if"], "${{ !cancelled() }}")
        self.assertEqual(upload["steps"][0]["with"], {"name": "scorecard-results"})
        self.assertEqual(upload["steps"][1]["with"],
                         {"sarif_file": "results.sarif", "category": "scorecard"})

    def test_effect_observations_have_one_scan_checkout_and_hardener(self):
        observed = gate.analyze_workflow_source(self.source, path=gate.SCORECARD_REUSABLE)
        counts = Counter(effect.sink for effect in observed["effects"])
        for sink in ("github.security.scorecard_scan", "github.contents.checkout",
                     "runner.guard.configure", "runner.guard.telemetry",
                     "github.artifact.upload", "github.artifact.download",
                     "github.code_scanning.sarif_upload"):
            with self.subTest(sink=sink):
                self.assertEqual(counts[sink], 1)
        # These observations are not a complete effect receipt or approval.
        self.assertEqual(
            self.document["jobs"]["analysis"]["steps"][2]["with"]["repo_token"],
            "${{ secrets.repo-token || github.token }}",
        )

    def test_no_workflow_step_can_ignore_verification_or_action_failure(self):
        for job in self.document["jobs"].values():
            self.assertNotIn("continue-on-error", job)
            for step in job["steps"]:
                self.assertNotIn("continue-on-error", step)
        self.assertNotIn("|| true", self.source)
        self.assertNotIn("|| :", self.source)


if __name__ == "__main__":
    unittest.main()
