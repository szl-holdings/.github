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
                 http_error=None, repo="szl-holdings/szl-router", bound="SOURCE_BOUND_DEPLOYMENT"):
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
            else:
                value = {"source": {"commit": source_sha, "repository": repo},
                         "deployment": {"hf_revision": attested_hf}, "alignment_state": bound}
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
