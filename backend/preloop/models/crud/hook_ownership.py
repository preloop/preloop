"""Keep what devices say about Preloop's own hooks in line with the stored text.

A device flags each hook command as Preloop's own or not. An older collector
looks only at the first words, so the flag can stand on a command that runs
something else behind them. Where the command text is stored, the text decides:
it can take the flag away, never add it.

Nothing here logs a command.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.expected_device import crud_expected_device
from preloop.models.crud.extension_risk_check import crud_extension_risk_check
from preloop.services.preloop_hooks import HookReading, read_hooks

logger = logging.getLogger(__name__)

BACKFILL = "hook_ownership"
#: Stored hooks read in one committed batch.
BATCH = 200


def limits(db: Session, account_id: UUID, hashes: Iterable[str]) -> dict[str, int]:
    """How many commands of each hook can be Preloop's own, by content hash.

    A hook without stored text is not listed.
    """
    content = models.ExtensionContent
    wanted = sorted(set(hashes))
    if not wanted:
        return {}
    return {
        digest: count
        for digest, count in db.execute(
            select(content.content_hash, content.preloop_commands).where(
                content.account_id == account_id,
                content.extension_kind == "hook",
                content.content_hash.in_(wanted),
                content.preloop_commands.is_not(None),
            )
        )
    }


def corrected(details: dict[str, Any] | None, limit: int | None) -> dict[str, Any]:
    """Drop the device's flags when they claim more than the text allows.

    Args:
        details: Reported details of one hook.
        limit: Most commands that can be Preloop's own. None without text.

    Returns:
        The details, unchanged unless at least one flag is wrong. Which one is
        not known, so then none of them counts.
    """
    details = details or {}
    matchers = details.get("hook_matchers") or []
    flagged = sum(
        bool(command.get("preloop_managed"))
        for matcher in matchers
        for command in matcher.get("commands") or []
    )
    if limit is None or flagged <= limit:
        return details
    return {
        **details,
        "hook_matchers": [
            {
                **matcher,
                "commands": [
                    {**command, "preloop_managed": False}
                    for command in matcher.get("commands") or []
                ],
            }
            for matcher in matchers
        ],
    }


def settle(
    db: Session,
    *,
    account_id: UUID,
    content_id: UUID,
    content_hash: str,
    reading: HookReading,
) -> None:
    """Act on what newly read text says. The caller commits.

    A risk result of a hook that is Preloop's own is dropped: the console says
    whose it is instead. Flags the text disproves are taken away on every
    device of the account, and the decision they skipped is asked for.
    """
    if reading.own:
        crud_extension_risk_check.forget(db, content_id=content_id)
    if reading.commands is None:
        return
    row = models.DiscoveredExtension
    subjects = set()
    for found in db.scalars(
        select(row).where(
            row.account_id == account_id,
            row.extension_kind == "hook",
            row.content_hash == content_hash,
        )
    ):
        details = corrected(found.details, reading.commands)
        if found.details and details != found.details:
            found.details = details
            subjects.add((found.agent_kind, "hook", found.extension_id))
    if subjects:
        from . import discovery_review

        db.flush()
        discovery_review.refresh(db, account_id, subjects=subjects)


def backfill(db: Session) -> bool:
    """Read one batch of the hooks stored before their text was classified.

    Returns:
        True once no stored hook is left.
    """
    from .extension_content import crud_extension_content

    cursor = db.execute(
        text(
            "SELECT last_usage_id FROM agent_usage_backfill WHERE name = :name "
            "FOR UPDATE"
        ),
        {"name": BACKFILL},
    ).scalar()
    content = models.ExtensionContent
    query = select(content).where(
        content.extension_kind == "hook", content.stored_count > 0
    )
    if cursor is not None:
        query = query.where(content.id > cursor)
    rows = list(db.scalars(query.order_by(content.id).limit(BATCH)))
    # The same order of locks as a report: the account, then its rows.
    for account_id in sorted({row.account_id for row in rows}):
        crud_expected_device.lock_account(db, account_id=account_id)
    for row in rows:
        db.refresh(row)
        if row.preloop_commands is not None:
            continue
        try:
            reading = read_hooks(crud_extension_content.document(row))
        except ValueError:
            logger.warning("Stored hook cannot be read: content=%s", row.id)
            continue
        db.execute(
            update(content)
            .where(content.id == row.id)
            .values(preloop_commands=reading.commands, preloop_own=reading.own)
            # The time of the last upload stays.
            .values(updated_at=content.updated_at)
        )
        settle(
            db,
            account_id=row.account_id,
            content_id=row.id,
            content_hash=row.content_hash,
            reading=reading,
        )
    ready = len(rows) < BATCH
    db.execute(
        text(
            "UPDATE agent_usage_backfill SET updated_at = now(), "
            "last_usage_id = COALESCE(:last, last_usage_id), "
            "ready = ready OR :ready WHERE name = :name"
        ),
        {"last": rows[-1].id if rows else None, "ready": ready, "name": BACKFILL},
    )
    return ready
