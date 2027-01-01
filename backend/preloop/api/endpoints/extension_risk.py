"""Risk checks of extension text: overview, start, one result and the setting.

A check is advice. No route here approves or denies anything. Text and
findings follow the rules of extension content: ``manage_agents`` to read, an
audit row per read, and nothing of them in logs or error messages.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.api.deps import get_budget_enforcer
from preloop.api.endpoints.extension_content import (
    READ_PERMISSION,
    SETTINGS_PERMISSION,
    ContentRoute,
)
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_audit_log,
    crud_extension_risk_check,
)
from preloop.models.crud.extension_risk_check import Target
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.discovered_extension import HASH_PATTERN
from preloop.schemas.extension_content import ContentKind
from preloop.schemas.extension_risk import (
    RiskCounts,
    RiskInventory,
    RiskInventoryRequest,
    RiskFinding,
    RiskModelOption,
    RiskOverview,
    RiskRead,
    RiskSettingsResponse,
    RiskSettingsUpdate,
    RiskStart,
)
from preloop.services import extension_content as content_policy
from preloop.services import extension_risk as risk
from preloop.services import extension_risk_jobs as jobs
from preloop.services.model_gateway_budget import is_built_in_hosted_model
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

router = APIRouter(route_class=ContentRoute)


def _may_change(db: Session, user: models.User) -> bool:
    """Whether the setting would accept a change from this person."""
    return (
        user_holds_permission(db, user, SETTINGS_PERMISSION)
        and authorize(
            AuthorizationContext(db=db, user=user, account_id=user.account_id),
            SETTINGS_PERMISSION,
        ).allowed
    )


def _may_turn_on(db: Session, user: models.User) -> bool:
    """Whether automatic checks could run as this person."""
    return _may_change(db, user) and user_holds_permission(db, user, jobs.PERMISSION)


def _overview(db: Session, account: models.Account, user: models.User) -> RiskOverview:
    facts = jobs.overview(db, account)
    model = facts["model"].model
    return RiskOverview(
        auto_check=facts["auto_check"],
        can_change_auto=_may_turn_on(db, user),
        model_id=model.id if model else None,
        model_name=model.name if model else None,
        included_model=bool(model and is_built_in_hosted_model(model)),
        counts=RiskCounts(**facts["counts"]),
        to_check=facts["to_check"],
        input_tokens=facts["input_tokens"],
        output_tokens=facts["output_tokens"],
        cost_usd=facts["cost_usd"],
        problem=facts["problem"],
        last_failure=facts["last_failure"],
    )


@router.get("/agents/extension-risk", response_model=RiskOverview)
@require_permission(READ_PERMISSION)
def read_risk_overview(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RiskOverview:
    """Count waiting items by result, with the model and the estimated cost.

    A queue that a restart left behind continues from here.
    """
    ensure_permission_in_oss(db, current_user, READ_PERMISSION)
    result = _overview(db, account, current_user)
    if result.counts.checking:
        jobs.start(account.id, budget_enforcer)
    return result


@router.post("/agents/extension-risk/inventory", response_model=RiskInventory)
@require_permission(READ_PERMISSION)
def preview_inventory_risk(
    payload: RiskInventoryRequest,
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RiskInventory:
    """Preview present text and model prices. Only resume already confirmed jobs."""
    ensure_permission_in_oss(db, current_user, READ_PERMISSION)
    response.headers["Cache-Control"] = "no-store"
    selection = (
        None
        if payload.selection is None
        else {
            (item.agent_kind, item.extension_kind, item.extension_id)
            for item in payload.selection
        }
    )
    plan = jobs.inventory_plan(db, account, current_user, selection=selection)
    if any(entry.check.status in ("waiting", "running") for entry in plan.entries):
        jobs.start(account.id, budget_enforcer)
    return plan


@router.post(
    "/agents/extension-risk/checks",
    response_model=RiskOverview,
    status_code=202,
    responses={
        403: {"description": "Automatic checks need another permission"},
        409: {"description": "model_changed or no_model: read the overview again"},
    },
)
@require_permission(READ_PERMISSION)
def start_risk_checks(
    payload: RiskStart,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RiskOverview:
    """Check confirmed inventory versions or waiting Inbox items.

    The calls run as this person, under the account's budgets. An item that
    has a result is never checked again.

    Raises:
        HTTPException: 409 when another model than the one shown would answer,
            403 when this person may not turn automatic checks on.
    """
    ensure_permission_in_oss(db, current_user, READ_PERMISSION)
    if payload.auto_check and not _may_turn_on(db, current_user):
        raise HTTPException(403, "Automatic checks need the policy permission")
    account = crud_account.lock_for_update(db, account_id=account.id)
    only = (
        None
        if payload.items is None
        else [
            (item.extension_kind, item.content_hash, item.baseline_hash or "")
            for item in payload.items
        ]
    )
    if payload.inventory:
        if not only or payload.auto_check or not payload.confirmation:
            raise HTTPException(422, "Confirm specific inventory versions and a model.")
        plan = jobs.inventory_plan(db, account, current_user, only=set(only))
        choice = next(
            (option for option in plan.models if option.id == payload.model_id), None
        )
        if (
            plan.problem
            or choice is None
            or choice.confirmation != payload.confirmation
            or len(plan.items) != len(only)
        ):
            raise HTTPException(409, "The estimate changed. Review it again.")
        model = next(
            (
                m
                for m in jobs.manual_models(db, current_user)
                if m.id == payload.model_id
            ),
            None,
        )
    else:
        model = jobs.resolve_model(db, account).model
    if model is None or model.id != payload.model_id:
        raise HTTPException(
            409,
            detail={
                "code": "model_changed" if model else "no_model",
                "message": "The model changed. Read the estimate again.",
            },
        )
    if payload.inventory and only:
        queued = crud_extension_risk_check.enqueue(
            db,
            account_id=account.id,
            targets=[Target(key, "") for key in only],
            user_id=current_user.id,
            retry_failed=True,
            destination=jobs.destination(model),
        )
    else:
        queued = jobs.request_checks(db, account, current_user, only=only, model=model)
    turned_on = payload.auto_check and not jobs.resolve(account.meta_data).auto_check
    if turned_on:
        crud_account.save_metadata(
            db,
            account=account,
            meta_data=jobs.updated_meta(
                account.meta_data, user_id=current_user.id, auto_check=True
            ),
        )
        _audit_setting(db, account, current_user, {"auto_check": True})
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action=jobs.AUDIT_STARTED,
        resource_type="extension_content",
        resource_id="account",
        status="success",
        details={"checks": queued, "model": model.name},
        commit=False,
    )
    db.commit()
    jobs.start(account.id, budget_enforcer)
    return _overview(db, account, current_user)


@router.get(
    "/agents/extension-content/{extension_kind}/{content_hash}/risk",
    response_model=RiskRead,
    responses={404: {"description": "This version was not checked"}},
)
@require_permission(READ_PERMISSION)
def read_risk_check(
    response: Response,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    extension_kind: ContentKind = Path(),
    content_hash: str = Path(pattern=HASH_PATTERN),
    baseline_hash: str | None = Query(default=None, pattern=HASH_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RiskRead:
    """Read what a check found, with the quoted lines. Every read is audited."""
    ensure_permission_in_oss(db, current_user, READ_PERMISSION)
    response.headers["Cache-Control"] = "no-store"
    row = crud_extension_risk_check.get(
        db,
        account_id=account.id,
        key=(extension_kind, content_hash, baseline_hash or ""),
    )
    if row is None:
        raise HTTPException(404, "This version was not checked")
    try:
        details = crud_extension_risk_check.details(row)
    except ValueError as exc:
        raise HTTPException(409, "The stored result cannot be decrypted") from exc
    result = RiskRead(
        status=row.status,  # type: ignore[arg-type]
        risk=row.risk,  # type: ignore[arg-type]
        coverage=row.coverage,  # type: ignore[arg-type]
        model_name=row.model_name,
        checked_at=row.checked_at.isoformat() if row.checked_at else None,
        failure=risk.reason_text(row.failure_reason) if row.failure_reason else None,
        summary=details.get("summary") or "",
        findings=[
            RiskFinding(**finding, label=risk.CATEGORIES[finding["category"]])
            for finding in details.get("findings") or []
        ],
        unread=details.get("unread") or [],
        redacted=bool(details.get("redacted")),
        baseline_missing=bool(details.get("baseline_missing")),
    )
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action=content_policy.AUDIT_READ,
        resource_type="extension_content",
        resource_id=row.content_hash,
        status="success",
        details={"extension_kind": row.extension_kind, "part": "risk_check"},
        commit=False,
    )
    db.commit()
    return result


def _settings(
    db: Session, account: models.Account, user: models.User
) -> RiskSettingsResponse:
    can_edit = _may_change(db, user)
    setting = jobs.resolve(account.meta_data)
    chosen = jobs.resolve_model(db, account)
    default = crud_ai_model.get_default_active_model(db, account_id=str(account.id))
    return RiskSettingsResponse(
        auto_check=setting.auto_check,
        ai_model_id=setting.ai_model_id,  # type: ignore[arg-type]
        model_state=chosen.state,  # type: ignore[arg-type]
        chosen_model_name=chosen.chosen_name,
        effective_model_name=chosen.model.name if chosen.model else None,
        default_model_name=default.name if default else None,
        can_edit=can_edit,
        can_turn_on=_may_turn_on(db, user),
        models=[
            RiskModelOption(
                id=model.id, name=model.name, provider_name=model.provider_name
            )
            for model in (jobs.usable_models(db, account.id) if can_edit else [])
        ],
    )


def _audit_setting(
    db: Session, account: models.Account, user: models.User, changed: dict[str, Any]
) -> None:
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=user.id,
        action=jobs.AUDIT_SETTINGS,
        resource_type="account_settings",
        resource_id=jobs.META_KEY,
        status="success",
        details={"changed": changed},
        commit=False,
    )


@router.get("/account/extension-risk/settings", response_model=RiskSettingsResponse)
@require_permission("view_agents")
def get_risk_settings(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RiskSettingsResponse:
    """Return whether new changes are checked, and by which model."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    return _settings(db, account, current_user)


