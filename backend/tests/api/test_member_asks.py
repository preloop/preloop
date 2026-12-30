"""Owner control and per-call routing across policy and delivery."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.approval_workflow import member_route_id
from preloop.models.db.session import SyncApprovalSession
from preloop.services.console_rules import RuleChange
from preloop.services.policy.schema import PolicyDocument
from preloop.services.policy_evaluator import evaluate_policy, evaluate_policy_async
from preloop.services.subject_governance import set_subject_governance
from tests.api.console_inbox_support import person, workflow
from tests.permission_helpers import grant_permission


@pytest.fixture
def member(db_session: Session, test_user: models.User) -> models.User:
    """Give the target only the two grants needed to review a request."""
    test_user._auth_session_digest = "console"
    target = person(db_session, test_user, "Example member")
    target.email_verified = True
    target.is_active = True
    for permission in ("view_approvals", "decide_approvals"):
        grant_permission(db_session, target, permission)
    db_session.commit()
    return target


def url(member: models.User) -> str:
    """Address the member independently of any policy editor."""
    return f"/api/v1/users/{member.id}/own-asks"


def enable(client: TestClient, member: models.User) -> None:
    """Use the owner API to enable routing."""
    result = client.put(url(member), json={"enabled": True})
    assert result.status_code == 200, result.text
    assert result.json()["enabled"]


@pytest.mark.parametrize(
    "kind", ["manager", "api_key", "cli", "delegated", "agent", "member"]
)
def test_writes(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    member: models.User,
    kind: str,
) -> None:
    """No implicit OSS permission or delegated owner can flip either state."""
    assert client.get(url(member)).json()["enabled"] is False
    enable(client, member)
    if kind == "member":
        from preloop.api.auth import get_current_active_user

        member._auth_session_digest = "signed-in"
        client.app.dependency_overrides[get_current_active_user] = lambda: member
        assert client.get(url(member)).json() == {
            "enabled": True,
            "can_edit": False,
            "eligible": True,
        }
        assert client.put(url(member), json={"enabled": False}).status_code == 403
        return
    if kind == "manager":
        owner = crud.crud_role.get_by_name(db_session, name="owner")
        crud.crud_user_role.remove_role(
            db_session, user_id=test_user.id, role_id=owner.id
        )
        grant_permission(db_session, test_user, "manage_policies")
    elif kind == "api_key":
        test_user._auth_api_key = object()
    elif kind == "agent":
        test_user._auth_managed_agent_id = uuid4()
    elif kind == "cli":
        test_user._auth_cli_session = True
    else:
        test_user._auth_impersonated = True
    for value in (False, True):
        assert client.put(url(member), json={"enabled": value}).status_code == 403
    assert client.get(url(test_user)).status_code == 200


def test_no_side_doors() -> None:
    """Policy imports, proposals and whole-config saves cannot grant or revoke."""
    with pytest.raises(ValidationError, match="decide_own_asks"):
        PolicyDocument.model_validate(
            {"metadata": {"name": "Example"}, "decide_own_asks": True}
        )
    with pytest.raises(ValidationError, match="decide_own_asks"):
        RuleChange.model_validate({"action": "allow", "decide_own_asks": True})
    scope = dict(subject_type="members", subject_id=str(uuid4()))
    for before in (False, True):
        saved = {"decide_own_asks": before}
        meta = {"subject_governance": {"members": {scope["subject_id"]: saved}}}
        for change in (None, {"decide_own_asks": not before}):
            result = set_subject_governance(meta, **scope, config=change)
            config = result["subject_governance"]["members"].get(
                scope["subject_id"], {}
            )
            assert bool(config.get("decide_own_asks")) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "site",
    [
        "tool",
        "account",
        "named",
        "unknown",
        "replay",
        "native",
        "scoped",
        "deny",
        "allow",
        "unattended",
        "quorum",
        "external",
        "escalation",
        "registry",
    ],
)
async def test_policy(
    db_session: Session,
    test_user: models.User,
    client: TestClient,
    member: models.User,
    site: str,
    asynchronous: bool,
) -> None:
    """Only final per-call Asks move, preserving the rule and its restrictions."""
    db = db_session
    route = workflow(db, test_user, users=[test_user.id])
    route.timeout_seconds = 931
    route.is_default = True
    if site == "external":
        route.approval_config = {"external_approval_link": True}
    if site == "escalation":
        route.escalation_user_ids = [test_user.id]
    route.approvals_required = 2 if site == "quorum" else 1
    account = crud.crud_account.lock_for_update(db, account_id=test_user.account_id)
    rule = {
        "condition_expression": "true",
        "action": "require_approval",
        "inherit_on_miss": True,
    }
    meta = set_subject_governance(
        account.meta_data,
        subject_type="members",
        subject_id=str(member.id),
        config={"tool_rules": {"lookup": [rule]}}
        if site in ("scoped", "deny")
        else None,
    )
    if site in ("unknown", "registry"):
        meta["policy_defaults"] = {
            "unknown_tools": "require_approval",
            "require_approval_for_new_tools": site == "registry",
            "default_approval_workflow": route.name,
        }
    crud.crud_account.save_metadata(db, account=account, meta_data=meta)
    source = "agent" if site == "native" else "mcp"
    config = models.ToolConfiguration(
        account_id=account.id,
        tool_name="lookup",
        tool_source=source,
        approval_workflow_id=route.id if site == "tool" else None,
        is_enabled=True,
    )
    db.add(config)
    db.flush()
    if site not in ("tool", "unknown", "registry", "scoped"):
        db.add(
            models.ToolAccessRule(
                account_id=account.id,
                tool_configuration_id=config.id,
                action=site if site in ("deny", "allow") else "require_approval",
                condition_expression="true",
                condition_type="simple",
                priority=1,
                approval_behavior="attended_only"
                if site == "unattended"
                else "every_call"
                if site == "named"
                else None,
                approval_workflow_id=route.id if site == "named" else None,
            )
        )
    db.commit()

    async def evaluate() -> Any:
        """Use the same database snapshot for both evaluator implementations."""
        options = dict(
            tool_name="lookup",
            account_id=account.id,
            user_id=None if site == "replay" else member.id,
            tool_args={},
            tool_source=source,
            tool_configuration_id=config.id,
            subject_context={
                "unattended": site == "unattended",
                "user_id": str(member.id),
            },
            record=False,
        )
        if asynchronous:
            return await evaluate_policy_async(SyncApprovalSession(db), **options)
        return evaluate_policy(db, **options)

    original = await evaluate()
    enable(client, member)
    actual = await evaluate()
    if site in ("deny", "allow", "unattended"):
        assert actual.action == ("deny" if site == "unattended" else site)
    else:
        assert actual.action == original.action == "require_approval"
        assert original.approval_workflow_id == route.id
        if site in ("quorum", "external", "escalation", "registry"):
            assert actual.approval_workflow_id == route.id
        else:
            assert actual.approval_workflow_id == member_route_id(account.id, member.id)
            assert actual.rule_context["member_decision"]["timeout_seconds"] == 931
            assert actual.source == original.source
            if site == "named":
                assert actual.rule_context["approval_behavior"] == "every_call"
    assert client.put(url(member), json={"enabled": False}).status_code == 200
    assert await evaluate() == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remaining",
    ["view_approvals", "decide_approvals"],
)
async def test_delivery(
    db_session: Session,
    test_user: models.User,
    member: models.User,
    client: TestClient,
    remaining: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delivery-only gates use the same permission checks and original deadline."""
    from preloop.services.member_asks import delivery

    original = workflow(db_session, test_user, users=[test_user.id])
    original.timeout_seconds = 901
    enable(client, member)
    context = {"source": "agent_permission_hook", "decision": "require_approval"}

    async def resolve() -> Any:
        """Resolve the route selected after policy evaluation."""
        return await delivery(
            SyncApprovalSession(db_session), original, member.id, context
        )

    selected, snapshot = await resolve()
    assert selected.approver_user_ids == [member.id]
    assert selected.timeout_seconds == 901
    assert snapshot["member_decision"]["workflow_id"] == str(original.id)
    assert snapshot["source"] == "agent_permission_hook"
    member.is_active = False
    db_session.flush()
    assert await resolve() == (original, context)
    recovered, restored = await delivery(
        SyncApprovalSession(db_session), selected, member.id, snapshot
    )
    assert recovered.id == original.id and "member_decision" not in restored
    member.is_active = True
    db_session.flush()
    monkeypatch.setattr(
        "preloop.models.crud.approval_readiness.members_have_full_access", lambda: False
    )
    for role in crud.crud_user_role.get_user_roles(db_session, user_id=member.id):
        crud.crud_user_role.remove_role(db_session, user_id=member.id, role_id=role.id)
    grant_permission(db_session, member, remaining)
    assert await resolve() == (original, context)
    assert await delivery(
        SyncApprovalSession(db_session), original, uuid4(), context
    ) == (original, context)


