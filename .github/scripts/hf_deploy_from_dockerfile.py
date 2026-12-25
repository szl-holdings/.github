#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - Doctrine v11
"""
Canonical, reusable GitHub -> Hugging Face Space DEPLOYER (no bandaids).

A Hugging Face docker Space is built by Dockerfile `COPY` from its GitHub
source-of-truth. The legacy a11oy hf-sync.yml mirrored a HAND-MAINTAINED
allowlist of file paths (CATHEDRAL_FILES) that grew by one entry every time a
newly-served file fell outside the glob -- an accreting bandaid. This deployer
removes the allowlist entirely: it DERIVES the exact file set to push from the
Dockerfile's own `COPY` sources, the same derivation the org's drift-checker
(hf_module_drift_check.py) already uses to decide what to compare. The Dockerfile
is the single source of truth for "what the Space is made of", so the deploy set
can never silently drift from what the image actually builds.

Three modes:
  deploy  (default): parse Dockerfile COPY sources, expand to tracked files,
                     push them (+ the build Dockerfile at HF-root `Dockerfile`
                     and optional README) to the Space via huggingface_hub
                     create_commit. Emits a source-aware manifest.
  attest  (--attest): require the Space API to report the exact pushed HF commit
                      in RUNNING state, re-fetch every manifest path at that
                      immutable commit, and probe declared same-host live routes.
  restart (--restart-space): require a deployment manifest, verify that the
                      Space still points at its exact HF commit, then request a
                      governed restart before the separate attest mode runs.

Design notes:
  * EXCLUDES `COPY --from=<stage>` (build-stage artifacts, not repo files). A
    bare `COPY . <dest>` whole-context copy and every unresolved COPY source are
    hard errors: the deployer never publishes a knowingly incomplete manifest.
  * Directory COPY sources expand to every tracked file under them; globs expand
    by fnmatch; explicit files are taken as-is.
  * README is deployed iff `--include-readme` is true, even when a Dockerfile
    explicitly COPYs it. When included, its front-matter is PRESERVED (the
    GitHub README already carries the HF `sdk: docker` / `app_port` card). HF's
    flaky server-side `_validate_yaml` is monkeypatched non-fatal (the documented
    a11oy `_safe_validate` shim).
  * stdlib-only for derivation + attestation, so --dry-run and --attest run on a
    bare runner; huggingface_hub is imported lazily only for an actual push.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import http.client
import io
import json
import posixpath
import secrets
import stat
import math
import os
import posixpath
import random
import re
import tempfile
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HF_HOST = "https://huggingface.co"
UA = {"User-Agent": "hf-deploy-from-dockerfile/1.0"}
TERMINAL_RUNTIME_STAGES = {"BUILD_ERROR", "CONFIG_ERROR", "RUNTIME_ERROR"}
RESERVED_HF_ROOT_TARGETS = {"dockerfile", "dockerfile.dockerignore"}
HF_TREE_LIST_MAX_ATTEMPTS = 5
HF_TREE_LIST_BASE_DELAY_S = 2.0
HF_TREE_LIST_MAX_DELAY_S = 30.0
HF_ATTEST_READ_WORKERS = 8


class DeployContractError(ValueError):
    """The requested deployment cannot produce a complete, safe manifest."""


def normalize_repo_path(path, *, label="repository path"):
    """Return a safe forward-slash path contained by the repository root."""
    value = str(path or "").replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    value = posixpath.normpath(value)
    if (value in ("", ".") or value.startswith("/") or
            re.match(r"^[A-Za-z]:/", value)):
        raise DeployContractError(f"{label} must be a non-empty relative path: {path!r}")
    if value == ".." or value.startswith("../"):
        raise DeployContractError(f"{label} escapes the repository root: {path!r}")
    return value


def validate_readme_target(readme_path, include_readme):
    """Normalize the Space card path and reject reserved HF-root targets."""
    rel = normalize_repo_path(readme_path, label="README source path")
    if include_readme and rel.casefold() in RESERVED_HF_ROOT_TARGETS:
        raise DeployContractError(
            "included README collides with a reserved Hugging Face root target: "
            f"{rel!r}"
        )
    return rel


def source_file(repo_root, source_path):
    """Resolve a manifest source path and fail if it escapes the checkout."""
    rel = normalize_repo_path(source_path, label="source_path")
    root = os.path.realpath(repo_root)
    full = os.path.realpath(os.path.join(root, *rel.split("/")))
    try:
        contained = os.path.commonpath((root, full)) == root
    except ValueError:
        contained = False
    if not contained:
        raise DeployContractError(f"source_path escapes the repository root: {rel!r}")
    if not os.path.isfile(full):
        raise DeployContractError(f"source_path is not a file in the checkout: {rel!r}")
    return rel, full


def materialize_source_revision_file(repo_root, requested_path, source_sha):
    """Write an exact source SHA to a new, repository-contained payload file."""
    if not requested_path:
        return None
    source_sha = str(source_sha or "")
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise DeployContractError(
            "--source-revision-file requires --source-sha to be an exact "
            "lowercase 40-character SHA"
        )
    rel = normalize_repo_path(requested_path, label="source revision file")
    if rel.split("/", 1)[0].casefold() == ".git":
        raise DeployContractError(
            "source revision file must not be inside Git metadata"
        )
    if rel in {"Dockerfile", "Dockerfile.dockerignore"}:
        raise DeployContractError(
            "source revision file collides with reserved Hugging Face "
            "Dockerfile target or its build-context policy"
        )
    root = os.path.realpath(repo_root)
    requested_full = os.path.join(root, *rel.split("/"))
    if os.path.lexists(requested_full):
        raise DeployContractError(
            f"source revision file must not already exist: {rel!r}"
        )
    unresolved_ancestor = root
    for component in rel.split("/")[:-1]:
        unresolved_ancestor = os.path.join(unresolved_ancestor, component)
        if os.path.islink(unresolved_ancestor):
            raise DeployContractError(
                "source revision file ancestor must not be a symlink: "
                f"{rel!r}"
            )
    full = os.path.realpath(requested_full)
    try:
        contained = os.path.commonpath((root, full)) == root
    except ValueError:
        contained = False
    if not contained:
        raise DeployContractError(
            f"source revision file escapes the repository root: {rel!r}"
        )
    parent = os.path.dirname(full)
    if not os.path.isdir(parent):
        raise DeployContractError(
            f"source revision file parent is not a directory: {rel!r}"
        )
    with open(full, "x", encoding="ascii", newline="\n") as fh:
        fh.write(source_sha + "\n")
    return rel


# --------------------------------------------------------------------------- #
# Publisher-generated release manifest (a11oy #3770)
# --------------------------------------------------------------------------- #
# The caller commits an honest placeholder (status PLACEHOLDER_UNTIL_CI_GENERATED)
# at a leading-dot path the Dockerfile COPYs. At publication the publisher
# replaces ONLY that file's bytes with a GENERATED manifest whose every value is
# re-derivable from immutable inputs: the exact source SHA, the committed bytes
# of the served frontend entry and API contract, the Dockerfile's pinned model
# ARG defaults, and the target Space id. Nothing is guessed: a missing or
# ambiguous input is a hard DeployContractError, never an UNKNOWN that ships.
RELEASE_MANIFEST_KIND = "szl.release-manifest/v1"
RELEASE_MANIFEST_PLACEHOLDER_STATUS = "PLACEHOLDER_UNTIL_CI_GENERATED"
RELEASE_MANIFEST_GENERATED_STATUS = "GENERATED"
RELEASE_MANIFEST_MAX_BYTES = 64 * 1024
RELEASE_RUNTIME_VARIABLES = (
    ("served_frontend_sha256", "SZL_SERVED_FRONTEND_SHA256"),
    ("api_contract_sha256", "SZL_API_CONTRACT_SHA256"),
    ("model_identity", "SZL_MODEL_IDENTITY"),
    ("deployment_identity", "SZL_DEPLOYMENT_IDENTITY"),
)
_RELEASE_ARG_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,99}")
_RELEASE_IMMUTABLE_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,191}@"
    r"(?:sha256:(?!0{64}$)[0-9a-f]{64}|(?!0{40}$)[0-9a-f]{40})$"
)


def dockerfile_arg_defaults(dockerfile_text):
    """Map ARG name -> set of literal default values declared in the Dockerfile."""
    defaults = {}
    for raw in dockerfile_text.splitlines():
        line = raw.strip()
        m = re.fullmatch(r"ARG\s+([A-Za-z_][A-Za-z0-9_]*)=(\S*)", line)
        if not m:
            continue
        value = m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        defaults.setdefault(m.group(1), set()).add(value)
    return defaults


def release_model_identity(dockerfile_text, spec):
    """Resolve 'REPO_ARG@REV_ARG' to one immutable '<repo>@<revision>' identity."""
    parts = str(spec or "").split("@")
    if len(parts) != 2 or not all(_RELEASE_ARG_NAME_RE.fullmatch(p) for p in parts):
        raise DeployContractError(
            "--release-model-identity-args must be REPO_ARG@REVISION_ARG"
        )
    defaults = dockerfile_arg_defaults(dockerfile_text)
    values = []
    for name in parts:
        found = {v for v in defaults.get(name, set()) if v}
        if len(found) != 1:
            raise DeployContractError(
                f"release model identity ARG {name} must have exactly one "
                f"non-empty Dockerfile default; found {len(found)}"
            )
        values.append(found.pop())
    identity = f"{values[0]}@{values[1]}"
    if not _RELEASE_IMMUTABLE_ID_RE.fullmatch(identity):
        raise DeployContractError(
            "release model identity is not an immutable name@revision pin"
        )
    return identity


def _strict_release_json(data):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise DeployContractError("release manifest placeholder has duplicate keys")
            out[key] = value
        return out
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    except DeployContractError:
        raise
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeployContractError(
            f"release manifest placeholder is not strict JSON: {type(exc).__name__}"
        ) from None


def _source_commit_time(repo_root, source_sha):
    try:
        import subprocess
        out = subprocess.run(
            ["git", "-C", repo_root, "show", "-s", "--format=%cI", source_sha],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 - honest label, never a guessed time
        return "UNKNOWN"
    return out if re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:+\-Z]+", out) else "UNKNOWN"


def generate_release_manifest(args, source_sha, dockerfile_text):
    """Return (rel, content, runtime_variables) for the publisher-generated manifest."""
    if not re.fullmatch(r"[0-9a-f]{40}", str(source_sha or "")):
        raise DeployContractError(
            "--release-manifest-file requires --source-sha to be an exact "
            "lowercase 40-character SHA"
        )
    rel = normalize_repo_path(args.release_manifest_file, label="release manifest file")
    if not posixpath.basename(rel).startswith("."):
        raise DeployContractError(
            "release manifest file must be a leading-dot path so source-parity "
            "comparators verify it as an authenticated derived artifact"
        )
    _, full = source_file(args.repo_root, rel)
    with open(full, "rb") as fh:
        placeholder = fh.read(RELEASE_MANIFEST_MAX_BYTES + 1)
    if len(placeholder) > RELEASE_MANIFEST_MAX_BYTES:
        raise DeployContractError("release manifest placeholder exceeds byte bound")
    doc = _strict_release_json(placeholder)
    if (
        not isinstance(doc, dict)
        or doc.get("kind") != RELEASE_MANIFEST_KIND
        or doc.get("status") != RELEASE_MANIFEST_PLACEHOLDER_STATUS
    ):
        raise DeployContractError(
            "release manifest file must be the committed "
            f"{RELEASE_MANIFEST_PLACEHOLDER_STATUS} placeholder"
        )
    served_rel, served_full = source_file(
        args.repo_root, args.release_served_artifact or ""
    )
    api_rel, api_full = source_file(args.repo_root, args.release_api_contract or "")
    with open(served_full, "rb") as fh:
        served_sha = sha256(fh.read())
    with open(api_full, "rb") as fh:
        api_sha = sha256(fh.read())
    model_identity = release_model_identity(
        dockerfile_text, getattr(args, "release_model_identity_args", "")
    )
    deployment_identity = f"{args.hf_repo}@{source_sha}"
    if not _RELEASE_IMMUTABLE_ID_RE.fullmatch(deployment_identity):
        raise DeployContractError("release deployment identity is malformed")
    release_id = f"{args.hf_repo.split('/')[-1].lower()}-{source_sha[:12]}"
    runtime = {
        "served_frontend_sha256": served_sha,
        "api_contract_sha256": api_sha,
        "model_identity": model_identity,
        "deployment_identity": deployment_identity,
    }
    document = {
        "kind": RELEASE_MANIFEST_KIND,
        "status": RELEASE_MANIFEST_GENERATED_STATUS,
        "release_id": release_id,
        "generated_at": _source_commit_time(args.repo_root, source_sha),
        "source": {"git_commit": source_sha, "git_ref": "refs/heads/main"},
        "runtime": runtime,
        "api_contract_source": api_rel,
        "honesty": {
            "never_hardcoded": True,
            "missing_values_stay_unknown": True,
            "generator": "szl-holdings/.github hf_deploy_from_dockerfile.py",
            "served_frontend_basis": f"sha256 of committed {served_rel} bytes COPYed into the image",
            "api_contract_basis": f"sha256 of committed {api_rel}",
            "model_identity_basis": "Dockerfile ARG defaults " + str(args.release_model_identity_args),
            "deployment_identity_basis": "target Space id @ exact source git SHA",
            "generated_at_basis": "source commit committer time",
        },
    }
    content = json.dumps(document, indent=2, sort_keys=True) + "\n"
    variables = {name: runtime[key] for key, name in RELEASE_RUNTIME_VARIABLES}
    variables["SZL_RELEASE_ID"] = release_id
    variables["SZL_RELEASE_COMMIT"] = source_sha
    return rel, content, variables


def _dockerignore_pattern_regex(pattern, *, rooted=False):
    """Compile Docker patternmatcher wildcards for slash-delimited repo paths."""
    pieces = ["^(?:.*/)?" if not rooted and "/" not in pattern else "^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    index += 1
                    pieces.append("(?:.*/)?")
                else:
                    pieces.append(".*")
                continue
            pieces.append("[^/]*")
        elif char == "?":
            pieces.append("[^/]")
        elif char == "[":
            end = index + 1
            if end < len(pattern) and pattern[end] in ("!", "^"):
                end += 1
            if end < len(pattern) and pattern[end] == "]":
                end += 1
            while end < len(pattern) and pattern[end] != "]":
                end += 1
            if end >= len(pattern):
                raise DeployContractError(
                    f"invalid Docker ignore pattern: {pattern!r}"
                )
            content = pattern[index + 1 : end]
            if "/" in content:
                raise DeployContractError(
                    f"invalid Docker ignore character class: {pattern!r}"
                )
            if content.startswith("!"):
                content = "^" + content[1:]
            elif content.startswith("^"):
                content = "\\" + content
            pieces.append("[" + content + "]")
            index = end
        elif char == "\\":
            index += 1
            if index >= len(pattern):
                raise DeployContractError(
                    f"invalid trailing escape in Docker ignore pattern: {pattern!r}"
                )
            pieces.append(re.escape(pattern[index]))
        else:
            pieces.append(re.escape(char))
        index += 1
    pieces.append("$")
    try:
        return re.compile("".join(pieces))
    except re.error as exc:
        raise DeployContractError(
            f"invalid Docker ignore pattern: {pattern!r}"
        ) from exc


def _dockerignore_patterns(ignore_path, *, runtime=False):
    """Load normalized patternmatcher rules from one effective ignore file."""
    with open(ignore_path, "rb") as fh:
        data = fh.read(262145)
    if len(data) > 262144:
        raise DeployContractError("Docker ignore file exceeds 256 KiB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DeployContractError("Docker ignore file is not valid UTF-8") from exc

    patterns = []
    for raw_line in text.splitlines():
        if raw_line.startswith("#"):
            continue
        pattern = raw_line.strip()
        if not pattern:
            continue
        negated = pattern.startswith("!")
        if negated:
            pattern = pattern[1:].strip()
            if not pattern:
                raise DeployContractError(
                    "Docker ignore file contains an empty negation"
                )
        pattern = posixpath.normpath(pattern).strip("/")
        if pattern in ("", "."):
            continue
        if runtime and (any(c in pattern for c in "[]\\") or any(
                "**" in component and component != "**" for component in pattern.split("/"))):
            raise DeployContractError("unsupported runtime Docker ignore pattern")
        patterns.append((negated, _dockerignore_pattern_regex(pattern, rooted=runtime)))
    return patterns


def runtime_context_ignored(path, patterns):
    """Ordered, root-relative supported Docker rules, including parent matches.

    A later exception can restore a child of an ignored directory. Unlike
    gitignore, an unqualified literal is rooted; **/ explicitly adds depth.
    Unsupported pattern syntax is rejected while loading runtime rules.
    See moby/patternmatcher MatchesOrParentMatches and Docker build-context docs.
    """
    parts = path.split("/")
    candidates = ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]
    ignored = False
    for negated, pattern in patterns:
        if any(pattern.fullmatch(candidate) for candidate in candidates):
            ignored = not negated
    return ignored


def _effective_dockerignore(repo_root, dockerfile_rel):
    """Resolve Dockerfile-specific precedence over the root ignore file."""
    candidates = (dockerfile_rel + ".dockerignore", ".dockerignore")
    root = os.path.realpath(repo_root)
    for rel in candidates:
        requested = os.path.join(root, *rel.split("/"))
        if not os.path.lexists(requested):
            continue
        normalized, full = source_file(repo_root, rel)
        return normalized, full
    return None, None


def source_revision_is_dockerignored(repo_root, dockerfile_rel, revision_rel):
    """Return the effective ignore file when Docker removes the revision path."""
    ignore_rel, ignore_path = _effective_dockerignore(repo_root, dockerfile_rel)
    if ignore_path is None:
        return None

    path = normalize_repo_path(revision_rel, label="source revision file")
    parents = path.split("/")[:-1]
    parent_candidates = [
        "/".join(parents[: index + 1])
        for index in range(len(parents))
    ]
    candidates = [path] + parent_candidates
    ignored = {candidate: False for candidate in candidates}
    for negated, pattern in _dockerignore_patterns(ignore_path):
        for candidate in candidates:
            if pattern.fullmatch(candidate):
                ignored[candidate] = not negated
    return ignore_rel if any(ignored.values()) else None


def read_source_bytes(repo_root, target_path, meta):
    """Read the GitHub source mapped to an HF target path."""
    if "generated_content_utf8" in meta:
        return str(meta["generated_content_utf8"]).encode("utf-8")
    source_path = meta.get("source_path") or target_path
    _, full = source_file(repo_root, source_path)
    with open(full, "rb") as fh:
        return fh.read()


# --------------------------------------------------------------------------- #
# git blob sha1 (content identity, matches GitHub/HF tree OIDs)
# --------------------------------------------------------------------------- #
def git_blob_sha1(data: bytes) -> str:
    h = hashlib.sha1()
    h.update(b"blob " + str(len(data)).encode() + b"\0")
    h.update(data)
    return h.hexdigest()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- #
# Dockerfile COPY parsing (shared logic with hf_module_drift_check.py)
# --------------------------------------------------------------------------- #

def is_remote_add_source(source):
    """Return True when Docker resolves an ADD source outside build context."""
    value = str(source or "").strip()
    if not value:
        return False
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme.lower() in {"http", "https", "git", "ssh"} and parsed.netloc:
        return True
    return bool(re.fullmatch(r"[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:.+", value))


def parse_copy_sources(dockerfile_text, *, eligible_sources=None):
    """Return repository build-context sources from COPY and local ADD.

    Line continuations, flags, JSON form, directories, files, and globs are
    retained. Multi-stage ``COPY --from`` and remote ``ADD`` inputs are
    excluded because Docker resolves them outside the repository context.
    """
    logical = []
    buf = ""
    for raw in dockerfile_text.splitlines():
        line = raw.rstrip("\n")
        stripped = line.strip()
        if not buf and (stripped.startswith("#") or stripped == ""):
            continue
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        buf += line
        logical.append(buf)
        buf = ""
    if buf:
        logical.append(buf)

    sources = []
    revision_eligible = []
    for line in logical:
        match = re.match(r"^\s*(COPY|ADD)\s+(.*)$", line, re.IGNORECASE)
        if not match:
            continue
        instruction = match.group(1).upper()
        rest = match.group(2).strip()
        if rest.startswith("["):
            try:
                array = json.loads(rest)
            except json.JSONDecodeError as exc:
                raise DeployContractError(
                    f"malformed JSON-form Dockerfile instruction: {line.strip()}"
                ) from exc
            if not isinstance(array, list) or len(array) < 2 or not all(
                isinstance(item, str) for item in array
            ):
                raise DeployContractError(
                    f"invalid JSON-form Dockerfile instruction: {line.strip()}"
                )
            context_sources = array[:-1]
            if instruction == "ADD":
                context_sources = [
                    source
                    for source in context_sources
                    if not is_remote_add_source(source)
                ]
            sources.extend(context_sources)
            revision_eligible.extend(context_sources)
            continue

        tokens = rest.split()
        skip = False
        has_exclude = False
        clean = []
        for token in tokens:
            if token.startswith("--"):
                if token.lower().startswith("--from"):
                    skip = True
                if token.lower().startswith("--exclude"):
                    has_exclude = True
                continue
            clean.append(token)
        if skip:
            continue
        if len(clean) < 2:
            raise DeployContractError(
                "COPY/ADD instruction has no complete source/destination pair: "
                f"{line.strip()}"
            )
        context_sources = clean[:-1]
        if instruction == "ADD":
            context_sources = [
                source
                for source in context_sources
                if not is_remote_add_source(source)
            ]
        for source in context_sources:
            normalized = source
            while normalized.startswith("./"):
                normalized = normalized[2:]
            if normalized in ("", "."):
                raise DeployContractError(
                    "bare `COPY . <dest>` / `ADD . <dest>` is forbidden: "
                    "the deployer requires an explicit curated source set"
                )
        sources.extend(context_sources)
        if not has_exclude:
            revision_eligible.extend(context_sources)

    def normalized_unique(raw_sources):
        out, seen = [], set()
        for source in raw_sources:
            source = source.strip()
            while source.startswith("./"):
                source = source[2:]
            if source in ("", "."):
                raise DeployContractError(
                    "bare `COPY . <dest>` / `ADD . <dest>` is forbidden: "
                    "the deployer requires an explicit curated source set"
                )
            if source and source not in seen:
                seen.add(source)
                out.append(source)
        return out

    out = normalized_unique(sources)
    if eligible_sources is not None:
        eligible_sources.extend(normalized_unique(revision_eligible))
    return out

# --------------------------------------------------------------------------- #
# Local checkout -> path -> blob sha1 (the GitHub source-of-truth side)
# --------------------------------------------------------------------------- #
def local_tree(repo_root):
    out = {}
    root = os.path.abspath(repo_root)
    for dirpath, dirnames, filenames in os.walk(root):
        parts = dirpath.split(os.sep)
        if ".git" in parts:
            continue
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                with open(full, "rb") as fh:
                    out[rel] = git_blob_sha1(fh.read())
            except OSError:
                continue
    return out


def expand_sources(sources, tree):
    """COPY sources (file / dir / glob) -> concrete tracked file set, with the
    matched COPY source recorded per file so prune can scope to managed dirs."""
    paths = set(tree)
    targets = {}
    unresolved = []
    for src in sources:
        s = src.rstrip("/")
        if s in paths:
            targets[s] = s
            continue
        pref = s + "/"
        members = {p for p in paths if p.startswith(pref)}
        if members:
            for m in members:
                targets[m] = s
            continue
        if any(ch in s for ch in "*?["):
            globbed = {p for p in paths if fnmatch.fnmatch(p, s)}
            if globbed:
                for g in globbed:
                    targets[g] = s
                continue
        unresolved.append(src)
    return targets, unresolved


# --------------------------------------------------------------------------- #
# README front-matter preservation
# --------------------------------------------------------------------------- #
def load_readme(path):
    """Return README bytes. Front-matter (--- ... ---) is preserved verbatim; we
    only assert it carries `sdk: docker` so the Space does not CONFIG_ERROR."""
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8", "replace")
    if text.startswith("---"):
        seg = text.split("\n---", 1)
        fm = seg[0]
        if "sdk:" not in fm:
            print("::warning::README front-matter has no `sdk:` line; HF Space "
                  "may CONFIG_ERROR (founder: confirm the Space card).")
    else:
        print("::warning::README has NO YAML front-matter; HF docker Space "
              "REQUIRES `sdk: docker` + `app_port`. Pushing as-is (founder action: "
              "add front-matter to README.md).")
    return raw


# --------------------------------------------------------------------------- #
# HF HTTP (stdlib, retry) -- for attestation + live route closure
# --------------------------------------------------------------------------- #
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Transport limits are independent from source/byte/route admission. Oversize
# responses remain failures; they are never truncated and reported as verified.
HTTP_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
HTTP_MAX_ERROR_BYTES = 64 * 1024
HTTP_MAX_RETRY_DELAY_S = 30.0
HTTP_MAX_ATTEMPTS = 10


class _ReadContractError(RuntimeError):
    """A bounded read failed its transport contract; never retry as a write."""


def _read_origin(url):
    """Validate a fixed HF HTTPS read destination without reflecting its URL."""
    try:
        if (not isinstance(url, str) or not url or
                any(ord(c) <= 32 or ord(c) == 127 for c in url) or
                "\\" in url):
            raise ValueError
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username is not None or
                parsed.password is not None or parsed.fragment or
                parsed.port not in (None, 443) or not host.isascii() or
                not re.fullmatch(r"[a-z0-9]+(?:[a-z0-9.-]*[a-z0-9])?", host)):
            raise ValueError
        if not (host == "huggingface.co" or host.endswith(".huggingface.co") or
                host == "hf.co" or host.endswith(".hf.co") or
                host.endswith(".hf.space")):
            raise ValueError
        return ("https", host, 443)
    except (ValueError, TypeError, AttributeError):
        raise _ReadContractError("HF read destination is outside the HTTPS contract") from None


class _HubReadRedirect(urllib.request.HTTPRedirectHandler):
    """Allow HF delivery redirects without forwarding management credentials."""
    def http_error_302(self, req, fp, code, msg, headers):
        # urllib's default redirect implementation drains fp.read() without a
        # byte bound. This dedicated GET opener uses no shared connection pool:
        # close the redirect response instead and let the stdlib retain its
        # redirect-count, method, relative-URL and loop-detection machinery.
        fp.close()
        if not (headers.get("Location") or headers.get("URI")):
            raise _ReadContractError("Hub redirect has no destination")
        with io.BytesIO(b"") as empty:
            return super().http_error_302(req, empty, code, msg, headers)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before = _read_origin(req.full_url)
        destination = urllib.parse.urljoin(req.full_url, newurl)
        after = _read_origin(destination)
        # Public application routes use _NoRedirect instead. File delivery may
        # follow HF-owned HTTPS locations, never an arbitrary external origin.
        if after[1].endswith(".hf.space"):
            raise _ReadContractError("Hub file redirect cannot enter an application")
        redirected = super().redirect_request(
            req, fp, code, msg, headers, destination
        )
        if redirected is not None:
            for key in tuple(dict(redirected.header_items())):
                lower = key.lower()
                if (lower in {"cookie", "proxy-authorization", "host"} or
                        (lower == "authorization" and
                         not (before == after == ("https", "huggingface.co", 443)))):
                    redirected.remove_header(key)
        return redirected


def _bounded_http_body(response, limit):
    """Read at most limit+1 bytes, reject malformed length and early EOF."""
    headers = getattr(response, "headers", None) or {}
    lengths = (headers.get_all("Content-Length", [])
               if hasattr(headers, "get_all") else
               [headers["Content-Length"]] if "Content-Length" in headers else [])
    declared = None
    if lengths:
        if (len(lengths) != 1 or not isinstance(lengths[0], str) or
                re.fullmatch(r"[0-9]{1,20}", lengths[0].strip()) is None):
            raise _ReadContractError("invalid HTTP Content-Length")
        declared = int(lengths[0].strip())
        if declared > limit:
            raise _ReadContractError("HTTP response exceeds byte limit")
    body = bytearray()
    while True:
        chunk = response.read(min(65536, limit + 1 - len(body)))
        if not isinstance(chunk, bytes):
            raise _ReadContractError("HTTP response body is not bytes")
        if not chunk:
            break
        body.extend(chunk)
        if len(body) > limit:
            raise _ReadContractError("HTTP response exceeds byte limit")
    if declared is not None and len(body) != declared:
        raise _ReadContractError("HTTP response length does not match declaration")
    return bytes(body)


def _http_retry_delay(headers, attempt):
    fallback = min(HTTP_MAX_RETRY_DELAY_S, 2.0 * (2 ** attempt))
    raw = (headers or {}).get("Retry-After")
    if raw is None:
        return fallback
    try:
        if not isinstance(raw, str) or len(raw) > 128:
            return fallback
        value = float(raw)
        if not math.isfinite(value) or value < 0:
            return fallback
        return min(HTTP_MAX_RETRY_DELAY_S, value)
    except (ValueError, OverflowError):
        return fallback


def _immutable_hub_file_read(origin, parsed):
    """Admit only canonical, immutable Space file paths for 499 retries."""
    if (origin != ("https", "huggingface.co", 443) or parsed.query or
            re.fullmatch(
                r"/spaces/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/resolve/[0-9a-f]{40}/[^?#]+",
                parsed.path,
            ) is None):
        return False
    # Check each segment before and after decoding, including nested escapes.
    # A path normalizer must not turn an admitted URL into a mutable/API path.
    # Ordinary encoded file names (spaces, Unicode, percent signs) remain valid.
    for segment in parsed.path.split("/")[1:]:
        while True:
            if segment in {"", ".", ".."} or "/" in segment or "\\" in segment:
                return False
            try:
                decoded = urllib.parse.unquote(segment, errors="strict")
            except UnicodeDecodeError:
                return False
            if decoded == segment:
                break
            segment = decoded
    return True


def _http(url, headers=None, retries=6, follow_redirects=True):
    """GET with bounded bodies/retries and management-origin authentication.

    Each socket operation has the existing 45-second timeout. This is not a
    strict whole-call wall-clock deadline; the workflow deadline is separate.
    Mutating SDK operations are deliberately outside this read-only helper.
    """
    if type(retries) is not int or not 1 <= retries <= HTTP_MAX_ATTEMPTS:
        raise _ReadContractError("HTTP read attempts must be an integer from 1 to 10")
    if type(follow_redirects) is not bool:
        raise _ReadContractError("HTTP redirect policy must be boolean")
    origin = _read_origin(url)
    parsed = urllib.parse.urlsplit(url)
    # A cancelled immutable Hub file read may be retried without changing the
    # artifact being verified. Do not extend 499 retries to APIs, mutable refs,
    # public application routes, or signed/query-bearing delivery URLs.
    immutable_file_read = _immutable_hub_file_read(origin, parsed)
    hdrs = dict(UA)
    seen = set()
    for key, value in (headers or {}).items():
        if (not isinstance(key, str) or not isinstance(value, str) or
                re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key) is None or
                any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise _ReadContractError("invalid HTTP request header")
        lower = key.lower()
        if lower in seen or lower in {"cookie", "proxy-authorization", "host"}:
            raise _ReadContractError("HTTP credential/header boundary rejected request")
        if lower == "authorization" and origin != ("https", "huggingface.co", 443):
            raise _ReadContractError("Hub authentication cannot enter another origin")
        seen.add(lower)
        hdrs[key] = value
    handler = _HubReadRedirect() if follow_redirects else _NoRedirect()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), handler)
    last = "unavailable"
    for attempt in range(retries):
        retry_delay = min(HTTP_MAX_RETRY_DELAY_S, 1.5 * (attempt + 1))
        try:
            req = urllib.request.Request(url, headers=hdrs, method="GET")
            with opener.open(req, timeout=45) as resp:
                return resp.status, _bounded_http_body(resp, HTTP_MAX_RESPONSE_BYTES)
        except urllib.error.HTTPError as exc:
            try:
                retryable = (exc.code == 429 or 500 <= exc.code < 600 or
                             (exc.code == 499 and immutable_file_read))
                if not retryable:
                    return exc.code, _bounded_http_body(exc, HTTP_MAX_ERROR_BYTES)
                last = "HTTP_" + str(exc.code)
                retry_delay = _http_retry_delay(exc.headers, attempt)
            finally:
                exc.close()
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            # Provider exception text and signed URLs can carry credentials.
            last = "transport_unavailable"
        # There is no reason to sleep after the final attempt. In particular,
        # public probes request one inner attempt and own their outer retry.
        if attempt + 1 < retries:
            time.sleep(retry_delay)
    raise _ReadContractError(
        f"HF GET unavailable after {retries} attempts ({last})"
    ) from None


def hf_resolve(hf_repo, path, ref="main"):
    url = f"{HF_HOST}/spaces/{hf_repo}/resolve/{ref}/{urllib.parse.quote(path)}"
    return _http(url, headers=_auth_headers())


def _auth_headers():
    tok = os.environ.get("HF_TOKEN")
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def hf_space_state(hf_repo):
    """Return the public Space API's exact (stage, sha) deployment identity."""
    url = f"{HF_HOST}/api/spaces/{hf_repo}"
    status, body = _http(url, headers=_auth_headers())
    if status != 200:
        raise RuntimeError(f"Space API returned HTTP {status}: {url}")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Space API returned invalid JSON: {url}") from exc
    return (payload.get("runtime") or {}).get("stage"), payload.get("sha")


