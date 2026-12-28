"""CRUD operations for durable Agent Control command persistence."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Union

from sqlalchemy import (
    ColumnElement,
    String,
    Text,
    and_,
    cast,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_execution, ordinary_session_id

from .base import CRUDBase

#: Envelope key set while the agent holds a forwarded prompt behind a turn.
#: Server-only bookkeeping; stripped from what is sent to the agent.
HELD_BY_AGENT_KEY = "_held_by_agent"
#: Envelope key on a note row that is really a Talk prompt for a terminal
#: session, delivered by the session's hooks. It is listed, followed and
#: cancelled like a queued command.
HOOK_PROMPT_KEY = "_talk_prompt"


def is_hook_prompt(record: Any) -> bool:
    """Whether a note row carries a Talk prompt for the session's hooks."""
    envelope = getattr(record, "envelope", None)
    return (
        getattr(record, "kind", None) == "note"
        and isinstance(envelope, dict)
        and envelope.get(HOOK_PROMPT_KEY) is True
    )


def is_prompt_record(record: Any) -> bool:
    """A command row, or a note row carrying a hook-delivered Talk prompt."""
    return getattr(record, "kind", None) == "command" or is_hook_prompt(record)


AgentControlCommand = models.AgentControlCommand

# Server-owned terminal payload stored on the persisted envelope after a
# command_result / command_error. Pending redelivery never includes this key
# because results arrive only after the command has left pending.
COMMAND_RESULT_ENVELOPE_KEY = "_result"
NATIVE_CI_DELIVERY_KEY = "_native_ci_delivery"
NATIVE_CI_FOLLOWUP_KEY = "_native_ci_followup"
#: Envelope key holding where the gateway put a note in the conversation.
GATEWAY_PLACEMENT_KEY = "_gateway_placement"


@dataclass(frozen=True)
class SessionNoteSummary:
    """What one runtime session's notes look like from a list row.

    The count answers "was this session steered", the author answers "by
    whom", and the credential kind is what separates a note a person wrote
    from one another agent wrote.
    """

    note_count: int
    latest_author_display: Optional[str]
    latest_author_auth_method: Optional[str]
    latest_note_at: Optional[datetime]


# Pending and claimed still will, delivered and acked already did. Cancelled, expired and
# failed never steered, so they do not belong on the sessions-list badge.
# ``list_notes`` still returns those rows: the composer is the history of what
# was written, including a withdrawal.
NOTE_STATUSES_THAT_STEER = ("pending", "claimed", "delivered", "acked")


def _ordinary_target(account_id: Any, agent_id: Any = None) -> ColumnElement[bool]:
    """Apply the resource boundary even when addressed by receipt or agent."""
    target = models.AgentControlCommand
    return and_(
        or_(
            target.runtime_session_id.is_(None),
            ordinary_session_id(
                target.runtime_session_id, account_id, agent_id=agent_id
            ),
        ),
        or_(
            target.flow_execution_id.is_(None),
            select(models.FlowExecution.id)
            .where(
                models.FlowExecution.id == target.flow_execution_id,
                ordinary_execution(),
            )
            .correlate(target)
            .exists(),
        ),
    )


