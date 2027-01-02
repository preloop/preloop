import asyncio
import secrets
from hmac import compare_digest
import uuid
from datetime import datetime, timedelta, timezone
from typing import (
    Annotated,
    Any,
    Dict,
    List,
    Literal,
    NoReturn,
    Optional,
    Sequence,
    cast,
)

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.plugins.account_hooks import AuthorizationContext

from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.api.webhook_payload import parse_webhook_payload
from preloop.api.flow_preconditions import (
    CONDITIONAL_RESPONSES,
    IF_MATCH_DESCRIPTION,
    if_match_condition,
    precondition_failed,
    require_flow_revision,
    set_flow_etag,
)
from preloop.api.endpoints.console_work import flow_router as _console_flow_router
from preloop.api.heavy_routes import heavy_route
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.traffic_attribution import set_reason_code
from preloop.models.schemas.flow import CiFlowPreflightRead
from preloop.models.schemas.flow_precheck import FlowPrecheck
from preloop.models.schemas.flow_revision import (
    FlowRevisionMismatchError,
    parse_if_match,
    flow_etag,
)
from preloop.cra.evidence_pack import (
    EvidenceMemberError,
    list_evidence_members,
    read_evidence_member,
)
from preloop.models import crud, models, schemas
from preloop.models.crud import execution_cleanup
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_api_usage,
    crud_flow_feedback,
    crud_flow_runner,
    crud_runtime_session_activity,
)
from preloop.models.crud.ci_principal import CiAuthorizationContext
from preloop.models.crud.flow import CRUDFlow, FlowDeleteBlockers
from preloop.models.crud.flow_list import FlowListQuery
from preloop.services.console_groups import (
    FlowStatus,
    build_run_filter,
    flow_catalogue,
    visible_run_flow_ids,
)
from preloop.models.crud.flow_execution import CRUDFlowExecution
from preloop.models.crud.flow_execution_log import crud_flow_execution_log
from preloop.models.crud.gateway_call_body import crud_gateway_call_body
from preloop.models.db.session import get_db_session as get_db
from preloop.models.models.user import User
from preloop.models.schemas.flow import (
    FLOW_LIMIT_FIELDS,
    AppliedFieldChange,
    ApplyPresetRequest,
    ApplyPresetResponse,
    HarnessOptionsResponse,
    WebhookConfigResponse,
    apply_flow_limit_fields,
    flow_schedule_state,
    parse_schedule_config,
)
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable, get_authorizer
from preloop.schemas.execution_outcome import ExecutionDefinitionPage, ExecutionOutcome
from preloop.schemas.execution_refinalize import RefinalizeRequest
from preloop.schemas.retention import ExecutionCleanupRequest
from preloop.schemas.ci_execution import (
    CiExecutionResponse,
    CiExecutionResultResponse,
    CiReviewRequest,
    CiStopRequest,
)
from preloop.schemas.ci_principal import CiAction
from preloop.schemas.ci_result_export import CiResultExportCreate
from preloop.schemas.flow_continuation import (
    ContinuationAdoptRequest,
    ContinuationAdoptResponse,
    ContinuationPreview,
)
from preloop.schemas.flow_summary import FlowSummaryResponse
from preloop.schemas.gateway_usage import FlowGatewayUsageSummaryResponse
from preloop.schemas.host_exec_usage import HostExecSessionsResponse
from preloop.services import work_selection
from preloop.services.ci_execution import (
    CiReviewUnavailableError,
    ci_result_withheld_paths,
    execution_projection,
    public_ci_result,
    trigger_ci_review,
)
from preloop.services.execution_metrics import (
    project_execution_totals,
    project_resume_lineage,
)
from preloop.services.execution_visibility import (
    mask_execution_usage,
    without_event_usage,
    without_result_usage,
)
from preloop.services.gateway_event_history import (
    elide_replayed_history,
    reduce_requests_to_new_tool_results,
)
from preloop.services.flow_artifacts import (
    EvidenceUnavailableError,
    attach_evidence_signature,
    integrity_state,
    evidence_status,
    load_evidence,
)
from preloop.services.flow_continuation_adoption import (
    ContinuationAdoptionError,
    adopt_continuation,
    preview_continuation,
)
from preloop.services.flow_delegation import (
    CallableFlowsError,
    validate_callable_flows,
)
from preloop.services.flow_preset_tools import track_preset_tool_update
from preloop.services.host_exec import (
    HARNESS_FALLBACK_SERVER,
    NETWORK_UNAVAILABLE,
    account_has_network_runner,
    harness_fallback_mode,
    harness_pinned_runner_id,
    host_exec_effective_profile,
    host_exec_flow_error,
    host_exec_network_conflict,
    host_exec_requires_network,
    host_exec_unavailable_reason,
    PULL_REQUEST_UNAVAILABLE,
)
from preloop.services.host_exec_publication import (
    account_has_publishing_runner,
    host_publication_requested,
)
from preloop.services.host_exec_usage import summarize_host_exec_usage
from preloop.services.issue_triage_controller import TriageControllerError
from preloop.services.read_only_review import ReadOnlyHumanTriggerError
from preloop.services.kill_switch import FlowHaltActiveError
from preloop.services.flow_trigger_service import (
    FLOW_RETIRED_MESSAGE,
    is_retired,
    FlowRetiredError,
)
from preloop.services.model_gateway_usage import ModelGatewayUsageService
from preloop.services.model_routing import (
    ModelRoutingError,
    ModelCredentialsRejectedError,
)
from preloop.services.model_routing import (
    model_usable_for_agent as _model_usable_for_agent,
)
from preloop.services.built_in_models import (
    built_in_models_enabled,
    is_available_built_in_model,
)
from preloop.services.hosted_spend_guard import hosted_model_selectable
from preloop.services.model_api_protocol import codex_model_configuration_error
from preloop.services import review_checks
from preloop.services.flow_review_privacy import approve_review_route
from preloop.services.model_routing import (
    validate_stored_model_routing,
    validate_model_fallbacks,
)
from preloop.services.product_provenance import (
    ProductProvenanceError,
    extract_product_provenance_payload,
    validate_mapping_shape,
)
from preloop.services.runner_service import (
    RunnerCapabilityError,
    derive_execution_runner,
    pool_from_session_reference,
    resolve_runner_pool,
    runner_id_from_session_reference,
)
from preloop.utils.audit import log_config_change
from preloop.utils.hashing import compute_content_hash
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.utils.workspace_seed import (
    WORKSPACE_FILES_KEY,
    WorkspaceSeedError,
    WorkspaceSeedSizeError,
    parse_workspace_files,
    workspace_seed_payload,
)

router = APIRouter()
# Grouped reads, lifecycle and work selections (console work-02). Included
# before ``/flows/{flow_id}`` so ``/flows/groups`` is not read as an id.
router.include_router(_console_flow_router)


crud_flow = CRUDFlow()
crud_flow_execution = CRUDFlowExecution()


def _owned_ci_execution(
    db: Session,
    context: CiAuthorizationContext,
    execution_id: uuid.UUID,
    action: CiAction,
) -> models.FlowExecution:
    """Require a fresh grant and principal-owned immutable review snapshot."""
    try:
        execution = crud.crud_ci_execution.get(
            db,
            context=context,
            execution_id=execution_id,
            action=action,
        )
    except PermissionError:
        raise HTTPException(403, "Restricted CI authorization denied") from None
    if execution is None:
        raise HTTPException(404, "Flow execution not found")
    return execution


def _validate_flow_model_binding(
    db: Session, agent_type: Any, model_id: Any, account_id: Any
) -> None:
    """Validate model scope and Codex compatibility before persisting a flow."""
    if model_id is None:
        return
    model = crud_ai_model.get(db, id=model_id)
    if model is None or (
        model.account_id is not None and str(model.account_id) != str(account_id)
    ):
        raise HTTPException(status_code=422, detail="AI model not found")
    if str(agent_type).lower() != "codex":
        return
    error = codex_model_configuration_error(model)
    if error:
        raise HTTPException(status_code=422, detail=error)


def _reject_host_exec_flow(
    *,
    agent_type: Any,
    agent_config: Any,
    runner_pool: Any,
    git_clone_config: Any,
    custom_commands: Any = None,
    db: Optional[Session] = None,
    account_id: Any = None,
    current_user: Any = None,
    uses_mcp: bool = False,
) -> None:
    """Reject hosted Cursor / publication / invalid host-exec combinations.

    A publishing host flow additionally needs a registered runner whose
    profile advertises ``host_publication``; without one the original
    publication refusal is returned before any job can start.
    """
    error = host_exec_flow_error(
        agent_type=agent_type,
        agent_config=agent_config,
        runner_pool=runner_pool,
        git_clone_config=git_clone_config,
        uses_mcp=uses_mcp,
    )
    if error:
        raise HTTPException(status_code=400, detail=error)
    _reject_unusable_runner_pin(agent_config, db=db, current_user=current_user)
    _reject_unknown_fallback_model(agent_config, db=db, account_id=account_id)
    profile = host_exec_effective_profile(agent_type, agent_config)
    if profile:
        blocked = host_exec_unavailable_reason(
            git_clone_config=git_clone_config,
            custom_commands=custom_commands,
            agent_type=agent_type,
        )
        if blocked:
            raise HTTPException(status_code=400, detail=blocked)
        if host_publication_requested(git_clone_config) and (
            db is None
            or not account_has_publishing_runner(
                db,
                account_id=account_id,
                runner_pool=runner_pool,
                profile=profile,
                agent_type=agent_type,
            )
        ):
            raise HTTPException(status_code=400, detail=PULL_REQUEST_UNAVAILABLE)
        conflict = host_exec_network_conflict(agent_config, git_clone_config)
        if conflict:
            raise HTTPException(status_code=400, detail=conflict)
        if host_exec_requires_network(agent_config) and not (
            account_has_network_runner(
                db,
                account_id=account_id,
                runner_pool=runner_pool,
                profile=profile,
                agent_type=agent_type,
            )
        ):
            raise HTTPException(status_code=400, detail=NETWORK_UNAVAILABLE)


def _caller_may_use_runner(
    db: Session,
    current_user: Any,
    runner: Any,
    *,
    operation: str = "pin",
    harness: Optional[str] = None,
    is_admin: Optional[bool] = None,
) -> bool:
    """The runner's registrant, an account admin, or a ``flows`` share grantee.

    Sharing (EE #186) widens the default through ``runner:flow_use``; with
    no authorizer registered the rule stays registrant-or-admin.
    """
    from preloop.api.auth.router import _is_account_admin
    from preloop.plugins.account_hooks import (
        AuthorizationContext,
        get_authorizer,
        may_use_runner_for_flows,
    )

    if str(getattr(runner, "registered_by_user_id", "")) == str(current_user.id):
        return True
    if is_admin is None:
        is_admin = _is_account_admin(db, current_user)
    if get_authorizer() is None:
        return is_admin
    return may_use_runner_for_flows(
        AuthorizationContext(
            account_id=current_user.account_id,
            db=db,
            user=current_user,
            attributes={"operation": operation, "harness": harness},
        ),
        runner,
        is_account_admin=is_admin,
    ).allowed


def _pinned_harness(agent_config: Any) -> Optional[str]:
    """The harness a flow selects, when its agent config names one."""
    from preloop.services.runner_service import unwrap_agent_config

    config = unwrap_agent_config(agent_config)
    harness = config.get("harness") if isinstance(config, dict) else None
    return harness if isinstance(harness, str) else None


def _stamp_platform_review(git_clone_config: Any, previous: Any) -> None:
    """Record when posting was turned on; see ``stamp_enabled_at``."""
    from preloop.services.platform_review import stamp_enabled_at

    stamp_enabled_at(git_clone_config, previous)


def _reject_invalid_native_result(
    agent_config: Any, result_schema: Any, validate_result: Any
) -> None:
    """Refuse a saved native-result configuration that cannot execute."""
    from preloop.services.native_result import validate_native_result_config

    try:
        validate_native_result_config(agent_config, result_schema, validate_result)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _reject_invalid_platform_review(
    db: Session,
    *,
    account_id: Any,
    git_clone_config: Any,
    result_schema: Any,
    validate_result: Any,
    trigger_event_source: Any = None,
    trigger_event_types: Any = None,
    trigger_project_ids: Any = None,
    webhook_config: Any = None,
) -> None:
    """Refuse a ``platform_review`` opt-in that could not post safely.

    Checked on the configuration the flow will have after the save: the
    result must be validated against a schema with a closed, fully mapped
    ``verdict``, and every repository must belong to a GitHub App tracker.
    An event-started posting flow is also checked against the pull request
    allowlist.

    Raises:
        HTTPException: 422 with the reason.
    """
    from types import SimpleNamespace

    from preloop.services.event_review import validate_event_review_posting
    from preloop.services.platform_review import (
        validate_platform_review_flow,
        validate_platform_review_projects,
        validate_platform_review_trackers,
    )

    config = (
        git_clone_config.model_dump()
        if hasattr(git_clone_config, "model_dump")
        else git_clone_config
    )
    if not isinstance(config, dict):
        return
    try:
        validate_platform_review_flow(
            SimpleNamespace(
                git_clone_config=config,
                result_schema=result_schema,
                validate_result=validate_result,
            ),
            enforce_content_capture=True,
        )
        validate_platform_review_trackers(db, account_id=account_id, config=config)
        validate_platform_review_projects(config, trigger_project_ids)
        validate_event_review_posting(
            db,
            account_id,
            config,
            trigger_event_source,
            trigger_event_types,
            trigger_project_ids,
            webhook_config,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _reject_unrunnable_read_only_review(
    *,
    git_clone_config: Any,
    agent_type: Any,
    agent_config: Any,
    runner_pool: Any,
    allowed_mcp_servers: Any = None,
    allowed_mcp_tools: Any = None,
) -> None:
    """Refuse a read-only review whose executor could never run it.

    Admission checks the executor on every execution; saving a flow that
    would always fail there only moves the error to the first run. The
    repository shape is checked by the flow schema itself.

    Raises:
        HTTPException: 422 with the executor restriction.
    """
    from types import SimpleNamespace

    from preloop.services.read_only_review import (
        read_only_review,
        validate_read_only_executor,
    )

    config = (
        git_clone_config.model_dump()
        if hasattr(git_clone_config, "model_dump")
        else git_clone_config
    )
    if not isinstance(config, dict) or not read_only_review(config):
        return
    raw_agent_config = (
        agent_config.model_dump()
        if hasattr(agent_config, "model_dump")
        else agent_config
    )
    try:
        validate_read_only_executor(
            SimpleNamespace(
                git_clone_config=config,
                agent_type=getattr(agent_type, "value", agent_type),
                agent_config=raw_agent_config,
                runner_pool=runner_pool,
            )
        )
        if allowed_mcp_servers or allowed_mcp_tools:
            raise ValueError("Read-only review requires no MCP tools or servers")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _reject_unusable_runner_pin(
    agent_config: Any, *, db: Optional[Session], current_user: Any
) -> None:
    """``agent_config.runner_id`` must name a runner the editor may use."""
    pin = harness_pinned_runner_id(agent_config)
    if pin is None or db is None or current_user is None:
        return
    runner = crud_flow_runner.get(db, id=pin)
    if (
        runner is None
        or str(runner.account_id) != str(current_user.account_id)
        or not _caller_may_use_runner(
            db, current_user, runner, harness=_pinned_harness(agent_config)
        )
    ):
        raise HTTPException(
            status_code=400,
            detail="agent_config.runner_id must be a runner you may use",
        )


def _reject_unknown_fallback_model(
    agent_config: Any, *, db: Optional[Session], account_id: Any
) -> None:
    """``fallback_server`` needs a fallback model the hosted harness can use."""
    if db is None or harness_fallback_mode(agent_config) != HARNESS_FALLBACK_SERVER:
        return
    from preloop.services.runner_service import (
        resolve_fallback_server_model,
        unwrap_agent_config,
    )

    config = unwrap_agent_config(agent_config)
    wanted = (
        config.get("fallback_model_identifier") if isinstance(config, dict) else None
    )
    if resolve_fallback_server_model(db, account_id=account_id, wanted=wanted) is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "agent_config.fallback_model_identifier must name an AI model "
                "of this account that the hosted Codex harness can use"
            ),
        )


def _reject_unsupported_persistent_preset(agent_config: Any, preset: Any) -> None:
    """Reject a persistent execution path for a catalog preset that opts out."""
    if preset is None:
        return
    from preloop.services.persistent_workspace import persistent_preset_rejection

    reason = persistent_preset_rejection(agent_config, getattr(preset, "name", None))
    if reason:
        raise HTTPException(status_code=422, detail=reason)


@router.post("/flows", response_model=schemas.FlowResponse)
@require_permission("create_flows")
def create_flow(
    *,
    db: Session = Depends(get_db),
    flow_in: schemas.FlowCreate,
    current_user: User = Depends(get_current_active_user),
):
    """Create new flow."""
    return _create_flow(db, flow_in, current_user)


def _create_flow(
    db: Session,
    flow_in: schemas.FlowCreate,
    current_user: User,
    before_commit: Optional[Any] = None,
) -> Any:
    """Validate and store a new flow.

    Args:
        db: Database session.
        flow_in: The flow to create.
        current_user: Creator.
        before_commit: Optional callable given the flushed flow. It runs in the
            same transaction, so an exception it raises rolls the flow back.

    Returns:
        The created flow with its configuration warnings.
    """
    _prepare_flow_create(db, flow_in, current_user)
    from preloop.services.flow_result_schema import ResultSchemaError

    try:
        flow = crud_flow.create(
            db=db,
            flow_in=flow_in,
            account_id=current_user.account_id,
            created_by_user_id=getattr(current_user, "id", None),
            **({} if before_commit is None else {"commit": False}),
        )
    except ResultSchemaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if before_commit is not None:
        try:
            before_commit(flow)
        except BaseException:
            db.rollback()
            raise
        db.commit()
        db.refresh(flow)

    log_config_change(
        db,
        user=current_user,
        config_type="flow",
        action="created",
        new_value={"id": str(flow.id), "name": flow.name},
    )

    from preloop.models.crud.server_access import flow_views

    return flow_views(
        db,
        current_user,
        [_with_config_warnings(db, flow, account_id=current_user.account_id)],
    )[0]


def _reject_schedule_without_runs(schedule: Any, *, stored: Any = None) -> None:
    """Refuse a new or changed schedule that has no next run time.

    A flow that already has such a schedule stays editable, so its other
    settings can be changed and the schedule repaired later.

    Args:
        schedule: The schedule the flow will have.
        stored: The schedule the flow has now, if it runs on one.

    Raises:
        HTTPException: 422 if the schedule can never fire.
    """
    config = parse_schedule_config(schedule)
    if config.next_fire_time() is not None:
        return
    if stored:
        try:
            if parse_schedule_config(stored).model_dump() == config.model_dump():
                return
        except ValueError:
            # The stored schedule is unreadable, so this one replaces it.
            pass
    raise HTTPException(
        status_code=422,
        detail="This schedule never fires. Choose a day and time that exist.",
    )


