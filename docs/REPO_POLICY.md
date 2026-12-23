# Repo policy — required artefacts per tier

`.repo-policy.json` at the root of this repository is the single source of truth for
what a repository in `szl-holdings` must contain. It is data, not prose: the checker
reads it, so a policy change is one reviewed diff, not 283 hand edits.

## Tiers

| Tier | Required artefacts | Extra gates |
|---|---|---|
| `product-service` | README, LICENSE, SECURITY, CONTRIBUTING, CODEOWNERS | tests, CI |
| `control-plane/quartet` | README, LICENSE, SECURITY, CONTRIBUTING, CODEOWNERS | tests, CI |
| `library/package` | README, LICENSE, SECURITY | tests, CI |
| `space-source` | README | CI |
| `research/archive` | README | — |
| `mirror/stub` | none (exempt) | — |

Archived repositories are always `SKIP`, never `FAIL`. A tier missing from the policy
fails closed. Anything the checker cannot prove from a checkout or manifest is reported
under `unevaluated` rather than assumed present.

## Adopting it in a repository

```yaml
jobs:
  hygiene:
    uses: szl-holdings/.github/.github/workflows/reusable-repo-hygiene.yml@main
    with:
      tier: library/package
      strict: true
```

Nothing is enforced until a repository calls the workflow and, separately, a ruleset
marks the check as required. Publishing the workflow changes no repository by itself.

## Running it locally

```bash
python3 scripts/repo_hygiene_check.py --policy .repo-policy.json \
  --self . --repo "$(basename "$PWD")" --tier product-service --strict
python3 scripts/test_repo_hygiene_check.py
```

Estate-wide, against a manifest of `gh repo list` metadata:

```bash
python3 scripts/repo_hygiene_check.py --policy .repo-policy.json \
  --manifest registry.json --out report.json --strict
```

## Reading a result

| Status | Meaning |
|---|---|
| `PASS` | every required artefact for the tier is present |
| `WARN` | the row's tier is disputed or was reassigned and needs owner confirmation; missing artefacts are still listed |
| `FAIL` | a required artefact is absent, or the tier is unknown/unlisted |
| `SKIP` | archived or exempt tier — deliberately not evaluated |

`WARN` never fails a run, but it is not a pass either: it means the classification, not
the repository, is the open question.

## First estate-wide result (2026-12-23)

283 repositories: **169 PASS, 61 FAIL, 46 SKIP, 7 WARN**. The 61 failures are
concentrated in three artefacts — CONTRIBUTING.md (40), CODEOWNERS (32), tests (12) —
and include `.github` itself, which has no CODEOWNERS despite being the control plane
this workflow ships from.

## Known limits

- The checker reads a checkout or a metadata manifest; it does not verify that a present
  file has content, that CI is green, or that CODEOWNERS names live accounts.
- `require_manifest` (a `pyproject.toml`/`package.json`) is reported as `unevaluated`
  because the manifest cannot prove which packaging file a language needs.
- Tier assignment itself is a judgement: see `docs/audits/repo-registry-2026-12-23.draft.json`
  in the estate audit for per-repo provenance, confidence and dispute notes.

## Why this is not a reusable workflow today

The first version of this change shipped `reusable-repo-hygiene.yml`, which checks out the
caller and then checks out `szl-holdings/.github` a second time to read the policy and the
checker. The control-plane effect gate rejects that shape:

```
ACTION_EXTRA_EFFECT_UNSUPPORTED@.github/workflows/reusable-repo-hygiene.yml:43
reason_codes: ["UNKNOWN_EFFECT", "UNREVIEWABLE_EFFECT_BOUNDARY"]
```

`ACTION_EXTRA_EFFECT_UNSUPPORTED` is in `NON_REVIEWABLE_UNKNOWN_CODES`, so no reviewed
digest or unknown list can admit it: a second `actions/checkout` pointed at another
repository is outside the reviewed grammar. The rest of the declaration binds cleanly —
`source_sha256` matches, credentials are empty, the two script dependencies are covered
(`UNBOUND_EXECUTABLE_CHANGE` cleared), and the observed effects are two read-only
`github.contents.checkout` calls.

Two honest ways forward, both owner decisions:

1. **Vendor the checker.** Ship `.repo-policy.json`, `scripts/repo_hygiene_check.py` and a
   caller workflow through `szl-repo-template`, so each repository owns its copy and no
   workflow reads across repositories. No grammar change, no new central grant.
2. **Extend the reviewed grammar.** Teach `control_plane_effect_gate.py` that a read-only
   checkout of `szl-holdings/.github` is a distinct, admissible sink with its own resource
   key. That is a change to the trust root and needs an explicit review of its own.

Until one is chosen, this policy and checker are correct and tested but not wired into CI.
Wiring them by weakening the gate, or by relocating the scripts outside the executable
prefixes, would be exactly the fake green the audit exists to prevent.
