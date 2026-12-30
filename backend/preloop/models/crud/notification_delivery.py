"""Atomic admission and lease fencing for personal notifications."""

from collections import defaultdict
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Insert, Update, case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.db.session import end_read_transaction

Row = models.NotificationDelivery
SUMMARY_PREFIX = "inbox-summary:"


def schedule(
    db: Session,
    account_id: UUID,
    user_id: UUID,
    item: str,
    kind: str,
    channel: str,
    due: datetime | None,
    *,
    reason: str | None = None,
    expires: datetime | None = None,
    phase: str = "initial",
    summary_id: UUID | None = None,
) -> UUID | None:
    """Insert once in the caller's transaction, including disabled channels."""
    if phase.startswith("edit:"):
        db.execute(
            update(Row)
            .where(
                Row.account_id == account_id,
                Row.item == item,
                Row.user_id == user_id,
                Row.channel == channel,
                Row.phase != phase,
                Row.state.in_(("pending", "failed")),
                Row.due.is_not(None),
            )
            .values(state="skipped", reason="superseded", due=None)
        )
    return db.scalar(
        insert(Row)
        .values(
            account_id=account_id,
            user_id=user_id,
            item=item,
            kind=kind,
            channel=channel,
            phase=phase,
            summary_id=summary_id,
            reason=reason,
            expires=expires,
            state="skipped" if reason else "pending",
            due=None if reason else due,
        )
        .on_conflict_do_nothing(constraint="uq_notification_destination")
        .returning(Row.id)
    )


def collect(db: Session, account: UUID, user: UUID, kind: str, now: datetime) -> UUID:
    """Join the open batch under the same row lock used to close it."""
    summary = models.NotificationSummary
    due = now + timedelta(seconds=30)
    statement = insert(summary).values(
        account_id=account,
        user_id=user,
        kind=kind,
        batch_id=uuid4(),
        due=due,
        available_at=now,
    )
    return db.execute(
        statement.on_conflict_do_update(
            constraint="uq_notification_summary",
            set_={
                "due": func.coalesce(
                    summary.due, func.greatest(summary.available_at, due)
                )
            },
        ).returning(summary.batch_id)
    ).scalar_one()


