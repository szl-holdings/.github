#!/usr/bin/env python3
"""Adversarial, network-free tests for the bounded control-plane effect gate."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock


CHECKER_PATH = Path(__file__).with_name("control_plane_effect_gate.py")
SPEC = importlib.util.spec_from_file_location("control_plane_effect_gate", CHECKER_PATH)
assert SPEC is not None and SPEC.loader is not None
gate = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = gate
SPEC.loader.exec_module(gate)

AS_OF = date(2026, 9, 24)
WORKFLOW_PATH = ".github/workflows/fixture.yml"
POLICY_PATH = ".github/data/control_plane_effect_policy.json"
CHECKER_REPO_PATH = ".github/scripts/control_plane_effect_gate.py"
CHECKOUT_ACTION = (
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
)
CHECKOUT_RESOURCE = "github:repository:szl-holdings/.github:contents"
UPLOAD_ACTION = (
    "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a"
)


def workflow(*, name: str = "fixture", extra_step: str = "") -> bytes:
    return (
        f'name: {name}\n'
        '"on": [pull_request, merge_group, push]\n'
        "permissions:\n"
        "  contents: read\n"
        "concurrency:\n"
        "  group: fixture\n"
        "jobs:\n"
        "  fixture:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - uses: {CHECKOUT_ACTION}\n"
        f"{extra_step}"
    ).encode("utf-8")


def effect_signature(effect):
    return (
        effect.sink, effect.access, effect.path, effect.line, effect.resource,
        effect.job, effect.step_index, effect.step_id,
    )


def policy_for(
    source: bytes,
    *,
    workflow_path: str = WORKFLOW_PATH,
    credentials: list[str] | None = None,
    extra_resources: list[dict[str, str]] | None = None,
    extra_effects: list[dict[str, object]] | None = None,
    max_external_writes: int = 0,
) -> dict[str, object]:
    return {
        "schema": gate.POLICY_SCHEMA,
        "valid_from": "2026-08-30",
        "valid_until": "2026-11-30",
        "default_decision": "deny",
        "unknown_effect": "deny",
        "wildcard_resources": "deny",
        "workflow_declarations": {
            workflow_path: {
                "intent_id": "fixture-effect-contract-v1",
                "valid_until": "2026-11-30",
                "source_sha256": gate.sha256_bytes(source),
                "credentials": credentials or [],
                "resources": [
                    {"key": CHECKOUT_RESOURCE, "access": "read"},
                    *(extra_resources or []),
                ],
                "effects": [
                    {
                        "sink": "github.contents.checkout",
                        "resource": CHECKOUT_RESOURCE,
                        "access": "read",
                        "max_calls": 1,
                    },
                    *(extra_effects or []),
                ],
                "max_external_writes": max_external_writes,
                "required_controls": {
                    "triggers": ["pull_request", "merge_group", "push"],
                    "contents_read": True,
                    "no_explicit_secrets": credentials is None,
                    "concurrency": True,
                    "protected_ref": False,
                    "exact_sha": False,
                    "expected_before": False,
                    "readback": False,
                },
                "trusted_transitives": {},
            }
        },
    }


def policy_bytes(policy: dict[str, object]) -> bytes:
    return (json.dumps(policy, sort_keys=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )


class TemporaryRepository:
    """A two-commit Git fixture with no remotes or global identity dependency."""

    def __init__(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="cp-ebom-test-")
        self.root = Path(self._temporary.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.git("config", "core.filemode", "true")
        self.git("config", "commit.gpgsign", "false")

    def __enter__(self) -> TemporaryRepository:
        return self

    def __exit__(self, *_args: object) -> None:
        self._temporary.cleanup()

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return result.stdout.strip()

    def write(self, path: str, data: bytes) -> None:
        target = self.root.joinpath(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def install_baseline(self, source: bytes | None = None) -> str:
        content = source or workflow()
        self.write(WORKFLOW_PATH, content)
        self.write(POLICY_PATH, policy_bytes(policy_for(content)))
        return self.commit("fixture baseline")


def analyze(root: Path, base: str, head: str) -> dict[str, object]:
    return gate.analyze_repository(
        root,
        base_revision=base,
        head_revision=head,
        policy_path=POLICY_PATH,
        as_of=AS_OF,
    )


def bind_source(
    source: bytes,
    *,
    candidate: dict[str, object] | None = None,
    dependencies: dict[str, bytes] | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Exercise analysis with a policy bound to the actual adversarial source."""
    declaration = gate.load_policy_bytes(
        policy_bytes(candidate or policy_for(source)), as_of=AS_OF
    )["workflow_declarations"][WORKFLOW_PATH]
    parsed = gate.analyze_workflow_source(source.decode("utf-8"), path=WORKFLOW_PATH)
    bound = gate.bind_declaration(
        WORKFLOW_PATH, source, parsed, declaration, dependencies or {}
    )
    return parsed, bound


def reviewed_policy_for(
    source: bytes,
    *,
    dependencies: dict[str, bytes] | None = None,
    credentials: list[str] | None = None,
) -> dict[str, object]:
    """Pin the observed unknown set so denials cannot depend on missing review."""
    candidate = policy_for(source, credentials=credentials)
    parsed = gate.analyze_workflow_source(source.decode("utf-8"), path=WORKFLOW_PATH)
    unknowns = list(parsed["unknowns"])
    for path, content in (dependencies or {}).items():
        _effects, dependency_unknowns = gate.analyze_dependency(path, content)
        unknowns.extend(dependency_unknowns)
    files = {WORKFLOW_PATH: gate.sha256_bytes(source)}
    files.update({path: gate.sha256_bytes(content) for path, content in (dependencies or {}).items()})
    candidate["workflow_declarations"][WORKFLOW_PATH]["reviewed_unknowns"] = {
        "files": files,
        "unknowns": sorted({f"{item.code}@{item.path}:{item.line}" for item in unknowns}),
    }
    return candidate


class PolicyAndPathTests(unittest.TestCase):
    def assert_gate_code(self, expected: str, function: object) -> None:
        with self.assertRaises(gate.GateError) as raised:
            function()
        self.assertEqual(raised.exception.code, expected)

    def test_policy_duplicate_key_is_rejected_even_when_values_match(self) -> None:
        self.assert_gate_code(
            "POLICY_DUPLICATE_KEY",
            lambda: gate.strict_json(b'{"schema":"one","schema":"one"}'),
        )

    def test_policy_nonfinite_numbers_are_rejected(self) -> None:
        for value in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(value=value):
                self.assert_gate_code(
                    "POLICY_NONFINITE_NUMBER",
                    lambda: gate.strict_json(b'{"budget":' + value + b"}"),
                )

    def test_policy_unknown_key_cannot_extend_authority(self) -> None:
        candidate = policy_for(workflow())
        candidate["ignore_paths"] = ["**"]
        self.assert_gate_code(
            "POLICY_SCHEMA_INVALID",
            lambda: gate.load_policy_bytes(policy_bytes(candidate), as_of=AS_OF),
        )

    def test_wildcard_resource_is_rejected(self) -> None:
        candidate = policy_for(workflow())
        declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
        declaration["resources"][0]["key"] = "github:*"
        self.assert_gate_code(
            "WILDCARD_RESOURCE_DENIED",
            lambda: gate.load_policy_bytes(policy_bytes(candidate), as_of=AS_OF),
        )

    def test_path_normalization_is_never_silent(self) -> None:
        for unsafe in (
            "../outside.yml",
            ".github/../outside.yml",
            "./.github/workflows/fixture.yml",
            ".github//workflows/fixture.yml",
            ".github\\workflows\\fixture.yml",
            "/absolute/fixture.yml",
            "C:/absolute/fixture.yml",
            ".github/workflows/cafe\u0301.yml",
            ".github/workflows/fixture.yml\x00",
        ):
            with self.subTest(unsafe=repr(unsafe)):
                self.assert_gate_code(
                    "UNSAFE_PATH", lambda: gate.safe_repo_path(unsafe)
                )

    def test_commit_inputs_require_full_lowercase_object_ids(self) -> None:
        with TemporaryRepository() as fixture:
            commit = fixture.install_baseline()
            for unsafe in ("HEAD", commit[:12], commit.upper(), "0" * 40):
                with self.subTest(revision=unsafe):
                    self.assert_gate_code(
                        "REVISION_INVALID",
                        lambda: gate.resolve_commit(fixture.root, unsafe),
                    )
            self.assertEqual(gate.resolve_commit(fixture.root, commit), commit)


class SinkRecognitionTests(unittest.TestCase):
    def test_local_json_path_is_not_truncated_to_javascript(self) -> None:
        source = "python gate.py --policy .github/data/control_plane_effect_policy.json"
        self.assertEqual(
            gate.workflow_dependencies(source),
            [".github/data/control_plane_effect_policy.json"],
        )

    def test_github_local_uses_prefix_resolves_to_one_git_path(self) -> None:
        self.assertEqual(
            gate.workflow_dependencies(
                "uses: ./.github/workflows/reusable-production-readiness.yml"
            ),
            [".github/workflows/reusable-production-readiness.yml"],
        )

    def test_unclassified_shell_commands_cannot_earn_allow(self) -> None:
        for command in (
            "aws s3 cp artifact s3://bucket/key",
            "wget --post-data=data https://example.invalid/write",
            "bash -c true",
        ):
            with self.subTest(command=command):
                _effects, unknowns = gate.shell_effects(
                    command, path="scripts/fixture.sh"
                )
                self.assertIn(
                    "SHELL_COMMAND_UNCLASSIFIED",
                    {item.code for item in unknowns},
                )

    def test_unclassified_python_process_api_cannot_earn_allow(self) -> None:
        _effects, unknowns = gate.python_effects(
            "import os\nos.popen(123)\n", path="scripts/fixture.py"
        )
        self.assertIn(
            "PYTHON_SOURCE_REVIEW_REQUIRED",
            {item.code for item in unknowns},
        )

    def test_unparsed_javascript_dependency_cannot_earn_allow(self) -> None:
        _effects, unknowns = gate.analyze_dependency(
            "scripts/fixture.js",
            b"fetch(url, {\n  method: 'POST'\n})\n",
        )
        self.assertIn(
            "SCRIPT_SOURCE_REVIEW_REQUIRED",
            {item.code for item in unknowns},
        )

    def test_known_action_has_exact_read_effect(self) -> None:
        observed = gate.analyze_workflow_source(
            workflow().decode("utf-8"), path=WORKFLOW_PATH
        )
        self.assertEqual(
            [(item.sink, item.resource, item.access) for item in observed["effects"]],
            [("github.contents.checkout", CHECKOUT_RESOURCE, "read")],
        )
        self.assertEqual(observed["unknowns"], [])

    def test_unknown_and_local_actions_fail_closed(self) -> None:
        source = workflow(
            extra_step=(
                "      - uses: unreviewed/action@"
                + "a" * 40
                + "\n"
                "      - uses: ./.github/actions/local\n"
            )
        )
        observed = gate.analyze_workflow_source(
            source.decode("utf-8"), path=WORKFLOW_PATH
        )
        codes = {item.code for item in observed["unknowns"]}
        self.assertIn("UNCLASSIFIED_EXTERNAL_ACTION", codes)
        self.assertIn("LOCAL_ACTION_UNSUPPORTED", codes)

    def test_shell_dynamic_method_and_eval_are_unknown(self) -> None:
        _effects, unknowns = gate.shell_effects(
            'curl -X "$METHOD" https://example.invalid/api\n'
            'eval "$NEXT_COMMAND"\n',
            path="scripts/fixture.sh",
        )
        codes = {item.code for item in unknowns}
        self.assertIn("CURL_DYNAMIC_METHOD", codes)
        self.assertIn("DYNAMIC_EXECUTION", codes)

    def test_shell_upload_shorthand_is_an_external_write(self) -> None:
        effects, unknowns = gate.shell_effects(
            "curl --data payload https://example.invalid/api",
            path="scripts/fixture.sh",
        )
        self.assertIn(
            "HTTP_TARGET_UNRESOLVED", {item.code for item in unknowns}
        )
        self.assertEqual(
            [(effect.sink, effect.access) for effect in effects],
            [("http.post", "external-write")],
        )

    def test_python_mutator_and_dynamic_subprocess(self) -> None:
        effects, unknowns = gate.python_effects(
            "api.update_repo_settings(repo_id='SZLHOLDINGS/demo')\n"
            "subprocess.run(command, check=True)\n",
            path="scripts/fixture.py",
        )
        self.assertIn(
            ("sdk.huggingface.update_repo_settings", "external-write"),
            {(effect.sink, effect.access) for effect in effects},
        )
        self.assertIn(
            "PYTHON_DYNAMIC_SUBPROCESS", {item.code for item in unknowns}
        )

    def test_dynamic_python_http_method_is_not_a_read(self) -> None:
        _effects, unknowns = gate.python_effects(
            "requests.request(method, url)\n",
            path="scripts/fixture.py",
        )
        self.assertTrue(unknowns)

    def test_alias_import_cannot_launder_python_post(self) -> None:
        effects, unknowns = gate.python_effects(
            "from requests import post as send\nsend(url, data=payload)\n",
            path="scripts/fixture.py",
        )
        self.assertTrue(
            effects or unknowns,
            "an aliased HTTP call must be classified or explicitly unknown",
        )

    def test_python_heredoc_mutation_is_detected(self) -> None:
        source = workflow(
            extra_step=(
                "      - run: |\n"
                "          python <<'PY'\n"
                "          import requests\n"
                "          requests.post('https://example.invalid/api')\n"
                "          PY\n"
            )
        )
        observed = gate.analyze_workflow_source(
            source.decode("utf-8"), path=WORKFLOW_PATH
        )
        self.assertTrue(
            "http.post" in {effect.sink for effect in observed["effects"]}
            or observed["unknowns"],
            "inline Python must be classified as a write or fail closed as unknown",
        )

    def test_isolated_inline_python_keeps_effect_inventory(self) -> None:
        legacy = (
            "python <<'PY'\nimport requests\n"
            "requests.post('https://example.invalid/api')\nPY\n"
        )
        isolated = legacy.replace("python ", "python -I ", 1)
        legacy_effects, legacy_unknowns = gate.inline_python_blocks(legacy, path=WORKFLOW_PATH, start_line=1)
        effects, unknowns = gate.inline_python_blocks(isolated, path=WORKFLOW_PATH, start_line=1)
        self.assertIn(("http.post", "external-write"), {(item.sink, item.access) for item in effects})
        self.assertEqual(effects, legacy_effects)
        self.assertEqual(unknowns, legacy_unknowns)


class DeclarationTests(unittest.TestCase):
    def test_generic_http_endpoint_cannot_be_bound_to_arbitrary_resource(self) -> None:
        source = workflow(
            extra_step=(
                "      - run: curl -X POST https://example.invalid/elsewhere\n"
            )
        )
        candidate = policy_for(
            source,
            extra_resources=[
                {"key": "huggingface:space:SZLHOLDINGS/approved", "access": "external-write"}
            ],
            extra_effects=[
                {
                    "sink": "http.post",
                    "resource": "huggingface:space:SZLHOLDINGS/approved",
                    "access": "external-write",
                    "max_calls": 1,
                }
            ],
            max_external_writes=1,
        )
        declaration = gate.load_policy_bytes(
            policy_bytes(candidate), as_of=AS_OF
        )["workflow_declarations"][WORKFLOW_PATH]
        parsed = gate.analyze_workflow_source(
            source.decode("utf-8"), path=WORKFLOW_PATH
        )
        bound = gate.bind_declaration(WORKFLOW_PATH, source, parsed, declaration, {})
        self.assertEqual(bound["verdict"], "DENY")
        self.assertTrue(bound["reason_codes"])

    def test_unbudgeted_effect_is_denied(self) -> None:
        source = workflow(extra_step="      - run: git push origin main\n")
        declaration = gate.load_policy_bytes(
            policy_bytes(policy_for(source)), as_of=AS_OF
        )["workflow_declarations"][WORKFLOW_PATH]
        parsed = gate.analyze_workflow_source(
            source.decode("utf-8"), path=WORKFLOW_PATH
        )
        bound = gate.bind_declaration(WORKFLOW_PATH, source, parsed, declaration, {})
        self.assertEqual(bound["verdict"], "DENY")
        self.assertIn("UNDECLARED_EFFECT", bound["reason_codes"])

    def test_extra_declared_effect_is_overbroad(self) -> None:
        source = workflow()
        candidate = policy_for(
            source,
            extra_resources=[
                {"key": "github:release:fixture", "access": "external-write"}
            ],
            extra_effects=[
                {
                    "sink": "github.release.create",
                    "resource": "github:release:fixture",
                    "access": "external-write",
                    "max_calls": 1,
                }
            ],
        )
        declaration = gate.load_policy_bytes(
            policy_bytes(candidate), as_of=AS_OF
        )["workflow_declarations"][WORKFLOW_PATH]
        parsed = gate.analyze_workflow_source(
            source.decode("utf-8"), path=WORKFLOW_PATH
        )
        bound = gate.bind_declaration(WORKFLOW_PATH, source, parsed, declaration, {})
        self.assertEqual(bound["verdict"], "DENY")
        self.assertIn("OVERBROAD_EFFECT_DECLARATION", bound["reason_codes"])

    def test_conflicting_external_writers_are_named(self) -> None:
        effect = {
            "sink": "http.post",
            "resource": "huggingface:space:SZLHOLDINGS/fixture",
            "access": "external-write",
        }
        found = gate.conflicts(
            [
                {"workflow": ".github/workflows/a.yml", "effects": [copy.copy(effect)]},
                {"workflow": ".github/workflows/b.yml", "effects": [copy.copy(effect)]},
            ]
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["code"], "CROSS_WORKFLOW_RESOURCE_CONFLICT")


