"""Effective access previews match runtime decisions and have no side effects."""

from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_access_rule,
    crud_tool_configuration,
    crud_user,
    tool_sets,
)
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.services.policy_evaluator import evaluate_policy
from preloop.services.subject_governance import set_subject_governance

ROOT = "/api/v1/effective-access"
SECRET = "synthetic-secret-value"


@pytest.fixture
def admin_client(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """Give the test membership explicit account ownership."""
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return client


def _server(
    db: Session, account_id: UUID, *, mode: str = "shared", auth: str = "none"
) -> models.MCPServer:
    """Seed a payments server with a write tool and a read-only tool."""
    row = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": account_id,
            "name": "Payments",
            "tool_prefix": "pay",
            "url": "https://example.com/mcp",
            "connection_mode": mode,
            "auth_type": auth,
        },
    )
    crud_mcp_tool.replace_inventory(
        db,
        server_id=row.id,
        tools=[
            dict(
                name=name,
                description=name,
                input_schema={"type": "object", "properties": {}},
                annotations={"readOnlyHint": name == "lookup"},
                discovered_at="2026-12-10",
            )
            for name in ("refund", "lookup")
        ],
    )
    db.commit()
    return row


def _refund_rule(db: Session, account_id: UUID, server: models.MCPServer) -> None:
    """Hold GBP refunds of 10000 minor units (100.00) or more."""
    config = crud_tool_configuration.create(
        db,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(account_id),
            tool_name="pay_refund",
            tool_source="mcp",
            mcp_server_id=str(server.id),
            upstream_name="refund",
        ),
    )
    crud_tool_access_rule.create(
        db,
        obj_in={
            "tool_configuration_id": config.id,
            "account_id": account_id,
            "action": "require_approval",
            "condition_type": "cel",
            "condition_expression": (
                'args.currency == "GBP" && args.amount_minor >= 10000'
            ),
            "description": "Large GBP refunds need approval",
        },
    )
    db.commit()


def _agent(db: Session, account_id: UUID, owner: UUID) -> models.ManagedAgent:
    """Seed an active agent owned by the test member."""
    now = datetime.now(timezone.utc)
    agent_id = uuid4()
    agent = models.ManagedAgent(
        id=agent_id,
        account_id=account_id,
        owner_user_id=owner,
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=f"agent-{agent_id}",
        session_reference=f"agent-{agent_id}",
        display_name="Refund agent",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
        tags={},
    )
    db.add(agent)
    db.commit()
    return agent


