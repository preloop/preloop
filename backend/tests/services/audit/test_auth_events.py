"""Authentication outcomes retain useful identities without protocol secrets."""

import io
import json
import logging
import tarfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.router import router
from preloop.models.crud import crud_account
from preloop.models.db.session import get_db_session
from preloop.services.auth_audit import (
    login_failure_reason,
    record_auth_event,
    sanitize_auth_payload,
)
from preloop.services.retention_export import MEMBER_AUDIT, build_period_export


@pytest.fixture(autouse=True)
def no_enrolled_mfa(monkeypatch: pytest.MonkeyPatch) -> None:
    """Existing mocked users have no factor; MFA scenarios use PostgreSQL."""
    monkeypatch.setattr("preloop.models.crud.mfa.factor", lambda db, user_id: None)


def test_identity_conflict_is_distinct_from_an_internal_failure() -> None:
    assert (
        login_failure_reason(HTTPException(409, "Ambiguous identity"), method="social")
        == "identity_conflict"
    )
    assert login_failure_reason(RuntimeError("storage failure"), method="social") == (
        "internal_error"
    )


def test_secret_fields_and_nested_payloads_are_dropped() -> None:
    assert sanitize_auth_payload(
        {
            "method": "password",
            "reason_code": "invalid_credentials",
            "client_secret": "synthetic-secret",
            "access_token": "synthetic-token",
            "id_token": "synthetic-id-token",
            "assertion": "synthetic-assertion",
            "SAMLResponse": "synthetic-response",
            "password": "synthetic-password",
            "provider": {"nested_secret": "synthetic-secret"},
        }
    ) == {"method": "password", "reason_code": "invalid_credentials"}


def test_directory_sync_details_keep_counts_and_known_codes_only() -> None:
    kept = {
        "offboard_count": 3,
        "duration_ms": 1200,
        "credential_changed": True,
        "mode": "enforce",
        "hold_reason": "mass_offboard",
        "directory_state": "suspended",
        "reason_code": "unreachable",
        "changed": ["customer_id", "service_account_key"],
    }
    assert sanitize_auth_payload(kept) == kept
    assert (
        sanitize_auth_payload(
            {
                "offboard_count": "person@example.com",
                "governed_count": True,
                "credential_changed": "synthetic-key",
                "mode": "group@example.com",
                "hold_reason": "group@example.com",
                "directory_state": "person@example.com",
                "service_account_key": "synthetic-key",
                "customer_id": "C0example",
            }
        )
        == {}
    )


def test_unknown_identity_is_logged_without_tenant_or_raw_identifier(caplog) -> None:
    with (
        caplog.at_level(logging.INFO),
        patch("preloop.services.auth_audit.crud_audit_log.log_action") as write,
    ):
        record_auth_event(
            MagicMock(),
            action="auth.login.failed",
            details={
                "method": "social",
                "reason_code": "invalid_state",
                "code": "secret",
            },
        )
    write.assert_not_called()
    event = next(
        record.auth_event for record in caplog.records if hasattr(record, "auth_event")
    )
    assert event == {
        "action": "auth.login.failed",
        "detail_keys": ["method", "reason_code"],
        "method": "social",
        "reason_code": "invalid_state",
    }


