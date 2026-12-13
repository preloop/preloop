"""Flow chaining: a flow started by another flow's execution result (#1417).

Dispatch is mocked in every test (no runner, no model provider); the trigger
service and the database are real.
"""

import os
import uuid
from unittest.mock import AsyncMock, patch

import pytest

os.environ.setdefault("PRELOOP_DISABLE_TELEMETRY", "true")

from preloop.models.crud import crud_account, crud_flow, crud_flow_execution
from preloop.models.models.flow_execution import FlowExecution
from preloop.models.schemas.flow import (
    FlowCreate,
    FlowExecutionMatch,
    FlowExecutionTrigger,
)
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.flow_chain_trigger import (
    ChainTriggerConfigError,
    chain_execution_finished,
    chain_status,
    evaluate_match,
    validate_flow_execution_trigger,
)
from preloop.services.flow_result_schema import authored_result_document
from preloop.services.flow_trigger_service import FlowTriggerService

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string"}},
    "required": ["verdict"],
}


def _flow(db_session, *, name, account_id, upstream=None, on_status=None, match=None):
    """Create a flow, optionally subscribed to ``upstream``."""
    flow = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=name, prompt_template="t", agent_type="codex", agent_config={}
        ),
        account_id=account_id,
    )
    if upstream is not None:
        block = {
            "upstream_flow_id": str(upstream.id),
            "on_status": on_status or ["succeeded"],
        }
        if match is not None:
            block["match"] = match
        flow.trigger_event_source = "flow_execution"
        flow.trigger_event_types = ["flow_execution_finished"]
        flow.trigger_config = {"flow_execution": block}
    flow.is_enabled = True
    db_session.flush()
    db_session.refresh(flow)
    return flow


def _execution(db_session, flow, *, status="SUCCEEDED", result=None, valid=None):
    """Create one terminal upstream execution."""
    execution = crud_flow_execution.create(
        db_session, obj_in=FlowExecutionCreate(flow_id=flow.id, status=status)
    )
    execution.result = result
    if valid is not None:
        execution.result_schema_validation = {"valid": valid, "errors": []}
    db_session.flush()
    return execution


def _children(db_session, execution):
    return (
        db_session.query(FlowExecution)
        .filter(FlowExecution.parent_execution_id == execution.id)
        .all()
    )


async def _fire(db_session, execution, flow, status="SUCCEEDED"):
    with (
        patch(
            "preloop.services.flow_trigger_service.get_nats_client",
            new_callable=AsyncMock,
        ),
        patch.object(
            FlowTriggerService, "_start_flow_execution", new_callable=AsyncMock
        ),
    ):
        return await chain_execution_finished(db_session, execution, flow, status)


# --- unit: no database -----------------------------------------------------


@pytest.mark.parametrize(
    "op,value,actual,expected",
    [
        ("eq", "escalate", "escalate", True),
        ("eq", "escalate", "ignore", False),
        ("ne", "escalate", "ignore", True),
        ("ne", "escalate", "escalate", False),
        ("in", ["a", "b"], "b", True),
        ("in", ["a", "b"], "c", False),
        ("gt", 1, 2, True),
        ("gt", 2, 2, False),
        ("gte", 2, 2, True),
        ("gte", 3, 2, False),
        ("lt", 3, 2, True),
        ("lt", 2, 2, False),
        ("lte", 2, 2, True),
        ("lte", 1, 2, False),
        ("eq", "true", True, False),
        ("eq", 1, 1.0, True),
        ("gt", 1, "2", False),
        ("gt", 0, True, False),
    ],
)
def test_match_operator_table(op, value, actual, expected):
    """protects=each operator's match and mismatch, and JSON equality without
    coercion; fails_when=true equals "true", 1 differs from 1.0, or an ordering
    operator accepts a string or boolean; no_claim=none beyond protects."""
    match = {"path": "field", "op": op, "value": value}
    assert evaluate_match(match, {"field": actual}) is expected


@pytest.mark.parametrize("op", ["eq", "ne", "in", "gt"])
def test_a_missing_path_is_a_mismatch_for_every_operator(op):
    """protects=a missing field never starts a flow, including under ne;
    fails_when=ne matches an absent field; no_claim=none beyond protects."""
    value = ["x"] if op == "in" else 1
    assert evaluate_match({"path": "a.b", "op": op, "value": value}, {"a": {}}) is False
    assert evaluate_match(None, {}) is True


def test_status_mapping_fires_only_on_succeeded_and_failed():
    """protects=only SUCCEEDED and FAILED map to a subscription status;
    fails_when=STOPPED or TIMEOUT fires a chain; no_claim=none beyond protects."""
    assert chain_status("SUCCEEDED") == "succeeded"
    assert chain_status("FAILED") == "failed"
    for other in ("STOPPED", "TIMEOUT", "CANCELLED", "RUNNING", None):
        assert chain_status(other) is None


