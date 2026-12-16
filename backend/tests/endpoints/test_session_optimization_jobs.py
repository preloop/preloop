"""Endpoint and worker tests for async session-optimization jobs."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import literal
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_managed_agent,
    crud_optimization_job,
    crud_runtime_session,
    crud_runtime_session_activity,
    crud_runtime_session_optimization_action,
)
from preloop.models.models.optimization_job import (
    OptimizationJob,
    OptimizationJobStatus,
)
from preloop.schemas.gateway_usage import (
    GatewayTokenUsage,
    RuntimeSessionOptimizationActionSpec,
    RuntimeSessionOptimizationRequest,
    RuntimeSessionOptimizationResponse,
    RuntimeSessionOptimizationSuggestion,
)
from preloop.services.session_optimization import SessionOptimizationService
from preloop.services.session_optimization_jobs import (
    USER_FACING_JOB_ERROR,
    _execute_job,
    run_optimization_job_sweep,
)


@pytest.fixture(autouse=True)
def no_dispatch():
    """Keep worker threads out of endpoint tests.

    The real worker opens its own DB session against the engine, which cannot
    see rows inside the test transaction; job execution is tested directly via
    :func:`_execute_job` with an injected session instead.
    """
    with patch("preloop.services.session_optimization_jobs._dispatch_job") as dispatch:
        yield dispatch


@pytest.fixture
def cost_client(app, db_session, test_user):
    """Test client bound to the test account for the cost routes."""
    from fastapi.testclient import TestClient

    from preloop.api.common import get_account_for_user

    account = crud_account.get(db_session, id=test_user.account_id)
    app.dependency_overrides[get_account_for_user] = lambda: account
    with TestClient(app) as test_client:
        yield test_client


def make_runtime_session(db_session, account_id, source_id: str):
    """Create one runtime session owned by the given account."""
    now = datetime.now(UTC)
    runtime_session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=account_id,
        session_source_type="claude_code",
        session_source_id=source_id,
        session_reference=f"claude-{source_id}",
        runtime_principal_type="claude_code",
        runtime_principal_id=source_id,
        runtime_principal_name="Claude Workspace",
        started_at=now,
        last_activity_at=now,
    )
    db_session.commit()
    return runtime_session


@pytest.fixture
def runtime_session(db_session, test_user):
    """A runtime session owned by the test user's account."""
    return make_runtime_session(db_session, test_user.account_id, "workspace-opt-jobs")


def jobs_url(session_id) -> str:
    return f"/api/v1/billing/cost/runtime-sessions/{session_id}/optimizations/jobs"


MINIMAL_RESULT = {"generated_by": "local", "suggestions": []}


class TestSubmitJob:
    def test_post_creates_pending_job_and_returns_202(
        self, cost_client, db_session, test_user, runtime_session
    ) -> None:
        response = cost_client.post(jobs_url(runtime_session.id), json={})

        assert response.status_code == 202
        body = response.json()
        assert body["status"] == "pending"
        job = crud_optimization_job.get(db_session, id=body["job_id"])
        assert job is not None
        assert str(job.account_id) == str(test_user.account_id)
        assert str(job.runtime_session_id) == str(runtime_session.id)
        assert job.status == OptimizationJobStatus.PENDING

    def test_double_post_returns_same_active_job(
        self, cost_client, db_session, runtime_session, no_dispatch
    ) -> None:
        """A double-click converges on one job — no second model spend."""
        first = cost_client.post(jobs_url(runtime_session.id), json={})
        second = cost_client.post(jobs_url(runtime_session.id), json={})

        assert first.status_code == 202
        assert second.status_code == 202
        assert second.json()["job_id"] == first.json()["job_id"]
        assert no_dispatch.call_count == 1
        assert (
            db_session.query(OptimizationJob)
            .filter(OptimizationJob.runtime_session_id == str(runtime_session.id))
            .count()
            == 1
        )

    def test_post_unknown_session_404s(self, cost_client) -> None:
        response = cost_client.post(
            jobs_url("00000000-0000-0000-0000-000000000000"), json={}
        )
        assert response.status_code == 404