@pytest.mark.asyncio
async def test_member_decides_mcp_call(
    client: TestClient,
    db_session: Session,
    member: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run tools/call through policy, storage, HTTP approval and dispatch."""
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    from mcp import types
    from preloop.api.auth import get_current_active_user
    from preloop.api.endpoints import approval_requests
    from preloop.services.approval_service import ApprovalService
    from preloop.services.dynamic_mcp_server import DynamicMCPServer, UserContext
    from tests.api.test_effective_access import _agent

    route = workflow(db_session, test_user, users=[test_user.id])
    route.timeout_seconds = 817
    db_session.add(
        models.ToolConfiguration(
            account_id=member.account_id,
            tool_source="mcp",
            tool_name="lookup",
            is_enabled=True,
            approval_workflow_id=route.id,
        )
    )
    agent = _agent(db_session, member.account_id, member.id)
    enable(client, member)
    context = UserContext(
        None,
        str(member.account_id),
        "agent",
        enabled_proxied_tools=["lookup"],
        managed_agent_id=str(agent.id),
        requester_session_digest="a" * 64,
    )
    server = DynamicMCPServer()
    upstream = AsyncMock(return_value="found")
    server.register_proxied_tool("lookup", "Read an item", {"type": "object"}, upstream)
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        lambda: context,
    )
    monkeypatch.setattr(
        "preloop.services.dynamic_mcp_server._enqueue_tool_execution", AsyncMock()
    )
    session = SyncApprovalSession(db_session)
    monkeypatch.setattr(session, "expunge", db_session.expunge, raising=False)
    monkeypatch.setattr(
        "preloop.models.db.session.get_async_db_session", lambda: nullcontext(session)
    )
    monkeypatch.setattr(
        approval_requests, "get_async_db_session", lambda: nullcontext(session)
    )
    monkeypatch.setattr(
        "preloop.services.approval_summary.generate_approval_summary",
        AsyncMock(return_value="Look up item"),
    )
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
    client.app.dependency_overrides[get_current_active_user] = lambda: member
    statuses: list[int] = []
    requests: list[str] = []

    async def notify(
        service: ApprovalService,
        request: models.ApprovalRequest,
        flow: models.ApprovalWorkflow,
        **kwargs: Any,
    ) -> None:
        """Respond as a member from a different login while MCP is blocked."""
        upstream.assert_not_awaited()
        assert flow.approver_user_ids == [member.id]
        assert request.approval_workflow_id == member_route_id(
            member.account_id, member.id
        )
        assert request.rule_context["member_decision"]["timeout_seconds"] == 817
        assert (
            abs((request.expires_at - request.requested_at).total_seconds() - 817) < 2
        )
        requests.append(f"/api/v1/approval-requests/{request.id}")
        path = requests[-1] + "/approve"
        for digest in ("a" * 64, "b" * 64):
            member._auth_session_digest = digest
            result = client.post(path, json={})
            statuses.append(result.status_code)

    monkeypatch.setattr(ApprovalService, "send_notifications", notify)
    call = server.server._request_handlers["tools/call"]
    response = await call.handler(
        None, types.CallToolRequestParams(name="lookup", arguments={"item": 1})
    )
    assert statuses == [403, 200], response
    assert upstream.await_count, response.content[0].text
    upstream.assert_awaited_once_with(item=1)
    assert "found" in response.content[0].text
    timeline = client.get(requests[0] + "/history").json()
    assert "member" in timeline[0]["detail"].lower()
    readiness = client.get(requests[0] + "/readiness").json()
    assert readiness["timeout_seconds"] == 817
    assert readiness["deciders"] == [member.full_name]


def test_member_preview_and_audit(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    member: models.User,
) -> None:
    """A named sensitive-data check and Test as both describe the actual recipient."""

    from preloop.models.crud import console_preference
    from preloop.services.effective_access import preview_access
    from tests.api.test_effective_access import _sensitive

    original = workflow(db_session, test_user, users=[test_user.id])
    original.timeout_seconds = 912
    db_session.commit()
    _sensitive(
        db_session,
        test_user.account_id,
        {
            "rules": [
                {
                    "id": "review",
                    "on": ["tool.args"],
                    "condition": "true",
                    "action": "require_approval",
                    "approval_workflow": original.name,
                }
            ]
        },
    )
    enable(client, member)
    changes = crud.crud_audit_log.get_by_account(
        db_session,
        account_id=member.account_id,
        action="member_approval_updated",
        resource_id=str(member.id),
        limit=1,
    )
    assert changes and changes[0].user_id == test_user.id
    assert changes[0].details == {"decide_own_asks": {"from": False, "to": True}}
    preview = preview_access(
        db_session,
        account_id=member.account_id,
        subject_kind="member",
        subject_id=str(member.id),
        tool_id="builtin/get_issue",
        arguments={"issue": "EX-1"},
    )
    assert preview.outcome == "approval_required"
    route = preview.approval_route
    assert route and route["workflow_id"] == str(
        member_route_id(member.account_id, member.id)
    )
    assert route["timeout_seconds"] == 912
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    result = client.post(
        "/api/v1/console/rules/verify",
        json={
            "action": "allow",
            "member_id": str(member.id),
            "sample_id": "builtin/get_issue",
            "samples": [{"issue": "EX-1"}],
        },
    )
    assert result.status_code == 200, result.text
    checked = result.json()["results"][0]["workflow"]
    assert checked["id"] == route["workflow_id"]
    assert checked["timeout"] == 912
    assert member.full_name in checked["reviewers"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["tool_set", "sensitive_data_rule", "model_io_rule"])
async def test_post_policy_gates(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    """The actual gate routes both MCP and non-MCP model holds before notifying."""
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    from preloop.services.approval_helper import require_approval
    from preloop.services.approval_service import ApprovalService
    from preloop.services.dynamic_mcp_server import UserContext

    original = workflow(db_session, test_user, users=[test_user.id])
    original.timeout_seconds = 801
    enable(client, member)
    session = SyncApprovalSession(db_session)
    monkeypatch.setattr(session, "close", AsyncMock(), raising=False)
    monkeypatch.setattr(
        "preloop.models.db.session.get_async_db_session", lambda: nullcontext(session)
    )
    caller = UserContext(str(member.id), str(member.account_id), "member")
    context = {"source": source, "decision": "require_approval"}
    if source == "model_io_rule":
        context["requester_user_id"] = str(member.id)
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        lambda: None if source == "model_io_rule" else caller,
    )
    create = AsyncMock(
        return_value=models.ApprovalRequest(id=uuid4(), status="pending")
    )
    monkeypatch.setattr(ApprovalService, "create_and_notify", create)
    _, message = await require_approval(
        tool_name="model.request" if source == "model_io_rule" else "lookup",
        tool_source="builtin",
        account_id=str(member.account_id),
        arguments={},
        workflow_id=str(original.id),
        rule_context=context,
        file_only=True,
    )
    assert create.await_count == 1, message
    request = create.await_args.kwargs
    assert request["approval_workflow"].approver_user_ids == [member.id]
    assert request["timeout_seconds"] == 801
    assert request["rule_context"]["source"] == source


@pytest.mark.asyncio
async def test_native_retry_stays_with_caller(
    db_session: Session,
    member: models.User,
    test_user: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An identical native prompt cannot consume another member's decision."""
    from unittest.mock import AsyncMock, MagicMock

    from preloop.services import permission_prompt as prompt
    from preloop.services.approval_service import ApprovalService
    from tests.services.test_permission_prompt import (
        _approval_row,
        _mock_session_ctx,
        _scalars_result,
    )

    route = workflow(db_session, test_user, users=[test_user.id])
    route.timeout_seconds = 720
    enable(client, member)
    previous = _approval_row(
        status="approved",
        fingerprint=prompt.permission_prompt_fingerprint("Bash", {"command": "ls"}),
        resolved_seconds_ago=1,
    )
    previous.rule_context = {"member_decision": {"workflow_id": str(route.id)}}
    previous.approval_workflow_id = member_route_id(member.account_id, test_user.id)
    db = AsyncMock()
    db.run_sync = SyncApprovalSession(db_session).run_sync
    db.execute.return_value = _scalars_result([previous])
    monkeypatch.setattr(prompt, "get_async_db_session", _mock_session_ctx(db))
    monkeypatch.setattr(prompt, "resolve_workflow", AsyncMock(return_value=route))
    monkeypatch.setattr(
        prompt, "resolve_tool_config", AsyncMock(return_value=MagicMock())
    )
    monkeypatch.setattr(
        prompt, "apply_native_access_rules", AsyncMock(return_value=None)
    )
    create = AsyncMock(return_value=_approval_row(status="declined", fingerprint=""))
    monkeypatch.setattr(ApprovalService, "create_and_notify", create)
    result = await prompt.evaluate_permission_prompt(
        base_url="https://example.com",
        account_id=str(member.account_id),
        user_id=member.id,
        managed_agent_id=None,
        runtime_session_id=None,
        managed_agent_name=None,
        source=None,
        tool_name="Bash",
        tool_input={"command": "ls"},
    )
    assert result["behavior"] == "deny"
    assert prompt.CONSUMED_KEY not in previous.tool_args
    selected = create.await_args.kwargs["approval_workflow"]
    assert selected.approver_user_ids == [member.id]
    assert selected.timeout_seconds == 720


def test_manager_cannot_import_or_propose_setting(
    client: TestClient, db_session: Session, member: models.User
) -> None:
    """A rule manager has no write path through policy files or rule proposals."""
    import json

    from preloop.api.auth import get_current_active_user

    member._auth_session_digest = "console"
    for permission in ("view_policies", "manage_policies"):
        grant_permission(db_session, member, permission)
    db_session.commit()
    client.app.dependency_overrides[get_current_active_user] = lambda: member
    change = {"member_id": str(member.id), "decide_own_asks": True}
    proposal = client.post(
        "/api/v1/policies/proposals",
        json={
            "member_rule": {**change, "action": "allow", "ids": ["builtin/get_issue"]}
        },
    )
    assert proposal.status_code == 422, proposal.text
    assert "decide_own_asks" in proposal.text
    policy = {
        "metadata": {"name": "Example"},
        "subject_governance": {"members": {str(member.id): {"decide_own_asks": True}}},
    }
    upload = client.post(
        "/api/v1/policies/upload", files={"file": ("policy.json", json.dumps(policy))}
    )
    assert upload.status_code == 400, upload.text
    assert "decide_own_asks" in upload.text
    assert client.get(url(member)).json()["enabled"] is False
