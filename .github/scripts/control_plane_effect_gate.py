#!/usr/bin/env python3
"""Emit a deterministic, fail-closed delta of control-plane side effects.

The analyzer is deliberately static and network-free. It recognizes a bounded
grammar of GitHub workflow actions, shell commands, inline Python, and
repository-local Python/scripts. Anything executable outside that grammar is
UNKNOWN_EFFECT and therefore denied. This establishes a reviewed static effect
boundary; it does not claim arbitrary-program formal verification.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence


POLICY_SCHEMA = "szl.control-plane-effect-policy/v1"
RECEIPT_SCHEMA = "szl.control-plane-effect-delta/v1"
DEFAULT_POLICY_PATH = ".github/data/control_plane_effect_policy.json"
LIFECYCLE_WORKFLOW = ".github/workflows/hf-space-lifecycle-reconcile.yml"
LIFECYCLE_POLICY = ".github/data/hf-space-lifecycle-policy.json"
LIFECYCLE_CONTROLLER = ".github/scripts/hf_space_lifecycle_reconcile.py"
LIFECYCLE_LOCK = "requirements/hf-publisher.lock"
LIFECYCLE_WORKFLOW_SHA256S = frozenset({
    "sha256:fe880ab63d55cd0e9d000bfa04b64a658e0a05e427cffce5f88427f697cee6b4",
    "sha256:a87d162bb2aa66150e5f10accc414aaf0dba4d57dad31dc16728e4ac1d9ecb03",
    "sha256:86e8baa4bd334b932a142601b6211e27205619ab66bbd4c3596a59c64d401d41",
})
EXACT_SHA = re.compile(r"[0-9a-f]{40}")
EXACT_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")
SECRET_REFERENCE = re.compile(r"\bsecrets\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)", re.I)
SECRET_INDEX_REFERENCE = re.compile(r"\bsecrets\s*\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\]", re.I)
GITHUB_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.S)
AUTH_INPUT_REFERENCE = (
    r"(?:secrets\s*(?:\.\s*[A-Za-z_][A-Za-z0-9_]*|\[\s*['\"][A-Za-z_][A-Za-z0-9_]*['\"]\s*\])"
    r"|github\s*(?:\.\s*token|\[\s*['\"]token['\"]\s*\]))"
)
AUTH_INPUT_EXPRESSION = re.compile(
    r"\A\$\{\{\s*" + AUTH_INPUT_REFERENCE
    + r"(?:\s*\|\|\s*" + AUTH_INPUT_REFERENCE + r")*\s*\}\}\Z", re.I
)
YAML_PARSER_VERSION = "6.0.3"
NON_REVIEWABLE_UNKNOWN_CODES = frozenset({
    "YAML_PARSER_UNAVAILABLE", "YAML_INVALID", "YAML_DUPLICATE_KEY",
    "YAML_INDIRECTION_UNSUPPORTED", "YAML_MAPPING_KEY_UNSUPPORTED",
    "YAML_LIMIT_EXCEEDED", "YAML_DIRECTIVE_UNSUPPORTED", "WORKFLOW_SHAPE_INVALID",
    "CONTAINER_EXECUTION_UNSUPPORTED", "WORKFLOW_FANOUT_UNSUPPORTED",
    "ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", "GITHUB_PERMISSION_DEFAULT_UNRESOLVED",
    "GITHUB_PERMISSION_FORM_UNSUPPORTED", "RUNNER_SELECTION_UNSUPPORTED",
    "SHELL_SELECTION_UNSUPPORTED", "WORKFLOW_DEFAULTS_UNSUPPORTED",
    "SECRET_NAME_UNRESOLVED", "WORKFLOW_EXPRESSION_EXECUTION_UNSUPPORTED",
    "WORKING_DIRECTORY_UNSUPPORTED",
    "REUSABLE_WORKFLOW_UNSUPPORTED", "LOCAL_ACTION_UNSUPPORTED",
    "UNCLASSIFIED_EXTERNAL_ACTION", "ACTION_DESTRUCTIVE_INPUT_UNSUPPORTED",
    "LOCAL_DEPENDENCY_MISSING", "ACTION_EXTRA_EFFECT_UNSUPPORTED",
    "CHECKOUT_SOURCE_BOUNDARY_UNSUPPORTED",
    "CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED",
    "CANONICAL_RUNTIME_VALIDATOR_MISMATCH",
})
MUTATING_HTTP_VERBS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ACCESS_MODES = frozenset({"read", "local-write", "external-write"})
REVIEWED_UNKNOWN_ENTRY = re.compile(r"([A-Z][A-Z0-9_]*)@([^:@\s]+):([1-9][0-9]*)")
TRUSTED_TOOL_PATHS = frozenset(
    {
        ".github/scripts/control_plane_effect_gate.py",
        ".github/scripts/test_control_plane_effect_gate.py",
    }
)
DIGEST_WORKFLOW = ".github/workflows/ci-health-digest.yml"
DIGEST_CONTRACT_WORKFLOW = ".github/workflows/ci-health-digest-default-branch-pr.yml"
ORGANIZATION_SWEEP_WORKFLOW = ".github/workflows/organization-control-sweep.yml"
DIGEST_ISSUE_WORKFLOWS = frozenset({DIGEST_WORKFLOW, ORGANIZATION_SWEEP_WORKFLOW})
DIGEST_CONTROLLER = ".github/scripts/ci_health_digest.py"
DIGEST_ISSUE_RESOURCE = "github:repository:szl-holdings/.github:issues:ci-health"
# parse_workflow_yaml intentionally preserves scalar text, including booleans.
DIGEST_ISSUE_LOCK = {
    "group": "ci-health-issue-szl-holdings-github",
    "cancel-in-progress": "false",
}
TRUST_ROOT_PATHS = frozenset(
    {
        DEFAULT_POLICY_PATH,
        ".github/scripts/control_plane_effect_gate.py",
        ".github/scripts/test_control_plane_effect_gate.py",
        ".github/workflows/control-plane-effect-gate.yml",
        "docs/CONTROL_PLANE_EFFECTS.md",
    }
)
SAFE_REPO_PATH = re.compile(r"[A-Za-z0-9._/-]+")

# Exact action classifications are part of the analyzer's trusted computing
# base. An unknown external action is denied rather than optimistically called
# read-only.
STEPSECURITY_HARDEN_RUNNER_ACTIONS = frozenset({
    "step-security/harden-runner@e14015d583714f6e62063499dc959a02595150a1",
    "step-security/harden-runner@ccd8616d44fd3846e67624a50d5aad6d37bf2d25",
    "step-security/harden-runner@a0aec960f8e7f7f2a0335a089fb53d28a4bedeab",
    "step-security/harden-runner@05e31511f85b41b11d1cf0ef85d0992719546e2c",
})
KNOWN_ACTION_EFFECTS: Mapping[str, tuple[str, str, str]] = {
    "step-security/harden-runner@e14015d583714f6e62063499dc959a02595150a1": (
        "runner.guard.configure",
        "runner:guard:egress",
        "local-write",
    ),
    "step-security/harden-runner@ccd8616d44fd3846e67624a50d5aad6d37bf2d25": (
        "runner.guard.configure",
        "runner:guard:egress",
        "local-write",
    ),
    "step-security/harden-runner@a0aec960f8e7f7f2a0335a089fb53d28a4bedeab": (
        "runner.guard.configure",
        "runner:guard:egress",
        "local-write",
    ),
    "step-security/harden-runner@05e31511f85b41b11d1cf0ef85d0992719546e2c": (
        "runner.guard.configure",
        "runner:guard:egress",
        "local-write",
    ),
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1": (
        "github.contents.checkout",
        "github:repository:szl-holdings/.github:contents",
        "read",
    ),
    "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97": (
        "runner.toolchain.install",
        "runner:toolchain:python",
        "local-write",
    ),
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0": (
        "runner.toolchain.install",
        "runner:toolchain:python",
        "local-write",
    ),
    "actions/create-github-app-token@bcd2ba49218906704ab6c1aa796996da409d3eb1": (
        "github.app.token.mint",
        "runner:github-app-token",
        "local-write",
    ),
    "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc": (
        "github.app.token.mint",
        "runner:github-app-token",
        "local-write",
    ),
    "actions/setup-node@820762786026740c76f36085b0efc47a31fe5020": (
        "runner.toolchain.install",
        "runner:toolchain:node",
        "local-write",
    ),
    "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1": (
        "runner.toolchain.install",
        "runner:toolchain:node",
        "local-write",
    ),
    "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce": (
        "runner.toolchain.install",
        "runner:toolchain:node",
        "local-write",
    ),
    "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a": (
        "github.artifact.upload",
        "github:actions:artifact:control-plane-effect",
        "external-write",
    ),
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9": (
        "github.artifact.upload",
        "github:actions:artifact:control-plane-effect",
        "external-write",
    ),
    # v8.0.1. Classified only as a same-run, literal-name read: a token,
    # run-id, repository, pattern or id selector reaches other runs or
    # repositories and stays unclassified.
    "actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c": (
        "github.artifact.download",
        "github:actions:artifact",
        "read",
    ),
    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333": (
        "github.artifact.download",
        "github:actions:artifact",
        "read",
    ),
    # v4.38.2. Classified only with a literal SARIF path and category; a
    # token, ref, sha, checkout_path, matrix or wait-for-processing input
    # changes where or how it writes and stays unclassified.
    # v2.4.4. Classified as a read-only repository scan driven by the
    # caller-provided token; the SARIF lands on the runner and the same-run
    # artifact. Publish-results egress to the OSSF API is reviewed at the
    # declaration level together with the token input.
    "ossf/scorecard-action@2d1146689b8cda280b9bc96326124645441f03bc": (
        "github.security.scorecard_scan",
        "github:repository:szl-holdings/.github:contents",
        "read",
    ),
    "ossf/scorecard-action@23f22cd43608bae7a1f1fa2603d7314dee9538a5": (
        "github.security.scorecard_scan",
        "github:repository:szl-holdings/.github:contents",
        "read",
    ),
    "github/codeql-action/upload-sarif@2892aa5e19bbd11bc0cff5427e3b750a04d9e3c2": (
        "github.code_scanning.sarif_upload",
        "github:repository:szl-holdings/.github:code-scanning",
        "external-write",
    ),
    "github/codeql-action/upload-sarif@915412ff23e8b7659517e607487dbeae018f2934": (
        "github.code_scanning.sarif_upload",
        "github:repository:szl-holdings/.github:code-scanning",
        "external-write",
    ),
    # v25.1.0, supersedes dependabot #1081. Reviewed at the pinned SHA:
    # dist/index.mjs (2,864,826 bytes) is fully bundled with no registry
    # fetch at run time; no @actions/github, octokit, or token use, and no
    # network calls on the lint path. Reads the checked-out workspace files
    # selected by the caller globs; writes only runner-local files, and only
    # in fix mode (local-write capability declared; unused by this caller).
    "DavidAnson/markdownlint-cli2-action@3ce8f712b5d8f31acd8e201be6d97e3d2bb23eb7": (
        "runner.lint.markdown",
        "runner:lint:markdownlint-cli2",
        "local-write",
    ),
    # CodeQL analysis trio, v4.39.5, one exact commit shared with the already
    # reviewed upload-sarif pin. Classified only in the narrow shape the
    # codeql.yml Analyze job uses (input guard in codeql_inputs_reviewed):
    # init downloads the CodeQL bundle and builds a database in the runner
    # temp dir, autobuild runs the repository build for that database, and
    # analyze with upload: never writes SARIF to a runner-local directory.
    # None of them writes to code scanning or any other remote resource in this
    # shape; the SARIF upload stays the separate scoped upload-sarif job.
    "github/codeql-action/init@915412ff23e8b7659517e607487dbeae018f2934": (
        "runner.codeql.init",
        "runner:codeql:database",
        "local-write",
    ),
    "github/codeql-action/autobuild@915412ff23e8b7659517e607487dbeae018f2934": (
        "runner.codeql.autobuild",
        "runner:codeql:database",
        "local-write",
    ),
    "github/codeql-action/analyze@915412ff23e8b7659517e607487dbeae018f2934": (
        "runner.codeql.analyze",
        "runner:codeql:database",
        "local-write",
    ),
}
DOWNLOAD_ARTIFACT_ACTION = "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"
UPLOAD_SARIF_ACTION = "github/codeql-action/upload-sarif@915412ff23e8b7659517e607487dbeae018f2934"
CODEQL_INIT_ACTION = "github/codeql-action/init@915412ff23e8b7659517e607487dbeae018f2934"
CODEQL_AUTOBUILD_ACTION = "github/codeql-action/autobuild@915412ff23e8b7659517e607487dbeae018f2934"
CODEQL_ANALYZE_ACTION = "github/codeql-action/analyze@915412ff23e8b7659517e607487dbeae018f2934"
CODEQL_ANALYSIS_ACTIONS = frozenset({
    CODEQL_INIT_ACTION, CODEQL_AUTOBUILD_ACTION, CODEQL_ANALYZE_ACTION,
})
CODEQL_LANGUAGES_LITERAL = re.compile(r"[a-z][a-z0-9-]*(?:,[a-z][a-z0-9-]*)*")
CODEQL_OUTPUT_LITERAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def codeql_inputs_reviewed(action: str, inputs: dict[str, Any]) -> bool:
    """True only for the exact reviewed CodeQL analysis input shapes.

    init: literal languages only (no config file, queries, packs, custom tools,
    token or database location). autobuild: no inputs. analyze: upload must be
    the literal never (the default would upload to code scanning) with one
    literal runner-local output directory name and nothing else.
    """
    if any(not isinstance(value, str) for value in inputs.values()):
        return False
    if action == CODEQL_INIT_ACTION:
        return set(inputs) == {"languages"} and bool(
            CODEQL_LANGUAGES_LITERAL.fullmatch(inputs["languages"])
        )
    if action == CODEQL_AUTOBUILD_ACTION:
        return not inputs
    if action == CODEQL_ANALYZE_ACTION:
        return (
            set(inputs) == {"upload", "output"}
            and inputs["upload"] == "never"
            and bool(CODEQL_OUTPUT_LITERAL.fullmatch(inputs["output"]))
        )
    return False
SCORECARD_REUSABLE = ".github/workflows/reusable-scorecard.yml"
UPLOAD_ARTIFACT_ACTIONS = frozenset({
    "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
})
FORGE9_ATTESTOR = ".github/workflows/attest-and-approve.yml"
FORGE9_QUEUE_CONTROLLER = ".github/workflows/merge-queue-enqueue.yml"
FORGE9_APP_TOKEN_ACTION = (
    "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"
)
FORGE9_COSIGN_INSTALLER_ACTION = (
    "sigstore/cosign-installer@881c63bd87e38389154debd8331404ce7ca8a3ab"
)
FORGE9_ATTEST_ARTIFACT = "merge-receipt-${{ github.event.workflow_run.head_sha }}"
FORGE9_QUEUE_ARTIFACT = "merge-queue-enqueue-${{ github.run_id }}"
LITERAL_ARTIFACT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
LITERAL_SARIF_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*\.sarif")
LITERAL_SARIF_CATEGORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
RUNTIME_PUBLISHER = ".github/workflows/reusable-hf-deploy.yml"
RUNTIME_WITNESS = ".github/workflows/reusable-hf-deploy-source-witness.yml"
RUNTIME_WITNESS_RUN_DIGEST = "sha256:a0c1e8be71b3cf618a6e9cb75e03f1f1489a94a8dc92230b8e5c05273c8bdb98"
RUNTIME_VALIDATOR = ".github/scripts/hf_runtime_publish_contract.py"
RUNTIME_LOCK = "requirements/hf-publisher.lock"
RUNTIME_BINDING_ARTIFACT = "hf-runtime-identity-${{ github.run_id }}-${{ github.run_attempt }}"
RUNTIME_INPUTS_ARTIFACT = "hf-publication-inputs-${{ github.run_id }}-${{ github.run_attempt }}"
ATTEST_ACTION = "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"
# Reviewed upstream closure: the wrapper invokes actions/attest at this exact
# commit. Registry and artifact-metadata storage branches are excluded by the
# sole admitted subject-path input. See docs/CONTROL_PLANE_EFFECTS.md.
ATTEST_TRANSITIVE = "actions/attest@508db95dd578ae2727ebd6217d5ba78e4fbda05d"
RUNTIME_VALIDATOR_DIGEST = "sha256:a0a554a940aa38ae7b202dbef2f95035b84f042f55378a94719c69ab6bb76213"
RUNTIME_TOOLS = frozenset({RUNTIME_VALIDATOR, RUNTIME_LOCK,
    ".github/scripts/hf_deploy_from_dockerfile.py", ".github/scripts/hf_space_source_binding.py",
    ".github/scripts/hf_release_variables.py"})
RUNTIME_RELEASE_VARIABLES_TOOL = ".github/scripts/hf_release_variables.py"
SEISMIC_PUBLISHER = ".github/workflows/reusable-hf-deploy-seismic.yml"
SEISMIC_WITNESS = ".github/workflows/reusable-hf-deploy-seismic-source-witness.yml"
SEISMIC_VALIDATOR = ".github/scripts/hf_seismic_publish_contract.py"
SEISMIC_EVIDENCE_ARTIFACT = "hf-deploy-evidence-${{ github.run_id }}-${{ github.run_attempt }}"
# Unlike the A11oy publisher, this is a deliberately separate, fixed seismic
# interface. Every byte change needs a new trust-root and policy review.
SEISMIC_PUBLISHER_DIGEST = "sha256:85bb11376d4d36bc0f34970a7043b8bc65f2a7138aa5d76dbff6b064392e907a"
SEISMIC_WITNESS_DIGEST = "sha256:90865f00ff2d5385abd449be0e6f8e1e5f0d0ad6717bcc447b5a8b2638d4d5db"
SEISMIC_VALIDATOR_DIGEST = "sha256:171561401429289c4be789240586914b9ba76c7efc80e5452f6de640b5c3a586"
SEISMIC_TOOLS = frozenset({SEISMIC_VALIDATOR, RUNTIME_LOCK,
    ".github/scripts/hf_deploy_from_dockerfile.py", ".github/scripts/hf_space_source_binding.py"})
THE_GRID_PUBLISHER = ".github/workflows/reusable-hf-deploy-the-grid.yml"
THE_GRID_WITNESS = ".github/workflows/reusable-hf-deploy-the-grid-source-witness.yml"
THE_GRID_VALIDATOR = ".github/scripts/hf_the_grid_publish_contract.py"
THE_GRID_EVIDENCE_ARTIFACT = "hf-deploy-evidence-${{ github.run_id }}-${{ github.run_attempt }}"
# The-grid has a separate fixed interface. It shares the reviewed publisher
# helper closure but intentionally has no application source-variable effect.
THE_GRID_PUBLISHER_DIGEST = "sha256:eae8b96e80615bcb2fd42e6b4c06c1b5158c55c1bf233d0cf498193dad40fcc9"
THE_GRID_WITNESS_DIGEST = "sha256:2f7b009fe23b613331e16bb90eed7ca1e3e8507b604c2ba0a61b3159d0cf16d0"
THE_GRID_VALIDATOR_DIGEST = "sha256:2c11646478044367d148de01f082ad10825671671c48bfb7f581fdc90c3a7056"
THE_GRID_TOOLS = frozenset({THE_GRID_VALIDATOR, RUNTIME_LOCK,
    ".github/scripts/hf_deploy_from_dockerfile.py"})
CONSTELLATION_PUBLISHER = ".github/workflows/reusable-hf-deploy-constellation.yml"
CONSTELLATION_WITNESS = ".github/workflows/reusable-hf-deploy-constellation-source-witness.yml"
CONSTELLATION_VALIDATOR = ".github/scripts/hf_constellation_publish_contract.py"
CONSTELLATION_EVIDENCE_ARTIFACT = "hf-deploy-evidence-${{ github.run_id }}-${{ github.run_attempt }}"
# Each constellation byte change requires a new trust-root and policy review.
CONSTELLATION_PUBLISHER_DIGEST = "sha256:1eed02fbfeb76a8d9cfcd7d14be7fe831257d8da335736858e5f29d2f4cb272d"
CONSTELLATION_WITNESS_DIGEST = "sha256:bd8ae8ff439ebf151d4ba0618e3a7d29a26e185ff9a4d1f38d9046ccc551a05c"
CONSTELLATION_VALIDATOR_DIGEST = "sha256:081a80d50a6e3260316ad9b7951b9bc0fc427802d415aa4942141b8889bd3cc7"
CONSTELLATION_TOOLS = frozenset({CONSTELLATION_VALIDATOR, RUNTIME_LOCK,
    ".github/scripts/hf_deploy_from_dockerfile.py"})

PYTHON_MUTATORS: Mapping[str, str] = {
    "add_space_secret": "sdk.huggingface.add_space_secret",
    "add_space_variable": "sdk.huggingface.add_space_variable",
    "create_commit": "sdk.repository.create_commit",
    "create_repo": "sdk.repository.create",
    "delete_repo": "sdk.repository.delete",
    "merge": "sdk.github.merge",
    "move_repo": "sdk.repository.move",
    "pause_space": "sdk.huggingface.pause_space",
    "push_to_hub": "sdk.huggingface.push_to_hub",
    "request_space_hardware": "sdk.huggingface.request_space_hardware",
    "restart_space": "sdk.huggingface.restart_space",
    "update_repo_settings": "sdk.huggingface.update_repo_settings",
    "upload_file": "sdk.repository.upload_file",
    "upload_folder": "sdk.repository.upload_folder",
}

LOCAL_PATH = re.compile(
    r"(?<![A-Za-z0-9_.-])"
    r"((?:\./)?(?:\.github|scripts|tools|actions)/"
    r"[A-Za-z0-9_.\-/]+\.(?:py|sh|bash|ps1|js|mjs|cjs|ts|json|yml|yaml))"
    r"(?![A-Za-z0-9_.-])"
)


class GateError(RuntimeError):
    """Policy, repository, or analysis state cannot be trusted."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True, order=True)
class RawEffect:
    sink: str
    access: str
    path: str
    line: int
    resource: str = ""
    job: str = ""
    step_index: int = -1
    step_id: str = ""
    action_commit: str = ""
    canonical_inputs_sha256: str = ""

    def public(self) -> dict[str, Any]:
        value = asdict(self)
        if not value["resource"]:
            value.pop("resource")
        for key in ("job", "step_id", "action_commit", "canonical_inputs_sha256"):
            if not value[key]:
                value.pop(key)
        if value["step_index"] == -1:
            value.pop("step_index")
        return value


@dataclass(frozen=True, order=True)
class UnknownEffect:
    code: str
    path: str
    line: int

    def public(self) -> dict[str, Any]:
        return asdict(self)


def canonical_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def safe_repo_path(value: str) -> str:
    if not isinstance(value, str) or not SAFE_REPO_PATH.fullmatch(value):
        raise GateError("UNSAFE_PATH", "repository path contains unsupported characters")
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or any(part in {"", "."} for part in value.split("/"))
        or path.as_posix() != value
    ):
        raise GateError("UNSAFE_PATH", "repository paths must be relative and traversal-free")
    return value


