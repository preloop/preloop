"""CRUD operations for ApprovalRequest model."""

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Union
from uuid import UUID
from sqlalchemy import (
    ColumnElement,
    Text,
    and_,
    cast,
    false,
    func,
    literal,
    literal_column,
    not_,
    or_,
)
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH, array
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Query, Session, aliased, selectinload
from sqlalchemy.future import select

from preloop.models import models

from ..models.approval_request import ApprovalRequest
from preloop.utils.approval_origin import (
    EXTERNAL_GRANT_MARKER,
    FOREIGN_CALL_MARKERS,
    REGISTRY_SOURCE,
)

from .base import CRUDBase
from .owner_consent import visible_approval

__all__ = ["EXTERNAL_GRANT_MARKER"]

NOTE_PENDING_APPROVAL_LIMIT = 3


class NoteApprovalLimitError(ValueError):
    """The sender already has enough live approvals queued for this target."""


def seeds_rule(row: ApprovalRequest, now: datetime | None = None) -> bool:
    """Whether a rule can still be drafted from this call.

    The one check behind the Inbox row, the approval page and the rule editor.
    A call nobody answered in time has no decision a rule could repeat, so its
    tool gets a blank rule instead. So does a call with changed arguments.

    Args:
        row: The held call.
        now: The instant to judge the deadline at.

    Returns:
        True for a decided call, and for a waiting one before its deadline.
    """
    if getattr(row, "argument_edits", None):
        # A person wrote what this call says. It shows neither what the agent
        # asks for nor what is fine to allow every time.
        return False
    if row.status != "pending":
        return row.status in ("approved", "declined", "denied")
    if row.expires_at is None:
        return True
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > (now or datetime.now(timezone.utc))


def ensure_note_approval_capacity(
    db: Session,
    *,
    account_id: str,
    author_agent_id: Any,
    note_facts: dict[str, Any],
) -> None:
    """Bound pending requests without spending the note delivery allowance.

    The caller must hold the account halt lock until the new request commits,
    so concurrent creators cannot all pass the capacity check.
    """
    target_key = (
        "note_target_runtime_session_id"
        if note_facts.get("note_target_runtime_session_id")
        else "note_target_managed_agent_id"
    )
    target_id = note_facts.get(target_key)
    if not author_agent_id or not target_id:
        raise ValueError("Note approvals require a resolved sender and target")
    pending = (
        db.query(models.ApprovalRequest.id)
        .filter(
            models.ApprovalRequest.account_id == account_id,
            models.ApprovalRequest.managed_agent_id == author_agent_id,
            models.ApprovalRequest.tool_name == "send_note",
            models.ApprovalRequest.status == "pending",
            or_(
                models.ApprovalRequest.expires_at.is_(None),
                models.ApprovalRequest.expires_at > datetime.utcnow(),
            ),
            models.ApprovalRequest.rule_context["note_facts"][target_key].as_string()
            == str(target_id),
        )
        .limit(NOTE_PENDING_APPROVAL_LIMIT)
        .all()
    )
    if len(pending) >= NOTE_PENDING_APPROVAL_LIMIT:
        raise NoteApprovalLimitError(
            "Resolve an existing note approval for this target before asking again."
        )


def local_prompt_outcome(row: Any) -> Optional[Literal["ran", "unknown"]]:
    """What became of an expired request that its agent asked again itself.

    Args:
        row: Request with its status and rule context loaded.

    Returns:
        ``ran`` when the agent reported that the call ran, ``unknown`` when it
        did not, or None when no agent asked again.
    """
    context = row.rule_context if isinstance(row.rule_context, dict) else {}
    if row.status != "expired" or context.get("asked_locally_on_expiry") is not True:
        return None
    return "ran" if context.get("local_run") else "unknown"


def _escape_like(text: str) -> str:
    """Escape LIKE wildcards so a search for ``50%`` matches literally."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sent_before_deadline(value: str | None, deadline: datetime) -> bool:
    """Compare a worker-stamped UTC receipt with the request's naive UTC deadline."""
    if not value:
        return False
    try:
        posted = datetime.fromisoformat(value)
    except ValueError:
        return False
    if posted.tzinfo:
        posted = posted.astimezone(timezone.utc).replace(tzinfo=None)
    return posted < deadline


