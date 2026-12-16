"""Flush-only acceptance helpers and the invitation scope digest."""

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_team, crud_user_invitation, tool_sets
from preloop.models.crud.billing import billing


def _commits(db: Session) -> list[int]:
    """Count commits issued on the session from now on."""
    seen: list[int] = []
    event.listen(db, "before_commit", lambda session: seen.append(1))
    return seen


def test_add_member_flush_never_commits(
    db_session: Session, test_user: models.User
) -> None:
    """The membership is flushed into the caller's transaction only."""
    team = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Ops"}
    )
    seen = _commits(db_session)
    crud_team.add_member_flush(
        db_session,
        team_id=team.id,
        user_id=test_user.id,
        account_id=test_user.account_id,
    )
    assert not seen
    assert [t.id for t in crud_team.get_user_teams(db_session, user_id=test_user.id)]


def test_add_member_flush_rejects_missing_or_foreign_team(
    db_session: Session, test_user: models.User
) -> None:
    """A team outside the account aborts instead of being skipped."""
    with pytest.raises(LookupError):
        crud_team.add_member_flush(
            db_session,
            team_id=uuid4(),
            user_id=test_user.id,
            account_id=test_user.account_id,
        )


def test_accept_invitation_flush_never_commits(
    db_session: Session, test_user: models.User
) -> None:
    """The seat swap holds its locks until the caller commits."""
    invitation = crud_user_invitation.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "jane.doe@example.com",
            "invited_by": test_user.id,
        },
    )
    seen = _commits(db_session)
    user = billing.accept_invitation_flush(
        db_session,
        invitation.id,
        {
            "account_id": test_user.account_id,
            "username": "jane",
            "email": "jane.doe@example.com",
            "user_source": "local",
            "is_active": True,
        },
    )
    assert not seen
    assert invitation.status == "accepted"
    assert invitation.accepted_by == user.id
    with pytest.raises(ValueError):
        billing.accept_invitation_flush(
            db_session,
            invitation.id,
            {"account_id": test_user.account_id, "username": "jane2"},
        )


def test_scope_digest_tracks_set_content(
    db_session: Session, test_user: models.User
) -> None:
    """The digest is stable, order-independent and follows set edits."""
    row = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Readers",
        slug="readers",
        description="",
        enabled=True,
        include_builtins=True,
        members=set(),
    )
    team_a = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "A"}
    )
    team_b = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "B"}
    )
    kwargs: dict[str, Any] = {
        "account_id": test_user.account_id,
        "role_ids": [],
        "tool_set_id": row.id,
        "workflow_id": None,
    }
    first = crud_user_invitation.scope_digest(
        db_session, team_ids=[team_a.id, team_b.id], **kwargs
    )
    assert first == crud_user_invitation.scope_digest(
        db_session, team_ids=[team_b.id, team_a.id], **kwargs
    )
    row.read_only = True
    db_session.commit()
    assert first != crud_user_invitation.scope_digest(
        db_session, team_ids=[team_a.id, team_b.id], **kwargs
    )


def test_finished_invitations_release_the_set(
    db_session: Session, test_user: models.User
) -> None:
    """Cancellation and expiry clear the pending set reference."""
    row = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="Readers",
        slug="readers",
        description="",
        enabled=True,
        include_builtins=True,
        members=set(),
    )
    from datetime import datetime, timedelta, timezone

    cancelled, expired = (
        crud_user_invitation.create(
            db_session,
            obj_in={
                "account_id": test_user.account_id,
                "email": f"{name}@example.com",
                "invited_by": test_user.id,
                "tool_set_id": row.id,
                "expires_at": datetime.now(timezone.utc) + timedelta(days=offset),
            },
        )
        for name, offset in (("cancelled", 1), ("expired", -1))
    )
    crud_user_invitation.cancel(db_session, invitation_id=cancelled.id)
    crud_user_invitation.expire_old_invitations(db_session)
    db_session.refresh(cancelled)
    db_session.refresh(expired)
    assert cancelled.tool_set_id is None
    assert expired.tool_set_id is None
    tool_sets.remove(db_session, test_user.account_id, row.id)
