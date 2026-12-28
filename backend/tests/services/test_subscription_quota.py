"""Subscription quota windows: header parsing, storage and the gateway hook."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_secret_reference,
    crud_subscription_quota,
    provider_subscription as subscriptions,
    provider_seat_quota as quota_windows,
)
from preloop.services import subscription_quota
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.rate_limit_telemetry import parse_rate_limit_headers

# Recorded shape of a Claude subscription response (values are synthetic).
ANTHROPIC_HEADERS = {
    "anthropic-ratelimit-unified-status": "allowed_warning",
    "anthropic-ratelimit-unified-reset": "1795957200",
    "anthropic-ratelimit-unified-representative-claim": "seven_day",
    "anthropic-ratelimit-unified-overage-status": "rejected",
    "anthropic-ratelimit-unified-5h-utilization": "0.12",
    "anthropic-ratelimit-unified-5h-reset": "1795400000",
    "anthropic-ratelimit-unified-5h-status": "allowed",
    "anthropic-ratelimit-unified-7d-utilization": "0.83",
    "anthropic-ratelimit-unified-7d-reset": "1795957200",
    "anthropic-ratelimit-unified-7d-status": "allowed_warning",
    "anthropic-ratelimit-unified-7d-surpassed-threshold": "0.75",
    "anthropic-ratelimit-unified-7d_oi-utilization": "0.4",
    "anthropic-ratelimit-unified-7d_oi-reset": "1795957200",
    "content-type": "application/json",
}

CODEX_HEADERS = {
    "x-codex-primary-used-percent": "37.5",
    "x-codex-primary-window-minutes": "300",
    "x-codex-primary-reset-after-seconds": "600",
    "x-codex-secondary-used-percent": "64",
    "x-codex-secondary-window-minutes": "10080",
    "x-codex-secondary-reset-at": "1795957200",
    "x-codex-turn-state": "opaque",
}


@pytest.fixture(autouse=True)
def _reset_throttle() -> Iterator[None]:
    subscription_quota.reset_write_cache()
    yield
    subscription_quota.reset_write_cache()


def test_parses_anthropic_unified_windows() -> None:
    """protects=unified labels and use; fails_when=scoped span lost; no_claim=plan."""
    obs = subscription_quota.parse_quota_headers(ANTHROPIC_HEADERS)
    assert obs is not None
    assert obs.provider == "anthropic"
    assert obs.status == "allowed_warning"
    assert [w["key"] for w in obs.windows] == ["5h", "7d", "7d_oi"]
    five, week, other = obs.windows
    assert five["label"] == "5-hour" and five["used_percent"] == 12.0
    assert five["resets_at"] == "2026-11-23T02:13:20+00:00"
    assert week["label"] == "Weekly" and week["used_percent"] == 83.0
    assert week["status"] == "allowed_warning"
    assert other["label"] == "Weekly (some models)" and other["used_percent"] == 40.0
    assert obs.details["representative_claim"] == "seven_day"
    assert obs.details["overage_status"] == "rejected"


def test_parses_codex_primary_and_secondary_windows():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    obs = subscription_quota.parse_quota_headers(CODEX_HEADERS, now=now)
    assert obs is not None
    assert obs.provider == "openai-codex"
    primary, secondary = obs.windows
    assert primary["label"] == "5-hour" and primary["used_percent"] == 37.5
    assert primary["resets_at"] == (now + timedelta(seconds=600)).isoformat()
    assert secondary["label"] == "Weekly" and secondary["used_percent"] == 64.0
    assert secondary["resets_at"] == "2026-11-29T13:00:00+00:00"


@pytest.mark.parametrize(
    "headers",
    [
        None,
        {},
        {"anthropic-ratelimit-requests-remaining": "4"},
        {"x-codex-primary-used-percent": "not-a-number"},
    ],
)
def test_no_quota_headers_yields_nothing(headers):
    obs = subscription_quota.parse_quota_headers(headers)
    assert obs is None or obs.windows == []


def test_raw_capture_keeps_codex_window_headers_but_not_turn_state():
    snapshot = parse_rate_limit_headers(CODEX_HEADERS)
    assert snapshot is not None
    assert "x-codex-primary-used-percent" in snapshot.raw
    assert "x-codex-turn-state" not in snapshot.raw


def test_unchanged_observation_is_throttled_changed_is_not() -> None:
    """protects: seat throttle / fails_when: changes skipped / no_claim: DB reads."""
    obs = subscription_quota.parse_quota_headers(ANTHROPIC_HEADERS)
    now = datetime.now(timezone.utc)
    assert obs is not None
    assert not subscription_quota.recently_recorded(
        ("pending",), obs.fingerprint(), now, seat_id="pending-seat", reserve=True
    )
    assert subscription_quota.recently_recorded(
        ("sibling",), obs.fingerprint(), now, seat_id="pending-seat", reserve=True
    )
    assert not subscription_quota.recently_recorded(
        ("login",), obs.fingerprint(), now, seat_id="s1"
    )
    subscription_quota.remember_write("s1", obs.fingerprint(), now)
    assert subscription_quota.recently_recorded(("login",), obs.fingerprint(), now)
    assert not subscription_quota.recently_recorded(
        ("other",), obs.fingerprint(), now, seat_id="s2"
    )
    changed = subscription_quota.parse_quota_headers(
        {**ANTHROPIC_HEADERS, "anthropic-ratelimit-unified-7d-utilization": "0.84"}
    )
    assert not subscription_quota.recently_recorded(
        ("login",), changed.fingerprint(), now
    )


def _secret(
    db_session: Session,
    account_id: UUID,
    credential_type: str = "oauth_anthropic_claude_code",
    *,
    created_at: datetime | None = None,
) -> models.SecretReference:
    """Create an inert login, optionally backdated to exercise idle sorting."""
    return crud_secret_reference.create(
        db_session,
        obj_in={
            "account_id": account_id,
            "name": "Subscription login",
            "backend_type": "local_encrypted",
            "secret_kind": "ai_model_credentials",
            "encrypted_value": "x",
            "status": "active",
            "meta_data": {"credential_type": credential_type},
            **({"created_at": created_at} if created_at else {}),
        },
        commit=False,
    )


def _model(
    db_session: Session,
    account_id: UUID,
    secret: models.SecretReference,
    name: str = "Claude Code Opus",
) -> models.AIModel:
    """Attach the model to its account-owned fixture login through CRUD."""
    return crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": name,
            "credentials_secret_id": secret.id,
            "provider_name": "anthropic",
            "model_identifier": "claude-sonnet-4-5",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": f"anthropic/{name}",
                    "provider_adapter": "preloop",
                }
            },
        },
        account_id=account_id,
    )


def test_record_keeps_newest_observation(
    db_session: Session, test_user: models.User
) -> None:
    """protects: latest usage / fails_when: old arrival wins / no_claim: concurrent commits."""
    secret = _secret(db_session, test_user.account_id)
    now = datetime.now(timezone.utc)
    _record(db_session, test_user.account_id, secret.id, now, _window("7d", 50))
    _record(
        db_session,
        test_user.account_id,
        secret.id,
        now - timedelta(seconds=5),
        _window("7d", 10),
    )
    (window,) = _windows(db_session, test_user.account_id)
    assert window.used_percent == 50


def test_gateway_records_quota_per_seat(
    db_session: Session, test_user: models.User
) -> None:
    """protects: proxied headers / fails_when: writes legacy quota / no_claim: live usage."""
    secret = _secret(db_session, test_user.account_id)
    _model(db_session, test_user.account_id, secret)
    _model(db_session, test_user.account_id, secret, name="Claude Code Haiku")
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="t", user=test_user)
    )
    upstream_response = MagicMock()
    upstream_response.status_code = 200
    upstream_response.headers = {
        k: v for k, v in ANTHROPIC_HEADERS.items() if not k.endswith("reset")
    }
    upstream_response.json.return_value = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": "Hello"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 3, "output_tokens": 2},
    }
    upstream_client = MagicMock()
    upstream_client.post.return_value = upstream_response
    credentials = MagicMock(
        credential_type="oauth_anthropic_claude_code", value="sk-ant-oat01-x"
    )
    with (
        patch("preloop.services.openai_gateway.get_secret_service") as secrets,
        patch(
            "preloop.services.openai_gateway._anthropic_passthrough_http_client",
            return_value=upstream_client,
        ),
    ):
        secrets.return_value.resolve_ai_model_credentials.return_value = credentials
        service.create_message(
            {
                "model": "anthropic/Claude Code Opus",
                "max_tokens": 16,
                "system": [
                    {
                        "type": "text",
                        "text": "You are Claude Code, Anthropic's official CLI "
                        "for Claude.",
                    }
                ],
                "messages": [{"role": "user", "content": "Hi"}],
            }
        )

    (entry,) = subscriptions.list_for_account(db_session, test_user.account_id)
    assert {m.name for m in entry["models"]} == {
        "Claude Code Opus",
        "Claude Code Haiku",
    }
    assert entry["subscription"].provider == "anthropic"
    context = entry["seat"].last_reading
    assert context["status"] == "allowed_warning"
    assert context["user_id"] == str(test_user.id)
    assert [w.window_key for w in _windows(db_session, test_user.account_id)] == [
        "5h",
        "7d",
        "7d_oi",
    ]
    assert not crud_subscription_quota.get_multi(
        db_session, secret_reference_id=secret.id
    )


def test_subscriptions_endpoint_lists_rows_and_provider_notes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: provider coverage / fails_when: legacy row loses quota / no_claim: fees."""
    secret = _secret(db_session, test_user.account_id)
    _model(db_session, test_user.account_id, secret)
    codex = _secret(db_session, test_user.account_id, "oauth_openai_codex")
    _model(db_session, test_user.account_id, codex, name="Codex CLI")
    _record(
        db_session,
        test_user.account_id,
        secret.id,
        datetime.now(timezone.utc),
        *subscription_quota.parse_quota_headers(
            {k: v for k, v in ANTHROPIC_HEADERS.items() if not k.endswith("reset")}
        ).windows,
        status="allowed_warning",
    )
    db_session.flush()

    response = client.get("/api/v1/account/subscriptions")
    assert response.status_code == 200, response.text
    body = response.json()
    by_provider = {row["provider"]: row for row in body["subscriptions"]}
    claude = by_provider["anthropic"]
    assert claude["provider_label"] == "Claude"
    assert claude["quota"]["windows"][1]["used_percent"] == 83.0
    assert claude["quota"]["source"] == "gateway_headers"
    assert by_provider["openai-codex"]["quota"] is None
    notes = {note["provider"]: note for note in body["providers"]}
    assert notes["anthropic"]["subscriptions"] == 1
    assert notes["cursor"]["tracked"] is False
    assert "no API" in notes["cursor"]["note"]
    copilot = notes["github-copilot"]
    assert copilot["tracked"] is False
    # The note names the import and links to it, not to a page of one console.
    assert copilot["href"] == "/console/spend/imports"
    assert copilot["href_label"] == "Connect the Copilot import"
    assert "Cost page" not in copilot["note"]
    assert notes["cursor"]["href"] is None


