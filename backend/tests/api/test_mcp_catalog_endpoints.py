"""One-click catalog servers and their starter rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.policy_evaluator import evaluate_policy

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "stripe_mcp_tools.json"
STRIPE_TOOLS: List[Dict[str, Any]] = json.loads(FIXTURE.read_text())["tools"]


def _stripe_server(db: Session, user: Any, prefix: str | None = None) -> Any:
    """The Stripe MCP server as an account sees it after a scan."""
    server = models.MCPServer(
        name="stripe",
        url="https://mcp.stripe.com",
        transport="http-streaming",
        auth_type="oauth",
        account_id=user.account_id,
        status="active",
        tool_prefix=prefix,
    )
    db.add(server)
    db.flush()
    for tool in STRIPE_TOOLS:
        db.add(
            models.MCPTool(
                mcp_server_id=server.id,
                name=tool["name"],
                description=tool["description"],
                input_schema=tool["input_schema"],
                discovered_at="2026-11-30T00:00:00Z",
            )
        )
    workflow = models.ApprovalWorkflow(
        account_id=user.account_id,
        name="Default Approval Workflow",
        is_default=True,
    )
    db.add(workflow)
    db.commit()
    db.refresh(server)
    return server


def _decide(
    db: Session, user: Any, server: Any, tool: str, args: Dict[str, Any]
) -> str:
    decision = evaluate_policy(
        db,
        tool_name=tool,
        tool_args=args,
        account_id=user.account_id,
        mcp_server_id=server.id,
        tool_source="mcp",
        server_name=server.name,
        record=False,
    )
    return decision.action


def _write(operation: str, livemode: bool = False) -> Dict[str, Any]:
    return {
        "stripe_api_operation_id": operation,
        "stripe_context": "acct_example",
        "livemode": livemode,
        "parameters": {},
    }


def test_catalog_lists_stripe_with_starter_rules(client: TestClient) -> None:
    response = client.get("/api/v1/mcp-servers/catalog")
    assert response.status_code == 200, response.text
    stripe = next(e for e in response.json() if e["id"] == "stripe")
    assert stripe["url"] == "https://mcp.stripe.com"
    assert stripe["auth_type"] == "oauth"
    assert stripe["docs_url"] == "https://docs.stripe.com/mcp"
    assert [r["id"] for r in stripe["starter_rules"]] == [
        "refunds-need-approval",
        "live-writes-need-approval",
        "reads-allowed",
    ]
    # Hints are server-side data for the rule author, not API surface.
    assert "hints" not in stripe


def test_catalog_entry_for_an_account_server(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _stripe_server(db_session, test_user)
    response = client.get(f"/api/v1/mcp-servers/{server.id}/catalog-entry")
    assert response.status_code == 200, response.text
    assert response.json()["id"] == "stripe"


def test_starter_rules_gate_refunds_and_live_writes_only(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _stripe_server(db_session, test_user)
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/starter-rules",
        json={
            "rule_ids": [
                "refunds-need-approval",
                "live-writes-need-approval",
                "reads-allowed",
            ]
        },
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert [r["status"] for r in results] == ["created", "created", "created"]
    assert results[0]["summary"] == (
        "When any agent calls Stripe stripe_api_write for a refund: ask for "
        "approval using Default Approval Workflow."
    )

    assert (
        _decide(
            db_session, test_user, server, "stripe_api_write", _write("PostRefunds")
        )
        == "require_approval"
    )
    assert (
        _decide(
            db_session,
            test_user,
            server,
            "stripe_api_write",
            _write("PostChargesChargeRefunds"),
        )
        == "require_approval"
    )
    assert (
        _decide(
            db_session, test_user, server, "stripe_api_write", _write("PostCustomers")
        )
        == "allow"
    )
    assert (
        _decide(
            db_session,
            test_user,
            server,
            "stripe_api_write",
            _write("PostCustomers", livemode=True),
        )
        == "require_approval"
    )
    assert (
        _decide(
            db_session, test_user, server, "stripe_api_read", _write("GetCustomers")
        )
        == "allow"
    )

    # Ticking the same boxes again does not stack duplicate rules.
    again = client.post(
        f"/api/v1/mcp-servers/{server.id}/starter-rules",
        json={"rule_ids": ["refunds-need-approval"]},
    )
    assert [r["status"] for r in again.json()["results"]] == ["exists"]


def test_starter_rules_use_the_prefixed_tool_name(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _stripe_server(db_session, test_user, prefix="pay")
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/starter-rules",
        json={"rule_ids": ["refunds-need-approval"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["tool"] == "pay_stripe_api_write"
    assert (
        _decide(
            db_session, test_user, server, "pay_stripe_api_write", _write("PostRefunds")
        )
        == "require_approval"
    )


def test_server_outside_the_catalog_has_no_starter_rules(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = models.MCPServer(
        name="internal",
        url="https://tools.example.com/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    assert client.get(f"/api/v1/mcp-servers/{server.id}/catalog-entry").json() is None
    response = client.post(
        f"/api/v1/mcp-servers/{server.id}/starter-rules",
        json={"rule_ids": ["refunds-need-approval"]},
    )
    assert response.status_code == 400
