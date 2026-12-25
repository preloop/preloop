"""Signed webhook ingress through the app against a real database (#1415).

Each test states its card: protects / fails_when / no_claim. Dispatch is
mocked (``_start_flow_execution``); no model provider is called.
"""

import hashlib
import hmac
import json
import time
from datetime import timedelta
from typing import Any, Optional
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import schemas
from preloop.models.crud import crud_flow
from preloop.models.models.audit_log import AuditLog
from preloop.models.models.flow_execution import FlowExecution
from preloop.services.flow_trigger_service import FlowTriggerService

URL_TOKEN = "synthetic-url-token-0123456789abcdefghij"
SIGNING = "synthetic-signing-secret-of-at-least-32-chars"
BODY = json.dumps({"id": "evt_100", "data": {"issue": "n/a"}}).encode()


def _client(db: Session) -> TestClient:
    from preloop.api.endpoints.flows import router
    from preloop.models.db.session import get_db_session as get_db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def _flow(db: Session, user: Any, **config: Any) -> Any:
    return crud_flow.create(
        db=db,
        flow_in=schemas.FlowCreate(
            name=f"Signed ingress {time.time_ns()}",
            trigger_event_source="webhook",
            trigger_event_types=["webhook"],
            webhook_config=schemas.WebhookConfig(
                webhook_secret=URL_TOKEN, signing_secret=SIGNING, **config
            ),
            prompt_template="Handle the alert",
            agent_type="openhands",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            is_enabled=True,
        ),
        account_id=user.account_id,
    )


def _hex(signed: bytes, algorithm: str = "sha256") -> str:
    return hmac.new(SIGNING.encode(), signed, getattr(hashlib, algorithm)).hexdigest()


def _ts(body: bytes, t: Optional[int] = None, algorithm: str = "sha256") -> str:
    stamp = int(time.time()) if t is None else t
    return f"t={stamp},v1={_hex(str(stamp).encode() + b'.' + body, algorithm)}"


def _post(
    db: Session, flow: Any, body: bytes, header: Optional[str], token: str = URL_TOKEN
) -> Any:
    headers = {"content-type": "application/json"}
    if header is not None:
        headers["X-Preloop-Signature"] = header
    with patch.object(
        FlowTriggerService, "_start_flow_execution", new_callable=AsyncMock
    ):
        return _client(db).post(
            f"/webhooks/flows/{flow.id}/{token}", content=body, headers=headers
        )


def _executions(db: Session, flow: Any) -> list[FlowExecution]:
    return db.query(FlowExecution).filter(FlowExecution.flow_id == flow.id).all()


def _rejections(db: Session, flow: Any) -> list[AuditLog]:
    return (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "flow_webhook_rejected",
            AuditLog.resource_id == str(flow.id),
        )
        .all()
    )


def test_signing_secret_is_sealed_in_the_stored_column(
    db_session: Session, test_user: Any
) -> None:
    """protects=the stored webhook_config value for signing_secret starts with
    the sealed prefix; fails_when=the key is written in clear;
    no_claim=policy snapshots are not read here."""
    from sqlalchemy import text

    from preloop.models.db.encrypted_types import SEALED_PREFIX

    flow = _flow(db_session, test_user)
    db_session.flush()
    raw = db_session.execute(
        text("SELECT webhook_config->>'signing_secret' FROM flow WHERE id = :id"),
        {"id": flow.id},
    ).scalar_one()
    assert raw.startswith(SEALED_PREFIX)
    assert SIGNING not in raw


