# ruff: noqa: F811 - imported fixtures are test parameters
"""The account flow governor over the API (#2542)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from preloop.api.endpoints import flow_governor as module
from preloop.models.crud import crud_flow, crud_flow_execution
from tests.endpoints.test_flow_precheck_api import _body, project, reader  # noqa: F401
from tests.services.test_flow_precheck_engine import pr

URL = "/api/v1/flow-governor"
FLOWS_URL = "/api/v1/flows"
BOT = "preloop[bot]"
BOT_CAP = {
    "id": "bot_pr_cap",
    "type": "open_pull_requests",
    "authors": {"include": [BOT]},
    "min_count": 2,
}
POLICY = {"enabled": True, "escalate_after_hours": 6, "rules": [BOT_CAP]}
OBEY = {"governor": "obey", "checks": []}


def _governed_flow(client: Any, project: Any, **extra: Any) -> dict:
    response = client.post(FLOWS_URL, json=_body(project, precheck=OBEY, **extra))
    assert response.status_code == 200, response.text
    return response.json()


def test_no_policy_reads_as_the_defaults(client) -> None:
    response = client.get(URL)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enabled"] is False
    assert body["rules"] == []
    assert body["escalate_after_hours"] == 6
    assert body["revision"] == 0
    assert body["active_holds"] == []
    assert response.headers["ETag"] == '"0"'


def test_put_round_trips_and_bumps_the_revision(client) -> None:
    first = client.put(URL, json=POLICY, headers={"If-Match": '"0"'})
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 1
    assert first.headers["ETag"] == '"1"'
    assert first.json()["rules"] == [BOT_CAP]

    # What GET returns can be written back unchanged.
    read = client.get(URL).json()
    echoed = {k: read[k] for k in ("enabled", "escalate_after_hours", "rules")}
    assert client.put(URL, json=echoed).status_code == 200
    assert client.get(URL).json()["revision"] == 2

    second = client.put(URL, json={**POLICY, "enabled": False})
    assert second.json()["revision"] == 3
    assert client.get(URL).json()["enabled"] is False


def test_a_stale_if_match_is_refused(client) -> None:
    client.put(URL, json=POLICY)
    stale = client.put(URL, json=POLICY, headers={"If-Match": '"0"'})
    assert stale.status_code == 412, stale.text
    assert stale.json()["detail"]["current_revision"] == 1
    assert stale.headers["ETag"] == '"1"'
    assert client.get(URL).json()["revision"] == 1
    assert client.put(URL, json=POLICY, headers={"If-Match": "nope"}).status_code == 400


@pytest.mark.parametrize(
    "rule",
    [
        {"id": "x", "type": "failed_ci_runs"},
        {"id": "x", "type": "issues"},
        {**BOT_CAP, "repositories": ["acme/app"]},
        {**BOT_CAP, "needs_any": ["failing_checks"]},
        {**BOT_CAP, "exclude": {"active_execution": False}},
        {"id": "x", "type": "ci_queue"},
        {**BOT_CAP, "surprise": 1},
    ],
)
def test_invalid_rules_are_refused(client, rule: dict) -> None:
    response = client.put(URL, json={"enabled": True, "rules": [rule]})
    assert response.status_code == 422, response.text
    assert client.get(URL).json()["revision"] == 0


def test_more_than_eight_rules_are_refused(client) -> None:
    rules = [{**BOT_CAP, "id": f"cap_{n}"} for n in range(9)]
    assert client.put(URL, json={"rules": rules}).status_code == 422


def test_a_change_needs_edit_flows_and_is_audited(client, monkeypatch) -> None:
    checked: list[str] = []

    def check(db: Any, user: Any, name: str) -> None:
        checked.append(name)

    monkeypatch.setattr(module, "ensure_permission_in_oss", check)
    with patch.object(module, "log_config_change") as audit:
        response = client.put(URL, json=POLICY)
    assert response.status_code == 200, response.text
    assert checked == ["edit_flows"]
    audit.assert_called_once()
    kwargs = audit.call_args.kwargs
    assert kwargs["config_type"] == "flow_governor"
    assert kwargs["action"] == "updated"
    assert kwargs["old_value"] is None
    assert kwargs["new_value"]["revision"] == 1

    def refuse(db: Any, user: Any, name: str) -> None:
        raise HTTPException(status_code=403, detail=f"needs {name}")

    monkeypatch.setattr(module, "ensure_permission_in_oss", refuse)
    with patch.object(module, "log_config_change") as audit:
        assert client.put(URL, json=POLICY).status_code == 403
    audit.assert_not_called()
    assert client.get(URL).status_code == 403


def test_active_holds_name_the_held_flow(client, db_session, project) -> None:
    client.put(URL, json=POLICY)
    created = _governed_flow(client, project)
    _governed_flow(client, project)  # obeys, not held
    crud_flow_execution.record_precheck_skip(
        db_session,
        flow_id=created["id"],
        trigger_event_details={
            "source": "schedule",
            "payload": {
                "precheck": {
                    "decision": "skip",
                    "reason": "held",
                    "governor": {"held_by": "bot_pr_cap", "measured": 3},
                }
            },
        },
        reason="held",
        summary="Held by bot_pr_cap: 3 open pull requests, cap 2",
    )
    [hold] = client.get(URL).json()["active_holds"]
    assert hold["flow_id"] == created["id"]
    assert hold["flow_name"] == created["name"]
    assert hold["held_by"] == "bot_pr_cap"
    assert hold["held_since"]


def test_evaluate_lists_held_flows_and_records_nothing(
    client, db_session, project, reader
) -> None:
    reader["r"].prs = [pr(n, author=BOT) for n in (1, 2, 3)]
    held = _governed_flow(client, project)
    client.post(FLOWS_URL, json=_body(project))  # no pre-check: not listed
    client.put(URL, json=POLICY)

    response = client.post(f"{URL}/evaluate", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["policy_revision"] == 1
    [result] = body["flows"]
    assert result["flow_id"] == held["id"]
    assert result["action"] == "held"
    assert result["held_by"] == "bot_pr_cap"
    assert result["governor"]["measured"] == 3
    assert result["rules"]["bot_pr_cap"]["matched"] is True
    assert crud_flow_execution.get_multi(db_session, flow_id=held["id"]) == []


def test_evaluate_a_draft_for_one_flow(client, project, reader) -> None:
    reader["r"].prs = [pr(1, author=BOT)]
    created = _governed_flow(client, project)
    response = client.post(
        f"{URL}/evaluate",
        json={"flow_id": created["id"], "policy": POLICY},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["policy_revision"] == 0
    assert body["flows"][0]["action"] == "pass"


def test_evaluate_refuses_a_flow_that_does_not_obey(client, project) -> None:
    created = client.post(FLOWS_URL, json=_body(project)).json()
    response = client.post(f"{URL}/evaluate", json={"flow_id": created["id"]})
    assert response.status_code == 422


def test_evaluate_needs_run_permission(client, project, reader) -> None:
    created = _governed_flow(client, project)
    with patch(
        "preloop.services.flow_trigger_service.FlowTriggerService._authorize_flow_run",
        new=AsyncMock(side_effect=PermissionError("denied by policy")),
    ):
        named = client.post(f"{URL}/evaluate", json={"flow_id": created["id"]})
        everything = client.post(f"{URL}/evaluate", json={})
    assert named.status_code == 403
    assert everything.status_code == 200
    assert everything.json()["flows"] == []


def test_get_governed_lists_only_obeying_flows(client, db_session, project) -> None:
    obeying = _governed_flow(client, project)
    client.post(
        FLOWS_URL,
        json=_body(
            project,
            precheck={"checks": [{"id": "stale_prs", "type": "open_pull_requests"}]},
        ),
    )
    flow = crud_flow.get(db_session, id=obeying["id"])
    governed = crud_flow.get_governed(db_session, account_id=flow.account_id)
    assert [str(f.id) for f in governed] == [obeying["id"]]


def test_switching_the_policy_off_ends_every_hold(client, db_session, project) -> None:
    """No "Held now", no summary hold and no escalation once it is off."""
    created = _governed_flow(client, project)
    client.put(URL, json=POLICY)
    crud_flow_execution.record_precheck_skip(
        db_session,
        flow_id=created["id"],
        trigger_event_details={
            "source": "schedule",
            "payload": {
                "precheck": {
                    "decision": "skip",
                    "reason": "held",
                    "governor": {
                        "held_by": "bot_pr_cap",
                        "rule_type": "open_pull_requests",
                        "measured": 3,
                        "threshold": 2,
                    },
                }
            },
        },
        reason="held",
        summary="Held by bot_pr_cap: 3 open pull requests, cap 2",
    )

    def summary_stats() -> dict:
        rows = client.get(
            f"{FLOWS_URL}/summary", params={"include_stats": "true"}
        ).json()
        [row] = [r for r in rows if r["id"] == created["id"]]
        return row["execution_stats"]

    assert len(client.get(URL).json()["active_holds"]) == 1
    stats = summary_stats()
    assert stats["held_by"] == "bot_pr_cap"
    assert stats["hold"]["measured"] == 3
    assert stats["hold"]["threshold"] == 2

    client.put(URL, json={**POLICY, "enabled": False})
    assert client.get(URL).json()["active_holds"] == []
    stats = summary_stats()
    assert stats["held_since"] is None and stats["hold"] is None


def test_a_racing_first_save_is_a_412_not_a_500(client, db_session) -> None:
    from sqlalchemy.exc import IntegrityError

    real_commit = db_session.commit
    calls = {"n": 0}

    def commit() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise IntegrityError("insert", {}, Exception("duplicate account_id"))
        real_commit()

    with patch.object(db_session, "commit", side_effect=commit):
        response = client.put(URL, json=POLICY, headers={"If-Match": '"0"'})
    assert response.status_code == 412, response.text


def test_the_account_wide_dry_run_is_capped(client, project, reader, monkeypatch):
    monkeypatch.setattr(module, "MAX_EVALUATED_FLOWS", 1)
    _governed_flow(client, project)
    _governed_flow(client, project)
    body = client.post(f"{URL}/evaluate", json={}).json()
    assert len(body["flows"]) == 1
    assert body["truncated"] is True


def test_presets_are_never_governed(client, db_session, project) -> None:
    created = _governed_flow(client, project)
    flow = crud_flow.get(db_session, id=created["id"])
    flow.is_preset = True
    db_session.commit()
    assert crud_flow.get_governed(db_session, account_id=flow.account_id) == []
