"""Public contribution release cases. No provider, repository or email transport."""

import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from preloop.api.endpoints import contribution, contribution_status
from preloop.models.crud import (
    console_inbox,
    console_preference,
    contribution as journal,
    contribution_quota as quota,
    crud_account,
    crud_user,
)
from preloop.services import contribution_publisher as public
from preloop.services.contribution_run import Resources
from preloop.services.contribution_status import Delivery
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests.services.test_agent_injection import Fixture, rig  # noqa: F401

BASE = "/api/v1/contribution"
WORDS = dict(
    title="Send weekly reports to Teams",
    description="Choose Teams.\r\nSend a weekly summary.",
)


class Worker:
    """Receive only a frozen request in the fake public workspace."""

    def __init__(self) -> None:
        self.jobs: list[public.PublicRequest] = []
        self.timeout = False
        self.result = public.RunReceipt(
            "", "ready", (("frontend/src/report.ts", "export const total = 1"),), True
        )

    def start(self, request: public.PublicRequest) -> public.RunReceipt:
        """Simulate a lost response after first funded start."""
        self.jobs.append(request)
        if self.timeout:
            raise TimeoutError
        return self.lookup(request.key)

    def lookup(self, key: str) -> public.RunReceipt:
        """Read an existing job without restarting it."""
        assert any(job.key == key for job in self.jobs)
        return replace(self.result, key=key)


class Forge:
    """A separate bot with an idempotent read-back channel."""

    def __init__(self) -> None:
        self.posts: list[public.Opened] = []
        self.timeout = False

    def open(
        self, request: public.PublicRequest, files: tuple[tuple[str, str], ...]
    ) -> public.Opened:
        """An issue has neither generated files nor a branch."""
        assert bool(files) == (request.kind == "pull")
        receipt = public.Opened(
            request,
            101 + len(self.posts),
            public.FORK if files else None,
            request.branch,
        )
        self.posts.append(receipt)
        if self.timeout:
            raise TimeoutError
        return receipt

    def lookup(self, key: str) -> public.Opened:
        """Use the accepted job key, never a similar title."""
        return next(post for post in self.posts if post.request.key == key)


class Case:
    """Real handlers and PostgreSQL, fake worker and forge."""

    def __init__(self, fx: Fixture) -> None:
        self.fx = fx
        self.client = fx.client
        self.thread = fx.start()
        self.worker = Worker()
        self.forge = Forge()
        self.resources = Resources(
            self.forge, self.worker, 1, "Local runner", None, True, True
        )
        fx.app.state.contribution_funding = lambda *_: self.resources
        fx.app.state.contribution_receipt_key = uuid4().bytes + uuid4().bytes
        for router in (contribution.router, contribution_status.router):
            fx.app.include_router(router, prefix="/api/v1")

    def draft(self, **kwargs: Any) -> dict[str, Any]:
        """Review with synthetic private conversation context."""
        result = self.client.post(
            BASE + "/drafts",
            json=dict(WORDS, conversation_id=str(self.thread.id), **kwargs),
        )
        assert result.status_code == 200, result.text
        return dict(result.json())

    def confirm(self, draft: dict[str, Any], status: int = 200) -> dict[str, Any]:
        """Use the returned revision and no caller-provided fields."""
        result = self.client.post(
            BASE + "/drafts/" + draft["id"] + "/confirm",
            json={"revision": draft["revision"]},
        )
        assert result.status_code == status, result.text
        return dict(result.json())

    def observe(
        self, draft: dict[str, Any], sequence: int, code: int = 200, **facts: Any
    ) -> dict[str, Any]:
        """Sign a cumulative snapshot with an isolated reconciler key."""
        event = Delivery.model_validate(
            dict(
                dict(
                    request_id=draft["id"],
                    revision=draft["revision"],
                    sequence=sequence,
                    number=101,
                    change=101,
                    state="merged",
                ),
                **facts,
            )
        )
        signature = hmac.new(
            self.fx.app.state.contribution_receipt_key,
            b"contribution.v1\0" + event.model_dump_json().encode(),
            hashlib.sha256,
        ).hexdigest()
        result = self.client.post(
            BASE + "/receipts",
            json=event.model_dump(mode="json"),
            headers={"signature": signature},
        )
        assert result.status_code == code, result.text
        return dict(self.client.get(BASE + "/" + draft["id"]).json())

    def inbox(self) -> list[str]:
        """Check the same scoped source the console reads."""
        access = console_inbox.InboxAccess(view_sessions=True, view_flows=True)
        rows, _ = console_inbox.read_page(
            self.fx.db, self.fx.user, access, kind="assignments"
        )
        return [
            r["detail"] for r in rows if r["evidence"].get("source") == "contribution"
        ]


