"""Instance access follows the active, verified person across workspaces."""

import pytest
from sqlalchemy.orm import Session

from preloop.api.auth.router import _build_auth_user_response
from preloop.models import models
from preloop.models.crud import crud_account, crud_user
from preloop.models.crud.instance_admin import is_instance_admin


@pytest.fixture
def grant(db_session: Session, test_user: models.User) -> models.User:
    """Give the same person an admin seat in a second account."""
    account = crud_account.create(db_session, obj_in={"organization_name": "Second"})
    return crud_user.create(
        db_session,
        obj_in={
            "account_id": account.id,
            "person_id": test_user.person_id,
            "username": "second",
            "email": test_user.email,
            "is_superuser": True,
        },
    )


def test_profile_preserves_membership(
    db_session: Session, test_user: models.User, grant: models.User
) -> None:
    """A portal grant does not change the actor or workspace privileges."""
    profile = _build_auth_user_response(test_user, db_session)
    assert profile.is_instance_admin
    assert not profile.is_superuser
    assert profile.id == test_user.id
    assert profile.account_id == test_user.account_id
    assert not test_user.is_superuser
    grant.is_superuser = False
    db_session.flush()
    assert not is_instance_admin(db_session, test_user)


@pytest.mark.parametrize(
    "reason",
    [
        "grant",
        "account",
        "actor",
        "workspace",
        "suspended",
        "quarantined",
        "unverified",
    ],
)
def test_unavailable_grant(
    db_session: Session, test_user: models.User, grant: models.User, reason: str
) -> None:
    """Both seats, accounts and the canonical identity must remain eligible."""
    if reason == "grant":
        grant.is_active = False
    elif reason == "account":
        grant.account.is_active = False
    elif reason == "actor":
        test_user.is_active = False
    elif reason == "workspace":
        test_user.account.is_active = False
    elif reason == "unverified":
        test_user.person.email_verified_at = None
    else:
        test_user.person.identity_status = reason
    db_session.flush()
    assert not is_instance_admin(db_session, test_user)


def test_email_is_not_identity(db_session: Session, test_user: models.User) -> None:
    """An unverified namesake cannot borrow even a direct grant."""
    test_user.is_superuser = True
    db_session.flush()
    account = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    other = crud_user.create(
        db_session,
        obj_in={
            "account_id": account.id,
            "username": "namesake",
            "email": test_user.email,
            "email_verified": False,
        },
    )
    assert other.person_id != test_user.person_id
    assert not is_instance_admin(db_session, other)


@pytest.mark.parametrize(
    "marker", ["_auth_api_key", "_auth_impersonated", "_auth_bound_channel_action"]
)
def test_restricted_credentials(
    db_session: Session, test_user: models.User, grant: models.User, marker: str
) -> None:
    """No restricted credential can use a direct or inherited grant."""
    for user in (test_user, grant):
        setattr(user, marker, True)
        assert not _build_auth_user_response(user, db_session).is_instance_admin


def test_direct_grant_before_verification(
    db_session: Session, test_user: models.User, grant: models.User
) -> None:
    """An installation owner may bootstrap only from the original seat."""
    grant.person.email_verified_at = None
    db_session.flush()
    assert is_instance_admin(db_session, grant)
    assert not is_instance_admin(db_session, test_user)
