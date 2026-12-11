# Cross-surface alignment ledger (proposal)

This directory defines a reviewable, fail-closed mapping between a GitHub source
revision and its Hugging Face, PyPI, and Cloudflare surfaces. It implements the
contract proposed in [issue #1119](https://github.com/szl-holdings/.github/issues/1119)
without claiming that any provider is healthy or deployed.

## Contract

Each ledger entry MUST:

1. bind to one exact GitHub repository and commit;
2. describe each external asset with an explicit kind and status;
3. record evidence URLs and observation timestamps;
4. keep unknown or blocked fields explicit; an omitted field is invalid;
5. distinguish source declarations from independently observed provider state;
6. use `authority: READ_ONLY` or `PROPOSE_ONLY` until an owner approves a
   separate promotion; this ledger never grants deployment, training, billing, or
   publication authority.

The schema is JSON Schema draft 2020-12. JSON is valid YAML 1.2, so the
examples can be loaded by YAML tooling without a second serialization format.

## Status semantics

- `OBSERVED`: read-only evidence was collected at the stated revision/time.
- `DECLARED`: source or workflow declares a binding; provider state was not
  independently witnessed.
- `UNKNOWN`: the check was not available or could not establish the fact.
- `BLOCKED`: a gate or external dependency prevents alignment.

A green CI check is evidence about that checkout only. It cannot upgrade an
external asset from `DECLARED`, `UNKNOWN`, or `BLOCKED` to `OBSERVED`.

## Offline validation

Run in an isolated Python environment with the repository-approved
`jsonschema` 4.x dependency:

```sh
python -B validate_ledger.py examples/szl-router.json
python -B -m unittest -v test_validate_ledger
```

The validator checks JSON Schema, duplicate JSON fields, exact source identity,
timestamped provider observations, immutable identifiers and explicit unresolved
reasons. A Space may record its Hub revision, runtime revision and reported
source revision separately. A runtime self-report is not an independent byte
witness. The validator emits hashes of the input, schema and validator.
It performs no provider reads, no writes, and no authentication of evidence
links. A VALID_READ_ONLY receipt means the data shape is valid, not that its
claims are true or that deployment is approved.

This draft deliberately refuses OWNER_APPROVED and aggregate OBSERVED when
provider/source bindings cannot be established. PyPI registry metadata and
Cloudflare deployment IDs alone do not establish source parity. A separate
admission protocol with authenticated evidence and explicit authority is
required before production promotion.

The refreshed router example records publicly observed HF and PyPI revisions,
an independently successful edge probe, and the remaining source/runtime
mismatches. It excludes authenticated-only Cloudflare configuration details.

This proposal changes no workflow, DNS, package, billing, access policy or
deployment. It remains a draft for review.
