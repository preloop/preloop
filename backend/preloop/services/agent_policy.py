"""Evaluate a discovered agent against the account's agent-type policy.

The policy shape is deliberately small: a decision per agent type, plus an
optional minimum version and an optional list of blocked versions. That
covers "nothing older than X" (minimum) and "not version Y" (blocked)
without a range grammar. Blocked entries use the extension constraint
syntax: an exact version or a ``prefix.*`` wildcard.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

Verdict = Literal["needs_decision", "approved", "not_allowed"]
Reason = Literal[
    "undecided",
    "version_unknown",
    "approved",
    "not_allowed",
    "below_minimum",
    "blocked_version",
    "outside_pin",
]

_NUMBER = re.compile(r"\d+")


@dataclass(frozen=True)
class AgentPolicy:
    """The parts of an ``agent_approval`` row the evaluation needs."""

    approval_state: str
    min_version: str | None = None
    blocked_versions: tuple[str, ...] = ()
    exact_version: str | None = None


def _parts(version: str) -> list[int]:
    """Return the numeric components of a version's release part."""
    core = version.strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    return [int(n) for n in _NUMBER.findall(core)]


def version_key(version: str) -> tuple[int, ...]:
    """Return a comparable key from the numeric parts of a version.

    ``v2.1.4-beta`` becomes ``(2, 1, 4)``. Pre-release suffixes are ignored,
    which is the lenient reading for a minimum: ``2.0.0-rc1`` meets ``2.0.0``.

    Args:
        version: A version string as reported by a device.

    Returns:
        The numeric components, trailing zeros removed.
    """
    parts = _parts(version)
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def version_matches(version: str, pattern: str) -> bool:
    """Return whether a version equals a blocked entry or falls under it.

    Args:
        version: Reported version.
        pattern: Exact version or ``prefix.*``.

    Returns:
        True when blocked by this entry.
    """
    if pattern.endswith(".*"):
        # The prefix keeps its zeros: ``2.0.*`` must not read as ``2.*``.
        prefix = _parts(pattern[:-2])
        if not prefix:
            return False
        parts = _parts(version)
        parts += [0] * max(0, len(prefix) - len(parts))
        return parts[: len(prefix)] == prefix
    if not _parts(pattern):
        return version.strip() == pattern.strip()
    return version_key(version) == version_key(pattern)


def evaluate(policy: AgentPolicy | None, version: str | None) -> tuple[Verdict, Reason]:
    """Evaluate one agent type at one version.

    Args:
        policy: The account decision for the type, or None when none exists.
        version: The version a device reported, or None when unknown.

    Returns:
        The verdict and the reason behind it. A missing version never makes
        an agent not allowed: it needs a decision instead.
    """
    if policy is None or policy.approval_state == "unknown":
        return "needs_decision", "undecided"
    if policy.approval_state == "unapproved":
        return "not_allowed", "not_allowed"
    if policy.exact_version:
        if not version or not _parts(version):
            return "needs_decision", "version_unknown"
        return (
            ("approved", "approved")
            if version == policy.exact_version
            else ("not_allowed", "outside_pin")
        )
    if not policy.min_version and not policy.blocked_versions:
        return "approved", "approved"
    if not version or not _parts(version):
        # No version, or one with no numbers ("unknown", "dev"): never refuse
        # on data that cannot be compared.
        return "needs_decision", "version_unknown"
    if any(version_matches(version, p) for p in policy.blocked_versions):
        return "not_allowed", "blocked_version"
    if policy.min_version and version_key(version) < version_key(policy.min_version):
        return "not_allowed", "below_minimum"
    return "approved", "approved"


#: Devices listed inline per agent type; the counts always cover all.
MAX_DEVICES_PER_TYPE = 500
_RANK: dict[str, int] = {"not_allowed": 0, "needs_decision": 1, "approved": 2}


def _when(value: datetime | None) -> datetime:
    """Sort key for an optional timestamp; missing sorts first."""
    return value or datetime.min.replace(tzinfo=UTC)


