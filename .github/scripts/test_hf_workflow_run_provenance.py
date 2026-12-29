#!/usr/bin/env python3
"""Self-test for the workflow_run publication-provenance corroboration.

The locks here are about what the step REFUSES, because a provenance check that
can be satisfied by a hand-written payload is worse than no check at all:

  * the run id must be a positive integer (not empty, not zero);
  * the payload head_sha must be an exact 40-hex SHA;
  * the event must be inside the admitted set;
  * the API record must agree on id, name, path, event, conclusion and head_sha;
  * a non-terminal or unsuccessful run is refused;
  * a run in another repository is refused, even if the payload claims ours;
  * an unavailable or oversized API response is a refusal, never a pass;
  * head_sha is NOT required to equal EVENT_SHA (a squash merge changes it) -
    this is asserted so a future "tightening" cannot quietly break recovery.

No network: urllib is replaced by a stub.
"""
from __future__ import annotations

import importlib.util
import io
import json
import pathlib
import sys
import urllib.error

MODULE_PATH = pathlib.Path(__file__).with_name("hf_workflow_run_provenance.py")
SPEC = importlib.util.spec_from_file_location("hf_workflow_run_provenance", MODULE_PATH)
mod = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mod
SPEC.loader.exec_module(mod)

HEAD = "3" * 40
DEPLOY = "2" * 40
ENV = {
    "EVENT_WORKFLOW_RUN_ID": "46521033462",
    "EVENT_WORKFLOW_HEAD_SHA": HEAD,
    "EVENT_WORKFLOW_REPOSITORY": "szl-holdings/a11oy",
    "EVENT_WORKFLOW_NAME": "Solo Green Merge",
    "EVENT_WORKFLOW_PATH": ".github/workflows/solo-green-merge.yml",
    "EVENT_WORKFLOW_EVENT": "pull_request",
    "EVENT_WORKFLOW_CONCLUSION": "success",
}

RUN = {
    "id": 46521033462,
    "name": "Solo Green Merge",
    "path": ".github/workflows/solo-green-merge.yml",
    "event": "pull_request",
    "status": "completed",
    "conclusion": "success",
    "head_sha": HEAD,
    "repository": {"full_name": "szl-holdings/a11oy"},
}


def expect_refusal(mutate=None, message_part: str = "", env_overrides=None) -> None:
    expected = dict(ENV)
    expected.update(env_overrides or {})
    try:
        parsed = mod.expected_from_env(expected)
    except mod.ProvenanceError as exc:
        assert message_part in str(exc), f"unexpected message: {exc}"
        return
    run = json.loads(json.dumps(RUN))
    if mutate is not None:
        mutate(run)
    try:
        mod.corroborate(parsed, run, caller_repository="szl-holdings/a11oy")
    except mod.ProvenanceError as exc:
        assert message_part in str(exc), f"unexpected message: {exc}"
        return
    raise AssertionError(f"expected refusal containing {message_part!r}")


def test_corroborated_run_is_accepted():
    receipt = mod.corroborate(
        mod.expected_from_env(dict(ENV)), dict(RUN), caller_repository="szl-holdings/a11oy"
    )
    assert receipt["head_sha"] == HEAD
    assert receipt["run_id"] == 46521033462


def test_head_sha_need_not_equal_the_deployed_sha():
    """A squash merge rewrites the SHA; equality would break recovery."""
    assert HEAD != DEPLOY
    receipt = mod.corroborate(
        mod.expected_from_env(dict(ENV)), dict(RUN), caller_repository="szl-holdings/a11oy"
    )
    assert receipt["head_sha"] == HEAD


def test_run_id_must_be_positive_integer():
    for value in ("", "0", "-1", "12x"):
        expect_refusal(env_overrides={"EVENT_WORKFLOW_RUN_ID": value},
                       message_part="run id is not a positive integer")


def test_head_sha_must_be_exact_sha():
    expect_refusal(env_overrides={"EVENT_WORKFLOW_HEAD_SHA": "not-a-sha"},
                   message_part="head_sha is not an exact 40-character SHA")


def test_event_must_be_in_admitted_set():
    expect_refusal(env_overrides={"EVENT_WORKFLOW_EVENT": "schedule"},
                   message_part="outside the admitted set")


def test_payload_head_sha_must_match_the_run_actually_consumed():
    """The whole point: a stale or hand-written head_sha cannot describe another run."""
    expect_refusal(lambda run: run.update(head_sha="4" * 40),
                   message_part="head_sha does not match the claimed head")


def test_run_identity_fields_must_match():
    for key, value, message in (
        ("name", "Another Workflow", "name does not match"),
        ("path", ".github/workflows/other.yml", "path does not match"),
        ("event", "push", "event does not match"),
        ("id", 999, "id does not resolve"),
    ):
        expect_refusal(lambda run, k=key, v=value: run.update({k: v}), message_part=message)


def test_non_successful_run_is_refused():
    expect_refusal(lambda run: run.update(conclusion="failure"),
                   message_part="did not conclude successfully")
    expect_refusal(lambda run: run.update(status="in_progress"),
                   message_part="is not terminal")


def test_other_repository_is_refused():
    expect_refusal(lambda run: run.update(repository={"full_name": "attacker/a11oy"}),
                   message_part="repository does not match")


def test_caller_must_match_claimed_repository():
    parsed = mod.expected_from_env(dict(ENV))
    try:
        mod.corroborate(parsed, dict(RUN), caller_repository="attacker/a11oy")
    except mod.ProvenanceError as exc:
        assert "repository does not match" in str(exc)
    else:
        raise AssertionError("a different caller repository must be refused")


class _Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _install_opener(payload_bytes: bytes, status: int = 200) -> None:
    class Opener:
        def open(self, request, timeout=None):
            response = _Response(payload_bytes)
            response.status = status
            return response

    mod.urllib.request.build_opener = lambda *a, **k: Opener()


def test_fetch_rejects_oversized_bodies():
    original = mod.MAX_BODY
    try:
        mod.MAX_BODY = 16
        _install_opener(b"{" + b"a" * 64 + b"}")
        try:
            mod.fetch_run("t", "szl-holdings/a11oy", "46521033462")
        except mod.ProvenanceError as exc:
            assert "byte bound" in str(exc), exc
        else:
            raise AssertionError("an oversized response must be refused")
    finally:
        mod.MAX_BODY = original


def test_fetch_rejects_non_json_and_non_object():
    _install_opener(b"not json")
    try:
        mod.fetch_run("t", "szl-holdings/a11oy", "46521033462")
    except mod.ProvenanceError as exc:
        assert "not UTF-8 JSON" in str(exc), exc
    else:
        raise AssertionError("invalid JSON must be refused")

    _install_opener(b"[1,2,3]")
    try:
        mod.fetch_run("t", "szl-holdings/a11oy", "46521033462")
    except mod.ProvenanceError as exc:
        assert "not an object" in str(exc), exc
    else:
        raise AssertionError("a non-object response must be refused")


def test_fetch_rejects_http_error_status():
    _install_opener(b"{}", status=404)
    try:
        mod.fetch_run("t", "szl-holdings/a11oy", "46521033462")
    except mod.ProvenanceError as exc:
        assert "HTTP 404" in str(exc), exc
    else:
        raise AssertionError("a non-200 read must be refused")


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
        print(f"ok  {test.__name__}")
    print(f"\n{len(tests)} workflow_run provenance tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
