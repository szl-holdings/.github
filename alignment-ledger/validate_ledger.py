"""Offline structural/evidence-boundary validation; never grants release authority."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import re
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA = Path(__file__).with_name("ledger.schema.json")
VERSION = "szl.alignment-ledger-validator/v1"
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")


def strict_json(raw: bytes):
    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError("duplicate JSON field: " + k)
            result[k] = v
        return result
    def invalid(_):
        raise ValueError("non-finite JSON number")
    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("non-finite JSON number")
        return parsed
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid,
                      parse_float=finite_float)


def https_url(value):
    try:
        u = urlsplit(value)
        return u.scheme == "https" and bool(u.hostname) and not u.username and not u.password and not u.fragment
    except ValueError:
        return False


def validate(entry, *, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    schema = strict_json(SCHEMA.read_bytes())
    Draft202012Validator.check_schema(schema)
    errors = [f"schema:{'/'.join(map(str,e.absolute_path))}:{e.validator}"
              for e in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(entry)]
    if errors:
        return sorted(errors)
    def require(ok, message):
        if not ok:
            errors.append(message)
    require(entry["authority"] in {"READ_ONLY", "PROPOSE_ONLY"}, "authority:never_admitted_by_offline_validator")
    require(entry["artifact_id"] == entry["github"]["repository"], "github:artifact_identity_mismatch")
    evidence = {}
    for e in entry["evidence"]:
        u = e["url"]
        require(https_url(u), "evidence:non_https_or_userinfo")
        key = (e["kind"], u)
        require(key not in evidence, "evidence:duplicate_kind_url")
        evidence[key] = e
        stamp = dt.datetime.fromisoformat(e["observed_at"].replace("Z", "+00:00"))
        require(stamp.tzinfo is not None and stamp <= now, "evidence:future_or_naive_timestamp")
    g = entry["github"]
    commit_url = f"https://github.com/{g['repository']}/commit/{g['commit_sha']}"
    require(("github", commit_url) in evidence, "github:missing_exact_commit_evidence")
    unresolved = []
    for group, kind in [("huggingface", "huggingface"), ("pypi", "pypi"), ("cloudflare", "cloudflare")]:
        rows = entry[group]
        if not rows:
            unresolved.append(group)
        seen = set()
        for row in rows:
            key = (row["kind"], row["id"].casefold()) if group == "huggingface" else (
                re.sub(r"[-_.]+", "-", row["package"]).lower() if group == "pypi" else row["surface"])
            require(key not in seen, group + ":duplicate_asset")
            seen.add(key)
            if row["status"] != "OBSERVED":
                unresolved.append(group)
                continue
            links = row.get("evidence", [])
            require(bool(links) and all(https_url(u) and (kind,u) in evidence for u in links),
                    group + ":observed_requires_timestamped_provider_evidence")
            if group == "huggingface":
                require(bool(HEX40.fullmatch(row.get("revision",""))), group + ":missing_immutable_revision")
                if row.get("relation") == "INDEPENDENTLY_VERIFIED":
                    require(row.get("source_revision") == g["commit_sha"], group + ":source_commit_mismatch")
                else:
                    unresolved.append(group + ":source_binding")
                if row["kind"] == "space" and row.get("runtime_revision") != row.get("revision"):
                    unresolved.append(group + ":runtime_revision_unverified_or_stale")
            elif group == "pypi":
                files = row.get("files", [])
                require(bool(row.get("version","").strip()) and bool(files), group + ":version_and_files_required")
                names = [f["filename"] for f in files]
                require(len(set(names)) == len(names) and all(n and "/" not in n and "\\" not in n for n in names),
                        group + ":invalid_or_duplicate_distribution_name")
                require(all(HEX64.fullmatch(f["sha256"]) for f in files), group + ":invalid_distribution_digest")
                unresolved.append(group + ":source_binding_not_proven_by_registry_metadata")
            else:
                require(bool(UUID.fullmatch(row.get("deployment_id",""))) and bool(UUID.fullmatch(row.get("version_id",""))),
                        group + ":missing_immutable_deployment_and_version")
                unresolved.append(group + ":source_binding_not_proven_by_deployment_metadata")
    if unresolved:
        require(bool(entry["unknowns"]) and all(x.strip() for x in entry["unknowns"]), "unknowns:explicit_nonempty_reasons_required")
        require(entry["status"] != "OBSERVED", "status:unresolved_surfaces_cannot_be_aggregate_observed")
    if entry["status"] in {"BLOCKED", "UNKNOWN", "DECLARED"}:
        require(bool(entry["unknowns"]) and all(x.strip() for x in entry["unknowns"]), "unknowns:nonempty_reasons_required")
    if entry["status"] == "OBSERVED":
        require(not entry["unknowns"], "status:observed_with_unresolved_reasons")
    return sorted(set(errors))


def receipt(raw, *, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        entry = strict_json(raw)
        errors = validate(entry, now=now)
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        errors = ["invalid_input:" + type(exc).__name__]
    return {"schema": VERSION, "entry_sha256": hashlib.sha256(raw).hexdigest(),
            "validator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "schema_sha256": hashlib.sha256(SCHEMA.read_bytes()).hexdigest(),
            "validated_at": now.isoformat(), "verdict": "VALID_READ_ONLY" if not errors else "INVALID",
            "production_admission": "NOT_GRANTED", "provider_readback_performed": False,
            "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    args = parser.parse_args()
    result = receipt(args.entry.read_bytes())
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
