"""Persistence for the per account session summary setting.

Every function is account scoped. The failure count changes under a row lock,
so attempts that end at the same moment on different replicas count once each
and exactly one of them switches summaries off.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Optional

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models.ai_model import AIModel
from ..models.session_summary_setting import SessionSummarySetting
from .base import CRUDBase

#: ``default``: nobody chose a model. ``chosen``: the chosen model writes
#: summaries. ``deleted`` and ``unavailable``: the chosen model cannot, so the
#: account's default model does.
SummaryModelState = Literal["default", "chosen", "deleted", "unavailable"]


class SummaryModelNotUsableError(ValueError):
    """The requested model cannot write summaries for this account."""


@dataclass(frozen=True)
class SummaryModel:
    """The model that writes summaries now, and why it is that one."""

    model: Optional[AIModel]
    state: SummaryModelState
    #: Name of the chosen model, also after it was deleted.
    chosen_name: Optional[str] = None


class CRUDSessionSummarySetting(CRUDBase[SessionSummarySetting]):
    """CRUD operations for :class:`SessionSummarySetting`."""

    def get_for_account(
        self, db: Session, *, account_id: Any
    ) -> Optional[SessionSummarySetting]:
        """Return the account's setting, or ``None`` when it was never changed."""
        return (
            db.query(SessionSummarySetting)
            .filter(SessionSummarySetting.account_id == account_id)
            .populate_existing()
            .one_or_none()
        )

    def is_enabled(self, db: Session, *, account_id: Any) -> bool:
        """Whether summaries are on. An account without a row has them on."""
        enabled = (
            db.query(SessionSummarySetting.enabled)
            .filter(SessionSummarySetting.account_id == account_id)
            .scalar()
        )
        return enabled is not False

    def _locked(self, db: Session, *, account_id: Any) -> SessionSummarySetting:
        """Return the account's row locked for update, creating it if absent."""
        db.execute(
            insert(SessionSummarySetting)
            .values(id=uuid.uuid4(), account_id=account_id)
            .on_conflict_do_nothing(index_elements=["account_id"])
        )
        return (
            db.query(SessionSummarySetting)
            .filter(SessionSummarySetting.account_id == account_id)
            .populate_existing()
            .with_for_update()
            .one()
        )

    def resolve_model(
        self,
        db: Session,
        *,
        account_id: Any,
        setting: Optional[SessionSummarySetting],
    ) -> SummaryModel:
        """Return the model that writes this account's summaries now.

        Args:
            db: Database session.
            account_id: Owning account id.
            setting: The account's row, or ``None`` when there is none.

        Returns:
            The chosen model while it can be used, otherwise the account's
            default model with the state that says why. ``model`` is ``None``
            when the account has no model for its own generation calls.
        """
        from . import crud_ai_model

        name = setting.ai_model_name if setting is not None else None
        chosen_id = setting.ai_model_id if setting is not None else None
        state: SummaryModelState = "deleted" if name else "default"
        if chosen_id is not None:
            for model in crud_ai_model.list_server_side_models(
                db, account_id=account_id
            ):
                if model.id == chosen_id:
                    return SummaryModel(model, "chosen", model.name)
            state = "unavailable"
        return SummaryModel(
            crud_ai_model.get_default_active_model(db, account_id=account_id),
            state,
            name,
        )

    def set_enabled(
        self,
        db: Session,
        *,
        account_id: Any,
        enabled: bool,
        user_id: Optional[Any] = None,
        now: Optional[datetime] = None,
        commit: bool = True,
    ) -> SessionSummarySetting:
        """Turn summaries on or off for a person.

        Turning them on resets the failure count and clears what stopped them.
        Saving the current state again changes nothing.

        Args:
            db: Database session.
            account_id: Owning account id.
            enabled: The new state.
            user_id: Who changed it.
            now: Time of the change.
            commit: Whether to commit here.

        Returns:
            The stored row.
        """
        setting = self._locked(db, account_id=account_id)
        moment = now or datetime.now(UTC)
        if enabled and not setting.enabled:
            setting.consecutive_failures = 0
            setting.enabled_at = moment
            setting.disabled_at = None
            setting.auto_disabled = False
            setting.last_failure_reason = None
            setting.last_failure_model = None
            setting.last_failure_at = None
            setting.updated_by_user_id = user_id
        elif not enabled and setting.enabled:
            setting.disabled_at = moment
            setting.auto_disabled = False
            setting.updated_by_user_id = user_id
        setting.enabled = enabled
        db.flush()
        if commit:
            db.commit()
        return setting

    def set_model(
        self,
        db: Session,
        *,
        account_id: Any,
        ai_model_id: Optional[Any],
        user_id: Optional[Any] = None,
        commit: bool = True,
    ) -> SessionSummarySetting:
        """Choose the summary model, or the account's default with ``None``.

        Args:
            db: Database session.
            account_id: Owning account id.
            ai_model_id: One of the account's usable models, or ``None``.
            user_id: Who changed it.
            commit: Whether to commit here.

        Returns:
            The stored row.

        Raises:
            SummaryModelNotUsableError: The model is not one this account can
                use for Preloop's own generation calls.
        """
        from . import crud_ai_model

        name: Optional[str] = None
        if ai_model_id is not None:
            name = next(
                (
                    model.name
                    for model in crud_ai_model.list_server_side_models(
                        db, account_id=account_id
                    )
                    if str(model.id) == str(ai_model_id)
                ),
                None,
            )
            if name is None:
                raise SummaryModelNotUsableError(
                    "Choose one of this account's language models that has its "
                    "own API credentials."
                )
        setting = self._locked(db, account_id=account_id)
        setting.ai_model_id = ai_model_id
        setting.ai_model_name = name[:255] if name else None
        setting.updated_by_user_id = user_id
        db.flush()
        if commit:
            db.commit()
        return setting

    def record_success(self, db: Session, *, account_id: Any) -> None:
        """Reset the failure count after a summary was written."""
        # Healthy accounts have nothing to reset and take no write.
        db.execute(
            update(SessionSummarySetting)
            .where(
                SessionSummarySetting.account_id == account_id,
                SessionSummarySetting.enabled.is_(True),
                SessionSummarySetting.consecutive_failures > 0,
            )
            .values(consecutive_failures=0)
            .execution_options(synchronize_session=False)
        )
        db.commit()

    def record_failure(
        self,
        db: Session,
        *,
        account_id: Any,
        reason: str,
        model_name: Optional[str],
        threshold: int,
        started_at: datetime,
        now: Optional[datetime] = None,
    ) -> bool:
        """Count one failed attempt and switch summaries off at the threshold.

        An attempt that ends after summaries were switched off, or that began
        before a person turned them back on, does not count.

        Args:
            db: Database session.
            account_id: Owning account id.
            reason: Short failure code.
            model_name: Name of the model that was asked, if there was one.
            threshold: Failures in a row that switch summaries off.
            started_at: When the attempt began.
            now: Time the attempt failed.

        Returns:
            True when this failure switched summaries off.
        """
        setting = self._locked(db, account_id=account_id)
        moment = now or datetime.now(UTC)
        stale = setting.enabled_at is not None and started_at < setting.enabled_at
        switched_off = False
        if setting.enabled and not stale:
            setting.consecutive_failures += 1
            setting.last_failure_reason = reason[:64]
            setting.last_failure_model = model_name[:255] if model_name else None
            setting.last_failure_at = moment
            if setting.consecutive_failures >= max(1, threshold):
                setting.enabled = False
                setting.auto_disabled = True
                setting.disabled_at = moment
                switched_off = True
        db.commit()
        return switched_off
