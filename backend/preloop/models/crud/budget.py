"""CRUD operations for Budget models."""

from typing import Any, Optional, Sequence
from datetime import datetime, timedelta, timezone
import logging
import uuid

from sqlalchemy import and_, false, or_, select, func
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert

from preloop.models import models

from .base import CRUDBase
from .model_alias import alias_names, alias_renames, equivalent_aliases
from ..models.access_values import (
    BUDGET_BASIS_ESTIMATE,
    BUDGET_BASIS_METERED,
    BUDGET_SUBJECT_TEAM_ESTIMATE,
    BUDGET_SUBJECT_USER_ESTIMATE,
    ESTIMATE_BUDGET_SUBJECTS,
)
from ..models.budget import BudgetPolicy, BudgetSpendActivity, BudgetPeriod

logger = logging.getLogger(__name__)

ACCOUNT_LEVEL_SUBJECT_TYPES = frozenset({"account", "global"})

_PLAIN_SUBJECTS = {stored: plain for plain, stored in ESTIMATE_BUDGET_SUBJECTS.items()}


def budget_basis(subject_type: str) -> str:
    """Name what a stored subject type counts: metered spend or the estimate."""
    return (
        BUDGET_BASIS_ESTIMATE
        if subject_type in _PLAIN_SUBJECTS
        else BUDGET_BASIS_METERED
    )


def plain_budget_subject(subject_type: str) -> str:
    """Return the user-facing subject behind a stored subject type."""
    return _PLAIN_SUBJECTS.get(subject_type, subject_type)


