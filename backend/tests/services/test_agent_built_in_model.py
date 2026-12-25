"""The Preloop agent's built-in model selection and hosted allowance.

Everything runs against synthetic local rows: no provider, gateway upstream or
billing plugin is contacted. The hosted metering plugin is a local stand-in.
"""

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_api_key, crud_flow
from preloop.models.crud import agent_reservation as ledger
from preloop.plugins.base import get_plugin_manager
from preloop.services import builtin_conversation as agent
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import reserve_agent_request
from preloop.services.model_gateway_denials import BudgetDenialError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from tests.services.test_agent_injection import Fixture, rig  # noqa: F401

PRICED = {
    "provider_runtime": {"ambient_credentials": True},
    "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
}


def set_aside_ambient_defaults(db: Session) -> int:
    """Stop deployment defaults seeded before this test from being defaults.

    A database prepared with a provider key (the CI template, a dev stack)
    already holds an account-less default from the operator seed. These tests
    count defaults, so that row would turn one synthetic default into an
    ambiguous pair. The change is flushed inside the test's transaction, which
    the ``db_session`` fixture rolls back; the shared row is never committed,
    deleted or edited outside it.

    Args:
        db: The test's rollback-only session.

    Returns:
        How many pre-existing defaults were set aside.
    """
    # The agent reads defaults through this CRUD call; a synthetic account
    # owns nothing, so only deployment rows come back.
    rows = [
        row
        for row in crud_ai_model.get_selectable_for_account(
            db, account_id=uuid4(), include_built_in=True
        )
        if row.account_id is None and row.is_default
    ]
    for row in rows:
        row.is_default = False
    db.flush()
    return len(rows)


@pytest.fixture(autouse=True)
def no_ambient_defaults(db_session: Session) -> None:
    """Give every test here only the synthetic deployment defaults it stores."""
    set_aside_ambient_defaults(db_session)


def built_in(db: Session, name: str = "Hosted example", **meta: Any) -> models.AIModel:
    """Store one deployment-owned default, as an operator seed would."""
    row = models.AIModel(
        name=name,
        account_id=None,
        provider_name="openai",
        model_identifier=f"hosted-{uuid4().hex[:8]}",
        is_default=True,
        model_parameters={"context_window": 4096, "max_output_tokens": 1024},
        meta_data={**PRICED, "gateway": {"enabled": True}, **meta},
    )
    db.add(row)
    db.flush()
    return row


class Meter:
    """Local stand-in with exactly the public surface of the metering service.

    The deployment's hosted metering service answers ``applies``,
    ``initialize_new_account``, ``guard_unmetered``, ``prepare`` and
    ``prepare_native``. It has no ``selectable`` or ``allowance_exhausted``
    hook, so this stand-in has none either: a test can only pass against hooks
    that really exist.
    """

    def __init__(self) -> None:
        """Record which calls core made."""
        self.calls: list[str] = []

    def applies(self, model: Any) -> bool:
        """Meter only deployment-provided models."""
        self.calls.append("applies")
        return getattr(model, "account_id", None) is None

    def initialize_new_account(self, db: Session, *, account_id: Any) -> None:
        """Nothing to establish for a synthetic account."""
        self.calls.append("initialize_new_account")

    def guard_unmetered(self, model: Any) -> None:
        """Every path in these tests is metered."""
        self.calls.append("guard_unmetered")

    def prepare(self, db: Session, **kwargs: Any) -> None:
        """Admission never reserves; only a gateway request would."""
        self.calls.append("prepare")

    def prepare_native(self, db: Session, **kwargs: Any) -> None:
        """Admission never reserves; only a gateway request would."""
        self.calls.append("prepare_native")


def hosted(
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: bool = True,
    meter: Meter | None = None,
    enforced: bool = True,
) -> None:
    """Switch the deployment's hosted models and metering on for this test."""
    manager = get_plugin_manager()
    original = type(manager).get_service.__get__(manager)
    monkeypatch.setattr(
        manager,
        "get_service",
        lambda name: meter if name == "hosted_spend" else original(name),
    )
    monkeypatch.setattr(
        "preloop.services.built_in_models.built_in_models_enabled", lambda: enabled
    )
    monkeypatch.setattr(
        "preloop.services.billing_enforcement.entitlements_enforced",
        lambda account_id: enforced,
    )


