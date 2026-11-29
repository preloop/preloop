"""Account-defined outcomes: what counts as delivered work beyond the built-ins.

Reads use ``view_audit_logs``, the permission behind the Overview's Delivery
card; writes use ``manage_budgets``, the permission behind the Delivery
Report policy.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi import Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_delivery_report_policy,
    crud_flow,
    crud_outcome_definition,
    crud_outcome_event,
    crud_runtime_session_activity,
)
from preloop.models.crud import outcome as outcome_crud
from preloop.models.db.session import get_db_session
from preloop.schemas.outcome import (
    MAX_FILTER_STRING,
    BuiltinOutcome,
    FlowResultMatcher,
    OutcomeBackfill,
    OutcomeDefinitionDraft,
    OutcomeDefinitionIn,
    OutcomeDefinitionList,
    OutcomeDefinitionOut,
    OutcomeDefinitionPatch,
    OutcomeValue,
    ReportedMatcher,
    ToolCallMatcher,
)
from preloop.services import outcome_matching
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()

BUILTIN_KINDS = [
    BuiltinOutcome(kind="pull_request", label="Pull requests"),
    BuiltinOutcome(kind="merge_request", label="Merge requests"),
    BuiltinOutcome(kind="issue", label="Issues"),
    BuiltinOutcome(kind="artifact", label="Published files"),
]
#: Value the audit trail writes in place of a sensitive argument.
_BLANKED = "[REDACTED]"
_REFUSALS: dict[int | str, dict[str, Any]] = {
    422: {"description": "Refused; ``detail.code`` names the rule."},
}


def _refuse(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"code": code, "message": message},
    )


def _matcher(definition: models.OutcomeDefinition) -> Any:
    if definition.matcher_type == "tool_call":
        return ToolCallMatcher(
            type="tool_call",
            server_name=definition.tool_server_name,
            tool_name=definition.tool_name or "",
            argument_filters=dict(definition.argument_filters or {}),
        )
    if definition.matcher_type == "flow_result":
        return FlowResultMatcher(
            type="flow_result",
            flow_id=cast(uuid.UUID, definition.flow_id),
            statuses=cast(Any, list(definition.flow_statuses or ["SUCCEEDED"])),
            result_filters=dict(definition.result_filters or {}),
        )
    return ReportedMatcher(
        type="reported", reported_type=str(definition.reported_type or "")
    )


def _out(definition: models.OutcomeDefinition) -> OutcomeDefinitionOut:
    value = None
    if definition.value_amount is not None and definition.value_currency:
        value = OutcomeValue(
            amount=definition.value_amount, currency=definition.value_currency
        )
    return OutcomeDefinitionOut(
        id=definition.id,
        name=definition.name,
        unit_label=definition.unit_label,
        project_id=definition.project_id,
        matcher=_matcher(definition),
        dedupe_key=definition.dedupe_key,
        value=value,
        is_enabled=definition.is_enabled,
        backfill=OutcomeBackfill(
            status=cast(Any, definition.backfill_status),
            count=definition.backfill_count,
            completed_at=definition.backfill_completed_at,
        ),
        created_at=definition.created_at,
        updated_at=definition.updated_at,
    )


def _columns(matcher: Any) -> dict[str, Any]:
    """Matcher columns; the other matchers' columns are cleared."""
    columns: dict[str, Any] = {
        "matcher_type": matcher.type,
        "tool_server_name": None,
        "tool_name": None,
        "argument_filters": None,
        "flow_id": None,
        "flow_statuses": None,
        "result_filters": None,
        "reported_type": None,
    }
    if isinstance(matcher, ToolCallMatcher):
        columns.update(
            tool_server_name=matcher.server_name or None,
            tool_name=matcher.tool_name,
            argument_filters=dict(matcher.argument_filters) or None,
        )
    elif isinstance(matcher, FlowResultMatcher):
        columns.update(
            flow_id=matcher.flow_id,
            flow_statuses=list(matcher.statuses),
            result_filters=dict(matcher.result_filters) or None,
        )
    else:
        columns.update(reported_type=matcher.reported_type)
    return columns


