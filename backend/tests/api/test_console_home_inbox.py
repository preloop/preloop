"""Home reads rows, notices and counts of the Inbox with one evaluation."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_inbox as api
from preloop.models import models
from preloop.models.crud import console_inbox as crud
from preloop.plugins import account_hooks
from preloop.services import worker_inbox
from tests.api.console_inbox_support import EVERYTHING, request, workflow
from tests.api.test_console_inbox_workers import add, key, parent  # noqa: F401

HOME = "/api/v1/console/inbox/home"
INBOX = "/api/v1/console/inbox"
COUNT = "/api/v1/console/inbox/count"


@pytest.fixture
def queue(db_session: Session, test_user: models.User) -> list[models.FlowExecution]:
    """Twelve held calls, one of them for somebody else, and two failing flows."""
    mine = workflow(db_session, test_user, users=[test_user.id])
    for minutes in range(12):
        request(
            db_session, test_user, mine, requested_ago=timedelta(minutes=minutes + 1)
        )
    request(db_session, test_user, workflow(db_session, test_user, users=[uuid4()]))
    runs = []
    for name in ("Nightly report", "Invoice check"):
        flow = models.Flow(
            account_id=test_user.account_id,
            name=f"{name} {uuid4().hex[:6]}",
            prompt_template="Report",
            agent_config={},
        )
        db_session.add(flow)
        db_session.flush()
        run = models.FlowExecution(
            flow_id=flow.id,
            status="FAILED",
            failure_category="agent_error",
            start_time=datetime.now(UTC) - timedelta(hours=2),
        )
        db_session.add(run)
        runs.append(run)
    db_session.flush()
    return runs


def home(db: Session, user: models.User, **values: Any) -> crud.HomeInbox:
    """Read Home's part of the queue with the endpoint's own arguments."""
    fields: dict[str, Any] = {
        "since": None,
        "cursor_scope": "",
        "period": "30d",
        "limit": 10,
        "behind_limit": 50,
        **values,
    }
    return crud.read_home(db, user, fields.pop("access", EVERYTHING), **fields)


@pytest.mark.usefixtures("queue")
def test_home_agrees_with_the_inbox(client: TestClient) -> None:
    """Rows, failures, budgets and counts are those of the Inbox page."""
    answer = client.get(HOME)
    assert answer.status_code == 200
    assert answer.headers["Cache-Control"] == "private, no-store"
    body = answer.json()
    assert body["failed"] == []
    first = client.get(INBOX, params={"limit": 10}).json()
    assert len(body["page"]["items"]) == 10
    assert body["page"] == first
    assert body["counts"] == client.get(COUNT).json()
    assert len(body["behind"]["failures"]) == 2
    for kind in ("limits", "failures"):
        alone = client.get(INBOX, params={"kind": kind, "limit": 50}).json()
        assert body["behind"][kind] == alone["items"]
    # The cursor goes on in the Inbox, with nothing twice and nothing left out.
    rest = client.get(
        INBOX, params={"cursor": body["page"]["next_cursor"], "limit": 50}
    ).json()
    whole = client.get(INBOX, params={"limit": 50}).json()["items"]
    assert body["page"]["items"] + rest["items"] == whole


@pytest.mark.usefixtures("queue")
def test_home_agrees_with_the_inbox_on_workers(
    client: TestClient,
    add: Callable[..., Any],  # noqa: F811
) -> None:
    """A worker's question and failure show as on the Inbox page."""
    asks, _ = add("needs_owner")
    failed, _ = add("failed")
    body = client.get(HOME).json()
    assert body["failed"] == []
    assert body["page"] == client.get(INBOX, params={"limit": 10}).json()
    assert body["counts"] == client.get(COUNT).json()
    alone = client.get(INBOX, params={"kind": "failures", "limit": 50}).json()
    assert body["behind"]["failures"] == alone["items"]
    # Twelve calls come first, so Home learns of the failure here.
    assert key(failed) in [row["id"] for row in body["behind"]["failures"]]
    assert key(asks) not in [row["id"] for row in body["behind"]["failures"]]


