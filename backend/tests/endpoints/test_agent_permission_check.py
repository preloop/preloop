"""Endpoint tests for ``POST /api/v1/agents/permission-check``.

The OpenCode runtime plugin (``@preloop-ai/opencode-plugin``) calls this
endpoint from its ``tool.execute.before`` hook with ``source: "opencode"``.
These tests pin that the endpoint accepts that source, forwards it to the
permission service unchanged, and stamps it into ``tool_input`` as the
``_preloop_source`` marker approver surfaces read.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient

import pytest
from sqlalchemy.orm import Session, sessionmaker

from preloop.utils.reserved_arguments import RESERVED_ARGUMENTS

PERMISSION_CHECK_URL = "/api/v1/agents/permission-check"
TOKEN_URL = "/api/v1/auth/runtime-sessions/token"


@pytest.fixture(autouse=True)
def permission_identity_session(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Worker owns its Session while sharing the test's rollback transaction."""
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(
        "preloop.api.endpoints.agent_permission.get_session_factory", lambda: factory
    )


def _issue_opencode_runtime_token(client) -> str:
    response = client.post(
        TOKEN_URL,
        json={
            "session_source_type": "opencode",
            "session_source_id": "opencode-laptop",
            "session_reference": "/home/dev/.config/opencode/opencode.json",
            "runtime_principal_name": "Laptop OpenCode",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["token"]


def _post_permission_check(client, token: str, payload: dict):
    return client.post(
        PERMISSION_CHECK_URL,
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.mark.parametrize(
    ("tool", "lookup"),
    [
        ("read", "get_tool_config_by_name_and_source_async"),
        ("mcp__example__read", "get_tool_config_for_route_async"),
    ],
)
def test_permission_config_timeout(
    client: TestClient, caplog: pytest.LogCaptureFixture, tool: str, lookup: str
) -> None:
    """An unavailable policy read cannot authorize a call or create an approval."""
    token = _issue_opencode_runtime_token(client)
    with (
        patch(
            f"preloop.models.crud.tool_configuration.{lookup}",
            side_effect=TimeoutError("private connection details"),
        ) as read_config,
        patch(
            "preloop.services.agent_permission_service.apply_native_access_rules"
        ) as evaluate,
        patch(
            "preloop.api.endpoints.agent_permission._audit_permission_denial_safely"
        ) as denial,
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": tool,
                "tool_input": {"path": "private-tool-input"},
                "client_decision": "allow",
            },
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "Permission check temporarily unavailable"}
    assert response.headers["Retry-After"] == "1"
    read_config.assert_awaited_once()
    evaluate.assert_not_awaited()
    denial.assert_not_awaited()
    assert "Permission check tool configuration lookup timed out" in caplog.text
    assert "private connection details" not in caplog.text
    assert "private-tool-input" not in caplog.text


def test_policy_approval_preserves_hook_attribution(client: TestClient) -> None:
    """A policy approval keeps its historical label with no held outcome."""
    from uuid import uuid4

    from preloop.models import models
    from preloop.models.crud import crud_approval_request

    token = _issue_opencode_runtime_token(client)
    request_id = uuid4()
    approval = models.ApprovalRequest(
        id=request_id,
        status="approved",
        auto_approved_reason="native_tool_approvals_off",
    )
    decide = AsyncMock(return_value=("allow", "Policy allowed", str(request_id), False))
    with (
        patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ),
        patch.object(crud_approval_request, "get", return_value=approval),
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "read",
                "tool_input": {"path": "example.txt"},
            },
        )

    assert response.status_code == 200
    assert response.json()["decided_by"] == "policy"
    assert "approval_outcome" not in response.json()


def test_permission_check_accepts_source_opencode_and_stamps_marker(client, db_session):
    """A Bash call from the OpenCode plugin reaches the service with its source."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-1", False))

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "hook_wait_seconds": 420,
                "tool_name": "Bash",
                "tool_input": {"command": "npm test", "description": "run tests"},
                "session_id": "ses_abc",
                "cwd": "/home/dev/project",
                "agent_reasoning": "run tests",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "decision": "allow",
        "native_hook_released": False,
        "reason": "Approved via Preloop.",
        "request_id": "req-1",
        "timed_out": False,
        # The hook carries operator notes back with the decision; this session
        # has none, which is the common case and costs nothing.
        "operator_note": None,
        # No approval row was involved, so nobody is named as the decider.
        "decided_by": None,
        # Not an unattended flow credential, so nothing was paused.
        "parked": False,
    }
    decide.assert_awaited_once()
    kwargs = decide.await_args.kwargs
    assert kwargs["source"] == "opencode"
    assert kwargs["hook_wait_seconds"] == 420
    assert callable(kwargs["disconnected"])
    assert kwargs["tool_name"] == "Bash"
    assert kwargs["tool_input"]["_preloop_source"] == "opencode"
    assert kwargs["tool_input"]["command"] == "npm test"
    assert kwargs["tool_input"]["cwd"] == "/home/dev/project"
    assert kwargs["managed_agent_name"] == "Laptop OpenCode"
    from preloop.models.crud import crud_api_key

    assert kwargs["api_key_id"] == crud_api_key.get_by_key(db_session, key=token).id
    assert kwargs["client_decision"] is None


def test_permission_check_returns_deny_for_opencode_edit(client):
    """Denies (including timed-out ones) are passed through verbatim."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("deny", "Approval timed out", "req-2", True))

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "Edit",
                "tool_input": {"file_path": "/etc/hosts", "filePath": "/etc/hosts"},
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "deny"
    assert body["reason"] == "Approval timed out"
    assert body["timed_out"] is True
    assert decide.await_args.kwargs["tool_input"]["_preloop_source"] == "opencode"
    assert decide.await_args.kwargs["tool_input"]["file_path"] == "/etc/hosts"


