#!/usr/bin/env python3
"""Scheduled v4-criteria measurement controller (part of szl-holdings/.github#606).

Doctrine: measure only what a non-browser client can measure, never fabricate.
Browser-render criteria are reported as UNAVAILABLE (reason needs_browser).
A Space metadata 401/403 records unavailable access without guessing visibility.
"""
import datetime
import json
import re
import urllib.error
import urllib.request

SURFACES_PATH = "surfaces/v4_surfaces.json"
RECEIPT_PATH = "receipt_v4_criteria.json"
COMMENT_PATH = "comment_body.txt"
ISSUE_NUMBER = 606

BROWSER_CRITERIA = [
    "overflow",
    "touch_target_44px",
    "rendered_focus_hover",
    "viewport_rendering",
    "clarity_30_seconds",
    "diligence_path",
]

STATIC_CRITERIA = [
    "title",
    "viewport_meta",
    "focus_visible_marker",
    "prefers_reduced_motion_marker",
    "safe_area_inset_marker",
    "github_source_links",
    "hf_evidence_links",
]


def fetch(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "szl-v4-criteria-controller/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.getcode(), resp.read().decode("utf-8", "replace"), resp.geturl(), resp.headers.get_content_type()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read().decode("utf-8", "replace"), exc.geturl(), exc.headers.get_content_type()
        except Exception:
            return exc.code, "", url, None
    except Exception as exc:
        return None, "transport_error: " + str(exc)[:120], url, None


def resolve_space(space_id):
    """Resolve a public, running application through the Hub's Space-specific API."""
    if not isinstance(space_id, str) or not re.fullmatch(r"SZLHOLDINGS/[A-Za-z0-9][A-Za-z0-9._-]*", space_id):
        return None, {"space_id": space_id, "http_status": None, "reason": "invalid_space_id"}
    api = "https://huggingface.co/api/spaces/" + space_id
    status, body, _, _ = fetch(api)
    info = {"space_id": space_id, "metadata_url": api, "http_status": status}
    if status != 200:
        reason = "space_metadata_access_unavailable" if status in (401, 403) else "space_metadata_unavailable"
        return None, {**info, "reason": reason}
    try:
        metadata = json.loads(body)
    except ValueError:
        metadata = None
    if not isinstance(metadata, dict) or metadata.get("id") != space_id:
        return None, {**info, "reason": "space_identity_unconfirmed"}
    if metadata.get("private") is not False or metadata.get("gated"):
        return None, {**info, "reason": "space_access_restricted"}
    runtime = metadata.get("runtime")
    stage = runtime.get("stage") if isinstance(runtime, dict) else None
    info["stage"] = stage
    if stage != "RUNNING":
        return None, {**info, "reason": "space_not_running"}
    host = metadata.get("host")
    if not isinstance(host, str) or not re.fullmatch(r"https://[a-z0-9-]+(?:[.]static)?[.]hf[.]space/?", host):
        return None, {**info, "reason": "space_runtime_origin_unconfirmed"}
    return host.rstrip("/"), info


def measure_surface(surface):
    url = surface.get("url")
    resolution = None
    reason = None
    if "space_id" in surface:
        url, resolution = resolve_space(surface["space_id"])
        reason = resolution.get("reason")
    status, body, final_url, mime = (None, "", None, None) if reason else fetch(url)
    if not reason and status == 200 and surface.get("kind") == "hf_space":
        # Each configured Space origin is an HTTPS root without credentials or a port.
        # Require a URL boundary before accepting a path, query, or fragment.
        origin = url.rstrip("/")
        if final_url != origin and not final_url.startswith((origin + "/", origin + "?", origin + "#")):
            reason = "off_origin_response"
        elif mime not in {"text/html", "application/xhtml+xml"}:
            reason = "non_html_response"
    row = {
        "name": surface["name"],
        "url": url,
        "kind": surface.get("kind", "unknown"),
        "priority": surface.get("priority"),
        "http_reachable": {"value": None if reason else status is not None, "status": status},
    }
    if resolution is not None:
        row["space_resolution"] = resolution
    if status == 200 and body and not reason:
        title = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
        row["title"] = {"value": title.group(1).strip()[:120] if title else None}
        row["viewport_meta"] = {
            "value": bool(re.search(r"<meta[^>]+viewport", body, re.I))
        }
        row["focus_visible_marker"] = {"value": ":focus-visible" in body}
        row["prefers_reduced_motion_marker"] = {
            "value": "prefers-reduced-motion" in body
        }
        row["safe_area_inset_marker"] = {"value": "safe-area-inset" in body}
        row["github_source_links"] = {"value": body.count("github.com")}
        row["hf_evidence_links"] = {
            "value": body.count("huggingface.co") + body.count("hf.space")
        }
    else:
        if reason is None:
            if status is None:
                reason = "transport_error"
            elif status in (401, 403):
                reason = "auth_required"
            else:
                reason = "empty_body" if status == 200 else "non_200_status"
        row["http_reachable"]["reason"] = reason
        for crit in STATIC_CRITERIA:
            row[crit] = {"value": None, "reason": reason}
    for crit in BROWSER_CRITERIA:
        row[crit] = {"value": None, "reason": "needs_browser"}
    return row


def cell(row, crit):
    entry = row.get(crit) or {}
    if entry.get("value") is not None:
        return str(entry["value"])[:40]
    return "n/a(" + str(entry.get("reason", "unknown")) + ")"


def main():
    with open(SURFACES_PATH, encoding="utf-8") as handle:
        surfaces = json.load(handle)["surfaces"]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    results = [measure_surface(s) for s in surfaces]
    receipt = {
        "controller": "v4-criteria-controller",
        "version": 2,
        "issue": "szl-holdings/.github#606",
        "measured_at": stamp,
        "note": (
            "static measurements only; browser-render criteria are "
            "UNAVAILABLE (needs_browser); Space metadata access failures are recorded separately"
        ),
        "results": results,
    }
    with open(RECEIPT_PATH, "w", encoding="utf-8") as handle:
        json.dump(receipt, handle, indent=2)
    nl = chr(10)
    header = (
        "| surface | ok | status | title | viewport | focus | motion | "
        "safe-area | gh links | hf links |"
    )
    lines = [
        "Scheduled v4-criteria measurement (part of #" + str(ISSUE_NUMBER) + ").",
        "",
        "Measured at " + stamp + " by scripts/v4_criteria_controller.py.",
        "Static criteria only; browser-render criteria are UNAVAILABLE (needs_browser).",
        "",
        header,
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in results:
        http = row["http_reachable"]
        lines.append(
            "| " + " | ".join([
                row["name"],
                cell(row, "http_reachable"),
                str(http["status"]),
                cell(row, "title"),
                cell(row, "viewport_meta"),
                cell(row, "focus_visible_marker"),
                cell(row, "prefers_reduced_motion_marker"),
                cell(row, "safe_area_inset_marker"),
                cell(row, "github_source_links"),
                cell(row, "hf_evidence_links"),
            ]) + " |"
        )
    with open(COMMENT_PATH, "w", encoding="utf-8") as handle:
        handle.write(nl.join(lines))
    print("measured " + str(len(results)) + " surfaces at " + stamp)


if __name__ == "__main__":
    main()