class CRUDBudgetPolicy(CRUDBase[BudgetPolicy]):
    """CRUD operations for BudgetPolicy model."""

    def page(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        subject: str | None,
        subject_id: uuid.UUID | None,
        alias: str | None,
        policy_id: uuid.UUID | None,
        period: models.BudgetPeriod | None,
        after: uuid.UUID | None,
        limit: int,
        basis: str = "all",
    ) -> Sequence[models.BudgetPolicy] | int:
        """Page policies in immutable ID order or count the same scope."""
        policy = self.model
        filters: list[Any] = [policy.account_id == account_id]
        if basis == BUDGET_BASIS_METERED:
            filters.append(policy.subject_type.not_in(list(_PLAIN_SUBJECTS)))
        elif basis == BUDGET_BASIS_ESTIMATE:
            filters.append(policy.subject_type.in_(list(_PLAIN_SUBJECTS)))
        if policy_id:
            filters.append(policy.id == policy_id)
        if subject:
            own = and_(
                policy.subject_type.in_(
                    [subject, ESTIMATE_BUDGET_SUBJECTS.get(subject, subject)]
                ),
                policy.subject_id == subject_id,
            )
            account = and_(
                policy.subject_type.in_(ACCOUNT_LEVEL_SUBJECT_TYPES),
                policy.subject_id.is_(None),
            )
            if subject == "ai_model" and alias:
                own = or_(
                    own,
                    and_(
                        account,
                        policy.model_alias.in_(
                            equivalent_aliases(db, account_id, alias)
                        ),
                    ),
                )
            elif subject in ACCOUNT_LEVEL_SUBJECT_TYPES:
                own = account
            filters.append(own)
        if period is not None:
            filters.append(policy.period == period)
            if subject != "ai_model":
                filters.append(
                    policy.model_alias.in_(equivalent_aliases(db, account_id, alias))
                    if alias
                    else or_(policy.model_alias.is_(None), policy.model_alias == "")
                )
        if not limit:
            return int(
                db.scalar(select(func.count()).select_from(policy).where(*filters)) or 0
            )
        if after:
            filters.append(policy.id > after)
        return db.scalars(
            select(policy).where(*filters).order_by(policy.id).limit(limit + 1)
        ).all()

    def get_policies_for_subject(
        self,
        db: Session,
        account_id: uuid.UUID,
        subject_type: str,
        subject_id: Optional[uuid.UUID] = None,
    ) -> Sequence[BudgetPolicy]:
        """Get all budget policies configured for a specific subject.

        Account-level lookups (``subject_type`` in
        :data:`ACCOUNT_LEVEL_SUBJECT_TYPES` with ``subject_id=None``) return
        both ``account`` and ``global`` policies — they share the same spend
        bucket and either alias is sufficient; a second call is not required.
        """
        if subject_type in ACCOUNT_LEVEL_SUBJECT_TYPES and subject_id is None:
            query = select(self.model).where(
                self.model.account_id == account_id,
                self.model.subject_type.in_(tuple(ACCOUNT_LEVEL_SUBJECT_TYPES)),
                self.model.subject_id.is_(None),
            )
            return db.execute(query).scalars().all()

        query = select(self.model).where(
            self.model.account_id == account_id,
            self.model.subject_type == subject_type,
            self.model.subject_id == subject_id,
        )
        return db.execute(query).scalars().all()

    def estimate_alerts(
        self, db: Session, *, now: datetime
    ) -> list[tuple[BudgetPolicy, Optional[datetime]]]:
        """Estimate budgets that may still alert in the period holding ``now``.

        Read by the delivery worker, never by a gateway request. A policy with
        a warning receipt in that period is left out, so one crossing alerts
        once. A policy created or edited after the period ended is left out
        too: it must not alert on a period it never watched.
        """
        policy, notice = self.model, models.BudgetNotice
        result: list[tuple[BudgetPolicy, Optional[datetime]]] = []
        candidates = list(
            db.scalars(
                select(policy)
                .where(
                    policy.subject_type.in_(list(_PLAIN_SUBJECTS)),
                    policy.notify_on_soft.is_(True),
                    policy.soft_limit_usd > 0,
                )
                .order_by(policy.account_id, policy.id)
            )
        )
        if not candidates:
            return result
        starts = {get_period_start(now, BudgetPeriod(p.period)) for p in candidates}
        warned = {
            (row.policy_id, row.period_start)
            for row in db.execute(
                select(notice.policy_id, notice.period_start)
                .where(
                    notice.account_id.in_({p.account_id for p in candidates}),
                    notice.policy_id.in_([p.id for p in candidates]),
                    notice.kind == "warning",
                    or_(
                        notice.period_start.is_(None),
                        notice.period_start.in_([s for s in starts if s]),
                    ),
                )
                .distinct()
            )
        }
        for row in candidates:
            period = BudgetPeriod(row.period)
            start, end = get_period_start(now, period), get_period_end(now, period)
            changed = row.updated_at or row.created_at
            if end is not None and changed is not None and changed >= end:
                continue
            if (row.id, start) not in warned:
                result.append((row, start))
        return result

    def get_gateway_policies(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        ai_model_id: uuid.UUID | None,
        model_alias: str | None,
        api_key_id: uuid.UUID | None = None,
        gateway_subject_id: uuid.UUID | None = None,
        model_aliases: Sequence[str] = (),
    ) -> list[BudgetPolicy]:
        """Fetch candidate gateway policies once, always scoped to the account.

        Agent and owner IDs may require database resolution. Their candidate
        policies are returned so the caller resolves those subjects only when
        needed, then filters by the resolved ID before checking any spend.
        ``model_aliases`` adds the other names of a renamed model.
        """
        matching_model_id = (
            self.model.subject_id == ai_model_id if ai_model_id is not None else false()
        )
        subjects = [
            and_(
                self.model.subject_type.in_(tuple(ACCOUNT_LEVEL_SUBJECT_TYPES)),
                self.model.subject_id.is_(None),
            ),
            self.model.subject_type.in_(("managed_agent", "user")),
            and_(
                self.model.subject_type == "ai_model",
                or_(
                    matching_model_id,
                    self.model.subject_id.is_(None),
                ),
            ),
        ]
        if api_key_id is not None:
            subjects.append(
                and_(
                    self.model.subject_type == "api_key",
                    self.model.subject_id == api_key_id,
                )
            )
        if gateway_subject_id is not None:
            subjects.append(
                and_(
                    self.model.subject_type == "gateway_subject",
                    self.model.subject_id == gateway_subject_id,
                )
            )
        return list(
            db.execute(
                select(self.model).where(
                    self.model.account_id == account_id,
                    or_(*subjects),
                    or_(
                        self.model.model_alias == model_alias,
                        self.model.model_alias.in_(list(model_aliases)),
                        self.model.model_alias.is_(None),
                        self.model.model_alias == "",
                        and_(
                            self.model.subject_type == "ai_model",
                            matching_model_id,
                        ),
                    ),
                )
            ).scalars()
        )

    def remove(
        self, db: Session, *, id: uuid.UUID, account_id: str
    ) -> Optional[BudgetPolicy]:
        """Delete a budget policy strictly enforcing account ownership."""
        obj = (
            db.query(self.model)
            .filter(self.model.id == id, self.model.account_id == account_id)
            .first()
        )
        if obj:
            db.delete(obj)
            db.commit()
        return obj