class YamlBoundaryRegressionTests(unittest.TestCase):
    def assert_source_denied(
        self,
        source: bytes,
        *,
        reason: str,
        candidate: dict[str, object] | None = None,
        dependencies: dict[str, bytes] | None = None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        parsed, bound = bind_source(source, candidate=candidate, dependencies=dependencies)
        self.assertEqual(bound["source_sha256"], gate.sha256_bytes(source))
        self.assertNotIn("WORKFLOW_DIGEST_MISMATCH", bound["reason_codes"])
        self.assertEqual(bound["verdict"], "DENY")
        self.assertIn(reason, bound["reason_codes"])
        return parsed, bound

    def test_same_line_flow_checkouts_preserve_distinct_call_occurrences(self) -> None:
        prefix = workflow().decode().split("jobs:\n", 1)[0]
        checkout = f"{{uses: {CHECKOUT_ACTION}}}"
        for jobs in (
            f"jobs: {{fixture: {{runs-on: ubuntu-latest, steps: [{checkout}, {checkout}]}}}}\n",
            "jobs: {"
            + ", ".join(
                f"{name}: {{runs-on: ubuntu-latest, steps: [{checkout}]}}"
                for name in ("first", "second")
            ) + "}\n",
        ):
            with self.subTest(jobs=jobs):
                source = (prefix + jobs).encode()
                candidate = policy_for(source)
                parsed, bound = self.assert_source_denied(
                    source, reason="MUTATION_BUDGET_EXCEEDED", candidate=candidate
                )
                self.assertEqual(parsed["unknowns"], [])
                self.assertEqual(len(parsed["effects"]), 2)
                self.assertEqual(parsed["effects"][0], parsed["effects"][1])
                self.assertEqual(len(bound["effects"]), 2)
                # A sufficient fixture budget verifies that flow YAML remains supported.
                candidate["workflow_declarations"][WORKFLOW_PATH]["effects"][0]["max_calls"] = 2
                _parsed, allowed = bind_source(source, candidate=candidate)
                self.assertEqual(allowed["verdict"], "ALLOW")

    def test_same_line_flow_run_mutations_preserve_external_write_occurrences(self) -> None:
        prefix = workflow().decode().split("    steps:\n", 1)[0]
        command = "curl -X POST https://example.invalid/api"
        source = (
            prefix + f"    steps: [{{uses: {CHECKOUT_ACTION}}}, "
            + f"{{run: {json.dumps(command)}}}, {{run: {json.dumps(command)}}}]\n"
        ).encode()
        candidate = reviewed_policy_for(source)
        declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
        resource = "https:example.invalid/api"
        declaration["resources"].append({"key": resource, "access": "external-write"})
        declaration["effects"].append({
            "sink": "http.post", "resource": resource,
            "access": "external-write", "max_calls": 1,
        })
        declaration["max_external_writes"] = 1
        parsed, bound = self.assert_source_denied(
            source, reason="MUTATION_BUDGET_EXCEEDED", candidate=candidate
        )
        posts = [effect for effect in parsed["effects"] if effect.sink == "http.post"]
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0], posts[1])
        self.assertTrue(bound["reviewed_unknowns_applied"])
        self.assertIn("EXTERNAL_WRITE_BUDGET_EXCEEDED", bound["reason_codes"])
        self.assertEqual(bound["external_write_sites"], 2)
        declaration["effects"][-1]["max_calls"] = 2
        declaration["max_external_writes"] = 2
        _parsed, allowed = bind_source(source, candidate=candidate)
        self.assertEqual(allowed["verdict"], "ALLOW")

    def test_binding_preserves_same_line_dependency_call_occurrences(self) -> None:
        source = workflow(extra_step="      - run: python scripts/fixture.py\n")
        dependencies = {
            "scripts/fixture.py": (
                b"import requests\n"
                b"requests.post('https://example.invalid/api'); "
                b"requests.post('https://example.invalid/api')\n"
            )
        }
        candidate = reviewed_policy_for(source, dependencies=dependencies)
        declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
        resource = "https:example.invalid/api"
        declaration["resources"].append({"key": resource, "access": "external-write"})
        declaration["effects"].append({
            "sink": "http.post", "resource": resource,
            "access": "external-write", "max_calls": 1,
        })
        declaration["max_external_writes"] = 1
        _parsed, bound = self.assert_source_denied(
            source, reason="MUTATION_BUDGET_EXCEEDED", candidate=candidate,
            dependencies=dependencies,
        )
        self.assertTrue(bound["reviewed_unknowns_applied"])
        self.assertEqual(bound["external_write_sites"], 2)
        self.assertIn("EXTERNAL_WRITE_BUDGET_EXCEEDED", bound["reason_codes"])
        declaration["effects"][-1]["max_calls"] = 2
        declaration["max_external_writes"] = 2
        _parsed, allowed = bind_source(source, candidate=candidate, dependencies=dependencies)
        self.assertEqual(allowed["verdict"], "ALLOW")

    def test_run_spellings_and_decoded_commands_cannot_hide_git_push(self) -> None:
        for step in (
            "      - run : git push origin main\n",
            "      - 'run': git push origin main\n",
            '      - "run": git push origin main\n',
            '      - "r\\u0075n": git push origin main\n',
            "      - {run: git push origin main}\n",
            '      - {"r\\u0075n": "git \\u0070ush origin main"}\n',
        ):
            with self.subTest(step=step):
                source = workflow(extra_step=step)
                parsed, _bound = self.assert_source_denied(source, reason="UNDECLARED_EFFECT")
                self.assertIn(
                    ("git.remote.push", "external-write"),
                    {(item.sink, item.access) for item in parsed["effects"]},
                )
                self.assertEqual(gate.run_blocks(source.decode("utf-8"))[0][1], "git push origin main")

    def test_uses_spellings_cannot_hide_known_external_action(self) -> None:
        for key in ("uses ", "'uses'", '"uses"', '"u\\u0073es"'):
            for flow in (False, True):
                with self.subTest(key=key, flow=flow):
                    entry = f"{key}: {UPLOAD_ACTION}"
                    source = workflow(extra_step="      - " + ("{" + entry + "}" if flow else entry) + "\n")
                    parsed, _bound = self.assert_source_denied(source, reason="UNDECLARED_EFFECT")
                    self.assertIn(
                        ("github.artifact.upload", "external-write"),
                        {(item.sink, item.access) for item in parsed["effects"]},
                    )

    def test_supported_yaml_spellings_keep_known_checkout_boundary(self) -> None:
        for checkout in (
            f"      - uses : {CHECKOUT_ACTION}\n",
            f"      - 'uses': '{CHECKOUT_ACTION}'\n",
            f'      - "u\\u0073es": "{CHECKOUT_ACTION}"\n',
            f"      - {{uses: {CHECKOUT_ACTION}}}\n",
        ):
            with self.subTest(checkout=checkout):
                source = workflow().replace(f"      - uses: {CHECKOUT_ACTION}\n".encode(), checkout.encode())
                source = source.replace(b'"on":', b"on:")
                parsed, bound = bind_source(source)
                self.assertEqual(parsed["triggers"], ["merge_group", "pull_request", "push"])
                self.assertEqual(parsed["unknowns"], [])
                self.assertEqual(bound["verdict"], "ALLOW")
                self.assertEqual(bound["effects"][0]["resource"], CHECKOUT_RESOURCE)

    def test_inline_and_write_all_permissions_cannot_hide_write_authority(self) -> None:
        for root_permission, job_permission, expected in (
            ("permissions: {contents: read, actions: write}\n", "", "actions:write"),
            ('"permi\\u0073sions": {contents: read, issues: write}\n', "", "issues:write"),
            ("permissions: write-all\n", "", "*:write"),
            ("permissions:\n  contents: read\n", "    permissions: {contents: read, id-token: write}\n", "id-token:write"),
            ("permissions:\n  contents: read\n", "    'permissions': write-all\n", "*:write"),
        ):
            with self.subTest(root=root_permission, job=job_permission):
                source = workflow().replace(b"permissions:\n  contents: read\n", root_permission.encode())
                source = source.replace(b"    steps:\n", job_permission.encode() + b"    steps:\n")
                parsed, _bound = self.assert_source_denied(source, reason="GITHUB_WRITE_PERMISSION_PRESENT")
                self.assertIn(expected, parsed["permissions"])

    def test_read_all_permissions_are_recognized_as_read(self) -> None:
        source = workflow().replace(b"permissions:\n  contents: read\n", b"permissions: read-all\n")
        parsed, bound = bind_source(source)
        self.assertEqual(parsed["permissions"], ["*:read"])
        self.assertEqual(bound["verdict"], "ALLOW")

    def test_secret_fallback_bracket_and_aggregate_expressions_are_detected(self) -> None:
        expressions = (
            ("secrets.HF_TOKEN || 'placeholder'", ["HF_TOKEN"], False),
            ("secrets['HF_TOKEN']", ["HF_TOKEN"], False),
            ("SeCrEtS['HF_TOKEN']", ["HF_TOKEN"], False),
            ("secrets[format('HF_{0}', 'TOKEN')]", [], True),
            ("toJSON(secrets)", [], True),
            ("github.token", ["GITHUB_TOKEN"], False),
            ("github['token']", ["GITHUB_TOKEN"], False),
            ('GITHUB["TOKEN"]', ["GITHUB_TOKEN"], False),
        )
        for expression, names, unresolved in expressions:
            with self.subTest(expression=expression):
                value = "$" + "{{ " + expression + " }}"
                source = workflow(extra_step="      - run: true\n        env:\n          FIXTURE_AUTH: " + json.dumps(value) + "\n")
                candidate = policy_for(source, credentials=names)
                parsed, _bound = self.assert_source_denied(source, reason="UNKNOWN_EFFECT", candidate=candidate)
                self.assertEqual(parsed["credentials"], names)
                self.assertFalse(parsed["controls"]["no_explicit_secrets"])
                self.assertIn("SECRET_EXPRESSION_REVIEW_REQUIRED", {item.code for item in parsed["unknowns"]})
                if unresolved:
                    reviewed = reviewed_policy_for(source, credentials=names)
                    self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=reviewed)

    def test_mixed_literal_and_dynamic_github_indexes_cannot_hide_possible_token(self) -> None:
        expression = "$" + "{{ github['ref'] && github[inputs.key] }}"
        source = workflow(extra_step="      - run: true\n        env:\n          FIXTURE_AUTH: " + json.dumps(expression) + "\n")
        candidate = reviewed_policy_for(source, credentials=[])
        parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
        self.assertEqual(parsed["credentials"], [])
        self.assertFalse(parsed["controls"]["no_explicit_secrets"])
        self.assertIn("SECRET_NAME_UNRESOLVED", {item.code for item in parsed["unknowns"]})
        self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_execution_contexts_cannot_be_waived_with_exact_unknown_pins(self) -> None:
        for addition, expected in (
            ("    services: {fixture: {image: 'example.invalid/fixture:latest'}}\n", "CONTAINER_EXECUTION_UNSUPPORTED"),
            ("    'services':\n      fixture:\n        image: example.invalid/fixture:latest\n", "CONTAINER_EXECUTION_UNSUPPORTED"),
            ("    container: example.invalid/fixture:latest\n", "CONTAINER_EXECUTION_UNSUPPORTED"),
            ('    "conta\\u0069ner": {image: "example.invalid/fixture:latest"}\n', "CONTAINER_EXECUTION_UNSUPPORTED"),
            ("    strategy: {matrix: {lane: [one, two]}}\n", "WORKFLOW_FANOUT_UNSUPPORTED"),
            ('    "stra\\u0074egy":\n      matrix:\n        lane: [one, two]\n', "WORKFLOW_FANOUT_UNSUPPORTED"),
        ):
            with self.subTest(addition=addition):
                source = workflow().replace(b"    steps:\n", addition.encode() + b"    steps:\n")
                candidate = reviewed_policy_for(source)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertIn(expected, {item.code for item in parsed["unknowns"]})
                self.assertIn("UNKNOWN_EFFECT", bound["reason_codes"])
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_reusable_workflow_cannot_be_waived_with_exact_unknown_pins(self) -> None:
        source = (
            "name: fixture\non: [pull_request, merge_group, push]\n"
            "permissions: {contents: read}\nconcurrency: {group: fixture}\n"
            "jobs:\n  fixture:\n    uses: elsewhere/automation/.github/workflows/fixture.yml@"
            + "a" * 40 + "\n"
        ).encode()
        candidate = reviewed_policy_for(source)
        parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
        self.assertIn("REUSABLE_WORKFLOW_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
        self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_unclassified_and_local_actions_cannot_be_waived_with_exact_pins(self) -> None:
        for action, expected in (
            ("unreviewed/action@" + "a" * 40, "UNCLASSIFIED_EXTERNAL_ACTION"),
            ("./.github/actions/local", "LOCAL_ACTION_UNSUPPORTED"),
        ):
            with self.subTest(action=action):
                source = workflow(extra_step=f"      - uses: {action}\n")
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=reviewed_policy_for(source))
                self.assertIn(expected, {item.code for item in parsed["unknowns"]})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_checkout_repository_override_binds_actual_repository(self) -> None:
        actual_resource = "github:repository:elsewhere/fixture:contents"
        source = workflow().replace(
            f"      - uses: {CHECKOUT_ACTION}\n".encode(),
            (f"      - uses: {CHECKOUT_ACTION}\n" + '        with: {"repos\\u0069tory": elsewhere/fixture}\n').encode(),
        )
        old_policy = reviewed_policy_for(source)
        parsed, _bound = self.assert_source_denied(source, reason="UNDECLARED_EFFECT", candidate=old_policy)
        self.assertEqual({item.resource for item in parsed["effects"]}, {actual_resource})
        corrected = copy.deepcopy(old_policy)
        declaration = corrected["workflow_declarations"][WORKFLOW_PATH]
        declaration["resources"][0]["key"] = actual_resource
        declaration["effects"][0]["resource"] = actual_resource
        _parsed, bound = bind_source(source, candidate=corrected)
        self.assertEqual(bound["verdict"], "ALLOW")
        self.assertEqual(bound["effects"][0]["resource"], actual_resource)
        self.assertTrue(bound["reviewed_unknowns_applied"])

    def test_upload_artifact_binds_literal_and_default_resource_names(self) -> None:
        old_resource = "github:actions:artifact:control-plane-effect"
        for inputs, actual_name in (
            ("", "artifact"),
            ("        with: {name: other-artifact}\n", "other-artifact"),
            ("        with: {NAME: other-artifact}\n", "other-artifact"),
        ):
            with self.subTest(inputs=inputs):
                source = workflow(extra_step=f"      - uses: {UPLOAD_ACTION}\n" + inputs)
                candidate = reviewed_policy_for(source) if inputs else policy_for(source)
                declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
                declaration["resources"].append({"key": old_resource, "access": "external-write"})
                declaration["effects"].append({"sink": "github.artifact.upload", "resource": old_resource, "access": "external-write", "max_calls": 1})
                declaration["max_external_writes"] = 1
                parsed, _bound = self.assert_source_denied(source, reason="UNDECLARED_EFFECT", candidate=candidate)
                actual_resource = "github:actions:artifact:" + actual_name
                self.assertIn(actual_resource, {item.resource for item in parsed["effects"]})
                declaration["resources"][-1]["key"] = actual_resource
                declaration["effects"][-1]["resource"] = actual_resource
                _parsed, corrected = bind_source(source, candidate=candidate)
                self.assertEqual(corrected["verdict"], "ALLOW")

    def bind_alignment_artifact(self, name: str, *, path: str = ".github/workflows/estate-one-fabric-alignment.yml", extra: str = "", resource: str | None = None) -> dict:
        source = workflow(extra_step=f"      - uses: {UPLOAD_ACTION}\n        with: {{name: {json.dumps(name)}{extra}}}\n")
        parsed = gate.analyze_workflow_source(source.decode(), path=path)
        resource = resource or "github:actions:artifact:estate-alignment-local"
        if name.startswith("estate-alignment-live-"):
            resource = "github:actions:artifact:estate-alignment-live"
        candidate = policy_for(source, workflow_path=path,
            extra_resources=[{"key": resource, "access": "external-write"}],
            extra_effects=[{"sink": "github.artifact.upload", "resource": resource, "access": "external-write", "max_calls": 1}],
            max_external_writes=1)
        declaration = candidate["workflow_declarations"][path]
        declaration["reviewed_unknowns"] = {
            "files": {path: gate.sha256_bytes(source)},
            "unknowns": sorted({f"{item.code}@{item.path}:{item.line}" for item in parsed["unknowns"]}),
        }
        normalized = gate.load_policy_bytes(policy_bytes(candidate), as_of=AS_OF)
        return gate.bind_declaration(path, source, parsed, normalized["workflow_declarations"][path], {})

    def test_theatre_retry_artifact_is_exact_and_non_destructive(self) -> None:
        path = ".github/workflows/finalize-hf-adaptive-theatre-v3.yml"
        name = "hf-adaptive-theatre-v3-final-${{ github.run_id }}-${{ github.run_attempt }}"
        resource = "github:actions:artifact:hf-adaptive-theatre-v3-final"
        bound = self.bind_alignment_artifact(name, path=path, resource=resource)
        self.assertEqual(bound["verdict"], "ALLOW")
        uploads = [item for item in bound["effects"] if item["sink"] == "github.artifact.upload"]
        self.assertEqual([item["resource"] for item in uploads], [resource])
        self.assertEqual(bound["external_write_sites"], 1)
        for changed_name, changed_path, extra in (
            (name, WORKFLOW_PATH, ""),
            (name, path.replace(".yml", ".yaml"), ""),
            (name.replace("-final-", "-other-"), path, ""),
            (name.replace("-${{ github.run_attempt }}", ""), path, ""),
            (name.replace("github.run_attempt", "inputs.destination"), path, ""),
            (name, path, ", overwrite: true"),
            (name, path, ", archive: false"),
        ):
            with self.subTest(name=changed_name, path=changed_path, extra=extra):
                denied = self.bind_alignment_artifact(changed_name, path=changed_path,
                                                     resource=resource, extra=extra)
                self.assertEqual(denied["verdict"], "DENY")

    def test_alignment_attempt_artifacts_bind_two_exact_namespaces(self) -> None:
        for name in ("estate-alignment-local", "estate-alignment-live"):
            with self.subTest(name=name):
                bound = self.bind_alignment_artifact(name + "-${{ github.run_id }}-${{ github.run_attempt }}")
                self.assertEqual(bound["verdict"], "ALLOW")
                uploads = [item for item in bound["effects"] if item["sink"] == "github.artifact.upload"]
                self.assertEqual(len(uploads), 1)
                self.assertEqual(uploads[0]["resource"], "github:actions:artifact:" + name)
                self.assertEqual(bound["external_write_sites"], 1)

    def test_alignment_artifact_templates_cannot_expand_source_or_destination(self) -> None:
        exact = "estate-alignment-local-${{ github.run_id }}-${{ github.run_attempt }}"
        for name, path in (
            (exact, WORKFLOW_PATH),
            (exact, ".github/workflows/estate-one-fabric-alignment.yaml"),
            (exact.replace("local", "other"), ".github/workflows/estate-one-fabric-alignment.yml"),
            (exact.replace("-${{ github.run_attempt }}", ""), ".github/workflows/estate-one-fabric-alignment.yml"),
            (exact.replace("github.run_attempt", "inputs.attempt"), ".github/workflows/estate-one-fabric-alignment.yml"),
            (exact.replace("github.run_id", "github.run_id || inputs.name"), ".github/workflows/estate-one-fabric-alignment.yml"),
            (exact + "-${{ github.repository }}", ".github/workflows/estate-one-fabric-alignment.yml"),
        ):
            with self.subTest(name=name, path=path):
                bound = self.bind_alignment_artifact(name, path=path)
                self.assertEqual(bound["verdict"], "DENY")
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", bound["reason_codes"])
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_alignment_attempt_artifacts_cannot_delete_or_overwrite(self) -> None:
        for extra in (", overwrite: true", ", OVERWRITE: true", ", archive: false"):
            with self.subTest(extra=extra):
                bound = self.bind_alignment_artifact(
                    "estate-alignment-local-${{ github.run_id }}-${{ github.run_attempt }}", extra=extra)
                self.assertEqual(bound["verdict"], "DENY")
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", bound["reason_codes"])
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_upload_overwrite_and_dynamic_names_remain_nonwaivable(self) -> None:
        for inputs in (
            "        with: {name: other-artifact, overwrite: true}\n",
            "        with: {NAME: other-artifact, OVERWRITE: true}\n",
            '        with: {name: "${{ github.repository }}"}\n',
            "        with: {name: other-artifact, archive: false}\n",
            "        with: {NAME: other-artifact, ARCHIVE: false}\n",
        ):
            with self.subTest(inputs=inputs):
                source = workflow(extra_step=f"      - uses: {UPLOAD_ACTION}\n" + inputs)
                candidate = reviewed_policy_for(source)
                _parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_action_inputs_with_additional_effects_remain_nonwaivable(self) -> None:
        setup_python = "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97"
        for action, inputs in (
            (CHECKOUT_ACTION, "{submodules: recursive}"),
            (CHECKOUT_ACTION, "{lfs: true}"),
            (CHECKOUT_ACTION, "{allow-unsafe-pr-checkout: true}"),
            (CHECKOUT_ACTION, "{github-server-url: 'https://elsewhere.invalid'}"),
            (CHECKOUT_ACTION, "{path: nested}"),
            (setup_python, "{cache: pip}"),
            (setup_python, "{CACHE: pip}"),
            (setup_python, "{cache-dependency-path: requirements.txt}"),
        ):
            with self.subTest(action=action, inputs=inputs):
                source = workflow(extra_step=f"      - uses: {action}\n        with: {inputs}\n")
                candidate = reviewed_policy_for(source)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_checkout_foreign_source_cannot_bind_local_dependency_bytes(self) -> None:
        dependencies = {"scripts/fixture.py": b"pass\n"}
        for inputs in ("{repository: elsewhere/fixture}", "{REPOSITORY: elsewhere/fixture}", "{ref: main}"):
            with self.subTest(inputs=inputs):
                source = workflow(extra_step="      - run: python scripts/fixture.py\n").replace(
                    f"      - uses: {CHECKOUT_ACTION}\n".encode(),
                    f"      - uses: {CHECKOUT_ACTION}\n        with: {inputs}\n".encode(),
                )
                candidate = reviewed_policy_for(source, dependencies=dependencies)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate, dependencies=dependencies)
                self.assertIn("CHECKOUT_SOURCE_BOUNDARY_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_action_input_case_collisions_are_nonwaivable(self) -> None:
        source = workflow(extra_step=f"      - uses: {UPLOAD_ACTION}\n        with: {{name: fixture, NAME: other-artifact}}\n")
        candidate = reviewed_policy_for(source)
        parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
        self.assertIn("WORKFLOW_SHAPE_INVALID", {item.code for item in parsed["unknowns"]})
        self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_unicode_action_input_names_cannot_alias_ascii_runtime_inputs(self) -> None:
        for spelling in ("\u017fubmodules", '"\\u017fubmodules"'):
            with self.subTest(spelling=spelling):
                source = workflow().replace(
                    f"      - uses: {CHECKOUT_ACTION}\n".encode(),
                    f"      - uses: {CHECKOUT_ACTION}\n        with: {{{spelling}: true}}\n".encode(),
                )
                candidate = reviewed_policy_for(source)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertIn("WORKFLOW_SHAPE_INVALID", {item.code for item in parsed["unknowns"]})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_action_auth_inputs_with_unresolved_sources_are_nonwaivable(self) -> None:
        setup_python = "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97"
        for action in (CHECKOUT_ACTION, setup_python):
            for input_name in ("token", "ssh-key"):
                for value, names in (
                    ("${{ vars.FIXTURE_AUTH }}", []),
                    ("${{ inputs.fixture_auth }}", []),
                    ("${{ env.FIXTURE_AUTH }}", []),
                    ("fixture-value", []),
                    ("${{ secrets.FIXTURE_AUTH || inputs.fallback }}", ["FIXTURE_AUTH"]),
                ):
                    with self.subTest(action=action, input_name=input_name, value=value):
                        step = f"      - uses: {action}\n        with: {{{input_name}: {json.dumps(value)}}}\n"
                        source = workflow().replace(f"      - uses: {CHECKOUT_ACTION}\n".encode(), step.encode()) if action == CHECKOUT_ACTION else workflow(extra_step=step)
                        candidate = reviewed_policy_for(source, credentials=names)
                        parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                        self.assertEqual(parsed["credentials"], names)
                        self.assertFalse(parsed["controls"]["no_explicit_secrets"])
                        self.assertIn("SECRET_NAME_UNRESOLVED", {item.code for item in parsed["unknowns"]})
                        self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_action_auth_inputs_with_declared_names_keep_exact_review_path(self) -> None:
        setup_python = "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97"
        for action in (CHECKOUT_ACTION, setup_python):
            for input_name in ("TOKEN", "SSH-KEY"):
                for value, names in (
                    ("${{ secrets.FIXTURE_AUTH }}", ["FIXTURE_AUTH"]),
                    ("${{ secrets['FIXTURE_AUTH'] }}", ["FIXTURE_AUTH"]),
                    ("${{ github.token }}", ["GITHUB_TOKEN"]),
                    ("${{ github['token'] || secrets.FIXTURE_AUTH }}", ["FIXTURE_AUTH", "GITHUB_TOKEN"]),
                ):
                    with self.subTest(action=action, input_name=input_name, value=value):
                        step = f"      - uses: {action}\n        with: {{{input_name}: {json.dumps(value)}}}\n"
                        source = workflow().replace(f"      - uses: {CHECKOUT_ACTION}\n".encode(), step.encode()) if action == CHECKOUT_ACTION else workflow(extra_step=step)
                        candidate = reviewed_policy_for(source, credentials=names)
                        if action == setup_python:
                            declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
                            declaration["resources"].append({"key": "runner:toolchain:python", "access": "local-write"})
                            declaration["effects"].append({"sink": "runner.toolchain.install", "resource": "runner:toolchain:python", "access": "local-write", "max_calls": 1})
                        parsed, bound = bind_source(source, candidate=candidate)
                        self.assertEqual(parsed["credentials"], names)
                        self.assertFalse(parsed["controls"]["no_explicit_secrets"])
                        self.assertNotIn("SECRET_NAME_UNRESOLVED", {item.code for item in parsed["unknowns"]})
                        self.assertEqual(bound["verdict"], "ALLOW")
                        self.assertTrue(bound["reviewed_unknowns_applied"])

    def test_dynamic_checkout_repository_cannot_be_reviewed_into_authority(self) -> None:
        expression = "$" + "{{ github.repository }}"
        source = workflow().replace(
            f"      - uses: {CHECKOUT_ACTION}\n".encode(),
            (f"      - uses: {CHECKOUT_ACTION}\n" + f'        with: {{repository: "{expression}"}}\n').encode(),
        )
        candidate = reviewed_policy_for(source)
        parsed, _bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
        self.assertIn("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
        self.assertEqual(parsed["effects"], [])

    def test_reviewed_current_exact_action_pins_keep_narrow_effects(self) -> None:
        actions = (
            ("step-security/harden-runner@05e31511f85b41b11d1cf0ef85d0992719546e2c",
             {"egress-policy": "audit"}, "runner.guard.configure", "runner:guard:egress"),
            ("actions/setup-node@820762786026740c76f36085b0efc47a31fe5020",
             {"node-version": "22", "package-manager-cache": "false"},
             "runner.toolchain.install", "runner:toolchain:node"),
        )
        for action, inputs, sink, resource in actions:
            with self.subTest(action=action):
                source = workflow(extra_step=f"      - uses: {action}\n        with: {json.dumps(inputs)}\n")
                candidate = reviewed_policy_for(source)
                declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
                declaration["resources"].append({"key": resource, "access": "local-write"})
                declaration["effects"].append({"sink": sink, "resource": resource, "access": "local-write", "max_calls": 1})
                telemetry = 1 if action.startswith("step-security/") else 0
                if telemetry:
                    declaration["resources"].append({"key": "stepsecurity:monitor:szl-holdings/.github", "access": "external-write"})
                    declaration["effects"].append({"sink": "runner.guard.telemetry", "resource": "stepsecurity:monitor:szl-holdings/.github", "access": "external-write", "max_calls": 1})
                    declaration["max_external_writes"] = 1
                parsed, bound = bind_source(source, candidate=candidate)
                self.assertEqual(bound["verdict"], "ALLOW")
                self.assertEqual(bound["external_write_sites"], telemetry)
                self.assertNotIn("UNCLASSIFIED_EXTERNAL_ACTION", {item.code for item in parsed["unknowns"]})

    def test_current_guard_cache_and_telemetry_are_not_hidden_as_local_effects(self) -> None:
        action = "step-security/harden-runner@05e31511f85b41b11d1cf0ef85d0992719546e2c"
        for mode, expected in (("audit", {"runner.guard.telemetry"}), ("block", {"runner.guard.telemetry", "github.cache.write"})):
            source = workflow(extra_step=f"      - uses: {action}\n        with: {{egress-policy: {mode}}}\n")
            parsed = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
            observed = {item.sink for item in parsed["effects"] if item.access == "external-write"}
            self.assertEqual(observed, expected)
            candidate = reviewed_policy_for(source)
            declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
            declaration["resources"].append({"key": "runner:guard:egress", "access": "local-write"})
            declaration["effects"].append({"sink": "runner.guard.configure", "resource": "runner:guard:egress", "access": "local-write", "max_calls": 1})
            _parsed, bound = bind_source(source, candidate=candidate)
            self.assertEqual(bound["verdict"], "DENY")
            self.assertIn("UNDECLARED_EFFECT", bound["reason_codes"])

    def test_current_action_pin_does_not_admit_cache_auth_or_policy_effects(self) -> None:
        node = "actions/setup-node@820762786026740c76f36085b0efc47a31fe5020"
        harden = "step-security/harden-runner@05e31511f85b41b11d1cf0ef85d0992719546e2c"
        cases = [(node, inputs) for inputs in (
            {"node-version": "22"},
            {"node-version": "22", "package-manager-cache": "true"},
            *({"package-manager-cache": "false", key: value} for key, value in (
                ("cache", "npm"), ("cache-dependency-path", "package-lock.json"),
                ("registry-url", "https://registry.example.invalid"),
                ("mirror", "https://mirror.example.invalid"),
                ("mirror-token", "literal-credential"),
            )),
        )]
        cases.extend((harden, {"egress-policy": "audit", key: value}) for key, value in (
            ("policy", "production"), ("use-policy-store", "true"),
            ("api-key", "literal-credential"), ("deploy-on-self-hosted-vm", "true"),
            ("disable-file-monitoring", "true"),
        ))
        for action, inputs in cases:
            with self.subTest(action=action, inputs=inputs):
                source = workflow(extra_step=f"      - uses: {action}\n        with: {json.dumps(inputs)}\n")
                candidate = reviewed_policy_for(source)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_new_guard_pin_preserves_external_effects_and_restricts_inputs(self) -> None:
        action = "step-security/harden-runner@e14015d583714f6e62063499dc959a02595150a1"
        for mode, expected in (("audit", {"runner.guard.telemetry"}), ("block", {"runner.guard.telemetry", "github.cache.write"})):
            with self.subTest(mode=mode):
                source = workflow(extra_step=f"      - uses: {action}\n        with: {{egress-policy: {mode}, disable-sudo: true}}\n")
                parsed = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
                observed = {item.sink for item in parsed["effects"] if item.access == "external-write"}
                self.assertEqual(observed, expected)
                self.assertNotIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
        for key, value in (("use-policy-store", "true"), ("api-key", "literal-credential"), ("deploy-on-self-hosted-vm", "true"), ("disable-file-monitoring", "true"), ("disable-sudo", "arbitrary")):
            with self.subTest(key=key):
                source = workflow(extra_step=f"      - uses: {action}\n        with: {json.dumps({'egress-policy': 'audit', key: value})}\n")
                self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=reviewed_policy_for(source))

    def test_guard_telemetry_requires_omitted_or_canonical_false(self) -> None:
        for pin in ("05e31511f85b41b11d1cf0ef85d0992719546e2c", "e14015d583714f6e62063499dc959a02595150a1", "ccd8616d44fd3846e67624a50d5aad6d37bf2d25"):
            for mode in ("audit", "block"):
                for telemetry in (None, "false"):
                    with self.subTest(pin=pin, mode=mode, telemetry=telemetry):
                        inputs = {"egress-policy": mode}
                        if telemetry is not None:
                            inputs["disable-telemetry"] = telemetry
                        source = workflow(extra_step=f"      - uses: step-security/harden-runner@{pin}\n        with: {json.dumps(inputs)}\n")
                        candidate = reviewed_policy_for(source)
                        declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
                        parsed = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
                        for effect in parsed["effects"]:
                            if effect.sink == "github.contents.checkout":
                                continue
                            declaration["resources"].append({"key": effect.resource, "access": effect.access})
                            declaration["effects"].append({"sink": effect.sink, "resource": effect.resource, "access": effect.access, "max_calls": 1})
                        declaration["max_external_writes"] = 1 if mode == "audit" else 2
                        _parsed, bound = bind_source(source, candidate=candidate)
                        self.assertEqual(bound["verdict"], "ALLOW")
                        self.assertTrue(bound["reviewed_unknowns_applied"])
                        self.assertEqual(sum(effect.sink == "runner.guard.telemetry" for effect in parsed["effects"]), 1)
                        self.assertEqual(bound["external_write_sites"], declaration["max_external_writes"])

    def test_guard_disabled_or_unresolved_telemetry_is_nonreviewable(self) -> None:
        values = (
            "true", "True", "TRUE", "tRuE", "False", "FALSE", "fAlSe",
            " true ", " false ", "\tfalse", "false\n", "", "0", "null",
            "arbitrary", "${{ inputs.disable_telemetry }}", "${{ false }}",
        )
        for pin in ("05e31511f85b41b11d1cf0ef85d0992719546e2c", "e14015d583714f6e62063499dc959a02595150a1", "ccd8616d44fd3846e67624a50d5aad6d37bf2d25"):
            for mode in ("audit", "block"):
                for value in values:
                    with self.subTest(pin=pin, mode=mode, value=value):
                        source = workflow(extra_step=f"      - uses: step-security/harden-runner@{pin}\n        with: {json.dumps({'egress-policy': mode, 'disable-telemetry': value})}\n")
                        candidate = reviewed_policy_for(source)
                        parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                        self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
                        self.assertFalse(bound["reviewed_unknowns_applied"])
                        self.assertNotIn("runner.guard.telemetry", {effect.sink for effect in parsed["effects"]})
                        self.assertNotIn("runner.guard.telemetry", {effect["sink"] for effect in bound["effects"]})

    def test_guard_yaml_false_is_enabled_and_null_or_numbers_are_not(self) -> None:
        for pin in ("05e31511f85b41b11d1cf0ef85d0992719546e2c", "e14015d583714f6e62063499dc959a02595150a1", "ccd8616d44fd3846e67624a50d5aad6d37bf2d25"):
            for mode in ("audit", "block"):
                for value in ("false", "null", "~", "0", "1", "[]", "{}"):
                    with self.subTest(pin=pin, mode=mode, value=value):
                        source = workflow(extra_step=f"      - uses: step-security/harden-runner@{pin}\n        with: {{egress-policy: {mode}, disable-telemetry: {value}}}\n")
                        parsed = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
                        if value == "false":
                            self.assertNotIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", {item.code for item in parsed["unknowns"]})
                            self.assertEqual(sum(effect.sink == "runner.guard.telemetry" for effect in parsed["effects"]), 1)
                        else:
                            self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=reviewed_policy_for(source))
                            self.assertNotIn("runner.guard.telemetry", {effect.sink for effect in parsed["effects"]})

    def test_latest_action_pins_retain_prior_input_and_effect_boundaries(self) -> None:
        revisions = (
            ("step-security/harden-runner", "ccd8616d44fd3846e67624a50d5aad6d37bf2d25",
             "a0aec960f8e7f7f2a0335a089fb53d28a4bedeab", (
                 {"egress-policy": "audit"}, {"egress-policy": "block"},
                 {"egress-policy": "audit", "use-policy-store": "true"},
                 {"egress-policy": "audit", "api-key": "literal-credential"},
                 {"egress-policy": "audit", "deploy-on-self-hosted-vm": "true"},
             )),
            ("actions/setup-node", "949feb2413d6458794dcd2491c4babbbce0c15c1",
             "8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce", (
                 {"node-version": "22", "package-manager-cache": "false"},
                 {"node-version": "22"}, {"package-manager-cache": "true"},
                 {"package-manager-cache": "false", "registry-url": "https://registry.example.invalid"},
                 {"package-manager-cache": "false", "cache": "npm"},
                 {"package-manager-cache": "false", "mirror-token": "literal-credential"},
             )),
            ("actions/upload-artifact", "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
             "cf430e030ddbb5b0abf93d22962f4752f3646cd9", (
                 {"name": "fixture", "path": "report.json"},
                 {"name": "fixture", "overwrite": "true"},
                 {"name": "${{ inputs.name }}", "path": "report.json"},
                 {"name": "fixture", "archive": "false"},
             )),
        )
        for repository, prior, current, cases in revisions:
            for inputs in cases:
                with self.subTest(repository=repository, inputs=inputs):
                    parsed = []
                    for revision in (prior, current):
                        source = workflow(extra_step=f"      - uses: {repository}@{revision}\n        with: {json.dumps(inputs)}\n")
                        parsed.append(gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH))
                    self.assertEqual(
                        [effect_signature(item) for item in parsed[0]["effects"]],
                        [effect_signature(item) for item in parsed[1]["effects"]],
                    )
                    self.assertEqual(parsed[0]["unknowns"], parsed[1]["unknowns"])
                    self.assertNotIn("UNCLASSIFIED_EXTERNAL_ACTION", {item.code for item in parsed[1]["unknowns"]})

    def test_other_action_revisions_remain_nonreviewable(self) -> None:
        for repository in ("actions/setup-node", "step-security/harden-runner"):
            source = workflow(extra_step=f"      - uses: {repository}@{'f' * 40}\n")
            parsed, _bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=reviewed_policy_for(source))
            self.assertIn("UNCLASSIFIED_EXTERNAL_ACTION", {item.code for item in parsed["unknowns"]})

    def test_ambiguous_yaml_is_nonwaivable_even_with_matching_source_and_pins(self) -> None:
        baseline = workflow().decode("utf-8")
        candidates = (
            (baseline.replace("permissions:\n", "permissions: {contents: read}\npermissions:\n"), "YAML_DUPLICATE_KEY"),
            (baseline + "      - run: true\n        run: true\n", "YAML_DUPLICATE_KEY"),
            (baseline + '      - {run: true, "r\\u0075n": true}\n', "YAML_DUPLICATE_KEY"),
            (baseline + "---\nname: second\n", "YAML_INVALID"),
            (baseline.replace("name: fixture", "name: !!str fixture"), "YAML_INDIRECTION_UNSUPPORTED"),
            (baseline.replace("name: fixture", "name: &display fixture"), "YAML_INDIRECTION_UNSUPPORTED"),
            (baseline.replace("name: fixture", "name: *display"), "YAML_INDIRECTION_UNSUPPORTED"),
            (baseline.replace("concurrency:\n", "concurrency:\n  <<: {group: fixture}\n"), "YAML_INDIRECTION_UNSUPPORTED"),
            ("%YAML 1.2\n---\n" + baseline, "YAML_DIRECTIVE_UNSUPPORTED"),
        )
        for spelling, expected in candidates:
            with self.subTest(expected=expected, spelling=spelling):
                source = spelling.encode()
                candidate = reviewed_policy_for(source)
                parsed, _bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertIn(expected, {item.code for item in parsed["unknowns"]})

    def test_unknown_root_and_job_keys_cannot_extend_execution_model(self) -> None:
        for source in (
            workflow() + b"unsupported-execution: true\n",
            workflow().replace(b"    steps:\n", b"    Container: example.invalid/fixture:latest\n    steps:\n"),
            workflow().replace(b"    steps:\n", b"    unsupported-execution: true\n    steps:\n"),
        ):
            with self.subTest(source=source):
                candidate = reviewed_policy_for(source)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertIn("WORKFLOW_SHAPE_INVALID", {item.code for item in parsed["unknowns"]})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_workflow_parser_size_depth_and_event_limits_are_nonwaivable(self) -> None:
        for boundary, spelling in (
            ("size", "name: " + "x" * 1_048_577 + "\n"),
            ("depth", "name: " + "[" * 65 + "x" + "]" * 65 + "\n"),
            ("events", "name: [" + ",".join("x" for _index in range(20_000)) + "]\n"),
        ):
            with self.subTest(boundary=boundary):
                source = spelling.encode()
                candidate = reviewed_policy_for(source)
                parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertEqual({item.code for item in parsed["unknowns"]}, {"YAML_LIMIT_EXCEEDED"})
                self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_parser_unavailability_and_wrong_version_are_nonwaivable(self) -> None:
        source = workflow()
        yaml_module = importlib.import_module("yaml")
        for context in (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(yaml_module, "__version__", "6.0.2"),
        ):
            with self.subTest(context=type(context).__name__), context:
                candidate = reviewed_policy_for(source)
                parsed, _bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
                self.assertEqual({item.code for item in parsed["unknowns"]}, {"YAML_PARSER_UNAVAILABLE"})

    def test_decoded_local_dependency_paths_are_included_in_binding(self) -> None:
        source = workflow(extra_step='      - "r\\u0075n": "python scripts/fi\\u0078ture.py"\n')
        parsed, _bound = self.assert_source_denied(source, reason="UNKNOWN_EFFECT")
        self.assertEqual(parsed["dependencies"], ["scripts/fixture.py"])
        dependencies = {"scripts/fixture.py": b"pass\n"}
        candidate = reviewed_policy_for(source, dependencies=dependencies)
        _parsed, bound = bind_source(source, candidate=candidate, dependencies=dependencies)
        self.assertEqual(bound["verdict"], "ALLOW")
        self.assertEqual(bound["dependencies"], [{"path": "scripts/fixture.py", "sha256": gate.sha256_bytes(b"pass\n")}])
        local_uses = workflow(extra_step='      - "u\\u0073es": "./.github/workflows/fi\\u0078ture.yml"\n')
        self.assertEqual(gate.workflow_dependencies(local_uses.decode()), [".github/workflows/fixture.yml"])

    def test_missing_dependency_cannot_be_waived_by_unknown_entry(self) -> None:
        source = workflow(extra_step="      - run: python scripts/fixture.py\n")
        candidate = reviewed_policy_for(source)
        candidate["workflow_declarations"][WORKFLOW_PATH]["reviewed_unknowns"]["unknowns"].append(
            f"LOCAL_DEPENDENCY_MISSING@{WORKFLOW_PATH}:1"
        )
        _parsed, bound = self.assert_source_denied(source, reason="UNREVIEWABLE_EFFECT_BOUNDARY", candidate=candidate)
        self.assertIn("LOCAL_DEPENDENCY_MISSING", {item["code"] for item in bound["unknowns"]})
        self.assertFalse(bound["reviewed_unknowns_applied"])

    def test_metadata_cannot_supply_required_execution_control_hints(self) -> None:
        source = workflow(name="refs/heads/main GITHUB_REF git rev-parse HEAD_SHA expected-before readback")
        candidate = policy_for(source)
        controls = candidate["workflow_declarations"][WORKFLOW_PATH]["required_controls"]
        for name in ("protected_ref", "exact_sha", "expected_before", "readback"):
            controls[name] = True
        parsed, bound = self.assert_source_denied(source, reason="CONTROL_EXACT_SHA_MISSING", candidate=candidate)
        for name in ("protected_ref", "exact_sha", "expected_before", "readback"):
            self.assertFalse(parsed["controls"][name])
            self.assertIn(f"CONTROL_{name.upper()}_MISSING", bound["reason_codes"])

    def test_exact_reviewed_shell_unknowns_still_allow(self) -> None:
        source = workflow(extra_step="      - run: opaque-tool fixture\n")
        candidate = reviewed_policy_for(source)
        parsed, bound = bind_source(source, candidate=candidate)
        self.assertEqual({item.code for item in parsed["unknowns"]}, {"SHELL_COMMAND_UNCLASSIFIED"})
        self.assertEqual(bound["verdict"], "ALLOW")
        self.assertEqual(bound["reason_codes"], [])
        self.assertTrue(bound["reviewed_unknowns_applied"])

    def test_reviewed_unknown_pin_and_set_drift_still_deny(self) -> None:
        source = workflow(extra_step="      - run: opaque-tool fixture\n")
        for mismatch in ("pin", "set"):
            with self.subTest(mismatch=mismatch):
                candidate = reviewed_policy_for(source)
                reviewed = candidate["workflow_declarations"][WORKFLOW_PATH]["reviewed_unknowns"]
                if mismatch == "pin":
                    reviewed["files"][WORKFLOW_PATH] = gate.sha256_bytes(workflow())
                    expected = "REVIEWED_UNKNOWN_PIN_MISMATCH"
                else:
                    reviewed["unknowns"].append(f"DYNAMIC_EXECUTION@{WORKFLOW_PATH}:1")
                    expected = "REVIEWED_UNKNOWN_SET_MISMATCH"
                _parsed, bound = self.assert_source_denied(source, reason=expected, candidate=candidate)
                self.assertFalse(bound["reviewed_unknowns_applied"])