def _policy_of(row: Any | None) -> AgentPolicy | None:
    """Build the evaluation input from an ``agent_approval`` row."""
    if row is None:
        return None
    return AgentPolicy(
        approval_state=str(row.approval_state),
        min_version=row.min_version,
        exact_version=getattr(row, "exact_version", None),
        blocked_versions=tuple(row.blocked_versions or ()),
    )


def build_inventory(
    sightings: list[dict[str, Any]], approvals: list[Any]
) -> list[dict[str, Any]]:
    """Group sightings by agent type and evaluate each against its decision.

    A type's verdict is its worst device: one device running a blocked
    version puts the type under "not allowed". Types that have a decision
    but no sightings are kept, so a policy is visible before anything runs.

    Args:
        sightings: Rows from ``crud_agent_approval.sightings``.
        approvals: ``agent_approval`` rows for the account.

    Returns:
        One dict per agent type, ordered by verdict then device count.
    """
    decisions = {row.agent_kind: row for row in approvals}
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for sighting in sightings:
        by_kind.setdefault(sighting["agent_kind"], []).append(sighting)
    for kind in decisions:
        by_kind.setdefault(kind, [])
    items: list[dict[str, Any]] = []
    for kind, rows in by_kind.items():
        policy = _policy_of(decisions.get(kind))
        # One device can report a type twice (discovery and runner); keep the
        # row that knows a version, else the most recent one.
        per_device: dict[str, dict[str, Any]] = {}
        for row in rows:
            held = per_device.get(row["device"])
            if (
                held is None
                or (row["version"] and not held["version"])
                or (
                    bool(row["version"]) == bool(held["version"])
                    and _when(row["last_seen_at"]) > _when(held["last_seen_at"])
                )
            ):
                merged = dict(row)
                if held is not None:
                    merged["onboarded"] = held["onboarded"] or row["onboarded"]
                    merged["candidate_id"] = held["candidate_id"] or row["candidate_id"]
                per_device[row["device"]] = merged
            else:
                held["onboarded"] = held["onboarded"] or row["onboarded"]
                held["candidate_id"] = held["candidate_id"] or row["candidate_id"]
        devices = []
        versions: dict[str | None, dict[str, Any]] = {}
        for row in per_device.values():
            verdict, reason = evaluate(policy, row["version"])
            devices.append({**row, "verdict": verdict, "reason": reason})
            bucket = versions.setdefault(
                row["version"],
                {
                    "version": row["version"],
                    "verdict": verdict,
                    "reason": reason,
                    "device_count": 0,
                },
            )
            bucket["device_count"] += 1
        devices.sort(key=lambda d: (_RANK[d["verdict"]], d["device"]))
        type_verdict: Verdict
        if devices:
            type_verdict = min((d["verdict"] for d in devices), key=lambda v: _RANK[v])
        elif policy is not None and policy.approval_state == "approved":
            # Nothing runs yet: the type reads as its decision alone.
            type_verdict = "approved"
        elif policy is not None and policy.approval_state == "unapproved":
            type_verdict = "not_allowed"
        else:
            type_verdict = "needs_decision"
        firsts = [d["first_seen_at"] for d in devices if d["first_seen_at"]]
        lasts = [d["last_seen_at"] for d in devices if d["last_seen_at"]]
        items.append(
            {
                "agent_kind": kind,
                "decision": decisions.get(kind),
                "verdict": type_verdict,
                "device_count": len(devices),
                "not_onboarded_count": sum(1 for d in devices if not d["onboarded"]),
                "versions": sorted(
                    versions.values(),
                    key=lambda v: version_key(v["version"] or ""),
                    reverse=True,
                ),
                "devices": devices[:MAX_DEVICES_PER_TYPE],
                "devices_truncated": len(devices) > MAX_DEVICES_PER_TYPE,
                "first_seen_at": min(firsts) if firsts else None,
                "last_seen_at": max(lasts) if lasts else None,
            }
        )
    items.sort(key=lambda i: (_RANK[i["verdict"]], -i["device_count"], i["agent_kind"]))
    return items
