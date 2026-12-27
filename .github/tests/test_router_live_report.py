"""Exercise the deployed inline program with isolated environment and fake I/O."""
from __future__ import annotations

import io
import json
import os
import tempfile
import textwrap
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows/router-flagship-alignment.yml"
PROGRAM = textwrap.dedent(WORKFLOW.read_text(encoding="utf-8").split(
    "python - <<'PY'\n", 1)[1].split("\n          PY\n", 1)[0])
MAIN = "b" * 40
HF = "a" * 40
CREDENTIAL = "unused-fixture-value"


class Response(io.BytesIO):
    status = 200


class LiveReportTests(unittest.TestCase):
    def simulate(self, *, token=CREDENTIAL, private=False, stage="RUNNING", hub_sha=HF,
                 runtime_sha=HF, source_sha=MAIN, attested_hf=HF, recheck=MAIN,
                 http_error=None, repo="szl-holdings/szl-router", bound="SOURCE_BOUND_DEPLOYMENT",
                 source_fields=None, deployment_fields=None, ready_fields=None,
                 attestation_fields=None, readiness_http_error=None):
        now = [0]
        main_reads = []
        hosts = []

        def fetch(request, timeout):
            host = request.host
            hosts.append(host)
            self.assertEqual(request.has_header("Authorization"), host == "huggingface.co")
            if http_error == host:
                raise urllib.error.HTTPError(request.full_url, 403, CREDENTIAL, None, None)
            if host == "api.github.com":
                value = {"sha": recheck if main_reads else MAIN}
                main_reads.append(value)
            elif request.selector.endswith("/runtime"):
                value = {"sha": runtime_sha, "stage": stage}
            elif host == "huggingface.co":
                value = {"sha": hub_sha, "private": private}
            elif request.selector.split("?", 1)[0] == "/readyz":
                if readiness_http_error:
                    raise urllib.error.HTTPError(request.full_url, readiness_http_error, CREDENTIAL, None, None)
                value = {"schema": "szl.router-ready/v1", "service": "llm-router-live",
                         "status": "ready", "access_mode": "PUBLIC_READONLY",
                         "surface": "STATUS_SURFACE", "source_binding": "SOURCE_BOUND",
                         "router_runtime": "NOT_MEASURED", "credential_value_recorded": False,
                         "authority_state": "READ_ONLY", "verification_state": "SOURCE_BOUND",
                         **(ready_fields or {})}
            else:
                value = {"schema": "szl.deployment-source/v1", "authority_state": "READ_ONLY",
                         "verification_state": "SOURCE_BOUND", "alignment_state": bound,
                         "source": {"commit": source_sha, "repository": repo,
                                    "path": "space", "relation": "exact-deployed-subtree",
                                    "state": "SOURCE_BOUND", **(source_fields or {})},
                         "deployment": {"hf_revision": attested_hf, "revision_state": "MEASURED",
                                        "hf_space": "SZLHOLDINGS/llm-router-live",
                                        **(deployment_fields or {})}, **(attestation_fields or {})}
            return Response(json.dumps(value).encode("utf-8"))

        def expire(_):
            now[0] = 1300

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            with (patch.dict(os.environ, {"HF_TOKEN": token, "LIVE_REPORT": str(report)}, clear=True),
                  patch("urllib.request.build_opener") as opener,
                  patch("time.monotonic", side_effect=lambda: now[0]),
                  patch("time.sleep", side_effect=expire),
                  patch("sys.stdout", new_callable=io.StringIO) as stdout,
                  self.assertRaises(SystemExit) as exited):
                opener.return_value.open.side_effect = fetch
                exec(compile(PROGRAM, str(WORKFLOW), "exec"), {"__name__": "__main__"})
            body = report.read_text(encoding="utf-8")
            data = json.loads(body)
            self.assertNotIn(CREDENTIAL, body + stdout.getvalue() + str(exited.exception))
            self.assertFalse(data["credential_value_recorded"])
            self.assertEqual(data["status"], "VERIFIED" if exited.exception.code == 0 else "FAILED")
            self.assertFalse(report.with_suffix(".tmp").exists())
            return data, hosts

    def test_verified_only_after_fresh_main_read(self):
        result, hosts = self.simulate()
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(hosts.count("api.github.com"), 2)
        self.assertEqual(result["observation"]["main_at_verification"], MAIN)
        self.assertTrue(result["observation"]["status_surface_ready"])
        self.assertEqual(result["observation"]["router_runtime"], "NOT_MEASURED")
        self.assertEqual(hosts[-2:], ["szlholdings-llm-router-live.hf.space", "api.github.com"])

    def test_source_and_space_identifiers_cannot_be_substituted(self):
        for change in (dict(source_fields={"path": CREDENTIAL}), dict(source_fields={"state": None}),
                       dict(source_fields={"relation": CREDENTIAL}),
                       dict(deployment_fields={"hf_space": CREDENTIAL}),
                       dict(deployment_fields={"revision_state": None}),
                       dict(attestation_fields={"authority_state": "WRITE"}),
                       dict(attestation_fields={"schema": "unexpected"}),
                       dict(attestation_fields={"verification_state": "STRUCTURAL_ONLY"})):
            with self.subTest(change=change):
                result, hosts = self.simulate(**change)
                self.assertEqual(result["reason"], "SOURCE_BINDING_UNCONFIRMED")
                self.assertEqual(hosts.count("api.github.com"), 1)

    def test_status_surface_needs_a_fresh_read_only_readiness_witness(self):
        for change in ({"status": "degraded"}, {"access_mode": "WRITE"}, {"schema": None},
                       {"service": CREDENTIAL}, {"surface": "INFERENCE"},
                       {"source_binding": "UNAVAILABLE"}, {"authority_state": CREDENTIAL},
                       {"verification_state": "UNAVAILABLE"}, {"credential_value_recorded": 0},
                       {"router_runtime": "LIVE"}):
            with self.subTest(change=change):
                result, hosts = self.simulate(ready_fields=change)
                self.assertEqual(result["reason"], "STATUS_SURFACE_NOT_READY")
                self.assertIs(result["observation"]["status_surface_ready"], False)
                self.assertEqual(hosts.count("api.github.com"), 1)

    def test_readiness_http_failure_preserves_observation(self):
        result, _ = self.simulate(readiness_http_error=503)
        self.assertEqual(result["reason"], "READINESS_HTTP_503")
        self.assertEqual(result["observation"]["attested_source_sha"], MAIN)

    def test_mismatch_survives_deadline(self):
        result, _ = self.simulate(source_sha="c" * 40)
        self.assertEqual(result["reason"], "SOURCE_REVISION_MISMATCH")
        self.assertEqual(result["observation"]["attested_source_sha"], "c" * 40)
        self.assertEqual(result["observation"]["source_sha"], MAIN)
        self.assertEqual(result["attempts"], 1)

    def test_missing_credentials_emit_before_network(self):
        result, hosts = self.simulate(token="")
        self.assertEqual(result["reason"], "MISSING_HF_TOKEN")
        self.assertEqual(hosts, [])

    def test_errors_have_no_untrusted_text(self):
        for host, phase in (("api.github.com", "GITHUB_MAIN"), ("huggingface.co", "HUB_METADATA")):
            with self.subTest(host=host):
                result, _ = self.simulate(http_error=host)
                self.assertEqual(result["reason"], phase + "_HTTP_403")

    def test_equal_absent_or_invalid_shas_do_not_verify(self):
        for value in (None, "", "0" * 40, "abcdef1", "x" * 40):
            with self.subTest(value=value):
                result, _ = self.simulate(hub_sha=value, runtime_sha=value, attested_hf=value)
                self.assertEqual(result["reason"], "INVALID_REVISION")

    def test_other_contract_failures_stay_red(self):
        for changed in (dict(private=None), dict(private=0), dict(private=True),
                        dict(stage=CREDENTIAL), dict(repo=CREDENTIAL), dict(bound=CREDENTIAL),
                        dict(runtime_sha="f" * 40), dict(recheck="c" * 40)):
            with self.subTest(changed=changed):
                result, _ = self.simulate(**changed)
                self.assertEqual(result["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
