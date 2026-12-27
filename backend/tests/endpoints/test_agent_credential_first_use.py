"""A custom agent's receipt observes completed use of one issued credential."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import crud, models
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService


@pytest.fixture
def receipt(
    db_session: Session, test_user: models.User
) -> models.ManagedAgentCredential:
    """Store metadata only, without generating a usable key."""
    agent = crud.crud_managed_agent.create_custom_agent(
        db_session,
        account_id=test_user.account_id,
        display_name="Example application",
        owner_user_id=test_user.id,
        commit=False,
    )
    key = crud.crud_api_key.create(
        db_session,
        commit=False,
        obj_in=dict(
            name="Example key",
            account_id=test_user.account_id,
            user_id=test_user.id,
            last_used_at=datetime.now(UTC),
            context_data={
                "credential_kind": "managed_agent_durable",
                "managed_agent_id": str(agent.id),
                "runtime_principal": {
                    "type": agent.session_source_type,
                    "id": agent.session_source_id,
                },
            },
        ),
    )
    return crud.crud_managed_agent_credential.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        api_key_id=key.id,
        created_by_user_id=test_user.id,
        name="Example credential",
        commit=False,
    )


def _path(row: models.ManagedAgentCredential) -> str:
    return f"/api/v1/agents/{row.managed_agent_id}/credentials/{row.id}/first-use"


def _usage(db: Session, row: models.ManagedAgentCredential, **changes: Any) -> None:
    """Use the gateway's source principal, distinct from the MCP principal."""
    source = row.managed_agent
    fields = dict(
        account_id=row.account_id,
        api_key_id=row.api_key_id,
        action_type="model_gateway",
        auth_subject_type="api_key",
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.1,
        timestamp=datetime.now(UTC),
        runtime_principal_type=source.session_source_type,
        runtime_principal_id=source.session_source_id,
        total_tokens=12,
        estimated_cost=1.5,
    )
    crud.crud_api_usage.create(db, obj_in=fields | changes, commit=False)


def _tool(db: Session, row: models.ManagedAgentCredential, succeeded: bool) -> None:
    crud.crud_managed_agent.record_mcp_call(
        db,
        account_id=str(row.account_id),
        agent_id=str(row.managed_agent_id),
        api_key_id=str(row.api_key_id),
        succeeded=succeeded,
        elapsed_ms=1,
    )
    db.flush()


def test_completed_calls_only(
    app: FastAPI, db_session: Session, receipt: models.ManagedAgentCredential
) -> None:
    """Authentication, failures and unrelated usage cannot complete either path."""
    client = TestClient(app)
    path = _path(receipt)

    def check(model: bool, mcp: bool) -> None:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "credential_id": str(receipt.id),
            "api_key_id": str(receipt.api_key_id),
            "last_issued_at": receipt.last_issued_at.replace(tzinfo=None).isoformat(),
            "agent_id": str(receipt.managed_agent_id),
            "owner_user_id": str(receipt.managed_agent.owner_user_id),
            "model_succeeded": model,
            "mcp_succeeded": mcp,
        }

    check(False, False)
    _tool(db_session, receipt, False)
    for changes in (
        {"status_code": 502},
        {"status_code": 202},
        {"status_code": 499},
        {"error_class": "network"},
        {"usage_source": "imported"},
        {"meta_data": {"purpose": "session_title"}},
        {"meta_data": {"preview": True}},
        {"timestamp": receipt.last_issued_at - timedelta(seconds=1)},
        {"timestamp": datetime.now(UTC) + timedelta(days=1)},
        {"runtime_principal_id": "custom_other"},
        {"runtime_principal_type": "another"},
        {"action_type": "mcp_tool_call"},
        {"api_key_id": None},
    ):
        _usage(db_session, receipt, **changes)
    tool = {
        "action_type": "mcp_tool_call",
        "runtime_principal_type": "managed_agent",
        "runtime_principal_id": str(receipt.managed_agent_id),
        "endpoint": "/mcp",
    }
    for changes in (
        {"status_code": 202},
        {"action_type": "pending_approval"},
        {"action_type": "mcp_tool"},
        {"timestamp": receipt.last_issued_at - timedelta(seconds=1)},
        {"timestamp": datetime.now(UTC) + timedelta(days=1)},
    ):
        _usage(db_session, receipt, **(tool | changes))
    check(False, False)
    _tool(db_session, receipt, True)
    check(False, True)
    _usage(db_session, receipt)
    check(True, True)
    # A new issue time excludes both prior successes on the very same IDs.
    receipt.last_issued_at = datetime.now(UTC)
    db_session.flush()
    check(False, False)


