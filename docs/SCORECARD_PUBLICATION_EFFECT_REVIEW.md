# Review of the proposed public Scorecard publisher

The protected workflow policy returned `DENY` for [PR #1084](https://github.com/szl-holdings/.github/pull/1084). Its proposed publisher can request a GitHub OIDC identity, sign a public result, append evidence to Rekor and submit the result to the OpenSSF Scorecard API. These effects require an explicit policy decision before a hosted pilot. This record supplies evidence for that decision.

## Reproduced decision

| Item | Recorded value |
| --- | --- |
| Merge base | `d65d35ebcb3d64f4ccce1a6d99f6d17089495336` |
| Candidate head | `d2d25a02a4ed00a4399576a48b205040733abeed` |
| Caller workflow Git blob | `696055416de2437ccd25db64492be4644f7c342b` |
| Proposed publisher workflow Git blob | `71f7b9e5c5d3186e40cf1a3d9eebf8837bddcc34` |
| CP-eBOM decision digest | `sha256:e6f882aa3dce4340d084ae567a539dccc9c82727775c824f97fd21b4aaf655a2` |

The repository's enforcing script reproduced exit 2 on the complete commit graph with PyYAML 6.0.3. It identified `WORKFLOW_DECLARATION_MISSING` for the proposed publisher. The caller independently triggered `GITHUB_WRITE_PERMISSION_PRESENT`, `UNKNOWN_EFFECT`, `UNREVIEWABLE_EFFECT_BOUNDARY` and `WORKFLOW_DIGEST_MISMATCH`. Its unresolved observations include the reusable call, action inputs and the optional scan credential expression. Adding a workflow digest alone leaves those findings open. [Hosted check](https://github.com/szl-holdings/.github/actions/runs/46514125184/job/142185006702)

## Effects to model

| Stage | Actor, resource and evidence needed |
| --- | --- |
| Analysis | The caller reads repository metadata and emits SARIF to a same-run artifact. The candidate sets `publish_results: false`. Read-only scan authorization for private repositories requires separate evidence. |
| Code scanning | A separate job reads the same-run SARIF and uploads to the repository's `scorecard` category. Verify the observed commit and read back the corresponding analysis. |
| Public publishing | A public default-branch job requests `id-token: write` and performs a second assessment. The public publisher receives no caller secret mapping. Inspect the effective identity, event, repository and immutable source accepted by the publication workflow. |
| Signing and submission | The action obtains a certificate, appends a signed result to Rekor and invokes the Scorecard service. Model certificate issuance, transparency-log append and result submission independently. Source-level retry loops preclude claiming one network call. |
| Readback and rollback | Before caller promotion, verify that the artifact, SARIF and signed result refer to one reviewed commit. A moving branch between assessments can invalidate that claim. Restoring a caller pin can stop future uploads. Transparency-log entries persist. |

The proposed signer invokes these exact Action revisions: runner hardening `e14015d583714f6e62063499dc959a02595150a1`, checkout `3d3c42e5aac5ba805825da76410c181273ba90b1` and OpenSSF Scorecard `2d1146689b8cda280b9bc96326124645441f03bc`. Upstream version 2.4.4 uses Scorecard engine 5.5.0. [Signing implementation](https://github.com/ossf/scorecard-action/blob/2d1146689b8cda280b9bc96326124645441f03bc/signing/signing.go) · [Version binding](https://github.com/ossf/scorecard-action/blob/2d1146689b8cda280b9bc96326124645441f03bc/go.mod)

## Offline and hosted evidence

On 2026-12-01 UTC, Scorecard 5.5.0 executed its local `License` check against a synthetic Git repository containing an Apache license. The CLI returned exit 0 and a score of 9 with the reason `license file detected`. The invocation used no credentials and pointed HTTP and HTTPS proxy settings at a closed loopback port. The Windows release archive matched the provider's published SHA-256 `21ca42b37260785e670c58f602b483510099e7b1988e3c6eb5005f143dc2a2ab`. This exercise covers one local check. Hosted private metadata reads, SARIF upload, signed publication and readback still require dedicated evidence. [Upstream release](https://github.com/ossf/scorecard/releases/tag/v5.5.0)

The public acoustic-validation run timed out while Sigstore repeatedly waited for a device login. A future pilot must obtain its identity noninteractively. The separate private-repository failure occurs during GraphQL commit enumeration, before a signed result exists. The optional credential interface in [PR #1079](https://github.com/szl-holdings/.github/pull/1079) requires a verified targeted read on the intended private repository. [Public failure](https://github.com/szl-holdings/acoustic-validation/actions/runs/46504832684)

## Decision and sequencing

Under the [control-plane review procedure](CONTROL_PLANE_EFFECTS.md), a separate trust-root transition needs an eligible `REVIEW_REQUIRED` receipt, terminal exact-head checks, the full effect and dependency diff, unknowns, readback and rollback, and an exact-head attestation from the owner or explicitly delegated operator. A hard `DENY` is ineligible. The current checker admits one specific OIDC signing profile for the FORGE-9 attestor, whose controls and destination differ from this publisher. The proposed Scorecard profile would need its own fail-closed classification and tests for event, caller, source, permissions, destinations, retries and denial of private or opted-out publication. Protected branch rules apply throughout.

Review status is pending. The operational workflow and consumer pins remain governed by their existing policy.

## 2026-12-28 publisher repair candidate

The [publisher repair and bounded review record](SCORECARD_PUBLISHER_REPAIR.md)
records observed HTTP 400 publication rejections hidden by successful job results,
the proposed single-invocation publisher and strict output verifier, and the
cloud/policy handoff. The older two-invocation effect profile is not approval of
the new graph. Source hashes alone do not admit it; tests, exact effect analysis,
and the documented owner/protected-branch decision remain pending.
