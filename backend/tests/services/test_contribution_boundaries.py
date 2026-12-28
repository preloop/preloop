"""What publishing as the person holds to at its edges.

Who publishes, what an error report may hold, what the person is told when
GitHub shows something else, how often public data is read, and what a
prepared change may contain. A scripted GitHub and a fake runner throughout.
"""

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport
from sqlalchemy import event, text

from preloop.models import models
from preloop.models.crud import access_request, contribution as journal
from preloop.services import (
    agent_answer,
    contribution_app,
    contribution_github,
    contribution_publisher as public,
    contribution_run as runs,
    contribution_text,
)
from preloop.services.contribution_status import monitor_check
from preloop.utils import encryption
from preloop.utils.sentry_filters import event_scrubber, sentry_before_send
from tests.services.contribution_case import BASE, FILE, LOGIN, SECRET, WORDS, Case
from tests.services.test_agent_injection import Fixture, rig  # noqa: F401

ISSUES = "/repos/preloop/preloop/issues"


@pytest.fixture
def case(rig: Fixture, monkeypatch: pytest.MonkeyPatch) -> Case:  # noqa: F811
    """One account that turned publishing on, on an installation that offers it."""
    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    return Case(rig, monkeypatch)


def _age(case: Case, view: dict[str, Any], **moved: timedelta) -> None:
    """Move moments recorded on a row into the past."""
    row = case.row(view)
    now = datetime.now(UTC)
    row.result = {
        **row.result,
        **{key: (now - by).isoformat() for key, by in moved.items()},
    }
    journal.save(case.fx.db, row)
    case.fx.db.commit()


def _monitor(case: Case, monkeypatch: pytest.MonkeyPatch, idle: int = 0) -> Any:
    """Return the background pass, bound to the fixture's one transaction."""

    async def local(operation: Any) -> Any:
        return operation(case.fx.db)

    monkeypatch.setattr("preloop.services.db_executor.run_db_async", local)
    monkeypatch.setattr("preloop.services.contribution_status.IDLE", idle)
    check = monitor_check(case.fx.app)
    assert check
    return check


# -- error reports ----------------------------------------------------------


class Reports:
    """Error reports with local variables, kept in memory and never sent."""

    def __init__(self, **options: Any) -> None:
        events = self.events = []  # type: ignore[var-annotated]

        class Memory(Transport):
            def capture_envelope(self, envelope: Any) -> None:
                events.extend(item.payload.json for item in envelope.items)

            def flush(self, timeout: float, callback: Any = None) -> None:
                return None

            def kill(self) -> None:
                return None

        self.client = sentry_sdk.Client(
            dsn="https://public@reports.invalid/1",
            transport=Memory,
            default_integrations=False,
            auto_enabling_integrations=False,
            attach_stacktrace=True,
            **options,
        )

    def error(self, exc: BaseException) -> None:
        """Report an exception the way an uncaught one is reported."""
        with sentry_sdk.new_scope() as scope:
            scope.set_client(self.client)
            scope.capture_exception(exc)

    def stack(self) -> None:
        """Report every frame of the calling thread, with its variables."""
        with sentry_sdk.new_scope() as scope:
            scope.set_client(self.client)
            scope.capture_message("on the way to GitHub")

    def text(self) -> str:
        """Return everything that would have been sent."""
        return json.dumps(self.events, default=str)


def _secrets(case: Case) -> tuple[str, str, str]:
    github = case.github
    return github.token, github.refresh, github.device


@pytest.mark.parametrize(
    "broken",
    [
        "POST github.com/login/device/code",
        "POST github.com/login/oauth/access_token",
        "GET api.github.com/user",
        "POST api.github.com" + ISSUES,
        "GET api.github.com" + ISSUES + "/101",
    ],
)
def test_an_unexpected_failure_reports_no_token_and_no_code(
    case: Case, broken: str
) -> None:
    """Whatever breaks inside a call to GitHub, no report carries a secret."""
    github = case.github
    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())
    github.crash.add(broken)
    view = case.draft(kind="issue", via="person")
    for step in (case.confirm, case.enter_code, case.check):
        try:
            view = step(view)
        except AssertionError:
            raise
        except Exception as exc:  # noqa: BLE001 - what a server would report
            reports.error(exc)
    sent = reports.text()
    for secret in _secrets(case):
        assert secret not in sent
    # The failure is an answer GitHub did not give, not a crash of the request.
    assert reports.events == []
    assert len(github.issues) <= 1


@pytest.mark.parametrize("kind", ["issue", "pull"])
def test_no_frame_on_the_way_to_github_holds_a_secret(case: Case, kind: str) -> None:
    """Every frame of every request, reported with its variables: no secret.

    The default scrubbing is used here, which looks at names on the top
    level only, so this holds without the wider scrubbing the server adds.
    """
    github = case.github
    reports = Reports()
    github.probe = reports.stack
    opened = case.published(kind)
    assert opened["status"] == "opened"
    github.probe = None
    assert len(reports.events) == len(github.calls) > 5
    sent = reports.text()
    assert "contribution_github" in sent and "contribution_app" in sent
    for secret in _secrets(case):
        assert secret not in sent


