"""Approval actions agree across Inbox, case and the locked vote writer."""

from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from preloop.api.endpoints import approval_requests
from preloop.api.endpoints.console_inbox import inbox_access
from preloop.models import models
from preloop.models.crud import crud_chat, owner_consent
from preloop.models.crud.console_inbox import read_counts
from sqlalchemy.orm import Session
from tests.api.console_inbox_support import (
    COUNT,
    INBOX,
    ids,
    page,
    request,
    utcnow,
    workflow,
)
from tests.endpoints.test_work_cases import _member


def _case(client: TestClient, row: models.ApprovalRequest) -> dict:
    response = client.get(f"/api/v1/cases/approval/{row.id}")
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("team", [False, True])
def test_triggered_escalation(
    db_session: Session, test_user: models.User, client: TestClient, team: bool
) -> None:
    """A later escalation adds people and teams to the original recipients."""
    flow = workflow(db_session, test_user, users=[uuid4()])
    if team:
        group = models.Team(account_id=test_user.account_id, name="Review")
        db_session.add(group)
        db_session.flush()
        db_session.add(models.TeamMembership(team_id=group.id, user_id=test_user.id))
        flow.escalation_team_ids = [group.id]
    else:
        flow.escalation_user_ids = [test_user.id]
    row = request(db_session, test_user, flow)
    assert not ids(page(db_session, test_user))
    assert not _case(client, row)["can_decide"]
    row.escalation_triggered_at = utcnow()
    db_session.flush()
    assert crud_chat.eligible_approver(db_session, test_user, row.id)
    assert ids(page(db_session, test_user)) == [str(row.id)]
    assert client.get(COUNT).json()["waiting"] == 1
    assert _case(client, row)["can_decide"]


def test_desktop_refusal_and_bound_approver(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """Only another decider can allow control of the bound desktop."""
    other = _member(db_session, test_user.account_id)
    endpoint = models.DesktopEndpoint(
        account_id=test_user.account_id, endpoint_id="sample", hostname="example.com"
    )
    db_session.add(endpoint)
    db_session.flush()
    view = models.DesktopView(
        account_id=test_user.account_id,
        user_id=test_user.id,
        endpoint_pk=endpoint.id,
        state="live",
        mode="view_only",
        expires_at=utcnow() + timedelta(minutes=10),
    )
    db_session.add(view)
    db_session.flush()
    row = request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        tool_name="desktop_control",
        rule_context={
            "desktop_control": {
                "view_id": str(view.id),
                "requester_id": str(test_user.id),
            }
        },
    )
    assert not crud_chat.eligible_approver(db_session, test_user, row.id)
    own = page(db_session, test_user)[0]
    assert own["eligible"] and not own["evidence"]["can_approve"]
    case = _case(client, row)
    assert case["can_decide"] and not case["can_approve"]
    assert page(db_session, other)[0]["evidence"]["can_approve"]
    row.rule_context = {}
    db_session.flush()
    assert not page(db_session, other)[0]["evidence"]["can_approve"]


