"""Member labels across invite, OAuth and approval boundaries."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from preloop.models import models
from preloop.models.crud import crud_account, crud_user
from preloop.services import slack_approvals
from preloop.services.approval_attribution import notification_caller
from preloop.services.mcp_http import PreloopBearerAuthBackend
from sqlalchemy.orm import Session


def test_existing_grant_uses_current_member(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing account joins another team, then changes its profile."""
    from preloop.api.auth import identity
    from preloop.models.crud.oauth_mcp_client import crud_oauth_mcp_client
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
    from preloop.services import authentication_policy

    account = crud_account.create(db_session, obj_in={"organization_name": "Team"})
    joined = crud_user.create(
        db_session,
        obj_in={
            "account_id": account.id,
            "person_id": test_user.person_id,
            "username": "member-" + uuid4().hex,
            "email": test_user.email,
            "full_name": None,
            "is_active": True,
        },
    )
    grant = SimpleNamespace(
        id=uuid4(),
        user_id=joined.id,
        client_id="client",
        is_revoked=False,
        expires_at=None,
    )
    monkeypatch.setattr(
        crud_oauth_mcp_access_token, "get_by_token", Mock(return_value=grant)
    )
    monkeypatch.setattr(
        crud_oauth_mcp_client,
        "get_by_client_id",
        Mock(return_value=SimpleNamespace(client_name="Example client")),
    )
    monkeypatch.setattr(
        identity, "require_session_membership", Mock(return_value=joined)
    )
    monkeypatch.setattr(authentication_policy, "authorize_session_record", Mock())

    def label() -> str:
        """Authenticate the same grant for another request."""
        result = PreloopBearerAuthBackend()._check_oauth_token(db_session, "opaque")
        assert result
        name = getattr(result[1].access_token, "oauth_caller_name", None)
        assert isinstance(name, str)
        return name

    assert label() == "Example client, signed in as Test User"
    joined.full_name = "  Local   Name  "
    db_session.flush()
    assert label() == "Example client, signed in as Local Name"
    joined.full_name = None
    db_session.flush()
    test_user.person.full_name = None
    db_session.flush()
    assert label() == "Example client, signed in as testuser"


def test_sso_and_duplicate_names(db_session: Session, test_user: models.User) -> None:
    """Resolve account-wide collisions even when only one member was fetched."""
    from preloop.models.crud.member_display import member_name

    from preloop.models.crud import approval_readiness, tool_sets
    from preloop.models.crud.identity_directory import identity_directory

    sso = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "sso-" + uuid4().hex,
            "email": "second@example.com",
            "is_active": True,
            "user_source": "sso",
            "email_verified": True,
        },
    )
    assert member_name(sso) == "second@example.com"
    sso.full_name = "Test User"
    db_session.flush()
    assert member_name(test_user) == "Test User (test@example.com)"
    expected = "Test User (second@example.com)"
    assert member_name(sso) == expected
    profiles, _ = identity_directory.projections_for_memberships(
        db_session, membership_ids=[sso.id]
    )
    assert profiles[sso.id].display_name == expected
    members = approval_readiness.members(db_session, account_id=test_user.account_id)
    assert {u.id: member_name(u) for u in members}[sso.id] == expected
    choices = tool_sets.assignment_choices(db_session, test_user.account_id)
    assert {item["id"]: item["name"] for item in choices}[str(sso.id)] == expected


@pytest.mark.parametrize(
    "suffix", ["second@example.com", "Test User (second@example.com)"]
)
def test_shared_destination_omits_email(suffix: str) -> None:
    """Shared messages never acquire the email used in a private label."""
    label = f"Example client, signed in as {suffix}"
    request = models.ApprovalRequest(
        managed_agent_name=label,
        tool_name="read",
        tool_args={},
        status="pending",
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    requester = slack_approvals.slack_requester(Mock(spec=Session), request, None)
    assert "@" not in (notification_caller(label, requester) or "")
    message, _ = slack_approvals.approval_message(
        request, uuid4(), [], requester=requester
    )
    modal = slack_approvals.review_modal(request, "review", None, requester)
    assert "Example client" in message["text"]
    assert "second@example.com" not in str((message, modal))
    direct, _ = slack_approvals.approval_message(request, uuid4(), [], requester=suffix)
    assert "second@example.com" in str(direct["blocks"])
    assert notification_caller(label, suffix) == label
    assert notification_caller(label, None) == "Example client"


def test_display_projection_expires_cleanly(
    db_session: Session, test_user: models.User
) -> None:
    """A filtered page sees collisions, and later refreshes need no directory."""
    from preloop.models.crud.member_display import member_name

    second = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "member-support",
            "email": "support@example.com",
            "is_active": True,
        },
    )
    assert member_name(second) == "member-support"
    second.full_name = "  TEST   user "
    db_session.flush()
    page = crud_user.get_by_ids(
        db_session, account_id=str(test_user.account_id), user_ids=[second.id]
    )
    assert [row.display_name for row in page] == ["TEST user (support@example.com)"]
    db_session.expire(second)
    assert second.email == "support@example.com"
    assert second.display_name is None


