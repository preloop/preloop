"""Runtime-session optimization endpoints: analyze, apply, verify by replay.

The full value loop is open capability: waste findings, one-click apply, and
replay verification run in every edition on the account's own models (BYOK).
Deployments that meter built-in hosted models register an analysis-model
authorizer (see :mod:`preloop.services.optimization_gating`) which may reject
hosted-model analysis; nothing here imports billing concepts.

Mounted under ``/billing/cost`` to keep the API paths stable for existing
console clients (the endpoints previously shipped in the billing plugin).
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.api.common import get_account_for_user
from preloop.api.deps import get_budget_enforcer
from preloop.models import crud, models
from preloop.models.crud import crud_audit_log, crud_optimization_job
from preloop.models.db.session import get_db_session
from preloop.schemas.gateway_usage import (
    RuntimeSessionOptimizationActionListResponse,
    RuntimeSessionOptimizationAppliedAction,
    RuntimeSessionOptimizationApplyRequest,
    RuntimeSessionOptimizationRequest,
    RuntimeSessionOptimizationResponse,
)
from preloop.services.analytics_history import history_cutoff
from preloop.services.effective_access import PreviewNotFoundError
from preloop.services.example_optimization import (
    ExampleSessionUnavailableError,
    build_example_optimization_response,
)
from preloop.services.replay_savings_service import (
    ConsentRequiredError,
    run_session_replay,
)
from preloop.services.session_optimization import SessionOptimizationService
from preloop.services.session_optimization_jobs import (
    run_session_optimization,
    submit_session_optimization_job,
)
from preloop.services.session_optimization_review import (
    OptimizationReview,
    Proposal,
    edit_preview,
    review,
)
from preloop.services.session_optimization_scope import (
    ScopedAnalysis,
    Selection,
    eligible_models,
    fingerprint,
    model_choice,
    reader_key,
    resolve_selection,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/billing/cost", tags=["Session Optimization"])


@router.get(
    "/runtime-sessions/example/optimization",
    response_model=RuntimeSessionOptimizationResponse,
)
@require_permission("view_cost")
def get_example_runtime_session_optimization(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> RuntimeSessionOptimizationResponse:
    """Return the bundled example session's optimization suggestions.

    Lets a brand-new account see what the Optimize tab produces before its own
    agents have generated any traffic. The response is computed live by the
    production deterministic analyzers over a bundled transcript and is flagged
    ``is_example`` so the console can label it as sample data.

    Deliberately side-effect free: no database writes, no LLM call, and — unlike
    :func:`optimize_account_runtime_session` — no ``optimization_result_viewed``
    audit event, because viewing a bundled sample is not the account "reaching
    their number" and must not enter launch telemetry.

    Raises:
        HTTPException: 404 if the bundled transcript is unavailable, so the
            console falls back to its normal empty state.
    """
    try:
        return build_example_optimization_response(db)
    except ExampleSessionUnavailableError:
        logger.warning("Bundled example session unavailable")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Example session is not available",
        ) from None


@router.post(
    "/runtime-sessions/{runtime_session_id}/optimizations",
    response_model=RuntimeSessionOptimizationResponse,
)
@require_permission("run_session_optimizations")
def optimize_account_runtime_session(
    runtime_session_id: str,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    request: RuntimeSessionOptimizationRequest | None = None,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RuntimeSessionOptimizationResponse:
    """Suggest cost and context optimizations for one runtime session.

    Legacy inline path: runs the shared worker function synchronously and
    returns the results in this response — semantics identical to before the
    async job endpoints existed (no submit-then-poll behind the scenes).
    """
    ensure_permission_in_oss(db, current_user, "run_session_optimizations")
    response = run_session_optimization(
        db,
        account=account,
        runtime_session_id=runtime_session_id,
        request=request or RuntimeSessionOptimizationRequest(),
        current_user=current_user,
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
    )
    # Cohort telemetry: record that a user actually viewed optimization results,
    # so the "reached-their-number" launch metric is queryable — in every
    # edition, since the value loop is open capability. Emitted here at the
    # endpoint layer (not the service) so internal/cache-warm calls stay
    # silent. NOTE: audit_log is compliance-shaped (append-only, retention/PII
    # rules); a dedicated user_activity_event table is the eventual clean home
    # (deferred).
    try:
        crud_audit_log.log_action(
            db,
            account_id=account.id,
            user_id=current_user.id,
            action="optimization_result_viewed",
            resource_type="runtime_session",
            resource_id=runtime_session_id,
            status="success",
            details={"runtime_session_id": runtime_session_id},
        )
    except Exception:
        logger.debug("Failed to audit optimization result view", exc_info=True)
    return response


class RuntimeSessionOptimizationJobSubmitResponse(BaseModel):
    """Acknowledgement for an accepted async optimization job."""

    job_id: str
    status: str


class RuntimeSessionOptimizationJobStatusResponse(BaseModel):
    """Poll response for one async optimization job."""

    job_id: str
    status: str
    #: Shaped exactly like the legacy inline response; set only on success.
    result: Optional[RuntimeSessionOptimizationResponse] = None
    #: User-facing failure message; set only on failure.
    error: Optional[str] = None


@router.post(
    "/runtime-sessions/{runtime_session_id}/optimizations/jobs",
    response_model=RuntimeSessionOptimizationJobSubmitResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@require_permission("run_session_optimizations")
def submit_account_runtime_session_optimization_job(
    runtime_session_id: str,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    request: RuntimeSessionOptimizationRequest | None = None,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RuntimeSessionOptimizationJobSubmitResponse:
    """Queue the (slow, LLM-backed) optimization analysis as a background job.

    Idempotent: while a job for this session is still pending or running,
    re-submitting returns THAT job instead of queuing a second model pass, so
    a double-click never spends the model budget twice.
    """
    ensure_permission_in_oss(db, current_user, "run_session_optimizations")
    job = submit_session_optimization_job(
        db,
        account=account,
        current_user=current_user,
        runtime_session_id=runtime_session_id,
        request=request or RuntimeSessionOptimizationRequest(),
        budget_enforcer=budget_enforcer,
    )
    return RuntimeSessionOptimizationJobSubmitResponse(
        job_id=str(job.id), status=job.status
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/optimizations/jobs/{job_id}",
    response_model=RuntimeSessionOptimizationJobStatusResponse,
)
@require_permission("view_cost")
def get_account_runtime_session_optimization_job(
    runtime_session_id: str,
    job_id: str,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> RuntimeSessionOptimizationJobStatusResponse:
    """Poll one async optimization job's status, result, and error.

    A job id belonging to another account, or attached to a different
    session, is indistinguishable from a missing one (404) by design.

    Raises:
        HTTPException: 404 when the job is absent, malformed, or out of scope.
    """
    # A malformed id (e.g. corrupted client storage) is "not found", not a
    # database cast error surfacing as a 500 the console would retry forever.
    try:
        uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Optimization job not found",
        ) from None
    job = crud_optimization_job.get_for_session(
        db,
        job_id=job_id,
        account_id=account.id,
        runtime_session_id=runtime_session_id,
    )
    if job is None or (
        job.viewer_key
        and job.viewer_key != reader_key(db, current_user, runtime_session_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Optimization job not found",
        )
    cutoff = history_cutoff(db, account=account)
    generated_at = job.finished_at or job.created_at
    if cutoff is not None and generated_at.replace(tzinfo=cutoff.tzinfo) < cutoff:
        raise HTTPException(
            404, "Optimization job is outside available analytics history"
        )
    result: Optional[RuntimeSessionOptimizationResponse] = None
    if job.status == "succeeded" and job.result is not None:
        # Scoped callers refresh through /scope, which checks current retention,
        # model eligibility and the frozen event digest before exposing results.
        if not job.viewer_key:
            result = RuntimeSessionOptimizationResponse.model_validate(job.result)
        # Cohort telemetry, mirroring the legacy inline endpoint: fetching a
        # succeeded result is the moment the user actually sees optimization
        # output, so the "reached-their-number" launch metric keeps working
        # after the console's switch to submit-then-poll. Polling stops on
        # the first succeeded fetch, so this fires once per completed job.
        try:
            crud_audit_log.log_action(
                db,
                account_id=account.id,
                user_id=current_user.id,
                action="optimization_result_viewed",
                resource_type="runtime_session",
                resource_id=runtime_session_id,
                status="success",
                details={
                    "runtime_session_id": runtime_session_id,
                    "optimization_job_id": str(job.id),
                },
            )
        except Exception:
            logger.debug("Failed to audit optimization result view", exc_info=True)
    return RuntimeSessionOptimizationJobStatusResponse(
        job_id=str(job.id),
        status=job.status,
        result=result,
        error=job.error,
    )


@router.post(
    "/runtime-sessions/{runtime_session_id}/optimizations/apply",
    response_model=RuntimeSessionOptimizationAppliedAction,
    status_code=status.HTTP_201_CREATED,
)
@require_permission("edit_ai_models")
def apply_account_runtime_session_optimization(
    runtime_session_id: str,
    request: RuntimeSessionOptimizationApplyRequest,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> RuntimeSessionOptimizationAppliedAction:
    """Apply one optimization suggestion action for a runtime session.

    Applying writes governance/budget configuration only — it spends no model
    budget — so it is never gated behind an entitlement.
    """
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    return SessionOptimizationService(db).apply_account_session_optimization_action(
        account=account,
        runtime_session_id=runtime_session_id,
        request=request,
        current_user=current_user,
    )


class RuntimeSessionReplayCandidate(BaseModel):
    """The candidate optimization to measure by re-execution replay."""

    removed_tool_names: list[str] = Field(default_factory=list)
    filtered_output_fields: dict[str, list[str]] = Field(default_factory=dict)


class RuntimeSessionReplayRequest(BaseModel):
    """Request to verify a candidate's savings by replaying a stored request."""

    candidate: RuntimeSessionReplayCandidate = Field(
        default_factory=RuntimeSessionReplayCandidate
    )
    suggestion_id: Optional[str] = None
    # A replay re-sends the stored request upstream and spends the user's
    # budget, so consent is explicit and required.
    consented: bool = False
    n_runs: int = Field(default=3, ge=1, le=10)


