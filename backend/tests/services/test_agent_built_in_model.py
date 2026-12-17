"""The Preloop agent's built-in model selection and hosted allowance.

Everything runs against synthetic local rows: no provider, gateway upstream or
billing plugin is contacted. The hosted metering plugin is a local stand-in.
"""

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from preloop.models import models
from preloop.models.crud import crud_api_key, crud_flow
from preloop.models.crud import agent_reservation as ledger
from preloop.plugins.base import get_plugin_manager
from preloop.services import builtin_conversation as agent
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import reserve_agent_request
from preloop.services.model_gateway_denials import BudgetDenialError
from sqlalchemy.orm import Session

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
    rows = (
        db.query(models.AIModel)
        .filter(models.AIModel.account_id.is_(None), models.AIModel.is_default)
        .all()
    )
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
    """Local stand-in for the hosted metering plugin."""

    def __init__(self, *, selectable: bool = True, exhausted: Any = False) -> None:
        """Record the answers this deployment's plugin would give."""
        self._selectable = selectable
        self._exhausted = exhausted
        self.asked: list[Any] = []

    def selectable(self, model: models.AIModel) -> bool:
        """Report whether the operator verified a tariff."""
        return self._selectable

    def allowance_exhausted(self, db: Session, *, account_id: Any) -> bool:
        """Report the account allowance, or fail like an unavailable ledger."""
        self.asked.append(account_id)
        if isinstance(self._exhausted, Exception):
            raise self._exhausted
        return bool(self._exhausted)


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
    """A custom default is kept; one hidden from the person is not replaced."""
    built_in(rig.db)
    hosted(monkeypatch, meter=Meter())
    assert agent.default_model(rig.db, rig.user) == (rig.model, "ready")
    monkeypatch.setattr(agent, "filter_viewable", lambda db, user, kind, rows: [])
    assert agent.default_model(rig.db, rig.user) == (None, "missing")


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


def test_unverified_tariff_and_lost_scope(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tariff the meter rejects, or no model access, is named not guessed."""
    no_own_default(rig)
    built_in(rig.db)
    hosted(monkeypatch, meter=Meter(selectable=False))
    assert agent.default_model(rig.db, rig.user) == (None, "unpriced")
    hosted(monkeypatch, meter=Meter())
    monkeypatch.setattr(
        agent,
        "user_holds_permission",
        lambda db, user, permission: permission != "view_ai_models",
    )
    assert agent.default_model(rig.db, rig.user) == (None, "inaccessible")


def test_exhausted_allowance_refuses_new_sends(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spent allowance blocks new turns but keeps the funded one alive."""
    no_own_default(rig)
    model = built_in(rig.db)
    meter = Meter()
    hosted(monkeypatch, meter=meter)
    row = rig.start()
    assert meter.asked == [rig.user.account_id] * len(meter.asked) and meter.asked
    hosted(monkeypatch, meter=Meter(exhausted=True))
    state = rig.state()
    assert state["reason"] == "allowance" and not state["available"]
    assert state["model_id"] == str(model.id)
    path = f"/api/v1/flows/{row.flow_id}/conversations"
    body = {"request_id": str(uuid4()), "message": "Summarize the review blockers."}
    assert rig.client.post(path, json=body).status_code == 403
    assert agent.live_owner(rig.db, row).id == rig.user.id


@pytest.mark.parametrize(
    "meter,enforced",
    [
        (Meter(exhausted=RuntimeError("ledger unavailable")), True),
        (Meter(exhausted=True), False),
        (None, True),
    ],
)
def test_allowance_unknown_leaves_gateway_in_charge(
    rig: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    meter: Meter | None,
    enforced: bool,
) -> None:
    """Unknown or unenforced allowance is not reported as spent."""
    no_own_default(rig)
    model = built_in(rig.db)
    hosted(monkeypatch, meter=meter, enforced=enforced)
    assert not agent.hosted_allowance_exhausted(rig.db, rig.user.account_id, model)
    assert not agent.hosted_allowance_exhausted(rig.db, rig.user.account_id, rig.model)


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
