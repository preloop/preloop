"""What a person needs to decide a discovery: what changed, when and since what.

Both discovery queues (with and without an account rule) describe an item in
the same words, order it by the same date and put it in the same group.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any, Iterable, Mapping
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models

Key = tuple[str, str, str]

NOUNS = {
    "skill": "skill",
    "plugin": "plugin",
    "hook": "hook",
    "command": "command",
    "subagent": "subagent",
    "mcp_server": "MCP server",
    "agent": "agent type",
}
#: Identities sent in one ``IN`` list.
CHUNK = 1000
_LAST = 10**17


def aware(value: datetime | None) -> datetime | None:
    """Read a stored time as UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def change_of(effective_state: str | None) -> str:
    """Name what happened: ``new``, ``changed`` or ``unreadable``."""
    if effective_state == "content_changed":
        return "changed"
    return "unreadable" if effective_state == "content_unverified" else "new"


def title_of(change: str, extension_kind: str, name: str) -> str:
    """Say what happened to what, by kind and name."""
    noun = NOUNS.get(extension_kind, extension_kind)
    word = {"changed": "Changed", "unreadable": "Unreadable"}.get(change, "New")
    return f"{word} {noun}: {name}"


def group_of(
    extension_kind: str,
    extension_id: str,
    details: Mapping[str, Any] | None,
    content_hash: str | None,
    own: str,
) -> dict[str, str | None]:
    """Name what an item came with, so alike items can be decided together.

    The widest source wins: a marketplace, then a plugin, then the publisher
    the extension names itself. Without any, items with the same content are
    alike. Everything else is alone.

    Args:
        extension_kind: Kind of the extension.
        extension_id: Its identifier.
        details: The metadata the device reported.
        content_hash: The version to decide, if there is only one.
        own: An identity no other item has.

    Returns:
        ``key`` for ordering, ``kind`` of the source and its ``label``.
    """
    facts = details or {}
    plugin = facts.get("plugin") or ""
    market = facts.get("marketplace") or ""
    if extension_kind == "plugin":
        plugin, _, source = extension_id.partition("@")
        market = market or source
    for kind, label in (
        ("marketplace", market),
        ("plugin", plugin),
        ("publisher", facts.get("author") or ""),
    ):
        if label:
            return {
                "key": _key(kind, str(label).casefold()),
                "kind": kind,
                "label": str(label),
            }
    if content_hash:
        return {
            "key": _key("content", f"{extension_kind}:{content_hash}"),
            "kind": "content",
            "label": None,
        }
    return {"key": _key("own", own), "kind": "own", "label": None}


def _key(kind: str, value: str) -> str:
    return hashlib.sha256(f"{kind}\0{value}".encode()).hexdigest()[:16]


def ranked_group(group: str, rank: int) -> str:
    """Name the part of a group with one risk. Unchecked items keep the name."""
    return f"{group}{'n' if rank < 0 else 'p'}{abs(rank)}" if rank else group


def order_id(group: str, since: int, ident: str) -> str:
    """Order inside a group: newest first, then the identity.

    The parts are hexadecimal and decimal digits, which Python and every
    database collation sort alike.
    """
    return f"{group}:{_LAST - since:018d}:{ident}"


