"""Integration coverage for seat-owned quota in the gateway and account API."""

from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import provider_subscription as subscriptions
from preloop.models.crud import provider_seat_quota as quota
from preloop.services import subscription_quota
from preloop.services.claude_profile import SeatProfile
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from tests.services.test_subscription_quota import _secret, _window


def test_two_logins_share_latest_windows(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: shared seat / fails_when: logins disagree / no_claim: live headers."""
    identity = subscriptions.ProviderIdentity(
        "openai", "plan", "member", None, "token_claims"
    )
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="", user=test_user)
    )
    now = datetime.now(timezone.utc)
    for index, percent in enumerate((72, 76)):
        secret = _secret(db_session, test_user.account_id, "oauth_openai_codex")
        subscriptions.attach_login(
            db_session, test_user.account_id, secret.id, identity
        )
        service._record_subscription_quota(
            SimpleNamespace(credentials_secret_id=secret.id, id=None),
            {
                "x-codex-primary-used-percent": str(percent),
                "x-codex-primary-window-minutes": "10080",
            },
            observed_at=now - timedelta(minutes=1 - index),
            agent_name=f"agent-{index}",
        )

    response = client.get("/api/v1/account/subscriptions")
    assert response.status_code == 200
    data = response.json()
    (group,) = data["provider_subscriptions"]
    (seat,) = group["seats"]
    (window,) = seat["windows"]
    assert len(seat["login_ids"]) == 2
    assert (window["used_percent"], window["remaining_percent"]) == (76, 24)
    assert window["source"] == "gateway_headers" and window["state"] == "current"
    assert datetime.fromisoformat(window["observed_at"]) == now
    for login in data["subscriptions"]:
        assert login["quota"]["windows"] == [window]
        assert login["quota"]["last_agent_name"] == "agent-1"


def test_forwarded_seats_ignore_model_credentials(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: org seat attribution / fails_when: shared login overwritten
    / no_claim: transport or profile lookup.
    """
    secret = _secret(db_session, test_user.account_id)
    now = datetime.now(timezone.utc)
    for member, secret_id, used in [("a", secret.id, "0.2"), ("b", None, "0.8")]:
        context = ModelGatewayAuthContext(
            token="",
            user=test_user,
            auth_method="claude_seat",
            seat_oauth_token="synthetic",
            seat_profile=SeatProfile(member, "", "team"),
        )
        service = OpenAIGatewayService(db_session, context.snapshot())
        service._record_subscription_quota(
            SimpleNamespace(id=None, credentials_secret_id=secret_id),
            {"anthropic-ratelimit-unified-7d-utilization": used},
            observed_at=now,
            agent_name=None,
        )
    data = client.get("/api/v1/account/subscriptions").json()
    (login,) = data["subscriptions"]
    assert login["quota"] is None
    (group,) = [
        g for g in data["provider_subscriptions"] if g["id"] != login["subscription_id"]
    ]
    assert group["origin"] == "detected" and len(group["seats"]) == 2
    assert {s["windows"][0]["used_percent"] for s in group["seats"]} == {20, 80}
    assert all(
        s["login_ids"] == [] and s["identity_source"] == "provider_profile"
        for s in group["seats"]
    )


def test_missing_login_then_identity_resolution(
    db_session: Session, test_user: models.User
) -> None:
    """protects: pre-backfill traffic / fails_when: resolving loses the window
    / no_claim: remote identity accuracy.
    """
    secret = _secret(db_session, test_user.account_id)
    db_session.execute(
        delete(models.ProviderSubscriptionLogin).where(
            models.ProviderSubscriptionLogin.secret_reference_id == secret.id
        )
    )
    now = datetime.now(timezone.utc)
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="", user=test_user)
    )
    service._record_subscription_quota(
        SimpleNamespace(id=None, credentials_secret_id=secret.id),
        {"anthropic-ratelimit-unified-7d-utilization": "0.72"},
        observed_at=now,
        agent_name="sample",
    )
    (placeholder,) = subscriptions.list_for_account(db_session, test_user.account_id)
    assert placeholder["login"].identity_status == "unresolved"
    old_id = placeholder["seat"].id
    resolved = subscriptions.attach_login(
        db_session,
        test_user.account_id,
        secret.id,
        subscriptions.ProviderIdentity(
            "anthropic", "team", "member", None, "provider_profile"
        ),
    )
    db_session.expire_all()
    assert resolved.id != old_id and resolved.identity_source == "provider_profile"
    assert resolved.last_reading["agent_name"] == "sample"
    (window,) = quota.list_for_account(db_session, test_user.account_id)[resolved.id]
    assert (window.used_percent, window.observed_at) == (72, now)


