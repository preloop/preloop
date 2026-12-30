"""CRUD operations for RuntimeSession."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import (
    String,
    and_,
    case,
    false,
    cast,
    func,
    inspect,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Session, aliased

from preloop.models.crud.model_alias import usage_alias
from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow, ordinary_session_id
from preloop.models.gateway_usage import (
    AGENT_GATEWAY_INDEX_PREDICATE,
    AGENT_GATEWAY_PREDICATE,
    GATEWAY_USAGE_PURPOSES,
)
from .api_usage import (
    CRUDApiUsage,
    cache_split_columns,
    cache_split_from_row,
    gateway_action_condition,
    own_failure_condition,
)
from .base import CRUDBase
from .name_search import NameSearch
from .session_supervision import _owned_sessions

ApiUsage = models.ApiUsage
Flow = models.Flow
RuntimeSession = models.RuntimeSession

logger = logging.getLogger(__name__)

# Column presence for this bind. Summary fields and parent_session_id landed
# in later revisions; list/detail queries must not SELECT them against a
# not-yet-migrated schema.
_runtime_session_columns_cache: dict[int, frozenset[str]] = {}
_SUMMARY_COLUMN_NAMES = frozenset(
    {"summary", "summary_updated_at", "title", "title_request_count"}
)

# Preloop-internal model-gateway calls (session summarization/optimization,
# session-title generation, and replay-validation re-executions) are logged
# tagged via ``ApiUsage.meta_data->>'purpose'``. Real agent traffic has no
# ``purpose`` (NULL meta_data or a NULL ``purpose`` key). These internal calls
# must be excluded from a session's aggregated token/cost/request metrics so the
# session reflects only the agent's own traffic, not Preloop's overhead.
# ``replay_validation`` runs additionally suppress session attribution at the
# gateway; its presence here is defense in depth so a mis-attributed replay row
# can never inflate the session it was validating.
INTERNAL_USAGE_PURPOSES = tuple(sorted(GATEWAY_USAGE_PURPOSES))

# Infix marking a runtime session row minted by the gateway's inactivity closer
# rather than by an agent-declared conversation id. A source id shaped
# ``<principal>:idle-<epoch>`` is the Nth generation of a signal-less agent's
# session; ``<principal>:<something-else>`` is keyed by a real session id the
# agent (or the client's X-Preloop-Session-Id) supplied. Keeping the two
# namespaces distinguishable is what lets provenance be reported honestly and
# stops the closer from ever matching a natively-keyed row.
IDLE_GENERATION_INFIX = ":idle-"

# Same window as the console's "active now" (MANAGED_AGENT_ACTIVE_WINDOW in
# crud/managed_agent.py, not imported to keep this module free of that one).
PRINCIPAL_ACTIVE_SESSION_WINDOW = timedelta(minutes=10)


def _exclude_internal_usage_condition():
    """Return a NULL-safe filter that excludes Preloop-internal usage rows.

    Rows are INCLUDED (treated as agent traffic) when ``meta_data`` is NULL or
    when its ``purpose`` key is NULL. Only rows whose ``purpose`` is explicitly
    one of :data:`INTERNAL_USAGE_PURPOSES` are EXCLUDED. The JSONB accessor
    ``ApiUsage.meta_data["purpose"].astext`` matches the style used elsewhere in
    the codebase (see ``crud/api_usage.py``).

    Returns:
        A SQLAlchemy boolean expression suitable for use in a WHERE/JOIN clause.
    """
    purpose_expr = ApiUsage.meta_data["purpose"].astext
    return or_(
        purpose_expr.is_(None),
        purpose_expr.notin_(INTERNAL_USAGE_PURPOSES),
    )


def _gateway_usage_base_query(
    db: Session,
    *,
    account_id: str,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    ai_model_id: Optional[str] = None,
):
    """Build the shared gateway-usage query used for latest-per-session lookups."""
    query = db.query(ApiUsage).filter(
        ApiUsage.account_id == account_id,
        ApiUsage.action_type == "model_gateway",
        ApiUsage.runtime_session_id.isnot(None),
        # Never surface a Preloop-internal call as the session's latest model.
        _exclude_internal_usage_condition(),
    )
    if start_date is not None:
        query = query.filter(ApiUsage.timestamp >= start_date)
    if end_date is not None:
        query = query.filter(ApiUsage.timestamp < end_date)
    if ai_model_id is not None:
        query = query.filter(ApiUsage.ai_model_id == ai_model_id)
    return query


def _latest_gateway_usage_for_session(
    db: Session,
    *,
    account_id: str,
    runtime_session_id: str,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    ai_model_id: Optional[str] = None,
):
    """Return the latest gateway usage row for one runtime session."""
    return (
        _gateway_usage_base_query(
            db,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
        )
        .filter(ApiUsage.runtime_session_id == runtime_session_id)
        .with_entities(
            usage_alias(db, account_id).label("latest_model_alias"),
            ApiUsage.provider_name.label("latest_provider_name"),
            ApiUsage.timestamp.label("last_request_at"),
        )
        .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
        .first()
    )


def _latest_gateway_usage_for_sessions(
    db: Session,
    *,
    account_id: str,
    runtime_session_ids: list[str],
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    ai_model_id: Optional[str] = None,
) -> dict[str, Any]:
    """Return the latest gateway usage row for many runtime sessions."""
    if not runtime_session_ids:
        return {}

    rows = (
        _gateway_usage_base_query(
            db,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
        )
        .filter(ApiUsage.runtime_session_id.in_(runtime_session_ids))
        .with_entities(
            ApiUsage.runtime_session_id,
            usage_alias(db, account_id).label("model_alias"),
            ApiUsage.provider_name,
            ApiUsage.timestamp,
        )
        .distinct(ApiUsage.runtime_session_id)
        .order_by(
            ApiUsage.runtime_session_id.asc(),
            ApiUsage.timestamp.desc(),
            ApiUsage.id.desc(),
        )
        .all()
    )

    latest_by_session: dict[str, Any] = {}
    for row in rows:
        session_id = str(row.runtime_session_id)
        if session_id in latest_by_session:
            continue
        latest_by_session[session_id] = row
    return latest_by_session


def _is_uuid(value: Optional[str]) -> bool:
    """Return True when ``value`` parses as a UUID (a flow execution id)."""
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True


class SpawnAliasConflictError(ValueError):
    """A resumed session cannot rename its write-once alias to avoid a clash."""


# Recent-usage windows the session list ranking tries before reading the
# whole usage history (#1584).
_RANKING_WINDOWS = (timedelta(days=1), timedelta(days=7))
# Pages ending past this row skip the windows: they rarely fit one.
_RANKING_WINDOW_MAX_ROWS = 200
# A window with more candidate sessions than this (or more recently active
# sessions without a recent request, which need their own usage lookup) is
# handed to the next window or the full ranking rather than materialized.
_RANKING_WINDOW_MAX_CANDIDATES = 5000
_RANKING_WINDOW_MAX_UNRESOLVED = 500
# Small eligible lists are cheaper to rank through session-index probes.
_RANKING_SMALL_SESSION_LIMIT = 500


def _private_aliases(
    db: Session,
    account_id: Any,
    target_id: Any = None,
    *,
    target_ids: Optional[Sequence[Any]] = None,
) -> list[Any]:
    """Apply the authenticated owner restriction before legacy list paging."""
    from .agent_settings import private_aliases

    return [
        ~RuntimeSession.id.in_(query)
        for query in private_aliases(
            db, account_id, target_id=target_id, target_ids=target_ids
        )
    ]


def _source_id(account_id: Any, kind: str, identity: str) -> Any:
    """Name the one session a unique source identifies, for a targeted check."""
    source = aliased(RuntimeSession)
    return (
        select(source.id)
        .where(
            source.account_id == account_id,
            source.session_source_type == kind,
            source.session_source_id == identity,
        )
        .correlate(None)
        .scalar_subquery()
    )


class CRUDRuntimeSession(CRUDBase[RuntimeSession]):
    """CRUD helpers for shared runtime session identities."""

    ACTIVE_WINDOW = timedelta(minutes=10)

    def get(
        self, db: Session, id: Any, *, account_id: Optional[str] = None
    ) -> Optional[RuntimeSession]:
        """Apply the same exclusion to internal and account-scoped reads."""
        if account_id is None:
            account_id = (
                db.query(self.model.account_id).filter(self.model.id == id).scalar()
            )
            if account_id is None:
                return None
        return self.get_account_session(
            db, account_id=account_id, runtime_session_id=id
        )

    def owner_user_id_for(
        self, db: Session, *, account_id: Any, session_id: Any
    ) -> tuple[bool, Optional[uuid.UUID]]:
        """Whether a session exists in the account, and whose it is.

        A session belongs to the owner of the managed agent it ran as, found
        the way ``session_managed_agent`` finds it: the session's own source,
        then its runtime principal, ignoring a ``:suffix`` on the id. A
        principal of type ``managed_agent`` names the agent by id.

        Args:
            db: Database session.
            account_id: Account the session must belong to.
            session_id: Session id; a malformed id reads as missing.

        Returns:
            ``(exists, owner_user_id)``; the owner is None when no managed
            agent with an owner claims the session.
        """
        try:
            session_uuid = uuid.UUID(str(session_id))
        except ValueError:
            return False, None
        owners = self.owner_user_ids_for(
            db, account_id=account_id, session_ids=[session_uuid]
        )
        if str(session_uuid) not in owners:
            return False, None
        return True, owners[str(session_uuid)]

    def owner_user_ids_for(
        self, db: Session, *, account_id: Any, session_ids: Iterable[Any]
    ) -> dict[str, Optional[uuid.UUID]]:
        """Owners of many sessions at once, resolved as ``owner_user_id_for``.

        Load the sessions in one query and their candidate owners in another.

        Args:
            db: Database session.
            account_id: Account the sessions must belong to.
            session_ids: Session ids; malformed ids are skipped.

        Returns:
            Owner (or None) by session id string, for the sessions that
            exist in the account.
        """
        uuids: list[uuid.UUID] = []
        for value in session_ids:
            try:
                uuids.append(uuid.UUID(str(value)))
            except ValueError:
                continue
        if not uuids:
            return {}
        rows = (
            db.query(
                RuntimeSession.id,
                RuntimeSession.session_source_type,
                RuntimeSession.session_source_id,
                RuntimeSession.runtime_principal_type,
                RuntimeSession.runtime_principal_id,
            )
            .filter(
                ordinary_session_id(
                    RuntimeSession.id,
                    account_id,
                    # Almost every call names one session.
                    target_id=uuids[0] if len(set(uuids)) == 1 else None,
                ),
                RuntimeSession.id.in_(set(uuids)),
                RuntimeSession.account_id == account_id,
            )
            .all()
        )
        # Read both identity forms together. A family can contain hundreds of
        # unique source ids even when all sessions have the same principal.
        sources: set[tuple[str, str]] = set()
        direct_ids: dict[str, uuid.UUID] = {}
        for _, source_type, source_id, principal_type, principal_id in rows:
            for kind, identity in (
                (source_type, source_id),
                (principal_type, principal_id),
            ):
                if not kind or not identity:
                    continue
                sources.add((kind, identity.split(":", 1)[0]))
                if kind == "managed_agent" and _is_uuid(identity):
                    direct_ids[identity] = uuid.UUID(identity)

        agent = models.ManagedAgent
        # Match get_by_source's lifecycle and recency order for legacy siblings.
        rank = case(
            (agent.lifecycle_state == "active", 0),
            (agent.lifecycle_state == "suspended", 1),
            (agent.lifecycle_state == "decommissioned", 2),
            else_=99,
        )
        candidates = (
            db.query(
                agent.id,
                agent.session_source_type,
                agent.session_source_id,
                agent.owner_user_id,
            )
            .filter(
                agent.account_id == account_id,
                or_(
                    agent.id.in_(list(direct_ids.values())),
                    tuple_(agent.session_source_type, agent.session_source_id).in_(
                        sources
                    ),
                ),
            )
            .order_by(rank, agent.created_at.desc(), agent.id.desc())
            .all()
        )
        by_id = {row.id: row for row in candidates}
        by_source: dict[tuple[str, str], Any] = {}
        for candidate in candidates:
            by_source.setdefault(
                (candidate.session_source_type, candidate.session_source_id), candidate
            )

        owners: dict[str, Optional[uuid.UUID]] = {}
        for row_id, source_type, source_id, principal_type, principal_id in rows:
            owner = None
            for kind, identity in (
                (source_type, source_id),
                (principal_type, principal_id),
            ):
                if not kind or not identity:
                    continue
                match = None
                if kind == "managed_agent" and identity in direct_ids:
                    match = by_id.get(direct_ids[identity])
                if match is None:
                    match = by_source.get((kind, identity.split(":", 1)[0]))
                if match is not None:
                    owner = match.owner_user_id
                    break
            owners[str(row_id)] = owner
        return owners

    def lock_active_note_target(
        self, db: Session, *, account_id: Any, runtime_session_id: Any
    ) -> Optional[RuntimeSession]:
        """Serialize delivery with session termination, using account scope."""
        return (
            db.query(self.model)
            .filter(
                self.model.id == runtime_session_id,
                self.model.account_id == account_id,
                ordinary_session_id(
                    self.model.id, account_id, target_id=runtime_session_id
                ),
                self.model.ended_at.is_(None),
            )
            .with_for_update()
            .first()
        )

    def lock_ended_sessions_with_pending_notes(
        self, db: Session, *, limit: int = 100
    ) -> List[RuntimeSession]:
        """Lock a bounded batch of authoritatively ended note targets.

        Row locks serialize reconciliation with a harness reopening the same
        session. SKIP LOCKED lets API replicas divide work without waiting.
        Account equality prevents malformed cross-account note references
        from participating in reconciliation.
        """
        note = models.AgentControlCommand
        pending_note = (
            db.query(note.id)
            .filter(
                note.account_id == self.model.account_id,
                note.runtime_session_id == self.model.id,
                note.kind == "note",
                note.status.in_(["pending", "claimed"]),
            )
            .exists()
        )
        return (
            db.query(self.model)
            .filter(
                ordinary_session_id(self.model.id, None),
                self.model.ended_at.isnot(None),
                pending_note,
            )
            .order_by(self.model.ended_at, self.model.id)
            .limit(max(1, limit))
            .with_for_update(skip_locked=True)
            .all()
        )

    def get_by_source(
        self,
        db: Session,
        *,
        account_id: Any,
        session_source_type: str,
        session_source_id: str,
        for_execution: bool = False,
        for_upsert: bool = False,
    ) -> Optional[RuntimeSession]:
        """Resolve a shared source, or the execution worker's own runtime.

        Raises:
            ValueError: An upsert targets an existing, unavailable session.
        """
        source = (
            self.model.account_id == account_id,
            self.model.session_source_type == session_source_type,
            self.model.session_source_id == session_source_id,
        )
        if for_execution:
            return db.query(self.model).filter(*source).first()
        visible = ordinary_session_id(
            self.model.id,
            account_id,
            target_id=_source_id(account_id, session_source_type, session_source_id),
        )
        if not for_upsert:
            return db.query(self.model).filter(*source, visible).first()

        # Check occupancy and visibility in one snapshot. A separate existence
        # check can mistake a concurrent insert for a hidden session and prevent
        # the caller's unique-constraint retry. The marker keeps a hidden
        # match distinct from no result without loading the protected row.
        occupied = select(self.model.id).where(*source).subquery()
        row = db.execute(
            select(self.model, literal(True))
            .select_from(occupied)
            .outerjoin(self.model, and_(self.model.id == occupied.c.id, visible))
        ).one_or_none()
        if row is None:
            return None
        session: RuntimeSession | None = row[0]
        if session is None:
            raise ValueError("Runtime source unavailable")
        return session

    def client_source(
        self, db: Session, *, account_id: str, kind: str, identity: str
    ) -> tuple[str | None, bool]:
        """Return the public id or whether the adapter may create a missing key."""
        row = db.execute(
            select(
                self.model.id,
                ordinary_session_id(
                    self.model.id,
                    account_id,
                    target_id=_source_id(account_id, kind, identity),
                ),
            ).where(
                self.model.account_id == account_id,
                self.model.session_source_type == kind,
                self.model.session_source_id == identity,
            )
        ).one_or_none()
        if row is None:
            return None, True
        return (str(row[0]) if row[1] else None), False

    def ordinary_id(self, db: Session, account_id: str, session_id: uuid.UUID) -> bool:
        """Check an adapter's binding independently of any human reader."""
        return (
            db.scalar(
                select(self.model.id).where(
                    self.model.account_id == account_id,
                    ordinary_session_id(
                        self.model.id, account_id, target_id=session_id
                    ),
                )
            )
            is not None
        )

    def ordinary_source(
        self, db: Session, account_id: Any, kind: str | None, identity: str | None
    ) -> bool:
        """Check execution provenance before creating a new source generation."""
        if kind != "flow_execution":
            return True
        from .realtime_visibility import execution_scope

        try:
            run = uuid.UUID(str(identity)[:36])
        except ValueError:
            return False
        scope = execution_scope(db, run)
        return scope is not None and str(scope[0]) == str(account_id)

    def carrying_external_id(
        self, db: Session, *, account_id: Any, external: str
    ) -> list[RuntimeSession]:
        """Resolve bare and principal-prefixed harness identifiers."""
        escaped = external.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return (
            db.query(RuntimeSession)
            .filter(
                RuntimeSession.account_id == account_id,
                ordinary_session_id(RuntimeSession.id, account_id),
                or_(
                    RuntimeSession.session_source_id == external,
                    RuntimeSession.session_source_id.like(f"%:{escaped}", escape="\\"),
                ),
            )
            .order_by(RuntimeSession.started_at.desc())
            .limit(5)
            .all()
        )

    def list_for_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        parent_ids: list[uuid.UUID] | None,
        session_ids: list[uuid.UUID] | None,
        active_only: bool | None,
        since: datetime | None,
        agent_kind: str | None,
        cwd: str | None,
        alias: str | None,
        limit: int,
    ) -> tuple[list[RuntimeSession], int]:
        """Count and page the same visible session set for the agent tool."""
        query = db.query(RuntimeSession).filter(
            RuntimeSession.account_id == account_id,
            ordinary_session_id(RuntimeSession.id, account_id),
        )
        if parent_ids is not None:
            query = query.filter(RuntimeSession.parent_session_id.in_(parent_ids))
        if active_only is None or active_only:
            query = query.filter(RuntimeSession.ended_at.is_(None))
        if since is not None:
            query = query.filter(RuntimeSession.started_at >= since)
        if agent_kind:
            query = query.filter(
                RuntimeSession.session_source_type == agent_kind.strip()
            )
        if cwd:
            escaped = cwd.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            query = query.filter(RuntimeSession.cwd.like(f"{escaped}%", escape="\\"))
        if alias:
            query = query.filter(RuntimeSession.alias == alias)
        if session_ids is not None:
            query = query.filter(RuntimeSession.id.in_(session_ids))
        total = query.count()
        return query.order_by(RuntimeSession.started_at.desc()).limit(
            limit
        ).all(), total

    def get_open_by_source_id(
        self,
        db: Session,
        *,
        account_id: Any,
        session_source_id: str,
    ) -> Optional[RuntimeSession]:
        """Return the newest open session in the account with this native id.

        Used to scope live progress that a runtime plugin reports by native
        session id (for example a Codex thread id) to its runtime session.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                ordinary_session_id(self.model.id, account_id),
                self.model.session_source_id == session_source_id,
                self.model.ended_at.is_(None),
            )
            .order_by(self.model.started_at.desc())
            .first()
        )

    def get_latest_idle_generation(
        self,
        db: Session,
        *,
        account_id: Any,
        session_source_type: str,
        session_source_id: str,
    ) -> Optional[RuntimeSession]:
        """Return the newest generation of one source-keyed runtime session.

        Sources that put no session id on the wire (Gemini CLI, Hermes,
        OpenClaw's Anthropic transport) can only be bounded by an idle window.
        When one goes idle, the gateway closes the row and rolls to a fresh
        generation whose source id is ``<base>:idle-<timestamp>`` — the row
        itself is preserved, so the session's history is never rewritten. This
        returns the generation that traffic should currently land on: the
        newest of the base row and its ``:idle-`` descendants.

        The ``:idle-`` infix is what keeps this unambiguous. Rows suffixed with
        an agent's *native* conversation id (``<base>:<uuid>``) are resolved by
        exact source key and are deliberately NOT matched here.

        Args:
            db: Database session.
            account_id: Owning account.
            session_source_type: Runtime principal type (e.g. ``gemini_cli``).
            session_source_id: The BASE source id, without any generation
                suffix.

        Returns:
            The newest matching runtime session, or ``None`` when the principal
            has no session row yet.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.session_source_type == session_source_type,
                or_(
                    self.model.session_source_id == session_source_id,
                    self.model.session_source_id.startswith(
                        f"{session_source_id}{IDLE_GENERATION_INFIX}"
                    ),
                ),
            )
            .order_by(
                self.model.started_at.desc(),
                self.model.id.desc(),
            )
            .first()
        )

    def touch_activity(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        observed_at: datetime,
        min_update_interval: Optional[timedelta] = None,
        commit: bool = False,
    ) -> Optional[RuntimeSession]:
        """Update last activity for one runtime session."""
        db_obj = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.id == runtime_session_id,
            )
            .first()
        )
        if db_obj is None:
            return None
        if min_update_interval is not None and db_obj.last_activity_at is not None:
            last_activity_at = db_obj.last_activity_at
            normalized_observed_at = observed_at
            if last_activity_at.tzinfo is None and normalized_observed_at.tzinfo:
                normalized_observed_at = normalized_observed_at.replace(tzinfo=None)
            elif last_activity_at.tzinfo and normalized_observed_at.tzinfo is None:
                last_activity_at = last_activity_at.replace(tzinfo=None)

            elapsed = normalized_observed_at - last_activity_at
            if elapsed <= timedelta(0) or elapsed < min_update_interval:
                return db_obj
        db_obj.last_activity_at = observed_at
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def update_operator_state(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_session_id: str,
        ended_at: Optional[datetime] = None,
        commit: bool = True,
    ) -> Optional[RuntimeSession]:
        """Update operator-managed lifecycle state for one runtime session."""
        db_obj = self.get_account_session(
            db, account_id=account_id, runtime_session_id=runtime_session_id
        )
        if db_obj is None:
            return None
        if ended_at is not None:
            db_obj.ended_at = ended_at
            db_obj.last_activity_at = ended_at
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def end_for_execution(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        execution_id: uuid.UUID | str,
        ended_at: datetime,
    ) -> bool:
        """Close a recovered execution's session independently of read visibility.

        Args:
            db: Recovery transaction, committed by the caller.
            account_id: Account owning the execution.
            execution_id: Source of the canonical runtime session.
            ended_at: Time of the terminal transition.

        Returns:
            Whether this call closed an open session.
        """
        from preloop.services.event_webhooks.emitters import emit_session_ended

        # A source id is text, not a foreign key. Check both accounts in the
        # same update, without applying the human resource predicate.
        run = models.FlowExecution
        owned = (
            select(run.id)
            .join(models.Flow, models.Flow.id == run.flow_id)
            .where(run.id == execution_id, models.Flow.account_id == account_id)
            .exists()
        )
        session = db.scalars(
            update(self.model)
            .where(
                owned,
                self.model.account_id == account_id,
                self.model.session_source_type == "flow_execution",
                self.model.session_source_id == str(execution_id),
                self.model.ended_at.is_(None),
            )
            .values(ended_at=ended_at, last_activity_at=ended_at)
            .returning(self.model)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if session is None:
            return False
        emit_session_ended(db, session, reason="execution_finished")
        return True

    def mark_ended_by_hook(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        ended_at: datetime,
        commit: bool = True,
    ) -> tuple[Optional[RuntimeSession], bool]:
        """Stamp ``ended_at`` from a SessionEnd hook, at most once.

        One conditional ``UPDATE ... WHERE ended_at IS NULL``, so concurrent
        SessionEnd hooks cannot both stamp it: an ended session keeps its
        first ``ended_at`` and is never re-opened here.

        Args:
            db: Database session.
            account_id: Owning account.
            runtime_session_id: Session to end.
            ended_at: Server receive time of the hook.
            commit: Commit when True, flush otherwise.

        Returns:
            The session (None when absent) and whether this call ended it.
        """
        ended = db.execute(
            update(self.model)
            .where(
                self.model.account_id == account_id,
                ordinary_session_id(
                    self.model.id, account_id, target_id=runtime_session_id
                ),
                self.model.id == runtime_session_id,
                self.model.ended_at.is_(None),
            )
            .values(ended_at=ended_at, last_activity_at=ended_at, turn_state="ended")
            .returning(self.model.id)
            .execution_options(synchronize_session=False)
        ).first()
        if commit:
            db.commit()
        else:
            db.flush()
        db_obj = self.get_account_session(
            db, account_id=str(account_id), runtime_session_id=str(runtime_session_id)
        )
        if db_obj is not None and ended is not None:
            db.refresh(db_obj)
        return db_obj, ended is not None

    def reopen_for_managed_agent(
        self,
        db: Session,
        *,
        account_id: str,
        session_source_type: str,
        session_source_id: str,
        commit: bool = True,
    ) -> Optional[RuntimeSession]:
        """Reopen the identity session of a resumed managed agent.

        A previous release stamped ``ended_at`` when an agent was suspended
        and never cleared it, so session-bound runtime keys kept failing after
        resume. Reopening is a no-op when no session exists or the session is
        already open.

        Args:
            db: Database session.
            account_id: Account that owns the session.
            session_source_type: Durable principal type of the agent.
            session_source_id: Durable principal id of the agent.
            commit: Commit the transaction when True.

        Returns:
            The reopened session, or None when there is nothing to reopen.
        """
        db_obj = self.get_by_source(
            db,
            account_id=account_id,
            session_source_type=session_source_type,
            session_source_id=session_source_id,
        )
        if db_obj is None:
            logger.info(
                "No runtime session to reopen for %s/%s (account %s)",
                session_source_type,
                session_source_id,
                account_id,
            )
            return None
        if db_obj.ended_at is None:
            # Already open: resuming an agent that was never session-ended.
            return db_obj
        now = datetime.now(UTC)
        db_obj.ended_at = None
        from .runtime_session_turn_state import reset_turn

        reset_turn(db_obj)
        # started_at is NOT NULL, so it is left alone: reopening continues the
        # original session rather than pretending it began now.
        db_obj.last_activity_at = now
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def fold_into(
        self,
        db: Session,
        *,
        account_id: Any,
        source_session_id: Any,
        target_session_id: Any,
    ) -> bool:
        """Move one session's timeline onto another and delete the source.

        Used when two rows turn out to record one conversation, for example a
        hook that registered a runner-hosted harness session before the
        server learned the harness id (#1482). Timeline rows (activities,
        approvals, operator notes and commands, usage, artifacts, agent and
        desktop links) and lineage children are re-pointed to the target;
        derived rows that cascade (search documents, optimisation results)
        are rebuilt for the target and go with the source. Both rows must
        belong to ``account_id``. Flushes; the caller commits.

        Returns:
            True when the source existed and was folded.
        """
        if source_session_id == target_session_id:
            return False
        rows = (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                ordinary_session_id(self.model.id, account_id),
                self.model.id.in_([source_session_id, target_session_id]),
            )
            .all()
        )
        by_id = {row.id: row for row in rows}
        source = by_id.get(source_session_id)
        target = by_id.get(target_session_id)
        if source is None or target is None:
            return False
        repoint = (
            models.RuntimeSessionActivity,
            models.ApprovalRequest,
            models.AgentControlCommand,
            models.ApiUsage,
            models.RuntimeSessionArtifact,
            models.ManagedAgent,
            models.DesktopView,
        )
        for model in repoint:
            column = getattr(model, "runtime_session_id", None)
            if column is None:
                continue
            db.query(model).filter(column == source.id).update(
                {column: target.id}, synchronize_session=False
            )
        db.query(self.model).filter(
            self.model.account_id == account_id,
            ordinary_session_id(self.model.id, account_id),
            self.model.parent_session_id == source.id,
            self.model.id != target.id,
        ).update({self.model.parent_session_id: target.id}, synchronize_session=False)
        if target.parent_session_id == source.id:
            target.parent_session_id = None
        if source.last_activity_at and (
            target.last_activity_at is None
            or source.last_activity_at > target.last_activity_at
        ):
            target.last_activity_at = source.last_activity_at
        db.add(target)
        db.flush()
        db.delete(source)
        db.flush()
        return True

    def recent_directories(
        self,
        db: Session,
        *,
        account_id: Any,
        principal_type: str,
        principal_id: str,
    ) -> list[str]:
        """Recent observed project directories for this account's agent only."""
        rows = (
            db.query(self.model.start_directory, self.model.cwd)
            .filter(
                self.model.account_id == account_id,
                ordinary_session_id(self.model.id, account_id),
                self.model.runtime_principal_type == principal_type,
                (self.model.runtime_principal_id == principal_id)
                | self.model.runtime_principal_id.startswith(
                    principal_id + ":", autoescape=True
                ),
            )
            .order_by(self.model.last_activity_at.desc())
            .limit(50)
            .all()
        )
        return list(dict.fromkeys(start or cwd for start, cwd in rows if start or cwd))[
            :10
        ]

    def resolve_control_session(
        self,
        db: Session,
        **values: Any,
    ) -> RuntimeSession:
        """Race the session-start hook without losing the control transaction."""
        from sqlalchemy.exc import IntegrityError

        try:
            with db.begin_nested():
                return self.upsert_by_source(db, **values)
        except IntegrityError:
            session = self.get_by_source(
                db,
                account_id=values["account_id"],
                session_source_type=values["session_source_type"],
                session_source_id=values["session_source_id"],
            )
            if session is None:
                raise
            return session

    def record_control_turn(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        completed: bool = False,
    ) -> None:
        """Use sidecar turn bounds when hooks are absent; preserve approvals."""
        from .runtime_session_turn_state import apply_activity

        session = self.get_account_session(
            db, account_id=account_id, runtime_session_id=runtime_session_id
        )
        if session is None:
            return
        if completed:
            from preloop.models import models

            # One result may arrive while another accepted prompt is still
            # queued or executing on the same native conversation.
            outstanding = (
                db.query(models.AgentControlCommand.id)
                .filter(
                    models.AgentControlCommand.runtime_session_id == runtime_session_id,
                    or_(
                        models.AgentControlCommand.account_id == account_id,
                        models.AgentControlCommand.consuming_account_id == account_id,
                    ),
                    or_(
                        models.AgentControlCommand.expires_at > datetime.now(UTC),
                        and_(
                            models.AgentControlCommand.expires_at.is_(None),
                            models.AgentControlCommand.created_at
                            > datetime.now(UTC) - timedelta(minutes=10),
                        ),
                    ),
                    models.AgentControlCommand.kind == "command",
                    models.AgentControlCommand.status.in_(
                        ["pending", "delivered", "acked"]
                    ),
                    models.AgentControlCommand.envelope["_result"].is_(None),
                )
                .first()
            )
            if outstanding is not None:
                return
        if not completed:
            session.ended_at = None
        apply_activity(session, "turn_end" if completed else "user_prompt")
        db.add(session)
        db.flush()

    def record_start_directory(
        self,
        db: Session,
        *,
        session: RuntimeSession,
        cwd: Optional[str],
        control_owned: Optional[bool] = None,
    ) -> None:
        """Keep the launch directory while current cwd continues to change."""
        if cwd and not session.start_directory:
            session.start_directory = cwd[:1024]
        if cwd and not session.cwd:
            session.cwd = cwd[:1024]
        if control_owned is not None:
            session.control_owned = control_owned
        db.add(session)
        db.flush()

    def upsert_by_source(
        self,
        db: Session,
        *,
        account_id: Any,
        session_source_type: str,
        session_source_id: str,
        session_reference: Optional[str] = None,
        runtime_principal_type: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        runtime_principal_name: Optional[str] = None,
        started_at: Optional[datetime] = None,
        last_activity_at: Optional[datetime] = None,
        ended_at: Optional[datetime] = None,
        reopen_if_ended: bool = False,
        for_execution: bool = False,
        execution_flow_id: uuid.UUID | str | None = None,
        parent_session_id: Optional[Any] = None,
    ) -> RuntimeSession:
        """Create or update a runtime session keyed by source identity.

        Workers set ``for_execution`` and supply the selected ``execution_flow_id``
        for the canonical execution source. Other callers use ordinary visibility.

        ``parent_session_id`` is write-once: it is stored when the row is
        created, and on an existing row only fills a NULL. A harness reports
        lineage on the subagent's first turn, so a later request that claims a
        different parent for the same conversation is either a race or a lie,
        and either way the first answer is the one that was observed.
        """
        if for_execution:
            from preloop.models.crud import crud_flow_execution

            try:
                execution_id = uuid.UUID(session_source_id)
            except ValueError as exc:
                raise ValueError("Runtime source unavailable") from exc
            if (
                execution_flow_id is None
                or session_source_type != "flow_execution"
                or session_source_id != str(execution_id)
                or (runtime_principal_type, runtime_principal_id)
                not in {(None, None), ("flow_execution", session_source_id)}
                or not crud_flow_execution.lock_runtime_source(
                    db,
                    account_id=account_id,
                    flow_id=execution_flow_id,
                    execution_id=execution_id,
                )
            ):
                raise ValueError("Runtime source unavailable")
        elif not all(
            self.ordinary_source(db, account_id, kind, identity)
            for kind, identity in {
                (session_source_type, session_source_id),
                (runtime_principal_type, runtime_principal_id),
            }
        ):
            raise ValueError("Runtime source unavailable")
        if (
            parent_session_id is not None
            and self.get_account_session(
                db,
                account_id=account_id,
                runtime_session_id=parent_session_id,
            )
            is None
        ):
            raise ValueError("Runtime parent unavailable")
        db_obj = self.get_by_source(
            db,
            account_id=account_id,
            session_source_type=session_source_type,
            session_source_id=session_source_id,
            for_execution=for_execution,
            for_upsert=not for_execution,
        )
        if db_obj is None:
            is_account_first_session = (
                db.query(self.model.id)
                .filter(self.model.account_id == account_id)
                .first()
                is None
            )
            db_obj = RuntimeSession(
                account_id=account_id,
                session_source_type=session_source_type,
                session_source_id=session_source_id,
                session_reference=session_reference,
                runtime_principal_type=runtime_principal_type,
                runtime_principal_id=runtime_principal_id,
                runtime_principal_name=runtime_principal_name,
                # PostgreSQL now() is the transaction start, which can predate
                # the command that caused this session. Keep actual creation
                # time immutable when a resume later refreshes started_at.
                created_at=datetime.now(UTC),
                started_at=started_at or last_activity_at,
                last_activity_at=last_activity_at,
                ended_at=ended_at,
                parent_session_id=parent_session_id,
            )
            db.add(db_obj)
            db.flush()
            if session_source_type == "flow_execution":
                from .session_binding import bind_run

                bind_run(db, account_id, session_source_id)
            if is_account_first_session:
                # Every session-recording path funnels through this creation
                # branch, so it is the single chokepoint for the account's
                # first-session signal. The notification is an inert no-op
                # unless an EE plugin registered a hook (see
                # preloop.services.session_events); it never raises. Lazy
                # import keeps the models package importable standalone.
                try:
                    from preloop.services.session_events import (
                        notify_first_session_recorded,
                    )
                except ImportError:  # pragma: no cover - models-only contexts
                    pass
                else:
                    notify_first_session_recorded(
                        db,
                        account_id=account_id,
                        occurred_at=db_obj.started_at
                        or db_obj.last_activity_at
                        or datetime.now(UTC),
                    )
            return db_obj

        if session_reference is not None:
            db_obj.session_reference = session_reference
        if runtime_principal_type is not None:
            db_obj.runtime_principal_type = runtime_principal_type
        if runtime_principal_id is not None:
            db_obj.runtime_principal_id = runtime_principal_id
        if runtime_principal_name is not None:
            db_obj.runtime_principal_name = runtime_principal_name
        if parent_session_id is not None and db_obj.parent_session_id is None:
            db_obj.parent_session_id = parent_session_id
            if db_obj.alias:
                db_obj.alias_namespace = f"parent:{parent_session_id}"
        if reopen_if_ended and db_obj.ended_at is not None and ended_at is None:
            from .runtime_session_turn_state import reset_turn

            db_obj.ended_at = None
            reset_turn(db_obj)
            db_obj.started_at = started_at or last_activity_at
        elif started_at is not None and db_obj.started_at is None:
            db_obj.started_at = started_at
        if last_activity_at is not None:
            db_obj.last_activity_at = last_activity_at
        if ended_at is not None:
            db_obj.ended_at = ended_at

        db.add(db_obj)
        db.flush()
        return db_obj

    def lock_alias_account(self, db: Session, *, account_id: Any) -> None:
        """Serialize spawn alias assignment within an account until commit.

        The account identity is never changed here, so NO KEY UPDATE is
        enough: it stays exclusive against other holders of this lock and
        against FOR UPDATE, but lets concurrent child inserts (usage, audit,
        activity rows) take their foreign-key KEY SHARE without waiting.
        """
        from preloop.models.models.account import Account

        db.query(Account.id).filter(Account.id == account_id).with_for_update(
            key_share=True
        ).one()

    def assign_spawn_alias(
        self,
        db: Session,
        *,
        session: RuntimeSession,
        alias: Optional[str],
        principal_type: str,
        principal_id: str,
    ) -> None:
        """Fill a write-once alias, suffixing active clashes in its namespace.

        The caller holds lock_alias_account through the session commit.
        A parent groups workers across principals; otherwise the principal
        is the namespace. Ended sessions release their names.
        """
        if not session.alias and not alias:
            return
        query = db.query(self.model.alias).filter(
            self.model.account_id == session.account_id,
            self.model.ended_at.is_(None),
            self.model.id != session.id,
            self.model.alias.isnot(None),
        )
        if session.parent_session_id is not None:
            query = query.filter(
                self.model.parent_session_id == session.parent_session_id
            )
        else:
            prefix = (
                principal_id.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            query = query.filter(
                self.model.parent_session_id.is_(None),
                self.model.session_source_type == principal_type,
                self.model.session_source_id.like(prefix + ":%", escape="\\"),
            )
        taken = {row[0] for row in query.all()}
        session.alias_namespace = (
            f"parent:{session.parent_session_id}"
            if session.parent_session_id is not None
            else f"principal:{principal_type}:{principal_id}"
        )
        if session.alias:
            if session.alias in taken:
                raise SpawnAliasConflictError(
                    "This session alias is already active in its namespace; end the other run before resuming."
                )
            return
        candidate = alias
        number = 2
        while candidate in taken:
            suffix = f"-{number}"
            candidate = alias[: 64 - len(suffix)] + suffix
            number += 1
        session.alias = candidate

    def resolve_alias(
        self,
        db: Session,
        *,
        account_id: Any,
        alias: str,
        principal_type: Optional[str] = None,
        principal_id: Optional[str] = None,
    ) -> list[RuntimeSession]:
        """Resolve an active alias, preferring the caller's own principal."""
        query = db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.alias == alias,
            self.model.ended_at.is_(None),
            *_private_aliases(db, account_id),
        )
        if principal_type and principal_id:
            prefix = (
                principal_id.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            owned = (
                query.filter(
                    self.model.session_source_type == principal_type,
                    self.model.session_source_id.like(prefix + ":%", escape="\\"),
                )
                .order_by(self.model.started_at.desc())
                .limit(5)
                .all()
            )
            if owned:
                return owned
        return query.order_by(self.model.started_at.desc()).limit(5).all()

    def list_for_search_backfill(
        self,
        db: Session,
        *,
        account_id: Any,
        before_started_at: Optional[datetime] = None,
        before_session_id: Optional[Any] = None,
        not_before: Optional[datetime] = None,
        limit: int = 50,
    ) -> list[RuntimeSession]:
        """Return one page of an account's sessions, newest first.

        The page is keyed on ``(started_at, id)`` rather than an offset: the
        search backfill walks an account across passes, and an offset would
        skip or repeat sessions whenever a new one is written between two
        passes. ``not_before`` stops the walk at the retention horizon.
        """
        stmt = db.query(RuntimeSession).filter(
            RuntimeSession.account_id == account_id,
            ordinary_session_id(RuntimeSession.id, account_id),
        )
        if before_started_at is not None and before_session_id is not None:
            stmt = stmt.filter(
                tuple_(RuntimeSession.started_at, RuntimeSession.id)
                < tuple_(before_started_at, before_session_id)
            )
        elif before_started_at is not None:
            stmt = stmt.filter(RuntimeSession.started_at < before_started_at)
        if not_before is not None:
            stmt = stmt.filter(RuntimeSession.started_at >= not_before)
        return (
            stmt.order_by(RuntimeSession.started_at.desc(), RuntimeSession.id.desc())
            .limit(max(1, int(limit)))
            .all()
        )

    @staticmethod
    def _model_page_is_bounded(
        *,
        principals: Optional[list[tuple[str, str]]],
        source_types: Optional[list[str]],
        alias: Optional[str],
        parent_session_id: Optional[str],
        flow_execution_id: Optional[str],
        has_artifacts: Optional[str],
        active_within: Optional[timedelta],
        min_requests: Optional[int],
        runtime_principal_type: Optional[str],
        runtime_principal_id: Optional[str],
    ) -> bool:
        """Whether a model-scoped list can stop at the page.

        The model detail page asks for one model's recent sessions and
        nothing else. Extra filters still use the full ranking.
        """
        return not any(
            (
                principals is not None,
                source_types is not None,
                alias,
                parent_session_id,
                flow_execution_id,
                has_artifacts,
                active_within is not None,
                min_requests is not None,
                runtime_principal_type,
                runtime_principal_id,
            )
        )

    def _model_session_page_ids(
        self,
        db: Session,
        *,
        account_id: str,
        ai_model_id: str,
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        query: Optional[str],
        session_source_type: Optional[str],
        status: str,
        limit: int,
        offset: int,
    ) -> tuple[List[Any], bool]:
        """Session ids for one model, newest request first, one page.

        Aggregates the model's gateway rows in the window and returns one
        page of that ranking. The predicate matches
        ``ix_api_usage_account_model_ts``, so the aggregate is an index
        range on that model rather than a scan of the account's usage
        (#1688). ``LIMIT`` applies after the per-session maximum, so the
        window is what bounds the read.

        Args:
            db: Database session.
            account_id: Account that owns the sessions.
            ai_model_id: Model whose usage selects the sessions.
            start_date: Inclusive lower bound on usage time, if set.
            end_date: Exclusive upper bound on usage time, if set.
            query: Optional case-insensitive session text filter.
            session_source_type: Optional source-type filter.
            status: ``all``, ``active``, or ``ended``.
            limit: Page size.
            offset: Rows to skip.

        Returns:
            The page of session ids, and whether another page exists.
        """
        from .agent_settings import private_aliases

        last_request = func.max(ApiUsage.timestamp)
        # The model detail page asks for one model's newest sessions and
        # nothing else. That predicate is exactly ``ix_api_usage_account_model_ts``
        # (account, model, timestamp, and the included session id), so the
        # aggregate can be index-only. Joining ``runtime_session`` here made
        # the planner walk ``ix_api_usage_timestamp`` and recheck every row
        # in the window (#1688). Status and text filters still need the
        # session row, and those pages are not the busy-model load.
        needs_session_row = bool(
            query or session_source_type or status in ("active", "ended")
        )
        stmt = db.query(
            ApiUsage.runtime_session_id, last_request.label("last_request_at")
        ).filter(
            ApiUsage.account_id == account_id,
            ApiUsage.ai_model_id == ai_model_id,
            ApiUsage.action_type == "model_gateway",
            ApiUsage.runtime_session_id.isnot(None),
            *(
                ~ApiUsage.runtime_session_id.in_(hidden)
                for hidden in private_aliases(db, account_id)
            ),
        )
        if start_date is not None:
            stmt = stmt.filter(ApiUsage.timestamp >= start_date)
        if end_date is not None:
            stmt = stmt.filter(ApiUsage.timestamp < end_date)
        if needs_session_row:
            stmt = stmt.join(
                RuntimeSession, RuntimeSession.id == ApiUsage.runtime_session_id
            ).filter(RuntimeSession.account_id == account_id)
            if status == "active":
                stmt = stmt.filter(RuntimeSession.ended_at.is_(None))
            elif status == "ended":
                stmt = stmt.filter(RuntimeSession.ended_at.isnot(None))
            if session_source_type:
                stmt = stmt.filter(
                    RuntimeSession.session_source_type == session_source_type
                )
            if query:
                normalized_query = f"%{' '.join(query.strip().split())}%"
                stmt = stmt.filter(
                    or_(
                        *(
                            [RuntimeSession.title.ilike(normalized_query)]
                            if "title" in self._runtime_session_columns(db)
                            else []
                        ),
                        *(
                            [RuntimeSession.alias.ilike(normalized_query)]
                            if "alias" in self._runtime_session_columns(db)
                            else []
                        ),
                        RuntimeSession.session_source_type.ilike(normalized_query),
                        RuntimeSession.session_source_id.ilike(normalized_query),
                        RuntimeSession.session_reference.ilike(normalized_query),
                        RuntimeSession.runtime_principal_name.ilike(normalized_query),
                    )
                )
        rows = (
            stmt.group_by(ApiUsage.runtime_session_id)
            .order_by(last_request.desc(), ApiUsage.runtime_session_id.desc())
            .limit(limit + 1)
            .offset(offset)
            .all()
        )
        has_more = len(rows) > limit
        return [row.runtime_session_id for row in rows[:limit]], has_more

    def list_account_sessions(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        query: Optional[str] = None,
        ai_model_id: Optional[str] = None,
        session_source_type: Optional[str] = None,
        runtime_principal_type: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        min_requests: Optional[int] = None,
        status: str = "all",
        limit: int = 20,
        offset: int = 0,
        sort: str = "last_activity",
        principals: Optional[list[tuple[str, str]]] = None,
        source_types: Optional[list[str]] = None,
        alias: Optional[str] = None,
        parent_session_id: Optional[str] = None,
        flow_execution_id: Optional[str] = None,
        active_within: Optional[timedelta] = None,
        has_artifacts: Optional[str] = None,
        session_ids: Optional[list[str]] = None,
        prompt_since: Optional[datetime] = None,
        include_opening_prompts: bool = True,
        owner_user_id: uuid.UUID | None = None,
        include_source_only: bool = False,
        usage_start_date: Optional[datetime] = None,
        usage_end_date: Optional[datetime] = None,
        workspace_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """List runtime sessions with aggregated gateway usage.

        ``principals`` and ``source_types`` are alternatives, OR-ed together:
        a session matches when its runtime principal is one of the given
        ``(type, id)`` pairs (or a per-run ``<id>:<run>`` variant of one), or
        when its ``session_source_type`` is one of ``source_types``. Passing
        either as an empty list matches nothing, which is how a filter that
        resolved to no agent stays a filter instead of widening to the whole
        account.

        ``include_source_only`` lets the finder include owned legacy rows
        without a principal when no agent filter was requested.

        ``active_within`` keeps open sessions whose last activity (or start,
        before the first activity) is no older than the window.

        ``has_artifacts`` keeps sessions holding at least one available
        artifact: ``any`` for any kind, otherwise that artifact kind.

        ``include_opening_prompts`` controls both matching a prompt before
        pagination and reading its preview for a selected session.

        ``usage_start_date`` and ``usage_end_date`` bound context-row metrics
        independently of which family identities are visible.

        ``sort`` orders all matches descending before paging, with session id
        breaking ties. Cost and requests use the same period and attribution
        as the returned usage figures.
        """
        session_query = db.query(self.model).filter(
            self.model.account_id == account_id,
            *_private_aliases(db, account_id, target_ids=session_ids),
        )
        if owner_user_id is not None:
            # Source ownership wins over a conflicting principal before a
            # prompt lookup, count or page can include that session.
            session_query = session_query.filter(
                self.model.id.in_(_owned_sessions(account_id, owner_user_id))
            )
        if session_ids is not None:
            session_query = session_query.filter(self.model.id.in_(session_ids))

        if workspace_id is not None:
            session_query = session_query.filter(
                self.model.terminal_location["workspace_id"].astext == workspace_id
            )

        if principals is not None or source_types is not None:
            alternatives = [
                self._principal_condition(principal_type, principal_id)
                for principal_type, principal_id in (principals or [])
            ]
            if owner_user_id is not None and include_source_only and principals:
                alternatives.append(
                    and_(
                        self.model.runtime_principal_type.is_(None),
                        self.model.runtime_principal_id.is_(None),
                    )
                )
            if source_types:
                alternatives.append(self.model.session_source_type.in_(source_types))
            session_query = session_query.filter(
                or_(*alternatives) if alternatives else false()
            )
        if alias:
            session_query = session_query.filter(self.model.alias == alias)
        if parent_session_id:
            session_query = session_query.filter(
                self.model.parent_session_id == parent_session_id
            )
        if flow_execution_id:
            # A flow execution is linked two ways: its own legacy session row,
            # and any session whose governed usage carries the execution id.
            execution_usage = db.query(ApiUsage.runtime_session_id).filter(
                ApiUsage.account_id == account_id,
                ApiUsage.flow_execution_id == flow_execution_id,
                ApiUsage.runtime_session_id.isnot(None),
            )
            session_query = session_query.filter(
                or_(
                    and_(
                        self.model.session_source_type == "flow_execution",
                        self.model.session_source_id == str(flow_execution_id),
                    ),
                    self.model.id.in_(execution_usage.distinct()),
                )
            )
        if has_artifacts:
            from preloop.models.crud import runtime_session_artifact

            holders = runtime_session_artifact.sessions_with_available_artifacts(
                db,
                account_id=account_id,
                kind=None if has_artifacts == "any" else has_artifacts,
            )
            session_query = session_query.filter(self.model.id.in_(holders.distinct()))
        if active_within is not None:
            cutoff = datetime.now(UTC).replace(tzinfo=None) - active_within
            session_query = session_query.filter(
                self.model.ended_at.is_(None),
                func.coalesce(self.model.last_activity_at, self.model.started_at)
                >= cutoff,
            )

        use_model_page = (
            limit != 0
            and workspace_id is None
            and owner_user_id is None
            and sort == "last_activity"
            and bool(ai_model_id)
            and self._model_page_is_bounded(
                principals=principals,
                source_types=source_types,
                alias=alias,
                parent_session_id=parent_session_id,
                flow_execution_id=flow_execution_id,
                has_artifacts=has_artifacts,
                active_within=active_within,
                min_requests=min_requests,
                runtime_principal_type=runtime_principal_type,
                runtime_principal_id=runtime_principal_id,
            )
        )
        model_page_ids: Optional[List[Any]] = None
        has_more = False
        if use_model_page:
            model_page_ids, has_more = self._model_session_page_ids(
                db,
                account_id=account_id,
                ai_model_id=str(ai_model_id),
                start_date=start_date,
                end_date=end_date,
                query=query,
                session_source_type=session_source_type,
                status=status,
                limit=limit,
                offset=offset,
            )
            if model_page_ids:
                session_query = session_query.filter(self.model.id.in_(model_page_ids))
            else:
                session_query = session_query.filter(false())
        elif ai_model_id:
            matching_session_ids = db.query(ApiUsage.runtime_session_id).filter(
                ApiUsage.account_id == account_id,
                ApiUsage.runtime_session_id.isnot(None),
                ApiUsage.action_type == "model_gateway",
                ApiUsage.ai_model_id == ai_model_id,
            )
            if start_date is not None:
                matching_session_ids = matching_session_ids.filter(
                    ApiUsage.timestamp >= start_date
                )
            if end_date is not None:
                matching_session_ids = matching_session_ids.filter(
                    ApiUsage.timestamp < end_date
                )
            session_query = session_query.filter(
                self.model.id.in_(matching_session_ids.distinct())
            )
        else:
            if start_date is not None:
                start_date_utc = (
                    start_date.astimezone(UTC).replace(tzinfo=None)
                    if start_date.tzinfo
                    else start_date
                )
                session_query = session_query.filter(
                    or_(
                        self.model.last_activity_at >= start_date_utc,
                        self.model.started_at >= start_date_utc,
                    )
                )
            if end_date is not None:
                end_date_utc = (
                    end_date.astimezone(UTC).replace(tzinfo=None)
                    if end_date.tzinfo
                    else end_date
                )
                session_query = session_query.filter(
                    self.model.started_at < end_date_utc
                )

        if min_requests is not None:
            # Correlated per session, so the planner probes the session's own
            # usage rows through ix_api_usage_runtime_session_id. A grouped
            # subquery over the account's whole usage table cost seconds on
            # every agent detail load once an account had a million requests.
            usage_probe = db.query(ApiUsage.id).filter(
                ApiUsage.runtime_session_id == self.model.id,
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == "model_gateway",
            )
            if min_requests <= 1:
                has_usage = usage_probe.exists()
            else:
                has_usage = (
                    usage_probe.with_entities(func.count(ApiUsage.id))
                    .correlate(self.model)
                    .scalar_subquery()
                    >= min_requests
                )
            # Keep historical empty "shell" sessions hidden, but a freshly
            # created session (e.g. a Hermes "/new") has zero requests for the
            # first few seconds before its first gateway call lands. Surface it
            # immediately when it is recent and still open, so a new session is
            # visible the moment it is created instead of only after its request
            # count catches up.
            recent_cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(
                minutes=15
            )
            session_query = session_query.filter(
                or_(
                    has_usage,
                    and_(
                        self.model.started_at >= recent_cutoff,
                        self.model.ended_at.is_(None),
                    ),
                )
            )
        if session_source_type:
            session_query = session_query.filter(
                self.model.session_source_type == session_source_type
            )
        if runtime_principal_type:
            session_query = session_query.filter(
                self.model.runtime_principal_type == runtime_principal_type
            )
        if runtime_principal_id:
            session_query = session_query.filter(
                self._principal_id_condition(runtime_principal_id)
            )
        if status == "active":
            session_query = session_query.filter(self.model.ended_at.is_(None))
        elif status == "ended":
            session_query = session_query.filter(self.model.ended_at.isnot(None))

        # Find only shows session titles. Prompt or alias matches must not
        # push a permitted title off the first page.
        title = (
            NameSearch(self.model.title, query)
            if query and sort == "title_match"
            else None
        )
        if title:
            session_query = session_query.filter(title.matches)
        elif query and not use_model_page:
            from preloop.models.crud.session_discovery import (
                identity_match,
                matching_opening_prompt_ids,
            )

            prompt_ids = (
                matching_opening_prompt_ids(
                    db, session_query=session_query, query=query, since=prompt_since
                )
                if include_opening_prompts
                else []
            )
            session_query = session_query.filter(
                identity_match(query, prompt_ids=prompt_ids)
            )

        if use_model_page:
            # The probe already stopped at limit + 1. Counting every session
            # that ever used the model is the read that scaled with request
            # count (#1688). The total is exact only on the last page that
            # returned rows. A page past the end must not report the offset
            # as the total.
            if model_page_ids:
                total = None if has_more else offset + len(model_page_ids)
            else:
                total = 0 if offset == 0 and not has_more else None
            page_ids = model_page_ids or []
        else:
            total = session_query.count()
            if limit == 0:
                return {"total": total, "has_more": False, "items": []}
            if total == 0:
                return {"total": 0, "has_more": False, "items": []}
            page_ids = None
        usage_start_date = usage_start_date or start_date
        usage_end_date = usage_end_date or end_date
        link_filters = {
            "account_id": account_id,
            "start_date": usage_start_date,
            "end_date": usage_end_date,
            "ai_model_id": ai_model_id,
        }
        title_order = [title.exact_first] if title else []
        if title or sort == "started":
            page_ids = [
                row.id
                for row in session_query.with_entities(self.model.id)
                .order_by(
                    *title_order, self.model.started_at.desc(), self.model.id.desc()
                )
                .limit(limit)
                .offset(offset)
                .all()
            ]
        elif sort in {"cost", "requests"}:
            # Rank the full filtered set before paging; reuse the attribution
            # query so legacy flow usage and internal traffic match the figures.
            ranking_links = self._account_usage_links(
                db, metrics_only=True, **link_filters
            )
            ranking_usage = aliased(ApiUsage, ranking_links)
            ranking_metric = (
                func.coalesce(func.sum(ranking_usage.estimated_cost), 0)
                if sort == "cost"
                else func.count(ranking_usage.id)
            )
            page_ids = [
                row.id
                for row in session_query.outerjoin(
                    ranking_links, ranking_links.c.session_id == self.model.id
                )
                .with_entities(self.model.id)
                .group_by(self.model.id)
                .order_by(ranking_metric.desc(), self.model.id.desc())
                .limit(limit)
                .offset(offset)
                .all()
            ]
        if sort == "last_activity" and page_ids is None and principals is not None:
            page_ids = self._rank_principal_page(
                db,
                session_query=session_query,
                link_filters=link_filters,
                limit=limit,
                offset=offset,
            )
        ranking_filters = link_filters
        bounded_ranking = False
        if (
            sort == "last_activity"
            and page_ids is None
            and not use_model_page
            and total <= _RANKING_SMALL_SESSION_LIMIT
        ):
            # The count already bounds this list. Probe only eligible sessions'
            # usage, including their legacy flow links, rather than repeatedly
            # grouping the account's history for a page that may never fill.
            # The extra row handles growth between count and candidate reads
            # without truncating the candidates or creating an unbounded list.
            candidate_ids = [
                row.id
                for row in session_query.with_entities(self.model.id)
                .limit(_RANKING_SMALL_SESSION_LIMIT + 1)
                .all()
            ]
            if len(candidate_ids) <= _RANKING_SMALL_SESSION_LIMIT:
                ranking_filters = {**link_filters, "session_ids": candidate_ids}
                bounded_ranking = True
        # Pick the page on a narrow (session, last request) ranking first,
        # then aggregate usage for those sessions only. Aggregating every
        # session's full usage before the LIMIT took 30 s on a busy model
        # detail page (#1584). The ranking itself is tried on recent usage
        # first; it falls back to the whole history only when the recent
        # window cannot decide the page.
        # Deep pages almost never fit a recent window; go straight to the
        # full ranking instead of paying for two windows first. A model
        # detail page already has its ids from the bounded probe. A small
        # list that cannot fill the page goes straight to its scoped history.
        windows = (
            ()
            if page_ids is not None or (bounded_ranking and total < offset + limit)
            else _RANKING_WINDOWS
            if offset + limit <= _RANKING_WINDOW_MAX_ROWS
            else ()
        )
        for window in windows:
            page_ids = self._rank_page_from_recent_usage(
                db,
                session_query=session_query,
                link_filters=ranking_filters,
                window=window,
                limit=limit,
                offset=offset,
            )
            if page_ids is not None:
                break
        if page_ids is None and not use_model_page:
            page_ids = self._rank_page_from_all_usage(
                db,
                session_query=session_query,
                link_filters=ranking_filters,
                limit=limit,
                offset=offset,
            )
        if page_ids:
            usage_links = self._account_usage_links(
                db, session_ids=page_ids, **link_filters
            )
            session_usage = aliased(ApiUsage, usage_links)
            order = {
                "started": self.model.started_at,
                "title_match": self.model.started_at,
                "cost": func.coalesce(func.sum(session_usage.estimated_cost), 0),
                "requests": func.count(session_usage.id),
            }.get(
                sort,
                func.coalesce(
                    func.max(session_usage.timestamp),
                    self.model.last_activity_at,
                    self.model.started_at,
                ),
            )
            rows = (
                self._account_sessions_query(
                    session_query=session_query.filter(self.model.id.in_(page_ids)),
                    usage_join=usage_links.c.session_id == self.model.id,
                    usage_model=session_usage,
                    model_alias=usage_links.c.model_alias,
                    failed_purpose=usage_links.c.failed_purpose,
                    summary_columns_available=self._summary_columns_available(db),
                    summary_failure_reason_available=(
                        self._summary_failure_reason_available(db)
                    ),
                    parent_session_id_available=self._parent_session_id_available(db),
                )
                .order_by(
                    *title_order,
                    order.desc(),
                    self.model.id.desc(),
                )
                .all()
            )
        else:
            rows = []

        session_ids = [str(row.id) for row in rows]
        latest_usage_by_session = _latest_gateway_usage_for_sessions(
            db,
            account_id=account_id,
            runtime_session_ids=session_ids,
            start_date=usage_start_date,
            end_date=usage_end_date,
            ai_model_id=ai_model_id,
        )

        from preloop.models.crud.session_discovery import opening_prompts

        prompts = (
            opening_prompts(
                db,
                account_id=account_id,
                session_ids=session_ids,
                since=prompt_since,
            )
            if include_opening_prompts
            else {}
        )
        items = []
        for row in rows:
            summary = self._row_to_summary(row)
            summary["unpriced_requests"] = row.unpriced_requests
            summary["first_prompt"] = prompts.get(str(row.id))
            latest_usage = latest_usage_by_session.get(str(row.id))
            if latest_usage is not None:
                summary["latest_model_alias"] = latest_usage.model_alias
                summary["latest_provider_name"] = latest_usage.provider_name
                summary["last_request_at"] = latest_usage.timestamp
            items.append(summary)

        self._attach_imported_usage(
            db,
            account_id=account_id,
            items=items,
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
        )
        if not use_model_page and total is not None:
            has_more = offset + len(items) < total
        return {"total": total, "has_more": has_more, "items": items}

    def _rank_principal_page(
        self,
        db: Session,
        *,
        session_query: Any,
        link_filters: Dict[str, Any],
        limit: int,
        offset: int,
    ) -> list[Any]:
        """Rank filtered sessions using their newest direct and legacy request."""
        usage = db.query(ApiUsage.timestamp).filter(
            ApiUsage.account_id == link_filters["account_id"],
            # Keep the published partial-index predicate explicit for PostgreSQL.
            text(AGENT_GATEWAY_INDEX_PREDICATE),
            text(AGENT_GATEWAY_PREDICATE),
        )
        if link_filters["start_date"] is not None:
            usage = usage.filter(ApiUsage.timestamp >= link_filters["start_date"])
        if link_filters["end_date"] is not None:
            usage = usage.filter(ApiUsage.timestamp < link_filters["end_date"])
        if link_filters["ai_model_id"] is not None:
            usage = usage.filter(ApiUsage.ai_model_id == link_filters["ai_model_id"])

        latest = usage.correlate(self.model).order_by(ApiUsage.timestamp.desc())
        direct = latest.filter(ApiUsage.runtime_session_id == self.model.id).limit(1)
        # Match only canonical UUID text, as the legacy string join did.
        # CASE protects non-flow and historical non-UUID session source ids.
        source = self.model.session_source_id
        flow_execution_id = case(
            (
                and_(
                    self.model.session_source_type == "flow_execution",
                    source.op("~")(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"),
                ),
                cast(source, UUID),
            )
        )
        legacy = latest.filter(ApiUsage.flow_execution_id == flow_execution_id).limit(1)
        rank = func.coalesce(
            func.greatest(direct.scalar_subquery(), legacy.scalar_subquery()),
            self.model.last_activity_at,
            self.model.started_at,
        )
        return [
            row.id
            for row in session_query.with_entities(self.model.id)
            .order_by(rank.desc(), self.model.id.desc())
            .limit(limit)
            .offset(offset)
            .all()
        ]

    def _rank_page_from_all_usage(
        self,
        db: Session,
        *,
        session_query: Any,
        link_filters: Dict[str, Any],
        limit: int,
        offset: int,
    ) -> List[Any]:
        """Rank every listed session by its last request over all usage."""
        ranking_links = self._account_usage_links(db, narrow=True, **link_filters)
        last_request = (
            db.query(
                ranking_links.c.session_id.label("session_id"),
                func.max(ranking_links.c.timestamp).label("last_request_at"),
            )
            .group_by(ranking_links.c.session_id)
            .subquery("session_last_request")
        )
        return [
            row.id
            for row in session_query.outerjoin(
                last_request, last_request.c.session_id == self.model.id
            )
            .with_entities(self.model.id)
            .order_by(
                func.coalesce(
                    last_request.c.last_request_at,
                    self.model.last_activity_at,
                    self.model.started_at,
                ).desc(),
                self.model.id.desc(),
            )
            .limit(limit)
            .offset(offset)
            .all()
        ]

    def _rank_page_from_recent_usage(
        self,
        db: Session,
        *,
        session_query: Any,
        link_filters: Dict[str, Any],
        window: timedelta,
        limit: int,
        offset: int,
    ) -> Optional[List[Any]]:
        """The same page as ``_rank_page_from_all_usage``, from recent usage.

        A session ranks by ``coalesce(last request, last activity, start)``.
        Every session whose key is at or after a cutoff ``T`` either made a
        request at or after ``T`` (its last request is in the recent usage)
        or has an activity/start time at or after ``T``. Both sets are small
        and cheap to find, and the second gets its exact last request from
        its own usage. So the ranking of all sessions with key >= ``T`` is
        exact, and if the page ends at or after ``T`` it is the full answer.
        Otherwise ``None`` asks the caller for a wider window.
        """
        needed = offset + limit
        if needed <= 0:
            return []
        cutoff = datetime.now(UTC).replace(tzinfo=None) - window
        start_date = link_filters.get("start_date")
        if start_date is not None:
            start_utc = (
                start_date.astimezone(UTC).replace(tzinfo=None)
                if start_date.tzinfo
                else start_date
            )
            if start_utc >= cutoff:
                # The filter already bounds usage at least this tightly.
                return None
        recent_links = self._account_usage_links(
            db, narrow=True, **{**link_filters, "start_date": cutoff}
        )
        recent_request = (
            db.query(
                recent_links.c.session_id.label("session_id"),
                func.max(recent_links.c.timestamp).label("last_request_at"),
            )
            .group_by(recent_links.c.session_id)
            .subquery("session_recent_request")
        )
        fallback_key = func.coalesce(self.model.last_activity_at, self.model.started_at)
        candidates = (
            session_query.outerjoin(
                recent_request, recent_request.c.session_id == self.model.id
            )
            .filter(
                or_(
                    recent_request.c.last_request_at.isnot(None),
                    fallback_key >= cutoff,
                )
            )
            .with_entities(
                self.model.id,
                recent_request.c.last_request_at,
                fallback_key.label("fallback_key"),
            )
            .limit(_RANKING_WINDOW_MAX_CANDIDATES + 1)
            .all()
        )
        keys: Dict[Any, datetime] = {}
        unresolved = []
        for row in candidates:
            if row.last_request_at is not None:
                keys[row.id] = row.last_request_at
            else:
                unresolved.append(row)
        if len(candidates) > _RANKING_WINDOW_MAX_CANDIDATES or (
            len(unresolved) > _RANKING_WINDOW_MAX_UNRESOLVED
        ):
            # Too many sessions in the window to rank them cheaply here.
            return None
        if unresolved:
            # Recently active without a recent request: the key is the last
            # request (older than the cutoff) if there is one at all.
            older_links = self._account_usage_links(
                db,
                narrow=True,
                **{**link_filters, "session_ids": [row.id for row in unresolved]},
            )
            older = dict(
                db.query(
                    older_links.c.session_id,
                    func.max(older_links.c.timestamp),
                )
                .group_by(older_links.c.session_id)
                .all()
            )
            for row in unresolved:
                keys[row.id] = older.get(row.id) or row.fallback_key
        ranked = sorted(
            (
                (key, session_id)
                for session_id, key in keys.items()
                if key is not None and key >= cutoff
            ),
            reverse=True,
        )
        if len(ranked) < needed:
            return None
        return [session_id for _, session_id in ranked[offset:needed]]

    def list_note_targets(
        self,
        db: Session,
        *,
        account_id: str,
        agent: models.ManagedAgent,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[models.RuntimeSession], int]:
        """Page live conversations for an account's agent, without bootstrap rows."""
        enrollment = models.ManagedAgentEnrollment
        identity = (
            db.query(enrollment.id)
            .filter(
                enrollment.account_id == account_id,
                enrollment.managed_agent_id == agent.id,
                enrollment.enrollment_type == "runtime_session_bootstrap",
                enrollment.managed_config["runtime_session_id"].astext
                == cast(self.model.id, String),
                self.model.session_source_type != "flow_execution",
                self.model.session_source_type == agent.session_source_type,
                self.model.session_source_id == agent.session_source_id,
                self.model.runtime_principal_id == agent.session_source_id,
            )
            .exists()
        )
        query = db.query(self.model).filter(
            self.model.account_id == account_id,
            ordinary_session_id(self.model.id, account_id),
            self.model.ended_at.is_(None),
            or_(
                self.model.id == agent.runtime_session_id,
                self._principal_condition(
                    agent.session_source_type, agent.session_source_id
                ),
                self._principal_condition("managed_agent", str(agent.id)),
            ),
            ~identity,
        )
        total = query.count()
        sessions = (
            query.order_by(self.model.started_at.desc(), self.model.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return sessions, total

    def _principal_id_condition(self, runtime_principal_id: str) -> Any:
        """Match a principal id exactly or any per-run variant of it.

        A managed agent's principal id is the *base* id (e.g. ``custom_ABC``).
        Per-run sessions key off a derived id that appends the
        X-Preloop-Session-Id as ``<base>:<run-id>``. Match the base exactly OR
        any per-run variant so agent-scoped views surface every run, not just
        sessions whose principal id equals the base verbatim.
        """
        escaped = (
            runtime_principal_id.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        return or_(
            self.model.runtime_principal_id == runtime_principal_id,
            self.model.runtime_principal_id.like(f"{escaped}:%", escape="\\"),
        )

    def _principal_condition(self, principal_type: str, principal_id: str) -> Any:
        """Match one ``(type, id)`` runtime principal, per-run variants included."""
        return and_(
            self.model.runtime_principal_type == principal_type,
            self._principal_id_condition(principal_id),
        )

    def get_flow_tool_call_counts(
        self, db: Session, *, account_id: Any, runtime_session_ids: Sequence[Any]
    ) -> dict[str, int]:
        """Count parsed flow tool events linked to each runtime session.

        A Codex native command is recorded in ``FlowExecution.mcp_usage_logs``
        with ``server_name=native`` but creates no ``RuntimeSessionActivity``.
        Model gateway usage provides the execution-to-session link. Distinct
        links prevent nine model requests for one run from counting the same
        command nine times. Legacy flow sessions link by source ID instead.
        """
        if not runtime_session_ids:
            return {}

        sessions = (
            db.query(
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
            )
            .filter(
                self.model.account_id == account_id,
                ordinary_session_id(
                    self.model.id, account_id, target_ids=runtime_session_ids
                ),
            )
            .all()
        )
        links: dict[str, set[uuid.UUID]] = {str(row.id): set() for row in sessions}
        for row in sessions:
            if row.session_source_type == "flow_execution" and _is_uuid(
                row.session_source_id
            ):
                links[str(row.id)].add(uuid.UUID(row.session_source_id))

        usage_links = (
            db.query(ApiUsage.runtime_session_id, ApiUsage.flow_execution_id)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.runtime_session_id.in_(runtime_session_ids),
                ApiUsage.flow_execution_id.isnot(None),
                ApiUsage.action_type == "model_gateway",
                _exclude_internal_usage_condition(),
            )
            .distinct()
            .all()
        )
        for session_id, execution_id in usage_links:
            if str(session_id) in links:
                links[str(session_id)].add(execution_id)

        execution_ids = set().union(*links.values()) if links else set()
        if not execution_ids:
            return {}
        event_count = case(
            (
                func.jsonb_typeof(models.FlowExecution.mcp_usage_logs) == "array",
                func.jsonb_array_length(models.FlowExecution.mcp_usage_logs),
            ),
            else_=0,
        )
        rows = (
            db.query(models.FlowExecution.id, event_count)
            .join(models.Flow, models.FlowExecution.flow_id == models.Flow.id)
            .filter(
                models.Flow.account_id == account_id,
                ordinary_flow(),
                models.FlowExecution.id.in_(execution_ids),
            )
            .all()
        )
        counts_by_execution = {row.id: int(row[1] or 0) for row in rows}
        return {
            session_id: sum(
                counts_by_execution.get(execution_id, 0) for execution_id in ids
            )
            for session_id, ids in links.items()
        }

    @staticmethod
    def _account_usage_links(
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        ai_model_id: Optional[str],
        session_ids: Optional[Sequence[Any]] = None,
        narrow: bool = False,
        metrics_only: bool = False,
    ) -> Any:
        """Map account usage to sessions using disjoint, equality-join branches.

        The legacy flow attribution must remain supported, but combining it
        with runtime_session_id in one OR join forces repeated scans of usage
        for each session. Separate branches allow hash/index joins, including
        for the legacy UUID-to-text comparison. A row matching both paths for
        the same session is included only once.

        Args:
            db: Database session.
            account_id: Account whose gateway usage is mapped.
            start_date: Inclusive lower bound on usage time, if set.
            end_date: Exclusive upper bound on usage time, if set.
            ai_model_id: Restrict usage to one model, if set.
            session_ids: Restrict both the direct and legacy attribution
                branches to these sessions.
            narrow: Select only the timestamp column for activity ranking.
            metrics_only: Select only request id and cost for metric ranking.
        """
        # Keep the UNION narrow even if the planner materializes a branch.
        # Request/response metadata is only inspected by the exclusion filter.
        # Timestamp and metric rankings select only their required columns.
        usage_columns = (
            [ApiUsage.id, ApiUsage.estimated_cost]
            if metrics_only
            else [ApiUsage.timestamp.label("timestamp")]
            if narrow
            else [
                ApiUsage.id,
                ApiUsage.flow_id,
                ApiUsage.flow_execution_id,
                usage_alias(db, account_id).label("model_alias"),
                ApiUsage.provider_name,
                ApiUsage.status_code,
                ApiUsage.prompt_tokens,
                ApiUsage.completion_tokens,
                ApiUsage.total_tokens,
                ApiUsage.estimated_cost,
                ApiUsage.timestamp,
                ApiUsage.cache_read_tokens,
                ApiUsage.cache_creation_tokens,
                case(
                    (
                        ApiUsage.status_code >= 400,
                        ApiUsage.meta_data["purpose"].astext,
                    )
                ).label("failed_purpose"),
            ]
        )
        usage = db.query(*usage_columns).filter(
            ApiUsage.account_id == account_id,
            ApiUsage.action_type == "model_gateway",
            _exclude_internal_usage_condition(),
        )
        if start_date is not None:
            usage = usage.filter(ApiUsage.timestamp >= start_date)
        if end_date is not None:
            usage = usage.filter(ApiUsage.timestamp < end_date)
        if ai_model_id is not None:
            usage = usage.filter(ApiUsage.ai_model_id == ai_model_id)

        direct = usage.add_columns(
            ApiUsage.runtime_session_id.label("session_id")
        ).filter(ApiUsage.runtime_session_id.isnot(None))
        if session_ids is not None:
            direct = direct.filter(ApiUsage.runtime_session_id.in_(session_ids))
        legacy = (
            usage.add_columns(RuntimeSession.id.label("session_id"))
            .join(
                RuntimeSession,
                cast(ApiUsage.flow_execution_id, String)
                == RuntimeSession.session_source_id,
            )
            .filter(
                RuntimeSession.account_id == account_id,
                RuntimeSession.session_source_type == "flow_execution",
                ApiUsage.flow_execution_id.isnot(None),
                ApiUsage.runtime_session_id.is_distinct_from(RuntimeSession.id),
            )
        )
        if session_ids is not None:
            # Resolve the page's legacy flow sessions first. Joining on the
            # text cast cannot use the flow_execution_id index, so with the
            # page known the branch reads only those executions' usage, and
            # a page without flow sessions skips it. Otherwise the planner
            # re-ran an account-wide scan of flow usage once per session row.
            legacy_execution_ids = [
                row.session_source_id
                for row in db.query(RuntimeSession.session_source_id).filter(
                    RuntimeSession.account_id == account_id,
                    RuntimeSession.session_source_type == "flow_execution",
                    RuntimeSession.id.in_(session_ids),
                )
                if _is_uuid(row.session_source_id)
            ]
            if not legacy_execution_ids:
                return direct.subquery("session_usage_links")
            legacy = legacy.filter(
                RuntimeSession.id.in_(session_ids),
                ApiUsage.flow_execution_id.in_(legacy_execution_ids),
            )
        return direct.union_all(legacy).subquery("session_usage_links")

    def _account_sessions_query(
        self,
        *,
        session_query: Any,
        usage_join: Any,
        usage_model: Any,
        model_alias: Any,
        failed_purpose: Any,
        summary_columns_available: bool,
        summary_failure_reason_available: bool = False,
        parent_session_id_available: bool,
    ) -> Any:
        """Build the runtime session aggregate query.

        ``model_alias`` is the usage subquery's own column. After a rename it
        is an expression, which ``usage_model.model_alias`` cannot resolve to:
        it would name the raw usage table and join every row of it.
        """
        summary_column = (
            literal_column("runtime_session.summary")
            if summary_columns_available
            else literal(None)
        )
        summary_updated_at_column = (
            literal_column("runtime_session.summary_updated_at")
            if summary_columns_available
            else literal(None)
        )
        title_column = (
            literal_column("runtime_session.title")
            if summary_columns_available
            else literal(None)
        )
        title_request_count_column = (
            literal_column("runtime_session.title_request_count")
            if summary_columns_available
            else literal(None)
        )
        summary_failure_reason_column = (
            literal_column("runtime_session.summary_failure_reason")
            if summary_failure_reason_available
            else literal(None)
        )
        parent_session_id_column = (
            self.model.parent_session_id
            if parent_session_id_available
            else literal(None).label("parent_session_id")
        )
        return (
            session_query.outerjoin(usage_model, usage_join)
            .outerjoin(Flow, usage_model.flow_id == Flow.id)
            .with_entities(
                self.model.account_id,
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.alias,
                self.model.subagent_role,
                parent_session_id_column,
                self.model.runtime_principal_type,
                self.model.runtime_principal_id,
                self.model.runtime_principal_name,
                summary_column.label("summary"),
                summary_updated_at_column.label("summary_updated_at"),
                title_column.label("title"),
                title_request_count_column.label("title_request_count"),
                summary_failure_reason_column.label("summary_failure_reason"),
                self.model.started_at,
                self.model.last_activity_at,
                self.model.ended_at,
                self.model.turn_state,
                self.model.turn_started_at,
                self.model.turn_ended_at,
                self.model.turn_interrupted,
                self.model.legal_hold,
                self.model.cwd,
                self.model.terminal_location,
                self.model.start_directory,
                func.max(cast(usage_model.flow_id, String)).label("flow_id"),
                func.max(Flow.name).label("flow_name"),
                func.max(cast(usage_model.flow_execution_id, String)).label(
                    "flow_execution_id"
                ),
                func.max(model_alias).label("latest_model_alias"),
                func.max(usage_model.provider_name).label("latest_provider_name"),
                func.count(usage_model.id).label("request_count"),
                func.coalesce(
                    func.sum(case((usage_model.status_code < 400, 1), else_=0)), 0
                ).label("success_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                own_failure_condition(
                                    usage_model.status_code,
                                    failed_purpose,
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("error_count"),
                func.coalesce(func.sum(usage_model.prompt_tokens), 0).label(
                    "prompt_tokens"
                ),
                func.coalesce(func.sum(usage_model.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(usage_model.total_tokens), 0).label(
                    "total_tokens"
                ),
                # Keep the nullable sum for entirely missing prices and
                # count token-bearing holes in a partially priced page.
                func.count()
                .filter(
                    usage_model.total_tokens > 0,
                    usage_model.estimated_cost.is_(None),
                )
                .label("unpriced_requests"),
                func.sum(usage_model.estimated_cost).label("estimated_cost"),
                func.max(usage_model.timestamp).label("last_request_at"),
                *cache_split_columns(usage_model),
            )
            .group_by(
                self.model.account_id,
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.alias,
                self.model.subagent_role,
                # PostgreSQL rejects a bound NULL constant in GROUP BY.
                *([parent_session_id_column] if parent_session_id_available else []),
                self.model.runtime_principal_type,
                self.model.runtime_principal_id,
                self.model.runtime_principal_name,
                *(
                    [
                        summary_column,
                        summary_updated_at_column,
                        title_column,
                        title_request_count_column,
                    ]
                    if summary_columns_available
                    else []
                ),
                *(
                    [summary_failure_reason_column]
                    if summary_failure_reason_available
                    else []
                ),
                self.model.started_at,
                self.model.last_activity_at,
                self.model.ended_at,
                self.model.turn_state,
                self.model.turn_started_at,
                self.model.turn_ended_at,
                self.model.turn_interrupted,
                self.model.legal_hold,
                self.model.cwd,
                self.model.terminal_location,
                self.model.start_directory,
            )
        )

    def update_session_title(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_session_id: str,
        title: Optional[str],
        summary: Optional[str] = None,
        title_request_count: Optional[int] = None,
        commit: bool = True,
    ) -> Optional[RuntimeSession]:
        """Persist a generated title (and optional summary) for one session.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session to update.
            title: Short human-readable title, or ``None`` to leave unchanged.
            summary: Optional longer summary; updates ``summary_updated_at``
                when it differs from the stored one.
            title_request_count: Session request count captured when the title
                was generated, used to drive the periodic refresh watermark.
            commit: Whether to commit the change.

        Returns:
            The updated runtime session, or ``None`` when it was not found.
        """
        db_obj = self.get_account_session(
            db, account_id=account_id, runtime_session_id=runtime_session_id
        )
        if db_obj is None:
            return None
        from preloop.models.crud.execution_credentials import for_session

        masker = for_session(db, db_obj.id)
        title = masker.mask(title)
        summary = masker.mask(summary)
        if title is not None:
            db_obj.title = title
        if summary is not None and (
            summary != db_obj.summary or db_obj.summary_updated_at is None
        ):
            # Only a changed summary moves the timestamp. A regeneration that
            # produced the same sentence has not updated anything, and a
            # moving timestamp would rewrite the search chunk for it.
            db_obj.summary = summary
            db_obj.summary_updated_at = datetime.now(UTC)
        if title_request_count is not None:
            db_obj.title_request_count = title_request_count
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()

        # Search corpus chunk for the session's own title and summary.
        # Imported here rather than at module import time because the
        # indexing service imports the CRUD package; the writer swallows its
        # own failures, and the guard below catches anything raised before it
        # reaches them, so a broken corpus never loses a title.
        from preloop.services import session_search_index

        try:
            session_search_index.index_session_summary(
                db,
                account_id=db_obj.account_id,
                runtime_session_id=db_obj.id,
                title=db_obj.title,
                summary=db_obj.summary,
                occurred_at=db_obj.summary_updated_at or db_obj.last_activity_at,
                meta_data={"session_source_type": db_obj.session_source_type},
                commit=commit,
            )
        except Exception:  # noqa: BLE001 - a title is never lost over search
            logger.warning(
                "Session summary indexing failed for session %s", runtime_session_id
            )
        return db_obj

    def record_summary_outcome(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_session_id: str,
        summary: Optional[str],
        failure_reason: Optional[str],
        observed_at: datetime,
        max_chars: int = 1_000,
    ) -> Optional[RuntimeSession]:
        """Store a generated summary, or the reason the attempt produced none.

        A successful attempt masks execution credentials in the text, moves
        ``summary_updated_at`` only when the text changed, clears any earlier
        failure reason and reindexes the session search chunk. A failed
        attempt keeps the last good summary and records only the reason.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session to update.
            summary: Generated summary text, or ``None`` for a failed attempt.
            failure_reason: Short machine-readable reason for a failed attempt.
            observed_at: Time of the gateway call that triggered the attempt.
            max_chars: Stored summary length, applied after masking so a
                credential crossing the cap cannot survive as a prefix.

        Returns:
            The updated runtime session, or ``None`` when it was not found.
        """
        db_obj = self.get_account_session(
            db, account_id=account_id, runtime_session_id=runtime_session_id
        )
        if db_obj is None:
            return None
        if summary is None:
            db_obj.summary_failure_reason = (failure_reason or "unknown")[:64]
            db.add(db_obj)
            db.commit()
            return db_obj
        from preloop.models.crud.execution_credentials import for_session

        summary = for_session(db, db_obj.id).mask(summary)[:max_chars]
        if summary != db_obj.summary or db_obj.summary_updated_at is None:
            db_obj.summary = summary
            db_obj.summary_updated_at = observed_at
        db_obj.summary_failure_reason = None
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)

        from preloop.services import session_search_index

        try:
            session_search_index.index_session_summary(
                db,
                account_id=db_obj.account_id,
                runtime_session_id=db_obj.id,
                title=db_obj.title,
                summary=db_obj.summary,
                occurred_at=db_obj.summary_updated_at or observed_at,
                meta_data={"session_source_type": db_obj.session_source_type},
                commit=True,
            )
        except Exception:  # noqa: BLE001 - a summary is never lost over search
            logger.warning(
                "Session summary indexing failed for session %s", runtime_session_id
            )
        return db_obj

    def list_live_children(
        self,
        db: Session,
        *,
        account_id: str,
        parent_session_ids: Sequence[uuid.UUID],
        limit: Optional[int] = None,
        page_by_creation: bool = False,
        cursor: Optional[models.RuntimeSession] = None,
    ) -> list[models.RuntimeSession]:
        """Resolve open immediate children, including siblings on one agent."""
        query = db.query(self.model).filter(
            self.model.account_id == account_id,
            ordinary_session_id(self.model.id, account_id),
            self.model.parent_session_id.in_(parent_session_ids),
            self.model.ended_at.is_(None),
        )
        if page_by_creation:
            if cursor is not None:
                query = query.filter(
                    tuple_(self.model.created_at, self.model.id)
                    < (cursor.created_at, cursor.id)
                )
            order = self.model.created_at
        else:
            order = self.model.started_at
        return query.order_by(order.desc(), self.model.id.desc()).limit(limit).all()

    def for_execution(
        self, db: Session, *, account_id: str, execution_id: Any
    ) -> RuntimeSession | None:
        """Resolve the latest attributed session inside the execution's account."""
        usage = models.ApiUsage
        return (
            db.query(self.model)
            .join(usage, usage.runtime_session_id == self.model.id)
            .filter(
                usage.account_id == account_id,
                usage.flow_execution_id == execution_id,
                self.model.account_id == account_id,
                ordinary_session_id(self.model.id, account_id),
            )
            .order_by(usage.timestamp.desc())
            .first()
        )

    def get_account_session(
        self, db: Session, *, account_id: str, runtime_session_id: str
    ) -> Optional[RuntimeSession]:
        """Return one runtime session for an account."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.id == runtime_session_id,
                *_private_aliases(db, account_id, runtime_session_id),
            )
            .first()
        )

    def get_for_key_authentication(
        self, db: Session, *, account_id: Any, runtime_session_id: Any
    ) -> Optional[RuntimeSession]:
        """Resolve the session an API key is bound to, while checking that key.

        No reader is known at this point, so a private conversation would be
        hidden from its own key by ``get_account_session``. Use this only to
        decide whether the presented key is valid. The caller still refuses
        ended sessions and must never return the row to a person: everything
        a reader sees goes through ``get_account_session``.

        Args:
            db: Database session.
            account_id: Account of the key, never one named by the request.
            runtime_session_id: Session id stored on the key.

        Returns:
            The bound session in the key's own account, else None.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.id == runtime_session_id,
            )
            .first()
        )

    #: Source types an Agent Control agent can drive from Talk.
    #: Activity rows that make a session a conversation worth listing.
    CONVERSATION_ACTIVITY_TYPES = (
        "agent_control_message",
        "user_prompt",
        "transcript_message",
    )

    CONTROLLABLE_SOURCE_TYPES = (
        "claude_code",
        "codex",
        "opencode",
        "hermes",
        "openclaw",
        "pi",
        "deepseek",
        "nanobot",
    )
    #: How far back "recent" sessions reach in the cross-agent list.
    RECENT_WINDOW = timedelta(days=7)

    def list_agent_sessions_page(
        self,
        db: Session,
        *,
        account_id: str,
        status: str,
        limit: int,
        offset: int,
        now: Optional[datetime] = None,
        agent_source: Optional[tuple[str, str]] = None,
    ) -> list[tuple[RuntimeSession, bool, int, Optional[datetime]]]:
        """One page of agent sessions, live first, then most recent.

        Args:
            db: Database session.
            account_id: Account whose sessions to list.
            status: ``live`` (open and active within :attr:`ACTIVE_WINDOW`),
                ``recent`` (active within :attr:`RECENT_WINDOW`, not live) or
                ``all`` (both).
            limit: Page size.
            offset: Rows to skip.
            now: Override for tests.
            agent_source: ``(session_source_type, session_source_id)`` of one
                managed agent: only that agent's sessions, and ``all`` then
                reaches past :attr:`RECENT_WINDOW` so the agent's latest
                conversation is found however old it is.

        Returns:
            ``(session, is_live, queued_prompt_count, last_exchange_at)`` tuples.
            Sub-agent sessions are shown under their parent.
        """
        now = now or datetime.now(UTC)
        activity = func.coalesce(self.model.last_activity_at, self.model.started_at)
        live = and_(
            self.model.ended_at.is_(None),
            activity >= now - self.ACTIVE_WINDOW,
        )
        queued = (
            select(func.count(models.AgentControlCommand.id))
            .where(
                models.AgentControlCommand.runtime_session_id == self.model.id,
                models.AgentControlCommand.status == "pending",
                models.AgentControlCommand.kind == "command",
            )
            .correlate(self.model)
            .scalar_subquery()
        )
        is_live = case((live, True), else_=False)
        activity_model = models.RuntimeSessionActivity
        # A session nobody talked in (the agent's onboarding or presence
        # session, a harness that started and exited) is not a conversation.
        has_conversation = (
            select(activity_model.id)
            .where(
                activity_model.runtime_session_id == self.model.id,
                activity_model.activity_type.in_(self.CONVERSATION_ACTIVITY_TYPES),
            )
            .correlate(self.model)
            .exists()
        )
        # Keep presence and tool activity out of the conversation timestamp.
        # PostgreSQL can probe the account/session timestamp index after LIMIT.
        kind = activity_model.metadata_["kind"].astext
        last_exchange = (
            select(activity_model.timestamp)
            .where(
                activity_model.account_id == account_id,
                activity_model.runtime_session_id == self.model.id,
                or_(
                    activity_model.activity_type == "user_prompt",
                    and_(
                        activity_model.activity_type == "transcript_message",
                        activity_model.metadata_["role"].astext.in_(
                            ("user", "assistant")
                        ),
                    ),
                    and_(
                        activity_model.activity_type == "agent_control_message",
                        kind.is_distinct_from("interrupt"),
                        kind.is_distinct_from("operator_note"),
                        activity_model.metadata_["source"].astext.is_distinct_from(
                            "agent_control_progress"
                        ),
                    ),
                ),
            )
            .order_by(activity_model.timestamp.desc())
            .limit(1)
            .correlate(self.model)
            .scalar_subquery()
        )
        query = db.query(self.model, is_live, queued, last_exchange).filter(
            self.model.account_id == account_id,
            self.model.session_source_type.in_(self.CONTROLLABLE_SOURCE_TYPES),
            self.model.parent_session_id.is_(None),
            has_conversation,
        )
        if agent_source is not None:
            # Same two identities as ``session_managed_agent``: the session's
            # own source, then its runtime principal (ids may carry ":suffix").
            source_type, source_id = agent_source
            query = query.filter(
                or_(
                    and_(
                        self.model.session_source_type == source_type,
                        or_(
                            self.model.session_source_id == source_id,
                            self.model.session_source_id.startswith(f"{source_id}:"),
                        ),
                    ),
                    and_(
                        self.model.runtime_principal_type == source_type,
                        or_(
                            self.model.runtime_principal_id == source_id,
                            self.model.runtime_principal_id.startswith(f"{source_id}:"),
                        ),
                    ),
                )
            )
        if status == "live":
            query = query.filter(live)
        else:
            if status == "recent" or agent_source is None:
                query = query.filter(activity >= now - self.RECENT_WINDOW)
            if status == "recent":
                query = query.filter(~live)
        rows = (
            query.order_by(is_live.desc(), activity.desc(), self.model.id)
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [(row[0], bool(row[1]), int(row[2] or 0), row[3]) for row in rows]

    def set_desktop_endpoint(
        self,
        db: Session,
        *,
        runtime_session: RuntimeSession,
        desktop_endpoint_id: Optional[str],
    ) -> RuntimeSession:
        """Record (or clear) the desktop endpoint a session names (#1568).

        Args:
            db: Database session.
            runtime_session: Session row, already scoped to the caller.
            desktop_endpoint_id: Host ``endpoint_id`` or endpoint row id;
                blank or None clears the link.

        Returns:
            The refreshed session row.
        """
        value = (desktop_endpoint_id or "").strip() or None
        runtime_session.desktop_endpoint_id = value
        db.commit()
        db.refresh(runtime_session)
        return runtime_session

    def count_active_sessions(self, db: Session, *, account_id: str) -> int:
        """Count active (non-ended) runtime sessions for an account."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.ended_at.is_(None),
                *_private_aliases(db, account_id),
            )
            .count()
        )

    def count_active_sessions_by_model(
        self,
        db: Session,
        *,
        account_id: str,
        ai_model_ids: Sequence[str],
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> dict[str, int]:
        """Count active runtime sessions per AI model in a single query.

        The Models page needs this number for every model on screen. Asking
        per model meant one request (and one pooled connection) per row; one
        grouped query answers the whole page.

        Filters match :meth:`list_account_sessions` with ``status="active"``
        and an ``ai_model_id``: sessions the account owns that have not ended
        and carry at least one gateway request for the model inside the
        window. Internal purposes are not excluded here either, so the count
        agrees with the per-model list the detail page shows.

        Args:
            db: Database session.
            account_id: Account whose sessions are counted.
            ai_model_ids: Models to count for. An empty sequence returns ``{}``
                without touching the database.
            start_date: Inclusive lower bound on gateway request timestamp.
            end_date: Exclusive upper bound on gateway request timestamp.

        Returns:
            Mapping of model id (as a string) to active session count. Models
            with no active sessions are absent.
        """
        model_ids = [str(model_id) for model_id in ai_model_ids]
        if not model_ids:
            return {}

        # Collapse repeated requests before joining sessions. The account,
        # model and timestamp bounds plus the session id are all covered by
        # ix_api_usage_account_model_ts. Keep the same all-history visibility
        # rules as the session list, including the verified owner exception.
        requests = select(ApiUsage.ai_model_id, ApiUsage.runtime_session_id).where(
            ApiUsage.account_id == account_id,
            ApiUsage.runtime_session_id.is_not(None),
            gateway_action_condition(),
            ApiUsage.ai_model_id.in_(model_ids),
        )
        if start_date is not None:
            requests = requests.where(ApiUsage.timestamp >= start_date)
        if end_date is not None:
            requests = requests.where(ApiUsage.timestamp < end_date)

        pairs = requests.distinct().subquery()
        rows = (
            db.query(pairs.c.ai_model_id, func.count().label("session_count"))
            .join(self.model, self.model.id == pairs.c.runtime_session_id)
            .filter(
                self.model.account_id == account_id,
                self.model.ended_at.is_(None),
                *_private_aliases(db, account_id),
            )
            .group_by(pairs.c.ai_model_id)
            .all()
        )
        return {str(row.ai_model_id): int(row.session_count or 0) for row in rows}

    def get_latest_by_principal(
        self,
        db: Session,
        *,
        account_id: str,
        principal_type: str,
        principal_id: str,
    ) -> Optional[RuntimeSession]:
        """Return the most recent runtime session for a given principal."""
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.session_source_type == principal_type,
                self.model.session_source_id.startswith(f"{principal_id}-")
                | (self.model.session_source_id == principal_id),
            )
            # PostgreSQL's now() default is shared within a transaction. Use
            # session start time, then identity, to order equal creation times.
            .order_by(
                self.model.created_at.desc(),
                self.model.started_at.desc(),
                self.model.id.desc(),
            )
            .first()
        )

    def count_active_by_principal(
        self,
        db: Session,
        *,
        account_id: str,
        principal_type: str,
        principal_id: str,
        now: Optional[datetime] = None,
    ) -> int:
        """Count the principal's sessions that are open and recently active.

        Active matches the console's "active now": not ended, with activity
        inside ``PRINCIPAL_ACTIVE_SESSION_WINDOW``. A session that was never
        ended but went quiet long ago does not count, so a principal is not
        treated as concurrent forever because of one abandoned session.

        Args:
            db: Database session.
            account_id: Account that owns the sessions.
            principal_type: Runtime principal type (the session source type).
            principal_id: Runtime principal id.
            now: Reference time, for tests. Defaults to the current time.

        Returns:
            int: Number of active sessions for the principal.
        """
        cutoff = (now or datetime.now(UTC)) - PRINCIPAL_ACTIVE_SESSION_WINDOW
        # Both ways a session names its principal count: the source-id form
        # ``get_latest_by_principal`` attributes to (``<id>`` or ``<id>-*``)
        # and the per-run principal form (``<id>:<run-id>``). Missing either
        # would undercount and let the latest session be guessed again.
        by_source = and_(
            self.model.session_source_type == principal_type,
            self.model.session_source_id.startswith(f"{principal_id}-")
            | (self.model.session_source_id == principal_id),
        )
        return int(
            db.query(func.count(self.model.id))
            .filter(
                self.model.account_id == account_id,
                or_(by_source, self._principal_condition(principal_type, principal_id)),
                self.model.ended_at.is_(None),
                self.model.last_activity_at >= cutoff,
            )
            .scalar()
            or 0
        )

    def get_account_session_summary(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_session_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        ai_model_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Return one runtime session with aggregated gateway usage."""
        # The session's own identity first (a primary-key read), so the usage
        # join can name it: matched through the correlated OR, Postgres read
        # every gateway row of the account (294k on the founder's) to keep
        # one session's 5.8k (#1689).
        source = (
            db.query(self.model.session_source_type, self.model.session_source_id)
            .filter(
                self.model.account_id == account_id,
                self.model.id == runtime_session_id,
                *_private_aliases(db, account_id, runtime_session_id),
            )
            .first()
        )
        if source is None:
            return None
        usage_join = self._usage_join_conditions(
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
            session=(
                runtime_session_id,
                source.session_source_type,
                source.session_source_id,
            ),
        )
        summary_columns_available = self._summary_columns_available(db)
        parent_session_id_available = self._parent_session_id_available(db)
        summary_column = (
            literal_column("runtime_session.summary")
            if summary_columns_available
            else literal(None)
        )
        summary_updated_at_column = (
            literal_column("runtime_session.summary_updated_at")
            if summary_columns_available
            else literal(None)
        )
        title_column = (
            literal_column("runtime_session.title")
            if summary_columns_available
            else literal(None)
        )
        title_request_count_column = (
            literal_column("runtime_session.title_request_count")
            if summary_columns_available
            else literal(None)
        )
        summary_failure_reason_available = self._summary_failure_reason_available(db)
        summary_failure_reason_column = (
            literal_column("runtime_session.summary_failure_reason")
            if summary_failure_reason_available
            else literal(None)
        )
        parent_session_id_column = (
            self.model.parent_session_id
            if parent_session_id_available
            else literal(None).label("parent_session_id")
        )
        row = (
            db.query(
                self.model.account_id,
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.alias,
                self.model.subagent_role,
                parent_session_id_column,
                self.model.runtime_principal_type,
                self.model.runtime_principal_id,
                self.model.runtime_principal_name,
                summary_column.label("summary"),
                summary_updated_at_column.label("summary_updated_at"),
                title_column.label("title"),
                title_request_count_column.label("title_request_count"),
                summary_failure_reason_column.label("summary_failure_reason"),
                self.model.started_at,
                self.model.last_activity_at,
                self.model.ended_at,
                self.model.turn_state,
                self.model.turn_started_at,
                self.model.turn_ended_at,
                self.model.turn_interrupted,
                self.model.legal_hold,
                self.model.cwd,
                self.model.terminal_location,
                self.model.start_directory,
                func.max(cast(ApiUsage.flow_id, String)).label("flow_id"),
                func.max(Flow.name).label("flow_name"),
                func.max(cast(ApiUsage.flow_execution_id, String)).label(
                    "flow_execution_id"
                ),
                func.max(usage_alias(db, account_id)).label("latest_model_alias"),
                func.max(ApiUsage.provider_name).label("latest_provider_name"),
                func.count(ApiUsage.id).label("request_count"),
                func.coalesce(
                    func.sum(case((ApiUsage.status_code < 400, 1), else_=0)), 0
                ).label("success_count"),
                func.coalesce(
                    func.sum(case((own_failure_condition(), 1), else_=0)), 0
                ).label("error_count"),
                func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label(
                    "prompt_tokens"
                ),
                func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
                func.count()
                .filter(
                    ApiUsage.total_tokens > 0,
                    ApiUsage.estimated_cost.is_(None),
                )
                .label("unpriced_requests"),
                func.sum(ApiUsage.estimated_cost).label("estimated_cost"),
                func.max(ApiUsage.timestamp).label("last_request_at"),
                *cache_split_columns(),
            )
            .select_from(self.model)
            .outerjoin(ApiUsage, usage_join)
            .outerjoin(Flow, ApiUsage.flow_id == Flow.id)
            .filter(
                self.model.account_id == account_id, self.model.id == runtime_session_id
            )
            .group_by(
                self.model.account_id,
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.alias,
                self.model.subagent_role,
                # PostgreSQL rejects a bound NULL constant in GROUP BY.
                *([parent_session_id_column] if parent_session_id_available else []),
                self.model.runtime_principal_type,
                self.model.runtime_principal_id,
                self.model.runtime_principal_name,
                *(
                    [
                        summary_column,
                        summary_updated_at_column,
                        title_column,
                        title_request_count_column,
                    ]
                    if summary_columns_available
                    else []
                ),
                *(
                    [summary_failure_reason_column]
                    if summary_failure_reason_available
                    else []
                ),
                self.model.started_at,
                self.model.last_activity_at,
                self.model.ended_at,
                self.model.turn_state,
                self.model.turn_started_at,
                self.model.turn_ended_at,
                self.model.turn_interrupted,
                self.model.legal_hold,
                self.model.cwd,
                self.model.terminal_location,
                self.model.start_directory,
            )
            .first()
        )
        if row is None:
            return None
        summary = self._row_to_summary(row)
        summary["unpriced_requests"] = row.unpriced_requests
        latest_usage = _latest_gateway_usage_for_session(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
        )
        if latest_usage is not None:
            summary["latest_model_alias"] = latest_usage.latest_model_alias
            summary["latest_provider_name"] = latest_usage.latest_provider_name
            summary["last_request_at"] = latest_usage.last_request_at
        self._attach_imported_usage(
            db,
            account_id=account_id,
            items=[summary],
            start_date=start_date,
            end_date=end_date,
            ai_model_id=ai_model_id,
        )
        return summary

    def _attach_imported_usage(
        self,
        db: Session,
        *,
        account_id: str,
        items: list[dict[str, Any]],
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        ai_model_id: Optional[str],
    ) -> None:
        """Add imported ledger totals to a bounded page without counting requests.

        Imported lifecycle records do not measure model requests. Cost uses the
        ledger's reconciled-over-estimated precedence within the requested window.
        """
        if not items:
            return
        usage_crud = CRUDApiUsage(ApiUsage)
        columns = ("prompt_tokens", "completion_tokens", "total_tokens")
        measured_usage = or_(
            ApiUsage.meta_data["event_type"].astext.is_(None),
            ApiUsage.meta_data["event_type"].astext == "usage",
        )
        query = db.query(
            ApiUsage.runtime_session_id,
            func.count(ApiUsage.id).filter(measured_usage).label("records"),
            *(func.sum(getattr(ApiUsage, key)).label(key) for key in columns),
            *cache_split_columns(),
            func.count(ApiUsage.estimated_cost).filter(measured_usage).label("priced"),
            usage_crud._imported_cost_sum(
                account_id=account_id,
                start_date=start_date or datetime.min,
                end_date=end_date or datetime.max,
            ).label("estimated_cost"),
        ).filter(
            ApiUsage.account_id == account_id,
            ApiUsage.runtime_session_id.in_([item["id"] for item in items]),
            ApiUsage.action_type == "imported_usage",
        )
        if start_date is not None:
            query = query.filter(ApiUsage.timestamp >= start_date)
        if end_date is not None:
            query = query.filter(ApiUsage.timestamp < end_date)
        if ai_model_id is not None:
            query = query.filter(ApiUsage.ai_model_id == ai_model_id)
        imported = {
            str(row.runtime_session_id): row
            for row in query.group_by(ApiUsage.runtime_session_id).all()
        }
        for item in items:
            row = imported.get(item["id"])
            gateway = bool(item["total_requests"])
            item["usage_source"] = "gateway" if gateway else "none"
            gateway_priced = not gateway or (
                item["cost_is_known"] and not item["unpriced_requests"]
            )
            item["cost_is_known"] = gateway and gateway_priced
            if row is None:
                continue
            item["usage_source"] = "mixed" if gateway else "imported"
            item["cost_is_known"] = (
                (gateway or row.records > 0)
                and gateway_priced
                and row.priced == row.records
            )
            for key in columns:
                item[key] = (item.get(key) or 0) + (getattr(row, key) or 0)
            for key, value in cache_split_from_row(row).items():
                item[key] = (item.get(key) or 0) + value
            item["estimated_cost"] += float(row.estimated_cost or 0)
            item["total_requests"] = None

    def _summary_failure_reason_available(self, db: Session) -> bool:
        """Return whether the summary failure reason column exists."""
        return "summary_failure_reason" in self._runtime_session_columns(db)

    @staticmethod
    def _runtime_session_columns(db: Session) -> frozenset[str]:
        """Return the runtime_session column names for this bind, cached."""
        bind = db.get_bind()
        if bind is None:
            bind = db.bind
        if bind is None:
            return frozenset()
        cache_key = id(bind)
        cached = _runtime_session_columns_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            names = frozenset(
                column["name"]
                for column in inspect(bind).get_columns("runtime_session")
            )
        except Exception:
            names = frozenset()
        _runtime_session_columns_cache[cache_key] = names
        return names

    @staticmethod
    def _summary_columns_available(db: Session) -> bool:
        """Return whether the runtime session summary migration has been applied."""
        return _SUMMARY_COLUMN_NAMES.issubset(
            CRUDRuntimeSession._runtime_session_columns(db)
        )

    @staticmethod
    def _parent_session_id_available(db: Session) -> bool:
        """Return whether the parent_session_id migration has been applied.

        This column lands in a later revision than the summary set, so it has
        its own probe. Selecting it against a not-yet-migrated schema 500s
        every list and detail request.
        """
        return "parent_session_id" in CRUDRuntimeSession._runtime_session_columns(db)

    @staticmethod
    def _usage_join_conditions(
        *,
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        ai_model_id: Optional[str] = None,
        session: Optional[tuple[Any, Optional[str], Optional[str]]] = None,
    ):
        """Join conditions from a runtime session to its gateway usage rows.

        Args:
            start_date: Inclusive lower bound on usage timestamps.
            end_date: Exclusive upper bound on usage timestamps.
            ai_model_id: Only usage of this model.
            session: ``(id, session_source_type, session_source_id)`` of the
                one session being read. Its values go into the match as
                constants, so each half is an index lookup instead of a
                filter over the account's usage.

        Returns:
            The SQLAlchemy join condition.
        """
        if session is not None:
            session_id, source_type, source_id = session
            session_match: Any = ApiUsage.runtime_session_id == session_id
            if source_type == "flow_execution" and source_id:
                try:
                    execution_id = uuid.UUID(str(source_id))
                except ValueError:
                    execution_id = None
                if execution_id is not None:
                    session_match = or_(
                        session_match, ApiUsage.flow_execution_id == execution_id
                    )
        else:
            legacy_flow_execution_match = and_(
                RuntimeSession.session_source_type == "flow_execution",
                ApiUsage.flow_execution_id.isnot(None),
                cast(ApiUsage.flow_execution_id, String)
                == RuntimeSession.session_source_id,
            )
            session_match = or_(
                ApiUsage.runtime_session_id == RuntimeSession.id,
                legacy_flow_execution_match,
            )
        conditions = [
            ApiUsage.account_id == RuntimeSession.account_id,
            ApiUsage.action_type == "model_gateway",
            session_match,
            # Exclude Preloop-internal usage (session optimization + title
            # generation) from the summed metrics so a session's token/cost/
            # request totals reflect only real agent traffic. This join is the
            # shared chokepoint for both ``get_account_session_summary`` and
            # ``list_account_sessions`` (via ``_account_sessions_query``), so a
            # single filter here fixes both aggregations. NULL-safe: rows with
            # NULL meta_data or NULL purpose are agent traffic and stay counted.
            _exclude_internal_usage_condition(),
        ]
        if start_date is not None:
            conditions.append(ApiUsage.timestamp >= start_date)
        if end_date is not None:
            conditions.append(ApiUsage.timestamp < end_date)
        if ai_model_id is not None:
            conditions.append(ApiUsage.ai_model_id == ai_model_id)
        return and_(*conditions)

    @staticmethod
    def _row_to_summary(row) -> dict[str, Any]:
        now = datetime.now(UTC)
        observations = [
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
            for value in (row.last_request_at, row.last_activity_at, row.started_at)
            if value is not None
        ]
        last_observed_at = max(observations) if observations else None

        terminal = getattr(row, "terminal_location", None) or {}
        pane_closed = (
            terminal.get("pane_closed_at") or terminal.get("state") == "closed"
        )
        if row.ended_at is not None or pane_closed:
            activity_status = "ended"
            is_active_now = False
        elif (
            row.session_source_type in {"claude_code", "codex"}
            and ":" not in row.session_source_id
            and row.runtime_principal_id == row.session_source_id
            and row.runtime_principal_type == row.session_source_type
        ):
            activity_status = "device"
            is_active_now = False
        elif getattr(row, "turn_state", None) in {"your_turn", "ended"}:
            activity_status = "idle"
            is_active_now = False
        elif (
            last_observed_at is not None
            and (now - last_observed_at) <= CRUDRuntimeSession.ACTIVE_WINDOW
        ):
            activity_status = "active_now"
            is_active_now = True
        else:
            activity_status = "idle"
            is_active_now = False

        return {
            "account_id": str(row.account_id),
            "id": str(row.id),
            "session_source_type": row.session_source_type,
            "session_source_id": row.session_source_id,
            "session_reference": row.session_reference,
            "alias": row.alias,
            "subagent_role": getattr(row, "subagent_role", None),
            "parent_session_id": (
                str(row.parent_session_id)
                if row.parent_session_id is not None
                else None
            ),
            "runtime_principal_type": row.runtime_principal_type,
            "runtime_principal_id": row.runtime_principal_id,
            "runtime_principal_name": row.runtime_principal_name,
            "summary": row.summary,
            "summary_updated_at": row.summary_updated_at,
            "summary_failure_reason": getattr(row, "summary_failure_reason", None),
            "title": row.title,
            "title_request_count": (
                int(row.title_request_count)
                if row.title_request_count is not None
                else None
            ),
            "started_at": row.started_at,
            "last_activity_at": row.last_activity_at,
            "ended_at": row.ended_at,
            "flow_id": row.flow_id,
            "flow_name": row.flow_name,
            "flow_execution_id": row.flow_execution_id,
            "latest_model_alias": row.latest_model_alias,
            "latest_provider_name": row.latest_provider_name,
            "is_active_now": is_active_now,
            "activity_status": activity_status,
            "turn_state": getattr(row, "turn_state", None),
            "turn_started_at": getattr(row, "turn_started_at", None),
            "turn_ended_at": getattr(row, "turn_ended_at", None),
            "turn_interrupted": getattr(row, "turn_interrupted", None),
            "cwd": getattr(row, "cwd", None),
            "terminal_location": getattr(row, "terminal_location", None),
            "start_directory": getattr(row, "start_directory", None),
            "total_requests": int(row.request_count or 0),
            "successful_requests": int(row.success_count or 0),
            "failed_requests": int(row.error_count or 0),
            "prompt_tokens": int(row.prompt_tokens or 0),
            "completion_tokens": int(row.completion_tokens or 0),
            "total_tokens": int(row.total_tokens or 0),
            **cache_split_from_row(row),
            "cost_is_known": row.estimated_cost is not None,
            "estimated_cost": float(row.estimated_cost or 0.0),
            "last_request_at": row.last_request_at,
            "legal_hold": bool(getattr(row, "legal_hold", False)),
        }


crud_runtime_session = CRUDRuntimeSession(RuntimeSession)
