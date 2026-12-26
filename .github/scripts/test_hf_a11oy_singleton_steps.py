#!/usr/bin/env python3
"""Regression tests for hf_a11oy_singleton_steps.py (stdlib only)."""
import json
import pathlib
import sys
import tempfile
import unittest

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import hf_a11oy_singleton_steps as steps  # noqa: E402

ROOT = SCRIPT_DIR.parent.parent
EXPR = "\x24{{"


def _tree(tmp, files):
    for rel, text in files.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp


class StepsTest(unittest.TestCase):
    def test_contract_scan_flags_retired_logic(self):
        with tempfile.TemporaryDirectory() as t:
            root = _tree(pathlib.Path(t), {
                ".github/workflows/other.yml": "run: python hf_estate_canonicalize.py\n",
                ".github/scripts/ok.py": "print('fine')\n",
            })
            self.assertEqual(steps.contract_scan(root), 2)

    def test_contract_scan_ignores_tests_and_self(self):
        with tempfile.TemporaryDirectory() as t:
            root = _tree(pathlib.Path(t), {
                ".github/workflows/hf-estate-upgrade.yml": "duplicate_repo(\n",
                ".github/scripts/test_x.py": "select-newest-a11oy-source\n",
                ".github/scripts/hf_a11oy_singleton_steps.py": "hf_estate_upgrade.py\n",
                ".github/scripts/ok.py": "print('fine')\n",
            })
            self.assertEqual(steps.contract_scan(root), 0)

    def test_repository_has_no_retired_logic(self):
        self.assertEqual(steps.contract_scan(ROOT), 0)

    def test_drift_report_fails_closed_on_errors(self):
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "drift.json"
            p.write_text(json.dumps({"errors": ["x"]}))
            self.assertEqual(steps.drift_report_check(p), 2)
            p.write_text(json.dumps({"status": "ok"}))
            self.assertEqual(steps.drift_report_check(p), 0)

    def test_summary_without_adjudicated_report(self):
        with tempfile.TemporaryDirectory() as t:
            out = pathlib.Path(t) / "summary.md"
            steps.summary(pathlib.Path(t) / "missing.json", "success", out)
            self.assertIn("FAILED: no adjudicated report", out.read_text())

    def test_summary_success(self):
        with tempfile.TemporaryDirectory() as t:
            rep = pathlib.Path(t) / "report.json"
            rep.write_text(json.dumps({
                "github_run_id": "1", "github_run_attempt": "2", "outcome": "SUCCEEDED",
                "canonical_flagship_space": {"repo_id": "SZLHOLDINGS/a11oy", "sha": "abc", "stage": "RUNNING"},
                "clone_absence": {"SZLHOLDINGS/old": True}, "summary": {"k": 1},
            }))
            out = pathlib.Path(t) / "summary.md"
            steps.summary(rep, "success", out)
            text = out.read_text()
            self.assertIn("Outcome: **SUCCEEDED**", text)
            self.assertIn("SZLHOLDINGS/old", text)

    def test_workflow_single_hf_credential_and_no_expressions_in_run(self):
        text = (ROOT / ".github/workflows/hf-estate-upgrade.yml").read_text(encoding="utf-8")
        self.assertNotIn("HF_ORG_TOKEN1", text)
        self.assertNotIn("secrets.HF_TOKEN", text)
        self.assertNotIn("python - <<", text)
        in_run, indent = False, 0
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("run:"):
                in_run, indent = True, len(line) - len(line.lstrip())
                continue
            if in_run and stripped and (len(line) - len(line.lstrip())) <= indent:
                in_run = False
            if in_run:
                self.assertNotIn(EXPR, line, line)

    def test_mode_and_enforce(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            out.write_text("")
            for event, inp, want in (("pull_request", "true", "false"), ("workflow_dispatch", "false", "false"),
                                     ("workflow_dispatch", "", "true"), ("schedule", "", "true")):
                out.write_text("")
                with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": event, "PUBLISH_INPUT": inp,
                                                  "GITHUB_OUTPUT": str(out)}, clear=False):
                    self.assertEqual(steps.mode(), 0)
                self.assertEqual(out.read_text().strip(), f"publish={want}")
        self.assertEqual(steps.enforce("0", "success"), 0)
        self.assertEqual(steps.enforce("", "success"), 2)
        self.assertEqual(steps.enforce("0", "failure"), 2)
        self.assertEqual(steps.enforce("3", "success"), 3)

    def test_credential_check_never_prints_value(self):
        import io, os
        from contextlib import redirect_stdout
        from unittest import mock
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"HF_ORG_TOKEN": "synthetic-test-only"}), redirect_stdout(buf):
            self.assertEqual(steps.credential_check(), 0)
        with mock.patch.dict(os.environ, {"HF_ORG_TOKEN": ""}), redirect_stdout(buf):
            self.assertEqual(steps.credential_check(), 2)
        self.assertNotIn("synthetic-test-only", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
