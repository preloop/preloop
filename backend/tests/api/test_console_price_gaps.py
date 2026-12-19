"""Unpriced-model gaps: diagnosis and per-person dismissal (issue #3273)."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_price_gaps
from preloop.models import models
from preloop.models.crud import console_inbox, crud_api_usage, crud_user, price_gap
from preloop.plugins import base
from preloop.services import configuration_gating, price_gap_access
from preloop.services.price_gap_access import ModelAccess, model_access

EVERYTHING = console_inbox.InboxAccess(view_cost=True, manage_budgets=True)
DAY = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
URL = "/api/v1/console/price-gaps"


def unpriced(
    db: Session,
    user: models.User,
    alias: str = "example/legacy-model",
    *,
    at: datetime = DAY,
    provider: str | None = "example-provider",
    ai_model_id: UUID | None = None,
    cost: float | None = None,
    cost_source: str | None = None,
) -> models.ApiUsage:
    """Record one metered gateway request, unpriced unless ``cost`` is set."""
    values = dict(
        account_id=user.account_id,
        user_id=user.id,
        endpoint="/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.2,
        action_type="model_gateway",
        model_alias=alias,
        provider_name=provider,
        ai_model_id=ai_model_id,
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        estimated_cost=cost,
        cost_source=cost_source,
        timestamp=at.replace(tzinfo=None),
    )
    return crud_api_usage.create(db, obj_in=values, commit=False)


def model(
    db: Session,
    account_id: UUID | None,
    *,
    alias: str = "example/legacy-model",
    meta: dict[str, Any] | None = None,
) -> models.AIModel:
    """Create one synthetic model record answering to ``alias``."""
    gateway = {"enabled": True, "model_alias": alias}
    row = models.AIModel(
        name="Synthetic model " + uuid4().hex[:6],
        provider_name="example-provider",
        model_identifier="synthetic-" + uuid4().hex[:6],
        account_id=account_id,
        meta_data={"gateway": gateway, **(meta or {})},
    )
    db.add(row)
    db.flush()
    return row


def colleague(db: Session, user: models.User) -> models.User:
    """A second person in the same account."""
    other = crud_user.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "email": "jane.doe@example.com",
            "username": "janedoe",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "unused",
            "user_source": "local",
        },
    )
    db.flush()
    return other


def gaps(
    db: Session, user: models.User, seen: ModelAccess | None = None
) -> list[price_gap.PriceGap]:
    """Diagnose for ``user``, with their real model access unless given."""
    seen = seen or model_access(db, user)
    return price_gap.diagnosed_gaps(
        db,
        account_id=user.account_id,
        readable=seen.readable,
        editable=seen.editable,
    )


def deployment_readable(user: models.User) -> ModelAccess:
    """A viewer who may open own rows and every deployment row."""
    return ModelAccess(
        readable=lambda m: m.account_id in (None, user.account_id),
        editable=lambda m: m.account_id == user.account_id,
    )


def foreign_model(db: Session) -> models.AIModel:
    """A model record of another account."""
    other_account = models.Account(organization_name="Other example")
    db.add(other_account)
    db.flush()
    return model(db, other_account.id, alias="example/foreign")


def inbox_ids(db: Session, user: models.User) -> list[str]:
    page, _ = console_inbox.read_page(db, user, EVERYTHING, kind="limits", limit=50)
    return [row["id"] for row in page if row["id"].startswith("price:")]


# --- Diagnosis: trace the cause, never guess ------------------------------


def test_cause_when_no_model_record_matches(db_session, test_user) -> None:
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "id_absent"
    assert gap.ai_model_id is None
    assert price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )["reason"] == ("no_model_record")


def test_missing_id_resolves_to_the_one_exact_alias(db_session, test_user) -> None:
    owned = model(db_session, test_user.account_id)
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    assert (gap.cause, gap.ai_model_id) == ("unknown_price", str(owned.id))


def test_similar_alias_is_not_matched(db_session, test_user) -> None:
    model(db_session, test_user.account_id, alias="example/legacy-model-v2")
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "id_absent"


def test_duplicate_aliases_are_ambiguous(db_session, test_user) -> None:
    model(db_session, test_user.account_id)
    model(db_session, test_user.account_id)
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    assert (gap.cause, gap.ai_model_id) == ("ambiguous", None)


def test_two_model_ids_under_one_alias_are_ambiguous(db_session, test_user) -> None:
    first = model(db_session, test_user.account_id)
    second = model(db_session, test_user.account_id, alias="example/other")
    unpriced(db_session, test_user, ai_model_id=first.id)
    unpriced(db_session, test_user, ai_model_id=second.id)
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "ambiguous"


def test_two_providers_under_one_alias_are_ambiguous(db_session, test_user) -> None:
    unpriced(db_session, test_user, provider="example-provider")
    unpriced(db_session, test_user, provider="example-other")
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "ambiguous"


def test_missing_reference_is_unavailable_not_deleted(db_session, test_user) -> None:
    gap = price_gap.PriceGap(
        alias="example/legacy-model",
        requests=1,
        first_at=DAY,
        last_at=DAY,
        providers=["example-provider"],
        model_ids=[str(uuid4())],
    )
    [diagnosed] = price_gap.diagnose(
        db_session,
        account_id=test_user.account_id,
        gaps=[gap],
        readable=lambda _: True,
    )
    assert diagnosed.cause == "unavailable"
    assert diagnosed.ai_model_id is None


@pytest.mark.parametrize(
    ("meta", "cause"),
    [
        ({"retired": True}, "retired"),
        (
            {"gateway": {"enabled": False, "model_alias": "example/legacy-model"}},
            "disabled",
        ),
        ({"pricing": {"input_price_per_1k": 0.001}}, "priced_since"),
    ],
)
def test_model_state_causes(db_session, test_user, meta, cause) -> None:
    owned = model(db_session, test_user.account_id, meta=meta)
    unpriced(db_session, test_user, ai_model_id=owned.id)
    [gap] = gaps(db_session, test_user)
    assert gap.cause == cause


def test_renamed_model(db_session, test_user) -> None:
    owned = model(db_session, test_user.account_id, alias="example/new-name")
    unpriced(db_session, test_user, ai_model_id=owned.id)
    [gap] = gaps(db_session, test_user)
    assert (gap.cause, gap.current_alias) == ("renamed", "example/new-name")


def test_built_in_is_named_without_an_editor(db_session, test_user) -> None:
    built_in = model(db_session, None, alias="example/built-in")
    unpriced(db_session, test_user, "example/built-in", ai_model_id=built_in.id)
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    assert (gap.cause, gap.ai_model_id, gap.editable) == (
        "built_in",
        str(built_in.id),
        False,
    )


# --- Boundaries: never name a model the viewer could not open -------------


def assert_anonymous(gap: price_gap.PriceGap) -> None:
    assert gap.ai_model_id is None
    assert gap.model_name is None
    assert gap.current_alias is None
    assert gap.editable is False


def test_foreign_model_is_never_read_or_named(db_session, test_user) -> None:
    foreign = foreign_model(db_session)
    unpriced(db_session, test_user, "example/foreign", ai_model_id=foreign.id)
    asked: list[str] = []

    def everything(row: models.AIModel) -> bool:
        asked.append(str(row.id))
        return True

    [gap] = gaps(
        db_session, test_user, ModelAccess(readable=everything, editable=everything)
    )
    # The query is bounded to this account and the deployment, so a foreign
    # row never reaches the viewer check, however permissive it is.
    assert str(foreign.id) not in asked
    assert gap.cause == "unavailable"
    assert_anonymous(gap)
    # Its alias in another account does not resolve requests without an id.
    unpriced(db_session, test_user, "example/foreign", provider="example-provider")
    db_session.execute(
        models.ApiUsage.__table__.update()
        .where(models.ApiUsage.account_id == test_user.account_id)
        .values(ai_model_id=None)
    )
    [gap] = gaps(
        db_session, test_user, ModelAccess(readable=everything, editable=everything)
    )
    assert gap.cause == "id_absent"
    assert_anonymous(gap)


def test_fingerprint_does_not_depend_on_a_foreign_row(db_session, test_user) -> None:
    foreign = foreign_model(db_session)
    unpriced(db_session, test_user, "example/foreign", ai_model_id=foreign.id)
    [before] = gaps(db_session, test_user)
    foreign.name = "Renamed elsewhere"
    foreign.meta_data = {"retired": True}
    db_session.flush()
    [after] = gaps(db_session, test_user)
    assert before.fingerprint == after.fingerprint


def test_hidden_own_model_is_unavailable(db_session, test_user, monkeypatch) -> None:
    from preloop.plugins import account_hooks

    owned = model(db_session, test_user.account_id)
    unpriced(db_session, test_user, ai_model_id=owned.id)
    monkeypatch.setattr(account_hooks, "filter_viewable", lambda *a, **k: [])
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "unavailable"
    assert_anonymous(gap)


def test_without_model_access_no_model_is_named(
    db_session, test_user, monkeypatch
) -> None:
    owned = model(db_session, test_user.account_id)
    unpriced(db_session, test_user, ai_model_id=owned.id)
    monkeypatch.setattr(
        price_gap_access, "_can", lambda db, user, action: action != "view_ai_models"
    )
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "unavailable"
    assert_anonymous(gap)


@pytest.mark.parametrize(
    "meta",
    [
        {"retired": True},
        {"gateway": {"enabled": False, "model_alias": "example/legacy-model"}},
    ],
)
def test_retired_or_disabled_deployment_rows_stay_unnamed(
    db_session, test_user, monkeypatch, meta
) -> None:
    from preloop.services import built_in_models, hosted_spend_guard

    monkeypatch.setattr(built_in_models, "built_in_models_enabled", lambda: True)
    monkeypatch.setattr(
        hosted_spend_guard, "hosted_model_selectable", lambda model: True
    )
    shared = model(db_session, None, meta=meta)
    unpriced(db_session, test_user, ai_model_id=shared.id)
    [gap] = gaps(db_session, test_user)
    assert gap.cause == "unavailable"
    assert_anonymous(gap)
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert offer["available"] is False
    assert offer["ai_model_id"] is None


def test_available_deployment_row_is_named_never_editable(
    db_session, test_user, monkeypatch
) -> None:
    from preloop.services import built_in_models, hosted_spend_guard

    monkeypatch.setattr(built_in_models, "built_in_models_enabled", lambda: True)
    monkeypatch.setattr(
        hosted_spend_guard, "hosted_model_selectable", lambda model: True
    )
    shared = model(db_session, None)
    unpriced(db_session, test_user, ai_model_id=shared.id)
    [gap] = gaps(db_session, test_user)
    assert (gap.cause, gap.ai_model_id, gap.editable) == (
        "built_in",
        str(shared.id),
        False,
    )


def test_inbox_and_api_never_carry_a_foreign_identity(
    client: TestClient, db_session, test_user
) -> None:
    foreign = foreign_model(db_session)
    unpriced(db_session, test_user, "example/foreign", ai_model_id=foreign.id)
    page, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="limits", limit=50
    )
    [row] = [r for r in page if r["id"].startswith("price:")]
    [item] = client.get(URL).json()["items"]
    for payload in (row, item):
        text = str(payload)
        assert str(foreign.id) not in text
        assert foreign.name not in text
    assert row["evidence"]["cause"] == "unavailable"
    assert row["evidence"]["can_edit_model"] is False
    assert item["editor"] == {"available": False, "ai_model_id": None}
    assert item["historical"]["available"] is False


def test_priced_and_zero_rows_are_not_gaps(db_session, test_user) -> None:
    unpriced(db_session, test_user, cost=0.0)
    unpriced(db_session, test_user, "example/priced", cost=0.02)
    assert gaps(db_session, test_user) == []


def test_historical_pricing_is_exact_and_bounded(db_session, test_user) -> None:
    own = model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user, ai_model_id=own.id)
    unpriced(
        db_session,
        test_user,
        ai_model_id=own.id,
        at=DAY + timedelta(days=3, microseconds=500),
    )
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    assert gap.cause == "retired"
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert offer["available"] is True
    assert offer["provider"] == "example-provider"
    assert offer["model_alias"] == "example/legacy-model"
    assert offer["ai_model_id"] == str(own.id)
    assert offer["start"] == "2026-11-02T09:30:00+00:00"
    assert offer["end"] == "2026-11-05T09:30:01+00:00"
    for kwargs, reason in (
        (
            {"can_edit_prices": False, "can_reprice": True, "overrides": True},
            "no_access",
        ),
        (
            {"can_edit_prices": True, "can_reprice": False, "overrides": True},
            "no_access",
        ),
        (
            {"can_edit_prices": True, "can_reprice": True, "overrides": False},
            "overrides_unavailable",
        ),
    ):
        assert price_gap.historical_pricing(gap, **kwargs)["reason"] == reason
    gap.last_at = gap.first_at + timedelta(days=93)
    assert (
        price_gap.historical_pricing(
            gap, can_edit_prices=True, can_reprice=True, overrides=True
        )["reason"]
        == "window_too_long"
    )


def test_shared_model_never_gets_a_historical_price(db_session, test_user) -> None:
    """Account price overrides accept the account's own model ids only."""
    shared = model(db_session, None)
    unpriced(db_session, test_user, ai_model_id=shared.id)
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    assert gap.cause == "built_in"
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert (offer["available"], offer["reason"]) == (False, "shared_model")
    page, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="limits", limit=50
    )
    [row] = [r for r in page if r["id"].startswith("price:")]
    assert row["evidence"]["past_price_target"] is False


