"""Close Inbox items without deciding them.

A dismissal never starts, resumes or prompts a session or a run. A request is
closed as cancelled, so whoever waits for it is told that nobody decided. A
worker or advisory row is hidden until it changes, and can be restored.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC
from functools import partial
from typing import Any, Literal, cast
from uuid import UUID

import anyio
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.models import models
from preloop.models.crud import (
    console_inbox,
    crud_attention_dismissal,
    session_supervision,
)
from preloop.models.crud.console_inbox import InboxAccess, request_revision
from preloop.models.db.session import get_async_db_session
from preloop.services import worker_inbox
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)
from preloop.services.spend_outliers import record_dismissal

Outcome = Literal["dismissed", "already_decided", "changed", "forbidden", "not_found"]
REQUEST_PREFIX = "approval:"


@dataclass
class Dismissal:
    """What became of one item of a selection."""

    id: str
    result: Outcome = "not_found"
    #: The person who closed or decided it first, by id until it is named.
    by: str | None = None
    can_restore: bool = False


@dataclass(frozen=True)
class Caller:
    """The person who dismisses, and how they are signed in."""

    user: models.User
    access: InboxAccess
    base_url: str
    channel: str | None
    #: Checks a request that takes more than the caller's rights. It raises
    #: HTTPException when this sign-in may not close it.
    authorize: Callable[[Any, models.ApprovalRequest], Awaitable[None]]
    #: Runs after a request was closed.
    closed: Callable[[models.ApprovalRequest], Awaitable[None]]
    #: Runs a coroutine function with its arguments after the answer is sent.
    later: Callable[..., None]


def _key(item: str, prefix: str) -> UUID | None:
    """The entity id behind an item id of this kind."""
    try:
        return UUID(item.removeprefix(prefix)) if item.startswith(prefix) else None
    except ValueError:
        return None


def dismiss(
    db: Session, caller: Caller, items: Sequence[tuple[str, str]]
) -> list[Dismissal]:
    """Dismiss one selection of Inbox items.

    Runs on a worker thread of the event loop. Items are independent: one that
    cannot be dismissed costs that item and nothing else.

    Args:
        db: Active session of the caller.
        caller: Who dismisses.
        items: Item ids with the revision each person saw, without repeats.

    Returns:
        One result per item, in the order given.
    """
    results = {item: Dismissal(item) for item, _ in items}
    revisions = dict(items)
    requests = {key: item for item in revisions if (key := _key(item, REQUEST_PREFIX))}
    advisory = {
        item: revision
        for item, revision in revisions.items()
        if not item.startswith(REQUEST_PREFIX)
    }
    if advisory:
        _dismiss_advisory(db, caller, advisory, results)
    if requests:
        _dismiss_requests(db, caller, requests, revisions, results)
    _name(db, caller, results.values())
    return list(results.values())


def _dismiss_advisory(
    db: Session, caller: Caller, items: dict[str, str], results: dict[str, Dismissal]
) -> None:
    """Hide worker and advisory rows until they change."""
    user = caller.user
    account_id = str(user.account_id)
    spawns = {
        key: item for item in items if (key := _key(item, worker_inbox.ITEM_PREFIX))
    }
    # An answer takes the same lock, so a question is answered or dismissed.
    session_supervision.lock_spawns(db, account_id, spawns)
    rows = console_inbox.advisory_rows(db, user, caller.access, items)
    wanted: dict[str, str] = {}
    for item, revision in items.items():
        row = rows.get(item)
        if row is None:
            continue
        if not row.can_dismiss or row.fingerprint is None:
            results[item].result = "forbidden"
        elif row.revision != revision:
            results[item].result = "changed"
        else:
            wanted[item] = row.fingerprint
    claimed = crud_attention_dismissal.claim(
        db,
        account_id=user.account_id,
        fingerprints=wanted,
        dismissed_by_user_id=user.id,
    )
    db.commit()
    for item in claimed:
        results[item].result = "dismissed"
        results[item].can_restore = True
    for item in items.keys() - rows.keys() | (wanted.keys() - claimed):
        _explain_absence(db, caller, item, results[item])
    for key, item in spawns.items():
        if item in claimed:
            emit_account_event(
                build_account_event(
                    account_id=account_id,
                    topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
                    # Every open Inbox already reads again on this event.
                    event_type="runtime_session_question_answered",
                    payload={"spawn_id": str(key), "dismissed": True},
                )
            )
    for item in claimed - set(spawns.values()):
        dismissal = crud_attention_dismissal.get_by_item(
            db, account_id=user.account_id, item_id=item
        )
        if dismissal is not None:
            record_dismissal(
                db,
                account_id=user.account_id,
                item_id=item,
                fingerprint=dismissal.fingerprint,
                dismissed_at=dismissal.created_at.replace(tzinfo=UTC),
            )


def _explain_absence(db: Session, caller: Caller, item: str, result: Dismissal) -> None:
    """Say why a row the person saw is not in their Inbox any more."""
    key = _key(item, worker_inbox.ITEM_PREFIX)
    if item.startswith(worker_inbox.ITEM_PREFIX):
        spawn = (
            db.get(models.SessionSpawn, key)
            if key and caller.access.view_sessions
            else None
        )
        if spawn is None or spawn.account_id != caller.user.account_id:
            return
        if not worker_inbox.visible_rows(db, caller.user, [(spawn, None)])[0]:
            return
        result.result = "changed"
    earlier = crud_attention_dismissal.get_by_item(
        db, account_id=caller.user.account_id, item_id=item
    )
    if earlier is not None:
        result.result = "already_decided"
        result.by = (
            str(earlier.dismissed_by_user_id) if earlier.dismissed_by_user_id else None
        )


def _dismiss_requests(
    db: Session,
    caller: Caller,
    requests: dict[UUID, str],
    revisions: dict[str, str],
    results: dict[str, Dismissal],
) -> None:
    """Close approvals and questions as cancelled, one after the other."""
    rows = console_inbox.requests_to_dismiss(db, caller.user, caller.access, requests)
    wanted: dict[UUID, str] = {}
    for key, (row, may) in rows.items():
        result = results[requests[key]]
        if row.status != "pending":
            result.result = "already_decided"
        elif not may:
            result.result = "forbidden"
        else:
            wanted[key] = revisions[requests[key]]
    outcomes = anyio.from_thread.run(_close, caller, wanted) if wanted else {}
    for key, outcome in outcomes.items():
        results[requests[key]].result = outcome
    late = [key for key in rows if results[requests[key]].result == "already_decided"]
    for key, (row, _) in console_inbox.requests_to_dismiss(
        db, caller.user, caller.access, late, fresh=True
    ).items():
        results[requests[key]].by = console_inbox.closed_by_whom(row)


def _still_shown(revision: str, row: models.ApprovalRequest) -> bool:
    """Whether the locked request is still the one the person looked at."""
    return request_revision(row) == revision


async def _close(caller: Caller, wanted: dict[UUID, str]) -> dict[UUID, Outcome]:
    """Close each request on the async session its live callers use."""
    from preloop.services.approval_service import ApprovalService

    outcomes: dict[UUID, Outcome] = {}
    async with get_async_db_session() as db:
        service = ApprovalService(db, caller.base_url)
        plain, closed = await service.dismiss_plain_requests(
            wanted,
            account_id=caller.user.account_id,
            user_id=caller.user.id,
            channel=caller.channel,
            still_shown=lambda row, seen: _still_shown(seen, row),
        )
        outcomes.update(cast(dict[UUID, Outcome], plain))
        if closed:
            caller.later(_announce, closed, caller.base_url)
        # The rest one after the other: each ends a run or advances a plan.
        for key, revision in wanted.items():
            if key in outcomes:
                continue
            try:
                row = await service.get_approval_request(key)
                if row is None:
                    outcomes[key] = "not_found"
                    continue
                await caller.authorize(service, row)
                row = await service.dismiss_request(
                    key,
                    user_id=caller.user.id,
                    channel=caller.channel,
                    still_shown=partial(_still_shown, revision),
                )
                if row is None:
                    outcomes[key] = "not_found"
                elif service.resolved_in_this_call:
                    outcomes[key] = "dismissed"
                    await caller.closed(row)
                elif row.status == "pending":
                    outcomes[key] = "changed"
                else:
                    outcomes[key] = "already_decided"
            except HTTPException as error:
                await db.rollback()
                if error.status_code not in (403, 409):
                    raise
                outcomes[key] = "forbidden" if error.status_code == 403 else "changed"
    return outcomes


async def _announce(requests: Sequence[models.ApprovalRequest], base_url: str) -> None:
    """Send the live events once the person has their answer."""
    from preloop.services.approval_service import ApprovalService

    async with get_async_db_session() as db:
        await ApprovalService(db, base_url).announce_dismissed(requests)


def _name(db: Session, caller: Caller, results: Any) -> None:
    """Replace the id of a person by their name, as far as it may be shown."""
    user = caller.user
    others = {
        UUID(result.by)
        for result in results
        if result.by and result.by != str(user.id) and _is_id(result.by)
    }
    names = (
        console_inbox.member_names(db, user, others)
        if caller.access.name_people
        else {}
    )
    names[str(user.id)] = member_name(user)
    for result in results:
        result.by = names.get(result.by) if result.by else None


def _is_id(value: str) -> bool:
    """Whether a recorded voter is a member id and not "anonymous"."""
    try:
        UUID(value)
    except ValueError:
        return False
    return True
