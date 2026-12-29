# Holo public observations and central publication

The public Holo viewer is served at `https://szlholdings-readme.static.hf.space/holo/index.html` by the same protected central workflow as the organization card. `szl-holdings/.github` is the sole publisher for `SZLHOLDINGS/README`. Frontend assets were imported from `szl-holdings/estate-cards` at `bce78e54b6c09d5e6a8cd8c767def3b3bbcefe29` (PR49); `holo/source.json` records file hashes and the limited canonical adaptations. Further publication changes belong here; a source-repository merge alone does not publish this Space.

## Source and observation contracts

The manifest publishes the current organization card plus the Holo HTML, CSS, JavaScript, timestamp/polling module, historical preview, source manifest, and baseline observation. The preview image is static historical artwork and is not evidence of current metrics.

Every committed static asset, manifest, central workflow, publisher, credential selector and collector is checked against the exact Git commit before credential access. Dirty, untracked, linked, missing, or out-of-tree sources are refused. The current protected main revision is checked again immediately before the Hub commit; that commit uses the observed parent as a compare-and-swap guard.

`holo/data.json` is the single explicitly derived file. The reviewed collector writes it in runner temporary storage without a Hugging Face credential. The publication receipt identifies its generator path, generator SHA256, Git source revision, baseline input hash, observation times, and exact output hash/size. `source.revision` binds code and static assets; it does not pretend that generated observation bytes were committed in Git. The immutable Hub revision and served bytes must both match the receipt. Generated JSON receives no runtime transform exemption.

## Refresh and failure behavior

The same central workflow runs on relevant protected-main pushes and at UTC minutes 07,22,37,52 each hour. Push and scheduled publications share one non-canceling concurrency queue. No second writer or direct-main source commit is introduced. Pull requests run offline validation only. Local runs, dispatch, unprotected refs, wrong workflows, stale main revisions and reruns cannot publish through this entry point.

The collector performs anonymous, paginated public Hugging Face reads and paginated GitHub metadata reads. Its optional GitHub token is sent only to `api.github.com`. Public visibility must be explicit before an ID is admitted. Repository contents are not re-audited by this inventory operation. Retained classification tags keep their original observation dates, and quartet audit receipts remain unknown until separately revalidated.

Unavailable inventory sources emit an explicit error, their original observation date, a separate attempted date, empty IDs, and unknown counts. Partially verified source results are labeled partial. PyPI ownership is checked from public data; missing metrics remain unknown. Cloudflare observations stay historical unless a separately reviewed analytics collector supplies current evidence. A11oy readiness is reported as received; inventory membership or HTTP success does not authorize production inference.

Collector exit0 means current HF/GitHub inventory completed. Exit3 means a safe error/partial observation was written and may be published as such. Exit2 blocks publication. The frontend independently ages each observation, uses the unchanged15-minute LIVE limit, and retains the last accepted snapshot during transport failures. GitHub schedule delay never extends that limit.

## Credential handling

The publisher uses the repository's existing `acquire_hf_publisher_token.py`. Each configured candidate is validated separately for write access to exactly `SZLHOLDINGS/README`; an expired first candidate cannot mask a later valid one. No configured credential is rewritten. The chosen value is transported in one runner-temporary0600 file, read only for provider commands, masked by Actions, removed in an always-run step, and excluded from artifacts. If all configured candidates fail validation, publication stops before mutation and the workflow reports the failure.

The legacy cleanup is no longer invoked automatically: all five formerly deleted collateral paths are canonical manifest destinations and are updated atomically with the card. Removing the destructive intermediate commit prevents a failed publication from leaving those files absent. The historical cleanup script and its tests remain for evidence; the retired legacy publisher remains retired.

## Verification and rollback

Run the Python `test_hf_org_card_*.py`, static deployment, visibility and credential selector suites, plus `node --test .github/scripts/holo_snapshot.test.mjs`. Materialize with `hf_static_space_deploy.py --source-sha` set to the actual checkout HEAD. Test collection locally without a provider write credential; inspect the generated source statuses and exact dates.

A complete successful run retains credential-selection metadata, observation provenance, public generated JSON, immutable Hub revision and served-file readback evidence. A green pull request proves source tests only; publication is established by the push/schedule workflow and anonymous readback.

Rollback is a reviewed revert of this source change. The central writer still controls the whole manifest; do not upload a competing copy directly to Hugging Face or weaken the exact-byte checks to force a green receipt.
