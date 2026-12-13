"""Claude Team logins resolve to one organization subscription per Team.

The fixture mirrors the shape of a real Team profile response with invented
identifiers: a Team organization reports ``organization_type`` and
``seat_tier`` but no ``plan_display_name``.
"""

import json
from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import provider_subscription as subscriptions
from preloop.services import claude_profile, provider_identity
from preloop.services.claude_profile import parse_profile
from preloop.services.secret_service import get_secret_service

FIXTURES = Path(__file__).parents[1] / "fixtures/provider_identity"
TEAM_ORG = "00000000-0000-4000-8000-0000000000b1"


def team_profile(
    account: str = "00000000-0000-4000-8000-0000000000a1",
    email: str = "jane.doe@example.com",
    organization: str = TEAM_ORG,
    organization_type: str = "claude_team",
) -> dict[str, Any]:
    """Return the sanitized Team profile with the given identifiers."""
    body = json.loads((FIXTURES / "claude_team_profile.json").read_text())
    body["account"].update(uuid=account, email=email)
    body["organization"].update(uuid=organization, organization_type=organization_type)
    return body


def store_login(
    db: Session, account_id: UUID, token: str, expires: datetime | None = None
) -> UUID:
    """Store a copied Claude Code login the way onboarding uploads it."""
    payload: dict[str, Any] = {"type": "oauth_anthropic_claude_code", "access": token}
    if expires is not None:
        payload["expires"] = int(expires.timestamp() * 1000)
    return (
        get_secret_service()
        .create_local_secret_reference(
            db,
            account_id=account_id,
            name="Claude login",
            secret_kind="ai_model_credentials",
            secret_value=json.dumps(payload),
            meta_data={"credential_type": "oauth_anthropic_claude_code"},
        )
        .id
    )


def serve_profiles(
    monkeypatch: pytest.MonkeyPatch, profiles: dict[str, httpx.Response]
) -> list[str]:
    """Answer the profile endpoint per bearer token and record each call."""
    calls: list[str] = []

    def get(url: str, **kwargs: Any) -> httpx.Response:
        assert url == claude_profile.PROFILE_URL
        token = kwargs["headers"]["authorization"].removeprefix("Bearer ")
        calls.append(token)
        return profiles[token]

    monkeypatch.setattr(claude_profile.httpx, "get", get)
    return calls


def rows_by_login(db: Session, account_id: UUID) -> dict[UUID, dict[str, Any]]:
    """Index the listed seats by their login id."""
    return {
        r["secret"].id: r
        for r in subscriptions.list_for_account(db, account_id)
        if r["secret"] is not None
    }


@pytest.mark.parametrize(
    ("organization_type", "label"),
    [
        ("claude_team", "Team"),
        ("claude_enterprise", "Enterprise"),
        ("claude_max", "Max"),
        ("claude_pro", "Pro"),
    ],
)
def test_profile_plan_from_organization_type(
    organization_type: str, label: str
) -> None:
    """protects: plan labels for every organization type / fails_when: only an
    Ultra display name is recognized / no_claim: plans Anthropic has not shown.
    """
    profile = parse_profile(team_profile(organization_type=organization_type))
    assert profile.plan_label == label
    assert profile.organization_uuid == TEAM_ORG


def test_personal_account_flags_name_the_plan() -> None:
    """protects: personal plans without an organization type / fails_when: the
    account flags are ignored / no_claim: unobserved organization types.
    """
    body = team_profile(organization_type="unobserved")
    assert parse_profile(body).plan_label is None
    body["account"]["has_claude_max"] = True
    assert parse_profile(body).plan_label == "Max"


