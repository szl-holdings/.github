#!/usr/bin/env python3
"""Publish the deployment's OWN source facts as non-secret Space variables.

The reusable deployer already records, after the push, the three facts that a
runtime cannot otherwise know about itself:

  * ``hf_commit_oid``      -- the Hugging Face commit the publication created;
  * ``manifest_sha256``    -- the digest of the manifest that enumerates every
                              deployed file's digest (the artifact-set digest);
  * the GitHub ``run_id``  -- the run that performed this publication.

Handing exactly those three to the Space lets its runtime serve a source
binding that names the deploy which is actually running, instead of a
committed file describing some earlier one. A Space restarts on a variable
change, so it boots holding facts from the deployment that built it.

Fail-closed rules, because this is evidence and not decoration:

  * all three facts are required -- a partial set is refused, never defaulted;
  * every value is checked against its exact shape (40-hex, 64-hex, run id);
  * each write is read back through ``get_space_variables`` and must match;
  * only these three non-secret variables may be touched. Secrets, hardware,
    visibility, sleep policy, and repository content are out of scope.

A caller that cannot supply an exact triple gets a non-zero exit and no write,
so the Space keeps serving its v3 reference, which the census reports as
UNKNOWN. It never becomes a pass by accident.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from huggingface_hub import HfApi

REPORT_SCHEMA = "szl.hf-space-source-facts/v1"
REPO_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")

FACT_KEYS: dict[str, re.Pattern[str]] = {
    "SZL_SOURCE_HF_REVISION": re.compile(r"^[0-9a-f]{40}$"),
    "SZL_SOURCE_ARTIFACT_SET_SHA256": re.compile(r"^[0-9a-f]{64}$"),
    "SZL_SOURCE_DEPLOY_RUN": re.compile(r"^[1-9][0-9]{0,19}$"),
}

FACT_DESCRIPTIONS = {
    "SZL_SOURCE_HF_REVISION": (
        "Hugging Face commit this Space was published as, written by the "
        "publisher after the push. Non-secret."
    ),
    "SZL_SOURCE_ARTIFACT_SET_SHA256": (
        "sha256 of the deployment manifest enumerating every published file "
        "digest. Non-secret."
    ),
    "SZL_SOURCE_DEPLOY_RUN": (
        "GitHub Actions run id that performed this publication. Non-secret."
    ),
}


class SourceFactsError(RuntimeError):
    """The deployment source facts cannot be established or verified."""


def normalize_facts(facts: Mapping[str, Any]) -> dict[str, str]:
    """Return the exact three-fact set, or refuse."""
    missing = sorted(key for key in FACT_KEYS if key not in facts)
    if missing:
        raise SourceFactsError(f"missing deployment source fact(s): {missing}")
    unexpected = sorted(key for key in facts if key not in FACT_KEYS)
    if unexpected:
        raise SourceFactsError(
            f"refusing to write non-contract Space variable(s): {unexpected}"
        )
    clean: dict[str, str] = {}
    for key, pattern in FACT_KEYS.items():
        value = str(facts[key]).strip()
        if key in {"SZL_SOURCE_HF_REVISION", "SZL_SOURCE_ARTIFACT_SET_SHA256"}:
            value = value.lower()
        if pattern.fullmatch(value) is None:
            raise SourceFactsError(
                f"deployment source fact {key} is not an exact value: {value!r}"
            )
        if set(value) == {"0"}:
            raise SourceFactsError(
                f"deployment source fact {key} must not be an all-zero default"
            )
        clean[key] = value
    return clean


def facts_from_manifest(manifest_path: str, run_id: str) -> dict[str, str]:
    """Derive the three facts from the manifest the publisher just wrote."""
    path = Path(manifest_path)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise SourceFactsError(
            f"deployment manifest is unavailable or not JSON: {manifest_path!r}"
        ) from exc
    if not isinstance(manifest, dict):
        raise SourceFactsError("deployment manifest root must be an object")
    return normalize_facts(
        {
            "SZL_SOURCE_HF_REVISION": manifest.get("hf_commit_oid"),
            "SZL_SOURCE_ARTIFACT_SET_SHA256": manifest.get("manifest_sha256"),
            "SZL_SOURCE_DEPLOY_RUN": run_id,
        }
    )


def _variable_value(value: Any) -> str | None:
    observed = value.get("value") if isinstance(value, Mapping) else getattr(value, "value", None)
    return str(observed) if observed is not None else None


def readback_facts(api: HfApi, repo_id: str, facts: Mapping[str, str]) -> list[dict[str, Any]]:
    values = api.get_space_variables(repo_id)
    if not isinstance(values, Mapping):
        raise SourceFactsError("HfApi.get_space_variables() did not return a mapping")
    observed_rows: list[dict[str, Any]] = []
    for key in sorted(facts):
        observed = _variable_value(values.get(key))
        if observed != facts[key]:
            raise SourceFactsError(
                f"Space variable readback mismatch for {key}: "
                f"expected {facts[key]!r}, observed {observed!r}"
            )
        observed_rows.append(
            {"key": key, "expected": facts[key], "observed": observed, "matched": True}
        )
    return observed_rows


def bind_facts(api: HfApi, repo_id: str, facts: Mapping[str, str]) -> list[dict[str, Any]]:
    if REPO_ID.fullmatch(repo_id) is None:
        raise SourceFactsError(f"invalid Hugging Face Space id: {repo_id!r}")
    clean = normalize_facts(facts)
    for key in sorted(clean):
        api.add_space_variable(
            repo_id=repo_id,
            key=key,
            value=clean[key],
            description=FACT_DESCRIPTIONS[key],
        )
    return readback_facts(api, repo_id, clean)


def write_report(path: str, report: Mapping[str, Any]) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> dict[str, Any]:
    facts = facts_from_manifest(args.manifest, args.run_id)
    token = os.environ.get("HF_TOKEN")
    if not token:
        raise SourceFactsError("HF_TOKEN is required for Space variable bind/readback")
    api = HfApi(token=token)
    readback = (
        bind_facts(api, args.repo_id, facts)
        if args.mode == "bind"
        else readback_facts(api, args.repo_id, facts)
    )
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": args.mode,
        "repo_id": args.repo_id,
        "source_facts": facts,
        "variable_readback": readback,
        "ok": True,
        "boundaries": [
            "Only the three non-secret deployment source facts are written.",
            "Every value is shape-checked and read back through supported HfApi calls.",
            "No secret, hardware, visibility, sleep policy, or repository content changes.",
            "An incomplete or inexact triple refuses to write, leaving the Space on its v3 reference.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("bind", "verify"), required=True)
    parser.add_argument("--repo-id", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        report = run(args)
    except Exception as exc:  # noqa: BLE001
        report = {
            "schema": REPORT_SCHEMA,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "mode": args.mode,
            "repo_id": args.repo_id,
            "ok": False,
            "fatal": f"{type(exc).__name__}: {exc}",
        }
        write_report(args.output, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 1
    write_report(args.output, report)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