def close_summary(db: Session, now: datetime) -> bool:
    """Freeze a single audience before any transport can claim its message.

    Wait for all pages of events published during the window, including rows
    locked by another router. Later arrivals cannot extend the window forever.
    """
    summary, event = models.NotificationSummary, models.NotificationEvent
    outstanding = (
        select(event.id)
        .where(
            event.account_id == summary.account_id,
            event.kind == summary.kind,
            event.due <= summary.due,
        )
        .exists()
    )
    group = db.scalar(
        select(summary)
        .where(summary.due <= now, ~outstanding)
        .order_by(summary.due, summary.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if group is None:
        return False
    # Preserve the latest requested offset when flows have different policies.
    destinations = db.execute(
        select(Row.channel, func.max(Row.due))
        .where(Row.summary_id == group.batch_id)
        .group_by(Row.channel)
    ).all()
    for channel, due in destinations:
        schedule(
            db,
            group.account_id,
            group.user_id,
            f"{SUMMARY_PREFIX}{group.batch_id}",
            group.kind,
            channel,
            max(now, due),
        )
    if destinations:
        # A channel offset can carry this batch across midnight.
        group.available_at = datetime.combine(
            max(now, *(due for _, due in destinations)).date() + timedelta(days=1),
            datetime.min.time(),
        )
    group.due = None
    group.batch_id = uuid4()
    db.commit()
    return True


def _members(attempt: models.NotificationDelivery) -> tuple[ColumnElement[bool], ...]:
    """Scope a transport's receipts to the frozen batch and destination."""
    return (
        Row.summary_id == UUID(attempt.item.split(":", 1)[1]),
        Row.channel == attempt.channel,
        Row.account_id == attempt.account_id,
        Row.user_id == attempt.user_id,
        Row.state != "skipped",
    )


def summary_items(
    db: Session, attempt: models.NotificationDelivery
) -> list[models.NotificationDelivery]:
    """Read only the items covered by this lease, including on retry."""
    return list(
        db.scalars(
            select(Row).where(
                *_members(attempt),
                Row.attempts == attempt.attempts,
                Row.state == "sending",
            )
        )
    )


def skip_members(
    db: Session, attempt: models.NotificationDelivery, ids: list[UUID], reason: str
) -> None:
    """Keep excluded items out of both this outcome and any retry."""
    if ids:
        db.execute(
            update(Row)
            .where(
                *_members(attempt),
                Row.id.in_(ids),
                Row.attempts == attempt.attempts,
                Row.state == "sending",
            )
            .values(state="skipped", reason=reason, due=None)
        )


def _project(db: Session, row: models.NotificationDelivery) -> None:
    """Reflect the leased summary outcome only on its included receipts."""
    if row.item.startswith(SUMMARY_PREFIX):
        db.execute(
            update(Row)
            .where(*_members(row))
            .values(
                attempts=row.attempts, state=row.state, reason=row.reason, due=row.due
            )
        )


def claim(
    db: Session,
    now: datetime,
    *,
    item: str | None = None,
    phase: str | None = None,
    account_id: UUID | None = None,
    channel: str | None = None,
    user_id: UUID | None = None,
    lane: str | None = None,
) -> models.NotificationDelivery | None:
    """Take a due attempt. The attempt number fences stale workers."""
    stmt = select(Row).where(Row.due <= now, Row.summary_id.is_(None))
    if lane == "other":
        stmt = stmt.where(Row.channel.not_in(("email", "mobile_push")))
    elif lane:
        stmt = stmt.where(Row.channel == lane)
    if item is not None:
        stmt = stmt.where(Row.item == item)
    if account_id is not None:
        stmt = stmt.where(Row.account_id == account_id)
    if phase:
        stmt = stmt.where(Row.phase == phase)
    if channel:
        stmt = stmt.where(Row.channel == channel, Row.user_id == user_id)
    row = db.scalar(
        stmt.order_by(Row.due, Row.id).limit(1).with_for_update(skip_locked=True)
    )
    if row is None:
        end_read_transaction(db)
        return None
    ambiguous = row.state == "sending" and ":" in row.channel
    if row.attempts >= 2 or ambiguous:
        row.state, row.reason, row.due = (
            "failed",
            "unconfirmed" if ambiguous else "lease_expired",
            None,
        )
        _project(db, row)
        advance(db, row.account_id, row.item, row.user_id, now, row.phase)
        end_read_transaction(db)
        return None
    row.attempts += 1
    row.due = now + timedelta(seconds=90)
    row.state = "sending"
    row.reason = None
    _project(db, row)
    db.flush()
    db.expunge(row)
    end_read_transaction(db)
    return row


def advance(
    db: Session, account: UUID, item: str, user: UUID, now: datetime, phase: str
) -> None:
    """Release deferred email as soon as another channel fails."""
    db.execute(
        update(Row)
        .where(
            Row.account_id == account,
            Row.item == item,
            Row.user_id == user,
            Row.phase == phase,
            Row.state == "pending",
            Row.due > now,
        )
        .values(due=now)
    )
    if item.startswith(("approval:", "policy_proposal:")):
        work = models.ChatWork
        event = f"{item}:{user}" + (f":{phase}" if phase != "initial" else "")
        if item.startswith("policy_proposal:"):
            event = f"{item}:{phase}:{user}"
        connections = db.scalars(
            select(Row.channel).where(
                Row.account_id == account,
                Row.item == item,
                Row.user_id == user,
                Row.phase == phase,
                Row.state == "pending",
                Row.channel.contains(":"),
            )
        )
        for channel in connections:
            db.execute(
                update(work)
                .where(
                    work.account_id == account,
                    work.connection_id == UUID(channel.split(":")[1]),
                    work.event_id == event,
                    work.status == "pending",
                    work.attempts == 0,
                    work.provider_message_id.is_(None),
                    work.next_attempt_at > now,
                )
                .values(next_attempt_at=now)
            )


def finish(
    db: Session,
    attempt: models.NotificationDelivery,
    state: str,
    reason: str | None,
    now: datetime,
) -> None:
    """Retry a refused channel once, never a successful sibling."""
    due = None
    if state == "failed" and reason != "unconfirmed" and attempt.attempts < 2:
        wait = timedelta(seconds=3)
        if attempt.expires:
            wait = min(wait, (attempt.expires - now) / 3)
        if wait > timedelta(0):
            due = now + wait
    changed = db.scalar(
        update(Row)
        .where(
            Row.id == attempt.id,
            Row.attempts == attempt.attempts,
            Row.state == "sending",
        )
        .values(state=state, reason=reason, due=due)
        .returning(Row)
    )
    if changed:
        _project(db, changed)
    if changed and (state == "failed" or reason in {"disconnected", "off"}):
        advance(
            db, attempt.account_id, attempt.item, attempt.user_id, now, attempt.phase
        )
    end_read_transaction(db)


def receipts(
    db: Session, account: UUID, user: UUID, items: list[str]
) -> dict[str, list[dict[str, str | None]]]:
    """Only show a member their own channels on an already authorized page."""
    results: dict[str, list[dict[str, str | None]]] = defaultdict(list)
    if items:
        rows = db.scalars(
            select(Row)
            .where(Row.account_id == account, Row.user_id == user, Row.item.in_(items))
            .distinct(Row.item, Row.channel)
            .order_by(Row.item, Row.channel, Row.created_at.desc(), Row.id.desc())
        )
        for row in rows:
            results[row.item].append(
                dict(
                    channel=row.channel.split(":")[0],
                    state="retrying"
                    if row.state == "failed" and row.due
                    else row.state,
                    reason="summary"
                    if row.summary_id and not row.reason
                    else row.reason,
                )
            )
    return dict(results)


def chat_outcome(
    db: Session,
    work: models.ChatWork,
    status: str,
    posted: bool,
    error: str | None = None,
) -> None:
    """Pair a provider post with the same transaction as the queue transition."""
    channel = work.payload.get("delivery_channel")
    if not channel or not work.user_id or work.provider_message_id:
        return
    if not posted and status not in {"cancelled", "failed", "uncertain", "retrying"}:
        return
    item = work.payload["delivery_item"]
    state = "sent" if posted else "skipped" if status == "cancelled" else "failed"
    reason = (
        None if posted else "no_longer_needed" if status == "cancelled" else "provider"
    )
    if status == "uncertain":
        reason = "unconfirmed"
    if status == "retrying":
        state = "retrying"
    if status == "cancelled":
        reason = {
            "Personal approval notifications were turned off": "off",
            "Personal notifications muted": "muted",
            "Question replaced": "superseded",
            "Linked identity is no longer available": "disconnected",
        }.get(error or "", reason)
    db.execute(
        update(Row)
        .where(
            Row.account_id == work.account_id,
            Row.item == item,
            Row.user_id == work.user_id,
            Row.channel == channel,
            Row.phase == work.payload["delivery_phase"],
        )
        .values(state=state, reason=reason, due=None, attempts=work.attempts)
    )
    if state in {"failed", "retrying"} or reason in {"off", "disconnected"}:
        advance(
            db,
            work.account_id,
            item,
            work.user_id,
            datetime.utcnow(),
            work.payload["delivery_phase"],
        )


def unreachable(db: Session, account: UUID, items: list[str]) -> set[str]:
    """Find only fully settled failures among items on an authorized page."""
    if not items:
        return set()
    newest = (
        select(Row.item, Row.phase)
        .where(Row.account_id == account, Row.item.in_(items))
        .distinct(Row.item)
        .order_by(Row.item, Row.created_at.desc(), Row.id.desc())
        .subquery()
    )
    live = (
        select(Row.id)
        .where(
            Row.account_id == account,
            Row.item == newest.c.item,
            Row.phase == newest.c.phase,
            (Row.state.notin_(("skipped", "failed")) | Row.due.is_not(None)),
        )
        .limit(1)
        .exists()
    )
    return set(db.scalars(select(newest.c.item).where(~live)))


def publish(
    db: Session,
    account: UUID,
    item: str,
    kind: str,
    *,
    phase: str = "initial",
    recipient: UUID | None = None,
    due: datetime | None = None,
) -> None:
    """Publish a new item in its creation transaction. Never scan historic rows."""
    db.execute(
        insert(models.NotificationEvent)
        .values(
            account_id=account,
            item=item,
            kind=kind,
            phase=phase,
            recipient=recipient,
            due=due or datetime.utcnow(),
        )
        .on_conflict_do_nothing(constraint="uq_notification_event")
    )


def next_event(db: Session) -> models.NotificationEvent | None:
    """Reserve one item until its delivery plans have committed."""
    event = models.NotificationEvent
    return db.scalar(
        select(event)
        .where(event.due <= datetime.utcnow())
        .order_by(event.due, event.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def destination_member(db: Session, account: UUID, uid: UUID) -> models.User | None:
    """Refresh the principal immediately before attempting personal delivery."""
    from preloop.api.auth.email_verification import verification_required

    user = db.scalar(
        select(models.User)
        .join(models.Account, models.User.account_id == models.Account.id)
        .join(models.Person, models.User.person_id == models.Person.id)
        .where(
            models.User.id == uid,
            models.User.account_id == account,
            models.User.is_active.is_(True),
            models.Account.is_active.is_(True),
            models.Person.identity_status == "active",
        )
        .execution_options(populate_existing=True)
    )
    return user if user and not verification_required(user, db) else None


def members(db: Session, event: models.NotificationEvent) -> list[models.User]:
    """Visit each active account member once, in bounded pages."""
    user = models.User
    query = select(user).where(
        user.account_id == event.account_id, user.is_active.is_(True)
    )
    if event.recipient:
        query = query.where(user.id == event.recipient)
    if event.cursor:
        query = query.where(user.id > event.cursor)
    return list(db.scalars(query.order_by(user.id).limit(16)))


def routed(
    db: Session, event: models.NotificationEvent, page: list[models.User]
) -> None:
    """Advance the cursor in the same commit as the schedules."""
    if len(page) < 16:
        if not event.recipient and not db.scalar(
            select(Row.id)
            .where(
                Row.account_id == event.account_id,
                Row.item == event.item,
                Row.phase == event.phase,
            )
            .limit(1)
        ):
            no_audience(db, event.account_id, event.item, event.kind, event.phase)
        if event.kind == "pricing":
            # The same alias may be reported by thousands of calls per minute.
            # Retain the unique admission key once the audience is exhausted.
            event.due = datetime.max
        else:
            db.delete(event)
    else:
        event.cursor = page[-1].id
    db.commit()


def begin_notice(
    db: Session,
    account: UUID,
    item: str,
    user: UUID,
    kind: str,
    channel: str,
    phase: str,
) -> UUID | None:
    """Reserve one subscribed destination inside the producer's transaction."""
    return db.scalar(
        insert(Row)
        .values(
            account_id=account,
            item=item,
            user_id=user,
            kind=kind,
            channel=channel,
            phase=phase,
            state="sending",
            attempts=1,
        )
        .on_conflict_do_nothing(constraint="uq_notification_destination")
        .returning(Row.id)
    )


def settle_notice(
    db: Session, identifier: UUID, state: str, reason: str | None, attempts: int
) -> None:
    """Store only a normalized result for an immediate notice."""
    db.execute(
        update(Row)
        .where(Row.id == identifier)
        .values(state=state, reason=reason, attempts=attempts)
    )


def observe(
    db: Session,
    account: UUID,
    item: str,
    user: UUID,
    kind: str,
    channel: str,
    phase: str,
    outcome: str,
    attempts: int = 1,
) -> None:
    """Project a producer with an existing durable claim into personal receipts."""
    state = outcome if outcome in {"sent", "pending", "failed"} else "skipped"
    reason = (
        "provider" if state == "failed" else outcome if state == "skipped" else None
    )
    db.execute(
        insert(Row)
        .values(
            account_id=account,
            item=item,
            user_id=user,
            kind=kind,
            channel=channel,
            phase=phase,
            state=state,
            attempts=attempts,
            reason=reason,
        )
        .on_conflict_do_update(
            constraint="uq_notification_destination",
            set_=dict(state=state, reason=reason, attempts=attempts),
            where=Row.state != "sent",
        )
    )


def price_observed(db: Session, usage: models.ApiUsage) -> None:
    """Coalesce new pricing observations at the unique Inbox key."""
    if usage.account_id is None:
        return
    if usage.estimated_cost is None:
        item = "price:" + (usage.model_alias or "unknown")
    else:
        alias = usage.model_alias or usage.provider_name
        if usage.status_code == 499 or not alias:
            return
        from .console_inbox_usage import zero_price_item_id

        item = zero_price_item_id(alias)
    publish(db, usage.account_id, item, "pricing")


def no_audience(db: Session, account: UUID, item: str, kind: str, phase: str) -> None:
    """Expose empty routing only to an owner who can already open this item."""
    owner = db.scalar(
        select(models.Account.primary_user_id).where(models.Account.id == account)
    )
    if owner:
        schedule(
            db,
            account,
            owner,
            item,
            kind,
            "audience",
            None,
            phase=phase,
            reason="no_recipients",
        )


def defer(db: Session, identifier: UUID) -> None:
    """A broken source must not occupy the front of the queue."""
    event = models.NotificationEvent
    now = datetime.utcnow()
    db.execute(
        update(event)
        .where(event.id == identifier, event.due <= now)
        .values(due=now + timedelta(minutes=1))
    )
    db.commit()


def wake(db: Session, account: UUID, request_ids: list[UUID]) -> None:
    """Cancel deferred attempts atomically when a request closes."""
    request = models.ApprovalRequest
    ids = select(request.id).where(
        request.account_id == account,
        request.id.in_(request_ids),
        request.status != "pending",
    )
    items = [f"approval:{uid}" for uid in db.scalars(ids)]
    if items:
        db.execute(
            update(Row)
            .where(
                Row.account_id == account,
                Row.item.in_(items),
                Row.state.in_(("pending", "failed", "retrying")),
                Row.due.is_not(None),
            )
            .values(state="skipped", reason="closed", due=None)
        )


def desktop(
    db: Session, request: models.ApprovalRequest, user: UUID, kind: str, action: str
) -> bool:
    """Let one tab claim a desktop prompt, then acknowledge its display."""
    item = f"approval:{request.id}"
    phase = (
        f"edit:{request.arguments_version}" if request.arguments_version else "initial"
    )
    stmt: Insert | Update
    if action == "claim":
        # A tab can vanish without a callback. Keep an unconfirmed attempt
        # distinct from both a provider success and a scheduled server job.
        values = dict(state="skipped", reason="unconfirmed", attempts=1)
        stmt = (
            insert(Row)
            .values(
                account_id=request.account_id,
                item=item,
                user_id=user,
                phase=phase,
                kind=kind,
                channel="desktop",
                **values,
            )
            .on_conflict_do_update(
                constraint="uq_notification_destination",
                set_=values,
                where=Row.reason == "disconnected",
            )
        )
    else:
        stmt = (
            update(Row)
            .where(
                Row.account_id == request.account_id,
                Row.item == item,
                Row.user_id == user,
                Row.phase == phase,
                Row.channel == "desktop",
                Row.reason == "unconfirmed",
            )
            .values(state=action, reason=None if action == "sent" else "provider")
        )
    changed = db.scalar(stmt.returning(Row.id))
    db.commit()
    return changed is not None


def failure_item(db: Session, account: UUID, flow: UUID, run: str) -> str:
    """Use the same cause as the Inbox for a failure streak's newest run."""
    from .flow_execution import failure_cause_expression, scheduled_run_expression

    try:
        execution = UUID(str(run))
    except ValueError:
        return f"failure:{flow}:failed"
    model = models.FlowExecution
    cause = db.execute(
        select(
            failure_cause_expression(),
            scheduled_run_expression(),
            models.Flow.agent_config["report_kind"].as_string(),
        )
        .join_from(model, models.Flow, models.Flow.id == model.flow_id)
        .where(
            model.id == execution,
            model.flow_id == flow,
            models.Flow.account_id == account,
        )
        .limit(1)
    ).first()
    category = "failed"
    if cause:
        category = (
            "scheduled_report"
            if cause[1] and cause[2] == "delivery_report"
            else cause[0]
        )
    return f"failure:{flow}:{category}"


def release_after_refusal(
    db: Session, account: UUID, item: str, user: UUID, phase: str, now: datetime
) -> None:
    """Catch a DM refusal that committed before its sibling timers were visible."""
    if db.scalar(
        select(Row.id)
        .where(
            Row.account_id == account,
            Row.item == item,
            Row.user_id == user,
            Row.phase == phase,
            Row.channel.contains(":"),
            Row.state.in_(("failed", "retrying")),
        )
        .limit(1)
    ):
        advance(db, account, item, user, now, phase)


def live_decision(db: Session, request: models.ApprovalRequest, user: UUID) -> bool:
    """Refresh only decision fields, keeping the caller's routing relationships."""
    row = models.ApprovalRequest
    state = db.execute(
        select(
            row.status,
            row.responses,
            case(
                (
                    func.jsonb_typeof(row.argument_edits) == "array",
                    func.jsonb_array_length(row.argument_edits),
                ),
                else_=0,
            ).label("version"),
        ).where(row.account_id == request.account_id, row.id == request.id)
    ).one_or_none()
    return bool(
        state
        and state.status == "pending"
        and (state.version or 0) == request.arguments_version
        and not any(str(v.get("user_id")) == str(user) for v in state.responses or ())
    )