def test_alias_only_match_never_gets_a_historical_price(db_session, test_user) -> None:
    """Requests that carry no model id are not priced by an alias match."""
    model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    assert gap.cause == "retired"
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert (offer["available"], offer["reason"]) == (False, "attribution_uncertain")


def test_historical_price_needs_edit_authority_on_the_model(
    db_session, test_user
) -> None:
    own = model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user, ai_model_id=own.id)
    read_only = ModelAccess(
        readable=lambda m: m.account_id == test_user.account_id,
        editable=lambda m: False,
    )
    [gap] = gaps(db_session, test_user, read_only)
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert (offer["available"], offer["reason"]) == (False, "no_access")


def _past_target(db: Session, user: models.User) -> bool:
    page, _ = console_inbox.read_page(db, user, EVERYTHING, kind="limits", limit=50)
    [row] = [r for r in page if r["id"].startswith("price:")]
    return bool(row["evidence"]["past_price_target"])


def test_one_model_id_beside_missing_ids_is_not_attributed(
    db_session, test_user
) -> None:
    """A mixed group must not look fully attributed to the one model id."""
    own = model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user, ai_model_id=own.id)
    unpriced(db_session, test_user, ai_model_id=own.id, at=DAY + timedelta(hours=1))
    unpriced(db_session, test_user, at=DAY + timedelta(hours=2))
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    assert gap.model_ids == [str(own.id)]
    assert gap.unattributed_requests == 1
    assert gap.attributed is False
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert (offer["available"], offer["reason"]) == (False, "attribution_uncertain")
    assert _past_target(db_session, test_user) is False