def test_stored_label_needs_an_authorized_identity(
    db_session: Session, test_user: models.User
) -> None:
    """Fix generated suffixes on read without using their text as an identity."""
    from datetime import UTC, datetime

    from preloop.api.endpoints.approval_requests import _for_caller
    from preloop.services.approval_attribution import attributed

    original = "Client, signed in as member-" + uuid4().hex
    row = models.ApprovalRequest(
        id=uuid4(),
        account_id=test_user.account_id,
        managed_agent_name=original,
        summary=f"{original} requests access",
        tool_configuration_id=uuid4(),
        approval_workflow_id=uuid4(),
        tool_name="read",
        tool_args={},
        status="pending",
        requested_at=datetime.now(UTC),
        decided_by_ai=False,
    )
    assert (
        _for_caller(attributed(db_session, row), test_user).managed_agent_name
        == "Client"
    )
    row.rule_context = {"requester_user_id": str(test_user.id)}
    item = _for_caller(attributed(db_session, row), test_user, own_only=True)
    assert item.managed_agent_name == "Client, signed in as Test User"
    assert row.managed_agent_name == original
    vars(row)["requester_user_id"] = uuid4()
    hidden = _for_caller(row, test_user, own_only=True)
    assert hidden.managed_agent_name == "Client"
    assert hidden.requester_name is None
    assert hidden.summary == "Client requests access"


@pytest.mark.asyncio
@pytest.mark.parametrize("same_account", [True, False])
async def test_oauth_records_only_same_account_requester(same_account: bool) -> None:
    """Private recipients can resolve the signed-in member on future reads."""
    from unittest.mock import AsyncMock, patch

    from preloop.services.approval_service import ApprovalService

    account_id = uuid4()
    caller = SimpleNamespace(
        runtime_principal_type="mcp_oauth",
        account_id=account_id if same_account else uuid4(),
        user_id=uuid4(),
    )
    db = AsyncMock()
    db.add = Mock()
    service = ApprovalService(db, "https://example.com")
    with (
        patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=caller,
        ),
        patch.object(service, "_record_event", AsyncMock()),
        patch.object(service, "_broadcast_approval_update", AsyncMock()),
        patch("preloop.services.approval_service._log_approval_lifecycle_async"),
    ):
        row = await service.create_approval_request(
            account_id=str(account_id),
            tool_configuration_id=uuid4(),
            approval_workflow_id=uuid4(),
            tool_name="read",
            tool_args={},
            managed_agent_name="Client, signed in as Jane Doe",
        )
    assert (row.rule_context or {}).get("requester_user_id") == (
        str(caller.user_id) if same_account else None
    )


def test_member_pickers_search_the_displayed_name(
    db_session: Session, test_user: models.User
) -> None:
    """Filter on Person names and collision addresses before limiting the page."""
    from preloop.models.crud import console_plan, delivery_schedule

    joined = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "sso-" + uuid4().hex,
            "email": "second@example.com",
            "is_active": True,
            "user_source": "sso",
        },
    )
    joined.person.full_name = "Example Colleague"
    db_session.flush()

    def check(search: str, expected: str) -> None:
        """Both pickers should return the same person for the same term."""
        for rows in (
            console_plan.find_people(db_session, test_user.account_id, search, 0, 1),
            delivery_schedule.members(db_session, test_user.account_id, search=search),
        ):
            assert [(u.id, u.display_name) for u in rows] == [(joined.id, expected)]

    check("colleague", "Example Colleague")
    joined.person.full_name = "Test User"
    db_session.flush()
    check("second@example.com", "Test User (second@example.com)")
