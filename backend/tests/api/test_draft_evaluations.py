"""Reviewed console previews never issue, dispatch, or lift a stop."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from preloop.api.endpoints.oauth_consent import OAuthConsentRequest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_account_halt,
    crud_api_key,
    crud_runtime_session,
    crud_runtime_session_activity,
    crud_approval_request,
    crud_approval_workflow,
    key_governance,
    oauth_mcp_connection,
    tool_sets,
)
from preloop.services import key_reveal

from .test_effective_access import ROOT, _counts, _refund_rule, _server
from .test_effective_access_samples import _set

CONSENT = "/api/v1/auth/oauth-consent"
STOP = "/api/v1/account/kill-switch"
REQUEST = {
    "client_id": "cli",
    "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
    "code_challenge": "a" * 43,
    "scopes": "mcp:read mcp:write",
    "state": "example",
}


@pytest.fixture
def person(test_user: models.User, db_session: Session) -> models.User:
    """Use a disposable account owner with a test browser session."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    vars(test_user)["_auth_session_digest"] = "browser"
    return test_user


def review(client: TestClient, body: dict[str, str]) -> dict[str, str]:
    """Get the session-bound review without making a decision."""
    result = client.post(CONSENT + "/review", json=body)
    assert result.status_code == 200
    return {"X-Console-Review": result.json()["handle"]}


def recovery(db: Session, user: models.User) -> dict[str, Any]:
    """Seed halted rows directly through CRUD, without activating anything."""
    crud_account_halt.set_scopes(
        db,
        account_id=user.account_id,
        scopes=["gateway", "tools", "flows"],
        active=True,
        user_id=user.id,
    )
    halted = crud_account_halt.snapshot_for_account(db, account_id=user.account_id)[
        "scopes"
    ]
    return {
        "expected_account_id": str(user.account_id),
        "expected_user_id": str(user.id),
        "expected_activation": {
            area: row["activated_at"] for area, row in halted.items()
        },
        "scopes": ["gateway"],
    }


def call(client: TestClient, server: models.MCPServer, tool: str) -> dict[str, Any]:
    """Supply the revision of the approved public argument shape."""
    tool_id = f"{server.id}/{tool}"
    schema = client.get(ROOT + "/schema", params={"tool_id": tool_id}).json()
    return {"tool_id": tool_id, "schema_revision": schema["revision"], "arguments": {}}