def test_one_provider_beside_missing_providers_is_not_a_single_provider(
    db_session, test_user
) -> None:
    own = model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user, ai_model_id=own.id)
    unpriced(
        db_session,
        test_user,
        ai_model_id=own.id,
        provider=None,
        at=DAY + timedelta(hours=1),
    )
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    assert gap.providers == ["example-provider"]
    assert gap.unknown_provider_requests == 1
    assert gap.attributed is True
    assert gap.provider is None
    offer = price_gap.historical_pricing(
        gap, can_edit_prices=True, can_reprice=True, overrides=True
    )
    assert (offer["available"], offer["reason"]) == (False, "provider_unknown")
    assert offer["provider"] is None
    assert _past_target(db_session, test_user) is False


@pytest.mark.parametrize("shape", ["alias_only", "mixed_ids", "no_provider"])
def test_no_editor_is_guessed_when_attribution_is_uncertain(
    client: TestClient, db_session, test_user, shape
) -> None:
    """The editor opens only a record every request names, via a provider."""
    owned = model(db_session, test_user.account_id)
    if shape == "alias_only":
        unpriced(db_session, test_user)
    elif shape == "mixed_ids":
        unpriced(db_session, test_user, ai_model_id=owned.id)
        unpriced(db_session, test_user, at=DAY + timedelta(hours=1))
    else:
        unpriced(db_session, test_user, ai_model_id=owned.id)
        unpriced(
            db_session,
            test_user,
            ai_model_id=owned.id,
            provider=None,
            at=DAY + timedelta(hours=1),
        )
    [gap] = gaps(db_session, test_user)
    assert gap.editable is False
    [item] = client.get(URL).json()["items"]
    assert item["editor"] == {"available": False, "ai_model_id": None}
    assert item["historical"]["available"] is False
    page, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="limits", limit=50
    )
    [row] = [r for r in page if r["id"].startswith("price:")]
    assert row["evidence"]["can_edit_model"] is False
    assert row["evidence"]["past_price_target"] is False


def test_same_alias_in_two_accounts_stays_in_its_own_account(
    db_session, test_user
) -> None:
    """One alias, two accounts: each sees only its own record and requests."""
    owned = model(db_session, test_user.account_id)
    unpriced(db_session, test_user, ai_model_id=owned.id)
    other_account = models.Account(organization_name="Other example")
    db_session.add(other_account)
    db_session.flush()
    theirs = model(db_session, other_account.id)
    other_row = models.ApiUsage(
        account_id=other_account.id,
        endpoint="/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.2,
        action_type="model_gateway",
        model_alias="example/legacy-model",
        provider_name=None,
        ai_model_id=None,
        prompt_tokens=1,
        completion_tokens=1,
        total_tokens=2,
        timestamp=(DAY + timedelta(days=1)).replace(tzinfo=None),
    )
    db_session.add(other_row)
    db_session.flush()
    [gap] = gaps(db_session, test_user)
    # The other account's unattributed request does not make ours mixed.
    assert gap.requests == 1
    assert (gap.unattributed_requests, gap.unknown_provider_requests) == (0, 0)
    assert gap.ai_model_id == str(owned.id) != str(theirs.id)
    assert gap.editable is True
    [their_gap] = price_gap.diagnosed_gaps(
        db_session,
        account_id=other_account.id,
        readable=lambda m: m.account_id == other_account.id,
        editable=lambda m: m.account_id == other_account.id,
    )
    assert their_gap.ai_model_id == str(theirs.id)
    assert their_gap.editable is False
    assert their_gap.fingerprint != gap.fingerprint


def test_fully_attributed_fingerprint_is_unchanged(db_session, test_user) -> None:
    """Only mixed groups get a marker; stored dismissals of others still hold."""
    import hashlib

    own = model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user, ai_model_id=own.id)
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    parts = [
        "price-gap.v1",
        str(test_user.account_id),
        "example/legacy-model",
        "example-provider",
        str(own.id),
        "retired",
        str(own.id),
    ]
    assert gap.fingerprint == hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


@pytest.mark.parametrize("missing", ["ai_model_id", "provider"])
def test_mixed_requests_report_a_dismissed_gap_again(
    db_session, test_user, missing
) -> None:
    """An older request without id or provider changes the gap: shown again."""
    own = model(db_session, test_user.account_id, meta={"retired": True})
    unpriced(db_session, test_user, ai_model_id=own.id, at=DAY + timedelta(hours=3))
    [gap] = gaps(db_session, test_user, deployment_readable(test_user))
    price_gap.dismiss(
        db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
    )
    assert inbox_ids(db_session, test_user) == []
    # Not newer than what the person saw: only the fingerprint tells.
    extra: dict[str, Any] = (
        {"ai_model_id": None}
        if missing == "ai_model_id"
        else {"ai_model_id": own.id, "provider": None}
    )
    unpriced(db_session, test_user, at=DAY, **extra)
    assert inbox_ids(db_session, test_user) == ["price:example/legacy-model"]