@pytest.mark.parametrize(
    ("config", "make_header"),
    [
        ({}, lambda: _ts(BODY)),
        ({"signature_algorithm": "sha512"}, lambda: _ts(BODY, algorithm="sha512")),
        ({"signature_scheme": "body"}, lambda: _hex(BODY)),
        ({"signature_scheme": "body"}, lambda: "sha256=" + _hex(BODY)),
        ({"signature_scheme": "body"}, lambda: _hex(BODY).upper()),
    ],
)
def test_correct_signature_creates_one_execution(
    db_session: Session, test_user: Any, config: dict[str, Any], make_header: Any
) -> None:
    """protects=a correctly signed delivery returns 200 and one execution that
    carries the handler-set key and signature_verified;
    fails_when=a valid delivery is rejected or the key is not stored;
    no_claim=dispatch is mocked, the agent never runs."""
    flow = _flow(db_session, test_user, **config)
    response = _post(db_session, flow, BODY, make_header())
    assert response.status_code == 200, response.text
    assert response.json()["deduplicated"] is False
    executions = _executions(db_session, flow)
    assert len(executions) == 1
    assert executions[0].webhook_delivery_key
    assert executions[0].trigger_event_details["signature_verified"] is True
    assert executions[0].trigger_event_details["payload"]["id"] == "evt_100"
    assert _rejections(db_session, flow) == []


@pytest.mark.parametrize(
    ("header", "body", "reason"),
    [
        (None, BODY, "missing_signature"),
        (lambda: "t=abc,v1=zz", BODY, "malformed_signature"),
        (lambda: f"t={int(time.time())},v1={'0' * 64}", BODY, "bad_signature"),
        (lambda: _ts(BODY), BODY + b" ", "bad_signature"),
        (lambda: _ts(BODY, t=int(time.time()) - 301), BODY, "stale_timestamp"),
        (lambda: _ts(BODY, t=int(time.time()) + 310), BODY, "stale_timestamp"),
    ],
)
def test_rejected_delivery_is_401_with_one_audit_row(
    db_session: Session, test_user: Any, header: Any, body: bytes, reason: str
) -> None:
    """protects=missing, malformed, wrong, tampered and stale deliveries get
    the one 401 message, no execution, and exactly one flow_webhook_rejected
    row with the reason and no body, signature or secret;
    fails_when=any creates an execution, leaks the reason to the caller, or
    writes zero or two rows; no_claim=the future-stale case uses +310 s rather
    than window+1 to stay clear of the wall clock moving during the test."""
    flow = _flow(db_session, test_user)
    value = header() if header else None
    response = _post(db_session, flow, body, value)
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid webhook signature"}
    assert _executions(db_session, flow) == []
    rows = _rejections(db_session, flow)
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "denied" and row.resource_type == "flow"
    assert str(row.account_id) == str(flow.account_id) and row.user_id is None
    assert row.details == {
        "reason": reason,
        "scheme": "timestamp",
        "header": "X-Preloop-Signature",
    }
    dumped = json.dumps(row.details)
    assert SIGNING not in dumped and "evt_100" not in dumped


def test_malformed_json_is_401_until_the_signature_is_valid(
    db_session: Session, test_user: Any
) -> None:
    """protects=a body that is not JSON answers 401 to an unsigned caller and
    400 to a signed one, and creates no execution either way;
    fails_when=the body is parsed before the signature is checked, or a signed
    garbled body starts an empty run;
    no_claim=other invalid bodies are covered by the unsigned webhook tests."""
    flow = _flow(db_session, test_user)
    unsigned = _post(db_session, flow, b"{not json", None)
    assert unsigned.status_code == 401
    signed = _post(db_session, flow, b"{not json", _ts(b"{not json"))
    assert signed.status_code == 400
    assert _executions(db_session, flow) == []
    assert [row.details["reason"] for row in _rejections(db_session, flow)] == [
        "missing_signature"
    ]


def test_deeply_nested_body_with_delivery_id_path_is_400(
    db_session: Session, test_user: Any
) -> None:
    """protects=a signed body nested past the parser limit is refused with 400;
    fails_when=reading delivery_id_path raises RecursionError as a 500;
    no_claim=the exact nesting limit is the interpreter's."""
    flow = _flow(db_session, test_user, delivery_id_path="id")
    body = b"[" * 200_000 + b"]" * 200_000
    response = _post(db_session, flow, body, _ts(body))
    assert response.status_code == 400
    assert _executions(db_session, flow) == []


