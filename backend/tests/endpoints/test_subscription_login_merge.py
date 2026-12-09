"""Duplicate login merge across the API, model bindings and gateway."""

from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_audit_log,
    crud_managed_agent,
    crud_managed_agent_ai_model_binding,
    provider_subscription as subscriptions,
)


def grouped(db: Session, account: UUID) -> tuple[UUID, list[models.AIModel]]:
    """Create three independent native login lineages for one provider member."""
    rows = []
    identity = subscriptions.ProviderIdentity(
        "anthropic", "org-1", "member-2", "member@example.com", "provider_profile"
    )
    for n in range(3):
        model = crud_ai_model.create_with_account(
            db,
            account_id=account,
            obj_in={
                "name": f"Gateway model {n}",
                "provider_name": "anthropic",
                "model_identifier": "claude-sonnet-4-5",
                "credential_type": "oauth_anthropic_claude_code",
                "credential_payload": {
                    "access": f"sk-ant-oat01-fixture-{n}",
                    "expires": 4102444800000,
                },
                "meta_data": {
                    "gateway": {
                        "enabled": True,
                        "model_alias": f"anthropic/fixture-{n}",
                        "provider_adapter": "preloop",
                    }
                },
            },
        )
        seat = subscriptions.attach_login(
            db, account, model.credentials_secret_id, identity
        )
        agent = crud_managed_agent.create_custom_agent(
            db, account_id=account, display_name=f"Device {n}"
        )
        crud_managed_agent_ai_model_binding.ensure_active_binding(
            db,
            account_id=str(account),
            agent_id=str(agent.id),
            ai_model_id=str(model.id),
            gateway_alias=f"anthropic/fixture-{n}",
            config_key="model",
        )
        rows.append(model)
    db.commit()
    return seat.id, rows


