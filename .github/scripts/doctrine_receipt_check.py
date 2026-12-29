#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Deterministic format/doctrine inventory for doctrine receipt candidates."""

import argparse
import base64
import binascii
import fnmatch
import hashlib
import json
import math
import os
import re
import stat
import sys

SCHEMA = "szl.doctrine-receipt-check/v1"
MAX_BYTES = 2_000_000
PATTERNS = ("*.dsse", "szl_receipt*.json", "dsse_*.json", "*_receipt.json")
LAP_RE = re.compile(r"LAP[0-9]+\Z")
MESH_LAP_RE = re.compile(r"LAP[0-9]+(?:-[A-Za-z0-9_-]+)?\Z")
HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
DSSE_TYPES = ("https://in-toto.io/Statement/v1", "https://in-toto.io/Statement/v0.1")
JSON_SCHEMA_URIS = {
    "http://json-schema.org/draft-07/schema#",
    "https://json-schema.org/draft-07/schema#",
    "http://json-schema.org/draft/2019-09/schema",
    "https://json-schema.org/draft/2019-09/schema",
    "http://json-schema.org/draft/2020-12/schema",
    "https://json-schema.org/draft/2020-12/schema",
}


def _string(value, nonempty=False):
    return isinstance(value, str) and (not nonempty or bool(value.strip()))


