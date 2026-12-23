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
BACKLINK = re.compile(r"(?:huggingface\.co/(?:spaces/|datasets/)?[\w.-]+/[\w.-]+)|(?:github\.com/szl-holdings/[\w.-]+)", re.I)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hub_get(path: str, token: str | None, raw: bool = False, headers_out: dict | None = None):
    url = path if path.startswith("http") else HUB + path
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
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


def next_link(headers: dict) -> str | None:
    """Parse RFC-style Link parameters and admit only same-origin Hub cursors."""
    header = headers.get("Link") or headers.get("link") or ""
    for part in re.split(r",(?=\s*<)", header):
        match = re.fullmatch(r"\s*<([^>]+)>\s*(.*)", part)
        if not match:
            continue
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
        url = urllib.parse.urljoin(HUB, match.group(1))
        parsed = urllib.parse.urlparse(url)
        if (parsed.scheme != "https" or parsed.netloc != "huggingface.co"
                or parsed.username or parsed.password or parsed.fragment):
            raise ValueError("unsafe Hub pagination origin")
        return url
    return None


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
        if any(not isinstance(row, dict) for row in body):
            return rows, status, {
                "label": "UNAVAILABLE", "listing_complete": False,
                "listing_pages": pages, "listing_rows": len(rows),
                "listing_error": "malformed row",
            }
        pages += 1
        rows.extend(body)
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


def card_text(kind: str, repo_id: str, token: str | None) -> tuple[str, str]:
    seg = {"spaces": "spaces/", "datasets": "datasets/", "models": ""}[kind]
    body, status = hub_get(f"/{seg}{repo_id}/raw/main/README.md", token, raw=True)
    if status == 200 and isinstance(body, str):
        return body, "MEASURED"
    return "", "UNAVAILABLE" if status in (401, 403) else "UNKNOWN"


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
        repo_id = r.get("id") or f"{org}/{r.get('modelId', '?')}"
        row = {
            "repo_id": repo_id,
            "kind": kind,
            "private": bool(r.get("private")),
            "gated": r.get("gated", False),
            "likes": r.get("likes", 0),
            "last_modified": r.get("lastModified"),
            "license": ((r.get("cardData") or {}).get("license")
                        or next((t.split(":", 1)[1] for t in (r.get("tags") or [])
                                 if t.startswith("license:")), None)),
            "label": "MEASURED",
        }
        row["license_source"] = "index" if row["license"] else "UNKNOWN"
        if kind == "spaces":
            runtime = r.get("runtime") or {}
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
            row["hardware"] = (runtime.get("hardware") or {}).get("current")
            row["sdk"] = r.get("sdk")
            row["running"] = row["stage"] == RUNNING
            row["public_and_running"] = (not row["private"]) and row["running"]
        if check_cards:
            text, label = card_text(kind, repo_id, token)
            low = text.lower()
            row["card_label"] = label
            row["card_bytes"] = len(text)
            row["has_stamp"] = bool(text) and any(h in low for h in STAMP_HINTS)
            row["has_backlink"] = bool(BACKLINK.search(text))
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
        print("WARN: no HF token; private assets will report UNAVAILABLE", file=sys.stderr)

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
    summary["read_state"] = "COMPLETE" if summary["listing_complete"] else "UNAVAILABLE"
    summary["cards_checked"] = not args.skip_cards
    if summary["listing_complete"] and not args.skip_cards:
        summary["missing_stamp"] = sum(
            v for k, v in summary.items() if k.endswith("_missing_stamp"))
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

    print(f"hf probe: read_state={summary['read_state']}; "
          f"{summary.get('spaces_total', 0)} spaces, "
          f"{summary.get('public_not_running', 'UNKNOWN')} public not running, "
          f"{summary.get('missing_stamp', 'UNKNOWN')} missing stamp, "
          f"{summary.get('missing_license', 'UNKNOWN')} public assets missing license "
          f"({summary.get('license_from_card', 'UNKNOWN')} resolved from card); "
          f"{summary.get('private_license_unavailable', 'UNKNOWN')} private assets unlicensed")
    if args.dry_run:
        return 0
    if not summary["listing_complete"]:
        return 1
    unreadable_cards = sum(
        1 for row in all_rows if not args.skip_cards and row.get("card_label") != "MEASURED")
    unknown_public_runtimes = summary.get("public_runtime_unknown", 0)
    return 1 if (unreadable_cards or unknown_public_runtimes or
                 summary.get("public_confirmed_not_running", 0) or
                 summary.get("missing_stamp", 0)) else 0


if __name__ == "__main__":
    raise SystemExit(main())
