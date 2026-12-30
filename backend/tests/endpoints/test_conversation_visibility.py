"""Visibility precedes paging on Classic and the hosted session aliases."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_user
from preloop.api.endpoints import (
    account,
    agent_control,
    agent_sessions,
    flow_conversations,
    session_search,
    websockets,
)
from preloop.models import models
from preloop.models.crud import (
    agent_settings,
    console_preference,
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    crud_flow,
    crud_flow_execution,
    crud_runtime_session,
    crud_session_search_document,
    flow_artifact,
    flow_conversation,
    session_discovery,
    session_supervision,
)
from preloop.models.crud.session_search_document import SessionSearchChunk
from preloop.models.db.session import get_db_session
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins import account_hooks
from preloop.schemas.flow_conversation import InteractiveSettings
from preloop.services import builtin_conversation as agent
from preloop.services.artifact_access import bind_reader, bind_user
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService

from tests.endpoints.test_session_saved_search_api import _colleague

THREADS = "/flow-conversations"
RUNTIMES = "/runtime-sessions"


@pytest.fixture
def api(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """Keep the real request reader binding but skip login and background work."""
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "admins")
    monkeypatch.setattr(agent.settings, "flow_artifact_direct_upload", True)
    monkeypatch.setattr(
        RuntimeSessionExplorerService,
        "schedule_missing_session_titles",
        lambda *_a, **_kw: None,
    )
    app = FastAPI()
    app.dependency_overrides[get_db_session] = lambda: db_session
    for module in (
        flow_conversations,
        account,
        agent_control,
        agent_sessions,
        session_search,
    ):
        app.include_router(module.router)
    return app


def _reader(api: FastAPI, user: models.User) -> TestClient:
    """Change membership at the authentication boundary."""
    api.dependency_overrides[get_current_user] = lambda: user
    return TestClient(api)


def _switch(db: Session, user: models.User, enabled: bool) -> None:
    """Exercise the persisted switch, including revocation on return."""
    console_preference.update(
        db,
        user,
        revision=console_preference.get(db, user).revision,
        changes={"new_console": enabled},
    )


def _flow(db: Session, user: models.User) -> models.Flow:
    """Create an ordinary account flow without launching it."""
    return crud_flow.create(
        db,
        account_id=user.account_id,
        flow_in=FlowCreate(
            name="Shared questions",
            trigger_event_source=None,
            prompt_template="Example",
            agent_type="opencode",
            agent_config={"interactive": {"enabled": True}},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        ),
    )


@pytest.fixture
def host(db_session: Session, test_user: models.User) -> models.Flow:
    """Store an inert private host with a locally selectable synthetic model."""
    model = crud_ai_model.create(
        db_session,
        obj_in=dict(
            name="Example model",
            account_id=test_user.account_id,
            provider_name="openai",
            model_identifier="fixture-model",
            is_default=True,
            model_parameters={"context_window": 4096, "max_output_tokens": 1024},
            meta_data={
                "provider_runtime": {"ambient_credentials": True},
                "gateway": {"enabled": True},
                "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            },
        ),
    )
    policy = models.AgentSettings(
        account_id=test_user.account_id,
        enabled=True,
        daily_usd=Decimal("1"),
        tools=[],
        held=[],
        revision=0,
    )
    flow = agent_settings.provision(db_session, policy, model.id)
    agent_settings.store(db_session, policy, test_user.id, "agent.configure")
    return flow


def _thread(
    db: Session, owner: models.User, flow: models.Flow, *, age: int = 0
) -> models.FlowConversation:
    """Use tied timestamps on the ordinary rows to exercise the page tie breaker."""
    row = flow_conversation.create(
        db,
        flow=flow,
        owner=owner,
        conversation_id=uuid4(),
        policy=InteractiveSettings(enabled=True),
    )
    row.created_at = datetime(2026, 1, 1) - timedelta(minutes=age)
    return row


def _page(
    client: TestClient, offset: int = 0, flow: models.Flow | None = None
) -> list[str]:
    """Read exactly what the Classic Load more button appends."""
    params = {"offset": str(offset)}
    if flow:
        params["flow_id"] = str(flow.id)
    response = client.get(THREADS, params=params)
    assert response.status_code == 200
    return [row["id"] for row in response.json()]


@pytest.mark.parametrize("size", [49, 50, 51])
def test_classic_pages_survive_switch_back(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
    test_viewer_user: models.User,
    size: int,
) -> None:
    """Hidden owner and peer threads must never consume an ordinary row's slot."""
    shared = _flow(db_session, test_user)
    foreign = _flow(db_session, test_viewer_user)
    other = _thread(db_session, test_viewer_user, foreign)
    peer = _colleague(db_session, test_user.account_id, role_name="admin")
    _switch(db_session, peer, False)
    expected = sorted(
        (str(_thread(db_session, test_user, shared, age=2).id) for _ in range(size)),
        reverse=True,
    )
    own = _thread(db_session, test_user, host, age=1)
    _thread(db_session, peer, host)
    client = _reader(api, test_user)
    for choice in (None, False, True, False):
        if choice is not None:
            _switch(db_session, test_user, choice)
        private = [str(own.id)] if choice else []
        visible = private + expected
        first = _page(client)
        assert len(first) == min(50, len(visible))
        assert first + _page(client, 50) == visible
        assert _page(client, 49) == visible[49:]
        assert _page(client, flow=host) == private
        assert _page(client, flow=shared) == expected[:50]
        assert _page(client, flow=foreign) == []
    assert own.stop_reason == "revoked"
    client = _reader(api, peer)
    assert _page(client) + _page(client, 50) == expected
    assert all(not row["can_write"] for row in client.get(THREADS).json())
    assert _page(_reader(api, test_viewer_user)) == [str(other.id)]