def _integer(value, minimum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return minimum is None or value >= minimum


def _number(value, minimum=None, strictly_positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if strictly_positive:
        return value > 0
    return minimum is None or value >= minimum


def _dict_list(value):
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _string_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _doctrine_errors(obj):
    errors = []
    if obj.get("doctrine") != "v11":
        errors.append("doctrine must be exact string v11")
    value = obj.get("lambda_uniqueness")
    if not _string(value, True):
        errors.append("lambda_uniqueness must be a nonempty string")
    elif not re.search(r"\bConjecture\s+1\b", value, re.IGNORECASE) and "NOT a theorem" not in value:
        errors.append("lambda_uniqueness lacks Conjecture 1 or NOT a theorem")
    return errors


def _artifact_map(value):
    if not isinstance(value, dict) or not value:
        return False
    for name, entry in value.items():
        if not _string(name, True) or not isinstance(entry, dict):
            return False
        if not _integer(entry.get("bytes"), 0):
            return False
        if not _string(entry.get("sha256")) or not HEX64_RE.fullmatch(entry["sha256"]):
            return False
    return True


def _strict_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("nonfinite JSON constant")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite JSON number")
    return number


def _parse_json(data):
    text = data.decode("utf-8", errors="strict")
    obj = json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_constant,
        parse_float=_finite_float,
    )
    if not isinstance(obj, dict):
        raise ValueError("top-level JSON value must be an object")
    return obj


def _explicit_dsse(path, obj):
    name = os.path.basename(path)
    if fnmatch.fnmatchcase(name, "*.dsse") or fnmatch.fnmatchcase(name, "dsse_*.json"):
        return True
    if any(key in obj for key in ("payloadType", "payload_type", "signatures")):
        return True
    for key in ("schema", "format", "_type"):
        value = obj.get(key)
        if isinstance(value, str) and re.search(r"dsse", value, re.IGNORECASE):
            return True
    return False


def _base64_bytes(value):
    """Decode either RFC 4648 alphabet; do not infer signature validity."""
    if not isinstance(value, str):
        raise ValueError("base64 value must be a string")
    raw = value.encode("ascii", errors="strict")
    standard = re.fullmatch(rb"[A-Za-z0-9+/]*={0,2}", raw)
    urlsafe = re.fullmatch(rb"[A-Za-z0-9_-]*={0,2}", raw)
    if not standard and not urlsafe:
        raise ValueError("invalid base64 alphabet")
    return base64.b64decode(raw, altchars=b"-_", validate=True)


def _classify_dsse(obj):
    # DSSE envelope v1.0.2 and envelope.proto require payload, payloadType,
    # a nonempty signatures list, and each sig. Empty scalar values are legal
    # in that format; keyid is optional and unknown fields are ignored.
    # SZL additionally requires the decoded body to be JSON with the doctrine
    # fields below. This is format/doctrine validation, never authentication.
    errors = []
    if "payloadType" not in obj:
        errors.append("missing payloadType")
    elif not isinstance(obj["payloadType"], str):
        errors.append("payloadType must be a string")

    if "signatures" not in obj:
        errors.append("missing signatures")
    elif not isinstance(obj["signatures"], list) or not obj["signatures"]:
        errors.append("signatures must be a nonempty list")
    else:
        for index, signature in enumerate(obj["signatures"]):
            if not isinstance(signature, dict):
                errors.append("signatures[%d] must be an object" % index)
                continue
            if "sig" not in signature:
                errors.append("signatures[%d] missing sig" % index)
            else:
                try:
                    _base64_bytes(signature["sig"])
                except (ValueError, UnicodeError, binascii.Error):
                    errors.append("signatures[%d].sig must be a base64 string" % index)
            if "keyid" in signature and not isinstance(signature["keyid"], str):
                errors.append("signatures[%d].keyid must be a string" % index)

    target = None
    if "payload" not in obj:
        errors.append("missing payload")
    elif not isinstance(obj["payload"], str):
        errors.append("payload must be a base64 string")
    else:
        try:
            decoded = _base64_bytes(obj["payload"])
            target = _parse_json(decoded)
        except (ValueError, UnicodeError, binascii.Error, RecursionError) as exc:
            errors.append("invalid payload: " + str(exc))

    if target is not None:
        statement_type = target.get("_type")
        if statement_type in DSSE_TYPES:
            predicate = target.get("predicate")
            if not isinstance(predicate, dict):
                errors.append("in-toto statement predicate must be an object")
            else:
                target = predicate
        errors.extend(_doctrine_errors(target))
    return "DSSE_ENVELOPE", errors


def _classify_training(obj):
    errors = []
    if obj.get("launch_contract") != "szl.forge.launch-contract/v1":
        errors.append("invalid launch_contract")
    expected = "THIS_RECEIPT_IS_A_RUN_RECORD_NOT_A_PROMOTION"
    if obj.get("training_authorization") != expected:
        errors.append("invalid training_authorization")
    for key in ("model", "dataset", "student_revision", "dataset_revision", "method", "train_jsonl"):
        if not _string(obj.get(key), True):
            errors.append(key + " must be a nonempty string")
    digest = obj.get("corpus_sha256")
    if not _string(digest) or not HEX64_RE.fullmatch(digest):
        errors.append("corpus_sha256 must be 64 lowercase hex characters")
    for key in ("accepted_examples", "steps", "seed"):
        if not _integer(obj.get(key), 0):
            errors.append(key + " must be a nonnegative integer")
    for key in ("epochs", "lr"):
        if not _number(obj.get(key), strictly_positive=True):
            errors.append(key + " must be a positive finite number")
    if not _integer(obj.get("seqlen"), 1):
        errors.append("seqlen must be a positive integer")
    if not _number(obj.get("final_loss"), 0):
        errors.append("final_loss must be a finite nonnegative number")
    for key in ("pack", "enable_thinking"):
        if not isinstance(obj.get(key), bool):
            errors.append(key + " must be boolean")
    if not isinstance(obj.get("qwen35"), dict):
        errors.append("qwen35 must be an object")
    return "OPERATIONAL_TRAINING", errors


def _classify_legacy_lap(obj):
    required = {
        "evidence_files", "generated_at", "honesty", "items", "lap",
        "measured", "owner_directive", "title", "verdict",
    }
    optional = {"supervision", "tests", "why_this_lap"}
    errors = []
    if set(obj) != required and not (required <= set(obj) and set(obj) <= required | optional):
        errors.append("legacy operational lap keys do not match allowed key set")
    for key in ("generated_at", "lap", "owner_directive", "title", "verdict"):
        if not _string(obj.get(key), True):
            errors.append(key + " must be a nonempty string")
    if not _string(obj.get("lap")) or not LAP_RE.fullmatch(obj["lap"]):
        errors.append("lap must match LAP followed by digits")
    if not _artifact_map(obj.get("evidence_files")):
        errors.append("evidence_files must be a nonempty validated artifact map")
    if not _string_list(obj.get("honesty")):
        errors.append("honesty must be a list of strings")
    if not _dict_list(obj.get("items")):
        errors.append("items must be a list of objects")
    if not isinstance(obj.get("measured"), dict):
        errors.append("measured must be an object")
    for key in ("supervision", "tests"):
        if key in obj and not isinstance(obj[key], dict):
            errors.append(key + " must be an object")
    if "why_this_lap" in obj and not isinstance(obj["why_this_lap"], str):
        errors.append("why_this_lap must be a string")
    return "LEGACY_OPERATIONAL_LAP", errors


def _classify_legacy_meter(obj):
    required = {
        "artifacts", "claims", "constraints_honored", "device", "economics",
        "generated_at", "known_limits", "lap", "tape", "title",
    }
    errors = []
    if set(obj) != required:
        errors.append("legacy operational meter keys do not match required key set")
    for key in ("generated_at", "lap", "title"):
        if not isinstance(obj.get(key), str):
            errors.append(key + " must be a string")
    if not _string(obj.get("lap")) or not LAP_RE.fullmatch(obj["lap"]):
        errors.append("lap must match LAP followed by digits")
    if not _artifact_map(obj.get("artifacts")):
        errors.append("artifacts must be a nonempty validated artifact map")
    if not _dict_list(obj.get("claims")):
        errors.append("claims must be a list of objects")
    for key in ("constraints_honored", "known_limits"):
        if not _string_list(obj.get(key)):
            errors.append(key + " must be a list of strings")
    for key in ("device", "economics", "tape"):
        if not isinstance(obj.get(key), dict):
            errors.append(key + " must be an object")
    return "LEGACY_OPERATIONAL_METER", errors


def classify_record(relative_path: str, obj: object) -> dict:
    """Classify one parsed candidate without cryptographic verification."""
    if not isinstance(obj, dict):
        return {"classification": "UNCLASSIFIED", "errors": ["top-level value must be an object"]}
    if _explicit_dsse(relative_path, obj):
        classification, errors = _classify_dsse(obj)
        return {"classification": classification, "errors": errors}

    # Every recognized format declaration is authoritative. Mixed declarations
    # have no defined combined profile and cannot fall through to legacy data.
    if sum(key in obj for key in ("schema", "$schema", "launch_contract")) > 1:
        return {"classification": "UNCLASSIFIED", "errors": ["ambiguous receipt format declarations"]}

    schema = obj.get("schema")
    if schema == "szl.ouroboros.receipt/1":
        errors = _doctrine_errors(obj) if "doctrine" in obj or "lambda_uniqueness" in obj else []
        for key in ("lap", "title", "ts_utc", "seat"):
            if not _string(obj.get(key), True):
                errors.append(key + " must be a nonempty string")
        if not _string(obj.get("lap")) or not LAP_RE.fullmatch(obj["lap"]):
            errors.append("lap must match LAP followed by digits")
        for key in ("measured", "what_was_built", "device", "pack"):
            if not isinstance(obj.get(key), dict):
                errors.append(key + " must be an object")
        return {"classification": "OPERATIONAL_OUROBOROS", "errors": errors}

    if schema == "szl.mesh.lap.receipt/v1":
        errors = _doctrine_errors(obj) if "doctrine" in obj or "lambda_uniqueness" in obj else []
        for key in ("lap", "ts_utc", "seat", "work"):
            if not _string(obj.get(key), True):
                errors.append(key + " must be a nonempty string")
        if not _string(obj.get("lap")) or not MESH_LAP_RE.fullmatch(obj["lap"]):
            errors.append("lap must be LAP digits with an optional hyphen suffix")
        if not _dict_list(obj.get("artifacts")):
            errors.append("artifacts must be a list of objects")
        if not _string_list(obj.get("blockers")):
            errors.append("blockers must be a list of strings")
        if not isinstance(obj.get("zero_ledger"), dict):
            errors.append("zero_ledger must be an object")
        return {"classification": "OPERATIONAL_MESH_LAP", "errors": errors}

    if "schema" in obj:
        return {"classification": "UNCLASSIFIED", "errors": ["unsupported declared schema"]}

    if "launch_contract" in obj:
        if obj["launch_contract"] != "szl.forge.launch-contract/v1":
            return {"classification": "UNCLASSIFIED", "errors": ["unsupported declared launch_contract"]}
        classification, errors = _classify_training(obj)
        if "doctrine" in obj or "lambda_uniqueness" in obj:
            errors.extend(_doctrine_errors(obj))
        return {"classification": classification, "errors": errors}

    if "$schema" in obj:
        schema_uri = obj["$schema"]
        if not isinstance(schema_uri, str) or schema_uri not in JSON_SCHEMA_URIS:
            return {"classification": "UNCLASSIFIED", "errors": ["unsupported declared $schema"]}
        errors = _doctrine_errors(obj) if "doctrine" in obj or "lambda_uniqueness" in obj else []
        schema_types = {"null", "boolean", "object", "array", "number", "string", "integer"}
        type_value = obj.get("type")
        valid_type = (isinstance(type_value, str) and type_value in schema_types) or (
            isinstance(type_value, list) and bool(type_value)
            and all(isinstance(item, str) and item in schema_types for item in type_value)
        )
        if "type" in obj and not valid_type:
            errors.append("JSON schema type must name a standard JSON type")
        if "properties" in obj and not isinstance(obj["properties"], dict):
            errors.append("JSON schema properties must be an object")
        if "type" not in obj and not isinstance(obj.get("properties"), dict):
            errors.append("JSON schema document lacks a typed discriminator")
        return {"classification": "JSON_SCHEMA_DOCUMENT", "errors": errors}

    if "doctrine" in obj or "lambda_uniqueness" in obj:
        return {
            "classification": "LEGACY_DOCTRINE_RECEIPT",
            "errors": _doctrine_errors(obj),
        }

    name = os.path.basename(relative_path)
    if name == "decision_receipt.json" and set(obj) == {"last_receipt", "receipt_count"}:
        errors = []
        last = obj.get("last_receipt")
        if not isinstance(last, dict) or not _string(last.get("receipt_id"), True):
            errors.append("last_receipt.receipt_id must be a nonempty string")
        if not _integer(obj.get("receipt_count"), 1):
            errors.append("receipt_count must be an integer >= 1")
        return {"classification": "HISTORICAL_DECISION_INDEX", "errors": errors}

    if "schema" not in obj:
        keys = set(obj)
        lap_keys = {
            "evidence_files", "generated_at", "honesty", "items", "lap",
            "measured", "owner_directive", "title", "verdict",
        }
        meter_keys = {
            "artifacts", "claims", "constraints_honored", "device", "economics",
            "generated_at", "known_limits", "lap", "tape", "title",
        }
        if keys & lap_keys and keys <= lap_keys | {"supervision", "tests", "why_this_lap"}:
            classification, errors = _classify_legacy_lap(obj)
            return {"classification": classification, "errors": errors}
        if keys & meter_keys and keys <= meter_keys:
            classification, errors = _classify_legacy_meter(obj)
            return {"classification": classification, "errors": errors}

    if set(obj) == {"@context"}:
        context = obj["@context"]
        if isinstance(context, (dict, list)) or _string(context, True):
            return {"classification": "JSONLD_CONTEXT_DOCUMENT", "errors": []}
        return {
            "classification": "JSONLD_CONTEXT_DOCUMENT",
            "errors": ["@context must be an object, list, or nonempty string"],
        }

    return {"classification": "UNCLASSIFIED", "errors": ["receipt format unclassified"]}


def _candidate(name):
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in PATTERNS)


