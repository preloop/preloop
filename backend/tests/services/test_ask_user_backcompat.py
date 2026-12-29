"""Back-compat pins for ``ask_user`` and the approval decision routes.

Unflagged accounts keep the same argument storage and decision rules.
Route metadata supplements answers, parked runs and pending requests.
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.tools.builtin_defs import ASK_USER_TOOL
from preloop.api.endpoints import approval_requests
from preloop.models import models
from preloop.models.crud import crud_api_key
from preloop.models.db.session import get_db_session
from preloop.services.dynamic_mcp_server import UserContext
from tests.endpoints.test_approval_decision_call_shapes import (  # noqa: F401
    _pending,
    _row_as,
    service,
)

LEGACY_TOOL_FIXTURE = Path(__file__).parent / "fixtures" / "ask_user_tool_legacy.json"


def _user_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.account_id = str(uuid.uuid4())
    ctx.username = "tester"
    return ctx


def _workflow_patches() -> list[Any]:
    workflow = SimpleNamespace(id=uuid.uuid4(), name="Review")
    return [
        patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=_user_ctx(),
        ),
        patch(
            "preloop.models.db.session.get_db_session",
            side_effect=lambda: iter([MagicMock()]),
        ),
        patch(
            "preloop.models.crud.crud_approval_workflow.get_default",
            return_value=workflow,
        ),
        patch(
            "preloop.models.crud.crud_account.get",
            return_value=SimpleNamespace(meta_data={}),
        ),
    ]


async def _ask_user_fn() -> Any:
    from preloop.services.initialize_mcp import initialize_mcp_with_tools

    tool = await initialize_mcp_with_tools().get_tool("ask_user")
    return tool.fn


async def _call_ask_user(
    result: tuple[bool, str],
    meta: dict[str, Any] | None = None,
    **kwargs: Any,
) -> tuple[Any, dict[str, Any]]:
    """Run ``ask_user`` with ``require_approval`` stubbed to ``result``."""
    from preloop.services import approval_helper

    fn = await _ask_user_fn()
    captured: dict[str, Any] = {}

    async def _require(**call_kwargs: Any) -> tuple[bool, str]:
        captured.update(call_kwargs)
        approval_helper._last_approval_meta_var.set(meta)
        return result

    patches = _workflow_patches()
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch(
            "preloop.services.initialize_mcp.require_approval",
            new=AsyncMock(side_effect=_require),
        ),
    ):
        text = await fn(**kwargs)
    return text, captured


# ---------------------------------------------------------------------------
# Stored tool_args and the requested window
# ---------------------------------------------------------------------------

TOOL_ARGS_CASES = [
    (
        {"question": "Ship it?"},
        {
            "is_question": True,
            "question": "Ship it?",
            "options": [],
            "allow_free_text": True,
            "context": "",
        },
        None,
    ),
    (
        {
            "question": "Which one?",
            "options": ["a", " ", "b"],
            "allow_free_text": False,
            "context": "release notes",
            "timeout_seconds": 600,
        },
        {
            "is_question": True,
            "question": "Which one?",
            "options": ["a", "b"],
            "allow_free_text": False,
            "context": "release notes",
        },
        600,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs,stored,window", TOOL_ARGS_CASES)
async def test_stored_tool_args(
    kwargs: dict[str, Any], stored: dict[str, Any], window: int | None
) -> None:
    _, captured = await _call_ask_user((True, "ok"), **kwargs)
    assert captured["arguments"] == stored
    assert captured["tool_name"] == "ask_user"
    assert captured["tool_source"] == "builtin"
    assert captured["return_comment_on_approve"] is True
    assert captured["requested_timeout_seconds"] == window


def test_default_window_is_300_seconds() -> None:
    from preloop.services.approval_window import resolve_approval_window

    window = resolve_approval_window(requested_seconds=None)
    assert (window.seconds, window.source) == (300, "default")


# ---------------------------------------------------------------------------
# Reply text
# ---------------------------------------------------------------------------

META = {
    "request_id": "11111111-2222-3333-4444-555555555555",
    "status": "approved",
    "responded_by": "jane@example.com",
    "resolved_at": "2026-12-05T10:00:00",
    "answer": None,
}
PENDING = json.dumps({"status": "pending_approval", "request_id": "r1"})
PARKED = json.dumps({"status": "parked_for_human", "request_id": "r2"})
TRAILER = (
    "\n[approval_id: 11111111-2222-3333-4444-555555555555; "
    "answered_by: jane@example.com; answered_at: 2026-12-05T10:00:00; "
    "status: approved]"
)

REPLY_CASES = [
    ((True, "yes"), None, "User answered: yes"),
    ((True, "yes"), META, "User answered: yes" + TRAILER),
    (
        (True, ""),
        None,
        "User acknowledged the question but provided no answer text.",
    ),
    (
        (False, "Tool execution declined: no"),
        None,
        "No answer provided: Tool execution declined: no",
    ),
    ((False, ""), None, "No answer provided."),
    ((False, PENDING), None, PENDING),
    ((False, PARKED), None, PARKED),
    (
        (False, '{"status": "other"}'),
        None,
        'No answer provided: {"status": "other"}',
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("result,meta,expected", REPLY_CASES)
async def test_reply_text(
    result: tuple[bool, str], meta: dict[str, Any] | None, expected: str
) -> None:
    text, _ = await _call_ask_user(result, meta, question="Q?")
    if result[0]:
        assert text.structured_content["route"] == "Review"
        assert text.content[0].text == expected + "\nRoute used: Review"
    elif expected in (PENDING, PARKED):
        assert text.structured_content == {**json.loads(expected), "route": "Review"}
        assert json.loads(text.content[0].text) == text.structured_content
    else:
        assert text == expected


# ---------------------------------------------------------------------------
# Flows park at 90 s and resume with the answer
# ---------------------------------------------------------------------------


def test_flows_park_after_90_seconds() -> None:
    from preloop.config import settings
    from preloop.services.approval_window import should_park

    assert int(settings.approval_park_after_seconds) == 90
    assert should_park(300) is True
    assert should_park(90) is False


@pytest.mark.asyncio
async def test_resumed_run_returns_the_recorded_answer() -> None:
    """A resumed (replayed) ask_user reads the decision, not a new request."""
    from preloop.services.approval_helper import require_approval
    from preloop.services.dynamic_fastmcp import (
        _approved_comment_var,
        _bypass_approval_var,
    )

    @asynccontextmanager
    async def _session() -> AsyncIterator[Any]:
        yield AsyncMock(run_sync=AsyncMock(return_value=set()))

    bypass = _bypass_approval_var.set(True)
    comment = _approved_comment_var.set("blue")
    try:
        with patch("preloop.models.db.session.get_async_db_session", new=_session):
            result = await require_approval(
                tool_name="ask_user",
                tool_source="builtin",
                account_id=str(uuid.uuid4()),
                arguments={"question": "Colour?"},
                return_comment_on_approve=True,
            )
    finally:
        _bypass_approval_var.reset(bypass)
        _approved_comment_var.reset(comment)
    assert result == (True, "blue")


# ---------------------------------------------------------------------------
# Quorum: one vote leaves a two-approval request pending
# ---------------------------------------------------------------------------


def _quorum_row(rule_context: dict[str, Any]) -> MagicMock:
    """Build a pending ``ask_user`` row whose workflow needs two approvals."""
    row = MagicMock(spec=models.ApprovalRequest)
    row.id = uuid.uuid4()
    row.account_id = uuid.uuid4()
    row.status = "pending"
    row.responses = []
    row.tool_name = "ask_user"
    # A spec mock answers every attribute; an ask_user row carries no plan.
    row.rule_context = rule_context
    row.approval_workflow = SimpleNamespace(approvals_required=2)
    return row


@pytest.mark.asyncio
async def test_quorum_of_two_stays_pending_after_one_vote() -> None:
    from preloop.services.approval_service import ApprovalService

    db = AsyncMock(run_sync=AsyncMock(return_value="jane@example.com"))
    svc = ApprovalService(db, "https://app.example.com")
    row = _quorum_row({})
    with (
        patch.object(
            svc, "get_approval_request_for_update", new=AsyncMock(return_value=row)
        ),
        patch.object(svc, "_require_consent_owner", new=AsyncMock()),
        patch.object(svc, "_require_desktop_control_approver", new=AsyncMock()),
        patch.object(
            svc, "_reject_if_not_actionable", new=AsyncMock(return_value=None)
        ),
        patch.object(svc, "_external_decision_fields", new=AsyncMock(return_value={})),
        patch.object(svc, "_record_event", new=AsyncMock()),
        patch.object(svc, "_broadcast_approval_update", new=AsyncMock()),
        patch.object(svc, "update_approval_request", new=AsyncMock()) as update,
    ):
        result = await svc.approve_request(row.id, "yes", user_id=uuid.uuid4())
    assert result is row
    assert result.status == "pending"
    assert len(result.responses) == 1
    update.assert_not_awaited()


@pytest.mark.asyncio
async def test_plan_vote_without_signed_in_session_is_refused() -> None:
    from fastapi import HTTPException
    from preloop.services.approval_service import ApprovalService

    db = AsyncMock(run_sync=AsyncMock(return_value="jane@example.com"))
    svc = ApprovalService(db, "https://app.example.com")
    row = _quorum_row({"agent_plan": {"steps": []}})
    with (
        patch.object(
            svc, "get_approval_request_for_update", new=AsyncMock(return_value=row)
        ),
        patch.object(svc, "_require_consent_owner", new=AsyncMock()),
        patch.object(svc, "_require_desktop_control_approver", new=AsyncMock()),
        patch.object(
            svc, "_reject_if_not_actionable", new=AsyncMock(return_value=None)
        ),
        patch.object(svc, "update_approval_request", new=AsyncMock()) as update,
        pytest.raises(HTTPException) as refused,
    ):
        await svc.approve_request(row.id, "yes", user_id=uuid.uuid4())
    assert refused.value.status_code == 403
    assert row.status == "pending"
    assert row.responses == []
    update.assert_not_awaited()


# ---------------------------------------------------------------------------
# Decision routes: requester credential and a second decider
# ---------------------------------------------------------------------------

ROUTES = ["approve", "decline", "decide", "decide-batch"]


def _app(db_session: Session) -> FastAPI:
    app = FastAPI()
    app.include_router(approval_requests.router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    return app


def _post(app: FastAPI, row: models.ApprovalRequest, route: str, token: str) -> Any:
    path = route if route == "decide-batch" else f"{row.id}/{route}"
    body: dict[str, Any] = {"approved": route != "decline"}
    if route == "decide-batch":
        body["ids"] = [str(row.id)]
    with TestClient(app) as api:
        return api.post(
            f"/api/v1/approval-requests/{path}",
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )


@pytest.mark.parametrize("route", ROUTES)
def test_requesting_credential_is_refused(
    db_session: Session,
    test_user: models.User,
    service: AsyncMock,  # noqa: F811
    route: str,
) -> None:
    row = _pending(db_session, test_user)
    row.tool_name = "ask_user"
    key, token = crud_api_key.create_runtime_key(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="Requester",
        scopes=["decide_approvals"],
    )
    row.api_key_id = key.id
    service.get_approval_request.return_value = row
    response = _post(_app(db_session), row, route, token)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "requester_credential"
    service.approve_request.assert_not_awaited()
    service.decline_request.assert_not_awaited()


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("status", ["approved", "declined"])
def test_second_decider_is_told_the_request_is_decided(
    db_session: Session,
    test_user: models.User,
    service: AsyncMock,  # noqa: F811
    route: str,
    status: str,
) -> None:
    row = _pending(db_session, test_user)
    row.tool_name = "ask_user"
    row.status = status
    _, token = crud_api_key.create_runtime_key(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="Second decider",
        scopes=["decide_approvals"],
    )
    service.get_approval_request.return_value = row
    response = _post(_app(db_session), row, route, token)
    if route == "decide-batch":
        assert response.status_code == 200, response.text
        assert response.json()["results"][0]["error"] == f"Request already {status}"
    else:
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == f"Request already {status}"
    service.approve_request.assert_not_awaited()
    service.decline_request.assert_not_awaited()


# ---------------------------------------------------------------------------
# tools/list for an account without the flag
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("meta_data", [{}, {"human_items_enabled": False}])
@pytest.mark.parametrize("header", [None, "bridge"])
async def test_unflagged_tools_list_carries_todays_ask_user(
    meta_data: dict[str, Any], header: str | None
) -> None:
    from preloop.services.initialize_mcp import initialize_mcp_with_tools

    mcp = initialize_mcp_with_tools()
    ctx = UserContext(
        user_id=str(uuid.uuid4()),
        account_id=str(uuid.uuid4()),
        username="tester",
        has_tracker=True,
        enabled_default_tools=[],
        enabled_proxied_tools=[],
    )
    mcp._user_context_provider = lambda: ctx
    headers = {"x-preloop-ask-user": header} if header else {}
    with (
        patch("preloop.services.dynamic_fastmcp.get_db") as get_db,
        patch(
            "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
            return_value=[],
        ),
        patch(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration."
            "get_multi_by_account",
            return_value=[],
        ),
        patch(
            "preloop.models.crud.crud_account.get",
            return_value=MagicMock(meta_data=meta_data),
        ),
        patch(
            "fastmcp.server.dependencies.get_http_headers",
            return_value=headers,
        ),
    ):
        get_db.side_effect = lambda: iter([MagicMock()])
        tools = await mcp.list_tools()
    ask_user = [t for t in tools if t.name == "ask_user"]
    assert len(ask_user) == 1
    dumped = ask_user[0].to_mcp_tool().model_dump_json(by_alias=True, exclude_none=True)
    legacy = json.loads(LEGACY_TOOL_FIXTURE.read_text())
    actual = json.loads(dumped)
    props = legacy["inputSchema"]["properties"]
    props["approval_route"] = props["approval_workflow"].copy()
    props["approval_workflow"]["deprecated"] = True
    # Every account can name a default for the end of the window, and the
    # window is explained. Everything else is as it was.
    described = ASK_USER_TOOL["schema"]["properties"]
    props["timeout_seconds"]["description"] = described["timeout_seconds"][
        "description"
    ]
    props["default_option"] = {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
        "description": described["default_option"]["description"],
    }
    # ToolResult carries structured answers alongside the original text.
    legacy.pop("outputSchema")
    assert actual == legacy
