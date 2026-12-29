"""Offline contracts for public-only Holo collection and failure handling."""

import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
import unittest.mock as mock

SPEC = importlib.util.spec_from_file_location("collect_holo_public", Path(__file__).with_name("collect_holo_public.py"))
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)
CURRENT = dt.datetime(2026, 12, 26, 23, 40, tzinfo=dt.timezone.utc)
NOW = collector.stamp(CURRENT)
OLD = "2026-12-16T06:42:06Z"


def clock():
    return CURRENT


def hf_row(name="public-model", **extra):
    return {"id": "SZLHOLDINGS/" + name, "private": False, "downloads": 4, "likes": 0,
            "lastModified": OLD, **extra}


def gh_row(name="public-repo", **extra):
    return {"name": name, "full_name": "szl-holdings/" + name, "owner": {"login": "szl-holdings"},
            "private": False, "visibility": "public", "archived": False, "fork": False,
            "language": "Python", "stargazers_count": 2, "open_issues_count": 1, "pushed_at": OLD, **extra}


class FakeTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, url, headers, timeout, limit):
        self.calls.append((url, headers, timeout, limit))
        status, response_headers, body = self.handler(url)
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        return status, response_headers, body


def client(handler, **kwargs):
    transport = FakeTransport(handler)
    instance = collector.Client(transport=transport, sleep=lambda delay: None, **kwargs)
    return instance, transport


