"""Synthetic network-free tests for the legacy dataset-card normalization."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from normalize_legacy_dataset import normalize_legacy_dataset_card as normalize, NormalizationError

PREFIX = b"---\ntags:\n  - szl-kind:corpus\n---\n\n"
HEADER = b"---\nlicense: apache-2.0\ntags:\n- lean4\n- mathematics\nsource:\n  revision: null\n---\n"
BODY = b"# Existing body\n\n---\nBody separator remains.\n"


class NormalizeTests(unittest.TestCase):
    def test_block_tags_exact_bytes(self):
        raw = PREFIX + HEADER + BODY
        expected = HEADER.replace(b"- lean4", b'- "szl-kind:corpus"\n- lean4') + BODY
        self.assertEqual(normalize(raw), expected)
        self.assertEqual(normalize(expected), expected)

    def test_indented_block_tag(self):
        card = b"---\nlicense: apache-2.0\ntags:\n  - lean4\n---\n"
        self.assertEqual(normalize(PREFIX + card + BODY),
                         card.replace(b"  - lean4", b'  - "szl-kind:corpus"\n  - lean4') + BODY)

    def test_flow_tags(self):
        card = b"---\ntags: [governed-ai, provenance]\nlicense: apache-2.0\n---\n"
        self.assertEqual(normalize(PREFIX + card + BODY),
                         card.replace(b"[governed-ai", b'["szl-kind:corpus", governed-ai') + BODY)

    def test_empty_flow_tags(self):
        card = b"---\ntags: []\nlicense: apache-2.0\n---\n"
        self.assertEqual(normalize(PREFIX + card + BODY),
                         card.replace(b"[]", b'["szl-kind:corpus"]') + BODY)

    def test_crlf_and_unicode_body(self):
        body = "# Théorème\r\n".encode("utf8")
        raw = (PREFIX + HEADER).replace(b"\n", b"\r\n") + body
        expected = HEADER.replace(b"- lean4", b'- "szl-kind:corpus"\n- lean4').replace(b"\n",b"\r\n")+body
        self.assertEqual(normalize(raw), expected)
        self.assertEqual(normalize(expected), expected)

    def test_already_tagged_and_same_license_prefix(self):
        tagged = HEADER.replace(b"- lean4", b"- szl-kind:corpus\n- lean4")
        same = PREFIX.replace(b"tags:", b"license: apache-2.0\ntags:")
        self.assertEqual(normalize(same + tagged + BODY), tagged + BODY)

    def test_conflict(self):
        with self.assertRaisesRegex(NormalizationError, "CONFLICTING_LICENSE"):
            normalize(PREFIX.replace(b"tags:", b"license: mit\ntags:") + HEADER + BODY)
        with self.assertRaisesRegex(NormalizationError, "CONFLICTING_CLASSIFIER"):
            normalize(PREFIX + HEADER.replace(b"- lean4", b"- szl-kind:evidence") + BODY)

    def test_missing_license_no_inference(self):
        with self.assertRaisesRegex(NormalizationError, "EXPLICIT_LICENSE_REQUIRED"):
            normalize(PREFIX + HEADER.replace(b"license: apache-2.0\n", b"") + BODY)
        with self.assertRaises(NormalizationError):
            normalize(PREFIX + BODY)

    def test_malformed_or_duplicate(self):
        for marker in (b"license: [\n", b"license: apache-2.0\nlicense: mit\n",
                       b"license: apache-2.0\nsource: {a: 1, a: 2}\n"):
            with self.subTest(marker=marker), self.assertRaises(NormalizationError):
                normalize(PREFIX + HEADER.replace(b"license: apache-2.0\n", marker) + BODY)

    def test_alias_and_tag_rejected(self):
        for marker in (b"source: &a {revision: null}\n", b"source: *a\n", b"source: !unsafe foo\n"):
            with self.subTest(marker=marker), self.assertRaises(NormalizationError):
                normalize(PREFIX + HEADER.replace(b"source:\n  revision: null\n",marker) + BODY)

    def test_unrecognized_prefix_is_not_discarded(self):
        for prefix in (PREFIX.replace(b"tags:", b"title: other\ntags:"), PREFIX.replace(b"szl-kind:corpus",b"other")):
            with self.subTest(prefix=prefix), self.assertRaises(NormalizationError):
                normalize(prefix + HEADER + BODY)

    def test_third_header_holds(self):
        with self.assertRaisesRegex(NormalizationError, "AMBIGUOUS_THIRD_HEADER"):
            normalize(PREFIX + HEADER + HEADER + BODY)

    def test_tag_values_must_be_strings(self):
        with self.assertRaises(NormalizationError):
            normalize(PREFIX + HEADER.replace(b"- lean4",b"- false") + BODY)

    def test_bound(self):
        with self.assertRaises(NormalizationError):
            normalize(b"x"* (1024*1024+1))



class ExistingLintRegression(unittest.TestCase):
    def test_legacy_prefix_rejected_even_when_first_block_has_license(self):
        import lint
        for prefix in (PREFIX, PREFIX.replace(b"tags:", b"license: apache-2.0\ntags:"),
                       PREFIX.replace(b"szl-kind:corpus", b"szl-kind:evidence")):
            with self.subTest(prefix=prefix):
                raw = prefix + HEADER + BODY
                with self.assertRaisesRegex(lint.CardError, "second YAML front matter"):
                    lint.split_front_matter(raw.decode("utf-8"))
                fixed = normalize(raw)
                meta, body, _ = lint.split_front_matter(fixed.decode("utf-8"))
                self.assertEqual(meta["license"], "apache-2.0")
                self.assertEqual(body.encode("utf-8"), BODY)

    def test_ordinary_markdown_rule_not_reclassified_by_checker(self):
        import lint
        raw = HEADER + b"\n---\n# A body separator\n"
        meta, body, _ = lint.split_front_matter(raw.decode("utf-8"))
        self.assertEqual(meta["license"], "apache-2.0")
        self.assertEqual(body.encode("utf-8"), b"\n---\n# A body separator\n")

    def test_declared_license_values_stay_exact(self):
        for declaration in (b"apache-2.0", b"cc-by-4.0", b"mit", b"cc-by-sa-4.0", b"other"):
            with self.subTest(declaration=declaration):
                licensed = HEADER.replace(b"license: apache-2.0",
                                         b"license: " + declaration)
                if declaration == b"other":
                    licensed = licensed.replace(b"tags:", b"license_name: Example terms\nlicense_link: https://example.invalid/terms\ntags:")
                fixed = normalize(PREFIX + licensed + BODY)
                self.assertEqual(fixed, licensed.replace(b"- lean4", b'- "szl-kind:corpus"\n- lean4') + BODY)

    def test_missing_or_nonstring_license_never_inferred(self):
        for marker in (b"", b"license: null\n", b"license: []\n", b"license: true\n"):
            with self.subTest(marker=marker):
                with self.assertRaisesRegex(NormalizationError, "EXPLICIT_LICENSE_REQUIRED"):
                    normalize(PREFIX + HEADER.replace(b"license: apache-2.0\n", marker) + BODY)


if __name__ == "__main__":
    unittest.main()
