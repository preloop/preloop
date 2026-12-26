"""Session-only access to instance administration."""

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.models import models
from preloop.models.crud.instance_admin import is_instance_admin
from preloop.models.db.session import get_db_session


def platform_admin(
    user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> models.User:
    """Require instance access and return the original operator for auditing."""
    if not is_instance_admin(db, user):
        raise HTTPException(403, "Platform admin access required")
    return user
