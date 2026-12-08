"""Offboard choices for flows using a sibling of the enrolled model."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.subscription_flow_use import flow_may_use_subscription
from tests.services.test_subscription_owner_flow_use import (
    _agent,
    _flow,
    _subscription_model,
)


@pytest.mark.parametrize("action", ["keep", "disable", "retarget", "invalid"])
def test_offboard_shared_login(
    client: TestClient, db_session: Session, test_user: models.User, action: str
) -> None:
    """Preview is read-only and the selected flow change accompanies archive."""
    account = test_user.account_id
    agent = _agent(db_session, account, test_user.id, "example")
    model = _subscription_model(db_session, account, agent)
    sibling = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=account,
        obj_in={
            "name": "Sibling",
            "provider_name": "openai",
            "model_identifier": "sibling",
            "credentials_secret_id": model.credentials_secret_id,
        },
    )
    sibling.owner_flow_use_user_id = test_user.id
    flow = _flow(db_session, account, test_user.id, sibling)
    flow.is_enabled = True
    replacement = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=account,
        obj_in={
            "name": "Replacement",
            "provider_name": "openai",
            "model_identifier": "replacement",
            "api_key": "example-key",
        },
    )
    db_session.commit()
    assert flow_may_use_subscription(db_session, flow, sibling)
    path = f"/api/v1/agents/{agent.id}"
    preview = client.get(f"{path}/offboard-flows")
    assert preview.status_code == 200
    plan = preview.json()
    assert [row["id"] for row in plan["flows"]] == [str(flow.id)]
    assert {row["id"] for row in plan["models"]} == {str(replacement.id)}
    assert flow.is_enabled and agent.lifecycle_state == "active"
    payload = {"lifecycle_action": "decommission"}
    if action != "keep":
        payload["offboard_flows"] = {
            "action": "retarget" if action == "invalid" else action,
            "flow_ids": [str(flow.id)],
            "model_id": str(uuid4() if action == "invalid" else replacement.id)
            if action != "disable"
            else None,
        }
    response = client.patch(path, json=payload)
    assert response.status_code == (422 if action == "invalid" else 200), response.text
    db_session.expire_all()
    assert agent.lifecycle_state == (
        "active" if action == "invalid" else "decommissioned"
    )
    assert flow.is_enabled == (action != "disable")
    assert flow.ai_model_id == (replacement.id if action == "retarget" else sibling.id)
    assert sibling.credentials_secret.status == "active"
    if action == "keep":
        assert flow_may_use_subscription(db_session, flow, sibling)


def test_retarget_connected_agent_and_routing_slots(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Replace only the selected agent and affected model IDs across routing slots."""
    from datetime import UTC, datetime

    account = test_user.account_id
    source = _agent(db_session, account, test_user.id, "source")
    destination = _agent(db_session, account, test_user.id, "destination")
    _agent(db_session, account, test_user.id, "offline")
    destination.control_last_heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    crud.crud_managed_agent_enrollment.create_for_agent(
        db_session,
        account_id=account,
        agent_id=destination.id,
        created_by_user_id=test_user.id,
        enrollment_type="cli_managed_config",
        validation_result={"control_channel_configured": True},
    )
    model = _subscription_model(db_session, account, source)
    replacement = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=account,
        obj_in={
            "name": "Replacement",
            "model_identifier": "replacement",
            "provider_name": "openai",
            "api_key": "example",
        },
    )
    flow = _flow(db_session, account, test_user.id, replacement)
    flow.agent_config = {
        "execution_path": "persistent",
        "target_agent_id": str(source.id),
        "retry_on_no_progress": {"enabled": True, "ai_model_id": str(model.id)},
        "model_by_label": [{"label": "complex", "ai_model_id": str(model.id)}],
        "model_routing": {
            "rules": [
                {
                    "id": "review",
                    "labels": {"any": ["review"]},
                    "ai_model_id": str(model.id),
                    "agent_type": "codex",
                }
            ]
        },
        "description": str(model.id),
    }
    db_session.commit()
    path = f"/api/v1/agents/{source.id}"
    plan = client.get(f"{path}/offboard-flows").json()
    assert [row["id"] for row in plan["agents"]] == [str(destination.id)]
    choice = {
        "offboard_flows": {
            "action": "retarget",
            "flow_ids": [str(flow.id)],
            "agent_id": str(destination.id),
            "model_id": str(replacement.id),
        }
    }
    response = client.patch(path, json=choice)
    assert response.status_code == 200, response.text
    db_session.refresh(flow)
    config = flow.agent_config
    assert config["target_agent_id"] == str(destination.id)
    assert config["retry_on_no_progress"]["ai_model_id"] == str(replacement.id)
    assert config["model_by_label"][0]["ai_model_id"] == str(replacement.id)
    assert config["model_routing"]["rules"][0]["ai_model_id"] == str(replacement.id)
    assert config["description"] == str(model.id)
    assert source.lifecycle_state == "active"


