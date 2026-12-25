"""Alert-only budgets on the API-equivalent estimate of usage."""

from datetime import UTC, datetime, timedelta
from typing import Any, Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    budget_notice,
    console_inbox,
    crud_api_key,
    crud_api_usage,
    crud_managed_agent,
    crud_user,
)
from preloop.models.crud.budget import (
    crud_budget_policy,
    crud_budget_spend,
    get_period_start,
)
from preloop.plugins import account_hooks
from preloop.schemas.usage_import import UsageImportEvent, UsageIngestRecord
from preloop.services import budget_delivery, usage_import
from preloop.services.configuration_gating import register_configuration_authorizer
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import ModelGatewayBudgetEnforcer
from tests.api.endpoints import test_core_budget_configuration as core

budget_client = core.budget_client
Client = tuple[TestClient, models.Account, models.User]

ROOT = "/api/v1/budget"
MODEL = "claude-sonnet-4-5"
BASIS = "api_equivalent_estimate"


@pytest.fixture
def advanced(budget_client: Client) -> Iterator[Client]:
    """Allow user budgets and routed alerts, as the RBAC plugin does."""
    register_configuration_authorizer(lambda *_: None)
    yield budget_client
    register_configuration_authorizer(None)


@pytest.fixture
def mail(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Collect ``(address, subject, body)`` instead of sending."""
    sent: list[tuple[str, str, str]] = []

    def send(to: str, subject: str, body: str, **_: Any) -> bool:
        sent.append((to, subject, body))
        return True

    monkeypatch.setattr(budget_delivery.email, "email_is_configured", lambda: True)
    monkeypatch.setattr(budget_delivery.email, "send_email", send)
    return sent


def _person(db: Session, account_id: Any, name: str = "jane") -> models.User:
    """Create an active member."""
    unique = uuid4().hex[:8]
    return crud_user.create(
        db,
        obj_in=dict(
            account_id=account_id,
            username=f"{name}{unique}",
            email=f"{name}{unique}@example.com",
            hashed_password="x",
            is_active=True,
        ),
    )


def _agent(
    db: Session, owner: models.User, kind: str = "claude_code"
) -> models.ManagedAgent:
    """Register an agent owned by one person."""
    agent = crud_managed_agent.upsert_from_runtime_session(
        db,
        account_id=owner.account_id,
        runtime_session_id=None,
        session_source_type="desktop_agent",
        session_source_id="ws-" + uuid4().hex,
        display_name="Synthetic agent",
        agent_kind=kind,
    )
    agent.owner_user_id = owner.id
    db.flush()
    return agent


def _call(
    db: Session,
    agent: models.ManagedAgent,
    *,
    metered: float = 0.0,
    equivalent: float | None = None,
    **extra: Any,
) -> None:
    """Record one gateway call; ``equivalent`` makes it a subscription call."""
    crud_api_usage.log_gateway_request(
        db,
        endpoint="/anthropic/v1/messages",
        method="POST",
        status_code=200,
        duration=1.2,
        account_id=str(agent.account_id),
        managed_agent_id=str(agent.id),
        model_alias=MODEL,
        provider_name="anthropic",
        prompt_tokens=182_000,
        completion_tokens=9_400,
        estimated_cost=metered,
        cost_source="subscription" if equivalent is not None else "catalog",
        meta_data={"api_equivalent_cost": equivalent, **extra},
    )


def _body(subject: Any, kind: str = "user", **fields: Any) -> dict[str, Any]:
    """Describe a monthly estimate budget."""
    return (
        dict(
            subject_type=kind,
            subject_id=str(subject),
            period="monthly",
            basis=BASIS,
            soft_limit_usd=50,
        )
        | fields
    )


def _spend(db: Session, policy: Any, kind: str) -> float:
    """Read one subject's current monthly bucket."""
    period = models.BudgetPeriod.monthly
    return crud_budget_spend.get_spend(
        db,
        policy.account_id,
        kind,
        policy.id,
        None,
        period,
        get_period_start(datetime.now(UTC), period),
    )


def _tick(db: Session) -> None:
    """Run one pass of the delivery worker."""
    budget_notice.enqueue_estimate_crossings(db, now=datetime.now(UTC))
    budget_delivery.drain(db)


def test_subscription_agent_crossing_sends_one_message(
    advanced: Client, db_session: Session, mail: list[tuple[str, str, str]]
) -> None:
    """A subscription seat crosses once and its recipient hears once."""
    client, account, admin = advanced
    owner = _person(db_session, account.id)
    agent = _agent(db_session, owner)
    body = _body(
        owner.id, notify_on_soft=True, notification_user_ids=[str(admin.id)] * 2
    )
    created = client.post(ROOT + "/policies", json=body)
    assert created.status_code == 200, created.text
    assert created.json()["subject_type"] == "user"
    assert created.json()["basis"] == BASIS
    _call(db_session, agent, equivalent=31.4)
    _tick(db_session)
    assert mail == []
    for _ in range(4):
        _call(db_session, agent, equivalent=12.75)
        _tick(db_session)
    assert len(mail) == 1
    address, subject, text = mail[0]
    assert address == admin.email
    assert subject == "Estimated usage passed your warning"
    assert "Basis: estimate" in text and "not a bill" in text
    assert "$56.90 of estimated usage" in text and "warning at $50.00" in text
    assert owner.username in text and "Current spend" not in text

    row = client.get(ROOT + "/page?policy=" + created.json()["id"]).json()["items"][0]
    assert row["state"] == "Warning" and row["scope"] == "user"
    assert row["name"] == owner.username
    assert row["current_estimate_usd"] == pytest.approx(82.4)
    assert row["current_spend_usd"] is None
    assert [r["kind"] for r in row["receipts"]] == ["warning"]
    entry = console_inbox._limit_entries(
        db_session,
        admin,
        console_inbox.InboxAccess(view_cost=True),
        datetime.now(UTC),
    )[0]
    assert "estimated usage budget reached its warning" in entry.title
    assert "not a bill" in entry.detail
    assert entry.evidence["basis"] == BASIS
    assert entry.evidence["subject_type"] == "user"


def test_next_period_alerts_again_and_a_late_crossing_is_kept(
    advanced: Client, db_session: Session, mail: list[tuple[str, str, str]]
) -> None:
    """One alert per period, including usage recorded just before the reset."""
    _, account, admin = advanced
    owner = _person(db_session, account.id)
    policy = crud_budget_policy.create(
        db_session,
        obj_in=dict(
            account_id=account.id,
            subject_type="user_estimate",
            subject_id=owner.id,
            period="daily",
            soft_limit_usd=20,
            notify_on_soft=True,
            notification_user_ids=[admin.id],
            reviewed_delivery=True,
        ),
    )
    policy.created_at = policy.updated_at = datetime(2026, 11, 1, tzinfo=UTC)
    db_session.flush()
    daily = models.BudgetPeriod.daily
    for day, amount in ((10, 24.5), (11, 21.0)):
        crud_budget_spend.upsert_spend(
            db_session,
            account.id,
            "user_estimate",
            owner.id,
            None,
            daily,
            datetime(2026, 11, day, tzinfo=UTC),
            amount,
        )
    # Just after midnight: both the closed day and the new one have crossed.
    after = datetime(2026, 11, 11, 0, 0, 30, tzinfo=UTC)
    assert budget_notice.enqueue_estimate_crossings(db_session, now=after) == 2
    assert budget_notice.enqueue_estimate_crossings(db_session, now=after) == 0
    budget_delivery.drain(db_session)
    assert len(mail) == 2
    # A budget edited after a period ended never alerts on that period.
    policy.soft_limit_usd = 10
    policy.updated_at = datetime(2026, 11, 13, 0, 0, 10, tzinfo=UTC)
    crud_budget_spend.upsert_spend(
        db_session,
        account.id,
        "user_estimate",
        owner.id,
        None,
        daily,
        datetime(2026, 11, 12, tzinfo=UTC),
        15,
    )
    later = datetime(2026, 11, 13, 0, 1, tzinfo=UTC)
    assert budget_notice.enqueue_estimate_crossings(db_session, now=later) == 0


@pytest.mark.parametrize("stop", [{"hard_limit_usd": 80}, {"notify_on_hard": True}])
def test_stop_options_are_refused_on_every_write(
    advanced: Client, stop: dict[str, Any]
) -> None:
    """An estimate can never stop a request, whichever route asks."""
    client, _, admin = advanced
    body = _body(admin.id)
    for path in ("/policies", "/review"):
        refused = client.post(ROOT + path, json=body | stop)
        assert refused.status_code == 422, refused.text
        assert "can only alert" in refused.json()["detail"]
    saved = client.post(ROOT + "/policies", json=body).json()
    changed = client.put(ROOT + "/policies/" + saved["id"], json=stop)
    assert changed.status_code == 422
    assert "can only alert" in changed.json()["detail"]
    raised = client.put(ROOT + "/policies/" + saved["id"], json={"soft_limit_usd": 75})
    assert raised.status_code == 200, raised.text
    assert raised.json()["soft_limit_usd"] == 75


@pytest.mark.parametrize("kind", ["account", "managed_agent", "api_key", "ai_model"])
def test_only_people_and_teams_have_estimate_budgets(
    advanced: Client, kind: str
) -> None:
    """Other subjects are refused by name."""
    client, _, _ = advanced
    body = _body(uuid4(), kind)
    refused = client.post(ROOT + "/policies", json=body)
    assert refused.status_code == 400
    assert "a user or a team" in refused.json()["detail"]


def test_estimate_budgets_need_the_same_plan_as_user_budgets(
    budget_client: Client,
) -> None:
    """The basis does not open a user or team budget to an account without it."""
    client, _, admin = budget_client
    for kind in ("user", "team"):
        body = _body(admin.id, kind)
        assert client.post(ROOT + "/policies", json=body).status_code == 402
    register_configuration_authorizer(lambda *_: None)
    saved = client.post(ROOT + "/policies", json=_body(admin.id)).json()
    register_configuration_authorizer(None)
    path = ROOT + "/policies/" + saved["id"]
    assert client.put(path, json={"soft_limit_usd": 9}).status_code == 402


def test_metered_budget_on_the_same_person_is_unaffected(
    advanced: Client, db_session: Session, mail: list[tuple[str, str, str]]
) -> None:
    """Subscription usage never reaches the metered number, nor its limit."""
    client, account, admin = advanced
    agent = _agent(db_session, admin)
    metered = client.post(
        ROOT + "/policies",
        json=_body(admin.id, basis="metered", soft_limit_usd=5, hard_limit_usd=10),
    )
    assert metered.status_code == 200, metered.text
    estimate = client.post(
        ROOT + "/policies",
        json=_body(
            admin.id, notify_on_soft=True, notification_user_ids=[str(admin.id)]
        ),
    )
    assert estimate.status_code == 200, estimate.text
    _call(db_session, agent, metered=2.25)
    _call(db_session, agent, equivalent=64.0)
    _tick(db_session)
    assert len(mail) == 1

    listed = client.get(ROOT + "/policies").json()
    assert [p["id"] for p in listed] == [metered.json()["id"]]
    assert listed[0]["current_spend_usd"] == pytest.approx(2.25)
    assert listed[0]["current_estimate_usd"] is None
    both = client.get(ROOT + "/policies?subject_type=user&basis=all").json()
    assert not both
    both = client.get(
        ROOT + f"/policies?subject_type=user&subject_id={admin.id}&basis=all"
    ).json()
    assert {p["basis"]: p["current_estimate_usd"] for p in both} == {
        "metered": None,
        BASIS: pytest.approx(66.25),
    }
    directory = client.get(ROOT + "/directory").json()["items"]
    assert [p["id"] for p in directory] == [metered.json()["id"]]

    key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Agent key",
        account_id=account.id,
        user_id=admin.id,
        context_data={"managed_agent_id": str(agent.id)},
    )
    priced = models.AIModel(
        id=uuid4(),
        provider_name="anthropic",
        model_identifier=MODEL,
        meta_data={
            "gateway": {"enabled": True},
            "pricing": {"input_price_per_1k": 0.003, "output_price_per_1k": 0.015},
        },
    )
    auth = ModelGatewayAuthContext(token="t", user=admin, api_key=key)
    payload = {"model": MODEL, "messages": [{"role": "user", "content": "x"}]}
    # $66.25 of estimated usage is over both amounts. Only spend may refuse.
    assert (
        ModelGatewayBudgetEnforcer().enforce_or_raise(db_session, auth, priced, payload)
        is None
    )