class PublicInventoryTests(unittest.TestCase):
    def test_hf_pagination_is_anonymous_even_with_tokens(self):
        next_url = "https://huggingface.co/api/models?author=SZLHOLDINGS&limit=100&cursor=second"
        def response(url):
            return (200, {}, [hf_row("two")]) if "cursor=second" in url else (200, {"Link": '<' + next_url + '>; rel="next"'}, [hf_row("one")])
        api, transport = client(response, github_token="test-github-credential")
        with mock.patch.dict(os.environ, {"HF_TOKEN": "must-never-be-read"}):
            result = collector.collect_hf_group(api, "models", {}, clock)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["public_count"], 2)
        self.assertEqual(len(transport.calls), 2)
        self.assertTrue(all("Authorization" not in call[1] for call in transport.calls))

    def test_hf_requires_explicit_false_and_valid_organization(self):
        rows = [hf_row("visible"), hf_row("private-name", private=True), hf_row("missing-visibility", private=None),
                hf_row("foreign", id="other/foreign"), hf_row("escape", id="SZLHOLDINGS/../../escape")]
        api, _ = client(lambda url: (200, {}, rows))
        result = collector.collect_hf_group(api, "models", {}, clock)
        serialized = json.dumps(result)
        self.assertEqual(result["public_count"], 1)
        self.assertEqual(result["status"], "partial")
        for forbidden in ("private-name", "missing-visibility", "other/", "../../"):
            self.assertNotIn(forbidden, serialized)

    def test_unconfirmed_public_inventory_has_unknown_count(self):
        api, _ = client(lambda url: (200, {}, [hf_row(private=None)]))
        result = collector.collect_hf_group(api, "models", {}, clock)
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["public_count"])
        self.assertEqual(result["items"], [])

    def test_failed_inventory_preserves_date_but_clears_old_ids(self):
        api, _ = client(lambda url: (503, {}, {"sensitive": "must-not-escape"}))
        old = {"fetched_at": OLD, "items": [{"id": "SZLHOLDINGS/now-private"}], "public_count": 1}
        result = collector.collect_hf_group(api, "models", old, clock)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["fetched_at"], OLD)
        self.assertEqual(result["attempted_at"], NOW)
        self.assertIsNone(result["public_count"])
        self.assertNotIn("now-private", json.dumps(result))
        self.assertNotIn("must-not-escape", json.dumps(result))

    def test_bad_previous_dates_do_not_become_current_observations(self):
        for previous_date in ("broken", "2027-01-01T00:00:00Z", "2026-12-16T01:00:00", 123):
            api, _ = client(lambda url: (404, {}, {}))
            result = collector.collect_hf_group(api, "datasets", {"fetched_at": previous_date}, clock)
            self.assertIsNone(result["fetched_at"])

    def test_second_page_failure_does_not_export_a_partial_inventory(self):
        next_url = "https://huggingface.co/api/spaces?author=SZLHOLDINGS&cursor=two"
        api, _ = client(lambda url: (503, {}, {}) if "cursor=two" in url else (200, {"Link": '<' + next_url + '>; rel="next"'}, [hf_row("first")]))
        result = collector.collect_hf_group(api, "spaces", {"fetched_at": OLD}, clock)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["fetched_at"], OLD)

    def test_empty_success_is_observed_zero(self):
        api, _ = client(lambda url: (200, {}, []))
        result = collector.collect_hf_group(api, "kernels", {}, clock)
        self.assertEqual((result["status"], result["public_count"], result["fetched_at"]), ("ok", 0, NOW))

    def test_hf_parent_failure_keeps_previous_observation_date(self):
        api, _ = client(lambda url: (401, {}, {}))
        result = collector.collect_hf(api, {"fetched_at": OLD}, clock)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["fetched_at"], OLD)

    def test_github_metadata_pages_never_fetch_repository_trees(self):
        next_url = "https://api.github.com/organizations/273360816/repos?type=public&per_page=100&page=2"
        api, transport = client(lambda url: (200, {}, [gh_row("two")]) if "page=2" in url else (200, {"Link": '<' + next_url + '>; rel="next"'}, [gh_row("one")]), github_token="test-github-credential")
        result = collector.collect_github(api, {}, clock)
        self.assertEqual(result["public_count"], 2)
        self.assertEqual(len(transport.calls), 2)
        self.assertTrue(all("/git/trees/" not in call[0] for call in transport.calls))
        self.assertTrue(all(call[1].get("Authorization") == "Bearer test-github-credential" for call in transport.calls))

    def test_github_retains_reviewed_tags_only_for_reconfirmed_public_ids(self):
        old = {"fetched_at": OLD, "items": [{"id": "still-public", "tags": ["rust", "mathlib"]},
                                             {"id": "now-private", "tags": ["audit"]}]}
        api, _ = client(lambda url: (200, {}, [gh_row("still-public"), gh_row("now-private", private=True)]))
        result = collector.collect_github(api, old, clock)
        self.assertEqual(result["items"][0]["tags"], ["mathlib", "rust"])
        self.assertEqual(result["items"][0]["classification_fetched_at"], OLD)
        self.assertEqual(result["classification_fetched_at"], OLD)
        self.assertNotIn("now-private", json.dumps(result))
        self.assertEqual(result["domains"]["audit"], 0)

    def test_new_github_metadata_does_not_invent_mathlib_or_audit(self):
        api, _ = client(lambda url: (200, {}, [gh_row("mathlib-audit", language="Lean")]))
        result = collector.collect_github(api, {}, clock)
        self.assertEqual(result["items"][0]["tags"], ["lean", "lean-project"])
        self.assertEqual(result["domains"]["mathlib"], 0)
        self.assertEqual(result["domains"]["audit"], 0)

    def test_new_coffeescript_repository_is_not_a_coffee_materials_repository(self):
        api, _ = client(lambda url: (200, {}, [gh_row("coffee-script", language="CoffeeScript")]))
        result = collector.collect_github(api, {}, clock)
        self.assertEqual(result["domains"]["coffee"], 0)
        self.assertEqual(result["items"][0]["primary_language"], "CoffeeScript")
        self.assertEqual(result["items"][0]["tags"], [])
        self.assertEqual(result["items"][0]["group"], "other")

    def test_reviewed_coffee_classification_keeps_its_original_observation_date(self):
        old = {"fetched_at": OLD, "items": [{"id": "reviewed-coffee", "tags": ["coffee", "material-science"],
                                             "classification_fetched_at": OLD,
                                             "classification_basis": "Reviewed COFFEE-specific file classification"}]}
        api, _ = client(lambda url: (200, {}, [gh_row("reviewed-coffee", language="CoffeeScript")]))
        result = collector.collect_github(api, old, clock)
        self.assertEqual(result["domains"]["coffee"], 1)
        self.assertEqual(result["items"][0]["tags"], ["coffee", "material-science"])
        self.assertEqual(result["items"][0]["classification_fetched_at"], OLD)
        self.assertIn("Retained reviewed classification", result["items"][0]["classification_basis"])

    def test_github_foreign_owner_and_missing_visibility_are_not_exported(self):
        invalid = gh_row("secret")
        del invalid["private"]
        api, _ = client(lambda url: (200, {}, [gh_row("public"), invalid, gh_row("foreign", owner={"login": "another-org"})]))
        result = collector.collect_github(api, {}, clock)
        self.assertEqual([item["id"] for item in result["items"]], ["public"])

    def test_github_failure_clears_cached_domain_counts(self):
        api, _ = client(lambda url: (401, {}, {}))
        result = collector.collect_github(api, {"fetched_at": OLD, "items": [{"id": "now-private"}], "domains": {"rust": 9}}, clock)
        self.assertEqual(result["fetched_at"], OLD)
        self.assertEqual(result["domains"], {})
        self.assertIsNone(result["public_active"])
        self.assertNotIn("now-private", json.dumps(result))

    def test_unverified_repository_description_is_not_republished(self):
        description = "External repository marketing claim without reviewed evidence"
        api, _ = client(lambda url: (200, {}, [gh_row("public", description=description)]))
        result = collector.collect_github(api, {}, clock)
        self.assertEqual(result["public_count"], 1)
        self.assertNotIn("description", result["items"][0])
        self.assertNotIn(description, json.dumps(result))


