#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline: builds throwaway git checkouts in a temp dir."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import workspace_inventory as inv


def git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def checkout(path: Path, origin: str, content: str):
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "remote", "add", "origin", origin)
    (path / "f.txt").write_text(content)
    git(path, "add", ".")
    git(path, "-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-qm", content)


class WorkspaceInventoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "SZL"
        checkout(self.root / "a11oy", "https://x-access-token:SECRET@github.com/szl-holdings/a11oy.git", "1")
        checkout(self.root / "a11oy_pr1", "git@github.com:szl-holdings/a11oy.git", "2")
        checkout(self.root / "ops" / "nested" / "forge", "https://github.com/szl-holdings/szl-forge", "3")
        (self.root / "evidence-20261228").mkdir()
        (self.root / "evidence-20261228" / "r.json").write_text("{}")
        (self.root / "a11oy_pr1" / "dirty.txt").write_text("x")
        checkout(self.root / "bundle-copy", "/tmp/x.bundle", "4")

    def test_census(self):
        report = inv.collect([self.root], "test-host")
        self.assertEqual(report["schema"], inv.SCHEMA)
        self.assertEqual(report["summary"]["checkouts"], 4)
        self.assertEqual(report["summary"]["checkouts_without_github_origin"], 1)
        self.assertNotIn("/tmp/x.bundle", report["duplicate_checkouts"])
        self.assertEqual(report["summary"]["dirty_checkouts"], 1)
        # No remote-tracking refs exist, so every local commit counts as unpushed.
        self.assertEqual(report["summary"]["checkouts_with_unpushed_commits"], 4)
        self.assertEqual(report["summary"]["folders"], 2)
        dup = report["duplicate_checkouts"]["szl-holdings/a11oy"]
        self.assertEqual((dup["checkouts"], dup["distinct_heads"], dup["dirty_checkouts"]), (2, 2, 1))
        repos = {r.get("repo") for r in report["entries"] if r["kind"] == "checkout"}
        self.assertIn("szl-holdings/szl-forge", repos)

    def test_credentials_never_reported(self):
        report = inv.collect([self.root], "test-host")
        self.assertNotIn("SECRET", str(report))
        self.assertNotIn("x-access-token", str(report))

    def test_read_only(self):
        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*")
                        if ".git" not in p.parts)
        inv.collect([self.root], "test-host")
        after = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*")
                       if ".git" not in p.parts)
        self.assertEqual(before, after)

    def test_slug(self):
        for url, slug in (("https://github.com/szl-holdings/x.git", "szl-holdings/x"),
                          ("git@github.com:szl-holdings/x", "szl-holdings/x"),
                          ("/local/bundle.bundle", "/local/bundle.bundle"), (None, None)):
            self.assertEqual(inv.repo_slug(url), slug)


if __name__ == "__main__":
    unittest.main()
