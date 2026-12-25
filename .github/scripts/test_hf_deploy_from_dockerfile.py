#!/usr/bin/env python3
"""Self-test for the reusable HF deployer's Dockerfile-COPY derivation.

The deployer REPLACES a hand-maintained file allowlist with a derivation from the
caller Dockerfile's own COPY sources, so the derivation IS the correctness
contract. These locks pin the parts that have already burned us:

  * `COPY --from=<stage>` must NOT contribute deploy files (build-stage
    artifacts are not repo source-of-truth files);
  * a bare `COPY . <dest>` whole-context copy must FAIL CLOSED;
  * a dotdir source like `.compliance/x` must survive parsing -- an earlier
    `lstrip("./")` collapsed it to `compliance/x` and dropped 5 killinchu files;
  * directory / glob / explicit-file COPY sources must each expand to the right
    concrete tracked file set, and a missing source must be reported, not pushed.

Runs with NO network (derivation + expansion are pure stdlib).
"""
from __future__ import annotations

import importlib.util
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_MODULE_PATH = os.path.join(_HERE, "hf_deploy_from_dockerfile.py")

_spec = importlib.util.spec_from_file_location("hf_deploy_from_dockerfile", _MODULE_PATH)
assert _spec and _spec.loader
dep = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dep)


class TestParseCopySources(unittest.TestCase):
    def test_basic_per_file_copy(self):
        df = "FROM python:3.12\nCOPY serve.py /app/serve.py\nCOPY src /app/src\n"
        self.assertEqual(dep.parse_copy_sources(df), ["serve.py", "src"])

    def test_skips_from_stage_copy(self):
        df = (
            "FROM node AS build\n"
            "RUN echo hi\n"
            "FROM python:3.12\n"
            "COPY --from=build /out/bundle.js /app/static/bundle.js\n"
            "COPY serve.py /app/serve.py\n"
        )
        # The --from artifact must NOT appear; only the real repo source does.
        self.assertEqual(dep.parse_copy_sources(df), ["serve.py"])

    def test_rejects_bare_whole_context(self):
        df = "FROM python:3.12\nCOPY . /app\nCOPY serve.py /app/serve.py\n"
        with self.assertRaisesRegex(dep.DeployContractError, "explicit curated"):
            dep.parse_copy_sources(df)

    def test_rejects_dot_slash_whole_context(self):
        df = "FROM python:3.12\nCOPY ./ /app\n"
        with self.assertRaises(dep.DeployContractError):
            dep.parse_copy_sources(df)

    def test_rejects_json_form_whole_context(self):
        df = 'FROM python:3.12\nCOPY [".", "/app"]\n'
        with self.assertRaises(dep.DeployContractError):
            dep.parse_copy_sources(df)

    def test_rejects_malformed_json_form(self):
        df = 'FROM python:3.12\nCOPY ["serve.py", "/app/"\n'
        with self.assertRaisesRegex(dep.DeployContractError, "malformed JSON"):
            dep.parse_copy_sources(df)

    def test_dotdir_source_preserved(self):
        # The killinchu trap: leading-dot dir must NOT be stripped to a non-dot dir.
        df = "FROM python:3.12\nCOPY .compliance/policy.json /app/.compliance/policy.json\n"
        self.assertEqual(dep.parse_copy_sources(df), [".compliance/policy.json"])

    def test_leading_dot_slash_stripped_but_dotdir_kept(self):
        df = (
            "FROM python:3.12\n"
            "COPY ./serve.py /app/serve.py\n"
            "COPY .well-known/x /app/.well-known/x\n"
        )
        self.assertEqual(
            dep.parse_copy_sources(df), ["serve.py", ".well-known/x"]
        )

    def test_line_continuation_and_multi_source(self):
        df = "FROM python:3.12\nCOPY a.py b.py \\\n     c.py /app/\n"
        self.assertEqual(dep.parse_copy_sources(df), ["a.py", "b.py", "c.py"])

    def test_json_array_form(self):
        df = 'FROM python:3.12\nCOPY ["serve.py", "src", "/app/"]\n'
        self.assertEqual(dep.parse_copy_sources(df), ["serve.py", "src"])

    def test_chown_flag_dropped_source_kept(self):
        df = "FROM python:3.12\nCOPY --chown=1000:1000 serve.py /app/serve.py\n"
        self.assertEqual(dep.parse_copy_sources(df), ["serve.py"])

    def test_dedup_preserves_order(self):
        df = (
            "FROM python:3.12\n"
            "COPY serve.py /app/serve.py\n"
            "COPY src /app/src\n"
            "COPY serve.py /app/serve.py\n"
        )
        self.assertEqual(dep.parse_copy_sources(df), ["serve.py", "src"])

    def test_comments_ignored(self):
        df = "FROM python:3.12\n# COPY ghost.py /app/ghost.py\nCOPY serve.py /app/\n"
        self.assertEqual(dep.parse_copy_sources(df), ["serve.py"])


class TestExpandSources(unittest.TestCase):
    def setUp(self):
        self.tree = {
            "serve.py": "h1",
            "src/a.py": "h2",
            "src/sub/b.py": "h3",
            "static/app.css": "h4",
            "static/img/logo.png": "h5",
            "knowledge.json": "h6",
        }

    def test_explicit_file(self):
        targets, unresolved = dep.expand_sources(["serve.py"], self.tree)
        self.assertEqual(targets, {"serve.py": "serve.py"})
        self.assertEqual(unresolved, [])

    def test_directory_expands_recursively(self):
        targets, unresolved = dep.expand_sources(["src"], self.tree)
        self.assertEqual(
            set(targets), {"src/a.py", "src/sub/b.py"}
        )
        self.assertEqual(unresolved, [])
        # copy_source recorded for prune scoping
        self.assertEqual(targets["src/a.py"], "src")

    def test_trailing_slash_directory(self):
        targets, _ = dep.expand_sources(["static/"], self.tree)
        self.assertEqual(
            set(targets), {"static/app.css", "static/img/logo.png"}
        )

    def test_glob_source(self):
        # NOTE: glob expansion uses fnmatch, whose `*` is NOT `/`-aware (unlike
        # Docker's Go filepath.Match), so `src/*.py` also matches nested files.
        # This is intentionally over-inclusive (still a strict subset of tracked
        # repo files); the real Dockerfiles use dir/file COPY, not globs.
        targets, unresolved = dep.expand_sources(["src/*.py"], self.tree)
        self.assertEqual(set(targets), {"src/a.py", "src/sub/b.py"})
        self.assertEqual(unresolved, [])

    def test_top_level_glob(self):
        targets, unresolved = dep.expand_sources(["*.json"], self.tree)
        self.assertEqual(set(targets), {"knowledge.json"})
        self.assertEqual(unresolved, [])

    def test_unresolved_source_reported_not_pushed(self):
        targets, unresolved = dep.expand_sources(["missing/thing.py"], self.tree)
        self.assertEqual(targets, {})
        self.assertEqual(unresolved, ["missing/thing.py"])