def restart_space(hf_repo, expected_sha):
    """Restart one governed Space only while its exact published SHA is current."""
    hf_live_origin(hf_repo)
    token = os.environ.get("HF_TOKEN", "").rstrip("\r\n")
    if not token:
        raise DeployContractError("HF_TOKEN is required to restart a Space")
    if not re.fullmatch(r"[0-9a-f]{40}", str(expected_sha or "")):
        raise DeployContractError(
            "restart requires manifest.hf_commit_oid as an exact 40-character SHA"
        )

    current_stage, current_sha = hf_space_state(hf_repo)
    if current_sha != expected_sha:
        raise DeployContractError(
            "refusing to restart a Space that advanced after publication: "
            f"expected={expected_sha!r} current={current_sha!r}"
        )

    from huggingface_hub import HfApi  # lazy: only required for mutation

    runtime = HfApi(token=token).restart_space(repo_id=hf_repo, token=token)
    stage = getattr(runtime, "stage", None)
    print(
        f"Restart requested for {hf_repo}@{expected_sha}; "
        f"runtime stage {current_stage!r} -> {stage!r}"
    )
    return stage


def restart_from_manifest(manifest_path, requested_hf_repo=""):
    """Bind a restart request to the exact immutable deployment manifest."""
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise DeployContractError(
            f"restart manifest is unavailable or invalid: {manifest_path!r}"
        ) from exc
    manifest_repo = str(manifest.get("hf_repo") or "")
    if requested_hf_repo and requested_hf_repo != manifest_repo:
        raise DeployContractError(
            "restart target differs from deployment manifest: "
            f"requested={requested_hf_repo!r} manifest={manifest_repo!r}"
        )
    return restart_space(manifest_repo, manifest.get("hf_commit_oid"))


