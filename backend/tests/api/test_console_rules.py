"""Reviewed rule changes exercise the real evaluator without dispatch."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_preference,
    console_rules,
    crud_account,
    crud_permission,
    crud_role,
    crud_tool_configuration,
    crud_user_role,
)
from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
from preloop.plugins import account_hooks
from preloop.utils import permissions
from tests.api.console_inbox_support import page, person, request, workflow
from tests.api.test_effective_access import _agent, _counts, _server
from tests.api.test_tool_inventory import seed

ROOT = "/api/v1/console/rules"


@pytest.fixture
def editor(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """Enable the new frame for this membership only."""
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    return client


def _grant(
    db: Session, user: models.User, *names: str, foreign: bool = False
) -> models.Role:
    """Assign a synthetic role using the same catalogue as the application."""
    account_id = user.account_id
    if foreign:
        account_id = crud_account.create(
            db, obj_in={"organization_name": "Other account"}
        ).id
    role = crud_role.create(db, obj_in={"name": str(uuid4()), "account_id": account_id})
    for name in names:
        grant = crud_permission.get_by_name(db, name=name)
        assert grant and grant.is_active, name
        crud_role.assign_permission(db, role_id=role.id, permission_id=grant.id)
    crud_user_role.assign_role(db, user_id=user.id, role_id=role.id)
    return role


@pytest.fixture
def restricted(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise local grants without the implicit system owner or OSS bypass."""
    owner = crud_role.get_by_name(db_session, name="owner")
    assert owner and crud_user_role.remove_role(
        db_session, user_id=test_user.id, role_id=owner.id
    )
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)


@pytest.fixture
def veto(db_session: Session, test_user: models.User) -> Iterator[set[str]]:
    """Install a revocable account veto through the real authorization hook."""
    denied: set[str] = set()

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action in denied:
            assert ctx.account_id == test_user.account_id and ctx.db is db_session
            assert ctx.user.id == test_user.id
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorize)
    try:
        yield denied
    finally:
        account_hooks.register_authorizer(previous)


@contextmanager
def _no_writes(db: Session) -> Iterator[None]:
    """Fail if a denied request reaches any write, dispatch or invalidation."""
    before = _counts(db)
    with ExitStack() as stack:
        spies = [
            stack.enter_context(patch(target))
            for target in (
                "preloop.models.crud.access_request._notify",
                "preloop.models.crud.console_rules.stage_rule",
                "preloop.models.crud.console_rules.replace_bindings",
                "preloop.api.endpoints.console_rules.set_subject_governance",
                "preloop.api.endpoints.console_rules.set_account_governance_defaults",
                "preloop.services.native_shell_preset.install_destructive_shell_rules",
                "preloop.api.endpoints.console_rules.crud_approval_workflow.remove",
                "preloop.api.endpoints.console_rules.log_config_change",
                "preloop.api.endpoints.console_rules.invalidate_account_governance_cache",
                "preloop.services.mcp_client_pool.MCPClient.call_tool",
            )
        ]
        spies.append(stack.enter_context(patch.object(db, "commit")))
        yield
        for spy in spies:
            spy.assert_not_called()
    assert _counts(db) == before


@pytest.mark.parametrize("lost", ["manage_tools", "manage_policies", "view_approvals"])
def test_direct_rule_authority(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
    restricted: None,
    veto: set[str],
    lost: str,
) -> None:
    """Split grants combine locally. Foreign grants and old reviews cannot help."""
    db = db_session
    server = _server(db, test_user.account_id)
    grants = {"manage_tools", "manage_policies", "view_approvals"}
    _grant(db, test_user, *(grants - {lost}), "view_tools", "view_policies")
    _grant(db, test_user, lost, foreign=True)

    def effective() -> set[str]:
        return crud_role.get_effective_permissions(
            db, user_id=test_user.id, account_id=test_user.account_id
        )

    assert effective() & grants == grants - {lost}
    data = {"action": "deny", "ids": [f"{server.id}/lookup"]}
    with _no_writes(db):
        assert editor.get(ROOT + "/index").status_code == 200
        assert editor.post(ROOT + "/review", json=data).status_code == 403
    local = _grant(db, test_user, lost)
    assert grants <= effective()
    review = editor.post(ROOT + "/review", json=data)
    assert review.status_code == 200, review.text
    confirmed = dict(data, revision=review.json()["revision"])
    veto.add(lost)
    with _no_writes(db):
        assert editor.post(ROOT + "/review?count=true", json=data).status_code == 403
        assert editor.post(ROOT + "/apply", json=confirmed).status_code == 403
    veto.clear()
    assert crud_user_role.remove_role(db, user_id=test_user.id, role_id=local.id)
    assert lost not in effective()
    with _no_writes(db):
        assert editor.post(ROOT + "/apply", json=confirmed).status_code == 403
        assert editor.get(ROOT + "/index?count=true").json()["total"] == 0
    crud_user_role.assign_role(db, user_id=test_user.id, role_id=local.id)
    assert editor.post(ROOT + "/apply", json=confirmed).status_code == 200
    if lost == "manage_policies":
        veto.add(lost)
        with _no_writes(db):
            assert (
                editor.get(
                    ROOT + "/detail", params={"tool": data["ids"][0]}
                ).status_code
                == 200
            )
            assert (
                editor.post(
                    ROOT + "/verify", json=dict(data, sample_id=data["ids"][0])
                ).status_code
                == 200
            )


@pytest.mark.parametrize("lost", ["manage_tools", "manage_policies", "view_approvals"])
def test_override_and_preset_revocation(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
    veto: set[str],
    lost: str,
) -> None:
    """No direct native install or agent exception under a current veto."""
    flow = workflow(db_session, test_user, users=[test_user.id])
    agent = _agent(db_session, test_user.account_id, test_user.id)
    db_session.commit()
    preset = {"mode": "preset", "workflow_id": str(flow.id)}
    override = dict(
        ids=["agent/Bash"], action="deny", agent_id=str(agent.id), agent_only=True
    )
    checks = [
        ("/native", "/native", preset),
        ("/review", "/apply", override),
    ]
    reviewed = [
        editor.post(ROOT + preview, json=body).json()["revision"]
        for preview, _, body in checks
    ]
    veto.add(lost)
    with _no_writes(db_session):
        for (preview, save, body), revision in zip(checks, reviewed, strict=True):
            assert editor.post(ROOT + preview, json=body).status_code == 403
            assert (
                editor.post(ROOT + save, json=dict(body, revision=revision)).status_code
                == 403
            )


