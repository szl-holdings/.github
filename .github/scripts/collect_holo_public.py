#!/usr/bin/env python3
"""Collect the public Holo observation document; never publish to a provider.

Example (run from the canonical .github repository):
  python .github/scripts/collect_holo_public.py \
    --previous huggingface/org-card/holo/data.json \
    --out huggingface/org-card/holo/data.json

HF is always anonymous. Optional GITHUB_TOKEN is sent only to api.github.com,
for public repository metadata. No repository trees, private APIs, CF APIs,
inference requests, writes, or HF credentials are used. The existing central
publisher may publish this as an explicitly declared derived public observation:
its reviewed protected-main workflow must bind the exact generator source,
input/output hashes and observation dates. It must not describe generated data
as Git-committed bytes. This script itself has no publication authority.

An unavailable inventory has no cached identifiers or fabricated zero count.
Its previous valid observation date survives as fetched_at, with an explicit
error and a separate attempted_at. Retained classification and CF observations
keep their original dates and cannot become live merely by running this script.
Exit 0: current HF/GitHub inventories complete. Exit 3: a safe document was
written with unavailable/partial inventory. Exit 2: invalid input/output; the
destination was not replaced. Ancillary source status remains in the document.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SCHEMA = "szl.holo-live/v1"
COLLECTOR = "collect_holo_public.py"
HF_ORG = "SZLHOLDINGS"
GH_ORG = "szl-holdings"
HF_API = "https://huggingface.co/api"
GH_API = "https://api.github.com"
HEALTH_URL = "https://a-11-oy.com/api/a11oy/healthz"
CLAIMS_URL = "https://huggingface.co/spaces/SZLHOLDINGS/README/raw/main/deployment.json"
PYPI_ORG_URL = "https://pypi.org/org/szl-holdings/"
SCOPE = "public repos only; private repos are neither counted nor named"
TAGS = {"quartet-core", "rust", "coffee", "lean", "lean-project", "mathlib",
        "material-science", "audit", "python", "pypi-mirror"}
GROUP_ORDER = ("quartet-core", "rust", "lean-project", "material-science", "audit", "pypi-mirror")
DOMAINS = {"python": "python", "rust": "rust", "coffee": "coffee",
           "material_science": "material-science", "lean": "lean-project",
           "mathlib": "mathlib", "audit": "audit", "pypi_mirror": "pypi-mirror"}
NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
PACKAGE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,198}[A-Za-z0-9])?\Z")
TOKEN = re.compile(r"hf_[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_"
                   r"|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[bp]-"
                   r"|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+")


class SourceError(Exception):
    """A bounded, non-sensitive error code that can safely enter public JSON."""


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def stamp(value):
    return value.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def valid_date(value, current):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed > current or parsed.year < 2000:
            return None
        return stamp(parsed)
    except (ValueError, TypeError, OverflowError):
        return None


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def text_value(value, limit=200):
    if not isinstance(value, str) or TOKEN.search(value):
        return None
    return "".join(c for c in value[:limit] if c >= " " and c != "\x7f")


def number(value, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    if not math.isfinite(value) or value < 0 or (maximum is not None and value > maximum):
        return None
    return value


def integer(value, maximum=None):
    return value if type(value) is int and number(value, maximum) is not None else None


def safe_name(value):
    return isinstance(value, str) and NAME.fullmatch(value) is not None and value not in (".", "..")


def list_strings(value):
    if not isinstance(value, list):
        return []
    return [v for x in value[:100] if (v := text_value(x)) is not None]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SourceError("HTTP_REDIRECT_REFUSED")


def http_transport(url, headers, timeout, max_bytes):
    opener = urllib.request.build_opener(NoRedirect())
    request = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
            return response.status, dict(response.headers), body
    except urllib.error.HTTPError as error:
        # Neither a server error body nor request headers may enter public output.
        return error.code, dict(error.headers or {}), b""


class Client:
    """A shared, bounded request budget. HF never receives any bearer token."""

    def __init__(self, github_token=None, timeout=12, attempts=2, max_pages=20,
                 budget_seconds=180, max_requests=160, max_bytes=4_000_000,
                 transport=http_transport, sleep=time.sleep, monotonic=time.monotonic):
        self.github_token = github_token
        self.timeout = timeout
        self.attempts = attempts
        self.max_pages = max_pages
        self.max_requests = max_requests
        self.max_bytes = max_bytes
        self.transport = transport
        self.sleep = sleep
        self.monotonic = monotonic
        self.deadline = monotonic() + budget_seconds
        self.lock = threading.Lock()
        self.requests = 0

    def get(self, url, as_json=True):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port or parsed.fragment:
            raise SourceError("UNSAFE_URL")
        if parsed.hostname not in {"huggingface.co", "api.github.com", "a-11-oy.com", "pypi.org", "pypistats.org"}:
            raise SourceError("UNSAFE_URL")
        headers = {"User-Agent": "szl-holo-public-collector/1.0", "Accept": "application/json" if as_json else "text/html"}
        if parsed.hostname == "api.github.com":
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            if self.github_token:
                headers["Authorization"] = "Bearer " + self.github_token
        for attempt in range(self.attempts):
            with self.lock:
                remaining = self.deadline - self.monotonic()
                if remaining <= 0 or self.requests >= self.max_requests:
                    raise SourceError("REQUEST_BUDGET_EXHAUSTED")
                self.requests += 1
            try:
                status, response_headers, body = self.transport(url, headers, min(self.timeout, remaining), self.max_bytes)
            except SourceError:
                raise
            except (OSError, TimeoutError, urllib.error.URLError):
                status, response_headers, body = 0, {}, b""
            response_headers = {str(k).lower(): str(v) for k, v in response_headers.items()}
            if status == 200:
                if len(body) > self.max_bytes:
                    raise SourceError("RESPONSE_TOO_LARGE")
                try:
                    decoded = body.decode("utf-8")
                    return (json.loads(decoded) if as_json else decoded), response_headers
                except (UnicodeDecodeError, ValueError):
                    raise SourceError("INVALID_RESPONSE") from None
            code = "NETWORK_UNAVAILABLE" if status == 0 else "HTTP_" + str(status)
            if status not in (0, 403, 429, 500, 502, 503, 504) or attempt + 1 == self.attempts:
                raise SourceError(code)
            retry_after = response_headers.get("retry-after", "")
            # Do not violate a provider's longer backoff to fit our short job.
            if retry_after and (not retry_after.isdigit() or int(retry_after) > 2):
                raise SourceError(code)
            delay = int(retry_after) if retry_after else 0.5 * (attempt + 1)
            if self.monotonic() + delay >= self.deadline:
                raise SourceError("REQUEST_BUDGET_EXHAUSTED")
            self.sleep(delay)
        raise SourceError("NETWORK_UNAVAILABLE")

    def pages(self, initial_url, family):
        url, visited, rows = initial_url, set(), []
        for _ in range(self.max_pages):
            self.check_page_url(url, family)
            if url in visited:
                raise SourceError("PAGINATION_CYCLE")
            visited.add(url)
            payload, headers = self.get(url)
            if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
                raise SourceError("INVALID_INVENTORY")
            rows.extend(payload)
            links = re.findall(r'<([^>]+)>\s*;\s*rel="?([^",; ]+)"?', headers.get("link", ""))
            next_urls = [target for target, relation in links if relation == "next"]
            if not next_urls:
                return rows
            if len(next_urls) != 1:
                raise SourceError("INVALID_PAGINATION")
            url = next_urls[0]
        raise SourceError("PAGINATION_LIMIT")

    @staticmethod
    def check_page_url(url, family):
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port or parsed.fragment:
            raise SourceError("UNSAFE_PAGINATION")
        if family.startswith("hf:"):
            kind = family.split(":", 1)[1]
            valid = parsed.netloc == "huggingface.co" and parsed.path == "/api/" + kind and query.get("author") == [HF_ORG]
        else:
            path_ok = parsed.path == "/orgs/" + GH_ORG + "/repos" or re.fullmatch(r"/organizations/[0-9]+/repos", parsed.path)
            valid = parsed.netloc == "api.github.com" and path_ok and query.get("type") == ["public"]
        if not valid:
            raise SourceError("UNSAFE_PAGINATION")


def error_block(previous, current, source, code, **fields):
    previous = object_or_empty(previous)
    return {"source": source, "fetched_at": valid_date(previous.get("fetched_at"), current),
            "attempted_at": stamp(current), "status": "error", "error": code, **fields}


def collect_hf_group(client, kind, previous, clock):
    source = HF_API + "/" + kind + "?author=" + HF_ORG
    attempted = clock()
    expansion = ["private", "likes", "lastModified", "trendingScore"]
    expansion += ["runtime", "sdk"] if kind == "spaces" else ["downloads", "downloadsAllTime"]
    if kind == "models":
        expansion += ["pipeline_tag"]
    url = HF_API + "/" + kind + "?" + urllib.parse.urlencode(
        [("author", HF_ORG), ("limit", "100")] + [("expand[]", item) for item in expansion])
    try:
        rows = client.pages(url, "hf:" + kind)
        items, seen, incomplete = [], set(), False
        for row in rows:
            rid = row.get("id") or row.get("modelId")
            name = rid.split("/", 1)[1] if isinstance(rid, str) and rid.startswith(HF_ORG + "/") else None
            if row.get("private") is not False or not safe_name(name) or rid in seen:
                incomplete = True
                continue
            seen.add(rid)
            runtime = object_or_empty(row.get("runtime"))
            items.append({"id": rid, "downloads_30d": integer(row.get("downloads")),
                          "downloads_all_time": integer(row.get("downloadsAllTime")), "likes": integer(row.get("likes")),
                          "trending": number(row.get("trendingScore")), "last_modified": valid_date(row.get("lastModified"), clock()),
                          "pipeline_tag": text_value(row.get("pipeline_tag")), "sdk": text_value(row.get("sdk")),
                          "runtime_stage": text_value(runtime.get("stage")) if kind == "spaces" else None,
                          "hardware": text_value(object_or_empty(runtime.get("hardware")).get("current")) if kind == "spaces" else None})
        if incomplete and not items:
            raise SourceError("PUBLIC_VISIBILITY_UNCONFIRMED")
        return {"source": source, "fetched_at": stamp(clock()), "attempted_at": stamp(attempted),
                "status": "partial" if incomplete else "ok", "scope": "public", "inventory_complete": not incomplete,
                "public_count": len(items), "items": sorted(items, key=lambda item: item["id"].lower())}
    except SourceError as error:
        return error_block(previous, attempted, source, str(error), scope="public", inventory_complete=False, public_count=None, items=[])


def collect_hf(client, previous, clock):
    previous = object_or_empty(previous)
    old_groups = object_or_empty(previous.get("groups"))
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {kind: pool.submit(collect_hf_group, client, kind, old_groups.get(kind), clock)
                   for kind in ("models", "datasets", "spaces", "kernels")}
        groups = {kind: future.result() for kind, future in futures.items()}
    good = [group["fetched_at"] for group in groups.values() if group["status"] in ("ok", "partial")]
    return {"source": HF_API + " (anonymous; author=" + HF_ORG + ")", "scope": SCOPE,
            "collector": COLLECTOR, "fetched_at": min(good) if good else valid_date(previous.get("fetched_at"), clock()),
            "status": "ok" if all(group["status"] == "ok" for group in groups.values()) else "partial" if good else "error",
            "groups": groups}


def classification(row, old_item, previous_date, current):
    old_item = object_or_empty(old_item)
    observed = valid_date(old_item.get("classification_fetched_at") or previous_date, current)
    old_tags = old_item.get("tags")
    if observed and isinstance(old_tags, list) and all(isinstance(tag, str) and tag in TAGS for tag in old_tags):
        tags = sorted(set(old_tags))
        basis = "Retained reviewed classification; repository visibility rechecked, files not reinspected"
    else:
        language = row.get("language")
        tags = {"Python": ["python"], "Rust": ["rust"], "Lean": ["lean", "lean-project"],
                "CoffeeScript": ["coffee"]}.get(language, [])
        observed, basis = stamp(current), "GitHub primary-language metadata only; no file inspection"
    group = next((name for name in GROUP_ORDER if name in tags), None)
    group = group or ("python" if "python" in tags else "other" if row.get("language") else "uncovered")
    return {"group": group, "tags": tags, "classification_fetched_at": observed, "classification_basis": basis}


def collect_github(client, previous, clock):
    previous = object_or_empty(previous)
    source = GH_API + "/orgs/" + GH_ORG + "/repos?type=public"
    attempted = clock()
    try:
        rows = client.pages(source + "&per_page=100&sort=full_name&direction=asc", "github")
        old_date = valid_date(previous.get("classification_fetched_at") or previous.get("fetched_at"), attempted)
        old_items = {item["id"]: item for item in previous.get("items", [])
                     if isinstance(item, dict) and safe_name(item.get("id"))} if isinstance(previous.get("items"), list) else {}
        items, seen, incomplete = [], set(), False
        for row in rows:
            name, owner = row.get("name"), object_or_empty(row.get("owner")).get("login")
            if (row.get("private") is not False or row.get("visibility", "public") != "public"
                    or not safe_name(name) or not isinstance(owner, str) or owner.lower() != GH_ORG
                    or not isinstance(row.get("full_name"), str) or row["full_name"].lower() != GH_ORG + "/" + name.lower()
                    or name.lower() in seen or type(row.get("archived")) is not bool):
                incomplete = True
                continue
            seen.add(name.lower())
            items.append({"id": name, "url": "https://github.com/" + GH_ORG + "/" + name,
                          "archived": row["archived"], "fork": row.get("fork") if type(row.get("fork")) is bool else None,
                          "primary_language": text_value(row.get("language")), "stars": integer(row.get("stargazers_count")),
                          "open_issues": integer(row.get("open_issues_count")), "description": text_value(row.get("description")),
                          "last_modified": valid_date(row.get("pushed_at"), clock()), "classify_error": None,
                          **classification(row, old_items.get(name), old_date, attempted)})
        if incomplete and not items:
            raise SourceError("PUBLIC_VISIBILITY_UNCONFIRMED")
        active = [item for item in items if not item["archived"]]
        domains = {name: sum(tag in item["tags"] for item in active) for name, tag in DOMAINS.items()}
        domains["uncovered"] = sum(item["group"] == "uncovered" for item in active)
        return {"source": source + " (paginated metadata; no repository-tree requests)", "scope": SCOPE,
                "collector": COLLECTOR, "fetched_at": stamp(clock()), "attempted_at": stamp(attempted),
                "status": "partial" if incomplete else "ok", "inventory_complete": not incomplete,
                "public_count": len(items), "public_active": len(active), "public_archived": len(items) - len(active),
                "classification_rule": "Current public GitHub metadata; reviewed tags retained only for currently public IDs at their original classification dates. No repository files inspected in this run.",
                "classification_fetched_at": min((item["classification_fetched_at"] for item in items), default=None),
                "domains": domains, "items": sorted(items, key=lambda item: item["id"].lower()),
                "quartet_audit": {"status": "unavailable", "fetched_at": valid_date(object_or_empty(previous.get("quartet_audit")).get("fetched_at"), attempted),
                                   "error": "AUDIT_RECEIPTS_NOT_REVALIDATED", "passes_expected": 10}}
    except SourceError as error:
        return error_block(previous, attempted, source, str(error), scope=SCOPE, collector=COLLECTOR, inventory_complete=False,
                           public_count=None, public_active=None, public_archived=None, domains={}, items=[],
                           classification_rule="Classification unavailable; no cached repository IDs exported", classification_fetched_at=None,
                           quartet_audit={"status": "unavailable", "fetched_at": None, "passes_expected": 10})


def historical_cloudflare(previous, current):
    previous = object_or_empty(previous)
    fetched = valid_date(previous.get("fetched_at"), current)
    zones = {}
    if fetched and previous.get("status") in ("ok", "partial", "snapshot"):
        for name in ("a-11-oy.com", "a11oy.net"):
            zone = object_or_empty(object_or_empty(previous.get("zones")).get(name))
            if zone.get("status") != "ok":
                continue
            summaries = {}
            for window in ("last_24h", "last_7d"):
                source = object_or_empty(zone.get(window))
                summaries[window] = {key: integer(source.get(key)) for key in ("requests", "threats", "uniques_sum_of_buckets")}
                summaries[window]["cache_ratio"] = number(source.get("cache_ratio"), 1)
            buckets = {}
            for key, date_key, limit in (("daily", "date", 7), ("hourly", "t", 24)):
                buckets[key] = []
                source_rows = zone.get(key) if isinstance(zone.get(key), list) else []
                for row in source_rows[-limit:]:
                    if not isinstance(row, dict):
                        continue
                    raw_date = row.get(date_key)
                    candidate = raw_date + "T00:00:00Z" if date_key == "date" and isinstance(raw_date, str) else raw_date
                    if valid_date(candidate, current) is None:
                        continue
                    buckets[key].append({date_key: raw_date, **{field: integer(row.get(field)) for field in ("requests", "cached", "threats", "uniques", "page_views")}})
            zones[name] = {"status": "ok", "fetched_at": valid_date(zone.get("fetched_at"), current) or fetched,
                           **summaries, **buckets, "window_note": "Historical windows ending at the original observation; not current traffic",
                           "note": "Unique IPs are summed per bucket, not de-duplicated across buckets"}
    return {"source": "Historical Cloudflare analytics snapshot; this collector does not query Cloudflare",
            "status": "snapshot" if zones else "unavailable", "fetched_at": fetched, "zones": zones,
            "error": None if zones else "LIVE_ANALYTICS_NOT_CONFIGURED"}


def collect_pypi(client, previous, clock):
    previous = object_or_empty(previous)
    attempted, names, live_inventory = clock(), [], True
    try:
        page, _ = client.get(PYPI_ORG_URL, as_json=False)
        names = sorted({name for name in re.findall(r'href=[\'\"]/project/([^/\'\"]+)/[\'\"]', page) if PACKAGE.fullmatch(name)})
        if not names:
            raise SourceError("PYPI_ORG_INVENTORY_UNAVAILABLE")
    except SourceError:
        live_inventory = False
        if valid_date(previous.get("fetched_at"), attempted) and isinstance(previous.get("packages"), list):
            names = sorted({item["name"] for item in previous["packages"] if isinstance(item, dict)
                            and item.get("verified_org") is True and item.get("org") == GH_ORG
                            and isinstance(item.get("name"), str) and PACKAGE.fullmatch(item["name"])})
    if not names or len(names) > 100:
        return error_block(previous, attempted, PYPI_ORG_URL, "PYPI_ORG_INVENTORY_UNAVAILABLE", packages=[], inventory_complete=False)

    def package(name):
        try:
            payload, _ = client.get("https://pypi.org/pypi/" + name + "/json")
            payload = object_or_empty(payload)
            if object_or_empty(payload.get("ownership")).get("organization") != GH_ORG:
                return None
            info = object_or_empty(payload.get("info"))
            if not isinstance(info.get("name"), str) or re.sub(r"[-_.]+", "-", info["name"].lower()) != re.sub(r"[-_.]+", "-", name.lower()):
                return None
            item = {"name": name, "url": "https://pypi.org/project/" + name + "/", "org": GH_ORG, "verified_org": True,
                    "fetched_at": stamp(clock()), "version": text_value(info.get("version")), "summary": text_value(info.get("summary"), 160),
                    "releases": len(payload["releases"]) if isinstance(payload.get("releases"), dict) else None,
                    "last_release": None, "dl_last_day": None, "dl_last_week": None, "dl_last_month": None, "daily": []}
            release_dates = [date for row in payload.get("urls", []) if isinstance(row, dict)
                             if (date := valid_date(row.get("upload_time_iso_8601"), clock()))] if isinstance(payload.get("urls"), list) else []
            item["last_release"] = max(release_dates, default=None)
            try:
                stats, _ = client.get("https://pypistats.org/api/packages/" + name + "/recent")
                stats = object_or_empty(object_or_empty(stats).get("data"))
                for target, field in (("dl_last_day", "last_day"), ("dl_last_week", "last_week"), ("dl_last_month", "last_month")):
                    item[target] = integer(stats.get(field))
                if any(item[field] is None for field in ("dl_last_day", "dl_last_week", "dl_last_month")):
                    raise SourceError("INVALID_DOWNLOAD_STATISTICS")
                item["stats_fetched_at"] = stamp(clock())
            except SourceError as error:
                item.update(stats_error=str(error), stats_fetched_at=None, dl_last_day=None, dl_last_week=None, dl_last_month=None)
            return item
        except SourceError:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(package, names))
    packages = [item for item in results if item]
    if not packages:
        return error_block(previous, attempted, PYPI_ORG_URL, "PYPI_OWNERSHIP_UNCONFIRMED", packages=[], inventory_complete=False)
    complete = live_inventory and len(packages) == len(names)
    return {"source": "Public PyPI organization page and ownership JSON; pypistats recent download counts", "fetched_at": stamp(clock()),
            "attempted_at": stamp(attempted), "status": "ok" if complete and all("stats_error" not in item for item in packages) else "partial",
            "inventory_complete": complete, "name_source": PYPI_ORG_URL if live_inventory else "Previously observed candidate names; public ownership reverified, organization inventory incomplete",
            "name_source_fetched_at": stamp(attempted) if live_inventory else valid_date(previous.get("fetched_at"), attempted),
            "packages": packages, "daily_series_status": "unavailable", "daily_series_note": "Historical series not refreshed; no cached series exported"}


def collect_flags(client, previous, clock):
    previous = object_or_empty(previous)
    attempted = clock()
    try:
        payload, _ = client.get(HEALTH_URL)
        if not isinstance(payload, dict) or not isinstance(payload.get("operational_readiness"), dict):
            raise SourceError("INVALID_READINESS_RESPONSE")
        ready = payload["operational_readiness"]
        frontier = object_or_empty(ready.get("frontier"))
        blocked = frontier.get("blocked_tiles") if isinstance(frontier.get("blocked_tiles"), list) else []
        readiness = {"source": HEALTH_URL, "status": "ok", "fetched_at": stamp(clock()),
                     "service_status": text_value(payload.get("status")), "operational_readiness": text_value(ready.get("status")),
                     "ready": ready.get("ready") if type(ready.get("ready")) is bool else None,
                     "service_blockers": list_strings(ready.get("service_blockers")), "ready_tiles": list_strings(frontier.get("ready_tiles")),
                     "blocked_tiles": [{"name": text_value(row.get("name")), "reasons": list_strings(row.get("reasons"))}
                                       for row in blocked[:100] if isinstance(row, dict)], "version": text_value(payload.get("version"))}
    except SourceError as error:
        readiness = error_block(previous.get("readiness"), attempted, HEALTH_URL, str(error))
    try:
        payload, _ = client.get(CLAIMS_URL)
        claims = object_or_empty(payload).get("claims")
        if not isinstance(claims, dict):
            raise SourceError("PUBLIC_CLAIMS_UNAVAILABLE")
        clean = {}
        for key, value in list(claims.items())[:40]:
            if text_value(key, 80) != key:
                continue
            if type(value) is bool or value is None:
                clean[key] = value
            elif isinstance(value, str) and (clean_value := text_value(value)) is not None:
                clean[key] = clean_value
        front = {"source": CLAIMS_URL, "status": "ok", "fetched_at": stamp(clock()), "claims": clean}
    except SourceError as error:
        front = error_block(previous.get("front_door_claims"), attempted, CLAIMS_URL, str(error), claims={})
    dates = [block["fetched_at"] for block in (readiness, front) if block["status"] == "ok"]
    return {"fetched_at": min(dates) if dates else valid_date(previous.get("fetched_at"), attempted),
            "definition": "Public a11oy readiness and public HF front-door claims; no runtime secrets or policy toggles inspected",
            "readiness": readiness, "front_door_claims": front, "governance": [],
            "platform_feature_flags": {"status": "unavailable", "fetched_at": valid_date(object_or_empty(previous.get("platform_feature_flags")).get("fetched_at"), attempted),
                                       "flags": [], "error": "PLATFORM_FLAGS_NOT_REVALIDATED"}}


def collect(client, previous=None, clock=utcnow):
    previous = object_or_empty(previous)
    started = clock()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {"hf": pool.submit(collect_hf, client, previous.get("hf"), clock),
                 "github": pool.submit(collect_github, client, previous.get("github"), clock),
                 "pypi": pool.submit(collect_pypi, client, previous.get("pypi"), clock),
                 "flags": pool.submit(collect_flags, client, previous.get("flags"), clock)}
        results = {name: future.result() for name, future in tasks.items()}
    return {"schema": SCHEMA, "collector": COLLECTOR, "generated_at": stamp(started), "generated_at_end": stamp(clock()),
            "collector_seconds": round(max(0, (clock() - started).total_seconds()), 1), "request_count": client.requests,
            **results, "cloudflare": historical_cloudflare(previous.get("cloudflare"), started)}


def write_atomic(path, document):
    serialized = json.dumps(document, ensure_ascii=False, indent=1, allow_nan=False) + "\n"
    if TOKEN.search(serialized):
        raise SourceError("OUTPUT_CONTAINS_CREDENTIAL_LIKE_TEXT")
    destination = Path(path)
    if destination.is_symlink():
        raise SourceError("OUTPUT_SYMLINK_REFUSED")
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, prefix=".holo-data-", suffix=".tmp", delete=False) as stream:
            pending = Path(stream.name)
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, destination)
    finally:
        if pending and pending.exists():
            pending.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=12)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--budget-seconds", type=float, default=180)
    parser.add_argument("--max-pages", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        if not (1 <= args.timeout <= 30 and 1 <= args.attempts <= 3 and 10 <= args.budget_seconds <= 300 and 1 <= args.max_pages <= 30):
            raise SourceError("INVALID_REQUEST_LIMITS")
        previous = {}
        if args.previous:
            if args.previous.stat().st_size > 8_000_000:
                raise SourceError("PREVIOUS_DOCUMENT_TOO_LARGE")
            previous = json.loads(args.previous.read_text(encoding="utf-8"))
            if not isinstance(previous, dict) or previous.get("schema") != SCHEMA:
                raise SourceError("INVALID_PREVIOUS_DOCUMENT")
        client = Client(github_token=os.environ.get("GITHUB_TOKEN"), timeout=args.timeout, attempts=args.attempts,
                        budget_seconds=args.budget_seconds, max_pages=args.max_pages)
        document = collect(client, previous)
        write_atomic(args.out, document)
        statuses = {key: document[key]["status"] for key in ("hf", "github", "pypi", "cloudflare")}
        print(json.dumps({"collector": COLLECTOR, "status": statuses, "requests": client.requests}))
        return 0 if all(document[key]["status"] == "ok" for key in ("hf", "github")) else 3
    except (SourceError, OSError, ValueError, TypeError):
        # No filenames, response bodies, exception text, or credential values.
        print(json.dumps({"collector": COLLECTOR, "error": "COLLECTION_OR_OUTPUT_REFUSED"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
