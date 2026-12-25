#!/usr/bin/env python3
"""Self-test for the deployment source facts binder (offline, no network).

The binder is evidence machinery, so the locks here are about what it REFUSES:

  * a manifest without ``manifest_sha256`` must refuse, not substitute 0s;
  * an inexact run id (0, empty, non-numeric) must refuse;
  * any key outside the three-fact contract must refuse -- the binder may never
    become a general Space-variable writer;
  * an uppercase 40-hex HF revision is normalized, so a valid value is not
    silently dropped by a case mismatch;
  * a readback that disagrees with what was written must raise, so a Space that
    ignored the write cannot look bound;
  * only ``add_space_variable`` / ``get_space_variables`` may be used (never a
    secret API), and a refusal must write nothing at all.

Runs with no network and no huggingface_hub call: ``HfApi`` is replaced by a
recording stub.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import tempfile

MODULE_PATH = pathlib.Path(__file__).with_name("hf_source_binding_facts.py")


class FakeApi:
    def __init__(self, *, observed: dict | None = None) -> None:
        self.writes: list[dict] = []
        self.calls: list[str] = []
        self.observed = observed

    def add_space_variable(self, **kwargs):
        self.calls.append("add_space_variable")
        self.writes.append(kwargs)

    def get_space_variables(self, repo_id):
        self.calls.append("get_space_variables")
        if self.observed is not None:
            return self.observed
        return {write["key"]: {"value": write["value"]} for write in self.writes}

    def add_space_secret(self, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("binder must never write a Space secret")


def load_module():
    spec = importlib.util.spec_from_file_location("hf_source_binding_facts", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = load_module()

HF_OID = "d9b9492e6041bfe90eec82d3a8933dd5092f14ed"
MANIFEST_SHA = "1d698e316257c5c85c4fab16f7de59cfc42f2b5c015d239857579f0ab0bee246"
RUN_ID = "51823035390"


def write_manifest(payload: dict) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    with handle:
        json.dump(payload, handle)
    return handle.name


def complete_manifest(**overrides) -> dict:
    payload = {
        "hf_repo": "SZLHOLDINGS/killinchu",
        "hf_commit_oid": HF_OID,
        "manifest_sha256": MANIFEST_SHA,
        "source_sha": "3ff8e6da2281e8589e3c634d0b208bdead46af36",
    }
    payload.update(overrides)
    return payload


def expect_error(callable_, *, contains: str) -> None:
    try:
        callable_()
    except mod.SourceFactsError as exc:
        assert contains in str(exc), f"unexpected message: {exc}"
        return
    raise AssertionError(f"expected SourceFactsError containing {contains!r}")


def test_complete_manifest_yields_exact_triple():
    facts = mod.facts_from_manifest(write_manifest(complete_manifest()), RUN_ID)
    assert facts == {
        "SZL_SOURCE_HF_REVISION": HF_OID,
        "SZL_SOURCE_ARTIFACT_SET_SHA256": MANIFEST_SHA,
        "SZL_SOURCE_DEPLOY_RUN": RUN_ID,
    }, facts


def test_missing_artifact_digest_refuses():
    path = write_manifest(complete_manifest(manifest_sha256=None))
    expect_error(lambda: mod.facts_from_manifest(path, RUN_ID), contains="not an exact value")


def test_zeroed_artifact_digest_refuses():
    """A shape-valid all-zero digest is the estate's banned zero-default pass."""
    path = write_manifest(complete_manifest(manifest_sha256="0" * 64))
    expect_error(
        lambda: mod.facts_from_manifest(path, RUN_ID),
        contains="must not be an all-zero default",
    )


def test_zeroed_hf_revision_refuses():
    path = write_manifest(complete_manifest(hf_commit_oid="0" * 40))
    expect_error(
        lambda: mod.facts_from_manifest(path, RUN_ID),
        contains="must not be an all-zero default",
    )


def test_short_or_nonhex_hf_revision_refuses():
    for value in ("d9b9492e", "", "z" * 40):
        path = write_manifest(complete_manifest(hf_commit_oid=value))
        expect_error(lambda p=path: mod.facts_from_manifest(p, RUN_ID), contains="not an exact value")


def test_uppercase_hf_revision_is_normalized():
    facts = mod.facts_from_manifest(write_manifest(complete_manifest(hf_commit_oid=HF_OID.upper())), RUN_ID)
    assert facts["SZL_SOURCE_HF_REVISION"] == HF_OID


def test_inexact_run_ids_refuse():
    path = write_manifest(complete_manifest())
    for value in ("", "0", "abc", "-1", "1.5"):
        expect_error(lambda v=value: mod.facts_from_manifest(path, v), contains="not an exact value")


def test_unexpected_key_refuses():
    expect_error(
        lambda: mod.normalize_facts(
            {
                "SZL_SOURCE_HF_REVISION": HF_OID,
                "SZL_SOURCE_ARTIFACT_SET_SHA256": MANIFEST_SHA,
                "SZL_SOURCE_DEPLOY_RUN": RUN_ID,
                "SZL_DATABASE_URL": "postgres://example",
            }
        ),
        contains="refusing to write non-contract Space variable",
    )


def test_bind_writes_exactly_three_and_reads_back():
    api = FakeApi()
    rows = mod.bind_facts(api, "SZLHOLDINGS/killinchu", mod.facts_from_manifest(write_manifest(complete_manifest()), RUN_ID))
    assert [w["key"] for w in api.writes] == [
        "SZL_SOURCE_ARTIFACT_SET_SHA256",
        "SZL_SOURCE_DEPLOY_RUN",
        "SZL_SOURCE_HF_REVISION",
    ], api.writes
    assert all(w["repo_id"] == "SZLHOLDINGS/killinchu" for w in api.writes)
    assert all(w["value"] for w in api.writes), "no empty value may ever be written"
    assert all(row["matched"] for row in rows)
    assert api.calls.count("add_space_variable") == 3
    assert api.calls.count("get_space_variables") == 1
    assert "add_space_secret" not in api.calls


def test_refusal_writes_nothing():
    api = FakeApi()
    path = write_manifest(complete_manifest(manifest_sha256=None))
    try:
        mod.bind_facts(api, "SZLHOLDINGS/killinchu", mod.facts_from_manifest(path, RUN_ID))
    except mod.SourceFactsError:
        pass
    else:
        raise AssertionError("expected refusal")
    assert api.writes == [], "a refused bind must not write a partial variable set"
    assert api.calls == []


def test_readback_mismatch_raises():
    api = FakeApi(observed={"SZL_SOURCE_HF_REVISION": {"value": "a" * 40}})
    expect_error(
        lambda: mod.readback_facts(
            api,
            "SZLHOLDINGS/killinchu",
            mod.facts_from_manifest(write_manifest(complete_manifest()), RUN_ID),
        ),
        contains="readback mismatch",
    )


def test_invalid_repo_id_refuses():
    api = FakeApi()
    expect_error(
        lambda: mod.bind_facts(api, "../etc", mod.facts_from_manifest(write_manifest(complete_manifest()), RUN_ID)),
        contains="invalid Hugging Face Space id",
    )
    assert api.writes == []


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
        print(f"ok  {test.__name__}")
    print(f"\n{len(tests)} source-facts contract tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
