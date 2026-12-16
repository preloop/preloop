"""Access requests join the Inbox through a seam until People ships its source."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud


def test_access_kind_is_accepted_and_counted(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The kind filter and its count exist; no source means no rows, not an error."""
    everything = crud.InboxAccess(
        view_approvals=True, decide_approvals=True, manage_agents=True
    )
    items, cursor = crud.read_page(db_session, test_user, everything, kind="access")
    assert items == [] and cursor is None
    assert crud.read_counts(db_session, test_user, everything)["by_kind"]["access"] == 0
    response = client.get("/api/v1/console/inbox", params={"kind": "access"})
    assert response.status_code == 200 and response.json()["items"] == []