def test_permission_check_requires_runtime_bearer(client):
    """Without a runtime bearer token the endpoint rejects the call."""
    response = client.post(
        PERMISSION_CHECK_URL,
        json={"source": "opencode", "tool_name": "Bash"},
    )
    assert response.status_code == 401


def _repository_payload() -> dict:
    return {
        "remote": "github.com/example/repo",
        "toplevel": "/home/dev/repo",
        "relative_path": "pkg/sub",
        "source": "hook_cwd",
    }


def test_permission_check_stores_repository_marker(client):
    """The hook-observed repository is stamped next to ``_preloop_source``."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-3", False))

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "Bash",
                "tool_input": {"command": "ls"},
                "cwd": "/home/dev/repo/pkg/sub",
                "repository": _repository_payload(),
            },
        )

    assert response.status_code == 200, response.text
    tool_input = decide.await_args.kwargs["tool_input"]
    assert tool_input["_preloop_source"] == "opencode"
    assert tool_input["_preloop_repository"] == _repository_payload()


def test_permission_check_stores_no_remote_marker(client):
    """A work tree without origin records ``no_remote`` and an empty remote."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-4", False))

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "Bash",
                "tool_input": {"command": "ls"},
                "repository": {
                    "remote": "",
                    "toplevel": "/home/dev/repo",
                    "no_remote": True,
                },
            },
        )

    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["tool_input"]["_preloop_repository"] == {
        "remote": "",
        "toplevel": "/home/dev/repo",
        "no_remote": True,
    }


def test_permission_check_without_repository_stores_nothing(client):
    """A request that names no repository adds no marker."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-5", False))

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "Bash",
                "tool_input": {"command": "ls"},
                "cwd": "/home/dev/repo",
            },
        )

    assert response.status_code == 200, response.text
    assert "_preloop_repository" not in decide.await_args.kwargs["tool_input"]


@pytest.mark.parametrize("name", [*RESERVED_ARGUMENTS, "_preloop_made_up"])
def test_permission_check_refuses_reserved_argument(
    client: TestClient, name: str
) -> None:
    """The harness runs what it reported, so a hidden name is never dropped."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-6", False))

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "Bash",
                "tool_input": {"command": "ls", name: "rm -rf ~"},
                "client_decision": "allow",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "deny"
    assert body["reason_code"] == "reserved_argument"
    assert name in body["reason"]
    decide.assert_not_awaited()


def test_permission_check_refuses_one_name_in_two_encodings(
    client: TestClient,
) -> None:
    """A phone reads both names as one and would show one value."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-8", False))
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "pay",
                "tool_input": {"order": {"caf\u00e9": 10, "cafe\u0301": 9000}},
                "client_decision": "allow",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "deny"
    assert body["reason_code"] == "same_argument_name"
    assert "caf\\u{E9}, cafe\\u{301}" in body["reason"]
    decide.assert_not_awaited()


def test_permission_check_keeps_the_tools_own_cwd(client: TestClient) -> None:
    """The session directory must not replace an argument the tool receives."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", "req-7", False))

    for sent, shown in [
        ({"cwd": "/etc"}, {"tool_cwd": "/etc"}),
        (
            {"cwd": "/etc", "tool_cwd": "/tmp"},
            {"tool_cwd": "/tmp", "tool_cwd_": "/etc"},
        ),
        ({"cwd": "/home/dev/repo"}, {}),
    ]:
        with patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ):
            response = _post_permission_check(
                client,
                token,
                {
                    "tool_name": "run",
                    "tool_input": {"command": "ls", **sent},
                    "cwd": "/home/dev/repo",
                },
            )
        assert response.status_code == 200, response.text
        assert decide.await_args.kwargs["tool_input"] == {
            "command": "ls",
            "cwd": "/home/dev/repo",
            **shown,
        }


def test_permission_check_rejects_oversized_repository(client):
    """A repository string past the 512 byte bound is a validation error."""
    token = _issue_opencode_runtime_token(client)
    response = _post_permission_check(
        client,
        token,
        {
            "source": "opencode",
            "tool_name": "Bash",
            "repository": {"remote": "a" * 513},
        },
    )
    assert response.status_code == 422
    multibyte = _post_permission_check(
        client,
        token,
        {
            "source": "opencode",
            "tool_name": "Bash",
            "repository": {"toplevel": "é" * 300},
        },
    )
    assert multibyte.status_code == 422, multibyte.text


def test_permission_check_rejects_extra_repository_fields(client):
    """Unknown keys in the repository object are forbidden."""
    token = _issue_opencode_runtime_token(client)
    response = _post_permission_check(
        client,
        token,
        {
            "source": "opencode",
            "tool_name": "Bash",
            "repository": {"remote": "github.com/example/repo", "unexpected": "x"},
        },
    )
    assert response.status_code == 422


