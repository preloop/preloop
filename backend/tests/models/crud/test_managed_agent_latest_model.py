"""An agent's latest model is a model the agent itself called.

Preloop's own calls (session summaries, titles, governance reviews) are
recorded under the agent's principal and session, but they run on the model
Preloop picks for them, usually the account's built-in model. A Claude Code
agent on its Anthropic subscription read as using that built-in model on the
console whenever a session summary was its newest gateway row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage, crud_managed_agent

NOW = datetime.now(UTC).replace(tzinfo=None)


def _set_backfill_ready(db: Session, ready: bool) -> None:
    state = db.get(models.AgentUsageBackfill, "agents")
    if state is None:
        state = models.AgentUsageBackfill(id="agents")
        db.add(state)
    state.ready = ready
    db.flush()


def _call(
    db: Session,
    user: Any,
    *,
    session: models.RuntimeSession,
    principal_id: str,
    model_alias: str,
    provider: str,
    minutes_ago: float,
    purpose: Optional[str] = None,
) -> None:
    row = crud_api_usage.log_gateway_request(
        db,
        endpoint="/anthropic/v1/messages",
        method="POST",
        status_code=200,
        duration=0.1,
        account_id=str(user.account_id),
        runtime_session_id=str(session.id),
        model_alias=model_alias,
        provider_name=provider,
        prompt_tokens=100,
        completion_tokens=10,
        total_tokens=110,
        estimated_cost=0.0,
        runtime_principal_type="claude_code",
        runtime_principal_id=principal_id,
        meta_data={"purpose": purpose} if purpose else None,
    )
    row.timestamp = NOW - timedelta(minutes=minutes_ago)
    db.flush()


def _agent_with_trailing_summary(
    db: Session, user: Any, *, own_calls: bool = True
) -> models.ManagedAgent:
    base = f"claude-code-{uuid4().hex[:12]}"
    session = models.RuntimeSession(
        account_id=user.account_id,
        session_source_type="claude_code",
        session_source_id=base,
        runtime_principal_type="claude_code",
        runtime_principal_id=base,
        started_at=NOW - timedelta(hours=1),
        last_activity_at=NOW,
    )
    db.add(session)
    db.flush()
    agent = models.ManagedAgent(
        id=uuid4(),
        account_id=user.account_id,
        runtime_session_id=session.id,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=base,
        display_name="Claude Code",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=NOW,
        last_seen_at=NOW,
    )
    db.add(agent)
    db.flush()
    if own_calls:
        _call(
            db,
            user,
            session=session,
            principal_id=base,
            model_alias="anthropic/claude-opus-5-5",
            provider="anthropic",
            minutes_ago=5,
        )
    # Preloop summarises the session right after the agent's turn, on the
    # account's built-in model: this is the newest row for the agent.
    _call(
        db,
        user,
        session=session,
        principal_id=base,
        model_alias="builtin/hosted-flash",
        provider="builtin-provider",
        minutes_ago=4,
        purpose="session_summary",
    )
    return agent


def _reads(db: Session, user: Any, agent: models.ManagedAgent) -> list[Any]:
    account_id = str(user.account_id)
    listed = next(
        item
        for item in crud_managed_agent.list_for_account(
            db, account_id=account_id, status="all", limit=100
        )["items"]
        if str(item["id"]) == str(agent.id)
    )
    summary = crud_managed_agent.get_summary_for_account(
        db, account_id=account_id, agent_id=str(agent.id)
    )
    identity = crud_managed_agent.get_summary_for_account(
        db, account_id=account_id, agent_id=str(agent.id), include_usage=False
    )
    aggregate = crud_managed_agent.get_usage_aggregate_for_account(
        db, account_id=account_id, agent_id=str(agent.id)
    )
    return [listed, summary, identity, aggregate]


@pytest.mark.parametrize("stored", [False, True], ids=["live", "stored"])
def test_a_session_summary_is_not_the_agents_latest_model(
    db_session: Session, test_user: Any, stored: bool
) -> None:
    """The newest row is Preloop's summary; the agent's model is still shown."""
    _set_backfill_ready(db_session, stored)
    agent = _agent_with_trailing_summary(db_session, test_user)

    for read in _reads(db_session, test_user, agent):
        assert read["latest_model_alias"] == "anthropic/claude-opus-5-5"
        assert read["latest_provider_name"] == "anthropic"


@pytest.mark.parametrize("stored", [False, True], ids=["live", "stored"])
def test_an_agent_with_only_preloop_calls_has_no_latest_model(
    db_session: Session, test_user: Any, stored: bool
) -> None:
    """Preloop's model never stands in for an agent that made no call itself."""
    _set_backfill_ready(db_session, stored)
    agent = _agent_with_trailing_summary(db_session, test_user, own_calls=False)

    for read in _reads(db_session, test_user, agent):
        assert read["latest_model_alias"] is None
        assert read["latest_provider_name"] is None


