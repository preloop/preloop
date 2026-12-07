"""Account switch: may members see other people's sessions and executions.

``GET`` tells any member what the account decided and what that means for
them; ``PUT`` is an account setting and needs ``manage_account``. See
:mod:`preloop.services.member_scope` for how the switch is enforced.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import crud_account
from preloop.models.db.session import get_db_session
from preloop.services.member_scope import can_view_others_work
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)

router = APIRouter()


class MemberVisibilitySettings(BaseModel):
    """The account's visibility switch and what it means for the caller."""

    members_view_others_work: bool = Field(
        ...,
        description=(
            "Members can view other people's sessions and flow executions. "
            "When off, a member sees only their own unless a role grants "
            "view_others_work; owners and admins always see everything."
        ),
    )
    caller_views_others_work: bool = Field(
        ..., description="Whether the caller currently sees other people's work."
    )


class MemberVisibilityUpdate(BaseModel):
    """New value for the account's visibility switch."""

    members_view_others_work: bool


def _settings(
    db: Session, account: models.Account, current_user: models.User
) -> MemberVisibilitySettings:
    """Build the response for ``current_user``."""
    return MemberVisibilitySettings(
        members_view_others_work=bool(account.members_view_others_work),
        caller_views_others_work=can_view_others_work(db, current_user),
    )


@router.get("/account/member-visibility", response_model=MemberVisibilitySettings)
def get_member_visibility(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MemberVisibilitySettings:
    """Return the account's visibility switch; readable by every member.

    Args:
        account: Caller's account.
        current_user: Caller.
        db: Database session.

    Returns:
        The switch and whether it currently lets the caller see others' work.
    """
    return _settings(db, account, current_user)


@router.put("/account/member-visibility", response_model=MemberVisibilitySettings)
@require_permission("manage_account")
def update_member_visibility(
    payload: MemberVisibilityUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MemberVisibilitySettings:
    """Turn the visibility switch on or off; audited when it changes.

    Args:
        payload: New value.
        account: Caller's account.
        current_user: Caller.
        db: Database session.

    Returns:
        The switch after the change.
    """
    ensure_permission_in_oss(db, current_user, "manage_account")
    before = bool(account.members_view_others_work)
    if before != payload.members_view_others_work:
        account = crud_account.update(
            db,
            db_obj=account,
            obj_in={"members_view_others_work": payload.members_view_others_work},
        )
        try:
            log_config_change(
                db,
                user=current_user,
                config_type="member_visibility",
                action="updated",
                old_value={"members_view_others_work": before},
                new_value={
                    "members_view_others_work": payload.members_view_others_work
                },
            )
        except Exception as exc:
            logger.warning(
                "Member visibility audit row was not written: %s", type(exc).__name__
            )
    return _settings(db, account, current_user)
