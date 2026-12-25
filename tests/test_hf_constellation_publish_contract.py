"""Network-free admission tests for the dedicated constellation publisher."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "hf_constellation_publish_contract.py"
SPEC = importlib.util.spec_from_file_location("hf_constellation_publish_contract", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
CONTRACT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CONTRACT)


def publication(**overrides: str) -> dict[str, str]:
    env = {
        "WORKFLOW_REPOSITORY": "szl-holdings/.github",
        "WORKFLOW_SHA": "1" * 40,
        "CALLER_REPOSITORY": "szl-holdings/szl-receipt-constellation",
        "EVENT_SHA": "2" * 40,
        "EVENT_REF": "refs/heads/main",
        "EVENT_NAME": "workflow_dispatch",
        "CONTRACT_ONLY": "false",
        "RUNTIME_IDENTITY": "false",
        "HF_REPO": "SZLHOLDINGS/szl-receipt-constellation",
        "DEPLOY_REF": "2" * 40,
        "REQUIRE_TIP": "true",
        "DOCKERFILE": "Dockerfile",
        "SOURCE_REVISION_FILE": ".szl-source-revision",
        "SOURCE_VARIABLE": "",
        "SOURCE_PROBE": "",
        "INCLUDE_README": "true",
        "SMOKE_PATHS": json.dumps(CONTRACT.SMOKE_PATHS),
        "PRUNE": "false",
        "RESTART": "false",
        "WAIT_RUNNING": "600",
    }
    env.update(overrides)
    return env


class ConstellationPublisherAdmission(unittest.TestCase):
    def test_exact_publication_and_read_only_witness(self) -> None:
        self.assertEqual(CONTRACT.validate(publication()), "CANONICAL_CONSTELLATION_PUBLICATION")
        self.assertEqual(
            CONTRACT.validate(publication(EVENT_NAME="push")),
            "CANONICAL_CONSTELLATION_PUBLICATION",
        )
        witness = publication(
            CALLER_REPOSITORY="szl-holdings/.github",
            EVENT_SHA="1" * 40,
            EVENT_NAME="push",
            CONTRACT_ONLY="true",
            HF_REPO="",
            DEPLOY_REF="main",
            REQUIRE_TIP="false",
            SOURCE_REVISION_FILE="",
        )
        self.assertEqual(
            CONTRACT.validate(witness),
            "READ_ONLY_CONSTELLATION_EXACT_SOURCE_CONTRACT",
        )
        witness["EVENT_SHA"] = "3" * 40
        with self.assertRaisesRegex(ValueError, "EVENT_SHA"):
            CONTRACT.validate(witness)

    def test_retarget_stale_source_and_effect_inputs_fail_closed(self) -> None:
        mutations = {
            "WORKFLOW_REPOSITORY": "attacker/.github",
            "WORKFLOW_SHA": "branch-name",
            "CALLER_REPOSITORY": "szl-holdings/a11oy",
            "EVENT_SHA": "main",
            "EVENT_REF": "refs/heads/feature",
            "EVENT_NAME": "pull_request",
            "CONTRACT_ONLY": "maybe",
            "RUNTIME_IDENTITY": "true",
            "HF_REPO": "SZLHOLDINGS/other",
            "DEPLOY_REF": "3" * 40,
            "REQUIRE_TIP": "false",
            "DOCKERFILE": "other/Dockerfile",
            "SOURCE_REVISION_FILE": "OTHER_REVISION",
            "SOURCE_VARIABLE": "SZL_SOURCE_REVISION",
            "SOURCE_PROBE": "/api/build-info",
            "INCLUDE_README": "false",
            "PRUNE": "true",
            "RESTART": "true",
            "WAIT_RUNNING": "1200",
            "SMOKE_PATHS": json.dumps(CONTRACT.SMOKE_PATHS[:-1]),
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, field):
                    CONTRACT.validate(publication(**{field: value}))

    def test_invalid_smoke_json_and_missing_inputs_fail_closed(self) -> None:
        for paths in ("not-json", "{}", "[]", '["/"]'):
            with self.subTest(paths=paths):
                with self.assertRaisesRegex(ValueError, "SMOKE_PATHS"):
                    CONTRACT.validate(publication(SMOKE_PATHS=paths))
        env = publication()
        del env["HF_REPO"]
        with self.assertRaisesRegex(ValueError, "HF_REPO"):
            CONTRACT.validate(env)

    def test_workflow_evidence_is_fail_closed(self) -> None:
        workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" /
                    "reusable-hf-deploy-constellation.yml").read_text(encoding="utf-8")
        self.assertIn("if-no-files-found: error", workflow)
        self.assertNotIn("if-no-files-found: warn", workflow)


if __name__ == "__main__":
    unittest.main()
