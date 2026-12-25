"""Check live and period findings independently, including optional coverage."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_briefing
from preloop.models import models
from preloop.models.crud import briefing_checks
from preloop.models.crud.budget import get_period_start
from preloop.plugins import account_hooks
from tests.api.test_briefing_traffic import ROOT
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _save
from tests.models.crud.test_overview_pulse import _audit

URL = ROOT + "compliance?range=7d"


def test_seven_checks(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Distinct agents over the hard threshold count only in hard."""
    _save(client, new_console=True)
    manager = console_briefing.get_plugin_manager()
    monkeypatch.setattr(
        manager,
        "get_enabled_features",
        lambda: {"features": {"runner_requirement_policy": True}},
    )
    monkeypatch.setattr(
        account_hooks,
        "get_runner_policy_provider",
        lambda: lambda *_: {"requirement": "required"},
    )
    runner = _seed(db_session, test_user, "runner")
    runner.registered_by_user_id = test_user.id
    runner.harness_inventory = {"entries": [{"governance": "ungoverned"}]}
    _seed(db_session, test_user, "candidate")
    _seed(db_session, test_user, "extension_check")
    now = datetime.now(UTC)
    for spend in (5, 10):
        agent = _seed(db_session, test_user, "agent")
        scope = {
            "account_id": test_user.account_id,
            "subject_type": "managed_agent",
            "subject_id": agent.id,
            "period": "daily",
        }
        db_session.add(
            models.BudgetPolicy(**scope, hard_limit_usd=10, soft_limit_usd=5)
        )
        db_session.add(
            models.BudgetSpendActivity(
                **scope,
                period_start=get_period_start(now, models.BudgetPeriod.daily),
                spend_usd=spend,
            )
        )
    _audit(db_session, test_user.account_id, "policy_deny", "denied", now)
    _audit(
        db_session,
        test_user.account_id,
        "policy_deny",
        "denied",
        now - timedelta(days=8),
    )
    _audit(
        db_session,
        test_user.account_id,
        "redaction_applied",
        "success",
        now,
        {"changed": 3},
    )
    db_session.flush()
    result = client.get(URL).json()
    assert result["headline"] == 7
    assert {row["id"]: row["value"] for row in result["items"]} == {
        "not-onboarded": 1,
        "outside-runner": 1,
        "unapproved-extensions": 1,
        "over-hard-budget": 1,
        "over-soft-budget": 1,
        "redactions": 3,
        "policy-blocks": 1,
    }

    def fail(*args: Any) -> None:
        raise RuntimeError("failed")

    monkeypatch.setattr(briefing_checks, "_extensions", fail)
    partial = client.get(URL).json()
    assert partial["headline"] == 6 and partial["details"]["partial"]
    assert partial["coverage"]["unapproved-extensions"] == "unavailable"
    assert "series" not in partial


def test_empty_and_measured(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absent rules or evidence cannot turn into a reassuring zero."""
    _save(client, new_console=True)
    empty = client.get(URL).json()
    assert empty["headline"] is None and empty["details"]["partial"]
    assert empty["coverage"]["policy-blocks"] == "not_configured"
    assert empty["coverage"]["over-hard-budget"] == "not_configured"
    assert "outside-runner" not in empty["coverage"]
    _seed(db_session, test_user, "device")
    _seed(db_session, test_user, "tool_rule")
    monkeypatch.setattr(
        briefing_checks.crud_discovered_extension,
        "completeness",
        lambda *a, **kw: "complete",
    )
    clean = client.get(URL).json()
    assert clean["headline"] == 0 and clean["visible"]
    assert clean["details"]["checked"] == [
        "not-onboarded",
        "unapproved-extensions",
        "redactions",
        "policy-blocks",
    ]


def test_unavailable_policy_coverage(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable optional provider and hidden rules never report clean."""
    _save(client, new_console=True)
    manager = console_briefing.get_plugin_manager()
    monkeypatch.setattr(
        manager,
        "get_enabled_features",
        lambda: {"features": {"runner_requirement_policy": True}},
    )
    monkeypatch.setattr(account_hooks, "get_runner_policy_provider", lambda: None)
    _seed(db_session, test_user, "tool_rule")

    def limited(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        return (
            account_hooks.Decision("deny")
            if action == "view_policies"
            else account_hooks.ALLOW
        )

    monkeypatch.setattr(account_hooks, "_authorizer", limited)
    result = client.get(URL).json()
    assert result["coverage"]["outside-runner"] == "unsupported"
    assert result["coverage"]["policy-blocks"] == "unmeasured"
    assert result["headline"] is None and "series" not in result


@pytest.mark.parametrize("batched", [True, False])
def test_runner_policies_are_read_once_for_the_roster(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    """One question covers every member. A provider without it is asked each."""
    _save(client, new_console=True)
    monkeypatch.setattr(
        console_briefing.get_plugin_manager(),
        "get_enabled_features",
        lambda: {"features": {"runner_requirement_policy": True}},
    )
    people = [test_user]
    for name in ("second", "third"):
        person = models.User(
            account_id=test_user.account_id,
            username=name,
            email=name + "@example.com",
            membership_kind="direct",
            is_active=True,
        )
        db_session.add(person)
        people.append(person)
    db_session.flush()
    for person in people:
        runner = _seed(db_session, test_user, "runner")
        runner.registered_by_user_id = person.id
        runner.harness_inventory = {"entries": [{"governance": "ungoverned"}]}
    db_session.flush()
    single: list[Any] = []
    batches: list[set[Any]] = []

    def provider(db: Session, account_id: Any, user: models.User) -> dict[str, str]:
        single.append(user.id)
        return {"requirement": "required"}

    def batch(db: Session, account_id: Any, users: Any) -> dict[Any, dict[str, str]]:
        assert account_id == test_user.account_id
        batches.append({user.id for user in users})
        return {
            user.id: {"requirement": "required"}
            for user in users
            # The provider says nothing about this member.
            if user.id != people[2].id
        }

    account_hooks.register_runner_policy_provider(
        provider, batch=batch if batched else None
    )
    try:
        result = client.get(URL).json()
        values = {row["id"]: row["value"] for row in result["items"]}
        everyone = {person.id for person in people}
        if batched:
            assert batches == [everyone]
            assert values["outside-runner"] == 2
        else:
            assert everyone <= set(single)
            assert values["outside-runner"] == 3
    finally:
        account_hooks.reset_account_hooks()
    assert account_hooks.provided_runner_policies(
        db_session, test_user.account_id, people
    ) == [None, None, None]