@pytest.mark.parametrize("path", ["/token", "/token/json"])
@pytest.mark.parametrize(
    "outcome", ["success", "invalid_password", "policy_rejected", "internal_error"]
)
def test_password_routes_record_one_final_outcome(path: str, outcome: str) -> None:
    app = FastAPI()
    app.include_router(router, prefix="/auth")
    db = MagicMock(spec=Session)
    user = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        person_id=uuid4(),
        auth_generation=0,
    )
    person = SimpleNamespace(
        id=user.person_id, last_active_user_id=user.id, primary_user_id=user.id
    )
    app.dependency_overrides[get_db_session] = lambda: db
    gate = AsyncMock(return_value=user)
    if outcome == "policy_rejected":
        gate.side_effect = HTTPException(403, "synthetic policy refusal")
    authentication = AsyncMock(
        return_value=None if outcome == "invalid_password" else user
    )
    if outcome == "internal_error":
        authentication.side_effect = RuntimeError("synthetic storage failure")
    with (
        patch(
            "preloop.api.auth.router.authenticate_user",
            authentication,
        ),
        # Activity accounting now runs after the final authentication gate;
        # this fixture isolates the final auth outcome, not cohort activity.
        patch("preloop.api.auth.router._record_successful_login"),
        patch("preloop.api.auth.router._landing_row", gate),
        patch("preloop.api.auth.router.crud_person.resolve_login", return_value=person),
        patch(
            "preloop.services.auth_audit.crud_person.list_memberships",
            return_value=[user],
        ),
        patch("preloop.services.auth_audit.crud_audit_log.log_action") as write,
    ):
        body = {"username": "jane@example.com", "password": "synthetic-password"}
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                "/auth" + path,
                **({"data": body} if path == "/token" else {"json": body}),
            )
    assert (
        response.status_code
        == {
            "success": 200,
            "invalid_password": 401,
            "policy_rejected": 403,
            "internal_error": 500,
        }[outcome]
    )
    write.assert_called_once()
    event = write.call_args.kwargs
    assert event["action"] == (
        "auth.login.succeeded" if outcome == "success" else "auth.login.failed"
    )
    assert event["account_id"] == user.account_id
    assert event["user_id"] == user.id
    assert event["details"]["person_id"] == str(user.person_id)
    assert "synthetic-password" not in str(event)
    if outcome != "success":
        assert event["details"]["reason_code"] in {
            "invalid_credentials",
            "identity_or_policy_rejected",
            "internal_error",
        }


def test_transactional_failure_propagates_without_committing() -> None:
    db = MagicMock(spec=Session)
    with patch(
        "preloop.services.auth_audit.crud_audit_log.log_action",
        side_effect=RuntimeError("synthetic failure"),
    ) as write:
        with pytest.raises(RuntimeError):
            record_auth_event(
                db, account_id=uuid4(), action="sso.policy.changed", commit=False
            )
    assert write.call_args.kwargs["commit"] is False
    db.commit.assert_not_called()


def test_auth_events_are_searchable_and_exported_for_only_their_account(
    audit_client, db_session, test_user
) -> None:
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other Example", "is_active": True}
    )
    start = datetime.now(UTC) - timedelta(minutes=1)
    record_auth_event(
        db_session,
        user=test_user,
        action="auth.login.failed",
        details={
            "method": "password",
            "reason_code": "invalid_credentials",
            "client_secret": "drop-this",
        },
    )
    record_auth_event(
        db_session,
        account_id=other.id,
        person_id=uuid4(),
        action="auth.login.failed",
        details={"method": "social", "provider": "other-account-marker"},
    )
    response = audit_client.get(
        "/api/v1/audit-logs", params={"action": "auth.login.failed"}
    )
    assert response.status_code == 200
    logs = response.json()["logs"]
    assert len(logs) == 1
    assert logs[0]["details"]["person_id"] == str(test_user.person_id)
    account = crud_account.get(db_session, id=test_user.account_id)
    export = build_period_export(
        db_session,
        account=account,
        start=start,
        end=datetime.now(UTC) + timedelta(minutes=1),
        sign=False,
    )
    with tarfile.open(fileobj=io.BytesIO(export.archive), mode="r:gz") as archive:
        rows = [
            json.loads(line)
            for line in archive.extractfile(MEMBER_AUDIT).read().splitlines()
        ]
    auth = [row for row in rows if row["action"] == "auth.login.failed"]
    assert len(auth) == 1
    assert "other-account-marker" not in str(rows)
    assert "drop-this" not in str(rows)


def test_scim_actor_retains_only_the_token_prefix() -> None:
    assert sanitize_auth_payload(
        {
            "scim_token_prefix": "synthetic-token-secret-value",
            "prefix": "synthetic-token-secret-value",
        }
    ) == {"scim_token_prefix": "synthetic-to", "prefix": "synthetic-to"}


