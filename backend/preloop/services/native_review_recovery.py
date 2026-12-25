"""Start an audited same-candidate recovery of a failed native App review."""

import logging
from typing import Any
from uuid import UUID

from anyio import from_thread
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.flow_execution import CRUDFlowExecution
from preloop.models.models.flow_execution import SUMMARY_SNAPSHOT
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins.account_hooks import AuthorizationContext
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services.event_review import (
    EventReviewDeniedError,
    authorize_event_review,
    native_review_recovery_key,
    native_review_recovery_matches,
    native_review_recovery_source,
    read_pull_request_for_event,
)
from preloop.services.flow_precheck import evaluate_precheck, with_precheck_document
from preloop.services.flow_trigger_service import FlowTriggerService
from preloop.services.kill_switch import FlowHaltActiveError
from preloop.services.model_routing import prepare_execution_routing
from preloop.services.platform_review import (
    PlatformReviewError,
    validate_platform_review_flow,
)
from preloop.services.read_only_review import validate_read_only_flow
from preloop.sync.event_normalizer import attach_trigger_subject, extract_filter_fields
from preloop.sync.services.event_bus import get_nats_client

logger = logging.getLogger(__name__)

#: Failure categories that are the runner's fault, never the flow's or the
#: reviewer's: rerunning the same candidate can succeed without any change by
#: the customer. Everything else is left to an operator.
AUTOMATIC_RECOVERY_CATEGORIES = frozenset({"runner_unavailable", "runner_error"})


class NativeReviewRecoveryExhaustedError(Exception):
    """The latest recovery produced a result and still did not succeed."""

    def __init__(self, execution_id: UUID) -> None:
        self.execution_id = execution_id
        super().__init__(str(execution_id))


def _recovery_event(
    original: models.FlowExecution, binding: EventReviewBinding, pull: dict[str, Any]
) -> dict[str, Any]:
    """Build fresh prompt context without replaying the old delivery."""
    original_payload = (original.trigger_event_details or {}).get("payload") or {}
    payload: dict[str, Any] = {
        "repository": {
            "id": binding.repository_identifier,
            "full_name": binding.repository_slug,
        },
        "pull_request": pull,
        "action": binding.action,
    }
    sender = original_payload.get("sender")
    if isinstance(sender, str):
        payload["sender"] = {"login": sender}
    elif isinstance(sender, dict):
        payload["sender"] = sender
    return {
        "type": binding.event_type,
        "source": "github",
        "tracker_id": str(binding.tracker_id),
        "project_id": str(binding.project_id),
        "account_id": str(binding.account_id),
        "payload": {
            **payload,
            **extract_filter_fields("github", "pull_request", payload),
        },
    }


def _console_operator(operator: models.User | None) -> bool:
    """One-off exceptions require an interactive sign-in."""
    if operator is None:
        return False
    flags = vars(operator)
    return (
        bool(flags.get("_auth_session_digest"))
        and flags.get("_auth_api_key") is None
        and not any(
            flags.get(key)
            for key in (
                "_auth_cli_session",
                "_auth_bound_channel_action",
                "_auth_oauth_client_id",
                "_auth_managed_agent_id",
            )
        )
    )


def recovery_options(
    db: Session, execution: models.FlowExecution, operator: models.User
) -> tuple[bool, int | None]:
    """Return whether recovery can be offered and any revision to confirm."""
    flow = execution.flow
    binding = native_review_recovery_source(execution, operator_requested=True)
    if flow is None or flow.runner_pool != "server" or binding is None:
        return False, None
    if str(binding.project_id) in (flow.trigger_project_ids or []):
        return True, None
    if not _console_operator(operator):
        return False, None
    try:
        authorize_event_review(
            db,
            execution,
            paused_project_revision=flow.config_revision,
            operator_id=operator.id,
        )
    except PlatformReviewError:
        return False, None
    return True, flow.config_revision