def _prepare_flow_create(
    db: Session,
    flow_in: schemas.FlowCreate,
    current_user: User,
    *,
    preview: bool = False,
) -> None:
    """Run the same validation and normalization for preview and creation."""
    ensure_permission_in_oss(db, current_user, "create_flows")
    _reject_invalid_tracker_trigger_source(
        db, flow_in.trigger_event_source, current_user.account_id
    )
    webhook_config_omitted = "webhook_config" not in flow_in.model_fields_set
    # Check for name uniqueness within account
    # Note: We intentionally allow flows to have the same name as global presets,
    # as users should be able to customize presets and keep the original name
    existing_in_account = crud_flow.get_by_name_and_account(
        db, name=flow_in.name, account_id=current_user.account_id
    )
    if existing_in_account:
        raise HTTPException(
            status_code=400,
            detail=f"A flow with name '{flow_in.name}' already exists in your account",
        )

    # Security check: Only superusers can configure custom commands
    if flow_in.custom_commands and flow_in.custom_commands.enabled:
        if not current_user.is_superuser:
            raise HTTPException(
                status_code=403,
                detail="Only administrators can configure custom commands for security reasons",
            )

    # A schedule_config implies a schedule trigger: default the source
    # (mirrors the webhook auto-default below) and reject contradictory
    # sources so the config can never sit inert on a non-schedule flow.
    if flow_in.schedule_config and not flow_in.trigger_event_source:
        flow_in.trigger_event_source = "schedule"
    if flow_in.schedule_config and flow_in.trigger_event_source != "schedule":
        raise HTTPException(
            status_code=400,
            detail="schedule_config is only valid when trigger_event_source "
            "is 'schedule'",
        )

    # Schedule triggers require a cron schedule_config
    if flow_in.trigger_event_source == "schedule":
        if not flow_in.schedule_config:
            raise HTTPException(
                status_code=400,
                detail="schedule_config is required for schedule triggers",
            )
        _reject_schedule_without_runs(flow_in.schedule_config)
        flow_in.trigger_event_types = ["schedule"]

    # Flow chaining (#1417): a flow_execution source needs a valid block and
    # the block is refused under any other source.
    flow_in.trigger_config = _validated_chain_trigger(
        db,
        trigger_event_source=flow_in.trigger_event_source,
        trigger_config=flow_in.trigger_config,
        account_id=current_user.account_id,
        flow_id=None,
        flow=flow_in,
    )
    if flow_in.trigger_event_source == "flow_execution":
        flow_in.trigger_event_types = ["flow_execution_finished"]

    # If this is a webhook trigger, auto-generate a secure webhook secret
    if flow_in.trigger_event_source == "webhook" or (
        not flow_in.trigger_event_source and not flow_in.trigger_event_types
    ):
        # Generate a secure 32-byte URL-safe token
        webhook_secret = None if preview else secrets.token_urlsafe(32)
        # Keep the other settings the caller sent (dedupe_path,
        # supersede_on_update); only the secret is server-generated.
        flow_in.webhook_config = (
            flow_in.webhook_config or schemas.WebhookConfig()
        ).model_copy(update={"webhook_secret": webhook_secret})
        flow_in.trigger_event_source = "webhook"
        flow_in.trigger_event_types = ["webhook"]

    _validate_flow_model_binding(
        db, flow_in.agent_type, flow_in.ai_model_id, current_user.account_id
    )
    _reject_invalid_native_result(
        flow_in.agent_config, flow_in.result_schema, flow_in.validate_result
    )
    _reject_invalid_platform_review(
        db,
        account_id=current_user.account_id,
        git_clone_config=flow_in.git_clone_config,
        result_schema=flow_in.result_schema,
        validate_result=flow_in.validate_result,
        trigger_event_source=flow_in.trigger_event_source,
        trigger_event_types=flow_in.trigger_event_types,
        trigger_project_ids=flow_in.trigger_project_ids,
        webhook_config=flow_in.webhook_config,
    )
    _reject_unrunnable_read_only_review(
        git_clone_config=flow_in.git_clone_config,
        agent_type=flow_in.agent_type,
        agent_config=flow_in.agent_config,
        runner_pool=flow_in.runner_pool,
        allowed_mcp_servers=flow_in.allowed_mcp_servers,
        allowed_mcp_tools=flow_in.allowed_mcp_tools,
    )
    _stamp_platform_review(flow_in.git_clone_config, None)
    _reject_host_exec_flow(
        agent_type=flow_in.agent_type,
        agent_config=flow_in.agent_config,
        runner_pool=flow_in.runner_pool,
        git_clone_config=flow_in.git_clone_config,
        custom_commands=flow_in.custom_commands,
        db=db,
        account_id=current_user.account_id,
        current_user=current_user,
        uses_mcp=bool(flow_in.allowed_mcp_tools or flow_in.allowed_mcp_servers),
    )

    # If creating from a preset, validate and compute source hashes for template tracking
    if flow_in.source_preset_id:
        preset = crud_flow.get(db=db, id=flow_in.source_preset_id)

        # Security: Validate the source is a valid, accessible preset
        if not preset:
            raise HTTPException(
                status_code=400,
                detail=f"Source preset {flow_in.source_preset_id} not found",
            )

        if not preset.is_preset:
            raise HTTPException(
                status_code=400,
                detail=f"Source flow {flow_in.source_preset_id} is not a preset. "
                "Only preset flows can be used as a source.",
            )
        _reject_unsupported_persistent_preset(flow_in.agent_config, preset)

        # Security: Preset must be global (account_id is None) or belong to the user's account
        if (
            preset.account_id is not None
            and preset.account_id != current_user.account_id
        ):
            raise HTTPException(
                status_code=403,
                detail="Cannot create flow from a preset belonging to another account",
            )

        # Inherit only when the caller omitted the field. An explicit empty
        # config or false flag is an operator choice and must win. The webhook
        # branch above may already have generated a secret; retain that secret
        # without copying any secret stored on the preset.
        if webhook_config_omitted and preset.webhook_config:
            inherited_config = schemas.WebhookConfig.model_validate(
                {
                    key: value
                    for key, value in preset.webhook_config.items()
                    if key
                    in {
                        "supersede_on_update",
                        "dedupe_path",
                        "signature_header",
                        "signature_algorithm",
                        "signature_scheme",
                        "replay_window_seconds",
                        "delivery_id_path",
                        "inputs",
                        "pass_payload",
                    }
                }
            )
            if flow_in.webhook_config and flow_in.webhook_config.webhook_secret:
                inherited_config = inherited_config.model_copy(
                    update={"webhook_secret": flow_in.webhook_config.webhook_secret}
                )
            flow_in.webhook_config = inherited_config

        from preloop.services.flow_presets_service import initialize_preset_tracking

        initialize_preset_tracking(flow_in, preset)

    try:
        validate_stored_model_routing(db, flow_in.agent_config, current_user.account_id)
        validate_model_fallbacks(
            db,
            flow_in.agent_config,
            account_id=current_user.account_id,
            creator_id=getattr(current_user, "id", None),
            agent_type=flow_in.agent_type,
            ai_model_id=flow_in.ai_model_id,
        )
    except (ModelRoutingError, RunnerCapabilityError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        approve_review_route(db, flow_in, current_user.account_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Delegation allowlist: every entry has to name a flow in this account.
    # Nothing enforces the list at call time yet, but an entry stored now that
    # resolves to nothing would be an allowlist nobody can read.
    try:
        validate_callable_flows(
            db,
            callable_flows=flow_in.callable_flows,
            account_id=current_user.account_id,
            flow_name=flow_in.name,
        )
    except CallableFlowsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _reject_invalid_precheck(
        db,
        account_id=current_user.account_id,
        precheck=flow_in.precheck,
        trigger_project_ids=flow_in.trigger_project_ids,
        git_clone_config=flow_in.git_clone_config,
    )


class ConfirmFlowCreation(BaseModel):
    """The exact reviewed request, safe to resubmit after a network failure."""

    request_id: uuid.UUID
    plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    flow: schemas.FlowCreate


def _draft_digest(flow: schemas.FlowCreate) -> str:
    """Bind the fields sent, including omission versus explicit clearing."""
    fields = flow.model_dump(mode="json", exclude_unset=True)
    for key in FLOW_LIMIT_FIELDS:
        if key in flow.model_fields_set:
            fields[key] = getattr(flow, key)
    return review_checks.digest(fields)


def _creation_plan(db: Session, user: User, flow: schemas.FlowCreate) -> dict[str, Any]:
    """Normalize a copy. Neither the actual draft nor a stored row is edited."""
    from preloop.services import flow_creation

    draft = flow.model_copy(deep=True)
    flow_creation.prerequisites(db, user, draft)
    if "webhook_config" not in draft.model_fields_set:
        # A preset's dormant webhook options cannot turn into hidden settings.
        draft.webhook_config = None
    _prepare_flow_create(db, draft, user, preview=True)
    return flow_creation.plan(db, user, draft, _draft_digest(flow))


@router.post("/flows/creation/preview")
@require_permission("create_flows")
def preview_flow_creation(
    flow: schemas.FlowCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Check a draft without saving, launching or contacting any provider."""
    return _creation_plan(db, current_user, flow)


@router.post("/flows/creation/check-suggestion")
@heavy_route
@require_permission("create_flows")
def suggest_flow_check(
    flow: schemas.FlowCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, str | None]:
    """Suggest a test command from the file names in the repository root.

    Reads one directory listing from the code tracker. A repository that
    cannot be read gives no suggestion, not an error.
    """
    import anyio.from_thread

    from preloop.services import check_suggestion, flow_creation

    flow_creation.prerequisites(db, current_user, flow)
    repository = check_suggestion.target_repository(db, current_user, flow)
    if repository is None:
        return {"repository": None, "command": None, "detected_from": None}
    account_id = str(current_user.account_id)
    listing = check_suggestion.prepare(db, repository)
    return anyio.from_thread.run(check_suggestion.suggest, listing, account_id)


def _creation_result(
    db: Session, user: User, row: models.FlowCreation
) -> dict[str, Any]:
    """Return only the caller's current view of the flow and its first case."""
    if not row.flow_id:
        raise HTTPException(410, "The flow was deleted.")
    if not work_selection.holds_permission(db, user, "view_flows"):
        return {"saved": True}
    flow = crud_flow.get(db=db, id=row.flow_id, account_id=user.account_id)
    if not flow or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        raise HTTPException(403, "This flow is outside your access.")
    owner = own_work_user_id(db, user)
    can_see = owner is None or flow.created_by_user_id == owner
    return dict(
        saved=True,
        flow_id=str(flow.id),
        name=flow.name,
        enabled=flow.is_enabled,
        source=flow.trigger_event_source,
        can_view_runs=can_see,
        first_execution_id=crud_flow_execution.first_run_id(db, flow_id=flow.id)
        if can_see
        else None,
    )


@router.post("/flows/creation")
@require_permission("create_flows")
def confirm_flow_creation(
    body: ConfirmFlowCreation,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Create exactly once, rechecking live scope and the reviewed consequences."""
    from preloop.models.crud import flow_creation
    from preloop.services.flow_creation import require

    require(db, current_user, "create_flows")
    fingerprint = _draft_digest(body.flow)
    try:
        row, claimed = flow_creation.reserve(
            db, current_user, body.request_id, fingerprint
        )
        if not claimed:
            if row.digest != fingerprint:
                raise HTTPException(409, "This request belongs to a different draft.")
            return _creation_result(db, current_user, row)
        plan = _creation_plan(db, current_user, body.flow)
        if plan["plan_digest"] != body.plan_digest:
            raise HTTPException(
                409, "The draft or its access changed. Review it again."
            )
        if plan["blockers"]:
            raise HTTPException(422, plan["blockers"][0])

        def attach(flow: models.Flow) -> None:
            row.flow_id = flow.id

        if "webhook_config" not in body.flow.model_fields_set:
            body.flow.webhook_config = None
        _create_flow(db, body.flow, current_user, before_commit=attach)
    except BaseException:
        db.rollback()
        raise
    return _creation_result(db, current_user, row)


@router.get("/flows/creation/{request_id}")
@require_permission("view_flows")
def read_flow_creation(
    request_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Reconcile a lost response and wait for a genuine non-skipped run."""
    from preloop.models.crud import flow_creation
    from preloop.services.flow_creation import require

    require(db, current_user, "view_flows")
    row = flow_creation.receipt(db, current_user, request_id)
    if not row:
        raise HTTPException(404, "No saved flow found for this request.")
    return _creation_result(db, current_user, row)


@router.get("/flows/new/choices")
@require_permission("create_flows")
def flow_creation_choices(
    kind: Literal["preset", "project", "model"],
    search: str = Query("", max_length=256),
    offset: int = Query(0, ge=0),
    count_only: bool = False,
    tracker_id: uuid.UUID | None = None,
    organization_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Search one authorized picker, or count its matches independently."""
    from preloop.models.crud import flow_creation as choices
    from preloop.services import flow_creation

    flow_creation.require(db, current_user, "create_flows")
    search = search.strip()
    if kind == "model":
        result = flow_creation.model_page(db, current_user, search, offset, count_only)
        return {"matched": result} if isinstance(result, int) else {"items": result}
    if kind == "project":
        flow_creation.require(db, current_user, *flow_creation.TRACKER_RIGHTS)
        if tracker_id is None:
            raise HTTPException(422, "Choose a tracker.")
        projects = choices.projects(
            db,
            current_user,
            tracker_id,
            organization_id,
            search=search,
            offset=offset,
            count_only=count_only,
        )
        if isinstance(projects, int):
            return {"matched": projects}
        return {
            "items": [
                dict(
                    id=str(p.id),
                    name=p.slug or p.name,
                    organization_id=str(p.organization_id),
                )
                for p in projects
            ]
        }
    flow_creation.require(db, current_user, "view_flows")
    presets = choices.presets(db, current_user, search, offset, count_only)
    if isinstance(presets, int):
        return {"matched": presets}
    requirements = flow_creation.preset_requirements(db, current_user, presets)
    sources = choices.originals(db, current_user, presets)
    _annotate_presets([*presets, *sources.values()])
    items = []
    for p in presets:
        source_id = getattr(p, "source_preset_id", None)
        original = sources.get(source_id) if source_id is not None else None
        clone: dict[str, Any] = (
            p.git_clone_config if isinstance(p.git_clone_config, dict) else {}
        )
        items.append(
            dict(
                id=str(p.id),
                name=p.name,
                description=p.description,
                prerequisite=requirements.get(p.id),
                origin=original.name if original is not None else None,
                reads_artifacts="search_artifacts"
                in flow_creation.tool_names(p.allowed_mcp_tools),
                slug=getattr(p, "slug", None),
                account_id=str(p.account_id) if p.account_id else None,
                agent_type=p.agent_type,
                supports_persistent=getattr(p, "supports_persistent", False),
                trigger_event_source=p.trigger_event_source,
                trigger_event_types=p.trigger_event_types,
                tool_count=len(p.allowed_mcp_tools or []),
                clones=bool(clone.get("enabled")),
                publishes=bool(clone.get("create_pull_request")),
            )
        )
    return {"items": items}


def _reject_invalid_precheck(
    db: Session,
    *,
    account_id: Any,
    precheck: Any,
    trigger_project_ids: Any,
    git_clone_config: Any,
) -> None:
    """Refuse a pre-check that reads outside the flow's projects (#2541).

    Raises:
        HTTPException: 422 naming the check and the repository.
    """
    from preloop.services.flow_precheck import (
        PrecheckConfigError,
        validate_precheck_scope,
    )

    try:
        validate_precheck_scope(
            db,
            account_id=account_id,
            precheck=precheck,
            trigger_project_ids=trigger_project_ids,
            git_clone_config=git_clone_config,
        )
    except (PrecheckConfigError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _reject_invalid_tracker_trigger_source(
    db: Session, source: str | None, account_id: Any
) -> None:
    """Reject provider types that tracker events cannot match."""
    from preloop.services.flow_config_warnings import tracker_trigger_source_error

    if message := tracker_trigger_source_error(
        db, source=source, account_id=account_id
    ):
        raise HTTPException(status_code=422, detail=message)


def _validated_chain_trigger(
    db: Session,
    *,
    trigger_event_source: Optional[str],
    trigger_config: Optional[Dict[str, Any]],
    account_id: Any,
    flow_id: Any,
    flow: Any,
) -> Optional[Dict[str, Any]]:
    """Validate a ``flow_execution`` trigger and return the config to store.

    Raises:
        HTTPException: 422 with a message naming the rejected field.
    """
    from preloop.services.flow_chain_trigger import (
        ChainTriggerConfigError,
        validate_flow_execution_trigger,
    )

    try:
        return validate_flow_execution_trigger(
            db,
            trigger_event_source=trigger_event_source,
            trigger_config=trigger_config,
            account_id=account_id,
            flow_id=flow_id,
            flow=flow,
        )
    except ChainTriggerConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _chain_downstream_view(flow: Any, flow_in: Any) -> Any:
    """The flow as it will be after an update, for the downstream checks."""
    from types import SimpleNamespace

    def effective(name: str) -> Any:
        if name in flow_in.model_fields_set:
            return getattr(flow_in, name, None)
        return getattr(flow, name, None)

    return SimpleNamespace(
        id=flow.id,
        name=effective("name"),
        account_id=flow.account_id,
        is_preset=getattr(flow, "is_preset", False),
        source_preset_id=getattr(flow, "source_preset_id", None),
        git_clone_config=effective("git_clone_config"),
    )


def _with_config_warnings(db: Session, flow: Any, *, account_id: Any) -> Any:
    """Attach non-blocking configuration advice to a flow for the response.

    Args:
        db: Database session.
        flow: The saved or loaded flow row.
        account_id: Caller's account.

    Returns:
        The same flow with ``config_warnings`` set.
    """
    from preloop.services.flow_config_warnings import flow_config_warnings
    from preloop.services.model_executor_eligibility import flow_executor_eligibility

    flow.executor_eligibility = flow_executor_eligibility(db, flow)
    flow.config_warnings = flow_config_warnings(
        db, flow, account_id=account_id, executor_eligibility=flow.executor_eligibility
    )
    return flow


def _page_viewable_flows(
    db: Session,
    current_user: User,
    response: Response,
    *,
    skip: int,
    limit: int,
    lightweight: bool,
    catalogue: FlowListQuery | None = None,
    lookup: Literal["ci", "chat", "select"] | None = None,
    include_retired: bool = False,
    name_query: str = "",
) -> list[Any]:
    """Return one page of the flows the caller may view, and set the total.

    Visibility is decided per row by the authorizer, so it is applied to every
    candidate before paging; otherwise a page could come back short while more
    visible flows exist.

    Args:
        db: Database session.
        current_user: Authenticated user.
        response: Receives the ``X-Total-Count`` header.
        skip: Number of visible flows to skip.
        limit: Maximum number of flows to return.
        lightweight: Load only the summary columns.
        lookup: Load only selector inputs.
        catalogue: Optional interactive summary filters and order.
        include_retired: Also list retired flows (left out by default).
        name_query: Literal substring of the display name.

    Returns:
        The requested page of visible flows, in creation order by default.
    """
    projection: dict[str, Any] = {"lookup": lookup} if lookup else {}
    projection["include_retired"] = include_retired
    # Retired flows stay out under the catalogue filters too: the
    # retirement predicate is applied beside ``catalogue.apply``.
    scope: dict[str, Any] = {}
    if name_query:
        scope["name_query"] = name_query
    if get_authorizer() is None:
        if catalogue:
            scope["catalogue"] = catalogue
        # Nothing is hidden per row, so page and count in SQL.
        response.headers["X-Total-Count"] = str(
            crud_flow.count_multi(
                db,
                account_id=current_user.account_id,
                include_shared=True,
                include_retired=include_retired,
                **scope,
            )
        )
        if limit == 0:
            return []
        return list(
            crud_flow.get_multi(
                db,
                account_id=current_user.account_id,
                skip=max(skip, 0),
                limit=max(limit, 0),
                include_shared=True,
                lightweight=lightweight,
                **projection,
                **scope,
            )
        )
    # Resolve resource refusals before any run-dependent filters or ordering.
    visible = filter_viewable(
        db,
        current_user,
        VISIBLE_FLOW,
        crud_flow.get_multi(
            db,
            account_id=current_user.account_id,
            skip=0,
            limit=None,
            include_shared=True,
            lightweight=lightweight,
            **projection,
            **scope,
        ),
    )
    if catalogue and visible:
        by_id = {row.id: row for row in visible}
        matches = catalogue.matching_ids(db, visible=list(by_id), ordered=limit > 0)
        visible = [by_id[key] for key in matches]
    response.headers["X-Total-Count"] = str(len(visible))
    return visible[max(skip, 0) : max(skip, 0) + max(limit, 0)]


@router.get("/flows", response_model=List[schemas.FlowResponse])
@require_permission("view_flows")
def read_flows(
    response: Response,
    db: Session = Depends(get_db),
    skip: int = 0,
    limit: int = 100,
    stats_since: Annotated[
        Optional[datetime],
        Query(
            description=(
                "When set, execution_stats also carries the counts for the "
                "window starting at this time: runs, failed, cost, "
                "token_usage and last_run_at. The flows list states one "
                "period and needs runs and spend measured over the same one. "
                "Without it, token_usage covers all time, like estimated_cost."
            )
        ),
    ] = None,
    include_retired: Annotated[
        bool,
        Query(description="Also list retired flows, which are left out by default."),
    ] = False,
    current_user: User = Depends(get_current_active_user),
):
    """Retrieve flows for the account.

    Visibility is applied before paging, so a page is short only at the end.
    The ``X-Total-Count`` header carries how many flows the caller can see.
    """
    flows = _page_viewable_flows(
        db,
        current_user,
        response,
        skip=skip,
        limit=limit,
        lightweight=False,
        include_retired=include_retired,
    )

    from preloop.models.crud.server_access import flow_views

    _attach_flow_stats(db, flows, current_user=current_user, stats_since=stats_since)
    return flow_views(db, current_user, flows)


class FlowChoice(BaseModel):
    """Selector metadata only. An absent binding means the flow is ineligible."""

    id: uuid.UUID
    name: str
    chat_alias: str | None = None
    source_preset_id: uuid.UUID | None = None
    ci_project_ids: list[str] | None = None
    shared: bool | None = None
    #: With ``select``: what a bulk action on a list row depends on.
    is_enabled: bool | None = None
    agent_type: str | None = None


def _flow_choice(flow: Any, purpose: str, account_id: uuid.UUID) -> FlowChoice:
    """Project a visible flow without disclosing configuration or credentials.

    Keep one row per visible flow so a short page always means end of list.
    Grant preview remains authoritative for project and tracker validation.
    """
    from preloop.services.read_only_review import (
        read_only_private_runner,
        validate_read_only_executor,
    )

    choice = FlowChoice(id=flow.id, name=flow.name)
    if purpose == "select":
        choice.is_enabled = flow.is_enabled
        choice.agent_type = flow.agent_type
        return choice
    if not flow.is_enabled or flow.account_id != account_id:
        return choice
    if purpose == "chat":
        if flow.chat_alias and flow.publication_mode != "read_only":
            choice.chat_alias = flow.chat_alias
            choice.source_preset_id = flow.source_preset_id
        return choice

    config = flow.git_clone_config or {}
    if not isinstance(config, dict):
        return choice
    review = config.get("publication_mode") == "read_only"
    if config.get("enabled") is not True:
        return choice
    if flow.runner_pool != "server":
        if (
            not review
            or flow.agent_type != "codex"
            or flow.allowed_mcp_tools
            or flow.allowed_mcp_servers
        ):
            return choice
        try:
            if not read_only_private_runner(flow):
                return choice
            validate_read_only_executor(flow)
        except ValueError:
            return choice

    projects = flow.trigger_project_ids or []
    repositories = config.get("repositories")
    shared = config.get("ci_project_selection") is True
    if not projects or not isinstance(repositories, list):
        return choice
    if shared and not review:
        return choice
    if not shared and len(projects) != 1:
        return choice
    ids = {
        repo.get("project_id")
        for repo in repositories
        if isinstance(repo, dict) and isinstance(repo.get("project_id"), str)
    }
    if len(ids) == len(repositories) == len(projects) and ids == set(projects):
        choice.ci_project_ids = projects
        choice.shared = shared
    return choice


@router.get("/flows/lookup", response_model_exclude_none=True)
@require_permission("view_flows")
def read_flow_choices(
    response: Response,
    purpose: Literal["ci", "chat", "select"],
    db: Session = Depends(get_db),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_active_user),
    search: str = "",
    types: Annotated[
        list[uuid.UUID | Literal["custom"]] | None, Query(alias="type")
    ] = None,
    statuses: Annotated[list[FlowStatus] | None, Query(alias="status")] = None,
    stats_since: Optional[datetime] = None,
) -> list[FlowChoice]:
    """Page visible flows with only the requested selector's binding metadata.

    ``select`` names every flow that ``/flows/summary`` lists for the same
    ``search``, ``type``, ``status`` and ``stats_since``, for a list that
    selects all of them. The other purposes take no filters.
    """
    filtered = bool(search.strip() or types or statuses)
    if filtered and purpose != "select":
        raise HTTPException(422, "Only purpose=select takes list filters")
    rows = _page_viewable_flows(
        db,
        current_user,
        response,
        skip=skip,
        limit=limit,
        lightweight=False,
        lookup=purpose,
        catalogue=flow_catalogue(
            db, current_user, search, types or [], statuses or [], stats_since, []
        ),
        include_retired="retired" in (statuses or []),
    )
    return [_flow_choice(row, purpose, current_user.account_id) for row in rows]


@router.get("/flows/summary", response_model=List[FlowSummaryResponse])
@require_permission("view_flows")
def read_flow_summaries(
    response: Response,
    db: Session = Depends(get_db),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=0, le=500),
    include_stats: bool = False,
    include_usage: Annotated[
        bool,
        Query(
            description=(
                "With statistics, also sum the window's spend and tokens. "
                "Without them the runs return at once and those values are null."
            )
        ),
    ] = True,
    stats_since: Optional[datetime] = None,
    include_retired: Annotated[
        bool,
        Query(description="Also list retired flows, which are left out by default."),
    ] = False,
    q: Annotated[str, Query(max_length=200, description="Match flow names")] = "",
    current_user: User = Depends(get_current_active_user),
    search: str = "",
    types: Annotated[
        list[uuid.UUID | Literal["custom"]] | None, Query(alias="type")
    ] = None,
    statuses: Annotated[
        list[FlowStatus] | None,
        Query(alias="status"),
    ] = None,
    sort: Annotated[
        list[
            Annotated[
                str,
                Field(
                    pattern=r"^-?(flow|trigger|status|last_run|runs|failed|tokens|cost)$"
                ),
            ]
        ]
        | None,
        Query(max_length=8),
    ] = None,
) -> List[FlowSummaryResponse]:
    """List flow metadata, optionally including the stated window's statistics.

    Name selectors can omit execution aggregates; lists that show run counts
    request them explicitly. The full ``/flows`` response stays unchanged.
    Visibility is applied before paging and ``X-Total-Count`` carries how many
    matching flows the caller can see. Use limit=0 for the independent count.
    Repeat sort for secondary keys and prefix a key with - for descending.
    Asking for the ``retired`` status lists retired flows without
    ``include_retired``; every other status leaves them out by default.
    """
    if statuses and "retired" in statuses:
        include_retired = True
    usage_sort = any(key.removeprefix("-") in {"cost", "tokens"} for key in sort or [])
    cost_visible = (include_stats or usage_sort) and work_selection.holds_permission(
        db, current_user, "view_cost"
    )
    if usage_sort and not cost_visible:
        raise HTTPException(403, "Cost access required")
    catalogue = flow_catalogue(
        db, current_user, search, types or [], statuses or [], stats_since, sort or []
    )
    if catalogue:
        stats_since = catalogue.since
    rows = _page_viewable_flows(
        db,
        current_user,
        response,
        skip=skip,
        limit=limit,
        lightweight=True,
        catalogue=catalogue,
        include_retired=include_retired,
        name_query=q.strip(),
    )
    if include_stats:
        # The list prints the window's spend and tokens, never the lifetime
        # ones, so a windowed read skips the lifetime usage scan. The full
        # ``/flows`` contract keeps both.
        _attach_flow_stats(
            db,
            rows,
            current_user=current_user,
            stats_since=stats_since,
            cost_visible=cost_visible,
            lifetime_usage=stats_since is None and include_usage,
            window_usage=include_usage,
            catalogue=catalogue,
        )
    summaries = []
    for row in rows:
        summary = FlowSummaryResponse.model_validate(row)
        summary.schedule_state = flow_schedule_state(
            row.trigger_event_source, row.schedule_config, bool(row.is_enabled)
        )
        # A reused request session may already have attached statistics. A
        # selector that did not ask for them never returns stale totals.
        if not include_stats:
            summary.execution_stats = None
        summaries.append(summary)
    return summaries


def _clear_flow_history(flow: Any) -> None:
    """Remove prior projections, including skip links on a reused detail row."""
    flow.execution_stats = None
    flow.recent_commit_trigger_skips = []


def _attach_flow_stats(
    db: Session,
    flows: List[Any],
    *,
    current_user: User,
    stats_since: Optional[datetime],
    cost_visible: bool | None = None,
    lifetime_usage: bool = True,
    window_usage: bool = True,
    catalogue: FlowListQuery | None = None,
) -> None:
    """Project the same owned-flow statistics into both catalogue contracts.

    Args:
        db: Database session.
        flows: Rows to decorate with ``execution_stats``.
        current_user: The caller; stats cover their account's flows only.
        stats_since: Start of the window the list states, if any.
        cost_visible: Whether the caller can see spend and token usage.
        lifetime_usage: Also sum the lifetime spend and tokens. When False,
            ``estimated_cost`` is None.
        window_usage: Also sum the window's spend and tokens. When False,
            both are None and the unpriced count is unknown, never zero.
        catalogue: Reuse the creator scope already used for ranking, if any.
    """
    if flows:
        if cost_visible is None:
            cost_visible = work_selection.holds_permission(
                db, current_user, "view_cost"
            )
        owner = (
            catalogue.owner_user_id if catalogue else own_work_user_id(db, current_user)
        )
        flow_ids = visible_run_flow_ids(flows, current_user.account_id, owner)
        visible = set(flow_ids)
        # Shared definitions keep the window marker for older list readers.
        # Local definitions outside the creator scope carry no statistics.
        for flow in flows:
            _clear_flow_history(flow)
        flows = [
            flow
            for flow in flows
            if flow.account_id != current_user.account_id or flow.id in visible
        ]
        if not flows:
            return
        stats = crud_flow_execution.get_execution_stats_for_flows(
            db,
            flow_ids,
            start_date=stats_since,
            include_lifetime_usage=lifetime_usage and cost_visible,
            include_window_usage=window_usage and cost_visible,
        )
        # The list's Last run cell links the run and prints its outcome;
        # without these it could only say when, from the window counts.
        last_runs = crud_flow_execution.get_last_runs_for_flows(db, flow_ids)

        def _window_fields(stat: Any = None) -> Dict[str, Any]:
            """The per-window counts, only when a window was asked for."""
            if stats_since is None:
                return {}
            last_run_at = getattr(stat, "last_run_at", None) if stat else None
            cost = getattr(stat, "cost", None) if cost_visible else None
            return {
                "since": stats_since.isoformat(),
                "runs": int(getattr(stat, "runs", 0) or 0) if stat else 0,
                "failed": int(getattr(stat, "failed", 0) or 0) if stat else 0,
                "cost": float(cost) if cost is not None else None,
                "window_unpriced_requests": getattr(
                    stat, "window_unpriced_requests", None
                )
                if cost_visible
                else None,
                # Tokens before cost: null when no run fell in the window,
                # which the list reads as "nothing to state", not as zero.
                # This shadows the all-time figure below on purpose, so
                # `token_usage` always covers the same period as the counts
                # printed next to it.
                "token_usage": getattr(stat, "token_usage", None)
                if cost_visible
                else None,
                "last_run_at": last_run_at.isoformat() if last_run_at else None,
                # Pre-check skips in the window (#2541), not counted in runs.
                "skipped_count": (
                    int(getattr(stat, "skipped_count", 0) or 0) if stat else 0
                ),
                "last_skipped_at": (
                    stat.last_skipped_at.isoformat()
                    if stat and getattr(stat, "last_skipped_at", None)
                    else None
                ),
            }

        stats_map = {
            s.flow_id: {
                "total_execs": s.total_execs,
                "running_execs": int(s.running_execs or 0),
                "last_seen_at": s.last_seen_at.isoformat() if s.last_seen_at else None,
                "estimated_cost": (
                    float(s.estimated_cost)
                    if cost_visible and lifetime_usage and s.estimated_cost is not None
                    else None
                ),
                "unpriced_requests": getattr(s, "unpriced_requests", None)
                if cost_visible and lifetime_usage
                else None,
                # All-time tokens beside the all-time spend. A row that
                # states money and no volume reads as unmeasured traffic.
                "token_usage": getattr(s, "token_usage", None)
                if cost_visible
                else None,
                **_window_fields(s),
                "last_run": last_runs.get(str(s.flow_id)),
            }
            for s in stats
        }

        for flow in flows:
            flow.execution_stats = stats_map.get(
                flow.id,
                {
                    # A missing aggregate means zero only for a queried flow.
                    **({"total_execs": 0} if flow.id in visible else {}),
                    "running_execs": 0,
                    "last_seen_at": None,
                    "estimated_cost": None,
                    "unpriced_requests": None,
                    "token_usage": None,
                    **_window_fields(),
                    "last_run": None,
                },
            )

        # The governor's hold (#2542): the newest row is a held skip. Its
        # start is the start of the hold, however many ticks it folded. A
        # policy switched off holds nothing, so no flow reads as held.
        holds = crud_flow_execution.active_holds(
            db,
            flow_ids=flow_ids,
            account_id=current_user.account_id,
        )
        for flow in flows:
            hold = holds.get(str(flow.id))
            flow.execution_stats = {
                **flow.execution_stats,
                "held_since": hold["held_since"] if hold else None,
                "held_by": hold["held_by"] if hold else None,
                "hold": hold["governor"] if hold else None,
            }


@router.post("/flows/schedule/preview", response_model=schemas.SchedulePreviewResponse)
@require_permission("view_flows")
def preview_flow_schedule(
    *,
    db: Session = Depends(get_db),
    preview_in: schemas.SchedulePreviewRequest,
    current_user: User = Depends(get_current_active_user),
):
    """Preview a schedule trigger configuration.

    Validates the schedule config (invalid configs are rejected with a
    422 by the schema) and returns a human-readable description plus the
    next few run times, for display in the flow editor.
    """
    config = preview_in.schedule_config
    return schemas.SchedulePreviewResponse(
        type=config.type,
        description=config.describe(),
        timezone=config.timezone,
        next_run_times=config.next_fire_times(count=3),
    )


@router.get("/flows/harness-options", response_model=HarnessOptionsResponse)
@require_permission("view_flows")
def get_flow_harness_options(
    *,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> HarnessOptionsResponse:
    """Harness + model choices for the flow editor.

    Computed from the harness inventory of the runners the caller may route
    to (their own, or every account runner for an admin), with online
    eligible runner counts per harness and per model.
    """
    from preloop.services.runner_service import harness_options

    runners = crud_flow_runner.list_for_account(
        db, account_id=current_user.account_id, limit=500
    )
    from preloop.api.auth.router import _is_account_admin
    from preloop.plugins.account_hooks import get_authorizer

    shared = get_authorizer() is not None
    admin: Dict[str, bool] = {}

    def is_admin() -> bool:
        if "value" not in admin:
            admin["value"] = bool(_is_account_admin(db, current_user))
        return admin["value"]

    def owns(runner: Any) -> bool:
        return str(getattr(runner, "registered_by_user_id", "")) == str(current_user.id)

    def usable(runner: Any) -> bool:
        if owns(runner):
            return True
        if shared:
            # A share is per runner, so only the admin answer is cached.
            return _caller_may_use_runner(
                db, current_user, runner, operation="options", is_admin=is_admin()
            )
        return is_admin()

    def usable_harness(runner: Any, harness: str) -> bool:
        if not shared or owns(runner) or is_admin():
            return True
        return _caller_may_use_runner(
            db,
            current_user,
            runner,
            operation="options",
            harness=harness,
            is_admin=False,
        )

    result = harness_options(
        db,
        runners,
        account_id=current_user.account_id,
        usable=usable,
        usable_harness=usable_harness,
    )
    from preloop.models.crud import crud_user

    by_id = {str(r.id): r for r in runners}
    owners = {}
    for option in result["harnesses"]:
        for item in option["runners"]:
            runner = by_id[str(item["id"])]
            item["shared_with_me"] = not owns(runner) and not is_admin()
            if item["shared_with_me"] and runner.registered_by_user_id:
                owner_id = runner.registered_by_user_id
                if owner_id not in owners:
                    owner = crud_user.get(db, id=owner_id)
                    owners[owner_id] = member_name(owner) if owner else None
                item["owner_name"] = owners[owner_id]
    return HarnessOptionsResponse.model_validate(result)


#: Built-in hosted reviewer and its normalized open and update events.
REVIEW_PRESET_SLUG = "pull-request-reviewer"
REVIEW_EVENTS: Dict[str, tuple[str, str]] = {
    "github": ("pull_request_opened", "pull_request_updated"),
    "gitlab": ("merge_request_opened", "merge_request_updated"),
    "azure_devops": ("pull_request_opened", "pull_request_updated"),
    "bitbucket": ("pull_request_opened", "pull_request_updated"),
    "bitbucket_dc": ("pull_request_opened", "pull_request_updated"),
}
REVIEW_COVERAGE_LIMIT = 100


def _review_events(tracker_type: str, trigger: str) -> List[str]:
    """Map a provider and the chosen trigger to normalized event types."""
    opened, updated = REVIEW_EVENTS[tracker_type]
    return [opened, updated] if trigger == "updates" else [opened]


def _review_tracker(db: Session, current_user: User, tracker_id: uuid.UUID) -> Any:
    """Load a usable pull request tracker of the caller's account."""
    from preloop.models.crud import crud_tracker

    tracker = crud_tracker.get(
        db, id=tracker_id, account_id=str(current_user.account_id)
    )
    if tracker is None:
        raise HTTPException(status_code=404, detail="Tracker not found")
    kind = getattr(tracker.tracker_type, "value", tracker.tracker_type)
    if str(kind).lower() not in REVIEW_EVENTS:
        raise HTTPException(
            status_code=422, detail="This tracker does not host pull requests."
        )
    if not tracker.is_active or not getattr(tracker, "is_valid", True):
        raise HTTPException(
            status_code=409, detail="Choose a repository with working hooks."
        )
    return tracker


def _review_preset(db: Session, current_user: User) -> Any:
    """Return the built-in reviewer, or refuse when its contract is missing."""
    presets = crud_flow.get_presets_for_account(
        db, account_id=current_user.account_id, limit=500
    )
    _annotate_presets(presets)
    for preset in presets:
        if (
            getattr(preset, "slug", None) == REVIEW_PRESET_SLUG
            and preset.account_id is None
            and preset.agent_type == "codex"
            and bool(preset.prompt_template)
            and {"get_pull_request", "update_pull_request"}.issubset(
                {
                    (tool.get("name") or tool.get("tool_name"))
                    if isinstance(tool, dict)
                    else tool
                    for tool in (preset.allowed_mcp_tools or [])
                }
            )
            and ((preset.git_clone_config or {}).get("review_publication") or {}).get(
                "required"
            )
        ):
            return preset
    raise HTTPException(
        status_code=409,
        detail="The built-in pull request reviewer with delivery verification "
        "is unavailable.",
    )


def _review_project(
    db: Session, current_user: User, tracker: Any, project_id: Any
) -> Any:
    """Load a repository that belongs to the tracker, or None."""
    from preloop.models.crud.tracker import visible_project

    return visible_project(db, current_user.account_id, tracker.id, project_id)


def _require_review_access(db: Session, user: User) -> None:
    """Check all six setup permissions, including on idempotent returns."""
    from preloop.api.auth.permissions import has_permission

    for permission in (
        "view_flows",
        "create_flows",
        "view_trackers",
        "view_projects",
        "view_organizations",
        "view_ai_models",
    ):
        if not has_permission(user, permission, db):
            raise HTTPException(403, "You cannot create flows or see this repository.")


def _review_flow_ref(db: Session, current_user: User, flow: Any) -> Dict[str, Any]:
    """Describe an existing reviewer, opaque when the caller cannot see it."""
    if not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        return {"id": None, "name": None, "hidden": True}
    return {
        "id": str(flow.id),
        "name": flow.name,
        "is_enabled": bool(flow.is_enabled),
        "events": list(flow.trigger_event_types or []),
        "hidden": False,
    }


class ReviewEnableRequest(BaseModel):
    """Enable one hosted reviewer on one repository."""

    request_id: uuid.UUID
    tracker_id: uuid.UUID
    project_id: uuid.UUID
    ai_model_id: uuid.UUID
    trigger: Literal["opened", "updates"] = "opened"
    rights_confirmed: bool = False
    plan_digest: str = Field(min_length=64, max_length=64)


@router.get("/flows/review-setup/coverage")
@require_permission("view_flows")
def read_review_coverage(
    *,
    db: Session = Depends(get_db),
    tracker_id: uuid.UUID,
    ai_model_id: uuid.UUID | None = None,
    response: Response,
    project_id: List[uuid.UUID] = Query(default_factory=list),
    candidate_id: List[uuid.UUID] = Query(default_factory=list, max_length=50),
    trigger: Literal["opened", "updates"] = "opened",
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Read existing reviewer coverage and the price estimate for setup.

    Coverage is guidance: the enable call reserves events atomically and is the
    only authority. Reviewers the caller cannot see are counted, not named.

    Args:
        db: Database session.
        tracker_id: Tracker of the repositories.
        ai_model_id: Selected reviewer model.
        candidate_id: Up to 50 model choices to check before selecting one.
        response: For private cache controls.
        project_id: Repositories to check, at most 100.
        trigger: ``opened`` or ``updates`` (opened and later changes).
        current_user: Caller.

    Returns:
        ``repositories`` with their coverage and an ``estimate``. A candidate-only
        request returns ``choices`` keyed by eligible model ID with a current
        estimate, or null when the caller cannot see costs.
    """
    from preloop.models.crud import review_scope

    response.headers["Cache-Control"] = "private, no-store"
    _require_review_access(db, current_user)
    if len(project_id) > REVIEW_COVERAGE_LIMIT:
        raise HTTPException(422, "Check up to 100 repositories at a time.")
    model, quote = (
        review_checks.reviewer_price(db, current_user, ai_model_id)
        if ai_model_id
        else (None, None)
    )
    tracker = _review_tracker(db, current_user, tracker_id)
    kind = str(getattr(tracker.tracker_type, "value", tracker.tracker_type)).lower()
    events = _review_events(kind, trigger)
    preset = _review_preset(db, current_user)
    if candidate_id:
        if project_id or ai_model_id:
            raise HTTPException(422, "Check model choices separately from coverage.")
        return {
            "choices": review_checks.reviewer_choices(
                db, current_user, preset, candidate_id
            )
        }
    rows: list[dict[str, Any]] = []
    for pid in project_id[:REVIEW_COVERAGE_LIMIT]:
        project = _review_project(db, current_user, tracker, pid)
        if project is None:
            rows.append({"project_id": str(pid), "state": "unavailable"})
            continue
        flows_found = review_scope.overlapping_flows(
            db,
            account_id=current_user.account_id,
            tracker_id=tracker.id,
            organization_id=str(project.organization_id),
            project_id=project.id,
            events=events,
        )
        refs = [_review_flow_ref(db, current_user, flow) for flow in flows_found]
        covered = set()
        for flow in flows_found:
            covered.update(set(flow.trigger_event_types or []) & set(events))
        visible = [ref for ref in refs if not ref["hidden"]]
        if not flows_found:
            state = "uncovered"
        elif covered != set(events):
            state = "partial"
        elif not any(flow.is_enabled for flow in flows_found):
            state = "paused"
        else:
            state = "covered"
        rows.append(
            {
                **(
                    review_checks.setup_plan(
                        db, current_user, tracker, project, preset, events, model, quote
                    )
                    if model and quote and state == "uncovered"
                    else {"name": review_checks.repository_name(project)}
                ),
                "project_id": str(project.id),
                "state": state,
                "missing_events": [e for e in events if e not in covered],
                "reviewers": visible,
                "hidden_reviewers": len(refs) - len(visible),
            }
        )
    return {
        "events": events,
        "preset_id": str(preset.id),
        "repositories": rows,
        "preview": review_checks.template("review.setup"),
        "estimate": review_checks.estimate(db, current_user, preset, quote),
    }


@router.post("/flows/review-setup/enable")
@require_permission("create_flows")
def enable_review(
    *,
    db: Session = Depends(get_db),
    body: ReviewEnableRequest,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Create one hosted reviewer for one repository and reserve its events.

    The reviewer and its event reservations are written in one transaction.
    If another reviewer, reserved or created before reservations existed,
    already handles one of the events on this repository, nothing is written
    and the conflict names that reviewer when the caller may see it. Sending
    the same ``request_id`` again returns the reviewer it created.

    Args:
        db: Database session.
        body: Repository, model, trigger and rights confirmation.
        current_user: Caller.

    Returns:
        ``state`` (``created`` or ``existing``) and ``flow_id``.

    Raises:
        HTTPException: 409 on overlap, 422 on invalid choices.
    """
    from sqlalchemy.exc import IntegrityError

    from preloop.models.crud import review_scope

    ensure_permission_in_oss(db, current_user, "create_flows")
    _require_review_access(db, current_user)
    tracker = _review_tracker(db, current_user, body.tracker_id)
    kind = str(getattr(tracker.tracker_type, "value", tracker.tracker_type)).lower()
    events = _review_events(kind, body.trigger)
    project = _review_project(db, current_user, tracker, body.project_id)
    if project is None:
        raise HTTPException(404, "Repository not found")

    def existing_review(earlier: list[Any]) -> dict[str, Any]:
        """Only reconcile the same caller, repository, model and event selection."""
        prior = earlier[0]
        if (
            prior.created_by != current_user.id
            or prior.tracker_id != body.tracker_id
            or prior.project_id != body.project_id
        ):
            raise HTTPException(409, "This request belongs to another review.")
        existing = crud_flow.get(
            db=db, id=prior.flow_id, account_id=current_user.account_id
        )
        if not existing or not filter_viewable(
            db, current_user, VISIBLE_FLOW, [existing]
        ):
            raise HTTPException(404, "Reviewer unavailable.")
        if existing.ai_model_id != body.ai_model_id or {
            r.event for r in earlier
        } != set(events):
            raise HTTPException(409, "This request belongs to another review.")
        return {"state": "existing", "flow_id": str(prior.flow_id)}

    if earlier := review_scope.by_request(db, current_user.account_id, body.request_id):
        return existing_review(earlier)
    if not body.rights_confirmed:
        raise HTTPException(
            status_code=422, detail="Confirm this sign-in can post reviews."
        )
    model, quote = review_checks.reviewer_price(db, current_user, body.ai_model_id)
    account = crud_account.get(db, id=current_user.account_id)
    minutes = getattr(account, "hosted_minutes_remaining", None)
    if minutes is not None and minutes <= 0:
        raise HTTPException(status_code=409, detail="Hosted minutes are exhausted.")
    preset = _review_preset(db, current_user)

    def conflict(flow: Any) -> HTTPException:
        return HTTPException(
            status_code=409,
            detail={
                "message": "These events overlap an existing reviewer.",
                "reviewer": _review_flow_ref(db, current_user, flow),
            },
        )

    overlap = review_scope.overlapping_flows(
        db,
        account_id=current_user.account_id,
        tracker_id=tracker.id,
        organization_id=str(project.organization_id),
        project_id=project.id,
        events=events,
    )
    if overlap:
        raise conflict(overlap[0])

    plan = review_checks.setup_plan(
        db, current_user, tracker, project, preset, events, model, quote
    )
    if plan["blocker"]:
        raise HTTPException(409, plan["blocker"])
    if not compare_digest(body.plan_digest, plan["plan_digest"]):
        raise HTTPException(
            409, "Review settings or access changed. Check coverage again."
        )
    tools = [
        {
            "server_name": "preloop-mcp",
            "tool_name": (tool.get("tool_name") or tool.get("name"))
            if isinstance(tool, dict)
            else str(tool),
        }
        for tool in (preset.allowed_mcp_tools or [])
    ]
    # The name titles every run, so it says the repository, never its id. The
    # path tells two repositories of one name apart. The reservation below,
    # not the name, decides overlap.
    label = f"PR review · {project.name[:100]}"
    names = [label]
    if project.slug and project.slug != project.name:
        names.append(f"PR review · {project.slug[:150]}")
    name = next(
        (
            candidate
            for candidate in names
            if not crud_flow.get_by_name_and_account(
                db, name=candidate, account_id=current_user.account_id
            )
        ),
        f"{names[-1]} · {str(body.request_id)[:8]}",
    )
    flow_in = schemas.FlowCreate(
        name=name,
        source_preset_id=preset.id,
        description=preset.description,
        icon=preset.icon,
        prompt_template=preset.prompt_template,
        agent_type=preset.agent_type,
        agent_config=preset.agent_config,
        git_clone_config=preset.git_clone_config,
        timeout_seconds=preset.timeout_seconds,
        webhook_config=schemas.WebhookConfig(
            supersede_on_update=(preset.webhook_config or {}).get("supersede_on_update")
            is True
        ),
        allowed_mcp_servers=["preloop-mcp"],
        allowed_mcp_tools=tools,
        trigger_event_source=str(tracker.id),
        trigger_organization_id=uuid.UUID(str(project.organization_id)),
        trigger_project_ids=[uuid.UUID(str(project.id))],
        trigger_event_types=events,
        runner_pool="server",
        ai_model_id=model.id,
        is_enabled=True,
    )

    def reserve(flow: Any) -> None:
        review_scope.reserve(
            db,
            account_id=current_user.account_id,
            tracker_id=tracker.id,
            project_id=project.id,
            events=events,
            flow_id=flow.id,
            request_id=body.request_id,
            user_id=current_user.id,
        )

    try:
        flow = _create_flow(db, flow_in, current_user, before_commit=reserve)
    except IntegrityError:
        flow = None
    if flow is not None:
        return {"state": "created", "flow_id": str(flow.id)}
    # Lost the reservation race. Answer outside the except block: an error
    # chained to a database exception is redacted by the app handler.
    if earlier := review_scope.by_request(db, current_user.account_id, body.request_id):
        return existing_review(earlier)
    holders = [
        row
        for row in review_scope.for_projects(
            db, current_user.account_id, tracker.id, [project.id]
        )
        if row.event in events
    ]
    holder = holders and crud_flow.get(
        db, id=holders[0].flow_id, account_id=current_user.account_id
    )
    if holder:
        raise conflict(holder)
    raise HTTPException(
        status_code=409, detail="These events overlap an existing reviewer."
    )


@router.get("/flows/review-setup/receipts")
@require_permission("view_flows")
def read_review_receipts(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    response: Response,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Return the first and latest attempts and the first posted review.

    Only a publication receipt from the reviewer's provider that carries the
    provider's review id counts as posted. A finished run does not.

    Args:
        db: Database session.
        response: For private cache controls.
        flow_id: Reviewer flow.
        current_user: Caller.

    Returns:
        ``first_attempt``, ``latest_attempt`` and ``first_posted``, each or None.
    """
    from preloop.models.crud import crud_tracker, review_scope

    response.headers["Cache-Control"] = "private, no-store"
    flow = crud_flow.get(db, id=flow_id, account_id=current_user.account_id)
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(status_code=404, detail="Flow not found")
    attempts = crud_flow_execution.first_and_latest_attempts(
        db, flow_id=flow.id, account_id=current_user.account_id
    )

    def attempt(row: Any) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        publication = (row.result or {}).get("review_publication") or {}
        return {
            "id": str(row.id),
            "status": row.status,
            "publication": publication.get("status"),
            "estimated_cost": costs.get(row.id),
            "start_time": row.start_time.isoformat() if row.start_time else None,
        }

    posted = latest_posted = None
    delayed = False
    name = None
    if (
        flow.trigger_event_source
        and _is_uuid(flow.trigger_event_source)
        and len(flow.trigger_project_ids or []) == 1
    ):
        tracker = crud_tracker.get(
            db,
            id=uuid.UUID(str(flow.trigger_event_source)),
            account_id=str(current_user.account_id),
        )
        if tracker:
            project = _review_project(
                db, current_user, tracker, flow.trigger_project_ids[0]
            )
            if project:
                name = review_checks.repository_name(project)
                posted = review_checks.first_post(db, flow, tracker, project)
                latest = attempts[1]
                if posted and latest:
                    latest_posted = (
                        posted
                        if posted["execution_id"] == str(latest.id)
                        else review_checks.first_post(
                            db, flow, tracker, project, execution_id=latest.id
                        )
                    )
                hook = review_scope.hook(db, tracker.id, project.id)
                delayed = bool(
                    hook
                    and hook.delivered_at
                    and hook.event in (flow.trigger_event_types or [])
                    and hook.delivered_at.replace(tzinfo=None)
                    >= flow.created_at.replace(tzinfo=None)
                    and attempts[0] is None
                )
    costs = {}
    if attempts[0] and work_selection.holds_permission(db, current_user, "view_cost"):
        ids = [row.id for row in attempts if row]
        if posted:
            ids.append(uuid.UUID(posted["execution_id"]))
        costs = {
            row.id: float(row.cost)
            for row in review_scope.comparable_usage(
                db,
                current_user.account_id,
                [flow.id],
                attempt_ids=ids,
            )
            if row.requests and row.priced == row.requests
        }

        if posted:
            posted["estimated_cost"] = costs.get(uuid.UUID(posted["execution_id"]))
    return {
        "flow_id": str(flow.id),
        "repository": name,
        "delayed": delayed,
        "target_available": name is not None,
        "preview": review_checks.template("review.check"),
        "is_enabled": bool(flow.is_enabled),
        "first_attempt": attempt(attempts[0]),
        "latest_attempt": attempt(attempts[1]),
        "first_posted": posted,
        "latest_posted": latest_posted,
    }


@router.get("/flows/presets", response_model=List[schemas.FlowResponse])
@require_permission("view_flows")
def read_presets(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Retrieve flow presets available to the account.

    Returns global presets (account_id=None) plus any account-specific presets.
    Global rows carry their catalog ``slug``, the stable identifier
    ``POST /flows/run-preset`` takes, so scripted callers do not have to
    match on a display name that can be renamed.
    """
    presets = crud_flow.get_presets_for_account(db, account_id=current_user.account_id)
    _annotate_presets(presets)
    return presets


def _annotate_presets(presets: list[models.Flow]) -> None:
    """Attach catalog identity and persistent compatibility to visible presets."""
    from preloop.flow_presets import PRESET_SLUGS_BY_NAME, supports_persistent_for_slug

    by_id = {}
    for preset in presets:
        preset_id = getattr(preset, "id", None)
        if preset_id is not None:
            by_id[preset_id] = preset
    for preset in presets:
        # Account-specific rows are copies: their name is user-editable and
        # is not catalog identity, so they stay unslugged. Persistent support
        # still follows the catalog preset they were cloned from.
        slug = None
        if getattr(preset, "account_id", None) is None:
            slug = PRESET_SLUGS_BY_NAME.get(getattr(preset, "name", None) or "")
            preset.slug = slug
        else:
            source = by_id.get(getattr(preset, "source_preset_id", None))
            if source is not None and getattr(source, "account_id", None) is None:
                slug = PRESET_SLUGS_BY_NAME.get(getattr(source, "name", None) or "")
            else:
                slug = PRESET_SLUGS_BY_NAME.get(getattr(preset, "name", None) or "")
        preset.supports_persistent = supports_persistent_for_slug(slug)


class PresetGitSummary(BaseModel):
    """Only badges shown by the picker."""

    enabled: bool = False
    create_pull_request: bool = False


class FlowPresetSummary(BaseModel):
    """Picker metadata without prompts, tool settings or repository details."""

    id: uuid.UUID
    name: str | None
    description: str | None
    icon: str | None
    account_id: uuid.UUID | None
    source_preset_id: uuid.UUID | None
    slug: str | None
    supports_persistent: bool
    trigger_event_source: str | None
    trigger_event_types: list[str] | None
    allowed_mcp_tools: list[str]
    git_clone_config: PresetGitSummary | None


@router.get("/flows/presets/summary")
@require_permission("view_flows")
def read_preset_summaries(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> list[FlowPresetSummary]:
    """List visible presets for the console picker."""
    presets = crud_flow.get_presets_for_account(
        db, account_id=current_user.account_id, summary=True
    )
    presets = filter_viewable(db, current_user, VISIBLE_FLOW, presets)
    _annotate_presets(presets)
    return [
        FlowPresetSummary(
            id=row.id,
            name=row.name,
            description=row.description,
            icon=row.icon,
            account_id=row.account_id,
            source_preset_id=row.source_preset_id,
            slug=getattr(row, "slug", None),
            supports_persistent=row.supports_persistent,
            trigger_event_source=row.trigger_event_source,
            trigger_event_types=row.trigger_event_types,
            allowed_mcp_tools=[
                str(tool.get("name") or tool.get("tool_name") or "")
                if isinstance(tool, dict)
                else str(tool)
                for tool in row.allowed_mcp_tools or []
            ],
            git_clone_config=PresetGitSummary(
                enabled=bool(row.git_clone_config.get("enabled")),
                create_pull_request=bool(
                    row.git_clone_config.get("create_pull_request")
                ),
            )
            if row.git_clone_config
            else None,
        )
        for row in presets
    ]


@router.get("/flows/presets/{preset_id}", response_model=schemas.FlowResponse)
@require_permission("view_flows")
def read_preset(
    preset_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> models.Flow:
    """Read one global or account preset for editing a new flow."""
    preset = crud_flow.get(db=db, id=preset_id)
    if (
        not preset
        or not preset.is_preset
        or not filter_viewable(db, current_user, VISIBLE_FLOW, [preset])
        or (
            preset.account_id is not None
            and str(preset.account_id) != str(current_user.account_id)
        )
    ):
        raise HTTPException(status_code=404, detail="Preset not found")
    visible = [preset]
    if preset.account_id is not None and preset.source_preset_id:
        source = crud_flow.get(db=db, id=preset.source_preset_id)
        if source and source.is_preset and source.account_id is None:
            visible.append(source)
    _annotate_presets(visible)
    return preset


def _resolve_clone_model_binding(
    db: Session, preset: Any, account_id: uuid.UUID
) -> uuid.UUID:
    """Pick the AI model a cloned preset should run with, at CLONE time.

    Presets ship with ``ai_model_id`` unset (they are account-agnostic), so a
    verbatim clone runs the default agent with no credentials and dies at RUN
    time with a raw provider/gateway error. Resolve the binding here instead:

    1. Keep the preset's model when it is set and visible to this account.
    2. Otherwise bind an account model that the preset's agent can use,
       preferring the account default, then the newest.
    3. Otherwise bind the active built-in when hosted models are enabled.
    4. Otherwise fail the clone with an actionable message.

    Raises:
        HTTPException: 422 when the account has no usable model credentials.
    """
    if preset.ai_model_id:
        model = crud_ai_model.get(db, id=str(preset.ai_model_id))
        if (
            model is not None
            and hosted_model_selectable(model)
            and (
                str(model.account_id) == str(account_id)
                or (built_in_models_enabled() and is_available_built_in_model(model))
            )
        ):
            return cast(uuid.UUID, preset.ai_model_id)

    candidates = [
        model
        for model in crud_ai_model.get_selectable_for_account(
            db, account_id=account_id, include_built_in=built_in_models_enabled()
        )
        if _model_usable_for_agent(model, preset.agent_type)
        and hosted_model_selectable(model)
    ]
    if candidates:
        candidates.sort(
            key=lambda m: (
                m.account_id is None,
                not m.is_default,
                -(m.created_at.timestamp() if m.created_at else 0.0),
            )
        )
        return cast(uuid.UUID, candidates[0].id)

    raise HTTPException(
        status_code=422,
        detail=(
            f"This preset runs on the '{preset.agent_type}' agent, which needs "
            "an AI model with working credentials, but your account has no "
            "usable AI model configured for it. Add an AI model (with an API "
            "key or gateway access) under Settings, then clone the preset "
            "again."
        ),
    )


@router.post("/flows/presets/{flow_id}/clone", response_model=schemas.FlowResponse)
@require_permission("create_flows")
def clone_preset(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
):
    """Clone a flow preset.

    Creates a disabled copy for configuration before explicit activation.
    The preset event types may have no source or project scope yet.
    Creates a copy of the preset for the user's account with template tracking
    enabled. The cloned flow will auto-update when the preset changes, unless
    the user customizes the prompt or tools.
    """
    preset = crud_flow.get(db=db, id=flow_id)
    if (
        not preset
        or not preset.is_preset
        or (
            preset.account_id is not None
            and str(preset.account_id) != str(current_user.account_id)
        )
    ):
        raise HTTPException(status_code=404, detail="Preset not found")

    # Bind an AI model that will actually work for this account BEFORE
    # creating the clone: presets ship without a model, and a clone without
    # one fails at run time with a raw provider error (never do that to a
    # first run). Raises 422 with an actionable message when the account has
    # no usable model.
    bound_ai_model_id = _resolve_clone_model_binding(
        db, preset, current_user.account_id
    )

    from preloop.services.flow_presets_service import clone_preset_for_account

    cloned = clone_preset_for_account(
        db,
        preset,
        current_user.account_id,
        name=None,
        bound_ai_model_id=bound_ai_model_id,
        flow_crud=crud_flow,
        created_by_user_id=getattr(current_user, "id", None),
    )
    from preloop.models.crud.server_access import flow_views

    return flow_views(
        db,
        current_user,
        [_with_config_warnings(db, cloned, account_id=current_user.account_id)],
    )[0]


@router.post("/flows/run-preset", response_model=schemas.RunPresetResponse)
@require_permission("execute_flows")
def run_preset(
    *,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    body: schemas.RunPresetRequest,
) -> schemas.RunPresetResponse:
    """Run a catalog preset on an issue or a capped triage batch.

    ``confirm_create=false`` resolves only: 409 ``flow_missing`` when the
    account has no clone, or 200 with flow metadata and no execution when
    one exists. ``confirm_create=true`` creates if needed (requires
    ``create_flows``) and starts the run. ``targets`` is a 1-25 issue
    list for ``issue-triage-assistant`` only.
    """
    # Sync handler: an async def would hold Session on the event loop and
    # fail test_async_sync_session_route_count_does_not_grow.
    ensure_permission_in_oss(db, current_user, "execute_flows")
    from preloop.services.preset_runner import PresetRunnerError, run_preset_on_target

    try:
        result = asyncio.run(
            run_preset_on_target(
                db,
                current_user=current_user,
                preset_slug=body.preset_slug,
                target=body.target,
                targets=body.targets,
                confirm_create=body.confirm_create,
                triggered_by=_display_name(current_user),
            )
        )
    except PresetRunnerError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return schemas.RunPresetResponse(**result)


def _normalize_status_filters(status: Optional[List[str]]) -> Optional[List[str]]:
    """Normalize repeated or comma-separated status query parameters."""
    if not status:
        return None
    if isinstance(status, str):
        status = [status]
    if not isinstance(status, list):
        return None

    values: List[str] = []
    for item in status:
        values.extend(part.strip().upper() for part in item.split(",") if part.strip())
    return values or None


@router.get(
    "/flows/executions",
    response_model=List[CiExecutionResponse | schemas.FlowExecutionListResponse],
)
@require_permission("view_flows", ci_action=CiAction.READ_EXECUTION)
def read_flow_executions(
    # FastAPI injects the response. Optional[Response] makes FastAPI treat it
    # as a Pydantic field and breaks OpenAPI generation, so the default stays
    # None for tests and other direct callers.
    response: Response = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
    skip: int = 0,
    limit: int = 25,
    flow_id: Optional[uuid.UUID] = None,
    status: Optional[List[str]] = Query(default=None),
    exclude_status: Optional[List[str]] = Query(
        default=None,
        description=(
            "Statuses to leave out, repeated or comma-separated. The console's "
            "Hide skipped toggle sends SKIPPED."
        ),
    ),
    search: Optional[str] = None,
    started_after: Optional[datetime] = None,
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    part: Literal["both", "page", "count"] = "both",
):
    """Retrieve lightweight flow execution summaries for the account.

    `X-Total-Count` carries how many executions the filters matched, so a
    console page of 25 can say "25 of 1,412 executions" honestly.
    A console can request just the count or page so neither waits for the other.
    """
    statuses = _normalize_status_filters(status)
    excluded = _normalize_status_filters(exclude_status)
    if isinstance(current_user, CiAuthorizationContext):
        if (flow_id is not None and flow_id != current_user.flow_id) or search:
            raise HTTPException(403, "Restricted CI list filter denied")
        try:
            executions = crud.crud_ci_execution.list(
                db,
                context=current_user,
                skip=skip,
                limit=limit,
                statuses=statuses,
                exclude_statuses=excluded,
                started_after=started_after,
            )
            total = crud.crud_ci_execution.count(
                db,
                context=current_user,
                statuses=statuses,
                exclude_statuses=excluded,
                started_after=started_after,
            )
        except PermissionError:
            raise HTTPException(403, "Restricted CI authorization denied") from None
        if response is not None:
            response.headers["X-Total-Count"] = str(total)
        return [CiExecutionResponse(**execution_projection(row)) for row in executions]
    limit = max(1, min(limit, 100))
    search_term = search.strip() if isinstance(search, str) else None
    own_only = own_work_user_id(db, current_user)
    scope: Dict[str, Any] = dict(
        account_id=current_user.account_id,
        owner_user_id=own_only,
        flow_id=flow_id,
        statuses=statuses,
        exclude_statuses=excluded,
        search=search_term or None,
        started_after=started_after,
    )
    if part != "page":
        total = crud_flow_execution.count(db, **scope)
        if response is not None and isinstance(total, int):
            response.headers["X-Total-Count"] = str(total)
        if part == "count":
            return []
    executions = crud_flow_execution.get_multi(
        db, **scope, skip=skip, limit=limit, eager_load=True, lightweight=True
    )

    # Flow is already loaded via joinedload - no additional queries needed
    for execution in executions:
        execution.flow_name = execution.flow.name if execution.flow else None

    _project_models_used(db, executions, account_id=current_user.account_id)
    _project_execution_runners(db, executions)
    # Tool calls and cost from the same aggregation the execution page shows,
    # so a row and the page it opens never state different numbers.
    project_execution_totals(db, executions)
    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    project_resume_lineage(
        db, executions, account_id=current_user.account_id, include_totals=cost_visible
    )
    if cost_visible:
        return executions
    rows = [schemas.FlowExecutionListResponse.model_validate(row) for row in executions]
    for item in rows:
        mask_execution_usage(item)
    return rows


def _as_runner_uuid(value: Any) -> Optional[uuid.UUID]:
    """Accept a UUID (or UUID string); ignore mocks and other junk."""
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


def _project_execution_runners(
    db: Session,
    executions: List[Any],
    *,
    resolve_pool_from_flow: bool = False,
) -> None:
    """Attach the derived runner read model to each execution row.

    Private runs are identified by ``runner_id`` or a ``runner:...`` session
    reference. Names come from one batched FlowRunner lookup. Pool is the
    queued-ref pool, or (on detail) the resolved flow/trigger pool.
    """
    if not executions:
        return
    runner_ids: List[uuid.UUID] = []
    for execution in executions:
        runner_id = _as_runner_uuid(getattr(execution, "runner_id", None))
        if runner_id is None:
            runner_id = runner_id_from_session_reference(
                getattr(execution, "agent_session_reference", None)
            )
        if runner_id is not None:
            runner_ids.append(runner_id)
    runners_by_id = {
        row.id: row for row in crud_flow_runner.get_by_ids(db, ids=runner_ids)
    }
    for execution in executions:
        ref = getattr(execution, "agent_session_reference", None)
        runner_id = _as_runner_uuid(getattr(execution, "runner_id", None))
        if runner_id is None:
            runner_id = runner_id_from_session_reference(ref)
        runner = runners_by_id.get(runner_id) if runner_id else None
        pool = pool_from_session_reference(ref)
        if pool is None and resolve_pool_from_flow:
            flow = getattr(execution, "flow", None)
            details = getattr(execution, "trigger_event_details", None) or {}
            if flow is not None:
                pool = resolve_runner_pool(flow, {"trigger_event_data": details})
        execution.runner = derive_execution_runner(
            runner_id=runner_id,
            agent_session_reference=ref if isinstance(ref, str) else None,
            runner_name=getattr(runner, "name", None) if runner else None,
            pool=pool,
        )


def _project_models_used(
    db: Session, executions: List[Any], *, account_id: Optional[Any] = None
) -> None:
    """Attach the model projection to each execution row in one query.

    "Which model ran this" is answered from gateway usage, falling back to
    the identifier recorded at dispatch for native runs. One aggregate covers the
    whole page (see ``crud_api_usage.get_models_used_for_executions``); doing
    it per row would put a query behind every line of the table.
    """
    if not executions:
        return
    models_by_execution = crud_api_usage.get_models_used_for_executions(
        db,
        [execution.id for execution in executions],
        account_id=account_id,
    )
    for execution in executions:
        models = models_by_execution.get(str(execution.id), [])
        execution.models_used = models
        # The alias that served most requests leads; the rest stay in
        # models_used so the console can render "+N".
        recorded = getattr(execution, "recorded_model_identifier", None)
        execution.model_alias = (
            models[0]["model_alias"]
            if models
            else recorded
            if isinstance(recorded, str)
            else None
        )
        execution.provider_name = models[0]["provider_name"] if models else None


# Terminal execution statuses, mirroring the orchestrator's state machine.
_TERMINAL_EXECUTION_STATUSES = {
    "SUCCEEDED",
    "FAILED",
    "STOPPED",
    "TIMEOUT",
    "CANCELLED",
    "SKIPPED",
}


@router.get(
    "/flows/batches/{batch_id}/executions",
    response_model=schemas.BatchExecutionsResponse,
)
@require_permission("view_flows")
def read_batch_executions(
    *,
    db: Session = Depends(get_db),
    batch_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
):
    """List all executions of one matrix/batch trigger with a rollup.

    The rollup aggregates status counts, tokens, tool calls and estimated
    cost across the batch so an eval matrix can be observed as a unit.
    """
    from preloop.models.models.flow_execution import MATRIX_OVERRIDES_KEY

    executions = crud_flow_execution.get_by_batch(
        db,
        batch_id=batch_id,
        account_id=current_user.account_id,
        without_workspace=True,
    )
    if not executions:
        raise HTTPException(status_code=404, detail="Batch not found")

    # Projected before validation below, so each cell of a model matrix says
    # which model actually served it.
    _project_models_used(db, executions, account_id=current_user.account_id)
    _project_execution_runners(db, executions, resolve_pool_from_flow=True)

    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    items = []
    for execution in executions:
        cell = (execution.trigger_event_details or {}).get(MATRIX_OVERRIDES_KEY)
        item = schemas.BatchExecutionListItem.model_validate(execution)
        if not cost_visible:
            mask_execution_usage(item)
        item.flow_name = execution.flow.name if execution.flow else None
        item.matrix = (
            {
                "index": cell.get("index"),
                "agent_type": cell.get("agent_type"),
                "ai_model_id": cell.get("ai_model_id"),
            }
            if cell
            else None
        )
        items.append(item)

    # Present cells in matrix order (creation order is the fallback for rows
    # without a recorded index).
    items.sort(
        key=lambda i: (
            i.matrix["index"]
            if i.matrix and i.matrix.get("index") is not None
            else 1_000_000
        )
    )

    return schemas.BatchExecutionsResponse(
        batch_id=batch_id,
        flow_id=executions[0].flow_id,
        rollup=_execution_rollup(items, cost_visible=cost_visible),
        executions=items,
    )


def _execution_rollup(
    rows: Sequence[schemas.FlowExecutionListResponse], *, cost_visible: bool
) -> schemas.BatchRollup:
    """Count statuses and tool calls even when the caller cannot see spend.

    Args:
        rows: Batch cells or descendants, excluding the tree root.
        cost_visible: Whether the rollup may include usage.

    Returns:
        Status counts and reported subtotals. Empty subtrees have zero cost.
    """
    by_status: Dict[str, int] = {}
    for row in rows:
        by_status[row.status] = by_status.get(row.status, 0) + 1
    amounts = [row.estimated_cost for row in rows if row.estimated_cost is not None]
    return schemas.BatchRollup(
        total=len(rows),
        by_status=by_status,
        completed=sum(row.status in _TERMINAL_EXECUTION_STATUSES for row in rows),
        total_tool_calls=sum(row.tool_calls_count or 0 for row in rows),
        total_tokens=sum(row.total_tokens or 0 for row in rows)
        if cost_visible
        else None,
        total_estimated_cost=round(sum(amounts, 0.0), 4)
        if cost_visible and (not rows or amounts)
        else None,
    )


#: Most executions one tree read returns. The depth and fan-out caps
#: (``FLOW_DELEGATION_MAX_DEPTH``, ``FLOW_DELEGATION_MAX_CHILDREN``) already
#: bound a tree far below this, but they are settings and a read that trusts a
#: setting is a read with no bound at all. A tree at the cap is reported as
#: truncated rather than paginated: nobody reads the thousandth child.
EXECUTION_TREE_MAX_NODES = 1000


def _tree_node(
    execution: Any, *, label: Optional[str], cost_visible: bool
) -> schemas.ExecutionTreeNode:
    """Turn one execution row into a tree row."""
    node = schemas.ExecutionTreeNode.model_validate(execution)
    if not cost_visible:
        mask_execution_usage(node)
    node.flow_name = execution.flow.name if execution.flow else None
    node.label = label
    return node


def _label_from_trigger_details(details: Any) -> Optional[str]:
    """Read the delegation label out of an already loaded trigger payload.

    Only for the one execution the request names, which is read in full
    anyway. Every other row in the tree gets the same value projected by the
    query, because loading a webhook payload per row to find one string is
    not a trade worth making.
    """
    from preloop.models.models.flow_execution import DELEGATION_DETAILS_KEY

    if not isinstance(details, dict):
        return None
    delegation = details.get(DELEGATION_DETAILS_KEY)
    if not isinstance(delegation, dict):
        return None
    label = delegation.get("label")
    return str(label) if label else None


@router.get(
    "/flows/executions/{execution_id}/tree",
    response_model=schemas.ExecutionTreeResponse,
)
@require_permission("view_flows")
def read_execution_tree(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
):
    """List what one execution delegated, with a rollup over the subtree.

    The whole lineage is read in one indexed query (every descendant carries
    the root's id) and the subtree under the requested execution is walked
    from that in memory, so asking a child about its own children costs the
    same as asking the root. A run that delegated nothing answers with an
    empty list and a zeroed rollup rather than a 404: "nothing here" is the
    common case and the page renders it as an empty state.

    The rollup covers the descendants only. The requested execution's own
    cost and tokens come back on ``execution``, so the console can show "this
    run cost X, what it started cost Y" without adding the two numbers.
    """
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    scope = build_run_filter(db, current_user, as_of=None)
    if (
        scope.visible_flow_ids is not None
        and execution.flow_id not in scope.visible_flow_ids
    ):
        raise HTTPException(status_code=404, detail="Flow execution not found")
    root_execution_id = execution.root_execution_id or execution.id
    lineage = crud_flow_execution.get_lineage(
        db,
        root_execution_id=root_execution_id,
        account_id=current_user.account_id,
        limit=EXECUTION_TREE_MAX_NODES + 1,
        scope=scope,
    )
    truncated = len(lineage) > EXECUTION_TREE_MAX_NODES
    lineage = lineage[:EXECUTION_TREE_MAX_NODES]

    children_by_parent: Dict[uuid.UUID, List[Any]] = {}
    for row in lineage:
        parent_id = row.parent_execution_id
        if parent_id is None:
            continue
        children_by_parent.setdefault(parent_id, []).append(row)

    # Breadth first from the execution asked about, so a row's parent is
    # always earlier in the list than the row itself and the console can
    # build the tree in one pass. Bounded by the rows actually read.
    subtree: List[Any] = []
    frontier = [execution.id]
    visited = {execution.id}
    while frontier:
        next_frontier: List[uuid.UUID] = []
        for parent_id in frontier:
            for row in children_by_parent.get(parent_id, []):
                if row.id in visited:
                    continue
                visited.add(row.id)
                subtree.append(row)
                next_frontier.append(row.id)
        frontier = next_frontier

    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    nodes = [
        _tree_node(
            row, label=getattr(row, "delegation_label", None), cost_visible=cost_visible
        )
        for row in subtree
    ]
    anchor = _tree_node(
        execution,
        label=_label_from_trigger_details(execution.trigger_event_details),
        cost_visible=cost_visible,
    )
    references = (
        "parent_execution_id",
        "root_execution_id",
        "retry_of_execution_id",
        "park_resume_of",
        "resume_of",
    )
    outside = {
        ref
        for node in [anchor, *nodes]
        for field in references
        if (ref := getattr(node, field, None)) and ref not in visited
    }
    visible = visited | crud_flow_execution.visible_references(
        db, scope=scope, ids=outside
    )
    anchor_depth = anchor.delegation_depth
    for node in [anchor, *nodes]:
        for field in references:
            if getattr(node, field, None) and getattr(node, field) not in visible:
                setattr(node, field, None)
        if root_execution_id not in visible:
            node.delegation_depth = max(0, node.delegation_depth - anchor_depth)
    return schemas.ExecutionTreeResponse(
        execution_id=execution.id,
        root_execution_id=cast(uuid.UUID, root_execution_id)
        if root_execution_id in visible
        else anchor.id,
        execution=anchor,
        executions=nodes,
        rollup=_execution_rollup(nodes, cost_visible=cost_visible),
        truncated=truncated,
    )


def _scope_run_links(
    db: Session, user: models.User, item: schemas.FlowExecutionResponse
) -> None:
    """Mask legacy copies of links, including the upstream trigger snapshot."""
    navigation = item.continuation_navigation
    refs = {
        ref
        for ref in (
            item.root_execution_id,
            item.parent_execution_id,
            item.retry_of_execution_id,
            item.resume_execution_id,
            item.resume_of,
        )
        if ref is not None
    }
    if navigation:
        refs.update(row.id for row in navigation.follow_ups)
    if not refs:
        return
    scope = build_run_filter(db, user, as_of=None)
    visible = crud_flow_execution.visible_references(db, scope=scope, ids=refs)
    if visible == refs:
        return

    details = dict(item.trigger_event_details or {})
    if item.parent_execution_id and item.parent_execution_id not in visible:
        item.parent_execution_id = None
        details.pop("delegation", None)
        if details.get("source") == "flow_execution":
            details.pop("upstream", None)
            details.pop("payload", None)
    if item.root_execution_id and item.root_execution_id not in visible:
        item.root_execution_id = None
        item.delegation_depth = 0
        details.pop("delegation", None)
    if item.retry_of_execution_id not in visible:
        item.retry_of_execution_id = None
    if item.resume_execution_id not in visible:
        item.resume_execution_id = None
    if item.resume_of and item.resume_of not in visible:
        details.pop("_resume", None)
        item.resume_of = None
        item.resume_totals = None
        item.continuation_navigation = None
    elif navigation and any(row.id not in visible for row in navigation.follow_ups):
        item.resume_totals = None
        navigation.follow_ups = [
            row for row in navigation.follow_ups if row.id in visible
        ]
        navigation.follow_ups_truncated = False
        navigation.issue_url = navigation.pr_url = None
    if item.trigger_event_details is not None:
        item.trigger_event_details = details


@router.get(
    "/flows/executions/{execution_id}",
    response_model=CiExecutionResponse | schemas.FlowExecutionResponse,
)
@require_permission("view_flows", ci_action=CiAction.READ_EXECUTION)
def read_flow_execution(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
):
    """Get flow execution by ID."""
    if isinstance(current_user, CiAuthorizationContext):
        execution = _owned_ci_execution(
            db, current_user, execution_id, CiAction.READ_EXECUTION
        )
        from preloop.services.review_completion_evidence import execution_timings

        return CiExecutionResponse(
            **execution_projection(execution),
            timings=execution_timings(db, execution, current_user.account_id),
        )
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    # The gateway's recorded activity is authoritative for the outcome of a
    # governed call (succeeded/refused/failed and the refusal string), so it is
    # preferred over the parsed "detected" markers. Parsed rows whose tool was
    # not recorded by the gateway (for example an ungoverned MCP server) are
    # kept so the timeline does not lose calls. Matching is one recorded row
    # to one parsed marker (correlation_id, else timestamp proximity) so a
    # single recorded call does not drop the tool's whole parse history.
    activity_rows = crud_runtime_session_activity.list_tool_calls_for_flow_execution(
        db,
        account_id=current_user.account_id,
        flow_execution_id=execution.id,
    )
    if activity_rows:

        def _activity_log(row: Any) -> Dict[str, Any]:
            # Present the outcome with the same keys the parsed rows use, so
            # the console shows a refusal string where it already shows an
            # error, and never leaks the raw argument payload.
            succeeded = str(row.status or "").startswith("succ")
            entry: Dict[str, Any] = {
                "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                "tool_name": row.tool_name,
                "server_name": row.server_name,
                "status": row.status,
                "summary": row.summary,
                "result_summary": row.summary if succeeded else None,
                "error": row.summary
                if row.status in {"error", "failed", "refused", "declined", "blocked"}
                else None,
                "correlation_id": (row.metadata_ or {}).get("correlation_id"),
                "arguments_summary": (row.metadata_ or {}).get("arguments_summary"),
            }
            started_at = (row.metadata_ or {}).get("started_at")
            if started_at:
                entry["started_at"] = started_at
            return entry

        activity_logs = [_activity_log(row) for row in activity_rows]
        existing_logs: List[Any] = (
            execution.mcp_usage_logs
            if isinstance(execution.mcp_usage_logs, list)
            else []
        )
        parsed_logs = [log for log in existing_logs if isinstance(log, dict)]
        used_parsed: set[int] = set()
        for activity in activity_logs:
            match_index = _match_parsed_mcp_marker(activity, parsed_logs, used_parsed)
            if match_index is not None:
                used_parsed.add(match_index)
        leftover_parsed = [
            log for index, log in enumerate(parsed_logs) if index not in used_parsed
        ]
        leftover_other = [log for log in existing_logs if not isinstance(log, dict)]
        execution.mcp_usage_logs = sorted(
            activity_logs + leftover_parsed + leftover_other,
            key=lambda log: (
                (log.get("timestamp") if isinstance(log, dict) else "") or ""
            ),
        )

    # The model that ran this execution, from the same gateway usage the list
    # projects, so the detail page and the table never disagree.
    _project_models_used(db, [execution], account_id=current_user.account_id)
    _project_execution_runners(db, [execution], resolve_pool_from_flow=True)
    # Same for tool calls and cost: the page hydrates its strip from this row
    # before /metrics answers, and the number must not change under the user.
    project_execution_totals(db, [execution])
    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    project_resume_lineage(
        db, [execution], account_id=current_user.account_id, include_totals=cost_visible
    )
    from preloop.services.flow_continuation_navigation import (
        project_continuation_navigation,
    )

    project_continuation_navigation(db, execution, account_id=current_user.account_id)
    _project_execution_park(db, execution)
    # The page paints its title from this row before the flow itself loads.
    execution.flow_name = execution.flow.name if execution.flow else None
    from preloop.services.delivery_report_views import execution_pull_request

    execution.pull_request = execution_pull_request(
        db, account_id=current_user.account_id, execution=execution
    )
    execution.platform_review = _platform_review_with_links(db, execution)
    from preloop.services.native_review_recovery import recovery_options

    execution.native_review_recoverable, execution.paused_project_revision = (
        recovery_options(db, execution, current_user)
    )
    from preloop.services.execution_refinalize import refinalization_mark

    execution.refinalization = refinalization_mark(execution)
    # One usage query feeds both projections of the same request facts.
    request_facts = _execution_request_facts(
        db, execution, account_id=current_user.account_id
    )
    execution.upstream_route = _execution_upstream_route(
        db, execution, account_id=current_user.account_id, requests=request_facts
    )
    execution.effective_requests = _execution_effective_requests(
        db, execution, account_id=current_user.account_id, requests=request_facts
    )
    from preloop.services.flow_webhook_admission import forwarded_ci_events

    execution.forwarded_ci_events = forwarded_ci_events(
        db, execution_id=execution.id, account_id=current_user.account_id
    )

    # Keep the ordinary detail read unchanged when there are no links to mask.
    navigation = getattr(execution, "continuation_navigation", None)
    linked = any(
        isinstance(value, uuid.UUID)
        for value in (
            execution.parent_execution_id,
            execution.root_execution_id,
            execution.retry_of_execution_id,
            execution.resume_execution_id,
            execution.resume_of,
        )
    ) or (isinstance(navigation, dict) and navigation.get("follow_ups"))
    if cost_visible and not linked:
        return execution
    item = schemas.FlowExecutionResponse.model_validate(execution)
    if linked:
        _scope_run_links(db, current_user, item)
    if not cost_visible:
        mask_execution_usage(item)
    return item


#: Marks "not fetched yet" apart from a fetch that failed (None).
_UNFETCHED: Any = object()


def _execution_request_facts(
    db: Session, execution: Any, *, account_id: Any
) -> Optional[List[Dict[str, Any]]]:
    """Load the execution's recorded request facts, or None when that fails.

    Args:
        db: Database session.
        execution: Execution already authorized for ``account_id``.
        account_id: Caller's account, enforced again by the query.

    Returns:
        Request facts in completion order, or None when the read failed.
    """
    try:
        return crud_api_usage.review_request_facts(
            db, execution_id=execution.id, account_id=account_id
        )
    except Exception:  # noqa: BLE001 - a missing summary must not fail the read
        import logging

        logging.getLogger(__name__).warning(
            "Request facts read failed for %s", execution.id
        )
        db.rollback()
        return None


def _execution_effective_requests(
    db: Session,
    execution: Any,
    *,
    account_id: Any,
    requests: Any = _UNFETCHED,
) -> Optional[List[Dict[str, Any]]]:
    """What this execution's recorded model requests sent to the provider.

    Lets the owning account check, for example, that a configured reasoning
    effort reached the provider.

    Args:
        db: Database session.
        execution: Execution already authorized for ``account_id``.
        account_id: Caller's account, enforced again by the query.
        requests: Request facts already loaded for this execution; loaded
            here when omitted. None means the load failed.

    Returns:
        Grouped effective controls, or None when no request was recorded.
    """
    from preloop.services.review_completion_evidence import (
        effective_requests_projection,
    )

    if requests is _UNFETCHED:
        requests = _execution_request_facts(db, execution, account_id=account_id)
    if requests is None:
        return None
    return effective_requests_projection(requests) or None


def _execution_upstream_route(
    db: Session,
    execution: Any,
    *,
    account_id: Any,
    requests: Any = _UNFETCHED,
) -> Optional[Dict[str, Any]]:
    """Summarise the OpenRouter upstream providers an execution used.

    Args:
        db: Database session.
        execution: Execution already authorized for ``account_id``.
        account_id: Caller's account, enforced again by the query.
        requests: Request facts already loaded for this execution; loaded
            here when omitted. None means the load failed.

    Returns:
        The route summary, or None when no upstream provider was recorded.
    """
    from preloop.services.review_completion_evidence import upstream_route_summary

    if requests is _UNFETCHED:
        requests = _execution_request_facts(db, execution, account_id=account_id)
    if requests is None:
        return None
    summary = upstream_route_summary(execution, requests)
    return summary if summary["upstream_providers"] else None


def _parse_mcp_log_timestamp(value: Any) -> Optional[datetime]:
    """Parse a timeline timestamp from an ISO string or datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


# Slack around a call's [started_at, timestamp] interval. Parsed markers
# are stamped at call start and gateway rows at call end, so a fixed window
# around the row timestamp misses any call longer than the window.
_MCP_USAGE_MATCH_WINDOW_SECONDS = 5.0


def _match_parsed_mcp_marker(
    activity: Dict[str, Any],
    parsed_logs: List[Dict[str, Any]],
    used: set[int],
) -> Optional[int]:
    """Return the index of one parsed marker matching a recorded activity.

    Prefers correlation_id when both sides carry it; otherwise matches the
    same client-visible tool_name when the marker falls inside
    ``[started_at - slack, timestamp + slack]``. Rows without ``started_at``
    use the row timestamp for both ends. Nearest marker wins, one to one.

    Args:
        activity: Recorded gateway usage row projected for the timeline.
        parsed_logs: Parsed "detected" markers from the agent log.
        used: Indices already matched to another recorded row.

    Returns:
        Index into ``parsed_logs`` to retire, or None if no marker matches.
    """
    corr = activity.get("correlation_id")
    if corr:
        for index, parsed in enumerate(parsed_logs):
            if index in used:
                continue
            if parsed.get("correlation_id") == corr:
                return index

    act_tool = activity.get("tool_name")
    if not act_tool:
        return None
    act_end = _parse_mcp_log_timestamp(activity.get("timestamp"))
    act_start = _parse_mcp_log_timestamp(activity.get("started_at")) or act_end
    if act_end is None:
        act_end = act_start
    best_index: Optional[int] = None
    best_delta: Optional[float] = None
    for index, parsed in enumerate(parsed_logs):
        if index in used:
            continue
        if parsed.get("tool_name") != act_tool:
            continue
        parsed_ts = _parse_mcp_log_timestamp(parsed.get("timestamp"))
        if act_end is None or parsed_ts is None:
            # Same tool name without usable timestamps: retire the first
            # unmatched marker so one recorded call still maps to one parse.
            if best_index is None:
                return index
            continue
        if act_start is not None and act_end is not None and act_start > act_end:
            act_start, act_end = act_end, act_start
        window_start = act_start - timedelta(seconds=_MCP_USAGE_MATCH_WINDOW_SECONDS)
        window_end = act_end + timedelta(seconds=_MCP_USAGE_MATCH_WINDOW_SECONDS)
        if parsed_ts < window_start or parsed_ts > window_end:
            continue
        if parsed_ts < act_start:
            delta = (act_start - parsed_ts).total_seconds()
        elif parsed_ts > act_end:
            delta = (parsed_ts - act_end).total_seconds()
        else:
            delta = 0.0
        if best_delta is None or delta < best_delta:
            best_index = index
            best_delta = delta
    return best_index


def _project_execution_park(db: Session, execution: Any) -> None:
    """Attach why a parked execution is waiting, and until when.

    Read-time projection: the park columns on the execution say which request
    it is blocked on, and the request says who is being waited on and what was
    asked. The console renders "waiting for <who> since <when>, expires
    <when>" from this without knowing how approvals are stored.
    """
    import logging

    from preloop.models.schemas.flow_execution import ExecutionPark
    from preloop.services.approval_park import WAITING_FOR_HUMAN

    execution.park = None
    if str(getattr(execution, "status", "")) != WAITING_FOR_HUMAN:
        return
    request_id = getattr(execution, "park_request_id", None)
    if request_id is None:
        return
    waiting_for = None
    tool_name = None
    question = None
    try:
        from preloop.models.models.approval_request import ApprovalRequest

        request = db.get(ApprovalRequest, request_id)
        if request is not None:
            tool_name = getattr(request, "tool_name", None)
            tool_args = getattr(request, "tool_args", None) or {}
            if isinstance(tool_args, dict):
                question = tool_args.get("question") or tool_args.get("reason")
            workflow = getattr(request, "approval_workflow", None)
            waiting_for = getattr(workflow, "name", None)
    except Exception:
        logging.getLogger(__name__).debug(
            "Could not load the approval behind a parked execution", exc_info=True
        )
    execution.park = ExecutionPark(
        request_id=request_id,
        since=getattr(execution, "parked_at", None),
        expires_at=getattr(execution, "park_expires_at", None),
        waiting_for=waiting_for,
        tool_name=tool_name,
        question=str(question)[:2000] if question else None,
    )


@router.get(
    "/flows/executions/{execution_id}/continuation", response_model=ContinuationPreview
)
@require_permission("view_flows")
def preview_execution_continuation(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    pr_url: str | None = None,
    branch: str | None = None,
    current_user: User = Depends(get_current_active_user),
) -> ContinuationPreview:
    """Inspect one publication without enabling repairs or holding DB during I/O."""
    account_id = current_user.account_id
    crud_flow_feedback.release_read(db)
    try:
        return preview_continuation(
            account_id, execution_id, pr_url=pr_url, branch=branch
        )
    except ContinuationAdoptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post(
    "/flows/executions/{execution_id}/continuation",
    response_model=ContinuationAdoptResponse,
)
@require_permission("execute_flows")
def adopt_execution_continuation(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    request: ContinuationAdoptRequest,
    current_user: User = Depends(get_current_active_user),
) -> ContinuationAdoptResponse:
    """Explicitly subscribe one previously published PR to bounded repairs."""
    ensure_permission_in_oss(db, current_user, "execute_flows")
    account_id = current_user.account_id
    crud_flow_feedback.release_read(db)
    try:
        return adopt_continuation(account_id, execution_id, request)
    except ContinuationAdoptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/flows/executions/{execution_id}/result-export", status_code=201)
@require_permission("view_flows")
def grant_execution_result_export(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    payload: CiResultExportCreate,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Current human owner consents to one reviewed, expiring result export."""
    from preloop.services.ci_result_export import grant_result_export
    from preloop.tools.utils import run_async

    try:
        return run_async(
            grant_result_export(
                db, actor=current_user, execution_id=execution_id, payload=payload
            )
        )
    except FlowHaltActiveError:
        raise _halted_response() from None
    except (LookupError, PermissionError, ValueError, CiReviewUnavailableError) as exc:
        _result_export_error(exc)


@router.delete(
    "/flows/executions/{execution_id}/result-export/{grant_id}", status_code=204
)
@require_permission("view_flows")
def revoke_execution_result_export(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    grant_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Response:
    """Revoke explicit consent without changing historical execution ownership."""
    from preloop.models.crud.ci_result_export import revoke_consent

    try:
        revoke_consent(
            db, actor=current_user, execution_id=execution_id, grant_id=grant_id
        )
    except (LookupError, PermissionError, ValueError) as exc:
        _result_export_error(exc)
    return Response(status_code=204)


@router.get("/flows/executions/{execution_id}/result-export/{grant_id}")
@require_permission("view_flows", ci_action=CiAction.READ_RESULT_EXPORT)
def get_execution_result_export(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    grant_id: uuid.UUID,
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Export only under the exact explicit grant, current identity and revisions."""
    from preloop.services.ci_result_export import export_result
    from preloop.tools.utils import run_async

    if not isinstance(current_user, CiAuthorizationContext):
        raise HTTPException(403, "Result export requires the granted CI principal")
    try:
        return run_async(
            export_result(
                db, context=current_user, execution_id=execution_id, grant_id=grant_id
            )
        )
    except FlowHaltActiveError:
        raise _halted_response() from None
    except (LookupError, PermissionError, ValueError, CiReviewUnavailableError) as exc:
        _result_export_error(exc)


@router.post(
    "/flows/executions/{execution_id}/cleanup",
    responses={
        403: {"description": "A signed-in primary account owner is required."},
        404: {"description": "Execution not found in this account."},
        409: {
            "description": "Execution is unfinished, protected, shared, awaiting publication or already cleaned."
        },
        412: {
            "description": "The selection changed or the confirmation expired. Preview again."
        },
    },
)
def cleanup_flow_execution(
    execution_id: uuid.UUID,
    body: ExecutionCleanupRequest,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Preview with {}, then confirm the same selection as the signed-in owner."""
    try:
        result = execution_cleanup.cleanup(
            db, current_user, execution_id, body.confirmation
        )
        if body.confirmation is not None:
            db.commit()
        return result
    except PermissionError:
        raise HTTPException(403, "Sign in as the account owner") from None
    except LookupError:
        raise HTTPException(404, "Flow execution not found") from None
    except execution_cleanup.BlockedError as exc:
        raise HTTPException(409, str(exc)) from None
    except execution_cleanup.StaleError:
        raise HTTPException(
            412, "Selection changed or expired. Preview again."
        ) from None
    finally:
        db.rollback()


@router.post(
    "/flows/executions/{execution_id}/refinalize",
    responses={
        403: {"description": "A human account owner or administrator is required."},
        404: {"description": "Execution not found in this account."},
        409: {"description": "Stored finalization gate failed; detail.gates names it."},
        412: {"description": "Missing or stale preview digest; preview again."},
    },
)
def refinalize_flow_execution(
    execution_id: uuid.UUID,
    body: RefinalizeRequest = Body(default=RefinalizeRequest()),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Preview or re-finalize a saved review as a human owner or administrator.

    Runs no inference. Apply requires expected_digest from a qualifying preview.
    Gates and publication authorization are recomputed; the original usage is
    preserved. A repeated apply returns already_refinalized without writing.
    """
    from preloop.services.execution_refinalize import (
        RefinalizePreconditionFailedError,
        RefinalizeRefusedError,
        refinalize_execution,
    )
    from preloop.tools.utils import run_async

    try:
        return run_async(
            refinalize_execution(
                db,
                actor=current_user,
                execution_id=execution_id,
                dry_run=body.dry_run,
                expected_digest=body.expected_digest,
            )
        )
    except PermissionError:
        raise HTTPException(
            403, "Re-finalization requires a human owner or administrator"
        ) from None
    except LookupError:
        raise HTTPException(404, "Flow execution not found") from None
    except RefinalizePreconditionFailedError as error:
        raise HTTPException(
            412, {"code": "refinalize_precondition_failed", "message": str(error)}
        ) from None
    except RefinalizeRefusedError as error:
        raise HTTPException(
            409, {"code": "refinalize_refused", "gates": str(error)}
        ) from None


@router.post(
    "/flows/executions/{execution_id}/platform-review",
    responses={
        404: {"description": "No such execution for this caller."},
        400: {
            "description": (
                "A precondition value is malformed or the body names an "
                "unknown member. ``detail.code`` is "
                "``review_precondition_malformed`` and ``detail.precondition`` "
                "names the member."
            )
        },
        409: {
            "description": (
                "Nothing can be published for this execution: the flow has "
                "not opted in, the execution has not finished, or it has no "
                "review binding. ``detail.code`` names which."
            )
        },
        412: {
            "description": (
                "A caller precondition does not hold; nothing was posted. "
                "``detail.code`` is ``review_precondition_failed``; "
                "``detail.precondition``, ``detail.expected`` and "
                "``detail.current`` describe the first failure and "
                "``detail.failed`` lists every one."
            )
        },
    },
)
@require_permission("edit_flows", ci_action=CiAction.PUBLISH_REVIEW)
def publish_execution_platform_review(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    body: Any = Body(
        default=None,
        description=(
            "Optional preconditions, each optional: expected_head_sha, "
            "expected_base_sha (full commit SHAs), expected_result_sha256 "
            "(64 hex characters, as on GET .../result), "
            "expected_flow_revision (positive integer) and "
            "expected_evidence (captured or complete; can only tighten the "
            "flow setting)."
        ),
        examples=[
            {
                "expected_head_sha": "0" * 40,
                "expected_result_sha256": "0" * 64,
                "expected_flow_revision": 3,
            }
        ],
    ),
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Publish, or publish again, a finished review without running the model.

    Posts the stored, validated result of a finished read-only review as a
    pull request review and commit status on the commit the execution
    reviewed. The target comes from the execution's own binding; the request
    cannot name a repository, pull request or commit. An execution started
    by a GitHub pull request event is published the same way, and the caller
    still cannot name the target.

    This is the only way a flow in ``manual`` platform review mode posts; a
    flow in ``automatic`` mode also posts when the execution finishes.

    The optional body carries preconditions. Each supplied one is checked
    before anything is posted, again after the flow and result are re-read
    for posting, and, for the commit SHAs, against the live pull request
    before the first write:

    - ``expected_head_sha``: the execution's bound head and the live head.
    - ``expected_base_sha``: the bound base (when the binding has one) and
      the live base.
    - ``expected_result_sha256``: ``result_sha256`` of the stored result, as
      returned by ``GET /flows/executions/{id}/result``.
    - ``expected_flow_revision``: the flow's current configuration revision.
    - ``expected_evidence``: ``captured`` or ``complete``. The stored tool
      evidence must meet that level. It can require more than the flow's
      ``platform_review.evidence``; it never lowers a stricter flow setting.

    A failed precondition returns 412, posts nothing and records nothing as
    posted; the call can be repeated with corrected values. While the last
    gateway request can still be recording (a short window after the run
    finishes) and the flow or the caller requires captured or complete
    evidence, the call returns 409 ``evidence_pending`` and posts nothing.
    A run whose project is outside ``platform_review.project_ids`` answers
    409 ``project_not_in_posting_scope`` and posts nothing.

    The call is idempotent. A review or status that was already posted for
    the execution is not posted again; the response is the current
    ``platform_review`` record. Use it after a posting failure, or when a run
    finished while posting was unavailable.

    Allowed for an account user who may edit flows, and for the execution's
    own restricted CI identity when it holds ``execution:review:publish``.
    """
    from preloop.services.platform_review import (
        OUT_OF_SCOPE_REASON,
        PlatformReviewRefusedError,
        PreconditionFailedError,
        PreconditionMalformedError,
        parse_preconditions,
        publish_platform_review,
    )
    from preloop.tools.utils import run_async

    if isinstance(current_user, CiAuthorizationContext):
        execution = _owned_ci_execution(
            db, current_user, execution_id, CiAction.PUBLISH_REVIEW
        )
        account_id = current_user.account_id
        execution_id = execution.id
    else:
        ensure_permission_in_oss(db, current_user, "edit_flows")
        account_id = current_user.account_id
    try:
        preconditions = parse_preconditions(body)
    except PreconditionMalformedError as exc:
        raise HTTPException(
            400,
            detail={
                "code": "review_precondition_malformed",
                "message": str(exc),
                "precondition": exc.field,
            },
        ) from None
    try:
        projection = run_async(
            publish_platform_review(
                db,
                account_id=account_id,
                execution_id=execution_id,
                explicit=True,
                preconditions=preconditions,
                actor_user_id=None
                if isinstance(current_user, CiAuthorizationContext)
                else current_user.id,
            )
        )
    except LookupError:
        raise HTTPException(404, "Flow execution not found") from None
    except PreconditionFailedError as exc:
        first = exc.failures[0]
        raise HTTPException(
            412,
            detail={
                "code": "review_precondition_failed",
                "message": (
                    "Nothing was posted: "
                    + ", ".join(item["precondition"] for item in exc.failures)
                    + " did not match"
                ),
                "precondition": first["precondition"],
                "expected": first["expected"],
                "current": first["current"],
                "failed": exc.failures,
            },
        ) from None
    except PlatformReviewRefusedError as exc:
        raise HTTPException(
            exc.status_code,
            detail={
                "code": exc.reason,
                "message": (
                    "Nothing can be published for this execution: its project "
                    "is not in the flow's posting scope "
                    "(platform_review.project_ids)"
                    if exc.reason == OUT_OF_SCOPE_REASON
                    else "Nothing can be published for this execution"
                ),
            },
        ) from None
    return {"execution_id": str(execution_id), "platform_review": projection}


def _result_export_error(exc: Exception) -> NoReturn:
    """Keep provider details and source contents out of denial responses."""
    status = (
        503
        if isinstance(exc, CiReviewUnavailableError)
        else (404 if isinstance(exc, LookupError) else 403)
    )
    raise HTTPException(status, "Result export unavailable") from None


@router.get("/flows/executions/{execution_id}/tool-evidence")
@require_permission("view_flows", ci_action=CiAction.READ_EVIDENCE)
def get_execution_tool_evidence(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=10),
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Read bounded tool-only evidence; never grant general execution-log access.

    A page holds at most 10 records and at most 8 MiB of encoded records; the
    first record is always returned. When the byte budget cuts a page short,
    ``has_more`` is true and ``next_skip`` gives the offset of the next page.

    Each stored document includes ``redaction_ruleset``, the text-redaction
    rules that produced it. An observation whose text matched a rule also
    includes ``redactions``: ``{"rule": "<category>", "count": <n>}`` entries.
    The category is a fixed name, not the matched text and not a hash of it.
    Documents stored before these fields existed omit them and are not rewritten.
    """
    from preloop.models.crud.execution_tool_evidence import (
        callback_diagnostics,
        evidence_page,
    )

    if isinstance(current_user, CiAuthorizationContext):
        execution = _owned_ci_execution(
            db, current_user, execution_id, CiAction.READ_EVIDENCE
        )
    else:
        execution = crud_flow_execution.get_without_workspace(
            db=db, id=execution_id, account_id=current_user.account_id
        )
        if execution is None:
            raise HTTPException(404, "Flow execution not found")
    result = {
        "execution_id": str(execution.id),
        "status": execution.status,
        "result_available": execution.result is not None,
        **evidence_page(db, execution=execution, skip=skip, limit=limit),
    }
    from preloop.services.execution_tool_evidence import digest

    result["captured_result_sha256"] = (
        digest(public_ci_result(execution.result))
        if execution.result is not None
        else None
    )
    if isinstance(current_user, CiAuthorizationContext):
        result["binding"] = execution_projection(execution)
        result["terminal_deliveries"] = callback_diagnostics(
            db, execution=execution, principal_id=current_user.principal_id
        )
    return result


@router.get(
    "/flows/executions/{execution_id}/result",
    response_model=CiExecutionResultResponse | Dict[str, Any],
    responses={
        404: {
            "description": (
                "The execution does not exist for this caller, or it finished "
                "without reporting a result artifact."
            )
        },
        409: {
            "description": (
                "The execution is running or result capture is still pending. ``detail.code`` is "
                "``result_pending`` and ``detail.status`` is the current status."
            )
        },
    },
)
@require_permission("view_flows", ci_action=CiAction.READ_RESULT)
def get_flow_execution_result(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Get the structured result artifact reported by a flow execution.

    Eval/observe flows write ``/workspace/result.json`` as their final
    report; the runner captures it as a first-class execution artifact.

    Status codes tell the three empty cases apart:

    - 404 ``Flow execution not found``: no such execution for this caller.
    - 409 with ``detail.code == "result_pending"``: the execution exists but
      has not reached a terminal status or capture is still pending, so no result is final yet, even
      when a checkpoint (for example of a parked run) is stored. Retry
      after the execution finishes; ``detail.status`` is its current status.
    - 404 ``Flow execution did not report a result artifact``: the execution
      is terminal, capture has settled, and no artifact was reported.
      Controller-only metadata is not a captured result.

    The result is persisted and capture settled before the durable
    ``flow.execution.finished`` event is delivered, so a caller notified of completion
    never receives 409 for that execution.

    ``partial`` is true when the run was stopped by a turn, token or cost
    ceiling, the tool loop detector, its time limit or a person. ``result`` is
    then the last document the agent wrote before the stop, not a final one.

    ``evidence`` is the persisted receipt when one is bound, else derived
    from the same evidence record the download serves: bounded,
    account-scoped, no decrypt. Availability is not integrity proof; download
    ``GET .../evidence`` to verify digest.

    A restricted CI credential (``execution:result:read``) reads only its own
    execution and gets the correlation fields of the status projection,
    including ``startup_receipt``, plus ``partial``, ``result`` (the captured document
    without controller-private members), ``result_sha256`` (SHA-256 of that
    ``result`` in canonical form: keys sorted, separators ``,`` and ``:``,
    UTF-8 without ASCII escapes; the value the platform-review publish call
    accepts as ``expected_result_sha256``), ``result_withheld_paths`` (JSON
    Pointers of any withheld members; empty means ``result`` is the complete
    captured document) and ``schema_validation`` (``valid``, ``error_count``
    and ``errors``; messages are omitted when a member was withheld).
    """
    from preloop.services.review_completion_evidence import (
        result_availability,
        result_is_partial,
        result_sha256,
    )

    if isinstance(current_user, CiAuthorizationContext):
        execution = _owned_ci_execution(
            db, current_user, execution_id, CiAction.READ_RESULT
        )
        if result_availability(execution) != "available" or not _is_terminal(execution):
            _raise_result_missing(execution)
        withheld = ci_result_withheld_paths(execution.result)
        from preloop.services.review_completion_evidence import (
            completion_projection,
            execution_timings,
        )

        counts = _tool_evidence_summary(db, execution)
        projection = execution_projection(
            execution, evidence=counts, with_evidence=True
        )
        return {
            "execution_id": str(execution.id),
            **projection,
            "result": public_ci_result(execution.result),
            "partial": result_is_partial(execution),
            "timings": execution_timings(db, execution, current_user.account_id),
            "completion": completion_projection(
                execution, publication=projection.get("platform_review")
            ),
            # Pointers of members withheld as controller-private; empty means
            # the projected document is the complete captured document.
            "result_withheld_paths": withheld,
            "result_sha256": result_sha256(execution.result),
            "schema_validation": _ci_schema_validation(
                execution, messages=not withheld
            ),
            "tool_evidence": counts,
        }
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    if result_availability(execution) != "available" or not _is_terminal(execution):
        _raise_result_missing(execution)
    from preloop.services.read_only_review import public_startup_receipt

    startup = public_startup_receipt(execution) or {}
    counts = _tool_evidence_summary(db, execution)
    return {
        "diff_unavailable_reason": startup.get("diff_unavailable_reason"),
        "execution_id": str(execution.id),
        "status": execution.status,
        "result": execution.result
        if work_selection.holds_permission(db, current_user, "view_cost")
        else without_result_usage(execution.result),
        # Digest of the restricted projection of ``result`` (members a CI
        # identity would not see are excluded), the value the publish call
        # compares ``expected_result_sha256`` with.
        "result_sha256": result_sha256(execution.result),
        "evidence": evidence_status(
            db, account_id=current_user.account_id, execution=execution
        ),
        # Capture-time check against the flow result schema (#868); null
        # when the flow sets none.
        "schema_validation": _public_schema_validation(execution),
        # The run was stopped by a ceiling, a loop, its time limit or a person,
        # and this is the last result the agent had written by then.
        "partial": result_is_partial(execution),
        # What Preloop posted on the pull request; null without the opt-in.
        "platform_review": _platform_review_of(
            db, execution, evidence=counts, with_evidence=True
        ),
        "tool_evidence": counts,
    }


def _tool_evidence_summary(db: Session, execution: Any) -> Dict[str, Any]:
    """Tool-evidence counts for one execution. No values, paths or text."""
    from preloop.services.platform_review import stored_tool_evidence

    return stored_tool_evidence(db, execution)


def _platform_review_of(
    db: Session,
    execution: Any,
    *,
    evidence: Optional[Dict[str, Any]] = None,
    with_evidence: bool = False,
) -> Optional[Dict[str, Any]]:
    """The posted-review record of an execution, or None."""
    from preloop.services.platform_review import platform_review_projection

    return platform_review_projection(
        db, execution, evidence=evidence, with_evidence=with_evidence
    )


def _github_web_base(tracker_url: Any) -> Optional[str]:
    """Browser base URL of a GitHub host, from a tracker's API URL.

    ``None`` and ``https://api.github.com`` are github.com; a GitHub
    Enterprise Server API URL ending in ``/api/v3`` maps to its host.
    Anything that is not a plain http(s) URL yields None.
    """
    from urllib.parse import urlsplit

    if tracker_url is None or not str(tracker_url).strip():
        return "https://github.com"
    base = str(tracker_url).strip().rstrip("/")
    parsed = urlsplit(base)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        return None
    if parsed.hostname.lower() == "api.github.com":
        return "https://github.com"
    if base.endswith("/api/v3"):
        base = base[: -len("/api/v3")]
    return base


def _platform_review_with_links(
    db: Session, execution: Any
) -> Optional[Dict[str, Any]]:
    """The posted-review record with links for the console, or None.

    Read-only: links are derived from the execution's own
    ``ci_review_binding`` (repository, pull request, reviewed commit) and the
    recorded review id. Nothing is fetched from the provider.
    """
    record = _platform_review_of(db, execution, with_evidence=True)
    if record is None:
        return None
    links: Dict[str, Optional[str]] = {
        "pull_request_url": None,
        "review_url": None,
        "commit_url": None,
    }
    binding = getattr(execution, "ci_review_binding", None)
    if isinstance(binding, dict) and binding.get("tracker_type") == "github":
        base = _github_web_base(binding.get("tracker_url"))
        slug = binding.get("repository_slug")
        number = binding.get("pr_number")
        sha = record.get("head_sha") or binding.get("head_sha")
        if base and isinstance(slug, str) and slug.count("/") == 1:
            repo = f"{base}/{slug}"
            if isinstance(number, int) and not isinstance(number, bool):
                links["pull_request_url"] = f"{repo}/pull/{number}"
                review_id = record.get("review_id")
                if record.get("review") in ("posted", "incomplete") and review_id:
                    links["review_url"] = (
                        f"{repo}/pull/{number}#pullrequestreview-{review_id}"
                    )
            if isinstance(sha, str) and sha and record.get("commit_status"):
                links["commit_url"] = f"{repo}/commit/{sha}"
    return {**record, **links}


RESULT_PENDING_CODE = "result_pending"


def _is_terminal(execution: Any) -> bool:
    """Whether the execution reached a terminal status."""
    return (
        getattr(execution, "status", None)
        in CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES
    )


def _raise_result_missing(execution: Any) -> NoReturn:
    """Raise 409 while the execution can still report, else the stable 404.

    Args:
        execution: An execution the caller may read that has no result.

    Raises:
        HTTPException: 409 ``result_pending`` before a terminal status, 404
            once the execution finished without reporting a result.
    """
    from preloop.services.review_completion_evidence import result_availability

    status = getattr(execution, "status", None)
    if not _is_terminal(execution) or result_availability(execution) == "pending":
        raise HTTPException(
            status_code=409,
            detail={
                "code": RESULT_PENDING_CODE,
                "message": "Result capture has not settled"
                if _is_terminal(execution)
                else "Flow execution has not finished; no result yet",
                "status": status,
            },
        )
    raise HTTPException(
        status_code=404,
        detail="Flow execution did not report a result artifact",
    )


def _ci_schema_validation(
    execution: Any, *, messages: bool
) -> Optional[Dict[str, Any]]:
    """Schema outcome for a restricted CI caller.

    Validation messages can quote document values. They are returned only
    when nothing was withheld from the projected result, so a message never
    reveals a withheld member; error paths are always returned.

    Args:
        execution: Flow execution row.
        messages: Whether error messages may be included.

    Returns:
        ``{valid, error_count, errors[]}`` or None when no schema was checked.
    """
    outcome = _public_schema_validation(execution)
    if outcome is None or messages:
        return outcome
    return {
        **outcome,
        "errors": [
            {"path": error.get("path")}
            for error in outcome["errors"]
            if isinstance(error, dict)
        ],
    }


def _public_schema_validation(execution: Any) -> Optional[Dict[str, Any]]:
    """``{valid, errors[]}`` from the stored result schema outcome, or None."""
    stored = getattr(execution, "result_schema_validation", None)
    if not isinstance(stored, dict) or not isinstance(stored.get("valid"), bool):
        return None
    return {
        "valid": stored["valid"],
        "errors": list(stored.get("errors") or []),
        "error_count": int(stored.get("error_count") or 0),
    }


def _require_outcome_access(
    db: Session, user: models.User, flow_id: uuid.UUID, recorded: str | None
) -> None:
    """Apply current tracker scope even when the caller omitted a project filter."""
    from preloop.api.common import project_scope_denial

    if get_authorizer() is not None:
        flow = crud_flow.get(db, id=flow_id, account_id=user.account_id)
        if flow is None or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
            raise HTTPException(404, "Flow execution not found")
    if recorded is None:
        return
    try:
        project_id = uuid.UUID(recorded)
    except ValueError:
        raise HTTPException(404, "Flow execution not found") from None
    projects = crud.crud_project.get_accessible_for_user(
        db, account_id=str(user.account_id), project_ids=[str(project_id)]
    )
    if projects:
        project = projects[0]
        org = project.organization
        if not project_scope_denial(db, org.tracker, org, project):
            return
    raise HTTPException(404, "Flow execution not found")


@router.get("/flows/executions/{execution_id}/outcome", response_model=ExecutionOutcome)
@require_permission("view_flows")
def get_execution_outcome(
    execution_id: uuid.UUID,
    project_id: uuid.UUID | None = None,
    offset: int = Query(0, ge=0, le=1073741823),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Read runtime, validation and delivery facts for an owned execution.

    Pass project_id to restrict the read to that recorded project. Each
    configuration entry names a launch or runner selection and its historical
    definition revision. Follow next_offset for more selections. A confirmed
    review requires a provider publication record matching the execution and
    target. An artifact or successful run alone leaves delivery unconfirmed.
    """
    from preloop.models.crud import execution_outcome

    outcome = execution_outcome.read(
        db,
        execution_id=execution_id,
        account_id=current_user.account_id,
        project_id=project_id,
        offset=offset,
    )
    if outcome is None:
        raise HTTPException(404, "Flow execution not found")
    _require_outcome_access(
        db, current_user, outcome["flow_id"], outcome["work"]["project_id"]
    )
    return outcome


@router.get(
    "/flows/executions/{execution_id}/outcome/configurations/{revision}",
    response_model=ExecutionDefinitionPage,
)
@require_permission("view_flows")
def get_execution_definition(
    execution_id: uuid.UUID,
    revision: int,
    project_id: uuid.UUID | None = None,
    offset: int = Query(0, ge=0, le=1073741823),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Read up to 16 KiB of a selected, redacted definition as ASCII JSON.

    Concatenate definition_json pages using next_offset before parsing. Returns
    404 when the execution has no recorded selection of the requested revision.
    """
    from preloop.models.crud import execution_outcome

    page = execution_outcome.definition_page(
        db,
        execution_id=execution_id,
        account_id=current_user.account_id,
        project_id=project_id,
        revision=revision,
        offset=offset,
    )
    if page is None:
        raise HTTPException(404, "Execution configuration not found")
    _require_outcome_access(
        db, current_user, page.pop("flow_id"), page.pop("project_id")
    )
    return page


@router.get("/flows/executions/{execution_id}/routing-receipt")
@require_permission("view_flows")
def get_execution_routing_receipt(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Read routing facts for one run without fetching logs or transcripts."""
    from preloop.services.execution_routing_receipt import public_request

    account_id = current_user.account_id
    if not crud_flow_execution.get_for_attribution(
        db, ids=[execution_id], account_ids=[account_id]
    ):
        raise HTTPException(status_code=404, detail="Flow execution not found")
    totals, rows = crud_api_usage.execution_routing_page(
        db, account_id=account_id, execution_id=execution_id, skip=skip, limit=limit
    )
    end = skip + len(rows)
    return {
        **totals,
        "execution_id": execution_id,
        "requests": [public_request(row) for row in rows],
        "next_skip": end if rows and end < totals["total"] else None,
    }


@router.get("/flows/executions/{execution_id}/evidence-status")
@require_permission("view_flows")
def get_flow_execution_evidence_status(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Report evidence availability without downloading the pack.

    Status is one of ``available``, ``pending`` (the run has not ended, so
    no pack was captured yet), ``missing``, ``expired``, or ``failed``.
    Served from the persisted execution receipt when one is bound, else
    from the same evidence record the download serves (no decrypt either
    way), so a pack the download returns is never reported missing. Availability
    is not integrity proof. ``object_lock`` is always false: this API does
    not implement WORM retention and cannot verify a property of the storage
    layer beneath it. ``legal_hold`` is true while a hold covers the pack or
    its execution, which blocks payload expiry and purge inside Preloop.

    ``signature`` is the detached Ed25519 signature made when the pack was
    captured, with the payload it covers, or null for a pack captured before
    signing existed. ``preloop evidence verify`` checks it against the
    account's public key. ``signed`` is true when a signature is present.
    An available pack without one carries ``unsigned_reason``:
    ``legacy_transport`` for a pack stored on the execution row (captured
    before #2190, or kept there because the artifact store refused it),
    ``no_signature`` for an artifact that was never signed.
    """
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    return attach_evidence_signature(
        db,
        account_id=current_user.account_id,
        receipt=evidence_status(
            db, account_id=current_user.account_id, execution=execution
        ),
    )


@router.get("/flows/executions/{execution_id}/evidence")
@require_permission("view_flows")
def get_flow_execution_evidence(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Response:
    """Download the evidence pack captured for a flow execution.

    Audit-style flows write an evidence pack under ``/workspace/evidence``;
    the runner captures it as a tar.gz archive after the agent finishes.
    Durable artifacts are served after digest verification. Distinct
    outcomes: 404 missing, 410 expired, 409 failed. Legacy executions that
    only stored ``evidence_archive`` remain readable.
    """
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    archive, receipt = _load_verified_evidence(
        db, execution=execution, account_id=current_user.account_id
    )
    return Response(
        content=archive,
        media_type="application/gzip",
        headers=_evidence_download_headers(
            execution,
            receipt,
            filename=f"evidence-{execution.id}.tar.gz",
        ),
    )


def _evidence_download_headers(
    execution: Any,
    receipt: dict[str, Any],
    *,
    filename: str,
    member_path: str | None = None,
) -> dict[str, str]:
    """Integrity and signature headers shared by the pack and member reads.

    The full download is not written to the audit log. A member read uses the
    same headers and the same omission, so the two reads leave the same trail.
    """
    digest = receipt.get("sha256") or receipt.get("digest") or ""
    signature = receipt.get("signature") or {}
    safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
    headers = {
        "Content-Disposition": f'attachment; filename="{safe_name}"',
        "Cache-Control": "no-store",
        "X-Preloop-Evidence-Status": str(receipt.get("status") or "available"),
        "X-Preloop-Evidence-Kind": "evidence",
        "X-Preloop-Evidence-Integrity": (
            "verified" if receipt.get("integrity_verified") else "unverified"
        ),
        "X-Preloop-Evidence-Integrity-State": str(
            receipt.get("integrity")
            or integrity_state(
                verified=bool(receipt.get("integrity_verified")),
                error=receipt.get("error"),
            )
        ),
    }
    if digest:
        headers["X-Preloop-Evidence-SHA256"] = str(digest)
    if member_path:
        headers["X-Preloop-Evidence-Member"] = member_path
    if signature:
        headers["X-Preloop-Signature"] = str(signature.get("signature") or "")
        headers["X-Preloop-Signing-Key-Id"] = str(signature.get("key_id") or "")
        headers["X-Preloop-Signed-At"] = str(signature.get("signed_at") or "")
    return headers


def _load_verified_evidence(
    db: Session, *, execution: Any, account_id: Any
) -> tuple[bytes, dict[str, Any]]:
    """Decrypt and verify a pack, or raise the same HTTP errors as download."""
    try:
        archive, receipt = load_evidence(db, account_id=account_id, execution=execution)
    except EvidenceUnavailableError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return archive, attach_evidence_signature(
        db, account_id=account_id, receipt=receipt
    )


@router.get(
    "/flows/executions/{execution_id}/evidence/members",
    response_model=None,
    responses={
        200: {
            "description": (
                "JSON member list, or one member's bytes when path is set."
            ),
            "content": {
                "application/json": {"schema": {"type": "object"}},
                "text/markdown": {"schema": {"type": "string"}},
                "text/plain": {"schema": {"type": "string"}},
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                },
            },
            "headers": {
                "X-Preloop-Evidence-Integrity": {"schema": {"type": "string"}},
                "X-Preloop-Evidence-SHA256": {"schema": {"type": "string"}},
                "X-Preloop-Evidence-Member": {"schema": {"type": "string"}},
            },
        }
    },
)
@require_permission("view_flows")
def get_flow_execution_evidence_members(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    path: str | None = None,
) -> Dict[str, Any] | Response:
    """List a pack's manifest members, or return one member when ``path`` is set.

    Auth, decryption, digest verification and legal hold follow
    ``GET .../evidence``. Only a path that the manifest lists is readable.
    Absolute paths and ``..`` are refused. A member larger than 8 MiB is
    refused; download the pack for that file. Markdown, JSON and plain text
    are served with those content types.

    The full download is not audited. This read is not audited either.
    """
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    archive, receipt = _load_verified_evidence(
        db, execution=execution, account_id=current_user.account_id
    )
    try:
        if path is None:
            members = list_evidence_members(archive)
        else:
            body, meta = read_evidence_member(archive, path)
    except EvidenceMemberError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if path is None:
        return {
            "execution_id": str(execution.id),
            "status": receipt.get("status") or "available",
            "sha256": receipt.get("sha256") or receipt.get("digest"),
            "integrity": receipt.get("integrity"),
            "integrity_note": receipt.get("integrity_note"),
            "legal_hold": bool(receipt.get("legal_hold")),
            "members": members,
        }
    leaf = meta["path"].rsplit("/", 1)[-1]
    return Response(
        content=body,
        media_type=meta["content_type"],
        headers=_evidence_download_headers(
            execution,
            receipt,
            filename=leaf or "member",
            member_path=meta["path"],
        ),
    )


@router.get(
    "/flows/executions/{execution_id}/workspace",
    responses={
        200: {
            "description": "Size-capped tar.gz of /workspace from this execution.",
            "content": {
                "application/gzip": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
@require_permission("view_flows")
def get_flow_execution_workspace(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Response:
    """Download the workspace snapshot captured for a flow execution.

    Every hosted run leaves a size-capped tar.gz of ``/workspace`` (``.git``
    included, so commits that were never pushed are in it) behind. Returns 404
    if the execution does not exist, if the workspace was too large to keep,
    or if the retention window has passed and the janitor reaped it.
    """
    execution = crud_flow_execution.get(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    if not execution.workspace_snapshot:
        raise HTTPException(
            status_code=404,
            detail="Flow execution has no captured workspace snapshot",
        )
    return Response(
        content=bytes(execution.workspace_snapshot),
        media_type="application/gzip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="workspace-{execution.id}.tar.gz"'
            )
        },
    )


def _log_payload(
    metadata: Dict[str, Any] | None, message: str | None
) -> Dict[str, Any]:
    """A persisted log row as the console reads it.

    A container line is stored with its text both as the row message and as
    ``line`` in the metadata. Sending both doubled every log line on the
    wire, so ``line`` is dropped when it repeats the message: readers take
    ``message`` when ``line`` is absent.
    """
    payload = {**(metadata or {}), "message": message}
    if "line" in payload and payload["line"] == message:
        del payload["line"]
    return payload


def _runtime_log_entry(execution: models.FlowExecution, line: str) -> Dict[str, Any]:
    """One line of a runtime, under the time and id the live feed gives it."""
    from preloop.agents.log_lines import log_line_id

    at = getattr(line, "at", None) or execution.start_time or execution.created_at
    log_id = log_line_id(execution.id, line)
    return {
        "execution_id": str(execution.id),
        **({"log_id": log_id} if log_id else {}),
        "timestamp": at.isoformat(),
        "type": "agent_log_line",
        "payload": {"line": line.rstrip()},
    }


@router.get("/flows/executions/{execution_id}/logs")
@require_permission("view_flows")
async def get_flow_execution_logs(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    tail: int | None = None,
    skip: int = 0,
    limit: int | None = None,
    exclude_model_calls: bool = True,
) -> Dict[str, Any]:
    """Get execution logs from the live container or from persisted database rows.

    For running container-backed executions, fetches logs directly from the
    Docker/Kubernetes container. Runner-backed executions (lease references
    such as ``runner:{runner_id}:{execution_id}``) always return persisted
    database logs, even while they are still running, because their output
    arrives over the runner WebSocket rather than a container log stream.
    For finished executions, returns persisted logs from the database.

    Args:
        execution_id: ID of the execution
        tail: Number of recent log lines to retrieve, or None for all logs
        skip: Number of logs to skip (for pagination)
        limit: Number of logs to return (for pagination)
        exclude_model_calls: Leave out ``model_gateway_call`` rows, the
            default. The gateway-events endpoint serves those. Pass ``false``
            to get them here as well, each with its whole request and
            response.

    Returns:
        Dictionary with:
        - logs: List of log lines
        - source: Where logs were fetched from ("container" or "database")
        - has_more: Boolean indicating if there are more logs (if paginated)
    """
    from preloop.agents import create_agent_executor

    # Verify execution exists and user has access
    execution = await run_db_off_loop(
        lambda: crud_flow_execution.get_without_workspace(
            db=db, id=execution_id, account_id=current_user.account_id
        )
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    # Check if execution is running
    is_running = execution.status in ["RUNNING", "STARTING", "INITIALIZING", "PENDING"]

    # Runner-backed executions carry a lease reference
    # (``runner:{runner_id}:{execution_id}`` or
    # ``runner:queued:{pool}:{execution_id}``), not a container or Job name.
    # Their output arrives over the runner WebSocket into flow_execution_log,
    # so the container path would only build an invalid Kubernetes selector
    # (HTTP 400) and return an empty list that hides the database logs.
    session_reference = execution.agent_session_reference
    runner_backed = bool(
        session_reference
        and (
            runner_id_from_session_reference(session_reference) is not None
            or pool_from_session_reference(session_reference) is not None
        )
    )

    if session_reference and session_reference.startswith("control:"):
        from preloop.agents.agent_control import AgentControlExecutor

        agent = AgentControlExecutor(
            "claude_code",
            {},
            db=db,
            account_id=current_user.account_id,
            execution=execution,
        )
        lines = await agent.get_logs(session_reference)
        page_size = limit if limit is not None else (tail if tail is not None else 5000)
        if tail is not None:
            end = max(0, len(lines) - max(0, skip))
            start = max(0, end - max(0, page_size))
            selected = lines[start:end]
            has_more = start > 0
        else:
            start = max(0, skip)
            selected = lines[start : start + max(0, page_size)]
            has_more = len(lines) > start + len(selected)
        return {
            "logs": [_runtime_log_entry(execution, line) for line in selected],
            "source": "agent_control",
            "has_more": has_more,
        }

    if is_running and session_reference and not runner_backed:
        # Fetch logs directly from container
        agent = None
        try:
            # Get the flow to determine agent type
            flow = await run_db_off_loop(
                lambda: crud_flow.get(
                    db=db, id=execution.flow_id, account_id=current_user.account_id
                )
            )
            if not flow:
                raise HTTPException(status_code=404, detail="Flow not found")

            # Create the concrete agent executor so log retrieval uses the same
            # Docker/Kubernetes detection as execution startup and recovery.
            agent = create_agent_executor(
                flow.agent_type, {"agent_config": flow.agent_config or {}}
            )

            # Fetch logs from container
            container_logs = await agent.get_logs(
                execution.agent_session_reference, tail=tail
            )

            # Format logs as execution updates (matching the WebSocket format).
            # The live feed leaves blank lines out and so does this read.
            formatted_logs = [
                _runtime_log_entry(execution, log_line)
                for log_line in container_logs
                if log_line.strip()
            ]

            return {"logs": formatted_logs, "source": "container", "has_more": False}

        except Exception as e:
            import logging

            logger = logging.getLogger(__name__)
            logger.error(
                f"Failed to fetch container logs for execution {execution_id}: {type(e).__name__}"
            )
            # Fall back to database logs if container logs fail
        finally:
            # Always cleanup agent resources to avoid leaking connections
            if agent is not None:
                await agent.cleanup()

    def read_stored_logs() -> Dict[str, Any]:
        # For finished executions or if container logs failed, return database logs.
        # Prefer the normalized flow_execution_log table; fall back to legacy JSONB column.

        # If using pagination, default to ascending order
        # If neither tail nor limit is provided, use limit=5000 to prevent massive payloads
        actual_limit = (
            limit if limit is not None else (tail if tail is not None else 5000)
        )

        # Fetch one extra row to determine if there are more
        query_limit = actual_limit + 1 if actual_limit else None

        log_rows = crud_flow_execution_log.get_by_execution_id(
            db,
            execution_id,
            tail=query_limit
            if getattr(execution, "status", "") != "RUNNING" and tail is not None
            else (tail if getattr(execution, "status", "") == "RUNNING" else None),
            desc=tail is not None,  # If tail is used, query descending
            skip=skip,
            limit=query_limit if tail is None else None,
            exclude_log_types=[MODEL_GATEWAY_CALL_LOG_TYPE]
            if exclude_model_calls
            else None,
        )

        has_more = False
        if query_limit is not None and len(log_rows) > actual_limit:
            has_more = True
            if tail is not None:
                # If tail is used, the extra row is the oldest (at the start of the reversed list)
                log_rows = log_rows[1:]
            else:
                # If limit is used, the extra row is the newest (at the end of the list)
                log_rows = log_rows[:actual_limit]

        payloads = crud_gateway_call_body.hydrate(
            db, [row.metadata_ for row in log_rows]
        )
        if log_rows:
            # DB returns logs chronologically (oldest first).
            # Crud layer already handles reversing if tail+desc was used.
            logs = [
                {
                    "execution_id": str(row.execution_id),
                    "log_id": str(row.id),
                    "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                    "type": row.log_type or "log",
                    "payload": _log_payload(payload, row.message),
                }
                for row, payload in zip(log_rows, payloads, strict=True)
            ]
        elif execution.execution_logs and isinstance(execution.execution_logs, list):
            # Legacy fallback for executions logged before the migration
            logs = execution.execution_logs
        else:
            logs = []
        if logs and not work_selection.holds_permission(db, current_user, "view_cost"):
            logs = [
                without_event_usage(entry) if isinstance(entry, dict) else entry
                for entry in logs
            ]
        return {"logs": logs, "source": "database", "has_more": has_more}

    return await run_db_off_loop(read_stored_logs)


# The row type the gateway writes for each model request of an execution.
MODEL_GATEWAY_CALL_LOG_TYPE = "model_gateway_call"

# Most model calls one transcript page carries with their payloads (#1208).
TRANSCRIPT_PAGE_LIMIT = 100


@router.get(
    "/flows/executions/{execution_id}/host-sessions",
    response_model=HostExecSessionsResponse,
)
@require_permission("view_flows")
def get_flow_execution_host_sessions(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> HostExecSessionsResponse:
    """Hook sessions and seat usage of a run on a host-exec profile.

    Args:
        execution_id: ID of the execution.

    Returns:
        Sessions observed by the runner's usage hook, their event counts,
        and the Copilot premium requests the CLI reported. None of it is
        gateway traffic.
    """
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    result = HostExecSessionsResponse.model_validate(
        summarize_host_exec_usage(
            db, account_id=current_user.account_id, execution_id=execution.id
        )
    )
    if not work_selection.holds_permission(db, current_user, "view_cost"):
        result.premium_requests = None
    return result


@router.get("/flows/executions/{execution_id}/gateway-events")
@require_permission("view_flows")
def get_flow_execution_gateway_events(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    tail: Annotated[int | None, Query(ge=1)] = None,
    metadata_only: bool = False,
    model_calls_only: bool = False,
    history: Annotated[
        Literal["full", "delta"],
        Query(
            description=(
                "`delta` is the transcript's page read: messages, tool entries "
                "and request tool results an older event on the page already "
                "carried are left out, the request keeps only its tool "
                "results, response bodies and stream events are dropped, and "
                f"`tail` is capped at {TRANSCRIPT_PAGE_LIMIT}. The event "
                "detail endpoint still returns the full payload."
            )
        ),
    ] = "full",
    history_window: Annotated[
        int | None,
        Query(
            ge=1,
            le=500,
            description=(
                "With `history=delta`, each event keeps at most its last N "
                "messages and tool entries."
            ),
        ),
    ] = None,
    before: Annotated[
        uuid.UUID | None,
        Query(
            description=(
                "Keyset cursor: return only rows older than the event with "
                "this id. Pass `pagination.next_cursor` from the previous page."
            )
        ),
    ] = None,
) -> Dict[str, Any]:
    """Get normalized model gateway events for a flow execution.

    Args:
        execution_id: ID of the execution.
        tail: Most recent rows to return (default 5000; with
            ``history=delta`` at most ``TRANSCRIPT_PAGE_LIMIT``).
        metadata_only: Drop the large payload fields (conversation preview,
            tools, result, stream events).
        model_calls_only: Return only ``model_gateway_call`` rows. Without it
            every log row of the execution is returned, including the agent
            log lines the logs endpoint already serves, and on a long run
            those crowd the model calls out of ``tail``.
        history: ``delta`` returns a bounded transcript page (#1208): on a
            long run every call replays the whole conversation, so a full
            read of every call is tens of megabytes of the same history.
        history_window: Per-event message window for ``history=delta``.
        before: Keyset cursor for older pages.

    Returns:
        ``logs`` (newest first), ``source``, ``has_more``: whether rows older
        than the returned ``tail`` exist, and ``pagination`` (``limit``,
        ``has_more``, ``next_cursor``, and ``total`` model calls when
        ``model_calls_only`` is set).
    """
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    delta = history == "delta" and not metadata_only
    actual_tail = tail if tail is not None else 5000
    if delta:
        actual_tail = min(actual_tail, TRANSCRIPT_PAGE_LIMIT)
    cursor = None
    if before is not None:
        anchor = crud_flow_execution_log.get_event_by_id(db, execution_id, before)
        if anchor is None or anchor.timestamp is None:
            raise HTTPException(
                status_code=404, detail="Gateway event not found in this execution"
            )
        cursor = (anchor.timestamp, anchor.id)
    log_types = [MODEL_GATEWAY_CALL_LOG_TYPE] if model_calls_only else None
    # One extra row answers has_more without a count query.
    rows = crud_flow_execution_log.get_by_execution_id(
        db,
        execution_id,
        tail=actual_tail + 1,
        desc=True,
        log_types=log_types,
        before=cursor,
    )
    has_more = len(rows) > actual_tail
    if has_more:
        # Rows come back oldest first, so the extra row is the first one.
        rows = rows[1:]

    payloads = [row.metadata_ or {} for row in rows]
    if not metadata_only:
        payloads = crud_gateway_call_body.hydrate(db, payloads)
    events = []
    # Newest first.
    for row, payload in reversed(list(zip(rows, payloads, strict=True))):
        if metadata_only:
            # Strip large payload objects for metadata-only response
            # Need to avoid mutating the original dict if it's tied to SQLAlchemy
            payload = payload.copy()
            payload.pop("conversation_preview", None)
            payload.pop("tools", None)
            payload.pop("result", None)
            payload.pop("stream_events", None)
            # The sanitized request and response bodies and the tool
            # activity are the bulk of a model call row. The timeline card
            # reads none of them; opening a call fetches the full row.
            payload.pop("request", None)
            payload.pop("response", None)
            payload.pop("tool_activity", None)
            payload.pop("body_ref", None)
        elif delta:
            # The transcript reads none of these; opening a call fetches
            # the full row.
            payload = {
                key: value
                for key, value in payload.items()
                if key not in ("response", "result", "stream_events")
            }
            if row.message:
                payload["message"] = row.message
        else:
            payload = {**payload, "message": row.message}

        events.append(
            {
                "id": str(row.id),
                "execution_id": str(row.execution_id),
                "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                "type": row.log_type or "log",
                "payload": payload,
            }
        )
    if delta:
        events = elide_replayed_history(events, window=history_window)
        events = reduce_requests_to_new_tool_results(events)
    if not work_selection.holds_permission(db, current_user, "view_cost"):
        events = [without_event_usage(event) for event in events]
    # `rows` is oldest first here: its first row is the oldest on the page,
    # the one to pass as `before` for the next one.
    pagination: Dict[str, Any] = {
        "limit": actual_tail,
        # Keyset only: present so the shape matches the session read's.
        "offset": None,
        "next_offset": None,
        "has_more": has_more,
        "next_cursor": str(rows[0].id) if has_more and rows else None,
    }
    if model_calls_only:
        pagination["total"] = crud_flow_execution_log.count_by_execution_id(
            db, execution_id, log_types=[MODEL_GATEWAY_CALL_LOG_TYPE]
        )
    return {
        "logs": events,
        "source": "database",
        "has_more": has_more,
        "pagination": pagination,
    }


@router.get("/flows/executions/{execution_id}/gateway-events/{event_id}")
@require_permission("view_flows")
def get_flow_execution_gateway_event(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    event_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Get a single normalized model gateway event."""
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    row = crud_flow_execution_log.get_event_by_id(db, execution_id, event_id)

    if not row:
        raise HTTPException(status_code=404, detail="Gateway event not found")

    event = {
        "id": str(row.id),
        "execution_id": str(row.execution_id),
        "timestamp": row.timestamp.isoformat() if row.timestamp else None,
        "type": row.log_type or "log",
        "payload": {
            **crud_gateway_call_body.hydrate(db, [row.metadata_ or {}])[0],
            "message": row.message,
        },
    }
    if not work_selection.holds_permission(db, current_user, "view_cost"):
        return without_event_usage(event)
    return event


@router.get("/flows/executions/{execution_id}/metrics")
@require_permission("view_flows")
def get_flow_execution_metrics(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Get execution metrics including tool calls, API usage, and costs.

    Requires ``view_cost`` in addition to ``view_flows``.

    Returns:
        Dictionary with:
        - tool_calls: Number of MCP tool calls made
        - api_requests: Number of API requests made during execution
        - token_usage: Token usage statistics
        - estimated_cost: Estimated cost in USD, or null when no usage could
          be priced (never a placeholder 0.0, which would misreport real
          spend as free)
        - has_pricing: Whether any request could be priced
        - cost_is_partial: Whether estimated_cost excludes unpriced requests
        - unpriced_requests: Requests that could not be priced
        - unpriced_tokens: Token volume behind the unpriced requests
        - limits: Effective per-execution ceilings (only keys that are set),
          defaults included
        - limit_sources: Where each ceiling came from (``flow``,
          ``environment`` or ``default``)
        - limit_status: Current usage against those ceilings
          (``total_tokens``, ``estimated_cost_usd``, ``turns``, and
          ``api_equivalent_cost_usd`` for subscription-covered requests)
    """
    from preloop.services.execution_metrics import ExecutionMetricsService

    # Verify execution exists and user has access
    execution = crud_flow_execution.get_without_workspace(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    if not work_selection.holds_permission(db, current_user, "view_cost"):
        raise HTTPException(403, "Cost access required")

    # Calculate metrics
    metrics_service = ExecutionMetricsService(db)
    try:
        metrics = metrics_service.get_execution_metrics(
            str(execution_id), execution=execution
        )
        # Per-execution ceilings and how the run measures against them, so the
        # page can render "used / allowed" without re-reading the flow. Empty
        # limits and zero usage for flows that configure none.
        from preloop.services.flow_execution_limits import (
            describe_execution_limits,
        )

        limits, usage = describe_execution_limits(db, execution)
        metrics["limits"] = limits.as_dict()
        metrics["limit_sources"] = dict(limits.sources)
        metrics["limit_status"] = {
            "total_tokens": usage.total_tokens,
            "estimated_cost_usd": usage.cost_usd,
            "turns": usage.turns,
            # Catalog estimate of subscription-covered requests (recorded at
            # $0); max_usd compares estimated_cost_usd plus this.
            "api_equivalent_cost_usd": usage.api_equivalent_cost_usd,
        }
        return metrics
    except Exception as e:
        # Log error but return zero metrics instead of failing
        import logging

        logger = logging.getLogger(__name__)
        logger.error(
            f"Failed to calculate metrics for execution {execution_id}: {type(e).__name__}"
        )
        return {
            "tool_calls": 0,
            "api_requests": 0,
            "token_usage": {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0},
            # Metrics could not be computed, so the cost is unknown rather
            # than zero; the UI renders this as unavailable, not as free.
            "estimated_cost": None,
            "has_pricing": False,
            "cost_is_partial": False,
            "unpriced_requests": 0,
            "unpriced_tokens": 0,
            "limits": {},
            "limit_sources": {},
            "limit_status": {
                "total_tokens": 0,
                "estimated_cost_usd": None,
                "turns": 0,
                "api_equivalent_cost_usd": None,
            },
        }


@router.get(
    "/flows/{flow_id}/gateway-usage/summary",
    response_model=FlowGatewayUsageSummaryResponse,
)
@require_permission("view_flows")
def get_flow_gateway_usage_summary(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
):
    """Get model gateway usage for a flow. Requires view_flows and view_cost."""
    flow = crud_flow.get(db=db, id=flow_id, account_id=current_user.account_id)
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(status_code=404, detail="Flow not found")

    if not work_selection.holds_permission(db, current_user, "view_cost"):
        raise HTTPException(403, "Cost access required")

    account = crud_account.get(db, id=current_user.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    return ModelGatewayUsageService(db).get_flow_summary(
        account=account,
        flow=flow,
        start_date=start_date,
        end_date=end_date,
    )


async def stop_execution_for_user(
    db: Session,
    execution: Any,
    current_user: User,
    *,
    nats_client: Any,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Stop one execution for a person, the core of the stop command.

    Shared by ``POST /flows/executions/{id}/command`` and the bulk Stop of a
    work selection, so both write the same status, attribution and audit
    row. Idempotent: an execution that already ended is left alone.

    Args:
        db: Database session.
        execution: The execution, already scoped to the caller's account.
        current_user: The person (or their API token) asking.
        nats_client: Connected NATS client, or None.
        payload: Payload forwarded with the stop command.

    Returns:
        ``{"status": "stopped"}``, or ``{"status": "not_running",
        "execution_status": ...}`` when it had already ended.
    """
    from preloop.services.flow_execution_stop import (
        api_token_stop_attribution,
        stop_execution,
    )

    # A stop sent with an API token is automation more often than a person
    # (a CI job's cleanup step): record it as such.
    attribution = api_token_stop_attribution(current_user)
    outcome = await stop_execution(
        db,
        execution,
        account_id=current_user.account_id,
        nats_client=nats_client,
        error_message=attribution.error_message,
        stop_reason=attribution.reason,
        stop_source=attribution.source,
        command_payload=payload,
        user_id=current_user.id,
    )
    if outcome.stopped or outcome.status.upper() == "STOPPED":
        return {"status": "stopped"}
    # Already ended some other way (succeeded, failed, timed out): the stop
    # is a no-op, and the caller learns how the run ended.
    return {"status": "not_running", "execution_status": outcome.status}


@router.post("/flows/executions/{execution_id}/command")
@require_permission("execute_flows", ci_action=CiAction.STOP_EXECUTION)
async def send_execution_command(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    command_data: schemas.FlowExecutionCommand,
    request: Request = None,  # type: ignore[assignment]
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
):
    """Send a command to a running flow execution.

    ``stop`` goes through ``preloop.services.flow_execution_stop``, the same
    code path the automatic pull request stops use (#1032). It is idempotent:
    stopping an execution that already ended changes nothing and answers with
    the status it ended in.
    """
    if not isinstance(current_user, CiAuthorizationContext):
        await run_db_off_loop(
            lambda: ensure_permission_in_oss(db, current_user, "execute_flows")
        )
    import logging

    from preloop.services.flow_execution_stop import stop_execution
    from preloop.sync.services.event_bus import get_nats_client

    logger = logging.getLogger(__name__)

    if isinstance(current_user, CiAuthorizationContext):
        # Validate the raw body: the human command schema ignores extra keys.
        try:
            raw = (
                await request.json()
                if request is not None
                else command_data.model_dump()
            )
            CiStopRequest.model_validate(raw)
        except (ValidationError, ValueError):
            raise HTTPException(
                422, "Restricted CI accepts stop without overrides only"
            ) from None
        execution = await run_db_off_loop(
            lambda: _owned_ci_execution(
                db, current_user, execution_id, CiAction.STOP_EXECUTION
            )
        )
        from preloop.services.flow_tree_stop import is_terminal_status

        if is_terminal_status(execution.status):
            if execution.status.upper() == "STOPPED":
                return {"status": "stopped"}
            return {"status": "not_running", "execution_status": execution.status}
        try:
            nats_client = await get_nats_client()
        except Exception:
            nats_client = None
        # Authority can change while the bus connection is established.
        execution = await run_db_off_loop(
            lambda: _owned_ci_execution(
                db, current_user, execution_id, CiAction.STOP_EXECUTION
            )
        )
        outcome = await stop_execution(
            db,
            execution,
            account_id=current_user.account_id,
            nats_client=nats_client,
            stop_source="restricted_ci",
        )
        if outcome.stopped or outcome.status.upper() == "STOPPED":
            return {"status": "stopped"}
        return {"status": "not_running", "execution_status": outcome.status}

    # Verify execution exists and user has access
    execution = crud_flow_execution.get(
        db=db, id=execution_id, account_id=current_user.account_id
    )
    if not execution:
        raise HTTPException(status_code=404, detail="Flow execution not found")

    # Get NATS client for sending commands
    try:
        nats_client = await get_nats_client()
    except Exception as e:
        logger.error(f"Failed to get NATS client: {type(e).__name__}")
        nats_client = None

    if command_data.command == "stop":
        return await stop_execution_for_user(
            db,
            execution,
            current_user,
            nats_client=nats_client,
            payload=command_data.payload,
        )

    # For other commands, try to send via NATS
    try:
        from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

        await FlowExecutionOrchestrator.send_command(
            execution_id=str(execution_id),
            command=command_data.command,
            payload=command_data.payload,
            nats_client=nats_client,
        )
        return {"status": "command_sent"}
    except Exception as e:
        logger.error(f"Failed to send command via NATS: {type(e).__name__}")
        raise HTTPException(status_code=500, detail=f"Failed to send command: {str(e)}")


def _display_name(user: User) -> str:
    """The name to attribute a manually triggered run to in the console.

    Prefers the operator's own name, then the username, and finally the
    email, so the executions list says "Manual Run by Ada Lovelace" rather
    than repeating an opaque id.
    """
    return member_name(user, fallback="")


def _reject_retired(flow: Any) -> None:
    """Refuse every start of a retired flow with one 409 sentence.

    Args:
        flow: The flow about to be started.

    Raises:
        HTTPException: 409 "This flow is retired." when it is.
    """
    if is_retired(flow):
        raise HTTPException(status_code=409, detail=FLOW_RETIRED_MESSAGE)


def _halted_response() -> HTTPException:
    """Distinct 403 for manual triggers blocked by the kill switch (#157)."""
    from preloop.services.kill_switch import FLOW_DENIAL_MESSAGE

    return HTTPException(status_code=403, detail=FLOW_DENIAL_MESSAGE)


def _reject_oversized_workspace_seeds(
    trigger_event_data: Optional[Dict[str, Any]],
) -> None:
    """Validate ``workspace_files`` before an execution row exists.

    Seeds used to be checked only in the orchestrator, so an invalid or
    oversized declaration produced a FAILED execution and a message about the
    agent rather than a rejected request. The caller learns nothing actionable
    from a 200 followed by a failure, and the failure text pointed at the
    wrong subsystem (preloop/preloop#505).

    413 rather than 400 for the size caps: the request is well formed, it is
    the payload that is too large, and 413 is what a client library retries
    with a smaller body.

    The lookup is ``workspace_seed_payload``, shared with every other reader,
    so a declaration beside ``payload`` is validated here instead of being
    accepted with 200 and then seeding nothing (preloop/preloop#509).
    """
    try:
        container = workspace_seed_payload(trigger_event_data)
    except WorkspaceSeedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not isinstance(container, dict) or WORKSPACE_FILES_KEY not in container:
        return
    try:
        parse_workspace_files(container)
    except WorkspaceSeedError as exc:
        raise HTTPException(
            status_code=413 if isinstance(exc, WorkspaceSeedSizeError) else 400,
            detail=str(exc),
        ) from exc


# Top-level trigger keys the platform writes itself. A manual trigger that
# sets one is rejected rather than merged: every one of them is read later as
# trusted control state, not as data. ``_resume`` and ``_answers`` steer the
# park/resume handshake (approval_park.py), ``_answers_prompt`` and
# ``_feedback_prompt`` are concatenated into the agent prompt, ``_ci_failure``
# carries CI feedback, and ``_workspace_file_paths`` / ``_subject`` /
# ``_stop_coverage`` are audit stamps a caller must not be able to author: a
# forged coverage record would claim a stopped tree reached work it never did.
#
# This list is deliberately not "every key FlowCreate does not define". The
# body is documented as free-form template data: flow_orchestrator.py:1252
# resolves ``{{name}}`` through ``_simple_resolve`` (line 1531) straight off
# the top level of trigger_event_data, so rejecting unknown top-level keys
# would break the documented way to pass template variables. Reserved keys are
# the ones where a caller can actually forge platform state, so those are the
# ones that get a 4xx.
#
# ``_matrix`` and ``_model_routing`` are deliberately absent: they are also
# reserved, but they already have a stripped-and-recomputed contract with
# tests of its own (test_model_routing.py::TestRoutingEndpointTrust), and
# neutralizing a key is a fine answer when the platform recomputes the value
# from trusted state. The keys below have no such recomputation. A forged
# ``_resume.source_branch`` reaches container.py:3417 and decides which branch
# the agent clones and pushes to, so it is refused rather than carried.
RESERVED_TRIGGER_KEYS = frozenset(
    {
        "_conversation_id",
        "_conversation_owner_user_id",
        "_conversation_message",
        "_chat_origin",
        "_resume",
        "_answers",
        "_answers_prompt",
        "_children",
        "_children_prompt",
        "_stop_coverage",
        "_feedback_prompt",
        "_trigger_payload",
        "_ci_failure",
        "_workspace_file_paths",
        "_subject",
        "_agent_control",
        "_native_result",
    }
)


def _reject_invalid_product_provenance(
    trigger_event_data: Optional[Dict[str, Any]],
) -> None:
    """Validate ``product_provenance`` before an execution row exists.

    A mapping the platform will always refuse is a bad request, not a failed
    run. Validating it only in the orchestrator meant the caller paid an
    execution to receive a validation message, and the flow's history carried
    a FAILED row for something no agent ever attempted (staging execution
    42b9d159, 0 tokens). Same treatment as the workspace-seed budget check
    directly below: 400 at the trigger, nothing created.

    Only the body-decided half runs here. Whether the declared SHAs match the
    checkout the run actually got is a runtime fact, so it stays in the
    orchestrator where the facts are. Webhook triggers wrap the caller's
    JSON as ``payload``, so the same check runs there: a mapping inside the
    webhook body is still a bad request, not a failed execution.
    """
    try:
        mapping = extract_product_provenance_payload(trigger_event_data)
        if mapping is not None:
            validate_mapping_shape(mapping)
    except ProductProvenanceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _reject_reserved_trigger_keys(
    trigger_event_data: Optional[Dict[str, Any]],
    *,
    paired_chat: bool = False,
) -> None:
    """Reject a manual trigger body that forges platform-internal keys."""
    if not isinstance(trigger_event_data, dict):
        return
    reserved = (
        RESERVED_TRIGGER_KEYS - {"_chat_origin"}
        if paired_chat
        else RESERVED_TRIGGER_KEYS
    )
    present = sorted(reserved.intersection(trigger_event_data))
    if not present:
        return
    raise HTTPException(
        status_code=400,
        detail=(
            f"Trigger body sets reserved key(s) {', '.join(present)}, which "
            "the platform writes itself. Remove them; flow inputs go in "
            "'payload' (see docs/guide/flows/security-audit-presets.md)."
        ),
    )


def _validate_matrix(
    db: Session, matrix: Any, account_id: uuid.UUID
) -> List[Dict[str, Any]]:
    """Validate a matrix trigger payload; raise HTTP 422 on any bad entry.

    Validation is all-or-nothing: no execution is created unless every entry
    passes, so a batch never partially materialises from a malformed request.
    Entry shape (allowed keys, UUID coercion) is enforced by the
    ``FlowMatrixEntry`` schema; the allowed agent types come straight from the
    agent factory registry, so both stay in one place.
    """
    from pydantic import ValidationError

    from preloop.agents.factory import SUPPORTED_AGENT_TYPES
    from preloop.services.flow_trigger_service import MATRIX_MAX_ENTRIES

    def _reject(detail: str) -> NoReturn:
        raise HTTPException(status_code=422, detail=detail)

    if not isinstance(matrix, list) or not matrix:
        _reject("matrix must be a non-empty list of objects")
    if len(matrix) > MATRIX_MAX_ENTRIES:
        _reject(f"matrix supports at most {MATRIX_MAX_ENTRIES} entries")

    validated: List[Dict[str, Any]] = []
    for index, entry in enumerate(matrix):
        if not isinstance(entry, dict):
            _reject(f"matrix[{index}] must be an object")
        try:
            parsed = schemas.FlowMatrixEntry.model_validate(entry)
        except ValidationError as exc:
            unknown = sorted(
                str(error["loc"][0])
                for error in exc.errors()
                if error["type"] == "extra_forbidden"
            )
            if unknown:
                _reject(
                    f"matrix[{index}] has unsupported keys: {unknown}; "
                    "allowed keys are 'agent_type' and 'ai_model_id'"
                )
            first = exc.errors()[0]
            field = first["loc"][0] if first["loc"] else "entry"
            if field == "ai_model_id":
                _reject(f"matrix[{index}].ai_model_id must be a UUID")
            _reject(f"matrix[{index}].{field}: {first['msg']}")
        cell: Dict[str, Any] = {}
        if parsed.agent_type is not None:
            if parsed.agent_type.lower() not in SUPPORTED_AGENT_TYPES:
                _reject(
                    f"matrix[{index}].agent_type '{parsed.agent_type}' is not "
                    f"supported; supported types: {sorted(SUPPORTED_AGENT_TYPES)}"
                )
            cell["agent_type"] = parsed.agent_type.lower()
        if parsed.ai_model_id is not None:
            ai_model = crud_ai_model.get(db, id=str(parsed.ai_model_id))
            # Same visibility rule as model listing: account-owned or shared
            # system model (account_id is NULL).
            if not ai_model or ai_model.account_id not in (None, account_id):
                _reject(f"matrix[{index}].ai_model_id '{parsed.ai_model_id}' not found")
            cell["ai_model_id"] = str(parsed.ai_model_id)
        validated.append(cell)
    return validated


@router.post(
    "/flows/{flow_id}/trigger",
    summary="Trigger a restricted CI review or a test execution",
    responses={
        409: {
            "description": (
                "A model key failed its authentication probe (model_credentials_rejected), "
                "or execution conflicts with a flow admission policy. Key rejections "
                "include model_name, origin, provider, category, upstream_status, "
                "provider_message, first_rejected_at, and key replacement instructions."
            )
        },
        **CONDITIONAL_RESPONSES,
    },
)
@require_permission("execute_flows", ci_action=CiAction.TRIGGER)
async def trigger_flow_execution(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    request: Request = None,
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    trigger_event_data: Optional[Dict[str, Any]] = None,
    if_match: Optional[str] = Header(
        default=None,
        alias="If-Match",
        description=(
            "Optional: run only the configuration you reviewed. Send the "
            'flow\'s ETag (its revision in quotes, for example "7"); a flow '
            "at another revision is refused with 412 and no execution is "
            "created."
        ),
    ),
    skip_precheck: bool = Query(
        default=False,
        description=(
            "Start the run without evaluating the flow's pre-check, for a "
            "flow whose pre-check lists manual in applies_to."
        ),
    ),
):
    """
    Trigger a flow execution: a restricted CI review, or a human test run.

    **Restricted CI credential** (``ci_`` token with ``flow:trigger``): this
    is the supported route for starting a review. The body must be exactly
    ``{"pr_number": <int>, "head_sha": "<40 or 64 lowercase hex>"}``; any
    other field (diff, base SHA, challenge, ``matrix`` or template data) is
    rejected with 422, never ignored. The flow must be the principal's bound
    flow. Preloop reads the open pull request from the provider, requires its
    current head to equal ``head_sha``, builds the pull request event
    server-side and starts one production execution (``test_mode`` false).
    The response is the status projection of the new execution. The flow
    webhook does not accept CI credentials.

    **Human credential**: starts a test execution (``test_mode`` true), except
    authenticated paired chat actions, which start production executions.
    ``_chat_origin`` is reserved for verified paired chat provenance. The
    body is a trigger event object. Put inputs for ``{{trigger_event.payload}}``
    in a top-level ``payload`` field, for example
    ``{"payload":{"lookback_days":4}}``. Keep event metadata, top-level
    template variables and controls at the event root. The reserved key
    ``matrix``, when present, must be a list of up to 25
    ``{"agent_type"?, "ai_model_id"?}`` objects and the trigger fans out to
    one execution per entry, all sharing a ``batch_id`` (an empty object runs
    the flow defaults). An event containing only ``matrix`` starts a batch
    without prompt inputs, like a manual trigger without a body. Supply
    ``payload`` alongside ``matrix`` for a prompt that reads payload inputs.

    **Either credential** may send ``If-Match`` with the flow's ETag. The
    execution is then created only while the flow is still at that
    configuration revision (checked under a share lock in the transaction
    that inserts it); otherwise the response is 412, carries the current
    ETag, and nothing is created. Each execution records the revision it was
    created with as ``flow_revision``.

    Args:
        flow_id: Flow to trigger
        trigger_event_data: ``pr_number`` and ``head_sha`` for a restricted
            CI credential; otherwise optional custom trigger event data for
            testing template variables, plus the optional reserved ``matrix``
            key

    Returns:
        The CI status projection, execution details, or batch details
        (``batch_id`` + per-cell ``execution_id``) when a matrix was given
    """
    expected_revision = if_match_condition(if_match)
    if not isinstance(current_user, CiAuthorizationContext):
        await run_db_off_loop(
            lambda: ensure_permission_in_oss(db, current_user, "execute_flows")
        )
    if isinstance(current_user, CiAuthorizationContext):
        if flow_id != current_user.flow_id:
            raise HTTPException(403, "Restricted CI flow denied")
        try:
            request = CiReviewRequest.model_validate(trigger_event_data)
        except ValidationError:
            raise HTTPException(
                422, "Restricted CI requires PR number and exact head only"
            ) from None
        try:
            return await trigger_ci_review(
                db,
                context=current_user,
                request=request,
                expected_revision=expected_revision,
            )
        except FlowRevisionMismatchError as exc:
            raise precondition_failed(exc.current_revision) from None
        except PermissionError as error:
            from preloop.services.denial_audit import REASONS, reason_for_detail

            code = reason_for_detail(str(error), "ci_review_denied")
            raise HTTPException(403, {"code": code, "message": REASONS[code]}) from None
        except CiReviewUnavailableError as error:
            detail: dict[str, Any] = {
                "message": "Restricted CI review verification unavailable"
            }
            if error.execution_id is not None:
                detail["execution_id"] = str(error.execution_id)
            raise HTTPException(503, detail) from None
        except ModelCredentialsRejectedError as exc:
            raise HTTPException(409, exc.to_detail()) from None
        except ModelRoutingError:
            raise HTTPException(
                422, "Restricted CI server model binding unavailable"
            ) from None
        except FlowHaltActiveError:
            raise _halted_response()
        except FlowRetiredError as exc:
            raise HTTPException(409, str(exc)) from None
    # Verify flow exists and user has access
    flow = crud_flow.get(db=db, id=flow_id, account_id=current_user.account_id)
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    _reject_retired(flow)
    # Refuse a stale precondition early; the service checks it again under a
    # share lock right before the insert, which is the authoritative check.
    require_flow_revision(expected_revision, flow)

    _reject_reserved_trigger_keys(
        trigger_event_data,
        paired_chat=bool(
            request and getattr(request.state, "paired_channel_action", False)
        ),
    )
    _reject_oversized_workspace_seeds(trigger_event_data)
    _reject_invalid_product_provenance(trigger_event_data)

    if trigger_event_data and "delivery_report_project" in trigger_event_data:
        from preloop.services.delivery_report import (
            is_delivery_report_flow,
            validate_report_project,
        )

        if not is_delivery_report_flow(flow):
            raise HTTPException(422, "Project reruns require a Delivery Report flow")
        try:
            validate_report_project(
                db,
                account_id=current_user.account_id,
                project=trigger_event_data["delivery_report_project"],
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    chat_origin = (trigger_event_data or {}).get("_chat_origin")
    if chat_origin is not None:
        from preloop.models.crud import crud_chat

        if not request or not getattr(request.state, "paired_channel_action", False):
            raise HTTPException(403, "Chat origin requires a paired channel action")
        if not isinstance(chat_origin, dict):
            raise HTTPException(422, "Invalid chat origin")
        try:
            connection_id = uuid.UUID(chat_origin["connection_id"])
            request_id = uuid.UUID(chat_origin["request_id"])
        except (KeyError, ValueError, TypeError):
            raise HTTPException(422, "Invalid chat origin") from None
        connection = crud_chat.connections.get(
            db, connection_id, account_id=str(current_user.account_id)
        )
        receipt = crud_chat.work.get(
            db, request_id, account_id=str(current_user.account_id)
        )
        if (
            connection is None
            or not connection.enabled
            or receipt is None
            or receipt.connection_id != connection.id
            or receipt.user_id != current_user.id
            or receipt.run_flow_id != flow.id
            or receipt.status != "acting"
            or not flow.chat_alias
            or not flow.is_enabled
        ):
            raise HTTPException(403, "Flow is not available for chat")
        trigger_event_data["_chat_origin"] = {
            "connection_id": str(connection.id),
            "request_id": str(receipt.id),
            "user_id": str(current_user.id),
            "connection_name": connection.name,
        }

    # Pop the reserved matrix key so it never leaks into template variables.
    matrix = None
    if trigger_event_data and "matrix" in trigger_event_data:
        matrix = trigger_event_data.pop("matrix")

    # Trigger flow execution
    from preloop.services.flow_trigger_service import (
        FlowTriggerService,
        ManualTriggerPayloadError,
    )

    trigger_service = FlowTriggerService(db)

    if matrix is not None:
        validated_matrix = _validate_matrix(
            db, matrix, account_id=current_user.account_id
        )
        try:
            return await trigger_service.trigger_flow_matrix(
                flow_id=flow_id,
                matrix=validated_matrix,
                test_mode=True,
                trigger_event_data=trigger_event_data,
                triggered_by=_display_name(current_user),
                authorization_context=AuthorizationContext(
                    account_id=current_user.account_id, db=db, user=current_user
                ),
                expected_revision=expected_revision,
                validate_manual_payload=chat_origin is None,
            )
        except FlowRevisionMismatchError as exc:
            raise precondition_failed(exc.current_revision) from None
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (TriageControllerError, ReadOnlyHumanTriggerError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ModelCredentialsRejectedError as exc:
            raise HTTPException(409, exc.to_detail()) from exc
        except (
            ManualTriggerPayloadError,
            ModelRoutingError,
            RunnerCapabilityError,
        ) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FlowHaltActiveError:
            raise _halted_response()

    try:
        result = await trigger_service.trigger_flow(
            flow_id=flow_id,
            test_mode=chat_origin is None,
            trigger_event_data=trigger_event_data,
            triggered_by=_display_name(current_user),
            authorization_context=AuthorizationContext(
                account_id=current_user.account_id, db=db, user=current_user
            ),
            expected_revision=expected_revision,
            evaluate_precheck=chat_origin is None and not skip_precheck,
            validate_manual_payload=chat_origin is None,
        )
    except FlowRevisionMismatchError as exc:
        raise precondition_failed(exc.current_revision) from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (TriageControllerError, ReadOnlyHumanTriggerError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ModelCredentialsRejectedError as exc:
        raise HTTPException(409, exc.to_detail()) from exc
    except (ManualTriggerPayloadError, ModelRoutingError, RunnerCapabilityError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FlowHaltActiveError:
        raise _halted_response()

    if chat_origin is not None:
        log_config_change(
            db,
            user=current_user,
            config_type="flow_execution",
            action="chat_started",
            new_value={
                "id": result["id"],
                "flow_id": str(flow.id),
                "origin": trigger_event_data["_chat_origin"],
            },
        )
    return result


class PrecheckEvaluateRequest(BaseModel):
    """Optional draft to evaluate instead of the stored pre-check."""

    precheck: Optional[FlowPrecheck] = None


class PrecheckEvaluateResponse(BaseModel):
    """The decision a pre-check would make now; nothing was recorded."""

    action: str = Field(description="run, skip or fail.")
    summary: str
    reason: Optional[str] = None
    failure_category: Optional[str] = None
    error_message: Optional[str] = None
    document: Dict[str, Any] = Field(
        description=(
            "The decision document a run would receive at "
            "trigger_event.payload.precheck."
        )
    )


@router.post(
    "/flows/{flow_id}/precheck/evaluate",
    response_model=PrecheckEvaluateResponse,
    summary="Evaluate a flow's pre-check without starting a run",
)
# Its own pool: an evaluation can hold the thread for the pre-check timeout,
# which must not starve the shared worker pool other sync endpoints use.
@heavy_route
@require_permission("execute_flows")
def evaluate_flow_precheck(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    body: Optional[PrecheckEvaluateRequest] = None,
    current_user: User = Depends(get_current_active_user),
) -> PrecheckEvaluateResponse:
    """Dry run of the flow's pre-check (#2541).

    Reads the tracker exactly as a scheduled tick would, using the shared
    read cache, and returns the decision. No execution is created and no
    agent starts. Send ``{"precheck": {...}}`` to evaluate an unsaved draft
    against the flow's saved projects. The caller must be allowed to run the
    flow, so the dry run cannot be used to list pull requests of a flow the
    caller could not start.

    Raises:
        HTTPException: 404 when the flow is not visible, 403 when the caller
            may not run it, 422 when the draft reads outside the flow's
            projects or the flow has no pre-check.
    """
    # A sync handler, so the request session is used on the worker thread
    # FastAPI runs it on; the async evaluation is driven from there on the
    # application's event loop.
    import anyio.from_thread

    ensure_permission_in_oss(db, current_user, "execute_flows")
    flow = crud_flow.get(db=db, id=flow_id, account_id=current_user.account_id)
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    from preloop.services.flow_precheck import (
        evaluate_precheck,
        precheck_enabled,
    )
    from preloop.services.flow_trigger_service import FlowTriggerService

    try:
        anyio.from_thread.run(
            FlowTriggerService(db)._authorize_flow_run,
            flow,
            AuthorizationContext(
                account_id=current_user.account_id, db=db, user=current_user
            ),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    draft = body.precheck if body is not None else None
    if draft is None and flow.precheck is None:
        raise HTTPException(status_code=422, detail="The flow has no pre-check")
    if draft is not None:
        _reject_invalid_precheck(
            db,
            account_id=current_user.account_id,
            precheck=draft,
            trigger_project_ids=flow.trigger_project_ids,
            git_clone_config=flow.git_clone_config,
        )

    async def _evaluate() -> Any:
        return await evaluate_precheck(
            db, flow, {"payload": {}}, trigger_kind="dry_run", precheck=draft
        )

    outcome = anyio.from_thread.run(_evaluate)
    if outcome is None:  # pragma: no cover - dry_run always evaluates
        raise HTTPException(status_code=422, detail="The flow has no pre-check")
    document = dict(outcome.document)
    if not precheck_enabled():
        document["disabled"] = True
    return PrecheckEvaluateResponse(
        action=outcome.action,
        summary=outcome.summary,
        reason=outcome.reason,
        failure_category=outcome.failure_category,
        error_message=outcome.error_message,
        document=document,
    )


@router.post("/flows/executions/{execution_id}/recover-native-review")
@heavy_route
@require_permission("edit_flows")
def recover_native_review_execution(
    *,
    paused_project_revision: int | None = None,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Recover an eligible failed GitHub App review on its original candidate."""
    from preloop.services.event_review import (
        EventReviewDeniedError,
        EventReviewUnavailableError,
    )
    from preloop.services.native_review_recovery import (
        NativeReviewRecoveryExhaustedError,
        dispatch_native_review_recovery,
        recover_native_review,
    )
    from preloop.services.platform_review import PlatformReviewError
    from preloop.tools.utils import run_async

    ensure_permission_in_oss(db, current_user, "edit_flows")
    original = crud_flow_execution.get(
        db, id=execution_id, account_id=current_user.account_id
    )
    if original is None:
        raise HTTPException(404, "Execution not found")
    try:
        execution, created = run_async(
            recover_native_review(
                db,
                original=original,
                operator=current_user,
                paused_project_revision=paused_project_revision,
            )
        )
    except FlowHaltActiveError:
        raise _halted_response()
    except PermissionError as error:
        raise HTTPException(403, str(error)) from error
    except EventReviewUnavailableError:
        raise HTTPException(503, "GitHub review verification is unavailable.") from None
    except NativeReviewRecoveryExhaustedError as error:
        raise HTTPException(
            409,
            f"The recovery of this review finished with a result and did not "
            f"succeed (execution {error.execution_id}), so it is not repeated.",
        ) from None
    except (EventReviewDeniedError, PlatformReviewError) as error:
        messages = {
            "provider_disagrees": "The original pull request candidate is no longer open and unchanged on GitHub.",
            "flow_revision_changed": "The flow configuration changed while the recovery was being prepared. Request it again.",
            "flow_filter_mismatch": "The pull request no longer matches the flow filters.",
            "precheck_refused": "The flow pre-check declined the recovery.",
            "competing_review_exists": "An active review for this pull request or a successful review of this candidate already exists.",
        }
        raise HTTPException(
            409,
            messages.get(
                error.reason, f"Native review recovery refused ({error.reason})."
            ),
        ) from None
    except ModelCredentialsRejectedError as error:
        raise HTTPException(409, error.to_detail()) from error
    except (ModelRoutingError, RunnerCapabilityError) as error:
        raise HTTPException(422, str(error)) from error
    result = {
        "id": str(execution.id),
        "status": execution.status,
        "flow_id": str(execution.flow_id),
    }
    if created:
        log_config_change(
            db,
            user=current_user,
            config_type="flow_execution",
            action="native_review_recovered",
            new_value={
                **result,
                "retry_of_execution_id": str(execution_id),
                "paused_project_revision": paused_project_revision,
            },
        )
        try:
            dispatch_native_review_recovery(
                db, execution=execution, operator=current_user
            )
        except Exception as error:
            logger.warning(
                "Native review recovery %s was reserved; immediate dispatch failed (%s)",
                result["id"],
                type(error).__name__,
            )
    return result


def _require_terminal(original: Any) -> None:
    """Refuse a retry of a run that has not finished.

    Args:
        original: The execution to run again.

    Raises:
        HTTPException: 400 while the run is still active.
    """
    # Older execution rows can use COMPLETED or ERROR.
    if original.status not in CRUDFlowExecution.TERMINAL_EXECUTION_STATUSES | {
        "COMPLETED",
        "ERROR",
    }:
        raise HTTPException(
            status_code=400,
            detail=f"This execution is still running ({original.status}). "
            "Wait for it to finish before retrying.",
        )


def _controller_retry(original: Any) -> bool:
    """Only stopped controller repairs may request a new controller attempt."""
    details = cast(dict[str, Any] | None, original.trigger_event_details) or {}
    resume = details.get("_resume")
    return (
        isinstance(resume, dict)
        and bool(resume.get("thread_id"))
        and details.get("type") == "implementation_feedback"
        and original.status in {"FAILED", "TIMED_OUT"}
    )


def _retry_trigger_data(
    original: Any, *, manual_repair: bool = False
) -> Dict[str, Any]:
    """Return the original trigger to replay, refusing parked continuations.

    Continuations owned by a review controller, a conversation or a parked
    decision are routed to their owner: replaying them alone would copy an
    approval decision or child result into a fresh run.

    Args:
        original: The execution to run again.
        manual_repair: Ask the controller for a new attempt without editing.

    Returns:
        A copy of the original trigger without its routing record.

    Raises:
        HTTPException: 409 for a continuation that cannot be replayed alone.
    """
    from preloop.models.models.flow_execution import ROUTING_RECORD_KEY

    trigger_data = dict(original.trigger_event_details or {})
    resume = trigger_data.get("_resume")
    if not manual_repair and isinstance(resume, dict) and resume.get("thread_id"):
        publisher = resume.get("resume_root") or resume.get("execution_id")
        raise HTTPException(
            status_code=409,
            detail=(
                "This continuation is owned by the review and CI controller and "
                "cannot be retried as a standalone run. Enable the flow, then open "
                f"publishing execution {publisher} and use its follow-up preview "
                "to recover a disabled native continuation. Current provider "
                "feedback will determine whether another repair is needed."
            ),
        )
    if not manual_repair and trigger_data.get("type") == "implementation_feedback":
        raise HTTPException(409, "This repair requires its review and CI controller.")
    if not manual_repair and isinstance(resume, dict) and resume.get("resume_root"):
        raise HTTPException(
            status_code=409,
            detail="This run continued a conversation. Open the conversation "
            "and send your request there again.",
        )
    for key in ("_answers", "_children"):
        park = trigger_data.get(key)
        if isinstance(park, dict) and (
            parked_id := park.get("resumed_from_execution_id")
        ):
            raise HTTPException(
                status_code=409,
                detail="This run continued a paused execution using its saved "
                f"decision or child results. Retry the original execution {parked_id} "
                "to run the flow from the start.",
            )
    trigger_data.pop(ROUTING_RECORD_KEY, None)
    return trigger_data


@router.post("/flows/executions/{execution_id}/retry")
@require_permission("execute_flows")
async def retry_flow_execution(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """
    Run a finished flow execution again, including a successful one.

    Creates a new execution with the same trigger event data as the original.
    The new execution is linked via retry_of_execution_id and may post its
    results again. Account concurrency and spend limits still apply.

    Args:
        execution_id: The execution to retry

    Returns:
        New execution details
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "execute_flows")
    )
    # Get the original execution
    original = crud_flow_execution.get(
        db=db, id=execution_id, account_id=str(current_user.account_id)
    )
    if not original:
        raise HTTPException(status_code=404, detail="Execution not found")

    _require_terminal(original)

    # Verify the flow still exists
    flow = crud_flow.get(
        db=db, id=str(original.flow_id), account_id=current_user.account_id
    )
    if not flow:
        raise HTTPException(
            status_code=404,
            detail="The flow associated with this execution no longer exists.",
        )

    _reject_retired(flow)

    from preloop.models.crud.flow_feedback import RepairRetryConflictError
    from preloop.services.flow_trigger_service import FlowTriggerService

    repair = _controller_retry(original)
    trigger_data = _retry_trigger_data(original, manual_repair=repair)

    trigger_service = FlowTriggerService(db)
    try:
        result = await trigger_service.trigger_flow(
            flow_id=original.flow_id,
            test_mode=False,
            trigger_event_data=trigger_data,
            manual_repair=repair,
            retry_of_execution_id=original.id,
            triggered_by=_display_name(current_user),
            authorization_context=AuthorizationContext(
                account_id=current_user.account_id, db=db, user=current_user
            ),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        TriageControllerError,
        ReadOnlyHumanTriggerError,
        FlowRetiredError,
        RepairRetryConflictError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ModelCredentialsRejectedError as exc:
        raise HTTPException(409, exc.to_detail()) from exc
    except (ModelRoutingError, RunnerCapabilityError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FlowHaltActiveError:
        raise _halted_response()

    log_config_change(
        db,
        user=current_user,
        config_type="flow_execution",
        action="retried",
        new_value={
            "id": result["id"],
            "flow_id": str(original.flow_id),
            "retry_of_execution_id": str(original.id),
        },
    )
    return result


#: Fields Fix and run again may change before retrying. Rules and sign-ins
#: are repaired in their owning dialogs and come back as "Run again".
REPAIR_FIELDS: Dict[str, str] = {
    "prompt_template": "Prompt",
    "ai_model_id": "Model",
    "max_iterations": "Model calls per run",
    "max_total_tokens": "Tokens per run",
    "max_budget": "Spend limit per run (USD)",
    "timeout_seconds": "Execution timeout (seconds)",
}
REPAIR_EFFECT = (
    "This change affects future reviews. Running again uses the original event "
    "and can post another comment."
)
REPAIR_STALE = "This changed since you opened it. Compare again."


class RepairChanges(BaseModel):
    """Fields a repair saves to the flow before the new attempt."""

    prompt_template: Optional[str] = Field(default=None, max_length=200_000)
    ai_model_id: Optional[uuid.UUID] = None
    # The limits of one run, bounded as the flow bounds them.
    max_iterations: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    max_total_tokens: Optional[int] = Field(default=None, ge=1, le=2_000_000_000)
    max_budget: Optional[float] = Field(default=None, gt=0, le=1_000_000)
    timeout_seconds: Optional[int] = Field(default=None, ge=60, le=86_400)

    def sent(self) -> Dict[str, Any]:
        """Return only the fields the caller set, as JSON-safe values."""
        data = self.model_dump(exclude_unset=True, exclude_none=True)
        return {key: _repair_text(value) for key, value in data.items()}


def _repair_text(value: Any) -> str:
    """Write a value the same way whether it was sent or stored: 5 is 5.0."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _repair_before(flow: Any, key: str) -> Optional[str]:
    """Return the flow's stored value of one repair field."""
    if key in FLOW_LIMIT_FIELDS:
        config = flow.agent_config if isinstance(flow.agent_config, dict) else {}
        value = (config.get("limits") or {}).get(FLOW_LIMIT_FIELDS[key])
    else:
        value = getattr(flow, key, None)
    return None if value is None else _repair_text(value)


class RepairPreviewRequest(BaseModel):
    """Draft of a repair, previewed without writing anything."""

    changes: RepairChanges = Field(default_factory=RepairChanges)

    check: Literal["signin", "rule", "prompt", "limit", "external"] = "external"


class RepairApplyRequest(RepairPreviewRequest):
    """A confirmed repair plan, bound to the preview it came from."""

    request_id: uuid.UUID
    plan_digest: str = Field(min_length=64, max_length=64)
    revision: int


def _repair_digest(
    original: Any,
    flow: Any,
    changes: Dict[str, Any],
    trigger: Dict[str, Any],
    evidence: dict[str, Any],
    user: User,
) -> str:
    """Bind a plan to the run, the flow revision, the edit and the target."""
    import hashlib
    import json

    # A retry with no edit uses the current flow, just like POST /retry.
    # Bind the confirmation to the actor, event and choice, never advisory data.
    if not changes:
        return review_checks.digest(
            str(user.id), str(original.id), str(flow.id), trigger, evidence["check"]
        )
    payload = {
        "actor": str(user.id),
        "evidence": evidence,
        "execution": str(original.id),
        "flow": str(flow.id),
        "revision": int(getattr(flow, "config_revision", 0) or 0),
        "changes": changes,
        "trigger": trigger,
        "scope": sorted(str(item) for item in (flow.trigger_project_ids or [])),
        "source": flow.trigger_event_source,
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _repair_target_blockers(flow: Any, trigger: Dict[str, Any]) -> List[str]:
    """Explain why the original event no longer fits the flow, if it does not."""
    blockers: List[str] = []
    project = trigger.get("project_id")
    scope = [str(item) for item in (flow.trigger_project_ids or [])]
    if project and scope and str(project) not in scope:
        blockers.append(
            "The flow no longer covers the repository of the original event. "
            "Wait for a fresh event."
        )
    tracker = trigger.get("tracker_id")
    source = flow.trigger_event_source
    event_type = trigger.get("type") or trigger.get("event_type")
    if tracker and event_type and event_type not in (flow.trigger_event_types or []):
        blockers.append("This event is no longer selected. Wait for a fresh event.")
    if tracker and str(tracker) != str(source):
        blockers.append(
            "The flow now listens to a different tracker. Wait for a fresh event."
        )
    return blockers


def _check_repair(
    db: Session,
    user: User,
    flow: models.Flow,
    original: models.FlowExecution,
    trigger: Dict[str, Any],
    body: RepairPreviewRequest,
    blockers: List[str],
    notes: List[str] | None = None,
) -> dict[str, Any]:
    """Apply common retry guards and verify the target of any proposed fix."""
    from preloop.tools.utils import run_async

    if is_retired(flow):
        blockers.append(FLOW_RETIRED_MESSAGE)
    editing = bool(body.changes.sent())
    findings = blockers if editing else notes
    if findings is not None:
        findings.extend(_repair_target_blockers(flow, trigger))
    # No provider read on an ordinary retry or when applying advisory checks.
    verify = editing or body.check in {"signin", "rule"}
    return run_async(
        review_checks.repair_check(
            db,
            user,
            flow,
            trigger,
            blockers,
            check=body.check,
            target_issues=findings if verify else None,
            stored_binding=original.ci_review_binding,
        )
    )


def _is_uuid(value: Any) -> bool:
    """Whether a value parses as a UUID."""
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True


def _repair_audit(
    db: Session, user: User, action: str, new_value: Dict[str, Any]
) -> uuid.UUID:
    """Write one configuration audit row with a known id and return the id."""
    from preloop.models.crud import crud_audit_log
    from preloop.utils.redaction import redact_dict

    audit_id = uuid.uuid4()
    crud_audit_log.log_action(
        db=db,
        account_id=user.account_id,
        user_id=user.id,
        action="configuration_change",
        resource_type="configuration",
        resource_id="flow_execution" if action == "retried" else "flow",
        status="success",
        details={
            "config_type": "flow_execution" if action == "retried" else "flow",
            "action": action,
            "new_value": redact_dict(new_value),
            "audit_event_id": str(audit_id),
        },
    )
    return audit_id


def _repair_receipt(row: Any) -> Dict[str, Any]:
    """Serialise a repair receipt for the caller who owns it."""
    return {
        "request_id": str(row.request_id),
        "execution_id": str(row.execution_id),
        "flow_id": str(row.flow_id),
        "state": row.state,
        "revision_before": row.revision_before,
        "revision_after": row.revision_after,
        "changed_fields": sorted((row.changes or {}).keys()),
        "child_execution_id": (
            str(row.child_execution_id) if row.child_execution_id else None
        ),
        "save_audit_id": str(row.save_audit_id) if row.save_audit_id else None,
        "retry_audit_id": str(row.retry_audit_id) if row.retry_audit_id else None,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _repair_context(
    db: Session, current_user: User, execution_id: uuid.UUID
) -> tuple[Any, Any]:
    """Load the original run and its flow inside the caller's scope."""
    original = crud_flow_execution.get(
        db=db, id=execution_id, account_id=str(current_user.account_id)
    )
    if not original:
        raise HTTPException(status_code=404, detail="Execution not found")
    flow = crud_flow.get(
        db=db, id=str(original.flow_id), account_id=current_user.account_id
    )
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(
            status_code=404,
            detail="The flow associated with this execution no longer exists.",
        )
    return original, flow


def _validate_repair_changes(
    db: Session, current_user: User, flow: Any, changes: Dict[str, Any]
) -> None:
    """Refuse an edit that could not be saved, before anything is written."""
    if "prompt_template" in changes and not changes["prompt_template"].strip():
        raise HTTPException(status_code=422, detail="Enter the prompt text.")
    if "ai_model_id" in changes:
        model = crud_ai_model.get(
            db,
            id=uuid.UUID(changes["ai_model_id"]),
            account_id=str(current_user.account_id),
        )
        if not model:
            raise HTTPException(
                status_code=422, detail="Choose a model available on this runner."
            )


@router.post("/flows/executions/{execution_id}/repair-preview")
@require_permission("execute_flows")
def preview_run_repair(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    response: Response,
    body: RepairPreviewRequest,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Preview Fix and run again without writing anything.

    The preview names the failed call, the exact fields that change against
    the current flow revision, the original trigger and what a new attempt
    may repeat. Edits are bound to the reviewed revision, scope and draft.
    Without edits, a retry uses the current flow and original event. Tracker
    and rule findings appear in the effects and do not prevent that retry.

    Args:
        db: Database session.
        response: For private cache controls.
        execution_id: The failed run.
        body: Draft edit.
        current_user: Caller.

    Returns:
        HTTP 200 with the plan, its blockers and earlier repairs of this run.
        A blocked plan has ``can_retry=false``. Applying it while still blocked
        returns HTTP 409 without saving or starting a run.

    Raises:
        HTTPException: 404 when the run or flow is outside the caller's scope.
    """
    from preloop.api.auth.permissions import has_permission
    from preloop.models.crud import review_scope, run_repair

    response.headers["Cache-Control"] = "private, no-store"

    ensure_permission_in_oss(db, current_user, "execute_flows")
    original, flow = _repair_context(db, current_user, execution_id)
    changes = body.changes.sent()
    blockers: List[str] = []
    trigger: Dict[str, Any] = {}
    try:
        _require_terminal(original)
        trigger = _retry_trigger_data(
            original, manual_repair=not changes and _controller_retry(original)
        )
    except HTTPException as exc:
        blockers.append(str(exc.detail))
    notes: List[str] = []
    evidence = _check_repair(
        db, current_user, flow, original, trigger, body, blockers, notes
    )
    can_save = has_permission(current_user, "edit_flows", db)
    if changes and not can_save:
        blockers.append("Saving this change needs flow edit access.")
    diff = []
    for key, value in changes.items() if can_save else []:
        before = _repair_before(flow, key)
        if before != value:
            diff.append(
                {
                    "field": key,
                    "label": REPAIR_FIELDS[key],
                    "before": before,
                    "after": value,
                }
            )
    cost_visible = work_selection.holds_permission(db, current_user, "view_cost")
    attempts = (
        review_scope.comparable_usage(db, current_user.account_id, [flow.id])
        if cost_visible
        else []
    )
    costs = [
        float(attempt.cost)
        for attempt in attempts
        if attempt.requests and attempt.priced == attempt.requests
    ]
    details = original.trigger_event_details or {}
    return {
        "execution_id": str(original.id),
        "flow_id": str(flow.id),
        "flow_name": flow.name,
        "revision": int(getattr(flow, "config_revision", 0) or 0),
        "plan_digest": _repair_digest(
            original, flow, changes, trigger, evidence, current_user
        ),
        "target": evidence["target"],
        "samples": evidence["samples"],
        "preview": review_checks.template("run.repair"),
        "cause": {
            "category": getattr(original, "failure_category", None),
            "message": getattr(original, "error_message", None),
        },
        "changes": diff,
        "trigger": {
            "source": details.get("source"),
            "event_type": details.get("event_type") or details.get("type"),
            "project_id": details.get("project_id"),
            "triggered_by": details.get("triggered_by"),
        },
        "estimated_cost": sum(costs) / len(costs) if costs else None,
        "cost_basis": (
            "Cost access required."
            if not cost_visible
            else f"Based on {len(costs)} of {len(attempts)} recent runs at their original prices."
            if costs
            else "Estimate unavailable: no fully metered runs of this flow yet."
        ),
        "effects": [
            REPAIR_EFFECT
            if diff
            else "Running again uses the original event and can post another comment.",
            *(note.removesuffix(" Wait for a fresh event.") for note in notes),
        ],
        "can_save": can_save,
        "can_retry": not blockers,
        "blockers": blockers,
        "previous": [
            _repair_receipt(row)
            for row in run_repair.for_execution(
                db, current_user.account_id, original.id
            )
            if row.user_id == current_user.id
        ],
    }


@router.get("/flows/executions/{execution_id}/repairs/{request_id}")
@require_permission("view_flows")
def read_run_repair(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    response: Response,
    request_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Reconcile a repair after a lost response, by the caller's request id.

    Args:
        db: Database session.
        response: For private cache controls.
        execution_id: The original run.
        request_id: The request id the caller submitted.
        current_user: Caller. Only the caller's own receipts are visible.

    Returns:
        The receipt.

    Raises:
        HTTPException: 404 when this caller never submitted the id for the run.
    """
    from preloop.models.crud import run_repair

    response.headers["Cache-Control"] = "private, no-store"

    _repair_context(db, current_user, execution_id)
    row = run_repair.get(db, current_user.account_id, current_user.id, request_id)
    if row is None or row.execution_id != execution_id:
        raise HTTPException(status_code=404, detail="Repair not found")
    return _repair_receipt(row)


@router.post(
    "/flows/executions/{execution_id}/repair",
    responses={
        409: {"description": "Blocked retry, changed plan or reused request id."}
    },
)
@require_permission("execute_flows")
def apply_run_repair(
    *,
    db: Session = Depends(get_db),
    execution_id: uuid.UUID,
    body: RepairApplyRequest,
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Save a previewed change, then start one new attempt of the run.

    Admission and any proposed edit are checked again with the caller's
    current rights. A retry without edits uses the current flow. The plan is
    stored once per caller and ``request_id``. A resubmitted id returns the
    stored receipt instead of saving or starting another run. The save is
    conditional on the previewed revision; a failed save never enqueues a run,
    and a failed start leaves the saved revision in place, reported as
    ``retry_failed`` so the caller can retry the run alone.

    Args:
        db: Database session.
        execution_id: The failed run.
        body: Confirmed plan.
        current_user: Caller.

    Returns:
        The receipt, with ``child_execution_id`` once the attempt started.

    Raises:
        HTTPException: 403 without the rights at apply time, 404 outside scope,
            409 for a reused id, a blocked retry or a changed plan, 412 when
            the flow changed since the preview, 422 for an invalid edit.
    """
    from preloop.api.auth.permissions import has_permission
    from preloop.models.crud import run_repair
    from preloop.models.crud.flow_feedback import RepairRetryConflictError
    from preloop.services.flow_trigger_service import FlowTriggerService
    from preloop.tools.utils import run_async

    ensure_permission_in_oss(db, current_user, "execute_flows")
    changes = body.changes.sent()
    original, flow = _repair_context(db, current_user, execution_id)
    previous = run_repair.get(
        db, current_user.account_id, current_user.id, body.request_id
    )
    if previous is not None:
        if previous.execution_id != execution_id or (
            previous.plan_digest != body.plan_digest
        ):
            raise HTTPException(
                status_code=409, detail="This request id belongs to another plan."
            )
        return _repair_receipt(previous)
    if changes and not has_permission(current_user, "edit_flows", db):
        raise HTTPException(
            status_code=403, detail="Saving this change needs flow edit access."
        )
    _require_terminal(original)
    trigger = _retry_trigger_data(
        original, manual_repair=not changes and _controller_retry(original)
    )
    blockers: List[str] = []
    evidence = _check_repair(db, current_user, flow, original, trigger, body, blockers)
    if blockers:
        raise HTTPException(status_code=409, detail=blockers[0])
    revision = int(getattr(flow, "config_revision", 0) or 0)
    if changes and revision != body.revision:
        raise HTTPException(status_code=412, detail=REPAIR_STALE)
    if (
        not filter_viewable(db, current_user, VISIBLE_FLOW, [flow])
        or not has_permission(current_user, "execute_flows", db)
        or (changes and not has_permission(current_user, "edit_flows", db))
    ):
        raise HTTPException(403, "Repair access was revoked.")
    if (
        _repair_digest(original, flow, changes, trigger, evidence, current_user)
        != body.plan_digest
    ):
        raise HTTPException(status_code=409, detail=REPAIR_STALE)
    _validate_repair_changes(db, current_user, flow, changes)

    row, created = run_repair.claim(
        db,
        account_id=current_user.account_id,
        user_id=current_user.id,
        request_id=body.request_id,
        execution_id=original.id,
        flow_id=flow.id,
        plan_digest=body.plan_digest,
        revision_before=revision,
        changes=changes,
    )
    if not created:
        if row.plan_digest != body.plan_digest or row.execution_id != execution_id:
            raise HTTPException(
                status_code=409, detail="This request id belongs to another plan."
            )
        return _repair_receipt(row)

    revision_after: Optional[int] = None
    save_audit_id: Optional[uuid.UUID] = None
    if changes:
        if not has_permission(current_user, "edit_flows", db) or not has_permission(
            current_user, "execute_flows", db
        ):
            run_repair.record(
                db, row, state="save_failed", error="Repair access was revoked."
            )
            raise HTTPException(403, "Repair access was revoked.")
        locked = crud_flow.get(
            db=db, id=flow.id, account_id=current_user.account_id, for_update=True
        )
        if locked is None or int(locked.config_revision or 0) != revision:
            db.rollback()
            run_repair.record(db, row, state="save_failed", error=REPAIR_STALE)
            raise HTTPException(status_code=412, detail=REPAIR_STALE)
        try:
            update = schemas.FlowUpdate(**changes)
            prepare_flow_update(
                db=db, flow=locked, flow_in=update, current_user=current_user
            )
            locked = crud_flow.update(
                db=db, db_obj=locked, flow_in=update, account_id=current_user.account_id
            )
        except HTTPException as exc:
            db.rollback()
            run_repair.record(db, row, state="save_failed", error=str(exc.detail))
            raise
        except Exception as exc:  # noqa: BLE001 - recorded, never enqueued
            db.rollback()
            import logging

            logging.getLogger(__name__).warning(
                "Repair save failed",
                extra={
                    "execution_id": str(execution_id),
                    "error_type": type(exc).__name__,
                },
            )
            run_repair.record(
                db, row, state="save_failed", error="Check failed. Correct the change."
            )
            raise HTTPException(
                status_code=422, detail="Check failed. Correct the change."
            ) from exc
        revision_after = int(locked.config_revision or 0)
        save_audit_id = _repair_audit(
            db,
            current_user,
            "updated",
            {
                "id": str(flow.id),
                "name": flow.name,
                "fields": sorted(changes),
                "repair_request_id": str(body.request_id),
                "revision": revision_after,
            },
        )
        row = run_repair.record(
            db,
            row,
            state="saved",
            revision_after=revision_after,
            save_audit_id=save_audit_id,
        )

    trigger_service = FlowTriggerService(db, dispatch_from_worker=True)
    error: Optional[str] = None
    try:
        # A save commits separately. Recheck admission after that boundary and
        # bind insertion to the revision under the trigger service's share lock.
        if not has_permission(current_user, "execute_flows", db):
            raise PermissionError("Run access was revoked.")
        if changes and (evidence["target"] or body.check == "signin"):
            after: list[str] = []
            confirmed = _check_repair(
                db, current_user, flow, original, trigger, body, after
            )
            if after or confirmed != evidence:
                raise PermissionError(after[0] if after else REPAIR_STALE)
        if not has_permission(current_user, "execute_flows", db) or not filter_viewable(
            db, current_user, VISIBLE_FLOW, [flow]
        ):
            raise PermissionError("Run access was revoked.")
        result = run_async(
            trigger_service.trigger_flow(
                expected_revision=parse_if_match(flow_etag(revision_after))
                if revision_after is not None
                else None,
                manual_repair=not changes and _controller_retry(original),
                flow_id=flow.id,
                test_mode=False,
                trigger_event_data=trigger,
                retry_of_execution_id=original.id,
                triggered_by=_display_name(current_user),
                authorization_context=AuthorizationContext(
                    account_id=current_user.account_id, db=db, user=current_user
                ),
            )
        )
    except FlowRevisionMismatchError:
        error = REPAIR_STALE
    except PermissionError as exc:
        error = str(exc)
    except ReadOnlyHumanTriggerError:
        error = review_checks.REPAIR_READ_ONLY
    except RunnerCapabilityError:
        error = review_checks.REPAIR_RUNNER_UNAVAILABLE
    except (TriageControllerError, RepairRetryConflictError, FlowRetiredError) as exc:
        error = str(exc)
    except ModelCredentialsRejectedError as exc:
        detail = exc.to_detail()
        error = str(detail.get("message") if isinstance(detail, dict) else detail)
    except ModelRoutingError as exc:
        error = str(exc)
    except FlowHaltActiveError:
        error = "Runs are halted for this account."
    if error is not None:
        db.rollback()
        row = run_repair.record(
            db,
            row,
            state="retry_failed",
            error=error
            if not changes
            else f"Change saved. Run did not start. {error}".strip(),
        )
        return _repair_receipt(row)

    retry_audit_id = _repair_audit(
        db,
        current_user,
        "retried",
        {
            "id": result["id"],
            "flow_id": str(flow.id),
            "retry_of_execution_id": str(original.id),
            "repair_request_id": str(body.request_id),
        },
    )
    row = run_repair.record(
        db,
        row,
        state="started",
        child_execution_id=uuid.UUID(str(result["id"])),
        retry_audit_id=retry_audit_id,
    )
    return _repair_receipt(row)


@router.get(
    "/flows/{flow_id}", response_model=schemas.FlowResponse | CiFlowPreflightRead
)
@require_permission("view_flows", ci_action=CiAction.TRIGGER)
def read_flow(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: models.User | CiAuthorizationContext = Depends(get_current_actor),
    response: Response = None,  # type: ignore[assignment]
) -> models.Flow | CiFlowPreflightRead:
    """Get flow by ID.

    The ``ETag`` header carries the flow's configuration revision; send it
    back as ``If-Match`` to make a later write or trigger conditional.
    A restricted CI identity with ``flow:trigger`` receives only the id and
    executor eligibility of its bound flow; all human configuration is omitted.
    """
    if isinstance(current_user, CiAuthorizationContext):
        from preloop.models.crud import crud_ci_principal
        from preloop.services.ci_execution import _review_flow
        from preloop.services.model_executor_eligibility import (
            flow_executor_eligibility,
        )

        if flow_id != current_user.flow_id:
            raise HTTPException(403, "Restricted CI flow denied")
        try:
            crud_ci_principal.authorize(
                db, context=current_user, action=CiAction.TRIGGER
            )
            flow = _review_flow(db, current_user)
        except PermissionError:
            raise HTTPException(403, "Restricted CI flow denied") from None
        except FlowHaltActiveError:
            raise _halted_response() from None
        set_flow_etag(response, getattr(flow, "config_revision", None))
        return CiFlowPreflightRead(
            id=flow.id, executor_eligibility=flow_executor_eligibility(db, flow)
        )
    flow = crud_flow.get(db=db, id=flow_id, account_id=current_user.account_id)
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(status_code=404, detail="Flow not found")
    from preloop.models.crud import flow_state
    from preloop.services.ci_health.ledger import LEDGER_KEY

    # The same lifetime counts the list carries. The detail page shows ten
    # recent runs and has to be able to say how many there are in total; a
    # link that reads "View all executions" over 95 of them tells the operator
    # nothing about whether it is worth the click.
    owner = own_work_user_id(db, current_user)
    visible_runs = owner is None or bool(flow.created_by_user_id == owner)
    cost_visible = visible_runs and work_selection.holds_permission(
        db, current_user, "view_cost"
    )
    # The page states its cost for the last 30 days; failures use the same.
    recent_since = datetime.now(timezone.utc) - timedelta(days=30)
    stats = (
        crud_flow_execution.get_execution_stats_for_flows(
            db,
            [flow.id],
            include_lifetime_usage=cost_visible,
            recent_since=recent_since,
        )
        if visible_runs
        else []
    )
    stat = stats[0] if stats else None
    flow.execution_stats = (
        {
            "total_execs": int(getattr(stat, "total_execs", 0) or 0),
            "running_execs": int(getattr(stat, "running_execs", 0) or 0),
            "last_seen_at": (
                stat.last_seen_at.isoformat()
                if stat and getattr(stat, "last_seen_at", None)
                else None
            ),
            "runs": int(getattr(stat, "lifetime_runs", 0) or 0),
            "failed": int(getattr(stat, "lifetime_failed", 0) or 0),
            "recent_days": 30,
            "recent_runs": int(getattr(stat, "recent_runs", 0) or 0),
            "recent_failed": int(getattr(stat, "recent_failed", 0) or 0),
            "has_ci_health": flow_state.has_state(
                db, account_id=current_user.account_id, flow_id=flow.id, key=LEDGER_KEY
            ),
            "first_execution_id": crud_flow_execution.first_run_id(db, flow_id=flow.id)
            if stat and getattr(stat, "lifetime_runs", 0)
            else None,
            "estimated_cost": float(stat.estimated_cost)
            if cost_visible and stat and getattr(stat, "has_priced_usage", False)
            else None,
            "unpriced_requests": getattr(stat, "lifetime_unpriced", None)
            if cost_visible
            else None,
            "token_usage": getattr(stat, "token_usage", None) if cost_visible else None,
        }
        if visible_runs
        else None
    )
    skips = (
        crud.crud_event.recent_flow_commit_skips(
            db, account_id=current_user.account_id, flow_id=flow.id
        )
        if visible_runs
        else []
    )
    flow.recent_commit_trigger_skips = [
        {**event.event_data, "timestamp": event.timestamp} for event in skips
    ]
    from preloop.models.crud.server_access import flow_views

    set_flow_etag(response, getattr(flow, "config_revision", None))
    return flow_views(
        db,
        current_user,
        [_with_config_warnings(db, flow, account_id=current_user.account_id)],
    )[0]


@router.get("/flows/{flow_id}/review-cost")
@require_permission("view_flows")
def read_flow_review_cost(
    *,
    response: Response,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    days: int = Query(default=30, ge=1, le=365),
    tz: str | None = Query(default=None, max_length=64),
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """Cost per posted review over a range, with its numerator and denominator.

    Review and run averages include their denominators and pricing gaps.

    Args:
        response: Private response headers.
        db: Database session.
        flow_id: Reviewer flow.
        days: Range in days, ending now.
        tz: IANA zone of the reader. When given, attempts and priced cost are
            also returned per local calendar day, with the exact range.
        current_user: Caller.

    Returns:
        Range, cost, attempts, posted reviews, unpriced requests, completeness,
        ``per_review`` and the first and latest posted receipts in range.

    Raises:
        HTTPException: 404 for an unseen flow, 403 without cost access, 422
            for an unknown time zone.
    """
    from preloop.models.crud import crud_tracker
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from preloop.services.flow_cost import review_cost

    response.headers["Cache-Control"] = "private, no-store"
    if tz is not None:
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(422, "Unknown time zone") from None
    flow = crud_flow.get(db, id=flow_id, account_id=current_user.account_id)
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(status_code=404, detail="Flow not found")
    owner = own_work_user_id(db, current_user)
    if owner is not None and flow.created_by_user_id != owner:
        raise HTTPException(404, "Flow not found")
    if not work_selection.holds_permission(db, current_user, "view_cost"):
        raise HTTPException(403, "Cost access required")
    tracker = None
    if flow.trigger_event_source and _is_uuid(flow.trigger_event_source):
        tracker = crud_tracker.get(
            db,
            id=uuid.UUID(str(flow.trigger_event_source)),
            account_id=str(current_user.account_id),
        )
    return review_cost(
        db,
        account_id=current_user.account_id,
        flow_id=flow_id,
        tracker=tracker,
        reviewer=bool(
            ((flow.git_clone_config or {}).get("review_publication") or {}).get(
                "required"
            )
        ),
        can_view_projects=work_selection.holds_permission(
            db, current_user, "view_projects"
        ),
        days=days,
        timezone=tz,
    )


@router.post(
    "/flows/{flow_id}/webhook-secret/rotate",
    response_model=schemas.FlowResponse,
    responses=CONDITIONAL_RESPONSES,
)
@require_permission("edit_flows")
def rotate_flow_webhook_secret(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
    response: Response = None,  # type: ignore[assignment]
) -> schemas.FlowResponse:
    """Rotate an ingress secret and return its new value once.

    Args:
        db: Active database session.
        flow_id: Flow owned by the caller's account.
        current_user: User performing the rotation.
        if_match: Optional revision precondition, checked under the row lock.
        response: Carries the new ETag.

    Returns:
        Flow metadata with the new webhook_secret, shown only in this response.

    Raises:
        HTTPException: 404 for an inaccessible flow, 400 without a webhook
            trigger or for a malformed If-Match, 403 without edit_flows
            permission, or 412 when If-Match names another revision.
    """
    ensure_permission_in_oss(db, current_user, "edit_flows")
    condition = if_match_condition(if_match)
    flow = crud_flow.get(
        db=db,
        id=flow_id,
        account_id=current_user.account_id,
        for_update=condition is not None,
    )
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    require_flow_revision(condition, flow)
    if flow.trigger_event_source != "webhook":
        raise HTTPException(status_code=400, detail="Flow has no webhook trigger")
    secret = secrets.token_urlsafe(32)
    flow = crud_flow.rotate_webhook_secret(db, db_obj=flow, secret=secret)
    log_config_change(
        db,
        user=current_user,
        config_type="flow",
        action="webhook_secret_rotated",
        new_value={"id": str(flow.id), "name": flow.name},
    )
    rotated = schemas.FlowResponse.model_validate(
        _with_config_warnings(db, flow, account_id=current_user.account_id)
    )
    rotated.webhook_secret = secret
    set_flow_etag(response, getattr(flow, "config_revision", None))
    return rotated


def prepare_flow_update(
    *, db: Session, flow: models.Flow, flow_in: schemas.FlowUpdate, current_user: User
) -> None:
    """Validate and normalize an update against the caller's locked flow.

    Only the input model is modified. Callers decide whether to persist it.
    """
    from preloop.services.flow_conversations import interactive_settings
    from preloop.services.approval_window import APPROVAL_WINDOW_MIN_SECONDS

    if {"allowed_mcp_servers", "allowed_mcp_tools"} & flow_in.model_fields_set:
        from preloop.models.crud.server_access import flow_views

        visible = flow_views(db, current_user, [flow])[0]
        if (
            visible.allowed_mcp_servers != flow.allowed_mcp_servers
            or visible.allowed_mcp_tools != flow.allowed_mcp_tools
        ):
            raise HTTPException(
                409,
                "This flow has unavailable tools. Its tool selection cannot be replaced.",
            )
    window = flow_in.approval_window_seconds
    if window is not None and window < APPROVAL_WINDOW_MIN_SECONDS:
        if window != flow.approval_window_seconds:
            raise HTTPException(422, "Choose at least five minutes or inherit.")

    try:
        interactive_settings(
            flow_in.agent_type or flow.agent_type,
            flow_in.agent_config
            if flow_in.agent_config is not None
            else flow.agent_config,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    # Omission preserves the harness, but an explicit null cannot be stored
    # in Flow.agent_type. Reject it before any harness-specific validation.
    if "agent_type" in flow_in.model_fields_set and flow_in.agent_type is None:
        raise HTTPException(status_code=422, detail="agent_type cannot be null")

    # Security: Prevent modifying source_preset_id during update
    # The preset link should only be set during creation (via clone_preset or create)
    # Allowing arbitrary changes could let users pull content from other accounts' flows
    # We forcibly preserve the existing source_preset_id to prevent any modification,
    # including unlinking by setting to None.
    flow_in.source_preset_id = flow.source_preset_id

    # A per-run limit sent without an agent_config (the flow form's spend
    # limit and iteration fields) is merged onto the stored agent_config:
    # agent_config is replaced whole on update, so building one from the
    # limits alone would drop every other setting in it.
    limit_values = {
        name: getattr(flow_in, name)
        for name in FLOW_LIMIT_FIELDS
        if name in flow_in.model_fields_set
    }
    if limit_values and flow_in.agent_config is None:
        try:
            flow_in.agent_config = apply_flow_limit_fields(
                flow.agent_config if isinstance(flow.agent_config, dict) else {},
                limit_values,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    source_id = getattr(flow, "source_preset_id", None)
    source_preset = None
    if isinstance(source_id, uuid.UUID):
        source_preset = crud_flow.get(db=db, id=source_id)
        agent_config = (
            flow_in.agent_config
            if flow_in.agent_config is not None
            else flow.agent_config
        )
        _reject_unsupported_persistent_preset(agent_config, source_preset)

    # Check for name uniqueness if name is being changed
    # Note: We intentionally allow flows to have the same name as global presets
    if flow_in.name and flow_in.name != flow.name:
        existing_in_account = crud_flow.get_by_name_and_account(
            db, name=flow_in.name, account_id=current_user.account_id
        )
        if existing_in_account and str(existing_in_account.id) != str(flow.id):
            raise HTTPException(
                status_code=400,
                detail=f"A flow with name '{flow_in.name}' already exists in your account",
            )

    # Security check: Only superusers can configure custom commands
    if flow_in.custom_commands and flow_in.custom_commands.enabled:
        if not current_user.is_superuser:
            raise HTTPException(
                status_code=403,
                detail="Only administrators can configure custom commands for security reasons",
            )

    # Schedule triggers must always keep a valid cron schedule_config
    effective_source = (
        flow_in.trigger_event_source
        if "trigger_event_source" in flow_in.model_fields_set
        else flow.trigger_event_source
    )
    if "trigger_event_source" in flow_in.model_fields_set or flow_in.is_enabled is True:
        _reject_invalid_tracker_trigger_source(
            db, effective_source, current_user.account_id
        )
    # Reject a schedule_config sent for a flow whose (effective) trigger
    # source is not 'schedule' - it would be stored but never reconciled.
    if flow_in.schedule_config and effective_source != "schedule":
        raise HTTPException(
            status_code=400,
            detail="schedule_config is only valid when trigger_event_source "
            "is 'schedule'",
        )
    if effective_source == "schedule":
        effective_schedule = (
            flow_in.schedule_config
            if "schedule_config" in flow_in.model_fields_set
            else flow.schedule_config
        )
        if not effective_schedule:
            raise HTTPException(
                status_code=400,
                detail="schedule_config is required for schedule triggers",
            )
        _reject_schedule_without_runs(
            effective_schedule,
            stored=flow.schedule_config
            if flow.trigger_event_source == "schedule"
            else None,
        )
        if flow_in.trigger_event_source == "schedule":
            flow_in.trigger_event_types = ["schedule"]

    # Flow chaining (#1417): validated only when this update touches the
    # source or the trigger config, so an unrelated edit of a chained flow
    # whose upstream was since deleted still saves (config_warnings says so).
    if (
        "trigger_event_source" in flow_in.model_fields_set
        or "trigger_config" in flow_in.model_fields_set
    ):
        effective_trigger_config = (
            flow_in.trigger_config
            if "trigger_config" in flow_in.model_fields_set
            else flow.trigger_config
        )
        normalised_trigger_config = _validated_chain_trigger(
            db,
            trigger_event_source=effective_source,
            trigger_config=effective_trigger_config,
            account_id=current_user.account_id,
            flow_id=flow.id,
            flow=_chain_downstream_view(flow, flow_in),
        )
        if effective_source == "flow_execution":
            flow_in.trigger_config = normalised_trigger_config
            flow_in.trigger_event_types = ["flow_execution_finished"]

    # Webhook triggers need a secret to build the trigger URL. The create
    # path auto-generates one, but flows switched to a webhook trigger
    # later (e.g. cloned presets, which start with no trigger) ended up
    # with webhook_config=None: the console never shows a webhook URL and
    # the flow is untriggerable. Mirror the create-path behavior here.
    existing_secret = (flow.webhook_config or {}).get("webhook_secret")
    if (
        flow_in.webhook_config is not None
        and "employee_secret" not in flow_in.webhook_config.model_fields_set
    ):
        flow_in.webhook_config = flow_in.webhook_config.model_copy(
            update={
                "employee_secret": (flow.webhook_config or {}).get("employee_secret")
            }
        )
    if (
        flow_in.webhook_config is not None
        and "signing_secret" not in flow_in.webhook_config.model_fields_set
    ):
        # Omitted keeps the stored signing secret; an explicit null clears it
        # and turns signature checking off (#1415).
        stored_signing_secret = (flow.webhook_config or {}).get("signing_secret")
        if stored_signing_secret:
            flow_in.webhook_config = flow_in.webhook_config.model_copy(
                update={"signing_secret": stored_signing_secret}
            )
    if flow_in.webhook_config is not None and not flow_in.webhook_config.webhook_secret:
        # A client updating another webhook_config key (for example
        # supersede_on_update) does not resend the secret: keep it.
        if existing_secret:
            flow_in.webhook_config = flow_in.webhook_config.model_copy(
                update={"webhook_secret": existing_secret}
            )
    if (
        effective_source == "webhook"
        and not existing_secret
        and not (flow_in.webhook_config and flow_in.webhook_config.webhook_secret)
    ):
        flow_in.webhook_config = (
            flow_in.webhook_config
            or schemas.WebhookConfig(**(flow.webhook_config or {}))
        ).model_copy(update={"webhook_secret": secrets.token_urlsafe(32)})

    # Detect customization for template-tracked flows
    # If the user modifies the prompt or tools, mark them as customized
    # so they won't be auto-updated when the source preset changes
    if flow.source_preset_id:
        # Check if prompt is being changed
        if flow_in.prompt_template is not None:
            new_prompt_hash = compute_content_hash(flow_in.prompt_template)
            if new_prompt_hash != flow.source_prompt_hash:
                # User is customizing the prompt
                flow_in.prompt_customized = True
                # Clear update notification since they're making their own changes
                flow_in.preset_update_available = False

        track_preset_tool_update(flow_in, flow, source_preset)

    _reject_invalid_native_result(
        flow_in.agent_config if flow_in.agent_config is not None else flow.agent_config,
        flow_in.result_schema
        if "result_schema" in flow_in.model_fields_set
        else flow.result_schema,
        flow_in.validate_result
        if flow_in.validate_result is not None
        else flow.validate_result,
    )
    _reject_invalid_platform_review(
        db,
        account_id=current_user.account_id,
        git_clone_config=(
            flow_in.git_clone_config
            if "git_clone_config" in flow_in.model_fields_set
            else flow.git_clone_config
        ),
        result_schema=(
            flow_in.result_schema
            if "result_schema" in flow_in.model_fields_set
            else flow.result_schema
        ),
        validate_result=(
            flow_in.validate_result
            if "validate_result" in flow_in.model_fields_set
            and flow_in.validate_result is not None
            else flow.validate_result
        ),
        trigger_event_source=(
            flow_in.trigger_event_source
            if "trigger_event_source" in flow_in.model_fields_set
            else flow.trigger_event_source
        ),
        trigger_event_types=(
            flow_in.trigger_event_types
            if "trigger_event_types" in flow_in.model_fields_set
            else flow.trigger_event_types
        ),
        trigger_project_ids=(
            flow_in.trigger_project_ids
            if "trigger_project_ids" in flow_in.model_fields_set
            else flow.trigger_project_ids
        ),
        webhook_config=(
            flow_in.webhook_config
            if "webhook_config" in flow_in.model_fields_set
            else flow.webhook_config
        ),
    )

    def _after_save(field: str) -> Any:
        if field in flow_in.model_fields_set:
            return getattr(flow_in, field)
        return getattr(flow, field)

    _reject_unrunnable_read_only_review(
        git_clone_config=_after_save("git_clone_config"),
        agent_type=_after_save("agent_type"),
        agent_config=_after_save("agent_config"),
        runner_pool=_after_save("runner_pool"),
        allowed_mcp_servers=_after_save("allowed_mcp_servers"),
        allowed_mcp_tools=_after_save("allowed_mcp_tools"),
    )

    _stamp_platform_review(flow_in.git_clone_config, flow.git_clone_config)

    if flow_in.agent_config is not None:
        try:
            validate_stored_model_routing(
                db, flow_in.agent_config, current_user.account_id
            )
        except (ModelRoutingError, RunnerCapabilityError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        validate_model_fallbacks(
            db,
            _after_save("agent_config"),
            account_id=current_user.account_id,
            creator_id=getattr(flow, "created_by_user_id", None),
            agent_type=_after_save("agent_type"),
            ai_model_id=_after_save("ai_model_id"),
        )
        approve_review_route(db, flow_in, current_user.account_id, existing=flow)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Only validate the allowlist when this write carries one: an update that
    # does not mention callable_flows leaves the stored list alone, and an
    # explicit null or [] revokes it (which always validates).
    if "callable_flows" in flow_in.model_fields_set:
        try:
            validate_callable_flows(
                db,
                callable_flows=flow_in.callable_flows,
                account_id=current_user.account_id,
                flow_id=flow.id,
                flow_name=flow_in.name or flow.name,
            )
        except CallableFlowsError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    _validate_flow_model_binding(
        db,
        flow_in.agent_type
        if "agent_type" in flow_in.model_fields_set
        else flow.agent_type,
        flow_in.ai_model_id
        if "ai_model_id" in flow_in.model_fields_set
        else flow.ai_model_id,
        current_user.account_id,
    )
    _reject_host_exec_flow(
        agent_type=(
            flow_in.agent_type if flow_in.agent_type is not None else flow.agent_type
        ),
        agent_config=(
            flow_in.agent_config
            if flow_in.agent_config is not None
            else flow.agent_config
        ),
        runner_pool=(
            flow_in.runner_pool
            if "runner_pool" in flow_in.model_fields_set
            else flow.runner_pool
        ),
        git_clone_config=(
            flow_in.git_clone_config
            if flow_in.git_clone_config is not None
            else flow.git_clone_config
        ),
        custom_commands=(
            flow_in.custom_commands
            if flow_in.custom_commands is not None
            else flow.custom_commands
        ),
        db=db,
        account_id=current_user.account_id,
        current_user=current_user,
        uses_mcp=bool(
            (
                flow_in.allowed_mcp_tools
                if flow_in.allowed_mcp_tools is not None
                else flow.allowed_mcp_tools
            )
            or (
                flow_in.allowed_mcp_servers
                if flow_in.allowed_mcp_servers is not None
                else flow.allowed_mcp_servers
            )
        ),
    )


def _validate_updated_precheck(
    db: Session, current_user: User, flow: models.Flow, flow_in: schemas.FlowUpdate
) -> None:
    """Check the same effective precondition on preview and conditional save."""
    sent = flow_in.model_fields_set
    if sent & {"precheck", "trigger_project_ids", "git_clone_config"} or (
        "is_enabled" in sent and flow_in.is_enabled is True and not flow.is_enabled
    ):
        # The scope is the flow after the save: a sent field replaces the
        # stored one, an omitted field keeps it.
        _reject_invalid_precheck(
            db,
            account_id=current_user.account_id,
            precheck=flow_in.precheck if "precheck" in sent else flow.precheck,
            trigger_project_ids=(
                flow_in.trigger_project_ids
                if "trigger_project_ids" in sent
                else flow.trigger_project_ids
            ),
            git_clone_config=(
                flow_in.git_clone_config
                if "git_clone_config" in sent
                else flow.git_clone_config
            ),
        )


class FlowEditPreviewRequest(BaseModel):
    """An unsaved edit, exactly as ``PUT /flows/{id}`` would receive it."""

    changes: schemas.FlowUpdate


@router.post(
    "/flows/{flow_id}/edit-preview",
    responses=CONDITIONAL_RESPONSES,
)
@require_permission("edit_flows")
def preview_flow_edit(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    body: FlowEditPreviewRequest,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
) -> Dict[str, Any]:
    """Review an unsaved edit before it is saved. Writes nothing.

    The draft passes the same validation as a save. The response lists the
    changed settings (secret values hidden, nested keys a save would drop
    shown as removed), the repositories the flow reaches before and after,
    and, when its tools change, up to five sample calls decided as a run of
    the draft would make them.

    Args:
        db: Database session; nothing is written.
        flow_id: Flow to edit.
        body: The draft fields.
        current_user: Caller; needs ``edit_flows``.
        if_match: The revision the draft started from. 412 when the flow has
            moved on, so the person compares again before saving.

    Returns:
        ``revision``, ``changes``, ``repositories``, ``repository_total``,
        ``access_changed``, ``samples`` and ``unknowns``.
    """
    from preloop.api.endpoints.effective_access import SampleView, _view
    from preloop.services.flow_edit_preview import review_edit

    from preloop.models.crud import tool_sets
    from preloop.services.work_selection import holds_permission

    response.headers["Cache-Control"] = "private, no-store"
    ensure_permission_in_oss(db, current_user, "edit_flows")
    condition = if_match_condition(if_match)
    flow = crud_flow.get(db=db, id=flow_id, account_id=current_user.account_id)
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(status_code=404, detail="Flow not found")
    require_flow_revision(condition, flow)
    draft = body.changes.model_copy(deep=True)
    # Validation only normalizes the copied input; the stored row is untouched.
    prepare_flow_update(db=db, flow=flow, flow_in=draft, current_user=current_user)
    _validate_updated_precheck(db, current_user, flow, draft)
    # Compare what the person sent, with the values a save would store. A
    # field the normalization adds on its own (a webhook secret generated
    # for a flow that has none) is not their change.
    normalized = jsonable_encoder(draft.model_dump(mode="json", exclude_unset=True))
    sent = {
        k: v
        for k, v in normalized.items()
        if k in body.changes.model_fields_set
        or k in {"trigger_event_types", "schedule_config"}
    }
    # FlowUpdate excludes the public limit fields from serialization. Keep
    # explicit edits (including clears) without treating the merged config
    # as a replacement supplied by the editor.
    for field in FLOW_LIMIT_FIELDS.keys() & body.changes.model_fields_set:
        sent[field] = getattr(draft, field)
    review = review_edit(
        db,
        account_id=current_user.account_id,
        flow=flow,
        sent=sent,
        can_preview=tool_sets.can_manage(db, current_user)
        and holds_permission(db, current_user, "view_policies")
        and holds_permission(db, current_user, "view_tools"),
        can_view_projects=holds_permission(db, current_user, "view_projects"),
    )
    samples = [
        SampleView(
            tool_id=s.tool_id,
            tool_name=s.tool_name,
            server_name=s.server_name,
            reason=s.reason,
            read_only=s.read_only,
            preview=_view(db, current_user, s.preview),
        ).model_dump(mode="json")
        for s in review.samples
    ]
    return {
        "revision": review.revision,
        "changes": [
            {"field": c.field, "before": c.before, "after": c.after, "kind": c.kind}
            for c in review.changes
        ],
        "repositories": [
            {"id": r.id, "name": r.name, "change": r.change}
            for r in review.repositories
        ],
        "repository_total": review.repository_total,
        "access_changed": review.access_changed,
        "samples": samples,
        "unknowns": review.unknowns,
    }


@router.put(
    "/flows/{flow_id}",
    response_model=schemas.FlowResponse,
    responses=CONDITIONAL_RESPONSES,
)
@require_permission("edit_flows")
def update_flow(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    flow_in: schemas.FlowUpdate,
    current_user: User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
    response: Response = None,  # type: ignore[assignment]
):
    """Update a flow.

    Top-level fields that are sent replace the stored value; fields that are
    omitted are kept. A nested object that is sent (``agent_config``,
    ``git_clone_config``, ``webhook_config``, ``result_schema``,
    ``custom_commands``, ``schedule_config``, ``notifications``) replaces the
    stored object whole, except that omitted webhook secrets are kept and the
    run-limit fields merge into ``agent_config``.

    With ``If-Match`` the update is conditional: it is applied only when the
    flow is still at that revision, checked under the row lock, and refused
    with 412 otherwise. The response's ``ETag`` is the new revision.
    """
    ensure_permission_in_oss(db, current_user, "edit_flows")
    condition = if_match_condition(if_match)
    # Settings saves preserve omitted credentials from the current locked row,
    # so a concurrent rotation cannot be undone by a stale ORM snapshot. The
    # same lock makes the If-Match check and the write one atomic step.
    flow = crud_flow.get(
        db=db, id=flow_id, account_id=current_user.account_id, for_update=True
    )
    if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(status_code=404, detail="Flow not found")
    require_flow_revision(condition, flow)

    prepare_flow_update(db=db, flow=flow, flow_in=flow_in, current_user=current_user)
    _validate_updated_precheck(db, current_user, flow, flow_in)
    existing_secret = (flow.webhook_config or {}).get("webhook_secret")
    old_enabled = flow.is_enabled
    from preloop.services.flow_result_schema import ResultSchemaError

    webhook_secret_changed = bool(
        existing_secret
        and flow_in.webhook_config
        and flow_in.webhook_config.webhook_secret
        and flow_in.webhook_config.webhook_secret != existing_secret
    )
    existing_signing_secret = (flow.webhook_config or {}).get("signing_secret")
    signing_secret_changed = bool(
        "webhook_config" in flow_in.model_fields_set
        and flow_in.webhook_config is not None
        and (flow_in.webhook_config.signing_secret or None)
        != (existing_signing_secret or None)
    )
    signing_secret_now_set = bool(
        flow_in.webhook_config and flow_in.webhook_config.signing_secret
    )
    try:
        flow = crud_flow.update(
            db=db, db_obj=flow, flow_in=flow_in, account_id=current_user.account_id
        )
    except ResultSchemaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if signing_secret_changed:
        log_config_change(
            db,
            user=current_user,
            config_type="flow",
            action="webhook_signing_secret_changed",
            new_value={
                "id": str(flow.id),
                "name": flow.name,
                "signing_secret_set": signing_secret_now_set,
            },
        )

    if webhook_secret_changed:
        log_config_change(
            db,
            user=current_user,
            config_type="flow",
            action="webhook_secret_rotated",
            new_value={"id": str(flow.id), "name": flow.name},
        )

    # Determine if this was an enable/disable toggle
    update_fields = flow_in.model_dump(exclude_unset=True)
    if "is_enabled" in update_fields and update_fields["is_enabled"] != old_enabled:
        action = "enabled" if flow.is_enabled else "disabled"
    else:
        action = "updated"

    log_config_change(
        db,
        user=current_user,
        config_type="flow",
        action=action,
        new_value={"id": str(flow.id), "name": flow.name},
    )

    set_flow_etag(response, getattr(flow, "config_revision", None))
    from preloop.models.crud.server_access import flow_views

    return flow_views(
        db,
        current_user,
        [_with_config_warnings(db, flow, account_id=current_user.account_id)],
    )[0]


_FLOW_DELETE_DESCRIPTION = """Delete a flow and its execution history.

Deleting a flow also deletes all of its executions, together with their
logs, artifacts, issue cost attribution rows and other per-execution
records. API usage rows (including their cost columns) are kept, with the
flow and execution links cleared. Export anything you need first, or
disable the flow instead of deleting it.

The delete is refused with 409 and nothing is changed when:

* an execution of the flow is still running (stop it first), or
* another record keeps a restricting reference to the flow: a CI identity
  bound to the flow, a security maintenance release that uses it as its
  audit, implementation or recheck flow, or a security maintenance baseline
  whose audit evidence is one of the flow's executions. References are never
  revoked or detached as a side effect of the delete. Retire CI identities
  explicitly with ``POST /api/v1/ci-identities/{id}/retire``.
"""


#: Response header naming why a delete was refused.
DELETE_BLOCKER_HEADER = "X-Preloop-Delete-Blocker"


def _describe_delete_blockers(blockers: FlowDeleteBlockers) -> str:
    """Build an actionable 409 detail for references that block a delete."""
    parts = ["Flow cannot be deleted because other records reference it."]
    if blockers.ci_identities:
        names = ", ".join(
            f"'{ref.name}' ({ref.id}{'' if ref.is_active else ', disabled'})"
            for ref in blockers.ci_identities
        )
        parts.append(
            f"CI identities bound to this flow: {names}. To delete the flow, "
            "retire each identity with POST /api/v1/ci-identities/{id}/retire "
            "(this permanently disables it and revokes its keys; its history "
            "is kept) and retry. To keep the identities, disable the flow "
            'instead (PUT /api/v1/flows/{id} with {"is_enabled": false}).'
        )
    if blockers.security_maintenance_releases:
        names = ", ".join(
            f"'{ref.name}' ({ref.id})" for ref in blockers.security_maintenance_releases
        )
        parts.append(
            f"Security maintenance releases using this flow: {names}. Point "
            "them at another flow with PATCH "
            "/api/v1/security-maintenance/releases/{id} (audit_flow_id, "
            "implementation_flow_id, recheck_flow_id) and retry."
        )
    if blockers.security_maintenance_baselines:
        parts.append(
            f"{blockers.security_maintenance_baselines} security maintenance "
            "baseline(s) use an execution of this flow as audit evidence. "
            "Baselines are retained as evidence, so the flow cannot be "
            "deleted; disable it instead."
        )
    if blockers.other_account_references:
        parts.append(
            f"{blockers.other_account_references} reference(s) from other "
            "accounts also block the delete."
        )
    return " ".join(parts)


@router.delete(
    "/flows/{flow_id}",
    response_model=schemas.FlowResponse,
    description=_FLOW_DELETE_DESCRIPTION,
    responses={
        409: {
            "description": (
                "Running executions or references block the delete; nothing "
                "was changed. The X-Preloop-Delete-Blocker header carries the "
                "reason code: active_executions, references or "
                "reference_race."
            )
        }
    },
)
@require_permission("delete_flows")
def delete_flow(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    request: Request = None,  # type: ignore[assignment]
):
    """Delete a flow and its execution history.

    Executions of the flow are deleted with it (see ``_FLOW_DELETE_DESCRIPTION``).
    Running executions and restricting references (CI identities, security
    maintenance releases and baselines) are reported as 409 before anything
    is changed; they are never revoked or detached by this endpoint.

    Raises:
        HTTPException: 404 if the flow is not visible, 403 for built-in
            presets, 409 if the delete is blocked.
    """
    ensure_permission_in_oss(db, current_user, "delete_flows")
    import logging

    logger = logging.getLogger(__name__)

    # Log the delete attempt for debugging
    logger.info(
        f"Attempting to delete flow {flow_id} for account {current_user.account_id}"
    )

    # Check if flow exists and belongs to the user's account
    flow = crud_flow.get(db=db, id=flow_id, account_id=current_user.account_id)
    if not flow:
        # Flow not found with account filter - check if it exists at all for better error messaging
        flow_any = crud_flow.get(db=db, id=flow_id)
        if not flow_any:
            logger.warning(f"Flow {flow_id} not found in database")
            raise HTTPException(status_code=404, detail="Flow not found")
        else:
            logger.warning(
                f"Flow {flow_id} exists but doesn't belong to account {current_user.account_id} "
                f"(belongs to {flow_any.account_id}, is_preset={flow_any.is_preset})"
            )
            raise HTTPException(status_code=404, detail="Flow not found")

    if not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
        raise HTTPException(404, "Flow not found")

    from preloop.services.flow_deletion import (
        FlowDeleteRefusedError,
        FlowGoneError,
        delete_flow_checked,
    )

    try:
        response = delete_flow_checked(
            db, flow=flow, account_id=current_user.account_id, actor=current_user
        )
    except FlowGoneError:
        logger.info(f"Flow {flow_id} was already deleted by another request")
        raise HTTPException(status_code=404, detail="Flow not found") from None
    except FlowDeleteRefusedError as refused:
        logger.warning(f"Refusing to delete flow {flow_id}: {refused.status_code}")
        if request is not None:
            set_reason_code(request, refused.reason_code)
        raise HTTPException(
            status_code=refused.status_code,
            detail=refused.detail,
            headers={DELETE_BLOCKER_HEADER: refused.reason_code},
        ) from None

    logger.info(f"Successfully deleted flow {flow_id}")
    return response


#: Preset fields copied onto an existing flow by ``POST /flows/{id}/apply-preset``.
#: The flow keeps its identity, access grants and other settings.
PRESET_CONTENT_FIELDS = (
    "description",
    "icon",
    "prompt_template",
    "agent_type",
    "agent_config",
    "allowed_mcp_servers",
    "allowed_mcp_tools",
    "result_schema",
    "validate_result",
    "precheck",
)

#: Preset execution and trigger settings the endpoint keeps from the flow.
#: The preview reports differences in these settings, using schedule timing
#: and public webhook settings for the two nested configurations.
PRESET_KEPT_FIELDS = (
    "timeout_seconds",
    "approval_window_seconds",
    "is_enabled",
    "trigger_event_source",
    "trigger_event_types",
    "trigger_organization_id",
    "trigger_project_ids",
    "trigger_config",
    "webhook_config",
    "schedule_config",
    "ai_model_id",
    "runner_pool",
    "git_clone_config",
    "callable_flows",
    "custom_commands",
    "notifications",
    "review_instructions",
)

#: Schedule keys that set when a flow runs. The payload is the operator's.
SCHEDULE_TIMING_KEYS = (
    "type",
    "every",
    "unit",
    "expr",
    "cron",
    "at",
    "days",
    "timezone",
)


def _schedule_timing(schedule: Any) -> Optional[Dict[str, Any]]:
    """Return the timing part of a schedule config, or None without one."""
    if not isinstance(schedule, dict) or not schedule.get("type"):
        return None
    return {key: schedule[key] for key in SCHEDULE_TIMING_KEYS if key in schedule}


def _preset_schedule_update(flow: Any, preset: Any) -> Dict[str, Any]:
    """Return ``flow``'s schedule with the preset's timing and its own payload.

    Raises:
        HTTPException: 422 when the preset has no schedule or the flow is not
            triggered by a schedule.
    """
    timing = _schedule_timing(preset.schedule_config)
    if timing is None:
        raise HTTPException(status_code=422, detail="The preset has no schedule")
    if flow.trigger_event_source != "schedule":
        raise HTTPException(
            status_code=422,
            detail="apply_schedule needs a flow triggered by a schedule",
        )
    stored = flow.schedule_config if isinstance(flow.schedule_config, dict) else {}
    payload = stored.get("payload")
    if payload is None and isinstance(preset.schedule_config, dict):
        payload = preset.schedule_config.get("payload")
    return {**timing, **({"payload": payload} if payload is not None else {})}


def _not_applied(flow: Any, preset: Any, schedule_applied: bool) -> List[str]:
    """List preset execution settings that differ and were kept on the flow."""
    fields = []
    for field in PRESET_KEPT_FIELDS:
        value = getattr(preset, field, None)
        if value is None or (field == "schedule_config" and schedule_applied):
            continue
        current = getattr(flow, field, None)
        if field == "schedule_config":
            value, current = _schedule_timing(value), _schedule_timing(current)
        elif field == "webhook_config":
            defaults = WebhookConfigResponse().model_dump()
            value = {key: value.get(key, default) for key, default in defaults.items()}
            current = {
                key: (current or {}).get(key, default)
                for key, default in defaults.items()
            }
        if jsonable_encoder(value) != jsonable_encoder(current):
            fields.append(field)
    return fields


def _preset_content_update(flow: Any, preset: Any) -> schemas.FlowUpdate:
    """Build the update that applies a preset's content fields to ``flow``.

    Unset (None) preset fields are skipped, so a preset never clears a value.
    ``agent_config`` is merged: the preset's keys win, the flow's other keys
    (run limits, model routing) are kept.
    """
    values: Dict[str, Any] = {}
    for field in PRESET_CONTENT_FIELDS:
        value = getattr(preset, field, None)
        if value is None:
            continue
        if field == "agent_config":
            stored = flow.agent_config if isinstance(flow.agent_config, dict) else {}
            value = {**stored, **(value if isinstance(value, dict) else {})}
            # Run limits are the operator's, never the preset's.
            if "limits" in stored:
                value["limits"] = stored["limits"]
            else:
                value.pop("limits", None)
        values[field] = value
    return schemas.FlowUpdate.model_validate(values)


@router.post(
    "/flows/{flow_id}/apply-preset",
    response_model=ApplyPresetResponse,
    responses=CONDITIONAL_RESPONSES,
)
@require_permission("edit_flows")
def apply_preset_to_flow(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    body: ApplyPresetRequest,
    current_user: User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
    response: Response = None,  # type: ignore[assignment]
) -> ApplyPresetResponse:
    """Apply a preset's content to an existing flow.

    Copies the preset's prompt, description, icon, harness, agent settings,
    MCP server and tool allowlists, result schema and pre-check onto the
    flow. With ``apply_schedule`` the preset's schedule timing is adopted
    too, keeping the flow's schedule payload. The response lists the
    preset's schedule and differences in execution and trigger settings
    kept from the flow, such as its timeout and enabled state.
    ``agent_config`` is merged, with preset keys winning except for run limits.

    The change goes through the same validation as ``PUT /flows/{id}``, so it
    cannot grant anything a normal edit by the caller could not, bumps the
    flow revision and is recorded in the audit log as ``preset_applied``.
    With ``dry_run`` the update is validated and the diff returned, and
    nothing is saved. ``If-Match`` makes the apply conditional.

    Raises:
        HTTPException: 404 if the flow or preset is not visible, 412 on a
            stale ``If-Match``, 4xx when the result fails flow validation.
    """
    ensure_permission_in_oss(db, current_user, "edit_flows")
    condition = if_match_condition(if_match)
    flow = crud_flow.get(
        db=db,
        id=flow_id,
        account_id=current_user.account_id,
        for_update=not body.dry_run,
    )
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    require_flow_revision(condition, flow)

    preset = crud_flow.get(db=db, id=body.preset_id)
    if (
        not preset
        or not preset.is_preset
        or (
            preset.account_id is not None
            and str(preset.account_id) != str(current_user.account_id)
        )
    ):
        raise HTTPException(status_code=404, detail="Preset not found")

    flow_in = _preset_content_update(flow, preset)
    if body.apply_schedule:
        flow_in.schedule_config = _preset_schedule_update(flow, preset)
    _reject_unsupported_persistent_preset(flow_in.agent_config, preset)
    prepare_flow_update(db=db, flow=flow, flow_in=flow_in, current_user=current_user)

    changed: Dict[str, AppliedFieldChange] = {}
    for field in (*PRESET_CONTENT_FIELDS, "schedule_config"):
        if field not in flow_in.model_fields_set:
            continue
        before = jsonable_encoder(getattr(flow, field))
        after = jsonable_encoder(getattr(flow_in, field))
        if before != after:
            changed[field] = AppliedFieldChange(before=before, after=after)

    result = ApplyPresetResponse(
        flow_id=flow.id,
        preset_id=preset.id,
        dry_run=body.dry_run,
        changed_fields=changed,
        ignored_preset_limits=(
            preset.agent_config.get("limits")
            if isinstance(preset.agent_config, dict)
            and isinstance(preset.agent_config.get("limits"), dict)
            else None
        ),
        preset_schedule=_schedule_timing(preset.schedule_config),
        not_applied_fields=_not_applied(flow, preset, body.apply_schedule),
    )
    if body.dry_run:
        set_flow_etag(response, getattr(flow, "config_revision", None))
        return result

    from preloop.services.flow_result_schema import ResultSchemaError

    try:
        flow = crud_flow.update(
            db=db, db_obj=flow, flow_in=flow_in, account_id=current_user.account_id
        )
    except ResultSchemaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    log_config_change(
        db,
        user=current_user,
        config_type="flow",
        action="preset_applied",
        new_value={
            "id": str(flow.id),
            "name": flow.name,
            "preset_id": str(preset.id),
            "changed_fields": sorted(changed),
        },
    )
    set_flow_etag(response, getattr(flow, "config_revision", None))
    result.flow = schemas.FlowResponse.model_validate(
        _with_config_warnings(db, flow, account_id=current_user.account_id)
    )
    return result


@router.post(
    "/flows/{flow_id}/apply-preset-update",
    response_model=schemas.FlowResponse,
    responses=CONDITIONAL_RESPONSES,
)
@require_permission("edit_flows")
def apply_preset_update(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
    response: Response = None,  # type: ignore[assignment]
):
    """
    Apply pending preset update to a flow.

    This overwrites the flow's prompt and tools with the latest version
    from its source preset. Any customizations will be lost.

    Returns the updated flow.
    """
    ensure_permission_in_oss(db, current_user, "edit_flows")
    from preloop.services.flow_presets_service import apply_preset_update_to_flow

    condition = if_match_condition(if_match)
    # Check that flow belongs to user's account. The lock holds until the
    # service commits, so the If-Match check and the write are one step.
    flow = crud_flow.get(
        db=db,
        id=flow_id,
        account_id=current_user.account_id,
        for_update=condition is not None,
    )
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    require_flow_revision(condition, flow)

    if not flow.source_preset_id:
        raise HTTPException(
            status_code=400, detail="This flow is not linked to a preset template"
        )

    try:
        updated_flow = apply_preset_update_to_flow(db, flow_id)
        set_flow_etag(response, getattr(updated_flow, "config_revision", None))
        return updated_flow
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/flows/{flow_id}/dismiss-preset-update",
    response_model=schemas.FlowResponse,
    responses=CONDITIONAL_RESPONSES,
)
@require_permission("edit_flows")
def dismiss_preset_update(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None, alias="If-Match", description=IF_MATCH_DESCRIPTION
    ),
    response: Response = None,  # type: ignore[assignment]
):
    """
    Dismiss the preset update notification for a flow.

    The notification won't reappear until the source preset changes again.

    Returns the updated flow.
    """
    ensure_permission_in_oss(db, current_user, "edit_flows")
    from preloop.services.flow_presets_service import (
        dismiss_preset_update as dismiss_update,
    )

    condition = if_match_condition(if_match)
    # Check that flow belongs to user's account (locked for a conditional
    # dismiss, as for apply). Dismissing is not a configuration change and
    # keeps the revision.
    flow = crud_flow.get(
        db=db,
        id=flow_id,
        account_id=current_user.account_id,
        for_update=condition is not None,
    )
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    require_flow_revision(condition, flow)

    try:
        updated_flow = dismiss_update(db, flow_id)
        set_flow_etag(response, getattr(updated_flow, "config_revision", None))
        return updated_flow
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/webhooks/flows/{flow_id}/{webhook_secret}",
    responses={
        200: {
            "description": (
                "Execution triggered (or deduplicated to an existing running "
                "execution for the same repo + commit, see 'deduplicated')."
            )
        },
        202: {
            "description": (
                "Execution row was created but dispatch failed; poll "
                "execution_url or retry from the console. Do not re-send "
                "the webhook."
            )
        },
        400: {
            "description": (
                "Body is not valid JSON, including invalid UTF-8 or nesting "
                "too deep to parse. An empty body is accepted as {}. No "
                "execution is created. Also returned when the flow is "
                "disabled or is not a webhook trigger."
            )
        },
        401: {
            "description": (
                "The flow requires signed deliveries and the signature is "
                "missing, malformed, stale or wrong. No execution was created."
            )
        },
        422: {
            "description": (
                "Payload does not match the flow's trigger_config; no "
                "execution was created. Also returned for invalid request "
                "input (e.g. malformed flow_id)."
            )
        },
        500: {
            "description": (
                "No execution could be created (failure at/before the insert)."
            )
        },
    },
)
async def trigger_flow_via_webhook(
    *,
    db: Session = Depends(get_db),
    flow_id: uuid.UUID,
    webhook_secret: str,
    request: Request,
):
    """
    Trigger a flow via webhook (no authentication required - uses secret token in URL).

    This endpoint allows external services to trigger flows without authentication.
    Security is provided by the unguessable webhook_secret in the URL.

    Success responses carry a nested ``execution`` object with the same
    ``{id, status, flow_id}`` shape as ``POST /flows/{flow_id}/trigger``, plus
    flat ``execution_id``/``execution_status``/``execution_url`` fields and
    ``"status": "triggered"`` for backwards compatibility.

    Deduplication: redelivered payloads carrying the same commit SHA as a
    still-running execution of this flow return that execution with
    ``"deduplicated": true`` instead of creating a duplicate. Commit-less
    payloads (e.g. GlitchTip alerts) are coalesced on a resource key derived
    from ``webhook_config.dedupe_path`` or the default paths
    ``attachments.0.title_link`` / ``data.issue.id``; payloads with neither
    identity are never deduplicated.
    """
    # The webhook has no signed-in member to check the account for us.
    flow = crud_flow.get(db=db, id=flow_id, active_only=True)
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")

    # Verify this is a webhook trigger
    if flow.trigger_event_source != "webhook":
        raise HTTPException(
            status_code=400, detail="This flow is not configured for webhook triggers"
        )

    # Verify webhook secret
    if not flow.webhook_config or not compare_digest(
        (flow.webhook_config.get("webhook_secret") or "").encode(),
        webhook_secret.encode(),
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    _reject_retired(flow)
    # Check if flow is enabled
    if not flow.is_enabled:
        raise HTTPException(status_code=400, detail="Flow is disabled")

    webhook_config = flow.webhook_config or {}
    concurrency_config = webhook_config.get("concurrency") or {}
    if concurrency_config.get("mode") == "supersede":
        raise HTTPException(
            422, "Supersede mode requires a pull request tracker trigger"
        )
    native_ci = webhook_config.get("ci") is not None
    configured_admission = native_ci or webhook_config.get("concurrency") is not None
    webhook_revision = flow.config_revision if configured_admission else None

    # Read the raw body once; the signature covers these exact bytes.
    raw_body = await request.body()

    verified_delivery_key: Optional[str] = None
    if webhook_config.get("signing_secret"):
        import time as _time

        from preloop.services.flow_webhook_signature import verify_delivery
        from preloop.services.webhook_delivery_dedupe import (
            find_execution_for_delivery,
        )

        def _audit_rejection(reason: str) -> None:
            # Never the body, the signature value or the secret.
            crud.crud_audit_log.log_action(
                db,
                account_id=flow.account_id,
                user_id=None,
                action="flow_webhook_rejected",
                resource_type="flow",
                resource_id=str(flow.id),
                status="denied",
                ip_address=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"),
                details={
                    "reason": reason,
                    "scheme": webhook_config.get("signature_scheme") or "timestamp",
                    "header": webhook_config.get("signature_header")
                    or "X-Preloop-Signature",
                },
            )

        verification = verify_delivery(
            webhook_config, request.headers, raw_body, int(_time.time())
        )
        if not verification.ok or not verification.delivery_key:
            _audit_rejection(verification.reason or "bad_signature")
            raise HTTPException(status_code=401, detail="Invalid webhook signature")
        verified_delivery_key = verification.delivery_key
        replayed = find_execution_for_delivery(
            db,
            flow_id=flow.id,
            delivery_key=verified_delivery_key,
            signed=True,
            window_seconds=int(webhook_config.get("replay_window_seconds") or 300),
        )
        if replayed is not None:
            _audit_rejection("replayed")
            from preloop.config import settings as _settings

            return {
                "status": "triggered",
                "flow_id": str(flow_id),
                "deduplicated": True,
                "replayed": True,
                "execution": {
                    "id": str(replayed.id),
                    "status": replayed.status,
                    "flow_id": str(flow_id),
                },
                "execution_id": str(replayed.id),
                "execution_status": replayed.status,
                "execution_url": (
                    f"{_settings.preloop_url}/console/flows/executions/{replayed.id}"
                ),
            }

    # Parse webhook payload: empty is {}, malformed is a 400. A signed flow
    # verifies first, so an unsigned caller only ever learns 401.
    payload = parse_webhook_payload(raw_body)

    # Trigger flow execution with webhook payload
    import logging

    from fastapi.responses import JSONResponse

    from preloop.config import settings
    from preloop.services.flow_trigger_service import (
        FlowDispatchError,
        FlowTriggerService,
    )

    logger = logging.getLogger(__name__)
    trigger_service = FlowTriggerService(db)

    # Create event data from webhook payload
    event_data = {
        "source": "webhook",
        "type": "webhook",
        "payload": payload,
        "account_id": str(flow.account_id),
    }
    if verified_delivery_key:
        # Set here, never read from the body.
        event_data["signature_verified"] = True
        event_data["webhook_delivery_key"] = verified_delivery_key

    if native_ci:
        from preloop.models.schemas.flow import CIWebhookConfig
        from preloop.services.ci_flow_webhook import (
            CIWebhookAuthenticationError,
            CIWebhookFilterError,
            admit_delivery,
            ci_trigger_event,
            parse_delivery,
        )

        try:
            if not isinstance(payload, dict):
                raise HTTPException(422, "CI webhook payload must be a JSON object")
            delivery = parse_delivery(
                payload, request.headers, await request.body(), webhook_secret
            )
            if delivery is None:
                return {
                    "status": "ignored",
                    "flow_id": str(flow_id),
                    "reason": "not_completed_failure",
                }
            failure = await admit_delivery(
                db, flow, delivery, CIWebhookConfig.model_validate(webhook_config["ci"])
            )
        except CIWebhookAuthenticationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except CIWebhookFilterError as exc:
            return {"status": "ignored", "flow_id": str(flow_id), "reason": exc.reason}
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning(
                "CI webhook verification unavailable: %s", type(exc).__name__
            )
            raise HTTPException(503, "CI webhook verification unavailable") from exc
        if failure is None:
            return {
                "status": "ignored",
                "flow_id": str(flow_id),
                "reason": "not_current_failure",
            }
        event_data = ci_trigger_event(flow.account_id, failure)

    _reject_oversized_workspace_seeds(event_data)
    _reject_invalid_product_provenance(event_data)

    def _execution_url(execution_id: str) -> str:
        # Built from settings.preloop_url; self-hosted deployments where the
        # console lives on a different origin must set PRELOOP_URL (same
        # pattern as flow_orchestrator and agents/container).
        return f"{settings.preloop_url}/console/flows/executions/{execution_id}"

    def _response_body(
        execution_id: str,
        execution_status: str,
        *,
        status: str = "triggered",
        deduplicated: bool = False,
    ) -> Dict[str, Any]:
        # `execution` mirrors the /flows/{flow_id}/trigger response shape;
        # the flat execution_* fields and "status": "triggered" are kept for
        # backwards compatibility with existing webhook callers.
        return {
            "status": status,
            "flow_id": str(flow_id),
            "deduplicated": deduplicated,
            "execution": {
                "id": execution_id,
                "status": execution_status,
                "flow_id": str(flow_id),
            },
            "execution_id": execution_id,
            "execution_status": execution_status,
            "execution_url": _execution_url(execution_id),
        }

    # Enforce the addressed flow's trigger_config policy explicitly. Unlike
    # the old generic-matching path (process_event), a mismatch is an
    # explicit 422 rather than a silent skip that still reports success.
    if not trigger_service.matches_trigger_config(flow, event_data):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Webhook payload does not match trigger_config for flow "
                f"{flow_id}. Configured filter: {flow.trigger_config}. "
                "No execution was created. Adjust the payload or the flow's "
                "trigger_config."
            ),
        )

    # Preserve commit-SHA deduplication for direct triggers: a redelivered
    # webhook (at-least-once delivery, CI retries) for the same repo + commit
    # returns the EXISTING execution instead of creating a duplicate — and
    # never a bare skip.
    duplicate = (
        None
        if configured_admission
        else trigger_service.find_duplicate_execution(flow, event_data)
    )
    if duplicate is not None:
        logger.info(
            f"Webhook for flow {flow_id} deduplicated to existing execution "
            f"{duplicate.id} (status {duplicate.status})"
        )
        if verified_delivery_key:
            winner = trigger_service.commit_webhook_admission(
                flow_id=flow_id,
                execution_id=duplicate.id,
                verified_key=verified_delivery_key,
            )
            if winner is not None:
                _audit_rejection("replayed")
                return {
                    **_response_body(str(winner.id), winner.status, deduplicated=True),
                    "replayed": True,
                }
        return _response_body(str(duplicate.id), duplicate.status, deduplicated=True)

    # Trigger this specific flow directly. The flow was already resolved and
    # validated above (id + secret + enabled + webhook source) and its
    # trigger_config checked, so we must not route through generic event
    # matching (process_event), which can silently skip the flow or swallow
    # errors while this endpoint still reports success.
    try:
        result = await trigger_service.trigger_flow(
            flow_id=flow_id,
            test_mode=False,
            trigger_event_data=event_data,
            **({"webhook_revision": webhook_revision} if configured_admission else {}),
            **(
                {"verified_delivery_key": verified_delivery_key}
                if verified_delivery_key
                else {}
            ),
        )
    except FlowRevisionMismatchError as exc:
        raise HTTPException(
            409, "Flow configuration changed during webhook admission"
        ) from exc
    except ReadOnlyHumanTriggerError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ModelCredentialsRejectedError as exc:
        raise HTTPException(409, exc.to_detail()) from exc
    except (ModelRoutingError, RunnerCapabilityError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FlowHaltActiveError:
        # The account kill switch halts new executions (#157): nothing was
        # created, so a clean 403 (not 202/500) tells webhook senders this
        # trigger was deliberately refused, not lost.
        raise _halted_response()
    except FlowDispatchError as e:
        # The execution row was committed before dispatch failed: report 202
        # with the execution id so callers can poll, and do NOT claim that no
        # execution was created (a blind retry would duplicate it — though
        # commit-SHA dedup above also guards redelivery).
        logger.error(
            f"Webhook trigger for flow {flow_id} created execution {e.execution_id} but dispatch failed: {type(e).__name__}"
        )
        body = _response_body(e.execution_id, e.execution_status, status="accepted")
        body["detail"] = (
            f"Execution {e.execution_id} was created but could not be "
            "dispatched yet. It remains queued; poll execution_url or retry "
            "it from the console. Do not re-send this webhook."
        )
        return JSONResponse(status_code=202, content=body)
    except Exception as e:
        logger.error(
            f"Webhook trigger failed to create execution for flow {flow_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "Webhook received but no execution could be created for "
                f"flow {flow_id}. Check server logs for details."
            ),
        )

    if result["status"] == "missing_concurrency_key":
        raise HTTPException(
            422, "Webhook payload does not identify the configured concurrency scope"
        )
    if "id" not in result:
        return {
            "status": "ignored",
            "reason": result["status"],
            "flow_id": str(flow_id),
        }
    if result.get("note_id"):
        return {
            **_response_body(
                result["id"], result["status"], status="forwarded", deduplicated=True
            ),
            "note_id": result["note_id"],
        }
    if verified_delivery_key and result.get("replayed"):
        # Lost the race against a concurrent copy of the same delivery.
        _audit_rejection("replayed")
        return {
            **_response_body(result["id"], result["status"], deduplicated=True),
            "replayed": True,
        }
    return _response_body(
        result["id"], result["status"], deduplicated=result.get("coalesced", False)
    )
