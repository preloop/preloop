"""Reviewed budget configuration, projected crossings and delivery."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    budget_notice,
    console_inbox,
    console_preference,
    crud_account,
    crud_ai_model,
    crud_user,
)
from preloop.models.crud.budget import (
    crud_budget_policy,
    crud_budget_spend,
    get_period_start,
)
from preloop.services import budget_delivery
from preloop.services import model_gateway_budget_enforcer as gateway
from preloop.services.configuration_gating import register_configuration_authorizer
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from tests.api.endpoints import test_core_budget_configuration as core

budget_client = core.budget_client

ROOT = "/api/v1/budget"


def draft(**fields: Any) -> dict[str, Any]:
    """Build an account policy with editable amounts."""
    return dict(subject_type="account", period="monthly") | fields


@pytest.mark.parametrize("choice", [None, False])
@pytest.mark.parametrize("soft,hard", [(0, 5), (5, 5), (0, 0), (0, None)])
def test_classic_limit_round_trip(
    budget_client: Any,
    db_session: Session,
    choice: bool | None,
    soft: float,
    hard: float | None,
) -> None:
    """Classic accepts zero and equal amounts before and after choosing Classic."""
    client, _, user = budget_client
    prefs = console_preference.get(db_session, user)
    assert prefs.frame and prefs.frame.new_console is True
    if choice is None:
        db_session.delete(prefs.frame)
        db_session.flush()
    else:
        console_preference.update(
            db_session, user, revision=prefs.revision, changes={"new_console": choice}
        )
    fields = dict(
        soft_limit_usd=soft,
        hard_limit_usd=hard,
        notify_on_soft=False,
        notify_on_hard=False,
        notification_user_ids=None,
        notification_team_ids=None,
        notification_emails=None,
    )
    created = client.post(
        ROOT + "/policies",
        json=draft(
            subject_type="global", subject_id="global", model_alias=None, **fields
        ),
    )
    assert created.status_code == 200, created.text
    assert fields.items() <= created.json().items()
    path = ROOT + "/policies/" + created.json()["id"]
    fields.update(soft_limit_usd=5 if soft == 0 else 0, hard_limit_usd=5)
    changed = client.put(path, json=fields)
    assert changed.status_code == 200, changed.text
    assert fields.items() <= client.get(ROOT + "/policies").json()[0].items()


@pytest.mark.parametrize("soft", [0, 5, 6])
def test_existing_legacy_limit_partial_edit_and_retirement(
    budget_client: Any, db_session: Session, soft: float
) -> None:
    """Editing recipients or removing thresholds preserves independent flags."""
    client, account, user = budget_client
    register_configuration_authorizer(lambda *_: None)
    policy = crud_budget_policy.create(
        db_session,
        obj_in=draft(
            account_id=account.id,
            soft_limit_usd=soft,
            hard_limit_usd=5,
            notify_on_soft=True,
            notify_on_hard=True,
        ),
    )
    path = ROOT + "/policies/" + str(policy.id)
    recipients = [str(user.id)]
    changed = client.put(path, json={"notification_user_ids": recipients})
    assert changed.status_code == 200, changed.text
    assert changed.json()["soft_limit_usd"] == soft
    assert changed.json()["hard_limit_usd"] == 5
    assert not policy.reviewed_delivery
    for field in ("soft_limit_usd", "hard_limit_usd"):
        retired = client.put(path, json={field: None})
        assert retired.status_code == 200, retired.text
        assert retired.json()[field] is None
        assert retired.json()["notify_on_soft"] and retired.json()["notify_on_hard"]
        assert retired.json()["notification_user_ids"] == recipients
    assert retired.json()["soft_limit_usd"] is None
    assert client.delete(path).status_code == 200


def test_classic_alert_switches_and_recipient_access(budget_client: Any) -> None:
    """Classic can save independent switches but still checks explicit recipients."""
    client, _, user = budget_client
    body = draft(hard_limit_usd=5, notify_on_hard=True)
    assert client.post(ROOT + "/policies", json=body).status_code == 402
    register_configuration_authorizer(lambda *_: None)
    # The session form enables hard alerts with no explicit recipients.
    created = client.post(ROOT + "/policies", json=body)
    assert created.status_code == 200, created.text
    assert created.json()["notify_on_hard"]
    assert created.json()["notification_user_ids"] is None
    path = ROOT + "/policies/" + created.json()["id"]
    for field in ("notification_user_ids", "notification_team_ids"):
        assert client.put(path, json={field: [str(uuid4())]}).status_code == 400
    assert (
        client.put(path, json={"notification_emails": ["invalid"]}).status_code == 422
    )
    changed = client.put(
        path, json={"notify_on_soft": True, "notification_user_ids": [str(user.id)]}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["notify_on_soft"] and changed.json()["soft_limit_usd"] is None
    review = client.post(ROOT + "/review", json=dict(body, without_warning=True))
    assert review.status_code == 422
    register_configuration_authorizer(None)
    assert client.put(path, json={"hard_limit_usd": 6}).status_code == 402


@pytest.mark.parametrize("activation", [{"hard_limit_usd": 0}, {"soft_limit_usd": 5}])
def test_classic_rechecks_dormant_alerts_on_activation(
    budget_client: Any, db_session: Session, activation: dict[str, int]
) -> None:
    """An inactive recipient blocks reactivation but permits retirement."""
    client, account, _ = budget_client
    register_configuration_authorizer(lambda *_: None)
    inactive = crud_user.create(
        db_session,
        obj_in=dict(
            account_id=account.id,
            username="inactive-" + uuid4().hex,
            email=uuid4().hex + "@example.com",
            hashed_password="test",
            is_active=False,
        ),
    )
    unreachable = draft(
        soft_limit_usd=0,
        notify_on_soft=True,
        notify_on_hard=True,
        notification_user_ids=[str(inactive.id)],
    )
    assert client.post(ROOT + "/policies", json=unreachable).status_code == 422
    dormant = crud_budget_policy.create(
        db_session,
        obj_in=dict(
            unreachable, account_id=account.id, notification_user_ids=[inactive.id]
        ),
    )
    path = ROOT + "/policies/" + str(dormant.id)
    assert client.put(path, json=activation).status_code == 422
    assert client.put(path, json={"soft_limit_usd": None}).status_code == 200


@pytest.mark.parametrize("soft", [-1, "NaN", "Infinity", 6])
def test_classic_checks_new_warning_against_stored_limit(
    budget_client: Any, soft: float | str
) -> None:
    """New amounts must be finite, nonnegative and ordered on either write."""
    client, _, _ = budget_client
    body = draft(hard_limit_usd=5)
    invalid = {"soft_limit_usd": soft}
    assert client.post(ROOT + "/policies", json=body | invalid).status_code == 422
    policy = client.post(ROOT + "/policies", json=body).json()
    path = ROOT + "/policies/" + policy["id"]
    assert client.put(path, json=invalid).status_code == 422
    assert client.get(ROOT + "/policies").json()[0]["soft_limit_usd"] is None


def test_reviewed_limits_stay_strict_on_both_routes(budget_client: Any) -> None:
    """Reviewing a legacy policy transfers it to strict validation on confirmation."""
    client, _, user = budget_client
    register_configuration_authorizer(lambda *_: None)
    body = draft(soft_limit_usd=5, hard_limit_usd=5)
    created = client.post(ROOT + "/policies", json=body)
    assert created.status_code == 200, created.text
    row = client.get(ROOT + "/page").json()["items"][0]
    body.update(policy_id=row["id"], version=row["version"])
    assert client.post(ROOT + "/review", json=body).status_code == 422
    body.update(
        soft_limit_usd=4, notify_on_soft=True, notification_user_ids=[str(user.id)]
    )
    token = client.post(ROOT + "/review", json=body).json()["token"]
    confirmed = client.post(ROOT + "/review", json=dict(body, token=token))
    assert confirmed.status_code == 200, confirmed.text
    path = ROOT + "/policies/" + row["id"]
    invalid_edits: list[dict[str, Any]] = [
        {"soft_limit_usd": 0},
        {"soft_limit_usd": 5, "reviewed_delivery": False},
        {"soft_limit_usd": None},
        {"notification_user_ids": []},
    ]
    for patch in invalid_edits:
        assert client.put(path, json=patch).status_code == 422
    assert client.get(ROOT + "/policies").json()[0]["soft_limit_usd"] == 4


@pytest.mark.parametrize(
    ("soft", "hard", "valid"),
    [
        (0, None, False),
        (1, None, True),
        (None, None, False),
        (1, 1, False),
        (2, 1, False),
        (1, 0, False),
        (None, 0, True),
        (-1, 2, False),
        (1, 2, True),
        (None, 4, False),
    ],
)
def test_review_thresholds(
    budget_client: Any, soft: float | None, hard: float | None, valid: bool
) -> None:
    """Zero stops and warnings without a stop have different rules."""
    client, _, _ = budget_client
    response = client.post(
        ROOT + "/review", json=draft(soft_limit_usd=soft, hard_limit_usd=hard)
    )
    assert response.status_code == (200 if valid else 422), response.text


def test_preview_drift_and_paging(budget_client: Any, db_session: Session) -> None:
    """Confirm the reviewed revision only and independently page and count it."""
    client, account, _ = budget_client
    body = draft(soft_limit_usd=8, hard_limit_usd=10)
    review = client.post(ROOT + "/review", json=body).json()
    assert client.get(ROOT + "/count").json() == {"matched": 0, "total": 0}
    assert (
        client.post(
            ROOT + "/review",
            json={**body, "token": review["token"], "hard_limit_usd": 20},
        ).status_code
        == 409
    )
    saved = client.post(
        ROOT + "/review", json={**body, "token": review["token"]}
    ).json()["saved"]
    assert client.post(ROOT + "/review", json=body).json()["conflict"] == saved["id"]
    crud_budget_policy.create_many(
        db_session,
        rows=[
            dict(
                account_id=account.id,
                subject_type="account",
                period="daily",
                model_alias=f"review-{i}",
                hard_limit_usd=1,
            )
            for i in range(60)
        ],
    )
    assert client.get(ROOT + "/count?q=review").json() == {"matched": 60, "total": 61}
    first = client.get(ROOT + "/page?sort=-spend").json()
    second = client.get(
        ROOT + "/page", params={"cursor": first["nextCursor"], "sort": "-spend"}
    ).json()
    assert len(first["items"]) == 50
    assert len({r["id"] for r in first["items"] + second["items"]}) == 61
    assert client.get(ROOT + "/count?state=Warning").json()["matched"] == 0


def test_review_legacy_model_budget(budget_client: Any, db_session: Session) -> None:
    """Detect an existing model limit and normalize it only on confirmation."""
    client, account, _ = budget_client
    model = crud_ai_model.create_with_account(
        db_session,
        account_id=str(account.id),
        obj_in=dict(
            name="Review model",
            provider_name="openai",
            model_identifier="review",
            meta_data={"gateway": {"enabled": True, "model_alias": "review"}},
        ),
    )
    policy = crud_budget_policy.create(
        db_session,
        obj_in=dict(
            account_id=account.id,
            subject_type="ai_model",
            subject_id=model.id,
            period=models.BudgetPeriod.monthly,
            hard_limit_usd=1,
        ),
    )
    body = draft(subject_type="ai_model", subject_id=str(model.id), hard_limit_usd=0)
    assert client.post(ROOT + "/review", json=body).json()["conflict"] == str(policy.id)
    row = client.get(ROOT + "/page").json()["items"][0]
    body.update(policy_id=row["id"], version=row["version"])
    review = client.post(ROOT + "/review", json=body).json()
    assert review["conflict"] is None
    saved = client.post(
        ROOT + "/review", json={**body, "token": review["token"]}
    ).json()["saved"]
    assert saved["id"] == row["id"]
    assert saved["subject_type"] == "account"
    assert saved["subject_id"] is None
    assert saved["model_alias"] == "review"
    assert saved["hard_limit_usd"] == 0


def test_budget_names_what_the_reader_may_see(
    budget_client: Any, db_session: Session
) -> None:
    """A hosted model has a name on every account, another account's has not."""
    client, account, _ = budget_client
    stranger = models.Account(organization_name="Example stranger")
    db_session.add(stranger)
    db_session.flush()

    def limit(name: str, owner: Any) -> str:
        model = models.AIModel(
            account_id=owner,
            name=name,
            provider_name="openai",
            model_identifier=name,
        )
        db_session.add(model)
        db_session.flush()
        policy = crud_budget_policy.create(
            db_session,
            obj_in=dict(
                account_id=account.id,
                subject_type="ai_model",
                subject_id=model.id,
                period=models.BudgetPeriod.monthly,
                hard_limit_usd=1,
            ),
        )
        return str(policy.id)

    hosted = limit("Hosted example", None)
    foreign = limit("Private example", stranger.id)
    page = client.get(ROOT + "/page")
    names = {row["id"]: row["name"] for row in page.json()["items"]}
    assert names == {hosted: "Hosted example", foreign: "Unavailable model"}
    assert "Private example" not in page.text