def _check_dedupe(matcher_type: str, dedupe_key: str) -> None:
    allowed = {
        "tool_call": ("call", "arg:"),
        "flow_result": ("execution", "result:"),
        "reported": ("reference",),
    }[matcher_type]
    for option in allowed:
        if option.endswith(":"):
            if dedupe_key.startswith(option) and dedupe_key[len(option) :].strip():
                return
        elif dedupe_key == option:
            return
    raise _refuse(
        "invalid_dedupe_key",
        f"dedupe_key for {matcher_type} is one of: "
        + ", ".join(o + "<name>" if o.endswith(":") else o for o in allowed),
    )


def _validate(
    db: Session,
    *,
    account_id: uuid.UUID,
    matcher: Any,
    dedupe_key: str,
    project_id: Optional[uuid.UUID],
    name: str,
    exclude_id: Optional[uuid.UUID] = None,
) -> None:
    """Every 422 rule of a create or an update."""
    if isinstance(matcher, ToolCallMatcher):
        if matcher.tool_name in outcome_matching.BUILTIN_WORK_TOOLS and (
            matcher.server_name is None
            or outcome_matching.classified_server(matcher.server_name)
        ):
            raise _refuse(
                "already_builtin",
                f"{matcher.tool_name} is already counted as a built-in kind",
            )
    _check_dedupe(matcher.type, dedupe_key)
    if isinstance(matcher, FlowResultMatcher):
        flow = crud_flow.get(db, id=matcher.flow_id)
        if flow is None or flow.account_id != account_id:
            raise _refuse("invalid_flow", "Flow not found in this account")
    if project_id is not None and not crud_delivery_report_policy.project_in_account(
        db, account_id=account_id, project_id=project_id
    ):
        raise _refuse("invalid_project", "Project not found in this account")
    for other in crud_outcome_definition.list_for_account(db, account_id=account_id):
        if other.id == exclude_id:
            continue
        if other.name == name:
            raise _refuse("duplicate_name", "Another outcome has this name")
        if (
            isinstance(matcher, ReportedMatcher)
            and other.reported_type == matcher.reported_type
        ):
            raise _refuse(
                "duplicate_reported_type", "Another outcome reports this type"
            )


def _audit(
    db: Session, user: models.User, action: str, old: Any = None, new: Any = None
) -> None:
    log_config_change(
        db,
        user=user,
        config_type="outcome_definition",
        action=action,
        old_value=old,
        new_value=new,
    )


