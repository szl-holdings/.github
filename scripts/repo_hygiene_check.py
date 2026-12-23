"""Validate a repository estate manifest against a JSON hygiene policy."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

FILE_FLAGS = {
    "README.md": "readme", "LICENSE": "license", "SECURITY.md": "security",
    "CONTRIBUTING.md": "contributing", "CODEOWNERS": "codeowners",
    "tests": "tests", "ci": "ci",
}
REQUIRE_FLAGS = {
    "require_tests": "tests", "require_ci": "ci",
    "require_codeowners": "codeowners", "require_contributing": "contributing",
}


def load_json(path: str) -> Any:
    with Path(path).open(encoding="utf-8") as handle:
        return json.load(handle)


def evaluate(repo: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    name, tier = str(repo.get("repo", "")), str(repo.get("tier", ""))
    row: dict[str, Any] = {"repo": name, "tier": tier, "status": "PASS",
                           "reason": "ok", "evidence": []}
    if repo.get("archived") is True:
        row.update(status="SKIP", reason="archived")
        return row
    if tier == "UNKNOWN":
        row.update(status="FAIL", reason="unclassified tier")
        return row
    if tier in policy.get("exempt_tiers", []):
        row.update(status="SKIP", reason="exempt tier")
        return row
    tiers = policy.get("tiers", {})
    if tier not in tiers:
        row.update(status="FAIL", reason="tier not in policy")
        return row
    spec = tiers[tier]
    missing: set[str] = set()
    unevaluated: list[str] = []
    for artefact in spec.get("required_files", []):
        flag = FILE_FLAGS.get(artefact)
        if flag is None:
            unevaluated.append(artefact)
        elif repo.get(flag) is not True:
            missing.add(artefact)
    for requirement, enabled in spec.items():
        if requirement == "required_files" or enabled is not True:
            continue
        if requirement == "require_manifest":
            if "manifest" in repo:
                if repo.get("manifest") is not True:
                    missing.add("manifest")
            else:
                unevaluated.append(requirement)
        elif requirement in REQUIRE_FLAGS:
            if repo.get(REQUIRE_FLAGS[requirement]) is not True:
                missing.add(requirement.removeprefix("require_"))
        else:
            unevaluated.append(requirement)
    row["evidence"] = sorted(missing)
    if unevaluated:
        row["unevaluated"] = sorted(unevaluated)
    if repo.get("needs_review") is True:
        row.update(status="WARN", reason="tier needs owner review")
    elif missing:
        row.update(status="FAIL", reason="missing required artefacts")
    return row


FILE_PROBES = {
    "README.md": ("README.md", "README.rst", "README.txt", "readme.md"),
    "LICENSE": ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"),
    "SECURITY.md": ("SECURITY.md", "SECURITY.rst", ".github/SECURITY.md"),
    "CONTRIBUTING.md": ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md"),
    "CODEOWNERS": (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"),
}


def probe_checkout(root: Path) -> dict[str, bool]:
    """Report which policy artefacts physically exist in a checkout."""
    flags: dict[str, bool] = {}
    for artefact, candidates in FILE_PROBES.items():
        flags[artefact] = any((root / candidate).is_file() for candidate in candidates)
    flags["tests"] = any((root / candidate).is_dir() for candidate in ("tests", "test"))
    workflows = root / ".github" / "workflows"
    flags["ci"] = workflows.is_dir() and any(
        path.suffix in {".yml", ".yaml"} for path in workflows.iterdir()
    )
    return flags


def evaluate_checkout(root: Path, repo: str, tier: str,
                      policy: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one checkout, using the same rules as the manifest path."""
    flags = probe_checkout(root)
    synthetic = {"repo": repo, "tier": tier, "archived": False,
                 "needs_review": False}
    for artefact, present in flags.items():
        key = FILE_FLAGS.get(artefact)
        if key:
            synthetic[key] = present
    row = evaluate(synthetic, policy)
    if row["status"] != "SKIP" and not row.get("unevaluated"):
        row.pop("unevaluated", None)
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest")
    source.add_argument("--self", dest="checkout")
    parser.add_argument("--tier")
    parser.add_argument("--repo", default="")
    parser.add_argument("--out")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    policy = load_json(args.policy)
    if args.checkout:
        if not args.tier:
            parser.error("--self requires --tier")
        rows = [evaluate_checkout(Path(args.checkout), args.repo or Path(args.checkout).name,
                                  args.tier, policy)]
    else:
        manifest = load_json(args.manifest)
        rows = sorted((evaluate(repo, policy) for repo in manifest),
                      key=lambda row: row["repo"])
    summary = {status: sum(row["status"] == status.upper() for row in rows)
               for status in ("pass", "warn", "fail", "skip")}
    summary["total"] = len(rows)
    report = {"schema": "szl.repo-hygiene-report/v1",
              "policy_schema": policy.get("schema", ""), "rows": rows,
              "summary": summary}
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, sort_keys=True)
                                  + "\n", encoding="utf-8")
    if not args.quiet:
        for row in rows:
            if row["status"] != "PASS":
                detail = ", ".join(row["evidence"])
                suffix = f": {detail}" if detail else ""
                print(f'{row["status"]} {row["repo"]} ({row["tier"]}): '
                      f'{row["reason"]}{suffix}')
        print(f'pass={summary["pass"]} warn={summary["warn"]} '
              f'fail={summary["fail"]} skip={summary["skip"]} '
              f'total={summary["total"]}')
    return 1 if args.strict and summary["fail"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