class TestDeriveReadmePolicy(unittest.TestCase):
    def _derive(
        self, dockerfile, files, *, include_readme, readme_path="README.md",
        dockerfile_path="Dockerfile", smoke_paths=None,
        source_revision_file="", source_sha="", manifest_out_rel="",
    ):
        with tempfile.TemporaryDirectory() as repo_root:
            for rel, content in {dockerfile_path: dockerfile, **files}.items():
                path = os.path.join(repo_root, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(content.encode("utf-8"))
            args = types.SimpleNamespace(
                repo_root=repo_root,
                dockerfile_path=dockerfile_path,
                include_readme=include_readme,
                readme_path=readme_path,
                github_repo="szl-holdings/example",
                hf_repo="SZLHOLDINGS/example",
                ref="main",
                smoke_paths=smoke_paths,
                source_revision_file=source_revision_file,
                source_sha=source_sha,
                manifest_out=(
                    os.path.join(repo_root, *manifest_out_rel.split("/"))
                    if manifest_out_rel
                    else ""
                ),
            )
            return dep.derive(args)

    def test_include_readme_false_filters_explicit_copy(self):
        manifest, files = self._derive(
            "FROM scratch\n"
            "COPY README.md /app/README.md\n"
            "COPY serve.py /app/serve.py\n",
            {"README.md": "# GitHub-only README\n", "serve.py": "pass\n"},
            include_readme=False,
            readme_path="./README.md",
        )

        self.assertEqual(
            set(files),
            {"Dockerfile", "Dockerfile.dockerignore", "serve.py"},
        )
        self.assertEqual(manifest["files_resolved"], 1)
        self.assertIsNone(manifest["readme"])
        self.assertEqual(files["Dockerfile"]["source_path"], "Dockerfile")

    def test_include_readme_rejects_reserved_hf_root_targets(self):
        for readme_path in ("Dockerfile", "./Dockerfile", "Dockerfile.dockerignore"):
            with self.subTest(readme_path=readme_path), self.assertRaisesRegex(
                dep.DeployContractError,
                "reserved Hugging Face root target",
            ):
                self._derive(
                    "FROM scratch\nCOPY serve.py /app/serve.py\n",
                    {"README.md": "# Card\n", "serve.py": "pass\n"},
                    include_readme=True,
                    readme_path=readme_path,
                )

    def test_include_readme_false_allows_reserved_path_without_publishing_it(self):
        manifest, files = self._derive(
            "FROM scratch\nCOPY serve.py /app/serve.py\n",
            {"serve.py": "pass\n"},
            include_readme=False,
            readme_path="Dockerfile",
        )

        self.assertIsNone(manifest["readme"])
        self.assertEqual(files["Dockerfile"]["copy_source"], "(dockerfile)")

    def test_include_readme_false_keeps_unrelated_nested_readme(self):
        manifest, files = self._derive(
            "FROM scratch\n"
            "COPY README.md /app/README.md\n"
            "COPY docs /app/docs\n",
            {
                "README.md": "# Space-card-owned README\n",
                "docs/README.md": "# App documentation\n",
            },
            include_readme=False,
        )

        self.assertEqual(
            set(files),
            {"Dockerfile", "Dockerfile.dockerignore", "docs/README.md"},
        )
        self.assertEqual(manifest["files_resolved"], 1)

    def test_include_readme_true_merges_derived_entry_as_readme(self):
        readme = "---\nsdk: docker\napp_port: 7860\n---\n# Space card\n"
        manifest, files = self._derive(
            "FROM scratch\nCOPY README.md /app/README.md\n",
            {"README.md": readme},
            include_readme=True,
        )

        self.assertEqual(
            set(files),
            {"Dockerfile", "Dockerfile.dockerignore", "README.md"},
        )
        self.assertEqual(files["README.md"]["copy_source"], "(readme)")
        self.assertEqual(files["README.md"]["sha256"], dep.sha256(readme.encode()))
        self.assertEqual(manifest["readme"], "README.md")

    def test_nested_yarqa_dockerfile_maps_to_hf_root_and_hashes_source(self):
        dockerfile = "FROM scratch\nCOPY space/app.py /app/app.py\n"
        manifest, files = self._derive(
            dockerfile,
            {"space/app.py": "print('yarqa')\n"},
            include_readme=False,
            dockerfile_path="space/Dockerfile",
        )

        self.assertEqual(manifest["dockerfile"], "space/Dockerfile")
        self.assertEqual(manifest["schema"], 2)
        self.assertEqual(manifest["dockerfile_target"], "Dockerfile")
        self.assertEqual(files["Dockerfile"]["source_path"], "space/Dockerfile")
        self.assertEqual(files["Dockerfile"]["copy_source"], "(dockerfile)")
        self.assertEqual(
            files["Dockerfile"]["sha256"], dep.sha256(dockerfile.encode())
        )

    def test_effective_dockerignore_is_always_published_with_dockerfile(self):
        manifest, files = self._derive(
            "FROM scratch\nCOPY serve.py /app/serve.py\n",
            {"serve.py": "pass\n", ".dockerignore": "*.log\n"},
            include_readme=False,
        )

        self.assertEqual(
            files["Dockerfile.dockerignore"]["source_path"], ".dockerignore"
        )
        self.assertEqual(
            files["Dockerfile.dockerignore"]["sha256"],
            dep.sha256(b"*.log\n"),
        )
        self.assertEqual(
            manifest["files_deployed"], manifest["files_resolved"] + 2
        )

    def test_dockerfile_specific_ignore_is_always_published_at_hf_root(self):
        dockerfile = "FROM scratch\nCOPY space/app.py /app/app.py\n"
        _manifest, files = self._derive(
            dockerfile,
            {
                "space/app.py": "pass\n",
                "space/Dockerfile.dockerignore": "*.tmp\n",
            },
            include_readme=False,
            dockerfile_path="space/Dockerfile",
        )

        control = files["Dockerfile.dockerignore"]
        self.assertEqual(control["source_path"], "space/Dockerfile.dockerignore")
        self.assertEqual(control["sha256"], dep.sha256(b"*.tmp\n"))

    def test_missing_dockerignore_publishes_deterministic_empty_control(self):
        _manifest, files = self._derive(
            "FROM scratch\nCOPY serve.py /app/serve.py\n",
            {"serve.py": "pass\n"},
            include_readme=False,
        )

        control = files["Dockerfile.dockerignore"]
        self.assertEqual(control["source_path"], "(generated-empty-dockerignore)")
        self.assertEqual(control["generated_content_utf8"], "")
        self.assertEqual(control["size"], 0)

    def test_unresolved_copy_source_fails_closed(self):
        with self.assertRaisesRegex(dep.DeployContractError, "not found"):
            self._derive(
                "FROM scratch\nCOPY missing.py /app/missing.py\n",
                {},
                include_readme=False,
            )

    def test_generated_source_revision_is_copy_covered_and_manifest_bound(self):
        revision = "a" * 40
        manifest, files = self._derive(
            "FROM scratch\nCOPY space /app/space\n",
            {"space/app.py": "print('bound')\n"},
            include_readme=False,
            source_revision_file="space/SOURCE_REVISION",
            source_sha=revision,
        )

        self.assertEqual(manifest["source_revision_file"], "space/SOURCE_REVISION")
        self.assertTrue(
            files["space/SOURCE_REVISION"]["generated_from_source_sha"]
        )
        self.assertEqual(
            files["space/SOURCE_REVISION"]["sha256"],
            dep.sha256((revision + "\n").encode("ascii")),
        )
        self.assertEqual(
            files["Dockerfile.dockerignore"]["source_path"],
            "(generated-empty-dockerignore)",
        )
        self.assertEqual(
            files["Dockerfile.dockerignore"]["generated_content_utf8"],
            "",
        )

    def test_generated_source_revision_must_be_new_and_copy_covered(self):
        with self.assertRaisesRegex(dep.DeployContractError, "already exist"):
            self._derive(
                "FROM scratch\nCOPY space /app/space\n",
                {"space/SOURCE_REVISION": "b" * 40 + "\n"},
                include_readme=False,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )
        with self.assertRaisesRegex(dep.DeployContractError, "not covered"):
            self._derive(
                "FROM scratch\nCOPY app.py /app/app.py\n",
                {"app.py": "pass\n", "space/keep": "tracked\n"},
                include_readme=False,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )

    def test_copy_coverage_failure_does_not_materialize_revision(self):
        with tempfile.TemporaryDirectory() as repo_root:
            os.makedirs(os.path.join(repo_root, "space"))
            with open(os.path.join(repo_root, "Dockerfile"), "w") as fh:
                fh.write("FROM scratch\nCOPY app.py /app/app.py\n")
            with open(os.path.join(repo_root, "app.py"), "w") as fh:
                fh.write("pass\n")
            revision = os.path.join(repo_root, "space", "SOURCE_REVISION")
            args = types.SimpleNamespace(
                repo_root=repo_root,
                dockerfile_path="Dockerfile",
                include_readme=False,
                readme_path="README.md",
                github_repo="szl-holdings/example",
                hf_repo="SZLHOLDINGS/example",
                ref="main",
                smoke_paths=None,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
                manifest_out="",
            )

            with self.assertRaisesRegex(dep.DeployContractError, "not covered"):
                dep.derive(args)
            self.assertFalse(os.path.lexists(revision))

    def test_generated_source_revision_rejects_dockerfile_target_collision(self):
        with self.assertRaisesRegex(
            dep.DeployContractError, "reserved Hugging Face Dockerfile target"
        ):
            self._derive(
                "FROM scratch\nCOPY Dockerfile /app/SOURCE_REVISION\n",
                {"space/app.py": "pass\n"},
                include_readme=False,
                dockerfile_path="space/Dockerfile",
                source_revision_file="Dockerfile",
                source_sha="a" * 40,
            )

    def test_generated_source_revision_rejects_git_metadata_target(self):
        with tempfile.TemporaryDirectory() as repo_root:
            target = os.path.join(repo_root, ".git", "refs", "heads", "generated")
            os.makedirs(os.path.dirname(target))

            with self.assertRaisesRegex(dep.DeployContractError, "Git metadata"):
                dep.materialize_source_revision_file(
                    repo_root, ".git/refs/heads/generated", "a" * 40
                )
            self.assertFalse(os.path.exists(target))

    def test_generated_source_revision_rejects_included_readme_collision(self):
        with self.assertRaisesRegex(
            dep.DeployContractError, "included README target"
        ):
            self._derive(
                "FROM scratch\nCOPY space /app/space\n",
                {"space/app.py": "pass\n"},
                include_readme=True,
                readme_path="space/SOURCE_REVISION",
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )

    def test_generated_source_revision_rejects_excluded_copy_coverage(self):
        with self.assertRaisesRegex(
            dep.DeployContractError, "without --exclude"
        ):
            self._derive(
                "FROM scratch\n"
                "COPY --exclude=SOURCE_REVISION space /app/space\n",
                {"space/app.py": "pass\n"},
                include_readme=False,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )

    def test_generated_source_revision_rejects_manifest_output_collision(self):
        with self.assertRaisesRegex(dep.DeployContractError, "manifest output"):
            self._derive(
                "FROM scratch\nCOPY manifest.json /app/manifest.json\n",
                {},
                include_readme=False,
                source_revision_file="manifest.json",
                source_sha="a" * 40,
                manifest_out_rel="manifest.json",
            )

    def test_generated_source_revision_rejects_root_dockerignore_match(self):
        with self.assertRaisesRegex(
            dep.DeployContractError, "excluded from the Docker build context"
        ):
            self._derive(
                "FROM scratch\nCOPY space /app/space\n",
                {
                    ".dockerignore": "space/SOURCE_REVISION\n",
                    "space/app.py": "pass\n",
                },
                include_readme=False,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )

    def test_basename_dockerignore_rule_matches_nested_source_revision(self):
        with self.assertRaisesRegex(
            dep.DeployContractError, "excluded from the Docker build context"
        ):
            self._derive(
                "FROM scratch\nCOPY space /app/space\n",
                {
                    ".dockerignore": "SOURCE_REVISION\n",
                    "space/app.py": "pass\n",
                },
                include_readme=False,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )

    def test_smoke_path_failure_precedes_revision_materialization(self):
        with mock.patch.object(
            dep, "materialize_source_revision_file"
        ) as materialize:
            with self.assertRaises(dep.DeployContractError):
                self._derive(
                    "FROM scratch\nCOPY space /app/space\n",
                    {"space/app.py": "pass\n"},
                    include_readme=False,
                    smoke_paths='["https://example.com/"]',
                    source_revision_file="space/SOURCE_REVISION",
                    source_sha="a" * 40,
                )
        materialize.assert_not_called()

    def test_dockerfile_specific_ignore_takes_precedence_over_root(self):
        manifest, files = self._derive(
            "FROM scratch\nCOPY space /app/space\n",
            {
                ".dockerignore": "space/SOURCE_REVISION\n",
                "Dockerfile.dockerignore": "# source revision remains included\n",
                "space/app.py": "pass\n",
            },
            include_readme=False,
            source_revision_file="space/SOURCE_REVISION",
            source_sha="a" * 40,
        )

        self.assertEqual(
            manifest["source_revision_file"],
            "space/SOURCE_REVISION",
        )
        self.assertTrue(
            files["space/SOURCE_REVISION"]["generated_from_source_sha"]
        )
        self.assertEqual(
            files["Dockerfile.dockerignore"]["source_path"],
            "Dockerfile.dockerignore",
        )

    def test_nested_dockerfile_ignore_is_published_at_hf_root(self):
        manifest, files = self._derive(
            "FROM scratch\nCOPY space /app/space\n",
            {
                ".dockerignore": "space/SOURCE_REVISION\n",
                "space/Dockerfile.dockerignore": (
                    "# source revision remains included\n"
                ),
                "space/app.py": "pass\n",
            },
            include_readme=False,
            dockerfile_path="space/Dockerfile",
            source_revision_file="space/SOURCE_REVISION",
            source_sha="a" * 40,
        )

        self.assertEqual(
            manifest["source_revision_file"],
            "space/SOURCE_REVISION",
        )
        self.assertEqual(
            files["Dockerfile.dockerignore"]["source_path"],
            "space/Dockerfile.dockerignore",
        )

    def test_ignored_parent_cannot_reinclude_source_revision(self):
        with self.assertRaisesRegex(
            dep.DeployContractError, "excluded from the Docker build context"
        ):
            self._derive(
                "FROM scratch\nCOPY space /app/space\n",
                {
                    ".dockerignore": "space\n!space/SOURCE_REVISION\n",
                    "space/app.py": "pass\n",
                },
                include_readme=False,
                source_revision_file="space/SOURCE_REVISION",
                source_sha="a" * 40,
            )

    def test_later_rule_can_reinclude_ignored_parent(self):
        manifest, files = self._derive(
            "FROM scratch\nCOPY space /app/space\n",
            {
                ".dockerignore": "space\n!space\n",
                "space/app.py": "pass\n",
            },
            include_readme=False,
            source_revision_file="space/SOURCE_REVISION",
            source_sha="a" * 40,
        )

        self.assertEqual(
            manifest["source_revision_file"],
            "space/SOURCE_REVISION",
        )
        self.assertTrue(
            files["space/SOURCE_REVISION"]["generated_from_source_sha"]
        )

    def test_dockerignore_negation_reincludes_source_revision(self):
        manifest, files = self._derive(
            "FROM scratch\nCOPY space /app/space\n",
            {
                ".dockerignore": (
                    "space/**\n"
                    "!space/SOURCE_REVISION\n"
                ),
                "space/app.py": "pass\n",
            },
            include_readme=False,
            source_revision_file="space/SOURCE_REVISION",
            source_sha="a" * 40,
        )

        self.assertEqual(
            manifest["source_revision_file"],
            "space/SOURCE_REVISION",
        )
        self.assertTrue(
            files["space/SOURCE_REVISION"]["generated_from_source_sha"]
        )

    def test_generated_source_revision_rejects_dangling_symlink(self):
        with tempfile.TemporaryDirectory() as repo_root:
            os.makedirs(os.path.join(repo_root, "space"))
            os.makedirs(os.path.join(repo_root, ".git", "objects"))
            requested = os.path.join(repo_root, "space", "SOURCE_REVISION")
            escaped = os.path.join(repo_root, ".git", "objects", "revision")
            try:
                os.symlink(
                    os.path.join("..", ".git", "objects", "revision"), requested
                )
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")

            with self.assertRaisesRegex(dep.DeployContractError, "already exist"):
                dep.materialize_source_revision_file(
                    repo_root, "space/SOURCE_REVISION", "a" * 40
                )
            self.assertFalse(os.path.exists(escaped))

    def test_generated_source_revision_rejects_symlinked_ancestor(self):
        with tempfile.TemporaryDirectory() as repo_root:
            escaped_parent = os.path.join(repo_root, ".git", "refs", "heads")
            os.makedirs(escaped_parent)
            try:
                os.symlink(
                    os.path.join(".git", "refs", "heads"),
                    os.path.join(repo_root, "space"),
                    target_is_directory=True,
                )
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            escaped = os.path.join(escaped_parent, "SOURCE_REVISION")

            with self.assertRaisesRegex(
                dep.DeployContractError, "ancestor must not be a symlink"
            ):
                dep.materialize_source_revision_file(
                    repo_root, "space/SOURCE_REVISION", "a" * 40
                )
            self.assertFalse(os.path.exists(escaped))

    def test_manifest_smoke_paths_default_to_root(self):
        manifest, _ = self._derive(
            "FROM scratch\nCOPY app.py /app/app.py\n",
            {"app.py": "pass\n"},
            include_readme=False,
        )
        self.assertEqual(manifest["smoke_paths"], ["/"])

    def test_manifest_records_valid_declared_smoke_paths(self):
        manifest, _ = self._derive(
            "FROM scratch\nCOPY app.py /app/app.py\n",
            {"app.py": "pass\n"},
            include_readme=False,
            smoke_paths='["/", "/openapi.json", "/health?deep=1"]',
        )
        self.assertEqual(
            manifest["smoke_paths"], ["/", "/openapi.json", "/health?deep=1"]
        )


class TestSourcePathMapping(unittest.TestCase):
    def test_reads_declared_source_path_not_hf_target_path(self):
        with tempfile.TemporaryDirectory() as repo_root:
            nested = os.path.join(repo_root, "space", "Dockerfile")
            os.makedirs(os.path.dirname(nested), exist_ok=True)
            with open(nested, "wb") as fh:
                fh.write(b"FROM scratch\n")

            data = dep.read_source_bytes(
                repo_root, "Dockerfile", {"source_path": "space/Dockerfile"}
            )
            self.assertEqual(data, b"FROM scratch\n")

    def test_add_operation_uses_mapped_source_bytes_for_hf_target(self):
        captured = []

        def operation(**kwargs):
            captured.append(kwargs)
            return kwargs

        with tempfile.TemporaryDirectory() as repo_root:
            nested = os.path.join(repo_root, "space", "Dockerfile")
            os.makedirs(os.path.dirname(nested), exist_ok=True)
            data = b"FROM python:3.12\n"
            with open(nested, "wb") as fh:
                fh.write(data)
            files = {
                "Dockerfile": {
                    "source_path": "space/Dockerfile",
                    "sha256": dep.sha256(data),
                }
            }
            operations = dep.build_add_operations(repo_root, files, operation)

        self.assertEqual(operations, captured)
        self.assertEqual(captured[0]["path_in_repo"], "Dockerfile")
        self.assertEqual(captured[0]["path_or_fileobj"], data)

    def test_rejects_source_path_escape(self):
        with tempfile.TemporaryDirectory() as repo_root:
            with self.assertRaises(dep.DeployContractError):
                dep.read_source_bytes(
                    repo_root, "Dockerfile", {"source_path": "../Dockerfile"}
                )


class TestSmokePathPolicy(unittest.TestCase):
    def test_default_and_deduplication(self):
        self.assertEqual(dep.normalize_smoke_paths(), ["/"])
        self.assertEqual(
            dep.normalize_smoke_paths('["/", "/health", "/health"]'),
            ["/", "/health"],
        )

    def test_rejects_external_absolute_and_scheme_relative_urls(self):
        bad = [
            '["https://example.com/"]',
            '["http://example.com/"]',
            '["//example.com/"]',
            '["relative"]',
            '["/ok#fragment"]',
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(dep.DeployContractError):
                    dep.normalize_smoke_paths(value)

    def test_live_origin_is_derived_only_from_repo_id(self):
        self.assertEqual(
            dep.hf_live_origin("SZLHOLDINGS/a11oy"),
            "https://szlholdings-a11oy.hf.space",
        )
        with self.assertRaises(dep.DeployContractError):
            dep.hf_live_origin("https://evil.example/space")


class TestRuntimeIdentity(unittest.TestCase):
    def test_restart_space_uses_explicit_governed_token(self):
        oid = "a" * 40
        api = mock.Mock()
        api.restart_space.return_value = types.SimpleNamespace(stage="BUILDING")
        api_type = mock.Mock(return_value=api)
        module = types.SimpleNamespace(HfApi=api_type)
        with (
            mock.patch.dict(os.environ, {"HF_TOKEN": "governed-token"}, clear=True),
            mock.patch.dict(sys.modules, {"huggingface_hub": module}),
            mock.patch.object(dep, "hf_space_state", return_value=("PAUSED", oid)),
        ):
            self.assertEqual(
                dep.restart_space("SZLHOLDINGS/a11oy", oid), "BUILDING"
            )

        api_type.assert_called_once_with(token="governed-token")
        api.restart_space.assert_called_once_with(
            repo_id="SZLHOLDINGS/a11oy", token="governed-token"
        )

    def test_restart_space_requires_explicit_token(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(dep.DeployContractError, "HF_TOKEN"):
                dep.restart_space("SZLHOLDINGS/a11oy", "a" * 40)

    def test_restart_space_rejects_commit_drift_before_mutation(self):
        api_type = mock.Mock()
        module = types.SimpleNamespace(HfApi=api_type)
        with (
            mock.patch.dict(os.environ, {"HF_TOKEN": "governed-token"}, clear=True),
            mock.patch.dict(sys.modules, {"huggingface_hub": module}),
            mock.patch.object(
                dep, "hf_space_state", return_value=("PAUSED", "b" * 40)
            ),
        ):
            with self.assertRaisesRegex(dep.DeployContractError, "advanced"):
                dep.restart_space("SZLHOLDINGS/a11oy", "a" * 40)
        api_type.assert_not_called()

    def test_restart_cli_requires_manifest_and_rejects_dry_run(self):
        with mock.patch.object(dep, "restart_from_manifest") as restart:
            self.assertEqual(
                dep.main(
                    [
                        "--restart-space",
                        "--dry-run",
                        "--manifest",
                        "release.json",
                        "--hf-repo",
                        "SZLHOLDINGS/a11oy",
                    ]
                ),
                2,
            )
        restart.assert_not_called()

    def test_restart_cli_binds_manifest_to_exact_commit(self):
        oid = "a" * 40
        manifest = {
            "hf_repo": "SZLHOLDINGS/a11oy",
            "hf_commit_oid": oid,
        }
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            json.dump(manifest, fh)
            path = fh.name
        self.addCleanup(lambda: os.unlink(path))
        with mock.patch.object(dep, "restart_space", return_value="BUILDING") as restart:
            self.assertEqual(
                dep.main(
                    [
                        "--restart-space",
                        "--manifest",
                        path,
                        "--hf-repo",
                        "SZLHOLDINGS/a11oy",
                    ]
                ),
                0,
            )
        restart.assert_called_once_with("SZLHOLDINGS/a11oy", oid)

    def test_space_api_state_returns_stage_and_exact_sha(self):
        oid = "a" * 40
        payload = json.dumps({"sha": oid, "runtime": {"stage": "RUNNING"}}).encode()
        with mock.patch.object(dep, "_http", return_value=(200, payload)):
            self.assertEqual(
                dep.hf_space_state("SZLHOLDINGS/a11oy"), ("RUNNING", oid)
            )

    def test_space_api_non_200_is_not_an_unknown_success(self):
        with mock.patch.object(dep, "_http", return_value=(503, b"")):
            with self.assertRaises(RuntimeError):
                dep.hf_space_state("SZLHOLDINGS/a11oy")

    def test_exact_running_commit_passes(self):
        oid = "a" * 40
        with mock.patch.object(dep, "hf_space_state", return_value=("RUNNING", oid)):
            self.assertTrue(dep.wait_for_expected_runtime("SZLHOLDINGS/a11oy", oid, 0))

    def test_running_old_commit_fails_at_timeout(self):
        oid = "a" * 40
        with mock.patch.object(dep, "hf_space_state", return_value=("RUNNING", "b" * 40)):
            self.assertFalse(dep.wait_for_expected_runtime("SZLHOLDINGS/a11oy", oid, 0))

    def test_app_starting_is_not_accepted_as_running(self):
        oid = "a" * 40
        with mock.patch.object(
            dep, "hf_space_state", return_value=("RUNNING_APP_STARTING", oid)
        ):
            self.assertFalse(dep.wait_for_expected_runtime("SZLHOLDINGS/a11oy", oid, 0))

    def test_positive_timeout_expires_fail_closed(self):
        oid = "a" * 40
        with (
            mock.patch.object(dep, "hf_space_state", return_value=("BUILDING", oid)),
            mock.patch.object(dep.time, "monotonic", side_effect=[0.0, 2.0]),
            mock.patch.object(dep.time, "sleep") as sleep,
        ):
            self.assertFalse(
                dep.wait_for_expected_runtime(
                    "SZLHOLDINGS/a11oy", oid, timeout=1, poll_interval=0.1
                )
            )
        sleep.assert_not_called()

    def test_terminal_state_for_expected_commit_fails_immediately(self):
        oid = "a" * 40
        with mock.patch.object(
            dep, "hf_space_state", return_value=("BUILD_ERROR", oid)
        ):
            self.assertFalse(dep.wait_for_expected_runtime("SZLHOLDINGS/a11oy", oid, 600))


class TestLiveRouteProbe(unittest.TestCase):
    def test_retries_then_requires_exact_200_with_nonempty_body(self):
        with (
            mock.patch.object(
                dep, "_http", side_effect=[(503, b"not ready"), (200, b"ready")]
            ) as http,
            mock.patch.object(dep.time, "sleep") as sleep,
        ):
            failures = dep.probe_smoke_routes(
                "SZLHOLDINGS/a11oy", ["/health"], retries=2, delay=0
            )
        self.assertEqual(failures, [])
        self.assertEqual(http.call_count, 2)
        self.assertFalse(http.call_args.kwargs["follow_redirects"])
        sleep.assert_called_once_with(0.0)

    def test_redirect_is_not_accepted(self):
        with mock.patch.object(dep, "_http", return_value=(302, b"redirect")):
            failures = dep.probe_smoke_routes(
                "SZLHOLDINGS/a11oy", ["/"], retries=1
            )
        self.assertEqual(failures[0][1], 302)

    def test_empty_200_body_is_not_accepted(self):
        with mock.patch.object(dep, "_http", return_value=(200, b"")):
            failures = dep.probe_smoke_routes(
                "SZLHOLDINGS/a11oy", ["/"], retries=1
            )
        self.assertEqual(failures[0][1], 200)

    def test_source_revision_requires_exact_manifest_sha(self):
        expected = "a" * 40
        with mock.patch.object(
            dep, "_http", return_value=(200, (expected + "\n").encode("utf-8"))
        ):
            failures = dep.probe_smoke_routes(
                "SZLHOLDINGS/a11oy", ["/api/source-revision"], retries=1,
                expected_revision=expected,
            )
        self.assertEqual(failures, [])
        for body in (("b" * 40 + "\n").encode("utf-8"), b"extra"):
            with self.subTest(body=body), mock.patch.object(dep, "_http", return_value=(200, body)):
                failures = dep.probe_smoke_routes(
                    "SZLHOLDINGS/a11oy", ["/api/source-revision"], retries=1,
                    expected_revision=expected,
                )
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0][1], 200)
            self.assertIn("source revision mismatch", failures[0][2])
        with self.assertRaises(dep.DeployContractError):
            dep.probe_smoke_routes(
                "SZLHOLDINGS/a11oy", ["/api/source-revision"], retries=1,
                expected_revision="bad",
            )


class TestImmutableAttestation(unittest.TestCase):
    def _args(self, manifest_path):
        return types.SimpleNamespace(
            manifest=manifest_path,
            hf_repo="",
            ref="main",
            wait_running=0,
            smoke_retries=2,
        )

    def test_fetches_files_at_hf_commit_oid_and_probes_manifest_routes(self):
        oid = "a" * 40
        body = b"deployed"
        manifest = {
            "hf_repo": "SZLHOLDINGS/a11oy",
            "hf_commit_oid": oid,
            "smoke_paths": ["/", "/openapi.json"],
            "files": {"app.py": {"sha256": dep.sha256(body)}},
        }
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            json.dump(manifest, fh)
            manifest_path = fh.name
        self.addCleanup(lambda: os.unlink(manifest_path))

        with (
            mock.patch.object(dep, "wait_for_expected_runtime", return_value=True) as runtime,
            mock.patch.object(dep, "hf_resolve", return_value=(200, body)) as resolve,
            mock.patch.object(dep, "probe_smoke_routes", return_value=[]) as probe,
        ):
            self.assertEqual(dep.attest(self._args(manifest_path)), 0)
        runtime.assert_called_once_with("SZLHOLDINGS/a11oy", oid, 0)
        resolve.assert_called_once_with("SZLHOLDINGS/a11oy", "app.py", oid)
        probe.assert_called_once_with(
            "SZLHOLDINGS/a11oy", ["/", "/openapi.json"], retries=2
        )

    def test_source_revision_manifest_forwards_exact_readback_sha(self):
        oid = "a" * 40
        source = "b" * 40
        body = b"deployed"
        manifest = {
            "hf_repo": "SZLHOLDINGS/a11oy",
            "hf_commit_oid": oid,
            "source_revision_file": ".szl-source-revision",
            "source_sha": source,
            "smoke_paths": ["/api/source-revision"],
            "files": {"app.py": {"sha256": dep.sha256(body)}},
        }
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            json.dump(manifest, fh)
            manifest_path = fh.name
        self.addCleanup(lambda: os.unlink(manifest_path))
        with (
            mock.patch.object(dep, "wait_for_expected_runtime", return_value=True),
            mock.patch.object(dep, "hf_resolve", return_value=(200, body)),
            mock.patch.object(dep, "probe_smoke_routes", return_value=[]) as probe,
        ):
            self.assertEqual(dep.attest(self._args(manifest_path)), 0)
        probe.assert_called_once_with(
            "SZLHOLDINGS/a11oy", ["/api/source-revision"], retries=2,
            expected_revision=source,
        )

    def _manifest_file(self, files):
        manifest = {
            "hf_repo": "SZLHOLDINGS/a11oy",
            "hf_commit_oid": "a" * 40,
            "smoke_paths": ["/", "/openapi.json"],
            "files": files,
        }
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            json.dump(manifest, fh)
            path = fh.name
        self.addCleanup(lambda: os.unlink(path))
        return path

    def test_parallel_reads_are_capped_and_visit_every_immutable_path_once(self):
        body = b"deployed"
        # Match the observed canonical deployment size, with deliberately
        # reversed insertion order. These are local transport fixtures only.
        paths = ["source-%04d.py" % index for index in range(1565)]
        manifest_path = self._manifest_file({
            path: {"sha256": dep.sha256(body)} for path in reversed(paths)
        })
        lock = threading.Lock()
        all_workers_entered = threading.Event()
        release = threading.Event()
        active = peak = 0
        calls = []
        outcome = []

        def resolve(repo, path, ref):
            nonlocal active, peak
            with lock:
                calls.append((repo, path, ref))
                active += 1
                peak = max(peak, active)
                if active == 8:
                    all_workers_entered.set()
            try:
                if not release.wait(timeout=10):
                    raise AssertionError("test did not release immutable reads")
                return 200, body
            finally:
                with lock:
                    active -= 1

        def run_attestation():
            try:
                outcome.append(dep.attest(self._args(manifest_path)))
            except BaseException as exc:
                outcome.append(exc)

        with (
            mock.patch.object(dep, "wait_for_expected_runtime", return_value=True),
            mock.patch.object(dep, "hf_resolve", side_effect=resolve),
            mock.patch.object(dep, "probe_smoke_routes", return_value=[]) as probe,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            worker = threading.Thread(target=run_attestation)
            worker.start()
            try:
                self.assertTrue(
                    all_workers_entered.wait(timeout=5),
                    "immutable file reads did not overlap at the fixed worker cap",
                )
            finally:
                release.set()
                worker.join(timeout=10)
            self.assertFalse(worker.is_alive(), "attestation worker did not finish")
            self.assertEqual(outcome, [0])
        self.assertEqual(peak, 8)
        self.assertEqual(len(calls), len(paths))
        self.assertCountEqual(calls, [
            ("SZLHOLDINGS/a11oy", path, "a" * 40) for path in paths
        ])
        probe.assert_called_once_with(
            "SZLHOLDINGS/a11oy", ["/", "/openapi.json"], retries=2
        )

    def test_parallel_mixed_failures_are_complete_sorted_and_skip_smoke(self):
        expected = b"expected"
        changed = b"changed"
        paths = ["e-ok.py", "d-missing.py", "c-missing.py",
                 "b-drift.py", "a-drift.py"]
        manifest_path = self._manifest_file({
            path: {"sha256": dep.sha256(expected)} for path in paths
        })
        lock = threading.Lock()
        other_reads_finished = threading.Event()
        completed = []

        def resolve(repo, path, ref):
            self.assertEqual((repo, ref), ("SZLHOLDINGS/a11oy", "a" * 40))
            if path == "a-drift.py":
                if not other_reads_finished.wait(timeout=5):
                    raise AssertionError("other immutable reads did not finish")
            try:
                if path == "d-missing.py":
                    raise RuntimeError("bounded transport failure")
                if path == "c-missing.py":
                    return 404, b"missing"
                return 200, changed if path.endswith("drift.py") else expected
            finally:
                with lock:
                    completed.append(path)
                    if len(completed) == len(paths) - 1:
                        other_reads_finished.set()

        output = io.StringIO()
        with (
            mock.patch.object(dep, "wait_for_expected_runtime", return_value=True),
            mock.patch.object(dep, "hf_resolve", side_effect=resolve),
            mock.patch.object(dep, "probe_smoke_routes") as probe,
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(dep.attest(self._args(manifest_path)), 1)
        self.assertCountEqual(completed, paths)
        self.assertEqual(completed[-1], "a-drift.py")
        errors = [line for line in output.getvalue().splitlines()
                  if line.startswith("::error")]
        self.assertEqual(errors, [
            "::error title=HF deploy drift::a-drift.py: sha256 mismatch "
            f"git={dep.sha256(expected)[:16]} live={dep.sha256(changed)[:16]}",
            "::error title=HF deploy drift::b-drift.py: sha256 mismatch "
            f"git={dep.sha256(expected)[:16]} live={dep.sha256(changed)[:16]}",
            "::error title=HF deploy missing::c-missing.py: HTTP 404",
            "::error title=HF deploy missing::d-missing.py: "
            "fetch-failed: bounded transport failure",
        ])
        self.assertIn("verified OK: 1   mismatched: 2   missing: 2",
                      output.getvalue())
        probe.assert_not_called()

    def test_denied_runtime_starts_no_file_reads_or_smoke(self):
        manifest_path = self._manifest_file({
            "app.py": {"sha256": dep.sha256(b"deployed")}
        })
        with (
            mock.patch.object(dep, "wait_for_expected_runtime", return_value=False) as runtime,
            mock.patch.object(dep, "hf_resolve") as resolve,
            mock.patch.object(dep, "probe_smoke_routes") as probe,
        ):
            self.assertEqual(dep.attest(self._args(manifest_path)), 1)
        runtime.assert_called_once_with("SZLHOLDINGS/a11oy", "a" * 40, 0)
        resolve.assert_not_called()
        probe.assert_not_called()

    def test_missing_commit_oid_fails_before_network(self):
        manifest = {
            "hf_repo": "SZLHOLDINGS/a11oy",
            "files": {"app.py": {"sha256": dep.sha256(b"x")}},
        }
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            json.dump(manifest, fh)
            manifest_path = fh.name
        self.addCleanup(lambda: os.unlink(manifest_path))

        with mock.patch.object(dep, "wait_for_expected_runtime") as runtime:
            self.assertEqual(dep.attest(self._args(manifest_path)), 2)
        runtime.assert_not_called()


class TestReusableWorkflowContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.join(_HERE, "..", "workflows", "reusable-hf-deploy.yml")
        with open(path, encoding="utf-8") as fh:
            cls.workflow = fh.read()

    def test_shared_deployer_checkout_is_exact_reusable_revision(self):
        # The reusable workflow must checkout ITS OWN reviewed revision --
        # the called-workflow identity is supplied by the documented job
        # context and the checked-out commit must be asserted byte-for-byte.
        self.assertNotIn("github.job_workflow_sha", self.workflow)
        self.assertIn("repository: ${{ job.workflow_repository }}", self.workflow)
        self.assertIn("ref: ${{ job.workflow_sha }}", self.workflow)
        self.assertIn("EXPECTED_TOOLS_SHA: ${{ job.workflow_sha }}", self.workflow)
        self.assertIn(
            'ACTUAL_TOOLS_SHA="$(git -C tools rev-parse --verify HEAD)"',
            self.workflow,
        )
        self.assertIn(
            '[ "$ACTUAL_TOOLS_SHA" != "$EXPECTED_TOOLS_SHA" ]',
            self.workflow,
        )
        self.assertNotIn("ref: main", self.workflow)

    def test_shell_consumes_inputs_through_environment(self):
        for unsafe in (
            '--github-repo "${{ github.repository }}"',
            '--hf-repo "${{ steps.hf.outputs.hf_repo }}"',
            '--ref "${{ inputs.ref }}"',
            '--dockerfile-path "${{ inputs.dockerfile-path }}"',
            '--include-readme "${{ inputs.include-readme }}"',
            "${{ inputs.prune && '--prune' || '' }}",
            '--wait-running "${{ inputs.wait-running }}"',
        ):
            self.assertNotIn(unsafe, self.workflow)
        for safe in (
            'DEPLOY_REF: ${{ inputs.ref }}',
            'DOCKERFILE_PATH: ${{ inputs.dockerfile-path }}',
            'SMOKE_PATHS: ${{ inputs.smoke-paths }}',
            '--smoke-paths "${SMOKE_PATHS}"',
            '--wait-running "${WAIT_RUNNING}"',
        ):
            self.assertIn(safe, self.workflow)

    def test_attestation_does_not_override_immutable_manifest_ref(self):
        attest_block = self.workflow.split("--attest", 1)[1]
        self.assertNotIn("--ref", attest_block)

    def test_default_branch_tip_guard_is_optional_and_forwarded(self):
        for contract in (
            "require-default-branch-tip:",
            "REQUIRE_DEFAULT_BRANCH_TIP: ${{ inputs.require-default-branch-tip }}",
            "TIP_GUARD_ARGS+=(--require-default-branch-tip)",
            "GITHUB_TOKEN: ${{ github.token }}",
            "SOURCE_SHA: ${{ steps.hf.outputs.source_sha }}",
            '--source-sha "$SOURCE_SHA"',
        ):
            self.assertIn(contract, self.workflow)

    def test_generated_source_revision_file_is_optional_and_forwarded(self):
        for contract in (
            "source-revision-file:",
            "SOURCE_REVISION_FILE: ${{ inputs.source-revision-file }}",
            'SOURCE_REVISION_ARGS+=(--source-revision-file "$SOURCE_REVISION_FILE")',
            '"${SOURCE_REVISION_ARGS[@]}"',
        ):
            self.assertIn(contract, self.workflow)

    def test_restart_is_opt_in_and_runs_before_attestation(self):
        for contract in (
            "restart-space:",
            "if: inputs.restart-space == true",
            "--restart-space",
            "--manifest hf-deploy-manifest.json",
        ):
            self.assertIn(contract, self.workflow)
        ordered_steps = (
            "Deploy Dockerfile-derived files to the Space",
            "Bind exact source revision after publication",
            "Restart Space after governed publication",
            "Attest exact running commit",
            "Verify running application source identity",
        )
        offsets = [self.workflow.index(step) for step in ordered_steps]
        self.assertEqual(offsets, sorted(offsets))
        self.assertIn("group: hf-deploy-", self.workflow)


class TestDefaultBranchTipGuard(unittest.TestCase):
    def _args(self, *, source_sha="a" * 40, enabled=True):
        return types.SimpleNamespace(
            github_repo="szl-holdings/killinchu",
            ref="main",
            source_sha=source_sha,
            require_default_branch_tip=enabled,
        )

    def test_disabled_guard_needs_no_github_context(self):
        with mock.patch.object(dep, "fetch_github_json") as fetch:
            dep.require_current_default_branch_tip(self._args(enabled=False))
        fetch.assert_not_called()

    def test_exact_default_branch_tip_passes(self):
        with (
            mock.patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "test-token",
                    "GITHUB_API_URL": "https://api.github.test",
                    "GITHUB_REF": "refs/heads/main",
                },
                clear=True,
            ),
            mock.patch.object(
                dep,
                "fetch_github_json",
                side_effect=[{"default_branch": "main"}, {"sha": "a" * 40}],
            ) as fetch,
        ):
            dep.require_current_default_branch_tip(self._args())
        self.assertEqual(fetch.call_count, 2)

    def test_non_default_branch_fails_before_tip_lookup(self):
        with (
            mock.patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "test-token",
                    "GITHUB_REF": "refs/heads/release",
                },
                clear=True,
            ),
            mock.patch.object(
                dep,
                "fetch_github_json",
                return_value={"default_branch": "main"},
            ) as fetch,
        ):
            with self.assertRaisesRegex(
                dep.DeployContractError, "non-default branch"
            ):
                dep.require_current_default_branch_tip(self._args())
        fetch.assert_called_once()

    def test_default_branch_is_encoded_as_one_path_component(self):
        with (
            mock.patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "test-token",
                    "GITHUB_REF": "refs/heads/release#prod",
                },
                clear=True,
            ),
            mock.patch.object(
                dep,
                "fetch_github_json",
                side_effect=[
                    {"default_branch": "release#prod"},
                    {"sha": "a" * 40},
                ],
            ) as fetch,
        ):
            dep.require_current_default_branch_tip(self._args())
        self.assertTrue(
            fetch.call_args_list[1].args[0].endswith(
                "/commits/release%23prod"
            )
        )

    def test_stale_sha_fails_at_mutation_boundary(self):
        with (
            mock.patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "test-token",
                    "GITHUB_REF": "refs/heads/main",
                },
                clear=True,
            ),
            mock.patch.object(
                dep,
                "fetch_github_json",
                side_effect=[{"default_branch": "main"}, {"sha": "b" * 40}],
            ),
        ):
            with self.assertRaisesRegex(
                dep.DeployContractError, "stale production deploy"
            ):
                dep.require_current_default_branch_tip(self._args())


