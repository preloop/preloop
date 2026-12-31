"""Check Git objects for execution credentials before publication."""

import hmac
import inspect
import json
import secrets
from typing import Any

from preloop.utils.execution_credentials import (
    _SECRET_NAME,
    credential_values,
    matching_prefix,
)


GUARD_SECRET = "PRELOOP_GIT_GUARD_SECRET"


def git_output_guard(context: dict[str, Any], target: str = "") -> str:
    """Render a standalone check, including secrets unset by file-based harnesses.

    Args:
        context: Trusted execution launch data.
        target: Validated local branch to push, or empty for HEAD exports.

    Returns:
        Shell that exits on a match or incomplete inspection.
    """
    values = credential_values(
        {
            key: context.get(key)
            for key in (
                "account_api_token",
                "model_gateway_token",
                "model_api_key",
                "git_credentials_map",
                "_publication_refresh_env",
            )
        }
    )
    # Keep the one-time HMAC key in the launch environment, separate from
    # the script. All checkouts in one launch share the same key.
    key = b""
    key_check = ""
    if values:
        key = bytes.fromhex(context.setdefault(GUARD_SECRET, secrets.token_hex(32)))
        key_check = hmac.digest(key, b"git-output", "sha256").hex()
    fingerprints = [
        (matching_prefix(raw), len(raw), hmac.digest(key, raw, "sha256").hex())
        for raw in sorted(
            {v.encode() for value in values for v in (value, json.dumps(value)[1:-1])}
        )
    ]
    return (
        "_pl_checked_head=$(python3 -I - 2>/dev/null <<'PRELOOP_CHECK_GIT'\n"
        "from __future__ import annotations\n"
        # Embed the same classifier used by the execution output masker.
        "import json, re\n"
        "from collections.abc import Mapping\n"
        "from typing import Any\n"
        "from urllib.parse import unquote, urlsplit\n"
        f"_SECRET_NAME = re.compile({_SECRET_NAME.pattern!r}, {_SECRET_NAME.flags})\n"
        + inspect.getsource(credential_values)
        + "\n"
        + f"GUARD_SECRET = {GUARD_SECRET!r}\n"
        + inspect.getsource(_check_objects)
        + f"\nprint(_check_objects({fingerprints!r}, {target!r}, {key_check!r}))\n"
        + "PRELOOP_CHECK_GIT\n) || { "
        "echo 'Git publication refused: credential check failed' >&2; exit 1; }\n"
        '[ -n "$_pl_checked_head" ] || exit 1\n'
    )


def _check_objects(
    fingerprints: list[tuple[str, int, str]], target: str, key_check: str
) -> str:
    """Scan all local objects reachable from the revision being published.

    Args:
        fingerprints: Prefix, byte count and digest of each launch secret.
        target: Expected local branch, if pushing by name.
        key_check: HMAC to detect a missing or replaced launch key.

    Returns:
        Inspected commit ID for a final check after verification.

    Raises:
        SystemExit: A credential matched or the object stream was incomplete.
    """
    import hmac
    import os
    import re
    import subprocess
    import tempfile

    git = ["git", "--no-replace-objects"]
    key = b""
    if fingerprints:
        key = bytes.fromhex(os.environ[GUARD_SECRET])
        if not hmac.compare_digest(
            hmac.digest(key, b"git-output", "sha256").hex(), key_check
        ):
            raise SystemExit(1)
    secrets = {value.encode() for value in credential_values(os.environ)}
    # A restored checkout can contain a previous execution's runtime key.
    # CRUDApiKey.create_runtime_key uses token_urlsafe(32) after flow_.
    runtime_key = re.compile(
        rb"(?<![A-Za-z0-9_-])flow_[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])"
    )

    def resolve(ref: str) -> str:
        """Require a resolvable local ref."""
        return subprocess.check_output(
            git + ["rev-parse", "--verify", ref], text=True
        ).strip()

    # Git otherwise walks up to a parent repository on a missing checkout.
    if subprocess.check_output(git + ["rev-parse", "--show-prefix"]) != b"\n":
        raise SystemExit(1)
    head = resolve("HEAD")
    if target and resolve("refs/heads/" + target) != head:
        raise SystemExit(1)
    checks = [(bytes.fromhex(p), n, d) for p, n, d in fingerprints]
    overlap = max([50] + [len(s) for s in secrets] + [n for _, n, _ in checks]) - 1

    def check(data: bytes) -> None:
        """Confirm prefix matches without putting secret literals in the script."""
        if (b"flow_" in data and runtime_key.search(data)) or any(
            s in data for s in secrets
        ):
            raise SystemExit(1)
        for prefix, length, digest in checks:
            i = data.find(prefix)
            while i >= 0:
                if hmac.compare_digest(
                    hmac.digest(key, data[i : i + length], "sha256").hex(), digest
                ):
                    raise SystemExit(1)
                i = data.find(prefix, i + 1)

    # Spool IDs only. Checking both Git exit codes avoids a pipeline that
    # accepts an incomplete traversal. No filenames or object data go to logs.
    with tempfile.TemporaryFile() as ids:
        subprocess.run(
            git
            + [
                "rev-list",
                "--objects",
                "--no-object-names",
                head,
                "--not",
                "--remotes=origin",
            ],
            stdout=ids,
            check=True,
        )
        ids.seek(0)
        with subprocess.Popen(
            git + ["cat-file", "--batch"],
            stdin=ids,
            stdout=subprocess.PIPE,
        ) as proc:
            stream = proc.stdout
            if stream is None:
                raise SystemExit(1)
            for line in stream:
                _, _, size = line.split()
                remaining = int(size)
                tail = b""
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise SystemExit(1)
                    remaining -= len(chunk)
                    data = tail + chunk
                    check(data)
                    tail = data[-overlap:] if overlap else b""
                if stream.read(1) != b"\n":
                    raise SystemExit(1)
            if proc.wait():
                raise SystemExit(1)
    return head
