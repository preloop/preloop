"""Reads and notices about the allowance for built-in models.

The ledger in :mod:`preloop.models.crud.hosted_spend` decides what an account
has used. Nothing here changes it. Warnings are decided from its month rows,
never from usage records. Usage records only say what the money was spent on,
one account and one period at a time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Sequence
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.models.crud.hosted_spend import ZERO, money, month_start

#: The console page that shows an allowance, for links in messages.
CONSOLE_PATH = "/console/spend/allowance"
#: The lines an account is warned at, in percent of its allowance.
THRESHOLDS = (50, 75, 90, 100)
#: A claimed notice whose sender died is taken again after this long.
CLAIM_LEASE = timedelta(minutes=10)
MAX_ATTEMPTS = 6


@dataclass(frozen=True)
class SettledSpend:
    """What the ledger settled for one account that was active in a month."""

    account_id: UUID
    month_spent: Decimal
    lifetime_spent: Decimal | None
    metering_since: datetime | None


@dataclass(frozen=True)
class PeriodSpend:
    """The settled total of one month and what it consists of."""

    allowance_spent: Decimal
    credit_spent: Decimal
    # First metered call of the month, or None when nothing was metered.
    first_metered_at: datetime | None

    @property
    def total(self) -> Decimal:
        """Provider cost of every settled call, however it was paid."""
        return self.allowance_spent + self.credit_spent


def naive_utc(moment: datetime) -> datetime:
    """Convert to the naive UTC form usage and ledger timestamps have."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def next_month(period: date) -> date:
    """Return the first day of the month after ``period``."""
    return (period.replace(day=28) + timedelta(days=4)).replace(day=1)


def previous_month(period: date) -> date:
    """Return the first day of the month before ``period``."""
    return (period - timedelta(days=1)).replace(day=1)


def settled_page(
    db: Session,
    *,
    period: date,
    changed_since: datetime | None = None,
    after: UUID | None = None,
    limit: int = 500,
) -> list[SettledSpend]:
    """Read accounts with settled spend in a month, one page at a time.

    Args:
        db: Session.
        period: First day of the month.
        changed_since: Only rows written since, through
            ``ix_hosted_spend_month_changed``.
        after: Account id that ended the previous page.
        limit: Page size.

    Returns:
        The page, ordered by account id.
    """
    month, wallet = models.HostedSpendMonth, models.HostedSpendAccount
    query = (
        select(
            month.account_id,
            month.spent,
            wallet.lifetime_spent,
            wallet.coverage_start,
        )
        .join(wallet, wallet.account_id == month.account_id)
        .where(month.period == period, month.spent > ZERO)
        .order_by(month.account_id)
        .limit(limit)
    )
    if changed_since is not None:
        query = query.where(month.updated_at >= naive_utc(changed_since))
    if after is not None:
        query = query.where(month.account_id > after)
    return [SettledSpend(*row) for row in db.execute(query)]


def highest_crossed(spent: Decimal, limit: Decimal) -> int | None:
    """Return the highest line that settled spend has reached, exactly.

    Args:
        spent: Settled spend.
        limit: The allowance.

    Returns:
        One of :data:`THRESHOLDS`, or None below the first line and for an
        allowance of zero, which has no lines.
    """
    if limit <= ZERO:
        return None
    reached = [line for line in THRESHOLDS if spent * 100 >= limit * line]
    return reached[-1] if reached else None


