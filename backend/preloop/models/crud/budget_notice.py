"""Transactional budget notices, period reads and outbox claims."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.models.crud.budget import (
    crud_budget_policy,
    crud_budget_spend,
    get_period_start,
)
from preloop.models.crud.model_alias import (
    alias_renames,
    equivalent_aliases,
    named_alias,
    usage_alias_is,
)
from preloop.models.models.access_values import (
    BUDGET_SUBJECT_TEAM,
    BUDGET_SUBJECT_TEAM_ESTIMATE,
    BUDGET_SUBJECT_USER_ESTIMATE,
)
from preloop.plugins import account_hooks


def recipients(
    db: Session, account_id: uuid.UUID, data: dict[str, Any]
) -> dict[str, uuid.UUID | None]:
    """Expand active team members once and coalesce explicit destinations."""
    user = models.User
    member = models.TeamMembership
    team = models.Team
    team_users = (
        select(member.user_id)
        .join(team, team.id == member.team_id)
        .where(
            team.account_id == account_id,
            team.id.in_(data.get("notification_team_ids") or []),
        )
    )
    direct = set(data.get("notification_user_ids") or [])
    destinations: dict[str, uuid.UUID | None] = {
        address.strip().lower(): None
        for address in data.get("notification_emails") or []
    }
    if direct or data.get("notification_team_ids"):
        rows = db.execute(
            select(user.id, user.email).where(
                user.account_id == account_id,
                user.is_active.is_(True),
                or_(user.id.in_(direct), user.id.in_(team_users)),
            )
        )
        for user_id, email in rows:
            destinations.pop(email.strip().lower(), None)
            destinations[str(user_id)] = user_id
    return destinations


def enqueue(
    db: Session,
    policy: models.BudgetPolicy,
    *,
    start: datetime | None,
    spent: float,
    projected: float | None,
    kinds: list[str],
    refused: bool = False,
    test_id: uuid.UUID | None = None,
    gap_alias: str | None = None,
) -> None:
    """Insert a linked crossing group before admission, without committing."""
    if not kinds:
        return
    targets = (
        recipients(db, uuid.UUID(str(policy.account_id)), vars(policy))
        if gap_alias is None
        else {gap_alias: None}
    )
    event = test_id or uuid.uuid4()
    now = datetime.now(UTC)
    rows = []
    for kind in sorted(kinds):
        for recipient, user_id in sorted(targets.items()):
            rows.append(
                dict(
                    account_id=policy.account_id,
                    policy_id=policy.id,
                    period_start=start,
                    kind=kind,
                    recipient=recipient,
                    user_id=user_id,
                    crossing_id=event,
                    spent=spent,
                    projected=projected,
                    threshold=policy.soft_limit_usd
                    if kind == "warning"
                    else policy.hard_limit_usd,
                    refused=refused,
                    advance_impossible=False,
                    email="disabled" if gap_alias else "pending",
                    mobile="pending" if user_id else "disabled",
                    next_attempt=None if gap_alias else now,
                )
            )
    if not rows:
        return
    notice = models.BudgetNotice
    # Keep a consistent order across concurrent calls. Only a recipient with
    # two newly inserted receipts missed the chance for an earlier warning.
    for offset in range(0, len(rows), 1000):
        db.execute(
            insert(notice)
            .values(rows[offset : offset + 1000])
            .on_conflict_do_nothing(constraint="uq_budget_notice_crossing")
        )
    if refused and {"warning", "refusal"}.issubset(kinds):
        from sqlalchemy import func

        linked = (
            select(notice.recipient)
            .where(
                notice.account_id == policy.account_id,
                notice.policy_id == policy.id,
                notice.crossing_id == event,
            )
            .group_by(notice.recipient)
            .having(func.count() == 2)
        )
        db.execute(
            update(notice)
            .where(
                notice.account_id == policy.account_id,
                notice.policy_id == policy.id,
                notice.crossing_id == event,
                notice.recipient.in_(linked),
            )
            .values(advance_impossible=True)
            .execution_options(synchronize_session=False)
        )


def record_gateway_crossings(db: Session, events: list[dict[str, Any]]) -> None:
    """Commit separately so refusing a call can roll back its own transaction."""
    if not events:
        return
    with Session(bind=db.get_bind()) as outbox, outbox.begin():
        for event in sorted(events, key=lambda e: str(e["policy"].id)):
            enqueue(outbox, **event)


def enqueue_estimate_crossings(db: Session, *, now: datetime) -> int:
    """Queue one warning per estimate budget that crossed, and commit.

    Runs in the delivery worker: a subscription call has no price before it is
    recorded, and a gateway request must not pay for this check. The period
    that just ended is checked as well, so a crossing in its last seconds is
    not lost. Two workers cannot queue the same warning twice, because the
    receipt is unique per policy, period, kind and recipient.

    Returns:
        The number of budgets that crossed.
    """
    due: dict[tuple[Any, datetime | None], models.BudgetPolicy] = {}
    for instant in (now, now - timedelta(minutes=2)):
        for policy, start in crud_budget_policy.estimate_alerts(db, now=instant):
            due[(policy.id, start)] = policy
    buckets: dict[uuid.UUID, list[Any]] = {}
    for (_, start), policy in due.items():
        buckets.setdefault(policy.account_id, []).append(
            (
                policy.subject_type,
                policy.subject_id,
                policy.model_alias or None,
                policy.period,
                start,
            )
        )
    amounts = {
        account_id: crud_budget_spend.get_spend_multi(db, account_id, keys)
        for account_id, keys in buckets.items()
    }
    crossed = 0
    for (_, start), policy in due.items():
        amount = amounts[policy.account_id].get(
            (
                policy.subject_type,
                policy.subject_id,
                policy.model_alias or None,
                policy.period,
                start,
            ),
            0.0,
        )
        if amount < policy.soft_limit_usd:
            continue
        crossed += 1
        enqueue(
            db, policy, start=start, spent=amount, projected=None, kinds=["warning"]
        )
    db.commit()
    return crossed


def current(
    db: Session,
    *,
    account_id: uuid.UUID,
    policies: list[models.BudgetPolicy],
    now: datetime,
    user_id: uuid.UUID | None = None,
) -> dict[uuid.UUID, list[models.BudgetNotice]]:
    """Read receipts in one query, using each policy's own UTC window."""
    if not policies:
        return {}
    notice = models.BudgetNotice
    starts = {
        uuid.UUID(str(p.id)): get_period_start(now, models.BudgetPeriod(p.period))
        for p in policies
    }
    query = select(notice).where(
        notice.account_id == account_id,
        notice.policy_id.in_(starts.keys()),
        or_(
            notice.period_start.is_(None),
            notice.period_start.in_([v for v in set(starts.values()) if v]),
        ),
    )
    if user_id:
        query = query.where(notice.user_id == user_id)
    result: dict[uuid.UUID, list[models.BudgetNotice]] = {}
    for row in db.scalars(query.order_by(notice.created_at.desc(), notice.id)):
        if starts[row.policy_id] == row.period_start:
            result.setdefault(row.policy_id, []).append(row)
    return result


