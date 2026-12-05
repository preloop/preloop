"""Report time spent red from observed default-branch transitions."""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import default_branch_ci
from preloop.models.db.session import get_session_factory

from .ledger import MAX_HISTORY


def record_observations(observations: Sequence[default_branch_ci.Observation]) -> None:
    """Record the samples independently of the execution's transaction."""
    with get_session_factory()() as db:
        # Acquire repository locks in the same order across flows.
        for sample in sorted(
            observations,
            key=lambda row: (row.tracker_id, row.repository.casefold(), row.at),
        ):
            default_branch_ci.record(db, sample, keep=MAX_HISTORY)
        db.commit()


def red_time(
    db: Session, *, tracker_id: UUID, repository: str, start: datetime, end: datetime
) -> dict[str, int | str | None]:
    """Return seconds red only when the whole report window is covered.

    Args:
        db: Session used to read the retained history.
        tracker_id: Account-scoped tracker serving the repository.
        repository: Synced repository path.
        start: Inclusive report start.
        end: Report end and time of the collector's observation.

    Returns:
        Duration and the beginning of the continuous known suffix of the window.
    """
    rows = default_branch_ci.window(
        db, tracker_id=tracker_id, repository=repository, start=start, end=end
    )
    return _measure(rows, start, end)


def _measure(
    rows: Sequence[models.DefaultBranchCiTransition], start: datetime, end: datetime
) -> dict[str, int | str | None]:
    """Carry observed states forward and suppress totals across unknown intervals."""
    covered_from = None
    red_seconds = 0.0
    for index, row in enumerate(rows):
        if row.state not in ("failing", "passing"):
            covered_from = None
            continue
        interval_start = max(start, row.observed_at)
        if covered_from is None:
            covered_from = interval_start
        if row.state == "failing":
            interval_end = rows[index + 1].observed_at if index + 1 < len(rows) else end
            red_seconds += (interval_end - interval_start).total_seconds()
    if rows and rows[-1].confirmed_at < end:
        covered_from = None
    return {
        "seconds": int(red_seconds) if covered_from == start else None,
        "covered_from": covered_from.astimezone(UTC).isoformat()
        if covered_from
        else None,
    }
