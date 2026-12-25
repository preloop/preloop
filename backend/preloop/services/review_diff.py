"""Trusted, offline diff identity; this stdlib module also runs in the image."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

DIFF_MARKER = "PRELOOP_REVIEW_DIFF "
PART_MARKER = "PRELOOP_REVIEW_DIFF_PART "
END_MARKER = "PRELOOP_REVIEW_DIFF_END "
PART_SIZE = 7000
MAX_RECEIPT = 4 * 1024 * 1024
SHA_PATTERN = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
DIFF_OPTIONS = [
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-renames",
    "--binary",
    "--full-index",
    "--diff-algorithm=myers",
    "--no-indent-heuristic",
    "--unified=3",
    "--inter-hunk-context=0",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--submodule=short",
    "--ignore-submodules=none",
]


def compute_diff(root: str, base: str | None, head: str) -> dict[str, Any]:
    """Hash canonical merge-base-to-head bytes without fetching any objects.

    Args:
        root: Reviewed repository checkout.
        base: Provider-admitted base, or None for an older binding.
        head: Provider-admitted head, already checked out by startup.

    Returns:
        A diff receipt, or a null diff and a stable unavailability reason.
    """
    if base is None:
        return {"diff": None, "diff_unavailable_reason": "base_unknown"}
    if not all(
        isinstance(value, str) and re.fullmatch(SHA_PATTERN, value)
        for value in (base, head)
    ):
        return {"diff": None, "diff_unavailable_reason": "invalid_revision"}
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_NO_LAZY_FETCH": "1",
        # Even older Git must never authenticate a partial-clone lazy fetch.
        "GIT_TERMINAL_PROMPT": "0",
    }
    git = [
        "git",
        "-c",
        "core.quotePath=true",
        "-c",
        "core.attributesFile=/dev/null",
        "-c",
        "credential.helper=",
        "-c",
        "protocol.allow=never",
    ]

    def run(*args: str) -> bytes:
        return subprocess.check_output(
            [*git, *args], cwd=root, env=env, stderr=subprocess.DEVNULL, timeout=60
        )

    try:
        if run("rev-parse", "HEAD").strip().decode("ascii") != head:
            return {"diff": None, "diff_unavailable_reason": "head_mismatch"}
        # A bare temporary view ignores mutable worktree/info attributes and
        # local diff drivers. Objects are read from the admitted checkout;
        # no remote is configured, so missing objects can never trigger fetch.
        objects = run("rev-parse", "--git-path", "objects").strip().decode()
        objects = str((Path(root) / objects).resolve())
        with tempfile.TemporaryDirectory(prefix="preloop-diff-") as temporary:
            subprocess.run(
                [
                    *git,
                    "init",
                    "--bare",
                    "--quiet",
                    "--object-format=" + ("sha256" if len(head) == 64 else "sha1"),
                    temporary,
                ],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
            diff_env = {**env, "GIT_OBJECT_DIRECTORY": objects}
            bases = (
                subprocess.check_output(
                    [*git, "--git-dir", temporary, "merge-base", "--all", base, head],
                    env=diff_env,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                )
                .decode("ascii")
                .split()
            )
            if len(bases) != 1:
                return {"diff": None, "diff_unavailable_reason": "ambiguous_merge_base"}
            merge_base = bases[0]
            command = [*git, "--git-dir", temporary, "diff"]
            paths = subprocess.check_output(
                [*command, "--no-renames", "--name-only", "-z", merge_base, head, "--"],
                env=diff_env,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
            try:
                files = [p.decode("utf-8") for p in paths.split(b"\0") if p]
            except UnicodeError:
                return {
                    "diff": None,
                    "diff_unavailable_reason": "unsupported_path_encoding",
                }
            with tempfile.TemporaryFile() as output:
                subprocess.run(
                    [*command, *DIFF_OPTIONS, merge_base, head, "--"],
                    env=diff_env,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=60,
                )
                size = output.tell()
                output.seek(0)
                hasher = hashlib.sha256()
                while chunk := output.read(1024 * 1024):
                    hasher.update(chunk)
                digest = hasher.hexdigest()
        receipt = {
            "diff": {
                "base_sha": base,
                "merge_base_sha": merge_base,
                "head_sha": head,
                "sha256": digest,
                "files": files,
                "bytes": size,
            },
            "diff_unavailable_reason": None,
        }
        if len(_encoded(receipt)) > MAX_RECEIPT:
            return {"diff": None, "diff_unavailable_reason": "receipt_too_large"}
        return receipt
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"diff": None, "diff_unavailable_reason": "history_unavailable"}


def _encoded(value: dict[str, Any]) -> str:
    """Stable ASCII encoding independent of JSONB key order."""
    return json.dumps(value, sort_keys=True)


def diff_lines(receipt: dict[str, Any]) -> Iterator[str]:
    """Keep short records compatible and frame larger ones below runtime line limits."""
    payload = _encoded(receipt)
    if len(payload) <= PART_SIZE:
        yield DIFF_MARKER + payload
        return
    for start in range(0, len(payload), PART_SIZE):
        # Quote slices so trimming log whitespace cannot change a path.
        yield PART_MARKER + json.dumps(payload[start : start + PART_SIZE])
    yield END_MARKER + hashlib.sha256(payload.encode()).hexdigest()


class DiffReader:
    """Collect bounded pre-agent frames. Only a verified end marker commits them."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.invalid = False

    def read(self, line: str, base: str | None, head: str) -> dict[str, Any] | None:
        """Reject missing, reordered, malformed or over-budget frames."""
        if line.startswith(PART_MARKER):
            if self.invalid:
                return None
            if (
                len(self.parts) >= (MAX_RECEIPT + PART_SIZE - 1) // PART_SIZE
                or len(line) > 16384
            ):
                self.invalid = True
                return None
            try:
                part = json.loads(line[len(PART_MARKER) :])
            except (ValueError, RecursionError):
                part = None
            if (
                not isinstance(part, str)
                or not part.isascii()
                or not 0 < len(part) <= PART_SIZE
            ):
                self.invalid = True
                return None
            self.parts.append(part)
            return None
        if line.startswith(END_MARKER):
            payload = "".join(self.parts)
            checksum = line[len(END_MARKER) :]
            if (
                not self.invalid
                and len(payload) <= MAX_RECEIPT
                and hashlib.sha256(payload.encode()).hexdigest() == checksum
            ):
                receipt = _parse_payload(payload, base, head)
                if receipt and receipt["diff"] is not None:
                    return {**receipt, "_diff_checksum": checksum}
            return {"diff": None, "diff_unavailable_reason": "unverified_receipt"}
        if self.parts or self.invalid:
            return None
        return parse_diff_line(line, base, head)


