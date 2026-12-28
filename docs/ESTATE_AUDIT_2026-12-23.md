# SZL Estate Audit — 2026-12-23

Read-only first pass. No repos, Spaces, policies, credentials, or branches were modified.
Sources: authenticated GitHub (`gh`, connector), Hugging Face connector, Desktop Commander
283-repo scan, and six parallel audit agents; Kimi Pro drafted the health standard.

## 1. Inventory

### GitHub `szl-holdings`
- **283 repos**: 253 active, 30 archived; 33 private (search API reported 280; `gh repo list` sees 283).
- Languages: Python 224, TypeScript 13, JavaScript 7, HTML 6, none 23, Shell 2, Go 1, Lean 1, TeX 1, Jupyter 1, CSS 1.
- Open: **313 PRs** (312 non-draft), **395 issues**.
- Top issue repos: a11oy 88, szl-forge 70, .github 42, szl-gpu-bridge 34, szl-org-health 24, platform 20, szl-frontier 18, killinchu 15, szl-router 12, szl-verified-frontier 12.
- 30 archived; 12 PyPI package mirror stubs; ~49 HF Space source mirrors; 1 empty repo (`vessels`).

### Hugging Face `SZLHOLDINGS`
- **174–176 public models**, **213 datasets** (177 public / 36 private), **95 Spaces** (84 public / 11 private), **22 collections**, **14 kernels**.
- Connector cannot enumerate kernels (`hf://kernels` invalid URI); kernel claims are **NOT_RUN** until checked via the HF API/UI.
- Payload counts (175/178/84/14/15) are close but stale; use the fresh counts.

## 2. Repo health (active subset, 253)

| Check | Active repos with it | Gap |
|---|---:|---:|
| README | 252 | 1 (`vessels`, empty) |
| LICENSE | 246 | 7 |
| SECURITY | 237 | 16 |
| CI | 236 | 17 |
| Tests | 181 | 72 |
| CONTRIBUTING | 61 | 192 |
| CODEOWNERS | 71 | 182 |
| `pyproject.toml` | 130 | Python packages missing manifests |
| `package.json` | 15 | TS/JS manifests |

**Workflow census (org-wide): 3,037 workflow files across 283 repos.**

| Repo | Workflows | Tier | Note |
|---|---:|---|---|
| `a11oy` | 264 | product-service | live flagship |
| `a11oy-ghsa-hch6-g4gg-wvv2` | 232 | research/archive | **private duplicate of a11oy's workflow set** |
| `.github` | 147 | control-plane/quartet | org-level controls |
| `szl-uds-deployment` | 100 | research/archive | **archived, so these never run** |
| `szl-forge` | 78 | product-service | |
| `killinchu` | 70 | product-service | |
| `killinchu-ghsa-x4vh-8v6w-fg2m` | 67 | research/archive | **private duplicate of killinchu's** |
| `platform` | 57 | product-service | |
| `lutar-lean` | 37 | research/archive | active, not archived |
| `szl-skills-ghsa-7gvv-whrr-6q3x` | 5 | research/archive | |

The three `*-ghsa-*` repos hold **304 workflows (10% of the estate)** and mirror the workflow sets of `a11oy`, `killinchu` and `szl-skills`. An advisory fix belongs on a branch or fork, not a permanent org repo: recommend owner decision to archive all three (they are private, so archiving breaks nothing public) and, separately, to archive or thin `szl-uds-deployment`.

**Mirror exemption:** 12 PyPI stubs (`szl`, `szl-os`, `szl-re`, `szl-receipts`, `szl-receipt-dsse`, `szl-recall`, `szl-gui`, `szl-khipu-kernels`, `szl-frontier-control-plane`, `szl-lyte-enterprise`, `szlholdings`, `SZlabeler`) are README-only by design; they must be labeled `MIRROR`, not forced through tests/CI.

### Registry status

The draft registry is **100% tiered — zero `UNKNOWN` rows**: `product-service` 53, `library/package` 70, `research/archive` 86, `space-source` 53, `mirror/stub` 16, `control-plane/quartet` 5.

Every tier was then put to an independent second reviewer (Kimi Pro over the local Ollama host) against repo metadata. It agreed on **104 of 111** rows. Of the 7 disagreements, **5 were reassigned** on the reviewer's evidence (`nexus`, `szl-atelier`, `the-grid` → space-source; `szl-abstention-frontier`, `yarqa` → library/package) and **2 are recorded as disputed** (`frontier-compass`, `szl-nedo`) with both positions kept in `review_note`.