class CRUDBudgetSpendActivity(CRUDBase[BudgetSpendActivity]):
    """CRUD operations for BudgetSpendActivity model."""

    def upsert_spend_batch(
        self, db: Session, *, rows: Sequence[dict[str, Any]]
    ) -> None:
        """Increment distinct spend buckets without committing the caller's work.

        All callers lock conflict keys in the same order. One PostgreSQL
        statement replaces a transaction per bucket, while the usage CRUD's
        outer commit publishes its usage fact and every rollup together.
        """
        if not rows:
            return
        ordered = sorted(
            rows,
            key=lambda row: (
                str(row["account_id"]),
                row["subject_type"],
                str(row["subject_id"] or ""),
                row["model_alias"],
                row["period"].value,
                row["period_start"].isoformat() if row["period_start"] else "",
            ),
        )
        stmt = insert(models.BudgetSpendActivity).values(ordered)
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                "account_id",
                "subject_type",
                "subject_id",
                "model_alias",
                "period",
                "period_start",
            ],
            set_={
                "spend_usd": models.BudgetSpendActivity.spend_usd
                + stmt.excluded.spend_usd
            },
        )
        db.execute(stmt)

    def upsert_spend(
        self,
        db: Session,
        account_id: uuid.UUID,
        subject_type: str,
        subject_id: Optional[uuid.UUID],
        model_alias: Optional[str],
        period: BudgetPeriod,
        period_start: Optional[datetime],
        spend_increment_usd: float,
    ) -> BudgetSpendActivity:
        """Atomically upsert the spend activity logic using ON CONFLICT DO UPDATE.
        Returns the updated record.
        """
        effective_model_alias = model_alias if model_alias is not None else ""
        stmt = insert(BudgetSpendActivity).values(
            id=uuid.uuid4(),
            account_id=account_id,
            subject_type=subject_type,
            subject_id=subject_id,
            model_alias=effective_model_alias,
            period=period,
            period_start=period_start,
            spend_usd=spend_increment_usd,
        )

        # Increment spend on conflict. The bucket unique constraint is
        # NULLS NOT DISTINCT (PG >= 15, migration 20260712_budget_nnd) so
        # conflicts fire for NULL subject_id / period_start too — without it,
        # account-level buckets inserted a new row per request instead of
        # accumulating.
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                "account_id",
                "subject_type",
                "subject_id",
                "model_alias",
                "period",
                "period_start",
            ],
            set_={"spend_usd": BudgetSpendActivity.spend_usd + stmt.excluded.spend_usd},
        ).returning(BudgetSpendActivity)

        result = db.execute(stmt).scalar_one()
        db.commit()
        return result

    def get_spend(
        self,
        db: Session,
        account_id: uuid.UUID,
        subject_type: str,
        subject_id: Optional[uuid.UUID],
        model_alias: Optional[str],
        period: BudgetPeriod,
        period_start: Optional[datetime],
    ) -> float:
        """Get the current spend for a specific bucket. Returns 0.0 if no spend recorded yet."""
        from sqlalchemy import func, or_

        if subject_type == BUDGET_SUBJECT_TEAM_ESTIMATE:
            key = (subject_type, subject_id, model_alias or None, period, period_start)
            return self.get_spend_multi(db, account_id, [key]).get(key, 0.0)
        conditions = [
            self.model.account_id == account_id,
            self.model.subject_type == subject_type,
            self.model.period == period,
        ]
        if subject_id is not None:
            conditions.append(self.model.subject_id == subject_id)
        else:
            conditions.append(self.model.subject_id.is_(None))

        if model_alias is not None:
            conditions.append(
                self.model.model_alias.in_(
                    equivalent_aliases(db, account_id, model_alias) or [model_alias]
                )
            )
        else:
            conditions.append(
                or_(self.model.model_alias.is_(None), self.model.model_alias == "")
            )

        if period_start is not None:
            conditions.append(self.model.period_start == period_start)
        else:
            conditions.append(self.model.period_start.is_(None))

        result = db.execute(
            select(func.coalesce(func.sum(self.model.spend_usd), 0.0)).where(
                *conditions
            )
        ).scalar_one()
        return float(result or 0.0)

    def get_spend_multi(
        self,
        db: Session,
        account_id: uuid.UUID,
        buckets: Sequence[
            tuple[
                str,
                Optional[uuid.UUID],
                Optional[str],
                BudgetPeriod,
                Optional[datetime],
            ]
        ],
    ) -> dict[
        tuple[
            str, Optional[uuid.UUID], Optional[str], BudgetPeriod, Optional[datetime]
        ],
        float,
    ]:
        """Fetch multiple spend buckets at once, summing duplicate rollup rows.

        A team's estimate is read as the sum over its current members' rows.
        Only estimate budgets ask for one, so the gateway check never does.
        A bucket of a renamed model also counts what was spent under its other
        names, so a rename neither resets nor splits a budget.
        """

        aliased = {b[2] for b in buckets if b[2]}
        renames = alias_renames(db, account_id) if aliased else []
        if renames:
            names = {alias: alias_names(renames, alias) for alias in aliased}
            parts = {
                b: [(*b[:2], name, *b[3:]) for name in names.get(b[2] or "", [b[2]])]
                for b in buckets
            }
            spend = self._stored_spend(
                db, account_id, list({p for same in parts.values() for p in same})
            )
            return {
                bucket: sum(spend.get(part, 0.0) for part in same)
                for bucket, same in parts.items()
                if any(part in spend for part in same)
            }
        return self._stored_spend(db, account_id, buckets)

    def _stored_spend(
        self, db: Session, account_id: uuid.UUID, buckets: Sequence[tuple[Any, ...]]
    ) -> dict[Any, float]:
        """Read spend buckets under exactly the names they are stored with."""
        from sqlalchemy import func, or_, and_

        teams = [b for b in buckets if b[0] == BUDGET_SUBJECT_TEAM_ESTIMATE]
        if teams:
            rest = [b for b in buckets if b[0] != BUDGET_SUBJECT_TEAM_ESTIMATE]
            return self._stored_spend(db, account_id, rest) | self._team_estimates(
                db, account_id, teams
            )
        if not buckets:
            return {}

        conditions = []
        normalized_model_alias = func.coalesce(self.model.model_alias, "")
        for s_type, s_id, m_alias, period, p_start in buckets:
            conds = [
                self.model.subject_type == s_type,
                self.model.period == period,
            ]
            if s_id is not None:
                conds.append(self.model.subject_id == s_id)
            else:
                conds.append(self.model.subject_id.is_(None))

            if m_alias is not None:
                conds.append(self.model.model_alias == m_alias)
            else:
                conds.append(
                    or_(self.model.model_alias.is_(None), self.model.model_alias == "")
                )

            if p_start is not None:
                conds.append(self.model.period_start == p_start)
            else:
                conds.append(self.model.period_start.is_(None))

            conditions.append(and_(*conds))

        query = (
            select(
                self.model.subject_type,
                self.model.subject_id,
                normalized_model_alias.label("model_alias_key"),
                self.model.period,
                self.model.period_start,
                func.coalesce(func.sum(self.model.spend_usd), 0.0),
            )
            .where(self.model.account_id == account_id, or_(*conditions))
            .group_by(
                self.model.subject_type,
                self.model.subject_id,
                normalized_model_alias,
                self.model.period,
                self.model.period_start,
            )
        )

        rows = db.execute(query).all()
        result: dict[
            tuple[
                str,
                Optional[uuid.UUID],
                Optional[str],
                BudgetPeriod,
                Optional[datetime],
            ],
            float,
        ] = {}
        for row in rows:
            model_alias = row.model_alias_key or None
            result[
                (
                    row.subject_type,
                    row.subject_id,
                    model_alias,
                    row.period,
                    row.period_start,
                )
            ] = float(row[5] or 0.0)

        return result

    def _team_estimates(
        self, db: Session, account_id: uuid.UUID, buckets: Sequence[tuple[Any, ...]]
    ) -> dict[Any, float]:
        """Sum the estimate rows of each team's current members."""
        spend, member, team = self.model, models.TeamMembership, models.Team
        windows = {bucket[2:] for bucket in buckets}
        rows = db.execute(
            select(
                member.team_id,
                spend.model_alias,
                spend.period,
                spend.period_start,
                func.sum(spend.spend_usd),
            )
            .join(member, member.user_id == spend.subject_id)
            .join(team, team.id == member.team_id)
            .where(
                spend.account_id == account_id,
                team.account_id == account_id,
                team.id.in_({bucket[1] for bucket in buckets}),
                spend.subject_type == BUDGET_SUBJECT_USER_ESTIMATE,
                or_(
                    *(
                        and_(
                            spend.model_alias == (alias or ""),
                            spend.period == period,
                            spend.period_start.is_not_distinct_from(start),
                        )
                        for alias, period, start in windows
                    )
                ),
            )
            .group_by(
                member.team_id, spend.model_alias, spend.period, spend.period_start
            )
        )
        wanted = set(buckets)
        result: dict[Any, float] = {}
        for team_id, alias, period, start, amount in rows:
            key = (BUDGET_SUBJECT_TEAM_ESTIMATE, team_id, alias or None, period, start)
            if key in wanted:
                result[key] = float(amount or 0.0)
        return result