def _failure(path, classification, message):
    return {"path": path, "sha256": None, "classification": classification, "errors": [message]}


def scan_local(root: str) -> dict:
    """Inventory all matching local candidates without modifying them."""
    report = {
        "schema": SCHEMA,
        "complete": False,
        "files": [],
        "errors": [],
        "validation_scope": "FORMAT_AND_DOCTRINE_ONLY",
        "cryptographic_verification": "NOT_PERFORMED",
    }
    root = os.path.abspath(os.fspath(root))
    try:
        root_stat = os.lstat(root)
    except OSError as exc:
        report["errors"].append("root unavailable: " + str(exc))
        return report
    if not stat.S_ISDIR(root_stat.st_mode):
        report["errors"].append("root is not a directory")
        return report

    complete = True

    def traversal_error(exc):
        report["errors"].append("directory traversal failed: " + str(exc))

    for current, dirs, names in os.walk(root, topdown=True, followlinks=False, onerror=traversal_error):
        kept_dirs = []
        for dirname in sorted(dirs):
            full = os.path.join(current, dirname)
            relative = os.path.relpath(full, root)
            if dirname == ".git" or (current == root and dirname == "_szl_doctrine"):
                continue
            try:
                if os.path.islink(full):
                    complete = False
                    report["errors"].append("symlink directory not traversed: " + relative)
                    continue
                if not stat.S_ISDIR(os.stat(full, follow_symlinks=False).st_mode):
                    complete = False
                    report["errors"].append("nonregular directory entry: " + relative)
                    continue
            except OSError as exc:
                complete = False
                report["errors"].append("directory traversal error %s: %s" % (relative, exc))
                continue
            kept_dirs.append(dirname)
        dirs[:] = kept_dirs

        for name in sorted(names):
            if not _candidate(name):
                continue
            full = os.path.join(current, name)
            relative = os.path.relpath(full, root)
            try:
                info = os.lstat(full)
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    report["files"].append(_failure(relative, "UNCLASSIFIED", "candidate is not a regular file"))
                    continue
                if info.st_size > MAX_BYTES:
                    complete = False
                    report["files"].append(_failure(relative, "UNCLASSIFIED", "candidate exceeds 2000000 byte limit"))
                    continue
                descriptor = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(descriptor, "rb") as handle:
                    opened = os.fstat(handle.fileno())
                    if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        raise OSError("candidate identity changed before read")
                    data = handle.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    complete = False
                    report["files"].append(_failure(relative, "UNCLASSIFIED", "candidate exceeds 2000000 byte limit"))
                    continue
            except OSError as exc:
                report["files"].append(_failure(relative, "UNCLASSIFIED", "read error: " + str(exc)))
                continue
            digest = hashlib.sha256(data).hexdigest()
            try:
                obj = _parse_json(data)
                result = classify_record(relative, obj)
            except (ValueError, UnicodeError, RecursionError) as exc:
                result = {"classification": "UNCLASSIFIED", "errors": ["invalid JSON: " + str(exc)]}
            report["files"].append({
                "path": relative,
                "sha256": digest,
                "classification": result["classification"],
                "errors": result["errors"],
            })

    report["files"].sort(key=lambda entry: entry["path"])
    report["complete"] = complete and not report["errors"]
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", default=".")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = scan_local(args.local)
    if args.json:
        print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    else:
        print("schema: " + report["schema"])
        print("complete: " + str(report["complete"]).lower())
        print("files: %d" % len(report["files"]))
        for entry in report["files"]:
            print("%s: %s" % (entry["path"], entry["classification"]))
            for error in entry["errors"]:
                print("  error: " + error)
        for error in report["errors"]:
            print("traversal error: " + error)
        print("validation scope: FORMAT_AND_DOCTRINE_ONLY")
        print("cryptographic verification: NOT_PERFORMED")
    if not report["complete"] or report["errors"]:
        return 2
    if any(entry["errors"] for entry in report["files"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
