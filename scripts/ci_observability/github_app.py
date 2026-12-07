"""Mint a read-only GitHub token and run a collector without logging credentials."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen


def encode(value: bytes) -> bytes:
    """Encode an unpadded JWT segment."""
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def installation_token(app: str, installation: str, key: Path, repo: str) -> str:
    """Request a short-lived repository-scoped GitHub App installation token."""
    now = int(time.time())
    claims = encode(
        json.dumps({"iat": now - 60, "exp": now + 480, "iss": app}).encode()
    )
    message = b"eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9." + claims
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key)],
        input=message,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout
    jwt = (message + b"." + encode(signature)).decode("ascii")
    request = Request(
        f"https://api.github.com/app/installations/{int(installation)}/access_tokens",
        headers={
            "Authorization": f"Bearer {jwt}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
        data=json.dumps(
            {
                "repositories": [repo],
                "permissions": {"actions": "read", "administration": "read"},
            }
        ).encode(),
    )
    with urlopen(request, timeout=20) as response:  # noqa: S310
        return json.load(response)["token"]


def main() -> None:
    """Run the specified collector with a freshly minted token."""
    token = installation_token(
        os.environ["CI_GITHUB_APP_ID"],
        os.environ["CI_GITHUB_INSTALLATION_ID"],
        Path(os.environ["CI_GITHUB_APP_KEY_FILE"]),
        os.environ["CI_GITHUB_REPO"].split("/", 1)[1],
    )
    env = dict(os.environ, CI_GITHUB_TOKEN=token, GITHUB_TOKEN=token)
    os.execvpe(sys.argv[1], sys.argv[1:], env)


if __name__ == "__main__":
    main()
