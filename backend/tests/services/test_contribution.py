"""Public contribution release cases. No provider, repository or email transport."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from preloop import config
from preloop.models.crud import (
    console_preference,
    contribution as journal,
    crud_account,
    crud_user,
)
from preloop.services import contribution_app, contribution_publisher as public
from preloop.services.contribution_run import Resources
from preloop.services.contribution_status import monitor_check
from tests.services.contribution_case import BASE, FILE, HEAD, WORDS, Case
from tests.services.test_agent_injection import Fixture, rig  # noqa: F401


@pytest.fixture
def case(rig: Fixture, monkeypatch: pytest.MonkeyPatch) -> Case:  # noqa: F811
    """Use one disposable account that turned publishing on."""
    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    return Case(rig, monkeypatch)


def _published(case: Case, kind: str = "pull") -> dict[str, Any]:
    """Publish with every approval and follow it in an operator's journal."""
    view = case.published(kind)
    assert view["status"] == "opened", view
    case.follow(view)
    return view


def test_private_code_needs_a_separate_public_issue(case: Case) -> None:
    """A run that ends in private code publishes nothing. An issue may follow."""
    draft = case.draft(kind="pull", via="person")
    assert draft["body"].startswith(str(WORDS["description"]).replace("\r\n", "\n"))
    assert not case.github.calls and not case.worker.jobs
    case.worker.result = public.RunReceipt("", "private_code")
    assert case.confirm(draft)["status"] == "private_code"
    assert not case.github.writes()
    assert case.worker.jobs[0].body == draft["body"]
    issue = case.draft(kind="issue", via="person", private_run=draft["id"])
    assert (
        case.client.put(
            BASE + "/drafts/" + issue["id"],
            json=dict(WORDS, kind="pull", via="person", revision=issue["revision"]),
        ).status_code
        == 409
    )
    opened = case.enter_code(case.confirm(issue))
    assert opened["url"].endswith("/issues/101")
    assert case.confirm(issue)["number"] == 101
    assert len(case.worker.jobs) == len(case.github.issues) == 1
    assert case.github.issues[101]["body"] == issue["body"]
    case.follow(opened)
    case.upstream(change=108)
    assert case.observe(issue, 1, change=108)["change_url"].endswith("/pull/108")


def test_a_lost_run_answer_is_looked_up_and_never_started_again(case: Case) -> None:
    """A repeated click or a timeout looks up the original run."""
    draft = case.draft(kind="pull", via="person")
    case.worker.timeout = True
    waiting = case.confirm(draft)
    assert waiting["status"] == "confirmed" and waiting["change"] is None
    case.worker.result = replace(case.worker.result, state="running")
    assert case.check(waiting)["status"] == "running"
    assert case.confirm(draft)["url"] is None
    case.worker.result = replace(case.worker.result, state="ready")
    ready = case.check(waiting)
    assert ready["status"] == "change_ready"
    assert len(case.worker.jobs) == 1 and not case.github.writes()
    request = case.worker.jobs[0]
    assert request == public.PublicRequest(
        request.key, "pull", draft["title"], draft["body"], "preloop/preloop", HEAD
    )
    # The hold on the ceiling ended once, with the run counted as started.
    assert [item[2] for item in case.settled] == [True]


def test_release_is_not_rollout_and_can_roll_back(case: Case) -> None:
    """A merge, release, tenant deployment and effective flag are separate facts."""
    draft = _published(case)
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
    case.thread = case.fx.start()
    case.resources = replace(case.resources, where=None)
    blocked = case.draft(kind="pull", via="person")
    assert blocked["funding"]["blocked"] == "runner"
    case.confirm(blocked, 409)
    case.resources = replace(case.resources, where="Local runner", pays="own_model")
    draft = case.draft(kind="pull", via="person")
    assert draft["funding"]["mode"] == "self-hosted"
    assert draft["funding"]["model"] and draft["funding"]["pays"] == "own_model"
    draft = case.enter_code(case.confirm(case.confirm(draft)))
    assert draft["status"] == "opened"
    case.follow(draft)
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


