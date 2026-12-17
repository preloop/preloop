"""Stored agent usage totals count unpriced requests (``agent_usage_unpriced``)."""

from __future__ import annotations

import importlib
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import text

from preloop.models.backfills import AGENT_USAGE_TOTALS_BATCH
from preloop.models.crud import crud_api_usage


def _log(
    db: Any, user: Any, principal: str, cost: Optional[float], **extra: Any
) -> Any:
    return crud_api_usage.log_gateway_request(
        db,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(user.id),
        account_id=str(user.account_id),
        model_alias="example/model",
        provider_name="example",
        prompt_tokens=extra.pop("prompt_tokens", 10),
        completion_tokens=extra.pop("completion_tokens", 5),
        total_tokens=extra.pop("total_tokens", 15),
        estimated_cost=cost,
        runtime_principal_type="codex",
        runtime_principal_id=principal,
        **extra,
    )


def _counters(db: Any, user: Any, principal: str) -> tuple[int, float, int]:
    row = db.execute(
        text(
            "SELECT COALESCE(SUM(unpriced_requests),0), "
            "COALESCE(SUM(estimated_cost),0), COALESCE(SUM(request_count),0) "
            "FROM agent_usage_total WHERE account_id=:a AND principal_id=:p"
        ),
        {"a": user.account_id, "p": principal},
    ).one()
    return int(row[0]), float(row[1]), int(row[2])


def test_ddl_rewrite_matches_every_site() -> None:
    """Every expected site of the original functions gains the counter."""
    module = importlib.import_module(
        "preloop.models.alembic.versions.agent_usage_unpriced"
    )
    ddl = module._counting_ddl()
    assert ddl.count("unpriced_requests") >= 12


def test_triggers_count_insert_reprice_and_delete(
    db_session: Any, test_user: Any
) -> None:
    """New, repriced and removed rows keep the counter exact."""
    principal = f"unpriced-{uuid4().hex[:8]}"
    _log(db_session, test_user, principal, 0.0)
    unpriced = _log(db_session, test_user, principal, None)
    _log(db_session, test_user, principal, None, cost_source="subscription")
    _log(
        db_session,
        test_user,
        principal,
        None,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
    )
    db_session.flush()
    assert _counters(db_session, test_user, principal) == (1, 0.0, 4)

    db_session.execute(
        text("UPDATE api_usage SET estimated_cost=0.25 WHERE id=:id"),
        {"id": unpriced.id},
    )
    db_session.flush()
    assert _counters(db_session, test_user, principal) == (0, 0.25, 4)

    db_session.execute(
        text("UPDATE api_usage SET estimated_cost=NULL WHERE id=:id"),
        {"id": unpriced.id},
    )
    assert _counters(db_session, test_user, principal) == (1, 0.0, 4)

    db_session.execute(text("DELETE FROM api_usage WHERE id=:id"), {"id": unpriced.id})
    assert _counters(db_session, test_user, principal) == (0, 0.0, 3)


def test_backfill_counts_unpriced_history(db_session: Any, test_user: Any) -> None:
    """The recount after the upgrade restores the counter from history."""
    principal = f"history-{uuid4().hex[:8]}"
    first = _log(db_session, test_user, principal, None)
    second = _log(db_session, test_user, principal, 0.5)
    db_session.flush()
    # Model history that predates the counters: uncounted rows, no totals.
    db_session.execute(
        text("DELETE FROM agent_usage_counted WHERE usage_id IN (:a, :b)"),
        {"a": first.id, "b": second.id},
    )
    db_session.execute(
        text("DELETE FROM agent_usage_total WHERE account_id=:a AND principal_id=:p"),
        {"a": test_user.account_id, "p": principal},
    )
    db_session.execute(
        text(
            "UPDATE agent_usage_backfill SET ready=false, last_usage_id=NULL "
            "WHERE name='agents'"
        )
    )
    while not db_session.execute(text(AGENT_USAGE_TOTALS_BATCH)).scalar_one():
        pass
    assert _counters(db_session, test_user, principal) == (1, 0.5, 2)


