"""Exercise exact source verification against real temporary Git repositories."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location("hf_org_card_source", Path(__file__).with_name("hf_org_card_source.py"))
source = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(source)


class SourceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.git("init", "-q")
        self.paths = ["assets/index.html", ".github/scripts/generator.py", "manifest.json"]
        for path, body in zip(self.paths, (b"<main>public</main>\n", b"print('collector')\n", b'{"files":[]}\n')):
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        self.git("add", "--", *self.paths)
        self.commit()
        self.sha = self.git("rev-parse", "HEAD").decode().strip()

    def git(self, *arguments):
        return subprocess.run(["git", "-C", str(self.root), *arguments], check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=10).stdout

    def commit(self):
        self.git("-c", "user.name=Source contract tests", "-c", "user.email=source-tests@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")

    def test_exact_files_return_verified_hashes(self):
        hashes = source.assert_source_files(self.root, self.sha, self.paths)
        self.assertEqual(hashes, {path: hashlib.sha256((self.root / path).read_bytes()).hexdigest() for path in self.paths})

    def test_dirty_static_asset_is_rejected_without_reset(self):
        target = self.root / self.paths[0]
        target.write_text("<main>changed</main>\n")
        with self.assertRaisesRegex(source.SourceError, "bytes differ"):
            source.assert_source_files(self.root, self.sha, self.paths)
        self.assertEqual(target.read_text(), "<main>changed</main>\n")

    def test_dirty_generator_with_same_size_is_rejected(self):
        target = self.root / self.paths[1]
        target.write_bytes(target.read_bytes().replace(b"collector", b"modified!"))
        with self.assertRaisesRegex(source.SourceError, "bytes differ"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_untracked_file_is_rejected_even_when_bytes_match_another(self):
        (self.root / "untracked.html").write_bytes((self.root / self.paths[0]).read_bytes())
        with self.assertRaisesRegex(source.SourceError, "not tracked"):
            source.assert_source_files(self.root, self.sha, ["untracked.html"])

    def test_staged_changes_are_rejected(self):
        (self.root / self.paths[2]).write_text('{"modified":true}\n')
        self.git("add", "--", self.paths[2])
        with self.assertRaisesRegex(source.SourceError, "bytes differ"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_wrong_head_is_rejected(self):
        with self.assertRaisesRegex(source.SourceError, "HEAD"):
            source.assert_source_files(self.root, "a" * 40, self.paths)

    def test_prior_commit_cannot_be_passed_after_head_moves(self):
        (self.root / "new.txt").write_text("new")
        self.git("add", "new.txt")
        self.commit()
        with self.assertRaisesRegex(source.SourceError, "HEAD"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_missing_worktree_file_is_rejected(self):
        (self.root / self.paths[0]).unlink()
        with self.assertRaisesRegex(source.SourceError, "missing"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_leaf_symlink_is_rejected(self):
        target = self.root / self.paths[0]
        target.unlink()
        target.symlink_to(self.root / "manifest.json")
        with self.assertRaisesRegex(source.SourceError, "symlinked"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_parent_symlink_is_rejected(self):
        (self.root / "assets").rename(self.root / "elsewhere")
        (self.root / "assets").symlink_to(self.root / "elsewhere", target_is_directory=True)
        with self.assertRaisesRegex(source.SourceError, "symlinked"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_publisher_checks_declared_source_before_resolving_symlink(self):
        """A committed alternate blob cannot conceal a dirty declared source."""
        publisher_spec = importlib.util.spec_from_file_location(
            "hf_org_card_autopublish_source_regression",
            Path(__file__).with_name("hf_org_card_autopublish.py"),
        )
        publisher = importlib.util.module_from_spec(publisher_spec)
        publisher_spec.loader.exec_module(publisher)
        manifest = self.root / publisher.MANIFEST_PATH
        manifest.parent.mkdir(parents=True, exist_ok=True)
        alternate = self.root / "assets/alternate.html"
        alternate.write_text("<main>different committed contents</main>\n")
        (self.root / "README.md").write_text("---\nsdk: static\napp_file: index.html\n---\nPublic card\n")
        (self.root / ".gitattributes").write_text("*.html text eol=lf\n")
        manifest.write_text(json.dumps({
            "schema": "szl.hf-static-publication/v1",
            "target": {"repo_id": "SZLHOLDINGS/README", "repo_type": "space",
                       "live_base_url": "https://szlholdings-readme.static.hf.space"},
            "source_repository": "szl-holdings/.github",
            "files": [{"source": "assets/index.html", "destination": "index.html"},
                      {"source": "assets/alternate.html", "destination": "alternate.html"},
                      {"source": "README.md", "destination": "README.md"},
                      {"source": ".gitattributes", "destination": ".gitattributes"}],
            "smoke": {"path": "/index.html", "required_marker": "public"},
        }))
        self.git("add", "--", publisher.MANIFEST_PATH, "assets/alternate.html", "README.md", ".gitattributes")
        self.commit()
        head = self.git("rev-parse", "HEAD").decode().strip()
        controls = (publisher.MANIFEST_PATH, ".github/scripts/generator.py")
        with mock.patch.object(publisher, "CONTROL_SOURCE_PATHS", controls):
            _, clean_files = publisher.deploy.load_contract(self.root, manifest)
            verified = publisher.verify_reviewed_sources(self.root, manifest, head, clean_files)
            self.assertEqual(verified["assets/index.html"], hashlib.sha256((self.root / "assets/index.html").read_bytes()).hexdigest())
            declared = self.root / "assets/index.html"
            declared.unlink()
            declared.symlink_to("alternate.html")
            # load_contract resolves the alias; only checking its resulting
            # PublicationFile.source would accept the alternate committed file.
            _, aliased_files = publisher.deploy.load_contract(self.root, manifest)
            self.assertEqual(next(item.source for item in aliased_files if item.destination == "index.html"), alternate)
            with self.assertRaisesRegex(publisher.source.SourceError, "symlinked"):
                publisher.verify_reviewed_sources(self.root, manifest, head, aliased_files)

    def test_committed_symlink_is_rejected_even_if_worktree_replaced_with_regular(self):
        link = self.root / "source-link"
        link.symlink_to("manifest.json")
        self.git("add", "source-link")
        self.commit()
        head = self.git("rev-parse", "HEAD").decode().strip()
        link.unlink()
        link.write_text("manifest.json")
        with self.assertRaisesRegex(source.SourceError, "committed source path"):
            source.assert_source_files(self.root, head, ["source-link"])

    def test_worktree_directory_cannot_substitute_for_regular_file(self):
        path = self.root / self.paths[0]
        path.unlink()
        path.mkdir()
        with self.assertRaises(source.SourceError):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_unsafe_paths_are_rejected(self):
        for path in ("../outside", "/etc/passwd", "assets/../manifest.json", "assets//index.html", "./manifest.json",
                     "assets\\index.html", ".git/config", "manifest.json\x00ignored", "assets/*"):
            with self.subTest(path=path), self.assertRaisesRegex(source.SourceError, "unsafe"):
                source.assert_source_files(self.root, self.sha, [path])

    def test_duplicate_and_empty_inputs_are_rejected(self):
        for paths in ([], ["manifest.json", "manifest.json"]):
            with self.assertRaises(source.SourceError):
                source.assert_source_files(self.root, self.sha, paths)

    def test_nonexact_revision_strings_are_rejected(self):
        for revision in ("HEAD", self.sha[:12], "../HEAD", "G" * 40):
            with self.assertRaisesRegex(source.SourceError, "exact lowercase"):
                source.assert_source_files(self.root, revision, self.paths)

    def test_committed_file_size_limit_is_checked_before_git_show(self):
        with mock.patch.object(source, "MAX_FILE_BYTES", 3), self.assertRaisesRegex(source.SourceError, "byte limit"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_dirty_oversized_worktree_is_rejected(self):
        (self.root / self.paths[0]).write_bytes(b"x" * 200)
        with mock.patch.object(source, "MAX_FILE_BYTES", 100), self.assertRaisesRegex(source.SourceError, "byte limit"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_aggregate_input_limit_is_enforced(self):
        with mock.patch.object(source, "MAX_TOTAL_BYTES", 1), self.assertRaisesRegex(source.SourceError, "aggregate"):
            source.assert_source_files(self.root, self.sha, self.paths)

    def test_subdirectory_cannot_be_passed_as_repository_root(self):
        with self.assertRaisesRegex(source.SourceError, "worktree root"):
            source.assert_source_files(self.root / "assets", self.sha, ["index.html"])

    def test_head_change_at_end_is_detected(self):
        original = source._assert_head
        calls = 0
        def changed(root, expected):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise source.SourceError("checked-out HEAD does not match source SHA")
            return original(root, expected)
        with mock.patch.object(source, "_assert_head", side_effect=changed), self.assertRaisesRegex(source.SourceError, "HEAD"):
            source.assert_source_files(self.root, self.sha, self.paths)


if __name__ == "__main__":
    unittest.main()
