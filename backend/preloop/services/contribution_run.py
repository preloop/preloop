"""Private review, funding and idempotent public contribution dispatch."""

import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    access_request,
    contribution,
    contribution_quota as quota,
    flow_conversation,
    governance_review,
)
from preloop.services import builtin_conversation as agent
from preloop.services import contribution_publisher as public
from preloop.services.agent_holds import digest

REVIEW = "Review the change again."
PRIVATE = "Remove the highlighted private text."
MISSING = "This draft belongs to another person or an account you left."


@dataclass(frozen=True)
class Resources:
    """Trusted local configuration, never supplied by a client or a model."""

    publisher: public.Publisher | None = None
    runner: public.Runner | None = None
    cloud_cap: int | None = None
    local_runner: str | None = None
    estimate: str | None = None
    budget_allowed: bool = False
    fork_checks_verified: bool = False


class Funding(Protocol):
    """Read local policy only. The selected runner must enforce its own budget."""

    def __call__(self, user: models.User, model_id: UUID) -> Resources: ...


def unavailable(user: models.User, model_id: UUID) -> Resources:
    """No installation implicitly enables publication, funding or a worker."""
    return Resources()


def access(
    db: Session, user: models.User, conversation_id: UUID, *, lock: bool = False
) -> dict[str, Any]:
    """Re-check frame, rollout, model, emergency stop, rights and ownership."""
    try:
        user = access_request.member(db, user.account_id, user.id, lock=lock)
    except LookupError as exc:
        raise HTTPException(404, MISSING) from exc
    state = agent.eligibility(db, user, lock=lock)
    if not state["available"]:
        raise HTTPException(403, "The Preloop agent is unavailable.")
    thread = flow_conversation.get(db, conversation_id, user.account_id, lock=lock)
    if (
        not thread
        or thread.owner_user_id != user.id
        or thread.flow_id != state["flow_id"]
    ):
        raise HTTPException(404, MISSING)
    return state


def private_words(user: models.User, state: dict[str, Any]) -> tuple[str, ...]:
    """Compare locally without placing identities in runner input."""
    return (
        user.full_name or "",
        user.username,
        user.email,
        state["account"] or "",
        str(user.id),
        str(user.account_id),
    )


def credit_line(user: models.User) -> str | None:
    """Never infer attribution from an address, login or account."""
    name = user.full_name or ""
    if not re.fullmatch(r"[^\W\d_]+(?:[ '’-][^\W\d_]+){0,5}", name) or len(name) > 80:
        return None
    return "Credit to " + name


def funding(
    db: Session,
    user: models.User,
    state: dict[str, Any],
    resources: Resources,
    kind: public.Kind,
    now: datetime,
) -> dict[str, Any]:
    """Quote current hosting and eligibility without reserving or calling upstream."""
    mode = governance_review.deployment_mode()
    reason = None
    quote: dict[str, Any] = {"mode": mode}
    if kind == "pull":
        if mode == "cloud":
            quote.update(
                quota.balance(
                    db, user.account_id, now.date().replace(day=1), resources.cloud_cap
                )
            )
            if not quote["remaining"]:
                reason = "cap" if quote["cap"] is not None else "unknown_cap"
        else:
            quote.update(
                model=state["model"],
                runner=resources.local_runner,
                estimate=resources.estimate if state["can_cost"] else None,
            )
            if not resources.local_runner:
                reason = "runner"
            elif not resources.budget_allowed:
                reason = "budget"
        if not reason and (not resources.runner or not resources.fork_checks_verified):
            reason = "runner"
    if not reason and not resources.publisher:
        reason = "publisher"
    return dict(**quote, blocked=reason)


def signature(row: models.Contribution) -> str:
    """Bind the final UTF-8 bytes, quote, operation key, identity and expiry."""
    return digest(
        [
            "contribution.v1",
            str(row.id),
            str(row.account_id),
            str(row.user_id),
            str(row.conversation_id),
            row.expires_at.astimezone(UTC).isoformat(),
            row.review,
        ]
    )


def validate(text: dict[str, Any], user: models.User, state: dict[str, Any]) -> None:
    """Rescan before admission and dispatch. A changed credit requires review."""
    if "repository" in text and (
        text["repository"] != public.REPOSITORY
        or text["bot"] != public.BOT
        or text["fork"] != (public.FORK if text["kind"] == "pull" else None)
    ):
        raise HTTPException(409, REVIEW)
    private = private_words(user, state)
    if (
        "\n" in text["title"]
        or not public.safe_text(text["title"], private)
        or not public.safe_text(text["description"], private)
        or any(
            re.search(r"(?im)^\s*credit\s+to\b", text[field])
            for field in ("title", "description")
        )
    ):
        raise HTTPException(422, PRIVATE)
    credit = text["credit"]
    if credit and credit != credit_line(user):
        raise HTTPException(409, REVIEW)
    if text["body"] != text["description"] + ("\n\n" + credit if credit else ""):
        raise HTTPException(409, REVIEW)


def preview(
    db: Session,
    user: models.User,
    row: models.Contribution,
    state: dict[str, Any],
    resources: Resources,
    title: str,
    description: str,
    credit: bool,
    kind: public.Kind,
) -> None:
    """Replace a private draft. Each edit invalidates every earlier review."""
    now = datetime.now(UTC)
    private_run = row.review.get("private_run")
    if private_run and kind != "issue":
        raise HTTPException(409, "Private code requires a separate public issue.")
    line = credit_line(user) if credit else None
    if credit and not line:
        raise HTTPException(422, "A public credit name is unavailable.")
    description = description.replace("\r\n", "\n").replace("\r", "\n")
    text = dict(
        title=title,
        description=description,
        credit=line,
        body=description + ("\n\n" + line if line else ""),
    )
    validate(text, user, state)
    row.expires_at = now + timedelta(minutes=15)
    row.review = dict(
        **text,
        private_run=private_run,
        repository=public.REPOSITORY,
        bot=public.BOT,
        fork=public.FORK if kind == "pull" else None,
        kind=kind,
        key=uuid4().hex,
        scope=state["revision"],
        funding=funding(db, user, state, resources, kind, now),
    )
    row.revision = signature(row)
    contribution.save(db, row)