`needs_review` is therefore down from 111 to **7**: the 5 reassignments and the 2 disputes. Every row carries `tier_source`, `tier_confidence` and `review_state`, so a reader can tell a metadata-proven tier from a two-reviewer agreement from an open dispute. Separately, 17 active repos still ship zero workflows — they need CI before they can be called green.

## 3. P0 controls — real vs stale

| Item | State | Real finding | Next action |
|---|---|---|---|
| `.github#684` | OPEN | 3/4 scheduled controls red (census, live witness, scorecard); only SRE green | Fix census credential first; keep supervisor red until 4/4 |
| `.github#158` | OPEN | `ReaderSelectionError`; 8 readers not configured; org token present but rejected | Owner installs `qillqaq_app_installation` or scoped org token; unknown ≠ green |
| `.github#252` | HOLD | HF sync 401; cross-repo PAT forbidden by design | Owner chooses repo-native sync or governed public read |
| `a11oy#1714` | OPEN, FAIL | 214 code-scanning alerts, 34 high; Dependabot + secret scanning **UNAVAILABLE** | Enable scanners; triage 214; regression tests |
| `a11oy#4619` | HOLD | Manifest 139 models/86 Spaces vs live 174–176/84–95 | Regenerate from paginated HF API with revisions/SHAs |
| `a11oy#4653` | CLOSED unmerged | Real HF drift; closed as "superseded" by also-closed #4655 | Rebase new source; rerun drift gate |
| `a11oy#4588` | HOLD | 30 green but HF runtime witness + byte parity **skipped** | Rerun with HF gates enabled |
| `szl-org-health#44` | PASS (current) | Payload's "zero cycles/4.10×" is stale; now 3 healthy cycles, 0.00× | Keep as carrier; close when stable |
| `szl-org-health#41` | FAIL | killinchu 274 consecutive failures, 0 recovery attempts | Bounded owner restart; explain no action path |
| `platform#1176` | FAIL | Security Gate, vitest, Grype HIGH/CRITICAL, readiness-security red | Fix controls on main; rerun all 4 |
| `platform#1175` | NOT_RUN | No promotion receipt artifact | Implement receipt generator |
| `szl-forge#906/#910` | FAIL | Visibility gate red; many UNDECLARED PUBLIC datasets; #910 also dirty | Do not merge; per-asset contracts (#921) |
| `szl-gpu-bridge#424` | HOLD | 12/12 green but `HF_ORG_TOKEN` 401; **draft=false, clean** | Repair token; do not merge diagnostic workaround |
| `anatomy#168` | HOLD | 12/12 green but `HF_TOKEN` 401; **draft=false, clean** | Repair token; keep fail-closed |
| `szl-router#219` | HOLD | No failing check; needs protected review | Owner approval |
| `dojo-living-anatomy#4` | NOT_RUN | 0 check runs; no read-only mutation-rejection test | Add CI + 405 tests before merge |
| `szl-receipts-chain#12` | FAIL | `source-parity` + `verify-source` red: Dockerfile mismatch vs pinned rev `dc55010b` | Governed mirror reconciliation; CSS/JS fix is not the failure |
| `szl-frontier#420` | FAIL | `witness`, `verify`, `native-browser` red; root cause is #416 lockfile (`lru-cache@11.6.4`), not es-toolkit | Land #416, rebase, rerun |
| `szl-frontier#416` | PASS (as issue) | Accurate root cause; blocks #412/#420 | Regenerate lockfile; no `npm ci` bypass |

**Do not merge:** #12, dojo#4, #906, #910, platform#1176, a11oy#4588, #424, anatomy#168, frontier#420.

## 4. Quartet / verified frontier

- #65 merged `87c13b2a`; #413 merged `6c5744cc`; #66 open `f439f172` based on `feat/quartet-hf-binding`; #72 open `048d0a36` based on `feat/quartet-foundation`; #73 draft `f3f81152`.
- **#66 and #72 are mis-based**: their content is not on protected `main`; both are clean only against stale bases. Retarget #66 → `main`, then #72 → `main`.
- **Protection is nominal**: required checks/reviews null, `enforce_admins=false`; #65/#413 merged with 0 reviews.
- `docs/replay-runbook.md` exists only on branch heads, 404 on `main`; no schemas on `main`.
- Canonicalization risk: `quartet_receipts/canonical.py` bakes in CPython-specific `json.dumps`; Rust/Lean parity cannot match without a pinned profile. Legacy `szl-receipt/v1` has no signature field; quartet dialect requires one → cross-dialect chaining unverifiable.
- **HOLD:** signing, clean-machine replay, Rust/Lean receipt parity, PROV-DM, GPU canary. #70 key registry is owner-only.

