"""Identity resolution preserves only the provider identifiers and seat labels."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
from fastapi.testclient import TestClient

import base64
import asyncio
import json
from uuid import uuid4
from pathlib import Path
from datetime import datetime, timezone, timedelta

import pytest

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import provider_subscription as subscriptions
from preloop.services import claude_profile, provider_identity
from preloop.services.claude_profile import SeatProfile, SeatTokenRejectedError
from preloop.services.secret_service import get_secret_service
from preloop.services.claude_profile import parse_profile


def test_recorded_profile_fields() -> None:
    """protects: observed profile contract / fails_when: the plan is guessed
    / no_claim: unobserved provider plan names.
    """
    # Recorded and scrubbed upstream response, reduced to the fields under test.
    # https://github.com/Arwalk/wtf-claude/blob/515fdb7ca19f870c123152eee98edafbc8b9b473/testdata/profile.json
    path = Path(__file__).parents[1] / "fixtures/provider_identity/claude_profile.json"
    payload = json.loads(path.read_text())
    profile = parse_profile(payload)
    assert profile.organization_uuid == payload["organization"]["uuid"]
    assert profile.account_uuid == payload["account"]["uuid"]
    assert profile.email == "seat@example.com"
    assert profile.plan_label == "Ultra"
    payload["organization"]["plan_display_name"] = "Unobserved"
    # An unknown display name falls back to the organization type.
    assert parse_profile(payload).plan_label == "Max"
    payload["organization"]["organization_type"] = "unobserved"
    assert parse_profile(payload).plan_label is None


def test_codex_claim_labels() -> None:
    """protects: billing and member identifiers / fails_when: claims override the account
    / no_claim: token authentication.
    """
    claims = {
        "https://api.openai.com/auth": {
            "chatgpt_user_id": "member",
            "chatgpt_account_id": "other",
        },
        "https://api.openai.com/profile": {"email": "PERSON@EXAMPLE.COM"},
    }
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    identity = provider_identity.resolve_payload(
        "openai", {"account_id": "billing", "access": f"header.{body}.signature"}
    )
    assert identity and (
        identity.external_ref,
        identity.external_account_ref,
        identity.email,
    ) == ("billing", "member", "person@example.com")


@pytest.mark.parametrize("token", ["opaque", "a.!!!!.c", "a.W10.c"])
def test_malformed_codex_claims_fall_back(token: str) -> None:
    """protects: account fallback / fails_when: opaque tokens drop a known login
    / no_claim: upstream token validity.
    """
    identity = provider_identity.resolve_payload(
        "openai", {"account_id": "billing", "access": token}
    )
    assert (
        identity
        and identity.external_account_ref == "billing"
        and identity.email is None
    )
    assert provider_identity.resolve_payload("openai", {"access": token}) is None


def test_team_seats_failures_retries_and_rotation(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects: daily retries, cap, rotation, Team membership and privacy
    / fails_when: a failed lookup loses a login or retries after the cap
    / no_claim: live credentials.
    """
    now = datetime.now(timezone.utc)
    account = test_user.account_id
    secrets = []
    calls: list[str] = []
    reject = True

    def profile(token: str) -> SeatProfile:
        calls.append(token)
        if token.endswith("stale") and reject:
            raise SeatTokenRejectedError("token_rejected_upstream")
        member = "first" if token.endswith("first") else "second"
        return SeatProfile(
            member,
            test_user.email,
            "team" if "separate" not in token else "second-team",
        )

    monkeypatch.setattr(claude_profile, "fetch_profile", profile)
    for suffix in ("first", "stale", "separate"):
        secret = get_secret_service().create_local_secret_reference(
            db_session,
            account_id=account,
            name="Team login",
            secret_kind="ai_model_credentials",
            secret_value=json.dumps(
                {
                    "type": "oauth_anthropic_claude_code",
                    "access": f"synthetic-private-{suffix}",
                }
            ),
            meta_data={"credential_type": "oauth_anthropic_claude_code"},
        )
        secrets.append(secret.id)
    assert calls == []
    for key in secrets:
        assert provider_identity.resolve_login(db_session, account, key, now)
    for day in range(1, 7):
        assert not provider_identity.resolve_login(
            db_session, account, secrets[1], now + timedelta(days=day, seconds=-1)
        )
        assert provider_identity.resolve_login(
            db_session, account, secrets[1], now + timedelta(days=day)
        )
    assert not provider_identity.resolve_login(
        db_session, account, secrets[1], now + timedelta(days=8)
    )
    by_key = {
        r["secret"].id: r for r in subscriptions.list_for_account(db_session, account)
    }
    assert by_key[secrets[1]]["login"].identity_status == "unresolved"
    old_group = by_key[secrets[1]]["subscription"].id
    reject = False
    get_secret_service().create_local_secret_reference(
        db_session,
        account_id=account,
        name="Renewed login",
        secret_kind="ai_model_credentials",
        secret_value=json.dumps(
            {
                "type": "oauth_anthropic_claude_code",
                "access": "synthetic-private-renewed",
            }
        ),
        existing_secret_id=secrets[1],
        meta_data={"credential_type": "oauth_anthropic_claude_code"},
    )
    assert provider_identity.resolve_login(
        db_session, account, secrets[1], now + timedelta(days=8)
    )
    rows = {
        r["secret"].id: r for r in subscriptions.list_for_account(db_session, account)
    }
    assert rows[secrets[0]]["subscription"].id == rows[secrets[1]]["subscription"].id
    assert rows[secrets[0]]["seat"].id != rows[secrets[1]]["seat"].id
    assert rows[secrets[0]]["subscription"].id != rows[secrets[2]]["subscription"].id
    assert db_session.get(models.ProviderSubscription, old_group) is None
    assert len(calls) == 10
    audits = db_session.scalars(
        select(models.AuditLog).where(models.AuditLog.account_id == str(account))
    ).all()
    assert len([a for a in audits if a.action == "subscription.identity_resolved"]) == 3
    public = caplog.text + json.dumps([a.details for a in audits])
    assert "synthetic-private-" not in public
    assert test_user.email not in json.dumps([a.details for a in audits])