crud_budget_policy = CRUDBudgetPolicy(BudgetPolicy)
crud_budget_spend = CRUDBudgetSpendActivity(BudgetSpendActivity)


def normalize_budget_subject_type(subject_type: str) -> str:
    """Map UI/API aliases to the subject types used for spend buckets."""
    if subject_type == "global":
        return "account"
    if subject_type == "api_keys":
        return "api_key"
    if subject_type == "managed_agents":
        return "managed_agent"
    if subject_type == "flows":
        return "flow"
    if subject_type == "users":
        return "user"
    return subject_type


def spend_bucket_for_policy(
    policy: BudgetPolicy,
) -> tuple[str, Optional[uuid.UUID], Optional[str]]:
    """Return the spend bucket coordinates for a configured policy."""
    if policy.subject_type in ACCOUNT_LEVEL_SUBJECT_TYPES:
        return ("account", None, policy.model_alias)
    if policy.subject_type == "ai_model":
        # Model-scoped policies aggregate spend via the model_alias bucket.
        return ("account", None, policy.model_alias)
    return (policy.subject_type, policy.subject_id, policy.model_alias)


def budget_crossing(
    policy: Any, spent: float, start: Optional[datetime]
) -> tuple[str, float] | None:
    """Identify one current Inbox event from the atomic spend rollup.

    A stop supersedes a warning. A dismissal lasts until the period or the
    actual threshold changes. Two writers cannot create two events for the
    same rollup because the event is projected from the unique bucket.
    """
    for level, amount in (
        ("hard", policy.hard_limit_usd),
        ("soft", policy.soft_limit_usd),
    ):
        if amount is not None and spent >= amount:
            return f"{level}:{start}:{float(amount)}", float(amount)
    return None


