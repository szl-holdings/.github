<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Workspace map: one source of truth, one writer per branch

Status: **PROPOSED** (2026-12-28). Nothing here moves, archives or deletes any
folder. Every cleanup step below waits for Stephen's named approval.

## The rule

1. **GitHub `main` of each `szl-holdings/<repo>` is the only source of truth for code.**
   A folder on a machine is a disposable copy. If it is not pushed, it does not exist.
2. **One writer per `(repo, branch)` at a time.** A writer holds an agent lease
   (`refs/leases/<repo>/<branch>` in `szl-holdings/.github`, see below) for the whole
   time it edits or pushes that branch, and releases it when the pull request is opened.
3. **A different agent reviews.** The lease names a `reviewer`, which must differ from
   the `writer`. The writer never approves or merges its own work.
4. **Evidence is not code.** Logs, receipts, benchmark output and screenshots go under
   the evidence root of the host, under the task ID, never inside a checkout.

## Layout per host

| Host | Checkouts (one per repo) | Per-task worktrees | Evidence |
| --- | --- | --- | --- |
| forever-home | `~/src/<repo>` | `~/src/<repo>.wt/<task-id>` (`git worktree add`) | `~/szl-evidence/<yyyy-mm-dd>/<task-id>/` |
| BETTERWITHAGE (laptop) | `C:\SZL\src\<repo>` | `C:\SZL\src\<repo>.wt\<task-id>` | `C:\SZL\evidence\<yyyy-mm-dd>\<task-id>\` |
| cloud sessions | the session clone | the session branch | attach to the pull request |

A task ID is `<yyyymmdd>-<short-slug>`, for example `20261228-cc-ask-route`.
The lease, the branch name, the worktree folder and the evidence folder all carry it,
so any file can be traced to one task and one writer.

## Measured snapshot (2026-12-28, read-only)

Measured with `.github/scripts/workspace_inventory.py` (forever-home) and a
PowerShell listing of the top level of `C:\SZL` only (laptop). These are
observations of copies, not claims about what is deployed. Labels: MEASURED for
the counts below; the laptop's nested checkouts and unpushed commits are
UNKNOWN until the tool runs there.

| Host | Top-level folders | Git checkouts | Notes |
| --- | ---: | ---: | --- |
| BETTERWITHAGE `C:\SZL` | 712 | 90 | 21 `a11oy` checkouts on 21 different HEADs; 8 `.github`; 5 `platform`; 78 `ci-remediation-*` folders; 622 non-git folders (542 created in December) |
| forever-home `/home/stephen` | 127 entries | 79 | 13 repos have duplicate checkouts (`a11oy` 9 on 7 HEADs, `frontier-console` 4 on 3, `hatun-mcp`, `szl-khipu`, `szl-org-health` 3 each); 16 dirty; **5 with unpushed commits**; 18 point at local bundles or have no origin; about 140 GB in non-git work folders |

forever-home figures come from `workspace_inventory.py` at `cd6f5b0`, run read-only on
2026-12-28 about 21:50Z; the full report is `~/szl_cc_live/ws_inv_fh_20261228.json`.
The 5 checkouts with unpushed commits must be rescued (pushed to a named branch, or
reported) before any cleanup touches them:

- `~/szl_ops_20261225/lyte-reconcile-20261226T233531Z/vertical-pr186` (2 commits, no origin)
- `~/szl_ops_20261225/vendor-transient-retries/a11oy` (1)
- `~/szl_consolidation/a11oy` (1)
- `~/szl-ops-evidence/kernel-ship-20261228T1842Z/current` (1, no origin)
- `~/.codex/.tmp/plugins` (1, no origin; Codex's own cache, leave alone)

The laptop has 3–4 GB free RAM (measured 2026-12-28 21:12–21:23Z by the operator
session), so the full laptop scan is deferred to an approved quiet window.

## Proposed cleanup (needs Stephen's named approval, one step at a time)

1. **Freeze:** no new top-level folders under `C:\SZL` or `~/szl*`; new work uses the layout above.
2. **Re-home code:** for each repo, keep one checkout at the layout path. For every
   other checkout, list unpushed commits and dirty files first
   (`git log --branches --not --remotes`, `git status`). Anything unpushed is pushed
   to a named branch or reported; nothing is discarded silently.
3. **Archive, then delete:** move non-git folders older than 14 days into a dated
   archive on forever-home, record a manifest (path, size, SHA-256 of a tar), and
   delete only after a second approval.
4. **Re-measure** with the inventory tool and record the delta here.

## Agent lease tool

`.github/scripts/agent_lease.py` stores one lease per `(repo, branch)` as a git ref in
this repository. A claim uses `git push --force-with-lease=<ref>:`, which the server
accepts only if the ref does not exist, so exactly one of any number of racing agents
wins (tested with 8 concurrent claimants, 20 runs). Renewal, takeover of an expired
lease and release are compare-and-swap on the exact commit read.

```bash
python3 .github/scripts/agent_lease.py --store . claim --repo a11oy --branch claude/x \
  --task 20261228-example --writer <session-id> --host forever-home --reviewer <other-session>
python3 .github/scripts/agent_lease.py --store . check --repo a11oy --branch claude/x
python3 .github/scripts/agent_lease.py --store . release --repo a11oy --branch claude/x \
  --task 20261228-example --writer <session-id>
python3 .github/scripts/agent_lease.py --store . list
```

Exit codes: `0` done, `3` held by someone else, `2` any other refusal.

Honest limits:

- **UNVERIFIED on GitHub:** that `github.com` accepts pushes to the custom
  `refs/leases/` namespace. It is tested only against local bare repositories. One
  live probe (create, read, delete one ref) needs Stephen's approval.
- **Coordination, not authorization:** a lease grants no permission. An agent that
  ignores leases is not stopped by them; branch protection and review still are.
- **UNSIGNED:** the lease commit is unsigned, and its author identity is
  `agent-lease@invalid`.
