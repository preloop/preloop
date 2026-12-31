"""Frame, authorization and receipts for the three Reports destinations."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import compliance_check, delivery_reports
from preloop.models import crud, models
from preloop.models.crud import (
    console_preference,
    crud_expected_device,
    delivery_schedule,
)
from preloop.models.crud.governance_review import (
    crud_governance_finding,
    crud_governance_review_run,
)
from preloop.services import delivery_schedule as schedule
from tests.endpoints.test_delivery_report_policy import _project
from tests.endpoints.test_delivery_reports import _flow, _report, _run

BASE = "/api/v1/delivery-reports"
CHECK = "/api/v1/compliance-checks"
WEEKLY = "/api/v1/weekly-findings"
NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)


@pytest.fixture
def reader(db_session: Session, test_user: models.User) -> models.User:
    """Enable the new routes for just this person."""
    state = console_preference.get(db_session, test_user)
    console_preference.update(
        db_session, test_user, revision=state.revision, changes={"new_console": True}
    )
    return test_user


def test_frame_off(client: TestClient) -> None:
    """The old frame retains its original report contract."""
    assert client.get(BASE).status_code == 200
    assert client.post(BASE + "/count", json={}).status_code == 404


def test_dst() -> None:
    """Spring gaps roll forward and a repeated wall time fires only once."""
    draft = schedule.ScheduleDraft(
        project="example/app",
        recipients=[uuid4()],
        weekday=6,
        zone="Europe/Madrid",
        at="02:30",
    )
    spring = schedule.next_occurrence(draft, datetime(2026, 3, 28, tzinfo=UTC))
    assert spring == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    fall = schedule.next_occurrence(draft, datetime(2026, 10, 24, tzinfo=UTC))
    assert fall.hour == 0
    assert schedule.next_occurrence(draft, fall) - fall == timedelta(days=7, hours=1)


@pytest.mark.parametrize("lost", [False, True])
def test_schedule(
    client: TestClient,
    db_session: Session,
    reader: models.User,
    monkeypatch: pytest.MonkeyPatch,
    lost: bool,
) -> None:
    """Preview is read-only. A revoked recipient never receives a report."""
    project = _project(db_session, reader.account_id, "example/app")
    org = crud.crud_organization.get(
        db_session, id=project.organization_id, account_id=str(reader.account_id)
    )
    assert org is not None
    crud.crud_tracker_scope_rule.create(
        db_session,
        obj_in={
            "tracker_id": org.tracker_id,
            "identifier": org.identifier,
            "scope_type": "ORGANIZATION",
            "rule_type": "INCLUDE",
        },
    )
    _flow(db_session, reader.account_id, report=True)
    path = BASE + "/schedules"
    draft = {"project": "example/app", "recipients": [str(reader.id)], "velocity": True}
    assert client.post(path, json={**draft, "zone": "Invalid/Zone"}).status_code == 422
    assert (
        client.post(path, json={**draft, "recipients": [str(uuid4())]}).status_code
        == 422
    )
    preview = client.post(path, json=draft)
    assert preview.status_code == 200, preview.text
    assert not delivery_schedule.schedules(db_session, reader.account_id)
    recipient = preview.json()["recipients"][0]
    assert recipient["samples"] == {"open": True, "export": True, "outside": False}
    trial = client.post(path, json={**draft, "sample_project": "example/other"})
    assert trial.json()["recipients"][0]["samples"]["custom"] is False
    assert (
        client.post(
            path,
            json={**draft, "zone": "Europe/Madrid", "review": preview.json()["review"]},
        ).status_code
        == 409
    )
    confirm = {**draft, "review": preview.json()["review"]}
    assert client.post(path, json=confirm).status_code == 200
    assert client.post(path, json=confirm).status_code == 409
    tick = delivery_schedule.schedules(db_session, reader.account_id)[0].next_at
    if lost:
        monkeypatch.setattr(schedule, "can_receive", lambda *args: False)
    assert schedule.deliver_due(db_session, tick)
    assert not schedule.deliver_due(db_session, tick)
    receipts = client.get(path).json()["receipts"]
    assert len(receipts) == 1
    assert receipts[0]["status"] == ("access_lost" if lost else "delivered")
    assert bool(receipts[0]["execution_id"]) != lost
    inbox = client.get("/api/v1/console/inbox?kind=assignments").json()
    assert len(inbox["items"]) == (0 if lost else 1)
    if not lost:
        assert inbox["items"][0]["evidence"]["report_id"] == receipts[0]["execution_id"]
        summary = client.get(
            BASE + "/" + receipts[0]["execution_id"] + "/summary"
        ).json()
        assert (
            "tab=velocity&repository=example%2Fapp"
            in summary["report"]["velocity_path"]
        )
        next_tick = delivery_schedule.schedules(db_session, reader.account_id)[
            0
        ].next_at
        monkeypatch.setattr(schedule, "can_receive", lambda *args: False)
        assert not client.get("/api/v1/console/inbox?kind=assignments").json()["items"]
        assert schedule.deliver_due(db_session, next_tick)
        status = client.get(path).json()
        assert status["schedules"][0]["last_success"] == receipts[0]["at"]
        assert status["receipts"][0]["status"] == "access_lost"


def test_delivery_page(
    client: TestClient,
    reader: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Server filters, section counts, keyset ties, cost gating and account isolation."""
    flow = _flow(db_session, reader.account_id, report=True)
    for _ in range(2):
        run = _run(db_session, flow, hours=1, result=_report(56))
    assert client.post(BASE + "/count", json={"project": "example/app"}).json() == {
        "matched": 2,
        "total": 2,
    }
    first = client.post(BASE + "/page?limit=1", json={}).json()
    second = client.post(BASE + "/page?cursor=" + first["nextCursor"], json={}).json()
    assert first["items"][0]["id"] != second["items"][0]["id"]
    path = f"{BASE}/{run.id}"
    assert client.post(path + "/work/count", json={}).json()["matched"] == 56
    assert (
        client.post(
            path + "/work/count", json={"anchor": "project-example-app"}
        ).json()["matched"]
        == 56
    )
    assert not client.post(path + "/work/page", json={"anchor": "area-other"}).json()[
        "items"
    ]
    assert len(client.post(path + "/work/page", json={}).json()["items"]) == 50
    assert client.get(f"{BASE}/{uuid4()}/summary").status_code == 404
    assert client.get(path + "/summary").json()["cost_usd"] == 1.5
    monkeypatch.setattr(
        delivery_reports, "permitted", lambda db, u, p: p != "view_cost"
    )
    data = client.get(path + "/summary").json()
    assert "cost_usd" not in data and "spend" not in data["report"]
    assert "cost_usd" not in client.post(BASE + "/page", json={}).json()["items"][0]
    monkeypatch.setattr(delivery_reports, "own_work_user_id", lambda db, u: uuid4())
    assert client.post(BASE + "/count", json={}).json() == {"matched": 0, "total": 0}
    assert not client.post(BASE + "/page", json={}).json()["items"]


