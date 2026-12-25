"""Storage, rewriting and expiry of gateway call content."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_flow_execution_log,
    crud_gateway_call_body,
    crud_runtime_session_activity,
)
from preloop.models.crud import execution_credentials as inventory
from preloop.models.crud import gateway_call_body as storage
from preloop.models.crud.execution_credential_maintenance import (
    redact_stored_execution_credentials,
)
from preloop.models.models.gateway_call_body import KEEP_MONTH, json_bytes
from preloop.services import gateway_activity_maintenance as maintenance
from preloop.services.policy.schema import SensitiveDataConfig
from preloop.services.retention_purge import SWEEP_EXECUTION_LOGS, purge_class
from preloop.services.sensitive_data.stored_rows import (
    STORE_ACTIVITY,
    apply_to_stored_rows,
)

from tests.gateway_calls import (
    conversation,
    flow_execution,
    gateway_payload,
    record_session,
    runtime_session,
    usage_row,
)

Body, Context = models.GatewayCallBody, models.GatewayRequestContext
WINDOW = 30
LATER = datetime.now(UTC) + timedelta(days=100)


@pytest.fixture(autouse=True)
def window(monkeypatch: pytest.MonkeyPatch) -> dict[str, int | None]:
    """Give every account a short history window that a test can change."""
    current: dict[str, int | None] = {"days": WINDOW}
    monkeypatch.setattr(
        "preloop.services.analytics_history.storage_history_days",
        lambda db, account: current["days"],
    )
    storage._windows.clear()
    yield current
    storage._windows.clear()


def _calls(secret: str = "", *, count: int = 1) -> list[tuple[Any, Any]]:
    """Return calls that carry ``secret`` in every place content can be."""
    calls = conversation(count)
    for request, response in calls:
        request["system"] = f"Follow the rules. {secret}"
        request["tools"] = [{"name": "read", "description": f"Read. {secret}"}]
        request["messages"][1] = {
            "role": "user",
            # The preview cuts this text in the middle of the value.
            "content": "x" * 970 + secret + "y" * 4000,
        }
        reply = response["choices"][0]["message"]
        reply["tool_calls"][0]["function"]["arguments"] = json.dumps({"q": secret})
    return calls


def _flow_call(
    db: Session, execution: models.FlowExecution, account_id: Any, secret: str = ""
) -> models.FlowExecutionLog:
    ((request, response),) = _calls(secret)
    usage = usage_row(db, account_id, flow_execution_id=execution.id)
    return crud_flow_execution_log.append_log(
        db,
        str(execution.id),
        {
            "type": "model_gateway_call",
            "payload": gateway_payload(usage.id, request, response),
        },
    )


def _stored_text(db: Session) -> str:
    db.expire_all()
    return json.dumps(
        [[row.body, row.preview] for row in db.query(Body)]
        + [row.body for row in db.query(Context)]
        + [row.metadata_ for row in db.query(models.RuntimeSessionActivity)]
        + [row.metadata_ for row in db.query(models.FlowExecutionLog)]
    )


def _maintain(db: Session, **options: Any) -> maintenance.CallBodyResult:
    return maintenance.maintain_call_bodies(
        db, **{"batch_size": 100, "retention": True, "now": LATER, **options}
    )


# -- writing ----------------------------------------------------------------


def test_content_is_written_after_masking(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No part of the split sees a value the row itself would not have held."""

    class Masker:
        def mask(self, value: Any) -> Any:
            if value is None:
                return None
            return json.loads(json.dumps(value, default=str).replace("s3cret", "***"))

    monkeypatch.setattr(
        "preloop.models.crud.execution_credentials.for_session",
        lambda *_args: Masker(),
    )
    monkeypatch.setattr(
        "preloop.models.crud.execution_credentials.for_execution",
        lambda *_args: Masker(),
    )
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls("s3cret"))
    execution = flow_execution(db_session, test_user.account_id)
    _flow_call(db_session, execution, test_user.account_id, "s3cret")

    stored = _stored_text(db_session)
    assert "s3cret" not in stored and "***" in stored
    # Both calls sent the same definitions, so the masked value is shared.
    assert db_session.query(Context).count() == 2