SARIF_DOWNLOAD_ACTION = "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"
SARIF_UPLOAD_ACTION = "github/codeql-action/upload-sarif@915412ff23e8b7659517e607487dbeae018f2934"
SARIF_ARTIFACT_RESOURCE = "github:actions:artifact:scan-sarif"
SARIF_ARTIFACT_READ_RESOURCE = "github:actions:artifact:scan-sarif:same-run-read"
SARIF_CODE_SCANNING_RESOURCE = "github:repository:szl-holdings/.github:code-scanning:scan"


def sarif_split_workflow() -> str:
    """The exact reviewed shape: a read-only scan job and a two-step upload job."""
    return (
        "name: fixture\n"
        '"on": [pull_request, merge_group, push]\n'
        "permissions:\n"
        "  contents: read\n"
        "concurrency:\n"
        "  group: fixture\n"
        "jobs:\n"
        "  scan:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - uses: {CHECKOUT_ACTION}\n"
        "        with:\n"
        "          persist-credentials: 'false'\n"
        "      - run: echo scan\n"
        "      - if: always()\n"
        f"        uses: {UPLOAD_ACTION}\n"
        "        with:\n"
        "          name: scan-sarif\n"
        "          path: scan.sarif\n"
        "  sarif-upload:\n"
        "    needs: scan\n"
        "    if: always()\n"
        "    runs-on: ubuntu-latest\n"
        "    permissions:\n"
        "      contents: read\n"
        "      security-events: write\n"
        "    steps:\n"
        "      - name: Download SARIF\n"
        f"        uses: {SARIF_DOWNLOAD_ACTION}\n"
        "        with:\n"
        "          name: scan-sarif\n"
        "      - name: Upload SARIF\n"
        f"        uses: {SARIF_UPLOAD_ACTION}\n"
        "        with:\n"
        "          sarif_file: scan.sarif\n"
        "          category: scan\n"
    )


def sarif_split_policy(source: bytes) -> dict[str, object]:
    candidate = reviewed_policy_for(source)
    declaration = candidate["workflow_declarations"][WORKFLOW_PATH]
    declaration["resources"].extend([
        {"key": SARIF_ARTIFACT_RESOURCE, "access": "external-write"},
        {"key": SARIF_ARTIFACT_READ_RESOURCE, "access": "read"},
        {"key": SARIF_CODE_SCANNING_RESOURCE, "access": "external-write"},
    ])
    declaration["effects"].extend([
        {"sink": "github.artifact.upload", "resource": SARIF_ARTIFACT_RESOURCE,
         "access": "external-write", "max_calls": 1},
        {"sink": "github.artifact.download", "resource": SARIF_ARTIFACT_READ_RESOURCE,
         "access": "read", "max_calls": 1},
        {"sink": "github.code_scanning.sarif_upload", "resource": SARIF_CODE_SCANNING_RESOURCE,
         "access": "external-write", "max_calls": 1},
    ])
    declaration["max_external_writes"] = 2
    return candidate


