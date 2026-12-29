"""A tool that only asks a person must reach that person exactly once."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_approval_request,
    crud_approval_workflow,
    crud_tool_configuration,
    crud_user,
    tool_sets,
)
from preloop.models.db.session import get_session_factory
from preloop.services import dynamic_fastmcp_http, tool_set_access
from preloop.services.approval_service import ApprovalService
from preloop.services.dynamic_fastmcp import UserContext
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from tests.permission_helpers import grant_permission

ASK = {"question": "Which colour?"}
APPROVE = {"operation": "Paint", "context": "Fence", "reasoning": "It is faded"}
ARGUMENTS = {"ask_user": ASK, "request_approval": APPROVE}


@dataclass
class Asked:
    """What one call did: the reply and the requests a person received."""

    text: str
    requests: list[models.ApprovalRequest]
    routes: dict[Any, str]
    decisions: list[Any] = field(default_factory=list)

    @property
    def route(self) -> str:
        """Name the route of the only request."""
        assert len(self.requests) == 1, self.text
        return self.routes[self.requests[0].approval_workflow_id]


Ask = Callable[..., Any]


@pytest.fixture
def ask(
    approval_db_engine: Engine,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Ask:
    """Call an asking tool over MCP, with a person who answers every request."""

    async def run(
        name: str,
        *,
        bound: bool,
        set_rule: str | None = None,
        pinned: bool = False,
        account_rule: str | None = None,
        route: str | None = None,
        decision: str = "approved",
    ) -> Asked:
        from fastmcp import Client

        with Session(approval_db_engine) as db:
            account_id = crud_account.create(
                db, obj_in={"organization_name": "Example"}
            ).id

            def cleanup() -> None:
                with Session(approval_db_engine) as done:
                    crud_account.delete_where_in(done, column="id", values=[account_id])
                    done.commit()

            request.addfinalizer(cleanup)
            user = crud_user.create(
                db,
                obj_in={
                    "account_id": account_id,
                    "username": f"member-{account_id}",
                    "email": "member@example.com",
                    "hashed_password": "unused",
                    "is_active": True,
                },
            )
            user_id = user.id
            grant_permission(db, user, "decide_approvals")
            routes = {
                crud_approval_workflow.create(
                    db,
                    account_id=str(account_id),
                    obj_in={
                        "approval_type": "standard",
                        "name": label,
                        "is_default": label == "Default",
                        "approver_user_ids": [user_id],
                    },
                ).id: label
                for label in ("Default", "Pinned", "Named")
            }
            pin = next(key for key, label in routes.items() if label == "Pinned")
            config = crud_tool_configuration.create(
                db,
                config_in=schemas.ToolConfigurationCreate(
                    account_id=str(account_id),
                    tool_source="builtin",
                    tool_name=name,
                    approval_workflow_id=pin if pinned else None,
                    is_enabled=True,
                ),
            )
            if account_rule:
                db.add(
                    models.ToolAccessRule(
                        account_id=account_id,
                        tool_configuration_id=config.id,
                        action=account_rule,
                        description="Account rule",
                        priority=0,
                        is_enabled=True,
                    )
                )
                db.commit()
            caller = UserContext(
                str(user_id), str(account_id), "member", has_tracker=True
            )
            if bound:
                tool_sets.save(
                    db,
                    account_id,
                    user_id,
                    None,
                    name="Support",
                    slug="support",
                    enabled=True,
                    description="",
                    include_builtins=True,
                    members=set(),
                    rules={(None, name): set_rule} if set_rule else {},
                )
                caller.tool_set_slug = "support"
                caller.tool_surface = tool_sets.resolve(db, account_id, None, "support")

        decisions: list[Any] = []

        async def decide(service: ApprovalService, row: models.ApprovalRequest) -> None:
            """Answer each new request, including any duplicate."""
            decisions.append(row.id)
            respond = (
                service.approve_request
                if decision == "approved"
                else service.decline_request
            )
            await respond(row.id, user_id=user_id, comment="blue", channel="console")

        monkeypatch.setattr(
            dynamic_fastmcp_http, "get_current_user_context", lambda: caller
        )
        monkeypatch.setattr(tool_set_access, "get_session_factory", get_session_factory)
        monkeypatch.setattr(ApprovalService, "_broadcast_pending", decide)
        monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
        monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
        monkeypatch.setattr(
            "preloop.services.approval_summary.generate_approval_summary",
            AsyncMock(return_value=None),
        )
        server = initialize_mcp_with_tools()
        server.set_user_context_provider(lambda: caller)
        arguments = dict(ARGUMENTS[name])
        if route:
            arguments["approval_route"] = route
        async with Client(server) as client:
            result = await client.call_tool_mcp(name, arguments)
        with Session(approval_db_engine, expire_on_commit=False) as db:
            requests = crud_approval_request.get_multi_by_account(
                db, account_id=str(account_id)
            )
            db.expunge_all()
        return Asked(result.content[0].text, list(requests), routes, decisions)

    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ask_user", "request_approval"])
@pytest.mark.parametrize("route", [None, "Named"])
@pytest.mark.parametrize("bound", [False, True])
async def test_pinned_route_asks_once(
    name: str, route: str | None, bound: bool, ask: Ask
) -> None:
    """A tool set neither adds a request nor changes the route of the question."""
    asked = await ask(name, bound=bound, pinned=True, route=route)
    assert asked.route == (route or "Default")
    row = asked.requests[0]
    assert row.tool_args.get("is_question", False) is (name == "ask_user")
    assert row.status == "approved"
    assert ("blue" if name == "ask_user" else "granted") in asked.text
    # The rule that applied stays on the request a person decided.
    assert row.rule_context["source"] == "tool_default_workflow"
    if bound:
        assert row.rule_context["tool_set"] == "Support"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ask_user", "request_approval"])
@pytest.mark.parametrize("decision", ["approved", "declined"])
async def test_set_rule_asks_once(name: str, decision: str, ask: Ask) -> None:
    """A set rule that requires approval is met by the question itself."""
    asked = await ask(name, bound=True, set_rule="require_approval", decision=decision)
    assert asked.route == "Default"
    row = asked.requests[0]
    assert row.status == decision
    assert row.rule_context["source"] == "tool_set"
    assert row.rule_context["tool_set"] == "Support"
    assert row.rule_context["tool_set_decision"] == "require_approval"


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True])
async def test_account_rule_asks_once(bound: bool, ask: Ask) -> None:
    """An account rule that requires approval is met the same way."""
    asked = await ask("ask_user", bound=bound, account_rule="require_approval")
    assert asked.route == "Default"
    assert asked.requests[0].rule_context["rule_name"] == "Account rule"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ask_user", "request_approval"])
@pytest.mark.parametrize(
    "denial", [{"set_rule": "deny"}, {"account_rule": "deny", "pinned": True}]
)
async def test_deny_reaches_nobody(name: str, denial: dict[str, Any], ask: Ask) -> None:
    """A denied question is refused before a person sees it."""
    asked = await ask(name, bound=True, **denial)
    assert "denied" in asked.text
    assert not asked.requests