def test_codex_relative_reset_does_not_defeat_throttle() -> None:
    """protects: relative resets / fails_when: equal windows rewrite / no_claim: rate."""
    headers = {
        "x-codex-primary-used-percent": "20",
        "x-codex-primary-window-minutes": "300",
        "x-codex-primary-reset-after-seconds": "600",
    }
    first = subscription_quota.parse_quota_headers(
        headers, now=datetime(2026, 11, 28, 12, 0, 0, 100, tzinfo=timezone.utc)
    )
    later = subscription_quota.parse_quota_headers(
        {**headers, "x-codex-primary-reset-after-seconds": "590"},
        now=datetime(2026, 11, 28, 12, 0, 10, 250, tzinfo=timezone.utc),
    )
    now = datetime.now(timezone.utc)
    subscription_quota.remember_write("codex", first.fingerprint(), now)
    assert subscription_quota.recently_recorded(
        ("codex",), later.fingerprint(), now, seat_id="codex"
    )


def test_snapshot_carries_header_arrival_time():
    before = datetime.now(timezone.utc)
    snapshot = parse_rate_limit_headers(ANTHROPIC_HEADERS)
    assert snapshot is not None
    assert before <= snapshot.observed_at <= datetime.now(timezone.utc)


def test_older_capture_written_later_does_not_overwrite(
    db_session: Session, test_user: models.User
) -> None:
    """protects: stream arrival time / fails_when: old headers win / no_claim: transport."""
    secret = _secret(db_session, test_user.account_id)
    model = _model(db_session, test_user.account_id, secret)
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="t", user=test_user)
    )
    stream_opened = datetime.now(timezone.utc) - timedelta(minutes=3)
    short_request = datetime.now(timezone.utc)
    headers = {k: v for k, v in ANTHROPIC_HEADERS.items() if not k.endswith("reset")}
    fresh = {**headers, "anthropic-ratelimit-unified-7d-utilization": "0.9"}
    service._record_subscription_quota(
        model, fresh, observed_at=short_request, agent_name=None
    )
    subscription_quota.reset_write_cache()
    service._record_subscription_quota(
        model, headers, observed_at=stream_opened, agent_name=None
    )
    db_session.expire_all()
    weekly = next(
        w for w in _windows(db_session, test_user.account_id) if w.window_key == "7d"
    )
    assert weekly.used_percent == 90


