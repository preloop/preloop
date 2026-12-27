"""Hosted review setup: coverage, reserved events and posted receipts (#3260).

Builds on the client-side checks of #3209 and moves deduplication to the
server: the reviewer and its event reservations commit together, so two
administrators cannot create overlapping reviewers. Real database, synthetic
fixtures; no provider is called.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_flow,
    crud_flow_execution,
    crud_organization,
    crud_project,
    crud_review_publication_receipt,
    crud_tracker,
    crud_tracker_scope_rule,
    review_scope,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tracker import TrackerCreate
from tests.bound_session import bound_session_factory


@pytest.fixture(autouse=True)
def _env(db_session, monkeypatch):
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory",
        lambda: bound_session_factory(db_session),
    )


def _tracker(db_session, test_user, kind):
    tracker = crud_tracker.create(
        db_session,
        obj_in=TrackerCreate(
            name=f"{kind} tracker",
            tracker_type=kind,
            url="https://example.com",
            api_key="synthetic",
            account_id=test_user.account_id,
            is_active=True,
        ).model_dump(),
    )
    tracker.is_valid = True
    db_session.flush()
    return tracker


def _project(db_session, tracker, name="api"):
    suffix = uuid.uuid4().hex[:6]
    org = crud_organization.create(
        db_session,
        obj_in={
            "name": "example",
            "identifier": f"example-{suffix}",
            "tracker_id": tracker.id,
            "is_active": True,
        },
    )
    crud_tracker_scope_rule.create(
        db_session,
        obj_in={
            "tracker_id": tracker.id,
            "scope_type": "ORGANIZATION",
            "identifier": org.identifier,
            "rule_type": "INCLUDE",
        },
    )
    project = crud_project.create(
        db_session,
        obj_in={
            "name": name,
            "identifier": f"{name}-{suffix}",
            "slug": f"example/{name}-{suffix}",
            "organization_id": org.id,
            "is_active": True,
        },
    )
    db_session.flush()
    return project


@pytest.fixture
def model(db_session, test_user):
    row = crud_ai_model.create(
        db_session,
        obj_in={
            "name": "Reviewer model",
            "provider_name": "openai",
            "model_identifier": "synthetic-reviewer",
            "meta_data": {
                "pricing": {"input_price_per_1k": 0.001, "output_price_per_1k": 0.002}
            },
            "account_id": test_user.account_id,
        },
    )
    db_session.flush()
    return row


@pytest.fixture
def preset(db_session, test_user):
    row = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=f"Reviewer preset {uuid.uuid4().hex[:6]}",
            prompt_template="Review {{trigger_event.payload}}",
            agent_type="codex",
            agent_config={"limits": {"max_usd": 50}},
            git_clone_config={"review_publication": {"required": True}},
            is_preset=True,
            allowed_mcp_tools=[
                {"server_name": "preloop-mcp", "tool_name": name}
                for name in ("get_pull_request", "update_pull_request")
            ],
        ),
        account_id=test_user.account_id,
    )
    with patch("preloop.api.endpoints.flows._review_preset", return_value=row):
        yield row


def _enable(client, tracker, project, model, **extra):
    body = {
        "request_id": str(uuid.uuid4()),
        "tracker_id": str(tracker.id),
        "project_id": str(project.id),
        "ai_model_id": str(model.id),
        "trigger": "opened",
        "rights_confirmed": True,
        **extra,
    }
    if "plan_digest" not in body:
        preview = client.get(
            "/api/v1/flows/review-setup/coverage",
            params={
                k: body[k]
                for k in ("tracker_id", "project_id", "ai_model_id", "trigger")
            },
        )
        body["plan_digest"] = (
            preview.json()["repositories"][0].get("plan_digest")
            if preview.is_success
            else None
        ) or "0" * 64
    return client.post("/api/v1/flows/review-setup/enable", json=body)


@pytest.mark.parametrize(
    ("kind", "opened"),
    [
        ("github", "pull_request_opened"),
        ("gitlab", "merge_request_opened"),
        ("azure_devops", "pull_request_opened"),
        ("bitbucket", "pull_request_opened"),
    ],
)
def test_each_provider_maps_its_open_event_and_reserves_it(
    client, db_session, test_user, model, preset, kind, opened
):
    tracker = _tracker(db_session, test_user, kind)
    project = _project(db_session, tracker)

    response = _enable(client, tracker, project, model, trigger="updates")

    assert response.status_code == 200, response.text
    flow = crud_flow.get(db_session, id=uuid.UUID(response.json()["flow_id"]))
    assert flow.trigger_event_types[0] == opened
    assert flow.runner_pool == "server"
    assert flow.trigger_project_ids == [str(project.id)]
    reserved = review_scope.for_projects(
        db_session, test_user.account_id, tracker.id, [project.id]
    )
    assert sorted(row.event for row in reserved) == sorted(flow.trigger_event_types)


def test_rights_must_be_confirmed(client, db_session, test_user, model, preset):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)

    response = _enable(client, tracker, project, model, rights_confirmed=False)

    assert response.status_code == 422
    assert response.json()["detail"] == "Confirm this sign-in can post reviews."


def test_the_same_request_returns_the_same_reviewer(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    request_id = str(uuid.uuid4())

    first = _enable(client, tracker, project, model, request_id=request_id).json()
    again = _enable(client, tracker, project, model, request_id=request_id).json()

    assert again == {"state": "existing", "flow_id": first["flow_id"]}
    other = _project(db_session, tracker, name="another")
    assert (
        _enable(client, tracker, other, model, request_id=request_id).status_code == 409
    )
    with patch("preloop.api.endpoints.flows.filter_viewable", return_value=[]):
        hidden = _enable(client, tracker, project, model, request_id=request_id)
    assert hidden.status_code == 404
    assert first["flow_id"] not in hidden.text


def test_reviewer_names_say_the_repository_not_its_id(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    first, second = _project(db_session, tracker), _project(db_session, tracker)

    names = []
    for project in (first, second):
        flow_id = _enable(client, tracker, project, model).json()["flow_id"]
        names.append(crud_flow.get(db_session, id=flow_id).name)
        assert str(project.id) not in names[-1]

    assert names == ["PR review · api", f"PR review · {second.slug}"]


def test_a_second_admin_gets_the_existing_reviewer_not_a_duplicate(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    first = _enable(client, tracker, project, model).json()

    # Overlapping: the second wants opened and updated, the first has opened.
    second = _enable(client, tracker, project, model, trigger="updates")

    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["message"] == "These events overlap an existing reviewer."
    assert detail["reviewer"]["id"] == first["flow_id"]
    count = (
        db_session.query(models.Flow)
        .filter(models.Flow.source_preset_id == preset.id)
        .count()
    )
    assert count == 1


def test_reservation_conflict_rolls_back_the_new_reviewer(
    client, db_session, test_user, model, preset
):
    """Simulate a race lost after the coverage check: the reservation decides."""
    tracker = _tracker(db_session, test_user, "gitlab")
    project = _project(db_session, tracker)
    winner = _enable(client, tracker, project, model).json()

    with patch("preloop.models.crud.review_scope.overlapping_flows", return_value=[]):
        loser = _enable(client, tracker, project, model)

    assert loser.status_code == 409, loser.text
    assert loser.json()["detail"]["reviewer"]["id"] == winner["flow_id"]
    count = (
        db_session.query(models.Flow)
        .filter(models.Flow.source_preset_id == preset.id)
        .count()
    )
    assert count == 1


def test_a_legacy_reviewer_without_reservation_blocks_and_is_linked(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    legacy = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Older reviewer",
            prompt_template="review",
            agent_type="codex",
            agent_config={},
            trigger_event_source=str(tracker.id),
            trigger_event_types=["pull_request_opened"],
            is_enabled=False,
        ),
        account_id=test_user.account_id,
    )

    coverage = client.get(
        "/api/v1/flows/review-setup/coverage",
        params={"tracker_id": str(tracker.id), "project_id": [str(project.id)]},
    ).json()
    response = _enable(client, tracker, project, model)

    row = coverage["repositories"][0]
    assert row["state"] == "paused"
    assert row["reviewers"][0]["id"] == str(legacy.id)
    assert response.status_code == 409


def test_a_reviewer_the_caller_cannot_see_stays_opaque(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    _enable(client, tracker, project, model)

    with patch("preloop.api.endpoints.flows.filter_viewable", return_value=[]):
        coverage = client.get(
            "/api/v1/flows/review-setup/coverage",
            params={"tracker_id": str(tracker.id), "project_id": [str(project.id)]},
        ).json()
        second = _enable(client, tracker, project, model, trigger="updates")

    row = coverage["repositories"][0]
    assert row["reviewers"] == [] and row["hidden_reviewers"] == 1
    assert second.json()["detail"]["reviewer"] == {
        "id": None,
        "name": None,
        "hidden": True,
    }


def test_no_history_gives_no_estimate_rather_than_zero(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)

    coverage = client.get(
        "/api/v1/flows/review-setup/coverage",
        params={"tracker_id": str(tracker.id), "project_id": [str(project.id)]},
    ).json()

    assert coverage["estimate"]["per_review"] is None
    assert coverage["estimate"]["basis"].startswith("Estimate unavailable")
    assert coverage["repositories"][0]["state"] == "uncovered"


def test_coverage_keeps_repository_state_without_cost_access(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """Cost access controls the historical estimate independently of coverage."""
    from tests.endpoints.test_flow_execution_totals import _gateway_row

    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    run = _attempt(db_session, flow_id)
    _gateway_row(db_session, test_user, run.id, 0.125, flow_id=flow_id)

    def coverage() -> dict[str, Any]:
        result: dict[str, Any] = client.get(
            "/api/v1/flows/review-setup/coverage",
            params={"tracker_id": str(tracker.id), "project_id": str(project.id)},
        ).json()
        return result

    visible = coverage()
    assert visible["estimate"]["per_review"] == 0.125
    with patch("preloop.services.work_selection.holds_permission", return_value=False):
        limited = coverage()
    assert limited["repositories"] == visible["repositories"]
    assert limited["estimate"]["per_review"] is None
    assert "access" in limited["estimate"]["basis"]
    params = {
        "tracker_id": str(tracker.id),
        "project_id": str(project.id),
        "ai_model_id": str(model.id),
    }
    with (
        patch("preloop.services.work_selection.holds_permission", return_value=False),
        patch.object(review_scope, "comparable_usage") as usage,
    ):
        quoted = client.get("/api/v1/flows/review-setup/coverage", params=params).json()
        receipt = client.get(
            "/api/v1/flows/review-setup/receipts", params={"flow_id": flow_id}
        ).json()
    usage.assert_not_called()
    assert quoted["estimate"] == limited["estimate"]
    assert quoted["repositories"][0]["state"] == "covered"
    assert receipt["first_attempt"]["id"] == str(run.id)
    assert receipt["first_attempt"]["estimated_cost"] is None


def test_only_a_matching_provider_receipt_counts_as_posted(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    url = f"/api/v1/flows/review-setup/receipts?flow_id={flow_id}"

    assert client.get(url).json()["first_attempt"] is None

    skipped, run = (
        crud_flow_execution.create(
            db_session,
            obj_in=FlowExecutionCreate(
                flow_id=uuid.UUID(flow_id),
                status=status,
                trigger_event_details={"source": "github"},
            ),
        )
        for status in ("SKIPPED", "SUCCEEDED")
    )
    db_session.flush()
    finished = client.get(url).json()
    # A finished run is not a posted review.
    assert finished["first_attempt"]["id"] == str(run.id)
    assert finished["first_posted"] is None

    crud_review_publication_receipt.record(
        db_session,
        account_id=test_user.account_id,
        execution_id=run.id,
        provider="gitlab",
        repository="example/api",
        pull_request=7,
        review_action="comment",
        provider_review_id=11,
    )
    db_session.flush()
    assert client.get(url).json()["first_posted"] is None

    proof = crud_review_publication_receipt.record(
        db_session,
        account_id=test_user.account_id,
        execution_id=run.id,
        provider="github",
        repository=project.slug,
        pull_request=7,
        review_action="comment",
        provider_review_id=12,
    )
    db_session.flush()
    assert client.get(url).json()["first_posted"] is None
    run.result = {
        "review_publication": {"status": "published", "receipt_id": str(proof.id)}
    }
    for path, number, sha in (
        ("other/api", 7, "a"),
        (project.slug, 8, "a"),
        (project.slug, 7, "b"),
        (project.slug, 7, "a"),
    ):
        proof.head_sha = "a" * 40
        run.trigger_event_details = {
            "source": "github",
            "tracker_id": str(tracker.id),
            "project_id": str(project.id),
            "payload": {
                "repository": {"full_name": path},
                "pull_request": {"number": number, "head": {"sha": sha * 40}},
            },
        }
        db_session.flush()
        posted = client.get(url).json()["first_posted"]
        if path != project.slug or number != 7 or sha != "a":
            assert posted is None
    assert posted["review_url"].endswith("/pull/7#pullrequestreview-12")
    assert posted["provider_review_id"] == "12"
    assert posted["execution_id"] == str(run.id)
    assert skipped.id != run.id
    proof.provider_review_id = "opaque"
    db_session.flush()
    assert client.get(url).json()["first_posted"]["review_url"] is None
    for field in ("tracker_id", "project_id", "source"):
        previous = run.trigger_event_details
        run.trigger_event_details = {**previous, field: "different"}
        db_session.flush()
        assert client.get(url).json()["first_posted"] is None
        run.trigger_event_details = previous


def _usage(
    db_session: Session,
    test_user: models.User,
    execution: models.FlowExecution,
    cost: float | None,
    source: str = "catalog",
) -> models.ApiUsage:
    usage = models.ApiUsage(
        account_id=test_user.account_id,
        flow_execution_id=execution.id,
        endpoint="/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        action_type="model_request",
        estimated_cost=cost,
        cost_source=source,
    )
    db_session.add(usage)
    return usage


def _attempt(db_session, flow_id, status="SUCCEEDED"):
    row = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=uuid.UUID(flow_id),
            status=status,
            trigger_event_details={"source": "github"},
        ),
    )
    db_session.flush()
    return row


def _post(
    db_session: Session,
    test_user: models.User,
    execution: models.FlowExecution,
    pull: int,
    tracker: models.Tracker,
    project: models.Project,
    provider: str = "github",
    review: int = 1,
) -> None:
    """Give synthetic receipts distinct times within the test transaction."""
    receipt = crud_review_publication_receipt.record(
        db_session,
        account_id=test_user.account_id,
        execution_id=execution.id,
        provider=provider,
        repository=project.slug,
        pull_request=pull,
        review_action="comment",
        provider_review_id=review,
    )
    if provider == "github":
        execution.trigger_event_details = {
            "source": "github",
            "tracker_id": str(tracker.id),
            "project_id": str(project.id),
            "payload": {
                "repository": {"full_name": project.slug},
                "pull_request": {"number": pull, "head": {"sha": "a" * 40}},
            },
        }
        execution.result = {
            "review_publication": {"status": "published", "receipt_id": str(receipt.id)}
        }
        receipt.head_sha = "a" * 40
    # PostgreSQL now() is constant across the test's savepoints.
    crud_review_publication_receipt.update(
        db_session,
        db_obj=receipt,
        obj_in={"created_at": receipt.created_at + timedelta(microseconds=review)},
        commit=False,
    )


def _finish_runs(db: Session, flow_id: str) -> None:
    """Exercise the terminal fact hook after a test populates usage."""
    from preloop.services.issue_cost_rollup import record_execution_finished

    db.flush()
    for run in crud_flow_execution.get_by_flow(db, uuid.UUID(flow_id)):
        record_execution_finished(db, run)


def test_partial_review_average(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """A missing price and a failure without delivery stay beside the average."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow = _enable(client, tracker, project, model).json()["flow_id"]
    for i in range(1, 7):
        run = _attempt(db_session, flow)
        _usage(db_session, test_user, run, 0.12 if i < 6 else None)
        _post(db_session, test_user, run, i, tracker, project, review=i)
    _usage(db_session, test_user, _attempt(db_session, flow, "FAILED"), 0.31)
    _finish_runs(db_session, flow)
    path = f"/api/v1/flows/{flow}/review-cost"
    body = client.get(path).json()
    assert body["per_review"] == pytest.approx(0.12)
    summary = body["summary"]["per_review"]
    assert summary["counted"] == 5 and summary["of"] == 6
    assert summary["no_review"] == {"attempts": 1, "amount": 0.31}
    with patch("preloop.services.work_selection.holds_permission", return_value=False):
        assert client.get(path).status_code == 403