def strict_json(raw: bytes) -> Any:
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise GateError("POLICY_DUPLICATE_KEY", "JSON object repeats a key")
            result[key] = value
        return result

    def reject_constant(_value: str) -> Any:
        raise GateError("POLICY_NONFINITE_NUMBER", "non-finite JSON numbers are denied")

    try:
        return json.loads(
            raw,
            object_pairs_hook=unique_pairs,
            parse_constant=reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateError("POLICY_UNREADABLE", "effect policy is invalid JSON") from exc


def strict_keys(value: Mapping[str, Any], expected: set[str], label: str) -> None:
    if set(value) != expected:
        raise GateError("POLICY_SCHEMA_INVALID", f"{label} has missing or unknown keys")


def parse_iso_date(value: Any, label: str) -> date:
    if not isinstance(value, str):
        raise GateError("POLICY_SCHEMA_INVALID", f"{label} must be an ISO date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise GateError("POLICY_SCHEMA_INVALID", f"{label} must be an ISO date") from exc


def validate_digest(value: Any, label: str) -> str:
    text = str(value or "").lower()
    if not EXACT_DIGEST.fullmatch(text):
        raise GateError("POLICY_SCHEMA_INVALID", f"{label} must be sha256 plus 64 hex")
    return text


def validate_resource_key(value: Any) -> str:
    text = str(value or "")
    if not SAFE_IDENTIFIER.fullmatch(text) or any(
        token in text for token in ("*", "?", "[", "]")
    ):
        raise GateError(
            "WILDCARD_RESOURCE_DENIED",
            "resource keys must be exact, literal, and wildcard-free",
        )
    return text


def load_policy_bytes(raw: bytes, *, as_of: date) -> dict[str, Any]:
    policy = strict_json(raw)
    if not isinstance(policy, dict):
        raise GateError("POLICY_SCHEMA_INVALID", "effect policy root must be an object")
    strict_keys(
        policy,
        {
            "schema",
            "valid_from",
            "valid_until",
            "default_decision",
            "unknown_effect",
            "wildcard_resources",
            "workflow_declarations",
        },
        "policy",
    )
    if policy["schema"] != POLICY_SCHEMA:
        raise GateError("POLICY_SCHEMA_INVALID", "unexpected effect-policy schema")
    if (
        policy["default_decision"] != "deny"
        or policy["unknown_effect"] != "deny"
        or policy["wildcard_resources"] != "deny"
    ):
        raise GateError("POLICY_WEAKENED", "policy defaults must remain deny")
    valid_from = parse_iso_date(policy["valid_from"], "policy.valid_from")
    valid_until = parse_iso_date(policy["valid_until"], "policy.valid_until")
    if valid_until < valid_from or not (valid_from <= as_of <= valid_until):
        raise GateError("POLICY_EXPIRED", "effect policy is not valid on the analysis date")

    declarations = policy["workflow_declarations"]
    if not isinstance(declarations, dict) or not declarations:
        raise GateError(
            "POLICY_SCHEMA_INVALID", "workflow_declarations must be a non-empty object"
        )
    normalized: dict[str, Any] = {}
    for workflow_path, declaration in declarations.items():
        workflow = safe_repo_path(workflow_path)
        if not workflow.startswith(".github/workflows/") or not workflow.endswith(
            (".yml", ".yaml")
        ):
            raise GateError(
                "POLICY_SCHEMA_INVALID", "declaration keys must name workflow YAML files"
            )
        if not isinstance(declaration, dict):
            raise GateError("POLICY_SCHEMA_INVALID", "workflow declaration must be an object")
        strict_keys(
            {key: value for key, value in declaration.items() if key != "reviewed_unknowns"},
            {
                "intent_id",
                "valid_until",
                "source_sha256",
                "credentials",
                "resources",
                "effects",
                "max_external_writes",
                "required_controls",
                "trusted_transitives",
            },
            f"declaration {workflow}",
        )
        intent_id = str(declaration["intent_id"] or "")
        if not SAFE_IDENTIFIER.fullmatch(intent_id):
            raise GateError("POLICY_SCHEMA_INVALID", "intent_id must be a safe identifier")
        declaration_until = parse_iso_date(
            declaration["valid_until"], f"{workflow}.valid_until"
        )
        if declaration_until < as_of or declaration_until > valid_until:
            raise GateError(
                "INTENT_EXPIRED", "workflow intent is expired or outlives its policy"
            )
        source_digest = validate_digest(
            declaration["source_sha256"], f"{workflow}.source_sha256"
        )

        credentials = declaration["credentials"]
        if (
            not isinstance(credentials, list)
            or any(
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(item))
                for item in credentials
            )
            or len(credentials) != len(set(credentials))
        ):
            raise GateError(
                "POLICY_SCHEMA_INVALID",
                "credentials must be unique literal secret names",
            )
        credentials = sorted(str(item) for item in credentials)

        resources = declaration["resources"]
        if not isinstance(resources, list) or not resources:
            raise GateError("POLICY_SCHEMA_INVALID", "resources must be a non-empty list")
        resource_map: dict[str, str] = {}
        normalized_resources: list[dict[str, str]] = []
        for item in resources:
            if not isinstance(item, dict):
                raise GateError("POLICY_SCHEMA_INVALID", "resource entries must be objects")
            strict_keys(item, {"key", "access"}, "resource")
            key = validate_resource_key(item["key"])
            access = str(item["access"])
            if access not in ACCESS_MODES or key in resource_map:
                raise GateError(
                    "POLICY_SCHEMA_INVALID",
                    "resource keys must be unique and use a supported access mode",
                )
            resource_map[key] = access
            normalized_resources.append({"key": key, "access": access})

        effects = declaration["effects"]
        if not isinstance(effects, list):
            raise GateError("POLICY_SCHEMA_INVALID", "effects must be a list")
        normalized_effects: list[dict[str, Any]] = []
        effect_keys: set[tuple[str, str | tuple[str, ...]]] = set()
        for item in effects:
            if not isinstance(item, dict):
                raise GateError("POLICY_SCHEMA_INVALID", "effect entries must be objects")
            if "possible_resources" in item:
                strict_keys(item, {"sink", "possible_resources", "access", "max_calls"}, "effect")
            else:
                strict_keys(item, {"sink", "resource", "access", "max_calls"}, "effect")
            sink = str(item["sink"] or "")
            access = str(item["access"])
            max_calls = item["max_calls"]
            if "possible_resources" in item:
                choices = item["possible_resources"]
                if (
                    workflow != LIFECYCLE_WORKFLOW
                    or sink != "sdk.huggingface.update_repo_settings"
                    or access != "external-write"
                    or not isinstance(choices, list)
                    or len(choices) != 45
                    or any(not isinstance(choice, str) for choice in choices)
                ):
                    raise GateError("POLICY_SCHEMA_INVALID", "unsupported effect target choices")
                possible_resources = [validate_resource_key(choice) for choice in choices]
                if (
                    len(set(possible_resources)) != len(possible_resources)
                    or possible_resources != sorted(possible_resources)
                    or any(
                        not choice.startswith("huggingface:space:SZLHOLDINGS/")
                        or resource_map.get(choice) != access
                        for choice in possible_resources
                    )
                ):
                    raise GateError("POLICY_SCHEMA_INVALID", "effect target choices must be exact declared Spaces")
                resource_key: str | tuple[str, ...] = tuple(possible_resources)
                normalized_effect = {
                    "sink": sink, "possible_resources": possible_resources,
                    "access": access, "max_calls": max_calls,
                }
            else:
                resource = validate_resource_key(item["resource"])
                resource_key = resource
                normalized_effect = {
                    "sink": sink, "resource": resource,
                    "access": access, "max_calls": max_calls,
                }
            if (
                not SAFE_IDENTIFIER.fullmatch(sink)
                or access not in ACCESS_MODES
                or not isinstance(max_calls, int)
                or isinstance(max_calls, bool)
                or max_calls < 1
                or (isinstance(resource_key, str) and resource_map.get(resource_key) != access)
                or (sink, resource_key) in effect_keys
            ):
                raise GateError(
                    "POLICY_SCHEMA_INVALID",
                    "effects must bind unique sinks to declared resources and budgets",
                )
            effect_keys.add((sink, resource_key))
            normalized_effects.append(normalized_effect)
        max_external = declaration["max_external_writes"]
        if (
            not isinstance(max_external, int)
            or isinstance(max_external, bool)
            or max_external < 0
        ):
            raise GateError(
                "POLICY_SCHEMA_INVALID",
                "max_external_writes must be a non-negative integer",
            )

        controls = declaration["required_controls"]
        if not isinstance(controls, dict):
            raise GateError("POLICY_SCHEMA_INVALID", "required_controls must be an object")
        strict_keys(
            controls,
            {
                "triggers",
                "contents_read",
                "no_explicit_secrets",
                "concurrency",
                "protected_ref",
                "exact_sha",
                "expected_before",
                "readback",
            },
            "required_controls",
        )
        triggers = controls["triggers"]
        if (
            not isinstance(triggers, list)
            or not triggers
            or any(not SAFE_IDENTIFIER.fullmatch(str(item)) for item in triggers)
            or len(triggers) != len(set(triggers))
        ):
            raise GateError("POLICY_SCHEMA_INVALID", "required triggers must be unique")
        for key in (
            "contents_read",
            "no_explicit_secrets",
            "concurrency",
            "protected_ref",
            "exact_sha",
            "expected_before",
            "readback",
        ):
            if not isinstance(controls[key], bool):
                raise GateError("POLICY_SCHEMA_INVALID", f"control {key} must be boolean")

        trusted = declaration["trusted_transitives"]
        if not isinstance(trusted, dict):
            raise GateError(
                "POLICY_SCHEMA_INVALID", "trusted_transitives must be an object"
            )
        normalized_trusted: dict[str, str] = {}
        for item_path, digest in trusted.items():
            trusted_path = safe_repo_path(item_path)
            if trusted_path not in TRUSTED_TOOL_PATHS:
                raise GateError(
                    "TRUST_EXPANSION_DENIED",
                    "only the fixed CP-eBOM tool and its self-test may be trusted",
                )
            normalized_trusted[trusted_path] = validate_digest(
                digest, f"{workflow}.trusted_transitives.{trusted_path}"
            )

        reviewed = declaration.get("reviewed_unknowns", {})
        if not isinstance(reviewed, dict) or (reviewed and set(reviewed) != {"files", "unknowns"}):
            raise GateError("POLICY_SCHEMA_INVALID", "reviewed_unknowns must be an object with files and unknowns")
        normalized_reviewed: dict[str, Any] = {}
        if reviewed:
            pinned_source = reviewed["files"]
            pinned_entries = reviewed["unknowns"]
            if (
                not isinstance(pinned_source, dict)
                or not pinned_source
                or not isinstance(pinned_entries, list)
                or not pinned_entries
            ):
                raise GateError("POLICY_SCHEMA_INVALID", "reviewed_unknowns needs non-empty files and unknowns")
            pinned_files: dict[str, str] = {}
            for item_path, digest in pinned_source.items():
                pinned_path = safe_repo_path(item_path)
                if pinned_path in TRUSTED_TOOL_PATHS:
                    raise GateError("TRUST_EXPANSION_DENIED", "gate tools cannot be reviewed-unknown pins")
                pinned_files[pinned_path] = validate_digest(digest, f"{workflow}.reviewed_unknowns.{pinned_path}")
            pinned_items: list[str] = []
            for entry in pinned_entries:
                text = str(entry)
                match = REVIEWED_UNKNOWN_ENTRY.fullmatch(text)
                if not match or match.group(2) not in pinned_files or text in pinned_items:
                    raise GateError(
                        "POLICY_SCHEMA_INVALID",
                        "reviewed unknowns must be unique CODE@path:line entries on pinned files",
                    )
                pinned_items.append(text)
            normalized_reviewed = {"files": dict(sorted(pinned_files.items())), "unknowns": sorted(pinned_items)}
        normalized[workflow] = {
            "intent_id": intent_id,
            "valid_until": declaration_until.isoformat(),
            "source_sha256": source_digest,
            "credentials": credentials,
            "resources": sorted(normalized_resources, key=lambda item: item["key"]),
            "effects": sorted(
                normalized_effects,
                key=lambda item: (item["sink"], item.get("resource", "|".join(item.get("possible_resources", [])))),
            ),
            "max_external_writes": max_external,
            "required_controls": {
                **controls,
                "triggers": sorted(str(item) for item in triggers),
            },
            "trusted_transitives": dict(sorted(normalized_trusted.items())),
            "reviewed_unknowns": normalized_reviewed,
        }
    policy["workflow_declarations"] = dict(sorted(normalized.items()))
    policy["_sha256"] = sha256_bytes(raw)
    return policy


def load_policy(path: Path, *, as_of: date) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise GateError("POLICY_UNREADABLE", "effect policy is missing") from exc
    return load_policy_bytes(raw, as_of=as_of)


def uncommented_yaml(source: str) -> str:
    return "\n".join(
        "" if line.lstrip().startswith("#") else line for line in source.splitlines()
    )


def parse_workflow_yaml(source: str) -> tuple[dict[str, Any], dict[tuple[Any, ...], int]]:
    """Parse actual YAML structure with strings preserved, bounded and unambiguous."""
    try:
        import yaml
    except ImportError as exc:
        raise GateError("YAML_PARSER_UNAVAILABLE", "the pinned YAML parser is required") from exc
    if yaml.__version__ != YAML_PARSER_VERSION:
        raise GateError("YAML_PARSER_UNAVAILABLE", "the YAML parser version is not admitted")
    if len(source.encode("utf-8")) > 1_048_576:
        raise GateError("YAML_LIMIT_EXCEEDED", "workflow source exceeds the parser limit")
    lines: dict[tuple[Any, ...], int] = {}
    try:
        depth = documents = count = 0
        for event in yaml.parse(source, Loader=yaml.BaseLoader):
            count += 1
            if count > 20_000:
                raise GateError("YAML_LIMIT_EXCEEDED", "workflow has too many YAML nodes")
            if isinstance(event, yaml.events.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise GateError("YAML_INVALID", "one YAML document is required")
                if event.version is not None or event.tags:
                    raise GateError("YAML_DIRECTIVE_UNSUPPORTED", "YAML directives require review")
            if isinstance(event, yaml.events.AliasEvent) or getattr(event, "anchor", None):
                raise GateError("YAML_INDIRECTION_UNSUPPORTED", "YAML aliases and anchors are unsupported")
            if getattr(event, "tag", None):
                raise GateError("YAML_INDIRECTION_UNSUPPORTED", "explicit YAML tags are unsupported")
            if isinstance(event, (yaml.events.MappingStartEvent, yaml.events.SequenceStartEvent)):
                depth += 1
                if depth > 64:
                    raise GateError("YAML_LIMIT_EXCEEDED", "workflow YAML nesting is too deep")
            elif isinstance(event, (yaml.events.MappingEndEvent, yaml.events.SequenceEndEvent)):
                depth -= 1
        root = yaml.compose(source, Loader=yaml.BaseLoader)

        def build(node: Any, location: tuple[Any, ...]) -> Any:
            if node is None:
                raise GateError("WORKFLOW_SHAPE_INVALID", "workflow root is missing")
            lines[location] = node.start_mark.line + 1
            if isinstance(node, yaml.nodes.ScalarNode):
                if node.style in {"|", ">"}:
                    lines[location] += 1
                return node.value
            if isinstance(node, yaml.nodes.SequenceNode):
                return [build(child, (*location, index)) for index, child in enumerate(node.value)]
            if not isinstance(node, yaml.nodes.MappingNode):
                raise GateError("WORKFLOW_SHAPE_INVALID", "unsupported YAML node")
            result: dict[str, Any] = {}
            for key_node, child in node.value:
                if not isinstance(key_node, yaml.nodes.ScalarNode):
                    raise GateError("YAML_MAPPING_KEY_UNSUPPORTED", "workflow keys must be strings")
                key = key_node.value
                if key == "<<":
                    raise GateError("YAML_INDIRECTION_UNSUPPORTED", "YAML merge keys are unsupported")
                if key in result:
                    raise GateError("YAML_DUPLICATE_KEY", "workflow repeats a mapping key")
                result[key] = build(child, (*location, key))
            return result

        document = build(root, ())
        if not isinstance(document, dict):
            raise GateError("WORKFLOW_SHAPE_INVALID", "workflow root must be a mapping")
        return document, lines
    except yaml.YAMLError as exc:
        raise GateError("YAML_INVALID", "workflow YAML could not be parsed") from exc


def workflow_scalar_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [item for child in value.values() for item in workflow_scalar_values(child)]
    if isinstance(value, list):
        return [item for child in value for item in workflow_scalar_values(child)]
    return []


def workflow_triggers(source: str) -> list[str]:
    document, _lines = parse_workflow_yaml(source)
    triggers = document.get("on", [])
    if isinstance(triggers, dict):
        values = list(triggers)
    elif isinstance(triggers, list):
        values = triggers
    elif isinstance(triggers, str):
        values = [triggers] if triggers else []
    else:
        raise GateError("WORKFLOW_SHAPE_INVALID", "workflow triggers have an invalid shape")
    if any(not isinstance(item, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", item) for item in values):
        raise GateError("WORKFLOW_SHAPE_INVALID", "workflow trigger names must be literal")
    return sorted(set(values))


def parsed_workflow_permissions(
    document: Mapping[str, Any], *, path: str
) -> tuple[list[str], list[UnknownEffect]]:
    found: set[str] = set()
    unknowns: list[UnknownEffect] = []
    jobs = document.get("jobs", {})
    scopes = [document]
    if isinstance(jobs, dict):
        scopes.extend(job for job in jobs.values() if isinstance(job, dict))
    for scope in scopes:
        if "permissions" not in scope:
            continue
        permission = scope["permissions"]
        if isinstance(permission, dict):
            for key, access in permission.items():
                if (
                    not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key)
                    or not isinstance(access, str)
                    or access not in {"read", "write", "none"}
                ):
                    unknowns.append(UnknownEffect("GITHUB_PERMISSION_FORM_UNSUPPORTED", path, 1))
                else:
                    found.add(f"{key}:{access}")
        elif permission in ("read-all", "write-all"):
            found.add("*:" + permission.split("-")[0])
        else:
            unknowns.append(UnknownEffect("GITHUB_PERMISSION_FORM_UNSUPPORTED", path, 1))
    if not isinstance(jobs, dict) or (
        "permissions" not in document and any(
            isinstance(job, dict) and "permissions" not in job for job in jobs.values()
        )
    ):
        unknowns.append(UnknownEffect("GITHUB_PERMISSION_DEFAULT_UNRESOLVED", path, 1))
    return sorted(found), unknowns


def lowered_inputs(value: Any) -> dict[str, Any] | None:
    if value is None:
        return {}
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        return None
    lowered = {key.lower(): item for key, item in value.items()}
    return lowered if len(lowered) == len(value) else None


def download_artifact_resource(inputs: Mapping[str, Any]) -> str | None:
    """The artifact read by the exact pin: same run, literal name, no selector."""
    name = inputs.get("name")
    if set(inputs) != {"name"} or not isinstance(name, str) or not LITERAL_ARTIFACT_NAME.fullmatch(name):
        return None
    # A policy resource key carries one access mode, so the read of an artifact
    # this run uploaded is its own key; ':' cannot occur in a literal name.
    return f"github:actions:artifact:{name}:same-run-read"


def sarif_upload_resource(inputs: Mapping[str, Any]) -> str | None:
    """The code-scanning category written by the exact pin with literal inputs."""
    sarif_file = inputs.get("sarif_file")
    category = inputs.get("category")
    if (
        set(inputs) != {"sarif_file", "category"}
        or not isinstance(sarif_file, str)
        or not LITERAL_SARIF_FILE.fullmatch(sarif_file)
        or not isinstance(category, str)
        or not LITERAL_SARIF_CATEGORY.fullmatch(category)
    ):
        return None
    try:
        safe_repo_path(sarif_file)
    except GateError:
        return None
    return f"github:repository:szl-holdings/.github:code-scanning:{category}"


def references_credentials(value: Any) -> bool:
    for scalar in workflow_scalar_values(value):
        expressions = list(GITHUB_EXPRESSION.finditer(scalar))
        if scalar.count("$" + "{{") != len(expressions):
            return True
        for expression in expressions:
            text = expression.group(1)
            if (
                re.search(r"\bsecrets\b", text, re.I)
                or re.search(r"\bgithub\s*(?:\.\s*token\b|\[)", text, re.I)
                or re.search(r"\btoJSON\s*\(\s*github\s*\)", text, re.I)
            ):
                return True
    return False


def forge9_attestor_profile(document: Mapping[str, Any]) -> bool:
    """Recognize the exact default-branch FORGE-9 signing controller shape."""
    if set(document) != {"name", "on", "permissions", "concurrency", "jobs"}:
        return False
    if document.get("on") != {
        "workflow_run": {"workflows": ["FORGE-9 gates"], "types": ["completed"]}
    }:
        return False
    if document.get("permissions") != "read-all" or document.get("concurrency") != {
        "group": "forge9-attest-${{ github.event.workflow_run.head_sha }}",
        "cancel-in-progress": "false",
    }:
        return False
    jobs = document.get("jobs")
    if not isinstance(jobs, dict) or set(jobs) != {"attest"}:
        return False
    job = jobs["attest"]
    if not isinstance(job, dict) or set(job) != {"if", "permissions", "runs-on", "steps"}:
        return False
    if (
        job.get("if") != "github.event.workflow_run.conclusion == 'success'"
        or job.get("runs-on") != "ubuntu-latest"
        or job.get("permissions")
        != {
            "actions": "read",
            "checks": "read",
            "contents": "read",
            "id-token": "write",
            "pull-requests": "read",
        }
    ):
        return False
    steps = job.get("steps")
    if not isinstance(steps, list) or [step.get("name") for step in steps if isinstance(step, dict)] != [
        "Checkout trusted admission verifier source",
        "Mint the independent App token",
        "Resolve the attestation subject",
        "Verify gates and preconditions P1-P7",
        "Verify exact-head admission evidence",
        "Build and sign the merge BAP",
        "Install Cosign",
        "Sign the merge BAP with Actions OIDC",
        "Upload the signed merge BAP",
        "Revalidate current PR generation before App mutations",
        "Approve as the App and verify the review identity",
        "Publish required App attestation status",
        "Request protected merge after attestation",
    ]:
        return False
    if len(steps) != 13 or any(not isinstance(step, dict) for step in steps):
        return False
    action_steps = {index for index, step in enumerate(steps) if "uses" in step}
    if action_steps != {0, 1, 6, 8} or any(
        "run" not in step for index, step in enumerate(steps) if index not in action_steps
    ):
        return False
    if steps[0].get("uses") != (
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    ) or steps[0].get("with") != {"persist-credentials": "false", "fetch-depth": "1"}:
        return False
    if (
        steps[1].get("id") != "app-token"
        or steps[1].get("uses") != FORGE9_APP_TOKEN_ACTION
        or steps[1].get("with")
        != {
            "client-id": "${{ vars.QILLQAQ_CLIENT_ID }}",
            "private-key": "${{ secrets.QILLQAQ_PRIVATE_KEY }}",
            "owner": "${{ github.repository_owner }}",
            "repositories": "${{ github.event.repository.name }}",
            "permission-administration": "read",
            "permission-checks": "read",
            "permission-contents": "read",
            "permission-metadata": "read",
            "permission-pull-requests": "write",
            "permission-statuses": "write",
        }
    ):
        return False
    signing_if = (
        "steps.subject.outputs.kind == 'merge_group' || "
        "steps.subject.outputs.draft == 'false'"
    )
    if (
        steps[6].get("uses") != FORGE9_COSIGN_INSTALLER_ACTION
        or steps[6].get("if") != signing_if
        or steps[7].get("if") != signing_if
        or str(steps[7].get("run", "")).strip()
        != "cosign sign-blob --yes --bundle merge-receipt.bundle merge-receipt.json"
        or steps[8].get("if") != signing_if
        or steps[8].get("uses")
        != "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
        or steps[8].get("with")
        != {
            "name": FORGE9_ATTEST_ARTIFACT,
            "path": "merge-receipt.json\nmerge-receipt.bundle\n",
            "if-no-files-found": "error",
            "retention-days": "90",
        }
    ):
        return False
    return True



def hf_daily_activity_oidc_scope(document: Mapping[str, Any]) -> bool:
    """Admit id-token:write only for the daily activity signing job.

    Workflow permissions stay contents:read. Exactly one job, hf-daily-refresh,
    may hold contents:read plus id-token:write so Sigstore can mint a keyless
    certificate. No other write grant is admitted.
    """
    if document.get("permissions") != {"contents": "read"}:
        return False
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return False
    writers = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            return False
        permission = job.get("permissions")
        if not isinstance(permission, dict):
            continue
        if any(access == "write" for access in permission.values()):
            writers.append((name, job, permission))
    if len(writers) != 1:
        return False
    name, _job, permission = writers[0]
    return (
        name == "hf-daily-refresh"
        and permission == {"contents": "read", "id-token": "write"}
    )


def hf_card_reconcile_oidc_scope(document: Mapping[str, Any]) -> bool:
    """Admit id-token:write only for the reviewed hf-card-reconcile apply job.

    Workflow top-level permissions stay contents:read. Exactly one job may hold
    id-token:write, and that job must be the apply job with contents:read plus
    actions:read for plan-receipt download. No other write grants are admitted.
    """
    if document.get("permissions") != {"contents": "read"}:
        return False
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return False
    writers = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            return False
        permission = job.get("permissions")
        if not isinstance(permission, dict):
            continue
        if any(access == "write" for access in permission.values()):
            writers.append((name, job, permission))
    if len(writers) != 1:
        return False
    name, job, permission = writers[0]
    if name != "apply":
        return False
    if permission != {"contents": "read", "actions": "read", "id-token": "write"}:
        return False
    if job.get("runs-on") != "ubuntu-latest":
        return False
    return True



SCORECARD_PUBLISH_GUARD = (
    "inputs.publish-results && "
    "github.repository_owner == 'szl-holdings' && "
    "github.event.repository.visibility == 'public' && "
    "toJSON(github.event.repository.fork) == 'false' && "
    "github.ref_protected && "
    "github.ref == format('refs/heads/{0}', github.event.repository.default_branch) && "
    "contains(fromJSON('[\"push\", \"schedule\", \"workflow_dispatch\"]'), github.event_name)"
)


def scorecard_reusable_publish_scope(document: Mapping[str, Any]) -> bool:
    """Admit id-token:write on the reusable Scorecard analysis and publish jobs.

    ossf/scorecard-action v2 requires id-token:write on the job that runs
    the action with publish_results enabled, so GitHub OIDC can sign results
    for api.scorecard.dev. Without it the action falls back to Sigstore
    device-code auth and hangs until the job timeout (measured on callers
    pinned to a9c3fac). The signed-publication isolation (#1083, #1104)
    splits publication into its own pinned job: analysis measures the repo
    and uploads the SARIF artifact with publish_results disabled, and only
    the publish job re-runs the pinned action with publish_results enabled
    behind the default-branch public-repository condition.

    Top-level permissions stay contents:read. Exactly three jobs may hold
    a write grant: analysis (contents+actions+id-token), publish
    (contents+actions+id-token), and the existing SARIF uploader
    (actions+contents+security-events). Only analysis and publish may hold
    id-token:write. The analysis job may use the existing repo_token input;
    the publish job admits no secret or token expression at all.
    The publish job must also run behind the exact reviewed
    default-branch public-repository guard (``SCORECARD_PUBLISH_GUARD``); a
    missing or mutated condition fails closed.
    """
    if document.get("permissions") != {"contents": "read"}:
        return False
    if references_credentials(document.get("env", {})):
        return False
    jobs = document.get("jobs")
    if not isinstance(jobs, dict) or set(jobs) != {
        "analysis",
        "publish",
        "code-scanning",
    }:
        return False
    analysis = jobs["analysis"]
    publish = jobs["publish"]
    uploader = jobs["code-scanning"]
    if not all(isinstance(item, dict) for item in (analysis, publish, uploader)):
        return False
    id_token_grant = {"contents": "read", "actions": "read", "id-token": "write"}
    if analysis.get("permissions") != id_token_grant:
        return False
    if publish.get("permissions") != id_token_grant:
        return False
    # The publish job runs only behind the reviewed default-branch public-
    # repository guard. A missing or mutated condition would hand the scoped
    # OIDC exemption to untrusted contexts, so the guard is pinned exactly
    # as parsed (YAML-folded to one line).
    if publish.get("if") != SCORECARD_PUBLISH_GUARD:
        return False
    if uploader.get("permissions") != {
        "actions": "read",
        "contents": "read",
        "security-events": "write",
    }:
        return False
    if set(analysis) - {"name", "runs-on", "permissions", "timeout-minutes", "steps"}:
        return False
    if set(publish) - {
        "name",
        "if",
        "needs",
        "runs-on",
        "timeout-minutes",
        "permissions",
        "steps",
    }:
        return False
    # The reviewed uploader shape has no job-level condition.
    if set(uploader) - {"name", "runs-on", "permissions", "needs", "timeout-minutes", "steps"}:
        return False
    for job in (analysis, publish, uploader):
        if job.get("runs-on") != "ubuntu-latest":
            return False
    # The only permitted credential expression is the analysis repo_token input.
    if references_credentials({k: v for k, v in analysis.items() if k != "steps"}):
        return False
    if references_credentials(publish) or references_credentials(uploader):
        return False
    analysis_steps = analysis.get("steps")
    expected_uses = (
        "step-security/harden-runner@a0aec960f8e7f7f2a0335a089fb53d28a4bedeab",
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "ossf/scorecard-action@23f22cd43608bae7a1f1fa2603d7314dee9538a5",
        "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
    )
    if not isinstance(analysis_steps, list) or len(analysis_steps) != 4:
        return False
    scorecard_inputs = None
    artifact_inputs = None
    for step, uses in zip(analysis_steps, expected_uses):
        if (
            not isinstance(step, dict)
            or set(step) - {"name", "uses", "with", "if"}
            or step.get("uses") != uses
        ):
            return False
        inputs = lowered_inputs(step.get("with"))
        if inputs is None:
            return False
        # Reject secret/token expressions on every analysis input except repo_token.
        screened = dict(inputs)
        if uses.startswith("ossf/scorecard-action@"):
            scorecard_inputs = inputs
            screened.pop("repo_token", None)
        if uses in UPLOAD_ARTIFACT_ACTIONS:
            artifact_inputs = inputs
        if references_credentials(screened) or references_credentials(
            {k: v for k, v in step.items() if k != "with"}
        ):
            return False
    if not scorecard_inputs or scorecard_inputs.get("publish_results") != "false":
        return False
    if scorecard_inputs.get("results_format") != "sarif" or scorecard_inputs.get("results_file") != "results.sarif":
        return False
    if scorecard_inputs.get("repo_token") not in (None, "${{ secrets.repo-token || github.token }}"):
        return False
    if set(scorecard_inputs) - {"results_file", "results_format", "publish_results", "repo_token", "file_mode"}:
        return False
    if artifact_inputs is None or artifact_inputs.get("name") != "scorecard-results":
        return False
    # The publish job repeats the pinned measure-and-sign steps with
    # publish_results enabled and no credential expression at all.
    publish_steps = publish.get("steps")
    expected_publish_uses = (
        "step-security/harden-runner@a0aec960f8e7f7f2a0335a089fb53d28a4bedeab",
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "ossf/scorecard-action@23f22cd43608bae7a1f1fa2603d7314dee9538a5",
    )
    if not isinstance(publish_steps, list) or len(publish_steps) != 3:
        return False
    publish_inputs = None
    for step, uses in zip(publish_steps, expected_publish_uses):
        if (
            not isinstance(step, dict)
            or set(step) - {"name", "uses", "with", "if"}
            or step.get("uses") != uses
        ):
            return False
        inputs = lowered_inputs(step.get("with"))
        if inputs is None:
            return False
        if uses.startswith("ossf/scorecard-action@"):
            publish_inputs = inputs
        if references_credentials(inputs) or references_credentials(
            {k: v for k, v in step.items() if k != "with"}
        ):
            return False
    if not publish_inputs or publish_inputs.get("publish_results") != "true":
        return False
    if publish_inputs.get("results_format") != "sarif" or publish_inputs.get("results_file") != "results.sarif":
        return False
    if set(publish_inputs) - {"results_file", "results_format", "publish_results"}:
        return False
    publish_needs = publish.get("needs")
    publish_needs = [publish_needs] if isinstance(publish_needs, str) else publish_needs
    if publish_needs != ["analysis"]:
        return False
    # Reuse the exact SARIF-uploader exemption shape.
    upload_steps = uploader.get("steps")
    if not isinstance(upload_steps, list) or len(upload_steps) != 2:
        return False
    step_inputs = []
    for step, action in zip(upload_steps, (DOWNLOAD_ARTIFACT_ACTION, UPLOAD_SARIF_ACTION)):
        if (
            not isinstance(step, dict)
            or set(step) - {"name", "uses", "with", "if"}
            or step.get("uses") != action
        ):
            return False
        inputs = lowered_inputs(step.get("with"))
        if inputs is None:
            return False
        step_inputs.append(inputs)
    download_inputs, upload_inputs = step_inputs
    if download_artifact_resource(download_inputs) is None or sarif_upload_resource(upload_inputs) is None:
        return False
    if download_inputs.get("name") != "scorecard-results":
        return False
    needs = uploader.get("needs")
    needs = [needs] if isinstance(needs, str) else needs
    return needs == ["analysis"]


def scoped_write_permissions(
    document: Mapping[str, Any], *, path: str = ""
) -> list[str]:
    """Write grants admitted only for exact reviewed signing/upload shapes.

    ``security-events: write`` is exempt from GITHUB_WRITE_PERMISSION_PRESENT
    only when it is the workflow's single write grant, held by one job whose
    permissions are exactly ``contents: read`` plus ``security-events: write``,
    whose steps are exactly the pinned same-run download-artifact read and then
    the pinned upload-sarif write with literal inputs, whose ``needs`` job
    uploads that artifact name, and where neither that job nor the workflow
    env references a token or secret. The reusable Scorecard workflow is a
    second exact shape: analysis may also hold ``id-token: write`` for
    publish_results OIDC, as checked by scorecard_reusable_publish_scope.
    Anything else returns no exemption.
    """
    if path == FORGE9_ATTESTOR and forge9_attestor_profile(document):
        return ["id-token:write"]
    if path == SCORECARD_REUSABLE and scorecard_reusable_publish_scope(document):
        return ["id-token:write", "security-events:write"]
    jobs = document.get("jobs")
    workflow_permissions = document.get("permissions")
    if not isinstance(jobs, dict) or not isinstance(workflow_permissions, dict):
        return []
    if any(access not in {"read", "none"} for access in workflow_permissions.values()):
        return []
    if references_credentials(document.get("env", {})):
        return []
    writers = []
    for job in jobs.values():
        if not isinstance(job, dict):
            return []
        permission = job.get("permissions")
        if permission == "write-all" or (
            isinstance(permission, dict) and "write" in permission.values()
        ):
            writers.append(job)
        elif permission is not None and permission != "read-all" and not isinstance(permission, dict):
            return []
    if len(writers) != 1:
        return []
    job = writers[0]
    # The historical Scorecard SARIF-only shape had no OIDC grant on
    # analysis but already carried actions:read for the uploader. Keep that
    # exemption narrowly scoped to this reusable workflow.
    legacy_scorecard_uploader = (
        path == SCORECARD_REUSABLE
        and isinstance(jobs.get("analysis"), dict)
        and jobs["analysis"].get("permissions")
        == {"contents": "read", "actions": "read"}
    )
    if job.get("permissions") != {"contents": "read", "security-events": "write"} and not (
        legacy_scorecard_uploader
        and job.get("permissions")
        == {"actions": "read", "contents": "read", "security-events": "write"}
    ):
        return []
    if set(job) - {"name", "runs-on", "permissions", "needs", "if", "timeout-minutes", "steps"}:
        return []
    if references_credentials(job):
        return []
    steps = job.get("steps")
    if not isinstance(steps, list) or len(steps) != 2:
        return []
    step_inputs = []
    for step, action in zip(steps, (DOWNLOAD_ARTIFACT_ACTION, UPLOAD_SARIF_ACTION)):
        if (
            not isinstance(step, dict)
            or set(step) - {"name", "uses", "with", "if"}
            or step.get("uses") != action
        ):
            return []
        inputs = lowered_inputs(step.get("with"))
        if inputs is None:
            return []
        step_inputs.append(inputs)
    download_inputs, upload_inputs = step_inputs
    if download_artifact_resource(download_inputs) is None or sarif_upload_resource(upload_inputs) is None:
        return []
    needs = job.get("needs")
    needs = [needs] if isinstance(needs, str) else needs
    if not isinstance(needs, list) or not needs or any(not isinstance(item, str) for item in needs):
        return []
    produced = False
    for producer_name in needs:
        producer = jobs.get(producer_name)
        if not isinstance(producer, dict) or producer is job:
            return []
        producer_steps = producer.get("steps")
        for step in producer_steps if isinstance(producer_steps, list) else []:
            if isinstance(step, dict) and step.get("uses") in UPLOAD_ARTIFACT_ACTIONS:
                inputs = lowered_inputs(step.get("with"))
                if inputs is not None and inputs.get("name") == download_inputs["name"]:
                    produced = True
    return ["security-events:write"] if produced else []


def run_blocks(source: str) -> list[tuple[int, str]]:
    document, lines = parse_workflow_yaml(source)
    blocks: list[tuple[int, str]] = []
    jobs = document.get("jobs", {})
    if not isinstance(jobs, dict):
        raise GateError("WORKFLOW_SHAPE_INVALID", "workflow jobs must be a mapping")
    for job_name, job in jobs.items():
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            continue
        for index, step in enumerate(job["steps"]):
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                location = ("jobs", job_name, "steps", index, "run")
                blocks.append((lines[location], step["run"]))
    return blocks


def runtime_tools_checkout(inputs: Mapping[str, str]) -> bool:
    return inputs == {"repository": "${{ job.workflow_repository }}", "ref": "${{ job.workflow_sha }}",
                      "path": "tools", "persist-credentials": "false", "fetch-depth": "1"}


def runtime_caller_checkout(inputs: Mapping[str, str]) -> bool:
    return inputs == {"repository": "szl-holdings/a11oy", "ref": "${{ github.sha }}",
                      "path": "caller", "persist-credentials": "false", "fetch-depth": "1"}


def seismic_caller_checkout(inputs: Mapping[str, str]) -> bool:
    return inputs == {"repository": "szl-holdings/szl-seismic-review", "ref": "${{ github.sha }}",
                      "path": "caller", "persist-credentials": "false", "fetch-depth": "1"}


def the_grid_caller_checkout(inputs: Mapping[str, str]) -> bool:
    return inputs == {"repository": "szl-holdings/The-grid", "ref": "${{ github.sha }}",
                      "path": "caller", "persist-credentials": "false", "fetch-depth": "1"}


def constellation_caller_checkout(inputs: Mapping[str, str]) -> bool:
    return inputs == {"repository": "szl-holdings/szl-receipt-constellation", "ref": "${{ github.sha }}",
                      "path": "caller", "persist-credentials": "false", "fetch-depth": "1"}


def seismic_publisher_profile(source: str, document: Mapping[str, Any]) -> bool:
    """Admit only the reviewed, exact-byte seismic publisher graph."""
    return (sha256_bytes(source.encode("utf-8")) == SEISMIC_PUBLISHER_DIGEST
            and isinstance(document.get("jobs"), dict)
            and set(document["jobs"]) == {"invocation", "hf-deploy", "exact-source-contract"}
            and document.get("permissions") == {"contents": "read"}
            and document.get("concurrency") == {
                "group": "hf-deploy-SZLHOLDINGS/szl-seismic-review", "cancel-in-progress": "false"}
            and document["jobs"]["hf-deploy"].get("if") == "${{ inputs.contract-only == false }}"
            and document["jobs"]["exact-source-contract"].get("if") == "${{ inputs.contract-only == true }}")


def seismic_contract_call(source: str, document: Mapping[str, Any]) -> bool:
    """The local witness is likewise pinned to its read-only exact bytes."""
    jobs = document.get("jobs")
    return (sha256_bytes(source.encode("utf-8")) == SEISMIC_WITNESS_DIGEST
            and isinstance(jobs, dict) and set(jobs) == {"seismic-publisher-exact-source-witness"}
            and isinstance(jobs["seismic-publisher-exact-source-witness"], dict)
            and jobs["seismic-publisher-exact-source-witness"].get("uses") == "./" + SEISMIC_PUBLISHER
            and jobs["seismic-publisher-exact-source-witness"].get("with") == {"contract-only": "true"}
            and jobs["seismic-publisher-exact-source-witness"].get("secrets") == {
                "HF_TOKEN": "${{ github.token }}"})


def the_grid_publisher_profile(source: str, document: Mapping[str, Any]) -> bool:
    """Admit only the reviewed, exact-byte The-grid publisher graph."""
    return (sha256_bytes(source.encode("utf-8")) == THE_GRID_PUBLISHER_DIGEST
            and isinstance(document.get("jobs"), dict)
            and set(document["jobs"]) == {"invocation", "hf-deploy", "exact-source-contract"}
            and document.get("permissions") == {"contents": "read"}
            and document.get("concurrency") == {
                "group": "hf-deploy-SZLHOLDINGS/the-grid", "cancel-in-progress": "false"}
            and document["jobs"]["hf-deploy"].get("if") == "${{ inputs.contract-only == false }}"
            and document["jobs"]["exact-source-contract"].get("if") == "${{ inputs.contract-only == true }}")


def the_grid_contract_call(source: str, document: Mapping[str, Any]) -> bool:
    """The local witness is pinned to its read-only exact bytes."""
    jobs = document.get("jobs")
    job_name = "the-grid-publisher-exact-source-witness"
    return (sha256_bytes(source.encode("utf-8")) == THE_GRID_WITNESS_DIGEST
            and isinstance(jobs, dict) and set(jobs) == {job_name}
            and isinstance(jobs[job_name], dict)
            and jobs[job_name].get("uses") == "./" + THE_GRID_PUBLISHER
            and jobs[job_name].get("with") == {"contract-only": "true"}
            and jobs[job_name].get("secrets") == {"HF_TOKEN": "${{ github.token }}"})


def constellation_publisher_profile(source: str, document: Mapping[str, Any]) -> bool:
    """Admit only the reviewed, exact-byte constellation publisher graph."""
    return (sha256_bytes(source.encode("utf-8")) == CONSTELLATION_PUBLISHER_DIGEST
            and isinstance(document.get("jobs"), dict)
            and set(document["jobs"]) == {"invocation", "hf-deploy", "exact-source-contract"}
            and document.get("permissions") == {"contents": "read"}
            and document.get("concurrency") == {
                "group": "hf-deploy-SZLHOLDINGS/szl-receipt-constellation", "cancel-in-progress": "false"}
            and document["jobs"]["hf-deploy"].get("if") == "${{ inputs.contract-only == false }}"
            and document["jobs"]["exact-source-contract"].get("if") == "${{ inputs.contract-only == true }}")


def constellation_contract_call(source: str, document: Mapping[str, Any]) -> bool:
    """The constellation local witness is pinned to its read-only exact bytes."""
    jobs = document.get("jobs")
    job_name = "constellation-publisher-exact-source-witness"
    return (sha256_bytes(source.encode("utf-8")) == CONSTELLATION_WITNESS_DIGEST
            and isinstance(jobs, dict) and set(jobs) == {job_name}
            and isinstance(jobs[job_name], dict)
            and jobs[job_name].get("uses") == "./" + CONSTELLATION_PUBLISHER
            and jobs[job_name].get("with") == {"contract-only": "true"}
            and jobs[job_name].get("secrets") == {"HF_TOKEN": "${{ github.token }}"})


def canonical_runtime_profile(document: Mapping[str, Any]) -> bool:
    """Recognize the bounded invocation graph, never a generic reusable workflow.

    The guard's exact bytes are checked separately by bind_declaration. Source
    review still covers shell/Python behavior; this function only discharges the
    previously unmodeled checkout and invocation boundaries.
    """
    if (set(document) != {"name", "on", "permissions", "concurrency", "jobs"}
            or not isinstance(document.get("on"), dict)
            or set(document["on"]) != {"workflow_call"}
            or document.get("permissions") != {"contents": "read"}):
        return False
    call = document["on"]["workflow_call"]
    if not isinstance(call, dict) or set(call) != {"inputs", "secrets"}:
        return False
    if not isinstance(call.get("inputs"), dict):
        return False
    for name in ("contract-only", "runtime-identity", "require-default-branch-tip"):
        value = call["inputs"].get(name, {})
        if not isinstance(value, dict) or value.get("type") != "boolean" or value.get("default") != "false":
            return False
    if call["secrets"] != {"HF_TOKEN": {"description": "HF write token with organization write access to the target Space.", "required": "true"}}:
        return False
    if document.get("concurrency") != {"group": "hf-deploy-SZLHOLDINGS/a11oy", "cancel-in-progress": "false"}:
        return False
    jobs = document.get("jobs", {})
    if not isinstance(jobs, dict) or set(jobs) != {"invocation", "hf-deploy", "runtime-attestation", "runtime-readback", "exact-source-contract"}:
        return False
    if any(not isinstance(job, dict) for job in jobs.values()):
        return False
    invocation = jobs["invocation"]
    if set(invocation) != {"name", "runs-on", "timeout-minutes", "permissions", "steps"}:
        return False
    if invocation["permissions"] != {"contents": "read"}:
        return False
    steps = invocation["steps"]
    if not isinstance(steps, list) or len(steps) != 2 or any(not isinstance(x, dict) for x in steps):
        return False
    checkout, guard = steps
    if (set(checkout) != {"name", "uses", "with"}
            or checkout["uses"] != "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
            or not runtime_tools_checkout(lowered_inputs(checkout["with"]) or {})):
        return False
    expected_env = {
        "WORKFLOW_REPOSITORY": "${{ job.workflow_repository }}", "WORKFLOW_SHA": "${{ job.workflow_sha }}",
        "CALLER_REPOSITORY": "${{ github.repository }}", "EVENT_SHA": "${{ github.sha }}",
        "EVENT_REF": "${{ github.ref }}", "EVENT_NAME": "${{ github.event_name }}",
        "EVENT_WORKFLOW_NAME": "${{ github.event.workflow_run.name || '' }}",
        "EVENT_WORKFLOW_PATH": "${{ github.event.workflow_run.path || '' }}",
        "EVENT_WORKFLOW_REPOSITORY": "${{ github.event.workflow_run.repository.full_name || '' }}",
        "EVENT_WORKFLOW_EVENT": "${{ github.event.workflow_run.event || '' }}",
        "EVENT_WORKFLOW_CONCLUSION": "${{ github.event.workflow_run.conclusion || '' }}",
        "EVENT_WORKFLOW_HEAD_SHA": "${{ github.event.workflow_run.head_sha || '' }}",
        "CONTRACT_ONLY": "${{ inputs.contract-only }}", "RUNTIME_IDENTITY": "${{ inputs.runtime-identity }}",
        "HF_REPO": "${{ inputs.hf-repo }}", "DEPLOY_REF": "${{ inputs.ref }}",
        "REQUIRE_TIP": "${{ inputs.require-default-branch-tip }}", "DOCKERFILE": "${{ inputs.dockerfile-path }}",
        "SOURCE_REVISION_FILE": "${{ inputs.source-revision-file }}",
        "SOURCE_VARIABLE": "${{ inputs.source-revision-variable }}", "SOURCE_PROBE": "${{ inputs.source-revision-probe-path }}",
        "INCLUDE_README": "${{ inputs.include-readme }}", "PRUNE": "${{ inputs.prune }}",
        "RESTART": "${{ inputs.restart-space }}", "WAIT_RUNNING": "${{ inputs.wait-running }}",
        "RELEASE_MANIFEST_FILE": "${{ inputs.release-manifest-file }}",
        "RELEASE_SERVED_ARTIFACT": "${{ inputs.release-served-artifact }}",
        "RELEASE_API_CONTRACT": "${{ inputs.release-api-contract }}",
        "RELEASE_MODEL_IDENTITY_ARGS": "${{ inputs.release-model-identity-args }}",
    }
    if (set(guard) != {"name", "env", "run"} or guard["env"] != expected_env
            or guard["run"] != "python3 -I -P tools/.github/scripts/hf_runtime_publish_contract.py"):
        return False
    for name, needs, condition in (
        ("hf-deploy", "invocation", "false"),
        ("runtime-attestation", "hf-deploy", "false"),
        ("runtime-readback", ["hf-deploy", "runtime-attestation"], "false"),
        ("exact-source-contract", "invocation", "true"),
    ):
        job = jobs[name]
        if job.get("needs") != needs or job.get("if") != "${{ inputs.contract-only == " + condition + " }}":
            return False
        expected_permissions = {"contents": "read"}
        if name == "runtime-attestation":
            expected_permissions.update({"id-token": "write", "attestations": "write"})
        if job.get("permissions") != expected_permissions or job.get("continue-on-error") not in (None, "false"):
            return False
    witness = jobs["exact-source-contract"]
    if set(witness) != {"name", "needs", "if", "permissions", "runs-on", "timeout-minutes", "steps"}:
        return False
    witness_steps = witness.get("steps")
    if (not isinstance(witness_steps, list) or len(witness_steps) != 2
            or any(not isinstance(step, dict) for step in witness_steps)):
        return False
    witness_checkout, witness_run = witness_steps
    if (set(witness_checkout) != {"name", "uses", "with"}
            or witness_checkout.get("uses") != "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
            or not runtime_tools_checkout(lowered_inputs(witness_checkout.get("with")) or {})):
        return False
    if (set(witness_run) != {"name", "shell", "env", "run"} or witness_run.get("shell") != "bash"
            or witness_run.get("env") != {
                "WORKFLOW_REPOSITORY": "${{ job.workflow_repository }}",
                "EXPECTED_WORKFLOW_SHA": "${{ job.workflow_sha }}", "EXPECTED_EVENT_SHA": "${{ github.sha }}"}
            or sha256_bytes(str(witness_run.get("run", "")).encode()) != RUNTIME_WITNESS_RUN_DIGEST):
        return False
    # No caller bytes are execution dependencies. This sole read is mounted at
    # caller/, while all admitted executable/lock paths resolve under tools/.
    caller_reads = [step for step in jobs["hf-deploy"].get("steps", [])
                    if isinstance(step, dict) and runtime_caller_checkout(lowered_inputs(step.get("with")) or {})]
    input_producers = [step for step in jobs["hf-deploy"].get("steps", [])
                       if isinstance(step, dict) and step.get("uses") in UPLOAD_ARTIFACT_ACTIONS
                       and lowered_inputs(step.get("with")) == {
                           "name": RUNTIME_INPUTS_ARTIFACT,
                           "path": "hf-deploy-manifest.json\nhf-source-binding-bind.json\n",
                           "if-no-files-found": "error", "retention-days": "90"}]
    input_consumers = [step for step in jobs["runtime-readback"].get("steps", [])
                       if isinstance(step, dict) and step.get("uses") == DOWNLOAD_ARTIFACT_ACTION
                       and set(step) == {"name", "uses", "with"}
                       and lowered_inputs(step.get("with")) == {"name": RUNTIME_INPUTS_ARTIFACT}]
    required_files = "test -s hf-deploy-manifest.json\ntest -s hf-source-binding-bind.json\n"
    for job_name in ("hf-deploy", "runtime-readback"):
        if not any(isinstance(step, dict) and set(step) == {"name", "run"}
                   and step.get("run") == required_files for step in jobs[job_name].get("steps", [])):
            return False
    return len(caller_reads) == len(input_producers) == len(input_consumers) == 1


def runtime_signing_job(document: Mapping[str, Any]) -> bool:
    if not canonical_runtime_profile(document):
        return False
    job = document["jobs"]["runtime-attestation"]
    if set(job) != {"name", "needs", "if", "runs-on", "timeout-minutes", "permissions", "steps"}:
        return False
    if references_credentials(job) or references_credentials(document.get("env", {})):
        return False
    steps = job["steps"]
    if not isinstance(steps, list) or len(steps) != 2:
        return False
    for step, action, inputs in zip(steps, (DOWNLOAD_ARTIFACT_ACTION, ATTEST_ACTION),
            ({"name": RUNTIME_BINDING_ARTIFACT}, {"subject-path": "hf-runtime-binding.json"})):
        if (not isinstance(step, dict) or set(step) != {"name", "uses", "with"}
                or step.get("uses") != action or lowered_inputs(step.get("with")) != inputs):
            return False
    producers = document["jobs"]["hf-deploy"].get("steps", [])
    return sum(isinstance(step, dict) and step.get("uses") in UPLOAD_ARTIFACT_ACTIONS
               and lowered_inputs(step.get("with")) == {
                   "name": RUNTIME_BINDING_ARTIFACT, "path": "hf-runtime-binding.json",
                   "if-no-files-found": "error", "retention-days": "90"}
               for step in producers) == 1


def runtime_contract_call(document: Mapping[str, Any]) -> bool:
    jobs = document.get("jobs", {})
    if (not isinstance(jobs, dict) or set(document) != {"name", "on", "permissions", "jobs"}
            or document.get("on") != {"push": ""}
            or document.get("permissions") != {"contents": "read"}
            or set(jobs) != {"reusable-publisher-exact-source-witness"}):
        return False
    job = jobs["reusable-publisher-exact-source-witness"]
    return (isinstance(job, dict) and set(job) == {"name", "permissions", "uses", "with", "secrets"}
            and job["uses"] == "./" + RUNTIME_PUBLISHER
            and job["with"] == {"contract-only": "true"}
            and job["secrets"] == {"HF_TOKEN": "${{ github.token }}"}
            and job["permissions"] == {"contents": "read", "id-token": "write", "attestations": "write"})


def runtime_artifact_resource(path: str, name: str, *, read: bool = False) -> str | None:
    if (path == ".github/workflows/finalize-hf-adaptive-theatre-v3.yml" and not read
            and name == "hf-adaptive-theatre-v3-final-${{ github.run_id }}-${{ github.run_attempt }}"):
        return "github:actions:artifact:hf-adaptive-theatre-v3-final"
    if path == RUNTIME_PUBLISHER and name in {RUNTIME_BINDING_ARTIFACT, RUNTIME_INPUTS_ARTIFACT}:
        return "github:repository:szl-holdings/a11oy:artifact:" + name.split("-${{", 1)[0] + (":same-run-read" if read else "")
    if path == SEISMIC_PUBLISHER and name == SEISMIC_EVIDENCE_ARTIFACT and not read:
        return "github:repository:szl-holdings/szl-seismic-review:artifact:hf-deploy-evidence"
    if path == THE_GRID_PUBLISHER and name == THE_GRID_EVIDENCE_ARTIFACT and not read:
        return "github:repository:szl-holdings/The-grid:artifact:hf-deploy-evidence"
    if path == CONSTELLATION_PUBLISHER and name == CONSTELLATION_EVIDENCE_ARTIFACT and not read:
        return "github:repository:szl-holdings/szl-receipt-constellation:artifact:hf-deploy-evidence"
    if path == ".github/workflows/hf-public-smoke-contract.yml" and name in {
        "hf-public-smoke-py311-${{ github.run_id }}-${{ github.run_attempt }}",
        "hf-public-smoke-py312-${{ github.run_id }}-${{ github.run_attempt }}",
    } and not read:
        return "github:actions:artifact:" + name.split("-${{", 1)[0]
    return None


def workflow_dependencies(source: str, *, path: str = "") -> list[str]:
    clean = uncommented_yaml(source)
    runtime_profile = False
    contract_call = False
    seismic_profile = False
    seismic_call = False
    the_grid_profile = False
    the_grid_call = False
    constellation_profile = False
    constellation_call = False
    try:
        document, _lines = parse_workflow_yaml(source)
        clean += "\n" + "\n".join(workflow_scalar_values(document))
        runtime_profile = path == RUNTIME_PUBLISHER and canonical_runtime_profile(document)
        contract_call = path == RUNTIME_WITNESS and runtime_contract_call(document)
        seismic_profile = path == SEISMIC_PUBLISHER and seismic_publisher_profile(source, document)
        seismic_call = path == SEISMIC_WITNESS and seismic_contract_call(source, document)
        the_grid_profile = path == THE_GRID_PUBLISHER and the_grid_publisher_profile(source, document)
        the_grid_call = path == THE_GRID_WITNESS and the_grid_contract_call(source, document)
        constellation_profile = path == CONSTELLATION_PUBLISHER and constellation_publisher_profile(source, document)
        constellation_call = path == CONSTELLATION_WITNESS and constellation_contract_call(source, document)
    except GateError:
        # A malformed workflow still fails analysis; retain discoverable raw paths.
        pass
    dependencies: set[str] = set()
    for match in LOCAL_PATH.finditer(clean):
        spelling = match.group(1)
        # A leading ./ is GitHub's explicit repository-local uses syntax.
        # The policy and receipt still use one canonical Git-tree path.
        dependency = spelling[2:] if spelling.startswith("./") else spelling
        if (runtime_profile or seismic_profile or the_grid_profile or constellation_profile) and dependency.startswith("tools/") and (
            dependency[6:] in RUNTIME_TOOLS or dependency[6:] in SEISMIC_TOOLS
            or dependency[6:] in THE_GRID_TOOLS or dependency[6:] in CONSTELLATION_TOOLS
        ):
            dependency = dependency[6:]
        dependencies.add(safe_repo_path(dependency))
    if path == LIFECYCLE_WORKFLOW and LIFECYCLE_LOCK in clean:
        dependencies.add(LIFECYCLE_LOCK)
    if runtime_profile:
        dependencies.update(RUNTIME_TOOLS)
    if seismic_profile:
        dependencies.update(SEISMIC_TOOLS)
    if contract_call:
        dependencies.update({RUNTIME_PUBLISHER, RUNTIME_VALIDATOR})
    if seismic_call:
        dependencies.update({SEISMIC_PUBLISHER, SEISMIC_VALIDATOR})
    if the_grid_profile:
        dependencies.update(THE_GRID_TOOLS)
    if the_grid_call:
        dependencies.update({THE_GRID_PUBLISHER, THE_GRID_VALIDATOR})
    if constellation_profile:
        dependencies.update(CONSTELLATION_TOOLS)
    if constellation_call:
        dependencies.update({CONSTELLATION_PUBLISHER, CONSTELLATION_VALIDATOR})
    return sorted(dependencies)


def dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def literal_command(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        values: list[str] = []
        for item in node.elts:
            if not isinstance(item, ast.Constant) or not isinstance(item.value, str):
                return None
            values.append(item.value)
        return " ".join(values)
    return None


def shell_effects(
    source: str, *, path: str, line_offset: int = 0
) -> tuple[list[RawEffect], list[UnknownEffect]]:
    effects: list[RawEffect] = []
    unknowns: list[UnknownEffect] = []
    for relative_line, raw_line in enumerate(source.splitlines(), start=1):
        line_no = line_offset + relative_line
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # The recognized sinks below enrich review evidence. A shell command
        # cannot earn ALLOW merely because no known sink pattern matched it:
        # aliases, functions, sourced scripts, CLI subcommands, and shell
        # composition can all hide outbound mutations.
        if stripped not in {"true", ":", "set -euo pipefail"}:
            unknowns.append(
                UnknownEffect("SHELL_COMMAND_UNCLASSIFIED", path, line_no)
            )
        if re.search(
            r"\b(eval|Invoke-Expression|source|dotnet-script)\b|^\s*\.\s+\S",
            stripped,
            re.I,
        ):
            unknowns.append(UnknownEffect("DYNAMIC_EXECUTION", path, line_no))
        if re.search(
            r"(\$\(|\$\{|\$[A-Za-z_]|\x60|base64|\\$|"
            r"\|\s*(?:bash|sh|python|gh|curl))",
            stripped,
        ):
            unknowns.append(UnknownEffect("SHELL_COMPOSITION_UNKNOWN", path, line_no))
        if re.search(r"\b(python3?|node)\s+-[ce]\b", stripped):
            unknowns.append(UnknownEffect("INLINE_DYNAMIC_CODE", path, line_no))

        if re.search(r"\bcurl(?:\.exe)?\b", stripped, re.I):
            unknowns.append(UnknownEffect("HTTP_TARGET_UNRESOLVED", path, line_no))
            explicit = re.search(
                r"(?:^|\s)(?:-X|--request)(?:=|\s+)([^\s\\]+)", stripped
            )
            if explicit:
                method = explicit.group(1).strip("'\"").upper()
                if "$" in method or not re.fullmatch(r"[A-Z]+", method):
                    unknowns.append(UnknownEffect("CURL_DYNAMIC_METHOD", path, line_no))
                elif method in MUTATING_HTTP_VERBS:
                    effects.append(
                        RawEffect(
                            f"http.{method.lower()}", "external-write", path, line_no
                        )
                    )
            elif re.search(
                r"(?:^|\s)(?:-d|--data|--data-raw|--form|-F|-T|--upload-file)(?:=|\s)",
                stripped,
            ):
                effects.append(RawEffect("http.post", "external-write", path, line_no))

        if re.search(r"\bgh\s+api\b", stripped):
            unknowns.append(UnknownEffect("GITHUB_TARGET_UNRESOLVED", path, line_no))
            explicit = re.search(
                r"(?:^|\s)(?:-X|--method)(?:=|\s+)([^\s\\]+)", stripped
            )
            if explicit:
                method = explicit.group(1).strip("'\"").upper()
                if "$" in method or not re.fullmatch(r"[A-Z]+", method):
                    unknowns.append(
                        UnknownEffect("GH_API_DYNAMIC_METHOD", path, line_no)
                    )
                elif method in MUTATING_HTTP_VERBS:
                    sink = f"github.api.{method.lower()}"
                    if method == "DELETE" and re.search(
                        r'''(?:^|[\s"'])(?:(?:https://api\.github\.com)?/(?:'''
                        r'''repos/(?:\$\{?GITHUB_REPOSITORY\}?|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/)?'''
                        r'''installation/token|repos/(?:\$\{?GITHUB_REPOSITORY\}?|'''
                        r'''[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/installation/token)(?:[\s"']|$)''',
                        stripped,
                    ):
                        sink = "github.app.installation_token.revoke"
                    effects.append(RawEffect(sink, "external-write", path, line_no))
            elif re.search(
                r"(?:^|\s)(?:-f|-F|--field|--raw-field)(?:=|\s)", stripped
            ):
                effects.append(
                    RawEffect("github.api.post", "external-write", path, line_no)
                )

        if re.search(r"\bgit\b[^\n]*\bpush\b", stripped):
            unknowns.append(UnknownEffect("GIT_REMOTE_UNRESOLVED", path, line_no))
            effects.append(
                RawEffect("git.remote.push", "external-write", path, line_no)
            )
        if re.search(
            r"\b(?:gh\s+(?:issue|secret|variable|workflow|repo|pr|release)|"
            r"docker\s+push|npm\s+publish|"
            r"(?:hf|huggingface-cli)\s+upload|"
            r"(?:wrangler|vercel)\s+deploy|"
            r"Invoke-(?:RestMethod|WebRequest))\b",
            stripped,
            re.I,
        ):
            unknowns.append(UnknownEffect("EXTERNAL_TARGET_UNRESOLVED", path, line_no))
        command_sinks = (
            (r"(^|\s)docker\s+push\b", "registry.container.push"),
            (r"(^|\s)npm\s+publish\b", "registry.npm.publish"),
            (r"(^|\s)(?:hf|huggingface-cli)\s+upload\b", "huggingface.upload"),
            (r"(^|\s)gh\s+pr\s+merge\b", "github.pull_request.merge"),
            (r"(^|\s)gh\s+release\s+create\b", "github.release.create"),
            (r"(^|\s)(?:wrangler|vercel)\s+deploy\b", "provider.deploy"),
        )
        for pattern, sink in command_sinks:
            if re.search(pattern, stripped):
                effects.append(RawEffect(sink, "external-write", path, line_no))
    return effects, unknowns


def python_effects(
    source: str, *, path: str, line_offset: int = 0
) -> tuple[list[RawEffect], list[UnknownEffect]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [], [
            UnknownEffect("PYTHON_SYNTAX_UNKNOWN", path, max(1, line_offset + 1))
        ]
    effects: list[RawEffect] = []
    unknowns: list[UnknownEffect] = []
    if tree.body:
        # The AST recognizers below are evidence extractors, not a complete
        # Python effects proof. Imports, descriptors, aliases, and standard
        # library process APIs can all execute arbitrary behavior.
        unknowns.append(
            UnknownEffect("PYTHON_SOURCE_REVIEW_REQUIRED", path, line_offset + 1)
        )
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                imports[item.asname or item.name.split(".")[0]] = item.name
                if item.name.split(".")[0] not in {
                    "ast", "collections", "datetime", "hashlib", "json", "os",
                    "pathlib", "re", "subprocess", "sys", "tempfile", "typing",
                    "unittest",
                }:
                    unknowns.append(
                        UnknownEffect(
                            "PYTHON_IMPORT_UNRESOLVED",
                            path,
                            line_offset + getattr(node, "lineno", 1),
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for item in node.names:
                imports[item.asname or item.name] = f"{module}.{item.name}"
            if module.split(".")[0] not in {
                "ast", "collections", "datetime", "hashlib", "json", "os",
                "pathlib", "re", "subprocess", "sys", "tempfile", "typing",
                "unittest",
            }:
                unknowns.append(
                    UnknownEffect(
                        "PYTHON_IMPORT_UNRESOLVED",
                        path,
                        line_offset + getattr(node, "lineno", 1),
                    )
                )
        else:
            continue
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = dotted_name(node.func)
        first, separator, remainder = name.partition(".")
        if first in imports:
            name = imports[first] + (separator + remainder if separator else "")
        tail = name.rsplit(".", 1)[-1]
        line_no = line_offset + getattr(node, "lineno", 1)
        if tail in PYTHON_MUTATORS:
            unknowns.append(
                UnknownEffect("SDK_TARGET_UNRESOLVED", path, line_no)
            )
            effects.append(
                RawEffect(PYTHON_MUTATORS[tail], "external-write", path, line_no)
            )
        if name in {
            "eval", "exec", "compile", "os.system", "getattr",
            "__import__", "importlib.import_module",
        }:
            unknowns.append(UnknownEffect("PYTHON_DYNAMIC_EXECUTION", path, line_no))
        if re.fullmatch(r"(?:requests|httpx)\.(post|put|patch|delete|request)", name):
            unknowns.append(UnknownEffect("HTTP_TARGET_UNRESOLVED", path, line_no))
            verb = name.rsplit(".", 1)[-1]
            if verb != "request":
                effects.append(
                    RawEffect(f"http.{verb}", "external-write", path, line_no)
                )
        elif re.search(r"(?:^|\.)(?:post|put|patch|delete|request)\Z", name):
            unknowns.append(UnknownEffect("PYTHON_CLIENT_UNRESOLVED", path, line_no))
        if tail == "Request" and name.endswith(("urllib.request.Request", "Request")):
            unknowns.append(UnknownEffect("HTTP_TARGET_UNRESOLVED", path, line_no))
            method_node: ast.AST | None = None
            has_data = False
            for keyword in node.keywords:
                if keyword.arg == "method":
                    method_node = keyword.value
                elif keyword.arg == "data":
                    has_data = True
            if method_node is None and has_data:
                effects.append(
                    RawEffect("http.post", "external-write", path, line_no)
                )
            elif (
                isinstance(method_node, ast.Constant)
                and isinstance(method_node.value, str)
            ):
                method = method_node.value.upper()
                if method in MUTATING_HTTP_VERBS:
                    effects.append(
                        RawEffect(
                            f"http.{method.lower()}",
                            "external-write",
                            path,
                            line_no,
                        )
                    )
            elif method_node is not None:
                unknowns.append(
                    UnknownEffect("PYTHON_DYNAMIC_HTTP_METHOD", path, line_no)
                )
        if name in {
            "subprocess.run",
            "subprocess.call",
            "subprocess.check_call",
            "subprocess.check_output",
            "subprocess.Popen",
            "asyncio.create_subprocess_exec",
            "asyncio.create_subprocess_shell",
        }:
            command = literal_command(node.args[0]) if node.args else None
            if command is None:
                unknowns.append(
                    UnknownEffect("PYTHON_DYNAMIC_SUBPROCESS", path, line_no)
                )
            else:
                nested_effects, nested_unknowns = shell_effects(
                    command, path=path, line_offset=line_no - 1
                )
                effects.extend(nested_effects)
                unknowns.extend(nested_unknowns)
    return effects, unknowns


def inline_python_blocks(
    source: str, *, path: str, start_line: int
) -> tuple[list[RawEffect], list[UnknownEffect]]:
    lines = source.splitlines()
    effects: list[RawEffect] = []
    unknowns: list[UnknownEffect] = []
    index = 0
    while index < len(lines):
        match = re.search(
            r"\bpython3?\s+(?:-I\s+)?(?:-\s+)?<<-?['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?",
            lines[index],
        )
        if not match:
            index += 1
            continue
        marker = match.group(1)
        body_start = index + 1
        index += 1
        body: list[str] = []
        while index < len(lines) and lines[index].strip() != marker:
            body.append(lines[index])
            index += 1
        if index >= len(lines):
            unknowns.append(
                UnknownEffect(
                    "UNTERMINATED_PYTHON_HEREDOC", path, start_line + body_start
                )
            )
            break
        nested_effects, nested_unknowns = python_effects(
            "\n".join(body),
            path=path,
            line_offset=start_line + body_start - 1,
        )
        effects.extend(nested_effects)
        unknowns.extend(nested_unknowns)
        index += 1
    return effects, unknowns


def lifecycle_runtime_output_reviewed(
    source: str, path: str, document: Mapping[str, Any], block: str
) -> bool:
    """Recognize one pinned producer and consumer; other run expressions still deny."""
    if path != LIFECYCLE_WORKFLOW or sha256_bytes(source.encode("utf-8")) not in LIFECYCLE_WORKFLOW_SHA256S:
        return False
    if GITHUB_EXPRESSION.findall(block) != [" steps.runtime.outputs.python "] or (
        '"${{ steps.runtime.outputs.python }}" -I -P' not in block
    ):
        return False
    jobs = document.get("jobs", {})
    steps = jobs.get("reconcile", {}).get("steps", []) if isinstance(jobs, dict) else []
    producers = [step for step in steps if isinstance(step, dict) and step.get("id") == "runtime"]
    if len(producers) != 1:
        return False
    producer = producers[0]
    run = producer.get("run")
    return (
        set(producer) == {"name", "id", "shell", "run"}
        and producer["shell"] == "bash"
        and isinstance(run, str)
        and not GITHUB_EXPRESSION.search(run)
        and run.count('VENV="$RUNNER_TEMP/hf-space-lifecycle-venv"') == 1
        and run.count('python3 -m venv "$VENV"') == 1
        and run.count('echo "python=$VENV/bin/python" >> "$GITHUB_OUTPUT"') == 1
        and run.count("VENV=") == 1
        and run.count("$GITHUB_OUTPUT") == 1
    )


def analyze_workflow_source(source: str, *, path: str) -> dict[str, Any]:
    effects: list[RawEffect] = []
    unknowns: list[UnknownEffect] = []
    try:
        document, lines = parse_workflow_yaml(source)
        triggers = workflow_triggers(source)
    except GateError as exc:
        return {
            "triggers": [], "permissions": [], "credentials": [],
            "dependencies": workflow_dependencies(source, path=path),
            "controls": {key: False for key in (
                "contents_read", "no_explicit_secrets", "concurrency",
                "protected_ref", "exact_sha", "expected_before", "readback",
            )},
            "effects": [], "unknowns": [UnknownEffect(exc.code, path, 1)],
        }
    permissions, permission_unknowns = parsed_workflow_permissions(document, path=path)
    unknowns.extend(permission_unknowns)
    scalar_values = workflow_scalar_values(document)
    credentials: set[str] = set()
    explicit_credentials = False
    for scalar in scalar_values:
        expressions = list(GITHUB_EXPRESSION.finditer(scalar))
        if scalar.count("$" + "{{") != len(expressions):
            unknowns.append(UnknownEffect("WORKFLOW_SHAPE_INVALID", path, 1))
        for expression in expressions:
            value = expression.group(1)
            if re.search(r"\bsecrets\b", value, re.I):
                explicit_credentials = True
                names = SECRET_REFERENCE.findall(value) + SECRET_INDEX_REFERENCE.findall(value)
                credentials.update(names)
                unknowns.append(UnknownEffect("SECRET_EXPRESSION_REVIEW_REQUIRED", path, 1))
                if len(re.findall(r"\bsecrets\b", value, re.I)) != len(names):
                    unknowns.append(UnknownEffect("SECRET_NAME_UNRESOLVED", path, 1))
            token_reference = re.search(
                r"\bgithub\s*(?:\.\s*token\b|\[\s*['\"]token['\"]\s*\])", value, re.I
            )
            github_aggregate = re.search(r"\btoJSON\s*\(\s*github\s*\)", value, re.I)
            if token_reference or github_aggregate:
                explicit_credentials = True
                credentials.add("GITHUB_TOKEN")
                unknowns.append(UnknownEffect("SECRET_EXPRESSION_REVIEW_REQUIRED", path, 1))
            github_indexes = re.findall(r"\bgithub\s*\[", value, re.I)
            literal_github_indexes = re.findall(
                r"\bgithub\s*\[\s*['\"][A-Za-z_][A-Za-z0-9_]*['\"]\s*\]", value, re.I
            )
            if len(github_indexes) != len(literal_github_indexes):
                explicit_credentials = True
                unknowns.append(UnknownEffect("SECRET_NAME_UNRESOLVED", path, 1))

    def unknown(code: str, location: tuple[Any, ...]) -> None:
        unknowns.append(UnknownEffect(code, path, lines.get(location, 1)))

    if set(document) - {
        "name", "run-name", "on", "permissions", "env", "defaults",
        "concurrency", "jobs",
    }:
        unknown("WORKFLOW_SHAPE_INVALID", ())
    if "defaults" in document:
        unknown("WORKFLOW_DEFAULTS_UNSUPPORTED", ("defaults",))
    if "env" in document:
        unknown("WORKFLOW_ENVIRONMENT_REVIEW_REQUIRED", ("env",))
    dependencies = workflow_dependencies(source, path=path)
    blocks: list[tuple[int, str, str]] = []
    runtime_profile = path == RUNTIME_PUBLISHER and canonical_runtime_profile(document)
    runtime_signing = runtime_profile and runtime_signing_job(document)
    contract_call = path == RUNTIME_WITNESS and runtime_contract_call(document)
    seismic_profile = path == SEISMIC_PUBLISHER and seismic_publisher_profile(source, document)
    seismic_call = path == SEISMIC_WITNESS and seismic_contract_call(source, document)
    forge9_attestor = path == FORGE9_ATTESTOR and forge9_attestor_profile(document)
    the_grid_profile = path == THE_GRID_PUBLISHER and the_grid_publisher_profile(source, document)
    the_grid_call = path == THE_GRID_WITNESS and the_grid_contract_call(source, document)
    constellation_profile = path == CONSTELLATION_PUBLISHER and constellation_publisher_profile(source, document)
    constellation_call = path == CONSTELLATION_WITNESS and constellation_contract_call(source, document)
    if path == RUNTIME_PUBLISHER and not (runtime_profile and runtime_signing):
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == RUNTIME_WITNESS and not contract_call:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == SEISMIC_PUBLISHER and not seismic_profile:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == SEISMIC_WITNESS and not seismic_call:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == THE_GRID_PUBLISHER and not the_grid_profile:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == THE_GRID_WITNESS and not the_grid_call:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == CONSTELLATION_PUBLISHER and not constellation_profile:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    if path == CONSTELLATION_WITNESS and not constellation_call:
        unknown("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", ())
    jobs = document.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        unknown("WORKFLOW_SHAPE_INVALID", ("jobs",))
        jobs = {}
    blocks: list[tuple[int, str]] = []
    for job_name, job in jobs.items():
        location = ("jobs", job_name)
        if not isinstance(job, dict):
            unknown("WORKFLOW_SHAPE_INVALID", location)
            continue
        if set(job) - {
            "name", "runs-on", "permissions", "needs", "if", "env", "defaults",
            "strategy", "timeout-minutes", "continue-on-error", "container",
            "services", "outputs", "environment", "concurrency", "steps",
            "uses", "with", "secrets",
        }:
            unknown("WORKFLOW_SHAPE_INVALID", location)
        for key in ("container", "services"):
            if key in job:
                unknown("CONTAINER_EXECUTION_UNSUPPORTED", (*location, key))
        if "strategy" in job:
            unknown("WORKFLOW_FANOUT_UNSUPPORTED", (*location, "strategy"))
        if "defaults" in job:
            unknown("WORKFLOW_DEFAULTS_UNSUPPORTED", (*location, "defaults"))
        if "env" in job:
            unknown("WORKFLOW_ENVIRONMENT_REVIEW_REQUIRED", (*location, "env"))
        if "uses" in job:
            if contract_call or seismic_call or the_grid_call or constellation_call:
                # This exact caller delegates grants to a same-source callee,
                # whose typed contract-only graph is validated by the binder.
                # Only two credential-free contents reads are reachable.
                for _ in range(2):
                    effects.append(RawEffect("github.contents.checkout", "read", path,
                        lines[(*location, "uses")], "github:repository:szl-holdings/.github:contents"))
                continue
            unknown("REUSABLE_WORKFLOW_UNSUPPORTED", (*location, "uses"))
            if "secrets" in job:
                explicit_credentials = True
                unknown("SECRET_NAME_UNRESOLVED", (*location, "secrets"))
            continue
        if job.get("runs-on") not in ("ubuntu-latest", "ubuntu-24.04", "ubuntu-22.04"):
            unknown("RUNNER_SELECTION_UNSUPPORTED", (*location, "runs-on"))
        steps = job.get("steps")
        if not isinstance(steps, list) or not steps:
            unknown("WORKFLOW_SHAPE_INVALID", (*location, "steps"))
            continue
        for index, step in enumerate(steps):
            step_location = (*location, "steps", index)
            if not isinstance(step, dict) or bool("uses" in step) == bool("run" in step):
                unknown("WORKFLOW_SHAPE_INVALID", step_location)
                continue
            if set(step) - {
                "id", "if", "name", "uses", "run", "working-directory", "shell",
                "with", "env", "continue-on-error", "timeout-minutes",
            }:
                unknown("WORKFLOW_SHAPE_INVALID", step_location)
            if "env" in step:
                unknown("WORKFLOW_ENVIRONMENT_REVIEW_REQUIRED", (*step_location, "env"))
            if "working-directory" in step:
                unknown("WORKING_DIRECTORY_UNSUPPORTED", (*step_location, "working-directory"))
            if step.get("shell", "bash") not in {"bash", "python"}:
                unknown("SHELL_SELECTION_UNSUPPORTED", (*step_location, "shell"))
            if "uses" in step:
                action = step["uses"]
                if not isinstance(action, str):
                    unknown("WORKFLOW_SHAPE_INVALID", (*step_location, "uses"))
                    continue
                inputs = step.get("with", {})
                if not isinstance(inputs, dict) or any(not isinstance(v, str) for v in inputs.values()):
                    unknown("WORKFLOW_SHAPE_INVALID", (*step_location, "with"))
                    continue
                if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", key) for key in inputs):
                    unknown("WORKFLOW_SHAPE_INVALID", (*step_location, "with"))
                    continue
                # Runner input environment names and toolkit getInput lookups
                # are case-insensitive; retain the same semantic authority.
                normalized_inputs = {key.lower(): value for key, value in inputs.items()}
                if len(normalized_inputs) != len(inputs):
                    unknown("WORKFLOW_SHAPE_INVALID", (*step_location, "with"))
                    continue
                inputs = normalized_inputs
                if inputs:
                    unknown("ACTION_INPUTS_REVIEW_REQUIRED", (*step_location, "with"))
                if action.startswith("./"):
                    unknown("LOCAL_ACTION_UNSUPPORTED", (*step_location, "uses"))
                elif action == ATTEST_ACTION and runtime_signing and job_name == "runtime-attestation":
                    # Exact wrapper + transitive actions/attest closure, with
                    # no registry, predicate, token or alternate subject input.
                    for sink, access, resource in (
                        ("github.oidc.issue", "external-write", "github:repository:szl-holdings/a11oy:oidc:runtime-source"),
                        ("sigstore.certificate.issue", "external-write", "sigstore:public:fulcio:szl-holdings/a11oy:runtime-source"),
                        ("sigstore.transparency.append", "external-write", "sigstore:public:rekor:szl-holdings/a11oy:runtime-source"),
                        ("github.attestation.upload", "external-write", "github:repository:szl-holdings/a11oy:attestations:runtime-source"),
                        ("runner.attestation.bundle", "local-write", "runner:artifact:hf-runtime-binding:attestation-bundle"),
                    ):
                        effects.append(RawEffect(sink, access, path, lines[(*step_location, "uses")], resource))
                elif forge9_attestor and action == FORGE9_APP_TOKEN_ACTION:
                    effects.append(
                        RawEffect(
                            "github.app.installation_token.issue",
                            "external-write",
                            path,
                            lines[(*step_location, "uses")],
                            "github:app:qillqaq:installation-token",
                            job_name, index, str(step.get("id", "")),
                            FORGE9_APP_TOKEN_ACTION.rsplit("@", 1)[1],
                            canonical_action_inputs(action, inputs),
                        )
                    )
                elif forge9_attestor and action == FORGE9_COSIGN_INSTALLER_ACTION:
                    effects.append(
                        RawEffect(
                            "runner.toolchain.install",
                            "local-write",
                            path,
                            lines[(*step_location, "uses")],
                            "runner:toolchain:cosign",
                        )
                    )
                elif (
                    action == "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"
                    and path in DIGEST_ISSUE_WORKFLOWS
                    and qillqaq_token_inputs_reviewed(inputs)
                    and inputs == {
                        "client-id": "${{ vars.QILLQAQ_CLIENT_ID }}",
                        "private-key": "${{ secrets.QILLQAQ_PRIVATE_KEY }}",
                        "owner": "${{ github.repository_owner }}",
                        "permission-actions": "read",
                        "permission-contents": "read",
                        "permission-organization-administration": "read",
                    }
                ):
                    # Installation-token issuance is a provider-side mutation,
                    # even though the resulting token is stored on the runner.
                    effects.append(RawEffect(
                        "github.app.installation_token.issue", "external-write",
                        path, lines[(*step_location, "uses")],
                        "github:app:qillqaq:installation-token",
                        job_name, index, str(step.get("id", "")),
                        FORGE9_APP_TOKEN_ACTION.rsplit("@", 1)[1],
                        canonical_action_inputs(action, inputs),
                    ))
                elif (
                    action == "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"
                    and path in DIGEST_ISSUE_WORKFLOWS
                ):
                    # The reviewed installation-token effect does not cover
                    # changed, missing, or additional token-request inputs.
                    unknown("ACTION_EXTRA_EFFECT_UNSUPPORTED", (*step_location, "with"))
                    continue
                elif action in KNOWN_ACTION_EFFECTS:
                    sink, resource, access = KNOWN_ACTION_EFFECTS[action]
                    if action in STEPSECURITY_HARDEN_RUNNER_ACTIONS:
                        # Only the reviewed hosted-runner guard configuration.
                        # Policy-store credentials, self-hosted deployment, and
                        # disabling monitoring are separate effects, not a pin upgrade.
                        # Accept only the static, canonical enabled-telemetry
                        # configuration. Do not claim telemetry for an opt-out
                        # or an unresolved value, even if its source is reviewed.
                        reviewed_telemetry_inputs = harden_runner_inputs_reviewed(inputs)
                        if reviewed_telemetry_inputs is None:
                            unknown("ACTION_EXTRA_EFFECT_UNSUPPORTED", (*step_location, "with"))
                            continue
                        # This exact action registers monitoring and reports
                        # security telemetry. Do not hide those writes behind
                        # its local guard configuration. Budgets count action
                        # invocation sites, not the agent's telemetry packets.
                        effects.append(RawEffect(
                            "runner.guard.telemetry", "external-write", path,
                            lines[(*step_location, "uses")],
                            ("stepsecurity:monitor:szl-holdings/a11oy" if runtime_profile else
                             "stepsecurity:monitor:szl-holdings/szl-seismic-review" if seismic_profile else
                             "stepsecurity:monitor:szl-holdings/The-grid" if the_grid_profile else
                             "stepsecurity:monitor:szl-holdings/szl-receipt-constellation" if constellation_profile else
                             "stepsecurity:monitor:szl-holdings/.github"),
                            job_name, index, str(step.get("id", "")),
                            action.rsplit("@", 1)[1],
                            canonical_action_inputs(action, reviewed_telemetry_inputs),
                        ))
                        if inputs.get("egress-policy", "block") == "block":
                            effects.append(RawEffect(
                                "github.cache.write", "external-write", path,
                                lines[(*step_location, "uses")],
                                "github:repository:szl-holdings/.github:cache:harden-runner-cacheKey",
                            ))
                    if action in {
                        "actions/setup-node@820762786026740c76f36085b0efc47a31fe5020",
                        "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1",
                        "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce",
                    }:
                        # v7 enables package-manager caching implicitly. Its
                        # post action can write the shared cache, so the narrow
                        # toolchain-only classification requires explicit opt-out.
                        if inputs.get("package-manager-cache", "true").lower() != "false" or set(inputs) - {
                            "node-version", "node-version-file", "architecture",
                            "check-latest", "token", "package-manager-cache",
                        }:
                            unknown("ACTION_EXTRA_EFFECT_UNSUPPORTED", (*step_location, "with"))
                    if action in CODEQL_ANALYSIS_ACTIONS and not codeql_inputs_reviewed(action, inputs):
                        unknown("ACTION_EXTRA_EFFECT_UNSUPPORTED", (*step_location, "with"))
                        continue
                    if sink in {"github.contents.checkout", "runner.toolchain.install"}:
                        for auth_input in ("token", "ssh-key"):
                            auth_value = inputs.get(auth_input, "")
                            if auth_value:
                                explicit_credentials = True
                                if not AUTH_INPUT_EXPRESSION.fullmatch(auth_value):
                                    unknown("SECRET_NAME_UNRESOLVED", (*step_location, "with"))
                    if sink == "github.contents.checkout":
                        runtime_checkout = (
                            runtime_profile and (runtime_tools_checkout(inputs)
                                or (job_name == "hf-deploy" and runtime_caller_checkout(inputs)))
                            or seismic_profile and (runtime_tools_checkout(inputs)
                                or (job_name == "hf-deploy" and seismic_caller_checkout(inputs)))
                            or the_grid_profile and (runtime_tools_checkout(inputs)
                                or (job_name == "hf-deploy" and the_grid_caller_checkout(inputs)))
                            or constellation_profile and (runtime_tools_checkout(inputs)
                                or (job_name == "hf-deploy" and constellation_caller_checkout(inputs)))
                        )
                        if (
                            inputs.get("github-server-url", "https://github.com") != "https://github.com"
                            or inputs.get("submodules", "false").lower() != "false"
                            or inputs.get("lfs", "false").lower() != "false"
                            or inputs.get("allow-unsafe-pr-checkout", "false").lower() != "false"
                            or (bool(inputs.get("path")) and not runtime_checkout)
                        ):
                            unknown("ACTION_EXTRA_EFFECT_UNSUPPORTED", (*step_location, "with"))
                        exact_event_head = "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha || github.sha }}"
                        exact_sha_aliases = {
                            exact_event_head,
                            "${{ github.sha }}",
                        }
                        trusted_queue_default = (
                            path == FORGE9_QUEUE_CONTROLLER
                            and inputs.get("ref")
                            == "${{ github.event.repository.default_branch }}"
                            and inputs.get("repository", "szl-holdings/.github")
                            == "szl-holdings/.github"
                            and inputs.get("persist-credentials", "false").lower()
                            == "false"
                        )
                        if dependencies and not runtime_checkout and not trusted_queue_default and (
                            inputs.get("repository", "szl-holdings/.github") != "szl-holdings/.github"
                            or ("ref" in inputs and inputs["ref"] not in exact_sha_aliases)
                        ):
                            unknown("CHECKOUT_SOURCE_BOUNDARY_UNSUPPORTED", (*step_location, "with"))
                    if sink == "github.contents.checkout" and "repository" in inputs:
                        repository = inputs["repository"]
                        if (runtime_profile or seismic_profile or the_grid_profile or constellation_profile) and runtime_tools_checkout(inputs):
                            repository = "szl-holdings/.github"
                        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
                            unknown("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", (*step_location, "with"))
                            continue
                        resource = f"github:repository:{repository}:contents"
                    if sink == "github.artifact.upload":
                        if inputs.get("archive", "true").lower() != "true":
                            unknown("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", (*step_location, "with"))
                        artifact = inputs.get("name", "artifact")
                        runtime_resource = runtime_artifact_resource(path, artifact)
                        if runtime_resource and (path not in {
                                RUNTIME_PUBLISHER, SEISMIC_PUBLISHER, THE_GRID_PUBLISHER, CONSTELLATION_PUBLISHER}
                                or runtime_profile or seismic_profile or the_grid_profile or constellation_profile):
                            resource = runtime_resource
                        elif artifact == "control-plane-effect-${{ github.run_id }}":
                            # This exact run-scoped namespace is the enforcing
                            # workflow contract, not an arbitrary dynamic name.
                            resource = "github:actions:artifact:control-plane-effect"
                        elif artifact == "estate-deadman-${{ github.run_id }}-${{ github.run_attempt }}":
                            resource = "github:actions:artifact:estate-deadman"
                        elif artifact == "estate-deadman-contract-${{ github.run_id }}-${{ github.run_attempt }}":
                            resource = "github:actions:artifact:estate-deadman-contract"
                        elif path == ".github/workflows/hf-card-reconcile.yml" and artifact == (
                            "hf-card-reconcile-${{ github.run_id }}-${{ github.run_attempt }}"
                        ):
                            # Exact reviewed attempt-scoped reconcile receipt.
                            resource = "github:actions:artifact:hf-card-reconcile"
                        elif path == FORGE9_ATTESTOR and artifact == FORGE9_ATTEST_ARTIFACT:
                            resource = "github:actions:artifact:forge9-merge-receipt"
                        elif path == FORGE9_QUEUE_CONTROLLER and artifact == FORGE9_QUEUE_ARTIFACT:
                            resource = "github:actions:artifact:forge9-queue-receipt"
                        elif path == LIFECYCLE_WORKFLOW and artifact == (
                            "hf-space-lifecycle-${{ github.run_id }}-${{ github.run_attempt }}"
                        ):
                            resource = "github:actions:artifact:hf-space-lifecycle"
                        elif path == ".github/workflows/estate-one-fabric-alignment.yml" and artifact in {
                            "estate-alignment-local-${{ github.run_id }}-${{ github.run_attempt }}",
                            "estate-alignment-live-${{ github.run_id }}-${{ github.run_attempt }}",
                        }:
                            # Exact reviewed attempt-scoped destinations preserve
                            # every retry receipt without overwrite/delete authority.
                            resource = "github:actions:artifact:" + artifact.split("-${{", 1)[0]
                        elif (
                            path in {DIGEST_WORKFLOW, ORGANIZATION_SWEEP_WORKFLOW}
                            and re.fullmatch(
                                r"[A-Za-z0-9][A-Za-z0-9._-]*-\$\{\{ github\.run_id \}\}"
                                r"-\$\{\{ github\.run_attempt \}\}",
                                artifact,
                            )
                        ):
                            # Same-run artifacts are isolated by run_id and an
                            # optional retry number; overwrite stays denied below.
                            resource = "github:actions:artifact:" + artifact.split("-${{", 1)[0]
                        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", artifact):
                            resource = f"github:actions:artifact:{artifact}"
                        else:
                            unknown("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", (*step_location, "with"))
                            continue
                        if inputs.get("overwrite", "false").lower() != "false":
                            unknown("ACTION_DESTRUCTIVE_INPUT_UNSUPPORTED", (*step_location, "with"))
                    if sink == "github.artifact.download":
                        artifact_resource = download_artifact_resource(inputs)
                        if (runtime_signing and job_name == "runtime-attestation"
                                and inputs == {"name": RUNTIME_BINDING_ARTIFACT}):
                            artifact_resource = runtime_artifact_resource(path, RUNTIME_BINDING_ARTIFACT, read=True)
                        if (runtime_profile and job_name == "runtime-readback"
                                and inputs == {"name": RUNTIME_INPUTS_ARTIFACT}):
                            artifact_resource = runtime_artifact_resource(path, RUNTIME_INPUTS_ARTIFACT, read=True)
                        if artifact_resource is None:
                            unknown("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", (*step_location, "with"))
                            continue
                        resource = artifact_resource
                    if sink == "github.code_scanning.sarif_upload":
                        sarif_resource = sarif_upload_resource(inputs)
                        if sarif_resource is None:
                            unknown("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", (*step_location, "with"))
                            continue
                        resource = sarif_resource
                    if sink == "runner.toolchain.install" and (
                        inputs.get("cache") or inputs.get("cache-dependency-path")
                    ):
                        unknown("ACTION_EXTRA_EFFECT_UNSUPPORTED", (*step_location, "with"))
                    effects.append(RawEffect(
                        sink, access, path, lines[(*step_location, "uses")], resource
                    ))
                else:
                    unknown("UNCLASSIFIED_EXTERNAL_ACTION", (*step_location, "uses"))
            else:
                block = step["run"]
                if not isinstance(block, str):
                    unknown("WORKFLOW_SHAPE_INVALID", (*step_location, "run"))
                    continue
                if GITHUB_EXPRESSION.search(block):
                    if lifecycle_runtime_output_reviewed(source, path, document, block):
                        unknown("PINNED_RUNTIME_OUTPUT_REVIEW_REQUIRED", (*step_location, "run"))
                    else:
                        unknown("WORKFLOW_EXPRESSION_EXECUTION_UNSUPPORTED", (*step_location, "run"))
                blocks.append((
                    lines[(*step_location, "run")], block, step.get("shell", "bash")
                ))

    for start_line, block, shell in blocks:
        if shell == "python":
            block_effects, block_unknowns = python_effects(
                block, path=path, line_offset=start_line - 1
            )
        else:
            block_effects, block_unknowns = shell_effects(
                block, path=path, line_offset=start_line - 1
            )
            inline_effects, inline_unknowns = inline_python_blocks(
                block, path=path, start_line=start_line
            )
            block_effects.extend(inline_effects)
            block_unknowns.extend(inline_unknowns)
        effects.extend(block_effects)
        unknowns.extend(block_unknowns)

    if forge9_attestor:
        signing_line = lines[("jobs", "attest", "steps", 7, "run")]
        for sink, access, resource in (
            (
                "github.oidc.issue",
                "external-write",
                "github:repository:szl-holdings/.github:oidc:forge9-merge-bap",
            ),
            (
                "sigstore.certificate.issue",
                "external-write",
                "sigstore:public:fulcio:szl-holdings/.github:forge9-merge-bap",
            ),
            (
                "sigstore.transparency.append",
                "external-write",
                "sigstore:public:rekor:szl-holdings/.github:forge9-merge-bap",
            ),
            (
                "runner.attestation.bundle",
                "local-write",
                "runner:artifact:forge9-merge-bap:bundle",
            ),
        ):
            effects.append(RawEffect(sink, access, path, signing_line, resource))

    concurrency = document.get("concurrency")
    # Only executable blocks supply control hints; workflow names, labels,
    # action inputs, and other metadata cannot spoof those indicators.
    clean = "\n".join(block for _line, block, _shell in blocks)
    controls = {
        "contents_read": "contents:read" in permissions or "*:read" in permissions,
        "no_explicit_secrets": not explicit_credentials,
        "concurrency": isinstance(concurrency, dict)
        and isinstance(concurrency.get("group"), str) and bool(concurrency["group"]),
        "protected_ref": bool(re.search(r"refs/heads/main", clean))
        and bool(re.search(r"(?:GITHUB_REF|github\.ref)", clean)),
        "exact_sha": bool(re.search(r"git\s+rev-parse", clean))
        and bool(re.search(r"(?:GITHUB_SHA|github\.sha|HEAD_SHA)", clean)),
        "expected_before": bool(
            re.search(r"expected[-_ ]before|compare[-_ ]and[-_ ]set", clean, re.I)
        ),
        "readback": bool(re.search(r"read[-_ ]?back|verify.*after", clean, re.I)),
    }
    result = {
        "triggers": triggers,
        "permissions": permissions,
        "credentials": sorted(credentials),
        "dependencies": dependencies,
        "controls": controls,
        # Effects are occurrences, not a set: separate flow-YAML steps may
        # share every recorded field, including their physical source line.
        "effects": sorted(effects),
        "unknowns": sorted(set(unknowns)),
    }
    scoped = scoped_write_permissions(document, path=path)
    if runtime_signing or contract_call:
        scoped.extend(["id-token:write", "attestations:write"])
    if path == ".github/workflows/hf-card-reconcile.yml" and hf_card_reconcile_oidc_scope(document):
        scoped.append("id-token:write")
    if path == ".github/workflows/hf-daily-activity.yml" and hf_daily_activity_oidc_scope(document):
        scoped.append("id-token:write")
    if scoped:
        result["scoped_write_permissions"] = sorted(set(scoped))
    return result


def git_output(
    root: Path, args: Sequence[str], *, allow_failure: bool = False
) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        check=False,
        capture_output=True,
        timeout=30,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )
    if completed.returncode != 0 and not allow_failure:
        raise GateError("GIT_READ_FAILED", "could not read the requested Git object")
    return completed.stdout


def resolve_commit(root: Path, revision: str) -> str:
    if not isinstance(revision, str) or not EXACT_SHA.fullmatch(revision):
        raise GateError("REVISION_INVALID", "base/head inputs must be exact 40-hex commits")
    if revision == "0" * 40:
        raise GateError("REVISION_INVALID", "zero is not a Git commit")
    output = git_output(root, ["rev-parse", "--verify", f"{revision}^{{commit}}"])
    resolved = output.decode("ascii", errors="strict").strip().lower()
    if not EXACT_SHA.fullmatch(resolved):
        raise GateError("REVISION_INVALID", "base/head must resolve to exact Git commits")
    return resolved


def git_tree(root: Path, revision: str) -> str:
    output = git_output(root, ["rev-parse", "--verify", f"{revision}^{{tree}}"])
    tree = output.decode("ascii", errors="strict").strip()
    if not EXACT_SHA.fullmatch(tree):
        raise GateError("GIT_READ_FAILED", "commit tree is not an exact Git object")
    return tree


def merge_base(root: Path, base: str, head: str) -> str:
    output = git_output(root, ["merge-base", "--all", base, head])
    lines = output.decode("ascii", errors="strict").splitlines()
    if len(lines) != 1 or not EXACT_SHA.fullmatch(lines[0]):
        raise GateError("MERGE_BASE_AMBIGUOUS", "base and head need one exact merge base")
    return lines[0]


def git_object_blob(root: Path, oid: str) -> bytes:
    if not EXACT_SHA.fullmatch(oid):
        raise GateError("GIT_READ_FAILED", "blob identity is invalid")
    return git_output(root, ["cat-file", "blob", oid])


def git_blob(root: Path, revision: str, path: str) -> bytes | None:
    safe = safe_repo_path(path)
    entries = git_output(root, ["ls-tree", "-z", revision, "--", safe]).split(b"\0")
    entries = [item for item in entries if item]
    if not entries:
        return None
    if len(entries) != 1:
        raise GateError("GIT_TREE_INVALID", "path resolves to multiple Git entries")
    match = re.fullmatch(
        rb"([0-7]{6}) (blob|tree|commit) ([0-9a-f]{40})\t(.+)", entries[0]
    )
    if match is None or match.group(4).decode("utf-8", errors="strict") != safe:
        raise GateError("GIT_TREE_INVALID", "Git tree entry is invalid or ambiguous")
    if match.group(1) not in {b"100644", b"100755"} or match.group(2) != b"blob":
        raise GateError("UNSUPPORTED_GIT_MODE", "symlinks and submodules are denied")
    return git_object_blob(root, match.group(3).decode("ascii"))


def git_paths(root: Path, revision: str, prefix: str) -> list[str]:
    output = git_output(
        root, ["ls-tree", "-r", "-z", "--name-only", revision, "--", prefix]
    )
    paths = sorted(
        safe_repo_path(item)
        for item in output.decode("utf-8", errors="strict").split("\0")
        if item
    )
    if len({path.casefold() for path in paths}) != len(paths):
        raise GateError("PATH_COLLISION", "Git tree contains a case-fold path collision")
    return paths


def changed_objects(
    root: Path, base: str, head: str
) -> tuple[list[dict[str, str | None]], str]:
    output = git_output(
        root,
        [
            "diff", "--raw", "-z", "--abbrev=40", "--no-renames",
            "--no-ext-diff", base, head, "--",
        ],
    )
    fields = output.split(b"\0")
    if fields[-1:] == [b""]:
        fields.pop()
    if len(fields) % 2:
        raise GateError("GIT_DIFF_INVALID", "Git raw diff is incomplete")
    changes: list[dict[str, str | None]] = []
    seen: set[str] = set()
    for index in range(0, len(fields), 2):
        match = re.fullmatch(
            rb":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40}) ([0-9a-f]{40}) ([A-Z])",
            fields[index],
        )
        if match is None:
            raise GateError("GIT_DIFF_INVALID", "Git raw diff entry is unsupported")
        old_mode, new_mode, old_oid, new_oid, status = (
            part.decode("ascii") for part in match.groups()
        )
        path = safe_repo_path(fields[index + 1].decode("utf-8", errors="strict"))
        folded = path.casefold()
        if folded in seen:
            raise GateError("PATH_COLLISION", "change contains a case-fold path collision")
        seen.add(folded)
        for mode in (old_mode, new_mode):
            if mode not in {"000000", "100644", "100755"}:
                raise GateError("UNSUPPORTED_GIT_MODE", "symlinks and submodules are denied")
        if status not in {"A", "C", "D", "M", "T"}:
            raise GateError("GIT_DIFF_INVALID", "Git diff status is unsupported")
        old_blob = None if old_oid == "0" * 40 else old_oid
        new_blob = None if new_oid == "0" * 40 else new_oid
        changes.append(
            {
                "path": path,
                "status": status,
                "old_mode": None if old_mode == "000000" else old_mode,
                "new_mode": None if new_mode == "000000" else new_mode,
                "old_blob": old_blob,
                "new_blob": new_blob,
                "old_sha256": (
                    sha256_bytes(git_object_blob(root, old_blob)) if old_blob else None
                ),
                "new_sha256": (
                    sha256_bytes(git_object_blob(root, new_blob)) if new_blob else None
                ),
            }
        )
    return sorted(changes, key=lambda item: str(item["path"])), sha256_bytes(output)


def changed_paths(root: Path, base: str, head: str) -> list[str]:
    records, _ = changed_objects(root, base, head)
    return [str(item["path"]) for item in records]


def assert_changed_path_uniqueness(
    root: Path, head: str, paths: Sequence[str]
) -> None:
    changed_folded = {path.casefold() for path in paths}
    if not changed_folded:
        return
    tree = git_output(root, ["ls-tree", "-r", "-z", "--name-only", head])
    collisions: Counter[str] = Counter()
    for item in tree.split(b"\0"):
        if not item:
            continue
        folded = item.decode("utf-8", errors="strict").casefold()
        if folded in changed_folded:
            collisions[folded] += 1
    if any(count > 1 for count in collisions.values()):
        raise GateError("PATH_COLLISION", "changed path collides with the Git tree")


def analyze_dependency(
    path: str, content: bytes
) -> tuple[list[RawEffect], list[UnknownEffect]]:
    text = content.decode("utf-8", errors="strict")
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".py":
        return python_effects(text, path=path)
    if suffix in {".sh", ".bash", ".ps1"}:
        return shell_effects(text, path=path)
    if suffix == ".json":
        strict_json(content)
        return [], []
    effects: list[RawEffect] = []
    unknowns: list[UnknownEffect] = []
    if text.strip():
        # No JavaScript/TypeScript parser is part of this reviewed grammar.
        # The recognizers below are inventory hints, never an ALLOW proof.
        unknowns.append(UnknownEffect("SCRIPT_SOURCE_REVIEW_REQUIRED", path, 1))
    for line_no, line in enumerate(text.splitlines(), start=1):
        for verb in ("post", "put", "patch", "delete"):
            if re.search(rf"\b(?:axios|client)\.{verb}\s*\(", line):
                effects.append(
                    RawEffect(f"http.{verb}", "external-write", path, line_no)
                )
        if re.search(r"\bfetch\s*\(", line):
            method = re.search(
                r"method\s*:\s*['\"](POST|PUT|PATCH|DELETE)['\"]", line, re.I
            )
            if method:
                effects.append(
                    RawEffect(
                        f"http.{method.group(1).lower()}",
                        "external-write",
                        path,
                        line_no,
                    )
                )
            elif "method" in line:
                unknowns.append(
                    UnknownEffect("JAVASCRIPT_DYNAMIC_HTTP_METHOD", path, line_no)
                )
        if re.search(r"\b(eval|Function)\s*\(", line):
            unknowns.append(
                UnknownEffect("JAVASCRIPT_DYNAMIC_EXECUTION", path, line_no)
            )
    return effects, unknowns


def lifecycle_possible_resources(source: bytes, dependencies: Mapping[str, bytes]) -> tuple[str, ...] | None:
    """Resolve the one SDK site to the exact dispatch and policy target set."""
    policy_blob = dependencies.get(LIFECYCLE_POLICY)
    if policy_blob is None:
        return None
    try:
        policy = strict_json(policy_blob)
        workflow, _ = parse_workflow_yaml(source.decode("utf-8", errors="strict"))
        options = workflow["on"]["workflow_dispatch"]["inputs"]["repo_id"]["options"]
        targets = policy["targets"]
    except (GateError, KeyError, TypeError, UnicodeDecodeError):
        return None
    if (
        not isinstance(policy, dict)
        or policy.get("schema") != "szl.hf.space-lifecycle-policy.v2"
        or policy.get("organization") != "SZLHOLDINGS"
        or not isinstance(targets, list)
        or len(targets) != 46
        or not isinstance(options, list)
        or len(options) != 46
        or any(not isinstance(item, dict) for item in targets)
    ):
        return None
    ids = [item.get("repo_id") for item in targets]
    if (
        any(not isinstance(repo_id, str) or not re.fullmatch(r"SZLHOLDINGS/[A-Za-z0-9._-]+", repo_id) for repo_id in ids)
        or len(set(ids)) != 46
        or any(not isinstance(option, str) for option in options)
        or len(set(options)) != 46
        or set(options) != set(ids)
    ):
        return None
    writable: list[str] = []
    for item in targets:
        repo_id = item["repo_id"]
        state = (item.get("desired_visibility"), item.get("desired_runtime_stage"))
        if repo_id == "SZLHOLDINGS/a11oy-factory":
            if state != ("private", "PAUSED"):
                return None
        elif state == ("public", "RUNNING"):
            writable.append("huggingface:space:" + repo_id)
        else:
            return None
    return tuple(sorted(writable)) if len(writable) == 45 else None


def _constant_template(node: ast.AST) -> str | None:
    """Read literal string templates without resolving arbitrary expressions."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif (
                isinstance(value, ast.FormattedValue)
                and isinstance(value.value, ast.Name)
                and value.format_spec is None
                and value.conversion == -1
            ):
                parts.append("{" + value.value.id + "}")
            else:
                return None
        return "".join(parts)
    return None


def digest_controller_contract(content: bytes) -> bool:
    """Recognize only the fixed-repository, single rolling CI-health issue."""
    try:
        tree = ast.parse(content.decode("utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return False
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    if set(functions) - {
        "_issue_token", "upsert_issue", "maybe_notify", "_write_summary",
        "_normalize_coverage", "main",
    }:
        return False
    if not {"_issue_token", "upsert_issue", "maybe_notify"}.issubset(functions):
        return False
    imports_request = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "ci_health_digest_http"
        and any(
            item.name == "ORG" or (item.name == "request_json" and item.asname == "_request_json")
            for item in node.names
        )
        for node in tree.body
    )
    assignments = {
        node.targets[0].id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    }
    if (
        not imports_request
        or assignments.get("ISSUE_TITLE") is None
        or _constant_template(assignments["ISSUE_TITLE"]) != "🔴 CI Health Digest — org-wide"
        or _constant_template(assignments.get("ISSUE_LABEL")) != "ci-health"
        or _constant_template(assignments.get("ISSUE_REPOSITORY")) != "{ORG}/.github"
    ):
        return False
    token_function = functions["_issue_token"]
    token_assignments = [
        node for node in token_function.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "token"
    ]
    if len(token_assignments) != 1:
        return False
    expected_token = ast.parse(
        'token = (os.environ.get("CI_DIGEST_ISSUE_TOKEN") or '
        'os.environ.get("GITHUB_TOKEN") or "")',
        mode="exec",
    ).body[0]
    if ast.dump(token_assignments[0]) != ast.dump(expected_token):
        return False
    expected = {
        (
            "find rolling CI health issue",
            "GET",
            "https://api.github.com/repos/{ISSUE_REPOSITORY}/issues"
            "?state=all&labels={ISSUE_LABEL}&per_page=100",
        ),
        (
            "update rolling CI health issue #{number}",
            "PATCH",
            "https://api.github.com/repos/{ISSUE_REPOSITORY}/issues/{number}",
        ),
        (
            "create rolling CI health issue",
            "POST",
            "https://api.github.com/repos/{ISSUE_REPOSITORY}/issues",
        ),
        (
            "close clean rolling CI health issue #{number}",
            "PATCH",
            "https://api.github.com/repos/{ISSUE_REPOSITORY}/issues/{number}",
        ),
    }
    expected_issue_token = ast.parse("token = _issue_token()", mode="exec").body[0]
    if not any(
        isinstance(node, ast.Assign)
        and ast.dump(node) == ast.dump(expected_issue_token)
        for node in functions["upsert_issue"].body
    ):
        return False
    observed: set[tuple[str, str, str]] = set()
    for node in ast.walk(functions["upsert_issue"]):
        if not isinstance(node, ast.Call) or dotted_name(node.func) != "_request_json":
            continue
        keywords = {item.arg: item.value for item in node.keywords if item.arg is not None}
        if None in {item.arg for item in node.keywords} or len(node.args) != 2:
            return False
        operation = _constant_template(keywords.get("operation", ast.Constant(value=None)))
        method = _constant_template(keywords.get("method", ast.Constant(value="GET")))
        url = _constant_template(node.args[1])
        if operation is None or method is None or url is None:
            return False
        if operation == "create rolling CI health issue":
            attempts = keywords.get("attempts")
            if not isinstance(attempts, ast.Constant) or attempts.value != 1:
                return False
        observed.add((operation, method, url))
    return observed == expected


def digest_workflow_expression(
    source: str, start: int, preserve_properties: bool = False,
) -> tuple[str, int] | None:
    """Mask string literals and find an expression's quoted-aware terminator."""
    masked: list[str] = []
    cursor = start
    while cursor < len(source):
        char = source[cursor]
        if char not in "'\"":
            if source.startswith("}}", cursor):
                return "".join(masked), cursor + 2
            masked.append(char)
            cursor += 1
            continue
        quote = char
        cursor += 1
        literal: list[str] = []
        while cursor < len(source):
            char = source[cursor]
            if char == quote:
                if cursor + 1 < len(source) and source[cursor + 1] == quote:
                    literal.append(quote)
                    cursor += 2
                    continue
                cursor += 1
                break
            if char == "\\" and quote == '"' and cursor + 1 < len(source):
                literal.append(source[cursor + 1])
                cursor += 2
                continue
            literal.append(char)
            cursor += 1
        else:
            return None
        # Preserve property keys only for the App-token locality parser. The
        # GitHub-token parser retains its conservative quoted-text masking.
        text = "".join(literal)
        masked.append(
            "'" + text.replace("'", "''") + "'"
            if preserve_properties or text.lower() == "token" else "''"
        )
    return None


def digest_workflow_token_value(value: Any) -> bool:
    """Whether an environment value can expose the repository token."""
    if not isinstance(value, str):
        return False
    start = value.find("$" + "{{")
    while start >= 0:
        parsed = digest_workflow_expression(value, start + 3)
        if parsed is None:
            return True
        text, end = parsed
        if re.search(r"\bgithub\s*\.\s*token\b", text, re.I) or re.search(
            r"\btoJSON\s*\(\s*github\s*\)", text, re.I
        ):
            return True
        for lookup in re.finditer(r"\bgithub\s*\[", text, re.I):
            close = text.find("]", lookup.end())
            if close < 0:
                return True
            key = text[lookup.end():close].strip()
            if re.fullmatch(r"'token'", key, re.I):
                return True
            # A dynamic lookup may select the token. Only the masked empty
            # string is known to name a non-token property; every other key is
            # conservatively treated as potentially credential-bearing.
            if key != "''":
                return True
        start = value.find("$" + "{{", end)
    return False


def env_contains_github_token(value: Any) -> bool:
    """Conservatively recognize the workflow token in environment values."""
    return any(
        digest_workflow_token_value(scalar) for scalar in workflow_scalar_values(value)
    )


def digest_issue_scope(
    source: bytes, workflow_path: str, dependency_blobs: Mapping[str, bytes]
) -> bool:
    """The write grant reaches only the exact controller's rolling issue."""
    if workflow_path not in DIGEST_ISSUE_WORKFLOWS:
        return False
    content = dependency_blobs.get(DIGEST_CONTROLLER)
    if content is None or not digest_controller_contract(content):
        return False
    try:
        document, _ = parse_workflow_yaml(source.decode("utf-8"))
    except (GateError, UnicodeDecodeError):
        return False
    issue_job = "digest" if workflow_path == DIGEST_WORKFLOW else "organization-health"
    issue_step = "digest" if workflow_path == DIGEST_WORKFLOW else "health"
    # Only the live writer joins the shared lock. In particular, the sweep's
    # contract-only PR run cannot displace a pending live writer's queue slot.
    if workflow_path == DIGEST_WORKFLOW:
        if document.get("concurrency") != DIGEST_ISSUE_LOCK:
            return False
    elif document.get("concurrency") != {
        "group": "organization-control-sweep-${{ github.ref }}",
        "cancel-in-progress": "true",
    }:
        return False
    expected_permissions = {"contents": "read", "issues": "write"}
    workflow_env = document.get("env", {})
    if not isinstance(workflow_env, dict) or env_contains_github_token(workflow_env):
        return False
    if workflow_path == DIGEST_WORKFLOW:
        if document.get("permissions") != expected_permissions:
            return False
    elif document.get("permissions") != {"contents": "read"}:
        return False
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return False
    expected_jobs = {
        DIGEST_WORKFLOW: {"digest"},
        ORGANIZATION_SWEEP_WORKFLOW: {
            "contract", "organization-health", "github-license",
            "hugging-face-license", "public-links",
        },
    }[workflow_path]
    if set(jobs) != expected_jobs:
        return False
    controller_step_found = False
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            return False
        job_env = job.get("env", {})
        if not isinstance(job_env, dict) or env_contains_github_token(job_env):
            return False
        if job_name == issue_job:
            # Both live writers are selected together by analyze_repository.
            # Only this exact non-cancelling lock suppresses their conflict.
            if job.get("concurrency") != DIGEST_ISSUE_LOCK:
                return False
            if workflow_path == ORGANIZATION_SWEEP_WORKFLOW and job.get("if") != "github.event_name != 'pull_request'":
                return False
            if (
                workflow_path == ORGANIZATION_SWEEP_WORKFLOW
                and job.get("permissions") != expected_permissions
            ):
                return False
            if workflow_path == DIGEST_WORKFLOW and "permissions" in job:
                return False
        elif job.get("permissions") not in (None, {"contents": "read"}):
            return False
        if job_name != issue_job and "concurrency" in job:
            return False
        steps = job.get("steps")
        if not isinstance(steps, list):
            return False
        for step in steps:
            if not isinstance(step, dict):
                return False
            env = step.get("env", {})
            if not isinstance(env, dict):
                return False
            # Bind expressions, not aliases: other read-only jobs may use the
            # workflow token, but no token value may escape the exact controller
            # step in the issue-write job.
            token_env = {
                name: value for name, value in env.items()
                if digest_workflow_token_value(value)
            }
            if job_name == issue_job:
                if step.get("id") == issue_step:
                    expected_token_env = {"CI_DIGEST_ISSUE_TOKEN": "${{ github.token }}"}
                    if workflow_path == DIGEST_WORKFLOW:
                        expected_token_env["REPOSITORY_GITHUB_TOKEN"] = "${{ github.token }}"
                    if token_env != expected_token_env:
                        return False
                elif token_env:
                    return False
            elif (
                workflow_path == ORGANIZATION_SWEEP_WORKFLOW
                and (job_name, step.get("id")) in {
                    ("hugging-face-license", "license"),
                    ("public-links", "links"),
                }
            ):
                if token_env != {"GITHUB_TOKEN": "${{ github.token }}"}:
                    return False
            elif token_env:
                return False
            if "CI_DIGEST_ISSUE_TOKEN" in env:
                if job_name != issue_job or step.get("id") != issue_step:
                    return False
                if not isinstance(step.get("run"), str) or not re.search(
                    r"^\s*python \.github/scripts/ci_health_digest\.py(?:\s|\\|$)",
                    step["run"], re.M,
                ):
                    return False
                if controller_step_found:
                    return False
                controller_step_found = True
    return controller_step_found


def harden_runner_inputs_reviewed(inputs: Mapping[str, str]) -> dict[str, str] | None:
    """Only the statically reviewed hosted telemetry/egress input subset."""
    if set(inputs) - {"egress-policy", "disable-telemetry", "disable-sudo"}:
        return None
    if inputs.get("disable-telemetry", "false") != "false":
        return None
    if inputs.get("egress-policy", "block") not in {"audit", "block"}:
        return None
    if inputs.get("disable-sudo", "false") not in {"true", "false"}:
        return None
    return {
        "egress-policy": inputs.get("egress-policy", "block"),
        "disable-telemetry": "false",
        "disable-sudo": inputs.get("disable-sudo", "false"),
    }


def canonical_action_inputs(action: str, inputs: Mapping[str, str]) -> str:
    """Canonical action pin plus runner-normalized inputs, without secret values."""
    normalized = {key.lower(): value for key, value in inputs.items()}
    if len(normalized) != len(inputs):
        raise GateError("WORKFLOW_SHAPE_INVALID", "action input keys collide")
    return sha256_bytes(canonical_bytes({"action": action, "inputs": normalized}))


def qillqaq_token_inputs_reviewed(inputs: Mapping[str, str]) -> bool:
    if inputs.get("client-id") != "${{ vars.QILLQAQ_CLIENT_ID }}":
        return False
    if inputs.get("private-key") != "${{ secrets.QILLQAQ_PRIVATE_KEY }}":
        return False
    if inputs.get("skip-token-revoke", "false") != "false":
        return False
    permissions = {key: value for key, value in inputs.items() if key.startswith("permission-")}
    if (
        not permissions
        or inputs.get("permission-contents") != "read"
        or any(value not in {"read", "write"} for value in permissions.values())
        or set(inputs) - {"client-id", "private-key", "owner", "repositories", "skip-token-revoke"} - set(permissions)
    ):
        return False
    owner = inputs.get("owner", "${{ github.repository_owner }}")
    repositories = inputs.get("repositories")
    return (
        owner in {"${{ github.repository_owner }}", "szl-holdings"}
        and (
            repositories is None
            or repositories == "${{ github.event.repository.name }}"
            or (
                isinstance(repositories, str)
                and all(re.fullmatch(r"[A-Za-z0-9_.-]+", item) for item in repositories.split(","))
            )
        )
    )


def workflow_steps_reference(
    expression: str, start: int, step_id: str,
) -> tuple[str, int] | None:
    """Parse one symbolic steps reference, including redundant parentheses."""
    match = re.compile(r"steps\b", re.IGNORECASE).match(expression, start)
    if match is None:
        return None
    position = match.end()
    while True:
        while position < len(expression) and expression[position].isspace():
            position += 1
        if position < len(expression) and expression[position] == "(":
            # Parentheses around the base steps object are harmless; a
            # computed base or method call is not treated as a steps alias.
            position += 1
            continue
        break
    if position < len(expression) and expression[position] == ")":
        position += 1

    def property_name(index: int) -> tuple[str, int] | None:
        while index < len(expression) and expression[index].isspace():
            index += 1
        if index < len(expression) and expression[index] == ".":
            item = re.match(r"\s*([A-Za-z_*][A-Za-z0-9_-]*)", expression[index + 1:])
            if item is None:
                return None
            return item.group(1).lower(), index + 1 + item.end()
        if index < len(expression) and expression[index] == "[":
            index += 1
            while index < len(expression) and expression[index].isspace():
                index += 1
            if index >= len(expression) or expression[index] not in "'\"":
                return None
            quote = expression[index]
            index += 1
            value = []
            while index < len(expression):
                char = expression[index]
                if char == quote:
                    if index + 1 < len(expression) and expression[index + 1] == quote:
                        value.append(quote)
                        index += 2
                        continue
                    close = re.match(r"\s*\]", expression[index + 1:])
                    if close is None:
                        return None
                    return "".join(value).lower(), index + 1 + close.end()
                value.append(char)
                index += 1
        return None

    first = property_name(position)
    if first is None:
        return "aggregate", position
    name, position = first
    if name == "*":
        return "aggregate", position
    issuer = name == step_id.lower()
    if not issuer:
        other = property_name(position)
        if other is None:
            return "other", position
        name, position = other
        if name == "outputs":
            selected = property_name(position)
            return ("token" if selected and selected[0] == "token" else "other"), position
        return "other", position
    while position < len(expression) and expression[position].isspace():
        position += 1
    if position < len(expression) and expression[position] == ")":
        position += 1
    second = property_name(position)
    if second is None:
        return "aggregate", position
    name, position = second
    if name == "*":
        return "aggregate", position
    if name != "outputs":
        return "other", position
    while position < len(expression) and expression[position].isspace():
        position += 1
    if position < len(expression) and expression[position] in ")&|,":
        return "outputs", position
    if position < len(expression) and expression[position] == "[" and not re.match(
        r"\[\s*['\"]token['\"]\s*\]", expression[position:], re.IGNORECASE
    ):
        return "aggregate", position
    third = property_name(position)
    if third is None:
        return "outputs", position
    name, position = third
    if name == "*":
        return "aggregate", position
    if name == "token":
        return "token", position
    while position < len(expression) and expression[position].isspace():
        position += 1
    if position < len(expression) and expression[position] in ")&|,":
        return "other", position
    return "other", position


def app_token_expression_references(
    expression: str, step_id: str,
) -> list[tuple[str, int]] | None:
    """Return proved local step references; None means an unproved token access."""
    references = [
        workflow_steps_reference(expression, match.start(), step_id)
        for match in re.finditer(r"\bsteps\b", expression, re.I)
    ]
    # Every symbolic steps access must be a recognized literal reference.
    # Parentheses, filters, aggregates, computed keys and incomplete selections
    # fail closed. GitHub job/step `if:` scalars use this same parser because
    # they are expressions even without an explicit ${{ ... }} delimiter.
    if any(item is None or item[0] == "aggregate" for item in references):
        return None
    token_references = [item for item in references if item[0] == "token"]
    if token_references:
        token_words = list(re.finditer(
            r"(?<![A-Za-z0-9_-])token(?![A-Za-z0-9_-])", expression, re.I,
        ))
        if (
            len(token_references) != len(references)
            or len(token_words) != len(token_references)
        ):
            return None
    if references and re.search(
        r"(?:\.\s*token\b|\[\s*'token'\s*\])", expression, re.I,
    ) and not all(item[0] == "token" for item in references):
        return None
    if not any(item[0] in {"token", "outputs"} for item in references):
        return references
    if (
        len(references) != 1
        or references[0][0] != "token"
        or references[0][1] != len(expression.rstrip())
    ):
        return None
    return references


def app_token_job_locality(
    source: bytes, raw: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Prove each App token is used only in its issuing job, never exported."""
    try:
        document, _lines = parse_workflow_yaml(source.decode("utf-8", errors="strict"))
        jobs = document["jobs"]
        result = {}
        token_steps = {}
        for effect in raw["effects"]:
            if effect.sink != "github.app.installation_token.issue" or not effect.action_commit:
                continue
            if effect.job in token_steps:
                return None
            token_steps[effect.job] = effect
        for job_name, effect in token_steps.items():
            step = jobs[job_name]["steps"][effect.step_index]
            step_id = step.get("id")
            if not isinstance(step_id, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", step_id):
                return None
            if not qillqaq_token_inputs_reviewed(step.get("with", {})):
                return None
            allowed = 0
            for candidate_name, candidate in jobs.items():
                if not isinstance(candidate, dict):
                    return None
                expressions = []
                for container in (candidate, *candidate.get("steps", [])):
                    if not isinstance(container, dict):
                        return None
                    implicit = container.get("if")
                    if isinstance(implicit, str):
                        if "$" + "{{" in implicit:
                            # An `if:` value is one expression even when a
                            # fragment is delimited. Scanning only the fragment
                            # could skip a bare aggregate token access; do not
                            # claim a proof for an unsupported mixed shape.
                            return None
                        expressions.append(implicit)
                for scalar in workflow_scalar_values(candidate):
                    start = scalar.find("$" + "{{")
                    while start >= 0:
                        parsed = digest_workflow_expression(scalar, start + 3, preserve_properties=True)
                        if parsed is None:
                            return None
                        expression, end = parsed
                        expressions.append(expression)
                        start = scalar.find("$" + "{{", end)
                for expression in expressions:
                    references = app_token_expression_references(expression, step_id)
                    if references is None:
                        return None
                    if not any(item[0] in {"token", "outputs"} for item in references):
                        continue
                    if candidate_name != job_name or "outputs" in candidate:
                        return None
                    allowed += 1
            if allowed < 1:
                return None
            result[job_name] = {"step_id": step_id, "same_job_references": allowed}
        return result if result else None
    except (GateError, KeyError, IndexError, TypeError, UnicodeError):
        return None


def rolling_issue_effect_claim(
    analysis: Mapping[str, Any], effect: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Rebuild lock and exact issue-operation evidence from one writer."""
    controller_digest = dependency_source_digests(analysis).get(DIGEST_CONTROLLER)
    if (
        analysis.get("rolling_issue_serialized") != DIGEST_ISSUE_LOCK
        or not EXACT_DIGEST.fullmatch(str(controller_digest))
        or analysis.get("source_sha256", "").startswith("sha256:") is False
        or effect.get("sink") not in {"github.issues.create", "github.issues.update"}
        or effect.get("access") != "external-write"
        or effect.get("path") != DIGEST_CONTROLLER
        or not isinstance(effect.get("line"), int)
        or isinstance(effect.get("line"), bool)
        or effect["line"] < 1
    ):
        return None
    return {
        "workflow": analysis["workflow"],
        "source_sha256": analysis["source_sha256"],
        "path": effect["path"],
        "source_blob_sha256": controller_digest,
        "line": effect["line"],
        "sink": effect["sink"],
        "access": effect["access"],
        "operation": "issue_create" if effect["sink"] == "github.issues.create" else "rolling_issue_upsert_or_close",
        "lock": dict(DIGEST_ISSUE_LOCK),
    }


def compatible_shared_claim(
    analysis: Mapping[str, Any], effect: Mapping[str, Any], resource: str
) -> dict[str, Any] | None:
    """Return complete source/action evidence, never infer it from a resource name."""
    contract = COMPATIBLE_SHARED_EFFECTS.get(resource)
    if (
        analysis.get("verdict") != "ALLOW"
        or "WORKFLOW_DIGEST_MISMATCH" in analysis.get("reason_codes", [])
        or not analysis.get("reviewed_unknowns_applied", False) and analysis.get("unknowns")
        or contract is None
        or effect.get("sink") != contract["sink"]
        or effect.get("access") != "external-write"
        or effect.get("resource") != resource
        or effect.get("path") != analysis.get("workflow")
        or "possible_resources" in effect
    ):
        return None
    for key, minimum in (("line", 1), ("step_index", 0)):
        if not isinstance(effect.get(key), int) or isinstance(effect.get(key), bool) or effect[key] < minimum:
            return None
    if not isinstance(effect.get("job"), str) or not effect["job"]:
        return None
    if effect.get("step_id", "") != "" and not isinstance(effect.get("step_id"), str):
        return None
    if resource == "github:app:qillqaq:installation-token" and not effect.get("step_id"):
        return None
    if not EXACT_DIGEST.fullmatch(str(analysis.get("source_sha256", ""))):
        return None
    if dependency_source_digests(analysis).get(analysis["workflow"]) != analysis["source_sha256"]:
        return None
    pin = str(effect.get("action_commit", ""))
    if resource == "github:app:qillqaq:installation-token":
        locality = analysis.get("app_token_job_local")
        if (
            pin != contract["action_commit"]
            or not isinstance(locality, dict)
            or not isinstance(locality.get(effect["job"]), dict)
            or locality[effect["job"]].get("step_id") != effect.get("step_id")
            or not isinstance(locality[effect["job"]].get("same_job_references"), int)
            or locality[effect["job"]]["same_job_references"] < 1
        ):
            return None
    elif resource == "stepsecurity:monitor:szl-holdings/.github":
        if pin not in contract["action_commits"]:
            return None
    else:
        return None
    expected_inputs = contract["canonical_inputs_sha256"].get(pin, [])
    if (
        not EXACT_DIGEST.fullmatch(str(effect.get("canonical_inputs_sha256", "")))
        or effect["canonical_inputs_sha256"] not in expected_inputs
    ):
        return None
    source = analysis.get("_source")
    if (
        not isinstance(source, bytes)
        or sha256_bytes(source) != analysis["source_sha256"]
        or analysis.get("_source_sha256") != analysis["source_sha256"]
    ):
        return None
    try:
        fresh = analyze_workflow_source(source.decode("utf-8", errors="strict"), path=analysis["workflow"])
    except (GateError, UnicodeError):
        return None
    candidates = [
        item.public() for item in fresh["effects"]
        if item.public() == {**effect, "step_id": effect.get("step_id", "")}
        or "step_id" not in effect and item.public() == effect
    ]
    if len(candidates) != 1:
        return None
    # Rebuild the source/action binding from the exact parsed occurrence.
    rebound = {"effects": [dict(effect)]}
    bind_compatible_action_claims(rebound, source, fresh)
    if rebound["effects"][0] != effect:
        return None
    return {
        "workflow": analysis["workflow"],
        "source_sha256": analysis["source_sha256"],
        "resource": resource,
        "path": effect["path"],
        "line": effect["line"],
        "job": effect["job"],
        "step_index": effect["step_index"],
        "step_id": effect.get("step_id", ""),
        "action_commit": pin,
        "canonical_inputs_sha256": effect["canonical_inputs_sha256"],
        "sink": effect["sink"],
        "access": effect["access"],
    }


def digest_controller_effects(
    content: bytes,
) -> tuple[list[RawEffect], list[UnknownEffect]]:
    """Bind known writes without waiving the controller's remaining unknowns."""
    effects, unknowns = python_effects(content.decode("utf-8"), path=DIGEST_CONTROLLER)
    tree = ast.parse(content)
    upsert = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upsert_issue"
    )
    for node in ast.walk(upsert):
        if not isinstance(node, ast.Call) or dotted_name(node.func) != "_request_json":
            continue
        keywords = {item.arg: item.value for item in node.keywords if item.arg is not None}
        operation = _constant_template(keywords["operation"]) or ""
        method = _constant_template(keywords.get("method", ast.Constant(value="GET")))
        if method in MUTATING_HTTP_VERBS:
            sink = "github.issues.create" if operation == "create rolling CI health issue" else "github.issues.update"
            effects.append(RawEffect(
                sink, "external-write", DIGEST_CONTROLLER, node.lineno,
                DIGEST_ISSUE_RESOURCE,
            ))
            unknowns.append(UnknownEffect(
                "GITHUB_TARGET_UNRESOLVED", DIGEST_CONTROLLER, node.lineno
            ))
    # This controller's sole POST is the configured notification webhook. Its
    # dynamic destination remains an unknown; do not discard the effect or
    # fabricate a literal Slack target during exact-source admission.
    effects = [
        RawEffect("http.post", effect.access, effect.path, effect.line, "http:configured-notification:unresolved")
        if effect.sink == "http.post" and not effect.resource else effect
        for effect in effects
    ]
    return effects, unknowns


def bind_declaration(
    workflow_path: str,
    source: bytes,
    analysis: dict[str, Any],
    declaration: Mapping[str, Any],
    dependency_blobs: Mapping[str, bytes],
) -> dict[str, Any]:
    reasons: set[str] = set()
    if sha256_bytes(source) != declaration["source_sha256"]:
        reasons.add("WORKFLOW_DIGEST_MISMATCH")
    if analysis["credentials"] != declaration["credentials"]:
        reasons.add("CREDENTIAL_BINDING_MISMATCH")

    required = declaration["required_controls"]
    if not set(required["triggers"]).issubset(analysis["triggers"]):
        reasons.add("REQUIRED_TRIGGER_MISSING")
    for control in (
        "contents_read",
        "no_explicit_secrets",
        "concurrency",
        "protected_ref",
        "exact_sha",
        "expected_before",
        "readback",
    ):
        if required[control] and not analysis["controls"][control]:
            reasons.add(f"CONTROL_{control.upper()}_MISSING")
    # Only the exact reviewed SARIF upload job may hold a write grant; any
    # other write, or a missing exemption list, still denies.
    scoped_writes = set(analysis.get("scoped_write_permissions", []))
    write_permissions = {
        permission
        for permission in analysis["permissions"]
        if permission.endswith(":write") and permission not in scoped_writes
    }
    # Only the estate dead-man supervisor or the exact rolling CI-health issue
    # controller may hold this narrow repository grant. Changing the workflow
    # credential placement or the controller's issue destination fails closed.
    rolling_issue_scope = (
        write_permissions == {"issues:write"}
        and workflow_path in DIGEST_ISSUE_WORKFLOWS
        and digest_issue_scope(source, workflow_path, dependency_blobs)
    )
    if rolling_issue_scope:
        analysis["scoped_write_permissions"] = sorted(
            set(analysis.get("scoped_write_permissions", [])) | {"issues:write"}
        )
        analysis["rolling_issue_serialized"] = dict(DIGEST_ISSUE_LOCK)
    elif (
        write_permissions == {"issues:write"}
        and workflow_path == ".github/workflows/estate-deadman.yml"
    ):
        analysis["scoped_write_permissions"] = sorted(
            set(analysis.get("scoped_write_permissions", [])) | {"issues:write"}
        )
    elif write_permissions:
        reasons.add("GITHUB_WRITE_PERMISSION_PRESENT")

    trusted_expected = declaration["trusted_transitives"]
    trusted_observed = {
        path for path in analysis["dependencies"] if path in TRUSTED_TOOL_PATHS
    }
    if trusted_observed != set(trusted_expected):
        reasons.add("TRUSTED_TRANSITIVE_SET_MISMATCH")
    for path, expected_digest in trusted_expected.items():
        content = dependency_blobs.get(path)
        if content is None or sha256_bytes(content) != expected_digest:
            reasons.add("TRUSTED_TRANSITIVE_DIGEST_MISMATCH")

    all_effects = list(analysis["effects"])
    all_unknowns = list(analysis["unknowns"])
    runtime_contract = workflow_path in {RUNTIME_PUBLISHER, RUNTIME_WITNESS}
    if runtime_contract:
        validator = dependency_blobs.get(RUNTIME_VALIDATOR)
        if validator is None or sha256_bytes(validator) != RUNTIME_VALIDATOR_DIGEST:
            all_unknowns.append(UnknownEffect("CANONICAL_RUNTIME_VALIDATOR_MISMATCH", workflow_path, 1))
        if workflow_path == RUNTIME_WITNESS:
            try:
                callee, _ = parse_workflow_yaml(dependency_blobs.get(RUNTIME_PUBLISHER, b"").decode("utf-8"))
                valid_callee = canonical_runtime_profile(callee) and runtime_signing_job(callee)
            except (GateError, UnicodeError, TypeError, AttributeError):
                valid_callee = False
            if not valid_callee:
                all_unknowns.append(UnknownEffect("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", RUNTIME_PUBLISHER, 1))
        else:
            # Optional prune is a distinct deletion effect on the guarded
            # COPY-derived file set. Count the logical invocation site, not
            # batches/retries; no repository deletion authority is admitted.
            all_effects.append(RawEffect("hf.space.files.prune", "external-write", workflow_path, 1,
                                        "huggingface:space:SZLHOLDINGS/a11oy:copy-derived-files"))
    seismic_contract = workflow_path in {SEISMIC_PUBLISHER, SEISMIC_WITNESS}
    if seismic_contract:
        validator = dependency_blobs.get(SEISMIC_VALIDATOR)
        if validator is None or sha256_bytes(validator) != SEISMIC_VALIDATOR_DIGEST:
            all_unknowns.append(UnknownEffect("CANONICAL_RUNTIME_VALIDATOR_MISMATCH", workflow_path, 1))
        if workflow_path == SEISMIC_WITNESS:
            try:
                source_text = dependency_blobs[SEISMIC_PUBLISHER].decode("utf-8")
                callee, _ = parse_workflow_yaml(source_text)
                valid_callee = seismic_publisher_profile(source_text, callee)
            except (KeyError, GateError, UnicodeError, TypeError, AttributeError):
                valid_callee = False
            if not valid_callee:
                all_unknowns.append(UnknownEffect("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", SEISMIC_PUBLISHER, 1))
    the_grid_contract = workflow_path in {THE_GRID_PUBLISHER, THE_GRID_WITNESS}
    if the_grid_contract:
        validator = dependency_blobs.get(THE_GRID_VALIDATOR)
        if validator is None or sha256_bytes(validator) != THE_GRID_VALIDATOR_DIGEST:
            all_unknowns.append(UnknownEffect("CANONICAL_RUNTIME_VALIDATOR_MISMATCH", workflow_path, 1))
        if workflow_path == THE_GRID_WITNESS:
            try:
                source_text = dependency_blobs[THE_GRID_PUBLISHER].decode("utf-8")
                callee, _ = parse_workflow_yaml(source_text)
                valid_callee = the_grid_publisher_profile(source_text, callee)
            except (KeyError, GateError, UnicodeError, TypeError, AttributeError):
                valid_callee = False
            if not valid_callee:
                all_unknowns.append(UnknownEffect(
                    "CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", THE_GRID_PUBLISHER, 1))
    constellation_contract = workflow_path in {CONSTELLATION_PUBLISHER, CONSTELLATION_WITNESS}
    if constellation_contract:
        validator = dependency_blobs.get(CONSTELLATION_VALIDATOR)
        if validator is None or sha256_bytes(validator) != CONSTELLATION_VALIDATOR_DIGEST:
            all_unknowns.append(UnknownEffect("CANONICAL_RUNTIME_VALIDATOR_MISMATCH", workflow_path, 1))
        if workflow_path == CONSTELLATION_WITNESS:
            try:
                source_text = dependency_blobs[CONSTELLATION_PUBLISHER].decode("utf-8")
                callee, _ = parse_workflow_yaml(source_text)
                valid_callee = constellation_publisher_profile(source_text, callee)
            except (KeyError, GateError, UnicodeError, TypeError, AttributeError):
                valid_callee = False
            if not valid_callee:
                all_unknowns.append(UnknownEffect(
                    "CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED", CONSTELLATION_PUBLISHER, 1))
    for dependency in analysis["dependencies"]:
        content = dependency_blobs.get(dependency)
        if content is None:
            all_unknowns.append(
                UnknownEffect("LOCAL_DEPENDENCY_MISSING", workflow_path, 1)
            )
            continue
        if dependency in TRUSTED_TOOL_PATHS:
            continue
        if workflow_path == RUNTIME_WITNESS and dependency == RUNTIME_PUBLISHER:
            # Bound exact local callee, not generic recursive reusable support.
            # Publishing jobs are unreachable under literal boolean true.
            all_unknowns.append(UnknownEffect("SCRIPT_SOURCE_REVIEW_REQUIRED", dependency, 1))
            continue
        if workflow_path == SEISMIC_WITNESS and dependency == SEISMIC_PUBLISHER:
            # Only contract-only validation and exact-source comparison are
            # reachable from the pinned local witness.
            all_unknowns.append(UnknownEffect("SCRIPT_SOURCE_REVIEW_REQUIRED", dependency, 1))
            continue
        if workflow_path == THE_GRID_WITNESS and dependency == THE_GRID_PUBLISHER:
            # Only contract-only validation and exact-source comparison are
            # reachable from the pinned local witness.
            all_unknowns.append(UnknownEffect("SCRIPT_SOURCE_REVIEW_REQUIRED", dependency, 1))
            continue
        if workflow_path == CONSTELLATION_WITNESS and dependency == CONSTELLATION_PUBLISHER:
            # Only contract-only validation and exact-source comparison are
            # reachable from the pinned local witness.
            all_unknowns.append(UnknownEffect("SCRIPT_SOURCE_REVIEW_REQUIRED", dependency, 1))
            continue
        if (
            rolling_issue_scope
            and dependency == DIGEST_CONTROLLER
            and digest_controller_contract(content)
        ):
            dep_effects, dep_unknowns = digest_controller_effects(content)
        else:
            dep_effects, dep_unknowns = analyze_dependency(dependency, content)
        if workflow_path == RUNTIME_PUBLISHER and dependency in RUNTIME_TOOLS:
            dep_effects = [RawEffect(item.sink, item.access, item.path, item.line,
                ("huggingface:space:SZLHOLDINGS/a11oy:release-variables"
                 if item.sink == "sdk.huggingface.add_space_variable"
                 and dependency == RUNTIME_RELEASE_VARIABLES_TOOL
                 else "huggingface:space:SZLHOLDINGS/a11oy:source-variable:SZL_GIT_SHA"
                 if item.sink == "sdk.huggingface.add_space_variable"
                 else "huggingface:space:SZLHOLDINGS/a11oy")
                if item.sink in {"sdk.repository.create_commit", "sdk.huggingface.add_space_variable", "sdk.huggingface.restart_space"}
                else item.resource) for item in dep_effects]
        if workflow_path == SEISMIC_PUBLISHER and dependency in SEISMIC_TOOLS:
            dep_effects = [RawEffect(item.sink, item.access, item.path, item.line,
                ("huggingface:space:SZLHOLDINGS/szl-seismic-review:source-variable:SZL_SOURCE_REVISION"
                 if item.sink == "sdk.huggingface.add_space_variable"
                 else "huggingface:space:SZLHOLDINGS/szl-seismic-review")
                if item.sink in {"sdk.repository.create_commit", "sdk.huggingface.add_space_variable",
                                 "sdk.huggingface.restart_space"}
                else item.resource) for item in dep_effects]
        if workflow_path == THE_GRID_PUBLISHER and dependency in THE_GRID_TOOLS:
            dep_effects = [RawEffect(item.sink, item.access, item.path, item.line,
                "huggingface:space:SZLHOLDINGS/the-grid"
                if item.sink in {"sdk.repository.create_commit", "sdk.huggingface.restart_space"}
                else item.resource) for item in dep_effects]
        if workflow_path == CONSTELLATION_PUBLISHER and dependency in CONSTELLATION_TOOLS:
            dep_effects = [RawEffect(item.sink, item.access, item.path, item.line,
                "huggingface:space:SZLHOLDINGS/szl-receipt-constellation"
                if item.sink in {"sdk.repository.create_commit", "sdk.huggingface.restart_space"}
                else item.resource) for item in dep_effects]
        all_effects.extend(dep_effects)
        all_unknowns.extend(dep_unknowns)
    # Preserve multiplicity through binding too, including separate Python
    # calls on one line. Conservative duplicate observations must not erase
    # real call sites and silently reduce an admitted mutation budget.
    all_effects = sorted(all_effects)
    all_unknowns = sorted(set(all_unknowns))
    unreviewable = any(item.code in NON_REVIEWABLE_UNKNOWN_CODES for item in all_unknowns)
    if unreviewable:
        reasons.add("UNREVIEWABLE_EFFECT_BOUNDARY")
    # Owner-reviewed exact bytes: unknowns are accepted only when every pinned file
    # matches its digest and the observed unknown set equals the reviewed set.
    reviewed = declaration.get("reviewed_unknowns") or {}
    unknowns_reviewed = False
    if reviewed and all_unknowns and not unreviewable:
        pins_ok = True
        for pinned_path, pinned_digest in reviewed["files"].items():
            blob = source if pinned_path == workflow_path else dependency_blobs.get(pinned_path)
            if blob is None or sha256_bytes(blob) != pinned_digest:
                pins_ok = False
        observed = set()
        for item in all_unknowns:
            public = item.public()
            observed.add(f"{public['code']}@{public['path']}:{public['line']}")
        if not pins_ok:
            reasons.add("REVIEWED_UNKNOWN_PIN_MISMATCH")
        elif observed == set(reviewed["unknowns"]):
            unknowns_reviewed = True
        else:
            reasons.add("REVIEWED_UNKNOWN_SET_MISMATCH")
    if all_unknowns and not unknowns_reviewed:
        reasons.add("UNKNOWN_EFFECT")

    declarations = {
        (item["sink"], tuple(item["possible_resources"]) if "possible_resources" in item else item["resource"], item["access"]): item
        for item in declaration["effects"]
    }
    counts: Counter[tuple[str, str | tuple[str, ...], str]] = Counter()
    bound_effects: list[dict[str, Any]] = []
    lifecycle_targets = (
        lifecycle_possible_resources(source, dependency_blobs)
        if workflow_path == LIFECYCLE_WORKFLOW else None
    )
    if workflow_path == LIFECYCLE_WORKFLOW and lifecycle_targets is None:
        reasons.add("TARGET_CHOICE_SET_MISMATCH")
    for effect in all_effects:
        is_lifecycle_write = (
            workflow_path == LIFECYCLE_WORKFLOW
            and effect.path == LIFECYCLE_CONTROLLER
            and effect.sink == "sdk.huggingface.update_repo_settings"
            and effect.access == "external-write"
        )
        if is_lifecycle_write:
            candidates = [
                key for key in declarations
                if key[0] == effect.sink and key[2] == effect.access
                and isinstance(key[1], tuple)
            ]
        else:
            candidates = [
                key for key in declarations
                if key[0] == effect.sink and key[2] == effect.access
                and isinstance(key[1], str)
                and (not effect.resource or key[1] == effect.resource)
            ]
        if len(candidates) != 1:
            reasons.add(
                "UNDECLARED_EFFECT" if not candidates else "AMBIGUOUS_EFFECT_BINDING"
            )
            continue
        key = candidates[0]
        if is_lifecycle_write and key[1] != lifecycle_targets:
            reasons.add("TARGET_CHOICE_SET_MISMATCH")
        counts[key] += 1
        if isinstance(key[1], tuple):
            bound_effects.append({**effect.public(), "possible_resources": list(key[1])})
        else:
            bound_effects.append({**effect.public(), "resource": key[1]})
    for key, declared in declarations.items():
        count = counts[key]
        if count == 0:
            reasons.add("OVERBROAD_EFFECT_DECLARATION")
        elif count > declared["max_calls"]:
            reasons.add("MUTATION_BUDGET_EXCEEDED")

    external_writes = sum(
        count for key, count in counts.items() if key[2] == "external-write"
    )
    if external_writes > declaration["max_external_writes"]:
        reasons.add("EXTERNAL_WRITE_BUDGET_EXCEEDED")

    # One observation stream supplies both declarations and conflict census.
    # A denied workflow's raw records remain conservative conflict evidence.
    census_effects = []
    for raw_effect in all_effects:
        matches = [
            key for key in declarations
            if key[0] == raw_effect.sink and key[2] == raw_effect.access
            and (isinstance(key[1], tuple) or not raw_effect.resource or key[1] == raw_effect.resource)
        ]
        public = raw_effect.public()
        if len(matches) == 1 and isinstance(matches[0][1], tuple):
            public["possible_resources"] = list(matches[0][1])
        elif len(matches) == 1:
            public["resource"] = matches[0][1]
        census_effects.append(public)
    bind_compatible_action_claims(bound={"effects": bound_effects}, source=source, raw=analysis)

    bound = {
        "workflow": workflow_path,
        "intent_id": declaration["intent_id"],
        "source_sha256": sha256_bytes(source),
        "triggers": analysis["triggers"],
        "permissions": analysis["permissions"],
        "credential_names": analysis["credentials"],
        "controls": analysis["controls"],
        "dependencies": [
            {"path": path, "sha256": sha256_bytes(dependency_blobs[path])}
            for path in analysis["dependencies"]
            if path in dependency_blobs
        ],
        # Internal-only exact bytes are stripped before public receipt assembly.
        # Compatibility must re-read source occurrences, not trust hand-edited
        # derived evidence. Their digest is bound here and checked at use.
        "_source": source,
        "_source_sha256": sha256_bytes(source),
        "effects": sorted(
            bound_effects,
            key=lambda item: (
                item["sink"],
                item.get("resource", "|".join(item.get("possible_resources", []))),
                item["path"],
                item["line"],
            ),
        ),
        "census_effects": sorted(
            census_effects,
            key=lambda item: (
                item["sink"], item.get("resource", "|".join(item.get("possible_resources", []))),
                item["path"], item["line"],
                item.get("job", ""), item.get("step_index", -1),
            ),
        ),
        "unknowns": [item.public() for item in all_unknowns],
        "reviewed_unknowns_applied": unknowns_reviewed,
        "external_write_sites": external_writes,
        "reason_codes": sorted(reasons),
        "verdict": "DENY" if reasons else "ALLOW",
    }
    token_locality = app_token_job_locality(source, analysis)
    if token_locality is not None:
        bound["app_token_job_local"] = token_locality
    if rolling_issue_scope:
        bound["rolling_issue_serialized"] = dict(DIGEST_ISSUE_LOCK)
    if scoped_writes:
        bound["scoped_write_permissions"] = sorted(scoped_writes)
    return bound


def public_analysis(analysis: Mapping[str, Any]) -> dict[str, Any]:
    """Remove internal source witnesses at every public receipt boundary."""
    return {key: value for key, value in analysis.items()
            if key not in {"_source", "_source_sha256"}}


def effect_signature(item: Mapping[str, Any]) -> tuple[str, tuple[str, ...], str]:
    resources = item.get("possible_resources")
    return (
        str(item["sink"]),
        tuple(resources) if resources is not None else (str(item["resource"]),),
        str(item["access"]),
    )


def conflict_resource(resource: str) -> str:
    # A whole-Space writer conflicts with a settings/contents writer on that Space.
    if resource.startswith("huggingface:space:"):
        return ":".join(resource.split(":")[:3])
    return resource


# These classes describe independent provider-side occurrences, not a shared
# mutable document. Every other external-write collision remains a conflict.
# The exact source/pin recognizers and per-workflow budgets remain mandatory.
COMPATIBLE_SHARED_EFFECTS: Mapping[str, Mapping[str, Any]] = {
    "github:app:qillqaq:installation-token": {
        "sink": "github.app.installation_token.issue",
        "semantics": "independent_issuance_with_own_token_post_revocation_attempt",
        "action_commit": "f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc",
        "post_blob_git_sha1": "9c992e7956d103e35a9d2ccf5e2d58b589212fd4",
        "canonical_inputs_sha256": {
            "f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc": [
                "sha256:70726f91c4cdc043cf3c0a14c9d4394afa2b77c0692e8ad48083ab902a5df3d4",
                "sha256:e9d03f67ad277d7f9c05132dd96df9486d44ca0018ebba5bcd1c4333ddbe3151",
            ],
        },
    },
    "stepsecurity:monitor:szl-holdings/.github": {
        "sink": "runner.guard.telemetry",
        "semantics": "independent_job_observation_event_attempts",
        "action_commits": [
            "05e31511f85b41b11d1cf0ef85d0992719546e2c",
            "a0aec960f8e7f7f2a0335a089fb53d28a4bedeab",
            "ccd8616d44fd3846e67624a50d5aad6d37bf2d25",
            "e14015d583714f6e62063499dc959a02595150a1",
        ],
        "canonical_inputs_sha256": {
            "a0aec960f8e7f7f2a0335a089fb53d28a4bedeab": [
                "sha256:95333e42c79e563ac3ed534459aa5ab2cf63a17ac4e4c82e41b4d2d62e707cd6",
                "sha256:c04fe96b22b65e2f3a0a50bd03cbcec52a2fef875257901690d9540d8a68a184",
            ],
        },
    },
}


def bind_compatible_action_claims(
    bound: dict[str, Any], source: bytes, raw: Mapping[str, Any]
) -> None:
    """Bind each existing action observation without line-based aliasing."""
    for effect in bound["effects"]:
        contract = COMPATIBLE_SHARED_EFFECTS.get(effect.get("resource", ""))
        if (
            contract is None
            or effect.get("sink") != contract["sink"]
            or "job" not in effect
            or "step_index" not in effect
            or "action_commit" not in effect
            or "canonical_inputs_sha256" not in effect
        ):
            continue
        # RawEffect.public() propagated the exact parsed job/step identity.
        # Re-read the exact YAML occurrence; never reconstruct it from line.
        try:
            document, lines = parse_workflow_yaml(source.decode("utf-8", errors="strict"))
            job_name = effect["job"]
            index = effect["step_index"]
            step = document["jobs"][job_name]["steps"][index]
            action = step["uses"]
            inputs = step.get("with", {})
            if (
                not isinstance(action, str)
                or action.rsplit("@", 1)[1] != effect["action_commit"]
                or effect.get("step_id", "") != step.get("id", "")
                or lines[("jobs", job_name, "steps", index, "uses")] != effect["line"]
                or not isinstance(inputs, dict)
                or any(not isinstance(key, str) or not isinstance(value, str) for key, value in inputs.items())
            ):
                effect.pop("action_commit", None)
                continue
            if effect["sink"] == "github.app.installation_token.issue":
                valid = qillqaq_token_inputs_reviewed(inputs)
            else:
                canonical = harden_runner_inputs_reviewed(inputs)
                valid = canonical is not None and action in STEPSECURITY_HARDEN_RUNNER_ACTIONS
                inputs = canonical or inputs
            expected = canonical_action_inputs(action, inputs)
            if not valid or expected != effect["canonical_inputs_sha256"]:
                effect.pop("action_commit", None)
        except (GateError, KeyError, IndexError, TypeError, UnicodeError):
            effect.pop("action_commit", None)


def dependency_source_digests(
    analysis: Mapping[str, Any]
) -> dict[str, str]:
    result = {
        item["path"]: item["sha256"]
        for item in analysis.get("dependencies", [])
        if isinstance(item, dict) and isinstance(item.get("path"), str)
        and isinstance(item.get("sha256"), str)
    }
    workflow = analysis.get("workflow")
    source_digest = analysis.get("source_sha256")
    if isinstance(workflow, str) and EXACT_DIGEST.fullmatch(str(source_digest)):
        result[workflow] = source_digest
    return result


def compatible_shared_effect(
    resource: str,
    claims: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Return exact occurrence-bound evidence or None for an exclusive claim."""
    contract = COMPATIBLE_SHARED_EFFECTS.get(resource)
    if contract is None or len(claims) < 2:
        return None
    for claim in claims:
        if (
            not isinstance(claim, dict)
            or claim.get("sink") != contract["sink"]
            or claim.get("access") != "external-write"
            or set(claim) != {
                "workflow", "source_sha256", "resource", "path", "line", "job",
                "step_index", "step_id", "action_commit", "canonical_inputs_sha256",
                "sink", "access",
            }
            or not isinstance(claim.get("workflow"), str)
            or not EXACT_DIGEST.fullmatch(str(claim.get("source_sha256", "")))
            or not EXACT_DIGEST.fullmatch(str(claim.get("canonical_inputs_sha256", "")))
            or claim["canonical_inputs_sha256"] not in contract["canonical_inputs_sha256"].get(claim["action_commit"], [])
            or claim["action_commit"] != (
                contract["action_commit"] if resource == "github:app:qillqaq:installation-token"
                else claim["action_commit"]
            )
            or resource == "stepsecurity:monitor:szl-holdings/.github"
            and claim["action_commit"] not in contract["action_commits"]
        ):
            return None
    ordered = sorted(
        (dict(claim) for claim in claims),
        key=lambda claim: (
            claim["workflow"], claim["path"], claim["line"],
            claim["job"], claim["step_index"], claim["action_commit"],
        ),
    )
    return {
        "resource": resource,
        "sink": contract["sink"],
        "access": "external-write",
        "semantics": contract["semantics"],
        "claims": ordered,
        "evidence": {
            key: value for key, value in contract.items()
            if key not in {"sink", "canonical_inputs_sha256"}
        },
        "limit": (
            "Independent source occurrences only; no proof of provider success, "
            "token revocation, telemetry delivery/persistence, quota availability, "
            "authorization, correctness, or runtime health."
        ),
    }


def effect_conflicts(
    analyses: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_workflow = {analysis.get("workflow"): analysis for analysis in analyses}
    if len(by_workflow) != len(analyses):
        raise GateError("CONFLICT_CENSUS_INVALID", "workflow analyses must be unique")
    claims: dict[str, list[dict[str, Any]]] = {}
    for analysis in analyses:
        workflow = analysis.get("workflow")
        if not isinstance(workflow, str):
            raise GateError("CONFLICT_CENSUS_INVALID", "workflow identity is required")
        for effect in analysis.get("census_effects", analysis["effects"]):
            possible = "possible_resources" in effect
            resources = effect.get("possible_resources", [effect.get("resource")])
            # A recognized but undeclared mutation may have no target. Keep a
            # conservative unresolved claim rather than crashing the receipt.
            # A unique compatible sink may identify a *potential* collision,
            # but compatible_shared_claim still requires the literal resource.
            if resources == [None]:
                candidates = [
                    candidate for candidate, contract in COMPATIBLE_SHARED_EFFECTS.items()
                    if effect.get("sink") == contract["sink"]
                ]
                resources = candidates if len(candidates) == 1 else [
                    "unresolved:" + str(effect.get("sink") or "unknown-effect")
                ]
            if (
                not isinstance(resources, list) or not resources
                or any(not isinstance(item, str) or not item for item in resources)
            ):
                raise GateError("CONFLICT_CENSUS_INVALID", "effect resource is invalid")
            for target in resources:
                resource = conflict_resource(target)
                claim = {
                    "workflow": workflow,
                    "sink": effect.get("sink", ""),
                    "access": effect.get("access", ""),
                    "path": effect.get("path"),
                    "line": effect.get("line"),
                    "possible_resources": possible,
                    "source_sha256": analysis.get("source_sha256"),
                    "effect": effect,
                }
                claims.setdefault(resource, []).append(claim)
    found: list[dict[str, Any]] = []
    compatible: list[dict[str, Any]] = []
    for resource, resource_claims in sorted(claims.items()):
        workflows = {claim["workflow"] for claim in resource_claims}
        if len(workflows) < 2 or "external-write" not in {claim["access"] for claim in resource_claims}:
            continue
        if resource == DIGEST_ISSUE_RESOURCE and workflows == DIGEST_ISSUE_WORKFLOWS:
            issue_claims = []
            for claim in resource_claims:
                evidence = rolling_issue_effect_claim(by_workflow[claim["workflow"]], claim)
                if evidence is None:
                    break
                issue_claims.append(evidence)
            else:
                # Keep the exemption in compatibility evidence; never silently
                # discard a real rolling-issue write from the receipt.
                compatible.append({
                    "resource": resource,
                    "sink": "github.issues.serialized_upsert",
                    "access": "external-write",
                    "semantics": "non_cancelling_job_lock_on_one_rolling_issue",
                    "claims": sorted(issue_claims, key=lambda claim: (claim["workflow"], claim["path"], claim["line"], claim["sink"])),
                    "limit": "Static lock/source evidence only; not queue ordering, issue correctness, notification delivery, or a live run.",
                })
                continue
        typed_claims = [
            compatible_shared_claim(
                by_workflow[claim["workflow"]], claim["effect"], resource,
            )
            for claim in resource_claims
        ]
        shared = (
            compatible_shared_effect(resource, typed_claims)
            if all(claim is not None for claim in typed_claims) else None
        )
        if shared is not None:
            compatible.append(shared)
            continue
        found.append({
            "resource": resource,
            "claims": sorted(
                ({key: value for key, value in claim.items() if key not in {"possible_resources", "effect"}} for claim in resource_claims),
                key=lambda claim: (
                    claim["workflow"], str(claim.get("path")), str(claim.get("line")),
                    claim.get("sink", ""), claim.get("access", ""),
                ),
            ),
            "code": "CROSS_WORKFLOW_RESOURCE_CONFLICT",
        })
    return found, compatible


def conflicts(analyses: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compatibility-preserving interface for existing offline reviewers."""
    return effect_conflicts(analyses)[0]


def declared_conflict_census(
    root: Path, head: str, policy: Mapping[str, Any],
    selected_analyses: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Independently analyze every declared writer, including unchanged files."""
    selected_by_workflow = {
        item["workflow"]: item for item in selected_analyses
    }
    if len(selected_by_workflow) != len(selected_analyses):
        raise GateError("CONFLICT_CENSUS_INVALID", "selected workflow analyses must be unique")
    missing: list[str] = []
    census_analyses: list[dict[str, Any]] = []
    for workflow, declaration in sorted(policy["workflow_declarations"].items()):
        blob = git_blob(root, head, workflow)
        if blob is None:
            if workflow not in selected_by_workflow:
                raise GateError("CONFLICT_CENSUS_INCOMPLETE", "undeclared deletion lacks a denial record")
            # The selected DENY record remains authoritative; a deleted writer
            # cannot contribute a head-side operation to the resource census.
            missing.append(workflow)
            continue
        if workflow in selected_by_workflow:
            census_analyses.append(dict(selected_by_workflow[workflow]))
            continue
        raw = analyze_workflow_source(blob.decode("utf-8", errors="strict"), path=workflow)
        dependencies = {
            path: content
            for path in raw["dependencies"]
            if (content := git_blob(root, head, path)) is not None
        }
        bound = bind_declaration(workflow, blob, raw, declaration, dependencies)
        # Unknown/denied analyses still expose recognized writes. They cannot
        # create compatibility, but neither may they erase a potential conflict.
        census_analyses.append(bound)
    conflicts_found, compatible = effect_conflicts(census_analyses)
    census_analyses = [public_analysis(analysis) for analysis in census_analyses]
    return {
        "head_revision": head,
        "head_tree": git_tree(root, head),
        "scope": "all_policy_declared_workflows",
        "workflow_count": len(census_analyses),
        "deleted_declared_workflows": missing,
        "workflow_sha256": {
            item["workflow"]: item["source_sha256"] for item in census_analyses
        },
        "selected_verdict_counts": dict(sorted(Counter(item["verdict"] for item in census_analyses).items())),
        "reason_codes": sorted({code for item in census_analyses for code in item.get("reason_codes", [])}),
        "analyses": census_analyses,
        "conflicts": conflicts_found,
        "compatible_shared_effects": compatible,
    }


def analyze_repository(
    root: Path,
    *,
    base_revision: str,
    head_revision: str,
    policy_path: str,
    as_of: date,
) -> dict[str, Any]:
    root = root.resolve()
    if git_output(root, ["rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise GateError("SHALLOW_REPOSITORY", "complete Git history is required")
    base = resolve_commit(root, base_revision)
    head = resolve_commit(root, head_revision)
    common = merge_base(root, base, head)
    changes, diff_digest = changed_objects(root, common, head)
    paths = [str(item["path"]) for item in changes]
    assert_changed_path_uniqueness(root, head, paths)
    changed_set = set(paths)
    trust_root_changes = sorted(changed_set & TRUST_ROOT_PATHS)
    policy_repo_path = safe_repo_path(policy_path)
    policy_authority = head if trust_root_changes else base
    policy_blob = git_blob(root, policy_authority, policy_repo_path)
    if policy_blob is None:
        raise GateError("POLICY_UNREADABLE", "authority commit lacks the effect policy")
    policy = load_policy_bytes(policy_blob, as_of=as_of)

    head_workflows = [
        path
        for path in git_paths(root, head, ".github/workflows")
        if path.endswith((".yml", ".yaml"))
    ]
    selected: set[str] = {
        path
        for path in paths
        if path.startswith(".github/workflows/")
        and path.endswith((".yml", ".yaml"))
    }
    for workflow in head_workflows:
        blob = git_blob(root, head, workflow)
        if blob is None:
            continue
        dependencies = set(
            workflow_dependencies(blob.decode("utf-8", errors="strict"), path=workflow)
        )
        if dependencies & changed_set:
            selected.add(workflow)
    if policy_repo_path in changed_set:
        selected.update(policy["workflow_declarations"])
    if trust_root_changes:
        selected.update(policy["workflow_declarations"])

    reason_codes: set[str] = set()
    analyses: list[dict[str, Any]] = []
    for workflow in sorted(selected):
        head_blob = git_blob(root, head, workflow)
        if head_blob is None:
            reason_codes.add("WORKFLOW_DELETION_DENIED")
            analyses.append(
                {
                    "workflow": workflow,
                    "verdict": "DENY",
                    "reason_codes": ["WORKFLOW_DELETION_DENIED"],
                    "effects": [],
                    "unknowns": [],
                }
            )
            continue
        declaration = policy["workflow_declarations"].get(workflow)
        if declaration is None:
            reason_codes.add("WORKFLOW_DECLARATION_MISSING")
            analyses.append(
                {
                    "workflow": workflow,
                    "source_sha256": sha256_bytes(head_blob),
                    "verdict": "DENY",
                    "reason_codes": ["WORKFLOW_DECLARATION_MISSING"],
                    "effects": [],
                    "unknowns": [],
                }
            )
            continue
        source = head_blob.decode("utf-8", errors="strict")
        raw = analyze_workflow_source(source, path=workflow)
        dependencies: dict[str, bytes] = {}
        for dependency in raw["dependencies"]:
            blob = git_blob(root, head, dependency)
            if blob is not None:
                dependencies[dependency] = blob
        analysis = bind_declaration(
            workflow, head_blob, raw, declaration, dependencies
        )

        base_blob = git_blob(root, common, workflow)
        base_effects: set[tuple[str, tuple[str, ...], str]] = set()
        if base_blob is not None:
            base_raw = analyze_workflow_source(
                base_blob.decode("utf-8", errors="strict"), path=workflow
            )
            base_effects = {
                (effect.sink, (effect.resource,), effect.access)
                for effect in base_raw["effects"]
                if effect.resource
            }
        head_effects = {effect_signature(effect) for effect in analysis["effects"]}
        analysis["delta"] = {
            "added": [
                {"sink": sink, **({"resource": resources[0]} if len(resources) == 1 else {"possible_resources": list(resources)}), "access": access}
                for sink, resources, access in sorted(head_effects - base_effects)
            ],
            "removed": [
                {"sink": sink, **({"resource": resources[0]} if len(resources) == 1 else {"possible_resources": list(resources)}), "access": access}
                for sink, resources, access in sorted(base_effects - head_effects)
            ],
        }
        analyses.append(analysis)
        reason_codes.update(analysis["reason_codes"])

    # Selected workflows describe the change. Conflict/compatibility decisions
    # always use the complete independent declared-writer census at this head.
    census = declared_conflict_census(root, head, policy, analyses)
    conflict_records = census["conflicts"]
    compatible_shared_effects = census["compatible_shared_effects"]
    reason_codes.update(census["reason_codes"])
    if census["selected_verdict_counts"].get("DENY"):
        reason_codes.add("CONFLICT_CENSUS_INCOMPLETE")
    if conflict_records:
        reason_codes.add("CROSS_WORKFLOW_RESOURCE_CONFLICT")
    covered_paths = set(selected)
    for analysis in analyses:
        covered_paths.update(
            item["path"] for item in analysis.get("dependencies", [])
        )
    executable_prefixes = (
        ".github/scripts/",
        ".github/actions/",
        ".github/data/",
        ".github/workflows/",
        "scripts/",
        "tools/",
        "actions/",
    )
    unbound_executable_changes = sorted(
        path
        for path in paths
        if path.startswith(executable_prefixes)
        and path not in covered_paths
        and path not in TRUST_ROOT_PATHS
    )
    if unbound_executable_changes:
        reason_codes.add("UNBOUND_EXECUTABLE_CHANGE")
    # A PR that touches a trust root must not launder DENY verdicts of other workflows
    # into REVIEW_REQUIRED. Denials of non-trust-root workflows stay hard.
    untrusted_denials = sorted(
        str(item.get("workflow"))
        for item in analyses
        if isinstance(item, dict)
        and item.get("verdict") == "DENY"
        and str(item.get("workflow")) not in TRUST_ROOT_PATHS
    )
    if trust_root_changes and untrusted_denials:
        reason_codes.add("TRUST_ROOT_BUNDLED_WITH_DENIED_WORKFLOW")
    hard_reasons = {
        "WORKFLOW_DELETION_DENIED",
        "WORKFLOW_DECLARATION_MISSING",
        "WORKFLOW_DIGEST_MISMATCH",
        "TRUSTED_TRANSITIVE_DIGEST_MISMATCH",
        "TRUSTED_TRANSITIVE_SET_MISMATCH",
        "REVIEWED_UNKNOWN_PIN_MISMATCH",
        "REVIEWED_UNKNOWN_SET_MISMATCH",
        "TARGET_CHOICE_SET_MISMATCH",
        "TRUST_ROOT_BUNDLED_WITH_DENIED_WORKFLOW",
        "UNREVIEWABLE_EFFECT_BOUNDARY",
    }
    if reason_codes & hard_reasons:
        verdict = "DENY"
    elif trust_root_changes:
        reason_codes.add("TRUST_ROOT_CHANGED_REVIEW_REQUIRED")
        verdict = "REVIEW_REQUIRED"
    elif reason_codes:
        verdict = "DENY"
    else:
        verdict = "ALLOW"
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "base_revision": base,
        "head_revision": head,
        "merge_base": common,
        "base_tree": git_tree(root, base),
        "head_tree": git_tree(root, head),
        "diff_sha256": diff_digest,
        "checker": {
            "path": ".github/scripts/control_plane_effect_gate.py",
            "base_sha256": (
                sha256_bytes(base_checker)
                if (base_checker := git_blob(
                    root, base, ".github/scripts/control_plane_effect_gate.py"
                )) is not None
                else None
            ),
            "head_sha256": (
                sha256_bytes(head_checker)
                if (head_checker := git_blob(
                    root, head, ".github/scripts/control_plane_effect_gate.py"
                )) is not None
                else None
            ),
        },
        "policy": {
            "path": policy_repo_path,
            "authority_revision": policy_authority,
            "sha256": policy["_sha256"],
            "schema": policy["schema"],
            "valid_from": policy["valid_from"],
            "valid_until": policy["valid_until"],
        },
        "changed_paths": paths,
        "changed_objects": changes,
        "trust_root_changes": trust_root_changes,
        "unbound_executable_changes": unbound_executable_changes,
        "analyses": [
            public_analysis(analysis) for analysis in analyses
        ],
        "conflicts": conflict_records,
        "compatible_shared_effects": compatible_shared_effects,
        "conflict_census": {
            key: value for key, value in census.items() if key != "analyses"
        },
        "reason_codes": sorted(reason_codes),
        "verdict": verdict,
        "claim": (
            (
                "VERIFIED_STATIC_EFFECT_BOUNDARY"
                if selected
                else "NO_DECLARED_CONTROL_PLANE_EFFECT_CHANGE"
            )
            if verdict == "ALLOW"
            else (
                "TRUST_ROOT_CHANGED_REVIEW_REQUIRED"
                if verdict == "REVIEW_REQUIRED"
                else "DENIED_STATIC_EFFECT_BOUNDARY"
            )
        ),
        "claim_limit": (
            "Bounded reviewed grammar only; no arbitrary-program formal proof."
        ),
        "provider_calls_performed": False,
        "secret_values_requested": False,
        "secret_values_recorded": False,
    }
    receipt["decision_digest"] = sha256_bytes(canonical_bytes(receipt))
    return receipt


def failure_receipt(base: str, head: str, exc: Exception) -> dict[str, Any]:
    code = exc.code if isinstance(exc, GateError) else "INTERNAL_ANALYZER_FAILURE"
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "base_revision": base if EXACT_SHA.fullmatch(base) else "UNRESOLVED",
        "head_revision": head if EXACT_SHA.fullmatch(head) else "UNRESOLVED",
        "analyses": [],
        "conflicts": [],
        "reason_codes": [code],
        "verdict": "DENY",
        "claim": "DENIED_STATIC_EFFECT_BOUNDARY",
        "claim_limit": (
            "Bounded reviewed grammar only; no arbitrary-program formal proof."
        ),
        "provider_calls_performed": False,
        "secret_values_requested": False,
        "secret_values_recorded": False,
    }
    receipt["decision_digest"] = sha256_bytes(canonical_bytes(receipt))
    return receipt


def write_receipt(path: Path, receipt: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".control-plane-effect-", suffix=".json", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(canonical_bytes(receipt))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path("."))
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)

    try:
        receipt = analyze_repository(
            args.repository_root,
            base_revision=args.base,
            head_revision=args.head,
            policy_path=args.policy,
            as_of=args.as_of,
        )
    except Exception as exc:
        receipt = failure_receipt(args.base, args.head, exc)
    write_receipt(args.report, receipt)
    sys.stdout.buffer.write(canonical_bytes(receipt))
    return {"ALLOW": 0, "DENY": 2, "REVIEW_REQUIRED": 3}[receipt["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
