"""Apply a preset to an existing flow (POST /flows/{id}/apply-preset)."""

from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_flow
from preloop.models.schemas.flow import FlowCreate

FLOWS = "/api/v1/flows"


@pytest.fixture(autouse=True)
def account_owner(db_session: Session, test_user: Any) -> Any:
    """Make the caller the account's primary user, whom the OSS check admits."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.flush()
    return account


def _flow(db: Session, account_id: Any, name: str, **extra: Any) -> Any:
    fields: dict[str, Any] = dict(
        name=name,
        description="Reviews the day's changes",
        prompt_template="Old prompt",
        agent_type="codex",
        agent_config={"limits": {"max_turns": 40}},
        allowed_mcp_servers=[],
        allowed_mcp_tools=[],
    )
    fields.update(extra)
    flow = crud_flow.create(db, account_id=account_id, flow_in=FlowCreate(**fields))
    db.flush()
    return flow


@pytest.fixture
def flow(db_session: Session, test_user: Any) -> Any:
    return _flow(
        db_session,
        test_user.account_id,
        "My flow",
        trigger_event_source="webhook",
        trigger_event_types=["webhook"],
        webhook_config={"webhook_secret": "s3cret-value"},
    )


@pytest.fixture
def preset(db_session: Session, test_user: Any) -> Any:
    row = _flow(
        db_session,
        test_user.account_id,
        "Triage preset",
        description="Triage incoming issues",
        prompt_template="Triage {{trigger_event.payload}}",
        allowed_mcp_tools=[{"server_name": "preloop", "tool_name": "get_issue"}],
        agent_config={"reasoning_effort": "high"},
        trigger_event_source="schedule",
        trigger_event_types=["schedule"],
        schedule_config={"type": "cron", "cron": "0 * * * *"},
    )
    row.is_preset = True
    db_session.flush()
    return row


def test_dry_run_returns_diff_and_changes_nothing(
    client: TestClient, db_session: Session, flow: Any, preset: Any
) -> None:
    revision = flow.config_revision
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(preset.id), "dry_run": True},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["dry_run"] is True
    assert body["flow"] is None
    changed = body["changed_fields"]
    assert changed["prompt_template"] == {
        "before": "Old prompt",
        "after": "Triage {{trigger_event.payload}}",
    }
    assert "allowed_mcp_tools" in changed
    assert changed["agent_config"]["after"] == {
        "limits": {"max_turns": 40},
        "reasoning_effort": "high",
    }
    # Identity and triggers are never part of the diff.
    for kept in ("name", "trigger_event_source", "webhook_config", "schedule_config"):
        assert kept not in changed
    db_session.expire_all()
    stored = crud_flow.get(db_session, id=flow.id)
    assert stored.prompt_template == "Old prompt"
    assert stored.config_revision == revision


def test_apply_updates_content_and_preserves_identity(
    client: TestClient, db_session: Session, flow: Any, preset: Any
) -> None:
    flow.review_grant = {"granted_by": "example"}
    db_session.flush()
    revision = flow.config_revision
    with patch("preloop.api.endpoints.flows.log_config_change") as audit:
        resp = client.post(
            f"{FLOWS}/{flow.id}/apply-preset",
            json={"preset_id": str(preset.id)},
            headers={"If-Match": f'"{revision}"'},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["dry_run"] is False
    assert set(body["changed_fields"]) >= {"prompt_template", "allowed_mcp_tools"}
    assert body["flow"]["revision"] == revision + 1
    assert resp.headers["ETag"] == f'"{revision + 1}"'
    assert any(c.kwargs.get("action") == "preset_applied" for c in audit.call_args_list)

    db_session.expire_all()
    stored = crud_flow.get(db_session, id=flow.id)
    assert stored.prompt_template == "Triage {{trigger_event.payload}}"
    assert stored.name == "My flow"
    assert stored.trigger_event_source == "webhook"
    assert stored.webhook_config["webhook_secret"] == "s3cret-value"
    assert stored.schedule_config is None
    assert stored.review_grant == {"granted_by": "example"}
    assert stored.is_preset is False


def test_stale_revision_is_refused(client: TestClient, flow: Any, preset: Any) -> None:
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(preset.id)},
        headers={"If-Match": f'"{flow.config_revision - 1}"'},
    )
    assert resp.status_code == 412, resp.text


def test_non_preset_source_is_rejected(
    client: TestClient, db_session: Session, flow: Any, test_user: Any
) -> None:
    other = _flow(db_session, test_user.account_id, "Plain flow")
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset", json={"preset_id": str(other.id)}
    )
    assert resp.status_code == 404, resp.text


def test_other_account_preset_is_rejected(
    client: TestClient, db_session: Session, flow: Any, preset: Any
) -> None:
    other = models.Account(organization_name="Other account")
    db_session.add(other)
    db_session.flush()
    preset.account_id = other.id
    db_session.flush()
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset", json={"preset_id": str(preset.id)}
    )
    assert resp.status_code == 404, resp.text


def test_apply_runs_normal_update_validation(
    client: TestClient, flow: Any, preset: Any
) -> None:
    with patch(
        "preloop.api.endpoints.flows.prepare_flow_update",
        side_effect=HTTPException(403, "nope"),
    ) as prepare:
        resp = client.post(
            f"{FLOWS}/{flow.id}/apply-preset",
            json={"preset_id": str(preset.id), "dry_run": True},
        )
    assert prepare.called
    assert resp.status_code == 403, resp.text


def test_preset_limits_never_replace_the_flows(
    client: TestClient, db_session: Session, flow: Any, preset: Any
) -> None:
    """A preset carrying run limits leaves the flow's own limits in place."""
    preset.agent_config = {"reasoning_effort": "high", "limits": {"max_turns": 999}}
    db_session.flush()
    preview = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(preset.id), "dry_run": True},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["ignored_preset_limits"] == {"max_turns": 999}
    preview_config = preview.json()["changed_fields"]["agent_config"]["after"]
    assert preview_config["limits"] == {"max_turns": 40}
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(preset.id)},
        headers={"If-Match": f'"{flow.config_revision}"'},
    )
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    stored = crud_flow.get(db_session, id=flow.id)
    assert stored.agent_config["limits"] == {"max_turns": 40}
    assert stored.agent_config["reasoning_effort"] == "high"