@pytest.mark.parametrize(
    "lost", ["manage_policies", "manage_tools", "manage_own_agents"]
)
def test_case_suggestion_authority(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
    veto: set[str],
    lost: str,
) -> None:
    """A routed approval can still suggest a hold after losing direct access."""
    server = _server(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    case = request(
        db_session,
        test_user,
        flow,
        status="approved",
        managed_agent_id=agent.id,
        tool_name="pay_refund",
        server_name=server.name,
    )
    db_session.commit()
    path = ROOT + "/case/" + str(case.id)
    detail = f"/api/v1/cases/approval/{case.id}"
    assert editor.get(path).json()["can_save"] is True
    assert editor.get(detail).json()["rule_draft"]["propose_only"] is False
    change = dict(
        ids=[f"{server.id}/refund"],
        action="deny",
        case_id=str(case.id),
        agent_only=True,
        agent_id=str(agent.id),
    )
    revision = editor.post(ROOT + "/review", json=change).json()["revision"]
    veto.add(lost)
    with _no_writes(db_session):
        source = editor.get(path).json()
        assert source["can_save"] is False and source["can_propose"] is True
        draft = editor.get(detail).json()["rule_draft"]
        assert draft["propose_only"] and not draft["fields"]
        assert editor.post(ROOT + "/review", json=change).status_code == 403
        assert (
            editor.post(
                ROOT + "/apply", json=dict(change, revision=revision)
            ).status_code
            == 403
        )
    assert editor.post(path + "/proposal").json()["state"] == "proposed"
    assert case.status == "approved"
    veto.add("decide_approvals")
    with _no_writes(db_session):
        if lost == "manage_tools":
            assert editor.get(path).status_code == 403
        else:
            assert editor.get(path).json()["can_propose"] is False
        assert editor.get(detail).json()["rule_draft"] is None
        assert editor.post(path + "/proposal").status_code == 403


def test_tool_default_and_policy_only(
    editor: TestClient, db_session: Session, test_user: models.User, veto: set[str]
) -> None:
    """Changing the default or deleting an unused workflow creates no tool rule."""
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    veto.add("manage_tools")
    data = dict(mode="enforce", workflow_id=str(flow.id))
    revision = editor.post(ROOT + "/native", json=data).json()["revision"]
    assert editor.post(ROOT + "/native", json=dict(data, revision=revision)).json()[
        "saved"
    ]
    other = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    veto.add("manage_policies")
    row = editor.get(ROOT + "/directory?kind=workflows&scope=" + str(other.id)).json()[
        "items"
    ][0]
    assert editor.post(
        ROOT + f"/workflows/{other.id}/remove", json={"revision": row["revision"]}
    ).json()["deleted"]


def test_override_scope_and_foreign_target(
    editor: TestClient, db_session: Session, test_user: models.User, veto: set[str]
) -> None:
    """Full rule authority cannot substitute for agent scope or cross accounts."""
    db = db_session
    agent = _agent(db, test_user.account_id, test_user.id)
    foreign = crud_account.create(db, obj_in={"organization_name": "Separate account"})
    server = _server(db, foreign.id)
    draft = dict(
        ids=["agent/Bash"], action="deny", agent_id=str(agent.id), agent_only=True
    )
    revision = editor.post(ROOT + "/review", json=draft).json()["revision"]
    veto.add("manage_own_agents")
    with _no_writes(db):
        assert editor.post(ROOT + "/review", json=draft).status_code == 403
        assert (
            editor.post(
                ROOT + "/apply", json=dict(draft, revision=revision)
            ).status_code
            == 403
        )
        target = dict(ids=[f"{server.id}/lookup"], action="deny")
        assert editor.post(ROOT + "/review", json=target).status_code == 409
        assert (
            editor.post(
                ROOT + "/apply", json=dict(target, revision=revision)
            ).status_code
            == 409
        )


@pytest.mark.parametrize("bound", [False, True])
def test_replacing_default_with_or_without_tool_bindings(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
    veto: set[str],
    bound: bool,
) -> None:
    """Only an actual tool binding requires policy rights in addition to tools."""
    db = db_session
    old = workflow(db, test_user, users=[test_user.id])
    old.is_default = True
    new = workflow(db, test_user, users=[test_user.id])
    db.commit()
    if bound:
        crud_tool_configuration.create(
            db,
            config_in=ToolConfigurationCreate(
                account_id=str(test_user.account_id),
                tool_name="get_issue",
                approval_workflow_id=old.id,
            ),
        )
    veto.add("manage_policies")
    row = editor.get(ROOT + "/directory?kind=workflows&scope=" + str(old.id)).json()[
        "items"
    ][0]
    assert row["requires_replacement"] and row["used"] == 0
    assert row["can_remove"] is not bound
    path = ROOT + f"/workflows/{old.id}/remove"
    data = {"replacement": str(new.id), "revision": row["revision"]}
    if bound:
        with _no_writes(db):
            assert editor.post(path, json=data).status_code == 403
        veto.clear()
    with patch(
        "preloop.models.crud.console_rules.replace_bindings",
        wraps=console_rules.replace_bindings,
    ) as replace:
        assert editor.post(path, json=data).status_code == 200
        assert replace.called is bound
    if bound:
        configs, _ = console_rules.configuration_rows(db, test_user.account_id)
        assert [c.approval_workflow_id for c in configs] == [new.id]


def test_switch(client: TestClient) -> None:
    """No new reads or writes on a classic session."""
    assert client.get(ROOT + "/index").status_code == 404
    assert client.post(ROOT + "/native", json={"mode": "off"}).status_code == 404


def test_review_and_order(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Review GBP minor units, errors, route, order and atomic confirmation."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    agent = _agent(db_session, test_user.account_id, test_user.id)
    data = dict(
        ids=[f"{server.id}/refund"],
        agent_id=str(agent.id),
        action="require_approval",
        workflow_id=str(flow.id),
        description="Review refunds",
        condition_expression='args.currency == "gbp" && args.amount > 10000',
        samples=[{"amount": v, "currency": "gbp"} for v in (9999, 10000, 10001)]
        + [{"amount": 10001, "currency": "eur"}, {"amount": 10001}],
    )
    before = _counts(db_session)
    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as upstream:
        read = editor.post(ROOT + "/review", json=data)
        assert read.status_code == 200, read.text
        check = read.json()
        assert _counts(db_session) == before
        assert [row["proposed"]["outcome"] for row in check["comparison"]] == [
            "allowed",
            "allowed",
            "approval_required",
            "allowed",
            "indeterminate",
        ]
        route = check["comparison"][2]["proposed"]["workflow"]
        assert route["id"] == str(flow.id) and route["unanswered"] == "Refuse"
        assert editor.post(ROOT + "/apply", json=data).status_code == 422
        result = editor.post(
            ROOT + "/apply", json={**data, "revision": check["revision"]}
        )
        assert result.status_code == 200, result.text
        actual = editor.post(
            ROOT + "/verify", json=dict(data, sample_id=check["sample_id"])
        ).json()
        assert [r["outcome"] for r in actual["results"]] == [
            pair["proposed"]["outcome"] for pair in check["comparison"]
        ]
        read = editor.post(
            ROOT + "/review", json={**data, "action": "deny", "workflow_id": None}
        )
        assert (
            read.json()["comparison"][2]["proposed"]["outcome"] == "approval_required"
        )
        first = editor.post(
            ROOT + "/review",
            json={**data, "position": 0, "action": "deny", "workflow_id": None},
        )
        assert first.json()["comparison"][2]["proposed"]["outcome"] == "blocked"
        upstream.assert_not_called()


def test_a_rule_behind_an_every_call_rule_never_applies(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Review names the rule that answers first, and first place fixes it."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    base = dict(ids=[f"{server.id}/refund"], samples=[{}])

    def review(**change: Any) -> dict[str, Any]:
        read = editor.post(ROOT + "/review", json={**base, **change})
        assert read.status_code == 200, read.text
        return read.json()

    def save(**change: Any) -> str:
        checked = review(**change)
        done = editor.post(
            ROOT + "/apply",
            json={**base, **change, "revision": checked["revision"]},
        )
        assert done.status_code == 200, done.text
        return done.json()["ids"][0]

    allow = dict(action="allow", description="Allow every refund")
    assert review(**allow)["never_applies"] is None
    old = save(**allow)
    hold = dict(
        action="require_approval",
        workflow_id=str(flow.id),
        description="Hold every refund",
    )
    behind = review(**hold)
    assert behind["never_applies"] == {
        "rule": {"id": old, "description": "Allow every refund", "action": "allow"},
        "tool": "pay_refund",
        "tool_id": f"{server.id}/refund",
        "tools": 1,
        "of": 1,
    }
    assert behind["silences"] == []
    assert behind["comparison"][0]["proposed"]["rule_id"] == old
    first = review(**hold, position=0)
    assert first["never_applies"] is None
    assert [row["id"] for row in first["silences"]] == [old]
    # A narrower rule in front leaves the one behind it something to answer.
    narrow = review(**{**hold, "condition_expression": "args.amount > 5"}, position=0)
    assert narrow["never_applies"] is None
    assert narrow["silences"] == []

    new = save(**hold)
    rows = {r["id"]: r for r in editor.get(ROOT + "/index").json()["items"]}
    assert (rows[new]["effect"], rows[new]["effect_reason"]) == (
        "none",
        "earlier_rule",
    )
    assert rows[old]["effect"] == "allowed"
    assert "answered_first" not in rows[new]
    # Off or removed, the first rule answers nothing.
    save(**allow, rule_id=old, is_enabled=False)
    assert review(**hold, rule_id=new)["never_applies"] is None
    rows = {r["id"]: r for r in editor.get(ROOT + "/index").json()["items"]}
    assert rows[new]["effect"] == "held"


def test_a_callers_own_rule_is_checked_against_its_own_order(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """General rules come after a caller's rules, so they never silence one."""
    server = _server(db_session, test_user.account_id)
    db_session.commit()
    base: dict[str, Any] = dict(ids=[f"{server.id}/refund"], samples=[{}])
    mine = dict(member_only=True, member_id=str(test_user.id))

    def save(**change: Any) -> dict[str, Any]:
        read = editor.post(ROOT + "/review", json={**base, **change})
        assert read.status_code == 200, read.text
        done = editor.post(
            ROOT + "/apply",
            json={**base, **change, "revision": read.json()["revision"]},
        )
        assert done.status_code == 200, done.text
        return read.json()

    save(action="allow", description="Everybody")
    assert save(action="allow", description="Mine", **mine)["never_applies"] is None
    narrow = save(
        action="deny",
        description="Large",
        condition_expression="args.amount > 5",
        **mine,
    )
    assert narrow["never_applies"]["rule"]["description"] == "Mine"


def test_class_and_cursor(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A later discovery invalidates the entire review. Ties page by id."""
    for i in range(2):
        seed(db_session, test_user, i, 26)
    data: dict[str, Any] = {
        "action": "deny",
        "pattern": "s*_lookup_*",
        "description": "Review inventory",
    }

    def revision() -> str:
        result = editor.post(ROOT + "/review?count=true", json=data)
        assert result.status_code == 200, result.text
        return str(result.json()["revision"])

    old = revision()
    seed(db_session, test_user, 2, 2)
    assert (
        editor.post(ROOT + "/apply", json=dict(data, revision=old)).status_code == 409
    )
    assert editor.get(ROOT + "/index?count=true").json()["total"] == 0
    applied = editor.post(ROOT + "/apply", json=dict(data, revision=revision()))
    assert applied.status_code == 200, applied.text
    rows = editor.get(ROOT + "/index").json()
    assert len(rows["items"]) == 50
    rest = editor.get(ROOT + "/index", params={"cursor": rows["nextCursor"]}).json()
    assert len(rest["items"]) == 4
    assert len({r["id"] for r in rows["items"] + rest["items"]}) == 54
    assert editor.get(ROOT + "/index?count=true&q=s2_").json() == {
        "matched": 2,
        "total": 54,
    }


def test_preview_as_member(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Choose a visible member and recheck membership before applying the rule."""
    from tests.api.access_request_support import member

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    caller = member(db_session, test_user)
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    path = ROOT + "/directory?kind=members"
    assert editor.get(path).json()["items"] == [
        {"id": str(caller.id), "name": caller.username}
    ]
    with patch(
        "preloop.api.endpoints.console_rules.can_view_others_work", return_value=False
    ):
        assert editor.get(path).status_code == 403
    data = dict(
        ids=[f"{server.id}/lookup"],
        member_id=str(caller.id),
        action="require_approval",
        workflow_id=str(flow.id),
        samples=[{}],
    )
    preview = editor.post(ROOT + "/review", json=data).json()
    assert preview["comparison"][0]["proposed"]["outcome"] == "approval_required"
    assert (
        editor.post(
            ROOT + "/review", json=dict(data, agent_id=str(uuid4()))
        ).status_code
        == 422
    )
    caller.is_active = False
    db_session.commit()
    assert (
        editor.post(
            ROOT + "/apply", json=dict(data, revision=preview["revision"])
        ).status_code
        == 404
    )


def test_review_names_the_people_who_can_approve(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A caller may approve their own call from a signed-in session.

    The decision endpoint refuses the credential that made the call, not the
    person, so the review must not call that person ineligible.
    """
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    server = _server(db_session, test_user.account_id)
    own = workflow(db_session, test_user, users=[test_user.id])
    unnamed = workflow(db_session, test_user)
    config = crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(
            account_id=str(test_user.account_id),
            tool_name="pay_lookup",
            tool_source="mcp",
            mcp_server_id=str(server.id),
            upstream_name="lookup",
        ),
    )
    db_session.add(
        models.ToolAccessRule(
            account_id=test_user.account_id,
            tool_configuration_id=config.id,
            action="require_approval",
            condition_type="cel",
            condition_expression="true",
            approval_workflow_id=unnamed.id,
            priority=5,
            is_enabled=True,
        )
    )
    db_session.commit()
    compared = editor.post(
        ROOT + "/review",
        json=dict(
            ids=[f"{server.id}/lookup"],
            action="require_approval",
            workflow_id=str(own.id),
            samples=[{}],
        ),
    ).json()["comparison"][0]
    assert compared["proposed"]["outcome"] == "approval_required"
    # A workflow that names nobody still reaches everyone who can approve.
    assert compared["saved"]["outcome"] == "approval_required"
    assert "Anyone who can approve" in compared["saved"]["reason"]


def test_review_shows_the_condition_without_a_sample(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A rule on the amount is never previewed as an allowed call."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()

    def proposed(target: str, sample: dict[str, Any]) -> dict[str, Any]:
        response = editor.post(
            ROOT + "/review",
            json=dict(
                ids=[target],
                action="require_approval",
                workflow_id=str(flow.id),
                condition_expression="args.amount > 100",
                samples=[sample],
            ),
        )
        assert response.status_code == 200, response.text
        return response.json()["comparison"][0]["proposed"]

    lookup = f"{server.id}/lookup"
    open_call = proposed(lookup, {})
    assert open_call["outcome"] == "approval_required"
    assert open_call["reason"] == "Held when amount > 100, otherwise allowed"
    assert open_call["workflow"]["name"] == flow.name
    # A sample the person typed is still judged by its own values.
    assert proposed(lookup, {"amount": 40})["outcome"] == "allowed"
    assert proposed(lookup, {"amount": 400})["outcome"] == "approval_required"
    # Native tools say the same, although only the device can enforce them.
    assert "Held when amount > 100" in proposed("agent/Bash", {})["reason"]


def test_preset_and_no_route(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An unavailable workflow cannot silently enable approval defaults."""
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    assert (
        editor.post(
            ROOT + "/native", json={"mode": "enforce", "workflow_id": str(uuid4())}
        ).status_code
        == 409
    )
    data: dict[str, Any] = {"mode": "preset", "workflow_id": str(flow.id)}
    preview = editor.post(ROOT + "/native", json=data).json()
    assert {r["state"] for r in preview["items"]} == {"Add"}
    saved = editor.post(
        ROOT + "/native", json=dict(data, revision=preview["revision"])
    ).json()
    assert all(r["id"] and r["state"] == "Unchanged" for r in saved["items"])
    assert editor.post(ROOT + "/native", json=data).json()["items"] == saved["items"]


def test_a_call_that_cannot_seed_a_rule_leads_to_its_tool(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The row, the page and the editor agree, and a blank rule is the way on."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])

    def held(**values: Any) -> models.ApprovalRequest:
        values.setdefault("tool_name", "pay_refund")
        return request(db_session, test_user, flow, server_name=server.name, **values)

    declined = held(status="declined")
    waiting = held()
    late = held(expires_in=timedelta(minutes=-1))
    expired = held(status="expired")
    cancelled = held(status="cancelled")
    db_session.commit()

    rows = {
        item["case_id"]: item["evidence"]["seeds_rule"]
        for state in ("waiting", "decided")
        for item in page(db_session, test_user, state=state)
    }
    for case, seeds in (
        (declined, True),
        (waiting, True),
        (late, False),
        (expired, False),
        (cancelled, False),
    ):
        assert rows.get(str(case.id), seeds) is seeds, case.status
        draft = editor.get(f"/api/v1/cases/approval/{case.id}").json()["rule_draft"]
        assert draft["blank"] is not seeds, case.status
        name = "from_approval" if seeds else "tool_of"
        assert draft["href"] == f"/console/rule-editor?{name}={case.id}"
        reply = editor.get(f"{ROOT}/case/{case.id}")
        assert reply.status_code == (200 if seeds else 404), case.status
        blank = editor.get(f"{ROOT}/detail", params={"tool_of": str(case.id)})
        assert blank.status_code == 200, blank.text
        assert blank.json()["tool"]["name"] == "pay_refund"
        assert "cus_example" not in blank.text

    gone = held(status="expired", tool_name="removed_tool")
    db_session.commit()
    params = {"tool_of": str(gone.id)}
    assert editor.get(f"{ROOT}/detail", params=params).status_code == 409


def test_a_blank_rule_never_opens_somebody_elses_call(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A call routed to others and an unknown id get the same answer."""
    server = _server(db_session, test_user.account_id)
    other = person(db_session, test_user, "somebody-else")
    flow = workflow(db_session, test_user, users=[other.id])
    case = request(
        db_session,
        test_user,
        flow,
        status="expired",
        tool_name="pay_refund",
        server_name=server.name,
    )
    db_session.commit()
    replies = [
        editor.get(f"{ROOT}/detail", params={"tool_of": str(key)})
        for key in (case.id, uuid4())
    ]
    assert [reply.status_code for reply in replies] == [404, 404]
    assert replies[0].json() == replies[1].json()


def test_proposal(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Resolve redacted fields by case, never replay the original request."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    case = request(
        db_session,
        test_user,
        flow,
        status="declined",
        tool_name="pay_refund",
        server_name=server.name,
    )
    expired = request(
        db_session,
        test_user,
        flow,
        status="expired",
        tool_name="pay_refund",
        server_name=server.name,
    )
    db_session.commit()
    path = ROOT + "/case/" + str(case.id)

    def approver(db: Session, user: Any, permission: str) -> bool:
        return permission in ("decide_approvals", "view_approvals")

    with (
        patch("preloop.api.endpoints.console_rules.may", approver),
        patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as call,
    ):
        source = editor.get(path)
        assert source.status_code == 200, source.text
        assert "cus_example" not in source.text and not source.json()["can_save"]
        assert editor.get(ROOT + "/case/" + str(expired.id)).status_code == 404
        assert editor.post(ROOT + "/review", json={"action": "deny"}).status_code == 403
        proposal = editor.post(path + "/proposal").json()
        assert proposal["state"] == "proposed"
        assert editor.post(path + "/proposal").json() == proposal
        assert (
            editor.post(
                ROOT + "/proposal/" + proposal["id"] + "/close?withdraw=true"
            ).json()["state"]
            == "proposal_withdrawn"
        )
        assert case.status == "declined"
        call.assert_not_called()


@pytest.mark.parametrize("seconds", [None, 90])
def test_routing_inherit_or_preserve_legacy(
    editor: TestClient, db_session: Session, test_user: models.User, seconds: int | None
) -> None:
    """The preview and save agree on legacy and inherited windows."""
    route = workflow(db_session, test_user, users=[test_user.id])
    route.timeout_seconds = 90
    db_session.commit()
    data: dict[str, Any] = {
        "workflow_id": str(route.id),
        "settings": {
            "name": "Updated",
            "approval_type": "standard",
            "timeout_seconds": seconds,
        },
    }
    preview = editor.post(ROOT + "/routing", json=data)
    assert preview.status_code == 200, preview.text
    result = editor.post(
        ROOT + "/routing", json=dict(data, revision=preview.json()["revision"])
    )
    assert result.status_code == 200, result.text
    db_session.refresh(route)
    assert route.name == "Updated" and route.timeout_seconds == seconds
    data["settings"]["timeout_seconds"] = 120
    assert editor.post(ROOT + "/routing", json=data).status_code == 422


def test_routing_confirmation(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A read does not deliver a test or write. Recheck before real changes."""
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    data: dict[str, Any] = {
        "workflow_id": str(flow.id),
        "settings": {
            "name": "Team review",
            "approval_type": "standard",
            "timeout_seconds": 300,
            "timeout_decision": "decline",
        },
    }
    with patch("preloop.services.mcp_client_pool.MCPClient.call_tool") as call:
        preview = editor.post(ROOT + "/routing", json=data)
        assert preview.status_code == 200, preview.text
        assert preview.json()["unanswered"] == "Refuse"
        assert flow.name != "Team review"
        confirm = editor.post(
            ROOT + "/routing", json=dict(data, revision=preview.json()["revision"])
        )
        assert confirm.status_code == 200, confirm.text
        assert confirm.json()["name"] == "Team review"
        assert (
            editor.post(
                ROOT + "/routing", json=dict(data, revision=preview.json()["revision"])
            ).status_code
            == 409
        )
        call.assert_not_called()
    data["settings"]["timeout_seconds"] = 0
    assert editor.post(ROOT + "/routing", json=data).status_code == 422


def test_unavailable_reviewers(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Missing reviewers and a disconnected channel cannot authorize a hold."""
    empty = workflow(db_session, test_user, users=[])
    broken = workflow(db_session, test_user, users=[test_user.id])
    broken.channel_configs = {"slack_bot": {"connection_id": str(uuid4()), "dms": True}}
    db_session.commit()
    rows = editor.get(ROOT + "/directory?kind=workflows&state=Needs+setup").json()
    assert {r["id"] for r in rows["items"]} == {str(empty.id), str(broken.id)}
    for row in rows["items"]:
        assert (
            editor.post(
                ROOT + "/native", json={"mode": "enforce", "workflow_id": row["id"]}
            ).status_code
            == 409
        )


def test_agent_scope(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An override belongs only to its selected agent, even after reordering."""
    server = _server(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    data = dict(
        ids=[f"{server.id}/lookup"],
        agent_id=str(agent.id),
        action="deny",
        agent_only=True,
        samples=[{}],
    )
    preview = editor.post(ROOT + "/review", json=data).json()
    assert preview["comparison"][0]["proposed"]["outcome"] == "blocked"
    assert preview["comparison"][0]["proposed"]["scope"] == "proposed"
    assert preview["comparison"][0]["saved"]["scope"] == "saved"
    assert (
        editor.post(
            ROOT + "/apply", json=dict(data, revision=preview["revision"])
        ).status_code
        == 200
    )
    after = editor.post(
        ROOT + "/review", json=dict(data, agent_only=False, action="allow")
    ).json()
    assert after["comparison"][0]["proposed"]["outcome"] == "blocked"
    member = editor.post(
        ROOT + "/review",
        json=dict(data, agent_only=False, agent_id=None, action="allow"),
    ).json()
    assert member["comparison"][0]["saved"]["outcome"] == "allowed"


def test_case_anchor_and_stale_editor(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Hold only future calls. A changed rule order invalidates old editor data."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    data: dict[str, Any] = {
        "action": "require_approval",
        "workflow_id": str(flow.id),
        "ids": [f"{server.id}/refund"],
        "description": "Original",
    }
    revision = editor.post(ROOT + "/review", json=data).json()["revision"]
    rule = editor.post(ROOT + "/apply", json=dict(data, revision=revision)).json()[
        "ids"
    ][0]
    case = request(
        db_session,
        test_user,
        flow,
        status="approved",
        tool_name="pay_refund",
        server_name=server.name,
        rule_context={"source": "tool_access_rule", "rule_id": rule},
    )
    db_session.commit()
    detail = editor.get(ROOT + "/detail", params={"rule_id": rule}).json()
    assert detail["case"]["id"] == str(case.id)
    source = editor.get(ROOT + "/case/" + str(case.id)).json()
    draft = dict(
        data,
        action="deny",
        workflow_id=None,
        description="New decision",
        before=source["rule_id"],
        case_id=str(case.id),
        original_revision=source["tool"]["revision"],
        samples=[{}],
    )
    preview = editor.post(ROOT + "/review", json=draft).json()
    assert preview["order"] == ["New decision", "Original"]
    assert preview["comparison"][0]["proposed"]["outcome"] == "blocked"
    assert (
        editor.post(
            ROOT + "/apply", json=dict(draft, revision=preview["revision"])
        ).status_code
        == 200
    )
    assert (
        editor.post(
            ROOT + "/review",
            json=dict(data, rule_id=rule, original_revision=detail["tool"]["revision"]),
        ).status_code
        == 409
    )
    assert case.status == "approved"


def test_failed_second_write_rolls_back_first(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A failed write leaves neither a partial rule set nor a false count."""
    from preloop.models.crud import console_rules

    seed(db_session, test_user, 1, 3)
    data: dict[str, Any] = {
        "action": "deny",
        "pattern": "s1_lookup_*",
        "exclude": ["unknown"],
    }
    first = editor.post(ROOT + "/review?limit=1", json=data).json()
    assert first["items"][0]["match"] == "Matched"
    counts = editor.post(ROOT + "/review?count=true&status=Matched", json=data).json()
    assert counts["matched"] == counts["totals"]["Matched"] == 3
    assert (
        editor.post(
            ROOT + "/review",
            params={"status": "Excluded", "cursor": first["nextCursor"]},
            json=data,
        ).status_code
        == 409
    )
    stage = console_rules.stage_rule
    calls: list[bool] = []

    def reject_second(*args: Any, **kwargs: Any) -> Any:
        if calls:
            raise ValueError("Scope changed.")
        calls.append(True)
        return stage(*args, **kwargs)

    with patch.object(console_rules, "stage_rule", reject_second):
        assert (
            editor.post(
                ROOT + "/apply", json=dict(data, revision=first["revision"])
            ).status_code
            == 409
        )
    assert editor.get(ROOT + "/index?count=true").json()["total"] == 0


def test_overrides_and_unsupported_devices(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Account defaults preserve an explicit exception without promising a hook."""
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import (
        set_account_governance_defaults,
        set_subject_governance,
        SUBJECT_TYPE_MANAGED_AGENTS,
    )

    flow = workflow(db_session, test_user, users=[test_user.id])
    agent = _agent(db_session, test_user.account_id, test_user.id)
    _agent(db_session, test_user.account_id, test_user.id)
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    account.meta_data = set_subject_governance(
        account.meta_data,
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=str(agent.id),
        config={"native_tool_approvals": "off"},
    )
    account.meta_data = set_account_governance_defaults(
        account.meta_data,
        defaults={"claude_code_prompts": "terminal", "justification_mode": "required"},
    )
    db_session.commit()
    data: dict[str, Any] = {"mode": "enforce", "workflow_id": str(flow.id)}
    preview = editor.post(ROOT + "/native", json=data).json()
    assert preview["inherited"] == preview["overrides"] == 1
    saved = editor.post(
        ROOT + "/native", json=dict(data, revision=preview["revision"])
    ).json()
    assert saved["defaults"]["override_agent_ids"] == [str(agent.id)]
    off = editor.post(ROOT + "/native", json={"mode": "off"}).json()
    disabled = editor.post(
        ROOT + "/native", json={"mode": "off", "revision": off["revision"]}
    ).json()["defaults"]
    assert disabled["defaults"]["native_tool_approvals"] == "off"
    # The other account defaults are not part of this change.
    assert disabled["defaults"]["claude_code_prompts"] == "terminal"
    assert disabled["defaults"]["justification_mode"] == "required"
    assert disabled["defaults"]["approval_workflow_id"] == str(flow.id)
    assert disabled["override_agent_ids"] == [str(agent.id)]
    exceptions = editor.get(ROOT + "/directory?kind=overrides").json()
    assert exceptions["items"] == [{"id": str(agent.id), "name": agent.display_name}]
    result = editor.post(
        ROOT + "/review",
        json={"action": "deny", "ids": ["agent/Bash"], "samples": [{}]},
    ).json()
    assert "No device evidence" in result["comparison"][0]["proposed"]["reason"]


def test_hidden_reviewer_and_timeout(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Account privacy hides names. An unsafe timeout cannot be confirmed."""
    from tests.api.access_request_support import member

    other = member(db_session, test_user)
    _grant(db_session, other, "view_approvals", "decide_approvals")
    flow = workflow(db_session, test_user, users=[other.id])
    db_session.commit()
    with patch(
        "preloop.services.console_rules.can_view_others_work", return_value=False
    ):
        result = editor.get(ROOT + "/directory?kind=workflows")
        assert result.status_code == 200
        assert other.username not in result.text
        assert "other eligible reviewer" in result.text
    data: dict[str, Any] = {
        "workflow_id": str(flow.id),
        "settings": {
            "name": "Short deadline",
            "timeout_decision": "approve",
            "timeout_seconds": 1,
        },
    }
    assert editor.post(ROOT + "/routing", json=data).status_code == 422
    data["settings"].update(timeout_decision="decline", timeout_seconds=300)
    revision = editor.post(ROOT + "/routing", json=data).json()["revision"]
    other.is_active = False
    db_session.commit()
    assert (
        editor.post(ROOT + "/routing", json=dict(data, revision=revision)).status_code
        == 409
    )


def test_remove_requires_replacement(
    editor: TestClient, db_session: Session, test_user: models.User, veto: set[str]
) -> None:
    """A dependent hold moves only in the confirmed replacement transaction."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    other = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    data: dict[str, Any] = {
        "ids": [f"{server.id}/lookup"],
        "action": "require_approval",
        "workflow_id": str(flow.id),
    }
    revision = editor.post(ROOT + "/review", json=data).json()["revision"]
    assert (
        editor.post(ROOT + "/apply", json=dict(data, revision=revision)).status_code
        == 200
    )
    row = editor.get(ROOT + "/directory?kind=workflows&scope=" + str(flow.id)).json()[
        "items"
    ][0]
    assert row["used"] == 1
    path = ROOT + "/workflows/" + str(flow.id) + "/remove"
    assert editor.post(path, json={"revision": row["revision"]}).status_code == 409
    for denied in (
        "manage_policies",
        "manage_tools",
        "manage_approval_routes",
        "view_approvals",
    ):
        veto.add(denied)
        with _no_writes(db_session):
            assert (
                editor.post(
                    path,
                    json={"revision": row["revision"], "replacement": str(other.id)},
                ).status_code
                == 403
            )
        veto.clear()
    assert (
        editor.post(
            path, json={"revision": row["revision"], "replacement": str(other.id)}
        ).status_code
        == 200
    )
    assert editor.get(ROOT + "/index").json()["items"][0]["workflow_id"] == str(
        other.id
    )


def test_redacted_fields_and_classifier(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Do not evaluate classifiers or project private field examples."""
    from preloop.services.console_rules import fields
    from tests.api.test_effective_access import _sensitive

    assert fields(
        {
            "properties": {
                "amount": {"type": "integer", "default": 900},
                "access_token": {"type": "string"},
                "private": {"type": "string", "writeOnly": True},
            }
        }
    ) == {"amount": "integer"}
    _sensitive(
        db_session,
        test_user.account_id,
        {
            "detectors": {
                "classifiers": [
                    {
                        "name": "program_secrets",
                        "model": "local-classifier",
                        "policy": "Flag internal programs.",
                        "categories": [
                            {"name": "program_name", "description": "A program"}
                        ],
                    }
                ]
            },
            "rules": [
                {
                    "id": "hold-program-secrets",
                    "on": ["tool.args"],
                    "classifiers": ["program_secrets"],
                    "action": "require_approval",
                }
            ],
        },
    )
    data: dict[str, Any] = {
        "ids": ["builtin/get_issue"],
        "action": "allow",
        "samples": [{"issue": "EX-1"}],
    }
    results = editor.post(ROOT + "/review", json=data).json()["comparison"][0]
    assert (
        results["proposed"]["outcome"] == results["saved"]["outcome"] == "indeterminate"
    )


def test_agent_miss_preserves_refusal(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A new scoped restriction cannot turn an inherited refusal into an allow."""
    server = _server(db_session, test_user.account_id)
    agent = _agent(db_session, test_user.account_id, test_user.id)
    data: dict[str, Any] = dict(
        ids=[f"{server.id}/lookup"],
        agent_id=str(agent.id),
        action="deny",
        description="Account refusal",
        samples=[{"quantity": 1}],
    )
    first = editor.post(ROOT + "/review", json=data).json()
    assert (
        editor.post(
            ROOT + "/apply", json=dict(data, revision=first["revision"])
        ).status_code
        == 200
    )
    override = dict(
        data,
        agent_only=True,
        condition_expression="args.quantity > 2",
        description="Agent refusal",
    )
    draft = editor.post(ROOT + "/review", json=override).json()
    assert draft["comparison"][0]["proposed"]["outcome"] == "blocked"
    assert (
        editor.post(
            ROOT + "/apply", json=dict(override, revision=draft["revision"])
        ).status_code
        == 200
    )
    saved = editor.post(
        ROOT + "/verify", json=dict(override, sample_id=data["ids"][0])
    ).json()
    assert saved["results"][0]["outcome"] == "blocked"


def test_reviewer_draft_and_private_case(
    editor: TestClient, db_session: Session, test_user: models.User, veto: set[str]
) -> None:
    """Only a live suggestion makes a safe draft available outside the route."""
    from tests.api.access_request_support import member
    from preloop.models.crud import console_rules, crud_account

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    author = member(db_session, test_user)
    flow = workflow(db_session, test_user, users=[author.id])
    server = _server(db_session, test_user.account_id)
    case = request(
        db_session,
        test_user,
        flow,
        status="approved",
        tool_name="pay_lookup",
        server_name=server.name,
    )
    suggestion = console_rules.proposal(
        db_session, author, case.id, submit=case.tool_name
    )
    assert suggestion is not None
    db_session.commit()
    path = ROOT + "/case/" + str(case.id)
    assert editor.get(path).status_code == 404
    params = {"proposal_id": str(suggestion.id)}
    veto.add("manage_policies")
    projected = editor.get(path, params=params)
    assert projected.status_code == 200
    assert projected.json()["can_save"] is False
    assert "cus_example" not in projected.text
    assert "tool_args" not in projected.text
    assert (
        editor.post(ROOT + "/proposal/" + str(suggestion.id) + "/close").status_code
        == 200
    )
    assert editor.get(path, params=params).status_code == 404


def test_disable_and_delete_preview(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A disabled check or deletion reveals the next decision with no dispatch."""
    server = _server(db_session, test_user.account_id)
    data = dict(ids=[f"{server.id}/lookup"], action="deny", samples=[{}])
    preview = editor.post(ROOT + "/review", json=data).json()
    result = editor.post(
        ROOT + "/apply", json=dict(data, revision=preview["revision"])
    ).json()
    for change in ({"is_enabled": False}, {"is_enabled": True}, {"remove": True}):
        draft = dict(data, rule_id=result["ids"][0], **change)
        preview = editor.post(ROOT + "/review", json=draft).json()
        expected = "blocked" if change.get("is_enabled") else "allowed"
        assert preview["comparison"][0]["proposed"]["outcome"] == expected
        assert (
            editor.post(
                ROOT + "/apply", json=dict(draft, revision=preview["revision"])
            ).status_code
            == 200
        )
    assert editor.get(ROOT + "/index?count=true").json()["total"] == 0


def test_private_consent_is_never_a_rule_source(
    db_session: Session, test_user: models.User
) -> None:
    """A proposal reviewer cannot derive a rule from renamed owner consent."""
    from preloop.models import crud
    from preloop.models.crud import console_rules
    from tests.api.test_private_approval_reads import _consent
    from tests.endpoints.test_work_cases import _member

    owner = _member(db_session, test_user.account_id)
    row = _consent(db_session, owner, test_user)
    crud.crud_approval_request.update(
        db_session, db_obj=row, obj_in={"tool_name": "other_label"}
    )
    for user in (owner, test_user):
        assert (
            console_rules.routed_case(db_session, user, row.id, reviewer=True) is None
        )


def test_tool_default_index(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A pinned tool appears as a default, with no editable rule identity."""
    pin = workflow(db_session, test_user, users=[test_user.id])
    db_session.add(
        models.ToolConfiguration(
            account_id=test_user.account_id,
            tool_source="builtin",
            tool_name="search",
            approval_workflow_id=pin.id,
            is_enabled=True,
        )
    )
    db_session.commit()
    url = ROOT + "/index?action=require_approval&state=on"
    (entry,) = editor.get(url).json()["items"]
    assert entry["tool_default"] and entry["id"] == entry["config_id"]
    assert entry["workflow_source"] == "tool"
    assert editor.get(url + "&count=true").json()["matched"] == 1
    assert editor.get(ROOT + "/index?action=deny").json()["items"] == []


def test_index_lists_the_rules_people_wrote_first(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The rules every account starts with never lead the list."""
    from preloop.models.crud.agent_note_policy import seed_note_policy

    seed_note_policy(db_session, account_id=test_user.account_id)
    config = models.ToolConfiguration(
        account_id=test_user.account_id, tool_name="refund", tool_source="mcp"
    )
    db_session.add(config)
    db_session.flush()
    db_session.add(
        models.ToolAccessRule(
            account_id=test_user.account_id,
            tool_configuration_id=config.id,
            description="Review refunds",
            action="deny",
            is_enabled=True,
        )
    )
    db_session.commit()
    for sort in ("source", "-source", "name", "-name"):
        seen: list[str] = []
        cursor = None
        while True:
            params = {"sort": sort, "limit": 2, "grouped": True}
            page = editor.get(
                ROOT + "/index", params=params | ({"cursor": cursor} if cursor else {})
            ).json()
            seen += [row["tool_name"] for row in page["items"]]
            cursor = page["nextCursor"]
            if not cursor:
                break
        assert seen[0] == "refund" and seen.count("send_note") == 3, sort


def test_index_says_what_the_evaluator_does(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The effect of a row is the decision a call to its tool really gets."""
    from preloop.services.agent_permission_service import (
        _honour_native_policy_decision,
    )
    from preloop.services.policy_evaluator import evaluate_policy

    account = test_user.account_id
    pin = workflow(db_session, test_user, users=[test_user.id])
    # tool, source, tool on, rule action (None: route only), rule on, effect
    cases: list[tuple[str, str, bool, str | None, bool, tuple[str, str | None]]] = [
        ("route", "builtin", True, None, False, ("held", "tool_route")),
        ("native_route", "agent", True, None, False, ("none", "native_route")),
        ("blocked", "agent", False, None, False, ("refused", "tool_off")),
        ("rule_off", "builtin", True, "deny", False, ("held", "tool_route")),
        ("native_off", "agent", True, "deny", False, ("none", "native_route")),
        ("rule_on", "builtin", True, "allow", True, ("allowed", None)),
        ("native_rule", "agent", True, "require_approval", True, ("held", None)),
        ("blocked_rule", "builtin", False, "allow", True, ("refused", "tool_off")),
    ]
    for name, source, tool_on, action, rule_on, _ in cases:
        config = models.ToolConfiguration(
            account_id=account,
            tool_source=source,
            tool_name=name,
            approval_workflow_id=pin.id,
            is_enabled=tool_on,
        )
        db_session.add(config)
        db_session.flush()
        if action:
            db_session.add(
                models.ToolAccessRule(
                    account_id=account,
                    tool_configuration_id=config.id,
                    description=name,
                    action=action,
                    is_enabled=rule_on,
                )
            )
    db_session.commit()
    rows = {r["tool_name"]: r for r in editor.get(ROOT + "/index").json()["items"]}
    words = {"require_approval": "held", "deny": "refused", "allow": "allowed"}
    for name, source, tool_on, _, _, effect in cases:
        row = rows[name]
        assert (row["effect"], row["effect_reason"]) == effect, name
        assert not {"tool_enabled", "pinned", "tool_has_rules"} & set(row)
        if not tool_on:
            continue  # Refused before any rule is read.
        decision = evaluate_policy(
            db_session, name, {}, account, tool_source=source, record=False
        )
        if source == "agent" and not _honour_native_policy_decision(decision):
            assert effect[0] == "none", name
        else:
            assert words[decision.action] == effect[0], name


def test_routes_without_a_rule_are_counted_apart(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The rules people wrote come first, by server; the rest is one count."""
    pin = workflow(db_session, test_user, users=[test_user.id])
    for source, tool, rule in [
        ("builtin", "search", "Zebra"),
        ("agent", "Bash", "Yak"),
        ("builtin", "archive", "Aardvark"),
        ("agent", "Read", None),
        ("agent", "Glob", None),
    ]:
        config = models.ToolConfiguration(
            account_id=test_user.account_id,
            tool_source=source,
            tool_name=tool,
            approval_workflow_id=pin.id,
        )
        db_session.add(config)
        db_session.flush()
        if rule:
            db_session.add(
                models.ToolAccessRule(
                    account_id=test_user.account_id,
                    tool_configuration_id=config.id,
                    description=rule,
                    action="deny",
                )
            )
    db_session.commit()

    def index(**params: Any) -> dict[str, Any]:
        return editor.get(ROOT + "/index", params=params).json()

    own = {"defaults": False, "sort": "source", "limit": 1}
    names, cursor = [], None
    while True:
        page = index(**own, **({"cursor": cursor} if cursor else {}))
        names += [row["name"] for row in page["items"]]
        cursor = page["nextCursor"]
        if not cursor:
            break
    assert names == ["Yak", "Aardvark", "Zebra"]
    assert index(defaults=False, count=True) == {
        "total": 3,
        "matched": 3,
        "defaults": 2,
    }
    # The count follows the filters, so a search never hides a match.
    assert index(defaults=False, count=True, q="Rea") == {
        "total": 3,
        "matched": 0,
        "defaults": 1,
    }
    assert {r["name"] for r in index(defaults=True)["items"]} == {"Read", "Glob"}
    assert len(index()["items"]) == 5


def test_consent_routes_are_marked_and_can_be_left_out(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """One in use stays an ordinary route; the API still returns every route."""
    own = workflow(db_session, test_user, users=[test_user.id])
    made, used, on_agent, escalated, renamed = [
        workflow(db_session, test_user, users=[test_user.id]) for _ in range(5)
    ]
    for route in (made, used, on_agent, escalated):
        route.name = f"Owner consent {uuid4()}"
    own.escalation_workflow_id = escalated.id
    account = db_session.get(models.Account, test_user.account_id)
    account.meta_data = {
        **(account.meta_data or {}),
        "subject_governance": {
            "managed_agents": {str(uuid4()): {"approval_workflow_id": str(on_agent.id)}}
        },
    }
    renamed.name = "Owner consent for the release"
    db_session.add(
        models.ToolConfiguration(
            account_id=test_user.account_id,
            tool_source="builtin",
            tool_name="search",
            approval_workflow_id=used.id,
        )
    )
    db_session.commit()
    path = ROOT + "/directory?kind=workflows"

    def ids(query: str = "") -> set[str]:
        return {row["id"] for row in editor.get(path + query).json()["items"]}

    listed = ids()
    in_use = {str(route.id) for route in (own, used, on_agent, escalated, renamed)}
    assert in_use <= listed
    assert str(made.id) not in listed
    count = editor.get(path + "&count=true").json()
    assert count == {"total": len(listed), "matched": len(listed), "generated": 1}
    assert ids("&generated=true") == {str(made.id)}
    assert ids(f"&scope={made.id}") == {str(made.id)}

    def routes(query: str = "") -> dict[str, bool]:
        response = editor.get("/api/v1/approval-routes" + query)
        rows = response.json()
        assert response.headers["X-Total-Count"] == str(len(rows))
        return {row["id"]: row["generated"] for row in rows}

    everything = {**dict.fromkeys(listed, False), str(made.id): True}
    assert routes() == everything
    assert routes("?include_generated=true") == everything
    assert routes("?include_generated=false") == dict.fromkeys(listed, False)
    for route, generated in ((made, True), (on_agent, False)):
        answer = editor.get(f"/api/v1/approval-routes/{route.id}").json()
        assert (answer["name"], answer["generated"]) == (route.name, generated)


def test_effective_workflow_index(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A rule, tool pin and real default agree with workflow filters and counts."""
    account = test_user.account_id
    pinned, inherited, default = [
        workflow(db_session, test_user, users=[test_user.id]) for _ in range(3)
    ]
    default.is_default = True
    tool = models.ToolConfiguration(
        account_id=account,
        tool_name="review",
        tool_source="builtin",
        approval_workflow_id=inherited.id,
    )
    other = models.ToolConfiguration(
        account_id=account, tool_name="archive", tool_source="agent"
    )
    db_session.add_all([tool, other])
    db_session.flush()
    for order, (config, pin, action) in enumerate(
        [
            (tool, pinned.id, "require_approval"),
            (tool, None, "require_approval"),
            (tool, None, "require_approval"),
            (other, None, "require_approval"),
            (tool, None, "deny"),
            (tool, pinned.id, "allow"),
        ]
    ):
        db_session.add(
            models.ToolAccessRule(
                account_id=account,
                tool_configuration_id=config.id,
                approval_workflow_id=pin,
                description=f"Check {order}",
                priority=order,
                action=action,
                is_enabled=order != 2,
            )
        )
    db_session.commit()
    index = ROOT + "/index?sort=order"
    directory = ROOT + "/directory?kind=workflows"
    rows = editor.get(index).json()["items"]
    assert [(row["workflow"], row["workflow_source"]) for row in rows] == [
        (pinned.name, "rule"),
        (inherited.name, "tool"),
        (inherited.name, "tool"),
        (default.name, "account"),
        (None, None),
        (None, None),
    ]
    workflows = editor.get(directory).json()["items"]
    assert all(w["requires_replacement"] for w in workflows)
    usage = {w["name"]: w["used"] for w in workflows}
    for flow, size in [(pinned, 1), (inherited, 2), (default, 1)]:
        assert usage[flow.name] == size
        for key in (str(flow.id), flow.name):
            filtered = editor.get(index, params={"workflow": key, "count": True}).json()
            assert filtered == {"total": 6, "matched": size}
    default.is_default = False
    db_session.commit()
    row = editor.get(index).json()["items"][3]
    assert row["workflow_id"] is None and row["workflow_source"] == "missing"
    with patch(
        "preloop.api.endpoints.console_rules.may",
        side_effect=lambda db, user, permission: permission == "view_approvals",
    ):
        for entry in editor.get(directory).json()["items"]:
            assert entry["used"] is None and entry["rules"] == []
            assert "requires_replacement" not in entry
    foreign = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    pinned.account_id = foreign.id
    default.is_default = True
    db_session.commit()
    unavailable = editor.get(index).json()["items"][0]
    assert unavailable["workflow_source"] == "unavailable"
    assert unavailable["workflow"] is None and unavailable["workflow_id"] is None
    with patch(
        "preloop.api.endpoints.console_rules.may",
        side_effect=lambda db, user, permission: permission != "view_approvals",
    ):
        hidden = editor.get(index, params={"workflow": str(pinned.id)}).json()
        assert len(hidden["items"]) == 6
        assert all(
            not any(key.startswith("workflow") for key in item)
            for item in hidden["items"]
        )
        assert editor.get(directory).status_code == 403
        details = editor.get(ROOT + "/detail", params={"rule_id": rows[3]["id"]})
        assert details.status_code == 200
        assert "approval_workflow_id" not in details.json()["rules"][0]


def test_directory_keeps_multi_select_bookmarks(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Listed states match any value, and the count agrees with the page."""
    empty = workflow(db_session, test_user, users=[])
    ready = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    path = ROOT + "/directory?kind=workflows"
    rows = {r["id"]: r for r in editor.get(path).json()["items"]}
    other = rows[str(ready.id)]["state"]
    assert other != "Needs setup"
    states = f"&states=Needs+setup,{other.replace(' ', '+')}"
    page = editor.get(path + states).json()["items"]
    assert {str(empty.id), str(ready.id)} <= {r["id"] for r in page}
    count = editor.get(path + states + "&count=true").json()
    assert count["matched"] == len(page)
    only = editor.get(path + "&states=Needs+setup").json()["items"]
    assert str(ready.id) not in {r["id"] for r in only}


@pytest.mark.parametrize("removed", ["manage_tools", "manage_policies"])
def test_direct_changes_recheck_both_grants(
    editor: TestClient, db_session: Session, test_user: models.User, removed: str
) -> None:
    """A lost grant refuses both a fresh review and an already reviewed write."""
    server = _server(db_session, test_user.account_id)
    flow = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    for path, apply_path, data in [
        ("/native", "/native", dict(mode="preset", workflow_id=str(flow.id))),
        (
            "/review",
            "/apply",
            dict(
                ids=[f"{server.id}/lookup"],
                action="require_approval",
                workflow_id=str(flow.id),
                samples=[{}],
            ),
        ),
    ]:
        review = editor.post(ROOT + path, json=data)
        assert review.status_code == 200
        with patch(
            "preloop.api.endpoints.console_rules.may",
            side_effect=lambda db, user, permission: permission != removed,
        ):
            assert editor.post(ROOT + path, json=data).status_code == 403
            saved = dict(data, revision=review.json()["revision"])
            assert editor.post(ROOT + apply_path, json=saved).status_code == 403


def test_client_override(
    editor: TestClient, db_session: Session, test_user: models.User, veto: set[str]
) -> None:
    """Review, save and replay against exactly one membership and registration."""
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token

    server = _server(db_session, test_user.account_id)
    for registration in ("first", "second"):
        crud_oauth_mcp_access_token.create(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            client_id=registration,
            scopes=[],
            token=str(uuid4()),
        )
    tool = f"{server.id}/lookup"
    data = dict(
        ids=[tool],
        action="deny",
        condition_expression="args.quantity > 1",
        client_id=f"{test_user.id}:first",
        samples=[{"quantity": 2}, {"quantity": 1}],
    )
    response = editor.post(ROOT + "/review", json=data)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert [r["proposed"]["outcome"] for r in preview["comparison"]] == [
        "blocked",
        "allowed",
    ]
    save = dict(data, revision=preview["revision"])
    assert (
        editor.post(
            ROOT + "/apply", json=dict(save, client_id=f"{test_user.id}:second")
        ).status_code
        == 409
    )
    veto.add("manage_policies")
    with _no_writes(db_session):
        assert editor.post(ROOT + "/apply", json=save).status_code == 403
    veto.clear()
    with patch("preloop.api.endpoints.console_rules.log_config_change") as audit:
        assert editor.post(ROOT + "/apply", json=save).status_code == 200
        details = audit.call_args.kwargs["new_value"]
        assert details["subject_id"] == data["client_id"]
        assert details["subject_type"] == "mcp_clients"
    for registration, expected in (("first", "blocked"), ("second", "allowed")):
        result = editor.post(
            ROOT + "/verify",
            json=dict(data, sample_id=tool, client_id=f"{test_user.id}:{registration}"),
        )
        assert [r["outcome"] for r in result.json()["results"]] == [expected, "allowed"]
    rows = editor.get("/api/v1/connected-mcp-clients").json()
    restrictions = {r["client_id"]: r["scoped_rules"] for r in rows}
    assert restrictions["second"] == []
    saved = restrictions["first"][0]
    assert saved["action"] == "deny"
    route = "/api/v1/scoped-rules/clients/" + saved["id"]
    veto.add("manage_tools")
    assert all(
        row["scoped_rules"] is None
        for row in editor.get("/api/v1/connected-mcp-clients").json()
    )
    assert (
        editor.delete(route, params={"client_id": data["client_id"]}).status_code == 403
    )
    veto.clear()
    assert (
        editor.delete(route, params={"client_id": f"{test_user.id}:second"}).status_code
        == 404
    )
    assert (
        editor.delete(route, params={"client_id": data["client_id"]}).status_code == 200
    )
    assert all(
        not row["scoped_rules"]
        for row in editor.get("/api/v1/connected-mcp-clients").json()
    )
    for invalid in (
        {"client_id": f"{uuid4()}:first"},
        {"client_id": f"{test_user.id}:gone"},
        {"member_id": str(test_user.id)},
        {"agent_only": True},
        {"ids": ["agent/Bash"]},
    ):
        assert editor.post(ROOT + "/review", json={**data, **invalid}).status_code in (
            404,
            409,
            422,
        )


def test_classic_override(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Classic can create scoped restrictions without enabling new-console routes."""
    agent = _agent(db_session, test_user.account_id, test_user.id)
    data = dict(
        ids=["agent/Bash"], action="deny", agent_id=str(agent.id), agent_only=True
    )
    path = "/api/v1/scoped-rules"
    assert str(agent.id) in [a["id"] for a in client.get(path + "/agents").json()]
    assert (
        client.post(path + "/review", json=dict(data, agent_only=False)).status_code
        == 422
    )
    receipt = client.post(path + "/review", json=data).json()
    assert (
        client.post(
            path + "/apply", json=dict(data, revision=receipt["revision"])
        ).status_code
        == 200
    )


def test_builtin_prefix_default(client: TestClient) -> None:
    """The account setting is opt-in and survives unrelated partial updates."""
    path = "/api/v1/account/governance-defaults"
    assert client.get(path).json()["defaults"]["prefix_builtin_tools"] is False
    profile = "/api/v1/auth/users/me"
    assert client.get(profile).json()["prefix_builtin_tools"] is False
    assert client.put(path, json={"prefix_builtin_tools": True}).status_code == 200
    assert client.get(profile).json()["prefix_builtin_tools"] is True
    for route in ("tools", "tools/summary", "tools/rules"):
        names = {row["name"] for row in client.get(f"/api/v1/{route}").json()}
        assert "search" in names and "preloop_search" not in names
    assert (
        client.put(path, json={"justification_mode": "optional"}).json()["defaults"][
            "prefix_builtin_tools"
        ]
        is True
    )


def test_member_scope_and_preview_are_independent(
    editor: TestClient, test_user: models.User, db_session: Session
) -> None:
    """A test caller does not itself scope a new rule."""
    path = "/api/v1/scoped-rules"
    assert {"name": "Me", "id": str(test_user.id)} in editor.get(
        path + "/members"
    ).json()
    data = dict(ids=["agent/Bash"], action="deny", member_id=str(test_user.id))
    assert editor.post(path + "/review", json=data).status_code == 422
    assert (
        editor.post(
            path + "/review", json=dict(data, member_only=True, member_id=None)
        ).status_code
        == 422
    )
    data["member_only"] = True
    receipt = editor.post(path + "/review", json=data)
    assert receipt.status_code == 200, receipt.text
    assert (
        editor.post(
            path + "/apply", json=dict(data, revision=receipt.json()["revision"])
        ).status_code
        == 200
    )
    from preloop.services.policy_evaluator import evaluate_policy

    for member, decision in ((test_user.id, "deny"), (uuid4(), "allow")):
        result = evaluate_policy(
            db_session,
            tool_name="Bash",
            tool_args={},
            tool_source="agent",
            user_id=member,
            account_id=test_user.account_id,
            record=False,
        )
        assert result.action == decision


@pytest.mark.parametrize("behavior", ["every_call", "attended_only"])
def test_save_approval_behavior(
    editor: TestClient,
    test_user: models.User,
    db_session: Session,
    behavior: str,
) -> None:
    """The reviewed choice survives save, evaluation and policy export."""
    from preloop.services.policy import export_current_policy
    from preloop.services.policy_evaluator import evaluate_policy

    route = workflow(db_session, test_user, users=[test_user.id])
    draft = dict(
        ids=["agent/Bash"],
        action="require_approval",
        workflow_id=str(route.id),
        approval_behavior=behavior,
    )
    response = editor.post(ROOT + "/review", json=draft)
    assert response.status_code == 200, response.text
    save = dict(draft, revision=response.json()["revision"])
    assert editor.post(ROOT + "/apply", json=save).status_code == 200
    policy = export_current_policy(
        db_session, account_id=test_user.account_id, include_credentials=False
    )
    tool = next(t for t in policy.tools or [] if t.name == "Bash")
    assert tool.conditions[0].approval_behavior == behavior
    result = evaluate_policy(
        db_session,
        tool_name="Bash",
        tool_source="agent",
        user_id=test_user.id,
        account_id=test_user.account_id,
        execution_id=uuid4(),
        tool_args={},
        record=False,
    )
    if behavior == "attended_only":
        assert result.action == "deny"
    else:
        assert result.action == "require_approval"
        assert result.rule_context["approval_behavior"] == "every_call"


@pytest.mark.parametrize("pinned", [True, False])
def test_allow_only_for_the_selected_member(
    editor: TestClient, test_user: models.User, db_session: Session, pinned: bool
) -> None:
    """A scoped exception leaves the approval path intact for misses and peers."""
    from preloop.services.policy_evaluator import evaluate_policy

    route = workflow(db_session, test_user, users=[test_user.id])
    db_session.add(
        models.ToolConfiguration(
            account_id=test_user.account_id,
            tool_source="builtin",
            tool_name="search",
            approval_workflow_id=route.id if pinned else None,
            is_enabled=True,
        )
    )
    db_session.commit()
    ask = dict(
        ids=["builtin/search"], action="require_approval", workflow_id=str(route.id)
    )
    exception = dict(
        ids=["builtin/search"],
        action="allow",
        member_only=True,
        member_id=str(test_user.id),
        condition_expression="args.quantity == 1",
    )
    for draft in [exception] if pinned else [ask, exception]:
        response = editor.post(ROOT + "/review", json=draft)
        assert response.status_code == 200, response.text
        save = dict(draft, revision=response.json()["revision"])
        assert editor.post(ROOT + "/apply", json=save).status_code == 200

    for member, quantity, expected in (
        (test_user.id, 1, "allow"),
        (test_user.id, 2, "require_approval"),
        (uuid4(), 1, "require_approval"),
    ):
        result = evaluate_policy(
            db_session,
            tool_name="search",
            tool_source="builtin",
            user_id=member,
            account_id=test_user.account_id,
            tool_args={"quantity": quantity},
            record=False,
        )
        assert result.action == expected
        if expected == "require_approval":
            assert str(result.approval_workflow_id) == str(route.id)


@pytest.mark.parametrize("action", ["require_approval", "allow"])
def test_account_refusal_after_member_rule(
    action: str,
    editor: TestClient,
    test_user: models.User,
    db_session: Session,
) -> None:
    """A later refusal governs preview and saved calls and prevents another hold."""
    from preloop.services.policy_evaluator import evaluate_policy

    route = workflow(db_session, test_user, users=[test_user.id])
    hold = dict(
        ids=["agent/Bash"],
        member_id=str(test_user.id),
        member_only=True,
        action=action,
        workflow_id=str(route.id) if action == "require_approval" else None,
    )
    refusal = dict(ids=["agent/Bash"], action="deny", samples=[{"value": 1}])
    for draft in (hold, refusal):
        response = editor.post(ROOT + "/review", json=draft)
        assert response.status_code == 200, response.text
        if draft == refusal:
            assert "deny" in response.json()["comparison"][0]["proposed"]["reason"]
        save = dict(draft, revision=response.json()["revision"])
        assert editor.post(ROOT + "/apply", json=save).status_code == 200
    result = evaluate_policy(
        db_session,
        tool_name="Bash",
        tool_source="agent",
        user_id=test_user.id,
        account_id=test_user.account_id,
        tool_args={},
        record=False,
    )
    assert result.action == "deny"
    second = editor.post(
        ROOT + "/review",
        json=dict(
            hold,
            action="require_approval",
            workflow_id=str(route.id),
            condition_expression="args.value > 1",
        ),
    )
    assert second.status_code == 409
    assert "refusal" in second.json()["detail"]


@pytest.mark.parametrize("kind", ["member", "client", "agent"])
@pytest.mark.parametrize("classic", [True, False])
def test_caller_rule_lifecycle(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
    veto: set[str],
    kind: str,
    classic: bool,
) -> None:
    """Both tool lists and editors address the same restriction by stable ID."""
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token

    server = _server(db_session, test_user.account_id)
    route = f"{server.id}/lookup"
    scope: dict[str, Any]
    if kind == "agent":
        agent = _agent(db_session, test_user.account_id, test_user.id)
        scope = dict(agent_only=True, agent_id=str(agent.id))
    elif kind == "client":
        crud_oauth_mcp_access_token.create(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            client_id="desktop",
            scopes=[],
            token=str(uuid4()),
        )
        scope = dict(client_id=f"{test_user.id}:desktop")
    else:
        scope = dict(member_only=True, member_id=str(test_user.id))
    path = "/api/v1/scoped-rules" if classic else ROOT

    def save(data: dict[str, Any]) -> str:
        """Review and commit the exact draft through the selected editor."""
        review = editor.post(path + "/review", json=data)
        assert review.status_code == 200, review.text
        result = editor.post(
            path + "/apply", json=dict(data, revision=review.json()["revision"])
        )
        assert result.status_code == 200, result.text
        return str(result.json()["ids"][0])

    def listed() -> list[dict[str, Any]]:
        """Read the actual tool detail shown by each console."""
        if classic:
            rows = editor.get("/api/v1/tools/summary").json()
            tool = next(t for t in rows if t["name"] == "pay_lookup")
        else:
            url = "/api/v1/mcp-servers/inventory"
            rows = editor.get(
                url, params={"server_id": str(server.id), "tools": True}
            ).json()["items"]
            row = next(t for t in rows if t["name"] == "pay_lookup")
            tool = editor.get(url + "/" + row["id"]).json()
        assert tool["access_rules"] == []
        return tool["caller_rules"]

    create = dict(ids=[route], action="deny", **scope)
    key = save(create)
    (row,) = listed()
    assert row["id"] == key
    assert row["caller"]["kind"] == kind
    assert row["caller"]["id"] == scope[kind + "_id"]
    assert row["caller"]["label"]
    if kind == "member":
        veto.update({"manage_tools", "propose_rule_changes"})
        assert listed()[0]["proposal_only"]
        veto.clear()
    detail = editor.get(ROOT + "/detail", params={"rule_id": key})
    assert detail.status_code == 200
    assert detail.json()["rules"][0]["caller"] == row["caller"]
    edit = dict(
        create, rule_id=key, action="allow", condition_expression="args.quantity > 1"
    )
    assert save(edit) == key
    assert listed()[0]["action"] == "allow"
    assert listed()[0]["condition_expression"] == "args.quantity > 1"
    stale = dict(edit, rule_revision=row["rule_revision"], remove=True)
    assert editor.post(path + "/review", json=stale).status_code == 409
    wrong = dict(edit, ids=[f"{server.id}/refund"], remove=True)
    assert editor.post(path + "/review", json=wrong).status_code == 409
    direct = "/api/v1/access-rules/" + key
    veto.add("manage_policies")
    assert editor.delete(direct).status_code == 403
    assert editor.post(path + "/review", json=edit).status_code == 403
    veto.clear()
    response = editor.put(direct, json={"description": "Updated"})
    assert response.status_code == 200, response.text
    assert response.json()["caller"] == row["caller"]
    assert listed()[0]["description"] == "Updated"
    if classic:
        assert editor.delete(direct).status_code == 204
    else:
        assert save(dict(edit, remove=True)) == key
    assert listed() == []
    assert editor.delete(direct).status_code == 404


def test_client_removal_keeps_member_restriction(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Preview and apply fall through to the signed-in member on a client miss."""
    from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token

    server = _server(db_session, test_user.account_id)
    crud_oauth_mcp_access_token.create(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        client_id="desktop",
        scopes=[],
        token=str(uuid4()),
    )
    tool = f"{server.id}/lookup"
    client = dict(ids=[tool], action="deny", client_id=f"{test_user.id}:desktop")
    member = dict(
        ids=[tool], action="deny", member_id=str(test_user.id), member_only=True
    )
    for draft in (member, client):
        review = editor.post(ROOT + "/review", json=draft).json()
        response = editor.post(
            ROOT + "/apply", json=dict(draft, revision=review["revision"])
        )
        assert response.status_code == 200, response.text
    key = response.json()["ids"][0]
    removal = dict(client, rule_id=key, remove=True, samples=[{"quantity": 1}])
    review = editor.post(ROOT + "/review", json=removal).json()
    assert review["comparison"][0]["proposed"]["outcome"] == "blocked"
    assert (
        editor.post(
            ROOT + "/apply", json=dict(removal, revision=review["revision"])
        ).status_code
        == 200
    )
    verified = editor.post(ROOT + "/verify", json=dict(removal, sample_id=tool))
    assert verified.json()["results"][0]["outcome"] == "blocked"
    detail = editor.get(ROOT + "/detail", params={"tool": tool}).json()
    assert [r["caller"]["kind"] for r in detail["rules"]] == ["member"]


def test_rule_coverage_includes_visible_restrictions(
    editor: TestClient, db_session: Session, test_user: models.User, veto: set[str]
) -> None:
    """The server Rules tab counts visible enabled restrictions with no config."""
    from preloop.api.endpoints.tools import _list_tools

    server = seed(db_session, test_user, 1, 2)
    change = dict(
        ids=[f"{server.id}/lookup_000"],
        action="deny",
        member_id=str(test_user.id),
        member_only=True,
    )
    revision = editor.post(ROOT + "/review", json=change).json()["revision"]
    saved = editor.post(ROOT + "/apply", json=dict(change, revision=revision))
    key = saved.json()["ids"][0]
    catalog = _list_tools(test_user.account, db_session)
    assert all(not tool.get("caller_rules") for tool in catalog)
    path = "/api/v1/mcp-servers/inventory"
    filters = dict(tools=True, server_id=str(server.id), coverage="with_rules")
    assert [
        row["name"] for row in editor.get(path, params=filters).json()["items"]
    ] == ["s1_lookup_000"]
    counts = dict(filters, count=True)
    assert editor.get(path, params=counts).json()["matched"] == 1
    veto.add("view_policies")
    assert editor.get(path, params=counts).json()["matched"] == 0
    veto.clear()
    config = crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(
            tool_name="s1_lookup_000",
            tool_source="mcp",
            account_id=str(test_user.account_id),
            mcp_server_id=str(server.id),
        ),
    )
    api = f"/api/v1/tool-configurations/{config.id}/access-rules"
    (listed,) = editor.get(api).json()
    assert listed["id"] == key
    assert listed["caller"]["label"] == "Me"
    assert editor.delete("/api/v1/access-rules/" + key).status_code == 204
    assert editor.get(api).json() == []
    assert editor.get(path, params=counts).json()["matched"] == 0


@pytest.mark.parametrize("source", ["mcp", "builtin", "agent"])
def test_agent_removal_previews_owner_restriction(
    editor: TestClient, db_session: Session, test_user: models.User, source: str
) -> None:
    """An admin removing another member's agent rule sees that owner's fallback."""
    from tests.api.access_request_support import member

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    owner = member(db_session, test_user)
    agent = _agent(db_session, test_user.account_id, owner.id)
    tool = {
        "mcp": f"{_server(db_session, test_user.account_id).id}/lookup",
        "builtin": "builtin/get_issue",
        "agent": "agent/Bash",
    }[source]
    restriction = dict(ids=[tool], action="deny", samples=[{"quantity": 1}])
    personal = dict(restriction, member_only=True, member_id=str(owner.id))
    machine = dict(restriction, agent_only=True, agent_id=str(agent.id))
    for draft in (personal, machine):
        review = editor.post(ROOT + "/review", json=draft)
        assert review.status_code == 200, review.text
        saved = editor.post(
            ROOT + "/apply", json=dict(draft, revision=review.json()["revision"])
        )
        assert saved.status_code == 200, saved.text
    removal = dict(machine, remove=True, rule_id=saved.json()["ids"][0])
    review = editor.post(ROOT + "/review", json=removal).json()
    proposed = review["comparison"][0]["proposed"]
    if source == "agent":
        assert "Rule result · deny" in proposed["reason"]
    else:
        assert proposed["outcome"] == "blocked"
    assert (
        editor.post(
            ROOT + "/apply", json=dict(removal, revision=review["revision"])
        ).status_code
        == 200
    )
    verified = editor.post(ROOT + "/verify", json=dict(removal, sample_id=tool))
    actual = verified.json()["results"][0]
    assert actual["outcome"] == proposed["outcome"]
    assert actual["reason"] == proposed["reason"]


def test_member_decides_without_a_managed_workflow(
    editor: TestClient, test_user: models.User, db_session: Session, veto: set[str]
) -> None:
    """Only the chosen member can receive this route, even with no named workflow."""
    from preloop.models.crud import crud_approval_workflow
    from preloop.models.crud.approval_workflow import member_route_id
    from preloop.services.policy_evaluator import evaluate_policy

    account = test_user.account_id
    key = member_route_id(account, test_user.id)
    db_session.add(
        models.ToolConfiguration(
            account_id=account,
            tool_source="builtin",
            tool_name="search",
            is_enabled=True,
        )
    )
    db_session.commit()
    data = dict(
        ids=["builtin/search"],
        action="require_approval",
        member_only=True,
        member_id=str(test_user.id),
        member_decides=True,
        samples=[{"query": "example"}],
    )
    veto.add("manage_approval_routes")
    for invalid in (
        dict(member_only=False),
        dict(action="allow"),
        dict(action="deny"),
        dict(workflow_id=str(uuid4())),
        dict(agent_only=True, agent_id=str(uuid4())),
    ):
        assert (
            editor.post(ROOT + "/review", json={**data, **invalid}).status_code == 422
        )
    veto.add("decide_approvals")
    assert editor.post(ROOT + "/review", json=data).status_code == 409
    veto.remove("decide_approvals")
    with _no_writes(db_session):
        review = editor.post(ROOT + "/review", json=data)
        assert review.status_code == 200, review.text
        check = review.json()
        assert check["route"]["id"] == str(key)
        assert check["comparison"][0]["proposed"]["workflow"]["id"] == str(key)
        assert not crud_approval_workflow.get(
            db_session, id=key, account_id=str(account), include_member=True
        )
    result = editor.post(ROOT + "/apply", json=dict(data, revision=check["revision"]))
    assert result.status_code == 200, result.text
    decision = evaluate_policy(
        db_session,
        tool_name="search",
        tool_args={},
        tool_source="builtin",
        user_id=test_user.id,
        account_id=account,
        record=False,
    )
    assert decision.action == "require_approval"
    assert str(decision.approval_workflow_id) == str(key)
    route = crud_approval_workflow.get(
        db_session, id=key, account_id=str(account), include_member=True
    )
    assert (
        crud_approval_workflow.get(db_session, id=key, account_id=str(account)) is None
    )
    assert route and route.approver_user_ids == [test_user.id]
    assert not (route.is_default or route.channel_configs or route.approver_team_ids)
    assert route.timeout_decision == "decline"
    assert route not in crud_approval_workflow.get_multi_by_account(
        db_session, account_id=str(account)
    )
    assert str(key) not in editor.get(ROOT + "/directory?kind=workflows").text
    saved = editor.get(
        ROOT + "/detail", params={"rule_id": result.json()["ids"][0]}
    ).json()
    [indexed] = editor.get(ROOT + "/index?grouped=true&q=search").json()["items"]
    assert indexed["workflow"] == "The member this rule applies to"
    assert indexed["workflow_id"] is None
    assert saved["rules"][0]["member_decides"]
    assert saved["rules"][0]["approval_workflow_id"] is None
    veto.clear()
    url = f"/api/v1/approval-workflows/{key}"
    assert editor.get(url).status_code == 404
    assert editor.put(url, json={"is_default": True}).status_code == 404
    assert editor.delete(url).status_code == 404


def test_two_personal_destinations(
    editor: TestClient, test_user: models.User, db_session: Session
) -> None:
    """Different members on one tool retain independent approval destinations."""
    from preloop.models.crud import agent_access, crud_approval_workflow, crud_user
    from preloop.models.crud.approval_workflow import member_route_id
    from preloop.services.policy_evaluator import evaluate_policy

    account = test_user.account_id
    peer = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=account,
            username="member",
            email="member@example.com",
            is_active=True,
        ),
    )
    _grant(db_session, peer, "view_approvals", "decide_approvals")
    for member in (test_user, peer):
        change = dict(
            ids=["agent/Bash"],
            action="require_approval",
            member_only=True,
            member_id=str(member.id),
            member_decides=True,
        )
        review = editor.post(ROOT + "/review", json=change)
        assert review.status_code == 200, review.text
        assert review.json()["route"]["name"] == "The member this rule applies to"
        applied = editor.post(
            ROOT + "/apply", json=dict(change, revision=review.json()["revision"])
        )
        assert applied.status_code == 200, applied.text
    for member in (test_user, peer):
        key = member_route_id(account, member.id)
        decision = evaluate_policy(
            db_session,
            tool_name="Bash",
            tool_args={},
            tool_source="agent",
            user_id=member.id,
            account_id=account,
            record=False,
        )
        assert str(decision.approval_workflow_id) == str(key)
        route = crud_approval_workflow.get(
            db_session, id=key, account_id=str(account), include_member=True
        )
        assert route and route.approver_user_ids == [member.id]
        assert (
            agent_access.workflow_label(db_session, account, key)["workflow_name"]
            == "The member this rule applies to"
        )
        assert not agent_access.review_workflows(db_session, account, key, lock=False)
        readiness = editor.get(
            "/api/v1/account/approval-readiness", params={"workflow_id": str(key)}
        )
        assert readiness.status_code == 200 and readiness.json()["workflow_id"] != str(
            key
        )


def test_identical_rules_are_one_row(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A pattern saved once reads as one rule, and still opens to its tools."""
    seed(db_session, test_user, 0, 60)
    data: dict[str, Any] = {
        "action": "deny",
        "pattern": "s0_lookup_*",
        "description": "Refused lookups",
    }
    review = editor.post(ROOT + "/review", json=data).json()
    saved = editor.post(ROOT + "/apply", json=dict(data, revision=review["revision"]))
    ids = saved.json()["ids"]
    assert len(ids) == 60

    def index(**params: Any) -> dict[str, Any]:
        result = editor.get(ROOT + "/index", params=params)
        assert result.status_code == 200, result.text
        return dict(result.json())

    [row] = index(grouped=True)["items"]
    assert (row["name"], row["copies"], row["copies_on"]) == (
        "Refused lookups",
        60,
        60,
    )
    with patch("preloop.services.kill_switch.tools_halted", return_value=True):
        [stopped] = index(grouped=True)["items"]
        assert "Emergency stop" in stopped["gateway_block"]
    assert "copy_key" not in row
    # Counts stay counts of rules, next to the number of rows they make.
    assert index(grouped=True, count=True) == {"total": 60, "matched": 60, "rows": 1}
    # Without the parameter the list is what it was.
    assert len(index()["items"]) == 50
    first = index(copies_of=row["id"], sort="tool")
    rest = index(copies_of=row["id"], sort="tool", cursor=first["nextCursor"])
    names = [item["tool_name"] for item in first["items"] + rest["items"]]
    assert len(names) == 60 and names == sorted(names)

    # One tool changes on its own, and leaves the row when it reads differently.
    def change(**fields: Any) -> dict[str, Any]:
        draft = {
            "action": "deny",
            "description": "Refused lookups",
            "rule_id": ids[0],
            **fields,
        }
        review = editor.post(ROOT + "/review", json=draft)
        assert review.status_code == 200, review.text
        done = editor.post(
            ROOT + "/apply", json=dict(draft, revision=review.json()["revision"])
        )
        assert done.status_code == 200, done.text
        return dict(done.json())

    tool = editor.get(ROOT + "/detail", params={"rule_id": ids[0]}).json()["tool"]["id"]
    change(ids=[tool], is_enabled=False)
    [row] = index(grouped=True)["items"]
    assert (row["copies"], row["copies_on"]) == (60, 59)
    assert index(grouped=True, state="on", count=True)["matched"] == 59

    # A new name for all of them does not switch the one that is off back on.
    change(copies=True, description="Refused lookups", keep_enabled=True)
    [row] = index(grouped=True)["items"]
    assert (row["copies"], row["copies_on"]) == (60, 59)

    # All of them change together, whichever tool the change starts from.
    assert len(change(copies=True, is_enabled=False)["ids"]) == 60
    [row] = index(grouped=True)["items"]
    assert (row["copies"], row["copies_on"]) == (60, 0)
    assert len(change(copies=True, description="Closed lookups")["ids"]) == 60
    [row] = index(grouped=True)["items"]
    assert (row["name"], row["copies"], row["copies_on"]) == ("Closed lookups", 60, 60)
    change(ids=[tool], description="On its own")
    assert {r["name"]: r["copies"] for r in index(grouped=True)["items"]} == {
        "Closed lookups": 59,
        "On its own": 1,
    }
    draft = dict(
        action="deny",
        description="Closed lookups",
        rule_id=ids[1],
        copies=True,
        remove=True,
    )
    stale = editor.post(ROOT + "/review", json=draft).json()["revision"]
    change(rule_id=ids[2], copies=True, description="Closed lookups", is_enabled=False)
    refused = editor.post(ROOT + "/apply", json=dict(draft, revision=stale))
    assert refused.status_code == 409
    change(rule_id=ids[1], copies=True, remove=True)
    assert [r["name"] for r in index()["items"]] == ["On its own"]


@pytest.mark.parametrize("name", ["route", "workflow"])
def test_one_row_follows_either_name_of_a_route(
    editor: TestClient, db_session: Session, test_user: models.User, name: str
) -> None:
    """Grouped rows, their tools and a change to all accept both names."""
    seed(db_session, test_user, 0, 3)
    first = workflow(db_session, test_user, users=[test_user.id])
    second = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()

    def save(**fields: Any) -> list[str]:
        draft = {
            "action": "require_approval",
            "description": "Held lookups",
            **fields,
        }
        review = editor.post(ROOT + "/review", json=draft)
        assert review.status_code == 200, review.text
        done = editor.post(
            ROOT + "/apply", json=dict(draft, revision=review.json()["revision"])
        )
        assert done.status_code == 200, done.text
        return list(done.json()["ids"])

    ids = save(pattern="s0_lookup_*", **{name + "_id": str(first.id)})
    save(rule_id=ids[0], copies=True, **{name + "_id": str(second.id)})
    for flow, copies in ((first, 0), (second, 3)):
        filters = {name: str(flow.id)}
        rows = editor.get(ROOT + "/index", params={"grouped": True, **filters}).json()
        assert [row["copies"] for row in rows["items"]] == ([copies] if copies else [])
        nested = editor.get(ROOT + "/index", params={"copies_of": ids[0], **filters})
        assert len(nested.json()["items"]) == copies


def test_rules_without_a_name_or_with_another_route_stay_apart(
    editor: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only rules that read the same and act the same share a row."""
    seed(db_session, test_user, 0, 4)
    tools = [
        t["id"]
        for t in editor.get(ROOT + "/directory", params={"kind": "tools"}).json()[
            "items"
        ]
        if t["name"].startswith("s0_lookup_")
    ]
    for tool, fields in zip(
        tools,
        (
            {"description": ""},
            {"description": ""},
            {"description": "Same words", "condition_expression": "args.a == 1"},
            {"description": "Same words", "condition_expression": "args.a == 2"},
        ),
        strict=False,
    ):
        draft: dict[str, Any] = {"ids": [tool], "action": "deny", **fields}
        review = editor.post(ROOT + "/review", json=draft)
        assert review.status_code == 200, review.text
        editor.post(
            ROOT + "/apply", json=dict(draft, revision=review.json()["revision"])
        ).raise_for_status()
    rows = editor.get(ROOT + "/index", params={"grouped": True}).json()["items"]
    assert [row["copies"] for row in rows] == [1, 1, 1, 1]


@pytest.mark.parametrize("lost", ["manage_tools", "manage_policies", "view_approvals"])
def test_changing_all_copies_needs_the_full_authority(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
    veto: set[str],
    lost: str,
) -> None:
    """The account authorizer refuses the group as it refuses one rule."""
    seed(db_session, test_user, 0, 3)
    data: dict[str, Any] = {
        "action": "deny",
        "pattern": "s0_lookup_*",
        "description": "Refused lookups",
    }
    review = editor.post(ROOT + "/review", json=data).json()
    ids = editor.post(
        ROOT + "/apply", json=dict(data, revision=review["revision"])
    ).json()["ids"]
    draft = dict(
        action="deny",
        description="Refused lookups",
        rule_id=ids[0],
        copies=True,
        remove=True,
    )
    revision = editor.post(ROOT + "/review", json=draft).json()["revision"]
    veto.add(lost)
    with _no_writes(db_session):
        assert editor.post(ROOT + "/review", json=draft).status_code == 403
        assert (
            editor.post(ROOT + "/apply", json=dict(draft, revision=revision))
        ).status_code == 403
    veto.clear()
    veto.add("view_policies")
    for params in ({"grouped": True}, {"copies_of": ids[0]}):
        assert editor.get(ROOT + "/index", params=params).status_code == 403


def test_caller_only_rule_in_both_indexes(
    editor: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A matching Allow remains discoverable even when everyone else is allowed."""
    from tests.api.test_tool_outcomes import rows_of

    server = _server(db_session, test_user.account_id)
    data = dict(
        ids=[f"{server.id}/refund"],
        action="allow",
        member_only=True,
        member_id=str(test_user.id),
        samples=[{}],
    )
    check = editor.post(ROOT + "/review", json=data).json()
    done = editor.post(ROOT + "/apply", json={**data, "revision": check["revision"]})
    assert done.status_code == 200, done.text
    from datetime import UTC, datetime
    from preloop.models.crud import crud_mcp_server

    crud_mcp_server.update(
        db_session, db_obj=server, obj_in={"last_scan_at": datetime.now(UTC)}
    )
    rows = rows_of(editor, server, coverage="with_rules")
    index = ROOT + "/index?grouped=true&defaults=false&q=pay_refund"
    page = editor.get(index).json()
    assert len(page["items"]) == 1, (page, rows)
    row = page["items"][0]
    assert row["caller"]["id"] == str(test_user.id)
    assert editor.get(index + "&count=true").json()["matched"] == 1
    assert rows["refund"]["caller_rules"][0]["id"] == row["id"]
    detail = editor.get(ROOT + "/detail", params={"rule_id": row["id"]}).json()
    assert detail["rules"][0]["caller"] == row["caller"]


@pytest.mark.parametrize("kind,name", [("builtin", "search"), ("agent", "Bash")])
def test_caller_on_disabled_tool(
    db_session: Session, test_user: models.User, kind: str, name: str
) -> None:
    """A disabled local tool cannot be allowed through a caller rule."""
    config = crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(
            account_id=str(test_user.account_id),
            tool_name=name,
            tool_source=kind,
            is_enabled=False,
        ),
    )
    rule = dict(
        id=str(uuid4()),
        caller=dict(kind="member", label="Member"),
        is_enabled=True,
        action="allow",
    )
    rows = console_rules.rule_index(
        db_session,
        test_user,
        count=False,
        callers={(kind, name): [rule]},
        grouped=True,
        q=name,
    )
    [row] = rows["items"]
    assert row["effect_reason"] == "tool_off"
    assert row["config_id"] == config.id


def test_long_caller_rule_name_keeps_the_list_working(
    db_session: Session, test_user: models.User
) -> None:
    """A caller rule may be named by a description longer than any tool name."""
    name = "Blocked for this member: " + "deletes data for good. " * 20
    rule = dict(
        id=str(uuid4()),
        caller=dict(kind="member", label="Member"),
        is_enabled=True,
        action="deny",
        description=name,
        condition_expression="args.x == '" + "y" * 400 + "'",
    )
    callers = {("builtin", "search"): [rule]}
    for sort in ("name", "source", "-source"):
        page = console_rules.rule_index(
            db_session,
            test_user,
            count=False,
            callers=callers,
            grouped=True,
            routing=True,
            defaults=False,
            sort=sort,
        )
        assert name in [row["name"] for row in page["items"]]
    counted = console_rules.rule_index(
        db_session,
        test_user,
        count=True,
        callers=callers,
        grouped=True,
        routing=True,
        defaults=False,
        q="deletes data for good",
    )
    assert counted["matched"] == 1


def test_classic_stopped_local_tools(editor: TestClient) -> None:
    """The stop covers both native and built-in tools."""
    with patch("preloop.services.kill_switch.tools_halted", return_value=True):
        for kind in ("builtin", "agent"):
            rows = editor.get("/api/v1/tools/summary", params={"source": kind}).json()
            assert rows and all(
                "Emergency stop" in (r["gateway_block"] or "") for r in rows
            )
