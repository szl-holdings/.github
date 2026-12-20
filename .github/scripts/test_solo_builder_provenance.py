#!/usr/bin/env python3
"""Static contract for protected solo-builder provenance validation."""

from pathlib import Path
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "solo-builder-provenance.yml"


class SoloBuilderProvenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_protected_exact_head_contract(self) -> None:
        for marker in (
            "name: Required solo-builder provenance",
            "pull_request" + "_target:",
            "merge_group:",
            "permissions: {}",
            "pull-request-provenance:",
            "merge-group-provenance:",
            "EXPECTED_BASE_REPOSITORY:",
            "EXPECTED_BASE_SHA:",
            "EXPECTED_HEAD_REPOSITORY:",
            "EXPECTED_HEAD_SHA:",
            "szl-holdings/*",
            '.state == "open"',
            ".draft == false",
            ".base.sha == $base_sha",
            ".head.sha == $head_sha",
            "git/ref/heads/$EXPECTED_BASE_REF",
            "merge_base_commit.sha == $base",
            "gh-readonly-queue/main/pr-",
        ):
            self.assertIn(marker, self.text)

    def test_candidate_code_and_credentials_are_never_consumed(self) -> None:
        self.assertNotRegex(self.text, r"(?m)^\s*(?:-\s*)?uses:\s")
        for forbidden in (
            "actions/checkout",
            "persist-credentials",
            "GITHUB_WORKSPACE",
            "secrets.",
            "contents: write",
            "statuses: write",
            "id-token:",
            "workflow_dispatch:",
            "\n  push:\n",
            "Signed-" + "off-by",
        ):
            self.assertNotIn(forbidden, self.text)

    def test_only_governed_bases_and_events_are_admitted(self) -> None:
        self.assertIn("main|release/*", self.text)
        self.assertIn('test "$EXPECTED_BASE_REF" = "refs/heads/main"', self.text)
        self.assertIn('test "$EXPECTED_ACTION" = "checks_requested"', self.text)
        self.assertEqual(self.text.count("pull_request" + "_target:"), 1)
        self.assertEqual(self.text.count("merge_group:"), 1)


def merge_group_script(text: str) -> str:
    """Return the exact bash body of the merge-group provenance step."""
    lines = text.splitlines()
    start = lines.index("      - name: Verify protected merge-group graph")
    run_at = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    body = []
    for line in lines[run_at + 1:]:
        if line.strip() and not line.startswith("          "):
            break
        body.append(line[10:])
    return "\n".join(body) + "\n"


# A stand-in for the gh CLI that serves a protected commit graph. compare
# walks first parents, matching-refs lists queue refs, and every read of
# heads/main consumes the next value of a scripted sequence so a test can
# move main while the step runs.
FAKE_GH = r'''
import json, os, sys
state_path = os.environ["FAKE_GH_STATE"]
with open(state_path, encoding="utf-8") as handle:
    state = json.load(handle)
args = sys.argv[1:]
assert args and args[0] == "api", args
args = args[1:]
jq = None
paginate = False
rest = []
i = 0
while i < len(args):
    if args[i] == "--jq":
        jq = args[i + 1]
        i += 2
    elif args[i] == "--paginate":
        paginate = True
        i += 1
    else:
        rest.append(args[i])
        i += 1
path = rest[0]
prefix = "repos/szl-holdings/.github/"
assert path.startswith(prefix), path
path = path[len(prefix):]

def emit(value):
    if jq == ".object.sha":
        print(value["object"]["sha"])
    else:
        assert jq is None, jq
        print(json.dumps(value))

if path == "git/ref/heads/main":
    seq = state["main"]
    sha = seq[0]
    if len(seq) > 1:
        state["main"] = seq[1:]
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
    emit({"ref": "refs/heads/main", "object": {"sha": sha}})
elif path.startswith("git/ref/heads/gh-readonly-queue/"):
    ref = "refs/" + path[len("git/ref/"):]
    if ref not in state["queue"]:
        sys.stderr.write("HTTP 404\n")
        sys.exit(1)
    emit({"ref": ref, "object": {"sha": state["queue"][ref]}})
elif path == "git/matching-refs/heads/gh-readonly-queue/main/":
    assert paginate
    refs = [{"ref": r, "object": {"sha": s}} for r, s in sorted(state["queue"].items())]
    emit(refs[:1])
    emit(refs[1:])
elif path.startswith("compare/"):
    base, head = path[len("compare/"):].split("...")
    parents = state["parents"]
    ahead, cursor = 0, head
    while cursor != base and cursor in parents:
        cursor = parents[cursor]
        ahead += 1
    if cursor == base and ahead >= 1:
        emit({"status": "ahead", "ahead_by": ahead, "behind_by": 0,
              "base_commit": {"sha": base}, "merge_base_commit": {"sha": base}})
    else:
        emit({"status": "diverged", "ahead_by": 1, "behind_by": 1,
              "base_commit": {"sha": base}, "merge_base_commit": {"sha": "0" * 40}})
else:
    sys.stderr.write("unexpected path " + path + "\n")
    sys.exit(2)
'''