def claim(
    db: Session,
    *,
    now: datetime,
    policy: models.BudgetPolicy | None = None,
    crossing_id: uuid.UUID | None = None,
) -> models.BudgetNotice | None:
    """Skip in-flight deliveries and recover abandoned claims after a lease."""
    notice = models.BudgetNotice
    query = select(notice).where(notice.next_attempt <= now)
    if policy is not None:
        query = query.where(
            notice.account_id == policy.account_id,
            notice.policy_id == policy.id,
            notice.period_start.is_not_distinct_from(
                get_period_start(now, models.BudgetPeriod(policy.period))
            ),
        )
    if crossing_id:
        query = query.where(notice.crossing_id == crossing_id)
    row = db.scalar(
        query.order_by(notice.next_attempt, notice.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row:
        row.attempts += 1
        # A manual retry cannot reclaim the row while a worker owns the lease.
        if row.email == "failed":
            row.email = "pending"
        if row.mobile == "failed":
            row.mobile = "pending"
        row.next_attempt = now + timedelta(minutes=5)
        db.commit()
    return row


def finish(db: Session, row: models.BudgetNotice, email: str, mobile: str) -> None:
    """Persist the channel receipts and back off only failed destinations."""
    row.email, row.mobile = email, mobile
    row.next_attempt = None
    if "failed" in (email, mobile) and row.attempts < 6:
        row.next_attempt = datetime.now(UTC) + timedelta(seconds=30 * 2**row.attempts)
    db.commit()


def retry(db: Session, policy: models.BudgetPolicy) -> None:
    """Requeue failed channels for the visible period without another Inbox item."""
    notice = models.BudgetNotice
    now = datetime.now(UTC)
    for row in db.scalars(
        select(notice)
        .where(
            notice.account_id == policy.account_id,
            notice.policy_id == policy.id,
            notice.period_start.is_not_distinct_from(
                get_period_start(now, models.BudgetPeriod(policy.period))
            ),
            or_(notice.email == "failed", notice.mobile == "failed"),
            notice.attempts > 0,
        )
        .with_for_update(skip_locked=True)
    ):
        row.next_attempt = now
    db.commit()


def policy_query(
    db: Session, account_id: uuid.UUID, now: datetime, *, show_attempts: bool = False
) -> Any:
    """Join named scopes to the exact rollup each gateway check reads."""
    from sqlalchemy import and_, case, func, literal

    policy, spend = models.BudgetPolicy, models.BudgetSpendActivity
    renames = alias_renames(db, account_id)
    kind: Any = policy.subject_type
    scope = case(
        (
            and_(kind.in_(["account", "global"]), policy.model_alias != ""),
            "ai_model",
        ),
        (kind == "global", "account"),
        (kind == BUDGET_SUBJECT_USER_ESTIMATE, "user"),
        (kind == BUDGET_SUBJECT_TEAM_ESTIMATE, BUDGET_SUBJECT_TEAM),
        else_=kind,
    )
    label = case(
        (scope == "account", literal("Account")),
        (scope == "user", member_label(models.User)),
        (scope == "managed_agent", models.ManagedAgent.display_name),
        (scope == "api_key", models.ApiKey.name),
        (scope == "team", models.Team.name),
        (scope == "flow", models.Flow.name),
        (
            scope == "ai_model",
            func.coalesce(
                func.nullif(named_alias(renames, policy.model_alias), ""),
                models.AIModel.name,
            ),
        ),
        else_=kind,
    )
    # Removed, or not this account's to see. The kind is the budget's own.
    missing = case(
        (scope == "user", "Unavailable person"),
        (scope == "managed_agent", "Unavailable agent"),
        (scope == "api_key", "Unavailable API key"),
        (scope == "team", "Unavailable team"),
        (scope == "flow", "Unavailable flow"),
        (scope == "ai_model", "Unavailable model"),
        else_="Unavailable scope",
    )
    name = func.coalesce(label, missing)
    # Both NULL (legacy) and the empty alias feed the unfiltered rollup.
    from sqlalchemy.orm import aliased

    legacy = aliased(spend)
    start = case(
        *[
            (policy.period == period, get_period_start(now, period))
            for period in models.BudgetPeriod
            if period != models.BudgetPeriod.all_time
        ]
    )
    account_bucket = kind.in_(["account", "global", "ai_model"])
    # A team's estimate is the sum over its current members (crud.budget).
    member, estimate = models.TeamMembership, aliased(spend)
    team_estimate = (
        select(func.coalesce(func.sum(estimate.spend_usd), 0.0))
        .select_from(member)
        .join(estimate, estimate.subject_id == member.user_id)
        .where(
            member.team_id == policy.subject_id,
            estimate.account_id == account_id,
            estimate.subject_type == BUDGET_SUBJECT_USER_ESTIMATE,
            named_alias(renames, estimate.model_alias)
            == func.coalesce(named_alias(renames, policy.model_alias), ""),
            estimate.period == policy.period,
            estimate.period_start.is_not_distinct_from(start),
        )
        .correlate(policy)
        .scalar_subquery()
    )
    spent: Any = func.coalesce(spend.spend_usd, 0.0)
    if renames:
        # The same bucket under every name of the budget's model.
        bucket = aliased(spend)
        spent = (
            select(func.coalesce(func.sum(bucket.spend_usd), 0.0))
            .where(
                bucket.account_id == account_id,
                bucket.subject_type == case((account_bucket, "account"), else_=kind),
                bucket.subject_id.is_not_distinct_from(
                    case((account_bucket, None), else_=policy.subject_id)
                ),
                named_alias(renames, bucket.model_alias)
                == func.coalesce(named_alias(renames, policy.model_alias), ""),
                bucket.period == policy.period,
                bucket.period_start.is_not_distinct_from(start),
            )
            .correlate(policy)
            .scalar_subquery()
        )
    amount: Any = case(
        (kind == BUDGET_SUBJECT_TEAM_ESTIMATE, team_estimate),
        else_=spent + func.coalesce(legacy.spend_usd, 0.0),
    )
    state = case(
        (kind == "flow", "Inactive"),
        (amount >= policy.hard_limit_usd, "At limit"),
        (amount >= policy.soft_limit_usd, "Warning"),
        else_="Active",
    )
    if show_attempts:
        n = models.BudgetNotice
        receipt = select(n.id).where(
            n.account_id == account_id,
            n.policy_id == policy.id,
            n.period_start.is_not_distinct_from(start),
        )
        state = case(
            (receipt.where(n.kind == "refusal").exists(), "Refused"),
            (receipt.where(n.kind == "unpriced").exists(), "Unchecked"),
            (amount >= policy.hard_limit_usd, "At limit"),
            (receipt.where(n.kind == "warning").exists(), "Warning"),
            else_=state,
        )
    # Names no table of its own here; each join below may prove one target.
    found: list[Any] = [kind.in_(["account", "global"])]
    joins: list[tuple[Any, Any]] = []
    model: Any
    for value, model in [
        (["user", BUDGET_SUBJECT_USER_ESTIMATE], models.User),
        (["managed_agent"], models.ManagedAgent),
        (["api_key"], models.ApiKey),
        ([BUDGET_SUBJECT_TEAM, BUDGET_SUBJECT_TEAM_ESTIMATE], models.Team),
        (["flow"], models.Flow),
        (["ai_model"], models.AIModel),
    ]:
        named = model.account_id == account_id
        hook = {
            "managed_agent": account_hooks.VISIBLE_MANAGED_AGENT,
            "ai_model": account_hooks.VISIBLE_AI_MODEL,
        }.get(value[0])
        if hook and (shared := account_hooks.extra_visible_ids(db, account_id, hook)):
            named = or_(named, model.id.in_(shared))
        if value[0] == "ai_model":
            # A model Preloop hosts belongs to no account and is listed to all.
            named = or_(named, model.account_id.is_(None))
        joins.append(
            (model, and_(kind.in_(value), model.id == policy.subject_id, named))
        )
        found.append(model.id.is_not(None))
    query = db.query(
        policy,
        name.label("name"),
        amount.label("amount"),
        state.label("state"),
        scope.label("scope"),
        # Removed and somebody else's answer alike: the target is not here.
        or_(*found).label("found"),
    ).filter(policy.account_id == account_id)
    for model, condition in joins:
        query = query.outerjoin(model, condition)
    query = query.outerjoin(
        legacy,
        and_(
            legacy.account_id == account_id,
            legacy.subject_type == case((account_bucket, "account"), else_=kind),
            legacy.subject_id.is_not_distinct_from(
                case((account_bucket, None), else_=policy.subject_id)
            ),
            legacy.model_alias.is_(None),
            func.coalesce(policy.model_alias, "") == "",
            legacy.period == policy.period,
            legacy.period_start.is_not_distinct_from(start),
        ),
    )
    return query.outerjoin(
        spend,
        and_(
            spend.account_id == account_id,
            spend.subject_type == case((account_bucket, "account"), else_=kind),
            spend.subject_id.is_not_distinct_from(
                case((account_bucket, None), else_=policy.subject_id)
            ),
            spend.model_alias == func.coalesce(policy.model_alias, ""),
            spend.period == policy.period,
            spend.period_start.is_not_distinct_from(start),
        ),
    )


def policy_name(db: Session, policy: models.BudgetPolicy) -> str | None:
    """Name one budget the way the console's budget list does.

    Args:
        db: Database session.
        policy: The budget.

    Returns:
        Its name, or None when the budget is gone.
    """
    row = (
        policy_query(db, uuid.UUID(str(policy.account_id)), datetime.now(UTC))
        .filter(models.BudgetPolicy.id == policy.id)
        .first()
    )
    return row.name if row else None


def scope_name(db: Session, policy: models.BudgetPolicy) -> str:
    """Name one estimate budget's user or team for a message."""
    model, column = (
        (models.Team, models.Team.name)
        if policy.subject_type == BUDGET_SUBJECT_TEAM_ESTIMATE
        else (models.User, member_label(models.User))
    )
    name = db.scalar(
        select(column).where(
            model.id == policy.subject_id, model.account_id == policy.account_id
        )
    )
    return str(name or "Unavailable scope")


def list_policies(
    db: Session,
    *,
    account_id: uuid.UUID,
    now: datetime,
    filters: dict[str, Any],
    count: bool = False,
    cursor: str | None = None,
    limit: int = 50,
) -> Any:
    """Count or keyset-page the same account-scoped budget selection."""
    import base64
    import json

    from sqlalchemy import func, tuple_

    p = models.BudgetPolicy
    query = policy_query(db, account_id, now, show_attempts=True)
    _, name, amount, state, scope, _ = [c["expr"] for c in query.column_descriptions]
    conditions = []
    for key, col in (
        ("subject_type", scope),
        ("subject_id", p.subject_id),
        ("period", p.period),
        ("state", state),
        ("policy", p.id),
    ):
        if filters.get(key):
            if key == "subject_id" and filters.get("alias"):
                conditions.append(
                    or_(
                        col == filters[key],
                        p.model_alias.in_(
                            equivalent_aliases(db, account_id, filters["alias"])
                        ),
                    )
                )
            else:
                conditions.append(col == filters[key])
    if filters.get("q"):
        conditions.append(
            or_(
                func.lower(name).contains(filters["q"].lower(), autoescape=True),
                func.lower(p.model_alias).contains(
                    filters["q"].lower(), autoescape=True
                ),
            )
        )
    if count:
        total = db.query(func.count(p.id)).filter(p.account_id == account_id).scalar()
        return dict(
            total=total,
            matched=query.filter(*conditions).count() if conditions else total,
        )
    sort = filters.get("sort", "scope")
    key = {"scope": func.lower(name), "spend": amount, "state": state}[sort.lstrip("-")]
    descending = sort.startswith("-")
    query = query.filter(*conditions)
    if cursor:
        try:
            last, pk = json.loads(base64.urlsafe_b64decode(cursor))
            if sort.lstrip("-") == "spend":
                last = float(last)
            elif not isinstance(last, str):
                raise ValueError
            marker = (last, uuid.UUID(str(pk)))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid budget cursor") from exc
        position = tuple_(key, p.id)
        query = query.filter(position < marker if descending else position > marker)
    results = (
        query.add_columns(key)
        .order_by(
            key.desc() if descending else key, p.id.desc() if descending else p.id
        )
        .limit(limit + 1)
        .all()
    )
    after = None
    if len(results) > limit:
        row = results[limit - 1]
        after = base64.urlsafe_b64encode(
            json.dumps([row[-1], str(row[0].id)]).encode()
        ).decode()
    return results[:limit], after


def subject_options(
    db: Session, *, account_id: uuid.UUID, kind: str, query: str, offset: int
) -> list[dict[str, str]]:
    """Project just identifiers and labels, never key values or credentials."""
    from sqlalchemy import func

    model: Any
    model, label = {
        "managed_agent": (models.ManagedAgent, models.ManagedAgent.display_name),
        "user": (models.User, member_label(models.User)),
        "team": (models.Team, models.Team.name),
    }[kind]
    stmt = select(model.id, label).where(model.account_id == account_id)
    if kind == "user":
        stmt = stmt.where(models.User.is_active.is_(True))
    if query:
        matches = func.lower(label).contains(query.lower(), autoescape=True)
        if kind == "user":
            matches |= models.User.username.icontains(query, autoescape=True)
        stmt = stmt.where(matches)
    return [
        dict(id=str(row[0]), name=row[1])
        for row in db.execute(stmt.order_by(label, model.id).offset(offset).limit(50))
    ]


def recent_costs(
    db: Session,
    *,
    account_id: uuid.UUID,
    kind: str,
    subject: uuid.UUID | None,
    alias: str | None,
    now: datetime,
) -> list[float | None]:
    """Get five recent matching amounts without loading prompts or responses."""
    from sqlalchemy import func

    usage = models.ApiUsage
    purpose = func.coalesce(usage.meta_data["purpose"].astext, "")
    query = select(usage.estimated_cost).where(
        usage.account_id == account_id,
        usage.action_type == "model_gateway",
        usage.timestamp >= now - timedelta(days=30),
        usage.timestamp <= now,
        purpose != "replay_validation",
        ~purpose.startswith("governance_", autoescape=True),
    )
    if kind == "user":
        query = query.where(usage.user_id == subject)
    elif kind == "api_key":
        query = query.where(usage.api_key_id == subject)
    elif kind == "managed_agent":
        query = query.where(usage.runtime_principal_id == str(subject))
    elif kind != "account":
        return []
    if alias:
        query = query.where(usage_alias_is(db, account_id, alias))
    return list(
        db.scalars(query.order_by(usage.timestamp.desc(), usage.id.desc()).limit(5))
    )
