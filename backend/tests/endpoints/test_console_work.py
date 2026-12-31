"""Grouped runs, flows and runners, retirement and scoped work selections."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_flow,
    crud_flow_runner,
    crud_flow_execution,
    crud_user,
    crud_work_selection,
)
from preloop.models.models.flow_execution import FlowExecution
from preloop.models.schemas.flow import FlowCreate
from sqlalchemy import insert, text
from sqlalchemy.orm import Session

from preloop.plugins import account_hooks

from tests.bound_session import bound_session_factory

NOW = datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _module_sessions(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory",
        lambda: bound_session_factory(db_session),
    )


@pytest.fixture(autouse=True)
def _nats() -> Any:
    with (
        patch(
            "preloop.sync.services.event_bus.get_nats_client",
            new=AsyncMock(return_value=MagicMock()),
        ),
        patch(
            "preloop.services.flow_orchestrator.FlowExecutionOrchestrator.send_command",
            new_callable=AsyncMock,
        ),
    ):
        yield


def _flow(db: Session, account_id: Any, name: str, **extra: Any) -> Any:
    flow = crud_flow.create(
        db=db,
        flow_in=FlowCreate(
            name=name,
            prompt_template="Review",
            agent_type="codex",
            agent_config={},
            **extra,
        ),
        account_id=account_id,
    )
    db.flush()
    return flow


def _runs(
    db: Session,
    flow: Any,
    count: int,
    *,
    status: str = "SUCCEEDED",
    category: str | None = None,
    start: datetime | None = None,
    cost: float = 0.0,
) -> list[uuid.UUID]:
    """Insert runs in one statement, one second apart, newest first."""
    base = start or NOW - timedelta(hours=1)
    rows = []
    for index in range(count):
        rows.append(
            {
                "id": uuid.uuid4(),
                "flow_id": flow.id,
                "status": status,
                "failure_category": category,
                "start_time": base - timedelta(seconds=index),
                "estimated_cost": cost,
                "trigger_event_details": {
                    "_subject": {
                        "text": f"{flow.name} #{index}",
                        "url": "https://example.com/pr/1",
                    }
                },
                "created_at": base,
                "updated_at": base,
            }
        )
    db.execute(insert(FlowExecution), rows)
    db.flush()
    return [row["id"] for row in rows]


def _other_user(db: Session, account_id: Any, email: str) -> Any:
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": email,
            "username": email.split("@")[0],
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def _runner(db: Session, owner: Any, name: str, labels: list[str], **extra: Any) -> Any:
    runner = models.FlowRunner(
        account_id=owner.account_id,
        registered_by_user_id=owner.id,
        name=name,
        token_hash=secrets.token_hex(32),
        status="online",
        last_heartbeat=datetime.now(UTC),
        labels=labels,
        reported_concurrency=2,
        **extra,
    )
    db.add(runner)
    db.flush()
    return runner


# -- Runs ------------------------------------------------------------------


@pytest.fixture
def run_seed(db_session: Session, test_user: models.User) -> dict[str, Any]:
    """Two visible flows, an invisible foreign flow and a mixed run set."""
    a = _flow(db_session, test_user.account_id, "Alpha reviewer")
    b = _flow(db_session, test_user.account_id, "Beta triage")
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    foreign = _flow(db_session, other.id, "Foreign flow")
    _runs(db_session, a, 5, cost=0.5)
    _runs(db_session, a, 3, status="FAILED", category="model_auth")
    # A trigger fills a missing category on new rows; rows from before it
    # can still hold NULL. Simulate those legacy rows (rolled back with the
    # test transaction).
    db_session.execute(
        text(
            "ALTER TABLE flow_execution DISABLE TRIGGER flow_failure_category_required"
        )
    )
    _runs(db_session, b, 2, status="FAILED")
    db_session.execute(
        text("ALTER TABLE flow_execution ENABLE TRIGGER flow_failure_category_required")
    )
    _runs(db_session, b, 2, status="TIMEOUT", category="timeout")
    _runs(db_session, b, 4, status="SKIPPED")
    _runs(db_session, b, 1, status="RUNNING")
    _runs(db_session, b, 1, status="PENDING")
    _runs(db_session, foreign, 7, status="FAILED", category="model_auth")
    db_session.commit()
    return {"a": a, "b": b, "foreign": foreign}


def _groups(client: TestClient, by: str, **params: Any) -> dict[str, Any]:
    response = client.get("/api/v1/runs/groups", params={"by": by, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_run_partitions_sum_to_the_total(
    client: TestClient, run_seed: dict[str, Any]
) -> None:
    """Every dimension partitions the same matched set, under each filter."""
    for params in (
        {},
        {"include_skipped": "false"},
        {"status": "failed"},
        {"search": "beta"},
        {"cause": "timeout"},
        {"status": "failed", "exact_status": "FAILED"},
        {"exact_status": "SKIPPED", "include_skipped": "false"},
        {
            "started_after": (NOW - timedelta(days=1)).isoformat(),
            "started_before": NOW.isoformat(),
        },
    ):
        count = client.get("/api/v1/runs/count", params=params).json()
        for by in ("flow", "outcome", "cause"):
            page = _groups(client, by, **params)
            assert sum(g["runs"] for g in page["items"]) == count["matched"], (
                by,
                params,
            )
            assert len(page["items"]) == count["groups"][by]
    count = client.get("/api/v1/runs/count").json()
    # The foreign account's seven failures are never counted.
    assert count["matched"] == 18 and count["total"] == 18
    assert (
        client.get("/api/v1/runs/count", params={"include_skipped": "false"}).json()[
            "matched"
        ]
        == 14
    )
    causes = {g["key"]: g for g in _groups(client, "cause")["items"]}
    assert causes["unknown"]["label"] == "Cause unknown"
    assert causes["unknown"]["runs"] == 2
    assert causes["none"]["label"] == "No failure"
    assert causes["model_auth"]["runs"] == 3 and causes["model_auth"]["failed"] == 3
    assert causes["timeout"]["affected_flows"] == 1
    outcomes = [g["key"] for g in _groups(client, "outcome")["items"]]
    assert outcomes == ["waiting", "running", "failed", "succeeded", "skipped"]
    flows = {g["key"]: g for g in _groups(client, "flow")["items"]}
    alpha = flows[str(run_seed["a"].id)]
    assert alpha["label"] == "Alpha reviewer"
    assert alpha["priced_runs"] == 5 and alpha["estimated_cost_usd"] == 2.5
    assert alpha["latest"]["subject_url"] == "https://example.com/pr/1"
    assert str(run_seed["foreign"].id) not in flows


def test_snapshot_excludes_later_arrivals(
    client: TestClient, db_session: Session, run_seed: dict[str, Any]
) -> None:
    """A run that starts after as_of is in no count or page of that view."""
    first = _groups(client, "flow")
    as_of = first["as_of"]
    # _runs works backwards by one second, so both starts must follow as_of.
    latest_start = datetime.fromisoformat(as_of) + timedelta(seconds=2)
    _runs(db_session, run_seed["a"], 2, start=latest_start)
    db_session.commit()
    again = client.get("/api/v1/runs/count", params={"as_of": as_of}).json()
    assert again["matched"] == 18
    fresh = client.get("/api/v1/runs/count").json()
    assert fresh["matched"] >= 18
    later = client.get(
        "/api/v1/runs/count", params={"as_of": latest_start.isoformat()}
    ).json()
    assert later["matched"] == 20


def test_member_scope_hides_other_members_flows(
    client: TestClient,
    db_session: Session,
    run_seed: dict[str, Any],
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With view_others_work off, only runs of the caller's own flows count."""
    run_seed["a"].created_by_user_id = test_user.id
    db_session.commit()
    monkeypatch.setattr(
        "preloop.services.console_groups.own_work_user_id",
        lambda db, user: user.id,
    )
    assert client.get("/api/v1/runs/count").json()["matched"] == 8


