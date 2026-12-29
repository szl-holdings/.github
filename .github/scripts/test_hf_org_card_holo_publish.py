"""Offline admission and byte-binding checks for the sole Holo data overlay."""

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import hf_org_card_holo as holo
import hf_static_space_deploy as deploy


REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 26, 23, 50, tzinfo=timezone.utc)
START = "2026-12-26T23:49:00Z"
END = "2026-12-26T23:49:04Z"
OLD = "2026-12-15T03:49:46Z"


def fixture():
    def inventory():
        return {"status": "ok", "fetched_at": START, "attempted_at": START,
                "scope": "public", "inventory_complete": True, "public_count": 0, "items": []}
    domains = {key: 0 for key in holo.DOMAIN_TAGS}
    domains.update(python=1, uncovered=0)
    return {
        "schema": holo.SCHEMA, "collector": holo.COLLECTOR,
        "generated_at": START, "generated_at_end": END, "collector_seconds": 4, "request_count": 7,
        "hf": {"collector": holo.COLLECTOR, "scope": holo.SCOPE, "status": "ok", "fetched_at": START,
               "groups": {name: inventory() for name in holo.HF_GROUPS}},
        "github": {**inventory(), "collector": holo.COLLECTOR, "scope": holo.SCOPE,
                   "public_count": 1, "public_active": 1, "public_archived": 0, "domains": domains,
                   "classification_rule": "Public metadata", "classification_fetched_at": OLD,
                   "quartet_audit": {"status": "unavailable", "fetched_at": None, "passes_expected": 10},
                   "items": [{"id": ".github", "url": "https://github.com/szl-holdings/.github", "archived": False,
                              "tags": ["python"], "group": "python", "classification_fetched_at": OLD}]},
        "pypi": {"status": "ok", "fetched_at": END, "attempted_at": START, "inventory_complete": True,
                 "packages": [{"name": "example-package", "url": "https://pypi.org/project/example-package/",
                               "org": "szl-holdings", "verified_org": True, "fetched_at": START,
                               "stats_fetched_at": START, "dl_last_day": 1, "dl_last_week": 2,
                               "dl_last_month": 3, "daily": []}]},
        "flags": {"fetched_at": START, "governance": [],
                  "readiness": {"status": "ok", "fetched_at": START, "ready": False,
                                "ready_tiles": [], "blocked_tiles": [], "service_blockers": []},
                  "front_door_claims": {"status": "ok", "fetched_at": START, "claims": {"status": "NOT_INFERRED"}},
                  "platform_feature_flags": {"status": "unavailable", "fetched_at": None, "flags": []}},
        "cloudflare": {"status": "unavailable", "fetched_at": None, "zones": {}},
    }


def unavailable_fixture():
    document = fixture()
    for group in document["hf"]["groups"].values():
        group.update(status="error", fetched_at=OLD, error="HTTP_503", inventory_complete=False, public_count=None, items=[])
    document["hf"].update(status="error", fetched_at=OLD)
    document["github"].update(status="error", fetched_at=OLD, error="HTTP_503", inventory_complete=False,
                              public_count=None, public_active=None, public_archived=None, domains={}, items=[])
    document["pypi"].update(status="error", fetched_at=OLD, error="HTTP_503", inventory_complete=False, packages=[])
    for key in ("readiness", "front_door_claims"):
        document["flags"][key] = {"status": "error", "fetched_at": OLD, "attempted_at": START, "error": "HTTP_503"}
    document["flags"]["front_door_claims"]["claims"] = {}
    return document


class HoloPublicationOverlayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        self.root = self.workspace / "repo"
        self.root.mkdir()
        generator = self.root / holo.GENERATOR_PATH
        generator.parent.mkdir(parents=True)
        generator.write_text("# reviewed collector fixture\n", encoding="utf-8")
        self.digests = {holo.GENERATOR_PATH: deploy.sha256_bytes(generator.read_bytes())}
        baseline = self.root / holo.BASELINE_PATH
        baseline.parent.mkdir(parents=True)
        baseline.write_text('{"historical_baseline":true}\n', encoding="utf-8")
        index = self.root / "index.html"
        index.write_text("<h1>Reviewed front door</h1>\n", encoding="utf-8")
        self.files = [deploy.PublicationFile(index, "index.html", deploy.sha256_bytes(index.read_bytes()), index.stat().st_size),
                      deploy.PublicationFile(baseline, holo.DESTINATION, deploy.sha256_bytes(baseline.read_bytes()), baseline.stat().st_size)]
        self.snapshot = self.workspace / "observation.json"

    def apply(self, document=None, **overrides):
        self.snapshot.write_text(json.dumps(fixture() if document is None else document, allow_nan=False), encoding="utf-8")
        arguments = dict(repo_root=self.root, files=self.files, snapshot_path=self.snapshot,
                         source_sha="a" * 40, source_digests=self.digests, now=NOW)
        arguments.update(overrides)
        return holo.apply_snapshot(**arguments)

    def raw_apply(self, raw):
        self.snapshot.write_bytes(raw)
        return holo.apply_snapshot(repo_root=self.root, files=self.files, snapshot_path=self.snapshot,
                                   source_sha="a" * 40, source_digests=self.digests, now=NOW)

    def test_success_replaces_only_data_and_binds_exact_provenance(self):
        original = [item.source.read_bytes() for item in self.files]
        files, provenance = self.apply()
        self.assertIs(files[0], self.files[0])
        self.assertEqual(len(files), len(self.files))
        self.assertEqual(files[1].destination, "holo/data.json")
        self.assertEqual(files[1].source, self.snapshot)
        self.assertEqual([item.source.read_bytes() for item in self.files], original)
        self.assertEqual(provenance["kind"], "generated_public_observation")
        self.assertEqual(provenance["source_code_revision"], "a" * 40)
        self.assertEqual(provenance["generator"], {"path": holo.GENERATOR_PATH, "sha256": self.digests[holo.GENERATOR_PATH]})
        self.assertEqual(provenance["baseline"]["sha256"], self.files[1].sha256)
        self.assertEqual(provenance["output"], {"path": holo.DESTINATION, "sha256": deploy.sha256_bytes(self.snapshot.read_bytes()), "size": self.snapshot.stat().st_size})
        self.assertEqual(provenance["source_observations"]["github"]["public_count"], 1)
        self.assertNotIn("items", provenance["source_observations"]["github"])

    def test_error_document_keeps_old_observations_and_unknown_counts(self):
        files, provenance = self.apply(unavailable_fixture())
        document = json.loads(files[1].source.read_text())
        self.assertEqual(document["github"]["items"], [])
        self.assertIsNone(document["github"]["public_count"])
        self.assertEqual(document["pypi"]["packages"], [])
        self.assertEqual(provenance["source_observations"]["github"]["fetched_at"], OLD)
        self.assertEqual(provenance["source_observations"]["github"]["attempted_at"], START)

    def test_partial_fresh_public_inventory_is_accepted(self):
        document = fixture()
        document["github"].update(status="partial", inventory_complete=False)
        document["pypi"].update(status="partial", inventory_complete=False)
        group = document["hf"]["groups"]["models"]
        group.update(status="partial", inventory_complete=False, public_count=1, items=[{"id": "SZLHOLDINGS/example"}])
        document["hf"]["status"] = "partial"
        files, _ = self.apply(document)
        self.assertEqual(json.loads(files[1].source.read_text())["github"]["public_count"], 1)

    def test_collection_window_rejects_future_stale_reversed_and_invalid_dates(self):
        for key, value in [("generated_at", "2026-12-26T23:51:00Z"), ("generated_at_end", "2026-12-26T23:51:00Z"),
                           ("generated_at", "2026-12-26T23:34:59Z"), ("generated_at_end", "2026-12-26T23:48:00Z"),
                           ("generated_at", "2026-02-31T23:49:00Z"), ("generated_at", "2026-12-26T23:49:00")]:
            with self.subTest(key=key, value=value):
                document = fixture()
                document[key] = value
                with self.assertRaises(deploy.ContractError):
                    self.apply(document)

    def test_collection_age_boundary_and_timezone_aware_clock(self):
        self.apply(now=datetime.fromisoformat(START.replace("Z", "+00:00")) + timedelta(minutes=15))
        with self.assertRaises(deploy.ContractError):
            self.apply(now=datetime.fromisoformat(START.replace("Z", "+00:00")) + timedelta(minutes=15, microseconds=1))
        with self.assertRaises(deploy.ContractError):
            self.apply(now=NOW.replace(tzinfo=None))

    def test_success_cannot_relabel_old_or_future_source_observations(self):
        for value in (OLD, "2026-12-26T23:49:05Z", None):
            with self.subTest(value=value):
                document = fixture()
                document["github"]["fetched_at"] = value
                with self.assertRaises(deploy.ContractError):
                    self.apply(document)

    def test_failure_requires_current_attempt_and_empty_inventory(self):
        for field, value in [("attempted_at", OLD), ("public_count", 0), ("public_active", 0),
                             ("items", [{"id": "cached-private-risk"}])]:
            with self.subTest(field=field):
                document = unavailable_fixture()
                document["github"][field] = value
                with self.assertRaises(deploy.ContractError):
                    self.apply(document)

    def test_strict_json_rejects_duplicates_nonfinite_and_malformed_documents(self):
        for raw in (b'{"schema":1,"schema":2}', b'{"nested":{"id":1,"id":2}}', b'{"x":NaN}',
                    b'{"x":Infinity}', b'{"x":-Infinity}', b'[]', b'null', b'{', b'\xff'):
            with self.subTest(raw=raw), self.assertRaises(deploy.ContractError):
                self.raw_apply(raw)
        document = json.dumps(fixture()).replace('"collector_seconds": 4', '"collector_seconds": 1e999')
        with self.assertRaises(deploy.ContractError):
            self.raw_apply(document.encode())

    def test_explicit_nonpublic_flags_are_refused_at_any_depth(self):
        for flags in ({"private": True}, {"private": "false"}, {"visibility": "internal"}, {"visibility": "private"}):
            with self.subTest(flags=flags):
                document = fixture()
                document["github"]["items"][0].update(flags)
                with self.assertRaises(deploy.ContractError):
                    self.apply(document)

    def test_scoped_ids_urls_duplicates_and_honest_counts(self):
        mutations = [
            lambda d: d["hf"]["groups"]["models"].update(public_count=1, items=[{"id": "OTHER/private"}]),
            lambda d: d["github"]["items"][0].update(id="../escape"),
            lambda d: d["github"]["items"][0].update(url="https://github.com/OTHER/.github"),
            lambda d: d["github"].update(public_count=True),
            lambda d: d["github"].update(public_archived=1),
            lambda d: d["github"]["domains"].update(python=99),
            lambda d: d["pypi"]["packages"][0].update(org="OTHER"),
            lambda d: d["pypi"]["packages"][0].update(verified_org=False),
            lambda d: d["pypi"]["packages"][0].update(url="javascript:alert(1)"),
        ]
        for mutate in mutations:
            document = fixture()
            mutate(document)
            with self.subTest(document=document), self.assertRaises(deploy.ContractError):
                self.apply(document)

    def test_required_blocks_schema_collector_and_groups_fail_closed(self):
        for field in ("hf", "github", "pypi", "flags", "cloudflare"):
            document = fixture()
            del document[field]
            with self.subTest(field=field), self.assertRaises(deploy.ContractError):
                self.apply(document)
        for key, value in (("schema", "other"), ("collector", "other.py")):
            document = fixture()
            document[key] = value
            with self.assertRaises(deploy.ContractError):
                self.apply(document)
        document = fixture()
        del document["hf"]["groups"]["kernels"]
        with self.assertRaises(deploy.ContractError):
            self.apply(document)

    def test_unobserved_readiness_cloudflare_and_audit_cannot_claim_success(self):
        mutations = [lambda d: d["cloudflare"].update(status="ok"),
                     lambda d: d["github"]["quartet_audit"].update(status="ok", receipts_all_ok=10),
                     lambda d: d["flags"]["platform_feature_flags"].update(status="ok", flags=[{"key": "enabled"}])]
        for mutate in mutations:
            document = fixture()
            mutate(document)
            with self.assertRaises(deploy.ContractError):
                self.apply(document)
        document = unavailable_fixture()
        document["flags"]["readiness"]["ready"] = True
        with self.assertRaises(deploy.ContractError):
            self.apply(document)

    def test_only_canonical_data_destination_can_be_replaced(self):
        with self.assertRaises(deploy.ContractError):
            self.apply(files=self.files[:1])
        with self.assertRaises(deploy.ContractError):
            self.apply(files=self.files + [self.files[1]])
        wrong = deploy.PublicationFile(self.files[0].source, holo.DESTINATION, self.files[0].sha256, self.files[0].size)
        with self.assertRaises(deploy.ContractError):
            self.apply(files=[wrong])
        with self.assertRaises(deploy.ContractError):
            self.apply(snapshot_path=self.files[0].source)

    def test_snapshot_must_be_bounded_regular_and_not_symlinked(self):
        self.apply()
        link = self.workspace / "link.json"
        link.symlink_to(self.snapshot)
        with self.assertRaises(deploy.ContractError):
            self.apply(snapshot_path=link)
        parent_link = self.workspace / "linked-parent"
        parent_link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(deploy.ContractError):
            self.apply(snapshot_path=parent_link / "index.html")
        with self.assertRaises(deploy.ContractError):
            self.apply(snapshot_path=self.workspace)
        large = self.workspace / "large.json"
        with large.open("wb") as stream:
            stream.truncate(holo.MAX_SNAPSHOT_BYTES + 1)
        with self.assertRaises(deploy.ContractError):
            self.apply(snapshot_path=large)

    def test_source_revision_generator_and_baseline_drift_are_refused(self):
        for revision in ("main", "A" * 40, "a" * 39):
            with self.assertRaises(deploy.ContractError):
                self.apply(source_sha=revision)
        with self.assertRaises(deploy.ContractError):
            self.apply(source_digests={})
        with self.assertRaises(deploy.ContractError):
            self.apply(source_digests={holo.GENERATOR_PATH: "b" * 64})
        self.files[1].source.write_text("changed baseline", encoding="utf-8")
        with self.assertRaises(deploy.ContractError):
            self.apply()

    def test_materializer_refuses_snapshot_mutation_after_overlay(self):
        files, _ = self.apply()
        self.snapshot.write_text("changed after admission", encoding="utf-8")
        with self.assertRaisesRegex(deploy.ContractError, "source changed after manifest validation"):
            deploy.materialize(self.workspace / "output", files, {})

    def test_success_and_error_materialized_json_pass_actual_frontend_validator(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node.js is required for the publication/frontend contract")
        module = REPO_ROOT / "huggingface/org-card/holo/snapshot.mjs"
        code = "import {readFileSync} from 'node:fs'; const {validateSnapshot}=await import(process.argv[1]); validateSnapshot(JSON.parse(readFileSync(process.argv[2],'utf8')));"
        for index, document in enumerate((fixture(), unavailable_fixture())):
            with self.subTest(status=document["github"]["status"]):
                files, _ = self.apply(document)
                output = self.workspace / ("published-" + str(index))
                deploy.materialize(output, files, {})
                result = subprocess.run([node, "--input-type=module", "-e", code, module.as_uri(), str(output / holo.DESTINATION)],
                                        text=True, capture_output=True, timeout=20, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_manifest_covers_all_holo_assets_and_exact_runtime_transform(self):
        manifest = json.loads((REPO_ROOT / "huggingface/org-card.manifest.json").read_text())
        expected = {"holo/" + name: "huggingface/org-card/holo/" + name for name in
                    ("index.html", "app.js", "snapshot.mjs", "style.css", "preview.png", "data.json", "source.json")}
        actual = {row["destination"]: row["source"] for row in manifest["files"] if row["destination"].startswith("holo/")}
        self.assertEqual(actual, expected)
        policy = manifest["runtime_transforms"]["holo/index.html"]
        self.assertEqual(policy, {
            "mode": "hf_bootstrap_social_injected",
            "variables": {"SPACE_CREATOR_USER_ID": "69ec7d565e5561c3b16baba8"},
            "expected_bootstrap_sha256": "7792f93053b55830155c4f95b656b36323482e646e55aea2979d228c7f290c0c",
            "og_title": "SZL \u2014 Governed AI Command Fabric",
            "og_description": "Trace governed AI artifacts to source and evidence.",
            "og_image": "https://huggingface.co/spaces/SZLHOLDINGS/README/resolve/main/assets/evidence-lattice-v2.webp",
            "expected_social_meta_sha256": "6a3593c61c1b73f4db7f2f8f8ea07d54277168163b54aae2dd225ffc67b3597e",
        })
        deploy.hf_bootstrap_bytes(deploy._bootstrap_subpolicy(policy))
        deploy.hf_social_meta_bytes(policy)


if __name__ == "__main__":
    unittest.main()