def test_context_is_shared_within_an_account_only(
    db_session: Session, test_user: models.User
) -> None:
    other = models.Account(organization_name="Example Org", is_active=True)
    db_session.add(other)
    db_session.flush()
    for account_id in (test_user.account_id, test_user.account_id, other.id):
        record_session(
            db_session, runtime_session(db_session, account_id), _calls(count=2)
        )
    owners = [row.account_id for row in db_session.query(Context)]
    assert sorted(map(str, owners)) == sorted(
        [str(test_user.account_id)] * 2 + [str(other.id)] * 2
    )


def test_payload_without_a_usage_id_stays_on_the_row(
    db_session: Session, test_user: models.User
) -> None:
    session = runtime_session(db_session, test_user.account_id)
    row = crud_runtime_session_activity.log_model_gateway_call(
        db_session,
        account_id=session.account_id,
        runtime_session_id=session.id,
        status="success",
        metadata={"request": {"messages": []}, "model_alias": "example"},
    )
    assert row.metadata_ == {"request": {"messages": []}, "model_alias": "example"}
    assert not db_session.query(Body).count()


def test_deleting_the_session_or_run_deletes_its_content(
    db_session: Session, test_user: models.User
) -> None:
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    execution = flow_execution(db_session, test_user.account_id)
    _flow_call(db_session, execution, test_user.account_id)
    assert db_session.query(Body).count() == 2
    db_session.execute(
        text("DELETE FROM runtime_session WHERE id = :id"), {"id": session.id}
    )
    assert db_session.query(Body.flow_execution_id).all() == [(execution.id,)]
    db_session.execute(
        text("DELETE FROM flow_execution WHERE id = :id"), {"id": execution.id}
    )
    assert not db_session.query(Body).count()


def _payloads(
    db: Session, rows: list[models.RuntimeSessionActivity], *parts: Any
) -> list[Any]:
    return crud_gateway_call_body.hydrate(
        db, [row.metadata_ for row in rows], parts or ("preview", "body")
    )


def _prompts(payload: Any) -> list[str]:
    return [
        message["text"]
        for message in payload["conversation_preview"]["messages"]
        if message["role"] == "user"
    ]


@pytest.mark.parametrize("prompt", ["Fix it. " * 700, "x" * 5000])
@pytest.mark.parametrize("before", ["nothing", "old rows", "another session"])
def test_a_prompt_is_stored_unless_an_earlier_call_has_it(
    db_session: Session, test_user: models.User, prompt: str, before: str
) -> None:
    """A resumed session, or one that spans the upgrade, keeps its prompt."""
    calls = conversation(4, prompt=prompt)
    session = runtime_session(db_session, test_user.account_id)
    if before == "old rows":
        record_session(db_session, session, calls[:1], legacy=True)
    elif before == "another session":
        other = runtime_session(db_session, test_user.account_id)
        record_session(db_session, other, calls[:1])

    rows = record_session(db_session, session, calls[1:])

    for payload in _payloads(db_session, rows):
        assert _prompts(payload) == [prompt.strip()]
        assert "earlier_prompt" not in payload
    for payload in _payloads(db_session, rows, "preview"):
        (shown,) = _prompts(payload)
        assert shown.startswith(prompt[:500]) and len(shown) <= 2000
    bodies = [db_session.get(Body, (_usage_id(r), _month(r))) for r in rows]
    assert [("earlier_prompt" in b.body, b.prompt_id) for b in bodies] == [
        (True, None),
        (False, bodies[0].id),
        (False, bodies[0].id),
    ]


def _usage_id(row: models.RuntimeSessionActivity) -> Any:
    return uuid.UUID(row.metadata_["body_ref"]["api_usage_id"])


def _month(row: models.RuntimeSessionActivity) -> date:
    return date.fromisoformat(row.metadata_["body_ref"]["expires_month"])


def test_excerpt_remains_when_the_prompt_expired(
    db_session: Session, test_user: models.User
) -> None:
    session = runtime_session(db_session, test_user.account_id)
    rows = record_session(db_session, session, conversation(2))
    db_session.query(Body).filter_by(id=_usage_id(rows[0])).delete()
    payload = _payloads(db_session, rows[1:])[0]
    assert not _prompts(payload)
    metadata = payload["conversation_preview"]["metadata"]
    assert metadata["last_user_excerpt"].startswith("Fix the login page.")


# -- the rewriters ----------------------------------------------------------


