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

ORG = "szl-holdings"
SIGNED = {"type": "required_signatures"}
CHECKS = {"type": "required_status_checks"}


class FakeApi:
    def __init__(self, repos, responses):
        self.repos = repos
        self.responses = responses
        self.calls = 0

    def get(self, path, params=None):
        self.calls += 1
        return self.responses.get(path, (None, 404))

    def paged(self, path, per_page=100, cap=500):
        return self.repos


def make_repo(name, private=False):
    return {
        "name": name,
        "private": private,
        "archived": False,
        "license": {"key": "apache-2.0"},
        "description": "estate repository",
        "allow_forking": True,
        "default_branch": "main",
        "pushed_at": "2026-12-14T00:00:00Z",
    }


def branch_findings(protection, rulesets, details, branch_ref="~DEFAULT_BRANCH"):
    name = "probe-repo"
    repos = [make_repo(name, private=True)]
    responses = {
        f"/repos/{ORG}/{name}/branches/main/protection": protection,
        f"/repos/{ORG}/{name}/rulesets": rulesets,
    }
    for ruleset_id, detail in details.items():
        if isinstance(detail, tuple) and len(detail) == 2 and isinstance(detail[0], dict):
            body = dict(detail[0])
            body.setdefault("conditions", {"ref_name": {"include": [branch_ref], "exclude": []}})
            detail = (body, detail[1])
        responses[f"/repos/{ORG}/{name}/rulesets/{ruleset_id}"] = detail
    board = scorecard.Board()
    scorecard.audit_repos(FakeApi(repos, responses), ORG, board, 300, 40)
    return {f["check"]: f for f in board.findings}


class RulesetAuthorityTest(unittest.TestCase):
    def test_ruleset_only_repo_reports_enforced_controls(self):
        found = branch_findings(
            (None, 404),
            ([{"id": 7, "target": "branch"}], 200),
            {7: ({"id": 7, "enforcement": "active", "rules": [SIGNED, CHECKS]}, 200)},
        )
        self.assertEqual(found["branch.signed_commits_required"]["state"], "PASS")
        self.assertEqual(found["branch.required_checks_present"]["state"], "PASS")

    def test_legacy_protection_without_signatures_still_reads_rulesets(self):
        found = branch_findings(
            ({"required_signatures": {"enabled": False},
              "required_status_checks": {"contexts": []},
              "allow_force_pushes": {"enabled": False}}, 200),
            ([{"id": 9, "target": "branch"}], 200),
            {9: ({"id": 9, "enforcement": "active", "rules": [SIGNED, CHECKS]}, 200)},
        )
        self.assertEqual(found["branch.signed_commits_required"]["state"], "PASS")
        self.assertEqual(found["branch.required_checks_present"]["state"], "PASS")

    def test_evaluate_only_ruleset_does_not_clear_drift(self):
        found = branch_findings(
            (None, 404),
            ([{"id": 11, "target": "branch"}], 200),
            {11: ({"id": 11, "enforcement": "evaluate", "rules": [SIGNED, CHECKS]}, 200)},
        )
        self.assertEqual(found["branch.signed_commits_required"]["state"], "FAIL")
        self.assertEqual(found["branch.required_checks_present"]["state"], "FAIL")

    def test_unprotected_repo_fails_both_controls(self):
        found = branch_findings((None, 404), ([], 200), {})
        self.assertEqual(found["branch.signed_commits_required"]["state"], "FAIL")
        self.assertEqual(found["branch.required_checks_present"]["state"], "FAIL")
        self.assertIn("probe-repo", found["branch.signed_commits_required"]["detail"])

    def test_ruleset_scoped_to_another_branch_does_not_clear_drift(self):
        found = branch_findings(
            (None, 404),
            ([{"id": 21, "target": "branch"}], 200),
            {21: ({"id": 21, "enforcement": "active", "rules": [SIGNED, CHECKS]}, 200)},
            branch_ref="refs/heads/release/*",
        )
        self.assertEqual(found["branch.signed_commits_required"]["state"], "FAIL")
        self.assertEqual(found["branch.required_checks_present"]["state"], "FAIL")

    def test_ruleset_excluding_default_branch_does_not_clear_drift(self):
        found = branch_findings(
            (None, 404),
            ([{"id": 22, "target": "branch"}], 200),
            {22: ({"id": 22, "enforcement": "active", "rules": [SIGNED, CHECKS],
                   "conditions": {"ref_name": {"include": ["~ALL"],
                                               "exclude": ["~DEFAULT_BRANCH"]}}}, 200)},
        )
        self.assertEqual(found["branch.signed_commits_required"]["state"], "FAIL")

    def test_ruleset_naming_the_default_ref_clears_drift(self):
        found = branch_findings(
            (None, 404),
            ([{"id": 23, "target": "branch"}], 200),
            {23: ({"id": 23, "enforcement": "active", "rules": [SIGNED, CHECKS],
                   "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}, 200)},
        )
        self.assertEqual(found["branch.signed_commits_required"]["state"], "PASS")

    def test_unreadable_protection_is_unresolved_not_drift(self):
        found = branch_findings((None, 403), ([], 200), {})
        self.assertEqual(found["branch.protection_readable"]["label"], "UNAVAILABLE")
        self.assertNotEqual(found["branch.signed_commits_required"]["state"], "FAIL")
        self.assertNotEqual(found["branch.required_checks_present"]["state"], "FAIL")

    def test_gated_repository_without_permission_is_not_unsigned(self):
        found = branch_findings((None, 404), (None, 403), {})
        self.assertEqual(found["branch.protection_readable"]["label"], "UNAVAILABLE")
        self.assertNotEqual(found["branch.signed_commits_required"]["state"], "FAIL")


if __name__ == "__main__":
    unittest.main()
