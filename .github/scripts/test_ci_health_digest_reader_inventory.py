#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ci_health_digest_http as http


def repositories(count: int, private: int = 3):
    return tuple(
        {
            "name": f"repo-{index:03d}",
            "full_name": f"szl-holdings/repo-{index:03d}",
            "default_branch": "main",
            "archived": False,
            "private": index >= count - private,
            "visibility": "private" if index >= count - private else "public",
        }
        for index in range(count)
    )


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.empty = {env: "" for _, _, env in http.CANDIDATE_ENVIRONMENT}

    def test_exact_authoritative_total(self):
        estate = repositories(123)
        with patch.dict(os.environ, {"ORG_REPOSITORY_FLOOR": "123"}, clear=False), patch.object(
            http, "request_json", return_value=(200, {"public_repos": 120, "total_private_repos": 3})
        ):
            result = http.validate_authoritative_inventory("token", estate)
        self.assertEqual(result["repository_count"], 123)
        self.assertTrue(result["inventory_match"])

    def test_partial_inventory_is_rejected(self):
        estate = repositories(122, private=2)
        with patch.dict(os.environ, {"ORG_REPOSITORY_FLOOR": "123"}, clear=False), patch.object(
            http, "request_json", return_value=(200, {"public_repos": 120, "total_private_repos": 3})
        ):
            with self.assertRaisesRegex(http.DigestError, "listed=122 authoritative=123"):
                http.validate_authoritative_inventory("token", estate)

    def test_owned_private_count_is_authoritative_when_both_present(self):
        # /orgs/{org}/repos?type=all lists organization-OWNED repositories, so
        # owned_private_repos is the authority even when total_private_repos
        # (which also counts shared-in repositories) disagrees. The 2026-12-23
        # digest permanently rejected every configured reader because it
        # preferred total_private_repos (33) over owned_private_repos (36).
        estate = repositories(123)
        with patch.dict(os.environ, {"ORG_REPOSITORY_FLOOR": "123"}, clear=False), patch.object(
            http,
            "request_json",
            return_value=(
                200,
                {"public_repos": 120, "owned_private_repos": 3, "total_private_repos": 7},
            ),
        ):
            result = http.validate_authoritative_inventory("token", estate)
        self.assertEqual(result["repository_count"], 123)
        self.assertTrue(result["inventory_match"])

    def test_disagreeing_total_private_count_cannot_be_substituted(self):
        # A credential that lists more private repositories than the org owns
        # must stay rejected against the owned authority.
        estate = repositories(127, private=7)
        with patch.dict(os.environ, {"ORG_REPOSITORY_FLOOR": "123"}, clear=False), patch.object(
            http,
            "request_json",
            return_value=(
                200,
                {"public_repos": 120, "owned_private_repos": 3, "total_private_repos": 7},
            ),
        ):
            with self.assertRaisesRegex(http.DigestError, "listed=127 authoritative=123"):
                http.validate_authoritative_inventory("token", estate)

    def test_total_private_fallback_when_owned_absent(self):
        estate = repositories(123)
        with patch.dict(os.environ, {"ORG_REPOSITORY_FLOOR": "123"}, clear=False), patch.object(
            http, "request_json", return_value=(200, {"public_repos": 120, "total_private_repos": 3})
        ):
            result = http.validate_authoritative_inventory("token", estate)
        self.assertEqual(result["repository_count"], 123)
        self.assertTrue(result["inventory_match"])

    def test_private_listing_must_match_authoritative_private_total(self):
        # Listing length matches the authoritative total but the observed
        # private count does not: the private cross-check must reject.
        estate = repositories(124, private=3)
        with patch.dict(os.environ, {"ORG_REPOSITORY_FLOOR": "123"}, clear=False), patch.object(
            http,
            "request_json",
            return_value=(200, {"public_repos": 120, "owned_private_repos": 4}),
        ):
            with self.assertRaisesRegex(http.DigestError, "private repository listing"):
                http.validate_authoritative_inventory("token", estate)

    def test_stale_first_alias_cannot_mask_valid_second(self):
        estate = repositories(123)
        state = dict(self.empty)
        state.update({"DIGEST_APP_TOKEN": "stale", "ORG_REPO_WORKFLOW_TOKEN": "valid"})

        def inventory(token):
            if token == "stale":
                raise http.ApiError(operation="inventory", status=401, detail_class="unauthenticated")
            return estate

        with patch.dict(os.environ, state, clear=False), patch.object(
            http, "list_repositories", side_effect=inventory
        ), patch.object(http, "request_json", return_value=(200, {"workflows": []})):
            selected = http.select_reader()
        self.assertEqual(selected.credential_name, "ORG_REPO_WORKFLOW_TOKEN")
        self.assertEqual(selected.attempts[0]["failure_class"], "unauthenticated")
        self.assertNotIn("stale", repr(selected))
        self.assertNotIn("valid", repr(selected))

    def test_duplicate_secret_values_are_probed_once(self):
        state = dict(self.empty)
        state.update({"ORG_REPO_WORKFLOW_TOKEN": "same", "SZL_GITHUB_TOKEN": "same"})
        calls = []
        def inventory(token):
            calls.append(token)
            raise http.DigestError("rejected")
        with patch.dict(os.environ, state, clear=False), patch.object(http, "list_repositories", side_effect=inventory):
            with self.assertRaises(http.ReaderSelectionError):
                http.select_reader()
        self.assertEqual(calls, ["same"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