def get_period_start(ts: datetime, period: BudgetPeriod) -> Optional[datetime]:
    """Return the inclusive start of the budget period containing ``ts``.

    Args:
        ts: Timestamp to truncate.
        period: Budget period granularity.

    Returns:
        Period start aligned to the period boundary, or ``None`` for
        :data:`BudgetPeriod.all_time`.
    """
    if period == BudgetPeriod.hourly:
        return ts.replace(minute=0, second=0, microsecond=0)
    elif period == BudgetPeriod.daily:
        return ts.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == BudgetPeriod.weekly:
        # Monday is 0, Sunday is 6. Subtracting weekday() gets us back to Monday.
        dt = ts - timedelta(days=ts.weekday())
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == BudgetPeriod.monthly:
        return ts.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elif period == BudgetPeriod.yearly:
        return ts.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:  # BudgetPeriod.all_time
        return None


def get_period_end(ts: datetime, period: BudgetPeriod) -> Optional[datetime]:
    """Return the exclusive end of the budget period containing ``ts``.

    Args:
        ts: Timestamp whose period end should be computed.
        period: Budget period granularity.

    Returns:
        Period end (start of the next period), or ``None`` when the period
        is :data:`BudgetPeriod.all_time`.
    """
    start = get_period_start(ts, period)
    if start is None:
        return None
    from dateutil.relativedelta import relativedelta

    if period == BudgetPeriod.hourly:
        return start + relativedelta(hours=1)
    elif period == BudgetPeriod.daily:
        return start + relativedelta(days=1)
    elif period == BudgetPeriod.weekly:
        return start + relativedelta(weeks=1)
    elif period == BudgetPeriod.monthly:
        return start + relativedelta(months=1)
    elif period == BudgetPeriod.yearly:
        return start + relativedelta(years=1)
    return None


