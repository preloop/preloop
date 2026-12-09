"""Device hints for stored subscription logins."""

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
        },
    )
    model = crud_ai_model.create_with_account(
        db, obj_in=request.model_dump(), account_id=account
    )
    key = model.credentials_secret_id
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
        assert (sub.plan_label, sub.plan_source) == ("Claude Pro", "provider")
        sub.plan_label, sub.plan_source = "Custom", "manual"
        provider_subscription.attach_login(
            db, account, key, replace(identity, plan_label="Claude Pro")
        )
        assert (sub.plan_label, sub.plan_source) == ("Custom", "manual")
