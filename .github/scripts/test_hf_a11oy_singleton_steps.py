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


    # --- least privilege / static artifact / no path checkout (gate-shaped) ---
    def test_workflow_least_privilege_and_static_evidence_name(self):
        text = (ROOT / ".github/workflows/hf-estate-upgrade.yml").read_text(encoding="utf-8")
        perms = text.split("permissions:", 1)[1].split("\n\n", 1)[0]
        self.assertEqual([ln.strip() for ln in perms.strip().splitlines()], ["contents: read"])
        self.assertNotIn("write", perms)
        self.assertNotIn("GH_TOKEN", text)
        self.assertNotIn("gh issue", text)
        self.assertIn("name: " + steps.EVIDENCE_ARTIFACT + "\n", text)
        for line in text.splitlines():
            if line.strip().startswith("name: hf-canonical-a11oy"):
                self.assertNotIn(EXPR, line)
            self.assertFalse(line.strip().startswith("overwrite:"), line)
        # Only the self checkout remains; no repository:/ref:/path: overrides.
        self.assertEqual(text.count("uses: actions/checkout@"), 1)
        for key in ("repository:", "path: a11oy", "ref: main"):
            self.assertNotIn(key, text)

    def _bare_repo(self, tmp):
        import subprocess
        src = tmp / "src"
        src.mkdir()
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(src)]
        subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
        (src / "Dockerfile").write_text("FROM scratch\n")
        subprocess.run(g + ["add", "."], check=True)
        subprocess.run(g + ["commit", "-qm", "c1"], check=True)
        sha = subprocess.run(g + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        return src, sha

    def test_fetch_source_pins_exact_main_without_credentials(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = pathlib.Path(t)
            src, sha = self._bare_repo(tmp)
            dest = tmp / "a11oy-source"
            self.assertEqual(steps.fetch_source(dest, remote=str(src)), 0)
            head = steps._git(["-C", str(dest), "rev-parse", "HEAD"]).stdout.strip()
            self.assertEqual(head, sha)
            # Retry into the same (now non-empty) destination fails closed: no stale reuse.
            self.assertEqual(steps.fetch_source(dest, remote=str(src)), 2)

    def test_fetch_source_fails_closed_when_main_moves(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            tmp = pathlib.Path(t)
            src, _ = self._bare_repo(tmp)
            real = steps._git
            def fake(args, cwd=None):
                proc = real(args, cwd=cwd)
                if args[:1] == ["ls-remote"]:
                    proc.stdout = ("f" * 40) + "\trefs/heads/main\n"
                return proc
            with mock.patch.object(steps, "_git", side_effect=fake):
                self.assertEqual(steps.fetch_source(tmp / "dest", remote=str(src)), 2)
            self.assertEqual(steps.fetch_source(tmp / "d2", remote=str(tmp / "missing")), 2)

    def _report_dir(self, tmp, run="7", attempt="2", source="b" * 40):
        rdir = tmp / "r"
        rdir.mkdir()
        (rdir / "report.json").write_text(json.dumps({
            "github_run_id": run, "github_run_attempt": attempt,
            "expected_github_source_sha": source, "outcome": "SUCCEEDED"}))
        (rdir / "drift.json").write_text(json.dumps({"status": "ok"}))
        return rdir

    def test_manifest_binds_attempt_and_hashes(self):
        import hashlib, os
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            tmp = pathlib.Path(t)
            rdir = self._report_dir(tmp)
            env = {"GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40,
                   "GITHUB_REPOSITORY": "szl-holdings/.github", "GITHUB_STEP_SUMMARY": str(tmp / "s.md")}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(steps.manifest(rdir, "b" * 40), 0)
                # Idempotent retry of the same step never overwrites a bound manifest.
                self.assertEqual(steps.manifest(rdir, "b" * 40), 2)
            m = json.loads((rdir / "evidence-manifest.json").read_text())
            self.assertEqual((m["github_run_id"], m["github_run_attempt"]), ("7", "2"))
            self.assertEqual(m["artifact"], steps.EVIDENCE_ARTIFACT)
            want = hashlib.sha256((rdir / "report.json").read_bytes()).hexdigest()
            self.assertEqual(m["files"]["report.json"]["sha256"], want)

    def test_manifest_rejects_stale_attempt_and_source_mismatch(self):
        import os
        from unittest import mock
        env = {"GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "3"}
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, env):
            tmp = pathlib.Path(t)
            rdir = self._report_dir(tmp)          # report from attempt 2, current is 3
            self.assertEqual(steps.manifest(rdir, "b" * 40), 2)
        env = {"GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "2"}
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, env):
            tmp = pathlib.Path(t)
            rdir = self._report_dir(tmp)
            self.assertEqual(steps.manifest(rdir, "c" * 40), 2)   # source mismatch
            self.assertEqual(steps.manifest(rdir, "short"), 2)
            (rdir / "report.json").unlink()
            self.assertEqual(steps.manifest(rdir, "b" * 40), 2)   # missing dependency
            self.assertFalse((rdir / "evidence-manifest.json").exists())

    def test_drift_requires_pinned_sha_and_resolves_allowlist_in_source_tree(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            tmp = pathlib.Path(t)
            self.assertEqual(steps.drift(tmp, "", tmp / "r" / "drift.json"), 2)
            seen = {}
            def fake_run(cmd, *a, **k):
                seen["cmd"] = cmd
                (tmp / "r" / "drift.json").write_text(json.dumps({"status": "ok"}))
                class P: returncode = 0
                return P()
            with mock.patch.object(steps.subprocess, "run", side_effect=fake_run):
                self.assertEqual(steps.drift(tmp, "b" * 40, tmp / "r" / "drift.json"), 0)
            allow = seen["cmd"][seen["cmd"].index("--allow") + 1]
            self.assertEqual(pathlib.Path(allow), tmp / ".github" / "hf-module-drift-allow.json")
            self.assertEqual(seen["cmd"][seen["cmd"].index("--github-ref") + 1], "b" * 40)


if __name__ == "__main__":
    unittest.main()
