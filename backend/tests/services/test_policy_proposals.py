"""Management tools propose immutable changes. Only console sessions decide."""

import logging
from contextlib import nullcontext
from itertools import permutations
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp.exceptions import ToolError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models, schemas
from preloop.models.crud import (
    crud_audit_log,
    crud_role,
    crud_tool_configuration,
    crud_user,
    crud_user_role,
    tool_sets,
)
from preloop.schemas.management_tools import MANAGEMENT_NAMES, AuditSearch
from preloop.services import management_tools as mcp
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.policy import export_current_policy
from preloop.services.policy_proposal_delivery import notify as original_notify
from preloop.utils.permissions import members_have_full_access

NAMES = {
    "propose_policy_change",
    "simulate_policy",
    "get_policy_proposal",
    "list_policy_proposals",
}
ROOT = "/api/v1/policies/proposals"
ADD: dict[str, Any] = {
    "op": "add",
    "tool": "search_audit_log",
    "rule": {"expression": "true", "action": "deny"},
}


@pytest.fixture
def caller(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> UserContext:
    """Enable each tool independently for an administrator's API key."""
    monkeypatch.setattr(
        "preloop.services.policy_proposal_delivery.notify", lambda *_: None
    )
    context = UserContext(
        str(test_user.id), str(test_user.account_id), "member", api_key_id=str(uuid4())
    )
    monkeypatch.setattr(mcp, "get_current_user_context", lambda: context)
    monkeypatch.setattr(
        mcp, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    monkeypatch.setattr(mcp, "require_approval", AsyncMock(return_value=(True, None)))
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: True)
    for name in MANAGEMENT_NAMES:
        crud_tool_configuration.create(
            db_session,
            config_in=schemas.ToolConfigurationCreate.model_validate(
                dict(account_id=context.account_id, tool_name=name, is_enabled=True)
            ),
        )
    return context


@pytest.mark.asyncio
async def test_scoped(caller: UserContext) -> None:
    """Unselected management tools remain inaccessible even when enabled."""
    assert NAMES <= MANAGEMENT_NAMES
    caller.tool_surface = tool_sets.ToolSurface(True, False, frozenset())
    for name in NAMES:
        with pytest.raises(ToolError, match="tool set"):
            await mcp._read(name, None, None)


@pytest.mark.asyncio
async def test_audit(caller: UserContext, db_session: Session) -> None:
    """Filter before pagination and redact even legacy raw arguments."""
    for rule in ("chosen", "other"):
        crud_audit_log.log_action(
            db_session,
            account_id=caller.account_id,
            action="policy_deny",
            status="deny",
            resource_type="policy",
            resource_id="read",
            details={
                "rule_description": rule,
                "tool_args": {"nested": {"password": "private-value"}, "limit": 8},
            },
        )
    rows = await mcp._read(
        "search_audit_log",
        AuditSearch(tool="read", matched_rule="chosen", decision="deny", limit=1),
        None,
    )
    assert rows and rows[0]["details"]["rule_description"] == "chosen"
    assert "private-value" not in str(rows)
    assert rows[0]["details"]["tool_args"]["limit"] == 8


@pytest.mark.asyncio
async def test_review(
    caller: UserContext, client: TestClient, test_user: models.User, db_session: Session
) -> None:
    """Propose, isolate by credential, deny machine decisions, then apply once."""
    crud_audit_log.log_action(
        db_session,
        account_id=caller.account_id,
        action="tool_call",
        resource_type="tool",
        resource_id=ADD["tool"],
        status="success",
        details={"policy_decision": "allow", "tool_args": {"filters": {}}},
    )
    proposal = await mcp._read("propose_policy_change", {"operations": [ADD]}, None)
    assert proposal["status"] == "pending" and proposal["diff"]["has_changes"]
    assert proposal["simulation"]["changes"][0]["after"] == "deny"
    assert proposal["summary"] == dict(added=1, changed=0, removed=0, loosens=False)
    assert proposal["checks"]["schema"] == "passed"
    assert not any(
        t.conditions
        for t in export_current_policy(
            db_session, account_id=test_user.account_id
        ).tools
        or []
    )
    pid = proposal["id"]
    key = caller.api_key_id
    caller.api_key_id = str(uuid4())
    assert await mcp._read("list_policy_proposals", {}, None) == []
    with pytest.raises(ToolError, match="unavailable"):
        await mcp._read("get_policy_proposal", {"proposal_id": pid}, None)
    caller.api_key_id = key
    url = f"{ROOT}/{pid}"
    for field in (
        "_auth_api_key",
        "_auth_cli_session",
        "_auth_bound_channel_action",
        "_auth_oauth_client_id",
        "_auth_managed_agent_id",
    ):
        vars(test_user)["_auth_session_digest"] = "session"
        vars(test_user)[field] = True
        for action in ("apply", "decline", "withdraw"):
            assert client.post(f"{url}/{action}").status_code == 403
        del vars(test_user)[field]
    response = client.post(f"{url}/apply")
    assert response.status_code == 200, response.text
    assert client.post(f"{url}/withdraw").status_code == 409
    assert client.post(f"{url}/decline").status_code == 409
    assert any(
        t.conditions
        for t in export_current_policy(
            db_session, account_id=test_user.account_id
        ).tools
        or []
    )
    status = await mcp._read("get_policy_proposal", {"proposal_id": pid}, None)
    assert status["status"] == "applied"
    assert status["decided_by"] == str(test_user.id)


@pytest.mark.asyncio
async def test_stale(
    caller: UserContext, client: TestClient, test_user: models.User
) -> None:
    """A second proposal cannot overwrite a more recent human edit."""
    a, b = [
        await mcp._read("propose_policy_change", {"operations": [ADD]}, None)
        for _ in range(2)
    ]
    vars(test_user)["_auth_session_digest"] = "session"
    assert client.post(f"{ROOT}/{a['id']}/apply").status_code == 200
    conflict = client.post(f"{ROOT}/{b['id']}/apply")
    assert conflict.status_code == 409 and "changed" in conflict.text


@pytest.mark.asyncio
async def test_invalid(caller: UserContext) -> None:
    """Reject ambiguous or invalid inputs without queuing a partial change."""
    for args in (
        {"yaml": "version: invalid"},
        {"operations": [dict(ADD, op="remove", index=3)]},
        {"operations": [dict(ADD, rule={"action": "typo", "expression": "true"})]},
        {"yaml": "{}", "operations": [ADD]},
    ):
        with pytest.raises(ToolError) as rejected:
            await mcp._read("propose_policy_change", args, None)
        assert rejected.value.log_level == logging.WARNING
    assert await mcp._read("list_policy_proposals", {}, None) == []


@pytest.mark.asyncio
async def test_draft_type_mismatch(
    caller: UserContext, caplog: pytest.LogCaptureFixture
) -> None:
    """A bad draft is rejected without reporting two operational failures."""
    from fastmcp import FastMCP
    from fastmcp.server.server import logger as server_logger

    from preloop.services.dynamic_fastmcp import DynamicFastMCP
    from preloop.services.policy_management_tools import register_policy_tools

    server = DynamicFastMCP("test")
    register_policy_tools(server)
    operation = dict(
        ADD,
        tool="simulate_policy",
        rule={"action": "deny", "expression": 'args.limit > "draft-sentinel"'},
    )
    with (
        patch.object(server_logger, "log", wraps=server_logger.log) as log,
        pytest.raises(ToolError, match="argument types"),
    ):
        await FastMCP.call_tool(
            server, "simulate_policy", {"operations": [operation]}, run_middleware=False
        )
    log.assert_called_once_with(
        logging.WARNING, "Error calling tool 'simulate_policy'", exc_info=False
    )
    assert "draft-sentinel" not in caplog.text
    assert "argument types" not in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_cel_probe_and_live_failures(caplog: pytest.LogCaptureFixture) -> None:
    """Only sample type mismatches are expected. Live CEL failures still alert."""
    from preloop.services.policy_evaluator import _evaluate_cel_condition
    from preloop.services.server_rule_suggestions import type_problem

    expression = 'args.limit > "x"'
    schema = {"type": "object", "properties": {"limit": {"type": "integer"}}}
    assert type_problem(expression, schema)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    with pytest.raises(ValueError, match="CEL evaluation failed"):
        _evaluate_cel_condition(expression, {"limit": 1}, {})
    assert any(
        "error_type=CELEvalError" in r.getMessage() and r.levelno == logging.ERROR
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_internal_policy_parse(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merged policy is validated separately from a valid caller draft."""
    from preloop.services import policy_changes

    load = policy_changes.load_policy_from_string
    # The incoming document parses. The combined document fails validation.
    monkeypatch.setattr(
        policy_changes,
        "load_policy_from_string",
        Mock(side_effect=[load("metadata: {name: draft}"), load("version: invalid")]),
    )
    with pytest.raises(ToolError, match="version") as failure:
        await mcp._read("simulate_policy", {"yaml": "metadata: {name: draft}"}, None)
    assert failure.value.log_level == logging.ERROR


@pytest.mark.asyncio
async def test_internal_policy_failure(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unexpected ValueError still asks FastMCP to report an error."""
    monkeypatch.setattr(
        "preloop.services.policy_proposals.manage",
        Mock(side_effect=ValueError("internal")),
    )
    with pytest.raises(ToolError, match="internal") as failure:
        await mcp._read("simulate_policy", {}, None)
    assert failure.value.log_level == logging.ERROR


@pytest.mark.parametrize(
    ("prior", "after", "loosens"),
    [
        ("deny", "allow", True),
        ("require_approval", "allow", True),
        ("allow", "deny", False),
        ("deny", "require_approval", True),
    ],
)
def test_decision_direction(prior: str, after: str, loosens: bool) -> None:
    """Only tighter action changes avoid the access warning."""
    from preloop.services.policy_changes import summarize

    summary = summarize(
        [
            {
                "path": "$.tools[name=read,source=builtin]",
                "old_value": {"conditions": [{"action": prior}]},
                "new_value": {"conditions": [{"action": after}]},
            }
        ]
    )
    assert summary == dict(added=0, changed=1, removed=0, loosens=loosens)


@pytest.fixture
def policy_reviewer(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> models.User:
    """Require role checks for an independent reviewer even in core-only runs."""
    from preloop.config import settings
    from tests.api.test_console_rules import _grant

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    monkeypatch.setenv("DISABLE_RBAC", "false")
    monkeypatch.setattr(settings, "disable_rbac", False)
    reviewer = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="reviewer",
            email="reviewer@example.com",
            is_active=True,
        ),
    )
    _grant(db_session, reviewer, "manage_policies")
    vars(reviewer)["_auth_session_digest"] = "review"
    return reviewer


@pytest.mark.asyncio
async def test_server_and_set(
    app: FastAPI,
    caller: UserContext,
    db_session: Session,
    test_user: models.User,
    policy_reviewer: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expand a server against its schemas and apply each set decision by identity."""
    from preloop.models.crud import crud_mcp_server, crud_mcp_tool

    server = crud_mcp_server.create(
        db_session,
        obj_in=dict(
            name="Records",
            url="https://example.com/mcp",
            account_id=test_user.account_id,
        ),
    )
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(
                name=name,
                discovered_at="2026-01-01T00:00:00Z",
                input_schema={
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                },
            )
            for name in ("update", "insert")
        ],
    )
    tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Reports",
        slug="reports",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, None)},
    )
    operation: dict[str, Any] = {
        "op": "add",
        "server": "Records",
        "rule": {"expression": "args.missing > 1", "action": "deny"},
    }
    with pytest.raises(ToolError, match="missing"):
        await mcp._read("propose_policy_change", {"operations": [operation]}, None)
    operation["rule"] = {"expression": "args.count > 10", "action": "deny"}
    set_rule = {
        "op": "add",
        "tool_set": "reports",
        "server": "Records",
        "tool": "update",
        "rule": {"decision": "deny"},
    }
    first = await mcp._read(
        "propose_policy_change", {"operations": [operation, set_rule]}, None
    )
    assert first["summary"]["added"] == 3
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    with monkeypatch.context() as editor:
        editor.setattr(tool_sets, "can_manage", lambda *_: False)
        denied = client.post(f"{ROOT}/{first['id']}/apply")
        assert denied.status_code == 403
        assert denied.json()["detail"] == "Permission to manage tool sets required"
    events = crud_audit_log.get_by_account(
        db_session, account_id=test_user.account_id, resource_id=first["id"]
    )
    assert any(event.action == "policy_proposal_denied" for event in events)
    pending = await mcp._read("list_policy_proposals", {}, None)
    assert pending[0]["status"] == "pending"
    result = client.post(f"{ROOT}/{first['id']}/apply")
    assert result.status_code == 200, result.text
    wider = dict(
        operation,
        op="replace",
        index=0,
        rule={"action": "deny", "expression": "args.count > 20"},
    )
    remove = {
        "op": "remove",
        "server": "Records",
        "tool_set": "reports",
        "tool": "update",
    }
    next_change = await mcp._read(
        "propose_policy_change", {"operations": [wider, remove]}, None
    )
    assert next_change["summary"] == dict(changed=2, removed=1, added=0, loosens=True)
    assert client.post(f"{ROOT}/{next_change['id']}/decline").status_code == 200
    assert client.post(f"{ROOT}/{next_change['id']}/apply").status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["apply", "withdraw"])
async def test_yaml_expiration(
    decision: str,
    caller: UserContext,
    test_user: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The expiry boundary is enforced on direct decisions and status reads."""
    from datetime import UTC, datetime, timedelta
    from preloop.services import policy_proposals

    class Yesterday:
        @staticmethod
        def now(tz: Any = None) -> datetime:
            return datetime.now(UTC) - timedelta(days=2)

    monkeypatch.setattr(policy_proposals, "datetime", Yesterday)
    result = await mcp._read(
        "propose_policy_change",
        {"yaml": "metadata: {name: Example}\ndefaults: {unknown_tools: deny}"},
        None,
    )
    vars(test_user)["_auth_session_digest"] = "session"
    response = client.post(f"{ROOT}/{result['id']}/{decision}")
    assert response.status_code == 409 and "expired" in response.text
    assert (await mcp._read("list_policy_proposals", {}, None))[0][
        "status"
    ] == "expired"


@pytest.mark.asyncio
async def test_replay_correlated(caller: UserContext, db_session: Session) -> None:
    """Use the original policy decision even when the final outcome is success."""
    cid = str(uuid4())
    for resource, action, details in (
        ("tool", "tool_call", {"tool_args": {"filters": {}}}),
        ("policy", "policy_deny", {"decision": "deny"}),
    ):
        crud_audit_log.log_action(
            db_session,
            account_id=caller.account_id,
            resource_type=resource,
            resource_id=ADD["tool"],
            action=action,
            status="success",
            details=dict(details, correlation_id=cid),
        )
    result = await mcp._read("simulate_policy", {}, None)
    assert result["changed"] == 1 and result["changes"][0]["before"] == "deny"
    proposal = await mcp._read("propose_policy_change", {"operations": [ADD]}, None)
    assert proposal["simulation"] == await mcp._read(
        "simulate_policy", {"proposal_id": proposal["id"]}, None
    )
    assert "tool_args" not in str(result)


def test_card() -> None:
    """Review prompts state the risk and the exact edit counts."""
    from preloop.services.policy_proposal_delivery import message

    title, text = message(dict(added=1, changed=2, removed=3, loosens=True))
    assert title.startswith("May loosen access")
    assert text == "1 rule added, 2 changed, 3 removed"


@pytest.mark.parametrize("channel", ["slack", "teams"])
def test_delivery(
    channel: str,
    policy_reviewer: models.User,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use review-only email and chat links and audit delivery without the patch."""
    from unittest.mock import Mock
    from datetime import UTC, datetime, timedelta
    from preloop.models.crud import policy_proposal
    from preloop.services import policy_proposal_delivery as delivery

    row = policy_proposal.create(
        db_session,
        account_id=test_user.account_id,
        proposer={"user_id": str(test_user.id)},
        author="example",
        base_digest="example",
        patch={"private": "not-for-delivery"},
        review={"summary": dict(added=1, changed=0, removed=1, loosens=True)},
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    mail = Mock()
    enqueue = Mock(return_value=Mock(delivery_ids=[uuid4()]))
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    monkeypatch.setattr(
        policy_proposal,
        "receipt_statuses",
        lambda db, account, pending: {key: "delivered" for key in pending},
    )
    monkeypatch.setattr(
        delivery.crud_approval_workflow, "get_default", lambda *a, **kw: object()
    )
    monkeypatch.setattr(
        delivery, "resolve_webhook_target", lambda *_: (channel, "https://example.com")
    )
    monkeypatch.setattr(delivery, "sync_shim_endpoint", lambda *_: object())
    monkeypatch.setattr(delivery.outbox, "enqueue_raw_delivery", enqueue)
    url = f"https://example.com/console/policies?proposal={row.id}"
    delivery.notify(db_session, row, url)
    for payload in (str(mail.call_args.args), str(enqueue.call_args.kwargs["payload"])):
        assert "May loosen access" in payload and url in payload
        assert "not-for-delivery" not in payload and "/apply" not in payload
    events = crud_audit_log.get_by_account(
        db_session, account_id=test_user.account_id, resource_id=str(row.id)
    )
    assert {e.action for e in events} == {
        "policy_proposal_proposed",
        "policy_proposal_notification",
    }
    initial_key = enqueue.call_args.kwargs["natural_key"]
    policy_proposal.finish(db_session, row, "withdrawn", test_user.id)
    delivery.notify(db_session, row, url)
    assert enqueue.call_args.kwargs["natural_key"] != initial_key
    assert enqueue.call_args.kwargs["event_type"] == "policy.withdrawn"
    if channel == "teams":
        card = enqueue.call_args.kwargs["payload"]["attachments"][0]["content"]
        assert card["actions"][0]["title"] == "View"
        assert card["body"][1]["facts"][-1]["value"] == "WITHDRAWN"
    for payload in (str(mail.call_args.args), str(enqueue.call_args.kwargs["payload"])):
        assert "withdrawn" in payload and url in payload
        assert (
            "Review in the console" not in payload and "not-for-delivery" not in payload
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["review", "upload"])
async def test_busy_policy(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    writer: str,
) -> None:
    """Lock conflicts are retryable, and validation never takes writer locks."""
    from unittest.mock import Mock
    from preloop.models.crud import crud_account, policy_proposal

    proposal = await mcp._read("propose_policy_change", {"operations": [ADD]}, None)
    vars(test_user)["_auth_session_digest"] = "session"
    url = f"{ROOT}/{proposal['id']}/apply"
    with monkeypatch.context() as busy:
        driver = Mock(sqlstate="55P03" if writer == "review" else "40P01")
        lock = Mock(side_effect=OperationalError(None, None, driver))
        if writer == "review":
            busy.setattr(policy_proposal, "lock_policy", lock)
            response = client.post(url)
        else:
            busy.setattr(crud_account, "lock_for_update", lock)
            files = {
                "file": (
                    "sample.yaml",
                    "metadata: {name: Example}\ntools: [{name: read, source: builtin}]",
                )
            }
            upload = "/api/v1/policies/upload"
            assert (
                client.post(upload, files=files, data={"dry_run": "true"}).status_code
                == 200
            )
            lock.assert_not_called()
            response = client.post(upload, files=files)
        assert response.status_code == 409
        assert response.headers["Retry-After"] == "1"
    assert (await mcp._read("list_policy_proposals", {}, None))[0][
        "status"
    ] == "pending"
    assert client.post(url).status_code == 200


@pytest.mark.parametrize("decision", ["apply", "decline"])
def test_console_proposal(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    decision: str,
    app: FastAPI,
) -> None:
    """A console edit queues an audited diff and changes policy only on approval."""
    body = {"operations": [ADD]}
    assert client.post(ROOT, json=body).status_code == 403
    reader = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "reader",
            "email": "reader@example.com",
            "is_active": True,
        },
    )
    vars(reader)["_auth_session_digest"] = "reader-session"
    app.dependency_overrides[get_current_active_user] = lambda: reader
    if not members_have_full_access():
        assert client.post(ROOT, json=body).status_code == 403

    viewer_role = crud_role.get_by_name(db_session, name="viewer")
    assert viewer_role is not None
    crud_user_role.assign_role(db_session, user_id=reader.id, role_id=viewer_role.id)

    assert client.post(ROOT, json={"yaml": "version: invalid"}).status_code == 422
    response = client.post(ROOT, json=body)
    assert response.status_code == 201, response.text
    pid = response.json()["id"]
    vars(test_user)["_auth_session_digest"] = "review-session"
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    assert client.get(ROOT).json()[0]["id"] == pid
    assert not any(
        t.conditions
        for t in export_current_policy(
            db_session, account_id=test_user.account_id
        ).tools
        or []
    )
    assert client.post(f"{ROOT}/{pid}/{decision}").status_code == 200
    assert any(
        t.conditions
        for t in export_current_policy(
            db_session, account_id=test_user.account_id
        ).tools
        or []
    ) == (decision == "apply")
    audit = crud_audit_log.get_by_account(
        db_session, account_id=test_user.account_id, resource_id=pid
    )
    outcome = (
        "policy_proposal_applied" if decision == "apply" else "policy_proposal_declined"
    )
    assert {(row.action, row.user_id) for row in audit} == {
        ("policy_proposal_proposed", reader.id),
        (outcome, test_user.id),
    }


def test_console_model_rule(
    caller: UserContext, client: TestClient, test_user: models.User
) -> None:
    """An approved model rule can be removed only with another reviewed diff."""
    vars(test_user)["_auth_session_digest"] = "session"
    target = "/api/v1/policies/model-io-rules"
    rule = {
        "id": "example",
        "target": "model.response",
        "conditions": [{"expression": "true", "action": "deny"}],
    }
    for body, count in [
        ({"op": "add", "model_id": "example", "rule": rule}, 1),
        ({"op": "remove", "model_id": "example"}, 0),
    ]:
        response = client.post(ROOT, json=body)
        assert response.status_code == 201, response.text
        assert set(response.json()) == {"id", "status"}
        assert len(client.get(target).json()["rules"]) == 1 - count
        result = client.post(f"{ROOT}/{response.json()['id']}/apply")
        assert result.status_code == 200, result.text
        assert len(client.get(target).json()["rules"]) == count


def test_console_native_condition(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
) -> None:
    """Preserve the native source when proposing an agent tool condition."""
    vars(test_user)["_auth_session_digest"] = "session"
    operation = {**ADD, "server": "agent", "tool": "Bash"}
    result = client.post(ROOT, json={"operations": [operation]})
    assert result.status_code == 201, result.text
    decision = client.post(f"{ROOT}/{result.json()['id']}/apply")
    assert decision.status_code == 200, decision.text
    policy = export_current_policy(db_session, account_id=test_user.account_id)
    assert any(
        t.source == "agent" and t.name == "Bash" and t.conditions
        for t in policy.tools or []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["console", "management", "model"])
async def test_review_requires_current_manager(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    """Tool proposals need a separate reviewer across console and MCP entry points."""
    from preloop.models.crud import crud_permission, crud_role, crud_user_role
    from preloop.utils import permissions

    model_rule = source == "model"
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    reviewer = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "reviewer",
            "email": "reviewer@example.com",
            "is_active": True,
        },
    )
    role = crud_role.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Reviewer"}
    )
    permission = crud_permission.get_by_name(db_session, name="manage_policies")
    assert permission is not None
    crud_role.assign_permission(
        db_session, role_id=role.id, permission_id=permission.id
    )
    crud_user_role.assign_role(db_session, user_id=reviewer.id, role_id=role.id)
    reader = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "reader",
            "email": "reader@example.com",
            "is_active": True,
        },
    )
    read_role = crud_role.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Reader"}
    )
    for name in ("view_tools", "view_policies"):
        grant = crud_permission.get_by_name(db_session, name=name)
        assert grant is not None
        crud_role.assign_permission(
            db_session, role_id=read_role.id, permission_id=grant.id
        )
    crud_user_role.assign_role(db_session, user_id=reader.id, role_id=read_role.id)
    if not model_rule:
        # A policy manager without tool writes can submit but cannot self-apply.
        crud_user_role.assign_role(db_session, user_id=reader.id, role_id=role.id)
    vars(reader)["_auth_session_digest"] = "proposal-session"
    body = (
        {
            "op": "add",
            "model_id": "example",
            "rule": {
                "id": "example",
                "target": "model.response",
                "conditions": [{"expression": "true", "action": "deny"}],
            },
        }
        if model_rule
        else {"operations": [ADD]}
    )
    app.dependency_overrides[get_current_active_user] = lambda: reader
    if source == "management":
        caller.user_id = str(reader.id)
        proposal = await mcp._read("propose_policy_change", body, None)
        pid = proposal["id"]
    else:
        result = client.post(ROOT, json=body)
        assert result.status_code == 201
        pid = result.json()["id"]
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 403
    vars(reviewer)["_auth_session_digest"] = "review-session"
    app.dependency_overrides[get_current_active_user] = lambda: reviewer
    review = client.get(ROOT, params={"proposal": pid}).json()[0]
    assert review["diff"]["changes"]
    crud_user_role.remove_role(db_session, user_id=reviewer.id, role_id=role.id)
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 403
    assert client.get(ROOT).status_code == 403
    crud_user_role.assign_role(db_session, user_id=reviewer.id, role_id=role.id)
    assert client.get(ROOT).json()[0] == review
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 200


def test_console_tool_precondition(
    caller: UserContext, client: TestClient, test_user: models.User, db_session: Session
) -> None:
    """Reject a stale index, changed rule, or missing ID before queueing."""
    from preloop.models.crud import crud_tool_access_rule

    vars(test_user)["_auth_session_digest"] = "session"
    account = test_user.account_id
    config = crud_tool_configuration.get_by_tool_name_and_source(
        db_session, str(account), ADD["tool"], "builtin"
    )
    assert config
    rules = [
        crud_tool_access_rule.create(
            db_session,
            obj_in=dict(
                account_id=account,
                tool_configuration_id=config.id,
                priority=i,
                condition_expression="true" if i else "false",
                condition_type="simple",
                action="allow",
                is_enabled=True,
            ),
        )
        for i in range(2)
    ]
    operation = {**ADD, "op": "replace", "index": 1}
    expected = dict(
        id=str(rules[1].id),
        priority=1,
        action="allow",
        condition_expression="true",
        condition_type="simple",
        is_enabled=True,
    )
    target = {"config_id": str(config.id), "rule": expected}
    body = {"operations": [operation], "expected_targets": [target]}
    assert client.post(ROOT, json=body).status_code == 201
    for field, value in (("id", str(uuid4())), ("action", "deny")):
        wrong = {**target, "rule": {**expected, field: value}}
        assert (
            client.post(ROOT, json={**body, "expected_targets": [wrong]}).status_code
            == 409
        )
    ids = [r.id for r in rules]
    crud_tool_access_rule.reorder(
        db_session,
        config_id=config.id,
        account_id=account,
        previous=ids,
        ordered=ids[::-1],
    )
    assert client.post(ROOT, json=body).status_code == 409
    operation.pop("rule")
    operation["op"] = "remove"
    assert client.post(ROOT, json=body).status_code == 409
    crud_tool_access_rule.remove(db_session, id=str(ids[1]), account_id=str(account))
    assert client.post(ROOT, json=body).status_code == 409
    assert len(client.get(ROOT).json()) == 1


def test_console_model_precondition(
    caller: UserContext, client: TestClient, test_user: models.User
) -> None:
    """Only the model being edited has to match the editor's snapshot."""
    vars(test_user)["_auth_session_digest"] = "session"
    path = "/api/v1/policies/model-io-rules"
    rule = {
        "id": "review",
        "target": "model.response",
        "conditions": [{"expression": "true", "action": "deny"}],
    }
    assert client.post(path, json=rule).is_success
    assert client.post(path, json={**rule, "id": "other"}).is_success
    body = {"op": "remove", "model_id": "review", "expected_rule": rule}
    assert client.post(ROOT, json=body).status_code == 201
    approval = {
        **rule,
        "conditions": [{"expression": "true", "action": "require_approval"}],
    }
    assert (
        client.post(ROOT, json={**body, "op": "replace", "rule": approval}).status_code
        == 422
    )
    assert client.put(f"{path}/review", json={**rule, "enabled": False}).is_success
    assert client.post(ROOT, json=body).status_code == 409
    assert len(client.get(ROOT).json()) == 1


@pytest.mark.parametrize("key", ["route", "workflow"])
def test_console_rule_destination(
    key: str,
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
) -> None:
    """Bind the route and server by ID without changing tool defaults."""
    from preloop.models.crud import (
        crud_approval_workflow,
        crud_mcp_server,
        crud_mcp_tool,
    )

    vars(test_user)["_auth_session_digest"] = "session"
    account = test_user.account_id
    workflow = crud_approval_workflow.create(
        db_session,
        account_id=str(account),
        obj_in={"name": "Review", "approval_type": "manual"},
    )
    server = crud_mcp_server.create(
        db_session,
        obj_in=dict(name="Records", url="https://example.com/mcp", account_id=account),
    )
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(
                name="update",
                discovered_at="2026-01-01T00:00:00Z",
                input_schema={"type": "object"},
            )
        ],
    )
    operation: dict[str, Any] = {
        "op": "add",
        "server": "Records",
        "tool": "update",
        "rule": {
            "expression": "true",
            "action": "require_approval",
            f"approval_{key}": "Review",
        },
    }
    body: dict[str, Any] = {
        "operations": [operation],
        "expected_targets": [{"server_id": str(server.id)}],
    }
    assert client.post(ROOT, json=body).status_code == 422
    assert (
        client.post(ROOT, json={**body, "workflow_id": str(uuid4())}).status_code == 409
    )
    body[f"{key}_id"] = str(workflow.id)
    other = "workflow" if key == "route" else "route"
    assert client.post(ROOT, json={**body, f"{other}_id": None}).status_code == 422
    operation["rule"][f"approval_{other}"] = "Other"
    assert client.post(ROOT, json=body).status_code == 422
    del operation["rule"][f"approval_{other}"]
    assert (
        client.post(
            ROOT, json={**body, "expected_targets": [{"server_id": str(uuid4())}]}
        ).status_code
        == 409
    )
    result = client.post(ROOT, json=body)
    assert result.status_code == 201, result.text
    assert client.post(f"{ROOT}/{result.json()['id']}/apply").status_code == 200
    policy = export_current_policy(db_session, account_id=account)
    [updated] = [t for t in policy.tools or [] if t.name == "update"]
    assert updated.approval_workflow is None
    assert updated.conditions and updated.conditions[0].approval_workflow == "Review"


def test_member_proposal_requires_owner(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reader may propose only for themselves and cannot apply the proposal."""
    from preloop.services.policy_evaluator import evaluate_policy

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    reader = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="reader",
            email="reader@example.com",
            is_active=True,
        ),
    )
    role = crud_role.get_by_name(db_session, name="viewer")
    assert role
    crud_user_role.assign_role(db_session, user_id=reader.id, role_id=role.id)
    vars(reader)["_auth_session_digest"] = "reader-session"
    app.dependency_overrides[get_current_active_user] = lambda: reader
    draft = dict(
        ids=["agent/Bash"], action="deny", member_only=True, member_id=str(reader.id)
    )
    for override in (
        dict(member_id=str(test_user.id)),
        dict(member_only=False),
        dict(member_id=None),
    ):
        assert (
            client.post(ROOT, json={"member_rule": {**draft, **override}}).status_code
            == 403
        )
    assert client.get("/api/v1/scoped-rules/proposal-callers/member").status_code == 403
    assert client.post(ROOT, json={"scoped_rule": draft}).status_code == 403
    response = client.post(ROOT, json={"member_rule": draft})
    assert response.status_code == 201, response.text
    url = f"{ROOT}/{response.json()['id']}/apply"
    assert client.post(url).status_code == 403

    def outcome(member: models.User) -> str:
        """Read the scoped policy for this caller without recording a call."""
        return evaluate_policy(
            db_session,
            tool_name="Bash",
            tool_args={},
            tool_source="agent",
            user_id=member.id,
            account_id=member.account_id,
            record=False,
            subject_context={"managed_agent_id": str(uuid4())},
        ).action

    assert outcome(reader) != "deny"
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    vars(test_user)["_auth_session_digest"] = "review-session"
    review = client.get(ROOT).json()[0]
    assert review["diff"]["changes"][0]["new_value"]["member_id"] == str(reader.id)
    response = client.post(url)
    assert response.status_code == 200, response.text
    assert outcome(reader) == "deny"
    assert outcome(test_user) != "deny"
    assert client.post(url).status_code == 409

    for remove in (False, True):
        app.dependency_overrides[get_current_active_user] = lambda: reader
        tools = client.get("/api/v1/tools").json()
        bash = next(t for t in tools if t["name"] == "Bash")
        (row,) = bash["caller_rules"]
        edit = dict(
            draft,
            rule_id=row["id"],
            remove=remove,
            description="Revised",
            action="allow",
        )
        assert client.delete("/api/v1/access-rules/" + row["id"]).status_code == 403
        submitted = client.post(ROOT, json={"member_rule": edit})
        assert submitted.status_code == 201, submitted.text
        assert outcome(reader) == ("allow" if remove else "deny")
        app.dependency_overrides[get_current_active_user] = lambda: test_user
        review = client.get(ROOT).json()[0]
        diff = review["diff"]["changes"][0]
        assert diff["operation"] == ("remove" if remove else "replace")
        assert diff["old_value"]["member_id"] == str(reader.id)
        if remove:
            assert diff["old_value"]["description"] == "Revised"
        approved = client.post(f"{ROOT}/{submitted.json()['id']}/apply")
        assert approved.status_code == 200, approved.text
    assert outcome(reader) != "deny"


@pytest.mark.parametrize("kind", ["member", "client", "agent"])
@pytest.mark.parametrize("decision", ["apply", "decline", "revoke"])
def test_scoped_rule_proposal(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    decision: str,
) -> None:
    """A proposal can target another caller but only a manager can decide it."""
    from preloop.models.crud import crud_permission
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
    from preloop.services.subject_governance import get_subject_governance
    from tests.api.test_effective_access import _agent

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    account = test_user.account_id

    def member(name: str, *grants: str) -> models.User:
        """Assign only the named permissions to a new account member."""
        user = crud_user.create(
            db_session,
            obj_in=dict(
                account_id=account,
                username=name,
                email=f"{name}@example.com",
                is_active=True,
            ),
        )
        role = crud_role.create(
            db_session, obj_in={"account_id": account, "name": name}
        )
        for grant in grants:
            permission = crud_permission.get_by_name(db_session, name=grant)
            assert permission
            crud_role.assign_permission(
                db_session, role_id=role.id, permission_id=permission.id
            )
        crud_user_role.assign_role(db_session, user_id=user.id, role_id=role.id)
        vars(user)["_auth_session_digest"] = "console"
        return user

    proposer = member(
        "proposer",
        "view_tools",
        "view_policies",
        "propose_rule_changes",
        *(["manage_policies"] if decision == "apply" else []),
    )
    manager = member("reviewer", "manage_policies")
    scope: dict[str, Any]
    if kind == "client":
        crud_oauth_mcp_access_token.create(
            db_session,
            account_id=account,
            user_id=test_user.id,
            client_id="desktop",
            scopes=[],
            token=str(uuid4()),
        )
        key = f"{test_user.id}:desktop"
        scope = dict(client_id=key)
        bucket = "mcp_clients"
    elif kind == "agent":
        key = str(_agent(db_session, account, test_user.id).id)
        scope = dict(agent_only=True, agent_id=key)
        bucket = "managed_agents"
    else:
        key = str(test_user.id)
        scope = dict(member_only=True, member_id=key)
        bucket = "members"
    app.dependency_overrides[get_current_active_user] = lambda: proposer
    choices = client.get(f"/api/v1/scoped-rules/proposal-callers/{kind}")
    assert key in [row["id"] for row in choices.json()]
    draft = dict(
        ids=["builtin/search", "builtin/search_audit_log"],
        action="allow" if decision == "apply" else "deny",
        **scope,
    )
    rejected = client.post(
        ROOT,
        json={"scoped_rule": {**draft, "ids": ["builtin/search", "builtin/missing"]}},
    )
    assert rejected.status_code == 409 and "builtin/missing" in rejected.text
    invalid = {**draft, f"{kind}_id": str(uuid4())}
    assert client.post(ROOT, json={"scoped_rule": invalid}).status_code in (
        403,
        404,
        422,
    )
    result = client.post(ROOT, json={"scoped_rule": draft})
    assert result.status_code == 201, result.text
    pid = result.json()["id"]
    url = f"{ROOT}/{pid}"
    assert client.post(url + "/apply").status_code == 403
    if decision != "apply":
        assert client.post(url + "/decline").status_code == 403
    assert (
        client.post(
            "/api/v1/scoped-rules/apply", json={**draft, "revision": "a" * 64}
        ).status_code
        == 403
    )

    def live() -> bool:
        """Read the exact canonical binding for this caller."""
        from preloop.models.crud import crud_account

        row = crud_account.get(db_session, id=account)
        assert row
        config = get_subject_governance(
            row.meta_data, subject_type=bucket, subject_id=key
        )
        rules = config.get("tool_rules", {})
        assert bool(rules.get("search")) == bool(rules.get("search_audit_log"))
        return bool(rules.get("search"))

    assert not live()
    app.dependency_overrides[get_current_active_user] = lambda: manager
    [review] = client.get(ROOT).json()
    changes = review["diff"]["changes"]
    assert len(changes) == 2
    assert all(diff["new_value"][f"{kind}_id"] == key for diff in changes)
    assert all(diff["new_value"]["action"] == draft["action"] for diff in changes)
    if decision == "revoke":
        role = crud_user_role.get_user_roles(db_session, user_id=proposer.id)[0]
        crud_user_role.remove_role(db_session, user_id=proposer.id, role_id=role.id)
        assert client.post(url + "/apply").status_code == 409
        outcome = "conflict"
    else:
        assert client.post(url + "/" + decision).status_code == 200
        outcome = "applied" if decision == "apply" else "declined"
    assert live() == (decision == "apply")
    if decision == "apply":
        app.dependency_overrides[get_current_active_user] = lambda: proposer
        search = next(
            t for t in client.get("/api/v1/tools").json() if t["name"] == "search"
        )
        (visible,) = search["caller_rules"]
        assert visible["proposal_only"] and visible["action"] == "allow"
        app.dependency_overrides[get_current_active_user] = lambda: manager
    assert client.post(url + "/apply").status_code == 409
    audit = crud_audit_log.get_by_account(
        db_session, account_id=account, resource_id=pid
    )
    assert {(row.action, row.user_id) for row in audit} == {
        ("policy_proposal_proposed", proposer.id),
        ("policy_proposal_" + outcome, manager.id),
        *([("policy_proposal_denied", proposer.id)] if decision == "apply" else []),
    }


def test_bulk_console_review(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject the entire bad selection and require one independent decision."""
    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    vars(test_user)["_auth_session_digest"] = "proposal"
    second = {**ADD, "server": "agent", "tool": "Bash"}
    for bad in [dict(second, tool="missing"), dict(second, rule={"action": "unknown"})]:
        result = client.post(ROOT, json={"operations": [ADD, bad]})
        assert result.status_code == 422
        assert "Rule 2" in result.json()["detail"]
        assert client.get(ROOT).json() == []
    result = client.post(ROOT, json={"operations": [ADD, second]})
    assert result.status_code == 201, result.text
    url = f"{ROOT}/{result.json()['id']}"
    for action in ("apply", "decline"):
        assert client.post(f"{url}/{action}").status_code == 403
    [review] = client.get(ROOT).json()
    assert len(review["diff"]["changes"]) == 2
    assert review["own_proposal"]
    from preloop.models.crud import policy_proposal

    assert (
        policy_proposal.count_waiting(db_session, test_user.account_id, test_user.id)
        == 0
    )
    assert (
        policy_proposal.count_waiting(
            db_session, test_user.account_id, policy_reviewer.id
        )
        == 1
    )
    assert client.get(ROOT + "?decidable=true").json() == []
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    [role] = crud_user_role.get_user_roles(db_session, user_id=policy_reviewer.id)
    crud_user_role.remove_role(db_session, user_id=policy_reviewer.id, role_id=role.id)
    for action in ("apply", "decline"):
        denied = client.post(f"{url}/{action}")
        assert denied.status_code == 403
        assert "manage_policies" in denied.json()["detail"]
    crud_user_role.assign_role(db_session, user_id=policy_reviewer.id, role_id=role.id)
    response = client.post(f"{url}/apply")
    assert response.status_code == 200, response.text
    policy = export_current_policy(db_session, account_id=test_user.account_id)
    assert {t.name for t in policy.tools or [] if t.conditions} == {"Bash", ADD["tool"]}


def test_bulk_import_rollback(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure writing the second tool must undo the first tool's rules."""
    from preloop.services.policy import PolicyApplier
    from preloop.services.policy.schema import ToolCondition

    vars(test_user)["_auth_session_digest"] = "proposal"
    second = {**ADD, "server": "agent", "tool": "Bash"}
    result = client.post(ROOT, json={"operations": [ADD, second]})
    assert result.status_code == 201
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    write = PolicyApplier._apply_tool_conditions
    staged: list[UUID] = []

    def fail_second(
        self: PolicyApplier,
        tool_config_id: UUID,
        conditions: list[ToolCondition],
        dry_run: bool,
    ) -> None:
        """Simulate a late failure after the first real write."""
        if not dry_run:
            staged.append(tool_config_id)
            if len(staged) == 2:
                raise ValueError("Second write failed")
        write(self, tool_config_id, conditions, dry_run)

    monkeypatch.setattr(PolicyApplier, "_apply_tool_conditions", fail_second)
    response = client.post(f"{ROOT}/{result.json()['id']}/apply")
    assert len(staged) == 2
    assert response.status_code == 422
    policy = export_current_policy(db_session, account_id=test_user.account_id)
    assert not any(t.conditions for t in policy.tools or [])
    assert client.get(ROOT).json()[0]["status"] == "pending"


def test_personal_ask_proposal(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner approves the rule and the proposing member decides the calls."""
    from preloop.models.crud import crud_approval_workflow
    from preloop.models.crud.approval_workflow import member_route_id
    from tests.api.test_console_rules import _grant

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    account = test_user.account_id
    member = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=account,
            username="reader",
            email="reader@example.com",
            is_active=True,
        ),
    )
    _grant(
        db_session,
        member,
        "view_policies",
        "view_tools",
        "view_approvals",
        "decide_approvals",
        "manage_policies",
    )
    vars(member)["_auth_session_digest"] = "session"
    app.dependency_overrides[get_current_active_user] = lambda: member
    data = dict(
        ids=["builtin/search"],
        action="require_approval",
        member_only=True,
        member_id=str(member.id),
        member_decides=True,
    )
    response = client.post(ROOT, json={"member_rule": data})
    assert response.status_code == 201, response.text
    url = f"{ROOT}/{response.json()['id']}/apply"
    assert client.post(url).status_code == 403
    key = member_route_id(account, member.id)
    assert (
        crud_approval_workflow.get(
            db_session, id=key, account_id=str(account), include_member=True
        )
        is None
    )
    vars(test_user)["_auth_session_digest"] = "owner-session"
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    diff = client.get(ROOT).json()[0]["diff"]["changes"][0]["new_value"]
    assert diff["workflow"] == "The member this rule applies to"
    response = client.post(url)
    assert response.status_code == 200, response.text
    flow = crud_approval_workflow.get(
        db_session, id=key, account_id=str(account), include_member=True
    )
    assert flow and flow.approver_user_ids == [member.id]


def test_resubmit_scoped_conflict(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
) -> None:
    """A changed schema conflicts and only the proposer can replace the request."""
    from preloop.models.crud import crud_mcp_tool
    from tests.api.test_console_rules import _grant
    from tests.api.test_effective_access import _server

    _grant(db_session, policy_reviewer, "view_policies")
    vars(test_user)["_auth_session_digest"] = "console"
    server = _server(db_session, test_user.account_id)
    draft = dict(
        ids=[f"{server.id}/lookup"],
        member_only=True,
        member_id=str(test_user.id),
        action="deny",
    )
    pid = client.post(ROOT, json={"scoped_rule": draft}).json()["id"]
    resubmit = f"{ROOT}/{pid}/resubmit"
    assert client.post(resubmit).status_code == 409
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(name="lookup", input_schema={"type": "object", "required": ["id"]})
        ],
    )
    db_session.commit()
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 409
    [review] = client.get(ROOT).json()
    assert review["status"] == "conflict" and not review["can_resubmit"]
    assert client.post(resubmit).status_code == 404
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    [own] = client.get(ROOT).json()
    assert own["can_resubmit"]
    replacement = client.post(resubmit)
    assert replacement.status_code == 201, replacement.text
    assert client.post(resubmit).status_code == 409
    [old] = client.get(ROOT, params={"proposal": pid}).json()
    assert old["status"] == "withdrawn" and not old["can_resubmit"]
    [new] = client.get(ROOT).json()
    assert new["id"] == replacement.json()["id"] != pid
    assert new["status"] == "pending"
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    assert client.post(f"{ROOT}/{new['id']}/apply").status_code == 200


@pytest.mark.parametrize("version", [1, 2])
def test_scoped_previous_release(
    version: int,
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An owner can approve a member's proposal saved before grouped edits."""
    from preloop.models.crud import policy_proposal as queue
    from preloop.services.console_rules import RuleChange
    from tests.api.test_console_rules import _grant

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    member = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="member",
            email="member@example.com",
            is_active=True,
        ),
    )
    _grant(db_session, member, "view_tools", "view_policies", "propose_rule_changes")
    vars(member)["_auth_session_digest"] = "console"
    vars(test_user)["_auth_session_digest"] = "console"
    app.dependency_overrides[get_current_active_user] = lambda: member
    draft = dict(
        ids=["builtin/search"],
        member_only=True,
        member_id=str(member.id),
        action="deny",
    )
    dump = RuleChange.model_dump

    def previous_dump(self: RuleChange, **kwargs: Any) -> dict[str, Any]:
        """Simulate the complete request schema in #3474."""
        values = dump(self, **kwargs)
        del values["copies"], values["keep_enabled"]
        return values

    with monkeypatch.context() as previous:
        previous.setattr(RuleChange, "model_dump", previous_dump)
        previous.setattr(
            "preloop.api.endpoints.policy_proposals.SCOPED_REVIEW_VERSION", version
        )
        submitted = client.post(ROOT, json={"scoped_rule": draft})
    assert submitted.status_code == 201, submitted.text
    pid = submitted.json()["id"]
    row = queue.fetch(db_session, member.account_id, UUID(pid))
    assert row and "copies" not in row.patch["scoped_rule"]
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    approved = client.post(f"{ROOT}/{pid}/apply")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "applied"


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_scoped_inventory_refresh(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[int, ...],
) -> None:
    """Discovery and wording can change while three independent reviews wait."""
    from datetime import datetime

    from preloop.api.endpoints import console_rules as editor
    from preloop.models.crud import crud_account, crud_mcp_tool
    from preloop.services import proposal_effect
    from preloop.services.subject_governance import set_account_governance_defaults
    from tests.api.test_effective_access import _server

    vars(test_user)["_auth_session_digest"] = "console"
    server = _server(db_session, test_user.account_id)
    proposals = []
    revisions = {
        t["id"]: editor.rules.target_revision(t)
        for t in editor.inventory(db_session, test_user)
    }
    for tool in (f"{server.id}/lookup", f"{server.id}/refund", "builtin/search"):
        draft = dict(
            ids=[tool],
            member_only=True,
            member_id=str(test_user.id),
            action="deny",
            original_revision=revisions[tool],
        )
        submitted = client.post(ROOT, json={"scoped_rule": draft})
        assert submitted.status_code == 201, submitted.text
        proposals.append(submitted.json()["id"])

    # A successful scan updates discovery times even for identical schemas.
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(
                name=name, discovered_at="2026-12-11", updated_at=datetime(2026, 12, 11)
            )
            for name in ("lookup", "refund")
        ],
    )
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    account.meta_data = set_account_governance_defaults(
        account.meta_data, defaults={"follow_new_releases": False}
    )
    db_session.commit()
    monkeypatch.setattr(proposal_effect, "outcome", lambda *_: "Reworded decision")
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    for index in order:
        applied = client.post(f"{ROOT}/{proposals[index]}/apply")
        assert applied.status_code == 200, applied.text
        assert applied.json()["status"] == "applied"


@pytest.mark.parametrize("reverse", [False, True])
def test_independent_reviews(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
    reverse: bool,
) -> None:
    """Five changes share a caller and two share a destination."""
    from preloop.services.subject_governance import get_subject_governance
    from preloop.models.crud import crud_account

    vars(test_user)["_auth_session_digest"] = "console"
    from preloop.models.crud import crud_mcp_tool
    from tests.api.test_effective_access import _server

    server = _server(db_session, test_user.account_id)
    names = [f"operation_{i}" for i in range(54)]
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(
                name=name,
                description=name,
                input_schema={"type": "object", "properties": {}},
                discovered_at="2026-01-01",
            )
            for name in names
        ],
    )
    db_session.commit()
    ids = [f"{server.id}/{name}" for name in names]
    tools = [ids[:1], ids[1:12], ids[12:41], ids[41:52], ids[52:]]
    proposals = []
    for i, tool in enumerate(tools + [tools[0]]):
        draft = dict(
            ids=tool,
            member_only=True,
            member_id=str(test_user.id),
            member_decides=i in (0, 1),
            action="require_approval"
            if i in (0, 1)
            else "allow"
            if i in (3, 4)
            else "deny",
            approval_behavior="every_call" if i in (0, 1) else None,
        )
        response = client.post(ROOT, json={"scoped_rule": draft})
        assert response.status_code == 201, response.text
        proposals.append(response.json()["id"])
    overlap = proposals.pop()
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    response = client.get(ROOT)
    assert response.status_code == 200, response.text
    pending = response.json()
    assert {r["effect"]["risk"] for r in pending} == {"tightens", "same"}
    assert all(not r["summary"]["loosens"] for r in pending)
    assert any(
        r["effect"]["groups"][0]["after"].endswith("every call") for r in pending
    )
    for pid in reversed(proposals) if reverse else proposals:
        response = client.post(f"{ROOT}/{pid}/apply")
        assert response.status_code == 200, response.text
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    rules = get_subject_governance(
        account.meta_data, subject_type="members", subject_id=str(test_user.id)
    )["tool_rules"]
    from collections import Counter

    assert len(rules) == 54
    assert Counter(row[0]["action"] for row in rules.values()) == {
        "allow": 13,
        "deny": 29,
        "require_approval": 12,
    }
    assert client.post(f"{ROOT}/{overlap}/apply").status_code == 409
    [conflict] = client.get(ROOT).json()
    assert conflict["status"] == "conflict" and conflict["id"] == overlap
    assert client.post(f"{ROOT}/{overlap}/apply").status_code == 409
    assert (
        client.post(
            f"{ROOT}/{overlap}/decline", json={"reason": "Review the existing hold."}
        ).status_code
        == 200
    )
    assert not client.get(ROOT).json()