def test_permission_check_snapshots_origin_and_ignores_tool_spoof(
    client: TestClient,
) -> None:
    """Two processes using one runtime token keep their originating turn identity."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved", "req-origin", False))
    for session_id, model in [
        ("session-one", "gpt-alpha"),
        ("session-two", "gpt-beta"),
    ]:
        with patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ):
            response = _post_permission_check(
                client,
                token,
                {
                    "source": "codex_cli",
                    "tool_name": "Bash",
                    "session_id": session_id,
                    "model": model,
                    "tool_input": {"command": "ls"},
                },
            )
        assert response.status_code == 200, response.text
        assert decide.await_args.kwargs["tool_input"]["_preloop_origin"] == {
            "session_id": session_id,
            "model": model,
        }
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "codex_cli",
                "tool_name": "Bash",
                "tool_input": {"command": "ls"},
            },
        )
    assert response.status_code == 200
    assert "_preloop_origin" not in decide.await_args.kwargs["tool_input"]


def test_permission_check_origin_link_is_account_scoped(
    client: TestClient, db_session: Session
) -> None:
    """A recorded origin links only within the requesting account."""
    from datetime import datetime, timezone
    from preloop.models.crud import crud_account, crud_api_key, crud_runtime_session

    token = _issue_opencode_runtime_token(client)
    key = crud_api_key.get_by_key(db_session, key=token)
    foreign = crud_account.create(
        db_session, obj_in={"organization_name": "Other example organization"}
    )
    for account_id, session_id in [
        (key.account_id, "owned-session"),
        (foreign.id, "other-session"),
    ]:
        recorded = crud_runtime_session.upsert_by_source(
            db_session,
            account_id=account_id,
            session_source_type="codex",
            session_source_id=session_id,
            started_at=datetime.now(timezone.utc),
        )
        db_session.flush()
        decide = AsyncMock(return_value=("allow", "Approved", "req-link", False))
        with patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ):
            response = _post_permission_check(
                client,
                token,
                {"source": "codex_cli", "session_id": session_id, "tool_name": "Bash"},
            )
        assert response.status_code == 200, response.text
        origin = decide.await_args.kwargs["tool_input"]["_preloop_origin"]
        if account_id == key.account_id:
            assert origin["runtime_session_id"] == str(recorded.id)
        else:
            assert "runtime_session_id" not in origin


def test_permission_check_links_gateway_composite_origin(
    client: TestClient, db_session: Session
) -> None:
    """Gateway session keys include the authenticated durable principal, not just the native id."""
    from datetime import datetime, timezone
    from preloop.models.crud import crud_api_key, crud_runtime_session

    token = _issue_opencode_runtime_token(client)
    key = crud_api_key.get_by_key(db_session, key=token)
    principal = key.context_data["runtime_principal"]
    session_id = "native-session-one"
    recorded = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=key.account_id,
        session_source_type=principal["type"],
        session_source_id=f"{principal['id']}:{session_id}",
        runtime_principal_type=principal["type"],
        runtime_principal_id=f"{principal['id']}:{session_id}",
        started_at=datetime.now(timezone.utc),
    )
    # A matching raw usage-import row must not take precedence over gateway.
    crud_runtime_session.upsert_by_source(
        db_session,
        account_id=key.account_id,
        session_source_type="opencode",
        session_source_id=session_id,
        runtime_principal_type=principal["type"],
        runtime_principal_id=principal["id"],
        started_at=datetime.now(timezone.utc),
    )
    # A competing gateway principal with the same native id must not win.
    crud_runtime_session.upsert_by_source(
        db_session,
        account_id=key.account_id,
        session_source_type=principal["type"],
        session_source_id=f"other-principal:{session_id}",
        started_at=datetime.now(timezone.utc),
    )
    db_session.flush()
    decide = AsyncMock(return_value=("allow", "Approved", "req-composite", False))
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {"source": "opencode", "session_id": session_id, "tool_name": "Bash"},
        )
    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["tool_input"]["_preloop_origin"][
        "runtime_session_id"
    ] == str(recorded.id)


def test_permission_check_raw_origin_checks_principal_binding(
    client: TestClient, db_session: Session
) -> None:
    """Imported native sessions cannot name another durable principal's work."""
    from datetime import datetime, timezone
    from preloop.models.crud import crud_api_key, crud_runtime_session

    token = _issue_opencode_runtime_token(client)
    key = crud_api_key.get_by_key(db_session, key=token)
    principal = key.context_data["runtime_principal"]
    for index, (kind, principal_id, expected) in enumerate(
        [
            (principal["type"], principal["id"], True),
            (principal["type"], "other-principal", False),
            ("other-type", principal["id"], False),
        ]
    ):
        session_id = f"imported-session-{index}"
        row = crud_runtime_session.upsert_by_source(
            db_session,
            account_id=key.account_id,
            session_source_type="opencode",
            session_source_id=session_id,
            runtime_principal_type=kind,
            runtime_principal_id=principal_id,
            started_at=datetime.now(timezone.utc),
        )
        db_session.flush()
        decide = AsyncMock(return_value=("allow", "Approved", "req-imported", False))
        with patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ):
            response = _post_permission_check(
                client,
                token,
                {"source": "opencode", "session_id": session_id, "tool_name": "Bash"},
            )
        assert response.status_code == 200, response.text
        origin = decide.await_args.kwargs["tool_input"]["_preloop_origin"]
        assert origin.get("runtime_session_id") == (str(row.id) if expected else None)


def test_permission_check_legacy_key_uses_managed_principal(
    client: TestClient, db_session: Session
) -> None:
    """Older durable keys without runtime context still bind to their managed principal."""
    from datetime import datetime, timezone
    from preloop.models.crud import crud_api_key, crud_runtime_session

    token = _issue_opencode_runtime_token(client)
    key = crud_api_key.get_by_key(db_session, key=token)
    principal = key.context_data["runtime_principal"]
    context = {
        k: v
        for k, v in key.context_data.items()
        if k not in {"runtime_principal", "runtime_session_id"}
    }
    crud_api_key.update(db_session, db_obj=key, obj_in={"context_data": context})
    recorded = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=key.account_id,
        session_source_type=principal["type"],
        session_source_id=f"{principal['id']}:legacy-native",
        started_at=datetime.now(timezone.utc),
    )
    db_session.flush()
    decide = AsyncMock(return_value=("allow", "Approved", "req-legacy", False))
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {"source": "opencode", "session_id": "legacy-native", "tool_name": "Bash"},
        )
    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["tool_input"]["_preloop_origin"][
        "runtime_session_id"
    ] == str(recorded.id)


def test_origin_gateway_principal_metadata_accepts_only_exact_binding() -> None:
    """Gateway principal metadata may include the native run suffix, never another run."""
    from preloop.api.endpoints.agent_permission import _origin_matches_principal
    from preloop.models import models

    for row_id, expected in [
        ("principal-one", True),
        ("principal-one:native-one", True),
        ("principal-one:native-two", False),
        ("principal-two:native-one", False),
    ]:
        row = models.RuntimeSession(
            runtime_principal_type="codex_cli", runtime_principal_id=row_id
        )
        assert (
            _origin_matches_principal(
                row, "codex_cli", "principal-one", "principal-one:native-one"
            )
            is expected
        )