def _preview(client: TestClient, **body: Any) -> dict[str, Any]:
    """Post a preview and require success."""
    response = client.post(f"{ROOT}/preview", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _counts(db: Session) -> tuple[int, ...]:
    """Rows a real call could write: audit, approvals, usage and connections."""
    return tuple(
        db.scalar(select(func.count()).select_from(model)) or 0
        for model in (
            models.AuditLog,
            models.ApprovalRequest,
            models.OAuthMCPUsage,
            models.UpstreamConnection,
            models.ToolSet,
        )
    )


@pytest.mark.parametrize(
    "amount,expected",
    [(9999, "allowed"), (10000, "approval_required"), (10001, "approval_required")],
)
def test_refund_threshold_matches_runtime(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    amount: int,
    expected: str,
) -> None:
    """The preview and the runtime evaluator agree at the GBP boundary."""
    server = _server(db_session, test_user.account_id)
    _refund_rule(db_session, test_user.account_id, server)
    args = {"amount_minor": amount, "currency": "GBP"}
    before = _counts(db_session)
    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream:
        result = _preview(
            admin_client,
            subject={"kind": "member", "id": str(test_user.id)},
            tool_id=f"{server.id}/refund",
            arguments=args,
        )
        upstream.assert_not_called()
    assert _counts(db_session) == before
    runtime = evaluate_policy(
        db_session,
        tool_name="pay_refund",
        tool_args=args,
        account_id=test_user.account_id,
        user_id=test_user.id,
        server_name=server.name,
        tool_source="mcp",
        mcp_server_id=server.id,
        upstream_name="refund",
        subject_context={"managed_agent_id": None},
        record=False,
    )
    assert result["outcome"] == expected
    assert {"allow": "allowed", "require_approval": "approval_required"}[
        runtime.action
    ] == expected
    assert result["scope"] == "saved"
    if expected == "approval_required":
        assert result["controlling"]["detail"] == "Large GBP refunds need approval"
        assert result["approval_route"] is not None
    assert result["credential"]["upstream"] == {"mode": "none", "auth_type": "none"}
    assert any("upstream service" in item for item in result["unknowns"])


def _samples(client: TestClient, user: models.User, **body: Any) -> dict[str, Any]:
    """Read the example calls for one subject, by tool name."""
    subject = body.pop("subject", {"kind": "member", "id": str(user.id)})
    response = client.post(f"{ROOT}/samples", json={"subject": subject, **body})
    assert response.status_code == 200, response.text
    return {row["tool_name"]: row["preview"] for row in response.json()["samples"]}


@pytest.mark.parametrize(
    "kind,expression,action,outcome,detail",
    [
        (
            "simple",
            "args.amount > 100",
            "require_approval",
            "approval_required",
            "Held when amount > 100, otherwise allowed",
        ),
        (
            "cel",
            "has(args.amount) && args.amount > 100",
            "require_approval",
            "approval_required",
            "Held when amount > 100, otherwise allowed",
        ),
        (
            "cel",
            "args.amount > 100",
            "require_approval",
            "approval_required",
            "Held when amount > 100",
        ),
        (
            "simple",
            "args.amount > 100",
            "deny",
            "indeterminate",
            "Refused when amount > 100, otherwise allowed",
        ),
    ],
)
@pytest.mark.parametrize("invitee", [False, True])
def test_example_calls_show_the_condition_never_allowed(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    kind: str,
    expression: str,
    action: str,
    outcome: str,
    detail: str,
    invitee: bool,
) -> None:
    """An example has no arguments, so a rule on them is stated, not guessed."""
    server = _server(db_session, test_user.account_id)
    _refund_rule(db_session, test_user.account_id, server)
    rule = (
        db_session.query(models.ToolAccessRule)
        .filter_by(
            account_id=test_user.account_id,
            description="Large GBP refunds need approval",
        )
        .one()
    )
    rule.condition_type, rule.condition_expression = kind, expression
    rule.action = action
    db_session.commit()
    body: dict[str, Any] = (
        {"subject": {"kind": "invitee", "id": "invitee"}, "invitee": {}}
        if invitee
        else {}
    )
    before = _counts(db_session)
    shown = _samples(admin_client, test_user, **body)
    assert _counts(db_session) == before
    assert shown["refund"]["outcome"] == outcome
    assert shown["refund"]["controlling"]["detail"] == detail
    assert shown["lookup"]["outcome"] == "allowed"
    if action == "deny":
        return
    # Enforcement holds the call the sentence describes.
    held = evaluate_policy(
        db_session,
        tool_name="pay_refund",
        tool_args={"amount": 300},
        account_id=test_user.account_id,
        user_id=test_user.id,
        server_name=server.name,
        tool_source="mcp",
        mcp_server_id=server.id,
        upstream_name="refund",
        record=False,
    )
    assert held.action == "require_approval"


def test_stricter_agent_override_holds_small_refund(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An agent-scoped rule replaces the account rule, as at runtime."""
    server = _server(db_session, test_user.account_id)
    _refund_rule(db_session, test_user.account_id, server)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    account = crud_account.get(db_session, id=test_user.account_id)
    account.meta_data = set_subject_governance(
        account.meta_data,
        subject_type="managed_agents",
        subject_id=str(agent.id),
        config={
            "tool_rules": {
                "pay_refund": [
                    {"action": "require_approval", "description": "Agent writes held"}
                ]
            }
        },
    )
    db_session.commit()
    args = {"amount_minor": 9999, "currency": "GBP"}
    member = _preview(
        admin_client,
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id=f"{server.id}/refund",
        arguments=args,
    )
    held = _preview(
        admin_client,
        subject={"kind": "agent", "id": str(agent.id)},
        tool_id=f"{server.id}/refund",
        arguments=args,
    )
    runtime = evaluate_policy(
        db_session,
        tool_name="pay_refund",
        tool_args=args,
        account_id=test_user.account_id,
        user_id=test_user.id,
        tool_source="mcp",
        mcp_server_id=server.id,
        upstream_name="refund",
        subject_context={"managed_agent_id": str(agent.id)},
        record=False,
    )
    assert member["outcome"] == "allowed"
    assert (
        held["outcome"]
        == "approval_required"
        == {"require_approval": "approval_required"}.get(runtime.action)
    )
    assert held["controlling"]["detail"] == "Agent writes held"


def test_missing_context_is_never_green(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A rule that cannot read its arguments makes the preview indeterminate."""
    server = _server(db_session, test_user.account_id)
    _refund_rule(db_session, test_user.account_id, server)
    result = _preview(
        admin_client,
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id=f"{server.id}/refund",
        arguments={},
    )
    assert result["outcome"] in {"indeterminate", "blocked"}
    assert result["outcome"] != "allowed"
    assert result["unknowns"]


def test_no_matching_credential_blocks(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A per-member server without the member's connection cannot be called."""
    server = _server(db_session, test_user.account_id, mode="per_member", auth="bearer")
    result = _preview(
        admin_client,
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id=f"{server.id}/lookup",
        arguments={},
    )
    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "credential"
    assert result["credential"]["upstream"] == {
        "mode": "none",
        "auth_type": "bearer",
        "missing": "own_sign_in",
    }


def test_revoked_membership_blocks(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An inactive member is blocked even when every rule would allow."""
    server = _server(db_session, test_user.account_id)
    other = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "jane.doe@example.com",
            "username": "janedoe",
            "full_name": "Jane Doe",
            "is_active": False,
            "email_verified": True,
            "hashed_password": "unused",
            "user_source": "local",
        },
    )
    db_session.commit()
    result = _preview(
        admin_client,
        subject={"kind": "member", "id": str(other.id)},
        tool_id=f"{server.id}/lookup",
        arguments={},
    )
    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "membership"


def test_redaction_and_disabled_server(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Arguments never come back, and a disabled server is blocked."""
    server = _server(db_session, test_user.account_id)
    body = dict(
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id=f"{server.id}/lookup",
        arguments={"note": SECRET},
    )
    assert SECRET not in admin_client.post(f"{ROOT}/preview", json=body).text
    server.status = "disabled"
    db_session.commit()
    result = _preview(admin_client, **body)
    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "tool"
    assert SECRET not in str(result)


def test_cross_account_references_are_rejected(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Foreign members, servers and sets are not found."""
    local = _server(db_session, test_user.account_id)
    foreign = _server(db_session, test_viewer_user.account_id)
    foreign_set = tool_sets.save(
        db_session,
        test_viewer_user.account_id,
        test_viewer_user.id,
        None,
        name="Foreign",
        slug="foreign",
        description="",
        enabled=True,
        include_builtins=True,
        members=set(),
    )
    me = {"kind": "member", "id": str(test_user.id)}
    for body in (
        dict(
            subject={"kind": "member", "id": str(test_viewer_user.id)},
            tool_id=f"{local.id}/lookup",
        ),
        dict(subject=me, tool_id=f"{foreign.id}/lookup"),
        dict(
            subject=me,
            tool_id=f"{local.id}/lookup",
            tool_set_id=str(foreign_set.id),
            assign=True,
        ),
        dict(
            subject=me,
            tool_id=f"{local.id}/lookup",
            tool_set_id=str(uuid4()),
            proposed={
                "name": "Draft",
                "slug": "draft",
                "members": [{"mcp_server_id": str(foreign.id)}],
            },
        ),
    ):
        assert admin_client.post(f"{ROOT}/preview", json=body).status_code == 404


def test_proposal_is_validated_and_never_saved(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A proposed read-only set blocks writes in the preview only."""
    server = _server(db_session, test_user.account_id)
    saved = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Payments",
        slug="payments",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, None)},
    )
    tool_sets.bind_principal(
        db_session, test_user.account_id, "users", test_user.id, saved.id
    )
    me = {"kind": "member", "id": str(test_user.id)}
    proposal = {
        "name": "Payments",
        "slug": "payments",
        "include_builtins": False,
        "read_only": True,
        "members": [{"mcp_server_id": str(server.id)}],
    }
    before = _counts(db_session)
    draft = _preview(
        admin_client,
        subject=me,
        tool_id=f"{server.id}/refund",
        arguments={},
        tool_set_id=str(saved.id),
        proposed=proposal,
    )
    read = _preview(
        admin_client,
        subject=me,
        tool_id=f"{server.id}/lookup",
        arguments={},
        tool_set_id=str(saved.id),
        proposed=proposal,
    )
    current = _preview(
        admin_client, subject=me, tool_id=f"{server.id}/refund", arguments={}
    )
    unrelated = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Unassigned",
        slug="unassigned",
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )
    before = _counts(db_session)
    elsewhere = _preview(
        admin_client,
        subject=me,
        tool_id=f"{server.id}/refund",
        arguments={},
        tool_set_id=str(unrelated.id),
        proposed={**proposal, "slug": "unassigned"},
    )
    assigned = _preview(
        admin_client,
        subject=me,
        tool_id=f"{server.id}/refund",
        arguments={},
        tool_set_id=str(unrelated.id),
        assign=True,
    )
    assert _counts(db_session) == before
    assert draft["scope"] == "proposed" and draft["outcome"] == "blocked"
    assert "Read-only" in draft["controlling"]["detail"]
    assert read["outcome"] == "allowed"
    assert elsewhere["scope"] == "saved" and elsewhere["outcome"] == "allowed"
    assert any("not assigned" in item for item in elsewhere["unknowns"])
    assert assigned["scope"] == "proposed" and assigned["outcome"] == "blocked"
    assert [a["label"] for a in assigned["assignments"]] == ["Proposed assignment"]
    assert current["scope"] == "saved" and current["outcome"] == "allowed"
    db_session.refresh(saved)
    assert saved.read_only is False
    runtime = tool_sets.resolve(
        db_session, test_user.account_id, None, None, user_id=test_user.id
    )
    assert runtime is not None and runtime.allows(server.id, "refund")


def test_set_rule_and_inherited_client_assignment(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A client without a direct binding shows and enforces its member's set."""
    server = _server(db_session, test_user.account_id)
    saved = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Held refunds",
        slug="held-refunds",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, None)},
        rules={(server.id, "refund"): "require_approval"},
    )
    tool_sets.bind_principal(
        db_session, test_user.account_id, "users", test_user.id, saved.id
    )
    crud_oauth_mcp_access_token.create(
        db_session,
        token=str(uuid4()),
        client_id="desk",
        user_id=test_user.id,
        account_id=test_user.account_id,
        scopes=[],
    )
    db_session.commit()
    result = _preview(
        admin_client,
        subject={"kind": "client", "id": f"{test_user.id}:desk"},
        tool_id=f"{server.id}/refund",
        arguments={"amount_minor": 1, "currency": "GBP"},
    )
    assert result["outcome"] == "approval_required"
    assert result["assignments"] == [
        {
            "source": "member",
            "label": test_user.full_name,
            "tool_set_id": str(saved.id),
            "tool_set_name": "Held refunds",
            "inherited": True,
            "proposed": False,
        }
    ]
    runtime = tool_sets.resolve(
        db_session,
        test_user.account_id,
        tool_sets.client_binding(
            db_session, test_user.account_id, test_user.id, "desk"
        ),
        None,
        user_id=test_user.id,
    )
    assert runtime is not None
    assert runtime.decision(server.id, "refund")[0] == "require_approval"
    listed = admin_client.get("/api/v1/connected-mcp-clients").json()
    assert listed[0]["inherited_tool_sets"] == [
        {"source": "member", "label": test_user.full_name, "name": "Held refunds"}
    ]