def record_crossing(
    db: Session,
    *,
    account_id: UUID,
    basis: str,
    period: date,
    spent: Decimal,
    limit: Decimal,
    now: datetime,
) -> models.HostedAllowanceNotice | None:
    """Write one notice for the highest new line, without committing.

    A line counts as announced when this or a larger allowance reached it or a
    higher line in the same period. An allowance that was raised since has its
    own lines, because "used up" said about the old amount warns nobody about
    the new one.

    Args:
        db: Session.
        account_id: Billing account.
        basis: ``monthly`` or ``one_time``.
        period: Start of the period.
        spent: Settled spend.
        limit: The allowance in force.
        now: Current time, when the first delivery is due.

    Returns:
        The new notice, or None when there is nothing new to say.
    """
    line = highest_crossed(spent, limit)
    if line is None:
        return None
    notice = models.HostedAllowanceNotice
    limit = money(limit)
    told = set(
        db.scalars(
            select(notice.threshold).where(
                notice.account_id == account_id,
                notice.basis == basis,
                notice.period == period,
                notice.limit_usd >= limit,
            )
        )
    )
    if any(seen >= line for seen in told):
        return None
    seen_up_to = max(told, default=0)
    skipped = [low for low in THRESHOLDS if seen_up_to < low < line]
    identifier = db.scalar(
        insert(notice)
        .values(
            account_id=account_id,
            basis=basis,
            period=period,
            threshold=line,
            also_crossed=skipped,
            limit_usd=limit,
            spent_usd=money(spent),
            delivered={},
            next_attempt=now,
        )
        .on_conflict_do_nothing(constraint="uq_hosted_allowance_notice")
        .returning(notice.id)
    )
    return None if identifier is None else db.get(notice, identifier)


def record_introduction(
    db: Session,
    *,
    account_id: UUID,
    period: date,
    spent: Decimal,
    limit: Decimal,
) -> models.HostedAllowanceNotice | None:
    """Claim the one notice an account gets before the allowance applies.

    Args:
        db: Session; the caller commits before it sends.
        account_id: Billing account.
        period: The full month whose numbers the notice states.
        spent: Spend in that month, from usage records.
        limit: The allowance it is compared with.

    Returns:
        The claimed notice, or None when this account already has one.
    """
    notice = models.HostedAllowanceNotice
    # The account lock makes "one ever" hold across months and amounts.
    db.execute(
        select(models.Account.id)
        .where(models.Account.id == account_id)
        .with_for_update()
    )
    if introduction(db, account_id=account_id) is not None:
        return None
    row = notice(
        account_id=account_id,
        basis="introduction",
        period=period,
        threshold=0,
        also_crossed=[],
        limit_usd=money(limit),
        spent_usd=money(spent),
        delivered={},
        attempts=1,
    )
    db.add(row)
    db.flush()
    return row


def introduction(
    db: Session, *, account_id: UUID
) -> models.HostedAllowanceNotice | None:
    """Return the introduction this account was sent, if any."""
    notice = models.HostedAllowanceNotice
    return db.scalar(
        select(notice)
        .where(notice.account_id == account_id, notice.basis == "introduction")
        .limit(1)
    )


def list_notices(
    db: Session, *, account_id: UUID, limit: int = 50
) -> list[models.HostedAllowanceNotice]:
    """Return an account's newest notices, for operators."""
    notice = models.HostedAllowanceNotice
    return list(
        db.scalars(
            select(notice)
            .where(notice.account_id == account_id)
            .order_by(notice.created_at.desc(), notice.threshold.desc())
            .limit(limit)
        )
    )


def current_notice(
    db: Session, *, account_id: UUID, basis: str, period: date, limit_usd: Decimal
) -> models.HostedAllowanceNotice | None:
    """Return the highest line announced for the allowance in force."""
    notice = models.HostedAllowanceNotice
    return db.scalar(
        select(notice)
        .where(
            notice.account_id == account_id,
            notice.basis == basis,
            notice.period == period,
            notice.limit_usd >= money(limit_usd),
        )
        .order_by(notice.threshold.desc())
        .limit(1)
    )


