"""An error report never carries the sign-in of the request that failed.

Each test signs in the way a caller does, breaks the endpoint after the real
authentication ran, and searches the whole report, local variables of every
frame included, for the credential and for any part of it.
"""

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import fastapi
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import create_access_token, get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.api.endpoints import agent_permission
from preloop.models.crud import crud_api_key, crud_flow, crud_flow_execution
from preloop.models.models.user import User
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.utils.sentry_filters import event_scrubber, sentry_before_send
from tests.services.test_contribution_boundaries import Reports

PART = 16


def assert_absent(credential: str, sent: str) -> None:
    """Neither the credential nor any 16 characters of it were sent."""
    parts = {credential[i : i + PART] for i in range(len(credential) - PART + 1)}
    # The message names no part: a failure must not print one either.
    assert parts and not any(part in sent for part in parts), "credential in report"


def _broken(*args: Any, **kwargs: Any) -> Any:
    raise RuntimeError("broken on purpose")


def _as_the_server_sees_it(exc: BaseException) -> BaseException:
    """Drop the frames of the test and its client, which hold the credential."""
    trace = exc.__traceback__
    while trace and trace.tb_frame.f_globals["__name__"] != "fastapi.applications":
        trace = trace.tb_next
    assert trace
    return exc.with_traceback(trace)


def _session(db: Session, user: User) -> str:
    return create_access_token({"sub": str(user.id), "scopes": []})


def _api_key(db: Session, user: User) -> str:
    # The 40 letters and digits the console issues.
    value = "k7Qm2ZrT9xWb4LcV8nHs3JfD6pGy1KtR5vXa0MeN"
    crud_api_key.create_runtime_key(
        db, name="console", account_id=user.account_id, user_id=user.id, key_value=value
    )
    return value


def _flow_token(db: Session, user: User) -> str:
    flow = crud_flow.create(
        db=db,
        flow_in=FlowCreate(
            name="Report",
            prompt_template="Report",
            trigger_event_source="github",
            trigger_event_types=["pull_request_opened"],
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=user.account_id,
        ),
        account_id=user.account_id,
    )
    execution = crud_flow_execution.create(
        db, FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
    )
    db.flush()
    token = crud_api_key.create_runtime_key(
        db,
        name="flow run",
        account_id=user.account_id,
        user_id=user.id,
        context_data={"flow_id": str(flow.id), "flow_execution_id": str(execution.id)},
    )[1]
    assert token.startswith("flow_")
    return token


ME = "/api/v1/auth/users/me"
OPENAI = "/openai/v1/models"
ANTHROPIC = "/anthropic/v1/models"
GEMINI = "/gemini/v1beta/models"


@pytest.mark.parametrize(
    ("issue", "path", "header"),
    [
        pytest.param(_session, ME, "Authorization", id="browser-session"),
        pytest.param(_api_key, ME, "Authorization", id="api-key"),
        pytest.param(_api_key, OPENAI, "Authorization", id="gateway-openai"),
        pytest.param(_api_key, ANTHROPIC, "x-api-key", id="gateway-anthropic"),
        pytest.param(_api_key, GEMINI, "x-goog-api-key", id="gateway-gemini"),
        pytest.param(_flow_token, OPENAI, "Authorization", id="flow-token"),
        pytest.param(_flow_token, ANTHROPIC, "x-api-key", id="flow-token-x-api-key"),
    ],
)
def test_a_failed_request_reports_nothing_of_its_sign_in(
    app: fastapi.FastAPI,
    db_session: Session,
    test_user: User,
    monkeypatch: pytest.MonkeyPatch,
    issue: Callable[[Session, User], str],
    path: str,
    header: str,
) -> None:
    """The real sign-in runs, the endpoint breaks, the report is clean."""
    for replaced in (get_current_active_user, get_current_actor):
        app.dependency_overrides.pop(replaced)
    monkeypatch.setattr("preloop.api.auth.router._build_auth_user_response", _broken)
    for name in ("list_models", "list_anthropic_models"):
        monkeypatch.setattr(OpenAIGatewayService, name, _broken)
    monkeypatch.setattr(
        "preloop.api.endpoints.gemini_gateway.GeminiGatewayService.list_models",
        _broken,
    )
    credential = issue(db_session, test_user)
    value = f"Bearer {credential}" if header == "Authorization" else credential
    headers = {
        header: value,
        "Cookie": f"kept={credential}",
        "anthropic-version": "2023-06-01",
    }
    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())

    client = TestClient(app)
    with pytest.raises(RuntimeError, match="broken on purpose") as caught:
        client.get(path, headers=headers)
    reports.error(_as_the_server_sees_it(caught.value))

    sent = reports.text()
    # The frames of the framework and their variables are still reported.
    assert '"solved_result"' in sent and "run_endpoint_function" in sent
    assert_absent(credential, sent)


@pytest.mark.parametrize("issue", [_api_key, _flow_token])
@pytest.mark.parametrize(
    ("path", "header"),
    [(OPENAI, "Authorization"), (ANTHROPIC, "x-api-key"), (GEMINI, "x-goog-api-key")],
)
def test_a_gateway_sign_in_that_breaks_reports_nothing_of_it(
    app: fastapi.FastAPI,
    db_session: Session,
    test_user: User,
    monkeypatch: pytest.MonkeyPatch,
    issue: Callable[[Session, User], str],
    path: str,
    header: str,
) -> None:
    """The gateway forgets the token after the sign-in, so break it before."""
    credential = issue(db_session, test_user)
    monkeypatch.setattr(
        "preloop.services.model_gateway_auth._resolve_bearer_context", _broken
    )
    value = f"Bearer {credential}" if header == "Authorization" else credential
    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())
    with pytest.raises(RuntimeError, match="broken on purpose") as caught:
        TestClient(app).get(
            path, headers={header: value, "anthropic-version": "2023-06-01"}
        )
    reports.error(_as_the_server_sees_it(caught.value))
    sent = reports.text()
    assert "authenticate_bearer_token" in sent
    assert_absent(credential, sent)


def test_a_failure_inside_the_sign_in_reports_nothing_of_it(
    app: fastapi.FastAPI,
    db_session: Session,
    test_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent hook reads the header itself; its own frames hold it."""
    credential = _flow_token(db_session, test_user)
    monkeypatch.setattr(agent_permission, "_resolve_permission_identity", _broken)
    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())
    with pytest.raises(RuntimeError, match="broken on purpose") as caught:
        TestClient(app).post(
            "/api/v1/agents/permission-check",
            headers={"Authorization": f"Bearer {credential}"},
            json={"tool_name": "Bash", "tool_input": {"command": "ls"}},
        )
    reports.error(_as_the_server_sees_it(caught.value))
    sent = reports.text()
    assert "_agent_permission_check" in sent
    assert_absent(credential, sent)


def test_a_token_in_the_address_is_not_reported(db_session: Session) -> None:
    """Sockets carry the token in the query; so do links."""
    token = create_access_token({"sub": "somebody"})
    event = {
        "request": {
            "url": f"wss://preloop.example/ws?token={token}",
            "query_string": f"token={quote(token)}&view=1",
        }
    }
    sent = json.dumps(sentry_before_send(event, {}))
    assert "view=1" in sent and "preloop.example/ws" in sent
    assert_absent(token, sent)
