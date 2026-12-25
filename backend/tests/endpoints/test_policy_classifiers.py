"""Classifier endpoints and the validate/upload verdict (#2760 Phase A)."""

from __future__ import annotations

import copy
import json
import logging
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.classifier_detector.client import (
    ClassifierCall,
    TransportReply,
)
from tests.services.classifier_detector.fakes import items_in, reply_for
from tests.services.classifier_detector.test_schema import CLASSIFIER, _document

CANARY = "CANARY-0b7d-tamarack"


def _add_model(db: Session, user: models.User, alias: str, *, local: bool) -> None:
    meta: Dict[str, Any] = {"gateway": {"enabled": True, "model_alias": alias}}
    if local:
        meta["local_inference"] = True
    db.add(
        models.AIModel(
            account_id=user.account_id,
            name=alias,
            provider_name="openai",
            model_identifier=alias,
            endpoint_type="direct",
            api_endpoint=None,
            is_default=False,
            meta_data=meta,
        )
    )
    db.flush()


def _validate(client: TestClient, doc: Dict[str, Any]) -> Any:
    return client.post(
        "/api/v1/policies/validate",
        files={"file": ("policy.json", json.dumps(doc))},
    )


def _upload(client: TestClient, doc: Dict[str, Any]) -> Any:
    return client.post(
        "/api/v1/policies/upload",
        data={"dry_run": "true"},
        files={"file": ("policy.json", json.dumps(doc))},
    )


def _paths(errors: List[Dict[str, Any]]) -> List[str]:
    return sorted(str(error.get("path")) for error in errors)