@pytest.mark.parametrize("with_tracker", [True, False])
def test_reviews_started_from_ci_are_counted(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
    with_tracker: bool,
) -> None:
    """A CI start names the pull request, never the tracker or its project."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    flow = db_session.get(models.Flow, uuid.UUID(flow_id))
    if not with_tracker:
        flow.trigger_event_source = None
    runs = []
    for number in range(1, 6):
        run = _attempt(db_session, flow_id)
        _usage(db_session, test_user, run, 0.1)
        _post(db_session, test_user, run, number, tracker, project, review=number)
        event = dict(run.trigger_event_details)
        del event["tracker_id"], event["project_id"]
        run.trigger_event_details = event
        runs.append(run)
    # A receipt for another commit is no proof, and no "posted nothing" either.
    event = {**runs[4].trigger_event_details}
    event["payload"] = {
        **event["payload"],
        "pull_request": {"number": 5, "head": {"sha": "b" * 40}},
    }
    runs[4].trigger_event_details = event
    _usage(db_session, test_user, _attempt(db_session, flow_id, "FAILED"), 0.3)
    skipped = _attempt(db_session, flow_id)
    skipped.result = {"review_publication": {"status": "already_reviewed"}}
    _usage(db_session, test_user, skipped, 0.2)
    lost = _attempt(db_session, flow_id)
    lost.result = {"review_publication": {"status": "unverified"}}
    _usage(db_session, test_user, lost, 0.4)
    _finish_runs(db_session, flow_id)

    body = client.get(f"/api/v1/flows/{flow_id}/review-cost").json()
    summary = body["summary"]["per_review"]
    assert summary["of"] == 4 and body["posted"] == 4
    assert summary["no_review"]["attempts"] == 2
    assert summary["no_review"]["amount"] == pytest.approx(0.5)
    assert summary["unknown"]["attempts"] == 2
    assert summary["unknown"]["amount"] == pytest.approx(0.5)
    assert body["latest_posted"]["execution_id"] == str(runs[3].id)
    # Nothing here proves the reader may see the repository.
    assert body["latest_posted"]["repository"] is None


def test_cost_per_review_divides_metered_attempts_by_distinct_posts(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    url = f"/api/v1/flows/{flow_id}/review-cost?days=30"

    empty = client.get(url).json()
    assert empty["posted"] == 0 and empty["per_review"] is None

    first, retry, other = (_attempt(db_session, flow_id) for _ in range(3))
    _usage(db_session, test_user, first, 0.03)
    _usage(db_session, test_user, retry, 0.05)
    _usage(db_session, test_user, other, 0.02)
    _post(db_session, test_user, first, 7, tracker, project, review=1)
    # A duplicate delivery on the same pull request counts once.
    _post(db_session, test_user, retry, 7, tracker, project, review=2)
    _post(db_session, test_user, other, 8, tracker, project, review=3)
    # Another provider's receipt is not this reviewer's post.
    _post(
        db_session, test_user, other, 9, tracker, project, provider="gitlab", review=4
    )
    db_session.flush()

    _finish_runs(db_session, flow_id)
    body = client.get(url).json()

    assert body["attempts"] == 3
    assert body["posted"] == 2
    assert body["cost"] == pytest.approx(0.10)
    assert body["complete"] is True
    assert body["per_review"] is None
    assert body["summary"]["per_review"]["reason"] == "too_few"
    assert body["first_posted"]["pull_request"] == "7"
    assert body["latest_posted"]["pull_request"] == "8"


def test_unpriced_attempts_make_the_subtotal_partial(
    client, db_session, test_user, model, preset
):
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    run = _attempt(db_session, flow_id)
    _usage(db_session, test_user, run, 0.04)
    _usage(db_session, test_user, run, None, source="unpriced")
    _post(db_session, test_user, run, 7, tracker, project)

    _finish_runs(db_session, flow_id)
    body = client.get(f"/api/v1/flows/{flow_id}/review-cost").json()

    assert body["unpriced_requests"] == 1
    assert body["complete"] is False
    assert body["per_review"] is None
    assert body["cost"] == pytest.approx(0.04)


def test_cost_needs_worker_proof_and_full_case_coverage(
    client: Any, db_session: Session, test_user: models.User, model: Any, preset: Any
) -> None:
    """A case with no meter or mismatched publication cannot imply a free post."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    url = f"/api/v1/flows/{flow_id}/review-cost?days=7"
    run = _attempt(db_session, flow_id)
    _post(db_session, test_user, run, 7, tracker, project)
    db_session.flush()
    _finish_runs(db_session, flow_id)
    missing = client.get(url).json()
    assert missing["unmetered_cases"] == 1
    assert missing["cost"] is None
    assert missing["per_review"] is None and not missing["complete"]
    _usage(db_session, test_user, run, 0)
    db_session.flush()
    _finish_runs(db_session, flow_id)
    free = client.get(url).json()
    assert free["posted"] == 1 and free["summary"]["per_review"]["subtotal"] == 0
    proof, event = run.result, run.trigger_event_details
    run.result = {}
    db_session.flush()
    assert client.get(url).json()["posted"] == 0
    run.result = proof
    for field in ("source", "tracker_id", "project_id"):
        run.trigger_event_details = {**event, field: "other"}
        db_session.flush()
        assert client.get(url).json()["first_posted"] is None
    run.trigger_event_details = {
        **event,
        "payload": {
            **event["payload"],
            "pull_request": {"number": 7, "head": {"sha": "b" * 40}},
        },
    }
    db_session.flush()
    assert client.get(url).json()["posted"] == 0
    run.trigger_event_details = event
    failed = _attempt(db_session, flow_id, "FAILED")
    _usage(db_session, test_user, failed, 0.02)
    _usage(db_session, test_user, failed, 5, "unpriced")
    _usage(db_session, test_user, failed, None, "unpriced")
    skipped = _attempt(db_session, flow_id, "SKIPPED")
    _usage(db_session, test_user, skipped, 50)
    db_session.flush()
    _finish_runs(db_session, flow_id)
    partial = client.get(url).json()
    assert partial["posted"] == 1 and partial["attempts"] == 2
    assert partial["unpriced_cases"] == 1 and partial["unpriced_requests"] == 2
    assert partial["cost"] == pytest.approx(0.02)
    assert partial["per_review"] is None