@pytest.fixture
def case(rig: Fixture, monkeypatch: pytest.MonkeyPatch) -> Case:  # noqa: F811
    """Use one disposable account and a single free Cloud run."""
    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    return Case(rig)


def test_confirm_exact_bytes_credit_and_private_fallback(case: Case) -> None:
    """A started job consumes compute. A private implementation needs fresh consent."""
    draft = case.draft()
    assert draft["body"] == WORDS["description"].replace("\r\n", "\n")
    assert draft["funding"]["remaining"] == 1
    assert not case.forge.posts and not case.worker.jobs
    case.worker.result = public.RunReceipt("", "private_code")
    assert case.confirm(draft)["status"] == "private_code"
    assert not case.forge.posts
    assert case.worker.jobs[0].body == draft["body"]
    capped = case.draft()
    assert capped["funding"]["used"] == 1
    case.confirm(capped, 409)
    issue = case.draft(kind="issue", credit=True, private_run=draft["id"])
    assert (
        case.client.put(
            BASE + "/drafts/" + issue["id"],
            json=dict(WORDS, kind="pull", revision=issue["revision"]),
        ).status_code
        == 409
    )
    assert issue["body"] == draft["body"] + "\n\nCredit to " + str(
        case.fx.user.full_name
    )
    assert case.confirm(issue)["url"].endswith("/issues/101")
    assert case.confirm(issue)["number"] == 101
    assert len(case.worker.jobs) == len(case.forge.posts) == 1
    assert case.forge.posts[0].request.body == issue["body"]
    assert case.observe(issue, 1, change=108)["change_url"].endswith("/pull/108")


def test_uncertain_job_and_publication_are_reconciled(case: Case) -> None:
    """A repeated click or timeout looks up the original job and bot receipt."""
    draft = case.draft()
    case.worker.timeout = case.forge.timeout = True
    assert case.confirm(draft)["status"] == "reserved"
    assert case.draft()["funding"]["reserved"] == 1
    path = BASE + "/" + draft["id"] + "/check"
    assert case.client.post(path).json()["status"] == "publication_pending"
    assert case.confirm(draft)["url"] is None
    opened = case.client.post(path).json()
    assert opened["number"] == 101
    assert len(case.worker.jobs) == len(case.forge.posts) == 1
    request = case.forge.posts[0].request
    assert request == public.PublicRequest(
        request.key, "pull", draft["title"], draft["body"]
    )
    assert opened["branch"] == request.branch
    assert not public.verified(
        request,
        replace(case.forge.posts[0], request=replace(request, body=request.body + "!")),
    )


def test_release_is_not_rollout_and_can_roll_back(case: Case) -> None:
    """A merge, release, tenant deployment and effective flag are separate facts."""
    draft = case.draft()
    assert case.confirm(draft)["status"] == "opened"
    assert not case.inbox()
    assert case.observe(draft, 1)["status"] == "merged"
    assert case.inbox() == ["Merged. Waiting for release."]
    case.observe(draft, 2, 409, release="v1.0.0", included_change=100)
    shipped: dict[str, Any] = dict(release="v1.0.0", included_change=101, deployed=True)
    case.observe(draft, 2, 409, rollout_account=uuid4(), **shipped)
    assert case.observe(draft, 2, **shipped)["status"] == "released"
    effective: dict[str, Any] = dict(
        **shipped, rollout_account=case.fx.user.account_id, enabled=True
    )
    assert case.observe(draft, 4, **effective)["status"] == "available"
    assert case.observe(draft, 3, **shipped)["status"] == "available"
    case.observe(draft, 4, **effective)
    assert case.inbox().count("Live for your account.") == 1
    assert case.observe(draft, 5, rolled_back=True, **effective)["status"] == "released"
    assert "Live for your account." not in case.inbox()


