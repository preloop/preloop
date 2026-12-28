"""Portal authorization, independent of workspace permissions."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, aliased

from preloop.models import models


def has_instance_grant(db: Session, *, membership_id: UUID) -> bool:
    """Revalidate a membership's operator grant, including for session resume.

    The installation owner can use a direct grant before email verification.
    Only a verified Person can carry it to another workspace. Equal addresses
    never establish a link.
    """
    actor = models.User
    person = models.Person
    grant = aliased(models.User)
    source = aliased(models.Account)
    return (
        db.scalar(
            select(grant.id)
            .select_from(actor)
            .join(models.Account, models.Account.id == actor.account_id)
            .join(person, person.id == actor.person_id)
            .join(grant, grant.person_id == person.id)
            .join(source, source.id == grant.account_id)
            .where(
                actor.id == membership_id,
                actor.is_active.is_(True),
                models.Account.is_active.is_(True),
                person.identity_status == "active",
                or_(actor.id == grant.id, person.email_verified_at.is_not(None)),
                grant.is_superuser.is_(True),
                grant.is_active.is_(True),
                source.is_active.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def is_instance_admin(db: Session, user: models.User) -> bool:
    """Check the authenticated session without changing its workspace or actor.

    Authentication marks every session signed with ``impersonated_by`` as
    ``_auth_impersonated``, whether or not it carries the operator's proof.
    """
    if (
        getattr(user, "_auth_api_key", None) is not None
        or getattr(user, "_auth_impersonated", False)
        or getattr(user, "_auth_bound_channel_action", False)
        or not getattr(user, "is_active", False)
    ):
        return False
    return has_instance_grant(db, membership_id=user.id)