def test_cost_scopes_metering_dates_currency_and_bounded_receipts(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: Any,
    preset: Any,
) -> None:
    """Only real model calls in range contribute to a USD cost per post."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    url = f"/api/v1/flows/{flow_id}/review-cost?days="
    first = _attempt(db_session, flow_id)
    _post(db_session, test_user, first, 3, tracker, project)
    _usage(db_session, test_user, first, 0.00002).action_type = "model_gateway"
    _usage(db_session, test_user, first, 15).flow_id = preset.id
    _usage(db_session, test_user, first, 20).action_type = "read"
    _usage(db_session, test_user, first, 30).meta_data = {
        "purpose": "replay_validation"
    }
    old = _attempt(db_session, flow_id)
    old.start_time -= timedelta(days=8)
    _post(db_session, test_user, old, 4, tracker, project, review=2)
    _usage(db_session, test_user, old, 10).currency = "EUR"
    db_session.flush()
    _finish_runs(db_session, flow_id)
    week = client.get(url + "7").json()
    assert week["posted"] == week["attempts"] == week["priced_requests"] == 1
    assert week["per_review"] is None
    receipt = client.get(
        "/api/v1/flows/review-setup/receipts", params={"flow_id": flow_id}
    ).json()
    assert receipt["latest_attempt"]["estimated_cost"] == pytest.approx(0.00002)
    coverage = client.get(
        "/api/v1/flows/review-setup/coverage", params={"tracker_id": str(tracker.id)}
    ).json()
    assert coverage["estimate"]["per_review"] == pytest.approx(0.00002)
    month = client.get(url + "30").json()
    assert month["posted"] == month["attempts"] == 2
    assert month["per_review"] is None and month["unpriced_cases"] == 1
    assert month["cost"] == pytest.approx(0.00002)
    full = client.get(url + "90").json()
    assert full["posted"] == 2 and "posts_truncated" not in full
    assert full["latest_posted"] is not None


def test_cost_keeps_case_links_without_revealing_hidden_repositories(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: Any,
    preset: Any,
) -> None:
    """An authorized aggregate need not name a restricted repository."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    run = _attempt(db_session, flow_id)
    _usage(db_session, test_user, run, 0.01)
    _post(db_session, test_user, run, 7, tracker, project)
    db_session.flush()
    _finish_runs(db_session, flow_id)
    url = f"/api/v1/flows/{flow_id}/review-cost"

    def allowed(db: Session, user: models.User, permission: str) -> bool:
        return permission != "view_projects"

    with patch("preloop.services.work_selection.holds_permission", side_effect=allowed):
        hidden = client.get(url).json()
    assert hidden["posted"] == 1 and hidden["per_review"] is None
    assert hidden["first_posted"]["execution_id"] == str(run.id)
    assert hidden["first_posted"]["repository"] is None
    assert hidden["latest_posted"]["pull_request"] is None
    project.is_active = False
    db_session.flush()
    assert project.slug not in client.get(url).text


