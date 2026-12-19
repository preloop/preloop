"""Offline registration consent tests with read-only, in-memory role data."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Select, create_engine, event, literal, select, union_all
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql.selectable import CTE

from preloop.api.endpoints import trackers
from preloop.models import models


@pytest.fixture
def batch(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> SimpleNamespace:
    """Model the authorized CRUD projection and a provider with pending replies."""
    user = models.User(id=UUID(int=1), account_id=UUID(int=2), is_active=True)
    tracker = models.Tracker(
        id=UUID(int=3),
        account_id=user.account_id,
        name="Example",
        tracker_type="github",
        is_active=True,
        auth_type="token",
        last_updated=datetime(2026, 1, 1),
    )
    db = Session(create_engine("sqlite://"))
    request.addfinalizer(db.close)

    def relation(model: type[models.Base], *records: dict[str, object]) -> CTE:
        """Supply only input rows to the real CRUD queries, without stored tables."""
        columns = model.__table__.columns
        selects = [
            select(*(literal(row.get(c.name)).label(c.name) for c in columns))
            for row in records or ({},)
        ]
        data = union_all(*selects) if records else selects[0].where(False)
        return data.cte(model.__tablename__)

    # The other member and account also have tracker access. Their old
    # consent must fail on identity, independently of the permission denial.
    alternate = UUID(int=9)
    members = {user.account_id: (user.id, alternate), alternate: (user.id,)}
    role = UUID(int=5)
    rights = {UUID(int=6): "view_trackers", UUID(int=7): "edit_trackers"}
    permissions = relation(
        models.Permission,
        *({"id": key, "name": name, "is_active": True} for key, name in rights.items()),
    )
    links = relation(
        models.RolePermission,
        *({"id": key, "permission_id": key, "role_id": role} for key in rights),
    )

    @event.listens_for(db, "do_orm_execute")
    def project(state: ORMExecuteState) -> None:
        """Expose the current account's rows to the unchanged permission query."""
        if not isinstance(state.statement, Select):
            raise AssertionError("Only read-only fixture queries are supported")
        account = user.account_id
        local = {
            "id": role,
            "name": "tracker",
            "is_system_role": False,
            "account_id": account,
        }
        assignments = (
            {"user_id": uid, "role_id": role} for uid in members.get(account, ())
        )
        state.statement = state.statement.add_cte(
            relation(models.Account, {"id": account, "primary_user_id": None}),
            relation(models.Role, local),
            relation(models.UserRole, *assignments),
            permissions,
            links,
            relation(models.Team),
            relation(models.TeamRole),
            relation(models.TeamMembership),
        )

    rows = [
        trackers.MissingHookTarget(
            UUID(int=i),
            str(i),
            f"example/r{i}",
            f"r{i}",
            tracker.last_updated,
            UUID(int=4),
            "example",
            None,
            None,
            None,
        )
        for i in range(1, 14)
    ]
    pending = rows[:12]
    check = Mock(return_value="pending")

    def read(*_: object, after: UUID | None) -> list[trackers.MissingHookTarget]:
        return [r for r in pending if not after or r.id > after]

    def claim(
        db: Session,
        account_id: UUID,
        tracker_id: UUID,
        target: trackers.MissingHookTarget,
        tracker_revision: datetime,
    ) -> models.Project | None:
        if target not in pending:
            return None
        pending[pending.index(target)] = target._replace(
            receipt_id=target.id, receipt_updated=datetime(2026, 1, 2)
        )
        return models.Project(id=target.id, slug=target.slug)

    def preview() -> str:
        token: str = trackers.tracker_inventory(
            tracker_id=tracker.id,
            projects=True,
            count=True,
            state="pending",
            hook_preview=True,
            db=db,
            current_user=user,
        )["continuation"]
        return token

    def post(token: str) -> dict[str, object]:
        result: dict[str, object] = trackers.check_missing_hooks(
            tracker.id,
            trackers.MissingHookCheck(continuation=token),
            db=db,
            current_user=user,
        )
        return result

    monkeypatch.setattr(
        trackers.crud_tracker, "get_by_id_and_account", Mock(return_value=tracker)
    )
    monkeypatch.setattr(trackers, "missing_hook_projects", read)
    monkeypatch.setattr(trackers, "claim_missing_hook", claim)
    monkeypatch.setattr(trackers, "_check_hook", check)
    return SimpleNamespace(
        user=user,
        tracker=tracker,
        pending=pending,
        replacement=rows[-1],
        check=check,
        preview=preview,
        post=post,
    )