def _reserve_recovery(
    db: Session,
    *,
    flow: models.Flow,
    validated_revision: int,
    original_id: UUID,
    binding: EventReviewBinding,
    operator_id: UUID | None,
    event: dict[str, Any],
    paused_project_revision: int | None,
    attempt_limit: int | None = None,
) -> tuple[models.FlowExecution, bool]:
    """Serialize reservation and insert under the flow revision that was checked.

    ``operator_id`` is None for a recovery Preloop starts itself, which is
    also bounded by ``attempt_limit`` recoveries of the original in total.

    The original run may predate the current flow revision. The revision that
    must not move is the one this request validated the filter, pre-check and
    read-only settings against.
    """
    executions = crud.crud_flow_execution
    revision = crud.crud_flow.lock_revision(
        db, flow_id=flow.id, account_id=binding.account_id
    )
    executions.lock_webhook_admission(db, flow.id)
    attempts = executions.list_native_review_recoveries(
        db, flow_id=flow.id, recovery_key=native_review_recovery_key(original_id)
    )
    if attempts and _stands(attempts[-1]):
        return attempts[-1], False
    if attempt_limit is not None and len(attempts) >= attempt_limit:
        raise EventReviewDeniedError("automatic_recovery_exhausted")
    if revision is None or revision != validated_revision:
        raise EventReviewDeniedError("flow_revision_changed")
    original = executions.get(
        db, id=original_id, account_id=str(binding.account_id), refresh=True
    )
    if (
        original is None
        or native_review_recovery_source(
            original, operator_requested=operator_id is not None
        )
        != binding
    ):
        raise EventReviewDeniedError("recovery_source_changed")
    authorize_event_review(
        db,
        original,
        paused_project_revision=paused_project_revision,
        operator_id=operator_id,
    )
    if executions.has_competing_bound_review(
        db,
        flow_id=flow.id,
        project_id=binding.project_id,
        pr_number=binding.pr_number,
        head_sha=binding.head_sha,
        base_sha=binding.base_sha,
    ):
        raise EventReviewDeniedError("competing_review_exists")

    recovered = binding.model_copy(
        update={
            "source": "operator_recovery",
            "recovery_requested_by": operator_id,
            "recovery_automatic": operator_id is None,
            "paused_project_revision": paused_project_revision,
        }
    )
    from preloop.services.flow_review_privacy import (
        execution_zdr_route,
        summaries_disabled,
    )

    prior_route = execution_zdr_route(original.trigger_event_details)
    event = prepare_execution_routing(db, flow, event)
    if summaries_disabled(original.trigger_event_details):
        event[SUMMARY_SNAPSHOT] = True
    if prior_route and execution_zdr_route(event) != prior_route:
        raise EventReviewDeniedError("review_privacy_route_changed")
    attach_trigger_subject(event)
    row = executions.create(
        db,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id,
            status="PENDING",
            retry_of_execution_id=original.id,
            ci_review_binding=recovered.model_dump(mode="json"),
            trigger_event_details=event,
        ),
    )
    row.webhook_delivery_key = native_review_recovery_key(
        original_id, attempt=len(attempts) + 1
    )
    db.commit()
    db.refresh(row)
    return row, True


async def recover_native_review(
    db: Session,
    *,
    original: models.FlowExecution,
    operator: models.User | None,
    paused_project_revision: int | None = None,
    attempt_limit: int | None = None,
) -> tuple[models.FlowExecution, bool]:
    """Verify the original admission and persist an idempotent recovery reservation.

    Args:
        db: Database session.
        original: The failed App review to run again.
        operator: The account user who asked, or None when Preloop recovers
            a runner failure itself.
        paused_project_revision: Current flow revision explicitly confirmed by its account owner.
        attempt_limit: For an automatic recovery, the most recoveries the
            original may have in total.

    Returns:
        The recovery execution and whether this call reserved it.

    Raises:
        EventReviewDeniedError: The review may not be recovered now.
        NativeReviewRecoveryExhaustedError: The latest recovery finished with
            a result and did not succeed.
    """
    binding = native_review_recovery_source(
        original, operator_requested=operator is not None
    )
    if binding is None:
        raise EventReviewDeniedError("original_not_recoverable")
    original_id = original.id
    operator_id = operator.id if operator is not None else None
    flow = crud.crud_flow.get(db, id=binding.flow_id, account_id=binding.account_id)
    if flow is None:
        raise EventReviewDeniedError("original_not_recoverable")
    validated_revision = flow.config_revision
    if flow.runner_pool != "server":
        raise EventReviewDeniedError("hosted_review_required")
    if paused_project_revision is not None and not _console_operator(operator):
        raise EventReviewDeniedError("owner_confirmation_required")
    authorize_event_review(
        db,
        original,
        paused_project_revision=paused_project_revision,
        operator_id=operator_id,
    )
    try:
        validate_read_only_flow(flow)
        validate_platform_review_flow(flow)
    except ValueError:
        raise EventReviewDeniedError("configuration_invalid") from None
    trigger = FlowTriggerService(db)
    # Without an operator the run is authorized as the event that started the
    # original was: by the account's own flow policy.
    await trigger._authorize_flow_run(
        flow,
        AuthorizationContext(account_id=operator.account_id, db=db, user=operator)
        if operator is not None
        else None,
    )
    if trigger._flows_halted(flow.account_id):
        raise FlowHaltActiveError("Flow executions are halted")
    attempts = crud.crud_flow_execution.list_native_review_recoveries(
        db, flow_id=flow.id, recovery_key=native_review_recovery_key(original_id)
    )
    if attempts and _stands(attempts[-1]):
        return attempts[-1], False
    tracker = crud.crud_tracker.get_by_id_and_account(
        db, id=str(binding.tracker_id), account_id=str(binding.account_id)
    )
    if tracker is None:
        raise PlatformReviewError("tracker_unsupported")
    crud.crud_ci_execution.release_read(db)
    pull = await read_pull_request_for_event(
        tracker, binding.repository_identifier, binding.pr_number
    )
    if not native_review_recovery_matches(binding, pull):
        raise EventReviewDeniedError("provider_disagrees")

    event = _recovery_event(original, binding, pull)
    if not trigger._matches_trigger_config(flow, event):
        raise EventReviewDeniedError("flow_filter_mismatch")
    precheck = await evaluate_precheck(db, flow, event, trigger_kind="event")
    if precheck is not None:
        if precheck.action != "run":
            raise EventReviewDeniedError("precheck_refused")
        event = with_precheck_document(event, precheck.document)

    return _reserve_recovery(
        db,
        flow=flow,
        validated_revision=validated_revision,
        original_id=original_id,
        binding=binding,
        operator_id=operator_id,
        event=event,
        paused_project_revision=paused_project_revision,
        attempt_limit=attempt_limit,
    )


