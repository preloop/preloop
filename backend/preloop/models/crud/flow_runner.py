"""CRUD operations for self-hosted flow runners."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import named_users
from preloop.models import models
from preloop.models.models.flow_runner import INVENTORY_ONLY_SOURCE

from .account import active_account
from .base import CRUDBase

FlowRunner = models.FlowRunner
FlowRunnerAssignment = models.FlowRunnerAssignment

ONLINE_HEARTBEAT_TTL = timedelta(seconds=45)
_UNSET: Any = object()


def runner_capacity(runner: models.FlowRunner) -> int:
    """Slots this runner may fill: the owner's ceiling, lowered by the process.

    Unreported processes are treated as single-slot; see ``FlowRunner.capacity``.
    """
    return int(getattr(runner, "capacity", models.DEFAULT_RUNNER_CONCURRENCY))


class RunnerHasLeasesError(Exception):
    """A runner still holds executions and the caller did not force."""

    def __init__(self, execution_ids: List[UUID]) -> None:
        self.execution_ids = list(execution_ids)
        super().__init__(f"Runner holds {len(self.execution_ids)} active execution(s)")


def _runner_visibility_clause(db: Session, account_id: Any) -> Any:
    """Own runners, or own plus shared ones when account hook H3 names some."""
    from preloop.plugins.account_hooks import VISIBLE_RUNNER, extra_visible_ids

    shared_ids = extra_visible_ids(db, account_id, VISIBLE_RUNNER)
    if not shared_ids:
        return FlowRunner.account_id == account_id
    return or_(FlowRunner.account_id == account_id, FlowRunner.id.in_(shared_ids))


class CRUDFlowRunner(CRUDBase[FlowRunner]):
    """CRUD helpers for FlowRunner."""

    def bind_discovery_fingerprint(
        self, db: Session, *, runner_id: UUID, fingerprint: str
    ) -> bool:
        """Bind an unreported runner once, or require its existing device identity."""
        runner = (
            db.query(models.FlowRunner)
            .filter(models.FlowRunner.id == runner_id)
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if runner is None or (
            runner.workstation_fingerprint
            and runner.workstation_fingerprint != fingerprint
        ):
            return False
        runner.workstation_fingerprint = fingerprint
        db.flush()
        return True

    def create(
        self, db: Session, *, obj_in: Dict[str, Any], commit: bool = True
    ) -> FlowRunner:
        """Serialize registration with offboarding of its human registrant."""
        from .membership_lifecycle import require_active_membership

        if obj_in.get("registered_by_user_id") is not None:
            require_active_membership(
                db,
                account_id=obj_in["account_id"],
                user_id=obj_in["registered_by_user_id"],
            )
        return super().create(db, obj_in=obj_in, commit=commit)

    def for_fingerprint(
        self, db: Session, *, account_id: Any, fingerprint: str
    ) -> List[FlowRunner]:
        """Non-ephemeral runners of an account on one workstation.

        Used by the Claude organization bootstrap exchange (#2866) to reuse
        its own runner, or to defer to one a signed-in user registered.

        Args:
            db: Database session.
            account_id: Account id.
            fingerprint: Salted workstation fingerprint.

        Returns:
            Matching rows, oldest first.
        """
        return (
            db.query(FlowRunner)
            .filter(
                FlowRunner.account_id == account_id,
                FlowRunner.workstation_fingerprint == fingerprint,
                FlowRunner.ephemeral.is_(False),
            )
            .order_by(FlowRunner.created_at)
            .all()
        )

    def lock_for_change(
        self, db: Session, *, id: UUID, account_id: str
    ) -> models.FlowRunner | None:
        """Read the latest revision under a lock held through the reviewed write."""
        return (
            db.query(models.FlowRunner)
            .filter(
                models.FlowRunner.id == id, models.FlowRunner.account_id == account_id
            )
            .populate_existing()
            .with_for_update()
            .first()
        )

    def get_fresh(self, db: Session, *, runner_id: UUID) -> Optional[models.FlowRunner]:
        """Reload committed runner state after a compare-and-swap update."""
        return (
            db.query(models.FlowRunner)
            .filter(models.FlowRunner.id == runner_id)
            .populate_existing()
            .first()
        )

    def set_publication_capabilities(
        self,
        db: Session,
        *,
        runner_id: UUID,
        capabilities: Dict[str, Any],
        expected_connection_id: Optional[str] = None,
        offline: bool = False,
        clear_lease: bool = False,
        execution_id: Optional[UUID] = None,
        commit: bool = True,
    ) -> bool:
        """CAS readiness changes so an old socket cannot clear a replacement.

        ``clear_lease`` releases one slot: the assignment named by
        ``execution_id``, or every assignment when no execution is named (an
        unregister). Freeing a slot makes the runner ``online`` again unless
        it is going ``offline``; a runner that still holds work stays busy.

        Args:
            db: Database session.
            runner_id: Runner to update.
            capabilities: Publication capability snapshot to store.
            expected_connection_id: Only act while this socket is the live one.
            offline: Mark the runner offline.
            clear_lease: Release the named assignment (or all of them).
            execution_id: Which assignment ``clear_lease`` releases.
            commit: Commit, or only flush for a caller that owns the transaction.

        Returns:
            True when the compare-and-swap matched and the update applied.
        """
        query = db.query(models.FlowRunner).filter(models.FlowRunner.id == runner_id)
        if expected_connection_id is not None:
            query = query.filter(
                models.FlowRunner.publication_capabilities["connection_id"].astext
                == expected_connection_id
            )
        if clear_lease and execution_id is not None:
            # The lease being cleared must still be this runner's, or an old
            # socket could release a slot a replacement already refilled.
            query = query.filter(
                models.FlowRunner.assignments.any(
                    models.FlowRunnerAssignment.execution_id == execution_id
                )
            )
        values: Dict[Any, Any] = {
            models.FlowRunner.publication_capabilities: capabilities
        }
        if clear_lease:
            values[models.FlowRunner.status] = "offline" if offline else "online"
        elif offline:
            values[models.FlowRunner.status] = "offline"
        updated = query.update(values, synchronize_session=False)
        if updated and clear_lease:
            assignments = db.query(models.FlowRunnerAssignment).filter(
                models.FlowRunnerAssignment.runner_id == runner_id
            )
            if execution_id is not None:
                assignments = assignments.filter(
                    models.FlowRunnerAssignment.execution_id == execution_id
                )
            assignments.delete(synchronize_session=False)
            db.expire_all()
            if not offline:
                self._sync_busy_status(db, runner_id=runner_id)
        if commit:
            db.commit()
        else:
            db.flush()
        return bool(updated)

    def _sync_busy_status(self, db: Session, *, runner_id: UUID) -> None:
        """Set ``busy``/``online`` from free slots, never from "has a job".

        The count comes from a query rather than the loaded relationship: the
        caller has usually just inserted or deleted an assignment, and a
        cached collection would answer about the previous state.
        """
        runner = db.get(models.FlowRunner, runner_id)
        if runner is None or runner.status == "offline":
            return
        used = (
            db.query(func.count(models.FlowRunnerAssignment.id))
            .filter(models.FlowRunnerAssignment.runner_id == runner_id)
            .scalar()
            or 0
        )
        runner.status = "busy" if int(used) >= runner_capacity(runner) else "online"
        db.add(runner)
        db.expire(runner, ["assignments"])

    def bind_publication_lease(
        self,
        db: Session,
        *,
        runner_id: UUID,
        execution_id: UUID,
        account_id: UUID,
        nonce: str,
    ) -> None:
        """Bind the runtime owner in the same transaction that exposes its job."""
        execution = (
            db.query(models.FlowExecution)
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                models.FlowExecution.id == execution_id,
                models.Flow.account_id == account_id,
            )
            .populate_existing()
            .with_for_update(of=models.FlowExecution)
            .first()
        )
        state = (
            (execution.result or {}).get("_private_publication") if execution else None
        )
        if (
            not isinstance(state, dict)
            or state.get("nonce") != nonce
            or state.get("phase") != "agent"
            or state.get("runner_id") not in {None, str(runner_id)}
        ):
            raise ValueError("Private publication lease binding is stale")
        execution.runner_id = runner_id
        execution.result = {
            **(execution.result or {}),
            "_private_publication": {**state, "runner_id": str(runner_id)},
        }
        db.add(execution)

    def save_publication_policy(
        self,
        db: Session,
        *,
        execution_id: UUID,
        account_id: UUID,
        state: Dict[str, Any],
    ) -> None:
        """Persist a secret-free controller snapshot once before leasing."""
        execution = (
            db.query(models.FlowExecution)
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                models.FlowExecution.id == execution_id,
                models.Flow.account_id == account_id,
            )
            .populate_existing()
            .with_for_update(of=models.FlowExecution)
            .first()
        )
        if execution is None:
            raise ValueError("Publication execution is not owned by this account")
        prior = (execution.result or {}).get("_private_publication")
        if prior:
            if prior.get("nonce") != state["nonce"]:
                raise ValueError("Publication policy is already bound")
            db.commit()
            return
        if execution.status not in {"PENDING", "STARTING", "RUNNING", "INITIALIZING"}:
            raise ValueError("Publication execution is no longer active")
        execution.result = {
            **(execution.result or {}),
            "_private_publication": deepcopy(state),
        }
        db.add(execution)
        db.commit()

    def publication_state(
        self,
        db: Session,
        *,
        runner_id: UUID,
        account_id: UUID,
        execution_id: UUID,
        nonce: str,
    ) -> Dict[str, Any]:
        """Read the live owner-bound publication state without retaining locks."""
        _, _, state = self._locked_publication(
            db,
            runner_id=runner_id,
            account_id=account_id,
            execution_id=execution_id,
            nonce=nonce,
        )
        result = deepcopy(state)
        db.commit()
        return result

    def _locked_publication(
        self,
        db: Session,
        *,
        runner_id: UUID,
        account_id: UUID,
        execution_id: UUID,
        nonce: str,
    ) -> tuple[models.FlowRunnerAssignment, models.FlowExecution, Dict[str, Any]]:
        """Lock and validate the current lease and account-owned execution."""
        runner = (
            db.query(models.FlowRunner)
            .filter(
                models.FlowRunner.id == runner_id,
                models.FlowRunner.account_id == account_id,
            )
            .populate_existing()
            .with_for_update()
            .first()
        )
        assignment = runner.assignment_for(execution_id) if runner is not None else None
        if runner is None or assignment is None or assignment.halt_requested:
            raise ValueError("Publication lease is stale or cancelled")
        execution = (
            db.query(models.FlowExecution)
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                models.FlowExecution.id == execution_id,
                models.Flow.account_id == account_id,
            )
            .populate_existing()
            .with_for_update(of=models.FlowExecution)
            .first()
        )
        if execution is None or execution.status not in {
            "PENDING",
            "STARTING",
            "RUNNING",
            "INITIALIZING",
        }:
            raise ValueError("Publication execution is no longer active")
        if execution.runner_id != runner_id:
            raise ValueError("Publication execution belongs to another runtime lease")
        state = (execution.result or {}).get("_private_publication")
        leased = (assignment.pending_job or {}).get("_publication")
        if (
            not isinstance(state, dict)
            or not isinstance(leased, dict)
            or state.get("nonce") != nonce
            or leased.get("nonce") != nonce
            or state.get("runner_id") not in {None, str(runner_id)}
            or state.get("policy", {}).get("account_id") != str(account_id)
            or state.get("policy", {}).get("execution_id") != str(execution_id)
        ):
            raise ValueError("Publication binding does not match the current lease")
        if (runner.publication_capabilities or {}).get("helper_ready") is not True:
            raise ValueError("Private publication helper is no longer ready")
        if state.get("connection_id") not in {
            None,
            (runner.publication_capabilities or {}).get("connection_id"),
        }:
            raise ValueError("Publication connection was replaced")
        if state.get("deadline", 0) <= datetime.now(timezone.utc).timestamp():
            raise ValueError("Publication deadline expired")
        return assignment, execution, state

    def transition_publication(
        self,
        db: Session,
        *,
        runner_id: UUID,
        account_id: UUID,
        execution_id: UUID,
        nonce: str,
        expected: Dict[str, Any],
        updated: Dict[str, Any],
        receipt: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Compare and consume a phase atomically before any writer is minted."""
        assignment, execution, state = self._locked_publication(
            db,
            runner_id=runner_id,
            account_id=account_id,
            execution_id=execution_id,
            nonce=nonce,
        )
        if state != expected:
            raise ValueError("Publication phase was already consumed")
        updated = {**deepcopy(updated), "runner_id": str(runner_id)}
        execution.result = {**(execution.result or {}), "_private_publication": updated}
        if receipt is not None:
            execution.result["trusted_publication"] = deepcopy(receipt)
        assignment.pending_job = {
            **(assignment.pending_job or {}),
            "_publication": updated,
        }
        db.add(execution)
        db.add(assignment)
        db.commit()
        return deepcopy(updated)

    def abandon_publication(
        self,
        db: Session,
        *,
        runner_id: UUID,
        execution_id: UUID,
        nonce: str,
    ) -> None:
        """Invalidate an interrupted controller phase without deleting recovery."""
        assignment = (
            db.query(models.FlowRunnerAssignment)
            .filter(
                models.FlowRunnerAssignment.runner_id == runner_id,
                models.FlowRunnerAssignment.execution_id == execution_id,
            )
            .populate_existing()
            .with_for_update()
            .first()
        )
        if assignment is None:
            db.commit()
            return
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        state = (
            (execution.result or {}).get("_private_publication") if execution else None
        )
        if (
            isinstance(state, dict)
            and state.get("nonce") == nonce
            and state.get("phase") != "complete"
        ):
            state = {**state, "phase": "failed"}
            execution.result = {
                **(execution.result or {}),
                "_private_publication": state,
            }
            assignment.pending_job = {
                **(assignment.pending_job or {}),
                "_publication": state,
            }
            db.add(execution)
            db.add(assignment)
        db.commit()

    def get(
        self,
        db: Session,
        id: Any,
        *,
        account_id: str | None = None,
        for_connection: bool = False,
    ) -> FlowRunner | None:
        """Recheck the runner and account on admission and each socket frame."""
        if not for_connection:
            return super().get(db, id, account_id=account_id)
        query = db.query(FlowRunner).filter(
            FlowRunner.id == id, active_account(FlowRunner.account_id)
        )
        if account_id is not None:
            query = query.filter(FlowRunner.account_id == account_id)
        return query.populate_existing().first()

    def get_by_token_hash(
        self, db: Session, *, token_hash: str
    ) -> Optional[FlowRunner]:
        return (
            db.query(FlowRunner)
            .filter(
                FlowRunner.token_hash == token_hash,
                active_account(FlowRunner.account_id),
            )
            .first()
        )

    def list_for_account(
        self,
        db: Session,
        *,
        account_id: UUID,
        skip: int = 0,
        limit: Optional[int] = 100,
    ) -> List[FlowRunner]:
        """Runners of the account, plus runners shared with it (hook H3).

        ``limit=None`` returns every row, in the same stable order.
        """
        return (
            db.query(FlowRunner)
            .filter(_runner_visibility_clause(db, account_id))
            .order_by(FlowRunner.last_heartbeat.desc().nullslast(), FlowRunner.id)
            .offset(skip)
            .limit(limit)
            .all()
        )

    def count_for_account(self, db: Session, *, account_id: UUID) -> int:
        """How many rows ``list_for_account`` pages over.

        Args:
            db: Database session.
            account_id: Account whose own and shared runners are counted.

        Returns:
            The number of runners visible to the account before authorizer
            filtering.
        """
        return int(
            db.query(func.count(FlowRunner.id))
            .filter(_runner_visibility_clause(db, account_id))
            .scalar()
            or 0
        )

    def find_matching(
        self,
        db: Session,
        *,
        account_id: UUID,
        pool: str,
        online_only: bool = True,
    ) -> List[FlowRunner]:
        """Runners whose id, name, or labels match the pool string.

        Ordered by free slots, most first, so a dispatcher that walks the
        list fills the emptiest machine before doubling up on a busy one.
        """
        pool = (pool or "").strip()
        query = db.query(FlowRunner).filter(
            _runner_visibility_clause(db, account_id),
            active_account(FlowRunner.account_id),
            active_account(account_id),
            # Inventory-only runners (#2866) are never offered work.
            FlowRunner.enrollment_source != INVENTORY_ONLY_SOURCE,
            # Retired runners take no new leases (work_39).
            FlowRunner.retired_at.is_(None),
        )
        if online_only:
            cutoff = datetime.now(timezone.utc) - ONLINE_HEARTBEAT_TTL
            query = query.filter(
                FlowRunner.status.in_(("online", "busy")),
                FlowRunner.last_heartbeat.isnot(None),
                FlowRunner.last_heartbeat >= cutoff,
                # Presence (#1506): a runner that said going_to_sleep is
                # asleep even before its socket drops; no new work.
                FlowRunner.sleep_signaled_at.is_(None),
                FlowRunner.paused.is_(False),
            )
        rows = query.all()
        pool_l = pool.lower()
        if pool_l == "server":
            return []
        if pool and pool_l != "auto":
            rows = [row for row in rows if runner_matches_pool(row, pool)]
        # Most free slots first, so work spreads over the machines instead of
        # stacking on whichever runner happens to be listed first. A runner
        # with no free slot is busy; it stays in the list so the caller can
        # still see it, but it sorts last and fails ``claim_free_slot``.
        rows.sort(key=lambda row: (-row.free_slots, str(row.id)))
        return rows

    def retire(
        self, db: Session, *, runner: FlowRunner, user_id: Any, commit: bool = True
    ) -> FlowRunner:
        """Retire a runner: no new leases, assigned work may finish.

        Assignments are left alone, so running executions finish and report
        back. Once the runner holds none, its reconnects are refused.

        Args:
            db: Database session.
            runner: Runner to retire.
            user_id: Who retired it.
            commit: Commit and refresh; False only flushes.

        Returns:
            The runner.
        """
        if runner.retired_at is None:
            runner.retired_at = datetime.now(timezone.utc)
            runner.retired_by = user_id
        db.add(runner)
        if commit:
            db.commit()
            db.refresh(runner)
        else:
            db.flush()
        return runner

    def set_paused(
        self, db: Session, *, runner: FlowRunner, paused: bool, commit: bool = True
    ) -> FlowRunner:
        """Pause or resume new leases on one runner (bumps its revision)."""
        runner.paused = paused
        db.add(runner)
        if commit:
            db.commit()
            db.refresh(runner)
        else:
            db.flush()
        return runner

    def bump_revision(
        self, db: Session, *, runner_id: Any, commit: bool = False
    ) -> None:
        """Move a runner's revision for a change outside its own columns.

        A standing flow grant changes what the runner accepts under "Ask me"
        without touching a revisioned column, so a consent preview taken
        before the grant changed must be read again.

        Args:
            db: Database session.
            runner_id: Runner whose revision moves.
            commit: Commit when True, otherwise only flush.
        """
        db.query(FlowRunner).filter(FlowRunner.id == runner_id).update(
            {FlowRunner.revision: FlowRunner.revision + 1},
            synchronize_session=False,
        )
        if commit:
            db.commit()
        else:
            db.flush()

    def refuses_connection(self, runner: FlowRunner) -> bool:
        """Whether a retired runner has no assigned work left to finish."""
        retired = getattr(runner, "retired_at", None)
        return isinstance(retired, datetime) and not list(
            getattr(runner, "assignments", None) or []
        )

    def owner_names(self, db: Session, *, user_ids: List[Any]) -> Dict[str, Any]:
        """Owner users of runners, by id, in one query."""
        unique = [value for value in dict.fromkeys(user_ids) if value]
        if not unique:
            return {}
        accounts = select(models.User.account_id).where(models.User.id.in_(unique))
        rows = db.scalars(named_users(accounts).where(models.User.id.in_(unique)))
        return {str(row.id): row for row in rows}

    def get_by_ids(self, db: Session, *, ids: List[UUID]) -> List[FlowRunner]:
        """Load many runners in one query.

        Empty ``ids`` returns an empty list. Duplicate ids are queried once.

        Args:
            db: Database session.
            ids: Runner primary keys to load.

        Returns:
            Matching rows (order not guaranteed).
        """
        unique = list(dict.fromkeys(ids))
        if not unique:
            return []
        return db.query(FlowRunner).filter(FlowRunner.id.in_(unique)).all()

    def claim_free_slot(self, db: Session, *, runner_id: UUID) -> Optional[FlowRunner]:
        """Lock one runner that still has a free slot.

        The runner row is the lock for its own slots: counting assignments
        under ``FOR UPDATE`` on the parent is what stops two dispatchers from
        handing out the same last slot. ``SKIP LOCKED`` lets the caller move
        on to the next match instead of queueing behind another worker.

        Args:
            db: Database session.
            runner_id: Runner to lock.

        Returns:
            The locked runner when it is online with at least one free slot,
            otherwise None.
        """
        runner = (
            db.query(FlowRunner)
            .filter(
                FlowRunner.id == runner_id,
                FlowRunner.status.in_(("online", "busy")),
                # Presence (#1506): asleep runners take no new work, even
                # when a caller holds a runner id from before the signal.
                FlowRunner.sleep_signaled_at.is_(None),
                FlowRunner.paused.is_(False),
                # Retired runners keep assigned work but get no new slot.
                FlowRunner.retired_at.is_(None),
            )
            .populate_existing()
            .with_for_update(skip_locked=True)
            .first()
        )
        if runner is None:
            return None
        used = (
            db.query(func.count(FlowRunnerAssignment.id))
            .filter(FlowRunnerAssignment.runner_id == runner_id)
            .scalar()
            or 0
        )
        if int(used) >= runner_capacity(runner):
            return None
        return runner

    def create_assignment(
        self,
        db: Session,
        *,
        runner_id: UUID,
        execution_id: UUID,
        pending_job: Optional[Dict[str, Any]] = None,
        commit: bool = True,
    ) -> models.FlowRunnerAssignment:
        """Fill one slot with one execution.

        Args:
            db: Database session.
            runner_id: Runner taking the work.
            execution_id: Execution being leased.
            pending_job: Payload the runner receives on delivery.
            commit: Commit, or only flush for a caller that owns the transaction.

        Returns:
            The stored assignment.
        """
        assignment = models.FlowRunnerAssignment(
            runner_id=runner_id,
            execution_id=execution_id,
            pending_job=pending_job,
            assigned_at=datetime.now(timezone.utc),
        )
        db.add(assignment)
        db.flush()
        self._sync_busy_status(db, runner_id=runner_id)
        if commit:
            db.commit()
            db.refresh(assignment)
        return assignment

    def get_assignment(
        self, db: Session, *, runner_id: UUID, execution_id: UUID
    ) -> Optional[models.FlowRunnerAssignment]:
        """One runner's assignment for one execution, or None."""
        return (
            db.query(FlowRunnerAssignment)
            .filter(
                FlowRunnerAssignment.runner_id == runner_id,
                FlowRunnerAssignment.execution_id == execution_id,
            )
            .first()
        )

    def get_assignment_by_execution(
        self, db: Session, *, execution_id: UUID
    ) -> Optional[models.FlowRunnerAssignment]:
        """Whichever runner holds this execution, if any.

        CRUD surface for API completeness; stop paths that already hold a
        locked execution row may still read ``runner.assignment_for``.
        """
        return (
            db.query(FlowRunnerAssignment)
            .filter(FlowRunnerAssignment.execution_id == execution_id)
            .first()
        )

    def list_assignments(
        self, db: Session, *, runner_id: UUID
    ) -> List[models.FlowRunnerAssignment]:
        """Every execution this runner currently holds, oldest first.

        CRUD surface for API completeness; the websocket reads assignments
        off the loaded runner relationship.
        """
        return (
            db.query(FlowRunnerAssignment)
            .filter(FlowRunnerAssignment.runner_id == runner_id)
            .order_by(FlowRunnerAssignment.assigned_at)
            .all()
        )

    def release_assignment(
        self,
        db: Session,
        *,
        runner_id: UUID,
        execution_id: Optional[UUID] = None,
        commit: bool = True,
    ) -> int:
        """Free one slot, or every slot when no execution is named.

        CRUD surface for API completeness; the live websocket releases
        slots through ``set_publication_capabilities(clear_lease=True)``.

        Args:
            db: Database session.
            runner_id: Runner holding the work.
            execution_id: Execution to release; None releases all of them.
            commit: Commit, or only flush for a caller that owns the transaction.

        Returns:
            How many assignments were removed.
        """
        query = db.query(FlowRunnerAssignment).filter(
            FlowRunnerAssignment.runner_id == runner_id
        )
        if execution_id is not None:
            query = query.filter(FlowRunnerAssignment.execution_id == execution_id)
        removed = query.delete(synchronize_session=False)
        db.expire_all()
        if removed:
            self._sync_busy_status(db, runner_id=runner_id)
        if commit:
            db.commit()
        else:
            db.flush()
        return int(removed)

    def request_halt(
        self,
        db: Session,
        *,
        runner_id: UUID,
        execution_id: UUID,
        commit: bool = True,
    ) -> bool:
        """Ask the runner to stop one of its jobs.

        Halt is per assignment, not per runner: stopping one execution must
        not interrupt the other jobs sharing the machine.

        Args:
            db: Database session.
            runner_id: Runner holding the work.
            execution_id: Execution to halt.
            commit: Commit, or only flush for a caller that owns the transaction.

        Returns:
            True when an assignment was marked.
        """
        updated = (
            db.query(FlowRunnerAssignment)
            .filter(
                FlowRunnerAssignment.runner_id == runner_id,
                FlowRunnerAssignment.execution_id == execution_id,
            )
            .update(
                {FlowRunnerAssignment.halt_requested: True},
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        else:
            db.flush()
        return bool(updated)

    def set_reported_status(
        self,
        db: Session,
        *,
        runner_id: UUID,
        execution_id: UUID,
        status: Optional[str],
        commit: bool = True,
    ) -> bool:
        """Store what the runner says one of its jobs is doing.

        CRUD surface for API completeness; the websocket writes
        ``reported_status`` on the loaded assignment in the same transaction.
        """
        updated = (
            db.query(FlowRunnerAssignment)
            .filter(
                FlowRunnerAssignment.runner_id == runner_id,
                FlowRunnerAssignment.execution_id == execution_id,
            )
            .update(
                {FlowRunnerAssignment.reported_status: status},
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        else:
            db.flush()
        return bool(updated)

    def set_concurrency(
        self,
        db: Session,
        *,
        runner: FlowRunner,
        concurrency: int,
    ) -> FlowRunner:
        """Set the owner's slot ceiling, clamped to the supported range.

        Args:
            db: Database session.
            runner: Runner to edit.
            concurrency: Requested ceiling.

        Returns:
            The refreshed runner.
        """
        runner.concurrency = max(
            1, min(models.MAX_RUNNER_CONCURRENCY, int(concurrency))
        )
        db.add(runner)
        db.commit()
        db.refresh(runner)
        if runner.status != "offline":
            self._sync_busy_status(db, runner_id=runner.id)
            db.commit()
            db.refresh(runner)
        return runner

    def set_reported_concurrency(
        self,
        db: Session,
        *,
        runner: FlowRunner,
        reported: Optional[int],
        commit: bool = True,
    ) -> FlowRunner:
        """Record what a connected runner process says it can run at once."""
        if reported is None:
            runner.reported_concurrency = None
        else:
            runner.reported_concurrency = max(
                1, min(models.MAX_RUNNER_CONCURRENCY, int(reported))
            )
        db.add(runner)
        if commit:
            db.commit()
            db.refresh(runner)
        else:
            db.flush()
        return runner

    def set_harness_inventory(
        self,
        db: Session,
        *,
        runner: FlowRunner,
        inventory: Dict[str, Any],
        commit: bool = True,
    ) -> Optional[str]:
        """Store a normalized harness inventory; return the previous hash.

        The timestamp moves on every store so the console can show how fresh
        the inventory is, even when the hash did not change.
        """
        previous = runner.harness_inventory or {}
        runner.harness_inventory = inventory
        runner.harness_inventory_updated_at = datetime.now(timezone.utc)
        db.add(runner)
        if commit:
            db.commit()
            db.refresh(runner)
        else:
            db.flush()
        previous_hash = previous.get("hash") if isinstance(previous, dict) else None
        return previous_hash if isinstance(previous_hash, str) else None

    def counts_for_instance(self, db: Session, *, instance_id: UUID) -> Dict[str, Any]:
        cutoff = datetime.now(timezone.utc) - ONLINE_HEARTBEAT_TTL
        total = (
            db.query(func.count(FlowRunner.id))
            .filter(FlowRunner.instance_id == instance_id)
            .scalar()
            or 0
        )
        online = (
            db.query(func.count(FlowRunner.id))
            .filter(
                FlowRunner.instance_id == instance_id,
                FlowRunner.status.in_(("online", "busy")),
                FlowRunner.last_heartbeat.isnot(None),
                FlowRunner.last_heartbeat >= cutoff,
            )
            .scalar()
            or 0
        )
        last = (
            db.query(func.max(FlowRunner.last_heartbeat))
            .filter(FlowRunner.instance_id == instance_id)
            .scalar()
        )
        return {
            "runner_count": int(total),
            "online_runner_count": int(online),
            "last_runner_heartbeat": last.isoformat() if last else None,
        }

    def counts_for_instances(
        self, db: Session, *, instance_ids: List[UUID]
    ) -> Dict[UUID, Dict[str, Any]]:
        """``counts_for_instance`` for a page of instances in one grouped query.

        The admin instances list asks for up to 500 rows; three queries per
        row made that page cost 1500 round trips. Instances without runners
        get zeros, exactly as the per-instance function returns.
        """
        cutoff = datetime.now(timezone.utc) - ONLINE_HEARTBEAT_TTL
        result: Dict[UUID, Dict[str, Any]] = {
            instance_id: {
                "runner_count": 0,
                "online_runner_count": 0,
                "last_runner_heartbeat": None,
            }
            for instance_id in instance_ids
        }
        if not instance_ids:
            return result
        online_filter = and_(
            FlowRunner.status.in_(("online", "busy")),
            FlowRunner.last_heartbeat.isnot(None),
            FlowRunner.last_heartbeat >= cutoff,
        )
        rows = (
            db.query(
                FlowRunner.instance_id,
                func.count(FlowRunner.id),
                func.count(FlowRunner.id).filter(online_filter),
                func.max(FlowRunner.last_heartbeat),
            )
            .filter(FlowRunner.instance_id.in_(instance_ids))
            .group_by(FlowRunner.instance_id)
            .all()
        )
        for instance_id, total, online, last in rows:
            result[instance_id] = {
                "runner_count": int(total),
                "online_runner_count": int(online),
                "last_runner_heartbeat": last.isoformat() if last else None,
            }
        return result

    def counts_for_account(self, db: Session, *, account_id: UUID) -> Dict[str, Any]:
        cutoff = datetime.now(timezone.utc) - ONLINE_HEARTBEAT_TTL
        total = (
            db.query(func.count(FlowRunner.id))
            .filter(FlowRunner.account_id == account_id)
            .scalar()
            or 0
        )
        online = (
            db.query(func.count(FlowRunner.id))
            .filter(
                FlowRunner.account_id == account_id,
                FlowRunner.status.in_(("online", "busy")),
                FlowRunner.last_heartbeat.isnot(None),
                FlowRunner.last_heartbeat >= cutoff,
            )
            .scalar()
            or 0
        )
        last = (
            db.query(func.max(FlowRunner.last_heartbeat))
            .filter(FlowRunner.account_id == account_id)
            .scalar()
        )
        return {
            "runner_count": int(total),
            "online_runner_count": int(online),
            "last_runner_heartbeat": last.isoformat() if last else None,
        }

    def mark_ephemeral(self, db: Session, *, runner_id: UUID) -> bool:
        """Flag a runner row as one-shot. Idempotent.

        Registration already carries the flag; the runner re-asserts it on
        every heartbeat so a row that predates the flag, or a replica that
        never saw the register call, still converges on the value the
        process itself reports.

        Args:
            db: Database session.
            runner_id: Runner primary key.

        Returns:
            True when this call changed the row.
        """
        updated = (
            db.query(FlowRunner)
            .filter(FlowRunner.id == runner_id, FlowRunner.ephemeral.is_(False))
            .update({FlowRunner.ephemeral: True}, synchronize_session=False)
        )
        db.commit()
        return bool(updated)

    def delete_ephemeral(self, db: Session, *, runner_id: UUID) -> bool:
        """Delete a single one-shot runner row by id.

        Used when an ephemeral runner says goodbye on purpose. Only that row
        goes: a sweep by account would take out the idle runners of sibling
        CI jobs in the same account (a matrix build) that have not started
        their own job yet. A row holding an execution is left alone so
        completion handling still finds it.

        Args:
            db: Database session.
            runner_id: Runner primary key.

        Returns:
            True when the row was deleted.
        """
        deleted = (
            db.query(FlowRunner)
            .filter(
                FlowRunner.id == runner_id,
                FlowRunner.ephemeral.is_(True),
                ~exists().where(FlowRunnerAssignment.runner_id == runner_id),
            )
            .delete(synchronize_session=False)
        )
        db.commit()
        return bool(deleted)

    def delete_runner(
        self,
        db: Session,
        *,
        runner_id: UUID,
        account_id: UUID,
        force: bool = False,
        reason: str = "The runner holding this execution was deleted",
        commit: bool = True,
    ) -> Optional[List[UUID]]:
        """Delete one runner row of an account, and with it its token.

        The WebSocket authenticates against this row, so removing it is what
        rejects the token from then on. A runner that holds leases is only
        deleted with ``force``: each held execution is then stopped and
        settled (``stop_for_runner_removal``) and its runtime API keys are
        revoked, since the process holding them has lost its channel to
        report back.

        Lock order matches ``lease_job``: the account first, then the runner
        row. Holding the runner row lock while counting its assignments is
        what stops a concurrent lease from sneaking a job onto a runner that
        is being deleted without ``force``.

        Args:
            db: Database session.
            runner_id: Runner to delete.
            account_id: Owning account; another account's runner is not found.
            force: Stop held executions instead of refusing.
            reason: Stop reason written on each held execution.

        Returns:
            The executions that were stopped (empty for an idle runner), or
            None when no such runner exists in the account.

        Raises:
            RunnerHasLeasesError: The runner holds executions and ``force``
                is False. Nothing was changed.
        """
        from preloop.models.crud import crud_api_key, crud_flow_execution

        from .account_halt import crud_account_halt

        try:
            crud_account_halt.lock_account(db, account_id=account_id)
            runner = (
                db.query(FlowRunner)
                .filter(FlowRunner.id == runner_id, FlowRunner.account_id == account_id)
                .populate_existing()
                .with_for_update()
                .first()
            )
            if runner is None:
                if commit:
                    db.rollback()
                return None
            held = [
                row.execution_id
                for row in db.query(FlowRunnerAssignment)
                .filter(FlowRunnerAssignment.runner_id == runner_id)
                .order_by(FlowRunnerAssignment.assigned_at)
                .all()
            ]
            if held and not force:
                if commit:
                    db.rollback()
                raise RunnerHasLeasesError(held)
            now = datetime.now(timezone.utc)
            for execution_id in held:
                crud_flow_execution.stop_for_runner_removal(
                    db, execution_id=execution_id, reason=reason, now=now
                )
                crud_api_key.deactivate_runtime_keys_for_flow_execution(
                    db, account_id=account_id, execution_id=execution_id, commit=False
                )
            db.query(FlowRunner).filter(FlowRunner.id == runner_id).delete(
                synchronize_session=False
            )
            if commit:
                db.commit()
                db.expire_all()
            else:
                db.flush()
            return held
        except RunnerHasLeasesError:
            raise
        except Exception:
            if commit:
                db.rollback()
            raise

    def rotate_token(
        self, db: Session, *, runner_id: UUID, account_id: UUID, token_hash: str
    ) -> Optional[FlowRunner]:
        """Replace one runner's token hash; the previous token stops working.

        Args:
            db: Database session.
            runner_id: Runner whose credential rotates.
            account_id: Owning account; another account's runner is not found.
            token_hash: Hash of the newly minted token.

        Returns:
            The updated runner, or None when no such runner exists in the account.
        """
        db.query(models.Account).filter(
            models.Account.id == account_id
        ).with_for_update().first()
        updated = (
            db.query(FlowRunner)
            .filter(FlowRunner.id == runner_id, FlowRunner.account_id == account_id)
            .update({FlowRunner.token_hash: token_hash}, synchronize_session=False)
        )
        db.commit()
        if not updated:
            return None
        return self.get_fresh(db, runner_id=runner_id)

    def sweep_stale_ephemeral(
        self,
        db: Session,
        *,
        account_id: Optional[UUID] = None,
        grace: timedelta = ONLINE_HEARTBEAT_TTL,
    ) -> int:
        """Delete one-shot runners whose heartbeat lapsed past ``grace``.

        An ordinary runner that stops answering is a machine that may come
        back, so it is kept and marked offline. An ephemeral runner is one
        CI process: once its heartbeat lapses that process is gone, and
        keeping the row only puts a phantom on the Runners page and an
        unreachable candidate in front of the scheduler. Rows holding an
        execution are left alone so completion handling still finds them.

        Args:
            db: Database session.
            account_id: Restrict the sweep to one account, or None for all.
            grace: How long after the last heartbeat a row may survive.

        Returns:
            Number of deleted rows.
        """
        cutoff = datetime.now(timezone.utc) - grace
        idle = ~exists().where(FlowRunnerAssignment.runner_id == FlowRunner.id)
        query = db.query(FlowRunner).filter(
            FlowRunner.ephemeral.is_(True),
            idle,
            or_(
                FlowRunner.last_heartbeat.is_(None),
                FlowRunner.last_heartbeat < cutoff,
            ),
        )
        if account_id is not None:
            query = query.filter(FlowRunner.account_id == account_id)
        # A row with no heartbeat at all was created moments ago by a runner
        # that has not connected yet; give it the same grace from creation.
        doomed = [
            row.id
            for row in query.all()
            if row.last_heartbeat is not None or _created_before(row, cutoff)
        ]
        if not doomed:
            return 0
        # Re-apply the predicate in the DELETE: a row whose heartbeat landed,
        # or that leased an execution, between the SELECT and here is no
        # longer stale and must survive.
        deleted = (
            db.query(FlowRunner)
            .filter(
                FlowRunner.id.in_(doomed),
                FlowRunner.ephemeral.is_(True),
                idle,
                or_(
                    FlowRunner.last_heartbeat.is_(None),
                    FlowRunner.last_heartbeat < cutoff,
                ),
            )
            .delete(synchronize_session=False)
        )
        db.commit()
        return int(deleted)

    def set_presence_signals(
        self,
        db: Session,
        runner: FlowRunner,
        *,
        sleeping: Optional[bool] = None,
        os_idle_seconds: Any = _UNSET,
    ) -> FlowRunner:
        """Store the presence signals a runner sent (#1506) and commit.

        ``sleeping=True`` records ``going_to_sleep``; ``False`` clears it
        (any later heartbeat or reconnect means the machine woke up).
        """
        changed = False
        if sleeping is True:
            runner.sleep_signaled_at = datetime.now(timezone.utc)
            changed = True
        elif sleeping is False and getattr(runner, "sleep_signaled_at", None):
            runner.sleep_signaled_at = None
            changed = True
        if os_idle_seconds is not _UNSET and (
            getattr(runner, "os_idle_seconds", None) != os_idle_seconds
        ):
            runner.os_idle_seconds = os_idle_seconds
            changed = True
        if not changed:
            # The common heartbeat: nothing new, no extra write.
            return runner
        db.add(runner)
        db.commit()
        db.refresh(runner)
        return runner

    def record_presence(
        self, db: Session, runner: FlowRunner, *, state: str, since: datetime
    ) -> bool:
        """Persist a derived presence state; True when it changed."""
        if getattr(runner, "presence_state", None) == state:
            return False
        runner.presence_state = state
        runner.presence_since = since
        db.add(runner)
        db.commit()
        db.refresh(runner)
        return True

    def touch_heartbeat(
        self,
        db: Session,
        runner: FlowRunner,
        *,
        status: Optional[str] = None,
    ) -> FlowRunner:
        runner.last_heartbeat = datetime.now(timezone.utc)
        if status:
            runner.status = status
        elif runner.status == "offline":
            runner.status = "online"
        db.add(runner)
        db.commit()
        db.refresh(runner)
        return runner


def _created_before(row: FlowRunner, cutoff: datetime) -> bool:
    """True when a row that never sent a heartbeat is already past ``cutoff``."""
    created = getattr(row, "created_at", None)
    if created is None:
        return True
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return created < cutoff


def runner_labels(row: FlowRunner) -> List[str]:
    """Custom labels plus current, usable capability tags."""
    capability_labels = {
        "docker",
        "copilot_cli",
        "devin_cli",
        "cursor_cli",
        "claude_code",
        "codex_cli",
        "opencode",
        "gemini_cli",
        "claude_desktop",
        "vscode_copilot",
    }
    labels = {
        str(label)
        for label in (row.labels or [])
        if str(label).lower() not in capability_labels
    }
    if (getattr(row, "capabilities", None) or {}).get("docker_available") is True:
        labels.add("docker")
    inventory = getattr(row, "harness_inventory", None) or {}
    for entry in inventory.get("entries", []):
        if (
            entry.get("enabled") is not False
            and entry.get("login_state") == "signed_in"
            and entry.get("support_level") in ("flows_only", "flows_and_sessions")
        ):
            labels.add(entry["harness"])
    return sorted(labels)


def runner_matches_pool(row: FlowRunner, pool: str) -> bool:
    """True when the runner id, name, or a label equals the pool string."""
    pool_l = (pool or "").strip().lower()
    if not pool_l or pool_l == "auto":
        return True
    if pool_l == "server":
        return False
    labels = [str(label).lower() for label in runner_labels(row)]
    return (
        str(row.id).lower() == pool_l
        or (row.name or "").lower() == pool_l
        or pool_l in labels
    )


crud_flow_runner = CRUDFlowRunner(FlowRunner)
