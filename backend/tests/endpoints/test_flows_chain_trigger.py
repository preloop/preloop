"""Flow chaining through the HTTP API (#1417).

Real app, real database, authentication overridden by the ``client`` fixture.
Dispatch is mocked wherever an execution is started.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string"}},
    "required": ["verdict"],
}


def _create(client: TestClient, **fields: Any) -> Any:
    body: Dict[str, Any] = {
        "name": f"Flow {uuid.uuid4().hex[:6]}",
        "prompt_template": "Do the work",
        "agent_type": "codex",
        "agent_config": {},
    }
    body.update(fields)
    return client.post("/api/v1/flows", json=body)


def _chained(upstream: str, **block: Any) -> Dict[str, Any]:
    return {
        "trigger_event_source": "flow_execution",
        "trigger_config": {
            "flow_execution": {
                "upstream_flow": upstream,
                "on_status": ["succeeded"],
                **block,
            }
        },
    }


def _flow_count(db: Session, account_id: Any) -> int:
    return db.query(models.Flow).filter(models.Flow.account_id == account_id).count()


def test_create_by_name_stores_the_resolved_id(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=POST with an upstream named by name answers 2xx and GET returns
    the event type flow_execution_finished and upstream_flow_id equal to the
    upstream's id, without the write-only upstream_flow key; fails_when=the
    name is stored, the id is wrong or the event type is not set by the
    server; no_claim=none beyond protects."""
    upstream = _create(client, name="Issue classifier")
    assert upstream.status_code == 200, upstream.text
    created = _create(client, name="Escalation", **_chained("Issue classifier"))
    assert created.status_code == 200, created.text

    read = client.get(f"/api/v1/flows/{created.json()['id']}").json()
    assert read["trigger_event_source"] == "flow_execution"
    assert read["trigger_event_types"] == ["flow_execution_finished"]
    block = read["trigger_config"]["flow_execution"]
    assert block == {
        "upstream_flow_id": upstream.json()["id"],
        "on_status": ["succeeded"],
    }