def test_estimate_budgets_add_no_gateway_query(
    advanced: Client, db_session: Session
) -> None:
    """A gateway call runs the same statements with and without the budget."""
    client, _, admin = advanced
    agent = _agent(db_session, admin)

    def statements(**call: Any) -> list[str]:
        seen: list[str] = []

        def capture(_c: Any, _k: Any, statement: str, *_: Any) -> None:
            if not statement.startswith(("SAVEPOINT", "RELEASE")):
                seen.append(statement)

        db_session.refresh(agent)
        bind = db_session.get_bind()
        event.listen(bind, "before_cursor_execute", capture)
        try:
            _call(db_session, agent, **call)
        finally:
            event.remove(bind, "before_cursor_execute", capture)
        return seen

    _call(db_session, agent, metered=0.01)
    metered = statements(metered=1.5)
    subscription = statements(equivalent=1.5)
    assert len(subscription) <= len(metered)
    assert sum("budget_spend_activities" in s for s in metered) == 1
    assert not any("budget_policies" in s for s in metered + subscription)
    assert client.post(ROOT + "/policies", json=_body(admin.id)).status_code == 200
    assert len(statements(metered=1.5)) == len(metered)
    assert len(statements(equivalent=1.5)) == len(subscription)


def test_team_budget_sums_current_members(
    advanced: Client, db_session: Session, mail: list[tuple[str, str, str]]
) -> None:
    """A team crosses on its members' combined estimate, with no plugin."""
    client, account, admin = advanced
    assert account_hooks.get_budget_extension() is None
    jane, john, other = (
        _person(db_session, account.id, name) for name in ("jane", "john", "alex")
    )
    team = models.Team(account_id=account.id, name="Platform")
    db_session.add(team)
    db_session.flush()
    for person in (jane, john):
        db_session.add(models.TeamMembership(team_id=team.id, user_id=person.id))
    db_session.flush()
    body = _body(
        team.id, "team", notify_on_soft=True, notification_user_ids=[str(admin.id)]
    )
    review = client.post(ROOT + "/review", json=body)
    assert review.status_code == 200, review.text
    assert review.json()["basis"] == BASIS and review.json()["current"] == 0
    confirmed = client.post(
        ROOT + "/review", json=body | {"token": review.json()["token"]}
    )
    assert confirmed.status_code == 200, confirmed.text
    saved = confirmed.json()["saved"]
    _call(db_session, _agent(db_session, other), equivalent=90.0)
    _call(db_session, _agent(db_session, jane), equivalent=30.0)
    _tick(db_session)
    assert mail == []
    _call(db_session, _agent(db_session, john), equivalent=22.5)
    _tick(db_session)
    _tick(db_session)
    assert len(mail) == 1 and "Platform" in mail[0][2]
    row = client.get(ROOT + "/page?subject_type=team").json()["items"][0]
    assert row["name"] == "Platform" and row["subject_type"] == "team"
    assert row["current_estimate_usd"] == pytest.approx(52.5)
    assert row["state"] == "Warning"
    one = client.get(ROOT + "/directory", params={"policy_id": saved["id"]}).json()
    assert one["items"][0]["current_estimate_usd"] == pytest.approx(52.5)
    foreign = client.post(ROOT + "/policies", json=_body(uuid4(), "team"))
    assert foreign.status_code == 400
    assert client.delete(ROOT + "/policies/" + saved["id"]).status_code == 200


