"""Usage actions for the issue routes.

``create_issue`` is only the collection POST. Nested POSTs that contain
``/issues`` must not be counted as issue creation.
"""

from typing import Any, Optional
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from preloop.api.app import ApiUsageMiddleware, api_usage_action_type
from preloop.models import models
from preloop.services.api_usage_recorder import ApiUsageRecord


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("POST", "/api/v1/issues", "create_issue"),
        ("POST", "/api/v1/issues/", "create_issue"),
        ("POST", "/api/v1/issues/abc/comments", None),
        ("POST", "/api/v1/issues/abc/lifecycle/refine", None),
        ("POST", "/api/v1/issues/search", None),
        ("POST", "/api/v1/cost/by-issue", None),
        ("PUT", "/api/v1/issues/abc", "update_issue"),
        ("PATCH", "/api/v1/issues/abc", "update_issue"),
        ("DELETE", "/api/v1/issues/abc", "delete_issue"),
        ("GET", "/api/v1/issues", None),
        ("POST", "/api/v1/issues-count", None),
    ],
)
def test_api_usage_action_type_matches_the_issue_routes(
    method: str, path: str, expected: Optional[str]
) -> None:
    """Only the issue collection and item routes get an issue action."""
    assert api_usage_action_type(method, path) == expected


def _request(method: str, path: str) -> Request:
    """Build a request the usage middleware can classify."""
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"authorization", b"Bearer token")],
            "client": ("127.0.0.1", 123),
            "server": ("test", 80),
        }
    )


@pytest.mark.asyncio
async def test_usage_middleware_does_not_count_nested_issue_posts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/v1/issues/{id}/comments is not create_issue."""

    async def _app(scope: Any, receive: Any, send: Any) -> None:
        return None

    recorded: list[ApiUsageRecord] = []

    def _capture(record: ApiUsageRecord) -> None:
        recorded.append(record)

    class _Token:
        def __init__(self, sub: str) -> None:
            self.sub = sub

    def _decode(token: str) -> _Token:
        return _Token(str(uuid4()))

    monkeypatch.setattr("preloop.api.app.record_api_usage", _capture)
    monkeypatch.setattr("preloop.api.auth.jwt.decode_token", _decode)

    async def call_next(request: Request) -> Response:
        return Response(status_code=201)

    middleware = ApiUsageMiddleware(_app)
    await middleware.dispatch(
        _request("POST", "/api/v1/issues/abc/comments"), call_next
    )
    await middleware.dispatch(_request("POST", "/api/v1/issues"), call_next)

    assert [record.action_type for record in recorded] == [None, "create_issue"]


@pytest.mark.asyncio
async def test_poll_counts(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, test_user: models.User
) -> None:
    """Only session polls skip usage. Every request still reaches traffic."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from preloop.api.traffic_attribution import attribute_principal
    from preloop.models.crud import crud_api_usage

    traffic = MagicMock()
    monkeypatch.setattr("preloop.api.app.usage_logging_enabled", lambda: True)
    monkeypatch.setattr(
        "preloop.services.api_traffic_recorder.get_api_traffic_recorder",
        lambda: traffic,
    )
    monkeypatch.setattr(
        "preloop.api.auth.jwt.decode_token",
        lambda token: SimpleNamespace(sub=str(test_user.id)),
    )

    def persist(record: ApiUsageRecord) -> None:
        db_session.add(models.ApiUsage(**vars(record)))
        db_session.flush()

    monkeypatch.setattr("preloop.api.app.record_api_usage", persist)
    middleware = ApiUsageMiddleware(MagicMock())
    path = "/api/v1/approval-requests"
    crud_api_usage.log_request(
        db_session,
        username=test_user.username,
        endpoint=path,
        method="GET",
        status_code=200,
        duration=0,
    )

    async def respond(request: Request) -> Response:
        return Response(status_code=200)

    for method, route, kind in [
        ("GET", path, "session"),
        ("GET", "/api/v1/account/gateway-usage/summary", "session"),
        ("GET", "/api/v1/runner-notices", "session"),
        ("GET", path, "api_key"),
        ("GET", path, "runtime_key"),
        ("GET", path, "ci_identity"),
        ("POST", path, "session"),
        ("GET", "/api/v1/mcp", "session"),
        ("GET", "/api/v1/issues", "session"),
    ]:
        request = _request(method, route)
        attribute_principal(
            request,
            kind=kind,
            principal_id=test_user.id,
            account_id=test_user.account_id,
        )
        await middleware.dispatch(request, respond)

    assert traffic.record.call_count == 9
    stats = crud_api_usage.get_statistics_for_user(
        db_session, username=test_user.username
    )
    assert stats["total_requests"] == 7
    assert sum(stats["requests_by_date"].values()) == 7
    assert stats["requests_by_endpoint"] == {
        path: 5,
        "/api/v1/mcp": 1,
        "/api/v1/issues": 1,
    }


@pytest.mark.parametrize(
    "route",
    [
        "/api/v1/approval-requests",
        "/api/v1/account/gateway-usage/summary",
        "/api/v1/runner-notices",
        "/api/v1/account/kill-switch/status",
        "/api/v1/approval-bypasses/status",
    ],
)
def test_console_poll_requires_session(route: str) -> None:
    """An unattributed read must never be treated as a console poll."""
    from preloop.api.app import is_console_poll
    from preloop.api.traffic_attribution import attribute_principal

    request = _request("GET", route)
    assert not is_console_poll(request)
    attribute_principal(
        request, kind="session", principal_id=uuid4(), account_id=uuid4()
    )
    assert is_console_poll(request)