class RuntimeSessionReplayResponse(BaseModel):
    """Outcome of a replay: the exact input delta plus the banded end-to-end."""

    id: str
    runtime_session_id: str
    status: str
    input_delta_tokens: int
    input_pct_saved: float
    end_to_end_delta_median: Optional[float] = None
    end_to_end_delta_low: Optional[float] = None
    end_to_end_delta_high: Optional[float] = None
    inconclusive: bool
    cost_spent: Optional[float] = None
    n_runs: int


@router.post(
    "/runtime-sessions/{runtime_session_id}/replay",
    response_model=RuntimeSessionReplayResponse,
    status_code=status.HTTP_201_CREATED,
)
@require_permission("edit_ai_models")
def replay_account_runtime_session(
    runtime_session_id: str,
    request: RuntimeSessionReplayRequest,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RuntimeSessionReplayResponse:
    """Verify a candidate optimization's savings by re-executing a stored request.

    Re-runs the session's stored request with and without the candidate applied,
    under a hard spend cap, and records the exact deterministic input-token delta
    together with the noise-banded end-to-end delta. Requires explicit consent.
    """
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    try:
        row = run_session_replay(
            db,
            account=account,
            current_user=current_user,
            runtime_session_id=runtime_session_id,
            candidate={
                "removed_tool_names": request.candidate.removed_tool_names,
                "filtered_output_fields": request.candidate.filtered_output_fields,
            },
            consented=request.consented,
            n_runs=request.n_runs,
            suggestion_id=request.suggestion_id,
            budget_enforcer=budget_enforcer,
            owns_db_session=True,
        )
    except ConsentRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return _replay_response(row)


def _replay_response(
    row: models.RuntimeSessionReplayRun,
) -> RuntimeSessionReplayResponse:
    """Project a measurement without stored request content."""
    return RuntimeSessionReplayResponse(
        id=str(row.id),
        runtime_session_id=str(row.runtime_session_id),
        status=row.status,
        input_delta_tokens=row.input_delta_tokens,
        input_pct_saved=row.input_pct_saved,
        end_to_end_delta_median=row.end_to_end_delta_median,
        end_to_end_delta_low=row.end_to_end_delta_low,
        end_to_end_delta_high=row.end_to_end_delta_high,
        inconclusive=row.inconclusive,
        cost_spent=row.cost_spent,
        n_runs=row.n_runs,
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/optimizations/actions",
    response_model=RuntimeSessionOptimizationActionListResponse,
)
@require_permission("view_cost")
def list_account_runtime_session_optimization_actions(
    runtime_session_id: str,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> RuntimeSessionOptimizationActionListResponse:
    """List applied optimization actions and their measured outcomes."""
    return SessionOptimizationService(db).list_account_session_optimization_actions(
        account=account,
        runtime_session_id=runtime_session_id,
    )


class GenerateRequest(BaseModel):
    """The reviewed selection, with no arbitrary activity ids."""

    selection: Selection
    key: str
    regenerate: bool = False


@router.post("/runtime-sessions/{runtime_session_id}/optimizations/scope")
@require_permission("view_cost")
def optimization_scope(
    runtime_session_id: str,
    request: Selection,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Read an exact result or resume an active job without calling a model."""
    response.headers["Cache-Control"] = "private, no-store"
    viewer = reader_key(db, current_user, runtime_session_id)
    choices = eligible_models(db, current_user)
    lookup: dict[str, Any] = dict(
        account_id=account.id,
        runtime_session_id=runtime_session_id,
        viewer_key=viewer,
        start_date=history_cutoff(db, account=account),
    )
    available = {str(model.id) for model in choices}
    if not request.model_fields_set:
        running = crud_optimization_job.latest_scoped(
            db, **lookup, statuses=("pending", "running")
        )
        if running and running.selection and running.selection["model_id"] in available:
            request = Selection.model_validate(running.selection)
    frozen, key, window = resolve_selection(
        db, account, runtime_session_id, request, choices
    )
    active = crud_optimization_job.latest_scoped(
        db, **lookup, scope_key=key, statuses=("pending", "running")
    )
    cached = crud_optimization_job.latest_scoped(
        db, **lookup, scope_key=key, statuses=("succeeded",)
    )
    previous = crud_optimization_job.latest_scoped(
        db, **lookup, statuses=("succeeded",)
    )
    return dict(
        selection=frozen,
        key=key,
        total=window["total"],
        turns=window["turns"],
        requests=window["requests"],
        too_large=window["too_large"],
        fits_through=window["fits_through"],
        models=[model_choice(m) for m in choices],
        can_generate=has_permission(current_user, "run_session_optimizations", db),
        active_job=active.id if active else None,
        result=cached.result if cached else None,
        result_id=cached.id if cached else None,
        previous=previous.selection
        if previous
        and previous.scope_key != key
        and previous.selection
        and previous.selection["model_id"] in available
        else None,
    )


@router.post(
    "/runtime-sessions/{runtime_session_id}/optimizations/generate", status_code=202
)
@require_permission("run_session_optimizations")
def generate_selection(
    runtime_session_id: str,
    request: GenerateRequest,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RuntimeSessionOptimizationJobSubmitResponse:
    """Charge only on explicit admission of a still-valid selection."""
    ensure_permission_in_oss(db, current_user, "run_session_optimizations")
    viewer = reader_key(db, current_user, runtime_session_id)
    choices = eligible_models(db, current_user)
    frozen, key, window = resolve_selection(
        db, account, runtime_session_id, request.selection, choices
    )
    if key != request.key:
        raise HTTPException(409, "The recorded turns changed. Review again.")
    if not window["requests"]:
        raise HTTPException(422, "Choose at least one recorded turn.")
    if window["too_large"]:
        raise HTTPException(422, "Choose a smaller range of recorded turns.")
    if not frozen.model_id:
        raise HTTPException(422, "Choose a model that supports analysis.")
    if not request.regenerate:
        cached = crud_optimization_job.latest_scoped(
            db,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            viewer_key=viewer,
            scope_key=key,
            statuses=("succeeded",),
            start_date=history_cutoff(db, account=account),
        )
        if cached:
            return RuntimeSessionOptimizationJobSubmitResponse(
                job_id=str(cached.id), status=cached.status
            )
    job = submit_session_optimization_job(
        db,
        account=account,
        current_user=current_user,
        runtime_session_id=runtime_session_id,
        request=ScopedAnalysis(
            selection=frozen,
            viewer_key=viewer,
            scope_key=key,
            model_id=str(frozen.model_id),
            regenerate=True,
            from_index=frozen.first,
            to_index=frozen.through,
            source_kinds=list(frozen.sources),
        ),
        budget_enforcer=budget_enforcer,
    )
    return RuntimeSessionOptimizationJobSubmitResponse(
        job_id=str(job.id), status=job.status
    )


def _samples(
    db: Session,
    account: models.Account,
    user: models.User,
    proposal: Proposal,
) -> list[dict[str, Any]]:
    """Evaluate the proposed agent overrides on the shared access samples."""
    from preloop.api.endpoints.effective_access import _view
    from preloop.models.crud import access_samples
    from preloop.services.effective_access import (
        Sample,
        Stage,
        preview_access,
        preview_samples,
    )
    from preloop.services.mcp_tool_collisions import exposed_tool_name
    from preloop.services.subject_governance import is_tool_enabled_for_subject

    params = proposal.suggestion["action"]["params"]
    agent = params["subject_id"]
    subject = {"managed_agent_id": agent}
    inventory = access_samples.inventory(db, account.id, viewer=user)
    names = {
        f"{t.server_id}/{t.tool_name}": exposed_tool_name(t.tool_prefix, t.tool_name)
        for t in inventory
    }
    picks = preview_samples(
        db, viewer=user, account_id=account.id, subject_kind="agent", subject_id=agent
    )
    # Reserve one slot for a newly affected write when the five busiest
    # tools are all reads. Evaluate the same caller with blank arguments.
    for tool in inventory:
        key = f"{tool.server_id}/{tool.tool_name}"
        if tool.read_only or names[key] not in params["tool_names"]:
            continue
        if not any(item.tool_id == key for item in picks):
            picks = picks[:4] + [
                Sample(
                    key,
                    tool.tool_name,
                    tool.server_name,
                    "write",
                    False,
                    preview_access(
                        db,
                        account_id=account.id,
                        subject_kind="agent",
                        subject_id=agent,
                        tool_id=key,
                        arguments={},
                        arguments_known=False,
                    ),
                )
            ]
        break
    samples = []
    for item in picks:
        preview = item.preview
        preview.scope = "proposed"
        if not is_tool_enabled_for_subject(
            proposal.draft,
            tool_name=names.get(item.tool_id, item.tool_name),
            subject_context=subject,
        ):
            stage = Stage(
                "tool", "Tool", "block", "Hidden from this agent on the next turn"
            )
            preview.stages.insert(0, stage)
            preview.controlling = stage
            preview.outcome = "blocked"
            preview.approval_route = None
            preview.if_signed_in = None
        samples.append(
            dict(
                tool_id=item.tool_id,
                tool_name=item.tool_name,
                server_name=item.server_name,
                read_only=item.read_only,
                reason=item.reason,
                preview=_view(db, user, preview),
            )
        )
    return samples


def _review_with_samples(
    db: Session,
    account: models.Account,
    user: models.User,
    session_id: str,
    request: OptimizationReview,
) -> Proposal:
    """Bind the displayed access outcomes to both preview and confirmation."""
    proposal = review(db, account, user, session_id, request)
    if proposal.draft is not None:
        try:
            samples = _samples(db, account, user, proposal)
        except PreviewNotFoundError as exc:
            raise HTTPException(409, "Access changed. Review again.") from exc
        proposal.preview["samples"] = samples
        proposal.preview["revision"] = fingerprint(
            proposal.preview["revision"], jsonable_encoder(samples)
        )
    return proposal


@router.post("/runtime-sessions/{runtime_session_id}/optimizations/preview")
@require_permission("edit_ai_models")
def preview_selection(
    runtime_session_id: str,
    request: OptimizationReview,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Preview a specific settings diff or the scope and charge of a replay."""
    response.headers["Cache-Control"] = "private, no-store"
    proposal = _review_with_samples(
        db, account, current_user, runtime_session_id, request
    )
    return proposal.preview


@router.post("/runtime-sessions/{runtime_session_id}/optimizations/confirm")
@require_permission("edit_ai_models")
def confirm_selection(
    runtime_session_id: str,
    request: OptimizationReview,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> dict[str, Any]:
    """Execute only the reviewed operation, with current rights and settings."""
    if request.operation == "apply":
        account = crud.crud_account.lock_for_update(db, account_id=account.id)
    elif not request.consented:
        raise HTTPException(400, "Confirm sending this request again.")
    proposal = _review_with_samples(
        db, account, current_user, runtime_session_id, request
    )
    if request.revision != proposal.preview["revision"]:
        raise HTTPException(
            409,
            "Review the charge and confirm again."
            if request.operation == "verify"
            else "Settings changed. Review again.",
        )
    if request.operation == "verify":
        if not crud_optimization_job.claim_verification(
            db, job_id=request.job_id, revision=proposal.verification_revision
        ):
            raise HTTPException(409, "Review the charge and confirm again.")
        row = run_session_replay(
            db,
            account=account,
            current_user=current_user,
            runtime_session_id=runtime_session_id,
            candidate=proposal.candidate or {},
            consented=request.consented,
            n_runs=proposal.preview["trials"],
            suggestion_id=request.suggestion_id,
            events_loader=lambda *args, **kwargs: [proposal.event],
            ai_model_resolver=lambda *args, **kwargs: proposal.model,
            budget_enforcer=budget_enforcer,
            owns_db_session=True,
        )
        return {"verification": _replay_response(row)}
    applied = SessionOptimizationService(db).apply_account_session_optimization_action(
        account=account,
        runtime_session_id=runtime_session_id,
        current_user=current_user,
        request=RuntimeSessionOptimizationApplyRequest(
            suggestion_id=request.suggestion_id,
            suggestion_title=proposal.suggestion["title"],
            action=proposal.suggestion["action"],
        ),
    )
    audit = crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action="session_optimization_applied",
        resource_type="runtime_session",
        resource_id=runtime_session_id,
        status="success",
        details={"action_id": applied.id, "action_type": applied.action_type},
    )
    effective = edit_preview(db, account, proposal.suggestion).preview["changes"]
    return dict(
        applied=applied,
        effective=effective,
        audit_id=audit.id
        if has_permission(current_user, "view_audit_logs", db)
        else None,
    )


class HistoryPage(BaseModel):
    """Page through retained changes without reading the full history."""

    offset: int = Field(default=0, ge=0)


@router.post("/runtime-sessions/{runtime_session_id}/optimizations/history")
@require_permission("view_cost")
def selection_history(
    runtime_session_id: str,
    request: HistoryPage,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Return one authorized page of changes and an independent count."""
    response.headers["Cache-Control"] = "private, no-store"
    reader_key(db, current_user, runtime_session_id)
    actions = SessionOptimizationService(db).list_account_session_optimization_actions(
        account=account,
        runtime_session_id=runtime_session_id,
        offset=request.offset,
    )
    total = crud.crud_runtime_session_optimization_action.count_for_session(
        db,
        account_id=account.id,
        runtime_session_id=runtime_session_id,
        start_date=history_cutoff(db, account=account),
    )
    return {"items": actions.items, "total": total}
