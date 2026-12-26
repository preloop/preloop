"""Run a pre-created flow execution on a sync worker (or local fallback)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional, Set

from preloop.agents.docker_lifecycle import retire_successful_agent
from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.models import crud, models
from preloop.models.crud import agent_slots, crud_flow, crud_flow_execution
from preloop.models.db.session import get_db_session
from preloop.models.schemas.flow_execution import FlowExecutionUpdate
from preloop.services.flow_execution_dispatcher import (
    claim_stale_after_seconds,
    dispatch_execute,
    dispatch_resume,
    get_orchestrator_worker_id,
)
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_handoff import MonitorHandoff
from preloop.services.flow_pr_binding import merge_result_preserving_pr_binding
from preloop.services.kill_switch import flows_halted
from preloop.sync.services.event_bus import get_nats_client

logger = logging.getLogger(__name__)

AckCallback = Callable[[], Awaitable[None]]
#: Return the message to the stream for redelivery after ``delay`` seconds.
NakCallback = Callable[[float], Awaitable[None]]

# Executions this process currently holds a claim for (deploy drain).
_active_claimed_execution_ids: Set[str] = set()


def get_active_claimed_execution_ids() -> Set[str]:
    """Return a copy of execution ids claimed by this worker process."""
    return set(_active_claimed_execution_ids)


async def _close_executor(agent_executor: Any) -> None:
    """Release an executor's clients; best effort, never raises."""
    for name in ("aclose", "cleanup"):
        method = getattr(agent_executor, name, None)
        if not callable(method):
            continue
        try:
            await method()
        except Exception as close_error:  # noqa: BLE001 - best-effort close
            logger.warning(
                "Error during agent %s after settling a stop: %s",
                name,
                type(close_error).__name__,
            )


def _is_hosted_container_reference(session_reference: str) -> bool:
    """Whether a reference names a hosted Kubernetes Job or Docker container.

    Job and container names never contain a colon. Private runner
    (``runner:``) and Agent Control (``control:``, ``control-consent:``)
    references do, and only their own executor can tell whether the run
    behind them is gone: a container lookup would report any of them as
    absent, which is not termination evidence.
    """
    return bool(session_reference) and ":" not in session_reference


def _executor_for_stop(
    db: Any,
    flow: Optional[Any],
    execution: Any,
    session_reference: str,
) -> Any:
    """Build an executor that can inspect and stop an existing runtime.

    Admission checks that guard a launch (read-only review routing, host
    profiles) raise ``ValueError`` for a configuration that changed after
    the run started. Inspecting and stopping a runtime launches nothing, so
    a hosted reference falls back to the plain hosted executor.
    """
    from preloop.agents import create_agent_executor, create_executor_for_execution

    if flow is None:
        # The flow is gone; only a hosted Job or container can still be
        # inspected, and that needs no flow configuration.
        if not _is_hosted_container_reference(session_reference):
            raise ValueError("no flow to build a non-hosted executor from")
        return create_agent_executor("codex", {})
    agent_config = getattr(flow, "agent_config", None) or {}
    try:
        return create_executor_for_execution(
            flow.agent_type,
            agent_config,
            flow=flow,
            execution=execution,
            db=db,
        )
    except ValueError as exc:
        if not _is_hosted_container_reference(session_reference):
            raise
        logger.warning(
            "Executor for stopped execution %s refused (%s); inspecting its "
            "hosted runtime with the plain container executor",
            getattr(execution, "id", None),
            type(exc).__name__,
        )
    try:
        return create_agent_executor(flow.agent_type, agent_config)
    except ValueError:
        # A host agent type has no hosted executor of its own. Inspection and
        # stop of a hosted Job or container do not depend on the harness, and
        # every hosted executor detects Docker or Kubernetes the same way.
        return create_agent_executor("codex", {})


