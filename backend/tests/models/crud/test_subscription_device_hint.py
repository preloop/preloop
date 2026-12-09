"""Device hints for stored subscription logins."""

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_ai_model, provider_subscription
from preloop.schemas.ai_model import AIModelCreate, CredentialIdentityHint
from preloop.services.provider_plans import match_label
from preloop.services.secret_service import get_secret_service


@pytest.mark.parametrize(
    "invalid",
    [
        {"plan_label": "ë" * 65},
        {"email": "a\nb@example.com"},
        {"refresh_token": "fixture"},
        {"source": "other"},
    ],
)
def test_hint_schema(invalid: dict[str, str]) -> None:
    """protects: byte cap and allowlist / fails_when: unsafe labels pass / no_claim: auth."""
    with pytest.raises(ValidationError):
        CredentialIdentityHint.model_validate(
            {"source": "claude_local_config", **invalid}
        )


@pytest.mark.parametrize(
    ("provider", "label", "key"),
    [
        ("anthropic", "max", "claude_max"),
        ("anthropic", "claude_max", "claude_max"),
        ("openai", "pro", "chatgpt_pro"),
        ("openai", "max", None),
    ],
)
def test_device_catalog(provider: str, label: str, key: str | None) -> None:
    """protects: provider-scoped aliases / fails_when: a guess maps / no_claim: price."""
    assert match_label(provider, label) == key


@pytest.mark.parametrize("mismatch", [True, False])
def test_uploaded_hint_follows_login(
    db_session: Session, test_user: models.User, mismatch: bool
) -> None:
    """protects: upload through lookup / fails_when: mismatched hints apply or provider
    and manual plans lose precedence / no_claim: provider network availability.
    """
    db = db_session
    account = test_user.account_id
    request = AIModelCreate(
        name="Fixture model",
        provider_name="anthropic",
        model_identifier="sample",
        credential_type="oauth_anthropic_claude_code",
        credential_payload={"access": "fixture-access", "expires": 4102444800000},
        credential_identity_hint={
            "source": "claude_local_config",
            "email": "jane.doe@example.com",
            "plan_label": "team",
            "organization_name": "Example Team",
        },
    )
    model = crud_ai_model.create_with_account(
        db, obj_in=request.model_dump(), account_id=account
    )
    key = model.credentials_secret_id
    (pending,) = provider_subscription.list_for_account(db, account)
    assert "organization_name" not in pending["login"].pending_hint
    now = datetime.now(timezone.utc)
    assert provider_subscription.claim_identity(db, account, key, now)
    identity = provider_subscription.ProviderIdentity(
        "anthropic",
        "org-1",
        "member-2",
        "other@example.com" if mismatch else None,
        "provider_profile",
    )
    provider_subscription.finish_identity(db, account, key, now, identity)
    (entry,) = provider_subscription.list_for_account(db, account)
    sub, seat = entry["subscription"], entry["seat"]
    if mismatch:
        assert seat.email == identity.email
        assert sub.plan_label is None
        audit = db.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "subscription.identity_mismatch"
            )
        ).one()
        assert audit.resource_id == str(key)
        assert "example.com" not in repr(audit.details)
    else:
        assert (sub.plan_label, sub.plan_key, sub.plan_source) == (
            "team",
            "claude_team",
            "device",
        )
        assert seat.email == "jane.doe@example.com"
        provider_subscription.attach_login(
            db, account, key, replace(identity, plan_label="Claude Pro")
        )
        assert (sub.plan_label, sub.plan_key, sub.plan_source) == (
            "Claude Pro",
            "claude_pro",
            "provider",
        )
        sub.plan_label, sub.plan_source = "Custom", "manual"
        provider_subscription.attach_login(
            db, account, key, replace(identity, plan_label="Claude Pro")
        )
        assert (sub.plan_label, sub.plan_source) == ("Custom", "manual")


def test_rotated_login_discards_pending_hint(
    db_session: Session, test_user: models.User
) -> None:
    """protects: version-scoped hints / fails_when: a rotated login inherits stale
    labels / no_claim: live provider identity resolution.
    """
    db, account = db_session, test_user.account_id
    credential_type = "oauth_anthropic_claude_code"
    model = crud_ai_model.create_with_account(
        db,
        account_id=account,
        obj_in={
            "name": "Rotated model",
            "provider_name": "anthropic",
            "model_identifier": "sample",
            "credential_type": credential_type,
            "credential_payload": {
                "access": "fixture-before",
                "expires": 4102444800000,
            },
            "credential_identity_hint": {
                "email": "old@example.com",
                "plan_label": "team",
                "source": "claude_local_config",
            },
        },
    )
    key = model.credentials_secret_id
    (entry,) = provider_subscription.list_for_account(db, account)
    version = entry["login"].pending_hint["version"]
    secret = get_secret_service().create_local_secret_reference(
        db,
        account_id=account,
        name="Rotated fixture",
        secret_kind="ai_model_credentials",
        existing_secret_id=key,
        meta_data={"credential_type": credential_type},
        secret_value=json.dumps({"access": "fixture-after", "expires": 4102448400000}),
    )
    assert secret.version > version
    now = datetime.now(timezone.utc)
    assert provider_subscription.claim_identity(db, account, key, now)
    provider_subscription.finish_identity(
        db,
        account,
        key,
        now,
        provider_subscription.ProviderIdentity(
            "anthropic", "org-new", "member-new", None, "provider_profile"
        ),
    )
    (entry,) = provider_subscription.list_for_account(db, account)
    assert entry["seat"].email is None
    assert entry["subscription"].plan_label is None
    assert entry["login"].pending_hint is None


def test_wrong_provider_hint_is_rejected() -> None:
    """protects: upload provider pairing / fails_when: a Codex hint accompanies
    a Claude login / no_claim: label accuracy.
    """
    with pytest.raises(ValidationError, match="corresponding subscription login"):
        AIModelCreate(
            name="Fixture",
            provider_name="anthropic",
            model_identifier="sample",
            credential_type="oauth_anthropic_claude_code",
            credential_payload={"access": "fixture"},
            credential_identity_hint={
                "source": "codex_token_claims",
                "plan_label": "pro",
            },
        )