def parse_diff_line(line: str, base: str | None, head: str) -> dict[str, Any] | None:
    """Allowlist a startup line and bind it to the admitted repository pair."""
    if not line.startswith(DIFF_MARKER) or len(line) > 65536 + len(DIFF_MARKER):
        return None
    return _parse_payload(line[len(DIFF_MARKER) :], base, head)


def _parse_payload(payload: str, base: str | None, head: str) -> dict[str, Any] | None:
    try:
        value = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    diff = value.get("diff")
    reason = value.get("diff_unavailable_reason")
    if diff is None:
        if isinstance(reason, str) and reason in {
            "base_unknown",
            "invalid_revision",
            "head_mismatch",
            "ambiguous_merge_base",
            "receipt_too_large",
            "history_unavailable",
            "unsupported_path_encoding",
        }:
            return {"diff": None, "diff_unavailable_reason": reason}
        return None
    if (
        not isinstance(diff, dict)
        or diff.get("base_sha") != base
        or diff.get("head_sha") != head
    ):
        return None
    if not isinstance(base, str) or not re.fullmatch(SHA_PATTERN, base):
        return None
    if not isinstance(diff.get("merge_base_sha"), str) or not re.fullmatch(
        SHA_PATTERN, diff["merge_base_sha"]
    ):
        return None
    if not isinstance(diff.get("sha256"), str) or not re.fullmatch(
        r"[0-9a-f]{64}", diff["sha256"]
    ):
        return None
    if type(diff.get("bytes")) is not int or diff["bytes"] < 0:
        return None
    files = diff.get("files")
    if not isinstance(files, list) or not all(isinstance(p, str) for p in files):
        return None
    return {
        "diff": {
            key: diff[key]
            for key in (
                "base_sha",
                "merge_base_sha",
                "head_sha",
                "sha256",
                "files",
                "bytes",
            )
        },
        "diff_unavailable_reason": None,
    }


def review_diff_identity(execution: Any) -> dict[str, Any] | None:
    """Return trusted diff identity for completion and publication consumers."""
    receipt = getattr(execution, "startup_receipt", None)
    binding = getattr(execution, "ci_review_binding", None)
    if not isinstance(receipt, dict) or not isinstance(binding, dict):
        return None
    if (
        receipt.get("checkout_verified") is not True
        or receipt.get("setup_completed") is not True
    ):
        return None
    # Phases and completion metadata have separate budgets. Only the original
    # diff envelope participates in the transport checksum.
    if not isinstance(receipt.get("diff"), dict):
        return None
    payload = _encoded({"diff": receipt["diff"], "diff_unavailable_reason": None})
    if len(payload) > MAX_RECEIPT:
        return None
    if "_diff_checksum" in receipt:
        if hashlib.sha256(payload.encode()).hexdigest() != receipt["_diff_checksum"]:
            return None
    elif len(payload) > 65536:
        return None
    value = _parse_payload(payload, binding.get("base_sha"), binding.get("head_sha"))
    return value["diff"] if value else None
