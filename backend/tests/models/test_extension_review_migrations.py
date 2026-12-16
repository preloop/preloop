"""Round-trip the extension revisions with existing decisions and seat reports."""

from datetime import UTC, datetime

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.alembic.versions import (
    extension_decision_revision,
    extension_load_link,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.extension_load_evidence import EvidenceLoad
from preloop.schemas.discovered_extension import (
    ExtensionApprovalUpdate,
    ExtensionPinCreate,
)


def test_preserve_legacy_decisions_without_inventing_loads(
    db_session: Session, test_user: models.User
) -> None:
    """Keep pins and history without attributing old reports or inventing receipts."""
    account = test_user.account_id
    now = datetime.now(UTC)
    digest = "sha256:" + "a" * 64
    approval = crud.crud_extension_approval.set_state(
        db_session,
        account_id=account,
        agent_kind="claude_code",
        extension_kind="skill",
        extension_id="review",
        decided_by_user_id=test_user.id,
        payload=ExtensionApprovalUpdate(
            approval_state="approved", pin=ExtensionPinCreate(content_hash=digest)
        ),
    )
    crud.crud_extension_load_evidence.upsert_many(
        db_session,
        account_id=account,
        connection_id=None,
        loads=[
            EvidenceLoad(
                seat_email="shared@example.com",
                agent_kind="claude_code",
                extension_kind="skill",
                extension_id="review",
                version=None,
                scope="user",
                first_loaded_at=now,
                last_loaded_at=now,
                session_id=None,
                new_sessions=2,
            )
        ],
    )
    db_session.flush()
    with Operations.context(MigrationContext.configure(db_session.connection())):
        extension_decision_revision.downgrade()
        extension_load_link.downgrade()
        extension_load_link.upgrade()
        extension_decision_revision.upgrade()

    db_session.expire_all()
    assert approval.approval_state == "approved"
    assert approval.revision == 1
    pins = crud.crud_extension_approval.pins_for(db_session, approval_ids=[approval.id])
    assert [pin["content_hash"] for pin in pins[approval.id]] == [digest]
    events = CRUDBase(models.ExtensionDecisionEvent).get_multi(
        db_session, account_id=str(account)
    )
    assert sorted(event.action for event in events) == ["pin_added", "state_changed"]
    for event in events:
        assert event.revision is None
        assert event.request_key is None
        assert event.request_digest is None
        assert event.receipt is None
    assert crud.crud_extension_load_evidence.has_any(db_session, account_id=account)
    assert not CRUDBase(models.ExtensionLoadLink).get_multi(
        db_session, account_id=str(account)
    )
