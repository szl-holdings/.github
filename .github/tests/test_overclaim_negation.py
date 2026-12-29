"""Regression fixtures for the org sweep and the reusable caller's B rule."""
import importlib.util
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("sweep", HERE / "scripts/overclaim_sweep.py")
sweep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sweep)


class MarkdownNegation(unittest.TestCase):
    def test_archived_advisory(self):
        text = '- **Λ = Conjecture 1** (advisory, *not* a theorem, *not* "proven trust").'
        self.assertEqual(sweep.grep_overclaims(text), [])

    def test_balanced_emphasis(self):
        for mark in ("*", "**", "***", "_", "__", "___"):
            for phrase in ("a theorem", "proved", "closed", "resolved", "solved", "proven"):
                line = f"Conjecture 1 is {mark}NOT{mark} {phrase}."
                with self.subTest(line=line):
                    self.assertEqual(sweep.grep_overclaims(line), [])

    def test_no_line_wide_exemption(self):
        for line in (
            "Conjecture 1 is proved, *not* resolved.",
            "Conjecture 1 is *not* proved but is resolved.",
            "Conjecture 1 is *not* proved. Conjecture 1 is proven.",
            "Conjecture 1 is **not* proved.",
            "Conjecture 1 is *not* only proved.",
            "Conjecture 1 is proven. It is *not* a theorem.",
        ):
            with self.subTest(line=line):
                hits = sweep.grep_overclaims(line)
                self.assertEqual(hits, [{"type": "conjecture1_proven", "line": 1, "text": line}])

    def test_rules_bound_to_reusable_workflow(self):
        workflow = (HERE / "workflows/reusable-overclaim-guard.yml").read_text(encoding="utf-8")
        for name, regex in (("CLAIM", sweep._B_RE), ("EXCLUDE", sweep._B_EXCLUDE_RE),
                            ("NEGATED", sweep._B_NEGATED_PREDICATE_RE)):
            self.assertIn(f'{name} = re.compile(r"""{regex.pattern}""", re.IGNORECASE)', workflow)
        self.assertIn('if CLAIM.search(NEGATED.sub("", line)) and not EXCLUDE.search(line):', workflow)


if __name__ == "__main__":
    unittest.main()