def test_team_login_resolves_to_team_subscription(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects: Team detection / fails_when: a Team login stays unlabeled, or is
    owned by one member / no_claim: live Anthropic responses.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    token = "synthetic-private-team"
    serve_profiles(monkeypatch, {token: httpx.Response(200, json=team_profile())})
    key = store_login(db, account, token, now + timedelta(hours=2))
    assert provider_identity.resolve_login(db, account, key, now)
    row = rows_by_login(db, account)[key]
    sub, seat, login = row["subscription"], row["seat"], row["login"]
    assert (sub.external_ref, sub.plan_label, sub.plan_key, sub.plan_source) == (
        TEAM_ORG,
        "Team",
        "claude_team",
        "provider",
    )
    assert sub.owner_user_id is None
    assert seat.external_account_ref == "00000000-0000-4000-8000-0000000000a1"
    assert seat.identity_source == "provider_profile"
    assert login.identity_status == "resolved"
    assert login.identity_failure_reason is None
    assert token not in caplog.text


def test_team_members_share_subscription_and_other_logins_do_not(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects: one seat per person in one Team, separate accounts apart
    / fails_when: different Claude logins share a seat or subscription
    / no_claim: how agents choose their login.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    personal = "00000000-0000-4000-8000-0000000000c1"
    profiles = {
        "tok-jane": team_profile(),
        "tok-jane-second-machine": team_profile(),
        "tok-john": team_profile(
            account="00000000-0000-4000-8000-0000000000a2",
            email="john.doe@example.com",
        ),
        "tok-personal": team_profile(
            account="00000000-0000-4000-8000-0000000000a3",
            email="alex@example.com",
            organization=personal,
            organization_type="claude_max",
        ),
    }
    serve_profiles(
        monkeypatch, {t: httpx.Response(200, json=b) for t, b in profiles.items()}
    )
    keys = {t: store_login(db, account, t, now + timedelta(hours=2)) for t in profiles}
    for key in keys.values():
        assert provider_identity.resolve_login(db, account, key, now)
    rows = rows_by_login(db, account)
    jane, jane2, john, other = (rows[keys[t]] for t in profiles)
    team = jane["subscription"].id
    assert jane2["subscription"].id == team and john["subscription"].id == team
    assert jane2["seat"].id == jane["seat"].id
    assert john["seat"].id != jane["seat"].id
    assert other["subscription"].id != team
    assert other["subscription"].plan_label == "Max"
    assert other["subscription"].external_ref == personal


def test_unresolved_logins_never_share_a_seat(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects: placeholders stay apart / fails_when: two unidentified logins
    collapse into one subscription / no_claim: provider availability.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    serve_profiles(
        monkeypatch,
        {t: httpx.Response(401) for t in ("tok-a", "tok-b")},
    )
    keys = [
        store_login(db, account, t, now + timedelta(hours=1))
        for t in ("tok-a", "tok-b")
    ]
    for key in keys:
        assert provider_identity.resolve_login(db, account, key, now)
    rows = rows_by_login(db, account)
    assert rows[keys[0]]["seat"].id != rows[keys[1]]["seat"].id
    assert rows[keys[0]]["subscription"].id != rows[keys[1]]["subscription"].id


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(401), "token_rejected"),
        (httpx.Response(503), "provider_unavailable"),
        (httpx.Response(200, json={"account": {"uuid": "a"}}), "no_organization"),
    ],
)
def test_failed_lookup_records_reason(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    response: httpx.Response,
    reason: str,
) -> None:
    """protects: failure visibility / fails_when: a failed lookup records nothing
    / no_claim: Anthropic's error bodies.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    serve_profiles(monkeypatch, {"tok": response})
    key = store_login(db, account, "tok", now + timedelta(hours=1))
    assert provider_identity.resolve_login(db, account, key, now)
    login = rows_by_login(db, account)[key]["login"]
    assert (login.identity_status, login.identity_failures) == ("failed", 1)
    assert login.identity_failure_reason == reason


def test_expired_copy_waits_for_renewal_without_spending_attempts(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects: copied logins renewed on their machine / fails_when: an expired
    copy is sent upstream and burns the retry budget / no_claim: client sync timing.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    calls = serve_profiles(
        monkeypatch, {"tok-renewed": httpx.Response(200, json=team_profile())}
    )
    key = store_login(db, account, "tok-stale", now - timedelta(hours=15))
    for day in range(10):
        provider_identity.resolve_login(db, account, key, now + timedelta(days=day))
    login = rows_by_login(db, account)[key]["login"]
    assert calls == []
    assert login.identity_failures == 0
    assert login.identity_failure_reason == "token_expired"
    assert login.identity_status == "unresolved"
    # The machine renews the login and syncs it; the new version is checked at once.
    get_secret_service().create_local_secret_reference(
        db,
        account_id=account,
        name="Claude login",
        secret_kind="ai_model_credentials",
        secret_value=json.dumps(
            {
                "type": "oauth_anthropic_claude_code",
                "access": "tok-renewed",
                "expires": int((now + timedelta(days=10, hours=8)).timestamp() * 1000),
            }
        ),
        existing_secret_id=key,
        meta_data={"credential_type": "oauth_anthropic_claude_code"},
    )
    later = now + timedelta(days=10)
    assert (account, key) in subscriptions.due_logins(db, later)
    assert provider_identity.resolve_login(db, account, key, later)
    row = rows_by_login(db, account)[key]
    assert row["subscription"].plan_label == "Team"
    assert row["login"].identity_failure_reason is None


def test_shared_plan_owner_is_cleared_for_detected_subscription(
    db_session: Session, test_user: models.User
) -> None:
    """protects: Team subscriptions are not one member's / fails_when: the first
    member to onboard becomes the Team's owner / no_claim: manual subscriptions.
    """
    db, account = db_session, test_user.account_id
    key = store_login(db, account, "unused")
    seat = subscriptions.attach_login(
        db,
        account,
        key,
        subscriptions.ProviderIdentity(
            "anthropic", TEAM_ORG, "member", test_user.email, "provider_profile", "Team"
        ),
    )
    sub = db.get(models.ProviderSubscription, seat.subscription_id)
    assert sub is not None and sub.owner_user_id is None
    assert seat.assigned_user_id == test_user.id


def test_upgrade_requeues_unresolved_logins_at_the_limit(
    db_session: Session, test_user: models.User
) -> None:
    """protects: healing after deploy / fails_when: logins at or near the attempt
    limit stay paused / no_claim: production row counts.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    keys = [store_login(db, account, f"tok-{n}") for n in range(3)]
    for key in keys:
        subscriptions.attach_unresolved(db, account, key, "anthropic")
    logins = {r["secret"].id: r["login"] for r in rows_by_login(db, account).values()}
    for key, failures in zip(keys, (4, 6, 7), strict=False):
        logins[key].identity_failures = failures
        logins[key].identity_checked_at = now
        logins[key].identity_status = "failed" if failures < 7 else "unresolved"
    db.flush()
    assert not [k for a, k in subscriptions.due_logins(db, now) if k in keys]
    migration = import_module(
        "preloop.models.alembic.versions.20270217_login_identity_reason"
    )
    # The test transaction is rolled back, so the unscoped update stays local.
    db.execute(text(migration.REQUEUE_UNRESOLVED))
    db.expire_all()
    due = [k for a, k in subscriptions.due_logins(db, now) if a == account]
    assert set(keys) <= set(due)