def test_choices_and_permissions(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Choices stay in the account, and only administrators can preview."""
    local = _server(db_session, test_user.account_id)
    _server(db_session, test_viewer_user.account_id)
    choices = admin_client.get(f"{ROOT}/choices").json()
    assert {t["id"] for t in choices["tools"] if t["kind"] == "mcp"} == {
        f"{local.id}/refund",
        f"{local.id}/lookup",
    }
    assert {s["id"] for s in choices["subjects"]} >= {str(test_user.id)}
    assert str(test_viewer_user.id) not in {s["id"] for s in choices["subjects"]}
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(db_session, db_obj=account, obj_in={"primary_user_id": None})
    with patch(
        "preloop.models.crud.tool_sets.crud_role.get_effective_permissions",
        return_value=set(),
    ):
        assert admin_client.get(f"{ROOT}/choices").status_code == 403
        assert (
            admin_client.post(
                f"{ROOT}/preview",
                json={
                    "subject": {"kind": "member", "id": str(test_user.id)},
                    "tool_id": f"{local.id}/lookup",
                },
            ).status_code
            == 403
        )


def test_agent_inherits_owner_assignments(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The owner's member set also limits the agent, as at runtime."""
    server = _server(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    lookup_only = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Lookup only",
        slug="lookup-only",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, "lookup")},
    )
    tool_sets.bind_principal(
        db_session, test_user.account_id, "users", test_user.id, lookup_only.id
    )
    result = _preview(
        admin_client,
        subject={"kind": "agent", "id": str(agent.id)},
        tool_id=f"{server.id}/refund",
        arguments={"amount_minor": 1, "currency": "GBP"},
    )
    runtime = tool_sets.resolve(
        db_session,
        test_user.account_id,
        None,
        None,
        user_id=test_user.id,
        agent_id=agent.id,
    )
    assert runtime is not None and not runtime.allows(server.id, "refund")
    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "tool_set"
    assert result["assignments"][0]["inherited"] is True


