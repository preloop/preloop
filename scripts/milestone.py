"""Stamp merged pull requests and completed issues with release milestones."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import os
import re
import subprocess
from typing import Any
from urllib.parse import quote, urlencode

from ci_control import GitHub

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def version(title: str) -> tuple[int, ...] | None:
    """Parse a numeric release title for semantic version comparison."""
    if VERSION.fullmatch(title):
        return tuple(map(int, title.split(".")))
    return None


def current_milestone(api: GitHub) -> dict[str, Any] | None:
    """Find the lowest open release milestone across all pages."""
    candidates = []
    for milestone in api.pages("milestones?state=open"):
        parsed = version(milestone["title"])
        if parsed is not None:
            candidates.append((parsed, milestone["number"], milestone))
    return min(candidates)[2] if candidates else None


def eligible(
    item: dict[str, Any],
    target_version: tuple[int, ...],
    since: datetime | None,
    until: datetime | None,
) -> bool:
    """Check the item's closure reason, sweep window and milestone."""
    if item["state"] != "closed":
        return False
    if since is not None:
        if not item.get("closed_at"):
            return False
        closed_at = timestamp(item["closed_at"])
        if closed_at < since or (until is not None and closed_at > until):
            return False
    if "pull_request" in item:
        if not item["pull_request"].get("merged_at"):
            return False
    elif item.get("state_reason") != "completed":
        return False

    milestone = item.get("milestone")
    if milestone is None:
        return True
    if milestone["state"] != "open":
        return False
    existing = version(milestone["title"])
    return existing is not None and existing > target_version


def timestamp(value: str) -> datetime:
    """Parse an ISO timestamp, treating a missing offset as UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def since_time(api: GitHub, value: str) -> datetime:
    """Resolve an ISO timestamp or use the Git tag's creation time."""
    try:
        return timestamp(value)
    except ValueError:
        ref = api.request(f"git/ref/tags/{quote(value, safe='/')}")["object"]
    while ref["type"] == "tag":
        tag = api.request(f"git/tags/{ref['sha']}")
        if tag.get("tagger"):
            return timestamp(tag["tagger"]["date"])
        ref = tag["object"]
    commit = api.request(f"git/commits/{ref['sha']}")
    return timestamp(commit["committer"]["date"])


def stamp(
    api: GitHub,
    target: dict[str, Any],
    *,
    dry_run: bool,
    since: datetime | None = None,
    until: datetime | None = None,
    number: int | None = None,
) -> None:
    """Stamp a single event item or eligible closures across the sweep window."""
    target_version = version(target["title"])
    assert target_version is not None
    if number is not None:
        items = [api.request(f"issues/{number}")]
    else:
        assert since is not None
        # The API filters by updated_at strictly after since. Use a one-second
        # overlap to include closures at the boundary, then filter by closed_at.
        query = urlencode(
            {
                "state": "closed",
                "sort": "created",
                "direction": "asc",
                "since": (since - timedelta(seconds=1))
                .astimezone(timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z"),
            }
        )
        items = api.pages(f"issues?{query}")
    count = 0
    for item in items:
        if not eligible(item, target_version, since, until):
            continue
        path = f"issues/{item['number']}"
        if number is None and not dry_run:
            # A user or another run may have updated the item during pagination.
            item = api.request(path)
            if not eligible(item, target_version, since, until):
                continue
        if not dry_run:
            api.request(path, {"milestone": target["number"]}, method="PATCH")
        previous = item.get("milestone")
        old_title = previous["title"] if previous else "(none)"
        kind = "PR" if "pull_request" in item else "Issue"
        action = "Would stamp" if dry_run else "Stamped"
        print(f"{action} {kind} #{item['number']}: {old_title} -> {target['title']}")
        count += 1
    action = "Would stamp" if dry_run else "Stamped"
    print(f"{action} {count} item(s) for milestone {target['title']}.")


def previous_final_tag(tag: str) -> str | None:
    """Find the highest earlier final version reachable from the release tag."""
    current = version(tag.removeprefix("v"))
    assert current is not None
    result = subprocess.run(
        ["git", "tag", "--merged", f"refs/tags/{tag}"],
        check=True,
        capture_output=True,
        text=True,
    )
    candidates = []
    for name in result.stdout.splitlines():
        if name.startswith("v"):
            parsed = version(name[1:])
            if parsed is not None and parsed < current:
                candidates.append((parsed, name))
    return max(candidates)[1] if candidates else None


def finish_release(api: GitHub, tag: str) -> None:
    """Sweep for the final release, then close its milestone after success."""
    title = tag.removeprefix("v")
    if not tag.startswith("v") or version(title) is None:
        return
    target = next(
        (row for row in api.pages("milestones?state=all") if row["title"] == title),
        None,
    )
    if target is not None and target["state"] == "closed":
        print(f"Milestone {title} is already closed.")
        return

    previous = previous_final_tag(tag)
    since = since_time(api, previous) if previous else EPOCH
    until = since_time(api, tag)
    if target is None:
        target = api.request("milestones", {"title": title}, method="POST")
    stamp(api, target, since=since, until=until, dry_run=False)
    api.request(f"milestones/{target['number']}", {"state": "closed"}, method="PATCH")
    print(f"Closed milestone {title}.")


def main() -> None:
    """Run one milestone event, sweep, or release finalization."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--issue", type=int, help="Issue or pull request number")
    mode.add_argument("--since", help="Sweep from an ISO timestamp or Git tag")
    mode.add_argument("--release", help="Sweep and close the milestone for a final tag")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.repo:
        parser.error("--repo or GITHUB_REPOSITORY is required")
    if args.release and args.dry_run:
        parser.error("--dry-run is supported with --since or --issue")
    api = GitHub(args.repo)
    if args.release:
        finish_release(api, args.release)
        return

    target = current_milestone(api)
    if target is None:
        print("No open release milestone.")
        return
    since = since_time(api, args.since) if args.since else None
    stamp(api, target, dry_run=args.dry_run, since=since, number=args.issue)


if __name__ == "__main__":
    main()
