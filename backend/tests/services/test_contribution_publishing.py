"""Publishing to the public repository as the person, after they approve it.

A scripted GitHub and a fake runner. No repository, model or provider.
"""

import json
import logging
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from preloop.models import models
from preloop.models.crud import contribution as journal, crud_account
from preloop.services import (
    contribution_app,
    contribution_github,
    contribution_publisher as public,
    contribution_run as runs,
)
from preloop.services.contribution_status import monitor_check
from tests.services.contribution_case import (
    API,
    BASE,
    FILE,
    HEAD,
    SECRET,
    WORDS,
    Case,
)
from tests.services.test_agent_injection import Fixture, rig  # noqa: F401

LINE = "\n\n" + public.LINE


@pytest.fixture
def case(rig: Fixture, monkeypatch: pytest.MonkeyPatch) -> Case:  # noqa: F811
    """One account that turned publishing on, on an installation that offers it."""
    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    return Case(rig, monkeypatch)


def _everywhere(case: Case, needle: str) -> list[str]:
    """Name every table of the database that holds a text."""
    db = case.fx.db
    db.flush()
    tables = db.scalars(
        text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        )
    ).all()
    return [
        table
        for table in tables
        if db.scalar(
            text(
                f'SELECT count(*) FROM "{table}" AS t '  # noqa: S608
                "WHERE position(:needle in t::text) > 0"
            ),
            {"needle": needle},
        )
    ]


# -- an issue ---------------------------------------------------------------


def test_issue_is_published_as_the_person_and_read_back(case: Case) -> None:
    """Nothing is sent before the code is entered. Then one issue, read back."""
    github = case.github
    draft = case.draft(kind="issue", via="person")
    body = str(WORDS["description"]).replace("\r\n", "\n") + LINE
    assert draft["path"] == "person" and draft["body"] == body
    assert draft["funding"]["blocked"] is None and draft["app"]
    assert github.calls == []
    waiting = case.confirm(draft)
    assert waiting["status"] == "authorizing"
    assert waiting["authorization"]["user_code"] == github.code
    assert waiting["authorization"]["verification_uri"] == (
        "https://github.com/login/device"
    )
    assert waiting["url"] is None and not github.writes()
    # Still waiting: one question to GitHub, nothing published.
    assert case.check(waiting)["status"] == "authorizing"
    assert not github.writes()
    opened = case.enter_code(waiting)
    assert opened["status"] == "opened" and opened["number"] == 101
    assert opened["url"] == "https://github.com/preloop/preloop/issues/101"
    assert opened["login"] == "octo-person" and opened["authorization"] is None
    assert github.issues[101]["title"] == draft["title"]
    assert github.issues[101]["body"] == body
    assert [call.path for call in github.writes()] == ["/repos/preloop/preloop/issues"]
    # A second press, a reload and the monitor publish nothing more.
    case.confirm(waiting)
    case.check(waiting)
    assert len(github.issues) == 1
    records = case.fx.db.execute(
        text(
            "SELECT status, details FROM audit_log "
            "WHERE account_id = :account AND action = 'contribution.publish' "
            "AND resource_id = :id ORDER BY timestamp, id LIMIT 5"
        ),
        {"account": case.fx.user.account_id, "id": draft["id"]},
    ).all()
    who = {
        "kind": "issue",
        "repository": "preloop/preloop",
        "github_id": 4242,
        "github_login": "octo-person",
    }
    assert [tuple(record) for record in records] == [
        ("pending", who),
        ("success", {**who, "number": 101}),
    ]