def test_a_failure_while_the_token_is_held_reports_nothing_of_it(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error after the publication passes the frames that hold the grant."""
    from preloop.services import contribution_status

    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("after the publication")

    monkeypatch.setattr(contribution_status, "record", broken)
    waiting = case.confirm(case.draft(kind="issue", via="person"))
    case.github.entered = True
    case.due(waiting)
    with pytest.raises(RuntimeError) as caught:
        case.client.post(BASE + "/" + waiting["id"] + "/check", headers=case.key())
    reports.error(caught.value)
    sent = reports.text()
    assert "_publish" in sent and "authorize" in sent
    for secret in (*_secrets(case), SECRET):
        assert secret not in sent


def test_requests_to_github_use_no_proxy_setting_of_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person's authorisation travels on a connection this server opened."""
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    with contribution_app.client() as http:
        assert http._trust_env is False and http.follow_redirects is False
        # No route through a proxy was set up for any address.
        assert not http._mounts


def test_error_reports_are_scrubbed_at_every_depth() -> None:
    """A credential inside a dictionary in a local variable is not reported."""
    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())

    def fails() -> None:
        headers = {"Authorization": "Bearer ghu_" + "A1b" * 12}  # noqa: F841
        nested = {"request": {"device_code": "device-" + "7c" * 20}}  # noqa: F841
        answer = {"access_token": "ghu_" + "C3d" * 12}  # noqa: F841
        raise RuntimeError("anything")

    with pytest.raises(RuntimeError) as caught:
        fails()
    reports.error(caught.value)
    sent = reports.text()
    assert "RuntimeError" in sent
    for secret in ("ghu_" + "A1b" * 12, "device-" + "7c" * 20, "ghu_" + "C3d" * 12):
        assert secret not in sent


# -- who publishes ----------------------------------------------------------


def test_github_naming_another_account_publishes_nothing(case: Case) -> None:
    """The account approved in the review is the only one that can publish."""
    github = case.github
    draft = case.draft(kind="issue", via="person")
    assert draft["publish_as"] == LOGIN
    waiting = case.confirm(draft)
    # Somebody else entered the code on GitHub.
    github.user = {"id": 99, "login": "somebody-else"}
    refused = case.enter_code(waiting)
    assert refused["status"] == "draft" and refused["url"] is None
    assert refused["refusal"] == {
        "reason": "other_account",
        "steps": [],
        "login": "somebody-else",
    }
    assert not github.writes() and not github.issues
    # The same review, with the right account, still publishes.
    github.user = {"id": 4242, "login": "Octo-Person"}
    assert case.enter_code(case.confirm(refused))["status"] == "opened"
    assert len(github.issues) == 1


def test_a_review_without_a_github_name_cannot_be_approved(case: Case) -> None:
    """Who publishes is part of the signed review, for a pull request too."""
    for name in ("", "not a name", "-dash", "dash-", "double--dash", "x" * 40):
        blank = case.draft(kind="issue", via="person", login=name)
        assert blank["publish_as"] is None
        case.confirm(blank, 422)
    assert case.github.calls == []
    named = case.edit(blank, login="@" + LOGIN)
    assert named["publish_as"] == LOGIN and named["revision"] != blank["revision"]
    # The person's own post on GitHub's form asks for nothing.
    own = case.draft(kind="issue", via="browser")
    assert own["publish_as"] is None and own["account"] is None
    assert case.confirm(own)["status"] == "handed_over"
    # A prepared change can still get its account, and is signed again.
    ready = case.confirm(case.draft(kind="pull", via="person", login="octo-other"))
    assert ready["status"] == "change_ready" and ready["publish_as"] == "octo-other"
    renamed = case.edit(ready, kind="pull", login=LOGIN)
    assert renamed["publish_as"] == LOGIN and renamed["revision"] != ready["revision"]
    assert case.enter_code(case.confirm(renamed))["status"] == "opened"


def test_a_changed_github_account_is_asked_about_again(case: Case) -> None:
    """The account of the last publication is remembered and a change confirmed."""
    github = case.github
    assert case.published("issue", title="First request")["login"] == LOGIN
    github.user = {"id": 77, "login": "octo-work"}
    draft = case.draft(
        kind="issue", via="person", title="Second request", login="octo-work"
    )
    assert draft["account"] == {"was": LOGIN, "changed": True, "accepted": False}
    case.confirm(draft, 422)
    draft = case.edit(draft, title="Second request", other_account=True)
    assert draft["account"]["accepted"] is True
    assert case.enter_code(case.confirm(draft))["login"] == "octo-work"
    # The same name with another account behind it is caught by its id.
    github.user = {"id": 78, "login": "octo-work"}
    third = case.draft(
        kind="issue", via="person", title="Third request", login="octo-work"
    )
    assert third["account"]["changed"] is False
    written = len(github.writes())
    refused = case.enter_code(case.confirm(third))
    assert refused["refusal"]["reason"] == "account_changed"
    assert len(github.writes()) == written
    again = case.edit(refused, title="Third request")
    assert again["account"] == {"was": "octo-work", "changed": True, "accepted": False}
    # A review without a name is offered the one of the last publication,
    # and a first one is offered none.
    offered = case.draft(kind="issue", via="person", title="Fourth", login=None)
    assert offered["publish_as"] == "octo-work"
    assert offered["account"]["changed"] is False


def test_a_first_review_has_no_name_until_the_person_gives_one(case: Case) -> None:
    """Nothing is approved for an account the person did not name."""
    draft = case.draft(kind="issue", via="person", login=None)
    assert draft["publish_as"] is None
    assert draft["account"] == {"was": None, "changed": False, "accepted": False}
    case.confirm(draft, 422)
    assert case.github.calls == []


