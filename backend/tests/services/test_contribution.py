"""Public contribution release cases. No provider, repository or email transport."""

import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop import config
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
from preloop.services.contribution_adapters import (
    Access,
    Adapters,
    Inclusion,
    Running,
    Upstream,
)
from preloop.services.contribution_run import Resources
from preloop.services.contribution_status import Delivery, monitor_check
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

    repository = public.REPOSITORY
    bot = public.BOT
    fork: str | None = public.FORK

    def __init__(self) -> None:
        self.posts: list[public.Opened] = []
        self.timeout = False
        self.denied = False
        self.records: dict[str, Upstream] = {}
        self.reads: list[str] = []

    def open(
        self, request: public.PublicRequest, files: tuple[tuple[str, str], ...]
    ) -> None:
        """An issue has neither generated files nor a branch."""
        assert bool(files) == (request.kind == "pull")
        if self.denied:
            raise PermissionError
        receipt = public.Opened(
            request,
            101 + len(self.posts),
            public.FORK if files else None,
            request.branch,
            "a" * 40 if files else None,
            "a" * 40 if files else None,
            public.files_digest(files),
        )
        self.posts.append(receipt)
        self.records[request.key] = Upstream(
            opened=receipt,
            sequence=1,
            state="opened",
            change=receipt.number if files else None,
        )
        if self.timeout:
            raise TimeoutError

    def lookup(self, key: str) -> Upstream | None:
        """Read an independent journal by key, never a similar title."""
        self.reads.append(key)
        return self.records.get(key)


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
        self.release: Inclusion | None = None
        self.generation = 0
        self.running: Running | None = None
        self.access: Access | None = None
        self.signing_key = uuid4().bytes + uuid4().bytes
        self.host = Adapters(
            funding=lambda *_: self.resources,
            forge=self.forge.lookup,
            release=lambda *_: self.release,
            running=lambda _: self.running,
            access=lambda *_: self.access,
            receipt_key=self.signing_key,
        )
        fx.app.state.contribution_adapters = self.host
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

    def upstream(self, state: str = "merged", change: int | None = 101) -> None:
        """Advance the local forge independently of any signal or its sequence."""
        post = self.forge.posts[-1]
        previous = self.forge.records[post.request.key]
        self.forge.records[post.request.key] = Upstream.model_validate(
            dict(
                opened=post,
                sequence=previous.sequence + 1,
                state=state,
                change=change,
                linked_issue=post.number
                if post.request.kind == "issue" and change
                else None,
                merge_sha="b" * 40 if state == "merged" else None,
                merged_at=datetime.now(UTC) if state == "merged" else None,
            )
        )

    def ship(self, version: str = "v1.0.0") -> None:
        """Record a private synthetic release index entry for the merged commit."""
        self.release = Inclusion(
            repository=public.REPOSITORY,
            change=101,
            merge_sha="b" * 40,
            version=version,
            artifact="c" * 64,
            capability="weekly",
            released_at=datetime.now(UTC),
        )

    def deploy(
        self, *, enabled: bool = True, rollback: bool = False, local: bool = False
    ) -> None:
        """Record deployment and membership-level access as separate observations."""
        assert self.release
        self.generation += 1
        self.running = Running(
            account_id=self.fx.user.account_id,
            mode="self-hosted" if local else "cloud",
            generation=self.generation,
            version=self.release.version,
            artifact=self.release.artifact,
            observed_at=datetime.now(UTC),
            rolled_back=rollback,
        )
        self.access = Access(
            account_id=self.fx.user.account_id,
            user_id=self.fx.user.id,
            artifact=self.release.artifact,
            generation=self.running.generation,
            capability=self.release.capability,
            enabled=enabled,
            observed_at=datetime.now(UTC),
        )

    def check(self, draft: dict[str, Any]) -> dict[str, Any]:
        """Run the actual owner-initiated reconciliation path."""
        response = self.client.post(BASE + "/" + draft["id"] + "/check")
        assert response.status_code == 200
        return dict(response.json())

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
            self.signing_key,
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
    case.upstream(change=108)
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
    case.upstream()
    assert case.observe(draft, 1)["status"] == "merged"
    assert case.inbox() == ["Merged. Waiting for release."]
    case.observe(draft, 2, 409, release="v1.0.0", included_change=100)
    shipped: dict[str, Any] = dict(release="v1.0.0", included_change=101, deployed=True)
    case.observe(draft, 2, 409, rollout_account=uuid4(), **shipped)
    case.ship()
    assert case.observe(draft, 2, **shipped)["status"] == "released"
    effective: dict[str, Any] = dict(
        **shipped, rollout_account=case.fx.user.account_id, enabled=True
    )
    case.deploy()
    assert case.observe(draft, 4, **effective)["status"] == "available"
    assert case.observe(draft, 3, **shipped)["status"] == "available"
    case.observe(draft, 4, **effective)
    assert case.inbox().count("Live for your account.") == 1
    case.deploy(rollback=True)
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
    case.upstream()
    case.ship()
    assert case.observe(draft, 1, **released)["status"] == "released"
    assert "Released in v1.0.0" in case.inbox()[0]
    monkeypatch.setattr(config, "SERVER_VERSION", "1.0.0")
    case.deploy(enabled=False, local=True)
    assert case.observe(draft, 2, installed="v1.0.0", **released)["disabled"]
    case.deploy(local=True)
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
    case.upstream("closed")
    assert case.observe(draft, 2, state="closed")["status"] == "closed"
    case.upstream("opened")
    assert case.observe(draft, 3, state="opened")["status"] == "opened"
    case.upstream("declined")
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
    assert len(paths) == 8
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


