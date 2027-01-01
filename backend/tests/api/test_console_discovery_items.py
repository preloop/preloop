"""Discoveries group by decision identity with devices underneath."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud

MANAGER = crud.InboxAccess(manage_agents=True)


def report(
    db: Session,
    user: models.User,
    *,
    kind: str = "skill",
    ext: str = "review-notes",
    agent: str = "codex",
    device: str | None = None,
    content: str | None = "sha256:one",
) -> models.DiscoveredExtension:
    """Add one present extension reported by one device."""
    now = datetime.now(UTC)
    row = models.DiscoveredExtension(
        account_id=user.account_id,
        workstation_fingerprint=device or uuid4().hex,
        agent_kind=agent,
        extension_kind=kind,
        extension_id=ext,
        scope="user",
        source_kind="file",
        content_hash=content,
        first_seen_at=now,
        last_seen_at=now,
    )
    # These are later installations on computers already reporting inventory.
    if not db.scalar(
        select(models.DiscoveryStart.id).filter_by(
            account_id=user.account_id,
            workstation_fingerprint=row.workstation_fingerprint,
            agent_kind=row.agent_kind,
        )
    ):
        db.add(
            models.DiscoveryStart(
                account_id=user.account_id,
                workstation_fingerprint=row.workstation_fingerprint,
                agent_kind=row.agent_kind,
                received_at=row.first_seen_at - timedelta(days=180),
            )
        )
    db.add(row)
    db.flush()
    return row


def decide(db: Session, user: models.User, state: str, **key: str) -> None:
    """Record an account decision on an extension identity."""
    db.add(
        models.ExtensionApproval(
            account_id=user.account_id,
            agent_kind=key.get("agent", "codex"),
            extension_kind=key.get("kind", "skill"),
            extension_id=key.get("ext", "review-notes"),
            approval_state=state,
        )
    )
    db.flush()


def approve_agent(db: Session, user: models.User, agent: str = "codex") -> None:
    """Decide the agent type so only extension rows remain."""
    db.add(
        models.AgentApproval(
            account_id=user.account_id, agent_kind=agent, approval_state="approved"
        )
    )
    db.flush()


def rows(db: Session, user: models.User) -> list[dict]:
    """Waiting discovery rows."""
    return crud.read_page(db, user, MANAGER, kind="discoveries")[0]


@pytest.mark.parametrize("kind", ["skill", "plugin", "mcp_server", "hook"])
def test_each_extension_kind_groups_by_identity(
    db_session: Session, test_user: models.User, kind: str
) -> None:
    """Duplicate reports from three devices read as one row naming three devices."""
    approve_agent(db_session, test_user)
    for _ in range(3):
        report(db_session, test_user, kind=kind)
    found = rows(db_session, test_user)
    assert len(found) == 1
    assert found[0]["evidence"]["extension_kind"] == kind
    assert found[0]["evidence"]["devices"] == 3
    assert found[0]["id"] == f"discovery:codex:{kind}:review-notes"


def test_decided_identity_leaves_and_denied_stays_out(
    db_session: Session, test_user: models.User
) -> None:
    """Approved and denied identities need no decision."""
    approve_agent(db_session, test_user)
    report(db_session, test_user, ext="approved-one")
    report(db_session, test_user, ext="denied-one")
    report(db_session, test_user, ext="new-one")
    decide(db_session, test_user, "approved", ext="approved-one")
    decide(db_session, test_user, "unapproved", ext="denied-one")
    assert [r["evidence"]["extension_id"] for r in rows(db_session, test_user)] == [
        "new-one"
    ]


def test_unruled_agent_type_does_not_create_work(
    db_session: Session, test_user: models.User
) -> None:
    """An observed agent is inventory until a rule asks for review."""
    report(db_session, test_user, agent="claude_code", ext="a")
    decide(db_session, test_user, "approved", agent="claude_code", ext="a")
    found = rows(db_session, test_user)
    assert found == []


def test_manage_agents_required(db_session: Session, test_user: models.User) -> None:
    """Without manage_agents there is no discovery row and no count."""
    report(db_session, test_user)
    viewer = crud.InboxAccess(view_flows=True)
    assert crud.read_page(db_session, test_user, viewer, kind="discoveries")[0] == []
    assert (
        crud.read_counts(db_session, test_user, viewer)["by_kind"]["discoveries"] == 0
    )
    assert (
        crud.read_counts(db_session, test_user, MANAGER)["by_kind"]["discoveries"] == 1
    )


def test_revision_follows_reported_content(
    db_session: Session, test_user: models.User
) -> None:
    """A changed device version changes the decision revision."""
    approve_agent(db_session, test_user)
    first = report(db_session, test_user)
    before = rows(db_session, test_user)[0]["revision"]
    first.content_hash = "sha256:two"
    db_session.flush()
    assert rows(db_session, test_user)[0]["revision"] != before