def test_gateway_writer_first_use(
    app: FastAPI,
    db_session: Session,
    receipt: models.ManagedAgentCredential,
    test_user: models.User,
) -> None:
    """Check the persisted gateway shape without calling a model provider."""
    client = TestClient(app)
    model = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=str(receipt.account_id),
        obj_in={
            "name": "Example model",
            "model_identifier": "example",
            "provider_name": "openai-compatible",
            "api_endpoint": "https://example.com/v1",
            "meta_data": {"gateway": {"enabled": True, "model_alias": "example"}},
        },
        commit=False,
    )
    gateway = OpenAIGatewayService(
        db_session,
        ModelGatewayAuthContext(token="", user=test_user, api_key=receipt.api_key),
    )
    for status, purpose in ((502, None), (200, "example"), (200, None)):
        gateway._record_gateway_request(
            endpoint="/openai/v1/responses",
            method="POST",
            status_code=status,
            duration=0.1,
            ai_model=model,
            requested_model="example",
            response_payload=None,
            upstream_response={"usage": {"input_tokens": 2, "output_tokens": 1}}
            if status == 200
            else None,
            endpoint_kind="responses",
            request_payload={"model": "example", "metadata": {"purpose": purpose}}
            if purpose
            else {"model": "example"},
        )
        result = client.get(_path(receipt))
        assert result.status_code == 200
        assert result.json()["mcp_succeeded"] is False
        assert result.json()["model_succeeded"] is (status == 200 and purpose is None)


def test_current_credential_only(
    app: FastAPI, db_session: Session, receipt: models.ManagedAgentCredential
) -> None:
    """A previous key, wrong agent or foreign account cannot supply evidence."""
    client = TestClient(app)
    path = _path(receipt)
    other = crud.crud_api_key.create(
        db_session,
        commit=False,
        obj_in=dict(
            account_id=receipt.account_id,
            name="Earlier",
            user_id=receipt.created_by_user_id,
        ),
    )
    foreign = crud.crud_account.create(
        db_session, obj_in={"organization_name": "Other workspace"}, commit=False
    )
    _usage(db_session, receipt, api_key_id=other.id)
    _usage(db_session, receipt, account_id=foreign.id)
    for key_id, agent_id, account_id in (
        (other.id, receipt.managed_agent_id, receipt.account_id),
        (receipt.api_key_id, uuid4(), receipt.account_id),
        (receipt.api_key_id, receipt.managed_agent_id, foreign.id),
    ):
        crud.crud_managed_agent.record_mcp_call(
            db_session,
            account_id=str(account_id),
            agent_id=str(agent_id),
            api_key_id=str(key_id),
            succeeded=True,
            elapsed_ms=1,
        )
    db_session.flush()
    result = client.get(path).json()
    assert result["model_succeeded"] is False
    assert result["mcp_succeeded"] is False
    _usage(db_session, receipt)
    result = client.get(path).json()
    assert result["model_succeeded"] is True
    assert result["mcp_succeeded"] is False


@pytest.mark.parametrize("route", ["tools", "models"])
def test_a_recorded_call_ends_setup(
    app: FastAPI,
    db_session: Session,
    receipt: models.ManagedAgentCredential,
    test_user: models.User,
    route: str,
) -> None:
    """An agent added with a key has no enrollment; its calls prove the setup."""
    from preloop.models.crud import crud_managed_agent_enrollment as enrollments

    client = TestClient(app)
    path = f"/api/v1/agents/{receipt.managed_agent_id}"
    account, agent = str(receipt.account_id), str(receipt.managed_agent_id)

    def routes() -> dict[str, set[str]]:
        return enrollments.recorded_routes(
            db_session, account_id=account, agent_ids=[agent]
        )

    _tool(db_session, receipt, False)
    _usage(db_session, receipt, status_code=404)
    assert routes() == {}
    assert client.get(path).json()["agent"]["onboarding_state"] == "incomplete"
    if route == "tools":
        _tool(db_session, receipt, True)
    else:
        _usage(db_session, receipt)
        db_session.flush()
    assert routes() == {agent: {route}}
    body = client.get(path).json()["agent"]
    assert body["onboarding_state"] == (
        "mcp_proxy_only" if route == "tools" else "gateway_only"
    )
    assert body["mcp_proxy_configured"] is (route == "tools")
    # A setup started after those calls has to prove itself again.
    db_session.add(
        models.ManagedAgentEnrollment(
            account_id=receipt.account_id,
            managed_agent_id=receipt.managed_agent_id,
            enrollment_type="cli_managed_config",
            status="cancelled",
            created_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
        )
    )
    db_session.flush()
    assert routes() == {}