def test_setup_prices_complete_runs_and_binds_the_preview(
    client: Any,
    db_session: Any,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """Only comparable complete review attempts enter the model estimate."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    earlier = _project(db_session, tracker, "web")
    flow_id = _enable(client, tracker, earlier, model).json()["flow_id"]
    for size in (1000, 1000, 2000, 2000, 3000):
        run = _attempt(db_session, flow_id)
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                flow_execution_id=run.id,
                endpoint="/v1/responses",
                method="POST",
                status_code=200,
                duration=0.1,
                action_type="model_gateway",
                prompt_tokens=size,
                completion_tokens=1000,
                ai_model_id=model.id,
            )
        )
    _attempt(db_session, flow_id)
    db_session.flush()
    params = {
        "tracker_id": str(tracker.id),
        "project_id": str(project.id),
        "ai_model_id": str(model.id),
    }
    data = client.get("/api/v1/flows/review-setup/coverage", params=params).json()
    assert "try to post" in data["preview"]["sentence"]
    assert data["estimate"]["samples"] == 5
    assert data["estimate"]["attempts"] == 6
    assert data["estimate"]["low"] == pytest.approx(0.003)
    assert data["estimate"]["high"] == pytest.approx(0.005)
    row = data["repositories"][0]
    assert len(row["samples"]) == 3
    assert row["samples"][1]["preview"]["outcome"] != "allowed"
    model.meta_data = {"pricing": {"price_per_1k": 0.3}}
    db_session.flush()
    assert (
        _enable(
            client, tracker, project, model, plan_digest=row["plan_digest"]
        ).status_code
        == 409
    )


def test_setup_uses_gateway_denial_and_rechecks_role(
    client: Any,
    db_session: Any,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """A later deny and a revoked project permission both stop a reviewed enable."""
    from preloop.models import schemas
    from preloop.models.crud import crud_tool_configuration, crud_tool_access_rule

    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    params = {
        "tracker_id": str(tracker.id),
        "project_id": str(project.id),
        "ai_model_id": str(model.id),
    }
    path = "/api/v1/flows/review-setup/coverage"
    plan = client.get(path, params=params).json()["repositories"][0]
    with patch(
        "preloop.api.auth.permissions.has_permission",
        side_effect=lambda user, key, db: key != "view_projects",
    ):
        assert client.get(path, params=params).status_code == 403
        assert (
            _enable(
                client, tracker, project, model, plan_digest=plan["plan_digest"]
            ).status_code
            == 403
        )
    config = crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate.model_validate(
            {
                "account_id": str(test_user.account_id),
                "tool_name": "update_pull_request",
                "tool_source": "builtin",
            }
        ),
    )
    crud_tool_access_rule.create(
        db_session,
        obj_in={
            "tool_configuration_id": config.id,
            "account_id": test_user.account_id,
            "action": "deny",
            "condition_type": "cel",
            "condition_expression": 'args.review_action == "comment"',
            "description": "Comments restricted",
        },
    )
    db_session.flush()
    checked = client.get(path, params=params).json()["repositories"][0]
    assert checked["samples"][1]["preview"]["outcome"] == "blocked"
    assert (
        checked["samples"][1]["preview"]["controlling"]["detail"]
        == "Comments restricted"
    )
    assert (
        _enable(
            client, tracker, project, model, plan_digest=plan["plan_digest"]
        ).status_code
        == 409
    )
    assert not review_scope.for_projects(
        db_session, test_user.account_id, tracker.id, [project.id]
    )


def test_hook_and_price_evidence(
    client: Any,
    db_session: Any,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """A failed hook is actionable and an unmatched delivery never proves posting."""
    from preloop.models.crud import tracker_hook_receipt

    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    tracker_hook_receipt.record_subscription(
        db_session, tracker.id, project.id, "denied"
    )
    assert _enable(client, tracker, project, model).status_code == 409
    tracker_hook_receipt.record_subscription(
        db_session, tracker.id, project.id, "registered"
    )
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    tracker_hook_receipt.record_delivery(
        db_session, tracker, project.identifier, "pull_request_opened", "delivery"
    )
    response = client.get(
        "/api/v1/flows/review-setup/receipts", params={"flow_id": flow_id}
    )
    assert response.json()["delayed"]
    assert response.json()["first_posted"] is None
    model.meta_data = {}
    db_session.flush()
    other = _project(db_session, tracker, "web")
    assert _enable(client, tracker, other, model).status_code == 422


def test_first_and_latest_publications_are_separately_verified(
    client: Any,
    db_session: Any,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """A later post needs its own matching proof and independent cost."""
    from datetime import datetime, timedelta, timezone

    start = datetime.now(timezone.utc) - timedelta(minutes=5)
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    for number in [1, 2]:
        run = _attempt(db_session, flow_id)
        run.trigger_event_details = {
            "source": "github",
            "tracker_id": str(tracker.id),
            "project_id": str(project.id),
            "payload": {
                "repository": {"full_name": project.slug},
                "pull_request": {"number": number, "head": {"sha": "a" * 40}},
            },
        }
        receipt = crud_review_publication_receipt.record(
            db_session,
            account_id=test_user.account_id,
            execution_id=run.id,
            provider="github",
            repository=project.slug,
            pull_request=number,
            review_action="comment",
            provider_review_id=number + 10,
        )
        run.start_time = start + timedelta(minutes=number)
        receipt.created_at = start + timedelta(minutes=number, seconds=10)
        run.result = {
            "review_publication": {"status": "published", "receipt_id": str(receipt.id)}
        }
        _usage(db_session, test_user, run, 0.01 * number)
        db_session.flush()
    path = "/api/v1/flows/review-setup/receipts"
    result = client.get(path, params={"flow_id": flow_id}).json()
    assert result["first_posted"]["pull_request"] == "1"
    assert result["latest_posted"]["pull_request"] == "2"
    assert result["latest_attempt"]["estimated_cost"] == pytest.approx(0.02)
    receipt.provider_review_id = " "
    db_session.flush()
    result = client.get(path, params={"flow_id": flow_id}).json()
    assert result["latest_posted"] is None
    assert result["first_posted"]["pull_request"] == "1"


def test_quoted_attempts_require_one_known_model_and_complete_usage(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """Mixed, unknown and partial measurements cannot price this model."""
    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow = _enable(client, tracker, project, model).json()["flow_id"]
    other = crud_ai_model.create(
        db_session,
        obj_in={
            "name": "Other",
            "provider_name": "openai",
            "model_identifier": "other",
            "account_id": test_user.account_id,
            "meta_data": {"pricing": {"request_price": 0.0}},
        },
    )
    for ids, source in (
        ([model.id], "provider"),
        ([other.id], "provider"),
        ([None], "provider"),
        ([other.id, model.id], "provider"),
        ([model.id], "partial"),
        ([model.id], "estimated"),
    ):
        run = _attempt(db_session, flow)
        for key in ids:
            db_session.add(
                models.ApiUsage(
                    account_id=test_user.account_id,
                    ai_model_id=key,
                    flow_execution_id=run.id,
                    endpoint="/v1/responses",
                    method="POST",
                    status_code=200,
                    duration=0.1,
                    action_type="model_gateway",
                    usage_source=source,
                    prompt_tokens=1000,
                    completion_tokens=1000,
                    estimated_cost=1,
                )
            )
    db_session.flush()
    path = "/api/v1/flows/review-setup/coverage"
    params = {"tracker_id": str(tracker.id), "ai_model_id": str(model.id)}
    current = client.get(path, params=params).json()["estimate"]
    assert current["samples"] == 3
    assert current["tier"] == "reference"
    assert "this model" in current["basis"]
    choices = {
        "tracker_id": str(tracker.id),
        "candidate_id": [str(model.id), str(other.id), str(uuid.uuid4())],
    }
    options = client.get(path, params=choices).json()["choices"]
    assert set(options) == {str(model.id), str(other.id)}
    assert options[str(model.id)] == current
    assert options[str(other.id)]["per_review"] == 0
    assert options[str(other.id)]["samples"] == 3
    with (
        patch("preloop.services.work_selection.holds_permission", return_value=False),
        patch.object(review_scope, "comparable_usage") as usage,
    ):
        hidden = client.get(path, params=choices).json()["choices"]
    usage.assert_not_called()
    assert hidden == {str(model.id): None, str(other.id): None}


def test_estimate_counts_the_cache_share_this_account_saw(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """Interactive requests on the model are history for the reviewer too."""
    model.meta_data = {
        "pricing": {
            "input_price_per_1k": 0.005,
            "output_price_per_1k": 0.025,
            "cache_read_input_price_per_1k": 0.0005,
        }
    }
    tracker = _tracker(db_session, test_user, "github")
    path = "/api/v1/flows/review-setup/coverage"
    params = {"tracker_id": str(tracker.id), "ai_model_id": str(model.id)}
    before = client.get(path, params=params).json()["estimate"]
    assert before["cached_share"] is None
    assert "with no input cached" in before["basis"]
    db_session.add_all(
        models.ApiUsage(
            account_id=test_user.account_id,
            ai_model_id=model.id,
            endpoint="/v1/messages",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            prompt_tokens=1000,
            completion_tokens=10,
            cache_read_tokens=500,
        )
        for _ in range(20)
    )
    db_session.flush()
    after = client.get(path, params=params).json()["estimate"]
    assert after["cached_share"] == 0.5
    assert "with 50% of input cached" in after["basis"]
    assert after["per_review"] < before["per_review"]
    choices = {"tracker_id": str(tracker.id), "candidate_id": str(model.id)}
    listed = client.get(path, params=choices).json()["choices"]
    assert listed[str(model.id)] == after


def test_choices_require_current_complete_prices_without_inventing_a_review(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """Offer the actual tariff with units when there is no sample."""
    tracker = _tracker(db_session, test_user, "github")
    path = "/api/v1/flows/review-setup/coverage"
    params = {"tracker_id": str(tracker.id), "candidate_id": str(model.id)}
    option = client.get(path, params=params).json()["choices"][str(model.id)]
    assert option["limit_usd"] == 50
    assert option["tier"] == "reference"
    assert option["per_review"] > 0
    assert option["samples"] == 0
    assert option["rate"] == {"input_per_1m": 1.0, "output_per_1m": 2.0}
    model.meta_data = {"pricing": {"input_price_per_1k": 0.1, "request_price": 0.02}}
    db_session.flush()
    assert (
        client.get(path, params=params).json()["choices"][str(model.id)]["tier"]
        == "unavailable"
    )
    assert (
        client.get(
            path, params={"tracker_id": str(tracker.id), "ai_model_id": str(model.id)}
        ).status_code
        == 422
    )


def test_candidate_scope_and_protocol(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    model: models.AIModel,
    preset: models.Flow,
) -> None:
    """Check account isolation, protocol requirements and request bounds."""
    tracker = _tracker(db_session, test_user, "github")
    other = crud_ai_model.create(
        db_session,
        obj_in={
            "name": "External registration",
            "provider_name": "openai",
            "model_identifier": "synthetic-other",
            "account_id": test_viewer_user.account_id,
            "meta_data": {"pricing": {"request_price": 0.1}},
        },
    )
    db_session.flush()
    path = "/api/v1/flows/review-setup/coverage"
    params = {
        "tracker_id": str(tracker.id),
        "candidate_id": [str(model.id), str(other.id)],
    }
    assert set(client.get(path, params=params).json()["choices"]) == {str(model.id)}
    assert (
        client.get(path, params={**params, "ai_model_id": str(model.id)}).status_code
        == 422
    )
    assert (
        client.get(
            path, params={**params, "candidate_id": [str(model.id)] * 51}
        ).status_code
        == 422
    )
    model.provider_name = "custom"
    db_session.flush()
    assert client.get(path, params=params).json()["choices"] == {}
    model.meta_data = {**model.meta_data, "gateway": {"enabled": True}}
    db_session.flush()
    assert set(client.get(path, params=params).json()["choices"]) == {str(model.id)}


def test_review_cost_by_local_day_keeps_coverage_and_gaps(
    client: Any, db_session: Session, test_user: models.User, model: Any, preset: Any
) -> None:
    """Days follow the reader's zone; an unmetered day has no invented cost."""
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    flow_id = _enable(client, tracker, project, model).json()["flow_id"]
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    late = midnight - timedelta(minutes=30)
    early = midnight - timedelta(days=2, hours=-12)
    for start, cost in ((late, 0.03), (early, 0.02), (early, None)):
        run = _attempt(db_session, flow_id)
        run.start_time = start.replace(tzinfo=None)
        if cost is not None:
            _usage(db_session, test_user, run, cost)
    db_session.flush()
    url = f"/api/v1/flows/{flow_id}/review-cost?days=7"

    _finish_runs(db_session, flow_id)
    assert "daily" not in client.get(url).json()
    tokyo = client.get(url + "&tz=Asia/Tokyo").json()
    utc = client.get(url + "&tz=UTC").json()

    def local(when: datetime, zone: str) -> str:
        return when.astimezone(ZoneInfo(zone)).date().isoformat()

    assert [row["day"] for row in utc["daily"]] == [
        local(early, "UTC"),
        local(late, "UTC"),
    ]
    assert [row["day"] for row in tokyo["daily"]] == [
        local(early, "Asia/Tokyo"),
        local(late, "Asia/Tokyo"),
    ]
    first, second = tokyo["daily"]
    assert first["attempts"] == 2 and first["unmetered_cases"] == 1
    assert first["cost"] == pytest.approx(0.02)
    assert second == {
        "day": local(late, "Asia/Tokyo"),
        "attempts": 1,
        "cost": pytest.approx(0.03),
        "unpriced_cases": 0,
        "unmetered_cases": 0,
    }
    assert sum(row["attempts"] for row in tokyo["daily"]) == tokyo["attempts"]
    assert tokyo["timezone"] == "Asia/Tokyo" and tokyo["since"].endswith("Z")
    assert client.get(url + "&tz=Mars/Base").status_code == 422


def test_non_review_cost(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """A flow without a tracker has a per-run summary only."""
    flow = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Inventory",
            agent_config={},
            prompt_template="Count",
            agent_type="codex",
        ),
        account_id=test_user.account_id,
    )
    for _ in range(5):
        _usage(db_session, test_user, _attempt(db_session, str(flow.id)), 0.12)
    _finish_runs(db_session, str(flow.id))
    body = client.get(f"/api/v1/flows/{flow.id}/review-cost").json()
    assert body["summary"]["per_run"]["mean"] == pytest.approx(0.12)
    assert "per_review" not in body["summary"]