def test_a_token_that_arrives_for_an_earlier_try_is_not_used(case: Case) -> None:
    """Cancel, change and approve again: the first authorisation publishes nothing."""
    github = case.github
    waiting = case.confirm(case.draft(kind="issue", via="person"))
    row = case.row(waiting)
    asked = (row.revision, row.result["grant"]["device"])
    known = contribution_app.app()
    assert known
    policy = case.host.resources
    grant = contribution_app.Grant(github.token, known.client_id)
    with github.client() as http:
        # The person started again in the meantime, with other words.
        stale = ("0" * 64, asked[1])
        runs._publish(case.fx.db, row.id, known, grant, http, policy, stale)
        assert not github.writes()
        # Or with the same words and a new code.
        other = (asked[0], "another-code")
        runs._publish(case.fx.db, row.id, known, grant, http, policy, other)
        assert not github.writes()
        assert case.row(waiting).status == "authorizing"
        runs._publish(case.fx.db, row.id, known, grant, http, policy, asked)
    assert len(github.issues) == 1


def test_only_the_tab_that_asked_for_the_code_can_go_on(case: Case) -> None:
    """The stored code opens with the tab's key and with nothing else."""
    github = case.github
    draft = case.draft(kind="issue", via="person")
    case.secret = None
    waiting = case.confirm(draft)
    # Without a key GitHub is not asked for a code at all.
    assert waiting["status"] == "authorizing" and waiting["authorization"] is None
    assert github.calls == []
    case.secret = SECRET
    waiting = case.check(waiting)
    assert waiting["authorization"]["user_code"] == github.code
    assert waiting["held"] is True and case.read(waiting)["held"] is None
    stored = case.row(waiting).result["grant"]["device"]
    inner = encryption.try_decrypt_value(stored)
    assert inner and github.device not in inner and github.device not in stored
    assert contribution_app.opens({"device": stored}, SECRET)
    assert not contribution_app.opens({"device": stored}, "x" * 43)
    github.entered = True
    asked = len(github.device_codes())
    for other in (None, "x" * 43):
        case.secret = other
        elsewhere = case.check(waiting)
        assert elsewhere["status"] == "authorizing"
        # A tab is told that it is not the one this waits for.
        assert elsewhere["held"] is (False if other else None)
    assert len(github.device_codes()) == asked and not github.writes()
    case.secret = SECRET
    assert case.check(waiting)["status"] == "opened"


def test_a_token_of_another_app_is_refused_before_an_issue_is_written(
    case: Case,
) -> None:
    """Where the authorisation can act is looked at before any write."""
    github = case.github
    github.other_app = True
    refused = case.enter_code(case.confirm(case.draft(kind="issue", via="person")))
    assert refused["status"] == "draft"
    assert refused["refusal"]["reason"] == "wrong_app"
    assert not github.writes() and not github.issues


# -- what GitHub shows afterwards -------------------------------------------


def test_a_title_is_brought_to_one_form_before_it_is_signed(case: Case) -> None:
    """Space around and inside a title cannot make a publication look wrong."""
    github = case.github
    github.trim_titles = True
    draft = case.draft(
        kind="issue",
        via="person",
        title="  Send   weekly reports\n to Teams ",
        description="\n\nChoose Teams.\n\n",
    )
    assert draft["title"] == "Send weekly reports to Teams"
    assert draft["description"] == "Choose Teams." and not draft["blocked"]
    opened = case.enter_code(case.confirm(draft))
    assert opened["status"] == "opened" and opened["url"].endswith("/issues/101")
    blank = case.client.post(
        BASE + "/drafts",
        json=dict(WORDS, title=" \n ", conversation_id=str(case.thread.id)),
    )
    assert blank.status_code == 422


def test_a_post_that_differs_is_shown_with_where_it_is(case: Case) -> None:
    """The number GitHub gave is kept, and the person is told where to look."""
    github = case.github
    github.store_body = "Something else"
    pending = case.enter_code(case.confirm(case.draft(kind="issue", via="person")))
    assert pending["status"] == "publication_pending" and pending["url"] is None
    assert pending["posted_url"] == "https://github.com/preloop/preloop/issues/101"
    assert case.row(pending).result["created"] == 101
    failed = case.later(pending)
    assert failed["status"] == "failed" and failed["url"] is None
    assert failed["refusal"] == {"reason": "mismatch"}
    assert failed["posted_url"] == "https://github.com/preloop/preloop/issues/101"
    assert len(github.issues) == 1 and len(github.writes()) == 1


def test_nothing_found_has_its_own_reason(case: Case) -> None:
    """A write that never arrived is not called a mismatch."""
    github = case.github
    waiting = case.confirm(case.draft(kind="issue", via="person"))
    github.crash.add("POST api.github.com" + ISSUES)
    pending = case.enter_code(waiting)
    assert pending["status"] == "publication_pending"
    assert pending["posted_url"] is None and not github.issues
    failed = case.later(pending)
    assert failed["status"] == "failed" and failed["url"] is None
    assert failed["refusal"] == {"reason": "not_found"}
    assert failed["posted_url"] is None and not github.issues
    # Nothing was published: no place in the week is taken, and it is not
    # the account of the person's last publication.
    fx = case.fx
    week = datetime.now(UTC) - timedelta(days=7)
    assert case.row(failed).published_at is None
    assert journal.issues_published(fx.db, fx.user, week) == 0
    assert journal.last_identity(fx.db, fx.user) is None
    # What GitHub did open and no longer shows was published all the same.
    github.crash.clear()
    opened = case.published("issue", title="Another request")
    assert opened["status"] == "opened"
    row = case.row(opened)
    del github.issues[opened["number"]]
    row.status, row.result = (
        runs.PENDING,
        {
            key: value
            for key, value in {**row.result, "created": opened["number"]}.items()
            if key not in ("forge_sequence", "forge_state", "number", "verified")
        },
    )
    journal.save(fx.db, row)
    fx.db.commit()
    gone = case.later(opened)
    assert gone["refusal"] == {"reason": "not_found"}
    assert journal.issues_published(fx.db, fx.user, week) == 1
    assert journal.last_identity(fx.db, fx.user) == (4242, LOGIN)