class TestHuggingFaceTreeListRetry(unittest.TestCase):
    @staticmethod
    def _error(status, retry_after=None):
        error = RuntimeError(f"HTTP {status}")
        headers = {}
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        error.response = types.SimpleNamespace(
            status_code=status,
            headers=headers,
        )
        return error

    def test_retries_rate_limited_read_and_honors_server_hint(self):
        api = mock.Mock()
        api.list_repo_files.side_effect = [
            self._error(429, "7"),
            ["README.md", "app.py"],
        ]
        with mock.patch.object(dep.time, "sleep") as sleep:
            files = dep.list_repo_files_with_rate_limit_retry(
                api,
                repo_id="SZLHOLDINGS/a11oy",
                repo_type="space",
            )
        self.assertEqual(files, ["README.md", "app.py"])
        self.assertEqual(api.list_repo_files.call_count, 2)
        sleep.assert_called_once_with(7.0)

    def test_non_429_propagates_without_retry_or_sleep(self):
        api = mock.Mock()
        error = self._error(503)
        api.list_repo_files.side_effect = error
        with mock.patch.object(dep.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                dep.list_repo_files_with_rate_limit_retry(
                    api,
                    repo_id="SZLHOLDINGS/a11oy",
                    repo_type="space",
                )
        api.list_repo_files.assert_called_once_with(
            repo_id="SZLHOLDINGS/a11oy",
            repo_type="space",
        )
        sleep.assert_not_called()

    def test_429_exhaustion_is_bounded_and_fail_closed(self):
        api = mock.Mock()
        api.list_repo_files.side_effect = [self._error(429) for _ in range(5)]
        with mock.patch.object(dep.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
                dep.list_repo_files_with_rate_limit_retry(
                    api,
                    repo_id="SZLHOLDINGS/a11oy",
                    repo_type="space",
                )
        self.assertEqual(api.list_repo_files.call_count, 5)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list],
            [2.0, 4.0, 8.0, 16.0],
        )

    def test_retry_count_is_strictly_bounded(self):
        api = mock.Mock()
        for value in (0, 11, "not-an-integer"):
            with self.subTest(value=value), self.assertRaises(
                dep.DeployContractError
            ):
                dep.list_repo_files_with_rate_limit_retry(
                    api,
                    repo_id="SZLHOLDINGS/a11oy",
                    repo_type="space",
                    max_attempts=value,
                )
        api.list_repo_files.assert_not_called()


