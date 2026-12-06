# A2 — Build Receipts Chain (ArsenalOS style)

Append-only build-receipts.jsonl per artifact stream. One query must trace any
sampled artifact end-to-end; a missing link fails closed. Never rewrite or
reorder records; ts must be monotonically non-decreasing.

Record schema (one JSON per line):
- source_sha: 40-hex commit the artifact was built from.
- pr_or_change: the PR or change that introduced it.
- build_actions: list of build steps performed.
- tests: NON-EMPTY list of test/eval receipts (a build with no tests is invalid).
- artifact_sha256: 64-hex digest of the produced artifact.
- deployment_target: where it went (e.g. hf-space/a11oy).
- ts_utc: timestamp (records older than 365d fail freshness review).