@pytest.mark.parametrize("signed", [True, False])
def test_wrong_url_token_is_403_before_signature_work(
    db_session: Session, test_user: Any, signed: bool
) -> None:
    """protects=a wrong URL token returns 403 with no audit row whether or not
    a signature is present; fails_when=the signature is checked first or the
    403 is audited; no_claim=none beyond protects."""
    flow = _flow(db_session, test_user)
    header = _ts(BODY) if signed else None
    response = _post(db_session, flow, BODY, header, token="wrong-token")
    assert response.status_code == 403
    assert _rejections(db_session, flow) == []
    assert _executions(db_session, flow) == []


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"signature_scheme": "body", "delivery_id_path": "id"},
        {"signature_scheme": "body"},
    ],
)
def test_replay_returns_first_execution(
    db_session: Session, test_user: Any, config: dict[str, Any]
) -> None:
    """protects=the same signed request sent twice creates one execution; the
    second response is 200 replayed with the first id and one audit row with
    reason replayed; fails_when=a captured delivery starts a second run;
    no_claim=sequential sends only, the concurrent pair is not exercised."""
    flow = _flow(db_session, test_user, **config)
    header = _hex(BODY) if config.get("signature_scheme") == "body" else _ts(BODY)
    first = _post(db_session, flow, BODY, header)
    assert first.status_code == 200, first.text
    second = _post(db_session, flow, BODY, header)
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["replayed"] is True and body["deduplicated"] is True
    assert body["execution_id"] == first.json()["execution_id"]
    assert body["execution"]["id"] == first.json()["execution_id"]
    assert len(_executions(db_session, flow)) == 1
    rows = _rejections(db_session, flow)
    assert [row.details["reason"] for row in rows] == ["replayed"]


def _age_executions(db: Session, flow: Any, seconds: int) -> None:
    for execution in _executions(db, flow):
        execution.start_time = execution.start_time - timedelta(seconds=seconds)
    db.flush()


def test_body_scheme_with_delivery_id_is_remembered_after_the_window(
    db_session: Session, test_user: Any
) -> None:
    """protects=a delivery id is remembered for as long as the execution row
    exists; fails_when=the replay window bounds delivery:id keys;
    no_claim=the window is simulated by ageing start_time."""
    flow = _flow(
        db_session,
        test_user,
        signature_scheme="body",
        delivery_id_path="id",
        replay_window_seconds=30,
    )
    assert _post(db_session, flow, BODY, _hex(BODY)).status_code == 200
    _age_executions(db_session, flow, 3600)
    again = _post(db_session, flow, BODY, _hex(BODY))
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert len(_executions(db_session, flow)) == 1


def test_body_scheme_without_delivery_id_repeats_after_the_window(
    db_session: Session, test_user: Any
) -> None:
    """protects=the documented limit: a raw-body signature without a delivery
    id is accepted again after replay_window_seconds, and honours a window
    other than the 900 s content default; fails_when=the limit changes
    silently in either direction; no_claim=the window is simulated by ageing
    start_time, and the first run is finished by hand so running-execution
    coalescing does not stand in for replay protection."""
    flow = _flow(
        db_session, test_user, signature_scheme="body", replay_window_seconds=30
    )
    assert _post(db_session, flow, BODY, _hex(BODY)).status_code == 200
    _age_executions(db_session, flow, 20)
    inside = _post(db_session, flow, BODY, _hex(BODY))
    assert inside.json()["replayed"] is True
    _age_executions(db_session, flow, 20)
    for execution in _executions(db_session, flow):
        execution.status = "SUCCEEDED"
    db_session.flush()
    after = _post(db_session, flow, BODY, _hex(BODY))
    assert after.status_code == 200, after.text
    assert after.json().get("replayed") is not True
    assert len(_executions(db_session, flow)) == 2


