"""CRUD operations for SecretReference."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Iterator, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.secret_reference import (
    UPSTREAM_AUTH_REJECTION_KEY,
    UPSTREAM_BILLING_REJECTION_KEY,
)
from .base import CRUDBase

#: A burst of rejected requests rewrites the secret row at most this often.
UPSTREAM_AUTH_REJECTION_MIN_WRITE_INTERVAL = timedelta(seconds=60)
#: How long a login that the enrolled machine renews itself may be refused
#: before that counts as a rejection.
LOCAL_RENEWAL_GRACE = timedelta(minutes=10)


@dataclass(frozen=True)
class CredentialRejectionOutcome:
    """A serialized verdict, including whether a new episode started."""

    written: bool = False
    first_rejection: bool = False
    rejection: Optional[dict[str, Any]] = None


class CRUDSecretReference(CRUDBase[models.SecretReference]):
    """CRUD class for SecretReference operations."""

    def record_subscription_event(
        self,
        db: Session,
        *,
        secret: models.SecretReference,
        action: str,
        user_id: Optional[UUID] = None,
        failure: Optional[dict[str, Any]] = None,
    ) -> None:
        """Write a custody event in the same transaction as the credential change."""
        from .audit_log import crud_audit_log

        crud_audit_log.log_action(
            db,
            account_id=secret.account_id,
            user_id=user_id,
            action=f"subscription.{action}",
            resource_type="secret_reference",
            resource_id=str(secret.id),
            status="failure" if failure is not None else "success",
            details=failure,
            commit=False,
        )

    @contextmanager
    def refresh_session(self, request_db: Session) -> Iterator[Session]:
        """Own the refresh transaction independently of request bookkeeping."""
        with Session(
            bind=request_db.get_bind(), join_transaction_mode="create_savepoint"
        ) as db:
            yield db

    def freeze_for_handback(
        self, db: Session, *, secret: models.SecretReference, user_id: UUID, sealed: str
    ) -> None:
        """Stop all server use while the operator durably installs the frozen pair."""
        self.record_subscription_event(
            db, secret=secret, action="return_prepared", user_id=user_id
        )
        secret.encrypted_value = sealed
        secret.status = "return_pending"
        db.commit()

    def validate_model_reuse(
        self, db: Session, *, secret: models.SecretReference, account_id: Any
    ) -> None:
        """Prove ownership without adopting unowned or mixed-account secrets.

        Explicit ownership must match. A legacy secret without an owner needs
        at least one model reference, and every reference must name this account.
        Global model references are not evidence of account ownership.

        Raises:
            ValueError: Ownership is foreign, ambiguous, or cannot be proved.
        """
        if account_id is None:
            raise ValueError("Referenced credential secret requires an owning account")
        if secret.subscription_return_started is True:
            raise ValueError("Subscription login is being handed back")
        owner = secret.account_id
        if owner is not None and str(owner) != str(account_id):
            raise ValueError(
                "Referenced credential secret belongs to a different account"
            )
        references = (
            db.query(models.AIModel.account_id)
            .filter(models.AIModel.credentials_secret_id == secret.id)
            .distinct()
            .all()
        )
        if owner is None and not references:
            raise ValueError(
                "Referenced credential secret has no owning account and no model "
                "references proving ownership"
            )
        if any(
            model_account is None or str(model_account) != str(account_id)
            for (model_account,) in references
        ):
            raise ValueError(
                "Referenced credential secret has model references belonging to a "
                "different account or a global model"
            )

    def get_for_update(
        self,
        db: Session,
        *,
        secret_id: UUID,
        account_id: Optional[UUID],
        nowait: bool = False,
    ) -> Optional[models.SecretReference]:
        """Read an account's current credential while excluding refresh writers."""
        return (
            db.query(self.model)
            .filter(self.model.id == secret_id, self.model.account_id == account_id)
            .populate_existing()
            .with_for_update(nowait=nowait)
            .one_or_none()
        )

    def inspect_for_refresh(
        self,
        db: Session,
        *,
        secret_id: UUID,
        inspect: Callable[
            [Optional[models.SecretReference]], tuple[dict[str, Any], bool]
        ],
    ) -> dict[str, Any]:
        """Read current secret state under an owned, releasable row lock.

        The inspector returns a payload and whether refresh still needs the
        lock. Rolling back only this savepoint releases an unnecessary lock
        without committing or discarding the caller's surrounding transaction.
        A required refresh retains exclusion until the caller persists rotation.
        """
        with db.begin_nested() as savepoint:
            secret = (
                db.query(self.model)
                .filter(self.model.id == secret_id)
                .populate_existing()
                .with_for_update()
                .one_or_none()
            )
            payload, needs_refresh = inspect(secret)
            if not needs_refresh:
                savepoint.rollback()
            return payload

    def logins_in_use(
        self, db: Session, *, credential_type: str, account_id: Optional[UUID] = None
    ) -> list[models.SecretReference]:
        """List the stored logins of one type that some model uses.

        Args:
            db: Database session.
            credential_type: The subscription credential type.
            account_id: Only this account; None reads every account.

        Returns:
            Locally stored logins that were not handed back, oldest first.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id
                if account_id is not None
                else self.model.account_id.is_not(None),
                self.model.backend_type == "local_encrypted",
                self.model.secret_kind == "ai_model_credentials",
                self.model.meta_data["credential_type"].astext == credential_type,
                self.model.status.not_in(("return_pending", "handed_back", "revoked")),
                self.model.ai_models.any(models.AIModel.account_id.is_not(None)),
            )
            .order_by(self.model.created_at.asc(), self.model.id.asc())
            .all()
        )

    def get_for_account(
        self, db: Session, *, secret_id: str, account_id: str
    ) -> Optional[models.SecretReference]:
        """Get a secret reference scoped to an account."""
        return (
            db.query(self.model)
            .filter(self.model.id == secret_id, self.model.account_id == account_id)
            .first()
        )

    def _lock_for_ai_model(
        self,
        db: Session,
        *,
        ai_model_id: UUID,
        secret_id: Optional[UUID],
        version: Optional[int],
    ) -> Optional[models.SecretReference]:
        """Lock the credential secret a request used, if it is still current.

        ``secret_id`` and ``version`` name the stored material the request
        resolved. When the model has since been pointed at another secret, or
        the material was rotated, the request's verdict is about a key that is
        no longer stored and ``None`` is returned. Callers that pass ``None``
        for both accept whatever the model points at now.
        """
        secret = (
            db.query(self.model)
            .join(
                models.AIModel,
                models.AIModel.credentials_secret_id == self.model.id,
            )
            .filter(models.AIModel.id == ai_model_id)
            .populate_existing()
            .with_for_update(of=self.model)
            .one_or_none()
        )
        if secret is None:
            return None
        if secret_id is not None and secret.id != secret_id:
            return None
        if version is not None and (secret.version or 1) != version:
            return None
        return secret

    def record_upstream_auth_rejection(
        self,
        db: Session,
        *,
        ai_model_id: UUID,
        secret_id: Optional[UUID] = None,
        version: Optional[int] = None,
        provider: str,
        status_code: int,
        message: str,
        now: datetime,
        commit: bool = True,
        subscription: bool = False,
        grace: Optional[timedelta] = None,
    ) -> CredentialRejectionOutcome:
        """Record that the provider rejected a model's stored credential.

        The first rejection keeps its time in ``first_rejected_at`` until the
        key is accepted, replaced or rotated. Later rejections inside
        ``UPSTREAM_AUTH_REJECTION_MIN_WRITE_INTERVAL`` are not written, so a
        retry burst costs one row update.

        Args:
            db: Database session.
            ai_model_id: Model whose credential was rejected.
            secret_id: Secret row the rejected request resolved, if known.
            version: Rotation counter of that material, if known. A verdict
                for material that is no longer stored is ignored.
            provider: Provider name that answered.
            status_code: Upstream HTTP status.
            message: Provider message, already trimmed by the caller.
            now: Time of the rejection (timezone-aware).
            commit: Commit after writing; False leaves it to the caller.
            subscription: The credential is a subscription login, not a key.
            grace: The login may still renew itself for this long. Until then
                the rejection is kept unconfirmed: it neither shows on the
                model nor starts an episode, and new material removes it.

        Returns:
            Whether a row was written and a new rejection episode started.
        """
        secret = self._lock_for_ai_model(
            db, ai_model_id=ai_model_id, secret_id=secret_id, version=version
        )
        if secret is None:
            if commit:
                db.rollback()
            return CredentialRejectionOutcome()
        key = (
            UPSTREAM_BILLING_REJECTION_KEY
            if status_code == 402
            else UPSTREAM_AUTH_REJECTION_KEY
        )
        meta = secret.meta_data if isinstance(secret.meta_data, dict) else {}
        candidate = meta.get(key)
        previous = (
            candidate
            if isinstance(candidate, dict) and candidate.get("last_rejected_at")
            else None
        )
        if previous is not None:
            try:
                last = datetime.fromisoformat(str(previous["last_rejected_at"]))
            except ValueError:
                last = None
            if (
                last is not None
                and last.tzinfo is not None
                and now - last < UPSTREAM_AUTH_REJECTION_MIN_WRITE_INTERVAL
            ):
                if commit:
                    db.rollback()
                return CredentialRejectionOutcome()
        stamp = now.isoformat()
        first_rejected_at = (previous or {}).get("first_rejected_at") or stamp
        was_confirmed = previous is not None and not previous.get("unconfirmed")
        unconfirmed = (
            grace is not None
            and not was_confirmed
            and now - datetime.fromisoformat(str(first_rejected_at)) < grace
        )
        secret.meta_data = {
            **{
                name: value
                for name, value in meta.items()
                if name
                not in {UPSTREAM_AUTH_REJECTION_KEY, UPSTREAM_BILLING_REJECTION_KEY}
            },
            key: {
                "provider": provider,
                "status_code": status_code,
                "message": message,
                "first_rejected_at": first_rejected_at,
                "last_rejected_at": stamp,
                **({"credential_kind": "subscription"} if subscription else {}),
                **({"unconfirmed": True} if unconfirmed else {}),
            },
        }
        db.add(secret)
        if commit:
            db.commit()
        else:
            db.flush()
        return CredentialRejectionOutcome(
            written=True,
            first_rejection=not was_confirmed and not unconfirmed,
            rejection=dict(secret.meta_data[key]),
        )

    def clear_upstream_auth_rejection(
        self,
        db: Session,
        *,
        ai_model_id: UUID,
        secret_id: Optional[UUID] = None,
        version: Optional[int] = None,
        now: datetime,
        commit: bool = True,
    ) -> bool:
        """Forget a recorded rejection once the provider accepts the key again.

        Args:
            db: Database session.
            ai_model_id: Model whose credential was accepted.
            secret_id: Secret row the accepted request resolved, if known.
            version: Rotation counter of that material, if known. An accepted
                request with material that is no longer stored clears nothing.
            now: Time of the accepted request, stored as ``last_verified_at``.
            commit: Commit after writing; False leaves it to the caller.

        Returns:
            True when a rejection was removed.
        """
        secret = self._lock_for_ai_model(
            db, ai_model_id=ai_model_id, secret_id=secret_id, version=version
        )
        if secret is None or secret.upstream_credential_rejection is None:
            if commit:
                db.rollback()
            return False
        secret.meta_data = {
            key: value
            for key, value in (secret.meta_data or {}).items()
            if key not in {UPSTREAM_AUTH_REJECTION_KEY, UPSTREAM_BILLING_REJECTION_KEY}
        }
        secret.last_verified_at = now
        db.add(secret)
        if commit:
            db.commit()
        else:
            db.flush()
        return True


crud_secret_reference = CRUDSecretReference(models.SecretReference)