def test_immediate_and_test_delivery(
    budget_client: Any, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deliver a test once and retry failed channels without duplicating Inbox."""
    client, account, user = budget_client
    register_configuration_authorizer(lambda *_: None)
    now = datetime.now(UTC)
    period = models.BudgetPeriod.monthly
    crud_budget_spend.upsert_spend(
        db_session,
        account_id=account.id,
        subject_type="account",
        subject_id=None,
        model_alias=None,
        period=period,
        period_start=get_period_start(now, period),
        spend_increment_usd=8,
    )
    body = draft(soft_limit_usd=8, notify_on_soft=True)
    assert client.post(ROOT + "/review", json=body).status_code == 422
    body.update(notification_user_ids=[str(user.id), str(user.id)])
    review = client.post(ROOT + "/review", json=body).json()
    assert review["current"] == 8 and review["recipients"] == 1
    saved = client.post(
        ROOT + "/review", json={**body, "token": review["token"]}
    ).json()["saved"]
    path = ROOT + "/policies/" + saved["id"] + "/delivery?test_id=" + str(uuid4())
    calls = []

    def send(*args: Any, **kwargs: Any) -> bool:
        calls.append(args[1])
        return len(calls) > 1

    monkeypatch.setattr(budget_delivery.email, "email_is_configured", lambda: True)
    monkeypatch.setattr(budget_delivery.email, "send_email", send)
    budget_delivery.drain(db_session)
    assert client.post(path).status_code == 200
    assert client.post(path).status_code == 200
    summary = client.get(ROOT + "/page?state=Warning").json()["items"][0]
    assert not summary["receipts"] and not summary["notification_user_ids"]
    row = client.get(ROOT + "/page?policy=" + saved["id"]).json()["items"][0]
    assert row["current_spend_usd"] == 8
    assert sorted(r["email"] for r in row["receipts"]) == ["failed", "sent"]
    assert calls == ["Budget warning", "Test budget warning"]
    # A retry from the current period must not revive an older failure.
    policy = crud_budget_policy.get(db_session, saved["id"], account_id=str(account.id))
    assert policy
    budget_notice.enqueue(
        db_session,
        policy,
        start=get_period_start(now - timedelta(days=32), period),
        spent=9,
        projected=None,
        kinds=["warning"],
    )
    old = budget_notice.claim(db_session, now=datetime.now(UTC))
    assert old
    budget_notice.finish(db_session, old, "failed", "disabled")
    previous_attempt = old.next_attempt
    retry = path.split("?")[0]
    assert client.post(retry).status_code == 200
    assert client.post(retry).status_code == 200
    assert old.next_attempt == previous_attempt
    assert calls == ["Budget warning", "Test budget warning", "Budget warning"]
    entries = console_inbox._limit_entries(
        db_session, user, console_inbox.InboxAccess(view_cost=True), now
    )
    assert len(entries) == 2
    assert not console_inbox._limit_entries(
        db_session, user, console_inbox.InboxAccess(), now
    )
    assert not budget_notice.current(
        db_session,
        account_id=account.id,
        policies=crud_budget_policy.get_multi(db_session, account_id=account.id),
        now=now + timedelta(days=32),
    )


def test_gateway_equality_leap_and_reset(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repeated refusal still refuses, recording one linked warning and refusal."""
    assert gateway.budget_decision(0.1, 0.2, 0.3, 0.3) == (0.3, True, False)
    policy = crud_budget_policy.create(
        db_session,
        obj_in=draft(
            account_id=test_user.account_id,
            period="all_time",
            soft_limit_usd=8,
            hard_limit_usd=10,
            reviewed_delivery=True,
            notify_on_soft=True,
            notify_on_hard=True,
            notification_user_ids=[test_user.id],
        ),
    )
    model = models.AIModel(
        id=uuid4(),
        account_id=test_user.account_id,
        provider_name="openai",
        model_identifier="example",
        meta_data={"gateway": {"enabled": True}},
    )
    auth = ModelGatewayAuthContext(token="fixture", user=test_user)
    enforcer = gateway.ModelGatewayBudgetEnforcer()
    for _ in range(2):
        monkeypatch.setattr(
            gateway, "_estimate_request_cost_with_optional_override", lambda *_: 11
        )
        with pytest.raises(ModelGatewayAPIError):
            enforcer.enforce_or_raise(db_session, auth, model, {"model": "example"})
    records = budget_notice.current(
        db_session,
        account_id=test_user.account_id,
        policies=[policy],
        now=datetime.now(UTC),
    )[policy.id]
    assert {r.kind for r in records} == {"warning", "refusal"}
    assert len(records) == 2 and len({r.crossing_id for r in records}) == 1
    assert all(
        r.refused and r.advance_impossible and r.projected == 11 for r in records
    )


def test_parallel_crossing_and_utc_reset(db_engine: Any) -> None:
    """Two independent commits contend on one crossing, then a new day re-arms it."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from preloop.models.crud import crud_account

    start = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(db_engine) as db:
        account = crud_account.create(db, obj_in={"organization_name": "Budget test"})
        account_id = account.id
        policy = crud_budget_policy.create(
            db,
            obj_in=draft(
                account_id=account_id,
                period="daily",
                soft_limit_usd=1,
                reviewed_delivery=True,
                notify_on_soft=True,
                notification_emails=["alerts@example.com"],
            ),
        )
        policy_id = policy.id
        barrier = Barrier(2)

        def cross() -> None:
            """Race the same projected equality in a different session."""
            with Session(db_engine) as worker, worker.begin():
                p = crud_budget_policy.get(worker, id=policy_id, account_id=account_id)
                assert p
                barrier.wait(timeout=10)
                budget_notice.enqueue(
                    worker, p, start=start, spent=0, projected=1, kinds=["warning"]
                )

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(cross) for _ in range(2)]
                for task in tasks:
                    task.result(timeout=15)

            def count(now: datetime) -> int:
                """Count only the active period."""
                return len(
                    budget_notice.current(
                        db, account_id=account_id, policies=[policy], now=now
                    ).get(policy_id, [])
                )

            assert count(start) == 1
            tomorrow = start + timedelta(days=1)
            assert count(tomorrow) == 0
            budget_notice.enqueue(
                db, policy, start=tomorrow, spent=0, projected=1, kinds=["warning"]
            )
            db.commit()
            assert count(tomorrow) == 1
        finally:
            crud_account.delete(db, id=account_id)


def test_advance_warning_precedes_refusal(
    budget_client: Any, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hard equality fits, the first warning remains distinct from a later refusal."""
    client, account, user = budget_client
    policy = crud_budget_policy.create(
        db_session,
        obj_in=draft(
            account_id=account.id,
            soft_limit_usd=8,
            hard_limit_usd=10,
            reviewed_delivery=True,
            notify_on_soft=True,
            notify_on_hard=True,
            notification_user_ids=[user.id],
        ),
    )
    model = models.AIModel(
        id=uuid4(),
        account_id=account.id,
        provider_name="openai",
        model_identifier="example",
        meta_data={"gateway": {"enabled": True}},
    )
    auth = ModelGatewayAuthContext(token="fixture", user=user)
    enforcer = gateway.ModelGatewayBudgetEnforcer()

    def attempt(cost: float | None) -> str | None:
        """Exercise the gateway without calling a provider."""
        monkeypatch.setattr(
            gateway, "_estimate_request_cost_with_optional_override", lambda *_: cost
        )
        return enforcer.enforce_or_raise(db_session, auth, model, {"model": "example"})

    path = ROOT + "/page?policy=" + str(policy.id)
    assert attempt(7.99) is None
    assert not client.get(path).json()["items"][0]["receipts"]
    assert attempt(8) is None
    assert attempt(10) is None
    with pytest.raises(ModelGatewayAPIError):
        attempt(10.01)
    receipts = client.get(path).json()["items"][0]["receipts"]
    assert sorted((r["kind"], r["projected"]) for r in receipts) == [
        ("refusal", 10.01),
        ("warning", 8),
    ]
    assert not any(r["advance_impossible"] for r in receipts)
    assert client.get(ROOT + "/count?state=Refused").json()["matched"] == 1
    monkeypatch.setattr(enforcer, "_alert_unpriced_model", lambda *args, **kwargs: None)
    assert attempt(None)
    assert client.get(path).json()["items"][0]["gaps"]
    monkeypatch.setattr(
        "preloop.api.endpoints.budget.user_holds_permission", lambda *_: False
    )
    assert not client.get(path).json()["items"][0]["notification_user_ids"]


def test_preview_samples_are_bounded_and_do_not_dispatch(
    budget_client: Any, db_session: Session
) -> None:
    """Preview at most five matching, recent calls using the gateway boundary."""
    from preloop.models.crud import crud_api_usage

    client, account, _ = budget_client
    for _ in range(6):
        crud_api_usage.log_gateway_request(
            db_session,
            account_id=str(account.id),
            endpoint="/openai/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.01,
            estimated_cost=1,
            cost_source="model_config",
        )
    proposal = draft(soft_limit_usd=5, hard_limit_usd=7, sample_usd=1.01)
    response = client.post(ROOT + "/review", json=proposal)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["current"] == 6 and result["sample_refused"]
    assert result["samples"] == [dict(cost=1, refused=False)] * 5
    assert client.get(ROOT + "/count").json()["total"] == 0


@pytest.mark.parametrize("soft,hard", [(8, None), (0, 8), (8, 8)])
def test_legacy_recipients_keep_one_sender_until_reviewed(
    budget_client: Any,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    soft: float,
    hard: float | None,
) -> None:
    """Only confirming a reviewed change transfers delivery from the extension."""
    client, account, user = budget_client
    register_configuration_authorizer(lambda *_: None)
    body = draft(
        soft_limit_usd=soft,
        hard_limit_usd=hard,
        notify_on_soft=True,
        notify_on_hard=hard is not None,
        notification_user_ids=[str(user.id)],
    )
    existing = client.post(ROOT + "/policies", json=body)
    assert existing.status_code == 200
    policy_id = existing.json()["id"]
    path = ROOT + "/page?policy=" + policy_id
    item = client.get(path).json()["items"][0]
    assert not item["receipts"]
    proposal = dict(
        body,
        policy_id=policy_id,
        version=item["version"],
        soft_limit_usd=8,
        hard_limit_usd=None,
        notify_on_hard=False,
    )
    review = client.post(ROOT + "/review", json=proposal).json()
    assert review["recipients"] == 1
    assert not client.get(path).json()["items"][0]["receipts"]

    model = models.AIModel(
        id=uuid4(),
        account_id=account.id,
        provider_name="openai",
        model_identifier="example",
        meta_data={"gateway": {"enabled": True}},
    )
    auth = ModelGatewayAuthContext(token="fixture", user=user)
    enforcer = gateway.ModelGatewayBudgetEnforcer()
    calls: list[str] = []
    monkeypatch.setattr(
        enforcer, "_notify_budget_limit", lambda **kw: calls.append(kw["limit_type"])
    )
    cost = 8
    monkeypatch.setattr(
        gateway, "_estimate_request_cost_with_optional_override", lambda *_: cost
    )
    # Legacy alerts fire strictly above a positive soft amount. Equality fits.
    enforcer.enforce_or_raise(db_session, auth, model, {"model": "example"})
    assert not calls
    cost = 9
    if hard is not None:
        with pytest.raises(ModelGatewayAPIError):
            enforcer.enforce_or_raise(db_session, auth, model, {"model": "example"})
        assert calls == (["soft", "hard"] if soft else ["hard"])
    else:
        enforcer.enforce_or_raise(db_session, auth, model, {"model": "example"})
        assert calls == ["soft"]
    assert not client.get(path).json()["items"][0]["receipts"]
    calls.clear()
    confirmed = client.post(
        ROOT + "/review", json=dict(proposal, token=review["token"])
    )
    assert confirmed.status_code == 200
    for _ in range(2):
        enforcer.enforce_or_raise(db_session, auth, model, {"model": "example"})
    assert not calls
    receipts = client.get(path).json()["items"][0]["receipts"]
    assert [row["kind"] for row in receipts] == ["warning"]


def test_a_budget_says_whether_its_target_can_be_opened(
    budget_client: Any, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removed target and another account's give the same answer."""
    client, account, user = budget_client
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})

    def agent(owner: Any, name: str) -> models.ManagedAgent:
        row = models.ManagedAgent(
            account_id=owner,
            display_name=name,
            agent_kind="codex",
            session_source_type="codex",
            session_source_id=str(uuid4()),
            lifecycle_updated_at=datetime.now(UTC).replace(tzinfo=None),
            last_seen_at=datetime.now(UTC).replace(tzinfo=None),
        )
        db_session.add(row)
        db_session.flush()
        return row

    own, foreign = agent(account.id, "Docs writer"), agent(other.id, "Other agent")
    targets = {"own": own.id, "foreign": foreign.id, "removed": uuid4()}
    policies = {
        name: crud_budget_policy.create(
            db_session,
            obj_in=draft(
                account_id=account.id,
                subject_type="managed_agent",
                subject_id=target,
                hard_limit_usd=5,
            ),
        ).id
        for name, target in targets.items()
    }
    whole = crud_budget_policy.create(
        db_session, obj_in=draft(account_id=account.id, hard_limit_usd=5)
    )

    def rows() -> dict[str, dict[str, Any]]:
        reply = client.get(ROOT + "/page")
        assert reply.status_code == 200, reply.text
        assert "Other agent" not in reply.text
        return {item["id"]: item for item in reply.json()["items"]}

    found = rows()
    assert found[str(whole.id)]["target_available"] is True
    assert found[str(policies["own"])]["target_available"] is True
    own_ids = ("id", "subject_id", "version", "created_at", "updated_at")
    foreign_row, removed_row = (
        {k: v for k, v in found[str(policies[name])].items() if k not in own_ids}
        for name in ("foreign", "removed")
    )
    assert foreign_row == removed_row
    assert foreign_row["target_available"] is False
    assert foreign_row["name"] == "Unavailable agent"

    # Without the right to view agents there is no page to open either.
    from preloop.api.endpoints import budget

    monkeypatch.setattr(
        budget, "user_holds_permission", lambda db, person, name: name != "view_agents"
    )
    assert rows()[str(policies["own"])]["target_available"] is False
