"""Attempts with a stopped key are counted, and only counted."""

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_user_from_token_if_valid_sync
from preloop.models import models
from preloop.models.crud import crud_api_key, crud_refused_credential
from preloop.services.model_gateway_auth import authenticate_bearer_token


def _agent(db: Session, user: models.User) -> models.ManagedAgent:
    agent = models.ManagedAgent(
        account_id=user.account_id,
        owner_user_id=user.id,
        display_name="Example agent",
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=f"example-{uuid.uuid4()}",
        lifecycle_state="active",
        last_seen_at=datetime.now(timezone.utc).replace(tzinfo=None),
        lifecycle_updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(agent)
    db.flush()
    return agent


def _key(
    db: Session, user: models.User, agent: models.ManagedAgent | None = None
) -> tuple[models.ApiKey, str]:
    return crud_api_key.create_runtime_key(
        db,
        name=f"Example key {uuid.uuid4()}",
        account_id=user.account_id,
        user_id=user.id,
        context_data={"managed_agent_id": str(agent.id)} if agent else None,
    )


def _audits(db: Session, user: models.User) -> int:
    return (
        db.scalar(
            select(func.count()).where(
                models.AuditLog.account_id == user.account_id,
                models.AuditLog.action == "stopped_key_refused",
            )
        )
        or 0
    )


def test_a_paused_agent_that_keeps_trying_is_counted_once_in_the_audit_log(
    db_session: Session, test_user: models.User
) -> None:
    """Each attempt counts, over all keys. The log gets one row for each key."""
    agent = _agent(db_session, test_user)
    tokens = [_key(db_session, test_user, agent)[1] for _ in range(2)]

    def seen() -> dict[str, Any] | None:
        return crud_refused_credential.for_agent(
            db_session, account_id=test_user.account_id, managed_agent_id=agent.id
        )

    for token in tokens:
        assert get_user_from_token_if_valid_sync(token, db_session) is not None
    assert seen() is None

    agent.lifecycle_state = "suspended"
    db_session.flush()
    for token in [tokens[0]] * 5 + [tokens[1]]:
        assert get_user_from_token_if_valid_sync(token, db_session) is None
    refused = seen()
    assert refused is not None
    assert refused["count"] == 6
    assert refused["first_at"] <= refused["last_at"]
    assert _audits(db_session, test_user) == 2

    crud_refused_credential.clear_agent(
        db_session, account_id=test_user.account_id, managed_agent_id=agent.id
    )
    agent.lifecycle_state = "active"
    db_session.flush()
    assert get_user_from_token_if_valid_sync(tokens[0], db_session) is not None
    assert seen() is None


def test_an_older_key_that_names_its_agent_by_identity_counts_too(
    db_session: Session, test_user: models.User
) -> None:
    """Otherwise a paused agent with such a key would look quiet."""
    agent = _agent(db_session, test_user)
    _, token = crud_api_key.create_runtime_key(
        db_session,
        name=f"Example key {uuid.uuid4()}",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={
            "runtime_principal": {"type": "custom", "id": agent.session_source_id}
        },
    )
    agent.lifecycle_state = "suspended"
    db_session.flush()
    assert get_user_from_token_if_valid_sync(token, db_session) is None
    refused = crud_refused_credential.for_agent(
        db_session, account_id=test_user.account_id, managed_agent_id=agent.id
    )
    assert refused is not None
    assert refused["count"] == 1


@pytest.mark.asyncio
async def test_a_refused_model_call_counts_once(
    db_session: Session, test_user: models.User
) -> None:
    """The gateway looks a refused key up twice; that is still one attempt."""
    key, token = _key(db_session, test_user)
    key.is_active = False
    db_session.flush()
    assert await authenticate_bearer_token(token, db_session) is None
    row = db_session.scalars(
        select(models.RefusedCredential).where(
            models.RefusedCredential.api_key_id == key.id
        )
    ).one()
    assert (row.refused_count, row.reason) == (1, "key_inactive")


def test_a_deleted_key_that_is_still_tried_is_shown_to_its_owner(
    db_session: Session, test_user: models.User
) -> None:
    """Deleting keeps a fingerprint, and nothing of the key itself."""
    key, token = _key(db_session, test_user)
    name, key_id = key.name, key.id

    def in_use() -> list[models.RefusedCredential]:
        return crud_refused_credential.deleted_in_use(
            db_session, account_id=test_user.account_id, user_id=test_user.id
        )

    assert crud_api_key.delete_for_owner(
        db_session,
        key_id=key_id,
        user_id=test_user.id,
        account_id=test_user.account_id,
    )
    assert in_use() == []
    for _ in range(3):
        assert get_user_from_token_if_valid_sync(token, db_session) is None
    [row] = in_use()
    db_session.refresh(row)
    assert (row.key_name, row.api_key_id, row.refused_count) == (name, key_id, 3)
    assert token not in str(row.__dict__)
    assert _audits(db_session, test_user) == 1


def test_a_token_nobody_issued_leaves_nothing_behind(
    db_session: Session, test_user: models.User
) -> None:
    """Guessing keys must not fill a table."""
    before = db_session.scalar(select(func.count(models.RefusedCredential.id)))
    for _ in range(3):
        assert get_user_from_token_if_valid_sync(uuid.uuid4().hex, db_session) is None
    after = db_session.scalar(select(func.count(models.RefusedCredential.id)))
    assert after == before


def test_the_count_survives_a_request_that_never_commits(db_engine: Engine) -> None:
    """A refused request closes its session. The count is written after that."""
    with Session(db_engine) as db:
        account = models.Account(organization_name="Example")
        db.add(account)
        db.flush()
        user = models.User(
            account_id=account.id,
            username=f"example-{uuid.uuid4()}",
            email=f"{uuid.uuid4()}@example.com",
            is_active=True,
        )
        db.add(user)
        db.flush()
        key, token = _key(db, user)
        key.is_active = False
        db.commit()
        account_id, key_id = account.id, key.id
    try:
        for _ in range(2):
            with Session(db_engine) as db:
                assert get_user_from_token_if_valid_sync(token, db) is None
        with Session(db_engine) as db:
            row = db.scalars(
                select(models.RefusedCredential).where(
                    models.RefusedCredential.api_key_id == key_id
                )
            ).one()
            assert row.refused_count == 2
    finally:
        with Session(db_engine) as db:
            db.delete(db.get(models.Account, account_id))
            db.commit()