def test_private_owner_only(
    db_session: Session,
    test_user: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bound consent alone never grants global access to requests."""
    from preloop.api.endpoints import console_inbox
    from preloop.models.crud.console_inbox import InboxAccess

    other = _member(db_session, test_user.account_id)
    _, row, _ = owner_consent.get_or_create(
        db_session,
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        action="agent_session_start",
        subject_id=uuid4().hex,
        request_key=uuid4().hex,
        details={},
    )
    request(db_session, test_user, workflow(db_session, test_user))

    def deny_global(*args: object, **kwargs: object) -> None:
        raise HTTPException(403)

    monkeypatch.setattr(
        approval_requests, "check_global_approval_permission", deny_global
    )
    monkeypatch.setattr(
        console_inbox,
        "inbox_access",
        lambda *_: InboxAccess(view_owner_consent=True, decide_owner_consent=True),
    )
    assert _case(client, row)["can_decide"]
    items = client.get(INBOX).json()["items"]
    assert ids(items) == [str(row.id)] and items[0]["eligible"]
    assert client.get(COUNT).json()["waiting"] == 1
    assert str(row.id) not in ids(page(db_session, other))


def test_distinct_human_session(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """A routed person may decide a separate key's request after sign-in."""
    flow = workflow(db_session, test_user)
    key = models.ApiKey(
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="sample",
        key_hash=uuid4().hex,
    )
    db_session.add(key)
    db_session.flush()
    user_digest = "a" * 64
    test_user.__dict__["_auth_session_digest"] = user_digest
    try:
        separate = request(db_session, test_user, flow, api_key_id=key.id)
        same = request(
            db_session, test_user, flow, requester_session_digest=user_digest
        )
        assert _case(client, separate)["can_decide"]
        assert not _case(client, same)["can_decide"]
        items = page(db_session, test_user)
        assert ids(items) == [str(separate.id), str(same.id)]
        assert items[0]["eligible"] and not items[1]["eligible"]
        counts = client.get(COUNT).json()
        assert (counts["waiting"], counts["mine"]) == (1, 1)
    finally:
        test_user.__dict__.pop("_auth_session_digest", None)


def test_decision_keys_and_receipts(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """A read-only key cannot vote. A different decision key can."""
    flow = workflow(db_session, test_user)
    keys = [
        models.ApiKey(
            account_id=test_user.account_id,
            user_id=test_user.id,
            name=f"example-{index}",
            key_hash=uuid4().hex,
            scopes=scopes,
        )
        for index, scopes in enumerate([[], ["decide_approvals"], ["decide_approvals"]])
    ]
    db_session.add_all(keys)
    db_session.flush()
    row = request(db_session, test_user, flow, api_key_id=keys[1].id)
    try:
        for index, key in enumerate(keys):
            test_user.__dict__["_auth_api_key"] = key
            assert _case(client, row)["can_decide"] is (index == 2)
            # Console endpoints require a sign-in, even with a decision key.
            assert client.get(INBOX).status_code == 403
            assert client.get(COUNT).status_code == 403
            access = inbox_access(db_session, test_user)
            assert page(db_session, test_user, access=access)[0]["eligible"] is (
                index == 2
            )
            assert read_counts(db_session, test_user, access)["waiting"] == int(
                index == 2
            )
    finally:
        test_user.__dict__.pop("_auth_api_key", None)

    when = utcnow().isoformat()
    row.responses = [
        {"decision": "approved", "timestamp": when, "user_id": str(test_user.id)}
    ]
    db_session.flush()
    item = page(db_session, test_user, state="decided")[0]
    assert item["evidence"]["my_vote"] is True
    assert item["evidence"]["votes"][0]["at"] == when
    assert _case(client, row)["my_decision"] == "approved"


def test_claude_code_prompt_names_its_agent_and_an_automatic_answer(
    db_session: Session, test_user: models.User
) -> None:
    """Only Claude Code's own prompt names the agent whose setting decides it."""
    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        display_name="Laptop",
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=uuid4().hex,
        lifecycle_updated_at=utcnow(),
        last_seen_at=utcnow(),
    )
    db_session.add(agent)
    db_session.flush()
    flow = workflow(db_session, test_user)
    prompt = request(
        db_session,
        test_user,
        flow,
        managed_agent_id=agent.id,
        rule_context={"asked_locally_on_expiry": True},
    )
    ordinary = request(db_session, test_user, flow, managed_agent_id=agent.id)
    automatic = request(
        db_session,
        test_user,
        flow,
        managed_agent_id=agent.id,
        rule_context={"asked_locally_on_expiry": True},
        status="approved",
        resolved_at=utcnow(),
        auto_approved_reason=models.AutoApprovedReason.CLAUDE_CODE_PROMPTS_AUTO,
    )
    waiting = {
        item["evidence"]["request_id"]: item["evidence"]
        for item in page(db_session, test_user)
        if "request_id" in item["evidence"]
    }
    assert waiting[str(prompt.id)]["prompt_agent_id"] == str(agent.id)
    assert waiting[str(prompt.id)]["auto_approved_reason"] is None
    assert waiting[str(ordinary.id)]["prompt_agent_id"] is None
    decided = [
        item["evidence"]
        for item in page(db_session, test_user, state="decided")
        if item["evidence"].get("request_id") == str(automatic.id)
    ]
    assert [row["auto_approved_reason"] for row in decided] == [
        "claude_code_prompts_auto"
    ]