def test_independent_tool_import(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
) -> None:
    """A minimal tool patch must preserve another reviewed tool."""
    vars(test_user)["_auth_session_digest"] = "console"
    ids = [
        client.post(ROOT, json={"operations": [dict(ADD, tool=name)]}).json()["id"]
        for name in ("search", "search_audit_log")
    ]
    for pid in ids:
        response = client.post(f"{ROOT}/{pid}/apply")
        assert response.status_code == 200, response.text


def test_review_effect_and_feedback(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare real tool access and notify the proposer after a route change."""
    from preloop.models.crud import crud_approval_workflow
    from tests.api.test_effective_access import _server
    from tests.api.console_inbox_support import workflow
    from tests.api.test_console_rules import _grant

    # Rerouting to the reviewer needs a reviewer who may decide approvals.
    _grant(db_session, policy_reviewer, "view_approvals", "decide_approvals")
    vars(test_user)["_auth_session_digest"] = "console"
    route = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    server = _server(db_session, test_user.account_id)
    body = dict(
        ids=[f"{server.id}/lookup", f"{server.id}/refund"],
        action="require_approval",
        member_only=True,
        member_id=str(policy_reviewer.id),
        workflow_id=str(route.id),
    )
    submitted = client.post(ROOT, json={"scoped_rule": body})
    assert submitted.status_code == 201, submitted.text
    pid = submitted.json()["id"]
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    response = client.get(ROOT, params={"prefix": pid[:8].upper()})
    assert response.status_code == 200, response.text
    [review] = response.json()
    assert review["id"] == pid
    assert review["proposer_name"] == (test_user.full_name or test_user.username)
    effect = review["effect"]
    assert effect["caller"] == policy_reviewer.username
    assert effect["risk"] == "tightens", effect
    assert not review["summary"]["loosens"]
    assert "route defaults" in effect["cadence"]
    assert route.name in effect["recipient"]
    [group] = effect["groups"]
    assert group["server"] == "Payments"
    assert group["before"] == "Allowed by default"
    assert sorted(group["tools"]) == ["lookup", "refund"]
    crud_approval_workflow.update(
        db_session, db_obj=route, obj_in={"approver_user_ids": [policy_reviewer.id]}
    )
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 409
    [stale] = client.get(ROOT).json()
    assert stale["status"] == "conflict"
    assert stale["current_effect"]["recipient"] != effect["recipient"]
    from preloop.services import policy_proposal_delivery as delivery

    sent = Mock()
    monkeypatch.setattr("preloop.services.request_delivery.send_email", sent)
    monkeypatch.setattr(delivery, "notify", original_notify)
    reason = "Please check <reviewers>."
    assert (
        client.post(f"{ROOT}/{pid}/decline", json={"reason": "  "}).status_code == 422
    )
    assert (
        client.post(f"{ROOT}/{pid}/decline", json={"reason": reason}).status_code == 200
    )
    [receipt] = client.get(ROOT, params={"proposal": pid}).json()
    assert receipt["reason"] == reason
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    [feedback] = client.get(ROOT + "/mine", params={"proposal": pid}).json()
    assert feedback["reason"] == reason and "diff" not in feedback
    assert feedback["can_resubmit"] and client.get(ROOT + "/mine").json() == [feedback]
    monkeypatch.setattr(delivery, "notify", lambda *_: None)
    resubmit = f"{ROOT}/{pid}/resubmit"
    replacement = client.post(resubmit)
    assert replacement.status_code == 201, replacement.text
    assert client.post(resubmit).status_code == 409
    [fresh] = client.get(ROOT + "/mine").json()
    assert fresh["id"] == replacement.json()["id"] != pid
    assert fresh["status"] == "pending" and not fresh["can_resubmit"]
    assert client.post(f"{ROOT}/{fresh['id']}/apply").status_code == 403
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    [updated] = client.get(ROOT).json()
    assert updated["effect"] == stale["current_effect"]
    assert client.post(f"{ROOT}/{fresh['id']}/apply").status_code == 200
    sent.assert_called_once()
    assert sent.call_args.args[0] == test_user.email
    assert reason in sent.call_args.args[2]
    assert "&lt;reviewers&gt;" in sent.call_args.args[3]
    logs = crud_audit_log.get_by_account(
        db_session, account_id=test_user.account_id, resource_id=pid
    )
    assert any(
        log.action == "policy_proposal_declined"
        and (log.details or {}).get("reason") == reason
        for log in logs
    )


@pytest.mark.parametrize("removed", [False, True])
def test_review_deny_to_allow(
    removed: bool,
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    policy_reviewer: models.User,
    db_session: Session,
    app: FastAPI,
) -> None:
    """An explicit change from blocked to allowed needs a loosening warning."""
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import get_subject_governance
    from tests.api.test_effective_access import _server

    server = _server(db_session, test_user.account_id)
    vars(test_user)["_auth_session_digest"] = "console"
    draft = dict(
        ids=[f"{server.id}/lookup"],
        member_only=True,
        member_id=str(test_user.id),
        action="deny",
    )
    pid = client.post(ROOT, json={"scoped_rule": draft}).json()["id"]
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 200
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    rules = get_subject_governance(
        account.meta_data, subject_type="members", subject_id=str(test_user.id)
    )
    rule = rules["tool_rules"]["pay_lookup"][0]
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    from preloop.models.crud.access_request import digest

    draft.update(rule_id=rule["id"], rule_revision=digest(rule), action="allow")
    assert client.post(ROOT, json={"scoped_rule": draft}).status_code == 201
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    [review] = client.get(ROOT).json()
    assert review["summary"]["loosens"]
    [group] = review["effect"]["groups"]
    assert group["before"] == "Blocked"
    assert group["after"] == "Explicitly allowed"

    # A second edit wins review while the first is still pending.
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    draft.update(action="deny", description="Updated restriction", remove=removed)
    other = client.post(ROOT, json={"scoped_rule": draft}).json()["id"]
    app.dependency_overrides[get_current_active_user] = lambda: policy_reviewer
    assert client.post(f"{ROOT}/{other}/apply").status_code == 200
    pid = review["id"]
    failed = client.post(f"{ROOT}/{pid}/apply")
    assert failed.status_code == 409
    if removed:
        assert failed.headers.get("X-Rule-Unavailable") == "true"
        [conflict] = client.get(ROOT).json()
        assert conflict["rule_unavailable"]
        app.dependency_overrides[get_current_active_user] = lambda: test_user
        [own] = client.get(ROOT + "/mine").json()
        assert own["rule_unavailable"] and not own["can_resubmit"]
        assert "reopen_rule" not in own
        assert client.post(f"{ROOT}/{pid}/resubmit").status_code == 409
        draft.update(remove=False, action="allow")
        assert (
            client.post(ROOT, json={"scoped_rule": draft, "replaces": pid}).status_code
            == 409
        )
        assert client.get(ROOT + "/mine").json() == [own]
        return
    assert failed.headers.get("X-Rule-Changed") == "true"
    [conflict] = client.get(ROOT).json()
    assert conflict["rule_changed"] and "reopen_rule" not in conflict
    assert (
        client.post(
            f"{ROOT}/{pid}/decline", json={"reason": "Reopen the rule."}
        ).status_code
        == 200
    )
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    [own] = client.get(ROOT + "/mine").json()
    assert not own["can_resubmit"]
    assert own["reopen_rule"]["action"] == "allow"
    assert own["reopen_rule"]["rule_id"] == rule["id"]
    assert "rule_revision" not in own["reopen_rule"]
    assert client.post(f"{ROOT}/{pid}/resubmit").status_code == 409
    refreshed = crud_account.get(db_session, id=test_user.account_id)
    assert refreshed
    latest = get_subject_governance(
        refreshed.meta_data, subject_type="members", subject_id=str(test_user.id)
    )["tool_rules"]["pay_lookup"][0]
    # The rule changed between the editor read and the replacement POST.
    draft.update(action="allow")
    stale = client.post(ROOT, json={"scoped_rule": draft, "replaces": pid})
    assert stale.status_code == 409
    assert client.get(ROOT + "/mine").json() == [own]
    draft.update(rule_revision=digest(latest))
    body = {"scoped_rule": draft, "replaces": pid}
    wrong = {**body, "scoped_rule": {**draft, "rule_id": str(uuid4())}}
    assert client.post(ROOT, json=wrong).status_code == 409
    replacement = client.post(ROOT, json=body)
    assert replacement.status_code == 201, replacement.text
    assert client.post(ROOT, json=body).status_code == 409
    [pending] = client.get(ROOT + "/mine").json()
    assert pending["id"] == replacement.json()["id"]


@pytest.mark.asyncio
async def test_member_withdrawal(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the human proposer can retire their pending request, exactly once."""
    from preloop.services import policy_proposal_delivery

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    member = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="member",
            email="member@example.com",
            is_active=True,
        ),
    )
    role = crud_role.get_by_name(db_session, name="viewer")
    assert role
    crud_user_role.assign_role(db_session, user_id=member.id, role_id=role.id)
    other = await mcp._read("propose_policy_change", {"operations": [ADD]}, None)
    caller.user_id = str(member.id)
    monkeypatch.setattr(tool_sets, "can_manage", lambda *_: False)
    vars(member)["_auth_session_digest"] = "member-session"
    app.dependency_overrides[get_current_active_user] = lambda: member
    body = {
        "member_rule": dict(
            ids=["agent/Bash"],
            action="deny",
            member_only=True,
            member_id=str(member.id),
        )
    }
    pid = client.post(ROOT, json=body).json()["id"]
    url = f"{ROOT}/{pid}/withdraw"
    mine = ROOT + "/mine"
    assert client.get(ROOT).status_code == 403
    assert client.get(mine, params={"proposal": other["id"]}).json() == []
    assert client.post(f"{ROOT}/{other['id']}/withdraw").status_code == 404
    rows = client.get(mine).json()
    assert [row["id"] for row in rows] == [pid]
    assert rows[0]["can_withdraw"] and "simulation" not in rows[0]
    assert "patch" not in rows[0] and "diff" not in rows[0]
    for action in ("apply", "decline"):
        assert client.post(f"{ROOT}/{pid}/{action}").status_code == 403
    assert [r["id"] for r in await mcp._read("list_policy_proposals", {}, None)] == [
        pid
    ]
    with pytest.raises(ToolError, match="unavailable"):
        await mcp._read("get_policy_proposal", {"proposal_id": other["id"]}, None)
    with pytest.raises(ToolError, match="administrator"):
        await mcp._read("propose_policy_change", {"operations": [ADD]}, None)
    vars(test_user)["_auth_session_digest"] = "review-session"
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    assert client.post(url).status_code == 404
    assert not client.get(ROOT, params={"proposal": pid}).json()[0]["can_withdraw"]
    app.dependency_overrides[get_current_active_user] = lambda: member
    notify = Mock()
    monkeypatch.setattr(policy_proposal_delivery, "notify", notify)
    response = client.post(url)
    assert response.status_code == 200 and response.json()["status"] == "withdrawn"
    assert client.post(url).status_code == 409
    notify.assert_called_once()
    assert notify.call_args.args[1].status == "withdrawn"
    assert client.get(mine).json() == []
    assert not client.get(mine, params={"proposal": pid}).json()[0]["can_withdraw"]
    result = await mcp._read("get_policy_proposal", {"proposal_id": pid}, None)
    assert result["status"] == "withdrawn" and "simulation" not in result
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    assert [item["id"] for item in client.get(ROOT).json()] == [other["id"]]
    assert client.post(f"{ROOT}/{pid}/apply").status_code == 409
    assert client.post(f"{ROOT}/{pid}/decline").status_code == 409
    events = crud_audit_log.get_by_account(
        db_session, account_id=test_user.account_id, resource_id=pid
    )
    assert [
        event.user_id for event in events if event.action == "policy_proposal_withdrawn"
    ] == [member.id]