@pytest.mark.parametrize(
    ("provider", "kind", "label"),
    [
        ("openai", "oauth_openai_codex", "business"),
        ("anthropic", "oauth_anthropic_claude_code", "team"),
    ],
)
def test_device_hinted_shared_plan_has_no_owner(
    db_session: Session,
    test_user: models.User,
    provider: str,
    kind: str,
    label: str,
) -> None:
    """protects: organization plans learned from a device hint / fails_when: the
    first member keeps owning a Business or Team subscription / no_claim: the
    provider's own plan check.
    """
    db, account = db_session, test_user.account_id
    secret = models.SecretReference(
        account_id=account,
        name="Stored login",
        backend_type="local_encrypted",
        secret_kind="ai_model_credentials",
        meta_data={"credential_type": kind},
    )
    db.add(secret)
    db.flush()
    subscriptions.attach_unresolved(db, account, secret.id, provider)
    subscriptions.stage_device_hint(
        db, secret, {"source": "fixture", "email": test_user.email, "plan_label": label}
    )
    seat = subscriptions.attach_login(
        db,
        account,
        secret.id,
        subscriptions.ProviderIdentity(
            provider, "org-1", "member-1", test_user.email, "token_claims"
        ),
    )
    sub = db.get(models.ProviderSubscription, seat.subscription_id)
    assert sub is not None and sub.plan_source == "device"
    assert sub.plan_key in subscriptions.SHARED_PLAN_KEYS
    assert sub.owner_user_id is None
    assert seat.assigned_user_id == test_user.id