def test_revoked_bound_client_is_blocked(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A bound client stays listed after revocation but cannot call tools."""
    server = _server(db_session, test_user.account_id)
    saved = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Desk",
        slug="desk",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, None)},
    )
    crud_oauth_mcp_access_token.create(
        db_session,
        token=str(uuid4()),
        client_id="desk",
        user_id=test_user.id,
        account_id=test_user.account_id,
        scopes=[],
    )
    db_session.commit()
    tool_sets.bind_client(
        db_session, test_user.account_id, test_user.id, "desk", saved.id
    )
    subject = {"kind": "client", "id": f"{test_user.id}:desk"}
    body = dict(subject=subject, tool_id=f"{server.id}/lookup", arguments={})
    assert _preview(admin_client, **body)["outcome"] == "allowed"
    assert (
        admin_client.delete(
            f"/api/v1/connected-mcp-clients/{test_user.id}/desk"
        ).status_code
        == 204
    )
    result = _preview(admin_client, **body)
    assert result["outcome"] == "blocked"
    assert result["controlling"]["key"] == "membership"


def _sensitive(db: Session, account_id: UUID, block: dict[str, Any]) -> None:
    """Store a sensitive-data block for the account."""
    from preloop.services.sensitive_data.policy_store import (
        parse_sensitive_data_config,
        replace_sensitive_data_config,
    )

    replace_sensitive_data_config(
        db, account_id, parse_sensitive_data_config(block, strict=True)
    )
    db.commit()


def test_builtin_sensitive_rule_uses_runtime_server_name(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Built-in calls run under preloop-mcp, so rules scoped to it apply."""
    _sensitive(
        db_session,
        test_user.account_id,
        {
            "rules": [
                {
                    "id": "hold-builtins",
                    "on": ["tool.args"],
                    "condition": "true",
                    "scope": {"servers": ["preloop-mcp"]},
                    "action": "require_approval",
                }
            ]
        },
    )
    result = _preview(
        admin_client,
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id="builtin/get_issue",
        arguments={"issue": "EX-1"},
    )
    assert result["outcome"] == "approval_required"
    assert result["controlling"]["key"] == "sensitive_data"


def test_classifier_rule_is_indeterminate(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The preview runs no classifier, so its rule cannot be decided."""
    _sensitive(
        db_session,
        test_user.account_id,
        {
            "detectors": {
                "classifiers": [
                    {
                        "name": "program_secrets",
                        "model": "local-classifier",
                        "policy": "Flag internal programs.",
                        "categories": [
                            {"name": "program_name", "description": "A program"}
                        ],
                    }
                ]
            },
            "rules": [
                {
                    "id": "hold-program-secrets",
                    "on": ["tool.args"],
                    "classifiers": ["program_secrets"],
                    "action": "require_approval",
                }
            ],
        },
    )
    result = _preview(
        admin_client,
        subject={"kind": "member", "id": str(test_user.id)},
        tool_id="builtin/get_issue",
        arguments={"issue": "EX-1"},
    )
    assert result["outcome"] == "indeterminate"
    assert any("Classifier" in item for item in result["unknowns"])


def test_selected_schema_is_private_scoped_and_current(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Only the chosen inventory entry contributes safe, current input metadata."""
    local = _server(db_session, test_user.account_id)
    foreign = _server(db_session, test_viewer_user.account_id)
    tool_id = f"{local.id}/refund"
    path = f"{ROOT}/schema"
    schema = {
        "type": "object",
        "properties": {
            "amount": {"type": "integer", "description": "In minor units"},
            "currency": {"type": "string", "default": SECRET},
            "reference": {"type": ["string", "null"], "examples": [SECRET]},
            "password": {"type": "string", "format": "password"},
            "issue_key": {"type": "string"},
            "session_cookie": {"type": "string"},
            "pin": {"type": "string", "writeOnly": True},
        },
        "required": ["amount", "currency"],
    }
    tool = crud_mcp_tool.get_by_server_and_name(
        db_session, server_id=local.id, name="refund"
    )
    assert tool
    crud_mcp_tool.update(db_session, db_obj=tool, obj_in={"input_schema": schema})
    before = _counts(db_session)
    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream:
        choices = admin_client.get(f"{ROOT}/choices")
        assert "properties" not in choices.text
        assert SECRET not in choices.text
        for other in (f"{foreign.id}/refund", f"{local.id}/absent", "builtin/absent"):
            assert admin_client.get(path, params={"tool_id": other}).status_code == 404

        response = admin_client.get(path, params={"tool_id": tool_id})
        assert response.status_code == 200
        assert SECRET not in response.text
        assert "password" not in response.text
        fields = {f["name"]: f for f in response.json()["fields"]}
        assert set(fields) == {"amount", "currency", "reference", "issue_key"}
        assert not response.json()["additional"]
        assert fields["amount"]["minor_units"] and fields["amount"]["required"]
        assert fields["reference"]["types"] == ["string", "null"]
        assert not fields["reference"]["required"]
        body = {
            "subject": {"kind": "member", "id": str(test_user.id)},
            "tool_id": tool_id,
            "schema_revision": response.json()["revision"],
            "arguments": {"amount": 24000, "currency": "GBP", "reference": "0012"},
        }
        assert _preview(admin_client, **body)["outcome"] == "allowed"
        for invalid in (
            {"amount": 1},
            {"amount": 1.5, "currency": "GBP"},
            {"amount": "12", "currency": "GBP"},
            {"amount": True, "currency": "GBP"},
            {"amount": 1, "currency": "GBP", "pin": "sample"},
            {"amount": 1, "currency": "123"},
        ):
            rejected = admin_client.post(
                f"{ROOT}/preview", json={**body, "arguments": invalid}
            )
            assert rejected.status_code == 422
        sensitive = {**schema, "required": ["password"]}
        crud_mcp_tool.update(
            db_session, db_obj=tool, obj_in={"input_schema": sensitive}
        )
        fields_response = admin_client.get(path, params={"tool_id": tool_id})
        assert fields_response.json()["requires_secret"]
        assert "password" not in fields_response.text
        crud_mcp_tool.update(db_session, db_obj=tool, obj_in={"input_schema": {}})
        assert admin_client.post(f"{ROOT}/preview", json=body).status_code == 409
        assert (
            admin_client.get(path, params={"tool_id": tool_id}).json()["fields"] is None
        )
        crud_mcp_tool.update(db_session, db_obj=tool, obj_in={"input_schema": None})
        missing = admin_client.get(path, params={"tool_id": tool_id})
        assert missing.status_code == 200 and missing.json()["fields"] is None
        crud_mcp_tool.update(
            db_session,
            db_obj=tool,
            obj_in={"input_schema": {"type": "object", "additionalProperties": False}},
        )
        empty = admin_client.get(path, params={"tool_id": tool_id}).json()
        assert empty["fields"] == [] and not empty["additional"]
        builtin = admin_client.get(path, params={"tool_id": "builtin/create_issue"})
        assert {f["name"] for f in builtin.json()["fields"] if f["required"]} == {
            "project",
            "title",
            "description",
        }
        upstream.assert_not_called()
    assert _counts(db_session) == before
    with patch("preloop.models.crud.tool_sets.can_manage", return_value=False):
        assert admin_client.get(path, params={"tool_id": tool_id}).status_code == 403


def test_agent_governance_names_the_tools_its_set_leaves(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The agent page can show the real tool set, by the name a call uses."""
    server = _server(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    url = f"/api/v1/agents/{agent.id}/governance"
    free = admin_client.get(url).json()
    assert free["tool_limit"] is None
    assert free["tool_limit_unknown"] is False

    scope = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Lookup only",
        slug="lookup-only",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, "lookup")},
    )
    tool_sets.bind_principal(
        db_session, test_user.account_id, "agents", agent.id, scope.id
    )
    db_session.commit()

    limited = admin_client.get(url).json()["tool_limit"]
    assert limited["sets"] == ["Lookup only"]
    assert [row for row in limited["tools"] if row["server_id"]] == [
        {"server_id": str(server.id), "name": "pay_lookup", "decision": "allow"}
    ]
    assert [row["name"] for row in limited["tools"] if not row["server_id"]] == [
        "get_approval_status"
    ]

    # A reader who may not see tools learns that a limit exists, not its content.
    with patch(
        "preloop.api.auth.permissions.has_permission",
        side_effect=lambda _user, name, _db: name != "view_tools",
    ):
        hidden = admin_client.get(url).json()
    assert hidden["tool_limit"] is None
    assert hidden["tool_limit_unknown"] is True


def test_agent_governance_says_an_inherited_limit_is_hidden(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The owner's set limits the agent, also for a reader who sees no tools."""
    server = _server(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    url = f"/api/v1/agents/{agent.id}/governance"

    def hidden() -> dict[str, Any]:
        with patch(
            "preloop.api.auth.permissions.has_permission",
            side_effect=lambda user, name, db: name != "view_tools",
        ):
            return admin_client.get(url).json()

    assert hidden()["tool_limit_unknown"] is False
    scope = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Lookup only",
        slug="lookup-only",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, "lookup")},
    )
    tool_sets.bind_principal(
        db_session, test_user.account_id, "users", test_user.id, scope.id
    )
    db_session.commit()
    assert admin_client.get(url).json()["tool_limit"]["sets"] == ["Lookup only"]
    assert hidden()["tool_limit"] is None
    assert hidden()["tool_limit_unknown"] is True


def test_saved_member_preview_checks_emergency_stop(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A saved caller is subject to the same emergency stop as a draft key."""
    server = _server(db_session, test_user.account_id)
    with patch("preloop.services.kill_switch.tools_halted", return_value=True):
        result = _preview(
            admin_client,
            subject={"kind": "member", "id": str(test_user.id)},
            tool_id=f"{server.id}/lookup",
            arguments={},
        )
    assert result["outcome"] == "blocked"
    assert "Emergency stop" in str(result["stages"])