def test_consent_exact_draft(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """A read cannot use another app, person, browser or consumed review."""
    headers = review(client, REQUEST)
    path = CONSENT + "/preview"
    body = {"request": REQUEST}
    with patch("preloop.api.endpoints.oauth_consent._get_oauth_provider") as provider:
        for field in [*REQUEST, "resource", "redirect_uri_provided_explicitly"]:
            changed = {"request": REQUEST | {field: "changed"}}
            assert client.post(path, headers=headers, json=changed).status_code == 409
        for field in ("client_id", "subject", "tool_set_id"):
            assert (
                client.post(
                    path, headers=headers, json=body | {field: "other"}
                ).status_code
                == 422
            )
        assert client.post(path, json=body).status_code == 409
        vars(person)["_auth_session_digest"] = "other"
        assert client.post(path, headers=headers, json=body).status_code == 409
        vars(person)["_auth_session_digest"] = "browser"
        with patch("preloop.services.key_reveal.time.time", return_value=9_000_000_000):
            assert client.post(path, headers=headers, json=body).status_code == 409
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert REQUEST["code_challenge"] not in response.text
        assert headers["X-Console-Review"] not in response.text
        nonce = key_reveal.verify(
            "consent",
            person,
            "browser",
            OAuthConsentRequest(**REQUEST),
            headers["X-Console-Review"],
        )
        assert key_governance.claim_consent(db_session, user=person, nonce=nonce)
        assert client.post(path, headers=headers, json=body).status_code == 409
        provider.assert_not_called()


def test_client_and_member_intersect(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """The hypothetical sign-in preserves both ceilings and cannot revive a grant."""
    account = person.account_id
    server = _server(db_session, account)
    limited = _set(db_session, account, person.id, "Lookups", {(server.id, "lookup")})
    oauth_mcp_connection.observe(
        db_session, account_id=account, user_id=person.id, client_id="cli"
    )
    with patch.object(
        oauth_mcp_connection, "list_connections", return_value=[{"client_id": "cli"}]
    ):
        tool_sets.bind_client(db_session, account, person.id, "cli", limited.id)
    headers = review(client, REQUEST)
    path = CONSENT + "/preview"
    body: dict[str, Any] = {"request": REQUEST}
    before = _counts(db_session)
    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream:
        rows = client.post(path, headers=headers, json=body).json()["samples"]
        lookup = next(row for row in rows if row["reason"] == "read")
        assert lookup["preview"]["outcome"] == "allowed"
        assert lookup["preview"]["scope"] == "proposed"
        outside = next(row for row in rows if row["reason"] == "outside")
        assert outside["preview"]["outcome"] == "blocked"
        custom = call(client, server, "refund")
        answer = client.post(path, headers=headers, json=body | {"call": custom})
        assert (
            answer.json()["samples"][0]["preview"]["controlling"]["key"] == "tool_set"
        )
        upstream.assert_not_called()
    assert _counts(db_session) == before
    assert not oauth_mcp_connection.has_usable_grant(
        db_session, account_id=account, user_id=person.id, client_id="cli"
    )
    other = _set(db_session, account, person.id, "Refunds", {(server.id, "refund")})
    tool_sets.bind_principal(db_session, account, "users", person.id, other.id)
    result = client.post(
        path, headers=headers, json=body | {"call": call(client, server, "lookup")}
    )
    assert result.json()["samples"][0]["preview"]["outcome"] == "blocked"


def test_read_scope_and_missing_signin(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Discovery, a call beyond the request and a missing provider stay distinct."""
    server = _server(db_session, person.account_id, mode="per_member", auth="bearer")
    path = CONSENT + "/preview"
    read = REQUEST | {"scopes": "mcp:read"}
    headers = review(client, read)
    response = client.post(path, headers=headers, json={"request": read})
    samples = response.json()["samples"]
    assert samples[0]["preview"]["outcome"] == "allowed"
    custom = call(client, server, "refund")
    result = client.post(path, headers=headers, json={"request": read, "call": custom})
    assert (
        result.json()["samples"][0]["preview"]["controlling"]["key"]
        == "requested_scope"
    )
    headers = review(client, REQUEST)
    result = client.post(
        path, headers=headers, json={"request": REQUEST, "call": custom}
    )
    sample = result.json()["samples"][0]["preview"]
    assert sample["outcome"] == "indeterminate"
    assert sample["controlling"]["key"] == "credential"
    assert not sample["if_signed_in"]


def test_missing_scope_leaves_the_answer_to_the_rules(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """An app may ask for no scope. Its calls then meet the rules and nothing else."""
    server = _server(db_session, person.account_id)
    _refund_rule(db_session, person.account_id, server)
    seen = {}
    for scopes in ("", "mcp:read mcp:write"):
        draft = REQUEST | {"scopes": scopes}
        headers = review(client, draft)

        def outcomes(
            draft: dict[str, Any] = draft,
            headers: dict[str, str] = headers,
            **fields: Any,
        ) -> list[tuple[Any, ...]]:
            response = client.post(
                CONSENT + "/preview",
                headers=headers,
                json={"request": draft, **fields},
            )
            assert response.status_code == 200
            return [
                (
                    row["label"],
                    row["preview"]["outcome"],
                    row["preview"]["controlling"],
                )
                for row in response.json()["samples"]
            ]

        seen[scopes] = (
            outcomes(),
            outcomes(call=call(client, server, "lookup")),
            outcomes(call=call(client, server, "refund")),
        )
    assert seen[""] == seen["mcp:read mcp:write"]
    listed, lookup, _ = seen[""]
    assert listed[0][:2] == ("List available tools", "allowed")
    assert lookup[0][1] == "allowed"


def test_missing_scope_does_not_lift_a_refusal(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """The person's tool set and an emergency stop still refuse the calls."""
    server = _server(db_session, person.account_id)
    limited = _set(
        db_session, person.account_id, person.id, "Lookups", {(server.id, "lookup")}
    )
    tool_sets.bind_principal(
        db_session, person.account_id, "users", person.id, limited.id
    )
    draft = REQUEST | {"scopes": ""}
    headers = review(client, draft)
    refund = {"request": draft, "call": call(client, server, "refund")}
    lookup = {"request": draft, "call": call(client, server, "lookup")}

    def outcome(body: dict[str, Any]) -> str:
        response = client.post(CONSENT + "/preview", headers=headers, json=body)
        return str(response.json()["samples"][0]["preview"]["outcome"])

    assert outcome(refund) == "blocked"
    assert outcome(lookup) == "allowed"
    crud_account_halt.set_scopes(
        db_session,
        account_id=person.account_id,
        scopes=["tools"],
        active=True,
        user_id=person.id,
    )
    assert outcome(lookup) == "blocked"


def test_recovery_samples(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Compare the same new work with only the selected areas released."""
    body = recovery(db_session, person)
    server = _server(db_session, person.account_id)
    _refund_rule(db_session, person.account_id, server)
    path = STOP + "/preview"
    before = _counts(db_session)
    response = client.post(path, json=body)
    assert response.status_code == 200
    rows = response.json()["samples"]
    assert 3 <= len(rows) <= 5
    assert response.headers["cache-control"] == "no-store"
    assert all(row["before"] == "blocked" for row in rows)
    assert rows[0]["preview"]["outcome"] == "indeterminate"
    assert all(row["preview"]["outcome"] == "blocked" for row in rows[1:])
    body["scopes"] = ["tools", "flows"]
    rows = client.post(path, json=body).json()["samples"]
    assert rows[0]["preview"]["outcome"] == "blocked"
    assert any(
        r["reason"] == "read" and r["preview"]["outcome"] == "allowed" for r in rows
    )
    custom = call(client, server, "refund")
    custom["arguments"] = {"currency": "GBP", "amount_minor": 11000}
    result = client.post(path, json=body | {"call": custom})
    held = result.json()["samples"][0]
    assert held["before"] == "blocked"
    assert held["preview"]["outcome"] == "approval_required"
    assert "11000" not in result.text
    with patch("preloop.services.kill_switch.get_halt_ancestry") as ancestry:
        ancestry.return_value.extra_halted_scopes.return_value = {"tools"}
        held = client.post(path, json=body | {"call": custom}).json()["samples"][0]
        assert held["preview"]["outcome"] == "blocked"
    assert _counts(db_session) == before
    assert crud_account_halt.active_scopes(
        db_session, account_id=person.account_id
    ) == set(body["expected_activation"])


def test_wrong_or_stale_recovery(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Reject a changed actor, account, unselected stop or invalid proposal."""
    body = recovery(db_session, person)
    path = STOP + "/preview"
    for field in ["expected_account_id", "expected_user_id"]:
        assert client.post(path, json=body | {field: str(uuid4())}).status_code == 409
    active = body["expected_activation"]
    for change in ({"tools": datetime.now(UTC).isoformat()}, {"gateway": None}):
        stale = body | {"expected_activation": active | change}
        assert client.post(path, json=stale).status_code in {409, 422}
    for scopes in ([], ["tools", "tools"], ["other"]):
        assert client.post(path, json=body | {"scopes": scopes}).status_code == 422
    with patch(
        "preloop.api.endpoints.kill_switch._ensure_toggle_authorized",
        side_effect=HTTPException(403),
    ):
        assert client.post(path, json=body).status_code == 403


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("_auth_api_key", object()),
        ("_auth_cli_session", True),
        ("_auth_bound_channel_action", True),
        ("_auth_session_digest", None),
    ],
)
def test_browser_required(
    client: TestClient,
    person: models.User,
    db_session: Session,
    field: str,
    value: object,
) -> None:
    """No preview accepts a machine or an absent browser proof."""
    headers = review(client, REQUEST)
    body = recovery(db_session, person)
    vars(person)[field] = value
    assert client.post(STOP + "/preview", json=body).status_code == 403
    assert (
        client.post(
            CONSENT + "/preview", headers=headers, json={"request": REQUEST}
        ).status_code
        == 403
    )


def test_no_admin_fallback(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Review authority alone never opens tool inventory or rule reads."""
    consent = {"request": REQUEST}
    headers = review(client, REQUEST)
    draft = recovery(db_session, person)
    custom = call(client, _server(db_session, person.account_id), "lookup")
    with (
        patch.object(tool_sets, "can_manage", return_value=False),
        patch("preloop.models.crud.access_samples.inventory") as inventory,
    ):
        for path, body in ((CONSENT, consent), (STOP, draft)):
            result = client.post(path + "/preview", headers=headers, json=body)
            assert result.status_code == 200
            assert not result.json()["can_test_tools"]
            assert "Payments" not in result.text
            assert (
                client.post(
                    path + "/preview", headers=headers, json=body | {"call": custom}
                ).status_code
                == 403
            )
        inventory.assert_not_called()


def test_exact_client_history(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Only attributed calls for this member and app in the last month count."""
    _server(db_session, person.account_id)
    workflow = crud_approval_workflow.create(
        db_session,
        account_id=str(person.account_id),
        obj_in={"name": "Review", "approval_type": "standard"},
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    for client_id, member, days, name in (
        ("other", person.id, 1, "lookup"),
        ("cli", uuid4(), 1, "lookup"),
        ("cli", person.id, 31, "lookup"),
        ("cli", person.id, 29, "refund"),
    ):
        crud_approval_request.create(
            db_session,
            obj_in={
                "account_id": person.account_id,
                "approval_workflow_id": workflow.id,
                "server_name": "Payments",
                "tool_name": f"pay_{name}",
                "tool_args": {"value": "never returned"},
                "requested_at": now - timedelta(days=days),
                "rule_context": {
                    "tool_set_caller": {"client_id": client_id, "user_id": str(member)}
                },
            },
        )
    result = client.post(
        CONSENT + "/preview", headers=review(client, REQUEST), json={"request": REQUEST}
    )
    assert result.status_code == 200
    assert "never returned" not in result.text
    recent = [
        row["label"] for row in result.json()["samples"] if row["reason"] == "recent"
    ]
    assert recent == ["refund · Payments"]
    with (
        patch("preloop.api.endpoints.oauth_consent.has_permission", return_value=False),
        patch("preloop.models.crud.access_samples.recent_client_calls") as history,
    ):
        result = client.post(
            CONSENT + "/preview",
            headers=review(client, REQUEST),
            json={"request": REQUEST},
        )
        assert result.status_code == 200
        history.assert_not_called()


def test_key_without_binding_is_still_a_proposal(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Existing limits apply even with no extra caller assignment."""
    server = _server(db_session, person.account_id)
    limited = _set(
        db_session, person.account_id, person.id, "Lookups", {(server.id, "lookup")}
    )
    tool_sets.bind_principal(
        db_session, person.account_id, "users", person.id, limited.id
    )
    data = {"key_binding": True, "subject": {"kind": "member", "id": str(person.id)}}
    for path, extra in (("samples", {}), ("preview", call(client, server, "refund"))):
        path = ROOT + "/" + path
        result = client.post(path, json=data | extra)
        assert result.status_code == 200
        payload = result.json()
        rows = (
            [s["preview"] for s in payload["samples"]]
            if "samples" in payload
            else [payload]
        )
        assert all(row["scope"] == "proposed" for row in rows)
        assert rows[-1]["outcome"] == "blocked"
        assert (
            client.post(
                path,
                json=data | extra | {"subject": {"kind": "member", "id": str(uuid4())}},
            ).status_code
            == 403
        )
        assert (
            client.post(
                path,
                json=data | extra | {"subject": {"kind": "consent", "id": "other"}},
            ).status_code
            == 422
        )


def test_stale_tool_and_registration(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Require a registered destination and recheck the custom schema on submit."""
    app = models.OAuthMCPClient(
        client_id="sample", redirect_uris=["https://example.com/return"]
    )
    request = REQUEST | {"client_id": "sample", "redirect_uri": app.redirect_uris[0]}
    with patch(
        "preloop.models.crud.oauth_mcp_client.crud_oauth_mcp_client.get_by_client_id",
        return_value=app,
    ):
        headers = review(client, request)
        data = {"request": request}
        custom = call(client, _server(db_session, person.account_id), "lookup")
        path = CONSENT + "/preview"
        for change, status in (
            ({"schema_revision": "0" * 64}, 409),
            ({"subject": {}}, 422),
            ({"tool_id": f"{uuid4()}/lookup"}, 404),
            ({"arguments": {"api_key": "placeholder"}}, 422),
        ):
            response = client.post(
                path, headers=headers, json=data | {"call": custom | change}
            )
            assert response.status_code == status
            if status == 409:
                assert response.json()["detail"]["code"] == "schema_changed"
        app.redirect_uris = []
        assert client.post(path, headers=headers, json=data).status_code == 409


def test_unverified_shared_sign_in(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """An authentication type alone cannot confirm a shared credential."""
    server = _server(db_session, person.account_id, auth="bearer")
    custom = call(client, server, "lookup")
    proposed = client.post(
        ROOT + "/preview",
        json={
            "subject": {"kind": "member", "id": str(person.id)},
            "key_binding": True,
            **custom,
        },
    )
    assert proposed.json()["outcome"] == "indeterminate"
    assert proposed.json()["credential"]["preloop"] == "Proposed tool-call key"
    response = client.post(
        CONSENT + "/preview",
        headers=review(client, REQUEST),
        json={"request": REQUEST, "call": custom},
    )
    assert response.json()["samples"][0]["preview"]["outcome"] == "indeterminate"
    draft = recovery(db_session, person)
    with patch(
        "preloop.api.auth.router._resolve_user_permissions",
        return_value=["manage_kill_switch"],
    ):
        response = client.post(
            STOP + "/preview", json=draft | {"scopes": ["flows", "tools"]}
        )
        rows = response.json()["samples"]
        assert rows[-1]["preview"]["outcome"] == "blocked"
        assert rows[-1]["preview"]["controlling"]["key"] == "flows"
        assert rows[1]["preview"]["outcome"] == "indeterminate"


def test_tool_picker_does_not_read_subjects(
    client: TestClient, person: models.User
) -> None:
    """A fixed caller needs no directory of possible identities."""
    with patch.object(tool_sets, "assignment_choices") as directory:
        response = client.get(ROOT + "/choices", params={"tools_only": True})
        assert response.status_code == 200
        assert response.json()["subjects"] == []
        directory.assert_not_called()


def test_issued_key_intersection_and_history(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Only this key's history, caller, set and current rules are considered."""
    account = person.account_id
    server = _server(db_session, account)
    both = _set(
        db_session,
        account,
        person.id,
        "Both",
        {(server.id, "lookup"), (server.id, "refund")},
    )
    limited = _set(db_session, account, person.id, "Lookup", {(server.id, "lookup")})
    tool_sets.bind_principal(db_session, account, "users", person.id, limited.id)
    key = crud_api_key.create(
        db_session,
        obj_in={
            "account_id": account,
            "user_id": person.id,
            "name": "Test binding",
            "scopes": ["mcp:read", "mcp:write"],
            "tool_set_id": both.id,
            "context_data": {"interactive_member_id": str(person.id)},
        },
    )
    now = datetime.now(UTC)
    session = crud_runtime_session.create(
        db_session,
        obj_in={
            "account_id": account,
            "session_source_type": "custom",
            "session_source_id": "sample-source",
            "runtime_principal_type": "user",
            "runtime_principal_id": str(person.id),
            "started_at": now,
        },
    )
    for name, key_id in (("pay_lookup", None), ("pay_refund", key.id)):
        crud_runtime_session_activity.create(
            db_session,
            obj_in={
                "account_id": account,
                "runtime_session_id": session.id,
                "api_key_id": key_id,
                "activity_type": "tool_call",
                "server_name": "Payments",
                "tool_name": name,
                "timestamp": now,
            },
        )
    samples = ROOT + "/samples"
    body = {"subject": {"kind": "key", "id": str(key.id)}}
    response = client.post(samples, json=body)
    assert response.status_code == 200
    rows = response.json()["samples"]
    assert [(row["reason"], row["preview"]["outcome"]) for row in rows] == [
        ("recent", "blocked"),
        ("read", "allowed"),
    ]
    assert rows[0]["preview"]["scope"] == "saved"
    assert key.last_used_at is None
    vars(person)["_auth_cli_session"] = True
    assert client.post(samples, json=body).status_code == 403
    vars(person)["_auth_cli_session"] = False
    for changed in ({"account_id": uuid4()}, {"user_id": uuid4()}):
        foreign = models.ApiKey(
            id=key.id, **({"account_id": account, "user_id": person.id} | changed)
        )
        with patch.object(crud_api_key, "get_by_id_and_user", return_value=foreign):
            assert client.post(samples, json=body).status_code == 404
    assert (
        client.post(
            samples, json=body | {"assign": True, "tool_set_id": str(both.id)}
        ).status_code
        == 422
    )
    assert client.post(samples, json=body | {"key_binding": True}).status_code == 422
    lookup = body | call(client, server, "lookup")
    assert client.post(ROOT + "/preview", json=lookup).json()["outcome"] == "allowed"
    key_governance.update_limits(
        db_session,
        user=person,
        key_id=key.id,
        config={"tool_enabled_overrides": {"pay_lookup": False}},
    )
    response = client.post(ROOT + "/preview", json=lookup)
    assert response.json()["outcome"] == "blocked"
    assert str(key.id) not in response.text
    with patch(
        "preloop.models.crud.managed_agent_auth.authenticate", return_value=None
    ) as verify:
        crud_api_key.update(
            db_session,
            db_obj=key,
            obj_in={"context_data": {"managed_agent_id": str(uuid4())}},
        )
        assert client.post(samples, json=body).status_code == 403
        assert verify.call_args.kwargs["touch"] is False
    for changes in (
        {"context_data": None, "scopes": ["mcp:read"]},
        {
            "scopes": ["mcp:write"],
            "expires_at": now.replace(tzinfo=None) - timedelta(days=1),
        },
        {"expires_at": None, "is_active": False},
    ):
        crud_api_key.update(db_session, db_obj=key, obj_in=changes)
        assert client.post(samples, json=body).status_code == 403
        assert client.post(ROOT + "/preview", json=lookup).status_code == 403
    assert key.last_used_at is None
