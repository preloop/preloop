"""Contract tests for the console and management action catalogue."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import actions
from preloop.services.action_catalogue import (
    Action,
    ActionAccess,
    ActionBinding,
    catalogue_for,
    definitions,
    resolve_binding,
)
from preloop.services.action_dispatch import (
    AccessSample,
    InverseReceipt,
    action_for_operation,
    dialog_binding,
    evaluate_access_sample,
    preview_action,
    resolve_inverse,
    validate_dialog,
)
from preloop.services.policy_simulation import PolicyEvaluationRequest
from sqlalchemy.orm import Session


@pytest.fixture(scope="module")
def openapi() -> dict[str, Any]:
    """Load the published OSS contract independently of the live app."""
    path = Path(__file__).resolve().parents[3] / "openapi.yaml"
    document: dict[str, Any] = yaml.safe_load(path.read_text())
    return document


def test_complete_inventory(openapi: dict[str, Any]) -> None:
    """Check primary and related methods, operation ids and dialog schemas."""
    catalogue = definitions()
    assert catalogue.version == 2
    assert len({a.id for a in catalogue.actions}) == 86
    assert Counter(a.status for a in catalogue.actions) == {
        "existing": 83,
        "plugin-client": 3,
    }
    for action in catalogue.actions:
        assert action.phrases and action.sources and action.preview.sentence
        inputs = action.inputs
        assert inputs["additionalProperties"] is False
        assert set(inputs["required"]) <= inputs["properties"].keys()
        Draft202012Validator.check_schema({**inputs, "$defs": catalogue.definitions})
        for binding in (action, *action.related):
            method, path = binding.apply.split()
            operation = openapi["paths"].get(path, {}).get(method.lower())
            if binding.status != "existing":
                assert operation is None
                assert resolve_binding(binding, openapi) is None
                continue
            assert operation["operationId"] == binding.operation_id
            assert resolve_binding(binding, openapi) is not None, action.id


def test_extension_review_aliases(openapi: dict[str, Any]) -> None:
    """Only managers may open audited reads and reviewed decision actions."""
    read = catalogue_for(openapi, access("view_agents"))
    assert read.find("discovery.open") and read.find("extension.export")
    assert not read.find("extension.approve") and not read.find("content.compare")
    manage = catalogue_for(openapi, access("view_agents", "manage_agents"))
    assert manage.find("content.compare")
    assert manage.find("extension.pin") == manage.find("extension.decide")
    assert not manage.find("content.configure")
    assert not manage.find("inventory.configure")


def test_schedule_requires_review_and_project_access(openapi: dict[str, Any]) -> None:
    """Only publish the reviewed scheduling contract with all required rights."""
    action = entry("report.schedule")
    actor = access(*action.requires)
    assert catalogue_for(openapi, actor).find(action.id)
    assert not catalogue_for(openapi, access("edit_flows", "view_flows")).find(
        action.id
    )
    fields = [name for name in action.body_fields if name != "review"]
    incomplete = {"paths": installed(action, fields, action.operation_id or "")}
    assert not catalogue_for(incomplete, actor).find(action.id)


def test_endpoint_is_filtered_and_private(
    app: FastAPI,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    openapi: dict[str, Any],
) -> None:
    """Use the registered route and the real OSS capability providers."""
    response = client.get("/api/v1/actions")
    assert response.status_code == 200
    assert "private" in response.headers["cache-control"]
    data = response.json()
    assert data["visibility_revision"]
    assert data["version"] == 2
    ids = {action["id"] for action in data["actions"]}
    assert {"access.request", "flow.pause", "budget.set", "tracker.connect"} <= ids
    assert not ids.intersection(
        {
            "role.assign",
            "price.edit",
            "subaccount.create",
        }
    )
    assert {"flow.update", "flow.delete", "flow.retire", "flow.restore"} <= ids
    assert "period" in data["$defs"]
    assert "report.schedule" in ids
    assert data["$defs"]["weekday"]["maximum"] == 6
    installed_schema = actions.action_schema(app)
    for action in definitions().actions:
        for binding in (action, *action.related):
            assert resolve_binding(binding, installed_schema) == resolve_binding(
                binding, openapi
            )

    monkeypatch.setattr(actions, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        actions, "get_user_permissions", lambda *_: ["manage_own_agents"]
    )
    restricted = client.get("/api/v1/actions").json()
    assert restricted["visibility_revision"] != data["visibility_revision"]
    assert "flow.pause" not in {a["id"] for a in restricted["actions"]}
    assert "period" not in restricted["$defs"]
    assert "agent.create" not in {
        name for a in restricted["actions"] for name in a["aliases"]
    }

    monkeypatch.delitem(app.dependency_overrides, get_current_active_user)
    assert client.get("/api/v1/actions").status_code == 401


def access(*permissions: str, features: tuple[str, ...] = ()) -> ActionAccess:
    """Return a synthetic membership, defaulting to no role grants."""
    return ActionAccess(
        "account-1",
        "00000000-0000-4000-8000-000000000001",
        frozenset(permissions),
        frozenset(features),
    )


def entry(name: str) -> Action:
    """Look up an authored definition for a binding test."""
    return next(a for a in definitions().actions if a.id == name)


def test_bindings_detect_drift(openapi: dict[str, Any]) -> None:
    """No fallback to a different method, operation or unresolved request body."""
    for action in definitions().actions:
        for binding in (action, *action.related):
            if binding.status != "existing":
                continue
            method, path = binding.apply.split()
            operation = openapi["paths"][path][method.lower()]
            schema = {
                "paths": {
                    path: {method.lower(): dict(operation, operationId="different")}
                },
                "components": openapi["components"],
            }
            assert resolve_binding(binding, schema) is None
            if binding.body_fields:
                broken = {
                    **operation,
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/Missing"}
                            },
                        }
                    },
                }
                schema["paths"][path][method.lower()] = broken
                assert resolve_binding(binding, schema) is None
            if "{" in path or binding.query_fields:
                schema["paths"][path][method.lower()] = dict(operation, parameters=[])
                assert resolve_binding(binding, schema) is None


def test_missing_tracker_body_and_wrong_flow_method(openapi: dict[str, Any]) -> None:
    """Do not advertise undocumented registration or invent a retirement API."""
    actor = access("create_trackers", "edit_flows")
    paths = dict(openapi["paths"])
    register = dict(paths["/api/v1/trackers"]["post"])
    body = register.pop("requestBody")["content"]["application/json"]["schema"]
    assert body["properties"]["api_key"]["writeOnly"]
    paths["/api/v1/trackers"] = {"post": register}
    path = "/api/v1/flows/{flow_id}"
    paths[path] = {"patch": paths[path]["put"]}
    visible = catalogue_for({**openapi, "paths": paths}, actor)
    assert not visible.find("tracker.connect")
    assert not visible.find("flow.pause")
    assert not visible.find("flow.update")
    assert visible.find("flow.retire")
    paths.pop("/api/v1/flows/{flow_id}/retire")
    assert not catalogue_for({**openapi, "paths": paths}, actor).find("flow.retire")


def test_flow_review_needs_both_operations(openapi: dict[str, Any]) -> None:
    """A missing comparison hides Edit. Deletion has independent authority."""
    actor = access("edit_flows")
    allowed = catalogue_for(openapi, actor)
    assert allowed.find("flow.update") and not allowed.find("flow.delete")
    paths = dict(openapi["paths"])
    paths.pop("/api/v1/flows/{flow_id}/edit-preview")
    visible = catalogue_for({**openapi, "paths": paths}, actor)
    assert not visible.find("flow.update")
    assert visible.find("flow.pause")
    assert not catalogue_for(openapi, access("view_flows")).find("flow.update")


def installed(binding: ActionBinding, fields: list[str], key: str) -> dict[str, Any]:
    """Describe the method independently of whether a feature is enabled."""
    method, path = binding.apply.split()
    operation: dict[str, Any] = {
        "operationId": key,
        "parameters": [
            {"in": "path", "name": name, "schema": {"type": "string"}}
            for name in re.findall(r"{(\w+)}", path)
        ],
    }
    if fields:
        operation["requestBody"] = {
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {name: {"type": "string"} for name in fields},
                    },
                }
            }
        }
    return {path: {method.lower(): operation}}


@pytest.mark.parametrize(
    ("name", "feature", "fields"),
    [
        ("role.assign", "rbac", ["role_id"]),
        (
            "price.edit",
            "model_price_overrides",
            [
                "model_alias",
                "input_price_per_1k",
                "output_price_per_1k",
                "effective_from",
            ],
        ),
        ("subaccount.create", "account_hierarchy", ["name"]),
    ],
)
def test_optional_routes_require_schema_and_rights(
    name: str,
    feature: str | None,
    fields: list[str],
) -> None:
    """An extension flag, client or permission alone does not publish an action."""
    action = entry(name)
    actor = access(*action.requires, features=(feature,) if feature else ())
    schema = {"paths": installed(action, ["unrelated"], "optional")}
    assert catalogue_for(schema, actor).find(name) is None
    schema["paths"] = installed(action, fields, "optional")
    if feature:
        assert catalogue_for(schema, access(*action.requires)).find(name) is None
    if action.requires:
        assert (
            catalogue_for(schema, replace(actor, permissions=frozenset())).find(name)
            is None
        )
    result = catalogue_for(schema, actor).find(name)
    assert result and result.operation_id == "optional"
    assert not result.related and not result.undo
    prices = {"model": actor.user_id, "effective": "2026-01-01", "input": "1"}
    if name == "price.edit":
        with pytest.raises(PermissionError):
            dialog_binding(
                catalogue_for(schema, actor),
                "price.set",
                prices,
                existing_override=True,
            )
    if action.related:
        related = action.related[0]
        schema["paths"].update(
            installed(related, fields if name == "price.edit" else [], "related")
        )
        result = catalogue_for(schema, actor).find(name)
        assert result and result.related[0].operation_id == "related"
        assert bool(result.undo) == (name == "role.assign")
        if name == "price.edit":
            available = catalogue_for(schema, actor)
            assert action_for_operation(available, "related", {}) == result
            assert (
                dialog_binding(available, "price.set", prices, existing_override=True)
                == result.related[0]
            )


def test_connection_sign_in_never_issues_a_key(openapi: dict[str, Any]) -> None:
    """Keep local sign-in and the two issuance routes independent."""
    actor = access("manage_own_agents")
    visible = catalogue_for(openapi, actor)
    fields = {"agent": actor.user_id, "path": "tools", "auth": "signin"}
    assert dialog_binding(visible, "agent.connect", fields) is None
    key = dialog_binding(visible, "agent.connect", {**fields, "auth": "key"})
    assert key and key.apply == "POST /api/v1/agents/{agent_id}/credentials"
    fields["auth"] = "ci"
    with pytest.raises(ValueError):
        dialog_binding(visible, "agent.connect", fields)
    admin = catalogue_for(openapi, access("manage_own_agents", "ci.can_manage"))
    ci = dialog_binding(admin, "agent.connect", fields)
    assert ci and ci.apply == "POST /api/v1/ci-identities/{principal_id}/keys"


def test_permission_intersection_and_visibility_revision(
    openapi: dict[str, Any],
) -> None:
    """A broader entry point cannot add rights, undo or related operations."""
    actor = access("manage_own_agents", "manage_tools", "create_flows", "invite_users")
    visible = catalogue_for(openapi, actor)
    assert visible.find("agent.add") and not visible.find("agent.create")
    assert visible.find("rule.create") and not visible.find("rule.derive")
    assert not visible.find("person.invite")
    assert not visible.find("review.setup")
    flow = visible.find("flow.create")
    assert flow and not flow.undo
    connect = visible.find("agent.connect")
    assert connect and not connect.related
    assert "ci" not in connect.inputs["properties"]["auth"]["enum"]
    for change in (
        replace(actor, account_id="another"),
        replace(actor, user_id="another"),
        replace(actor, features=frozenset(["user_management"])),
        replace(actor, permissions=actor.permissions | {"manage_agents"}),
    ):
        assert (
            catalogue_for(openapi, change).visibility_revision
            != visible.visibility_revision
        )
    assert catalogue_for(openapi, actor) == visible
    elevated = access(
        *actor.permissions,
        "manage_agents",
        "view_approvals",
        "ci.can_manage",
        "tool_sets.can_manage",
        "edit_flows",
    )
    allowed = catalogue_for(openapi, elevated)
    assert allowed.find("agent.create") is allowed.find("agent.add")
    assert allowed.find("rule.derive") is allowed.find("rule.create")
    assert not catalogue_for(openapi, access("manage_agents")).find("agent.create")
    extended = allowed.find("agent.connect")
    assert extended and len(extended.related) == 2
    assert "ci" in extended.inputs["properties"]["auth"]["enum"]
    assert "ci" not in connect.inputs["properties"]["auth"]["enum"]


def test_conditional_inputs_and_aliases(openapi: dict[str, Any]) -> None:
    """Grant variants require their own permissions and scoped references."""
    actor = access(
        "manage_tools",
        "create_teams",
        "invite_users",
        "manage_own_agents",
        features=("team_management",),
    )
    visible = catalogue_for(openapi, actor)
    validate_dialog(visible, "team.create", {"name": "Support", "members": []})
    with pytest.raises(ValueError):
        validate_dialog(
            visible, "team.create", {"name": "Support", "members": [actor.user_id]}
        )
    with pytest.raises(ValueError):
        validate_dialog(
            visible,
            "person.invite",
            {"email": "member@example.com", "role": actor.user_id},
        )
    validate_dialog(visible, "person.invite", {"email": "member@example.com"})
    with pytest.raises(ValueError):
        validate_dialog(
            visible,
            "agent.add",
            {
                "owner": "00000000-0000-4000-8000-000000000002",
                "kind": "service",
                "name": "Reporter",
                "read_only": True,
            },
        )
    rule = {
        "name": "Writes",
        "tools": ["update"],
        "decision": "hold",
        "match": {"field": "amount", "comparison": "gt", "value": "5"},
    }
    with pytest.raises(PermissionError):
        validate_dialog(visible, "rule.derive", rule)
    with pytest.raises(ValueError, match="source call"):
        validate_dialog(visible, "rule.fromcall", rule)
    assert (
        validate_dialog(
            visible, "rule.fromcall", {**rule, "source_call": actor.user_id}
        ).id
        == "rule.create"
    )
    with pytest.raises(ValueError):
        validate_dialog(visible, "rule.create", {**rule, "account_id": "another"})
    with pytest.raises(ValueError):
        validate_dialog(
            visible, "rule.create", {**rule, "match": {"comparison": "invalid"}}
        )


@pytest.mark.parametrize(
    ("name", "effect", "expected"),
    [
        ("flow.update", {"prompt_template": "Check the change"}, "flow.update"),
        ("flow.update", {"is_retired": True}, None),
        ("flow.retire", {"config_revision": 5}, "flow.retire"),
        ("flow.restore", {"config_revision": 6}, "flow.restore"),
        ("flow.delete", {}, "flow.delete"),
        ("flow.pause", {"is_enabled": False}, "flow.pause"),
        ("flow.pause", {"is_enabled": True}, "flow.resume"),
        ("flow.pause", {"is_enabled": 0}, None),
        ("flow.pause", {"is_enabled": False, "name": "Other"}, None),
        ("rule.create", {"action": "allow"}, "rule.create"),
        ("rule.disable", {"is_enabled": True}, "rule.enable"),
        ("agent.pause", {"lifecycle_action": "resume"}, "agent.resume"),
        (
            "proposal.accept",
            {"decision": "reject", "note": "Keep it."},
            "proposal.reject",
        ),
        (
            "proposal.reject",
            {"decision": "accept", "note": "Use it."},
            "proposal.accept",
        ),
        ("proposal.accept", {"decision": "accept"}, None),
        ("governor.edit", {}, "governor.open"),
        ("agent.pause", {"display_name": "Reviewer"}, "agent.rename"),
        ("agent.pause", {"display_name": "Reviewer", "owner_user_id": "another"}, None),
        ("access.give", {"tool_set_id": None}, "access.revoke"),
        ("runner.pause", {"paused": False}, "runner.resume"),
        ("run.stop", {"command": "continue"}, None),
        ("agent.connect", {"name": "Reporter"}, "credential.issue"),
        (
            "flow.create",
            {"git_clone_config": {"platform_review": {"enabled": True}}},
            None,
        ),
        (
            "review.setup",
            {"git_clone_config": {"platform_review": {"enabled": True}}},
            "review.setup",
        ),
    ],
)
def test_select_by_effect(
    openapi: dict[str, Any],
    name: str,
    effect: dict[str, Any],
    expected: str | None,
) -> None:
    """A shared operation is insufficient to identify a specific action."""
    action = entry(name)
    assert action.operation_id
    visible = catalogue_for(openapi, access(*action.requires))
    match = action_for_operation(visible, action.operation_id, effect)
    assert (match.id if match else None) == expected


SAMPLE = AccessSample(
    call="Edit issue",
    sign_in="Personal sign-in",
    rule="Review writes",
    decider="Reviewer",
    decision="require_approval",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["allow", "deny", "require_approval"])
async def test_access_sample_runs_the_rule_without_dispatch(decision: str) -> None:
    """The real draft evaluator needs no model, persistence or external call."""
    db = Mock(spec=Session)
    request = PolicyEvaluationRequest.model_validate(
        {
            "name": "edit_issue",
            "args": {"body": "private input"},
            "draft_rule": {"action": decision},
        }
    )
    sample = await evaluate_access_sample(
        request,
        db=db,
        account_id=UUID(int=1),
        user_id=UUID(int=2),
        sign_in="Personal sign-in",
        decider="Reviewer",
    )
    assert sample.decision == decision
    assert sample.call == "edit_issue"
    assert "private input" not in sample.model_dump_json()
    assert not db.mock_calls


def test_shared_consequences(openapi: dict[str, Any]) -> None:
    """Check the same eight resolved examples as the browser tests."""
    path = (
        Path(__file__).resolve().parents[3]
        / "frontend/src/services/action-preview.cases.json"
    )
    cases = json.loads(path.read_text())
    assert {case["id"] for case in cases} == {
        "person.invite",
        "access.give",
        "agent.connect",
        "server.connect",
        "rule.create",
        "flow.pause",
        "review.setup",
        "budget.set",
    }
    for case in cases:
        action = entry(case["id"])
        actor = access(*action.requires, features=("rbac", "team_management"))
        projected = catalogue_for(openapi, actor).find(action.id)
        assert projected and projected.preview.model_dump() == case["preview"]
        assert projected.addable == case["addable"]
        assert case["phrase"] in projected.phrases
        samples = (SAMPLE,) if action.preview.what_this_allows else ()
        preview = preview_action(projected, case["resolved"], samples)
        assert preview.sentence == case["sentence"]
        assert preview.samples == samples


def test_every_consequence_requires_resolved_fields_and_access() -> None:
    """All templates require explicit values and grants require evaluated samples."""
    for action in definitions().actions:
        values = {
            name: name for name in re.findall(r"{(\w+)}", action.preview.sentence)
        }
        assert values
        assert "{" not in preview_action(action, values, (SAMPLE,)).sentence
        with pytest.raises(ValueError, match="Unresolved"):
            preview_action(action, {}, (SAMPLE,))
        if action.preview.what_this_allows:
            with pytest.raises(ValueError, match="Missing access"):
                preview_action(action, values)
        for inverse in action.undo:
            assert inverse.target in {a.id for a in definitions().actions} | {
                r.apply for r in action.related
            }
            assert inverse.until_accepted or inverse.seconds == 600
    with pytest.raises(ValueError):
        preview_action(entry("flow.pause"), {"flow": "  "})
    with pytest.raises(ValueError):
        preview_action(entry("flow.pause"), {"flow": "Reviewer"}, (SAMPLE,) * 6)


def test_inverse_deadline_scope_and_reauthorization(openapi: dict[str, Any]) -> None:
    """No undo after expiry, a new target version, role loss or a rule refusal."""
    changed = datetime(2026, 1, 1, tzinfo=UTC)
    actor = access("edit_flows")
    receipt = InverseReceipt(
        actor.account_id,
        actor.user_id,
        "flow.pause",
        "flow.resume",
        "flow-1",
        "1",
        changed,
    )
    authorize = Mock(return_value=True)

    def check(
        seconds: int, current: ActionAccess = actor, version: str = "1"
    ) -> ActionBinding | None:
        return resolve_inverse(
            receipt,
            now=changed + timedelta(seconds=seconds),
            current_version=version,
            access=current,
            openapi=openapi,
            reauthorize=authorize,
        )

    assert not check(-1)
    assert not check(600)
    assert not check(1, access())
    assert not check(1, replace(actor, account_id="other"))
    assert not check(1, replace(actor, user_id="other"))
    assert not check(1, version="2")
    authorize.assert_not_called()
    binding = check(599)
    assert binding and binding.apply == entry("flow.resume").apply
    authorize.assert_called_once_with(binding, "flow-1")
    authorize.return_value = False
    assert not check(599)


def test_invitation_undo_is_only_for_pending_invites(openapi: dict[str, Any]) -> None:
    """Acceptance closes cancellation even when the caller can still invite."""
    changed = datetime(2026, 1, 1, tzinfo=UTC)
    actor = access("invite_users", features=("user_management",))
    receipt = InverseReceipt(
        actor.account_id,
        actor.user_id,
        "person.invite",
        "invitation.cancel",
        "invite-1",
        "1",
        changed,
    )
    for pending in (True, False):
        inverse = resolve_inverse(
            receipt,
            now=changed + timedelta(days=1),
            current_version="1",
            access=actor,
            openapi=openapi,
            reauthorize=lambda *_: True,
            invitation_pending=pending,
        )
        assert bool(inverse) == pending


def test_personal_signin_and_rule_suggestions(openapi: dict[str, Any]) -> None:
    """Personal setup and routed suggestions grant no management operations."""
    member = catalogue_for(openapi, access(features=("interactive_member",)))
    personal = member.find("connection.signin")
    assert personal and personal.apply == "GET /api/v1/agents/connections/setup"
    assert not personal.held_for_agent and not personal.related
    assert not member.find("agent.connect")
    assert not catalogue_for(openapi, access()).find("connection.signin")
    reviewer = catalogue_for(openapi, access("view_approvals", "decide_approvals"))
    assert reviewer.find("rule.propose") and not reviewer.find("rule.derive")
    assert not reviewer.find("rule.create")
    manager = catalogue_for(openapi, access("view_approvals", "manage_tools"))
    assert manager.find("rule.derive") is manager.find("rule.create")
    assert not manager.find("rule.propose")


def test_route_actions_keep_workflow_search_phrases() -> None:
    """Both vocabularies find the same actions."""
    actions = {action.id: action for action in definitions().actions}
    create = actions["workflow.create"]
    edit = actions["workflow.edit"]
    assert create.title == "Create approval route"
    assert edit.title == "Edit approval route"
    assert {
        "create workflow",
        "add an approval workflow",
        "create route",
        "add an approval route",
    } <= set(create.phrases)
    assert {"edit workflow", "edit route"} <= set(edit.phrases)
