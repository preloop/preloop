"""Keep-warm ping of local classifier models (#2779).

The end-to-end tests run a fake OpenAI-compatible upstream on localhost; no
real model is ever called.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, List, Optional

import pytest
from sqlalchemy import func, select

from preloop.models import models
from preloop.models.crud import crud_local_model_keep_warm
from preloop.services.classifier_detector import keep_warm
from preloop.services.classifier_detector.client import (
    ClassifierCall,
    ClassifierTransportError,
    TransportReply,
)
from preloop.services.policy.schema import SensitiveDataConfig
from preloop.services.sensitive_data.policy_store import (
    SENSITIVE_DATA_META_KEY,
    serialize_sensitive_data_config,
)

from .fakes import classifier_definition
from .phase_b import rule as phase_b_rule

ALIAS = "local-classifier"


class FakeUpstream:
    """An OpenAI-compatible chat endpoint that records what it was sent."""

    def __init__(self, *, delay_s: float = 0.0, status: int = 200) -> None:
        self.bodies: List[Dict[str, Any]] = []
        self.delay_s = delay_s
        self.status = status
        self.in_flight = 0
        self.max_in_flight = 0
        self._lock = threading.Lock()
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server API
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                with upstream._lock:
                    upstream.bodies.append(body)
                    upstream.in_flight += 1
                    upstream.max_in_flight = max(
                        upstream.max_in_flight, upstream.in_flight
                    )
                time.sleep(upstream.delay_s)
                with upstream._lock:
                    upstream.in_flight -= 1
                payload = json.dumps(
                    {
                        "id": "chatcmpl-fake",
                        "object": "chat.completion",
                        "created": 0,
                        "model": body.get("model", "fake"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "o"},
                                "finish_reason": "length",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 1,
                            "completion_tokens": 1,
                            "total_tokens": 2,
                        },
                    }
                ).encode()
                self.send_response(upstream.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __enter__(self) -> "FakeUpstream":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def detector_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from preloop.config import settings

    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    # The OpenAI client wants a key even for a local server; never sent anywhere
    # but the fake.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    # The fake upstream listens on loopback, which an operator opts in.
    monkeypatch.setattr(
        settings, "model_endpoint_allowed_cidrs", "127.0.0.0/8", raising=False
    )


@pytest.fixture
def upstream() -> Iterator[FakeUpstream]:
    with FakeUpstream() as fake:
        yield fake


def _local_model(db_session: Any, account_id: Any, url: str, alias: str = ALIAS):
    model = models.AIModel(
        name=f"local-{uuid.uuid4().hex[:6]}",
        provider_name="openai",
        model_identifier="fake-local",
        endpoint_type="direct",
        api_endpoint=url,
        account_id=account_id,
        meta_data={
            "local_inference": True,
            "gateway": {"enabled": True, "model_alias": alias},
        },
    )
    db_session.add(model)
    db_session.flush()
    return model


def _set_policy(
    db_session: Any,
    account_id: Any,
    *,
    keep: bool,
    rules: Optional[List[Dict[str, Any]]] = None,
    model_io: Optional[List[Dict[str, Any]]] = None,
    alias: str = ALIAS,
) -> None:
    config = SensitiveDataConfig.model_validate(
        {
            "detectors": {
                "classifiers": [
                    classifier_definition(keep_warm=keep, model=alias).model_dump(
                        mode="json"
                    )
                ]
            },
            "rules": rules or [],
        }
    )
    account = db_session.get(models.Account, account_id)
    meta = dict(account.meta_data or {})
    meta[SENSITIVE_DATA_META_KEY] = serialize_sensitive_data_config(config)
    if model_io is not None:
        meta["model_io_rules"] = model_io
    account.meta_data = meta
    db_session.flush()


def _usage_rows(db_session: Any, account_id: Any) -> int:
    return int(
        db_session.execute(
            select(func.count())
            .select_from(models.ApiUsage)
            .where(models.ApiUsage.account_id == account_id)
        ).scalar_one()
    )


# --- end to end against a fake upstream -----------------------------------


def test_a_keep_warm_classifier_model_gets_a_minimal_ping(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    """One-token generation, fixed content, no schema, no usage row."""
    account_id = test_user.account_id
    model = _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=True)
    usage_before = _usage_rows(db_session, account_id)

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.as_dict()["pinged"] == 1
    assert len(upstream.bodies) == 1
    body = upstream.bodies[0]
    assert body["messages"] == keep_warm.PING_MESSAGES
    assert body["max_tokens"] == keep_warm.PING_MAX_TOKENS
    assert "response_format" not in body
    assert "tools" not in body
    assert _usage_rows(db_session, account_id) == usage_before
    state = crud_local_model_keep_warm.get_for_models(
        db_session, account_id=account_id, ai_model_ids=[model.id]
    )[model.id]
    assert state.last_success_at is not None
    assert state.last_failure_at is None
    assert state.lease_until is None


def test_a_failed_ping_is_recorded_with_a_reason(
    db_session: Any, test_user: Any, detector_on: None
) -> None:
    account_id = test_user.account_id
    with FakeUpstream(status=500) as failing:
        model = _local_model(db_session, account_id, failing.url)
        _set_policy(db_session, account_id, keep=True)
        result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.failed == 1
    state = crud_local_model_keep_warm.get_for_models(
        db_session, account_id=account_id, ai_model_ids=[model.id]
    )[model.id]
    assert state.last_failure_at is not None
    assert state.last_failure_reason == keep_warm.FAILURE_UPSTREAM
    assert state.last_success_at is None
    assert state.lease_until is None


def test_a_classifier_an_enabled_rule_uses_is_kept_warm(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    account_id = test_user.account_id
    _local_model(db_session, account_id, upstream.url)
    _set_policy(
        db_session,
        account_id,
        keep=False,
        rules=[
            {
                "id": "secrets",
                "on": ["model.request"],
                "classifiers": ["program_secrets"],
                "action": "deny",
            }
        ],
    )

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.pinged == 1
    assert len(upstream.bodies) == 1


def test_an_unused_classifier_without_keep_warm_is_not_pinged(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    account_id = test_user.account_id
    _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=False)

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.targets == 0
    assert upstream.bodies == []


def test_nothing_is_pinged_while_the_detector_is_off(
    db_session: Any,
    test_user: Any,
    upstream: FakeUpstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PRELOOP_CLASSIFIER_DETECTOR", raising=False)
    account_id = test_user.account_id
    _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=True)

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.targets == 0
    assert upstream.bodies == []


def test_a_hosted_model_is_never_pinged(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    """A model edited to a public endpoint fails the locality check."""
    account_id = test_user.account_id
    model = _local_model(db_session, account_id, "https://api.example.com/v1")
    model.meta_data = {"gateway": {"enabled": True, "model_alias": ALIAS}}
    db_session.flush()
    _set_policy(db_session, account_id, keep=True)

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.targets == 0
    assert upstream.bodies == []


def test_a_model_already_being_pinged_is_skipped(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    """One ping in flight per model, across processes (the lease)."""
    account_id = test_user.account_id
    model = _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=True)
    now = datetime.now(timezone.utc)
    assert crud_local_model_keep_warm.claim(
        db_session,
        account_id=account_id,
        ai_model_id=model.id,
        now=now,
        lease=keep_warm.LEASE,
    )

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.skipped_in_flight == 1
    assert upstream.bodies == []


def test_an_expired_lease_does_not_block_the_next_ping(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    """A pinger that died leaves a lease that runs out on its own."""
    account_id = test_user.account_id
    model = _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=True)
    past = datetime.now(timezone.utc) - keep_warm.LEASE - timedelta(seconds=1)
    assert crud_local_model_keep_warm.claim(
        db_session,
        account_id=account_id,
        ai_model_id=model.id,
        now=past,
        lease=keep_warm.LEASE,
    )

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.pinged == 1


def test_a_model_shared_by_two_classifiers_is_pinged_once(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    account_id = test_user.account_id
    _local_model(db_session, account_id, upstream.url)
    config = SensitiveDataConfig.model_validate(
        {
            "detectors": {
                "classifiers": [
                    classifier_definition(keep_warm=True).model_dump(mode="json"),
                    classifier_definition(
                        name="other_secrets", keep_warm=True
                    ).model_dump(mode="json"),
                ]
            }
        }
    )
    account = db_session.get(models.Account, account_id)
    account.meta_data = {
        **(account.meta_data or {}),
        SENSITIVE_DATA_META_KEY: serialize_sensitive_data_config(config),
    }
    db_session.flush()

    result = keep_warm.run_keep_warm(db_session, account_ids=[account_id])

    assert result.targets == 1
    assert len(upstream.bodies) == 1


def test_the_full_pass_finds_accounts_with_classifiers(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    account_id = test_user.account_id
    _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=True)

    keep_warm.run_keep_warm(db_session)

    assert len(upstream.bodies) >= 1


# --- unit: target selection and the ping itself ----------------------------


def test_warm_names_follow_keep_warm_and_enabled_rules() -> None:
    config = SensitiveDataConfig.model_validate(
        {
            "detectors": {
                "classifiers": [
                    classifier_definition(name="flagged", keep_warm=True).model_dump(
                        mode="json"
                    ),
                    classifier_definition(name="used").model_dump(mode="json"),
                    classifier_definition(name="disabled_rule").model_dump(mode="json"),
                    classifier_definition(name="idle").model_dump(mode="json"),
                ]
            },
            "rules": [
                {
                    "id": "on",
                    "on": ["model.request"],
                    "classifiers": ["used"],
                    "action": "deny",
                },
                {
                    "id": "off",
                    "enabled": False,
                    "on": ["model.request"],
                    "classifiers": ["disabled_rule"],
                    "action": "deny",
                },
            ],
        }
    )
    assert keep_warm.warm_classifier_names(config, []) == ["flagged", "used"]


def test_a_stored_model_io_rule_binding_counts_as_use() -> None:
    config = SensitiveDataConfig.model_validate(
        {
            "detectors": {
                "classifiers": [
                    classifier_definition(name="bound").model_dump(mode="json")
                ]
            }
        }
    )
    rule = phase_b_rule(detectors={"classifier": {"name": "bound"}})
    assert keep_warm.warm_classifier_names(config, [rule]) == ["bound"]
    rule.enabled = False
    assert keep_warm.warm_classifier_names(config, [rule]) == []


def test_ping_reports_failures_as_reason_codes() -> None:
    sent: List[ClassifierCall] = []

    def ok(call: ClassifierCall) -> TransportReply:
        sent.append(call)
        return TransportReply(content="o")

    def timeout(call: ClassifierCall) -> TransportReply:
        raise ClassifierTransportError("Timeout")

    def broken(call: ClassifierCall) -> TransportReply:
        raise RuntimeError("boom")

    assert keep_warm.ping(ok, ALIAS) is None
    assert sent[0].response_format is None
    assert sent[0].cache_prompt is False
    assert sent[0].metadata == {"purpose": keep_warm.KEEP_WARM_PURPOSE}
    assert keep_warm.ping(timeout, ALIAS) == keep_warm.FAILURE_TIMEOUT
    assert keep_warm.ping(broken, ALIAS) == keep_warm.FAILURE_UPSTREAM


def test_the_task_is_dispatchable_and_scheduled_below_ollama_unload() -> None:
    from preloop.config import settings
    from preloop.sync import tasks

    assert "keep_classifier_models_warm" in tasks.DISPATCHABLE_TASKS
    assert settings.classifier_keep_warm_interval_seconds < 300
    assert keep_warm.PING_TIMEOUT_S * 2 <= keep_warm.LEASE.total_seconds()


def test_a_deactivated_account_is_left_out_of_the_full_pass(
    db_session: Any, test_user: Any, detector_on: None, upstream: FakeUpstream
) -> None:
    account_id = test_user.account_id
    _local_model(db_session, account_id, upstream.url)
    _set_policy(db_session, account_id, keep=True)
    db_session.get(models.Account, account_id).is_active = False
    db_session.flush()

    keep_warm.run_keep_warm(db_session)

    assert upstream.bodies == []