def test_codex_empty_secondary_slot() -> None:
    """protects=weekly only; fails_when=zero slot survives; no_claim=plan identity."""
    obs = subscription_quota.parse_quota_headers(
        {
            "x-codex-primary-window-minutes": "10080",
            "x-codex-primary-used-percent": "40",
            "x-codex-secondary-used-percent": "0",
            "x-codex-secondary-window-minutes": "0",
            "x-codex-secondary-reset-at": "",
            "x-codex-secondary-reset-after-seconds": "0",
        }
    )
    assert obs is not None
    assert [w["label"] for w in obs.windows] == ["Weekly"]


def test_codex_slot_with_absolute_reset_or_duration() -> None:
    """protects=both real slots; fails_when=either is lost; no_claim=plan limits."""
    obs = subscription_quota.parse_quota_headers(
        {
            "x-codex-primary-window-minutes": "300",
            "x-codex-secondary-reset-at": "1800000000",
        }
    )
    assert obs is not None
    assert [w["key"] for w in obs.windows] == ["primary", "secondary"]


@pytest.mark.parametrize("after", ["0", "-1"])
def test_codex_nonpositive_relative_reset(after: str) -> None:
    """protects=unknown reset; fails_when=reset becomes now; no_claim=reset cadence."""
    obs = subscription_quota.parse_quota_headers(
        {
            "x-codex-primary-window-minutes": "300",
            "x-codex-primary-used-percent": "10",
            "x-codex-primary-reset-after-seconds": after,
            "x-codex-secondary-reset-after-seconds": "600",
        }
    )
    assert obs is not None
    assert [(w["key"], w["resets_at"]) for w in obs.windows] == [("primary", None)]


