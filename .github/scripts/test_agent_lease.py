#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline: every lease store here is a local bare repository in a temp dir."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import tempfile
import unittest

import agent_lease as lease

T0 = datetime(2026, 12, 28, 22, 0, tzinfo=timezone.utc)


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


class AgentLeaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.remote = str(root / "store.git")
        git("init", "-q", "--bare", self.remote)
        self.a, self.b = str(root / "a"), str(root / "b")
        git("init", "-q", self.a)
        git("init", "-q", self.b)

    def claim(self, store, task="T-1", writer="session-a", now=T0, **kw):
        args = dict(repo="szl-command-center", branch="claude/x", task=task, writer=writer,
                    host="forever-home", ttl_minutes=60, now=now)
        args.update(kw)
        return lease.claim(store, self.remote, **args)

    def test_ref_naming_and_validation(self):
        self.assertEqual(lease.ref_for("a11oy", "claude/dreamy-bohr"),
                         "refs/leases/a11oy/claude--dreamy-bohr")
        for repo, branch in (("../x", "main"), ("a", "../main"), ("a", "x//y"), ("a", "x--y"),
                             ("a", "x.lock"), ("a b", "main"), ("a", "")):
            with self.subTest(repo=repo, branch=branch), self.assertRaises(lease.LeaseError):
                lease.ref_for(repo, branch)

    def test_first_claim_wins_second_is_held(self):
        self.assertEqual(self.claim(self.a)["status"], "CLAIMED")
        with self.assertRaises(lease.LeaseError) as err:
            self.claim(self.b, task="T-2", writer="session-b")
        self.assertEqual(err.exception.code, "HELD")
        self.assertEqual(err.exception.detail["holder"]["writer"], "session-a")

    def test_same_holder_renews(self):
        self.claim(self.a)
        result = self.claim(self.a, now=T0 + timedelta(minutes=30))
        self.assertEqual(result["status"], "RENEWED")
        self.assertEqual(result["lease"]["expires_at"], "2026-12-28T23:30:00Z")

    def test_expired_lease_can_be_taken_over(self):
        self.claim(self.a)
        result = self.claim(self.b, task="T-2", writer="session-b", now=T0 + timedelta(minutes=61))
        self.assertEqual(result["status"], "TOOK_OVER_EXPIRED")
        self.assertEqual(result["previous"]["writer"], "session-a")

    def test_release_only_by_holder(self):
        self.claim(self.a)
        with self.assertRaises(lease.LeaseError) as err:
            lease.release(self.b, self.remote, repo="szl-command-center", branch="claude/x",
                          task="T-2", writer="session-b")
        self.assertEqual(err.exception.code, "NOT_LEASE_HOLDER")
        done = lease.release(self.a, self.remote, repo="szl-command-center", branch="claude/x",
                             task="T-1", writer="session-a")
        self.assertEqual(done["status"], "RELEASED")
        self.assertEqual(self.claim(self.b, task="T-2", writer="session-b")["status"], "CLAIMED")

    def test_reviewer_must_differ_and_ttl_bounded(self):
        for kw, code in ((dict(reviewer="session-a"), "REVIEWER_MUST_DIFFER_FROM_WRITER"),
                         (dict(ttl_minutes=0), "INVALID_TTL"),
                         (dict(ttl_minutes=lease.MAX_TTL_MINUTES + 1), "INVALID_TTL")):
            with self.subTest(kw=kw), self.assertRaises(lease.LeaseError) as err:
                self.claim(self.a, **kw)
            self.assertEqual(err.exception.code, code)

    def test_concurrent_claims_have_exactly_one_winner(self):
        stores = []
        for i in range(8):
            path = str(Path(self.a).parent / f"c{i}")
            git("init", "-q", path)
            stores.append(path)

        def attempt(i):
            try:
                return self.claim(stores[i], task=f"T-{i}", writer=f"session-{i}")["status"]
            except lease.LeaseError as exc:
                return exc.code

        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(attempt, range(8)))
        self.assertEqual(results.count("CLAIMED"), 1, results)
        self.assertTrue(all(r in ("CLAIMED", "HELD", "CLAIM_RACE_RETRY") for r in results), results)

    def test_list_reports_expiry(self):
        self.claim(self.a)
        self.claim(self.a, branch="main", task="T-9")
        rows = lease.list_leases(self.b, self.remote, now=T0 + timedelta(minutes=61))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["expired"] for row in rows))
        self.assertTrue(all(row["signed"] == "UNSIGNED" for row in rows))

    def test_cli_exit_codes(self):
        base = ["--store", self.a, "--remote", self.remote]
        claim = ["claim", "--repo", "a11oy", "--branch", "main", "--task", "T-1",
                 "--writer", "w1", "--host", "laptop"]
        self.assertEqual(lease.main(base + claim), 0)
        other = ["--store", self.b, "--remote", self.remote, "claim", "--repo", "a11oy",
                 "--branch", "main", "--task", "T-2", "--writer", "w2", "--host", "fh"]
        self.assertEqual(lease.main(other), 3)
        self.assertEqual(lease.main(base + ["check", "--repo", "a11oy", "--branch", "main"]), 0)
        self.assertEqual(lease.main(base + ["claim", "--repo", "../x", "--branch", "main",
                                            "--task", "T", "--writer", "w", "--host", "h"]), 2)


if __name__ == "__main__":
    unittest.main()
