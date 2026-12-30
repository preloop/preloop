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


def test_edit_flow_preserves_short_legacy_window(
    client: TestClient, db_session: Session, flow: Any
) -> None:
    """An existing short window can be echoed, but no new one can be set."""
    flow.approval_window_seconds = 91
    db_session.commit()
    url = f"{FLOWS}/{flow.id}"
    result = client.put(url, json={"name": "New name", "approval_window_seconds": 91})
    assert result.status_code == 200, result.text
    assert result.json()["approval_window_seconds"] == 91
    assert client.put(url, json={"approval_window_seconds": 120}).status_code == 422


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


@pytest.mark.parametrize("supersede_on_update", [False, True])
def test_preview_compares_webhook_settings_without_credentials(
    client: TestClient,
    flow: Any,
    preset: Any,
    supersede_on_update: bool,
) -> None:
    """Report a public webhook setting difference without comparing secrets."""
    preset.webhook_config = {
        "webhook_secret": "example-preset-secret",
        "supersede_on_update": supersede_on_update,
    }
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(preset.id), "dry_run": True},
    )
    assert resp.status_code == 200, resp.text
    assert (
        "webhook_config" in resp.json()["not_applied_fields"]
    ) is supersede_on_update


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


PRECHECK = {
    "version": 1,
    "governor": "exempt",
    "applies_to": ["schedule"],
    "run_if": "any",
    "max_skip_hours": 24,
    "skip_unchanged": True,
    "checks": [
        {
            "id": "main_red",
            "type": "default_branch_ci",
            "state": "failing",
            "required_only": True,
        }
    ],
}


@pytest.fixture
def scheduled_flow(db_session: Session, test_user: Any) -> Any:
    """A daily review the user scheduled themselves, without a pre-check."""
    return _flow(
        db_session,
        test_user.account_id,
        "Daily review",
        trigger_event_source="schedule",
        trigger_event_types=["schedule"],
        schedule_config={
            "type": "cron",
            "expr": "0 6 * * *",
            "timezone": "UTC",
            "payload": {"ci_window_hours": 48},
        },
    )


@pytest.fixture
def precheck_preset(db_session: Session, test_user: Any) -> Any:
    """A preset whose pre-check relies on an hourly schedule."""
    row = _flow(
        db_session,
        test_user.account_id,
        "CI review preset",
        prompt_template="Review CI {{trigger_event.payload}}",
        trigger_event_source="schedule",
        trigger_event_types=["schedule"],
        schedule_config={
            "type": "interval",
            "every": 1,
            "unit": "hours",
            "payload": {"ci_window_hours": 24},
        },
        precheck=PRECHECK,
        timeout_seconds=5400,
        approval_window_seconds=900,
        is_enabled=False,
    )
    row.is_preset = True
    db_session.flush()
    return row


def test_apply_copies_precheck_and_previews_the_paired_schedule(
    client: TestClient,
    db_session: Session,
    scheduled_flow: Any,
    precheck_preset: Any,
) -> None:
    """The pre-check is applied; the user's schedule is kept and the preset's shown."""
    url = f"{FLOWS}/{scheduled_flow.id}/apply-preset"
    preview = client.post(
        url, json={"preset_id": str(precheck_preset.id), "dry_run": True}
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["changed_fields"]["precheck"]["before"] is None
    assert body["changed_fields"]["precheck"]["after"]["checks"][0]["id"] == (
        "main_red"
    )
    assert body["preset_schedule"] == {
        "type": "interval",
        "every": 1,
        "unit": "hours",
        "timezone": "UTC",
    }
    assert set(body["not_applied_fields"]) == {
        "approval_window_seconds",
        "is_enabled",
        "schedule_config",
        "timeout_seconds",
    }
    assert "schedule_config" not in body["changed_fields"]

    applied = client.post(url, json={"preset_id": str(precheck_preset.id)})
    assert applied.status_code == 200, applied.text
    db_session.expire_all()
    stored = crud_flow.get(db_session, id=scheduled_flow.id)
    assert stored.precheck["checks"][0]["id"] == "main_red"
    assert stored.schedule_config["expr"] == "0 6 * * *"
    assert stored.timeout_seconds is None
    assert stored.approval_window_seconds is None
    assert stored.is_enabled is True


def test_apply_schedule_adopts_timing_and_keeps_the_payload(
    client: TestClient,
    db_session: Session,
    scheduled_flow: Any,
    precheck_preset: Any,
) -> None:
    """Asked for, the preset's timing replaces the user's; their payload stays."""
    url = f"{FLOWS}/{scheduled_flow.id}/apply-preset"
    request = {"preset_id": str(precheck_preset.id), "apply_schedule": True}
    preview = client.post(url, json={**request, "dry_run": True})
    assert preview.status_code == 200, preview.text
    change = preview.json()["changed_fields"]["schedule_config"]
    assert change["after"] == {
        "type": "interval",
        "every": 1,
        "unit": "hours",
        "timezone": "UTC",
        "payload": {"ci_window_hours": 48},
    }
    assert "schedule_config" not in preview.json()["not_applied_fields"]

    assert client.post(url, json=request).status_code == 200
    db_session.expire_all()
    stored = crud_flow.get(db_session, id=scheduled_flow.id)
    assert stored.schedule_config["type"] == "interval"
    assert stored.schedule_config["payload"] == {"ci_window_hours": 48}
    assert stored.precheck is not None


def test_apply_schedule_refuses_a_flow_without_a_schedule_trigger(
    client: TestClient, flow: Any, precheck_preset: Any
) -> None:
    """A webhook flow is not silently turned into a scheduled one."""
    resp = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(precheck_preset.id), "apply_schedule": True},
    )
    assert resp.status_code == 422
    preview = client.post(
        f"{FLOWS}/{flow.id}/apply-preset",
        json={"preset_id": str(precheck_preset.id), "dry_run": True},
    )
    assert {"trigger_event_source", "schedule_config"} <= set(
        preview.json()["not_applied_fields"]
    )
