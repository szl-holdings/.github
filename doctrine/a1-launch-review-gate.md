# A1 — Launch Review Gate (SRE/PRR style)

Every repo, model, and Space gets a launch-review.json before it is called
production. release-gate.yaml declares which receipts a launch requires; the
gate is fail-closed: a missing, malformed, stale (>30d), or mismatched receipt
DENIES automatically.

launch-review.json required receipts:
- unit: the repo / model / Space being launched.
- slo: target (e.g. 0.999) + error budget, defined BEFORE launch.
- capacity: proven=true + load_test_ref (load test against the launch-day shape).
- monitoring: p95/p99 targets + dashboard_ref readable by a 3am newcomer.
- evals: safety_sli + regression_ref (regression evals must pass ~100%).
- rollback: rehearsed=true + ref (one-command undo, rehearsed in calm).
- evidence_links: wave-logs or equivalent published receipts.
- ts_utc: fresh (<30d) or the launch is stale and denied.

Regression fixture: the r30b STOP (heldout_abstention 0.8333 vs >=0.95,
overall 0.8541 vs >=0.9322, LAP107) must fail this gate. Any harness change
that would let r30b pass is a defect.