class TestContentIdentity(unittest.TestCase):
    def test_git_blob_sha1_matches_git(self):
        # `printf '' | git hash-object --stdin` == e69de29... (empty blob)
        self.assertEqual(
            dep.git_blob_sha1(b""),
            "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
        )

    def test_git_blob_sha1_hello(self):
        # `printf 'hello' | git hash-object --stdin`
        self.assertEqual(
            dep.git_blob_sha1(b"hello"),
            "b6fc4c620b67d95f953a5c1c1230aaab5db5a1b0",
        )

    def test_sha256_known(self):
        self.assertEqual(
            dep.sha256(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        )


class TestRemoteAddContextSemantics(unittest.TestCase):
    def test_checksum_pinned_remote_add_is_not_a_context_source(self):
        checksum = "a" * 64
        dockerfile = (
            "FROM python:3.12-slim\n"
            f"ADD --checksum=sha256:{checksum} https://example.invalid/wheel.whl /wheels/wheel.whl\n"
            "COPY serve.py /app/serve.py\n"
        )
        eligible = []
        self.assertEqual(
            dep.parse_copy_sources(dockerfile, eligible_sources=eligible),
            ["serve.py"],
        )
        self.assertEqual(eligible, ["serve.py"])

    def test_json_remote_add_is_not_a_context_source(self):
        dockerfile = (
            "FROM scratch\n"
            'ADD ["https://example.invalid/archive.tgz", "/tmp/archive.tgz"]\n'
            "COPY serve.py /app/serve.py\n"
        )
        self.assertEqual(dep.parse_copy_sources(dockerfile), ["serve.py"])

    def test_local_add_remains_a_managed_context_source(self):
        self.assertEqual(
            dep.parse_copy_sources("FROM scratch\nADD local.tar /tmp/local.tar\n"),
            ["local.tar"],
        )

class TestDurableTransaction(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = os.path.join(self.temp.name, "payload")
        os.mkdir(self.root)
        self.path = os.path.join(self.temp.name, "operation.json")
        self.manifest = {
            "schema": 2, "hf_repo": "SZLHOLDINGS/lyte",
            "github_repo": "szl-holdings/lyte-services", "ref": "a" * 40,
            "source_sha": "a" * 40, "generated_utc": "first",
            "files": {"serve.py": {"sha256": dep.sha256(b"print(1)"), "size": 8}},
        }
        self.args = types.SimpleNamespace(
            github_repo=self.manifest["github_repo"], ref="a" * 40,
            hf_repo=self.manifest["hf_repo"], repo_root=self.root, manifest_out="",
            expected_hf_parent="b" * 40, operation_id="c" * 64,
            expected_manifest_sha256=dep.manifest_identity(self.manifest),
            transaction_journal=self.path,
            source_sha="a" * 40, require_default_branch_tip=True,
        )

    def options(self):
        return dep.transaction_options(self.args, self.manifest)

    def test_manifest_identity_excludes_time_but_binds_every_source_field(self):
        before = dep.manifest_identity(self.manifest)
        self.manifest["generated_utc"] = "later"
        self.manifest["hf_commit_oid"] = "d" * 40
        self.assertEqual(dep.manifest_identity(self.manifest), before)
        self.manifest["source_sha"] = "e" * 40
        self.assertNotEqual(dep.manifest_identity(self.manifest), before)

    def test_partial_options_and_plan_drift_refuse_before_mutation(self):
        self.args.operation_id = ""
        with self.assertRaises(dep.DeployContractError):
            self.options()
        self.args.operation_id = "c" * 64
        self.manifest["files"]["serve.py"]["size"] = 9
        with self.assertRaises(dep.DeployContractError):
            self.options()
        self.assertFalse(os.path.exists(self.path))

    def test_journal_cannot_be_payload_or_replace_previous_intent(self):
        self.args.transaction_journal = os.path.join(self.root, "operation.json")
        with self.assertRaises(dep.DeployContractError):
            self.options()
        self.args.transaction_journal = self.path
        with open(self.path, "wb") as handle:
            handle.write(b"previous intent")
        with self.assertRaises(dep.DeployContractError):
            self.options()
        with open(self.path, "rb") as handle:
            self.assertEqual(handle.read(), b"previous intent")

    def test_intent_is_durable_before_provider_cas_and_ack_is_separate(self):
        api = mock.Mock()
        def create(**kwargs):
            with open(self.path, "rb") as handle:
                journal = dep.strict_json(handle.read())
            self.assertEqual(journal["state"], "OUTCOME_UNCERTAIN")
            self.assertEqual(kwargs["parent_commit"], "b" * 40)
            self.assertIn("SZL-Operation-ID: " + "c" * 64, kwargs["commit_description"])
            return types.SimpleNamespace(oid="d" * 40)
        api.create_commit.side_effect = create
        dep.commit_with_transaction(api, self.args, self.manifest, [], [], self.options())
        with open(self.path, "rb") as handle:
            self.assertEqual(dep.strict_json(handle.read())["state"], "COMMIT_ACKNOWLEDGED")
        self.assertEqual(api.create_commit.call_count, 1)

    def interrupted(self):
        api = mock.Mock()
        api.create_commit.side_effect = TimeoutError("signed-url-secret")
        with self.assertRaises(dep.DeployContractError) as error:
            dep.commit_with_transaction(api, self.args, self.manifest, [], [], self.options())
        self.assertNotIn("signed-url-secret", str(error.exception))
        self.assertEqual(api.create_commit.call_count, 1)
        with open(self.path, "rb") as handle:
            self.assertEqual(dep.strict_json(handle.read())["state"], "OUTCOME_UNCERTAIN")
        return api

    def history(self):
        return [
            {"id": "d" * 40, "message": "\n".join([
                "SZL-Operation-ID: " + "c" * 64,
                "SZL-Manifest-SHA256: " + self.args.expected_manifest_sha256,
                "SZL-Expected-Parent: " + "b" * 40])},
            {"id": "b" * 40, "message": "old"},
        ]

    def reconcile(self, history, body=b"print(1)"):
        with mock.patch.object(dep, "_http", return_value=(200, json.dumps(history).encode())), \
                mock.patch.object(dep, "hf_resolve", return_value=(200, body)):
            return dep.reconcile_transaction(self.path)

    def test_timeout_after_success_is_reconciled_without_second_write(self):
        api = self.interrupted()
        self.assertEqual(self.reconcile(self.history())["state"], "CONFIRMED")
        self.assertEqual(api.create_commit.call_count, 1)
        with self.assertRaises(dep.DeployContractError):
            self.options()

    def test_absent_duplicate_or_wrong_parent_marker_remains_uncertain(self):
        self.interrupted()
        for history in ([{"id": "b" * 40, "message": "old"}],
                        self.history() + self.history(),
                        [self.history()[0], {"id": "e" * 40, "message": "other"}]):
            with self.subTest(history=history):
                self.assertEqual(self.reconcile(history)["state"], "OUTCOME_UNCERTAIN")

    def test_byte_mismatch_and_superseded_commit_cannot_be_admitted(self):
        self.interrupted()
        self.assertEqual(self.reconcile(self.history(), b"print(2)")["state"], "HOLD_BYTE_MISMATCH")
        later = [{"id": "e" * 40, "message": "later"}] + self.history()
        self.assertEqual(self.reconcile(later)["state"], "SUPERSEDED")

    def test_strict_journal_and_target_refuse_ambiguity(self):
        for body in (b'{"state":1,"state":2}', b'{"value":NaN}'):
            with self.assertRaises(dep.DeployContractError):
                dep.strict_json(body)
        self.interrupted()
        with self.assertRaises(dep.DeployContractError):
            dep.reconcile_transaction(self.path, "SZLHOLDINGS/a11oy")


class TestAuthenticatedRuntimeBinding(unittest.TestCase):
    def derive_fixture(self, extras=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = os.path.join(temp.name, "payload")
        os.mkdir(root)
        docker, metadata = self.fixture()
        contents = {name: name for name in metadata}
        contents.update({"Dockerfile": docker, **(extras or {})})
        for name, content in contents.items():
            path = os.path.join(root, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
        env = {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "RUNTIME_IDENTITY_PUBLISHER_SHA": "c" * 40}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        args = types.SimpleNamespace(repo_root=root, dockerfile_path="Dockerfile", include_readme=False,
            readme_path="README.md", github_repo="szl-holdings/a11oy", hf_repo="SZLHOLDINGS/a11oy",
            ref="a" * 40, source_sha="a" * 40, runtime_identity=True, require_default_branch_tip=True,
            source_revision_file="", manifest_out="", smoke_paths='["/"]', dry_run=False, prune=False)
        return args, temp.name

    def approved_fixture(self):
        args, evidence = self.derive_fixture()
        manifest, _ = dep.derive(args)
        manifest["manifest_sha256"] = dep.manifest_identity(manifest)
        args.approved_manifest = os.path.join(evidence, "approved.json")
        args.expected_hf_parent = "b" * 40
        args.operation_id = "d" * 64
        args.expected_manifest_sha256 = manifest["manifest_sha256"]
        args.transaction_journal = os.path.join(evidence, "operation.json")
        self.write_plan(args, manifest)
        return args, manifest

    def write_plan(self, args, manifest):
        with open(args.approved_manifest, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)

    def assert_transaction_refused_before_effect(self, args):
        with mock.patch.object(dep, "_http") as network, mock.patch.object(dep, "commit_with_transaction") as commit:
            with self.assertRaises(dep.DeployContractError):
                dep.deploy(args)
            network.assert_not_called()
            commit.assert_not_called()
        self.assertFalse(os.path.exists(args.transaction_journal))

    def fixture(self):
        names = ["observer_runtime.py", "szl_runtime_identity.py", "serve.py", "gdw_runtime.py",
                 ".github/workflows/hf-sync.yml", "console/index.html", "later.html"]
        files = {name: {"sha256": dep.sha256(name.encode()), "size": len(name)} for name in names}
        docker = ("FROM python AS ignored\nCOPY later.html /app/ignored\n"
                  "FROM python AS runtime\nWORKDIR /app\n"
                  "COPY observer_runtime.py szl_runtime_identity.py serve.py gdw_runtime.py ./\n"
                  "COPY .github/workflows/hf-sync.yml ./.github/scripts/\n"
                  "COPY console/ ./static/\nCOPY later.html ./static/index.html\n"
                  "COPY .szl-runtime-marker.json /tmp/\n"
                  "RUN python <<'PY'\nfrom pathlib import Path\nPY\n")
        return docker, files

    def test_final_stage_mapping_preserves_overwrites_and_ignores_python_import(self):
        docker, files = self.fixture()
        catalog = dep.runtime_copy_catalog(docker, files)
        self.assertNotIn("ignored", catalog)
        self.assertEqual(catalog["static/index.html"]["source_path"], "later.html")
        self.assertEqual(catalog[".github/scripts/hf-sync.yml"]["source_path"], ".github/workflows/hf-sync.yml")
        self.assertNotIn(dep.RUNTIME_MARKER, catalog)  # marker is bound by the signed subject

    def test_existing_copy_directory_without_slash_keeps_file_basename(self):
        docker, files = self.fixture()
        catalog = dep.runtime_copy_catalog(docker.replace("COPY later.html ./static/index.html", "COPY later.html ./static"), files)
        self.assertEqual(catalog["static/later.html"]["source_path"], "later.html")
        self.assertNotIn("static", catalog)

    def test_workdir_and_nested_copy_parents_are_known_directories(self):
        docker, files = self.fixture()
        for addition, expected in (("WORKDIR /app/new\nCOPY later.html .\n", "new/later.html"),
                ("COPY later.html /app/parent/child/file.html\nCOPY serve.py /app/parent\n", "parent/serve.py")):
            with self.subTest(addition=addition):
                catalog = dep.runtime_copy_catalog(docker + addition, files)
                self.assertIn(expected, catalog)
        for addition in ("COPY later.html /app/file\nCOPY console/ /app/file\n",
                         "COPY later.html /app/file\nWORKDIR /app/file/nested\n"):
            with self.subTest(addition=addition), self.assertRaises(dep.DeployContractError):
                dep.runtime_copy_catalog(docker + addition, files)

    def test_effective_ignore_filters_directory_members_and_honors_precedence(self):
        args, _ = self.derive_fixture({"console/ignored.txt": "ignored", ".dockerignore": "console/ignored.txt\n"})
        manifest, files = dep.derive(args)
        self.assertIn("console/ignored.txt", files)  # source publication and image COPY are distinct
        self.assertNotIn("static/ignored.txt", manifest["runtime_identity"]["catalog"])
        with open(os.path.join(args.repo_root, "Dockerfile.dockerignore"), "w") as fh:
            fh.write("# Dockerfile-specific file takes precedence\n")
        manifest, _ = dep.derive(args)
        self.assertIn("static/ignored.txt", manifest["runtime_identity"]["catalog"])

    def test_ordered_ignore_exceptions_restore_children_and_literals_are_rooted(self):
        args, _ = self.derive_fixture({"console/ignored.txt": "excluded", "console/keep.txt": "included",
            ".dockerignore": "console\n!console/keep.txt\n!console/index.html\nignored.txt\n"})
        manifest, _ = dep.derive(args)
        self.assertIn("static/keep.txt", manifest["runtime_identity"]["catalog"])
        self.assertNotIn("static/ignored.txt", manifest["runtime_identity"]["catalog"])
        with open(os.path.join(args.repo_root, ".dockerignore"), "w") as fh:
            fh.write("ignored.txt\n")
        manifest, _ = dep.derive(args)
        self.assertIn("static/ignored.txt", manifest["runtime_identity"]["catalog"])
        with open(os.path.join(args.repo_root, ".dockerignore"), "w") as fh:
            fh.write("**/ignored.txt\n")
        manifest, _ = dep.derive(args)
        self.assertNotIn("static/ignored.txt", manifest["runtime_identity"]["catalog"])

    def test_ignored_required_explicit_source_and_unsupported_ignore_fail_closed(self):
        args, _ = self.derive_fixture()
        for pattern in (".github/*\n", "serve.py\n", "console/[ab].txt\n", "console/a**b\n", "console/\\x\n"):
            with self.subTest(pattern=pattern):
                with open(os.path.join(args.repo_root, ".dockerignore"), "w") as fh:
                    fh.write(pattern)
                with self.assertRaises(dep.DeployContractError):
                    dep.derive(args)

    def test_approved_transaction_reuses_nonce_but_rederives_exact_plan(self):
        args, plan = self.approved_fixture()
        with mock.patch.object(dep.secrets, "token_hex", side_effect=AssertionError("must preserve approved nonce")):
            fresh, files = dep.derive(args)
        self.assertEqual(fresh["runtime_identity"], plan["runtime_identity"])
        self.assertEqual(files[dep.RUNTIME_MARKER], plan["files"][dep.RUNTIME_MARKER])
        self.assertEqual(dep.manifest_identity(fresh), args.expected_manifest_sha256)
        self.assertIsNotNone(dep.transaction_options(args, fresh))
        self.assertFalse(os.path.exists(args.transaction_journal))

    def test_approved_plan_tampering_and_live_source_drift_fail_before_effect(self):
        args, plan = self.approved_fixture()
        for change in (lambda p: p["runtime_identity"].update(nonce="e" * 64),
                       lambda p: p["files"]["serve.py"].update(size=0)):
            changed = copy.deepcopy(plan); change(changed)
            self.write_plan(args, changed)
            self.assert_transaction_refused_before_effect(args)
        self.write_plan(args, plan)
        with open(os.path.join(args.repo_root, "serve.py"), "a") as fh:
            fh.write("drift")
        self.assert_transaction_refused_before_effect(args)

    def test_self_consistent_plan_cannot_replace_current_context_or_catalog(self):
        args, plan = self.approved_fixture()
        changes = [("source_repository", "other/repo"), ("target", "SZLHOLDINGS/other"),
            ("source_sha", "e" * 40), ("run_id", 124), ("run_attempt", 3), ("publisher_sha", "f" * 40),
            ("nonce", "bad"), ("run_id", True), ("catalog", {"serve.py": {"size": 1}})]
        for key, value in changes:
            with self.subTest(key=key):
                changed = copy.deepcopy(plan); changed["runtime_identity"][key] = value
                changed["manifest_sha256"] = dep.manifest_identity(changed)
                args.expected_manifest_sha256 = changed["manifest_sha256"]
                self.write_plan(args, changed)
                self.assert_transaction_refused_before_effect(args)

    def test_approved_input_required_bounded_strict_and_not_overwritten(self):
        args, plan = self.approved_fixture()
        path = args.approved_manifest
        args.approved_manifest = ""
        self.assert_transaction_refused_before_effect(args)
        args.approved_manifest = path
        args.manifest_out = path
        self.assert_transaction_refused_before_effect(args)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), plan)
        args.manifest_out = ""
        for body in (b'{"schema":2,"schema":2}', b'{"x":NaN}', b'[]', b'[' * 1500 + b']' * 1500):
            with open(path, "wb") as fh: fh.write(body)
            self.assert_transaction_refused_before_effect(args)
        with open(path, "wb") as fh:
            fh.seek(16 * 1024 * 1024); fh.write(b"x")
        self.assert_transaction_refused_before_effect(args)
        args.runtime_identity = False
        self.assert_transaction_refused_before_effect(args)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX FIFO required")
    def test_approved_fifo_without_writer_is_rejected_without_blocking(self):
        args, _ = self.approved_fixture()
        os.unlink(args.approved_manifest)
        os.mkfifo(args.approved_manifest)
        failures = []
        def attempt():
            try:
                dep.runtime_identity_marker(args)
            except Exception as exc:
                failures.append(exc)
        worker = threading.Thread(target=attempt, daemon=True)
        worker.start(); worker.join(timeout=2)
        self.assertFalse(worker.is_alive(), "approved plan reader blocked on FIFO")
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], dep.DeployContractError)
        self.assertFalse(os.path.exists(args.transaction_journal))

    def test_approved_plan_nonfinite_exponent_is_refused_before_effect(self):
        args, _ = self.approved_fixture()
        with open(args.approved_manifest, "wb") as fh:
            fh.write(b'{"schema":1e999}')
        self.assert_transaction_refused_before_effect(args)

    def test_unknown_copy_semantics_and_wrong_marker_are_rejected(self):
        docker, files = self.fixture()
        for mutation in ["COPY --from=builder /out /app/out\n", "ADD https://x.test/a /app/a\n",
                         "COPY *.py /app/\n", "COPY serve.py /app/../bad\n"]:
            with self.subTest(mutation=mutation), self.assertRaises(dep.DeployContractError):
                dep.runtime_copy_catalog(docker + mutation, files)
        with self.assertRaises(dep.DeployContractError):
            dep.runtime_copy_catalog(docker.replace("COPY .szl-runtime-marker.json /tmp/", "COPY .szl-runtime-marker.json /app/"), files)

    def test_marker_requires_canonical_exact_source_and_workflow_context(self):
        args = types.SimpleNamespace(github_repo="szl-holdings/a11oy", hf_repo="SZLHOLDINGS/a11oy",
                                     require_default_branch_tip=True, source_sha="a" * 40)
        env = {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "RUNTIME_IDENTITY_PUBLISHER_SHA": "c" * 40}
        with mock.patch.dict(os.environ, env):
            marker = dep.runtime_identity_marker(args)
            self.assertEqual(marker["run_id"], 123)
            self.assertEqual(marker["run_attempt"], 2)
            self.assertNotEqual(marker["nonce"], dep.runtime_identity_marker(args)["nonce"])
            args.hf_repo = "SZLHOLDINGS/other"
            with self.assertRaises(dep.DeployContractError):
                dep.runtime_identity_marker(args)
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(dep.DeployContractError):
            dep.runtime_identity_marker(args)

    def test_binding_never_claims_image_hardware_or_execution(self):
        body = dep.runtime_binding({"runtime_identity": {"nonce": "d" * 64}, "hf_commit_oid": "b" * 40})
        self.assertFalse(body["image_attestation"])
        self.assertFalse(body["hardware_attestation"])
        self.assertFalse(body["execution_authority"])
        with self.assertRaises(dep.DeployContractError):
            dep.runtime_binding({"runtime_identity": {}})

    def test_signed_binding_upload_precedes_runtime_wait(self):
        path = os.path.join(_HERE, "..", "workflows", "reusable-hf-deploy.yml")
        with open(path, encoding="utf-8") as fh:
            workflow = fh.read()
        self.assertLess(workflow.index("Publish immutable runtime source binding before readiness"),
                        workflow.index("Attest canonical runtime source binding"))
        self.assertLess(workflow.index("Attest canonical runtime source binding"),
                        workflow.index("Attest exact running commit, bytes, and smoke routes"))
        self.assertIn("hf-runtime-identity-${{ github.run_id }}-${{ github.run_attempt }}", workflow)


