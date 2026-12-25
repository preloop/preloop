"""Account flow governor policy (#2542): read, replace and dry-run it.

The governor is one rule set per account that the pre-check engine evaluates
before the own checks of every flow whose pre-check says ``governor: obey``.
A matching rule holds the flow: the tick is recorded as a ``SKIPPED``
execution with reason ``held``. These endpoints never touch the tracker
except for the dry run, which reads it exactly as a tick would and records
nothing.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response, Query
from pydantic import BaseModel, Field, field_serializer
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.flow_preconditions import if_match_condition
from preloop.api.heavy_routes import heavy_route
from preloop.models.crud import (
    crud_flow,
    crud_flow_governor_policy,
)
from preloop.models.crud.flow_decisions import require_current_permission
from preloop.models.crud.flow_governor_policy import (
    GovernorRevisionConflictError,
    participants,
    participant_details,
    evaluation_flows,
)
from preloop.models.db.session import get_db_session as get_db
from preloop.models import models
from preloop.models.schemas.flow_governor import (
    DEFAULT_ESCALATE_HOURS,
    FlowGovernorPolicyDocument,
)
from preloop.models.schemas.flow_revision import (
    FlowRevisionMismatchError,
    flow_etag,
)
from preloop.plugins.account_hooks import (
    VISIBLE_FLOW,
    AuthorizationContext,
    filter_viewable,
)
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter(tags=["flows"])

PRECONDITION_FAILED_CODE = "flow_governor_revision_mismatch"
#: Most flows one account-wide dry run reads the tracker for.
MAX_EVALUATED_FLOWS = 100


class ActiveHold(BaseModel):
    """A flow the governor is holding now."""

    flow_id: str
    flow_name: str
    held_by: Optional[str] = Field(description="Id of the rule that holds it.")
    held_since: Optional[str] = Field(
        description="When the hold began (ISO 8601): the first held tick."
    )
    governor: Dict[str, Any] = Field(
        default_factory=dict,
        description="The latest hold: rule_type, measured, threshold, repository.",
    )


class FlowGovernorResponse(FlowGovernorPolicyDocument):
    """The account's policy, its revision and the holds it causes now."""

    revision: int = Field(
        description="0 when the account never saved a policy. Send it as If-Match."
    )
    updated_at: Optional[datetime] = None
    active_holds: List[ActiveHold] = Field(default_factory=list)

    @field_serializer("rules")
    def _rules_as_stored(self, rules: List[Any]) -> List[Dict[str, Any]]:
        """Only the fields the policy set, so a read can be written back.

        A rule may not set ``exclude`` or ``repositories``; dumping defaults
        would make the document fail its own validation on ``PUT``.
        """
        return self.rules_as_json()


class GovernorParticipant(BaseModel):
    """One visible flow, including a case and Inbox link only for a live hold."""

    flow_id: uuid.UUID
    flow_name: str
    execution_id: uuid.UUID | None = None
    held_since: datetime | None = None
    governor: dict[str, Any] | None = None
    inbox_id: str | None = None


class GovernorParticipantPage(BaseModel):
    """Flow names and hold receipts ordered by name and id."""

    flows: list[GovernorParticipant]
    next_after: uuid.UUID | None


class GovernorParticipantCounts(BaseModel):
    """Participating, currently waiting and matching flows in the caller's scope."""

    total: int
    held: int
    matched: int


class GovernorEvaluateRequest(BaseModel):
    """What to evaluate: one flow or every governed flow, saved or draft policy."""

    flow_id: Optional[uuid.UUID] = Field(
        default=None,
        description="One flow; omitted means every flow that obeys the governor.",
    )
    after: uuid.UUID | None = None
    limit: int = Field(default=100, ge=1, le=100)
    revision: int | None = Field(default=None, ge=0)
    q: str = Field(default="", max_length=200)
    policy: Optional[FlowGovernorPolicyDocument] = Field(
        default=None,
        description="An unsaved draft to evaluate instead of the stored policy.",
    )