def test_api_refuses_a_dismissal_of_a_gap_that_became_mixed(
    client: TestClient, db_session, test_user
) -> None:
    own = model(db_session, test_user.account_id)
    unpriced(db_session, test_user, ai_model_id=own.id, at=DAY + timedelta(hours=3))
    [item] = client.get(URL).json()["items"]
    assert item["unattributed_requests"] == 0
    unpriced(db_session, test_user, at=DAY)
    path = f"{URL}/dismissals/{item['id']}"
    stale = client.put(
        path, json={"fingerprint": item["fingerprint"], "last_at": item["last_at"]}
    )
    assert stale.status_code == 409
    [now] = client.get(URL).json()["items"]
    assert now["unattributed_requests"] == 1
    assert now["historical"]["available"] is False


# --- Subscription-covered requests are not unpriced -----------------------


def test_subscription_covered_requests_are_not_gaps(
    client: TestClient, db_session, test_user
) -> None:
    """No cost but covered by a subscription: the canonical rule says priced."""
    unpriced(db_session, test_user, alias="example/covered", cost_source="subscription")
    assert gaps(db_session, test_user) == []
    assert inbox_ids(db_session, test_user) == []
    reply = client.get(URL, params={"alias": "example/covered"}).json()
    assert reply["items"] == []
    assert reply["complete"] is True


def test_mixed_alias_counts_only_unpriced_requests(
    client: TestClient, db_session, test_user
) -> None:
    """Covered requests on the same alias never add to the gap or its dates."""
    unpriced(db_session, test_user, at=DAY)
    unpriced(
        db_session,
        test_user,
        at=DAY + timedelta(hours=5),
        ai_model_id=None,
        provider=None,
        cost_source="subscription",
    )
    [gap] = gaps(db_session, test_user)
    assert gap.requests == 1
    assert gap.last_at == DAY
    assert gap.unknown_provider_requests == 0
    [item] = client.get(URL).json()["items"]
    assert item["requests"] == 1
    assert item["last_at"].startswith("2026-11-02T09:30")


def test_covered_request_does_not_reopen_a_dismissed_gap(
    client: TestClient, db_session, test_user
) -> None:
    """A later covered request is not a new unpriced request."""
    unpriced(db_session, test_user)
    [item] = client.get(URL).json()["items"]
    path = f"{URL}/dismissals/{item['id']}"
    body = {"fingerprint": item["fingerprint"], "last_at": item["last_at"]}
    assert client.put(path, json=body).status_code in (200, 204)
    unpriced(
        db_session,
        test_user,
        at=DAY + timedelta(hours=2),
        provider=None,
        cost_source="subscription",
    )
    assert inbox_ids(db_session, test_user) == []
    assert client.get(URL).json()["items"] == []


# --- Per-person dismissal --------------------------------------------------