class RequestBoundaryTests(unittest.TestCase):
    def test_cross_host_pagination_never_receives_credentials(self):
        api, transport = client(lambda url: (200, {"Link": '<https://example.com/private>; rel="next"'}, [gh_row()]), github_token="test-github-credential")
        result = collector.collect_github(api, {}, clock)
        self.assertEqual(result["error"], "UNSAFE_PAGINATION")
        self.assertEqual(len(transport.calls), 1)

    def test_same_host_private_or_foreign_org_pagination_refused(self):
        for target in ("https://api.github.com/user/repos?type=all", "https://api.github.com/orgs/other/repos?type=public"):
            api, _ = client(lambda url: (200, {"Link": '<' + target + '>; rel="next"'}, []))
            self.assertEqual(collector.collect_github(api, {}, clock)["error"], "UNSAFE_PAGINATION")

    def test_hf_foreign_org_or_credentialed_pagination_refused(self):
        for target in ("https://huggingface.co/api/models?author=OTHER", "https://user:pass@huggingface.co/api/models?author=SZLHOLDINGS"):
            api, _ = client(lambda url: (200, {"Link": '<' + target + '>; rel="next"'}, []))
            self.assertEqual(collector.collect_hf_group(api, "models", {}, clock)["error"], "UNSAFE_PAGINATION")

    def test_pagination_limit_fails_closed(self):
        api, _ = client(lambda url: (200, {"Link": '<https://huggingface.co/api/models?author=SZLHOLDINGS&cursor=two>; rel="next"'}, [hf_row()]), max_pages=1)
        result = collector.collect_hf_group(api, "models", {}, clock)
        self.assertEqual(result["error"], "PAGINATION_LIMIT")
        self.assertEqual(result["items"], [])

    def test_pagination_cycle_fails_closed(self):
        initial = "https://api.github.com/orgs/szl-holdings/repos?type=public"
        api, transport = client(lambda url: (200, {"Link": '<' + initial + '>; rel="next"'}, []))
        with self.assertRaisesRegex(collector.SourceError, "PAGINATION_CYCLE"):
            api.pages(initial, "github")
        self.assertEqual(len(transport.calls), 1)

    def test_long_retry_after_does_not_trigger_early_retry(self):
        api, transport = client(lambda url: (429, {"Retry-After": "120"}, {}))
        with self.assertRaisesRegex(collector.SourceError, "HTTP_429"):
            api.get("https://api.github.com/orgs/szl-holdings/repos?type=public")
        self.assertEqual(len(transport.calls), 1)

    def test_retry_and_response_timeout_are_bounded(self):
        api, transport = client(lambda url: (503, {}, {}), attempts=2, timeout=3)
        with self.assertRaisesRegex(collector.SourceError, "HTTP_503"):
            api.get("https://huggingface.co/api/models?author=SZLHOLDINGS")
        self.assertEqual(len(transport.calls), 2)
        self.assertTrue(all(call[2] <= 3 for call in transport.calls))

    def test_request_budget_is_shared(self):
        api, transport = client(lambda url: (200, {}, []), max_requests=1)
        api.get("https://huggingface.co/api/models")
        with self.assertRaisesRegex(collector.SourceError, "REQUEST_BUDGET_EXHAUSTED"):
            api.get("https://api.github.com/orgs/szl-holdings/repos")
        self.assertEqual(len(transport.calls), 1)

    def test_invalid_or_oversized_json_never_is_inventory(self):
        for body, code in ((b"not-json", "INVALID_RESPONSE"), (b"{" * 100, "RESPONSE_TOO_LARGE")):
            api, _ = client(lambda url: (200, {}, body), max_bytes=10)
            with self.assertRaisesRegex(collector.SourceError, code):
                api.get("https://huggingface.co/api/models")

    def test_redirects_are_explicitly_refused(self):
        with self.assertRaisesRegex(collector.SourceError, "HTTP_REDIRECT_REFUSED"):
            collector.NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://example.com")