class CRUDApprovalRequest(CRUDBase[ApprovalRequest]):
    """CRUD operations for ApprovalRequest model."""

    def approved_parks(
        self, db: Session, *, account_id: Any, execution_ids: Sequence[UUID]
    ) -> List[ApprovalRequest]:
        """Approved requests these runs were parked on, newest first.

        Args:
            db: Database session.
            account_id: Account that owns the runs.
            execution_ids: Parked flow executions.

        Returns:
            Requests with their tool configuration loaded.
        """
        parked = models.FlowExecution
        return (
            db.query(ApprovalRequest)
            .join(parked, parked.park_request_id == ApprovalRequest.id)
            .options(selectinload(ApprovalRequest.tool_configuration))
            .filter(
                parked.id.in_(list(execution_ids)),
                ApprovalRequest.account_id == account_id,
                ApprovalRequest.status == "approved",
                visible_approval(None),
            )
            .order_by(ApprovalRequest.requested_at.desc(), ApprovalRequest.id)
            .all()
        )

    def active_voter(
        self, db: Session, *, account_id: UUID, user_id: UUID
    ) -> models.User | None:
        """Reload a decision's human membership inside the vote transaction."""
        return db.scalar(
            select(models.User)
            .join(models.Person, models.User.person_id == models.Person.id)
            .join(models.Account, models.User.account_id == models.Account.id)
            .where(
                models.User.id == user_id,
                models.User.account_id == account_id,
                models.User.is_active.is_(True),
                models.Person.identity_status == "active",
                models.Account.is_active.is_(True),
            )
            .execution_options(populate_existing=True)
            .with_for_update(read=True, of=(models.User, models.Person))
        )

    def workflow_routes_to(
        self,
        db: Session,
        request: models.ApprovalRequest,
        user: models.User,
        *,
        for_vote: bool = False,
    ) -> bool:
        """Check the current recipients of a workflow, independent of status.

        A vote holds the route through commit. Notice delivery only reads it.
        Escalation adds recipients once triggered. An unnamed workflow remains
        open to account deciders.
        """
        if request.account_id != user.account_id or not user.is_active:
            return False
        query = select(models.ApprovalWorkflow).where(
            models.ApprovalWorkflow.id == request.approval_workflow_id,
            models.ApprovalWorkflow.account_id == request.account_id,
        )
        if for_vote:
            query = query.with_for_update(read=True)
        workflow = db.scalar(query.execution_options(populate_existing=True))
        if workflow is None:
            return False
        users = list(workflow.approver_user_ids or ())
        teams = list(workflow.approver_team_ids or ())
        if not users and not teams:
            return True
        if request.escalation_triggered_at is not None:
            users.extend(workflow.escalation_user_ids or ())
            teams.extend(workflow.escalation_team_ids or ())
        if user.id in users:
            return True
        if not teams:
            return False
        membership = (
            select(models.TeamMembership.id)
            .join(models.Team, models.Team.id == models.TeamMembership.team_id)
            .where(
                models.TeamMembership.user_id == user.id,
                models.Team.id.in_(teams),
                models.Team.account_id == request.account_id,
            )
            .limit(1)
        )
        if for_vote:
            membership = membership.with_for_update(read=True)
        return db.scalar(membership) is not None

    def _chat_receipts(self, db: Session, account_id: UUID) -> Query:
        """Join notification work to its request, within the owning account."""
        work = models.ChatWork
        request_id = func.coalesce(
            work.payload["slack_approval"].as_string(),
            work.payload["approval_request_id"].as_string(),
        )
        return (
            db.query(self.model.id)
            .join(work, request_id == cast(self.model.id, Text))
            .filter(
                self.model.account_id == account_id,
                work.account_id == account_id,
                or_(
                    work.event_id.like("approval:%"), work.event_id.like("slack-test:%")
                ),
            )
        )

    def chat_delivery_states(
        self, db: Session, account_id: UUID, request_ids: list[UUID]
    ) -> dict[UUID, str]:
        """Classify confirmed posts and definitive failures for one page."""
        if not request_ids:
            return {}
        work = models.ChatWork
        posted = work.provider_message_id.is_not(None)
        late = func.coalesce(work.payload["posted_after_expiry"].as_boolean(), False)
        rows = (
            self._chat_receipts(db, account_id)
            .filter(self.model.id.in_(request_ids))
            .group_by(self.model.id)
            .add_columns(
                self.model.expires_at,
                func.bool_or(and_(posted, ~late)),
                func.min(work.updated_at).filter(posted, ~late),
                func.min(work.payload["delivered_at"].as_string()).filter(
                    posted, ~late
                ),
                func.bool_or(and_(posted, late)),
                func.bool_and(work.status.in_(("failed", "cancelled"))),
            )
        )
        result = {}
        for key, deadline, posted, updated, sent_at, posted_late, failed in rows:
            # Old channel receipts have a message ID but no first-post timestamp.
            # An update before the deadline also proves that the post existed then.
            if posted and (
                deadline is None
                or updated < deadline
                or _sent_before_deadline(sent_at, deadline)
            ):
                result[key] = "sent"
            elif posted_late and not posted:
                result[key] = "late"
            elif failed and not posted:
                result[key] = "failed"
        return result

    def pending_chat_failures(
        self, db: Session, account_id: UUID, *, viewer_id: UUID | None = None
    ) -> list[dict[str, Any]]:
        """Count pending requests whose every delivery to a provider failed."""
        work, conn = models.ChatWork, models.ChatConnection
        failures = (
            self._chat_receipts(db, account_id)
            .join(conn, conn.id == work.connection_id)
            .filter(
                self.model.status == "pending",
                conn.account_id == account_id,
                visible_approval(viewer_id),
            )
            .group_by(self.model.id, conn.provider)
            .having(
                func.bool_and(
                    and_(
                        work.provider_message_id.is_(None),
                        work.status.in_(("failed", "cancelled")),
                    )
                )
            )
            .add_columns(
                conn.provider,
                func.min(work.updated_at).label("since"),
                func.min(work.last_error).label("reason"),
            )
            .subquery()
        )
        return [
            dict(
                provider=provider,
                reason=reason or "Check the connection and send a test approval.",
                since=since.replace(tzinfo=timezone.utc),
                count=count,
            )
            for provider, reason, since, count in db.query(
                failures.c.provider,
                failures.c.reason,
                func.min(failures.c.since),
                func.count(),
            )
            .group_by(failures.c.provider, failures.c.reason)
            .order_by(func.min(failures.c.since))
        ]

    def requiring_credential_check(
        self,
        db: Session,
        *,
        account_id: UUID,
        ids: list[UUID],
        api_key_id: UUID | None = None,
        requester_session_digest: str | None = None,
    ) -> list[models.ApprovalRequest]:
        """Find same-credential and unattributed legacy requests in a batch."""
        credential = (
            self.model.api_key_id == api_key_id
            if api_key_id is not None
            else self.model.requester_session_digest == requester_session_digest
        )
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.id.in_(ids),
                or_(
                    credential,
                    and_(
                        self.model.api_key_id.is_(None),
                        self.model.requester_session_digest
                        == self.model.UNKNOWN_LEGACY_REQUESTER,
                    ),
                ),
            )
            .all()
        )

    def detach_loaded_result(
        self, db: Union[Session, AsyncSession], request: ApprovalRequest
    ) -> ApprovalRequest:
        """Preserve loaded scalar values before a read transaction rolls back."""
        db.expunge(request)
        return request

    def due_timeout_approvals(self, db: Session, *, now: datetime) -> list[UUID]:
        """Find overdue opt-in requests whose deadlines are not frozen."""
        halt = models.AccountHalt
        frozen = (
            select(halt.id)
            .where(
                halt.account_id == self.model.account_id,
                halt.scope == "tools",
                halt.is_active.is_(True),
                self.model.expires_at >= func.timezone("UTC", halt.activated_at),
            )
            .exists()
        )
        return [
            row.id
            for row in db.query(self.model.id)
            .filter(
                self.model.status == "pending",
                self.model.timeout_decision == "approve",
                self.model.expires_at <= now,
                ~frozen,
            )
            .order_by(self.model.expires_at, self.model.id)
            .limit(200)
        ]

    def get_for_update(self, db: Session, request_id: UUID) -> ApprovalRequest | None:
        """Read one request and lock it until the transaction ends.

        Args:
            db: Database session.
            request_id: The request, already authorized by the caller.

        Returns:
            The current row, or None when it is gone.
        """
        return db.scalar(
            select(self.model)
            .where(self.model.id == request_id)
            .with_for_update(of=self.model)
            .execution_options(populate_existing=True)
        )

    def unanswered_local_prompt(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        tool_use_id: Any,
    ) -> UUID | None:
        """Find the expired prompt of one call that Claude Code also asked.

        Args:
            db: Database session.
            account_id: Owning account.
            runtime_session_id: Session the call belongs to.
            tool_use_id: Claude Code's id of the call.

        Returns:
            The request id, or None when no prompt names this call or its run
            is already recorded.
        """
        context = self.model.rule_context
        return db.scalar(
            select(self.model.id)
            .where(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.status == "expired",
                context["local_tool_use_id"].astext == str(tool_use_id),
                ~context.has_key("local_run"),
            )
            .limit(1)
        )

    def expire_stale_pending(
        self,
        db: Session,
        *,
        account_id: Optional[str] = None,
        execution_id: Optional[str] = None,
        now: Optional[datetime] = None,
        commit: bool = True,
        visibility: ColumnElement[bool] | None = None,
    ) -> int:
        """Mark pending approval requests past their expiry as expired."""
        from .account_halt import crud_account_halt

        now = now or datetime.utcnow()
        query = db.query(self.model.account_id).filter(
            self.model.status == "pending",
            self.model.timeout_decision == "decline",
            self.model.expires_at <= now,
        )
        if visibility is not None:
            query = query.filter(visibility)
        if account_id:
            query = query.filter(self.model.account_id == account_id)
        if execution_id:
            query = query.filter(self.model.execution_id == execution_id)
        accounts = sorted({row[0] for row in query.all()}, key=str)
        expired = 0
        for owner in accounts:
            crud_account_halt.lock_account(db, account_id=owner)
            halted = crud_account_halt.get_for_scope(
                db, account_id=owner, scope="tools"
            )
            pending = db.query(self.model).filter(
                self.model.account_id == owner,
                self.model.status == "pending",
                self.model.timeout_decision == "decline",
                self.model.expires_at <= now,
            )
            if visibility is not None:
                pending = pending.filter(visibility)
            if execution_id:
                pending = pending.filter(self.model.execution_id == execution_id)
            # Desktop control requests (#1567) expire through the approvals
            # service so the denial is applied and audited; the view's own
            # close settles any that nobody decided.
            pending = pending.filter(self.model.tool_name != "desktop_control")
            if halted is not None and halted.is_active:
                # A halt cannot revive approvals whose deadline already passed.
                pending = pending.filter(
                    self.model.expires_at < halted.activated_at.replace(tzinfo=None)
                )
            # The sealed original is deleted on every terminal status,
            # including this bulk expiry. update_approval_request does the
            # same for a single row; a query.update() would leave the
            # ciphertext on the expired row.
            from sqlalchemy.orm.attributes import flag_modified

            from preloop.services.sensitive_data.reference import (
                strip_sealed_original,
            )

            from .runtime_session_turn_state import release_approval_wait

            pending_rows = pending.all()
            from .chat import crud_chat

            crud_chat.wake_approval_copies(db, owner, [row.id for row in pending_rows])
            for row in pending_rows:
                cleaned, removed = strip_sealed_original(
                    getattr(row, "tool_args", None)
                )
                if removed:
                    row.tool_args = cleaned
                    flag_modified(row, "tool_args")
            expired += pending.update(
                {"status": "expired", "resolved_at": self.model.expires_at},
                synchronize_session="fetch",
            )
            release_approval_wait(
                db, [getattr(row, "runtime_session_id", None) for row in pending_rows]
            )
        if commit:
            db.commit()
        return int(expired)

    def restore_halted_deadlines(
        self,
        db: Session,
        *,
        account_id: Union[UUID, str],
        activated_at: datetime,
        deactivated_at: datetime,
    ) -> int:
        """Restore remaining timeout once when tools resume, even without polls.

        Caller holds the account lock. Pending requests created during the halt
        retain their full original timeout; already-expired requests stay expired.
        """
        from sqlalchemy import func

        start = activated_at.astimezone(timezone.utc).replace(tzinfo=None)
        end = deactivated_at.astimezone(timezone.utc).replace(tzinfo=None)
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.status == "pending",
                self.model.expires_at >= start,
                self.model.requested_at <= end,
            )
            .update(
                {
                    self.model.expires_at: self.model.expires_at
                    + (end - func.greatest(self.model.requested_at, start))
                },
                synchronize_session=False,
            )
        )

    def period_records(
        self,
        db: Session,
        *,
        account_id: UUID,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[tuple[models.ApprovalRequest, bool]]:
        """Read a bounded period with consent payloads marked for omission."""
        row = models.ApprovalRequest
        return list(
            db.execute(
                select(row, visible_approval(None))
                .where(
                    row.account_id == account_id,
                    row.requested_at >= start,
                    row.requested_at < end,
                )
                .order_by(row.requested_at, row.id)
                .limit(limit)
            ).tuples()
        )

    def visible_ids(
        self, db: Session, *, ids: list[UUID], account_id: UUID, viewer_id: UUID | None
    ) -> set[UUID]:
        """Scope a selection before credential checks or decision processing."""
        return set(
            db.scalars(
                select(self.model.id).where(
                    self.model.id.in_(ids),
                    self.model.account_id == account_id,
                    visible_approval(viewer_id),
                )
            )
        )

    def tool_sources(
        self, db: Session, account_id: UUID, rows: list[models.ApprovalRequest]
    ) -> dict[UUID, str]:
        """Resolve a page of tool origins without guessing from ambiguous names."""
        config = models.ToolConfiguration
        ids = {row.tool_configuration_id for row in rows if row.tool_configuration_id}
        if not ids:
            return {}
        return {
            key: source
            for key, source in db.execute(
                select(config.id, config.tool_source).where(
                    config.account_id == account_id, config.id.in_(ids)
                )
            )
        }

    def marked_destructive(
        self, db: Session, account_id: UUID, rows: list[models.ApprovalRequest]
    ) -> set[UUID]:
        """Find the requests whose own server marks the called tool destructive.

        Args:
            db: Database session.
            account_id: Account that owns the requests.
            rows: One page of requests.

        Returns:
            The ids of requests for a tool with ``destructiveHint: true``.
        """
        if not rows:
            return set()
        config, server, tool = (
            models.ToolConfiguration,
            models.MCPServer,
            models.MCPTool,
        )
        called = func.coalesce(config.upstream_name, self.model.tool_name)
        return set(
            db.scalars(
                select(self.model.id)
                .outerjoin(
                    config,
                    and_(
                        config.id == self.model.tool_configuration_id,
                        config.account_id == account_id,
                    ),
                )
                .join(
                    server,
                    and_(
                        server.account_id == account_id,
                        or_(
                            server.id == config.mcp_server_id,
                            and_(
                                config.mcp_server_id.is_(None),
                                server.name == self.model.server_name,
                            ),
                        ),
                    ),
                )
                .join(
                    tool,
                    and_(
                        tool.mcp_server_id == server.id,
                        or_(
                            tool.name == called,
                            server.tool_prefix + "_" + tool.name == called,
                        ),
                    ),
                )
                .where(
                    self.model.account_id == account_id,
                    self.model.id.in_([row.id for row in rows]),
                    tool.annotations.contains({"destructiveHint": True}),
                )
            )
        )

    def get_visible(
        self, db: Session, *, request_id: UUID, account_id: UUID, viewer_id: UUID | None
    ) -> ApprovalRequest | None:
        """Read a single approval within both account and consent scope."""
        return db.scalar(
            select(self.model).where(
                self.model.id == request_id,
                self.model.account_id == account_id,
                visible_approval(viewer_id),
            )
        )

    def get_by_token(
        self,
        db: Session,
        *,
        token: str,
    ) -> Optional[ApprovalRequest]:
        """Get approval request by approval token."""
        return (
            db.query(self.model)
            .filter(self.model.approval_token == token, visible_approval(None))
            .first()
        )

    def get_by_id_and_token(
        self,
        db: Session,
        *,
        request_id: str,
        token: str,
    ) -> Optional[ApprovalRequest]:
        """Get approval request by ID and token (for public token-based access).

        Args:
            db: Database session
            request_id: Approval request ID
            token: Approval token

        Returns:
            Approval request if found and token matches, None otherwise
        """
        return (
            db.query(self.model)
            .options(selectinload(self.model.approval_workflow))
            .filter(
                self.model.id == request_id,
                self.model.approval_token == token,
                visible_approval(None),
            )
            .first()
        )

    def get_multi_by_execution(
        self,
        db: Session,
        *,
        execution_id: str,
        account_id: Optional[str] = None,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> list[ApprovalRequest]:
        """Get approval requests for a specific execution."""
        query = db.query(self.model).filter(self.model.execution_id == execution_id)

        if account_id:
            query = query.filter(self.model.account_id == account_id)

        if status:
            query = query.filter(self.model.status == status)

        return (
            query.order_by(self.model.requested_at.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

    def stale_pending_cutoff(
        self, db: Session, *, account_id: Union[UUID, str]
    ) -> Optional[datetime]:
        """Return the halt time that freezes pending deadlines, if any.

        A pending request whose deadline passed counts as expired, except when
        a tools halt was active before that deadline: the halt froze it. This
        mirrors the rule ``expire_stale_pending`` applies when it writes.

        Args:
            db: Database session.
            account_id: Account whose tools halt is checked.

        Returns:
            The naive UTC activation time of an active tools halt, or None.
        """
        from .account_halt import crud_account_halt

        halted = crud_account_halt.get_for_scope(
            db, account_id=account_id, scope="tools"
        )
        if halted is None or not halted.is_active:
            return None
        return halted.activated_at.replace(tzinfo=None)

    def _stale_pending(self, now: datetime, halt_cutoff: Optional[datetime]) -> Any:
        """SQL predicate for pending rows the expiry sweep would expire."""
        clause = and_(
            self.model.status == "pending",
            self.model.timeout_decision == "decline",
            self.model.expires_at <= now,
            # Desktop control requests expire through the approvals service.
            self.model.tool_name != "desktop_control",
        )
        if halt_cutoff is not None:
            clause = and_(clause, self.model.expires_at < halt_cutoff)
        return clause

    def is_stale_pending(
        self,
        row: ApprovalRequest,
        *,
        now: datetime,
        halt_cutoff: Optional[datetime],
    ) -> bool:
        """Whether a loaded row is pending past a deadline the sweep would expire.

        Args:
            row: Loaded approval request.
            now: Naive UTC reference time.
            halt_cutoff: Result of :meth:`stale_pending_cutoff`.

        Returns:
            True when a read should present the row as expired.
        """
        expires_at = row.expires_at
        if row.status != "pending" or expires_at is None:
            return False
        if row.tool_name == "desktop_control" or row.timeout_decision == "approve":
            return False
        expires_at = expires_at.replace(tzinfo=None)
        if expires_at > now:
            return False
        return halt_cutoff is None or expires_at < halt_cutoff

    def _account_query(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        visibility: ColumnElement[bool],
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        runtime_session_id: Optional[Union[UUID, str]] = None,
        tool_name: Optional[str] = None,
        search: Optional[str] = None,
        now: Optional[datetime] = None,
        halt_cutoff: Optional[datetime] = None,
        not_voted_by: Optional[Union[UUID, str]] = None,
        decided_for: UUID | None = None,
        uncollected_human_items: bool = False,
        inbox_recipient: Any = None,
    ) -> "Query[ApprovalRequest]":
        """The account's requests with the list filters applied, unordered.

        When ``now`` is given, a status filter uses the effective status: a
        pending request past its deadline matches ``expired``, not
        ``pending``, before the periodic sweep has written it.

        ``not_voted_by`` drops requests that user already voted on, so a page
        of requests waiting on other approvers cannot crowd out the ones that
        still wait on this user.
        """
        query = db.query(self.model).filter(
            self.model.account_id == account_id, visibility
        )

        if execution_id:
            query = query.filter(self.model.execution_id == execution_id)

        if runtime_session_id:
            query = query.filter(
                self.model.runtime_session_id == str(runtime_session_id)
            )

        # Inbox has its own strict deadline predicate, including requests
        # without a deadline. The sweep's nullable comparison would drop those.
        if inbox_recipient is not None:
            now = now or datetime.now(timezone.utc).replace(tzinfo=None)
            query = query.filter(
                self.model.status == "pending",
                or_(self.model.expires_at.is_(None), self.model.expires_at > now),
                inbox_recipient,
            )
            if status and status != "pending":
                return query.filter(false())
        elif status == "decided":
            # Match the history group before counting or paging. A recorded
            # vote can leave a request pending for the other approvers.
            history: list[ColumnElement[bool]] = [
                self.model.status.in_(("approved", "declined", "expired", "cancelled"))
            ]
            if now is not None:
                history.append(self._stale_pending(now, halt_cutoff))
            if decided_for is not None:
                history.extend(
                    self.model.responses.contains(
                        [{"user_id": str(decided_for), "decision": decision}]
                    )
                    for decision in ("approved", "declined")
                )
            query = query.filter(or_(*history))
        elif status and now is not None and status in ("pending", "expired"):
            stale = self._stale_pending(now, halt_cutoff)
            if status == "pending":
                query = query.filter(self.model.status == "pending", ~stale)
            else:
                query = query.filter(or_(self.model.status == "expired", stale))
        elif status:
            query = query.filter(self.model.status == status)

        if tool_name:
            query = query.filter(self.model.tool_name == tool_name)

        if uncollected_human_items:
            # Mirror human_items.answer_is_owed before paging. In-band and
            # record-only answers never receive a pickup acknowledgement.
            mode = self.model.tool_args[("continuation", "mode")].astext
            stopped = self.model.rule_context["caller_stopped_at"].astext
            # The wait of an ``ask_user`` call ended, or its caller left.
            wait_ended = self.model.rule_context["wait_ended_at"].astext
            query = query.filter(
                self.model.status.in_(("approved", "declined")),
                self.model.item_kind.is_not(None),
                self.model.picked_up_at.is_(None),
                or_(
                    and_(
                        self.model.defaulted_at.is_not(None),
                        # A default applied when the window of a waiting call
                        # closed went back to that call.
                        or_(
                            self.model.answered_via.is_distinct_from("default"),
                            self.model.timeout_decision != "approve",
                        ),
                    ),
                    mode == "resume",
                    and_(
                        func.coalesce(func.nullif(mode, ""), "waiting") == "waiting",
                        or_(
                            stopped != "",
                            wait_ended != "",
                            self.model.dialog_shown.is_not(None),
                        ),
                    ),
                ),
            )

        if not_voted_by:
            query = query.filter(
                or_(
                    self.model.responses.is_(None),
                    ~self.model.responses.contains([{"user_id": str(not_voted_by)}]),
                )
            )

        if search and search.strip():
            # The console's search box: tool, summary, agent, execution,
            # reasoning and the arguments, as the browser used to match them.
            pattern = f"%{_escape_like(search.strip())}%"
            query = query.filter(
                or_(
                    self.model.tool_name.ilike(pattern, escape="\\"),
                    self.model.summary.ilike(pattern, escape="\\"),
                    self.model.managed_agent_name.ilike(pattern, escape="\\"),
                    self.model.execution_id.ilike(pattern, escape="\\"),
                    self.model.agent_reasoning.ilike(pattern, escape="\\"),
                    cast(self.model.tool_args, Text).ilike(pattern, escape="\\"),
                )
            )
        return query

    def get_multi_by_account(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        viewer_id: UUID | None = None,
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        runtime_session_id: Optional[Union[UUID, str]] = None,
        tool_name: Optional[str] = None,
        search: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
        now: Optional[datetime] = None,
        halt_cutoff: Optional[datetime] = None,
        not_voted_by: Optional[Union[UUID, str]] = None,
        decided_for: UUID | None = None,
        uncollected_human_items: bool = False,
        inbox_recipient: Any = None,
    ) -> list[ApprovalRequest]:
        """Get approval requests for an account with optional filters.

        ``runtime_session_id`` narrows to one agent conversation, which is what
        a live session view needs: without it the only way to answer "what is
        THIS session waiting on" is to page the whole account and filter in
        the browser. It is ANDed with ``account_id`` (never replacing it), so
        naming another account's session returns nothing rather than that
        account's approvals.

        Expiry is handled by explicit sweep callers via ``expire_stale_pending``;
        keeping this method read-only avoids hidden UPDATE+COMMIT work on list
        endpoints. Pass ``now`` (and ``halt_cutoff``) so a status filter
        treats unswept stale requests as expired.
        """
        query = self._account_query(
            db,
            account_id=account_id,
            visibility=visible_approval(viewer_id),
            execution_id=execution_id,
            status=status,
            runtime_session_id=runtime_session_id,
            tool_name=tool_name,
            search=search,
            now=now,
            halt_cutoff=halt_cutoff,
            not_voted_by=not_voted_by,
            decided_for=decided_for,
            uncollected_human_items=uncollected_human_items,
            inbox_recipient=inbox_recipient,
        )
        return (
            query.options(
                selectinload(self.model.approval_workflow).load_only(
                    models.ApprovalWorkflow.account_id,
                    models.ApprovalWorkflow.require_reason,
                )
            )
            .order_by(self.model.requested_at.desc(), self.model.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

    def count_by_account(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        viewer_id: UUID | None = None,
        execution_id: Optional[str] = None,
        status: Optional[str] = None,
        runtime_session_id: Optional[Union[UUID, str]] = None,
        tool_name: Optional[str] = None,
        search: Optional[str] = None,
        now: Optional[datetime] = None,
        halt_cutoff: Optional[datetime] = None,
        not_voted_by: Optional[Union[UUID, str]] = None,
        decided_for: UUID | None = None,
        uncollected_human_items: bool = False,
        inbox_recipient: Any = None,
    ) -> int:
        """How many rows ``get_multi_by_account`` pages over, same filters."""
        query = self._account_query(
            db,
            account_id=account_id,
            visibility=visible_approval(viewer_id),
            execution_id=execution_id,
            status=status,
            runtime_session_id=runtime_session_id,
            tool_name=tool_name,
            search=search,
            now=now,
            halt_cutoff=halt_cutoff,
            not_voted_by=not_voted_by,
            decided_for=decided_for,
            uncollected_human_items=uncollected_human_items,
            inbox_recipient=inbox_recipient,
        )
        return int(
            query.with_entities(func.count(self.model.id)).order_by(None).scalar() or 0
        )

    def asks_question(self) -> Any:
        """The SQL twin of ``ApprovalRequest.asks_question``. Never NULL."""
        model = self.model
        source = func.coalesce(model.rule_context["tool_source"].astext, "")
        return and_(
            model.tool_name == "ask_user",
            or_(
                source == "builtin",
                and_(
                    source == "",
                    func.coalesce(model.rule_context["source"].astext, "")
                    != REGISTRY_SOURCE,
                    not_(model.tool_args.has_any(array(FOREIGN_CALL_MARKERS))),
                ),
            ),
        )

    def did_not_run(self) -> Any:
        """The SQL twin of ``ApprovalRequest.did_not_run``."""
        model = self.model
        return and_(
            model.status == "approved",
            model.item_kind.is_(None),
            ~self.asks_question(),
            model.tool_result.is_(None),
            func.coalesce(model.rule_context["caller_stopped_at"].astext, "") != "",
        )

    def awaiting_poll(self) -> Any:
        """The SQL twin of ``ApprovalRequest.awaiting_poll``."""
        model = self.model
        return and_(
            model.status.in_(("pending", "approved")),
            model.item_kind.is_(None),
            ~self.asks_question(),
            model.tool_result.is_(None),
            func.coalesce(model.rule_context["mcp_execution"].astext, "") == "poll",
            func.coalesce(model.rule_context["caller_stopped_at"].astext, "") == "",
        )

    def call_states(self, db: Session, rows: Any) -> dict[Any, tuple[bool, bool]]:
        """Which of these approved calls never ran, or wait for their agent.

        Args:
            db: Database session.
            rows: Requests the caller may read, with id and status loaded.

        Returns:
            ``(did_not_run, awaiting_poll)`` by request id, for approved rows.
        """
        ids = [row.id for row in rows if row.status == "approved"]
        if not ids:
            return {}
        return {
            row.id: (bool(row.did_not_run), bool(row.awaiting_poll))
            for row in db.query(
                self.model.id,
                self.did_not_run().label("did_not_run"),
                self.awaiting_poll().label("awaiting_poll"),
            ).filter(self.model.id.in_(ids))
        }

    def released(self) -> Any:
        """Approved calls that went on to run.

        A held call runs as soon as its waiting caller hears the approval. It
        does not run when that caller had gone, nor while an agent that polls
        for the answer has not collected it. A call that has only started
        proves nothing yet.
        """
        model = self.model
        return and_(
            model.status == "approved",
            ~self.did_not_run(),
            func.coalesce(model.tool_result["_executing"].astext, "") == "",
            or_(
                model.tool_result.is_not(None),
                func.coalesce(model.rule_context["mcp_execution"].astext, "") != "poll",
            ),
        )

    def waited(self) -> Any:
        """Calls whose waiting caller Preloop itself serves.

        It notices when such a caller hangs up. It cannot for the hook of a
        coding agent, so what became of those calls stays unknown.
        """
        source = self.model.rule_context["tool_source"].astext
        return func.coalesce(source, "").in_(("mcp", "builtin"))

    def refused(self) -> Any:
        """Calls that a person denied, as far as Preloop knows in time.

        A denial does not count when the caller had gone, nor when an agent
        polls for the answer, because nothing records that it was collected.
        """
        model = self.model
        return and_(
            model.status == "declined",
            self.decided_by_person(),
            model.item_kind.is_(None),
            ~self.asks_question(),
            func.coalesce(model.rule_context["caller_stopped_at"].astext, "") == "",
            func.coalesce(model.rule_context["mcp_execution"].astext, "") != "poll",
        )

    def decided_by_person(self) -> Any:
        """Requests a person decided, not a rule, a timeout or an AI approver."""
        model = self.model
        # A bare string binds as varchar; PostgreSQL has no
        # jsonb_path_exists(jsonb, varchar), so type it as jsonpath.
        recorded_response = func.jsonb_path_exists(
            model.responses,
            cast(
                '$[*] ? (@.user_id.type() == "string" && @.user_id != "" && '
                '(@.decision == "approved" || @.decision == "declined"))',
                JSONPATH,
            ),
        )
        recorded_event = (
            select(models.ApprovalEvent.id)
            .where(
                models.ApprovalEvent.account_id == model.account_id,
                models.ApprovalEvent.approval_request_id == model.id,
                models.ApprovalEvent.event_type == "vote_received",
            )
            .exists()
        )
        return and_(
            model.auto_approved_reason.is_(None),
            ~model.decided_by_ai,
            or_(recorded_response, recorded_event),
        )

    def stats_by_account(
        self, db: Session, *, account_id: UUID | str, viewer_id: UUID | None = None
    ) -> dict[str, Any]:
        """Counts, human approval rate inputs and mean response for the strip.

        One aggregate over the account's requests instead of the browser
        counting whatever page it happened to load.
        """
        model = self.model
        scope = (model.account_id == account_id, visible_approval(viewer_id))
        human = self.decided_by_person()
        decided = model.status.in_(["approved", "declined"])
        row = (
            db.query(
                func.count(model.id),
                func.count(model.id).filter(model.status == "pending"),
                func.count(model.id).filter(model.status == "approved"),
                func.count(model.id).filter(model.status == "declined"),
                func.count(model.id).filter(model.status == "expired"),
                func.count(model.id).filter(model.status == "cancelled"),
                func.count(model.id).filter(model.status == "approved", human),
                func.count(model.id).filter(model.status == "declined", human),
                func.count(model.id).filter(model.auto_approved_reason.isnot(None)),
                func.avg(
                    func.extract("epoch", model.resolved_at - model.requested_at)
                ).filter(decided, model.resolved_at.isnot(None)),
                # Probe the partial index once. Reading tool_args for every
                # request otherwise decompresses the whole account's payloads.
                select(model.id)
                .where(
                    *scope,
                    model.tool_args.op("->>")(
                        literal_column("'_preloop_native_delivery_warning'")
                    ).is_not(None),
                )
                .correlate(None)
                .exists(),
            )
            .filter(*scope)
            .one()
        )
        tools = [
            name
            for (name,) in db.query(model.tool_name)
            .filter(*scope)
            .distinct()
            .order_by(model.tool_name)
            .limit(500)
        ]
        avg_seconds = row[9]
        return {
            "total": row[0],
            "pending": row[1],
            "approved": row[2],
            "declined": row[3],
            "expired": row[4],
            "cancelled": row[5],
            "human_approved": row[6],
            "human_declined": row[7],
            "auto_approved_by_bypass": row[8],
            "has_native_delivery_warning": bool(row[10]),
            "avg_response_minutes": (
                round(float(avg_seconds) / 60) if avg_seconds is not None else None
            ),
            "tools": tools,
        }

    #: Written on requests cancelled because the execution that asked can
    #: no longer receive an answer.
    EXECUTION_ENDED_CANCEL_REASON = (
        "Cancelled because the execution ended before the approval was answered."
    )

    def cancel_pending_for_execution(
        self,
        db: Session,
        *,
        execution_id: str,
        reason: str = EXECUTION_ENDED_CANCEL_REASON,
        commit: bool = True,
    ) -> int:
        """Cancel pending requests whose execution can no longer be resumed.

        A terminal run (failed, cancelled, timed out) must not leave a
        question on the console that a human can answer into nothing. Only
        ``pending`` rows for this execution change. Already decided requests
        stay as they are.

        Returns:
            How many requests were cancelled.
        """
        from .runtime_session_turn_state import release_approval_wait

        now = datetime.utcnow()
        session_ids = [
            row[0]
            for row in db.query(self.model.runtime_session_id)
            .filter(
                self.model.execution_id == str(execution_id),
                self.model.status == "pending",
                self.model.runtime_session_id.isnot(None),
            )
            .all()
        ]
        cancelled = (
            db.query(self.model)
            .filter(
                self.model.execution_id == str(execution_id),
                self.model.status == "pending",
            )
            .update(
                {
                    "status": "cancelled",
                    "resolved_at": now,
                    "approver_comment": reason,
                },
                synchronize_session="fetch",
            )
        )
        release_approval_wait(db, session_ids)
        if commit:
            db.commit()
        return int(cancelled)

    def consume_native_grant(
        self,
        db: Session,
        *,
        request_id: Any,
        account_id: Any,
        marker_key: str,
        fingerprint: str,
        execution_id: str,
        rule_context: dict[str, Any] | None = None,
        workflow_id: Any = None,
        commit: bool = True,
    ) -> bool:
        """Spend one approved native command park, at most once.

        A native command that parked an unattended run is approved for one
        run of exactly that command. The resumed execution claims it with a
        conditional UPDATE on ``tool_result IS NULL`` (native approvals never
        cache a server-side result, so the column is free), which makes a
        second identical call go back through the rules instead of riding
        the same approval.

        Args:
            db: Database session.
            request_id: Approval request id.
            account_id: Owning account, so one account cannot spend another's.
            marker_key: ``tool_args`` key holding the park marker.
            fingerprint: Fingerprint of the command being run now.
            execution_id: Execution spending the grant (recorded).
            rule_context: Current matching policy.
            workflow_id: Explicit route on the current rule.
            commit: Commit the update.

        Returns:
            True when this call consumed the grant.
        """
        request = self.get(db, id=request_id, account_id=str(account_id))
        if (
            request is None
            or not same_approval_rule(request.rule_context, rule_context)
            or (workflow_id and str(workflow_id) != str(request.approval_workflow_id))
        ):
            return False
        count = (
            db.query(self.model)
            .filter(
                self.model.id == request_id,
                self.model.account_id == account_id,
                self.model.status == "approved",
                self.model.tool_result.is_(None),
                self.model.tool_args[marker_key]["fingerprint"].astext == fingerprint,
            )
            .update(
                {
                    "tool_result": {
                        "native_grant": {
                            "consumed_at": datetime.now(timezone.utc).isoformat(),
                            "execution_id": str(execution_id),
                        }
                    }
                },
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def by_ids(
        self, db: Session, *, account_id: Any, request_ids: Sequence[Any]
    ) -> List[ApprovalRequest]:
        """Read a few requests of one account by id.

        Args:
            db: Database session.
            account_id: Owning account.
            request_ids: The requests of one page.

        Returns:
            The requests found.
        """
        if not request_ids:
            return []
        return list(
            db.query(self.model).filter(
                self.model.account_id == account_id,
                self.model.id.in_(list(request_ids)),
            )
        )

    def claim_continuation(
        self,
        db: Session,
        *,
        request_id: Any,
        account_id: Any,
        key: str,
        claim: Dict[str, Any],
        commit: bool = True,
    ) -> bool:
        """Claim what a decision does next, before anything is sent.

        One conditional UPDATE on a decided request that has no claim yet,
        so two decisions, a retry or a second person start one session.

        Args:
            db: Database session.
            request_id: Approval request id.
            account_id: Owning account.
            key: ``rule_context`` key that holds the claim and the receipt.
            claim: What is recorded while the continuation is carried out.
            commit: Commit the update.

        Returns:
            True when this call holds the claim.
        """
        model = self.model
        count = (
            db.query(model)
            .filter(
                model.id == request_id,
                model.account_id == account_id,
                model.status.in_(("approved", "declined")),
                func.coalesce(model.rule_context[key].astext, "") == "",
            )
            .update(
                {
                    "rule_context": func.coalesce(
                        model.rule_context, cast({}, JSONB)
                    ).op("||")(cast({key: claim}, JSONB))
                },
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def store_continuation(
        self,
        db: Session,
        *,
        request_id: Any,
        account_id: Any,
        key: str,
        receipt: Dict[str, Any],
        commit: bool = True,
    ) -> None:
        """Replace the claim of a continuation with its receipt.

        Args:
            db: Database session.
            request_id: Approval request id.
            account_id: Owning account.
            key: ``rule_context`` key that holds the claim and the receipt.
            receipt: What the decision did next.
            commit: Commit the update.
        """
        model = self.model
        db.query(model).filter(
            model.id == request_id, model.account_id == account_id
        ).update(
            {
                "rule_context": func.coalesce(model.rule_context, cast({}, JSONB)).op(
                    "||"
                )(cast({key: receipt}, JSONB))
            },
            synchronize_session=False,
        )
        if commit:
            db.commit()

    def mint_late_grant(
        self,
        db: Session,
        *,
        request_id: Any,
        account_id: Any,
        marker_key: str,
        granted: Dict[str, Any],
        commit: bool = True,
    ) -> bool:
        """Turn a late approval of a native call into one single-use grant.

        One conditional UPDATE: the request must be approved, carry the
        fingerprint marker of its call, and must not have been used. A call
        that was still waiting and already took the approval has set
        ``tool_result``, so it cannot be granted a second run.

        Args:
            db: Database session.
            request_id: Approval request id.
            account_id: Owning account.
            marker_key: ``tool_args`` key of the call's fingerprint marker.
            granted: What is recorded under ``rule_context["late_grant"]``.
            commit: Commit the update.

        Returns:
            True when this call created the grant.
        """
        model = self.model
        count = (
            db.query(model)
            .filter(
                model.id == request_id,
                model.account_id == account_id,
                model.status == "approved",
                model.tool_result.is_(None),
                model.tool_args[marker_key]["fingerprint"].astext.isnot(None),
                func.coalesce(model.rule_context["late_grant"].astext, "") == "",
            )
            .update(
                {
                    "rule_context": func.coalesce(
                        model.rule_context, cast({}, JSONB)
                    ).op("||")(cast({"late_grant": granted}, JSONB))
                },
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def late_grant_candidates(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: Any,
        runtime_session_id: Any,
        tool_name: str,
        marker_key: str,
        fingerprint: str,
        max_age_seconds: int,
        rule_context: dict[str, Any] | None = None,
        workflow_id: Any = None,
    ) -> List[UUID]:
        """Late approvals that still allow exactly this call, oldest first.

        Bounded by the session and the hour: the same agent, the same
        session, the same tool and fingerprint, approved at most
        ``max_age_seconds`` ago, granted, and not yet used.

        Args:
            db: Database session.
            account_id: Owning account.
            managed_agent_id: Agent that makes the call now.
            runtime_session_id: Session that makes the call now.
            tool_name: Native tool name.
            marker_key: ``tool_args`` key of the fingerprint marker.
            fingerprint: Fingerprint of the call being made now.
            max_age_seconds: Oldest approval (by ``resolved_at``) still valid.

        Returns:
            Request ids to try to spend.
        """
        model = self.model
        oldest = datetime.utcnow() - timedelta(seconds=max(0, int(max_age_seconds)))
        rows = (
            db.query(model.id, model.rule_context)
            .filter(
                model.account_id == account_id,
                model.managed_agent_id == managed_agent_id,
                model.runtime_session_id == runtime_session_id,
                model.tool_name == tool_name,
                model.approval_workflow_id == workflow_id if workflow_id else True,
                model.status == "approved",
                model.tool_result.is_(None),
                model.resolved_at.isnot(None),
                model.resolved_at >= oldest,
                model.tool_args[marker_key]["fingerprint"].astext == fingerprint,
                func.coalesce(model.rule_context["late_grant"].astext, "") != "",
            )
            .order_by(model.resolved_at, model.id)
            .limit(5)
        )
        return [row[0] for row in rows if same_approval_rule(row[1], rule_context)]

    def mark_used_by_waiting_call(
        self,
        db: Session,
        *,
        request_id: Any,
        account_id: Any,
        marker_key: str,
        commit: bool = True,
    ) -> bool:
        """Record that the call that waited for this approval took it.

        Same conditional UPDATE as :meth:`consume_native_grant`, without the
        fingerprint: the waiting call is the call that was approved. After
        it, the approval can neither be granted late nor spent again.

        Args:
            db: Database session.
            request_id: Approval request id.
            account_id: Owning account.
            marker_key: ``tool_args`` key of the fingerprint marker.
            commit: Commit the update.

        Returns:
            True when this call recorded the use.
        """
        model = self.model
        count = (
            db.query(model)
            .filter(
                model.id == request_id,
                model.account_id == account_id,
                model.status == "approved",
                model.tool_result.is_(None),
                model.tool_args[marker_key]["fingerprint"].astext.isnot(None),
            )
            .update(
                {
                    "tool_result": {
                        "native_grant": {
                            "consumed_at": datetime.now(timezone.utc).isoformat(),
                            "by": "waiting_call",
                        }
                    }
                },
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def find_external_grant(
        self,
        db: Session,
        *,
        account_id: Any,
        managed_agent_id: Any,
        tool_name: str,
        fingerprint: str,
        source: str,
        max_age_seconds: int,
    ) -> Optional[ApprovalRequest]:
        """Latest open or spendable approval for one external tool call.

        An external runtime cannot wait for a person, so the call is blocked
        and the identical retry is let through once the request is approved.
        This returns the newest request of this agent and tool whose
        ``tool_args`` carry :data:`EXTERNAL_GRANT_MARKER` with this
        fingerprint and that is still pending (not past ``expires_at``) or
        approved and not yet spent. Declined, cancelled and expired requests
        are never returned, so they can never allow a call. An approved,
        unspent request is returned before a pending one, so a later duplicate
        cannot mask a decision already made. The marker's ``source`` must equal
        ``source``.

        Args:
            db: Database session.
            account_id: Owning account.
            managed_agent_id: Agent that made the call.
            tool_name: Tool name as the runtime reported it.
            fingerprint: Fingerprint of the tool name and arguments.
            source: Tool source that created the grant.
            max_age_seconds: Approved rows resolved longer ago are expired
                grants and are ignored, so they cannot mask a pending one.

        Returns:
            The request, or None.
        """
        now = datetime.utcnow()
        oldest = now - timedelta(seconds=max(0, int(max_age_seconds)))
        model = self.model
        return (
            db.query(model)
            .filter(
                model.account_id == account_id,
                model.managed_agent_id == managed_agent_id,
                model.tool_name == tool_name,
                model.tool_args[EXTERNAL_GRANT_MARKER]["fingerprint"].astext
                == fingerprint,
                model.tool_args[EXTERNAL_GRANT_MARKER]["source"].astext == source,
                or_(
                    and_(
                        model.status == "pending",
                        or_(model.expires_at.is_(None), model.expires_at > now),
                    ),
                    and_(
                        model.status == "approved",
                        model.tool_result.is_(None),
                        model.resolved_at.isnot(None),
                        model.resolved_at >= oldest,
                    ),
                ),
            )
            .order_by(
                (model.status == "approved").desc(),
                model.requested_at.desc(),
                model.id.desc(),
            )
            .first()
        )

    def consume_external_grant(
        self,
        db: Session,
        *,
        request_id: Any,
        account_id: Any,
        fingerprint: str,
        max_age_seconds: int,
        source: str,
        commit: bool = True,
    ) -> bool:
        """Spend one approved external tool call, at most once.

        Same technique as :meth:`consume_native_grant`: a conditional UPDATE
        on ``status='approved' AND tool_result IS NULL`` and the stored
        fingerprint, so two concurrent identical retries let exactly one
        through. An approval resolved more than ``max_age_seconds`` ago is
        not spent.

        Args:
            db: Database session.
            request_id: Approval request id.
            account_id: Owning account, so one account cannot spend another's.
            fingerprint: Fingerprint of the call being made now.
            max_age_seconds: Oldest approval (by ``resolved_at``) still valid.
            source: Tool source that must have created the grant.
            commit: Commit the update.

        Returns:
            True when this call consumed the grant.
        """
        now = datetime.utcnow()
        oldest = now - timedelta(seconds=max(0, int(max_age_seconds)))
        count = (
            db.query(self.model)
            .filter(
                self.model.id == request_id,
                self.model.account_id == account_id,
                self.model.status == "approved",
                self.model.tool_result.is_(None),
                self.model.resolved_at.isnot(None),
                self.model.resolved_at >= oldest,
                self.model.tool_args[EXTERNAL_GRANT_MARKER]["fingerprint"].astext
                == fingerprint,
                self.model.tool_args[EXTERNAL_GRANT_MARKER]["source"].astext == source,
            )
            .update(
                {
                    "tool_result": {
                        "external_grant": {
                            "consumed_at": datetime.now(timezone.utc).isoformat()
                        }
                    }
                },
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def approved_for_correlation(
        self, db: Session, *, account_id: Any, correlation_id: Optional[str]
    ) -> Optional[UUID]:
        """Id of an ``approved`` request of this account for one tool call.

        ``require_approval`` returns success whether or not a person
        decided; an approved row with the call's correlation id is the
        evidence that one did.

        Args:
            db: Database session.
            account_id: Owning account.
            correlation_id: The tool call's correlation id.

        Returns:
            The request id, or None when no approved request exists.
        """
        if not correlation_id:
            return None
        return (
            db.query(self.model.id)
            .filter(
                self.model.account_id == account_id,
                self.model.status == "approved",
                self.model.correlation_id == str(correlation_id),
            )
            .order_by(self.model.id)
            .limit(1)
            .scalar()
        )


# Create instance
crud_approval_request = CRUDApprovalRequest(ApprovalRequest)


# Async helper functions
async def account_for_window(
    db: AsyncSession, account_id: UUID | str
) -> models.Account | None:
    """Load the account that supplies inherited defaults and the deadline cap."""
    try:
        key = UUID(str(account_id))
    except ValueError:
        return None
    return await db.get(models.Account, key)


async def flow_for_window(
    db: AsyncSession, execution_id: UUID, account_id: UUID
) -> models.Flow | None:
    """Find the calling execution's flow only within the approval account."""
    result = await db.execute(
        select(models.Flow)
        .join(models.FlowExecution, models.FlowExecution.flow_id == models.Flow.id)
        .where(
            models.FlowExecution.id == execution_id,
            models.Flow.account_id == account_id,
        )
    )
    return result.scalars().first()


async def get_approval_request_async(
    db: Session, request_id: UUID
) -> Optional[ApprovalRequest]:
    """Async: Retrieve an approval request by its ID.

    Eagerly loads the approval_workflow relationship to avoid lazy loading
    issues in async context.

    Args:
        db: The async database session.
        request_id: The ID of the approval request.

    Returns:
        The approval request object if found, otherwise None.
    """
    result = await db.execute(
        select(ApprovalRequest)
        .where(ApprovalRequest.id == request_id)
        .options(selectinload(ApprovalRequest.approval_workflow))
    )
    return result.scalar_one_or_none()


async def awaiting_decision_async(db: Session, request_id: UUID) -> bool:
    """Async: Read from the database whether a person can still decide.

    Selects columns, not the entity, so an instance the session loaded before
    another session's vote cannot answer with its old status.

    Args:
        db: The async database session.
        request_id: The ID of the approval request.

    Returns:
        True while the request is pending and its deadline has not passed. A
        tools halt freezes the deadline, so the request stays open past it.
    """
    row = (
        await db.execute(
            select(
                ApprovalRequest.status,
                ApprovalRequest.expires_at,
                ApprovalRequest.account_id,
            ).where(ApprovalRequest.id == request_id)
        )
    ).one_or_none()
    if row is None or row.status != "pending":
        return False
    if row.expires_at is None or row.expires_at > datetime.utcnow():
        return True
    from .account_halt import crud_account_halt

    return await db.run_sync(
        lambda sync_db: crud_account_halt.approval_frozen(
            sync_db, row.account_id, row.expires_at
        )
    )


async def get_approval_request_for_update_async(
    db: Session, request_id: UUID
) -> Optional[ApprovalRequest]:
    """Async: Retrieve an approval request by its ID with row-level locking.

    Uses SELECT ... FOR UPDATE to prevent concurrent modifications.
    This should be used when updating the responses field to avoid
    lost updates from concurrent votes.

    Eagerly loads the approval_workflow relationship to avoid lazy loading
    issues in async context.

    Args:
        db: The async database session.
        request_id: The ID of the approval request.

    Returns:
        The approval request object if found, otherwise None.
    """
    # Always lock account before approval, matching halt/deadline transitions.
    account_id = await db.scalar(
        select(models.ApprovalRequest.account_id).where(
            models.ApprovalRequest.id == request_id
        )
    )
    if account_id is None:
        return None
    from .account_halt import crud_account_halt

    await db.run_sync(
        lambda session: crud_account_halt.lock_account(session, account_id=account_id)
    )
    result = await db.execute(
        select(ApprovalRequest)
        .where(ApprovalRequest.id == request_id)
        .options(selectinload(ApprovalRequest.approval_workflow))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def lock_plain_requests_async(
    db: AsyncSession, *, account_id: UUID, request_ids: Sequence[UUID]
) -> dict[UUID, models.ApprovalRequest]:
    """Lock the named requests that nothing but their caller depends on.

    The account is locked first, like for a single decision. A request of a
    run, one that a run is parked on, a private consent and one that is handed
    to another system are left out: closing those has effects of its own.

    Args:
        db: The async database session.
        account_id: The account that owns the requests.
        request_ids: The requests.

    Returns:
        The locked requests by id, with their workflow loaded.
    """
    from .account_halt import crud_account_halt

    await db.run_sync(
        lambda session: crud_account_halt.lock_account(session, account_id=account_id)
    )
    model = models.ApprovalRequest
    result = await db.execute(
        select(model)
        .where(
            model.account_id == account_id,
            model.id.in_(request_ids),
            model.execution_id.is_(None),
            model.external_handoff_state.is_(None),
            ~select(models.FlowExecution.id)
            .where(models.FlowExecution.park_request_id == model.id)
            .exists(),
            ~select(models.OwnerConsent.id)
            .where(models.OwnerConsent.approval_request_id == model.id)
            .exists(),
        )
        .options(selectinload(model.approval_workflow))
        .order_by(model.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in result.scalars()}


async def get_replay_events_async(
    db: AsyncSession, request_id: UUID
) -> list[models.ApprovalEvent]:
    """Load the timeline after the caller has been authorized for this request."""
    result = await db.execute(
        select(models.ApprovalEvent)
        .where(models.ApprovalEvent.approval_request_id == request_id)
        .order_by(models.ApprovalEvent.timestamp)
    )
    return list(result.scalars())


async def get_replay_request_async(
    db: AsyncSession, *, request_id: UUID, account_id: str
) -> Optional[models.ApprovalRequest]:
    """Lock an account-owned replay and load its workflow and tool identity."""
    from .account_halt import crud_account_halt

    await db.run_sync(
        lambda session: crud_account_halt.lock_account(session, account_id=account_id)
    )
    result = await db.execute(
        select(models.ApprovalRequest)
        .where(
            models.ApprovalRequest.id == request_id,
            models.ApprovalRequest.account_id == account_id,
            # A private consent is never a replayable tool call.
            visible_approval(None),
        )
        .options(
            selectinload(models.ApprovalRequest.approval_workflow),
            selectinload(models.ApprovalRequest.tool_configuration),
        )
        .with_for_update()
    )
    return result.scalar_one_or_none()


async def is_approval_continuation(
    db: AsyncSession,
    *,
    request: models.ApprovalRequest,
    flow_id: str,
    execution_id: str,
    user_id: str,
) -> bool:
    """Verify the committed human park link and the original credential owner.

    Args:
        db: Session holding the approval lock.
        request: Account-scoped approval being polled.
        flow_id: Flow from the authenticated runtime credential.
        execution_id: Execution bound to that credential.
        user_id: User behind the polling credential.

    Returns:
        Whether this execution continues this user's parked call, directly or
        after further parks of the same run.
    """
    from . import crud_flow_execution

    if not request.api_key_id or not request.execution_id:
        return False
    try:
        original = UUID(str(request.execution_id))
        resumed = UUID(str(execution_id))
        flow = UUID(str(flow_id))
        owner = UUID(str(user_id))
    except ValueError:
        return False

    parked = models.FlowExecution
    continuation = aliased(models.FlowExecution)
    key = models.ApiKey
    # A continuation can park again, so follow the committed links. Every hop
    # stays in this flow; the last one is checked against the parked run below.
    first, hop = aliased(models.FlowExecution), aliased(models.FlowExecution)
    chain = (
        select(first.resume_execution_id.label("id"), literal(1).label("depth"))
        .where(first.id == original, first.flow_id == flow)
        .cte("continuations", recursive=True)
    )
    chain = chain.union_all(
        select(hop.resume_execution_id, chain.c.depth + 1).where(
            hop.id == chain.c.id,
            hop.flow_id == flow,
            hop.parked_at.is_not(None),
            hop.resume_execution_id.is_not(None),
            chain.c.depth < crud_flow_execution.MAX_PARK_CHAIN_LINKS,
        )
    )
    # The original key is normally inactive by now. Its ownership survives
    # rotation, while the runtime session and execution principal both change.
    result = await db.execute(
        select(parked.id)
        .join(continuation, continuation.id.in_(select(chain.c.id)))
        .join(models.Flow, models.Flow.id == parked.flow_id)
        .join(key, key.id == request.api_key_id)
        .where(
            parked.id == original,
            parked.park_request_id == request.id,
            parked.parked_at.is_not(None),
            or_(
                parked.park_kind == crud_flow_execution.PARK_KIND_HUMAN,
                parked.park_kind.is_(None),
            ),
            continuation.id == resumed,
            continuation.flow_id == flow,
            continuation.root_execution_id.is_not_distinct_from(
                parked.root_execution_id
            ),
            continuation.parent_execution_id.is_not_distinct_from(
                parked.parent_execution_id
            ),
            continuation.delegation_depth == parked.delegation_depth,
            parked.flow_id == flow,
            models.Flow.account_id == request.account_id,
            key.account_id == request.account_id,
            key.user_id == owner,
            key.context_data.op("->>")("flow_id") == str(flow),
            key.context_data.op("->>")("flow_execution_id") == str(original),
        )
    )
    return result.scalar_one_or_none() is not None


#: ``rule_context`` key: when the caller of a held call disconnected. The call
#: then runs only when its agent asks again.
CALLER_LEFT_AT = "caller_left_at"
#: ``rule_context`` key: when a waiting call was told to ask again later.
HANDED_OFF_AT = "handed_off_at"
#: ``rule_context`` key: digest of the call, to find it when it is repeated.
CALL_DIGEST = "mcp_call_digest"
#: How long after an approval the repeated call may still collect it.
RETRY_WINDOW = timedelta(hours=1)


def same_approval_rule(original: Any, current: Any) -> bool:
    """Compare the policy binding, excluding delivery and caller state."""
    before = original if isinstance(original, dict) else {}
    after = current if isinstance(current, dict) else {}
    return all(
        before.get(key) == after.get(key)
        for key in (
            "rule_id",
            "expression",
            "expression_type",
            "priority",
            "also_matched_rule_ids",
            "approval_behavior",
        )
    )


def joined_by_retry(request: Any) -> bool:
    """Whether the same call, made again by its agent, takes this request.

    Args:
        request: The approval request.

    Returns:
        True while its caller is gone or was told to ask again, and the call
        has not run.
    """
    context = request.rule_context or {}
    return bool(
        getattr(request, "awaiting_poll", None) is True
        and context.get(CALL_DIGEST)
        and (context.get(CALLER_LEFT_AT) or context.get(HANDED_OFF_AT))
    )


async def hand_off_pending_call(
    db: AsyncSession, request_id: UUID, *, digest: Optional[str] = None
) -> Optional[models.ApprovalRequest]:
    """Transfer execution to the polling client while the decision is pending.

    Args:
        db: Async session.
        request_id: The request the call waits on.
        digest: Digest of the call, so a repeat of it finds this request.

    Returns:
        The request, or None when it was decided in the meantime.
    """
    request = await get_approval_request_for_update_async(db, request_id)
    if request is None or request.status != "pending":
        return None
    request.rule_context = {
        **(request.rule_context or {}),
        "mcp_execution": "poll",
        HANDED_OFF_AT: datetime.now(timezone.utc).isoformat(),
        **({CALL_DIGEST: digest} if digest else {}),
    }
    await db.commit()
    await db.refresh(request)
    return request


async def hand_over_changed_call(
    db: AsyncSession, request_id: UUID, *, digest: Optional[str] = None
) -> bool:
    """Let the claim of the status tool run a corrected call.

    The waiting call cannot run it: it holds the original arguments. From here
    on the request is a call that nobody ran yet, so a caller that disconnects
    now still finds it when it asks again.

    Args:
        db: Async session.
        request_id: The approved request.
        digest: Digest of the original call, so a repeat of it finds this one.

    Returns:
        Whether the call can be run now. False when it ran or was given up.
    """
    request = await get_approval_request_for_update_async(db, request_id)
    if (
        request is None
        or request.status != "approved"
        or not request.argument_edits
        or request.tool_result is not None
        or (request.rule_context or {}).get("caller_stopped_at")
    ):
        await db.rollback()
        return False
    request.rule_context = {
        **(request.rule_context or {}),
        "mcp_execution": "poll",
        HANDED_OFF_AT: datetime.now(timezone.utc).isoformat(),
        **({CALL_DIGEST: digest} if digest else {}),
    }
    await db.commit()
    return True


async def mark_caller_stopped(
    db: AsyncSession, request_id: UUID
) -> Optional[models.ApprovalRequest]:
    """Record the end of a blocked MCP call independently of the human vote."""
    request = await get_approval_request_for_update_async(db, request_id)
    if (
        request is None
        or request.tool_result is not None
        or (request.rule_context or {}).get("mcp_execution") == "poll"
    ):
        return None
    request.rule_context = {
        **(request.rule_context or {}),
        "caller_stopped_at": datetime.now(timezone.utc).isoformat(),
    }
    session_id = request.runtime_session_id
    if session_id is not None:
        from .runtime_session_turn_state import release_approval_wait

        # Nothing waits for this decision any more, so the session must not
        # keep reading "waiting for approval".
        await db.flush()
        await db.run_sync(lambda sync_db: release_approval_wait(sync_db, [session_id]))
    await db.commit()
    await db.refresh(request)
    return request


async def mark_caller_left(
    db: AsyncSession, request_id: UUID, *, digest: str
) -> Optional[models.ApprovalRequest]:
    """Record that the caller of a held call disconnected.

    The request stays open, or stays approved, and the call runs when its
    agent asks again: by the status of this request, or by the same call.

    Args:
        db: Async session.
        request_id: The request the call waited on.
        digest: Digest of the call.

    Returns:
        The request, or None when the call ran, was refused, or already waits
        for its agent to ask again.
    """
    request = await get_approval_request_for_update_async(db, request_id)
    if (
        request is None
        or request.status not in ("pending", "approved")
        or request.tool_result is not None
        or (request.rule_context or {}).get("mcp_execution") == "poll"
    ):
        return None
    request.rule_context = {
        **(request.rule_context or {}),
        "mcp_execution": "poll",
        CALLER_LEFT_AT: datetime.now(timezone.utc).isoformat(),
        CALL_DIGEST: digest,
    }
    session_id = request.runtime_session_id
    if session_id is not None:
        from .runtime_session_turn_state import release_approval_wait

        await db.flush()
        await db.run_sync(lambda sync_db: release_approval_wait(sync_db, [session_id]))
    await db.commit()
    await db.refresh(request)
    return request


async def left_call(
    db: AsyncSession,
    *,
    account_id: Any,
    digest: str,
    tool_name: str,
    tool_configuration_id: UUID,
    approval_workflow_id: UUID,
    managed_agent_id: Any,
    api_key_id: Any,
    runtime_session_id: Any,
    execution_id: Any,
    same_key: bool = False,
) -> Optional[UUID]:
    """Find the request that an identical call of this caller left behind.

    Args:
        db: Async session.
        account_id: Account of the caller.
        digest: Digest of the call.
        tool_name: The tool.
        tool_configuration_id: Its configuration, so its server too.
        approval_workflow_id: The route the call needs now.
        managed_agent_id: The agent that calls, or None.
        api_key_id: Its credential, which stands for the agent without one.
        runtime_session_id: The session that calls, if it has one.
        execution_id: The flow run that calls, if any.
        same_key: Also require the same credential.

    Returns:
        The request id, or None. The caller still has to take it with
        :func:`rejoin_call`, which checks it again under its lock.
    """
    row = models.ApprovalRequest
    if managed_agent_id is None and api_key_id is None:
        return None
    asker = [row.managed_agent_id.is_not_distinct_from(managed_agent_id)]
    if managed_agent_id is None or same_key:
        asker.append(row.api_key_id == api_key_id)
    from preloop.config import settings

    now = datetime.utcnow()
    # No request is open for longer than this, so none that still counts is
    # older. It keeps the search within the index on the time asked.
    oldest = timedelta(seconds=int(settings.approval_max_window_seconds)) + RETRY_WINDOW
    found: Optional[UUID] = await db.scalar(
        select(row.id)
        .where(
            row.account_id == account_id,
            row.status.in_(("pending", "approved")),
            row.requested_at >= now - oldest,
            row.tool_name == tool_name,
            row.tool_configuration_id == tool_configuration_id,
            or_(
                row.approval_workflow_id == approval_workflow_id,
                # A correction moved this one to the route the changed call
                # needs. The repeat is still the call it began with.
                row.argument_edits[0]["route"].astext == str(approval_workflow_id),
            ),
            *asker,
            row.runtime_session_id.is_not_distinct_from(runtime_session_id),
            row.execution_id.is_not_distinct_from(
                str(execution_id) if execution_id else None
            ),
            row.item_kind.is_(None),
            row.tool_result.is_(None),
            or_(
                and_(row.status == "pending", row.expires_at > now),
                row.resolved_at >= now - RETRY_WINDOW,
            ),
            row.rule_context[CALL_DIGEST].astext == digest,
            row.rule_context["mcp_execution"].astext == "poll",
            or_(
                row.rule_context.has_key(CALLER_LEFT_AT),
                row.rule_context.has_key(HANDED_OFF_AT),
            ),
        )
        .order_by((row.status == "approved").desc(), row.requested_at, row.id)
        .limit(1)
    )
    return found


async def rejoin_call(
    db: AsyncSession, request_id: UUID, *, rule_context: Dict[str, Any]
) -> Optional[models.ApprovalRequest]:
    """Let a repeated call wait on, or use, the request it left behind.

    The row lock makes this the only call that owns the request: it is no
    longer waiting for its agent, so neither a second repeat nor a poll for
    its status can run the call as well.

    Args:
        db: Async session.
        request_id: The request from :func:`left_call`.
        rule_context: Why the call is held now. The caller and the upstream
            identity in it must be the ones of the first call.

    Returns:
        The request, or None when another call took it first.
    """
    request = await get_approval_request_for_update_async(db, request_id)
    if request is None or not joined_by_retry(request):
        return None
    now = datetime.utcnow()
    context = dict(request.rule_context or {})
    if not same_approval_rule(context, rule_context) or any(
        context.get(key) != rule_context.get(key)
        for key in ("tool_set_caller", "upstream_identity", "poll_resource")
    ):
        return None
    if request.status == "pending":
        if request.expires_at is None or request.expires_at <= now:
            return None
    elif request.resolved_at is None or request.resolved_at < now - RETRY_WINDOW:
        return None
    count = context.get(ASKED_COUNT)
    context[ASKED_COUNT] = (count if isinstance(count, int) and count > 0 else 1) + 1
    context.pop(CALLER_LEFT_AT, None)
    context.pop(HANDED_OFF_AT, None)
    context["mcp_execution"] = "inline"
    request.rule_context = context
    db.add(
        models.ApprovalEvent(
            approval_request_id=request.id,
            account_id=request.account_id,
            event_type="asked_again",
            detail="The agent made the same call again",
        )
    )
    await db.commit()
    await db.refresh(request)
    return request


#: ``rule_context`` key: when the call that asked a question stopped waiting.
#: The question stays open; the Inbox reads its asker as not waiting.
WAIT_ENDED_AT = "wait_ended_at"
#: ``rule_context`` key: digest of a question, to find it when asked again.
QUESTION_DIGEST = "question_digest"
#: ``rule_context`` key: how often the same open question was asked.
ASKED_COUNT = "asked_count"


async def mark_wait_ended(
    db: AsyncSession, request_id: UUID
) -> Optional[models.ApprovalRequest]:
    """Record that nothing is blocked on a pending question any more.

    The call returned or its caller disconnected. The question stays open,
    and its answer is delivered instead of read by a waiting call.

    Args:
        db: Async session.
        request_id: The question.

    Returns:
        The open question, or None when it was decided in the meantime.
    """
    request = await get_approval_request_for_update_async(db, request_id)
    if request is None or request.status != "pending":
        return None
    if (request.rule_context or {}).get(WAIT_ENDED_AT):
        return request
    request.rule_context = {
        **(request.rule_context or {}),
        WAIT_ENDED_AT: datetime.now(timezone.utc).isoformat(),
    }
    session_id = request.runtime_session_id
    if session_id is not None:
        from .runtime_session_turn_state import release_approval_wait

        await db.flush()
        await db.run_sync(lambda sync_db: release_approval_wait(sync_db, [session_id]))
    await db.commit()
    await db.refresh(request)
    return request


async def ask_again(
    db: AsyncSession,
    *,
    account_id: Any,
    managed_agent_id: Any,
    api_key_id: Any,
    digest: str,
    tool_name: str = "ask_user",
    workflow_id: UUID | None = None,
    until: datetime | None = None,
    runtime_session_id: Any = None,
    waiting: bool = True,
    on_wait_resumed: Optional[Callable[[UUID], None]] = None,
) -> Optional[models.ApprovalRequest]:
    """Find the open question an agent is asking again, and count the repeat.

    The same question from the same agent, while one is open, is one item.
    A caller waits on it again, so the mark of an ended wait is cleared. When
    another session of the agent asks, the question becomes that session's:
    it is the one that waits for the answer now, and an answer must not also
    resume the session that asked first.

    Args:
        db: Async session.
        account_id: Account of the caller.
        managed_agent_id: The agent that asks, or None.
        api_key_id: Its credential, which stands for the agent without one.
        digest: Digest of the question as asked.
        tool_name: Built-in asking tool.
        workflow_id: Route chosen for this question.
        until: Legacy input, ignored to preserve the announced deadline.
        runtime_session_id: The session that asks now, if it has one.
        waiting: Whether this caller will read the answer inline.
        on_wait_resumed: Called with the id of the question before the mark of
            its ended wait is cleared for good. A caller that disconnects
            before this function returns needs it to put the mark back.

    Returns:
        The open question with its count raised, or None when there is none.
    """
    row = models.ApprovalRequest
    if managed_agent_id is None and api_key_id is None:
        return None
    same_asker = (
        row.managed_agent_id == managed_agent_id
        if managed_agent_id is not None
        else and_(row.managed_agent_id.is_(None), row.api_key_id == api_key_id)
    )
    request = await db.scalar(
        select(row)
        .where(
            row.account_id == account_id,
            row.status == "pending",
            row.tool_name == tool_name,
            row.approval_workflow_id == workflow_id if workflow_id else True,
            row.execution_id.is_(None),
            same_asker,
            row.expires_at > datetime.utcnow(),
            row.rule_context[QUESTION_DIGEST].astext == digest,
        )
        .order_by(row.requested_at.desc(), row.id.desc())
        .limit(1)
        .with_for_update()
    )
    if request is None:
        return None
    context = dict(request.rule_context or {})
    count = context.get(ASKED_COUNT)
    context[ASKED_COUNT] = (count if isinstance(count, int) and count > 0 else 1) + 1
    if not waiting:
        context.setdefault(WAIT_ENDED_AT, datetime.now(timezone.utc).isoformat())
    elif context.pop(WAIT_ENDED_AT, None) and on_wait_resumed is not None:
        on_wait_resumed(request.id)
    request.rule_context = context
    if runtime_session_id is not None:
        request.runtime_session_id = runtime_session_id
    await db.commit()
    await db.refresh(request)
    return request


async def previous_expired_mcp_request(
    db: AsyncSession, request: models.ApprovalRequest, digest: str
) -> Optional[UUID]:
    """Find the last expired call with the same arguments, caller and tool route."""
    row = models.ApprovalRequest
    return await db.scalar(
        select(row.id)
        .where(
            row.account_id == request.account_id,
            row.runtime_session_id == request.runtime_session_id,
            row.execution_id == request.execution_id,
            row.managed_agent_id == request.managed_agent_id,
            row.api_key_id == request.api_key_id,
            row.tool_configuration_id == request.tool_configuration_id,
            row.tool_name == request.tool_name,
            row.server_name == request.server_name,
            row.status == "expired",
            row.rule_context["mcp_call_digest"].as_string() == digest,
        )
        .order_by(row.requested_at.desc(), row.id.desc())
        .limit(1)
    )
