"""REST API services over the API: preview, publish, refresh, edit and policy."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_audit_log,
    crud_mcp_server,
    crud_mcp_tool,
    crud_rest_api,
)
from preloop.models.crud.mcp_server import MCPServerAuthConfigError
from preloop.services.policy.loader import (
    PolicyApplier,
    export_current_policy,
    export_policy_to_yaml,
    load_policy_from_string,
)
from preloop.utils.redaction import REDACTED_STRING
from tests.rest_api_upstream import SECRET, SPEC, Upstream, running_upstream

ROOT = "/api/v1/mcp-servers"
READS = ["GET /v1/profiles", "GET /v1/profiles/{id}"]


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Iterator[Upstream]:
    """The example API, with its loopback address opened by the operator."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    with running_upstream() as running:
        yield running


@pytest.fixture
def admin(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """A signed-in account owner."""
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return client


def create(admin: TestClient, upstream: Upstream, **values: Any) -> dict[str, Any]:
    """Preview the document and publish the reads."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    shown = admin.post(f"{ROOT}/rest-api/preview", json=source)
    assert shown.status_code == 200, shown.text
    created = admin.post(
        f"{ROOT}/rest-api",
        json={
            "name": "Example CRM",
            "base_url": upstream.url,
            "auth_type": "bearer",
            "auth_config": {"token": SECRET},
            "operations": READS,
            "spec_digest": shown.json()["digest"],
            **source,
            **values,
        },
    )
    assert created.status_code == 201, created.text
    body: dict[str, Any] = created.json()
    return body


def states(rest_api: dict[str, Any]) -> dict[str, tuple[str, bool]]:
    """Review state and selection by operation."""
    return {o["key"]: (o["state"], o["selected"]) for o in rest_api["operations"]}


def test_preview_shows_operations_and_sends_no_credential(
    admin: TestClient, upstream: Upstream
) -> None:
    """The document is read anonymously and nothing is stored."""
    shown = admin.post(
        f"{ROOT}/rest-api/preview", json={"spec_url": f"{upstream.url}/openapi.json"}
    ).json()

    assert shown["base_urls"] == [upstream.url]
    assert shown["auth"]["auth_type"] == "bearer"
    assert {o["key"]: o["read_only"] for o in shown["operations"]} == {
        "GET /v1/profiles": True,
        "POST /v1/profiles": False,
        "GET /v1/profiles/{id}": True,
        "DELETE /v1/profiles/{id}": False,
    }
    (request,) = upstream.requests
    assert "authorization" not in request["headers"]
    assert admin.get(ROOT).json() == []


def test_publishes_only_the_selected_operations(
    admin: TestClient, upstream: Upstream, db_session: Session, test_user: models.User
) -> None:
    """The rest is known to administrators and invisible to agents."""
    created = create(admin, upstream)

    server = created["server"]
    assert server["transport"] == "rest-api"
    assert server["rest_api"] == {"read_only": True, "pending_review": 0}
    assert states(created["rest_api"]) == {
        "GET /v1/profiles": ("current", True),
        "POST /v1/profiles": ("current", False),
        "GET /v1/profiles/{id}": ("current", True),
        "DELETE /v1/profiles/{id}": ("current", False),
    }
    tools = admin.get(f"{ROOT}/{server['id']}/tools").json()
    assert {t["name"] for t in tools} == {"list_profiles", "get_profile"}
    stored = crud_mcp_tool.get_by_server(db_session, server_id=UUID(server["id"]))
    assert all(t.annotations["readOnlyHint"] is True for t in stored)
    assert "GET /v1/profiles/{id}" in next(
        t.description for t in stored if t.name == "get_profile"
    )
    # The credential is encrypted at rest and masked in every answer.
    assert SECRET not in json.dumps(created)
    raw = db_session.execute(
        text("SELECT auth_config::text FROM mcp_server WHERE id = :id"),
        {"id": server["id"]},
    ).scalar_one()
    assert SECRET not in raw
    events = crud_audit_log.get_multi(db_session)
    assert any(
        (e.details or {}).get("new_value", {}).get("operations") == READS
        for e in events
        if e.account_id == test_user.account_id
    )


def test_a_changed_document_must_be_reviewed_again(
    admin: TestClient, upstream: Upstream
) -> None:
    """The document cannot change between the preview and the save."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    shown = admin.post(f"{ROOT}/rest-api/preview", json=source).json()
    upstream.spec["paths"]["/v1/profiles"]["get"]["summary"] = "Different"
    for digest in (shown["digest"], None):
        answer = admin.post(
            f"{ROOT}/rest-api",
            json={
                "name": "CRM",
                "base_url": upstream.url,
                "operations": READS,
                "spec_digest": digest,
                **source,
            },
        )
        assert answer.status_code == 409
    assert admin.get(ROOT).json() == []


def test_uploads_and_manual_operations(admin: TestClient, upstream: Upstream) -> None:
    """A file and hand-written definitions work without an address."""
    content = json.dumps(SPEC)
    digest = admin.post(f"{ROOT}/rest-api/preview", json={"content": content}).json()[
        "digest"
    ]
    uploaded = create(
        admin,
        upstream,
        spec_url=None,
        content=content,
        spec_digest=digest,
        name="Uploaded",
    )
    assert uploaded["rest_api"]["spec_source"] == "upload"
    refreshed = admin.post(
        f"{ROOT}/{uploaded['server']['id']}/rest-api/refresh", json={}
    )
    assert refreshed.status_code == 422
    assert "Upload a newer document" in refreshed.json()["detail"]

    manual = admin.post(
        f"{ROOT}/rest-api",
        json={
            "name": "Manual",
            "tool_prefix": "manual",
            "base_url": upstream.url,
            "operations": ["GET /v1/items/{id}"],
            "manual_operations": [
                {
                    "method": "get",
                    "path": "/v1/items/{id}",
                    "name": "get_item",
                    "parameters": [{"name": "fields", "in": "query"}],
                }
            ],
        },
    )
    assert manual.status_code == 201, manual.text
    inventory = admin.get(ROOT + "/inventory").json()["items"]
    assert {row["rest_source"] for row in inventory} == {"manual", "upload"}
    (row,) = manual.json()["rest_api"]["operations"]
    assert (row["origin"], row["selected"]) == ("manual", True)
    assert row["arguments"] == ["id", "fields"]


UNUSABLE: list[tuple[dict[str, Any], str]] = [
    ({"operations": ["GET /nope"]}, "Unknown operation"),
    ({"base_url": "https://10.0.0.1"}, "private network"),
    ({"base_url": "http://169.254.169.254"}, "not allowed"),
    (
        {
            "auth_type": "api_key",
            "auth_config": {"api_key": "x", "key_name": "Host"},
        },
        "dedicated",
    ),
    (
        {"auth_type": "api_key", "auth_config": {"api_key": "x", "key_in": "body"}},
        "key_in",
    ),
    ({"connection_mode": "per_member", "auth_type": "none"}, "member sign-in"),
]


def test_refuses_unusable_settings(admin: TestClient, upstream: Upstream) -> None:
    """Nothing is saved when one setting is refused."""
    source = {"spec_url": f"{upstream.url}/openapi.json"}
    digest = admin.post(f"{ROOT}/rest-api/preview", json=source).json()["digest"]
    for values, message in UNUSABLE:
        answer = admin.post(
            f"{ROOT}/rest-api",
            json={
                "name": "CRM",
                "base_url": upstream.url,
                "operations": READS,
                "spec_digest": digest,
                **source,
                **values,
            },
        )
        assert answer.status_code == 422, message
        assert message in answer.json()["detail"]
        assert admin.get(ROOT).json() == [], message


def test_refresh_marks_changes_and_publishes_nothing(
    admin: TestClient, upstream: Upstream, db_session: Session
) -> None:
    """Agents keep the reviewed operations until someone reviews the changes."""
    created = create(admin, upstream, tool_prefix="crm")
    server_id = created["server"]["id"]
    before = admin.get(f"{ROOT}/{server_id}/tools").json()
    revision = crud_mcp_server.get(db_session, id=UUID(server_id)).grant_revision

    paths = upstream.spec["paths"]
    paths["/v1/teams"] = {"get": {"operationId": "listTeams"}}
    paths["/v1/profiles"]["get"]["parameters"].append(
        {"name": "team", "in": "query", "required": True}
    )
    del paths["/v1/profiles/{id}"]
    scanned = admin.post(f"{ROOT}/{server_id}/scan")

    assert scanned.status_code == 200, scanned.text
    assert "3 new, changed or removed" in scanned.json()["message"]
    assert admin.get(f"{ROOT}/{server_id}/tools").json() == before
    assert admin.get(ROOT).json()[0]["rest_api"]["pending_review"] == 3
    rest = admin.get(f"{ROOT}/{server_id}/rest-api").json()
    assert states(rest) == {
        "GET /v1/profiles": ("changed", True),
        "POST /v1/profiles": ("current", False),
        "GET /v1/profiles/{id}": ("removed", True),
        "GET /v1/teams": ("new", False),
    }
    changed = next(o for o in rest["operations"] if o["state"] == "changed")
    assert changed["changes"] == ["New required query parameter team"]

    stale = admin.put(
        f"{ROOT}/{server_id}/rest-api",
        json={"revision": created["rest_api"]["revision"], "operations": []},
    )
    assert stale.status_code == 409
    saved = admin.put(
        f"{ROOT}/{server_id}/rest-api",
        json={
            "revision": rest["revision"],
            "operations": ["GET /v1/profiles", "GET /v1/teams"],
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["pending_review"] == 0
    assert states(saved.json()) == {
        "GET /v1/profiles": ("current", True),
        "POST /v1/profiles": ("current", False),
        "GET /v1/teams": ("current", True),
    }
    tools = {
        t["exposed_name"]: t for t in admin.get(f"{ROOT}/{server_id}/tools").json()
    }
    assert set(tools) == {"crm_list_profiles", "crm_list_teams"}
    assert tools["crm_list_profiles"]["input_schema"]["required"] == ["team"]
    db_session.expire_all()
    # A call prepared before the review is refused when it is sent.
    assert (
        crud_mcp_server.get(db_session, id=UUID(server_id)).grant_revision != revision
    )


def test_an_unreadable_document_keeps_the_service_working(
    admin: TestClient, upstream: Upstream
) -> None:
    """The document host being away says nothing about the API."""
    server_id = create(admin, upstream)["server"]["id"]
    upstream.spec = {"openapi": "2.0"}
    answer = admin.post(f"{ROOT}/{server_id}/scan")
    assert answer.status_code == 502
    assert "stay as they are" in answer.json()["detail"]
    server = admin.get(f"{ROOT}/{server_id}").json()
    assert (server["status"], server["last_error"]) == ("active", None)
    assert len(admin.get(f"{ROOT}/{server_id}/tools").json()) == 2


def test_moving_to_another_host_needs_the_credential_again(
    admin: TestClient, upstream: Upstream
) -> None:
    """An editor cannot send a stored secret to an address of their choice."""
    server = create(admin, upstream)["server"]
    path = f"{ROOT}/{server['id']}"
    elsewhere = "https://api.example.org"
    for config in (
        {},
        {"auth_config": server["auth_config"]},
        {"auth_config": {"redacted": True}},
    ):
        moved = admin.put(path, json={"url": elsewhere, **config})
        assert moved.status_code == 422, moved.text
        assert "credential again" in moved.json()["detail"]
    # Another path on the same host keeps it, and so does a rename.
    same = admin.put(path, json={"url": f"{upstream.url}/v2/", "name": "Renamed"})
    assert same.status_code == 200, same.text
    assert same.json()["url"] == f"{upstream.url}/v2"
    fresh = admin.put(
        path, json={"url": elsewhere, "auth_config": {"token": "another-token"}}
    )
    assert fresh.status_code == 200, fresh.text


def test_another_authentication_type_forgets_the_credential(
    admin: TestClient, upstream: Upstream, db_session: Session
) -> None:
    """Switching the type, moving and switching back cannot carry it along."""
    for other in ("none", "api_key", "basic"):
        created = create(admin, upstream, name=f"API {other}", tool_prefix=other)
        server_id = created["server"]["id"]
        for change in (
            {"auth_type": other},
            {"url": "https://api.example.org"},
            {"auth_type": "bearer"},
        ):
            answer = admin.put(f"{ROOT}/{server_id}", json=change)
            assert answer.status_code == 200, answer.text
        db_session.expire_all()
        server = crud_mcp_server.get(db_session, id=UUID(server_id))
        assert server is not None and SECRET not in str(server.auth_config), other


def test_a_stored_pair_does_not_follow_a_move(
    admin: TestClient, upstream: Upstream, db_session: Session
) -> None:
    """Basic credentials may be stored as one value, which counts as well."""
    pair = "reader:example-password"
    server = create(
        admin, upstream, auth_type="basic", auth_config={"basic_credentials": pair}
    )["server"]
    path = f"{ROOT}/{server['id']}"
    elsewhere = "https://api.example.org"
    keep = {"basic_credentials": REDACTED_STRING}
    for body in (
        {},
        {"auth_config": keep},
        {"auth_config": {**keep, "username": "x", "password": "another"}},
        {"auth_type": "none", "auth_config": keep},
    ):
        answer = admin.put(path, json={"url": elsewhere, **body})
        db_session.expire_all()
        row = crud_mcp_server.get(db_session, id=UUID(server["id"]))
        if answer.status_code == 422:
            assert "credential again" in answer.json()["detail"]
            assert row.url == upstream.url
        else:
            assert pair not in str(row.auth_config)
            assert row.url == elsewhere


def test_a_removed_operation_cannot_be_kept(
    admin: TestClient, upstream: Upstream
) -> None:
    """The document no longer offers it, so the review has to leave it out."""
    server_id = create(admin, upstream)["server"]["id"]
    del upstream.spec["paths"]["/v1/profiles/{id}"]
    assert admin.post(f"{ROOT}/{server_id}/scan").status_code == 200
    path = f"{ROOT}/{server_id}/rest-api"
    rest = admin.get(path).json()
    kept = admin.put(path, json={"revision": rest["revision"], "operations": READS})
    assert kept.status_code == 422, kept.text
    assert "no longer in the API document" in kept.json()["detail"]
    assert admin.get(path).json() == rest
    saved = admin.put(
        path, json={"revision": rest["revision"], "operations": READS[:1]}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["pending_review"] == 0


def test_the_first_document_of_a_manual_service_is_reviewed(
    admin: TestClient, upstream: Upstream
) -> None:
    """Operations that arrive after the service was added are new."""
    created = admin.post(
        f"{ROOT}/rest-api",
        json={
            "name": "Example CRM",
            "base_url": upstream.url,
            "manual_operations": [
                {"method": "GET", "path": "/v1/health", "name": "health"}
            ],
            "operations": ["GET /v1/health"],
        },
    )
    assert created.status_code == 201, created.text
    path = f"{ROOT}/{created.json()['server']['id']}/rest-api"
    scanned = admin.post(
        f"{path}/refresh", json={"spec_url": f"{upstream.url}/openapi.json"}
    )
    assert scanned.status_code == 200, scanned.text
    rest = admin.get(path).json()
    assert rest["pending_review"] == 4
    assert states(rest)["GET /v1/profiles"] == ("new", False)
    assert states(rest)["GET /v1/health"] == ("current", True)


def test_rest_and_mcp_settings_stay_apart(
    admin: TestClient, upstream: Upstream
) -> None:
    """A row cannot change what kind of server it is."""
    server = create(admin, upstream)["server"]
    path = f"{ROOT}/{server['id']}"
    for change in (
        {"transport": "http-streaming"},
        {"auth_type": "oauth"},
        {"url": "https://10.0.0.1", "auth_config": {"token": "x-token"}},
    ):
        assert admin.put(path, json=change).status_code == 422
    for body in (
        {"name": "a", "url": "https://example.com", "transport": "rest-api"},
        {"name": "a", "url": "https://example.com/mcp", "auth_type": "basic"},
    ):
        assert admin.post(ROOT, json=body).status_code == 422


def test_an_mcp_server_cannot_be_given_rest_authentication(
    admin: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An update follows the same rules as adding the server."""
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Example MCP",
            "url": "https://example.com/mcp",
            "transport": "http-streaming",
            "auth_type": "api_key",
            "auth_config": {"api_key": "example-key"},
            "status": "active",
        },
    )
    for change in (
        {"auth_type": "basic"},
        {"auth_config": {"api_key": "example-key", "key_in": "query"}},
    ):
        with pytest.raises(MCPServerAuthConfigError, match="only with a REST API"):
            crud_mcp_server.update(db_session, db_obj=server, obj_in=change)
        db_session.rollback()
        answer = admin.put(f"{ROOT}/{server.id}", json=change)
        assert answer.status_code == 422, answer.text


def test_services_of_other_accounts_are_not_found(
    admin: TestClient,
    upstream: Upstream,
    db_session: Session,
    test_viewer_user: models.User,
) -> None:
    """Reading, refreshing and publishing stay inside the account."""
    create(admin, upstream)
    foreign = crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_viewer_user.account_id,
            "name": "Other",
            "url": "https://api.example.com",
            "transport": "rest-api",
        },
    )
    path = f"{ROOT}/{foreign.id}/rest-api"
    assert admin.get(path).status_code == 404
    assert admin.post(f"{path}/refresh", json={}).status_code == 404
    review = {"revision": "x", "operations": []}
    assert admin.put(path, json=review).status_code == 404


def test_policy_round_trip(
    admin: TestClient,
    upstream: Upstream,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """A policy file recreates the published operations without the network."""
    created = create(admin, upstream, tool_prefix="crm")
    server_id = UUID(created["server"]["id"])
    account_id = str(test_user.account_id)
    exported = export_policy_to_yaml(export_current_policy(db_session, account_id))

    assert SECRET not in exported
    assert "GET" in exported and "/v1/profiles/{id}" in exported
    assert "deleteProfile" not in exported and "DELETE" not in exported
    policy, checked = load_policy_from_string(exported)
    assert policy is not None, checked.errors

    # The same file changes nothing.
    before = crud_mcp_server.get(db_session, id=server_id).grant_revision
    result = PolicyApplier(db_session, account_id, actor_id=str(test_user.id)).apply(
        policy
    )
    assert result.success, result.errors
    db_session.expire_all()
    assert crud_mcp_server.get(db_session, id=server_id).grant_revision == before
    assert states(admin.get(f"{ROOT}/{server_id}/rest-api").json()) == states(
        created["rest_api"]
    )

    # Another account gets the operations, read-only and without a credential.
    sent = len(upstream.requests)
    other = str(test_viewer_user.account_id)
    for server in policy.mcp_servers or []:
        server.server_id = None
    result = PolicyApplier(db_session, other, actor_id=str(test_viewer_user.id)).apply(
        policy
    )
    assert result.success, result.errors
    (copy,) = crud_mcp_server.get_all_by_account(db_session, other)
    assert copy.auth_config is None
    assert {t.name for t in crud_mcp_tool.get_by_server(db_session, copy.id)} == {
        "list_profiles",
        "get_profile",
    }
    service = crud_rest_api.service(db_session, server_id=copy.id)
    assert service is not None and service.read_only
    assert len(upstream.requests) == sent


@pytest.mark.parametrize(
    "server",
    [
        "{name: a, url: 'https://example.com', transport: rest-api}",
        "{name: a, url: 'https://example.com', rest_api: {operations: []}}",
        "{name: a, url: 'https://example.com', transport: rest-api, rest_api: "
        "{operations: [{method: GET, path: /../x, name: a}]}}",
    ],
)
def test_policy_refuses_incomplete_services(server: str) -> None:
    """The section and the transport belong together, with safe paths."""
    policy, checked = load_policy_from_string(
        f"version: '1.0'\nmetadata: {{name: x}}\nmcp_servers: [{server}]"
    )
    assert policy is None
    assert any("rest_api" in e.message or "path" in e.message for e in checked.errors)


@pytest.mark.parametrize(
    "address", ["https://user:pw@example.com", "https://example.com/?x=1"]
)
def test_policy_checks_the_base_url_of_a_new_service(
    db_session: Session, test_user: models.User, address: str
) -> None:
    """A policy file gets the same check as the form."""
    policy, checked = load_policy_from_string(
        "version: '1.0'\nmetadata: {name: x}\nmcp_servers: [{name: a, "
        f"url: '{address}', transport: rest-api, rest_api: {{operations: []}}}}]"
    )
    assert policy is not None, checked.errors
    account_id = str(test_user.account_id)
    result = PolicyApplier(db_session, account_id, actor_id=str(test_user.id)).apply(
        policy
    )
    assert not result.success
    assert crud_mcp_server.get_all_by_account(db_session, account_id) == []


@pytest.mark.parametrize("read_only", [True, False])
def test_rest_outcomes_follow_published_method(
    admin: TestClient,
    upstream: Upstream,
    test_user: models.User,
    db_session: Session,
    read_only: bool,
) -> None:
    """Check GET and POST in inventory, Test a call and a proposed Allow."""
    from preloop.models.crud import console_preference
    from tests.api.test_effective_access import _preview

    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    server = create(
        admin, upstream, operations=[READS[0], "POST /v1/profiles"], read_only=read_only
    )["server"]["id"]
    page = admin.get(
        f"{ROOT}/inventory", params=dict(tools=True, outcomes=True, server_id=server)
    ).json()
    assert len(page["items"]) == 2
    for row in page["items"]:
        name = row["upstream_name"]
        expected = "blocked" if name == "create_profile" and read_only else "allowed"
        tool = f"{server}/{name}"
        preview = _preview(
            admin,
            subject={"kind": "member", "id": str(test_user.id)},
            tool_id=tool,
            arguments={},
        )
        review = admin.post(
            "/api/v1/console/rules/review",
            json=dict(ids=[tool], action="allow", samples=[{}]),
        ).json()["comparison"][0]
        assert [row["outcome"], preview["outcome"], review["proposed"]["outcome"]] == [
            expected
        ] * 3
        replay = admin.post(
            "/api/v1/policies/evaluate",
            json={
                "name": row["name"],
                "server": "Example CRM",
                "draft_rule": {"action": "allow", "condition_expression": "true"},
                "draft_with_stored_rules": True,
            },
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["decision"] == (
            "deny" if expected == "blocked" else "allow"
        )
        if expected == "blocked":
            assert "Read-only" in replay.json()["description"]
            classic = admin.get("/api/v1/tools/summary", params={"q": name}).json()
            assert classic[0]["gateway_block"] == row["outcome_reason"]
            assert "Read-only" in row["outcome_reason"]
            assert "POST" in review["proposed"]["reason"]
            draft = dict(ids=[tool], action="allow", samples=[{}])
            root = "/api/v1/console/rules"
            checked = admin.post(root + "/review", json=draft).json()
            saved = admin.post(
                root + "/apply", json={**draft, "revision": checked["revision"]}
            )
            assert saved.status_code == 200
            [indexed] = admin.get(root + "/index", params={"q": name}).json()["items"]
            assert indexed["effect"] == "refused"
            assert indexed["gateway_block"] == row["outcome_reason"]


def test_mixed_rest_copies(
    admin: TestClient, upstream: Upstream, test_user: models.User, db_session: Session
) -> None:
    """A grouped Allow cannot hide a refused operation when filtered to a read."""
    from preloop.models.crud import console_preference

    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    server = create(
        admin, upstream, operations=[READS[0], "POST /v1/profiles"], read_only=True
    )["server"]["id"]
    root = "/api/v1/console/rules"
    for name in ("list_profiles", "create_profile"):
        draft = dict(
            ids=[f"{server}/{name}"],
            action="allow",
            description="Profile access",
            samples=[{}],
        )
        check = admin.post(root + "/review", json=draft).json()
        saved = admin.post(
            root + "/apply", json=dict(draft, revision=check["revision"])
        )
        assert saved.status_code == 200, saved.text
    [group] = admin.get(root + "/index?grouped=true&q=list_profiles").json()["items"]
    assert group["copies"] == 2
    assert group["gateway_blocked_copies"] == 1
    assert "Read-only" in group["gateway_block"]
    assert "POST" in group["gateway_block"]


def test_private_rest_registration(admin: TestClient, upstream: Upstream) -> None:
    """The operation inventory and parent registration have one audience."""
    created = create(admin, upstream, only_me=True)
    view = admin.get(f"{ROOT}/{created['server']['id']}")
    assert view.is_success and view.json()["only_me"]
    assert admin.get(f"{ROOT}/inventory?audience=team&count=true").json()["total"] == 0
    assert admin.get(f"{ROOT}/inventory?audience=mine&count=true").json()["total"] == 1
