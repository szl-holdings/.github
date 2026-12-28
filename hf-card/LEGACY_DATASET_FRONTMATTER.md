# Legacy dataset namespace-prefix repair proposal (offline only)

Scope: pure local byte normalization of one reviewed legacy shape. This is
not a publisher, target registration, source authority decision, rights
attestation, or training admission. The central staging code and current
publisher are not invoked or modified by this proposal.

On public Hugging Face the following exact current revisions were observed
with no license in Hub cardData despite an existing explicit apache-2.0
declaration in the second YAML block. Earlier matching classification commits
prepended the exact classifier-only front matter and a blank line to the
entire previous card (verified byte-for-byte), leaving two headers.

| Dataset | Current revision | Classification commit |
|---|---|---|
| lean-proofs-v1 | 9e3d72f20747dd21a1a5aca918cd371fca0d9b0e | 5bd31fa1a8ee87ed41deebe5e9d0589a48a4caaf |
| canonical-formulas-v1 | a5898caf88288aa3e30720e47df89b71eefe7302 | c7ac7ed4c2f48b56c000eba642934594b00cb0ca |
| thesis-corpus-v18 | e8653e6960a5482267afb220f5e35d229fc0290d | 7857c8486238cf238447daa7bceeed9b4386a86d |
| lean-proof-corpus-v1 | 587f7f48036cbaedff2a726ccd81413299f9a205 | c7e2e3eec176f2cb55d0e47fe2ba0cdb3877acb5 |
| provenance-native-corpus-v1 | 91c787f73c742d0a64cb98ef0a6a67041218af0a | b5deec0d179de88b920e54e83ef8d8b04d8c9605 |

The authoring script and canonical per-asset card producer were not
established through public source search. The lean-proof-corpus-v1 card's
source field links lutar-lean but explicitly says revision unknown and
binding card-link-only; this is not a canonical writer attestation.

This local function requires the exact known namespace-prefix shape,
rejects malformed YAML, duplicate or non-string mapping keys, conflicting
licenses/tags, anchors or aliases and ambiguous third headers. It preserves
the explicit license and all other second-header metadata, original tags and
body bytes, only removing the redundant first block and inserting its
classification tag where absent. Verify candidate bytes manually and stage
a per-asset proposal with immutable source/HF parent/header digest, exact
file manifest and unaffected non-card files. A later owner-authorized
publisher must write only README.md against the pinned parent and verify
immutable readback. Do not apply globally or add targets to the existing
two-target card admission or two-Space reconciling workflow without separate
review. A visible license declaration is not chain of title, rights,
privacy or permission to train.

Reference source: szl-holdings/.github main
852f02a6b4c0d1ee7da1856817e11597a725c995. Existing hf-card renderer emits
one YAML block; existing lint extracts first. The current generic card
reconciler is effectful and configured for two unrelated Spaces; existing
dataset-card admission is source-only and restricted to two unrelated
datasets. This proposal adds a pure helper, a scoped lint rejection, and synthetic
offline tests. The existing hf-card/tests/test_hf_card.py entry point invokes
the dedicated normalizer suite in normal and optimized interpreters. The
read-only org-card embed-check workflow already includes hf-card/** in its
path filters and executes test_hf_card.py using the existing hash-locked
requirements. No workflow changes are needed; editing that workflow would
also match a deployment workflow's existing main-push path. Neither reusable
consumer lint, reconcile, publish nor admission workflows are changed. The exact
current set of eligible cards is intentionally not asserted; declarations
are not permission to train and no owner binding is established.

Run local synthetic tests only:
`python -I -B hf-card/tests/test_normalize_legacy_dataset.py`
`python -I -O -B hf-card/tests/test_normalize_legacy_dataset.py`