async def settle_terminal_stop(
    db: Any,
    *,
    flow: Optional[Any],
    execution: Any,
    session_reference: str,
) -> bool:
    """Finish the stop of a run that already has its terminal outcome.

    A terminal run is recovered only because its stop was never confirmed.
    All that is left is the runtime: confirm the stop when it is gone, or
    stop it and confirm once it reports gone. The stored outcome (status,
    end time, error, result) is never rewritten and nothing is notified;
    that happened once, when the run ended.

    Returns:
        True when the stop is now confirmed.
    """
    execution_id = execution.id
    try:
        agent_executor = _executor_for_stop(db, flow, execution, session_reference)
    except Exception as exc:  # noqa: BLE001 - the reaper's bound settles it
        logger.warning(
            "Cannot inspect the runtime of stopped execution %s: %s",
            execution_id,
            type(exc).__name__,
        )
        return False
    stopped = False
    try:
        stopped = await agent_executor.is_stopped(session_reference) is True
        if not stopped:
            await agent_executor.stop(session_reference)
            stopped = await agent_executor.is_stopped(session_reference) is True
    except Exception as exc:  # noqa: BLE001 - the reaper's bound settles it
        logger.warning(
            "Could not confirm the stop of execution %s: %s",
            execution_id,
            type(exc).__name__,
        )
    finally:
        await _close_executor(agent_executor)
    if stopped:
        crud_flow_execution.confirm_stop(db, execution_id=execution_id)
        # The orchestrator that would have retired these is gone, which is
        # why recovery is running. Both helpers are no-ops once done, so a
        # session already ended writes no second audit entry.
        from preloop.services.execution_recovery import (
            _retire_runtime_credentials,
        )

        try:
            _retire_runtime_credentials(db, execution)
        except Exception as exc:  # noqa: BLE001 - the stop is already confirmed
            db.rollback()
            logger.warning(
                "Could not retire runtime credentials of execution %s: %s",
                execution_id,
                type(exc).__name__,
            )
        logger.info(
            "Confirmed the stop of %s execution %s: its runtime is gone",
            execution.status,
            execution_id,
        )
    return stopped


def _is_terminal(execution: Any) -> bool:
    """Whether the run already has its outcome and only a stop may be left."""
    status = getattr(execution, "status", None)
    return status in crud_flow_execution.TERMINAL_EXECUTION_STATUSES


async def run_existing_execution(
    orchestrator: FlowExecutionOrchestrator,
) -> None:
    """Run orchestration for a pre-created ``execution_log`` (full lifecycle).

    Skips creating a new FlowExecution row; ``orchestrator.execution_log`` must
    already be set. Closes nothing — caller owns the DB session.
    """
    if orchestrator.execution_log is None:
        raise ValueError("execution_log must be set before run_existing_execution")
    if isinstance(orchestrator.execution_log, models.FlowExecution):
        from preloop.services.ci_execution import ensure_ci_dispatch_admission

        try:
            await ensure_ci_dispatch_admission(
                orchestrator.db,
                execution=orchestrator.execution_log,
            )
        except Exception as error:
            error_type = type(error).__name__

            def reject_and_log() -> None:
                # Admission may expire the ORM row. Refresh and read identifiers
                # in this off-loop callback, never on the async worker's loop.
                crud.crud_ci_execution.reject_dispatch(
                    orchestrator.db,
                    execution=orchestrator.execution_log,
                )
                logger.warning(
                    "Restricted CI execution admission blocked",
                    extra={
                        "execution_id": str(orchestrator.execution_log.id),
                        "ci_principal_id": str(
                            orchestrator.execution_log.ci_principal_id
                        ),
                        "ci_error_type": error_type,
                    },
                )

            await run_db_off_loop(reject_and_log)
            return
        from preloop.services.event_review import (
            EventReviewDeniedError,
            EventReviewUnavailableError,
            ensure_event_review_admission,
        )

        try:
            await ensure_event_review_admission(
                orchestrator.db, execution=orchestrator.execution_log
            )
        except EventReviewUnavailableError:
            logger.warning(
                "Event review admission unavailable; leaving the execution "
                "pending delivery_id=%s execution_id=%s reason=%s",
                (orchestrator.execution_log.trigger_event_details or {}).get(
                    "delivery_id"
                )
                if isinstance(orchestrator.execution_log.trigger_event_details, dict)
                else None,
                orchestrator.execution_log.id,
                "provider_unavailable",
            )
            return
        except EventReviewDeniedError as error:

            def reject_event() -> None:
                crud.crud_ci_execution.reject_event_dispatch(
                    orchestrator.db, execution=orchestrator.execution_log
                )
                logger.warning(
                    "Event review admission denied delivery_id=%s "
                    "execution_id=%s reason=%s",
                    (orchestrator.execution_log.trigger_event_details or {}).get(
                        "delivery_id"
                    )
                    if isinstance(
                        orchestrator.execution_log.trigger_event_details, dict
                    )
                    else None,
                    orchestrator.execution_log.id,
                    error.reason,
                )

            await run_db_off_loop(reject_event)
            return
    await orchestrator.run()