def test_signed_claim_is_only_a_hint(case: Case) -> None:
    """Even a valid MAC cannot turn a public request into a live deployment."""
    draft = case.draft()
    assert case.confirm(draft)["status"] == "opened"
    view = case.observe(
        draft,
        1,
        release="v1.0.0",
        included_change=101,
        rollout_account=case.fx.user.account_id,
        deployed=True,
        enabled=True,
    )
    assert view["status"] == "opened"
    assert not case.inbox()


def test_configured_application_and_disabled_fallback(case: Case) -> None:
    """The API factory binds only the selected host, before the monitor starts."""
    from fastapi.testclient import TestClient

    from preloop.api.app import create_app
    from preloop.models.db.session import get_db_session

    app = create_app(contributions=case.host)
    app.dependency_overrides[get_db_session] = lambda: case.fx.db
    case.client = TestClient(app, headers=dict(case.client.headers))
    draft = case.draft()
    assert case.forge.reads == case.worker.jobs == case.forge.posts == []
    result = case.confirm(draft)
    assert result["status"] == "opened"
    job = case.worker.jobs[0]
    assert asdict(job) == dict(
        key=job.key,
        title=draft["title"],
        body=draft["body"],
        kind="pull",
        repository=public.REPOSITORY,
        bot=public.BOT,
    )
    assert case.forge.posts[0].request == job
    assert case.forge.reads == [job.key]
    assert monitor_check(app) is not None
    plain = create_app()
    plain.dependency_overrides[get_db_session] = lambda: case.fx.db
    case.client = TestClient(plain, headers=dict(case.client.headers))
    assert monitor_check(plain) is None
    # Neither the old policy alone nor a client can install an observation source.
    plain.state.contribution_funding = case.host.funding
    plain.state.contribution_receipt_key = case.signing_key
    pull = case.draft()
    assert pull["funding"]["blocked"]
    case.confirm(pull, 409)
    # An issue needs no publisher: the person submits it on GitHub.
    issue = case.draft(kind="issue")
    assert issue["funding"]["blocked"] is None and issue["path"] == "browser"
    assert case.confirm(issue)["status"] == "handed_over"
    case.observe(draft, 1, 403)
    assert len(case.forge.reads) == len(case.worker.jobs) == len(case.forge.posts) == 1