def test_denied_ordinary_flow_before_offset(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A denied flow with many rows cannot hide the next authorized conversation."""
    allowed = _flow(db_session, test_user)
    denied = _flow(db_session, test_user)
    visible = [_thread(db_session, test_user, allowed, age=i) for i in (2, 3)]
    for _ in range(52):
        _thread(db_session, test_user, denied)

    def policy(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Reject a single flow, leaving all endpoint permissions intact."""
        if action == account_hooks.ACTION_RESOURCE_VIEW and resource.id == denied.id:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", policy)
    client = _reader(api, test_user)
    assert _page(client) == [str(row.id) for row in visible]
    assert _page(client, 1) == [str(visible[1].id)]
    assert _page(client, flow=denied) == []


def _bind(db: Session, row: models.FlowConversation, age: int) -> models.RuntimeSession:
    """Link an empty fixture to an execution and a runtime through production CRUD."""
    flow_conversation.admit(db, row, text="", request_id=uuid4(), starting=True)
    run = crud_flow_execution.create(
        db,
        FlowExecutionCreate.model_validate(
            dict(flow_id=row.flow_id, status="RUNNING", trigger_event_details={})
        ),
    )
    flow_conversation.bind_execution(db, row, UUID(str(run.id)))
    return crud_runtime_session.upsert_by_source(
        db,
        account_id=row.account_id,
        session_source_type="flow_execution",
        for_execution=True,
        execution_flow_id=row.flow_id,
        session_source_id=str(run.id),
        started_at=datetime.now(UTC) - timedelta(minutes=age),
    )


def _assert_hidden(client: TestClient, thread: UUID, runtime: UUID) -> None:
    """Hidden sessions give no fallback control, identity or activity metadata."""
    for alias in (str(runtime), f"thread-{thread}"):
        assert (
            client.get("/sessions/resolve", params={"session_id": alias}).status_code
            == 404
        )
    assert client.get(f"{THREADS}/{thread}").status_code == 404
    for suffix in ("control", "progress", "activity", "turns", "requests", ""):
        path = f"{RUNTIMES}/{runtime}" + (f"/{suffix}" if suffix else "")
        result = client.get(path)
        assert result.status_code == 404, path
        assert str(runtime) not in result.text
    result = client.get(RUNTIMES, params={"session_ids": str(runtime)}).json()
    assert result["total"] == 0 and not result["items"]


def test_bound_runtime_history(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read both aliases and the legacy page from each current membership."""
    peer = _colleague(db_session, test_user.account_id, role_name="admin")
    flow = _flow(db_session, test_user)
    ordinary = _thread(db_session, test_user, flow)
    shared = _bind(db_session, ordinary, 2)
    private = _thread(db_session, test_user, host)
    runtime = _bind(db_session, private, 0)
    query = {"session_source_type": "flow_execution", "limit": "1", "sort": "started"}

    def shared_only(client: TestClient) -> None:
        """The page and exact count include only the ordinary flow."""
        page = client.get(RUNTIMES, params=query).json()
        assert page["total"] == 1 and not page["has_more"]
        assert [item["id"] for item in page["items"]] == [str(shared.id)]
        assert client.get(f"{RUNTIMES}/{shared.id}/control").status_code == 200
        for alias in (str(shared.id), f"thread-{ordinary.id}"):
            resolved = client.get("/sessions/resolve", params={"session_id": alias})
            assert resolved.json()["id"] == str(shared.id)
        _assert_hidden(client, private.id, runtime.id)

    client = _reader(api, test_user)
    shared_only(client)
    _switch(db_session, test_user, False)
    shared_only(client)
    _switch(db_session, test_user, True)
    page = client.get(RUNTIMES, params=query).json()
    assert page["total"] == 2 and page["has_more"]
    assert page["items"][0]["id"] == str(runtime.id)
    second = client.get(RUNTIMES, params={**query, "offset": "1"}).json()
    assert second["items"][0]["id"] == str(shared.id)
    assert client.get(f"{RUNTIMES}/{runtime.id}/control").status_code == 200
    for alias in (str(runtime.id), f"thread-{private.id}"):
        assert client.get("/sessions/resolve", params={"session_id": alias}).json()[
            "id"
        ] == str(runtime.id)
    assert client.get(THREADS, params={"flow_id": str(host.id)}).json()[0]["can_write"]
    policy = agent_settings.get(db_session, test_user.account_id)
    assert policy is not None
    # Disabling new turns preserves history for the eligible owner.
    policy.enabled = False
    agent_settings.store(db_session, policy, test_user.id, "agent.configure")
    assert client.get(RUNTIMES, params=query).json()["total"] == 2
    private_page = client.get(THREADS, params={"flow_id": str(host.id)}).json()
    assert [item["id"] for item in private_page] == [str(private.id)]
    assert not private_page[0]["can_write"]
    assert client.get(f"{RUNTIMES}/{runtime.id}/control").status_code == 200
    for alias in (str(runtime.id), f"thread-{private.id}"):
        result = client.get("/sessions/resolve", params={"session_id": alias}).json()
        assert result["id"] == str(runtime.id) and not result["can_continue"]
    _assert_hidden(_reader(api, peer), private.id, runtime.id)
    client = _reader(api, test_user)
    policy.enabled = True
    agent_settings.store(db_session, policy, test_user.id, "agent.configure")
    with monkeypatch.context() as patch:
        patch.setenv("PRELOOP_AGENT_ROLLOUT", "internal")
        shared_only(client)
    with monkeypatch.context() as patch:
        patch.setattr(test_user, "_auth_impersonated", True, raising=False)
        shared_only(client)
    monkeypatch.delenv("PRELOOP_AGENT")
    shared_only(client)
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    _switch(db_session, test_user, False)
    shared_only(client)
    shared_only(_reader(api, peer))
    _switch(db_session, peer, True)
    shared_only(_reader(api, peer))
    _assert_hidden(_reader(api, test_viewer_user), private.id, runtime.id)


def test_bounded_queries_for_conversation_page(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Classic reads flow names and running states in batches."""
    monkeypatch.delenv("PRELOOP_AGENT")
    flow = _flow(db_session, test_user)
    for i in range(5):
        _bind(db_session, _thread(db_session, test_user, flow), i)
    client = _reader(api, test_user)
    statements: list[str] = []

    def record(*args: Any) -> None:
        """Count reads without recording data or parameters."""
        if args[2].lstrip().startswith("SELECT"):
            statements.append(args[2])

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        assert len(_page(client)) == 5
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) <= 3


def test_hosted_worker_keeps_owner_and_recovered_session(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
) -> None:
    """Keep the owner's runtime through a background monitor handoff."""
    db = db_session
    _switch(db, test_user, True)
    thread = _thread(db, test_user, host)
    runtime = _bind(db, thread, 0)
    run = crud_flow_execution.get(db, id=thread.execution_id)
    assert run
    worker = FlowExecutionOrchestrator(
        db, host.id, {"_conversation_owner_user_id": str(test_user.id)}, AsyncMock()
    )
    worker.flow = host
    with (
        patch.object(worker, "execution_log", run),
        patch("preloop.plugins.base.get_plugin_manager"),
        patch("preloop.services.flow_orchestrator.emit_account_event") as emit,
        patch.object(
            crud_api_key, "create_runtime_key", side_effect=RuntimeError
        ) as issue,
    ):
        assert worker._create_temporary_api_token() == (None, None)
        issue.assert_called_once()
        assert issue.call_args.kwargs["user_id"] == thread.owner_user_id
        context = issue.call_args.kwargs["context_data"]
        assert context["conversation_id"] == str(thread.id)
        assert context["runtime_session_id"] == str(runtime.id)
        assert context["runtime_attempt_id"] == str(run.runtime_attempt_id)

        _switch(db, test_user, False)
        monitor = FlowExecutionOrchestrator(db, host.id, {}, AsyncMock())
        monitor.flow = models.Flow(
            id=host.id, account_id=host.account_id, name=host.name
        )
        ended = datetime.now(UTC)
        with patch.object(monitor, "execution_log", run):
            closed = monitor._sync_runtime_session(ended_at=ended)
        assert closed and closed.id == runtime.id
        assert closed.ended_at == ended.replace(tzinfo=None)
        emit.assert_not_called()
        issue.assert_called_once()
    _assert_hidden(_reader(api, test_user), thread.id, runtime.id)


def test_unbound_host_has_no_public_fallback(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
) -> None:
    """An execution id is insufficient proof of conversation ownership."""
    _switch(db_session, test_user, True)
    run = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate.model_validate(
            dict(flow_id=host.id, status="RUNNING", trigger_event_details={})
        ),
    )
    runtime = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="flow_execution",
        for_execution=True,
        execution_flow_id=host.id,
        session_source_id=str(run.id),
        started_at=datetime.now(UTC),
    )
    client = _reader(api, test_user)
    assert not client.get(RUNTIMES).json()["items"]
    assert client.get(f"{RUNTIMES}/{runtime.id}/control").status_code == 404
    assert (
        client.get(
            "/sessions/resolve", params={"session_id": str(runtime.id)}
        ).status_code
        == 404
    )


