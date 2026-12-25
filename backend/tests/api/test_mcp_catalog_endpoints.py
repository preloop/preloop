"""One-click catalog servers and their starter rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_audit_log
from preloop.services.mcp_catalog import CatalogServer, load_catalog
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
    assert "January 11, 2027" in stripe["bearer_auth_note"]
    assert "Stripe agent API key" in stripe["bearer_auth_note"]
    assert stripe["docs_url"] == "https://docs.stripe.com/mcp"
    assert [r["id"] for r in stripe["starter_rules"]] == [
        "refunds-need-approval",
        "live-writes-need-approval",
        "reads-allowed",
    ]
    # Hints are listed per account server (with its prefix), not here.
    assert stripe["hints"] is None


def test_catalog_offers_split_endpoint(client: TestClient) -> None:
    """The catalog publishes the documented read/write variant."""
    response = client.get("/api/v1/mcp-servers/catalog")
    assert response.status_code == 200
    entry = next(item for item in response.json() if item["id"] == "posthog")
    assert entry["endpoint_options"] == {
        "Separate read and write tools": entry["url"] + "?split_writes=true"
    }


def test_cloudflare_catalog_sign_in_and_code_mode(client: TestClient) -> None:
    """The catalog entry selects sign-in and offers the inspection presets."""
    entries = client.get("/api/v1/mcp-servers/catalog").json()
    cloudflare = next(entry for entry in entries if entry["id"] == "cloudflare")
    assert cloudflare["url"] == "https://mcp.cloudflare.com/mcp"
    assert cloudflare["auth_type"] == "oauth" and cloudflare["code_mode"]
    assert not next(entry for entry in entries if entry["id"] == "stripe")["code_mode"]


def test_catalog_entry_for_an_account_server(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    server = _stripe_server(db_session, test_user)
    response = client.get(f"/api/v1/mcp-servers/{server.id}/catalog-entry")
    assert response.status_code == 200, response.text
    entry = response.json()
    assert entry["id"] == "stripe"
    refunds = next(h for h in entry["hints"] if h["intent"] == "refunds")
    assert refunds["tool"] == "stripe_api_write"
    assert refunds["argument"] == "stripe_api_operation_id"
    assert "PostRefunds" in refunds["values"]
    assert refunds["condition"].startswith("args.stripe_api_operation_id in [")
    assert entry["amounts"] == [
        {
            "tool": "stripe_api_write",
            "argument": "parameters.amount",
            "minor_units": 100,
            "units_label": "cents",
        }
    ]


def test_recent_calls_offer_distinct_real_arguments(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    for operation in ["PostRefunds", "PostCustomers", "PostRefunds"]:
        db_session.add(
            models.AuditLog(
                account_id=test_user.account_id,
                user_id=test_user.id,
                action="tool_call",
                resource_type="tool",
                resource_id="stripe_api_write",
                status="success",
                details={
                    "tool_name": "stripe_api_write",
                    "tool_args": _write(operation),
                },
            )
        )
    db_session.commit()
    response = client.get(
        "/api/v1/tools/recent-calls", params={"tool_name": "stripe_api_write"}
    )
    assert response.status_code == 200, response.text
    operations = [c["arguments"]["stripe_api_operation_id"] for c in response.json()]
    assert sorted(operations) == ["PostCustomers", "PostRefunds"]


def test_recorded_calls_keep_repeated_inputs_and_standalone_denials(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Replay includes each real call that retained usable tool arguments."""
    expected = []
    for action, args in (
        ("tool_call", {"amount": 10}),
        ("tool_call", {"amount": 10}),
        ("policy_deny", {"amount": 100}),
        ("tool_call", {"memo": "[REDACTED:email]"}),
        ("tool_call", {"_preloop_reference": True}),
    ):
        event = crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            action=action,
            resource_type="tool",
            resource_id="issue_refund",
            status="denied" if action == "policy_deny" else "success",
            details={"tool_name": "issue_refund", "tool_args": args},
        )
        if "amount" in args:
            expected.append(str(event.id))
    response = client.get(
        "/api/v1/tools/recent-calls",
        params={"tool_name": "issue_refund", "distinct": "false"},
    )
    assert response.status_code == 200
    assert [call["event_id"] for call in response.json()] == expected[::-1]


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