def test_redaction_of_stored_rows(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timeline store covers the content its rows point at, except on hold."""
    email = "jane.doe@example.com"
    config = SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "redact-email",
                    "on": ["tool.args", "tool.result"],
                    "types": ["email"],
                    "action": "redact",
                }
            ]
        }
    )
    account_id = test_user.account_id
    session = runtime_session(db_session, account_id)
    record_session(db_session, session, _calls(email))
    held = runtime_session(db_session, account_id, held=True)
    record_session(db_session, held, _calls("other@example.com"))
    body = db_session.query(Body).filter_by(runtime_session_id=session.id).one()
    before = (body.content_bytes, body.tools_context_id)
    db_session.commit()

    options = dict(account_id=account_id, stores=[STORE_ACTIVITY], config=config)
    dry = apply_to_stored_rows(db_session, **options)
    assert dry.stores[STORE_ACTIVITY].changed == 1
    assert email in _stored_text(db_session)

    report = apply_to_stored_rows(db_session, dry_run=False, **options)

    assert report.complete, report.error
    assert report.stores[STORE_ACTIVITY].changed == 1
    assert report.stores[STORE_ACTIVITY].skipped_legal_hold == 1
    stored = _stored_text(db_session)
    # Not even the half that the preview had cut.
    assert "jane" not in stored
    assert "other@example.com" in stored
    db_session.refresh(body)
    assert body.content_bytes == json_bytes(body.body) + json_bytes(body.preview)
    assert body.content_bytes != before[0] and body.tools_context_id == before[1]
    # The rewritten value is not what any later call sends.
    assert db_session.get(Context, body.tools_context_id).sha256 is None
    again = apply_to_stored_rows(db_session, dry_run=False, **options)
    assert again.stores[STORE_ACTIVITY].changed == 0


@pytest.mark.parametrize("held_by", ["session", "execution"])
def test_context_shared_with_a_held_call(
    db_session: Session, test_user: models.User, held_by: str
) -> None:
    """The held call keeps the original; every other call reads a redacted copy."""
    email = "jane.doe@example.com"
    config = SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "redact-email",
                    "on": ["tool.args"],
                    "types": ["email"],
                    "action": "redact",
                }
            ]
        }
    )
    account_id = test_user.account_id
    held = runtime_session(db_session, account_id, held=held_by == "session")
    (held_row,) = record_session(db_session, held, _calls(email))
    if held_by == "execution":
        execution = flow_execution(db_session, account_id)
        execution.legal_hold = True
        held_row.flow_execution_id = execution.id
    others = []
    for _ in range(3):
        session = runtime_session(db_session, account_id)
        others += record_session(db_session, session, _calls(email))
    assert db_session.query(Context).count() == 2
    db_session.commit()

    def full(row: models.RuntimeSessionActivity) -> dict[str, Any]:
        return crud_gateway_call_body.load_gateway_call(
            db_session, _usage_id(row), account_id=account_id
        )

    original = full(held_row)
    options = dict(
        account_id=account_id, stores=[STORE_ACTIVITY], config=config, batch_size=1
    )
    dry = apply_to_stored_rows(db_session, **options)
    assert dry.stores[STORE_ACTIVITY].changed == 3
    assert db_session.query(Context).count() == 2

    report = apply_to_stored_rows(db_session, dry_run=False, **options)

    assert report.complete, report.error
    assert report.stores[STORE_ACTIVITY].changed == 3
    assert report.stores[STORE_ACTIVITY].skipped_legal_hold == 1
    db_session.expire_all()
    assert email in str(original["request"]["system"])
    assert email in str(original["request"]["tools"])
    assert full(held_row) == original
    for row in others:
        payload = full(row)
        assert "Follow the rules." in str(payload["request"]["system"])
        assert payload["request"]["tools"]
        assert "jane" not in json.dumps(payload)
    # One copy of each for all of them, in different batches.
    assert db_session.query(Context).count() == 4
    again = apply_to_stored_rows(db_session, dry_run=False, **options)
    assert again.stores[STORE_ACTIVITY].changed == 0
    assert db_session.query(Context).count() == 4


def test_credential_maintenance(db_session: Session, test_user: models.User) -> None:
    token = "flow_" + "c" * 43
    execution = flow_execution(db_session, test_user.account_id)
    session = runtime_session(db_session, test_user.account_id)
    session.session_source_type = "flow_execution"
    session.session_source_id = str(execution.id)
    _flow_call(db_session, execution, test_user.account_id, token)
    record_session(db_session, session, _calls(token))
    db_session.add(
        models.ApiKey(
            account_id=test_user.account_id,
            name="Example runtime",
            key_hash=hashlib.sha256(token.encode()).hexdigest(),
            scopes=["mcp:read"],
            is_active=False,
            context_data={"flow_execution_id": str(execution.id)},
        )
    )
    db_session.flush()
    options = dict(account_id=test_user.account_id, execution_ids=[execution.id])

    dry = redact_stored_execution_credentials(db_session, **options)
    assert dry["gateway_call_body_rows_changed"] == 2
    assert dry["gateway_request_context_rows_changed"] == 2
    assert token in _stored_text(db_session)

    redact_stored_execution_credentials(db_session, **options, apply=True)

    stored = _stored_text(db_session)
    assert "flow_c" not in stored and "[REDACTED]" in stored


def test_owner_cleanup(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    account = db_session.get(models.Account, test_user.account_id)
    account.primary_user_id = test_user.id
    test_user._auth_session_digest = "login"
    execution = flow_execution(db_session, account.id)
    execution.end_time = datetime.now(UTC).replace(tzinfo=None)
    _flow_call(db_session, execution, account.id, "private payload")
    other = flow_execution(db_session, account.id)
    _flow_call(db_session, other, account.id, "another payload")
    db_session.commit()
    url = f"/api/v1/flows/executions/{execution.id}/cleanup"

    preview = client.post(url, json={}).json()
    assert preview["counts"]["gateway_bodies"] == 1
    assert "private payload" in _stored_text(db_session)
    applied = client.post(url, json={"confirmation": preview["confirmation"]})

    assert applied.status_code == 200, applied.text
    stored = _stored_text(db_session)
    assert "private payload" not in stored
    assert "another payload" in stored
    assert db_session.query(Body.flow_execution_id).all() == [(other.id,)]


def test_retention_purge_of_run_logs(
    db_session: Session, test_user: models.User
) -> None:
    account = db_session.get(models.Account, test_user.account_id)
    kept = flow_execution(db_session, account.id, held=True)
    gone = flow_execution(db_session, account.id)
    for execution in (kept, gone):
        _flow_call(db_session, execution, account.id)

    result = purge_class(
        db_session,
        account=account,
        record_class=SWEEP_EXECUTION_LOGS,
        now=datetime.now(UTC) + timedelta(days=4000),
        batch_size=100,
        max_batches=5,
        dry_run=False,
    )

    assert result.deleted == 1 and result.derived_deleted == 1
    assert db_session.query(Body.flow_execution_id).all() == [(kept.id,)]


# -- hourly maintenance -----------------------------------------------------


@pytest.mark.parametrize("offset", [0, 970])
def test_credential_in_a_shared_prompt_leaves_the_preview(
    db_session: Session, test_user: models.User, offset: int
) -> None:
    """The preview is derived again after the shared context was masked."""
    token = "flow_" + "c" * 43
    execution = flow_execution(db_session, test_user.account_id)
    request, response = conversation(1)[0]
    request = {
        "model": "example",
        "system": "s" * offset + f" {token} " + "t" * 6000,
        "messages": [{"role": "user", "content": "Go."}],
    }
    usage = usage_row(db_session, test_user.account_id, flow_execution_id=execution.id)
    crud_flow_execution_log.append_log(
        db_session,
        str(execution.id),
        {
            "type": "model_gateway_call",
            "payload": gateway_payload(usage.id, request, response),
        },
    )
    assert "flow_c" in str(db_session.query(Body).one().preview)
    execution.credential_fingerprints = inventory.issued_fingerprints(
        {token}, protected=inventory.protection_enabled(db_session)
    )
    db_session.flush()

    redact_stored_execution_credentials(
        db_session,
        account_id=test_user.account_id,
        execution_ids=[execution.id],
        apply=True,
    )
    assert "flow_c" not in _stored_text(db_session)


def test_redaction_reaches_previews_in_later_batches(
    db_session: Session, test_user: models.User
) -> None:
    """Sessions share a prompt whose value the preview cuts in half."""
    config = SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "redact-email",
                    "on": ["tool.args"],
                    "types": ["email"],
                    "action": "redact",
                }
            ]
        }
    )
    request, response = conversation(1)[0]
    request = {
        "model": "example",
        "system": "s" * 970 + " jane.doe@example.com " + "t" * 6000,
        "messages": [{"role": "user", "content": "Go."}],
    }
    for _ in range(3):
        session = runtime_session(db_session, test_user.account_id)
        record_session(db_session, session, [(request, response)])
    assert "jane" in str(db_session.query(Body).first().preview)
    assert "jane.doe@example.com" not in str(db_session.query(Body).first().preview)
    db_session.commit()
    options = dict(
        account_id=test_user.account_id,
        stores=[STORE_ACTIVITY],
        config=config,
        dry_run=False,
        batch_size=1,
    )
    report = apply_to_stored_rows(db_session, **options)
    assert report.stores[STORE_ACTIVITY].changed == 3
    assert "jane" not in _stored_text(db_session)
    again = apply_to_stored_rows(db_session, **options)
    assert again.stores[STORE_ACTIVITY].changed == 0


def test_expired_month_is_dropped(
    db_session: Session, test_user: models.User, window: dict[str, Any]
) -> None:
    """Held content stays, the rest goes with its partition and is audited."""
    account_id = test_user.account_id
    session = runtime_session(db_session, account_id)
    (row,) = record_session(db_session, session, _calls("expiring"))
    held = runtime_session(db_session, account_id, held=True)
    (held_row,) = record_session(db_session, held, _calls("on hold"))
    month = db_session.query(Body).filter_by(runtime_session_id=held.id).one()
    month = month.expires_month
    assert month in crud_gateway_call_body.partition_months(db_session)
    assert not _maintain(db_session, now=datetime.now(UTC)).expired_calls
    assert not _maintain(db_session, retention=False).partitions_dropped
    assert _maintain(db_session, dry_run=True).expired_calls == 2

    result = _maintain(db_session)

    assert result.expired_calls == 1 and result.kept_calls >= 1
    assert result.partitions_dropped >= 1 and not result.partitions_postponed
    assert month not in crud_gateway_call_body.partition_months(db_session)
    (left,) = db_session.query(Body).all()
    assert (left.runtime_session_id, left.expires_month) == (held.id, KEEP_MONTH)
    audit = (
        db_session.query(models.AuditLog)
        .filter_by(account_id=account_id, action="gateway_content_expired")
        .one()
    )
    assert audit.details == {"calls": 1, "retention_ended": f"{month:%Y-%m}"}
    # Facts survive, and readers can tell that content was removed.
    payload = crud_runtime_session_activity.get_model_gateway_call_for_session(
        db_session,
        account_id=account_id,
        runtime_session_id=session.id,
        activity_id=row.id,
    ).metadata_
    assert payload["total_tokens"] == 1050
    assert payload["body_compaction"]["bodies_stripped"] is True
    assert "request" not in payload
    held_payload = crud_runtime_session_activity.get_model_gateway_call_for_session(
        db_session,
        account_id=account_id,
        runtime_session_id=held.id,
        activity_id=held_row.id,
    ).metadata_
    assert "on hold" in str(held_payload["request"])


def test_released_hold_expires_later(
    db_session: Session, test_user: models.User
) -> None:
    held = runtime_session(db_session, test_user.account_id, held=True)
    record_session(db_session, held, _calls())
    _maintain(db_session)
    assert db_session.query(Body).one().expires_month == KEEP_MONTH
    held.legal_hold = False
    db_session.flush()

    _maintain(db_session)
    assert db_session.query(Body.expires_month).one() == (storage.month_of(LATER),)
    _maintain(db_session, now=LATER + timedelta(days=32))
    assert not db_session.query(Body).count()


def test_extended_retention_moves_rows_on(
    db_session: Session, test_user: models.User, window: dict[str, Any]
) -> None:
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    window["days"] = 365
    assert _maintain(db_session).kept_calls == 1
    occurred = db_session.query(Body.occurred_at).scalar()
    expected = storage.month_of(occurred + timedelta(days=365))
    assert db_session.query(Body.expires_month).scalar() == expected
    window["days"] = None
    result = _maintain(db_session, now=LATER + timedelta(days=400))
    assert result.kept_calls == 1 and not result.expired_calls
    assert db_session.query(Body.expires_month).scalar() == KEEP_MONTH


def test_hold_placed_during_the_pass_wins(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check under the account lock finds what the first look missed."""
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    real = crud_gateway_call_body.keep_unexpired

    def then_hold(db: Session, **options: Any) -> int:
        moved = real(db, **options)
        session.legal_hold = True
        db.flush()
        return moved

    monkeypatch.setattr(crud_gateway_call_body, "keep_unexpired", then_hold)
    result = _maintain(db_session)
    assert result.expired_calls == 0 and result.partitions_postponed >= 1
    assert db_session.query(Body).count() == 1


def test_kept_rows_move_in_batches_and_calls_are_not_held_up(
    db_session: Session, test_user: models.User, window: dict[str, Any]
) -> None:
    kept = runtime_session(db_session, test_user.account_id, held=True)
    record_session(db_session, kept, conversation(5))
    gone = runtime_session(db_session, test_user.account_id)
    record_session(db_session, gone, conversation(1))
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, sql: str, *_rest: Any) -> None:
        statements.append(sql)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        result = _maintain(db_session, batch_size=2)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert (result.kept_calls, result.expired_calls) == (5, 1)
    moves = [sql for sql in statements if sql.startswith("UPDATE gateway_call_body")]
    assert len(moves) >= 3 and all("LIMIT" in sql for sql in moves)
    # An insert that refers to the account does not wait for this lock.
    locks = [sql for sql in statements if "FROM account" in sql and "FOR " in sql]
    assert locks and all("FOR NO KEY UPDATE" in sql for sql in locks)


