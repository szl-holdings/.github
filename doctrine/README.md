# MEGAA Production-Grade Doctrine (PROPOSE-ONLY, INERT)

Status: DRAFT / PROPOSE-ONLY. Nothing here is adopted, enforced, or wired into any
workflow until the owner merges or otherwise adopts it. No active enforcement is
included or implied. Origin: MEGA-A leader study (Apple/Nvidia/Palantir/Anduril/
Anthropic/Google SRE/SpaceX) + Kimi ruling SZL-KIMI-MEGAA-20261206-7f3a (echo
EXACT), ratified for drafting under owner GO (MEGA-B, Kimi SZL-KIMI-MEGAB-20261206-3e91b7).

Contents:
- a1-launch-review-gate.md — SRE/PRR-style launch gate for every repo/model/Space.
- a2-build-receipts-chain.md — ArsenalOS-style append-only build receipts.
- a3-release-policy.md — Nvidia-style release lifecycle with SBOM/VEX.
- adopt_test.py — fail-closed validation harness (stdlib only, self-test included).

Adopt tests (must hold before any adoption):
- A synthetic release missing a required receipt is DENIED automatically; the r30b
  locked-gate failure (LAP107 STOP) is the regression fixture.
- Any sampled artifact traces to exact source and test receipts in one query; a
  missing link fails closed.
- A dry-run release is rejected unless consumers can mechanically resolve the
  support contract and verify digest, SBOM, and VEX.