def test_private_alias_read_paths(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deny even an owner after losing access, with no inherited reader scope."""
    db = db_session
    _switch(db, test_user, True)
    peer = _colleague(db, test_user.account_id, role_name="admin")
    _switch(db, peer, True)
    row = _thread(db, test_user, host)
    runtime = _bind(db, row, 0)
    account_id = str(row.account_id)
    crud_runtime_session.assign_spawn_alias(
        db,
        session=runtime,
        alias="review",
        principal_type="flow_execution",
        principal_id=str(row.execution_id),
    )
    crud_session_search_document.replace_source_chunks(
        db,
        account_id=account_id,
        runtime_session_id=runtime.id,
        source_kind="session_summary",
        source_id=str(runtime.id),
        occurred_at=datetime.now(UTC),
        chunks=[SessionSearchChunk(content="Example")],
    )
    expired, _ = crud_api_key.create_runtime_key(
        db,
        account_id=row.account_id,
        user_id=test_user.id,
        name="Inactive fixture",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    spawn, _ = session_supervision.create_spawn(
        db,
        account_id=account_id,
        supervisor_key_id=UUID(str(expired.id)),
        parent_session_id=runtime.id,
        alias="review",
        finalized_at=datetime.now(UTC).replace(tzinfo=None),
    )

    def check(user: models.User, allowed: bool) -> None:
        """Check the attach refusal and the owner's inert stored metadata."""
        bind_reader(db, account_id=account_id, user_id=user.id)
        decision = websockets._authorize_session_attach(
            db, user=user, runtime_session_id=str(runtime.id), execution_id=None
        )
        # General attach never follows a private session, not even for its
        # owner; the owner refreshes through the protected event cursor.
        assert decision.get("error") == 404
        assert (
            bool(
                crud_flow_execution.get_without_workspace(
                    db, row.execution_id, account_id=account_id
                )
            )
            == allowed
        )
        assert (
            bool(
                crud_runtime_session.resolve_alias(
                    db, account_id=account_id, alias="review"
                )
            )
            == allowed
        )
        ids = [str(runtime.id)]
        family, truncated = session_discovery.family_ids(
            db, account_id=account_id, session_ids=ids, limit=1
        )
        identities = crud_session_search_document.session_identities(
            db, account_id=account_id, session_ids=ids
        )
        assert family == list(identities) == (ids if allowed else [])
        assert not truncated
        assert crud_session_search_document.count_for_session(
            db, account_id=account_id, runtime_session_id=runtime.id
        ) == int(allowed)
        assert (
            bool(session_supervision.tree_sessions(db, account_id, runtime.id))
            == allowed
        )
        assert (
            bool(session_supervision.worker_by_spawn(db, account_id, spawn.id))
            == allowed
        )
        assert bool(session_supervision.worker_results(db, account_id)) == allowed
        assert session_supervision.worker_result_counts(db, account_id)["all"] == int(
            allowed
        )

    check(test_user, True)
    bind_reader(db, account_id=account_id, user_id=test_user.id)
    assert not crud_runtime_session.get_account_session(
        db, account_id=account_id, runtime_session_id=str(runtime.id)
    )
    check(peer, False)
    client = _reader(api, test_user)
    with monkeypatch.context() as patch:
        patch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: (
                account_hooks.Decision("deny")
                if action == "view_flows"
                else account_hooks.ALLOW
            ),
        )
        check(test_user, False)
        assert _page(client) == []
        _assert_hidden(client, row.id, runtime.id)
    _switch(db, test_user, False)
    check(test_user, False)