def test_local_cost_installation_and_flag(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Self-hosted release proof never implies a local install or a Cloud charge."""
    monkeypatch.delenv("PRELOOP_HOSTED")
    case.resources = replace(case.resources, local_runner=None)
    blocked = case.draft()
    assert blocked["funding"]["blocked"] == "runner"
    case.confirm(blocked, 409)
    case.resources = replace(case.resources, local_runner="Local runner")
    draft = case.draft()
    assert draft["funding"]["model"] and "cap" not in draft["funding"]
    case.confirm(draft)
    released: dict[str, Any] = dict(release="v1.0.0", included_change=101)
    assert case.observe(draft, 1, **released)["status"] == "released"
    assert "Released in v1.0.0" in case.inbox()[0]
    assert case.observe(draft, 2, installed="v1.0.0", **released)["disabled"]
    assert (
        case.observe(draft, 3, installed="v1.0.0", enabled=True, **released)["status"]
        == "available"
    )


def test_release_reservation_or_block_patch(case: Case) -> None:
    """A positive pre-start refusal frees a slot, an unsafe public patch does not."""
    case.worker.result = public.RunReceipt("", "refused")
    assert case.confirm(case.draft())["status"] == "failed"
    draft = case.draft()
    assert draft["funding"]["remaining"] == 1
    case.worker.result = public.RunReceipt(
        "", "ready", (("../wrong.ts", "@member"),), True
    )
    assert case.confirm(draft)["status"] == "failed"
    assert case.draft()["funding"]["used"] == 1
    assert not case.forge.posts


@pytest.mark.parametrize(
    "reason",
    [
        "flag",
        "frame",
        "owner",
        "credit",
        "byte",
        "expiry",
        "cap",
        "stop",
        "target",
        "fork",
    ],
)
def test_consent_drift(
    case: Case, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No stale access or modified input can cross either boundary."""
    fx = case.fx
    draft = case.draft(credit=True)
    code = 409
    if reason == "flag":
        monkeypatch.delenv("PRELOOP_AGENT")
        code = 403
    elif reason == "frame":
        console_preference.update(
            fx.db,
            fx.user,
            revision=console_preference.get(fx.db, fx.user).revision,
            changes={"new_console": False},
        )
        code = 403
    elif reason == "owner":
        monkeypatch.setattr(
            "preloop.services.builtin_conversation.rollout", lambda *_: False
        )
        code = 403
    elif reason == "stop":
        fx.save(enabled=False)
        code = 403
    elif reason == "target":
        monkeypatch.setattr(public, "REPOSITORY", "other/project")
    elif reason == "fork":
        monkeypatch.setattr(public, "FORK", "other/fork")
    elif reason == "cap":
        case.resources = replace(case.resources, cloud_cap=None)
    elif reason == "credit":
        crud_user.update(fx.db, db_obj=fx.user, obj_in={"full_name": "Updated member"})
    else:
        row = journal.get(fx.db, UUID(draft["id"]), fx.user)
        assert row
        if reason == "byte":
            row.review = dict(row.review, body=row.review["body"] + "!")
        else:
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        journal.save(fx.db, row)
    case.confirm(draft, code)
    if code == 403:
        assert case.client.get(BASE + "/" + draft["id"]).status_code == 403
    assert not case.worker.jobs and not case.forge.posts


def test_last_slot_race(db_engine: Engine) -> None:
    """Concurrent first reservations serialize on the same UTC month."""
    month = datetime.now(UTC).date().replace(day=1)
    barrier = Barrier(2, timeout=10)
    with Session(db_engine) as db:
        account = crud_account.create(db, obj_in={"organization_name": "Example"})
        account_id = account.id
        db.commit()
        try:

            def reserve(_: int) -> bool:
                """Reserve on an independent connection."""
                with Session(db_engine) as worker:
                    barrier.wait()
                    ok = quota.reserve(worker, account_id, month, 1)
                    worker.commit()
                    return ok

            with ThreadPoolExecutor(max_workers=2) as pool:
                assert sorted(pool.map(reserve, range(2))) == [False, True]
            assert quota.balance(db, account_id, month, 1)["reserved"] == 1
        finally:
            crud_account.delete_where_in(db, column="id", values=[account_id])
            db.commit()


def test_receipt_authentication_and_reopened_request(case: Case) -> None:
    """Unsigned callbacks cannot announce a merge. Closed requests can reopen."""
    draft = case.draft()
    case.confirm(draft)
    event = dict(
        request_id=draft["id"],
        revision=draft["revision"],
        sequence=1,
        number=101,
        change=101,
        state="merged",
    )
    assert case.client.post(BASE + "/receipts", json=event).status_code == 403
    case.observe(draft, 1, 409, number=108, change=108)
    assert not case.inbox()
    assert case.observe(draft, 2, state="closed")["status"] == "closed"
    assert case.observe(draft, 3, state="opened")["status"] == "opened"
    assert case.observe(draft, 4, state="declined")["status"] == "declined"
    assert not case.inbox()


def test_owner_only_and_thread_history(case: Case) -> None:
    """A later submission leaves the previous receipt readable only by its owner."""
    from preloop.api.auth.jwt import create_access_token

    first = case.draft()
    fx = case.fx
    assert journal.saved(fx.db, case.thread) == UUID(first["id"])
    other = crud_user.create(
        fx.db,
        obj_in=dict(
            account_id=fx.user.account_id,
            username="second",
            email="second@example.com",
            hashed_password="unused",
            is_active=True,
        ),
    )
    headers = {"Authorization": "Bearer " + create_access_token({"sub": str(other.id)})}
    path = BASE + "/drafts/" + first["id"]
    assert case.client.get(BASE + "/" + first["id"], headers=headers).status_code == 404
    assert (
        case.client.post(
            path + "/confirm", headers=headers, json={"revision": first["revision"]}
        ).status_code
        == 404
    )
    assert not case.worker.jobs
    case.confirm(first)
    issue = case.draft(kind="issue")
    case.confirm(issue)
    assert journal.saved(fx.db, case.thread) is None
    assert case.client.get(BASE + "/" + issue["id"]).json()["previous"] == first["id"]


@pytest.mark.asyncio
async def test_publication_not_a_management_tool(case: Case) -> None:
    """Neither direct tools nor code mode can express publication consent."""
    from fastmcp.exceptions import ToolError
    from preloop.services.operation_classifier import CORE_ROUTES

    fx = case.fx
    caller = fx.caller(case.thread)
    bridge = fx.app.state.dynamic_mcp.management_bridge
    paths = [
        op for (_, path), (op, _) in CORE_ROUTES.items() if "/contribution/" in path
    ]
    assert len(paths) == 7
    for op in paths:
        with pytest.raises(ToolError):
            await bridge.invoke(
                caller,
                "preloop_call",
                {"operation_id": op, "body": {}, "request_id": str(uuid4())},
            )
        with pytest.raises(ToolError):
            await bridge.invoke(
                caller, "preloop_code_mode", {"source": f'api.call("{op}", {{}})'}
            )
    assert not case.worker.jobs and not case.forge.posts


def test_recheck_before_bot_and_no_implicit_funding(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local cap or token never supplies missing Cloud or publication authority."""
    case.resources = replace(case.resources, cloud_cap=None)
    refused = case.draft()
    assert refused["funding"]["blocked"] == "unknown_cap"
    case.confirm(refused, 409)
    case.resources = replace(case.resources, cloud_cap=1)
    draft = case.draft()
    original = case.worker.start

    def stop(request: public.PublicRequest) -> public.RunReceipt:
        """Lose authorization while an isolated job is in progress."""
        result = original(request)
        monkeypatch.setenv("PRELOOP_AGENT", "false")
        return result

    monkeypatch.setattr(case.worker, "start", stop)
    case.confirm(draft, 403)
    assert len(case.worker.jobs) == 1 and not case.forge.posts
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    assert case.client.get(BASE + "/" + draft["id"]).json()["status"] == "failed"
    assert case.draft()["funding"]["used"] == 1


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com",
        "intranet",
        "trace-id 1234567",
        "<img>",
        "@review",
        "api_key",
        "[see](file)",
        "\u202econtrol",
        "abc-def-42",
        "\u0000",
        "  ",
        "key@example.com",
    ],
)
def test_scanner_blocks_private_and_active_content(value: str) -> None:
    """A private or active passage cannot be treated as inert public prose."""
    assert not public.safe_text(value)
