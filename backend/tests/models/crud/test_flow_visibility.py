"""Cross-version resource visibility on the current PostgreSQL schema."""

import inspect
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_user
from preloop.api.endpoints import (
    account,
    agent_control,
    ai_models,
    flow_conversations,
    flows,
)
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_chat,
    crud_flow,
    crud_flow_execution,
    crud_runtime_session,
    crud_session_search_document,
    execution_outcome,
    execution_realtime,
    flow_conversation,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.db.session import get_db_session
from preloop.schemas.gateway_usage import ManagedAgentUpdateRequest
from preloop.services import (
    agent_session_lineage,
    agent_offboard_flows,
    managed_agent_onboarding_cleanup as cleanup,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from tests.permission_helpers import grant_permission


def _current(user: models.User) -> Any:
    """Bind one synthetic identity without generating a credential."""
    return lambda: user


def _flow(db: Session, account_id: UUID, alias: str) -> models.Flow:
    """Use identical labels for both kinds of flow."""
    return CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            account_id=account_id,
            name="Example",
            chat_alias=alias,
            prompt_template="",
            agent_config={},
            is_enabled=True,
        ),
        commit=False,
    )


@pytest.fixture
def reserved(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> models.Flow:
    """Use a native private host on the migrated schema."""
    row = _flow(db_session, test_user.account_id, "first")
    return CRUDBase(models.Flow).update(
        db_session, db_obj=row, obj_in={"builtin_agent": True}
    )


def _runtime(db: Session, account_id: UUID, **values: Any) -> models.RuntimeSession:
    """Create only an inert identity, with no gateway or worker."""
    return CRUDBase(models.RuntimeSession).create(
        db,
        obj_in={
            "account_id": account_id,
            "session_source_type": "local",
            "session_source_id": str(uuid4()),
            "started_at": datetime.now(UTC).replace(tzinfo=None),
            "title": "Example",
            **values,
        },
        commit=False,
    )


def test_ordinary_flow(db_session: Session, test_user: models.User) -> None:
    """An ordinary flow remains usable on the current schema."""
    db = db_session
    owner = test_user.account_id
    row = _flow(db, owner, "first")
    assert crud_flow.get(db, id=row.id, account_id=owner) is row
    assert crud_flow.count_multi(db, account_id=str(owner)) == 1
    assert crud_chat.resolve_flow(db, owner, alias="first") is row
    assert crud_flow.get(db, id=row.id, account_id=uuid4()) is None


def test_collections_and_guards(
    db_session: Session,
    test_user: models.User,
    create_user: Any,
    reserved: models.Flow,
) -> None:
    """Protect owner and peer alike, before reconciliation or loading turns."""
    db = db_session
    owner = test_user
    aid = owner.account_id
    peer = create_user(account=owner.account)
    other = create_user()
    shared = _flow(db, aid, "second")
    now = datetime.now(UTC).replace(tzinfo=None)
    run = CRUDBase(models.FlowExecution).create(
        db, obj_in=dict(flow_id=reserved.id, status="SUCCEEDED"), commit=False
    )
    ids = [uuid4() for _ in range(52)]
    CRUDBase(models.FlowConversation).create_many(
        db,
        rows=[
            dict(
                id=key,
                account_id=aid,
                owner_user_id=owner.id,
                flow_id=shared.id if index else reserved.id,
                execution_id=None if index else run.id,
                created_at=now - timedelta(seconds=index),
                max_turns=5,
                idle_timeout_seconds=60,
                state="ended",
            )
            for index, key in enumerate(ids)
        ],
    )
    assert flow_conversation.list_conversations(db, aid, flow_id=reserved.id) == []
    page = [row for row, _, _ in flow_conversation.list_conversations(db, aid)]
    assert [row.id for row in page] == ids[1:51]
    assert [
        row.id for row, _, _ in flow_conversation.list_conversations(db, aid, offset=50)
    ] == ids[51:]
    assert crud_flow.get(db, id=reserved.id, account_id=aid, for_update=True) is None
    assert crud_flow.get(db, id=reserved.id, account_id=aid, for_execution=True)
    assert crud_chat.resolve_flow(db, aid, alias="first") is None
    assert crud_chat.chat_flows(db, aid) == [shared]
    assert (
        crud_flow.get_by_name_and_account(db, name="Example", account_id=aid) is shared
    )

    app = FastAPI()
    app.include_router(flows.router)
    app.include_router(flow_conversations.router)
    app.dependency_overrides[get_db_session] = lambda: db
    with (
        TestClient(app) as client,
        patch.object(flow_conversations, "reconcile") as reconcile,
        patch.object(flow_conversation, "messages", side_effect=AssertionError),
    ):
        for actor in (owner, peer, other):
            app.dependency_overrides[get_current_user] = _current(actor)
            app.dependency_overrides[flows.get_current_actor] = _current(actor)
            assert client.get(f"/flows/{reserved.id}").status_code == 404
            expected = [] if actor is other else [str(shared.id)]
            for route in ("/flows/summary?limit=1", "/flows/lookup?purpose=chat"):
                response = client.get(route)
                assert response.status_code == 200
                assert response.headers["X-Total-Count"] == str(len(expected))
                assert [item["id"] for item in response.json()] == expected
            assert client.get(f"/flow-conversations/{ids[0]}").status_code == 404
            with pytest.raises(HTTPException) as error:
                flow_conversations.conversation(db, actor, ids[0], write=True)
            assert error.value.status_code == 404
        reconcile.assert_not_called()
        app.dependency_overrides[get_current_user] = lambda: peer
        statements: list[str] = []

        def count_reads(conn: Any, cursor: Any, sql: str, *args: Any) -> None:
            if sql.startswith("SELECT"):
                statements.append(sql)

        connection = db.connection()
        event.listen(connection, "before_cursor_execute", count_reads)
        try:
            listing = client.get("/flow-conversations")
        finally:
            event.remove(connection, "before_cursor_execute", count_reads)
        assert len(statements) <= 3
        assert listing.status_code == 200
        assert [row["id"] for row in listing.json()] == [str(key) for key in ids[1:51]]
        assert all(not row["can_write"] for row in listing.json())
        assert all(call.args[1].id != ids[0] for call in reconcile.call_args_list)
        with (
            patch.object(flow_conversations, "get_authorizer", return_value=object()),
            patch.object(flow_conversations, "filter_viewable", return_value=[]),
            patch.object(flow_conversations, "reconcile", side_effect=AssertionError),
        ):
            assert client.get("/flow-conversations").json() == []
        assert flow_conversations.conversation(db, peer, ids[1]) is page[0]
        with pytest.raises(HTTPException) as error:
            flow_conversations.conversation(db, peer, ids[1], write=True)
        assert error.value.status_code == 403
        assert flow_conversations.conversation(db, owner, ids[1], write=True) is page[0]


def test_runtime_bindings(
    db_session: Session, test_user: models.User, create_user: Any, reserved: models.Flow
) -> None:
    """A private binding wins over another identity or an ordinary label."""
    db = db_session
    aid = test_user.account_id
    shared = _flow(db, aid, "second")
    private_run, shared_run = [
        CRUDBase(models.FlowExecution).create(
            db, obj_in=dict(flow_id=flow.id, status="SUCCEEDED"), commit=False
        )
        for flow in (reserved, shared)
    ]
    from preloop.services.artifact_access import bind_reader

    # Internal lifecycle reads and the account reader have different scopes.
    assert crud_flow_execution.get(db, id=private_run.id) is private_run
    bind_reader(db, account_id=str(aid), user_id=test_user.id)
    assert crud_flow_execution.get(db, id=private_run.id, account_id=str(aid)) is None
    assert (
        crud_flow_execution.get_without_workspace(db, id=private_run.id, account_id=aid)
        is None
    )
    assert (
        execution_realtime.lifecycle_snapshot(db, UUID(str(private_run.id)), aid)
        is None
    )
    assert (
        execution_outcome.read(
            db,
            execution_id=UUID(str(private_run.id)),
            account_id=aid,
            project_id=None,
            offset=0,
        )
        is None
    )
    # Expiry checks must still see the authoritative terminal status.
    assert (
        crud_flow_execution.get_status(db, execution_id=private_run.id, account_id=aid)
        == "SUCCEEDED"
    )
    assert crud_flow_execution.count(db, account_id=str(aid)) == 1
    assert crud_flow_execution.get_multi(db, account_id=str(aid), limit=1) == [
        shared_run
    ]
    shared_session = _runtime(
        db,
        aid,
        session_source_type="flow_execution",
        session_source_id=str(shared_run.id),
    )
    direct = _runtime(
        db,
        aid,
        session_source_type="flow_execution",
        session_source_id=str(private_run.id),
        alias="example",
        alias_namespace="local",
    )
    native = _runtime(
        db,
        aid,
        session_source_type="flow_execution",
        session_source_id=f"{private_run.id}:native",
    )
    principal = _runtime(
        db,
        aid,
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(private_run.id),
    )
    child = _runtime(db, aid, parent_session_id=direct.id)
    descendant = _runtime(db, aid, root_session_id=direct.id)
    idle = _runtime(
        db,
        aid,
        session_source_type="flow_execution",
        session_source_id=f"{private_run.id}:idle-1",
    )
    history = _runtime(db, aid)
    CRUDBase(models.FlowExecution).update(
        db,
        db_obj=private_run,
        obj_in={
            "trigger_event_details": {
                "_agent_control": {"history_session_id": str(history.id)}
            }
        },
        commit=False,
    )
    from preloop.services.realtime_visibility import ordinary_session

    assert not ordinary_session(db, aid, history.id)
    assert ordinary_session(db, aid, shared_session.id)
    usage = _runtime(db, aid)
    attributed = _runtime(db, aid)
    for row, link in (
        (usage, dict(flow_execution_id=private_run.id, flow_id=shared.id)),
        (
            attributed,
            dict(
                runtime_principal_type="flow_execution",
                runtime_principal_id=str(private_run.id),
            ),
        ),
    ):
        CRUDBase(models.ApiUsage).create(
            db,
            obj_in=dict(
                account_id=aid,
                runtime_session_id=row.id,
                endpoint="/example",
                method="GET",
                status_code=200,
                duration=0,
                action_type="model_gateway",
                **link,
            ),
            commit=False,
        )
    activity = _runtime(db, aid)
    CRUDBase(models.RuntimeSessionActivity).create(
        db,
        obj_in=dict(
            account_id=aid,
            runtime_session_id=activity.id,
            flow_execution_id=private_run.id,
            activity_type="example",
        ),
        commit=False,
    )
    runtime = crud_runtime_session
    assert (
        runtime.for_execution(db, account_id=str(aid), execution_id=private_run.id)
        is None
    )
    assert runtime.resolve_alias(db, account_id=aid, alias="example") == []
    assert (
        agent_session_lineage.resolve_external_session(
            db, account_id=aid, external_session_id="native"
        )
        == []
    )
    for row in (
        direct,
        native,
        principal,
        child,
        descendant,
        idle,
        history,
        usage,
        attributed,
        activity,
    ):
        assert (
            runtime.get_account_session(
                db, account_id=str(aid), runtime_session_id=str(row.id)
            )
            is None
        )
    # Reads of one session follow only its ancestors. They must hide the same rows.
    for row in (
        direct,
        native,
        principal,
        child,
        descendant,
        idle,
        history,
        usage,
        attributed,
        activity,
    ):
        source = dict(
            session_source_type=row.session_source_type,
            session_source_id=row.session_source_id,
        )
        assert (
            runtime.get_account_session_summary(
                db, account_id=str(aid), runtime_session_id=str(row.id)
            )
            is None
        )
        assert runtime.get_by_source(db, account_id=aid, **source) is None
        with pytest.raises(ValueError):
            runtime.get_by_source(db, account_id=aid, for_upsert=True, **source)
        assert runtime.client_source(
            db,
            account_id=str(aid),
            kind=row.session_source_type,
            identity=row.session_source_id,
        ) == (None, False)
        assert (
            runtime.owner_user_ids_for(db, account_id=aid, session_ids=[row.id]) == {}
        )
    source = dict(
        session_source_type=shared_session.session_source_type,
        session_source_id=shared_session.session_source_id,
    )
    for upsert in (False, True):
        found = runtime.get_by_source(db, account_id=aid, for_upsert=upsert, **source)
        assert found is shared_session
    assert runtime.client_source(
        db,
        account_id=str(aid),
        kind=shared_session.session_source_type,
        identity=shared_session.session_source_id,
    ) == (str(shared_session.id), False)
    assert set(
        runtime.owner_user_ids_for(
            db, account_id=aid, session_ids=[shared_session.id, direct.id]
        )
    ) == {str(shared_session.id)}
    missing = runtime.get_by_source(
        db,
        account_id=aid,
        session_source_type="local",
        session_source_id="missing",
        for_upsert=True,
    )
    assert missing is None
    result = runtime.list_account_sessions(
        db, account_id=str(aid), query="Example", limit=1
    )
    assert result["total"] == 1
    assert not result["has_more"]
    assert [item["id"] for item in result["items"]] == [str(shared_session.id)]
    for row in (shared_session, direct):
        CRUDBase(models.SessionSearchDocument).create(
            db,
            obj_in=dict(
                account_id=aid,
                runtime_session_id=row.id,
                source_kind="example",
                source_id=str(row.id),
                occurred_at=datetime.now(UTC),
                content_hash="0" * 64,
            ),
            commit=False,
        )
    hits = crud_session_search_document.search_account_hits(db, account_id=aid, limit=1)
    assert [hit.runtime_session_id for hit in hits] == [shared_session.id]

    app = FastAPI()
    app.include_router(agent_control.router)
    app.include_router(account.router)
    app.dependency_overrides[get_db_session] = lambda: db
    peer = create_user(account=test_user.account)
    other = create_user()
    grant_permission(db, peer, "view_runtime_sessions")
    grant_permission(db, other, "view_runtime_sessions")
    with TestClient(app) as client:
        for actor in (test_user, peer, other):
            app.dependency_overrides[get_current_user] = _current(actor)
            with patch.object(
                agent_control,
                "resolve_session_control_mode",
                side_effect=AssertionError,
            ):
                assert (
                    client.get(f"/runtime-sessions/{direct.id}/control").status_code
                    == 404
                )
            assert client.get(f"/runtime-sessions/{direct.id}").status_code == 404
            listing = client.get("/runtime-sessions?limit=1")
            assert listing.status_code == 200
            assert listing.json()["total"] == (0 if actor is other else 1)
            expected = 404 if actor is other else 200
            assert (
                client.get(f"/runtime-sessions/{shared_session.id}/control").status_code
                == expected
            )


def test_one_session_reads_do_not_scan_the_account(
    db_session: Session, test_user: models.User, reserved: models.Flow
) -> None:
    """Agents make these reads on every heartbeat, so each must stay bounded.

    Without a target, one read evaluated a million usage rows and kept the
    production database at its CPU limit.
    """
    db, aid = db_session, test_user.account_id
    row = _runtime(db, aid)
    db.flush()
    statements: list[str] = []

    def record(_c: Any, _u: Any, sql: str, *_: Any) -> None:
        if "api_usage" in sql and "builtin_agent" in sql:
            statements.append(" ".join(sql.split()))

    runtime = crud_runtime_session
    source = dict(
        session_source_type=row.session_source_type,
        session_source_id=row.session_source_id,
    )
    connection = db.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        runtime.get_account_session(
            db, account_id=str(aid), runtime_session_id=str(row.id)
        )
        runtime.get_by_source(db, account_id=aid, **source)
        runtime.get_by_source(db, account_id=aid, for_upsert=True, **source)
        runtime.client_source(
            db,
            account_id=str(aid),
            kind=row.session_source_type,
            identity=row.session_source_id,
        )
        runtime.owner_user_ids_for(db, account_id=aid, session_ids=[row.id])
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) == 5
    for sql in statements:
        # The usage check reads the ancestor list, never the session table.
        assert re.search(r"api_usage\.runtime_session_id = anon_\d+\.id", sql)
        assert "runtime_session.id IN (SELECT api_usage.runtime_session_id" not in sql


