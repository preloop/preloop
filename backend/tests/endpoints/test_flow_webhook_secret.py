"""Flow ingress credentials are write-only and can be rotated independently."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture

from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.api.endpoints import flows
from preloop.models import schemas
from preloop.utils import permissions

BASE = "/api/v1/flows"
SECRET = "synthetic-existing-webhook-secret"


@pytest.fixture
def hook(mocker: MockerFixture) -> Iterator[SimpleNamespace]:
    """Serve the real flow routes with an account-scoped CRUD boundary."""
    account_id = uuid4()
    user = SimpleNamespace(
        id=uuid4(), account_id=account_id, is_active=True, is_superuser=False
    )
    row = SimpleNamespace(
        **schemas.FlowCreate(
            name="Inbound events",
            prompt_template="Handle {{trigger_event.payload}}",
            agent_config={},
            trigger_event_source="webhook",
            trigger_event_types=["webhook"],
            webhook_config={
                "webhook_secret": SECRET,
                "employee_secret": "synthetic-employee-secret-at-least-32-chars",
                "dedupe_path": "event.id",
                "supersede_on_update": True,
            },
        ).model_dump(),
        id=uuid4(),
        created_by_user_id=user.id,
        webhook_secret_rotated_at=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    row.account_id = account_id
    crud = mocker.patch.object(flows, "crud_flow")

    def get(*args: Any, **kwargs: Any) -> SimpleNamespace | None:
        if kwargs.get("account_id", account_id) != account_id:
            return None
        return row if kwargs.get("id") == row.id else None

    def update(*args: Any, **kwargs: Any) -> SimpleNamespace:
        for key, value in kwargs["flow_in"].model_dump(exclude_unset=True).items():
            setattr(row, key, value)
        return row

    def rotate(*args: Any, **kwargs: Any) -> SimpleNamespace:
        row.webhook_config = {**row.webhook_config, "webhook_secret": kwargs["secret"]}
        row.webhook_secret_rotated_at = datetime.now(UTC)
        return row

    crud.rotate_webhook_secret.side_effect = rotate
    crud.get.side_effect = get
    crud.get_multi.return_value = [row]
    crud.update.side_effect = update
    crud.get_by_name_and_account.return_value = None
    stats = mocker.patch.object(
        flows.crud_flow_execution, "get_execution_stats_for_flows", return_value=[]
    )
    mocker.patch.object(
        flows.crud_flow_execution, "get_last_runs_for_flows", return_value={}
    )
    mocker.patch.object(flows.crud_flow_execution, "active_holds", return_value={})
    mocker.patch.object(
        flows.crud.crud_event, "recent_flow_commit_skips", return_value=[]
    )
    audit = mocker.patch.object(flows, "log_config_change")
    permission = mocker.spy(flows, "ensure_permission_in_oss")
    service = mocker.patch(
        "preloop.services.flow_trigger_service.FlowTriggerService"
    ).return_value
    service.matches_trigger_config.return_value = True
    service.find_duplicate_execution.return_value = None
    service.trigger_flow = AsyncMock(
        return_value={"id": str(uuid4()), "status": "PENDING"}
    )
    app = FastAPI()
    app.include_router(flows.router, prefix="/api/v1")
    app.dependency_overrides[flows.get_db] = lambda: MagicMock()
    app.dependency_overrides[get_current_active_user] = lambda: user
    app.dependency_overrides[get_current_actor] = lambda: user
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            row=row,
            user=user,
            crud=crud,
            stats=stats,
            audit=audit,
            permission=permission,
            service=service,
        )


@pytest.mark.parametrize("role", ["viewer", "editor", "owner", "superuser"])
def test_read_and_list_never_contain_secret(
    hook: SimpleNamespace, role: str, mocker: MockerFixture
) -> None:
    """Every reader gets metadata, including existing rows with no timestamp."""
    hook.user.is_superuser = role == "superuser"
    cost_visible = role != "viewer"
    grants = {"view_flows"}
    if cost_visible:
        grants.add("view_cost")
    mocker.patch.object(
        permissions,
        "user_holds_permission",
        side_effect=lambda db, user, action: user is hook.user and action in grants,
    )
    usage = {"total_tokens": 15, "prompt_tokens": 10, "completion_tokens": 5}
    hook.stats.return_value = [
        SimpleNamespace(
            flow_id=hook.row.id,
            total_execs=2,
            running_execs=0,
            last_seen_at=None,
            estimated_cost=1.25,
            unpriced_requests=1,
            has_priced_usage=True,
            lifetime_unpriced=1,
            token_usage=usage,
        )
    ]
    for path in (f"{BASE}/{hook.row.id}", BASE):
        response = hook.client.get(path)
        assert response.status_code == 200, response.text
        assert SECRET not in response.text
        data = response.json()
        flow = data[0] if isinstance(data, list) else data
        assert "webhook_secret" not in flow["webhook_config"]
        assert flow["webhook_secret"] is None
        assert flow["webhook_secret_set"] is True
        assert flow["webhook_secret_hint"] == SECRET[-4:]
        assert flow["webhook_secret_rotated_at"] is None
        stats = flow["execution_stats"]
        assert stats["total_execs"] == 2
        assert stats["estimated_cost"] == (1.25 if cost_visible else None)
        assert stats["unpriced_requests"] == (1 if cost_visible else None)
        assert stats["token_usage"] == (usage if cost_visible else None)
    assert hook.stats.call_args_list == [
        mocker.call(
            mocker.ANY,
            [hook.row.id],
            include_lifetime_usage=cost_visible,
            recent_since=mocker.ANY,
        ),
        mocker.call(
            mocker.ANY,
            [hook.row.id],
            start_date=None,
            include_lifetime_usage=cost_visible,
            include_window_usage=cost_visible,
        ),
    ]
    assert hook.row.webhook_config["webhook_secret"] == SECRET


def test_rotate_invalidates_old_secret_and_audits_without_values(
    hook: SimpleNamespace,
) -> None:
    """Rotation changes only the ingress credential and its timestamp."""
    before = dict(hook.row.__dict__)
    before_config = dict(hook.row.webhook_config)
    url = f"/api/v1/webhooks/flows/{hook.row.id}"
    assert hook.client.post(f"{url}/{SECRET}", json={}).status_code == 200
    response = hook.client.post(f"{BASE}/{hook.row.id}/webhook-secret/rotate")
    assert response.status_code == 200, response.text
    data = response.json()
    new_secret = data["webhook_secret"]
    assert new_secret and new_secret != SECRET and len(new_secret) >= 32
    assert data["webhook_secret_hint"] == new_secret[-4:]
    assert data["webhook_secret_rotated_at"] is not None
    assert data["webhook_secret_set"] is True
    assert "webhook_secret" not in data["webhook_config"]
    assert hook.client.post(f"{url}/{SECRET}", json={}).status_code == 403
    assert hook.client.post(f"{url}/{new_secret}", json={}).status_code == 200
    for key, value in before.items():
        if key not in {"webhook_config", "webhook_secret_rotated_at"}:
            assert getattr(hook.row, key) == value
    for key, value in before_config.items():
        if key != "webhook_secret":
            assert hook.row.webhook_config[key] == value
    for path in (f"{BASE}/{hook.row.id}", BASE):
        read = hook.client.get(path)
        assert read.status_code == 200, read.text
        assert new_secret not in read.text and SECRET not in read.text
    hook.audit.assert_called_once()
    audit = hook.audit.call_args.kwargs
    assert audit["user"] == hook.user
    assert audit["action"] == "webhook_secret_rotated"
    assert audit["new_value"]["id"] == str(hook.row.id)
    assert SECRET not in str(audit) and new_secret not in str(audit)


def test_round_trip_settings_preserves_existing_secret(hook: SimpleNamespace) -> None:
    """An older flow remains callable after saving its redacted config."""
    fetched = hook.client.get(f"{BASE}/{hook.row.id}").json()
    config = fetched["webhook_config"]
    config["dedupe_path"] = "delivery.id"
    response = hook.client.put(f"{BASE}/{hook.row.id}", json={"webhook_config": config})
    assert response.status_code == 200, response.text
    assert SECRET not in response.text
    assert hook.row.webhook_config["webhook_secret"] == SECRET
    assert hook.row.webhook_config["employee_secret"]
    assert (
        hook.client.post(
            f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}", json={}
        ).status_code
        == 200
    )


def test_rotate_is_account_scoped(hook: SimpleNamespace) -> None:
    """A foreign flow cannot be rotated or disclosed."""
    hook.user.account_id = uuid4()
    response = hook.client.post(f"{BASE}/{hook.row.id}/webhook-secret/rotate")
    assert response.status_code == 404
    hook.crud.rotate_webhook_secret.assert_not_called()


def test_rotate_requires_edit_permission(hook: SimpleNamespace) -> None:
    """Reading a flow does not grant the rotation action."""
    hook.permission.side_effect = HTTPException(403, "edit_flows required")
    response = hook.client.post(f"{BASE}/{hook.row.id}/webhook-secret/rotate")
    assert response.status_code == 403
    hook.crud.rotate_webhook_secret.assert_not_called()


def test_rotate_requires_webhook_trigger(hook: SimpleNamespace) -> None:
    """A non-webhook flow has no rotatable ingress endpoint."""
    hook.row.trigger_event_source = "github"
    response = hook.client.post(f"{BASE}/{hook.row.id}/webhook-secret/rotate")
    assert response.status_code == 400
    hook.crud.rotate_webhook_secret.assert_not_called()


def test_short_legacy_secret_is_not_exposed_as_hint(hook: SimpleNamespace) -> None:
    """A short legacy token must not be returned in full as a hint."""
    hook.row.webhook_config["webhook_secret"] = "abc"
    fetched = hook.client.get(f"{BASE}/{hook.row.id}")
    assert fetched.json()["webhook_secret_hint"] is None
    assert fetched.json()["webhook_secret_set"] is True


def test_native_ci_webhook_rejects_bad_signatures_and_ignores_success(
    hook: SimpleNamespace,
) -> None:
    """Raw forge deliveries are filtered by the endpoint before dispatch."""
    import hashlib
    import hmac
    import json

    hook.row.webhook_config["ci"] = {}
    hook.row.config_revision = 7
    path = f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}"
    body = json.dumps(
        {
            "action": "completed",
            "repository": {"id": 11},
            "workflow_run": {
                "id": 22,
                "run_attempt": 1,
                "status": "completed",
                "conclusion": "success",
            },
        }
    ).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "workflow_run",
        "X-Hub-Signature-256": "sha256=incorrect",
    }
    assert hook.client.post(path, content=body, headers=headers).status_code == 403
    headers["X-Hub-Signature-256"] = (
        "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    )
    response = hook.client.post(path, content=body, headers=headers)
    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    hook.service.trigger_flow.assert_not_awaited()


def test_native_ci_webhook_returns_note_receipt(
    hook: SimpleNamespace, mocker: MockerFixture
) -> None:
    """The endpoint exposes the existing run and its forwarded note."""
    hook.row.webhook_config["ci"] = {}
    hook.row.config_revision = 7
    failure = {
        "provider": "gitlab",
        "project_id": str(uuid4()),
        "run_id": 22,
        "attempt": 1,
    }
    mocker.patch(
        "preloop.services.ci_flow_webhook.admit_delivery",
        new_callable=AsyncMock,
        return_value=failure,
    )
    execution_id = str(uuid4())
    hook.service.trigger_flow.return_value = {
        "id": execution_id,
        "status": "RUNNING",
        "note_id": "test-note",
        "coalesced": True,
    }
    response = hook.client.post(
        f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}",
        json={
            "object_kind": "pipeline",
            "project": {"id": 11},
            "object_attributes": {"id": 22, "status": "failed"},
        },
        headers={"X-Gitlab-Event": "Pipeline Hook", "X-Gitlab-Token": SECRET},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "forwarded"
    assert response.json()["execution_id"] == execution_id
    assert response.json()["note_id"] == "test-note"
    assert hook.service.trigger_flow.await_args.kwargs["webhook_revision"] == 7
    assert (
        hook.service.trigger_flow.await_args.kwargs["trigger_event_data"]["payload"]
        == failure
    )


def test_native_ci_filter_does_not_expose_exception_text(
    hook: SimpleNamespace, mocker: MockerFixture
) -> None:
    """Keep the public skip code independent of diagnostic exception text."""
    from preloop.services.ci_flow_webhook import CIWebhookFilterError

    hook.row.webhook_config["ci"] = {}
    hook.row.config_revision = 7
    error = CIWebhookFilterError("gitlab_schedule_unverified")
    error.args = ("Internal verification detail",)
    mocker.patch("preloop.services.ci_flow_webhook.admit_delivery", side_effect=error)
    response = hook.client.post(
        f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}",
        json={
            "object_kind": "pipeline",
            "project": {"id": 11},
            "object_attributes": {"id": 22, "status": "failed", "source": "schedule"},
        },
        headers={"X-Gitlab-Event": "Pipeline Hook", "X-Gitlab-Token": SECRET},
    )
    assert response.status_code == 200, response.text
    assert response.json()["reason"] == "gitlab_schedule_unverified"


def test_signed_github_workflow_run_is_filtered_by_live_event(
    hook: SimpleNamespace, mocker: MockerFixture
) -> None:
    """The signed payload cannot override the verified event or use the quota."""
    import hashlib
    import hmac
    import json

    project_id = str(uuid4())
    hook.row.trigger_project_ids = [project_id]
    hook.row.config_revision = 7
    hook.row.webhook_config["ci"] = {
        "github_events": ["push"],
        "daily_execution_limit": 1,
    }
    repository = {"id": 11, "full_name": "example/project"}
    run = {
        "id": 22,
        "status": "completed",
        "conclusion": "failure",
        "run_attempt": 1,
        "workflow_id": 5,
        "run_number": 10,
        "event": "pull_request",
        "repository": repository,
        "head_repository": repository,
        "head_branch": "main",
        "head_sha": "abc",
        "path": ".github/workflows/ci.yml",
    }
    forge = SimpleNamespace(_request=AsyncMock(return_value=run))
    project = SimpleNamespace(
        id=project_id,
        identifier="11",
        slug="example/project",
        is_active=True,
        organization=SimpleNamespace(
            tracker=SimpleNamespace(
                account_id=hook.row.account_id, tracker_type="github"
            )
        ),
    )
    mocker.patch(
        "preloop.services.ci_flow_webhook.crud_project.get", return_value=project
    )
    mocker.patch(
        "preloop.services.ci_flow_webhook.feedback_tracker_client", return_value=forge
    )
    body = json.dumps(
        {
            "action": "completed",
            "repository": repository,
            "workflow_run": {**run, "event": "push"},
        }
    ).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    response = hook.client.post(
        f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "workflow_run",
            "X-Hub-Signature-256": f"sha256={signature}",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "ignored",
        "flow_id": str(hook.row.id),
        "reason": "github_event",
    }
    forge._request.assert_awaited_once()
    hook.service.trigger_flow.assert_not_awaited()


def test_webhook_without_concurrency_identity_returns_422(
    hook: SimpleNamespace,
) -> None:
    """Misconfigured generic payloads produce a client-visible error."""
    hook.row.webhook_config["concurrency"] = {"mode": "skip", "key": "project"}
    hook.row.config_revision = 7
    hook.service.trigger_flow.return_value = {"status": "missing_concurrency_key"}
    response = hook.client.post(
        f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}", json={"message": "test alert"}
    )
    assert response.status_code == 422
    assert "concurrency scope" in response.json()["detail"]


SIGNING = "synthetic-signing-secret-of-at-least-32-chars-abcd"


def test_signing_secret_is_stored_and_never_returned(hook: SimpleNamespace) -> None:
    """protects=PUT stores the signature keys, GET returns the non-secret keys
    plus signing_secret_set and a four-character hint, never the secret;
    fails_when=the secret appears in any response or the keys are dropped;
    no_claim=the CRUD layer is a stand-in, so sealing at rest is not shown."""
    response = hook.client.put(
        f"{BASE}/{hook.row.id}",
        json={
            "webhook_config": {
                "signing_secret": SIGNING,
                "signature_header": "X-Hub-Signature-256",
                "signature_algorithm": "sha512",
            }
        },
    )
    assert response.status_code == 200, response.text
    assert hook.row.webhook_config["signing_secret"] == SIGNING
    for path in (f"{BASE}/{hook.row.id}", BASE):
        read = hook.client.get(path)
        assert SIGNING not in read.text
        data = read.json()
        flow = data[0] if isinstance(data, list) else data
        assert "signing_secret" not in flow["webhook_config"]
        assert flow["webhook_config"]["signature_header"] == "X-Hub-Signature-256"
        assert flow["webhook_config"]["signature_algorithm"] == "sha512"
        assert flow["webhook_config"]["signature_scheme"] == "timestamp"
        assert flow["signing_secret_set"] is True
        assert flow["signing_secret_hint"] == SIGNING[-4:]


def test_signing_secret_keep_change_clear_each_audited_once(
    hook: SimpleNamespace,
) -> None:
    """protects=omitted keeps the signing secret, a new value replaces it,
    null clears it, and set/change/clear each write one
    webhook_signing_secret_changed row without the secret;
    fails_when=a console-style save erases the secret, null is ignored, or a
    keep is audited; no_claim=log_config_change is mocked, the audit table is
    not read."""
    url = f"{BASE}/{hook.row.id}"

    def actions() -> list[str]:
        return [call.kwargs["action"] for call in hook.audit.call_args_list]

    hook.client.put(url, json={"webhook_config": {"signing_secret": SIGNING}})
    assert actions().count("webhook_signing_secret_changed") == 1

    kept = hook.client.put(url, json={"webhook_config": {"dedupe_path": "event.id"}})
    assert kept.status_code == 200, kept.text
    assert hook.row.webhook_config["signing_secret"] == SIGNING
    assert hook.row.webhook_config["webhook_secret"] == SECRET
    assert actions().count("webhook_signing_secret_changed") == 1

    hook.client.put(url, json={"name": "Renamed"})
    assert hook.row.webhook_config["signing_secret"] == SIGNING
    assert actions().count("webhook_signing_secret_changed") == 1

    replaced = SIGNING + "-next"
    hook.client.put(url, json={"webhook_config": {"signing_secret": replaced}})
    assert hook.row.webhook_config["signing_secret"] == replaced
    assert actions().count("webhook_signing_secret_changed") == 2

    cleared = hook.client.put(url, json={"webhook_config": {"signing_secret": None}})
    assert cleared.status_code == 200, cleared.text
    assert not hook.row.webhook_config.get("signing_secret")
    assert cleared.json()["signing_secret_set"] is False
    assert cleared.json()["signing_secret_hint"] is None
    assert actions().count("webhook_signing_secret_changed") == 3
    assert SIGNING not in str(hook.audit.call_args_list)

    # With the secret cleared the next unsigned delivery is accepted.
    unsigned = hook.client.post(
        f"/api/v1/webhooks/flows/{hook.row.id}/{SECRET}", json={}
    )
    assert unsigned.status_code == 200, unsigned.text


def test_rotate_does_not_touch_signing_secret(hook: SimpleNamespace) -> None:
    """protects=URL token rotation leaves signing_secret as stored;
    fails_when=rotation drops or replaces it; no_claim=CRUD rotate is a
    stand-in that merges the new token into the stored document."""
    hook.row.webhook_config["signing_secret"] = SIGNING
    response = hook.client.post(f"{BASE}/{hook.row.id}/webhook-secret/rotate")
    assert response.status_code == 200, response.text
    assert SIGNING not in response.text
    assert hook.row.webhook_config["signing_secret"] == SIGNING
