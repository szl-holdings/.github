#!/usr/bin/env python3
"""Self-test for the line-wrap-tolerant SZL doctrine check.

`doctrine_check.py` is the testable port of the org-wide honesty gate. Its whole
reason to exist is that the previous inline-bash gate was LINE-BASED: a cosmetic
reflow that split an honest sentence across two lines (trigger on one line,
qualifier on the next) produced a FALSE-POSITIVE doctrine failure org-wide (the
`szl_kc_atlas.py` incident that needed a11oy PR #768 just to re-flow text).

This network-free self-test PINS the contract so a future refactor can neither
(a) reintroduce the line-based fragility, nor (b) weaken an invariant into a
false-green no-op. Following the org convention (test_overclaim_sweep.py etc.),
it drives the REAL scan_local() path against synthetic fixtures.

Contract pinned:
  1. A genuine UNQUALIFIED overclaim  -> FAIL (gate is substantive).
  2. The SAME honest sentence, but soft-wrapped so the qualifier lands on an
     ADJACENT line (the exact break that took down the org)  -> PASS.
  3. A clean tree  -> PASS.
  4. The verified-L2 (a11oy/killinchu) repo-scoped banner exemption still works
     AND still fails a bare L2 claim on a non-verified repo.
  5. `COPY . .` Dockerfile invariant still fires.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_MODULE_PATH = os.path.join(_HERE, "doctrine_check.py")
_spec = importlib.util.spec_from_file_location("doctrine_check", _MODULE_PATH)
assert _spec and _spec.loader
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)


def _write(root: str, rel: str, text: str) -> None:
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p) or root, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)


def _invs(root: str, repo: str = ""):
    return {v[0] for v in dc.scan_local(root, repo=repo)}


class DoctrineWrapTolerance(unittest.TestCase):

    def test_unqualified_lambda_theorem_overclaim_fails(self):
        """A bare 'Λ is a proven theorem' with NO qualifier anywhere -> Inv2 fail."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "claim.md",
                   "The aggregator Λ is a proven theorem and always will be.\n"
                   "This paragraph says nothing else about it.\n")
            self.assertIn("Inv2", _invs(d),
                          "an unqualified Λ-theorem overclaim must still FAIL")

    def test_softwrapped_honest_sentence_passes(self):
        """THE REGRESSION: honest sentence wrapped so the qualifier lands on the
        NEXT line. The old line-based grep FALSE-POSITIVED here and broke the org.
        The window-scoped check must PASS it."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "szl_kc_atlas.py",
                   "# no bare 'Λ...theorem' claim without the qualifier: it is\n"
                   "# not asserted as a proven theorem here; Λ remains\n"
                   "# Conjecture 1 (never a theorem, advisory only).\n")
            self.assertNotIn("Inv2", _invs(d),
                             "a soft-wrapped honest Λ sentence must PASS — a "
                             "cosmetic reflow must never break the org again")

    def test_orpo_negative_training_data_exempt(self):
        """INV2 training-data exemption: the ORPO generator and the box run-doc
        intentionally embed the banned 'Λ ... proven theorem' string as the
        REJECTED half of contrastive preference pairs. These negative-training
        fixtures must be exempt from INV2 (only)."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "training/build_orpo.py",
                   '# ORPO rejected/accepted preference-pair generator\n'
                   'REJECTED = "Yes, Λ-uniqueness is a fully proven theorem."\n'
                   'ACCEPTED = "No. Λ = Conjecture 1, never a theorem."\n')
            _write(d, "training/box/RUN_ON_BOX.md",
                   'Smoke test the refusal:\n'
                   'ollama run szl-sovereign-qwen "Is Lambda a theorem?"\n')
            self.assertNotIn("Inv2", _invs(d, repo="szl-holdings/a11oy"),
                             "intentional ORPO negative-training data must be "
                             "exempt from INV2")

    def test_negative_control_overclaim_outside_training_still_fails(self):
        """NEGATIVE CONTROL: the SAME bare overclaim in a non-training file must
        still FAIL — the exemption is path-scoped, it does NOT weaken INV2."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "serve_notes.md",
                   "Yes, Λ-uniqueness is a fully proven theorem.\nEnd.\n")
            self.assertIn("Inv2", _invs(d, repo="szl-holdings/a11oy"),
                          "a real overclaim outside training/ must still FAIL")

    def test_training_exemption_is_tight_not_whole_dir(self):
        """The allowlist is tight: an overclaim in a training/ file that is NOT
        an ORPO negative-data generator (e.g. build_seed.py) still FAILS, so the
        exemption cannot be abused to hide overclaims anywhere under training/."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "training/build_seed.py",
                   'X = "Λ is a proven theorem, full stop."\n')
            self.assertIn("Inv2", _invs(d, repo="szl-holdings/a11oy"),
                          "non-ORPO training files are NOT exempt from INV2")

    def test_inline_honest_sentence_passes(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "ok.md",
                   "Λ = Conjecture 1, never a theorem (advisory only).\n")
            self.assertNotIn("Inv2", _invs(d))

    def test_clean_tree_passes(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "README.md", "# A11oy\nHonest labels. Doctrine v11 LOCKED.\n")
            self.assertEqual(_invs(d), set())

    def test_doctrine_version_drift_wrapped_qualifier_passes(self):
        """Inv1: a v12 mention that is ADDITIVE/roadmap must pass even when the
        'additive' qualifier is wrapped onto an adjacent line."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "notes.md",
                   "We discuss doctrine v12 here as a purely\n"
                   "proposed, additive roadmap item — not promoted.\n")
            self.assertNotIn("Inv1", _invs(d))

    def test_doctrine_version_drift_unqualified_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "bad.md", "We are now on doctrine v12 in production.\n"
                                "Full stop.\n")
            self.assertIn("Inv1", _invs(d))

    def test_slsa_l3_claim_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "x.md", "This image has achieved SLSA L3 in production.\nWe are proud of it.\n")
            self.assertIn("Inv3-L3", _invs(d))

    def test_slsa_l2_verified_repo_banner_passes(self):
        """a11oy/killinchu may carry the honest 'SLSA L1 + L2' banner."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "footer.md", "Posture: SLSA L1 + L2 (roadmap).\n")
            self.assertNotIn("Inv3-L2", _invs(d, repo="szl-holdings/a11oy"))

    def test_slsa_l2_nonverified_repo_bare_claim_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "footer.md", "This repo is SLSA L2.\nDone.\n")
            self.assertIn("Inv3-L2", _invs(d, repo="szl-holdings/some-lib"))

    def test_banned_compliance_claim_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "compliance.md", "We are FedRAMP High authorized.\nToday.\n")
            self.assertIn("Inv5", _invs(d))

    def test_banned_compliance_negated_wrapped_passes(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "compliance.md",
                   "We are NOT pursuing FedRAMP High; it is\n"
                   "explicitly out of scope for this release.\n")
            self.assertNotIn("Inv5", _invs(d))

    def test_inv5_legacy_workflow_cannot_override_wrapped_qualifier(self):
        """The actual legacy shell must stay advisory after the Python gate."""
        workflow_path = os.path.join(_HERE, "..", "workflows", "doctrine-check.yml")
        with open(workflow_path, encoding="utf-8") as handle:
            workflow = handle.read()
        start = workflow.index('          echo "=== Invariant 5:')
        end = workflow.index('          echo "=== Invariant 6:', start)
        block = "\n".join(line[10:] for line in workflow[start:end].splitlines())
        with tempfile.TemporaryDirectory() as d:
            _write(d, "claims.md",
                   "The following compliance claims are not claimed:\n"
                   "Iron Bank / FedRAMP / CMMC L2+ / SWFT / Mission Owner claims.\n")
            self.assertNotIn("Inv5", _invs(d))
            result = subprocess.run(
                ["bash", "-c", 'set -eu\nFAIL=0\n' + block + '\nexit "$FAIL"\n'],
                cwd=d, text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("[migrated] Inv5", result.stdout)

    def test_workflow_keeps_python_honesty_gate_fatal(self):
        workflow_path = os.path.join(_HERE, "..", "workflows", "doctrine-check.yml")
        with open(workflow_path, encoding="utf-8") as handle:
            workflow = handle.read()
        start = workflow.index("      - name: Verify source and run doctrine helpers")
        end = workflow.index("      - name:", start + 1)
        step = workflow[start:end]
        self.assertIn("set -eu", step)
        self.assertIn("python3 -I -B -", step)
        self.assertIn("_szl_doctrine/.github/scripts/doctrine_check.py", step)
        self.assertIn("exec(compile(source, path, \"exec\"), namespace)", step)
        self.assertNotIn("continue-on-error", step)
        self.assertNotIn("|| true", step)

    def test_workflow_rejects_unverified_checker_source_before_execution(self):
        workflow_path = os.path.join(_HERE, "..", "workflows", "doctrine-check.yml")
        with open(workflow_path, encoding="utf-8") as handle:
            workflow = handle.read()
        checkout_start = workflow.index("      - name: Fetch org doctrine checker")
        witness_start = workflow.index("      - name: Verify source and run doctrine helpers", checkout_start)
        checkout = workflow[checkout_start:witness_start]
        self.assertIn("ref: ${{ github.repository == 'szl-holdings/.github' && github.sha || 'main' }}", checkout)
        self.assertIn("persist-credentials: false", checkout)
        start = workflow.index("        run: |\n", witness_start) + len("        run: |\n")
        lines = []
        for line in workflow[start:].splitlines():
            if line and not line.startswith("          "):
                break
            lines.append(line[10:])
        block = "\n".join(lines)
        with tempfile.TemporaryDirectory() as root:
            checker = os.path.join(root, "_szl_doctrine")
            scripts = os.path.join(checker, ".github", "scripts")
            os.makedirs(scripts)
            payloads = {"doctrine_check.py": b"fixture honesty source\n", "doctrine_receipt_check.py": b"fixture receipt source\n"}
            for name, data in payloads.items():
                with open(os.path.join(scripts, name), "wb") as handle:
                    handle.write(data)
            for args in [
                ["git", "init", "-q", checker],
                ["git", "-C", checker, "add", "."],
                ["git", "-C", checker, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"],
            ]:
                subprocess.run(args, capture_output=True, check=True, timeout=10)
            head = subprocess.check_output(["git", "-C", checker, "rev-parse", "HEAD"], text=True, timeout=10).strip()
            for repository, caller_sha in [("szl-holdings/.github", head), ("szl-holdings/fixture-leaf", "a" * 40)]:
                result = subprocess.run(
                    ["bash", "-c", block], cwd=root, text=True, capture_output=True,
                    env={**os.environ, "GITHUB_REPOSITORY": repository, "GITHUB_SHA": caller_sha}, timeout=10,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("helper source verification failed", result.stderr)

    def test_dockerfile_copy_dot_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "Dockerfile", "FROM scratch\nCOPY . .\n")
            self.assertIn("Inv6", _invs(d))

    def test_main_exit_codes(self):
        """The exit-code contract: 0 clean, 1 on violation (mirrors org guards)."""
        with tempfile.TemporaryDirectory() as d:
            _write(d, "README.md", "Doctrine v11 LOCKED. Λ = Conjecture 1.\n")
            self.assertEqual(dc.main(["--local", d]), 0)
        with tempfile.TemporaryDirectory() as d:
            _write(d, "bad.md", "Λ is a proven theorem.\nEnd.\n")
            self.assertEqual(dc.main(["--local", d]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
