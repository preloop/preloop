"""Burst, transport isolation and no-backfill contracts against PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from preloop.models import models
from preloop.models.crud import (
    console_inbox,
    notification_delivery as ledger,
    notification_preferences,
)
from preloop.services import (
    chat_providers,
    inbox_notifications as inbox,
    notification_dispatch as dispatch,
    policy_notice_delivery,
)
from preloop.utils import email
from tests import test_extension_inventory as inventory
from tests.api import console_inbox_support as support
from tests.api.test_console_inbox_actions import failed, used
from tests.api.test_console_rollout_plan import invitation
from tests.permission_helpers import grant_permission
from tests.services import test_notification_dispatch as fixtures

parent = fixtures.parent
add = fixtures.add
fixture_db = fixtures.fixture_db
bind_receipts_db = fixtures.bind_receipts_db


class Clock:
    """Advance the scheduler without sleeping through a day."""

    combine = datetime.combine
    min = datetime.min
    max = datetime.max
    now_utc = datetime.now(UTC).replace(tzinfo=None, hour=10, minute=0)

    @classmethod
    def utcnow(cls) -> datetime:
        """Return the scheduler clock."""
        return cls.now_utc


@pytest.fixture
def local(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    """Replace network boundaries, using independent real database sessions."""
    f = fixture_db
    monkeypatch.setattr(Clock, "now_utc", Clock.now_utc)
    for module in (inbox, ledger, dispatch):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(inbox, "get_session_factory", lambda: sessionmaker(f.engine))
    f.chat = AsyncMock(return_value="sent")
    f.mail = Mock(return_value=True)
    f.push = Mock(return_value=1)
    monkeypatch.setattr(chat_providers, "send_private_reply", f.chat)
    monkeypatch.setattr(email, "send_email", f.mail)
    monkeypatch.setattr(policy_notice_delivery, "send_push_to_owners", f.push)
    monkeypatch.setattr(inbox.httpx, "AsyncClient", MagicMock())
    return f


def route_all() -> None:
    """Drain committed events including any due summaries."""
    while inbox.route():
        pass


def drain(f: SimpleNamespace) -> None:
    """Run the same leased sends and outcome handling as the worker."""
    route_all()
    while attempt := ledger.claim(f.db, Clock.utcnow()):
        result = inbox.send(attempt, "https://example.com")
        ledger.finish(f.db, attempt, *dispatch.outcome(result), Clock.utcnow())


def test_extension_scan_and_same_day_updates(local: SimpleNamespace) -> None:
    """One message per reviewer and channel, with a second day's live changes."""
    f = local
    f.connection.provider = "mattermost"
    f.identity.approval_notifications = True
    second = support.person(f.db, f.user, "Jane Doe")
    second.is_active = True
    f.db.add(
        models.ChatIdentity(
            account_id=f.account.id,
            connection_id=f.connection.id,
            user_id=second.id,
            external_user_id="second",
            approval_notifications=True,
        )
    )
    f.db.add(
        models.AgentApproval(
            account_id=f.account.id, agent_kind="claude_code", approval_state="approved"
        )
    )
    for user in (f.user, second):
        grant_permission(f.db, user, "manage_agents")
        notification_preferences.create(
            f.db,
            user.id,
            enable_mobile_push=True,
            enable_email=True,
            stagger_email=False,
            mobile_device_tokens=[{"platform": "ios", "token": "fake"}],
        )
    before = inventory.NOW - timedelta(minutes=5)
    inventory.store(f.db, f.account.id, inventory.report([], at=before), now=before)
    extensions = [
        inventory.extension(id=f"example-{i}", content_hash="sha256:" + "a" * 64)
        for i in range(111)
    ]
    items = [f"discovery:claude_code:plugin:example-{i}" for i in range(111)]
    for revision in range(2):
        at = inventory.NOW + timedelta(minutes=revision)
        if revision:
            for ext in extensions[:40]:
                ext["content_hash"] = "sha256:" + "b" * 64
        inventory.store(f.db, f.account.id, inventory.report(extensions, at=at), now=at)
        f.db.commit()
        # A long scan may still have committed, unrouted items at the cutoff.
        assert inbox.route()
        assert inbox.route()
        Clock.now_utc += timedelta(minutes=2)
        drain(f)
        assert (f.mail.call_count, f.push.call_count, f.chat.await_count) == (2, 2, 2)
        for user in (f.user, second):
            receipts = ledger.receipts(f.db, f.account.id, user.id, items)
            assert set(receipts) == set(items)
            for i, item in enumerate(items):
                expected = "pending" if revision and i < 40 else "sent"
                assert {
                    r["channel"]
                    for r in receipts[item]
                    if r["state"] == expected and r["reason"] == "summary"
                } == {"email", "mobile_push", "mattermost"}
    rows = support.page(f.db, f.user, kind="discoveries", limit=200)
    assert set(items) <= {row["id"] for row in rows}
    assert {call.args[0] for call in f.mail.call_args_list} == {
        f.user.email,
        second.email,
    }
    assert {call.args[1] for call in f.chat.await_args_list} == {
        "external-test",
        "second",
    }
    for call in f.chat.await_args_list:
        assert "We found 111 plugins on computer aaaaaaaa" in call.args[2]
        assert "Nothing is blocked" in call.args[2]
        assert "[Review in Preloop]" in call.args[2]
        assert "/console/inbox?kind=discoveries" in call.args[2]
    Clock.now_utc += timedelta(days=1)
    drain(f)
    assert (f.mail.call_count, f.push.call_count, f.chat.await_count) == (4, 4, 4)
    assert "40 plugins" in f.mail.call_args.args[1]
    assert "Nothing is blocked" in f.mail.call_args.args[2]
    assert ">Review in Preloop</a>" in f.mail.call_args.kwargs["body_html"]
    assert f.mail.call_args.args[1] == f.push.call_args.kwargs["title"]
    assert "Nothing is blocked" in f.push.call_args.kwargs["body"]
    Clock.now_utc += timedelta(days=1)
    drain(f)
    assert f.mail.call_count == 4