class SarifUploadScopeTests(unittest.TestCase):
    """security-events: write is admitted only for the exact two-step upload job."""

    def test_exact_split_shape_is_allowed_with_scoped_write(self) -> None:
        source = sarif_split_workflow().encode()
        parsed, bound = bind_source(source, candidate=sarif_split_policy(source))
        self.assertEqual(bound["verdict"], "ALLOW", bound["reason_codes"])
        self.assertIn("security-events:write", parsed["permissions"])
        self.assertEqual(parsed["scoped_write_permissions"], ["security-events:write"])
        self.assertEqual(bound["scoped_write_permissions"], ["security-events:write"])
        self.assertEqual(parsed["credentials"], [])
        self.assertEqual(
            sorted((effect.sink, effect.resource, effect.access) for effect in parsed["effects"]),
            [
                ("github.artifact.download", SARIF_ARTIFACT_READ_RESOURCE, "read"),
                ("github.artifact.upload", SARIF_ARTIFACT_RESOURCE, "external-write"),
                ("github.code_scanning.sarif_upload", SARIF_CODE_SCANNING_RESOURCE, "external-write"),
                ("github.contents.checkout", CHECKOUT_RESOURCE, "read"),
            ],
        )
        self.assertFalse(any(
            item.code in gate.NON_REVIEWABLE_UNKNOWN_CODES for item in parsed["unknowns"]
        ))

    def test_other_workflows_keep_their_receipt_shape(self) -> None:
        source = workflow()
        parsed, bound = bind_source(source)
        self.assertNotIn("scoped_write_permissions", parsed)
        self.assertNotIn("scoped_write_permissions", bound)
        self.assertEqual(bound["verdict"], "ALLOW")

    def test_adversarial_variants_deny_the_write_grant(self) -> None:
        base = sarif_split_workflow()
        download = (
            "      - name: Download SARIF\n"
            f"        uses: {SARIF_DOWNLOAD_ACTION}\n"
            "        with:\n"
            "          name: scan-sarif\n"
        )
        upload = (
            "      - name: Upload SARIF\n"
            f"        uses: {SARIF_UPLOAD_ACTION}\n"
            "        with:\n"
            "          sarif_file: scan.sarif\n"
            "          category: scan\n"
        )
        upload_permissions = "      contents: read\n      security-events: write\n"
        cases: list[tuple[str, str, str, tuple[str, ...]]] = [
            ("wrong upload-sarif sha", SARIF_UPLOAD_ACTION,
             "github/codeql-action/upload-sarif@" + "0" * 40, ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("upload-sarif tag", SARIF_UPLOAD_ACTION,
             "github/codeql-action/upload-sarif@v4", ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("download-artifact tag", SARIF_DOWNLOAD_ACTION,
             "actions/download-artifact@v8", ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("download-artifact wrong sha", SARIF_DOWNLOAD_ACTION,
             "actions/download-artifact@" + "1" * 40, ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("extra plain step in upload job", upload,
             upload + "      - run: echo extra\n", ()),
            ("extra token-using step in upload job", upload,
             upload + "      - run: echo extra\n        env:\n          GH_TOKEN: ${{ github.token }}\n", ()),
            ("checkout in upload job", download,
             f"      - uses: {CHECKOUT_ACTION}\n        with:\n          persist-credentials: 'false'\n" + download, ()),
            ("security-events write without upload-sarif", upload, "      - run: echo no-upload\n", ()),
            ("upload-sarif without download", download, "", ()),
            ("steps out of order", download + upload, upload + download, ()),
            ("two upload-sarif steps", upload, upload + upload, ()),
            ("contents write alongside", upload_permissions,
             "      contents: write\n      security-events: write\n", ()),
            ("extra read grant", upload_permissions,
             upload_permissions + "      actions: read\n", ()),
            ("write-all upload job", "    permissions:\n" + upload_permissions,
             "    permissions: write-all\n", ()),
            ("workflow-level grant", "permissions:\n  contents: read\n",
             "permissions:\n  contents: read\n  security-events: write\n", ()),
            ("write-capable token in scan job", "  scan:\n    runs-on: ubuntu-latest\n",
             "  scan:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: write\n", ()),
            ("security-events write in scan job", "  scan:\n    runs-on: ubuntu-latest\n",
             "  scan:\n    runs-on: ubuntu-latest\n    permissions:\n"
             "      contents: read\n      security-events: write\n", ()),
            ("token env in upload job", "    needs: scan\n",
             "    needs: scan\n    env:\n      GH_TOKEN: ${{ github.token }}\n", ()),
            ("secret in workflow env", "concurrency:\n",
             "env:\n  LEAK: ${{ secrets.SOME_TOKEN }}\nconcurrency:\n", ()),
            ("dynamic sarif_file", "sarif_file: scan.sarif",
             "sarif_file: ${{ inputs.report }}", ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("traversing sarif_file", "sarif_file: scan.sarif",
             "sarif_file: ../scan.sarif", ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("token input", "          category: scan\n",
             "          category: scan\n          token: ${{ github.token }}\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("ref input", "          category: scan\n",
             "          category: scan\n          ref: refs/heads/main\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("omitted category", "          category: scan\n", "",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("dynamic category", "category: scan", "category: ${{ github.job }}",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("cross-run download", "          name: scan-sarif\n      - name: Upload SARIF\n",
             "          name: scan-sarif\n          run-id: '123'\n"
             "          github-token: ${{ github.token }}\n      - name: Upload SARIF\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("cross-repository download", "          name: scan-sarif\n      - name: Upload SARIF\n",
             "          name: scan-sarif\n          repository: other/repo\n      - name: Upload SARIF\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("pattern download", "          name: scan-sarif\n      - name: Upload SARIF\n",
             "          pattern: '*'\n      - name: Upload SARIF\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("download path override", "          name: scan-sarif\n      - name: Upload SARIF\n",
             "          name: scan-sarif\n          path: elsewhere\n      - name: Upload SARIF\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("dynamic artifact name", "          name: scan-sarif\n      - name: Upload SARIF\n",
             "          name: scan-sarif-${{ github.run_id }}\n      - name: Upload SARIF\n",
             ("UNREVIEWABLE_EFFECT_BOUNDARY",)),
            ("artifact not produced by needs job", "          name: scan-sarif\n      - name: Upload SARIF\n",
             "          name: other-sarif\n      - name: Upload SARIF\n", ()),
            ("upload job without needs", "    needs: scan\n", "", ()),
        ]
        for label, old, new, extra_reasons in cases:
            with self.subTest(case=label):
                self.assertIn(old, base)
                source = base.replace(old, new, 1).encode()
                parsed = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
                self.assertNotIn("scoped_write_permissions", parsed)
                _parsed, bound = bind_source(source, candidate=sarif_split_policy(source))
                self.assertEqual(bound["verdict"], "DENY")
                self.assertIn("GITHUB_WRITE_PERMISSION_PRESENT", bound["reason_codes"])
                self.assertNotIn("scoped_write_permissions", bound)
                for reason in extra_reasons:
                    self.assertIn(reason, bound["reason_codes"])

    def test_missing_exemption_list_fails_closed(self) -> None:
        source = sarif_split_workflow().encode()
        declaration = gate.load_policy_bytes(
            policy_bytes(sarif_split_policy(source)), as_of=AS_OF
        )["workflow_declarations"][WORKFLOW_PATH]
        parsed = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
        parsed.pop("scoped_write_permissions")
        bound = gate.bind_declaration(WORKFLOW_PATH, source, parsed, declaration, {})
        self.assertEqual(bound["verdict"], "DENY")
        self.assertIn("GITHUB_WRITE_PERMISSION_PRESENT", bound["reason_codes"])

    def test_actionlint_docker_action_stays_unclassified(self) -> None:
        # The v1.7.12 commit has no action.yml; its Dockerfile builds from
        # floating base images, so the SHA does not pin the executed bytes.
        source = workflow(
            extra_step="      - uses: rhysd/actionlint@914e7df21a07ef503a81201c76d2b11c789d3fca\n"
        )
        self.assertNotIn(
            "rhysd/actionlint@914e7df21a07ef503a81201c76d2b11c789d3fca",
            gate.KNOWN_ACTION_EFFECTS,
        )
        parsed, bound = bind_source(source, candidate=reviewed_policy_for(source))
        self.assertIn(
            "UNCLASSIFIED_EXTERNAL_ACTION", {item.code for item in parsed["unknowns"]}
        )
        self.assertEqual(bound["verdict"], "DENY")
        self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", bound["reason_codes"])


class ScorecardReusablePublishScopeTests(unittest.TestCase):
    """id-token:write is admitted on the reusable Scorecard analysis and publish jobs."""

    ID_TOKEN_LINE = (
        "      id-token: write  # GitHub OIDC for publish_results; do not move to the SARIF job\n"
    )

    def live_source(self) -> str:
        return Path(__file__).resolve().parents[1].joinpath(
            "workflows", "reusable-scorecard.yml"
        ).read_text(encoding="utf-8")

    def test_live_workflow_admits_oidc_and_sarif_writes(self) -> None:
        source = self.live_source()
        document, _ = gate.parse_workflow_yaml(source)
        self.assertTrue(gate.scorecard_reusable_publish_scope(document))
        self.assertEqual(
            sorted(gate.scoped_write_permissions(document, path=gate.SCORECARD_REUSABLE)),
            ["id-token:write", "security-events:write"],
        )
        parsed = gate.analyze_workflow_source(source, path=gate.SCORECARD_REUSABLE)
        self.assertEqual(
            sorted(parsed["scoped_write_permissions"]),
            ["id-token:write", "security-events:write"],
        )
        policy = gate.load_policy_bytes(
            Path(__file__).resolve().parents[1].joinpath(
                "data", "control_plane_effect_policy.json"
            ).read_bytes(),
            as_of=AS_OF,
        )
        declaration = policy["workflow_declarations"][gate.SCORECARD_REUSABLE]
        bound = gate.bind_declaration(
            gate.SCORECARD_REUSABLE, source.encode(), parsed, declaration, {}
        )
        self.assertEqual(bound["verdict"], "ALLOW", bound.get("reason_codes"))
        self.assertEqual(
            sorted(bound["scoped_write_permissions"]),
            ["id-token:write", "security-events:write"],
        )

    def test_other_paths_do_not_inherit_the_exemption(self) -> None:
        source = self.live_source()
        document, _ = gate.parse_workflow_yaml(source)
        self.assertEqual(gate.scoped_write_permissions(document, path="other.yml"), [])

    def test_adversarial_variants_are_not_the_publish_scope(self) -> None:
        source = self.live_source()
        lines = source.splitlines(keepends=True)
        publish_start = next(
            index for index, line in enumerate(lines) if line == "  publish:\n"
        )
        uploader_start = next(
            index for index, line in enumerate(lines) if line == "  code-scanning:\n"
        )
        without_publish_job = "".join(
            lines[:publish_start] + lines[uploader_start:]
        )
        variants = {
            "drop-id-token": source.replace(self.ID_TOKEN_LINE, ""),
            "publish-hard-false": source.replace(
                "          publish_results: true\n",
                "          publish_results: false\n",
            ),
            "drop-publish-job": without_publish_job,
            "id-token-on-uploader": source.replace(self.ID_TOKEN_LINE, "").replace(
                "      security-events: write\n",
                "      security-events: write\n      id-token: write\n",
            ),
            "foreign-token": source.replace(
                "${{ secrets.repo-token || github.token }}",
                "${{ secrets.OTHER_TOKEN }}",
            ),
        }
        publish_if_start = next(
            index for index in range(publish_start, uploader_start)
            if lines[index] == "    if: >-\n"
        )
        guard_end = next(
            index for index in range(publish_if_start, uploader_start)
            if "github.event_name)" in lines[index]
        ) + 1
        guard_block = "".join(lines[publish_if_start:guard_end])
        variants.update({
            "publish-if-missing": source.replace(guard_block, ""),
            "publish-if-true": source.replace(guard_block, "    if: true\n"),
            "publish-if-unprotected-ref": source.replace(
                "      github.ref_protected &&\n", "", 1
            ),
            "publish-if-foreign-owner": source.replace(
                "github.repository_owner == 'szl-holdings'",
                "github.repository_owner == 'not-szl'",
                1,
            ),
            "uploader-if-added": source.replace(
                "  code-scanning:\n", "  code-scanning:\n    if: true\n", 1
            ),
        })
        for name, variant in variants.items():
            with self.subTest(name):
                document, _ = gate.parse_workflow_yaml(variant)
                self.assertFalse(gate.scorecard_reusable_publish_scope(document), name)
                # No exemption survives any adversarial mutation of the
                # reviewed three-job shape; every variant fails closed.
                scoped = gate.scoped_write_permissions(
                    document, path=gate.SCORECARD_REUSABLE
                )
                self.assertEqual(scoped, [], name)


class Forge9ControllerScopeTests(unittest.TestCase):
    """FORGE-9 authority is admitted only for the exact default-branch shapes."""

    @staticmethod
    def source(name: str) -> str:
        return (CHECKER_PATH.parents[1] / "workflows" / name).read_text(
            encoding="utf-8"
        )

    def test_exact_attestor_scopes_oidc_and_classifies_signing_effects(self) -> None:
        source = self.source("attest-and-approve.yml")
        document, _lines = gate.parse_workflow_yaml(source)
        self.assertTrue(gate.forge9_attestor_profile(document))
        parsed = gate.analyze_workflow_source(source, path=gate.FORGE9_ATTESTOR)
        self.assertEqual(parsed["scoped_write_permissions"], ["id-token:write"])
        self.assertFalse(
            {item.code for item in parsed["unknowns"]}
            & gate.NON_REVIEWABLE_UNKNOWN_CODES
        )
        signatures = {
            (effect.sink, effect.resource, effect.access)
            for effect in parsed["effects"]
        }
        self.assertTrue(
            {
                (
                    "github.app.installation_token.issue",
                    "github:app:qillqaq:installation-token",
                    "external-write",
                ),
                (
                    "github.oidc.issue",
                    "github:repository:szl-holdings/.github:oidc:forge9-merge-bap",
                    "external-write",
                ),
                (
                    "sigstore.certificate.issue",
                    "sigstore:public:fulcio:szl-holdings/.github:forge9-merge-bap",
                    "external-write",
                ),
                (
                    "sigstore.transparency.append",
                    "sigstore:public:rekor:szl-holdings/.github:forge9-merge-bap",
                    "external-write",
                ),
                (
                    "github.artifact.upload",
                    "github:actions:artifact:forge9-merge-receipt",
                    "external-write",
                ),
            }.issubset(signatures)
        )

    def test_attestor_authority_variants_fail_closed(self) -> None:
        source = self.source("attest-and-approve.yml")
        cases = (
            ("contents grant", "      contents: read\n", "      contents: write\n"),
            ("app action pin", gate.FORGE9_APP_TOKEN_ACTION, "actions/create-github-app-token@" + "0" * 40),
            ("cosign action pin", gate.FORGE9_COSIGN_INSTALLER_ACTION, "sigstore/cosign-installer@" + "1" * 40),
            ("sign command", "cosign sign-blob --yes", "cosign sign-blob"),
            ("artifact namespace", gate.FORGE9_ATTEST_ARTIFACT, "merge-receipt-latest"),
        )
        for label, old, new in cases:
            with self.subTest(case=label):
                self.assertIn(old, source)
                candidate = source.replace(old, new, 1)
                document, _lines = gate.parse_workflow_yaml(candidate)
                self.assertFalse(gate.forge9_attestor_profile(document))
                parsed = gate.analyze_workflow_source(
                    candidate, path=gate.FORGE9_ATTESTOR
                )
                self.assertNotIn("scoped_write_permissions", parsed)

    def test_attestor_profile_is_path_scoped(self) -> None:
        parsed = gate.analyze_workflow_source(
            self.source("attest-and-approve.yml"), path=WORKFLOW_PATH
        )
        self.assertNotIn("scoped_write_permissions", parsed)
        self.assertIn(
            "UNCLASSIFIED_EXTERNAL_ACTION", {item.code for item in parsed["unknowns"]}
        )

    def test_exact_queue_controller_has_bounded_checkout_and_receipt(self) -> None:
        source = self.source("merge-queue-enqueue.yml")
        parsed = gate.analyze_workflow_source(
            source, path=gate.FORGE9_QUEUE_CONTROLLER
        )
        self.assertFalse(
            {item.code for item in parsed["unknowns"]}
            & gate.NON_REVIEWABLE_UNKNOWN_CODES
        )
        signatures = {
            (effect.sink, effect.resource, effect.access)
            for effect in parsed["effects"]
        }
        self.assertIn(
            (
                "github.contents.checkout",
                "github:repository:szl-holdings/.github:contents",
                "read",
            ),
            signatures,
        )
        self.assertIn(
            (
                "github.artifact.upload",
                "github:actions:artifact:forge9-queue-receipt",
                "external-write",
            ),
            signatures,
        )

class GitReceiptTests(unittest.TestCase):
    def test_no_effect_change_is_deterministic_and_has_object_provenance(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            fixture.write(WORKFLOW_PATH, workflow(name="fixture renamed display"))
            changed_source = workflow(name="fixture renamed display")
            fixture.write(
                POLICY_PATH, policy_bytes(policy_for(changed_source))
            )
            head = fixture.commit("change display name and bind new source")
            first = analyze(fixture.root, base, head)
            second = analyze(fixture.root, base, head)
            self.assertEqual(gate.canonical_bytes(first), gate.canonical_bytes(second))
            self.assertEqual(first["base_revision"], base)
            self.assertEqual(first["head_revision"], head)
            self.assertEqual(first["merge_base"], base)
            self.assertRegex(first["base_tree"], r"^[0-9a-f]{40}$")
            self.assertRegex(first["head_tree"], r"^[0-9a-f]{40}$")
            self.assertRegex(first["diff_sha256"], r"^sha256:[0-9a-f]{64}$")
            self.assertRegex(first["decision_digest"], r"^sha256:[0-9a-f]{64}$")
            self.assertFalse(first["provider_calls_performed"])
            self.assertFalse(first["secret_values_recorded"])

    def test_trust_root_change_requires_independent_review(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            fixture.write(CHECKER_REPO_PATH, b"# fixture checker change\n")
            head = fixture.commit("change analyzer")
            receipt = analyze(fixture.root, base, head)
            self.assertEqual(receipt["verdict"], "REVIEW_REQUIRED")
            self.assertIn(
                "TRUST_ROOT_CHANGED_REVIEW_REQUIRED", receipt["reason_codes"]
            )
            self.assertNotEqual(
                receipt["claim"], "VERIFIED_STATIC_EFFECT_BOUNDARY"
            )

    def test_trust_root_bundled_with_matching_digest_denied_workflow_stays_deny(self) -> None:
        source = workflow(extra_step='      - {"r\\u0075n": "git push origin main"}\n')
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            fixture.write(CHECKER_REPO_PATH, b"# fixture checker change\n")
            fixture.write(WORKFLOW_PATH, source)
            fixture.write(POLICY_PATH, policy_bytes(policy_for(source)))
            head = fixture.commit("bundle analyzer change with undeclared workflow write")
            receipt = analyze(fixture.root, base, head)
            self.assertEqual(receipt["verdict"], "DENY")
            self.assertIn("TRUST_ROOT_BUNDLED_WITH_DENIED_WORKFLOW", receipt["reason_codes"])
            self.assertIn("UNDECLARED_EFFECT", receipt["reason_codes"])
            self.assertNotIn("WORKFLOW_DIGEST_MISMATCH", receipt["reason_codes"])
            self.assertNotEqual(receipt["claim"], "VERIFIED_STATIC_EFFECT_BOUNDARY")

    def test_decoded_dependency_change_selects_unchanged_workflow(self) -> None:
        source = workflow(extra_step='      - run: "python scripts/fi\\u0078ture.py"\n')
        dependencies = {"scripts/fixture.py": b"pass\n"}
        with TemporaryRepository() as fixture:
            fixture.write(WORKFLOW_PATH, source)
            fixture.write("scripts/fixture.py", dependencies["scripts/fixture.py"])
            fixture.write(POLICY_PATH, policy_bytes(reviewed_policy_for(source, dependencies=dependencies)))
            base = fixture.commit("baseline with encoded workflow dependency")
            fixture.write("scripts/fixture.py", b"import requests\nrequests.post('https://example.invalid/api')\n")
            head = fixture.commit("mutate decoded local dependency")
            receipt = analyze(fixture.root, base, head)
            self.assertEqual(receipt["verdict"], "DENY")
            self.assertNotIn(WORKFLOW_PATH, receipt["changed_paths"])
            self.assertNotIn("WORKFLOW_DIGEST_MISMATCH", receipt["reason_codes"])
            self.assertIn("REVIEWED_UNKNOWN_PIN_MISMATCH", receipt["reason_codes"])
            self.assertEqual([item["workflow"] for item in receipt["analyses"]], [WORKFLOW_PATH])
            self.assertIn("UNDECLARED_EFFECT", receipt["analyses"][0]["reason_codes"])

    def test_workflow_deletion_is_recorded_and_denied(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            fixture.root.joinpath(*WORKFLOW_PATH.split("/")).unlink()
            head = fixture.commit("delete workflow")
            receipt = analyze(fixture.root, base, head)
            self.assertEqual(receipt["verdict"], "DENY")
            self.assertIn("WORKFLOW_DELETION_DENIED", receipt["reason_codes"])
            changed = [
                item for item in receipt["changed_objects"] if item["path"] == WORKFLOW_PATH
            ]
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0]["status"], "D")
            self.assertRegex(changed[0]["old_blob"], r"^[0-9a-f]{40}$")
            self.assertIsNone(changed[0]["new_blob"])

    def test_mode_only_change_is_visible_in_receipt(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            fixture.git("update-index", "--chmod=+x", WORKFLOW_PATH)
            fixture.git("commit", "-q", "-m", "change workflow mode")
            head = fixture.git("rev-parse", "HEAD")
            receipt = analyze(fixture.root, base, head)
            changed = [
                item for item in receipt["changed_objects"] if item["path"] == WORKFLOW_PATH
            ]
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0]["old_mode"], "100644")
            self.assertEqual(changed[0]["new_mode"], "100755")
            self.assertEqual(changed[0]["old_blob"], changed[0]["new_blob"])

    def test_symlink_git_mode_is_rejected_before_analyzing_source(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            blob = fixture.git("rev-parse", f"HEAD:{WORKFLOW_PATH}")
            fixture.git(
                "update-index",
                "--cacheinfo",
                f"120000,{blob},{WORKFLOW_PATH}",
            )
            fixture.git("commit", "-q", "-m", "stage symlink mode")
            head = fixture.git("rev-parse", "HEAD")
            with self.assertRaises(gate.GateError) as raised:
                analyze(fixture.root, base, head)
            self.assertEqual(raised.exception.code, "UNSUPPORTED_GIT_MODE")

    def test_casefold_collision_in_head_git_tree_is_rejected(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            blob = fixture.git("rev-parse", f"HEAD:{WORKFLOW_PATH}")
            fixture.git(
                "update-index",
                "--add",
                "--cacheinfo",
                f"100644,{blob},.github/workflows/Fixture.yml",
            )
            fixture.git("commit", "-q", "-m", "stage case collision")
            head = fixture.git("rev-parse", "HEAD")
            with self.assertRaises(gate.GateError) as raised:
                analyze(fixture.root, base, head)
            self.assertEqual(raised.exception.code, "PATH_COLLISION")

    def test_rename_records_old_and_new_paths(self) -> None:
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            renamed = ".github/workflows/renamed.yml"
            fixture.git("mv", WORKFLOW_PATH, renamed)
            head_policy = policy_for(workflow(), workflow_path=renamed)
            fixture.write(POLICY_PATH, policy_bytes(head_policy))
            head = fixture.commit("rename workflow and declaration")
            receipt = analyze(fixture.root, base, head)
            serialized = gate.canonical_bytes(receipt)
            self.assertIn(WORKFLOW_PATH.encode("utf-8"), serialized)
            self.assertIn(renamed.encode("utf-8"), serialized)
            old = next(
                item for item in receipt["changed_objects"]
                if item["path"] == WORKFLOW_PATH
            )
            new = next(
                item for item in receipt["changed_objects"]
                if item["path"] == renamed
            )
            self.assertEqual((old["status"], new["status"]), ("D", "A"))
            self.assertEqual(old["old_blob"], new["new_blob"])

    def test_receipt_never_contains_secret_value_or_source_snippet(self) -> None:
        fixture_marker = "CANARY-NEVER-IN-RECEIPT-7f4c6329"
        secret_expression = "$" + "{{ secrets.HF_TOKEN }}"
        source = workflow(
            extra_step=(
                "      - env:\n"
                f"          HF_TOKEN: {secret_expression}\n"
                f"      - run: echo {fixture_marker}\n"
            )
        )
        with TemporaryRepository() as fixture:
            base = fixture.install_baseline()
            fixture.write(WORKFLOW_PATH, source)
            fixture.write(
                POLICY_PATH,
                policy_bytes(policy_for(source, credentials=["HF_TOKEN"])),
            )
            head = fixture.commit("add credential reference")
            receipt = analyze(fixture.root, base, head)
            encoded = gate.canonical_bytes(receipt)
            self.assertNotIn(fixture_marker.encode("utf-8"), encoded)
            self.assertNotIn(secret_expression.encode("utf-8"), encoded)
            self.assertIn(b"HF_TOKEN", encoded)
            self.assertFalse(receipt["secret_values_recorded"])

    def test_invalid_revision_fails_with_sanitized_receipt(self) -> None:
        marker = "CANARY-ERROR-TEXT-NEVER-SERIALIZE"
        failure = gate.failure_receipt(
            "a" * 40, "b" * 40, gate.GateError("REVISION_INVALID", marker)
        )
        self.assertEqual(failure["verdict"], "DENY")
        self.assertEqual(failure["reason_codes"], ["REVISION_INVALID"])
        self.assertNotIn(marker.encode("utf-8"), gate.canonical_bytes(failure))


class LifecycleBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = CHECKER_PATH.parents[2]
        def blob(path: str) -> bytes:
            return subprocess.check_output(
                ["git", "-C", str(root), "cat-file", "blob", f"HEAD:{path}"],
                timeout=20,
            )

        cls.source = blob(gate.LIFECYCLE_WORKFLOW)
        cls.raw = gate.analyze_workflow_source(
            cls.source.decode("utf-8"), path=gate.LIFECYCLE_WORKFLOW
        )
        cls.dependencies = {path: blob(path) for path in cls.raw["dependencies"]}
        cls.policy = json.loads(root.joinpath(POLICY_PATH).read_text("utf-8"))
        normalized = gate.load_policy_bytes(policy_bytes(cls.policy), as_of=AS_OF)
        cls.declaration = normalized["workflow_declarations"][gate.LIFECYCLE_WORKFLOW]

    def bind(self, *, raw=None, declaration=None, dependencies=None):
        return gate.bind_declaration(
            gate.LIFECYCLE_WORKFLOW,
            self.source,
            raw or self.raw,
            declaration or self.declaration,
            dependencies or self.dependencies,
        )

    def test_exact_lifecycle_targets_and_all_three_writes_are_accounted(self) -> None:
        bound = self.bind()
        self.assertEqual(bound["verdict"], "ALLOW")
        self.assertEqual(bound["reason_codes"], [])
        self.assertTrue(bound["reviewed_unknowns_applied"])
        self.assertEqual(bound["credential_names"], ["GITHUB_TOKEN", "HF_ORG_TOKEN"])
        self.assertEqual(bound["external_write_sites"], 3)
        effects = {item["sink"]: item for item in bound["effects"]}
        self.assertEqual(len(effects), 6)
        self.assertEqual(effects["github.artifact.upload"]["resource"], "github:actions:artifact:hf-space-lifecycle")
        self.assertEqual(effects["runner.guard.telemetry"]["resource"], "stepsecurity:monitor:szl-holdings/.github")
        choices = effects["sdk.huggingface.update_repo_settings"]["possible_resources"]
        self.assertEqual(len(choices), 45)
        self.assertIn("huggingface:space:SZLHOLDINGS/nexus", choices)
        self.assertNotIn("huggingface:space:SZLHOLDINGS/a11oy-factory", choices)

    def test_lifecycle_choice_shape_and_wildcards_fail_policy_schema(self) -> None:
        for mutation, expected in (
            (lambda row: row["effects"][-1]["possible_resources"].pop(), "POLICY_SCHEMA_INVALID"),
            (lambda row: row["effects"][-1]["possible_resources"].__setitem__(0, "huggingface:space:SZLHOLDINGS/*"), "WILDCARD_RESOURCE_DENIED"),
            (lambda row: row["effects"][-1]["possible_resources"].__setitem__(0, row["effects"][-1]["possible_resources"][1]), "POLICY_SCHEMA_INVALID"),
        ):
            with self.subTest(expected=expected, mutation=mutation):
                candidate = copy.deepcopy(self.policy)
                mutation(candidate["workflow_declarations"][gate.LIFECYCLE_WORKFLOW])
                with self.assertRaises(gate.GateError) as raised:
                    gate.load_policy_bytes(policy_bytes(candidate), as_of=AS_OF)
                self.assertEqual(raised.exception.code, expected)
        candidate = policy_for(workflow())
        candidate["workflow_declarations"][WORKFLOW_PATH]["effects"][0] = {
            "sink": "github.contents.checkout",
            "possible_resources": [CHECKOUT_RESOURCE] * 45,
            "access": "read", "max_calls": 1,
        }
        with self.assertRaises(gate.GateError) as raised:
            gate.load_policy_bytes(policy_bytes(candidate), as_of=AS_OF)
        self.assertEqual(raised.exception.code, "POLICY_SCHEMA_INVALID")

    def test_factory_or_dispatch_choice_drift_stays_hard_denied(self) -> None:
        changed = json.loads(self.dependencies[gate.LIFECYCLE_POLICY])
        factory = next(row for row in changed["targets"] if row["repo_id"] == "SZLHOLDINGS/a11oy-factory")
        factory["desired_visibility"] = "public"
        dependencies = dict(self.dependencies)
        dependencies[gate.LIFECYCLE_POLICY] = policy_bytes(changed)
        bound = self.bind(dependencies=dependencies)
        self.assertEqual(bound["verdict"], "DENY")
        self.assertIn("TARGET_CHOICE_SET_MISMATCH", bound["reason_codes"])
        changed_source = self.source.replace(b"SZLHOLDINGS/nexus", b"SZLHOLDINGS/other")
        self.assertIsNone(gate.lifecycle_possible_resources(changed_source, self.dependencies))

    def test_hash_locked_client_dependency_is_selected_and_pinned(self) -> None:
        self.assertIn(
            gate.LIFECYCLE_LOCK,
            gate.workflow_dependencies(self.source.decode(), path=gate.LIFECYCLE_WORKFLOW),
        )
        self.assertNotIn(gate.LIFECYCLE_LOCK, gate.workflow_dependencies(self.source.decode()))
        changed = dict(self.dependencies)
        changed[gate.LIFECYCLE_LOCK] += b"\n# fixture drift\n"
        denied = self.bind(dependencies=changed)
        self.assertIn("REVIEWED_UNKNOWN_PIN_MISMATCH", denied["reason_codes"])
        self.assertIn("UNKNOWN_EFFECT", denied["reason_codes"])

    def test_only_exact_pinned_runtime_and_artifact_templates_are_reviewable(self) -> None:
        current_codes = {item.code for item in self.raw["unknowns"]}
        self.assertIn("PINNED_RUNTIME_OUTPUT_REVIEW_REQUIRED", current_codes)
        self.assertNotIn("WORKFLOW_EXPRESSION_EXECUTION_UNSUPPORTED", current_codes)
        self.assertNotIn("ACTION_RESOURCE_OVERRIDE_UNSUPPORTED", current_codes)
        for source, path, code in (
            (self.source, WORKFLOW_PATH, "WORKFLOW_EXPRESSION_EXECUTION_UNSUPPORTED"),
            (self.source.replace(b"steps.runtime.outputs.python", b"inputs.python"), gate.LIFECYCLE_WORKFLOW, "WORKFLOW_EXPRESSION_EXECUTION_UNSUPPORTED"),
            (self.source.replace(b"${{ github.run_attempt }}", b"${{ inputs.attempt }}"), gate.LIFECYCLE_WORKFLOW, "ACTION_RESOURCE_OVERRIDE_UNSUPPORTED"),
        ):
            with self.subTest(path=path, code=code):
                parsed = gate.analyze_workflow_source(source.decode(), path=path)
                self.assertIn(code, {item.code for item in parsed["unknowns"]})

    def test_reviewed_runtime_output_pin_and_provider_budget_fail_closed(self) -> None:
        declaration = copy.deepcopy(self.declaration)
        declaration["reviewed_unknowns"]["unknowns"] = [
            item for item in declaration["reviewed_unknowns"]["unknowns"]
            if not item.startswith("PINNED_RUNTIME_OUTPUT_REVIEW_REQUIRED@")
        ]
        denied = self.bind(declaration=declaration)
        self.assertIn("REVIEWED_UNKNOWN_SET_MISMATCH", denied["reason_codes"])
        self.assertIn("UNKNOWN_EFFECT", denied["reason_codes"])
        raw = copy.deepcopy(self.raw)
        raw["effects"].append(gate.RawEffect(
            "sdk.huggingface.update_repo_settings", "external-write",
            gate.LIFECYCLE_CONTROLLER, 389,
        ))
        denied = self.bind(raw=raw)
        self.assertIn("MUTATION_BUDGET_EXCEEDED", denied["reason_codes"])
        self.assertIn("EXTERNAL_WRITE_BUDGET_EXCEEDED", denied["reason_codes"])
        self.assertEqual(denied["external_write_sites"], 4)

    def test_possible_targets_conflict_with_whole_and_subresource_writers(self) -> None:
        provider = next(item for item in self.bind()["effects"] if item["sink"] == "sdk.huggingface.update_repo_settings")
        records = gate.conflicts([
            {"workflow": gate.LIFECYCLE_WORKFLOW, "effects": [provider]},
            {"workflow": "nexus", "effects": [{"resource": "huggingface:space:SZLHOLDINGS/nexus", "access": "external-write"}]},
            {"workflow": "card", "effects": [{"resource": "huggingface:space:SZLHOLDINGS/README:settings", "access": "external-write"}]},
            {"workflow": "other", "effects": [{"resource": "huggingface:space:OTHER/demo", "access": "external-write"}]},
        ])
        self.assertEqual(
            {item["resource"] for item in records},
            {"huggingface:space:SZLHOLDINGS/nexus", "huggingface:space:SZLHOLDINGS/README"},
        )


class CanonicalRuntimePublisherTests(unittest.TestCase):
    """No generic checkout, reusable-call or write-grant exemption is created."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        cls.source = cls.root.joinpath(gate.RUNTIME_PUBLISHER).read_text("utf-8")
        cls.document, _ = gate.parse_workflow_yaml(cls.source)
        cls.witness = cls.root.joinpath(gate.RUNTIME_WITNESS).read_text("utf-8")
        cls.witness_document, _ = gate.parse_workflow_yaml(cls.witness)
        spec = importlib.util.spec_from_file_location("runtime_contract_fixture", cls.root / gate.RUNTIME_VALIDATOR)
        cls.contract = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.contract)

    def source_for(self, document):
        import yaml
        return yaml.safe_dump(document, sort_keys=False)

    def assert_hard_denied(self, document, path=None):
        path = path or gate.RUNTIME_PUBLISHER
        source = self.source_for(document)
        parsed = gate.analyze_workflow_source(source, path=path)
        self.assertTrue(any(item.code in gate.NON_REVIEWABLE_UNKNOWN_CODES for item in parsed["unknowns"]),
                        [(item.code, item.line) for item in parsed["unknowns"]])

    def test_exact_profile_and_attestation_effects(self):
        parsed = gate.analyze_workflow_source(self.source, path=gate.RUNTIME_PUBLISHER)
        self.assertTrue(gate.canonical_runtime_profile(self.document))
        self.assertTrue(gate.runtime_signing_job(self.document))
        self.assertEqual(set(parsed["dependencies"]), gate.RUNTIME_TOOLS)
        self.assertEqual(set(parsed["scoped_write_permissions"]), {"id-token:write", "attestations:write"})
        self.assertFalse(set(item.code for item in parsed["unknowns"]) & gate.NON_REVIEWABLE_UNKNOWN_CODES)
        sinks = [effect.sink for effect in parsed["effects"]]
        for sink in ("github.oidc.issue", "sigstore.certificate.issue", "sigstore.transparency.append",
                     "github.attestation.upload", "runner.attestation.bundle"):
            self.assertEqual(sinks.count(sink), 1)
        self.assertEqual(sum(effect.sink == "github.contents.checkout" and "a11oy" in effect.resource
                             for effect in parsed["effects"]), 1)
        self.assertNotIn("tools/requirements/hf-publisher.lock", parsed["dependencies"])

    def test_contract_call_is_exact_and_read_only(self):
        parsed = gate.analyze_workflow_source(self.witness, path=gate.RUNTIME_WITNESS)
        self.assertTrue(gate.runtime_contract_call(self.witness_document))
        self.assertEqual([effect.access for effect in parsed["effects"]], ["read", "read"])
        self.assertEqual(parsed["credentials"], ["GITHUB_TOKEN"])
        self.assertEqual(set(parsed["dependencies"]), {gate.RUNTIME_PUBLISHER, gate.RUNTIME_VALIDATOR})

    def test_canonical_scope_is_not_reusable_elsewhere(self):
        self.assert_hard_denied(self.document, path=WORKFLOW_PATH)
        self.assert_hard_denied(self.witness_document, path=WORKFLOW_PATH)

    def test_checkout_pair_deviations_fail_closed(self):
        for index, field, value in ((0, "repository", "other/repo"), (0, "ref", "${{ github.sha }}"),
                (0, "path", "caller"), (0, "token", "${{ github.token }}"),
                (0, "submodules", "recursive"), (0, "persist-credentials", "true")):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.document)
                changed["jobs"]["invocation"]["steps"][index]["with"][field] = value
                self.assert_hard_denied(changed)
        for field, value in (("repository", "other/repo"), ("ref", "main"), ("path", "tools"), ("ssh-key", "${{ secrets.KEY }}")):
            with self.subTest(caller=field):
                changed = copy.deepcopy(self.document)
                changed["jobs"]["hf-deploy"]["steps"][1]["with"][field] = value
                self.assert_hard_denied(changed)

    def test_guards_dependencies_and_types_cannot_be_weakened(self):
        for job in ("hf-deploy", "runtime-attestation", "runtime-readback", "exact-source-contract"):
            for key, value in (("if", "${{ always() }}"), ("needs", "other"), ("continue-on-error", "true")):
                with self.subTest(job=job, key=key):
                    changed = copy.deepcopy(self.document)
                    changed["jobs"][job][key] = value
                    self.assert_hard_denied(changed)
        for name in ("contract-only", "runtime-identity", "require-default-branch-tip"):
            changed = copy.deepcopy(self.document)
            changed["on"]["workflow_call"]["inputs"][name]["type"] = "string"
            self.assert_hard_denied(changed)
        changed = copy.deepcopy(self.document)
        changed["jobs"]["invocation"]["steps"][1]["env"]["HF_REPO"] = "SZLHOLDINGS/other"
        self.assert_hard_denied(changed)

    def test_signer_cannot_acquire_shell_credentials_or_more_authority(self):
        changes = (
            lambda job: job["steps"].append({"run": "echo unsafe"}),
            lambda job: job.update(env={"TOKEN": "${{ github.token }}"}),
            lambda job: job["permissions"].update({"contents": "write"}),
            lambda job: job["steps"][1]["with"].update({"push-to-registry": "true"}),
            lambda job: job["steps"][1]["with"].update({"github-token": "${{ github.token }}"}),
            lambda job: job["steps"][1]["with"].update({"subject-path": "other.json"}),
            lambda job: job["steps"][1].update(uses="actions/attest-build-provenance@main"),
            lambda job: job["steps"][0]["with"].update({"run-id": "123"}),
            lambda job: job["steps"][0]["with"].update({"repository": "other/repo"}),
        )
        for index, mutate in enumerate(changes):
            with self.subTest(index=index):
                changed = copy.deepcopy(self.document)
                mutate(changed["jobs"]["runtime-attestation"])
                self.assert_hard_denied(changed)

    def test_attempt_artifacts_and_required_input_pair(self):
        for job_name in ("hf-deploy", "runtime-attestation", "runtime-readback"):
            for index, step in enumerate(self.document["jobs"][job_name]["steps"]):
                if step.get("with", {}).get("name") in {gate.RUNTIME_BINDING_ARTIFACT, gate.RUNTIME_INPUTS_ARTIFACT}:
                    for name in ("prior-attempt", "binding-${{ github.run_id }}", "${{ inputs.ref }}"):
                        changed = copy.deepcopy(self.document)
                        changed["jobs"][job_name]["steps"][index]["with"]["name"] = name
                        self.assert_hard_denied(changed)
        for job_name in ("hf-deploy", "runtime-readback"):
            changed = copy.deepcopy(self.document)
            for step in changed["jobs"][job_name]["steps"]:
                if step.get("run", "").startswith("test -s hf-deploy-manifest.json"):
                    step["run"] = "test -s hf-deploy-manifest.json\n"
            self.assert_hard_denied(changed)

    def test_witness_cannot_enable_publication_or_replace_callee(self):
        for key, value in (("uses", "./.github/workflows/other.yml"), ("secrets", "inherit"),
                ("with", {"contract-only": "false"}), ("with", {"contract-only": "${{ inputs.contract }}"})):
            changed = copy.deepcopy(self.witness_document)
            changed["jobs"]["reusable-publisher-exact-source-witness"][key] = value
            self.assert_hard_denied(changed, path=gate.RUNTIME_WITNESS)
        changed = copy.deepcopy(self.document)
        changed["jobs"]["exact-source-contract"]["steps"][1]["run"] += "curl https://example.invalid\n"
        self.assert_hard_denied(changed)

    def test_binder_rejects_guard_drift_or_unreviewable_callee_even_when_pinned(self):
        source = self.witness.encode()
        parsed = gate.analyze_workflow_source(self.witness, path=gate.RUNTIME_WITNESS)
        declaration = policy_for(source, workflow_path=gate.RUNTIME_WITNESS)["workflow_declarations"][gate.RUNTIME_WITNESS]
        dependencies = {gate.RUNTIME_PUBLISHER: self.source.encode(), gate.RUNTIME_VALIDATOR: self.root.joinpath(gate.RUNTIME_VALIDATOR).read_text("utf-8").encode()}
        for target in (gate.RUNTIME_VALIDATOR, gate.RUNTIME_PUBLISHER):
            changed = dict(dependencies)
            if target == gate.RUNTIME_VALIDATOR:
                changed[target] += b"\n# drift\n"
            else:
                bad = copy.deepcopy(self.document)
                bad["jobs"]["hf-deploy"]["if"] = "${{ always() }}"
                changed[target] = self.source_for(bad).encode()
            candidate = copy.deepcopy(declaration)
            # Exact-byte review cannot waive these execution boundaries.
            candidate["reviewed_unknowns"] = {"files": {gate.RUNTIME_WITNESS: gate.sha256_bytes(source),
                **{key: gate.sha256_bytes(value) for key, value in changed.items()}}, "unknowns": []}
            bound = gate.bind_declaration(gate.RUNTIME_WITNESS, source, parsed, candidate, changed)
            self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", bound["reason_codes"])

    def test_bounded_invocation_guard(self):
        env = {"WORKFLOW_REPOSITORY": "szl-holdings/.github", "WORKFLOW_SHA": "a" * 40,
            "EVENT_SHA": "b" * 40, "CONTRACT_ONLY": "false", "CALLER_REPOSITORY": "szl-holdings/a11oy",
            "EVENT_REF": "refs/heads/main", "EVENT_NAME": "push", "DEPLOY_REF": "b" * 40,
            "HF_REPO": "SZLHOLDINGS/a11oy", "RUNTIME_IDENTITY": "true", "REQUIRE_TIP": "true",
            "DOCKERFILE": "Dockerfile", "SOURCE_REVISION_FILE": "", "SOURCE_VARIABLE": "SZL_GIT_SHA",
            "SOURCE_PROBE": "/api/build-info", "INCLUDE_README": "true", "PRUNE": "true",
            "RESTART": "false", "WAIT_RUNNING": "600"}
        self.assertEqual(self.contract.validate(env), "CANONICAL_A11OY_PUBLICATION")
        for key, bad in (("WORKFLOW_REPOSITORY", "other/repo"), ("WORKFLOW_SHA", "main"),
                ("EVENT_SHA", "b" * 39), ("CONTRACT_ONLY", "FALSE"), ("CALLER_REPOSITORY", "szl-holdings/other"),
                ("EVENT_REF", "refs/heads/feature"), ("EVENT_NAME", "pull_request"), ("DEPLOY_REF", "main"),
                ("HF_REPO", "SZLHOLDINGS/other"), ("RUNTIME_IDENTITY", "false"), ("REQUIRE_TIP", "false"),
                ("DOCKERFILE", "other/Dockerfile"), ("SOURCE_REVISION_FILE", "generated.py"),
                ("SOURCE_VARIABLE", "other"), ("SOURCE_PROBE", "//elsewhere"), ("INCLUDE_README", "false"),
                ("PRUNE", "TRUE"), ("RESTART", "yes"), ("WAIT_RUNNING", "1201"), ("WAIT_RUNNING", "-1"),
                ("WAIT_RUNNING", "1;exit")):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                self.contract.validate({**env, key: bad})
        witness = {**env, "CONTRACT_ONLY": "true", "CALLER_REPOSITORY": "szl-holdings/.github",
                   "EVENT_SHA": "a" * 40, "RUNTIME_IDENTITY": "false"}
        self.assertEqual(self.contract.validate(witness), "READ_ONLY_EXACT_SOURCE_CONTRACT")
        for key, value in (("EVENT_SHA", "b" * 40), ("CALLER_REPOSITORY", "szl-holdings/a11oy"), ("RUNTIME_IDENTITY", "true")):
            with self.subTest(witness=key), self.assertRaises(ValueError):
                self.contract.validate({**witness, key: value})


class CanonicalSeismicPublisherTests(unittest.TestCase):
    """The seismic publisher has a separate exact-byte effect boundary."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        cls.source = cls.root.joinpath(gate.SEISMIC_PUBLISHER).read_text("utf-8")
        cls.witness = cls.root.joinpath(gate.SEISMIC_WITNESS).read_text("utf-8")
        cls.policy = json.loads(cls.root.joinpath(POLICY_PATH).read_text("utf-8"))

    def bound(self, path: str, source: str, *, validator: bytes | None = None):
        analysis = gate.analyze_workflow_source(source, path=path)
        dependencies = {
            dep: self.root.joinpath(dep).read_text("utf-8").encode("utf-8")
            for dep in analysis["dependencies"]
            if self.root.joinpath(dep).is_file()
        }
        if validator is not None:
            dependencies[gate.SEISMIC_VALIDATOR] = validator
        declaration = self.policy["workflow_declarations"][path]
        return gate.bind_declaration(path, source.encode("utf-8"), analysis,
                                     declaration, dependencies)

    def test_exact_seismic_publisher_and_read_only_witness_are_admitted(self):
        publisher, _ = gate.parse_workflow_yaml(self.source)
        witness, _ = gate.parse_workflow_yaml(self.witness)
        self.assertTrue(gate.seismic_publisher_profile(self.source, publisher))
        self.assertTrue(gate.seismic_contract_call(self.witness, witness))
        for path, source, expected_writes in (
            (gate.SEISMIC_PUBLISHER, self.source, 6),
            (gate.SEISMIC_WITNESS, self.witness, 0),
        ):
            with self.subTest(path=path):
                result = self.bound(path, source)
                self.assertEqual(result["verdict"], "ALLOW", result["reason_codes"])
                self.assertEqual(result["external_write_sites"], expected_writes)
                self.assertTrue(result["reviewed_unknowns_applied"])

    def test_target_checkout_lock_tool_revision_branch_guard_and_source_drift_deny(self):
        changes = (
            ("repository: szl-holdings/szl-seismic-review",
             "repository: szl-holdings/other"),
            ("--hf-repo SZLHOLDINGS/szl-seismic-review",
             "--hf-repo SZLHOLDINGS/other"),
            ("group: hf-deploy-SZLHOLDINGS/szl-seismic-review",
             "group: hf-deploy-SZLHOLDINGS/other"),
            ("ref: ${{ job.workflow_sha }}", "ref: main"),
            ("if: ${{ inputs.contract-only == false }}", "if: ${{ always() }}"),
            ("--manifest-out hf-deploy-manifest.json",
             "--prune --manifest-out hf-deploy-manifest.json"),
            ("# This version keeps publication and public readback under one Space writer lock.",
             "# Changed without an effect-policy review."),
        )
        for original, replacement in changes:
            with self.subTest(change=original):
                self.assertIn(original, self.source)
                changed = self.source.replace(original, replacement, 1)
                analysis = gate.analyze_workflow_source(changed, path=gate.SEISMIC_PUBLISHER)
                self.assertIn("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED",
                              {item.code for item in analysis["unknowns"]})
                result = self.bound(gate.SEISMIC_PUBLISHER, changed)
                self.assertEqual(result["verdict"], "DENY")
                self.assertIn("WORKFLOW_DIGEST_MISMATCH", result["reason_codes"])
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", result["reason_codes"])

    def test_witness_and_validator_cannot_change_under_existing_declaration(self):
        for original, replacement in (
            ("contract-only: true", "contract-only: false"),
            ("uses: ./.github/workflows/reusable-hf-deploy-seismic.yml",
             "uses: ./.github/workflows/reusable-hf-deploy.yml"),
            ("HF_TOKEN: ${{ github.token }}", "HF_TOKEN: ${{ secrets.HF_TOKEN }}"),
        ):
            with self.subTest(change=original):
                changed = self.witness.replace(original, replacement, 1)
                result = self.bound(gate.SEISMIC_WITNESS, changed)
                self.assertEqual(result["verdict"], "DENY")
                self.assertIn("WORKFLOW_DIGEST_MISMATCH", result["reason_codes"])
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", result["reason_codes"])
        validator = self.root.joinpath(gate.SEISMIC_VALIDATOR).read_text("utf-8").encode("utf-8")
        result = self.bound(gate.SEISMIC_PUBLISHER, self.source,
                            validator=validator + b"\n# unreviewed change\n")
        self.assertEqual(result["verdict"], "DENY")
        self.assertIn("CANONICAL_RUNTIME_VALIDATOR_MISMATCH",
                      {item["code"] for item in result["unknowns"]})


class CanonicalTheGridPublisherTests(unittest.TestCase):
    """The-grid publisher has a separate exact-byte effect boundary."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        cls.source = cls.root.joinpath(gate.THE_GRID_PUBLISHER).read_text("utf-8")
        cls.witness = cls.root.joinpath(gate.THE_GRID_WITNESS).read_text("utf-8")
        cls.policy = json.loads(cls.root.joinpath(POLICY_PATH).read_text("utf-8"))

    def bound(self, path: str, source: str, *, validator: bytes | None = None):
        analysis = gate.analyze_workflow_source(source, path=path)
        dependencies = {
            dep: self.root.joinpath(dep).read_text("utf-8").encode("utf-8")
            for dep in analysis["dependencies"]
            if self.root.joinpath(dep).is_file()
        }
        if validator is not None:
            dependencies[gate.THE_GRID_VALIDATOR] = validator
        declaration = self.policy["workflow_declarations"][path]
        return gate.bind_declaration(path, source.encode("utf-8"), analysis,
                                     declaration, dependencies)

    def test_exact_the_grid_publisher_and_read_only_witness_are_admitted(self):
        publisher, _ = gate.parse_workflow_yaml(self.source)
        witness, _ = gate.parse_workflow_yaml(self.witness)
        self.assertTrue(gate.the_grid_publisher_profile(self.source, publisher))
        self.assertTrue(gate.the_grid_contract_call(self.witness, witness))
        for path, source, expected_writes in (
            (gate.THE_GRID_PUBLISHER, self.source, 5),
            (gate.THE_GRID_WITNESS, self.witness, 0),
        ):
            with self.subTest(path=path):
                result = self.bound(path, source)
                self.assertEqual(result["verdict"], "ALLOW", result["reason_codes"])
                self.assertEqual(result["external_write_sites"], expected_writes)
                self.assertTrue(result["reviewed_unknowns_applied"])

    def test_target_checkout_lock_tool_revision_branch_guard_and_source_drift_deny(self):
        changes = (
            ("repository: szl-holdings/The-grid", "repository: szl-holdings/other"),
            ("--hf-repo SZLHOLDINGS/the-grid", "--hf-repo SZLHOLDINGS/other"),
            ("group: hf-deploy-SZLHOLDINGS/the-grid",
             "group: hf-deploy-SZLHOLDINGS/other"),
            ("ref: ${{ job.workflow_sha }}", "ref: main"),
            ("if: ${{ inputs.contract-only == false }}", "if: ${{ always() }}"),
            ("--manifest-out hf-deploy-manifest.json",
             "--prune --manifest-out hf-deploy-manifest.json"),
            ("# readback share one Space writer lock.",
             "# Changed without an effect-policy review."),
        )
        for original, replacement in changes:
            with self.subTest(change=original):
                self.assertIn(original, self.source)
                changed = self.source.replace(original, replacement, 1)
                analysis = gate.analyze_workflow_source(changed, path=gate.THE_GRID_PUBLISHER)
                self.assertIn("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED",
                              {item.code for item in analysis["unknowns"]})
                result = self.bound(gate.THE_GRID_PUBLISHER, changed)
                self.assertEqual(result["verdict"], "DENY")
                self.assertIn("WORKFLOW_DIGEST_MISMATCH", result["reason_codes"])
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", result["reason_codes"])

    def test_witness_and_validator_cannot_change_under_existing_declaration(self):
        for original, replacement in (
            ("contract-only: true", "contract-only: false"),
            ("uses: ./.github/workflows/reusable-hf-deploy-the-grid.yml",
             "uses: ./.github/workflows/reusable-hf-deploy.yml"),
            ("HF_TOKEN: ${{ github.token }}", "HF_TOKEN: ${{ secrets.HF_TOKEN }}"),
        ):
            with self.subTest(change=original):
                changed = self.witness.replace(original, replacement, 1)
                result = self.bound(gate.THE_GRID_WITNESS, changed)
                self.assertEqual(result["verdict"], "DENY")
                self.assertIn("WORKFLOW_DIGEST_MISMATCH", result["reason_codes"])
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", result["reason_codes"])
        validator = self.root.joinpath(gate.THE_GRID_VALIDATOR).read_text("utf-8").encode("utf-8")
        result = self.bound(gate.THE_GRID_PUBLISHER, self.source,
                            validator=validator + b"\n# unreviewed change\n")
        self.assertEqual(result["verdict"], "DENY")
        self.assertIn("CANONICAL_RUNTIME_VALIDATOR_MISMATCH",
                      {item["code"] for item in result["unknowns"]})


class CanonicalConstellationPublisherTests(unittest.TestCase):
    """Constellation has a separate exact-byte effect boundary."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        cls.source = cls.root.joinpath(gate.CONSTELLATION_PUBLISHER).read_text("utf-8")
        cls.witness = cls.root.joinpath(gate.CONSTELLATION_WITNESS).read_text("utf-8")
        cls.policy = json.loads(cls.root.joinpath(POLICY_PATH).read_text("utf-8"))

    def bound(self, path: str, source: str, *, validator: bytes | None = None):
        analysis = gate.analyze_workflow_source(source, path=path)
        dependencies = {
            dep: self.root.joinpath(dep).read_text("utf-8").encode("utf-8")
            for dep in analysis["dependencies"]
            if self.root.joinpath(dep).is_file()
        }
        if validator is not None:
            dependencies[gate.CONSTELLATION_VALIDATOR] = validator
        declaration = self.policy["workflow_declarations"][path]
        return gate.bind_declaration(path, source.encode("utf-8"), analysis,
                                     declaration, dependencies)

    def test_exact_constellation_publisher_and_read_only_witness_are_admitted(self):
        publisher, _ = gate.parse_workflow_yaml(self.source)
        witness, _ = gate.parse_workflow_yaml(self.witness)
        self.assertTrue(gate.constellation_publisher_profile(self.source, publisher))
        self.assertTrue(gate.constellation_contract_call(self.witness, witness))
        for path, source, expected_writes in (
            (gate.CONSTELLATION_PUBLISHER, self.source, 5),
            (gate.CONSTELLATION_WITNESS, self.witness, 0),
        ):
            with self.subTest(path=path):
                result = self.bound(path, source)
                self.assertEqual(result["verdict"], "ALLOW", result["reason_codes"])
                self.assertEqual(result["external_write_sites"], expected_writes)
                self.assertTrue(result["reviewed_unknowns_applied"])

    def test_target_checkout_lock_tool_revision_branch_guard_and_source_drift_deny(self):
        changes = (
            ("repository: szl-holdings/szl-receipt-constellation",
             "repository: szl-holdings/other"),
            ("--hf-repo SZLHOLDINGS/szl-receipt-constellation",
             "--hf-repo SZLHOLDINGS/other"),
            ("group: hf-deploy-SZLHOLDINGS/szl-receipt-constellation",
             "group: hf-deploy-SZLHOLDINGS/other"),
            ("ref: ${{ job.workflow_sha }}", "ref: main"),
            ("if: ${{ inputs.contract-only == false }}", "if: ${{ always() }}"),
            ("--manifest-out hf-deploy-manifest.json",
             "--prune --manifest-out hf-deploy-manifest.json"),
            ("# This version keeps publication and public readback under one Space writer lock.",
             "# Changed without an effect-policy review."),
        )
        for original, replacement in changes:
            with self.subTest(change=original):
                self.assertIn(original, self.source)
                changed = self.source.replace(original, replacement, 1)
                analysis = gate.analyze_workflow_source(changed, path=gate.CONSTELLATION_PUBLISHER)
                self.assertIn("CANONICAL_RUNTIME_INTERFACE_UNSUPPORTED",
                              {item.code for item in analysis["unknowns"]})
                result = self.bound(gate.CONSTELLATION_PUBLISHER, changed)
                self.assertEqual(result["verdict"], "DENY")
                self.assertIn("WORKFLOW_DIGEST_MISMATCH", result["reason_codes"])
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", result["reason_codes"])

    def test_witness_and_validator_cannot_change_under_existing_declaration(self):
        for original, replacement in (
            ("contract-only: true", "contract-only: false"),
            ("uses: ./.github/workflows/reusable-hf-deploy-constellation.yml",
             "uses: ./.github/workflows/reusable-hf-deploy.yml"),
            ("HF_TOKEN: ${{ github.token }}", "HF_TOKEN: ${{ secrets.HF_TOKEN }}"),
        ):
            with self.subTest(change=original):
                changed = self.witness.replace(original, replacement, 1)
                result = self.bound(gate.CONSTELLATION_WITNESS, changed)
                self.assertEqual(result["verdict"], "DENY")
                self.assertIn("WORKFLOW_DIGEST_MISMATCH", result["reason_codes"])
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", result["reason_codes"])
        validator = self.root.joinpath(gate.CONSTELLATION_VALIDATOR).read_text("utf-8").encode("utf-8")
        result = self.bound(gate.CONSTELLATION_PUBLISHER, self.source,
                            validator=validator + b"\n# unreviewed change\n")
        self.assertEqual(result["verdict"], "DENY")
        self.assertIn("CANONICAL_RUNTIME_VALIDATOR_MISMATCH",
                      {item["code"] for item in result["unknowns"]})


CODEQL_PIN = "915412ff23e8b7659517e607487dbeae018f2934"
CODEQL_INIT = f"github/codeql-action/init@{CODEQL_PIN}"
CODEQL_AUTOBUILD = f"github/codeql-action/autobuild@{CODEQL_PIN}"
CODEQL_ANALYZE = f"github/codeql-action/analyze@{CODEQL_PIN}"
CODEQL_RESOURCE = "runner:codeql:database"


def codeql_workflow(*, init: str | None = None, autobuild: str | None = None, analyze: str | None = None) -> bytes:
    steps = (
        "      - uses: " + (init or CODEQL_INIT) + "\n"
        "        with:\n"
        "          languages: javascript-typescript\n"
        "      - uses: " + (autobuild or CODEQL_AUTOBUILD) + "\n"
        "      - uses: " + (analyze or CODEQL_ANALYZE) + "\n"
        "        with:\n"
        "          upload: never\n"
        "          output: sarif-results\n"
    )
    return workflow(extra_step=steps)


class CodeqlAnalysisActionTests(unittest.TestCase):
    """The three pinned CodeQL analysis actions are classified only in their reviewed shape."""

    def observe(self, source: bytes) -> dict[str, object]:
        return gate.analyze_workflow_source(source.decode("utf-8"), path=WORKFLOW_PATH)

    def codes(self, source: bytes) -> set[str]:
        return {item.code for item in self.observe(source)["unknowns"]}

    def test_exact_pinned_shape_has_narrow_local_effects(self) -> None:
        observed = self.observe(codeql_workflow())
        self.assertEqual(
            sorted((item.sink, item.resource, item.access) for item in observed["effects"]),
            [
                ("github.contents.checkout", CHECKOUT_RESOURCE, "read"),
                ("runner.codeql.analyze", CODEQL_RESOURCE, "local-write"),
                ("runner.codeql.autobuild", CODEQL_RESOURCE, "local-write"),
                ("runner.codeql.init", CODEQL_RESOURCE, "local-write"),
            ],
        )
        codes = {item.code for item in observed["unknowns"]}
        self.assertFalse(codes & gate.NON_REVIEWABLE_UNKNOWN_CODES, codes)
        self.assertEqual(codes, {"ACTION_INPUTS_REVIEW_REQUIRED"})
        self.assertEqual(observed["credentials"], [])

    def test_only_the_three_pinned_commits_are_known(self) -> None:
        known = {
            action for action in gate.KNOWN_ACTION_EFFECTS
            if action.startswith("github/codeql-action/") and "/upload-sarif@" not in action
        }
        self.assertEqual(known, {CODEQL_INIT, CODEQL_AUTOBUILD, CODEQL_ANALYZE})
        self.assertEqual(gate.UPLOAD_SARIF_ACTION, f"github/codeql-action/upload-sarif@{CODEQL_PIN}")

    def test_unpinned_or_other_revisions_stay_unclassified(self) -> None:
        for action in ("init", "autobuild", "analyze"):
            for revision in ("v4", "v4.39.5", "0" * 40, "main"):
                with self.subTest(action=action, revision=revision):
                    ref = f"github/codeql-action/{action}@{revision}"
                    source = codeql_workflow(**{action: ref})
                    self.assertIn("UNCLASSIFIED_EXTERNAL_ACTION", self.codes(source))

    def test_unreviewed_codeql_inputs_are_nonreviewable(self) -> None:
        init_extra = {
            "config-file": "./codeql.yml", "queries": "security-extended", "packs": "x/y",
            "tools": "https://example.invalid/codeql.tgz", "token": "${{ secrets.X }}",
            "db-location": "/tmp/db", "source-root": "src", "build-mode": "none",
        }
        for key, value in init_extra.items():
            with self.subTest(action="init", key=key):
                step = (
                    f"      - uses: {CODEQL_INIT}\n        with:\n"
                    f"          languages: javascript-typescript\n          {key}: '{value}'\n"
                )
                self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", self.codes(workflow(extra_step=step)))
        for languages in ("${{ matrix.language }}", "JavaScript", "javascript, python", ""):
            with self.subTest(action="init", languages=languages):
                step = f"      - uses: {CODEQL_INIT}\n        with:\n          languages: '{languages}'\n"
                self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", self.codes(workflow(extra_step=step)))
        step = f"      - uses: {CODEQL_INIT}\n"
        self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", self.codes(workflow(extra_step=step)))
        for key, value in {"working-directory": "src", "token": "${{ github.token }}"}.items():
            with self.subTest(action="autobuild", key=key):
                step = f"      - uses: {CODEQL_AUTOBUILD}\n        with:\n          {key}: '{value}'\n"
                self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", self.codes(workflow(extra_step=step)))
        analyze_cases = {
            "default upload uploads to code scanning": "          output: sarif-results\n",
            "upload always": "          upload: always\n          output: sarif-results\n",
            "upload failure-only": "          upload: failure-only\n          output: sarif-results\n",
            "upload expression": "          upload: '${{ vars.UPLOAD }}'\n          output: sarif-results\n",
            "output traversal": "          upload: never\n          output: ../outside\n",
            "output expression": "          upload: never\n          output: '${{ env.OUT }}'\n",
            "category input": "          upload: never\n          output: sarif-results\n          category: x\n",
            "token input": "          upload: never\n          output: sarif-results\n          token: '${{ secrets.X }}'\n",
            "upload-database": "          upload: never\n          output: sarif-results\n          upload-database: 'true'\n",
            "no output": "          upload: never\n",
        }
        for label, inputs in analyze_cases.items():
            with self.subTest(action="analyze", case=label):
                step = f"      - uses: {CODEQL_ANALYZE}\n        with:\n{inputs}"
                self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", self.codes(workflow(extra_step=step)))
        self.assertIn("ACTION_EXTRA_EFFECT_UNSUPPORTED", self.codes(workflow(extra_step=f"      - uses: {CODEQL_ANALYZE}\n")))

    def test_unrelated_unknown_action_is_still_denied(self) -> None:
        for extra in (
            "      - uses: unreviewed/action@" + "a" * 40 + "\n",
            "      - uses: github/codeql-action/unreviewed@" + CODEQL_PIN + "\n",
            "      - uses: github/codeql-action/resolve-environment@" + CODEQL_PIN + "\n",
        ):
            with self.subTest(extra=extra):
                source = codeql_workflow() + extra.encode("utf-8")
                parsed, bound = bind_source(source, candidate=reviewed_policy_for(source))
                self.assertIn("UNCLASSIFIED_EXTERNAL_ACTION", {item.code for item in parsed["unknowns"]})
                self.assertEqual(bound["verdict"], "DENY")
                self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", bound["reason_codes"])

    def test_codeql_actions_do_not_grant_write_permissions(self) -> None:
        source = codeql_workflow().replace(
            b"permissions:\n  contents: read\n",
            b"permissions:\n  contents: read\n  security-events: write\n",
            1,
        )
        parsed, bound = bind_source(source, candidate=reviewed_policy_for(source))
        self.assertEqual(bound["verdict"], "DENY")
        self.assertEqual(parsed.get("scoped_write_permissions", []), [])

class DigestIssueScopeRegressionTests(unittest.TestCase):
    """The rolling-issue exemption remains tied to exact source and job scope."""

    root = CHECKER_PATH.parents[2]

    def setUp(self) -> None:
        def source(path: str) -> bytes:
            return (self.root / path).read_bytes().replace(b"\r\n", b"\n")

        self.controller = source(gate.DIGEST_CONTROLLER)
        self.dependencies = {gate.DIGEST_CONTROLLER: self.controller}
        self.main = source(gate.DIGEST_WORKFLOW)
        self.sweep = source(gate.ORGANIZATION_SWEEP_WORKFLOW)

    def scope(self, source: bytes, path: str = gate.ORGANIZATION_SWEEP_WORKFLOW) -> bool:
        return gate.digest_issue_scope(source, path, self.dependencies)

    def test_only_exact_main_and_sweep_shapes_are_admitted(self) -> None:
        self.assertTrue(self.scope(self.main, gate.DIGEST_WORKFLOW))
        self.assertTrue(self.scope(self.sweep))
        self.assertFalse(self.scope(self.sweep, WORKFLOW_PATH))
        self.assertFalse(self.scope(b"", gate.DIGEST_WORKFLOW))

    def test_bound_analysis_retains_exact_lock_for_conflict_handoff(self) -> None:
        for path in (gate.DIGEST_WORKFLOW, gate.ORGANIZATION_SWEEP_WORKFLOW):
            source = (self.root / path).read_bytes().replace(b"\r\n", b"\n")
            policy = json.loads((self.root / gate.DEFAULT_POLICY_PATH).read_text())
            declaration = policy["workflow_declarations"][path]
            declaration["source_sha256"] = gate.sha256_bytes(source)
            raw = gate.analyze_workflow_source(source.decode(), path=path)
            dependencies = {
                item: (self.root / item).read_bytes().replace(b"\r\n", b"\n")
                for item in raw["dependencies"]
                if (self.root / item).is_file()
            }
            bound = gate.bind_declaration(path, source, raw, declaration, dependencies)
            self.assertEqual(bound.get("rolling_issue_serialized"), gate.DIGEST_ISSUE_LOCK)
            self.assertNotIn("GITHUB_WRITE_PERMISSION_PRESENT", bound["reason_codes"])

    def test_issue_grant_cannot_move_or_expand(self) -> None:
        cases = {
            "sweep-root-write": (
                b"permissions:\n  contents: read\n",
                b"permissions:\n  contents: read\n  issues: write\n",
            ),
            "issue-job-missing": (b"      issues: write\n", b""),
            "issue-job-extra": (
                b"      issues: write\n",
                b"      issues: write\n      pull-requests: write\n",
            ),
            "other-job-write": (
                b"  contract:\n    name:",
                b"  contract:\n    permissions:\n      contents: read\n      issues: write\n    name:",
            ),
            "main-missing-grant": (
                b"permissions:\n  contents: read\n  issues: write\n",
                b"permissions:\n  contents: read\n",
            ),
        }
        for label, (old, new) in cases.items():
            with self.subTest(case=label):
                source = self.main if label == "main-missing-grant" else self.sweep
                path = gate.DIGEST_WORKFLOW if label == "main-missing-grant" else gate.ORGANIZATION_SWEEP_WORKFLOW
                changed = source.replace(old, new, 1)
                self.assertNotEqual(changed, source)
                self.assertFalse(self.scope(changed, path))

    def test_shared_non_cancelling_issue_lock_cannot_drift(self) -> None:
        for source, path in (
            (self.main, gate.DIGEST_WORKFLOW),
            (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW),
        ):
            with self.subTest(path=path):
                self.assertTrue(self.scope(source, path))
                for old, new in (
                    (b"group: ci-health-issue-szl-holdings-github", b"group: ci-health-issue-other"),
                    (b"cancel-in-progress: false", b"cancel-in-progress: true"),
                    (b"cancel-in-progress: false", b""),
                    (b"concurrency:\n", b""),
                ):
                    changed = source.replace(old, new, 1)
                    self.assertNotEqual(changed, source)
                    self.assertFalse(self.scope(changed, path))

    def test_serialized_issue_pair_is_exempt_only_with_exact_lock_evidence(self) -> None:
        import json
        policy = json.loads((self.root / gate.DEFAULT_POLICY_PATH).read_text())
        analyses = []
        for path in (gate.DIGEST_WORKFLOW, gate.ORGANIZATION_SWEEP_WORKFLOW):
            source = self.main if path == gate.DIGEST_WORKFLOW else self.sweep
            declaration = policy["workflow_declarations"][path]
            declaration["source_sha256"] = gate.sha256_bytes(source)
            raw = gate.analyze_workflow_source(source.decode(), path=path)
            dependencies = {
                item: (self.root / item).read_bytes().replace(b"\r\n", b"\n")
                for item in raw["dependencies"] if (self.root / item).is_file()
            }
            bound = gate.bind_declaration(path, source, raw, declaration, dependencies)
            effects = [item for item in bound["effects"] if item.get("resource") == gate.DIGEST_ISSUE_RESOURCE]
            self.assertTrue(effects)
            bound["effects"] = effects
            bound["census_effects"] = effects
            analyses.append(bound)
        self.assertEqual(gate.conflicts(analyses), [])
        analyses[0].pop("rolling_issue_serialized")
        self.assertEqual(len(gate.conflicts(analyses)), 1)
        analyses[0]["rolling_issue_serialized"] = copy.copy(gate.DIGEST_ISSUE_LOCK)
        analyses[0]["rolling_issue_serialized"]["cancel-in-progress"] = "true"
        self.assertEqual(len(gate.conflicts(analyses)), 1)
        analyses[0]["rolling_issue_serialized"] = copy.copy(gate.DIGEST_ISSUE_LOCK)
        analyses.append({
            "workflow": WORKFLOW_PATH,
            "effects": [{
                "sink": "github.issues.update", "resource": gate.DIGEST_ISSUE_RESOURCE,
                "access": "external-write", "path": gate.DIGEST_CONTROLLER, "line": 1,
            }],
            "source_sha256": "sha256:" + "0" * 64,
            "rolling_issue_serialized": True,
        })
        self.assertEqual(len(gate.conflicts(analyses)), 1)

    def test_pr_only_sweep_contract_does_not_occupy_the_writer_lock(self) -> None:
        import yaml
        document = yaml.safe_load(self.sweep)
        self.assertEqual(
            document["concurrency"],
            {"group": "organization-control-sweep-${{ github.ref }}", "cancel-in-progress": True},
        )
        health = document["jobs"]["organization-health"]
        self.assertEqual(health["if"], "github.event_name != 'pull_request'")
        self.assertEqual(
            health["concurrency"],
            {**gate.DIGEST_ISSUE_LOCK, "cancel-in-progress": False},
        )
        canonical, _ = gate.parse_workflow_yaml(self.sweep.decode())
        self.assertEqual(canonical["jobs"]["organization-health"]["concurrency"], gate.DIGEST_ISSUE_LOCK)
        for other_job in document["jobs"].values():
            if other_job is not health:
                self.assertNotIn("concurrency", other_job)
        changed = self.sweep.replace(
            b"  group: organization-control-sweep-${{ github.ref }}",
            b"  group: ci-health-issue-szl-holdings-github",
            1,
        )
        self.assertFalse(self.scope(changed))
        for old, new in (
            (b"    if: github.event_name != 'pull_request'", b"    if: 'true'"),
            (b"    if: github.event_name != 'pull_request'\n", b""),
        ):
            with self.subTest(condition=new):
                changed = self.sweep.replace(old, new, 1)
                self.assertNotEqual(changed, self.sweep)
                self.assertFalse(self.scope(changed, gate.ORGANIZATION_SWEEP_WORKFLOW))

    def test_writer_lock_is_required_exactly_once_at_each_live_job(self) -> None:
        for source, path, job_marker in (
            (self.main, gate.DIGEST_WORKFLOW, b"  digest:\n"),
            (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW, b"  organization-health:\n"),
        ):
            with self.subTest(path=path, case="missing-job-lock"):
                changed = source.replace(
                    b"      group: ci-health-issue-szl-holdings-github\n      cancel-in-progress: false\n",
                    b"",
                    1,
                )
                self.assertFalse(self.scope(changed, path))
            if path == gate.ORGANIZATION_SWEEP_WORKFLOW:
                with self.subTest(path=path, case="non-writer-job-lock"):
                    changed = source.replace(
                        b"  contract:\n    name: Compile and test all control contracts\n",
                        b"  contract:\n    name: Compile and test all control contracts\n"
                        b"    concurrency:\n      group: ci-health-issue-szl-holdings-github\n"
                        b"      cancel-in-progress: false\n",
                        1,
                    )
                    self.assertNotEqual(changed, source)
                    self.assertFalse(self.scope(changed, path))

    def test_issue_token_must_stay_on_exact_controller_step(self) -> None:
        token = b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n"
        for old, new in (
            (token, b"          CI_DIGEST_ISSUE_TOKEN: ${{ secrets.SZL_GITHUB_TOKEN }}\n"),
            (token, b""),
            (b"        id: health\n", b"        id: other\n"),
            (b"        id: health\n", b"        id: health\n        env:\n" + token),
        ):
            with self.subTest(change=new):
                changed = self.sweep.replace(old, new, 1)
                self.assertNotEqual(changed, self.sweep)
                self.assertFalse(self.scope(changed))

    def test_other_issue_job_steps_cannot_receive_the_workflow_token(self) -> None:
        for name in (b"GITHUB_TOKEN", b"CI_DIGEST_ISSUE_TOKEN", b"ALT_TOKEN"):
            for source, path in ((self.main, gate.DIGEST_WORKFLOW), (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW)):
                with self.subTest(path=path, variable=name):
                    marker = b"          EXIT_CODE: ${{ steps.digest.outputs.exit_code }}\n" if path == gate.DIGEST_WORKFLOW else b"          EXIT_CODE: ${{ steps.health.outputs.exit_code }}\n"
                    env = b"          " + name + b": ${{ github.token }}\n"
                    changed = source.replace(marker, marker + env, 1)
                    self.assertNotEqual(changed, source)
                    parsed = gate.analyze_workflow_source(changed.decode("utf-8"), path=path)
                    self.assertFalse(any(item.code in gate.NON_REVIEWABLE_UNKNOWN_CODES for item in parsed["unknowns"]))
                    self.assertNotIn("issues:write", parsed.get("scoped_write_permissions", []))
                    self.assertFalse(self.scope(changed, path))

    def test_github_token_aliases_cannot_escape_write_scope(self) -> None:
        for source, path in ((self.main, gate.DIGEST_WORKFLOW), (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW)):
            main = path == gate.DIGEST_WORKFLOW
            cases = (
                ("workflow", b"jobs:\n", b"  ALT_TOKEN: ${{ github.token }}\njobs:\n") if main else ("workflow", b"jobs:\n", b"env:\n  ALT_TOKEN: ${{ github.token }}\njobs:\n"),
                ("issue-job", b"  digest:\n" if main else b"  organization-health:\n", (b"  digest:\n" if main else b"  organization-health:\n") + b"    env:\n      ALT_TOKEN: ${{ github.token }}\n"),
                (
                    "existing-step-env",
                    b"          EXIT_CODE: ${{ steps.digest.outputs.exit_code }}\n" if main else b"          EXIT_CODE: ${{ steps.health.outputs.exit_code }}\n",
                    (b"          EXIT_CODE: ${{ steps.digest.outputs.exit_code }}\n" if main else b"          EXIT_CODE: ${{ steps.health.outputs.exit_code }}\n") + b"          ALT_TOKEN: ${{ github.token }}\n",
                ),
                (
                    "action-step-env",
                    b"      - name: Checkout\n" if main else b"      - name: Checkout current protected main\n",
                    (b"      - name: Checkout\n" if main else b"      - name: Checkout current protected main\n") + b"        env:\n          ALT_TOKEN: ${{ github.token }}\n",
                ),
                (
                    "controller-step-alias",
                    b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n",
                    b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n          ALT_TOKEN: ${{ github.token }}\n",
                ),
            )
            for label, old, new in cases:
                with self.subTest(path=path, case=label):
                    changed = source.replace(old, new, 1)
                    self.assertNotEqual(changed, source)
                    parsed = gate.analyze_workflow_source(changed.decode("utf-8"), path=path)
                    self.assertFalse(any(item.code in gate.NON_REVIEWABLE_UNKNOWN_CODES for item in parsed["unknowns"]))
                    self.assertNotIn("issues:write", parsed.get("scoped_write_permissions", []))
                    self.assertFalse(self.scope(changed, path))

    def test_token_expression_forms_fail_closed(self) -> None:
        for value in (
            "${{ github.token }}",
            "${{ github['token'] }}",
            '${{ github["token"] }}',
            "${{ github.repository && github.token }}",
            "${{ toJSON(github) }}",
            "${{ github.token",
            "${{ format('}} {0}', github.token) }}",
            "${{ github[inputs.key] }}",
        ):
            with self.subTest(value=value):
                self.assertTrue(gate.env_contains_github_token({"ALT_TOKEN": value}))
        for value in (
            "${{ github.repository }}",
            "${{ github['ref'] }}",
            "${{ 'github.token' }}",
            "${{ secrets.OTHER_TOKEN }}",
            "literal",
        ):
            with self.subTest(value=value):
                self.assertFalse(gate.env_contains_github_token({"ALT_TOKEN": value}))

    def test_token_aliases_are_bound_by_expression_at_each_scope(self) -> None:
        scopes = (
            ("workflow", b"jobs:\n", b"env:\n  {entry}\njobs:\n"),
            ("job", b"  organization-health:\n", b"  organization-health:\n    env:\n      {entry}\n"),
            ("other-step", b"          EXIT_CODE: ${{ steps.health.outputs.exit_code }}\n", b"          {entry}\n          EXIT_CODE: ${{ steps.health.outputs.exit_code }}\n"),
        )
        for scope, old, template in scopes:
            for alias in (b"REPOSITORY_GITHUB_TOKEN", b"APPARENTLY_UNRELATED"):
                for expression in (b"github.token", b"github['token']", b'toJSON(github)', b"github[inputs.key]", b"format('}} {0}', github.token)"):
                    with self.subTest(scope=scope, alias=alias, expression=expression):
                        new = template.replace(b"{entry}", alias + b": ${{ " + expression + b" }}")
                        changed = self.sweep.replace(old, new, 1)
                        self.assertNotEqual(changed, self.sweep)
                        self.assertFalse(self.scope(changed))
            for label, entry, expected in (
                ("composite", b"COMPOSITE_ALIAS: prefix-${{ github.token }}", False),
                ("non-token", b"NON_TOKEN_METADATA: ${{ github.repository }}", True),
                ("token-literal", b"NON_TOKEN_METADATA: ${{ 'github.token' }}", True),
                ("non-token-lookup", b"NON_TOKEN_METADATA: ${{ github['ref'] }}", True),
            ):
                with self.subTest(scope=scope, expression=label):
                    changed = self.sweep.replace(old, template.replace(b"{entry}", entry), 1)
                    self.assertEqual(self.scope(changed), expected)

    def test_quoted_delimiter_cannot_hide_extra_controller_or_reader_tokens(self) -> None:
        exposure = b"          APPARENTLY_UNRELATED: ${{ format('}} {0}', github.token) }}\n"
        for source, path, marker in (
            (self.main, gate.DIGEST_WORKFLOW, b"          REPOSITORY_GITHUB_TOKEN: ${{ github.token }}\n"),
            (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW, b"          GITHUB_TOKEN: ${{ github.token }}\n"),
        ):
            changed = source.replace(marker, marker + exposure, 1)
            self.assertNotEqual(changed, source)
            self.assertFalse(self.scope(changed, path))

    def test_valid_token_shapes_preserve_readers_and_controller_aliases(self) -> None:
        self.assertIn(b"          REPOSITORY_GITHUB_TOKEN: ${{ github.token }}\n", self.main)
        self.assertTrue(self.scope(self.main, gate.DIGEST_WORKFLOW))
        self.assertTrue(self.scope(self.sweep))
        alternate_reader = self.sweep.replace(
            b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n",
            b"          CI_DIGEST_ISSUE_TOKEN: ${{ github['token'] }}\n",
            1,
        )
        self.assertFalse(self.scope(alternate_reader))
        noncredential_aliases = self.sweep.replace(
            b"  organization-health:\n",
            b"  organization-health:\n    env:\n      REPOSITORY_GITHUB_TOKEN: ${{ github.repository }}\n      CI_DIGEST_ISSUE_TOKEN: not-a-token\n",
            1,
        )
        self.assertTrue(self.scope(noncredential_aliases))
        readonly_alias = self.sweep.replace(
            b"          GITHUB_TOKEN: ${{ github.token }}\n          HF_ORG_TOKEN:",
            b"          GITHUB_TOKEN: ${{ github.token }}\n          REPOSITORY_GITHUB_TOKEN: not-a-token\n          HF_ORG_TOKEN:",
            1,
        )
        self.assertTrue(self.scope(readonly_alias))

    def test_controller_cannot_receive_an_extra_or_missing_token_alias(self) -> None:
        for old, new in (
            (
                b"          REPOSITORY_GITHUB_TOKEN: ${{ github.token }}\n",
                b"          REPOSITORY_GITHUB_TOKEN: ${{ github.repository }}\n",
            ),
            (b"          REPOSITORY_GITHUB_TOKEN: ${{ github.token }}\n", b""),
            (
                b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n",
                b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n          OTHER_READER: ${{ github.token }}\n",
            ),
            (
                b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}\n",
                b"          CI_DIGEST_ISSUE_TOKEN: ${{ github.token }}-${{ github.run_id }}\n",
            ),
        ):
            with self.subTest(old=old, new=new):
                changed = self.main.replace(old, new, 1)
                self.assertNotEqual(changed, self.main)
                self.assertFalse(self.scope(changed, gate.DIGEST_WORKFLOW))

    def test_readonly_workflow_token_cannot_change_alias_or_scope(self) -> None:
        marker = b"          GITHUB_TOKEN: ${{ github.token }}\n          HF_ORG_TOKEN:"
        for old, new in (
            (marker, b"          GITHUB_TOKEN: ${{ github.token }}\n          OTHER_ALIAS: ${{ github.token }}\n          HF_ORG_TOKEN:"),
            (marker, b"          GITHUB_TOKEN: ${{ secrets.SZL_GITHUB_TOKEN }}\n          HF_ORG_TOKEN:"),
            (b"  contract:\n    name:", b"  contract:\n    env:\n      GITHUB_TOKEN: ${{ github.token }}\n    name:"),
        ):
            with self.subTest(old=old, new=new):
                changed = self.sweep.replace(old, new, 1)
                self.assertNotEqual(changed, self.sweep)
                self.assertFalse(self.scope(changed))

    def test_controller_cannot_use_another_supplied_secret(self) -> None:
        changed = self.controller.replace(
            b"    token = _issue_token()\n",
            b'    token = os.environ.get("SZL_GITHUB_TOKEN") or ""\n',
            1,
        )
        self.assertNotEqual(changed, self.controller)
        self.assertFalse(gate.digest_controller_contract(changed))
        self.assertFalse(gate.digest_issue_scope(
            self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW,
            {gate.DIGEST_CONTROLLER: changed},
        ))

    def test_token_cannot_be_promoted_to_job_or_workflow_scope(self) -> None:
        for name, prefix in (("workflow", b"jobs:\n"), ("job", b"  organization-health:\n")):
            for variable in (b"GITHUB_TOKEN", b"CI_DIGEST_ISSUE_TOKEN", b"ALT_TOKEN"):
                with self.subTest(scope=name, variable=variable):
                    indented = b"  " + variable + b": ${{ github.token }}\n"
                    changed = self.sweep.replace(prefix, prefix + indented, 1)
                    self.assertNotEqual(changed, self.sweep)
                    self.assertFalse(self.scope(changed))
        duplicate = self.sweep.replace(b"  github-license:\n", b"  second-health:\n" + self.sweep.split(b"  organization-health:\n", 1)[1].split(b"  github-license:\n", 1)[0] + b"  github-license:\n", 1)
        self.assertFalse(self.scope(duplicate))

    def test_create_is_single_attempt_and_fixed_rolling_issue_only(self) -> None:
        self.assertTrue(gate.digest_controller_contract(self.controller))
        cases = (
            (b"attempts=1,\n", b"attempts=3,\n"),
            (b"attempts=1,\n", b""),
            (b'ISSUE_LABEL = "ci-health"', b'ISSUE_LABEL = "other"'),
            (b'ISSUE_REPOSITORY = f"{ORG}/.github"', b'ISSUE_REPOSITORY = f"{ORG}/other"'),
            ('ISSUE_TITLE = "🔴 CI Health Digest — org-wide"'.encode("utf-8"), b'ISSUE_TITLE = "other"'),
            (b'os.environ.get("CI_DIGEST_ISSUE_TOKEN")', b'os.environ.get("OTHER_TOKEN")'),
        )
        for old, new in cases:
            with self.subTest(old=old):
                changed = self.controller.replace(old, new, 1)
                self.assertNotEqual(changed, self.controller)
                self.assertFalse(gate.digest_controller_contract(changed))

    def test_app_token_only_for_exact_digest_inputs(self) -> None:
        action = b"actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"
        inputs = (
            b"          client-id: ${{ vars.QILLQAQ_CLIENT_ID }}\n",
            b"          private-key: ${{ secrets.QILLQAQ_PRIVATE_KEY }}\n",
            b"          owner: ${{ github.repository_owner }}\n",
            b"          permission-actions: read\n",
            b"          permission-contents: read\n",
            b"          permission-organization-administration: read\n",
        )
        for source, path in ((self.main, gate.DIGEST_WORKFLOW), (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW)):
            analysis = gate.analyze_workflow_source(source.decode("utf-8"), path=path)
            self.assertIn("github:app:qillqaq:installation-token", {effect.resource for effect in analysis["effects"]})
            mutations = [(line, line.split(b":", 1)[0] + b": unsupported\n", "changed") for line in inputs]
            mutations += [(line, b"", "missing") for line in inputs]
            mutations += [(
                b"          permission-actions: read\n",
                b"          permission-actions: read\n          permission-issues: write\n",
                "additional",
            ), (action, action[:-1] + b"d", "pin-mutation")]
            for old, new, label in mutations:
                with self.subTest(path=path, input=old, mutation=label):
                    changed = source.replace(old, new, 1)
                    self.assertNotEqual(changed, source)
                    changed_analysis = gate.analyze_workflow_source(changed.decode("utf-8"), path=path)
                    codes = {item.code for item in changed_analysis["unknowns"]}
                    expected = "UNCLASSIFIED_EXTERNAL_ACTION" if label == "pin-mutation" else "ACTION_EXTRA_EFFECT_UNSUPPORTED"
                    self.assertIn(expected, codes)
                    self.assertTrue(codes & gate.NON_REVIEWABLE_UNKNOWN_CODES)
                    app_effects = [
                        effect for effect in changed_analysis["effects"]
                        if effect.sink.startswith("github.app.")
                    ]
                    self.assertEqual(app_effects, [], "generic token-mint fallback must not bypass the exact recognizer")
            candidate = gate.load_policy_bytes(
                (self.root / gate.DEFAULT_POLICY_PATH).read_bytes(), as_of=date(2026, 12, 24)
            )["workflow_declarations"][path]
            candidate["source_sha256"] = gate.sha256_bytes(source.replace(b"          permission-actions: read\n", b"          permission-actions: write\n", 1))
            changed = source.replace(b"          permission-actions: read\n", b"          permission-actions: write\n", 1)
            parsed = gate.analyze_workflow_source(changed.decode("utf-8"), path=path)
            bound = gate.bind_declaration(path, changed, parsed, candidate, self.dependencies)
            self.assertEqual(bound["verdict"], "DENY")
            self.assertIn("UNREVIEWABLE_EFFECT_BOUNDARY", bound["reason_codes"])
            self.assertNotIn("issues:write", bound.get("scoped_write_permissions", []))
            other_path = source.replace(action, action + b"-unreviewed", 1)
            self.assertNotIn("github:app:qillqaq:installation-token", {effect.resource for effect in gate.analyze_workflow_source(other_path.decode("utf-8"), path=WORKFLOW_PATH)["effects"]})

    def test_digest_artifacts_are_attempt_scoped(self) -> None:
        for source, path, names in (
            (self.main, gate.DIGEST_WORKFLOW, {"ci-health-digest"}),
            (self.sweep, gate.ORGANIZATION_SWEEP_WORKFLOW, {"organization-health", "github-license", "hugging-face-license", "public-links"}),
        ):
            for name in names:
                with self.subTest(path=path, name=name):
                    prefix = f"          name: {name}-${{{{ github.run_id }}}}".encode("utf-8")
                    scoped = prefix + b"-${{ github.run_attempt }}"
                    self.assertIn(scoped, source)
                    analysis = gate.analyze_workflow_source(source.decode("utf-8"), path=path)
                    self.assertIn(f"github:actions:artifact:{name}", {effect.resource for effect in analysis["effects"]})
                    unscoped = gate.analyze_workflow_source(source.replace(scoped, prefix, 1).decode("utf-8"), path=path)
                    self.assertNotIn(f"github:actions:artifact:{name}", {effect.resource for effect in unscoped["effects"]})

    def test_python_shell_uses_python_not_literal_shell_regexes(self) -> None:
        source = workflow(extra_step=(
            "      - name: Review source\n        shell: python\n        run: |\n"
            "          from pathlib import Path\n"
            "          forbidden = ('git push', 'curl example.invalid')\n"
            "          assert 'safe' in Path('source').read_text()\n"
        ))
        analysis = gate.analyze_workflow_source(source.decode("utf-8"), path=WORKFLOW_PATH)
        self.assertNotIn("git.push", {effect.sink for effect in analysis["effects"]})
        self.assertNotIn("http.post", {effect.sink for effect in analysis["effects"]})
        real_post = workflow(extra_step=(
            "      - shell: python\n        run: |\n"
            "          import requests\n          requests.post('https://example.invalid/hook')\n"
        ))
        analysis = gate.analyze_workflow_source(real_post.decode("utf-8"), path=WORKFLOW_PATH)
        self.assertIn("http.post", {effect.sink for effect in analysis["effects"]})


class CompatibleSharedEffectTests(unittest.TestCase):
    """Compatibility is a strict exact-source, valid-binding exception."""

    root = CHECKER_PATH.parents[2]

    @classmethod
    def bind_declared(cls, revision="HEAD", *, candidate_tools=False, policy=None):
        if policy is None:
            policy = gate.load_policy_bytes(
                gate.git_blob(cls.root, revision, gate.DEFAULT_POLICY_PATH), as_of=AS_OF
            )
        analyses = {}
        for path, declaration in policy["workflow_declarations"].items():
            source = gate.git_blob(cls.root, revision, path)
            raw = gate.analyze_workflow_source(source.decode(), path=path)
            dependencies = {
                item: blob for item in raw["dependencies"]
                if (blob := gate.git_blob(cls.root, revision, item)) is not None
            }
            # Production always reads immutable Git blobs. Only tests may
            # overlay candidate tool bytes; never treat this as committed HEAD.
            if candidate_tools:
                for item, digest in declaration["trusted_transitives"].items():
                    candidate = (cls.root / item).read_bytes().replace(b"\r\n", b"\n")
                    if gate.sha256_bytes(candidate) != digest:
                        raise AssertionError(f"candidate trusted tool does not match policy: {item}")
                    dependencies[item] = candidate
            analyses[path] = gate.bind_declaration(path, source, raw, declaration, dependencies)
        census = gate.declared_conflict_census(
            cls.root, cls.head, policy, list(analyses.values())
        )
        return policy, census, analyses

    @classmethod
    def setUpClass(cls):
        cls.head = gate.git_output(cls.root, ["rev-parse", "HEAD"]).decode().strip()
        cls.head_policy = gate.load_policy_bytes(
            gate.git_blob(cls.root, "HEAD", gate.DEFAULT_POLICY_PATH), as_of=AS_OF
        )
        cls.policy = gate.load_policy_bytes(
            (cls.root / gate.DEFAULT_POLICY_PATH).read_bytes(), as_of=AS_OF
        )
        _candidate_policy, cls.census, cls.analyses = cls.bind_declared(
            candidate_tools=True, policy=cls.policy
        )

    def by_resource(self, resource):
        return next(item for item in self.census["compatible_shared_effects"] if item["resource"] == resource)

    def claim_analysis(self, resource, workflow=None):
        compatible = self.by_resource(resource)
        claim = next((item for item in compatible["claims"] if item["workflow"] == workflow), compatible["claims"][0])
        analysis = self.analyses[claim["workflow"]]
        effect = next(
            item for item in analysis["effects"]
            if item.get("resource") == resource and item.get("path") == claim["path"]
            and item.get("line") == claim["line"] and item.get("job") == claim["job"]
            and item.get("step_index") == claim["step_index"]
        )
        copied = copy.deepcopy(analysis)
        copied_effect = next(
            item for item in copied["effects"]
            if item.get("resource") == resource and item.get("path") == claim["path"]
            and item.get("line") == claim["line"] and item.get("job") == claim["job"]
            and item.get("step_index") == claim["step_index"]
        )
        return copied, copied_effect

    def focus(self, analysis, resource, effect=None):
        """Isolate one real resource while retaining both analyzer views."""
        effects = [effect] if effect is not None else [
            item for item in analysis["effects"] if item.get("resource") == resource
        ]
        analysis["effects"] = effects
        analysis["census_effects"] = copy.deepcopy(effects)
        return analysis

    def pair(self, resource, sink=None):
        analyses = []
        for claim in self.by_resource(resource)["claims"][:2]:
            analysis, effect = self.claim_analysis(resource, claim["workflow"])
            analyses.append(self.focus(analysis, resource, effect))
            if sink is not None:
                analyses[-1]["census_effects"][0]["sink"] = sink
        return analyses

    def test_real_sources_bind_all_compatible_occurrences(self):
        self.assertEqual(self.census["workflow_count"], 73)
        self.assertEqual(self.census["selected_verdict_counts"], {"ALLOW": 73})
        token = self.by_resource("github:app:qillqaq:installation-token")
        telemetry = self.by_resource("stepsecurity:monitor:szl-holdings/.github")
        self.assertEqual(len(token["claims"]), 3)
        self.assertEqual(len(telemetry["claims"]), 47)
        for record in (token, telemetry):
            self.assertEqual(len(record["claims"]), len({
                (claim["workflow"], claim["job"], claim["step_index"], claim["line"])
                for claim in record["claims"]
            }))
            for claim in record["claims"]:
                self.assertRegex(claim["source_sha256"], r"^sha256:[0-9a-f]{64}$")
                self.assertRegex(claim["canonical_inputs_sha256"], r"^sha256:[0-9a-f]{64}$")
                self.assertRegex(claim["action_commit"], r"^[0-9a-f]{40}$")
                self.assertEqual(claim["path"], claim["workflow"])
                self.assertGreaterEqual(claim["line"], 1)
                self.assertGreaterEqual(claim["step_index"], 0)
                analysis, effect = self.claim_analysis(record["resource"], claim["workflow"])
                self.assertEqual(analysis["verdict"], "ALLOW")
                self.assertIn(effect, analysis["effects"])
        self.assertEqual(token["semantics"], "independent_issuance_with_own_token_post_revocation_attempt")
        self.assertEqual(telemetry["semantics"], "independent_job_observation_event_attempts")
        self.assertIn("persistence", telemetry["limit"])
        self.assertIn("revocation", token["limit"])
        for analysis in self.analyses.values():
            serialized = json.dumps(gate.public_analysis(analysis))
            self.assertNotIn('"_source"', serialized)
            self.assertNotIn('"_source_sha256"', serialized)
        receipt = gate.analyze_repository(
            self.root, base_revision=self.head, head_revision=self.head,
            policy_path=gate.DEFAULT_POLICY_PATH, as_of=AS_OF,
        )
        serialized = json.dumps(receipt)
        self.assertNotIn('"_source"', serialized)
        self.assertNotIn('"_source_sha256"', serialized)

    def test_committed_head_and_candidate_tool_authority_are_distinct(self):
        self.assertEqual(self.census["selected_verdict_counts"], {"ALLOW": 73})
        for analysis in self.analyses.values():
            self.assertEqual(analysis["verdict"], "ALLOW", (analysis["workflow"], analysis["reason_codes"]))
        # Production uses exact committed bytes, never the test-only overlay.
        for path, declaration in self.policy["workflow_declarations"].items():
            source = gate.git_blob(self.root, "HEAD", path)
            raw = gate.analyze_workflow_source(source.decode(), path=path)
            dependencies = {
                item: blob for item in raw["dependencies"]
                if (blob := gate.git_blob(self.root, "HEAD", item)) is not None
            }
            bound = gate.bind_declaration(path, source, raw, declaration, dependencies)
            mismatches = [
                (dependency, expected)
                for dependency, expected in declaration["trusted_transitives"].items()
                if gate.sha256_bytes(gate.git_blob(self.root, "HEAD", dependency)) != expected
            ]
            if mismatches:
                # Before the first candidate commit, only its two self-binding
                # workflows can be stale. Afterward, this entire branch is green
                # from immutable committed bytes with no test overlay.
                self.assertEqual(mismatches, [
                    (dependency, declaration["trusted_transitives"][dependency])
                    for dependency in (CHECKER_REPO_PATH, ".github/scripts/test_control_plane_effect_gate.py")
                ])
                self.assertEqual(bound["verdict"], "DENY")
                self.assertEqual(bound["reason_codes"], ["TRUSTED_TRANSITIVE_DIGEST_MISMATCH"])
            else:
                self.assertEqual(bound["verdict"], "ALLOW", (path, bound["reason_codes"]))
        for path, declaration in self.policy["workflow_declarations"].items():
            for dependency, expected in declaration["trusted_transitives"].items():
                self.assertEqual(gate.sha256_bytes(gate.git_blob(self.root, "HEAD", path)), declaration["source_sha256"])
                observed = gate.sha256_bytes((self.root / dependency).read_bytes())
                if expected == observed:
                    self.assertEqual(gate.sha256_bytes(gate.git_blob(self.root, "HEAD", dependency)), expected)

    def test_complete_census_retains_unresolved_and_hf_conflicts(self):
        self.assertEqual(self.census["scope"], "all_policy_declared_workflows")
        self.assertEqual(self.census["head_revision"], self.head)
        self.assertEqual(self.census["head_revision"], gate.resolve_commit(self.root, self.head))
        self.assertRegex(self.head, r"^[0-9a-f]{40}$")
        self.assertEqual(len(self.census["conflicts"]), 5)
        self.assertEqual({item["resource"] for item in self.census["conflicts"]}, {
            "http:configured-notification:unresolved", "http:slack:webhook",
            "huggingface:space:SZLHOLDINGS/README",
            "huggingface:space:SZLHOLDINGS/a11oy",
            "huggingface:space:SZLHOLDINGS/nexus",
        })

    def test_missing_or_tampered_provenance_cannot_be_compatible(self):
        for resource in gate.COMPATIBLE_SHARED_EFFECTS:
            for field in (
                "path", "line", "job", "step_index",
                "action_commit", "canonical_inputs_sha256", "resource",
            ):
                with self.subTest(resource=resource, field=field):
                    analyses = self.pair(resource)
                    effect = next(item for item in analyses[0]["census_effects"] if item.get("resource") == resource)
                    effect.pop(field, None)
                    found, compatible = gate.effect_conflicts(analyses)
                    self.assertEqual(len(found), 1)
                    self.assertEqual(compatible, [])
            for field, value in (
                ("line", True), ("step_index", -1), ("job", "other"),
                ("action_commit", "0" * 40),
                ("canonical_inputs_sha256", "sha256:" + "0" * 64),
            ):
                with self.subTest(resource=resource, field=field, value=value):
                    analyses = self.pair(resource)
                    next(item for item in analyses[0]["census_effects"] if item.get("resource") == resource)[field] = value
                    self.assertEqual(len(gate.conflicts(analyses)), 1)
                    self.assertEqual(gate.effect_conflicts(analyses)[1], [])
            analyses = self.pair(resource)
            analyses[0]["source_sha256"] = "sha256:" + "0" * 64
            # Source tampering necessarily makes a previously valid binding
            # DENY; dependency self-digests alone are not the binding verdict.
            analyses[0]["verdict"] = "DENY"
            analyses[0]["reason_codes"] = ["WORKFLOW_DIGEST_MISMATCH"]
            for dependency in analyses[0].get("dependencies", []):
                if dependency["path"] == analyses[0]["workflow"]:
                    dependency["sha256"] = "sha256:" + "0" * 64
            self.assertEqual(len(gate.conflicts(analyses)), 1)

    def test_step_id_requirements_match_token_locality_and_telemetry_identity(self):
        token = "github:app:qillqaq:installation-token"
        analyses = self.pair(token)
        analyses[0]["census_effects"][0]["step_id"] = ""
        self.assertEqual(len(gate.conflicts(analyses)), 1)
        for resource in (token, "stepsecurity:monitor:szl-holdings/.github"):
            analyses = self.pair(resource)
            analyses[0]["census_effects"][0]["step_id"] = "different-step"
            self.assertEqual(len(gate.conflicts(analyses)), 1)
            self.assertEqual(gate.effect_conflicts(analyses)[1], [])

    def test_denied_or_invalid_binding_cannot_suppress_conflict(self):
        for resource in gate.COMPATIBLE_SHARED_EFFECTS:
            for code in ("WORKFLOW_DIGEST_MISMATCH", "UNDECLARED_EFFECT", "MUTATION_BUDGET_EXCEEDED", "UNKNOWN_EFFECT"):
                with self.subTest(resource=resource, code=code):
                    analyses = self.pair(resource)
                    analyses[0]["verdict"] = "DENY"
                    analyses[0]["reason_codes"] = [code]
                    found, compatible = gate.effect_conflicts(analyses)
                    self.assertEqual(len(found), 1)
                    self.assertEqual(compatible, [])

    def test_wrong_sink_access_mixed_claim_or_third_writer_conflicts(self):
        for resource, contract in gate.COMPATIBLE_SHARED_EFFECTS.items():
            with self.subTest(resource=resource):
                self.assertEqual(len(gate.conflicts(self.pair(resource, sink="other.mutation"))), 1)
                analyses = self.pair(resource)
                effect = next(item for item in analyses[0]["census_effects"] if item.get("resource") == resource)
                effect["access"] = "read"
                self.assertEqual(len(gate.conflicts(analyses)), 1)
                third, third_effect = self.claim_analysis(resource, self.by_resource(resource)["claims"][-1]["workflow"])
                third = self.focus(third, resource, third_effect)
                self.assertEqual(gate.conflicts(self.pair(resource) + [third]), [])
                other, effect = self.claim_analysis(resource, self.by_resource(resource)["claims"][-1]["workflow"])
                other = self.focus(other, resource, effect)
                other["census_effects"][0]["sink"] = "github.app.installation_token.revoke"
                analyses = self.pair(resource) + [other]
                self.assertEqual(len(gate.conflicts(analyses)), 1)
                self.assertEqual(gate.effect_conflicts(analyses)[1], [])
                self.assertIsNone(gate.compatible_shared_effect(resource, []))

    def test_fanout_and_duplicate_claims_remain_conservative(self):
        resource = "stepsecurity:monitor:szl-holdings/.github"
        analyses = self.pair(resource)
        effect = next(item for item in analyses[1]["census_effects"] if item.get("resource") == resource)
        analyses[1]["census_effects"].append(copy.deepcopy(effect))
        found, compatible = gate.effect_conflicts(analyses)
        self.assertEqual(found, [])
        self.assertEqual(len(compatible[0]["claims"]), 3)
        analyses = self.pair(resource)
        effect = next(item for item in analyses[1]["census_effects"] if item.get("resource") == resource)
        effect["possible_resources"] = [resource]
        effect.pop("resource")
        self.assertEqual(len(gate.conflicts(analyses)), 1)
        with self.assertRaises(gate.GateError):
            gate.effect_conflicts([analyses[0], analyses[0]])

    def test_token_output_forms_and_cross_job_exports_fail_closed(self):
        for path in (gate.DIGEST_WORKFLOW, gate.ORGANIZATION_SWEEP_WORKFLOW, gate.FORGE9_ATTESTOR):
            source = gate.git_blob(self.root, "HEAD", path)
            raw = gate.analyze_workflow_source(source.decode(), path=path)
            self.assertIsNotNone(gate.app_token_job_locality(source, raw))
            for expression in (
                "steps['app-token'].outputs.token",
                'steps.app-token.outputs["token"]',
            ):
                changed = source.replace(b"${{ steps.app-token.outputs.token }}", ("${{ " + expression + " }}").encode(), 1)
                changed_raw = gate.analyze_workflow_source(changed.decode(), path=path)
                self.assertIsNotNone(gate.app_token_job_locality(changed, changed_raw))
            for expression in (
                "toJSON(steps.app-token.outputs)", "toJSON(steps)",
                "steps.app-token.outputs[format('to{0}', 'ken')]",
                "steps.app-token.outputs.token == steps.app-token.outputs.token",
                "steps.app-token.outputs.token && true",
            ):
                changed = source.replace(b"${{ steps.app-token.outputs.token }}", ("${{ " + expression + " }}").encode(), 1)
                changed_raw = gate.analyze_workflow_source(changed.decode(), path=path)
                self.assertIsNone(gate.app_token_job_locality(changed, changed_raw))
        source = gate.git_blob(self.root, "HEAD", gate.ORGANIZATION_SWEEP_WORKFLOW)
        issuing_job = next(
            claim["job"]
            for claim in self.by_resource("github:app:qillqaq:installation-token")["claims"]
            if claim["workflow"] == gate.ORGANIZATION_SWEEP_WORKFLOW
        )
        document, lines = gate.parse_workflow_yaml(source.decode())
        job_start = lines[("jobs", issuing_job)] - 1
        next_job = min(
            line - 1 for name, line in lines.items()
            if len(name) == 2 and name[0] == "jobs" and name[1] != issuing_job
            and line - 1 > job_start
        )
        job = source.splitlines(keepends=True)[job_start:next_job]
        old = b"    runs-on: ubuntu-latest\n"
        self.assertEqual(b"".join(job).count(old), 1)
        new_job = b"".join(job).replace(
            old,
            b"    outputs:\n      exported: ${{ steps.app-token.outputs.token }}\n" + old,
            1,
        )
        chunks = source.splitlines(keepends=True)
        changed = b"".join(chunks[:job_start]) + new_job + b"".join(chunks[next_job:])
        self.assertNotEqual(changed, source)
        raw = gate.analyze_workflow_source(changed.decode(), path=gate.ORGANIZATION_SWEEP_WORKFLOW)
        self.assertIsNone(gate.app_token_job_locality(changed, raw))

    def test_computed_or_aggregate_step_access_cannot_export_app_token(self):
        source = gate.git_blob(self.root, "HEAD", gate.ORGANIZATION_SWEEP_WORKFLOW)
        marker = b"  contract:\n"
        self.assertIn(marker, source)
        for name, expression in (
            ("computed-step-id", "steps[format('{0}{1}', 'app-', 'token')].outputs.token"),
            ("case-variant-export", "STEPS.APP-TOKEN.OUTPUTS.TOKEN"),
            ("case-variant-bracket-export", "STEPS['APP-TOKEN'].OUTPUTS.TOKEN"),
            ("bracketed-output-export", "steps['app-token']['outputs']['token']"),
            ("mixed-bracket-output-export", "steps.app-token['outputs'].token"),
            ("quoted-expression-terminator", "format('}} {0}', steps.app-token.outputs.token)"),
            ("parenthesized-step", "(steps.app-token).outputs.token"),
            ("parenthesized-steps", "(steps)['app-token'].outputs.token"),
            ("filtered-steps", "join(steps.*.outputs.token, ',')"),
            ("issuer-wildcard", "toJSON(steps.app-token.*)"),
            ("outputs-wildcard", "join(steps.app-token.outputs.*, ',')"),
            ("aggregate-step", "toJSON(steps.app-token)"),
            ("bare-outputs", "steps.app-token.outputs"),
            ("aggregate-all-steps", "toJSON(steps)"),
            ("computed-selector", "steps[format('{0}', 'digest')].outputs.exit_code"),
            ("unrelated-output", "steps.app-token.outputs.other.token"),
        ):
            with self.subTest(name=name):
                injected = (
                    "  injected:\n"
                    "    outputs:\n"
                    f"      exported: ${{{{ {expression} }}}}\n"
                    "    runs-on: ubuntu-latest\n"
                    "    steps:\n      - run: echo harmless\n"
                ).encode()
                changed = source.replace(marker, injected + marker, 1)
                raw = gate.analyze_workflow_source(changed.decode(), path=gate.ORGANIZATION_SWEEP_WORKFLOW)
                self.assertIsNone(gate.app_token_job_locality(changed, raw), name)
        # Exercise compatibility with real valid ALLOW analyses, not an
        # unrelated binding denial. Missing locality evidence must retain the
        # shared-token conflict even when the ordinary issuer reference exists.
        resource = "github:app:qillqaq:installation-token"
        analyses = self.pair(resource)
        self.assertTrue(all(item["verdict"] == "ALLOW" for item in analyses))
        analyses[0].pop("app_token_job_local", None)
        found, compatible = gate.effect_conflicts(analyses)
        self.assertEqual(len(found), 1)
        self.assertFalse(any(item["resource"] == resource for item in compatible))

    def test_implicit_if_expressions_cannot_export_app_token(self):
        for path in (gate.DIGEST_WORKFLOW, gate.ORGANIZATION_SWEEP_WORKFLOW):
            source = gate.git_blob(self.root, "HEAD", path)
            marker = b"        if: always()\n"
            self.assertIn(marker, source, path)
            raw = gate.analyze_workflow_source(source.decode(), path=path)
            self.assertIsNotNone(gate.app_token_job_locality(source, raw), path)
            for name, expression in (
                ("aggregate-step", "toJSON(steps.app-token)"),
                ("aggregate-all", "toJSON(steps)"),
                ("bare-outputs", "steps.app-token.outputs"),
                ("computed-token", "steps.app-token.outputs[format('to{0}', 'ken')]"),
                ("mixed-token", "steps.app-token.outputs.token && steps.app-token.outcome == 'success'"),
                ("token-suffix", "steps.app-token.outputs.token != ''"),
                ("mixed-delimited-aggregate", "${{ true }} && toJSON(steps.app-token)"),
                ("delimited-local-token", "${{ steps.app-token.outputs.token }}"),
            ):
                with self.subTest(path=path, name=name):
                    changed = source.replace(
                        marker, f"        if: {expression}\n".encode(), 1,
                    )
                    changed_raw = gate.analyze_workflow_source(changed.decode(), path=path)
                    self.assertIsNone(gate.app_token_job_locality(changed, changed_raw))
            for name, expression in (
                ("local-token", "steps.app-token.outputs.token"),
                ("local-token-brackets", "steps['app-token'].outputs['token']"),
                ("other-step-output", "steps.health.outputs.exit_code == '0'"),
            ):
                with self.subTest(path=path, name=name, admitted=True):
                    changed = source.replace(
                        marker, f"        if: {expression}\n".encode(), 1,
                    )
                    changed_raw = gate.analyze_workflow_source(changed.decode(), path=path)
                    self.assertIsNotNone(gate.app_token_job_locality(changed, changed_raw))

            foreign_job = (
                b"  foreign:\n"
                b"    if: steps.app-token.outputs.token\n"
                b"    runs-on: ubuntu-latest\n"
                b"    steps:\n      - run: echo harmless\n"
            )
            changed = source.replace(b"jobs:\n", b"jobs:\n" + foreign_job, 1)
            changed_raw = gate.analyze_workflow_source(changed.decode(), path=path)
            self.assertIsNone(gate.app_token_job_locality(changed, changed_raw))

        # An invalid locality proof must retain the conflict even in otherwise
        # valid ALLOW analyses, rather than suppressing shared-token admission.
        analyses = self.pair("github:app:qillqaq:installation-token")
        self.assertTrue(all(item["verdict"] == "ALLOW" for item in analyses))
        analyses[0]["app_token_job_local"] = None
        found, compatible = gate.effect_conflicts(analyses)
        self.assertEqual(len(found), 1)
        self.assertEqual(compatible, [])

    def test_same_line_occurrences_keep_distinct_pins_and_jobs(self):
        source = (
            b'"on": [pull_request]\npermissions: {contents: read}\njobs:\n'
            b'  one: {runs-on: ubuntu-latest, steps: [{uses: step-security/harden-runner@a0aec960f8e7f7f2a0335a089fb53d28a4bedeab, with: {egress-policy: audit}}, {uses: step-security/harden-runner@ccd8616d44fd3846e67624a50d5aad6d37bf2d25, with: {egress-policy: audit}}]}\n'
        )
        raw = gate.analyze_workflow_source(source.decode(), path=WORKFLOW_PATH)
        effects = [item for item in raw["effects"] if item.sink == "runner.guard.telemetry"]
        self.assertEqual(len(effects), 2)
        self.assertEqual({item.step_index for item in effects}, {0, 1})
        self.assertEqual(len({item.action_commit for item in effects}), 2)
        self.assertEqual(len({item.canonical_inputs_sha256 for item in effects}), 2)

    def test_explicit_revocation_is_not_issuance_or_arbitrary_app_deletion(self):
        for target in ("/installation/token", "repos/$GITHUB_REPOSITORY/installation/token"):
            effects, _unknowns = gate.shell_effects(f"gh api -X DELETE {target}", path=WORKFLOW_PATH)
            self.assertEqual([effect.sink for effect in effects], ["github.app.installation_token.revoke"])
            self.assertNotEqual(effects[0].sink, "github.app.installation_token.issue")
        for target in ("/repos/other/app", "/applications/other"):
            effects, _unknowns = gate.shell_effects(f"gh api -X DELETE {target}", path=WORKFLOW_PATH)
            self.assertEqual([effect.sink for effect in effects], ["github.api.delete"])

    def test_empty_malformed_deleted_and_unselected_writers_fail_closed(self):
        resource = "stepsecurity:monitor:szl-holdings/.github"
        source = workflow(extra_step=(
            "      - id: monitor\n        uses: step-security/harden-runner@"
            "a0aec960f8e7f7f2a0335a089fb53d28a4bedeab\n"
            "        with:\n          egress-policy: audit\n"
        ))
        declaration = reviewed_policy_for(source)["workflow_declarations"][WORKFLOW_PATH]
        declaration["resources"].append({"key": resource, "access": "external-write"})
        declaration["effects"].append({
            "sink": "runner.guard.telemetry", "resource": resource,
            "access": "external-write", "max_calls": 1,
        })
        declaration["max_external_writes"] = 1
        for name, changed in (("empty", b""), ("malformed", b"jobs: [")):
            with self.subTest(name=name):
                raw = gate.analyze_workflow_source(changed.decode(), path=WORKFLOW_PATH)
                bound = gate.bind_declaration(WORKFLOW_PATH, changed, raw, declaration, {})
                self.assertEqual(bound["verdict"], "DENY")
                self.assertFalse(any(item.get("action_commit") for item in bound["census_effects"]))
        with TemporaryRepository() as fixture:
            paths = [".github/workflows/one.yml", ".github/workflows/two.yml", ".github/workflows/three.yml"]
            policy = reviewed_policy_for(source)
            declaration = policy["workflow_declarations"].pop(WORKFLOW_PATH)
            declaration["source_sha256"] = gate.sha256_bytes(source)
            declaration["reviewed_unknowns"]["files"] = {paths[0]: gate.sha256_bytes(source)}
            policy["workflow_declarations"][paths[0]] = declaration
            declaration["resources"].append({"key": resource, "access": "external-write"})
            declaration["effects"].extend([{
                "sink": "runner.guard.telemetry", "resource": resource,
                "access": "external-write", "max_calls": 1,
            }, {
                "sink": "runner.guard.configure", "resource": "runner:guard:egress",
                "access": "local-write", "max_calls": 1,
            }])
            declaration["max_external_writes"] = 1
            parsed = gate.analyze_workflow_source(source.decode(), path=paths[0])
            declaration["reviewed_unknowns"]["unknowns"] = sorted({
                f"{item.code}@{item.path}:{item.line}" for item in parsed["unknowns"]
            })
            for path in paths[1:]:
                other = copy.deepcopy(declaration)
                other["reviewed_unknowns"]["files"] = {path: gate.sha256_bytes(source)}
                other["reviewed_unknowns"]["unknowns"] = sorted({
                    f"{item.code}@{item.path}:{item.line}"
                    for item in gate.analyze_workflow_source(source.decode(), path=path)["unknowns"]
                })
                policy["workflow_declarations"][path] = other
            for path in paths:
                fixture.write(path, source)
            fixture.write(POLICY_PATH, policy_bytes(policy))
            head = fixture.commit("three compatible writers")
            raw = gate.analyze_workflow_source(source.decode(), path=paths[0])
            selected = gate.bind_declaration(paths[0], source, raw, policy["workflow_declarations"][paths[0]], {})
            census = gate.declared_conflict_census(fixture.root, head, policy, [selected])
            self.assertEqual(census["workflow_count"], 3)
            self.assertEqual(census["selected_verdict_counts"], {"ALLOW": 3})
            self.assertEqual(census["conflicts"], [])
            self.assertEqual(len(census["compatible_shared_effects"][0]["claims"]), 3)
            fixture.root.joinpath(*paths[2].split("/")).unlink()
            head = fixture.commit("delete declared writer")
            with self.assertRaises(gate.GateError) as raised:
                gate.declared_conflict_census(fixture.root, head, policy, [selected])
            self.assertEqual(raised.exception.code, "CONFLICT_CENSUS_INCOMPLETE")
        self.assertEqual(self.census["workflow_count"], len(self.policy["workflow_declarations"]))
        self.assertEqual(set(self.census["workflow_sha256"]), set(self.policy["workflow_declarations"]))

    def test_policy_remains_deny_by_default_and_sources_are_exact(self):
        self.assertEqual(self.policy["default_decision"], "deny")
        for path, declaration in self.policy["workflow_declarations"].items():
            self.assertEqual(
                gate.sha256_bytes(gate.git_blob(self.root, "HEAD", path)),
                declaration["source_sha256"],
            )
        for pin, digests in gate.COMPATIBLE_SHARED_EFFECTS["stepsecurity:monitor:szl-holdings/.github"]["canonical_inputs_sha256"].items():
            self.assertIn(pin, gate.COMPATIBLE_SHARED_EFFECTS["stepsecurity:monitor:szl-holdings/.github"]["action_commits"])
            self.assertTrue(digests)

if __name__ == "__main__":
    unittest.main(verbosity=2)
