"""Rig helper: connect a Claude organization with discovery, as an admin would.

Run inside the preloop container with RIG_TOKEN set. Prints the composed
block with two rig substitutions: the marketplace is this checkout's, as a
local git repository in the agent container, and the instance is reached
through a loopback forwarder (the plugin accepts plain HTTP only on
loopback). Arguments: <org uuid> <fail mode open|closed> <mode block|warn>.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

BASE = "http://127.0.0.1:8000/api/v1"
INSTANCE = "http://preloop:8000"
LOOPBACK = "http://127.0.0.1:8000"
#: This checkout's marketplace as a git repository inside the container, so
#: Claude Code clones and caches it the way it does the GitHub one.
MARKETPLACE = "file:///home/agent/preloop-marketplace.git"


def call(method: str, path: str, body: object | None = None, **headers: str) -> object:
    """One authenticated API call; returns the decoded JSON."""
    request = urllib.request.Request(
        BASE + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["RIG_TOKEN"],
            "Content-Type": "application/json",
            **headers,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        text = response.read()
    return json.loads(text) if text else None


def main() -> None:
    """Connect, enable discovery, set the mode, print the block."""
    org_uuid, fail_mode, mode = sys.argv[1:4]
    connection = call(
        "POST",
        "/account/claude-org-connections",
        # Each variant connects the same synthetic organization from a fresh
        # account, which is a transfer from the previous variant's account.
        {
            "name": "Example Team",
            "claude_organization_uuid": org_uuid,
            "transfer": True,
        },
    )
    assert isinstance(connection, dict)
    cid = connection["id"]
    call(
        "PATCH",
        f"/account/claude-org-connections/{cid}",
        {
            "discovery_enabled": True,
            "block_sections": ["discovery"],
            "hook_fail_mode": fail_mode,
            "bootstrap_mode": "off",
        },
    )
    call(
        "PUT",
        "/agents/extension-policy/claude_code",
        {"options": {"deny_unapproved_at_runtime": mode == "block"}},
        **{"If-Match": "0"},
    )
    block = call("GET", f"/account/claude-org-connections/{cid}/managed-settings")
    assert isinstance(block, dict)
    text = json.dumps(block["composed_settings"]).replace(INSTANCE, LOOPBACK)
    settings = json.loads(text)
    settings["extraKnownMarketplaces"]["preloop"]["source"] = {
        "source": "git",
        "url": MARKETPLACE,
    }
    print(json.dumps({"connection": cid, "settings": settings}))


if __name__ == "__main__":
    main()