def test_audit_storage_failure_never_echoes_credential_material(caplog) -> None:
    db = MagicMock(spec=Session)
    with patch(
        "preloop.services.auth_audit.crud_audit_log.log_action",
        side_effect=RuntimeError("synthetic-secret-from-database-error"),
    ):
        record_auth_event(MagicMock(), account_id=uuid4(), action="auth.login.failed")
    assert "Authentication audit write failed" in caplog.text
    assert "synthetic-secret-from-database-error" not in caplog.text


@pytest.mark.parametrize("forwarded", ["x" * 200, "not-an-ip"])
def test_long_forwarded_header_cannot_suppress_failed_login_audit(
    db_session, test_user, forwarded: str
) -> None:
    app = FastAPI()
    app.include_router(router, prefix="/auth")
    app.dependency_overrides[get_db_session] = lambda: db_session
    account_id = test_user.account_id
    with patch(
        "preloop.api.auth.router.authenticate_user", AsyncMock(return_value=None)
    ):
        with TestClient(app) as client:
            response = client.post(
                "/auth/token/json",
                headers={"X-Forwarded-For": forwarded},
                json={
                    "username": test_user.username,
                    "password": "synthetic-wrong-password",
                },
            )
    assert response.status_code == 401
    from preloop.models.crud import crud_audit_log

    rows = crud_audit_log.get_by_account(
        db_session, account_id=account_id, action="auth.login.failed"
    )
    assert len(rows) == 1
    assert rows[0].ip_address is None


def test_sso_identifier_labels_survive_without_protocol_secrets() -> None:
    person_id = uuid4()
    clean = sanitize_auth_payload(
        {
            "name": "Client-secret rotation configuration",
            "domain": "identity.example",
            "idp_group": "api_key_admins",
            "oidc_issuer": "https://user:synthetic-secret@idp.example:8443/issuer?client_secret=synthetic-query#synthetic-fragment",
            "saml_idp_entity_id": "urn:example:client-secret-rotation",
            "changed": [
                "oidc_client_secret",
                "name",
                "synthetic-raw-token",
                {"token": "secret"},
            ],
            "break_glass_owner_ids": [
                person_id,
                "synthetic-invalid-id",
                {"token": "secret"},
            ],
            "oidc_client_secret": "synthetic-secret",
            "assertion": "synthetic-assertion",
        }
    )
    assert clean == {
        "name": "Client-secret rotation configuration",
        "domain": "identity.example",
        "idp_group": "api_key_admins",
        "oidc_issuer": "https://idp.example:8443/issuer",
        "saml_idp_entity_id": "urn:example:client-secret-rotation",
        "changed": ["name", "oidc_client_secret"],
        "break_glass_owner_ids": [str(person_id)],
    }
    assert "synthetic-secret" not in str(clean)
    assert "synthetic-query" not in str(clean)
    assert "synthetic-fragment" not in str(clean)


def test_sso_audit_identifiers_and_owner_lists_are_bounded() -> None:
    owner = str(uuid4())
    clean = sanitize_auth_payload(
        {
            "name": "a" * 300,
            "domain": "b" * 300,
            "idp_group": "c" * 600,
            "break_glass_owner_ids": [owner] * 101,
        }
    )
    assert len(clean["name"]) == 255
    assert len(clean["domain"]) == 253
    assert len(clean["idp_group"]) == 512
    assert clean["break_glass_owner_ids"] == [owner] * 100
    assert clean["break_glass_owner_ids_total"] == 101


@pytest.mark.parametrize("field", ["oidc_issuer", "saml_idp_entity_id"])
def test_identity_urls_remove_assertions_and_tokens(field: str) -> None:
    clean = sanitize_auth_payload(
        {
            field: "https://user:synthetic-password@idp.example/identity?SAMLResponse=synthetic-assertion&id_token=synthetic-token#synthetic-fragment"
        }
    )
    assert clean == {field: "https://idp.example/identity"}
