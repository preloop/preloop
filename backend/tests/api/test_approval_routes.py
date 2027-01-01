"""Public route spellings, legacy aliases and seed upgrade boundaries."""

from importlib import import_module
from typing import Any
from uuid import uuid4

import pytest
import yaml
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.permission import (
    LEGACY_ROUTE_PERMISSION,
    ROUTE_PERMISSION,
    holds_permission,
)
from preloop.models.schemas.tool_configuration import ToolConfigurationUpdate
from preloop.route_fields import DEFAULT_ROUTE, LEGACY_DEFAULT, ROUTE_FIELDS
from preloop.services.policy.loader import export_policy_to_yaml
from preloop.services.policy.schema import PolicyDocument


@pytest.mark.parametrize("legacy", [False, True])
def test_route_operations(
    client: TestClient, test_user: models.User, legacy: bool
) -> None:
    """Exercise all seven operations and ensure aliases share the same records."""
    root = "/api/v1/approval-workflows" if legacy else "/api/v1/approval-routes"
    key = "workflow_type" if legacy else "route_type"
    creation = client.post(
        root,
        json={
            "name": "Review",
            key: "simple",
            "approval_type": "manual",
            "approver_user_ids": [str(test_user.id)],
        },
    )
    assert creation.status_code == 201, creation.text
    row = creation.json()
    assert row["agent_webhooks"] is True
    assert row["workflow_type"] == row["route_type"] == "simple"
    assert row["escalation_route_id"] == row["escalation_workflow_id"] is None
    item = root + "/" + row["id"]
    assert client.get(item).json()["id"] == row["id"]
    assert any(r["id"] == row["id"] for r in client.get(root).json())
    update = client.put(
        item,
        json={key: "simple", "description": "Review changes", "agent_webhooks": False},
    )
    assert update.status_code == 200, update.text
    assert client.get(item).json()["agent_webhooks"] is False
    assert update.json()["description"] == "Review changes"
    conflict = client.put(
        item, json={"workflow_type": "simple", "route_type": "consensus"}
    )
    assert conflict.status_code == 422
    assert conflict.json()["error_code"] == "approval_route_conflict"
    slack = client.post(
        root + "/slack-test", json={"workflow_id" if legacy else "route_id": row["id"]}
    )
    assert slack.status_code == 422
    assert slack.json()["error_code"] == "approval_webhook_missing"
    rotate = client.post(item + "/webhook-secret/rotate")
    assert rotate.status_code == 400
    assert rotate.json()["error_code"] == "approval_webhook_missing"
    assert client.delete(item).status_code == 200
    missing = client.get(item)
    assert missing.status_code == 404
    assert isinstance(missing.json()["detail"], str)
    assert missing.json()["error_code"] == "approval_route_not_found"


def test_openapi_aliases(client: TestClient) -> None:
    """Operation IDs remain unique and only the old contracts are deprecated."""
    schema = client.app.openapi()
    count = 0
    for path, methods in schema["paths"].items():
        if not path.startswith("/api/v1/approval-workflows"):
            continue
        for verb, old in methods.items():
            new = schema["paths"][
                path.replace("approval-workflows", "approval-routes")
            ][verb]
            assert old["deprecated"] and not new.get("deprecated")
            assert "approval_workflows" in old["operationId"]
            assert new["operationId"] == old["operationId"].replace("workflow", "route")
            assert new["tags"] == ["Approval routes"]
            count += 1
    assert count == 7
    for model in schema["components"]["schemas"].values():
        fields = model.get("properties", {})
        for old in fields.keys() & ROUTE_FIELDS.keys() - {"workflows"}:
            assert fields[old]["deprecated"]
            assert not fields[ROUTE_FIELDS[old]].get("deprecated")


def test_nullable_route_id() -> None:
    """A deliberate clear is distinct from an omitted value."""
    value = uuid4()
    for data in [
        {"approval_route_id": value},
        {"approval_workflow_id": value},
        {"approval_route_id": value, "approval_workflow_id": value},
    ]:
        model = ToolConfigurationUpdate.model_validate(data)
        assert model.model_dump(exclude_unset=True) == {"approval_workflow_id": value}
        assert model.model_dump(by_alias=True, exclude_unset=True) == {
            "approval_route_id": value,
            "approval_workflow_id": value,
        }
    with pytest.raises(ValidationError, match="Conflicting"):
        ToolConfigurationUpdate.model_validate(
            {"approval_route_id": value, "approval_workflow_id": None}
        )


@pytest.mark.parametrize("legacy", [False, True])
def test_policy_names(legacy: bool) -> None:
    """Exercise definitions, nested conditions, escalation and defaults."""
    key = "workflow" if legacy else "route"
    data: dict[str, Any] = {
        "metadata": {"name": "Example"},
        f"approval_{key}s": [
            {"name": "Review", f"escalation_{key}": "Team"},
            {"name": "Team"},
        ],
        "defaults": {f"default_approval_{key}": "Review"},
        "tools": [
            {
                "name": "create_issue",
                f"approval_{key}": "Review",
                "conditions": [
                    {
                        "expression": "true",
                        "action": "require_approval",
                        f"approval_{key}": "Team",
                    }
                ],
            }
        ],
    }
    policy = PolicyDocument.model_validate(data)
    text = export_policy_to_yaml(policy)
    assert "workflow" not in text
    exported = yaml.safe_load(text)
    assert exported["approval_routes"][0]["escalation_route"] == "Team"
    assert exported["tools"][0]["approval_route"] == "Review"
    assert exported["tools"][0]["conditions"][0]["approval_route"] == "Team"
    assert exported["defaults"]["default_approval_route"] == "Review"
    assert PolicyDocument.model_validate(exported) == policy
    for obj, field in [
        (data, "approval_routes"),
        (data["approval_" + key + "s"][0], "escalation_route"),
        (data["defaults"], "default_approval_route"),
        (data["tools"][0], "approval_route"),
    ]:
        other = field if legacy else field.replace("route", "workflow")
        obj[other] = None
        with pytest.raises(ValidationError, match="Conflicting"):
            PolicyDocument.model_validate(data)
        del obj[other]


