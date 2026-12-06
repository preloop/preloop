"""The decision set a Claude organization device evaluates offline (#2865).

The plugin's PreToolUse hook has no network budget, so it looks Skill,
SlashCommand, Agent, Task and MCP calls up in a cached set built here from
the account's extension approvals, their pins and the account's
``EnforcementOptions``:

* ``deny_unapproved_at_runtime`` off: the set is empty and unknown
  extensions are allowed. Nothing is denied.
* Otherwise one entry per ``claude_code`` approval. Unapproved is ``deny``.
  Approved with no content condition is ``allow``. Approved with pins (or an
  exact content scope) is ``allow`` in the tab-separated form only when every
  row this device last reported for it has ``effective_state`` approved;
  otherwise ``deny`` with a content-changed reason. The JSON form, for the
  CLI layer, carries the pins and leaves the comparison to the CLI.
* ``unknown`` is ``allow`` in v1; the field exists so the plugin does not
  change when a deny-unknown option arrives.

Reasons name the organization and never carry an admin's note.

The revision is the SHA-256 of the tab-separated body without the
``generated`` field, followed by the pins of every entry, so a pin change
the JSON form carries also moves the revision.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_discovered_extension,
    crud_extension_approval,
)
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.models.crud.extension_approval import effective_state
from preloop.schemas.extension_policy import EnforcementOptions

#: Agent kind the plugin layer reports and decides for.
AGENT_KIND = "claude_code"
#: Most entry lines served; beyond it the header says ``truncated=1``.
MAX_LINES = 2000
#: Unknown extensions are allowed in v1.
UNKNOWN_POLICY = "allow"
HEADER = "#preloop.decisions.v1"

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass(frozen=True)
class Entry:
    """One decision.

    Attributes:
        kind: Extension kind.
        extension_id: Extension id.
        decision: ``allow`` or ``deny`` for the tab-separated form.
        reason: Shown to the developer on deny.
        pins: Pinned content hashes (JSON form).
        content_scope: Approval content scope (JSON form).
        json_decision: The decision the JSON form carries.
    """

    kind: str
    extension_id: str
    decision: str
    reason: str
    pins: tuple[str, ...] = ()
    content_scope: Optional[str] = None
    json_decision: str = ""


@dataclass(frozen=True)
class DecisionSet:
    """A built set, ready to render.

    Attributes:
        entries: Entries, sorted, at most :data:`MAX_LINES`.
        unknown: Policy for extensions with no entry.
        truncated: Whether entries were cut.
        revision: ``sha256:<hex>``.
        generated: Build time.
    """

    entries: list[Entry]
    unknown: str
    truncated: bool
    revision: str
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


def _revision(entries: list[Entry], unknown: str, truncated: bool) -> str:
    header = f"{HEADER}\tunknown={unknown}" + ("\ttruncated=1" if truncated else "")
    body = "\n".join([header, *_lines(entries)]) + "\n"
    pins = json.dumps(
        [[e.kind, e.extension_id, list(e.pins), e.content_scope] for e in entries],
        separators=(",", ":"),
    )
    digest = hashlib.sha256((body + "#pins " + pins).encode("utf-8")).hexdigest()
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
) -> DecisionSet:
    """Build the decision set for one device.

    Args:
        db: Database session.
        device: The device asking.
        org_name: Organization label used in reasons.
        discovery: Whether the connection has discovery on; off gives the
            empty set.

    Returns:
        The decision set.
    """
    if not discovery:
        return empty()
    policy = policies.get(db, account_id=device.account_id, agent_kind=AGENT_KIND)
    options = EnforcementOptions.model_validate(policy.options if policy else {})
    if not options.deny_unapproved_at_runtime:
        return empty()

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
    for row in crud_discovered_extension.present_for_profile(
        db,
        account_id=device.account_id,
        fingerprint=device_fingerprint(device),
        profile_ref=device.user_ref,
        agent_kind=AGENT_KIND,
    ):
        reported.setdefault((row.extension_kind, row.extension_id), []).append(row)

    entries: list[Entry] = []
    for approval in approvals:
        kind, ident = approval.extension_kind, approval.extension_id
        if approval.approval_state == "unapproved":
            reason = f"Not approved by {org}"
            entries.append(Entry(kind, ident, "deny", reason, json_decision="deny"))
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
        entries.append(
            Entry(kind, ident, decision, reason, hashes, scope, json_decision="allow")
        )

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
        revision=_revision(entries, UNKNOWN_POLICY, truncated),
    )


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
        "entries": [
            {
                "kind": e.kind,
                "id": e.extension_id,
                "decision": e.json_decision or e.decision,
                "reason": e.reason if e.json_decision == "deny" else "",
                "pins": list(e.pins),
                "content_scope": e.content_scope,
            }
            for e in decisions.entries
        ],
    }