def test_trigger_schema_rejects_bad_statuses_and_values():
    """protects=on_status is a non-empty deduplicated subset and match values
    fit their operator; fails_when=an empty list, an unknown status, a string
    under gt or an empty in-list is accepted; no_claim=none beyond protects."""
    ok = FlowExecutionTrigger(upstream_flow="x", on_status=["failed", "failed"])
    assert ok.on_status == ["failed"]
    for bad in ([], ["stopped"]):
        with pytest.raises(ValueError):
            FlowExecutionTrigger(upstream_flow="x", on_status=bad)
    for op, value in (("gt", "1"), ("gt", True), ("in", []), ("eq", {"a": 1})):
        with pytest.raises(ValueError):
            FlowExecutionMatch(path="v", op=op, value=value)
    with pytest.raises(ValueError):
        FlowExecutionMatch(path="", op="eq", value=1)


def test_authored_result_document_drops_undeclared_platform_keys():
    """protects=the payload is the result as the schema saw it; fails_when=an
    undeclared platform key reaches the downstream or a declared one is
    dropped; no_claim=none beyond protects."""
    document = {"verdict": "x", "usage": {"t": 1}, "session_id": "s"}
    assert authored_result_document(document, None) == {"verdict": "x"}
    declared = {"properties": {"usage": {}}}
    assert authored_result_document(document, declared) == {
        "verdict": "x",
        "usage": {"t": 1},
    }


# --- save-time validation --------------------------------------------------


def test_validation_resolves_the_upstream_by_name_and_normalises(db_session, test_user):
    """protects=the stored block carries upstream_flow_id and no upstream_flow;
    fails_when=the write-only reference is stored or the id is not the
    upstream's; no_claim=the HTTP layer and its 422 mapping are not covered."""
    upstream = _flow(db_session, name="Classifier", account_id=test_user.account_id)
    stored = validate_flow_execution_trigger(
        db_session,
        trigger_event_source="flow_execution",
        trigger_config={
            "other": 1,
            "flow_execution": {"upstream_flow": "Classifier", "on_status": ["failed"]},
        },
        account_id=test_user.account_id,
        flow_id=None,
        flow=None,
    )
    assert stored == {
        "other": 1,
        "flow_execution": {
            "upstream_flow_id": str(upstream.id),
            "on_status": ["failed"],
        },
    }


def test_validation_rejections(db_session, test_user):
    """protects=missing block, block under another source, unknown and
    cross-account upstream (same message), self reference and match on an
    untyped upstream are refused; fails_when=any of them is stored;
    no_claim=the triage and read-only downstream refusals and the HTTP 422
    mapping are not covered here."""
    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    other = crud_account.create(
        db_session,
        obj_in={"organization_name": f"o-{uuid.uuid4().hex[:8]}", "is_active": True},
    )
    foreign = _flow(db_session, name="Foreign", account_id=other.id)

    def check(source, config, flow_id=None):
        with pytest.raises(ChainTriggerConfigError) as raised:
            validate_flow_execution_trigger(
                db_session,
                trigger_event_source=source,
                trigger_config=config,
                account_id=account_id,
                flow_id=flow_id,
                flow=None,
            )
        return str(raised.value)

    def block(**kwargs):
        return {"flow_execution": {"on_status": ["succeeded"], **kwargs}}

    check("flow_execution", {})
    check("webhook", block(upstream_flow="Classifier"))
    unknown = check("flow_execution", block(upstream_flow=str(uuid.uuid4())))
    assert check("flow_execution", block(upstream_flow=str(foreign.id))) == unknown
    assert check("flow_execution", block(upstream_flow="Foreign")) == unknown
    check("flow_execution", block(upstream_flow="Classifier"), flow_id=upstream.id)
    check(
        "flow_execution",
        block(
            upstream_flow="Classifier",
            match={"path": "verdict", "op": "eq", "value": "x"},
        ),
    )
    check("flow_execution", {"flow_execution": {"upstream_flow": "Classifier"}})


# --- firing ----------------------------------------------------------------

pytestmark_async = pytest.mark.asyncio


