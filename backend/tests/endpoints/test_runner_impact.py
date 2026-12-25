"""Runner impact previews: retire, pause, consent, capacity and default pool."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import crud_account, crud_flow_runner
from preloop.models.crud import runner_flow_grant as crud_grant
from sqlalchemy.orm import Session

from tests.endpoints.test_console_work import (  # noqa: F401  (autouse fixtures)
    _apply,
    _flow,
    _module_sessions,
    _nats,
    _other_user,
    _preview,
    _runs,
)


def _runner(db: Session, owner: Any, name: str, labels: list[str], **extra: Any) -> Any:
    """A connected runner of ``owner``; ``extra`` overrides any column."""
    values: dict[str, Any] = {
        "account_id": owner.account_id,
        "registered_by_user_id": owner.id,
        "name": name,
        "token_hash": secrets.token_hex(32),
        "status": "online",
        "last_heartbeat": datetime.now(UTC),
        "labels": labels,
        "reported_concurrency": 2,
    }
    values.update(extra)
    runner = models.FlowRunner(**values)
    db.add(runner)
    db.flush()
    return runner


def _impact(client: TestClient, runner: Any, **params: Any) -> dict[str, Any]:
    response = client.get(f"/api/v1/runners/{runner.id}/impact", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _session(db: Session, runner: Any, state: str = "idle") -> None:
    db.add(
        models.RunnerRemoteSession(
            account_id=runner.account_id,
            runner_id=runner.id,
            harness="codex",
            workspace={"kind": "scratch"},
            workspace_kind="scratch",
            state=state,
            requested_at=datetime.now(UTC),
        )
    )
    db.flush()


def test_retire_preview_names_last_eligible_queued_running_and_sessions(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    mine = _runner(db_session, test_user, "solo", ["gpu"])
    flow = _flow(db_session, test_user.account_id, "Needs gpu", runner_pool="gpu")
    _runs(db_session, flow, 2, status="QUEUED")
    held = _runs(db_session, flow, 1, status="RUNNING")[0]
    db_session.add(models.FlowRunnerAssignment(runner_id=mine.id, execution_id=held))
    _session(db_session, mine)
    db_session.commit()

    impact = _impact(client, mine)
    assert impact["blockers"] == ["last_eligible_runner"]
    assert impact["only_runner_for"] == 1
    assert impact["running"] == 1 and impact["queued"] == 2
    assert impact["active_sessions"] == 1
    assert {"running_work", "queued_work", "active_sessions"} <= set(impact["warnings"])
    assert impact["flows"] == [
        {
            "id": str(flow.id),
            "name": "Needs gpu",
            "pool": "gpu",
            "other_eligible_runners": 0,
            "other_accepting_runners": 0,
            "queued": 2,
            "always_allowed": False,
            "effect": "stranded",
        }
    ]
    # Retire refuses while it is the last eligible runner; pause only warns.
    assert client.post(f"/api/v1/runners/{mine.id}/retire").status_code == 409
    paused = _impact(client, mine, change="pause")
    assert paused["blockers"] == [] and paused["flows"][0]["effect"] == "waits"

    # A second gpu runner, even an offline one, lifts the block.
    spare = _runner(
        db_session,
        test_user,
        "spare",
        ["gpu"],
        last_heartbeat=datetime.now(UTC) - timedelta(hours=2),
    )
    db_session.commit()
    after = _impact(client, mine)
    assert after["blockers"] == []
    row = after["flows"][0]
    assert row["effect"] == "moves"
    assert row["other_eligible_runners"] == 1 and row["other_accepting_runners"] == 0
    assert _impact(client, spare)["heartbeat"] == "lost"


def test_missing_and_lost_heartbeat(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    never = _runner(db_session, test_user, "never", ["a"], last_heartbeat=None)
    lost = _runner(
        db_session,
        test_user,
        "lost",
        ["a"],
        last_heartbeat=datetime.now(UTC) - timedelta(minutes=30),
    )
    db_session.commit()
    assert _impact(client, never)["heartbeat"] == "never"
    assert "heartbeat_never" in _impact(client, never)["warnings"]
    assert "heartbeat_lost" in _impact(client, lost, change="pause")["warnings"]
    unknown = client.get(
        "/api/v1/runners/count", params={"availability": "unknown"}
    ).json()
    assert unknown["matched"] == 2


def test_consent_preview_owner_grants_and_conflicting_grant_change(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    mine = _runner(db_session, test_user, "mine", ["box"])
    granted = _flow(db_session, test_user.account_id, "Granted", runner_pool="box")
    plain = _flow(db_session, test_user.account_id, "Plain", runner_pool="box")
    grant, _ = crud_grant.grant(
        db_session,
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        runner_id=mine.id,
        flow_id=granted.id,
    )
    db_session.commit()

    ask = _impact(client, mine, change="consent", consent="ask_me")
    effects = {row["name"]: row["effect"] for row in ask["flows"]}
    assert effects == {"Granted": "allowed", "Plain": "asks"}
    assert ask["consent"] == {
        "current": mine.flow_execution_consent or "ask_me",
        "proposed": "ask_me",
        "always_allowed": 1,
    }
    never = _impact(client, mine, change="consent", consent="never")
    assert {row["effect"] for row in never["flows"]} == {"refused"}
    assert "grants_unused" in never["warnings"]
    assert (
        client.get(
            f"/api/v1/runners/{mine.id}/impact", params={"change": "consent"}
        ).status_code
        == 422
    )

    # The owner revokes the grant after the preview: the previewed revision
    # is stale and the consent change is refused until read again.
    revision = never["revision"]
    assert client.delete(f"/api/v1/runner-flow-grants/{grant.id}").status_code == 200
    stale = client.patch(
        f"/api/v1/runners/{mine.id}/consent",
        json={"flow_execution_consent": "never", "expected_revision": revision},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "runner_changed"
    fresh = _impact(client, mine, change="consent", consent="never")
    assert fresh["revision"] == revision + 1
    applied = client.patch(
        f"/api/v1/runners/{mine.id}/consent",
        json={
            "flow_execution_consent": "never",
            "expected_revision": fresh["revision"],
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["flow_execution_consent"] == "never"


def test_non_owner_reads_impact_but_cannot_change(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    colleague = _other_user(db_session, test_user.account_id, "jane@example.com")
    theirs = _runner(db_session, colleague, "theirs", ["shared"])
    db_session.commit()
    assert _impact(client, theirs, change="consent", consent="always")["flows"] == []
    refused = client.patch(
        f"/api/v1/runners/{theirs.id}/consent",
        json={"flow_execution_consent": "always"},
    )
    assert refused.status_code == 403
    assert client.post(f"/api/v1/runners/{theirs.id}/retire").status_code == 403


def test_reported_capacity_below_configured_limit(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    mine = _runner(db_session, test_user, "small", ["c"], concurrency=4)
    db_session.commit()
    impact = _impact(client, mine, change="concurrency", concurrency=6)
    assert impact["capacity"] == {
        "configured": 4,
        "reported": 2,
        "effective": 2,
        "proposed": 6,
        "proposed_effective": 2,
    }
    assert "reported_below_limit" in impact["warnings"]
    stale = client.patch(
        f"/api/v1/runners/{mine.id}/concurrency",
        json={"concurrency": 6, "expected_revision": impact["revision"] + 5},
    )
    assert stale.status_code == 409
    ok = client.patch(
        f"/api/v1/runners/{mine.id}/concurrency",
        json={"concurrency": 6, "expected_revision": impact["revision"]},
    )
    assert ok.status_code == 200 and ok.json()["concurrency"] == 6
    paused = client.patch(
        f"/api/v1/runners/{mine.id}/scheduling",
        json={"paused": True, "expected_revision": impact["revision"]},
    )
    assert paused.status_code == 409
    retire = f"/api/v1/runners/{mine.id}/retire"
    stale = client.post(retire, json={"expected_revision": impact["revision"]})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "runner_changed"
    assert crud_flow_runner.get(db_session, id=mine.id).retired_at is None
    reviewed = _impact(client, mine)
    assert (
        client.post(
            retire, json={"expected_revision": reviewed["revision"]}
        ).status_code
        == 200
    )


def test_scoped_reads_count_hidden_flows(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    mine = _runner(db_session, test_user, "mine", ["scope"])
    shown = _flow(db_session, test_user.account_id, "Shown", runner_pool="scope")
    hidden = _flow(db_session, test_user.account_id, "Hidden", runner_pool="scope")
    _runs(db_session, hidden, 3, status="PENDING")
    db_session.commit()

    def visible(_db: Any, _user: Any, _kind: Any, rows: list[Any]) -> list[Any]:
        return [row for row in rows if row.id != hidden.id]

    with patch("preloop.services.runner_impact.filter_viewable", side_effect=visible):
        impact = _impact(client, mine)
        pool = client.get(
            "/api/v1/runners/default-pool/impact", params={"pool": "scope"}
        ).json()
    assert [row["name"] for row in impact["flows"]] == ["Shown"]
    assert impact["hidden_flows"] == 1
    # Hidden work still counts: the owner learns runs are waiting.
    assert impact["queued"] == 3
    assert impact["only_runner_for"] == 2
    assert pool["hidden_flows"] == 0 and pool["flows"] == []


def test_default_pool_preview(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    _runner(db_session, test_user, "builder", ["builds"])
    inheriting = _flow(db_session, test_user.account_id, "Inherits")
    _flow(db_session, test_user.account_id, "Pinned", runner_pool="builds")
    _runs(db_session, inheriting, 1, status="QUEUED")
    db_session.commit()

    empty = client.get(
        "/api/v1/runners/default-pool/impact", params={"pool": "nowhere"}
    ).json()
    assert [row["name"] for row in empty["flows"]] == ["Inherits"]
    assert empty["runners"] == 0
    assert "no_runner_in_pool" in empty["warnings"]
    assert "queued_work" in empty["warnings"] and empty["queued"] == 1

    builds = client.get(
        "/api/v1/runners/default-pool/impact", params={"pool": "builds"}
    ).json()
    assert builds["runners"] == 1 and builds["accepting_runners"] == 1
    assert "no_runner_in_pool" not in builds["warnings"]
    assert builds["current"] == "auto" and builds["proposed"] == "builds"

    account = crud_account.get(db_session, id=test_user.account_id)
    account.default_runner_pool = "builds"
    db_session.commit()
    same = client.get(
        "/api/v1/runners/default-pool/impact", params={"pool": "builds"}
    ).json()
    assert same["unchanged"] is True


def test_groups_carry_flows_owners_and_full_records(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    colleague = _other_user(db_session, test_user.account_id, "jane@example.com")
    _runner(db_session, test_user, "one", ["pool-a"])
    _runner(db_session, colleague, "two", ["pool-a"])
    _flow(db_session, test_user.account_id, "Routed", runner_pool="pool-a")
    db_session.commit()
    group = client.get("/api/v1/runners/groups", params={"by": "pool"}).json()["items"][
        0
    ]
    assert (group["key"], group["runners"], group["owners"], group["flows"]) == (
        "pool-a",
        2,
        2,
        1,
    )
    plain = client.get("/api/v1/runners/groups/pool/pool-a/runners").json()
    assert all(item["record"] is None for item in plain["items"])
    detailed = client.get(
        "/api/v1/runners/groups/pool/pool-a/runners", params={"detail": "true"}
    ).json()
    records = [item["record"] for item in detailed["items"]]
    assert [record["name"] for record in records] == ["one", "two"]
    assert all("running_execution_ids" in record for record in records)


def test_bulk_retire_partial_failure_keeps_receipts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    colleague = _other_user(db_session, test_user.account_id, "jane@example.com")
    first = _runner(db_session, test_user, "first", ["p"])
    second = _runner(db_session, test_user, "second", ["p"])
    theirs = _runner(db_session, colleague, "theirs", ["q"])
    _flow(db_session, test_user.account_id, "Needs p", runner_pool="p")
    db_session.commit()
    ids = [str(first.id), str(theirs.id)]
    preview = _preview(
        client,
        {"kind": "runner", "action": "retire", "scope": {"type": "ids", "ids": ids}},
    )
    assert preview["eligible_count"] == 1
    # Between preview and apply the other p runner is retired elsewhere, so
    # the first one became the last eligible member of its pool.
    crud_flow_runner.retire(db_session, runner=second, user_id=test_user.id)
    response = _apply(client, preview["id"])
    assert response.status_code == 200, response.text
    counts = response.json()["counts"]
    assert counts["applied"] == 0
    # The non-owner row stays blocked; the stranded one is rejected on recheck.
    assert (counts["blocked"], counts["rejected"]) == (1, 1)
    db_session.expire_all()
    assert crud_flow_runner.get(db_session, id=first.id).retired_at is None
    assert crud_flow_runner.get(db_session, id=theirs.id).retired_at is None
