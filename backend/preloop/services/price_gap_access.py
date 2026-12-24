"""Which model records one person may see and price, for price gaps.

A price gap names the model its requests belong to only when the person
could open that model themselves. This mirrors the readable-model rule of
the Models API: the account's own rows that the per-object view hook
allows, and available deployment models. Anything else (another account's
row, a hidden row, a retired or turned-off deployment row, a row that is
gone) is reported as unavailable, without its name, alias or id.
"""

from dataclasses import dataclass
from typing import Callable

from sqlalchemy.orm import Session

from preloop.models import models

Reader = Callable[[models.AIModel], bool]


@dataclass(frozen=True)
class ModelAccess:
    """One person's view of model records, resolved once per request."""

    readable: Reader
    editable: Reader


def price_overrides_available(db: Session, user: models.User) -> bool:
    """Return whether the deployment and this account support price overrides."""
    from preloop.plugins.base import get_plugin_manager
    from preloop.services.configuration_gating import configuration_capabilities

    features = get_plugin_manager().get_enabled_features()["features"]
    return features.get("model_price_overrides") is True and bool(
        configuration_capabilities(db, str(user.account_id)).get("custom_model_prices")
    )


def _can(db: Session, user: models.User, action: str) -> bool:
    from preloop.api.auth.permissions import get_user_permissions
    from preloop.plugins.account_hooks import AuthorizationContext, authorize
    from preloop.utils.permissions import members_have_full_access

    if not members_have_full_access() and action not in set(
        get_user_permissions(user, db)
    ):
        return False
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    return authorize(context, action).allowed


def may_set_prices(db: Session, user: models.User) -> bool:
    """Whether this person can enter a price that changes what Spend adds up.

    The same three answers the price editor needs: the installation allows
    account prices, the plan includes them, and the person may edit models.

    Args:
        db: Database session.
        user: The signed-in person.
    """
    return price_overrides_available(db, user) and _can(db, user, "edit_ai_models")


def model_access(db: Session, user: models.User) -> ModelAccess:
    """Resolve what this person may see and edit among model records.

    Args:
        db: Database session.
        user: The signed-in person.

    Returns:
        ``readable`` and ``editable`` predicates over model rows.
    """
    from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable
    from preloop.services.built_in_models import (
        built_in_models_enabled,
        is_available_built_in_model,
    )
    from preloop.services.hosted_spend_guard import hosted_model_selectable

    may_view = _can(db, user, "view_ai_models")
    may_edit = may_view and _can(db, user, "edit_ai_models")
    built_ins = built_in_models_enabled()
    superuser = getattr(user, "is_superuser", False) is True
    seen: dict[str, bool] = {}

    def readable(model: models.AIModel) -> bool:
        if not may_view:
            return False
        key = str(model.id)
        if key not in seen:
            if model.account_id is None:
                seen[key] = (
                    built_ins
                    and is_available_built_in_model(model)
                    and (hosted_model_selectable(model) or superuser)
                )
            elif model.account_id == user.account_id:
                seen[key] = bool(filter_viewable(db, user, VISIBLE_AI_MODEL, [model]))
            else:
                seen[key] = False
        return seen[key]

    def editable(model: models.AIModel) -> bool:
        # Deployment rows are never edited from an account, whatever state.
        return may_edit and model.account_id == user.account_id and readable(model)

    return ModelAccess(readable=readable, editable=editable)


def no_model_access() -> ModelAccess:
    """A view that names no model record, for callers without one."""
    return ModelAccess(readable=lambda _: False, editable=lambda _: False)