def test_generated_rule_without_source_is_applied_to_the_mcp_tool(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A proposal that left out ``source`` is saved on the MCP server."""
    from preloop.services.policy_references import (
        build_tool_inventory,
        fill_missing_sources,
    )

    server = _stripe_server(db_session, test_user)
    proposal = (
        'version: "1.0"\n'
        "metadata:\n  name: proposal\n"
        "tools:\n"
        "  - name: stripe_api_write\n"
        "    approval_workflow: Default Approval Workflow\n"
        "    conditions:\n"
        "      - expression: 'args.stripe_api_operation_id in [\"PostRefunds\"]'\n"
        "        action: require_approval\n"
    )
    filled = fill_missing_sources(
        proposal, build_tool_inventory(db_session, str(test_user.account_id))
    )
    response = client.post(
        "/api/v1/policies/upload",
        files={"file": ("p.yaml", filled.encode(), "application/x-yaml")},
    )
    assert response.status_code == 200, response.text
    configs = [
        c
        for c in db_session.query(models.ToolConfiguration)
        .filter_by(account_id=test_user.account_id, tool_name="stripe_api_write")
        .all()
    ]
    assert [(c.tool_source, c.mcp_server_id) for c in configs] == [("mcp", server.id)]
    assert (
        _decide(
            db_session, test_user, server, "stripe_api_write", _write("PostRefunds")
        )
        == "require_approval"
    )


def test_every_entry_says_who_runs_it_and_dates_its_tools(client: TestClient) -> None:
    """A card can be judged before anyone connects."""
    entries = client.get("/api/v1/mcp-servers/catalog").json()
    assert len(entries) >= 15
    assert len({e["id"] for e in entries}) == len(entries)
    for entry in entries:
        assert entry["publisher"] and entry["category"], entry["id"]
        assert entry["docs_url"].startswith("https://"), entry["id"]
        assert bool(entry["tools"]) == bool(entry["tools_as_of"]), entry["id"]


def test_one_sample_server_needs_no_sign_in(client: TestClient) -> None:
    """Someone without other accounts can still reach a first call."""
    entries = client.get("/api/v1/mcp-servers/catalog").json()
    [sample] = [e for e in entries if e["sample"]]
    assert sample["auth_type"] == "none"
    assert sample["publisher"] != "Preloop"
    assert {tool["access"] for tool in sample["tools"]} == {"read"}


def test_starter_rules_name_documented_or_listed_tools() -> None:
    """Servers that change code or customer data start with approval rules."""
    entries = {e.id: e for e in load_catalog().servers}
    for name in ("github", "supabase", "neon", "intercom", "stripe"):
        rules = entries[name].starter_rules
        assert any(r.action == "require_approval" and r.default for r in rules), name
    # A query tool that can also write is never marked as reading.
    marks = {t.name: t.access for t in entries["neon"].tools}
    assert marks["run_sql"] == "change"


def test_tools_without_a_date_are_refused() -> None:
    with pytest.raises(ValidationError, match="tools_as_of"):
        CatalogServer(
            id="x",
            name="X",
            description="",
            url="https://example.com/mcp",
            docs_url="https://example.com",
            tools=[{"name": "read", "access": "read"}],
        )


@pytest.mark.parametrize(
    ("url", "status", "asked"),
    [
        ("https://mcp.deepwiki.com/mcp", 405, False),
        # A listed server that starts to want a sign-in is asked how.
        ("https://mcp.deepwiki.com/mcp", 401, True),
        ("https://mcp.unlisted.example/mcp", 405, True),
    ],
)
def test_check_skips_discovery_only_for_a_listed_open_server(
    monkeypatch: pytest.MonkeyPatch, url: str, status: int, asked: bool
) -> None:
    """The sample server must not cost seven requests for an absent sign-in."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from preloop.api.endpoints import mcp_servers
    from preloop.services.upstream_mcp_oauth import OAuthError

    http = MagicMock(get=AsyncMock(return_value=MagicMock(status_code=status)))
    discover = AsyncMock(side_effect=OAuthError("none"))
    monkeypatch.setattr(mcp_servers, "OAuthHTTP", lambda: http)
    monkeypatch.setattr(mcp_servers, "discover", discover)

    result = asyncio.run(mcp_servers._check_sign_in(url, {"sets": []}))

    assert discover.called is asked
    assert result == {"sets": [], "oauth": False, "required": status == 401}
