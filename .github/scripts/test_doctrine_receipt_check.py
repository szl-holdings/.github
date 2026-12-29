#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import base64
import contextlib
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

MODULE = pathlib.Path(__file__).with_name("doctrine_receipt_check.py")


def load_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("doctrine_receipt_check", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOD = load_module()


class ReceiptCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data, mode="w"):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if mode == "wb":
            p.write_bytes(data)
        else:
            p.write_text(data, encoding="utf-8")
        return p

    def flat_valid(self):
        return {
            "doctrine": "v11",
            "lambda_uniqueness": "Conjecture 1",
        }

    def envelope(self, body=None):
        payload = self.flat_valid() if body is None else body
        return {
            "payloadType": "application/json",
            "payload": base64.b64encode(json.dumps(payload).encode()).decode(),
            "signatures": [{"sig": base64.b64encode(b"format-only-placeholder").decode()}],
        }

    def classify(self, rel, obj=None):
        if obj is None:
            obj = self.flat_valid()
        return MOD.classify_record(rel, obj)

    def scan(self, root=None):
        return MOD.scan_local(str(root or self.root))

    def run_cli(self, *args):
        proc = subprocess.run(
            [sys.executable, str(MODULE), *args],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc

    def test_legacy_valid(self):
        res = self.classify("receipt.json")
        self.assertEqual(res["classification"], "LEGACY_DOCTRINE_RECEIPT")
        self.assertEqual(res["errors"], [])

    def test_legacy_missing_fields(self):
        for obj in [{}, {"doctrine": "v11"}, {"lambda_uniqueness": "Conjecture 1"}]:
            with self.subTest(obj=obj):
                res = self.classify("r_receipt.json", obj)
                expected = "LEGACY_DOCTRINE_RECEIPT" if obj else "UNCLASSIFIED"
                self.assertEqual(res["classification"], expected)
                self.assertTrue(res["errors"])

    def test_legacy_wrong_types(self):
        for obj in [
            {"doctrine": 11, "lambda_uniqueness": "Conjecture 1"},
            {"doctrine": "v11", "lambda_uniqueness": 1},
        ]:
            with self.subTest(obj=obj):
                res = self.classify("r_receipt.json", obj)
                self.assertTrue(res["errors"])

    def test_legacy_wrong_values(self):
        for obj in [
            {"doctrine": "v12", "lambda_uniqueness": "Conjecture 1"},
            {"doctrine": "v11", "lambda_uniqueness": "theorem"},
            {"doctrine": "v11", "lambda_uniqueness": "Conjecture 10"},
        ]:
            with self.subTest(obj=obj):
                res = self.classify("r_receipt.json", obj)
                self.assertTrue(res["errors"])

    def test_declared_unknown_schema_cannot_fall_back_to_legacy(self):
        for schema in [None, "unknown/v1", 1, [], {}]:
            with self.subTest(schema=schema):
                res = self.classify("r_receipt.json", {**self.flat_valid(), "schema": schema})
                self.assertEqual(res["classification"], "UNCLASSIFIED")
                self.assertIn("unsupported declared schema", res["errors"])

    def test_declared_operational_schema_validates_its_profile_before_legacy(self):
        for schema, classification in [
            ("szl.ouroboros.receipt/1", "OPERATIONAL_OUROBOROS"),
            ("szl.mesh.lap.receipt/v1", "OPERATIONAL_MESH_LAP"),
        ]:
            with self.subTest(schema=schema):
                res = self.classify("r_receipt.json", {**self.flat_valid(), "schema": schema})
                self.assertEqual(res["classification"], classification)
                self.assertTrue(res["errors"])

    def test_declared_unknown_schema_cannot_fall_back_to_schema_document(self):
        for schema in [None, "unknown/v1"]:
            obj = {"schema": schema, "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object"}
            res = self.classify("schema_receipt.json", obj)
            self.assertEqual(res["classification"], "UNCLASSIFIED")
            self.assertTrue(res["errors"])

    def test_other_format_declarations_cannot_fall_back_to_legacy(self):
        for field in ["$schema", "launch_contract"]:
            for value in [None, "unknown/v1", 1, [], {}]:
                with self.subTest(field=field, value=value):
                    res = self.classify("fixture_receipt.json", {**self.flat_valid(), field: value})
                    self.assertEqual(res["classification"], "UNCLASSIFIED")
                    self.assertTrue(res["errors"])

    def test_declared_json_schema_validates_profile_before_legacy(self):
        base = {**self.flat_valid(), "$schema": "https://json-schema.org/draft/2020-12/schema"}
        for fields in [{}, {"type": {}}, {"type": "object", "properties": []}]:
            res = self.classify("fixture_receipt.json", {**base, **fields})
            self.assertEqual(res["classification"], "JSON_SCHEMA_DOCUMENT")
            self.assertTrue(res["errors"])
        res = self.classify("fixture_receipt.json", {**base, "type": "object"})
        self.assertEqual(res, {"classification": "JSON_SCHEMA_DOCUMENT", "errors": []})

    def test_mixed_format_declarations_fail_without_fallback(self):
        declarations = [("schema", "szl.ouroboros.receipt/1"),
                        ("$schema", "https://json-schema.org/draft/2020-12/schema"),
                        ("launch_contract", "szl.forge.launch-contract/v1")]
        for first in range(len(declarations)):
            for second in range(first + 1, len(declarations)):
                obj = {**self.flat_valid(), **dict([declarations[first], declarations[second]])}
                res = self.classify("fixture_receipt.json", obj)
                self.assertEqual(res["classification"], "UNCLASSIFIED")
                self.assertIn("ambiguous receipt format declarations", res["errors"])

    def test_dsse_declaration_extensions_do_not_replace_envelope_validation(self):
        obj = {**self.envelope(), "schema": "future-envelope-version",
               "$schema": None, "launch_contract": "unknown-extension"}
        self.assertEqual(self.classify("fixture.dsse", obj), {"classification": "DSSE_ENVELOPE", "errors": []})
        del obj["payload"]
        self.assertIn("missing payload", self.classify("fixture.dsse", obj)["errors"])

    def test_dsse_valid(self):
        obj = self.envelope()
        res = self.classify("demo.dsse", obj)
        self.assertEqual(res["classification"], "DSSE_ENVELOPE")
        self.assertEqual(res["errors"], [])

    def test_dsse_no_signatures(self):
        obj = self.envelope()
        del obj["signatures"]
        res = self.classify("x.dsse", obj)
        self.assertEqual(res["classification"], "DSSE_ENVELOPE")
        self.assertIn("missing signatures", res["errors"])

    def test_dsse_intoto(self):
        statement = {"_type": "https://in-toto.io/Statement/v1", "predicate": self.flat_valid()}
        res = self.classify("x.dsse", self.envelope(statement))
        self.assertEqual(res["classification"], "DSSE_ENVELOPE")
        self.assertEqual(res["errors"], [])

    def test_dsse_payload_type_mutations(self):
        for val in [None, 5, [], {}]:
            with self.subTest(val=val):
                obj = self.envelope()
                obj["payloadType"] = val
                res = self.classify("x.dsse", obj)
                self.assertTrue(res["errors"])

    def test_dsse_payload_mutations(self):
        cases = [
            {"payloadType": "application/json"},
            {"payloadType": "application/json", "payload": "!!!notb64!!!"},
            {"payloadType": "application/json", "payload": base64.b64encode(b"[1,2]").decode()},
        ]
        for obj in cases:
            with self.subTest(obj=obj):
                obj["signatures"] = [{"sig": ""}]
                res = self.classify("x.dsse", obj)
                self.assertTrue(res["errors"])

    def test_dsse_alias_does_not_replace_required_payload_type(self):
        obj = self.envelope()
        obj["payload_type"] = obj.pop("payloadType")
        res = self.classify("x.dsse", obj)
        self.assertIn("missing payloadType", res["errors"])

    def test_dsse_unknown_fields_are_ignored(self):
        obj = self.envelope()
        obj["future_envelope_field"] = {"version": 2}
        obj["payload_type"] = "unrecognized-extension"
        obj["signatures"][0]["future_signature_field"] = [1, 2]
        self.assertEqual(self.classify("x.dsse", obj)["errors"], [])

    def test_dsse_empty_scalars_and_optional_keyid_are_format_valid(self):
        for keyid in [None, "", "fixture-key"]:
            with self.subTest(keyid=keyid):
                obj = self.envelope()
                obj["payloadType"] = ""
                obj["signatures"] = [{"sig": ""}]
                if keyid is not None:
                    obj["signatures"][0]["keyid"] = keyid
                self.assertEqual(self.classify("x.dsse", obj)["errors"], [])
        self.write("format_only.dsse", json.dumps(obj))
        self.assertEqual(self.scan()["cryptographic_verification"], "NOT_PERFORMED")

    def test_dsse_signature_requires_present_sig(self):
        for signature in [{}, {"keyid": "fixture-key"}]:
            obj = self.envelope()
            obj["signatures"] = [signature]
            self.assertIn("signatures[0] missing sig", self.classify("x.dsse", obj)["errors"])

    def test_dsse_standard_and_urlsafe_base64_formats(self):
        body = json.dumps({**self.flat_valid(), "note": "\uffff\uffff\uffff"}, ensure_ascii=False).encode()
        for encoder in [base64.b64encode, base64.urlsafe_b64encode]:
            with self.subTest(encoder=encoder.__name__):
                obj = self.envelope()
                obj["payload"] = encoder(body).decode()
                obj["signatures"] = [{"sig": encoder(b"\xfb\xff").decode()}]
                if encoder is base64.urlsafe_b64encode:
                    self.assertTrue("-" in obj["payload"] or "_" in obj["payload"])
                    self.assertEqual(obj["signatures"][0]["sig"], "-_8=")
                self.assertEqual(self.classify("x.dsse", obj)["errors"], [])

    def test_dsse_signature_rejects_malformed_base64_and_keyid_types(self):
        for value in [None, 1, "not base64!", "\u00e9", "-+8=", "Z"]:
            obj = self.envelope()
            obj["signatures"] = [{"sig": value}]
            self.assertTrue(self.classify("x.dsse", obj)["errors"])
        for keyid in [None, 1, [], {}]:
            obj = self.envelope()
            obj["signatures"][0]["keyid"] = keyid
            self.assertIn("signatures[0].keyid must be a string", self.classify("x.dsse", obj)["errors"])

    def test_dsse_empty_payload_fails_project_json_doctrine_requirement(self):
        obj = self.envelope()
        obj["payload"] = ""
        res = self.classify("x.dsse", obj)
        self.assertTrue(any(error.startswith("invalid payload:") for error in res["errors"]))

    def test_dsse_signatures_mutations(self):
        payload = base64.b64encode(json.dumps(self.flat_valid()).encode()).decode()
        base = {"payloadType": "application/json", "payload": payload}
        for sig in [None, [], {}, [1], "sig"]:
            with self.subTest(sig=sig):
                obj = dict(base)
                obj["signatures"] = sig
                res = self.classify("x.dsse", obj)
                self.assertTrue(res["errors"])

    def test_dsse_signature_wrong_type(self):
        payload = base64.b64encode(json.dumps(self.flat_valid()).encode()).decode()
        obj = {
            "payloadType": "application/json",
            "payload": payload,
            "signatures": [{"keyid": "k", "sig": 42}],
        }
        res = self.classify("x.dsse", obj)
        self.assertTrue(res["errors"])

    def test_dsse_missing_predicate_dict(self):
        for predicate in [None, [], "not an object"]:
            statement = {"_type": "https://in-toto.io/Statement/v1", "predicate": predicate}
            res = self.classify("x.dsse", self.envelope(statement))
            self.assertTrue(res["errors"])

    def test_dsse_filename_blocks_flat(self):
        for name in ["demo.dsse", "dsse_record.json"]:
            with self.subTest(name=name):
                res = self.classify(name, self.flat_valid())
                self.assertTrue(res["errors"])

    def test_dsse_precedence_keys(self):
        for key in ["payloadType", "payload_type", "signatures"]:
            with self.subTest(key=key):
                obj = self.flat_valid()
                obj[key] = None
                res = self.classify("ordinary_receipt.json", obj)
                self.assertEqual(res["classification"], "DSSE_ENVELOPE")
                self.assertTrue(res["errors"])

    def test_dsse_schema_precedence(self):
        for field in ["schema", "format", "_type"]:
            obj = self.flat_valid()
            obj[field] = "example.dsse/v1"
            res = self.classify("ordinary_receipt.json", obj)
            self.assertEqual(res["classification"], "DSSE_ENVELOPE")
            self.assertTrue(res["errors"])

    def test_dsse_index_with_signatures_none_fails(self):
        obj = {"last_receipt": {"receipt_id": "demo"}, "receipt_count": 1, "signatures": None}
        res = self.classify("decision_receipt.json", obj)
        self.assertEqual(res["classification"], "DSSE_ENVELOPE")
        self.assertTrue(res["errors"])

    def test_decision_index_valid(self):
        obj = {
            "last_receipt": {"receipt_id": "demo"},
            "receipt_count": 1,
        }
        res = self.classify("decision_receipt.json", obj)
        self.assertEqual(res["classification"], "HISTORICAL_DECISION_INDEX")
        self.assertEqual(res["errors"], [])

    def test_decision_index_failures(self):
        cases = [
            {"last_receipt": {"receipt_id": "demo"}, "receipt_count": True},
            {"last_receipt": {"receipt_id": "demo"}, "receipt_count": 0},
            {"receipt_count": 1},
            {"last_receipt": {"receipt_id": "demo"}, "receipt_count": 1, "extra": 1},
        ]
        for obj in cases:
            with self.subTest(obj=obj):
                res = self.classify("decision_receipt.json", obj)
                self.assertTrue(res["errors"])

    def test_decision_index_wrong_filename_fails(self):
        res = self.classify("other_receipt.json", {
            "last_receipt": {"receipt_id": "demo"},
            "receipt_count": 1,
        })
        self.assertTrue(res["errors"])

    def test_ouroboros_valid(self):
        obj = {
            "schema": "szl.ouroboros.receipt/1",
            "lap": "LAP1",
            "title": "fixture",
            "ts_utc": "recorded",
            "seat": "fixture",
            "measured": {},
            "what_was_built": {},
            "device": {},
            "pack": {},
        }
        res = self.classify("ouroboros.json", obj)
        self.assertEqual(res["classification"], "OPERATIONAL_OUROBOROS")
        self.assertEqual(res["errors"], [])

    def test_ouroboros_schema_failures(self):
        for schema in [None, "unknown", None]:
            with self.subTest(schema=schema):
                obj = {"schema": schema, "lap": "LAP1"}
                res = self.classify("ouroboros.json", obj)
                self.assertTrue(res["errors"])

    def test_ouroboros_missing_schema_fails(self):
        obj = {"lap": "LAP1", "title": "fixture"}
        res = self.classify("ouroboros.json", obj)
        self.assertTrue(res["errors"])

    def test_ouroboros_wrong_field_types(self):
        base = {
            "schema": "szl.ouroboros.receipt/1",
            "lap": "LAP1",
            "title": "fixture",
            "ts_utc": "recorded",
            "seat": "fixture",
            "measured": {},
            "what_was_built": {},
            "device": {},
            "pack": {},
        }
        for field in ["lap", "title", "ts_utc", "seat"]:
            with self.subTest(field=field):
                obj = dict(base)
                obj[field] = 123
                res = self.classify("ouroboros.json", obj)
                self.assertTrue(res["errors"])

    def test_mesh_lap_valid(self):
        obj = {
            "schema": "szl.mesh.lap.receipt/v1",
            "lap": "LAP2-TEST",
            "ts_utc": "recorded",
            "seat": "fixture",
            "work": "fixture",
            "artifacts": [{}],
            "blockers": [],
            "zero_ledger": {},
        }
        res = self.classify("mesh.json", obj)
        self.assertEqual(res["classification"], "OPERATIONAL_MESH_LAP")
        self.assertEqual(res["errors"], [])

    def test_mesh_lap_wrong_types(self):
        base = {
            "schema": "szl.mesh.lap.receipt/v1",
            "lap": "LAP2-TEST",
            "ts_utc": "recorded",
            "seat": "fixture",
            "work": "fixture",
            "artifacts": [{}],
            "blockers": [],
            "zero_ledger": {},
        }
        for field in ["lap", "ts_utc", "seat", "work"]:
            with self.subTest(field=field):
                obj = dict(base)
                obj[field] = 1
                res = self.classify("mesh.json", obj)
                self.assertTrue(res["errors"])

    def test_unknown_fails(self):
        for obj in [{}, {"receipt_id": "opaque"}]:
            with self.subTest(obj=obj):
                res = self.classify("unknown.json", obj)
                self.assertEqual(res["classification"], "UNCLASSIFIED")
                self.assertTrue(res["errors"])

    def test_four_or_more_sorted(self):
        for i in range(4):
            self.write(f"{i}_receipt.json", json.dumps(self.flat_valid()))
        self.write("zz_report_receipt.json", json.dumps(self.flat_valid()))
        res = self.scan()
        paths = [f["path"] for f in res["files"]]
        self.assertEqual(paths, sorted(paths))
        self.assertGreaterEqual(len(paths), 4)

    def test_malformed_fourth_file_appears_and_fails(self):
        for i in range(3):
            self.write(f"{i}_receipt.json", json.dumps(self.flat_valid()))
        self.write("3_receipt.json", "{not json")
        res = self.scan()
        paths = [f["path"] for f in res["files"]]
        self.assertIn("3_receipt.json", paths)
        entry = next(f for f in res["files"] if f["path"].endswith("3_receipt.json"))
        self.assertTrue(entry["errors"])

    def test_glob_patterns(self):
        names = ["0_receipt.json", "szl_receipt_demo.json", "dsse_record.json", "record.dsse"]
        for name in names:
            self.write(name, json.dumps(self.flat_valid()))
        res = self.scan()
        paths = [f["path"] for f in res["files"]]
        for name in names:
            self.assertIn(name, paths)

    def test_names_containing_report_context_schema_checked(self):
        names = ["report_receipt.json", "context_receipt.json", "schema_receipt.json"]
        for name in names:
            self.write(name, json.dumps(self.flat_valid()))
        res = self.scan()
        paths = [f["path"] for f in res["files"]]
        for name in names:
            self.assertIn(name, paths)

    def test_sha_matches_exact_bytes(self):
        content = json.dumps(self.flat_valid()).encode()
        self.write("r_receipt.json", content.decode())
        res = self.scan()
        entry = res["files"][0]
        self.assertEqual(entry["sha256"], hashlib.sha256(content).hexdigest())

    def test_input_bytes_unchanged(self):
        content = json.dumps(self.flat_valid()).encode()
        self.write("r_receipt.json", content.decode())
        before = (self.root / "r_receipt.json").read_bytes()
        self.scan()
        self.assertEqual((self.root / "r_receipt.json").read_bytes(), before)

    def test_root_path_with_spaces(self):
        spaced = self.root / "my root"
        spaced.mkdir()
        self.write(str(spaced / "r_receipt.json"), json.dumps(self.flat_valid()))
        res = MOD.scan_local(str(spaced))
        self.assertEqual(len(res["files"]), 1)

    def test_ignores_git_and_subdir(self):
        (self.root / ".git").mkdir()
        self.write(".git/inner_receipt.json", json.dumps(self.flat_valid()))
        (self.root / "_szl_doctrine").mkdir()
        self.write("_szl_doctrine/inner_receipt.json", json.dumps(self.flat_valid()))
        self.write("top_receipt.json", json.dumps(self.flat_valid()))
        res = self.scan()
        paths = [f["path"] for f in res["files"]]
        self.assertEqual(paths, ["top_receipt.json"])

    def test_invalid_json_duplicate_key_nan_utf8_nonobject(self):
        self.write("bad_receipt.json", "{not json")
        self.write("dup_receipt.json", '{"a":1,"a":2}')
        self.write("nan_receipt.json", '{"a":NaN}')
        self.write("utf8_receipt.json", b"\xff\xfeinvalid", mode="wb")
        self.write("arr_receipt.json", "[1,2]")
        res = self.scan()
        self.assertEqual(len(res["files"]), 5)
        for entry in res["files"]:
            self.assertTrue(entry["errors"])

    def test_large_file_failed(self):
        content = "x" * 2000001
        self.write("big_receipt.json", content)
        res = self.scan()
        entry = next(f for f in res["files"] if f["path"] == "big_receipt.json")
        self.assertTrue(entry["errors"])

    def test_missing_root_complete_false_main_2(self):
        proc = self.run_cli("--local", str(self.root / "nope"), "--json")
        self.assertEqual(proc.returncode, 2)
        data = json.loads(proc.stdout)
        self.assertFalse(data["complete"])

    def test_candidate_symlink_fails_without_reading_outside(self):
        outside = tempfile.TemporaryDirectory()
        try:
            target = pathlib.Path(outside.name) / "target.json"
            target.write_text(json.dumps(self.flat_valid()))
            link = self.root / "link_receipt.json"
            os.symlink(target, link)
            res = self.scan()
            entry = next(f for f in res["files"] if f["path"] == "link_receipt.json")
            self.assertTrue(entry["errors"])
        finally:
            outside.cleanup()

    def test_symlink_directory_incomplete(self):
        target = tempfile.TemporaryDirectory()
        try:
            (pathlib.Path(target.name) / "f_receipt.json").write_text(json.dumps(self.flat_valid()))
            link = self.root / "sublink"
            os.symlink(target.name, link, target_is_directory=True)
            res = self.scan()
            self.assertFalse(res["complete"])
        finally:
            target.cleanup()

    def test_json_schema_document(self):
        obj = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object"}
        res = self.classify("schema.json", obj)
        self.assertEqual(res["classification"], "JSON_SCHEMA_DOCUMENT")
        self.assertEqual(res["errors"], [])

    def test_json_schema_unknown_uri_fails(self):
        obj = {"$schema": "https://example.org/unknown", "type": "object"}
        res = self.classify("schema.json", obj)
        self.assertTrue(res["errors"])

    def test_json_schema_typedict_fails(self):
        for fields in [{"type": {}}, {"type": {}, "properties": {}},
                       {"type": "object", "properties": []}]:
            obj = {"$schema": "https://json-schema.org/draft/2020-12/schema", **fields}
            res = self.classify("schema.json", obj)
            self.assertTrue(res["errors"])

    def test_json_schema_malformed_no_crash(self):
        for val in [[], {}]:
            res = self.classify("schema.json", {"$schema": val})
            self.assertTrue(res["errors"])

    def test_jsonld_exact(self):
        obj = {"@context": {}}
        res = self.classify("ld.json", obj)
        self.assertEqual(res["classification"], "JSONLD_CONTEXT_DOCUMENT")
        self.assertEqual(res["errors"], [])

    def test_explicit_dsse_still_strict(self):
        res = self.classify("x.dsse", self.flat_valid())
        self.assertTrue(res["errors"])

    def test_scan_report_fields(self):
        self.write("r_receipt.json", json.dumps(self.flat_valid()))
        res = self.scan()
        self.assertEqual(res["schema"], "szl.doctrine-receipt-check/v1")
        self.assertEqual(res["validation_scope"], "FORMAT_AND_DOCTRINE_ONLY")
        self.assertEqual(res["cryptographic_verification"], "NOT_PERFORMED")
        self.assertTrue(res["complete"])
        self.assertEqual(res["errors"], [])
        entry = res["files"][0]
        self.assertEqual(set(entry), {"path", "sha256", "classification", "errors"})

    def test_cli_complete_no_errors_returns_0(self):
        self.write("r_receipt.json", json.dumps(self.flat_valid()))
        proc = self.run_cli("--local", str(self.root), "--json")
        self.assertEqual(proc.returncode, 0)
        data = json.loads(proc.stdout)
        self.assertTrue(data["complete"])

    def test_cli_record_errors_returns_1(self):
        self.write("r_receipt.json", "{bad")
        proc = self.run_cli("--local", str(self.root), "--json")
        self.assertEqual(proc.returncode, 1)

    def test_cli_incomplete_traversal_returns_2(self):
        proc = self.run_cli("--local", str(self.root / "missing"), "--json")
        self.assertEqual(proc.returncode, 2)


class ReviewedProfileCases(unittest.TestCase):
    """Additional functional cases found during independent source review."""

    setUp = ReceiptCheckTests.setUp
    tearDown = ReceiptCheckTests.tearDown
    write = ReceiptCheckTests.write
    flat_valid = ReceiptCheckTests.flat_valid
    scan = ReceiptCheckTests.scan
    run_cli = ReceiptCheckTests.run_cli

    def artifact_map(self):
        return {"fixture.txt": {"bytes": 7, "sha256": "a" * 64}}

    def lap(self):
        return {"evidence_files": self.artifact_map(), "generated_at": "recorded",
                "honesty": ["format only"], "items": [{"status": "OBSERVED"}],
                "lap": "LAP3", "measured": {}, "owner_directive": "fixture",
                "title": "fixture", "verdict": "OBSERVED"}

    def meter(self):
        return {"artifacts": self.artifact_map(), "claims": [{}],
                "constraints_honored": [], "device": {}, "economics": {},
                "generated_at": "recorded", "known_limits": [], "lap": "LAP4",
                "tape": {}, "title": "fixture"}

    def training(self):
        return {"launch_contract": "szl.forge.launch-contract/v1",
                "training_authorization": "THIS_RECEIPT_IS_A_RUN_RECORD_NOT_A_PROMOTION",
                "model": "fixture", "dataset": "fixture", "student_revision": "fixture",
                "dataset_revision": "fixture", "method": "fixture", "train_jsonl": "fixture",
                "corpus_sha256": "b" * 64, "accepted_examples": 1, "steps": 1,
                "seed": 1, "epochs": 1.0, "lr": 0.01, "seqlen": 8,
                "final_loss": 0.5, "pack": False, "enable_thinking": False, "qwen35": {}}

    def test_legacy_operational_variants_and_training(self):
        cases = [(self.meter(), "LEGACY_OPERATIONAL_METER"),
                 (self.training(), "OPERATIONAL_TRAINING")]
        for optional in [{"supervision": {}}, {"tests": {}}, {"tests": {}, "why_this_lap": "fixture"}]:
            cases.append(({**self.lap(), **optional}, "LEGACY_OPERATIONAL_LAP"))
        for obj, label in cases:
            with self.subTest(label=label, fields=sorted(obj)):
                self.assertEqual(MOD.classify_record("fixture_receipt.json", obj),
                                 {"classification": label, "errors": []})
                for schema in [None, "unknown"]:
                    self.assertTrue(MOD.classify_record("fixture_receipt.json", {**obj, "schema": schema})["errors"])
                for name in ["fixture.dsse", "dsse_fixture.json"]:
                    self.assertTrue(MOD.classify_record(name, obj)["errors"])

    def test_declared_training_validates_its_profile_before_legacy(self):
        incomplete = {**self.flat_valid(), "launch_contract": "szl.forge.launch-contract/v1"}
        result = MOD.classify_record("fixture_receipt.json", incomplete)
        self.assertEqual(result["classification"], "OPERATIONAL_TRAINING")
        self.assertTrue(result["errors"])
        valid = {**self.training(), **self.flat_valid()}
        self.assertEqual(MOD.classify_record("fixture_receipt.json", valid),
                         {"classification": "OPERATIONAL_TRAINING", "errors": []})
        valid["steps"] = True
        self.assertTrue(MOD.classify_record("fixture_receipt.json", valid)["errors"])

    def test_operational_types_do_not_accept_bools_or_missing_identity(self):
        for factory in [self.lap, self.meter]:
            obj = factory()
            key = "evidence_files" if "evidence_files" in obj else "artifacts"
            obj[key]["fixture.txt"]["bytes"] = True
            self.assertTrue(MOD.classify_record("fixture_receipt.json", obj)["errors"])
        for key in ["accepted_examples", "steps", "seed", "epochs", "lr", "seqlen", "final_loss"]:
            obj = self.training(); obj[key] = True
            self.assertTrue(MOD.classify_record("fixture_receipt.json", obj)["errors"], key)
        for key in ["training_authorization", "launch_contract"]:
            obj = self.training(); del obj[key]
            self.assertTrue(MOD.classify_record("fixture_receipt.json", obj)["errors"], key)

    def test_declared_operational_cannot_hide_dsse_shape(self):
        for factory in [self.lap, self.meter, self.training]:
            obj = factory(); obj["payloadType"] = None
            res = MOD.classify_record("fixture_receipt.json", obj)
            self.assertEqual(res["classification"], "DSSE_ENVELOPE")
            self.assertTrue(res["errors"])

    def test_nonfinite_numeric_overflow_fails_without_crash(self):
        prefix = '{"doctrine":"v11","lambda_uniqueness":"Conjecture 1","value":'
        self.write("overflow_receipt.json", prefix + '1e999}')
        report = self.scan()
        self.assertEqual(len(report["files"]), 1)
        self.assertTrue(all(item["errors"] for item in report["files"]))

    def test_directory_read_failure_is_reported_incomplete(self):
        def denied_walk(root, *, onerror, **kwargs):
            if onerror is not None:
                onerror(PermissionError("fixture directory unavailable"))
            return iter(())
        with mock.patch.object(MOD.os, "walk", side_effect=denied_walk):
            report = self.scan()
        self.assertFalse(report["complete"])
        self.assertTrue(report["errors"])

    def test_candidate_symlink_does_not_open_target(self):
        target = self.write("outside.json", json.dumps(self.flat_valid()))
        (self.root / "link_receipt.json").symlink_to(target)
        with mock.patch.object(MOD.os, "open", wraps=MOD.os.open) as opened:
            report = self.scan()
        opened.assert_not_called()
        self.assertEqual(len(report["files"]), 1)
        self.assertIsNone(report["files"][0]["sha256"])
        self.assertTrue(report["files"][0]["errors"])

    def test_oversize_is_incomplete_with_exit_two(self):
        self.write("big_receipt.json", b"x" * (MOD.MAX_BYTES + 1), "wb")
        result = self.run_cli("--local", str(self.root), "--json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(json.loads(result.stdout)["complete"])

    def test_duplicate_key_diagnostics_do_not_echo_input(self):
        self.write("duplicate_receipt.json", '{"private-fixture-marker":1,"private-fixture-marker":2}')
        report = self.scan()
        self.assertTrue(report["files"][0]["errors"])
        self.assertNotIn("private-fixture-marker", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
