# SZL Repo Health Standard v1

**Scope:** GitHub org `szl-holdings` — 253 active repos, 30 archived.  
**Baseline:** README 252/253, LICENSE 246, SECURITY 237, CI 236, tests 181, CONTRIBUTING 61, CODEOWNERS 71. Manifests: `pyproject.toml` 130, `package.json` 15, Docker 69.  
**Principles:** additive PRs only, no history rewrites, archive only by owner decision, fail closed on policy ambiguity.

## 1. Tiers

| Tier | Definition | Examples |
|---|---|---|
| `product-service` | Deployed/user-facing app or service | `platform`, `a11oy`, `szl-forge` |
| `library/package` | Versioned importable/installable package | `szl-router`, `szl-gpu-bridge` |
| `control-plane/quartet` | Org governance, health, routing, frontier tooling | `.github`, `szl-org-health`, `szl-frontier`, `szl-verified-frontier` |
| `mirror/stub` | PyPI mirror stub or HF Space source mirror; `MIRROR` label | packaging/mirror repos |
| `research/archive` | Experiments, spikes, frozen work; archived repos stay archived | long-tail research |

Every active repo declares exactly one tier and a GitHub-handle owner in `.repo-policy.json`. Missing/invalid policy = **fail**.

## 2. Required files and checks

Legend: **R** required, **C** conditional (only if code/manifest exists), **–** not gated.

| Requirement | product-service | library/package | control-plane/quartet | mirror/stub | research/archive |
|---|---|---|---|---|---|
| README.md (purpose, owner, run/use) | R | R | R | R (source URL + `MIRROR`) | R (status: research/frozen) |
| LICENSE | R | R | R | R | R |
| SECURITY.md | R | R | R | – | – |
| CONTRIBUTING.md | R | R | R | – | – |
| CODEOWNERS (owner team/user) | R | R | R | – | – |
| Issue + PR templates | R | R | R | – | – |
| Dependency manifest + committed lockfile | R | R | R | C (stub manifest only) | C |
| Tests (`tests/` or equivalent, non-empty) | R | R | R | – | – |
| CI workflow | R | R | R | – | – |
| `.repo-policy.json` | R | R | R | R | R |

**Required status checks (branch protection on default branch, PR-gated):**

- All tiers except `mirror/stub`: `repo-hygiene` (this standard’s validator).
- `product-service`: `ci/test`, `ci/lint`, `ci/build`, `ci/security-scan` (dependency + secret scan).
- `library/package`: `ci/test`, `ci/lint`, `ci/build` (sdist/wheel or bundle), `ci/security-scan`.
- `control-plane/quartet`: `ci/test`, `ci/lint`, `ci/policy-validate` (org config/policy syntax).
- `mirror/stub`: **no required checks**; labeled `MIRROR`, excluded from all gates and coverage denominators.
- `research/archive`: `repo-hygiene` only while active; none once archived.

Checks must be blocking, required before merge, and enforced on default branch; admins not exempt after W2.

## 3. Fail-closed hygiene check

A single reusable workflow (owned by `.github`) runs `repo-hygiene` on every PR and nightly on default branches:

1. Read `.repo-policy.json`: `{"tier": "...", "owner": "...", "mirror": false}`.
2. **Fail** if file missing, JSON invalid, tier unknown, owner empty/not an org member or team, or `mirror: true` without tier `mirror/stub`.
3. Resolve tier requirements; verify each required file exists, is non-empty, and CODEOWNERS covers `*` with the declared owner.
4. Verify manifest+lockfile pairs (`pyproject.toml`+lock, `package.json`+lock); fail on manifest without lockfile for gated tiers.
5. Verify required check names are present in branch protection via API; fail on missing, non-blocking, or renamed checks.
6. `MIRROR` repos: skip tests/CI/check gates entirely; any test/CI requirement targeting them is a validator error.
7. Network/API errors, permission errors, or timeouts = **fail**, never pass. Output a machine-readable report (JSON artifact) listing each violation.

## 4. Rollout (additive PRs only)

- **W0 — org template (`.github`)**: publish this standard, file/template scaffolding, reusable `repo-hygiene` workflow, policy schema, tier registry classifying all 253 active repos. Close the 7 LICENSE and 16 SECURITY gaps via generated PRs.
- **W1 — quartet/control-plane**: `.github`, `szl-org-health`, `szl-frontier`, `szl-verified-frontier`, `szl-router`, `szl-mesh` (add missing tests). Enable checks; dogfood validator.
- **W2 — product repos**: `a11oy`, `szl-forge`, `platform`, `killinchu`, `szl-gpu-bridge`, `szl-brand`, remaining product/library repos. Add CONTRIBUTING/CODEOWNERS, lockfiles, branch protection.
- **W3 — long tail**: classify remainder; research repos get minimal policy+README+LICENSE; mirrors labeled `MIRROR` and excluded; owners may propose archival (owner decision only).

Each wave merges only after its repos pass `repo-hygiene`; waves may overlap but gates activate in order.

## 5. Acceptance criteria

1. 253/253 active repos have a valid `.repo-policy.json` with tier + owner; 0 validator “unknown tier” failures.
2. 100% of gated (non-mirror, non-archived) repos pass `repo-hygiene` on default branch; nightly run green org-wide.
3. README and LICENSE coverage = 253/253 active repos (from 252 and 246).
4. SECURITY.md, CONTRIBUTING.md, CODEOWNERS, and issue/PR templates present in 100% of product-service, library/package, and control-plane repos (from 237/61/71 baseline files).
5. 100% of gated repos with a dependency manifest have a committed lockfile.
6. Required status checks are blocking on the default branch of 100% of W1+W2 repos, verified by API, including `platform` and all quartet repos.
7. Test coverage: every gated repo has non-empty tests and a passing `ci/test`; org test presence rises from 181 to ≥ the full gated count; `szl-mesh` tests added in W1.
8. 100% of PyPI mirror stubs and HF Space source mirrors carry `MIRROR`, are excluded from gates/denominators, and generate zero test/CI violations.
9. Zero history rewrites and zero archival without recorded owner approval; all changes land as additive PRs (audit log confirms).
10. Open-issue triage SLA for W1+W2 repos: every issue older than 30 days has an owner response; starting with `a11oy` (88), `szl-forge` (70), `.github` (42), measured weekly by `szl-org-health`.