class TestGetJob:
    def test_get_pending_job_shape(self, cost_client, runtime_session) -> None:
        job_id = cost_client.post(jobs_url(runtime_session.id), json={}).json()[
            "job_id"
        ]

        response = cost_client.get(f"{jobs_url(runtime_session.id)}/{job_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["job_id"] == job_id
        assert body["status"] == "pending"
        assert body["result"] is None
        assert body["error"] is None

    def test_get_succeeded_job_returns_optimization_response_shape(
        self, cost_client, db_session, runtime_session
    ) -> None:
        job_id = cost_client.post(jobs_url(runtime_session.id), json={}).json()[
            "job_id"
        ]
        assert crud_optimization_job.transition(
            db_session,
            job_id=job_id,
            from_statuses=(OptimizationJobStatus.PENDING,),
            to_status=OptimizationJobStatus.RUNNING,
        )
        assert crud_optimization_job.transition(
            db_session,
            job_id=job_id,
            from_statuses=(OptimizationJobStatus.RUNNING,),
            to_status=OptimizationJobStatus.SUCCEEDED,
            result=MINIMAL_RESULT,
        )

        response = cost_client.get(f"{jobs_url(runtime_session.id)}/{job_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "succeeded"
        assert body["error"] is None
        # The embedded result parses as the legacy inline response schema.
        parsed = RuntimeSessionOptimizationResponse.model_validate(body["result"])
        assert parsed.generated_by == "local"
        assert parsed.suggestions == []

    def test_get_failed_job_returns_user_facing_error(
        self, cost_client, db_session, runtime_session
    ) -> None:
        job_id = cost_client.post(jobs_url(runtime_session.id), json={}).json()[
            "job_id"
        ]
        assert crud_optimization_job.transition(
            db_session,
            job_id=job_id,
            from_statuses=(OptimizationJobStatus.PENDING,),
            to_status=OptimizationJobStatus.FAILED,
            error=USER_FACING_JOB_ERROR,
        )

        response = cost_client.get(f"{jobs_url(runtime_session.id)}/{job_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "failed"
        assert body["result"] is None
        assert body["error"] == USER_FACING_JOB_ERROR

    def test_cross_account_job_404s(
        self, cost_client, db_session, runtime_session
    ) -> None:
        """A job id from another account must be indistinguishable from absent."""
        other_account = crud_account.create(
            db_session,
            obj_in={"organization_name": "Other Org", "is_active": True},
        )
        other_session = make_runtime_session(
            db_session, other_account.id, "workspace-other-account"
        )
        other_job = crud_optimization_job.create_pending(
            db_session,
            account_id=other_account.id,
            runtime_session_id=other_session.id,
        )

        response = cost_client.get(f"{jobs_url(other_session.id)}/{other_job.id}")

        assert response.status_code == 404

    def test_malformed_job_id_404s(self, cost_client, runtime_session) -> None:
        """Corrupted client storage must poll into a 404, not a 500."""
        response = cost_client.get(f"{jobs_url(runtime_session.id)}/not-a-uuid")
        assert response.status_code == 404

    def test_wrong_session_job_404s(
        self, cost_client, db_session, test_user, runtime_session
    ) -> None:
        """A real job id polled under a different session id is a 404."""
        job_id = cost_client.post(jobs_url(runtime_session.id), json={}).json()[
            "job_id"
        ]
        other_session = make_runtime_session(
            db_session, test_user.account_id, "workspace-wrong-session"
        )

        response = cost_client.get(f"{jobs_url(other_session.id)}/{job_id}")

        assert response.status_code == 404


class TestRecoverySweep:
    def test_sweep_fails_stale_pending_and_stale_running(
        self, db_session, test_user
    ) -> None:
        account_id = test_user.account_id
        stale_pending_session = make_runtime_session(
            db_session, account_id, "workspace-stale-pending"
        )
        stale_running_session = make_runtime_session(
            db_session, account_id, "workspace-stale-running"
        )
        fresh_session = make_runtime_session(db_session, account_id, "workspace-fresh")

        stale_pending = crud_optimization_job.create_pending(
            db_session,
            account_id=account_id,
            runtime_session_id=stale_pending_session.id,
        )
        stale_running = crud_optimization_job.create_pending(
            db_session,
            account_id=account_id,
            runtime_session_id=stale_running_session.id,
        )
        fresh_pending = crud_optimization_job.create_pending(
            db_session,
            account_id=account_id,
            runtime_session_id=fresh_session.id,
        )
        assert crud_optimization_job.transition(
            db_session,
            job_id=stale_running.id,
            from_statuses=(OptimizationJobStatus.PENDING,),
            to_status=OptimizationJobStatus.RUNNING,
        )
        now = datetime.now(UTC).replace(tzinfo=None)
        db_session.query(OptimizationJob).filter(
            OptimizationJob.id == stale_pending.id
        ).update({"created_at": now - timedelta(minutes=20)})
        db_session.query(OptimizationJob).filter(
            OptimizationJob.id == stale_running.id
        ).update({"heartbeat_at": now - timedelta(minutes=10)})
        db_session.commit()

        counts = run_optimization_job_sweep(db_session)

        assert counts["failed"] == 2
        db_session.expire_all()
        for job_id in (stale_pending.id, stale_running.id):
            job = crud_optimization_job.get(db_session, id=job_id)
            assert job.status == OptimizationJobStatus.FAILED
            assert job.error == USER_FACING_JOB_ERROR
            assert job.finished_at is not None
        fresh = crud_optimization_job.get(db_session, id=fresh_pending.id)
        assert fresh.status == OptimizationJobStatus.PENDING

    def test_sweep_prunes_finished_jobs_past_retention(
        self, db_session, test_user
    ) -> None:
        session = make_runtime_session(
            db_session, test_user.account_id, "workspace-prune"
        )
        old_job = crud_optimization_job.create_pending(
            db_session,
            account_id=test_user.account_id,
            runtime_session_id=session.id,
        )
        assert crud_optimization_job.transition(
            db_session,
            job_id=old_job.id,
            from_statuses=(OptimizationJobStatus.PENDING,),
            to_status=OptimizationJobStatus.FAILED,
            error=USER_FACING_JOB_ERROR,
        )
        old_job_id = old_job.id
        now = datetime.now(UTC).replace(tzinfo=None)
        db_session.query(OptimizationJob).filter(
            OptimizationJob.id == old_job_id
        ).update({"finished_at": now - timedelta(days=15)})
        db_session.commit()

        counts = run_optimization_job_sweep(db_session)

        assert counts["pruned"] == 1
        db_session.expire_all()
        assert crud_optimization_job.get(db_session, id=old_job_id) is None


class TestWorker:
    def test_worker_failure_stores_user_facing_error_only(
        self, db_session, test_user, runtime_session
    ) -> None:
        job = crud_optimization_job.create_pending(
            db_session,
            account_id=test_user.account_id,
            runtime_session_id=runtime_session.id,
        )
        with patch.object(
            SessionOptimizationService,
            "get_account_session_optimization_suggestions",
            side_effect=RuntimeError("gateway exploded: secret detail"),
        ):
            _execute_job(
                job.id,
                account_id=test_user.account_id,
                user_id=test_user.id,
                runtime_session_id=str(runtime_session.id),
                request=RuntimeSessionOptimizationRequest(),
                db=db_session,
            )

        db_session.expire_all()
        refreshed = crud_optimization_job.get(db_session, id=job.id)
        assert refreshed.status == OptimizationJobStatus.FAILED
        # The row carries ONLY the stable user-facing copy; the diagnostic
        # detail must never reach the console.
        assert refreshed.error == USER_FACING_JOB_ERROR
        assert "secret detail" not in (refreshed.error or "")
        assert refreshed.result is None
        assert refreshed.finished_at is not None

    def test_worker_success_stores_result(
        self, db_session, test_user, runtime_session
    ) -> None:
        job = crud_optimization_job.create_pending(
            db_session,
            account_id=test_user.account_id,
            runtime_session_id=runtime_session.id,
        )
        response = RuntimeSessionOptimizationResponse(
            generated_by="local", suggestions=[]
        )
        with patch.object(
            SessionOptimizationService,
            "get_account_session_optimization_suggestions",
            return_value=response,
        ):
            _execute_job(
                job.id,
                account_id=test_user.account_id,
                user_id=test_user.id,
                runtime_session_id=str(runtime_session.id),
                request=RuntimeSessionOptimizationRequest(),
                db=db_session,
            )

        db_session.expire_all()
        refreshed = crud_optimization_job.get(db_session, id=job.id)
        assert refreshed.status == OptimizationJobStatus.SUCCEEDED
        assert refreshed.error is None
        assert refreshed.started_at is not None
        assert refreshed.finished_at is not None
        parsed = RuntimeSessionOptimizationResponse.model_validate(refreshed.result)
        assert parsed.generated_by == "local"


class TestLegacyInlineEndpoint:
    def test_legacy_sync_endpoint_still_returns_inline_results(
        self, cost_client, db_session, runtime_session
    ) -> None:
        """CRITICAL regression: legacy POST stays inline, never submit-then-poll."""
        response = cost_client.post(
            f"/api/v1/billing/cost/runtime-sessions/{runtime_session.id}/optimizations",
            json={},
        )

        assert response.status_code == 200
        body = response.json()
        # Inline result body, not a job acknowledgement.
        assert "job_id" not in body
        assert body["generated_by"] in ("local", "model")
        assert isinstance(body["suggestions"], list)
        # And no background job row was created as a side effect.
        assert (
            db_session.query(OptimizationJob)
            .filter(OptimizationJob.runtime_session_id == str(runtime_session.id))
            .count()
            == 0
        )


def record_call(db: "Session", session: "models.RuntimeSession", role: str) -> str:
    """Store a synthetic request without contacting a model."""
    row = crud_runtime_session_activity.log_model_gateway_call(
        db,
        account_id=session.account_id,
        runtime_session_id=session.id,
        status="success",
        metadata={
            "prompt_tokens": 400,
            "completion_tokens": 100,
            "total_tokens": 500,
            "request": {
                "model": "sample",
                "messages": [{"role": role, "content": "Check the change"}],
                "tools": [{"name": "lookup"}],
            },
        },
    )
    return str(row.id)


def test_frozen_selection(
    cost_client: "TestClient",
    db_session: "Session",
    runtime_session: "models.RuntimeSession",
    no_dispatch: "Mock",
) -> None:
    """A read is free, even on a miss, and later calls cannot move the end."""
    url = jobs_url(runtime_session.id).removesuffix("/jobs") + "/scope"
    record_call(db_session, runtime_session, "user")
    record_call(db_session, runtime_session, "system")
    response = cost_client.post(url, json={"sources": ["user"]})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 2
    assert data["requests"] == 1
    assert not data["result"] and not data["active_job"]
    record_call(db_session, runtime_session, "user")
    again = cost_client.post(url, json=data["selection"]).json()
    assert again["total"] == 2
    assert again["key"] == data["key"]
    changed = cost_client.post(url, json={"sources": ["user"]}).json()
    assert changed["total"] == 3 and changed["requests"] == 2
    assert changed["key"] != data["key"]
    assert cost_client.post(url, json={"sources": []}).status_code == 422
    no_dispatch.assert_not_called()


def test_scope_names_the_range_fault_and_the_size_limit(
    cost_client: "TestClient",
    db_session: "Session",
    runtime_session: "models.RuntimeSession",
    no_dispatch: "Mock",
) -> None:
    """A refused range says why, and a large one says how far it may reach."""
    url = jobs_url(runtime_session.id).removesuffix("/jobs") + "/scope"
    for _ in range(5):
        record_call(db_session, runtime_session, "user")
    whole = cost_client.post(url, json={}).json()
    assert whole["total"] == 5 and whole["too_large"] is False
    assert whole["fits_through"] is None
    past = cost_client.post(url, json={"first": 1, "through": 9})
    assert past.status_code == 422
    assert past.json()["detail"] == "This session has 5 turns."
    reversed_range = cost_client.post(url, json={"first": 4, "through": 2})
    assert reversed_range.status_code == 422
    assert reversed_range.json()["detail"] == "From must not be after Through."
    # Give each request a fixed weight, independent of other sessions or
    # metadata backfills, while exercising the actual running sum in SQL.
    crud_module = sys.modules[type(crud_runtime_session_activity).__module__]
    with patch.object(
        crud_runtime_session_activity,
        "metadata_size_expression",
        return_value=literal(100),
    ):
        with patch.object(crud_module, "MAX_ANALYSIS_BYTES", 200):
            large = cost_client.post(url, json={"first": 2}).json()
            assert large["too_large"] is True
            assert large["fits_through"] == 3
            fits = cost_client.post(url, json={"first": 2, "through": 3}).json()
            assert fits["too_large"] is False
        with patch.object(crud_module, "MAX_ANALYSIS_BYTES", 50):
            alone = cost_client.post(url, json={"first": 2}).json()
            assert alone["too_large"] is True and alone["fits_through"] == 1
    no_dispatch.assert_not_called()


@pytest.fixture
def analysis_models(
    db_session: Session, test_user: models.User, isolate_system_ai_models: None
) -> list[models.AIModel]:
    """Two eligible models, an uncredentialed model and a speech model."""
    return [
        crud_ai_model.create(
            db_session,
            obj_in=dict(
                account_id=test_user.account_id,
                name=name,
                model_identifier=name,
                provider_name="example",
                is_default=name == "sample",
                meta_data={
                    "provider_runtime": {"ambient_credentials": name != "unavailable"},
                    "service_kind": "tts" if name == "voice" else "llm",
                },
            ),
        )
        for name in ("unavailable", "voice", "sample", "other")
    ]


def test_exact_scope_admission(
    db_session: Session,
    cost_client: TestClient,
    runtime_session: models.RuntimeSession,
    no_dispatch: Mock,
    analysis_models: list[models.AIModel],
) -> None:
    """Different users, models and ranges cannot collide or read another job."""
    base = jobs_url(runtime_session.id).removesuffix("/jobs")
    record_call(db_session, runtime_session, "user")
    record_call(db_session, runtime_session, "system")
    first = cost_client.post(base + "/scope", json={"through": 1}).json()
    assert [m["name"] for m in first["models"]] == ["sample", "other"]
    assert (
        cost_client.post(
            base + "/scope", json={"model_id": str(analysis_models[0].id)}
        ).status_code
        == 422
    )
    body = {"selection": first["selection"], "key": first["key"]}
    submitted = cost_client.post(base + "/generate", json=body)
    assert submitted.status_code == 202, submitted.text
    job = submitted.json()["job_id"]
    assert cost_client.post(base + "/generate", json=body).json()["job_id"] == job
    assert no_dispatch.call_count == 1
    assert cost_client.post(base + "/scope", json={}).json()["active_job"] == job
    other = cost_client.post(
        base + "/scope", json={"model_id": str(analysis_models[-1].id)}
    ).json()
    assert not other["active_job"] and other["key"] != first["key"]
    assert (
        cost_client.post(
            base + "/generate", json={**body, "selection": other["selection"]}
        ).status_code
        == 409
    )
    with patch(
        "preloop.api.endpoints.session_optimization.reader_key", return_value="other"
    ):
        assert cost_client.get(base + "/jobs/" + job).status_code == 404
        assert cost_client.post(base + "/scope", json={}).json()["active_job"] is None
        assert cost_client.post(base + "/generate", json=body).json()["job_id"] != job
    assert no_dispatch.call_count == 2
    with patch(
        "preloop.api.endpoints.session_optimization.eligible_models",
        return_value=[analysis_models[-1]],
    ):
        fallback = cost_client.post(base + "/scope", json={}).json()
        assert fallback["selection"]["model_id"] == str(analysis_models[-1].id)
        assert not fallback["active_job"]


@pytest.fixture
def analysis_result(
    db_session: Session,
    cost_client: TestClient,
    runtime_session: models.RuntimeSession,
    test_user: models.User,
    no_dispatch: Mock,
    analysis_models: list[models.AIModel],
) -> dict[str, Any]:
    """Run the actual worker with a synthetic model response for one turn."""
    agent = crud_managed_agent.upsert_from_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime_session.id,
        session_source_type=runtime_session.session_source_type,
        session_source_id=runtime_session.session_source_id,
        display_name="Inventory review",
        owner_user_id=test_user.id,
    )
    base = jobs_url(runtime_session.id).removesuffix("/jobs")
    prompt = crud_runtime_session_activity.log_agent_control_message(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime_session.id,
        message="Check inventory",
        status="success",
        metadata={"kind": "operator_command"},
    )
    event = record_call(db_session, runtime_session, "user")
    record_call(db_session, runtime_session, "system")
    scope = cost_client.post(base + "/scope", json={"sources": ["user", "tool"]}).json()
    assert scope["total"] == scope["turns"] == 1
    assert scope["requests"] == 2
    body = {"selection": scope["selection"], "key": scope["key"]}
    job = cost_client.post(base + "/generate", json=body).json()["job_id"]
    record_call(db_session, runtime_session, "system")
    suggestion = RuntimeSessionOptimizationSuggestion(
        id="scope-tools",
        title="Review tools",
        description="Remove unused tools.",
        action_label="Apply",
        evidence_event_ids=[event],
        action=RuntimeSessionOptimizationActionSpec(
            type="scope_tools",
            params={
                "tool_names": ["lookup"],
                "subject_id": str(agent.id),
                "subject_type": "managed_agents",
                "subject_name": "Inventory review",
            },
        ),
    )
    with patch.object(
        SessionOptimizationService,
        "_call_optimization_model",
        return_value=(
            [
                suggestion,
                suggestion.model_copy(
                    update={"id": "inferred", "evidence_event_ids": []}
                ),
                suggestion.model_copy(
                    update={
                        "id": "unaffected",
                        "action": RuntimeSessionOptimizationActionSpec(
                            type="scope_tools", params={"tool_names": ["absent"]}
                        ),
                    }
                ),
            ],
            GatewayTokenUsage(total_tokens=12),
            0.002,
        ),
    ) as upstream:
        _execute_job(UUID(job), db=db_session, **no_dispatch.call_args.kwargs)
    assert upstream.call_count == 1
    payloads = upstream.call_args.kwargs["scoped_payloads"]
    assert len(payloads) == 2
    assert payloads[0]["request"]["messages"][0]["role"] == "user"
    assert payloads[1]["request"]["messages"] == []
    cached = cost_client.post(base + "/scope", json=scope["selection"]).json()
    assert cached["result_id"] == job, cached
    result = cached["result"]
    assert result["metered"] is False
    cited, inferred, unaffected = result["suggestions"]
    assert cited["turns"] == inferred["turns"] == [{"id": str(prompt.id), "number": 1}]
    assert cited["verifiable"] and inferred["verifiable"]
    assert not unaffected["verifiable"]
    latest = cost_client.post(base + "/scope", json={}).json()
    assert not latest["result"] and latest["previous"] == scope["selection"]
    return dict(job_id=job, suggestion_id="scope-tools")


def test_verify_requires_fresh_review_and_consent(
    cost_client: TestClient,
    runtime_session: models.RuntimeSession,
    analysis_result: dict[str, Any],
) -> None:
    """Preview is free and verification replays only the reviewed request."""
    base = jobs_url(runtime_session.id).removesuffix("/jobs")
    body = {**analysis_result, "operation": "verify"}
    with patch(
        "preloop.services.replay_savings_service._default_gateway_factory"
    ) as gateway:
        preview = cost_client.post(base + "/preview", json=body)
        assert preview.status_code == 200, preview.text
        price = preview.json()
        assert price["turn"] == 1 and price["provider"] == "example"
        assert price["cap"] == 0.5 and price["trials"] == 3
        assert "messages" not in preview.text
        body["revision"] = price["revision"]
        assert cost_client.post(base + "/confirm", json=body).status_code == 400
        assert (
            cost_client.post(
                base + "/confirm",
                json={**body, "consented": True, "revision": "changed"},
            ).status_code
            == 409
        )
        gateway.assert_not_called()
        calls = gateway.return_value.create_chat_completion
        calls.return_value = {
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
            }
        }
        result = cost_client.post(base + "/confirm", json={**body, "consented": True})
        assert result.status_code == 200, result.text
        assert result.json()["verification"]["n_runs"] == 3
        duplicate = cost_client.post(
            base + "/confirm", json={**body, "consented": True}
        )
        assert duplicate.status_code == 409
        fresh = cost_client.post(base + "/preview", json=body).json()
        assert fresh["revision"] != body["revision"]
        assert calls.call_count == 6
        assert all(
            call.args[0]["messages"][0]["role"] == "user"
            for call in calls.call_args_list
        )


def test_confirm_reauthorizes_tools(
    cost_client: TestClient,
    runtime_session: models.RuntimeSession,
    analysis_result: dict[str, Any],
) -> None:
    """Dropping permission or changing the subset invalidates the review."""
    base = jobs_url(runtime_session.id).removesuffix("/jobs")
    body = {**analysis_result, "operation": "apply"}
    assert cost_client.post(base + "/preview", json=body).status_code == 422
    body["tools"] = ["lookup"]
    from preloop.models.crud.access_samples import InventoryTool
    from preloop.services.effective_access import Preview, Sample

    server = UUID(int=4)
    recent = Sample(
        f"{server}/read",
        "read",
        "Inventory",
        "recent",
        True,
        Preview("allowed", "saved", None),
    )
    with (
        patch(
            "preloop.models.crud.access_samples.inventory",
            return_value=[
                InventoryTool(server, "Inventory", None, "lookup", False),
            ],
        ),
        patch(
            "preloop.services.effective_access.preview_samples", return_value=[recent]
        ),
        patch(
            "preloop.services.effective_access.preview_access",
            return_value=Preview("allowed", "saved", None),
        ),
    ):
        preview = cost_client.post(base + "/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.headers["cache-control"] == "private, no-store"
    assert preview.json()["changes"] == [
        dict(name="lookup", before="Shown", after="Hidden")
    ]
    read, write = preview.json()["samples"]
    assert read["preview"]["outcome"] == "allowed"
    assert write["preview"]["outcome"] == "blocked"
    assert write["preview"]["scope"] == "proposed"
    body["revision"] = preview.json()["revision"]
    with patch(
        "preloop.services.work_selection.has_permission",
        side_effect=lambda user, permission, db: permission != "manage_tools",
    ):
        assert cost_client.post(base + "/confirm", json=body).status_code == 403
    assert cost_client.post(base + "/history", json={}).json()["total"] == 0
    # The reviewed sample is no longer visible. No setting may change until
    # the caller has reviewed the new access outcomes.
    assert cost_client.post(base + "/confirm", json=body).status_code == 409
    assert cost_client.post(base + "/history", json={}).json()["total"] == 0
    fresh = cost_client.post(base + "/preview", json=body)
    assert fresh.status_code == 200
    assert fresh.json()["revision"] != body["revision"]
    body["revision"] = fresh.json()["revision"]
    applied = cost_client.post(base + "/confirm", json=body)
    assert applied.status_code == 200, applied.text
    assert applied.json()["effective"][0]["before"] == "Hidden"
    assert applied.json()["audit_id"]
    assert cost_client.post(base + "/history", json={}).json()["total"] == 1
    assert cost_client.post(base + "/confirm", json=body).status_code == 409


def test_hidden_request_is_never_analyzed(
    cost_client: TestClient,
    db_session: Session,
    runtime_session: models.RuntimeSession,
    no_dispatch: Mock,
) -> None:
    """Capture-disabled requests do not count as evidence for Generate."""
    crud_runtime_session_activity.log_model_gateway_call(
        db_session,
        account_id=runtime_session.account_id,
        runtime_session_id=runtime_session.id,
        status="success",
        metadata={
            "capture_policy": {"content_capture_enabled": False},
            "request": {"messages": [{"role": "user", "content": "***REDACTED***"}]},
        },
    )
    base = jobs_url(runtime_session.id).removesuffix("/jobs")
    scope = cost_client.post(base + "/scope", json={}).json()
    assert scope["total"] == 1 and scope["requests"] == 0
    body = {"selection": scope["selection"], "key": scope["key"]}
    assert cost_client.post(base + "/generate", json=body).status_code == 422
    no_dispatch.assert_not_called()


def test_history_pages_count_retained_changes(
    cost_client: TestClient, db_session: Session, runtime_session: models.RuntimeSession
) -> None:
    """Count independently of the visible fifty changes."""
    for i in range(53):
        crud_runtime_session_optimization_action.create_applied(
            db_session,
            account_id=runtime_session.account_id,
            runtime_session_id=runtime_session.id,
            suggestion_id=f"change-{i}",
            suggestion_title="Review tools",
            action_type="scope_tools",
            params={},
            applied_by=None,
            runtime_principal_id=None,
            baseline=None,
            result={},
            commit=False,
        )
    url = jobs_url(runtime_session.id).removesuffix("/jobs") + "/history"
    first = cost_client.post(url, json={}).json()
    second = cost_client.post(url, json={"offset": 50}).json()
    assert first["total"] == second["total"] == 53
    assert len(first["items"]) == 50 and len(second["items"]) == 3
    assert len({row["id"] for row in first["items"] + second["items"]}) == 53