def _record(**fields: Any) -> UsageIngestRecord:
    """Build one pushed Cursor record."""
    return UsageIngestRecord.model_validate(
        dict(
            external_id=uuid4().hex,
            timestamp=datetime.now(UTC).isoformat(),
            model=MODEL,
            input_tokens=1_000_000,
            output_tokens=100_000,
            cost_basis="estimated",
        )
        | fields
    )


def _push(
    db: Session, agent: models.ManagedAgent, *records: UsageIngestRecord, **kw: Any
) -> None:
    """Send records through the ingest service."""
    usage_import.ingest_push_records(
        db,
        account_id=str(agent.account_id),
        user_id=None,
        agent=agent,
        records=list(records),
        source=kw.get("source", "cursor"),
    )


def test_cursor_usage_counts_once_and_only_as_an_estimate(
    advanced: Client, db_session: Session, mail: list[tuple[str, str, str]]
) -> None:
    """Cursor hooks alert; replays, exports and metered budgets add nothing."""
    client, _, admin = advanced
    agent = _agent(db_session, admin, "cursor")
    created = client.post(
        ROOT + "/policies",
        json=_body(
            admin.id,
            soft_limit_usd=4,
            notify_on_soft=True,
            notification_user_ids=[str(admin.id)],
        ),
    )
    assert created.status_code == 200, created.text
    record = _record(conversation_id="c-1")
    _push(db_session, agent, record)
    counted = _spend(db_session, admin, "user_estimate")
    # 1M input at $3 and 100k output at $15 per million.
    assert counted == pytest.approx(4.5)
    _tick(db_session)
    assert len(mail) == 1
    # A replay, a billing record of the same conversation and a file export.
    _push(db_session, agent, record)
    _push(
        db_session,
        agent,
        _record(conversation_id="c-1", cost_basis="reconciled", charged_cost="5.10"),
    )
    usage_import.ingest_events(
        db_session,
        account_id=str(agent.account_id),
        user_id=None,
        agent=agent,
        events=[
            UsageImportEvent(timestamp=record.timestamp, model=MODEL, cost_usd=5),
            UsageImportEvent(
                timestamp=record.timestamp + timedelta(seconds=1),
                model=MODEL,
                cost_usd=1,
            ),
        ],
        source="cursor",
    )
    assert _spend(db_session, admin, "user_estimate") == pytest.approx(counted)
    assert _spend(db_session, admin, "user") == 0