def test_unsigned_flow_is_unchanged(db_session: Session, test_user: Any) -> None:
    """protects=a flow without signing_secret accepts an unsigned delivery,
    stores no webhook_delivery_key and no signature_verified, and ignores a
    key smuggled in the body; fails_when=unsigned flows start to dedupe or a
    sender can set the key; no_claim=prompt byte-identity is not checked."""
    flow = crud_flow.create(
        db=db_session,
        flow_in=schemas.FlowCreate(
            name=f"Unsigned {time.time_ns()}",
            trigger_event_source="webhook",
            trigger_event_types=["webhook"],
            webhook_config=schemas.WebhookConfig(webhook_secret=URL_TOKEN),
            prompt_template="Handle the alert",
            agent_type="openhands",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            is_enabled=True,
        ),
        account_id=test_user.account_id,
    )
    body = json.dumps({"webhook_delivery_key": "delivery:id:x"}).encode()
    response = _post(db_session, flow, body, None)
    assert response.status_code == 200, response.text
    execution = _executions(db_session, flow)[0]
    assert execution.webhook_delivery_key is None
    assert "signature_verified" not in execution.trigger_event_details
    assert "webhook_delivery_key" not in execution.trigger_event_details


def test_concurrent_copy_loses_on_the_unique_index(
    db_session: Session, test_user: Any
) -> None:
    """protects=when two copies of one delivery both pass the replay lookup,
    the unique index lets one execution exist and the loser answers 200
    replayed with the winner's id and one audit row;
    fails_when=the second copy creates an execution or returns 500;
    no_claim=the race is forced by blinding the handler's first lookup on one
    session, not by two real connections."""
    from preloop.services import webhook_delivery_dedupe as dedupe

    flow = _flow(db_session, test_user)
    header = _ts(BODY)
    first = _post(db_session, flow, BODY, header)
    assert first.status_code == 200, first.text

    real = dedupe.find_execution_for_delivery
    calls = {"n": 0}

    def blind_first_lookup(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        return None if calls["n"] == 1 else real(*args, **kwargs)

    with patch.object(dedupe, "find_execution_for_delivery", blind_first_lookup):
        with patch(
            "preloop.services.flow_trigger_service.find_execution_for_delivery",
            real,
        ):
            second = _post(db_session, flow, BODY, header)
    assert second.status_code == 200, second.text
    assert second.json()["replayed"] is True
    assert second.json()["execution_id"] == first.json()["execution_id"]
    assert len(_executions(db_session, flow)) == 1
    assert [r.details["reason"] for r in _rejections(db_session, flow)] == ["replayed"]


@pytest.mark.parametrize("mode", [None, "skip", "forward_as_note"])
def test_signed_reuse_survives_completion(
    db_session: Session, test_user: Any, mode: str | None
) -> None:
    """protects=each accepted id follows its execution through completion.
    fails_when=reuse forgets an id or overwrites the original key.
    no_claim=dispatch and note delivery are outside this test.
    """
    config = (
        {"concurrency": {"mode": mode, "key": "project"}}
        if mode
        else {"dedupe_path": "resource"}
    )
    flow = _flow(db_session, test_user, delivery_id_path="id", **config)
    bodies = [
        json.dumps(
            {"id": key, "resource": "monitor", "repository": {"full_name": "org/repo"}}
        ).encode()
        for key in ("first", "second", "third")
    ]
    first = _post(db_session, flow, bodies[0], _ts(bodies[0])).json()
    (execution,) = _executions(db_session, flow)
    execution.status = "RUNNING"
    db_session.flush()
    for body in bodies[1:]:
        response = _post(db_session, flow, body, _ts(body))
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["execution_id"] == first["execution_id"]
        assert result["deduplicated"] and not result.get("replayed")
    assert execution.webhook_delivery_key == "delivery:id:first"
    execution.status = "SUCCEEDED"
    db_session.flush()
    for body in bodies:
        result = _post(db_session, flow, body, _ts(body)).json()
        assert result["execution_id"] == first["execution_id"]
        assert result["replayed"] and result["deduplicated"]
    assert len(_executions(db_session, flow)) == 1
    assert len(_rejections(db_session, flow)) == 3


def test_signed_delivery_storage(db_session: Session, test_user: Any) -> None:
    """protects=scope, atomicity, uniqueness and cascading retention.
    fails_when=a receipt can cross flows, outlive a rollback or survive deletion.
    no_claim=retention scheduling is tested separately.
    """
    from sqlalchemy.exc import IntegrityError

    from preloop.models.crud import crud_flow_execution

    first, other = [
        _flow(db_session, test_user, delivery_id_path="id") for _ in range(2)
    ]
    for flow in (first, other):
        assert _post(db_session, flow, BODY, _ts(BODY)).status_code == 200
    (execution,) = _executions(db_session, first)
    key = "delivery:id:evt_100"

    def record(flow: Any, delivery_key: str) -> None:
        crud_flow_execution.record_signed_delivery(
            db_session,
            flow_id=flow.id,
            execution_id=execution.id,
            delivery_key=delivery_key,
        )
        db_session.flush()

    def lookup(flow: Any, delivery_key: str) -> FlowExecution | None:
        return crud_flow_execution.get_signed_delivery_execution(
            db_session,
            flow_id=flow.id,
            delivery_key=delivery_key,
            since=None,
        )

    with pytest.raises(IntegrityError) as duplicate, db_session.begin_nested():
        record(first, key)
    assert duplicate.value.orig.diag.constraint_name == "uq_signed_webhook_delivery"
    with pytest.raises(IntegrityError) as mismatch, db_session.begin_nested():
        record(other, "delivery:id:wrong")
    assert mismatch.value.orig.diag.sqlstate == "23503"
    savepoint = db_session.begin_nested()
    record(first, "delivery:id:rolled-back")
    assert lookup(first, "delivery:id:rolled-back") is execution
    savepoint.rollback()
    assert lookup(first, "delivery:id:rolled-back") is None
    assert lookup(first, key) is execution
    crud_flow_execution.delete_where_in(db_session, column="id", values=[execution.id])
    assert lookup(first, key) is None
    assert lookup(other, key) is not None


def test_reused_body_window_starts_at_acceptance(
    db_session: Session, test_user: Any
) -> None:
    """protects=receipt window on a long-running execution.
    fails_when=the original start governs reuse or the fingerprint never expires.
    no_claim=elapsed time is simulated.
    """
    from datetime import UTC, datetime

    from preloop.services.flow_webhook_signature import derive_delivery_key
    from preloop.services.webhook_delivery_dedupe import find_execution_for_delivery

    flow = _flow(
        db_session,
        test_user,
        signature_scheme="body",
        dedupe_path="resource",
        replay_window_seconds=30,
    )
    first = b'{"resource":"monitor","value":1}'
    second = b'{"resource":"monitor","value":2}'
    original = _post(db_session, flow, first, _hex(first)).json()
    _age_executions(db_session, flow, 3600)
    joined = _post(db_session, flow, second, _hex(second)).json()
    assert joined["execution_id"] == original["execution_id"]
    assert not joined.get("replayed")
    assert _post(db_session, flow, second, _hex(second)).json()["replayed"]
    assert (
        find_execution_for_delivery(
            db_session,
            flow_id=flow.id,
            signed=True,
            delivery_key=derive_delivery_key(flow.webhook_config, second, second),
            now=datetime.now(UTC) + timedelta(seconds=40),
            window_seconds=30,
        )
        is None
    )


def test_reused_key_wins_against_concurrent_insert(
    db_session: Session, test_user: Any
) -> None:
    """protects=one winner across coalescing and insertion.
    fails_when=a stale lookup creates another execution or returns an error.
    no_claim=the losing request's initial lookup is simulated.
    """
    flow = _flow(db_session, test_user, delivery_id_path="id", dedupe_path="resource")
    first = b'{"resource":"monitor","id":"one"}'
    second = b'{"resource":"monitor","id":"two"}'
    original = _post(db_session, flow, first, _ts(first)).json()
    assert _post(db_session, flow, second, _ts(second)).json()["deduplicated"]
    (execution,) = _executions(db_session, flow)
    execution.status = "SUCCEEDED"
    db_session.commit()
    with patch(
        "preloop.services.webhook_delivery_dedupe.find_execution_for_delivery",
        return_value=None,
    ):
        replay = _post(db_session, flow, second, _ts(second))
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"]
    assert replay.json()["execution_id"] == original["execution_id"]
    assert len(_executions(db_session, flow)) == 1
    assert len(_rejections(db_session, flow)) == 1