def test_seat_throttle_statement_count(
    db_session: Session, test_user: models.User
) -> None:
    """protects: gateway SQL budget / fails_when: throttled reads touch PostgreSQL
    / no_claim: wall-clock latency.
    """
    account_id = test_user.account_id
    identity = subscriptions.ProviderIdentity(
        "openai", "plan", "member", None, "token_claims"
    )
    login_ids = []
    for _ in range(2):
        secret = _secret(db_session, account_id, "oauth_openai_codex")
        subscriptions.attach_login(db_session, account_id, secret.id, identity)
        login_ids.append(secret.id)
    context = ModelGatewayAuthContext(token="", user=test_user).snapshot()
    service = OpenAIGatewayService(db_session, context)
    now = datetime.now(timezone.utc)
    statements: list[str] = []
    connection = db_session.connection()

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement.strip().split()[0].upper())

    def report(key: int, used: str) -> list[str]:
        statements.clear()
        service._record_subscription_quota(
            SimpleNamespace(
                id=None, credentials_secret_id=login_ids[key], credentials_version=1
            ),
            {
                "x-codex-primary-window-minutes": "10080",
                "x-codex-primary-used-percent": used,
            },
            observed_at=now,
            agent_name=None,
        )
        return list(statements)

    event.listen(connection, "before_cursor_execute", capture)
    try:
        assert report(0, "72").count("SELECT") == 1
        assert report(0, "72") == report(1, "72") == []
        changed = report(1, "76")
        assert changed.count("SELECT") == 1 and changed.count("INSERT") == 1
        assert report(0, "76") == []
    finally:
        event.remove(connection, "before_cursor_execute", capture)


