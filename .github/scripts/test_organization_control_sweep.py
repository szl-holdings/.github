#!/usr/bin/env python3
"""Source contract for the protected-main organization control sweep."""
from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/organization-control-sweep.yml"


class OrganizationControlSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = WORKFLOW.read_text(encoding="utf-8")

    def test_runs_sweeps_only_outside_pull_requests(self) -> None:
        self.assertIn("github.event_name != 'pull_request'", self.source)
        self.assertIn("branches: [main]", self.source)
        self.assertIn("workflow_dispatch: {}", self.source)

    def test_executes_all_four_canonical_controls(self) -> None:
        required = (
            ".github/scripts/ci_health_digest.py",
            ".github/scripts/license_consistency.py",
            ".github/scripts/hf_license_consistency.py",
            ".github/scripts/public_repo_link_check.py",
            "--include-private",
            "--min-private 1",
            "--min-private 5",
            "--scan-docs",
            "--check-deep-links",
            "--fail-on-missing",
        )
        for marker in required:
            self.assertIn(marker, self.source, marker)

    def test_reports_are_immutable_and_not_pushed(self) -> None:
        self.assertIn("retention-days: 90", self.source)
        self.assertNotIn("git push", self.source)
        self.assertNotIn("git commit", self.source)
        self.assertNotIn("createPullRequest", self.source)

    def test_live_issue_writers_share_one_non_cancelling_lock(self) -> None:
        # This dependency-free source contract runs before PyYAML is installed.
        # Exact structural parsing is covered by the effect-gate regression.
        digest = WORKFLOW.with_name("ci-health-digest.yml").read_text(encoding="utf-8")
        lock = (
            "      group: ci-health-issue-szl-holdings-github\n"
            "      cancel-in-progress: false\n"
        )
        for source in (self.source, digest):
            self.assertIn(lock, source)
        health = self.source.split("  organization-health:\n", 1)[1].split("  github-license:\n", 1)[0]
        self.assertEqual(health.count("    concurrency:\n" + lock), 1)
        self.assertIn("    if: github.event_name != 'pull_request'\n", health)
        self.assertIn("    permissions:\n      contents: read\n      issues: write\n", health)
        self.assertNotIn("    concurrency:\n" + lock, self.source.split("  contract:\n", 1)[1].split("  organization-health:\n", 1)[0])
        self.assertIn("  group: organization-control-sweep-${{ github.ref }}\n  cancel-in-progress: true\n", self.source)

    def test_private_coverage_and_fail_closed_tokens_remain_explicit(self) -> None:
        required = (
            "secrets.SZL_GITHUB_TOKEN",
            "secrets.HF_ORG_TOKEN",
            "QILLQAQ_CLIENT_ID",
            "QILLQAQ_PRIVATE_KEY",
            "Enforce organization-health result",
            "Enforce GitHub-license result",
            "Enforce Hugging Face-license result",
            "Enforce public-link result",
        )
        for marker in required:
            self.assertIn(marker, self.source, marker)


if __name__ == "__main__":
    unittest.main(verbosity=2)
