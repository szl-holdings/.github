#!/usr/bin/env python3
"""Corroborate a workflow_run-triggered publication against the run GitHub holds.

A `workflow_run` event hands the workflow a set of provenance values through the
event payload. Those values are what the repository's own YAML exports, and a
payload field is only as trustworthy as the fact that GitHub wrote it: comparing
`github.event.workflow_run.head_sha` to itself proves nothing. This step closes
that gap by re-reading the same run from the GitHub API and requiring the
authoritative record to match what the payload claimed:

  * the run id resolves, and belongs to the caller repository;
  * name, path, event and conclusion equal the payload values;
  * the run's `head_sha` equals the payload `EVENT_WORKFLOW_HEAD_SHA` - so a
    hand-written or stale payload cannot describe a different run than the one
    actually being consumed;
  * the run is terminal and successful.

It deliberately does NOT require `head_sha == EVENT_SHA`. A squash merge makes
the merge commit on the default branch differ from the Pull Request head that
triggered the run, so equality would refuse the recovery/redeploy path the
control exists to allow. The property that matters - published bytes are the
protected default-branch tip - is enforced separately by `DEPLOY_REF ==
EVENT_SHA` plus `REQUIRE_TIP == true` in hf_runtime_publish_contract.py.

Exit codes: 0 corroborated, 1 mismatch (refuse publication), 2 unusable input
or unavailable evidence (also refuse - never a silent pass).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API_ROOT = "https://api.github.com"
MAX_BODY = 256 * 1024
SHA40 = re.compile(r"^[0-9a-f]{40}$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
ALLOWED_EVENTS = frozenset({"pull_request", "push", "workflow_dispatch"})


class ProvenanceError(RuntimeError):
    """The consumed run cannot be corroborated; publication must be refused."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise ProvenanceError(message)


def expected_from_env(env: dict[str, str]) -> dict[str, str]:
    """Read the six payload-derived values this run is being judged on."""
    run_id = str(env.get("EVENT_WORKFLOW_RUN_ID") or "").strip()
    _need(bool(re.fullmatch(r"[1-9][0-9]{0,19}", run_id)), "workflow run id is not a positive integer")
    head_sha = str(env.get("EVENT_WORKFLOW_HEAD_SHA") or "").strip().lower()
    _need(bool(SHA40.fullmatch(head_sha)), "workflow run head_sha is not an exact 40-character SHA")
    repository = str(env.get("EVENT_WORKFLOW_REPOSITORY") or "").strip()
    _need(bool(REPO.fullmatch(repository)), "workflow run repository is not an owner/name id")
    event = str(env.get("EVENT_WORKFLOW_EVENT") or "").strip()
    _need(event in ALLOWED_EVENTS, f"workflow run event {event!r} is outside the admitted set")
    return {
        "run_id": run_id,
        "head_sha": head_sha,
        "repository": repository,
        "name": str(env.get("EVENT_WORKFLOW_NAME") or "").strip(),
        "path": str(env.get("EVENT_WORKFLOW_PATH") or "").strip(),
        "event": event,
        "conclusion": str(env.get("EVENT_WORKFLOW_CONCLUSION") or "").strip(),
    }


def fetch_run(token: str, repository: str, run_id: str, *, timeout: float = 20.0) -> dict:
    """Read one workflow run from the API with bounded bodies and no redirects."""
    url = f"{API_ROOT}/repos/{urllib.parse.quote(repository, safe='/')}/actions/runs/{run_id}"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "szl-workflow-run-provenance/1",
        },
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):  # noqa: D401 - never follow
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise ProvenanceError(f"workflow run read returned HTTP {response.status}")
            body = response.read(MAX_BODY + 1)
    except ProvenanceError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ProvenanceError(f"workflow run read failed: {type(exc).__name__}") from None
    if len(body) > MAX_BODY:
        raise ProvenanceError("workflow run response exceeded its byte bound")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise ProvenanceError("workflow run response is not UTF-8 JSON") from None
    if not isinstance(payload, dict):
        raise ProvenanceError("workflow run response is not an object")
    return payload


def corroborate(expected: dict[str, str], run: dict, *, caller_repository: str) -> dict:
    """Require the authoritative run record to match every claimed value."""
    observed_id = run.get("id")
    _need(type(observed_id) is int and str(observed_id) == expected["run_id"],
          "workflow run id does not resolve to the run claimed")
    _need(str(run.get("name") or "") == expected["name"],
          "workflow run name does not match the claimed workflow")
    _need(str(run.get("path") or "") == expected["path"],
          "workflow run path does not match the claimed workflow file")
    _need(str(run.get("event") or "") == expected["event"],
          "workflow run event does not match the claimed trigger")
    _need(str(run.get("status") or "") == "completed", "workflow run is not terminal")
    _need(str(run.get("conclusion") or "") == expected["conclusion"] == "success",
          "workflow run did not conclude successfully as claimed")
    _need(str(run.get("head_sha") or "").lower() == expected["head_sha"],
          "workflow run head_sha does not match the claimed head - payload and provider disagree")
    observed_repo = str((run.get("repository") or {}).get("full_name") or "")
    _need(observed_repo == expected["repository"] == caller_repository,
          "workflow run repository does not match the caller repository")
    return {
        "run_id": observed_id,
        "head_sha": expected["head_sha"],
        "name": expected["name"],
        "path": expected["path"],
        "event": expected["event"],
        "conclusion": expected["conclusion"],
        "repository": observed_repo,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    env = dict(os.environ)
    try:
        expected = expected_from_env(env)
        token = str(env.get("GH_TOKEN") or env.get("GITHUB_TOKEN") or "").strip()
        _need(bool(token), "a GitHub token is required to corroborate the workflow run")
        caller = str(env.get("CALLER_REPOSITORY") or "").strip()
        _need(bool(REPO.fullmatch(caller)), "caller repository is not an owner/name id")
        run = fetch_run(token, expected["repository"], expected["run_id"])
        receipt = {"schema": "szl.workflow-run-provenance/v1", "state": "CORROBORATED",
                   **corroborate(expected, run, caller_repository=caller)}
    except ProvenanceError as exc:
        receipt = {"schema": "szl.workflow-run-provenance/v1", "state": "REFUSED",
                   "reason": str(exc)}
        if args.output:
            with open(args.output, "w", encoding="utf-8") as handle:
                json.dump(receipt, handle, indent=2, sort_keys=True)
                handle.write("\n")
        print(json.dumps(receipt, indent=2, sort_keys=True))
        print(f"::error title=workflow_run provenance::{exc}")
        return 1 if str(exc) else 1
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, indent=2, sort_keys=True)
            handle.write("\n")
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
