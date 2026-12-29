"""A renamed model keeps every old use working and its history in one piece."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_api_usage
from preloop.models.crud import budget_notice, spend_groups
from preloop.models.crud.budget import (
    crud_budget_policy,
    crud_budget_spend,
    get_period_start,
)
from preloop.models.crud.model_alias import (
    alias_renames,
    equivalent_aliases,
    usage_alias,
)
from preloop.models.crud.weekly_signals import gateway_latency_signals
from preloop.services.model_allowlist import allowlist_entry_matches_model
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import ModelGatewayBudgetEnforcer
from preloop.services.model_gateway_denials import BudgetDenialError
from preloop.services.model_pricing import infer_provider_for_model_name
from preloop.services.model_runtime_resolver import (
    effective_gateway_alias,
    gateway_model_alias_candidates,
    previous_gateway_aliases,
)
from preloop.services.openai_gateway import ModelGatewayAPIError, OpenAIGatewayService
from preloop.services.pricing_overrides import alias_candidates

OLD = "oldhost/example-v4-hosted"
NEW = "builtin/example-v4"
NOW = datetime.now(timezone.utc).replace(tzinfo=None)


def _model(
    db: Session,
    account_id: Any,
    alias: str,
    previous: list[Any] | None = None,
    *,
    provider: str = "deepseek",
    identifier: str = "example-flash",
    enabled: bool = True,
) -> models.AIModel:
    gateway: dict[str, Any] = {"enabled": enabled, "model_alias": alias}
    if previous is not None:
        gateway["previous_aliases"] = previous
    row = models.AIModel(
        id=uuid.uuid4(),
        account_id=account_id,
        name=alias,
        provider_name=provider,
        model_identifier=identifier,
        meta_data={
            "gateway": gateway,
            "pricing": {"input_price_per_1k": 1, "output_price_per_1k": 1},
        },
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def built_in(db_session: Session) -> models.AIModel:
    return _model(db_session, None, NEW, [OLD])


def _resolve(db: Session, user: models.User, name: str) -> models.AIModel:
    service = OpenAIGatewayService(
        db, ModelGatewayAuthContext(token="synthetic", user=user)
    )
    return service._resolve_requested_model(name, provider="openai")


def _use(
    db: Session,
    user: models.User,
    alias: str,
    model_id: Any,
    cost: float | None = 1.0,
    **values: Any,
) -> models.ApiUsage:
    row = models.ApiUsage(
        id=uuid.uuid4(),
        account_id=user.account_id,
        user_id=user.id,
        endpoint="/openai/v1/chat/completions",
        method="POST",
        duration=0.1,
        action_type="model_gateway",
        status_code=values.pop("status_code", 200),
        model_alias=alias,
        ai_model_id=model_id,
        provider_name="deepseek",
        estimated_cost=cost,
        prompt_tokens=10,
        completion_tokens=10,
        total_tokens=20,
        timestamp=values.pop("timestamp", NOW - timedelta(minutes=5)),
        **values,
    )
    db.add(row)
    db.flush()
    return row


# -- Routing ---------------------------------------------------------------


@pytest.mark.parametrize(
    "requested",
    [
        NEW,
        OLD,
        f"preloop/{NEW}",
        f"preloop/{OLD}",
        "example-v4",
        "example-v4-hosted",
        "preloop/example-v4",
    ],
)
def test_every_name_reaches_the_renamed_model(
    db_session: Session,
    test_user: models.User,
    built_in: models.AIModel,
    requested: str,
) -> None:
    assert _resolve(db_session, test_user, requested).id == built_in.id


@pytest.mark.parametrize("prefix", ["", "preloop/"])
@pytest.mark.parametrize(
    "requested", ["example-v4", "example-v4-hosted", "vendor/example-v4"]
)
def test_an_own_model_beats_the_system_rows_bare_and_old_names(
    db_session: Session,
    test_user: models.User,
    built_in: models.AIModel,
    requested: str,
    prefix: str,
) -> None:
    own = _model(db_session, test_user.account_id, "vendor/example-v4")
    hosted = _model(db_session, test_user.account_id, "vendor/example-v4-hosted")
    expected = hosted if requested.endswith("hosted") else own
    assert _resolve(db_session, test_user, prefix + requested).id == expected.id
    # The full names, old and new, still belong to the built-in.
    assert _resolve(db_session, test_user, prefix + OLD).id == built_in.id
    assert _resolve(db_session, test_user, prefix + NEW).id == built_in.id


def test_a_current_alias_beats_a_previous_one(
    db_session: Session, test_user: models.User, built_in: models.AIModel
) -> None:
    successor = _model(db_session, None, OLD)
    assert _resolve(db_session, test_user, OLD).id == successor.id
    own = _model(db_session, test_user.account_id, OLD)
    assert _resolve(db_session, test_user, OLD).id == own.id
    assert _resolve(db_session, test_user, NEW).id == built_in.id


def test_aliases_with_several_slashes(
    db_session: Session, test_user: models.User
) -> None:
    row = _model(db_session, None, "builtin/a/b/model-x", ["host/a/b/model-old"])
    for name in ("builtin/a/b/model-x", "host/a/b/model-old", "model-old"):
        assert _resolve(db_session, test_user, name).id == row.id
        assert _resolve(db_session, test_user, f"preloop/{name}").id == row.id


def test_an_unknown_name_is_still_refused(
    db_session: Session, test_user: models.User, built_in: models.AIModel
) -> None:
    with pytest.raises(ModelGatewayAPIError):
        _resolve(db_session, test_user, "oldhost/something-else")


def test_an_unauthorized_own_model_is_not_replaced_by_the_built_in(
    built_in: models.AIModel, db_session: Session, test_user: models.User
) -> None:
    own = _model(db_session, test_user.account_id, "vendor/example-v4")
    refused = OpenAIGatewayService._names_an_unauthorized_own_model
    rows = [(own, "vendor/example-v4")]
    assert refused([built_in], {"vendor/example-v4"}, rows)
    assert not refused([built_in], {NEW}, rows)
    assert not refused([own], {"vendor/example-v4"}, rows)
    # Its earlier name is its own as well, unless the system row uses it now.
    renamed = _model(
        db_session, test_user.account_id, "vendor/renamed", ["vendor/example-v4", NEW]
    )
    rows = [(renamed, "vendor/renamed")]
    assert refused([built_in], {"vendor/example-v4"}, rows)
    assert not refused([built_in], {NEW}, rows)


def test_malformed_previous_aliases_are_ignored(db_session: Session) -> None:
    row = _model(db_session, None, NEW, [None, 3, " ", NEW, f" {OLD} ", OLD])
    assert previous_gateway_aliases(row) == [OLD]
    row.meta_data = {"gateway": {"enabled": True, "previous_aliases": "x"}}
    assert previous_gateway_aliases(row) == []
    row.meta_data = {"gateway": {"enabled": False, "previous_aliases": [OLD]}}
    assert previous_gateway_aliases(row) == []


# -- Allowlists, pricing ---------------------------------------------------


@pytest.mark.parametrize("entry", [OLD, NEW, "example-v4", "example-v4-hosted"])
def test_an_allowlist_stored_under_any_name_admits_the_model(
    built_in: models.AIModel, entry: str
) -> None:
    assert allowlist_entry_matches_model(entry, built_in)
    assert entry in gateway_model_alias_candidates(built_in)


def test_price_overrides_are_found_under_both_names(built_in: models.AIModel) -> None:
    assert alias_candidates(built_in) == [NEW, OLD, "example-flash"]
    assert alias_candidates(built_in, OLD) == [NEW, OLD, "example-flash"]


@pytest.mark.parametrize(
    ("name", "provider"),
    [
        ("builtin/deepseek-v4", "deepseek"),
        ("preloop/builtin/deepseek-v4", "deepseek"),
        ("preloop/anthropic/claude-x", "anthropic"),
        ("deepseek/deepseek-v4", "deepseek"),
    ],
)
def test_preloop_prefixes_are_never_a_provider(name: str, provider: str) -> None:
    assert infer_provider_for_model_name(name) == provider


# -- Writing the names -----------------------------------------------------


def test_previous_names_stay_reserved_within_an_account(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    _model(db_session, account, "vendor/current", ["vendor/before"])

    def create(gateway: dict[str, Any]) -> models.AIModel:
        return crud_ai_model.create_with_account(
            db_session,
            account_id=account,
            obj_in={
                "name": "Another",
                "provider_name": "openai",
                "model_identifier": "another",
                "meta_data": {"gateway": {"enabled": True, **gateway}},
            },
        )

    with pytest.raises(ValueError, match="already used"):
        create({"model_alias": "vendor/before"})
    with pytest.raises(ValueError, match="Previous alias"):
        create({"model_alias": "vendor/new", "previous_aliases": ["vendor/current"]})
    row = create({"model_alias": "vendor/new"})
    with pytest.raises(ValueError, match="Previous alias"):
        crud_ai_model.update(
            db_session,
            db_obj=row,
            obj_in={
                "meta_data": {
                    "gateway": {
                        "enabled": True,
                        "model_alias": "vendor/new",
                        "previous_aliases": ["vendor/before"],
                    }
                }
            },
        )


def test_a_client_that_does_not_know_the_field_keeps_it(
    db_session: Session, test_user: models.User
) -> None:
    row = _model(db_session, test_user.account_id, NEW, [OLD])
    gateway = {"enabled": True, "model_alias": NEW}
    row = crud_ai_model.update(
        db_session, db_obj=row, obj_in={"meta_data": {"gateway": gateway}}
    )
    assert previous_gateway_aliases(row) == [OLD]
    row = crud_ai_model.update(
        db_session,
        db_obj=row,
        obj_in={"meta_data": {"gateway": {**gateway, "previous_aliases": []}}},
    )
    assert previous_gateway_aliases(row) == []


def test_renaming_back_is_a_rollback(
    db_session: Session, test_user: models.User, built_in: models.AIModel
) -> None:
    built_in.meta_data = {
        "gateway": {"enabled": True, "model_alias": OLD, "previous_aliases": [NEW]}
    }
    db_session.flush()
    assert effective_gateway_alias(built_in) == OLD
    for name in (OLD, NEW):
        assert _resolve(db_session, test_user, name).id == built_in.id


# -- Agents and the public listing -----------------------------------------


def test_an_agent_config_with_the_old_name_finds_its_model(
    db_session: Session, test_user: models.User
) -> None:
    from preloop.api.endpoints.account import (
        _managed_agent_configured_model_id_from_models as configured,
    )

    row = _model(db_session, test_user.account_id, NEW, [OLD])
    rows = crud_ai_model.get_for_managed_agent_enrichment(
        db_session,
        account_id=str(test_user.account_id),
        agent_ids=[],
        gateway_aliases=[OLD],
    )
    assert [found.id for found in rows] == [row.id]
    for alias in (OLD, NEW, f"preloop/{OLD}"):
        assert configured(rows, agent_id="a", configured_model_alias=alias) == str(
            row.id
        )
    # Another model that uses the name today is the one the config means.
    current = _model(db_session, test_user.account_id, OLD)
    assert configured([row, current], agent_id="a", configured_model_alias=OLD) == str(
        current.id
    )


def test_clients_get_the_old_names_of_a_built_in_for_matching(
    built_in: models.AIModel, db_session: Session
) -> None:
    from preloop.services.built_in_models import public_built_in_model

    gateway = public_built_in_model(built_in).meta_data["gateway"]
    assert (gateway["model_alias"], gateway["previous_aliases"]) == (NEW, [OLD])
    plain = _model(db_session, None, "builtin/plain")
    assert "previous_aliases" not in public_built_in_model(plain).meta_data["gateway"]


# -- Budgets ---------------------------------------------------------------


def _budget(db: Session, user: models.User, alias: str, limit: float) -> Any:
    return crud_budget_policy.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "subject_type": "account",
            "subject_id": None,
            "model_alias": alias,
            "period": models.BudgetPeriod.monthly,
            "hard_limit_usd": limit,
        },
    )


def _spend(db: Session, user: models.User, alias: str, amount: float) -> None:
    now = datetime.now(timezone.utc)
    crud_budget_spend.upsert_spend(
        db,
        user.account_id,
        "account",
        None,
        alias,
        models.BudgetPeriod.monthly,
        get_period_start(now, models.BudgetPeriod.monthly),
        amount,
    )


@pytest.mark.parametrize("stored", [OLD, NEW])
@pytest.mark.parametrize("requested", [OLD, NEW])
def test_a_budget_under_either_name_counts_and_stops_both(
    db_session: Session,
    test_user: models.User,
    built_in: models.AIModel,
    stored: str,
    requested: str,
) -> None:
    _budget(db_session, test_user, stored, 10.0)
    auth = ModelGatewayAuthContext(token="synthetic", user=test_user)
    payload = {
        "model": requested,
        "messages": [{"role": "user", "content": "hello"}],
        "max_tokens": 10,
    }

    def check() -> None:
        ModelGatewayBudgetEnforcer().enforce_or_raise(
            db_session, auth, built_in, payload
        )

    _spend(db_session, test_user, OLD, 6.0)
    check()
    # Neither name alone is over the limit; together they are.
    _spend(db_session, test_user, NEW, 6.0)
    with pytest.raises(BudgetDenialError) as denied:
        check()
    assert denied.value.status_code == 429


@pytest.mark.parametrize("stored", [OLD, NEW])
def test_spend_readers_report_one_amount(
    db_session: Session,
    test_user: models.User,
    built_in: models.AIModel,
    stored: str,
) -> None:
    policy = _budget(db_session, test_user, stored, 10.0)
    _spend(db_session, test_user, OLD, 2.0)
    _spend(db_session, test_user, NEW, 3.0)
    _spend(db_session, test_user, "vendor/unrelated", 50.0)
    now = datetime.now(timezone.utc)
    month = models.BudgetPeriod.monthly
    start = get_period_start(now, month)
    assert (
        crud_budget_spend.get_spend(
            db_session, test_user.account_id, "account", None, stored, month, start
        )
        == 5.0
    )
    key = ("account", None, stored, month, start)
    assert crud_budget_spend.get_spend_multi(
        db_session, test_user.account_id, [key]
    ) == {key: 5.0}
    rows, _ = budget_notice.list_policies(
        db_session, account_id=test_user.account_id, now=now, filters={}
    )
    (row,) = [row for row in rows if row[0].id == policy.id]
    assert (row.name, float(row.amount)) == (NEW, 5.0)


# -- Usage history ---------------------------------------------------------


@pytest.fixture
def history(
    db_session: Session, test_user: models.User, built_in: models.AIModel
) -> models.AIModel:
    """Two requests before the rename and one after it."""
    _use(db_session, test_user, OLD, built_in.id)
    _use(db_session, test_user, OLD, None)
    _use(db_session, test_user, NEW, built_in.id)
    _use(db_session, test_user, "vendor/unrelated", None)
    return built_in


def test_usage_by_model_has_one_row(
    db_session: Session, test_user: models.User, history: models.AIModel
) -> None:
    rows = crud_api_usage.get_gateway_usage_by_model(
        db_session,
        account_id=str(test_user.account_id),
        start_date=NOW - timedelta(days=1),
        end_date=NOW + timedelta(days=1),
        include_failures=True,
        include_zero_priced_count=True,
    )
    counts = {(row["ai_model_id"], row["model_alias"]): row for row in rows}
    assert counts[(str(history.id), NEW)]["request_count"] == 2
    assert {row["model_alias"] for row in rows} == {NEW, "vendor/unrelated"}


def test_spend_groups_by_the_current_name(
    db_session: Session, test_user: models.User, history: models.AIModel
) -> None:
    window: dict[str, Any] = {
        "account_id": str(test_user.account_id),
        "start": NOW - timedelta(days=1),
        "end": NOW + timedelta(days=1),
    }
    groups = spend_groups.spend_groups(
        db_session,
        dimension="model",
        prior_start=NOW - timedelta(days=3),
        **window,
    )
    assert {row["key"]: row["requests"] for row in groups} == {
        NEW: 3,
        "vendor/unrelated": 1,
    }
    for name in (NEW, OLD):
        assert spend_groups.count_traffic(db_session, model_alias=name, **window) == 3
        assert (
            crud_api_usage.get_gateway_spend(
                db_session,
                account_id=str(test_user.account_id),
                start=NOW - timedelta(days=1),
                model_alias=name,
            )
            == 3.0
        )


def test_weekly_latency_has_one_model_row(
    db_session: Session, test_user: models.User, history: models.AIModel
) -> None:
    rows = gateway_latency_signals(
        db_session,
        account_id=test_user.account_id,
        start=NOW - timedelta(days=1),
        end=NOW + timedelta(days=1),
    )
    assert {
        row.bucket: row.request_count for row in rows if row.section == "model"
    } == {
        NEW: 3,
        "vendor/unrelated": 1,
    }


def test_names_with_colons_and_percent_signs_survive_raw_sql(
    db_session: Session, test_user: models.User
) -> None:
    old, new = "host/coder:7b-100%", "builtin/coder:7b"
    row = _model(db_session, None, new, [old, "host/coder:latest:x"])
    for name in (old, new, "host/coder:latest:x"):
        _use(db_session, test_user, name, row.id)
    rows = gateway_latency_signals(
        db_session,
        account_id=test_user.account_id,
        start=NOW - timedelta(days=1),
        end=NOW + timedelta(days=1),
    )
    assert [(r.bucket, r.request_count) for r in rows if r.section == "model"] == [
        (new, 3)
    ]


def test_a_name_that_moved_between_built_ins_stays_with_the_renamed_one(
    db_session: Session, test_user: models.User, built_in: models.AIModel
) -> None:
    """The retired row that used the name earlier has its history shown with it."""
    retired = _model(db_session, None, "oldhost/legacy", enabled=False)
    _use(db_session, test_user, OLD, retired.id)
    names = db_session.query(usage_alias(db_session, test_user.account_id)).filter(
        models.ApiUsage.account_id == test_user.account_id
    )
    assert names.all() == [(NEW,)]


def test_an_own_model_under_the_old_name_keeps_its_usage(
    db_session: Session, test_user: models.User, built_in: models.AIModel
) -> None:
    own = _model(db_session, test_user.account_id, OLD)
    _use(db_session, test_user, OLD, own.id)
    _use(db_session, test_user, OLD, built_in.id)
    alias = usage_alias(db_session, test_user.account_id)
    rows = db_session.query(models.ApiUsage.ai_model_id, alias).filter(
        models.ApiUsage.account_id == test_user.account_id
    )
    assert dict(rows.all()) == {own.id: OLD, built_in.id: NEW}
    window: dict[str, Any] = {
        "account_id": str(test_user.account_id),
        "start": NOW - timedelta(days=1),
        "end": NOW + timedelta(days=1),
    }
    for name in (OLD, NEW):
        assert spend_groups.count_traffic(db_session, model_alias=name, **window) == 1
    # A budget says no model id. The name now means the account's own model.
    assert equivalent_aliases(db_session, test_user.account_id, OLD) == [OLD]
    assert equivalent_aliases(db_session, test_user.account_id, NEW) == [NEW]


def test_another_accounts_rename_is_invisible(
    db_session: Session, test_user: models.User
) -> None:
    from preloop.models.crud import crud_account

    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    _model(db_session, other.id, NEW, [OLD])
    assert alias_renames(db_session, test_user.account_id) == []


def test_without_a_rename_queries_stay_as_they_were(
    db_session: Session, test_user: models.User
) -> None:
    _model(db_session, None, NEW)
    assert usage_alias(db_session, test_user.account_id) is models.ApiUsage.model_alias
    assert equivalent_aliases(db_session, test_user.account_id, OLD) == [OLD]