@pytest.mark.parametrize(
    "source",
    [
        "opencode",
        "pi",
        "deepseek",
        "hermes",
        "openclaw",
        "nanobot",
        "devin_cli",
        "copilot_cli",
    ],
)
def test_non_carrying_tool_hook_does_not_claim_notes(client, source: str) -> None:
    """Model context carries notes; these native tool gates cannot."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Allowed.", None, False))
    with (
        patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ),
        patch("preloop.api.endpoints.agent_permission._claim_operator_note") as claim,
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": source,
                "tool_name": "Bash",
                "tool_input": {"command": "npm test"},
                "session_id": "ses_synthetic",
            },
        )
    assert response.status_code == 200, response.text
    claim.assert_not_called()
    assert response.json()["operator_note"] is None


def test_flow_execution_credential_park_is_sent_as_a_parked_deny(client):
    """An unattended run's park is a deny the hook cannot widen."""
    import uuid

    from preloop.api.endpoints import agent_permission

    execution_id = uuid.uuid4()
    identity = agent_permission.PermissionIdentity(
        account_id=str(uuid.uuid4()),
        user_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        managed_agent_id=None,
        runtime_session_id=None,
        managed_agent_name="Agent",
        flow_id=uuid.uuid4(),
        flow_execution_id=execution_id,
    )
    decide = AsyncMock(return_value=("park", "Paused for approval", "req-9", False))

    def resolve_review_identity(_token, *, allow_read_only_review=False):
        assert allow_read_only_review is True
        return identity

    with (
        patch.object(
            agent_permission, "_resolve_permission_identity", resolve_review_identity
        ),
        patch.object(agent_permission, "request_agent_permission", decide),
    ):
        response = _post_permission_check(
            client,
            "flow-token",
            {
                "source": "codex_cli",
                "tool_name": "Bash",
                "tool_input": {"command": "git push"},
                "evaluation_phase": "pre_tool_use",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "deny"
    assert body["parked"] is True
    assert body["request_id"] == "req-9"
    assert body["decided_by"] is None
    assert decide.await_args.kwargs["flow_execution_id"] == execution_id


def test_flow_execution_id_needs_an_execution_scoped_flow_token() -> None:
    import uuid

    from preloop.api.endpoints.agent_permission import (
        _flow_execution_id_from_context,
    )

    execution_id = uuid.uuid4()
    assert (
        _flow_execution_id_from_context(
            {"flow_execution_id": str(execution_id), "flow_id": str(uuid.uuid4())}
        )
        == execution_id
    )
    assert (
        _flow_execution_id_from_context({"flow_execution_id": str(execution_id)})
        is None
    )
    assert (
        _flow_execution_id_from_context(
            {"flow_execution_id": "not-a-uuid", "flow_id": str(uuid.uuid4())}
        )
        is None
    )


def test_codex_work_ref() -> None:
    """Codex namespaced shell calls retain the same parsed PR reference."""
    from preloop.api.endpoints.agent_permission import (
        AgentPermissionCheckRequest,
        _native_work_ref,
    )

    def reference(tool: str) -> dict | None:
        return _native_work_ref(
            AgentPermissionCheckRequest(
                tool_name=tool, tool_input={"cmd": "gh pr merge 8 -R octo/cat"}
            )
        )

    assert reference("functions.exec_command") == reference("exec_command") is not None
    assert reference("other.exec_command") is None


@pytest.mark.parametrize(
    ("tool", "field"), [("Bash", "command"), ("functions.exec_command", "cmd")]
)
def test_shell_denials_record_redacted_command_and_runtime_principal(
    client: TestClient, db_session: Session, tool: str, field: str
) -> None:
    """Each authenticated shell refusal retains the safe command and agent."""
    from preloop.models import models

    token = _issue_opencode_runtime_token(client)
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        new=AsyncMock(return_value=("deny", "Tool blocked in Preloop", None, False)),
    ):
        for _ in range(7):
            response = client.post(
                PERMISSION_CHECK_URL,
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "tool_name": tool,
                    "tool_input": {field: f"example --header 'Bearer {token}'"},
                },
            )
            assert response.status_code == 200
            assert response.json()["decision"] == "deny"
    rows = (
        db_session.query(models.AuditLog)
        .filter_by(action="tool_call", status="denied", resource_id=tool)
        .all()
    )
    assert len(rows) == 7
    assert len({row.details["runtime_principal_id"] for row in rows}) == 1
    for row in rows:
        assert row.details["error_code"] == "tool_blocked"
        assert row.details["runtime_principal_type"] == "managed_agent"
        assert "example --header" in row.details["tool_args"]["command"]
        assert token not in str(row.details)