@pytestmark_async
async def test_a_succeeded_upstream_starts_one_child_with_lineage_and_payload(
    db_session, test_user
):
    """protects=one downstream execution with parent, root, depth+1 and the
    authored result as payload, and a second hook call adds none;
    fails_when=zero or two children, wrong lineage, or platform keys in the
    payload; no_claim=dispatch is mocked, so nothing proves the child runs."""
    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    down = _flow(db_session, name="Worker", account_id=account_id, upstream=upstream)
    execution = _execution(
        db_session, upstream, result={"verdict": "escalate", "session_id": "s"}
    )

    outcomes = await _fire(db_session, execution, upstream)
    again = await _fire(db_session, execution, upstream)

    children = _children(db_session, execution)
    assert len(children) == 1
    child = children[0]
    assert str(child.flow_id) == str(down.id)
    assert str(child.root_execution_id) == str(execution.id)
    assert child.delegation_depth == 1
    details = child.trigger_event_details
    assert details["source"] == "flow_execution"
    assert details["payload"] == {"verdict": "escalate"}
    assert details["upstream"]["execution_id"] == str(execution.id)
    assert details["upstream"]["status"] == "SUCCEEDED"
    assert details["delegation"]["depth"] == 1
    assert [o["outcome"] for o in outcomes] == ["started"]
    assert outcomes[0]["execution_id"] == str(child.id)
    assert again == []


@pytestmark_async
async def test_status_subscription_decides_what_starts(db_session, test_user):
    """protects=a failed subscriber starts on FAILED only, a both subscriber
    on either, and STOPPED starts nothing; fails_when=a status outside
    on_status starts a run; no_claim=dispatch is mocked."""
    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    _flow(
        db_session,
        name="OnFail",
        account_id=account_id,
        upstream=upstream,
        on_status=["failed"],
    )
    _flow(
        db_session,
        name="Both",
        account_id=account_id,
        upstream=upstream,
        on_status=["succeeded", "failed"],
    )
    succeeded = _execution(db_session, upstream)
    failed = _execution(db_session, upstream, status="FAILED")
    stopped = _execution(db_session, upstream, status="STOPPED")

    await _fire(db_session, succeeded, upstream, "SUCCEEDED")
    await _fire(db_session, failed, upstream, "FAILED")
    await _fire(db_session, stopped, upstream, "STOPPED")

    assert len(_children(db_session, succeeded)) == 1
    assert len(_children(db_session, failed)) == 2
    assert _children(db_session, stopped) == []


@pytestmark_async
async def test_a_condition_gates_the_start(db_session, test_user):
    """protects=the match condition starts the flow only on a matching, schema
    valid result; fails_when=a different value, a missing field or a result
    not marked valid starts a run or records an outcome; no_claim=dispatch is
    mocked; the validation outcome is set by the fixture, not the runner."""
    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    upstream.result_schema = SCHEMA
    db_session.flush()
    _flow(
        db_session,
        name="Worker",
        account_id=account_id,
        upstream=upstream,
        match={"path": "verdict", "op": "eq", "value": "escalate"},
    )
    cases = [
        ({"verdict": "escalate"}, True, 1),
        ({"verdict": "ignore"}, True, 0),
        ({"other": 1}, True, 0),
        ({"verdict": "escalate"}, False, 0),
        ({"verdict": "escalate"}, None, 0),
    ]
    for result, valid, expected in cases:
        execution = _execution(db_session, upstream, result=result, valid=valid)
        outcomes = await _fire(db_session, execution, upstream)
        assert len(_children(db_session, execution)) == expected
        assert len(outcomes) == expected


@pytestmark_async
async def test_a_cycle_is_refused_and_recorded(db_session, test_user):
    """protects=A to B to A stops at B with cycle_detected and no new row;
    fails_when=B's finish starts A again; no_claim=dispatch is mocked, so B's
    execution is finished by the test, not by a runner."""
    account_id = test_user.account_id
    flow_a = _flow(db_session, name="A", account_id=account_id)
    flow_b = _flow(db_session, name="B", account_id=account_id, upstream=flow_a)
    flow_a.trigger_event_source = "flow_execution"
    flow_a.trigger_config = {
        "flow_execution": {
            "upstream_flow_id": str(flow_b.id),
            "on_status": ["succeeded"],
        }
    }
    db_session.flush()
    run_a = _execution(db_session, flow_a)

    await _fire(db_session, run_a, flow_a)
    (run_b,) = _children(db_session, run_a)
    outcomes = await _fire(db_session, run_b, flow_b)

    assert _children(db_session, run_b) == []
    assert [(o["outcome"], o["reason"]) for o in outcomes] == [
        ("refused", "cycle_detected")
    ]


