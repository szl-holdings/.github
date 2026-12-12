"""Classifier tests for the ATTIC tombstone index (LAP157).

Stdlib only and offline: analyse() is a pure function over the repository
dictionaries that fetch_repos() returns, so the empty-by-design class can be
pinned without a live API call.

Run: python3 -I -P tests/test_build_attic_index.py -v
"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_attic_index.py"

SPACE_WRAPPER = (
    "Backing repo for HF Space SZLHOLDINGS/truth-router "
    "(szl-holdings estate alignment, LAP133 fire)"
)


def load_module():
    spec = importlib.util.spec_from_file_location("build_attic_index", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make(name, description="", archived=False, disk_usage=0, language="Python"):
    return {
        "name": name,
        "description": description,
        "isArchived": archived,
        "isPrivate": False,
        "url": "https://github.com/szl-holdings/" + name,
        "pushedAt": "2026-12-07T00:00:00Z",
        "primaryLanguage": {"name": language} if language else None,
        "diskUsage": disk_usage,
    }


class AtticReservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.attic = load_module()

    def test_zero_byte_space_wrapper_is_a_reservation_not_unknown(self):
        analysis = self.attic.analyse(
            [make("truth-router", SPACE_WRAPPER, archived=True)]
        )
        self.assertEqual(
            [name for name, _space, _repo in analysis["reservations"]],
            ["truth-router"],
        )
        self.assertEqual(analysis["reservations"][0][1], "truth-router")
        self.assertEqual(analysis["unknown"], [])

    def test_zero_byte_reservation_without_pointer_is_still_not_unknown(self):
        analysis = self.attic.analyse([make("empty-thing", "", archived=True)])
        self.assertEqual(analysis["unknown"], [])
        self.assertEqual(analysis["reservations"][0][1], "")
        rendered = self.attic.render(analysis)
        self.assertIn("## Empty by design", rendered)
        self.assertIn("undeclared", rendered)

    def test_archived_repo_with_content_stays_unknown(self):
        analysis = self.attic.analyse(
            [make("old-work", "", archived=True, disk_usage=512)]
        )
        self.assertEqual(
            [name for name, _repo in analysis["unknown"]], ["old-work"]
        )
        self.assertEqual(analysis["reservations"], [])

    def test_canonical_pointer_wins_over_empty_by_design(self):
        description = "Old work. Canonical: https://github.com/szl-holdings/a11oy"
        analysis = self.attic.analyse(
            [
                make("old-work", description, archived=True),
                make("a11oy", "", archived=False, disk_usage=59000),
            ]
        )
        self.assertEqual(
            [name for name, _target, _repo in analysis["mapped"]], ["old-work"]
        )
        self.assertEqual(analysis["reservations"], [])

    def test_terminal_by_design_wins_over_empty_by_design(self):
        analysis = self.attic.analyse([make("warhacker-demo", "", archived=True)])
        self.assertEqual(
            [name for name, _reason, _repo in analysis["terminal"]],
            ["warhacker-demo"],
        )
        self.assertEqual(analysis["reservations"], [])

    def test_active_empty_repository_is_not_a_tombstone(self):
        analysis = self.attic.analyse([make("brand-new", "Fresh scaffold", archived=False)])
        for bucket in ("mapped", "terminal", "reservations", "unknown"):
            self.assertEqual(analysis[bucket], [])

    def test_render_counts_reservations_and_links_the_space(self):
        analysis = self.attic.analyse(
            [make("truth-router", SPACE_WRAPPER, archived=True)]
        )
        rendered = self.attic.render(analysis)
        self.assertIn(
            "| Tombstones empty by design (name reservations) | 1 |", rendered
        )
        self.assertIn(
            "https://huggingface.co/spaces/SZLHOLDINGS/truth-router", rendered
        )


if __name__ == "__main__":
    unittest.main()