def test_project_session_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A schedule includes session-only work on its own repository and tracker."""
    from unittest.mock import patch

    tracker = _tracker(db_session, test_user, "github")
    project = _project(db_session, tracker)
    shares = [
        dict(
            key=f"https://{host}/{project.slug}/pull/7",
            id=str(uuid.uuid4()),
            amount=2,
            requests=1,
            missing=0,
            subscriptions=0,
            equivalent=0,
            partial=False,
        )
        for host in ("example.com", "other.example.com")
    ]
    with patch("preloop.services.work_item_cost.session_shares", return_value=shares):
        data = client.get(
            "/api/v1/cost/pull-requests", params={"project_id": str(project.id)}
        ).json()
    assert data["sessions"] == "counted" and data["total"] == 1
    assert data["rows"][0]["key"] == shares[0]["key"]
    assert data["period_total"] == 2 and data["no_pull_request"]["amount"] == 0


def test_project_period(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Project shares include its unlinked runs and exclude other repositories."""
    tracker = _tracker(db_session, test_user, "github")
    selected = _project(db_session, tracker, "selected")
    other = _project(db_session, tracker, "other")
    flow = models.Flow(
        account_id=test_user.account_id,
        name="Build",
        agent_config={},
        prompt_template="Build",
    )
    db_session.add(flow)
    db_session.flush()
    for project, amount, number in [
        (other, 100, 1),
        (selected, 50, 2),
        (selected, 10, None),
    ]:
        run = _attempt(db_session, str(flow.id))
        _usage(db_session, test_user, run, amount)
        db_session.add(
            models.IssueCostExecution(
                account_id=test_user.account_id,
                execution_id=run.id,
                flow_id=flow.id,
                project_id=project.id,
                pr_key=f"https://example.com/{project.slug}/pull/{number}"
                if number
                else None,
                link="unassigned",
                status=run.status,
                start_time=run.start_time,
                estimated_cost=amount,
                request_count=1,
            )
        )
    db_session.flush()
    data = client.get(
        "/api/v1/cost/pull-requests",
        params={"project_id": str(selected.id), "range": "30d"},
    ).json()
    assert data["period_total"] == 60
    assert data["no_pull_request"]["amount"] == 10
    assert data["total"] == 1 and data["rows"][0]["share"] == pytest.approx(5 / 6)


