"""Only authorized, reviewed reads enter the account's Code Mode catalog."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from tests.permission_helpers import grant_permission

from preloop.api.auth.jwt import create_access_token
from preloop.models import crud, models
from preloop.services import mcp_code_gateway as gateway

PATH = "/api/v1/mcp/code-reads"


def test_read_settings(
    db_session: Session,
    test_user: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify opt-in, eligibility, scope, revision, audit and operator precedence."""
    for key in ("READS", "WRITES", "RUNTIME"):
        monkeypatch.delenv(f"PRELOOP_CODE_{key}", raising=False)
    grant_permission(db_session, test_user, "manage_tools")
    client.headers["Authorization"] = "Bearer " + create_access_token(
        {"sub": str(test_user.id)}
    )
    account = str(test_user.account_id)
    server = crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": account,
            "name": "Archive",
            "url": "https://example.com/mcp",
        },
    )
    tools = [
        {
            "name": name,
            "annotations": hints,
            "input_schema": {},
            "discovered_at": "2026-01-01",
        }
        for name, hints in (
            ("list_notes", {"readOnlyHint": True}),
            ("send_notes", {"readOnlyHint": True}),
            ("get_secret", {}),
            ("get_items", {"readOnlyHint": False}),
            ("get_files", {"readOnlyHint": True, "destructiveHint": True}),
            ("execute", {"readOnlyHint": True}),
        )
    ]
    crud.crud_mcp_tool.replace_inventory(db_session, server_id=server.id, tools=tools)
    db_session.commit()
    assert not gateway.routes(account, db_session)
    page = client.get(PATH)
    assert page.status_code == 200
    data = page.json()
    assert data["selected"] == [] and not data["locked"]
    choices = {t["name"]: t["id"] for t in data["tools"]}
    assert set(choices) == {"list_notes", "get_issue", "get_pull_request"}
    body = {"revision": data["revision"], "selected": [choices["list_notes"]]}
    assert (
        client.put(PATH, json={**body, "selected": [uuid4().hex * 2]}).status_code
        == 422
    )
    log = Mock(wraps=crud.crud_audit_log.log_action)
    monkeypatch.setattr(crud.crud_audit_log, "log_action", log)
    saved = client.put(PATH, json=body)
    assert saved.status_code == 200 and saved.json()["selected"] == body["selected"]
    assert log.call_args.kwargs["action"] == "mcp_code_reads_updated"
    assert log.call_args.kwargs["user_id"] == test_user.id
    assert client.put(PATH, json={**body, "selected": []}).status_code == 409
    assert (str(server.id), "list_notes") in gateway.routes(account, db_session)
    assert not gateway.routes(str(uuid4()), db_session)
    monkeypatch.setenv("PRELOOP_CODE_READS", "{}")
    assert not gateway.routes(account, db_session)
    assert client.get(PATH).json()["locked"]
    assert client.put(PATH, json=body).status_code == 409
    monkeypatch.delenv("PRELOOP_CODE_READS")
    monkeypatch.setenv("PRELOOP_CODE_RUNTIME", "off")
    assert not gateway.routes(account, db_session)
    monkeypatch.delenv("PRELOOP_CODE_RUNTIME")
    tools[0]["input_schema"] = {"type": "object"}
    crud.crud_mcp_tool.replace_inventory(db_session, server_id=server.id, tools=tools)
    db_session.commit()
    assert not gateway.routes(account, db_session)
    stale = client.get(PATH).json()
    assert stale["selected"] == [] and stale["unavailable"] == 1
    cleared = client.put(PATH, json={"revision": stale["revision"], "selected": []})
    assert cleared.status_code == 200 and cleared.json()["unavailable"] == 0
    tools[0]["input_schema"] = {}
    crud.crud_mcp_tool.replace_inventory(db_session, server_id=server.id, tools=tools)
    db_session.commit()
    assert not gateway.routes(account, db_session)


def test_settings_deny_non_manager(
    test_user: models.User,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check role enforcement even with the enterprise decorator disabled."""
    from preloop.utils import permissions

    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    monkeypatch.setattr(permissions, "user_holds_permission", lambda *args: False)
    monkeypatch.setattr(permissions, "_rbac_checks_enabled", lambda: False)
    client.headers["Authorization"] = "Bearer " + create_access_token(
        {"sub": str(test_user.id)}
    )
    assert client.get(PATH).status_code == 403
    assert client.put(PATH, json={"revision": "", "selected": []}).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["name", "schema", "hints"])
async def test_live_definition_changed(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the actual session's read declaration just before dispatch."""
    from unittest.mock import AsyncMock

    from preloop.services.mcp_catalogue import schema_fingerprint
    from preloop.services.mcp_client_pool import MCPClient, MCPConnectionChangedError
    from preloop.services.mcp_code_reads import live_read

    client = MCPClient("https://example.com/mcp")
    client._connected = True
    session = AsyncMock()
    context = Mock()
    context.return_value.__aenter__ = AsyncMock(return_value=(session, None))
    context.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(client, "_session_context", context)
    tool = Mock(input_schema={"type": "object"} if change == "schema" else {})
    tool.annotations.model_dump.return_value = {"readOnlyHint": change != "hints"}
    monkeypatch.setattr(client, "_advertised_tool", AsyncMock(return_value=tool))
    token = live_read.set(("get_item", schema_fingerprint({})))
    try:
        with pytest.raises(MCPConnectionChangedError):
            await client.call_tool("get_other" if change == "name" else "get_item", {})
        session.call_tool.assert_not_awaited()
    finally:
        live_read.reset(token)
