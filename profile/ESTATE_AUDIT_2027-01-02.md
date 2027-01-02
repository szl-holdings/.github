# SZL estate audit, observed 2027-01-02

**Sources:** the GitHub GraphQL API (org `szl-holdings`) and the Hugging Face Hub API (author `SZLHOLDINGS`), read on 2027-01-02. This builds on the P2 catalog from 2026-12-26 (1,029 rows). Counts come from registry metadata. They do not show that anything was trained, is operating, or is any good. Any state that was not observed is UNKNOWN.

## Inventory

| | Total | Active | Archived | Public | Private |
|---|---|---|---|---|---|
| GitHub repositories | 404 | 252 | 152 | 352 | 52 |

- **Active-repo CI (default branch):** 221 SUCCESS, 11 FAILURE, 5 PENDING, 15 with no checks.
- **Pushed within 30 days:** 382. 118 repos have no detected license.

| Hugging Face | Total | Public | Private |
|---|---|---|---|
| Models | 305 | 123 | 182 |
| Datasets | 219 | 156 | 63 |
| Spaces | 98 | 91 | 7 |
| Kernel Hub kernels | 14 | 14 | 0 |

**Spaces:** 92 RUNNING and 6 SLEEPING. Every public RUNNING Space answered HTTP 200 on its served URL. Static Spaces answer on `*.static.hf.space`. `amaru` and `rosie` answer on `/healthz`, not on `/`.

## Classification of the 252 active repos

Kimi Pro (`kimi-k3.1-pro:cloud`) drafted a verdict for every repo from its metadata. Nemotron (`nemotron-3.5-super:cloud`) reviewed each evolve pick as a skeptic. A human reviewer applied overrides.

- **All active repos:** 99 evolve, 128 keep, 25 retire-candidate.
- **Public only:** 87 evolve, 108 keep, 9 retire-candidate. Details are in [`estate-audit-2027-01-02.csv`](estate-audit-2027-01-02.csv), which lists public repos only.

A retire-candidate verdict is **not an action**. Each one needs a proven replacement and a review first, and nothing was archived or deleted.

## Top 10 evolve picks, with the public leader and the SZL hypothesis

| # | SZL repo | Category | Leader | Leader license | Leader commit / paper | Hypothesis to test |
|---|---|---|---|---|---|---|
| 1 | a11oy | Governed-AI runtime | NVIDIA-NeMo/Guardrails | Apache-2.0 (per LICENSE.md) | 2d427deaf1c4 | Guardrails decides whether to allow a call but keeps no verifiable record. Add a DSSE receipt to every allow or deny decision and replay the rails suite on it. Metrics: receipt coverage and replay match rate. The live healthz readiness is currently NOT_READY. |
| 2 | szl-router | LLM routing | lm-sys/RouteLLM | Apache-2.0 | 0b64fdafe049 · arXiv:2406.18665 | Attach a signed receipt to each routing decision (chosen model, threshold, cost) and measure quality against cost on RouteLLM's public benchmarks. Today no router eval is published. |
| 3 | szl-kernels (+ Kernel Hub: szl-block-kv, szl-maskmod, YARQA-ATTN) | GPU kernels | huggingface/kernels; Dao-AILab/flash-attention | Apache-2.0; BSD-3-Clause | 0b0efc1de189; c840ef83157a | Ship kernels with attestation: a same-device parity baseline against FlashAttention or FlexAttention, plus an output-hash receipt for each build. Known gaps: governed_cosine_topk has no baseline and YARQA-ATTN has no CUDA build. |
| 4 | willay | Constrained or non-fabricating generation | dottxt-ai/outlines | Apache-2.0 | 38a453c85ec1 | Add source-span constraints on top of grammar constraints. Measure fabrication rate against an Outlines JSON-schema baseline. The published copy-constrained result is 21.9% capture (Zenodo P9). |
| 5 | lean-rlvr-proving-ground + lutar-lean | Formal math and RL from verifiable rewards | deepseek-ai/DeepSeek-Prover-V2; leanprover-community/mathlib4 | LICENSE-MODEL (custom); Apache-2.0 | arXiv:2504.21801 · e598a57ea328; 5114430d3136 | Use the open sorries (163 per the card) as the RL curriculum, with Lean-kernel-checked rewards and receipts. Pass rate only counts when the Lean kernel checks it. |
| 6 | szl-forge | Fine-tuning | unslothai/unsloth; huggingface/trl | Apache-2.0; Apache-2.0 | a3ac83a7b198; 860d4b94986b | Chain every training run: data hash, then adapter bytes hash, then eval receipt. Refuse to publish without adapter bytes and a calibration split. That is the reason the P3 model records were rejected. |
| 7 | governed-receipt-spec + szl-evidence-core | Supply-chain attestation | in-toto/attestation; sigstore/cosign | Apache-2.0; Apache-2.0 | e3812a5945cb; ce4ad9d2a0f5 | Register the inference-decision receipt as an in-toto predicate type so stock cosign and in-toto verifiers can check SZL receipts. |
| 8 | hatun-mcp | MCP servers | modelcontextprotocol/servers | MIT→Apache-2.0 (in transition, per LICENSE) | 6e7752a2b0c4 | Evaluate doctrine policy on each tool call, emit a receipt, and publish the conformance harness as a reusable test suite. |
| 9 | szl-inference-gateway | Inference gateway and metering | BerriAI/litellm; coinbase/x402; vllm-project/vllm | MIT + enterprise dir; Apache-2.0; Apache-2.0 | 4f527c945306; 1583e9f71a87; e71d4a8a0889 | Bind each x402 payment to a signed usage receipt and a settlement ledger (currently 0 verified settlements). Move the origin off third-party GPU clouds and onto owned hardware. |
| 10 | szl-abstention-frontier + szl-calibration | Abstention and calibration | facebookresearch/AbstentionBench | CC-BY-NC-4.0 | arXiv:2506.09038 · e29184174c69 | Run replayable abstention calibration with witnesses. The P6 Category 2 harness is at 5/6 dispute probes, with promotion HOLD. Because of the NC license, reimplement the method and do not vendor the benchmark. |

Leader commits are the default-branch HEAD read on 2027-01-02. Each hypothesis is untested until a receipt exists.

## Alignment gaps (GitHub ↔ Hub)

- 112 public Hub assets have no `github.com/szl-holdings/...` source link on their card.
- 2 cards link to a GitHub repo that does not exist. The public one is `a11oy-verifiable-corpus`, which links the bare org path `szl-holdings/`. The other is private.
- 13 card links point at archived GitHub repos. `docs-site` is the most common.
- Of the active repos that name an HF counterpart in their description, one names a missing one: `vessels` names `SZLHOLDINGS/vessels`, which does not exist. (The other hit is a private stub.)
- 6 Spaces are SLEEPING:  (public), plus private ones.
- **Cards:** 202 of 279 public model and dataset cards have no "limitation" wording, and 186 have no eval wording. 96 public repos have no `license:` tag, and most of those are Spaces. `szl-publications-index` (dataset) declares no license, which needs an owner decision.
- Two private Hub repos have no README. They are not named here.
