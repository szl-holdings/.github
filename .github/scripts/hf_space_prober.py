#!/usr/bin/env python3
"""Hugging Face organization prober: Space runtime, visibility and card governance.

Reads the live Hub API for one organization and records, per asset:
  - visibility (private/public)
  - Space runtime stage (RUNNING / BUILDING / RUNTIME_ERROR / PAUSED / SLEEPING / ...)
  - declared license, and where the declaration was found
  - presence of a governance stamp carrying a literal model-ID backlink

Every row carries a doctrine label: MEASURED when the API answered, UNAVAILABLE
when it refused, UNKNOWN when the field was never probed. Nothing is inferred.

stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HUB = "https://huggingface.co"
UA = "szl-hf-space-prober/1.1"
RUNNING = "RUNNING"
STAMP_HINTS = ("governance", "governed", "measured truth", "provenance")
FM_LICENSE = re.compile(r"^license:\s*['\"]?([^'\"\s#]+)", re.MULTILINE)


def hub_url(url: str) -> str:
    """Admit only an HTTPS Hub origin, never embedded credentials or fragments."""
    absolute = urllib.parse.urljoin(HUB, url)
    parsed = urllib.parse.urlparse(absolute)
    if (parsed.scheme != "https" or parsed.netloc != "huggingface.co"
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("unsafe Hub URL origin")
    return absolute


class HubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not let urllib forward an organization credential to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            destination = hub_url(newurl)
        except ValueError as exc:
            raise urllib.error.URLError(str(exc)) from exc
        return super().redirect_request(req, fp, code, msg, headers, destination)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hub_get(path: str, token: str | None, raw: bool = False, headers_out: dict | None = None):
    try:
        url = hub_url(path)
    except ValueError:
        return None, 0
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(HubRedirectHandler())
    for attempt in range(3):
        try:
            with opener.open(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", "replace")
                if headers_out is not None:
                    headers_out.update(resp.headers.items())
                return (body if raw else json.loads(body or "null")), resp.status
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(4 * (attempt + 1))
                continue
            return None, exc.code
        except urllib.error.URLError:
            if attempt < 2:
                time.sleep(3)
                continue
            return None, 0
        except (UnicodeError, json.JSONDecodeError):
            return None, 0
    return None, 0


def organization_auth(org: str, token: str | None) -> dict:
    """Prove that the selected credential belongs to the requested organization.

    Only aggregate authentication status and organization role are retained.
    A nonempty public listing without this proof is not full-estate coverage.
    """
    if not token:
        return {"label": "UNAVAILABLE", "verified": False,
                "detail": "no HF organization credential supplied"}
    body, status = hub_get("/api/whoami-v2", token)
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("orgs"), list):
        return {"label": "UNAVAILABLE", "verified": False, "http_status": status,
                "detail": "HF identity preflight failed or returned malformed data"}
    memberships = [item for item in body["orgs"]
                   if isinstance(item, dict) and isinstance(item.get("name"), str)
                   and item["name"].casefold() == org.casefold()]
    if len(memberships) != 1:
        return {"label": "UNAVAILABLE", "verified": False, "http_status": status,
                "detail": "credential has no unambiguous requested-organization membership"}
    role = memberships[0].get("roleInOrg")
    if role not in ("read", "admin", "write", "contributor"):
        return {"label": "UNAVAILABLE", "verified": False, "http_status": status,
                "detail": "requested-organization read role is absent or unrecognized"}
    return {"label": "MEASURED", "verified": True, "http_status": status,
            "organization_role": role}


def next_link(headers: dict) -> str | None:
    """Parse RFC-style Link parameters; malformed metadata never ends a listing."""
    header = headers.get("Link") or headers.get("link") or ""
    if not isinstance(header, str):
        raise ValueError("malformed Hub Link header")
    following = None
    for part in re.split(r",(?=\s*<)", header.strip()):
        if not part:
            continue
        match = re.fullmatch(r"\s*<([^<>]+)>\s*((?:;\s*[A-Za-z][A-Za-z0-9_-]*\s*=\s*"
                             r"(?:\"[^\"]*\"|[^;\"\s]+))*)", part)
        if not match:
            raise ValueError("malformed Hub pagination Link")
        parameters = re.findall(
            r";\s*([^=;\s]+)\s*=\s*(?:\"([^\"]*)\"|([^;\s]+))",
            match.group(2),
        )
        relations = [
            (quoted or bare).lower()
            for name, quoted, bare in parameters
            if name.lower() == "rel"
        ]
        if not any("next" in relation.split() for relation in relations):
            continue
        if following is not None:
            raise ValueError("ambiguous multiple Hub next links")
        try:
            following = hub_url(match.group(1))
        except ValueError as exc:
            raise ValueError("unsafe Hub pagination origin") from exc
    return following


OVERVIEW_COUNTS = {"models": "numModels", "datasets": "numDatasets", "spaces": "numSpaces"}


def organization_inventory_totals(org: str, token: str | None) -> tuple[dict, dict]:
    """Bind read coverage to the Hub's independent organization inventory totals.

    Public-only organizations are valid: positive private coverage is not a
    substitute for reconciling every returned row with the authoritative count.
    """
    body, status = hub_get(f"/api/organizations/{urllib.parse.quote(org, safe='')}/overview", token)
    if (status != 200 or not isinstance(body, dict) or not isinstance(body.get("name"), str)
            or body["name"].casefold() != org.casefold()):
        return {}, {"label": "UNAVAILABLE", "verified": False, "http_status": status,
                    "detail": "organization inventory overview unavailable or malformed"}
    totals = {}
    for kind, field in OVERVIEW_COUNTS.items():
        value = body.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return {}, {"label": "UNAVAILABLE", "verified": False, "http_status": status,
                        "detail": f"organization inventory total {field} unavailable or malformed"}
        totals[kind] = value
    return totals, {"label": "MEASURED", "verified": True, "http_status": status,
                    "expected_totals": totals}


def valid_listing_row(row) -> bool:
    return (isinstance(row, dict) and isinstance(row.get("id"), str) and bool(row["id"])
            and isinstance(row.get("private"), bool))


def list_repos(kind: str, org: str, token: str | None) -> tuple[list, int, dict]:
    """Read every Hub page and return explicit status/coverage instead of zero defaults."""
    q = urllib.parse.urlencode({"author": org, "full": "true", "limit": 100})
    url = f"/api/{kind}?{q}"
    rows: list[dict] = []
    pages = 0
    seen_links: set[str] = set()
    status = 0
    while url:
        headers: dict = {}
        body, status = hub_get(url, token, headers_out=headers)
        if status != 200 or not isinstance(body, list):
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
            }
        if any(not valid_listing_row(row) for row in body):
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
                "listing_error": "malformed row or repository identifier",
            }
        if any(row["id"].partition("/")[0].casefold() != org.casefold()
               for row in body):
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
                "listing_error": "repository owner differs from requested organization",
            }
        pages += 1
        rows.extend(body)
        identifiers = [row["id"] for row in rows]
        if len(set(identifiers)) != len(identifiers):
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
                "listing_error": "duplicate repository identifier",
            }
        try:
            following = next_link(headers)
        except ValueError as exc:
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
                "listing_error": str(exc),
            }
        if not following:
            url = ""
        elif following in seen_links or pages >= 100:
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
                "listing_error": "pagination loop or safety cap",
            }
        else:
            seen_links.add(following)
            url = following
    return rows, 200, {
        "label": "MEASURED", "listing_complete": True,
        "listing_pages": pages, "listing_rows": len(rows),
    }


def has_own_backlink(kind: str, repo_id: str, text: str) -> bool:
    """Require a link to this asset or its same-named protected source repository."""
    owner, separator, name = repo_id.partition("/")
    if not separator or not owner or not name or "/" in name:
        return False
    prefix = {"spaces": "spaces/", "datasets": "datasets/", "models": ""}[kind]
    hub = re.compile(r"(?:https?://)?huggingface\.co/" + prefix
                     + re.escape(repo_id) + r"(?![\w./-])", re.I)
    source = re.compile(r"(?:https?://)?github\.com/szl-holdings/"
                        + re.escape(name) + r"(?![\w./-])", re.I)
    return bool(hub.search(text) or (kind == "spaces" and source.search(text)))


def card_text(kind: str, repo_id: str, token: str | None) -> tuple[str, str]:
    seg = {"spaces": "spaces/", "datasets": "datasets/", "models": ""}[kind]
    body, status = hub_get(f"/{seg}{repo_id}/raw/main/README.md", token, raw=True)
    if status == 200 and isinstance(body, str) and body.strip():
        return body, "MEASURED"
    return "", "UNKNOWN" if status == 200 else "UNAVAILABLE"


def front_matter_license(text: str) -> str | None:
    """Read `license:` from card YAML front matter.

    Some Hub cards begin with a status banner before the YAML block. The card
    remains authoritative, so accept a short leading banner and parse only the
    first front-matter block.
    """
    candidate = text
    if not candidate.startswith("---"):
        lines = candidate.splitlines()
        marker_index = next(
            (index for index, line in enumerate(lines[:64])
             if line.strip() == "---"),
            None,
        )
        if marker_index is None or marker_index == 0:
            return None
        banner = [line.strip() for line in lines[:marker_index] if line.strip()]
        # Only a short blockquote status banner may precede card front matter.
        # A thematic break in ordinary prose is not license metadata.
        if len("\n".join(lines[:marker_index])) > 4000 or not all(
                line.startswith(">") for line in banner):
            return None
        candidate = "\n".join(lines[marker_index:])
    if not candidate.startswith("---"):
        return None
    end = candidate.find("\n---", 3)
    block = candidate[3:end] if end != -1 else candidate[3:4000]
    m = FM_LICENSE.search(block)
    return m.group(1) if m else None


def probe(kind: str, org: str, token: str | None, check_cards: bool) -> tuple[list, dict]:
    repos, status, coverage = list_repos(kind, org, token)
    rows: list[dict] = []
    if not coverage["listing_complete"]:
        return rows, {"listing_status": status, **coverage}
    if not repos:
        # The governed SZLHOLDINGS estate is known nonempty. Never turn a bad
        # filter, credential downgrade or empty upstream page into three PASSes.
        return rows, {
            "listing_status": status, "label": "UNAVAILABLE",
            "listing_complete": False, "listing_pages": coverage["listing_pages"],
            "listing_rows": 0, "listing_error": "unexpected empty organization inventory",
        }

    for r in repos:
        if not valid_listing_row(r):
            return [], {
                "listing_status": status, "label": "UNAVAILABLE",
                "listing_complete": False, "listing_pages": coverage["listing_pages"],
                "listing_rows": len(rows), "listing_error": "malformed row or repository identifier",
            }
        repo_id = r["id"]
        card_data = r.get("cardData")
        tags = r.get("tags")
        runtime = r.get("runtime")
        if (card_data is not None and not isinstance(card_data, dict)) or (
                tags is not None and (not isinstance(tags, list)
                                      or any(not isinstance(tag, str) for tag in tags))) or (
                runtime is not None and not isinstance(runtime, dict)):
            return [], {
                "listing_status": status, "label": "UNAVAILABLE",
                "listing_complete": False, "listing_pages": coverage["listing_pages"],
                "listing_rows": len(rows), "listing_error": "malformed nested asset fields",
            }
        licenses = ((card_data or {}).get("license"),
                    next((tag.split(":", 1)[1] for tag in (tags or [])
                          if tag.startswith("license:")), None))
        if any(value is not None and (not isinstance(value, str) or not value.strip())
               for value in licenses):
            return [], {
                "listing_status": status, "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": coverage["listing_pages"], "listing_rows": len(rows),
                "listing_error": "malformed license metadata",
            }
        row = {
            "repo_id": repo_id,
            "kind": kind,
            "private": r["private"],
            "gated": r.get("gated", False),
            "likes": r.get("likes", 0),
            "last_modified": r.get("lastModified"),
            "license": next((value for value in licenses if value), None),
            "label": "MEASURED",
        }
        row["license_source"] = "index" if row["license"] else "UNKNOWN"
        if kind == "spaces":
            runtime = runtime or {}
            if not runtime.get("stage"):
                # 2026-11-26: the Hub spaces listing (GET /api/spaces?author=..&full=true)
                # no longer carries a runtime object in each row (measured 2026-11-26:
                # 0/75 rows with runtime.stage). Fall back to the per-space read, which
                # still reports runtime.stage. This enriches evidence only; the
                # fail-closed RUNNING admission below is unchanged.
                detail, detail_status = hub_get(f"/api/spaces/{repo_id}", token)
                row["runtime_detail_status"] = detail_status
                if isinstance(detail, dict) and isinstance(detail.get("runtime"), dict):
                    runtime = detail["runtime"]
            row["stage"] = runtime.get("stage") or (
                "UNAVAILABLE" if row.get("runtime_detail_status") != 200 else "UNKNOWN")
            hardware = runtime.get("hardware")
            if hardware is not None and not isinstance(hardware, dict):
                return [], {
                    "listing_status": status, "label": "UNAVAILABLE",
                    "listing_complete": False, "listing_pages": coverage["listing_pages"],
                    "listing_rows": len(rows), "listing_error": "malformed runtime hardware",
                }
            row["hardware"] = (hardware or {}).get("current")
            row["sdk"] = r.get("sdk")
            row["running"] = row["stage"] == RUNNING
            row["public_and_running"] = (not row["private"]) and row["running"]
        if check_cards:
            text, label = card_text(kind, repo_id, token)
            low = text.lower()
            row["card_label"] = label
            row["card_bytes"] = len(text)
            row["has_stamp"] = bool(text) and any(h in low for h in STAMP_HINTS)
            row["has_backlink"] = has_own_backlink(kind, repo_id, text)
            if not row["license"]:
                fm = front_matter_license(text)
                if fm:
                    row["license"] = fm
                    row["license_source"] = "card_front_matter"
        rows.append(row)

    spaces = [x for x in rows if x["kind"] == "spaces"]
    summary = {
        f"{kind}_total": len(rows),
        f"{kind}_public": sum(1 for x in rows if not x["private"]),
        f"{kind}_private": sum(1 for x in rows if x["private"]),
        f"{kind}_listing_status": status,
        f"{kind}_listing_complete": True,
        f"{kind}_listing_pages": coverage["listing_pages"],
    }
    if kind == "spaces":
        # Preserve the existing fail-closed admission count. A missing runtime
        # stage is *unproven*, not evidence that the Space is stopped.
        summary["public_not_running"] = sum(
            1 for x in spaces if not x["private"] and not x.get("running"))
        summary["public_runtime_unknown"] = sum(
            1 for x in spaces if not x["private"] and x.get("stage") == "UNKNOWN")
        summary["public_runtime_unavailable"] = sum(
            1 for x in spaces if not x["private"] and x.get("stage") == "UNAVAILABLE")
        summary["public_runtime_unproven"] = (
            summary["public_runtime_unknown"] + summary["public_runtime_unavailable"])
        summary["public_confirmed_not_running"] = sum(
            1 for x in spaces if not x["private"] and x.get("stage") not in
            ("RUNNING", "UNKNOWN", "UNAVAILABLE"))
        summary["stages"] = {}
        for x in spaces:
            summary["stages"][x.get("stage", "UNKNOWN")] = summary["stages"].get(x.get("stage", "UNKNOWN"), 0) + 1
    if check_cards:
        summary[f"{kind}_missing_stamp"] = sum(
            1 for x in rows if x.get("card_label") == "MEASURED" and not x.get("has_stamp"))
        summary[f"{kind}_missing_backlink"] = sum(
            1 for x in rows if x.get("card_label") == "MEASURED" and not x.get("has_backlink"))
        summary[f"{kind}_card_unreadable"] = sum(
            1 for x in rows if x.get("card_label") != "MEASURED")
        summary[f"{kind}_license_from_card"] = sum(
            1 for x in rows if x.get("license_source") == "card_front_matter")
    unlicensed = [x for x in rows if not x.get("license")]
    # Public-card hygiene is an externally visible control. Private assets may
    # intentionally omit a license and are reported separately without turning
    # the public estate red or inventing a legal grant.
    summary[f"{kind}_missing_license"] = sum(1 for x in unlicensed if not x.get("private"))
    summary[f"{kind}_private_license_unavailable"] = sum(
        1 for x in unlicensed if x.get("private"))
    return rows, summary


def inventory_diagnostics(summary: dict, expected_totals: dict) -> list[str]:
    """Compare counts without relaxing the full-inventory gate or logging IDs."""
    lines = []
    for kind in OVERVIEW_COUNTS:
        coverage = summary["read_coverage"].get(kind)
        if coverage is None:
            continue
        status = coverage["listing_status"]
        http = status if type(status) is int and 100 <= status <= 599 else "UNKNOWN"
        complete = coverage["listing_complete"] is True
        observed = summary.get(f"{kind}_total") if complete else None
        public = summary.get(f"{kind}_public") if complete else None
        expected = expected_totals.get(kind)
        if None in (observed, public, expected):
            comparison = "UNAVAILABLE"
        elif expected == observed:
            comparison = "TOTAL_MATCH"
        elif expected == public and public < observed:
            # Numeric agreement alone does not establish the overview's scope.
            comparison = "PUBLIC_ONLY_MATCH"
        else:
            comparison = "MISMATCH"
        coverage["overview_comparison"] = comparison
        lines.append(
            f"hf inventory: {kind} http={http} "
            f"public={public if public is not None else 'UNKNOWN'} "
            f"observed={observed if observed is not None else 'UNKNOWN'} "
            f"overview={expected if expected is not None else 'UNKNOWN'} "
            f"comparison={comparison}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default=os.environ.get("HF_ORG", "SZLHOLDINGS"))
    ap.add_argument("--kinds", default="spaces,models,datasets")
    ap.add_argument("--out-json", default="reports/governance/hf-spaces.json")
    ap.add_argument("--out-md", default="reports/governance/hf-spaces.md")
    ap.add_argument("--skip-cards", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    token = next((os.environ[k] for k in
                  ("HF_ORG_TOKEN", "HF_ORG_TOKEN1", "HF_TOKEN", "HF_WRITE_TOKEN")
                  if os.environ.get(k)), None)
    if not token:
        print("WARN: no HF token; full-estate coverage will remain UNAVAILABLE", file=sys.stderr)

    auth = organization_auth(args.org, token)
    all_rows, summary = [], {}
    coverage = {}
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    for kind in kinds:
        rows, s = probe(kind, args.org, token, not args.skip_cards)
        all_rows.extend(rows)
        summary.update(s)
        coverage[kind] = {
            "listing_complete": s.get(f"{kind}_listing_complete", False),
            "listing_status": s.get(f"{kind}_listing_status", s.get("listing_status", 0)),
            "listing_rows": s.get(f"{kind}_total", s.get("listing_rows", 0)),
            "listing_pages": s.get(f"{kind}_listing_pages", s.get("listing_pages", 0)),
            "error": s.get("listing_error"),
        }

    summary["read_coverage"] = coverage
    summary["listing_complete"] = bool(kinds) and all(
        item["listing_complete"] is True for item in coverage.values())
    summary["authentication"] = auth
    expected_totals, inventory = organization_inventory_totals(args.org, token)
    reconciliation = {
        kind: summary.get(f"{kind}_total") == expected
        for kind, expected in expected_totals.items()
    }
    inventory["totals_reconciled"] = (
        inventory["verified"] and set(kinds) == set(OVERVIEW_COUNTS) and all(reconciliation.values())
    )
    inventory["observed_totals"] = {kind: summary.get(f"{kind}_total") for kind in kinds}
    summary["organization_inventory"] = inventory
    summary["read_state"] = ("COMPLETE" if summary["listing_complete"] and auth["verified"]
                             and inventory["totals_reconciled"] else "UNAVAILABLE")
    diagnostics = inventory_diagnostics(summary, expected_totals)
    summary["cards_checked"] = not args.skip_cards
    if summary["listing_complete"] and not args.skip_cards:
        summary["missing_stamp"] = sum(
            v for k, v in summary.items() if k.endswith("_missing_stamp"))
        summary["missing_backlink"] = sum(
            v for k, v in summary.items() if k.endswith("_missing_backlink"))
        summary["missing_license"] = sum(
            v for k, v in summary.items() if k.endswith("_missing_license"))
        summary["private_license_unavailable"] = sum(
            v for k, v in summary.items() if k.endswith("_private_license_unavailable"))
        summary["license_from_card"] = sum(
            v for k, v in summary.items() if k.endswith("_license_from_card"))
    summary["token_present"] = bool(token)

    payload = {
        "schema": "szl.governance.hf_probe/v1",
        "generated_at": utc_now(),
        "hf_org": args.org,
        "summary": summary,
        "assets": all_rows,
        "receipt_state": "UNSIGNED_HONEST",
    }

    md = [f"# Hugging Face estate probe \u2014 `{args.org}`", "",
          f"- generated_at: `{utc_now()}`", ""]
    for k in sorted(summary):
        md.append(f"- {k}: {summary[k]}")
    offenders = [x for x in all_rows
                 if (x["kind"] == "spaces" and not x["private"] and not x.get("running"))
                 or (x.get("card_label") == "MEASURED" and not x.get("has_stamp"))
                 or (not x.get("license") and not x.get("private"))]
    if offenders:
        md += ["", "## Assets needing action", "",
               "| repo | kind | private | stage | stamp | license | license source |",
               "| --- | --- | --- | --- | --- | --- | --- |"]
        for x in offenders[:200]:
            md.append(f"| `{x['repo_id']}` | {x['kind']} | {x['private']} | "
                      f"{x.get('stage', '-')} | {x.get('has_stamp', '-')} | "
                      f"{x.get('license') or '-'} | {x.get('license_source', '-')} |")

    for path, blob in ((args.out_json, json.dumps(payload, indent=2, sort_keys=True) + "\n"),
                       (args.out_md, "\n".join(md) + "\n")):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(blob)

    for line in diagnostics:
        print(line)
    print(f"hf probe: read_state={summary['read_state']}; "
          f"{summary.get('spaces_total', 'UNKNOWN')} spaces, "
          f"{summary.get('public_not_running', 'UNKNOWN')} public not running, "
          f"{summary.get('missing_stamp', 'UNKNOWN')} missing stamp, "
          f"{summary.get('missing_license', 'UNKNOWN')} public assets missing license "
          f"({summary.get('license_from_card', 'UNKNOWN')} resolved from card); "
          f"{summary.get('private_license_unavailable', 'UNKNOWN')} private assets unlicensed")
    if args.dry_run:
        return 0
    if summary["read_state"] != "COMPLETE":
        return 1
    unreadable_cards = sum(
        1 for row in all_rows if not args.skip_cards and row.get("card_label") != "MEASURED")
    unknown_public_runtimes = summary.get("public_runtime_unproven",
                                          summary.get("public_runtime_unknown", 0))
    return 1 if (unreadable_cards or unknown_public_runtimes or
                 summary.get("public_confirmed_not_running", 0) or
                 summary.get("missing_stamp", 0) or summary.get("missing_backlink", 0)) else 0


if __name__ == "__main__":
    raise SystemExit(main())