def test_unavailable_binding(
    app: FastAPI,
    db_session: Session,
    receipt: models.ManagedAgentCredential,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recheck visibility, account membership, owner and binding on each poll."""
    client = TestClient(app)
    path = _path(receipt)
    _tool(db_session, receipt, True)
    assert client.get(path).status_code == 200
    assert client.get(path.replace(str(receipt.id), str(uuid4()))).status_code == 403
    assert (
        client.get(
            path.replace(str(receipt.managed_agent_id), str(uuid4()))
        ).status_code
        == 403
    )
    with monkeypatch.context() as patch:
        patch.setattr("preloop.api.endpoints.account.filter_viewable", lambda *_: [])
        assert client.get(path).status_code == 403
    with monkeypatch.context() as patch:
        patch.setattr(test_user, "_auth_api_key", object(), raising=False)
        assert client.get(path).status_code == 403

    for denied in ("view_agents", "manage_own_agents"):

        def deny_permission(
            db: Session, user: models.User, permission: str, blocked: str = denied
        ) -> None:
            if permission == blocked:
                raise HTTPException(403)

        with monkeypatch.context() as patch:
            patch.setattr(
                "preloop.api.endpoints.account.ensure_permission_in_oss",
                deny_permission,
            )
            assert client.get(path).status_code == 403

    foreign = crud.crud_account.create(
        db_session, obj_in={"organization_name": "Other workspace"}, commit=False
    )
    key = receipt.api_key
    agent = receipt.managed_agent
    context = key.context_data
    assert context is not None
    for target, attr, value in (
        (key, "expires_at", datetime.now(UTC) - timedelta(minutes=1)),
        (key, "is_active", False),
        (key, "context_data", context | {"managed_agent_id": str(uuid4())}),
        (key, "context_data", context | {"runtime_principal": {"id": "other"}}),
        (key, "user_id", None),
        (key, "account_id", foreign.id),
        (key, "credential_type", "restricted_runtime"),
        (receipt, "account_id", foreign.id),
        (receipt, "last_issued_at", datetime.now(UTC) + timedelta(days=1)),
        (receipt, "status", "revoked"),
        (receipt, "revoked_at", datetime.now(UTC)),
        (receipt, "created_by_user_id", None),
        (agent, "lifecycle_state", "paused"),
        (agent, "owner_user_id", None),
        (test_user, "is_active", False),
        (test_user.account, "is_active", False),
    ):
        original = getattr(target, attr)
        setattr(target, attr, value)
        db_session.flush()
        assert client.get(path).status_code == 403, attr
        setattr(target, attr, original)
        db_session.flush()


def test_other_members_cannot_read_the_receipt(
    app: FastAPI,
    db_session: Session,
    receipt: models.ManagedAgentCredential,
    test_viewer_user: models.User,
) -> None:
    """Even a visible agent's owner cannot check a different member's key."""
    client = TestClient(app)
    path = _path(receipt)
    owner = crud.crud_user.create(
        db_session,
        obj_in={
            "account_id": receipt.account_id,
            "username": "other",
            "email": "other@example.com",
            "is_active": True,
            "user_source": "local",
        },
        commit=False,
    )
    _tool(db_session, receipt, True)
    receipt.managed_agent.owner_user_id = owner.id
    db_session.flush()
    assert client.get(path).json()["mcp_succeeded"] is True
    owner.is_active = False
    db_session.flush()
    assert client.get(path).status_code == 403
    owner.is_active = True
    db_session.flush()
    app.dependency_overrides[get_current_active_user] = lambda: owner
    assert client.get(path).status_code == 403
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    assert client.get(path).status_code == 403