def test_only_reviewed_disabled_flows_allow_handback(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A reviewed enabled flow still protects the login until it is disabled."""
    agent = _agent(db_session, test_user.account_id, test_user.id, "source")
    model = _subscription_model(db_session, test_user.account_id, agent)
    flow = _flow(db_session, test_user.account_id, test_user.id, model)
    flow.is_enabled = True
    db_session.commit()
    path = f"/api/v1/ai-models/{model.id}/credentials/hand-back?agent_id={agent.id}"
    body = {
        "secret_id": str(model.credentials_secret_id),
        "mode": "discard",
        "disabled_flow_ids": [str(flow.id)],
    }
    assert client.post(path, json=body).status_code == 409
    updated = client.patch(
        f"/api/v1/agents/{agent.id}",
        json={"offboard_flows": {"action": "disable", "flow_ids": [str(flow.id)]}},
    )
    assert updated.status_code == 200
    assert client.post(path, json={**body, "disabled_flow_ids": []}).status_code == 409
    assert client.post(path, json=body).status_code == 200
    db_session.refresh(flow)
    assert not flow.is_enabled and flow.ai_model_id is None
    assert flow.agent_config["orphaned_model"]["id"] == str(model.id)


def test_legacy_wrapped_fallback_selects_sibling_by_identifier(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A hosted fallback in a wrapped configuration participates in offboard."""
    account = test_user.account_id
    source = _agent(db_session, account, test_user.id, "example")
    model = _subscription_model(db_session, account, source)
    sibling = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=account,
        obj_in={
            "name": "Shared",
            "provider_name": "openai",
            "model_identifier": "shared-fallback",
            "credentials_secret_id": model.credentials_secret_id,
        },
    )
    flow = _flow(db_session, account, test_user.id, model)
    flow.ai_model_id = None
    flow.agent_config = {
        "agent_config": {
            "harness_fallback": "fallback_server",
            "fallback_model_identifier": sibling.model_identifier,
        }
    }
    db_session.commit()
    plan = client.get(f"/api/v1/agents/{source.id}/offboard-flows").json()
    assert [row["id"] for row in plan["flows"] if row["uses_model"]] == [str(flow.id)]


def test_offboard_agent_picker_pages(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Continue past a page and accept an eligible replacement from a later page."""
    from datetime import UTC, datetime
    from unittest.mock import patch

    from preloop.services import agent_offboard_flows

    monkeypatch.setattr(agent_offboard_flows, "AGENT_PAGE_SIZE", 1)
    account = test_user.account_id
    source = _agent(db_session, account, test_user.id, "source")
    model = _subscription_model(db_session, account, source)
    flow = _flow(db_session, account, test_user.id, model)
    flow.ai_model_id = None
    flow.agent_config = {
        "execution_path": "persistent",
        "target_agent_id": str(source.id),
    }
    for index in range(2):
        target = _agent(db_session, account, test_user.id, f"target-{index}")
        target.control_last_heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
        crud.crud_managed_agent_enrollment.create_for_agent(
            db_session,
            account_id=account,
            agent_id=target.id,
            created_by_user_id=test_user.id,
            enrollment_type="cli_managed_config",
            validation_result={"control_channel_configured": True},
        )
    db_session.commit()
    path = f"/api/v1/agents/{source.id}"
    with patch.object(
        crud.crud_managed_agent_enrollment,
        "get_latest_for_agent_by_type",
        side_effect=AssertionError("per-agent enrollment lookup"),
    ):
        first = client.get(f"{path}/offboard-flows").json()
        assert len(first["agents"]) == 1 and first["next_agent_cursor"]
        second = client.get(
            f"{path}/offboard-flows",
            params={"agent_cursor": first["next_agent_cursor"]},
        ).json()
        assert len(second["agents"]) == 1 and second["next_agent_cursor"] is None
        target_id = second["agents"][0]["id"]
        assert target_id != first["agents"][0]["id"]
    result = client.patch(
        path,
        json={
            "offboard_flows": {
                "action": "retarget",
                "flow_ids": [str(flow.id)],
                "agent_id": target_id,
            }
        },
    )
    assert result.status_code == 200
    db_session.refresh(flow)
    assert flow.agent_config["target_agent_id"] == target_id