class AncillarySourceTests(unittest.TestCase):
    def test_cloudflare_retains_historical_date_and_only_numeric_fields(self):
        old = {"status": "ok", "fetched_at": OLD, "zones": {"a-11-oy.com": {"status": "ok", "fetched_at": OLD,
               "last_24h": {"requests": 7, "threats": 0, "cache_ratio": 0.5, "uniques_sum_of_buckets": 3, "token": "never-export"},
               "last_7d": {}, "daily": [{"date": "2026-12-15", "requests": 7}], "hourly": []}}}
        result = collector.historical_cloudflare(old, CURRENT)
        self.assertEqual(result["status"], "snapshot")
        self.assertEqual(result["fetched_at"], OLD)
        self.assertEqual(result["zones"]["a-11-oy.com"]["last_24h"]["requests"], 7)
        self.assertNotIn("never-export", json.dumps(result))

    def test_cloudflare_invalid_future_date_is_unavailable(self):
        result = collector.historical_cloudflare({"status": "ok", "fetched_at": "2030-01-01T00:00:00Z", "zones": {"a11oy.net": {"status": "ok"}}}, CURRENT)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["fetched_at"])

    def test_pypi_candidate_names_are_reverified_and_stats_not_invented(self):
        old = {"fetched_at": OLD, "packages": [{"name": "public-package", "org": "szl-holdings", "verified_org": True},
                                                 {"name": "former-package", "org": "szl-holdings", "verified_org": True}]}
        def response(url):
            if url == collector.PYPI_ORG_URL:
                return 200, {}, b"JS challenge"
            if "public-package/json" in url:
                return 200, {}, {"ownership": {"organization": "szl-holdings"}, "info": {"name": "public-package", "version": "1.0"}, "releases": {}, "urls": []}
            if "former-package/json" in url:
                return 200, {}, {"ownership": {"organization": "another-org"}, "info": {"name": "former-package"}}
            return 429, {"Retry-After": "60"}, {}
        api, _ = client(response)
        result = collector.collect_pypi(api, old, clock)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["inventory_complete"])
        self.assertEqual(result["name_source_fetched_at"], OLD)
        self.assertEqual([item["name"] for item in result["packages"]], ["public-package"])
        self.assertIsNone(result["packages"][0]["dl_last_month"])
        self.assertEqual(result["packages"][0]["daily"], [])

    def test_pypi_failed_source_clears_old_package_metrics(self):
        api, _ = client(lambda url: (503, {}, {}))
        result = collector.collect_pypi(api, {"fetched_at": OLD, "packages": []}, clock)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["fetched_at"], OLD)
        self.assertEqual(result["packages"], [])

    def test_flags_failure_never_reuses_ready_or_policy_toggle(self):
        api, _ = client(lambda url: (503, {}, {}))
        old = {"fetched_at": OLD, "readiness": {"fetched_at": OLD, "ready": True, "service_status": "ok"}, "governance": [{"key": "measured", "value": "ON"}]}
        result = collector.collect_flags(api, old, clock)
        self.assertEqual(result["readiness"]["status"], "error")
        self.assertEqual(result["readiness"]["fetched_at"], OLD)
        self.assertNotIn("ready", result["readiness"])
        self.assertEqual(result["governance"], [])

    def test_public_readiness_false_is_not_promoted(self):
        api, _ = client(lambda url: (200, {}, {"status": "ok", "operational_readiness": {"status": "NOT_READY", "ready": False}})
                        if url == collector.HEALTH_URL else (200, {}, {"claims": {"model_quality": "NOT_EVALUATED"}}))
        result = collector.collect_flags(api, {}, clock)
        self.assertIs(result["readiness"]["ready"], False)
        self.assertEqual(result["readiness"]["operational_readiness"], "NOT_READY")