@pytest.mark.asyncio
async def test_due_push_bypasses_50_slow_emails(
    local: SimpleNamespace, approval_db_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even a completely stalled mail transport cannot stall the push lane."""
    f = local
    for i in range(50):
        ledger.schedule(
            f.db,
            f.account.id,
            f.user.id,
            f"approval:{uuid4()}",
            "approval",
            "email",
            Clock.utcnow() - timedelta(seconds=i + 1),
        )
    ledger.schedule(
        f.db,
        f.account.id,
        f.user.id,
        f"approval:{uuid4()}",
        "approval",
        "mobile_push",
        Clock.utcnow(),
    )
    f.db.commit()
    pushed, mailing = asyncio.Event(), asyncio.Event()

    async def transport(
        service: Any, attempt: models.NotificationDelivery
    ) -> dict[str, int]:
        """Simulate a server that has accepted a connection but never replies."""
        if attempt.channel == "email":
            mailing.set()
            await asyncio.Event().wait()
        pushed.set()
        return {"sent": 1}

    monkeypatch.setattr(dispatch, "perform", transport)
    start = monotonic()
    worker = asyncio.create_task(dispatch.recover())
    try:
        async with asyncio.timeout(5):
            await mailing.wait()
            await pushed.wait()
        print(f"Push started after {monotonic() - start:.3f}s")
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


def test_first_hour_open_inbox_without_events(
    db_session: Session,
    test_user: models.User,
    add: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Migration starts with no work despite open rows in every Inbox category."""
    db, user = db_session, test_user
    add("needs_owner")
    other = support.person(db, user, "Jane Doe")
    flow = support.workflow(db, user)
    support.request(db, user, flow, expires_in=timedelta(days=1))
    support.request(
        db,
        user,
        flow,
        item_kind="question",
        summary="Which region?",
        expires_in=timedelta(days=1),
    )
    failed(db, user)
    used(db, user, estimated_cost=None, cost_source=None)
    db.add(
        models.ServerRequest(
            account_id=user.account_id,
            requester_id=other.id,
            server_key="example",
            name="Example",
            reason="Review",
        )
    )
    db.add(
        models.ConsoleOutcome(
            account_id=user.account_id, choice="team", chosen_at=datetime.now(UTC)
        )
    )
    invite = invitation(db, user, days=-1)
    db.add(
        models.ConsolePlanStep(
            account_id=user.account_id,
            step_key="agents",
            assigned_by_id=user.id,
            invitation_id=invite.id,
        )
    )
    db.add(
        models.ConsolePlanStep(
            account_id=user.account_id,
            step_key="presets",
            assigned_by_id=other.id,
            owner_id=user.id,
        )
    )
    earlier = inventory.NOW - timedelta(minutes=1)
    inventory.store(db, user.account_id, inventory.report([], at=earlier), now=earlier)
    inventory.store(db, user.account_id, inventory.report())
    db.flush()
    access = replace(
        support.EVERYTHING,
        connect_servers=True,
        view_agents=True,
        view_sessions=True,
        answer_workers=True,
    )
    rows = support.page(db, user, access=access, limit=50)
    assert {row["kind"] for row in rows} == set(console_inbox.KINDS)

    # Shadow the queue tables only. The migration sees all the real source rows
    # through the original search path, exactly as it would on the old schema.
    connection = db.connection()
    connection.execute(text("CREATE SCHEMA notification_upgrade"))
    connection.execute(text("SET LOCAL search_path TO notification_upgrade, public"))
    migration = import_module(
        "preloop.models.alembic.versions.20270319_notification_delivery"
    )
    with Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
    factory = sessionmaker(connection, join_transaction_mode="create_savepoint")
    monkeypatch.setattr(inbox, "get_session_factory", lambda: factory)
    monkeypatch.setattr(inbox, "datetime", Clock)
    monkeypatch.setattr(ledger, "datetime", Clock)
    monkeypatch.setattr(Clock, "now_utc", support.utcnow())
    for minute in (0, 1, 59):
        Clock.now_utc += timedelta(minutes=minute)
        assert not inbox.route()
        with factory() as worker:
            assert ledger.claim(worker, Clock.utcnow()) is None
            assert not worker.query(models.NotificationDelivery).first()
            assert not worker.query(models.NotificationEvent).first()
            assert not worker.query(models.NotificationSummary).first()


def test_grouping_policy_is_explicit() -> None:
    """Every actionable Inbox publisher chooses immediate or summary delivery."""
    immediate = {"access", "connection", "sign_in", "worker_question"}
    grouped = {
        "review",
        "agent_review",
        "pricing",
        "report_review",
        "step",
        "assignment",
        "handoff",
        "governor",
        "pickup",
        "worker_pickup",
    }
    plugins = {kind for kind, spec in inbox.SUMMARIES.items() if spec.can_act}
    assert set(inbox.TITLES) - plugins == grouped | immediate
    assert set(inbox.SUMMARIES) - plugins == grouped


def test_plugin_summary_rechecks_each_item_and_retries_once(
    local: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A closed member of a group never inherits another item's success."""
    f = local
    kind = "example_finding"
    for module, name in ((inbox, "TITLES"), (inbox, "SUMMARIES"), (dispatch, "KINDS")):
        monkeypatch.setattr(module, name, getattr(module, name).copy())
    open_items = {"example:one", "example:two", "example:three"}
    items = sorted(open_items)
    inbox.register_category(
        kind,
        title="A finding needs review",
        plural="{count} findings need review",
        inbox_kind="failures",
        can_act=lambda db, user, item, phase: item in open_items,
    )
    for item in items:
        ledger.publish(f.db, f.account.id, item, kind)
    f.db.commit()
    route_all()
    assert ledger.claim(f.db, Clock.utcnow()) is None
    open_items.remove(items[0])
    Clock.now_utc += timedelta(seconds=31)

    def claim(_: int) -> models.NotificationDelivery | None:
        """Race two routers and transport consumers against the same deadline."""
        route_all()
        with Session(f.engine) as replica:
            return ledger.claim(replica, Clock.utcnow())

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(claim, range(2)))
    (attempt,) = [row for row in attempts if row]
    assert ledger.claim(f.db, Clock.utcnow()) is None
    f.mail.side_effect = [OSError("refused"), True]
    with pytest.raises(OSError):
        inbox.send(attempt, "https://example.com")
    assert f.mail.call_args.args[1] == "2 findings need review"
    ledger.finish(f.db, attempt, "failed", "provider", Clock.utcnow())
    open_items.remove(items[1])
    Clock.now_utc += timedelta(seconds=4)
    drain(f)
    assert f.mail.call_count == 2
    assert f.mail.call_args.args[1] == "A finding needs review"
    receipts = ledger.receipts(f.db, f.account.id, f.user.id, items)
    assert [
        r["state"] for item in items for r in receipts[item] if r["channel"] == "email"
    ] == ["skipped", "skipped", "sent"]


def test_immediate_requests_bypass_open_categories(
    local: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two revisions per category share only the non-blocking messages."""
    f = local
    monkeypatch.setattr(inbox, "eligible", lambda *args: True)
    immediate = ("worker_question", "sign_in", "access", "connection")
    grouped = ("pricing", "agent_review", "assignment", "step", "handoff")
    for kind in (*immediate, *grouped):
        for i in range(2):
            ledger.publish(f.db, f.account.id, f"example:{kind}:{i}", kind)
    f.db.commit()
    drain(f)
    assert sorted(c.args[1] for c in f.mail.call_args_list) == sorted(
        [inbox.TITLES[kind] for kind in immediate] * 2
    )
    f.mail.reset_mock()
    Clock.now_utc += timedelta(seconds=31)
    drain(f)
    assert sorted(c.args[1] for c in f.mail.call_args_list) == sorted(
        inbox.SUMMARIES[kind].plural.format(count=2) for kind in grouped
    )


def test_first_inventory_one_notice(local: SimpleNamespace) -> None:
    """An agent type and its held extensions share a named destination."""
    from preloop.models.crud import discovery_review
    from tests.test_discovery_rules import save

    f = local
    f.connection.provider = "mattermost"
    f.identity.approval_notifications = True
    for permission in ("view_agents", "manage_agents"):
        grant_permission(f.db, f.user, permission)
    notification_preferences.create(
        f.db,
        f.user.id,
        enable_mobile_push=True,
        enable_email=True,
        stagger_email=False,
        mobile_device_tokens=[{"platform": "ios", "token": "fake"}],
    )
    save(f.db, f.user, mode="refuse")
    inventory.store(
        f.db,
        f.account.id,
        inventory.report(
            [
                inventory.extension(
                    kind="skill", id=name, content_hash="sha256:" + "a" * 64
                )
                for name in ("one", "two")
            ]
        ),
    )
    f.db.add(
        models.DiscoveredAgentCandidate(
            account_id=f.account.id,
            agent_kind="claude_code",
            workstation_fingerprint="a" * 64,
            config_path_hash="b" * 64,
            first_seen_at=Clock.utcnow(),
            last_seen_at=Clock.utcnow(),
            agent_version="1.0",
            hostname="example-laptop",
        )
    )
    discovery_review.reported(f.db, f.account.id, "a" * 64)
    f.db.commit()
    route_all()
    Clock.now_utc += timedelta(minutes=2)
    drain(f)
    assert (f.mail.call_count, f.push.call_count, f.chat.await_count) == (1, 1, 1)
    title = f.mail.call_args.args[1]
    assert "1 agent type, 2 skills on " in title
    assert title == f.push.call_args.kwargs["title"]
    assert "blocks calls" in f.push.call_args.kwargs["body"]
    assert title in f.chat.await_args.args[2]
    assert "[Review in Preloop](" in f.chat.await_args.args[2]
    assert ">Review in Preloop</a>" in f.mail.call_args.kwargs["body_html"]