@pytest.mark.parametrize("between", [False, True])
@pytest.mark.parametrize("change", ["add", "swap", "slug", "identity", "receipt"])
def test_changed_targets_stop_before_writes(
    batch: SimpleNamespace,
    between: bool,
    change: str,
) -> None:
    """A count, cursor or local project ID cannot stand in for consent."""
    token = batch.preview()
    assert not batch.check.called
    if between:
        token = batch.post(token)["continuation"]
    last = batch.pending[-1]
    if change == "add":
        batch.pending.append(batch.replacement)
    elif change == "swap":
        batch.pending[-1] = batch.replacement
    elif change == "slug":
        batch.pending[-1] = last._replace(slug="example/elsewhere")
    elif change == "identity":
        batch.pending[-1] = last._replace(identifier="replacement")
    else:
        batch.pending[-1] = last._replace(receipt_id=UUID(int=77))
    with pytest.raises(HTTPException) as exc:
        batch.post(token)
    assert exc.value.status_code == 409
    assert batch.check.call_count == (10 if between else 0)


@pytest.mark.parametrize(
    "change", ["user", "account", "tracker", "revision", "expired", "permission"]
)
def test_changed_authority_stops_continuation(
    batch: SimpleNamespace,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every page still needs the original actor, tracker, grant and access."""
    token = batch.post(batch.preview())["continuation"]
    if change == "user":
        batch.user.id = UUID(int=9)
    elif change == "account":
        batch.user.account_id = UUID(int=9)
    elif change == "tracker":
        batch.tracker.id = UUID(int=9)
    elif change == "revision":
        batch.tracker.last_updated = datetime(2026, 1, 2)
    elif change == "expired":
        batch.tracker.connection_details = {"token_expires_at": "2020-01-01T00:00:00Z"}
    else:
        monkeypatch.setattr(
            trackers, "holds_permission", lambda _, __, key: key != "edit_trackers"
        )
    with pytest.raises(HTTPException) as exc:
        batch.post(token)
    assert exc.value.status_code == (403 if change == "permission" else 409)
    assert batch.check.call_count == 10


def test_replay_and_unknown_outcome(batch: SimpleNamespace) -> None:
    """A lost reply cannot authorize another attempt or a later batch."""
    token = batch.preview()
    batch.check.side_effect = ["registered", TimeoutError()]
    result = batch.post(token)
    assert result == {
        "checked": 1,
        "outcomes": {"registered": 1},
        "failed": True,
        "remaining": 11,
        "continuation": None,
    }
    with pytest.raises(HTTPException) as exc:
        batch.post(token)
    assert exc.value.status_code == 409
    assert batch.check.call_count == 2


def test_pending_results_advance_only_once(batch: SimpleNamespace) -> None:
    """Do not fill up a short last page from newly eligible repositories."""
    token = batch.preview()
    first = batch.post(token)
    assert first["checked"] == 10 and first["remaining"] == 2
    with pytest.raises(HTTPException):
        batch.post(token)
    second = batch.post(first["continuation"])
    assert second["checked"] == 2 and second["continuation"] is None
    assert [call.args[-1].id.int for call in batch.check.call_args_list] == list(
        range(1, 13)
    )


def test_unbound_or_tampered_cursor(batch: SimpleNamespace) -> None:
    """An old cursor alone or edited continuation cannot start registration."""
    with pytest.raises(ValidationError):
        trackers.MissingHookCheck.model_validate({"after": None})
    with pytest.raises(HTTPException) as exc:
        batch.post("invalid." + batch.preview())
    assert exc.value.status_code == 409
    assert not batch.check.called


def test_expired_preview_needs_new_consent(
    batch: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An old preview cannot be revived by unchanged membership."""
    monkeypatch.setattr(trackers, "SELECTION_TTL", timedelta(seconds=-1))
    with pytest.raises(HTTPException) as exc:
        batch.post(batch.preview())
    assert exc.value.status_code == 409
    assert not batch.check.called


def test_change_during_batch_keeps_only_completed_outcomes(
    batch: SimpleNamespace,
) -> None:
    """A competing receipt, sync or duplicate claim stops the current page."""

    def change_next(*args: object) -> str:
        batch.pending[1] = batch.replacement
        return "registered"

    batch.check.side_effect = change_next
    result = batch.post(batch.preview())
    assert result["changed"] and result["failed"]
    assert result["checked"] == 1 and result["outcomes"] == {"registered": 1}
    assert result["continuation"] is None
    assert batch.check.call_count == 1


@pytest.mark.parametrize("provider", ["bitbucket_dc", "azure_devops"])
def test_missing_address_never_selects_a_default(
    batch: SimpleNamespace, provider: str
) -> None:
    """Only explicit repository addresses are eligible on these adapters."""
    batch.tracker.tracker_type = provider
    batch.pending[0] = batch.pending[0]._replace(slug=None)
    with pytest.raises(HTTPException) as exc:
        batch.preview()
    assert exc.value.status_code == 409
    assert not batch.check.called
