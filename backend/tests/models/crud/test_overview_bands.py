"""Pulse and Work delivered reads: windows, account scope, rules and merging."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account
from preloop.models.crud import overview_bands as bands

NOW = datetime(2026, 11, 28, 12, 0, 30, tzinfo=timezone.utc)
PR_URL = "https://github.com/example/app/pull/7"


def _migration() -> Any:
    path = (
        Path(bands.__file__).parents[1]
        / "alembic"
        / "versions"
        / "20270107_work_rule.py"
    )
    spec = importlib.util.spec_from_file_location("work_rule_migration", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _session(db: Session, account_id: Any, title: str = "Fix login") -> Any:
    session = models.RuntimeSession(
        id=uuid4(),
        account_id=account_id,
        session_source_type="custom",
        session_source_id=str(uuid4()),
        session_reference="synthetic",
        started_at=_naive(NOW - timedelta(hours=2)),
        title=title,
        runtime_principal_name="Build agent",
    )
    db.add(session)
    db.flush()
    return session


def _work_call(
    db: Session, session: Any, at: datetime, work_ref: dict[str, Any]
) -> None:
    db.add(
        models.RuntimeSessionActivity(
            account_id=session.account_id,
            runtime_session_id=session.id,
            activity_type="tool_call",
            tool_name="create_pull_request",
            summary="tool",
            status="succeeded",
            timestamp=_naive(at),
            metadata_={"work_ref": work_ref},
        )
    )


def _audit(
    db: Session, account_id: Any, at: datetime, status: str, **details: Any
) -> None:
    db.add(
        models.AuditLog(
            account_id=account_id,
            action="tool_call",
            status=status,
            timestamp=_naive(at),
            details=details or None,
        )
    )


def test_builtin_rules_match_the_migration_seed() -> None:
    assert _migration().BUILTINS == bands.BUILTIN_WORK_RULES
    assert {rule[1] for rule in bands.BUILTIN_WORK_RULES} == {
        "pull_request_opened",
        "pull_request_merged",
        "issue",
        "artifact",
    }


@pytest.mark.parametrize(
    ("name", "count"), [("10m", 20), ("1h", 30), ("1d", 24), ("7d", 28)]
)
def test_windows_are_aligned_and_hold_now(name: str, count: int) -> None:
    window = bands.resolve_window(name, NOW)
    assert window.buckets == count
    assert window.index(NOW) == count - 1
    assert window.index(window.since - timedelta(microseconds=1)) is None
    assert window.index(window.until) is None


def test_pulse_counts_activity_and_failures_for_the_account_only(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    window = bands.resolve_window("1h", NOW)
    _audit(db_session, account, NOW, "success")
    _audit(db_session, account, NOW, "failure", error_code="upstream_timeout")
    _audit(db_session, account, NOW - timedelta(minutes=10), "denied")
    _audit(db_session, account, NOW - timedelta(hours=2), "failure")
    _audit(db_session, other.id, NOW, "failure")
    db_session.flush()
    rows = {
        b: (a, f)
        for b, a, f in bands.pulse_buckets(
            db_session, account_id=account, window=window
        )
    }
    assert rows == {29: (2, 1), 24: (1, 1)}


def test_new_error_type_marker_skips_codes_seen_before(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    window = bands.resolve_window("1h", NOW)
    _audit(db_session, account, NOW - timedelta(days=2), "failure", error_code="old")
    _audit(db_session, account, NOW, "failure", error_code="old")
    _audit(db_session, account, NOW, "failure", error_code="fresh_code")
    db_session.flush()
    markers = bands.new_sources(db_session, account_id=account, window=window)
    errors = [m.key for m in markers if m.dimension == "error_type"]
    assert errors == ["fresh_code"]


def test_new_flow_and_agent_markers(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    window = bands.resolve_window("1d", NOW)
    flow = models.Flow(
        name="Nightly triage",
        account_id=account,
        prompt_template="triage",
        agent_config={},
    )
    db_session.add(flow)
    db_session.flush()
    flow.created_at = _naive(NOW - timedelta(hours=1))
    db_session.add(
        models.DiscoveredAgentCandidate(
            account_id=account,
            workstation_fingerprint="f" * 64,
            agent_kind="codex",
            config_path_hash="c" * 64,
            first_seen_at=_naive(NOW - timedelta(hours=3)),
            last_seen_at=_naive(NOW),
        )
    )
    db_session.flush()
    markers = bands.new_sources(db_session, account_id=account, window=window)
    found = {(m.dimension, m.label) for m in markers}
    assert ("flow", "Nightly triage") in found
    assert ("agent", "codex") in found
    assert ("device", f"Device {'f' * 8}") in found


def test_work_merges_an_agent_pr_with_its_forge_row(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    window = bands.resolve_window("7d", NOW)
    session = _session(db_session, account)
    _work_call(
        db_session,
        session,
        NOW - timedelta(hours=5),
        {
            "via": "builtin",
            "kind": "pull_request",
            "action": "opened",
            "ref": "#7",
            "repo": "example/app",
        },
    )
    _work_call(
        db_session,
        session,
        NOW - timedelta(hours=4),
        {
            "via": "builtin",
            "kind": "issue",
            "action": "issue_opened",
            "ref": "#9",
            "repo": "example/app",
        },
    )
    db_session.add(
        models.IssueCostPullRequest(
            account_id=account,
            pr_key=PR_URL,
            title="Fix the login redirect",
            opened_at=_naive(NOW - timedelta(hours=5, minutes=1)),
            merged_at=_naive(NOW - timedelta(hours=1)),
        )
    )
    db_session.flush()
    result = bands.work_delivered(db_session, account_id=account, window=window)
    by_kind: dict[str, list[bands.WorkItem]] = {}
    for item in result.items:
        by_kind.setdefault(item.kind, []).append(item)
    opened = by_kind["pull_request_opened"]
    assert len(opened) == 1
    assert opened[0].title == "Fix the login redirect"
    assert opened[0].url == PR_URL
    assert opened[0].session_id == str(session.id)
    assert sorted(opened[0].sources) == ["forge", "tool_call"]
    assert [i.title for i in by_kind["pull_request_merged"]] == [
        "Fix the login redirect"
    ]
    assert by_kind["issue"][0].url == "https://github.com/example/app/issues/9"
    assert result.truncated is False


def test_account_rule_overrides_a_builtin(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    db_session.add(
        models.WorkRule(
            account_id=account,
            key="builtin.artifact.session_artifact",
            kind="artifact",
            source="session_artifact",
            match={"kinds": []},
            label="Artifacts",
            enabled=False,
        )
    )
    db_session.add(
        models.WorkRule(
            account_id=account,
            key="custom.email",
            kind="email_sent",
            source="tool_call",
            match={"tool_names": ["send_email"]},
            label="Emails sent",
        )
    )
    db_session.flush()
    keys = {rule.key for rule in bands.work_rules(db_session, account_id=account)}
    assert "builtin.artifact.session_artifact" not in keys
    assert "custom.email" in keys
    assert "builtin.pull_request_merged.forge" in keys
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    other_keys = {r.key for r in bands.work_rules(db_session, account_id=other.id)}
    assert "builtin.artifact.session_artifact" in other_keys
    assert "custom.email" not in other_keys


def test_user_defined_tool_rule_counts_named_tools(
    db_session: Session, test_user: models.User
) -> None:
    account = test_user.account_id
    session = _session(db_session, account, title="Outreach")
    db_session.add(
        models.RuntimeSessionActivity(
            account_id=account,
            runtime_session_id=session.id,
            activity_type="tool_call",
            tool_name="send_email",
            summary="send",
            status="succeeded",
            timestamp=_naive(NOW - timedelta(hours=1)),
            metadata_={},
        )
    )
    db_session.add(
        models.WorkRule(
            account_id=account,
            key="custom.email",
            kind="email_sent",
            source="tool_call",
            match={"tool_names": ["send_email"]},
            label="Emails sent",
        )
    )
    db_session.flush()
    result = bands.work_delivered(
        db_session, account_id=account, window=bands.resolve_window("1d", NOW)
    )
    emails = [i for i in result.items if i.kind == "email_sent"]
    assert [(i.title, i.session_title) for i in emails] == [("send_email", "Outreach")]


def test_merge_keeps_unreferenced_items_and_orders_newest_first() -> None:
    older = bands.WorkItem(
        kind="artifact",
        label="Artifacts",
        at=_naive(NOW - timedelta(hours=2)),
        source="session_artifact",
        title="report.md",
    )
    newer = bands.WorkItem(
        kind="artifact",
        label="Artifacts",
        at=_naive(NOW),
        source="session_artifact",
        title="chart.png",
    )
    merged = bands.merge_items([older, newer])
    assert [i.title for i in merged] == ["chart.png", "report.md"]


def test_tracker_issues_split_created_and_updated(
    db_session: Session, test_user: models.User, test_tracker: Any
) -> None:
    account = test_user.account_id
    window = bands.resolve_window("7d", NOW)
    org = models.Organization(name="Org", identifier="org", tracker_id=test_tracker.id)
    db_session.add(org)
    db_session.flush()
    project = models.Project(name="App", identifier="app", organization_id=org.id)
    db_session.add(project)
    db_session.flush()
    rows = (
        ("new", NOW - timedelta(days=1), NOW - timedelta(days=1)),
        ("touched", NOW - timedelta(days=30), NOW - timedelta(hours=3)),
        ("stale", NOW - timedelta(days=30), NOW - timedelta(days=20)),
    )
    for n, (title, created, updated) in enumerate(rows, start=1):
        db_session.add(
            models.Issue(
                title=title,
                external_id=str(n),
                external_url=f"https://github.com/example/app/issues/{n}",
                project_id=project.id,
                tracker_id=test_tracker.id,
                last_updated_external=_naive(updated),
                meta_data={"external_created_at": created.isoformat()},
            )
        )
    db_session.flush()
    only_created = bands.Rule(
        "k", "issue", "tracker", {"events": ["created"]}, "Issues"
    )
    both = bands.Rule("k", "issue", "tracker", {}, "Issues")
    read = bands._tracker_items
    assert [
        i.title
        for i in read(db_session, account_id=account, window=window, rule=only_created)
    ] == ["new"]
    assert sorted(
        i.title for i in read(db_session, account_id=account, window=window, rule=both)
    ) == ["new", "touched"]


def test_a_create_call_without_a_number_merges_into_its_forge_row() -> None:
    call = bands.WorkItem(
        kind="pull_request_opened",
        label="PRs opened",
        at=_naive(NOW - timedelta(minutes=2)),
        source="tool_call",
        title="PRs opened in example/app",
        session_id="s-1",
        session_title="Fix login",
        repo="example/app",
    )
    forge = bands.WorkItem(
        kind="pull_request_opened",
        label="PRs opened",
        at=_naive(NOW),
        source="forge",
        title="Fix the login redirect",
        url=PR_URL,
        ref="example/app#7",
    )
    far = bands.WorkItem(
        kind="pull_request_opened",
        label="PRs opened",
        at=_naive(NOW - timedelta(hours=5)),
        source="tool_call",
        title="PRs opened in example/app",
        repo="example/app",
    )
    merged = bands.merge_items([call, forge, far])
    assert len(merged) == 2
    assert merged[0].title == "Fix the login redirect"
    assert merged[0].session_id == "s-1"
    assert sorted(merged[0].sources) == ["forge", "tool_call"]
    assert merged[1].url is None


def test_glab_issue_links_use_the_gitlab_path() -> None:
    ref = {
        "kind": "issue",
        "ref": "#3",
        "repo": "o/r",
        "via": "cli",
        "tool": "glab",
        "host": "git.example.com",
    }
    assert bands._work_ref_url(ref) == "https://git.example.com/o/r/-/issues/3"


@pytest.mark.parametrize(
    ("ref", "url"),
    [
        (
            {"kind": "pull_request", "ref": "#7", "repo": "o/r"},
            "https://github.com/o/r/pull/7",
        ),
        (
            {
                "kind": "issue",
                "ref": "#3",
                "repo": "o/r",
                "via": "gitlab_mcp",
                "host": "git.example.com",
            },
            "https://git.example.com/o/r/-/issues/3",
        ),
        (
            {
                "kind": "pull_request",
                "ref": "!4",
                "repo": "g/p",
                "host": "gitlab.example.com",
            },
            "https://gitlab.example.com/g/p/-/merge_requests/4",
        ),
        ({"kind": "pull_request", "ref": "!4", "repo": "g/p"}, None),
        ({"kind": "issue", "ref": "#3", "repo": "o/r", "via": "gitlab_mcp"}, None),
    ],
)
def test_work_ref_links_never_guess_a_gitlab_host(
    ref: dict[str, Any], url: Any
) -> None:
    assert bands._work_ref_url(ref) == url


def test_create_then_update_of_one_issue_is_one_item() -> None:
    def call(minutes: int, ref: Any) -> bands.WorkItem:
        return bands.WorkItem(
            kind="issue",
            label="Issues",
            at=_naive(NOW - timedelta(minutes=minutes)),
            source="tool_call",
            title="Issues in o/r",
            ref=ref,
            session_id="s-1",
            repo="o/r",
        )

    tracker = bands.WorkItem(
        kind="issue",
        label="Issues",
        at=_naive(NOW - timedelta(minutes=9)),
        source="tracker",
        title="Bug",
        url="https://github.com/o/r/issues/5",
        ref="o/r#5",
    )
    second = call(8, None)
    second.session_id = None
    merged = bands.merge_items([call(10, None), call(2, "o/r#5"), tracker, second])
    # The create joins the tracker row even though the update joined it
    # first; a second create cannot take the same row.
    assert sorted(i.title for i in merged) == ["Bug", "Issues in o/r"]
    bug = next(i for i in merged if i.title == "Bug")
    assert bug.url == "https://github.com/o/r/issues/5"
    assert bug.session_id == "s-1"
