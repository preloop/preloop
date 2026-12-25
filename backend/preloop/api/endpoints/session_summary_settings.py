"""Read and change one account's session summary setting.

Reading takes the sessions permission: the setting explains why a session has
no summary. Changing it takes ``edit_ai_models``, the permission that already
guards the account's default model.
"""

from __future__ import annotations

from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.config import settings
from preloop.models.crud import crud_ai_model, crud_session_summary_setting
from preloop.models.crud.session_summary_setting import SummaryModelNotUsableError
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.session_summary_setting import (
    SessionSummaryModelOption,
    SessionSummarySettingResponse,
    SessionSummarySettingUpdate,
)
from preloop.services.runtime_session_summary import MODEL_HELP_TEXT, off_reason_text
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

router = APIRouter()

SETTING_PATH = "/runtime-sessions/settings/summaries"
EDIT_PERMISSION = "edit_ai_models"


def _can_edit(db: Session, user: User) -> bool:
    """Whether the caller could save this setting, without raising."""
    try:
        ensure_permission_in_oss(db, user, EDIT_PERMISSION)
    except HTTPException:
        return False
    return (
        user_holds_permission(db, user, EDIT_PERMISSION)
        and authorize(
            AuthorizationContext(db=db, user=user, account_id=user.account_id),
            EDIT_PERMISSION,
        ).allowed
    )


def _to_response(
    db: Session, *, account_id: Any, can_edit: bool
) -> SessionSummarySettingResponse:
    """Publish the setting with the model that writes summaries now."""
    setting = crud_session_summary_setting.get_for_account(db, account_id=account_id)
    current = crud_session_summary_setting.resolve_model(
        db, account_id=account_id, setting=setting
    )
    default = (
        crud_ai_model.get_default_active_model(db, account_id=account_id)
        if current.state == "chosen"
        else current.model
    )
    models = (
        crud_ai_model.list_server_side_models(db, account_id=account_id)
        if can_edit
        else []
    )
    stopped = setting if setting is not None and not setting.enabled else None
    return SessionSummarySettingResponse(
        enabled=stopped is None,
        off_since=stopped.disabled_at if stopped else None,
        auto_disabled=stopped is not None and stopped.auto_disabled,
        off_reason=off_reason_text(stopped) if stopped else None,
        last_failure_model=setting.last_failure_model if setting else None,
        failure_threshold=settings.session_summary_failure_threshold,
        ai_model_id=setting.ai_model_id if setting else None,
        model_state=current.state,
        chosen_model_name=current.chosen_name,
        effective_model_name=current.model.name if current.model else None,
        default_model_name=default.name if default else None,
        model_help=MODEL_HELP_TEXT,
        can_edit=can_edit,
        models=[
            SessionSummaryModelOption(
                id=model.id, name=model.name, provider_name=model.provider_name
            )
            for model in models
        ],
    )


def _audited(value: SessionSummarySettingResponse) -> dict[str, Any]:
    """The two choices a person makes, as the audit trail stores them."""
    chosen: Optional[Any] = value.ai_model_id
    return {
        "enabled": value.enabled,
        "ai_model_id": str(chosen) if chosen else None,
        "model": value.chosen_model_name,
    }


@router.get(
    SETTING_PATH,
    response_model=SessionSummarySettingResponse,
    summary="Read this account's session summary setting",
)
@require_permission("view_runtime_sessions")
def read_session_summary_setting(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionSummarySettingResponse:
    """Return whether summaries are on and why they stopped if they did.

    An account that never changed it reads ``enabled = true`` with its
    default model.
    """
    return _to_response(db, account_id=account.id, can_edit=_can_edit(db, current_user))


@router.put(
    SETTING_PATH,
    response_model=SessionSummarySettingResponse,
    summary="Turn session summaries on or off, or choose their model",
)
@require_permission(EDIT_PERMISSION)
def update_session_summary_setting(
    payload: SessionSummarySettingUpdate,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionSummarySettingResponse:
    """Change the setting. Summaries already written stay.

    Turning summaries on resets the count of failures. Choosing a model does
    not turn them on.
    """
    ensure_permission_in_oss(db, current_user, EDIT_PERMISSION)
    before = _audited(_to_response(db, account_id=account.id, can_edit=False))
    try:
        if "ai_model_id" in payload.model_fields_set:
            crud_session_summary_setting.set_model(
                db,
                account_id=account.id,
                ai_model_id=payload.ai_model_id,
                user_id=current_user.id,
                commit=False,
            )
    except SummaryModelNotUsableError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "model_not_usable", "message": str(exc)},
        ) from exc
    if payload.enabled is not None:
        crud_session_summary_setting.set_enabled(
            db,
            account_id=account.id,
            enabled=payload.enabled,
            user_id=current_user.id,
            commit=False,
        )
    db.commit()
    result = _to_response(db, account_id=account.id, can_edit=True)
    after = _audited(result)
    if after != before:
        log_config_change(
            db,
            user=current_user,
            config_type="session_summaries",
            action="updated",
            old_value=before,
            new_value=after,
        )
    return result