def test_model_references(db_session: Session, reserved: models.Flow) -> None:
    """Model drill-down, locked reads and direct lookup share the same scope."""
    aid = UUID(str(reserved.account_id))
    shared = _flow(db_session, aid, "second")
    model_id = str(uuid4())
    for row in (reserved, shared):
        CRUDBase(models.Flow).update(
            db_session,
            db_obj=row,
            obj_in={"agent_config": {"model_by_label": [{"ai_model_id": model_id}]}},
            commit=False,
        )
    assert crud_flow.get(db_session, id=str(reserved.id), account_id=aid) is None
    assert (
        crud_flow.get(db_session, id=reserved.id, account_id=aid, refresh=True) is None
    )
    # The internal runner can select a native host. A foreign account
    # cannot refresh it, even through the execution-only path.
    assert (
        crud_flow.get(
            db_session,
            id=reserved.id,
            account_id=uuid4(),
            refresh=True,
            for_execution=True,
        )
        is None
    )
    selected = crud_flow.get(
        db_session, id=reserved.id, refresh=True, for_execution=True
    )
    assert selected is not None and selected is not reserved
    assert selected.id == reserved.id and selected.builtin_agent
    assert crud_flow.get(db_session, id=reserved.id, account_id=aid) is None
    assert crud_flow.get(db_session, id=str(shared.id), account_id=aid) is shared
    # Unrelated and ordinary dependencies must never trigger the compatibility veto.
    assert not crud_flow.has_unsupported_dependency(
        db_session, account_id=aid, model_ids={str(uuid4())}
    )
    for lock in (False, True):
        assert crud_flow.list_configured_for_model(
            db_session,
            account_id=str(aid),
            model_id=model_id,
            limit=None if lock else 1,
            with_agent_config=lock,
            for_update=lock,
        ) == [shared]
        assert crud_flow.list_offboard_dependencies(
            db_session,
            account_id=aid,
            agent_id=uuid4(),
            model_ids={model_id},
            fallback_keys=set(),
            for_update=lock,
        ) == [shared]


