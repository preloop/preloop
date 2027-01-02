"""CRUD operations for RegistrationToken model."""

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models.registration_token import RegistrationToken
from .base import CRUDBase


class CRUDRegistrationToken(CRUDBase[RegistrationToken]):
    """CRUD operations for registration tokens."""

    def create_token(
        self,
        db: Session,
        *,
        user_id: UUID,
        expiry_minutes: int = 15,
        grants_decision_scope: bool = False,
    ) -> RegistrationToken:
        """Create a new registration token.

        Args:
            db: Database session
            user_id: ID of the user this token is for
            expiry_minutes: Token expiry time in minutes (default: 15)
            grants_decision_scope: A login authorized this device to decide approvals.

        Returns:
            Created registration token
        """
        # Generate secure random token
        token_value = secrets.token_urlsafe(32)

        # Calculate expiry
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=expiry_minutes)

        # Create token
        db_obj = RegistrationToken(
            token=token_value,
            grants_decision_scope=grants_decision_scope,
            user_id=user_id,
            expires_at=expires_at,
            is_consumed=False,
        )

        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def get_by_token(self, db: Session, *, token: str) -> Optional[RegistrationToken]:
        """Get registration token by token value.

        Args:
            db: Database session
            token: Token value to search for

        Returns:
            RegistrationToken if found, None otherwise
        """
        return (
            db.query(RegistrationToken).filter(RegistrationToken.token == token).first()
        )

    def validate_and_consume(
        self, db: Session, *, token: str
    ) -> Optional[RegistrationToken]:
        """Validate a token and mark it as consumed if valid.

        Args:
            db: Database session
            token: Token value to validate

        Returns:
            RegistrationToken if valid and consumed, None if invalid or expired
        """
        # Match is_expired's inclusive boundary on the naive UTC column.
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        token_obj = db.scalar(
            update(RegistrationToken)
            .where(
                RegistrationToken.token == token,
                RegistrationToken.is_consumed.is_(False),
                RegistrationToken.expires_at >= now,
            )
            .values(is_consumed=True, used_at=now)
            .returning(RegistrationToken)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        if token_obj is None:
            return None

        db.commit()
        db.refresh(token_obj)

        return token_obj

    def cleanup_expired(self, db: Session) -> int:
        """Clean up expired registration tokens.

        Args:
            db: Database session

        Returns:
            Number of tokens deleted
        """
        now = datetime.now(timezone.utc)

        # Delete expired tokens
        deleted_count = (
            db.query(RegistrationToken)
            .filter(RegistrationToken.expires_at < now)
            .delete()
        )

        db.commit()
        return deleted_count


# Create singleton instance
crud_registration_token = CRUDRegistrationToken(RegistrationToken)