def test_model_page_excludes_private_sessions(
    db_session: Session,
    test_user: models.User,
    host: models.Flow,
) -> None:
    """The optimized model ranking also excludes private rows before limit + 1."""
    db = db_session
    shared = _bind(db, _thread(db, test_user, _flow(db, test_user)), 2)
    private = _bind(db, _thread(db, test_user, host), 1)
    account_id = str(test_user.account_id)
    for runtime in (shared, private):
        crud_api_usage.log_gateway_request(
            db,
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=0.1,
            user_id=str(test_user.id),
            account_id=account_id,
            ai_model_id=str(host.ai_model_id),
            runtime_session_id=str(runtime.id),
        )
    bind_user(db, test_user)
    page = crud_runtime_session.list_account_sessions(
        db, account_id=account_id, ai_model_id=str(host.ai_model_id), limit=1
    )
    assert page["total"] == 1 and not page["has_more"]
    assert [str(item["id"]) for item in page["items"]] == [str(shared.id)]
    assert crud_runtime_session.count_active_sessions(db, account_id=account_id) == 1

    def counts() -> dict[str, int]:
        return crud_runtime_session.count_active_sessions_by_model(
            db, account_id=account_id, ai_model_ids=[str(host.ai_model_id)]
        )

    assert counts() == {str(host.ai_model_id): 1}
    # Even an ordinary execution can inherit a private parent's veto.
    # A cycle on the other lineage edge must not loop or grant visibility.
    crud_runtime_session.update(
        db,
        db_obj=shared,
        obj_in={"parent_session_id": private.id, "root_session_id": shared.id},
    )

    assert counts() == {}
    # Only the canonical private binding is eligible for the owner exception.
    with patch.object(
        agent_settings, "history_owner", return_value=(test_user.id, host.id)
    ):
        assert counts() == {str(host.ai_model_id): 1}


