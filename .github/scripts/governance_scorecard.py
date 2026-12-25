#!/usr/bin/env python3
"""Governed GitHub organization security scorecard.

Measures organization, repository, branch-protection and Actions supply-chain
controls for a public GitHub org and emits a fail-closed scorecard.

Doctrine labels are mandatory on every finding:
  MEASURED     - the control was read directly from the GitHub API this run.
  REPORTED     - the value came from policy/config in-repo, not from the API.
  UNKNOWN      - the control was not probed this run.
  UNAVAILABLE  - probe attempted but the credential/plan cannot see it.

Only MEASURED failures can turn the run red, so a missing admin:org scope
degrades to UNAVAILABLE instead of manufacturing a green board.

stdlib only. No third-party imports.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
UA = "szl-governance-scorecard/1.0"
SHA_PIN = re.compile(r"^[0-9a-f]{40}$")
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*['\"]?([^'\"\s#]+)", re.MULTILINE)
LOCAL_USE = re.compile(r"^\./|^docker://")

MEASURED, REPORTED, UNKNOWN, UNAVAILABLE = "MEASURED", "REPORTED", "UNKNOWN", "UNAVAILABLE"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Api:
    def __init__(self, token: str) -> None:
        self.token = token
        self.calls = 0

    def get(self, path: str, params: dict | None = None):
        url = path if path.startswith("http") else API + path
        if params:
            url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": UA,
            "Authorization": f"Bearer {self.token}",
        })
        for attempt in range(3):
            try:
                self.calls += 1
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8") or "null"), resp.status
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 429) and attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                return None, exc.code
            except urllib.error.URLError:
                if attempt < 2:
                    time.sleep(3)
                    continue
                return None, 0
        return None, 0

    def paged(self, path: str, per_page: int = 100, cap: int = 500):
        out, page = [], 1
        while len(out) < cap:
            body, status = self.get(path, {"per_page": per_page, "page": page})
            if status != 200 or not body:
                break
            out.extend(body)
            if len(body) < per_page:
                break
            page += 1
        return out


def space_runtime_detail(summary: dict) -> str:
    """Separate unavailable runtime evidence from a confirmed non-RUNNING stage.

    This is only presentation: the pre-existing public_not_running fail-closed
    gate is deliberately unchanged.
    """
    unproven = summary.get("public_not_running", 0)
    unknown = summary.get("public_runtime_unknown")
    unavailable = summary.get("public_runtime_unavailable", 0)
    stopped = summary.get("public_confirmed_not_running")
    if unknown is None or stopped is None or not isinstance(unavailable, int):
        return f"{unproven} public Spaces not confirmed RUNNING (stage breakdown unavailable)"
    return (f"{unproven} public Spaces not confirmed RUNNING "
            f"({unknown} UNKNOWN, {unavailable} UNAVAILABLE, {stopped} confirmed non-RUNNING)")


HF_CHECKS = (
    ("hf.public_spaces_running", 3),
    ("hf.governance_stamp_present", 2),
    ("hf.license_declared", 2),
)


def exact_count(value) -> bool:
    return type(value) is int and value >= 0


def hf_asset_evidence_error(report: dict, summary: dict, coverage: dict,
                            kinds: tuple[str, ...], cards_complete: bool) -> str:
    """Reconcile claimed counters with retained rows before awarding measured scores."""
    assets = report.get("assets")
    if not isinstance(assets, list) or any(not isinstance(row, dict) for row in assets):
        return "HF asset evidence is absent or malformed"
    by_kind = {kind: [row for row in assets if row.get("kind") == kind] for kind in kinds}
    if sum(map(len, by_kind.values())) != len(assets):
        return "HF asset evidence contains an unsupported or missing kind"
    for kind in kinds:
        rows = by_kind[kind]
        if any(not exact_count(value) for value in
               (coverage[kind]["listing_rows"], summary.get(f"{kind}_total"))):
            return f"HF {kind} inventory counters are not nonnegative integers"
        identifiers = [row.get("repo_id") for row in rows]
        expected = coverage[kind]["listing_rows"]
        if (expected != len(rows) or summary.get(f"{kind}_total") != len(rows)
                or len(set(identifiers)) != len(identifiers)
                or any(not isinstance(repo_id, str) or not repo_id for repo_id in identifiers)):
            return f"HF {kind} inventory counters do not reconcile with retained assets"
        if any(not isinstance(row.get("private"), bool) for row in rows):
            return f"HF {kind} visibility evidence is malformed"
        if any(row.get("license") is not None
               and (not isinstance(row.get("license"), str) or not row["license"].strip())
               for row in rows):
            return f"HF {kind} license evidence is malformed"
        if cards_complete:
            unreadable = sum(row.get("card_label") != "MEASURED" for row in rows)
            if (any(row.get("card_label") not in {"MEASURED", "UNKNOWN", "UNAVAILABLE"}
                    or not isinstance(row.get("has_stamp"), bool)
                    or not isinstance(row.get("has_backlink"), bool) for row in rows)
                    or summary.get(f"{kind}_card_unreadable") != unreadable
                    or summary.get(f"{kind}_missing_stamp") != sum(
                        row["card_label"] == "MEASURED" and not row["has_stamp"] for row in rows)
                    or summary.get(f"{kind}_missing_backlink") != sum(
                        row["card_label"] == "MEASURED" and not row["has_backlink"] for row in rows)
                    or summary.get(f"{kind}_missing_license") != sum(
                        not row["private"] and not row.get("license") for row in rows)
                    or summary.get(f"{kind}_private_license_unavailable") != sum(
                        row["private"] and not row.get("license") for row in rows)
                    or summary.get(f"{kind}_license_from_card") != sum(
                        row.get("license_source") == "card_front_matter" for row in rows)):
                return f"HF {kind} card counters do not reconcile with retained assets"

    public_spaces = [row for row in by_kind["spaces"] if not row["private"]]
    runtime_expectations = {
        "public_not_running": sum(not row.get("running") for row in public_spaces),
        "public_runtime_unknown": sum(row.get("stage") == "UNKNOWN" for row in public_spaces),
        "public_runtime_unavailable": sum(row.get("stage") == "UNAVAILABLE" for row in public_spaces),
        "public_confirmed_not_running": sum(
            row.get("stage") not in {"RUNNING", "UNKNOWN", "UNAVAILABLE"} for row in public_spaces),
    }
    if (any(not isinstance(row.get("running"), bool)
            or row["running"] != (row.get("stage") == "RUNNING")
            or row.get("public_and_running") is not row["running"] for row in public_spaces)
            or any(summary.get(key) != expected for key, expected in runtime_expectations.items())
            or summary.get("public_runtime_unproven") != (
                runtime_expectations["public_runtime_unknown"]
                + runtime_expectations["public_runtime_unavailable"])):
        return "HF Space runtime counters do not reconcile with retained assets"
    if cards_complete:
        for aggregate in ("missing_stamp", "missing_backlink", "missing_license",
                          "private_license_unavailable", "license_from_card"):
            if summary.get(aggregate) != sum(
                    summary[f"{kind}_{aggregate}"] for kind in kinds):
                return f"HF aggregate {aggregate} does not reconcile with per-kind counters"
    return ""


def audit_hf_report(board: Board, report, load_error: str = "",
                    expected_hf_org: str = "SZLHOLDINGS") -> bool:
    """Score only a complete, well-formed, nonempty HF organization read."""
    if not isinstance(report, dict) or not isinstance(report.get("summary"), dict):
        for check, weight in HF_CHECKS:
            board.add(check, "huggingface", None, UNKNOWN,
                      load_error or "HF probe report absent or malformed", weight,
                      "Run the current hf_space_prober.py and retain its read coverage.")
        return False
    org = report.get("hf_org")
    assets = report.get("assets")
    if (report.get("schema") != "szl.governance.hf_probe/v1"
            or not isinstance(expected_hf_org, str) or not expected_hf_org
            or not isinstance(org, str) or not org
            or org.casefold() != expected_hf_org.casefold()
            or not isinstance(assets, list)
            or any(not isinstance(row, dict)
                   or not isinstance(row.get("repo_id"), str)
                   or row["repo_id"].partition("/")[0].casefold() != org.casefold()
                   for row in assets)):
        for check, weight in HF_CHECKS:
            board.add(check, "huggingface", None, UNAVAILABLE,
                      "HF report organization or asset owner does not match", 2,
                      "Regenerate evidence for one explicitly bound organization.")
        return False
    summary = report["summary"]
    coverage = summary.get("read_coverage")
    complete = summary.get("listing_complete") is True and isinstance(coverage, dict)
    kinds = ("spaces", "models", "datasets")
    auth = summary.get("authentication")
    inventory = summary.get("organization_inventory")
    complete = complete and isinstance(auth, dict) and auth.get("verified") is True
    complete = (complete and isinstance(inventory, dict)
                and inventory.get("verified") is True
                and inventory.get("totals_reconciled") is True
                and isinstance(inventory.get("expected_totals"), dict)
                and isinstance(inventory.get("observed_totals"), dict)
                and all(exact_count(inventory["expected_totals"].get(kind))
                        and exact_count(inventory["observed_totals"].get(kind))
                        for kind in kinds)
                and all(inventory["expected_totals"].get(kind) ==
                        inventory["observed_totals"].get(kind) ==
                        coverage.get(kind, {}).get("listing_rows")
                        for kind in kinds))
    complete = complete and all(
        isinstance(coverage.get(kind), dict)
        and coverage[kind].get("listing_complete") is True
        and exact_count(coverage[kind].get("listing_rows"))
        and coverage[kind]["listing_rows"] > 0
        for kind in kinds)
    if not complete:
        detail = load_error or "HF inventory incomplete: " + json.dumps(
            coverage if isinstance(coverage, dict) else summary.get("listing_status"),
            sort_keys=True)
        for check, weight in HF_CHECKS:
            board.add(check, "huggingface", None, UNAVAILABLE, detail[:500], weight,
                      "Repair authentication, HTTP errors, pagination and empty inventory reads.")
        return False

    card_kinds = (f"{kind}_card_unreadable" for kind in kinds)
    card_counts = [summary.get(key) for key in card_kinds]
    cards_complete = summary.get("cards_checked") is True and all(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in card_counts)
    required = (("public_not_running", "missing_stamp", "missing_backlink", "missing_license")
                if cards_complete else ("public_not_running",))
    if any(not isinstance(summary.get(key), int) or isinstance(summary.get(key), bool)
           or summary[key] < 0 for key in required):
        for check, weight in HF_CHECKS:
            board.add(check, "huggingface", None, UNAVAILABLE,
                      "HF summary is missing valid nonnegative control counts", weight,
                      "Regenerate the report with the current probe schema.")
        return False

    evidence_error = hf_asset_evidence_error(report, summary, coverage, kinds, cards_complete)
    if evidence_error:
        for check, weight in HF_CHECKS:
            board.add(check, "huggingface", None, UNAVAILABLE, evidence_error, weight,
                      "Regenerate a complete report with internally consistent asset evidence.")
        if not cards_complete:
            board.add("hf.card_read_coverage", "huggingface", None, UNAVAILABLE,
                      evidence_error, 2, "Restore complete card and asset coverage before scoring.")
        return False

    board.add("hf.public_spaces_running", "huggingface",
              summary["public_not_running"] == 0, MEASURED,
              space_runtime_detail(summary), 3,
              "Independently read back UNKNOWN Space runtimes; repair confirmed non-RUNNING Spaces.")
    if not cards_complete:
        for check, weight in HF_CHECKS[1:]:
            board.add(check, "huggingface", None, UNAVAILABLE,
                      "Card checks were skipped or per-kind card coverage is malformed", weight,
                      "Run without --skip-cards and retain per-kind card coverage.")
        board.add("hf.card_read_coverage", "huggingface", None, UNAVAILABLE,
                  "Card checks were skipped or per-kind card coverage is malformed", 2,
                  "Run without --skip-cards and retain per-kind card coverage.")
        return False

    unreadable = sum(card_counts)
    board.add("hf.card_read_coverage", "huggingface", unreadable == 0, MEASURED,
              f"{unreadable} asset cards were not read successfully", 2,
              "Restore card reads; skipped, missing and malformed cards cannot pass.")
    if unreadable:
        for check, weight in HF_CHECKS[1:]:
            board.add(check, "huggingface", None, UNAVAILABLE,
                      f"{unreadable} cards were not read; zero legacy counters are not proof", weight,
                      "Restore complete card reads before scoring stamp/license controls.")
        return False
    board.add("hf.governance_stamp_present", "huggingface",
              summary["missing_stamp"] == 0 and summary["missing_backlink"] == 0, MEASURED,
              f"{summary['missing_stamp']} assets missing a governance stamp; "
              f"{summary['missing_backlink']} missing a literal repository backlink", 2,
              "Stamp every asset with a literal model-ID backlink.")
    board.add("hf.license_declared", "huggingface",
              summary["missing_license"] == 0, MEASURED,
              f"{summary['missing_license']} public assets without a declared license", 2,
              "Declare a license in public card metadata.")
    return True


class Board:
    def __init__(self) -> None:
        self.findings: list[dict] = []

    def add(self, check: str, area: str, ok, label: str, detail: str, weight: int = 1,
            remediation: str = "") -> None:
        if label in (UNKNOWN, UNAVAILABLE):
            state = label
        else:
            state = "PASS" if ok else "FAIL"
        self.findings.append({
            "check": check, "area": area, "state": state, "label": label,
            "detail": detail, "weight": weight, "remediation": remediation,
        })

    def drift(self) -> list[dict]:
        return [f for f in self.findings if f["state"] == "FAIL" and f["label"] == MEASURED]

    def unresolved(self) -> list[dict]:
        return [f for f in self.findings if f["label"] in (UNKNOWN, UNAVAILABLE)]

    def score(self) -> dict:
        scored = [f for f in self.findings if f["label"] in (MEASURED, REPORTED)]
        earned = sum(f["weight"] for f in scored if f["state"] == "PASS")
        total = sum(f["weight"] for f in scored)
        return {
            "earned": earned,
            "possible": total,
            "percent": round(100.0 * earned / total, 1) if total else 0.0,
            "measured_checks": len(scored),
            "unresolved_checks": len(self.unresolved()),
        }


def audit_org(api: Api, org: str, board: Board) -> None:
    body, status = api.get(f"/orgs/{org}")
    if status != 200 or not isinstance(body, dict):
        board.add("org.profile", "identity", None, UNAVAILABLE,
                  f"GET /orgs/{org} returned HTTP {status}", 3,
                  "Grant the workflow credential read:org / admin:org.")
        return

    def flag(key, check, weight, want=True, remediation=""):
        if key not in body or body.get(key) is None:
            board.add(check, "identity", None, UNAVAILABLE,
                      f"{key} absent from org payload (scope or plan)", weight, remediation)
        else:
            val = body[key]
            board.add(check, "identity", val is want, MEASURED, f"{key}={val}", weight, remediation)

    flag("two_factor_requirement_enabled", "org.2fa_required", 3, True,
         "Settings > Authentication security > Require two-factor authentication.")
    flag("members_can_create_public_repositories", "org.public_repo_creation_restricted", 2, False,
         "Restrict public repository creation to owners.")
    flag("web_commit_signoff_required", "org.web_commit_signoff", 1, True,
         "Enable web commit signoff org-wide.")
    flag("secret_scanning_push_protection_enabled_for_new_repositories",
         "org.push_protection_default", 3, True,
         "Enable secret scanning push protection for new repositories.")
    flag("advanced_security_enabled_for_new_repositories", "org.ghas_default", 1, True,
         "Enable GitHub Advanced Security defaults where licensed.")

    perm = body.get("default_repository_permission")
    if perm is None:
        board.add("org.base_permission_none", "identity", None, UNAVAILABLE,
                  "default_repository_permission not visible", 3,
                  "Requires admin:org to read; set base permission to 'none'.")
    else:
        board.add("org.base_permission_none", "identity", perm == "none", MEASURED,
                  f"default_repository_permission={perm}", 3,
                  "Set base permissions to 'No permission'; grant access via teams.")

    aperm, status = api.get(f"/orgs/{org}/actions/permissions")
    if status != 200 or not isinstance(aperm, dict):
        board.add("actions.allowed_actions_policy", "actions", None, UNAVAILABLE,
                  f"GET /orgs/{org}/actions/permissions returned HTTP {status}", 2,
                  "Needs admin:org; set allowed actions to selected/local+verified.")
    else:
        allowed = aperm.get("allowed_actions")
        board.add("actions.allowed_actions_policy", "actions", allowed in ("selected", "local_only"),
                  MEASURED, f"allowed_actions={allowed}", 2,
                  "Restrict to selected actions rather than 'all'.")

    wperm, status = api.get(f"/orgs/{org}/actions/permissions/workflow")
    if status != 200 or not isinstance(wperm, dict):
        board.add("actions.default_token_readonly", "actions", None, UNAVAILABLE,
                  f"GET workflow permissions returned HTTP {status}", 3,
                  "Needs admin:org; set default GITHUB_TOKEN to read-only.")
    else:
        default = wperm.get("default_workflow_permissions")
        approve = wperm.get("can_approve_pull_request_reviews")
        board.add("actions.default_token_readonly", "actions", default == "read", MEASURED,
                  f"default_workflow_permissions={default}", 3,
                  "Set default GITHUB_TOKEN permissions to read-only.")
        board.add("actions.token_cannot_approve_prs", "actions", approve is False, MEASURED,
                  f"can_approve_pull_request_reviews={approve}", 1,
                  "Disallow GITHUB_TOKEN approving pull requests.")


def ref_pattern_covers(pattern: str, branch: str) -> bool:
    """Return True when one ruleset ref pattern applies to ``branch``."""
    candidate = "refs/heads/" + branch
    text = str(pattern).strip()
    if not text:
        return False
    if text in ("~ALL", "~DEFAULT_BRANCH"):
        return True
    expression = re.escape(text).replace(r"\*", ".*")
    return re.fullmatch(expression, candidate) is not None


def ruleset_covers_branch(conditions, branch: str) -> bool:
    """Return True only when a ruleset's ref conditions include the given branch.

    A ruleset scoped to another branch (``release/*``, a feature branch, or a tag)
    must never be read as protection for the default branch. Absent ref conditions
    mean the ruleset is unconstrained, which is how the API reports an all-refs
    ruleset.
    """
    ref = (conditions or {}).get("ref_name") if isinstance(conditions, dict) else None
    if not isinstance(ref, dict):
        return True
    include = [value for value in (ref.get("include") or []) if isinstance(value, str)]
    exclude = [value for value in (ref.get("exclude") or []) if isinstance(value, str)]
    if not include:
        return True
    if not any(ref_pattern_covers(value, branch) for value in include):
        return False
    return not any(ref_pattern_covers(value, branch) for value in exclude)


def active_ruleset_rules(api: Api, org: str, repo: str, branch: str) -> tuple[set[str], bool]:
    """Collect rule types enforced by *active* branch rulesets covering ``branch``.

    Repositories on plans without legacy branch protection (private repositories on
    Free) return 404 from the protection endpoint and are governed entirely by
    rulesets. Repositories that *do* expose legacy protection can also carry
    rulesets, so reading protection alone silently reports enforced controls as
    missing. Only rulesets whose ref conditions cover the audited branch count, so
    a ruleset pinned to another branch cannot launder drift into a pass. The second
    element is False when any ruleset could not be read, which keeps the caller
    honest instead of guessing.
    """
    listed, status = api.get(f"/repos/{org}/{repo}/rulesets")
    if status != 200 or not isinstance(listed, list):
        return set(), status == 200
    rules: set[str] = set()
    read_ok = True
    for entry in listed:
        if not isinstance(entry, dict) or entry.get("target") not in (None, "branch"):
            continue
        detail, dstatus = api.get(f"/repos/{org}/{repo}/rulesets/{entry.get('id')}")
        if dstatus != 200 or not isinstance(detail, dict):
            read_ok = False
            continue
        if detail.get("enforcement") != "active":
            continue
        if not ruleset_covers_branch(detail.get("conditions"), branch):
            continue
        for rule in detail.get("rules") or []:
            if isinstance(rule, dict) and rule.get("type"):
                rules.add(rule["type"])
    return rules, read_ok


def audit_repos(api: Api, org: str, board: Board, repo_cap: int, pin_cap: int) -> dict:
    repos = api.paged(f"/orgs/{org}/repos", cap=repo_cap)
    if not repos:
        board.add("repo.inventory", "repos", None, UNAVAILABLE,
                  "repository listing returned no rows", 3, "Check credential repo scope.")
        return {"repos": 0}

    live = [r for r in repos if not r.get("archived")]
    public = [r for r in live if not r.get("private")]

    no_license = [r["name"] for r in public if not r.get("license")]
    board.add("repo.public_license_present", "repos", not no_license, MEASURED,
              f"{len(public) - len(no_license)}/{len(public)} public repos carry a license"
              + (f"; missing: {', '.join(sorted(no_license)[:12])}" if no_license else ""),
              2, "Add a LICENSE file to every public repository.")

    no_desc = [r["name"] for r in public if not (r.get("description") or "").strip()]
    board.add("repo.public_description_present", "repos", not no_desc, MEASURED,
              f"{len(no_desc)} public repos have no description"
              + (f": {', '.join(sorted(no_desc)[:12])}" if no_desc else ""),
              1, "Describe every public repo; empty repos read as abandoned.")

    forky = [r["name"] for r in live if r.get("allow_forking") is False]
    board.add("repo.forking_policy_recorded", "repos", True, REPORTED,
              f"{len(live)} active repos; {len(forky)} with forking disabled", 1,
              "Forking posture is a deliberate choice, recorded not enforced.")

    ordered = sorted(live, key=lambda r: r.get("pushed_at") or "", reverse=True)
    prot_sample = ordered[:min(len(ordered), pin_cap)]

    unsigned, weak_checks, forcepush, unreadable = [], [], [], []
    for r in prot_sample:
        branch = r.get("default_branch") or "main"
        prot, status = api.get(f"/repos/{org}/{r['name']}/branches/{branch}/protection")
        if status not in (200, 404):
            unreadable.append(f"{r['name']} (HTTP {status})")
            continue
        has_legacy = status == 200 and isinstance(prot, dict)
        rule_types, ruleset_ok = active_ruleset_rules(api, org, r["name"], branch)
        if not has_legacy and not ruleset_ok:
            unreadable.append(f"{r['name']} (protection HTTP {status}, rulesets unreadable)")
            continue
        signed = bool(has_legacy and (prot.get("required_signatures") or {}).get("enabled"))
        signed = signed or "required_signatures" in rule_types
        rsc = (prot.get("required_status_checks") or {}) if has_legacy else {}
        has_checks = bool(rsc.get("contexts") or rsc.get("checks"))
        has_checks = has_checks or "required_status_checks" in rule_types
        blocks_force = not (has_legacy and (prot.get("allow_force_pushes") or {}).get("enabled"))
        if not signed:
            unsigned.append(r["name"])
        if not has_checks:
            weak_checks.append(f"{r['name']}#{branch}")
        if not blocks_force:
            forcepush.append(r["name"])

    board.add("branch.signed_commits_required", "branch", not unsigned, MEASURED,
              f"{len(unsigned)} sampled repos lack required signatures"
              + (f": {', '.join(unsigned[:12])}" if unsigned else ""),
              3, "Require signed commits on the default branch.")
    board.add("branch.required_checks_present", "branch", not weak_checks, MEASURED,
              f"{len(weak_checks)} sampled default branches have no required checks or ruleset"
              + (f": {', '.join(weak_checks[:12])}" if weak_checks else ""),
              3, "Require at least one green CI check before merge.")
    board.add("branch.force_push_blocked", "branch", not forcepush, MEASURED,
              f"{len(forcepush)} sampled repos allow force pushes to the default branch"
              + (f": {', '.join(forcepush[:12])}" if forcepush else ""),
              3, "Block force pushes and default-branch deletion.")
    if unreadable:
        board.add("branch.protection_readable", "branch", None, UNAVAILABLE,
                  f"protection unreadable on {len(unreadable)} repos: {', '.join(unreadable[:10])}",
                  1, "Credential needs repo admin to read protection.")

    unpinned, scanned_files, scanned_repos = [], 0, 0
    for r in prot_sample:
        listing, status = api.get(f"/repos/{org}/{r['name']}/contents/.github/workflows")
        if status != 200 or not isinstance(listing, list):
            continue
        scanned_repos += 1
        for entry in listing:
            if entry.get("type") != "file" or not entry["name"].endswith((".yml", ".yaml")):
                continue
            blob, bstatus = api.get(entry["url"])
            if bstatus != 200 or not isinstance(blob, dict):
                continue
            try:
                text = base64.b64decode(blob.get("content") or "").decode("utf-8", "replace")
            except Exception:
                continue
            scanned_files += 1
            for ref in USES.findall(text):
                if LOCAL_USE.match(ref):
                    continue
                pin = ref.rsplit("@", 1)[-1] if "@" in ref else ""
                if not SHA_PIN.match(pin):
                    unpinned.append(f"{r['name']}/{entry['name']}: {ref}")

    if scanned_repos == 0:
        board.add("actions.sha_pinned_uses", "actions", None, UNAVAILABLE,
                  "no workflow directories were readable", 4,
                  "Credential cannot read workflow files.")
    else:
        board.add("actions.sha_pinned_uses", "actions", not unpinned, MEASURED,
                  f"{len(unpinned)} unpinned uses: refs across {scanned_files} workflow files in "
                  f"{scanned_repos} repos"
                  + (f"; first: {'; '.join(unpinned[:15])}" if unpinned else ""),
                  4, "Pin every third-party action to a full 40-character commit SHA.")

    return {
        "repos_total": len(repos), "repos_active": len(live), "repos_public": len(public),
        "sampled": len(prot_sample), "workflow_files_scanned": scanned_files,
        "unpinned_refs": unpinned[:200],
    }


def render(board: Board, org: str, stats: dict, hf_report: dict | None) -> str:
    score = board.score()
    lines = [
        f"# SZL estate governance scorecard",
        "",
        f"- generated_at: `{utc_now()}`",
        f"- github_org: `{org}`",
        f"- score: **{score['earned']}/{score['possible']} ({score['percent']}%)** "
        f"across {score['measured_checks']} scored checks",
        f"- unresolved (UNKNOWN/UNAVAILABLE): **{score['unresolved_checks']}**",
        f"- measured drift: **{len(board.drift())}**",
        "",
        "## Findings",
        "",
        "| check | area | state | label | detail |",
        "| --- | --- | --- | --- | --- |",
    ]
    for f in board.findings:
        detail = f["detail"].replace("|", "\\|")[:300]
        lines.append(f"| `{f['check']}` | {f['area']} | {f['state']} | {f['label']} | {detail} |")

    lines += ["", "## Inventory", ""]
    for k, v in stats.items():
        if k == "unpinned_refs":
            continue
        lines.append(f"- {k}: {v}")

    if hf_report:
        s = hf_report.get("summary", {})
        lines += ["", "## Hugging Face estate", ""]
        for k in sorted(s):
            lines.append(f"- {k}: {s[k]}")

    drift = board.drift()
    if drift:
        lines += ["", "## Measured drift (fail-closed)", ""]
        for f in drift:
            lines.append(f"- `{f['check']}` \u2014 {f['detail']}")
            if f["remediation"]:
                lines.append(f"  remediation: {f['remediation']}")
    unresolved = board.unresolved()
    if unresolved:
        lines += ["", "## Unresolved controls (not scored, not green)", ""]
        for f in unresolved:
            lines.append(f"- `{f['check']}` [{f['label']}] \u2014 {f['detail']}")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default=os.environ.get("GH_ORG", "szl-holdings"))
    ap.add_argument("--hf-org", default=os.environ.get("HF_ORG", "SZLHOLDINGS"))
    ap.add_argument("--out-json", default="reports/governance/github-scorecard.json")
    ap.add_argument("--out-md", default="reports/governance/scorecard.md")
    ap.add_argument("--hf-report", default="reports/governance/hf-spaces.json")
    ap.add_argument("--repo-cap", type=int, default=300)
    ap.add_argument("--deep-sample", type=int, default=40)
    ap.add_argument("--strict-unknown", action="store_true",
                    help="treat UNKNOWN/UNAVAILABLE controls as drift")
    ap.add_argument("--dry-run", action="store_true", help="never exit non-zero")
    args = ap.parse_args()

    token = (os.environ.get("SCORECARD_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        print("FATAL: no token in SCORECARD_TOKEN or GITHUB_TOKEN", file=sys.stderr)
        return 2

    api = Api(token)
    board = Board()
    audit_org(api, args.org, board)
    stats = audit_repos(api, args.org, board, args.repo_cap, args.deep_sample)

    hf_report = None
    hf_error = "HF probe report absent this run"
    if os.path.exists(args.hf_report):
        try:
            with open(args.hf_report, encoding="utf-8") as fh:
                hf_report = json.load(fh)
            hf_error = ""
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            hf_error = f"HF probe report unreadable: {type(exc).__name__}"
    audit_hf_report(board, hf_report, hf_error, args.hf_org)

    score = board.score()
    payload = {
        "schema": "szl.governance.scorecard/v1",
        "generated_at": utc_now(),
        "github_org": args.org,
        "api_calls": api.calls,
        "score": score,
        "inventory": stats,
        "findings": board.findings,
        "drift": board.drift(),
        "unresolved": board.unresolved(),
        "receipt_state": "UNSIGNED_HONEST",
    }
    for path, blob in ((args.out_json, json.dumps(payload, indent=2, sort_keys=True) + "\n"),
                       (args.out_md, render(board, args.org, stats, hf_report))):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(blob)

    print(f"score {score['earned']}/{score['possible']} ({score['percent']}%) "
          f"drift={len(board.drift())} unresolved={len(board.unresolved())}")
    if args.dry_run:
        return 0
    if board.drift():
        return 1
    if args.strict_unknown and board.unresolved():
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