def test_uncounted_scope_stays_unknown_until_filled(
    db_session: Any, test_user: Any
) -> None:
    """A total from before the revision keeps its sums and reads as unknown.

    Triggers leave NULL alone (NULL plus a delta is NULL); the fill counts the
    scope once, then later writes add to the filled value.
    """
    from preloop.models.backfills import fill_unpriced_counts

    principal = f"legacy-{uuid4().hex[:8]}"
    _log(db_session, test_user, principal, None)
    _log(db_session, test_user, principal, 0.5)
    db_session.flush()
    db_session.execute(
        text(
            "UPDATE agent_usage_total SET unpriced_requests=NULL "
            "WHERE account_id=:a AND principal_id=:p"
        ),
        {"a": test_user.account_id, "p": principal},
    )
    _log(db_session, test_user, principal, None)
    db_session.flush()
    unknown = db_session.execute(
        text(
            "SELECT unpriced_requests, request_count, estimated_cost "
            "FROM agent_usage_total WHERE account_id=:a AND principal_id=:p"
        ),
        {"a": test_user.account_id, "p": principal},
    ).one()
    assert unknown[0] is None
    assert (unknown[1], float(unknown[2])) == (3, 0.5)

    _restart_fill(db_session)
    while not fill_unpriced_counts(db_session):
        pass
    assert _counters(db_session, test_user, principal) == (2, 0.5, 3)
    _log(db_session, test_user, principal, None)
    db_session.flush()
    assert _counters(db_session, test_user, principal) == (3, 0.5, 4)


def _restart_fill(db: Any) -> None:
    db.execute(
        text(
            "UPDATE agent_usage_backfill SET ready=false, last_usage_id=NULL "
            "WHERE name='agents_unpriced'"
        )
    )


def _null_scope(db: Any, user: Any, principal: str) -> None:
    db.execute(
        text(
            "UPDATE agent_usage_total SET unpriced_requests=NULL "
            "WHERE account_id=:a AND principal_id=:p"
        ),
        {"a": user.account_id, "p": principal},
    )


def test_fill_resumes_from_its_cursor_in_small_batches(
    db_session: Any, test_user: Any
) -> None:
    """Each call visits the next totals by id; filled rows are not revisited."""
    from preloop.models.crud.agent_usage_unpriced import fill_unpriced_counts

    principals = [f"cursor-{uuid4().hex[:8]}" for _ in range(3)]
    for principal in principals:
        _log(db_session, test_user, principal, None)
    db_session.flush()
    for principal in principals:
        _null_scope(db_session, test_user, principal)
    _restart_fill(db_session)
    cursors = []
    while not fill_unpriced_counts(db_session, batch=1):
        cursors.append(
            db_session.execute(
                text(
                    "SELECT last_usage_id FROM agent_usage_backfill "
                    "WHERE name='agents_unpriced'"
                )
            ).scalar_one()
        )
    assert cursors == sorted(cursors) and len(set(cursors)) == len(cursors)
    for principal in principals:
        assert _counters(db_session, test_user, principal)[0] == 1
    # Ready stays ready: a later pass does nothing.
    assert fill_unpriced_counts(db_session) is True


def test_anonymous_scope_stays_unknown(db_session: Any, test_user: Any) -> None:
    """Traffic with no session and no principal is not read by agent views."""
    from preloop.models.crud.agent_usage_unpriced import fill_unpriced_counts

    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        estimated_cost=None,
    )
    db_session.flush()
    where = (
        "account_id=:a AND principal_type IS NULL AND principal_id IS NULL "
        "AND session_id IS NULL"
    )
    db_session.execute(
        text(f"UPDATE agent_usage_total SET unpriced_requests=NULL WHERE {where}"),
        {"a": test_user.account_id},
    )
    _restart_fill(db_session)
    while not fill_unpriced_counts(db_session):
        pass
    value = db_session.execute(
        text(f"SELECT unpriced_requests FROM agent_usage_total WHERE {where}"),
        {"a": test_user.account_id},
    ).scalar_one()
    assert value is None


def test_reader_before_the_revision_reports_unknown_coverage(
    db_session: Any, test_user: Any
) -> None:
    """New code on a database without the column reads, and claims no zero."""
    from preloop.models.crud.managed_agent import (
        _usage_aggregates_for_principals,
        priced_cost,
    )

    principal = f"before-{uuid4().hex[:8]}"
    _log(db_session, test_user, principal, 0.0)
    db_session.flush()
    db_session.execute(
        text("DELETE FROM agent_usage_backfill WHERE name='agents_unpriced'")
    )
    db_session.execute(
        text("ALTER TABLE agent_usage_total DROP COLUMN unpriced_requests")
    )
    db_session.execute(
        text("UPDATE agent_usage_backfill SET ready=true WHERE name='agents'")
    )
    aggregates = _usage_aggregates_for_principals(
        db_session,
        account_id=str(test_user.account_id),
        principals=[("codex", principal)],
        use_stored_totals=True,
    )
    aggregate = aggregates[("codex", principal)]
    assert aggregate["total_requests"] == 1
    assert aggregate["unpriced_requests"] is None
    assert priced_cost(aggregate) is None