@router.get(
    "/outcomes/definitions",
    response_model=OutcomeDefinitionList,
    summary="List the built-in kinds and the account's outcome definitions",
)
@require_permission("view_audit_logs")
def list_outcome_definitions(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OutcomeDefinitionList:
    """Return the four built-in kinds (read only) and every definition."""
    return OutcomeDefinitionList(
        builtin=BUILTIN_KINDS,
        items=[
            _out(d)
            for d in crud_outcome_definition.list_for_account(
                db, account_id=current_user.account_id
            )
        ],
    )


@router.get(
    "/outcomes/definitions/draft",
    response_model=OutcomeDefinitionDraft,
    summary="Prefill an outcome definition from one audited tool call",
)
@require_permission("view_audit_logs")
def draft_outcome_definition(
    audit_event_id: uuid.UUID = Query(..., description="A tool_call audit event."),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OutcomeDefinitionDraft:
    """Name the call's tool and server and list its scalar arguments.

    Raises:
        HTTPException: 404 when the event is not a ``tool_call`` of this
            account.
    """
    event = crud_audit_log.get(db, id=audit_event_id)
    if (
        event is None
        or event.account_id != current_user.account_id
        or event.action != "tool_call"
        or not event.resource_id
    ):
        raise HTTPException(status_code=404, detail="Tool call not found")
    details = event.details if isinstance(event.details, dict) else {}
    tool_name = str(event.resource_id)
    server_name = None
    session_id, correlation_id = (
        details.get("runtime_session_id"),
        details.get("correlation_id"),
    )
    if session_id and correlation_id:
        try:
            activity = crud_runtime_session_activity.find_by_correlation(
                db,
                account_id=current_user.account_id,
                runtime_session_id=uuid.UUID(str(session_id)),
                correlation_id=str(correlation_id),
            )
        except ValueError:
            activity = None
        server_name = activity.server_name if activity is not None else None
    return OutcomeDefinitionDraft(
        name=tool_name.replace("_", " ").strip().capitalize()[:120] or tool_name,
        unit_label=f"{tool_name} calls"[:40],
        matcher=ToolCallMatcher(
            type="tool_call", server_name=server_name, tool_name=tool_name[:255]
        ),
        candidate_arguments=_candidate_arguments(details.get("tool_args")),
    )


def _candidate_arguments(tool_args: Any) -> dict[str, Any]:
    """Top-level scalars of the sanitized arguments, blanked ones left out."""
    if not isinstance(tool_args, dict):
        return {}
    from preloop.services.audit.service import is_reference_record

    if is_reference_record(tool_args):
        # A reference-only record keeps names, not values.
        return {}
    found: dict[str, Any] = {}
    for name, value in tool_args.items():
        if not isinstance(name, str) or not name or len(name) > 120:
            continue
        if isinstance(value, bool) or isinstance(value, int):
            found[name] = value
        elif (
            isinstance(value, str)
            and value != _BLANKED
            and len(value) <= MAX_FILTER_STRING
        ):
            found[name] = value
        if len(found) >= 20:
            break
    return found


@router.post(
    "/outcomes/definitions",
    response_model=OutcomeDefinitionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Define an outcome",
    responses=_REFUSALS,
)
@require_permission("manage_budgets")
def create_outcome_definition(
    payload: OutcomeDefinitionIn,
    background_tasks: BackgroundTasks,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OutcomeDefinitionOut:
    """Store a definition and count the last 30 days in the background.

    Raises:
        HTTPException: 422 with ``detail.code`` ``outcome_definition_limit``,
            ``already_builtin``, ``invalid_dedupe_key``, ``duplicate_name``,
            ``duplicate_reported_type``, ``invalid_flow`` or
            ``invalid_project``.
    """
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    account_id = current_user.account_id
    _validate(
        db,
        account_id=account_id,
        matcher=payload.matcher,
        dedupe_key=payload.dedupe_key,
        project_id=payload.project_id,
        name=payload.name,
    )
    values = {
        "name": payload.name,
        "unit_label": payload.unit_label,
        "project_id": payload.project_id,
        "dedupe_key": payload.dedupe_key,
        "value_amount": payload.value.amount if payload.value else None,
        "value_currency": payload.value.currency if payload.value else None,
        "is_enabled": payload.is_enabled,
        "backfill_status": "pending",
        "created_by_user_id": current_user.id,
        **_columns(payload.matcher),
    }
    try:
        with db.begin_nested():
            definition = crud_outcome_definition.create(
                db, account_id=account_id, values=values
            )
    except outcome_crud.OutcomeDefinitionLimitError as exc:
        raise _refuse(
            "outcome_definition_limit",
            f"An account holds at most {outcome_crud.MAX_DEFINITIONS_PER_ACCOUNT}"
            " outcome definitions",
        ) from exc
    except IntegrityError as exc:
        raise _refuse(
            "duplicate_name", "Another outcome has this name or type"
        ) from exc
    if definition.matcher_type == "reported":
        outcome_crud.seed_report_outcome_tool(db, account_id=account_id)
    out = _out(definition)
    _audit(db, current_user, "created", new=out.model_dump(mode="json"))
    db.commit()
    outcome_matching.invalidate_definitions(account_id)
    background_tasks.add_task(outcome_matching.run_backfill, definition.id)
    return out


@router.patch(
    "/outcomes/definitions/{definition_id}",
    response_model=OutcomeDefinitionOut,
    summary="Change an outcome definition",
    responses=_REFUSALS,
)
@require_permission("manage_budgets")
def update_outcome_definition(
    definition_id: uuid.UUID,
    payload: OutcomeDefinitionPatch,
    background_tasks: BackgroundTasks,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OutcomeDefinitionOut:
    """Apply the given fields. A changed matcher, dedupe key or project
    drops the definition's events and counts the last 30 days again.

    Raises:
        HTTPException: 404 for another account's definition; 422 as on create.
    """
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    account_id = current_user.account_id
    definition = crud_outcome_definition.get_for_account(
        db, account_id=account_id, definition_id=definition_id
    )
    if definition is None:
        raise HTTPException(status_code=404, detail="Outcome definition not found")
    before = _out(definition)
    given = payload.model_fields_set
    matcher = payload.matcher if payload.matcher is not None else before.matcher
    if matcher.type != definition.matcher_type and "dedupe_key" not in given:
        raise _refuse("invalid_dedupe_key", "A new matcher type needs a dedupe_key")
    dedupe_key = payload.dedupe_key or definition.dedupe_key
    project_id = payload.project_id if "project_id" in given else definition.project_id
    name = payload.name or definition.name
    _validate(
        db,
        account_id=account_id,
        matcher=matcher,
        dedupe_key=dedupe_key,
        project_id=project_id,
        name=name,
        exclude_id=definition.id,
    )
    values: dict[str, Any] = {
        "name": name,
        "unit_label": payload.unit_label or definition.unit_label,
        "project_id": project_id,
        "dedupe_key": dedupe_key,
        **_columns(matcher),
    }
    if "value" in given:
        values["value_amount"] = payload.value.amount if payload.value else None
        values["value_currency"] = payload.value.currency if payload.value else None
    if payload.is_enabled is not None:
        values["is_enabled"] = payload.is_enabled
    recount = (
        _columns(matcher) != _columns(before.matcher)
        or dedupe_key != definition.dedupe_key
        or project_id != definition.project_id
    )
    if recount:
        crud_outcome_event.delete_for_definition(db, definition_id=definition.id)
        values.update(
            backfill_status="pending", backfill_count=None, backfill_completed_at=None
        )
    try:
        with db.begin_nested():
            crud_outcome_definition.update(db, definition=definition, values=values)
    except IntegrityError as exc:
        raise _refuse(
            "duplicate_name", "Another outcome has this name or type"
        ) from exc
    if definition.matcher_type == "reported":
        outcome_crud.seed_report_outcome_tool(db, account_id=account_id)
    db.refresh(definition)
    out = _out(definition)
    _audit(
        db,
        current_user,
        "updated",
        old=before.model_dump(mode="json"),
        new=out.model_dump(mode="json"),
    )
    db.commit()
    outcome_matching.invalidate_definitions(account_id)
    if recount:
        background_tasks.add_task(outcome_matching.run_backfill, definition.id)
    return out


@router.delete(
    "/outcomes/definitions/{definition_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete an outcome definition and its counted events",
)
@require_permission("manage_budgets")
def delete_outcome_definition(
    definition_id: uuid.UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Remove the definition; its events cascade.

    Raises:
        HTTPException: 404 for another account's definition.
    """
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    definition = crud_outcome_definition.get_for_account(
        db, account_id=current_user.account_id, definition_id=definition_id
    )
    if definition is None:
        raise HTTPException(status_code=404, detail="Outcome definition not found")
    before = _out(definition).model_dump(mode="json")
    crud_outcome_definition.delete(db, definition=definition)
    _audit(db, current_user, "deleted", old=before)
    db.commit()
    outcome_matching.invalidate_definitions(current_user.account_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