def test_anthropic_scoped_window_label() -> None:
    """protects=scoped span; fails_when=raw suffix or no duration; no_claim=models."""
    obs = subscription_quota.parse_quota_headers(
        {
            "anthropic-ratelimit-unified-7d-utilization": "0.41",
            "anthropic-ratelimit-unified-7d_oi-utilization": "0.31",
        }
    )
    assert obs is not None
    assert [(w["key"], w["label"], w["window_minutes"]) for w in obs.windows] == [
        ("7d", "Weekly", 10080),
        ("7d_oi", "Weekly (some models)", 10080),
    ]


@pytest.mark.parametrize(
    "value, expected", [("true", True), ("false", False), ("?", None)]
)
def test_anthropic_scope_fields(value: str, expected: bool | None) -> None:
    """protects=scope and verdict; fails_when=lost or guessed; no_claim=tier."""
    obs = subscription_quota.parse_quota_headers(
        {
            "anthropic-ratelimit-unified-7d_oi-utilization": "0.31",
            "anthropic-ratelimit-unified-7d_oi-usage-scope": "0123456789ab",
            "anthropic-ratelimit-unified-7d_oi-at-limit": value,
        }
    )
    assert obs is not None
    assert obs.windows[0]["scope_ref"] == "0123456789ab"
    assert obs.windows[0]["at_limit"] is expected


