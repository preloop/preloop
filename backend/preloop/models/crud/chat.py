"""Chat persistence, atomic proof consumption and recoverable claims."""

from __future__ import annotations
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any
from sqlalchemy import select, or_, and_, case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, load_only
from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow
from preloop.models.crud.audit_chain import postgres_sqlstate

from . import settings_lists
from .base import CRUDBase
from .flow_execution import CRUDFlowExecution

_CHAT_WORK_EVENT_KEY = "chat_work_connection_id_event_id_key"
_UNIQUE_VIOLATION = "23505"


class ChatLeaseLostError(RuntimeError):
    """A worker no longer owns this durable job."""


class SlackConnectionConflictError(ValueError):
    """Another Slack connection is already enabled in this account."""

    def __init__(self, connection: models.ChatConnection) -> None:
        self.connection = connection
        super().__init__(
            f"Only one Slack connection can be enabled per account. "
            f"“{connection.name}” is already enabled."
        )


def _is_chat_work_event_replay(exc: IntegrityError) -> bool:
    """True only for a duplicate ``(connection_id, event_id)`` receipt."""
    if postgres_sqlstate(exc) != _UNIQUE_VIOLATION:
        return False
    orig = getattr(exc, "orig", None)
    diagnostic = getattr(orig, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == _CHAT_WORK_EVENT_KEY:
        return True
    return _CHAT_WORK_EVENT_KEY in str(orig if orig is not None else exc)


class CRUDChat:
    connections = CRUDBase(models.ChatConnection)
    identities = CRUDBase(models.ChatIdentity)
    codes = CRUDBase(models.ChatLinkCode)
    work = CRUDBase(models.ChatWork)
    drafts = CRUDBase(models.ChatSetupDraft)
    listeners = CRUDBase(models.ChatListener)
    bindings = CRUDBase(models.ChatConversationBinding)

    def wake_conversation_observer(
        self, db: Session, connection_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> None:
        """Shorten an idle observer's delay without stealing another worker's lease."""
        db.query(models.ChatWork).filter_by(
            connection_id=connection_id,
            event_id=f"flow-watch:{conversation_id}",
        ).filter(models.ChatWork.status.in_(["pending", "processing"])).update(
            {"next_attempt_at": datetime.utcnow() + timedelta(seconds=5)},
            synchronize_session=False,
        )
        db.commit()

    def defer_conversation_observer(
        self, db: Session, row: models.ChatWork, seconds: int
    ) -> None:
        """Atomically honor a concurrent wake without transferring its live lease."""
        now = datetime.utcnow()
        deadline = now + timedelta(seconds=seconds)
        self.transition(
            db,
            row,
            "pending",
            attempts=0,
            lease_until=None,
            next_attempt_at=case(
                (
                    models.ChatWork.next_attempt_at > now,
                    func.least(models.ChatWork.next_attempt_at, deadline),
                ),
                else_=deadline,
            ),
        )

    def close_bindings(
        self,
        db: Session,
        connection_id: uuid.UUID,
        *,
        external_user_id: str | None = None,
        owner_user_id: uuid.UUID | None = None,
        commit: bool = True,
    ) -> None:
        """Detach revoked chat addresses without ending their console conversations."""
        query = db.query(models.ChatConversationBinding).filter_by(
            connection_id=connection_id, closed=False
        )
        if external_user_id is not None:
            query = query.filter_by(external_user_id=external_user_id)
        if owner_user_id is not None:
            query = query.filter_by(owner_user_id=owner_user_id)
        query.update({"closed": True}, synchronize_session=False)
        if commit:
            db.commit()

    def close_conversation_binding(
        self, db: Session, connection_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> None:
        """Close only this conversation, never a newer reservation at its address."""
        db.query(models.ChatConversationBinding).filter_by(
            connection_id=connection_id, conversation_id=conversation_id, closed=False
        ).update({"closed": True}, synchronize_session=False)
        db.commit()

    def conversation_binding(
        self, db: Session, connection_id: uuid.UUID, scope: str
    ) -> models.ChatConversationBinding | None:
        """Find the active address, including another thread owner's binding."""
        return (
            db.query(models.ChatConversationBinding)
            .filter_by(connection_id=connection_id, scope=scope, closed=False)
            .first()
        )

    def reserve_conversation(
        self, db: Session, row: models.ChatWork, flow_id: uuid.UUID, scope: str
    ) -> str | None:
        """Serialize address ownership and abuse limits before the start POST."""
        db.query(models.Account).filter_by(id=row.account_id).with_for_update().one()
        binding = (
            db.query(models.ChatConversationBinding)
            .filter_by(connection_id=row.connection_id, scope=scope)
            .first()
        )
        if binding is not None and not binding.closed:
            db.rollback()
            return "A conversation is already active here. Use end before ask to start a new one."
        values = dict(
            account_id=row.account_id,
            connection_id=row.connection_id,
            scope=scope,
            external_user_id=row.external_user_id,
            owner_user_id=row.user_id,
            channel_id=row.payload.get("channel_id") or "",
            thread_id=row.payload.get("thread_id") or "",
            conversation_id=row.id,
            closed=False,
        )
        if binding is None:
            db.add(models.ChatConversationBinding(**values))
        else:
            for key, value in values.items():
                setattr(binding, key, value)
        return self.reserve_run(db, row, flow_id, conversation_id=row.id)

    def chat_flows(self, db: Session, account_id: uuid.UUID) -> list[models.Flow]:
        """List opted-in flows within one account."""
        return (
            db.query(models.Flow)
            .filter(
                models.Flow.account_id == account_id,
                ordinary_flow(),
                models.Flow.chat_alias.is_not(None),
                models.Flow.builtin_agent.is_(False),
                models.Flow.is_enabled.is_(True),
            )
            .order_by(models.Flow.chat_alias)
            .all()
        )

    def resolve_flow(
        self,
        db: Session,
        account_id: uuid.UUID,
        *,
        alias: str | None = None,
        flow_id: uuid.UUID | None = None,
    ) -> models.Flow | None:
        """Resolve one enabled chat flow without loading the account catalog."""
        query = db.query(models.Flow).filter(
            models.Flow.account_id == account_id,
            ordinary_flow(),
            models.Flow.chat_alias.is_not(None),
            models.Flow.builtin_agent.is_(False),
            models.Flow.is_enabled.is_(True),
        )
        return query.filter(
            models.Flow.id == flow_id
            if flow_id is not None
            else models.Flow.chat_alias == alias
        ).first()

    def reserve_run(
        self,
        db: Session,
        row: models.ChatWork,
        flow_id: uuid.UUID,
        *,
        conversation_id: uuid.UUID | None = None,
        followup: bool = False,
    ) -> str | None:
        """Serialize account reservations before enforcing shared abuse bounds."""
        db.query(models.Account).filter_by(id=row.account_id).with_for_update().one()
        now = datetime.utcnow()
        owned = (
            db.query(models.ChatWork)
            .filter(
                models.ChatWork.id == row.id,
                models.ChatWork.lease_token
                == getattr(row, "_chat_lease_token", row.lease_token),
                models.ChatWork.lease_until > now,
            )
            .with_for_update()
            .first()
        )
        if owned is None:
            db.rollback()
            raise ChatLeaseLostError("Chat reservation lease expired")
        recent = db.query(models.ChatWork).filter(
            models.ChatWork.account_id == row.account_id,
            models.ChatWork.run_reserved_at > now - timedelta(minutes=1),
        )
        if (
            recent.filter(models.ChatWork.user_id == row.user_id).count() >= 5
            or recent.filter(models.ChatWork.connection_id == row.connection_id).count()
            >= 20
        ):
            db.rollback()
            return "Chat run rate limit reached. Try again in one minute."
        active = (
            db.query(models.ChatWork)
            .outerjoin(
                models.FlowExecution,
                models.ChatWork.run_execution_id == models.FlowExecution.id,
            )
            .filter(
                models.ChatWork.account_id == row.account_id,
                models.ChatWork.user_id == row.user_id,
                models.ChatWork.run_flow_id == flow_id,
                or_(
                    and_(
                        models.ChatWork.run_execution_id.is_(None),
                        models.ChatWork.status.in_(["acting", "uncertain"]),
                    ),
                    models.FlowExecution.status.notin_(
                        CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES
                    ),
                ),
            )
            .first()
        )
        if active is not None and not followup:
            db.rollback()
            return "You already have a chat run in progress for this flow."
        row.run_flow_id = flow_id
        row.run_reserved_at = now
        row.status = "acting"
        # Persist the observer before calling the API. It can discover an execution
        # even when the worker dies after the API commits and before it replies.
        if not followup:
            db.add(
                models.ChatWork(
                    account_id=row.account_id,
                    connection_id=row.connection_id,
                    external_user_id=row.external_user_id,
                    user_id=row.user_id,
                    event_id=f"flow-watch:{row.id}",
                    payload={
                        **row.payload,
                        **(
                            {"conversation_watch": str(conversation_id)}
                            if conversation_id
                            else {"flow_watch": str(row.id)}
                        ),
                    },
                    next_attempt_at=now + timedelta(seconds=5),
                )
            )
        db.commit()
        return None

    def find_run(
        self, db: Session, parent: models.ChatWork
    ) -> models.FlowExecution | None:
        """Recover the execution from the durable, server-authored origin."""
        query = (
            db.query(models.FlowExecution)
            .join(models.Flow)
            .filter(ordinary_flow(), models.Flow.account_id == parent.account_id)
        )
        if parent.run_execution_id is not None:
            query = query.filter(models.FlowExecution.id == parent.run_execution_id)
        else:
            query = query.filter(
                models.FlowExecution.trigger_event_details["_chat_origin"][
                    "request_id"
                ].astext
                == str(parent.id)
            )
        execution = query.first()
        if execution is not None and parent.run_execution_id != execution.id:
            parent.run_execution_id = execution.id
            db.commit()
        return execution

    def connected_providers(self, db: Session, account_id: uuid.UUID) -> list[str]:
        """List enabled providers independently of pagination and visibility."""
        connection = models.ChatConnection
        return [
            provider
            for (provider,) in db.query(connection.provider)
            .filter_by(account_id=account_id, enabled=True)
            .distinct()
            .order_by(connection.provider)
        ]

    def page_connections(
        self,
        db: Session,
        account_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        search: str,
        visibility: str,
        cursor: uuid.UUID | None,
        limit: int,
        count_only: bool,
    ) -> list[models.ChatConnection] | dict[str, int]:
        """Page the active account's workspaces before resolving personal state."""
        connection = models.ChatConnection
        facts = func.concat_ws(
            " ", connection.name, connection.workspace_id, connection.provider
        )
        scope = connection.account_id == account_id
        if visibility != "all":
            identity = models.ChatIdentity
            linked = (
                select(identity.id)
                .where(
                    identity.account_id == account_id,
                    identity.connection_id == connection.id,
                    identity.user_id == user_id,
                )
                .exists()
            )
            scope = scope & (
                linked if visibility == "linked" else or_(linked, connection.enabled)
            )
        return settings_lists.newest(
            db,
            connection,
            scope,
            matches=facts.icontains(search.strip(), autoescape=True),
            cursor=cursor,
            limit=limit,
            count_only=count_only,
        )

    def connection_states(
        self, db: Session, connection_ids: list[uuid.UUID], user_id: uuid.UUID
    ) -> dict[uuid.UUID, tuple[models.ChatIdentity | None, models.ChatListener | None]]:
        """Batch the identity and listener reads for one account-scoped page."""
        identities = {
            row.connection_id: row
            for row in db.query(models.ChatIdentity)
            .filter(
                models.ChatIdentity.connection_id.in_(connection_ids),
                models.ChatIdentity.user_id == user_id,
            )
            .all()
        }
        listeners = {
            row.connection_id: row
            for row in db.query(models.ChatListener)
            .filter(models.ChatListener.connection_id.in_(connection_ids))
            .all()
        }
        return {
            key: (identities.get(key), listeners.get(key)) for key in connection_ids
        }

    def purge_expired_drafts(self, db: Session) -> None:
        db.query(models.ChatSetupDraft).filter(
            models.ChatSetupDraft.expires_at < datetime.utcnow()
        ).delete(synchronize_session=False)
        db.commit()

    def setup_draft(
        self,
        db: Session,
        draft_id: uuid.UUID,
        account_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> models.ChatSetupDraft | None:
        return (
            db.query(models.ChatSetupDraft)
            .filter_by(
                id=draft_id, account_id=account_id, user_id=user_id, consumed_at=None
            )
            .filter(models.ChatSetupDraft.expires_at > datetime.utcnow())
            .first()
        )

    def reserve_slack_connection(
        self,
        db: Session,
        account_id: uuid.UUID,
        workspace_id: str,
        exclude: uuid.UUID | None = None,
        *,
        central: bool = False,
        replace: uuid.UUID | None = None,
    ) -> models.ChatConnection | None:
        """Serialize Slack installation changes for one account and workspace."""
        db.query(models.Account.id).filter_by(id=account_id).with_for_update().one()
        db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended("slack:" + workspace_id, 0)
                )
            )
        )
        active = db.query(models.ChatConnection).filter_by(
            account_id=account_id, provider="slack", enabled=True
        )
        if exclude:
            active = active.filter(models.ChatConnection.id != exclude)
        existing = active.with_for_update().first()
        if existing and existing.id != replace:
            raise SlackConnectionConflictError(existing)
        if replace and not existing:
            raise ValueError(
                "The Slack connection changed. Refresh setup and finish again."
            )
        if central:
            installed = db.query(models.ChatConnection.id).filter_by(
                enabled=True, slack_oauth_install=True, workspace_id=workspace_id
            )
            if replace:
                installed = installed.filter(models.ChatConnection.id != replace)
            if installed.first():
                raise ValueError(
                    "This Slack installation already belongs to a connection"
                )
        return existing

    def managed_slack_connections(
        self, db: Session, workspace_id: str
    ) -> list[models.ChatConnection]:
        """Enabled managed-app connections that claim one Slack workspace."""
        return (
            db.query(models.ChatConnection)
            .filter_by(
                provider="slack",
                workspace_id=workspace_id,
                enabled=True,
                slack_oauth_install=True,
            )
            .all()
        )

    def retire_slack_connections(
        self, db: Session, workspace_id: str, connection_ids: list[uuid.UUID]
    ) -> int:
        """Disable managed Slack connections whose installation no longer exists.

        Takes the same workspace lock as ``reserve_slack_connection`` so a
        retirement and a new owner's Finish cannot interleave.

        Args:
            db: Database session.
            workspace_id: Slack workspace the connections claim.
            connection_ids: Connections to retire, already checked by the caller.

        Returns:
            The number of connections disabled.
        """
        if not connection_ids:
            return 0
        db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended("slack:" + workspace_id, 0)
                )
            )
        )
        rows = (
            db.query(models.ChatConnection)
            .filter(models.ChatConnection.id.in_(connection_ids))
            .filter_by(
                workspace_id=workspace_id, enabled=True, slack_oauth_install=True
            )
            .with_for_update()
            .all()
        )
        for row in rows:
            row.enabled = False
        if rows:
            db.query(models.ChatConversationBinding).filter(
                models.ChatConversationBinding.connection_id.in_(
                    [row.id for row in rows]
                ),
                models.ChatConversationBinding.closed.is_(False),
            ).update({"closed": True}, synchronize_session=False)
        db.commit()
        return len(rows)

    def complete_setup(
        self,
        db: Session,
        draft_id: uuid.UUID,
        account_id: uuid.UUID,
        user_id: uuid.UUID,
        values: dict[str, Any],
        *,
        replace_slack_connection_id: uuid.UUID | None = None,
        can_move_workflows: bool = False,
    ) -> models.ChatConnection:
        draft = (
            db.query(models.ChatSetupDraft)
            .filter_by(id=draft_id, account_id=account_id, user_id=user_id)
            .with_for_update()
            .first()
        )
        if draft is None or draft.expires_at <= datetime.utcnow():
            raise ValueError("Setup expired; start again")
        if draft.consumed_at:
            existing = self.connections.get(db, draft_id, account_id=str(account_id))
            if existing:
                return existing
            raise ValueError("Setup already consumed")
        if values["provider"] == "slack":
            replaced = self.reserve_slack_connection(
                db,
                account_id,
                values["workspace_id"],
                central=values.get("slack_oauth_install", False),
                replace=replace_slack_connection_id,
            )
            if replaced:
                workflow = models.ApprovalWorkflow
                workflows = (
                    db.query(workflow)
                    .filter(
                        workflow.account_id == account_id,
                        workflow.channel_configs["slack_bot"][
                            "connection_id"
                        ].as_string()
                        == str(replaced.id),
                    )
                    .with_for_update()
                    .all()
                )
                if workflows and not can_move_workflows:
                    raise PermissionError(
                        "Approval route management permission is required to replace "
                        "this Slack connection"
                    )
                for row in workflows:
                    channels = dict(row.channel_configs or {})
                    destination = {
                        **channels["slack_bot"],
                        "connection_id": str(draft_id),
                    }
                    if replaced.workspace_id != values["workspace_id"]:
                        destination["channel_id"] = ""
                        destination.pop("channel_name", None)
                    row.channel_configs = {**channels, "slack_bot": destination}
                replaced.enabled = False
                self.close_bindings(db, replaced.id, commit=False)
                # Free the managed workspace index before inserting its replacement.
                db.flush()
        row = models.ChatConnection(id=draft_id, account_id=account_id, **values)
        db.add(row)
        draft.consumed_at = datetime.utcnow()
        draft.state_encrypted = ""
        draft.oauth_digest = None
        db.commit()
        return row

    def oauth_draft(self, db: Session, digest: str) -> models.ChatSetupDraft | None:
        row = (
            db.query(models.ChatSetupDraft)
            .filter_by(oauth_digest=digest, consumed_at=None)
            .filter(models.ChatSetupDraft.expires_at > datetime.utcnow())
            .with_for_update()
            .first()
        )
        if row:
            row.oauth_digest = None
        db.commit()
        return row

    def claim_listener(self, db: Session, connection_id: uuid.UUID, token: str) -> bool:
        now = datetime.utcnow()
        row = (
            db.query(models.ChatListener)
            .filter_by(connection_id=connection_id)
            .with_for_update()
            .first()
        )
        if row is None:
            try:
                with db.begin_nested():
                    row = models.ChatListener(
                        connection_id=connection_id, status="waiting"
                    )
                    db.add(row)
                    db.flush()
            except IntegrityError:
                db.rollback()
                return False
        if row.lease_until and row.lease_until > now and row.lease_token != token:
            db.commit()
            return False
        row.lease_token = token
        row.lease_until = now + timedelta(seconds=45)
        db.commit()
        return True

    def listener_health(
        self,
        db: Session,
        connection_id: uuid.UUID,
        token: str,
        status: str,
        **values: Any,
    ) -> bool:
        count = (
            db.query(models.ChatListener)
            .filter_by(connection_id=connection_id, lease_token=token)
            .filter(models.ChatListener.lease_until > datetime.utcnow())
            .update(
                {"status": status, "updated_at": datetime.utcnow(), **values},
                synchronize_session=False,
            )
        )
        db.commit()
        return bool(count)

    def rotate_credentials(
        self,
        db: Session,
        connection_id: uuid.UUID,
        token: str,
        old_ciphertext: str,
        new_ciphertext: str,
    ) -> bool:
        lease = (
            db.query(models.ChatListener)
            .filter_by(connection_id=connection_id, lease_token=token)
            .filter(models.ChatListener.lease_until > datetime.utcnow())
            .with_for_update()
            .first()
        )
        if lease is None:
            db.rollback()
            return False
        count = (
            db.query(models.ChatConnection)
            .filter_by(
                id=connection_id, enabled=True, credentials_encrypted=old_ciphertext
            )
            .update(
                {"credentials_encrypted": new_ciphertext}, synchronize_session=False
            )
        )
        db.commit()
        return bool(count)

    def record_ingress(
        self,
        db: Session,
        connection_id: uuid.UUID,
        *,
        slack_app_id: str | None = None,
    ) -> None:
        if slack_app_id:
            connection = models.ChatConnection
            db.query(connection).filter(
                connection.id == connection_id,
                connection.slack_app_id.is_distinct_from(slack_app_id),
            ).update({connection.slack_app_id: slack_app_id}, synchronize_session=False)
        row = (
            db.query(models.ChatListener).filter_by(connection_id=connection_id).first()
        )
        if row:
            row.last_event_at = datetime.utcnow()
            db.commit()
        else:
            try:
                with db.begin_nested():
                    db.add(
                        models.ChatListener(
                            connection_id=connection_id,
                            status="waiting",
                            last_event_at=datetime.utcnow(),
                        )
                    )
                    db.flush()
                db.commit()
            except IntegrityError:
                db.rollback()
                self.record_ingress(db, connection_id, slack_app_id=slack_app_id)

    def recent_deliveries(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        connection_id: uuid.UUID,
        user_id: uuid.UUID,
        delivery_id: uuid.UUID | None = None,
        include_channels: bool = False,
        cursor: uuid.UUID | None = None,
        limit: int = 50,
        count_only: bool = False,
    ) -> list[models.ChatWork] | dict[str, int]:
        """Return the member's receipts, including legacy Slack DM samples."""
        work = models.ChatWork
        scope = and_(
            work.account_id == account_id,
            work.connection_id == connection_id,
            self._member_receipts(user_id, include_channels=include_channels),
        )
        if delivery_id:
            scope = and_(scope, work.id == delivery_id)
        return settings_lists.newest(
            db,
            work,
            scope,
            cursor=cursor,
            limit=limit,
            count_only=count_only,
        )

    @staticmethod
    def _member_receipts(user_id: uuid.UUID, *, include_channels: bool) -> Any:
        """Scope private receipts to their owner and optionally include shared channels."""
        work = models.ChatWork
        visible = or_(
            work.user_id == user_id,
            and_(
                work.user_id.is_(None),
                work.event_id.like("slack-test:%"),
                work.payload["actor_id"].as_string() == str(user_id),
            ),
        )
        if include_channels:
            shared = and_(
                work.event_id.like("approval:%:channel"),
                work.payload["slack_approval"].as_string().is_not(None),
                work.payload["actor_id"].as_string().is_(None),
            )
            return or_(visible, shared)
        return visible

    def receipt_decisions(
        self, db: Session, account_id: uuid.UUID, request_ids: set[uuid.UUID]
    ) -> dict[str, tuple[str, datetime | None, datetime | None]]:
        """Read only the decision and its dates for the visible receipt page."""
        if not request_ids:
            return {}
        from preloop.models.crud import crud_approval_request

        model = models.ApprovalRequest
        now = datetime.utcnow()
        cutoff = crud_approval_request.stale_pending_cutoff(db, account_id=account_id)
        requests = (
            db.query(model)
            .options(
                load_only(
                    model.id,
                    model.status,
                    model.resolved_at,
                    model.expires_at,
                    model.tool_name,
                    model.timeout_decision,
                )
            )
            .filter(model.account_id == account_id, model.id.in_(request_ids))
        )
        return {
            str(row.id): (
                "expired"
                if crud_approval_request.is_stale_pending(
                    row, now=now, halt_cutoff=cutoff
                )
                else row.status,
                row.resolved_at,
                row.expires_at,
            )
            for row in requests
        }

    def approval_delivery_statuses(
        self,
        db: Session,
        account_id: uuid.UUID,
        user_id: uuid.UUID,
        connection_ids: list[uuid.UUID],
        *,
        include_channels: bool = False,
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """Return the latest private delivery, failure and cancellation per connection."""
        if not connection_ids:
            return {}
        work = models.ChatWork
        rows = db.query(work).filter(
            work.account_id == account_id,
            self._member_receipts(user_id, include_channels=include_channels),
            work.connection_id.in_(connection_ids),
            or_(
                work.event_id.like("approval:%"),
                work.event_id.like("approval-test:%"),
                work.event_id.like("slack-test:%"),
            ),
        )
        delivered_at = work.payload["delivered_at"].as_string()
        statuses = {
            connection_id: {"last_delivered_at": timestamp}
            for connection_id, timestamp in rows.with_entities(
                work.connection_id, func.max(delivered_at)
            )
            .filter(delivered_at.is_not(None))
            .group_by(work.connection_id)
        }
        cancelled = work.status == "cancelled"
        ranked_outcomes = (
            rows.with_entities(
                work.id,
                func.row_number()
                .over(
                    partition_by=(work.connection_id, cancelled),
                    order_by=(work.updated_at.desc(), work.id.desc()),
                )
                .label("rank"),
            )
            .filter(
                work.status.in_(["failed", "cancelled", "uncertain"]),
                work.last_error.is_not(None),
                or_(cancelled, work.provider_message_id.is_(None)),
            )
            .subquery()
        )
        outcomes = (
            db.query(work)
            .join(ranked_outcomes, ranked_outcomes.c.id == work.id)
            .options(
                load_only(
                    work.connection_id,
                    work.updated_at,
                    work.last_error,
                    work.status,
                    work.payload,
                    work.external_user_id,
                )
            )
            .filter(ranked_outcomes.c.rank == 1)
        )
        for row in outcomes:
            status = statuses.setdefault(row.connection_id, {})
            occurred_at = row.updated_at.isoformat() + "Z"
            if row.status == "cancelled":
                status.update(
                    last_cancelled_at=occurred_at, last_cancellation=row.last_error
                )
            else:
                status.update(
                    last_failed_at=occurred_at,
                    last_failure=row.last_error,
                    last_failure_status=row.status,
                    last_failure_destination=row.delivery_destination(),
                )
        return statuses

    def identity(
        self,
        db: Session,
        connection_id: uuid.UUID,
        *,
        external_user_id: str | None = None,
        user_id: uuid.UUID | None = None,
    ) -> models.ChatIdentity | None:
        query = db.query(models.ChatIdentity).filter_by(connection_id=connection_id)
        if external_user_id is not None:
            query = query.filter_by(external_user_id=external_user_id)
        if user_id is not None:
            query = query.filter_by(user_id=user_id)
        return query.first()

    def remember_delivery_state(
        self,
        db: Session,
        connection_id: uuid.UUID,
        external_user_id: str,
        state: dict[str, str],
    ) -> None:
        """Remember authenticated transport facts only for a linked identity."""
        identity = self.identity(db, connection_id, external_user_id=external_user_id)
        if identity is not None:
            self.identities.update(
                db, db_obj=identity, obj_in={"provider_state": state}
            )

    def principal(
        self, db: Session, connection: models.ChatConnection, external_user_id: str
    ) -> models.User | None:
        # Reload on every call: a cached principal cannot survive revocation.
        db.expire_all()
        connection = self.connections.get(db, connection.id)
        if connection is None or not connection.enabled:
            return None
        account = (
            db.query(models.Account)
            .filter_by(id=connection.account_id, is_active=True)
            .first()
        )
        identity = self.identity(db, connection.id, external_user_id=external_user_id)
        if (
            account is None
            or identity is None
            or identity.account_id != connection.account_id
        ):
            return None
        return (
            db.query(models.User)
            .filter_by(
                id=identity.user_id, account_id=connection.account_id, is_active=True
            )
            .join(models.Person, models.User.person_id == models.Person.id)
            .filter(models.Person.identity_status == "active")
            .first()
        )

    def invalidate_codes(
        self, db: Session, connection_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        db.query(models.ChatLinkCode).filter_by(
            connection_id=connection_id, user_id=user_id, consumed_at=None
        ).update({"consumed_at": datetime.utcnow()})
        db.commit()

    def eligible_approver(
        self, db: Session, user: models.User, request_id: uuid.UUID
    ) -> bool:
        """Check the pending request against the same live route as a vote."""
        from .approval_request import crud_approval_request

        request = (
            db.query(models.ApprovalRequest)
            .filter_by(id=request_id, account_id=user.account_id, status="pending")
            .populate_existing()
            .first()
        )
        if request is None:
            return False
        if request.tool_name == "desktop_control":
            # Desktop control is decided by another active admin, regardless
            # of the default workflow's saved approvers. Apply the same rule
            # when queueing, delivering and acting on a private-chat prompt.
            from preloop.utils.permissions import user_holds_permission
            from .desktop import crud_desktop

            view = crud_desktop.control_approval_view(db, request)
            return bool(
                user.is_active
                and view is not None
                and user.id != view.user_id
                and user_holds_permission(db, user, "decide_approvals")
            )
        return crud_approval_request.workflow_routes_to(db, request, user)

    def approval_identities(
        self,
        db: Session,
        account_id: uuid.UUID,
        user_ids: set[uuid.UUID] | None,
    ) -> list[tuple[models.ChatIdentity, models.ChatConnection]]:
        """Find linked private delivery addresses in active account connections."""
        query = (
            db.query(models.ChatIdentity, models.ChatConnection)
            .join(
                models.ChatConnection,
                models.ChatConnection.id == models.ChatIdentity.connection_id,
            )
            .filter(
                models.ChatConnection.account_id == account_id,
                models.ChatIdentity.account_id == account_id,
                models.ChatConnection.enabled.is_(True),
            )
        )
        if user_ids is not None:
            query = query.filter(models.ChatIdentity.user_id.in_(user_ids))
        return query.all()

    def linked_users(
        self, db: Session, connection: models.ChatConnection
    ) -> set[uuid.UUID]:
        """Resolve this installation's linked users for a workflow open to account voters."""
        return set(
            db.scalars(
                select(models.ChatIdentity.user_id).where(
                    models.ChatIdentity.account_id == connection.account_id,
                    models.ChatIdentity.connection_id == connection.id,
                )
            )
        )

    def offer_slack_link(
        self,
        db: Session,
        connection: models.ChatConnection,
        external_user_id: str,
        handle: str | None = None,
    ) -> str:
        """Store only the digest of a private ten-minute Slack linking offer."""
        db.query(models.ChatWork).filter(
            models.ChatWork.status == "link_offered",
            models.ChatWork.next_attempt_at <= datetime.utcnow(),
        ).delete(synchronize_session=False)
        proof = secrets.token_urlsafe(32)
        self.work.create(
            db,
            obj_in={
                "connection_id": connection.id,
                "account_id": connection.account_id,
                "external_user_id": external_user_id,
                "status": "link_offered",
                "event_id": "link:" + hashlib.sha256(proof.encode()).hexdigest(),
                "payload": {"handle": handle},
                "next_attempt_at": datetime.utcnow() + timedelta(minutes=10),
            },
        )
        return proof

    def slack_offer(
        self,
        db: Session,
        connection: models.ChatConnection,
        user: models.User,
        proof: str,
        external_user_id: str,
    ) -> models.ChatWork:
        """Validate a member-bound offer without consuming it."""
        offer = (
            db.query(models.ChatWork)
            .filter_by(
                account_id=user.account_id,
                connection_id=connection.id,
                status="link_offered",
                external_user_id=external_user_id,
                event_id="link:" + hashlib.sha256(proof.encode()).hexdigest(),
            )
            .with_for_update()
            .first()
        )
        if (
            not offer
            or connection.provider != "slack"
            or connection.account_id != user.account_id
            or offer.next_attempt_at <= datetime.utcnow()
            or not connection.enabled
        ):
            raise ValueError("This Slack link has expired or was used")
        return offer

    def accept_slack_link(
        self,
        db: Session,
        connection: models.ChatConnection,
        user: models.User,
        proof: str,
        external_user_id: str,
        approval_notifications: bool = False,
    ) -> models.ChatIdentity:
        """Bind the signed Slack actor to the consenting console user exactly once."""
        offer = self.slack_offer(db, connection, user, proof, external_user_id)
        offer.status = "linked"
        return self._link_identity(
            db,
            connection,
            user,
            external_user_id,
            approval_notifications=approval_notifications,
            method="slack_offer",
            handle=offer.payload.get("handle"),
        )

    def audit_identity(
        self,
        db: Session,
        connection: models.ChatConnection,
        identity: models.ChatIdentity,
        *,
        linked: bool,
    ) -> None:
        """Record identity changes in the same transaction without link material."""
        from preloop.models.crud import crud_audit_log

        crud_audit_log.log_action(
            db,
            account_id=connection.account_id,
            user_id=identity.user_id,
            action="chat_identity_linked" if linked else "chat_identity_unlinked",
            resource_type="chat_connection",
            resource_id=str(connection.id),
            status="success",
            details={
                "provider": connection.provider,
                "connection_id": str(connection.id),
                "chat_member_id": identity.external_user_id,
                "method": (identity.provider_state or {}).get("link_method", "code"),
                "approval_notifications": bool(identity.approval_notifications),
            },
            commit=False,
        )

    def consume_code(
        self,
        db: Session,
        connection: models.ChatConnection,
        external_user_id: str,
        code: str,
        *,
        digest: str | None = None,
    ) -> models.ChatIdentity:
        proof = (
            db.query(models.ChatLinkCode)
            .filter_by(
                connection_id=connection.id,
                account_id=connection.account_id,
                digest=digest or hashlib.sha256(code.encode()).hexdigest(),
            )
            .with_for_update()
            .first()
        )
        now = datetime.utcnow()
        if proof is None or proof.consumed_at or proof.expires_at <= now:
            raise ValueError("Link code is expired or already used")
        account = (
            db.query(models.Account)
            .filter_by(id=connection.account_id, is_active=True)
            .first()
        )
        user = (
            db.query(models.User)
            .filter_by(
                id=proof.user_id, account_id=connection.account_id, is_active=True
            )
            .first()
        )
        if not connection.enabled or account is None or user is None:
            raise ValueError("Identity is unavailable")
        proof.consumed_at = now
        return self._link_identity(
            db,
            connection,
            user,
            external_user_id,
            approval_notifications=proof.approval_notifications,
        )

    def _link_identity(
        self,
        db: Session,
        connection: models.ChatConnection,
        user: models.User,
        external_user_id: str,
        *,
        approval_notifications: bool = False,
        method: str = "code",
        handle: str | None = None,
    ) -> models.ChatIdentity:
        """Commit both proofs and the unique identity together."""
        existing = self.identity(db, connection.id, external_user_id=external_user_id)
        own = self.identity(db, connection.id, user_id=user.id)
        if (existing and existing.user_id != user.id) or (
            own and own.external_user_id != external_user_id
        ):
            raise ValueError(
                "Identity already linked; unlink it in the dashboard first"
            )
        identity = existing or models.ChatIdentity(
            account_id=connection.account_id,
            connection_id=connection.id,
            user_id=user.id,
            external_user_id=external_user_id,
        )
        if approval_notifications:
            identity.approval_notifications = True
        if not existing:
            if method == "slack_offer":
                identity.provider_state = {"link_method": method, "handle": handle}
            self.audit_identity(db, connection, identity, linked=True)
        db.add(identity)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise ValueError("Identity already linked") from exc
        return identity

    def receive(
        self,
        db: Session,
        *,
        connection: models.ChatConnection,
        event_id: str,
        external_user_id: str,
        payload: dict[str, Any],
        user_id: uuid.UUID | None = None,
        next_attempt_at: datetime | None = None,
    ) -> models.ChatWork:
        now = datetime.utcnow()
        row = models.ChatWork(
            user_id=user_id,
            created_at=now,
            updated_at=now,
            next_attempt_at=next_attempt_at or now,
            account_id=connection.account_id,
            connection_id=connection.id,
            event_id=event_id,
            external_user_id=external_user_id,
            payload=payload,
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            # Only a collision on the receipt key is an idempotent replay.
            # Preserve foreign-key, nullability and other integrity failures.
            # psycopg2 exposes pgcode; psycopg3 exposes sqlstate.
            if not _is_chat_work_event_replay(exc):
                raise
            row = (
                db.query(models.ChatWork)
                .filter_by(connection_id=connection.id, event_id=event_id)
                .one()
            )
        return row

    def wake_approval_copies(
        self, db: Session, account_id: uuid.UUID, request_ids: list[uuid.UUID]
    ) -> None:
        """Wake pending copies in the transaction recording votes or expiry."""
        if not request_ids:
            return
        from .notification_delivery import wake

        wake(db, account_id, request_ids)
        work = models.ChatWork
        ids = [str(item) for item in request_ids]
        db.query(work).filter(
            work.account_id == account_id,
            work.status == "pending",
            or_(
                work.payload["slack_approval"].as_string().in_(ids),
                work.payload["approval_request_id"].as_string().in_(ids),
            ),
        ).update({"next_attempt_at": datetime.utcnow()}, synchronize_session=False)

    def wake_slack_approval(self, db: Session, receipt_id: uuid.UUID) -> None:
        """Refresh the clicked copy on the worker’s next pass after a vote."""
        db.query(models.ChatWork).filter_by(id=receipt_id, status="pending").update(
            {"next_attempt_at": datetime.utcnow()}, synchronize_session=False
        )
        db.commit()

    def finish_slack_ack(
        self, db: Session, receipt_id: uuid.UUID, decision_id: uuid.UUID
    ) -> None:
        """Wake the decision worker and force reconciliation of the edited copy."""
        now = datetime.utcnow()
        receipt = (
            db.query(models.ChatWork).filter_by(id=receipt_id).with_for_update().one()
        )
        if receipt.status in {"pending", "delivered"}:
            receipt.payload = {**receipt.payload, "digest": None}
            receipt.status = "pending"
        db.query(models.ChatWork).filter_by(id=decision_id, status="pending").update(
            {"next_attempt_at": now}, synchronize_session=False
        )
        db.commit()

    def claim(self, db: Session) -> models.ChatWork | None:
        now = datetime.utcnow()
        from .notification_delivery import chat_outcome

        # A crashed post is ambiguous. Settle the receipt and advance the
        # remaining channels in the same transaction, without replaying it.
        work = models.ChatWork
        expired = db.scalars(
            select(work)
            .where(
                work.lease_until < now,
                or_(
                    work.status.in_(("acting", "sending")),
                    and_(
                        work.status == "processing",
                        or_(
                            work.attempts >= 3,
                            and_(
                                work.attempts >= 2,
                                work.payload["delivery_channel"]
                                .as_string()
                                .is_not(None),
                            ),
                        ),
                    ),
                ),
            )
            .order_by(work.lease_until, work.id)
            .limit(32)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        for stale in expired:
            if stale.status == "processing":
                stale.status = "failed"
                stale.last_error = "Processing retry limit reached"
            else:
                stale.status = "uncertain"
                stale.last_error = "Worker stopped during an effectful operation"
            chat_outcome(db, stale, stale.status, False)
        db.flush()
        row = (
            db.query(models.ChatWork)
            .filter(
                or_(
                    and_(
                        models.ChatWork.status.in_(["pending", "reply_ready"]),
                        models.ChatWork.next_attempt_at <= now,
                        or_(
                            models.ChatWork.lease_until.is_(None),
                            models.ChatWork.lease_until < now,
                        ),
                    ),
                    and_(
                        work.attempts < 3,
                        or_(
                            work.attempts < 2,
                            work.payload["delivery_channel"].as_string().is_(None),
                        ),
                        models.ChatWork.status == "processing",
                        models.ChatWork.lease_until < now,
                    ),
                )
            )
            .order_by(
                case(
                    (
                        or_(
                            models.ChatWork.payload["slack_decision"]
                            .as_string()
                            .is_not(None),
                            models.ChatWork.payload["mattermost_decision"]
                            .as_string()
                            .is_not(None),
                        ),
                        0,
                    ),
                    else_=1,
                ),
                models.ChatWork.created_at,
            )
            .with_for_update(skip_locked=True)
            .first()
        )
        if row is None:
            db.commit()
            return None
        row.status = "processing"
        row.attempts += 1
        row.lease_token = str(uuid.uuid4())
        row.lease_until = now + timedelta(seconds=180)
        db.commit()
        row._chat_lease_token = row.lease_token
        return row

    def transition(
        self, db: Session, row: models.ChatWork, status: str, **values: Any
    ) -> bool:
        if status == "cancelled" and not values.get("last_error"):
            raise ValueError("A cancelled chat job requires a reason")
        # A provider refusal is safe to retry. An ambiguous post or an
        # operation that already has a message id must never be replayed.
        retrying = False
        if (
            row.payload.get("delivery_channel")
            and not row.provider_message_id
            and not values.get("provider_message_id")
            and (
                status == "failed" or (status == "pending" and values.get("last_error"))
            )
        ):
            now = datetime.utcnow()
            retry_at = values.get("next_attempt_at", now + timedelta(seconds=3))
            deadline = row.payload.get("delivery_deadline")
            retrying = row.attempts < 2 and (
                not deadline or retry_at < datetime.fromisoformat(deadline)
            )
            status = "pending" if retrying else "failed"
            values.update(lease_until=None, next_attempt_at=retry_at)
        updated = (
            db.query(models.ChatWork)
            .filter_by(
                id=row.id,
                lease_token=getattr(row, "_chat_lease_token", row.lease_token),
            )
            .filter(models.ChatWork.lease_until > datetime.utcnow())
            .update(
                {"status": status, "updated_at": datetime.utcnow(), **values},
                synchronize_session=False,
            )
        )
        if updated and row.payload.get("delivery_channel"):
            from .notification_delivery import chat_outcome

            chat_outcome(
                db,
                row,
                "retrying" if retrying else status,
                bool(values.get("provider_message_id")),
                values.get("last_error"),
            )
        db.commit()
        if not updated:
            raise ChatLeaseLostError("Chat job lease expired or was reclaimed")
        db.refresh(row)
        return True


crud_chat = CRUDChat()