def normalize_smoke_paths(value=None):
    """Validate relative live-app paths; callers can never select another host."""
    if value is None or value == "":
        raw_paths = ["/"]
    elif isinstance(value, str):
        try:
            raw_paths = json.loads(value)
        except json.JSONDecodeError as exc:
            raise DeployContractError(
                "--smoke-paths must be a JSON array of same-host absolute paths"
            ) from exc
    else:
        raw_paths = value
    if not isinstance(raw_paths, list) or not raw_paths:
        raise DeployContractError("smoke_paths must be a non-empty JSON array")

    paths, seen = [], set()
    for raw in raw_paths:
        if not isinstance(raw, str) or not raw:
            raise DeployContractError("each smoke path must be a non-empty string")
        if "\\" in raw or any(ord(ch) < 32 for ch in raw):
            raise DeployContractError(f"unsafe smoke path: {raw!r}")
        parsed = urllib.parse.urlsplit(raw)
        if (parsed.scheme or parsed.netloc or not parsed.path.startswith("/") or
                parsed.path.startswith("//") or parsed.fragment):
            raise DeployContractError(
                f"smoke path must be same-host, absolute-path-only, and fragment-free: {raw!r}"
            )
        normalized = urllib.parse.urlunsplit(("", "", parsed.path,
                                              parsed.query, ""))
        if normalized not in seen:
            seen.add(normalized)
            paths.append(normalized)
    return paths