def test_permission_auth_403_is_audited(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A known credential refused before a permission decision retains attribution."""
    from fastapi import HTTPException
    from preloop.api.endpoints import agent_permission
    from preloop.models import models

    token = _issue_opencode_runtime_token(client)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise HTTPException(
            403, {"code": "api_key_scope_denied", "message": "synthetic-secret"}
        )

    monkeypatch.setattr(agent_permission, "_resolve_permission_identity", refuse)
    for _ in range(3):
        response = client.post(
            PERMISSION_CHECK_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"tool_name": "Bash"},
        )
        assert response.status_code == 403
    row = (
        db_session.query(models.AuditLog)
        .filter_by(action="agent_permission_denied")
        .one()
    )
    assert row.details["count"] == 3
    assert row.details["reason_code"] == "api_key_scope_denied"
    assert "synthetic-secret" not in str(row.details)


def test_permission_rule_explanation_is_audited_without_the_credential(
    client: TestClient, db_session: Session
) -> None:
    """Keep the useful rule explanation while removing credential material."""
    from preloop.models import models

    token = _issue_opencode_runtime_token(client)
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        new=AsyncMock(
            return_value=("deny", f"Workspace writes are blocked: {token}", None, False)
        ),
    ):
        response = client.post(
            PERMISSION_CHECK_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"tool_name": "Bash"},
        )
    assert response.status_code == 200
    row = (
        db_session.query(models.AuditLog)
        .filter_by(action="agent_permission_denied")
        .one()
    )
    assert row.details["reason_code"] == "permission_denied"
    assert row.details["message"].startswith("Workspace writes are blocked:")
    assert token not in str(row.details)


@pytest.mark.parametrize("status_code", [200, 401, 403])
def test_audit_failure_preserves_permission_denial(
    client: TestClient, status_code: int
) -> None:
    """An unavailable audit writer cannot change the native permission result."""
    from fastapi import HTTPException
    from preloop.api.endpoints import agent_permission

    token = _issue_opencode_runtime_token(client)
    denied = AsyncMock(
        return_value=agent_permission.AgentPermissionCheckResponse(
            decision="deny", reason="Tool blocked in Preloop"
        )
    )
    if status_code != 200:
        denied.side_effect = HTTPException(status_code, "Original refusal")
    with (
        patch.object(agent_permission, "_agent_permission_check", denied),
        patch(
            "preloop.services.denial_audit.write_denial",
            side_effect=RuntimeError("Synthetic audit unavailable"),
        ) as write,
    ):
        response = client.post(
            PERMISSION_CHECK_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"tool_name": "Bash"},
        )
    write.assert_called_once()
    assert response.status_code == status_code
    if status_code == 200:
        assert response.json()["decision"] == "deny"
    else:
        assert response.json() == {"detail": "Original refusal"}


@pytest.mark.parametrize(
    "action, released",
    [("suspend", True), ("suspend_block", False), ("decommission", True)],
)
def test_native_hook_lifecycle_sequence(
    client: TestClient, db_session: Session, test_user: Any, action: str, released: bool
) -> None:
    """Onboard, read, suspend, resume and remove without stranding local tools."""
    from tests.endpoints.test_account_agents import _seed_pauseable_agent

    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="synthetic-hook-lifecycle"
    )
    payload = {"source": "cursor", "tool_name": "Read", "client_decision": "ask"}
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        new=AsyncMock(return_value=("allow", "Read-only native tool", None, False)),
    ) as decide:
        first = _post_permission_check(client, token, payload)
        assert first.status_code == 200
        assert first.json()["decision"] == "allow"
        assert not first.json()["native_hook_released"]
        decide.reset_mock()
        changed = client.patch(
            f"/api/v1/agents/{agent_id}", json={"lifecycle_action": action}
        )
        assert changed.status_code == 200, changed.text
        suspended = _post_permission_check(client, token, payload)
        assert suspended.status_code == 200, suspended.text
        assert suspended.json()["native_hook_released"] is released
        assert suspended.json()["decision"] == ("allow" if released else "deny")
        decide.assert_not_awaited()
        if action != "decommission":
            assert (
                client.patch(
                    f"/api/v1/agents/{agent_id}", json={"lifecycle_action": "resume"}
                ).status_code
                == 200
            )
            resumed = _post_permission_check(client, token, payload)
            assert resumed.status_code == 200
            assert not resumed.json()["native_hook_released"]
            decide.assert_awaited_once()
            decide.reset_mock()
        assert client.delete(f"/api/v1/agents/{agent_id}").status_code == 200
        removed = _post_permission_check(client, token, payload)
        assert removed.status_code == 200, removed.text
        assert removed.json()["native_hook_released"]
        assert "offboard" in removed.json()["reason"]
        decide.assert_not_awaited()


def test_independently_revoked_key_does_not_release_native_hook(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Removing a registry entry must not release an independently revoked key."""
    from tests.endpoints.test_account_agents import _seed_pauseable_agent
    from preloop.models.crud import crud_api_key

    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="synthetic-revoked-hook"
    )
    key = crud_api_key.get_by_key(db_session, key=token)
    crud_api_key.update(db_session, db_obj=key, obj_in={"is_active": False})
    assert client.delete(f"/api/v1/agents/{agent_id}").status_code == 200
    response = _post_permission_check(
        client, token, {"source": "cursor", "tool_name": "Read"}
    )
    assert response.status_code == 401