@pytest.mark.asyncio
async def test_client_resolution_and_receipts(
    db_session: Session, reserved: models.Flow
) -> None:
    """A hidden binding cannot fall through to creation or a receipt lookup."""
    db = db_session
    account_id = UUID(str(reserved.account_id))
    run = CRUDBase(models.FlowExecution).create(
        db, obj_in=dict(flow_id=reserved.id, status="SUCCEEDED"), commit=False
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = CRUDBase(models.ManagedAgent).create(
        db,
        obj_in=dict(
            account_id=account_id,
            agent_kind="custom",
            session_source_type="managed_agent",
            session_source_id=str(uuid4()),
            display_name="Example",
            enrolled_via="cli",
            lifecycle_state="active",
            lifecycle_updated_at=now,
            last_seen_at=now,
        ),
        commit=False,
    )
    hidden = _runtime(db, account_id, session_source_id="example:client")
    shared = _runtime(db, account_id)
    for row in (hidden, shared):
        CRUDBase(models.AgentControlCommand).create(
            db,
            obj_in=dict(
                account_id=account_id,
                runtime_session_id=row.id,
                managed_agent_id=agent.id,
                kind="note",
                flow_execution_id=run.id if row is hidden else None,
                envelope={},
                command_id=str(row.id),
            ),
            commit=False,
        )
    from unittest.mock import AsyncMock

    from preloop.services import realtime_visibility as routing

    lookup = AsyncMock(side_effect=lambda operation: operation(db))
    with patch.object(routing, "run_db_async", lookup):
        for row in (shared, hidden):
            reply = {
                "topic": "agent_control",
                "payload": {"agent_payload": {"command_id": str(row.id)}},
            }
            assert await routing.event_visible(reply, str(account_id)) is (
                row is shared
            )
    receipts = crud_agent_control_command
    for row in (shared, hidden):
        receipt = receipts.get_for_consumer(
            db, account_id=account_id, managed_agent_id=agent.id, command_id=str(row.id)
        )
        assert (receipt is None) == (row is hidden)
    assert (
        receipts.get_undelivered_for_agent(
            db, managed_agent_id=agent.id, now=datetime.now(UTC)
        )
        == []
    )
    assert receipts.get_note(db, account_id=account_id, note_id=str(hidden.id)) is None
    assert receipts.count_notes(db, account_id=account_id) == 1
    assert (
        receipts.list_notes(db, account_id=account_id, limit=1, offset=0)[
            0
        ].runtime_session_id
        == shared.id
    )
    with patch.object(
        OpenAIGatewayService, "_resolve_runtime_session", side_effect=AssertionError
    ):
        for row in (hidden, shared):
            pin = SimpleNamespace(context_data={"runtime_session_id": str(row.id)})
            context = SimpleNamespace(account_id=account_id, api_key=pin)
            service = OpenAIGatewayService(
                db,
                cast(ModelGatewayAuthContext, context),
                upstream_backend=cast(Any, object()),
                client_session_id="example",
            )
            for create in (False, True):
                assert service.resolve_client_runtime_session(create=create) == (
                    None if row is hidden else str(shared.id),
                    False,
                )
        for kind, source in (("local", "example"), ("flow_execution", str(run.id))):
            context = SimpleNamespace(
                account_id=account_id,
                api_key=SimpleNamespace(
                    context_data={
                        "runtime_principal": {"type": kind, "id": source},
                    }
                ),
            )
            service = OpenAIGatewayService(
                db,
                cast(ModelGatewayAuthContext, context),
                upstream_backend=cast(Any, object()),
                client_session_id="client",
                client_session_id_is_explicit=True,
            )
            for create in (False, True):
                assert service.resolve_client_runtime_session(create=create) == (
                    None,
                    False,
                )
            assert (
                crud_runtime_session.get_by_source(
                    db,
                    account_id=account_id,
                    session_source_type=kind,
                    session_source_id=f"{source}:client",
                )
                is None
            )
            with pytest.raises(ValueError, match="unavailable"):
                crud_runtime_session.upsert_by_source(
                    db,
                    account_id=account_id,
                    session_source_type=kind,
                    session_source_id=f"{source}:client",
                )
    with pytest.raises(ValueError, match="unavailable"):
        crud_runtime_session.upsert_by_source(
            db,
            account_id=account_id,
            session_source_type="local",
            session_source_id=str(uuid4()),
            parent_session_id=hidden.id,
            started_at=now,
        )
    with pytest.raises(ValueError, match="unavailable"):
        crud_runtime_session.upsert_by_source(
            db,
            account_id=account_id,
            session_source_type="flow_execution",
            session_source_id=f"{run.id}:new",
        )
    with pytest.raises(ValueError, match="unavailable"):
        crud_runtime_session.upsert_by_source(
            db,
            account_id=account_id,
            session_source_type=hidden.session_source_type,
            session_source_id=hidden.session_source_id,
        )
    with pytest.raises(ValueError, match="Runtime source unavailable"):
        crud_runtime_session.resolve_control_session(
            db,
            account_id=account_id,
            session_source_type=hidden.session_source_type,
            session_source_id=hidden.session_source_id,
            started_at=now,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["remove", "decommission"])
async def test_hidden_agent_dependency_blocks_lifecycle_changes(
    db_session: Session, test_user: models.User, reserved: models.Flow, operation: str
) -> None:
    """A disabled protected flow blocks terminal actions before any effects."""
    agent = SimpleNamespace(id=uuid4())
    CRUDBase(models.Flow).update(
        db_session,
        db_obj=reserved,
        obj_in={
            "is_enabled": False,
            "agent_config": {"target_agent_id": str(agent.id)},
        },
        commit=False,
    )
    with (
        patch.object(account.crud_managed_agent, "get_for_account", return_value=agent),
        patch.object(
            account.crud_ai_model, "agent_subscription_models", return_value=[]
        ),
        patch.object(account.crud_managed_agent, "update_operator_state") as update,
        patch.object(account.crud_managed_agent, "remove_registry_entry") as remove,
        patch.object(account.crud_api_key, "set_native_hook_lifecycle") as release,
        patch.object(account.crud_audit_log, "log_action") as audit,
        patch.object(db_session, "commit") as commit,
        pytest.raises(HTTPException) as conflict,
    ):
        args = dict(
            db=db_session,
            agent_id=str(agent.id),
            account=test_user.account,
            current_user=test_user,
            request=Request({"type": "http", "headers": []}),
        )
        if operation == "remove":
            await inspect.unwrap(account.delete_account_managed_agent)(**args)
        else:
            await inspect.unwrap(account.update_account_managed_agent)(
                **args,
                update=ManagedAgentUpdateRequest(lifecycle_action="decommission"),
            )
    assert conflict.value.status_code == 409
    update.assert_not_called()
    remove.assert_not_called()
    release.assert_not_called()
    audit.assert_not_called()
    commit.assert_not_called()


def test_disabled_dependencies(
    db_session: Session, test_user: models.User, reserved: models.Flow
) -> None:
    """An invisible dependency still blocks maintenance, including forced deletion."""
    db = db_session
    account_id = test_user.account_id
    model_id = uuid4()
    agent_id = uuid4()
    now = datetime.now(UTC)
    model = SimpleNamespace(
        id=model_id,
        account_id=account_id,
        created_at=now,
        meta_data={"managed_agent_id": str(agent_id)},
    )
    config = {
        "target_agent_id": str(agent_id),
        "model_by_label": [{"ai_model_id": str(model_id)}],
        "harness_fallback": "fallback_server",
        "fallback_model_identifier": "example",
    }
    CRUDBase(models.Flow).update(
        db,
        db_obj=reserved,
        obj_in=dict(is_enabled=False, agent_config=config),
        commit=False,
    )
    assert not crud_flow.list_configured_for_model(
        db, account_id=str(account_id), model_id=str(model_id)
    )
    with (
        patch.object(ai_models, "_get_account_ai_model", return_value=model),
        patch.object(ai_models, "_model_audit_state", side_effect=AssertionError),
        patch.object(ai_models.crud_ai_model, "remove", side_effect=AssertionError),
        patch.object(crud_flow, "mark_model_orphaned", side_effect=AssertionError),
        patch.object(ai_models, "log_config_change", side_effect=AssertionError),
    ):
        for force in (False, True):
            with pytest.raises(HTTPException) as conflict:
                ai_models.delete_ai_model(
                    model_id=model_id, force=force, db=db, current_user=test_user
                )
            assert conflict.value.status_code == 409
            assert str(reserved.id) not in str(conflict.value.detail)
            assert str(reserved.name) not in str(conflict.value.detail)

    # The locked family check runs before any handback or secret resolution.
    marker = SimpleNamespace(id=uuid4(), status="active")
    model.is_principal_bound_oauth = True
    model.credentials_secret_id = marker.id
    with (
        patch.object(ai_models, "_get_account_ai_model", return_value=model),
        patch.object(
            ai_models.crud_secret_reference, "get_for_update", return_value=marker
        ),
        patch.object(
            ai_models.crud_ai_model, "list_sharing_secret", return_value=[model]
        ),
        patch.object(
            ai_models.crud_ai_model, "get_selectable_for_account", return_value=[]
        ),
        patch.object(ai_models, "get_secret_service", side_effect=AssertionError),
        patch.object(
            crud_flow, "list_configured_for_model", side_effect=AssertionError
        ),
        pytest.raises(HTTPException) as blocked,
    ):
        ai_models._handback_family(
            db, test_user, model_id, None, {UUID(str(reserved.id))}
        )
    assert blocked.value.status_code == 409
    assert str(reserved.id) not in str(blocked.value.detail)

    with (
        patch.object(cleanup.crud_ai_model, "get", return_value=model),
        patch.object(cleanup.crud_ai_model, "remove", side_effect=AssertionError),
        patch.object(
            cleanup.crud_managed_agent_ai_model_binding,
            "model_bound_to_other_agent",
            return_value=False,
        ),
    ):
        assert not cleanup._remove_created_model(
            db,
            account_id=str(account_id),
            agent_id=str(agent_id),
            model_id=str(model_id),
            created_no_earlier_than=now,
        )

    with (
        patch.object(
            ai_models.crud_ai_model, "get_selectable_for_account", return_value=[]
        ),
        patch.object(agent_offboard_flows, "_affected_models", return_value=set()),
        patch.object(agent_offboard_flows, "_apply_choice", side_effect=AssertionError),
        pytest.raises(HTTPException) as conflict,
    ):
        agent_offboard_flows.offboard_flows(
            db, test_user, cast(models.ManagedAgent, SimpleNamespace(id=agent_id))
        )
    assert conflict.value.status_code == 409
    assert crud_flow.has_unsupported_dependency(
        db, account_id=account_id, fallback_keys={"example"}
    )
    assert not crud_flow.has_unsupported_dependency(
        db, account_id=uuid4(), agent_id=agent_id
    )
    assert not crud_flow.has_unsupported_dependency(
        db, account_id=account_id, model_ids={str(uuid4())}
    )


@pytest.mark.parametrize("by_name", [False, True])
@pytest.mark.parametrize("padding", ["", " \t", "\xa0"])
def test_disabled_fallback_dependency(
    db_session: Session,
    test_user: models.User,
    reserved: models.Flow,
    by_name: bool,
    padding: str,
) -> None:
    """A fallback-only selection must survive forced removal and cleanup."""
    model_id, agent_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    model = SimpleNamespace(
        id=model_id,
        account_id=test_user.account_id,
        created_at=now,
        model_identifier="sample",
        meta_data={"managed_agent_id": str(agent_id)},
    )
    identifier = "sample" if by_name else str(model_id)
    config = {
        "harness_fallback": "fallback_server",
        "fallback_model_identifier": f"{padding}{identifier}{padding}",
    }
    CRUDBase(models.Flow).update(
        db_session,
        db_obj=reserved,
        obj_in={"is_enabled": False, "agent_config": {"agent_config": config}},
        commit=False,
    )
    with (
        patch.object(ai_models, "_get_account_ai_model", return_value=model),
        patch.object(ai_models.crud_ai_model, "get", return_value=model),
        patch.object(
            ai_models.crud_ai_model, "get_all_for_account", return_value=[model]
        ),
        patch(
            "preloop.services.model_routing.model_usable_for_agent", return_value=True
        ),
        patch.object(ai_models, "_model_audit_state", side_effect=AssertionError),
        patch.object(ai_models.crud_ai_model, "remove", side_effect=AssertionError),
        patch.object(
            cleanup.crud_managed_agent_ai_model_binding,
            "model_bound_to_other_agent",
            return_value=False,
        ),
    ):
        with pytest.raises(HTTPException) as conflict:
            ai_models.delete_ai_model(
                db=db_session, current_user=test_user, model_id=model_id, force=True
            )
        assert conflict.value.status_code == 409
        assert not cleanup._remove_created_model(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(agent_id),
            model_id=str(model_id),
            created_no_earlier_than=now,
        )


def test_native_gateway_keeps_protected_request_processing(
    db_session: Session, reserved: models.Flow
) -> None:
    """Reach native request preparation without any upstream work."""
    gateway = OpenAIGatewayService(
        db_session,
        auth_context=cast(
            ModelGatewayAuthContext,
            SimpleNamespace(
                account_id=reserved.account_id,
                api_key=SimpleNamespace(
                    context_data={"builtin_agent": True, "flow_id": str(reserved.id)}
                ),
            ),
        ),
        upstream_backend=cast(Any, object()),
    )
    with (
        patch.object(gateway, "_resolve_requested_model", side_effect=LookupError),
        patch.object(gateway, "_resolve_runtime_session", side_effect=AssertionError),
        pytest.raises(LookupError),
    ):
        gateway.count_message_tokens({})


def test_console_projections(
    db_session: Session, test_user: models.User, reserved: models.Flow
) -> None:
    """Filter candidates before selecting a trigger, sorting or counting."""
    from preloop.models.crud.flow_list import FlowListQuery

    db, aid = db_session, test_user.account_id
    ordinary = _flow(db, aid, "ordinary")
    assert crud_flow.get_multi(db, account_id=str(aid), lookup="trigger") == [ordinary]
    catalogue = FlowListQuery(
        account_id=aid,
        since=datetime.now(UTC) - timedelta(days=1),
        search="Manual",
        types=["custom"],
        statuses=[],
        sort=["trigger", "-cost", "runs"],
        triggers={row.id: "Manual" for row in (reserved, ordinary)},
        presets={},
    )
    scope: dict[str, Any] = dict(account_id=str(aid), catalogue=catalogue)
    assert crud_flow.count_multi(db, **scope) == 1
    assert crud_flow.get_multi(db, **scope, limit=1) == [ordinary]
    assert crud_flow.get_multi(db, **scope, limit=1, skip=1) == []


def test_navigation_and_title_search(
    db_session: Session, test_user: models.User, reserved: models.Flow
) -> None:
    """An unsupported resource cannot supply even a navigation witness."""
    from preloop.models.crud import console_navigation

    db, aid = db_session, test_user.account_id
    CRUDBase(models.Flow).update(
        db,
        db_obj=reserved,
        obj_in=dict(
            created_by_user_id=test_user.id,
            agent_config={"report_kind": "delivery_report"},
        ),
    )
    run = CRUDBase(models.FlowExecution).create(
        db, obj_in=dict(flow_id=reserved.id, status="FAILED"), commit=False
    )
    _runtime(
        db, aid, session_source_type="flow_execution", session_source_id=str(run.id)
    )
    children = {
        "flows": ["flows"],
        "runs": ["runs"],
        "sessions": ["sessions"],
        "reports": ["delivery"],
    }
    for owner in (None, test_user.id):
        bits, sections = console_navigation.existence(db, test_user, children, owner)
        assert not any(bits.values())
        assert not sections
    CRUDBase(models.FlowConversation).create(
        db,
        obj_in=dict(
            account_id=aid,
            owner_user_id=test_user.id,
            flow_id=reserved.id,
            execution_id=run.id,
            max_turns=1,
            idle_timeout_seconds=60,
            state="ended",
        ),
        commit=False,
    )
    assert not console_navigation.existence(db, test_user, children, None)[0][
        "sessions"
    ]
    ordinary = _runtime(db, aid, title="Example session")
    assert console_navigation.existence(db, test_user, children, None)[0]["sessions"]
    with patch(
        "preloop.models.crud.session_discovery.opening_prompts", return_value={}
    ):
        page = crud_runtime_session.list_account_sessions(
            db, account_id=str(aid), query="Example", sort="title_match", limit=1
        )
    assert page["total"] == 1
    assert [row["id"] for row in page["items"]] == [str(ordinary.id)]


@pytest.mark.asyncio
async def test_routing_projections_and_retirement(
    db_session: Session, reserved: models.Flow, test_user: models.User
) -> None:
    """Check independent wire links and internal retirement on both host types."""
    from unittest.mock import AsyncMock

    from preloop.schemas.auth import TokenData
    from preloop.services import db_executor
    from preloop.services import realtime_visibility as routing
    from preloop.services.event_webhooks import outbox
    from preloop.services.execution_event_cost import ExecutionRecipient
    from preloop.services.websocket_manager import WebSocketManager

    db, account = db_session, UUID(str(reserved.account_id))
    member, unbound = AsyncMock(), AsyncMock()
    manager = WebSocketManager()
    key = await manager.connect_with_account(member, str(account))
    # Execution frames reach only a connection with an authenticated reader.
    test_user._auth_token_data = TokenData(  # type: ignore[attr-defined]
        sub=str(test_user.id), gen=test_user.auth_generation
    )
    manager.execution_recipients[key] = ExecutionRecipient.from_user(test_user)
    await manager.connect(unbound)
    lookup = AsyncMock(side_effect=lambda operation: operation(db))
    shared = _flow(db, account, "second")
    with (
        patch.object(routing, "run_db_async", lookup),
        patch.object(db_executor, "run_db_async", lookup),
    ):
        for flow in (shared, reserved):
            ordinary = flow is shared
            run = CRUDBase(models.FlowExecution).create(
                db, obj_in=dict(flow_id=flow.id, status="SUCCEEDED"), commit=False
            )
            runtime = _runtime(
                db,
                account,
                session_source_type="flow_execution",
                session_source_id=str(run.id),
            )
            for event in (
                {"topic": "runtime_sessions", "payload": {"id": str(runtime.id)}},
                {"payload": {"history_session_id": str(runtime.id)}},
                {"payload": {"root_session_id": str(runtime.id)}},
                {
                    "metadata": {
                        "runtime_principal_type": "flow_execution",
                        "runtime_principal_id": f"{run.id}-1",
                    }
                },
                {"payload": {"details": {"parent_execution_id": str(run.id)}}},
                {
                    "execution_id": str(run.id),
                    "payload": {
                        "fleet_context": {"resume_from_execution_id": str(run.id)}
                    },
                },
                {
                    "gateway_subject": {
                        "subject_type": "flow",
                        "subject_id": str(flow.id),
                    }
                },
                {
                    "topic": "agent_control",
                    "payload": {"agent_payload": {"flow_execution_id": str(run.id)}},
                },
            ):
                assert await routing.event_visible(event, str(account)) is ordinary
                assert not await routing.event_visible(event, None)
            await manager.broadcast_json(
                {"type": "status_update", "execution_id": str(run.id)}, str(account)
            )
            with patch.object(
                outbox, "enqueue_event", return_value=outbox.EnqueueResult()
            ) as send:
                assert crud_runtime_session.end_for_execution(
                    db,
                    account_id=account,
                    execution_id=str(run.id),
                    ended_at=datetime.now(UTC),
                )
                assert runtime.ended_at is not None
                assert send.called is ordinary
        member.send_text.assert_awaited_once()
        unbound.send_text.assert_not_awaited()
        await manager.broadcast_json({"topic": "activity_metrics"}, str(account))
        assert member.send_text.await_count == 2
        unbound.send_text.assert_not_awaited()
