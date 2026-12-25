"""A private conversation's own key works, and still shows nothing to others."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import create_access_token
from preloop.api.endpoints import account, openai_gateway
from preloop.api.endpoints.agent_permission import (
    resolve_permission_identity_in_session,
)
from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_flow,
    crud_flow_execution,
    crud_runtime_session,
)
from preloop.models.db.session import get_db_session
from preloop.services.artifact_access import bind_user
from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.services.dynamic_fastmcp_http import setup_dynamic_mcp_http
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.mcp_http import MCPPathRewriteMiddleware, _MCPRootPathHandler
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.model_runtime_resolver import effective_gateway_alias

from tests.endpoints.test_session_saved_search_api import _colleague
from tests.services.test_agent_injection import Fixture, rig  # noqa: F401

CHAT = "/openai/v1/chat/completions"
MCP = "/mcp/v1"


@dataclass
class Conversation:
    """One running private conversation, its key and the two served channels."""

    db: Session
    owner: models.User
    session: models.RuntimeSession
    key: models.ApiKey
    secret: str = field(repr=False)
    alias: str
    client: TestClient

    def chat(self, secret: str | None = None) -> int:
        """Ask the model through the real gateway route."""
        return self._post(
            CHAT,
            secret,
            {
                "model": self.alias,
                "messages": [{"role": "user", "content": "Hello"}],
                "max_tokens": 16,
            },
        )

    def tools(self, secret: str | None = None) -> int:
        """List tools through the real MCP transport."""
        return self._post(
            MCP, secret, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )

    def _post(self, path: str, secret: str | None, body: dict[str, Any]) -> int:
        # Each request starts without a reader, as a fresh connection does.
        for name in ("artifact_reader", "builtin_history_reader"):
            self.db.info.pop(name, None)
        return self.client.post(
            path,
            json=body,
            headers={
                "Authorization": f"Bearer {secret or self.secret}",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
        ).status_code


@pytest.fixture
def conversation(rig: Fixture) -> Iterator[Conversation]:  # noqa: F811
    """Start a conversation and mint its key the way the flow worker does."""
    db = rig.db
    crud_ai_model.update(
        db, db_obj=rig.model, obj_in={"api_key": "synthetic-unused-provider-key"}
    )
    row = rig.start()
    run = crud_flow_execution.get(db, id=row.execution_id)
    flow = crud_flow.get(db, id=row.flow_id)
    assert run and flow and run.runtime_attempt_id
    session = crud_runtime_session.upsert_by_source(
        db,
        account_id=row.account_id,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(run.id),
        for_execution=True,
        execution_flow_id=row.flow_id,
        started_at=datetime.now(UTC),
    )
    secret, key_id = create_flow_runtime_token(
        db,
        flow=flow,
        execution_id=row.execution_id,
        attempt_id=UUID(str(run.runtime_attempt_id)),
        runtime_session_id=session.id,
        owner_user_id=row.owner_user_id,
    )
    key = crud_api_key.get(db, id=key_id, account_id=str(row.account_id))
    assert secret and key

    transport = setup_dynamic_mcp_http(DynamicFastMCP("agent-auth-test"))
    inner = transport
    while not hasattr(inner, "lifespan"):
        inner = inner.app

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with inner.lifespan(inner):
            yield

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(MCPPathRewriteMiddleware)
    app.include_router(openai_gateway.router, prefix="/openai/v1")
    app.include_router(account.router, prefix="/api/v1")
    app.mount("/mcp", _MCPRootPathHandler(transport))

    @app.exception_handler(ModelGatewayAPIError)
    async def refused(_request: Any, exc: ModelGatewayAPIError) -> JSONResponse:
        """Answer with the gateway's own status, as the application does."""
        return JSONResponse({"error": exc.message}, status_code=exc.status_code)

    app.dependency_overrides[get_db_session] = lambda: db
    answer = {
        "id": "example",
        "created": 1710000000,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hello"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }
    gateway = "preloop.services.openai_gateway."
    with (
        patch.object(db, "close"),
        patch("preloop.services.mcp_http.get_db", lambda: iter([db])),
        patch("preloop.services.dynamic_fastmcp.get_db", lambda: iter([db])),
        patch(gateway + "litellm.completion", return_value=answer),
        patch(gateway + "emit_account_event"),
        patch(gateway + "_emit_account_event_nonblocking"),
        patch(gateway + "ModelGatewayEventEmitter.emit_for_usage"),
        TestClient(app, base_url="http://localhost") as client,
    ):
        yield Conversation(
            db,
            rig.user,
            session,
            key,
            secret,
            str(effective_gateway_alias(rig.model)),
            client,
        )


def test_the_conversations_own_key_works(conversation: Conversation) -> None:
    """Model calls, tool calls and native permission checks accept the key."""
    assert conversation.chat() == 200
    assert conversation.tools() == 200
    identity = resolve_permission_identity_in_session(
        conversation.db, conversation.secret
    )
    assert identity.runtime_session_id == conversation.session.id


def test_other_people_still_cannot_read_the_session(
    conversation: Conversation,
) -> None:
    """Using the key opens nothing for a colleague, or without a reader."""
    assert conversation.chat() == 200
    db, session = conversation.db, conversation.session
    colleague = _colleague(db, conversation.owner.account_id, role_name="admin")
    token = create_access_token({"sub": str(colleague.id)})
    path = f"/api/v1/runtime-sessions/{session.id}"
    headers = {"Authorization": f"Bearer {token}"}
    assert conversation.client.get(path, headers=headers).status_code == 404

    def readable() -> bool:
        found = crud_runtime_session.get_account_session(
            db, account_id=str(session.account_id), runtime_session_id=str(session.id)
        )
        return found is not None

    db.info.clear()
    assert not readable(), "a read without a known reader stays closed"
    bind_user(db, colleague)
    assert not readable()
    bind_user(db, conversation.owner)
    assert readable()


@pytest.mark.parametrize("change", ["ended", "revoked", "expired", "gone"])
def test_a_closed_session_or_key_is_refused(
    conversation: Conversation, change: str
) -> None:
    """The lookup finds the session, but every later check still applies."""
    db, key = conversation.db, conversation.key
    if change == "ended":
        conversation.session.ended_at = datetime.now(UTC)
    elif change == "revoked":
        key.is_active = False
    elif change == "expired":
        key.expires_at = datetime(2020, 1, 1, tzinfo=UTC)
    else:
        key.context_data = {
            **(key.context_data or {}),
            "runtime_session_id": str(uuid4()),
        }
    db.commit()
    assert conversation.chat() == 401
    assert conversation.tools() == 401
    with pytest.raises(HTTPException) as refused:
        resolve_permission_identity_in_session(db, conversation.secret)
    assert refused.value.status_code == 401


def test_a_key_from_another_account_is_refused(
    conversation: Conversation, test_viewer_user: models.User
) -> None:
    """Naming somebody else's session on a key does not bind it."""
    assert test_viewer_user.account_id != conversation.owner.account_id
    _, secret = crud_api_key.create_runtime_key(
        conversation.db,
        name="Other account",
        account_id=test_viewer_user.account_id,
        user_id=test_viewer_user.id,
        scopes=["*"],
        context_data={"runtime_session_id": str(conversation.session.id)},
    )
    assert conversation.chat(secret) == 401
    assert conversation.tools(secret) == 401