def test_restricted_publisher_and_job_denials(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An incomplete or combined adapter cannot send the reviewed request."""
    case.fx.app.state.contribution_adapters = replace(case.host, forge=None)
    case.confirm(case.draft(), 409)
    case.fx.app.state.contribution_adapters = case.host
    case.forge.repository = "other/project"
    # Without a usable publisher the issue goes to the person, never to it.
    assert case.confirm(case.draft(kind="issue"))["status"] == "handed_over"
    assert case.forge.posts == case.forge.reads == []
    case.forge.repository = public.REPOSITORY
    case.forge.fork = "other/project"
    case.confirm(case.draft(), 409)
    case.forge.fork = public.FORK
    case.resources = replace(case.resources, fork_checks_verified=False)
    case.confirm(case.draft(), 409)
    case.resources = replace(case.resources, fork_checks_verified=True)
    draft = case.draft()
    with monkeypatch.context() as patch:
        patch.setattr(case.worker, "open", case.forge.open, raising=False)
        case.confirm(draft, 409)
    assert case.worker.jobs == case.forge.posts == case.forge.reads == []
    case.forge.denied = True
    assert case.confirm(draft)["status"] == "failed"
    assert case.check(draft)["url"] is None
    assert case.draft()["funding"]["used"] == 1
    assert len(case.worker.jobs) == 1 and not case.forge.posts


def test_pending_requires_independent_checked_fork_readback(case: Case) -> None:
    """Never infer success from a create or accept a modified head, diff or text."""
    case.forge.timeout = True
    draft = case.draft()
    assert case.confirm(draft)["status"] == "publication_pending"
    post = case.forge.posts[0]
    key = post.request.key
    record = case.forge.records.pop(key)
    assert case.check(draft)["url"] is None
    for altered in (
        replace(post, request=replace(post.request, body=post.request.body + "!")),
        replace(post, request=replace(post.request, key=uuid4().hex)),
        replace(post, request=replace(post.request, bot="other")),
        replace(post, request=replace(post.request, repository="other/project")),
        replace(post, fork="other/project"),
        replace(post, branch="other"),
        replace(post, checked_head=None),
        replace(post, head="b" * 40),
        replace(post, files_digest="f" * 64),
    ):
        case.forge.records[key] = record.model_copy(update={"opened": altered})
        assert case.check(draft)["url"] is None
    case.forge.records[key] = record
    assert case.check(draft)["number"] == post.number
    assert len(case.worker.jobs) == len(case.forge.posts) == 1


def test_issue_link_requires_verified_relationship(case: Case) -> None:
    """A signed callback cannot attach a similarly titled pull request."""
    issue = case.draft(kind="issue")
    case.confirm(issue)
    post = case.forge.posts[0]
    case.upstream("opened", change=108)
    record = case.forge.records[post.request.key]
    case.forge.records[post.request.key] = record.model_copy(
        update={"linked_issue": 102}
    )
    assert case.observe(issue, 1, 409, change=108)["change_url"] is None
    case.forge.records[post.request.key] = record
    assert case.check(issue)["change_url"].endswith("/pull/108")
    case.upstream(change=109)
    assert case.check(issue)["status"] == "opened"
    assert not case.inbox()


def test_independent_release_and_deployment_proof(case: Case) -> None:
    """Every identifier, timestamp, capability and build must agree."""
    draft = case.draft()
    case.confirm(draft)
    post = case.forge.posts[0]
    key = post.request.key
    case.upstream()
    merged = case.forge.records[key]
    assert merged.merged_at
    change: dict[str, Any]
    for change in (
        dict(merge_sha=None),
        dict(sequence=1),
        dict(merged_at=merged.merged_at - timedelta(days=1)),
        dict(merged_at=merged.merged_at + timedelta(days=1)),
        dict(opened=replace(post, number=102)),
    ):
        case.forge.records[key] = merged.model_copy(update=change)
        assert case.check(draft)["status"] == "opened"
    case.forge.records[key] = merged
    assert case.check(draft)["status"] == "merged"
    case.ship()
    release = case.release
    assert release
    for change in (
        dict(merge_sha="a" * 40),
        dict(change=102),
        dict(repository="other/project"),
        dict(released_at=merged.merged_at - timedelta(seconds=1)),
        dict(released_at=datetime.now(UTC) + timedelta(days=1)),
    ):
        case.release = release.model_copy(update=change)
        assert case.check(draft)["status"] == "merged"
    case.release = release
    assert case.check(draft)["status"] == "released"
    case.deploy()
    deployment, access = case.running, case.access
    assert deployment and access
    for change in (
        dict(account_id=uuid4()),
        dict(mode="self-hosted"),
        dict(observed_at=merged.merged_at),
        dict(version="v1.1.0"),
        dict(artifact="d" * 64),
    ):
        case.running = deployment.model_copy(update=change)
        assert case.check(draft)["status"] == "released"
    case.deploy()
    access = case.access
    assert access
    for change in (
        dict(account_id=uuid4()),
        dict(user_id=uuid4()),
        dict(capability="other"),
        dict(artifact="d" * 64),
        dict(generation=1),
        dict(observed_at=merged.merged_at),
    ):
        case.access = access.model_copy(update=change)
        assert case.check(draft)["status"] == "released"
    case.access = None
    assert case.check(draft)["status"] == "released"
    assert "Live for your account." not in case.inbox()
    case.access = access
    assert case.check(draft)["status"] == "available"
    assert case.inbox().count("Live for your account.") == 1


def test_local_runtime_is_independent_of_reported_install(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A matching payload and generic feature do not establish local availability."""
    monkeypatch.delenv("PRELOOP_HOSTED")
    monkeypatch.setattr(config, "SERVER_VERSION", "0.9.0")
    draft = case.draft()
    case.confirm(draft)
    case.upstream()
    case.ship()
    case.deploy(local=True)
    result = case.observe(
        draft,
        1,
        release="v1.0.0",
        included_change=101,
        installed="v1.0.0",
        enabled=True,
    )
    assert result["status"] == "released" and result["installed"] is None
    monkeypatch.setattr(config, "SERVER_VERSION", "1.0.0")
    case.access = None
    assert case.check(draft)["status"] == "released"
    case.deploy(local=True)
    assert case.check(draft)["status"] == "available"
    monkeypatch.setattr(config, "SERVER_VERSION", "0.9.0")
    view = case.client.get(BASE + "/" + draft["id"]).json()
    assert view["status"] == "released" and view["installed"] is None
    assert not any("Installed and enabled" in line for line in case.inbox())


@pytest.mark.asyncio
async def test_monitor_uses_local_journals_without_dispatch(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missed callbacks, lost responses and rollback converge without new requests."""
    from collections.abc import Callable

    async def local(operation: Callable[[Session], Any]) -> Any:
        """Use the fixture's single PostgreSQL transaction."""
        return operation(case.fx.db)

    monkeypatch.setattr("preloop.services.db_executor.run_db_async", local)
    check = monitor_check(case.fx.app)
    assert check
    case.forge.timeout = True
    draft = case.draft()
    await check()
    assert not case.forge.reads and not case.worker.jobs
    assert case.confirm(draft)["status"] == "publication_pending"
    await check()
    assert case.client.get(BASE + "/" + draft["id"]).json()["status"] == "opened"
    case.upstream()
    case.ship()
    case.deploy()
    running, access = case.running, case.access
    await check()
    assert case.inbox().count("Live for your account.") == 1
    row = journal.get(case.fx.db, UUID(draft["id"]), case.fx.user)
    assert row
    milestones = dict(row.result["notices"])
    case.observe(draft, 100)
    await check()
    assert row.result["notices"] == milestones
    case.deploy(rollback=True)
    await check()
    assert case.inbox().count("No longer live for your account.") == 1
    case.running, case.access = running, access
    await check()
    assert case.check(draft)["rolled_back"]
    assert case.inbox().count("No longer live for your account.") == 1
    case.deploy(enabled=False)
    await check()
    assert case.check(draft)["disabled"]
    case.deploy()
    await check()
    assert case.inbox().count("Live for your account.") == 1
    assert len(case.forge.posts) == len(case.worker.jobs) == 1
    reads = len(case.forge.reads)
    monkeypatch.delenv("PRELOOP_AGENT")
    await check()
    assert not case.inbox()
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    crud_user.update(case.fx.db, db_obj=case.fx.user, obj_in={"is_active": False})
    await check()
    case.observe(draft, 101, 404)
    assert not case.inbox()
    assert len(case.forge.reads) == reads


def test_expiry_and_stale_release_do_not_restore_live(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delayed record cannot undo a rollback or renew expired evidence."""
    from preloop.services import contribution_status as status

    draft = case.draft()
    case.confirm(draft)
    case.upstream()
    case.ship()
    case.deploy()
    assert case.check(draft)["status"] == "available"
    earlier = case.release
    case.ship("v1.1.0")
    case.deploy(rollback=True)
    assert case.check(draft)["rolled_back"]
    case.release = earlier
    case.deploy()
    result = case.check(draft)
    assert result["release"] == "v1.1.0" and result["rolled_back"]
    case.ship("v1.2.0")
    case.deploy()
    assert case.check(draft)["status"] == "available"

    class Later:
        """Freeze only the evidence clock beyond both leases."""

        fromisoformat = datetime.fromisoformat

        @staticmethod
        def now(tz: Any = None) -> datetime:
            """Read the simulated time."""
            return datetime.now(tz) + timedelta(hours=1)

    monkeypatch.setattr(status, "datetime", Later)
    assert case.client.get(BASE + "/" + draft["id"]).json()["status"] == "released"
    assert "Live for your account." not in case.inbox()
    assert case.check(draft)["status"] == "released"


def test_partial_evidence_and_signal_authentication(case: Case) -> None:
    """Verify signatures and joining fields before consulting private readers."""
    draft = case.draft()
    case.confirm(draft)
    case.upstream()
    reads = len(case.forge.reads)
    correct = case.signing_key
    case.signing_key = uuid4().bytes + uuid4().bytes
    case.observe(draft, 1, 403)
    case.signing_key = correct
    case.observe(draft, 1, 409, revision="a" * 64)
    assert len(case.forge.reads) == reads

    def missing_release(change: int, merge_sha: str) -> Inclusion:
        """Simulate a temporary local evidence failure after a verified merge."""
        assert change == 101 and merge_sha == "b" * 40
        raise TimeoutError

    case.fx.app.state.contribution_adapters = replace(
        case.host, release=missing_release
    )
    assert case.observe(draft, 1)["status"] == "merged"
    assert case.inbox() == ["Merged. Waiting for release."]
    case.ship()
    case.deploy()
    case.fx.app.state.contribution_adapters = replace(case.host, access=None)
    assert case.observe(draft, 1)["status"] == "released"
    case.fx.app.state.contribution_adapters = case.host
    assert case.check(draft)["status"] == "available"
    case.access = None
    assert case.check(draft)["status"] == "released"
    assert not any("live" in text.lower() for text in case.inbox())


def test_stop_after_timeout_prevents_resume(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A previously admitted run never gives a background publisher permission."""
    case.worker.timeout = True
    draft = case.draft()
    assert case.confirm(draft)["status"] == "reserved"
    monkeypatch.setenv("PRELOOP_AGENT", "false")
    assert case.client.post(BASE + "/" + draft["id"] + "/check").status_code == 403
    assert not case.forge.reads and not case.forge.posts
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    case.resources = replace(case.resources, fork_checks_verified=False)
    assert case.check(draft)["status"] == "reserved"
    assert len(case.worker.jobs) == 1 and not case.forge.posts
    case.resources = replace(case.resources, fork_checks_verified=True)
    case.worker.result = replace(case.worker.result, checks_passed=False)
    assert case.check(draft)["status"] == "failed"
    assert not case.forge.posts
    assert case.draft()["funding"]["used"] == 1


def test_legacy_claim_needs_readback_before_display(case: Case) -> None:
    """Old signal-only milestones must not survive as release evidence."""
    from preloop.services.contribution_status import current_status

    draft = case.draft(kind="issue")
    case.confirm(draft)
    db = case.fx.db
    row = journal.get(db, UUID(draft["id"]), case.fx.user)
    assert row
    row.status = "available"
    row.result = dict(
        dispatched=True,
        started=False,
        number=101,
        merged=True,
        change=123,
        release="v1.0.0",
        available=True,
        notices={"delivery": datetime.now(UTC).isoformat()},
    )
    journal.save(db, row)
    db.commit()
    assert current_status(row) == "publication_pending"
    view = case.client.get(BASE + "/" + draft["id"]).json()
    assert view["status"] == "publication_pending"
    assert view["release"] is view["url"] is view["change_url"] is None
    assert not case.inbox()
    opened = case.check(draft)
    assert opened["status"] == "opened"
    assert opened["url"].endswith("/issues/101")
    assert opened["release"] is opened["change_url"] is None
    assert not case.inbox() and len(case.forge.posts) == 1


# -- Path A: the person submits the issue on GitHub's own form ----------------


@pytest.fixture
def own(case: Case) -> Case:
    """An installation without a publisher, which is every installation today."""
    case.resources = Resources()
    return case


def _no_requests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record any request this process would send out."""
    import httpx

    calls: list[str] = []
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        lambda self, request: calls.append(str(request.url)),
    )

    async def send(self: Any, request: httpx.Request) -> Any:
        calls.append(str(request.url))
        raise OSError

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return calls


def test_issue_opens_githubs_form_with_the_approved_bytes(
    own: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The address carries exactly the approved text. The server calls nobody."""
    from urllib.parse import parse_qs, urlsplit

    calls = _no_requests(monkeypatch)
    words = dict(
        title="Export a flow & its steps?",
        description="## Why\n\n- `100%` of flows = one file\n- see docs/guide/x.md + #12",
    )
    draft = own.draft(kind="issue", **{})
    edited = own.client.put(
        BASE + "/drafts/" + draft["id"],
        json=dict(words, kind="issue", revision=draft["revision"]),
    ).json()
    assert edited["handover"] is None and edited["bot"] is None
    assert edited["blocked"] == edited["flagged"] == []
    sent = own.confirm(edited)
    assert sent["status"] == "handed_over" and sent["handover"]["paste"] is False
    parts = urlsplit(sent["handover"]["url"])
    assert (parts.scheme, parts.netloc, parts.path) == (
        "https",
        "github.com",
        "/preloop/preloop/issues/new",
    )
    assert parse_qs(parts.query) == {
        "title": [words["title"]],
        "body": [words["description"]],
    }
    # Confirming again gives the same page and does nothing else.
    assert own.confirm(edited)["handover"] == sent["handover"]
    assert calls == [] and own.forge.posts == own.worker.jobs == []
    checked = own.client.post(BASE + "/" + draft["id"] + "/check").json()
    assert checked["status"] == "handed_over" and calls == []


def test_long_text_is_pasted_instead_of_cut(own: Case) -> None:
    """A text too long for an address keeps only the title in it."""
    draft = own.draft(kind="issue")
    text = "A sentence about flows.\n" * 300
    draft = own.client.put(
        BASE + "/drafts/" + draft["id"],
        json=dict(
            title="Export", description=text, kind="issue", revision=draft["revision"]
        ),
    ).json()
    sent = own.confirm(draft)
    assert sent["handover"]["paste"] is True
    assert sent["handover"]["url"].endswith("/issues/new?title=Export")
    assert sent["body"] == text


@pytest.mark.parametrize(
    "private",
    [
        "Token ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2,
        "Host build-1.corp.example",
        "See https://wiki.example.net/plan",
        "Ask @jane",
    ],
)
def test_blocked_text_is_shown_and_never_leaves(own: Case, private: str) -> None:
    """The draft is kept for the person to fix. Confirm refuses it."""
    draft = own.draft(kind="issue")
    draft = own.client.put(
        BASE + "/drafts/" + draft["id"],
        json=dict(
            title="Export",
            description=private,
            kind="issue",
            keep=[private],
            revision=draft["revision"],
        ),
    ).json()
    assert draft["blocked"] and draft["keep"] == []
    own.confirm(draft, 422)
    assert own.client.get(BASE + "/" + draft["id"]).json()["status"] == draft["status"]


def test_names_publish_only_when_ticked_and_are_checked_again(own: Case) -> None:
    """The tick is part of the signed review. A name added later counts too."""
    fx = own.fx
    account = crud_account.get(fx.db, id=fx.user.account_id)
    assert account
    account.organization_name = "Example Corp"
    fx.db.commit()
    text = dict(
        title="Export for Example Corp",
        description="The weekly digest flow needs it.",
        kind="issue",
    )
    draft = own.draft(kind="issue")
    draft = own.client.put(
        BASE + "/drafts/" + draft["id"], json=dict(text, revision=draft["revision"])
    ).json()
    assert draft["flagged"] == [{"kind": "Your organization", "text": "Example Corp"}]
    own.confirm(draft, 422)
    kept = own.client.put(
        BASE + "/drafts/" + draft["id"],
        json=dict(text, keep=["Example Corp", "Not in it"], revision=draft["revision"]),
    ).json()
    assert kept["keep"] == ["Example Corp"] and kept["revision"] != draft["revision"]
    from preloop.models.crud import crud_flow
    from preloop.models.schemas.flow import FlowCreate

    flow = crud_flow.create(
        fx.db,
        flow_in=FlowCreate(
            trigger_event_source=None,
            name="Weekly digest",
            prompt_template="Report",
            agent_type="opencode",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        ),
        account_id=fx.user.account_id,
    )
    own.confirm(kept, 422)
    flow.name = "Something else"
    fx.db.commit()
    assert own.confirm(kept)["keep"] == ["Example Corp"]


def test_a_changed_byte_needs_a_new_review(own: Case) -> None:
    """Neither an old revision nor a changed row can be confirmed."""
    draft = own.draft(kind="issue")
    edited = own.client.put(
        BASE + "/drafts/" + draft["id"],
        json=dict(
            WORDS,
            description=str(WORDS["description"]) + "!",
            kind="issue",
            revision=draft["revision"],
        ),
    ).json()
    own.confirm(draft, 409)
    row = journal.get(own.fx.db, UUID(draft["id"]), own.fx.user)
    assert row
    row.review = {**row.review, "body": row.review["body"] + "?"}
    own.fx.db.commit()
    own.confirm(edited, 409)
    assert row.confirmed_at is None


def test_only_a_public_issue_link_can_be_pasted_back(own: Case) -> None:
    """The link is kept beside the text. It is never called checked."""
    draft = own.draft(kind="issue")
    path = BASE + "/" + draft["id"] + "/link"
    good = "https://github.com/preloop/preloop/issues/321"
    assert own.client.post(path, json={"url": good}).status_code == 409
    own.confirm(draft)
    for url in (
        "https://github.com/preloop/preloop/pull/321",
        "https://github.com/other/preloop/issues/321",
        "https://github.com.evil.example/preloop/preloop/issues/321",
        "javascript:alert(1)//github.com/preloop/preloop/issues/321",
    ):
        assert own.client.post(path, json={"url": url}).status_code == 422
    saved = own.client.post(path, json={"url": good + "#issuecomment-1"}).json()
    assert saved["reported_url"] == good
    assert saved["url"] is None and saved["number"] is None