@pytestmark_async
async def test_depth_disabled_and_foreign_subscribers_never_start(
    db_session, test_user, monkeypatch
):
    """protects=the depth cap refuses with depth_exceeded, and a disabled
    subscriber or one in another account is never started; fails_when=any of
    the three creates a row; no_claim=dispatch is mocked."""
    from preloop.config import settings

    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    other = crud_account.create(
        db_session,
        obj_in={"organization_name": f"o-{uuid.uuid4().hex[:8]}", "is_active": True},
    )
    _flow(db_session, name="Foreign", account_id=other.id, upstream=upstream)
    disabled = _flow(db_session, name="Off", account_id=account_id, upstream=upstream)
    disabled.is_enabled = False
    db_session.flush()
    execution = _execution(db_session, upstream)

    assert await _fire(db_session, execution, upstream) == []
    assert _children(db_session, execution) == []

    _flow(db_session, name="Worker", account_id=account_id, upstream=upstream)
    monkeypatch.setattr(settings, "flow_delegation_max_depth", 0)
    outcomes = await _fire(db_session, execution, upstream)
    assert [(o["outcome"], o["reason"]) for o in outcomes] == [
        ("refused", "depth_exceeded")
    ]
    assert _children(db_session, execution) == []


def test_a_restricted_ci_upstream_is_refused(db_session, test_user):
    """protects=the rule check answers restricted_ci for an upstream carrying
    a CI principal, binding or key, before any other rule; fails_when=a
    restricted CI run may fan out into a second execution; no_claim=the
    upstream is a stand-in object (a database trigger makes CI attribution
    immutable on a stored row), so the hook is not driven end to end and no
    log row is asserted."""
    from types import SimpleNamespace

    from preloop.services.flow_chain_trigger import _refusal

    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    down = _flow(db_session, name="Worker", account_id=account_id, upstream=upstream)
    for name in ("ci_principal_id", "ci_review_binding", "initiating_ci_key_id"):
        fields = {
            "ci_principal_id": None,
            "ci_review_binding": None,
            "initiating_ci_key_id": None,
            name: "synthetic",
        }
        execution = SimpleNamespace(id=uuid.uuid4(), delegation_depth=0, **fields)
        assert _refusal(db_session, execution, upstream, down) == "restricted_ci"


@pytestmark_async
async def test_the_kill_switch_refuses_and_leaves_the_upstream_untouched(
    db_session, test_user
):
    """protects=with flows halted nothing starts, flows_halted is recorded and
    the upstream keeps its status and result; fails_when=a chained run starts
    under a halt or the hook rewrites the upstream; no_claim=dispatch is
    mocked."""
    from preloop.models.crud import crud_account_halt
    from preloop.models.models.account_halt import HALT_SCOPE_FLOWS
    from preloop.services.kill_switch import invalidate_kill_switch_cache

    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    _flow(db_session, name="Worker", account_id=account_id, upstream=upstream)
    execution = _execution(db_session, upstream, result={"verdict": "x"})
    crud_account_halt.set_scopes(
        db_session,
        account_id=account_id,
        scopes=[HALT_SCOPE_FLOWS],
        active=True,
        user_id=test_user.id,
        reason="chain drill",
    )
    invalidate_kill_switch_cache(account_id)
    try:
        outcomes = await _fire(db_session, execution, upstream)
    finally:
        invalidate_kill_switch_cache(account_id)

    assert [(o["outcome"], o["reason"]) for o in outcomes] == [
        ("refused", "flows_halted")
    ]
    assert _children(db_session, execution) == []
    assert execution.status == "SUCCEEDED"
    assert execution.result == {"verdict": "x"}


@pytestmark_async
async def test_one_refused_subscriber_does_not_stop_the_next(db_session, test_user):
    """protects=a refusal for one subscriber leaves the others to start;
    fails_when=the loop stops at the first refusal; no_claim=the refusal is
    produced by a patched rule check, not by a real cap; dispatch is mocked."""
    account_id = test_user.account_id
    upstream = _flow(db_session, name="Classifier", account_id=account_id)
    first = _flow(db_session, name="W1", account_id=account_id, upstream=upstream)
    second = _flow(db_session, name="W2", account_id=account_id, upstream=upstream)
    ordered = sorted([first, second], key=lambda flow: str(flow.id))
    execution = _execution(db_session, upstream)

    from preloop.services import flow_chain_trigger

    real = flow_chain_trigger._refusal

    def refuse_first(db, upstream_execution, upstream_flow, subscriber):
        if str(subscriber.id) == str(ordered[0].id):
            return "budget_exceeded"
        return real(db, upstream_execution, upstream_flow, subscriber)

    with patch.object(flow_chain_trigger, "_refusal", refuse_first):
        outcomes = await _fire(db_session, execution, upstream)

    assert sorted(o["outcome"] for o in outcomes) == ["refused", "started"]
    children = _children(db_session, execution)
    assert [str(child.flow_id) for child in children] == [str(ordered[1].id)]
