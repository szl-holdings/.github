#!/usr/bin/env python3
"""Generate profile/SOURCE_MAP.md from the committed public registry snapshot.

Inputs  (committed, public rows only; private artifacts never enter this repo):
  profile/registry/public_repos.csv       repo,archived,license,last_push,lang,role
  profile/registry/public_membership.json dated public visibility evidence
  profile/registry/hf_public_counts.json  unauthenticated Hub counts, dated
  profile/SOURCE_MAP_COMMENTARY.md        the earlier hand-written map, kept verbatim and dated

Output: profile/SOURCE_MAP.md   (deterministic; stdlib only)

Usage:  python3 scripts/gen_source_map.py          write the file
        python3 scripts/gen_source_map.py --check  exit 1 if the file is out of date
"""
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REG = ROOT / "profile" / "registry" / "public_repos.csv"
MEMBERSHIP = ROOT / "profile" / "registry" / "public_membership.json"
HF = ROOT / "profile" / "registry" / "hf_public_counts.json"
COMMENTARY = ROOT / "profile" / "SOURCE_MAP_COMMENTARY.md"
OUT = ROOT / "profile" / "SOURCE_MAP.md"

ROLE_ORDER = [
    ("product_surface", "Product surfaces and front ends"),
    ("engine", "Engines, libraries and runtimes"),
    ("spec", "Specifications and doctrine"),
    ("research", "Research and evaluation"),
    ("ops", "Operations, security and governance"),
    ("data", "Data"),
    ("docs", "Documentation"),
    ("collateral", "Collateral"),
    ("unclassified", "Not yet classified"),
    ("archive", "Archived or superseded"),
]
ROLE_NOTE = (
    "Roles are maintained in the registry snapshot. "
    "They are a navigation aid, not a quality or readiness claim."
)


def public_membership():
    """Validate a dated API observation, not a claim of perpetual visibility."""
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate membership key")
            result[key] = value
        return result

    try:
        snapshot = json.loads(MEMBERSHIP.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
        if (snapshot["schema"] != "szl.public-repository-membership/v1"
                or snapshot["source"] != "https://api.github.com/orgs/szl-holdings/repos"
                or not isinstance(snapshot["repositories"], list)
                or not snapshot["repositories"]):
            raise ValueError("invalid membership envelope")
        observed = datetime.fromisoformat(snapshot["observed_at"])
        if observed.tzinfo is None or observed > datetime.now(timezone.utc):
            raise ValueError("membership timestamp must be an observed instant")
        names = set()
        identities = set()
        for item in snapshot["repositories"]:
            name = item["name"]
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                    or name in {".", ".."} or item["visibility"] != "public"
                    or item["private"] is not False
                    or type(item["id"]) is not int or item["id"] <= 0
                    or name.lower() in names or item["id"] in identities):
                raise ValueError("invalid public member")
            names.add(name.lower())
            identities.add(item["id"])
        return names, observed.isoformat()
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Do not echo rejected names, URLs or provider payloads to public CI.
        raise SystemExit("Public membership evidence is missing or invalid") from error


def public_rows():
    names, observed = public_membership()
    with REG.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != ["repo", "archived", "license", "last_push", "lang", "role"]:
            raise SystemExit("Public registry columns are invalid")
        rows = list(reader)
    if not rows:
        raise SystemExit("Public registry is empty")
    seen = set()
    for row in rows:
        name = row["repo"]
        if (not isinstance(name, str) or name.lower() not in names
                or name.lower() in seen or row["archived"] not in {"yes", "no"}
                or None in row or any(value is None for value in row.values())):
            raise SystemExit("Public registry contains an unverified or malformed row")
        seen.add(name.lower())
    return rows, observed


def cell(value):
    """Escape table delimiters and explicit Markdown or HTML markup."""
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("|", "&#124;").replace("[", "&#91;").replace("]", "&#93;")
            .replace("\r", " ").replace("\n", " "))


def render():
    rows, observed = public_rows()
    members, _ = public_membership()
    commentary = COMMENTARY.read_text(encoding="utf-8").rstrip("\n")
    targets = re.findall(r"https?://(?:www\.)?github\.com/szl-holdings/([^\s)<>#?]+)", commentary, re.I)
    if any(target.split("/", 1)[0].lower() not in members for target in targets):
        raise SystemExit("Historical commentary contains an unverified repository link")
    hf = json.loads(HF.read_text(encoding="utf-8"))
    by_role = defaultdict(list)
    for r in rows:
        role = "archive" if r["archived"] == "yes" else r["role"]
        by_role[role].append(r)
    known = {k for k, _ in ROLE_ORDER}
    unknown = sorted(set(by_role) - known)
    if unknown:
        raise SystemExit("Public registry contains an unknown role")
    for r in rows:
        r["lang"] = r["lang"] if r["lang"] not in ("", "-") else "n/a"
        r["license"] = r["license"] if r["license"] not in ("", "-") else "NOASSERTION"
    langs = Counter(r["lang"] for r in rows)
    lines = [
        "# SZL source map",
        "",
        "<!-- GENERATED by scripts/gen_source_map.py from profile/registry/. Do not edit by hand. -->",
        "",
        "> Generated from the public registry snapshot; edit the registry or the generator, not this file.",
        "> Registry evidence is not availability, readiness, or quality.",
        "",
        "## Snapshot",
        "",
        "- GitHub [szl-holdings](https://github.com/szl-holdings) registry subset: %d public repositories (%d active, %d archived)"
        % (len(rows), sum(1 for r in rows if r["archived"] != "yes"), sum(1 for r in rows if r["archived"] == "yes")),
        "- Registry membership rechecked against public repository metadata at %s; this is not a complete current org census." % observed,
        "- Hugging Face [SZLHOLDINGS](https://huggingface.co/SZLHOLDINGS), public only, observed %s: %d models, %d datasets, %d Spaces"
        % (hf["as_of_utc"][:10], hf["public"]["models"], hf["public"]["datasets"], hf["public"]["spaces"]),
        "- Primary languages: " + ", ".join("%s %d" % (cell(name), count) for name, count in langs.most_common(6)),
        "- Generated repository rows require explicit public-membership evidence; visibility may change after observation.",
        "",
        ROLE_NOTE,
    ]
    for key, title in ROLE_ORDER:
        group = sorted(by_role.get(key, []), key=lambda r: r["repo"].lower())
        if not group:
            continue
        lines += ["", "## %s (%d)" % (title, len(group)), "", "| Repository | Language | License | Last push |", "| --- | --- | --- | --- |"]
        for r in group:
            lines.append(
                "| [%s](https://github.com/szl-holdings/%s) | %s | %s | %s |"
                % (r["repo"], r["repo"], cell(r["lang"]), cell(r["license"]), cell(r["last_push"]))
            )
    lines += [
        "",
        "## Commentary (hand-written, dated 2026-11-17)",
        "",
        "The text below is the earlier hand-written map, kept verbatim for its prose. Its counts and links are dated",
        "observations and are superseded by the generated sections above wherever they differ.",
        "",
        "<details><summary>Show the 2026-11-17 commentary</summary>",
        "",
        commentary,
        "",
        "</details>",
        "",
    ]
    return "\n".join(lines)


def main(argv):
    text = render()
    if "--check" in argv:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print("SOURCE_MAP.md is out of date; run: python3 scripts/gen_source_map.py")
            return 1
        print("SOURCE_MAP.md matches the registry")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT), len(text), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
