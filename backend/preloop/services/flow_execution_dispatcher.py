"""Dispatch flow executions to sync workers (or local create_task fallback)."""

from __future__ import annotations

import inspect
import logging
import os
import socket
import uuid
from typing import Any, Awaitable, Callable, Optional, cast

from preloop.config import settings
from preloop.sync.services.event_bus import event_bus_service

logger = logging.getLogger(__name__)

EXECUTE_FLOW_TASK = "execute_flow"
RESUME_FLOW_EXECUTION_TASK = "resume_flow_execution"


def flow_execution_worker_enabled() -> bool:
    """Return whether worker-based flow orchestration is enabled."""
    return bool(getattr(settings, "flow_execution_worker_enabled", False))


_WORKER_BOOT_ID = uuid.uuid4().hex


def get_orchestrator_worker_id() -> str:
    """Stable worker identity for claim leases (pod name preferred)."""
    host = os.getenv("POD_NAME") or os.getenv("HOSTNAME") or socket.gethostname()
    return f"{host[:200]}:{os.getpid()}:{_WORKER_BOOT_ID}"


def claim_stale_after_seconds() -> int:
    """Seconds after last heartbeat before a claim is considered abandoned."""
    return int(getattr(settings, "flow_execution_claim_stale_seconds", 120) or 120)


async def authorize_dispatched_run(execution_id: uuid.UUID | str) -> None:
    """Refuse ``execute_flow`` when account access policy denies ``flow:run``.

    Worker-mode callers publish through here and never reach
    ``FlowTriggerService._start_flow_execution``. The check lives on this
    shared hand-off so a denied flow is not dispatched by resume, child-wait,
    feedback, or issue lifecycle either.
    """
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.plugins.account_hooks import (
        ACTION_FLOW_RUN,
        AuthorizationContext,
        authorize,
        get_authorizer,
    )
    from preloop.services import builtin_conversation as agent

    # Recovery and resume must recheck the private binding even in OSS.
    private_rollout = agent.private_rollout()
    if not private_rollout and get_authorizer() is None:
        return

    def _check() -> None:
        from preloop.models.crud import crud_flow_execution
        from preloop.models.db.session import get_engine
        from sqlalchemy.orm import Session

        db = Session(get_engine())
        try:
            execution = crud_flow_execution.get(db, id=execution_id)
            flow = execution.flow if execution is not None else None
            if flow is None or execution is None:
                return
            if private_rollout and getattr(flow, "builtin_agent", False) is True:
                agent.authorize_dispatch(db, flow, execution)
                return
            decision = authorize(
                AuthorizationContext(
                    account_id=flow.account_id,
                    db=db,
                    attributes={"flow_id": str(flow.id), "resource_type": "flow"},
                ),
                ACTION_FLOW_RUN,
                flow,
            )
            if not decision.allowed:
                raise PermissionError(
                    decision.reason or "Flow denied by account access policy"
                )
        finally:
            db.close()

    await run_db_off_loop(_check)


async def dispatch_execute(
    execution_id: uuid.UUID | str,
    *,
    local_fallback: Optional[Callable[[], Any]] = None,
) -> bool:
    """Publish ``execute_flow`` for a pending/created execution.

    Args:
        execution_id: Flow execution to run.
        local_fallback: Optional coroutine factory used when the worker flag is
            off (or publish fails and fallback is provided). When the flag is
            on and publish fails, returns False without fallback so recovery
            can re-dispatch.

    Returns:
        True if the execution was handed off (published or local fallback ran).

    Raises:
        PermissionError: Account access policy denies ``flow:run``.
    """
    await authorize_dispatched_run(execution_id)
    return await _dispatch(
        EXECUTE_FLOW_TASK,
        execution_id,
        local_fallback=local_fallback,
    )


async def dispatch_resume(
    execution_id: uuid.UUID | str,
    *,
    local_fallback: Optional[Callable[[], Any]] = None,
) -> bool:
    """Publish a resume after checking the current ``flow:run`` policy."""
    await authorize_dispatched_run(execution_id)
    return await _dispatch(
        RESUME_FLOW_EXECUTION_TASK,
        execution_id,
        local_fallback=local_fallback,
    )


async def _run_local_fallback(local_fallback: Callable[[], Any]) -> None:
    result = local_fallback()
    if inspect.isawaitable(result):
        await cast(Awaitable[Any], result)


async def _dispatch(
    task_name: str,
    execution_id: uuid.UUID | str,
    *,
    local_fallback: Optional[Callable[[], Any]] = None,
) -> bool:
    execution_id_str = str(execution_id)

    if not flow_execution_worker_enabled():
        if local_fallback is None:
            logger.error(
                "FLOW_EXECUTION_WORKER_ENABLED is false and no local fallback "
                "was provided for %s(%s)",
                task_name,
                execution_id_str,
            )
            return False
        logger.debug(
            "Worker orchestration disabled; running local fallback for %s(%s)",
            task_name,
            execution_id_str,
        )
        await _run_local_fallback(local_fallback)
        return True

    try:
        ack = await event_bus_service.publish_task(
            task_name, execution_id=execution_id_str
        )
    except Exception as exc:  # noqa: BLE001 - publish is best-effort; recovery retries
        logger.error(
            "Failed to publish %s for execution %s: %s",
            task_name,
            execution_id_str,
            type(exc).__name__,
        )
        ack = None

    if ack is not None:
        logger.info(
            "Dispatched %s for execution %s (stream=%s seq=%s)",
            task_name,
            execution_id_str,
            getattr(ack, "stream", None),
            getattr(ack, "seq", None),
        )
        return True

    # Workers enabled but publish failed: leave PENDING for recovery re-dispatch.
    # Local fallback only runs when the feature flag is off (handled above).
    logger.error(
        "Could not dispatch %s for execution %s; leaving PENDING for recovery",
        task_name,
        execution_id_str,
    )
    return False