@pytest.mark.parametrize("stored", [False, True], ids=["live", "stored"])
def test_every_read_picks_the_newest_own_call_across_scopes(
    db_session: Session, test_user: Any, stored: bool
) -> None:
    """A newer own call in a per-run session beats an older principal call.

    The principal's newest row of any purpose is a summary, the session's own
    call is newer than the principal's own call: list, detail, identity and
    aggregate all report the session call's model.
    """
    _set_backfill_ready(db_session, stored)
    agent = _agent_with_trailing_summary(db_session, test_user)
    run = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=f"{agent.session_source_id}:run-1",
        runtime_principal_type="claude_code",
        runtime_principal_id=f"{agent.session_source_id}:run-1",
        started_at=NOW - timedelta(hours=1),
        last_activity_at=NOW,
    )
    db_session.add(run)
    db_session.flush()
    _call(
        db_session,
        test_user,
        session=run,
        principal_id=f"{agent.session_source_id}:run-1",
        model_alias="anthropic/claude-sonnet-5-5",
        provider="anthropic",
        minutes_ago=4.5,
    )

    for read in _reads(db_session, test_user, agent):
        assert read["latest_model_alias"] == "anthropic/claude-sonnet-5-5"


@pytest.mark.parametrize("stored", [False, True], ids=["live", "stored"])
def test_list_reads_latest_models_in_fixed_statements(
    db_session: Session, test_user: Any, stored: bool
) -> None:
    """Agents whose newest row is internal cost no statement per agent."""
    from sqlalchemy import event

    _set_backfill_ready(db_session, stored)

    def usage_reads(agent_count: int) -> int:
        for _ in range(agent_count):
            _agent_with_trailing_summary(db_session, test_user)
        statements: list[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
            statements.append(statement)

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            items = crud_managed_agent.list_for_account(
                db_session,
                account_id=str(test_user.account_id),
                status="all",
                limit=None,
            )["items"]
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert all(
            item["latest_model_alias"] == "anthropic/claude-opus-5-5" for item in items
        )
        return sum("api_usage" in statement for statement in statements)

    assert usage_reads(1) == usage_reads(5)


def test_latest_session_scan_is_batched_by_owner() -> None:
    """Long-lived agents must not repeat a timestamp scan for each run."""
    from unittest.mock import Mock
    from sqlalchemy.dialects import postgresql

    from preloop.models.crud.managed_agent import (
        _AgentSessionOwnership,
        _latest_agent_models,
    )
    from preloop.models.gateway_usage import AGENT_GATEWAY_INDEX_PREDICATE

    db = Mock(spec=Session)
    db.execute.return_value = []
    principal = ("claude_code", "owner")
    _latest_agent_models(
        db,
        account_id=str(uuid4()),
        principals=[principal],
        ownership=_AgentSessionOwnership(
            sessions_by_principal={principal: [uuid4() for _ in range(500)]},
            known_principals=[principal],
        ),
        principal_rows={},
    )
    db.execute.assert_called_once()

    sql = str(db.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    assert "api_usage.runtime_session_id = model_owned_sessions.owned_session_id" in sql
    assert "api_usage.timestamp >= coalesce(model_owned_sessions.cutoff," in sql
    assert sql.index("OFFSET 0") < sql.index("WITH TIES")
    assert (
        "DISTINCT ON (model_owned_sessions.owner_type, model_owned_sessions.owner_id)"
        in sql
    )
    assert AGENT_GATEWAY_INDEX_PREDICATE in sql


def test_latest_session_scan_keeps_each_owners_cutoff(
    db_session: Session, test_user: Any
) -> None:
    """One owner has no direct call. Its older session still wins for it alone."""
    from preloop.models.crud.managed_agent import (
        _AgentSessionOwnership,
        _latest_agent_models,
    )

    first = _agent_with_trailing_summary(db_session, test_user)
    second = _agent_with_trailing_summary(db_session, test_user, own_calls=False)
    direct = ("claude_code", first.session_source_id)
    indirect = ("claude_code", second.session_source_id)
    for agent in (first, second):
        session = db_session.get(models.RuntimeSession, agent.runtime_session_id)
        assert session is not None
        for minutes, purpose in ((10, None), (6, "session_summary")):
            _call(
                db_session,
                test_user,
                session=session,
                principal_id=f"{agent.session_source_id}:run",
                model_alias="older" if not purpose else "internal",
                provider="synthetic",
                minutes_ago=minutes,
                purpose=purpose,
            )
    result = _latest_agent_models(
        db_session,
        account_id=str(test_user.account_id),
        principals=[direct, indirect],
        ownership=_AgentSessionOwnership(
            sessions_by_principal={
                direct: [first.runtime_session_id],
                indirect: [second.runtime_session_id],
            },
            known_principals=[direct, indirect],
        ),
    )
    assert result[direct] == ("anthropic/claude-opus-5-5", "anthropic")
    assert result[indirect] == ("older", "synthetic")


@pytest.mark.parametrize("stored", [True, False])
def test_an_agent_without_an_identity_still_lists_its_sessions(
    db_session: Session, test_user: Any, stored: bool
) -> None:
    """No agent of the account has a name to leave out, so nothing is left out."""
    from preloop.models.crud.managed_agent import _last_owned_session_requests

    agent = _agent_with_trailing_summary(db_session, test_user)
    agent.session_source_id = ""
    _set_backfill_ready(db_session, stored)

    newest = _last_owned_session_requests(
        db_session,
        account_id=str(test_user.account_id),
        principals=[(agent.session_source_type, "")],
        use_stored_totals=stored,
    )

    assert list(newest) == [(agent.session_source_type, "")]
