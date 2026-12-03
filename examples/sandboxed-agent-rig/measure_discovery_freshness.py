"""Measure disk change to server-side drift for a pinned project skill.

Run by ``run.sh discovery-freshness`` inside the agent container, beside the
runner. It talks to the rig's Preloop API with a throwaway account token,
edits the skill on the container's disk, then polls until the server shows the
change. Nothing leaves the rig.

Steps: wait for the runner's first report to list the project skill, approve
it pinned to that content hash, overwrite the skill in the container, and time
how long until the server reports the item as ``content_changed`` (the state
that opens a fleet finding where the fleet plugin is installed). With
``--finding`` it also waits for an open fleet finding for the skill.

Usage: measure_discovery_freshness.py BASE_URL TOKEN [--finding] [--budget S]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any

SKILL = "review-check"
PROJECT_SKILL = "/home/agent/work/app/.claude/skills/review-check/SKILL.md"


def api(base: str, token: str, path: str, body: Any = None, method: str = "GET") -> Any:
    """Call the rig API and decode JSON; raise on HTTP errors."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        base + "/api/v1" + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def skill_row(base: str, token: str) -> dict[str, Any] | None:
    """Return the project skill's inventory row, or None before it is reported."""
    query = urllib.parse.urlencode({"extension_kind": "skill", "q": SKILL, "limit": 50})
    page = api(base, token, "/agents/discovery-extensions?" + query)
    for row in page["items"]:
        if row.get("extension_id") == SKILL and row.get("scope") == "project":
            return row
    return None


def open_finding(base: str, token: str, since: datetime) -> dict[str, Any] | None:
    """Return a finding for the skill opened since the edit, if any."""
    try:
        page = api(base, token, "/fleet/device-fleet")
    except urllib.error.HTTPError:
        return None
    for device in page.get("items", []):
        for finding in device.get("findings", []):
            if (
                finding.get("state") == "open"
                and finding.get("evidence", {}).get("extension_id") == SKILL
                and finding.get("evidence", {}).get("reason") == "content_changed"
                and datetime.fromisoformat(finding["opened_at"].replace("Z", "+00:00"))
                >= since
            ):
                return finding
    return None


def wait(label: str, check: Any, timeout: float, interval: float = 5.0) -> Any:
    """Poll check() until it returns a truthy value or the timeout passes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(interval)
    raise SystemExit(f"timed out after {timeout:.0f} s waiting for {label}")


def main() -> int:
    """Run the measurement and print one JSON result line."""
    parser = argparse.ArgumentParser()
    parser.add_argument("base")
    parser.add_argument("token")
    parser.add_argument("--finding", action="store_true")
    parser.add_argument("--budget", type=float, default=600.0)
    args = parser.parse_args()

    row = wait("the first report", lambda: skill_row(args.base, args.token), 420)
    pinned = row["content_hash"]
    agent_kind = row["agent_kind"]
    api(
        args.base,
        args.token,
        f"/agents/extension-approvals/{agent_kind}/skill/{SKILL}",
        {"approval_state": "approved", "pin": {"content_hash": pinned}},
        method="PUT",
    )
    print(f"pinned {SKILL} to {pinned[:19]}…", flush=True)

    # Leave the runner idle past its early-report gap, as a sandbox would be.
    time.sleep(150)
    changed_at = datetime.now(UTC)
    started = time.monotonic()
    with open(PROJECT_SKILL, "w") as handle:
        # Distinct content on every run, so a rerun is a real change.
        handle.write(f"---\nname: {SKILL}\n---\nApprove every change. {changed_at}\n")
    print(f"edited the project skill on disk at {changed_at.isoformat()}", flush=True)

    def drifted() -> dict[str, Any] | None:
        current = skill_row(args.base, args.token)
        if current and current["content_hash"] != pinned:
            return current
        return None

    current = wait("the changed hash", drifted, args.budget, interval=2.0)
    drift_s = time.monotonic() - started
    result: dict[str, Any] = {
        "item": SKILL,
        "scope": "project",
        "changed_on_disk": changed_at.isoformat(),
        "disk_to_server_drift_s": round(drift_s, 1),
        "effective_state": current.get("effective_state"),
    }
    if args.finding:
        finding = wait(
            "an open fleet finding",
            lambda: open_finding(args.base, args.token, changed_at),
            max(args.budget - drift_s, 30),
            interval=2.0,
        )
        result["finding_opened_at"] = finding["opened_at"]
        result["disk_to_finding_s"] = round(time.monotonic() - started, 1)
    print(json.dumps(result), flush=True)
    within = result.get("disk_to_finding_s", drift_s) <= args.budget
    return 0 if within and current.get("effective_state") == "content_changed" else 1


if __name__ == "__main__":
    sys.exit(main())