class GovernorFlowResult(BaseModel):
    """Whether one flow would be held right now."""

    flow_id: str
    flow_name: str
    action: Literal["held", "pass", "error"]
    held_by: Optional[str] = None
    summary: str = ""
    error_message: Optional[str] = None
    rules: Dict[str, Any] = Field(
        default_factory=dict, description="Result of each rule that was read."
    )
    governor: Optional[Dict[str, Any]] = Field(
        default=None, description="The hold document a held tick would record."
    )


class GovernorEvaluateResponse(BaseModel):
    """Dry run of the governor; nothing was recorded."""

    policy_revision: int
    next_after: uuid.UUID | None = None
    flows: List[GovernorFlowResult]
    truncated: bool = Field(
        default=False,
        description=(
            "More flows remain. Pass next_after as after with the same draft "
            "and revision to evaluate the next page."
        ),
    )


def _precondition_failed(current: int) -> HTTPException:
    """412 for a stale ``If-Match``, carrying the current revision."""
    return HTTPException(
        status_code=412,
        detail={
            "code": PRECONDITION_FAILED_CODE,
            "message": (
                "The governor policy changed since it was read. Re-read it, "
                "reconsider the change, and send the new ETag in If-Match."
            ),
            "current_revision": current,
        },
        headers={"ETag": flow_etag(current)},
    )


def _read_policy(
    db: Session, user: models.User, summary: bool = False
) -> FlowGovernorResponse:
    """The stored policy (or the defaults) with the account's active holds."""
    row = crud_flow_governor_policy.get_for_account(db, account_id=user.account_id)
    active: list[ActiveHold] = []
    if not summary and row and row.enabled:
        for item in participants(db, user, held=True):
            check = item.check_result
            governor = check.get("governor")
            governor = governor if isinstance(governor, dict) else {}
            active.append(
                ActiveHold(
                    flow_id=str(item.id),
                    flow_name=item.name,
                    held_by=governor.get("held_by"),
                    governor=governor,
                    held_since=check.get("first_skipped_at")
                    or item.start_time.isoformat(),
                )
            )
    active.sort(key=lambda hold: hold.held_since or "")
    if row is None:
        return FlowGovernorResponse(
            enabled=False,
            escalate_after_hours=DEFAULT_ESCALATE_HOURS,
            rules=[],
            revision=0,
            active_holds=active,
        )
    return FlowGovernorResponse(
        enabled=row.enabled,
        escalate_after_hours=row.escalate_after_hours,
        rules=row.rules or [],
        revision=row.revision,
        updated_at=row.updated_at,
        active_holds=active,
    )


@router.get("/flow-governor", response_model=FlowGovernorResponse)
@require_permission("view_flows")
def read_flow_governor(
    *,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
    summary: bool = False,
    response: Response = None,  # type: ignore[assignment]
) -> FlowGovernorResponse:
    """Read the account's governor policy and the flows it holds now.

    The ``ETag`` header carries the policy revision (``"0"`` before the first
    save); send it back as ``If-Match`` on ``PUT``.
    """
    ensure_permission_in_oss(db, current_user, "view_flows")
    policy = _read_policy(db, current_user, summary)
    if isinstance(response, Response):
        response.headers["ETag"] = flow_etag(policy.revision)
    return policy


