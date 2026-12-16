"""Self-hosted flow runner registered by the Preloop CLI."""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Index,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from .base import Base

#: Slots a runner gets when nobody says otherwise. Two, not one: a single
#: slot makes one long review block every other flow the account routes to
#: this machine, and two is what an ordinary laptop or small VM can host
#: without the jobs starving each other.
DEFAULT_RUNNER_CONCURRENCY = 2

#: Ceiling on what an owner or a runner may ask for. A runner is someone's
#: workstation or small VM; an unbounded value is a mistake, not a plan.
MAX_RUNNER_CONCURRENCY = 32


#: ``flow_runner.enrollment_source`` of an inventory-only runner (#2866).
INVENTORY_ONLY_SOURCE = "claude_org"


class FlowRunner(Base):
    """A CLI process that leases and runs flow executions.

    User/account level: who registered it, visible to the account.
    Optional instance_id when a self-hosted control plane reports through
    instance_tracker.
    """

    __tablename__ = "flow_runner"
    __table_args__ = (
        CheckConstraint(
            "flow_execution_consent IN ('always', 'ask_me', 'never')",
            name="ck_flow_runner_execution_consent",
        ),
        CheckConstraint(
            "enrollment_source IN ('user', 'claude_org')",
            name="ck_flow_runner_enrollment_source",
        ),
        Index("ix_flow_runner_account_retired", "account_id", "retired_at"),
    )

    flow_execution_consent: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ask_me", server_default="ask_me"
    )
    #: ``user`` for a runner a signed-in user registered; ``claude_org`` for
    #: the inventory-only runner a Claude organization bootstrap enrolled
    #: (#2866). A ``claude_org`` runner is never offered a job and its
    #: consent cannot change.
    enrollment_source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="user", server_default="user"
    )
    #: The organization device this runner was enrolled for.
    claude_org_device_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("claude_org_device.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    registered_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    instance_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("instances.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    workstation_fingerprint: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    hostname: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    os: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    arch: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    labels: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    #: One-shot CI runner (``preloop runner fg --once --ephemeral``). Its row
    #: belongs to a single process, so a lapsed heartbeat means the process is
    #: gone for good and the row is deleted rather than kept offline.
    ephemeral: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", index=True
    )
    paused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    accept_untagged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="offline", index=True
    )
    last_heartbeat: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    #: How many executions this runner may hold at once. The server side
    #: value is the ceiling: the owner edits it in the console, and a runner
    #: process may report less, never more.
    concurrency: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_RUNNER_CONCURRENCY,
        server_default=str(DEFAULT_RUNNER_CONCURRENCY),
    )
    #: What the connected runner process last said it can run at once. None
    #: until a runner that speaks concurrency connects.
    reported_concurrency: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    publication_capabilities: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    capabilities: Mapped[Dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    #: Last harness inventory the runner published (#1480); null means the
    #: runner predates inventory ("inventory unknown").
    harness_inventory: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSONB, nullable=True
    )
    harness_inventory_updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: Presence (#1506). When the runner said ``going_to_sleep``; cleared by
    #: the next heartbeat or reconnect. Set means "asleep" once it drops.
    sleep_signaled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: OS idle time the runner last reported, in seconds; null when unknown.
    os_idle_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    #: Last presence state the server derived, and since when.
    presence_state: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    presence_since: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Scheduling revision (work_39): starts at 1 and increases in the same
    #: flush as any change to ``REVISIONED_RUNNER_COLUMNS``, so a bulk action
    #: previewed against one setting can tell it changed before apply.
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    #: Retired runners take no new leases; assigned work may finish, after
    #: which the runner's reconnects are refused. History is kept.
    retired_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retired_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL", name="fk_flow_runner_retired_by"),
        nullable=True,
    )

    account = relationship("Account")
    registered_by = relationship("User", foreign_keys=[registered_by_user_id])
    assignments = relationship(
        "FlowRunnerAssignment",
        back_populates="runner",
        cascade="all, delete-orphan",
        order_by="FlowRunnerAssignment.assigned_at",
        lazy="selectin",
    )

    @property
    def capacity(self) -> int:
        """Slots this runner may fill right now.

        The stored value is the owner's ceiling; a runner process started
        with a lower ``--concurrency`` lowers it for as long as it is
        connected. It can never raise it: capacity on someone else's machine
        is not the runner's decision.

        A process that has never reported concurrency predates multi-slot
        runners. Those CLIs ignore a second lease while busy and treat any
        halt as "kill whatever is running", so they must not hold more than
        one execution.
        """
        ceiling = max(1, int(self.concurrency or DEFAULT_RUNNER_CONCURRENCY))
        reported = self.reported_concurrency
        if reported is None:
            return 1
        return max(1, min(ceiling, int(reported)))

    @property
    def running_count(self) -> int:
        """How many executions this runner holds."""
        return len(self.assignments or [])

    @property
    def free_slots(self) -> int:
        """Slots a dispatcher may still fill. Zero means busy."""
        return max(0, self.capacity - self.running_count)

    @property
    def running_execution_ids(self) -> List[uuid.UUID]:
        """Every execution this runner holds, oldest assignment first."""
        rows = list(self.assignments or [])
        return [row.execution_id for row in rows]

    @property
    def current_assignment(self) -> Any:
        """The oldest live assignment, or None."""
        rows = list(self.assignments or [])
        dated = [row for row in rows if row.assigned_at is not None]
        if dated:
            return min(dated, key=lambda row: row.assigned_at)
        return rows[0] if rows else None

    @property
    def current_execution_id(self) -> Optional[uuid.UUID]:
        """Compatibility shim: the oldest assignment's execution.

        ``flow_runner.current_execution_id`` used to be a column, and one
        answer is still what a single slot runner, the console link and the
        CLI status output want. Anything that needs every job reads
        ``assignments``.
        """
        assignment = self.current_assignment
        return assignment.execution_id if assignment is not None else None

    @property
    def pending_job(self) -> Optional[Dict[str, Any]]:
        """Compatibility shim: the oldest assignment's leased payload."""
        assignment = self.current_assignment
        return assignment.pending_job if assignment is not None else None

    def assignment_for(self, execution_id: Any) -> Any:
        """The assignment for one execution on this runner, or None."""
        if execution_id is None:
            return None
        wanted = str(execution_id)
        for row in self.assignments or []:
            if str(row.execution_id) == wanted:
                return row
        return None

    def __repr__(self) -> str:
        return f"<FlowRunner {self.id} {self.name} {self.status}>"


#: Settings whose change moves ``FlowRunner.revision``: what decides whether
#: and how much work the runner is offered.
REVISIONED_RUNNER_COLUMNS = frozenset(
    {
        "paused",
        "accept_untagged",
        "flow_execution_consent",
        "concurrency",
        "labels",
        "retired_at",
    }
)


@event.listens_for(Session, "before_flush")
def _bump_runner_revision(session: Session, flush_context: Any, instances: Any) -> None:
    """Increase a runner's revision in the flush that changes a scheduling setting.

    Written as ``revision + 1`` so it is relative to the stored row.

    Args:
        session: The flushing session.
        flush_context: SQLAlchemy flush context (unused).
        instances: Explicitly flushed objects (unused).
    """
    for obj in session.dirty:
        if not isinstance(obj, FlowRunner):
            continue
        state = sa_inspect(obj)
        if state.attrs.revision.history.added:
            continue
        for key in REVISIONED_RUNNER_COLUMNS:
            history = state.attrs[key].history
            if history.added and list(history.added) != list(history.deleted or []):
                obj.revision = FlowRunner.revision + 1  # type: ignore[assignment]
                break