def _preserve_resumed_stop(
    reported: str, stored_status: str | None, execution: models.FlowExecution | None
) -> str:
    """Keep a guarded stop when the writer or its refreshed row confirms it."""
    if stored_status is None:
        stored_status = getattr(execution, "status", None)
    return "STOPPED" if stored_status == "STOPPED" else reported


async def resume_existing_execution(
    orchestrator: FlowExecutionOrchestrator,
    session_reference: str,
) -> None:
    """Resume monitoring without leaking credentials on terminal cancellation."""
    try:
        await _resume_existing_execution(orchestrator, session_reference)
    except (asyncio.CancelledError, Exception):
        if (
            getattr(orchestrator, "_is_recovered", False) is True
            and orchestrator._execution_reached_terminal_state()
        ):
            try:
                orchestrator._sync_runtime_session(ended_at=datetime.now(timezone.utc))
            except Exception as exc:
                logger.warning(
                    "Could not close recovered runtime session (%s)", type(exc).__name__
                )
            try:
                orchestrator._revoke_execution_runtime_tokens()
            except Exception as exc:
                logger.warning(
                    "Could not revoke recovered runtime tokens (%s)", type(exc).__name__
                )
        raise


async def _resume_existing_execution(
    orchestrator: FlowExecutionOrchestrator, session_reference: str
) -> None:
    """Resume monitoring for a recovered execution that already has an agent."""
    from datetime import datetime, timezone

    from preloop.agents import create_executor_for_execution

    if orchestrator.execution_log is None:
        raise ValueError("execution_log must be set before resume_existing_execution")

    if _is_terminal(orchestrator.execution_log):
        # The outcome is stored and was notified when the run ended. Writing
        # it again would overwrite end_time and error and notify again.
        if orchestrator.flow is None:
            orchestrator.flow = crud_flow.get(
                orchestrator.db, id=orchestrator.execution_log.flow_id
            )
        if orchestrator.flow is not None:
            await settle_terminal_stop(
                orchestrator.db,
                flow=orchestrator.flow,
                execution=orchestrator.execution_log,
                session_reference=session_reference,
            )
        return

    orchestrator._runtime_attempt_id = getattr(
        orchestrator.execution_log, "runtime_attempt_id", None
    )
    orchestrator._is_recovered = True
    from preloop.services.trusted_publisher import PublicationError

    saved_result = getattr(orchestrator.execution_log, "result", None)

    async def block_recovery(message: str) -> None:
        """Settle an unrecoverable run once so the reaper stops retrying."""
        if orchestrator.flow is None:
            orchestrator.flow = crud_flow.get(
                orchestrator.db, id=orchestrator.execution_log.flow_id
            )
        stored_status = await orchestrator._update_execution_log(
            status="FAILED",
            error_message=message,
            failure_category="verification_blocked",
            end_time=datetime.now(timezone.utc),
        )
        outcome = _preserve_resumed_stop(
            "FAILED", stored_status, orchestrator.execution_log
        )
        await orchestrator.settle_commit_status(
            outcome, error_message=message, result=saved_result
        )
        await orchestrator._notify_terminal(
            status=outcome,
            result=saved_result,
        )
        orchestrator._sync_runtime_session(ended_at=datetime.now(timezone.utc))
        orchestrator._revoke_execution_runtime_tokens()

    saved = getattr(orchestrator.execution_log, "monitor_config", None)
    if saved is not None:
        from preloop.services.execution_monitor_config import restore_monitor_config

        if not isinstance(saved, dict) or saved.get("version") != 1:
            await block_recovery("Unsupported execution monitor configuration")
            return
        try:
            restore_monitor_config(orchestrator, saved)
        except PublicationError as exc:
            await block_recovery(str(exc))
            return
        except (KeyError, TypeError, ValueError):
            await block_recovery("Invalid execution monitor configuration")
            return
    else:
        orchestrator._get_flow_details()

    flow = orchestrator.flow
    if flow is None:
        raise ValueError("Flow not found for resumed execution")

    # This process did not run the start of the run. Take the per-run
    # decisions the result handling depends on from what the execution
    # stored, not from defaults on a fresh orchestrator.
    orchestrator._restore_native_result()
    orchestrator._read_only_review_execution = orchestrator._read_only_review_mode()

    from preloop.services.isolated_publication import isolated_publication_enabled

    orchestrator._isolated_publication_policy = None
    protected_private = isinstance(saved_result, dict) and isinstance(
        saved_result.get("_private_publication"), dict
    )
    isolated = protected_private or isolated_publication_enabled(
        getattr(flow, "git_clone_config", None)
    )
    if isolated:
        try:
            if session_reference.startswith("runner:queued:"):
                raise PublicationError(
                    "Queued isolated execution cannot safely replay its original runner lease after recovery; publication blocked, retry explicitly with an eligible runner"
                )
            if not session_reference.startswith("runner:"):
                if not isinstance(saved, dict) or not saved.get("hosted_policy"):
                    raise PublicationError(
                        "Recovered hosted isolated execution has no original trusted publication policy snapshot; publication blocked and original runtime retained for recovery"
                    )
                from preloop.services.execution_monitor_config import (
                    authorized_hosted_flow,
                )
                from preloop.services.private_publication import (
                    restore_monitoring_policy,
                )

                if (
                    not _is_hosted_container_reference(session_reference)
                    or getattr(orchestrator, "_verified_launch_reference", None)
                    != session_reference
                    or orchestrator.execution_log.external_effect_claimed_at is not None
                ):
                    raise PublicationError(
                        "Hosted publication runtime changed or publication already attempted"
                    )
                authorized_hosted_flow(
                    orchestrator.db, orchestrator.execution_log, saved
                )
                orchestrator._isolated_publication_policy = restore_monitoring_policy(
                    saved["hosted_policy"], private=False
                )
            else:
                from preloop.services.private_publication import (
                    load_private_monitoring_policy,
                )

                orchestrator._isolated_publication_policy = (
                    load_private_monitoring_policy(
                        orchestrator.db, flow, orchestrator.execution_log
                    )
                )
        except PublicationError as exc:
            await block_recovery(str(exc))
            return

    # Matrix-aware: _get_flow_details() above resolved any per-cell agent_type
    # override into orchestrator.agent_type; a resumed matrix cell must be
    # monitored with its own harness, never the flow default.
    agent_executor = create_executor_for_execution(
        orchestrator.agent_type or flow.agent_type,
        flow.agent_config or {},
        flow=flow,
        execution=orchestrator.execution_log,
        db=orchestrator.db,
    )
    # The monitor owns executor teardown. A second cleanup here can destroy
    # a live runtime's dependencies on a second consecutive transfer.
    agent_result = await orchestrator._monitor_agent_execution(
        session_reference, agent_executor
    )
    if orchestrator._isolated_publication_policy is not None:
        await orchestrator._replay_persisted_runner_logs()
        await orchestrator._finish_isolated_publication(agent_result)
    final_status = agent_result.get("status", "FAILED")
    agent_result = orchestrator._explain_schema_rejection(agent_result)
    # The same derivation as the first worker's terminal write, so a
    # category the monitor named (result_schema_invalid, a selection
    # failure) is not replaced by the log analysis's guess.
    resume_category = orchestrator._terminal_failure_category(
        final_status, agent_result
    )
    merged_result = merge_result_preserving_pr_binding(
        getattr(orchestrator.execution_log, "result", None),
        agent_result.get("result"),
    )
    stored_status = await orchestrator._update_execution_log(
        status=final_status,
        model_output_summary=agent_result.get("output_summary"),
        error_message=agent_result.get("error_message"),
        # Same reasoning as the initial-run terminal update: the executor's
        # verdict over the full logs beats re-deriving from the summary.
        failure_category=resume_category,
        actions_taken_summary=agent_result.get("actions_taken"),
        mcp_usage_logs=agent_result.get("mcp_usage_logs"),
        result=merged_result,
        end_time=datetime.now(timezone.utc),
    )
    final_status = _preserve_resumed_stop(
        final_status, stored_status, orchestrator.execution_log
    )
    # The worker that started the run set the pending commit status;
    # the worker that finishes it replaces it (a stop that landed first
    # keeps STOPPED, so the stored status decides).
    await orchestrator.settle_commit_status(
        str(stored_status or final_status),
        error_message=agent_result.get("error_message"),
        result=merged_result,
    )
    await orchestrator._notify_terminal(
        status=final_status,
        result=merged_result,
    )
    # The worker that finishes a run owns its teardown, even though it did
    # not mint the credential: close the runtime session and revoke every
    # runtime token of this execution. The worker that started the run left
    # both alive on purpose, because the agent was still using them.
    orchestrator._sync_runtime_session(ended_at=datetime.now(timezone.utc))
    orchestrator._revoke_execution_runtime_tokens()
    await retire_successful_agent(orchestrator.execution_log)
    logger.info(
        "Resumed execution %s completed with status %s",
        orchestrator.execution_log.id,
        final_status,
    )


