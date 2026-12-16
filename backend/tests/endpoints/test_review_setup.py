"""Hosted review setup: coverage, reserved events and posted receipts (#3260).

Builds on the client-side checks of #3209 and moves deduplication to the
server: the reviewer and its event reservations commit together, so two
administrators cannot create overlapping reviewers. Real database, synthetic
fixtures; no provider is called.
"""

import uuid
from datetime import timedelta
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
            agent_config={},
            is_preset=True,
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

    crud_review_publication_receipt.record(
        db_session,
        account_id=test_user.account_id,
        execution_id=run.id,
        provider="github",
        repository="example/api",
        pull_request=7,
        review_action="comment",
        provider_review_id=12,
    )
    db_session.flush()
    posted = client.get(url).json()["first_posted"]
    assert posted["provider_review_id"] == "12"
    assert posted["execution_id"] == str(run.id)
    assert skipped.id != run.id


def _usage(db_session, test_user, execution, cost, source="catalog"):
    db_session.add(
        models.ApiUsage(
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
    )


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
    provider: str = "github",
    review: int = 1,
) -> None:
    """Give synthetic receipts distinct times within the test transaction."""
    receipt = crud_review_publication_receipt.record(
        db_session,
        account_id=test_user.account_id,
        execution_id=execution.id,
        provider=provider,
        repository="example/api",
        pull_request=pull,
        review_action="comment",
        provider_review_id=review,
    )
    # PostgreSQL now() is constant across the test's savepoints.
    crud_review_publication_receipt.update(
        db_session,
        db_obj=receipt,
        obj_in={"created_at": receipt.created_at + timedelta(microseconds=review)},
        commit=False,
    )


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
    _post(db_session, test_user, first, 7, review=1)
    # A duplicate delivery on the same pull request counts once.
    _post(db_session, test_user, retry, 7, review=2)
    _post(db_session, test_user, other, 8, review=3)
    # Another provider's receipt is not this reviewer's post.
    _post(db_session, test_user, other, 9, provider="gitlab", review=4)
    db_session.flush()

    body = client.get(url).json()

    assert body["attempts"] == 3
    assert body["posted"] == 2
    assert body["cost"] == pytest.approx(0.10)
    assert body["complete"] is True
    assert body["per_review"] == pytest.approx(0.05)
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
    _post(db_session, test_user, run, 7)

    body = client.get(f"/api/v1/flows/{flow_id}/review-cost").json()

    assert body["unpriced_requests"] == 1
    assert body["complete"] is False
    assert body["per_review"] is None
    assert body["cost"] == pytest.approx(0.04)
