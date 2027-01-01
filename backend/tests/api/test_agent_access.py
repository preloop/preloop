"""Transactional, tools-only agent setup on an isolated synthetic inventory."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_preference, crud_account, tool_sets
from tests.api.console_inbox_support import workflow
from tests.api.test_effective_access import _server

ROOT = "/api/v1/account/agents/with-access"


@pytest.fixture
def draft(db_session: Session, test_user: models.User) -> dict[str, Any]:
    """Build a review with no credentials, models or real provider."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    vars(test_user)["_auth_session_digest"] = "synthetic-browser"
    server = _server(db_session, test_user.account_id)
    return dict(
        operation_id=str(uuid4()),
        display_name="Test agent",
        owner_user_id=str(test_user.id),
        reads=[f"{server.id}/lookup"],
    )


def test_classic(client: TestClient) -> None:
    """No creation or read from the old console."""
    assert client.get(f"{ROOT}/{uuid4()}").status_code == 404


def test_strict(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Strict reads reject writes, including newly discovered tools."""
    preview = client.post(ROOT + "/preview", json=draft)
    assert preview.status_code == 200
    view = preview.json()
    assert view["read_only"]
    assert {row["preview"]["outcome"] for row in view["samples"]} == {
        "allowed",
        "blocked",
    }
    payload = dict(draft, revision=view["revision"])
    created = client.post(ROOT, json=payload)
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    issued = created.json()
    assert issued.pop("token", None)
    assert issued["state"] == "waiting"
    assert issued["endpoint"].startswith("/mcp/v1/sets/")
    assert client.post(ROOT, json=payload).json() == issued
    assert client.get(ROOT + "/" + draft["operation_id"]).json() == issued
    assert (
        client.post(ROOT, json=dict(payload, display_name="Changed")).status_code == 409
    )


def test_mixed(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Only named writes can be held, and the same ceiling applies at runtime."""
    server = draft["reads"][0].split("/")[0]
    route = workflow(db_session, test_user, users=[test_user.id])
    route.is_default = True
    db_session.commit()
    draft.update(writes=[f"{server}/refund"], workflow_id=str(route.id))
    from preloop.models.db import encrypted_types
    from unittest.mock import Mock

    denied = Mock(side_effect=AssertionError("unexpected credential read"))
    monkeypatch.setattr(encrypted_types, "unseal_document", denied)
    view = client.post(ROOT + "/preview", json=draft).json()
    assert not view["read_only"]
    write = next(row for row in view["samples"] if row["tool_id"].endswith("/refund"))
    assert write["before"]["outcome"] == "blocked"
    assert write["preview"]["outcome"] == "approval_required"
    result = client.post(ROOT, json=dict(draft, revision=view["revision"])).json()
    surface = tool_sets.resolve(
        db_session,
        test_user.account_id,
        UUID(result["tool_set_id"]),
        result["endpoint"].split("/")[-1],
        agent_id=result["agent_id"],
    )
    assert surface is not None
    assert not denied.called
    assert (
        str(surface.write_workflows[(UUID(server), "refund")]) == draft["workflow_id"]
    )
    assert surface.decision(UUID(server), "lookup")[0] == "allow"
    assert surface.decision(UUID(server), "refund")[0] == "require_approval"
    assert surface.decision(UUID(server), "delete")[0] == "deny"
    assert not surface.allows(None, "create_issue")


def test_unmarked_tools_are_held_never_allowed(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """A server that marks nothing can still be used, one approved call at a time."""
    from preloop.models.crud import crud_audit_log, crud_mcp_tool

    server = draft.pop("reads")[0].split("/")[0]
    tool = crud_mcp_tool.get_by_server_and_name(
        db_session, server_id=UUID(server), name="lookup"
    )
    assert tool
    tool.annotations = None
    route = workflow(db_session, test_user, users=[test_user.id])
    route.is_default = True
    db_session.commit()
    chosen = f"{server}/lookup"
    # Naming it a read does not make it one.
    assert (
        client.post(ROOT + "/preview", json=dict(draft, reads=[chosen])).status_code
        == 422
    )
    # Neither does leaving out who approves it, or choosing nothing at all.
    assert (
        client.post(ROOT + "/preview", json=dict(draft, writes=[chosen])).status_code
        == 422
    )
    assert client.post(ROOT + "/preview", json=draft).status_code == 422

    draft.update(writes=[chosen], workflow_id=str(route.id))
    view = client.post(ROOT + "/preview", json=draft).json()
    assert view["can_create"] is True
    assert view["read_only"] is False
    row = next(r for r in view["samples"] if r["tool_id"] == chosen)
    assert row["preview"]["outcome"] == "approval_required"
    issued = client.post(ROOT, json=dict(draft, revision=view["revision"])).json()
    surface = tool_sets.resolve(
        db_session,
        test_user.account_id,
        UUID(issued["tool_set_id"]),
        issued["endpoint"].split("/")[-1],
        agent_id=issued["agent_id"],
    )
    assert surface is not None
    assert surface.decision(UUID(server), "lookup")[0] == "require_approval"

    # With no read to wait for, the first approved call finishes the setup.
    path = ROOT + "/" + draft["operation_id"]

    def call(status: str) -> None:
        crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            action="tool_call",
            resource_type="tool",
            resource_id="pay_lookup",
            status=status,
            details=dict(
                runtime_principal_type="managed_agent",
                runtime_principal_id=issued["agent_id"],
                api_key_id=issued["api_key_id"],
            ),
        )

    call("pending_approval")
    assert client.get(path).json()["state"] == "waiting"
    call("executed")
    assert client.get(path).json()["state"] == "verified"


def test_a_person_can_treat_an_unmarked_tool_as_a_read(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """protects=a tool its server does not mark runs without approval only when
    a person names it, and never against the server's own hint; fails_when=it
    is guessed, stays after the server marks it as a change, or spreads to
    other tools; no_claim=account rules, which still apply on top."""
    from preloop.models.crud import crud_mcp_tool

    server = draft.pop("reads")[0].split("/")[0]
    sid = UUID(server)
    lookup = crud_mcp_tool.get_by_server_and_name(
        db_session, server_id=sid, name="lookup"
    )
    assert lookup
    chosen = f"{server}/lookup"
    preview = ROOT + "/preview"
    # The server says what these do. Nobody overrules that here.
    for tool in (chosen, f"{server}/refund"):
        assert (
            client.post(preview, json=dict(draft, treat_as_read=[tool])).status_code
            == 422
        )
    lookup.annotations = None
    db_session.commit()
    draft["treat_as_read"] = [chosen]
    assert client.post(preview, json=dict(draft, reads=[chosen])).status_code == 422
    view = client.post(preview, json=draft).json()
    assert view["can_create"] and view["read_only"]
    row = next(r for r in view["samples"] if r["tool_id"] == chosen)
    assert row["before"]["outcome"] == "blocked"
    assert row["preview"]["outcome"] == "allowed"
    issued = client.post(ROOT, json=dict(draft, revision=view["revision"])).json()
    assert issued["state"] == "waiting"

    def decision(tool: str) -> str:
        surface = tool_sets.resolve(
            db_session,
            test_user.account_id,
            UUID(issued["tool_set_id"]),
            issued["endpoint"].split("/")[-1],
            agent_id=issued["agent_id"],
        )
        assert surface is not None
        return surface.decision(sid, tool)[0]

    assert decision("lookup") == "allow"
    assert decision("refund") == decision("delete") == "deny"
    # The server starts to say that it changes something: the choice is void.
    lookup.annotations = {"readOnlyHint": False}
    db_session.commit()
    assert decision("lookup") == "deny"


def _payload(client: TestClient, draft: dict[str, Any]) -> dict[str, Any]:
    """Freeze the server's review."""
    response = client.post(ROOT + "/preview", json=draft)
    assert response.status_code == 200
    return dict(draft, revision=response.json()["revision"])


def test_a_new_key_agent_is_not_a_failure_in_the_inbox(
    client: TestClient, draft: dict[str, Any]
) -> None:
    """Nothing has to be set up on a machine for an agent with its own key."""
    created = client.post(ROOT, json=_payload(client, draft))
    assert created.status_code == 200
    page = client.get("/api/v1/console/inbox")
    assert page.status_code == 200
    assert "agent:" + created.json()["agent_id"] not in [
        row["id"] for row in page.json()["items"]
    ]


def test_lost_response_and_first_use(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Only an executed read attributed to the replacement can finish verification."""
    from preloop.models.crud import crud_audit_log, crud_api_key, managed_agent_auth

    path = ROOT + "/" + draft["operation_id"]
    payload = _payload(client, draft)
    assert client.post(ROOT, json=payload).status_code == 200
    before = client.get(path).json()
    assert "token" not in before
    replacement = {k: before[k] for k in ("revision", "credential_id")}
    response = client.post(path + "/replace", json=replacement)
    assert response.status_code == 200
    after = response.json()
    assert after.pop("token", None)
    assert before["agent_id"] == after["agent_id"]
    assert before["credential_id"] != after["credential_id"]
    assert client.post(path + "/replace", json=replacement).json() == after
    assert client.post(ROOT, json=payload).json() == after
    assert client.delete(path).status_code == 409
    for data, active in ((before, False), (after, True)):
        key = crud_api_key.get(db_session, id=data["api_key_id"])
        assert key
        assert key.is_active == active and key.key is None
        identity = managed_agent_auth.authenticate(
            db_session,
            account_id=test_user.account_id,
            key_id=key.id,
            agent_id=data["agent_id"],
            touch=False,
        )
        assert (identity is not None) == active

    def event(
        *, status: str = "executed", tool: str = "pay_lookup", **values: Any
    ) -> Any:
        details = dict(
            runtime_principal_type="managed_agent",
            runtime_principal_id=after["agent_id"],
            api_key_id=after["api_key_id"],
        )
        details.update(values)
        return crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            action="tool_call",
            resource_type="tool",
            resource_id=tool,
            status=status,
            details=details,
        )

    event(api_key_id=before["api_key_id"])
    event(runtime_principal_id=str(uuid4()))
    event(runtime_principal_type="member")
    event(status="pending_approval")
    event(status="failed")
    event(tool="pay_refund")
    event(preview=True)
    waiting = client.get(path).json()
    # Calls by this agent on this key arrive whatever happened to them;
    # another key, agent or a preview never does. None completes setup.
    assert [(a["tool_name"], a["result"]) for a in waiting.pop("arrivals")] == [
        ("pay_refund", "allowed"),
        ("pay_lookup", "failed"),
        ("pay_lookup", "held"),
    ]
    assert waiting == after
    first = str(event().id)
    event()
    verified = client.get(path).json()
    assert "token" not in verified and verified["state"] == "verified"
    assert verified["first_use"]["case_id"] == first
    assert (
        client.delete(
            path, params={"credential_id": after["credential_id"]}
        ).status_code
        == 409
    )


def test_cancel_before_and_after_issue(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Both orders of a create/cancel race leave no usable key."""
    payload = _payload(client, draft)
    path = ROOT + "/" + draft["operation_id"]
    assert client.delete(path).json()["state"] == "cancelled"
    assert client.post(ROOT, json=payload).status_code == 409
    draft["operation_id"] = str(uuid4())
    path = ROOT + "/" + draft["operation_id"]
    payload = _payload(client, draft)
    assert client.post(ROOT, json=payload).status_code == 200
    assert client.delete(path).json()["state"] == "revoked"
    assert client.delete(path).json()["state"] == "revoked"
    assert client.post(ROOT, json=payload).json()["state"] == "revoked"


def test_recheck(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lost grant or stale route cannot consume a reviewed request."""
    from preloop.api.endpoints import console_rules
    from preloop.models.crud import crud_mcp_tool

    payload = _payload(client, draft)
    original = console_rules.may
    with monkeypatch.context() as scoped:
        scoped.setattr(
            console_rules,
            "may",
            lambda db, user, grant: (
                grant != "manage_tools" and original(db, user, grant)
            ),
        )
        assert client.post(ROOT, json=payload).status_code == 403
    tool = crud_mcp_tool.get_by_server_and_name(
        db_session, server_id=UUID(draft["reads"][0].split("/")[0]), name="lookup"
    )
    assert tool
    tool.input_schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    db_session.commit()
    assert client.post(ROOT, json=payload).status_code == 409
    tool.annotations = None
    db_session.commit()
    assert client.post(ROOT + "/preview", json=draft).status_code == 422
    assert client.get(ROOT + "/" + draft["operation_id"]).status_code == 404


@pytest.mark.parametrize(
    "change",
    [
        "unknown",
        "wildcard",
        "builtin",
        "duplicate",
        "write",
        "owner",
        "foreign",
        "expiry",
    ],
)
def test_invalid(
    client: TestClient,
    draft: dict[str, Any],
    change: str,
) -> None:
    """Reject missing workflow, foreign identifiers and broader proposals."""
    sid = draft["reads"][0].split("/")[0]
    changes: dict[str, dict[str, Any]] = {
        "unknown": dict(include_builtins=True),
        "wildcard": dict(reads=[f"{sid}/*"]),
        "builtin": dict(reads=["builtin/create_issue"]),
        "duplicate": dict(writes=draft["reads"], workflow_id=str(uuid4())),
        "write": dict(writes=[f"{sid}/refund"]),
        "owner": dict(owner_user_id=str(uuid4())),
        "foreign": dict(reads=[f"{uuid4()}/lookup"]),
        "expiry": dict(expires_in_days=0),
    }
    assert client.post(
        ROOT + "/preview", json=dict(draft, **changes[change])
    ).status_code in {404, 422}


def test_inherited(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """A member ceiling wins both during preview and after the key has been issued."""
    sid = UUID(draft["reads"][0].split("/")[0])
    payload = _payload(client, draft)
    result = client.post(ROOT, json=payload).json()
    blocked = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="No access",
        slug="none",
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )
    test_user.tool_set_id = blocked.id
    db_session.commit()
    surface = tool_sets.resolve(
        db_session,
        test_user.account_id,
        UUID(result["tool_set_id"]),
        None,
        agent_id=result["agent_id"],
    )
    assert surface and not surface.allows(sid, "lookup")
    changed = dict(draft, operation_id=str(uuid4()), display_name="Second agent")
    view = client.post(ROOT + "/preview", json=changed).json()
    assert not view["can_create"]
    assert (
        client.post(ROOT, json=dict(changed, revision=view["revision"])).status_code
        == 409
    )


@pytest.fixture(autouse=True)
def synthetic(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue only non-production test values, never request live encryption."""
    from types import SimpleNamespace
    from preloop.models.crud import key_governance, upstream_connections

    monkeypatch.setattr(
        key_governance, "secrets", SimpleNamespace(token_urlsafe=lambda _: uuid4().hex)
    )
    monkeypatch.setattr(
        upstream_connections, "encrypt_value", lambda _: "sealed fixture"
    )


@pytest.fixture
def service(
    draft: dict[str, Any], test_user: models.User, db_session: Session
) -> dict[str, Any]:
    """Use a per-machine bearer service, with no external sign-in."""
    from preloop.models.crud import crud_mcp_server

    sid = draft["reads"][0].split("/")[0]
    server = crud_mcp_server.get(
        db_session, id=UUID(sid), account_id=str(test_user.account_id)
    )
    assert server
    server.connection_mode = "per_member"
    server.auth_type = "bearer"
    db_session.commit()
    return dict(server_id=sid, token=uuid4().hex)


@pytest.mark.parametrize("header", ["Authorization", "X-Service"])
def test_review_dedicated_key_on_oauth(
    client: TestClient,
    draft: dict[str, Any],
    service: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    header: str,
) -> None:
    """Bind the preview to the actual header and require a fresh restricted key."""
    from preloop.models.crud import crud_mcp_server, agent_access

    server = crud_mcp_server.get(
        db_session, id=UUID(service["server_id"]), account_id=str(test_user.account_id)
    )
    assert server
    crud_mcp_server.update(db_session, db_obj=server, obj_in={"auth_type": "oauth"})
    before = _payload(client, draft)
    crud_mcp_server.update(
        db_session, db_obj=server, obj_in={"agent_key_header": "X-Stale"}
    )
    assert client.post(ROOT, json=dict(before, services=[service])).status_code == 409
    crud_mcp_server.update(
        db_session, db_obj=server, obj_in={"agent_key_header": header}
    )
    plan = client.post(ROOT + "/preview", json=draft).json()
    assert plan["providers"][0]["agent_key_header"] == header
    assert plan["providers"][0]["credential_kind"] == "key"
    assert plan["can_create"] and service["token"] not in str(plan)
    preview = plan["samples"][0]["preview"]
    assert preview["credential"]["upstream"]["credential_kind"] == "key"
    assert preview["outcome"] == "indeterminate"
    payload = dict(draft, revision=plan["revision"])
    for invalid in ("", " padded", "multiline\nvalue"):
        response = client.post(
            ROOT, json=dict(payload, services=[dict(service, token=invalid)])
        )
        assert response.status_code == 422
        assert (
            agent_access.receipt(db_session, test_user, UUID(draft["operation_id"]))
            is None
        )
    response = client.post(ROOT, json=dict(payload, services=[service]))
    assert response.status_code == 200 and service["token"] not in response.text
    issued = response.json()
    path = "/api/v1/agents/" + issued["agent_id"] + "/access"
    saved = client.get(path).json()
    binding = saved["connections"][0]
    assert binding["mode"] == "service" and binding["credential_kind"] == "key"
    assert binding["available"] and binding["provider_identity"] is None
    assert service["token"] not in str(saved)
    prediction = client.post(
        path + "/preview",
        json=dict(
            revision=saved["revision"],
            tool_ids=draft["reads"],
            credential_id=issued["credential_id"],
            endpoint_tool_set_id=issued["tool_set_id"],
        ),
    ).json()["samples"][0]["preview"]
    assert prediction["credential"]["upstream"]["credential_kind"] == "key"
    assert prediction["outcome"] == "allowed"


def test_service(
    client: TestClient,
    draft: dict[str, Any],
    service: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No plaintext, history, decryption or invocation during review or recovery."""
    from preloop.models.crud import upstream_connections, agent_access
    from preloop.models.db import encrypted_types
    from tests.api.test_effective_access import _counts
    from unittest.mock import Mock

    denied = Mock(side_effect=AssertionError("unexpected credential read"))
    monkeypatch.setattr(upstream_connections, "credentials", denied)
    monkeypatch.setattr(encrypted_types, "unseal_document", denied)
    counts = _counts(db_session)
    view = client.post(ROOT + "/preview", json=draft).json()
    assert view["service_server_ids"] == [service["server_id"]]
    result = next(
        s["preview"] for s in view["samples"] if s["tool_id"] in draft["reads"]
    )
    assert result["outcome"] == "indeterminate" and result["if_signed_in"] == "allowed"
    assert counts == _counts(db_session)
    payload = dict(draft, revision=view["revision"])
    assert client.post(ROOT, json=payload).status_code == 422
    # A misplaced service value may arrive as a field name.
    misplaced = dict(service, **{service["token"]: True})
    rejected = client.post(ROOT, json=dict(payload, services=[misplaced]))
    assert rejected.status_code == 422
    reflected = service["token"] in rejected.text
    assert not reflected
    invalid = client.post(ROOT + "/preview", json=dict(draft, services=[service]))
    assert invalid.status_code == 422 and service["token"] not in invalid.text
    response = client.post(ROOT, json=dict(payload, services=[service]))
    assert response.status_code == 200 and service["token"] not in response.text
    path = "/api/v1/agents/" + response.json()["agent_id"] + "/access"
    saved = client.get(path).json()
    assert saved["connections"][0]["mode"] == "service"
    assert saved["connections"][0]["available"]
    assert service["token"] not in str(saved)
    journal = agent_access.receipt(db_session, test_user, UUID(draft["operation_id"]))
    assert journal and service["token"] not in str(journal.selection)
    projection = client.post(
        path + "/preview",
        json=dict(
            revision=saved["revision"],
            tool_ids=draft["reads"],
            credential_id=response.json()["credential_id"],
            endpoint_tool_set_id=response.json()["tool_set_id"],
        ),
    ).json()
    assert projection["samples"][0]["preview"]["outcome"] == "allowed"
    assert not denied.called


@pytest.mark.parametrize(
    "stage",
    [
        "reserve",
        "selection",
        "agent",
        "service",
        "key",
        "credential",
        "audit",
        "activation",
        "commit",
    ],
)
def test_failure_at_each_stage(
    stage: str,
    client: TestClient,
    draft: dict[str, Any],
    service: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure after any flush, including final verification, leaves no authority."""
    from preloop.models.crud import (
        agent_access,
        crud_api_key,
        crud_audit_log,
        crud_managed_agent,
        crud_managed_agent_credential,
        managed_agent_auth,
        upstream_connections,
    )
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy import func, select

    def counts() -> list[int | None]:
        return [
            db_session.scalar(select(func.count()).select_from(model))
            for model in (
                models.ManagedAgent,
                models.ApiKey,
                models.ManagedAgentCredential,
                models.ToolSet,
                models.ToolSetRule,
                models.ToolSetMember,
                models.AgentAccess,
                models.UpstreamConnection,
                models.UpstreamAssignment,
                models.AuditLog,
            )
        ]

    route = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    draft.update(writes=[service["server_id"] + "/refund"], workflow_id=str(route.id))
    payload = dict(_payload(client, draft), services=[service])
    baseline = counts()
    obj, name = {
        "reserve": (agent_access, "reserve"),
        "selection": (tool_sets, "save"),
        "agent": (crud_managed_agent, "create_custom_agent"),
        "service": (upstream_connections, "assign"),
        "key": (crud_api_key, "issue"),
        "credential": (crud_managed_agent_credential, "create_for_agent"),
        "audit": (crud_audit_log, "log_action"),
        "activation": (managed_agent_auth, "authenticate"),
        "commit": (db_session, "commit"),
    }[stage]
    original = getattr(obj, name)
    reached = False

    def fail(*args: Any, **kwargs: Any) -> None:
        nonlocal reached
        if stage != "commit":
            original(*args, **kwargs)
        reached = True
        raise SQLAlchemyError("Synthetic transaction failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(obj, name, fail)
        response = client.post(ROOT, json=payload)
    assert reached and response.status_code == 409
    assert "token" not in response.text and service["token"] not in response.text
    assert counts() == baseline


def test_replacement_rollback(
    client: TestClient,
    draft: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failure while replacing leaves the same restricted credential and receipt."""
    from preloop.models.crud import agent_access
    from sqlalchemy.exc import SQLAlchemyError

    path = ROOT + "/" + draft["operation_id"]
    assert client.post(ROOT, json=_payload(client, draft)).status_code == 200
    receipt = client.get(path).json()

    def fail(*args: Any) -> None:
        raise SQLAlchemyError("Synthetic replacement failure")

    monkeypatch.setattr(agent_access, "issue", fail)
    replace = {k: receipt[k] for k in ("revision", "credential_id")}
    assert client.post(path + "/replace", json=replace).status_code == 409
    assert client.get(path).json() == receipt


def test_scope_and_budget(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Keep off-list aliases, reject stale ownership and never mutate access from Spend."""
    from preloop.services.subject_governance import (
        set_subject_governance,
        SUBJECT_TYPE_MANAGED_AGENTS,
    )

    issued = client.post(ROOT, json=_payload(client, draft)).json()
    path = "/api/v1/agents/" + issued["agent_id"]
    saved = client.get(path + "/access").json()
    assert saved["inherits_native_mode"]
    assert saved["allowed_models"] == []
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    meta = set_subject_governance(
        account.meta_data,
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=issued["agent_id"],
        config={"allowed_models": ["off-list"], "native_tool_approvals": "enforce"},
    )
    crud_account.update(db_session, db_obj=account, obj_in=dict(meta_data=meta))
    stale = dict(access_revision=saved["revision"], owner_user_id=str(test_user.id))
    assert client.patch(path, json=stale).status_code == 409
    assert (
        client.post(
            path + "/access/preview", json=dict(revision=saved["revision"])
        ).status_code
        == 409
    )
    refreshed = client.get(path + "/access").json()
    assert (
        refreshed["allowed_models"] == ["off-list"]
        and not refreshed["inherits_native_mode"]
    )
    budget = client.post(
        "/api/v1/budget/policies",
        json=dict(
            subject_type="managed_agent",
            subject_id=issued["agent_id"],
            period="monthly",
            hard_limit_usd=5,
        ),
    )
    assert budget.status_code == 200
    assert (
        client.put(
            "/api/v1/budget/policies/" + budget.json()["id"],
            json=dict(hard_limit_usd=6),
        ).status_code
        == 200
    )
    assert client.get(path + "/access").json()["allowed_models"] == ["off-list"]


def test_session_summaries(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Use the session reader for range, title and unknown costs."""
    from tests.endpoints.test_agent_page_activity import _agent, _call

    agent, session = _agent(db_session, test_user, owner=test_user.id)
    session.terminal_location = dict(multiplexer="herdr", tab_label="Shell")
    _call(db_session, test_user, session, "succeeded")
    db_session.commit()
    path = f"/api/v1/agents/{agent.id}/activity/sessions"
    page = client.get(path).json()
    assert page["total"] == 1 and page["newest_target"] is None
    item = page["items"][0]
    assert item["tool_calls"] == 1 and item["estimated_cost"] is None
    assert item["terminal_location"]["tab_label"] == "Shell"
    assert client.get(path + "?count_only=true").json() == {"total": 1}
    assert not client.get(path + "?state=ended").json()["items"]
    assert client.get(path + "?cursor=bad").status_code == 422


def test_committed_reply_lost(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ambiguous commit is recoverable without a second disclosure."""
    from sqlalchemy.exc import SQLAlchemyError

    payload = _payload(client, draft)
    commit = db_session.commit

    def lose_reply() -> None:
        commit()
        raise SQLAlchemyError("Synthetic lost reply")

    with monkeypatch.context() as scoped:
        scoped.setattr(db_session, "commit", lose_reply)
        result = client.post(ROOT, json=payload)
    assert result.status_code == 409 and "token" not in result.text
    saved = client.get(ROOT + "/" + draft["operation_id"]).json()
    assert saved["state"] == "waiting" and "token" not in saved
    assert client.post(ROOT, json=payload).json() == saved


@pytest.mark.asyncio
async def test_gateway_read(
    test_user: models.User,
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the real MCP identity and audit writer around a local stub read."""
    from fastapi import HTTPException
    from unittest.mock import AsyncMock, MagicMock
    from mcp import types
    from preloop.api.auth.jwt import _authenticate_with_api_key
    from preloop.models.crud import crud_api_key
    from preloop.services import dynamic_fastmcp as gateway
    from preloop.services.mcp_http import PreloopBearerAuthBackend
    from preloop.services.audit import service

    server_id = draft["reads"][0].split("/")[0]
    route = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    draft.update(writes=[f"{server_id}/refund"], workflow_id=str(route.id))
    issued = client.post(ROOT, json=_payload(client, draft)).json()
    path = ROOT + "/" + draft["operation_id"]
    key = crud_api_key.get(db_session, id=issued["api_key_id"])
    from preloop.services.model_gateway_auth import authenticate_bearer_token

    synthetic = issued.pop("token")
    rejected = await authenticate_bearer_token(synthetic, db_session)
    assert rejected is None
    assert key and key.key is None
    with pytest.raises(HTTPException) as denial:
        _authenticate_with_api_key(db_session, key)
    assert denial.value.status_code == 403
    principal = _authenticate_with_api_key(
        db_session, key, allow_managed_agent=True, allow_tool_set_key=True
    )
    identity = PreloopBearerAuthBackend._build_auth_result(uuid4().hex, principal, key)
    assert identity
    with monkeypatch.context() as scoped:
        scoped.setattr(gateway, "get_db", lambda: iter([db_session]))
        scoped.setattr(db_session, "close", lambda: None)
        context = gateway.create_user_context_from_scope(
            {
                "user": identity[1],
                "preloop.tool_set_slug": issued["endpoint"].split("/")[-1],
            }
        )
    assert context and context.tool_surface and context.user_id is None
    assert context.runtime_principal_id == issued["agent_id"]
    assert context.private_member_id == test_user.id
    assert client.get(path).json()["state"] == "waiting"
    sid = UUID(draft["reads"][0].split("/")[0])
    assert context.tool_surface.decision(sid, "lookup", {})[0] == "allow"
    assert context.tool_surface.decision(sid, "refund", {})[0] == "require_approval"
    assert context.tool_surface.decision(sid, "delete", {})[0] == "deny"

    # Route through discovery and the governed proxy wrapper. Keep policy, approval,
    # telemetry and upstream adapters local, including all audit delivery.
    mcp = gateway.DynamicFastMCP("test")
    mcp.set_user_context_provider(lambda: context)
    server = models.MCPServer(
        id=sid,
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        only_me=True,
        name="Payments",
        tool_prefix="pay",
        url="https://example.com/mcp",
        auth_type="none",
        transport="streamable-http",
    )
    inventory = [
        (
            server,
            models.MCPTool(
                name=name,
                description=name,
                input_schema={"type": "object", "properties": {}},
            ),
        )
        for name in ("lookup", "refund", "delete")
    ]
    upstream = AsyncMock(return_value=[types.TextContent(type="text", text="Result")])
    approval = AsyncMock(
        side_effect=lambda **kw: (kw["workflow_id"] is None, "Awaiting review")
    )
    audit = MagicMock()
    with monkeypatch.context() as scoped:
        scoped.setattr(gateway, "get_db", lambda: iter([db_session]))
        scoped.setattr(db_session, "close", lambda: None)
        scoped.setattr(gateway.crud_account, "get", lambda *a, **kw: None)
        scoped.setattr(gateway.kill_switch_service, "tools_halted", lambda *a: False)
        scoped.setattr(
            gateway.crud_tool_configuration, "get_multi_by_account", lambda *a, **kw: []
        )
        scoped.setattr(
            "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
            lambda *a: inventory,
        )
        scoped.setattr(
            gateway.crud_mcp_server,
            "get_active_visible_for_tool",
            lambda *a, **kw: [(server, True)],
        )
        scoped.setattr(gateway, "_load_sensitive_data_policy", lambda *a: (None, None))
        scoped.setattr(gateway, "apply_storage_redaction_config", lambda *a: None)
        scoped.setattr(mcp, "_persist_tool_call_activity", MagicMock())
        scoped.setattr(
            "preloop.models.db.session.get_async_db_session", lambda: MagicMock()
        )
        scoped.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("allow", None, None)),
        )
        scoped.setattr("preloop.services.approval_helper.require_approval", approval)
        scoped.setattr(
            gateway,
            "get_mcp_client_pool",
            lambda: MagicMock(
                get_client=AsyncMock(return_value=MagicMock(call_tool=upstream))
            ),
        )
        scoped.setattr(
            "preloop.plugins.base.get_plugin_manager",
            lambda: MagicMock(get_service=MagicMock(return_value=audit)),
        )
        scoped.setattr("preloop.services.otel_export.emit_tool_call", MagicMock())
        scoped.setattr(
            "preloop.services.mcp_observation.publish_dispatch_observation", MagicMock()
        )
        listed = {t.name for t in await mcp.list_tools()}
        assert {"pay_lookup", "pay_refund"} <= listed and "pay_delete" not in listed
        denial_log = MagicMock()
        scoped.setattr("preloop.services.tool_set_access.record_denial", denial_log)
        assert (await mcp.call_tool("pay_delete", {})).is_error
        denial_log.assert_called_once()
        await mcp.call_tool("pay_refund", {})
        assert (
            approval.await_args
            and approval.await_args.kwargs["workflow_id"] == draft["workflow_id"]
        )
        upstream.assert_not_awaited()
        result = await mcp.call_tool("pay_lookup", {})
        assert not result.is_error
        upstream.assert_awaited_once()
        fields = dict(audit.log_tool_call_async.call_args.kwargs)
    assert fields.pop("db_factory")
    assert fields["result"] == gateway.AUDIT_TOOL_CALL_EXECUTED
    monkeypatch.setattr(service, "_broadcast_audit_event", lambda **kwargs: None)
    service.AuditService().log_tool_call(db_session, **fields)
    verified = client.get(path).json()
    assert verified["state"] == "verified"
    assert verified["first_use"]["tool_name"] == "pay_lookup"
    totals = client.get("/api/v1/agents/" + issued["agent_id"] + "/activity").json()[
        "totals"
    ]
    assert totals["tool_calls"] == 1 and totals["estimated_cost"] is None
    replace = {k: issued[k] for k in ("revision", "credential_id")}
    assert client.post(path + "/replace", json=replace).status_code == 409

    from preloop.models.crud import crud_managed_agent_credential, server_access

    from preloop.models.crud import crud_mcp_server
    from preloop.services.effective_access import agent_tool_limit, preview_samples

    target = crud_mcp_server.get(db_session, id=sid)
    assert target
    target.owner_user_id = test_user.id
    server_access.change(db_session, target, True)

    def has_personal_preview() -> bool:
        """Both projections must agree with the live agent credential."""
        limit = agent_tool_limit(
            db_session,
            test_user.account_id,
            UUID(issued["agent_id"]),
            lambda _: True,
            viewer=test_user,
        )
        samples = preview_samples(
            db_session,
            account_id=test_user.account_id,
            subject_kind="agent",
            subject_id=issued["agent_id"],
            viewer=test_user,
        )
        visible = any(row.server_name == target.name for row in samples)
        assert limit is not None
        assert any(row["server_id"] == str(sid) for row in limit.tools) == visible
        return visible

    assert has_personal_preview()
    second, _ = crud_api_key.issue(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            user_id=test_user.id,
            name="Second",
            scopes=["mcp:read", "mcp:write"],
        ),
    )
    crud_managed_agent_credential.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=issued["agent_id"],
        api_key_id=second.id,
        created_by_user_id=test_user.id,
        name="Additional credential",
    )
    assert server_access.key_member(db_session, context) is None
    assert not has_personal_preview()
    assert not server_access.dispatch_allowed(db_session, server, context)


def test_cross_account(
    client: TestClient,
    draft: dict[str, Any],
    test_viewer_user: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a different account administrator cannot acquire an existing receipt."""
    from preloop.api.auth import get_current_active_user
    from preloop.models.crud import crud_role, crud_user_role

    issued = client.post(ROOT, json=_payload(client, draft)).json()
    other = test_viewer_user
    account = crud_account.get(db_session, id=other.account_id)
    assert account
    crud_account.update(
        db_session, db_obj=account, obj_in=dict(primary_user_id=other.id)
    )
    role = crud_role.get_by_name(db_session, name="owner")
    assert role
    crud_user_role.assign_role(db_session, user_id=other.id, role_id=role.id)
    console_preference.update(
        db_session,
        other,
        revision=console_preference.get(db_session, other).revision,
        changes={"new_console": True},
    )
    vars(other)["_auth_session_digest"] = "other-browser"
    app: Any = client.app
    path = ROOT + "/" + draft["operation_id"]
    with monkeypatch.context() as scoped:
        scoped.setitem(app.dependency_overrides, get_current_active_user, lambda: other)
        assert client.get(path).status_code == 404
        assert (
            client.get("/api/v1/agents/" + issued["agent_id"] + "/access").status_code
            == 404
        )
        assert (
            client.post(
                ROOT + "/preview", json=dict(draft, owner_user_id=str(other.id))
            ).status_code
            == 404
        )
        assert (
            client.delete(
                path, params={"credential_id": issued["credential_id"]}
            ).status_code
            == 404
        )
        assert client.delete(path).json()["state"] == "cancelled"
    assert client.get(path).json()["state"] == "waiting"


def test_reassigned_owner_and_consent(
    client: TestClient,
    draft: dict[str, Any],
    service: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """A transfer cannot borrow an old owner or a member pending consent."""
    from tests.endpoints.test_session_saved_search_api import _colleague
    from preloop.models.crud import upstream_connections as connections, crud_mcp_server
    from preloop.models.crud.base import CRUDBase

    other = _colleague(db_session, test_user.account_id)
    db_session.commit()
    issued = client.post(
        ROOT, json=dict(_payload(client, draft), services=[service])
    ).json()
    server = crud_mcp_server.get(
        db_session, id=UUID(service["server_id"]), account_id=str(test_user.account_id)
    )
    assert server
    agent_id = UUID(issued["agent_id"])
    path = f"/api/v1/agents/{agent_id}"
    for mode in ("member", "owner"):
        row = connections.owned(
            db_session, server, {"user_id": test_user.id}, create=True
        )
        assert row
        row.state = "connected"
        if mode == "owner":
            # Only historical rows can have owner mode. New requests require
            # the named member's consent, even for the current agent owner.
            connections.clear_machine(
                db_session, server_id=server.id, agent_id=agent_id
            )
            CRUDBase(models.UpstreamAssignment).create(
                db_session,
                obj_in=dict(
                    server_id=server.id,
                    agent_id=agent_id,
                    connection_id=row.id,
                    mode="owner",
                ),
            )
        else:
            connections.assign(
                db_session,
                server,
                agent_id=agent_id,
                key_id=None,
                mode=mode,
                user_id=test_user.id,
                token=None,
            )
        db_session.commit()
        current = client.get(path + "/access").json()
        link = current["connections"][0]
        assert link["consent_required"] == (mode == "member")
        assert link["available"] == (mode == "owner")
        payload = dict(
            revision=current["revision"],
            owner_user_id=str(other.id),
            tool_ids=draft["reads"],
        )
        projected = client.post(path + "/access/preview", json=payload).json()
        assert not projected["connections"][0]["available"]
        assert projected["samples"][0]["preview"]["outcome"] == "blocked"
        assert projected["samples"][0]["before"]["outcome"] == (
            "blocked" if mode == "member" else "allowed"
        )
        assert client.get(path + "/access").json() == current
        if mode == "member":
            (assignment,) = connections.assignments(
                db_session, server, agent_id=agent_id
            )
            connections.consent(db_session, server, assignment["id"], test_user.id)
            db_session.commit()
            payload["revision"] = client.get(path + "/access").json()["revision"]
            allowed = client.post(path + "/access/preview", json=payload).json()
            for side in ("before", "preview"):
                sample = allowed["samples"][0][side]
                assert sample["outcome"] == "allowed"
                assert sample["credential"]["upstream"]["mode"] == "member"
    transfer = dict(access_revision=projected["revision"], owner_user_id=str(other.id))
    assert (
        client.patch(path, json=dict(transfer, owner_user_id=None)).status_code == 422
    )
    assert client.patch(path, json=transfer).status_code == 200
    assert not client.get(path + "/access").json()["connections"][0]["available"]
    assert client.patch(path, json=transfer).status_code == 409
    assert client.get(ROOT + "/" + draft["operation_id"]).json()["state"] == "changed"


def test_team_and_expiry(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Expire and replace once, then narrow the key through a team assignment."""
    from datetime import UTC, datetime, timedelta
    from preloop.models.crud import crud_team, crud_api_key

    issued = client.post(ROOT, json=_payload(client, draft)).json()
    path = ROOT + "/" + draft["operation_id"]
    key = crud_api_key.get(db_session, id=issued["api_key_id"])
    assert key
    key.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    db_session.commit()
    expired = client.get(path).json()
    assert expired["state"] == "expired"

    def replacement(data: dict[str, Any]) -> dict[str, Any]:
        return {k: data[k] for k in ("revision", "credential_id")}

    assert client.post(path + "/replace", json=replacement(issued)).status_code == 409
    assert client.post(path + "/replace", json=replacement(expired)).status_code == 200
    assert not key.is_active
    active = client.get(path).json()
    blocked = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="No access",
        slug="blocked",
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )
    team = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Readers"}
    )
    team.tool_set_id = blocked.id
    crud_team.add_member(db_session, team_id=team.id, user_id=test_user.id)
    db_session.commit()
    assert client.get(path).json()["state"] == "changed"
    assert client.post(path + "/replace", json=replacement(active)).status_code == 409
    access = "/api/v1/agents/" + active["agent_id"] + "/access"
    saved = client.get(access).json()
    assert any(limit["source"] == "team" for limit in saved["assignments"])
    preview = client.post(
        access + "/preview",
        json=dict(revision=saved["revision"], tool_ids=draft["reads"]),
    ).json()
    assert preview["samples"][0]["preview"]["outcome"] == "blocked"
    assert (
        client.delete(path, params={"credential_id": active["credential_id"]}).json()[
            "state"
        ]
        == "revoked"
    )


def test_unbound_and_private(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """An existing agent with an unbound key still inherits a tighter endpoint."""
    from preloop.models.crud import crud_api_key, crud_managed_agent_credential
    from tests.endpoints.test_agent_page_activity import _agent

    private = client.post(ROOT, json=_payload(client, draft)).json()
    agent, _ = _agent(db_session, test_user, owner=test_user.id)
    key, _ = crud_api_key.issue(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            user_id=test_user.id,
            name="Sample",
            scopes=["mcp:read", "mcp:write"],
            context_data={
                "managed_agent_id": str(agent.id),
                "credential_kind": "managed_agent_durable",
            },
        ),
        key_value=uuid4().hex,
    )
    credential = crud_managed_agent_credential.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        api_key_id=key.id,
        created_by_user_id=test_user.id,
        name="Sample",
        scopes=key.scopes,
    )
    blocked = tool_sets.save(
        db_session,
        test_user.account_id,
        test_user.id,
        None,
        name="No access",
        slug="blocked",
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )
    path = f"/api/v1/agents/{agent.id}/access"
    saved = client.get(path).json()
    assert saved["credentials"][0]["tool_set_id"] is None
    proposal = dict(
        credential_id=str(credential.id),
        revision=saved["revision"],
        tool_ids=draft["reads"],
        endpoint_tool_set_id=str(blocked.id),
    )
    row = client.post(path + "/preview", json=proposal).json()["samples"][0]
    assert row["before"]["outcome"] == "allowed"
    assert row["preview"]["outcome"] == "blocked"
    assert (
        client.post(
            path + "/preview",
            json=dict(proposal, endpoint_tool_set_id=private["tool_set_id"]),
        ).status_code
        == 404
    )
    with pytest.raises(LookupError):
        tool_sets.resolve(
            db_session,
            test_user.account_id,
            None,
            private["endpoint"].split("/")[-1],
            agent_id=agent.id,
        )
    assert (
        client.post(
            path + "/preview", json=dict(proposal, key_tool_set_id=str(blocked.id))
        ).status_code
        == 422
    )
    assert client.get(path).json() == saved


def test_session_paging(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Page five summaries and recheck the newest target outside the current filter."""
    from datetime import UTC, datetime, timedelta
    from tests.endpoints.agent_control_support import (
        _mark_agent_control_configured,
    )
    from tests.endpoints.test_agent_sessions import _session
    from tests.endpoints.test_agent_page_activity import _agent
    from preloop.api.endpoints import console_rules

    agent, latest = _agent(db_session, test_user, owner=test_user.id)
    agent.agent_kind = "openclaw"
    latest.control_owned = True
    _mark_agent_control_configured(db_session, test_user, agent)
    now = datetime.now(UTC)
    for index in range(6):
        prior = _session(
            db_session,
            test_user,
            ago=timedelta(days=index + 1),
            prompt=None,
            runtime_principal_type="managed_agent",
            runtime_principal_id=str(agent.id),
        )
        prior.ended_at = prior.last_activity_at
    for status in ("pending_approval", "succeeded"):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=test_user.account_id,
                runtime_session_id=latest.id,
                activity_type="tool_call",
                tool_name="lookup",
                status=status,
                metadata_={"correlation_id": "test-call"},
                timestamp=now - timedelta(seconds=10),
            )
        )
    db_session.add(
        models.ApiUsage(
            account_id=test_user.account_id,
            runtime_session_id=latest.id,
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            estimated_cost=0.25,
            model_alias="example",
            timestamp=now - timedelta(seconds=10),
        )
    )
    db_session.commit()
    path = f"/api/v1/agents/{agent.id}/activity"
    page = client.get(path + "/sessions").json()
    assert page["total"] == 7 and len(page["items"]) == 5
    assert page["newest_target"] == str(latest.id)
    row = page["items"][0]
    assert row["tool_calls"] == 1 and row["tool_names"] == ["lookup"]
    assert row["estimated_cost"] == 0.25
    totals = client.get(path).json()["totals"]
    assert totals["estimated_cost"] == 0.25 and totals["tool_calls"] == 1
    rest = client.get(path + "/sessions", params={"cursor": page["next_cursor"]}).json()
    assert len(rest["items"]) == 2 and not rest["next_cursor"]
    assert len({r["id"] for r in page["items"] + rest["items"]}) == 7
    ended = client.get(path + "/sessions?state=ended").json()
    assert ended["total"] == 6 and ended["newest_target"] == str(latest.id)
    assert (
        client.get(
            path + "/sessions", params={"cursor": page["next_cursor"], "state": "ended"}
        ).status_code
        == 422
    )
    original = console_rules.may
    monkeypatch.setattr(
        console_rules,
        "may",
        lambda db, user, grant: (
            grant not in {"control_managed_agent", "view_cost"}
            and original(db, user, grant)
        ),
    )
    read_only = client.get(path + "/sessions").json()
    assert read_only["newest_target"] is None
    assert read_only["items"][0]["estimated_cost"] is None

    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": False},
    )
    assert client.get(path + "/sessions").status_code == 404
    assert client.get(path + "?count_only=true").status_code == 404
    classic = client.get(path).json()["totals"]
    assert classic["tool_calls"] == 2
    assert classic["estimated_cost"] is None


def test_case_filter_count_and_refresh(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Scope case counts before paging and keep correlation evidence distinct."""
    from preloop.models.crud import crud_audit_log, crud_managed_agent
    from tests.endpoints.test_agent_page_activity import _case

    issued = client.post(ROOT, json=_payload(client, draft)).json()
    agent = crud_managed_agent.get_for_account(
        db_session, account_id=str(test_user.account_id), agent_id=issued["agent_id"]
    )
    assert agent
    path = f"/api/v1/agents/{agent.id}/activity"
    _case(db_session, test_user, agent, status="pending", ago_minutes=10)
    event = _case(db_session, test_user, agent, status="declined", ago_minutes=5)
    event.api_key_id = UUID(issued["api_key_id"])
    event.correlation_id = str(uuid4())
    crud_audit_log.log_action(
        db_session,
        account_id=test_user.account_id,
        action="tool_call",
        resource_type="tool",
        resource_id="pay_lookup",
        status="declined",
        details=dict(
            runtime_principal_type="managed_agent",
            runtime_principal_id=issued["agent_id"],
            api_key_id=issued["api_key_id"],
            correlation_id=event.correlation_id,
        ),
    )
    db_session.commit()
    params = dict(credential_id=issued["credential_id"])
    count = client.get(path, params=dict(params, count_only=True)).json()
    assert count["case_count"] == 1 and not count["cases"]
    assert count["totals"]["denied"] == 1 and count["totals"]["held"] == 2
    assert (
        client.get(
            path, params=dict(params, case_status="pending", count_only=True)
        ).json()["case_count"]
        == 0
    )
    assert client.get(path, params=params).json()["cases"][0]["id"] == str(event.id)
    assert not client.get(path, params=dict(credential_id=str(uuid4()))).json()["cases"]
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": False},
    )
    assert client.get(path, params=params).status_code == 404
    assert client.get(path + "/sessions").status_code == 404
    assert len(client.get(path).json()["cases"]) == 2
    assert client.get(ROOT + "/" + draft["operation_id"]).status_code == 404


def test_hidden_server_and_inactive_owner(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recheck visibility and membership after the picker has loaded."""
    from tests.endpoints.test_session_saved_search_api import _colleague
    from preloop.plugins import account_hooks

    other = _colleague(db_session, test_user.account_id)
    db_session.commit()
    proposal = dict(draft, owner_user_id=str(other.id))
    payload = _payload(client, proposal)
    other.is_active = False
    db_session.commit()
    assert client.post(ROOT, json=payload).status_code == 404
    initial = _payload(client, draft)
    real = account_hooks.filter_viewable
    monkeypatch.setattr(
        account_hooks,
        "filter_viewable",
        lambda db, user, kind, rows: (
            []
            if kind == account_hooks.VISIBLE_MCP_SERVER
            else real(db, user, kind, rows)
        ),
    )
    assert client.post(ROOT, json=initial).status_code == 404
    assert client.get(ROOT + "/" + draft["operation_id"]).status_code == 404


def _arrival_event(
    db: Session,
    user: models.User,
    receipt: dict[str, Any],
    *,
    status: str = "executed",
    tool: str = "lookup",
    when: Any = None,
    **values: Any,
) -> Any:
    """Record one governed tool call as the gateway does, with synthetic ids."""
    from preloop.models.crud import crud_audit_log

    details = dict(
        runtime_principal_type="managed_agent",
        runtime_principal_id=receipt["agent_id"],
        api_key_id=receipt["api_key_id"],
        arguments={"secret": "synthetic-argument"},
        result={"rows": ["synthetic-result"]},
    )
    details.update(values)
    row = crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        action="tool_call",
        resource_type="tool",
        resource_id=tool,
        status=status,
        details=details,
    )
    if when is not None:
        row.timestamp = when
        db.flush()
    return row


def test_stable_endpoint_before_creation(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
) -> None:
    """Review shows the address the agent will have; creation keeps it."""
    import re

    from preloop.api.endpoints import agent_access as api

    first = client.post(ROOT + "/preview", json=draft).json()["endpoint"]
    assert re.fullmatch(r"/mcp/v1/sets/agent-[0-9a-f]{32}", first)
    assert client.post(ROOT + "/preview", json=draft).json()["endpoint"] == first
    other = dict(draft, operation_id=str(uuid4()))
    assert client.post(ROOT + "/preview", json=other).json()["endpoint"] != first
    created = client.post(ROOT, json=_payload(client, draft)).json()
    assert created["endpoint"] == first
    # Not computable from what another person can see: the account, the
    # person and the operation id alone do not give the address.
    from preloop.models.crud.access_request import digest

    plain = digest(test_user.account_id, test_user.person_id, draft["operation_id"])
    assert first != f"/mcp/v1/sets/agent-{plain[:32]}"
    peer = models.User(id=uuid4(), account_id=test_user.account_id, person_id=uuid4())
    assert api.endpoint_slug(peer, UUID(draft["operation_id"])) not in first


def test_previewed_address_answers_nothing_before_creation(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No tools at the previewed address, even with another agent's valid key."""
    from preloop.api.auth.jwt import _authenticate_with_api_key
    from preloop.models.crud import crud_api_key
    from preloop.services import dynamic_fastmcp as gateway
    from preloop.services.mcp_http import PreloopBearerAuthBackend

    endpoint = client.post(ROOT + "/preview", json=draft).json()["endpoint"]
    slug = endpoint.rsplit("/", 1)[-1]
    with pytest.raises(LookupError):
        tool_sets.resolve(db_session, test_user.account_id, None, slug)
    # Another agent exists with its own valid key.
    other = dict(draft, operation_id=str(uuid4()), display_name="Other agent")
    created = client.post(ROOT, json=_payload(client, other)).json()
    assert created["endpoint"] != endpoint
    key = crud_api_key.get(db_session, id=created["api_key_id"])
    assert key
    principal = _authenticate_with_api_key(
        db_session, key, allow_managed_agent=True, allow_tool_set_key=True
    )
    identity = PreloopBearerAuthBackend._build_auth_result(uuid4().hex, principal, key)
    assert identity

    def surface(at: str) -> Any:
        with monkeypatch.context() as scoped:
            scoped.setattr(gateway, "get_db", lambda: iter([db_session]))
            scoped.setattr(db_session, "close", lambda: None)
            try:
                context = gateway.create_user_context_from_scope(
                    {"user": identity[1], "preloop.tool_set_slug": at}
                )
            except Exception:
                return None
        return context.tool_surface if context else None

    def tools(at: str) -> bool:
        found = surface(at)
        return bool(found and found.enabled and found.members)

    # The other agent's key opens its own address and not the previewed one,
    # which yields no surface or an empty, disabled one: no tools.
    assert tools(created["endpoint"].rsplit("/", 1)[-1])
    assert not tools(slug)


def test_existing_agents_keep_their_slugs(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The receipt reads the stored slug; nothing recomputes an existing one."""
    from preloop.api.endpoints import agent_access as api

    created = client.post(ROOT, json=_payload(client, draft)).json()
    selected = db_session.get(models.ToolSet, UUID(created["tool_set_id"]))
    assert selected and created["endpoint"] == f"/mcp/v1/sets/{selected.slug}"

    def refuse(*_: Any) -> str:
        raise AssertionError("an existing agent's slug was recomputed")

    monkeypatch.setattr(api, "endpoint_slug", refuse)
    again = client.get(ROOT + "/" + draft["operation_id"]).json()
    assert again["endpoint"] == created["endpoint"]


def test_connected_and_arrivals(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key's use and each call show while waiting; only a read completes."""
    from datetime import UTC, datetime, timedelta

    from preloop.models.crud import agent_access as store
    from preloop.models.crud import crud_api_key, managed_agent_auth

    path = ROOT + "/" + draft["operation_id"]
    created = client.post(ROOT, json=_payload(client, draft)).json()
    created.pop("token")
    waiting = client.get(path).json()
    assert waiting["state"] == "waiting"
    assert waiting["agent_name"] == draft["display_name"]
    assert "connected_at" not in waiting and "arrivals" not in waiting
    # The key authenticates once: Connected. The tool endpoint path is below.
    assert managed_agent_auth.authenticate(
        db_session,
        account_id=test_user.account_id,
        key_id=UUID(created["api_key_id"]),
        agent_id=created["agent_id"],
        touch=True,
    )
    db_session.flush()
    connected = client.get(path).json()
    assert connected["state"] == "waiting" and connected["connected_at"]
    # A held write: one arrival, still waiting.
    held = _arrival_event(db_session, test_user, created, status="pending_approval")
    data = client.get(path).json()
    assert data["state"] == "waiting"
    assert data["arrivals"] == [
        {
            "case_id": str(held.id),
            "tool_name": "lookup",
            "at": data["arrivals"][0]["at"],
            "result": "held",
        }
    ]
    # Refused and failed calls arrive and do not complete setup; no
    # arrival carries arguments or results.
    for status, result in (
        ("declined", "refused"),
        ("failed", "failed"),
        ("upstream_error", "failed"),
        ("cancelled", "failed"),
    ):
        _arrival_event(db_session, test_user, created, status=status)
        data = client.get(path).json()
        assert data["state"] == "waiting"
        assert data["arrivals"][0]["result"] == result
    assert len(data["arrivals"]) == 5
    assert all(
        set(item) == {"case_id", "tool_name", "at", "result"}
        for item in data["arrivals"]
    )
    assert "synthetic" not in str(data)
    stamps = [item["at"] for item in data["arrivals"]]
    assert stamps == sorted(stamps, reverse=True)
    # Another agent, another key of this agent and previews never appear;
    # nor calls older than an hour or from before the key was issued.
    before = {item["case_id"] for item in data["arrivals"]}
    _arrival_event(db_session, test_user, created, runtime_principal_id=str(uuid4()))
    _arrival_event(db_session, test_user, created, api_key_id=str(uuid4()))
    _arrival_event(db_session, test_user, created, preview=True)
    _arrival_event(
        db_session,
        test_user,
        created,
        when=datetime.now(UTC) + timedelta(seconds=5) - timedelta(hours=2),
    )
    assert {item["case_id"] for item in client.get(path).json()["arrivals"]} == before
    row = store.receipt(db_session, test_user, UUID(draft["operation_id"]))
    assert row and row.issued_at
    key = crud_api_key.get(db_session, id=created["api_key_id"])
    assert key
    early = row.issued_at - timedelta(seconds=1)
    _arrival_event(db_session, test_user, created, when=early)
    assert store.arrivals(db_session, row, key)[-1]["at"] > store._utc(early)
    # A read that runs verifies, as today; arrivals are then not read.
    _arrival_event(db_session, test_user, created, tool="pay_lookup")
    read_names = (row.selection or {}).get("read_names", [])
    _arrival_event(db_session, test_user, created, tool=read_names[0])
    calls: list[Any] = []
    monkeypatch.setattr(store, "arrivals", lambda *a, **k: calls.append(a) or [])
    verified = client.get(path).json()
    assert verified["state"] == "verified" and verified["first_use"]
    assert "arrivals" not in verified and "connected_at" not in verified
    assert calls == []


@pytest.mark.asyncio
async def test_listing_tools_with_the_key_shows_connected(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool endpoint's own authentication is what marks the key used.

    It authenticates on a session it closes without committing, so the use
    must be recorded on its own. Repeated requests within a minute write once.
    """
    from types import SimpleNamespace

    from preloop.models.crud import crud_api_key
    from preloop.services import mcp_client_usage, mcp_http

    bind = db_session.get_bind()

    def separate() -> Session:
        return Session(bind=bind, join_transaction_mode="create_savepoint")

    monkeypatch.setattr(mcp_http, "get_db", lambda: iter([separate()]))
    monkeypatch.setattr(mcp_client_usage, "get_session_factory", lambda: separate)
    path = ROOT + "/" + draft["operation_id"]
    created = client.post(ROOT, json=_payload(client, draft)).json()
    token = created.pop("token")
    assert "connected_at" not in client.get(path).json()

    async def list_tools() -> Any:
        monkeypatch.setattr(mcp_http, "get_db", lambda: iter([separate()]))
        return await mcp_http.PreloopBearerAuthBackend().authenticate(
            SimpleNamespace(
                headers={"authorization": f"Bearer {token}"}, scope={"type": "http"}
            )
        )

    assert await list_tools()
    db_session.expire_all()
    first = client.get(path).json()["connected_at"]
    assert first
    assert await list_tools()
    db_session.expire_all()
    assert client.get(path).json()["connected_at"] == first
    key = crud_api_key.get(db_session, id=created["api_key_id"])
    assert key and key.last_used_at


@pytest.mark.asyncio
async def test_other_keys_are_not_marked_by_the_tool_endpoint(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a key made by this setup records a connection on authentication."""
    from types import SimpleNamespace

    from preloop.models.crud import crud_api_key
    from preloop.services import mcp_client_usage, mcp_http

    recorded: list[tuple[str, str]] = []
    monkeypatch.setattr(
        mcp_client_usage,
        "record_agent_connection",
        lambda *args: recorded.append(args),
    )
    key, secret = crud_api_key.create_runtime_key(
        db_session,
        name="Personal key",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=["mcp:read", "mcp:write"],
    )
    db_session.flush()
    bind = db_session.get_bind()
    monkeypatch.setattr(
        mcp_http,
        "get_db",
        lambda: iter([Session(bind=bind, join_transaction_mode="create_savepoint")]),
    )
    await mcp_http.PreloopBearerAuthBackend().authenticate(
        SimpleNamespace(
            headers={"authorization": f"Bearer {secret}"}, scope={"type": "http"}
        )
    )
    assert recorded == []


def test_treat_as_read_is_an_exact_allowed_server_tool() -> None:
    """The choice names one tool of one server and never softens a refusal."""
    from pydantic import ValidationError

    from preloop.api.endpoints.tool_sets import SetRule
    from preloop.services.policy.schema import PolicySetRule

    chosen = dict(tool_name="lookup", preset="treat_as_read")
    for model, target in (
        (SetRule, {"mcp_server_id": uuid4()}),
        (PolicySetRule, {"server": "Payments"}),
    ):
        assert model(**chosen, **target, decision="allow").preset == "treat_as_read"
        for decision in ("deny", "require_approval"):
            with pytest.raises(ValidationError):
                model(**chosen, **target, decision=decision)


def test_agent_page_shows_the_tool_endpoint(
    client: TestClient,
    draft: dict[str, Any],
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finish setup needs the tool address, never the key, on the agent page."""
    from preloop.api.endpoints import account as page
    from preloop.models.crud import managed_agent_auth

    created = client.post(ROOT, json=_payload(client, draft)).json()
    token = created.pop("token")
    path = f"/api/v1/agents/{created['agent_id']}?include=&lightweight=true"

    def read() -> Any:
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert token not in response.text
        return response.json().get("tool_setup")

    assert read() == {
        "endpoint": created["endpoint"],
        "last_used_at": None,
        "operation_id": draft["operation_id"],
    }
    # A tab's own read does not repeat it.
    tab = client.get(path.replace("include=", "include=activity")).json()
    assert "tool_setup" not in tab
    assert managed_agent_auth.authenticate(
        db_session,
        account_id=test_user.account_id,
        key_id=UUID(created["api_key_id"]),
        agent_id=created["agent_id"],
        touch=True,
    )
    db_session.flush()
    assert read()["last_used_at"]
    # Another person never gets the id that reopens the setup.
    row = db_session.query(models.AgentAccess).filter_by(
        agent_id=UUID(created["agent_id"])
    )
    row.update({"user_id": uuid4()})
    assert read()["operation_id"] is None
    # An agent that moved to other tools has no address to repeat.
    agent = db_session.get(models.ManagedAgent, UUID(created["agent_id"]))
    assert agent
    kept, agent.tool_set_id = agent.tool_set_id, None
    db_session.flush()
    assert read()["endpoint"] is None
    agent.tool_set_id = kept
    # Someone who may only look at the agent gets nothing.
    agent.owner_user_id = None
    db_session.flush()
    monkeypatch.setattr(page, "can_manage_any_agent", lambda *_: False)
    assert read() is None


def test_agent_page_has_no_tool_setup_for_other_agents(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An agent registered for the model gateway keeps its own instructions."""
    from preloop.models.crud import crud_managed_agent

    agent = crud_managed_agent.create_custom_agent(
        db_session,
        account_id=test_user.account_id,
        display_name="Gateway agent",
        owner_user_id=test_user.id,
    )
    data = client.get(f"/api/v1/agents/{agent.id}?include=&lightweight=true").json()
    assert data["agent"]["id"] == str(agent.id)
    assert "tool_setup" not in data