def test_export_counts_the_days_no_hook_covered(
    advanced: Client, db_session: Session
) -> None:
    """One export spans the days before and after the hook was installed."""
    _, _, admin = advanced
    agent = _agent(db_session, admin, "cursor")
    # Mid-month and midday, so every event shares one monthly bucket.
    hooked = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    _push(db_session, agent, _record(timestamp=hooked.isoformat()))

    def monthly() -> float:
        period = models.BudgetPeriod.monthly
        return crud_budget_spend.get_spend(
            db_session,
            admin.account_id,
            "user_estimate",
            admin.id,
            None,
            period,
            get_period_start(hooked, period),
        )

    assert monthly() == pytest.approx(4.5)
    usage_import.ingest_events(
        db_session,
        account_id=str(agent.account_id),
        user_id=None,
        agent=agent,
        events=[
            UsageImportEvent(timestamp=moment, model=MODEL, cost_usd=cost)
            for moment, cost in (
                (hooked - timedelta(days=6), 7.25),
                # The hook reports a call after it ran, never at the same time.
                (hooked - timedelta(minutes=4), 4.4),
                (hooked + timedelta(days=2), 3.5),
            )
        ],
        source="cursor",
    )
    assert monthly() == pytest.approx(4.5 + 7.25 + 3.5)