def record_spend_for_request(
    db: Session,
    account_id: uuid.UUID,
    subject_type: Optional[str],
    subject_id: Optional[str],
    model_alias: Optional[str],
    estimated_cost: float,
    timestamp: datetime,
    *,
    subject_scopes: Optional[Sequence[tuple[str, Optional[str]]]] = None,
    equivalent_cost: float = 0.0,
) -> None:
    """Record gateway spend into budget buckets without committing.

    Upserts spend for the account and each configured subject scope (API key,
    managed agent, etc.) across all :class:`BudgetPeriod` values and, when
    ``model_alias`` is set, both the model-specific and account-wide buckets.
    The caller commits this together with its usage fact, or rolls back both.

    Args:
        db: Database session.
        account_id: Owning account id.
        subject_type: Primary subject type for this request, if any.
        subject_id: Primary subject id for this request, if any.
        model_alias: Gateway model alias, when the spend is model-specific.
        estimated_cost: Estimated request cost in USD; non-positive values are
            ignored.
        timestamp: Request timestamp used to derive period boundaries.
        subject_scopes: Additional ``(subject_type, subject_id)`` pairs to
            record against (e.g. managed agent plus API key).
        equivalent_cost: What a call without a metered price would have cost
            at API prices, such as a subscription call. It reaches only the
            users' estimate buckets, together with ``estimated_cost``, in the
            same statement as the metered buckets. It is never spend.
    """
    # A cost read from a numeric column is a Decimal.
    estimated_cost = max(float(estimated_cost), 0.0)
    estimate = estimated_cost + max(equivalent_cost, 0.0)
    if estimate <= 0:
        return

    periods = list(BudgetPeriod)

    # Always record at account level.
    subjects: list[tuple[str, Optional[uuid.UUID]]] = [("account", None)]

    scope_candidates: list[tuple[str, Optional[str]]] = list(subject_scopes or [])
    if subject_type and subject_id:
        scope_candidates.append((subject_type, subject_id))

    seen_scopes: set[tuple[str, Optional[uuid.UUID]]] = set()
    for raw_subject_type, raw_subject_id in scope_candidates:
        normalized_type = normalize_budget_subject_type(raw_subject_type)
        parsed_id: Optional[uuid.UUID] = None
        if raw_subject_id:
            try:
                parsed_id = uuid.UUID(str(raw_subject_id))
            except ValueError:
                continue
        scope = (normalized_type, parsed_id)
        if scope in seen_scopes or normalized_type == "account":
            continue
        seen_scopes.add(scope)
        subjects.append(scope)

    model_aliases = [None]  # All models
    if model_alias:
        model_aliases.append(model_alias)

    scoped: list[tuple[Any, str, Optional[uuid.UUID], float]] = [
        (account_id, BUDGET_SUBJECT_USER_ESTIMATE, s_id, estimate)
        for s_type, s_id in subjects
        if s_type == "user" and s_id is not None
    ]
    if estimated_cost > 0:
        scoped += [
            (account_id, s_type, s_id, estimated_cost) for s_type, s_id in subjects
        ]
    # Other buckets that this spend also counts toward, such as an ancestor's
    # or a plugin subject's in this account (account hook H5). They go into the same batch, so the
    # caller's single commit or rollback covers them too.
    from preloop.plugins.account_hooks import get_budget_extension

    extension = get_budget_extension() if estimated_cost > 0 else None
    if extension is not None:
        seen_extra: set[tuple[str, str, Optional[uuid.UUID]]] = set()
        own_buckets = set(subjects)
        for extra_scope in (
            extension.extra_spend_scopes(
                db,
                account_id=account_id,
                subject_scopes=list(subjects),
                model_alias=model_alias,
            )
            or []
        ):
            # A malformed scope is a bug in the extension, not in the
            # request: it is skipped, so the request still records its own
            # spend, and logged, because the skipped bucket is under-counted.
            extra_id: Optional[uuid.UUID] = None
            if extra_scope.subject_id is not None:
                try:
                    extra_id = uuid.UUID(str(extra_scope.subject_id))
                except ValueError:
                    logger.warning(
                        "Ignoring extra spend scope with malformed subject id %r",
                        extra_scope.subject_id,
                    )
                    continue
            extra_key = (
                str(extra_scope.account_id),
                normalize_budget_subject_type(extra_scope.subject_type),
                extra_id,
            )
            # A bucket of the request's own account is allowed (a plugin
            # subject such as ``team``) unless it is one the request already
            # records, which would count the spend twice.
            if extra_key in seen_extra or (
                extra_key[0] == str(account_id)
                and (extra_key[1], extra_key[2]) in own_buckets
            ):
                continue
            seen_extra.add(extra_key)
            try:
                extra_account = uuid.UUID(extra_key[0])
            except ValueError:
                logger.warning(
                    "Ignoring extra spend scope with malformed account id %r",
                    extra_scope.account_id,
                )
                continue
            scoped.append((extra_account, extra_key[1], extra_id, estimated_cost))

    rows: list[dict[str, Any]] = []
    for row_account_id, s_type, s_id, amount in scoped:
        for m_alias in model_aliases:
            for p in periods:
                rows.append(
                    {
                        "id": uuid.uuid4(),
                        "account_id": row_account_id,
                        "subject_type": s_type,
                        "subject_id": s_id,
                        "model_alias": m_alias or "",
                        "period": p,
                        "period_start": get_period_start(timestamp, p),
                        "spend_usd": amount,
                    }
                )
    crud_budget_spend.upsert_spend_batch(db, rows=rows)


