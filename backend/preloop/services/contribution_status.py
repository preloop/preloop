"""Authenticated, cumulative delivery evidence. Merge is never availability."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import access_request, contribution
from preloop.services import contribution_run as runs

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxAccess, InboxCoverage, InboxEntry


VERSION = r"^v?[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?$"


class Delivery(BaseModel):
    """One full observation from the installation's trusted reconciler.

    The join to deployment proof stays private. Independent of delivery order,
    only the latest authenticated observation can change effective availability.
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: UUID = Field(strict=False)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    sequence: int = Field(gt=0)
    number: int = Field(gt=0)
    change: int | None = Field(default=None, gt=0)
    state: Literal["opened", "closed", "declined", "merged"]
    release: str | None = Field(default=None, pattern=VERSION, max_length=64)
    included_change: int | None = Field(default=None, gt=0)
    rollout_account: UUID | None = Field(default=None, strict=False)
    deployed: bool = False
    enabled: bool = False
    installed: str | None = Field(default=None, pattern=VERSION, max_length=64)
    rolled_back: bool = False


def reconcile(db: Session, event: Delivery) -> None:
    """Apply the same deduplication to signed callbacks and periodic snapshots."""
    row = contribution.by_operation(db, event.request_id)
    if (
        not row
        or event.revision != row.revision
        or row.result.get("number") != event.number
    ):
        raise HTTPException(409, "Unmatched request.")
    try:
        user = access_request.member(db, row.account_id, row.user_id, lock=True)
    except LookupError as exc:
        raise HTTPException(404, runs.MISSING) from exc
    runs.access(db, user, row.conversation_id, lock=True)
    old = row.result
    if event.sequence <= old.get("sequence", 0):
        return
    change = event.change
    if (
        (row.review["kind"] == "pull" and change != event.number)
        or (row.review["kind"] == "issue" and change == event.number)
        or (old.get("change") and old["change"] != change)
        or (event.state == "merged" and not change)
        or (old.get("merged") and event.state != "merged")
        or (old.get("release") and not event.release)
        or (
            event.release
            and (event.state != "merged" or event.included_change != change)
        )
        or (event.rollout_account and event.rollout_account != row.account_id)
    ):
        raise HTTPException(409, "Unmatched change or release.")
    status: str = event.state
    facts: dict[str, Any] = dict(old, sequence=event.sequence, change=change)
    notices = dict(old.get("notices", {}))
    now = datetime.now(UTC).isoformat()
    if event.state == "merged":
        facts["merged"] = True
        notices.setdefault("merged", now)
    if event.release:
        cloud = row.review["funding"]["mode"] == "cloud"
        effective = (
            event.rollout_account == row.account_id and event.deployed
            if cloud
            else event.installed == event.release
        )
        available = effective and event.enabled and not event.rolled_back
        status = "available" if available else "released"
        facts.update(
            release=event.release,
            installed=None if cloud else event.installed,
            rolled_back=event.rolled_back,
            disabled=effective and not event.enabled,
        )
        # Replace a stale live notice immediately on rollback or flag loss.
        if available or not cloud or old.get("available") or event.rolled_back:
            if old.get("release") != event.release or old.get("available") != available:
                notices["delivery"] = now
        facts["available"] = available
    if notices:
        facts["notices"] = notices
    row.result = facts
    row.status = status
    contribution.save(db, row)
    db.commit()


def link(number: int, kind: str) -> str:
    """Construct only canonical public links from verified numbers."""
    return f"https://github.com/preloop/preloop/{'pull' if kind == 'pull' else 'issues'}/{number}"


def project(row: models.Contribution, user: models.User) -> dict[str, Any]:
    """Expose the exact approved words and verified facts, never job credentials."""
    review = row.review
    result = row.result
    number = result.get("number")
    change = result.get("change")
    return dict(
        id=row.id,
        conversation_id=row.conversation_id,
        status=row.status,
        revision=row.revision,
        expires_at=row.expires_at,
        title=review["title"],
        description=review["description"],
        body=review["body"],
        credit=review["credit"],
        credit_line=runs.credit_line(user) if not row.confirmed_at else None,
        kind=review["kind"],
        private_run=review.get("private_run"),
        repository=review["repository"],
        bot=review["bot"],
        funding=review["funding"],
        started=result.get("started"),
        number=number,
        url=link(number, review["kind"]) if number else None,
        change_url=link(change, "pull")
        if change and review["kind"] == "issue"
        else None,
        fork=result.get("fork"),
        branch=result.get("branch"),
        release=result.get("release"),
        installed=result.get("installed"),
        rolled_back=result.get("rolled_back", False),
        disabled=result.get("disabled", False),
    )


def inbox_entries(
    db: Session, user: models.User, access: InboxAccess, coverage: InboxCoverage | None
) -> list[InboxEntry]:
    """Route milestones through the existing Inbox, only to the current owner."""
    from preloop.models.crud.console_inbox import GROUP_LIMIT, PRIORITY, InboxEntry
    from preloop.models.crud.console_inbox_notices import bounded
    from preloop.services import builtin_conversation as agent

    if (
        not access.view_sessions
        or not agent.instance_enabled()
        or not agent.personal(user)
    ):
        return []
    state = agent.eligibility(db, user)
    if not state["available"]:
        return []
    rows = contribution.notices(db, user, state["flow_id"], GROUP_LIMIT + 1)
    entries = []
    for row in bounded(rows, GROUP_LIMIT, coverage):
        for kind, at in row.result["notices"].items():
            cloud = row.review["funding"]["mode"] == "cloud"
            release = row.result.get("release") if kind == "delivery" else None
            if kind == "merged":
                detail = (
                    "Merged."
                    if row.result.get("release")
                    else "Merged. Waiting for release."
                )
            elif cloud:
                detail = (
                    "Live for your account."
                    if row.status == "available"
                    else "No longer live for your account."
                )
            else:
                detail = f"Released in {release}. " + (
                    "Installed and enabled."
                    if row.status == "available"
                    else "Check your installation."
                )
            key = f"contribution:{row.id}:{kind}"
            entries.append(
                InboxEntry(
                    id=key,
                    kind="assignments",
                    priority=PRIORITY["assignments"],
                    deadline=None,
                    requested=datetime.fromisoformat(at),
                    revision=at,
                    fingerprint=at,
                    eligible=True,
                    title=row.review["title"],
                    detail=detail,
                    evidence=dict(
                        source="contribution",
                        contribution_id=str(row.id),
                        conversation_id=str(row.conversation_id),
                        release=release,
                    ),
                )
            )
    return entries