async def recover_runner_failure(
    db: Session, *, account_id: Any, execution_id: Any
) -> models.FlowExecution | None:
    """Rerun a hosted App review that the runner failed, without an operator.

    Called when an execution finishes. Acts only on a failed, resultless
    review whose failure category is the runner's, and only while the review
    has had fewer recoveries than ``native_review_automatic_recoveries``.
    The rerun is an ordinary recovery: a new execution with a fresh timeout
    budget, admitted by the same checks, publishing on the same candidate.

    Args:
        db: Database session.
        account_id: Account that owns the execution.
        execution_id: Execution that just reached a terminal status.

    Returns:
        The recovery that was started, or None when none applies.
    """
    from preloop.config import settings
    from preloop.services.event_review import is_native_review_recovery_key

    limit = int(settings.native_review_automatic_recoveries)
    if limit <= 0:
        return None
    executions = crud.crud_flow_execution
    finished = executions.get(db, id=execution_id, account_id=str(account_id))
    if (
        finished is None
        or finished.failure_category not in AUTOMATIC_RECOVERY_CATEGORIES
    ):
        return None
    original = finished
    if finished.retry_of_execution_id is not None:
        # A recovery that the runner failed too: recover its original again.
        if not is_native_review_recovery_key(
            finished.webhook_delivery_key, finished.retry_of_execution_id
        ):
            return None
        original = executions.get(
            db, id=finished.retry_of_execution_id, account_id=str(account_id)
        )
        if original is None:
            return None
    reserved = executions.list_native_review_recoveries(
        db,
        flow_id=original.flow_id,
        recovery_key=native_review_recovery_key(original.id),
    )
    if len(reserved) >= limit:
        return None
    # An unreachable provider is not caught here: the caller logs it and the
    # publication sweep asks again while the failure is recent.
    try:
        row, created = await recover_native_review(
            db, original=original, operator=None, attempt_limit=limit
        )
    except (
        EventReviewDeniedError,
        PlatformReviewError,
        NativeReviewRecoveryExhaustedError,
        PermissionError,
        FlowHaltActiveError,
    ) as error:
        logger.info(
            "No automatic recovery of review %s: %s",
            original.id,
            getattr(error, "reason", None) or type(error).__name__,
        )
        return None
    if not created:
        return None
    logger.warning(
        "Recovering review %s automatically after %s as execution %s",
        original.id,
        finished.failure_category,
        row.id,
    )
    await FlowTriggerService(db)._start_flow_execution(
        flow=row.flow,
        event_data=row.trigger_event_details,
        nats_client=await get_nats_client(),
        precreated_execution=row,
    )
    return row


def dispatch_native_review_recovery(
    db: Session, *, execution: models.FlowExecution, operator: models.User
) -> None:
    """Hand off committed work on the API loop from the request's worker thread."""
    flow = execution.flow
    event = execution.trigger_event_details
    context = AuthorizationContext(account_id=operator.account_id, db=db, user=operator)

    async def dispatch() -> None:
        await FlowTriggerService(db)._start_flow_execution(
            flow=flow,
            event_data=event,
            nats_client=await get_nats_client(),
            precreated_execution=execution,
            authorization_context=context,
        )

    from_thread.run(dispatch)


def _stands(row: models.FlowExecution) -> bool:
    """Decide whether the latest recovery attempt answers a repeated request.

    Args:
        row: The most recent recovery reserved for the original execution.

    Returns:
        True when the attempt is active or succeeded and is returned as is.
        False when it ended without a result, like the original did, so the
        operator may start another attempt.

    Raises:
        NativeReviewRecoveryExhaustedError: The attempt finished with a result
            and did not succeed. Running the same candidate again would repeat
            that outcome, so it is reported instead.
    """
    terminal = CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES | {"ERROR"}
    if row.status not in terminal or row.status == "SUCCEEDED":
        return True
    from preloop.services.review_completion_evidence import result_availability

    if result_availability(row) == "absent":
        return False
    raise NativeReviewRecoveryExhaustedError(row.id)