def test_a_fast_server_clock_still_finds_a_lost_answer(case: Case) -> None:
    """The search for a lost publication starts before the server's own time."""
    github = case.github
    github.clock = timedelta(minutes=-5)
    github.lose.add("issue")
    opened = case.enter_code(case.confirm(case.draft(kind="issue", via="person")))
    assert opened["status"] == "opened" and opened["number"] == 101
    assert len(github.issues) == 1


def test_a_file_the_run_did_not_change_is_left_out(case: Case) -> None:
    """Only files that differ are offered, approved and compared afterwards."""
    github, worker = case.github, case.worker
    same = "frontend/src/same.ts"
    github.source[same] = "export const same = 1\n"
    worker.result = public.RunReceipt(
        "",
        "ready",
        ((FILE, "export const total = 1\n"), (same, github.source[same])),
        True,
    )
    ready = case.confirm(case.draft(kind="pull", via="person"))
    assert ready["status"] == "change_ready"
    assert [item["path"] for item in ready["change"]["files"]] == [FILE]
    opened = case.enter_code(case.confirm(ready))
    assert opened["status"] == "opened" and opened["url"].endswith("/pull/101")
    # A run that changed nothing at all produced no change.
    worker.result = public.RunReceipt("", "ready", ((same, github.source[same]),), True)
    row = case.row(opened)
    row.status = "closed"
    row.result = {**row.result, "run_at": None}
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    nothing = case.confirm(case.draft(kind="pull", via="person", title="Again"))
    assert nothing["status"] == "failed" and nothing["refusal"] == {"reason": "run"}


# -- reading public data ----------------------------------------------------


def test_reads_become_rarer_as_a_publication_ages() -> None:
    """A new publication is read every few minutes, an old one a few times a day."""
    now = datetime.now(UTC)

    def wait(state: str | None, **age: float) -> int:
        published = (now - timedelta(**age)).isoformat()
        facts = {"forge_state": state, "published_at": published}
        return contribution_github.interval(facts, now)

    assert wait(None, minutes=1) == 30
    assert wait("opened", minutes=10) == 300
    assert wait("opened", hours=5) == 900
    assert wait("opened", days=3) == 3600
    assert wait("opened", days=30) == 6 * 3600
    assert wait("closed", minutes=10) == wait("declined", days=30) == 6 * 3600
    assert wait("merged", minutes=10) == 24 * 3600


