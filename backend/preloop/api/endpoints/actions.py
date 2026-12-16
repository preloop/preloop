"""Publish the actions available to the current account membership."""

from threading import Lock

from fastapi import APIRouter, Depends, FastAPI, Request, Response, routing
from fastapi.openapi.utils import get_openapi
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import get_user_permissions
from preloop.models import crud, models
from preloop.models.crud import tool_sets
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services.action_catalogue import (
    ALIAS_PERMISSIONS,
    ActionAccess,
    ActionCatalogue,
    Schema,
    catalogue_for,
    definitions,
)
from preloop.services.configuration_gating import configuration_capabilities
from preloop.utils.permissions import members_have_full_access

router = APIRouter()
_schema_lock = Lock()


def action_schema(app: FastAPI) -> Schema:
    """Generate only the installed action routes on a cold API worker.

    The route table, including extension routers, is fixed at startup. Cache
    its schemas per application. Membership and features are always live.
    """
    if app.openapi_schema:
        return app.openapi_schema
    contexts = getattr(routing, "iter_route_contexts", None)
    if contexts is None:  # Older FastAPI releases only support the full router.
        return app.openapi()
    with _schema_lock:
        cached: Schema | None = getattr(app.state, "action_schema", None)
        if cached is None:
            bindings = {
                binding.apply
                for action in definitions().actions
                for binding in (action, *action.related)
            }
            routes = [
                route
                for route in contexts(app.routes)
                if any(
                    f"{method} {route.path_format}" in bindings
                    for method in route.methods or ()
                )
            ]
            cached = get_openapi(title=app.title, version=app.version, routes=routes)
            app.state.action_schema = cached
        return cached


def action_access(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ActionAccess:
    """Resolve role grants once and reuse the domain capability checks."""
    account_id = str(current_user.account_id)
    context = AuthorizationContext(
        account_id=current_user.account_id, db=db, user=current_user
    )
    permissions = {
        name
        for action in definitions().actions
        for binding in (action, *action.related)
        for name in binding.requires
    } | set(ALIAS_PERMISSIONS.values())
    permissions -= {"tool_sets.can_manage", "ci.can_manage"}
    if not members_have_full_access():
        permissions.intersection_update(get_user_permissions(current_user, db))
    permissions = {p for p in permissions if authorize(context, p).allowed}
    if tool_sets.can_manage(db, current_user):
        permissions.add("tool_sets.can_manage")
    ci = crud.crud_ci_administration.capabilities(db, actor=current_user)
    if ci.available and ci.can_manage:
        permissions.add("ci.can_manage")

    flags = get_plugin_manager().get_enabled_features()["features"]
    features = {key for key, value in flags.items() if value is True}
    if current_user.is_active and getattr(current_user, "_auth_api_key", None) is None:
        features.add("interactive_member")
    else:
        features.discard("interactive_member")
    if flags.get("chat_connections", True):
        features.add("chat_connections")
    if (
        "model_price_overrides" in features
        and not configuration_capabilities(db, account_id)["custom_model_prices"]
    ):
        features.remove("model_price_overrides")
    return ActionAccess(
        account_id, str(current_user.id), frozenset(permissions), frozenset(features)
    )


@router.get("/actions")
def get_actions(
    request: Request,
    response: Response,
    access: ActionAccess = Depends(action_access),
) -> ActionCatalogue:
    """List permitted actions. Each operation still enforces its own checks."""
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Vary"] = "Authorization, Cookie"
    return catalogue_for(action_schema(request.app), access)