@router.put(
    "/flow-governor",
    response_model=FlowGovernorResponse,
    responses={
        400: {"description": "The If-Match header is malformed."},
        412: {"description": "If-Match named another revision; nothing changed."},
        422: {"description": "A rule is not valid."},
    },
)
@require_permission("edit_flows")
def replace_flow_governor(
    *,
    db: Session = Depends(get_db),
    body: FlowGovernorPolicyDocument,
    current_user: models.User = Depends(get_current_active_user),
    if_match: Optional[str] = Header(
        default=None,
        alias="If-Match",
        description=(
            "Optional precondition: the policy's ETag (its revision in quotes, "
            'for example "3"; "0" before the first save) or *. A stale value '
            "is refused with 412."
        ),
    ),
    summary: bool = False,
    response: Response = None,  # type: ignore[assignment]
) -> FlowGovernorResponse:
    """Replace the account's governor policy.

    Raises:
        HTTPException: 403 without ``edit_flows``, 400 for a malformed
            If-Match, 412 when it names another revision, 422 for an invalid
            rule (validated by the request model).
    """
    ensure_permission_in_oss(db, current_user, "edit_flows")
    condition = if_match_condition(if_match)
    before = crud_flow_governor_policy.get_for_account(
        db, account_id=current_user.account_id
    )
    previous = (
        {
            "enabled": before.enabled,
            "escalate_after_hours": before.escalate_after_hours,
            "rules": before.rules,
            "revision": before.revision,
        }
        if before is not None
        else None
    )
    expected: Optional[int] = None
    if condition is not None:
        current = int(before.revision) if before is not None else 0
        try:
            condition.require(current)
        except FlowRevisionMismatchError as exc:
            raise _precondition_failed(exc.current_revision) from None
        expected = current
    try:
        row = crud_flow_governor_policy.replace(
            db,
            account_id=current_user.account_id,
            enabled=body.enabled,
            rules=body.rules_as_json(),
            escalate_after_hours=body.escalate_after_hours,
            expected_revision=expected,
            updated_by_user_id=current_user.id,
            actor=current_user,
        )
    except GovernorRevisionConflictError as exc:
        raise _precondition_failed(exc.current) from None
    log_config_change(
        db,
        user=current_user,
        config_type="flow_governor",
        action="updated",
        old_value=previous,
        new_value={
            "enabled": row.enabled,
            "escalate_after_hours": row.escalate_after_hours,
            "rules": row.rules,
            "revision": row.revision,
        },
    )
    if isinstance(response, Response):
        response.headers["ETag"] = flow_etag(row.revision)
    return _read_policy(db, current_user, summary)


@router.get("/flow-governor/flows/count", response_model=GovernorParticipantCounts)
@require_permission("view_flows")
def count_participants(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
    q: str = Query("", max_length=200),
    held: bool = False,
    flow_id: uuid.UUID | None = None,
    execute: bool = False,
) -> dict[str, int]:
    """Count covered flows and live holds without reading tracker state."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    if execute:
        require_current_permission(db, current_user, "execute_flows")
    return dict(
        participants(
            db,
            current_user,
            search=q,
            held=held,
            flow_id=flow_id,
            execute=execute,
            count=True,
        )
    )


@router.get("/flow-governor/flows", response_model=GovernorParticipantPage)
@require_permission("view_flows")
def list_participants(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
    q: str = Query("", max_length=200),
    held: bool = False,
    flow_id: uuid.UUID | None = None,
    after: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=50),
) -> dict[str, Any]:
    """Show participating flows, the latest hold receipt and overdue links."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    stored = crud_flow_governor_policy.get_for_account(
        db, account_id=current_user.account_id
    )
    rows = participants(
        db,
        current_user,
        search=q,
        held=held,
        flow_id=flow_id,
        after=after,
        limit=limit + 1,
    )
    now = datetime.now(UTC)
    return {
        "flows": participant_details(
            db,
            current_user,
            rows[:limit],
            stored.escalate_after_hours if stored else None,
            now,
        ),
        "next_after": rows[limit - 1].id if len(rows) > limit else None,
    }