def test_anthropic_unknown_span_keeps_key() -> None:
    """protects=unknown span; fails_when=duration invented; no_claim=future meaning."""
    obs = subscription_quota.parse_quota_headers(
        {"anthropic-ratelimit-unified-special_oi-utilization": "0.2"}
    )
    assert obs is not None
    assert obs.windows[0]["label"] == "special_oi"
    assert obs.windows[0]["window_minutes"] is None
    assert obs.windows[0]["scope_ref"] is None
    assert obs.windows[0]["at_limit"] is None


def _record(
    db: Session,
    account_id: UUID,
    secret_id: UUID,
    at: datetime,
    *windows: dict[str, Any],
    status: str | None = None,
) -> None:
    """Record a synthetic gateway observation in the caller's transaction."""
    seat_id, _ = subscriptions.quota_seat_for_login(
        db, account_id, secret_id, "anthropic"
    )
    quota_windows.record(
        db,
        account_id,
        seat_id,
        list(windows),
        "gateway_headers",
        at,
        status=status,
        details={"status": status},
    )


def _windows(db: Session, account_id: UUID) -> list[models.ProviderSeatQuotaWindow]:
    """Read back the sole fixture seat's persisted windows."""
    (rows,) = quota_windows.list_for_account(db, account_id).values()
    return rows


def _window(key: str, used: int, resets_at: datetime | None = None) -> dict[str, Any]:
    """Build the JSON window shape accepted by the quota writer."""
    return {
        "key": key,
        "label": key,
        "used_percent": used,
        "resets_at": resets_at.isoformat() if resets_at else None,
    }


def test_partial_read_keeps_unexpired_and_undated_windows(
    db_session: Session, test_user: models.User
) -> None:
    """protects=retained reading times; fails_when=partial read erases; no_claim=UI."""
    secret = _secret(db_session, test_user.account_id)
    now = datetime.now(timezone.utc)
    first = now - timedelta(minutes=5)
    common = db_session, test_user.account_id, secret.id
    _record(
        *common,
        first,
        _window("7d", 5),
        _window("7d_oi", 7, now + timedelta(days=1)),
        _window("5h", 9),
    )
    _record(*common, now, _window("7d", 8))
    assert {
        w.window_key: (w.used_percent, w.observed_at)
        for w in _windows(db_session, test_user.account_id)
    } == {
        "7d": (8, now),
        "7d_oi": (7, first),
        "5h": (9, first),
    }


@pytest.mark.parametrize(
    "provider, first, later",
    [
        (
            "anthropic",
            _window("7d", 30) | {"window_minutes": 10080},
            _window("5h", 10) | {"window_minutes": 300},
        ),
        (
            "openai-codex",
            _window("secondary", 30) | {"window_minutes": 300},
            _window("primary", 10) | {"window_minutes": 10080},
        ),
    ],
)
def test_merge_keeps_provider_window_order(
    db_session: Session,
    test_user: models.User,
    provider: str,
    first: dict[str, Any],
    later: dict[str, Any],
) -> None:
    """protects=provider order; fails_when=late keys append; no_claim=window labels."""
    kind = (
        "oauth_openai_codex"
        if provider == "openai-codex"
        else "oauth_anthropic_claude_code"
    )
    secret = _secret(db_session, test_user.account_id, kind)
    now = datetime.now(timezone.utc)
    for window, at in [(first, now - timedelta(minutes=1)), (later, now)]:
        _record(db_session, test_user.account_id, secret.id, at, window)
    assert [w.window_key for w in _windows(db_session, test_user.account_id)] == [
        later["key"],
        first["key"],
    ]