def record_imported_estimates(
    db: Session,
    *,
    account_id: uuid.UUID,
    user_id: uuid.UUID,
    usage: Sequence[tuple[datetime, Optional[str], float]],
) -> None:
    """Add usage observed outside the gateway to one user's estimate buckets.

    Imported usage never enters a metered bucket. Rows are summed per bucket
    first, so a large import writes each bucket once. Does not commit.

    Args:
        db: Database session.
        account_id: Owning account id.
        user_id: Owner of the agent the usage belongs to.
        usage: ``(timestamp, model, usd)`` per event; naive times are UTC.
    """
    totals: dict[tuple[str, BudgetPeriod, Optional[datetime]], float] = {}
    for timestamp, model_alias, amount in usage:
        if amount <= 0:
            continue
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        for alias in {"", model_alias or ""}:
            for period in BudgetPeriod:
                key = (alias, period, get_period_start(timestamp, period))
                totals[key] = totals.get(key, 0.0) + amount
    rows = [
        {
            "id": uuid.uuid4(),
            "account_id": account_id,
            "subject_type": BUDGET_SUBJECT_USER_ESTIMATE,
            "subject_id": user_id,
            "model_alias": alias,
            "period": period,
            "period_start": start,
            "spend_usd": amount,
        }
        for (alias, period, start), amount in sorted(
            totals.items(),
            key=lambda item: (item[0][0], item[0][1].value, str(item[0][2])),
        )
    ]
    for offset in range(0, len(rows), 1000):
        crud_budget_spend.upsert_spend_batch(db, rows=rows[offset : offset + 1000])