def test_busy_tables_postpone_the_pass(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    db_session.commit()

    def locked(*_args: Any, **_options: Any) -> None:
        raise OperationalError("TRUNCATE", {}, Exception("lock timeout"))

    monkeypatch.setattr(crud_gateway_call_body, "empty_month", locked)
    result = _maintain(db_session)
    assert result.expired_calls == 0 and result.partitions_postponed >= 1
    assert db_session.query(Body).count() == 1


def test_unlimited_history_is_never_in_a_month(
    db_session: Session, test_user: models.User, window: dict[str, Any]
) -> None:
    window["days"] = None
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    assert db_session.query(Body.expires_month).scalar() == KEEP_MONTH
    assert not _maintain(db_session).expired_calls
    # The setting became finite: the rows get a month after all.
    window["days"] = WINDOW
    _maintain(db_session)
    assert db_session.query(Body.expires_month).scalar() == storage.month_of(LATER)


def test_new_partition_takes_over_waiting_rows(
    db_session: Session, test_user: models.User
) -> None:
    """A row for a month without a partition is stored, and moved later."""
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    horizon = max(crud_gateway_call_body.partition_months(db_session))
    month = storage.add_months(horizon, 1)
    db_session.query(Body).update(
        {Body.expires_month: month}, synchronize_session=False
    )

    def table() -> str:
        return db_session.execute(
            text("SELECT tableoid::regclass::text FROM gateway_call_body")
        ).scalar_one()

    assert table() == "gateway_call_body_other"
    then = datetime(month.year, month.month, 1, tzinfo=UTC)
    added = crud_gateway_call_body.add_partitions(
        db_session, now=then - timedelta(days=700)
    )
    assert month in added
    assert table() == f"gateway_call_body_{month:%Y%m}"
    assert not crud_gateway_call_body.add_partitions(
        db_session, now=then - timedelta(days=700)
    )


def test_unused_context_is_pruned(db_session: Session, test_user: models.User) -> None:
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls("one"))
    other = runtime_session(db_session, test_user.account_id)
    record_session(db_session, other, _calls("two"))
    db_session.execute(
        text("DELETE FROM runtime_session WHERE id = :id"), {"id": session.id}
    )
    prune = crud_gateway_call_body.prune_contexts
    # A call that is being stored may be about to refer to it.
    assert prune(db_session) == 0
    assert prune(db_session, now=datetime.now(UTC) + timedelta(days=8)) == 2
    assert "two" in str([row.body for row in db_session.query(Context)])


def test_strip_pass_leaves_new_calls_to_their_partition(
    db_session: Session, test_user: models.User
) -> None:
    session = runtime_session(db_session, test_user.account_id)
    record_session(db_session, session, _calls())
    record_session(db_session, session, _calls(), legacy=True)
    result = maintenance.strip_expired_bodies(
        db_session, batch_size=10, max_batches=10, now=LATER
    )
    assert result.stripped_rows == 1
    assert db_session.query(Body).count() == 1


@pytest.mark.parametrize(
    ("month", "count", "expected"),
    [
        (date(2027, 1, 1), 0, date(2027, 1, 1)),
        (date(2027, 12, 1), 1, date(2028, 1, 1)),
        (date(2027, 3, 1), 25, date(2029, 4, 1)),
    ],
)
def test_add_months(month: date, count: int, expected: date) -> None:
    assert storage.add_months(month, count) == expected