@pytest.mark.usefixtures("queue")
def test_notices_are_evaluated_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One request, one evaluation of notices, waiting workers and rights."""
    calls: list[str] = []
    for module, name in (
        (crud, "_grouped"),
        (worker_inbox, "waiting_entries"),
        (api, "inbox_access"),
    ):
        real = getattr(module, name)

        def counted(*args: Any, _real: Any = real, _name: str = name, **kw: Any) -> Any:
            calls.append(_name)
            return _real(*args, **kw)

        monkeypatch.setattr(module, name, counted)
    assert client.get(HOME).status_code == 200
    once = ["_grouped", "inbox_access", "waiting_entries"]
    assert sorted(calls) == once
    # Nothing is kept for the next request.
    assert client.get(HOME).status_code == 200
    assert sorted(calls) == sorted(once * 2)


@pytest.mark.usefixtures("queue")
def test_a_person_gets_the_parts_they_may_see(
    db_session: Session, test_user: models.User
) -> None:
    """Without one right the other parts stay, and the counts leave it out."""
    no_flows = home(db_session, test_user, access=replace(EVERYTHING, view_flows=False))
    assert no_flows.items is not None and len(no_flows.items) == 10
    assert no_flows.behind is not None and no_flows.behind["failures"] == []
    assert no_flows.counts is not None
    assert no_flows.counts["by_kind"]["failures"] == 0
    nothing = home(db_session, test_user, access=crud.InboxAccess())
    assert nothing.items == [] and nothing.failed == []
    assert nothing.counts is not None and nothing.counts["waiting"] == 0


@pytest.mark.usefixtures("queue")
@pytest.mark.parametrize(
    ("refused", "kind"), [("view_flows", "failures"), ("view_approvals", None)]
)
def test_the_account_authorizer_is_asked_for_each_part(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    refused: str,
    kind: str | None,
) -> None:
    """An account rule closes a part although the role allows it."""
    before = client.get(HOME).json()
    asked: set[str] = set()

    def authorizer(
        context: Any, action: str, resource: Any = None
    ) -> account_hooks.Decision:
        asked.add(action)
        if action == refused:
            return account_hooks.Decision("deny", reason="Refused by the account")
        return account_hooks.ALLOW

    monkeypatch.setattr(api, "authorize", authorizer)
    after = client.get(HOME)
    assert after.status_code == 200
    body = after.json()
    assert {"view_approvals", "view_flows", "view_cost", "view_policies"} <= asked
    assert body["failed"] == []
    if kind:
        assert before["behind"][kind] and body["behind"][kind] == []
        assert body["counts"]["by_kind"][kind] == 0
        assert len(body["page"]["items"]) == 10
    assert body["page"] == client.get(INBOX, params={"limit": 10}).json()
    assert body["counts"] == client.get(COUNT).json()


@pytest.mark.usefixtures("queue")
@pytest.mark.parametrize(
    ("broken", "failed"),
    [
        ("read_page", ["items"]),
        ("read_counts", ["counts"]),
        ("_grouped", ["notices", "counts"]),
        ("_workers", ["workers", "counts"]),
    ],
)
def test_a_failing_part_leaves_the_others(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    failed: list[str],
) -> None:
    """A database error in one part does not spoil the reads after it."""

    def fail(db: Session, *_: Any, **__: Any) -> None:
        db.execute(text("select 1 / 0"))

    monkeypatch.setattr(crud, broken, fail)
    result = home(db_session, test_user)
    assert result.failed == failed
    assert (result.items is None) == ("items" in failed)
    assert (result.counts is None) == ("counts" in failed)
    assert (result.behind is None) == ("notices" in failed)
    if result.items is not None:
        assert len(result.items) == 10
    if result.counts is not None:
        assert result.counts["by_kind"]["approvals"] == 12


def test_home_requires_a_person(client: TestClient) -> None:
    """The read takes the same sign-in as the Inbox."""
    app: Any = client.app
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.pop(api.get_current_active_user, None)
    try:
        assert client.get(HOME).status_code == client.get(INBOX).status_code == 401
    finally:
        app.dependency_overrides.update(saved)


def test_extension_review_precedes_advisory_failures() -> None:
    """The first Home page must include outstanding reviews before notices."""
    from preloop.models.crud.console_inbox import PRIORITY

    assert PRIORITY["limits"] < PRIORITY["discoveries"] < PRIORITY["failures"]