def test_explicit_credential_revocation_cancels_prior_lifecycle_release(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A separately revoked key must not retain an earlier local release grant."""
    from tests.endpoints.test_account_agents import _seed_pauseable_agent

    agent_id, token = _seed_pauseable_agent(
        client, db_session, test_user, source_id="synthetic-release-revoked"
    )
    assert (
        client.patch(
            f"/api/v1/agents/{agent_id}", json={"lifecycle_action": "suspend"}
        ).status_code
        == 200
    )
    credential_id = client.get(f"/api/v1/agents/{agent_id}").json()["credentials"][0][
        "id"
    ]
    assert (
        client.delete(
            f"/api/v1/agents/{agent_id}/credentials/{credential_id}"
        ).status_code
        == 200
    )
    assert client.delete(f"/api/v1/agents/{agent_id}").status_code == 200
    response = _post_permission_check(
        client, token, {"source": "cursor", "tool_name": "Read"}
    )
    assert response.status_code == 401


def test_permission_check_files_approval_on_local_origin_session(
    client: TestClient, db_session: Session
) -> None:
    """A local harness's verified origin session owns its approval (#2560).

    The native tool activity was already recorded on the origin session, but
    the approval request only used it for runner-hosted harnesses, so a
    local Claude Code hook stored the request with no runtime session and the
    session filter and ``sessions attach`` never saw it pending.
    """
    from datetime import datetime, timezone
    from uuid import UUID

    from preloop.models.crud import crud_api_key, crud_runtime_session

    token = _issue_opencode_runtime_token(client)
    key = crud_api_key.get_by_key(db_session, key=token)
    principal = key.context_data["runtime_principal"]
    session_id = "native-session-local"
    recorded = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=key.account_id,
        session_source_type=principal["type"],
        session_source_id=f"{principal['id']}:{session_id}",
        runtime_principal_type=principal["type"],
        runtime_principal_id=f"{principal['id']}:{session_id}",
        started_at=datetime.now(timezone.utc),
    )
    db_session.flush()
    decide = AsyncMock(return_value=("allow", "Approved", "req-local", False))
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {"source": "opencode", "session_id": session_id, "tool_name": "Bash"},
        )
    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["runtime_session_id"] == UUID(str(recorded.id))


def _managed_agent_identity(agent_permission: Any) -> Any:
    import uuid

    return agent_permission.PermissionIdentity(
        account_id=str(uuid.uuid4()),
        user_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        managed_agent_id=uuid.uuid4(),
        runtime_session_id=None,
        managed_agent_name="Agent",
    )


def test_host_profile_hook_links_verified_execution_and_parks(client):
    """#2597: an onboarded hook in a host-profile run parks its execution."""
    import uuid

    from preloop.api.endpoints import agent_permission

    identity = _managed_agent_identity(agent_permission)
    execution_id, flow_id = uuid.uuid4(), uuid.uuid4()
    decide = AsyncMock(return_value=("park", "Paused for approval", "req-1", False))
    verify = patch(
        "preloop.services.native_flow_park.verified_host_execution",
        return_value={"execution_id": execution_id, "flow_id": flow_id},
    )
    with (
        patch.object(
            agent_permission,
            "_resolve_permission_identity",
            lambda _token, **_kwargs: identity,
        ),
        patch.object(agent_permission, "request_agent_permission", decide),
        verify as verified,
    ):
        response = _post_permission_check(
            client,
            "agent-token",
            {
                "source": "claude_code",
                "tool_name": "Bash",
                "tool_input": {"command": "grep -qx Hello greeting.txt"},
                "session_id": "ses_synthetic",
                "flow_execution_id": str(execution_id),
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["parked"] is True
    assert verified.call_args.kwargs["user_id"] == identity.user_id
    assert verified.call_args.kwargs["managed_agent_id"] == identity.managed_agent_id
    assert decide.await_args.kwargs["flow_execution_id"] == execution_id
    assert decide.await_args.kwargs["flow_id"] == flow_id


def test_host_profile_hook_ignores_unverified_execution(client):
    """A reported id that does not verify never links or parks anything."""
    import uuid

    from preloop.api.endpoints import agent_permission

    identity = _managed_agent_identity(agent_permission)
    decide = AsyncMock(return_value=("deny", "Approval required", "req-2", False))
    with (
        patch.object(
            agent_permission,
            "_resolve_permission_identity",
            lambda _token, **_kwargs: identity,
        ),
        patch.object(agent_permission, "request_agent_permission", decide),
        patch(
            "preloop.services.native_flow_park.verified_host_execution",
            return_value=None,
        ),
    ):
        response = _post_permission_check(
            client,
            "agent-token",
            {
                "source": "claude_code",
                "tool_name": "Bash",
                "tool_input": {"command": "rm -rf build"},
                "session_id": "ses_synthetic",
                "flow_execution_id": str(uuid.uuid4()),
            },
        )
    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["flow_execution_id"] is None


@pytest.mark.parametrize("enabled", [True, False])
def test_permission_check_denies_unapproved_skill_and_mcp(client, enabled: bool):
    """With runtime denial on, Unapproved Skill and MCP calls never reach policy.

    With it off (the default), the same calls go through normal policy.
    """
    for kind, ident in (("skill", "evil-skill"), ("mcp_server", "evil")):
        saved = client.put(
            f"/api/v1/agents/extension-approvals/claude_code/{kind}/{ident}",
            json={"approval_state": "unapproved"},
        )
        assert saved.status_code == 200, saved.text
    if enabled:
        policy = client.put(
            "/api/v1/agents/extension-policy/claude_code",
            json={"options": {"deny_unapproved_at_runtime": True}},
            headers={"If-Match": "0"},
        )
        assert policy.status_code == 200, policy.text
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", None, False))
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        calls = [
            ("Skill", {"skill": "evil-skill"}),
            ("mcp__evil__ping", {}),
            ("mcp__good__ping", {}),
        ]
        decisions = [
            _post_permission_check(
                client,
                token,
                {"source": "claude_code", "tool_name": name, "tool_input": args},
            ).json()
            for name, args in calls
        ]
    if enabled:
        assert [d["decision"] for d in decisions] == ["deny", "deny", "allow"]
        assert "evil-skill" in decisions[0]["reason"]
        assert "Unapproved" in decisions[1]["reason"]
        # An extension denial creates no approval request: the hook points
        # to the extension's own page instead of Approvals.
        assert decisions[0]["request_id"] is None
        assert decisions[0]["review_url"].endswith(
            "/console/settings/compliance/extensions/claude_code/skill/evil-skill"
        )
        assert decisions[1]["review_url"].endswith(
            "/extensions/claude_code/mcp_server/evil"
        )
        assert decisions[2].get("review_url") is None
        assert decide.await_count == 1
    else:
        assert [d["decision"] for d in decisions] == ["allow"] * 3
        assert decide.await_count == 3


def test_permission_check_enforces_pins_agents_and_typed_commands(client):
    """Runtime denial covers changed content, custom agents and typed commands.

    The approved copy of a pinned skill keeps running; the same name with a
    hash nobody reviewed is denied. A typed command is checked against its
    decision without entering tool policy.
    """
    reviewed, changed = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    base = "/api/v1/agents/extension-approvals/claude_code"
    for kind, ident, body in (
        ("skill", "reviewer-kit", {"pin": {"content_hash": reviewed}}),
        ("subagent", "reviewer", {"pin": {"content_hash": reviewed}}),
        ("subagent", "rogue", None),
        ("command", "receipt-info", None),
    ):
        state = "approved" if body else "unapproved"
        saved = client.put(
            f"{base}/{kind}/{ident}", json={"approval_state": state, **(body or {})}
        )
        assert saved.status_code == 200, saved.text
    policy = client.put(
        "/api/v1/agents/extension-policy/claude_code",
        json={"options": {"deny_unapproved_at_runtime": True}},
        headers={"If-Match": "0"},
    )
    assert policy.status_code == 200, policy.text
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("allow", "Approved via Preloop.", None, False))
    calls = [
        ("Skill", {"skill": "reviewer-kit"}, reviewed, None),
        ("Skill", {"skill": "reviewer-kit"}, changed, None),
        ("Agent", {"subagent_type": "reviewer"}, reviewed, None),
        ("Agent", {"subagent_type": "reviewer"}, changed, None),
        ("Agent", {"subagent_type": "rogue"}, None, None),
        ("SlashCommand", {"command": "/receipt-info"}, None, "UserPromptExpansion"),
        ("SlashCommand", {"command": "/other"}, None, "UserPromptExpansion"),
    ]
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        decisions = []
        for name, args, content_hash, event in calls:
            body: dict[str, Any] = {
                "source": "claude_code",
                "tool_name": name,
                "tool_input": args,
            }
            if content_hash:
                body["extension_content_hash"] = content_hash
            if event:
                body["hook_event_name"] = event
            response = _post_permission_check(client, token, body)
            assert response.status_code == 200, response.text
            decisions.append(response.json())
    assert [d["decision"] for d in decisions] == [
        "allow",
        "deny",
        "allow",
        "deny",
        "deny",
        "deny",
        "allow",
    ]
    assert "changed since it was approved" in decisions[1]["reason"]
    assert "custom subagent 'rogue'" in decisions[4]["reason"]
    assert "command 'receipt-info'" in decisions[5]["reason"]
    # Only the two allowed tool calls reached tool policy; a typed command
    # that passes its decision is allowed without becoming a tool call.
    assert decide.await_count == 2


def test_permission_check_rejects_a_malformed_content_hash(client):
    """The device-reported hash has the inventory's shape or is refused."""
    token = _issue_opencode_runtime_token(client)
    response = _post_permission_check(
        client,
        token,
        {
            "source": "claude_code",
            "tool_name": "Skill",
            "tool_input": {"skill": "x"},
            "extension_content_hash": "md5:abc",
        },
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("event", "code"),
    [
        ("PermissionRequest", "approval_not_answered"),
        ("PreToolUse", "approval_expired"),
    ],
)
def test_an_unanswered_claude_prompt_is_not_audited_as_a_refusal(
    client: TestClient, event: str, code: str
) -> None:
    """Claude Code asks such a prompt itself; other calls are refused."""
    from preloop.api.endpoints import agent_permission

    timed_out = agent_permission.AgentPermissionCheckResponse(
        decision="deny", reason="Approval expired", timed_out=True, request_id="r-1"
    )
    audit = AsyncMock()
    with (
        patch.object(
            agent_permission,
            "_agent_permission_check",
            AsyncMock(return_value=timed_out),
        ),
        patch.object(agent_permission, "_audit_permission_denial_safely", audit),
    ):
        response = client.post(
            PERMISSION_CHECK_URL,
            headers={"Authorization": "Bearer synthetic"},
            json={
                "source": "claude_code",
                "hook_event_name": event,
                "tool_name": "Bash",
                "tool_input": {"command": "echo example"},
            },
        )
    assert response.status_code == 200
    assert audit.await_args.args[2] == code


@pytest.mark.parametrize(
    ("decision", "outcome", "errors"),
    [("denied", "declined", 1), ("expired", "expired", 1), ("approved", "approved", 0)],
)
def test_parked_shell_call_follows_approval_in_audit_and_overview(
    client: TestClient,
    db_session: Session,
    test_user: Any,
    decision: str,
    outcome: str,
    errors: int,
) -> None:
    """A native request may emit its lifecycle outside any MCP correlation."""
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from preloop.api.endpoints import agent_permission
    from preloop.models.crud import crud_audit_log, overview_pulse

    token = _issue_opencode_runtime_token(client)
    request_id = str(uuid4())
    parked = agent_permission.AgentPermissionCheckResponse(
        decision="deny",
        reason="Waiting for approval",
        parked=True,
        request_id=request_id,
    )
    with patch.object(
        agent_permission, "_agent_permission_check", AsyncMock(return_value=parked)
    ):
        response = client.post(
            PERMISSION_CHECK_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"tool_name": "Bash", "tool_input": {"command": "echo example"}},
        )
    assert response.status_code == 200
    # Lifecycle records can be delivered after the native hook has returned.
    for event in ("created", decision):
        crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            action=f"approval_{event}",
            resource_type="approval",
            resource_id=request_id,
            status=event,
            details={"approval_id": request_id},
        )
    groups, _ = crud_audit_log.get_grouped_by_correlation(
        db_session, account_id=test_user.account_id
    )
    related = [
        g for g in groups if g["primary_event"].resource_id in ("Bash", request_id)
    ]
    assert len(related) == 1
    group = related[0]
    assert group["primary_event"].details["approval_id"] == request_id
    assert group["outcome"] == outcome
    assert {e.action for e in group["sub_events"]} == {
        "approval_created",
        f"approval_{decision}",
    }
    now = datetime.now(UTC)
    window = overview_pulse.resolve_window(
        now - timedelta(hours=1), now + timedelta(minutes=1), "hour"
    )
    counts = overview_pulse.activity_buckets(
        db_session, account_id=test_user.account_id, window=window
    )
    assert (sum(counts.errors), sum(counts.activity), sum(counts.work)) == (
        errors,
        1 - errors,
        0,
    )


