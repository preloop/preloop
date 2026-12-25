"""A Jira and Bitbucket week through the real orchestrator, policy and mail.

PostgreSQL holds the synced tickets, the pull request ledger and the published
completion audit. Only the Bitbucket HTTP transport and SMTP are replaced.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_delivery_report_policy,
    crud_issue,
    crud_issue_lifecycle,
    crud_organization,
    crud_project,
    crud_tracker,
)
from preloop.models.crud.base import CRUDBase
from preloop.services.delivery_report import finalize_delivery_report
from preloop.sync.trackers.bitbucket import BitbucketTracker
from tests.endpoints.test_delivery_reports import _flow
from tests.services.test_delivery_report_three_cases import Scenario, run_week

REPO = "example/storefront"
PULLS = f"https://bitbucket.org/{REPO}/pull-requests"
MERGE_SHA = "a" * 40
SETUP_PAGE = "https://docs.preloop.ai/guide/flows/jira-bitbucket-completion/"

MIGRATION = "backend/alembic/versions/0042_theme.py"
MIGRATION_DIFF = f"""diff --git a/{MIGRATION} b/{MIGRATION}
new file mode 100644
--- /dev/null
+++ b/{MIGRATION}
@@ -0,0 +1,6 @@
+def upgrade() -> None:
+    op.add_column("profile", sa.Column("theme", sa.String()))
+
+def downgrade() -> None:
+    pass
diff --git a/backend/app/auth/session.py b/backend/app/auth/session.py
--- a/backend/app/auth/session.py
+++ b/backend/app/auth/session.py
@@ -1 +1 @@
-THEME = None
+THEME = "dark"
"""


def pull(number: int, title: str, description: str) -> dict[str, Any]:
    """A Bitbucket Cloud 2.0 pull request object."""
    return {
        "type": "pullrequest",
        "id": number,
        "title": title,
        "description": description,
        "state": "MERGED",
        "author": {
            "type": "user",
            "display_name": "Jane Doe",
            "nickname": "jane-doe",
            "account_id": "557058:00000000",
        },
        "merge_commit": {"hash": MERGE_SHA[:12]},
        "links": {"html": {"href": f"{PULLS}/{number}"}},
    }


def changed(path: str, status: str, added: int, removed: int) -> dict[str, Any]:
    """One Bitbucket diffstat entry."""
    side = {"type": "commit_file", "path": path}
    return {
        "type": "diffstat",
        "status": status,
        "lines_added": added,
        "lines_removed": removed,
        "old": None if status == "added" else side,
        "new": None if status == "removed" else side,
    }


THEME = pull(
    42, "APP-12 Save the theme", "Keeps the chosen theme.\n\nUses UTF-8 names."
)
EXPORT = pull(43, "Export orders as CSV", "Adds the export.\n\nCloses OPS-7")
PULL_REQUESTS = {42: THEME, 43: EXPORT}
DIFFSTATS = {
    42: [
        changed("backend/app/auth/session.py", "modified", 1, 1),
        changed(MIGRATION, "added", 6, 0),
    ],
    43: [
        changed("backend/app/export.py", "added", 80, 0),
        changed("backend/tests/test_export.py", "added", 40, 0),
    ],
}


def bitbucket(requests: list[str], *, denied: bool = False) -> BitbucketTracker:
    """The production client over a transport that serves the two pulls."""

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/2.0/repositories/{REPO}/pullrequests/")
        requests.append(path)
        if denied:
            return httpx.Response(403, json={"error": {"message": "Forbidden"}})
        number, _, leaf = path.partition("/")
        if leaf == "diffstat":
            return httpx.Response(200, json={"values": DIFFSTATS[int(number)]})
        if leaf == "diff":
            return httpx.Response(200, text=MIGRATION_DIFF)
        return httpx.Response(200, json=PULL_REQUESTS[int(number)])

    return BitbucketTracker(
        str(uuid4()),
        "synthetic-token",
        {"workspace": "example", "repo_full_name": REPO},
        transport=httpx.MockTransport(respond),
    )


def _project(
    db: Session, account_id: Any, tracker_type: str, slug: str, settings: Any = None
) -> models.Project:
    tracker = crud_tracker.create(
        db,
        obj_in={
            "name": f"{tracker_type} {slug}",
            "tracker_type": tracker_type,
            "account_id": account_id,
            "api_key": "synthetic-token",
            "is_active": True,
        },
    )
    organization = crud_organization.create(
        db, obj_in={"name": "Example", "identifier": slug, "tracker_id": tracker.id}
    )
    return crud_project.create(
        db,
        obj_in={
            "name": slug,
            "identifier": f"id-{slug}",
            "slug": slug,
            "organization_id": organization.id,
            "settings": settings or {},
        },
    )


def _ticket(db: Session, project: models.Project, key: str, title: str) -> Any:
    return crud_issue.create(
        db,
        obj_in={
            "project_id": project.id,
            "tracker_id": project.organization.tracker_id,
            "key": key,
            "external_id": key.split("-")[1],
            "external_url": f"https://example.atlassian.net/browse/{key}",
            "title": title,
            "description": "Acceptance:\n- The saved theme survives restart",
            "status": "Done",
            "last_updated_external": datetime(2026, 10, 16, 12),
        },
    )


def _publish(db: Session, issue: Any, verdict: str) -> None:
    """The row the completion audit leaves after its authority recheck."""
    met = verdict == "complete"
    crud_issue_lifecycle.put(
        db,
        account_id=issue.project.organization.tracker.account_id,
        issue_id=issue.id,
        kind="merge_audit",
        revision=MERGE_SHA,
        state="published",
        data={
            "provider": "jira_bitbucket",
            "issue_key": issue.key,
            "issue_url": issue.external_url,
            "issue_title": issue.title,
            "repository": REPO,
            "merge_sha": MERGE_SHA,
            "merges": [{"number": 42, "sha": MERGE_SHA, "url": f"{PULLS}/42"}],
            "verdict": verdict,
            "contract": {
                "issue_revision": "1",
                "criteria": [
                    {
                        "id": "persist",
                        "outcome": "The saved theme survives restart",
                        "verification": "check:restart-theme",
                    }
                ],
            },
            "evidence": {
                "status": "success",
                "criteria": [
                    {
                        "criterion_id": "persist",
                        "verdict": verdict,
                        "code": [],
                        "tests": [],
                        "observations": ["The restart check passed"] if met else [],
                        "runtime": ["check:restart-theme"] if met else [],
                        "reason": "",
                    }
                ],
            },
        },
    )


def run_report(
    db: Session,
    owner: models.User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    verdict: str = "complete",
    denied: bool = False,
) -> tuple[Scenario, list[str]]:
    """Seed the week, run the scheduled flow, return its report and requests."""
    account_id = owner.account_id
    crud_account.update(
        db,
        db_obj=crud_account.get(db, id=account_id),
        obj_in={"primary_user_id": owner.id},
    )
    crud_delivery_report_policy.save_overrides(
        db, account_id=account_id, overrides={"onboarding_assessed_run": False}
    )
    audit_flow = _flow(db, account_id, report=False)
    _project(db, account_id, "bitbucket", REPO)
    app = _project(
        db,
        account_id,
        "jira",
        "APP",
        {"issue_lifecycle": {"audit_flow_id": str(audit_flow.id)}},
    )
    ops = _project(db, account_id, "jira", "OPS")
    _publish(db, _ticket(db, app, "APP-12", "Save the theme"), verdict)
    _ticket(db, ops, "OPS-7", "Export orders")
    for number, pr in PULL_REQUESTS.items():
        # What the merge webhook stored: no file list.
        CRUDBase(models.IssueCostPullRequest).create(
            db,
            obj_in={
                "account_id": account_id,
                "pr_key": f"{PULLS}/{number}",
                "merged_at": datetime.fromisoformat("2026-10-16T09:00:00+00:00"),
                "state": "merged",
                "head_sha": f"{number:040x}",
                "title": pr["title"],
                "body": pr["description"],
                "origin": "human",
            },
        )
    requests: list[str] = []
    scenario = Scenario(
        owner=owner,
        member=owner,
        flow=_flow(db, account_id, report=True),
        tracker=bitbucket(requests, denied=denied),  # type: ignore[arg-type]
    )
    asyncio.run(run_week(db, scenario, monkeypatch))
    return scenario, requests


def test_week_lists_tickets_verdicts_and_risk_flags(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report says what merged, for which ticket, and what is risky."""
    scenario, requests = run_report(db_session, test_user, monkeypatch)
    report = scenario.report

    shipped = {change["ref"]: change for change in report["shipped"]}
    assert set(shipped) == {f"{REPO}#42", f"{REPO}#43"}
    theme, export = shipped[f"{REPO}#42"], shipped[f"{REPO}#43"]
    # The title names one ticket; UTF-8 in the body is not one.
    assert theme["issues"] == ["APP-12"]
    assert export["issues"] == ["OPS-7"]

    assert theme["files"] == ["backend/app/auth/session.py", MIGRATION]
    flags = {flag["flag"]: flag["evidence"] for flag in theme["risk_flags"]}
    assert any("backend/app/auth/session.py" in e for e in flags["sensitive_path"])
    assert "hot_path_without_tests" in flags
    assert flags["migration_without_downgrade"] == [
        f"{MIGRATION}: downgrade() is missing or empty"
    ]
    assert "file_list_incomplete" not in flags
    assert export["files_changed"] == 2
    assert "hot_path_without_tests" not in {f["flag"] for f in export["risk_flags"]}
    # The diff is read only for the pull request that changed a migration.
    assert "42/diff" in requests and "43/diff" not in requests

    closed = {issue["ref"]: issue["purpose"] for issue in report["closed_issues"]}
    assert closed["APP-12"]["verdict"] == "covered"
    assert closed["APP-12"]["source"] == "audit"
    assert closed["APP-12"]["criteria"][0]["evidence"] == [
        "The restart check passed",
        "check:restart-theme",
    ]
    assert closed["OPS-7"]["verdict"] == "unverified"
    assert closed["OPS-7"]["source"] == "none"

    markdown = report["report_markdown"]
    assert (
        "- [APP-12 Save the theme](https://example.atlassian.net/browse/APP-12): "
        "covered, from the merge audit"
    ) in markdown
    assert "Jira verdicts (APP): 1 of 1 closed tickets have an audit verdict." in (
        markdown
    )
    assert (
        f"Jira verdicts not enabled for OPS. [Set up Jira verdicts]({SETUP_PAGE})"
    ) in markdown

    recipient, subject, text, body = scenario.messages[0][:4]
    assert recipient == test_user.email
    assert "2 shipped" in subject
    assert "APP-12 Save the theme" in text
    assert "Jira verdicts not enabled for OPS." in text and SETUP_PAGE in text
    assert f'<a href="{SETUP_PAGE}">Set up Jira verdicts</a>' in body