def test_preview_apply_gateway(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: reviewed atomic repoint and routing / fails_when: dry-run changes
    a login or the gateway sends a retired grant / no_claim: live providers.
    """
    db, account = db_session, test_user.account_id
    seat, rows = grouped(db, account)
    old = [row.credentials_secret_id for row in rows]
    crud_audit_log.log_action(
        db,
        account_id=account,
        action="subscription.refreshed",
        resource_type="secret_reference",
        resource_id=str(old[0]),
        status="success",
    )
    path = f"/api/v1/account/subscriptions/seats/{seat}/merge-logins"
    preview = client.post(path, json={"dry_run": True})
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["keep_login_id"] == str(old[0])
    assert {r["id"] for r in plan["retire"]} == {str(key) for key in old[1:]}
    assert {m["name"] for r in plan["retire"] for m in r["models"]} == {
        "Gateway model 1",
        "Gateway model 2",
    }
    assert {a["name"] for r in plan["retire"] for a in r["agents"]} == {
        "Device 1",
        "Device 2",
    }
    assert [row.credentials_secret_id for row in rows] == old
    assert (
        client.post(
            path,
            json={
                "dry_run": False,
                "keep_login_id": str(old[2]),
                "preview_revision": plan["revision"],
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            path,
            json={
                "dry_run": False,
                "keep_login_id": str(old[0]),
                "preview_revision": plan["revision"],
            },
        ).status_code
        == 200
    )
    db.expire_all()
    assert all(row.credentials_secret_id == old[0] for row in rows)
    assert all(db.get(models.SecretReference, key) is None for key in old[1:])
    audit = db.scalars(
        select(models.AuditLog).where(
            models.AuditLog.action == "subscription.logins_merged"
        )
    ).one()
    assert audit.details["keep_login_id"] == str(old[0])
    assert set(audit.details["retired_login_ids"]) == {str(key) for key in old[1:]}
    agent = db.scalars(
        select(models.ManagedAgent).where(
            models.ManagedAgent.account_id == account,
            models.ManagedAgent.display_name == "Device 2",
        )
    ).one()
    _, token = crud_api_key.create_runtime_key(
        db,
        name="Fixture gateway",
        account_id=account,
        user_id=test_user.id,
        scopes=[],
        context_data={
            "managed_agent_id": str(agent.id),
            "runtime_principal": {
                "type": agent.session_source_type,
                "id": agent.session_source_id,
                "name": agent.display_name,
            },
        },
    )
    with patch(
        "preloop.services.openai_gateway._anthropic_passthrough_http_client"
    ) as upstream:
        upstream.return_value.post.return_value = httpx.Response(
            200,
            json={
                "id": "sample",
                "type": "message",
                "role": "assistant",
                "content": [],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )
        reply = client.post(
            "/anthropic/v1/messages",
            headers={"x-api-key": token, "anthropic-version": "2023-06-01"},
            json={
                "model": "anthropic/fixture-2",
                "max_tokens": 5,
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert reply.status_code == 200, reply.text
        headers = upstream.return_value.post.call_args.kwargs["headers"]
        assert (
            httpx.Headers(headers)["authorization"] == "Bearer sk-ant-oat01-fixture-0"
        )


@pytest.mark.parametrize(
    "reason", ["unresolved", "error", "different", "rotated", "foreign"]
)
def test_merge_refusal(
    client: TestClient, db_session: Session, test_user: models.User, reason: str
) -> None:
    """protects: account and resolved identity guards / fails_when: preview
    accepts an ambiguous seat / no_claim: hand-back transport.
    """
    db = db_session
    seat, rows = grouped(db, test_user.account_id)
    login = db.scalar(
        select(models.ProviderSubscriptionLogin).where(
            models.ProviderSubscriptionLogin.secret_reference_id
            == rows[-1].credentials_secret_id
        )
    )
    if reason == "unresolved":
        login.identity_status = "unresolved"
    elif reason == "error":
        rows[-1].credentials_secret.status = "error"
    elif reason == "different":
        login.resolved_member_ref = "member-3"
    elif reason == "rotated":
        rows[-1].credentials_secret.version += 1
    else:
        seat = uuid4()
    db.commit()
    response = client.post(
        f"/api/v1/account/subscriptions/seats/{seat}/merge-logins",
        json={"dry_run": True},
    )
    assert response.status_code == (404 if reason == "foreign" else 409)
    assert len({row.credentials_secret_id for row in rows}) == 3


def test_changed_preview_preserves_routes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: reviewed set of routes / fails_when: a concurrent binding change
    is applied without review / no_claim: browser refresh timing.
    """
    seat, rows = grouped(db_session, test_user.account_id)
    path = f"/api/v1/account/subscriptions/seats/{seat}/merge-logins"
    old = [row.credentials_secret_id for row in rows]
    plan = client.post(path, json={"dry_run": True}).json()
    rows[0].name = "Edited model"
    db_session.commit()
    assert (
        client.post(
            path,
            json={
                "dry_run": False,
                "keep_login_id": plan["keep_login_id"],
                "preview_revision": plan["revision"],
            },
        ).status_code
        == 409
    )
    assert [row.credentials_secret_id for row in rows] == old


def test_merge_requires_preview_revision(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: explicit review before apply / fails_when: an unreviewed set
    of routes is merged / no_claim: browser confirmation.
    """
    seat, rows = grouped(db_session, test_user.account_id)
    path = f"/api/v1/account/subscriptions/seats/{seat}/merge-logins"
    old = [row.credentials_secret_id for row in rows]
    plan = client.post(path, json={"dry_run": True}).json()
    response = client.post(
        path, json={"dry_run": False, "keep_login_id": plan["keep_login_id"]}
    )
    assert response.status_code == 409
    db_session.expire_all()
    assert [row.credentials_secret_id for row in rows] == old


def test_repointed_login_sync_guard(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: kept lineage across a device push / fails_when: a stale
    writer rotates it or the marker follows a former grant / no_claim: live OAuth.
    """
    seat, rows = grouped(db_session, test_user.account_id)
    path = f"/api/v1/account/subscriptions/seats/{seat}/merge-logins"
    plan = client.post(path, json={"dry_run": True}).json()
    keep_id = plan["keep_login_id"]
    row = next(r for r in rows if str(r.credentials_secret_id) != keep_id)
    old_id = str(row.credentials_secret_id)
    model_path = f"/api/v1/ai-models/{row.id}"
    marker = f"{model_path}/credentials/marker"
    assert client.get(marker).json()["merged_login_id"] is None
    assert (
        client.post(
            path,
            json={
                "dry_run": False,
                "keep_login_id": keep_id,
                "preview_revision": plan["revision"],
            },
        ).status_code
        == 200
    )
    before = client.get(marker).json()
    assert before["merged_login_id"] == keep_id
    version = row.credentials_secret.version
    push = {
        "credential_type": row.credential_type,
        "credential_payload": {"access": "fixture-next", "expires": 4102448400000},
    }
    for stale in ({}, {"expected_login_id": old_id}):
        assert client.put(model_path, json={**push, **stale}).status_code == 409
        db_session.expire_all()
        assert row.credentials_secret.version == version
        assert client.get(marker).json() == before
    assert (
        client.put(model_path, json={**push, "expected_login_id": keep_id}).status_code
        == 200
    )
    assert client.get(marker).json()["expires"] == 4102448400000
    # Model history can outlive a subsequent credential reassignment.
    row.merged_login_id = UUID(old_id)
    db_session.commit()
    assert client.get(marker).json()["merged_login_id"] is None