## 5. Frontend / Spaces faults

- **WINK** (`wink-observatory`): P0 — live "Readiness HTTP 503", producer state stale since 2026-12-20, witness 0, `scientific_ready:false`.
- **a11oy**: P0 — `/.well-known/szl-source.json` has `hf_revision:null`, `alignment_state:UNKNOWN`, `attestation_state:UNSIGNED_STRUCTURAL`; `/api/a11oy/healthz` says `NOT_READY`; `/health`/`/ready` 404.
- **counsel/terra/sentra/finance**: only `PROCESS_ALIVE`; `/api/health` 404; JS-gated primary targets; slugs/brands mismatch (PRISM/CHAPAQ/PURIQ); 631-byte LICENSE vs Apache-2.0 card claim.
- **killinchu**: card title "Andean Drone Intelligence" vs served "Governed Counter-UAS & Maritime C2"; identity HOLD.
- **yarqa-argo-receipts**: reachable, but card lacks `source_repo`/tags; readiness HOLD.
- **Duplicates:** `yarqa`/`yarqa-argo-receipts`, `immune`/`immune-lattice`, `counsel`/`counsel-assurance`, `terra`/`terra-assurance`.
- Live Spaces: 95 (84 public / 11 private); 75 docker, 9 gradio, 11 static. All inspected Spaces run **cpu-basic** — no GPU-backed Space.

## 6. HF models / datasets / kernels

- Models: 8 merged safetensors (7 also LoRA), 12 GGUF-only, 5 adapter-only, 1 adapter+GGUF, 4 non-model artifacts; no true README-only in 30 sampled.
- **43 `salad-*` near-duplicates**, several self-labelled historical/superseded. `receiptagent-v2` ships a `salvaged-merge/` 3.4 GB folder repeated in `-v2-merged`/`-GGUF`.
- **9 sampled public assets have zero GitHub source** (A11OY-MINI, chaski-5050, chaski-r2, willay-r1, Khipu-1.5B-abstain, Forge-1.5B-ReceiptAgent, etc.).
- **Adapter/weights conflation:** 7 repos labelled `adapter` ship 3+ GB merged weights.
- **License drift:** 2 GGUF repos `other` vs apache-2.0 parents; `wave-logs` no license; `salad-*` inherit NVIDIA Open Model License — attribution/commercial terms unverified.
- **12 GGUF repos lack base-model/quant/eval provenance**; only SZL-Khipu-1.5B-GGUF declares all three.
- Kernels: 14 claimed; `szl-block-kv` is CPU torch gather, GPU Triton/speedup **not established**; connector cannot read kernels.
- Datasets: cards present in sample; schema/splits/configs UNKNOWN; `frontier-54-runs` / `killinchu-osint-corpus` are evidence corpora, not training sets.
- Collections: 22, overlapping titles; membership EACCES → UNKNOWN.

## 7. Consolidation map (candidate; owner decides)

**Canonical anchors:** a11oy, platform, szl-frontier, szl-verified-frontier, szl-forge, szl-gpu-bridge, szl-router, szl-serve, szl-org-health, killinchu, anatomy, szl-khipu, vertical-services, .github.

**Mirror/stub (exempt):** 12 PyPI stubs + ~49 HF Space source mirrors.

**Archived (30):** leave archived; add successor pointers only.

**Verified dispositions (metadata-checked, not name-guessed):**