def test_page_fifty_of_a_large_group(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Keyset pages of a 254-run group are disjoint and complete."""
    flow = _flow(db_session, test_user.account_id, "Nightly")
    ids = _runs(db_session, flow, 254, status="FAILED", category="tool_error")
    db_session.commit()
    url = "/api/v1/runs/groups/cause/tool_error/runs"
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 5}
        if cursor:
            params["cursor"] = cursor
        body = client.get(url, params=params).json()
        seen.extend(item["id"] for item in body["items"])
        pages += 1
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert pages == 51  # page 50 is full, page 51 holds the last four
    assert seen == [str(value) for value in ids]
    item = client.get(url, params={"limit": 1}).json()["items"][0]
    assert item["cause_label"] == "Tool error" and item["can_retry"]
    assert not item["can_stop"]
    count = client.get("/api/v1/runs/groups/cause/tool_error/count").json()
    assert count["matched"] == 254


def test_unknown_dimension_and_bad_cursor(client: TestClient) -> None:
    assert client.get("/api/v1/runs/groups", params={"by": "x"}).status_code == 422
    assert (
        client.get(
            "/api/v1/runs/groups", params={"by": "flow", "cursor": "!!"}
        ).status_code
        == 422
    )


# -- Run stop selections ---------------------------------------------------


def _preview(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    response = client.post("/api/v1/work-selections/preview", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _apply(client: TestClient, selection_id: str, key: str = "k1") -> Any:
    return client.post(
        f"/api/v1/work-selections/{selection_id}/apply",
        json={"idempotency_key": key},
    )


def test_group_stop_stops_only_running_attempts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Finished rows stay; a run that ends after preview reads as already."""
    flow = _flow(db_session, test_user.account_id, "Stopper")
    live = _runs(db_session, flow, 3, status="PENDING")
    done = _runs(db_session, flow, 2, status="SUCCEEDED")
    db_session.commit()
    preview = _preview(
        client,
        {
            "kind": "run",
            "action": "stop",
            "scope": {
                "type": "query",
                "filters": {},
                "group": {"by": "flow", "key": str(flow.id)},
            },
        },
    )
    assert preview["eligible_count"] == 3 and preview["already_count"] == 2
    # One run finishes between preview and apply.
    finished = db_session.get(FlowExecution, live[0])
    finished.status = "SUCCEEDED"
    db_session.commit()
    response = _apply(client, preview["id"])
    assert response.status_code == 200, response.text
    counts = response.json()["counts"]
    assert counts["applied"] == 2 and counts["already"] == 3
    items = client.get(f"/api/v1/work-selections/{preview['id']}/items").json()
    by_id = {item["target_id"]: item for item in items["items"]}
    assert by_id[str(live[0])]["reason"] == "already_finished"
    for value in live[1:]:
        db_session.expire_all()
        assert db_session.get(FlowExecution, value).status == "STOPPED"
    for value in done:
        assert db_session.get(FlowExecution, value).status == "SUCCEEDED"


# -- Flow selections -------------------------------------------------------


def _scheduled_flows(db: Session, account_id: Any, count: int) -> list[Any]:
    return [
        _flow(
            db,
            account_id,
            f"Scheduled {index:03d}",
            trigger_event_source="schedule",
            schedule_config={"type": "cron", "cron": "0 * * * *"},
        )
        for index in range(count)
    ]


def test_grouped_code_flow_controls(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Expose the reviewed flow controls and exclude them from bulk toggles."""
    code, ordinary = _scheduled_flows(db_session, test_user.account_id, 2)
    code.agent_type = "mcp_code"
    db_session.commit()
    code_id, revision = str(code.id), code.config_revision
    ordinary_id = str(ordinary.id)
    # Force grouping_rows to load its own projection without cached columns.
    db_session.expunge(code)
    db_session.expunge(ordinary)
    members = client.get("/api/v1/flows/groups/state/enabled/flows").json()["items"]
    by_id = {row["id"]: row for row in members}
    assert by_id[code_id]["agent_type"] == "mcp_code"
    assert by_id[code_id]["trigger_event_source"] == "schedule"
    assert by_id[code_id]["config_revision"] == revision
    assert by_id[ordinary_id]["agent_type"] == "codex"

    group = {"type": "query", "filters": {}, "group": {"by": "state", "key": "enabled"}}
    preview = _preview(client, {"kind": "flow", "action": "pause", "scope": group})
    assert preview["blocked_count"] == preview["eligible_count"] == 1
    assert _apply(client, preview["id"]).json()["counts"]["applied"] == 1
    saved = crud_flow.get(db_session, id=uuid.UUID(code_id))
    assert saved.is_enabled
    saved.is_enabled = False
    db_session.commit()
    scope = {"type": "ids", "ids": [code_id]}
    resume = _preview(client, {"kind": "flow", "action": "resume", "scope": scope})
    assert resume["blocked_count"] == 1 and resume["eligible_count"] == 0
    items = client.get(f"/api/v1/work-selections/{resume['id']}/items").json()
    assert items["items"][0]["reason"] == "code_flow_review_required"


def test_select_flows_across_pages_pause_retire_restore(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """64 flows across pages, minus exclusions: pause, retire, restore paused."""
    flows = _scheduled_flows(db_session, test_user.account_id, 66)
    db_session.commit()
    excluded = [str(flows[0].id), str(flows[1].id)]
    pages = client.get(
        "/api/v1/flows/groups/state/enabled/flows", params={"limit": 50}
    ).json()
    assert len(pages["items"]) == 50 and pages["next_cursor"]
    scope = {
        "type": "query",
        "filters": {},
        "group": {"by": "state", "key": "enabled"},
    }
    pause = _preview(
        client,
        {"kind": "flow", "action": "pause", "scope": scope, "exclude_ids": excluded},
    )
    assert pause["eligible_count"] == 64
    assert _apply(client, pause["id"]).json()["counts"]["applied"] == 64
    state = client.get("/api/v1/flows/count", params={"state": "paused"}).json()
    assert state["matched"] == 64
    ids = [str(flow.id) for flow in flows[2:]]
    retire = _preview(
        client,
        {"kind": "flow", "action": "retire", "scope": {"type": "ids", "ids": ids}},
    )
    assert _apply(client, retire["id"]).json()["counts"]["applied"] == 64
    assert client.get("/api/v1/flows/count").json()["matched"] == 2
    summary = client.get("/api/v1/flows/summary").json()
    assert {row["id"] for row in summary} == set(excluded)
    restore = _preview(
        client,
        {"kind": "flow", "action": "restore", "scope": {"type": "ids", "ids": ids}},
    )
    assert _apply(client, restore["id"]).json()["counts"]["applied"] == 64
    db_session.expire_all()
    for flow in flows[2:]:
        row = crud_flow.get(db_session, id=flow.id)
        assert row.retired_at is None and row.is_enabled is False


def test_revision_change_permission_drop_replay_and_expiry(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flows = _scheduled_flows(db_session, test_user.account_id, 3)
    db_session.commit()
    ids = [str(flow.id) for flow in flows]
    body = {"kind": "flow", "action": "pause", "scope": {"type": "ids", "ids": ids}}
    preview = _preview(client, body)
    flows[0].name = "Renamed"  # a configuration change bumps the revision
    db_session.commit()
    first = _apply(client, preview["id"], "key-a").json()
    assert first["counts"]["changed"] == 1 and first["counts"]["applied"] == 2
    # Same key replays the stored receipts; another key is refused.
    assert _apply(client, preview["id"], "key-a").json() == first
    assert _apply(client, preview["id"], "key-b").status_code == 409

    resume = _preview(client, {**body, "action": "resume"})
    monkeypatch.setattr(
        "preloop.services.work_selection.holds_permission",
        lambda db, user, permission: False,
    )
    dropped = _apply(client, resume["id"]).json()
    assert dropped["counts"]["rejected"] == resume["eligible_count"] > 0
    monkeypatch.undo()

    late = _preview(client, {**body, "action": "resume"})
    selection = crud_work_selection.get(db_session, id=uuid.UUID(late["id"]))
    selection.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    response = _apply(client, late["id"])
    assert response.status_code == 409 and response.json()["detail"] == "expired"
    assert client.get(f"/api/v1/work-selections/{late['id']}").json()["state"] == (
        "expired"
    )
    audit = (
        db_session.query(models.AuditLog)
        .filter(models.AuditLog.action == "work_selection_flow_pause")
        .count()
    )
    assert audit == 3


def test_inbound_dependency_blocks_retire(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    upstream = _flow(db_session, test_user.account_id, "Upstream")
    downstream = _flow(db_session, test_user.account_id, "Downstream")
    downstream.trigger_event_source = "flow_execution"
    downstream.trigger_config = {
        "flow_execution": {"upstream_flow_id": str(upstream.id)}
    }
    db_session.commit()
    response = client.post(f"/api/v1/flows/{upstream.id}/retire")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "has_dependents"
    preview = _preview(
        client,
        {
            "kind": "flow",
            "action": "retire",
            "scope": {"type": "ids", "ids": [str(upstream.id)]},
        },
    )
    assert preview["items_preview"][0]["reason"] == "has_dependents"
    assert client.post(f"/api/v1/flows/{downstream.id}/retire").status_code == 200
    retired = client.post(f"/api/v1/flows/{upstream.id}/retire")
    assert retired.status_code == 200 and retired.json()["is_enabled"] is False
    restored = client.post(f"/api/v1/flows/{upstream.id}/restore").json()
    assert restored["retired_at"] is None and restored["is_enabled"] is False


def test_bulk_retire_reads_flows_the_request_never_loaded(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """A real request starts with an empty session, so every field must load."""
    upstream = _flow(db_session, test_user.account_id, "Build", chat_alias="build")
    caller = _flow(
        db_session,
        test_user.account_id,
        "Caller",
        callable_flows=[{"flow": "build"}],
    )
    alone = _flow(db_session, test_user.account_id, "Alone")
    ids = {str(flow.id): flow.name for flow in (upstream, caller, alone)}
    db_session.expunge_all()
    preview = _preview(
        client,
        {
            "kind": "flow",
            "action": "retire",
            "scope": {"type": "ids", "ids": list(ids)},
        },
    )
    items = client.get(f"/api/v1/work-selections/{preview['id']}/items").json()
    assert {ids[i["target_id"]]: i["outcome"] for i in items["items"]} == {
        "Build": "blocked",
        "Caller": "eligible",
        "Alone": "eligible",
    }


def test_retired_flow_refused_on_every_start_path(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    import asyncio

    from preloop.services.flow_trigger_service import (
        FlowRetiredError,
        FlowTriggerService,
    )

    flow = _flow(
        db_session,
        test_user.account_id,
        "Hooked",
        trigger_event_source="webhook",
        webhook_config={"webhook_secret": "s3cret-example"},
    )
    run = _runs(db_session, flow, 1, status="FAILED")[0]
    db_session.commit()
    assert client.post(f"/api/v1/flows/{flow.id}/retire").status_code == 200
    manual = client.post(f"/api/v1/flows/{flow.id}/trigger", json={})
    assert manual.status_code == 409 and manual.json()["detail"] == (
        "This flow is retired."
    )
    retry = client.post(f"/api/v1/flows/executions/{run}/retry")
    assert retry.status_code == 409
    hook = client.post(f"/api/v1/webhooks/flows/{flow.id}/s3cret-example", json={})
    assert hook.status_code == 409
    service = FlowTriggerService(db_session)
    flow.trigger_event_source = "schedule"
    db_session.commit()
    assert asyncio.run(service.run_scheduled_tick(flow.id)) == "suppressed_retired"
    with pytest.raises(FlowRetiredError):
        asyncio.run(service.trigger_flow(flow_id=flow.id))


def test_flow_groups_one_membership_and_never_run(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    ran = _flow(db_session, test_user.account_id, "Ran")
    _flow(db_session, test_user.account_id, "Idle")
    multi = _flow(
        db_session,
        test_user.account_id,
        "Multi",
        git_clone_config={
            "enabled": True,
            "repositories": [
                {"tracker_id": str(uuid.uuid4()), "project_id": str(uuid.uuid4())},
                {"tracker_id": str(uuid.uuid4()), "project_id": str(uuid.uuid4())},
            ],
        },
    )
    _runs(db_session, ran, 2)
    db_session.commit()
    for by in ("preset", "tracker", "pool", "state"):
        groups = client.get("/api/v1/flows/groups", params={"by": by}).json()
        assert sum(g["flows"] for g in groups["items"]) == 3, by
    tracker = {
        g["key"]: g
        for g in client.get("/api/v1/flows/groups", params={"by": "tracker"}).json()[
            "items"
        ]
    }
    assert tracker["multiple"]["flows"] == 1 and tracker["unassigned"]["flows"] == 2
    # Largest group first, so the groups worth acting on lead the page.
    ordered = client.get("/api/v1/flows/groups", params={"by": "tracker"}).json()
    assert [g["key"] for g in ordered["items"]] == ["unassigned", "multiple"]
    never = client.get("/api/v1/flows/count", params={"never_run": "true"}).json()
    assert never == {"matched": 2, "total": 3}
    members = client.get("/api/v1/flows/groups/state/enabled/flows").json()["items"]
    drafts = client.get("/api/v1/flows/groups/state/draft/flows").json()["items"]
    assert {row["name"] for row in drafts} == {"Idle", "Multi"}
    members.extend(drafts)
    stats = {m["name"]: m for m in members}
    assert stats["Ran"]["total_runs"] == 2 and stats["Ran"]["last_run"]
    assert stats["Idle"]["last_run"] is None and stats["Idle"]["total_runs"] == 0
    assert str(multi.id) in {m["id"] for m in members}


def test_grouped_flow_catalogue_scope_and_selection(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The same account, dates and predicates bound every group and frozen action."""
    account_id = test_user.account_id
    preset = _flow(db_session, account_id, "Template", trigger_event_source="manual")
    preset.is_preset = True
    first, excluded, stale = _scheduled_flows(db_session, account_id, 3)
    first.source_preset_id = excluded.source_preset_id = stale.source_preset_id = (
        preset.id
    )
    draft = _flow(db_session, account_id, "Unconfigured")
    draft.trigger_event_source = None
    other = _flow(db_session, account_id, "Other", trigger_event_source="manual")
    for item in (first, excluded, other):
        _runs(db_session, item, 1, status="FAILED")
    _runs(db_session, stale, 1, status="FAILED", start=NOW - timedelta(days=10))
    db_session.commit()
    since = (NOW - timedelta(days=2)).isoformat()
    filters = {"type": [str(preset.id)], "status": ["failing"], "stats_since": since}
    for params, expected in [
        ({}, 6),
        ({"status": ["draft"]}, 1),
        ({"status": ["scheduled"]}, 3),
        ({"status": ["scheduled", "draft"]}, 4),
        ({"type": ["custom"], "status": ["failing"], "stats_since": since}, 1),
        ({"search": "Template"}, 4),
        (filters, 2),
    ]:
        flat = client.get("/api/v1/flows/summary", params={**params, "limit": 0})
        count = client.get("/api/v1/flows/count", params=params)
        groups = client.get("/api/v1/flows/groups", params={**params, "by": "preset"})
        assert count.json() == {"matched": expected, "total": 6}
        assert int(flat.headers["X-Total-Count"]) == expected
        assert sum(row["flows"] for row in groups.json()["items"]) == expected
    assert groups.json()["items"][0]["detail"]
    url = f"/api/v1/flows/groups/preset/{preset.id}/flows"
    page = client.get(url, params={**filters, "limit": 1}).json()
    last = client.get(url, params={**filters, "cursor": page["next_cursor"]}).json()
    assert [r["id"] for r in page["items"] + last["items"]] == [
        str(first.id),
        str(excluded.id),
    ]
    scope = {
        "type": "query",
        "filters": filters,
        "group": {"by": "preset", "key": str(preset.id)},
    }
    body = {
        "kind": "flow",
        "action": "pause",
        "scope": scope,
        "exclude_ids": [str(excluded.id)],
    }
    result = _preview(client, body)
    assert [row["target_id"] for row in result["items_preview"]] == [str(first.id)]
    assert _apply(client, result["id"]).json()["counts"]["applied"] == 1
    db_session.expire_all()
    assert not first.is_enabled
    assert all(f.is_enabled for f in (excluded, stale, draft, other, preset))
    scope["filters"] = {"unrecognized_filter": True}
    assert client.post("/api/v1/work-selections/preview", json=body).status_code == 422


def test_grouped_draft_scope_changes_without_a_revision(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A first run can move a draft out of scope without editing its config."""
    draft = _flow(db_session, test_user.account_id, "New draft")
    db_session.commit()
    scope = {"type": "query", "filters": {"status": ["draft"]}}
    preview = _preview(client, {"kind": "flow", "action": "pause", "scope": scope})
    assert preview["eligible_count"] == 1
    _runs(db_session, draft, 1)
    newcomer = _flow(db_session, test_user.account_id, "Later draft")
    db_session.commit()
    result = _apply(client, preview["id"]).json()
    assert result["counts"]["changed"] == 1 and result["counts"]["applied"] == 0
    db_session.expire_all()
    assert draft.is_enabled and newcomer.is_enabled


def test_grouped_drafts_are_outside_enabled_selection(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The state group and filter must agree with the table, even after a run."""
    draft = _flow(db_session, test_user.account_id, "New")
    started = _flow(db_session, test_user.account_id, "Started")
    draft.trigger_event_source = started.trigger_event_source = None
    _runs(db_session, started, 1, start=NOW - timedelta(days=60))
    db_session.commit()
    params = {"stats_since": (NOW - timedelta(days=1)).isoformat()}
    groups = client.get("/api/v1/flows/groups", params={"by": "state", **params})
    assert {g["key"]: g["flows"] for g in groups.json()["items"]} == {
        "enabled": 1,
        "draft": 1,
    }
    for key, flow in (("draft", draft), ("enabled", started)):
        flat = client.get("/api/v1/flows/summary", params={"status": key, **params})
        assert [row["id"] for row in flat.json()] == [str(flow.id)]
        count = client.get("/api/v1/flows/count", params={"state": key, **params})
        assert count.json() == {"matched": 1, "total": 2}
        page = client.get(f"/api/v1/flows/groups/state/{key}/flows", params=params)
        assert [row["id"] for row in page.json()["items"]] == [str(flow.id)]
        scope = {
            "type": "query",
            "filters": params,
            "group": {"by": "state", "key": key},
        }
        preview = _preview(client, {"kind": "flow", "action": "pause", "scope": scope})
        assert [row["target_id"] for row in preview["items_preview"]] == [str(flow.id)]
    _apply(client, preview["id"])
    db_session.expire_all()
    assert draft.is_enabled and not started.is_enabled


def test_grouped_saved_presets_count_but_cannot_be_paused(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Template rows have a distinct action and never become runnable by selection."""
    owned, active, excluded = _scheduled_flows(db_session, test_user.account_id, 3)
    global_preset = _flow(db_session, test_user.account_id, "Global example")
    global_preset.account_id = None
    global_preset.is_preset = owned.is_preset = True
    owned.source_preset_id = global_preset.id
    active.source_preset_id = excluded.source_preset_id = owned.id
    db_session.commit()
    flat = client.get("/api/v1/flows/summary", params={"status": "scheduled"})
    assert {item["id"] for item in flat.json()} == {
        str(flow.id) for flow in (owned, active, excluded)
    }
    assert client.get("/api/v1/flows/count").json() == {"matched": 3, "total": 3}
    url = f"/api/v1/flows/groups/preset/{global_preset.id}/flows"
    page = client.get(url).json()["items"]
    assert len(page) == 1 and page[0]["id"] == str(owned.id)
    assert page[0]["is_preset"] is True
    scope = {"type": "query", "filters": {"status": ["scheduled"]}}
    preview = _preview(
        client,
        {
            "kind": "flow",
            "action": "pause",
            "scope": scope,
            "exclude_ids": [str(excluded.id)],
        },
    )
    assert preview["eligible_count"] == preview["blocked_count"] == 1
    assert {item["target_id"]: item["reason"] for item in preview["items_preview"]} == {
        str(owned.id): "preset",
        str(active.id): None,
    }
    newcomer = _scheduled_flows(db_session, test_user.account_id, 1)[0]
    db_session.commit()
    assert _apply(client, preview["id"]).json()["counts"]["applied"] == 1
    db_session.expire_all()
    assert owned.is_enabled and excluded.is_enabled and newcomer.is_enabled
    assert not active.is_enabled
    assert (
        client.get("/api/v1/flows/count", params={"search": "Global example"}).json()[
            "matched"
        ]
        == 1
    )
    for action in ("resume", "retire"):
        review = _preview(
            client,
            {
                "kind": "flow",
                "action": action,
                "scope": {"type": "ids", "ids": [str(owned.id)]},
            },
        )
        assert review["blocked_count"] == 1 and review["eligible_count"] == 0


def _restrict_flow(monkeypatch: pytest.MonkeyPatch, hidden_id: uuid.UUID) -> None:
    """Simulate the list authorizer for a member who lost one flow."""

    def restrict(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == account_hooks.ACTION_RESOURCE_VIEW and resource.id == hidden_id:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", restrict)


def test_grouped_flow_visibility_after_preview(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Revocation removes receipt names and prevents writes to the hidden row."""
    visible, hidden = _scheduled_flows(db_session, test_user.account_id, 2)
    db_session.commit()
    scope = {"type": "query", "filters": {"status": ["scheduled"]}}
    body = {"kind": "flow", "action": "pause", "scope": scope}
    preview = _preview(client, body)
    assert preview["eligible_count"] == 2
    hidden_id = hidden.id

    _restrict_flow(monkeypatch, hidden_id)
    assert client.get("/api/v1/flows/count").json() == {"matched": 1, "total": 1}
    assert _preview(client, body)["eligible_count"] == 1
    result = _apply(client, preview["id"]).json()
    assert result["counts"]["applied"] == result["counts"]["rejected"] == 1
    items = client.get(f"/api/v1/work-selections/{preview['id']}/items").json()
    assert {row["target_id"]: row["name"] for row in items["items"]} == {
        str(visible.id): visible.name,
        str(hidden_id): None,
    }
    db_session.expire_all()
    assert hidden.is_enabled and not visible.is_enabled


def test_grouped_hidden_preset_is_not_a_search_or_label(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The visible instance does not reveal the title of a restricted template."""
    preset = _flow(db_session, test_user.account_id, "Restricted example")
    preset.is_preset = True
    instance = _flow(db_session, test_user.account_id, "Instance")
    instance.source_preset_id = preset.id
    db_session.commit()
    hidden_id = preset.id

    _restrict_flow(monkeypatch, hidden_id)
    groups = client.get("/api/v1/flows/groups", params={"by": "preset"}).json()
    assert len(groups["items"]) == 1 and groups["items"][0]["label"] == "Preset"
    params = {"search": "Restricted example"}
    assert client.get("/api/v1/flows/summary", params=params).json() == []
    assert client.get("/api/v1/flows/count", params=params).json()["matched"] == 0
    assert all(
        row["id"] != str(hidden_id)
        for row in client.get("/api/v1/flows/presets/summary").json()
    )
    scope = {"type": "query", "filters": params}
    result = _preview(client, {"kind": "flow", "action": "pause", "scope": scope})
    assert result["eligible_count"] == 0


def test_grouped_shared_flow_is_visible_but_read_only(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Account-shared rows count without exposing foreign runs or changing ownership."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Another", "is_active": True}
    )
    shared = _flow(
        db_session, other.id, "Shared example", trigger_event_source="manual"
    )
    _runs(db_session, shared, 2, status="FAILED")
    db_session.commit()
    shared_id = shared.id

    def sharing(db: Session, account_id: Any, resource_type: str) -> list[Any]:
        return [shared_id] if resource_type == account_hooks.VISIBLE_FLOW else []

    monkeypatch.setattr(account_hooks, "extra_visible_ids", sharing)
    params = {"search": "Shared example"}
    flat = client.get("/api/v1/flows/summary", params=params)
    assert int(flat.headers["X-Total-Count"]) == 1
    assert client.get("/api/v1/flows/count", params=params).json() == {
        "matched": 1,
        "total": 1,
    }
    page = client.get("/api/v1/flows/groups/state/enabled/flows", params=params)
    groups = client.get("/api/v1/flows/groups", params={"by": "state", **params})
    (group,) = groups.json()["items"]
    assert group["has_shared"] and group["latest_status"] is None
    (row,) = page.json()["items"]
    assert row["is_shared"] and row["last_run"] is None and not row["total_runs"]
    assert (
        client.get("/api/v1/flows/count", params={"status": "failing"}).json()[
            "matched"
        ]
        == 0
    )
    scope = {"type": "query", "filters": params}
    preview = _preview(client, {"kind": "flow", "action": "pause", "scope": scope})
    assert preview["blocked_count"] == 1 and preview["eligible_count"] == 0
    assert _apply(client, preview["id"]).json()["counts"]["applied"] == 0
    db_session.expire_all()
    assert shared.is_enabled


# -- Runners ---------------------------------------------------------------


def test_runner_retire_owner_last_eligible_lease_and_reconnect(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    from preloop.api.endpoints.runners import _authenticate_runner

    colleague = _other_user(db_session, test_user.account_id, "jane@example.com")
    mine = _runner(db_session, test_user, "mine", ["gpu"])
    spare = _runner(db_session, test_user, "spare", ["gpu"])
    theirs = _runner(db_session, colleague, "theirs", ["cpu"])
    _flow(db_session, test_user.account_id, "Needs gpu", runner_pool="gpu")
    db_session.commit()

    preview = _preview(
        client,
        {
            "kind": "runner",
            "action": "retire",
            "scope": {
                "type": "ids",
                "ids": [str(mine.id), str(spare.id), str(theirs.id)],
            },
        },
    )
    reasons = {i["target_id"]: i["reason"] for i in preview["items_preview"]}
    assert reasons[str(theirs.id)] == "not_owner"
    # Retiring both gpu runners together would strand the flow.
    assert reasons[str(mine.id)] == "last_eligible_runner"
    assert client.post(f"/api/v1/runners/{theirs.id}/retire").status_code == 403
    impact = client.get(f"/api/v1/runners/{mine.id}/impact").json()
    assert impact["flows"][0]["other_eligible_runners"] == 1

    # Mine holds work; retiring it keeps the assignment.
    execution = _runs(
        db_session, _flow(db_session, test_user.account_id, "x"), 1, status="RUNNING"
    )[0]
    db_session.add(
        models.FlowRunnerAssignment(runner_id=mine.id, execution_id=execution)
    )
    db_session.commit()
    revision = mine.revision
    response = client.post(f"/api/v1/runners/{mine.id}/retire")
    assert response.status_code == 200, response.text
    assert response.json()["retired_at"] and response.json()["revision"] == revision + 1
    db_session.expire_all()
    mine = crud_flow_runner.get(db_session, id=mine.id)
    assert mine.running_execution_ids == [execution]
    assert crud_flow_runner.claim_free_slot(db_session, runner_id=mine.id) is None
    db_session.rollback()
    matches = crud_flow_runner.find_matching(
        db_session, account_id=test_user.account_id, pool="gpu"
    )
    assert [row.id for row in matches] == [spare.id]
    token = "runner-token-example"
    from preloop.services.runner_service import hash_runner_token

    mine.token_hash = hash_runner_token(token)
    db_session.commit()
    assert _authenticate_runner(db_session, mine.id, token).id == mine.id
    # Last eligible: spare is now the only gpu runner.
    blocked = client.post(f"/api/v1/runners/{spare.id}/retire")
    assert blocked.status_code == 409
    # Work finished: reconnect refused.
    db_session.query(models.FlowRunnerAssignment).delete()
    db_session.commit()
    db_session.expire_all()
    with pytest.raises(HTTPException) as refused:
        _authenticate_runner(db_session, mine.id, token)
    assert refused.value.status_code == 403
    groups = client.get(
        "/api/v1/runners/groups", params={"by": "pool", "include_retired": "true"}
    ).json()["items"]
    assert sum(g["runners"] for g in groups) == 3
    assert client.get("/api/v1/runners/count").json()["matched"] == 2


def test_cause_label_fallback() -> None:
    from preloop.services.flow_failure_category import failure_category_label

    assert failure_category_label(None) == "Cause unknown"
    assert failure_category_label("publication_failed") == "Publication failed"
    assert failure_category_label("none") == "No failure"
    assert failure_category_label("model_auth") == "Model credentials rejected"
    assert failure_category_label("brand_new_cause") == "Brand new cause"


def test_fifty_thousand_runs_group_quickly(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Ad-hoc scale check, skipped unless PRELOOP_SCALE_CHECK is set."""
    import os
    import time

    if not os.environ.get("PRELOOP_SCALE_CHECK"):
        pytest.skip("scale check runs on request")
    flows = [_flow(db_session, test_user.account_id, f"Scale {i}") for i in range(50)]
    for index, flow in enumerate(flows):
        _runs(
            db_session,
            flow,
            1000,
            status="FAILED" if index % 3 == 0 else "SUCCEEDED",
            category="tool_error" if index % 3 == 0 else None,
        )
    db_session.commit()
    for by in ("flow", "outcome", "cause"):
        started = time.monotonic()
        assert client.get("/api/v1/runs/groups", params={"by": by}).status_code == 200
        print(by, round(time.monotonic() - started, 3))
    started = time.monotonic()
    assert client.get("/api/v1/runs/count").json()["matched"] == 50000
    print("count", round(time.monotonic() - started, 3))


def test_flow_link_scopes_groups_paging_and_stop(
    client: TestClient, run_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A linked flow narrows counts, search, members and the frozen stop set."""
    params = {"flow_id": str(run_seed["b"].id), "search": "triage"}
    assert client.get("/api/v1/runs/count", params=params).json()["matched"] == 10
    assert _groups(client, "cause", **params, status="failed")["items"]
    assert not _groups(client, "flow", **{**params, "search": "Alpha"})["items"]
    foreign = str(run_seed["foreign"].id)
    assert not _groups(client, "flow", flow_id=foreign)["items"]
    page = client.get(
        "/api/v1/runs/groups/outcome/failed/runs", params={**params, "limit": 1}
    ).json()
    assert page["next_cursor"] and page["items"][0]["flow_id"] == params["flow_id"]
    preview = _preview(
        client,
        {
            "kind": "run",
            "action": "stop",
            "scope": {"type": "query", "filters": params},
        },
    )
    assert preview["eligible_count"] == 2 and preview["already_count"] == 8
    monkeypatch.setattr(
        "preloop.services.console_groups.filter_viewable", lambda *_: []
    )
    assert _apply(client, preview["id"]).json()["counts"]["rejected"] == 2


def test_runner_visibility_is_rechecked_before_apply(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An owner losing access after preview cannot retire the hidden runner."""
    runner = _runner(db_session, test_user, "Build", ["cpu"])
    db_session.commit()
    preview = _preview(
        client,
        {
            "kind": "runner",
            "action": "retire",
            "scope": {"type": "ids", "ids": [str(runner.id)]},
        },
    )
    assert preview["eligible_count"] == 1
    monkeypatch.setattr(
        "preloop.services.console_groups.filter_viewable", lambda *_: []
    )
    assert _apply(client, preview["id"]).json()["counts"]["rejected"] == 1
    db_session.refresh(runner)
    assert runner.retired_at is None


def test_run_status_and_columns(client: TestClient, run_seed: dict[str, Any]) -> None:
    """Raw states intersect broad outcomes and every grouped read."""
    flow = str(run_seed["b"].id)
    path = f"/api/v1/runs/groups/flow/{flow}"
    filters = {"flow_id": flow, "status": "failed", "exact_status": "TIMEOUT"}
    groups = _groups(client, "flow", **filters)
    assert groups["items"][0]["runs"] == 2
    assert client.get("/api/v1/runs/count", params=filters).json()["matched"] == 2
    assert client.get(path + "/count", params=filters).json()["matched"] == 2
    rows = client.get(path + "/runs", params=filters).json()["items"]
    assert {row["status"] for row in rows} == {"TIMEOUT"}
    assert {
        "token_usage",
        "model_alias",
        "agent_type",
        "tool_calls_count",
        "runner",
        "trigger_subject_ci",
        "precheck_skip_count",
        "resume_of",
        "has_session",
    } <= rows[0].keys()
    assert client.get(path + "/runs", params={"exact_status": "bad"}).status_code == 422
    for by in ("bad", "started,-started"):
        assert client.get(path + "/runs", params={"sort": by}).status_code == 422
    for by in (
        "flow,-started",
        "model,-tools",
        "-tokens,tokens-cached,tokens-out",
        "status,duration",
    ):
        result = client.get(path + "/runs", params={"sort": by})
        assert result.status_code == 200 and len(result.json()["items"]) == 10
    params = {"sort": "-cost,subject,-tokens-in", "limit": 1}
    url = f"/api/v1/runs/groups/flow/{run_seed['a'].id}/runs"
    first = client.get(url, params=params).json()
    assert first["items"][0]["estimated_cost_usd"] == 0.5
    second = client.get(url, params={**params, "cursor": first["next_cursor"]}).json()
    assert first["items"][0]["id"] != second["items"][0]["id"]


def test_active_group_stop_is_frozen_and_rechecks_each_attempt(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An arrival, exclusion, state drift or revoked access cannot widen Stop."""
    flow = _flow(db_session, test_user.account_id, "Review work")
    ids = _runs(db_session, flow, 4, status="PENDING")
    _runs(db_session, flow, 51)
    _runs(db_session, flow, 1, status="WAITING_FOR_HUMAN")
    db_session.commit()
    body = {
        "kind": "run",
        "action": "stop",
        "scope": {
            "type": "query",
            "filters": {"active_only": True, "exact_status": "PENDING"},
            "group": {"by": "flow", "key": str(flow.id)},
        },
        "exclude_ids": [str(ids[3])],
    }
    preview = _preview(client, body)
    assert preview["eligible_count"] == 3 and preview["already_count"] == 0
    assert {i["target_id"] for i in preview["items_preview"]} == set(map(str, ids[:3]))
    late = _runs(db_session, flow, 1, status="PENDING")[0]

    def current(target: uuid.UUID) -> models.FlowExecution:
        row = crud_flow_execution.get(db_session, id=target, refresh=True)
        assert row is not None
        return row

    current(ids[1]).status = "RUNNING"
    db_session.commit()
    with patch(
        "preloop.services.work_selection.holds_permission",
        side_effect=[True, True, False],
    ):
        response = _apply(client, preview["id"])
    assert response.status_code == 200
    counts = response.json()["counts"]
    assert counts["applied"] == counts["changed"] == counts["rejected"] == 1
    assert _apply(client, preview["id"]).json() == response.json()
    assert _apply(client, preview["id"], "other").status_code == 409
    db_session.expire_all()
    assert current(ids[0]).status == "STOPPED"
    for target in [ids[2], ids[3], late]:
        assert current(target).status == "PENDING"
    receipts = client.get(
        f"/api/v1/work-selections/{preview['id']}/items", params={"outcome": "rejected"}
    ).json()
    assert [i["target_id"] for i in receipts["items"]] == [str(ids[2])]


def test_receipts_after_visibility_loss(
    client: TestClient, run_seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing object access redacts frozen labels but preserves decisions."""
    preview = _preview(
        client,
        {
            "kind": "run",
            "action": "stop",
            "scope": {"type": "query", "filters": {"active_only": True}},
        },
    )
    assert preview["eligible_count"] == 2
    assert all(item["subject"] for item in preview["items_preview"])
    monkeypatch.setattr(
        "preloop.services.console_groups.get_authorizer", lambda: object()
    )
    monkeypatch.setattr(
        "preloop.services.console_groups.filter_viewable", lambda *_: []
    )
    assert _apply(client, preview["id"]).json()["counts"]["rejected"] == 2
    page = client.get(f"/api/v1/work-selections/{preview['id']}/items").json()
    assert len(page["items"]) == 2
    for item in page["items"]:
        assert item["outcome"] == "rejected"
        assert not item["name"] and not item["subject"]


def test_run_selection_validation_and_permission(
    client: TestClient, run_seed: dict[str, Any]
) -> None:
    """Malformed filters cannot broaden Stop. View does not imply execute."""
    url = "/api/v1/work-selections/preview"
    body = {"kind": "run", "action": "stop"}
    for filters in [
        {"flow": "invalid"},
        {"flow_id": "invalid"},
        {"active_only": "typo"},
        {"search": ["invalid"]},
        {"exact_status": ["FAILED"]},
        {"status": "invalid"},
    ]:
        response = client.post(
            url,
            json={
                **body,
                "scope": {"type": "query", "filters": filters},
            },
        )
        assert response.status_code == 422
    with patch("preloop.services.work_selection.has_permission", return_value=False):
        preview = _preview(
            client,
            {
                **body,
                "scope": {"type": "query", "filters": {"active_only": True}},
            },
        )
        assert preview["eligible_count"] == 0 and preview["blocked_count"] == 2
        path = "/api/v1/runs/groups/outcome/running/runs"
        assert not client.get(path).json()["items"][0]["can_stop"]


def test_stop_replays_after_partial_command_failure(
    client: TestClient, run_seed: dict[str, Any]
) -> None:
    """Resume skips committed commands and failed receipts replay unchanged."""
    preview = _preview(
        client,
        {
            "kind": "run",
            "action": "stop",
            "scope": {"type": "query", "filters": {"active_only": True}},
        },
    )
    selection_id = preview["id"]
    from preloop.services import work_selection

    stop = work_selection._stop_one
    calls: list[str] = []

    async def interrupted(
        db: Session, user: Any, item: Any, bus: Any
    ) -> tuple[str, str | None]:
        calls.append(str(item.target_id))
        if len(calls) == 1:
            return await stop(db, user, item, bus)
        raise ConnectionError("Command unavailable")

    with patch.object(work_selection, "_stop_one", interrupted):
        result = _apply(client, selection_id).json()
        assert result["counts"]["applied"] == result["counts"]["failed"] == 1
        assert _apply(client, selection_id).json() == result
        assert len(set(calls)) == len(calls) == 2
    failed = client.get(
        f"/api/v1/work-selections/{selection_id}/items", params={"outcome": "failed"}
    ).json()
    assert [row["target_id"] for row in failed["items"]] == calls[1:]


def test_stop_disconnect_resumes_unreceipted_targets_only(
    client: TestClient, run_seed: dict[str, Any]
) -> None:
    """A lost connection between batches does not repeat completed commands."""
    from preloop.services import work_selection

    preview = _preview(
        client,
        {
            "kind": "run",
            "action": "stop",
            "scope": {"type": "query", "filters": {"active_only": True}},
        },
    )
    selection_id = preview["id"]
    pending = crud_work_selection.pending_items
    reads = 0

    def disconnect(*args: Any, **kwargs: Any) -> Any:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise ConnectionError("Disconnected between batches")
        return pending(*args, **kwargs)

    with patch.object(
        work_selection, "_stop_one", wraps=work_selection._stop_one
    ) as command:
        with (
            patch.object(work_selection, "APPLY_BATCH_SIZE", 1),
            patch.object(crud_work_selection, "pending_items", disconnect),
            pytest.raises(ConnectionError),
        ):
            _apply(client, selection_id)
        partial = client.get(f"/api/v1/work-selections/{selection_id}").json()
        assert partial["state"] == "applying" and partial["counts"]["applied"] == 1
        assert _apply(client, selection_id, "other").status_code == 409
        assert _apply(client, selection_id).json()["counts"]["applied"] == 2
        assert command.await_count == 2


def test_active_scope_limits_after_filtering_and_exclusions(
    client: TestClient, run_seed: dict[str, Any]
) -> None:
    """Finished attempts on other pages cannot crowd out active work."""
    body = {
        "kind": "run",
        "action": "stop",
        "scope": {"type": "query", "filters": {"active_only": True}},
    }
    attempts = _preview(client, body)["items_preview"]
    with patch("preloop.services.work_selection.MAX_SELECTION_TARGETS", 1):
        assert (
            client.post("/api/v1/work-selections/preview", json=body).status_code == 422
        )
        review = _preview(client, {**body, "exclude_ids": [attempts[0]["target_id"]]})
    assert review["eligible_count"] == 1
    assert review["items_preview"] == attempts[1:]
