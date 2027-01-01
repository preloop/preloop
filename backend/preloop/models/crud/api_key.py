"""CRUD operations for ApiKey model."""

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Connection, Engine, and_, event, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Query, Session, SessionTransaction, attributes

from preloop.models import models

from .account import active_account
from .base import CRUDBase
from .upstream_connections import clear_keys

ApiKey = models.ApiKey
ManagedAgentCredential = models.ManagedAgentCredential
User = models.User

logger = logging.getLogger(__name__)

# A run's key stays usable for a short flush after the run ends
# (``_reject_finished_flow_execution_key`` allows five minutes; the browser
# step route accepts a key pinned to an ended session). The ended-run sweep
# leaves keys alone for at least that long.
RUN_KEY_EXECUTION_FLUSH_GRACE = timedelta(minutes=5)
RUN_KEY_SESSION_FLUSH_GRACE = timedelta(hours=1)


_USAGE_INTERVAL = timedelta(minutes=1)
_USAGE_QUEUE = "preloop.api_key_usage"
_ALL_ATTEMPTS = object()


class CRUDApiKey(CRUDBase[ApiKey]):
    """CRUD operations for API key."""

    @staticmethod
    def _legacy_only(query: Query[ApiKey]) -> Query[ApiKey]:
        """Keep every machine marker out of human key administration."""
        return query.filter(
            ApiKey.credential_type == "legacy",
            ApiKey.credential_version.is_(None),
            ApiKey.ci_principal_id.is_(None),
            ApiKey.ci_actions.is_(None),
        )

    @staticmethod
    def build_key_hash(key_value: str) -> str:
        """Build a deterministic lookup fingerprint for an API key value.

        This is not password hashing: API keys are high-entropy secrets looked
        up on every request, so a fast one-way digest is appropriate.
        """
        # codeql[py/weak-sensitive-data-hashing] Token fingerprint for lookup, not password storage
        return hashlib.sha256(key_value.encode("utf-8")).hexdigest()

    @staticmethod
    def build_key_prefix(key_value: str, prefix_len: int = 12) -> str:
        """Build a non-sensitive prefix used for key lookups."""
        return key_value[:prefix_len]

    def issue(
        self,
        db: Session,
        *,
        obj_in: Dict[str, Any],
        key_value: Optional[str] = None,
        commit: bool = True,
    ) -> tuple[ApiKey, str]:
        """Persist a fingerprint and return the token once, separately from the row."""
        from .membership_lifecycle import require_active_membership

        require_active_membership(
            db, account_id=obj_in["account_id"], user_id=obj_in["user_id"]
        )
        token = key_value or secrets.token_urlsafe(32)
        data = dict(obj_in)
        data.pop("key", None)
        data["key_hash"] = self.build_key_hash(token)
        data["key_prefix"] = self.build_key_prefix(token)
        return super().create(db, obj_in=data, commit=commit), token

    def update(
        self,
        db: Session,
        *,
        db_obj: ApiKey,
        obj_in: Dict[str, Any],
        commit: bool = True,
    ) -> ApiKey:
        """Hash legacy rotation input before updating persisted columns."""
        data = dict(obj_in)
        token = data.pop("key", None)
        # Already-hashed callers used None to clear the retired plaintext field.
        if token is not None:
            if not isinstance(token, str) or not token:
                raise ValueError("API key must not be empty")
            data["key_hash"] = self.build_key_hash(token)
            data["key_prefix"] = self.build_key_prefix(token)
        return super().update(db, db_obj=db_obj, obj_in=data, commit=commit)

    def create_with_owner(
        self,
        db: Session,
        *,
        obj_in: Dict[str, Any],
        owner_username: str,
        expires_days: Optional[int] = 365,
        key_value: Optional[str] = None,
    ) -> ApiKey:
        """Create a new API key with owner."""
        # Get the user by username
        user = db.query(User).filter(User.username == owner_username).first()
        if not user:
            raise ValueError(f"User with username {owner_username} not found")

        from .membership_lifecycle import require_active_membership

        require_active_membership(db, account_id=user.account_id, user_id=user.id)
        obj_in_data = dict(obj_in)
        key_value = key_value or secrets.token_urlsafe(32)

        expires_at = None
        if expires_days is not None:
            expires_at = datetime.now(timezone.utc) + timedelta(days=expires_days)

        db_obj = ApiKey(
            name=obj_in_data.get("name", "API Key"),
            key=key_value,
            key_hash=self.build_key_hash(key_value),
            key_prefix=self.build_key_prefix(key_value),
            account_id=user.account_id,
            user_id=user.id,
            expires_at=expires_at,
            scopes=obj_in_data.get("scopes", []),
            is_active=True,
        )

        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def get_for_update(
        self, db: Session, *, id: Any, account_id: Any
    ) -> Optional[ApiKey]:
        """Lock and reload one tenant's key until the caller ends its transaction.

        Reloading defeats stale identity-map state after a concurrent rotation.
        Callers must retain the transaction through validation, mutation and audit.
        """
        return (
            db.query(ApiKey)
            .filter(ApiKey.id == id, ApiKey.account_id == account_id)
            .populate_existing()
            .with_for_update()
            .first()
        )

    def list_for_device_token(
        self, db: Session, *, user_id: Any, account_id: Any, device_token: str
    ) -> List[ApiKey]:
        """Keys issued to the device that uses this push token.

        Args:
            db: Database session.
            user_id: Owner of the keys.
            account_id: Account of the keys.
            device_token: Push token named in the key's scopes.

        Returns:
            Matching keys. A phone paired twice has more than one.
        """
        rows = (
            db.query(ApiKey)
            .filter(ApiKey.user_id == user_id, ApiKey.account_id == account_id)
            .all()
        )
        return [
            row
            for row in rows
            if isinstance(row.scopes, list)
            and any(
                isinstance(scope, dict) and scope.get("device_token") == device_token
                for scope in row.scopes
            )
        ]

    def list_by_context(
        self,
        db: Session,
        *,
        account_id: Any,
        context_key: str,
        filters: Optional[Dict[str, str]] = None,
        limit: int = 100,
    ) -> tuple[List[ApiKey], int]:
        """List a tenant's context-bound keys with exact count and bounded rows.

        Context field names and values remain bound SQL parameters. Missing
        and JSON-null contexts cannot match a persisted restriction.
        """
        if not 1 <= limit <= 1000:
            raise ValueError("Key list limit must be between 1 and 1000")
        context = ApiKey.context_data[context_key]
        query = db.query(ApiKey).filter(
            ApiKey.account_id == account_id, context.as_string().is_not(None)
        )
        for field, value in (filters or {}).items():
            query = query.filter(context[field].as_string() == value)
        total = query.count()
        rows = query.order_by(ApiKey.created_at.desc(), ApiKey.id).limit(limit).all()
        return rows, total

    def list_active_by_context_value(
        self,
        db: Session,
        *,
        account_id: Any,
        context_key: str,
        value: str,
        scopes: List[str],
    ) -> List[ApiKey]:
        """Active keys with exactly ``scopes`` whose context names ``value``.

        Expiry is not checked here; callers use ``ApiKey.is_expired``.

        Args:
            db: Database session.
            account_id: Owning account.
            context_key: Top-level ``context_data`` field.
            value: Its string value.
            scopes: The exact scope list to match.

        Returns:
            Matching keys, newest first.
        """
        rows = (
            db.query(ApiKey)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                ApiKey.context_data[context_key].as_string() == value,
            )
            .order_by(ApiKey.created_at.desc(), ApiKey.id)
            .all()
        )
        return [row for row in rows if list(row.scopes or []) == scopes]

    def create_runtime_key(
        self,
        db: Session,
        *,
        name: str,
        account_id: Any,
        user_id: Any,
        scopes: Optional[List[str]] = None,
        expires_at: Optional[datetime] = None,
        context_data: Optional[Dict[str, Any]] = None,
        key_value: Optional[str] = None,
        commit: bool = True,
        restricted_runtime: bool = False,
    ) -> tuple[ApiKey, str]:
        """Create a runtime-scoped API key stored without plaintext value."""
        from .membership_lifecycle import require_active_membership

        require_active_membership(db, account_id=account_id, user_id=user_id)
        token_value = key_value or f"flow_{secrets.token_urlsafe(32)}"
        runtime_key_name = name[:100]
        if (
            db.query(ApiKey)
            .filter(ApiKey.account_id == account_id, ApiKey.name == runtime_key_name)
            .first()
            is not None
        ):
            suffix = f" ({secrets.token_hex(4)})"
            runtime_key_name = f"{name[: 100 - len(suffix)]}{suffix}"
        db_obj = ApiKey(
            name=runtime_key_name,
            key=None,
            key_hash=self.build_key_hash(token_value),
            key_prefix=self.build_key_prefix(token_value),
            account_id=account_id,
            user_id=user_id,
            expires_at=expires_at,
            scopes=scopes or [],
            is_active=True,
            context_data=context_data,
            credential_type="restricted_runtime" if restricted_runtime else "legacy",
            credential_version=1 if restricted_runtime else None,
        )

        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj, token_value

    def get_for_runtime(self, db: Session, *, key_id: str) -> ApiKey | None:
        """Resolve an already-minted runtime key only for a live account."""
        return db.scalar(
            select(ApiKey)
            .where(ApiKey.id == key_id, active_account(ApiKey.account_id))
            .execution_options(populate_existing=True)
        )

    def get_by_key(
        self,
        db: Session,
        *,
        key: str,
        account_id: Optional[str] = None,
        include_restricted: bool = False,
        include_restricted_runtime: bool = False,
    ) -> Optional[ApiKey]:
        """Get API key by key string."""
        if not key:
            # A blank bearer must never match a legacy sha256('') fingerprint.
            return None
        key_hash = self.build_key_hash(key)
        key_prefix = self.build_key_prefix(key)

        query = db.query(ApiKey).filter(
            active_account(ApiKey.account_id),
            ApiKey.key_prefix == key_prefix,
            ApiKey.key_hash == key_hash,
        )
        if account_id:
            query = query.filter(ApiKey.account_id == account_id)
        key_obj = query.first()
        # Custom MCP/gateway/session auth also uses this lookup. Until a caller
        # explicitly opts into machine authorization, never return a CI key.
        if (
            key_obj
            and key_obj.requires_machine_authorization is True
            and not include_restricted
            and not (
                include_restricted_runtime
                and key_obj.credential_type == "restricted_runtime"
            )
        ):
            return None
        return key_obj

    def get_active_by_user(
        self,
        db: Session,
        *,
        username: str,
        skip: int = 0,
        limit: int = 100,
        account_id: Optional[str] = None,
    ) -> List[ApiKey]:
        """Get active API keys for a user."""
        query = (
            db.query(ApiKey)
            .join(User, ApiKey.user_id == User.id)
            .filter(User.username == username, ApiKey.is_active.is_(True))
        )
        # Human key administration must use the CI lifecycle seam for CI keys.
        query = self._legacy_only(query)
        if account_id:
            query = query.filter(User.account_id == account_id)
        return query.offset(skip).limit(limit).all()

    def mark_connected(
        self, db: Session, *, account_id: Any, key_id: Any
    ) -> datetime | None:
        """Touch an active account key at most once per minute. Caller owns commit."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        # Lock only a stale row. A concurrent touch or lifecycle change wins
        # immediately over telemetry, even across processes.
        eligible = (
            select(ApiKey.id)
            .where(
                ApiKey.id == key_id,
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                or_(
                    ApiKey.last_used_at.is_(None),
                    ApiKey.last_used_at < now - _USAGE_INTERVAL,
                ),
            )
            .with_for_update(key_share=True, skip_locked=True)
            .correlate(None)
            .scalar_subquery()
        )
        return db.scalar(
            update(ApiKey)
            .where(ApiKey.id == eligible)
            .values(last_used_at=now)
            .returning(ApiKey.last_used_at)
            .execution_options(synchronize_session=False)
        )

    def record_usage(
        self, db: Session, key: ApiKey, *, require_commit: bool = False
    ) -> None:
        """Record usage without committing or flushing caller work.

        With require_commit, closing the session without a commit must
        discard this observation. Managed credentials depend on that
        distinction to keep pending setup available.
        """
        last = key.last_used_at
        if isinstance(last, datetime):
            if last.tzinfo is not None:
                last = last.astimezone(timezone.utc).replace(tzinfo=None)
            if (
                last
                >= datetime.now(timezone.utc).replace(tzinfo=None) - _USAGE_INTERVAL
            ):
                return

        bind = db.connection() if require_commit else db.get_bind()
        if isinstance(bind, Connection):
            # External transactions retain their connection. Join them with
            # a savepoint so a failed observation cannot abort caller work.
            stamp = self._persist_usage(bind, key.account_id, key.id)
            if stamp is not None:
                attributes.set_committed_value(key, "last_used_at", stamp)
        elif isinstance(bind, Engine):
            # Never check out a second pooled connection while holding one.
            # Read-only requests often close without committing.
            if not event.contains(db, "after_transaction_end", self._flush_usage):
                event.listen(db, "after_transaction_end", self._flush_usage)
            db.info.setdefault(_USAGE_QUEUE, set()).add((bind, key.account_id, key.id))

    def _flush_usage(self, db: Session, transaction: SessionTransaction) -> None:
        """Drain once after the outer transaction releases its connection."""
        if transaction.parent is None:
            for bind, account_id, key_id in db.info.pop(_USAGE_QUEUE, ()):
                self._persist_usage(bind, account_id, key_id)

    def _persist_usage(
        self, bind: Engine | Connection, account_id: Any, key_id: Any
    ) -> datetime | None:
        """Isolate telemetry failures from successful authentication."""
        try:
            with (
                Session(bind=bind, join_transaction_mode="create_savepoint") as usage,
                usage.begin(),
            ):
                return self.mark_connected(usage, account_id=account_id, key_id=key_id)
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Could not record API key usage: %s", type(exc).__name__)
            return None

    def update_last_used(self, db: Session, *, key_id: Any) -> Optional[ApiKey]:
        """Record use of an already authenticated key identified by ID."""
        key_obj = db.get(ApiKey, key_id)
        if key_obj:
            self.record_usage(db, key_obj, require_commit=True)
        return key_obj

    def deactivate(self, db: Session, *, key_id: Any) -> Optional[ApiKey]:
        """Deactivate an API key.

        Args:
            db: Database session
            key_id: ID of the key to deactivate

        Returns:
            Deactivated API key if found
        """
        # Convert string ID to UUID if needed
        key_obj = db.query(ApiKey).filter(ApiKey.id == key_id).first()
        if key_obj:
            key_obj.is_active = False
            db.add(key_obj)
            db.commit()
            db.refresh(key_obj)
        return key_obj

    def deactivate_runtime_keys_for_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        commit: bool = True,
    ) -> List[ApiKey]:
        """Deactivate runtime-scoped API keys bound to one runtime session."""
        key_objs = (
            db.query(ApiKey)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                ApiKey.context_data.op("->>")("runtime_session_id")
                == str(runtime_session_id),
            )
            .all()
        )

        deactivated: List[ApiKey] = []
        for key_obj in key_objs:
            key_obj.is_active = False
            db.add(key_obj)
            deactivated.append(key_obj)

        if not deactivated:
            return deactivated

        if commit:
            db.commit()
            for key_obj in deactivated:
                db.refresh(key_obj)
        else:
            db.flush()
        return deactivated

    def agent_has_unbound_key(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: Any,
        principal_id: Optional[str] = None,
    ) -> bool:
        """Whether an agent holds a working key that no session owns.

        Ending a session turns off only the keys issued for that session. Such
        a key keeps working afterwards, and its next call opens the session
        again.

        Args:
            db: Database session.
            account_id: Owning account.
            managed_agent_id: The agent the key must name.
            principal_id: The agent's durable identity, for older keys that
                name it instead of the agent.

        Returns:
            True when at least one active, unexpired key exists.
        """
        names = [
            ApiKey.context_data.op("->>")("managed_agent_id") == str(managed_agent_id)
        ]
        if principal_id:
            names.append(
                ApiKey.context_data[("runtime_principal", "id")].as_string()
                == principal_id
            )
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        return (
            db.query(ApiKey.id)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now_naive),
                ApiKey.context_data.op("->>")("runtime_session_id").is_(None),
                or_(*names),
            )
            .limit(1)
            .first()
            is not None
        )

    def deactivate_runtime_keys_for_principal(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_principal_type: str,
        runtime_principal_id: str,
        commit: bool = True,
    ) -> List[ApiKey]:
        """Deactivate runtime-scoped API keys bound to one durable principal.

        WARNING: several managed-agent registry entries can share one runtime
        principal (repeated onboards of the same local agent), so this sweeps
        EVERY sibling agent's keys — including durable credentials still in
        use. For agent lifecycle changes use
        ``deactivate_runtime_keys_for_managed_agent`` plus
        ``deactivate_unbound_runtime_keys_for_principal`` instead.
        """
        key_objs = (
            db.query(ApiKey)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                ApiKey.context_data["runtime_principal"].op("->>")("type")
                == str(runtime_principal_type),
                ApiKey.context_data["runtime_principal"].op("->>")("id")
                == str(runtime_principal_id),
            )
            .all()
        )

        deactivated: List[ApiKey] = []
        for key_obj in key_objs:
            key_obj.is_active = False
            db.add(key_obj)
            deactivated.append(key_obj)

        if not deactivated:
            return deactivated

        if commit:
            db.commit()
            for key_obj in deactivated:
                db.refresh(key_obj)
        else:
            db.flush()
        return deactivated

    def deactivate_unbound_runtime_keys_for_principal(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_principal_type: str,
        runtime_principal_id: str,
        commit: bool = True,
    ) -> List[ApiKey]:
        """Deactivate principal-bound runtime keys with no managed-agent link.

        Several managed-agent registry entries can share one runtime principal
        (repeated onboards of the same local agent). Keys that carry a
        ``managed_agent_id`` must be revoked per agent via
        ``deactivate_runtime_keys_for_managed_agent``; revoking by principal
        alone would also kill sibling agents' durable credentials. This method
        only sweeps legacy keys that never recorded a managed-agent binding.
        """
        key_objs = (
            db.query(ApiKey)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                ApiKey.context_data["runtime_principal"].op("->>")("type")
                == str(runtime_principal_type),
                ApiKey.context_data["runtime_principal"].op("->>")("id")
                == str(runtime_principal_id),
                ApiKey.context_data.op("->>")("managed_agent_id").is_(None),
            )
            .all()
        )

        deactivated: List[ApiKey] = []
        for key_obj in key_objs:
            key_obj.is_active = False
            db.add(key_obj)
            deactivated.append(key_obj)

        if not deactivated:
            return deactivated

        if commit:
            db.commit()
            for key_obj in deactivated:
                db.refresh(key_obj)
        else:
            db.flush()
        return deactivated

    def ended_run_key_batch(
        self,
        db: Session,
        *,
        now: datetime,
        after_id: Optional[Any] = None,
        limit: int = 500,
        account_id: Optional[Any] = None,
    ) -> List[Tuple[Any, Any, str]]:
        """Active keys bound to a flow execution or runtime session that ended.

        Only keys whose ``context_data`` names a ``flow_execution_id`` or a
        ``runtime_session_id`` are considered; keys a person created by hand
        carry neither, and durable managed-agent credentials are excluded
        explicitly. Such a key is over when it has expired, or its execution
        is gone or has been terminal for longer than
        ``RUN_KEY_EXECUTION_FLUSH_GRACE``, or its runtime session is gone or
        ended more than ``RUN_KEY_SESSION_FLUSH_GRACE`` ago. The grace keeps
        the key usable for the post-run flush an adapter makes after the run
        ends. The key name is never used as evidence.

        Args:
            db: Database session.
            now: Current time, naive UTC.
            after_id: Keyset cursor: only ids greater than this.
            limit: Maximum keys returned.
            account_id: Restrict to one account.

        Returns:
            ``(key_id, account_id, reason)`` tuples ordered by key id, where
            reason is ``expired``, ``execution_ended`` or ``session_ended``.
        """
        from sqlalchemy import String, case, cast, exists

        from .flow_execution import CRUDFlowExecution

        execution_ref = ApiKey.context_data.op("->>")("flow_execution_id")
        session_ref = ApiKey.context_data.op("->>")("runtime_session_id")
        execution_cutoff = now - RUN_KEY_EXECUTION_FLUSH_GRACE
        session_cutoff = now - RUN_KEY_SESSION_FLUSH_GRACE
        live_execution = exists().where(
            cast(models.FlowExecution.id, String) == execution_ref,
            or_(
                models.FlowExecution.status.not_in(
                    sorted(CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES)
                ),
                models.FlowExecution.end_time >= execution_cutoff,
            ),
        )
        live_session = exists().where(
            cast(models.RuntimeSession.id, String) == session_ref,
            or_(
                models.RuntimeSession.ended_at.is_(None),
                models.RuntimeSession.ended_at >= session_cutoff,
            ),
        )
        expired = and_(ApiKey.expires_at.is_not(None), ApiKey.expires_at < now)
        execution_ended = and_(execution_ref.is_not(None), ~live_execution)
        session_ended = and_(session_ref.is_not(None), ~live_session)
        reason = case(
            (expired, "expired"),
            (execution_ended, "execution_ended"),
            else_="session_ended",
        )
        query = (
            db.query(ApiKey.id, ApiKey.account_id, reason)
            .filter(
                ApiKey.is_active.is_(True),
                or_(execution_ref.is_not(None), session_ref.is_not(None)),
                or_(
                    ApiKey.context_data.op("->>")("credential_kind").is_(None),
                    ApiKey.context_data.op("->>")("credential_kind")
                    != "managed_agent_durable",
                ),
                or_(expired, execution_ended, session_ended),
            )
            .order_by(ApiKey.id)
        )
        if after_id is not None:
            query = query.filter(ApiKey.id > after_id)
        if account_id is not None:
            query = query.filter(ApiKey.account_id == account_id)
        return [tuple(row) for row in query.limit(limit).all()]

    def deactivate_ids(
        self, db: Session, *, account_id: Any, key_ids: List[Any]
    ) -> int:
        """Deactivate the given keys that are still active; no commit.

        Returns:
            Number of keys deactivated.
        """
        if not key_ids:
            return 0
        count = (
            db.query(ApiKey)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.id.in_(key_ids),
                ApiKey.is_active.is_(True),
            )
            .update({ApiKey.is_active: False}, synchronize_session=False)
        )

        # Bulk updates bypass the ORM flush listener.
        clear_keys(db, key_ids, account_id=account_id)
        return count

    def deactivate_runtime_keys_for_flow_execution(
        self,
        db: Session,
        *,
        account_id: Any,
        execution_id: Any,
        attempt_id: Any = _ALL_ATTEMPTS,
        commit: bool = True,
    ) -> List[ApiKey]:
        """Deactivate runtime-scoped API keys bound to one flow execution."""
        query = db.query(ApiKey).filter(
            ApiKey.account_id == account_id,
            ApiKey.is_active.is_(True),
            ApiKey.context_data.op("->>")("flow_execution_id") == str(execution_id),
        )
        if attempt_id is not _ALL_ATTEMPTS:
            query = query.filter(
                ApiKey.context_data.op("->>")("runtime_attempt_id")
                == (str(attempt_id) if attempt_id is not None else None)
            )
        key_objs = query.all()

        deactivated: List[ApiKey] = []
        for key_obj in key_objs:
            key_obj.is_active = False
            db.add(key_obj)
            deactivated.append(key_obj)

        if not deactivated:
            return deactivated

        if commit:
            db.commit()
            for key_obj in deactivated:
                db.refresh(key_obj)
        else:
            db.flush()
        return deactivated

    def set_native_hook_lifecycle(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: str,
        action: str | None,
    ) -> None:
        """Record an operator's local-hook intent on this agent's own keys.

        Retain the instruction after registry removal. Independently revoked
        keys never acquire a release instruction. Flow keys never inherit it.
        The caller commits this together with the lifecycle change.
        """
        keys = db.scalars(
            select(ApiKey).where(
                ApiKey.account_id == account_id,
                ApiKey.context_data.op("->>")("managed_agent_id")
                == str(managed_agent_id),
            )
        ).all()
        for key in keys:
            context = dict(key.context_data or {})
            if context.get("flow_execution_id") or context.get(
                "shared_agent_owner_account_id"
            ):
                continue
            if not key.is_active and context.get("native_hook_lifecycle") not in (
                "suspended",
                "decommissioned",
                "removed",
                "block",
            ):
                continue
            if action is None:
                context.pop("native_hook_lifecycle", None)
            else:
                context["native_hook_lifecycle"] = action
            key.context_data = context
        db.flush()

    def delete_retired_keys_for_managed_agent(
        self, db: Session, *, account_id: Any, managed_agent_id: str
    ) -> int:
        """Delete the revoked keys of a removed agent that serve no purpose.

        Run after the agent's registry entry is removed and its keys were
        revoked. Every key bound to the agent is deleted, whichever device or
        enrollment minted it, except the keys that carry a
        ``native_hook_lifecycle`` instruction: those let a local hook that
        still holds the key learn the agent was removed and release instead
        of failing closed (see ``set_native_hook_lifecycle``). Flushes
        without committing.

        Args:
            db: Database session.
            account_id: Owning account id.
            managed_agent_id: The removed agent.

        Returns:
            Number of keys deleted.
        """
        keys = db.scalars(
            select(ApiKey).where(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(False),
                ApiKey.context_data.op("->>")("managed_agent_id")
                == str(managed_agent_id),
                ApiKey.context_data.op("->>")("native_hook_lifecycle").is_(None),
            )
        ).all()
        for key in keys:
            db.delete(key)
        db.flush()
        return len(keys)

    def deactivate_runtime_keys_for_managed_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: str,
        commit: bool = True,
    ) -> List[ApiKey]:
        """Deactivate runtime-scoped API keys bound to one managed agent."""
        key_objs = (
            db.query(ApiKey)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(True),
                ApiKey.context_data.op("->>")("managed_agent_id")
                == str(managed_agent_id),
            )
            .all()
        )

        deactivated: List[ApiKey] = []
        for key_obj in key_objs:
            key_obj.is_active = False
            db.add(key_obj)
            deactivated.append(key_obj)

        if not deactivated:
            return deactivated

        if commit:
            db.commit()
            for key_obj in deactivated:
                db.refresh(key_obj)
        else:
            db.flush()
        return deactivated

    def reactivate_runtime_keys_for_managed_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: str,
        commit: bool = True,
    ) -> List[ApiKey]:
        """Reactivate runtime keys a past suspension deactivated.

        Pausing an agent is a lifecycle flag today (every auth path rejects
        non-active agents on every request), so nothing needs restoring for
        agents paused by current code. This heals agents that were suspended
        by the older revoke-on-suspend behavior, whose durable gateway
        credential stayed ``is_active = False`` forever because resume had no
        inverse.

        Deliberately narrow so it can never resurrect a credential an
        operator killed on purpose:

        - only keys bound to this managed agent (never principal-wide sweeps,
          which would touch sibling agents' credentials),
        - never a key whose ``ManagedAgentCredential`` row is ``revoked``,
        - never an expired key.

        Args:
            db: Database session.
            account_id: Account that owns the keys.
            managed_agent_id: Managed agent whose keys are being restored.
            commit: Commit the transaction when True.

        Returns:
            The API keys that were reactivated.
        """
        # ``expires_at`` is a naive column holding UTC (see ApiKey.is_expired),
        # so the cutoff is computed here rather than with func.now(), which
        # would compare a timestamptz against a naive column.
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        key_objs = (
            db.query(ApiKey)
            .outerjoin(
                ManagedAgentCredential,
                ManagedAgentCredential.api_key_id == ApiKey.id,
            )
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.is_active.is_(False),
                ApiKey.credential_type == "legacy",
                ApiKey.context_data.op("->>")("managed_agent_id")
                == str(managed_agent_id),
                or_(
                    ManagedAgentCredential.id.is_(None),
                    ManagedAgentCredential.status != "revoked",
                ),
                or_(
                    ApiKey.expires_at.is_(None),
                    ApiKey.expires_at > now_naive,
                ),
            )
            .all()
        )

        reactivated: List[ApiKey] = []
        skipped_expired = 0
        for key_obj in key_objs:
            # Belt and braces: the SQL filter above does the real work, this
            # catches a row that expired between the query and this loop.
            if key_obj.is_expired:
                skipped_expired += 1
                continue
            key_obj.is_active = True
            db.add(key_obj)
            reactivated.append(key_obj)

        if not reactivated:
            logger.info(
                "No runtime keys reactivated for managed agent %s "
                "(candidates=%d, skipped_expired=%d)",
                managed_agent_id,
                len(key_objs),
                skipped_expired,
            )
            return reactivated

        if commit:
            db.commit()
            for key_obj in reactivated:
                db.refresh(key_obj)
        else:
            db.flush()
        return reactivated

    def validate_key(
        self, db: Session, *, key: str, required_scopes: Optional[List[str]] = None
    ) -> Optional[ApiKey]:
        """Validate key and check if it has the required scopes.

        Args:
            db: Database session
            key: Key string to validate
            required_scopes: List of scopes that the key must have

        Returns:
            Valid API key if found and has required scopes, None otherwise
        """
        key_obj = self.get_by_key(db, key=key)

        # Key doesn't exist or is inactive
        if not key_obj or not key_obj.is_active:
            return None

        # Key is expired
        if key_obj.is_expired:
            return None

        # Check scopes if required
        if required_scopes:
            key_scopes = set(key_obj.scopes)
            if not all(scope in key_scopes for scope in required_scopes):
                return None

        # Update last used timestamp
        self.record_usage(db, key_obj)

        return key_obj

    def get_by_user(
        self, db: Session, *, username: str, account_id: Optional[str] = None
    ) -> List[ApiKey]:
        """Get all API keys for a user (including inactive)."""
        query = (
            db.query(ApiKey)
            .join(User, ApiKey.user_id == User.id)
            .filter(User.username == username)
        )
        # Human key administration must use the CI lifecycle seam for CI keys.
        query = self._legacy_only(query)
        if account_id:
            query = query.filter(User.account_id == account_id)
        return query.order_by(ApiKey.created_at.desc()).all()

    #: Columns ``page_by_user`` may sort by, keyed by their public name.
    PAGE_SORTS = ("name", "created", "expires")

    def _key_filter(
        self, db: Session, username: str, account_id: str | None, search: str | None
    ) -> tuple[Query[ApiKey], Any, Any]:
        """Apply the same ownership, search and retirement predicates to both reads."""
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        retired = or_(
            ApiKey.is_active.is_(False),
            ApiKey.expires_at <= now_naive,
        )
        # Spelled out rather than ``~retired``: NOT over a NULL expiry is NULL.
        usable = and_(
            ApiKey.is_active.is_(True),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now_naive),
        )
        base = (
            db.query(ApiKey)
            .join(User, ApiKey.user_id == User.id)
            .filter(User.username == username)
        )
        base = self._legacy_only(base)
        if account_id:
            base = base.filter(
                User.account_id == account_id, ApiKey.account_id == account_id
            )
        if search:
            escaped = (
                search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            base = base.filter(ApiKey.name.ilike(f"%{escaped}%", escape="\\"))
        return base, retired, usable

    def inventory_counts(
        self, db: Session, *, username: str, account_id: str, search: str, state: str
    ) -> dict[str, int]:
        """Count filtered and total keys without materializing the inventory."""
        base, retired, usable = self._key_filter(db, username, account_id, search)
        all_keys, _, _ = self._key_filter(db, username, account_id, None)
        if state != "all":
            base = base.filter(retired if state == "retired" else usable)
        return {"matched": base.count(), "total": all_keys.count()}

    def page_by_user(
        self,
        db: Session,
        *,
        username: str,
        limit: int,
        offset: int = 0,
        account_id: Optional[str] = None,
        search: Optional[str] = None,
        include_retired: bool = True,
        only_retired: bool = False,
        count: bool = True,
        sort: str = "created",
        descending: bool = True,
    ) -> Tuple[List[ApiKey], int, int]:
        """Read one page of a user's keys with the counts the list needs.

        Settings > API keys used to read every key (242 KB on a busy
        account) to show 25 of them (#1694).

        Args:
            db: Database session.
            username: Owner of the keys.
            limit: Page size.
            offset: Rows to skip.
            account_id: Optional account the owner must belong to.
            search: Case-insensitive substring of the key name.
            include_retired: Whether revoked and expired keys are listed.
            sort: One of ``PAGE_SORTS``.
            descending: Sort direction.

        Returns:
            The page, the number of rows matching the filters, and the number
            of retired keys matching the search (listed or not).

        Raises:
            ValueError: If ``sort`` is not one of ``PAGE_SORTS``.
        """
        if sort not in self.PAGE_SORTS:
            raise ValueError(f"Unsupported sort: {sort}")
        base, retired, usable = self._key_filter(db, username, account_id, search)
        listed = (
            base.filter(retired)
            if only_retired
            else base
            if include_retired
            else base.filter(usable)
        )
        if count:
            retired_count = int(
                base.filter(retired).with_entities(func.count(ApiKey.id)).scalar() or 0
            )
            total = int(listed.with_entities(func.count(ApiKey.id)).scalar() or 0)
        else:
            retired_count = total = 0
        if sort == "name":
            column: Any = func.lower(ApiKey.name)
        elif sort == "expires":
            column = ApiKey.expires_at
        else:
            column = ApiKey.created_at
        # Postgres sorts NULL as the largest value, which is what "Never
        # expires" means.
        order = column.desc() if descending else column.asc()
        rows = (
            listed.order_by(order, ApiKey.id.desc())
            .offset(max(0, offset))
            .limit(max(1, limit))
            .all()
        )
        return rows, total, retired_count

    def count_usable_by_user(
        self, db: Session, *, username: str, account_id: Optional[str] = None
    ) -> int:
        """Count a user's keys that still work: active and not past expiry.

        The console Overview shows this number; reading the full key list for
        it cost about two seconds on a busy account (#1694).

        Args:
            db: Database session.
            username: Owner of the keys.
            account_id: Optional account the owner must belong to.

        Returns:
            Number of usable keys.
        """
        # ``expires_at`` is naive UTC; compare against a naive UTC cutoff, not
        # func.now(), which depends on the session TimeZone.
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        query = (
            db.query(func.count(ApiKey.id))
            .join(User, ApiKey.user_id == User.id)
            .filter(User.username == username, ApiKey.is_active.is_(True))
            .filter(or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now_naive))
        )
        query = self._legacy_only(query)
        if account_id:
            query = query.filter(User.account_id == account_id)
        return int(query.scalar() or 0)

    def delete_for_owner(
        self, db: Session, *, key_id: Any, user_id: Any, account_id: Any
    ) -> bool:
        """Delete a personal key and let its database foreign keys cascade.

        Its fingerprint stays with the account, so that a key somebody still
        uses after this is noticed.
        """
        from .refused_credential import crud_refused_credential

        query = self._legacy_only(db.query(ApiKey)).filter(
            ApiKey.id == key_id,
            ApiKey.user_id == user_id,
            ApiKey.account_id == account_id,
        )
        key = query.one_or_none()
        if key is not None:
            crud_refused_credential.keep_deleted(db, key)
        return bool(query.delete(synchronize_session=False))

    def get_by_id_and_user(
        self,
        db: Session,
        *,
        key_id: Any,
        username: str,
        account_id: Optional[str] = None,
    ) -> Optional[ApiKey]:
        """Get API key by ID and username."""
        query = (
            db.query(ApiKey)
            .join(User, ApiKey.user_id == User.id)
            .filter(ApiKey.id == key_id, User.username == username)
        )
        # Human key administration must use the CI lifecycle seam for CI keys.
        query = self._legacy_only(query)
        if account_id:
            query = query.filter(User.account_id == account_id)
        return query.first()
