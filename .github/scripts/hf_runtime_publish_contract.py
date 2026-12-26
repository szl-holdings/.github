#!/usr/bin/env python3
"""Bounded invocation contract for this new canonical A11oy publisher version."""
import os
import re


def validate(env):
    def need(condition):
        if not condition:
            raise ValueError("CANONICAL_PUBLISHER_INVOCATION_REJECTED")
    need(env.get("WORKFLOW_REPOSITORY") == "szl-holdings/.github")
    need(bool(re.fullmatch(r"[0-9a-f]{40}", env.get("WORKFLOW_SHA", ""))))
    need(bool(re.fullmatch(r"[0-9a-f]{40}", env.get("EVENT_SHA", ""))))
    contract = env.get("CONTRACT_ONLY")
    need(contract in {"true", "false"})
    if contract == "true":
        need(env.get("CALLER_REPOSITORY") == "szl-holdings/.github")
        need(env["WORKFLOW_SHA"] == env["EVENT_SHA"])
        need(env.get("RUNTIME_IDENTITY") == "false")
        return "READ_ONLY_EXACT_SOURCE_CONTRACT"
    if env.get("CALLER_REPOSITORY") == "szl-holdings/szl-receipt-constellation":
        need(env.get("EVENT_REF") == "refs/heads/main")
        need(env.get("EVENT_NAME") in {"push", "workflow_dispatch"})
        need(env.get("DEPLOY_REF") == env["EVENT_SHA"])
        need(env.get("HF_REPO") == "SZLHOLDINGS/szl-receipt-constellation")
        need(env.get("RUNTIME_IDENTITY") == "false" and env.get("REQUIRE_TIP") == "true")
        need(env.get("DOCKERFILE") == "Dockerfile")
        need(env.get("SOURCE_VARIABLE") == "" and env.get("SOURCE_PROBE") == "")
        need(env.get("SOURCE_REVISION_FILE") == ".szl-source-revision")
        need(env.get("INCLUDE_README") == "true")
        need(env.get("PRUNE") in {"true", "false"} and env.get("RESTART") in {"true", "false"})
        need(env.get("RELEASE_MANIFEST_FILE", "") == "")
        wait = env.get("WAIT_RUNNING", "")
        need(bool(re.fullmatch(r"[0-9]{1,4}", wait)) and 0 <= int(wait) <= 1200)
        return "CANONICAL_CONSTELLATION_PUBLICATION"
    need(env.get("CALLER_REPOSITORY") == "szl-holdings/a11oy")
    need(env.get("EVENT_REF") == "refs/heads/main")
    event_name = env.get("EVENT_NAME")
    need(event_name in {"push", "workflow_dispatch", "workflow_run"})
    if event_name == "workflow_run":
        need(env.get("EVENT_WORKFLOW_NAME") == "Solo Green Merge")
        need(env.get("EVENT_WORKFLOW_PATH") == ".github/workflows/solo-green-merge.yml")
        need(env.get("EVENT_WORKFLOW_REPOSITORY") == "szl-holdings/a11oy")
        need(env.get("EVENT_WORKFLOW_EVENT") in {"pull_request", "push", "workflow_dispatch"})
        need(env.get("EVENT_WORKFLOW_CONCLUSION") == "success")
        need(bool(re.fullmatch(r"[0-9a-f]{40}", env.get("EVENT_WORKFLOW_HEAD_SHA", ""))))
        # The shape check above is not a guarantee: the run id is what
        # hf_workflow_run_provenance.py re-reads from the API and compares
        # this payload against. Refuse publication when it is absent.
        need(bool(re.fullmatch(r"[1-9][0-9]{0,19}", env.get("EVENT_WORKFLOW_RUN_ID", ""))))
    need(env.get("DEPLOY_REF") == env["EVENT_SHA"])
    need(env.get("HF_REPO") == "SZLHOLDINGS/a11oy")
    need(env.get("RUNTIME_IDENTITY") == env.get("REQUIRE_TIP") == "true")
    need(env.get("DOCKERFILE") == "Dockerfile" and env.get("SOURCE_REVISION_FILE") == "")
    need(env.get("SOURCE_VARIABLE") == "SZL_GIT_SHA" and env.get("SOURCE_PROBE") == "/api/build-info")
    need(env.get("INCLUDE_README") == "true")
    need(env.get("PRUNE") in {"true", "false"} and env.get("RESTART") in {"true", "false"})
    release = env.get("RELEASE_MANIFEST_FILE", "")
    release_inputs = (env.get("RELEASE_SERVED_ARTIFACT", ""), env.get("RELEASE_API_CONTRACT", ""),
                      env.get("RELEASE_MODEL_IDENTITY_ARGS", ""))
    if release == "":
        need(release_inputs == ("", "", ""))
    else:
        need(release == ".szl-release-manifest.json")
        need(all(bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}", p))
                 and ".." not in p.split("/") for p in release_inputs[:2]))
        need(bool(re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}@[A-Z][A-Z0-9_]{0,99}", release_inputs[2])))
    wait = env.get("WAIT_RUNNING", "")
    need(bool(re.fullmatch(r"[0-9]{1,4}", wait)) and 0 <= int(wait) <= 1200)
    return "CANONICAL_A11OY_PUBLICATION"


if __name__ == "__main__":
    try:
        print(validate(os.environ))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