def test_dismissal_is_per_person_and_durable(db_session, test_user) -> None:
    unpriced(db_session, test_user)
    jane = colleague(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    price_gap.dismiss(
        db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
    )
    db_session.expire_all()
    assert inbox_ids(db_session, test_user) == []
    assert inbox_ids(db_session, jane) == ["price:example/legacy-model"]
    counts = console_inbox.read_counts(db_session, test_user, EVERYTHING)
    assert counts["by_kind"].get("limits", 0) == 0


def test_new_unpriced_request_reports_the_gap_again(db_session, test_user) -> None:
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    price_gap.dismiss(
        db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
    )
    assert inbox_ids(db_session, test_user) == []
    unpriced(db_session, test_user, at=DAY + timedelta(hours=1))
    assert inbox_ids(db_session, test_user) == ["price:example/legacy-model"]


def test_changed_cause_reports_the_gap_again(db_session, test_user) -> None:
    unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    price_gap.dismiss(
        db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
    )
    model(db_session, test_user.account_id)
    assert inbox_ids(db_session, test_user) == ["price:example/legacy-model"]


def test_dismissal_leaves_usage_untouched(db_session, test_user) -> None:
    row = unpriced(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    price_gap.dismiss(
        db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
    )
    db_session.refresh(row)
    assert row.estimated_cost is None
    assert row.cost_source is None or row.cost_source == "unpriced"


def test_price_rows_carry_cause_dates_and_digest(db_session, test_user) -> None:
    unpriced(db_session, test_user)
    page, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="limits", limit=50
    )
    [row] = [r for r in page if r["id"].startswith("price:")]
    evidence = row["evidence"]
    assert evidence["cause"] == "id_absent"
    assert evidence["first_at"].startswith("2026-11-02T09:30")
    assert evidence["providers"] == ["example-provider"]
    assert len(evidence["gap_fingerprint"]) == 64
    # The account-wide dismissal stays off these rows.
    assert row["fingerprint"] is None


# --- API -------------------------------------------------------------------


def test_api_lists_dismisses_and_restores(
    client: TestClient, db_session, test_user
) -> None:
    unpriced(db_session, test_user)
    [item] = client.get(URL).json()["items"]
    assert item["cause"] == "id_absent"
    assert item["editor"] == {"available": False, "ai_model_id": None}
    body = {"fingerprint": item["fingerprint"], "last_at": item["last_at"]}
    path = f"{URL}/dismissals/{item['id']}"
    assert client.put(path, json=body).status_code == 200
    # Repeating the same dismissal is idempotent.
    assert client.put(path, json=body).status_code == 200
    assert client.get(URL).json()["items"] == []
    [hidden] = client.get(URL, params={"include_dismissed": "true"}).json()["items"]
    assert hidden["dismissed"] is True
    assert client.delete(path).status_code == 204
    assert client.delete(path).status_code == 404
    assert len(client.get(URL).json()["items"]) == 1


def test_api_refuses_a_stale_dismissal(
    client: TestClient, db_session, test_user
) -> None:
    unpriced(db_session, test_user)
    [item] = client.get(URL).json()["items"]
    unpriced(db_session, test_user, at=DAY + timedelta(hours=2))
    path = f"{URL}/dismissals/{item['id']}"
    stale = client.put(
        path, json={"fingerprint": item["fingerprint"], "last_at": item["last_at"]}
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == "This price gap changed. Review it again."
    wrong = client.put(path, json={"fingerprint": "0" * 64, "last_at": item["last_at"]})
    assert wrong.status_code == 409
    assert len(client.get(URL).json()["items"]) == 1


def test_api_closed_gap_is_not_found(client: TestClient, db_session, test_user) -> None:
    response = client.put(
        f"{URL}/dismissals/price:example/none",
        json={"fingerprint": "0" * 64, "last_at": DAY.isoformat()},
    )
    assert response.status_code == 404
    assert (
        client.put(
            f"{URL}/dismissals/agent:x",
            json={"fingerprint": "x", "last_at": DAY.isoformat()},
        ).status_code
        == 422
    )


def price_support(
    monkeypatch: pytest.MonkeyPatch, eligible: UUID, flag: bool | None = True
) -> list[str]:
    """Simulate plugin flags and one eligible account, recording plan reads."""
    flags = {} if flag is None else {"model_price_overrides": flag}
    manager = base.PluginManager()
    monkeypatch.setattr(manager, "get_enabled_features", lambda: {"features": flags})
    monkeypatch.setattr(base, "_plugin_manager", manager)
    reads: list[str] = []

    def check(db: Session, account_id: str, capability: str) -> None:
        if capability == "price_overrides":
            reads.append(account_id)
            if account_id != str(eligible):
                raise HTTPException(402)

    monkeypatch.setattr(configuration_gating, "_authorizer", check)
    return reads


@pytest.mark.parametrize(
    "flag,eligible,missing,editor,reason",
    [
        (None, True, None, False, "overrides_unavailable"),
        (False, True, None, False, "overrides_unavailable"),
        (True, False, None, False, "overrides_unavailable"),
        (True, True, None, True, None),
        (True, True, "manage_budgets", True, "no_access"),
        (True, True, "edit_ai_models", False, "no_access"),
        (True, True, "view_ai_models", False, "no_model_record"),
    ],
)
def test_price_editor_eligibility(
    monkeypatch: pytest.MonkeyPatch,
    flag: bool | None,
    eligible: bool,
    missing: str | None,
    editor: bool,
    reason: str | None,
) -> None:
    """Both handoffs require an eligible account and a readable, editable row."""
    from preloop.api.auth import permissions as auth
    from preloop.utils import permissions

    user = models.User(id=uuid4(), account_id=uuid4())
    reads = price_support(monkeypatch, user.account_id if eligible else uuid4(), flag)
    held = {"view_cost", "view_ai_models", "edit_ai_models", "manage_budgets"}
    if missing:
        held.remove(missing)
    for module in (permissions, console_price_gaps):
        monkeypatch.setattr(module, "members_have_full_access", lambda: flag is None)
    for module in (auth, console_price_gaps):
        monkeypatch.setattr(module, "get_user_permissions", lambda user, db: held)

    own = models.AIModel(
        id=uuid4(),
        account_id=user.account_id,
        name="Example",
        meta_data={"gateway": {"model_alias": "current"}},
    )
    db = Mock(spec=Session)
    db.query.return_value.filter.return_value = [own]
    rows = [
        price_gap.PriceGap(alias, 2, DAY, DAY, ["example"], [str(own.id)])
        for alias in ("current", "previous")
    ]
    monkeypatch.setattr(price_gap, "read_gaps", lambda *a, **kw: deepcopy(rows))
    monkeypatch.setattr(price_gap, "dismissals_for", lambda *a, **kw: {})
    items = console_price_gaps.list_price_gaps(
        db=db, user=user, alias=None, dismissed=None, include_dismissed=False
    )["items"]
    access = console_inbox.InboxAccess(
        view_cost=True, manage_budgets="manage_budgets" in held
    )
    entries = console_inbox.price_gap_entries(db, user, access)
    assert len(items) == len(entries) == 2
    for item, entry in zip(items, entries, strict=True):
        evidence = entry.evidence
        assert (item["editor"]["available"], evidence["can_edit_model"]) == (
            editor,
            editor,
        )
        assert item["editor"]["ai_model_id"] == (str(own.id) if editor else None)
        assert evidence["can_edit"] is access.manage_budgets
        assert evidence["past_price_target"] is ("view_ai_models" in held)
        assert (
            item["ai_model_id"]
            == evidence["ai_model_id"]
            == (str(own.id) if "view_ai_models" in held else None)
        )
        assert item["requests"] == evidence["requests"] == 2
        assert item["fingerprint"] == evidence["gap_fingerprint"]
        assert item["dismissed"] is False
    assert items[1]["historical"]["reason"] == reason
    assert items[1]["historical"]["available"] is (reason is None)
    # At most one plan read per batch, even for multiple eligible aliases.
    assert len(reads) <= (2 if flag else 0)
    assert all(account == str(user.account_id) for account in reads)


def test_api_editor_follows_permission(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    price_support(monkeypatch, test_user.account_id)
    owned = model(db_session, test_user.account_id)
    unpriced(db_session, test_user, ai_model_id=owned.id)
    [item] = client.get(URL).json()["items"]
    assert item["editor"] == {"available": True, "ai_model_id": str(owned.id)}
    monkeypatch.setattr(
        price_gap_access, "_can", lambda db, user, action: action != "edit_ai_models"
    )
    [item] = client.get(URL).json()["items"]
    assert item["editor"] == {"available": False, "ai_model_id": None}
    # The model is still named for a person who may view it.
    assert item["ai_model_id"] == str(owned.id)


def test_api_needs_spend_access(
    client: TestClient, db_session, test_user, monkeypatch
) -> None:
    unpriced(db_session, test_user)
    monkeypatch.setattr(
        console_price_gaps,
        "_rights",
        lambda db, user: {
            "view_cost": False,
            "edit_ai_models": False,
            "manage_budgets": False,
            "overrides": False,
        },
    )
    assert client.get(URL).status_code == 403
    assert (
        client.put(
            f"{URL}/dismissals/price:example/legacy-model",
            json={"fingerprint": "0" * 64, "last_at": DAY.isoformat()},
        ).status_code
        == 403
    )
    assert (
        client.delete(f"{URL}/dismissals/price:example/legacy-model").status_code == 403
    )


# --- Beyond the first price-gap page (large accounts) ----------------------


def crowd(db: Session, user: models.User, count: int = price_gap.GAP_LIMIT) -> None:
    """``count`` busier aliases (two requests each) that fill the top page."""
    db.add_all(
        models.ApiUsage(
            account_id=user.account_id,
            user_id=user.id,
            endpoint="/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            model_alias=f"example/busy-{n:04d}",
            provider_name="example-provider",
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
            timestamp=(DAY + timedelta(minutes=k)).replace(tzinfo=None),
        )
        for n in range(count)
        for k in range(2)
    )
    db.flush()


TAIL = "example/quiet-tail"


def test_top_page_reports_it_is_incomplete_beyond_the_bound(
    client: TestClient, db_session, test_user
) -> None:
    crowd(db_session, test_user)
    unpriced(db_session, test_user, TAIL)
    body = client.get(URL).json()
    assert len(body["items"]) == price_gap.GAP_LIMIT
    assert f"price:{TAIL}" not in {item["id"] for item in body["items"]}
    # Missing from a bounded reply is not "no gap".
    assert body["complete"] is False


def test_small_account_top_page_is_complete(
    client: TestClient, db_session, test_user
) -> None:
    unpriced(db_session, test_user)
    body = client.get(URL).json()
    assert body["complete"] is True and body["total"] == 1


def test_alias_read_answers_beyond_the_bound(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    price_support(monkeypatch, test_user.account_id)
    crowd(db_session, test_user)
    owned = model(db_session, test_user.account_id, alias=TAIL)
    unpriced(db_session, test_user, TAIL, ai_model_id=owned.id)
    body = client.get(
        URL,
        params={"alias": [TAIL, "example/never-used"], "include_dismissed": "true"},
    ).json()
    [item] = body["items"]
    assert item["id"] == f"price:{TAIL}" and item["requests"] == 1
    # The same diagnosis and editor rule as the top page, never a guess.
    assert item["editor"] == {"available": True, "ai_model_id": str(owned.id)}
    assert item["dismissed"] is False
    # Exact: an alias with no gap is absent from a complete reply.
    assert body["complete"] is True


def test_alias_read_is_bounded_and_validated(
    client: TestClient, db_session, test_user
) -> None:
    too_many = [f"example/a{n}" for n in range(price_gap.ALIAS_LIMIT + 1)]
    assert client.get(URL, params={"alias": too_many}).status_code == 422
    assert client.get(URL, params={"alias": ["x" * 256]}).status_code == 422
    assert client.get(URL, params={"limit": 51, "dismissed": "only"}).status_code == (
        422
    )


def test_alias_read_never_crosses_accounts(
    client: TestClient, db_session, test_user
) -> None:
    other_account = models.Account(organization_name="Other example")
    db_session.add(other_account)
    db_session.flush()
    db_session.add(
        models.ApiUsage(
            account_id=other_account.id,
            endpoint="/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.2,
            action_type="model_gateway",
            model_alias=TAIL,
            provider_name="example-provider",
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
            timestamp=DAY.replace(tzinfo=None),
        )
    )
    db_session.flush()
    body = client.get(URL, params={"alias": [TAIL]}).json()
    assert body["items"] == [] and body["complete"] is True
    assert client.get(URL, params={"dismissed": "only"}).json()["total"] == 0


def test_alias_read_needs_spend_access(
    client: TestClient, db_session, test_user, monkeypatch
) -> None:
    unpriced(db_session, test_user, TAIL)
    monkeypatch.setattr(
        console_price_gaps,
        "_rights",
        lambda db, user: {
            "view_cost": False,
            "edit_ai_models": False,
            "manage_budgets": False,
            "overrides": False,
        },
    )
    assert client.get(URL, params={"alias": [TAIL]}).status_code == 403
    assert client.get(URL, params={"dismissed": "only"}).status_code == 403


def _dismiss_via_api(client: TestClient, alias: str) -> None:
    [item] = client.get(
        URL, params={"alias": [alias], "include_dismissed": "true"}
    ).json()["items"]
    response = client.put(
        f"{URL}/dismissals/{item['id']}",
        json={"fingerprint": item["fingerprint"], "last_at": item["last_at"]},
    )
    assert response.status_code == 200


def test_dismissal_beyond_the_bound_is_listed_and_restorable(
    client: TestClient, db_session, test_user
) -> None:
    crowd(db_session, test_user)
    unpriced(db_session, test_user, TAIL)
    _dismiss_via_api(client, TAIL)
    # The bounded top page cannot see it ...
    top = client.get(URL, params={"include_dismissed": "true"}).json()["items"]
    assert f"price:{TAIL}" not in {item["id"] for item in top}
    # ... the person's own list does, with an independent count.
    count = client.get(URL, params={"dismissed": "only", "limit": 0}).json()
    assert (count["total"], count["items"]) == (1, [])
    [row] = client.get(URL, params={"dismissed": "only"}).json()["items"]
    assert row["id"] == f"price:{TAIL}" and row["dismissed"] is True
    assert client.delete(f"{URL}/dismissals/price:{TAIL}").status_code == 204
    assert client.get(URL, params={"dismissed": "only"}).json()["total"] == 0


def test_personal_dismissed_list_pages_fifty_at_a_time(
    client: TestClient, db_session, test_user
) -> None:
    owner = test_user
    for n in range(53):
        unpriced(db_session, owner, f"example/hidden-{n:02d}", at=DAY + timedelta(n))
    gaps_now = gaps(db_session, owner)
    for gap in gaps_now:
        price_gap.dismiss(
            db_session, account_id=owner.account_id, user_id=owner.id, gap=gap
        )
    first = client.get(URL, params={"dismissed": "only"}).json()
    second = client.get(URL, params={"dismissed": "only", "offset": 50}).json()
    assert first["total"] == second["total"] == 53
    assert len(first["items"]) == 50 and len(second["items"]) == 3
    # Newest unpriced request first, no row twice.
    assert first["items"][0]["model_alias"] == "example/hidden-52"
    ids = [i["id"] for i in first["items"] + second["items"]]
    assert len(set(ids)) == 53


def test_personal_list_skips_changed_and_closed_dismissals(
    client: TestClient, db_session, test_user
) -> None:
    unpriced(db_session, test_user, "example/grows")
    unpriced(db_session, test_user, "example/stays")
    for gap in gaps(db_session, test_user):
        price_gap.dismiss(
            db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
        )
    # A newer unpriced request shows "grows" again: no longer dismissed.
    unpriced(db_session, test_user, "example/grows", at=DAY + timedelta(hours=1))
    body = client.get(URL, params={"dismissed": "only"}).json()
    assert [i["model_alias"] for i in body["items"]] == ["example/stays"]
    assert body["total"] == 1


def test_personal_list_is_per_person(client: TestClient, db_session, test_user) -> None:
    unpriced(db_session, test_user, TAIL)
    other = colleague(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    price_gap.dismiss(
        db_session, account_id=other.account_id, user_id=other.id, gap=gap
    )
    assert client.get(URL, params={"dismissed": "only"}).json()["total"] == 0


def test_inbox_link_reaches_a_notice_beyond_the_bound(db_session, test_user) -> None:
    crowd(db_session, test_user)
    unpriced(db_session, test_user, TAIL)
    assert f"price:{TAIL}" not in inbox_ids(db_session, test_user)
    page, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="limits", search=f"price:{TAIL}"
    )
    assert [row["id"] for row in page] == [f"price:{TAIL}"]
    # Counted the same way, so the list and its count agree.
    counts = console_inbox.read_counts(
        db_session, test_user, EVERYTHING, search=f"price:{TAIL}"
    )
    assert counts["by_kind"]["limits"] == 1


def test_inbox_link_respects_dismissal_and_access(db_session, test_user) -> None:
    crowd(db_session, test_user)
    unpriced(db_session, test_user, TAIL)
    [gap] = price_gap.diagnosed_gaps(
        db_session, account_id=test_user.account_id, aliases=[TAIL]
    )
    price_gap.dismiss(
        db_session, account_id=test_user.account_id, user_id=test_user.id, gap=gap
    )
    search = f"price:{TAIL}"
    page, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="limits", search=search
    )
    assert page == []
    no_cost = console_inbox.InboxAccess(view_cost=False, manage_budgets=False)
    page, _ = console_inbox.read_page(
        db_session, test_user, no_cost, kind="limits", search=search
    )
    assert page == []


# --- Subscription usage is paid for, not a missing rate (04d) -------------


def _mixed_alias(db: Session, user: models.User) -> None:
    """One alias with subscription, paid and genuinely unpriced requests."""
    for minute in range(3):
        unpriced(
            db,
            user,
            TAIL,
            at=DAY + timedelta(minutes=minute),
            cost_source="subscription",
        )
    unpriced(db, user, TAIL, at=DAY + timedelta(minutes=5), cost=0.25)
    unpriced(db, user, TAIL, at=DAY + timedelta(minutes=7))
    # Covered only: never a price gap anywhere.
    unpriced(db, user, "example/covered", cost_source="subscription")


def test_spend_reads_never_count_subscription_usage_as_unpriced(
    db_session, test_user
) -> None:
    from preloop.models.crud import spend_groups

    _mixed_alias(db_session, test_user)
    account = str(test_user.account_id)
    start, end = DAY - timedelta(days=1), DAY + timedelta(days=1)
    coverage = spend_groups.traffic_coverage(
        db_session, account_id=account, start=start, end=end
    )
    assert (coverage["unpriced"], coverage["unpriced_models"]) == (1, 1)
    assert coverage["requests"] == 6
    [row] = spend_groups.unpriced_models(
        db_session, account_id=account, start=start, end=end
    )
    assert (row["model_alias"], row["requests"]) == (TAIL, 1)
    assert row["first_at"] == row["last_at"]
    groups = spend_groups.spend_groups(
        db_session,
        account_id=account,
        dimension="model",
        start=start,
        end=end,
        prior_start=start - timedelta(days=2),
    )
    assert {g["key"]: g["unpriced"] for g in groups} == {
        TAIL: 1,
        "example/covered": 0,
    }
    [day] = spend_groups.daily_spend(
        db_session, account_id=account, start=start, end=end
    ).values()
    assert (day["requests"], day["unpriced"]) == (6, 1)
    work, _ = spend_groups.group_work(
        db_session,
        account_id=account,
        dimension="model",
        key=TAIL,
        start=start,
        end=end,
        limit=50,
        offset=0,
    )
    assert sum(unit["unpriced"] for unit in work) == 1
    listed, _ = spend_groups.list_traffic(
        db_session, account_id=account, start=start, end=end, result="unpriced"
    )
    assert [r["model_alias"] for r in listed] == [TAIL]
    assert (
        spend_groups.count_traffic(
            db_session, account_id=account, start=start, end=end, result="unpriced"
        )
        == 1
    )
    # Subscription usage stays visible on its own, never flagged unpriced.
    everything, _ = spend_groups.list_traffic(
        db_session, account_id=account, start=start, end=end
    )
    covered = [r for r in everything if r["rate_source"] == "subscription"]
    assert len(covered) == 4
    assert not any(r["unpriced"] for r in covered)
    assert all(r["estimated_cost"] is None for r in covered)


def test_price_gap_and_inbox_agree_on_a_mixed_alias(db_session, test_user) -> None:
    _mixed_alias(db_session, test_user)
    [gap] = gaps(db_session, test_user)
    assert (gap.alias, gap.requests) == (TAIL, 1)
    assert inbox_ids(db_session, test_user) == [f"price:{TAIL}"]


# --- Every personal dismissal is listed, however many (04d) ----------------


def _stale_dismissals(
    db: Session, user: models.User, count: int, newest: datetime
) -> None:
    """``count`` dismissals of gaps that since changed, all newer than ``newest``."""
    db.add_all(
        models.PriceGapDismissal(
            account_id=user.account_id,
            user_id=user.id,
            item_id=f"price:example/changed-{n:05d}",
            fingerprint="0" * 64,
            dismissed_through=DAY.replace(tzinfo=None),
            created_at=(newest + timedelta(seconds=n + 1)).replace(tzinfo=None),
            updated_at=(newest + timedelta(seconds=n + 1)).replace(tzinfo=None),
        )
        for n in range(count)
    )
    db.flush()


def _hidden(db: Session, user: models.User, aliases: list[str]) -> datetime:
    """Dismiss these aliases' gaps a day ago, oldest first; return the time."""
    for alias in aliases:
        unpriced(db, user, alias)
    then = datetime.now(UTC) - timedelta(days=1)
    seen = model_access(db, user)
    found = [
        gap
        for start in range(0, len(aliases), price_gap.ALIAS_LIMIT)
        for gap in price_gap.diagnosed_gaps(
            db,
            account_id=user.account_id,
            readable=seen.readable,
            editable=seen.editable,
            aliases=aliases[start : start + price_gap.ALIAS_LIMIT],
        )
    ]
    found.sort(key=lambda gap: gap.alias)
    for n, gap in enumerate(found):
        stored = price_gap.dismiss(
            db, account_id=user.account_id, user_id=user.id, gap=gap, commit=False
        )
        stored.updated_at = (then + timedelta(milliseconds=n)).replace(tzinfo=None)
    db.flush()
    return then


def test_active_dismissal_behind_many_newer_changed_ones_is_listed(
    client: TestClient, db_session, test_user
) -> None:
    then = _hidden(db_session, test_user, [TAIL])
    _stale_dismissals(db_session, test_user, 2000, then)
    count = client.get(URL, params={"dismissed": "only", "limit": 0}).json()
    assert (count["total"], count["items"]) == (1, [])
    [row] = client.get(URL, params={"dismissed": "only"}).json()["items"]
    assert row["id"] == f"price:{TAIL}"
    assert client.delete(f"{URL}/dismissals/price:{TAIL}").status_code == 204
    assert client.get(URL, params={"dismissed": "only"}).json()["total"] == 0


@pytest.mark.parametrize("hidden", [0, 1, 50, 51, 501])
def test_personal_list_counts_and_pages_exactly_past_the_chunk(
    db_session, test_user, hidden: int
) -> None:
    aliases = [f"example/hidden-{n:04d}" for n in range(hidden)]
    then = _hidden(db_session, test_user, aliases) if aliases else datetime.now(UTC)
    _stale_dismissals(db_session, test_user, price_gap.DISMISSAL_CHUNK + 7, then)
    seen: list[str] = []
    offset = 0
    while True:
        page, total = price_gap.dismissed_page(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            offset=offset,
            limit=price_gap.ALIAS_LIMIT,
        )
        assert total == hidden
        seen.extend(gap.alias for gap in page)
        if len(page) < price_gap.ALIAS_LIMIT:
            break
        offset += price_gap.ALIAS_LIMIT
    # Most recently dismissed first, each once, none lost.
    assert seen == list(reversed(aliases))


def test_personal_list_reads_in_bounded_steps(db_session, test_user) -> None:
    from sqlalchemy import event

    then = _hidden(db_session, test_user, [TAIL, "example/other"])
    _stale_dismissals(db_session, test_user, 2 * price_gap.DISMISSAL_CHUNK, then)
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        page, total = price_gap.dismissed_page(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            limit=1,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert total == 2 and [gap.alias for gap in page] == [TAIL]
    # Three chunks of dismissals, each with one grouped read and the model
    # lookups: a fixed number of statements per chunk, never one per row.
    assert len(statements) <= 3 * 4


def test_personal_list_is_per_person_and_per_account_past_the_chunk(
    client: TestClient, db_session, test_user
) -> None:
    other = colleague(db_session, test_user)
    then = _hidden(db_session, other, [TAIL])
    _stale_dismissals(db_session, other, price_gap.DISMISSAL_CHUNK + 1, then)
    assert client.get(URL, params={"dismissed": "only"}).json()["total"] == 0


# --- The Inbox never presents a clipped price list as complete (04d) -------


@pytest.mark.parametrize(("extra", "partial"), [(0, False), (1, True)])
def test_inbox_count_is_partial_beyond_the_price_bound(
    db_session, test_user, extra: int, partial: bool
) -> None:
    crowd(db_session, test_user, price_gap.GAP_LIMIT + extra)
    counts = console_inbox.read_counts(db_session, test_user, EVERYTHING)
    assert counts["partial"] is partial
    # An exact link still reaches a single notice and counts it exactly.
    linked = console_inbox.read_counts(
        db_session, test_user, EVERYTHING, search="price:example/busy-0000"
    )
    assert linked["by_kind"]["limits"] == 1


# --- A link reaches a price notice at any alias length (04d) --------------

INBOX = "/api/v1/console/inbox"
LONG = "example/" + "l" * (255 - len("example/"))


@pytest.mark.parametrize(
    "alias",
    [LONG[:249], LONG[:250], LONG, LONG[:-6] + "/+?#%é", "🚀" * 255],
    ids=["249", "250", "255", "encoded", "unicode"],
)
def test_full_price_id_round_trip(
    client: TestClient, db_session: Session, test_user: models.User, alias: str
) -> None:
    """Dismiss and restore the exact linked notice, including encoded slashes."""
    unpriced(db_session, test_user, alias)
    item_id = f"price:{alias}"
    path = f"{URL}/dismissals/{quote(item_id, safe='')}"
    [item] = client.get(URL, params={"alias": alias}).json()["items"]
    body = {"fingerprint": item["fingerprint"], "last_at": item["last_at"]}
    response = client.put(path, json=body)
    assert response.status_code == 200
    assert response.json()["id"] == item_id
    assert client.get(INBOX, params={"q": item_id}).json()["items"] == []
    [hidden] = client.get(URL, params={"dismissed": "only"}).json()["items"]
    assert hidden["id"] == item_id
    assert client.delete(path).status_code == 204
    [restored] = client.get(INBOX, params={"q": item_id}).json()["items"]
    assert restored["id"] == item_id


def test_oversize_price_id_rejected(client: TestClient) -> None:
    """Neither write accepts an alias one character over the storage limit."""
    path = f"{URL}/dismissals/price:{LONG}x"
    body = {"fingerprint": "a" * 64, "last_at": DAY.isoformat()}
    assert client.put(path, json=body).status_code == 422
    assert client.delete(path).status_code == 422


def test_long_dismissal_matches_only_the_same_person_alias_and_facts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Keep distinct notices with the same first 255 characters independent."""
    other = colleague(db_session, test_user)
    shorter = LONG[:249]
    unpriced(db_session, test_user, shorter)
    unpriced(db_session, test_user, LONG)
    [item] = client.get(URL, params={"alias": LONG}).json()["items"]
    path = f"{URL}/dismissals/{item['id']}"
    body = {"fingerprint": item["fingerprint"], "last_at": item["last_at"]}
    assert client.put(path, json=body).status_code == 200
    assert inbox_ids(db_session, test_user) == [f"price:{shorter}"]
    assert set(inbox_ids(db_session, other)) == {f"price:{shorter}", f"price:{LONG}"}

    # The timestamp stays the same, but the provider set changed.
    unpriced(db_session, test_user, LONG, provider="another-example")
    assert f"price:{LONG}" in inbox_ids(db_session, test_user)
    assert client.put(path, json=body).status_code == 409


def test_inbox_cursor_after_long_price_id(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A full Unicode alias at a page boundary must leave a usable cursor."""
    alias = "🚀" * 255
    unpriced(db_session, test_user, alias)
    unpriced(db_session, test_user, LONG, at=DAY + timedelta(seconds=1))
    params = {"kind": "limits", "limit": "1"}
    first = client.get(INBOX, params=params).json()
    assert first["items"][0]["id"] == f"price:{alias}"
    page = client.get(INBOX, params={**params, "cursor": first["next_cursor"]})
    assert page.status_code == 200
    assert page.json()["items"][0]["id"] == f"price:{LONG}"


def test_inbox_link_reaches_the_longest_alias(
    client: TestClient, db_session, test_user
) -> None:
    unpriced(db_session, test_user, LONG)
    q = f"price:{LONG}"
    assert len(q) == 261
    page = client.get(INBOX, params={"kind": "limits", "q": q})
    assert page.status_code == 200
    assert [item["id"] for item in page.json()["items"]] == [q]
    count = client.get(f"{INBOX}/count", params={"q": q})
    assert count.status_code == 200 and count.json()["by_kind"]["limits"] == 1


@pytest.mark.parametrize(
    "q", ["x" * 201, "price:" + "a" * 256, "approval:" + "a" * 200]
)
def test_inbox_search_length_is_enforced(client: TestClient, q: str) -> None:
    assert client.get(INBOX, params={"q": q}).status_code == 422
    assert client.get(f"{INBOX}/count", params={"q": q}).status_code == 422


def test_long_price_link_needs_spend_access(db_session, test_user) -> None:
    unpriced(db_session, test_user, LONG)
    no_cost = console_inbox.InboxAccess(view_cost=False, manage_budgets=False)
    page, _ = console_inbox.read_page(
        db_session, test_user, no_cost, kind="limits", search=f"price:{LONG}"
    )
    assert page == []