def test_hosted_model_rejected_by_validate_and_upload_alike(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=AC1 (400 naming the field; validate and upload agree);
    fails_when=either endpoint accepts a classifier on a hosted model or they
    disagree; no_claim=the Go CLI's rendering."""
    _add_model(db_session, test_user, "local-classifier", local=False)
    validated = _validate(client, _document())
    assert validated.status_code == 200, validated.text
    assert validated.json()["is_valid"] is False
    uploaded = _upload(client, _document())
    assert uploaded.status_code == 400, uploaded.text
    expected = ["$.sensitive_data.detectors.classifiers[0].model"]
    assert _paths(validated.json()["errors"]) == expected
    assert _paths(uploaded.json()["detail"]["errors"]) == expected


def test_local_model_accepted_by_validate_and_upload_alike(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=AC1 accept path; fails_when=a local classifier is rejected by
    either endpoint; no_claim=enforcement (Phase B)."""
    _add_model(db_session, test_user, "local-classifier", local=True)
    validated = _validate(client, _document())
    assert validated.json()["is_valid"] is True, validated.text
    assert any("on_detector_timeout" in w for w in validated.json()["warnings"])
    uploaded = _upload(client, _document())
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["success"] is True


@pytest.mark.parametrize(
    "mutate,status",
    [
        (lambda d: d["sensitive_data"]["rules"][0].update(classifiers=["nope"]), 400),
        (lambda d: d["sensitive_data"]["rules"][0].update(action="redact"), 400),
        (
            lambda d: d["sensitive_data"]["detectors"]["classifiers"][0].update(
                policy="x" * 4001
            ),
            400,
        ),
    ],
)
def test_schema_rejections_are_400_on_both(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    mutate: Any,
    status: int,
) -> None:
    """protects=AC1 unknown name, redact, limits on both endpoints;
    fails_when=one endpoint accepts what the other rejects; no_claim=none."""
    _add_model(db_session, test_user, "local-classifier", local=True)
    doc = _document()
    mutate(doc)
    assert _validate(client, doc).json()["is_valid"] is False
    assert _upload(client, doc).status_code == status


def _store_classifier(client: TestClient, db: Session, user: models.User) -> None:
    _add_model(db, user, "local-classifier", local=True)
    response = client.post(
        "/api/v1/policies/upload",
        data={"dry_run": "false"},
        files={"file": ("policy.json", json.dumps(_document()))},
    )
    assert response.status_code == 200, response.text


def _fake_transport(mocker: MockerFixture, verdict: str = "sensitive") -> List[Any]:
    calls: List[ClassifierCall] = []

    def send(call: ClassifierCall) -> TransportReply:
        calls.append(call)
        entries = [
            {
                "verdict": verdict,
                "category": "program_name" if verdict == "sensitive" else None,
                "confidence": 0.93,
            }
            for _ in items_in(call)
        ]
        return TransportReply(content=reply_for(entries), prompt_tokens=50)

    mocker.patch(
        "preloop.api.endpoints.policy_classifiers.build_local_transport",
        return_value=send,
    )
    return calls


def test_test_endpoint_returns_verdict_and_logs_no_text(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects=section 10 test endpoint; fails_when=the verdict is wrong,
    the call skips the fake, or a log line carries the text; no_claim=storage
    beyond logs (nothing in this path writes rows)."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    _store_classifier(client, db_session, test_user)
    calls = _fake_transport(mocker)
    caplog.set_level(logging.DEBUG)
    response = client.post(
        "/api/v1/policies/classifiers/program_secrets/test",
        json={"text": f"Project {CANARY} slips"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "sensitive"
    assert body["category"] == "program_name"
    assert body["flagged"] is True
    assert body["prompt_tokens"] == 50
    assert len(calls) == 1
    assert all(CANARY not in record.getMessage() for record in caplog.records)


def test_test_endpoint_reports_unavailable_never_clean(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=section 6 on the test path; fails_when=an invalid reply comes
    back as a clean verdict; no_claim=none."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    _store_classifier(client, db_session, test_user)
    mocker.patch(
        "preloop.api.endpoints.policy_classifiers.build_local_transport",
        return_value=lambda call: TransportReply(content="looks clean to me"),
    )
    body = client.post(
        "/api/v1/policies/classifiers/program_secrets/test", json={"text": "x"}
    ).json()
    assert body["verdict"] is None
    assert body["flagged"] is False
    assert body["unavailable"] == "invalid_reply"


def test_test_endpoint_guards(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=flag gate, unknown name, draft name mismatch; fails_when=a
    call is made with the flag off or for an undefined classifier;
    no_claim=none."""
    calls = _fake_transport(mocker)
    monkeypatch.delenv("PRELOOP_CLASSIFIER_DETECTOR", raising=False)
    off = client.post(
        "/api/v1/policies/classifiers/program_secrets/test", json={"text": "x"}
    )
    assert off.status_code == 409
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    missing = client.post(
        "/api/v1/policies/classifiers/program_secrets/test", json={"text": "x"}
    )
    assert missing.status_code == 404
    draft = copy.deepcopy(CLASSIFIER)
    draft["name"] = "other"
    mismatch = client.post(
        "/api/v1/policies/classifiers/program_secrets/test",
        json={"text": "x", "classifier": draft},
    )
    assert mismatch.status_code == 422
    draft["name"] = "program_secrets"
    ok = client.post(
        "/api/v1/policies/classifiers/program_secrets/test",
        json={"text": "x", "classifier": draft},
    )
    assert ok.status_code == 200, ok.text
    assert len(calls) == 1


def test_report_endpoint_builds_json_and_markdown(client: TestClient) -> None:
    """protects=section 11 report over posted predictions; fails_when=the
    endpoint miscounts or needs text; no_claim=none."""
    predictions = [
        {
            "id": "a",
            "label": "sensitive",
            "category": "program_name",
            "tags": ["plain"],
            "chars": 40,
            "verdict": "sensitive",
            "predicted_category": "program_name",
            "confidence": 0.9,
            "latency_ms": 800.0,
        },
        {
            "id": "b",
            "label": "clean",
            "tags": ["hard_negative"],
            "chars": 40,
            "verdict": "sensitive",
            "predicted_category": "program_name",
            "confidence": 0.8,
            "latency_ms": 900.0,
        },
        {"id": "c", "label": "clean", "chars": 10, "unavailable": "timeout"},
    ]
    response = client.post(
        "/api/v1/policies/classifiers/eval/report",
        json={
            "classifier": "program_secrets",
            "model": "local-classifier",
            "threshold": 0.7,
            "max_chunk_chars": 8000,
            "dataset": "mine.jsonl",
            "predictions": predictions,
        },
    )
    assert response.status_code == 200, response.text
    overall = response.json()["report"]["overall"]
    assert (overall["tp"], overall["fp"], overall["unavailable"]) == (1, 1, 1)
    assert "# Classifier evaluation: program_secrets" in response.json()["markdown"]


def test_test_endpoint_writes_nothing_to_the_verdict_store(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=section 10 "the result is not cached"; fails_when=a console
    test run adds a verdict or segment-state row that a later request could
    reuse; no_claim=other stores (the endpoint touches none)."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    _store_classifier(client, db_session, test_user)
    _fake_transport(mocker)

    def counts() -> tuple[int, int]:
        return (
            db_session.query(models.ClassifierVerdict).count(),
            db_session.query(models.ClassifierSegmentState).count(),
        )

    before = counts()
    for _ in range(2):
        response = client.post(
            "/api/v1/policies/classifiers/program_secrets/test",
            json={"text": f"Project {CANARY} slips"},
        )
        assert response.status_code == 200, response.text
    assert counts() == before


def _decision_row(
    db: Session, user: models.User, summary: Dict[str, Any], *, minutes_ago: int
) -> None:
    from datetime import datetime, timedelta, timezone

    from preloop.models.crud.audit_log import crud_audit_log

    row = crud_audit_log.log_action(
        db=db,
        account_id=user.account_id,
        user_id=user.id,
        action="policy_deny",
        resource_type="policy",
        resource_id="model.request",
        status="deny",
        details={"decision": "deny", "detector_summary": summary},
    )
    row.timestamp = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        minutes=minutes_ago
    )
    db.flush()


def test_status_counts_unavailable_blocks_in_the_last_hour(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=section 6 Attention count and section 12 status (latency,
    reachability); fails_when=blocks older than an hour or for another
    classifier are counted, the newest latency is not reported, or a local
    model reads as unreachable; no_claim=the Attention card rendering
    (frontend tests)."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    _store_classifier(client, db_session, test_user)
    unavailable = {
        "classifier.unavailable": "timeout",
        "classifier.name": "program_secrets",
        "detector_timeout": True,
    }
    _decision_row(db_session, test_user, unavailable, minutes_ago=5)
    _decision_row(db_session, test_user, unavailable, minutes_ago=30)
    _decision_row(db_session, test_user, unavailable, minutes_ago=90)
    _decision_row(
        db_session,
        test_user,
        {**unavailable, "classifier.name": "other_classifier"},
        minutes_ago=5,
    )
    verdict = {"classifier.name": "program_secrets", "classifier.latency_ms": 840}
    _decision_row(db_session, test_user, verdict, minutes_ago=10)
    _decision_row(
        db_session,
        test_user,
        {**verdict, "classifier.latency_ms": 2000},
        minutes_ago=50,
    )

    response = client.get("/api/v1/policies/classifiers/status")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enabled"] is True
    [status] = body["classifiers"]
    assert status["name"] == "program_secrets"
    assert status["model"] == "local-classifier"
    assert status["local"] is True and status["problem"] is None
    assert status["blocked_unavailable_last_hour"] == 2
    assert status["last_latency_ms"] == 840
    assert status["last_seen_at"]
    _add_model(db_session, test_user, "hosted-chat", local=False)
    body = client.get("/api/v1/policies/classifiers/status").json()
    assert body["local_models"] == ["local-classifier"]


def test_status_reports_disabled_and_not_local(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=status reachability; fails_when=a classifier whose model row
    turned hosted reads as local, or the flag-off state is hidden;
    no_claim=runner liveness (no model is called)."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    _store_classifier(client, db_session, test_user)
    monkeypatch.delenv("PRELOOP_CLASSIFIER_DETECTOR")
    [off] = client.get("/api/v1/policies/classifiers/status").json()["classifiers"]
    assert (off["local"], off["problem"]) == (True, "disabled")

    model = (
        db_session.query(models.AIModel)
        .filter(models.AIModel.account_id == test_user.account_id)
        .one()
    )
    model.meta_data = {"gateway": {"enabled": True, "model_alias": "local-classifier"}}
    db_session.flush()
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    [hosted] = client.get("/api/v1/policies/classifiers/status").json()["classifiers"]
    assert (hosted["local"], hosted["problem"]) == (False, "model_not_local")


def test_status_is_empty_without_classifiers(client: TestClient) -> None:
    """protects=status on an account with no classifiers; fails_when=the
    endpoint errors or invents entries; no_claim=none."""
    response = client.get("/api/v1/policies/classifiers/status")
    assert response.status_code == 200, response.text
    assert response.json()["classifiers"] == []


def test_status_reports_the_last_keep_warm_ping(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=#2779 keep-warm visibility; fails_when=the status hides the
    last ping outcome or calls an in-use classifier cold; no_claim=the ping
    itself (tests/services/classifier_detector/test_keep_warm.py)."""
    from datetime import datetime, timedelta, timezone

    from preloop.models.crud import crud_local_model_keep_warm

    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    _store_classifier(client, db_session, test_user)
    [before] = client.get("/api/v1/policies/classifiers/status").json()["classifiers"]
    assert before["keep_warm"] is True
    assert before["keep_warm_last_success_at"] is None

    model = (
        db_session.query(models.AIModel)
        .filter(models.AIModel.account_id == test_user.account_id)
        .one()
    )
    now = datetime.now(timezone.utc)
    for when, reason in ((now - timedelta(minutes=4), None), (now, "timeout")):
        assert crud_local_model_keep_warm.claim(
            db_session,
            account_id=test_user.account_id,
            ai_model_id=model.id,
            now=when,
            lease=timedelta(minutes=2),
        )
        crud_local_model_keep_warm.release(
            db_session,
            ai_model_id=model.id,
            now=when,
            latency_ms=120,
            failure_reason=reason,
        )

    [after] = client.get("/api/v1/policies/classifiers/status").json()["classifiers"]
    assert after["keep_warm_last_success_at"] is not None
    assert after["keep_warm_last_failure_at"] is not None
    assert after["keep_warm_last_failure_reason"] == "timeout"


def test_attention_scans_only_the_hour_used_for_unavailable_counts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Attention sees the same blocks while Policies retains day-old latency."""
    _store_classifier(client, db_session, test_user)
    base = {"classifier.name": "program_secrets"}
    unavailable = {**base, "classifier.unavailable": "timeout"}
    _decision_row(db_session, test_user, unavailable, minutes_ago=55)
    _decision_row(db_session, test_user, unavailable, minutes_ago=65)
    _decision_row(
        db_session, test_user, {**base, "classifier.latency_ms": 42}, minutes_ago=1380
    )
    url = "/api/v1/policies/classifiers/status"
    [home] = client.get(url, params={"attention": "true"}).json()["classifiers"]
    [policy] = client.get(url).json()["classifiers"]
    assert policy["last_latency_ms"] == 42
    assert home["last_latency_ms"] is None and home["last_seen_at"] is None
    assert home["blocked_unavailable_last_hour"] == 1
    for field in ("name", "model", "problem", "blocked_unavailable_last_hour"):
        assert home[field] == policy[field]
