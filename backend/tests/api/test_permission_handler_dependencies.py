"""Permission contracts on the registered application and console requests."""

import inspect
import runpy
from collections.abc import Callable
from functools import wraps
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock

import fastapi.encoders
import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.api.auth import get_current_active_user
from preloop.api.auth import permissions as auth
from preloop.api.endpoints import mcp_servers, tools
from preloop.api.endpoints.approval_requests import _require_approval_permission
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.permission_dependencies import permission_routes
from preloop.config import settings
from preloop.models import crud, models
from preloop.models.db.session import get_db_session
from preloop.plugins.base import PluginManager
from preloop.utils import permissions

Handler = Callable[..., Any]


def test_registered_permission_routes_supply_dependencies(client: TestClient) -> None:
    """Check core and every plugin router installed in this edition."""
    checked = set()
    for path, endpoint, _ in permission_routes(client.app):
        assert {"current_user", "db"} <= inspect.signature(
            endpoint
        ).parameters.keys(), path
        checked.add(path)
    assert {
        "/api/v1/mcp-servers/catalog",
        "/api/v1/approval-workflows/slack-test",
    } <= checked


@pytest.mark.parametrize(
    "decorate",
    [
        permissions.require_permission,
        auth.require_permission,
        auth.require_any_permission,
        auth.require_all_permissions,
        _require_approval_permission,
    ],
)
def test_startup_rejects_missing_injection(
    decorate: Callable[[str], Callable[[Handler], Handler]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A query parameter named db cannot satisfy a permission wrapper."""
    child = FastAPI()

    @child.get("/protected")
    @decorate("view_mcp_servers")
    async def broken(
        current_user: Any = Depends(get_current_active_user), db: str = ""
    ) -> None:
        pass

    def register_routes(manager: PluginManager, app: FastAPI) -> None:
        app.mount("/plugin", child)

    monkeypatch.setattr(PluginManager, "register_routes", register_routes)
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "api")
    previous_encoder = fastapi.encoders.jsonable_encoder
    with pytest.raises(TypeError, match=r"broken .*requires FastAPI dependencies: db"):
        create_app()
    assert fastapi.encoders.jsonable_encoder is previous_encoder


@pytest.fixture
def enforcing_app(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    test_user: models.User,
    db_session: Session,
) -> FastAPI:
    """Bind the router to active RBAC, using the core role resolver in OSS."""
    module: ModuleType = request.param
    monkeypatch.setenv("DISABLE_RBAC", "false")
    monkeypatch.setattr(settings, "disable_rbac", False)
    router = module.router
    if permissions.members_have_full_access():

        def require(permission: str) -> Callable[[Handler], Handler]:
            def decorate(handler: Handler) -> Handler:
                def check(kwargs: dict[str, Any]) -> None:
                    if not auth.has_permission(
                        kwargs["current_user"], permission, kwargs["db"]
                    ):
                        raise HTTPException(403, detail=permission)

                if inspect.iscoroutinefunction(handler):

                    @wraps(handler)
                    async def checked_async(*args: Any, **kwargs: Any) -> Any:
                        await run_db_off_loop(lambda: check(kwargs))
                        return await handler(*args, **kwargs)

                    return checked_async

                @wraps(handler)
                def checked(*args: Any, **kwargs: Any) -> Any:
                    check(kwargs)
                    return handler(*args, **kwargs)

                return checked

            return decorate

        monkeypatch.setattr(permissions, "_plugin_require_permission", require)
        # The plugin is bound at decoration. Leave the shared router untouched.
        assert module.__file__ is not None
        router = runpy.run_path(module.__file__, run_name=module.__name__ + "_rbac")[
            "router"
        ]

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    app.dependency_overrides[get_db_session] = lambda: db_session
    return app


@pytest.mark.parametrize(
    "enforcing_app,method,path,body",
    [
        (mcp_servers, "GET", "/api/v1/mcp-servers/catalog", None),
        (
            tools,
            "POST",
            "/api/v1/approval-workflows/slack-test",
            {"webhook_url": "https://hooks.slack.com/services/T/B/example"},
        ),
    ],
    indirect=["enforcing_app"],
)
def test_console_requests_with_rbac(
    enforcing_app: FastAPI,
    method: str,
    path: str,
    body: dict[str, str] | None,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An owner can use the console action and a roleless member is denied."""
    slack = AsyncMock(return_value=httpx.Response(200, text="ok"))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", slack)
    with TestClient(enforcing_app) as client:
        response = client.request(method, path, json=body)
        assert response.status_code == 200, response.text
        if body is None:
            assert any(entry["starter_rules"] for entry in response.json())
        else:
            assert response.json()["ok"]
            slack.assert_awaited_once()

        member = crud.crud_user.create(
            db_session,
            obj_in={
                "account_id": test_user.account_id,
                "username": "member",
                "email": "member@example.com",
                "hashed_password": "unused",
                "is_active": True,
            },
        )
        enforcing_app.dependency_overrides[get_current_active_user] = lambda: member
        slack.reset_mock()
        assert client.request(method, path, json=body).status_code == 403
        slack.assert_not_called()
