"""Sparse operational history. Only observed counts occupy a bucket."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.overview_pulse import Window, naive_utc


def observe(
    db: Session,
    account: UUID,
    scope: str,
    metric: str,
    at: datetime,
    window: Window,
    value: int,
) -> list[int | None] | None:
    """Replace older observations in the same bucket and read comparable ones.

    Args:
        db: Request session.
        account: Effective account.
        scope: Digest of membership, permissions, period and coverage.
        metric: Server-defined measure, including the inventory tab when applicable.
        at: Server observation time.
        window: UTC range of the chart.
        value: Measured count, including zero.

    Returns:
        Sparse values, or no series until two different buckets were observed.
    """
    sample = models.BriefingSnapshot
    at = naive_utc(at)
    index = window.index(at)
    if index is None or at < window.since:
        return None
    statement = insert(sample).values(
        account_id=account,
        scope=scope,
        metric=metric,
        bucket=window.starts[index],
        observed_at=at,
        value=value,
    )
    db.execute(
        statement.on_conflict_do_update(
            constraint="uq_briefing_sample",
            set_={"observed_at": at, "value": value, "updated_at": at},
            where=sample.observed_at < at,
        )
    )
    rows = db.execute(
        select(sample.bucket, sample.value).where(
            sample.account_id == account,
            sample.scope == scope,
            sample.metric == metric,
            sample.bucket >= window.starts[0],
            sample.bucket < window.until,
            sample.observed_at >= window.since,
            sample.observed_at <= at,
        )
    ).all()
    if len(rows) < 2:
        return None
    values = {row.bucket: row.value for row in rows}
    return [values.get(start) for start in window.starts]
