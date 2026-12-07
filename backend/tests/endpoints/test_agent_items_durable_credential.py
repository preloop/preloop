"""The ``/agents/items`` routes accept the agent's durable credential.

Onboarding installs a durable managed-agent credential for the Claude Code
hooks. The bridge, ``preloop needs``, ``needs ack``, ``needs --expire`` and the
answer-note pickup present that same credential, so every route they call has
to authenticate it the way ``/agents/permission-check`` does. These tests run
the whole application (middleware included) with a real key, nothing patched
on the authentication path.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, AsyncIterator, Iterator
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_managed_agent_credential,
    crud_user,
)
from preloop.services.approval_service import ApprovalService

pytestmark = pytest.mark.asyncio

BASE = "/api/v1/agents/items"
REPOSITORY = {"remote": "github.com/example/app"}


class DurableWorld:
    """A flagged account whose agent holds an onboarding-style durable key."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        suffix = uuid.uuid4().hex[:10]
        with Session(engine) as db:
            account = models.Account(
                organization_name=f"Durable {suffix}",
                meta_data={"human_items_enabled": True},
            )
            db.add(account)
            db.commit()
            self.account_id = account.id
        self.user_id, self.agent_id, self.token = self.onboard()
        with Session(engine) as db:
            db.add(
                models.ApprovalWorkflow(
                    account_id=self.account_id,
                    name="Single",
                    approval_type="manual",
                    is_default=True,
                    approvals_required=1,
                    approver_user_ids=[self.user_id],
                )
            )
            db.commit()

    def onboard(self) -> tuple[uuid.UUID, uuid.UUID, str]:
        """A user, their Claude Code agent and its durable credential."""
        suffix = uuid.uuid4().hex[:10]
        now = datetime.now(UTC)
        with Session(self.engine) as db:
            user = crud_user.create(
                db,
                obj_in={
                    "account_id": self.account_id,
                    "email": f"owner-{suffix}@example.com",
                    "username": f"owner-{suffix}",
                    "full_name": "Jane Doe",
                    "is_active": True,
                    "email_verified": True,
                    "hashed_password": "x",
                    "user_source": "local",
                },
            )
            db.flush()
            agent = models.ManagedAgent(
                account_id=self.account_id,
                owner_user_id=user.id,
                agent_kind="claude_code",
                session_source_type="claude_code",
                session_source_id=f"claude-code-{suffix}",
                display_name="Managed claude-code",
                lifecycle_state="active",
                lifecycle_updated_at=now,
                last_seen_at=now,
            )
            db.add(agent)
            db.flush()
            key, token = crud_api_key.create_runtime_key(
                db,
                name=f"Managed app {agent.id}",
                account_id=self.account_id,
                user_id=user.id,
                scopes=["mcp:read", "mcp:write"],
                key_value=f"agt_{uuid.uuid4().hex}",
                context_data={
                    "managed_agent_id": str(agent.id),
                    "credential_kind": "managed_agent_durable",
                    "runtime_principal": {
                        "type": "claude_code",
                        "id": agent.session_source_id,
                        "name": "Managed claude-code",
                        "user_id": str(user.id),
                    },
                },
                commit=False,
            )
            crud_managed_agent_credential.create_for_agent(
                db,
                account_id=self.account_id,
                agent_id=agent.id,
                api_key_id=key.id,
                created_by_user_id=user.id,
                name="Unattended app credential",
                scopes=key.scopes,
                key_prefix=key.key_prefix,
                commit=False,
            )
            db.commit()
            return user.id, agent.id, token

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def set_agent_state(self, state: str) -> None:
        with Session(self.engine) as db:
            agent = db.get(models.ManagedAgent, self.agent_id)
            assert agent is not None
            agent.lifecycle_state = state
            db.commit()

    def cleanup(self) -> None:
        with Session(self.engine) as db:
            db.query(models.Account).filter(
                models.Account.id == self.account_id
            ).delete(synchronize_session=False)
            db.commit()


@pytest.fixture
def mocked_side_effects() -> Iterator[None]:
    with (
        patch.object(ApprovalService, "send_notifications", AsyncMock()),
        patch.object(ApprovalService, "_broadcast_pending", AsyncMock()),
        patch.object(ApprovalService, "_broadcast_approval_update", AsyncMock()),
        patch(
            "preloop.services.approval_helper._deliver_question_in_band",
            AsyncMock(return_value=False),
        ),
    ):
        yield


@pytest_asyncio.fixture
async def world(
    approval_db_engine: Engine, mocked_side_effects: None
) -> AsyncIterator[DurableWorld]:
    created = DurableWorld(approval_db_engine)
    try:
        yield created
    finally:
        created.cleanup()


@pytest_asyncio.fixture
async def api() -> AsyncIterator[httpx.AsyncClient]:
    from preloop.api.app import create_app

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


async def _file(api: httpx.AsyncClient, world: DurableWorld) -> dict[str, Any]:
    response = await api.post(
        BASE,
        json={
            "question": "Which region?",
            "options": ["eu", "us"],
            "repository": REPOSITORY,
            "dialog_shown": True,
        },
        headers=world.auth,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_every_items_route_accepts_the_durable_credential(
    api: httpx.AsyncClient, world: DurableWorld
) -> None:
    filed = await _file(api, world)
    item_id = filed["id"]

    listed = await api.get(BASE, headers=world.auth)
    assert listed.status_code == 200, listed.text
    assert item_id in [item["id"] for item in listed.json()["items"]]

    read = await api.get(
        f"{BASE}/{item_id}",
        headers={**world.auth, "X-Preloop-Item-Token": filed["token"]},
    )
    assert read.status_code == 200, read.text

    answered = await api.post(
        f"{BASE}/{item_id}/terminal-answer",
        json={"token": filed["token"], "answer": "eu"},
        headers=world.auth,
    )
    assert answered.status_code == 200, answered.text

    acked = await api.post(f"{BASE}/{item_id}/ack", json={}, headers=world.auth)
    assert acked.status_code == 200, acked.text

    expired = await api.post(f"{BASE}/expire", json={}, headers=world.auth)
    assert expired.status_code == 200, expired.text


async def test_notes_pickup_accepts_the_durable_credential(
    api: httpx.AsyncClient, world: DurableWorld
) -> None:
    pending = await api.post(
        "/api/v1/agents/notes/pending",
        json={"repository": REPOSITORY},
        headers=world.auth,
    )
    assert pending.status_code == 200, pending.text
    acked = await api.post(
        "/api/v1/agents/notes/ack", json={"note_ids": []}, headers=world.auth
    )
    assert acked.status_code == 200, acked.text


async def test_an_inactive_agent_is_refused(
    api: httpx.AsyncClient, world: DurableWorld
) -> None:
    world.set_agent_state("disabled")
    response = await api.get(BASE, headers=world.auth)
    assert response.status_code == 401, response.text


async def test_a_durable_credential_sees_only_its_own_users_items(
    api: httpx.AsyncClient, world: DurableWorld
) -> None:
    filed = await _file(api, world)
    _other_user, _other_agent, other_token = world.onboard()
    other = {"Authorization": f"Bearer {other_token}"}

    listed = await api.get(BASE, headers=other)
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []
    read = await api.get(f"{BASE}/{filed['id']}", headers=other)
    assert read.status_code == 404, read.text
