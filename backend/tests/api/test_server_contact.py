"""A server that does not answer says so until it answers again."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_setup, crud_mcp_server
from preloop.models.crud.mcp_server import is_call_error, unreachable_since
from preloop.services import mcp_tool_discovery
from tests.api.test_briefing_traffic import ROOT
from tests.api.test_console_preferences import _save
from tests.api.test_console_setup import everything, server
from tests.models.crud.test_overview_pulse import _audit

INVENTORY = "/api/v1/mcp-servers/inventory"


def _row(client: TestClient, target: models.MCPServer) -> dict:
    items = client.get(INVENTORY).json()["items"]
    return next(item for item in items if item["id"] == str(target.id))


def test_failures_keep_the_first_time_and_an_answer_clears_them(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    target = server(db_session, test_user, scanned=True)
    db_session.commit()
    reviewed = target.updated_at
    assert _row(client, target)["unreachable"] is False

    crud_mcp_server.record_unreachable(
        db_session, server_id=target.id, reason="refused at http://10.0.0.7"
    )
    db_session.refresh(target)
    first = target.last_error
    crud_mcp_server.record_unreachable(
        db_session, server_id=target.id, reason="timed out"
    )
    db_session.refresh(target)
    assert target.last_error == first
    row = _row(client, target)
    assert row["unreachable"] is True
    assert datetime.fromisoformat(row["unreachable_since"]) > datetime.now(
        UTC
    ) - timedelta(minutes=1)
    # The recorded reason can name an address inside the network.
    assert "10.0.0.7" not in str(row)

    crud_mcp_server.record_answer(db_session, server_id=target.id)
    db_session.refresh(target)
    assert target.last_error is None
    assert target.updated_at == reviewed
    assert _row(client, target)["unreachable"] is False


def test_an_answer_leaves_a_failed_scan_alone(
    db_session: Session, test_user: models.User
) -> None:
    target = server(db_session, test_user, scanned=True)
    target.last_error = "MCP server rejected the request."
    db_session.commit()
    crud_mcp_server.record_answer(db_session, server_id=target.id)
    db_session.refresh(target)
    assert target.last_error == "MCP server rejected the request."


@pytest.mark.parametrize(
    ("stored", "away", "since", "call"),
    [
        (None, False, None, False),
        ("unavailable: refused", True, None, True),
        ("unavailable since 2026-01-01T00:00:00Z: x", True, "2026-01-01T00:00:00Z", 1),
        ("http_401: no", False, None, True),
        ("Sign-in not completed.", False, None, False),
    ],
)
def test_reads_stored_failures(stored, away, since, call) -> None:
    assert unreachable_since(stored) == (away, since)
    assert is_call_error(stored) == bool(call)


def test_the_plan_step_stays_done_while_a_server_is_away(
    db_session: Session, test_user: models.User
) -> None:
    target = server(db_session, test_user, scanned=True)
    crud_mcp_server.record_unreachable(db_session, server_id=target.id, reason="gone")
    step = console_setup.rail(db_session, test_user.account_id, "approve", everything)[
        0
    ]
    assert (step.key, step.state) == ("server", console_setup.DONE)


@pytest.mark.asyncio
async def test_check_again_keeps_the_tools_of_a_server_that_is_still_away(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = server(db_session, test_user, scanned=True)
    db_session.commit()
    pool = MagicMock(get_client=AsyncMock(side_effect=ConnectionError("refused")))
    monkeypatch.setattr(mcp_tool_discovery, "get_mcp_client_pool", lambda: pool)
    tools = await mcp_tool_discovery.scan_mcp_server_tools(target.id, db_session)
    db_session.refresh(target)
    assert [tool.name for tool in tools] == ["search_docs"]
    # An active server keeps serving its tools once it is back.
    assert target.status == "active"
    assert unreachable_since(target.last_error)[0]


def test_a_call_to_a_silent_server_names_it(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    _save(client, new_console=True)
    target = server(db_session, test_user, scanned=True)
    now = datetime.now(UTC)
    details = {
        "error_code": "unavailable",
        "error_reason": "refused at http://10.0.0.7",
        "upstream_identity": {"owner_kind": "server", "owner_id": str(target.id)},
    }
    for tool, data in (
        ("read_docs", details),
        ("read_other", {**details, "error_code": "ValueError"}),
    ):
        _audit(db_session, test_user.account_id, "tool_call", "failed", now, data, tool)
    db_session.flush()
    items = client.get(ROOT + "activity?kind=tool").json()["items"]
    named = {item["subject"]: item.get("unreachable") for item in items}
    assert named == {"read_docs": target.name, "read_other": None}
    assert "10.0.0.7" not in str(items)