async def _redispatch_after_interrupt(
    execution_id: str,
    *,
    session_reference: Optional[str],
) -> None:
    """Hand an interrupted active execution to another worker immediately."""
    try:
        dispatch = dispatch_resume if session_reference else dispatch_execute
        if not await dispatch(execution_id):
            logger.warning(
                "Dispatch unavailable for %s; stale claim recovery will retry",
                execution_id,
            )
            return
        logger.info("Re-dispatched interrupted execution %s", execution_id)
    except Exception as exc:
        logger.error(
            "Failed to re-dispatch interrupted execution %s: %s",
            execution_id,
            type(exc).__name__,
        )


async def _renew_execution_claim(
    execution_id: str, worker_id: str, stale_after: int, owner: asyncio.Task[Any]
) -> None:
    """Keep the reaper informed from admission through terminal publication."""

    def renew() -> bool:
        with next(get_db_session()) as heartbeat_db:
            return crud_flow_execution.touch_heartbeat(
                heartbeat_db, execution_id=execution_id, worker_id=worker_id
            )

    while True:
        await asyncio.sleep(min(30, max(1, stale_after) / 3))
        try:
            if not await run_db_off_loop(renew):
                owner.cancel("Execution lease was released")
                return
        except Exception as exc:
            # The session lock still excludes competing orchestrators.
            logger.warning(
                "Execution heartbeat failed for %s: %s",
                execution_id,
                type(exc).__name__,
            )