def test_batch_limit_and_obsolete_result(
    db_session: Session, test_user: models.User
) -> None:
    """protects: per-account bounds and upload races / fails_when: older work wins
    / no_claim: provider availability.
    """
    account, now = test_user.account_id, datetime.now(timezone.utc)
    for _ in range(23):
        db_session.add(
            models.SecretReference(
                account_id=account,
                name="Test login",
                secret_kind="ai_model_credentials",
                backend_type="local_encrypted",
                meta_data={"credential_type": "oauth_openai_codex"},
            )
        )
    db_session.flush()
    keys = [
        key
        for tenant, key in subscriptions.due_logins(db_session, now)
        if tenant == account
    ]
    assert len(set(keys)) == 20
    key = keys[0]
    secret = subscriptions.claim_identity(db_session, account, key, now)
    assert secret
    secret.version += 1
    db_session.flush()
    subscriptions.finish_identity(
        db_session,
        account,
        key,
        now,
        subscriptions.ProviderIdentity("openai", "old", "old", None, "token_claims"),
    )
    rows = subscriptions.list_for_account(db_session, account)
    assert all(r["login"].identity_status == "unresolved" for r in rows)


def test_upload_and_rotation_return_before_profile(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects: upload latency and secret privacy / fails_when: a request enters
    the blocking transport or exposes a token / no_claim: live provider latency.
    """
    now = datetime.now(timezone.utc)
    account = test_user.account_id
    entered, release = Event(), Event()
    access, refresh = "synthetic-private-upload", "synthetic-private-refresh"

    def get(url: str, **kwargs: Any) -> httpx.Response:
        entered.set()
        assert release.wait(5), "the transport blocked the upload"
        return httpx.Response(
            200,
            json={
                "account": {"uuid": "member", "email": "seat@example.com"},
                "organization": {"uuid": "team"},
            },
        )

    monkeypatch.setattr(claude_profile.httpx, "get", get)
    credential = {
        "credential_type": "oauth_anthropic_claude_code",
        "credential_payload": {"access": access, "refresh": refresh},
    }
    response = client.post(
        "/api/v1/ai-models",
        json={
            "name": "Claude login",
            "provider_name": "anthropic",
            "model_identifier": "claude-sonnet-4-5",
            **credential,
        },
    )
    assert response.status_code == 201
    assert not entered.is_set()
    rows = subscriptions.list_for_account(db_session, account)
    key = rows[0]["secret"].id
    assert rows[0]["login"].identity_status == "unresolved"
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            provider_identity.resolve_login, db_session, account, key, now
        )
        try:
            assert entered.wait(5)
            # No transaction or database lock is held for the upstream request.
            assert not db_session.in_transaction()
        finally:
            release.set()
        assert future.result()
    assert not provider_identity.resolve_login(db_session, account, key, now)
    entered.clear()
    rotated = client.put(
        f"/api/v1/ai-models/{response.json()['id']}",
        json={
            "credential_type": "oauth_anthropic_claude_code",
            "credential_payload": {"access": access + "-new"},
        },
    )
    assert rotated.status_code == 200 and not entered.is_set()
    assert provider_identity.resolve_login(
        db_session, account, key, now + timedelta(seconds=1)
    )
    listed = client.get("/api/v1/account/subscriptions")
    assert listed.status_code == 200
    audit = db_session.scalars(
        select(models.AuditLog).where(models.AuditLog.account_id == account)
    ).all()
    public = (
        caplog.text
        + response.text
        + rotated.text
        + listed.text
        + json.dumps([a.details for a in audit])
    )
    assert access not in public and refresh not in public


def test_retry_succeeds_without_rotation(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects: recovery with the current token / fails_when: a transient outage
    leaves a second placeholder / no_claim: live availability.
    """
    now, account = datetime.now(timezone.utc), test_user.account_id
    key = (
        get_secret_service()
        .create_local_secret_reference(
            db_session,
            account_id=account,
            name="Pending login",
            secret_kind="ai_model_credentials",
            secret_value=json.dumps({"access": "fixture-opaque"}),
            meta_data={"credential_type": "oauth_anthropic_claude_code"},
        )
        .id
    )
    fetch = Mock(
        side_effect=[
            SeatTokenRejectedError("no_organization"),
            SeatProfile("member", "seat@example.com", "team"),
        ]
    )
    monkeypatch.setattr(claude_profile, "fetch_profile", fetch)
    assert provider_identity.resolve_login(db_session, account, key, now)
    rows = subscriptions.list_for_account(db_session, account)
    assert len(rows) == 1 and rows[0]["login"].identity_status == "failed"
    placeholder = rows[0]["subscription"].id
    assert not provider_identity.resolve_login(
        db_session, account, key, now + timedelta(hours=23)
    )
    assert provider_identity.resolve_login(
        db_session, account, key, now + timedelta(days=1)
    )
    rows = subscriptions.list_for_account(db_session, account)
    assert len(rows) == 1 and rows[0]["login"].identity_status == "resolved"
    assert db_session.get(models.ProviderSubscription, placeholder) is None
    assert fetch.call_count == 2


@pytest.mark.asyncio
async def test_backfill_survives_bad_batch_and_login(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """protects: worker progress / fails_when: one exception stops other accounts
    or exposes credential material / no_claim: provider uptime.
    """
    pairs = [(uuid4(), uuid4()), (uuid4(), uuid4())]
    marker = "synthetic-private-exception-context"
    get_due = Mock(side_effect=[RuntimeError(marker), pairs])
    resolve = Mock(side_effect=[ValueError(marker), True])
    monkeypatch.setattr(provider_identity, "get_session_factory", lambda: MagicMock())
    monkeypatch.setattr(subscriptions, "due_logins", get_due)
    monkeypatch.setattr(provider_identity, "resolve_login", resolve)
    delay = AsyncMock(side_effect=[None, asyncio.CancelledError()])
    monkeypatch.setattr(provider_identity.asyncio, "sleep", delay)
    with pytest.raises(asyncio.CancelledError):
        await provider_identity.run_identity_backfill()
    assert [call.args[1:3] for call in resolve.call_args_list] == pairs
    assert delay.await_count == 2 and get_due.call_count == 2
    assert marker not in caplog.text


def test_backfill_profile_calls(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=backfill bound / fails_when=resolved or duplicate call / no_claim=latency."""
    account, now = test_user.account_id, datetime.now(timezone.utc)
    calls: list[str] = []

    def profile(token: str) -> SeatProfile:
        calls.append(token)
        return SeatProfile("member", test_user.email, "team")

    monkeypatch.setattr(claude_profile, "fetch_profile", profile)
    for index in range(24):
        secret = get_secret_service().create_local_secret_reference(
            db_session,
            account_id=account,
            name="Test login",
            secret_kind="ai_model_credentials",
            secret_value=json.dumps(
                {"type": "oauth_anthropic_claude_code", "access": f"synthetic-{index}"}
            ),
            meta_data={"credential_type": "oauth_anthropic_claude_code"},
        )
        if index == 0:
            assert provider_identity.resolve_login(db_session, account, secret.id, now)
    db_session.flush()
    calls.clear()
    for expected in [20, 3, 0]:
        before = len(calls)
        for tenant, key in subscriptions.due_logins(db_session, now):
            if tenant == account:
                provider_identity.resolve_login(db_session, account, key, now)
        assert len(calls) - before == expected
        assert len(set(calls)) == len(calls)
        assert "synthetic-0" not in calls