def test_late_read_updates_only_older_windows(
    db_session: Session, test_user: models.User
) -> None:
    """protects=per-key replacement; fails_when=row clock wins; no_claim=parallelism."""
    secret = _secret(db_session, test_user.account_id)
    now = datetime.now(timezone.utc)
    common = db_session, test_user.account_id, secret.id
    _record(*common, now - timedelta(minutes=2), _window("7d_oi", 10))
    _record(*common, now, _window("7d", 90), status="latest")
    _record(
        *common, now - timedelta(minutes=1), _window("7d", 20), _window("7d_oi", 30)
    )
    windows = _windows(db_session, test_user.account_id)
    assert {w.window_key: w.used_percent for w in windows} == {"7d": 90, "7d_oi": 30}
    db_session.expire_all()
    context = db_session.get(
        models.ProviderSubscriptionSeat, windows[0].seat_id
    ).last_reading
    assert (context["observed_at"], context["status"], context["details"]) == (
        now.isoformat(),
        "latest",
        {"status": "latest"},
    )


def test_next_write_drops_only_expired_missing_window(
    db_session: Session, test_user: models.User
) -> None:
    """protects=expiry; fails_when=expired absent key survives; no_claim=read state."""
    secret = _secret(db_session, test_user.account_id)
    now = datetime.now(timezone.utc)
    common = db_session, test_user.account_id, secret.id
    _record(
        *common,
        now - timedelta(hours=2),
        _window("5h", 10, now - timedelta(hours=25)),
        _window("7d_oi", 20),
    )
    _record(*common, now, _window("7d", 30))
    assert {w.window_key for w in _windows(db_session, test_user.account_id)} == {
        "7d",
        "7d_oi",
    }
    # A slow response captured before the reset finishes after the pruning write.
    _record(
        *common,
        now - timedelta(minutes=90),
        _window("5h", 15, now - timedelta(hours=25)),
    )
    assert {w.window_key for w in _windows(db_session, test_user.account_id)} == {
        "7d",
        "7d_oi",
    }


@pytest.mark.parametrize("newer_first", [False, True])
def test_concurrent_first_writes_merge_windows(
    db_engine: Engine, newer_first: bool
) -> None:
    """protects=concurrent first insert; fails_when=any key regresses; no_claim=load."""
    with Session(db_engine) as db:
        account = crud_account.create(db, obj_in={"organization_name": "Quota fixture"})
        secret = _secret(db, account.id)
        account_id, secret_id = account.id, secret.id
        db.commit()
        first_staged = Event()
        second_writing = Event()
        now = datetime.now(timezone.utc)

        def write(at: datetime, used: int, key: str, first: bool) -> None:
            """Race two independent PostgreSQL transactions on the same credential."""
            with Session(db_engine) as writer:
                if not first:
                    assert first_staged.wait(timeout=10)

                    @event.listens_for(writer.connection(), "before_cursor_execute")
                    def writing(conn: Any, cursor: Any, sql: str, *args: Any) -> None:
                        if sql.startswith("UPDATE provider_subscription_seat "):
                            second_writing.set()

                _record(
                    writer,
                    account_id,
                    secret_id,
                    at,
                    _window("7d", used),
                    _window(key, used),
                )
                if first:
                    first_staged.set()
                    assert second_writing.wait(timeout=10)
                writer.commit()

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                old = pool.submit(
                    write, now - timedelta(minutes=1), 10, "7d_oi", not newer_first
                )
                new = pool.submit(write, now, 90, "5h", newer_first)
                old.result()
                new.result()
            windows = _windows(db, account_id)
            assert {w.window_key: w.used_percent for w in windows} == {
                "7d": 90,
                "5h": 90,
                "7d_oi": 10,
            }
            assert next(w.observed_at for w in windows if w.window_key == "7d") == now
        finally:
            crud_account.delete(db, id=account_id)


