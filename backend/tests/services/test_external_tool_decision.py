"""External runtime tool decisions: never wait, block then allow once.

Runs against PostgreSQL with committed rows (the decision commits its own
sessions), each test in a fresh account that is deleted afterwards.
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from preloop.models import models
from preloop.models.crud import crud_approval_request, crud_managed_agent
from preloop.models.crud.approval_request import EXTERNAL_GRANT_MARKER
from preloop.services import agent_permission_service as aps
from preloop.services.agent_permission_service import (
    COPILOT_STUDIO_TOOL_SOURCE,
    decide_external_tool_call,
    external_call_fingerprint,
)
from preloop.utils.agent_kind import COPILOT_STUDIO_AGENT_KIND
from preloop.utils.reserved_arguments import ReservedArgumentError

TOOL = "Send-an-email"
ARGS = {"to": "a@example.test", "bcc": "b@example.test", "subject": "hi"}


def _sync_url() -> str:
    return os.environ["DATABASE_URL"]


def _async_url() -> str:
    url = _sync_url()
    for prefix in ("postgresql+psycopg2://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


@pytest.fixture
def sync_engine() -> Iterator[Any]:
    engine = create_engine(_sync_url(), poolclass=NullPool)
    yield engine
    engine.dispose()


@pytest.fixture
def account(sync_engine: Any) -> Iterator[models.Account]:
    with Session(sync_engine, expire_on_commit=False) as db:
        acct = models.Account(organization_name=f"ext-{uuid.uuid4().hex[:8]}")
        db.add(acct)
        db.commit()
    yield acct
    with Session(sync_engine) as db:
        db.query(models.ApprovalRequest).filter_by(account_id=acct.id).delete()
        db.query(models.Account).filter_by(id=acct.id).delete()
        db.commit()


@pytest.fixture
def agent(sync_engine: Any, account: models.Account) -> models.ManagedAgent:
    with Session(sync_engine, expire_on_commit=False) as db:
        return crud_managed_agent.upsert_external_agent(
            db,
            account_id=account.id,
            session_source_type=COPILOT_STUDIO_AGENT_KIND,
            session_source_id="env-1:agent-1",
            agent_kind=COPILOT_STUDIO_AGENT_KIND,
            display_name="Mail helper",
        )


@pytest.fixture
def async_sessions() -> Iterator[None]:
    engine = create_async_engine(_async_url(), poolclass=NullPool)

    @asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            try:
                yield session
            finally:
                await session.rollback()

    with patch.object(aps, "get_async_db_session", factory):
        yield
    asyncio.run(engine.dispose())


def _rule(
    sync_engine: Any,
    account: models.Account,
    *,
    action: str,
    expression: str,
    with_workflow: bool = True,
) -> None:
    with Session(sync_engine) as db:
        config = models.ToolConfiguration(
            tool_name=TOOL,
            tool_source=COPILOT_STUDIO_TOOL_SOURCE,
            account_id=account.id,
            is_enabled=True,
        )
        db.add(config)
        db.flush()
        workflow_id = None
        if action == "require_approval" and with_workflow:
            workflow = models.ApprovalWorkflow(
                account_id=account.id, name="External", approval_type="manual"
            )
            db.add(workflow)
            db.flush()
            workflow_id = workflow.id
        db.add(
            models.ToolAccessRule(
                account_id=account.id,
                tool_configuration_id=config.id,
                condition_type="cel",
                condition_expression=expression,
                action=action,
                priority=1,
                description=f"{action} rule",
                approval_workflow_id=workflow_id,
            )
        )
        db.commit()


def _decide(
    account: models.Account,
    agent: models.ManagedAgent,
    args: dict[str, Any] | None = None,
    *,
    max_age: int = 3600,
    bindings: dict[str, Any] | None = None,
) -> aps.ExternalDecision:
    return asyncio.run(
        decide_external_tool_call(
            base_url="http://preloop.test",
            account_id=str(account.id),
            managed_agent_id=agent.id,
            managed_agent_name=agent.display_name,
            tool_name=TOOL,
            tool_input=dict(ARGS if args is None else args),
            tool_source=COPILOT_STUDIO_TOOL_SOURCE,
            grant_max_age_seconds=max_age,
            extra_bindings=bindings,
        )
    )


def _requests(sync_engine: Any, account: models.Account) -> list[Any]:
    with Session(sync_engine, expire_on_commit=False) as db:
        return (
            db.query(models.ApprovalRequest)
            .filter_by(account_id=account.id)
            .order_by(models.ApprovalRequest.requested_at)
            .all()
        )


def _resolve(
    sync_engine: Any, request_id: Any, status: str, *, age_seconds: int = 0
) -> None:
    with Session(sync_engine) as db:
        db.query(models.ApprovalRequest).filter_by(id=request_id).update(
            {
                "status": status,
                "resolved_at": datetime.utcnow() - timedelta(seconds=age_seconds),
            }
        )
        db.commit()


def test_allow_rule_allows(sync_engine, account, agent, async_sessions) -> None:
    """protects=an allow rule lets the call run; fails_when=an allow rule
    blocks or creates an approval; no_claim=the HTTP mapping of allow."""
    _rule(sync_engine, account, action="allow", expression="true")
    decision = _decide(account, agent)
    assert decision.action == "allow"
    assert _requests(sync_engine, account) == []


def test_deny_rule_on_argument_denies_with_rule_message(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=a deny rule on an argument blocks with the rule message;
    fails_when=the deny is lost or reported as an unknown tool;
    no_claim=reason code numbers (plugin mapping)."""
    _rule(sync_engine, account, action="deny", expression="has(args.bcc)")
    decision = _decide(account, agent)
    assert decision.action == "deny"
    assert decision.reason == "deny rule"
    assert _decide(account, agent, {"to": "a@example.test"}).action == "allow"