def test_export_only_cursor_usage_counts_included_requests(
    advanced: Client, db_session: Session
) -> None:
    """Usage a plan includes has no charge, so its tokens are priced."""
    _, _, admin = advanced
    agent = _agent(db_session, admin, "cursor")
    now = datetime.now(UTC)
    usage_import.ingest_events(
        db_session,
        account_id=str(agent.account_id),
        user_id=None,
        agent=agent,
        events=[
            UsageImportEvent(timestamp=now, model="claude-opus-4-5", cost_usd=2),
            UsageImportEvent(
                timestamp=now,
                model=MODEL,
                prompt_tokens=1_000_000,
                completion_tokens=0,
                cost_usd=0,
            ),
            UsageImportEvent(timestamp=now, model="composer", prompt_tokens=5_000),
        ],
        source="cursor",
    )
    assert _spend(db_session, admin, "user_estimate") == pytest.approx(5.0)
    _push(db_session, agent, _record(), source="codex")
    assert _spend(db_session, admin, "user_estimate") == pytest.approx(5.0)


def test_replay_and_test_message(
    advanced: Client, db_session: Session, mail: list[tuple[str, str, str]]
) -> None:
    """Preloop's own calls do not count, and a test says it is one."""
    client, _, admin = advanced
    agent = _agent(db_session, admin)
    _call(db_session, agent, equivalent=70.0, purpose="replay_validation")
    assert _spend(db_session, admin, "user_estimate") == 0
    saved = client.post(
        ROOT + "/policies",
        json=_body(
            admin.id, notify_on_soft=True, notification_user_ids=[str(admin.id)]
        ),
    ).json()
    sent = client.post(
        ROOT + f"/policies/{saved['id']}/delivery", params={"test_id": str(uuid4())}
    )
    assert sent.status_code == 200, sent.text
    _, subject, text = mail[0]
    assert subject == "Test: estimated usage warning"
    assert "This is a test" in text and "Basis: estimate" in text
