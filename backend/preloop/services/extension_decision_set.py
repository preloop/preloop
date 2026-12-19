"""The decision set a Claude organization device evaluates offline (#2865).

The plugin's PreToolUse hook has no network budget, so it looks Skill,
SlashCommand, Agent, Task and MCP calls up in a cached set built here from
the account's extension approvals, their pins and the account's
``EnforcementOptions``:

* With the runtime option off, an enabled discovery rule can still refuse
  supported definitions reported by this device. Unreported names stay
  allowed. Without scoped refusals the set is empty.
* Otherwise one entry per ``claude_code`` approval. Unapproved is ``deny``.
  Approved with no content condition is ``allow``. Approved with pins (or an
  exact content scope) is ``allow`` in the tab-separated form only when every
  row this device last reported for it has ``effective_state`` approved;
  otherwise ``deny`` with a content-changed reason. The JSON form keeps
  the same verdict and carries pins so the CLI can recheck allowed local
  definitions when invoked.
* Every skill, command, custom subagent or MCP server this device reported
  that nobody has decided on (no approval, or ``unknown``) is ``deny`` with
  :func:`extension_runtime_deny.undecided_reason` and the console link, so
  Block means the same on the org route as on the CLI route. A definition
  provided by an approved plugin is left to that plugin's approval.
* ``unknown`` stays ``allow``: an extension the device never reported is
  most often one built into Claude Code (``general-purpose``, ``/help``),
  which no approval list names. A new definition is denied from the first
  report that lists it (a config change triggers one within a minute).
  Before that report, the JSON form's ``undecided_local: deny`` tells the
  CLI layer to deny a call that resolves to a skill, command or subagent
  definition on disk that the set does not name, so a teammate's freshly
  installed skill is blocked on its first use too.
* Once the device enrolled, its CLI layer reports with the device's runner
  under a profile reference of its own; those rows count as this device's.

Reasons name the organization and never carry an admin's note.

The revision is the SHA-256 of the tab-separated body without the
``generated`` field, followed by the JSON verdict and pins of every entry.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from preloop.models import models
from preloop.models.crud import (
    crud_discovered_extension,
    crud_extension_approval,
)
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.models.crud.extension_approval import effective_state
from preloop.schemas.extension_policy import EnforcementOptions
from preloop.services.extension_runtime_deny import (
    review_url,
    undecided_reason,
    with_review_hint,
)
from sqlalchemy.orm import Session

#: Agent kind the plugin layer reports and decides for.
AGENT_KIND = "claude_code"
#: Most entry lines served; beyond it the header says ``truncated=1``.
MAX_LINES = 2000
#: Extensions the device never reported are allowed (see the module doc).
UNKNOWN_POLICY = "allow"
#: Kinds a call can invoke; an undecided one is denied under Block.
UNDECIDED_KINDS = ("skill", "command", "subagent", "mcp_server")
#: Kinds one call name can resolve to, folded together.
_SIBLING = {"command": "skill"}
#: The managed Preloop MCP server is never a third-party extension.
MANAGED_MCP_SERVER = "preloop"
HEADER = "#preloop.decisions.v1"

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass(frozen=True)
class Entry:
    """One decision.

    Attributes:
        kind: Extension kind.
        extension_id: Extension id.
        decision: ``allow`` or ``deny`` in either format.
        reason: Shown to the developer on deny.
        pins: Pinned content hashes (JSON form).
        content_scope: Approval content scope (JSON form).
    """

    kind: str
    extension_id: str
    decision: str
    reason: str
    pins: tuple[str, ...] = ()
    content_scope: Optional[str] = None


@dataclass(frozen=True)
class DecisionSet:
    """A built set, ready to render.

    Attributes:
        entries: Entries, sorted, at most :data:`MAX_LINES`.
        unknown: Policy for extensions with no entry.
        truncated: Whether entries were cut.
        revision: ``sha256:<hex>``.
        block: Whether Block is on, so the CLI layer denies a local
            definition the set does not name yet (JSON form).
        generated: Build time.
    """

    entries: list[Entry]
    unknown: str
    truncated: bool
    revision: str
    block: bool = False
    generated: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def device_fingerprint(device: models.ClaudeOrgDevice) -> str:
    """The fingerprint the plugin layer's rows are stored under.

    Args:
        device: The device.

    Returns:
        The CLI fingerprint once linked, else the plugin device reference.
    """
    return device.workstation_fingerprint or device.plugin_device_ref


def _clean(text: str) -> str:
    return _CONTROL.sub(" ", text).strip()


def _lines(entries: list[Entry]) -> list[str]:
    return [f"{e.kind}\t{e.extension_id}\t{e.decision}\t{e.reason}" for e in entries]


def _revision(
    entries: list[Entry], unknown: str, truncated: bool, block: bool = False
) -> str:
    header = f"{HEADER}\tunknown={unknown}" + ("\ttruncated=1" if truncated else "")
    body = "\n".join([header, *_lines(entries)]) + "\n"
    # Include the JSON verdict so older caches cannot retain an allow that
    # the TSV form already denied.
    json_fields = json.dumps(
        [
            [e.kind, e.extension_id, list(e.pins), e.content_scope, e.decision]
            for e in entries
        ],
        separators=(",", ":"),
    )
    # Block changes the JSON form even when no entry does (a device that
    # reported nothing yet), so a cached set must not survive the switch.
    tail = "\n#undecided_local deny" if block else ""
    material = body + "#pins " + json_fields + tail
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def empty() -> DecisionSet:
    """The set served when nothing is denied.

    Returns:
        An empty set with its stable revision.
    """
    return DecisionSet(
        entries=[],
        unknown=UNKNOWN_POLICY,
        truncated=False,
        revision=_revision([], UNKNOWN_POLICY, False),
    )


def build(
    db: Session,
    *,
    device: models.ClaudeOrgDevice,
    org_name: str,
    discovery: bool = True,
    base_url: Optional[str] = None,
) -> DecisionSet:
    """Build the decision set for one device.

    Args:
        db: Database session.
        device: The device asking.
        org_name: Organization label used in reasons.
        discovery: Whether the connection has discovery on; off gives the
            empty set.
        base_url: Public Preloop URL for the console link in undecided
            reasons; omitted when None.

    Returns:
        The decision set.
    """
    if not discovery:
        return empty()
    policy = policies.get(db, account_id=device.account_id, agent_kind=AGENT_KIND)
    options = EnforcementOptions.model_validate(policy.options if policy else {})
    if not options.deny_unapproved_at_runtime:
        from preloop.models.crud import discovery_rule
        from preloop.services.extension_runtime_deny import discovery_url

        pending = discovery_rule.refusals(db, device.account_id)
        if not pending:
            return empty()
        reported_keys = {
            (r.extension_kind, r.extension_id) for r in _reported_rows(db, device)
        }
        entries_scoped = []
        for item in pending:
            if (item.kind, item.subject) not in reported_keys:
                continue
            url = (
                discovery_url(base_url, AGENT_KIND, item.kind, item.subject)
                if base_url
                else None
            )
            reason = with_review_hint(
                "Not approved for this account"
                if item.state == "decided"
                else undecided_reason(item.kind, item.subject),
                url,
            )
            entries_scoped.append(
                Entry(item.kind, item.subject, "deny", _clean(reason))
            )
        entries_scoped.sort(key=lambda e: (e.kind, e.extension_id))
        cut = len(entries_scoped) > MAX_LINES
        scoped = entries_scoped[:MAX_LINES]
        # Never enable undecided_local for a scoped rule.
        return DecisionSet(
            scoped, UNKNOWN_POLICY, cut, _revision(scoped, UNKNOWN_POLICY, cut)
        )

    org = _clean(org_name) or "your organization"
    approvals = [
        row
        for row in crud_extension_approval.list_all(db, account_id=device.account_id)
        if row.agent_kind == AGENT_KIND
        and row.approval_state in ("approved", "unapproved")
    ]
    pins = crud_extension_approval.pins_for(
        db,
        approval_ids=[row.id for row in approvals if row.approval_state == "approved"],
    )
    reported: dict[tuple[str, str], list[Any]] = {}
    for row in _reported_rows(db, device):
        reported.setdefault((row.extension_kind, row.extension_id), []).append(row)

    entries: list[Entry] = []
    for approval in approvals:
        kind, ident = approval.extension_kind, approval.extension_id
        if approval.approval_state == "unapproved":
            reason = f"Not approved by {org}"
            entries.append(Entry(kind, ident, "deny", reason))
            continue
        hashes = tuple(pin["content_hash"] for pin in pins.get(approval.id, []))
        scope = approval.content_scope
        decision, reason = "allow", ""
        if hashes or scope == "exact":
            rows = reported.get((kind, ident), [])
            states = {effective_state(row, approval, hashes) for row in rows}
            if not rows or states != {"approved"}:
                decision = "deny"
                reason = f"Content changed since approval by {org}"
        entries.append(Entry(kind, ident, decision, reason, hashes, scope))
    entries.extend(_undecided(reported, approvals, base_url))

    # The cap keeps enforcing lines first: denies, then allows bound to a pin
    # or exact scope. A plain allow decides the same as the unknown fallback,
    # so only those are cut while the denies fit.
    entries.sort(key=lambda e: (_cut_rank(e), e.kind, e.extension_id))
    truncated = len(entries) > MAX_LINES
    entries = sorted(entries[:MAX_LINES], key=lambda e: (e.kind, e.extension_id))
    return DecisionSet(
        entries=entries,
        unknown=UNKNOWN_POLICY,
        truncated=truncated,
        revision=_revision(entries, UNKNOWN_POLICY, truncated, block=True),
        block=True,
    )


def _reported_rows(db: Session, device: models.ClaudeOrgDevice) -> list[Any]:
    """Present rows this device reported, from either layer.

    Before enrollment the plugin layer reports under the device's
    ``user_ref``. Once enrolled, those rows are retired and the CLI layer
    reports with the device's runner under its own profile reference, so
    rows last reported by that runner count as well.

    Args:
        db: Database session.
        device: The device asking.

    Returns:
        Present rows, each once.
    """
    fingerprint = device_fingerprint(device)
    rows = {
        row.id: row
        for row in crud_discovered_extension.present_for_profile(
            db,
            account_id=device.account_id,
            fingerprint=fingerprint,
            profile_ref=device.user_ref,
            agent_kind=AGENT_KIND,
        )
    }
    if device.workstation_fingerprint and device.runner_id:
        for row in crud_discovered_extension.present_from_source(
            db,
            account_id=device.account_id,
            fingerprint=device.workstation_fingerprint,
            source_ref=device.runner_id,
            agent_kind=AGENT_KIND,
        ):
            rows.setdefault(row.id, row)
    return list(rows.values())


def _undecided(
    reported: dict[tuple[str, str], list[Any]],
    decided: list[Any],
    base_url: Optional[str],
) -> list[Entry]:
    """Deny lines for reported extensions nobody has approved or unapproved.

    Args:
        reported: The device's present rows by (kind, id).
        decided: Approved and Unapproved approvals of this agent kind.
        base_url: Public Preloop URL for the console link, or None.

    Returns:
        One ``deny`` entry per undecided (kind, id), sorted.
    """
    # A skill and a command share one name space in a call, and the hook lets
    # a deny line win, so a decision on either kind settles the name.
    known = {
        (_SIBLING.get(row.extension_kind, row.extension_kind), row.extension_id)
        for row in decided
    }
    approved_plugins = {
        row.extension_id.split("@", 1)[0]
        for row in decided
        if row.extension_kind == "plugin" and row.approval_state == "approved"
    }
    entries: list[Entry] = []
    for kind, ident in sorted(reported):
        if kind not in UNDECIDED_KINDS or (_SIBLING.get(kind, kind), ident) in known:
            continue
        if kind == "mcp_server" and ident == MANAGED_MCP_SERVER:
            continue
        if ":" in ident and ident.split(":", 1)[0] in approved_plugins:
            continue
        url = review_url(base_url, AGENT_KIND, kind, ident) if base_url else None
        reason = with_review_hint(undecided_reason(kind, ident), url)
        entries.append(Entry(kind, ident, "deny", _clean(reason)))
    return entries


def _cut_rank(entry: Entry) -> int:
    """Order in which entries survive the line cap (lower survives longer).

    Args:
        entry: One decision.

    Returns:
        0 for a deny, 1 for an allow bound to a pin or exact scope, 2 for a
        plain allow.
    """
    if entry.decision == "deny":
        return 0
    if entry.pins or entry.content_scope == "exact":
        return 1
    return 2


def render_tsv(decisions: DecisionSet) -> str:
    """The tab-separated form the shell layer reads.

    Args:
        decisions: A built set.

    Returns:
        Header line, then one line per entry, newline terminated.
    """
    generated = decisions.generated.strftime("%Y-%m-%dT%H:%M:%SZ")
    header = (
        f"{HEADER}\trevision={decisions.revision}\tunknown={decisions.unknown}"
        f"\tgenerated={generated}"
    )
    if decisions.truncated:
        header += "\ttruncated=1"
    return "\n".join([header, *_lines(decisions.entries)]) + "\n"


def render_json(decisions: DecisionSet) -> dict[str, Any]:
    """The JSON form the CLI layer reads.

    Args:
        decisions: A built set.

    Returns:
        A ``preloop.decisions.v1`` document.
    """
    return {
        "schema": "preloop.decisions.v1",
        "revision": decisions.revision,
        "unknown": decisions.unknown,
        "generated": decisions.generated.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "truncated": decisions.truncated,
        "undecided_local": "deny" if decisions.block else "allow",
        "entries": [
            {
                "kind": e.kind,
                "id": e.extension_id,
                "decision": e.decision,
                "reason": e.reason,
                "pins": list(e.pins),
                "content_scope": e.content_scope,
            }
            for e in decisions.entries
        ],
    }
