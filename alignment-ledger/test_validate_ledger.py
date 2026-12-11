"""Synthetic and real-example checks; no provider mutation or calls."""
import copy
import datetime as dt
import json
from pathlib import Path
import unittest

from validate_ledger import receipt, strict_json, validate

NOW = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)
ROOT = Path(__file__).resolve().parent
GH = "https://github.com/example/router/commit/" + "a" * 40
HF = "https://huggingface.co/api/spaces/example/router"
PY = "https://pypi.org/pypi/example-router/1.0/json"
CF = "https://example.com/evidence/worker-deployment"
STAMP = "2026-12-07T10:00:00Z"


def example():
    return {
        "schema_version": "szl.alignment-ledger/v1",
        "artifact_id": "example/router", "authority": "READ_ONLY", "status": "BLOCKED",
        "github": {"repository": "example/router", "commit_sha": "a" * 40, "ref": "main"},
        "huggingface": [{"id": "example/router", "kind": "space", "status": "OBSERVED",
                         "relation": "UNKNOWN", "revision": "b" * 40, "evidence": [HF]}],
        "pypi": [{"package": "example-router", "status": "OBSERVED", "version": "1.0",
                  "files": [{"filename": "example_router-1.0.whl", "sha256": "c" * 64}],
                  "evidence": [PY]}],
        "cloudflare": [{"surface": "edge", "status": "OBSERVED",
                        "deployment_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                        "version_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                        "evidence": [CF]}],
        "unknowns": ["Independent cross-provider source binding is not established."],
        "evidence": [{"kind": k, "url": u, "observed_at": STAMP}
                     for k, u in [("github", GH), ("huggingface", HF), ("pypi", PY), ("cloudflare", CF)]]
    }


class LedgerTest(unittest.TestCase):
    def check(self, mutate, expected):
        entry = example()
        mutate(entry)
        self.assertIn(expected, validate(entry, now=NOW))

    def test_valid_blocked_receipt(self):
        entry = example()
        self.assertEqual(validate(entry, now=NOW), [])
        result = receipt(json.dumps(entry).encode(), now=NOW)
        self.assertEqual(result["verdict"], "VALID_READ_ONLY")
        self.assertEqual(result["production_admission"], "NOT_GRANTED")
        self.assertFalse(result["provider_readback_performed"])

    def test_owner_approved_refused(self):
        self.check(lambda e: e.update(authority="OWNER_APPROVED"),
                   "authority:never_admitted_by_offline_validator")

    def test_aggregate_observed_refused(self):
        self.check(lambda e: e.update(status="OBSERVED"),
                   "status:unresolved_surfaces_cannot_be_aggregate_observed")

    def test_source_claim_requires_exact_revision(self):
        def change(e):
            e["huggingface"][0].update(relation="INDEPENDENTLY_VERIFIED", source_revision="d" * 40)
        self.check(change, "huggingface:source_commit_mismatch")

    def test_missing_revision(self):
        self.check(lambda e: e["huggingface"][0].pop("revision"),
                   "huggingface:missing_immutable_revision")

    def test_missing_pypi_files(self):
        self.check(lambda e: e["pypi"][0].pop("files"), "pypi:version_and_files_required")

    def test_bad_distribution_digest(self):
        def change(e):
            e["pypi"][0]["files"][0]["sha256"] = "not-a-digest"
        self.assertTrue(validate_after(change))

    def test_missing_deployment(self):
        self.check(lambda e: e["cloudflare"][0].pop("deployment_id"),
                   "cloudflare:missing_immutable_deployment_and_version")

    def test_no_provider_evidence(self):
        self.check(lambda e: e["evidence"].pop(1),
                   "huggingface:observed_requires_timestamped_provider_evidence")

    def test_missing_commit_evidence(self):
        self.check(lambda e: e["evidence"].pop(0), "github:missing_exact_commit_evidence")

    def test_future_evidence(self):
        self.check(lambda e: e["evidence"][0].update(observed_at="2099-01-01T00:00:00Z"),
                   "evidence:future_or_naive_timestamp")

    def test_duplicate_asset(self):
        self.check(lambda e: e["pypi"].append(copy.deepcopy(e["pypi"][0])),
                   "pypi:duplicate_asset")

    def test_empty_unknowns(self):
        self.check(lambda e: e.update(unknowns=[]), "unknowns:explicit_nonempty_reasons_required")

    def test_duplicate_json(self):
        result = receipt(b'{"status":"OBSERVED","status":"BLOCKED"}', now=NOW)
        self.assertEqual(result["verdict"], "INVALID")
        self.assertEqual(result["production_admission"], "NOT_GRANTED")

    def test_nonfinite_float_overflow(self):
        for token in (b"1e999", b"-1e999", b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(token=token):
                with self.assertRaises(ValueError):
                    strict_json(b'{"nested":[' + token + b']}')

    def test_finite_float_preserved(self):
        self.assertEqual(strict_json(b'{"x":[1.25,-2e3,0.0]}'),
                         {"x": [1.25, -2000.0, 0.0]})

    def test_existing_router_example(self):
        result = receipt((ROOT / "examples" / "szl-router.json").read_bytes(), now=NOW)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["production_admission"], "NOT_GRANTED")


def validate_after(change):
    entry = example()
    change(entry)
    return validate(entry, now=NOW)


if __name__ == "__main__":
    unittest.main()
