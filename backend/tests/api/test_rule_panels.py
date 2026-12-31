"""Contracts for the scoped Rules panels."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_policy_snapshot,
    rule_panels,
    tool_registry,
)
from preloop.models.crud.base import CRUDBase
from preloop.plugins.base import get_plugin_manager
from tests.api.test_tool_inventory import seed

REGISTRY = "/api/v1/tools/registry/directory"
POLICY = "/api/v1/policies"
DRAFT = """version: '1.0'
metadata:
  name: Example
sensitive_data:
  rules:
    - id: payment
      'on': [tool.args]
      types: [email]
      action: redact
"""


def test_registry_boundaries_and_stale_decision(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """Ties cross a cursor once, and new observations leave decisions stable."""

    def observe(label: str) -> None:
        tool_registry.get_or_create_seen(
            db_session,
            account_id=test_user.account_id,
            source="mcp",
            server_label=label,
            server_id=None,
            agent_id=None,
            tool_name="refund",
        )

    for label in ("billing", "archive", "billing backup"):
        observe(label)
    args = {"q": "billing", "state": "pending", "sort": "name"}
    assert client.get(REGISTRY, params={**args, "count": True}).json() == {
        "matched": 2,
        "total": 3,
        "pending": 3,
    }
    page = client.get(REGISTRY, params={**args, "limit": 1}).json()
    entry = page["items"][0]
    last = client.get(REGISTRY, params={**args, "cursor": page["nextCursor"]}).json()
    assert last["nextCursor"] is None
    assert len(last["items"]) == 1 and last["items"][0]["id"] != entry["id"]
    observe(entry["server_label"])
    path = f"/api/v1/tools/registry/{entry['id']}/decision"
    payload = {"state": "approved", "expected_revision": entry["revision"]}
    assert client.post(path, json=payload).status_code == 200
    assert client.post(path, json={**payload, "state": "denied"}).status_code == 409
    counts = client.get(REGISTRY, params={**args, "count": True}).json()
    assert counts == {"matched": 1, "total": 3, "pending": 2}
    decided = client.get(REGISTRY, params={"state": "approved", "count": True})
    assert decided.json() == {"matched": 1, "total": 3, "pending": 2}


def test_data_editor_reads_only_its_section(client: TestClient) -> None:
    """Opening the editor must not walk tools or routes."""
    with patch(
        "preloop.api.endpoints.policies.export_current_policy",
        side_effect=AssertionError("full catalogue"),
    ):
        response = client.get(POLICY + "/current?data_only=true")
    assert response.status_code == 200
    assert response.json()["baseline"].startswith("data:")
    section = response.json()
    assert "tools:" not in section["text"]
    files = {"file": ("policy.yaml", section["text"])}
    for baseline, expected in ((section["baseline"], 200), ("data:old", 409)):
        review = client.post(
            POLICY + "/review", files=files, data={"baseline": baseline}
        )
        assert review.status_code == expected, review.text


def test_review_binds_draft_and_current_revision(client: TestClient) -> None:
    """A changed file or baseline needs a new review, even without a snapshot."""
    files = {"file": ("policy.yaml", DRAFT)}
    review = client.post(POLICY + "/review", files=files)
    assert review.status_code == 200, review.text
    impact = review.json()
    assert impact["changes"] and impact["revision"]
    form = {"expected_revision": impact["revision"]}
    changed = {"file": ("policy.yaml", DRAFT.replace("payment", "private"))}
    assert (
        client.post(POLICY + "/apply-reviewed", files=changed, data=form).status_code
        == 409
    )
    result = client.post(POLICY + "/apply-reviewed", files=files, data=form)
    assert result.status_code == 200, result.text
    assert (
        client.post(POLICY + "/apply-reviewed", files=files, data=form).status_code
        == 409
    )
    assert client.get(
        POLICY + "/sensitive-data/directory?count=true&state=tool.args"
    ).json() == {"matched": 1, "total": 1}
    assert (
        client.get(POLICY + "/sensitive-data/directory?state=model.request").json()[
            "items"
        ]
        == []
    )
    assert client.get(POLICY + "/history?count=true").json()["matched"] == 1


def test_file_errors_withhold_values_and_unknown_sections(client: TestClient) -> None:
    """Validation never returns untrusted data from a parser or diff."""
    for draft in ["metadata: [private-example", DRAFT + "overlay: private-example"]:
        response = client.post(
            POLICY + "/review", files={"file": ("policy.yaml", draft)}
        )
        assert response.status_code == 422
        assert "private-example" not in response.text
        if "overlay" in draft:
            assert f"on line {len(draft.splitlines())}" in response.text


def test_exact_route_and_scope(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """Compare visible routes by server and prefixed name, even for duplicates."""
    server = seed(db_session, test_user, 1, 2)
    seed(db_session, test_user, 2, 1)
    tool_registry.get_or_create_seen(
        db_session,
        account_id=test_user.account_id,
        source="mcp",
        server_id=server.id,
        server_label=None,
        agent_id=None,
        tool_name="lookup_000",
    )
    result = client.get(REGISTRY, params={"server": str(server.id)}).json()
    assert result["items"][0]["coverage"] == "no_rules"
    draft = DRAFT + "      scope: {servers: [Server 1], tools: [s1_lookup_000]}\n"
    preview = client.post(POLICY + "/review", files={"file": ("policy.yaml", draft)})
    assert preview.status_code == 200, preview.text
    change = preview.json()["changes"][0]
    assert change["routes"]["matched"] == 1
    assert change["routes"]["excluded"] == 2
    assert change["routes"]["examples"] == ["Server 1 / s1_lookup_000"]


def test_recheck_principals_and_restore(client: TestClient) -> None:
    """Reject changed bindings and review the reverse diff before restoring."""
    files = {"file": ("policy.yaml", DRAFT)}
    review = client.post(POLICY + "/review", files=files).json()
    form = {"expected_revision": review["revision"]}
    with patch.object(
        rule_panels,
        "principal_scope",
        return_value={"users": [("another", None, None)]},
    ):
        assert (
            client.post(POLICY + "/apply-reviewed", files=files, data=form).status_code
            == 409
        )
    assert (
        client.post(POLICY + "/apply-reviewed", files=files, data=form).status_code
        == 200
    )
    version = client.get(POLICY + "/current").json()["version"]
    files = {"file": ("policy.yaml", DRAFT.replace("redact", "deny"))}
    review = client.post(POLICY + "/review", files=files).json()
    assert (
        client.post(
            POLICY + "/apply-reviewed",
            files=files,
            data={"expected_revision": review["revision"]},
        ).status_code
        == 200
    )
    previous = {"version_id": version["id"]}
    preview = client.post(POLICY + "/review", data=previous).json()
    assert preview["changes"][0]["effect"] == "redact"
    restored = client.post(
        POLICY + "/apply-reviewed",
        data={**previous, "expected_revision": preview["revision"]},
    )
    assert restored.status_code == 200, restored.text
    assert client.get(POLICY + "/current").json()["version"]["id"] == version["id"]


def test_prune_checks_exact_list_and_pages(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """A page boundary does not change totals or the exact retention preview."""
    for number in range(1, 53):
        crud_policy_snapshot.create(
            db_session,
            obj_in={
                "account_id": test_user.account_id,
                "version_number": number,
                "created_at": datetime.now(timezone.utc) - timedelta(days=120),
                "is_active": number == 2,
                "tag": "pinned" if number == 1 else None,
                "snapshot_data": {"metadata": {"name": "private-example"}},
            },
            commit=False,
        )
    first = client.get(POLICY + "/history").json()
    assert len(first["items"]) == 50 and "private-example" not in str(first)
    last = client.get(
        POLICY + "/history", params={"cursor": first["nextCursor"]}
    ).json()
    assert [r["version_number"] for r in last["items"]] == [2, 1]
    assert client.get(POLICY + "/history?count=true").json()["total"] == 52
    path = POLICY + "/prune-plan"
    plan = {"older_than_days": 90, "keep_count": 48}
    assert client.post(path, json=plan).json() == [4, 3]
    assert client.post(path, json={**plan, "expected": [3]}).status_code == 409
    assert client.post(path, json={**plan, "expected": [4, 3]}).json() == [4, 3]
    assert client.get(POLICY + "/history?count=true").json()["total"] == 50


def test_access_plugin_gating_and_inheritance(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """Filter ancestor rules by resource and never offer to edit them locally."""
    path = POLICY + "/access-directory"
    draft = {
        "name": "Shared resources",
        "effect": "permit",
        "actions": ["resource:view"],
        "resource_type": "mcp_server",
    }
    plugin = get_plugin_manager()
    with patch.object(plugin, "get_enabled_features", return_value={"features": {}}):
        assert client.get(path).status_code == 404
        assert client.post(POLICY + "/access-preview", json=draft).status_code == 404
    parent = crud_account.create(db_session, obj_in={"organization_name": "Parent"})
    child = crud_account.get(db_session, id=test_user.account_id)
    assert child
    crud_account.update(
        db_session,
        db_obj=child,
        obj_in={
            "hierarchy_depth": 1,
            "hierarchy_path": [parent.id, child.id],
            "root_account_id": parent.id,
            "parent_account_id": parent.id,
        },
    )
    resource = str(uuid4())
    for name, scope, selector in (
        ("Restricted", "subaccounts", {}),
        ("Private", "self", {}),
        ("Other", "subaccounts", {"ids": [str(uuid4())]}),
    ):
        CRUDBase(models.AccessRule).create(
            db_session,
            obj_in={
                **draft,
                "account_id": parent.id,
                "name": name,
                "scope": scope,
                "effect": "forbid",
                "resource_selector": selector,
            },
        )
    with patch.object(
        plugin, "get_enabled_features", return_value={"features": {"abac_rules": True}}
    ):
        query = {"resource_type": "mcp_server", "resource_id": resource}
        result = client.get(path, params=query).json()
        assert [r["name"] for r in result["items"]] == ["Restricted"]
        row = result["items"][0]
        assert row["inherited"] and not row["editable"]
        assert client.get(path, params={**query, "count": True}).json() == {
            "matched": 1,
            "total": 2,
        }
        preview = client.post(POLICY + "/access-preview", json=draft)
        assert preview.status_code == 200, preview.text
        assert sorted(preview.json()["forbids"]) == ["Other", "Restricted"]


def test_workflow_rights_checked_on_reviewed_upload(client: TestClient) -> None:
    """A policy write cannot bypass workflow management authorization."""
    from fastapi import HTTPException

    files = {"file": ("policy.yaml", DRAFT + "approval_workflows:\n  - name: Review\n")}
    preview = client.post(POLICY + "/review", files=files)
    assert preview.status_code == 200, preview.text
    assert "manage_approval_routes" in preview.json()["requires"]
    with patch(
        "preloop.api.endpoints.policies._require_timeout_workflow_permission",
        side_effect=HTTPException(403, "Denied"),
    ):
        result = client.post(
            POLICY + "/apply-reviewed",
            files=files,
            data={"expected_revision": preview.json()["revision"]},
        )
    assert result.status_code == 403
    assert client.get(POLICY + "/history?count=true").json()["total"] == 0


def test_stored_records_require_current_rules(client: TestClient) -> None:
    """A stale preview must stop a rewrite before the first record."""
    path = POLICY + "/sensitive-data/apply-to-stored"
    with patch(
        "preloop.services.sensitive_data.stored_rows.apply_to_stored_rows"
    ) as write:
        response = client.post(
            path,
            json={
                "expected_baseline": "outdated",
                "dry_run": False,
                "stores": ["audit_log"],
            },
        )
        assert response.status_code == 409, response.text
        write.assert_not_called()


def test_reviewed_file_handles_concurrent_policy_writes(client: TestClient) -> None:
    """A busy account needs a retry and must not consume the reviewed file."""
    files = {"file": ("policy.yaml", DRAFT)}
    busy = OperationalError(None, None, Mock(sqlstate="55P03"))
    with patch.object(rule_panels, "lock_review", side_effect=busy) as lock:
        review = client.post(POLICY + "/review", files=files)
        lock.assert_not_called()
        form = {"expected_revision": review.json()["revision"]}
        result = client.post(POLICY + "/apply-reviewed", files=files, data=form)
    assert result.status_code == 409
    assert result.headers["Retry-After"] == "1"
    assert client.get(POLICY + "/history?count=true").json()["total"] == 0
    assert (
        client.post(POLICY + "/apply-reviewed", files=files, data=form).status_code
        == 200
    )


def test_defaults_only_review(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Apply just the reviewed defaults, preserving workflows and file versions."""
    from tests.api.console_inbox_support import workflow

    route = workflow(db_session, test_user, users=[test_user.id])
    db_session.commit()
    current = POLICY + "/current?defaults_only=true"
    initial = client.get(current).json()
    assert initial["baseline"] == client.get(POLICY + "/current").json()["baseline"]
    assert route.name not in initial["text"]
    draft = (
        "version: '1.0'\nmetadata: {name: Example}\ndefaults:\n"
        "  unknown_tools: deny\n  require_approval_for_new_tools: true\n"
        f"  default_approval_workflow: {route.name}\n"
    )
    files = {"file": ("policy.yaml", draft)}
    review = client.post(
        POLICY + "/review", files=files, data={"baseline": initial["baseline"]}
    )
    assert review.status_code == 200, review.text
    impact = review.json()
    assert impact["requires"] == ["manage_policies"]
    assert client.get(current).json()["baseline"] == initial["baseline"]
    applied = client.post(
        POLICY + "/apply-reviewed",
        files=files,
        data={"expected_revision": impact["revision"]},
    )
    assert applied.status_code == 200, applied.text
    result = client.get(current).json()
    assert "unknown_tools: deny" in result["text"]
    assert "require_approval_for_new_tools: true" in result["text"]
    assert route.name in result["text"] and "approval_workflows:" not in result["text"]
    assert result["version"]["version_number"] == applied.json()["version"]
    assert client.get(POLICY + "/history?count=true").json()["matched"] == 1
    with patch("preloop.api.endpoints.console_rules.may", return_value=False):
        hidden = client.get(current).json()
        assert hidden["can_view_workflows"] is False
        assert route.name not in hidden["text"]


def test_current_file_links_follow_export_order(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Rule ids accompany the masked YAML in condition priority order."""
    import yaml

    config = models.ToolConfiguration(
        account_id=test_user.account_id, tool_name="lookup", tool_source="mcp"
    )
    db_session.add(config)
    db_session.flush()
    rules = [
        models.ToolAccessRule(
            account_id=test_user.account_id,
            tool_configuration_id=config.id,
            description="Review",
            action="deny",
            is_enabled=True,
            priority=priority,
        )
        for priority in (2, 1)
    ]
    db_session.add_all(rules)
    db_session.flush()
    current = client.get(POLICY + "/current").json()
    tools = yaml.safe_load(current["text"])["tools"]
    index = next(i for i, tool in enumerate(tools) if tool["name"] == "lookup")
    assert current["rule_ids"][index] == [str(r.id) for r in reversed(rules)]
    assert str(rules[0].id) not in current["text"]