def hf_live_origin(hf_repo):
    parts = hf_repo.split("/")
    if len(parts) != 2 or not all(parts):
        raise DeployContractError(
            f"HF Space id must be exactly <owner>/<name>: {hf_repo!r}"
        )
    subdomain = re.sub(r"[^a-z0-9-]+", "-", "-".join(parts).lower()).strip("-")
    if not subdomain:
        raise DeployContractError(f"HF Space id has no usable app hostname: {hf_repo!r}")
    return f"https://{subdomain}.hf.space"


def wait_for_expected_runtime(hf_repo, expected_sha, timeout, poll_interval=15):
    """Require the exact pushed commit to reach the exact RUNNING stage."""
    timeout = max(0, int(timeout or 0))
    deadline = time.monotonic() + timeout
    first = True
    last_stage = last_sha = None
    last_error = None
    while first or time.monotonic() < deadline:
        first = False
        try:
            last_stage, last_sha = hf_space_state(hf_repo)
            last_error = None
            print(f"   runtime stage: {last_stage}   api sha: {last_sha}")
            if last_stage == "RUNNING" and last_sha == expected_sha:
                return True
            if last_sha == expected_sha and last_stage in TERMINAL_RUNTIME_STAGES:
                print(f"::error::Space {hf_repo}@{expected_sha} is in {last_stage}.")
                return False
        except RuntimeError as exc:
            last_error = str(exc)
            print(f"::warning::Space runtime identity unavailable: {last_error}")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(float(poll_interval), remaining))

    detail = (f"last stage={last_stage!r} sha={last_sha!r}" if not last_error
              else f"last error={last_error}")
    print(f"::error::Timed out waiting for {hf_repo} to report exact RUNNING "
          f"commit {expected_sha}; {detail}")
    return False


def probe_smoke_routes(hf_repo, smoke_paths, retries=6, delay=5, expected_revision=None):
    """Probe the public application, not a Hub-authenticated tenant session.

    HF_TOKEN belongs to Hub control/file APIs, not the application's bearer
    namespace. A public route must pass without it; a private or authenticated
    route remains a failure here and needs its own application-owned contract.
    Redirect, non-200, empty-body, source, and immutable-byte gates are unchanged.
    """
    paths = normalize_smoke_paths(smoke_paths)
    if expected_revision is not None and re.fullmatch(r"[0-9a-f]{40}", expected_revision) is None:
        raise DeployContractError("expected_revision must be an exact lowercase 40-character SHA")
    origin = hf_live_origin(hf_repo)
    failures = []
    for path in paths:
        url = origin + path
        last_status = None
        last_detail = "not attempted"
        for attempt in range(max(1, int(retries))):
            try:
                status, body = _http(
                    url, headers={"Cache-Control": "no-cache"}, retries=1,
                    follow_redirects=False,
                )
                last_status = status
                last_detail = f"HTTP {status}, {len(body)} bytes"
                if status == 200 and body:
                    revision_mismatch = (
                        path == "/api/source-revision" and expected_revision is not None
                        and body != (expected_revision + "\n").encode("utf-8")
                    )
                    if not revision_mismatch:
                        print(f"   smoke OK: {path} (HTTP 200, {len(body)} bytes)")
                        break
                    last_detail = f"source revision mismatch: expected {expected_revision}"
            except RuntimeError as exc:
                last_detail = str(exc)
            if attempt + 1 < max(1, int(retries)):
                time.sleep(float(delay))
        else:
            failures.append((path, last_status, last_detail))
    return failures


# --------------------------------------------------------------------------- #
# derive: Dockerfile -> deploy manifest (no network, no push)
# --------------------------------------------------------------------------- #
RUNTIME_MARKER = ".szl-runtime-marker.json"


def runtime_identity_marker(args):
    """Unique publication selector; no credentials or self-issued authority."""
    if (args.github_repo != "szl-holdings/a11oy" or args.hf_repo != "SZLHOLDINGS/a11oy"
            or not getattr(args, "require_default_branch_tip", False)
            or not re.fullmatch(r"[0-9a-f]{40}", args.source_sha or "")):
        raise DeployContractError("runtime identity requires canonical A11oy protected source")
    run, attempt = os.environ.get("GITHUB_RUN_ID", ""), os.environ.get("GITHUB_RUN_ATTEMPT", "")
    publisher = os.environ.get("RUNTIME_IDENTITY_PUBLISHER_SHA", "")
    if not (run.isascii() and run.isdigit() and int(run) > 0
            and attempt.isascii() and attempt.isdigit() and int(attempt) > 0
            and re.fullmatch(r"[0-9a-f]{40}", publisher)):
        raise DeployContractError("runtime identity requires exact publisher run, attempt and revision")
    marker = {"schema": "szl.runtime-source-marker/v1", "source_repository": args.github_repo,
            "source_sha": args.source_sha, "target": args.hf_repo, "run_id": int(run),
            "run_attempt": int(attempt), "publisher_sha": publisher}
    approved = str(getattr(args, "approved_manifest", "") or "")
    transaction = any(getattr(args, name, "") for name in (
        "expected_hf_parent", "operation_id", "expected_manifest_sha256", "transaction_journal"))
    if transaction and not approved:
        raise DeployContractError("runtime identity transaction requires --approved-manifest")
    if approved:
        marker["nonce"] = approved_runtime_nonce(args, marker)
    else:
        marker["nonce"] = secrets.token_hex(32)
    return marker


