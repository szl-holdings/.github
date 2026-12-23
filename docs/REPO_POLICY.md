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

## Where the check runs, and why not as its own workflow

The first attempt shipped a new `reusable-repo-hygiene.yml` that checked out the caller and
then checked out `szl-holdings/.github` a second time to read the policy and checker. The
control-plane effect gate rejected that shape outright:

```
ACTION_EXTRA_EFFECT_UNSUPPORTED@.github/workflows/reusable-repo-hygiene.yml:43
```

That code is in `NON_REVIEWABLE_UNKNOWN_CODES`, so no digest or reviewed-unknowns list can
admit it: a second `actions/checkout` aimed at another repository is outside the reviewed
grammar. Rather than widen the grammar or move the scripts somewhere the boundary does not
look, the check now runs where the gate already allows it:

- **In this repository:** `.github/workflows/estate-operational-inventory.yml` — already
  declared, `contents: read`, one checkout. It runs the checker's own tests and then
  evaluates `.github` against `control-plane/quartet` with `--strict`.
- **Estate-wide:** `--manifest` mode, offline, over a registry built by `gh repo list`.
  No network in the checker itself.
- **In other repositories:** copy `.repo-policy.json` and `.github/scripts/repo_hygiene_check.py`
  (or ship them through `szl-repo-template`). Each repository then runs its own copy against
  its own checkout — no workflow ever reads across repositories.

The scripts are bound as dependencies of the declared workflow, which is what clears
`UNBOUND_EXECUTABLE_CHANGE`; their exact bytes and unknowns are pinned in
`.github/data/control_plane_effect_policy.json`.

Because that file is a trust root, the gate returns `REVIEW_REQUIRED` for this change
rather than `ALLOW` — the intended outcome for a policy edit, and the reason the receipt
must be read, not just the colour of the check.

### Pre-existing breakage this surfaced

Forcing a full re-analysis showed three dependency digests pinned by
`estate-governance-scorecard.yml` were already stale on `main` (`governance_scorecard.py`,
`hf_space_prober.py`, `test_hf_space_prober_runtime_honesty.py`), so that workflow was
failing the gate independently of this change. They are rebound here. Before rebinding:
the three scripts contribute no effects and their unknown codes were already in the reviewed
list, so the reviewed boundary is unchanged — but their byte-level diff was **not** reviewed
by this PR and deserves a look.

Running full analysis also exposes long-standing `CROSS_WORKFLOW_RESOURCE_CONFLICT` claims
on `http:slack:webhook` and several `huggingface:space:SZLHOLDINGS/*` resources — shared
writes declared by four different workflows. Not caused here, not fixed here.
