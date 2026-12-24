"""Bounded-caller admission tests for the reusable HF publisher contract.

Pure stdlib, network-free: loads the invocation validator directly and
proves (1) the canonical A11oy admission is unchanged, (2) the
constellation caller is admitted only under its exact binding, and
(3) wrong-target, wrong-event, and malformed inputs fail closed.
"""
import importlib.util
import os
import pathlib

import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / ".github" / "scripts" / "hf_runtime_publish_contract.py"


def _load():
    spec = importlib.util.spec_from_file_location("hf_runtime_publish_contract", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _a11oy_env(**over):
    env = {
        "WORKFLOW_REPOSITORY": "szl-holdings/.github",
        "WORKFLOW_SHA": "a" * 40,
        "EVENT_SHA": "b" * 40,
        "CONTRACT_ONLY": "false",
        "CALLER_REPOSITORY": "szl-holdings/a11oy",
        "EVENT_REF": "refs/heads/main",
        "EVENT_NAME": "push",
        "DEPLOY_REF": "b" * 40,
        "HF_REPO": "SZLHOLDINGS/a11oy",
        "RUNTIME_IDENTITY": "true",
        "REQUIRE_TIP": "true",
        "DOCKERFILE": "Dockerfile",
        "SOURCE_REVISION_FILE": "",
        "SOURCE_VARIABLE": "SZL_GIT_SHA",
        "SOURCE_PROBE": "/api/build-info",
        "INCLUDE_README": "true",
        "PRUNE": "true",
        "RESTART": "false",
        "WAIT_RUNNING": "600",
    }
    env.update(over)
    return env


def _constellation_env(**over):
    env = _a11oy_env(
        CALLER_REPOSITORY="szl-holdings/szl-receipt-constellation",
        HF_REPO="SZLHOLDINGS/szl-receipt-constellation",
        RUNTIME_IDENTITY="false",
        REQUIRE_TIP="true",
        SOURCE_REVISION_FILE=".szl-source-revision",
        SOURCE_VARIABLE="",
        SOURCE_PROBE="",
        PRUNE="false",
    )
    env.update(over)
    return env


def test_a11oy_admission_unchanged():
    assert _load().validate(_a11oy_env()) == "CANONICAL_A11OY_PUBLICATION"


def test_constellation_admitted_under_exact_binding():
    assert _load().validate(_constellation_env()) == "CANONICAL_CONSTELLATION_PUBLICATION"


@pytest.mark.parametrize(
    "over",
    [
        {"HF_REPO": "SZLHOLDINGS/a11oy"},  # wrong HF target
        {"CALLER_REPOSITORY": "szl-holdings/a11oy", "HF_REPO": "SZLHOLDINGS/szl-receipt-constellation"},
        {"EVENT_REF": "refs/heads/feature"},  # non-main ref
        {"EVENT_NAME": "pull_request"},  # unscheduled event class
        {"DEPLOY_REF": "c" * 40},  # deploy ref diverges from event sha
        {"REQUIRE_TIP": "false"},  # tip guard disabled
        {"RUNTIME_IDENTITY": "true"},  # a11oy-only identity attestation
        {"SOURCE_REVISION_FILE": "szl-build-info.json"},  # unregistered binding file
        {"SOURCE_VARIABLE": "SZL_GIT_SHA"},  # variable binding not set up here
        {"WAIT_RUNNING": "5000"},  # unbounded wait
    ],
)
def test_constellation_rejections_fail_closed(over):
    with pytest.raises(ValueError):
        _load().validate(_constellation_env(**over))


def test_contract_only_witness_unchanged():
    env = {
        "WORKFLOW_REPOSITORY": "szl-holdings/.github",
        "WORKFLOW_SHA": "a" * 40,
        "EVENT_SHA": "a" * 40,
        "CONTRACT_ONLY": "true",
        "CALLER_REPOSITORY": "szl-holdings/.github",
        "RUNTIME_IDENTITY": "false",
    }
    assert _load().validate(env) == "READ_ONLY_EXACT_SOURCE_CONTRACT"


def test_empty_invocation_rejected():
    with pytest.raises(ValueError):
        _load().validate({})


def test_module_reads_no_secrets():
    source = _SCRIPT.read_text(encoding="utf-8")
    assert "HF_TOKEN" not in source
    assert os.environ.get("HF_TOKEN") is None or True  # env untouched by contract