def test_failed_write_rolls_back_and_retries(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects: failure isolation / fails_when: partial data or suppressed retry
    / no_claim: availability during an outage.
    """
    secret = _secret(db_session, test_user.account_id)
    account_id, secret_id = test_user.account_id, secret.id
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="", user=test_user).snapshot()
    )
    model = SimpleNamespace(id=None, credentials_secret_id=secret_id)
    db_session.commit()
    now = datetime.now(timezone.utc)
    headers = {"anthropic-ratelimit-unified-5h-utilization": "0.5"}
    real = quota.record

    def fail(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise ValueError("synthetic private detail")

    with monkeypatch.context() as override:
        override.setattr(quota, "record", fail)
        service._record_subscription_quota(
            model, headers, observed_at=now, agent_name=None
        )
    assert "Could not record subscription quota" in caplog.text
    assert "synthetic private detail" not in caplog.text
    assert quota.list_for_account(db_session, account_id) == {}
    service._record_subscription_quota(model, headers, observed_at=now, agent_name=None)
    (windows,) = quota.list_for_account(db_session, account_id).values()
    assert windows[0].used_percent == 50


def test_window_freshness_and_sources(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects: individual clocks and sources / fails_when: stale/reset conflated
    / no_claim: provider-supplied accuracy.
    """
    from preloop.api.endpoints import subscriptions as endpoint

    now = datetime.now(timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now

    monkeypatch.setattr(endpoint, "datetime", Clock)
    account = test_user.account_id
    secret = _secret(db_session, account)
    seat, _ = subscriptions.quota_seat_for_login(
        db_session, account, secret.id, "anthropic"
    )
    for key, source, age, used, reset in [
        ("current", "gateway_headers", timedelta(minutes=15), 72, None),
        ("recent", "provider_api", timedelta(days=1, minutes=-2), 105, None),
        ("stale", "device", timedelta(days=1, seconds=1), 80, now + timedelta(hours=1)),
        ("reset", "derived", timedelta(), 65, now + timedelta(minutes=1)),
    ]:
        quota.record(
            db_session, account, seat, [_window(key, used, reset)], source, now - age
        )
    quota.record(db_session, account, seat, [_window("current", 75)], "device", now)
    quota.record(
        db_session,
        account,
        seat,
        [_window("current", 10)],
        "derived",
        now - timedelta(hours=1),
    )
    now += timedelta(minutes=2)
    response = client.get("/api/v1/account/subscriptions")
    assert response.status_code == 200
    windows = response.json()["provider_subscriptions"][0]["seats"][0]["windows"]
    assert {
        w["key"]: (w["state"], w["remaining_percent"], w["source"]) for w in windows
    } == {
        "current": ("current", 25, "device"),
        "recent": ("recent", 0, "provider_api"),
        "stale": ("stale", 20, "device"),
        "reset": ("reset", None, "derived"),
    }


def test_http_job_uses_a_worker_session(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects: nonblocking HTTP hook / fails_when: response waits for PostgreSQL
    / no_claim: throughput under saturation.
    """
    from uuid import uuid4

    started, release, finished = Event(), Event(), Event()
    observations = []

    def slow_write(
        reading: subscription_quota.GatewayQuotaReading, db: Session
    ) -> None:
        started.set()
        if release.wait(timeout=5):
            observations.append((reading, db.get_bind()))
        finished.set()

    monkeypatch.setattr(subscription_quota.GatewayQuotaReading, "persist", slow_write)
    reading = subscription_quota.GatewayQuotaReading(
        uuid4(),
        None,
        None,
        None,
        datetime.now(timezone.utc),
        subscription_quota.QuotaObservation("anthropic", [_window("5h", 25)]),
        SeatProfile("member", "", "team"),
        None,
        None,
    )
    try:
        subscription_quota.submit(db_engine, reading)
        assert started.wait(timeout=5) and not finished.is_set()
    finally:
        release.set()
    assert finished.wait(timeout=5) and observations == [(reading, db_engine)]


def test_rejected_late_read_does_not_throttle_next_change(
    db_session: Session, test_user: models.User
) -> None:
    """protects: throttle after restart / fails_when: rejected value masks a change
    / no_claim: cross-process cache coherence.
    """
    secret = _secret(db_session, test_user.account_id)
    account = test_user.account_id
    model = SimpleNamespace(id=None, credentials_secret_id=secret.id)
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="", user=test_user).snapshot()
    )
    now = datetime.now(timezone.utc)
    for seconds, value in [(0, "0.9"), (-5, "0.7"), (5, "0.7")]:
        if seconds == -5:
            subscription_quota.reset_write_cache()
        service._record_subscription_quota(
            model,
            {"anthropic-ratelimit-unified-7d-utilization": value},
            observed_at=now + timedelta(seconds=seconds),
            agent_name=None,
        )
    (windows,) = quota.list_for_account(db_session, account).values()
    assert (windows[0].used_percent, windows[0].observed_at) == (
        70,
        now + timedelta(seconds=5),
    )


def test_oversized_headers_preserve_distinct_windows(
    db_session: Session, test_user: models.User
) -> None:
    """protects: bounded header storage / fails_when: one long field drops a seat's
    quota or combines windows / no_claim: meanings of unknown provider keys.
    """
    secret = _secret(db_session, test_user.account_id)
    account = test_user.account_id
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="", user=test_user).snapshot()
    )
    model = SimpleNamespace(id=None, credentials_secret_id=secret.id)
    prefix = "w" * 64
    headers = {"anthropic-ratelimit-unified-5h-utilization": "0.61"}
    for suffix in ("x", "y"):
        key = f"anthropic-ratelimit-unified-{prefix}{suffix}"
        headers.update(
            {
                f"{key}-utilization": "0.25",
                f"{key}-status": "s" * 80,
                f"{key}-usage-scope": prefix + suffix,
            }
        )
    service._record_subscription_quota(
        model, headers, observed_at=datetime.now(timezone.utc), agent_name=None
    )
    (windows,) = quota.list_for_account(db_session, account).values()
    assert len(windows) == 3 and any(
        w.window_key == "5h" and w.used_percent == 61 for w in windows
    )
    oversized = [w for w in windows if w.window_key != "5h"]
    assert (
        len({w.window_key for w in oversized})
        == len({w.scope_ref for w in oversized})
        == 2
    )
    assert all(
        len(w.window_key) <= 64
        and len(w.scope_ref) <= 64
        and len(w.label) <= 64
        and len(w.status) <= 64
        for w in oversized
    )


def test_additional_billing_provider_does_not_break_coverage(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: broader provider groups / fails_when: coverage counts raise for an
    allowed provider / no_claim: detecting or pricing additional providers.
    """
    secret = _secret(db_session, test_user.account_id)
    seat, _ = subscriptions.quota_seat_for_login(
        db_session, test_user.account_id, secret.id, "anthropic"
    )
    member = db_session.get(models.ProviderSubscriptionSeat, seat)
    plan = db_session.get(models.ProviderSubscription, member.subscription_id)
    plan.provider = "other"
    db_session.flush()
    response = client.get("/api/v1/account/subscriptions")
    assert response.status_code == 200
    data = response.json()
    assert data["provider_subscriptions"][0]["provider"] == "other"
    assert all(note["subscriptions"] == 0 for note in data["providers"])