@pytest.mark.parametrize(
    ("route", "behavior", "risk"),
    [
        ("Review", None, "reroutes"),
        ("Default", "every_call", "reroutes"),
        ("Review", "attended_only", "reroutes"),
        ("Default", None, "same"),
    ],
)
def test_account_ask_effect(route: str, behavior: str | None, risk: str) -> None:
    """Compare explicit Ask rules with the inherited route and cadence."""
    from preloop.services.policy.schema import PolicyDocument
    from preloop.services.proposal_effect import tool_effect

    tool = dict(name="lookup", source="Billing")
    live = PolicyDocument.model_validate(
        dict(
            metadata=dict(name="Live"),
            tools=[tool],
            defaults=dict(
                unknown_tools="require_approval", default_approval_workflow="Default"
            ),
        )
    )
    rule = dict(expression="true", approval_workflow=route, approval_behavior=behavior)
    patch = PolicyDocument.model_validate(
        dict(metadata=dict(name="Patch"), tools=[dict(tool, conditions=[rule])])
    )
    assert tool_effect(live, patch)["risk"] == risk


@pytest.mark.parametrize(
    ("other", "risk"),
    [
        (None, "tightens"),
        (dict(conditions=[dict(expression="true")]), "unknown"),
        (dict(conditions=[dict(expression="args.amount > 0")]), "unknown"),
        (dict(enabled=False), "loosens"),
        (dict(enabled=True), "tightens"),
    ],
)
def test_mixed_approval_effect(other: dict[str, Any] | None, risk: str) -> None:
    """A route change must not mask unresolved outcomes or access changes."""
    from preloop.services.policy.schema import PolicyDocument
    from preloop.services.proposal_effect import tool_effect

    tools = [dict(name="lookup", approval_workflow="Review")]
    if other is not None:
        tools.append(dict(name="refund", **other))
    live = PolicyDocument.model_validate(dict(metadata=dict(name="Live"), tools=tools))
    patch = PolicyDocument.model_validate(
        dict(
            metadata=dict(name="Patch"),
            tools=[
                dict(name=name, approval_workflow="Finance")
                for name in ("lookup", "refund")
            ],
        )
    )
    assert tool_effect(live, patch)["risk"] == risk