def test_endpoint_legacy_quota_freshness(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=legacy quota; fails_when=reset or clock lost; no_claim=new writes."""
    secret = _secret(db_session, test_user.account_id)
    _model(db_session, test_user.account_id, secret)
    now = datetime.now(timezone.utc)
    at = now - timedelta(days=2)
    _record(
        db_session,
        test_user.account_id,
        secret.id,
        at,
        _window("5h", 80, now - timedelta(hours=2)),
        _window("7d_oi", 20, now + timedelta(days=1)),
    )
    data = client.get("/api/v1/account/subscriptions").json()
    row = data["subscriptions"][0]
    seat = data["provider_subscriptions"][0]["seats"][0]
    assert seat["login_ids"] == [row["id"]]
    assert row["seat_id"] == seat["id"]
    assert datetime.fromisoformat(row["last_reading_at"]) == at
    assert [
        (w["state"], datetime.fromisoformat(w["observed_at"]))
        for w in row["quota"]["windows"]
    ] == [("reset", at), ("stale", at)]
    assert row["quota"]["windows"][1]["label"] == "Weekly (some models)"
    assert row["idle_days"] == 2
    # The reset is visible until the first subsequent reading for this seat.
    _record(db_session, test_user.account_id, secret.id, now, _window("7d", 31))
    assert {w.window_key for w in _windows(db_session, test_user.account_id)} == {
        "7d_oi",
        "7d",
    }


@pytest.mark.parametrize(("hours", "expected_state"), [(2, "recent"), (48, "stale")])
def test_endpoint_returns_scope_and_its_own_clock(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    hours: int,
    expected_state: str,
) -> None:
    """protects=scoped API fields; fails_when=row time reused; no_claim=provider SLA."""
    secret = _secret(db_session, test_user.account_id)
    _model(db_session, test_user.account_id, secret)
    now = datetime.now(timezone.utc)
    at = now - timedelta(hours=hours)
    _record(
        db_session,
        test_user.account_id,
        secret.id,
        at,
        {**_window("7d_oi", 30), "scope_ref": "sample-scope", "at_limit": False},
    )
    _record(db_session, test_user.account_id, secret.id, now, _window("7d", 50))
    row = client.get("/api/v1/account/subscriptions").json()["subscriptions"][0]
    scoped = next(w for w in row["quota"]["windows"] if w["key"] == "7d_oi")
    assert (scoped["scope_ref"], scoped["at_limit"], scoped["state"]) == (
        "sample-scope",
        False,
        expected_state,
    )
    assert datetime.fromisoformat(scoped["observed_at"]) == at
    assert row["idle_days"] is None


def test_endpoint_idle_sort_and_creation_fallback(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=active rows first; fails_when=either clock ignored; no_claim=refresh."""
    now = datetime.now(timezone.utc)
    ids = []
    for created_days, read_days in [(40, 20), (14, None), (30, 0), (13, None)]:
        secret = _secret(
            db_session,
            test_user.account_id,
            created_at=(now - timedelta(days=created_days)).replace(tzinfo=None),
        )
        _model(db_session, test_user.account_id, secret, name=f"Model {created_days}")
        if read_days is not None:
            _record(
                db_session,
                test_user.account_id,
                secret.id,
                now - timedelta(days=read_days),
                _window("7d", 20),
            )
        ids.append(str(secret.id))
    data = client.get("/api/v1/account/subscriptions").json()
    rows = data["subscriptions"]
    assert [r["id"] for r in rows] == [ids[2], ids[3], ids[0], ids[1]]
    assert [r["idle_days"] for r in rows] == [None, 13, 20, 14]
    assert [r["is_idle"] for r in rows] == [False, False, True, True]
    assert rows[-1]["last_reading_at"] is None
    assert {
        login_id
        for group in data["provider_subscriptions"]
        for seat in group["seats"]
        for login_id in seat["login_ids"]
    } == set(ids)
