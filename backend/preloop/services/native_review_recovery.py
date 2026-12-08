"""Start one audited same-candidate recovery of a failed native App review."""

from typing import Any
from uuid import UUID

from anyio import from_thread
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.flow_execution import CRUDFlowExecution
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


class NativeReviewRecoveryExhaustedError(Exception):
    """The one permitted recovery has already ended unsuccessfully."""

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


def _reserve_recovery(
    db: Session,
    *,
    flow: models.Flow,
    original_id: UUID,
    binding: EventReviewBinding,
    operator_id: UUID,
    event: dict[str, Any],
) -> tuple[models.FlowExecution, bool]:
    """Serialize reservation and check the same flow revision before inserting."""
    executions = crud.crud_flow_execution
    revision = crud.crud_flow.lock_revision(
        db, flow_id=flow.id, account_id=binding.account_id
    )
    executions.lock_webhook_admission(db, flow.id)
    key = native_review_recovery_key(original_id)
    existing = executions.find_native_review_recovery(
        db, flow_id=flow.id, recovery_key=key
    )
    if existing is not None:
        return existing, False
    original = executions.get(
        db, id=original_id, account_id=str(binding.account_id), refresh=True
    )
    if (
        original is None
        or revision is None
        or original.flow_revision != revision
        or native_review_recovery_source(original) != binding
    ):
        raise EventReviewDeniedError("recovery_source_changed")
    authorize_event_review(db, original)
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
        update={"source": "operator_recovery", "recovery_requested_by": operator_id}
    )
    event = prepare_execution_routing(db, flow, event)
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
    row.webhook_delivery_key = key
    db.commit()
    db.refresh(row)
    return row, True


async def recover_native_review(
    db: Session, *, original: models.FlowExecution, operator: models.User
) -> tuple[models.FlowExecution, bool]:
    """Verify the original admission and persist an idempotent recovery reservation."""
    binding = native_review_recovery_source(original)
    if binding is None:
        raise EventReviewDeniedError("original_not_recoverable")
    original_id = original.id
    operator_id = operator.id
    flow = crud.crud_flow.get(db, id=binding.flow_id, account_id=binding.account_id)
    if flow is None or original.flow_revision != flow.config_revision:
        raise EventReviewDeniedError("flow_revision_changed")
    if flow.runner_pool != "server":
        raise EventReviewDeniedError("hosted_review_required")
    authorize_event_review(db, original)
    try:
        validate_read_only_flow(flow)
        validate_platform_review_flow(flow)
    except ValueError:
        raise EventReviewDeniedError("configuration_invalid") from None
    ctx = AuthorizationContext(account_id=operator.account_id, db=db, user=operator)
    trigger = FlowTriggerService(db)
    await trigger._authorize_flow_run(flow, ctx)
    if trigger._flows_halted(flow.account_id):
        raise FlowHaltActiveError("Flow executions are halted")
    existing = crud.crud_flow_execution.find_native_review_recovery(
        db, flow_id=flow.id, recovery_key=native_review_recovery_key(original_id)
    )
    if existing is not None:
        _check_existing_recovery(existing)
        return existing, False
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

    row, created = _reserve_recovery(
        db,
        flow=flow,
        original_id=original_id,
        binding=binding,
        operator_id=operator_id,
        event=event,
    )
    if not created:
        _check_existing_recovery(row)
    return row, created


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


def _check_existing_recovery(row: models.FlowExecution) -> None:
    """Report an exhausted reservation instead of returning a failed run as success."""
    terminal = CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES | {"ERROR"}
    if row.status in terminal and row.status != "SUCCEEDED":
        raise NativeReviewRecoveryExhaustedError(row.id)