def test_a_refused_start_is_not_charged_and_an_attempt_is(case: Case) -> None:
    """A positive refusal before the start releases the hold. A failed run does not."""
    case.worker.result = public.RunReceipt("", "refused")
    refused = case.confirm(case.draft(kind="pull", via="person"))
    assert refused["status"] == "failed"
    assert refused["refusal"] == {"reason": "not_started"}
    assert case.settled == [(UUID(refused["id"]), None, False)]
    case.worker.result = public.RunReceipt("", "failed", cost=Decimal("0.42"))
    failed = case.confirm(case.draft(kind="pull", via="person"))
    assert failed["status"] == "failed" and failed["refusal"] == {"reason": "run"}
    assert case.settled[-1] == (UUID(failed["id"]), Decimal("0.42"), True)
    assert not case.github.writes()


@pytest.mark.parametrize(
    "reason",
    [
        "flag",
        "frame",
        "owner",
        "byte",
        "expiry",
        "stop",
        "target",
        "switch",
        "account",
        "ceiling",
        "where",
    ],
)
def test_consent_drift(
    case: Case, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No stale access or modified input can cross either boundary."""
    fx = case.fx
    draft = case.draft(kind="pull", via="person")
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
        monkeypatch.setenv(public.DESTINATION, "other/project")
        code = 422
    elif reason == "switch":
        monkeypatch.delenv(contribution_app.SWITCH)
    elif reason == "account":
        fx.save(publish=False)
    elif reason == "ceiling":
        case.resources = replace(case.resources, ceiling=Decimal("9"))
    elif reason == "where":
        case.resources = replace(case.resources, where="Another runner")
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
    assert not case.worker.jobs and not case.github.calls and not case.reserved


@pytest.mark.parametrize("reason", ["stop", "switch", "account", "target"])
def test_the_second_approval_checks_access_again(
    case: Case, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prepared change is not published once permission is gone."""
    ready = case.confirm(case.draft(kind="pull", via="person"))
    assert ready["status"] == "change_ready"
    code = 409
    if reason == "stop":
        case.fx.save(enabled=False)
        code = 403
    elif reason == "switch":
        monkeypatch.delenv(contribution_app.SWITCH)
    elif reason == "account":
        case.fx.save(publish=False)
    else:
        monkeypatch.setenv(public.DESTINATION, "other/project")
        code = 422
    case.confirm(ready, code)
    assert not case.github.writes() and not case.github.device_codes()


def test_permission_lost_while_github_waits_publishes_nothing(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A code entered after publishing was turned off opens nothing."""
    waiting = case.confirm(case.draft(kind="issue", via="person"))
    assert waiting["status"] == "authorizing"
    monkeypatch.delenv(contribution_app.SWITCH)
    back = case.enter_code(waiting)
    assert back["status"] == "draft" and back["refusal"]["reason"] == "access"
    assert not case.github.writes() and "grant" not in case.row(waiting).result


def test_receipt_authentication_and_reopened_request(case: Case) -> None:
    """Unsigned callbacks cannot announce a merge. Closed requests can reopen."""
    draft = _published(case)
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

    first = case.draft(kind="pull", via="person")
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
    for step in ("/confirm", "/cancel"):
        assert (
            case.client.post(
                path + step, headers=headers, json={"revision": first["revision"]}
            ).status_code
            == 404
        )
    assert (
        case.client.post(
            BASE + "/" + first["id"] + "/check", headers=headers
        ).status_code
        == 404
    )
    assert not case.worker.jobs
    ready = case.confirm(first)
    # Another member cannot read, approve or discard the prepared change.
    assert case.client.get(BASE + "/" + first["id"], headers=headers).status_code == 404
    assert (
        case.client.post(
            path + "/confirm", headers=headers, json={"revision": ready["revision"]}
        ).status_code
        == 404
    )
    assert case.read(ready)["status"] == "change_ready"
    assert case.enter_code(case.confirm(ready))["status"] == "opened"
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
    assert not case.worker.jobs and not case.github.calls


def test_permission_lost_during_a_run_offers_no_change(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that finishes after access was lost is charged and never offered."""
    case.resources = replace(case.resources, budget_allowed=False)
    refused = case.draft(kind="pull", via="person")
    assert refused["funding"]["blocked"] == "ceiling"
    case.confirm(refused, 409)
    case.resources = replace(case.resources, budget_allowed=True)
    draft = case.draft(kind="pull", via="person")
    original = case.worker.start

    def stop(
        request: public.PublicRequest, *, ceiling: Decimal, egress: tuple[str, ...]
    ) -> public.RunReceipt:
        """Lose authorization while an isolated job is in progress."""
        result = original(request, ceiling=ceiling, egress=egress)
        monkeypatch.setenv("PRELOOP_AGENT", "false")
        return result

    monkeypatch.setattr(case.worker, "start", stop)
    case.confirm(draft, 403)
    assert len(case.worker.jobs) == 1 and not case.github.writes()
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    view = case.client.get(BASE + "/" + draft["id"]).json()
    assert view["status"] == "failed" and view["change"] is None
    assert case.settled == [(UUID(draft["id"]), None, True)]


@pytest.mark.parametrize(
    ("path", "content", "safe"),
    [
        ("frontend/src/a.ts", "export const a = 1\n", True),
        ("docs/guide/a.md", "# A\n", True),
        ("frontend/src/a.ts", "const k = 'sk-" + "a1B2" * 6 + "'\n", False),
        ("frontend/src/a.ts", "-----BEGIN RSA PRIVATE KEY-----\n", False),
        ("frontend/src/a.ts", "// C:\\Users\\someone\\notes\n", False),
        ("frontend/src/a.ts", "// /home/someone/notes\n", False),
        ("frontend/src/a.ts", "\u202econtrol\n", False),
        ("frontend/src/a.ts", "\u0000", False),
        (".github/workflows/a.yml", "on: push\n", False),
        (".github/CODEOWNERS", "* @someone\n", False),
        ("requirements.txt", "x==1\n", False),
        ("frontend/package-lock.json", "{}\n", False),
        ("backend/preloop/models/alembic/versions/a.py", "x = 1\n", False),
        ("/etc/passwd", "x\n", False),
        ("a/../b.ts", "x\n", False),
        ("a//b.ts", "x\n", False),
        (".git/config", "x\n", False),
        ("Dockerfile", "FROM scratch\n", False),
    ],
)
def test_file_checks_refuse_what_a_change_may_not_touch(
    path: str, content: str, safe: bool
) -> None:
    """A secret, a private path, a workflow, a dependency or a migration."""
    run = public.RunReceipt("k", "ready", ((path, content),), True)
    assert public.checked(run, ("Member Name",), {path: None}) is safe


def test_file_checks_bound_the_size_of_a_change() -> None:
    """Too many files, too much text, a repeated path or no change at all."""
    many = tuple((f"docs/{n}.md", "x\n") for n in range(public.MAX_FILES + 1))
    large = (("docs/a.md", "x" * (public.MAX_CHARACTERS + 1)),)
    twice = (("docs/a.md", "x\n"), ("docs/a.md", "y\n"))
    for files in (many, large, twice, ()):
        run = public.RunReceipt("k", "ready", files, True)
        assert not public.checked(run, (), {path: None for path, _ in files})
    same = public.RunReceipt("k", "ready", (("docs/a.md", "x\n"),), True)
    assert not public.checked(same, (), {"docs/a.md": "x\n"})
    failed = public.RunReceipt("k", "ready", (("docs/a.md", "x\n"),), False)
    assert not public.checked(failed, (), {"docs/a.md": None})


def test_signed_claim_is_only_a_hint(case: Case) -> None:
    """Even a valid MAC cannot turn a public request into a live deployment."""
    draft = _published(case)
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
    draft = case.draft(kind="pull", via="person")
    assert case.worker.jobs == case.github.calls == []
    ready = case.confirm(draft)
    assert ready["status"] == "change_ready"
    job = case.worker.jobs[0]
    assert asdict(job) == dict(
        key=job.key,
        title=draft["title"],
        body=draft["body"],
        kind="pull",
        repository=public.REPOSITORY,
        commit=HEAD,
    )
    assert monitor_check(app) is not None
    case.client.post(
        BASE + "/drafts/" + ready["id"] + "/cancel",
        json={"revision": ready["revision"]},
    )
    plain = create_app()
    plain.dependency_overrides[get_db_session] = lambda: case.fx.db
    case.client = TestClient(plain, headers=dict(case.client.headers))
    # Neither the old policy alone nor a client can install a runner.
    plain.state.contribution_funding = case.host.funding
    plain.state.contribution_receipt_key = case.signing_key
    pull = case.draft(kind="pull", via="person")
    assert pull["funding"]["blocked"] == "runner"
    case.confirm(pull, 409)
    # An issue needs no host: the person submits it, or publishes it as themselves.
    issue = case.draft(kind="issue")
    assert issue["funding"]["blocked"] is None and issue["path"] == "browser"
    assert case.confirm(issue)["status"] == "handed_over"
    mine = case.draft(kind="issue", via="person")
    assert case.enter_code(case.confirm(mine))["status"] == "opened"
    case.observe(draft, 1, 403)
    assert len(case.worker.jobs) == 1


def test_a_runner_that_could_publish_is_refused(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An incomplete or combined adapter cannot receive the reviewed request."""
    draft = case.draft(kind="pull", via="person")
    for name in ("open", "publish"):
        with monkeypatch.context() as patch:
            patch.setattr(case.worker, name, lambda *_: None, raising=False)
            assert case.draft(kind="pull", via="person")["funding"]["blocked"] == (
                "runner"
            )
            case.confirm(draft, 409)
    with monkeypatch.context() as patch:
        patch.delattr(type(case.worker), "lookup")
        case.confirm(draft, 409)
    for amount in (Decimal("0"), Decimal("-1"), Decimal("NaN"), 2.0):
        case.resources = replace(case.resources, ceiling=amount)  # type: ignore[arg-type]
        case.confirm(draft, 409)
    assert case.worker.jobs == [] and not case.github.calls and not case.reserved


@pytest.mark.parametrize(
    "altered",
    ["title", "body", "author", "branch", "fork", "base", "parent", "file", "extra"],
)
def test_a_pending_publication_needs_every_byte_read_back(
    case: Case, altered: str
) -> None:
    """Never infer success from a create or accept a modified head, diff or text."""
    github = case.github
    github.lose.add("pull")
    ready = case.confirm(case.draft(kind="pull", via="person"))
    github.limited = True
    pending = case.enter_code(case.confirm(ready))
    assert pending["status"] == "publication_pending" and pending["url"] is None
    github.limited = False
    pull = github.pulls[101]
    commit = github.commits[pull["head"]["sha"]]
    tree = github.trees[commit["tree"]["sha"]]
    if altered == "title":
        pull["title"] += "!"
    elif altered == "body":
        pull["body"] += "!"
    elif altered == "author":
        pull["user"] = {"id": 7, "login": "octo-person"}
    elif altered == "branch":
        pull["head"]["ref"] = "other"
    elif altered == "fork":
        pull["head"]["repo"] = {"full_name": "other/preloop", "owner": {"id": 7}}
    elif altered == "base":
        pull["base"]["repo"]["full_name"] = "other/project"
    elif altered == "parent":
        commit["parents"] = [{"sha": "e" * 40}]
    elif altered == "file":
        tree[FILE] = "f" * 40
    else:
        tree[".github/workflows/ci.yml"] = "f" * 40
    failed = case.later(pending)
    assert failed["status"] == "failed" and failed["url"] is None
    # Nothing on the approved branch is "not found", which has its own words.
    reason = "not_found" if altered == "branch" else "mismatch"
    assert failed["number"] is None and failed["refusal"] == {"reason": reason}
    assert len(case.worker.jobs) == len(github.pulls) == 1


def test_issue_link_requires_verified_relationship(case: Case) -> None:
    """A signed callback cannot attach a similarly titled pull request."""
    issue = _published(case, "issue")
    key = case.last
    case.upstream("opened", change=108)
    record = case.journal[key]
    case.journal[key] = record.model_copy(update={"linked_issue": 102})
    assert case.observe(issue, 1, 409, change=108)["change_url"] is None
    case.journal[key] = record
    assert case.check(issue)["change_url"].endswith("/pull/108")
    case.upstream(change=109)
    assert case.check(issue)["status"] == "opened"
    assert not case.inbox()


def test_independent_release_and_deployment_proof(case: Case) -> None:
    """Every identifier, timestamp, capability and build must agree."""
    draft = _published(case)
    key = case.last
    post = case.journal[key].opened
    case.upstream()
    merged = case.journal[key]
    assert merged.merged_at
    change: dict[str, Any]
    for change in (
        dict(merge_sha=None),
        dict(sequence=1),
        dict(merged_at=merged.merged_at - timedelta(days=1)),
        dict(merged_at=merged.merged_at + timedelta(days=1)),
        dict(opened=replace(post, number=102)),
        dict(opened=replace(post, head="b" * 40, checked_head="b" * 40)),
        dict(opened=replace(post, files_digest="f" * 64)),
        dict(opened=replace(post, fork="other/preloop")),
    ):
        case.journal[key] = merged.model_copy(update=change)
        assert case.check(draft)["status"] == "opened"
    case.journal[key] = merged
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
    case.thread = case.fx.start()
    draft = _published(case)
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
async def test_monitor_reads_and_never_starts_or_publishes(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missed callbacks, lost answers and rollback converge without new requests."""
    from collections.abc import Callable

    async def local(operation: Callable[[Session], Any]) -> Any:
        """Use the fixture's single PostgreSQL transaction."""
        return operation(case.fx.db)

    monkeypatch.setattr("preloop.services.db_executor.run_db_async", local)
    monkeypatch.setattr("preloop.services.contribution_status.IDLE", 0)
    check = monitor_check(case.fx.app)
    assert check
    github = case.github
    draft = case.draft(kind="pull", via="person")
    await check()
    assert not github.calls and not case.worker.jobs
    # The monitor neither starts a confirmed run nor asks GitHub for a token.
    case.worker.timeout = True
    waiting = case.confirm(draft)
    assert waiting["status"] == "confirmed"
    asked = len(github.calls)
    await check()
    assert len(github.calls) == asked and len(case.worker.jobs) == 1
    case.worker.timeout = False
    ready = case.check(waiting)
    assert ready["status"] == "change_ready"
    await check()
    assert not github.writes() and not github.device_codes()
    github.lose.add("pull")
    github.limited = True
    pending = case.enter_code(case.confirm(ready))
    assert pending["status"] == "publication_pending"
    github.limited = False
    monkeypatch.setattr("preloop.services.contribution_github._quiet_until", 0.0)
    written, asked = len(github.writes()), len(github.calls)
    await check()
    opened = case.read(draft)
    assert opened["status"] == "opened" and opened["url"].endswith("/pull/101")
    case.follow(opened)
    case.upstream()
    case.ship()
    case.deploy()
    running, access = case.running, case.access
    await check()
    assert case.inbox().count("Live for your account.") == 1
    row = journal.get(case.fx.db, UUID(draft["id"]), case.fx.user)
    assert row
    milestones = dict(row.result["notices"])
    case.observe(opened, 100)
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
    assert len(github.writes()) == written and len(case.worker.jobs) == 1
    reads = len(case.reads)
    monkeypatch.delenv("PRELOOP_AGENT")
    await check()
    assert not case.inbox()
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    crud_user.update(case.fx.db, db_obj=case.fx.user, obj_in={"is_active": False})
    await check()
    case.observe(opened, 101, 404)
    assert not case.inbox()
    assert len(case.reads) == reads
    assert not any(call.authorized for call in github.calls[asked:])


@pytest.mark.asyncio
async def test_monitor_discards_a_change_nobody_approved(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a day the files are gone, whether or not anybody looks."""
    from collections.abc import Callable

    async def local(operation: Callable[[Session], Any]) -> Any:
        """Use the fixture's single PostgreSQL transaction."""
        return operation(case.fx.db)

    monkeypatch.setattr("preloop.services.db_executor.run_db_async", local)
    check = monitor_check(case.fx.app)
    assert check
    ready = case.confirm(case.draft(kind="pull", via="person"))
    at = datetime.fromisoformat(ready["expires_at"].replace("Z", "+00:00"))
    assert timedelta(hours=23) < at - datetime.now(UTC) <= timedelta(hours=24)
    await check()
    assert case.row(ready).result["prepared"]["files"]
    row = case.row(ready)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    await check()
    row = case.row(ready)
    assert row.status == "expired" and "files" not in row.result["prepared"]
    assert "diff" not in row.result["prepared"]
    assert not case.github.writes()


def test_expiry_and_stale_release_do_not_restore_live(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delayed record cannot undo a rollback or renew expired evidence."""
    from preloop.services import contribution_status as status

    draft = _published(case)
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
    draft = _published(case)
    case.upstream()
    reads = len(case.reads)
    correct = case.signing_key
    case.signing_key = uuid4().bytes + uuid4().bytes
    case.observe(draft, 1, 403)
    case.signing_key = correct
    case.observe(draft, 1, 409, revision="a" * 64)
    assert len(case.reads) == reads

    def missing_release(change: int, merge_sha: str) -> Any:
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
    """A previously admitted run never gives a later request permission."""
    case.worker.timeout = True
    draft = case.draft(kind="pull", via="person")
    assert case.confirm(draft)["status"] == "confirmed"
    monkeypatch.setenv("PRELOOP_AGENT", "false")
    assert case.client.post(BASE + "/" + draft["id"] + "/check").status_code == 403
    assert not case.github.writes()
    monkeypatch.setenv("PRELOOP_AGENT", "true")
    case.worker.result = replace(case.worker.result, checks_passed=False)
    failed = case.check(draft)
    assert failed["status"] == "failed" and failed["refusal"] == {"reason": "checks"}
    assert len(case.worker.jobs) == 1 and not case.github.writes()


def test_legacy_claim_needs_readback_before_display(case: Case) -> None:
    """Old signal-only milestones must not survive as release evidence."""
    from preloop.services.contribution_status import current_status

    draft = _published(case, "issue")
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
    assert not case.inbox() and len(case.github.issues) == 1


# -- Path A: the person submits the issue on GitHub's own form ----------------


@pytest.fixture
def own(case: Case) -> Case:
    """An installation without a runner, which is every installation today."""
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
    assert edited["handover"] is None and edited["path"] == "browser"
    assert edited["blocked"] == edited["flagged"] == []
    # What the person posts themselves is theirs alone: nothing is added.
    assert edited["body"] == words["description"]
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
    assert calls == [] and own.github.calls == own.worker.jobs == []
    checked = own.client.post(BASE + "/" + draft["id"] + "/check").json()
    assert checked["status"] == "handed_over" and calls == []
    assert own.github.calls == []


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
    # The empty space around a description is not part of it.
    assert sent["body"] == text.strip()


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
    assert own.github.calls == []
