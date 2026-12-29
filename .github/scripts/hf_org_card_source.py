#!/usr/bin/env python3
"""Verify publication inputs against the exact checked-out Git commit.

Unlike checking HEAD alone, this rejects dirty, untracked, missing, symlinked,
or escaped source paths. No shell, network, provider credentials, git checkout,
repository mutation, or executable content from the repository is used.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import time

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_PATHS = 256
MAX_SECONDS = 60
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
COMPONENT = re.compile(r"[A-Za-z0-9_.-]+\Z")


class SourceError(RuntimeError):
    """A source input does not match the reviewed commit."""


def _git(root: Path, *arguments: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "--no-pager", "--literal-pathspecs", "-C", str(root), *arguments],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise SourceError("Git source lookup failed") from error
    return result.stdout


def _assert_head(root: Path, expected: str) -> None:
    actual = _git(root, "rev-parse", "--verify", "HEAD").strip()
    if actual != expected.encode("ascii"):
        raise SourceError("checked-out HEAD does not match source SHA")


def _safe_relative(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise SourceError("source path must be a bounded repository-relative string")
    path = PurePosixPath(value)
    parts = tuple(value.split("/"))
    if (path.is_absolute() or str(path) != value or any(part in ("", ".", "..", ".git") for part in parts)
            or any(COMPONENT.fullmatch(part) is None for part in parts)):
        raise SourceError("source path is unsafe")
    return parts


def _read_regular(root_fd: int, parts: tuple[str, ...]) -> bytes:
    """Use directory-relative descriptors so a symlink swap cannot escape root."""
    current = os.dup(root_fd)
    try:
        for component in parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = next_fd
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
        with os.fdopen(file_fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise SourceError("source path is not a regular file")
            if before.st_size > MAX_FILE_BYTES:
                raise SourceError("source file exceeds the byte limit")
            data = stream.read(MAX_FILE_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(data) > MAX_FILE_BYTES:
                raise SourceError("source file exceeds the byte limit")
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise SourceError("source file changed during read")
            return data
    except OSError as error:
        raise SourceError("source path is missing, symlinked, or unreadable") from error
    finally:
        os.close(current)


def assert_source_files(repo_root: Path, source_sha: str, paths: list[str]) -> dict[str, str]:
    """Return SHA256 per source path only when all bytes match the exact commit.

    Limits: 256 unique inputs, 16 MiB per file, 64 MiB in aggregate, a 60-second
    verification budget, and a 10-second timeout per read-only Git subprocess.
    Both HEAD observations must equal source_sha. The working tree is not reset.
    """
    if not isinstance(source_sha, str) or SHA40.fullmatch(source_sha) is None:
        raise SourceError("source SHA must be an exact lowercase 40-character commit")
    if not isinstance(paths, list) or not paths or len(paths) > MAX_PATHS:
        raise SourceError("source paths must be a bounded non-empty list")
    components = [_safe_relative(path) for path in paths]
    if len(set(paths)) != len(paths):
        raise SourceError("duplicate source paths are not allowed")
    try:
        root = Path(repo_root).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise SourceError("repository root is unavailable") from error
    if not root.is_dir():
        raise SourceError("repository root must be a directory")
    top = _git(root, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    if Path(top).resolve() != root:
        raise SourceError("repository root must be the Git worktree root")
    started = time.monotonic()
    _assert_head(root, source_sha)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    hashes, total = {}, 0
    try:
        for path, parts in zip(paths, components):
            if time.monotonic() - started > MAX_SECONDS:
                raise SourceError("source verification time budget exhausted")
            tree = _git(root, "ls-tree", "-z", source_sha, "--", path)
            records = tree.rstrip(b"\0").split(b"\0") if tree else []
            if len(records) != 1 or b"\t" not in records[0]:
                raise SourceError("source path is not tracked at the exact revision")
            metadata, recorded_path = records[0].split(b"\t", 1)
            fields = metadata.split(b" ")
            if (len(fields) != 3 or fields[0] not in (b"100644", b"100755")
                    or fields[1] != b"blob" or recorded_path != path.encode("ascii")):
                raise SourceError("committed source path is not a regular file")
            blob_spec = source_sha + ":" + path
            raw_size = _git(root, "cat-file", "-s", blob_spec).strip()
            if not raw_size.isdigit() or int(raw_size) > MAX_FILE_BYTES:
                raise SourceError("committed source file exceeds the byte limit")
            actual = _read_regular(root_fd, parts)
            total += len(actual)
            if total > MAX_TOTAL_BYTES:
                raise SourceError("source inputs exceed the aggregate byte limit")
            if len(actual) != int(raw_size):
                raise SourceError("source file bytes differ from the exact revision")
            committed = _git(root, "show", blob_spec)
            if actual != committed:
                raise SourceError("source file bytes differ from the exact revision")
            hashes[path] = hashlib.sha256(actual).hexdigest()
        _assert_head(root, source_sha)
        return hashes
    finally:
        os.close(root_fd)