def claim_due(db: Session, *, now: datetime) -> models.HostedAllowanceNotice | None:
    """Take one notice that is due, and commit the claim.

    Another worker skips a claimed row. If this one dies, the row is due again
    after :data:`CLAIM_LEASE`.

    Args:
        db: Session with no open work.
        now: Current time.

    Returns:
        The claimed notice, or None when none is due.
    """
    notice = models.HostedAllowanceNotice
    row = db.scalar(
        select(notice)
        .where(notice.next_attempt <= now)
        .order_by(notice.next_attempt, notice.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        db.rollback()
        return None
    row.attempts += 1
    row.next_attempt = now + CLAIM_LEASE
    db.commit()
    return row


def finish(
    db: Session,
    row: models.HostedAllowanceNotice,
    *,
    delivered: dict[str, str],
    now: datetime,
) -> None:
    """Record who was reached, and commit. Failures are tried again.

    Args:
        db: Session.
        row: The claimed notice.
        delivered: Outcome per user id.
        now: Current time.
    """
    row.delivered = dict(delivered)
    failed = "failed" in delivered.values()
    if "sent" in delivered.values() and row.sent_at is None:
        row.sent_at = now
    row.next_attempt = (
        now + timedelta(minutes=5 * 2**row.attempts)
        if failed and row.attempts < MAX_ATTEMPTS and row.basis != "introduction"
        else None
    )
    db.commit()


def period_spend(db: Session, *, account_id: UUID, period: date) -> PeriodSpend:
    """Return what the ledger settled in a month, allowance and credit.

    Credit is read at provider cost from the credit ledger, through
    ``ix_hosted_credit_ledger_history``.

    Args:
        db: Session.
        account_id: Billing account.
        period: First day of the month.

    Returns:
        The settled amounts; zero when nothing was metered.
    """
    month, entry = models.HostedSpendMonth, models.HostedCreditLedger
    row = db.execute(
        select(month.spent, month.created_at).where(
            month.account_id == account_id, month.period == period
        )
    ).one_or_none()
    credit = db.scalar(
        select(func.sum(entry.provider_cost)).where(
            entry.account_id == account_id,
            entry.created_at >= _month_begin(period),
            entry.created_at < _month_begin(next_month(period)),
            entry.kind == "consumption",
        )
    )
    return PeriodSpend(
        allowance_spent=row.spent if row else ZERO,
        credit_spent=credit or ZERO,
        first_metered_at=row.created_at.replace(tzinfo=UTC) if row else None,
    )


def _month_begin(period: date) -> datetime:
    return datetime(period.year, period.month, period.day)


def built_in_model_ids(db: Session, *, account_id: UUID) -> list[UUID]:
    """Return every built-in model this account's records can point at.

    Retired models are included, because past spend still names them.
    """
    from preloop.services.model_gateway_budget import is_built_in_hosted_model

    model = models.AIModel
    rows = db.scalars(
        select(model).where(
            or_(
                model.account_id.is_(None),
                and_(
                    model.account_id == account_id,
                    model.meta_data["hosted"].as_string() == "true",
                ),
            )
        )
    )
    return [row.id for row in rows if is_built_in_hosted_model(row)]


def _charged(
    account_ids: Sequence[UUID],
    model_ids: Sequence[UUID],
    start: datetime,
    end: datetime,
) -> Any:
    """Match usage paid by the allowance, by ``ix_api_usage_account_model_ts``."""
    usage = models.ApiUsage
    return and_(
        usage.account_id.in_(account_ids),
        usage.action_type == "model_gateway",
        usage.ai_model_id.in_(model_ids),
        usage.timestamp >= naive_utc(start),
        usage.timestamp < naive_utc(end),
        usage.estimated_cost > 0,
        # An owner's subscription can serve a built-in model name.
        usage.cost_source.is_distinct_from("subscription"),
    )


def usage_total(
    db: Session,
    *,
    account_ids: Sequence[UUID],
    model_ids: Sequence[UUID],
    start: datetime,
    end: datetime,
) -> Decimal:
    """Sum built-in model cost in usage records of one billing tree.

    Args:
        db: Session.
        account_ids: The billing account and its subaccounts.
        model_ids: Built-in models.
        start: Inclusive start.
        end: Exclusive end.

    Returns:
        The recorded cost in USD.
    """
    if not model_ids or end <= start:
        return ZERO
    total = db.scalar(
        select(func.sum(models.ApiUsage.estimated_cost)).where(
            _charged(account_ids, model_ids, start, end)
        )
    )
    return money(total or 0)


def usage_groups(
    db: Session,
    *,
    account_ids: Sequence[UUID],
    model_ids: Sequence[UUID],
    start: datetime,
    end: datetime,
) -> list[Any]:
    """Group built-in model cost once by every dimension the view shows.

    Args:
        db: Session.
        account_ids: The billing account and its subaccounts.
        model_ids: Built-in models.
        start: Inclusive start.
        end: Exclusive end.

    Returns:
        Rows with ``day``, ``ai_model_id``, ``flow_id``, ``principal_type``,
        ``principal_name``, ``user_id``, ``cost`` and ``calls``.
    """
    if not model_ids or end <= start:
        return []
    usage, key = models.ApiUsage, models.ApiKey
    day = func.date(usage.timestamp).label("day")
    # Every run of a flow has its own principal; the flow already names it.
    direct = usage.flow_id.is_(None)
    kind = case((direct, usage.runtime_principal_type)).label("principal_type")
    name = case((direct, usage.runtime_principal_name)).label("principal_name")
    person = func.coalesce(usage.user_id, key.user_id).label("user_id")
    columns = (day, usage.ai_model_id, usage.flow_id, kind, name, person)
    return list(
        db.execute(
            select(
                *columns,
                func.sum(usage.estimated_cost).label("cost"),
                func.count().label("calls"),
            )
            .outerjoin(key, key.id == usage.api_key_id)
            .where(_charged(account_ids, model_ids, start, end))
            .group_by(*columns)
        )
    )


def flow_names(db: Session, *, flow_ids: Sequence[UUID]) -> dict[UUID, Any]:
    """Return name, built-in flag and preset name of the given flows."""
    if not flow_ids:
        return {}
    flow = models.Flow
    preset = select(flow.id, flow.name).subquery()
    rows = db.execute(
        select(
            flow.id,
            flow.name,
            flow.builtin_agent,
            preset.c.name.label("preset_name"),
        )
        .outerjoin(preset, preset.c.id == flow.source_preset_id)
        .where(flow.id.in_(flow_ids))
    )
    return {row.id: row for row in rows}


def people(db: Session, *, user_ids: Sequence[UUID]) -> dict[UUID, str]:
    """Return display names of the given users."""
    if not user_ids:
        return {}
    user = models.User
    rows = db.execute(
        select(user.id, member_label(user).label("display_name")).where(
            user.id.in_(user_ids)
        )
    )
    return {row.id: row.display_name for row in rows}


def flows_on_built_in_models(
    db: Session,
    *,
    account_id: UUID,
    model_ids: Sequence[UUID],
    default_is_built_in: bool,
    limit: int = 100,
) -> list[Any]:
    """List enabled flows that would stop when the allowance is used.

    Args:
        db: Session.
        account_id: Account that owns the flows.
        model_ids: Built-in models.
        default_is_built_in: Whether flows without a model of their own run on
            a built-in model.
        limit: Most flows listed.

    Returns:
        Rows with ``id``, ``name`` and ``ai_model_id``.
    """
    flow = models.Flow
    uses = [flow.ai_model_id.in_(model_ids)]
    if default_is_built_in:
        uses.append(flow.ai_model_id.is_(None))
    return list(
        db.execute(
            select(flow.id, flow.name, flow.ai_model_id)
            .where(
                flow.account_id == account_id,
                flow.is_enabled.is_(True),
                flow.is_preset.is_(False),
                flow.builtin_agent.is_(False),
                flow.retired_at.is_(None),
                or_(*uses),
            )
            .order_by(flow.name, flow.id)
            .limit(limit)
        )
    )


__all__ = [
    "CONSOLE_PATH",
    "THRESHOLDS",
    "PeriodSpend",
    "SettledSpend",
    "built_in_model_ids",
    "claim_due",
    "current_notice",
    "finish",
    "flow_names",
    "flows_on_built_in_models",
    "highest_crossed",
    "introduction",
    "list_notices",
    "month_start",
    "naive_utc",
    "next_month",
    "people",
    "period_spend",
    "previous_month",
    "record_crossing",
    "record_introduction",
    "settled_page",
    "usage_groups",
    "usage_total",
]