def test_no_token_survives_the_publication(
    case: Case, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The token is used once and kept nowhere. The sign-in token is never read."""
    from preloop.models.crud import oauth_token
    from preloop.utils import encryption

    github = case.github
    stored = "gho_" + "signin" * 6
    case.fx.db.add(
        models.OAuthToken(
            user_id=case.fx.user.id,
            account_id=case.fx.user.account_id,
            provider="github",
            access_token_encrypted=encryption.encrypt_value(stored),
            token_type="bearer",
        )
    )
    case.fx.db.flush()

    def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The stored sign-in token was read.")

    for name in ("get_by_user_and_provider", "get_by_user_and_installation"):
        monkeypatch.setattr(oauth_token.crud_oauth_token, name, never)
    sealed: list[str] = []
    real = encryption.encrypt_value

    def seal(value: str) -> str:
        sealed.append(value)
        return real(value)

    monkeypatch.setattr(contribution_app, "encrypt_value", seal)
    seen: list[str] = []
    answer = contribution_app._answer

    def watch(response: Any, client_id: str) -> Any:
        result = answer(response, client_id)
        seen.append(repr(result) + str(result))
        return result

    monkeypatch.setattr(contribution_app, "_answer", watch)
    caplog.set_level(logging.DEBUG)
    waiting = case.confirm(case.draft(kind="issue", via="person"))
    held = case.row(waiting).result["grant"]
    # Between the two requests only the device code is held, and encrypted.
    # It is sealed with the key of the person's tab before the server's own.
    assert len(sealed) == 1 and github.device not in sealed[0]
    assert contribution_app.opens(held, case.secret)
    assert github.device not in json.dumps(held)
    assert _everywhere(case, github.device) == []
    assert case.enter_code(waiting)["status"] == "opened"
    row = case.row(waiting)
    assert "grant" not in row.result and len(sealed) == 1
    for secret in (github.token, github.refresh, github.device, held["device"]):
        assert _everywhere(case, secret) == [], secret
        assert secret not in caplog.text
        assert secret not in json.dumps(case.read(waiting))
        assert secret not in "".join(seen)
    # The grant was sent to GitHub's API only, and the sign-in token never.
    sent = [call for call in github.calls if call.authorized]
    assert sent and {call.host for call in sent} == {API}
    assert stored not in caplog.text
    # No message, turn or model request was made of it.
    assert _everywhere(case, "ghu_") == []


def test_a_refusal_or_a_lost_answer_drops_the_token_too(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the outcome, the grant is forgotten when the request ends."""
    dropped: list[bool] = []
    drop = contribution_app.Grant.drop

    def watch(self: contribution_app.Grant) -> None:
        drop(self)
        dropped.append(not self._token)

    monkeypatch.setattr(contribution_app.Grant, "drop", watch)
    case.github.on_destination = False
    refused = case.confirm(case.draft(kind="issue", via="person"))
    assert case.enter_code(refused)["refusal"]["reason"] == "not_allowed"
    case.github.on_destination = True
    case.github.lose.add("issue")
    case.github.limited = True
    lost = case.confirm(case.read(refused))
    assert case.enter_code(lost)["status"] == "publication_pending"
    assert dropped == [True, True]
    for secret in (case.github.token, case.github.refresh, case.github.device):
        assert _everywhere(case, secret) == []


def test_declined_or_expired_authorisation_returns_to_the_review(case: Case) -> None:
    """Without the person's code nothing is published and the text stays."""
    draft = case.draft(kind="issue", via="person")
    waiting = case.confirm(draft)
    case.github.answer = "access_denied"
    back = case.check(waiting)
    assert back["status"] == "draft" and back["refusal"]["reason"] == "declined"
    assert back["authorization"] is None and "grant" not in case.row(draft).result
    case.github.answer = None
    again = case.confirm(back)
    assert again["status"] == "authorizing" and again["refusal"] is None
    row = case.row(draft)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    row.result = {**row.result, "grant": {**row.result["grant"], "expires_at": past}}
    case.fx.db.commit()
    expired = case.check(again)
    assert expired["status"] == "draft"
    assert expired["refusal"]["reason"] == "expired"
    # Closing the step stops the wait and keeps the reviewed text.
    third = case.confirm(expired)
    stopped = case.client.post(
        BASE + "/drafts/" + draft["id"] + "/cancel",
        json={"revision": third["revision"]},
    )
    assert stopped.json() == {"status": "draft"}
    assert not case.github.writes() and not case.github.issues


def test_a_token_from_another_app_is_refused(case: Case) -> None:
    """Only a grant of the contributions app may publish, and none is taken."""
    github = case.github
    draft = case.draft(kind="issue", via="person")
    assert (
        case.client.post(
            BASE + "/drafts/" + draft["id"] + "/confirm",
            json={"revision": draft["revision"], "token": github.token},
        ).status_code
        == 422
    )
    github.client_header = "Iv1.tracker0app0id00"
    waiting = case.confirm(draft)
    assert case.enter_code(waiting)["refusal"]["reason"] == "wrong_app"
    assert not github.writes()
    github.client_header = None
    known = contribution_app.app()
    assert known
    with github.client() as http:
        other = contribution_app.Grant(github.token, "Iv1.tracker0app0id00")
        with pytest.raises(contribution_github.RefusedError, match="wrong_app"):
            contribution_github.identify(known, other, http)
    # A pull request lists where the grant can act: another app is refused.
    github.other_app = True
    pull = case.confirm(case.draft(kind="pull", via="person"))
    assert pull["status"] == "change_ready"
    waiting = case.confirm(pull)
    refused = case.enter_code(waiting)
    assert refused["status"] == "change_ready"
    assert refused["refusal"]["reason"] == "wrong_app"
    assert not github.writes() and not github.refs


def test_published_text_blocks_private_text_and_asks_about_names(case: Case) -> None:
    """Four kinds of passage never leave. A name leaves only with its tick."""
    fx = case.fx
    draft = case.draft(kind="issue", via="person")
    for private in (
        "Token ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2,
        "Host build-1.corp.example",
        "See https://wiki.example.net/plan",
        "Ask @jane",
    ):
        draft = case.edit(draft, description=private)
        assert draft["blocked"], private
        case.confirm(draft, 422)
    account = crud_account.get(fx.db, id=fx.user.account_id)
    assert account
    account.organization_name = "Example Corp"
    fx.db.commit()
    named = case.edit(draft, title="Export for Example Corp")
    assert named["flagged"] == [{"kind": "Your organization", "text": "Example Corp"}]
    case.confirm(named, 422)
    kept = case.edit(named, title="Export for Example Corp", keep=["Example Corp"])
    assert kept["keep"] == ["Example Corp"]
    opened = case.enter_code(case.confirm(kept))
    assert opened["status"] == "opened" and opened["keep"] == ["Example Corp"]
    assert case.row(draft).review["keep"] == ["Example Corp"]
    assert case.github.issues[101]["title"] == "Export for Example Corp"
    assert len(case.github.writes()) == 1


# -- a pull request ---------------------------------------------------------


def test_pull_request_needs_two_approvals_and_publishes_the_approved_files(
    case: Case,
) -> None:
    """The run sees public input only. The person sees the change, then it goes."""
    github, worker = case.github, case.worker
    draft = case.draft(kind="pull", via="person")
    assert draft["funding"] == {
        "mode": "cloud",
        "publish": True,
        "path": "person",
        "where": "Local runner",
        "model": "Example model",
        "ceiling": "2.00",
        "pays": "installation",
        "estimate": None,
        "blocked": None,
    }
    assert not worker.jobs and not github.calls
    ready = case.confirm(draft)
    assert ready["status"] == "change_ready" and ready["revision"] != draft["revision"]
    assert case.reserved and str(case.reserved[0][1]) == "2.00"
    # Recorded input to the run: the approved words and the fixed commit.
    job = worker.jobs[0]
    assert asdict(job) == dict(
        key=job.key,
        kind="pull",
        title=draft["title"],
        body=draft["body"],
        repository="preloop/preloop",
        commit=HEAD,
    )
    assert worker.started[0]["egress"] == (*public.PUBLIC_HOSTS, "models.example")
    change = ready["change"]
    assert [item["path"] for item in change["files"]] == [FILE]
    assert "-export const total = 0" in change["files"][0]["diff"]
    assert "+export const total = 1" in change["files"][0]["diff"]
    assert change["files"][0]["new"] is False
    # Nothing is public yet: public reads only, and no person's token.
    assert not github.writes() and not any(call.authorized for call in github.calls)
    waiting = case.confirm(ready)
    assert waiting["status"] == "authorizing" and not github.writes()
    opened = case.enter_code(waiting)
    assert opened["status"] == "opened" and opened["change"] is None
    assert opened["url"] == "https://github.com/preloop/preloop/pull/101"
    assert opened["fork"] == "octo-person/preloop"
    assert opened["branch"] == job.branch
    pull = github.pulls[101]
    assert (pull["title"], pull["body"]) == (draft["title"], draft["body"])
    assert pull["head"]["repo"]["full_name"] == "octo-person/preloop"
    commit = github.commits[pull["head"]["sha"]]
    assert commit["parents"] == [{"sha": HEAD}]
    assert github.trees[commit["tree"]["sha"]] == {
        FILE: public.blob_id("export const total = 1\n")
    }
    # The files were discarded once they were public.
    stored = case.row(draft).result
    assert stored["prepared"] == {"digest": stored["files_digest"], "keep": []}
    assert len(worker.jobs) == 1 and len(github.pulls) == 1


def test_the_authorisation_reaches_only_the_destination_and_the_persons_fork(
    case: Case,
) -> None:
    """The person's grant is used on nothing but their fork and the destination.

    GitHub confines an app's user token to repositories where the app is
    installed. The server does not rely on that alone: it never asks for
    anything else. GitHub's side is scripted here from its documentation.
    """
    github = case.github
    opened = case.enter_code(case.confirm(case.confirm(case.draft(kind="pull"))))
    assert opened["status"] == "opened"
    allowed = (
        "/user",
        "/repos/preloop/preloop",
        "/repos/octo-person/preloop",
    )
    used = [call.path for call in github.calls if call.authorized]
    assert used
    for path in used:
        assert path.startswith("/user/installations") or any(
            path == root or path.startswith(root + "/") for root in allowed
        ), path
    # The only writes: the branch on the person's fork, then the pull request.
    written = [call.path for call in github.writes()]
    assert written[-1] == "/repos/preloop/preloop/pulls"
    assert all(path.startswith("/repos/octo-person/preloop/") for path in written[:-1])
    # Where the app is not installed GitHub refuses, and nothing is opened.
    github.on_destination = False
    again = case.draft(kind="issue", via="person", title="Another request")
    refused = case.enter_code(case.confirm(again))
    assert refused["refusal"]["reason"] == "not_allowed"
    assert refused["status"] == "draft" and not github.issues


def test_nothing_is_public_without_the_second_approval(case: Case) -> None:
    """A finished run publishes nothing. Its files are discarded at expiry."""
    ready = case.confirm(case.draft(kind="pull", via="person"))
    assert ready["status"] == "change_ready"
    case.check(ready)
    assert not case.github.writes()
    row = case.row(ready)
    assert row.result["prepared"]["files"]
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    case.confirm(ready, 409)
    gone = case.read(ready)
    assert gone["status"] == "expired" and gone["change"] is None
    assert "files" not in case.row(ready).result["prepared"]
    assert not case.github.writes() and not case.github.refs


def test_a_person_can_discard_a_prepared_change(case: Case) -> None:
    """Discarding removes the files and publishes nothing."""
    ready = case.confirm(case.draft(kind="pull", via="person"))
    done = case.client.post(
        BASE + "/drafts/" + ready["id"] + "/cancel",
        json={"revision": ready["revision"]},
    )
    assert done.json() == {"status": "discarded"}
    assert case.read(ready)["change"] is None
    assert case.confirm(ready)["status"] == "discarded"
    assert not case.github.writes() and not case.github.device_codes()


def test_one_changed_byte_in_text_or_file_needs_a_new_review(case: Case) -> None:
    """Neither an old revision nor a changed row can be published."""
    draft = case.draft(kind="issue", via="person")
    edited = case.edit(draft, description=str(WORDS["description"]) + "!")
    case.confirm(draft, 409)
    row = case.row(draft)
    row.review = {**row.review, "body": row.review["body"] + "?"}
    case.fx.db.commit()
    case.confirm(edited, 409)
    ready = case.confirm(case.draft(kind="pull", via="person"))
    row = case.row(ready)
    change = dict(row.result["prepared"])
    change["files"] = [[FILE, "export const total = 2\n"]]
    change["digest"] = public.files_digest(tuple(map(tuple, change["files"])))
    row.result = {**row.result, "prepared": change}
    case.fx.db.commit()
    case.confirm(ready, 409)
    assert not case.github.writes() and not case.github.issues


def test_the_run_gets_the_description_and_the_commit_and_nothing_else(
    case: Case,
) -> None:
    """A run that had a tool, a credential or another host offers no change."""
    from fastapi.testclient import TestClient

    fx, worker = case.fx, case.worker
    fields = set(asdict(public.PublicRequest("k", "pull", "t", "b")))
    assert fields == {"key", "kind", "title", "body", "repository", "commit"}
    # What a run holds opens nothing: no account data and no Preloop tool.
    bare = TestClient(fx.app)
    job = public.PublicRequest(uuid4().hex, "pull", "t", "b", commit=HEAD)
    for secret in (job.key, HEAD):
        headers = {"Authorization": "Bearer " + secret}
        assert bare.get("/api/v1/agent/eligibility", headers=headers).status_code in {
            401,
            403,
        }
        assert bare.get(BASE + "/" + str(uuid4()), headers=headers).status_code in {
            401,
            403,
        }
    for statement in (
        replace(worker.isolation, tools=("preloop_call",)),
        replace(worker.isolation, credentials=("account",)),
        replace(worker.isolation, egress=("internal.example",)),
        replace(worker.isolation, inputs=(*public.INPUTS, "conversation")),
        None,
    ):
        worker.isolation = statement  # type: ignore[assignment]
        failed = case.confirm(case.draft(kind="pull", via="person"))
        assert failed["status"] == "failed" and failed["change"] is None
        assert failed["refusal"] == {"reason": "isolation"}
        row = case.row(failed)
        row.result = {**row.result, "run_at": None}
        journal.save(fx.db, row)
        fx.db.commit()
    worker.isolation = public.Isolation(
        inputs=public.INPUTS, egress=("pypi.org", "models.example")
    )
    assert case.confirm(case.draft(kind="pull", via="person"))["status"] == (
        "change_ready"
    )
    assert not case.github.writes()


@pytest.mark.parametrize(
    ("path", "content"),
    [
        (".github/workflows/ci.yml", "on: push\n"),
        ("pyproject.toml", "[project]\n"),
        ("frontend/package.json", "{}\n"),
        ("backend/preloop/models/alembic/versions/new.py", "revision = 'x'\n"),
        (FILE, "export const owner = 'fixture-private-42'\n"),
        (FILE, "const key = 'ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2 + "'\n"),
        (FILE, "// see /Users/someone/notes\n"),
        ("../outside.ts", "export {}\n"),
    ],
)
def test_unsafe_files_are_rejected_before_the_second_approval(
    case: Case, path: str, content: str
) -> None:
    """A workflow, dependency or migration file, or a private word, ends it."""
    crud_account.get(
        case.fx.db, id=case.fx.user.account_id
    ).organization_name = "fixture-private-42"  # type: ignore[union-attr]
    case.fx.db.commit()
    case.worker.result = public.RunReceipt("", "ready", ((path, content),), True)
    failed = case.confirm(case.draft(kind="pull", via="person"))
    assert failed["status"] == "failed" and failed["change"] is None
    assert failed["refusal"] == {"reason": "checks"}
    assert case.confirm(failed)["status"] == "failed"
    assert not case.github.writes() and not case.github.device_codes()
    # The attempt was made, so it is charged.
    assert case.settled[-1][2] is True


def test_only_added_lines_are_scanned_and_names_need_a_tick(case: Case) -> None:
    """What is already public passes. A name the change adds is asked about."""
    from preloop.models.crud import crud_flow
    from preloop.models.schemas.flow import FlowCreate

    fx = case.fx
    crud_flow.create(
        fx.db,
        flow_in=FlowCreate(
            trigger_event_source=None,
            name="Harbor digest",
            prompt_template="Report",
            agent_type="opencode",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        ),
        account_id=fx.user.account_id,
    )
    case.github.source[FILE] = "// see /Users/someone/notes\nexport const a = 0\n"
    case.worker.result = public.RunReceipt(
        "",
        "ready",
        ((FILE, "// see /Users/someone/notes\nexport const a = 'Harbor digest'\n"),),
        True,
    )
    ready = case.confirm(case.draft(kind="pull", via="person"))
    assert ready["status"] == "change_ready"
    assert ready["change"]["flagged"] == [
        {"kind": "A flow in your account", "text": "Harbor digest", "path": FILE}
    ]
    case.confirm(ready, 422)
    kept = case.client.put(
        BASE + "/drafts/" + ready["id"],
        json=dict(
            title=ready["title"],
            description=ready["description"],
            kind="pull",
            via="person",
            keep=["Harbor digest", "Not in it"],
            revision=ready["revision"],
        ),
    ).json()
    assert kept["change"]["keep"] == ["Harbor digest"]
    assert kept["revision"] != ready["revision"]
    case.confirm(ready, 409)
    assert case.enter_code(case.confirm(kept))["status"] == "opened"


def test_missing_fork_or_installation_is_a_step_and_nothing_is_opened(
    case: Case,
) -> None:
    """Each missing step is named. The approved change waits for another try."""
    github = case.github
    ready = case.confirm(case.draft(kind="pull", via="person"))
    fork, github.fork = github.fork, None
    refused = case.enter_code(case.confirm(ready))
    assert refused["status"] == "change_ready" and refused["change"]["files"]
    assert refused["refusal"] == {"reason": "steps", "steps": ["fork", "install"]}
    github.fork, github.on_fork = fork, False
    refused = case.enter_code(case.confirm(refused))
    assert refused["refusal"] == {"reason": "steps", "steps": ["install"]}
    github.on_fork, github.fork_has_commit = True, False
    refused = case.enter_code(case.confirm(refused))
    assert refused["refusal"] == {"reason": "steps", "steps": ["sync"]}
    assert not github.writes() and not github.refs and not github.pulls
    github.fork_has_commit = True
    opened = case.enter_code(case.confirm(refused))
    assert opened["status"] == "opened" and opened["refusal"] is None
    # Four authorisations were asked for, one publication was made.
    assert len(github.pulls) == 1 and len(case.worker.jobs) == 1


def test_ceiling_and_limits_refuse_before_anything_starts(case: Case) -> None:
    """Each bound is quoted with its reason and stops the confirmation."""
    github, worker = case.github, case.worker
    case.resources = replace(case.resources, budget_allowed=False)
    quoted = case.draft(kind="pull", via="person")
    assert quoted["funding"]["blocked"] == "ceiling"
    case.confirm(quoted, 409)
    case.resources = replace(case.resources, budget_allowed=True)
    # The hold itself fails although the quote said there was room.
    case.room = False
    case.confirm(case.draft(kind="pull", via="person"), 409)
    case.room = True
    assert not worker.jobs and not case.reserved and not github.calls
    # One pull request at a time.
    first = case.confirm(case.draft(kind="pull", via="person"))
    assert first["status"] == "change_ready"
    second = case.draft(kind="pull", via="person")
    assert second["funding"]["blocked"] == "open_pull"
    case.confirm(second, 409)
    assert len(worker.jobs) == 1
    # Two runs a day, counted even when the first was discarded.
    case.client.post(
        BASE + "/drafts/" + first["id"] + "/cancel",
        json={"revision": first["revision"]},
    )
    again = case.confirm(case.draft(kind="pull", via="person"))
    case.client.post(
        BASE + "/drafts/" + again["id"] + "/cancel",
        json={"revision": again["revision"]},
    )
    third = case.draft(kind="pull", via="person")
    assert third["funding"]["blocked"] == "daily_runs"
    case.confirm(third, 409)
    assert len(worker.jobs) == 2
    # Three issues a week.
    for _ in range(3):
        assert case.published("issue")["status"] == "opened"
    fourth = case.draft(kind="issue", via="person")
    assert fourth["funding"]["blocked"] == "weekly_issues"
    case.confirm(fourth, 409)
    assert len(github.issues) == 3
    # The person can still post that one on GitHub's own form.
    own = case.draft(kind="issue")
    assert own["path"] == "browser" and own["funding"]["blocked"] is None


def test_a_published_text_or_head_that_differs_shows_no_link(case: Case) -> None:
    """What differs from the approval is never linked and never sent again."""
    github = case.github
    github.store_body = "Something else"
    github.limited = True
    draft = case.draft(kind="issue", via="person")
    uncertain = case.enter_code(case.confirm(draft))
    assert uncertain["status"] == "publication_pending"
    assert uncertain["url"] is None and uncertain["number"] is None
    github.limited = False
    failed = case.later(uncertain)
    assert failed["status"] == "failed" and failed["url"] is None
    assert failed["refusal"] == {"reason": "mismatch"}
    case.check(failed)
    case.confirm(draft)
    assert len(github.issues) == 1
    github.store_body = None
    github.store_blob = "f" * 40
    ready = case.confirm(case.draft(kind="pull", via="person"))
    github.limited = True
    uncertain = case.enter_code(case.confirm(ready))
    assert uncertain["status"] == "publication_pending" and uncertain["url"] is None
    github.limited = False
    failed = case.later(uncertain)
    assert failed["status"] == "failed" and failed["url"] is None
    case.check(failed)
    assert len(github.pulls) == 1 and len(case.worker.jobs) == 1


def test_a_lost_answer_is_read_back_from_public_data_and_never_sent_again(
    case: Case,
) -> None:
    """After a timeout the issue is found by its exact text, with no token."""
    github = case.github
    github.lose.add("issue")
    github.limited = True
    pending = case.enter_code(case.confirm(case.draft(kind="issue", via="person")))
    assert pending["status"] == "publication_pending" and pending["url"] is None
    github.limited = False
    before = len(github.calls)
    opened = case.later(pending)
    assert opened["status"] == "opened" and opened["number"] == 101
    assert not any(call.authorized for call in github.calls[before:])
    github.lose.add("pull")
    ready = case.confirm(case.draft(kind="pull", via="person"))
    github.limited = True
    pending = case.enter_code(case.confirm(ready))
    assert pending["status"] == "publication_pending"
    github.limited = False
    before = len(github.calls)
    opened = case.later(pending)
    assert opened["status"] == "opened" and opened["url"].endswith("/pull/102")
    assert not any(call.authorized for call in github.calls[before:])
    assert len(github.issues) == len(github.pulls) == 1
    # Published, but the read-back was lost: it is not offered for a retry.
    for kind, lost in (("issue", "issue_read"), ("pull", "pull_read")):
        github.lose.add(lost)
        if kind == "pull":
            row = case.row(opened)
            row.status = "closed"
            case.fx.db.commit()
        again = case.draft(kind=kind, via="person", title="Another " + kind)
        if kind == "pull":
            again = case.confirm(again)
        github.limited = True
        pending = case.enter_code(case.confirm(again))
        assert pending["status"] == "publication_pending", kind
        github.limited = False
        assert case.later(pending)["status"] == "opened"
    assert len(github.issues) == len(github.pulls) == 2


def test_states_come_from_public_data_without_a_token(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closed, declined and merged are read publicly, and not too often."""
    github = case.github
    issue = case.published("issue")
    pull = case.published("pull")
    before, written = len(github.calls), len(github.writes())
    # A state just read is not read again at once.
    case.check(issue)
    assert len(github.calls) == before
    later = case.later

    github.issues[101].update(state="closed", state_reason="not_planned")
    assert later(issue)["status"] == "declined"
    # The author may edit their own words later. The link stays.
    github.issues[101].update(body="Edited on GitHub", state_reason="completed")
    closed = later(issue)
    assert closed["status"] == "closed" and closed["url"].endswith("/issues/101")
    github.pulls[102].update(
        state="closed",
        merged_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        merge_commit_sha="b" * 40,
    )
    assert later(pull)["status"] == "merged"
    assert not any(call.authorized for call in github.calls[before:])
    assert len(github.writes()) == written
    # While GitHub asks this server to wait, nothing changes and nothing breaks.
    github.limited = True
    github.pulls[102].update(state="open", merged_at=None)
    assert later(pull)["status"] == "merged"


def test_publishing_is_off_until_operator_and_account_turn_it_on(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without both switches an issue goes to GitHub's form and nothing else."""
    assert case.fx.state()["publish"] is True
    ready = case.draft(kind="issue", via="person")
    monkeypatch.delenv(contribution_app.SWITCH)
    state = case.fx.state()
    assert state["publish"] is False and state["publish_offered"] is False
    case.confirm(ready, 409)
    own = case.draft(kind="issue", via="person")
    assert own["path"] == "browser" and own["app"] is None
    assert own["body"] == own["description"]
    pull = case.draft(kind="pull", via="person")
    assert pull["funding"]["blocked"] == "publishing_off"
    case.confirm(pull, 409)
    monkeypatch.setenv(contribution_app.SWITCH, "true")
    assert case.fx.save(publish=False).status_code == 200
    state = case.fx.state()
    assert state["publish"] is False and state["publish_offered"] is True
    thread = case.fx.start()
    case.thread = thread
    assert case.draft(kind="issue", via="person")["path"] == "browser"
    # A setting that is not GitHub's own shape turns publishing off.
    monkeypatch.setenv(contribution_app.CLIENT_ID, "https://evil.example")
    assert contribution_app.app() is None
    assert not case.github.calls and not case.worker.jobs


def test_the_destination_is_configuration(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator points a test installation at a scratch repository."""
    monkeypatch.setenv(public.DESTINATION, "octo-org/scratch")
    case.github.repository = "octo-org/scratch"
    case.github.fork = "octo-person/scratch"
    draft = case.draft(kind="issue", via="person")
    assert draft["repository"] == "octo-org/scratch"
    opened = case.enter_code(case.confirm(draft))
    assert opened["url"] == "https://github.com/octo-org/scratch/issues/101"
    pull = case.published("pull")
    assert pull["url"] == "https://github.com/octo-org/scratch/pull/102"
    assert pull["fork"] == "octo-person/scratch"
    assert all("preloop/preloop" not in call.path for call in case.github.calls)
    # A review made for one destination is not published to another.
    stale = case.draft(kind="issue", via="person")
    monkeypatch.delenv(public.DESTINATION)
    case.confirm(stale, 422)
    monkeypatch.setenv(public.DESTINATION, "not a repository")
    assert public.destination() == public.REPOSITORY


def test_the_refresh_token_is_never_bound(case: Case) -> None:
    """Only the access token leaves the answer, inside a grant that hides it."""
    import pickle

    import httpx

    github = case.github
    known = contribution_app.app()
    assert known
    with github.client() as http:
        waiting = contribution_app.begin(known, http, datetime.now(UTC), SECRET)
        assert github.device not in json.dumps(waiting)
        assert contribution_app.shown(waiting) == {
            key: waiting[key]
            for key in ("user_code", "verification_uri", "expires_at", "interval")
        }
        soon = datetime.now(UTC) + timedelta(seconds=6)
        now = datetime.now(UTC)
        assert contribution_app.poll(known, waiting, http, now, SECRET) is None
        assert len(github.calls) == 1
        assert contribution_app.poll(known, waiting, http, soon, SECRET) is None
        github.entered = True
        soon += timedelta(seconds=6)
        grant = contribution_app.poll(known, waiting, http, soon, SECRET)
        assert grant and grant.client_id == known.client_id
        assert github.token not in repr(grant) + str(grant)
        # The token goes onto a request inside the connection, and only onto
        # one for GitHub's API.
        auth = grant.auth()
        assert github.token not in repr(auth) + str(auth)
        with pytest.raises(TypeError):
            pickle.dumps(auth)
        sent = http.build_request("GET", "https://api.github.com/user")
        assert next(auth.auth_flow(sent)).headers["Authorization"] == (
            "Bearer " + github.token
        )
        for elsewhere in ("https://github.com/x", "http://api.github.com/user"):
            other = http.build_request("GET", elsewhere)
            assert "authorization" not in next(auth.auth_flow(other)).headers
    with pytest.raises(TypeError):
        pickle.dumps(grant)
    assert list(grant.__slots__) == ["_token", "client_id"]
    assert not hasattr(grant, "headers")
    grant.drop()
    with pytest.raises(PermissionError):
        grant.auth()
    # An answer GitHub would never give is not turned into a code or a grant.
    bad = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"device_code": "x", "user_code": "<b>", "interval": -1}
            )
        )
    )
    with pytest.raises(OSError):
        contribution_app.begin(known, bad, datetime.now(UTC), SECRET)


def test_public_text_and_commits_carry_no_account_data(case: Case) -> None:
    """Branch names and commit messages are generic. The body ends as told."""
    opened = case.published("pull")
    row = case.row(opened)
    assert row.review["body"].endswith(LINE)
    assert opened["branch"].startswith("contribution-")
    for value in runs.private_words(case.fx.user, {"account": "Example"}):
        if value:
            assert value not in opened["branch"]
            assert value not in contribution_github.COMMIT_MESSAGE


def _monitor(case: Case, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Return the background pass, bound to the fixture's one transaction."""

    async def local(operation: Any) -> Any:
        return operation(case.fx.db)

    monkeypatch.setattr("preloop.services.db_executor.run_db_async", local)
    monkeypatch.setattr("preloop.services.contribution_status.IDLE", 0)
    check = monitor_check(case.fx.app)
    assert check
    return check


def _steps(case: Case, view: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """Read what the audit log says about one contribution, oldest first."""
    rows = case.fx.db.execute(
        text(
            "SELECT status, details->>'reason', details->>'number' FROM audit_log "
            "WHERE account_id = :account AND action = 'contribution.publish' "
            "AND resource_id = :id ORDER BY timestamp, id LIMIT 20"
        ),
        {"account": case.fx.user.account_id, "id": view["id"]},
    ).all()
    return [tuple(row) for row in rows]


def test_issues_that_wait_for_a_code_count_against_the_week(case: Case) -> None:
    """Confirming several drafts cannot pass the limit, nor can a race."""
    github = case.github
    for number in range(2):
        assert case.published("issue", title=f"Request {number}")["status"] == "opened"
    third = case.draft(kind="issue", via="person", title="Third request")
    fourth = case.draft(kind="issue", via="person", title="Fourth request")
    assert fourth["id"] != third["id"] and fourth["funding"]["blocked"] is None
    waiting = case.confirm(third)
    assert waiting["status"] == "authorizing"
    # The third holds the last place while GitHub waits for the code.
    case.confirm(fourth, 409)
    again = case.draft(kind="issue", via="person", title="Fifth request")
    assert again["funding"]["blocked"] == "weekly_issues"
    # Two confirmations at the same instant: both wait for a code.
    row = case.row(fourth)
    row.status, row.confirmed_at = "authorizing", datetime.now(UTC)
    row.result = {**row.result, "authorizing_at": datetime.now(UTC).isoformat()}
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    assert case.enter_code(waiting)["status"] == "opened"
    assert case.check(case.read(fourth))["authorization"]["user_code"]
    refused = case.enter_code(case.read(fourth))
    assert refused["status"] == "draft"
    assert refused["refusal"]["reason"] == "weekly_issues"
    assert len(github.issues) == 3
    assert [call.path for call in github.writes()].count(
        "/repos/preloop/preloop/issues"
    ) == 3


@pytest.mark.asyncio
async def test_an_authorisation_nobody_finished_is_cleared_in_the_background(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files and codes do not outlive their time when nobody comes back."""
    check = _monitor(case, monkeypatch)
    approved = case.confirm(case.confirm(case.draft(kind="pull", via="person")))
    assert approved["status"] == "authorizing"
    case.check(approved)
    assert case.row(approved).result["grant"]
    await check()
    assert case.row(approved).result["prepared"]["files"]
    # The code ran out and nobody looked: back to the change, without it.
    row = case.row(approved)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    row.result = {**row.result, "grant": {**row.result["grant"], "expires_at": past}}
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    await check()
    row = case.row(approved)
    assert row.status == "change_ready" and "grant" not in row.result
    assert row.result["refusal"]["reason"] == "expired"
    # Approved again and left: after a day the files are gone as well.
    again = case.confirm(case.read(approved))
    assert again["status"] == "authorizing"
    row = case.row(approved)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    await check()
    row = case.row(approved)
    assert row.status == "expired"
    assert "files" not in row.result["prepared"] and "grant" not in row.result
    assert "diff" not in row.result["prepared"]
    # An issue whose code nobody entered stops holding a place of the week.
    waiting = case.confirm(case.draft(kind="issue", via="person"))
    row = case.row(waiting)
    row.result = {**row.result, "grant": {**row.result["grant"], "expires_at": past}}
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    await check()
    row = case.row(waiting)
    assert row.status == "draft" and row.result["refusal"]["reason"] == "expired"
    assert not case.github.writes()


@pytest.mark.asyncio
async def test_turning_publishing_off_keeps_reading_and_discarding(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only new publications stop. What is public is still followed."""
    check = _monitor(case, monkeypatch)
    github = case.github
    issue = case.published("issue")
    ready = case.confirm(case.draft(kind="pull", via="person"))
    assert ready["status"] == "change_ready"
    monkeypatch.setenv(contribution_app.SWITCH, "false")
    assert contribution_app.app() is None and contribution_app.reader()
    monkeypatch.setattr(contribution_github, "_quiet_until", 0.0)
    monkeypatch.setattr(contribution_github, "_listing", None)
    github.issues[101].update(state="closed", state_reason="completed")
    row = case.row(ready)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    journal.save(case.fx.db, row)
    seen = case.row(issue)
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    seen.result = {**seen.result, "observed_at": old}
    journal.save(case.fx.db, seen)
    case.fx.db.commit()
    before = len(github.writes())
    await check()
    assert case.row(issue).status == "closed"
    assert case.row(ready).status == "expired"
    assert "files" not in case.row(ready).result["prepared"]
    # Nothing new can be published meanwhile.
    off = case.draft(kind="issue", via="person", title="While it is off")
    assert off["path"] == "browser"
    assert len(github.writes()) == before
    assert not any(call.authorized for call in github.calls[-3:])


def test_the_audit_log_tells_an_attempt_from_a_publication(case: Case) -> None:
    """Success is recorded only once what is public was read back."""
    github = case.github
    opened = case.published("issue")
    assert _steps(case, opened) == [
        ("pending", None, None),
        ("success", None, "101"),
    ]
    # GitHub refuses: an attempt and a refusal, and no success.
    github.on_destination = False
    refused = case.enter_code(
        case.confirm(case.draft(kind="issue", via="person", title="Refused one"))
    )
    assert refused["refusal"]["reason"] == "not_allowed"
    assert _steps(case, refused) == [
        ("pending", None, None),
        ("refused", "not_allowed", None),
    ]
    # What is public differs from what was approved: a failure, no success.
    github.on_destination = True
    github.store_body = "Something else"
    github.limited = True
    lost = case.enter_code(
        case.confirm(case.draft(kind="issue", via="person", title="Changed one"))
    )
    assert lost["status"] == "publication_pending"
    github.limited = False
    assert case.later(lost)["status"] == "failed"
    assert _steps(case, lost) == [
        ("pending", None, None),
        ("failed", "mismatch", None),
    ]
    for step in _steps(case, opened) + _steps(case, refused) + _steps(case, lost):
        assert github.token not in json.dumps(step)