def confirm(
    db: Session,
    user: models.User,
    row: models.Contribution,
    revision: str,
    state: dict[str, Any],
    resources: Resources,
) -> bool:
    """Consume one signed review and commit a durable operation before dispatch."""
    if not hmac.compare_digest(row.revision, revision) or not hmac.compare_digest(
        row.revision, signature(row)
    ):
        raise HTTPException(409, REVIEW)
    if row.confirmed_at:
        return False
    now = datetime.now(UTC)
    data = row.review
    quote = funding(db, user, state, resources, data["kind"], now)
    if (
        row.status != "draft"
        or row.expires_at <= now
        or quote["blocked"]
        or quote != data["funding"]
        or state["revision"] != data["scope"]
    ):
        raise HTTPException(409, REVIEW)
    validate(data, user, state)
    row.status = "confirmed"
    if data["kind"] == "pull" and quote["mode"] == "cloud":
        if not quota.reserve(
            db, user.account_id, now.date().replace(day=1), quote["cap"]
        ):
            raise HTTPException(409, REVIEW)
        row.status = "reserved"
    row.confirmed_at = now
    contribution.save(db, row)
    db.commit()
    return True


def _finish(db: Session, row: models.Contribution, status: str, **facts: Any) -> None:
    """Commit a checkpoint before crossing either external boundary."""
    row.status = status
    row.result = {**row.result, **facts}
    contribution.save(db, row)
    db.commit()


def _authorize(
    db: Session, row: models.Contribution, policy: Funding
) -> tuple[Resources, tuple[str, ...]]:
    """Stop a queued operation if permission or reviewed resources changed."""
    try:
        user = access_request.member(db, row.account_id, row.user_id, lock=True)
    except LookupError as exc:
        raise HTTPException(403, MISSING) from exc
    state = access(db, user, row.conversation_id, lock=True)
    data = row.review
    resources = policy(user, state["model_id"])
    if row.revision != signature(row) or data["scope"] != state["revision"]:
        raise HTTPException(409, REVIEW)
    validate(data, user, state)
    quote = funding(db, user, state, resources, data["kind"], datetime.now(UTC))
    for field in ("mode", "model", "runner", "estimate", "cap"):
        if quote.get(field) != data["funding"].get(field):
            raise HTTPException(409, REVIEW)
    # A reservation counts against its own balance. It already owns that slot.
    if not resources.publisher or (
        data["kind"] == "pull"
        and (
            not resources.runner
            or not resources.fork_checks_verified
            or quote["blocked"] not in (None, "cap")
        )
    ):
        raise HTTPException(409, REVIEW)
    return resources, private_words(user, state)


def advance(db: Session, request_id: UUID, policy: Funding) -> None:
    """Dispatch once. Reconcile ambiguous outcomes by key, never by resending.

    An operation checkpoint survives a lost response. No database lock is held
    during transport. A second worker may look up the same operation but must
    acquire its lock again before progressing to publication.
    """
    row = contribution.by_operation(db, request_id)
    if not row or row.status not in {
        "confirmed",
        "reserved",
        "running",
        "publication_pending",
    }:
        return
    data = row.review
    request = public.PublicRequest(
        data["key"], data["kind"], data["title"], data["body"]
    )
    try:
        resources, _ = _authorize(db, row, policy)
    except HTTPException:
        if not row.result.get("dispatched"):
            quota.settle(db, row, started=False)
            _finish(db, row, "failed")
        return
    files: tuple[tuple[str, str], ...] = ()
    try:
        if request.kind == "pull" and row.status != "publication_pending":
            runner = resources.runner
            assert runner is not None
            first = not row.result.get("dispatched")
            _finish(db, row, row.status, dispatched=True)
            run = runner.start(request) if first else runner.lookup(request.key)
            if not run or run.key != request.key:
                return
            row = contribution.by_operation(db, request_id)
            if not row or row.status not in {"confirmed", "reserved", "running"}:
                return
            if run.state == "refused" and row.status == "running":
                return
            started = run.state != "refused"
            if run.state in {"refused", "failed", "private_code", "running"}:
                quota.settle(db, row, started=started)
                status = (
                    run.state if run.state in {"private_code", "running"} else "failed"
                )
                _finish(db, row, status, started=started)
                return
            try:
                resources, private = _authorize(db, row, policy)
            except HTTPException:
                quota.settle(db, row, started=True)
                _finish(db, row, "failed", started=True)
                return
            quota.settle(db, row, started=True)
            if not public.checked(run, private):
                _finish(db, row, "failed", started=True)
                return
            files = run.files
        publisher = resources.publisher
        assert publisher is not None
        pending = row.status == "publication_pending"
        _finish(
            db,
            row,
            "publication_pending",
            dispatched=True,
            started=request.kind == "pull",
        )
        receipt = (
            publisher.lookup(request.key) if pending else publisher.open(request, files)
        )
    except (TimeoutError, ConnectionError):
        return
    if not receipt or not public.verified(request, receipt):
        return
    row = contribution.by_operation(db, request_id)
    if row and row.status == "publication_pending":
        _finish(
            db,
            row,
            "opened",
            number=receipt.number,
            fork=receipt.fork,
            branch=receipt.branch,
        )
