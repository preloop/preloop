"""Saved executor policy previews through the effective-access REST boundary."""

from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_access_rule,
    crud_tool_configuration,
)
from preloop.services.code_call_inspection import MAX_SOURCE

from .test_effective_access import (
    ROOT,
    _agent,
    _counts,
    _sensitive,
)

INSPECT = f"{ROOT}/inspect"
GET = 'cloudflare.request({method:"GET",path:"/zones?hidden=sample"})'
PUT = 'cloudflare.request({method:"PUT",path:"/zones/example"})'
SECRET = "demo-source-must-not-be-returned"


@pytest.fixture(name="admin_client")
def _admin_client(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """Give the test membership explicit account ownership."""
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return client


def _executor(
    db: Session,
    account_id: UUID,
    *,
    hostname: str = "mcp.cloudflare.com",
    personal: bool = False,
    setting: str | None = None,
) -> str:
    server = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": account_id,
            "name": "Example API",
            "url": f"https://{hostname}/mcp",
            "tool_prefix": "example",
            "connection_mode": "per_member" if personal else "shared",
            "auth_type": "bearer" if personal else "none",
        },
    )
    crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            {
                "name": "execute",
                "description": "Run a script",
                "input_schema": {
                    "type": "object",
                    "properties": {"script": {"type": "string"}},
                    "required": ["script"],
                },
                "discovered_at": "2026-12-10",
            }
        ],
    )
    config = crud_tool_configuration.create(
        db,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(account_id),
            tool_name="example_execute",
            tool_source="mcp",
            mcp_server_id=str(server.id),
            upstream_name="execute",
            http_endpoint_id=None,
            is_enabled=True,
            approval_workflow_id=None,
            tool_description=None,
            tool_schema=None,
            justification_mode=None,
            managed_agent_id=None,
            custom_config={"code_inspection": setting} if setting else None,
        ),
    )
    for priority, (action, expr) in enumerate(
        [
            ("deny", 'code.requests.exists(r, r.method == "DELETE")'),
            ("require_approval", "code.writes"),
            ("allow", "code.read_only"),
        ],
        1,
    ):
        crud_tool_access_rule.create(
            db,
            obj_in={
                "account_id": account_id,
                "tool_configuration_id": config.id,
                "action": action,
                "condition_type": "cel",
                "condition_expression": expr,
                "priority": priority,
                "description": f"Example {priority}",
            },
        )
    db.commit()
    return f"{server.id}/execute"


def _payload(tool_id: str, user: models.User, script: str = GET) -> dict[str, Any]:
    return {
        "tool_id": tool_id,
        "subject": {"kind": "member", "id": str(user.id)},
        "source": f"async () => {{ /* {SECRET} */ return {script} }}",
    }


@pytest.mark.parametrize(
    ("script", "outcome", "methods", "complete", "rule"),
    [
        (GET, "allowed", ["GET"], True, 3),
        (f"{GET};\nbox[action]()", "approval_required", ["GET"], False, 2),
        (
            f"await {GET}.then(r=>r.map(row=>Boolean(row.id)))",
            "approval_required",
            ["GET"],
            False,
            2,
        ),
        (f"(await {GET}, await {PUT})", "approval_required", ["GET", "PUT"], True, 2),
        (PUT.replace("PUT", "DELETE"), "blocked", ["DELETE"], True, 1),
        (PUT.replace('"PUT"', "method"), "approval_required", ["?"], False, 2),
    ],
)
def test_inspect_saved_rules(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    script: str,
    outcome: str,
    methods: list[str],
    complete: bool,
    rule: int,
) -> None:
    tool_id = _executor(db_session, test_user.account_id)
    before = _counts(db_session)
    with (
        patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream,
        patch("socket.socket.connect", side_effect=AssertionError) as connect,
    ):
        response = admin_client.post(INSPECT, json=_payload(tool_id, test_user, script))
        upstream.assert_not_called()
        connect.assert_not_called()
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert _counts(db_session) == before
    assert SECRET not in response.text and "hidden=sample" not in response.text
    result = response.json()
    assert result["profile"] == "cloudflare"
    assert not result["redacted"]
    assert result["complete"] is complete
    if "box[action]" in script:
        assert result["reason"] == "computed call on line 2"
    assert [r["method"] for r in result["requests"]] == methods
    assert result["preview"]["outcome"] == outcome
    assert result["preview"]["rule"]["priority"] == rule


