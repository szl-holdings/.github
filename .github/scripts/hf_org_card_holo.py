"""Admit one fresh public observation into the existing static publication.

This module performs no provider writes. Its caller must verify the reviewed
source revision and use the existing publisher/materializer for byte binding.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import hf_static_space_deploy as deploy


DESTINATION = "holo/data.json"
BASELINE_PATH = "huggingface/org-card/holo/data.json"
GENERATOR_PATH = ".github/scripts/collect_holo_public.py"
COLLECTOR = Path(GENERATOR_PATH).name
MAX_SNAPSHOT_BYTES = 8_000_000
MAX_AGE = timedelta(minutes=15)
SCHEMA = "szl.holo-live/v1"
SCOPE = "public repos only; private repos are neither counted nor named"
HF_GROUPS = ("models", "datasets", "spaces", "kernels")
NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
PACKAGE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,198}[A-Za-z0-9])?\Z")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
DOMAIN_TAGS = {
    "python": "python", "rust": "rust", "coffee": "coffee",
    "material_science": "material-science", "lean": "lean-project",
    "mathlib": "mathlib", "audit": "audit", "pypi_mirror": "pypi-mirror",
}
TAGS = set(DOMAIN_TAGS.values()) | {"quartet-core", "lean"}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise deploy.ContractError("Holo observation: " + message)


def _object(value: Any, label: str) -> dict[str, Any]:
    _require(isinstance(value, dict), label + " must be an object")
    return value


def _array(value: Any, label: str) -> list[Any]:
    _require(isinstance(value, list), label + " must be an array")
    return value


def _time(value: Any, label: str, *, nullable: bool = False) -> datetime | None:
    if value is None and nullable:
        return None
    _require(isinstance(value, str) and STAMP.fullmatch(value) is not None,
             label + " must be an explicit UTC timestamp")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except (ValueError, OverflowError) as exc:
        raise deploy.ContractError("Holo observation: invalid calendar date in " + label) from exc


def _count(value: Any, label: str, *, nullable: bool = False) -> None:
    _require((value is None and nullable) or (type(value) is int and value >= 0),
             label + " must be a nonnegative integer" + (" or null" if nullable else ""))


def _read_regular(path: Path, label: str) -> bytes:
    candidate = path.absolute()
    _require(not any(part.is_symlink() for part in (candidate, *candidate.parents)),
             label + " cannot be a symlink or traverse one")
    descriptor = None
    try:
        descriptor = os.open(candidate, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        before = os.fstat(descriptor)
        _require(stat.S_ISREG(before.st_mode), label + " must be a regular file")
        _require(before.st_size <= MAX_SNAPSHOT_BYTES, label + " exceeds the byte bound")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            data = stream.read(MAX_SNAPSHOT_BYTES + 1)
        _require(len(data) <= MAX_SNAPSHOT_BYTES, label + " exceeds the byte bound")
        return data
    except OSError as exc:
        raise deploy.ContractError("Holo observation: cannot read regular " + label) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _nonfinite(_: str) -> None:
    raise deploy.ContractError("Holo observation: non-finite JSON number")


def _public_values(value: Any, end: datetime) -> None:
    if isinstance(value, float):
        _require(math.isfinite(value), "non-finite JSON number")
    elif isinstance(value, list):
        for item in value:
            _public_values(item, end)
    elif isinstance(value, dict):
        if "private" in value:
            _require(value["private"] is False, "private inventory is forbidden")
        if "visibility" in value:
            _require(value["visibility"] == "public", "non-public visibility is forbidden")
        for key, item in value.items():
            if (key.endswith("_at") or key in {"last_modified", "last_release"}) and item is not None:
                _require(_time(item, key) <= end, "future observation timestamp")
            _public_values(item, end)


def _source(block: dict[str, Any], label: str, start: datetime, end: datetime,
            *, attempted: bool = True) -> None:
    status = block.get("status")
    _require(status in {"ok", "partial", "error"}, label + " has an invalid status")
    observed = _time(block.get("fetched_at"), label + ".fetched_at", nullable=status == "error")
    attempted_at = block.get("attempted_at")
    if attempted or status == "error" or attempted_at is not None:
        attempt = _time(attempted_at, label + ".attempted_at")
        _require(start <= attempt <= end, label + " attempt is outside this collection")
    else:
        attempt = start
    if status == "error":
        _require(observed is None or observed <= attempt, label + " error observation exceeds its attempt")
        _require(isinstance(block.get("error"), str) and bool(block["error"]), label + " error code missing")
    else:
        _require(attempt <= observed <= end, label + " successful observation is not fresh")


def _inventory(block: dict[str, Any], label: str, start: datetime, end: datetime,
               *, key: str = "items", counted: bool = True) -> list[dict[str, Any]]:
    _source(block, label, start, end)
    items = _array(block.get(key), label + "." + key)
    _require(all(isinstance(item, dict) for item in items), label + " items must be objects")
    _require(type(block.get("inventory_complete")) is bool, label + " inventory completeness is missing")
    status = block["status"]
    if status == "error":
        _require(not items and block["inventory_complete"] is False,
                 label + " failure cannot retain inventory")
        _require(block.get("public_count") is None, label + " failure cannot invent a count")
    else:
        _require(status != "ok" or block["inventory_complete"] is True,
                 label + " incomplete inventory cannot claim ok")
        if counted:
            _count(block.get("public_count"), label + ".public_count")
            _require(block["public_count"] == len(items), label + " public count does not match items")
    return items


def _valid_name(value: Any) -> bool:
    return isinstance(value, str) and NAME.fullmatch(value) is not None and value not in {".", ".."}


def _validate(document: dict[str, Any], current: datetime) -> tuple[datetime, datetime]:
    _require(document.get("schema") == SCHEMA, "unexpected schema")
    _require(document.get("collector") == COLLECTOR, "unexpected collector")
    start = _time(document.get("generated_at"), "generated_at")
    end = _time(document.get("generated_at_end"), "generated_at_end")
    _require(start <= end <= current, "collection times must be ordered and not future")
    _require(current - start <= MAX_AGE, "collection is older than fifteen minutes")
    _public_values(document, end)
    for name in ("hf", "github", "pypi", "flags", "cloudflare"):
        _object(document.get(name), name)

    hf = document["hf"]
    _require(hf.get("collector") == COLLECTOR and hf.get("scope") == SCOPE, "HF collector or scope mismatch")
    groups = _object(hf.get("groups"), "hf.groups")
    _require(set(groups) == set(HF_GROUPS), "HF groups are incomplete or unknown")
    for kind, group in groups.items():
        group = _object(group, "HF group")
        _require(group.get("scope") == "public", "HF group must be public")
        items = _inventory(group, "hf." + kind, start, end)
        ids: set[str] = set()
        for item in items:
            rid = item.get("id")
            _require(isinstance(rid, str) and rid.startswith("SZLHOLDINGS/") and _valid_name(rid[12:]), "HF ID escaped the organization")
            _require(rid.casefold() not in ids, "duplicate HF ID")
            ids.add(rid.casefold())
            for metric in ("downloads_30d", "downloads_all_time", "likes"):
                _count(item.get(metric), "HF " + metric, nullable=True)
    good = [group for group in groups.values() if group["status"] != "error"]
    expected_status = "ok" if all(group["status"] == "ok" for group in groups.values()) else "partial" if good else "error"
    _require(hf.get("status") == expected_status, "HF aggregate status is inconsistent")
    observed = _time(hf.get("fetched_at"), "hf.fetched_at", nullable=not good)
    if good:
        _require(observed == min(_time(group["fetched_at"], "HF group fetched_at") for group in good), "HF aggregate date is inconsistent")

    gh = document["github"]
    _require(gh.get("collector") == COLLECTOR and gh.get("scope") == SCOPE, "GitHub collector or scope mismatch")
    items = _inventory(gh, "github", start, end)
    seen: set[str] = set()
    for item in items:
        rid = item.get("id")
        _require(_valid_name(rid) and rid.casefold() not in seen, "invalid or duplicate GitHub ID")
        seen.add(rid.casefold())
        _require(item.get("url") == "https://github.com/szl-holdings/" + rid, "GitHub URL escaped the organization")
        _require(type(item.get("archived")) is bool, "GitHub archive status is missing")
        tags = _array(item.get("tags"), "GitHub tags")
        _require(all(isinstance(tag, str) and tag in TAGS for tag in tags) and len(tags) == len(set(tags)), "GitHub tags are invalid")
        for metric in ("stars", "open_issues"):
            _count(item.get(metric), "GitHub " + metric, nullable=True)
    domains = _object(gh.get("domains"), "github.domains")
    if gh["status"] == "error":
        _require(gh.get("public_active") is None and gh.get("public_archived") is None and not domains,
                 "GitHub failure cannot invent counts")
    else:
        active = [item for item in items if not item["archived"]]
        _require(type(gh.get("public_active")) is int and gh["public_active"] == len(active), "GitHub active count mismatch")
        _require(type(gh.get("public_archived")) is int and gh["public_archived"] == len(items) - len(active), "GitHub archived count mismatch")
        expected = {name: sum(tag in item["tags"] for item in active) for name, tag in DOMAIN_TAGS.items()}
        expected["uncovered"] = sum(item.get("group") == "uncovered" for item in active)
        _require(domains == expected and all(type(value) is int for value in domains.values()), "GitHub domain counts mismatch")
    audit = _object(gh.get("quartet_audit"), "github.quartet_audit")
    _require(audit.get("status") == "unavailable" and audit.get("receipts_all_ok") is None,
             "unrevalidated audit receipts cannot claim success")

    py = document["pypi"]
    packages = _inventory(py, "pypi", start, end, key="packages", counted=False)
    seen = set()
    for item in packages:
        name = item.get("name")
        _require(isinstance(name, str) and PACKAGE.fullmatch(name) is not None, "invalid PyPI name")
        normalized = re.sub(r"[-_.]+", "-", name.casefold())
        _require(normalized not in seen, "duplicate PyPI name")
        seen.add(normalized)
        _require(item.get("org") == "szl-holdings" and item.get("verified_org") is True,
                 "PyPI ownership is unconfirmed")
        _require(item.get("url") == "https://pypi.org/project/" + name + "/", "PyPI URL mismatch")
        _require(start <= _time(item.get("fetched_at"), "package.fetched_at") <= end, "PyPI ownership is not fresh")
        _require(item.get("daily") == [], "unrefreshed PyPI series must be empty")
        for metric in ("dl_last_day", "dl_last_week", "dl_last_month"):
            _count(item.get(metric), "PyPI " + metric, nullable=True)
        if item.get("stats_error"):
            _require(item.get("stats_fetched_at") is None and all(item.get(key) is None for key in ("dl_last_day", "dl_last_week", "dl_last_month")), "failed PyPI statistics cannot retain metrics")
        else:
            _require(start <= _time(item.get("stats_fetched_at"), "package.stats_fetched_at") <= end,
                     "PyPI statistics are not fresh")
        _require(py["status"] != "ok" or not item.get("stats_error"), "failed statistics cannot claim ok")

    flags = document["flags"]
    for key in ("readiness", "front_door_claims"):
        block = _object(flags.get(key), "flags." + key)
        _source(block, "flags." + key, start, end, attempted=False)
    ready = flags["readiness"]
    _require(ready.get("ready") is None or type(ready["ready"]) is bool, "readiness must be boolean or unknown")
    for key in ("ready_tiles", "service_blockers"):
        _require(all(isinstance(item, str) for item in _array(ready.get(key, []), "readiness." + key)), "readiness text list is invalid")
    for tile in _array(ready.get("blocked_tiles", []), "readiness.blocked_tiles"):
        tile = _object(tile, "blocked tile")
        _require(all(isinstance(item, str) for item in _array(tile.get("reasons"), "tile reasons")), "tile reasons must be strings")
    if ready["status"] == "error":
        _require(ready.get("ready") is None and not ready.get("ready_tiles") and not ready.get("blocked_tiles"), "failed readiness cannot retain claims")
    front = flags["front_door_claims"]
    claims = _object(front.get("claims"), "front-door claims")
    _require(front["status"] != "error" or not claims, "failed front door cannot retain claims")
    platform = _object(flags.get("platform_feature_flags"), "platform feature flags")
    _require(platform.get("status") == "unavailable" and platform.get("flags") == [] and flags.get("governance") == [],
             "unrevalidated policy flags cannot be republished as current")

    cf = document["cloudflare"]
    _require(cf.get("status") in {"snapshot", "unavailable"}, "Cloudflare cannot claim a live read")
    zones = _object(cf.get("zones"), "Cloudflare zones")
    _require(set(zones) <= {"a-11-oy.com", "a11oy.net"}, "Cloudflare zone escaped the public allowlist")
    _require((cf["status"] == "snapshot") == bool(zones), "Cloudflare snapshot status is inconsistent")
    for zone in zones.values():
        zone = _object(zone, "Cloudflare zone")
        _require(zone.get("status") == "ok" and _time(zone.get("fetched_at"), "zone.fetched_at") <= start,
                 "Cloudflare zone must keep its historical observation")
        for window in ("last_24h", "last_7d"):
            _object(zone.get(window), "Cloudflare window")
        for series in ("hourly", "daily"):
            _require(all(isinstance(row, dict) for row in _array(zone.get(series), "Cloudflare series")), "Cloudflare rows must be objects")
    if zones:
        _require(_time(cf.get("fetched_at"), "cloudflare.fetched_at") <= start, "Cloudflare date cannot be refreshed")
    return start, end


def apply_snapshot(*, repo_root: Path, files: list[deploy.PublicationFile],
                   snapshot_path: Path, source_sha: str, source_digests: dict[str, str],
                   now: datetime | None = None) -> tuple[list[deploy.PublicationFile], dict[str, Any]]:
    """Replace only holo/data.json and return evidence of its derivation."""
    _require(isinstance(source_sha, str) and deploy.SHA_RE.fullmatch(source_sha) is not None,
             "source revision must be an exact Git SHA")
    root = repo_root.resolve()
    matches = [item for item in files if item.destination == DESTINATION]
    _require(len(matches) == 1, "exactly one reviewed holo/data.json destination is required")
    baseline = matches[0]
    _require(baseline.source.absolute() == root / BASELINE_PATH, "baseline source path is not canonical")
    candidate = snapshot_path.absolute()
    _require(all(candidate.resolve() != item.source.resolve() for item in files),
             "generated snapshot cannot alias a reviewed source file")
    generator_digest = source_digests.get(GENERATOR_PATH)
    _require(isinstance(generator_digest, str) and SHA256.fullmatch(generator_digest) is not None,
             "reviewed generator digest missing")
    generator_bytes = _read_regular(root / GENERATOR_PATH, "generator")
    _require(deploy.sha256_bytes(generator_bytes) == generator_digest, "generator bytes differ from reviewed source")
    baseline_bytes = _read_regular(baseline.source, "baseline")
    _require(deploy.sha256_bytes(baseline_bytes) == baseline.sha256 and len(baseline_bytes) == baseline.size,
             "baseline bytes changed after manifest validation")
    raw = _read_regular(candidate, "snapshot")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_nonfinite)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, deploy.ContractError):
            raise
        raise deploy.ContractError("Holo observation: invalid JSON document") from exc
    document = _object(document, "document")
    current = datetime.now(timezone.utc) if now is None else now
    _require(isinstance(current, datetime) and current.tzinfo is not None and current.utcoffset() is not None,
             "current time must be timezone aware")
    _validate(document, current.astimezone(timezone.utc))
    replacement = deploy.PublicationFile(candidate, DESTINATION, deploy.sha256_bytes(raw), len(raw))
    output = [replacement if item.destination == DESTINATION else item for item in files]
    sources = {"hf": document["hf"], "github": document["github"], "pypi": document["pypi"],
               "cloudflare": document["cloudflare"], **{"hf." + name: block for name, block in document["hf"]["groups"].items()},
               **{"flags." + name: document["flags"][name] for name in ("readiness", "front_door_claims", "platform_feature_flags")}}
    summary_keys = ("status", "fetched_at", "attempted_at", "inventory_complete", "public_count", "public_active", "public_archived")
    provenance = {
        "kind": "generated_public_observation", "source_code_revision": source_sha,
        "destination": DESTINATION,
        "generator": {"path": GENERATOR_PATH, "sha256": generator_digest},
        "baseline": {"path": BASELINE_PATH, "sha256": baseline.sha256, "size": baseline.size},
        "output": {"path": DESTINATION, "sha256": replacement.sha256, "size": replacement.size},
        "generated_at": document["generated_at"], "generated_at_end": document["generated_at_end"],
        "source_observations": {name: {key: block[key] for key in summary_keys if key in block} for name, block in sources.items()},
    }
    return output, provenance