def test_gitlab_receipt(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An API base and a web URL identify the same self-hosted merge request."""
    tracker = _tracker(db_session, test_user, "gitlab")
    tracker.url = "https://gitlab.example.com/team/api/v4/"
    project = _project(db_session, tracker)
    key = f"https://gitlab.example.com/team/{project.slug}/-/merge_requests/7"
    flow = models.Flow(
        account_id=test_user.account_id,
        name="Reviewer",
        agent_config={},
        prompt_template="Review",
        trigger_event_source=str(tracker.id),
    )
    db_session.add(flow)
    db_session.flush()
    for pr_key in (key, None):
        run = _attempt(db_session, str(flow.id))
        if pr_key is None:
            _post(db_session, test_user, run, 7, tracker, project, provider="gitlab")
        db_session.add(
            models.IssueCostExecution(
                account_id=test_user.account_id,
                execution_id=run.id,
                flow_id=flow.id,
                project_id=project.id,
                pr_key=pr_key,
                link="unassigned",
                status=run.status,
                start_time=run.start_time,
                estimated_cost=2,
                request_count=1,
            )
        )
    db_session.flush()
    data = client.get("/api/v1/cost/pull-request", params={"run": str(run.id)}).json()
    assert data["key"] == key and data["amount"] == 4


@pytest.fixture
def deepseek_model(db_session: Session, test_user: models.User) -> models.AIModel:
    """A native DeepSeek model, priced by the time-stamped provider tariff."""
    row = crud_ai_model.create(
        db_session,
        obj_in={
            "name": "Native reviewer",
            "provider_name": "deepseek",
            "model_identifier": "deepseek-flash",
            "api_endpoint": "https://api.deepseek.com/v1",
            "meta_data": {"gateway": {"enabled": True}},
            "account_id": test_user.account_id,
        },
    )
    db_session.flush()
    return row


@pytest.fixture
def tariff_clock(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Set the moment the provider tariff is read."""
    from preloop.services import deepseek_pricing

    read = deepseek_pricing.native_tariff
    now = {"at": datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(
        deepseek_pricing,
        "native_tariff",
        lambda model, *, observed_at=None: read(
            model, observed_at=observed_at or now["at"]
        ),
    )
    return now


def _review_plan(
    client: TestClient,
    tracker: models.Tracker,
    project: models.Project,
    model: models.AIModel,
) -> dict[str, Any]:
    """Read what the console shows before the person confirms."""
    response = client.get(
        "/api/v1/flows/review-setup/coverage",
        params={
            "tracker_id": str(tracker.id),
            "project_id": str(project.id),
            "ai_model_id": str(model.id),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["repositories"][0]


def test_a_confirmation_minutes_after_the_preview_is_accepted(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    deepseek_model: models.AIModel,
    preset: models.Flow,
    tariff_clock: dict[str, datetime],
) -> None:
    """Time passing and connection bookkeeping are not changes to the review."""
    tracker = _tracker(db_session, test_user, "bitbucket")
    project = _project(db_session, tracker)
    plan = _review_plan(client, tracker, project, deepseek_model)

    tariff_clock["at"] += timedelta(minutes=7)
    # A periodic connection check and a catalog refresh touch both rows.
    crud_tracker.validate(db_session, id=str(tracker.id), is_valid=True)
    later = datetime(2027, 1, 1)
    tracker.updated_at = later
    deepseek_model.updated_at = later
    db_session.flush()

    response = _enable(
        client, tracker, project, deepseek_model, plan_digest=plan["plan_digest"]
    )

    assert response.status_code == 200, response.text
    assert response.json()["state"] == "created"


@pytest.mark.parametrize(
    "change", ["price", "model", "events", "sign_in", "server", "preset"]
)
def test_a_changed_price_or_scope_is_still_refused(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    deepseek_model: models.AIModel,
    preset: models.Flow,
    tariff_clock: dict[str, datetime],
    change: str,
) -> None:
    """A stale approval cannot enable something else than was shown."""
    tracker = _tracker(db_session, test_user, "bitbucket")
    project = _project(db_session, tracker)
    plan = _review_plan(client, tracker, project, deepseek_model)
    extra: dict[str, Any] = {}

    if change == "price":
        # The provider's weekday peak rate starts at 06:00 UTC.
        tariff_clock["at"] += timedelta(hours=18, minutes=1)
    elif change == "model":
        deepseek_model.model_identifier = "deepseek-v4-pro"
    elif change == "events":
        extra["trigger"] = "updates"
    elif change == "sign_in":
        crud_tracker.update(
            db_session, db_obj=tracker, obj_in={"api_key": "another-synthetic"}
        )
    elif change == "server":
        tracker.url = "https://other.example.com"
    else:
        preset.config_revision = (preset.config_revision or 0) + 1
    db_session.flush()

    response = _enable(
        client,
        tracker,
        project,
        deepseek_model,
        plan_digest=plan["plan_digest"],
        **extra,
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == (
        "Review settings or access changed. Check coverage again."
    )