| Pair | Reality | Disposition |
|---|---|---|
| `retrieval-bench` / `szl-retrieval-bench` | both active, 9 vs 10 workflows, same lanes (BM25, RRF, nDCG) | **merge** — pick one, redirect the other |
| `platform` / `szl-platform` | both active monorepos (TS 57 wf / Python 8 wf) | **owner decides canonical**; the split is the single biggest estate ambiguity |
| `counsel` | its own description says "Superseded duplicate of ayllu; was mislabeled ARCHIVED" | **archive** (decision), pointer to `ayllu` |
| `yarqa-argo-receipts` | active 1-workflow research prototype | **archive or fold** into `yarqa` as evidence |
| `a11oy-ghsa-hch6-g4gg-wvv2`, `killinchu-ghsa-x4vh-8v6w-fg2m`, `szl-skills-ghsa-7gvv-whrr-6q3x` | private advisory copies, 304 workflows | **archive** — advisories belong on branches |
| `szl-uds-deployment` | archived yet carries 100 workflows | **leave archived**, prune workflows |
| `ouroboros` | archived, but its successor pointer says `platform` | **fix pointer** → `szl-ouroboros` |
| `cosmos` | archived, pointer says `anatomy` | **fix pointer** → `szl-cosmos` |
| `immune-lattice`, `terra-assurance`, `living-anatomy`, `frontier-showcase`, `szl-cookbook`, `developers` | already archived with valid pointers | no action |
| `counsel-assurance`, `terra`, `ayllu-hf-space`, `khipu-hologram` | HF Space backing repos, distinct from the source repos | keep, keep `space-source` label |
| `szl-os` vs `szl-substrate` | `szl-os` is a PyPI mirror stub; `szl-substrate` is the installable package | keep both, label `szl-os` MIRROR |

Two merges and eight archives are the entire dedup surface at repo level; the rest of the sprawl is HF-side (`salad-*`, 43) and workflow files, not repositories.

## 8. Execution waves

- **W0 (org/template):** publish Repo Health Standard v1; add `.repo-policy.json` schema + `repo-hygiene` reusable workflow; classify all 253 active repos; fix `#158`, `#252`, `#424/#168` credentials; make branch protection real.
- **W1 (quartet/control):** retarget #66/#72; land #12 mirror reconciliation; #416 lockfile; #420; enable required checks + 1 review + enforce admins; land runbook/schema on `main`.
- **W2 (product):** a11oy 214 alerts; WINK readiness; a11oy source binding + `/health`/`/ready`; platform#1176; szl-forge visibility; killinchu identity/restart; vertical health aliases.
- **W3 (HF):** model cards (base/quant/source/license), 43 salad dedup, 9 source-less assets, 12 GGUF provenance, kernels inventory, Space source map.
- **W4 (long tail):** tiers are classified — confirm the 111 `needs_review` rows; add CI to the 17 active repos with zero workflows; mirrors exempt; archive only by owner decision; add template files via additive PRs.

## 9. Owner-only decisions

1. Org credential install/replacement (`#158`, `#252`, HF tokens `#424/#168`).
2. Visibility contracts for datasets (`#921`, `#906/#910`).
3. Branch protection required checks + reviewer policy for quartet/control repos.
4. Archive/merge approvals for duplicate clusters.
5. License changes on HF assets (Apache-2.0 vs other/NVIDIA).
6. Any paid GPU or cloud launch (per CTO payload: no paid launch without approval).

## 10. Leader register (adapt, don't copy)

- Reliability: Google SRE SLOs; OpenSFS/Scorecard.
- ML: Google Rules of ML; OpenAI eval guidance; continuous regression.
- Supply chain: in-toto, SLSA v1.2, Sigstore/cosign, Syft/Grype/Trivy.
- Provenance: W3C PROV-DM/Constraints.
- Materials/science: MatterGen, GNoME (property-guided + independent validation).
- Backend: FastAPI + Pydantic v2, Postgres, OpenTelemetry, OpenAPI, pytest, Ruff/mypy, uv.
- Frontend: Next.js/React, TypeScript strict, TanStack Query, Playwright, Storybook, WCAG 2.2, Lighthouse CI.
- HF: model/dataset cards, `huggingface_hub`, `kernels` library, Space CI, Gradio/Streamlit/Docker.
- Repo hygiene: OpenSSF Scorecard, Renovate/Dependabot, pre-commit, Conventional Commits, Release Please.

## 11. Open items / next

- Registry is fully tiered; next gate is owner confirmation of the 111 medium-confidence rows.
- Workflow consolidation target: 3,037 files, of which 304 sit in three private `*-ghsa-*` duplicates and 100 in an archived repo.
- Analytics funnel (docs → demo → receipt verification → trial → paid) is not built; HF download counts are not demand.
- No signed evidence packet yet; no clean-machine replay; no independent verifier.
- This report is an audit, not a green claim. Every PASS above is evidence-scoped; every HOLD/FAIL is explicit.