def no_own_default(rig: Fixture) -> None:  # noqa: F811
    """Model an account that never chose a model of its own."""
    rig.model.is_default = False
    rig.db.flush()


def test_built_in_default_when_account_has_none(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deployment default serves an account without its own choice."""
    model = built_in(rig.db)
    no_own_default(rig)
    hosted(monkeypatch, enabled=False)
    assert agent.default_model(rig.db, rig.user) == (None, "missing")
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (model, "ready")
    state = rig.save().json()
    assert state["available"] and state["model_id"] == str(model.id)
    flow = crud_flow.get(rig.db, id=UUID(state["flow_id"]), include_builtin=True)
    assert flow and flow.ai_model_id == model.id
    assert "credentials" not in str(state) and "secret" not in str(state)


def test_seeded_default_is_set_aside_only_inside_the_test(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operator-seeded default makes the pair ambiguous until set aside."""
    no_own_default(rig)
    seeded = built_in(rig.db, "Operator seed", pricing={})
    model = built_in(rig.db)
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (None, "ambiguous")
    assert set_aside_ambient_defaults(rig.db) == 2
    assert not seeded.is_default
    model.is_default = True
    rig.db.flush()
    assert agent.default_model(rig.db, rig.user) == (model, "ready")


def test_explicit_account_choice_wins(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A usable custom default is kept and nothing is reported as passed over."""
    built_in(rig.db)
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (rig.model, "ready")
    state = rig.state()
    assert state["model_source"] == "own"
    assert state["model_fallback_reason"] is None


def break_own_default(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """Make the account's own default unusable for exactly one reason.

    Args:
        rig: The synthetic account.
        monkeypatch: Reverts the class and module patches.
        reason: The reason code eligibility should report.
    """
    row = rig.model
    if reason == "hidden":
        monkeypatch.setattr(agent, "filter_viewable", lambda db, user, kind, rows: [])
    elif reason == "ambiguous":
        rig.db.add(
            models.AIModel(
                name="Second own default",
                account_id=row.account_id,
                provider_name="openai",
                model_identifier="second-own",
                is_default=True,
                meta_data={**PRICED, "gateway": {"enabled": True}},
            )
        )
        rig.db.flush()
    elif reason == "unpriced":
        row.meta_data = {
            key: value
            for key, value in (row.meta_data or {}).items()
            if key != "pricing"
        }
        rig.db.flush()
    elif reason == "no_alias":
        alias = agent.effective_gateway_alias
        monkeypatch.setattr(
            agent,
            "effective_gateway_alias",
            lambda model: None if model is row else alias(model),
        )
    elif reason == "runner_hosted":
        # Loaded state only: no runner row is needed and nothing is flushed.
        set_committed_value(row, "runner_id", uuid4())
    else:
        # Derived from credential rows, so state them for this model alone.
        name, value = {
            "no_key": ("has_api_key", False),
            "credentials_rejected": ("credentials_rejected", True),
            "personal_sign_in": ("is_principal_bound_oauth", True),
        }[reason]
        original = getattr(models.AIModel, name)
        monkeypatch.setattr(
            models.AIModel,
            name,
            property(
                lambda self: (
                    value if self is row else original.__get__(self, type(self))
                )
            ),
        )


REASONS = {
    "hidden": "missing",
    "ambiguous": "ambiguous",
    "unpriced": "unpriced",
    "no_alias": "incompatible",
    "runner_hosted": "incompatible",
    "no_key": "incompatible",
    "credentials_rejected": "incompatible",
    "personal_sign_in": "incompatible",
}


@pytest.mark.parametrize(("reason", "status"), REASONS.items())
def test_unusable_own_default_falls_back_to_the_built_in(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    status: str,
) -> None:
    """Every detected reason falls back and is named; without hosted models none."""
    model = built_in(rig.db)
    break_own_default(rig, monkeypatch, reason)
    hosted(monkeypatch, enabled=False)
    assert agent.choose_model(rig.db, rig.user) == (None, status, None)
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (model, "ready")
    state = rig.state()
    assert state["model_id"] == str(model.id)
    assert state["model_source"] == "built_in"
    assert state["model_fallback_reason"] == reason


@pytest.mark.parametrize("blocker", ["shadowed", "unavailable", "unpriced", "none"])
def test_no_usable_built_in_keeps_the_own_status(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    blocker: str,
) -> None:
    """A built-in that cannot serve leaves the own default's status in place."""
    if blocker != "none":
        model = built_in(rig.db)
        if blocker == "shadowed":
            rig.db.add(
                models.AIModel(
                    name="Same alias",
                    account_id=rig.user.account_id,
                    provider_name=model.provider_name,
                    model_identifier=model.model_identifier,
                    meta_data={"gateway": {"enabled": True}},
                )
            )
        elif blocker == "unavailable":
            model.meta_data = {**PRICED, "gateway": {"enabled": False}}
        else:
            model.meta_data = {
                "provider_runtime": PRICED["provider_runtime"],
                "gateway": {"enabled": True},
            }
        rig.db.flush()
    break_own_default(rig, monkeypatch, "credentials_rejected")
    hosted(monkeypatch, meter=Meter())
    assert agent.choose_model(rig.db, rig.user) == (None, "incompatible", None)
    state = rig.state()
    assert state["model_source"] is None and state["model_fallback_reason"] is None


def test_fixing_the_own_default_needs_a_new_conversation(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host, runtime key and reservation follow the fallback, then never drift."""
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "all")
    monkeypatch.setenv("PRELOOP_AGENT_DEFAULT_ON", "true")
    monkeypatch.setenv("PRELOOP_AGENT_DAILY_USD", "1")
    hosted(monkeypatch, meter=Meter())
    model = built_in(rig.db)
    priced = dict(rig.model.meta_data or {})
    break_own_default(rig, monkeypatch, "unpriced")
    row = rig.start()
    flow = crud_flow.get(rig.db, id=row.flow_id, include_builtin=True)
    assert flow and flow.ai_model_id == model.id
    caller = rig.caller(row)
    key = crud_api_key.get(rig.db, id=caller.api_key_id, account_id=str(row.account_id))
    assert key and key.context_data["ai_model_id"] == str(model.id)
    auth = ModelGatewayAuthContext(token="", api_key=key, user=rig.user)
    with pytest.raises(BudgetDenialError):
        reserve_agent_request(rig.db, auth, rig.model, {})
    assert reserve_agent_request(rig.db, auth, model, {})

    rig.model.meta_data = priced
    rig.db.flush()
    state = rig.state()
    assert state["model_source"] == "own" and state["model_changed"]
    assert state["model_fallback_reason"] is None
    body = dict(request_id=str(uuid4()), model_id=str(rig.model.id), message="Help me")
    path = "/api/v1/agent/conversations"
    assert rig.client.post(f"{path}/{row.id}/messages", json=body).status_code == 409
    for candidate in (model, rig.model):
        with pytest.raises(BudgetDenialError):
            reserve_agent_request(rig.db, auth, candidate, {})
    assert rig.client.post(path, json=body).status_code == 200
    rig.db.refresh(flow)
    assert flow.ai_model_id == rig.model.id


def test_other_accounts_and_retired_rows_never_selected(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
) -> None:
    """Owner isolation, retirement and a disabled gateway leave nothing."""
    no_own_default(rig)
    other = models.Account(organization_name="Example other")
    db_session.add(other)
    db_session.flush()
    db_session.add(
        models.AIModel(
            name="Foreign default",
            account_id=other.id,
            provider_name="openai",
            model_identifier="foreign",
            is_default=True,
            meta_data={**PRICED, "gateway": {"enabled": True}},
        )
    )
    built_in(db_session, "Retired", retired=True)
    built_in(db_session, "Gateway off", gateway={"enabled": False})
    db_session.flush()
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (None, "missing")


def test_two_built_in_defaults_are_ambiguous(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never guess between operator defaults."""
    no_own_default(rig)
    built_in(rig.db, "First")
    built_in(rig.db, "Second")
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (None, "ambiguous")
    assert rig.state()["reason"] == "account_off"
    assert rig.save().status_code == 409


def test_missing_tariff_and_lost_scope(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A built-in without a price the gateway can bound is named, not offered."""
    no_own_default(rig)
    model = built_in(rig.db)
    model.meta_data = {
        "provider_runtime": PRICED["provider_runtime"],
        "gateway": {"enabled": True},
    }
    rig.db.flush()
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (None, "unpriced")
    monkeypatch.setattr(
        agent,
        "user_holds_permission",
        lambda db, user, permission: permission != "view_ai_models",
    )
    assert agent.default_model(rig.db, rig.user) == (None, "inaccessible")


def test_own_alias_shadows_the_built_in_default(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gateway routes an alias to the account's own model first.

    A built-in default whose alias an own model also uses would be routed to
    that own model and refused by the reservation pin, so it is not offered.
    """
    no_own_default(rig)
    model = built_in(rig.db)
    rig.model.model_identifier = model.model_identifier
    rig.model.provider_name = model.provider_name
    rig.model.meta_data = {
        **(rig.model.meta_data or {}),
        "gateway": {"enabled": True},
    }
    rig.db.flush()
    hosted(monkeypatch, meter=Meter())
    from preloop.services.model_runtime_resolver import effective_gateway_alias

    assert effective_gateway_alias(rig.model) == effective_gateway_alias(model)
    assert agent.default_model(rig.db, rig.user) == (None, "incompatible")


def test_first_send_after_choosing_an_own_default(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing the payer requires a reviewed new Send and retires stale turns."""
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "all")
    monkeypatch.setenv("PRELOOP_AGENT_DEFAULT_ON", "true")
    monkeypatch.setenv("PRELOOP_AGENT_DAILY_USD", "1")
    hosted(monkeypatch, meter=Meter())
    no_own_default(rig)
    model = built_in(rig.db)
    path = "/api/v1/agent/conversations"
    body = dict(request_id=str(uuid4()), model_id=str(model.id), message="Help me")
    first = rig.client.post(path, json=body)
    assert first.status_code == 200
    rig.model.is_default = True
    rig.db.flush()
    assert rig.state()["model_source"] == "own"
    assert rig.state()["model_changed"]
    body["request_id"] = str(uuid4())
    assert rig.client.post(path, json=body).status_code == 409
    body["model_id"] = str(rig.model.id)
    previous = f"{path}/{first.json()['id']}/messages"
    assert rig.client.post(previous, json=body).status_code == 409
    fresh = rig.client.post(path, json=body)
    assert fresh.status_code == 200
    assert not rig.state()["model_changed"]
    flow = crud_flow.get(rig.db, id=UUID(first.json()["flow_id"]), include_builtin=True)
    assert flow and flow.ai_model_id == rig.model.id


def test_who_pays_is_stated_without_a_balance(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Eligibility says which model pays; it never reads account balances."""
    hosted(monkeypatch, meter=Meter())
    own = rig.state()
    assert own["model_source"] == "own"
    no_own_default(rig)
    built_in(rig.db)
    meter = Meter()
    hosted(monkeypatch, meter=meter)
    state = rig.state()
    assert state["model_source"] == "built_in"
    assert "allowance" not in str(sorted(state)) and "balance" not in str(state)
    assert meter.calls == []


def test_admission_does_not_assume_an_allowance_hook(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The metering service has no allowance read; the gateway decides.

    Admission never reports a spent allowance from a hook that does not exist,
    and never calls the metering service. The gateway's metered reservation
    refuses at request time with its own 402 or 429.
    """
    no_own_default(rig)
    built_in(rig.db)
    meter = Meter()
    hosted(monkeypatch, meter=meter)
    row = rig.start()
    state = rig.state()
    assert state["reason"] == "available" and state["flow_id"] == str(row.flow_id)
    assert not hasattr(agent, "hosted_allowance_exhausted")
    assert meter.calls == []


def test_built_in_request_is_reserved_against_the_owner(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gateway's per-person reservation applies to the built-in model."""
    no_own_default(rig)
    model = built_in(rig.db)
    hosted(monkeypatch, meter=Meter())
    row = rig.start()
    caller = rig.caller(row)
    key = crud_api_key.get(rig.db, id=caller.api_key_id, account_id=str(row.account_id))
    assert key and key.context_data["ai_model_id"] == str(model.id)
    auth = ModelGatewayAuthContext(token="", api_key=key, user=rig.user)
    entry = reserve_agent_request(rig.db, auth, model, {})
    assert entry
    assert ledger.charged(rig.db, row.account_id, rig.user.id) > Decimal(0)
    with pytest.raises(BudgetDenialError):
        reserve_agent_request(rig.db, auth, rig.model, {})