class OutputContractTests(unittest.TestCase):
    def test_failed_run_is_schema_compatible_without_fresh_source_dates(self):
        api, _ = client(lambda url: (404, {}, {}))
        previous = {"schema": collector.SCHEMA, "hf": {"fetched_at": OLD}, "github": {"fetched_at": OLD}, "pypi": {"fetched_at": OLD}}
        result = collector.collect(api, previous, clock)
        self.assertEqual(result["schema"], collector.SCHEMA)
        self.assertEqual(result["collector"], collector.COLLECTOR)
        self.assertEqual(result["generated_at"], NOW)
        self.assertEqual(result["hf"]["fetched_at"], OLD)
        self.assertEqual(result["github"]["fetched_at"], OLD)
        self.assertEqual(set(result["hf"]["groups"]), {"models", "datasets", "spaces", "kernels"})

    def test_atomic_write_refuses_credential_like_output_without_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            path.write_text("prior", encoding="utf-8")
            with self.assertRaisesRegex(collector.SourceError, "CREDENTIAL_LIKE"):
                collector.write_atomic(path, {"untrusted": "hf_" + "x" * 30})
            self.assertEqual(path.read_text(), "prior")
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_atomic_write_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target.json"
            target.write_text("prior")
            path = Path(directory) / "link.json"
            path.symlink_to(target)
            with self.assertRaisesRegex(collector.SourceError, "SYMLINK"):
                collector.write_atomic(path, {"schema": collector.SCHEMA})
            self.assertEqual(target.read_text(), "prior")

    def test_atomic_write_replaces_document_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            collector.write_atomic(path, {"schema": collector.SCHEMA, "test": None})
            self.assertEqual(json.loads(path.read_text())["test"], None)
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_cli_exit_three_writes_safe_partial_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            document = {"schema": collector.SCHEMA, "hf": {"status": "error"}, "github": {"status": "ok"}, "pypi": {"status": "partial"}, "cloudflare": {"status": "unavailable"}}
            with mock.patch.object(collector, "collect", return_value=document), mock.patch("builtins.print"):
                status = collector.main(["--out", str(path)])
            self.assertEqual(status, 3)
            self.assertEqual(json.loads(path.read_text()), document)

    def test_cli_invalid_previous_does_not_replace_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            path.write_text('{"schema":"untrusted"}')
            with mock.patch("builtins.print"):
                status = collector.main(["--previous", str(path), "--out", str(path)])
            self.assertEqual(status, 2)
            self.assertEqual(path.read_text(), '{"schema":"untrusted"}')


if __name__ == "__main__":
    unittest.main()