@pytest.mark.parametrize(
    ("verdict", "shown"), [("gap", "partial"), ("unknown", "unverified")]
)
def test_undecided_jira_audit_is_never_reported_as_covered(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
    shown: str,
) -> None:
    """A failed criterion is never covered, and nothing offers a reopen."""
    scenario, _ = run_report(db_session, test_user, monkeypatch, verdict=verdict)
    closed = {i["ref"]: i["purpose"] for i in scenario.report["closed_issues"]}
    assert closed["APP-12"]["verdict"] == shown
    assert closed["APP-12"]["source"] == "audit"
    assert scenario.report["reopen_requests"] == []


def test_unreadable_bitbucket_says_flags_were_not_checked(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused read must not look like a change without risk."""
    scenario, _ = run_report(db_session, test_user, monkeypatch, denied=True)
    assert len(scenario.report["shipped"]) == 2
    assert all(c["files_observed"] is False for c in scenario.report["shipped"])
    assert (
        "file-based risk flags were not checked" in (scenario.report["report_markdown"])
    )


@pytest.mark.parametrize(
    ("second_merged_at", "shown", "source"),
    [
        ("2026-10-16T15:00:00+00:00", "unverified", "none"),
        ("2026-10-15T09:00:00+00:00", "covered", "audit"),
    ],
)
def test_audit_of_an_earlier_merge_does_not_cover_the_closing_one(
    second_merged_at: str, shown: str, source: str
) -> None:
    """Two pull requests name one ticket; only the first merge was audited."""
    audit = {
        "provider": "jira_bitbucket",
        "issue_ref": "APP-12",
        "merge_sha": MERGE_SHA,
        "merges": [{"url": f"{PULLS}/42", "sha": MERGE_SHA}],
        "assessed_at": "2026-10-16T10:00:00+00:00",
        "purpose": {
            "criteria": [
                {"text": "Survives restart", "met": True, "evidence": ["check:restart"]}
            ]
        },
    }
    merged = {42: "2026-10-16T09:00:00+00:00", 44: second_merged_at}
    report = finalize_delivery_report(
        {
            "shipped": [
                {
                    "ref": f"{REPO}#{number}",
                    "url": f"{PULLS}/{number}",
                    "project": REPO,
                    "issues": ["APP-12"],
                    "merged_at": at,
                }
                for number, at in merged.items()
            ],
            "closed_issues": [
                {
                    "ref": "APP-12",
                    "purpose": {
                        "criteria": [
                            {"text": "Survives restart", "met": None, "evidence": []}
                        ]
                    },
                }
            ],
        },
        merge_audits=[audit],
        jira_projects={"APP": True},
    )
    (closed,) = report["closed_issues"]
    assert closed["purpose"]["verdict"] == shown
    assert closed["purpose"]["source"] == source
    assert report["jira_verdicts"]["audited"] == (1 if source == "audit" else 0)
