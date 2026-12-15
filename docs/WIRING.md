# SZL estate wiring map: GitHub, Hugging Face, Cloudflare, PyPI

Generated Dec 14, 2026 by DC IN (claim L2281) from a read-only census (L2274). Source data: `CENSUS.csv` in the census run. **Point-in-time snapshot, not a live status page.** Private repositories are omitted from this table on purpose. The repo map below is a 97-row public subset of the 231-repository census. The other 134 public repositories are not represented in this rendered table; consult the full census in the estate ops records before treating absence as an orphan.

How to read it: *HF*, *Cloudflare* and *PyPI* name the matching public resource; *sync / deploy / publish wf* says whether the repo has a workflow that appears to do that job (found by content search of `.github/workflows`, so a "yes" can be an audit rather than a true sync). *Main CI* is the state of checks on the default-branch head: "green (Dependabot only red)" means only the Dependabot Updates check fails.

## Totals (97 mapped public repos; full census: 231)

| Link | Matched resource | With workflow | Both |
|---|---|---|---|
| Hugging Face (SZLHOLDINGS) | 39 | 27 | 13 |
| Cloudflare (Worker / Pages) | 8 | 5 | 4 |
| PyPI (package exists / publish workflow) | 70 | 61 | 61 |

## Repo map

| Repo | Hugging Face | HF sync wf | Cloudflare | CF deploy wf | PyPI | Publish wf | Main CI |
|---|---|---|---|---|---|---|---|
| a11oy | space:SZLHOLDINGS/a11oy; dataset:SZLHOLDINGS/a11oy-verifiable-corpus * | yes | worker:szl-a11oy-governed-inference-a2bbe97e2b1e6719; worker:szl-a11oy-product-edge-v4-2dde88b4595bd0e1; worker:szl-alert-relay; worker:szl-email-sender; worker:szl-receipt-gateway; worker:szl-revenue-tracker | yes | amaru (not on PyPI) | no | red |
| a11oy-factory | space:SZLHOLDINGS/a11oy-factory | yes | - | no | a11oy-factory@0.6.0 | yes | green |
| amaru | space:SZLHOLDINGS/amaru | no | - | no | - | no | green |
| anatomy | space:SZLHOLDINGS/anatomy | yes | - | no | szl-anatomy (not on PyPI) | no | green |
| ayllu | space:SZLHOLDINGS/ayllu | yes | - | no | ayllu (not on PyPI) | no | green |
| counsel | space:SZLHOLDINGS/counsel | yes | - | no | - | no | green |
| counsel-assurance | space:SZLHOLDINGS/counsel-assurance | no | - | no | - | no | green |
| curation-atlas | - | no | worker:curation-atlas | no | - | no | green |
| evidence-studio | - | no | - | no | evidence-studio (not on PyPI) | yes | green |
| finance | space:SZLHOLDINGS/finance | no | - | no | - | no | green |
| frontier-console | space:SZLHOLDINGS/frontier-console | no | - | no | - | no | green |
| frontier-showcase (archived) | space:SZLHOLDINGS/frontier-showcase | no | - | no | - | no | no-ci |
| governed-receipt-spec | dataset:SZLHOLDINGS/energy-attested-runs * | no | - | no | governed-receipt-verifier@0.1.4 | yes | red |
| hatun-mcp | - | no | - | no | hatun-mcp@1.0.7 | yes | green |
| khipu-consensus | - | no | - | no | khipu-consensus@0.1.0 | yes | green |
| khipu-hologram | space:SZLHOLDINGS/khipu-hologram | no | - | no | - | no | green |
| khipu-playground | space:SZLHOLDINGS/khipu-playground | no | - | no | - | no | green |
| khipu-proof-loom | space:SZLHOLDINGS/khipu-proof-loom | no | - | no | - | no | green |
| khipu-sda-core | - | no | - | no | khipu-sda-core@0.1.2 | yes | green |
| khipu-x1 | - | no | - | no | khipu-x1@0.1.3 | yes | green |
| khipu-yachay | space:SZLHOLDINGS/khipu-yachay | no | - | no | - | no | green |
| killinchu | space:SZLHOLDINGS/killinchu; dataset:SZLHOLDINGS/killinchu-osint-corpus * | yes | - | no | killinchu (not on PyPI) | no | green |
| living-anatomy | space:SZLHOLDINGS/living-anatomy | no | - | no | - | no | green |
| lyte | space:SZLHOLDINGS/lyte | no | - | no | - | no | green |
| lyte-services | - | no | - | no | szl-lyte-enterprise@4.0.2 | yes | green |
| nexus | space:SZLHOLDINGS/nexus | no | - | no | nexus-dynamics (not on PyPI) | no | green |
| prove-it | space:SZLHOLDINGS/prove-it | no | - | no | - | no | green |
| puriq-markets | space:SZLHOLDINGS/puriq-markets | no | - | no | - | no | green |
| puzzle-frontier | - | no | worker:puzzle-frontier; worker:puzzle-frontier-api | no | puzzle-frontier (not on PyPI) | yes | green |
| quant-curve | - | no | - | no | quant-curve@0.1.0 | yes | green |
| rosie | space:SZLHOLDINGS/rosie | no | - | no | - | no | green |
| sentra | space:SZLHOLDINGS/sentra | no | - | no | - | no | green |
| szl-abstention-frontier | - | no | - | no | szl-abstention-frontier@0.1.2 | yes | green |
| szl-atelier | space:SZLHOLDINGS/szl-atelier | yes | - | no | szl-atelier@0.1.0 | yes | green |
| szl-block-kv | - | yes | - | no | szl-block-kv@0.1.0 | no | green |
| szl-blocked | - | yes | - | no | szl-blocked (not on PyPI) | yes | green |
| szl-brand-campaign (archived) | space:SZLHOLDINGS/szl-brand-campaign | no | - | no | - | no | no-ci |
| szl-calibration | - | no | - | no | szl-calibration@0.1.3 | yes | green |
| szl-ci-witness | - | no | - | no | szl-ci-witness@0.1.3 | yes | green |
| szl-cosmos-holo | - | no | worker:szl-cosmos-holo | no | - | no | green |
| szl-cram | - | no | worker:szl-cram-solver | yes | szl-cram@0.1.0 | yes | green |
| szl-cram-demo | space:SZLHOLDINGS/szl-cram-demo | no | - | no | - | no | green |
| szl-crosscheck | - | no | - | no | szl-crosscheck@0.4.1 | yes | green |
| szl-drift | - | no | - | no | szl-drift@0.1.0 | yes | red |
| szl-eclipse | - | no | - | no | szl-eclipse@0.2.3 | yes | green |
| szl-energy-attest | - | no | - | no | szl-energy-attest@0.3.4 | yes | green |
| szl-energy-mcp | - | no | - | no | szl-energy-mcp@0.1.0 | yes | green |
| szl-engine-bench | - | no | - | no | szl-engine-bench@0.3.5 | yes | green |
| szl-evidence-core | - | no | - | no | szl-evidence-core@0.2.2 | yes | green |
| szl-evidence-litellm | - | no | - | no | szl-evidence-litellm-monorepo (not on PyPI) | yes | green |
| szl-evidence-mandate | - | no | - | no | szl-evidence-mandate@0.1.3 | yes | green |
| szl-forge | - | yes | - | no | szl-forge-inference (not on PyPI) | yes | green |
| szl-formulas | - | yes | - | no | szl-formulas@0.1.5 | yes | red |
| szl-frontier | space:SZLHOLDINGS/szl-frontier | yes | - | no | szl-frontier-control-plane@0.6.3 | yes | green |
| szl-frontier-deck | space:SZLHOLDINGS/szl-frontier-deck | no | - | no | - | no | green |
| szl-gov | - | no | - | no | szl-gov@0.1.0 | yes | red |
| szl-guardrail-receipt | - | no | - | no | szl-guardrail-receipt@0.1.4 | yes | green (Dependabot only red) |
| szl-inference-gateway | - | no | - | no | szl-inference-gateway@0.1.0 | yes | green |
| szl-invariants | - | yes | - | no | szl-invariants@0.1.5 | yes | green (Dependabot only red) |
| szl-kernel-attest | - | no | - | no | szl-kernel-attest@0.1.0 | yes | green |
| szl-kernels | - | yes | - | no | szl-kernels@0.2.0 | yes | green (Dependabot only red) |
| szl-khipu | space:SZLHOLDINGS/szl-khipu; model:SZLHOLDINGS/SZL-Khipu-1.5B-GGUF * | yes | - | no | szl-khipu@0.2.4 | yes | green |
| szl-lake | dataset:SZLHOLDINGS/szl-lake | yes | - | no | szl-lake (not on PyPI) | yes | green |
| szl-ledger | - | no | - | no | szl-ledger@0.1.0 | no | green |
| szl-marketing | space:SZLHOLDINGS/szl-marketing | no | - | no | - | no | green |
| szl-marketing-1-1 (archived) | space:SZLHOLDINGS/szl-marketing-1-1 | no | - | no | - | no | no-ci |
| szl-mesh | - | no | worker:szl-mesh | no | - | no | green |
| szl-muhu-frontier | space:SZLHOLDINGS/szl-muhu-frontier | no | - | no | szl-muhu-evidence (not on PyPI) | yes | green |
| szl-nemo | - | no | - | no | szl-nemo@0.5.1 | yes | green |
| szl-org-health | - | yes | - | no | szl-org-health (not on PyPI) | yes | red |
| szl-ouroboros | - | yes | - | no | szl-ouroboros@0.1.0 | yes | green |
| szl-pin | - | no | - | no | szl-pin@0.1.3 | yes | green |
| szl-portal | - | no | worker:szl-portal-inventory; pages:szl-portal (git-linked; szl-portal.pages.dev; last deploy 2026-12-14) | yes | szlholdings@0.1.0 | yes | green |
| szl-provctl | - | yes | - | no | szl-provctl@0.1.3 | yes | green (Dependabot only red) |
| szl-provenance-pitch | space:SZLHOLDINGS/szl-provenance-pitch | no | - | no | - | no | green |
| szl-quant-bench | - | no | - | no | szl-quant-bench@0.2.3 | yes | green |
| szl-real-estate | - | no | - | no | szl-re@0.1.0 | yes | red |
| szl-receipt | - | yes | - | no | szl-receipt-dsse@0.3.7 | yes | green |
| szl-receipt-attn | - | yes | - | no | szl-receipt-attn (not on PyPI) | yes | green |
| szl-retrieval-bench | - | no | - | yes | szl-retrieval-bench@0.3.3 | yes | green |
| szl-router | - | yes | - | no | szl-router@1.2.1 | yes | green |
| szl-second-brain | - | no | - | no | szl-second-brain@1.5.0 | yes | green |
| szl-seismic-review | - | yes | - | no | szl-seismic-review@0.5.0 | yes | green |
| szl-serve | - | no | - | no | szl-serve@0.1.0 | yes | green |
| szl-sovereign-os | - | no | - | no | szl-os@0.1.0 | yes | green |
| szl-specdecode | - | no | - | no | szl-specdecode@0.1.0 | yes | green (Dependabot only red) |
| szl-substrate | - | no | - | no | szl-substrate@0.1.1 | yes | green (Dependabot only red) |
| szl-trust | - | no | worker:szl-evidence-snapshot | yes | szl-trust@0.1.3 | yes | green |
| szl-typesafe-triage | - | yes | - | no | szl-triage@0.6.0 | yes | green |
| szl-vertical-forge | - | no | - | no | szl-vertical-forge@0.2.3 | yes | green |
| szl-wave1-report | - | no | - | no | szl-wave1-report@0.2.1 | yes | green |
| terra | space:SZLHOLDINGS/terra | no | - | no | - | no | green |
| terra-assurance (archived) | space:SZLHOLDINGS/terra-assurance | no | - | no | - | no | no-ci |
| the-grid | space:SZLHOLDINGS/the-grid | yes | - | no | szl-the-grid (not on PyPI) | no | green |
| vertical-services | space:SZLHOLDINGS/vertical-services | yes | - | no | vertical-services (not on PyPI) | no | red |
| vsp-otel | - | no | - | no | vsp-otel@0.1.5 | yes | green |
| yarqa | space:SZLHOLDINGS/yarqa | yes | - | no | yarqa@0.5.0 | yes | green |

`*` = matched by name or README/card link, not by identical name.

## Known orphans (no matching GitHub repo)

| Where | Resource | Note |
|---|---|---|
| Hugging Face dataset | SZLHOLDINGS/SZLHOLDINGS | org profile card |
| Hugging Face dataset | SZLHOLDINGS/model-eval-receipts | no matching GitHub repo |
| Hugging Face model | SZLHOLDINGS/SZLHOLDINGS | org profile card |
| Cloudflare Worker | szl-inference-guard | no repo or wrangler config found |
| Cloudflare Worker | szl-pay-alias | no repo or wrangler config found |
| PyPI package | szl, szl-receipts, szl-recall, szl-khipu-kernels | listed on PyPI; no pyproject in the org names them; ownership unverified |

## Maintenance

- Trusted-publisher state on PyPI is not public; every publish workflow here uses the `pypa/gh-action-pypi-publish` style, so confirm each project's trusted-publisher setting in the PyPI UI.
- Cloudflare Workers named in the Cloudflare column are matched by wrangler `name` or by repo name; routes and DNS are managed outside this repo.
- When a row changes, update this table in the same PR that changes the wiring. Re-run the census to refresh it in bulk.