def test_silent_device_history(
    client: TestClient,
    reader: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing report remains in the denominator after roster changes."""
    devices = [
        {"device_ref_hash": x * 64, "platform": "linux", "attributes": {}} for x in "ab"
    ]
    crud_expected_device.replace(
        db_session, account_id=reader.account_id, devices=devices
    )
    crud_expected_device.touch_last_reported_at(
        db_session,
        account_id=reader.account_id,
        device_ref_hash="a" * 64,
        at=datetime.now(UTC),
    )
    db_session.commit()
    assert client.post(CHECK, json={"rules": {}}).status_code == 422
    rules = client.get(CHECK).json()["rules"]
    assert client.post(CHECK, json={"rules": {"removed": 1}}).status_code == 409
    result = client.post(CHECK, json={"rules": rules}).json()
    assert result["eligible"] == 2
    assert (
        client.post(CHECK + "/count", json={"state": "Passed"}).json()["matched"] == 0
    )
    crud_expected_device.replace(
        db_session, account_id=reader.account_id, devices=devices[1:]
    )
    db_session.commit()
    assert client.post(CHECK, json={"rules": rules}).json()["eligible"] == 1
    path = f"{CHECK}/{result['id']}/export"
    original = client.get(path).json()
    assert original["reporting"] == 1 and original["eligible"] == 2
    assert original["controls"][0]["gaps"][0]["id"] == "b" * 64
    assert client.get(f"{CHECK}/{uuid4()}/export").status_code == 404
    monkeypatch.setattr(
        compliance_check, "inventory_collection_enabled", lambda account: False
    )
    disabled = client.post(CHECK, json={"rules": rules}).json()
    item = client.post(CHECK + "/page", json={"check": disabled["id"]}).json()["items"][
        0
    ]
    assert item["result"] == "Unknown" and item["reporting"] == 0
    assert client.get(path).json() == original
    monkeypatch.setattr(
        compliance_check, "permitted", lambda db, u, p: p != "view_policies"
    )
    assert client.get(path).status_code == 403


def test_review_history(
    client: TestClient,
    reader: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cost-only projection, restricted audit evidence, stale edits and restoration."""
    manager = compliance_check.get_plugin_manager()
    monkeypatch.setattr(
        manager,
        "get_enabled_features",
        lambda: {"features": {"governance_review": True}},
    )
    monkeypatch.setattr(
        compliance_check,
        "permitted",
        lambda db, u, p: p in {"view_cost", "manage_policies"},
    )
    run = crud_governance_review_run.create_run(
        db_session,
        account_id=reader.account_id,
        window_start=NOW - timedelta(days=7),
        window_end=NOW,
    )
    model = crud.crud_ai_model.create_with_account(
        db_session,
        account_id=str(reader.account_id),
        obj_in=dict(
            name="Review model", provider_name="openai", model_identifier="sample"
        ),
    )
    usage = crud.crud_api_usage.create(
        db_session,
        obj_in=dict(
            account_id=reader.account_id,
            user_id=reader.id,
            ai_model_id=model.id,
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=1,
            action_type="model_gateway",
        ),
    )
    rows = crud_governance_finding.insert_findings(
        db_session,
        account_id=reader.account_id,
        findings=[
            {
                "run_id": run.id,
                "kind": kind,
                "category": "unused_tools",
                "severity": "low",
                "title": "Unused tool",
                "suggestion": "Check scope.",
                "fingerprint": kind,
                "rule_ref": "prefer.tools",
                "user_id": reader.id,
                "evidence": [
                    {
                        "source": "audit",
                        "excerpt": "restricted",
                        "audit_event_id": str(uuid4()),
                    },
                    {
                        "source": "usage",
                        "excerpt": "No price",
                        "ai_model_id": str(model.id),
                    },
                    {
                        "source": "usage",
                        "excerpt": "No price",
                        "ai_model_id": str(uuid4()),
                    },
                    {
                        "source": "usage",
                        "excerpt": "No price",
                        "api_usage_id": str(usage.id),
                    },
                ],
            }
            for kind in ("inefficiency", "violation")
        ],
    )
    assert client.post(WEEKLY + "/count", json={}).json() == {"matched": 1, "total": 1}
    owners = client.get(WEEKLY + "/owners?limit=1").json()
    assert [row["id"] for row in owners["items"]] == [str(reader.id)]
    assert not client.get(WEEKLY + "/owners?cursor=" + str(reader.id)).json()["items"]
    path = WEEKLY + "/" + str(next(r.id for r in rows if r.kind == "inefficiency"))
    response = client.get(path)
    assert "restricted" not in response.text and "prefer.tools" not in response.text
    assert "Evidence unavailable" in response.text
    assert "ai_model_id" not in response.text
    monkeypatch.setattr(
        compliance_check,
        "permitted",
        lambda db, u, p: (
            p in {"view_cost", "view_ai_models", "edit_ai_models", "manage_policies"}
        ),
    )
    evidence = client.get(path).json()["evidence"]
    assert evidence[1]["ai_model_id"] == str(model.id)
    assert "ai_model_id" not in evidence[2]
    assert evidence[3]["ai_model_id"] == str(model.id)
    for decision in ("acknowledge", "reopen", "dismiss", "restore"):
        payload = {
            "decision": decision,
            "revision": response.json()["revision"],
            "reason": "Reviewed the evidence.",
        }
        assert client.post(path + "/decisions", json=payload).status_code == 200
        assert client.post(path + "/decisions", json=payload).status_code == 409
        response = client.get(path)
    assert len(response.json()["history"]) == 4
    assert response.json()["state"] == "Open"
    assert response.json()["week"].startswith("2026-12-09")
    assert client.post(WEEKLY + "/count", json={"state": "open"}).json()["matched"] == 1
    monkeypatch.setattr(
        compliance_check, "permitted", lambda db, u, p: p == "view_policies"
    )
    assert client.get(path).status_code == 404
    monkeypatch.setattr(manager, "get_enabled_features", lambda: {"features": {}})
    assert client.post(WEEKLY + "/count", json={}).status_code == 404


def test_pr_cost_keeps_retries_and_null_price(
    client: TestClient, reader: models.User, db_session: Session
) -> None:
    """One priced run and one unknown run contribute exactly once."""
    from preloop.models.crud.issue_cost import crud_issue_cost

    report = _report()
    key = "https://github.com/example/app/pull/42"
    report["shipped"][0]["url"] = key
    flow = _flow(db_session, reader.account_id, report=True)
    run = _run(db_session, flow, hours=0, result=report)
    for i, price in enumerate((0.05, None)):
        attempt = _run(db_session, flow, hours=i + 1, result={})
        crud_issue_cost.upsert_fact(
            db_session,
            values={
                "account_id": reader.account_id,
                "execution_id": attempt.id,
                "flow_id": flow.id,
                "pr_key": key,
                "status": "SUCCEEDED",
                "start_time": datetime(2026, 10, 20, tzinfo=UTC),
                "estimated_cost": price,
                "link": "pull_request",
            },
        )
    db_session.commit()
    item = client.post(f"{BASE}/{run.id}/work/page", json={}).json()["items"][0]
    assert item["cost_usd"] == 0.05
    assert len(item["runs"]) == 2 and item["unpriced"] == 1


def test_cross_project_title(
    client: TestClient, reader: models.User, db_session: Session
) -> None:
    """An explicit foreign follow-up must not fall through to the local project."""
    report = _report()
    report["follow_ups"][0]["project"] = "example/other"
    run = _run(
        db_session,
        _flow(db_session, reader.account_id, report=True),
        hours=0,
        result=report,
    )
    result = client.post(
        f"{BASE}/{run.id}/actions",
        json={"kind": "open_issue", "index": 0, "title": "Review scope"},
    )
    assert result.status_code == 403


@pytest.mark.parametrize("with_cost", [True, False])
def test_failed_email_is_not_replayed(
    with_cost: bool,
    client: TestClient,
    reader: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed mail handoff has a receipt. Repeating the tick cannot send twice."""
    from unittest.mock import Mock

    project = _project(db_session, reader.account_id, "example/app")
    org = crud.crud_organization.get(
        db_session, id=project.organization_id, account_id=str(reader.account_id)
    )
    assert org is not None
    crud.crud_tracker_scope_rule.create(
        db_session,
        obj_in={
            "tracker_id": org.tracker_id,
            "identifier": org.identifier,
            "scope_type": "ORGANIZATION",
            "rule_type": "INCLUDE",
        },
    )
    _flow(db_session, reader.account_id, report=True)
    crud.crud_user.update(db_session, db_obj=reader, obj_in={"email_verified": True})
    monkeypatch.setattr(schedule, "email_is_configured", lambda: True)
    from preloop.services import pull_request_cost

    snapshot = dict(
        per_pull_request=dict(shown=True, counted=5, of=6, mean=1.25, subtotal=6.25),
        rows=[],
    )
    monkeypatch.setattr(pull_request_cost, "snapshot", Mock(return_value=snapshot))
    original = schedule.permitted
    monkeypatch.setattr(
        schedule,
        "permitted",
        lambda db, user, action, *args: (
            with_cost if action == "view_cost" else original(db, user, action, *args)
        ),
    )
    mail = Mock(return_value=False)
    monkeypatch.setattr(schedule, "send_email", mail)
    draft = schedule.ScheduleDraft(
        project="example/app", recipients=[reader.id], email=True
    )
    draft.review = schedule.review_schedule(db_session, reader, draft, NOW)["review"]
    schedule.review_schedule(db_session, reader, draft, NOW)
    tick = schedule.next_occurrence(draft, NOW)
    assert schedule.deliver_due(db_session, tick)
    assert not schedule.deliver_due(db_session, tick)
    receipt = client.get(BASE + "/schedules").json()["receipts"][0]
    assert receipt["email"] == "failed" and receipt["status"] == "delivered"
    mail.assert_called_once()
    assert (
        "Cost per pull request: $1.25 est. (5 of 6)." in mail.call_args.args[2]
    ) == with_cost
    snapshot["per_pull_request"]["mean"] = 100
    saved = client.post(BASE + "/page", json={}).json()["items"][0]
    assert saved["cost"]["per_pull_request"] == 1.25
    assert (
        client.post(BASE + "/count", json={"state": "Delivered"}).json()["matched"] == 1
    )
    assert (
        client.post(BASE + "/count", json={"q": "example/app"}).json()["matched"] == 1
    )


def test_report_spend_refusal_across_reads(
    client: TestClient,
    reader: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An account veto hides every amount and attribution even on empty pages."""
    from preloop.plugins import account_hooks

    blocked = {"view_cost"}
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda context, action, resource: account_hooks.Decision(
            "deny" if action in blocked else "allow"
        ),
    )
    flow = _flow(db_session, reader.account_id, report=True)
    visible = {"invoice_usd": 12, "cost": "label", "hours": 3}
    runs = []
    for index, price in enumerate([None, 0, 1.25]):
        report = _report()
        report["spend"]["cost_usd"] = price
        report["shipped"][0].update(
            cost_usd=price,
            runs=[{"cost_usd": price}],
            unpriced=int(price is None),
            metadata={
                **visible,
                "premium_requests": 2,
                "token_metadata": {},
                "total_tokens": 45,
                "estimated_cost": price,
                "monthly_usd": 25,
                "spent_this_month_usd": price,
                "credit_available_usd": 50,
                "priced_usd": price,
                "attributed_executions": 4,
                "report_markdown": f"Current amount {price}",
            },
        )
        report["delta"]["previous_report"] = {**visible, "spend_usd": "1.25"}
        report["reviewer_week"] = {"project_id": "project"}
        runs.append(_run(db_session, flow, hours=index, result=report))

    weeks = client.post(BASE + "/page", json={}).json()
    assert weeks["cost_withheld"] is True
    assert len(weeks["items"]) == 3
    for row in weeks["items"]:
        assert row["cost_withheld"] is True
        assert {"cost_usd", "cost_per_pr"}.isdisjoint(row)
    masked = []
    for run in runs:
        path = f"{BASE}/{run.id}"
        summary = client.get(path + "/summary").json()
        assert summary["cost_withheld"] is True and "cost_usd" not in summary
        assert {"reviewer_week", "spend"}.isdisjoint(summary["report"])
        assert summary["report"]["delta"]["previous_report"] == visible
        work = client.post(path + "/work/page", json={}).json()
        assert work["cost_withheld"] is True
        (item,) = work["items"]
        assert {"cost_usd", "runs", "unpriced"}.isdisjoint(item)
        assert item["metadata"] == visible
        assert (
            client.post(path + "/work/page", json={"q": "absent"}).json()[
                "cost_withheld"
            ]
            is True
        )
        detail = client.get(path).json()
        assert detail["cost_withheld"] is True and detail["cost_usd"] is None
        assert detail["report"]["shipped"][0]["metadata"] == visible
        assert detail["report"]["delta"]["previous_report"] == visible
        assert "report_markdown" not in detail["report"]
        masked.append((detail["report"], summary["report"], work))
        assert (
            client.get(f"/api/v1/flows/executions/{run.id}/metrics").status_code == 403
        )
    assert masked[0] == masked[1] == masked[2]
    blocked.clear()
    rows = client.post(BASE + "/page", json={}).json()["items"]
    for row, amount in zip(rows, [1.25, 0, None], strict=True):
        assert row["cost_withheld"] is False
        assert row["cost_usd"] == row.get("cost_per_pr") == amount
        path = f"{BASE}/{row['id']}"
        summary = client.get(path + "/summary").json()
        assert summary["cost_withheld"] is False and summary["cost_usd"] == amount
        assert summary["report"]["delta"]["previous_report"]["spend_usd"] == "1.25"
        work = client.post(path + "/work/page", json={}).json()
        assert work["cost_withheld"] is False
        assert work["items"][0]["cost_usd"] == amount
    blocked.add("view_flows")
    assert client.get(BASE).status_code == 403
    assert client.get(path).status_code == 403
    assert client.post(BASE + "/page", json={}).status_code == 403
    assert client.get(path + "/summary").status_code == 403
    assert client.post(path + "/work/page", json={}).status_code == 403


def test_snapshot_visibility(
    client: TestClient,
    reader: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Snapshot totals require cost access and names stay on scoped work pages."""
    from preloop.services.delivery_report_email import render_email

    report = _report()
    key = "https://github.com/example/app/pull/42"
    report["shipped"][0]["url"] = key
    report["pull_request_cost"] = dict(
        per_pull_request=dict(mean=1.25, shown=True, counted=5, of=6, subtotal=6.25),
        rows=[dict(key=key, amount=1.25, parts={}, status="Estimated")],
    )
    flow = _flow(db_session, reader.account_id, report=True)
    run = _run(db_session, flow, hours=1, result=report)
    path = f"{BASE}/{run.id}"
    row = client.post(BASE + "/page", json={}).json()["items"][0]
    assert row["cost"]["per_pull_request"] == 1.25
    assert (
        "rows"
        not in client.get(path + "/summary").json()["report"]["pull_request_cost"]
    )
    assert (
        client.post(path + "/work/page", json={}).json()["items"][0]["cost_usd"] == 1.25
    )
    for allowed in (False, True):
        _, text, html = render_email(
            report,
            link="https://example.com",
            opt_out="https://example.com",
            include_cost=allowed,
        )
        for message in (text, html):
            assert ("$1.25 est. (5 of 6)" in message) == allowed
    monkeypatch.setattr(
        delivery_reports, "permitted", lambda db, user, action: action != "view_cost"
    )
    assert "pull_request_cost" not in client.get(path).text
    assert "pull_request_cost" not in client.get(path + "/summary").text
    assert "cost" not in client.post(BASE + "/page", json={}).json()["items"][0]
    monkeypatch.setattr(
        delivery_reports,
        "permitted",
        lambda db, user, action: action != "view_projects",
    )
    assert "pull_request_cost" not in client.get(path).text
    assert "parts" not in client.post(path + "/work/page", json={}).json()["items"][0]
