"""A new agent's page and the session list, also after a model was renamed."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_usage,
    crud_runtime_session,
)
from preloop.models.crud.base import CRUDBase

KIND = "claude_code"


def _create(db: Session, model: Any, **values: Any) -> Any:
    return CRUDBase(model).create(db, obj_in=values, commit=False)


def _agent(db: Session, user: models.User, principal: str) -> str:
    """Enroll an agent that has not started a session yet."""
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = _create(
        db,
        models.ManagedAgent,
        account_id=user.account_id,
        owner_user_id=user.id,
        display_name="Example agent",
        agent_kind=KIND,
        session_source_type=KIND,
        session_source_id=principal,
        lifecycle_updated_at=now,
        last_seen_at=now,
    )
    return str(agent.id)


def _session(db: Session, user: models.User, principal: str, **values: Any) -> str:
    row = _create(
        db,
        models.RuntimeSession,
        account_id=user.account_id,
        **{
            "session_source_type": KIND,
            "session_source_id": str(uuid4()),
            "runtime_principal_type": KIND,
            "runtime_principal_id": principal,
            "started_at": datetime.now(UTC) - timedelta(minutes=1),
            **values,
        },
    )
    return str(row.id)


def _private_history(db: Session, user: models.User, principal: str) -> str:
    """Give the account a private conversation run under the same principal."""
    flow = _create(
        db,
        models.Flow,
        account_id=user.account_id,
        name="Example private host",
        prompt_template="",
        agent_config={},
        is_enabled=True,
        builtin_agent=True,
    )
    run = _create(db, models.FlowExecution, flow_id=flow.id, status="SUCCEEDED")
    return _session(
        db,
        user,
        principal,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
    )


def _renamed_model(db: Session, user: models.User) -> None:
    """Store a model whose usage was partly recorded under an older name."""
    crud_ai_model.create(
        db,
        obj_in=dict(
            name="Example model",
            account_id=user.account_id,
            provider_name="openai",
            model_identifier="example-new",
            model_parameters={},
            meta_data={
                "gateway": {
                    "enabled": True,
                    "previous_aliases": ["openai/example-old"],
                }
            },
        ),
    )


def _request(db: Session, user: models.User, session_id: str, principal: str) -> None:
    crud_api_usage.log_gateway_request(
        db,
        endpoint="/example",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(user.id),
        account_id=str(user.account_id),
        runtime_session_id=session_id,
        runtime_principal_type=KIND,
        runtime_principal_id=principal,
        model_alias="openai/example-old",
        total_tokens=10,
        estimated_cost=1.0,
    )


@pytest.mark.parametrize("renamed", [False, True], ids=["original", "renamed"])
@pytest.mark.parametrize("private", [False, True], ids=["ordinary", "private"])
@pytest.mark.parametrize("sessions", [0, 1, 2])
def test_new_agent_page(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    sessions: int,
    private: bool,
    renamed: bool,
) -> None:
    """The page opens before any request and never lists private sessions."""
    db = db_session
    principal = f"example-{uuid4()}"
    agent_id = _agent(db, test_user, principal)
    visible = {_session(db, test_user, principal) for _ in range(sessions)}
    if private:
        _request(db, test_user, _private_history(db, test_user, principal), principal)
    if renamed:
        _renamed_model(db, test_user)
    db.flush()

    response = client.get(f"/api/v1/agents/{agent_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["session_total"] == sessions
    assert {row["id"] for row in body["sessions"]} == visible


@pytest.mark.parametrize("renamed", [False, True], ids=["original", "renamed"])
@pytest.mark.parametrize("min_requests", [None, 1, 2])
def test_session_totals_count_only_their_own_requests(
    db_session: Session,
    test_user: models.User,
    min_requests: int | None,
    renamed: bool,
) -> None:
    """A rename changes the shown name, never the rows a session adds up."""
    db = db_session
    requests = {_session(db, test_user, "example"): count for count in (2, 3)}
    hidden = _private_history(db, test_user, "example")
    for key, count in {**requests, hidden: 4}.items():
        for _ in range(count):
            _request(db, test_user, key, "example")
    if renamed:
        _renamed_model(db, test_user)
    db.flush()

    page = crud_runtime_session.list_account_sessions(
        db,
        account_id=str(test_user.account_id),
        limit=3,
        min_requests=min_requests,
    )

    assert page["total"] == 2
    assert {
        str(row["id"]): (
            row["total_requests"],
            row["total_tokens"],
            row["estimated_cost"],
        )
        for row in page["items"]
    } == {key: (count, count * 10, count) for key, count in requests.items()}
    assert {row["latest_model_alias"] for row in page["items"]} == {
        "openai/example-new" if renamed else "openai/example-old"
    }