def read(db: Session, account_id: UUID) -> dict[Key, dict[str, Any]]:
    """Read the open versions of every present identity with their dates.

    Args:
        db: Active session.
        account_id: Account to read.

    Returns:
        Per identity the open (not approved) hashes, when the newest of them
        appeared, the last decision and the version approved last.
    """
    model, approval, pin = (
        models.DiscoveredExtension,
        models.ExtensionApproval,
        models.ExtensionApprovalPin,
    )
    approvals: dict[Key, Any] = {}
    owners: dict[UUID, Key] = {}
    for row in db.execute(
        select(
            approval.id,
            approval.agent_kind,
            approval.extension_kind,
            approval.extension_id,
            approval.approval_state,
            approval.revision,
            approval.decided_at,
        ).where(approval.account_id == account_id)
    ):
        key = (row.agent_kind, row.extension_kind, row.extension_id)
        approvals[key] = row
        owners[row.id] = key
    pins: dict[Key, list[str]] = {}
    for ident, content in db.execute(
        select(pin.approval_id, pin.content_hash)
        .join(approval, approval.id == pin.approval_id)
        .where(approval.account_id == account_id)
        .order_by(pin.pinned_at, pin.id)
    ):
        pins.setdefault(owners[ident], []).append(content)
    result: dict[Key, dict[str, Any]] = {}
    for agent, kind, ident, content, changed, undated in db.execute(
        select(
            model.agent_kind,
            model.extension_kind,
            model.extension_id,
            model.content_hash,
            func.min(model.content_changed_at),
            # One undated device had it first, so a later report is not the date.
            func.bool_or(model.content_changed_at.is_(None)),
        )
        .where(model.account_id == account_id, model.present.is_(True))
        .group_by(
            model.agent_kind,
            model.extension_kind,
            model.extension_id,
            model.content_hash,
        )
    ):
        key = (agent, kind, ident)
        decision = approvals.get(key)
        held = pins.get(key, [])
        facts = result.setdefault(
            key,
            {
                "open": [],
                "changed_at": None,
                "decided_at": aware(decision.decided_at) if decision else None,
                "revision": decision.revision if decision else 0,
                "baseline": held[-1]
                if held and decision and decision.approval_state == "approved"
                else None,
            },
        )
        if content is None or content in held:
            continue
        facts["open"].append(content)
        moment = None if undated else aware(changed)
        if moment and (facts["changed_at"] is None or moment > facts["changed_at"]):
            facts["changed_at"] = moment
    return result


def since_of(
    change: str,
    first_seen: datetime | None,
    changed_at: datetime | None,
    decided_at: datetime | None,
) -> datetime | None:
    """The date an item is ordered by.

    A change from before dates were recorded happened after the last
    decision, so that decision stands in for it.
    """
    if change == "new":
        return first_seen
    return changed_at or decided_at or first_seen


def add_text(db: Session, account_id: UUID, items: Iterable[dict[str, Any]]) -> None:
    """Say how much of each version can be read here, from counts alone.

    Args:
        db: Active session.
        account_id: Account the text belongs to.
        items: Evidence with ``extension_kind``, ``content_hash`` and
            ``baseline_hash``. ``text`` and ``baseline_text`` are added.
    """
    rows = list(items)
    content = models.ExtensionContent
    wanted = sorted(
        {
            (item["extension_kind"], item[field])
            for item in rows
            for field in ("content_hash", "baseline_hash")
            if item.get(field)
        }
    )
    stored: dict[tuple[str, str], Any] = {}
    for start in range(0, len(wanted), CHUNK):
        for row in db.execute(
            select(
                content.extension_kind,
                content.content_hash,
                content.verification,
                content.entry_count,
                content.stored_count,
                content.withheld_count,
                content.withheld_reason,
            ).where(
                content.account_id == account_id,
                tuple_(content.extension_kind, content.content_hash).in_(
                    wanted[start : start + CHUNK]
                ),
            )
        ):
            stored[(row.extension_kind, row.content_hash)] = row
    for item in rows:
        row = stored.get((item["extension_kind"], item.get("content_hash") or ""))
        base = stored.get((item["extension_kind"], item.get("baseline_hash") or ""))
        item["text"] = text_of(row)
        item["baseline_text"] = bool(base and base.stored_count)


def text_of(row: Any) -> dict[str, Any]:
    """Describe stored text: ``full``, ``partial`` or ``none``."""
    if row is None or not row.stored_count:
        return {
            "state": "none",
            "stored": 0,
            "entries": row.entry_count if row else 0,
            "withheld": row.withheld_count if row else 0,
            "reason": row.withheld_reason if row else None,
        }
    full = row.verification == "verified" and not row.withheld_count
    return {
        "state": "full" if full else "partial",
        "stored": row.stored_count,
        "entries": row.entry_count,
        "withheld": row.withheld_count,
        "reason": None if full else "withheld" if row.withheld_count else "redacted",
    }
