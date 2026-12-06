"""``answered_by`` and ``delivery_stale`` on approval-request responses.

The console's "Needs you" lanes read both from ``GET /approval-requests``:
who answered a human item, and whether its answer was never picked up.
"""

from datetime import UTC, datetime
from typing import Any, Optional
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_workflow, crud_user
from preloop.models.models.approval_request import ApprovalRequest
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.approval_request import ApprovalRequestResponse
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.services.approval_attribution import attach_attribution


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _person(db: Session, account_id: Any, **fields: Any) -> models.User:
    suffix = uuid4().hex[:8]
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"jane.doe.{suffix}@example.com",
            "username": f"janedoe{suffix}",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "testpassword",
            "user_source": "local",
            **fields,
        },
    )
    db.flush()
    return user


def _item(
    db: Session,
    account_id: Any,
    *,
    voter_id: Optional[Any] = None,
    status: str = "approved",
    item_kind: Optional[str] = "decide",
    answered_via: Optional[str] = "console",
    delivery_stale_at: Optional[datetime] = None,
) -> ApprovalRequest:
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(
            name=f"Items {uuid4().hex[:8]}", approval_type="manual"
        ),
        account_id=str(account_id),
    )
    db.flush()
    tool_config = ToolConfiguration(
        tool_name=f"ask_user_{uuid4().hex[:8]}",
        tool_source="builtin",
        account_id=account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(tool_config)
    db.flush()
    row = ApprovalRequest(
        account_id=account_id,
        tool_configuration_id=tool_config.id,
        approval_workflow_id=workflow.id,
        tool_name="ask_user",
        tool_args={"question": "Which region?"},
        status=status,
        requested_at=_now(),
        resolved_at=_now() if status != "pending" else None,
        approval_token=f"token-{uuid4().hex}",
        approver_comment="eu" if status != "pending" else None,
        item_kind=item_kind,
        answered_via=answered_via if status != "pending" else None,
        delivery_stale_at=delivery_stale_at,
        responses=[
            {
                "user_id": str(voter_id),
                "decision": status,
                "comment": "eu",
                "timestamp": "2026-01-01T00:00:00",
            }
        ]
        if voter_id is not None
        else [],
    )
    db.add(row)
    db.flush()
    return row


def _listed(client: TestClient, row: ApprovalRequest) -> dict[str, Any]:
    response = client.get("/api/v1/approval-requests?limit=100")
    assert response.status_code == 200, response.text
    return next(item for item in response.json() if item["id"] == str(row.id))


def test_list_names_the_person_who_answered_an_item(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    jane = _person(db_session, test_user.account_id)
    row = _item(db_session, test_user.account_id, voter_id=jane.id)
    listed = _listed(client, row)
    assert listed["answered_by"] == "Jane Doe"
    assert listed["delivery_stale"] is False
    assert "delivery_stale_at" not in listed


def test_single_read_names_the_person_too(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    jane = _person(db_session, test_user.account_id)
    row = _item(db_session, test_user.account_id, voter_id=jane.id)
    response = client.get(f"/api/v1/approval-requests/{row.id}")
    assert response.status_code == 200, response.text
    assert response.json()["answered_by"] == "Jane Doe"


@pytest.mark.parametrize(
    "fields,expected",
    [
        ({"full_name": None}, "username"),
        ({"full_name": "  "}, "username"),
    ],
)
def test_display_name_falls_back_to_the_username(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    fields: dict[str, Any],
    expected: str,
) -> None:
    person = _person(db_session, test_user.account_id, **fields)
    row = _item(db_session, test_user.account_id, voter_id=person.id)
    assert _listed(client, row)["answered_by"] == getattr(person, expected)


@pytest.mark.parametrize(
    "overrides",
    [
        {"answered_via": "terminal"},
        {"answered_via": "default"},
        {"item_kind": None},
        {"status": "pending"},
    ],
    ids=["terminal", "default", "not-an-item", "still-open"],
)
def test_answered_by_is_null_when_no_person_stands_behind_the_answer(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    overrides: dict[str, Any],
) -> None:
    jane = _person(db_session, test_user.account_id)
    row = _item(db_session, test_user.account_id, voter_id=jane.id, **overrides)
    assert _listed(client, row)["answered_by"] is None


def test_answered_by_is_null_without_a_recorded_voter(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    row = _item(db_session, test_user.account_id, voter_id=None)
    assert _listed(client, row)["answered_by"] is None


def test_a_voter_from_another_account_is_not_named(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    other = models.Account(organization_name=f"Other {uuid4().hex[:8]}")
    db_session.add(other)
    db_session.flush()
    stranger = _person(db_session, other.id)
    row = _item(db_session, test_user.account_id, voter_id=stranger.id)
    assert _listed(client, row)["answered_by"] is None


def test_list_flags_an_answer_nobody_picked_up(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    row = _item(db_session, test_user.account_id, delivery_stale_at=_now())
    assert _listed(client, row)["delivery_stale"] is True


def test_one_user_query_names_a_whole_page(
    db_session: Session, test_user: models.User
) -> None:
    jane = _person(db_session, test_user.account_id)
    rows = [_item(db_session, test_user.account_id, voter_id=jane.id) for _ in range(3)]
    statements: list[str] = []

    from sqlalchemy import event

    def record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        attach_attribution(db_session, rows)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    user_reads = [s for s in statements if 'FROM "user"' in s or "FROM user" in s]
    assert len(user_reads) == 1, statements
    named = [ApprovalRequestResponse.model_validate(row).answered_by for row in rows]
    assert named == ["Jane Doe"] * 3
