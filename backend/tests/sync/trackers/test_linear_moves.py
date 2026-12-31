"""Linear issue identity and complete project snapshots."""

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.sync.exceptions import TrackerConnectionError
from preloop.sync.scanner import core
from preloop.sync.trackers.linear import LinearTracker


def issue(project: str = "first", updated: str = "2026-01-02") -> dict[str, Any]:
    """Build the same provider issue in a different project."""
    return dict(
        id="one",
        identifier="APP-1",
        title="Example",
        createdAt="2026-01-01T00:00:00Z",
        updatedAt=updated + "T00:00:00Z",
        completedAt=None,
        canceledAt=None,
        team={"id": "team"},
        project=None if project == "none" else {"id": project},
        labels=[{"name": "new"}],
        assignee=None,
        attachments=[],
    )


Scope = tuple[core.TrackerClient, models.Organization, list[models.Project]]


@pytest.fixture
def scope(db_session: Session, test_user: models.User) -> Scope:
    """Use real projects in a single Linear tracker with embeddings stubbed."""
    tracker = models.Tracker(
        name="Linear", tracker_type="linear", account_id=test_user.account_id
    )
    org = models.Organization(name="Team", identifier="team", tracker=tracker)
    projects = [
        models.Project(name=name, identifier=f"team:{name}", organization=org)
        for name in ("first", "next", "none")
    ]
    db_session.add_all(projects)
    db_session.flush()
    return core.TrackerClient(tracker, initialize_client=False), org, projects


@pytest.mark.parametrize("target", [1, 2])
def test_move_preserves_identity(
    db_session: Session, scope: Scope, target: int
) -> None:
    """A project change preserves local references even at equal timestamps."""
    scanner, _, projects = scope
    with patch.object(core.crud_issue_embedding, "create_embeddings"):
        original, _ = scanner.ingest_issue(db_session, projects[0], issue())
        original_id = original.id
        moved, _ = scanner.ingest_issue(
            db_session, projects[target], issue(projects[target].name)
        )
        assert moved.id == original_id
        assert moved.project_id == projects[target].id
        scanner.ingest_issue(db_session, projects[0], issue(updated="2026-01-01"))
        assert moved.project_id == projects[target].id
        assert (
            db_session.query(models.Issue)
            .filter_by(tracker_id=scanner.tracker.id)
            .count()
            == 1
        )


@pytest.mark.asyncio
async def test_missing_only_after_full_sync(db_session: Session, scope: Scope) -> None:
    """Failures, incremental reads and other projects never retire an issue."""
    scanner, org, projects = scope
    project = projects[0]
    with patch.object(core.crud_issue_embedding, "create_embeddings"):
        existing, _ = scanner.ingest_issue(db_session, project, issue())
        with patch.object(
            LinearTracker, "get_issues", side_effect=TrackerConnectionError("partial")
        ):
            with pytest.raises(TrackerConnectionError):
                await scanner.scan_issues(db_session, org, project, force_update=True)
        with patch.object(LinearTracker, "get_issues", return_value=[]):
            await scanner.scan_issues(db_session, org, project)
            await scanner.scan_issues(
                db_session, org, project, datetime.now(timezone.utc), True
            )
            await scanner.scan_issues(db_session, org, projects[1], force_update=True)
            assert existing.status == "open"
            await scanner.scan_issues(db_session, org, project, force_update=True)
            assert existing.status == "removed"
            assert existing.closed_at is None
        restored, _ = scanner.ingest_issue(db_session, project, issue())
        assert restored.id == existing.id
        assert restored.status == "open"


def test_repair_existing_duplicate(db_session: Session, scope: Scope) -> None:
    """An old duplicate in the destination must not replace the original id."""
    scanner, _, projects = scope
    with patch.object(core.crud_issue_embedding, "create_embeddings"):
        original, _ = scanner.ingest_issue(db_session, projects[0], issue())
        db_session.add(
            models.Issue(
                project_id=projects[1].id,
                tracker_id=scanner.tracker.id,
                external_id="one",
                title="Duplicate",
                created_at=original.created_at + timedelta(seconds=1),
            )
        )
        db_session.commit()
        moved, _ = scanner.ingest_issue(db_session, projects[1], issue("next"))
        assert moved.id == original.id
        assert moved.project_id == projects[1].id
        assert (
            db_session.query(models.Issue)
            .filter_by(tracker_id=scanner.tracker.id)
            .one()
            .id
            == original.id
        )


@pytest.mark.asyncio
async def test_manual_snapshot_keeps_unchanged_rows(
    db_session: Session, scope: Scope
) -> None:
    """Repair previously duplicated labels even at the same provider timestamp."""
    scanner, org, projects = scope
    with patch.object(core.crud_issue_embedding, "create_embeddings"):
        previous = issue()
        previous["labels"] *= 2
        original, _ = scanner.ingest_issue(db_session, projects[0], previous)
        with patch.object(LinearTracker, "get_issues", return_value=[issue()]):
            for _ in range(2):
                await scanner.scan_issues(
                    db_session, org, projects[0], force_update=True
                )
                assert original.status == "open"
                assert original.meta_data["labels"] == ["new"]