@pytest.mark.parametrize("display", [[], {}, 7])
def test_malformed_display_name_is_ignored(display: Any) -> None:
    """protects: worker progress on odd profiles / fails_when: a non-string display
    name raises / no_claim: display names Anthropic has not shown.
    """
    body = team_profile()
    body["organization"]["plan_display_name"] = display
    assert parse_profile(body).plan_label == "Team"


@pytest.mark.parametrize("answer", ["team", "rejected"])
def test_resolved_unlabelled_team_login_is_relabelled_once(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    """protects: Team logins resolved before the plan fix / fails_when: they keep no
    plan and a member owner, or a failed re-read moves them off their seat
    / no_claim: production row counts.
    """
    db, account = db_session, test_user.account_id
    now = datetime.now(timezone.utc)
    token = "tok-resolved-earlier"
    key = store_login(db, account, token, now + timedelta(hours=2))
    # What the earlier parser stored for a Team login: identifiers, no plan.
    seat = subscriptions.attach_login(
        db,
        account,
        key,
        subscriptions.ProviderIdentity(
            "anthropic",
            TEAM_ORG,
            "00000000-0000-4000-8000-0000000000a1",
            test_user.email,
            "provider_profile",
        ),
    )
    sub = db.get(models.ProviderSubscription, seat.subscription_id)
    assert sub is not None and sub.plan_label is None
    assert sub.owner_user_id == test_user.id
    assert (account, key) not in subscriptions.due_logins(db, now)
    migration = import_module(
        "preloop.models.alembic.versions.20270217_login_identity_reason"
    )
    db.execute(text(migration.RELABEL_RESOLVED))
    db.expire_all()
    assert (account, key) in subscriptions.due_logins(db, now)
    serve_profiles(
        monkeypatch,
        {
            token: httpx.Response(200, json=team_profile())
            if answer == "team"
            else httpx.Response(401)
        },
    )
    assert provider_identity.resolve_login(db, account, key, now)
    row = rows_by_login(db, account)[key]
    assert row["seat"].id == seat.id
    assert row["login"].identity_status == "resolved"
    if answer == "team":
        assert row["subscription"].plan_label == "Team"
        assert row["subscription"].owner_user_id is None
        assert row["login"].identity_failure_reason is None
    else:
        assert row["login"].identity_failure_reason == "token_rejected"
    # The re-read happens once; it does not become a daily retry.
    assert (account, key) not in subscriptions.due_logins(db, now + timedelta(days=2))


def test_upgrade_clears_owner_of_labelled_shared_plans(
    db_session: Session, test_user: models.User
) -> None:
    """protects: rows labelled before the owner rule / fails_when: an existing
    Team subscription stays one member's / no_claim: manual subscriptions.
    """
    db, account = db_session, test_user.account_id
    subs = {
        source: models.ProviderSubscription(
            account_id=account,
            provider="anthropic",
            origin=origin,
            owner_user_id=test_user.id,
            plan_label="Team",
            plan_key="claude_team",
            plan_source=source,
        )
        for source, origin in (("provider", "detected"), ("manual", "manual"))
    }
    db.add_all(subs.values())
    db.flush()
    migration = import_module(
        "preloop.models.alembic.versions.20270217_login_identity_reason"
    )
    db.execute(text(migration.CLEAR_SHARED_OWNERS))
    db.expire_all()
    assert subs["provider"].owner_user_id is None
    assert subs["manual"].owner_user_id == test_user.id