def on_path(program: str) -> bool:
    return any(
        os.access(os.path.join(directory, program), os.X_OK)
        for directory in os.environ.get("PATH", "").split(os.pathsep)
        if directory
    )


def sha(label: str) -> str:
    return (label * 40)[:40]


def queue_ref(pr: int, base: str) -> str:
    return "refs/heads/gh-readonly-queue/main/pr-%d-%s" % (pr, base)


@unittest.skipUnless(on_path("bash") and on_path("jq"), "bash and jq are required")
class MergeGroupStackedQueueTests(unittest.TestCase):
    """Executes the real merge-group step against a simulated queue."""

    MAIN = sha("a")
    E1 = sha("b")  # queue entry 1, built on main
    E2 = sha("c")  # queue entry 2, built on entry 1
    E3 = sha("d")  # queue entry 3, built on entry 2

    def setUp(self) -> None:
        self.script = merge_group_script(WORKFLOW.read_text(encoding="utf-8"))
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.tmp = Path(workdir.name)
        gh = self.tmp / "gh"
        gh.write_text("#!" + sys.executable + "\n" + FAKE_GH, encoding="utf-8")
        gh.chmod(0o755)
        self.parents = {self.E1: self.MAIN, self.E2: self.E1, self.E3: self.E2}
        self.queue = {
            queue_ref(1140, self.MAIN): self.E1,
            queue_ref(1144, self.E1): self.E2,
            queue_ref(1146, self.E2): self.E3,
        }

    def run_step(self, base, head, head_ref, main, queue=None, parents=None):
        state = self.tmp / "state.json"
        state.write_text(json.dumps({
            "main": main,
            "queue": self.queue if queue is None else queue,
            "parents": self.parents if parents is None else parents,
        }), encoding="utf-8")
        env = {
            "PATH": str(self.tmp) + os.pathsep + os.environ.get("PATH", ""),
            "FAKE_GH_STATE": str(state),
            "GH_TOKEN": "unused",
            "GITHUB_REPOSITORY": "szl-holdings/.github",
            "GITHUB_SHA": head,
            "GITHUB_REF": head_ref,
            "EXPECTED_ACTION": "checks_requested",
            "EXPECTED_BASE_REF": "refs/heads/main",
            "EXPECTED_BASE_SHA": base,
            "EXPECTED_HEAD_REF": head_ref,
            "EXPECTED_HEAD_SHA": head,
        }
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", self.script],
            env=env, capture_output=True, text=True, timeout=60,
        )

    def test_group_on_live_main_passes(self) -> None:
        result = self.run_step(self.MAIN, self.E1, queue_ref(1140, self.MAIN), [self.MAIN])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("through 0 stacked queue entries", result.stdout)

    def test_stacked_queue_entry_passes(self) -> None:
        # The 2026-12-15 failure: pr-1146 was built on pr-1144's queue head
        # while main still pointed below pr-1140's queue head.
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E2), [self.MAIN])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("through 2 stacked queue entries", result.stdout)

    def test_entries_ahead_merging_mid_walk_pass(self) -> None:
        # Entry 1 merges between reads, so main moves onto the chain and its
        # queue ref disappears.
        queue = {queue_ref(1144, self.E1): self.E2, queue_ref(1146, self.E2): self.E3}
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E2),
                               [self.MAIN, self.E1], queue=queue)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_base_off_main_without_queue_entry_fails(self) -> None:
        queue = {queue_ref(1146, self.E2): self.E3}
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E2), [self.MAIN], queue=queue)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("neither protected main", result.stderr)

    def test_queue_entry_not_descending_from_its_base_fails(self) -> None:
        parents = dict(self.parents)
        parents[self.E2] = sha("f")  # entry 2 does not sit on entry 1
        parents[sha("f")] = self.MAIN
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E2), [self.MAIN], parents=parents)
        self.assertNotEqual(result.returncode, 0)

    def test_head_not_descending_from_base_fails(self) -> None:
        parents = dict(self.parents)
        parents[self.E3] = self.E1
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E2), [self.MAIN], parents=parents)
        self.assertNotEqual(result.returncode, 0)

    def test_head_ref_base_mismatch_fails(self) -> None:
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E1), [self.MAIN])
        self.assertNotEqual(result.returncode, 0)

    def test_main_off_chain_fails(self) -> None:
        stray = sha("e")
        result = self.run_step(self.E2, self.E3, queue_ref(1146, self.E2), [stray])
        self.assertNotEqual(result.returncode, 0)

    def test_unbounded_ancestry_fails(self) -> None:
        parents, queue = {}, {}
        prev = self.MAIN
        heads = []
        for n in range(12):
            head = "%040x" % (n + 1)
            parents[head] = prev
            queue[queue_ref(2000 + n, prev)] = head
            heads.append((head, prev, 2000 + n))
            prev = head
        head, base, pr = heads[-1]
        result = self.run_step(base, head, queue_ref(pr, base), [self.MAIN], queue=queue, parents=parents)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("exceeds 10 entries", result.stderr)


if __name__ == "__main__":
    unittest.main()
