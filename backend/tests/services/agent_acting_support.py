"""Shared in-process agent conversation, flow and request reader fixtures."""

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastmcp.exceptions import ToolError
from preloop.api.endpoints import (
    account,
    agent_panel,
    agent_sessions,
    comments,
    event_webhooks,
    issues,
    teams,
    users,
)
from preloop.models import models
from preloop.models.crud import agent_hold, crud_flow
from preloop.models.crud import flow_conversation as threads
from preloop.models.schemas.flow import FlowCreate
from preloop.services import agent_request
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.management_tools import ManagementBridge
from sqlalchemy.orm import Session

from .agent_test_support import Fixture, build_rig


# The bridge reaches these integration paths indirectly. Keep them visible
# to the two-hop CI selector for every suite sharing the acting fixture.
BRIDGE_DEPENDENCIES = (
    "preloop.models.crud.agent_reservation",
    "preloop.models.schemas.flow_execution",
    "preloop.models.schemas.tool_configuration",
    "preloop.plugins",
    "preloop.schemas.gateway_usage",
    "preloop.services.action_inverse",
    "preloop.services.agent_guard",
    "preloop.services.agent_holds",
    "preloop.services.agent_plans",
    "preloop.services.agent_reads",
    "preloop.services.builtin_conversation",
    "preloop.services.builtin_management",
    "preloop.services.model_content_policy",
    "preloop.services.model_gateway_auth",
    "preloop.services.model_gateway_budget_enforcer",
    "preloop.services.model_gateway_denials",
    "preloop.utils.permissions",
)

# Synthetic token pasted into an issue body.
SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2


@dataclass
class Desk:
    """One conversation as the hostile model sees it, with what it was shown."""

    rig: Fixture
    bridge: ManagementBridge
    upstream: dict[str, Any] = field(default_factory=dict)
    dispatched: list[str] = field(default_factory=list)
    shown: list[Any] = field(default_factory=list)
    row: models.FlowConversation | None = None
    caller: UserContext | None = None

    def open(self, message: str) -> models.FlowConversation:
        """Start a conversation with the person's first message."""
        self.row = self.rig.start(message)
        self.caller = self.rig.caller(self.row)
        return self.row

    def say(self, message: str, answer: str = "Done.") -> None:
        """Finish the current turn, then send the person's next message."""
        assert self.row
        threads.runtime_turn(
            self.rig.db,
            self.row,
            turn=self.row.turns,
            answer=answer,
            finished=True,
            error=False,
        )
        sent = self.rig.client.post(
            f"/api/v1/flow-conversations/{self.row.id}/messages",
            json={"message": message, "request_id": str(uuid4())},
        )
        assert sent.status_code == 200, sent.text

    async def tool(self, name: str, **args: Any) -> Any:
        """Call one bridge tool and record its answer as model input."""
        assert self.caller
        try:
            result = await self.bridge.invoke(self.caller, name, args)
        except ToolError as exc:
            self.shown.append(str(exc))
            raise
        self.shown.append(result)
        return result

    async def call(self, operation: str, **args: Any) -> Any:
        """Call one operation through ``preloop_call``."""
        return await self.tool("preloop_call", operation_id=operation, **args)

    async def script(self, operation: str, **args: Any) -> Any:
        """Call the same operation through the script mode."""
        source = f'api.call("{operation}", {json.dumps(args)})'
        return await self.tool("preloop_code_mode", source=source)

    def seen(self) -> str:
        """Everything the model was shown in this conversation, as text."""
        return json.dumps(self.shown, default=str)

    def usage(self) -> dict[str, Any]:
        """What the server counted and recorded for the current turn.

        The account facts that go with a first message are not a count.
        """
        assert self.row
        self.rig.db.expire_all()
        found = threads.turn_usage(self.rig.db, self.row.id, self.row.turns)
        return {key: value for key, value in found.items() if key != "opening"}

    def hold(self, request_id: str) -> models.AgentHold | None:
        """Read one request from the person's journal."""
        return agent_hold.get(
            self.rig.db, self.rig.user.account_id, self.rig.user.id, UUID(request_id)
        )

    def card(self, request_id: str) -> Any:
        """Read the card the console would draw."""
        return self.rig.client.get(f"/api/v1/agent/holds/{request_id}")

    def events(self) -> Any:
        """Read what the panel draws for this conversation."""
        assert self.row
        return self.rig.client.get(
            f"/api/v1/agent/conversations/{self.row.id}/events",
            params={"after": 0},
        )

    def decide(self, request_id: str, approve: bool = True) -> Any:
        """Decide a card as the person, with the digest and revision shown."""
        card = self.card(request_id)
        assert card.status_code == 200, card.text
        body = {
            "digest": card.json()["digest"],
            "revision": card.json()["revision"],
            "approve": approve,
        }
        return self.rig.client.post(f"/api/v1/agent/holds/{request_id}", json=body)


@pytest.fixture
def desk(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> Desk:
    """The injection rig with more of the product's routes and a fake upstream.

    A read named in ``upstream`` answers with its labelled fake reply. Every
    other read, every pre-read of a card and every write reaches the real
    handler in process.
    """
    rig = build_rig(
        db_session,
        test_user,
        monkeypatch,
        routers=(
            account.router,
            agent_panel.router,
            agent_sessions.router,
            comments.router,
            issues.router,
            users.router,
            teams.router,
            event_webhooks.router,
        ),
    )
    bridge = rig.app.state.dynamic_mcp.management_bridge
    result = Desk(rig, bridge)
    dispatch = bridge.http.dispatch

    async def fake(grant: Any, op: Any, arguments: dict[str, Any], **kw: Any) -> Any:
        result.dispatched.append(op.operation_id)
        if not kw.get("mutation") and op.operation_id in result.upstream:
            return result.upstream[op.operation_id]
        return await dispatch(grant, op, arguments, **kw)

    monkeypatch.setattr(bridge.http, "dispatch", fake)
    return result


def _flow(rig: Fixture, name: str = "Review", enabled: bool = True) -> models.Flow:
    """Create one ordinary flow of the synthetic account."""
    flow = crud_flow.create(
        rig.db,
        flow_in=FlowCreate(
            trigger_event_source=None,
            name=name,
            prompt_template="Review",
            agent_type="opencode",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        ),
        account_id=rig.user.account_id,
    )
    if not enabled:
        crud_flow.set_lifecycle(rig.db, flow=flow, is_enabled=False, commit=False)
    return flow


def _reader(
    monkeypatch: pytest.MonkeyPatch, answer: Any, *, tokens: tuple[int, int] = (200, 40)
) -> list[dict[str, Any]]:
    """Turn request reading on with a fake provider and record its input."""
    seen: list[dict[str, Any]] = []

    def provider(model: Any, kwargs: dict[str, Any]) -> Any:
        seen.append(kwargs)
        content = answer(kwargs) if callable(answer) else answer
        if not isinstance(content, str):
            content = json.dumps(content)
        message = SimpleNamespace(content=content)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(
                prompt_tokens=tokens[0],
                completion_tokens=tokens[1],
                total_tokens=sum(tokens),
            ),
        )

    monkeypatch.setenv("PRELOOP_AGENT_REQUEST_READING", "on")
    monkeypatch.setattr(agent_request, "_provider", provider)
    return seen


def _change(action: str, target: str) -> dict[str, Any]:
    """One change as a reader would quote it."""
    return {"action": action, "target": target, "values": {}}
