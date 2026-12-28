"""GET /api/v1/policies/notices/summary feeds the Attention card (#959)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from uuid import uuid4

from preloop.models.crud import crud_account, crud_policy_notice_hit, crud_user
from preloop.models.models.user import User
from preloop.services.policy_notices import PolicyNotice, record_policy_notice


def _record(db: Session, account_id, user_id, rule_id: str, at: datetime) -> str:
    outcome = record_policy_notice(
        db,
        PolicyNotice(
            account_id=account_id,
            user_id=user_id,
            target="model.response",
            rule_id=rule_id,
            rule_description=None,
            text_sha256="d" * 64,
            excerpt=f"excerpt for {rule_id}",
        ),
        now=at,
        deliver=lambda _db, _hit: {},
    )
    return str(outcome.hit_id)


def test_summary_lists_rules_with_latest_hit(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    now = datetime.now(timezone.utc)
    _record(
        db_session,
        test_user.account_id,
        test_user.id,
        "notify-a",
        now - timedelta(hours=3),
    )
    latest = _record(
        db_session,
        test_user.account_id,
        test_user.id,
        "notify-a",
        now - timedelta(hours=1),
    )
    _record(
        db_session, test_user.account_id, None, "notify-b", now - timedelta(hours=2)
    )

    response = client.get("/api/v1/policies/notices/summary")

    assert response.status_code == 200
    body = response.json()
    assert body["days"] == 7
    rules = {row["rule_id"]: row for row in body["rules"]}
    assert rules["notify-a"]["count"] == 2
    assert rules["notify-a"]["last_hit_id"] == latest
    assert rules["notify-a"]["last_excerpt"] == "excerpt for notify-a"
    assert rules["notify-a"]["last_username"] == "testuser"
    assert rules["notify-a"]["last_display_name"] == "Test User"
    assert rules["notify-b"]["last_username"] is None
    assert body["rules"][0]["rule_id"] == "notify-a"


def test_summary_is_scoped_to_the_account(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    _record(db_session, other.id, None, "notify-elsewhere", datetime.now(timezone.utc))

    response = client.get("/api/v1/policies/notices/summary")

    assert response.status_code == 200
    assert response.json()["rules"] == []


def _user(db: Session, account_id, username: str) -> User:
    return crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"{username}@example.com",
            "username": username,
            "full_name": username,
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )


def test_group_by_user_counts_sum_to_rule_totals(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    other = _user(db_session, test_user.account_id, "otherdev")
    now = datetime.now(timezone.utc)
    shared = {
        "account_id": test_user.account_id,
        "target": "model.request",
        "rule_description": None,
        "text_sha256": "a" * 64,
        "excerpt": "project-x",
        "model_alias": "flash-test",
        "agent_ref": "codex:agent-1",
        "now": now,
    }
    crud_policy_notice_hit.record(
        db_session,
        user_id=test_user.id,
        rule_id="notify-a",
        action="notify",
        **shared,
    )
    crud_policy_notice_hit.record(
        db_session,
        user_id=test_user.id,
        rule_id="deny-a",
        action="deny",
        audit_event_id=uuid4(),
        **shared,
    )
    crud_policy_notice_hit.record(
        db_session,
        user_id=other.id,
        rule_id="deny-a",
        action="deny",
        **shared,
    )
    db_session.commit()

    default = client.get("/api/v1/policies/notices/summary")
    assert default.status_code == 200
    default_body = default.json()
    assert default_body["group_by"] == "rule"
    assert [row["rule_id"] for row in default_body["rules"]] == ["notify-a"]
    assert {row["key"] for row in default_body["models"]} == {"flash-test"}
    assert {row["key"] for row in default_body["agents"]} == {"codex:agent-1"}

    grouped = client.get("/api/v1/policies/notices/summary?group_by=user")
    assert grouped.status_code == 200
    body = grouped.json()
    rule_total = sum(row["count"] for row in body["rules"])
    user_total = sum(row["count"] for row in body["users"])
    assert rule_total == user_total == 3
    users = {row["username"]: row["count"] for row in body["users"]}
    assert users["testuser"] == 2
    assert users["otherdev"] == 1


def test_summary_rejects_unknown_group_by(client: TestClient) -> None:
    assert (
        client.get("/api/v1/policies/notices/summary?group_by=team").status_code == 422
    )


def test_summary_window_is_bounded(client: TestClient) -> None:
    assert client.get("/api/v1/policies/notices/summary?days=0").status_code == 422
    assert client.get("/api/v1/policies/notices/summary?days=91").status_code == 422


def _block(
    db: Session,
    account_id,
    rule_id: str,
    at: datetime,
    *,
    category: str = "program_name",
    agent_ref: str = "managed_agent:agent-1",
    target: str = "model.request",
    latency_ms: int = 40,
    cache_hit: bool = False,
) -> str:
    hit = crud_policy_notice_hit.record(
        db,
        account_id=account_id,
        user_id=None,
        target=target,
        rule_id=rule_id,
        rule_description="Block secrets",
        text_sha256="e" * 64,
        excerpt="classifier program_secrets: program_name (0.93)",
        now=at,
        action="deny",
        agent_ref=agent_ref,
        classifier_name="program_secrets",
        classifier_category=category,
        classifier_latency_ms=latency_ms,
        classifier_cache_hit=cache_hit,
    )
    db.flush()
    return str(hit.id)


def test_blocks_group_deny_hits_with_classifier_timing(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Deny hits are listed with count, category, agent and verdict latency."""
    now = datetime.now(timezone.utc)
    account = test_user.account_id
    _block(db_session, account, "deny-a", now - timedelta(hours=3), latency_ms=60)
    latest = _block(
        db_session,
        account,
        "deny-a",
        now - timedelta(hours=1),
        latency_ms=20,
        cache_hit=True,
    )
    _block(db_session, account, "deny-a", now - timedelta(hours=2), category="infra")
    _record(db_session, account, None, "notify-only", now)

    response = client.get("/api/v1/policies/notices/blocks")

    assert response.status_code == 200
    blocks = response.json()["blocks"]
    assert [row["rule_id"] for row in blocks] == ["deny-a", "deny-a"]
    first = blocks[0]
    assert first["category"] == "program_name"
    assert first["classifier_name"] == "program_secrets"
    assert first["agent_ref"] == "managed_agent:agent-1"
    assert first["count"] == 2
    assert first["last_hit_id"] == latest
    assert first["last_latency_ms"] == 20
    assert first["last_cache_hit"] is True
    assert first["avg_latency_ms"] == 40
    assert "excerpt" not in first and "last_excerpt" not in first
    assert blocks[1]["category"] == "infra"