def test_upgrade_and_downgrade(db_session: Session, test_user: models.User) -> None:
    """Keep grant IDs, skip edited defaults and never route to a named impostor."""
    migration = import_module(
        "preloop.models.alembic.versions.20270305_approval_routes"
    )
    account = str(test_user.account_id)
    routes = crud.crud_approval_workflow
    seed = routes.create(
        db_session,
        account_id=account,
        obj_in={
            "name": LEGACY_DEFAULT,
            "is_default": True,
            "description": migration._DESCRIPTION,
            "approver_user_ids": [str(test_user.id)],
        },
    )
    permission = crud.crud_permission.get_by_name(db_session, name=ROUTE_PERMISSION)
    assert permission
    permission_id = permission.id
    role = crud.crud_role.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Reviewers"}
    )
    crud.crud_role.assign_permission(
        db_session, role_id=role.id, permission_id=permission_id
    )
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration.downgrade()
        db_session.expire_all()
        assert permission.name == LEGACY_ROUTE_PERMISSION
        migration.upgrade()
        db_session.expire_all()
        assert seed.name == DEFAULT_ROUTE
        assert permission.name == ROUTE_PERMISSION
        assert [
            p.name for p in crud.crud_role.get_permissions(db_session, role_id=role.id)
        ] == [ROUTE_PERMISSION]
        assert (
            crud.crud_permission.get_by_name(
                db_session, name=LEGACY_ROUTE_PERMISSION
            ).id
            == permission_id
        )
        for name in (ROUTE_PERMISSION, LEGACY_ROUTE_PERMISSION):
            assert holds_permission(db_session, test_user, name)
        migration.downgrade()
        db_session.expire_all()
        assert (
            seed.name == LEGACY_DEFAULT and seed.description == migration._DESCRIPTION
        )
        seed.description = "Edited by a member"
        db_session.flush()
        migration.upgrade()
        db_session.expire_all()
        assert seed.name == LEGACY_DEFAULT and seed.description == "Edited by a member"
    default = routes.create(
        db_session,
        account_id=account,
        obj_in={
            "name": "New default",
            "is_default": True,
            "approver_user_ids": [str(test_user.id)],
        },
    )
    assert routes.get_by_name(db_session, account, LEGACY_DEFAULT) == default
    assert routes.preview_reference(db_session, account, name=LEGACY_DEFAULT) == default


def test_filter_aliases(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Old filter bookmarks and current requests select the same route."""
    from preloop.models.crud import console_preference

    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    value = str(uuid4())
    for path, key in [
        ("account/approval-readiness", "workflow_id"),
        ("mcp-servers/inventory", "workflow"),
        ("mcp-servers/inventory", "workflows"),
        ("console/rules/index", "workflow"),
    ]:
        endpoint = "/api/v1/" + path
        new = key.replace("workflow", "route")
        current = client.get(endpoint, params={new: value})
        previous = client.get(endpoint, params={key: value})
        assert current.status_code == previous.status_code == 200
        assert current.json() == previous.json()
        conflict = client.get(endpoint, params={new: value, key: str(uuid4())})
        assert conflict.status_code == 422
        assert conflict.json()["error_code"] == "approval_route_conflict"


def test_permission_lists() -> None:
    """An old profile and new grants expose the same actions without duplicates."""
    from preloop.models.crud.permission import public_permission_names

    for name in (ROUTE_PERMISSION, LEGACY_ROUTE_PERMISSION):
        grants = public_permission_names([name])
        assert set(grants) == {ROUTE_PERMISSION, LEGACY_ROUTE_PERMISSION}
        assert public_permission_names(grants) == grants
    assert public_permission_names([]) == []


def test_proposal_aliases() -> None:
    """Proposal models accept both ID spellings and reject ambiguity."""
    from preloop.api.endpoints.policy_proposals import (
        ModelEdit,
        ReviewedRule,
        ToolEdits,
    )

    value = uuid4()
    rule = dict(
        id=uuid4(),
        priority=1,
        action="require_approval",
        condition_expression=None,
        condition_type="cel",
        is_enabled=True,
    )
    for model, fields, key in [
        (ReviewedRule, rule, "approval_route_id"),
        (
            ToolEdits,
            {"operations": [{"op": "remove", "tool": "update", "index": 0}]},
            "route_id",
        ),
        (ModelEdit, {"op": "remove", "model_id": "sample"}, "route_id"),
    ]:
        legacy = key.replace("route", "workflow")
        for keys in [{key: value}, {legacy: value}, {key: value, legacy: value}]:
            parsed = model.model_validate({**fields, **keys})
            public = parsed.model_dump(by_alias=True)
            assert public[key] == public[legacy] == value
        with pytest.raises(ValidationError, match="Conflicting"):
            model.model_validate({**fields, key: value, legacy: None})