async def claim_and_run_execution(
    execution_id: str,
    *,
    resume: bool = False,
    ack: Optional[AckCallback] = None,
    nak: Optional[NakCallback] = None,
    session_factory: Callable[[], Session] | None = None,
    nats_client: Any = None,
) -> dict[str, Any]:
    """Claim a flow execution, ack JetStream, then run or resume orchestration.

    If ``resume`` is False but the row already has ``agent_session_reference``,
    upgrades to resume monitoring so deploy rediscovery cannot start a duplicate
    agent Job.

    On cancellation (deploy SIGTERM), releases the claim and immediately
    re-dispatches so a peer worker can adopt without waiting for lease expiry.

    When the claim is refused because the account is already at its
    concurrency cap, the message is nacked with a delay instead of acked: the
    work is not lost, and the worker is free to pick up another account's
    execution in the meantime.

    Args:
        execution_id: Flow execution UUID string.
        resume: When True, resume monitoring an existing agent session.
        ack: Optional callback invoked after a successful claim (ack-after-claim).
        session_factory: Session factory for a local dispatch.
        nats_client: Connected publisher supplied by local dispatch.
        nak: Optional callback that returns the message to the stream after a
            delay, used when the account cap held this execution back.

    Returns:
        Status dict for worker logging.
    """
    from preloop.services.execution_concurrency import (
        ACCOUNT_CAP_NAK_DELAY_SECONDS,
        QUESTION_NAK_DELAY_SECONDS,
        QUEUED_REASON_ACCOUNT_CAP,
    )

    worker_id = get_orchestrator_worker_id()
    stale_after = claim_stale_after_seconds()
    db = session_factory() if session_factory else next(get_db_session())
    claimed = False
    interrupted = False
    session_reference: Optional[str] = None
    execution_id_str = str(execution_id)
    lease = ExitStack()
    heartbeat: asyncio.Task[None] | None = None
    try:
        if not lease.enter_context(
            crud_flow_execution.runtime_lease(db, key=f"flow-run:{execution_id_str}")
        ):
            return {"status": "skipped", "execution_id": execution_id_str}
        execution = crud_flow_execution.claim_execution(
            db,
            execution_id=execution_id,
            worker_id=worker_id,
            stale_after_seconds=stale_after,
            allow_same_worker=False,
        )
        if execution is None:
            queued_reason = crud_flow_execution.get_queued_reason(
                db, execution_id=execution_id
            )
            # A lost-claim race also returns None. If a leftover
            # account_concurrency_cap is still on the row, nack anyway:
            # redelivery is safer than dropping still-PENDING work.
            if queued_reason == QUEUED_REASON_ACCOUNT_CAP:
                delay = (
                    QUESTION_NAK_DELAY_SECONDS
                    if agent_slots.is_question(db, execution_id)
                    else ACCOUNT_CAP_NAK_DELAY_SECONDS
                )
                logger.info(
                    "Execution %s held back by the account concurrency cap; "
                    "returning it to the stream for redelivery in %ss",
                    execution_id_str,
                    delay,
                )
                if nak is not None:
                    await nak(delay)
                return {
                    "status": "account_cap_queued",
                    "execution_id": execution_id_str,
                    "retry_seconds": delay,
                }
            logger.info(
                "Could not claim execution %s (already owned or not active); skipping",
                execution_id_str,
            )
            return {"status": "skipped", "execution_id": execution_id_str}

        claimed = True
        owner = asyncio.current_task()
        assert owner is not None
        heartbeat = asyncio.create_task(
            _renew_execution_claim(execution_id_str, worker_id, stale_after, owner)
        )
        _active_claimed_execution_ids.add(execution_id_str)
        session_reference = execution.agent_session_reference
        if ack is not None:
            await ack()

        # A halt prevents launch, not recovery of the monitor that must stop
        # an existing runtime. Fresh admission is serialized again at dispatch.
        flow_row = crud_flow.get(db, id=execution.flow_id)
        if flow_row is None:
            if _is_terminal(execution):
                # Keep the stored outcome; a hosted runtime can still be
                # inspected and stopped without its flow.
                if session_reference:
                    await settle_terminal_stop(
                        db,
                        flow=None,
                        execution=execution,
                        session_reference=session_reference,
                    )
                return {"status": "missing_flow", "execution_id": execution_id_str}
            crud_flow_execution.update(
                db,
                db_obj=execution,
                obj_in=FlowExecutionUpdate(
                    status="FAILED",
                    failure_category="runner_error",
                    error_message="Flow no longer exists; execution cannot continue",
                    end_time=datetime.now(timezone.utc),
                ),
            )
            db.commit()
            return {"status": "missing_flow", "execution_id": execution_id_str}
        found = None
        launch = getattr(execution, "runtime_launch_name", None)
        if isinstance(launch, str):
            from preloop.agents.container import ContainerAgentExecutor

            probe = ContainerAgentExecutor("recovery", {}, image="")
            try:
                found = await probe.find_launch(
                    launch,
                    execution_id=execution_id_str,
                    flow_id=str(execution.flow_id),
                )
            finally:
                await probe.aclose()
            if found and found != session_reference:
                session_reference = found
                crud_flow_execution.record_session_reference(
                    db, execution_id=execution.id, session_reference=found
                )
        previous_attempt = getattr(execution, "runtime_attempt_id", None)
        if not session_reference and isinstance(previous_attempt, uuid.UUID):
            from preloop.services.flow_runtime_token import revoke_flow_runtime_tokens

            revoke_flow_runtime_tokens(
                db,
                execution_id=execution.id,
                account_id=flow_row.account_id,
                attempt_id=previous_attempt,
            )
        if session_reference and _is_terminal(execution):
            # Only an unconfirmed stop makes a terminal run claimable. Finish
            # that stop without an orchestrator, which would write and
            # notify the terminal outcome a second time.
            confirmed = await settle_terminal_stop(
                db,
                flow=flow_row,
                execution=execution,
                session_reference=session_reference,
            )
            return {
                "status": "stop_confirmed" if confirmed else "stop_unconfirmed",
                "execution_id": execution_id_str,
                "final_status": execution.status,
            }
        if not session_reference:
            if crud_flow_execution.cancel_unstarted_stop(db, execution_id=execution_id):
                return {"status": "stopped", "execution_id": execution_id_str}
            if crud_flow_execution.get_stop_request(db, execution_id=execution_id):
                # A start may have created a runtime before failing to return a
                # reference. Never infer termination or start a replacement.
                crud_flow_execution.update(
                    db,
                    db_obj=execution,
                    obj_in=FlowExecutionUpdate(
                        status="FAILED",
                        failure_category="runner_error",
                        error_message="Stop unconfirmed: launch was requested but no runtime reference was recorded; operator inspection required",
                    ),
                )
                db.commit()
                return {"status": "stop_unconfirmed", "execution_id": execution_id_str}
            try:
                if flows_halted(db, flow_row.account_id):
                    return {"status": "halted", "execution_id": execution_id_str}
            except Exception:
                logger.error(
                    "Halt state unavailable for execution %s", execution_id_str
                )
                return {"status": "halt_lookup_error", "execution_id": execution_id_str}

        if nats_client is None:
            nats_client = await get_nats_client()
        flow_id = execution.flow_id
        if isinstance(flow_id, str):
            flow_id = uuid.UUID(flow_id)

        orchestrator = FlowExecutionOrchestrator(
            db,
            flow_id=flow_id,
            trigger_event_data=execution.trigger_event_details or {},
            nats_client=nats_client,
        )
        orchestrator.execution_log = execution
        orchestrator._orchestrator_worker_id = worker_id
        # The provider probe validates execution and flow labels. Docker
        # returns a container ID, which differs from its stored launch name.
        orchestrator._verified_launch_reference = found

        # Never start a second agent when a session already exists.
        effective_resume = resume or bool(session_reference)
        if effective_resume and not resume and session_reference:
            logger.warning(
                "execute_flow for %s found existing agent session %s; "
                "upgrading to resume to avoid duplicate agents",
                execution_id_str,
                session_reference,
            )

        if effective_resume:
            if not session_reference:
                logger.warning(
                    "resume_flow_execution for %s has no agent session; "
                    "falling back to full execute",
                    execution_id_str,
                )
                await run_existing_execution(orchestrator)
            else:
                await resume_existing_execution(orchestrator, session_reference)
        else:
            await run_existing_execution(orchestrator)

        # Refresh session ref after run (may have been set during execute).
        if orchestrator.execution_log is not None:
            session_reference = orchestrator.execution_log.agent_session_reference

        return {
            "status": "completed",
            "execution_id": execution_id_str,
            "final_status": getattr(orchestrator.execution_log, "status", None),
        }
    except asyncio.CancelledError as cancellation:
        interrupted = True
        if isinstance(cancellation, MonitorHandoff):
            session_reference = cancellation.reference
        logger.info(
            "Orchestration cancelled for execution %s (worker draining)",
            execution_id_str,
        )
        raise
    except Exception as exc:
        logger.error(
            "claim_and_run_execution failed for %s: %s",
            execution_id_str,
            type(exc).__name__,
        )
        raise
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
        released = False
        if claimed:
            _active_claimed_execution_ids.discard(execution_id_str)
            try:
                # A cancellation may have left uncommitted status changes.
                # Never commit them as a side effect of releasing ownership.
                if interrupted:
                    db.rollback()
                released = crud_flow_execution.release_claim(
                    db, execution_id=execution_id, worker_id=worker_id
                )
            except Exception as release_error:
                logger.warning(
                    "Failed to release claim for %s: %s",
                    execution_id_str,
                    type(release_error).__name__,
                )
        lease.close()
        if released and interrupted:
            await _redispatch_after_interrupt(
                execution_id_str,
                session_reference=session_reference,
            )
        try:
            db.close()
        except Exception:
            pass


async def evacuate_owned_claims(*, worker_id: Optional[str] = None) -> int:
    """Release and re-dispatch all active claims still owned by this worker.

    Used during SIGTERM drain after in-flight tasks are cancelled, to catch any
    claims that were not cleaned up by ``claim_and_run_execution`` finally.
    """
    owner = worker_id or get_orchestrator_worker_id()
    db = next(get_db_session())
    evacuated = 0
    try:
        owned = crud_flow_execution.list_claimed_by_worker(
            db, worker_id=owner, active_only=True
        )
        for execution in owned:
            execution_id = str(execution.id)
            session_reference = execution.agent_session_reference
            try:
                if not crud_flow_execution.release_claim(
                    db, execution_id=execution.id, worker_id=owner
                ):
                    continue
            except Exception as release_error:
                logger.warning(
                    "Evacuate: failed to release claim %s: %s",
                    execution_id,
                    type(release_error).__name__,
                )
                continue
            await _redispatch_after_interrupt(
                execution_id, session_reference=session_reference
            )
            evacuated += 1
        return evacuated
    finally:
        db.close()