@pytest.mark.parametrize(
    ("kind", "change_route", "behavior", "risk"),
    [
        ("member", True, "every_call", "reroutes"),
        ("agent", True, None, "reroutes"),
        ("client", False, "every_call", "reroutes"),
        ("member", False, None, "same"),
    ],
)
def test_scoped_ask_effect(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    kind: str,
    change_route: bool,
    behavior: str | None,
    risk: str,
) -> None:
    """Evaluate the actual caller against an account that already asks."""
    from preloop.models.crud import crud_account
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
    from tests.api.console_inbox_support import workflow
    from tests.api.test_effective_access import _agent, _server

    vars(test_user)["_auth_session_digest"] = "console"
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    default = workflow(db_session, test_user, users=[test_user.id])
    defaults = dict(
        unknown_tools="require_approval", default_approval_workflow=default.name
    )
    crud_account.update(
        db_session, db_obj=account, obj_in={"meta_data": {"policy_defaults": defaults}}
    )
    server = _server(db_session, account.id)
    draft: dict[str, Any] = dict(
        ids=[f"{server.id}/lookup"],
        action="require_approval",
        approval_behavior=behavior,
        workflow_id=str(default.id),
    )
    if kind == "member":
        draft.update(member_only=True, member_id=str(test_user.id))
        if change_route:
            draft.update(member_decides=True, workflow_id=None)
    elif kind == "agent":
        agent = _agent(db_session, account.id, test_user.id)
        route = workflow(db_session, test_user, users=[test_user.id])
        draft.update(agent_only=True, agent_id=str(agent.id), workflow_id=str(route.id))
    else:
        crud_oauth_mcp_access_token.create(
            db_session,
            account_id=account.id,
            user_id=test_user.id,
            client_id="desktop",
            scopes=[],
            token=str(uuid4()),
        )
        draft.update(client_id=f"{test_user.id}:desktop")
    db_session.commit()
    response = client.post(ROOT, json={"scoped_rule": draft})
    assert response.status_code == 201, response.text
    [review] = client.get(ROOT).json()
    effect = review["effect"]
    assert effect["risk"] == risk, effect
    assert not review["summary"]["impact_unknown"]
    assert not review["summary"]["loosens"]
    assert effect["caller_approves"] == (kind == "member")