def test_the_seven_rejections_answer_422_and_store_nothing(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=each rejection of the spec is a 422 naming the field and adds
    no flow: missing block, block under another source, unknown and
    cross-account upstream with one message, self reference on update, bad
    on_status, malformed match, match on an untyped upstream, and a read-only
    review downstream; fails_when=any of them saves; no_claim=the triage
    downstream is refused by name, which the service test covers with a
    stand-in, since creating a real triage flow needs the global preset."""
    account_id = test_user.account_id
    upstream = _create(client, name="Issue classifier").json()
    other = crud.crud_account.create(
        db_session,
        obj_in={"organization_name": f"o-{uuid.uuid4().hex[:8]}", "is_active": True},
    )
    foreign = crud.crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Foreign", prompt_template="t", agent_type="codex", agent_config={}
        ),
        account_id=other.id,
    )
    before = _flow_count(db_session, account_id)

    def refused(**fields: Any) -> str:
        response = _create(client, **fields)
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert "trigger" in str(detail)
        return str(detail)

    refused(trigger_event_source="flow_execution", trigger_config={})
    refused(
        trigger_event_source="webhook",
        trigger_config={
            "flow_execution": {
                "upstream_flow": "Issue classifier",
                "on_status": ["succeeded"],
            }
        },
    )
    unknown = refused(**_chained(str(uuid.uuid4())))
    assert refused(**_chained(str(foreign.id))) == unknown
    assert refused(**_chained("Foreign")) == unknown
    refused(**_chained("Issue classifier", on_status=[]))
    refused(**_chained("Issue classifier", on_status=["stopped"]))
    refused(**_chained("Issue classifier", match={"path": "verdict", "op": "gt"}))
    assert "result schema" in refused(
        **_chained(
            "Issue classifier",
            match={"path": "verdict", "op": "eq", "value": "escalate"},
        )
    )
    assert _flow_count(db_session, account_id) == before

    self_ref = client.put(
        f"/api/v1/flows/{upstream['id']}", json=_chained(upstream["id"])
    )
    assert self_ref.status_code == 422, self_ref.text
    assert "own result" in self_ref.text
    assert (
        client.get(f"/api/v1/flows/{upstream['id']}").json()["trigger_event_source"]
        != "flow_execution"
    )

    # A read-only review flow is created directly: its repository list would
    # otherwise need a tracker fixture the subscription check does not read.
    reviewer = crud.crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Synthetic read-only review",
            prompt_template="Review this change",
            agent_type="codex",
            agent_config={},
            git_clone_config={
                "enabled": True,
                "publication_mode": "read_only",
                "repositories": [
                    {
                        "tracker_id": str(uuid.uuid4()),
                        "repository_url": "https://example.com/repo.git",
                    }
                ],
            },
        ),
        account_id=account_id,
    )
    db_session.flush()
    read_only = client.put(
        f"/api/v1/flows/{reviewer.id}", json=_chained("Issue classifier")
    )
    assert read_only.status_code == 422, read_only.text
    assert "read-only" in read_only.text
    db_session.refresh(reviewer)
    assert reviewer.trigger_event_source != "flow_execution"


def test_a_match_on_a_typed_upstream_is_accepted(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=a condition saves when the upstream has an enforced schema and
    comes back as sent; fails_when=a valid condition is refused or altered;
    no_claim=none beyond protects."""
    _create(client, name="Typed classifier", result_schema=SCHEMA)
    match = {"path": "verdict", "op": "in", "value": ["escalate", "page"]}
    created = _create(client, **_chained("Typed classifier", match=match))
    assert created.status_code == 200, created.text
    assert created.json()["trigger_config"]["flow_execution"]["match"] == match


def test_update_to_and_from_the_chain_source(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=an existing webhook flow can be switched to flow_execution and
    back; switching away with a config that drops the block stores no block,
    and switching away while the block stays is a 422; fails_when=a stale
    block survives under another source or the switch is refused;
    no_claim=none beyond protects."""
    upstream = _create(client, name="Issue classifier").json()
    flow = _create(client, name="Worker", trigger_event_source="webhook").json()

    to_chain = client.put(
        f"/api/v1/flows/{flow['id']}", json=_chained("Issue classifier")
    )
    assert to_chain.status_code == 200, to_chain.text
    body = to_chain.json()
    assert body["trigger_event_types"] == ["flow_execution_finished"]
    assert (
        body["trigger_config"]["flow_execution"]["upstream_flow_id"] == upstream["id"]
    )

    stale = client.put(
        f"/api/v1/flows/{flow['id']}", json={"trigger_event_source": "webhook"}
    )
    assert stale.status_code == 422, stale.text

    away = client.put(
        f"/api/v1/flows/{flow['id']}",
        json={
            "trigger_event_source": "webhook",
            "trigger_event_types": ["webhook"],
            "trigger_config": {},
        },
    )
    assert away.status_code == 200, away.text
    read = client.get(f"/api/v1/flows/{flow['id']}").json()
    assert read["trigger_event_source"] == "webhook"
    assert "flow_execution" not in (read["trigger_config"] or {})

    renamed = client.put(f"/api/v1/flows/{flow['id']}", json={"name": "Worker 2"})
    assert renamed.status_code == 200, renamed.text


def test_config_warnings_after_the_upstream_is_deleted(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=a chained flow whose upstream was deleted reports
    chain_upstream_missing and an unrelated edit still saves;
    fails_when=the dangling subscription is silent or blocks every edit;
    no_claim=none beyond protects."""
    upstream = _create(client, name="Issue classifier").json()
    flow = _create(client, name="Worker", **_chained("Issue classifier")).json()
    assert "chain_upstream_missing" not in [
        w["code"] for w in flow.get("config_warnings") or []
    ]

    deleted = client.delete(f"/api/v1/flows/{upstream['id']}")
    assert deleted.status_code in (200, 204), deleted.text

    read = client.get(f"/api/v1/flows/{flow['id']}").json()
    assert "chain_upstream_missing" in [w["code"] for w in read["config_warnings"]]
    edited = client.put(f"/api/v1/flows/{flow['id']}", json={"description": "x"})
    assert edited.status_code == 200, edited.text


def test_config_warnings_when_the_upstream_loses_its_schema(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=a condition pointing at an upstream whose schema validation was
    switched off reports chain_upstream_untyped; fails_when=a condition that
    can never match again is silent; no_claim=none beyond protects."""
    upstream = _create(client, name="Typed classifier", result_schema=SCHEMA).json()
    match = {"path": "verdict", "op": "eq", "value": "escalate"}
    flow = _create(client, **_chained("Typed classifier", match=match)).json()
    off = client.put(f"/api/v1/flows/{upstream['id']}", json={"validate_result": False})
    assert off.status_code == 200, off.text
    read = client.get(f"/api/v1/flows/{flow['id']}").json()
    assert "chain_upstream_untyped" in [w["code"] for w in read["config_warnings"]]


@pytest.mark.asyncio
async def test_the_tree_endpoint_lists_the_chained_run_under_its_upstream(
    db_session: Session, test_user: models.User, client: TestClient
) -> None:
    """protects=GET /flows/executions/{upstream}/tree shows the chained run as a
    child of the upstream execution; fails_when=the chained run is missing
    from the tree or sits at the root; no_claim=dispatch is mocked and the
    upstream's terminal state is written by the test."""
    from preloop.services.flow_chain_trigger import chain_execution_finished
    from preloop.services.flow_trigger_service import FlowTriggerService

    upstream_body = _create(client, name="Issue classifier").json()
    down_body = _create(client, name="Worker", **_chained("Issue classifier")).json()
    upstream = crud.crud_flow.get(db_session, id=upstream_body["id"])
    execution = crud.crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(flow_id=upstream.id, status="SUCCEEDED"),
    )
    db_session.flush()
    with (
        patch(
            "preloop.services.flow_trigger_service.get_nats_client",
            new_callable=AsyncMock,
        ),
        patch.object(
            FlowTriggerService, "_start_flow_execution", new_callable=AsyncMock
        ),
    ):
        outcomes = await chain_execution_finished(
            db_session, execution, upstream, "SUCCEEDED"
        )
    child_id = outcomes[0]["execution_id"]

    tree = client.get(f"/api/v1/flows/executions/{execution.id}/tree")
    assert tree.status_code == 200, tree.text
    (child,) = [n for n in tree.json()["executions"] if n["id"] == child_id]
    assert child["parent_execution_id"] == str(execution.id)
    assert child["flow_id"] == down_body["id"]