def test_profile_uses_operator_setting(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    tool_id = _executor(
        db_session, test_user.account_id, hostname="example.com", setting="fetch"
    )
    agent = _agent(db_session, test_user.account_id, test_user.id)
    data = _payload(tool_id, test_user, 'fetch("/accounts")')
    data["subject"] = {"kind": "agent", "id": str(agent.id)}
    response = admin_client.post(INSPECT, json=data)
    assert response.status_code == 200, response.text
    assert response.json()["profile"] == "fetch"
    assert response.json()["requests"] == [
        {"method": "GET", "path": "/accounts", "resolved": True}
    ]
    assert response.json()["preview"]["outcome"] == "allowed"
    for path in ("tools", "tools/summary", "tools/rules"):
        catalogue = admin_client.get("/api/v1/" + path).json()
        assert (
            next(row for row in catalogue if row["name"] == "example_execute")[
                "inspection_profile"
            ]
            == "fetch"
        )


def test_whole_script_only(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    tool_id = _executor(db_session, test_user.account_id, hostname="example.com")
    response = admin_client.post(INSPECT, json=_payload(tool_id, test_user))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["profile"] == "unsupported"
    assert not result["complete"] and result["requests"] == []
    assert result["preview"]["outcome"] == "blocked"


def test_reference_only_hides_derived_paths(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    tool_id = _executor(db_session, test_user.account_id)
    _sensitive(
        db_session,
        test_user.account_id,
        {
            "reference_only": [
                {
                    "id": "hold-code",
                    "scope": {"tools": ["example_execute"]},
                    "approver_view": "redacted",
                }
            ]
        },
    )
    with patch(
        "preloop.services.sensitive_data.reference.build_reference_record"
    ) as record:
        response = admin_client.post(INSPECT, json=_payload(tool_id, test_user, PUT))
        record.assert_not_called()
    assert response.status_code == 200, response.text
    assert response.json()["redacted"] and response.json()["requests"] == []
    assert "/zones" not in response.text and SECRET not in response.text
    assert response.json()["preview"]["outcome"] == "approval_required"


def test_scope_and_script_limits(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool_id = _executor(db_session, test_user.account_id, personal=True)
    foreign = _executor(db_session, test_viewer_user.account_id)
    data = _payload(tool_id, test_user)
    result = admin_client.post(INSPECT, json=data).json()["preview"]
    assert result["outcome"] == "blocked"
    assert result["credential"]["upstream"]["missing"] == "own_sign_in"
    for body, status in [
        (_payload(foreign, test_user), 404),
        (_payload(tool_id, test_viewer_user), 404),
        (_payload("builtin/execute", test_user), 404),
        ({**data, "source": SECRET + "x" * MAX_SOURCE}, 422),
        ({**data, "profile": "cloudflare"}, 422),
        ({**data, SECRET: "unknown field"}, 422),
        ({**data, "source": "  "}, 422),
    ]:
        response = admin_client.post(INSPECT, json=body)
        assert response.status_code == status and SECRET not in response.text
        assert SECRET not in caplog.text
    with patch("preloop.models.crud.tool_sets.can_manage", return_value=False):
        assert admin_client.post(INSPECT, json=data).status_code == 403


def test_preview_keys_are_own_active_and_public_only(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    tool_id = _executor(db_session, test_user.account_id)

    def issue(user: models.User, name: str, scope: str) -> tuple[models.ApiKey, str]:
        return crud_api_key.issue(
            db_session,
            obj_in={
                "name": name,
                "user_id": user.id,
                "account_id": user.account_id,
                "scopes": [scope],
            },
        )

    key, token = issue(test_user, "Dev key", "mcp:write")
    foreign, _ = issue(test_viewer_user, "Other key", "mcp:write")
    issue(test_user, "No tool calls", "mcp:read")
    url = f"{ROOT}/choices?subjects_only=true&include_keys=true"
    with patch("preloop.api.endpoints.effective_access.require_person") as person:
        response = admin_client.get(url)
        person.assert_called_once()
        assert response.status_code == 200, response.text
        result = response.json()
        assert (
            result["tools"] == []
            and token not in response.text
            and key.key_prefix is not None
            and key.key_prefix not in response.text
        )
        assert [x["id"] for x in result["subjects"] if x["kind"] == "key"] == [
            str(key.id)
        ]
        for row, expected in [(key, 200), (foreign, 404)]:
            data = _payload(tool_id, test_user)
            data["subject"] = {"kind": "key", "id": str(row.id)}
            assert admin_client.post(INSPECT, json=data).status_code == expected


def test_presentation_change_keeps_rule_and_caller_override(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The original tool name binds the rule even when the exposed prefix changes."""
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import set_subject_governance

    tool_id = _executor(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    server = crud_mcp_server.get(
        db_session, id=UUID(tool_id.split("/")[0]), account_id=str(test_user.account_id)
    )
    assert server is not None
    crud_mcp_server.update(db_session, db_obj=server, obj_in={"tool_prefix": "second"})
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session,
        db_obj=account,
        obj_in={
            "meta_data": set_subject_governance(
                account.meta_data,
                subject_type="managed_agents",
                subject_id=str(agent.id),
                config={
                    "tool_rules": {
                        "second_execute": [
                            {"action": "deny", "description": "No script access"}
                        ]
                    }
                },
            )
        },
    )
    data = _payload(
        tool_id, test_user, f"(await {GET}).result.map(row=>Boolean(row.id))"
    )
    read = admin_client.post(INSPECT, json=data).json()
    assert read["complete"] and read["preview"]["outcome"] == "allowed"
    write = admin_client.post(INSPECT, json=_payload(tool_id, test_user, PUT)).json()
    assert write["preview"]["outcome"] == "approval_required"
    data["subject"] = {"kind": "agent", "id": str(agent.id)}
    denied = admin_client.post(INSPECT, json=data).json()
    assert denied["preview"]["outcome"] == "blocked"
    assert denied["preview"]["controlling"]["detail"] == "No script access"


def test_assembled_path_redacted(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A detector may match concatenated path data but no source literals."""
    tool_id = _executor(db_session, test_user.account_id)
    _sensitive(
        db_session,
        test_user.account_id,
        {
            "rules": [
                {
                    "id": "hide-email",
                    "on": ["tool.args"],
                    "types": ["email"],
                    "action": "redact",
                }
            ]
        },
    )
    data = _payload(
        tool_id,
        test_user,
        'cloudflare.request({path:"/users/"+"alice"+"@example.com"})',
    )
    response = admin_client.post(INSPECT, json=data)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["redacted"] and not result["requests"]
    assert "alice" not in response.text