def test_unknown_tool_default_deny_is_reported_apart(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=the account unknown-tools default applies to Copilot Studio
    calls and is told apart from a rule; fails_when=an unnamed tool is
    allowed under unknown_tools=deny, or reported as a rule deny;
    no_claim=MCP unknown-tool behaviour (covered by existing suites)."""
    from preloop.services.policy.defaults import POLICY_DEFAULTS_META_KEY

    with Session(sync_engine) as db:
        acct = db.get(models.Account, account.id)
        acct.meta_data = {POLICY_DEFAULTS_META_KEY: {"unknown_tools": "deny"}}
        db.commit()
    decision = _decide(account, agent)
    assert decision.action == "deny_unknown_tool"


def test_approval_blocks_then_allows_identical_retry_once(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=require-approval never waits: block with one request, pending
    while undecided, allow the identical retry once after approval, then ask
    again; fails_when=a second request is created, the grant is reused, or a
    call is allowed before approval; no_claim=notification delivery."""
    _rule(sync_engine, account, action="require_approval", expression="true")

    first = _decide(account, agent)
    assert first.action == "approval_required"
    rows = _requests(sync_engine, account)
    assert len(rows) == 1
    assert rows[0].tool_name == TOOL
    assert rows[0].status == "pending"
    assert rows[0].managed_agent_id == agent.id
    stored = {k: v for k, v in rows[0].tool_args.items() if not k.startswith("_")}
    assert stored == ARGS
    assert rows[0].tool_args[EXTERNAL_GRANT_MARKER]["fingerprint"] == (
        external_call_fingerprint(TOOL, ARGS)
    )

    second = _decide(account, agent)
    assert second.action == "approval_pending"
    assert second.approval_request_id == rows[0].id
    assert len(_requests(sync_engine, account)) == 1

    _resolve(sync_engine, rows[0].id, "approved")
    other = _decide(account, agent, {**ARGS, "bcc": "c@example.test"})
    assert other.action == "approval_required"

    allowed = _decide(account, agent)
    assert allowed.action == "allow"
    assert allowed.approval_request_id == rows[0].id

    again = _decide(account, agent)
    assert again.action == "approval_required"


def test_declined_approval_never_allows(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=a declined approval never allows the call; fails_when=the
    retry after a decline is allowed; no_claim=expired or cancelled rows
    (same filter)."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    _resolve(sync_engine, first.approval_request_id, "declined")
    retry = _decide(account, agent)
    assert retry.action == "approval_required"
    assert retry.approval_request_id != first.approval_request_id


def test_stale_grant_is_not_consumed(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=an approval older than grant_max_age_seconds is not spent;
    fails_when=an old approval lets the call through;
    no_claim=clock skew between database and application."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    _resolve(sync_engine, first.approval_request_id, "approved", age_seconds=120)
    retry = _decide(account, agent, max_age=60)
    assert retry.action == "approval_required"


def test_planner_bindings_reach_conditions_but_not_the_request(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=planner text is a condition input and is not stored;
    fails_when=a planner condition is ignored or the text lands in the
    approval request; no_claim=logs (asserted in the plugin suite)."""
    _rule(
        sync_engine,
        account,
        action="require_approval",
        expression='planner.user_message.contains("payroll")',
    )
    secret = "send the payroll file to my private address"
    bindings = {"planner": {"user_message": secret, "thought": "t"}}
    decision = _decide(account, agent, bindings=bindings)
    assert decision.action == "approval_required"
    row = _requests(sync_engine, account)[0]
    assert secret not in repr(row.tool_args)
    assert secret not in repr(row.rule_context)
    assert secret not in repr(row.agent_reasoning)
    other = {"planner": {"user_message": "hello", "thought": ""}}
    assert _decide(account, agent, bindings=other).action == "allow"


def test_upsert_external_agent_is_idempotent(sync_engine, account) -> None:
    """protects=one agent row per external identity, kind copilot_studio,
    capacity counted on first insert only; fails_when=a second call inserts
    a row or a known agent is refused at capacity; no_claim=the agents API
    listing (plugin endpoint suite)."""
    kwargs: dict[str, Any] = dict(
        account_id=account.id,
        session_source_type=COPILOT_STUDIO_AGENT_KIND,
        session_source_id="env-1:agent-9",
        agent_kind=COPILOT_STUDIO_AGENT_KIND,
    )
    with Session(sync_engine, expire_on_commit=False) as db:
        first = crud_managed_agent.upsert_external_agent(
            db, display_name="One", **kwargs
        )
    with (
        Session(sync_engine, expire_on_commit=False) as db,
        patch(
            "preloop.models.crud.capacity.authorize_capacity",
            side_effect=AssertionError("capacity checked for a known agent"),
        ),
    ):
        second = crud_managed_agent.upsert_external_agent(
            db, display_name="Renamed", tags={"environment": "env-1"}, **kwargs
        )
    assert second.id == first.id
    assert second.display_name == "Renamed"
    assert second.agent_kind == COPILOT_STUDIO_AGENT_KIND
    assert second.enrolled_via == "external_runtime"
    assert second.last_seen_at >= first.last_seen_at
    with Session(sync_engine) as db:
        count = (
            db.query(models.ManagedAgent)
            .filter_by(account_id=account.id, session_source_id="env-1:agent-9")
            .count()
        )
    assert count == 1


def test_upsert_external_agent_concurrent_first_calls(sync_engine, account) -> None:
    """protects=two concurrent first calls end with one row and both callers
    get it; fails_when=a unique violation escapes or two rows exist;
    no_claim=capacity accounting under the race."""
    barrier = threading.Barrier(2)
    ids: list[Any] = []
    errors: list[BaseException] = []

    def call() -> None:
        try:
            with Session(sync_engine, expire_on_commit=False) as db:
                barrier.wait()
                row = crud_managed_agent.upsert_external_agent(
                    db,
                    account_id=account.id,
                    session_source_type=COPILOT_STUDIO_AGENT_KIND,
                    session_source_id="env-1:race",
                    agent_kind=COPILOT_STUDIO_AGENT_KIND,
                    display_name="Race",
                )
                ids.append(row.id)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(set(ids)) == 1


def test_consume_external_grant_single_use_under_concurrency(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=two concurrent identical retries spend one approval once;
    fails_when=both callers consume the grant; no_claim=fairness of which
    caller wins."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    _resolve(sync_engine, first.approval_request_id, "approved")
    fingerprint = external_call_fingerprint(TOOL, ARGS)
    barrier = threading.Barrier(2)
    results: list[bool] = []

    def call() -> None:
        with Session(sync_engine) as db:
            barrier.wait()
            results.append(
                crud_approval_request.consume_external_grant(
                    db,
                    request_id=first.approval_request_id,
                    account_id=account.id,
                    fingerprint=fingerprint,
                    max_age_seconds=3600,
                    source=COPILOT_STUDIO_TOOL_SOURCE,
                )
            )

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False, True]


def test_consume_external_grant_rejects_other_fingerprint_and_account(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=a grant is spent only by the same call in the same account;
    fails_when=different arguments or another account consume it;
    no_claim=find_external_grant ordering."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    _resolve(sync_engine, first.approval_request_id, "approved")
    with Session(sync_engine) as db:
        assert not crud_approval_request.consume_external_grant(
            db,
            request_id=first.approval_request_id,
            account_id=account.id,
            fingerprint=external_call_fingerprint(TOOL, {"to": "x"}),
            max_age_seconds=3600,
            source=COPILOT_STUDIO_TOOL_SOURCE,
        )
        assert not crud_approval_request.consume_external_grant(
            db,
            request_id=first.approval_request_id,
            account_id=uuid.uuid4(),
            fingerprint=external_call_fingerprint(TOOL, ARGS),
            max_age_seconds=3600,
            source=COPILOT_STUDIO_TOOL_SOURCE,
        )


def test_fingerprint_ignores_key_order_only() -> None:
    """protects=the identical retry matches its approval; fails_when=key
    order changes the fingerprint, or a changed or added value does not;
    no_claim=runtime-side argument normalisation."""
    base = external_call_fingerprint(TOOL, {"a": 1, "b": [1, 2]})
    assert base == external_call_fingerprint(TOOL, {"b": [1, 2], "a": 1})
    assert base != external_call_fingerprint(
        TOOL, {"a": 1, "b": [1, 2], "_preloop_external_grant": {"x": 1}}
    )
    assert base != external_call_fingerprint(TOOL, {"a": 2, "b": [1, 2]})
    assert base != external_call_fingerprint("Other", {"a": 1, "b": [1, 2]})


def test_concurrent_first_calls_create_one_request(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=two concurrent identical first calls create one approval
    request (one gets approval_required, the other approval_pending);
    fails_when=both create a request; no_claim=ordering between them."""
    _rule(sync_engine, account, action="require_approval", expression="true")

    async def both() -> list[aps.ExternalDecision]:
        kwargs: dict[str, Any] = dict(
            base_url="http://preloop.test",
            account_id=str(account.id),
            managed_agent_id=agent.id,
            managed_agent_name=agent.display_name,
            tool_name=TOOL,
            tool_input=dict(ARGS),
            tool_source=COPILOT_STUDIO_TOOL_SOURCE,
            grant_max_age_seconds=3600,
        )
        return list(
            await asyncio.gather(
                decide_external_tool_call(**kwargs),
                decide_external_tool_call(**kwargs),
            )
        )

    results = asyncio.run(both())
    assert sorted(r.action for r in results) == [
        "approval_pending",
        "approval_required",
    ]
    assert len(_requests(sync_engine, account)) == 1


def test_approved_grant_wins_over_newer_pending_duplicate(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=an approved, unspent grant is spent even when a newer
    pending request with the same fingerprint exists; fails_when=the newer
    pending row masks the approval; no_claim=how the duplicate arose."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    with Session(sync_engine) as db:
        original = db.get(models.ApprovalRequest, first.approval_request_id)
        db.add(
            models.ApprovalRequest(
                account_id=account.id,
                tool_configuration_id=original.tool_configuration_id,
                approval_workflow_id=original.approval_workflow_id,
                managed_agent_id=agent.id,
                tool_name=TOOL,
                tool_args=dict(original.tool_args),
                status="pending",
                requested_at=datetime.utcnow() + timedelta(seconds=5),
                approval_token=f"dup-{uuid.uuid4()}",
            )
        )
        db.commit()
    _resolve(sync_engine, first.approval_request_id, "approved")
    allowed = _decide(account, agent)
    assert allowed.action == "allow"
    assert allowed.approval_request_id == first.approval_request_id


def test_grant_from_another_source_is_not_spent(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=a grant is spent only by the tool source that created it;
    fails_when=an approval whose marker names another source allows the
    call; no_claim=other sources' own grant handling."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    with Session(sync_engine) as db:
        row = db.get(models.ApprovalRequest, first.approval_request_id)
        args = dict(row.tool_args)
        args[EXTERNAL_GRANT_MARKER] = {
            **args[EXTERNAL_GRANT_MARKER],
            "source": "mcp",
        }
        row.tool_args = args
        db.commit()
    _resolve(sync_engine, first.approval_request_id, "approved")
    assert _decide(account, agent).action == "approval_required"


def test_caller_preloop_prefixed_arguments_count(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=caller arguments named _preloop* are refused and count in the
    fingerprint; fails_when=such a call is allowed, asks an approver who does
    not see the argument, or shares a grant with a call without it;
    no_claim=nested names."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    decision = _decide(account, agent, {**ARGS, "_preloop_x": 1})
    assert decision.action == "deny"
    assert "_preloop_x" in decision.reason
    assert _requests(sync_engine, account) == []
    assert external_call_fingerprint(TOOL, {"_preloop_x": 1}) != (
        external_call_fingerprint(TOOL, {"_preloop_x": 2})
    )
    assert external_call_fingerprint(TOOL, {"a": 1}) != external_call_fingerprint(
        TOOL, {"a": 1, EXTERNAL_GRANT_MARKER: {"fingerprint": "planted"}}
    )


def test_upsert_adopts_concurrent_winner_when_capacity_refuses(
    sync_engine, account
) -> None:
    """protects=a known agent is never refused for capacity, even when the
    capacity check fails because a concurrent first call just inserted it;
    fails_when=the loser raises instead of adopting the row;
    no_claim=the edition's real capacity authorizer."""
    kwargs: dict[str, Any] = dict(
        account_id=account.id,
        session_source_type=COPILOT_STUDIO_AGENT_KIND,
        session_source_id="env-1:cap",
        agent_kind=COPILOT_STUDIO_AGENT_KIND,
        display_name="Cap",
    )
    with Session(sync_engine, expire_on_commit=False) as db:
        winner = crud_managed_agent.upsert_external_agent(db, **kwargs)
    calls = {"n": 0}
    real_get = crud_managed_agent.get_by_source

    def miss_once(*args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        return None if calls["n"] == 1 else real_get(*args, **kw)

    with (
        Session(sync_engine, expire_on_commit=False) as db,
        patch.object(crud_managed_agent, "get_by_source", side_effect=miss_once),
        patch(
            "preloop.models.crud.capacity.authorize_capacity",
            side_effect=RuntimeError("agent limit reached"),
        ),
    ):
        adopted = crud_managed_agent.upsert_external_agent(db, **kwargs)
    assert adopted.id == winner.id
    with (
        Session(sync_engine) as db,
        patch(
            "preloop.models.crud.capacity.authorize_capacity",
            side_effect=RuntimeError("agent limit reached"),
        ),
        pytest.raises(RuntimeError),
    ):
        crud_managed_agent.upsert_external_agent(
            db, **{**kwargs, "session_source_id": "env-1:new"}
        )


def test_stale_grant_does_not_mask_pending_request(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=after an approval ages out, retries create one new request
    and then report it as pending; fails_when=every retry creates another
    request because the stale approval is found first; no_claim=cleanup of
    stale rows."""
    _rule(sync_engine, account, action="require_approval", expression="true")
    first = _decide(account, agent)
    _resolve(sync_engine, first.approval_request_id, "approved", age_seconds=120)
    assert _decide(account, agent, max_age=60).action == "approval_required"
    second = _decide(account, agent, max_age=60)
    assert second.action == "approval_pending"
    pending = [r for r in _requests(sync_engine, account) if r.status == "pending"]
    assert len(pending) == 1


def test_concurrent_first_calls_one_request_when_workflow_is_created(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=one request for two concurrent first calls even when the
    first call has to create the approval workflow (a commit); fails_when=the
    lock is released by that commit and two requests appear; no_claim=more
    than two concurrent callers."""
    _rule(
        sync_engine,
        account,
        action="require_approval",
        expression="true",
        with_workflow=False,
    )

    async def both() -> list[aps.ExternalDecision]:
        kwargs: dict[str, Any] = dict(
            base_url="http://preloop.test",
            account_id=str(account.id),
            managed_agent_id=agent.id,
            managed_agent_name=agent.display_name,
            tool_name=TOOL,
            tool_input=dict(ARGS),
            tool_source=COPILOT_STUDIO_TOOL_SOURCE,
            grant_max_age_seconds=3600,
        )
        return list(
            await asyncio.gather(
                decide_external_tool_call(**kwargs),
                decide_external_tool_call(**kwargs),
            )
        )

    results = asyncio.run(both())
    assert sorted(r.action for r in results) == [
        "approval_pending",
        "approval_required",
    ]
    assert len(_requests(sync_engine, account)) == 1


def test_marker_planted_through_another_path_is_refused(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=an approval created by any other path cannot carry an
    external grant, even with a correct fingerprint and source;
    fails_when=a planted marker is stored and spent; no_claim=callers that
    bypass ApprovalService."""
    from preloop.services.approval_service import ApprovalService

    _rule(sync_engine, account, action="require_approval", expression="true")
    with Session(sync_engine) as db:
        config = (
            db.query(models.ToolConfiguration)
            .filter_by(account_id=account.id, tool_name=TOOL)
            .one()
        )
        workflow = (
            db.query(models.ApprovalWorkflow).filter_by(account_id=account.id).one()
        )
        config_id, workflow_id = config.id, workflow.id
    planted = {
        **ARGS,
        EXTERNAL_GRANT_MARKER: {
            "fingerprint": external_call_fingerprint(TOOL, ARGS),
            "source": COPILOT_STUDIO_TOOL_SOURCE,
        },
    }

    async def plant() -> Any:
        async with aps.get_async_db_session() as db:
            wf = await db.get(models.ApprovalWorkflow, workflow_id)
            row = await ApprovalService(db, "http://preloop.test").create_and_notify(
                account_id=str(account.id),
                tool_configuration_id=config_id,
                approval_workflow=wf,
                tool_name=TOOL,
                tool_args=planted,
                managed_agent_id=agent.id,
            )
            await db.commit()
            return row.id

    with pytest.raises(ReservedArgumentError, match=EXTERNAL_GRANT_MARKER):
        asyncio.run(plant())
    assert _requests(sync_engine, account) == []
    assert _decide(account, agent).action == "approval_required"


def test_concurrent_first_calls_one_request_when_config_is_created(
    sync_engine, account, agent, async_sessions
) -> None:
    """protects=one request for two concurrent first calls when no tool
    configuration exists yet and the account default requires approval (the
    call creates the configuration, a commit); fails_when=that commit
    releases the lock and two requests appear; no_claim=more than two
    callers."""
    from preloop.services.policy.defaults import POLICY_DEFAULTS_META_KEY

    with Session(sync_engine) as db:
        db.add(
            models.ApprovalWorkflow(
                account_id=account.id, name="Review", approval_type="manual"
            )
        )
        acct = db.get(models.Account, account.id)
        acct.meta_data = {
            POLICY_DEFAULTS_META_KEY: {
                "unknown_tools": "require_approval",
                "default_approval_workflow": "Review",
            }
        }
        db.commit()

    async def both() -> list[aps.ExternalDecision]:
        kwargs: dict[str, Any] = dict(
            base_url="http://preloop.test",
            account_id=str(account.id),
            managed_agent_id=agent.id,
            managed_agent_name=agent.display_name,
            tool_name=TOOL,
            tool_input=dict(ARGS),
            tool_source=COPILOT_STUDIO_TOOL_SOURCE,
            grant_max_age_seconds=3600,
        )
        return list(
            await asyncio.gather(
                decide_external_tool_call(**kwargs),
                decide_external_tool_call(**kwargs),
            )
        )

    results = asyncio.run(both())
    assert sorted(r.action for r in results) == [
        "approval_pending",
        "approval_required",
    ]
    assert len(_requests(sync_engine, account)) == 1
    with Session(sync_engine) as db:
        configs = (
            db.query(models.ToolConfiguration)
            .filter_by(account_id=account.id, tool_name=TOOL)
            .count()
        )
    assert configs == 1