@pytest.mark.parametrize("reverse", [False, True])
def test_same_tool_conditional_proposals(
    caller: UserContext,
    client: TestClient,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    app: FastAPI,
    reverse: bool,
) -> None:
    """Append independent CEL rules in either order and reject stale edits."""
    from preloop.models.crud import crud_account, crud_mcp_tool
    from preloop.services.subject_governance import get_subject_governance
    from tests.api.test_effective_access import _server
    from tests.permission_helpers import grant_permission

    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    member = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            username="proposer",
            email="proposer@example.com",
            is_active=True,
        ),
    )
    for permission in (
        "view_tools",
        "view_policies",
        "propose_rule_changes",
        "view_approvals",
        "decide_approvals",
    ):
        grant_permission(db_session, member, permission)
    vars(member)["_auth_session_digest"] = "console"
    vars(test_user)["_auth_session_digest"] = "owner"
    server = _server(db_session, test_user.account_id)
    tool = "COMPOSIO_MULTI_EXECUTE_TOOL"
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=server.id,
        tools=[
            dict(name=tool, input_schema={"type": "object"}, discovered_at="2026-01-01")
        ],
    )
    db_session.commit()

    def propose(action: str, operation: str, rule_id: str | None = None) -> str:
        """Queue a rule for the same member and upstream tool."""
        app.dependency_overrides[get_current_active_user] = lambda: member
        draft = dict(
            ids=[f"{server.id}/{tool}"],
            member_only=True,
            member_id=str(member.id),
            rule_id=rule_id,
            action=action,
            member_decides=action == "require_approval",
            condition_expression=f'args.tools[0].tool_slug == "{operation}"',
        )
        result = client.post(ROOT, json={"scoped_rule": draft})
        assert result.status_code == 201, result.text
        return f"{ROOT}/{result.json()['id']}/apply"

    proposals = [propose("allow", "READ"), propose("require_approval", "WRITE")]
    overlapping = propose("deny", "READ")
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    for url in reversed(proposals) if reverse else proposals:
        applied = client.post(url)
        assert applied.status_code == 200, applied.text
        assert applied.json()["status"] == "applied"

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    rules = get_subject_governance(
        account.meta_data, subject_type="members", subject_id=str(member.id)
    )["tool_rules"][f"pay_{tool}"]
    assert len({r["id"] for r in rules}) == 2
    assert [r["priority"] for r in rules] == [0, 1]
    assert {r["action"]: r["condition_expression"] for r in rules} == {
        "allow": 'args.tools[0].tool_slug == "READ"',
        "require_approval": 'args.tools[0].tool_slug == "WRITE"',
    }
    assert client.post(overlapping).status_code == 409
    first = propose("deny", "REMOVE", rules[0]["id"])
    stale = propose("deny", "MODIFY", rules[0]["id"])
    sibling = propose("deny", "CREATE", rules[1]["id"])
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    assert client.post(first).status_code == 200
    assert client.post(stale).status_code == 409
    assert client.post(sibling).status_code == 200


@pytest.mark.parametrize(
    ("source", "defaults", "before", "risk"),
    [
        ("builtin", None, "Allowed by default", "tightens"),
        ("Example", None, "Allowed by default", "tightens"),
        ("Example", {"unknown_tools": "deny"}, "Blocked by default", "loosens"),
        (
            "Example",
            {"require_approval_for_new_tools": True},
            "Impact unknown",
            "unknown",
        ),
    ],
)
def test_first_plain_rule(
    source: str, defaults: dict[str, Any] | None, before: str, risk: str
) -> None:
    """Use the inherited outcome when a tool has no prior override."""
    from preloop.services.policy.schema import PolicyDocument
    from preloop.services.proposal_effect import tool_effect

    live = PolicyDocument.model_validate(
        dict(metadata=dict(name="Live"), defaults=defaults)
    )
    patch = PolicyDocument.model_validate(
        dict(
            metadata=dict(name="Patch"),
            tools=[dict(name="lookup", source=source, approval_workflow="Review")],
        )
    )
    effect = tool_effect(live, patch)
    assert effect["groups"][0]["before"] == before
    assert effect["risk"] == risk