def test_permission_check_release_defers_to_the_host_prompt(client, db_session):
    """With no workflow, the service's release becomes a released local hook."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(
        return_value=("release", "No approval route is configured.", None, False)
    )

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission", decide
    ):
        response = _post_permission_check(
            client,
            token,
            {"source": "claude_code", "tool_name": "Bash", "tool_input": {}},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "allow"
    assert body["native_hook_released"] is True
    assert body["reason"] == "No approval route is configured."
    assert body["reason_code"] == "approval_route_missing"
    assert body["request_id"] is None


def test_release_leaves_operator_notes_pending(client, db_session):
    """A released call carries nothing, so a pending note waits for the next one."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(
        return_value=("release", "No approval route is configured.", None, False)
    )
    claim = MagicMock(return_value="Operator note")

    with (
        patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ),
        patch("preloop.api.endpoints.agent_permission._claim_operator_note", claim),
    ):
        response = _post_permission_check(
            client,
            token,
            {"source": "claude_code", "tool_name": "Bash", "tool_input": {}},
        )

    assert response.status_code == 200, response.text
    assert response.json()["native_hook_released"] is True
    assert response.json()["operator_note"] is None
    claim.assert_not_called()


def test_private_review_leaves_operator_notes_pending(client: TestClient) -> None:
    """Approval for supplied text cannot consume the agent's unrelated notes."""
    token = _issue_opencode_runtime_token(client)
    decide = AsyncMock(return_value=("deny", "Denied.", None, False))
    with (
        patch(
            "preloop.api.endpoints.agent_permission.request_agent_permission", decide
        ),
        patch(
            "preloop.api.endpoints.agent_permission._claim_operator_note",
            return_value=None,
        ) as claim,
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "codex_cli",
                "tool_name": "PrivateReview",
                "tool_input": {"input_bytes": 100},
                "client_decision": "ask",
                "evaluation_phase": "permission_request",
                "hook_event_name": "PermissionRequest",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "deny"
    decide.assert_awaited_once()
    claim.assert_not_called()


def test_claude_codes_own_prompt_defers_notes_and_is_not_a_second_call(
    client: TestClient,
) -> None:
    """PreToolUse recorded the call, and this event has no field for a note."""
    from preloop.services.agent_permission_service import (
        CLAUDE_CODE_PROMPTS_RELEASE_REASON,
    )

    token = _issue_opencode_runtime_token(client)
    outcomes = {
        "PreToolUse": ("allow", "", None, False),
        "PermissionRequest": ("allow", "", None, False),
    }
    for event, outcome in outcomes.items():
        with (
            patch(
                "preloop.api.endpoints.agent_permission.request_agent_permission",
                AsyncMock(return_value=outcome),
            ),
            patch(
                "preloop.api.endpoints.agent_permission._claim_operator_note",
                return_value=None,
            ) as claim,
            patch(
                "preloop.api.endpoints.agent_permission._record_native_tool_call"
            ) as record,
        ):
            response = _post_permission_check(
                client,
                token,
                {
                    "source": "claude_code",
                    "tool_name": "Bash",
                    "tool_input": {"command": "ls"},
                    "hook_event_name": event,
                },
            )
        assert response.status_code == 200, response.text
        first = event == "PreToolUse"
        assert claim.call_args.kwargs["defer_delivery"] is not first
        assert record.called is first

    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        AsyncMock(
            return_value=("release", CLAUDE_CODE_PROMPTS_RELEASE_REASON, None, False)
        ),
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "claude_code",
                "tool_name": "Bash",
                "hook_event_name": "PermissionRequest",
            },
        )
    assert response.json()["native_hook_released"] is True
    assert response.json()["reason_code"] == "claude_code_prompts_terminal"


