"""CRUD operations for models.User model."""

import uuid
from typing import Any, Collection, List, Optional, cast

from sqlalchemy import select, text, update
from sqlalchemy.orm import Query, Session

from preloop.models.crud.member_display import named_users
from preloop.models import models
from .base import CRUDBase

# Constant advisory-lock key that serializes first-user (bootstrap)
# registration. Arbitrary but stable app-unique value ("PRLB" in ASCII).
REGISTRATION_BOOTSTRAP_LOCK_KEY = 0x5052_4C42


class AmbiguousEmailError(LookupError):
    """More than one user row holds the address, so it names no single user."""

    def __init__(self, email: str) -> None:
        super().__init__("More than one user holds this email address")
        self.email = email


class CRUDUser(CRUDBase[models.User]):
    """CRUD operations for models.User model."""

    def create(
        self, db: Session, *, obj_in: dict[str, Any], commit: bool = True
    ) -> models.User:
        """Serialize growth before persisting an active account member."""
        from .capacity import authorize_capacity, record_capacity_change

        if obj_in.get("is_active", True) and obj_in.get("account_id"):
            authorize_capacity(db, str(obj_in["account_id"]), "users")
            record_capacity_change(db, str(obj_in["account_id"]))
        from .claude_org_seat import attribute_member

        user = super().create(db, obj_in=obj_in, commit=False)
        attribute_member(db, user)
        if commit:
            db.commit()
            db.refresh(user)
        return user

    def consume_onboarding_claim(
        self, db: Session, *, user_id: uuid.UUID, expected_hash: str
    ) -> models.User:
        """Consume a membership-bound checkout claim in the caller's transaction."""
        import secrets

        user = (
            db.query(models.User)
            .filter(models.User.id == user_id)
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if (
            user is None
            or not user.onboarding_claim_hash
            or not secrets.compare_digest(user.onboarding_claim_hash, expected_hash)
        ):
            raise ValueError("Onboarding claim is no longer valid")
        user.onboarding_claim_hash = None
        db.flush()
        return user

    def update(
        self,
        db: Session,
        *,
        db_obj: models.User,
        obj_in: dict[str, Any],
        commit: bool = True,
    ) -> models.User:
        """A reactivation claims the same capacity as a new active member."""
        from .capacity import authorize_capacity, record_capacity_change

        if "is_active" in obj_in:
            from .billing import billing

            with db.no_autoflush:
                billing.lock_account(db, str(db_obj.account_id))
                db_obj = (
                    db.query(models.User)
                    .filter(models.User.id == db_obj.id)
                    .with_for_update()
                    .populate_existing()
                    .one()
                )
        if obj_in.get("is_active") and not db_obj.is_active:
            authorize_capacity(db, str(db_obj.account_id), "users")
        if "is_active" in obj_in and obj_in["is_active"] != db_obj.is_active:
            record_capacity_change(db, str(db_obj.account_id))
        # Bounded compatibility: legacy CRUD callers write canonical identity,
        # never an independent membership profile or password store.
        from .person import IdentityProfileUpdate, crud_person

        obj_in = dict(obj_in)
        profile_fields = {
            "username",
            "email",
            "full_name",
            "avatar_url",
            "avatar_source",
        }
        profile = {
            key: obj_in.pop(key) for key in list(obj_in) if key in profile_fields
        }
        if profile:
            crud_person.update_profile(
                db,
                membership_id=db_obj.id,
                changes=cast(IdentityProfileUpdate, profile),
                commit=False,
            )
        if "hashed_password" in obj_in:
            password = obj_in.pop("hashed_password")
            if password is None:
                raise ValueError(
                    "Removing a password requires an explicit credential operation"
                )
            crud_person.set_password(
                db, membership_id=db_obj.id, hashed_password=password, commit=False
            )
        if "email_verified" in obj_in:
            verified = obj_in.pop("email_verified")
            person = crud_person.resolve_for_membership(db, membership_id=db_obj.id)
            if verified and person.email_verified_at is None:
                crud_person.verify_email(
                    db,
                    person_id=person.id,
                    expected_email=person.email or "",
                    expected_generation=person.auth_generation,
                    commit=False,
                )
            elif not verified and person.email_verified_at is not None:
                raise ValueError(
                    "Unverifying identity requires an explicit address change"
                )
        if obj_in.get("is_active") is False:
            from .agent_settings import cancel

            cancel(db, db_obj.account_id, "Membership disabled.", owner_id=db_obj.id)
        if obj_in.get("is_active") or "email" in profile:
            from .claude_org_seat import attribute_member

            updated = super().update(db, db_obj=db_obj, obj_in=obj_in, commit=False)
            attribute_member(db, updated)
            if commit:
                db.commit()
                db.refresh(updated)
            return updated
        return super().update(db, db_obj=db_obj, obj_in=obj_in, commit=commit)

    def delete(self, db: Session, *, id: Any) -> Optional[models.User]:
        """Deleting an active seat queues the same durable billing repair."""
        from .capacity import record_capacity_change

        user = self.get(db, id=id)
        if user is not None and user.is_active:
            record_capacity_change(db, str(user.account_id))
        return super().delete(db, id=id)

    def acquire_registration_bootstrap_lock(self, db: Session) -> None:
        """Serialize concurrent first-user registrations.

        Takes a Postgres transaction-scoped advisory lock
        (``pg_advisory_xact_lock``) on a constant key so two concurrent
        signups cannot both observe the zero-users state. The lock is
        released automatically when the surrounding transaction commits or
        rolls back. No-op on non-Postgres dialects.

        Args:
            db: Database session (the lock binds to its transaction).
        """
        bind = db.get_bind()
        if bind.dialect.name != "postgresql":
            return
        db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": REGISTRATION_BOOTSTRAP_LOCK_KEY},
        )

    def get_by_username(self, db: Session, *, username: str) -> Optional[models.User]:
        """Get user by username.

        Args:
            db: Database session.
            username: Username to search for.

        Returns:
            models.User if found, None otherwise.
        """
        return db.query(models.User).filter(models.User.username == username).first()

    def _email_query(
        self, db: Session, *, email: str, account_id: Any = None
    ) -> Query[models.User]:
        """Rows holding ``email``, optionally within one account, in a stable order."""
        query = db.query(models.User).filter(models.User.email == email)
        if account_id:
            query = query.filter(models.User.account_id == account_id)
        return query.order_by(models.User.created_at, models.User.id)

    def list_by_email(
        self, db: Session, *, email: str, account_id: Any = None
    ) -> List[models.User]:
        """Every user row holding an email address.

        ``user.email`` is not unique: an address invited into a second
        account gets a second row there. A caller that starts from an address
        must decide what to do with each row, so this returns all of them.

        Args:
            db: Database session.
            email: Email to search for (exact match).
            account_id: Optional account ID to limit the search to.

        Returns:
            The matching rows, oldest first (empty when none match).
        """
        return self._email_query(db, email=email, account_id=account_id).all()

    def email_exists(self, db: Session, *, email: str, account_id: Any = None) -> bool:
        """Whether any user row holds an email address.

        Args:
            db: Database session.
            email: Email to search for (exact match).
            account_id: Optional account ID to limit the search to.

        Returns:
            True when at least one row holds the address.
        """
        return bool(
            db.query(
                self._email_query(db, email=email, account_id=account_id).exists()
            ).scalar()
        )

    def get_by_email(
        self, db: Session, *, email: str, account_id: Any = None
    ) -> Optional[models.User]:
        """The one user row holding an email address, or None.

        Never picks a row: when more than one row matches (the same address
        in several accounts, unless ``account_id`` narrows it to one), this
        raises instead of returning whichever row the database hands back.
        Callers that can meet several rows use ``list_by_email`` and handle
        each; callers that only ask "is it taken" use ``email_exists``.

        Args:
            db: Database session.
            email: Email to search for (exact match).
            account_id: Optional account ID for scoping.

        Returns:
            models.User if exactly one row matches, None if none does.

        Raises:
            AmbiguousEmailError: If more than one row matches.
        """
        rows = self._email_query(db, email=email, account_id=account_id).limit(2).all()
        if len(rows) > 1:
            raise AmbiguousEmailError(email)
        return rows[0] if rows else None

    def get_by_external_id(
        self, db: Session, *, external_id: str, user_source: str
    ) -> Optional[models.User]:
        """Get user by external ID and source.

        Args:
            db: Database session.
            external_id: External system's user ID.
            user_source: Source of authentication (ldap, ad, saml, oauth).

        Returns:
            models.User if found, None otherwise.
        """
        return (
            db.query(models.User)
            .filter(
                models.User.external_id == external_id,
                models.User.user_source == user_source,
            )
            .first()
        )

    def get_by_ids(
        self, db: Session, *, account_id: str, user_ids: Collection[uuid.UUID]
    ) -> list[models.User]:
        """Fetch selected users from one account."""
        if not user_ids:
            return []
        return list(
            db.scalars(named_users([account_id]).where(models.User.id.in_(user_ids)))
        )

    def get_by_usernames(
        self, db: Session, *, account_id: uuid.UUID, usernames: Collection[str]
    ) -> list[models.User]:
        """Fetch members of one account by exact username, with their names.

        Args:
            db: Database session.
            account_id: Account the members belong to.
            usernames: Exact usernames.

        Returns:
            The matching members, in no particular order.
        """
        if not usernames:
            return []
        return list(
            db.scalars(
                named_users([account_id]).where(models.User.username.in_(usernames))
            )
        )

    def get_by_account(
        self, db: Session, *, account_id: str, skip: int = 0, limit: int = 100
    ) -> List[models.User]:
        """Get all users for an account.

        Args:
            db: Database session.
            account_id: Account ID.
            skip: Number of records to skip.
            limit: Maximum number of records to return.

        Returns:
            List of users.
        """
        return (
            db.query(models.User)
            .filter(models.User.account_id == account_id)
            .offset(skip)
            .limit(limit)
            .all()
        )

    def get_active_by_account(
        self, db: Session, *, account_id: str, skip: int = 0, limit: int = 100
    ) -> List[models.User]:
        """Get all active users for an account.

        Args:
            db: Database session.
            account_id: Account ID.
            skip: Number of records to skip.
            limit: Maximum number of records to return.

        Returns:
            List of active users.
        """
        return (
            db.query(models.User)
            .filter(models.User.account_id == account_id, models.User.is_active)
            .offset(skip)
            .limit(limit)
            .all()
        )

    def count_by_account(self, db: Session, *, account_id: str) -> int:
        """Count all users belonging to an account.

        Args:
            db: Database session.
            account_id: Account ID.

        Returns:
            Number of users in the account.
        """
        return (
            db.query(models.User.id)
            .filter(models.User.account_id == account_id)
            .count()
        )

    def hard_delete(
        self, db: Session, *, user_id: uuid.UUID, commit: bool = True
    ) -> Optional[models.User]:
        """Permanently delete a membership while retaining canonical identity credentials.

        Person-owned password, passkey and provider links survive membership
        deletion. Tenant-scoped integration grants and analytics edges are
        membership artifacts and are removed as before.

        The legacy SSO identity fields (``user_source``, ``oauth_provider``,
        ``oauth_id``, ``external_id``) live on the user row itself and are
        removed with it. Provider token rows (``oauth_token``) and identity
        graph edges (``identity_link``) are removed explicitly rather than
        relying on DB-level ``ON DELETE CASCADE`` so behavior is identical on
        backends/test setups where FK cascades are not enforced.

        Audit logs and events referencing the user are preserved with
        ``user_id`` set to NULL (see the relationship configuration on
        :class:`~preloop.models.models.user.models.User`).

        Args:
            db: Database session.
            user_id: models.User ID to delete.
            commit: When False, flush only so callers can batch several
                deletions into one atomic transaction and commit themselves.

        Returns:
            The deleted user if found, None otherwise.
        """
        from ..models.github_oauth_token import OAuthToken
        from ..models.identity_link import IdentityLink

        user = db.query(models.User).filter(models.User.id == user_id).first()
        if not user:
            return None

        from preloop.models.crud.membership_lifecycle import offboard_record

        offboard_record(
            db,
            account_id=user.account_id,
            user_id=user.id,
            reason="Membership deletion",
        )

        # Explicit SSO artifact cleanup (also covered by DB FK cascades).
        # ORM-level deletes (not bulk .delete()) so the session stays
        # consistent with the delete-orphan cascade on models.User.oauth_tokens.
        for token in db.query(OAuthToken).filter(OAuthToken.user_id == user_id).all():
            db.delete(token)
        for link in (
            db.query(IdentityLink).filter(IdentityLink.user_id == user_id).all()
        ):
            db.delete(link)

        db.delete(user)
        if commit:
            db.commit()
        else:
            db.flush()
        return user

    def deactivate(self, db: Session, *, user_id: uuid.UUID) -> Optional[models.User]:
        """Deactivate a user (soft delete).

        Args:
            db: Database session.
            user_id: models.User ID to deactivate.

        Returns:
            Deactivated user if found, None otherwise.
        """
        user = db.query(models.User).filter(models.User.id == user_id).first()
        if user:
            return self.update(db, db_obj=user, obj_in={"is_active": False})
        return user

    def activate(self, db: Session, *, user_id: uuid.UUID) -> Optional[models.User]:
        """Activate a user.

        Args:
            db: Database session.
            user_id: models.User ID to activate.

        Returns:
            Activated user if found, None otherwise.
        """
        user = db.query(models.User).filter(models.User.id == user_id).first()
        if user:
            return self.update(db, db_obj=user, obj_in={"is_active": True})
        return user

    def has_any_users(self, db: Session) -> bool:
        """Return whether at least one user exists on this instance.

        Args:
            db: Database session.

        Returns:
            True when any user row exists, False on a fresh instance.
        """
        return db.query(models.User.id).first() is not None

    def set_avatar_from_sso(
        self,
        db: Session,
        *,
        user: models.User,
        avatar_url: str,
        commit: bool = True,
    ) -> models.User:
        """Set the avatar from an SSO provider, respecting precedence.

        Manual uploads take precedence: if the canonical person's
        ``avatar_source`` is ``"manual"``, the SSO URL is ignored. Google's
        anonymous silhouette is ignored too, so it cannot replace a real photo.

        Args:
            db: Database session.
            user: models.User ORM instance to update.
            avatar_url: Provider-supplied avatar URL.
            commit: Commit the transaction when True.

        Returns:
            The (possibly updated) user.
        """
        from preloop.services.avatar import is_anonymous_provider_avatar

        from .person import crud_person

        person = crud_person.resolve_for_membership(db, membership_id=user.id)
        if person.avatar_source == "manual":
            return user
        if is_anonymous_provider_avatar(avatar_url):
            return user
        if person.avatar_url == avatar_url and person.avatar_source == "sso":
            return user
        crud_person.update_profile(
            db,
            membership_id=user.id,
            changes={"avatar_url": avatar_url, "avatar_source": "sso"},
            commit=commit,
        )
        db.refresh(user)
        return user

    def bump_auth_generation(
        self, db: Session, user_id: Any, *, fanout: bool = True, commit: bool = True
    ) -> int:
        """Atomically increment the user's JWT generation and return it.

        When a revoke fan-out is registered (account hook H2), the rows it
        names are bumped in the same transaction, so their sessions end too.

        Args:
            db: Database session.
            user_id: User whose outstanding JWT sessions should be revoked.
            fanout: Include extension-selected memberships. Account-scoped
                administrative revocation disables this explicitly.
            commit: Commit here, or let the caller include its audit record.

        Returns:
            The new ``auth_generation`` value.

        Raises:
            ValueError: If no user exists with ``user_id``.
        """
        from preloop.models.crud.auth_revocation import stage_revocation

        stmt = (
            update(models.User)
            .where(models.User.id == user_id)
            .values(auth_generation=models.User.auth_generation + 1)
            .returning(models.User.auth_generation)
        )
        result = db.execute(stmt)
        row = result.first()
        if row is None:
            raise ValueError(f"User {user_id} not found")
        stage_revocation(db, user_id=user_id, generation=int(row[0]))
        if fanout:
            self._bump_fanned_out_generations(db, user_id)
        if commit:
            db.commit()
        else:
            db.flush()
        return int(row[0])

    def lock(self, db: Session, *, user_id: Any) -> Optional[models.User]:
        """Load one membership row under ``SELECT ... FOR UPDATE``.

        Passkey-only enable and passkey deletion both take this lock, so a
        concurrent enable and last-passkey delete cannot both succeed.

        Args:
            db: Database session; the lock lasts until its transaction ends.
            user_id: Membership to lock.

        Returns:
            The locked, refreshed row, or ``None`` when it does not exist.
        """
        return db.scalars(
            select(models.User)
            .where(models.User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()

    def set_passkey_only(
        self,
        db: Session,
        *,
        user: models.User,
        enabled: bool,
        end_sessions: bool,
        commit: bool = True,
    ) -> int:
        """Set ``passkey_only``, optionally ending the user's non-SSO sessions.

        Ending sessions bumps ``non_sso_auth_generation`` and stages a live
        revocation event, so open WebSocket connections of those sessions are
        rechecked and closed after commit.

        Args:
            db: Database session. The caller should hold :meth:`lock`.
            user: Membership row to change.
            enabled: New value of the flag.
            end_sessions: Bump the non-SSO generation as well.
            commit: Commit here, or leave the transaction to the caller.

        Returns:
            The membership's non-SSO generation after the change.
        """
        from preloop.models.crud.auth_revocation import stage_revocation

        user.passkey_only = enabled
        if end_sessions:
            user.non_sso_auth_generation = (user.non_sso_auth_generation or 0) + 1
            stage_revocation(
                db, user_id=user.id, generation=user.non_sso_auth_generation
            )
        db.add(user)
        if commit:
            db.commit()
            db.refresh(user)
        else:
            db.flush()
        return int(user.non_sso_auth_generation or 0)

    def _bump_fanned_out_generations(self, db: Session, user_id: Any) -> None:
        """Bump the rows a registered revoke fan-out (H2) names, same transaction.

        Without a registered fan-out this does nothing and issues no query.
        """
        from preloop.plugins.account_hooks import get_revoke_fanout
        from preloop.models.crud.auth_revocation import stage_revocation

        fanout = get_revoke_fanout()
        if fanout is None:
            return
        others = {str(other) for other in fanout(db, user_id) or ()}
        others.discard(str(user_id))
        if not others:
            return
        changed = db.execute(
            update(models.User)
            .where(models.User.id.in_([uuid.UUID(other) for other in others]))
            .values(auth_generation=models.User.auth_generation + 1)
            .execution_options(synchronize_session=False)
            .returning(models.User.id, models.User.auth_generation)
        ).all()
        for affected_id, generation in changed:
            stage_revocation(db, user_id=affected_id, generation=generation)


# Create instance
crud_user = CRUDUser(models.User)
