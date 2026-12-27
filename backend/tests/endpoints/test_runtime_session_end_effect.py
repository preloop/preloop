"""What ending a session leaves running, and what was refused after a stop."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from tests.permission_helpers import grant_permission


def _agent(db: Session, user: models.User) -> models.ManagedAgent:
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = models.ManagedAgent(
        account_id=user.account_id,
        owner_user_id=user.id,
        display_name="Example agent",
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=f"example-{uuid.uuid4()}",
        lifecycle_state="active",
        last_seen_at=now,
        lifecycle_updated_at=now,
    )
    db.add(agent)
    db.flush()
    return agent


def _session(
    db: Session, user: models.User, agent: Optional[models.ManagedAgent]
) -> models.RuntimeSession:
    row = models.RuntimeSession(
        account_id=user.account_id,
        session_source_type="custom",
        session_source_id=agent.session_source_id if agent else "nobody",
        started_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row


def _key(
    db: Session,
    user: models.User,
    context: dict[str, Any],
    expires_at: Optional[datetime] = None,
) -> tuple[models.ApiKey, str]:
    return crud.crud_api_key.create_runtime_key(
        db,
        name=f"Example key {uuid.uuid4()}",
        account_id=user.account_id,
        user_id=user.id,
        context_data=context,
        expires_at=expires_at,
    )


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("own", True),
        ("principal", True),
        ("session", False),
        ("expired", False),
        ("off", False),
        ("other_agent", False),
    ],
)
def test_end_effect_says_whether_the_agents_key_outlives_the_session(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    kind: str,
    expected: bool,
) -> None:
    """Only a working key that no session owns keeps the agent going."""
    grant_permission(db_session, test_user, "manage_own_agents")
    agent = _agent(db_session, test_user)
    session = _session(db_session, test_user, agent)
    context: dict[str, Any] = {"managed_agent_id": str(agent.id)}
    if kind == "session":
        context["runtime_session_id"] = str(session.id)
    if kind == "other_agent":
        context["managed_agent_id"] = str(_agent(db_session, test_user).id)
    if kind == "principal":
        context = {
            "runtime_principal": {"type": "custom", "id": agent.session_source_id}
        }
    key, _ = _key(
        db_session,
        test_user,
        context,
        datetime.now(UTC) - timedelta(hours=1) if kind == "expired" else None,
    )
    if kind == "off":
        crud.crud_api_key.deactivate(db_session, key_id=key.id)
    answer = client.get(f"/api/v1/runtime-sessions/{session.id}/end-effect")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["key_keeps_working"] is expected
    assert body["agent"] == {
        "id": str(agent.id),
        "name": "Example agent",
        "can_pause": True,
    }


def test_end_effect_does_not_guess_without_an_agent(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """No agent means no claim either way, and another account sees nothing."""
    session = _session(db_session, test_user, None)
    answer = client.get(f"/api/v1/runtime-sessions/{session.id}/end-effect")
    assert answer.json() == {"key_keeps_working": None, "agent": None}
    missing = client.get(f"/api/v1/runtime-sessions/{uuid.uuid4()}/end-effect")
    assert missing.status_code == 404


def test_a_paused_agents_page_counts_what_was_refused(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The agent read names refused attempts, and resuming starts over."""
    grant_permission(db_session, test_user, "manage_own_agents")
    agent = _agent(db_session, test_user)
    key, _ = _key(db_session, test_user, {"managed_agent_id": str(agent.id)})
    paused = client.patch(
        f"/api/v1/agents/{agent.id}", json={"lifecycle_action": "suspend"}
    )
    assert paused.status_code == 200, paused.text

    def refused() -> Any:
        answer = client.get(f"/api/v1/agents/{agent.id}")
        assert answer.status_code == 200, answer.text
        return answer.json()["refused_attempts"]

    assert refused() is None
    for _ in range(3):
        crud.crud_refused_credential.record(
            db_session, key, detail="Managed agent is not active"
        )
    # Counted once the refused request's own transaction is over.
    db_session.commit()
    seen = refused()
    assert seen["count"] == 3
    assert seen["last_at"]
    resumed = client.patch(
        f"/api/v1/agents/{agent.id}", json={"lifecycle_action": "resume"}
    )
    assert resumed.status_code == 200, resumed.text
    assert refused() is None


def test_deleted_keys_still_in_use_are_listed(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A deleted key that is still tried is named; a quiet one is not."""
    key, value = _key(db_session, test_user, {})
    quiet, _ = _key(db_session, test_user, {})
    name = key.name
    for row in (key, quiet):
        assert client.delete(f"/api/v1/auth/api-keys/{row.id}").status_code < 300
    assert client.get("/api/v1/auth/api-keys/deleted-in-use").json() == []
    crud.crud_refused_credential.record_unknown(db_session, value)
    db_session.commit()
    rows = client.get("/api/v1/auth/api-keys/deleted-in-use").json()
    assert [(row["name"], row["refused_count"]) for row in rows] == [(name, 1)]
    assert value not in str(rows)
