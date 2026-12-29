"""Public inventory admission and deterministic rendering regressions."""
import contextlib
import copy
import csv
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("source_map", ROOT / "scripts/gen_source_map.py")
source_map = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source_map)


class PublicSourceMapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paths = {name: self.root / name for name in ("REG", "MEMBERSHIP", "HF", "COMMENTARY", "OUT")}
        self.membership = {
            "schema": "szl.public-repository-membership/v1",
            "source": "https://api.github.com/orgs/szl-holdings/repos",
            "observed_at": "2026-12-28T12:00:00+00:00",
            "repositories": [{"id": 123, "name": "public-example", "visibility": "public", "private": False}],
        }
        self.row = dict(repo="public-example", archived="no", license="MIT", last_push="2026-12-01", lang="Python", role="docs")
        self.write_membership()
        self.write_rows([self.row])
        self.paths["HF"].write_text(json.dumps({"as_of_utc": "2026-12-01T00:00:00Z", "public": {"models": 1, "datasets": 2, "spaces": 3}}))
        self.paths["COMMENTARY"].write_text("Dated commentary.\n")
        self.patcher = patch.multiple(source_map, **self.paths, ROOT=self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def write_membership(self):
        self.paths["MEMBERSHIP"].write_text(json.dumps(self.membership))

    def write_rows(self, rows):
        with self.paths["REG"].open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(self.row))
            writer.writeheader()
            writer.writerows(rows)

    def rejected(self):
        with self.assertRaises(SystemExit) as failure:
            source_map.render()
        self.assertNotIn("sensitive-example", str(failure.exception))

    def test_valid_public_member_and_dated_subset(self):
        rendered = source_map.render()
        self.assertIn("registry subset: 1 public repositories", rendered)
        self.assertIn("2026-12-28T12:00:00+00:00", rendered)
        self.assertEqual(rendered, source_map.render())

    def test_unknown_repository_cannot_render(self):
        self.write_rows([{**self.row, "repo": "sensitive-example"}])
        self.rejected()

    def test_private_or_unknown_visibility_cannot_render(self):
        for visibility in ("private", "internal", "unknown", "", None):
            with self.subTest(visibility=visibility):
                self.membership["repositories"][0]["visibility"] = visibility
                self.write_membership()
                self.rejected()

    def test_private_boolean_is_required(self):
        for private in (True, "false", 0, None):
            with self.subTest(private=private):
                self.membership["repositories"][0]["private"] = private
                self.write_membership()
                self.rejected()

    def test_membership_evidence_missing_or_invalid(self):
        for content in ("{}", "not json", "[]", '{"schema":"a","schema":"b"}'):
            with self.subTest(content=content):
                self.paths["MEMBERSHIP"].write_text(content)
                self.rejected()
        self.paths["MEMBERSHIP"].unlink()
        self.rejected()

    def test_source_and_timestamp_are_required(self):
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        for key, value in (("source", "https://example.invalid"), ("observed_at", "2026-12-28"), ("observed_at", future), ("schema", "unknown")):
            with self.subTest(key=key):
                original = self.membership[key]
                self.membership[key] = value
                self.write_membership()
                self.rejected()
                self.membership[key] = original

    def test_duplicate_membership_case_insensitive(self):
        duplicate = copy.deepcopy(self.membership["repositories"][0])
        duplicate["name"] = duplicate["name"].upper()
        self.membership["repositories"].append(duplicate)
        self.write_membership()
        self.rejected()

    def test_unsafe_repository_name_even_if_listed(self):
        for name in ("../sensitive-example", "[sensitive-example]", "..", "."):
            with self.subTest(name=name):
                self.membership["repositories"][0]["name"] = name
                self.write_membership()
                self.write_rows([{**self.row, "repo": name}])
                self.rejected()

    def test_duplicate_registry_rows(self):
        self.write_rows([self.row, self.row])
        self.rejected()

    def test_empty_registry(self):
        self.write_rows([])
        self.rejected()

    def test_invalid_member_id_or_record(self):
        member = copy.deepcopy(self.membership["repositories"][0])
        for identity in (True, 0, -1, "123", None):
            with self.subTest(identity=identity):
                self.membership["repositories"] = [{**member, "id": identity}]
                self.write_membership()
                self.rejected()
        for members in ([None], ["sensitive-example"], [], [{**member}, {**member, "name": "another"}]):
            with self.subTest(members=members):
                self.membership["repositories"] = members
                self.write_membership()
                self.rejected()

    def test_unknown_role_is_redacted(self):
        self.write_rows([{**self.row, "role": "sensitive-example"}])
        self.rejected()

    def test_registry_shape_and_archive_state(self):
        self.write_rows([{**self.row, "archived": "unknown"}])
        self.rejected()
        self.paths["REG"].write_text("repo,role\npublic-example,docs\n")
        self.rejected()

    def test_metadata_cannot_inject_table_links(self):
        self.write_rows([{**self.row, "lang": "[x](https://invalid)|<img>"}])
        rendered = source_map.render()
        self.assertNotIn("[x](", rendered)
        self.assertNotIn("<img>", rendered)
        self.assertIn("&#124;", rendered)

    def test_commentary_cannot_republish_unknown_link(self):
        for target in ("sensitive-example", "%70ublic-example", "SENSITIVE-EXAMPLE/issues"):
            with self.subTest(target=target):
                self.paths["COMMENTARY"].write_text("[history](https://github.com/szl-holdings/" + target + ")")
                self.rejected()

    def test_public_commentary_link_is_retained(self):
        self.paths["COMMENTARY"].write_text("[history](https://github.com/szl-holdings/public-example/issues)")
        self.assertIn("public-example/issues", source_map.render())

    def test_check_reports_stale_content(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(source_map.main(["--check"]), 1)
            self.assertEqual(source_map.main([]), 0)
            self.assertEqual(source_map.main(["--check"]), 0)

    def test_invalid_membership_does_not_overwrite_output(self):
        self.paths["OUT"].write_text("existing document")
        self.write_rows([{**self.row, "repo": "sensitive-example"}])
        with self.assertRaises(SystemExit):
            source_map.main([])
        self.assertEqual(self.paths["OUT"].read_text(), "existing document")


if __name__ == "__main__":
    unittest.main()