def approved_runtime_nonce(args, context):
    """Reuse only a validated selector nonce, never approved source/catalog bytes."""
    if not all(getattr(args, name, "") for name in (
            "expected_hf_parent", "operation_id", "expected_manifest_sha256", "transaction_journal")):
        raise DeployContractError("approved runtime manifest requires all transaction options")
    expected = str(args.expected_manifest_sha256)
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise DeployContractError("approved runtime manifest requires exact expected digest")
    requested = os.path.abspath(args.approved_manifest)
    resolved = os.path.realpath(requested)
    if os.path.normcase(requested) != os.path.normcase(resolved):
        raise DeployContractError("approved runtime manifest must not traverse symlinks")
    output = str(getattr(args, "manifest_out", "") or "")
    if output and (os.path.normcase(os.path.realpath(output)) == os.path.normcase(resolved)
                   or (os.path.exists(output) and os.path.samefile(output, resolved))):
        raise DeployContractError("manifest output must not replace the approved plan")
    limit = 16 * 1024 * 1024
    try:
        fd = os.open(requested, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise DeployContractError("approved runtime manifest is not a bounded regular file")
            data = handle.read(limit + 1)
    except OSError as exc:
        raise DeployContractError("approved runtime manifest is unavailable") from exc
    if len(data) > limit:
        raise DeployContractError("approved runtime manifest exceeds byte bound")
    try:
        plan = strict_json(data)
        actual = manifest_identity(plan) if type(plan) is dict else None
    except (ValueError, TypeError, RecursionError) as exc:
        raise DeployContractError("approved runtime manifest must be bounded JSON") from exc
    if (type(plan) is not dict or plan.get("manifest_sha256") != expected
            or actual != expected):
        raise DeployContractError("approved runtime manifest digest mismatch")
    marker = plan.get("runtime_identity")
    if (type(marker) is not dict or set(marker) != set(context) | {"nonce", "catalog"}
            or type(marker.get("catalog")) is not dict or not 0 < len(marker["catalog"]) <= 10000
            or not isinstance(marker.get("nonce"), str) or not re.fullmatch(r"[0-9a-f]{64}", marker["nonce"])
            or any(type(marker.get(key)) is not type(value) or marker[key] != value for key, value in context.items())):
        raise DeployContractError("approved runtime selector differs from this source/run/attempt/publisher")
    return marker["nonce"]


def runtime_copy_catalog(dockerfile_text, files, *, ignored_sources=frozenset()):
    """Map the final stage's unchanged source COPY files beneath /app.

    This is not an image/dependency attestation. Ambiguous Docker constructs
    are refused rather than guessed; later COPY instructions replace earlier
    destinations exactly as in Docker. Build-generated files are out of scope.
    """
    # A Python `from ... import ...` in a RUN heredoc is not a Docker FROM.
    # Consume heredocs before looking at any Docker instruction.
    lines, pending = [], []
    for line in re.sub(r"\\\r?\n", " ", dockerfile_text).splitlines():
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        lines.append(line)
        if re.match(r"^\s*RUN\s", line, re.I):
            pending = [m[0] or m[1] or m[2] for m in re.findall(
                r"<<-?(?:'([A-Za-z_][A-Za-z0-9_]*)'|\"([A-Za-z_][A-Za-z0-9_]*)\"|([A-Za-z_][A-Za-z0-9_]*))", line)]
    if pending:
        raise DeployContractError("unterminated runtime Docker heredoc")
    catalog, workdir, marker_destination, directories = {}, "/", None, {"/"}
    marker_path = "/tmp/" + RUNTIME_MARKER

    def add_directory(path):
        if path == marker_path or path.startswith(marker_path + "/"):
            raise DeployContractError("runtime directory overlaps the reserved marker file")
        while path not in directories:
            if path.startswith("/app/") and path[len("/app/"):] in catalog:
                raise DeployContractError("runtime COPY file/directory collision")
            directories.add(path)
            path = posixpath.dirname(path)

    for line in lines:
        match = re.match(r"^\s*(FROM|WORKDIR|COPY|ADD)\s+(.*)$", line, re.I)
        if not match:
            continue
        kind, rest = match[1].upper(), match[2].strip()
        if kind == "FROM":
            catalog, workdir, marker_destination, directories = {}, "/", None, {"/"}
            continue
        if kind == "WORKDIR":
            if "$" in rest or "\\" in rest or " " in rest:
                raise DeployContractError("runtime WORKDIR must be literal")
            workdir = posixpath.normpath(posixpath.join(workdir, rest))
            add_directory(workdir)
            continue
        flags = []
        while rest.startswith("--"):
            flag, sep, rest = rest.partition(" ")
            if not sep:
                raise DeployContractError("invalid runtime COPY flags")
            flags.append(flag)
            rest = rest.lstrip()
        tokens = json.loads(rest) if rest.startswith("[") else rest.split()
        if not isinstance(tokens, list) or len(tokens) < 2 or not all(type(x) is str for x in tokens):
            raise DeployContractError("invalid runtime COPY")
        sources, destination = tokens[:-1], tokens[-1]
        if any("$" in x or "\\" in x or ".." in x.split("/") for x in tokens):
            raise DeployContractError("runtime COPY paths must be literal and contained")
        target = posixpath.normpath(posixpath.join(workdir, destination))
        if RUNTIME_MARKER in sources:
            if kind != "COPY" or flags:
                raise DeployContractError("runtime marker requires literal local COPY")
            marker_destination = (posixpath.join(target, RUNTIME_MARKER)
                                  if destination.endswith("/") or target in directories else target)
        # The fixed marker is outside /app, but its COPY mapping must remain
        # unambiguous and must not be shadowed by a directory or another file.
        if (target == marker_path or target.startswith(marker_path + "/")
                or marker_path.startswith(target.rstrip("/") + "/")):
            if kind != "COPY" or any(not f.startswith(("--chown=", "--chmod=")) for f in flags):
                raise DeployContractError("runtime marker overlap requires literal local COPY")
            for raw_source in sources:
                source = raw_source.removeprefix("./").rstrip("/")
                is_marker = source == RUNTIME_MARKER
                if any(c in source for c in "*?[") or source in ("", "."):
                    raise DeployContractError("ambiguous runtime marker overlap")
                directory = not is_marker and source not in files
                matches = ([path for path in files if path.startswith(source + "/")]
                           if directory else [source])
                matches = [path for path in matches if path not in ignored_sources]
                if not matches or (len(sources) > 1 and not destination.endswith("/")):
                    raise DeployContractError("ambiguous runtime marker overlap")
                target_directory = directory or destination.endswith("/") or target in directories
                if target_directory:
                    add_directory(target)
                for path in matches:
                    suffix = path[len(source) + 1:] if directory else posixpath.basename(source)
                    full = posixpath.join(target, suffix) if target_directory else target
                    if is_marker:
                        if flags or full != marker_path:
                            raise DeployContractError("runtime marker requires its fixed literal COPY path")
                        marker_destination = full
                    elif (full == marker_path or full.startswith(marker_path + "/")
                          or marker_path.startswith(full.rstrip("/") + "/")):
                        raise DeployContractError("runtime COPY overlaps the reserved marker file")
                    add_directory(posixpath.dirname(full))
        if target != "/app" and not target.startswith("/app/"):
            continue
        if kind != "COPY" or any(not f.startswith(("--chown=", "--chmod=")) for f in flags):
            raise DeployContractError("runtime /app catalog requires literal local COPY")
        for raw_source in sources:
            source = raw_source.removeprefix("./").rstrip("/")
            if any(c in source for c in "*?[") or source in ("", "."):
                raise DeployContractError("runtime COPY globs/whole context are unsupported")
            if source == RUNTIME_MARKER:
                marker_destination = (posixpath.join(target, source)
                                      if destination.endswith("/") or target in directories else target)
                continue
            directory = source not in files
            if not directory and source in ignored_sources:
                raise DeployContractError("explicit runtime COPY source is Docker-ignored: " + source)
            matches = [path for path in files if path.startswith(source + "/")
                       and path not in ignored_sources] if directory else [source]
            if not matches or (len(sources) > 1 and not destination.endswith("/")):
                raise DeployContractError("ambiguous runtime COPY destination")
            target_directory = directory or destination.endswith("/") or target in directories
            if target_directory:
                add_directory(target)
            for path in matches:
                suffix = path[len(source) + 1:] if directory else posixpath.basename(source)
                full = posixpath.join(target, suffix) if target_directory else target
                if full in directories:
                    raise DeployContractError("runtime COPY would overwrite a directory with a file")
                add_directory(posixpath.dirname(full))
                relative = posixpath.relpath(full, "/app")
                if relative in (".", "..") or relative.startswith("../"):
                    raise DeployContractError("runtime COPY escapes /app")
                meta = files[path]
                catalog[relative] = {"source_path": path, "sha256": meta["sha256"], "size": meta["size"]}
    if marker_destination != "/tmp/" + RUNTIME_MARKER or not catalog:
        raise DeployContractError("runtime marker must land at the fixed final /tmp path")
    required = {"observer_runtime.py", "szl_runtime_identity.py", "serve.py", "gdw_runtime.py",
                ".github/scripts/hf-sync.yml"}
    if not required.issubset(catalog):
        raise DeployContractError("runtime catalog lacks required process or publisher source")
    if len(catalog) > 10000:
        raise DeployContractError("runtime catalog exceeds file bound")
    return dict(sorted(catalog.items()))


def runtime_binding(manifest):
    marker = manifest.get("runtime_identity")
    revision = manifest.get("hf_commit_oid")
    if not isinstance(marker, dict) or not re.fullmatch(r"[0-9a-f]{40}", revision or ""):
        raise DeployContractError("runtime binding requires acknowledged exact HF commit")
    return {"schema": "szl.runtime-source-binding/v1", "marker": marker, "hf_revision": revision,
            "scope": "FINAL_APP_SOURCE_COPY_FILES", "image_attestation": False,
            "hardware_attestation": False, "execution_authority": False}


def derive(args):
    if getattr(args, "approved_manifest", "") and not getattr(args, "runtime_identity", False):
        raise DeployContractError("--approved-manifest is only supported with runtime identity")
    source_sha = str(getattr(args, "source_sha", "") or "")
    readme_path = validate_readme_target(args.readme_path, args.include_readme)
    requested_revision = getattr(args, "source_revision_file", "")
    if requested_revision:
        revision_candidate = normalize_repo_path(
            requested_revision,
            label="source revision file",
        )
        if (
            args.include_readme
            and revision_candidate.casefold() == readme_path.casefold()
        ):
            raise DeployContractError(
                "source revision file collides with the included README target"
            )
        manifest_out = str(getattr(args, "manifest_out", "") or "")
        if manifest_out:
            root = os.path.realpath(args.repo_root)
            revision_full = os.path.realpath(
                os.path.join(root, *revision_candidate.split("/"))
            )
            manifest_full = os.path.realpath(os.path.abspath(manifest_out))
            if os.path.normcase(revision_full) == os.path.normcase(manifest_full):
                raise DeployContractError(
                    "source revision file collides with the manifest output"
                )
    dockerfile_rel, df_path = source_file(args.repo_root, args.dockerfile_path)
    with open(df_path, "rb") as fh:
        dockerfile_text = fh.read().decode("utf-8", "replace")
    eligible_sources = []
    sources = parse_copy_sources(
        dockerfile_text,
        eligible_sources=eligible_sources,
    )
    smoke_paths = normalize_smoke_paths(getattr(args, "smoke_paths", None))

    revision_rel = None
    revision_content = None
    if requested_revision:
        source_sha = str(getattr(args, "source_sha", "") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
            raise DeployContractError(
                "--source-revision-file requires --source-sha to be an exact "
                "lowercase 40-character SHA"
            )
        ignored_by = source_revision_is_dockerignored(
            args.repo_root,
            dockerfile_rel,
            revision_candidate,
        )
        if ignored_by:
            raise DeployContractError(
                "source revision file is excluded from the Docker build "
                f"context by {ignored_by!r}: {revision_candidate!r}"
            )
        revision_rel = revision_candidate
        revision_content = source_sha + "\n"

    release_rel = None
    release_content = None
    release_variables = None
    if getattr(args, "release_manifest_file", ""):
        release_rel, release_content, release_variables = generate_release_manifest(
            args, source_sha, dockerfile_text,
        )
        if release_rel in {revision_rel, RUNTIME_MARKER} or (
            args.include_readme and release_rel.casefold() == readme_path.casefold()
        ):
            raise DeployContractError(
                "release manifest file collides with another generated target"
            )
        ignored_by = source_revision_is_dockerignored(
            args.repo_root, dockerfile_rel, release_rel,
        )
        if ignored_by:
            raise DeployContractError(
                "release manifest file is excluded from the Docker build "
                f"context by {ignored_by!r}: {release_rel!r}"
            )

    runtime_marker = None
    if getattr(args, "runtime_identity", False):
        runtime_marker = runtime_identity_marker(args)
        if source_revision_is_dockerignored(args.repo_root, dockerfile_rel, RUNTIME_MARKER):
            raise DeployContractError("runtime marker is excluded from the Docker build context")
    tree = local_tree(args.repo_root)
    if runtime_marker is not None:
        if RUNTIME_MARKER in tree:
            _, marker_path = source_file(args.repo_root, RUNTIME_MARKER)
            with open(marker_path, "rb") as fh:
                if fh.read() != b'{"schema":"szl.runtime-source-marker/unavailable"}\n':
                    raise DeployContractError("runtime marker must be publisher-generated, not caller supplied")
        tree[RUNTIME_MARKER] = "generated"
    if revision_rel:
        tree[revision_rel] = git_blob_sha1(revision_content.encode("ascii"))
    if release_rel:
        tree[release_rel] = git_blob_sha1(release_content.encode("utf-8"))
    targets, unresolved = expand_sources(sources, tree)
    eligible_targets, _ = expand_sources(eligible_sources, tree)

    # include-readme is authoritative. A README may already be in the derived
    # set because the Dockerfile explicitly COPYs it; remove that exact path
    # when the caller owns the Space card separately. Normalize the CLI path to
    # the forward-slash form used by local_tree/expand_sources, without filtering
    # unrelated nested README files.
    if not args.include_readme and readme_path != revision_rel:
        targets.pop(readme_path, None)

    if unresolved:
        raise DeployContractError(
            "Dockerfile COPY/ADD sources were not found in the checkout: "
            + ", ".join(sorted(unresolved))
        )
    if release_rel and release_rel not in eligible_targets:
        raise DeployContractError(
            "release manifest file is not covered by a Dockerfile COPY/ADD "
            "instruction without --exclude: "
            f"source: {release_rel!r}"
        )
    if revision_rel and revision_rel not in eligible_targets:
        raise DeployContractError(
            "source revision file is not covered by a Dockerfile COPY/ADD "
            "instruction without --exclude: "
            f"source: {revision_rel!r}"
        )

    files = {}
    for rel, src in sorted(targets.items()):
        if rel == RUNTIME_MARKER and runtime_marker is not None:
            continue
        source_meta = {"source_path": rel}
        if rel == revision_rel:
            source_meta["generated_content_utf8"] = revision_content
        elif rel == release_rel:
            source_meta["generated_content_utf8"] = release_content
        data = read_source_bytes(args.repo_root, rel, source_meta)
        files[rel] = {
            "git_blob_sha1": git_blob_sha1(data),
            "sha256": sha256(data),
            "size": len(data),
            "copy_source": src,
            "source_path": rel,
        }
        if rel == revision_rel:
            files[rel]["generated_from_source_sha"] = True
            files[rel]["generated_content_utf8"] = revision_content
        elif rel == release_rel:
            files[rel]["generated_release_manifest"] = True
            files[rel]["generated_content_utf8"] = release_content

    readme_rel = None
    if args.include_readme:
        _, rp = source_file(args.repo_root, readme_path)
        data = load_readme(rp)
        readme_rel = readme_path
        files[readme_rel] = {
            "git_blob_sha1": git_blob_sha1(data),
            "sha256": sha256(data),
            "size": len(data),
            "copy_source": "(readme)",
            "source_path": readme_rel,
        }

    # The Space build always consumes an HF-root Dockerfile. It is therefore a
    # first-class deployed artifact even though Dockerfiles do not COPY
    # themselves. `source_path` preserves nested caller layouts such as yarqa's
    # `space/Dockerfile` while the target remains exactly `Dockerfile` on HF.
    dockerfile_bytes = read_source_bytes(
        args.repo_root, "Dockerfile", {"source_path": dockerfile_rel}
    )
    files["Dockerfile"] = {
        "git_blob_sha1": git_blob_sha1(dockerfile_bytes),
        "sha256": sha256(dockerfile_bytes),
        "size": len(dockerfile_bytes),
        "copy_source": "(dockerfile)",
        "source_path": dockerfile_rel,
    }

    # The remote HF build always consumes an HF-root Dockerfile. Bind the exact
    # effective local build-context ignore contract beside it on every publish,
    # even when no generated source-revision file is requested. Otherwise a
    # stale remote Dockerfile.dockerignore can silently produce different build
    # bytes from the exact source tree the manifest reports.
    ignore_rel, ignore_path = _effective_dockerignore(
        args.repo_root,
        dockerfile_rel,
    )
    if ignore_path is None:
        ignore_source = "(generated-empty-dockerignore)"
        ignore_meta = {
            "source_path": ignore_source,
            "generated_content_utf8": "",
        }
    else:
        ignore_source = ignore_rel
        ignore_meta = {"source_path": ignore_rel}
    ignore_bytes = read_source_bytes(
        args.repo_root,
        "Dockerfile.dockerignore",
        ignore_meta,
    )
    files["Dockerfile.dockerignore"] = {
        "git_blob_sha1": git_blob_sha1(ignore_bytes),
        "sha256": sha256(ignore_bytes),
        "size": len(ignore_bytes),
        "copy_source": "(dockerignore)",
        "source_path": ignore_source,
    }
    if "generated_content_utf8" in ignore_meta:
        files["Dockerfile.dockerignore"]["generated_content_utf8"] = ""

    if revision_rel:
        materialized_revision = materialize_source_revision_file(
            args.repo_root,
            revision_rel,
            source_sha,
        )
        if materialized_revision != revision_rel:
            raise DeployContractError(
                "source revision materialization changed the validated target"
            )

    manifest = {
        "schema": 2,
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "github_repo": args.github_repo,
        "hf_repo": args.hf_repo,
        "ref": args.ref,
        "source_sha": source_sha,
        "dockerfile": dockerfile_rel,
        "dockerfile_target": "Dockerfile",
        "copy_sources": len(sources),
        "files_resolved": len(targets),
        "files_deployed": len(files),
        "unresolved_sources": unresolved,
        "readme": readme_rel,
        "smoke_paths": smoke_paths,
        "source_revision_file": revision_rel,
        "files": files,
    }
    if release_rel:
        manifest["release_manifest"] = {
            "path": release_rel,
            "sha256": files[release_rel]["sha256"],
            "space_variables": release_variables,
        }
    if runtime_marker is not None:
        if RUNTIME_MARKER not in eligible_targets:
            raise DeployContractError("runtime marker must be explicitly COPYed into the image")
        rules = _dockerignore_patterns(ignore_path, runtime=True) if ignore_path else []
        ignored_sources = {path for path in files if runtime_context_ignored(path, rules)}
        runtime_marker["catalog"] = runtime_copy_catalog(dockerfile_text, files, ignored_sources=ignored_sources)
        data = json.dumps(runtime_marker, sort_keys=True, separators=(",", ":")).encode()
        if len(data) > 1024 * 1024:
            raise DeployContractError("runtime marker exceeds byte bound")
        files[RUNTIME_MARKER] = {
            "git_blob_sha1": git_blob_sha1(data), "sha256": sha256(data), "size": len(data),
            "source_path": RUNTIME_MARKER, "copy_source": RUNTIME_MARKER,
            "generated_content_utf8": data.decode(),
        }
        manifest["runtime_identity"] = runtime_marker
        manifest["files_deployed"] = len(files)
    return manifest, files


# --------------------------------------------------------------------------- #
# deploy: push the derived set (add + optional prune) via huggingface_hub
# --------------------------------------------------------------------------- #
def build_add_operations(repo_root, files, operation_class):
    """Build HF add operations from the exact source bytes the manifest hashed."""
    operations = []
    for target_path in sorted(files):
        meta = files[target_path]
        data = read_source_bytes(repo_root, target_path, meta)
        # Re-hash the exact source bytes used for the operation. This closes the
        # nested-Dockerfile class of bugs where the manifest hashed one path but
        # the deploy operation opened another.
        if sha256(data) != meta.get("sha256"):
            raise DeployContractError(
                f"source changed after manifest derivation: "
                f"{meta.get('source_path', target_path)}"
            )
        operations.append(
            operation_class(path_in_repo=target_path, path_or_fileobj=data)
        )
    return operations


def _http_status_from_exception(exc):
    """Extract an HTTP status from requests-, urllib-, or SDK-style errors."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is None:
        status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(exc, "code", None)
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def _retry_after_seconds(exc):
    """Return a non-negative numeric Retry-After hint, or zero when absent."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    raw = headers.get("Retry-After") or headers.get("retry-after")
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 0.0


def list_repo_files_with_rate_limit_retry(
        api, *, repo_id, repo_type, max_attempts=HF_TREE_LIST_MAX_ATTEMPTS):
    """Retry only the idempotent HF tree-list read on HTTP 429.

    Uploads, commits, deletes, source binding, and restart calls are intentionally
    outside this helper. Non-429 failures propagate immediately. Exhaustion
    propagates the final SDK exception so the deployment remains fail-closed.
    """
    try:
        attempts = int(max_attempts)
    except (TypeError, ValueError) as exc:
        raise DeployContractError("HF tree-list retry attempts must be an integer") from exc
    if not 1 <= attempts <= 10:
        raise DeployContractError("HF tree-list retry attempts must be between 1 and 10")

    for attempt in range(1, attempts + 1):
        try:
            return api.list_repo_files(repo_id=repo_id, repo_type=repo_type)
        except Exception as exc:  # noqa: BLE001 - SDK error type is lazy-imported
            if _http_status_from_exception(exc) != 429 or attempt >= attempts:
                raise
            backoff = min(
                HF_TREE_LIST_MAX_DELAY_S,
                HF_TREE_LIST_BASE_DELAY_S * (2 ** (attempt - 1)),
            )
            server_hint = min(
                HF_TREE_LIST_MAX_DELAY_S,
                _retry_after_seconds(exc),
            )
            delay = max(backoff, server_hint)
            print(
                "::warning::HF tree listing rate-limited (HTTP 429); "
                f"retry {attempt + 1}/{attempts} in {delay:.1f}s"
            )
            time.sleep(delay)
    raise AssertionError("bounded HF tree-list retry loop exited unexpectedly")


def fetch_github_json(url, token):
    """Fetch bounded JSON from the configured GitHub management origin."""
    parsed = urllib.parse.urlsplit(url)
    origin = urllib.parse.urlsplit(
        os.environ.get("GITHUB_API_URL", "https://api.github.com")
    )
    if (parsed.scheme != "https" or parsed.username or parsed.password or
            parsed.fragment or parsed.netloc != origin.netloc or
            origin.scheme != "https"):
        raise DeployContractError("GitHub management origin rejected")
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect()
    )
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != 200:
                raise DeployContractError("GitHub management response unavailable")
            body = _bounded_http_body(response, 2 * 1024 * 1024)
        return strict_json(body)
    except (urllib.error.URLError, OSError, http.client.HTTPException,
            _ReadContractError) as exc:
        raise DeployContractError(
            "GitHub management read unavailable: " + type(exc).__name__
        ) from None


def strict_json(body):
    """Reject ambiguous keys and non-finite JSON in operation evidence."""
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise DeployContractError("JSON contains duplicate keys")
            value[key] = item
        return value

    def constant(_value):
        raise DeployContractError("JSON contains a non-finite number")

    try:
        return json.loads(body, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeployContractError("operation evidence is not strict JSON") from exc


def manifest_identity(manifest):
    """Hash the complete derived plan, excluding only result/time fields."""
    transient = {"generated_utc", "manifest_sha256", "hf_commit_oid", "pruned",
                 "transaction"}
    stable = {key: value for key, value in manifest.items() if key not in transient}
    return sha256(json.dumps(stable, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8"))


def transaction_options(args, manifest):
    names = ("expected_hf_parent", "operation_id", "expected_manifest_sha256",
             "transaction_journal")
    values = {name: str(getattr(args, name, "") or "") for name in names}
    if not any(values.values()):
        return None
    if not all(values.values()):
        raise DeployContractError("all four transaction options are required")
    for name, length in (("expected_hf_parent", 40), ("operation_id", 64),
                         ("expected_manifest_sha256", 64)):
        if not re.fullmatch(r"[0-9a-f]{" + str(length) + "}", values[name]):
            raise DeployContractError("invalid transaction option: " + name)
    if values["expected_manifest_sha256"] != manifest_identity(manifest):
        raise DeployContractError("derived manifest differs from the approved plan")
    source = str(getattr(args, "source_sha", "") or "")
    if (not re.fullmatch(r"[0-9a-f]{40}", source) or args.ref != source or
            not getattr(args, "require_default_branch_tip", False)):
        raise DeployContractError("transaction requires exact source/ref and default-tip guard")
    requested = os.path.abspath(values["transaction_journal"])
    resolved = os.path.realpath(requested)
    if os.path.normcase(requested) != os.path.normcase(resolved):
        raise DeployContractError("transaction journal must not traverse symlinks")
    root = os.path.realpath(args.repo_root)
    try:
        in_payload = os.path.commonpath((root, resolved)) == root
    except ValueError:
        in_payload = False
    if in_payload:
        raise DeployContractError("transaction journal must be outside the payload")
    if (os.path.lexists(resolved) or
            (args.manifest_out and resolved == os.path.realpath(args.manifest_out))):
        raise DeployContractError("journal exists or collides; reconcile before retry")
    if not os.path.isdir(os.path.dirname(resolved)):
        raise DeployContractError("transaction journal parent is unavailable")
    values["transaction_journal"] = resolved
    return values


def write_journal(path, value, *, exclusive=False):
    """Persist intent before mutation and replace completed evidence atomically."""
    data = (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")
    if exclusive:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    else:
        descriptor, temporary = tempfile.mkstemp(
            prefix=".szl-operation-", dir=os.path.dirname(path)
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    # POSIX directory fsync makes the new directory entry durable too.
    if os.name != "nt":
        descriptor = os.open(os.path.dirname(path), os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def intent_identity(journal):
    """Bind the request, including deletions, independently of its outcome."""
    fields = ("schema", "operation_id", "expected_parent", "manifest_sha256", "pruned")
    return sha256(json.dumps({key: journal[key] for key in fields}, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8"))


def commit_with_transaction(api, args, manifest, ops, deleted, options):
    """Submit once with provider CAS; preserve uncertainty across process loss."""
    description = (
        f"Reusable Dockerfile-COPY-derived deploy from {args.github_repo} {args.ref}.\n"
        f"Files: {len(manifest['files'])}  Pruned: {len(deleted)}\n"
        "Derived from Dockerfile COPY sources."
    )
    kwargs = {}
    journal = None
    if options:
        description += (
            "\nSZL-Operation-ID: " + options["operation_id"] +
            "\nSZL-Manifest-SHA256: " + options["expected_manifest_sha256"] +
            "\nSZL-Expected-Parent: " + options["expected_hf_parent"]
        )
        kwargs["parent_commit"] = options["expected_hf_parent"]
        journal = {
            "schema": "szl.hf-deploy-operation/v1",
            "state": "OUTCOME_UNCERTAIN",
            "operation_id": options["operation_id"],
            "expected_parent": options["expected_hf_parent"],
            "manifest_sha256": options["expected_manifest_sha256"],
            "manifest": manifest,
            "pruned": list(deleted),
        }
        journal["intent_sha256"] = intent_identity(journal)
        write_journal(options["transaction_journal"], journal, exclusive=True)
    try:
        commit = api.create_commit(
            repo_id=args.hf_repo, repo_type="space", operations=ops,
            commit_message=(
                f"deploy(hf): sync {args.github_repo}@{args.ref} derived COPY set"
            ),
            commit_description=description, **kwargs,
        )
    except Exception as exc:  # SDK messages may contain signed URLs or secrets.
        raise DeployContractError(
            "HF commit outcome uncertain; reconcile before retry (" +
            type(exc).__name__ + ")"
        ) from None
    if not re.fullmatch(r"[0-9a-f]{40}", str(getattr(commit, "oid", ""))):
        raise DeployContractError("HF commit outcome uncertain: invalid commit identity")
    if journal:
        journal["state"] = "COMMIT_ACKNOWLEDGED"
        journal["hf_commit_oid"] = commit.oid
        write_journal(options["transaction_journal"], journal)
    return commit


def reconcile_transaction(path, requested_hf_repo=""):
    """Read remote history and immutable bytes without retrying a mutation."""
    with open(path, "rb") as handle:
        body = handle.read(16 * 1024 * 1024 + 1)
    if len(body) > 16 * 1024 * 1024:
        raise DeployContractError("transaction journal exceeds byte limit")
    journal = strict_json(body)
    if not isinstance(journal, dict) or journal.get("schema") != "szl.hf-deploy-operation/v1":
        raise DeployContractError("invalid transaction journal schema")
    manifest = journal.get("manifest")
    if not isinstance(manifest, dict) or manifest_identity(manifest) != journal.get("manifest_sha256"):
        raise DeployContractError("transaction manifest binding is invalid")
    if (not all(key in journal for key in (
            "schema", "operation_id", "expected_parent", "manifest_sha256", "pruned")) or
            not isinstance(journal.get("pruned"), list) or
            journal.get("intent_sha256") != intent_identity(journal)):
        raise DeployContractError("transaction intent binding is invalid")
    operation = journal.get("operation_id")
    parent = journal.get("expected_parent")
    if (not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{64}", operation) or
            not isinstance(parent, str) or not re.fullmatch(r"[0-9a-f]{40}", parent)):
        raise DeployContractError("invalid operation or parent identity")
    repo = manifest.get("hf_repo")
    if (not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repo)
            or requested_hf_repo and requested_hf_repo != repo):
        raise DeployContractError("transaction target is invalid or differs")
    status, raw = _http(f"{HF_HOST}/api/spaces/{repo}/commits/main",
                        headers=_auth_headers(), retries=2, follow_redirects=False)
    history = strict_json(raw) if status == 200 else None
    if (not isinstance(history, list) or not history or len(history) > 100 or
            any(not isinstance(item, dict) for item in history)):
        raise DeployContractError("bounded remote commit history unavailable")
    marker = "SZL-Operation-ID: " + operation
    candidates = [index for index, item in enumerate(history)
                  if isinstance(item, dict) and marker in str(item.get("message", "")).splitlines()]
    if len(candidates) != 1:
        return {"state": "OUTCOME_UNCERTAIN", "operation_id": operation}
    index = candidates[0]
    candidate = history[index]
    oid = candidate.get("id")
    lines = str(candidate.get("message", "")).splitlines()
    if (not isinstance(oid, str) or not re.fullmatch(r"[0-9a-f]{40}", oid) or
            "SZL-Manifest-SHA256: " + journal["manifest_sha256"] not in lines or
            "SZL-Expected-Parent: " + parent not in lines or
            index + 1 >= len(history) or history[index + 1].get("id") != parent):
        return {"state": "OUTCOME_UNCERTAIN", "operation_id": operation}
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise DeployContractError("transaction has no complete file closure")
    for target, meta in sorted(files.items()):
        if normalize_repo_path(target) != target:
            raise DeployContractError("transaction has invalid target path")
        if (not isinstance(meta, dict) or type(meta.get("size")) is not int or
                meta["size"] < 0 or not isinstance(meta.get("sha256"), str) or
                not re.fullmatch(r"[0-9a-f]{64}", meta["sha256"])):
            raise DeployContractError("transaction has invalid file identity")
        status, raw = hf_resolve(repo, target, oid)
        if status != 200 or sha256(raw) != meta.get("sha256") or len(raw) != meta.get("size"):
            return {"state": "HOLD_BYTE_MISMATCH", "operation_id": operation}
    for target in journal.get("pruned", []):
        normalize_repo_path(target)
        status, _raw = hf_resolve(repo, target, oid)
        if status != 404:
            return {"state": "HOLD_PRUNE_MISMATCH", "operation_id": operation}
    return {"state": "CONFIRMED" if index == 0 else "SUPERSEDED",
            "operation_id": operation, "hf_commit_oid": oid,
            "manifest_sha256": journal["manifest_sha256"]}


def require_current_default_branch_tip(args):
    """Fail unless the deployment source is the caller's current default tip."""
    if not getattr(args, "require_default_branch_tip", False):
        return

    token = os.environ.get("GITHUB_TOKEN", "")
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    caller_ref = os.environ.get("GITHUB_REF", "")
    source_sha = str(getattr(args, "source_sha", "") or "").lower()
    if not token:
        raise DeployContractError(
            "GITHUB_TOKEN is required by --require-default-branch-tip"
        )
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise DeployContractError(
            "--require-default-branch-tip requires --source-sha to be exact"
        )

    repository = fetch_github_json(
        f"{api_url}/repos/{args.github_repo}",
        token,
    )
    default_branch = str(repository.get("default_branch") or "")
    if not default_branch:
        raise DeployContractError(
            "GitHub repository response omitted the default branch"
        )
    expected_ref = f"refs/heads/{default_branch}"
    if caller_ref != expected_ref:
        raise DeployContractError(
            "refusing production deploy from non-default branch: "
            f"caller_ref={caller_ref!r} expected_ref={expected_ref!r}"
        )

    encoded_default_branch = urllib.parse.quote(default_branch, safe="")
    tip = fetch_github_json(
        f"{api_url}/repos/{args.github_repo}/commits/{encoded_default_branch}",
        token,
    )
    current_sha = str(tip.get("sha") or "").lower()
    if current_sha != source_sha:
        raise DeployContractError(
            "refusing stale production deploy at mutation boundary: "
            f"current_sha={current_sha!r} source_sha={source_sha!r}"
        )


def deploy(args):
    manifest, files = derive(args)
    manifest["manifest_sha256"] = manifest_identity(manifest)
    options = transaction_options(args, manifest)
    print(f"== HF deploy: {args.github_repo} -> {args.hf_repo} ({args.ref}) ==")
    print(f"   COPY sources: {manifest['copy_sources']}   files resolved: "
          f"{manifest['files_resolved']}   readme: {manifest['readme']}")
    for p in sorted(files):
        source = files[p].get("source_path", p)
        mapping = f"{source} -> {p}" if source != p else p
        print(f"   + {mapping}  ({files[p]['size']}B  "
              f"blob {files[p]['git_blob_sha1'][:12]})")

    if args.manifest_out:
        with open(args.manifest_out, "w") as fh:
            json.dump(manifest, fh, indent=2, sort_keys=True)
            fh.write("\n")
        print(f"   manifest -> {args.manifest_out}")

    if args.dry_run:
        print("\nDRY RUN: derivation + manifest only; no push performed.")
        return 0

    token = os.environ.get("HF_TOKEN")
    if not token:
        print("::error::HF_TOKEN not set -- cannot push to the Space.")
        print("::error::Founder action: add repo/org secret HF_TOKEN (HF write token).")
        return 2

    from huggingface_hub import (HfApi, CommitOperationAdd,  # lazy import
                                 CommitOperationDelete)

    # HF's server-side README YAML validator intermittently returns non-JSON and
    # aborts an otherwise-valid commit; make it non-fatal (documented a11oy shim).
    _orig = HfApi._validate_yaml
    def _safe_validate(self, content, *a, **k):
        try:
            return _orig(self, content, *a, **k)
        except Exception as e:  # noqa: BLE001
            print("::warning::HF _validate_yaml unavailable:", type(e).__name__)
            return None
    HfApi._validate_yaml = _safe_validate

    api = HfApi(token=token)
    ops = build_add_operations(args.repo_root, files, CommitOperationAdd)

    deleted = []
    if args.prune:
        # Only prune within COPY sources that are DIRECTORIES (whole-dir managed),
        # never within file/glob sources -- avoids sweeping Space-only vendor blobs.
        dir_sources = set()
        _, df_path = source_file(args.repo_root, args.dockerfile_path)
        for src in parse_copy_sources(open(df_path, encoding="utf-8", errors="replace").read()):
            s = src.rstrip("/")
            # a dir source is one where the checkout has children under s/
            if any(p.startswith(s + "/") for p in files):
                dir_sources.add(s + "/")
        live = list_repo_files_with_rate_limit_retry(
            api,
            repo_id=args.hf_repo,
            repo_type="space",
        )
        local_set = set(files)
        for p in live:
            if p in local_set:
                continue
            if any(p.startswith(ds) for ds in dir_sources):
                ops.append(CommitOperationDelete(path_in_repo=p))
                deleted.append(p)

    # Keep this immediately adjacent to the first remote mutation. In
    # particular, do not move it into a separately scheduled preflight job:
    # a caller's default branch can advance between jobs.
    require_current_default_branch_tip(args)
    commit = commit_with_transaction(api, args, manifest, ops, deleted, options)
    print(f"\nHF commit: {commit.oid} -> {args.hf_repo}  added:{len(files)} pruned:{len(deleted)}")
    manifest["hf_commit_oid"] = commit.oid
    manifest["pruned"] = deleted
    if options:
        manifest["transaction"] = {
            "operation_id": options["operation_id"],
            "expected_parent": options["expected_hf_parent"],
            "state": "COMMIT_ACKNOWLEDGED",
        }
    if args.manifest_out:
        with open(args.manifest_out, "w") as fh:
            json.dump(manifest, fh, indent=2, sort_keys=True)
            fh.write("\n")
    if getattr(args, "runtime_identity", False):
        with open("hf-runtime-binding.json", "x", encoding="utf-8") as fh:
            json.dump(runtime_binding(manifest), fh, sort_keys=True, separators=(",", ":"))
    return 0


# --------------------------------------------------------------------------- #
# attest: re-fetch each pushed file from the live Space and verify sha256
# --------------------------------------------------------------------------- #
def _attest_immutable_file(hf_repo, hf_commit_oid, item):
    """Hash one bounded immutable read; never retain response bodies in futures."""
    path, meta = item
    want = meta.get("sha256")
    try:
        status, body = hf_resolve(hf_repo, path, hf_commit_oid)
    except RuntimeError as exc:
        return path, want, None, f"fetch-failed: {exc}"
    if status != 200:
        return path, want, None, f"HTTP {status}"
    return path, want, sha256(body), None


def attest(args):
    with open(args.manifest) as fh:
        manifest = json.load(fh)
    hf_repo = args.hf_repo or manifest.get("hf_repo")
    files = manifest.get("files", {})
    if not hf_repo or not files:
        print("::error::attest needs a manifest with hf_repo + files")
        return 2

    hf_commit_oid = str(manifest.get("hf_commit_oid") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{40}", hf_commit_oid):
        print("::error::attest requires manifest.hf_commit_oid as an exact "
              "40-character commit SHA")
        return 2
    smoke_paths = normalize_smoke_paths(manifest.get("smoke_paths", ["/"]))
    expected_revision = None
    if manifest.get("source_revision_file"):
        expected_revision = manifest.get("source_sha")
        if not isinstance(expected_revision, str) or re.fullmatch(r"[0-9a-f]{40}", expected_revision) is None:
            print("::error::attest requires manifest.source_sha as an exact lowercase 40-character SHA when source_revision_file is set")
            return 2

    # A RUNNING old revision is not this deployment. Require both exact state
    # and exact API identity before immutable content and live routes are tested.
    if not wait_for_expected_runtime(
        hf_repo, hf_commit_oid, args.wait_running
    ):
        return 1

    mism, missing, ok = [], [], 0
    # The immutable commit was admitted above. Only its independent file reads
    # overlap; each retains the existing origin/auth/redirect/body/retry bounds.
    # map yields in sorted input order, keeping diagnostics deterministic even
    # when network reads complete out of order. Workers return digests, not bodies.
    with ThreadPoolExecutor(max_workers=HF_ATTEST_READ_WORKERS) as workers:
        results = workers.map(
            lambda item: _attest_immutable_file(hf_repo, hf_commit_oid, item),
            sorted(files.items()),
        )
        for path, want, got, error in results:
            if error is not None:
                missing.append((path, error))
            elif got == want:
                ok += 1
            else:
                mism.append((path, want, got))

    print(f"\n== HF deploy attestation: {hf_repo} ({hf_commit_oid}) ==")
    print(f"   verified OK: {ok}   mismatched: {len(mism)}   missing: {len(missing)}")
    for p, w, g in mism:
        print(f"::error title=HF deploy drift::{p}: sha256 mismatch "
              f"git={w[:16]} live={g[:16]}")
    for p, why in missing:
        print(f"::error title=HF deploy missing::{p}: {why}")
    if mism or missing:
        print("\nFAIL: live Space does not match the pushed git blobs.")
        return 1

    probe_options = {"retries": args.smoke_retries}
    if expected_revision is not None:
        probe_options["expected_revision"] = expected_revision
    route_failures = probe_smoke_routes(hf_repo, smoke_paths, **probe_options)
    for path, status, detail in route_failures:
        print(f"::error title=HF live route failed::{path}: expected exact HTTP "
              f"200 with non-empty body; status={status!r}; {detail}")
    if route_failures:
        print("\nFAIL: declared live Space routes did not close after deployment.")
        return 1

    print("\nOK: exact HF commit is RUNNING, every pushed file is byte-identical, "
          "and every declared live route returns HTTP 200 with content.")
    return 0


def main(argv=None):
    cli_args = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--github-repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--hf-repo", default="")
    ap.add_argument("--ref", default="main")
    ap.add_argument(
        "--source-sha",
        default="",
        help="exact checked-out source SHA used by mutation-boundary guards",
    )
    ap.add_argument("--dockerfile-path", default="Dockerfile")
    ap.add_argument(
        "--source-revision-file",
        default="",
        help=(
            "write --source-sha to this new repository-contained path before "
            "derivation; the Dockerfile must COPY the generated file"
        ),
    )
    ap.add_argument("--release-manifest-file", default="",
                    help="leading-dot committed placeholder replaced by the "
                         "publisher-generated release manifest (a11oy #3770)")
    ap.add_argument("--release-served-artifact", default="",
                    help="committed served frontend entry hashed into the manifest")
    ap.add_argument("--release-api-contract", default="",
                    help="committed API contract hashed into the manifest")
    ap.add_argument("--release-model-identity-args", default="",
                    help="REPO_ARG@REVISION_ARG Dockerfile ARG defaults for model identity")
    ap.add_argument("--readme-path", default="README.md")
    ap.add_argument("--include-readme", default="true")
    ap.add_argument(
        "--smoke-paths", default='["/"]',
        help="JSON array of same-host live app paths to require after deploy",
    )
    ap.add_argument("--manifest-out", default="")
    ap.add_argument("--runtime-identity", action="store_true",
                    help="canonical A11oy only: bind final /app source COPY bytes to this publication")
    ap.add_argument("--expected-hf-parent", default="",
                    help="transaction: exact remote parent enforced by provider CAS")
    ap.add_argument("--operation-id", default="",
                    help="transaction: unique 64-character lowercase hex operation ID")
    ap.add_argument("--expected-manifest-sha256", default="",
                    help="transaction: manifest_sha256 from the approved dry-run")
    ap.add_argument("--approved-manifest", default="",
                    help="runtime identity transaction: frozen dry-run plan supplying its validated nonce")
    ap.add_argument("--transaction-journal", default="",
                    help="transaction: new durable intent path outside the payload")
    ap.add_argument("--reconcile-transaction", default="",
                    help="read-only reconciliation of one retained operation journal")
    ap.add_argument("--prune", action="store_true",
                    help="delete Space files under directory COPY sources that are "
                         "gone from git main (never touches file/glob sources)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--require-default-branch-tip",
        action="store_true",
        help=(
            "fail immediately before the HF commit unless --ref is the exact "
            "current tip of the caller repository's default branch"
        ),
    )
    ap.add_argument("--attest", action="store_true",
                    help="verification mode: re-fetch manifest files from the live "
                         "Space and assert sha256 == pushed value")
    ap.add_argument("--restart-space", action="store_true",
                    help="restart one governed Space before runtime attestation")
    ap.add_argument("--manifest", default="", help="manifest path (attest mode)")
    ap.add_argument("--wait-running", type=int, default=0,
                    help="attest: seconds to require exact API sha + RUNNING stage")
    ap.add_argument("--smoke-retries", type=int, default=6,
                    help="attest: attempts per declared live route")
    args = ap.parse_args(cli_args)

    args.include_readme = str(args.include_readme).lower() not in ("false", "0", "no")

    # Derive HF repo by convention if not given: szl-holdings/<x> -> SZLHOLDINGS/<x>.
    if not args.hf_repo and not args.restart_space and not args.reconcile_transaction:
        name = (args.github_repo.split("/")[-1] if args.github_repo else
                os.path.basename(os.path.abspath(args.repo_root)))
        args.hf_repo = f"SZLHOLDINGS/{name}"

    try:
        if args.reconcile_transaction:
            flag_names = {item.split("=", 1)[0] for item in cli_args
                          if item.startswith("--")}
            if flag_names - {"--reconcile-transaction", "--hf-repo"}:
                raise DeployContractError("reconciliation accepts only its journal and optional target")
            result = reconcile_transaction(args.reconcile_transaction, args.hf_repo)
            print(json.dumps(result, sort_keys=True))
            return 0 if result["state"] == "CONFIRMED" else 2
        if args.restart_space:
            flag_names = {
                item.split("=", 1)[0]
                for item in cli_args
                if item.startswith("--")
            }
            allowed = {"--restart-space", "--manifest", "--hf-repo"}
            incompatible = sorted(flag_names - allowed)
            if incompatible:
                raise DeployContractError(
                    "--restart-space accepts only --manifest and optional "
                    f"--hf-repo; incompatible flags: {', '.join(incompatible)}"
                )
            if not args.manifest:
                raise DeployContractError("--restart-space requires --manifest")
            restart_from_manifest(args.manifest, args.hf_repo)
            return 0
        if args.attest:
            if not args.manifest:
                ap.error("--attest requires --manifest")
            return attest(args)
        return deploy(args)
    except DeployContractError as exc:
        print(f"::error title=HF deploy contract::{exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