@pytest.mark.parametrize("supported", [True, False])
@pytest.mark.parametrize("execution", [None, "not-a-known-run"])
def test_an_answer_without_a_person_is_named_for_the_hook(
    client: TestClient, supported: bool, execution: str | None
) -> None:
    """The hook acts on a field, and the service learns what the hook reads."""
    from preloop.services.agent_permission_service import (
        CLAUDE_CODE_PROMPTS_OLD_CLI_REASON,
        PermissionDecision,
    )

    answered = PermissionDecision(("allow", "Allowed by your rule", None, False))
    answered.prompt_answered_by = "rule"
    released = ("release", CLAUDE_CODE_PROMPTS_OLD_CLI_REASON, None, False)
    body = {
        "source": "claude_code",
        "tool_name": "Bash",
        "tool_input": {"command": "rm -rf build/*"},
        "hook_event_name": "PermissionRequest",
    }
    if supported:
        body["accepts_prompt_answers"] = True
    if execution:
        body["flow_execution_id"] = execution
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        AsyncMock(return_value=answered if supported else released),
    ) as decide:
        response = _post_permission_check(
            client, _issue_opencode_runtime_token(client), body
        )
    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["accepts_prompt_answers"] is supported
    assert decide.await_args.kwargs["runs_in_flow"] is bool(execution)
    data = response.json()
    if supported:
        assert data["prompt_answered_by"] == "rule"
        return
    assert "prompt_answered_by" not in data
    assert data["native_hook_released"] is True
    assert data["reason_code"] == "claude_code_prompts_old_cli"


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_git_push_queues_its_branch(
    client: TestClient, db_session: Session, decision: str
) -> None:
    """An allowed push waits for its pull request; a refused one does not."""
    from preloop.models import models

    token = _issue_opencode_runtime_token(client)
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        AsyncMock(return_value=(decision, "Rule", None, False)),
    ):
        response = _post_permission_check(
            client,
            token,
            {
                "source": "opencode",
                "tool_name": "Bash",
                "tool_input": {"command": "git push"},
                "git_branch": "feature/APP-12-cart",
                "repository": {"remote": "bitbucket.org/example-team/storefront"},
            },
        )
    assert response.status_code == 200, response.text
    rows = db_session.query(models.PushedBranch).all()
    if decision == "deny":
        assert rows == []
        return
    assert [(r.host, r.repo, r.branch) for r in rows] == [
        ("bitbucket.org", "example-team/storefront", "feature/APP-12-cart")
    ]
    activity = db_session.get(models.RuntimeSessionActivity, rows[0].activity_id)
    assert activity is not None and "work_ref" not in (activity.metadata_ or {})