class TestRuntimeMarkerCollisions(unittest.TestCase):
    # Reuse fixture builders, not their TestCase, so original tests are not
    # inherited and executed twice.
    fixture = TestAuthenticatedRuntimeBinding.fixture
    derive_fixture = TestAuthenticatedRuntimeBinding.derive_fixture

    def assert_marker_collision_refused(self, dockerfile, extras=None):
        args, _ = self.derive_fixture({**(extras or {}), "Dockerfile": dockerfile})
        with self.assertRaises(dep.DeployContractError):
            dep.derive(args)

    def test_preexisting_marker_directory_is_rejected(self):
        dockerfile, _ = self.fixture()
        self.assert_marker_collision_refused(dockerfile.replace(
            "COPY .szl-runtime-marker.json /tmp/\n",
            "COPY later.html /tmp/.szl-runtime-marker.json/\n"
            "COPY .szl-runtime-marker.json /tmp/\n",
        ))

    def test_later_copy_overwriting_marker_is_rejected(self):
        dockerfile, _ = self.fixture()
        self.assert_marker_collision_refused(
            dockerfile + "COPY later.html /tmp/.szl-runtime-marker.json\n")

    def test_workdir_below_marker_is_rejected(self):
        dockerfile, _ = self.fixture()
        workdir = "WORKDIR /tmp/.szl-runtime-marker.json/x\nWORKDIR /app\n"
        for before in (True, False):
            with self.subTest(before_marker=before):
                modified = (dockerfile.replace(
                    "COPY .szl-runtime-marker.json /tmp/\n",
                    workdir + "COPY .szl-runtime-marker.json /tmp/\n",
                ) if before else dockerfile + workdir)
                self.assert_marker_collision_refused(modified)

    def test_directory_copy_with_marker_basename_is_rejected(self):
        dockerfile, _ = self.fixture()
        self.assert_marker_collision_refused(
            dockerfile + "COPY bundle/ /tmp/\n",
            {"bundle/.szl-runtime-marker.json": "not publisher generated\n"},
        )

    def test_add_to_marker_ancestor_is_rejected(self):
        dockerfile, _ = self.fixture()
        self.assert_marker_collision_refused(
            dockerfile + "ADD payload.tar /tmp/\n",
            {"payload.tar": "opaque archive bytes\n"},
        )

    def test_cross_stage_copy_to_marker_ancestor_is_rejected(self):
        dockerfile, _ = self.fixture()
        self.assert_marker_collision_refused(
            dockerfile + "COPY --from=ignored /out /tmp/\n")

    def test_canonical_combined_tmp_copy_remains_valid(self):
        dockerfile, _ = self.fixture()
        args, _ = self.derive_fixture({
            "Dockerfile": dockerfile.replace(
                "COPY .szl-runtime-marker.json /tmp/\n",
                "COPY requirements-runtime.txt .szl-runtime-marker.json /tmp/\n",
            ),
            "requirements-runtime.txt": "# runtime requirements\n",
        })
        manifest, files = dep.derive(args)
        self.assertIn("requirements-runtime.txt", files)
        self.assertIn(dep.RUNTIME_MARKER, files)
        self.assertNotIn("requirements-runtime.txt", manifest["runtime_identity"]["catalog"])
        self.assertNotIn(dep.RUNTIME_MARKER, manifest["runtime_identity"]["catalog"])