@router.put(
    "/account/extension-risk/settings",
    response_model=RiskSettingsResponse,
    responses={
        403: {"description": "Automatic checks run as a person who may review"},
        422: {"description": "model_not_usable for this account"},
    },
)
@require_permission(SETTINGS_PERMISSION)
def update_risk_settings(
    payload: RiskSettingsUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> RiskSettingsResponse:
    """Turn automatic checks on or off, or choose the model.

    Turning them on checks what waits now as well. Results already stored
    stay. Automatic checks run and are metered as the person who turned them
    on.
    """
    ensure_permission_in_oss(db, current_user, SETTINGS_PERMISSION)
    if payload.auto_check and not _may_turn_on(db, current_user):
        raise HTTPException(403, "Turning it on also needs permission to manage agents")
    account = crud_account.lock_for_update(db, account_id=account.id)
    before = jobs.resolve(account.meta_data)
    chooses = "ai_model_id" in payload.model_fields_set
    model = None
    if chooses and payload.ai_model_id is not None:
        usable = jobs.usable_models(db, account.id)
        model = next((m for m in usable if m.id == payload.ai_model_id), None)
        if model is None:
            raise HTTPException(
                422,
                detail={
                    "code": "model_not_usable",
                    "message": "This model cannot be used for risk checks.",
                },
            )
    updated = jobs.updated_meta(
        account.meta_data,
        user_id=current_user.id,
        auto_check=payload.auto_check,
        model=model,
        clear_model=chooses and model is None,
    )
    after = jobs.resolve(updated)
    changed: dict[str, Any] = {}
    if before.auto_check != after.auto_check:
        changed["auto_check"] = after.auto_check
    if before.ai_model_id != after.ai_model_id:
        changed["model"] = after.ai_model_name
    if changed:
        crud_account.save_metadata(db, account=account, meta_data=updated)
        _audit_setting(db, account, current_user, changed)
    db.commit()
    db.refresh(account)
    if changed.get("auto_check"):
        jobs.start(account.id, budget_enforcer, find_new=True)
    return _settings(db, account, current_user)