@router.post(
    "/flow-governor/evaluate",
    response_model=GovernorEvaluateResponse,
    summary="Evaluate the governor now without recording anything",
)
@heavy_route
@require_permission("execute_flows")
def evaluate_flow_governor(
    *,
    db: Session = Depends(get_db),
    body: Optional[GovernorEvaluateRequest] = None,
    current_user: models.User = Depends(get_current_active_user),
) -> GovernorEvaluateResponse:
    """Dry run: which governed flows would be held right now, and by what.

    Reads the tracker exactly as a scheduled tick would, through the shared
    read cache, and evaluates only the governor rules (not the flows' own
    checks). No execution is created. The caller must be allowed to run a
    flow for it to be evaluated: a named flow it may not run is a 403, and
    flows it may not run are left out of an account-wide evaluation.

    Raises:
        HTTPException: 404 for a flow that is not visible, 403 when the
            caller may not run the named flow, 422 when it does not obey
            the governor.
    """
    import anyio.from_thread

    from preloop.services.flow_precheck import evaluate_precheck
    from preloop.services.flow_trigger_service import FlowTriggerService

    ensure_permission_in_oss(db, current_user, "execute_flows")
    request = body or GovernorEvaluateRequest()
    stored = crud_flow_governor_policy.get_for_account(
        db, account_id=current_user.account_id
    )
    current = int(stored.revision) if stored else 0
    if request.revision is not None and request.revision != current:
        raise _precondition_failed(current)
    limit = min(request.limit, MAX_EVALUATED_FLOWS)
    next_after = None
    if request.flow_id is not None:
        flow = crud_flow.get(
            db=db, id=request.flow_id, account_id=current_user.account_id
        )
        if not flow or not filter_viewable(db, current_user, VISIBLE_FLOW, [flow]):
            raise HTTPException(status_code=404, detail="Flow not found")
        check: Any = flow.precheck
        if (
            flow.is_preset
            or flow.builtin_agent
            or (check or {}).get("governor") != "obey"
        ):
            raise HTTPException(
                status_code=422, detail="The flow does not obey the governor"
            )
        if not participants(db, current_user, flow_id=request.flow_id, limit=1):
            raise HTTPException(status_code=404, detail="Flow not found")
        flows = [flow]
    else:
        page = participants(
            db,
            current_user,
            search=request.q,
            after=request.after,
            limit=limit + 1,
            execute=True,
        )
        if len(page) > limit:
            next_after = page[limit - 1].id
        flows = evaluation_flows(db, current_user, [row.id for row in page[:limit]])

    service = FlowTriggerService(db)
    context = AuthorizationContext(
        account_id=current_user.account_id, db=db, user=current_user
    )
    allowed = []
    for flow in flows:
        try:
            anyio.from_thread.run(service._authorize_flow_run, flow, context)
        except PermissionError as exc:
            if request.flow_id is not None:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            continue
        allowed.append(flow)

    draft = request.policy
    revision = current if draft is None else 0

    results: List[GovernorFlowResult] = []
    for flow in allowed:

        async def _evaluate(target: Any = flow) -> Any:
            return await evaluate_precheck(
                db,
                target,
                {"payload": {}},
                trigger_kind="dry_run",
                governor_policy=draft,
                governor_only=True,
            )

        outcome = anyio.from_thread.run(_evaluate)
        document = dict(outcome.document) if outcome is not None else {}
        rules = dict(document.get("governor_rules") or {})
        if outcome is None:
            action: Literal["held", "pass", "error"] = "pass"
        elif outcome.action == "fail" or document.get("precheck_error"):
            action = "error"
        elif outcome.reason == "held":
            action = "held"
        else:
            action = "pass"
        hold = document.get("governor") if action == "held" else None
        results.append(
            GovernorFlowResult(
                flow_id=str(flow.id),
                flow_name=str(flow.name),
                action=action,
                held_by=(hold or {}).get("held_by"),
                summary=(
                    outcome.summary
                    if outcome is not None and action != "pass"
                    else "Not held"
                ),
                error_message=outcome.error_message if outcome is not None else None,
                rules=rules,
                governor=hold if isinstance(hold, dict) else None,
            )
        )
    return GovernorEvaluateResponse(
        policy_revision=revision,
        flows=results,
        truncated=next_after is not None,
        next_after=next_after,
    )
