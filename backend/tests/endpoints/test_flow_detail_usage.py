"""Flow detail keeps ordinary metadata independent of usage access."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.services import ci_execution
from preloop.utils import permissions


def _reader(
    db: Session, actor: models.User | flows.CiAuthorizationContext
) -> TestClient:
    """Exercise the route and response projection without starting services."""
    app = FastAPI()
    app.include_router(flows.router)
    app.dependency_overrides[flows.get_db] = lambda: db
    app.dependency_overrides[flows.get_current_actor] = lambda: actor
    return TestClient(app)


@pytest.mark.parametrize(
    ("member", "policy"), [(False, True), (True, False), (True, True)]
)
def test_flow_detail_usage(
    monkeypatch: pytest.MonkeyPatch, member: bool, policy: bool
) -> None:
    """Require both cost decisions for the scan and for the returned values."""
    db = Mock(spec=Session)
    user = models.User(id=uuid4(), account_id=uuid4(), is_active=True)
    seen = datetime(2026, 1, 1, tzinfo=UTC)
    flow = models.Flow(
        id=uuid4(),
        name="Example",
        account_id=user.account_id,
        created_by_user_id=user.id,
        config_revision=7,
        created_at=seen,
        updated_at=seen,
        prompt_customized=False,
        tools_customized=False,
        preset_update_available=False,
        validate_result=True,
    )
    lookup = Mock(return_value=flow)
    monkeypatch.setattr(flows.crud_flow, "get", lookup)
    skips = Mock(return_value=[])
    monkeypatch.setattr(crud.crud_event, "recent_flow_commit_skips", skips)
    monkeypatch.setattr(
        permissions,
        "user_holds_permission",
        lambda db, user, action: action != "view_cost" or member,
    )
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == "view_cost" and not policy else "allow"
        ),
    )
    allowed = member and policy
    usage = {"total_tokens": 15, "prompt_tokens": 10, "completion_tokens": 5}
    stats = Mock()
    monkeypatch.setattr(
        flows.crud_flow_execution, "get_execution_stats_for_flows", stats
    )
    client = _reader(db, user)
    for idle, cost in ((False, 1.25), (False, 0.0), (False, None), (True, None)):
        # Even a populated aggregate must not override a withholding decision.
        stats.return_value = (
            []
            if idle
            else [
                SimpleNamespace(
                    total_execs=3,
                    running_execs=1,
                    last_seen_at=seen,
                    estimated_cost=cost,
                    unpriced_requests=2,
                    token_usage=usage,
                )
            ]
        )
        response = client.get(f"/flows/{flow.id}")
        assert response.status_code == 200
        assert response.headers["etag"] == '"7"'
        body = response.json()
        assert body["id"] == str(flow.id) and body["revision"] == 7
        assert body["created_by_user_id"] == str(user.id)
        assert body["executor_eligibility"]["eligible"]
        assert body["recent_commit_trigger_skips"] == body["config_warnings"] == []
        assert body["execution_stats"] == {
            "total_execs": 0 if idle else 3,
            "running_execs": 0 if idle else 1,
            "last_seen_at": None if idle else seen.isoformat(),
            "estimated_cost": cost if allowed else None,
            "unpriced_requests": 2 if allowed and not idle else None,
            "token_usage": usage if allowed and not idle else None,
        }
        lookup.assert_called_with(db=db, id=flow.id, account_id=user.account_id)
        skips.assert_called_with(db, account_id=user.account_id, flow_id=flow.id)
        stats.assert_called_with(db, [flow.id], include_lifetime_usage=allowed)


def test_ci_flow_preflight_skips_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bound CI read returns only the flow ID and executor eligibility."""
    actor = Mock(spec=flows.CiAuthorizationContext, flow_id=uuid4())
    flow = models.Flow(id=actor.flow_id, config_revision=7)
    monkeypatch.setattr(crud.crud_ci_principal, "authorize", Mock(return_value=actor))
    monkeypatch.setattr(ci_execution, "_review_flow", Mock(return_value=flow))
    cost = Mock()
    stats = Mock()
    monkeypatch.setattr(flows, "can_view_execution_cost", cost)
    monkeypatch.setattr(
        flows.crud_flow_execution, "get_execution_stats_for_flows", stats
    )
    response = _reader(Mock(spec=Session), actor).get(f"/flows/{flow.id}")
    assert response.status_code == 200
    assert response.headers["etag"] == '"7"'
    body = response.json()
    assert set(body) == {"id", "executor_eligibility"}
    assert body["id"] == str(flow.id) and body["executor_eligibility"]["eligible"]
    cost.assert_not_called()
    stats.assert_not_called()