class CRUDAgentControlCommand(CRUDBase[AgentControlCommand]):
    """CRUD operations for persisted Agent Control command envelopes.

    Status state machine: ``pending`` -> ``delivered`` -> ``acked``, with
    ``failed`` (no delivery channel) and ``expired`` (pending past
    ``expires_at``) as terminal side states.
    """

    def create_command(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        runtime_session_id: Optional[Union[uuid.UUID, str]],
        command_id: str,
        envelope: Dict[str, Any],
        source: Optional[str] = None,
        created_by_user_id: Optional[Union[uuid.UUID, str]] = None,
        expires_at: Optional[datetime] = None,
        consuming_account_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> AgentControlCommand:
        """Persist one command envelope as pending before any delivery."""
        # Set created_at explicitly: the DB server_default now() is the
        # transaction timestamp, which ties for same-transaction inserts and
        # would make redelivery order nondeterministic.
        from preloop.utils.control_credentials import protect_control_credentials

        record = AgentControlCommand(
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            account_id=account_id,
            consuming_account_id=consuming_account_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            command_id=command_id,
            envelope=protect_control_credentials(envelope),
            status="pending",
            source=source,
            created_by_user_id=created_by_user_id,
            expires_at=expires_at,
        )
        db.add(record)
        if commit:
            db.commit()
            db.refresh(record)
        else:
            db.flush()
        return record

    def get_for_consumer(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        command_id: str,
        managed_agent_id: Union[uuid.UUID, str],
        for_update: bool = False,
    ) -> Optional[AgentControlCommand]:
        """Read the consumer's in-flight receipt, including after share revocation."""
        query = select(self.model).where(
            _ordinary_target(account_id, managed_agent_id),
            or_(
                self.model.account_id == account_id,
                self.model.consuming_account_id == account_id,
            ),
            self.model.command_id == command_id,
            self.model.managed_agent_id == managed_agent_id,
        )
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return db.scalar(query)

    def bind_session(
        self, db: Session, *, command: AgentControlCommand, runtime_session_id: Any
    ) -> None:
        """Bind a starting command exactly once, before recording its progress."""
        if command.runtime_session_id is not None:
            return
        command.runtime_session_id = runtime_session_id
        command.envelope = {
            **command.envelope,
            "runtime_session_id": str(runtime_session_id),
        }
        db.add(command)
        db.flush()

    def try_admission_lock(self, db: Session, *, key: str) -> bool:
        """Serialize admission through the first durable write, across replicas.

        Never wait behind a request that may need the same event loop to commit.
        A busy key is an uncertain outcome. Callers must check the receipt.
        """
        return bool(
            db.scalar(
                select(
                    func.pg_try_advisory_xact_lock(
                        func.hashtextextended("agent-control:" + key, 0)
                    )
                )
            )
        )

    def get_by_client_request_id(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        created_by_user_id: uuid.UUID,
        client_request_id: str,
    ) -> Optional[AgentControlCommand]:
        """Resolve a sender's id across agents for as long as the row exists.

        An owner cannot read the consumer's receipts. Check the target after
        lookup so changing agents cannot turn a retry into a fresh dispatch.
        The metadata branch recognizes commands written before private bindings.
        """
        command = self.model
        envelope = command.envelope
        return db.scalar(
            select(command)
            .where(
                func.coalesce(command.consuming_account_id, command.account_id)
                == account_id,
                command.created_by_user_id == created_by_user_id,
                or_(
                    envelope["_client_request"]["id"].astext == client_request_id,
                    (command.kind == "command")
                    & (envelope["name"].astext == "send_message")
                    & (
                        envelope["payload"]["metadata"]["client_request_id"].astext
                        == client_request_id
                    ),
                ),
            )
            .order_by(command.created_at, command.id)
            .execution_options(populate_existing=True)
            .limit(1)
        )

    def reserve_socket_write(
        self, db: Session, *, record: AgentControlCommand, authorized: bool
    ) -> bool:
        """Take one keyed command out of the cancelable queue before socket I/O.

        A crash after this commit is uncertain. Only a runtime receipt may
        confirm delivery. Neither reconnect nor broker fan-out can type it again.
        """
        locked = (
            self.get_for_consumer(
                db,
                account_id=record.account_id,
                managed_agent_id=record.managed_agent_id,
                command_id=record.command_id,
                for_update=True,
            )
            if record.managed_agent_id
            else None
        )
        if (
            locked is None
            or locked.status != "pending"
            or locked.envelope.get("_write_started")
            or (locked.expires_at and locked.expires_at <= datetime.now(timezone.utc))
        ):
            return False
        if authorized:
            locked.envelope = {**locked.envelope, "_write_started": True}
        else:
            locked.status = "failed"
            locked.last_error = "Control is no longer available."
        db.commit()
        return authorized

    def latest_session_action(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        agent_id: uuid.UUID,
        session_id: uuid.UUID,
    ) -> Optional[AgentControlCommand]:
        """Find the effective claim or release, including a change in flight."""
        command = self.model
        return db.scalar(
            select(command)
            .where(
                command.account_id == account_id,
                command.managed_agent_id == agent_id,
                command.kind == "command",
                command.envelope["name"].astext.in_(("request_takeover", "release")),
                func.coalesce(
                    command.envelope["payload"]["target_session_id"].astext,
                    func.cast(command.runtime_session_id, String),
                )
                == str(session_id),
                or_(
                    command.status == "acked",
                    command.status.in_(("pending", "delivered"))
                    & (command.expires_at > datetime.now(timezone.utc)),
                ),
            )
            .order_by(command.created_at.desc(), command.id.desc())
            .execution_options(populate_existing=True)
            .limit(1)
        )

    def commit_hook_prompt(
        self,
        db: Session,
        *,
        note: AgentControlCommand,
        text: str,
        binding: dict[str, str] | None,
    ) -> None:
        """Expose a queued hook prompt and its retry identity atomically."""
        note.envelope = {
            **note.envelope,
            HOOK_PROMPT_KEY: True,
            "payload": {
                **(note.envelope.get("payload") or {}),
                "text": text,
                "target_session_id": str(note.runtime_session_id),
                "session_mode": "existing",
            },
            **({"_client_request": binding} if binding else {}),
        }
        db.commit()

    def claim_follow_up(self, db: Session, *, record_id: Any, key: str) -> bool:
        """Claim the one follow-up of a failed command, before it is sent.

        One conditional UPDATE, committed at once: a failure that an agent
        reports twice, or that two connections report, is followed up once.

        Args:
            db: Database session.
            record_id: Primary key of the failed command.
            key: Metadata key of the envelope's payload that holds the claim.

        Returns:
            True when this call holds the claim.
        """
        model = self.model
        path = ["payload", "metadata", key]
        claimed = db.execute(
            update(model)
            .where(
                model.id == record_id,
                model.status == "failed",
                func.coalesce(model.envelope[path].astext, "") == "",
            )
            .values(
                envelope=func.jsonb_set(
                    model.envelope,
                    cast(path, ARRAY(Text)),
                    func.to_jsonb(cast(datetime.now(timezone.utc).isoformat(), Text)),
                    True,
                )
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        return bool(claimed.rowcount)

    def readable_by(
        self, db: Session, *, account_id: Union[uuid.UUID, str], command_id: str
    ) -> Optional[AgentControlCommand]:
        """Read a prompt or note that an account sent, also to a shared agent.

        Args:
            db: Database session.
            account_id: The account that sent it.
            command_id: Its envelope id.

        Returns:
            The record, or None when this account did not send it.
        """
        return db.scalars(
            select(self.model)
            .where(
                or_(
                    self.model.account_id == account_id,
                    self.model.consuming_account_id == account_id,
                ),
                self.model.command_id == command_id,
            )
            .limit(1)
        ).first()

    def get_by_command_id(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        command_id: str,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
    ) -> Optional[AgentControlCommand]:
        """Resolve one command by its account-scoped envelope id.

        When ``managed_agent_id`` is provided, the lookup is additionally
        scoped to that agent so a peer agent in the same account cannot
        ack or mark delivery for another agent's commands.
        """
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.command_id == command_id,
        )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        return query.populate_existing().first()

    def mark_delivered(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        command_id: str,
        delivered_at: datetime,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> Optional[AgentControlCommand]:
        """Transition a pending command to delivered (idempotent)."""
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.command_id == command_id,
            AgentControlCommand.status == "pending",
            AgentControlCommand.kind == "command",
        )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        query.update(
            {"status": "delivered", "delivered_at": delivered_at},
            synchronize_session="fetch",
        )
        if commit:
            db.commit()
        return self.get_by_command_id(
            db,
            account_id=account_id,
            command_id=command_id,
            managed_agent_id=managed_agent_id,
        )

    def mark_acked(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        command_id: str,
        acked_at: datetime,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> Optional[AgentControlCommand]:
        """Record end-to-end acknowledgement from the runtime plugin.

        Returns ``None`` for unknown command ids (or ids belonging to a
        different agent when ``managed_agent_id`` is set) so callers can
        log and continue — acks are tolerant, never errors.
        """
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.command_id == command_id,
            AgentControlCommand.status.in_(["pending", "delivered"]),
            AgentControlCommand.kind == "command",
        )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        query.update(
            {
                "status": "acked",
                "acked_at": acked_at,
                "delivered_at": func.coalesce(
                    AgentControlCommand.delivered_at, acked_at
                ),
            },
            synchronize_session="fetch",
        )
        if commit:
            db.commit()
        return self.get_by_command_id(
            db,
            account_id=account_id,
            command_id=command_id,
            managed_agent_id=managed_agent_id,
        )

    def mark_failed(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        command_id: str,
        error: str,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> Optional[AgentControlCommand]:
        """Mark a command as failed when no delivery channel was available."""
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.command_id == command_id,
            AgentControlCommand.kind == "command",
        )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        query.filter(AgentControlCommand.status == "pending").update(
            {"status": "failed", "last_error": error}, synchronize_session="fetch"
        )
        query.filter(
            or_(
                AgentControlCommand.last_error.is_(None),
                AgentControlCommand.last_error != error,
            )
        ).update({"last_error": error}, synchronize_session="fetch")
        if commit:
            db.commit()
        return self.get_by_command_id(
            db,
            account_id=account_id,
            command_id=command_id,
            managed_agent_id=managed_agent_id,
        )

    def mark_terminal_result(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        command_id: str,
        result_payload: Dict[str, Any],
        failed: bool = False,
        error: Optional[str] = None,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> Optional[AgentControlCommand]:
        """Record a terminal command_result / command_error on the row.

        A repeated final payload does not flip an already-terminal command
        (failed, expired, cancelled, or a row that already stores a result).
        Success leaves status ``acked``; an error moves pending/delivered/acked
        to ``failed``. The row is locked for update so a concurrent
        ``command_result`` and timeout ``stop`` cannot both write; the first
        commit keeps the payload.

        Args:
            db: Database session.
            account_id: Owning account.
            command_id: Envelope id.
            result_payload: Sanitized runtime result (reply_text, error, ...).
            failed: True when this is a command_error or failed status.
            error: Optional last_error text when ``failed`` is True.
            managed_agent_id: Optional agent scope.
            commit: Whether to commit.

        Returns:
            The command row, or None when it does not exist.
        """
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.command_id == command_id,
            AgentControlCommand.kind == "command",
        )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        record = query.with_for_update().populate_existing().first()
        if record is None:
            return None
        envelope = dict(record.envelope) if isinstance(record.envelope, dict) else {}
        if isinstance(envelope.get(COMMAND_RESULT_ENVELOPE_KEY), dict):
            return record
        if record.status in {"expired", "cancelled"}:
            return record
        if record.status == "failed":
            return record
        envelope[COMMAND_RESULT_ENVELOPE_KEY] = dict(result_payload)
        record.envelope = envelope
        flag_modified(record, "envelope")
        if failed and record.status in {"pending", "delivered", "acked"}:
            record.status = "failed"
            record.last_error = (error or "command_error")[:2000]
        if commit:
            db.commit()
            db.refresh(record)
        else:
            db.flush()
        return record

    def command_result_payload(
        self, record: Optional[AgentControlCommand]
    ) -> Optional[Dict[str, Any]]:
        """Return the stored terminal result payload, if any."""
        if record is None or not isinstance(record.envelope, dict):
            return None
        payload = record.envelope.get(COMMAND_RESULT_ENVELOPE_KEY)
        return dict(payload) if isinstance(payload, dict) else None

    def get_undelivered_for_agent(
        self,
        db: Session,
        *,
        managed_agent_id: Union[uuid.UUID, str],
        now: datetime,
        account_id: Optional[Union[uuid.UUID, str]] = None,
        limit: int = 100,
    ) -> List[AgentControlCommand]:
        """List pending, unexpired commands for redelivery in send order.

        ``limit`` caps how many envelopes are loaded per reconnect so a
        long offline period cannot flood the WebSocket or RAM.
        """
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id)
        )
        if account_id is not None:
            query = query.filter(AgentControlCommand.account_id == account_id)
        return (
            query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id,
                AgentControlCommand.kind == "command",
                AgentControlCommand.envelope["_write_started"].is_(None),
                func.coalesce(
                    AgentControlCommand.envelope["payload"]["delivery_route"].astext, ""
                )
                != "herdr_pane",
                AgentControlCommand.status == "pending",
                (AgentControlCommand.expires_at.is_(None))
                | (AgentControlCommand.expires_at > now),
            )
            .order_by(AgentControlCommand.created_at, AgentControlCommand.id)
            .limit(max(1, limit))
            .all()
        )

    def list_queued_prompts(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
        now: Optional[datetime] = None,
        limit: int = 100,
        sender_id: uuid.UUID | None = None,
    ) -> List[AgentControlCommand]:
        """List prompts still waiting to be sent, oldest first.

        Args:
            db: Database session.
            account_id: Owning or consuming account.
            managed_agent_id: Agent the prompts address.
            runtime_session_id: Restrict to one session when set.
            now: Unexpired-at reference; defaults to the current time.
            limit: Maximum rows returned.

        Returns:
            Pending ``send_message`` commands in send order.
        """
        now = now or datetime.now(timezone.utc)
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id),
            or_(
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.consuming_account_id == account_id,
            ),
            AgentControlCommand.managed_agent_id == managed_agent_id,
            or_(
                (AgentControlCommand.kind == "command")
                & (AgentControlCommand.envelope["name"].astext == "send_message"),
                (AgentControlCommand.kind == "note")
                & (AgentControlCommand.envelope[HOOK_PROMPT_KEY].astext == "true"),
            ),
            or_(
                (AgentControlCommand.status == "pending")
                & AgentControlCommand.envelope["_write_started"].is_(None),
                # Forwarded mid-turn: the agent holds it until the turn ends.
                (AgentControlCommand.status.in_(("delivered", "acked")))
                & (AgentControlCommand.envelope[HELD_BY_AGENT_KEY].astext == "true"),
            ),
            (AgentControlCommand.expires_at.is_(None))
            | (AgentControlCommand.expires_at > now),
        )
        if sender_id is not None:
            query = query.filter(
                or_(
                    AgentControlCommand.envelope["_client_request"].is_(None),
                    AgentControlCommand.created_by_user_id == sender_id,
                )
            )
        if runtime_session_id is not None:
            query = query.filter(
                AgentControlCommand.runtime_session_id == runtime_session_id
            )
        return (
            query.order_by(AgentControlCommand.created_at, AgentControlCommand.id)
            .limit(max(1, limit))
            .all()
        )

    def mark_held_by_agent(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        command_id: str,
        held: bool,
    ) -> bool:
        """Record whether the agent is holding a forwarded prompt behind a turn.

        A prompt sent while a turn runs is delivered to the agent at once and
        queued there, so its status is no longer ``pending``; this marker keeps
        it in the queue until the agent dequeues or starts it.

        Args:
            db: Database session.
            account_id: Owning or consuming account.
            managed_agent_id: Agent the prompt addresses.
            command_id: The prompt's command id.
            held: True when the agent queued it, False once it left the queue.

        Returns:
            True when a prompt row was updated.
        """
        record = (
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id, managed_agent_id),
                or_(
                    AgentControlCommand.account_id == account_id,
                    AgentControlCommand.consuming_account_id == account_id,
                ),
                AgentControlCommand.managed_agent_id == managed_agent_id,
                AgentControlCommand.command_id == command_id,
                AgentControlCommand.kind == "command",
            )
            .with_for_update()
            .populate_existing()
            .first()
        )
        if record is None or not isinstance(record.envelope, dict):
            return False
        if bool(record.envelope.get(HELD_BY_AGENT_KEY)) == held:
            return False
        envelope = dict(record.envelope)
        if held:
            envelope[HELD_BY_AGENT_KEY] = True
        else:
            envelope.pop(HELD_BY_AGENT_KEY, None)
        record.envelope = envelope
        flag_modified(record, "envelope")
        db.add(record)
        db.flush()
        return True

    def queue_position(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        command_id: str,
    ) -> Optional[int]:
        """Return the 1-based place of a queued prompt in its session's queue.

        Args:
            db: Database session.
            account_id: Owning account of the agent.
            managed_agent_id: Agent the prompt addresses.
            command_id: The queued prompt's command id.

        Returns:
            The position, or None when the prompt is no longer queued.
        """
        record = self.get_by_command_id(
            db,
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            command_id=command_id,
        )
        if record is None:
            return None
        queued = self.list_queued_prompts(
            db,
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=record.runtime_session_id,
        )
        for index, row in enumerate(queued, start=1):
            if row.command_id == command_id:
                return index
        return None

    def cancel_queued_prompt(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        command_id: str,
        cancelled_by_user_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> Optional[AgentControlCommand]:
        """Withdraw a queued prompt that has not been sent yet.

        Args:
            db: Database session.
            account_id: Owning or consuming account.
            managed_agent_id: Agent the prompt addresses.
            command_id: The queued prompt's command id.
            cancelled_by_user_id: Operator who cancelled it.
            commit: Commit the change.

        Returns:
            The row (status ``cancelled`` when it was still pending), or
            None when no such prompt exists.
        """
        record = self.get_for_consumer(
            db,
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            command_id=command_id,
        )
        if record is None or not is_prompt_record(record):
            return None
        if record.status == "pending":
            record.status = "cancelled"
            record.cancelled_at = datetime.now(timezone.utc)
            record.cancelled_by_user_id = cancelled_by_user_id
            if commit:
                db.commit()
        return record

    def mark_delivered_many(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        command_ids: List[str],
        delivered_at: datetime,
        commit: bool = True,
    ) -> int:
        """Batch-transition pending commands to delivered (one commit)."""
        if not command_ids:
            return 0
        updated = (
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id, managed_agent_id),
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.managed_agent_id == managed_agent_id,
                AgentControlCommand.command_id.in_(command_ids),
                AgentControlCommand.kind == "command",
                AgentControlCommand.status == "pending",
            )
            .update(
                {
                    "status": "delivered",
                    "delivered_at": delivered_at,
                },
                synchronize_session="fetch",
            )
        )
        if commit:
            db.commit()
        return int(updated)

    def expire_stale(
        self,
        db: Session,
        *,
        now: datetime,
        account_id: Optional[Union[uuid.UUID, str]] = None,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> int:
        """Mark pending commands past their expires_at as expired."""
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id, managed_agent_id)
        )
        if account_id is not None:
            query = query.filter(AgentControlCommand.account_id == account_id)
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        expired = query.filter(
            AgentControlCommand.status == "pending",
            func.coalesce(
                AgentControlCommand.envelope["payload"]["delivery_route"].astext, ""
            )
            != "herdr_pane",
            AgentControlCommand.expires_at.isnot(None),
            AgentControlCommand.expires_at <= now,
        ).update({"status": "expired", "expired_at": now}, synchronize_session="fetch")
        if commit:
            db.commit()
        return int(expired)

    def list_recent_for_agent(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        limit: int = 50,
    ) -> List[AgentControlCommand]:
        """List an agent's most recent commands (newest first, for UI)."""
        return (
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id, managed_agent_id),
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.managed_agent_id == managed_agent_id,
                AgentControlCommand.kind == "command",
            )
            .order_by(
                AgentControlCommand.created_at.desc(), AgentControlCommand.id.desc()
            )
            .limit(limit)
            .all()
        )

    # --- operator notes ----------------------------------------------------

    def create_note(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Optional[Union[uuid.UUID, str]],
        runtime_session_id: Optional[Union[uuid.UUID, str]],
        note_id: str,
        body: str,
        envelope: Dict[str, Any],
        author_display: Optional[str],
        author_auth_method: Optional[str],
        created_by_user_id: Optional[Union[uuid.UUID, str]],
        expires_at: Optional[datetime],
        source: Optional[str] = None,
        created_by_managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
        flow_execution_id: Optional[uuid.UUID] = None,
    ) -> AgentControlCommand:
        """Persist one operator note as pending, before any delivery.

        The A2A-shaped ``envelope`` is stored verbatim so a future A2A
        endpoint can hand back exactly what was recorded, and so the delivered
        text can be rebuilt from the row alone.

        ``created_by_managed_agent_id`` is the author when the author is an
        agent (the ``send_note`` tool) rather than a person; the two author
        columns are never both set.
        """
        record = AgentControlCommand(
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            command_id=note_id,
            kind="note",
            flow_execution_id=flow_execution_id,
            envelope=envelope,
            body=body,
            author_display=author_display,
            author_auth_method=author_auth_method,
            status="pending",
            source=source,
            created_by_user_id=created_by_user_id,
            created_by_managed_agent_id=created_by_managed_agent_id,
            expires_at=expires_at,
        )
        db.add(record)
        if commit:
            db.commit()
            db.refresh(record)
        else:
            db.flush()
        return record

    def get_note(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        note_id: str,
    ) -> Optional[AgentControlCommand]:
        """Resolve one note by id inside the caller's account."""
        return (
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id),
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.command_id == note_id,
                AgentControlCommand.kind == "note",
                # Keyed hook prompts have their own sender-scoped queue and receipt.
                AgentControlCommand.envelope["_client_request"].is_(None),
            )
            .first()
        )

    def _notes_query(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
        state: Optional[str] = None,
    ) -> Any:
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.kind == "note",
            # Keyed hook prompts have their own sender-scoped queue and receipt.
            AgentControlCommand.envelope["_client_request"].is_(None),
        )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        if runtime_session_id is not None:
            query = query.filter(
                AgentControlCommand.runtime_session_id == runtime_session_id
            )
        if state is not None:
            query = query.filter(
                AgentControlCommand.status
                == ("acked" if state == "acknowledged" else state)
            )
        return query

    def list_notes(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
        limit: int = 50,
        state: Optional[str] = None,
        offset: int = 0,
    ) -> List[AgentControlCommand]:
        """List notes for an agent or a session, newest first.

        This is the composer history, so withdrawn, expired and failed notes
        stay in the list. The sessions-list badge uses
        ``note_summaries_for_sessions``, which counts only notes that steered
        or still will.
        """
        return (
            self._notes_query(
                db,
                account_id=account_id,
                managed_agent_id=managed_agent_id,
                runtime_session_id=runtime_session_id,
                state=state,
            )
            .order_by(
                AgentControlCommand.created_at.desc(), AgentControlCommand.id.desc()
            )
            .offset(max(0, offset))
            .limit(max(1, limit))
            .all()
        )

    def count_notes(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
        state: Optional[str] = None,
    ) -> int:
        """Count the notes ``list_notes`` pages through."""
        return (
            self._notes_query(
                db,
                account_id=account_id,
                managed_agent_id=managed_agent_id,
                runtime_session_id=runtime_session_id,
                state=state,
            )
            .order_by(None)
            .count()
        )

    def list_deliverable_notes(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Optional[Union[uuid.UUID, str]],
        runtime_session_id: Optional[Union[uuid.UUID, str]],
        now: datetime,
        flow_execution_id: Optional[str] = None,
        limit: int = 5,
    ) -> List[AgentControlCommand]:
        """Candidate notes for one session, oldest first.

        A note either names this session or names the agent with no session
        yet (delivered to whichever session the agent opens next). Expired and
        cancelled notes are never candidates. This is the query every governed
        model call runs, so it is covered by the two partial note indexes and
        reads nothing for a session with no note.
        """
        if managed_agent_id is None and runtime_session_id is None:
            return []
        targets = []
        if runtime_session_id is not None:
            targets.append(AgentControlCommand.runtime_session_id == runtime_session_id)
            if flow_execution_id is not None:
                targets.append(
                    (AgentControlCommand.flow_execution_id == flow_execution_id)
                    & (AgentControlCommand.runtime_session_id.is_(None))
                )
        if managed_agent_id is not None:
            targets.append(
                (AgentControlCommand.managed_agent_id == managed_agent_id)
                & (AgentControlCommand.runtime_session_id.is_(None))
            )
        query = db.query(AgentControlCommand).filter(
            _ordinary_target(account_id),
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.kind == "note",
            AgentControlCommand.status == "pending",
            (AgentControlCommand.expires_at.is_(None))
            | (AgentControlCommand.expires_at > now),
        )
        query = query.filter(targets[0] if len(targets) == 1 else or_(*targets))
        # Explicit next-session notes must not be consumed by an already
        # running conversation. Keep this predicate before LIMIT so blocked
        # advice cannot starve ordinary notes behind it.
        session_start = (
            select(models.RuntimeSession.started_at)
            .where(
                models.RuntimeSession.account_id == account_id,
                models.RuntimeSession.id == runtime_session_id,
            )
            .scalar_subquery()
        )
        query = query.filter(
            or_(
                AgentControlCommand.envelope["metadata"]["next_session"]
                .as_boolean()
                .is_not(True),
                session_start > AgentControlCommand.created_at,
            )
        )
        return (
            query.order_by(AgentControlCommand.created_at, AgentControlCommand.id)
            .limit(max(1, limit))
            .all()
        )

    def _native_ci_notes(self, db: Session) -> Any:
        note = AgentControlCommand
        return db.query(note).filter(
            _ordinary_target(None),
            note.kind == "note",
            note.source == "flow_event",
            note.flow_execution_id.is_not(None),
            or_(
                note.envelope[NATIVE_CI_DELIVERY_KEY].is_not(None),
                note.body.startswith('{"source":"webhook","type":"ci_failure",'),
            ),
        )

    def _readmittable_ci_notes(self, db: Session) -> Any:
        from .flow_execution import CRUDFlowExecution

        note = AgentControlCommand
        execution = models.FlowExecution
        return (
            self._native_ci_notes(db)
            .join(execution, note.flow_execution_id == execution.id)
            .filter(
                execution.status.in_(CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES),
                note.status.in_(("pending", "claimed", "expired", "undeliverable")),
                note.envelope[NATIVE_CI_FOLLOWUP_KEY].is_(None),
            )
        )

    def list_readmittable_ci_notes(
        self, db: Session, *, after: uuid.UUID | None, limit: int
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """Find undelivered CI events whose target runs have finished."""
        note = AgentControlCommand
        query = self._readmittable_ci_notes(db).with_entities(
            note.id, models.FlowExecution.flow_id
        )
        if after is not None:
            query = query.filter(note.id > after)
        return [(row.id, row.flow_id) for row in query.order_by(note.id).limit(limit)]

    def lock_readmittable_ci_note(
        self, db: Session, *, note_id: uuid.UUID, flow_id: uuid.UUID
    ) -> AgentControlCommand | None:
        """Serialize re-admission against a competing delivery or recovery."""
        return (
            self._readmittable_ci_notes(db)
            .filter(
                AgentControlCommand.id == note_id,
                models.FlowExecution.flow_id == flow_id,
            )
            .populate_existing()
            .with_for_update(of=AgentControlCommand)
            .one_or_none()
        )

    def finish_ci_followup(
        self,
        note: AgentControlCommand,
        *,
        execution_id: uuid.UUID | str | None = None,
        reason: str | None = None,
    ) -> None:
        """Stage a terminal receipt in the same transaction as admission."""
        note.status = "undeliverable"
        note.undeliverable_at = note.undeliverable_at or datetime.now(timezone.utc)
        note.envelope = {
            **note.envelope,
            NATIVE_CI_FOLLOWUP_KEY: (
                {"state": "re_admitted", "execution_id": str(execution_id)}
                if execution_id is not None
                else {"state": "skipped", "reason": reason}
            ),
        }

    def list_execution_ci_notes(
        self, db: Session, *, account_id: uuid.UUID, execution_id: uuid.UUID
    ) -> list[AgentControlCommand]:
        """Read the execution's recent forwarded CI receipts, including unbound notes."""
        note = AgentControlCommand
        return (
            self._native_ci_notes(db)
            .filter(
                note.account_id == account_id,
                note.flow_execution_id == execution_id,
            )
            .order_by(note.created_at.desc(), note.id.desc())
            .limit(50)
            .all()
        )

    def reject_hook_prompt(
        self, db: Session, *, note: AgentControlCommand, now: datetime
    ) -> bool:
        """Retire a pending hook prompt whose sender has lost access."""
        changed = (
            db.query(self.model)
            .filter(
                self.model.id == note.id,
                self.model.account_id == note.account_id,
                self.model.kind == "note",
                self.model.status == "pending",
                self.model.envelope[HOOK_PROMPT_KEY].astext == "true",
            )
            .update(
                {
                    "status": "undeliverable",
                    "undeliverable_at": now,
                    "undeliverable_reason": "control_unavailable",
                },
                synchronize_session="fetch",
            )
        )
        return changed == 1

    def claim_note(
        self,
        db: Session,
        *,
        note_id: uuid.UUID,
        delivered_at: datetime,
        delivery_channel: str,
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
        turn_index: Optional[int] = None,
        delivery_event: Optional[str] = None,
        defer_delivery: bool = False,
        commit: bool = False,
    ) -> bool:
        """Take one pending note for delivery, exactly once.

        The guard is in the UPDATE (``status = 'pending'``), so two concurrent
        gateway requests for the same session cannot both win: the loser
        matches zero rows and delivers nothing. Callers must only render a
        note this returned ``True`` for.

        ``delivery_event`` records which harness lifecycle point pulled the
        note (``session_start``, ``stop``, ``pre_tool_use``); it is NULL for
        the gateway, which has no hook event to name.
        """
        values: Dict[str, Any] = {
            "status": "claimed" if defer_delivery else "delivered",
            "claimed_at": delivered_at,
            "delivered_at": None if defer_delivery else delivered_at,
            "delivery_channel": delivery_channel,
        }
        if turn_index is not None:
            values["delivered_turn_index"] = turn_index
        if runtime_session_id is not None:
            values["runtime_session_id"] = runtime_session_id
        if delivery_event is not None:
            values["delivery_event"] = delivery_event
        claimed = (
            db.query(AgentControlCommand)
            .filter(
                AgentControlCommand.id == note_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.status == "pending",
            )
            .update(values, synchronize_session="fetch")
        )
        if commit:
            db.commit()
        return int(claimed) == 1

    def list_gateway_carried_notes(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
    ) -> List[AgentControlCommand]:
        """Notes the gateway already put into this session, oldest first.

        They are not in the harness's own history, so every later request of
        the conversation needs them again. Notes delivered before placements
        were recorded have none and are left out: the model answered without
        them long ago. There is no limit: leaving one out would change the
        history the model has already answered. Reads the partial session note
        index, so the cost is this session's own notes.
        """
        note = AgentControlCommand
        return (
            db.query(note)
            .filter(
                note.runtime_session_id == runtime_session_id,
                note.account_id == account_id,
                note.kind == "note",
                note.status.in_(["claimed", "delivered", "acked"]),
                note.delivery_channel == "gateway",
                note.envelope.has_key(GATEWAY_PLACEMENT_KEY),
            )
            .order_by(note.claimed_at, note.created_at, note.id)
            .all()
        )

    def lock_gateway_notes(
        self, db: Session, *, note_ids: Sequence[uuid.UUID]
    ) -> List[AgentControlCommand]:
        """Lock and reload the notes among these that the gateway still holds.

        A note that another request gave back in the meantime is not returned.
        """
        note = AgentControlCommand
        return (
            db.query(note)
            .filter(
                note.id.in_(note_ids),
                note.kind == "note",
                note.status.in_(["claimed", "delivered", "acked"]),
                note.delivery_channel == "gateway",
                note.envelope.has_key(GATEWAY_PLACEMENT_KEY),
            )
            .order_by(note.id)
            .populate_existing()
            .with_for_update()
            .all()
        )

    def set_gateway_placement(
        self, note: AgentControlCommand, placement: Dict[str, Any]
    ) -> None:
        """Record where in the conversation the gateway put this note."""
        note.envelope = {**(note.envelope or {}), GATEWAY_PLACEMENT_KEY: placement}

    def finish_gateway_note(
        self, db: Session, *, note_id: uuid.UUID, now: datetime
    ) -> Optional[AgentControlCommand]:
        """Mark a gateway claim delivered, once, after upstream answered.

        Any request that carries the note may do this, not only the one that
        took it.
        """
        changed = (
            db.query(AgentControlCommand)
            .filter(
                AgentControlCommand.id == note_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.status == "claimed",
                AgentControlCommand.delivery_channel == "gateway",
            )
            .update(
                {"status": "delivered", "delivered_at": now},
                synchronize_session="fetch",
            )
        )
        return db.get(AgentControlCommand, note_id) if changed else None

    def release_gateway_note(
        self, db: Session, *, note_id: uuid.UUID, holder: str
    ) -> Optional[AgentControlCommand]:
        """Withdraw one request that reached no model from a gateway claim.

        Requests of one session can overlap, and a later one repeats a note the
        earlier one took. The note is given back only when no other request
        carries it: it is then pending exactly as it was sent, so the next main
        request or the harness's hook can take it.

        Returns:
            The note if it is pending again, else ``None``.
        """
        locked = self.lock_gateway_notes(db, note_ids=[note_id])
        note = locked[0] if locked else None
        if note is None or note.status != "claimed":
            return None
        placement = note.envelope[GATEWAY_PLACEMENT_KEY]
        holders = list(placement.get("holders") or [])
        if holder not in holders:
            return None
        holders.remove(holder)
        if holders:
            self.set_gateway_placement(note, {**placement, "holders": holders})
            return None
        note.status = "pending"
        note.claimed_at = None
        note.delivery_channel = None
        note.delivered_turn_index = None
        if placement.get("sent_to_agent"):
            note.runtime_session_id = None
        note.envelope = {
            key: value
            for key, value in (note.envelope or {}).items()
            if key != GATEWAY_PLACEMENT_KEY
        }
        return note

    def mark_session_notes_undeliverable(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        reason: Optional[str] = None,
        commit: bool = True,
        transitioned_notes: Optional[List[AgentControlCommand]] = None,
    ) -> int:
        """Fail every note addressed only to this session, in one statement.

        Called when a session ends: a note targeted at that exact session can
        no longer reach it, so it must not sit ``pending`` until its 24h
        expiry and then look like the agent ignored it. A note addressed to
        the *agent* with no session (``runtime_session_id IS NULL``) is
        untouched: it waits for the agent's next run, which is a different
        promise and still keeps it.

        Only ``pending`` and ``claimed`` rows move. A delivered note already reached the
        model and stays delivered. Returns how many rows changed so the
        caller can report one number.
        """
        values: Dict[str, Any] = {
            "status": "undeliverable",
            "undeliverable_at": datetime.now(timezone.utc),
            "undeliverable_reason": "session_ended",
        }
        if reason:
            values["last_error"] = reason[:2000]
        statement = (
            update(AgentControlCommand)
            .where(
                _ordinary_target(account_id),
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.runtime_session_id == runtime_session_id,
                AgentControlCommand.status.in_(["pending", "claimed"]),
            )
            .values(values)
            .returning(AgentControlCommand)
        )
        notes = list(db.scalars(statement.execution_options(populate_existing=True)))
        if transitioned_notes is not None:
            transitioned_notes.extend(notes)
        if commit:
            db.commit()
        return len(notes)

    def expire_notes(
        self, db: Session, *, account_id: Union[uuid.UUID, str], now: datetime
    ) -> int:
        """Expire uncarried notes on read and claim, preserving receipt timestamps."""
        return int(
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id),
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.status.in_(["pending", "claimed"]),
                AgentControlCommand.expires_at.isnot(None),
                AgentControlCommand.expires_at <= now,
            )
            .update(
                {"status": "expired", "expired_at": now}, synchronize_session="fetch"
            )
        )

    def finish_claimed_note(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        managed_agent_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        note_id: str,
        now: datetime,
        undeliverable_reason: Optional[str] = None,
    ) -> Optional[AgentControlCommand]:
        """Atomically acknowledge only this authenticated agent session's claim."""
        values = (
            {
                "status": "undeliverable",
                "undeliverable_at": now,
                "undeliverable_reason": undeliverable_reason,
            }
            if undeliverable_reason
            else {"status": "delivered", "delivered_at": now}
        )
        changed = (
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id),
                AgentControlCommand.account_id == account_id,
                or_(
                    AgentControlCommand.managed_agent_id == managed_agent_id,
                    AgentControlCommand.managed_agent_id.is_(None)
                    & AgentControlCommand.flow_execution_id.is_not(None)
                    & (AgentControlCommand.source == "flow_event"),
                ),
                AgentControlCommand.runtime_session_id == runtime_session_id,
                AgentControlCommand.command_id == note_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.status == "claimed",
            )
            .update(values, synchronize_session="fetch")
        )
        return (
            self.get_note(db, account_id=account_id, note_id=note_id)
            if changed
            else None
        )

    def cancel_pending_session_notes(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        user_id: Any,
    ) -> int:
        """A resumed prompt supersedes pending notes; delivered notes stay read."""
        rows = (
            db.query(AgentControlCommand)
            .filter(
                _ordinary_target(account_id),
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.runtime_session_id == runtime_session_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.status == "pending",
            )
            .with_for_update()
            .all()
        )
        for row in rows:
            row.status = "cancelled"
            row.cancelled_at = datetime.now(timezone.utc)
            row.cancelled_by_user_id = user_id
            row.last_error = "Superseded by a prompt resuming this session"
        db.flush()
        return len(rows)

    def cancel_note(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        note_id: str,
        cancelled_at: datetime,
        cancelled_by_user_id: Optional[Union[uuid.UUID, str]] = None,
        commit: bool = True,
    ) -> Optional[AgentControlCommand]:
        """Withdraw a note that has not been delivered yet.

        Cancelling is a state, never a delete: a delivered note cannot be
        unsent, and the row stays either way.
        """
        record = self.get_note(db, account_id=account_id, note_id=note_id)
        if record is None:
            return None
        if record.status == "pending":
            record.status = "cancelled"
            record.cancelled_at = cancelled_at
            record.cancelled_by_user_id = cancelled_by_user_id
            if commit:
                db.commit()
        return record

    def count_recent_notes_by_author(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        created_by_user_id: Optional[Union[uuid.UUID, str]] = None,
        since: datetime,
        managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
        created_by_managed_agent_id: Optional[Union[uuid.UUID, str]] = None,
    ) -> int:
        """Count one author's recent notes to one agent or session.

        Agent scope is the default rate-limit key. When the target has no
        managed agent (a flow execution on an account credential), the count
        is per session so that path is not unlimited.

        The author is either a user or, for notes written by the ``send_note``
        tool, a managed agent. Naming neither is a programming error: the
        count would be every author's notes, which is not a rate limit.
        """
        if (created_by_user_id is None) == (created_by_managed_agent_id is None):
            raise ValueError(
                "Name exactly one author: created_by_user_id or "
                "created_by_managed_agent_id"
            )
        query = db.query(AgentControlCommand).filter(
            AgentControlCommand.account_id == account_id,
            AgentControlCommand.kind == "note",
            AgentControlCommand.created_at >= since,
        )
        if created_by_user_id is not None:
            query = query.filter(
                AgentControlCommand.created_by_user_id == created_by_user_id
            )
        else:
            query = query.filter(
                AgentControlCommand.created_by_managed_agent_id
                == created_by_managed_agent_id
            )
        if managed_agent_id is not None:
            query = query.filter(
                AgentControlCommand.managed_agent_id == managed_agent_id
            )
        elif runtime_session_id is not None:
            query = query.filter(
                AgentControlCommand.runtime_session_id == runtime_session_id
            )
        return int(query.count())

    def note_summaries_for_sessions(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_ids: Iterable[Union[uuid.UUID, str]],
    ) -> Dict[str, SessionNoteSummary]:
        """Summarise the notes on each of these sessions, in one query.

        The sessions list shows "this session was noted, and by whom", so it
        needs a count and the newest author per row. One statement covers the
        whole page: the window functions carry the count beside the newest
        row, so a page of fifty sessions reads the note index once instead of
        once per row. Sessions with no note are simply absent from the result,
        which is what lets a caller render nothing for them.

        Only notes that steered (or still will) count: cancelled, expired and
        failed rows never reached the agent, so a session whose only note was
        withdrawn does not show as steered. The composer list is the other
        surface and still includes those rows as history.
        """
        wanted: List[uuid.UUID] = []
        seen: set[uuid.UUID] = set()
        for value in runtime_session_ids or ():
            try:
                session_id = (
                    value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
                )
            except (AttributeError, TypeError, ValueError):
                # A synthetic list row (standalone API calls) has no session.
                continue
            if session_id not in seen:
                seen.add(session_id)
                wanted.append(session_id)
        if not wanted:
            return {}

        newest = func.row_number().over(
            partition_by=AgentControlCommand.runtime_session_id,
            order_by=(
                AgentControlCommand.created_at.desc(),
                AgentControlCommand.id.desc(),
            ),
        )
        note_count = func.count().over(
            partition_by=AgentControlCommand.runtime_session_id
        )
        ranked = (
            select(
                AgentControlCommand.runtime_session_id.label("runtime_session_id"),
                AgentControlCommand.author_display.label("author_display"),
                AgentControlCommand.author_auth_method.label("author_auth_method"),
                AgentControlCommand.created_at.label("created_at"),
                note_count.label("note_count"),
                newest.label("rank"),
            )
            .where(
                AgentControlCommand.account_id == account_id,
                AgentControlCommand.kind == "note",
                AgentControlCommand.status.in_(NOTE_STATUSES_THAT_STEER),
                AgentControlCommand.runtime_session_id.in_(wanted),
            )
            .subquery()
        )
        rows = db.execute(select(ranked).where(ranked.c.rank == 1)).all()
        return {
            str(row.runtime_session_id): SessionNoteSummary(
                note_count=int(row.note_count),
                latest_author_display=row.author_display,
                latest_author_auth_method=row.author_auth_method,
                latest_note_at=row.created_at,
            )
            for row in rows
        }