def test_ten_open_publications_are_read_with_one_request(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One listing answers for every open item, whatever their number."""
    github = case.github
    monkeypatch.setattr(runs, "WEEKLY_ISSUES", 20)
    views = [case.published("issue", title=f"Request {n}") for n in range(9)]
    views.append(case.published("pull", title="A change"))
    assert [view["number"] for view in views] == list(range(101, 111))
    # They were opened a while ago, as far as GitHub's listing goes.
    for number in range(101, 111):
        github.touch(number)
        (github.issues.get(number) or github.pulls[number])["updated_at"] = (
            datetime.now(UTC) - timedelta(hours=1)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
    start = len(github.reads())
    # Just read: nothing is asked.
    for view in views:
        case.check(view)
    assert len(github.reads()) == start

    def wave() -> list[str]:
        """Five minutes later, every card is looked at once."""
        monkeypatch.setattr(contribution_github, "_listing", None)
        before = len(github.reads())
        for index, view in enumerate(views):
            _age(case, view, observed_at=timedelta(seconds=301 + index))
        for view in reversed(views):
            case.check(view)
        return [call.path for call in github.reads()[before:]]

    assert wave() == [ISSUES]
    github.touch(103, state="closed", state_reason="completed")
    assert wave() == [ISSUES]
    assert case.read(views[2])["status"] == "closed"
    # A pull request that changed costs one more read, for how it was merged.
    github.touch(
        110,
        state="closed",
        merged_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        merge_commit_sha="b" * 40,
    )
    assert wave() == [ISSUES, "/repos/preloop/preloop/pulls/110"]
    assert case.read(views[9])["status"] == "merged"
    assert [case.read(view)["status"] for view in views[:2]] == ["opened"] * 2
    # A publication not due yet is answered by the listing another one asked
    # for, so all of them end up read at the same moments.
    monkeypatch.setattr(contribution_github, "_listing", None)
    before = len(github.reads())
    github.touch(101, state="closed", state_reason="not_planned")
    _age(case, views[1], observed_at=timedelta(seconds=400))
    _age(case, views[0], observed_at=timedelta(seconds=100))
    case.check(views[1])
    assert case.check(views[0])["status"] == "declined"
    assert len(github.reads()) == before + 1
    assert not any(call.authorized for call in github.reads())


def test_an_operator_token_is_used_for_public_reads_only(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read-only token raises the limit and never goes anywhere else."""
    github = case.github
    token = "github_pat_" + "R7" * 20
    monkeypatch.setenv(contribution_app.READ_TOKEN, token)
    github.read_token = token
    opened = case.published("pull")
    assert opened["status"] == "opened"
    github.touch(101, state="closed")
    assert case.later(opened)["status"] == "closed"
    reading = [call for call in github.calls if call.reading]
    assert {call.path for call in reading} >= {
        "/repos/preloop/preloop/commits/HEAD",
        ISSUES,
    }
    assert all(
        call.host == "api.github.com" and call.method == "GET" for call in reading
    )
    # What the person authorised carried the person's token and no other.
    assert all(not call.reading for call in github.writes())
    assert sum(call.authorized for call in github.calls) > 3
    # A token GitHub does not accept is dropped, and reading goes on without.
    github.read_token = None
    github.touch(101, state="open")
    assert case.later(opened)["status"] == "opened"
    assert contribution_github._read_token_refused is True
    # A value that is not a token is never sent.
    monkeypatch.setenv(contribution_app.READ_TOKEN, "Bearer something else")
    assert contribution_app.reading() is None


# -- limits -----------------------------------------------------------------


def test_drafts_do_not_hide_what_was_published_from_the_limits(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The week's issues and the day's runs are counted, however many drafts."""
    fx = case.fx
    for number in range(3):
        assert case.published("issue", title=f"Request {number}")["status"] == "opened"
    now = datetime.now(UTC)
    for _ in range(journal.MAX_WAITING + 200):
        fx.db.add(
            models.Contribution(
                id=uuid4(),
                account_id=fx.user.account_id,
                user_id=fx.user.id,
                conversation_id=case.thread.id,
                status="draft",
                review={},
                revision="",
                expires_at=now,
            )
        )
    fx.db.commit()
    monkeypatch.setattr(runs, "DAILY_DRAFTS", 10_000)
    fourth = case.draft(kind="issue", via="person", title="Fourth request")
    assert fourth["funding"]["blocked"] == "weekly_issues"
    case.confirm(fourth, 409)
    assert len(case.github.issues) == 3
    assert journal.issues_published(fx.db, fx.user, now - timedelta(days=7)) == 3
    assert journal.issues_published(fx.db, fx.user, now) == 0
    assert journal.runs_started(fx.db, fx.user, now - timedelta(days=1)) == 0


def test_a_person_starts_a_bounded_number_of_drafts_a_day(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each draft is a row. Editing one is not another draft."""
    monkeypatch.setattr(runs, "DAILY_DRAFTS", 3)
    drafts = [case.draft(kind="issue", title=f"Draft {n}") for n in range(3)]
    for _ in range(5):
        drafts[0] = case.edit(drafts[0], title="Changed")
    refused = case.client.post(
        BASE + "/drafts", json=dict(WORDS, conversation_id=str(case.thread.id))
    )
    assert refused.status_code == 429
    assert refused.json()["detail"] == runs.DRAFTS
    # The agent's drafts count against the same day.
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        runs.room(case.fx.db, case.fx.user)
    assert caught.value.status_code == 429


def _assert_index_serves(
    case: Case,
    read: Callable[[], object],
    index: str,
    *bounds: str,
) -> None:
    """Check that the intended index can serve the captured CRUD statement."""
    db = case.fx.db
    seen: list[tuple[str, Any]] = []
    connection = db.connection()

    def note(conn: Any, cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        seen.append((statement, parameters))

    event.listen(connection, "before_cursor_execute", note)
    try:
        read()
    finally:
        event.remove(connection, "before_cursor_execute", note)
    assert len(seen) == 1, seen

    statement, parameters = seen[0]
    savepoint = connection.begin_nested()
    try:
        # Tiny fixtures make competing scans nearly equal in cost. Leave only
        # the intended index visible. regclass renders a quoted SQL identifier.
        competitors = (
            connection.execute(
                text("""
                SELECT i.indexrelid::regclass::text
                FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                WHERE i.indrelid = 'contribution'::regclass
                  AND NOT i.indisprimary AND c.relname <> :index
            """),
                {"index": index},
            )
            .scalars()
            .all()
        )
        for competitor in competitors:
            connection.exec_driver_sql(f"DROP INDEX {competitor}")
        connection.exec_driver_sql(
            "ALTER TABLE contribution DROP CONSTRAINT contribution_pkey"
        )
        connection.exec_driver_sql("SET LOCAL enable_seqscan = off")
        connection.exec_driver_sql("SET LOCAL enable_bitmapscan = off")
        plan = connection.exec_driver_sql(
            "EXPLAIN (FORMAT JSON) " + statement, parameters
        ).scalar_one()[0]["Plan"]
    finally:
        savepoint.rollback()

    # These are single-table statements. Follow the path through Aggregate or
    # Limit to the scan, and check its actual index condition, not its Filter.
    scan = plan
    while len(scan.get("Plans", [])) == 1:
        scan = scan["Plans"][0]
    assert scan["Node Type"] in ("Index Scan", "Index Only Scan"), (index, plan)
    assert scan["Index Name"] == index, plan
    for bound in bounds:
        assert bound in scan.get("Index Cond", ""), (bound, plan)
    if not bounds:
        # The first watch page has no cursor bound. Its partial index must
        # deliver rows in order directly to LIMIT.
        assert plan["Node Type"] == "Limit" and plan["Plans"] == [scan], plan


def test_each_count_and_the_background_pass_has_its_index(case: Case) -> None:
    """Every new statement is bounded by an index made for it."""
    fx = case.fx
    opened = case.published("issue")
    cursor = case.row(opened).id
    week = datetime.now(UTC) - timedelta(days=7)
    owner = ("account_id =", "user_id =")
    _assert_index_serves(
        case,
        lambda: journal.issues_published(fx.db, fx.user, week),
        "ix_contribution_published",
        *owner,
        "published_at >",
    )
    _assert_index_serves(
        case,
        lambda: journal.runs_started(fx.db, fx.user, week),
        "ix_contribution_run",
        *owner,
        "run_at >",
    )
    for read in (journal.drafts_started, journal.waiting):
        _assert_index_serves(
            case,
            partial(read, fx.db, fx.user, week),
            "ix_contribution_owner",
            *owner,
            "updated_at >=",
        )
    _assert_index_serves(
        case,
        lambda: journal.observations(fx.db, None, 32),
        "ix_contribution_watched",
    )
    _assert_index_serves(
        case,
        lambda: journal.observations(fx.db, cursor, 32),
        "ix_contribution_watched",
        "id >",
    )
    _assert_index_serves(
        case,
        lambda: journal.last_identity(fx.db, fx.user),
        "ix_contribution_published",
        *owner,
    )
    assert journal.last_identity(fx.db, fx.user) == (4242, LOGIN)


# -- the background pass ----------------------------------------------------


@pytest.mark.asyncio
async def test_the_background_pass_rests_while_nothing_is_watched(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drafts are not looked at, and an empty look is not repeated at once."""
    looked: list[Any] = []
    real = journal.observations

    def spy(*args: Any) -> Any:
        looked.append(args)
        return real(*args)

    monkeypatch.setattr(journal, "observations", spy)
    check = _monitor(case, monkeypatch, idle=300)
    case.draft(kind="issue", via="person")
    for _ in range(5):
        await check()
    assert len(looked) == 1 and case.github.calls == []
    # With something to watch it works again once the rest is over.
    opened = case.published("issue")
    assert opened["status"] == "opened"
    working = _monitor(case, monkeypatch, idle=0)
    await working()
    await working()
    assert len(looked) == 3


@pytest.mark.asyncio
async def test_a_run_that_never_starts_stops_holding_its_place(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approved run nobody could start ends, and frees the person's place."""
    github = case.github
    check = _monitor(case, monkeypatch)
    # The starting commit cannot be read, so nothing is sent to the runner.
    github.limited = True
    stuck = case.confirm(case.draft(kind="pull", via="person"))
    assert stuck["status"] == "confirmed" and not case.worker.jobs
    blocked = case.draft(kind="pull", via="person", title="Another change")
    assert blocked["funding"]["blocked"] == "open_pull"
    await check()
    assert case.row(stuck).status == "confirmed"
    _age(case, stuck, run_at=timedelta(minutes=runs.START_MINUTES + 1))
    await check()
    ended = case.read(stuck)
    assert ended["status"] == "failed" and ended["refusal"] == {"reason": "not_started"}
    assert case.settled == [(case.row(stuck).id, None, False)]
    assert not case.worker.jobs
    # A run that was sent and never came back ends after a day, as started.
    github.limited = False
    monkeypatch.setattr(contribution_github, "_quiet_until", 0.0)
    case.worker.timeout = True
    lost = case.confirm(case.draft(kind="pull", via="person", title="Lost run"))
    assert lost["status"] == "confirmed" and len(case.worker.jobs) == 1
    _age(case, lost, run_at=timedelta(hours=runs.CHANGE_HOURS + 1))
    await check()
    assert case.read(lost)["refusal"] == {"reason": "run"}
    assert case.settled[-1] == (case.row(lost).id, None, True)
    again = case.draft(kind="pull", via="person", title="Another change")
    assert again["funding"]["blocked"] != "open_pull"


# -- the rolling deploy -----------------------------------------------------


def test_a_new_draft_can_be_read_by_the_previous_release(case: Case) -> None:
    """Two keys the previous release reads are still written, empty."""
    for draft in (
        case.draft(kind="issue"),
        case.draft(kind="issue", via="person"),
        case.draft(kind="pull", via="person"),
    ):
        review = case.row(draft).review
        assert review["credit"] is None and review["bot"] is None
    # The ledger the previous release reads stays until the release after.
    db = case.fx.db
    assert db.scalar(text("SELECT to_regclass('contribution_quota')")) is not None
    from pathlib import Path

    import preloop.models as package

    script = (
        Path(str(package.__file__)).parent
        / "alembic"
        / "versions"
        / "publish_as_person.py"
    )
    assert "drop" not in script.read_text().lower().split("def downgrade")[0]


# -- a prepared change ------------------------------------------------------


def test_a_two_thousand_line_change_is_compared_in_a_moment() -> None:
    """Comparing takes time in the size of a file, not in how alike lines are."""
    before = "".join(f"value_{n} = compute(alpha, beta, {n})\n" for n in range(2000))
    after = before.replace("alpha", "gamma")
    started = time.perf_counter()
    change = public.compare(FILE, before, after)
    assert time.perf_counter() - started < 2
    assert len(change.added.splitlines()) == 2000 and change.visible
    assert change.diff.count("\n+value_") == 2000
    # The same lines a forge would show for a small change.
    small = public.compare("docs/a.md", "a\nb\nc\n", "a\nB\nc\n")
    assert (
        small.diff
        == "--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c"
    )
    assert small.added == "B" and small.notes == ()
    new = public.compare("docs/a.md", None, "a\n")
    assert new.new and new.diff.startswith(
        "--- /dev/null\n+++ b/docs/a.md\n@@ -0,0 +1 @@"
    )


def test_a_large_change_is_compared_once_and_before_any_lock(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slow part runs once per file, while no row is held."""
    github, worker = case.github, case.worker
    github.source[FILE] = "".join(
        f"export const value{n} = compute(alpha, {n})\n" for n in range(2000)
    )
    worker.result = public.RunReceipt(
        "", "ready", ((FILE, github.source[FILE].replace("alpha", "gamma")),), True
    )
    order: list[str] = []

    def watch(owner: Any, name: str, mark: Any) -> None:
        real = getattr(owner, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            order.append(mark(kwargs) if callable(mark) else mark)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    watch(public, "compare", "compare")
    watch(journal, "by_operation", "lock")
    watch(access_request, "member", lambda kw: "lock" if kw.get("lock") else "read")
    watch(case.fx.db, "commit", "commit")
    draft = case.draft(kind="pull", via="person")
    order.clear()
    started = time.perf_counter()
    ready = case.confirm(draft)
    assert time.perf_counter() - started < 10
    assert ready["status"] == "change_ready"
    assert order.count("compare") == 1
    at = order.index("compare")
    held = [mark for mark in order[:at] if mark in ("lock", "commit")]
    assert held[-1] == "commit"
    assert ready["change"]["files"][0]["diff"].count("\n+export") == 2000


def test_many_account_names_are_looked_for_quickly() -> None:
    """A long list of names does not hold up the review of a large change."""
    names = {
        f"Tenant project {n:05d}": "A project in your account" for n in range(5000)
    }
    names["Rocket Works"] = "Your organization"
    line = "export const label = 'weekly summary of the totals for a team'\n"
    text_ = line * (public.MAX_CHARACTERS // len(line) - 2) + "// for Rocket Works\n"
    files = ((FILE, text_),)
    started = time.perf_counter()
    found = public.file_findings(files, {FILE: line}, names)
    assert time.perf_counter() - started < 3
    assert found == [
        {"kind": "Your organization", "text": "Rocket Works", "path": FILE}
    ]
    started = time.perf_counter()
    assert [item.text for item in contribution_text.flagged(text_[:12000], names)] == []
    assert time.perf_counter() - started < 1
    # A look-alike form of a letter does not hide a name.
    wide = "// for Ｒｏｃｋｅｔ Ｗｏｒｋｓ\n"
    assert public.file_findings(((FILE, wide),), {}, names)[0]["text"] == "Rocket Works"


@pytest.mark.parametrize(
    ("before", "after", "note"),
    [
        ("a\nb\n", "a\r\nb\r\n", "2 lines change only in how they end"),
        ("a\nb\n", "a\nb", "The line break at the end of the file is removed."),
        ("a\nb", "a\nb\n", "A line break is added at the end of the file."),
        ("a\u2028b\n", "a\nb\n", "1 line changes only in how it ends"),
    ],
)
def test_a_change_nobody_can_see_is_not_offered(
    case: Case, before: str, after: str, note: str
) -> None:
    """Line endings and the last line break are said in words, or refused."""
    hidden = public.compare(FILE, before, after)
    assert not hidden.visible and note in " ".join(hidden.notes)
    case.github.source[FILE] = before
    case.worker.result = public.RunReceipt("", "ready", ((FILE, after),), True)
    failed = case.confirm(case.draft(kind="pull", via="person"))
    assert failed["status"] == "failed" and failed["refusal"] == {"reason": "checks"}
    row = case.row(failed)
    row.result = {**row.result, "run_at": None}
    journal.save(case.fx.db, row)
    case.fx.db.commit()
    # Beside a change a person can see, it is shown in words with the file.
    case.worker.result = public.RunReceipt(
        "", "ready", ((FILE, "changed\n" + after),), True
    )
    ready = case.confirm(case.draft(kind="pull", via="person", title="Seen"))
    assert ready["status"] == "change_ready"
    shown = ready["change"]["files"][0]
    assert note in " ".join(shown["notes"]) and "+changed" in shown["diff"]


def test_a_hidden_character_only_counts_where_a_change_adds_it(case: Case) -> None:
    """A file that already holds such a character can still be changed."""
    mark = "\ufeff"
    case.github.source[FILE] = mark + "export const total = 0\nexport const a = 1\n"
    case.worker.result = public.RunReceipt(
        "",
        "ready",
        ((FILE, mark + "export const total = 0\nexport const a = 2\n"),),
        True,
    )
    assert case.confirm(case.draft(kind="pull", via="person"))["status"] == (
        "change_ready"
    )
    run = public.RunReceipt("", "ready", ((FILE, "const a = 'x\u200by'\n"),), True)
    assert not public.checked(run, (), {FILE: "const a = 'xy'\n"})


def _made(*parts: str) -> str:
    """Join an invented value from its parts, so that no file holds it whole."""
    return "".join(parts)


@pytest.mark.parametrize(
    "line",
    [
        "AWS_KEY = '" + _made("AKIA", "IOSFODNN7", "EXAMPLE") + "'",
        'aws_secret_access_key = "'
        + _made("wJalrXUtnFEMI/K7MDENG/", "bPxRfiCY", "EXAMPLEKEY")
        + '"',
        "slack = '" + _made("xox", "b-", "1" * 12, "-", "2" * 13, "-", "a" * 24) + "'",
        "stripe = '" + _made("sk_", "live_", "4eC39HqLyjWDarjtT1zdp7dc") + "'",
        "google = '" + _made("AIza", "Sy", "B" * 33) + "'",
        "jwt = '"
        + _made("eyJ", "hbGciOiJIUzI1NiJ9", ".", "eyJ", "zdWIiOiIxIn0", ".", "a" * 43)
        + "'",
        "url = '"
        + _made("postgresql://app:", "hunter2secret", "@db.example.com/x")
        + "'",
        "host = '10.1.2.3'",
        "server = 'https://build.corp.internal/job'",
        "owner = 'jane.doe@acme.io'",
        _made("KEY_", "ghp_", "a1B2c3D4e5F6g7H8i9J0" * 2),
        "password = 'Tr0ub4dor-and-3'",
        # Long hexadecimal digits that nothing calls a commit or a checksum.
        "value = '" + "0123456789abcdef" * 4 + "'",
        "session = " + "9f2c1e7a4b6d8035c1a2" * 2,
        "Authorization: Bearer " + _made("abcdefghijklmnopqrstuvwxyz", "012345"),
    ],
)
def test_added_lines_are_scanned_like_public_text(line: str) -> None:
    """A credential or a private place in a line a change adds refuses it."""
    assert public.unsafe(FILE + "\n" + line, ())
    run = public.RunReceipt("", "ready", ((FILE, "export {}\n" + line + "\n"),), True)
    assert not public.checked(run, (), {FILE: "export {}\n"})
    # The same line is fine where it was public already.
    kept = public.RunReceipt("", "ready", ((FILE, line + "\nexport {}\n"),), True)
    assert public.checked(kept, (), {FILE: line + "\n"})


@pytest.mark.parametrize(
    "line",
    [
        "def read(token: str, password: str = '') -> None:",
        "secret = settings.security.secret_key",
        "api_key = os.environ['OPENAI_API_KEY']",
        "headers = {'Authorization': f'Bearer {self.token_value}'}",
        "lock = threading.local()",
        "docs = 'https://docs.example.com/guide?tab=python&version=2#install'",
        "See https://github.com/preloop/preloop/blob/main/README.md#quick-start",
        "ref: 9f2c1e7a4b6d8035c1a2e4f60718293a4b5c6d7e",
        '"commit": "' + "9f2c1e7a4b6d8035c1a2" * 2 + '",',
        "      - uses: actions/checkout@" + "9f2c1e7a4b6d8035c1a2" * 2,
        "FROM python@sha256:" + "0123456789abcdef" * 4,
        "checksum=" + "0123456789abcdef" * 4,
        '"integrity": "sha512-'
        + "Qm9yZWQgYnV0IGhhcm1sZXNzIGNoZWNrc3VtIGJ5dGVz" * 2
        + '=="',
        "    --hash=sha256:" + "0123456789abcdef" * 4,
        "clone = 'ssh://git@github.com/preloop/preloop.git'",
        "host = '127.0.0.1'",
        "mail = 'person@example.com'",
        "import '@shoelace-style/shoelace/dist/components/button/button.js';",
    ],
)
def test_code_that_only_names_a_secret_is_not_refused(line: str) -> None:
    """Source code names secrets all the time without holding one."""
    assert not public.unsafe(FILE + "\n" + line, ())


@pytest.mark.parametrize(
    "path",
    [
        "backend/preloop/AGENTS.md",
        "docs/CLAUDE.md",
        "docs/guide/claude.md",
        "frontend/src/Gemini.md",
        "docs/copilot-instructions.md",
        "docs/skills/review/SKILL.md",
        "backend/preloop/models/Alembic/versions/x.py",
        "backend/preloop/models/ALEMBIC/env.py",
        "backend/preloop/services/contribut\u0456on_publisher.py",
        "docs/gu\u0131de.md",
        "frontend/src/\uff52eport.ts",
    ],
)
def test_paths_a_run_may_not_change(path: str) -> None:
    """Plain ASCII source, test and documentation paths, and nothing agents obey."""
    assert not public.allowed(path)
    run = public.RunReceipt("", "ready", ((path, "x = 1\n"),), True)
    assert not public.shaped(run) and not public.checked(run, ())
    for fine in (FILE, "docs/guide/agents-and-flows.md", "backend/tests/test_x.py"):
        assert public.allowed(fine)


# -- the agent and sign-in codes --------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "Enter ABCD-1234 at https://github.com/login/device to continue.",
        "Go to github.com/login/device and type **WDJB**-**MJHT**.",
        "Open GitHub.com/Login/Device\n\nYour code: `9F2K 77QX`",
        "Visit ｇｉｔｈｕｂ.com/login/device, code ＡＢＣＤ-１２３４",
    ],
)
def test_the_agent_never_passes_on_a_sign_in_code(answer: str) -> None:
    """A code beside GitHub's page to enter it is held back, whoever wrote it."""
    assert agent_answer.pairs_device_code(answer)
    for harmless in (
        "Preloop shows a code in its publishing dialog when you approve.",
        "The page github.com/login/device is where GitHub asks for a code.",
        "Use flow ABCD-1234 for this.",
    ):
        assert not agent_answer.pairs_device_code(harmless)