class TestPublisherGeneratedReleaseManifest(unittest.TestCase):
    """a11oy #3770: the publisher replaces only the committed placeholder."""

    PLACEHOLDER = json.dumps({
        "kind": "szl.release-manifest/v1",
        "status": "PLACEHOLDER_UNTIL_CI_GENERATED",
        "release_id": "UNKNOWN",
        "generated_at": "UNKNOWN",
        "source": {"git_commit": "UNKNOWN", "git_ref": "UNKNOWN"},
        "runtime": {
            "served_frontend_sha256": "UNKNOWN",
            "api_contract_sha256": "UNKNOWN",
            "model_identity": "UNKNOWN",
            "deployment_identity": "UNKNOWN",
        },
    }) + "\n"
    REV = "67d60ec577730747055491640cfb91fc4a4b5d25"
    DOCKERFILE = (
        "FROM scratch\n"
        "ARG MODEL_REPO=SZLHOLDINGS/SZL-Khipu-1.5B-GGUF\n"
        f"ARG MODEL_REV={REV}\n"
        "COPY console/ ./static/\n"
        "COPY serve.py .szl-release-manifest.json ./\n"
    )
    SHA = "c" * 40

    def _derive(self, files=None, dockerfile=None, **overrides):
        base = {
            "console/index.html": "<html>served</html>\n",
            "docs/api-contract.md": "# contract\n",
            "serve.py": "pass\n",
            ".szl-release-manifest.json": self.PLACEHOLDER,
        }
        base.update(files or {})
        with tempfile.TemporaryDirectory() as repo_root:
            for rel, content in {"Dockerfile": dockerfile or self.DOCKERFILE, **base}.items():
                if content is None:
                    continue
                path = os.path.join(repo_root, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(content.encode("utf-8"))
            values = dict(
                repo_root=repo_root, dockerfile_path="Dockerfile",
                include_readme=False, readme_path="README.md",
                github_repo="szl-holdings/a11oy", hf_repo="SZLHOLDINGS/a11oy",
                ref=self.SHA, smoke_paths=None, source_revision_file="",
                source_sha=self.SHA, manifest_out="",
                release_manifest_file=".szl-release-manifest.json",
                release_served_artifact="console/index.html",
                release_api_contract="docs/api-contract.md",
                release_model_identity_args="MODEL_REPO@MODEL_REV",
            )
            values.update(overrides)
            return dep.derive(types.SimpleNamespace(**values))

    def test_generated_manifest_replaces_only_placeholder_bytes(self):
        manifest, files = self._derive()
        entry = files[".szl-release-manifest.json"]
        self.assertTrue(entry["generated_release_manifest"])
        doc = json.loads(entry["generated_content_utf8"])
        self.assertEqual(doc["status"], "GENERATED")
        self.assertEqual(doc["source"]["git_commit"], self.SHA)
        self.assertEqual(doc["runtime"]["served_frontend_sha256"],
                         dep.sha256(b"<html>served</html>\n"))
        self.assertEqual(doc["runtime"]["api_contract_sha256"],
                         dep.sha256(b"# contract\n"))
        self.assertEqual(doc["runtime"]["model_identity"],
                         f"SZLHOLDINGS/SZL-Khipu-1.5B-GGUF@{self.REV}")
        self.assertEqual(doc["runtime"]["deployment_identity"],
                         f"SZLHOLDINGS/a11oy@{self.SHA}")
        self.assertEqual(entry["sha256"],
                         dep.sha256(entry["generated_content_utf8"].encode()))
        self.assertEqual(files["serve.py"]["sha256"], dep.sha256(b"pass\n"))
        self.assertNotIn("generated_content_utf8", files["serve.py"])
        rm = manifest["release_manifest"]
        self.assertEqual(rm["path"], ".szl-release-manifest.json")
        self.assertEqual(rm["space_variables"]["SZL_RELEASE_COMMIT"], self.SHA)
        for key, name in dep.RELEASE_RUNTIME_VARIABLES:
            self.assertEqual(rm["space_variables"][name], doc["runtime"][key])
        self.assertEqual(rm["space_variables"]["SZL_RELEASE_ID"], doc["release_id"])

    def test_generation_is_deterministic(self):
        _, a = self._derive()
        _, b = self._derive()
        self.assertEqual(a[".szl-release-manifest.json"]["sha256"],
                         b[".szl-release-manifest.json"]["sha256"])

    def test_without_flag_placeholder_ships_unchanged(self):
        manifest, files = self._derive(release_manifest_file="")
        self.assertNotIn("release_manifest", manifest)
        self.assertEqual(files[".szl-release-manifest.json"]["sha256"],
                         dep.sha256(self.PLACEHOLDER.encode()))

    def test_refuses_non_placeholder_source(self):
        real = self.PLACEHOLDER.replace("PLACEHOLDER_UNTIL_CI_GENERATED", "GENERATED")
        with self.assertRaisesRegex(dep.DeployContractError, "placeholder"):
            self._derive({".szl-release-manifest.json": real})

    def test_refuses_duplicate_keys_and_non_dot_path(self):
        dup = '{"kind":"szl.release-manifest/v1","kind":"x","status":"PLACEHOLDER_UNTIL_CI_GENERATED"}\n'
        with self.assertRaisesRegex(dep.DeployContractError, "duplicate"):
            self._derive({".szl-release-manifest.json": dup})
        with self.assertRaisesRegex(dep.DeployContractError, "leading-dot"):
            self._derive({"release-manifest.json": self.PLACEHOLDER},
                         release_manifest_file="release-manifest.json")

    def test_requires_exact_source_sha(self):
        with self.assertRaisesRegex(dep.DeployContractError, "40-character"):
            self._derive(source_sha="main")

    def test_requires_copy_coverage(self):
        dockerfile = self.DOCKERFILE.replace(" .szl-release-manifest.json", "")
        with self.assertRaisesRegex(dep.DeployContractError, "not covered"):
            self._derive(dockerfile=dockerfile)

    def test_model_identity_must_be_single_immutable_pin(self):
        ambiguous = self.DOCKERFILE + "ARG MODEL_REV=" + "d" * 40 + "\n"
        with self.assertRaisesRegex(dep.DeployContractError, "exactly one"):
            self._derive(dockerfile=ambiguous)
        floating = self.DOCKERFILE.replace(f"ARG MODEL_REV={self.REV}", "ARG MODEL_REV=main")
        with self.assertRaisesRegex(dep.DeployContractError, "immutable"):
            self._derive(dockerfile=floating)
        with self.assertRaisesRegex(dep.DeployContractError, "REPO_ARG@REVISION_ARG"):
            self._derive(release_model_identity_args="MODEL_REPO")

    def test_missing_inputs_fail_closed(self):
        with self.assertRaises(dep.DeployContractError):
            self._derive({"docs/api-contract.md": None})
        with self.assertRaises(dep.DeployContractError):
            self._derive(release_served_artifact="")


if __name__ == "__main__":
    unittest.main(verbosity=2)
