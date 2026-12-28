# Scorecard publisher repair and bounded review record

## Status and scope

This is an owner-requested candidate source repair, based on
`0d8b6d2f2f4296ba95d21fcb11d279313fded790`. Cloud execution and policy admission are pending.
No local shell, tests, builds, model work, caller repins, merges, or provider
publication were performed in this lane. This document is a source/review
record, not an effect-gate receipt, provider acceptance, or owner attestation.

The reusable workflow now measures once. Its publication condition is unchanged:
opt-in, SZL ownership, public visibility, non-fork, protected default branch, and
push/schedule/workflow_dispatch. The action receives fail_on_publish_error=true.
The permissionless verification job runs even if analysis fails and requires
successful analysis plus the real action's results_published=true when publication
is required. JSON booleans and exact lowercase boolean strings are accepted;
numbers, arrays, objects, malformed JSON, mixed case and padded strings are denied.
Absent output is acceptable only when publication is not required. An unexpected
true output outside a required context fails. No successful provider receipt is
created or inferred by the verifier.

SARIF is produced before the provider's publish attempt. The same pinned artifact
upload now runs even on failure and errors if the file is missing. The isolated
same-run code-scanning upload runs unless cancelled, retaining the report after a
publication rejection. Existing action SHAs, runner hardening, checkout credential
handling, artifact name, SARIF category, and narrow uploader permissions remain.

## Measured incident

Post-merge GitHub logs at 2026-12-28 18:55 UTC contain HTTP 400 publication
rejections while the publisher jobs report success:

- [szl-receipt #124 publisher](https://github.com/szl-holdings/szl-receipt/actions/runs/52362819632/job/161959179276)
- [szl-lambda-gate #128 publisher](https://github.com/szl-holdings/szl-lambda-gate/actions/runs/52362768841/job/161959047774)

The provider reports a non-Scorecard job with id-token permission. Its
[workflow verifier](https://github.com/ossf/scorecard-webapp/blob/9c2f66d5f6ff56ca4a4ac2fba6ec8dcc5379d31c/app/server/verify_workflow.go)
selects one Scorecard job and rejects another job with that permission. The
[v2.6.0 entrypoint](https://github.com/ossf/scorecard-action/blob/23f22cd43608bae7a1f1fa2603d7314dee9538a5/main.go)
warns on publication failure by default. Strict rejection handling alone still
permits transient-failure warnings, so the separate output check is necessary.

## Exact candidate source bindings

| Path | SHA-256 of edited UTF-8 bytes |
| --- | --- |
| `.github/workflows/reusable-scorecard.yml` | `sha256:03fc70613eb43372ba51988953a92b42417e2a09a9809006ffd473595e71acc2` |
| `.github/workflows/control-plane-effect-gate.yml` | `sha256:ea205a0a3edf3aeff2c8cca60da8aaf0ec0efdcf5fb3545db0075c62ef45b4e9` |
| `.github/scripts/test_scorecard_publication.py` | `sha256:5b0e1a1c389bd4b78abdad47c6e7b3ba29c6fa311a335849db4eead432dd903e` |

The effect policy changes only the two workflow source pins and adds the exact
new regression-test dependency under the enforcing workflow. All prior
reviewed_unknowns files/digests and unknown lists remain untouched. They are not
candidate approval. Source pins do not classify signing, telemetry, provider
submission or readback effects.

## Unresolved policy and approval boundary

The existing checker and its Scorecard tests require the old three-job graph:
analysis, publish, code-scanning, with two Scorecard invocations. They are
deliberately unchanged. The candidate graph is analysis, verify-publication,
code-scanning. The enforcing workflow runs the new regressions before those
existing self-tests; old scope tests are expected to fail until a separately
reviewed exact profile is prepared. A failure is not suppressed. The enforcer
may stop at those self-tests before emitting report.json; retain both its test
logs and the direct analyzer receipt.

The checker profile, precise observed unknown set, source/dependency bindings,
and any OIDC/signing/provider effect classifications still need cloud analysis
and source review. Do not broaden the grammar, accept unknown effects by default,
remove old checks, or manufacture an ALLOW/REVIEW_REQUIRED/provider receipt.
A hard DENY remains ineligible for owner acceptance. An eligible trust-root
transition still needs the exact-head owner/delegated-operator attestation and
all effective protected-branch requirements documented in
[CONTROL_PLANE_EFFECTS.md](CONTROL_PLANE_EFFECTS.md). No human review or
exact-head owner attestation is claimed here. Code owner: @stephenlutar2-hash.

## Cloud validation handoff

The parent owns cloud execution through forever-home. Run from this candidate
checkout, with the admitted PyYAML 6.0.3 parser installed using the exact
hash-locked wheel command in .github/workflows/control-plane-effect-gate.yml.
These commands have not been run by this lane:

```bash
python3 -I -B .github/scripts/test_scorecard_publication.py
python3 -I -B -O .github/scripts/test_scorecard_publication.py
python3 -I -B .github/scripts/test_control_plane_effect_gate.py
actionlint .github/workflows/reusable-scorecard.yml .github/workflows/control-plane-effect-gate.yml
mkdir -p work/scorecard-publication
python3 -I .github/scripts/control_plane_effect_gate.py \
  --repository-root . \
  --base 0d8b6d2f2f4296ba95d21fcb11d279313fded790 \
  --head "$(git rev-parse HEAD)" \
  --policy .github/data/control_plane_effect_policy.json \
  --report work/scorecard-publication/report.json
```

Record exact command exits, candidate head, parser version and receipt bytes.
The 16 new tests execute the real YAML verifier offline with controlled inputs;
they do not invoke the container or a provider. Existing scope tests and policy
are unresolved, not PASS. After source/policy repair, rerun the complete gate
self-tests and analyzer. Any eligible REVIEW_REQUIRED decision remains a review
requirement. Before caller promotion, obtain authorized hosted public publication
and independent provider readback for the exact source; successful CI alone is
insufficient. Do not repin consumers from this draft.

Rollback: close the draft branch/PR. After any protected merge, revert its
squash commit via a normal protected PR. No caller or provider rollback was
performed by this source preparation.

## Eighteen-review snapshot

MEASURED via GitHub connector, 2026-12-28 19:02:35 UTC. Historical snapshot only;
these are not current merge authorizations. Complete diffs were one workflow-SHA
line each. Sixteen target workflow blobs (plus pin-check's validator) were
byte-identical; energy-attest #117 and doctrine #107 changed Scorecard behavior
from the older central revision. All six reusable targets existed and caller
inputs/permissions were inspected. No application, A11oy semantic or image-digest
change appeared.

| PR | Exact reviewed head | Successful/all checks | State observed |
| --- | --- | --- | --- |
| [immune #274](https://github.com/szl-holdings/immune/pull/274) | `b13fd9fd502609ff631eef7320082dbf02bcb58f` | 13/13 | clean |
| [immune #271](https://github.com/szl-holdings/immune/pull/271) | `57f23d49bf2777115c48e2b6108a5756c373c8be` | 13/13 | clean |
| [immune #270](https://github.com/szl-holdings/immune/pull/270) | `79b1878733978d90673c38e8af094b8094202173` | 13/13 | clean |
| [immune #269](https://github.com/szl-holdings/immune/pull/269) | `45157c0df5007ea23b4a3f14ae70525222b98524` | 13/13 | clean |
| [szl-receipt #123](https://github.com/szl-holdings/szl-receipt/pull/123) | `e0aa1b20cf9985b004ecfaa737497099f9a16f4b` | 16/16 | merged |
| [szl-receipt #122](https://github.com/szl-holdings/szl-receipt/pull/122) | `19f355a258246388ab5e62bd418bd8c45974f4e2` | 16/16 | merged |
| [szl-receipt #124](https://github.com/szl-holdings/szl-receipt/pull/124) | `3ad0597fbf5fcba48b1ab2a297d1dfb567f63426` | 16/16 | merged |
| [szl-receipt #120](https://github.com/szl-holdings/szl-receipt/pull/120) | `e393d42457e974a796480094fd8c1057ab57574e` | 16/16 | merged |
| [szl-lambda-gate #126](https://github.com/szl-holdings/szl-lambda-gate/pull/126) | `b6b0e4106e1fcd5ac3000b5faa2d45310eb79a70` | 12/12 | merged |
| [szl-lambda-gate #125](https://github.com/szl-holdings/szl-lambda-gate/pull/125) | `426fe8ce6aaa6beddedd7fd4746e3d7224508868` | 12/12 | merged |
| [szl-lambda-gate #127](https://github.com/szl-holdings/szl-lambda-gate/pull/127) | `78bdc8b71a50547d4178777101516594cf99c780` | 12/12 | merged |
| [szl-lambda-gate #128](https://github.com/szl-holdings/szl-lambda-gate/pull/128) | `29a53bfb6ecfcd9b21cf0a37a1158342b1544d56` | 12/12 | merged |
| [szl-energy-attest #117](https://github.com/szl-holdings/szl-energy-attest/pull/117) | `0d679900fb5f5f092444d5f48a69c96f6e242c17` | 12/12 | clean |
| [szl-energy-attest #118](https://github.com/szl-holdings/szl-energy-attest/pull/118) | `5f68665d1c4f38c07b7ca2dbb0dd999b907b76d2` | 12/12 | merged |
| [szl-energy-attest #115](https://github.com/szl-holdings/szl-energy-attest/pull/115) | `9b2110ac0b9dd5a63d3a7a75f1875e1570725fff` | 12/12 | clean |
| [szl-doctrine #107](https://github.com/szl-holdings/szl-doctrine/pull/107) | `89077089949df64201a3bcab5ca891e7a8acc97b` | 9/11 | behind |
| [szl-doctrine #108](https://github.com/szl-holdings/szl-doctrine/pull/108) | `31ffbd7a6ac14ad7ea8b3f70124909e7a3ded16e` | 9/11 | merged |
| [szl-doctrine #106](https://github.com/szl-holdings/szl-doctrine/pull/106) | `1e540cf99e49a1723826dff3af78921361b3f36c` | 9/11 | merged |

Totals: 227 success, six skipped, no failure/pending, all check pages accounted
for; zero legacy status contexts and zero review threads on all 18 PRs.
Doctrine's two skips per PR were release-boundary enforcement/continuation.
All three doctrine heads had drifted from the supplied list and were rechecked.
No reviews, comments or merges were posted by this lane. Existing Dependabot
sign-offs were present on all eight immune/receipt commits whose local
contribution rules required them. No rights/signature/sign-off was fabricated.

Classic branch-protection reads returned 403. Doctrine's readable active
ruleset required up-to-date checks, and #107 was behind at this snapshot.
All seven open heads retained their actual policy/review requirements. The
three open Scorecard PRs were held for the shared defect; the four other open
PRs were source-cleared subject to actual merge controls. No production
readiness claim follows from these checks.