def test_page_recovers_terminal_states(
    api: FastAPI,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A valid checkpoint pair, a missing one and a failure stay distinct."""
    db = db_session
    flow = _flow(db, test_user)
    expected = {}
    for state in ("stopped", "expired", "failed"):
        row = _thread(db, test_user, flow)
        _bind(db, row, 1)
        run = crud_flow_execution.get(db, id=row.execution_id)
        assert run is not None
        values: dict[str, Any] = {
            "status": "FAILED" if state == "failed" else "SUCCEEDED"
        }
        if state == "stopped":
            for kind in ("workspace", "native_session"):
                artifact = flow_artifact.store(
                    db,
                    quota_bytes=100,
                    values={
                        "account_id": row.account_id,
                        "flow_id": flow.id,
                        "thread_id": str(row.id),
                        "execution_id": run.id,
                        "kind": kind,
                        "ciphertext": b"fixture",
                        "manifest": {},
                        "manifest_sha256": "0" * 64,
                        "expires_at": datetime.now(UTC) + timedelta(days=1),
                    },
                )
            values["cli_session"] = {
                "agent_type": "opencode",
                "session_id": "ses_example",
                "artifact_reference": {"artifact_id": str(artifact.id)},
            }
        crud_flow_execution.update(db, run, values)
        expected[str(row.id)] = "stopped" if state == "stopped" else "failed"
    response = _reader(api, test_user).get(THREADS)
    assert {item["id"]: item["state"] for item in response.json()} == expected
