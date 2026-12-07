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

## Review and promotion

A future validator should:

- reject missing `unknowns` and missing evidence;
- reject a `PROMOTED` or `OWNER_APPROVED` state when any provider remains
  `UNKNOWN`, `DECLARED`, or `BLOCKED`;
- require exact source revisions, immutable Hub revisions, PyPI file hashes,
  and Cloudflare deployment/version identifiers for any production claim;
- emit a receipt containing the validator version and ledger-entry digest;
- never mutate GitHub, Hugging Face, PyPI, Cloudflare, payment, or model state.

This proposal adds only schema and an illustrative entry. It does not create a
repository, publish packages, deploy a Space or Worker, change DNS, or alter
branch protection.