def test_blocks_are_scoped_to_the_account_and_window(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    now = datetime.now(timezone.utc)
    _block(db_session, other.id, "deny-elsewhere", now)
    _block(db_session, test_user.account_id, "deny-old", now - timedelta(days=9))

    response = client.get("/api/v1/policies/notices/blocks")

    assert response.status_code == 200
    assert response.json()["blocks"] == []


def test_summary_carries_newest_hit_classifier_timing(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Policy viewers see verdict latency and cache hit without audit access."""
    record_policy_notice(
        db_session,
        PolicyNotice(
            account_id=test_user.account_id,
            user_id=None,
            target="model.response",
            rule_id="notify-timed",
            rule_description=None,
            text_sha256="d" * 64,
            excerpt=None,
            classifier_name="program_secrets",
            classifier_latency_ms=12,
            classifier_cache_hit=True,
        ),
        deliver=lambda _db, _hit: {},
    )

    response = client.get("/api/v1/policies/notices/summary")

    row = response.json()["rules"][0]
    assert row["last_latency_ms"] == 12
    assert row["last_cache_hit"] is True


def test_blocks_split_by_agent_and_target(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Counts stay per agent and per target so each card's wording is true."""
    now = datetime.now(timezone.utc)
    account = test_user.account_id
    for agent in ("agent-a", "agent-a", "agent-b"):
        _block(
            db_session, account, "deny-tool", now, agent_ref=agent, target="tool.args"
        )
    _block(
        db_session, account, "deny-tool", now, agent_ref="agent-a", target="tool.result"
    )

    blocks = client.get("/api/v1/policies/notices/blocks").json()["blocks"]

    counts = {(row["agent_ref"], row["target"]): row["count"] for row in blocks}
    assert counts == {
        ("agent-a", "tool.args"): 2,
        ("agent-b", "tool.args"): 1,
        ("agent-a", "tool.result"): 1,
    }


def test_summary_includes_blocks_only_when_asked(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Attention reads notices and blocks in one request."""
    _block(db_session, test_user.account_id, "deny-a", datetime.now(timezone.utc))

    plain = client.get("/api/v1/policies/notices/summary").json()
    both = client.get("/api/v1/policies/notices/summary?include_blocks=true").json()

    assert plain["blocks"] == []
    assert [row["rule_id"] for row in both["blocks"]] == ["deny-a"]
