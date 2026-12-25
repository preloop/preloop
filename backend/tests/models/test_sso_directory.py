"""Directory sync storage: constraints, account scope, lease, state, migration."""

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_account_sso_connection,
    crud_role,
    crud_sso_directory_member,
    crud_sso_directory_sync,
    crud_user,
    crud_user_role,
    sso_enforcement,
)
from preloop.models.crud import sso_group_grants as grants
from preloop.models.crud.enterprise_sso import CrossAccountReferenceError
from preloop.models.crud.sso_directory import MAX_PREVIEW_ROWS, DirectoryLeaseLostError

NOW = datetime(2030, 1, 1, 12, 0, 0)


def _connection(db: Session, account_id: object) -> models.AccountSsoConnection:
    return crud_account_sso_connection.create_for_account(
        db, account_id=account_id, protocol="oidc", fields={"name": "Example IdP"}
    )


def _other_account(db: Session) -> models.Account:
    return crud_account.create(
        db, obj_in={"organization_name": "Other account", "is_active": True}
    )


def _secret(
    db: Session, account_id: object, kind: str = "sso_directory_credential"
) -> models.SecretReference:
    secret = models.SecretReference(
        account_id=account_id,
        name="Example directory key",
        backend_type="local",
        secret_kind=kind,
        encrypted_value="synthetic",
    )
    db.add(secret)
    db.flush()
    return secret


@pytest.fixture
def connection(
    db_session: Session, test_user: models.User
) -> models.AccountSsoConnection:
    return _connection(db_session, test_user.account_id)


@pytest.fixture
def sync(
    db_session: Session, connection: models.AccountSsoConnection
) -> models.SsoDirectorySync:
    row = crud_sso_directory_sync.upsert_config(
        db_session,
        connection_id=connection.id,
        account_id=connection.account_id,
        fields={"enabled": True, "customer_id": "C0example"},
    )
    row.next_run_at = NOW
    db_session.flush()
    return row


def _take(db: Session, sync: models.SsoDirectorySync, now: datetime = NOW) -> datetime:
    leased = crud_sso_directory_sync.take_lease(
        db, sync_id=sync.id, lease_seconds=180, now=now
    )
    assert leased is not None and leased.lease_expires_at is not None
    return leased.lease_expires_at


# --- constraints -----------------------------------------------------------------


def test_new_configuration_is_a_disabled_preview_with_stated_defaults(
    db_session: Session, connection: models.AccountSsoConnection
) -> None:
    row = crud_sso_directory_sync.upsert_config(
        db_session,
        connection_id=connection.id,
        account_id=connection.account_id,
        fields={},
    )
    assert (row.provider, row.enabled, row.mode) == ("google", False, "preview")
    assert (row.interval_seconds, row.stale_after_seconds) == (900, 86400)
    assert row.require_mapped_group is False
    assert (row.consecutive_failures, row.last_result) == (0, {})
    assert row.next_run_at is not None and row.lease_expires_at is None


@pytest.mark.parametrize(
    "fields",
    [
        {"mode": "apply"},
        {"interval_seconds": 299},
        {"interval_seconds": 3601},
        {"stale_after_seconds": 3599},
        {"stale_after_seconds": 259201},
    ],
)
def test_database_rejects_settings_out_of_range(
    db_session: Session,
    connection: models.AccountSsoConnection,
    fields: dict[str, object],
) -> None:
    with pytest.raises(IntegrityError), db_session.begin_nested():
        crud_sso_directory_sync.upsert_config(
            db_session,
            connection_id=connection.id,
            account_id=connection.account_id,
            fields=fields,
        )


@pytest.mark.parametrize(
    "fields",
    [
        {"interval_seconds": 300, "stale_after_seconds": 3600},
        {"interval_seconds": 3600, "stale_after_seconds": 259200},
    ],
)
def test_settings_accept_their_bounds(
    db_session: Session,
    connection: models.AccountSsoConnection,
    fields: dict[str, int],
) -> None:
    row = crud_sso_directory_sync.upsert_config(
        db_session,
        connection_id=connection.id,
        account_id=connection.account_id,
        fields=fields,
    )
    assert row.interval_seconds == fields["interval_seconds"]
    assert row.stale_after_seconds == fields["stale_after_seconds"]


def test_database_rejects_other_providers_and_a_second_sync(
    db_session: Session, sync: models.SsoDirectorySync
) -> None:
    other = _connection_named(db_session, sync, "Second IdP")
    for values in (
        {"connection_id": other.id, "provider": "example"},
        {"connection_id": sync.connection_id},
    ):
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.add(models.SsoDirectorySync(**values))
            db_session.flush()


def _connection_named(
    db: Session, sync: models.SsoDirectorySync, name: str
) -> models.AccountSsoConnection:
    account_id = db.get(models.AccountSsoConnection, sync.connection_id).account_id
    return crud_account_sso_connection.create_for_account(
        db, account_id=account_id, protocol="saml", fields={"name": name}
    )


def test_database_rejects_unknown_state_and_duplicate_member(
    db_session: Session,
    connection: models.AccountSsoConnection,
    test_user: models.User,
) -> None:
    def add(state: str) -> None:
        db_session.add(
            models.SsoDirectoryMember(
                connection_id=connection.id,
                user_id=test_user.id,
                state=state,
                state_changed_at=NOW,
            )
        )
        db_session.flush()

    with pytest.raises(IntegrityError), db_session.begin_nested():
        add("paused")
    add("active")
    with pytest.raises(IntegrityError), db_session.begin_nested():
        add("active")


# --- configuration and account scope ---------------------------------------------


def test_configuration_update_keeps_other_settings_and_sync_state(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    lease = _take(db_session, sync)
    secret = _secret(db_session, test_user.account_id)
    row = crud_sso_directory_sync.upsert_config(
        db_session,
        connection_id=sync.connection_id,
        account_id=test_user.account_id,
        fields={"mode": "enforce", "credential_ref_id": secret.id},
    )
    assert row.id == sync.id
    assert (row.mode, row.customer_id) == ("enforce", "C0example")
    assert row.credential_ref_id == secret.id
    assert row.lease_expires_at == lease


def test_configuration_refuses_sync_state_as_a_setting(
    db_session: Session, connection: models.AccountSsoConnection
) -> None:
    with pytest.raises(ValueError, match="hold_reason"):
        crud_sso_directory_sync.upsert_config(
            db_session,
            connection_id=connection.id,
            account_id=connection.account_id,
            fields={"hold_reason": None},
        )


def test_configuration_is_account_scoped(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    other = _other_account(db_session)
    scope = {"connection_id": sync.connection_id, "account_id": other.id}
    assert crud_sso_directory_sync.get_for_connection(db_session, **scope) is None
    assert crud_sso_directory_sync.remove_config(db_session, **scope) is None
    assert not crud_sso_directory_sync.request_run(db_session, now=NOW, **scope)
    with pytest.raises(CrossAccountReferenceError):
        crud_sso_directory_sync.upsert_config(
            db_session, fields={"enabled": False}, **scope
        )
    found = crud_sso_directory_sync.get_for_connection(
        db_session, connection_id=sync.connection_id, account_id=test_user.account_id
    )
    assert found is not None and found.enabled


def test_credential_must_be_this_accounts_directory_secret(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    foreign = _secret(db_session, _other_account(db_session).id)
    wrong_kind = _secret(db_session, test_user.account_id, kind="oauth_client_secret")
    for secret_id in (foreign.id, wrong_kind.id, uuid4()):
        with pytest.raises(CrossAccountReferenceError):
            crud_sso_directory_sync.upsert_config(
                db_session,
                connection_id=sync.connection_id,
                account_id=test_user.account_id,
                fields={"credential_ref_id": secret_id},
            )


def test_removal_drops_the_sync_and_its_member_states_only(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    scope = {"connection_id": sync.connection_id, "account_id": test_user.account_id}
    crud_sso_directory_member.upsert_state(
        db_session, user_id=test_user.id, state="active", lease=None, now=NOW, **scope
    )
    removed = crud_sso_directory_sync.remove_config(db_session, **scope)
    assert removed is not None and removed.connection_id == scope["connection_id"]
    assert crud_sso_directory_sync.get_for_connection(db_session, **scope) is None
    assert crud_sso_directory_member.list_for_connection(db_session, **scope) == []
    assert crud_account_sso_connection.get_in_account(db_session, **scope) is not None


# --- lease --------------------------------------------------------------------------


def test_only_one_replica_takes_a_due_sync(
    db_session: Session, sync: models.SsoDirectorySync
) -> None:
    assert sync.id in crud_sso_directory_sync.list_due(db_session, now=NOW)
    lease = _take(db_session, sync)
    assert lease == NOW + timedelta(seconds=180)
    assert sync.last_attempt_at == NOW
    assert sync.id not in crud_sso_directory_sync.list_due(db_session, now=NOW)
    assert (
        crud_sso_directory_sync.take_lease(
            db_session, sync_id=sync.id, lease_seconds=180, now=NOW
        )
        is None
    )


@pytest.mark.parametrize("why", ["disabled", "not_due"])
def test_lease_is_refused_when_disabled_or_not_due(
    db_session: Session, sync: models.SsoDirectorySync, why: str
) -> None:
    if why == "disabled":
        sync.enabled = False
    else:
        sync.next_run_at = NOW + timedelta(seconds=1)
    db_session.flush()
    assert sync.id not in crud_sso_directory_sync.list_due(db_session, now=NOW)
    assert (
        crud_sso_directory_sync.take_lease(
            db_session, sync_id=sync.id, lease_seconds=180, now=NOW
        )
        is None
    )


def test_a_pass_that_lost_its_lease_cannot_write_or_release(
    db_session: Session, sync: models.SsoDirectorySync
) -> None:
    old = _take(db_session, sync)
    later = old + timedelta(seconds=1)
    new = _take(db_session, sync, now=later)
    due = later + timedelta(minutes=15)
    write = {"sync_id": sync.id, "lease": old}
    crud = crud_sso_directory_sync
    assert not crud.release_lease(db_session, **write)
    assert not crud.finish_success(
        db_session, next_run_at=due, result={"governed_count": 1}, **write
    )
    assert not crud.finish_failure(
        db_session, next_run_at=due, error_code="unreachable", **write
    )
    assert not crud.store_preview(db_session, counts={}, rows=[], **write)
    db_session.refresh(sync)
    assert sync.lease_expires_at == new
    assert (sync.last_success_at, sync.last_error_code, sync.preview) == (
        None,
        None,
        None,
    )
    assert crud.release_lease(db_session, sync_id=sync.id, lease=new)
    assert sync.lease_expires_at is None


def test_outcomes_release_the_lease_and_keep_the_last_good_result(
    db_session: Session, sync: models.SsoDirectorySync
) -> None:
    crud = crud_sso_directory_sync
    for expected in (1, 2):
        assert crud.finish_failure(
            db_session,
            sync_id=sync.id,
            lease=_take(db_session, sync),
            next_run_at=NOW,
            error_code="unreachable",
        )
        assert sync.consecutive_failures == expected
        assert sync.lease_expires_at is None
    assert crud.finish_success(
        db_session,
        sync_id=sync.id,
        lease=_take(db_session, sync),
        next_run_at=NOW,
        result={"governed_count": 12},
        now=NOW,
    )
    assert (sync.consecutive_failures, sync.last_error_code) == (0, None)
    assert sync.last_success_at == NOW
    due = NOW + timedelta(minutes=15)
    assert crud.finish_failure(
        db_session,
        sync_id=sync.id,
        lease=_take(db_session, sync),
        next_run_at=due,
        error_code="rate_limited",
    )
    assert sync.last_result == {"governed_count": 12}
    assert (sync.last_success_at, sync.last_error_code) == (NOW, "rate_limited")
    assert sync.next_run_at == due


def test_manual_run_is_limited_and_never_delays_a_due_pass(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    def request(now: datetime) -> bool:
        return crud_sso_directory_sync.request_run(
            db_session,
            connection_id=sync.connection_id,
            account_id=test_user.account_id,
            now=now,
        )

    assert request(NOW + timedelta(seconds=30))
    assert sync.next_run_at == NOW
    lease = _take(db_session, sync)
    assert not request(NOW + timedelta(seconds=90))
    crud_sso_directory_sync.release_lease(
        db_session,
        sync_id=sync.id,
        lease=lease,
        next_run_at=NOW + timedelta(minutes=15),
    )
    assert not request(NOW + timedelta(seconds=59))
    assert request(NOW + timedelta(seconds=60))
    assert sync.next_run_at == NOW + timedelta(seconds=60)


# --- preview, hold, staleness -----------------------------------------------------


def test_preview_keeps_totals_and_caps_rows(
    db_session: Session, sync: models.SsoDirectorySync
) -> None:
    rows = [
        {"email": f"user-{number}@example.com", "change": "remove"}
        for number in range(MAX_PREVIEW_ROWS + 5)
    ]
    assert crud_sso_directory_sync.store_preview(
        db_session,
        sync_id=sync.id,
        lease=_take(db_session, sync),
        counts={"offboard_count": len(rows)},
        rows=rows,
        now=NOW,
    )
    assert sync.preview_at == NOW
    assert sync.preview is not None
    assert sync.preview["rows"] == rows[:MAX_PREVIEW_ROWS]
    assert sync.preview["rows_total"] == MAX_PREVIEW_ROWS + 5
    assert sync.preview["counts"] == {"offboard_count": MAX_PREVIEW_ROWS + 5}


def test_hold_and_stale_markers_need_the_lease_and_an_admin_can_release(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    crud = crud_sso_directory_sync
    old = _take(db_session, sync)
    lease = _take(db_session, sync, now=old + timedelta(seconds=1))
    assert not crud.set_hold(
        db_session, sync_id=sync.id, lease=old, reason="mass_offboard"
    )
    assert not crud.set_stale_applied(db_session, sync_id=sync.id, lease=old, at=NOW)
    db_session.refresh(sync)
    assert (sync.hold_reason, sync.stale_applied_at) == (None, None)
    assert crud.set_hold(
        db_session, sync_id=sync.id, lease=lease, reason="mass_offboard"
    )
    assert crud.set_stale_applied(db_session, sync_id=sync.id, lease=lease, at=NOW)
    assert (sync.hold_reason, sync.stale_applied_at) == ("mass_offboard", NOW)
    assert crud.set_stale_applied(db_session, sync_id=sync.id, lease=lease, at=None)
    assert sync.stale_applied_at is None
    other = _other_account(db_session)
    scope = {"connection_id": sync.connection_id}
    assert not crud.release_hold(db_session, account_id=other.id, **scope)
    assert crud.release_hold(db_session, account_id=test_user.account_id, **scope)
    assert sync.hold_reason is None
    assert not crud.release_hold(db_session, account_id=test_user.account_id, **scope)


# --- member state -------------------------------------------------------------------


def test_member_upsert_moves_state_time_only_on_change(
    db_session: Session,
    connection: models.AccountSsoConnection,
    test_user: models.User,
) -> None:
    scope = {"connection_id": connection.id, "account_id": test_user.account_id}

    def put(
        state: str, minutes: int, external_id: str | None = None
    ) -> tuple[models.SsoDirectoryMember, bool]:
        return crud_sso_directory_member.upsert_state(
            db_session,
            user_id=test_user.id,
            state=state,
            external_id=external_id,
            lease=None,
            now=NOW + timedelta(minutes=minutes),
            **scope,
        )

    row, changed = put("active", 0, "1001")
    assert changed and row.state_changed_at == row.last_seen_at == NOW
    same, changed = put("active", 1)
    assert same.id == row.id and not changed
    assert same.external_id == "1001" and same.state_changed_at == NOW
    assert same.last_seen_at == NOW + timedelta(minutes=1)
    row, changed = put("unmatched", 2)
    assert changed and row.state_changed_at == NOW + timedelta(minutes=2)
    assert row.last_seen_at == NOW + timedelta(minutes=1)
    crud_sso_directory_member.set_offboarded(db_session, member=row, at=NOW, lease=None)
    row, changed = put("suspended", 3)
    assert changed and row.offboarded_at == NOW
    listed = crud_sso_directory_member.list_for_connection(
        db_session, state="suspended", **scope
    )
    assert [item.id for item in listed] == [row.id]
    assert not crud_sso_directory_member.list_for_connection(
        db_session, state="active", **scope
    )
    with pytest.raises(ValueError):
        put("paused", 4)


def test_member_writes_of_a_pass_that_lost_its_lease_are_refused(
    db_session: Session, sync: models.SsoDirectorySync, test_user: models.User
) -> None:
    crud = crud_sso_directory_member

    def put(lease: datetime, state: str) -> models.SsoDirectoryMember:
        return crud.upsert_state(
            db_session,
            connection_id=sync.connection_id,
            account_id=test_user.account_id,
            user_id=test_user.id,
            state=state,
            lease=lease,
            now=NOW,
        )[0]

    old = _take(db_session, sync)
    row = put(old, "active")
    lease = _take(db_session, sync, now=old + timedelta(seconds=1))
    with pytest.raises(DirectoryLeaseLostError):
        put(old, "suspended")
    with pytest.raises(DirectoryLeaseLostError):
        crud.set_offboarded(db_session, member=row, at=NOW, lease=old)
    db_session.refresh(row)
    assert (row.state, row.offboarded_at) == ("active", None)
    assert put(lease, "suspended").state == "suspended"
    assert (
        crud.set_offboarded(db_session, member=row, at=NOW, lease=lease).offboarded_at
        == NOW
    )


def test_member_state_never_crosses_accounts(
    db_session: Session,
    connection: models.AccountSsoConnection,
    test_user: models.User,
) -> None:
    other = _other_account(db_session)
    stranger = crud_user.create(
        db_session,
        obj_in={
            "account_id": other.id,
            "username": "directory-stranger",
            "email": "stranger@example.org",
            "is_active": True,
        },
    )
    own = {"connection_id": connection.id, "account_id": test_user.account_id}
    foreign = {"connection_id": connection.id, "account_id": other.id}
    for scope, user_id in ((own, stranger.id), (foreign, stranger.id)):
        with pytest.raises(CrossAccountReferenceError):
            crud_sso_directory_member.upsert_state(
                db_session,
                user_id=user_id,
                state="active",
                lease=None,
                now=NOW,
                **scope,
            )
    crud_sso_directory_member.upsert_state(
        db_session, user_id=test_user.id, state="active", lease=None, now=NOW, **own
    )
    crud = crud_sso_directory_member
    assert crud.list_for_connection(db_session, **foreign) == []
    assert crud.get_for_user(db_session, user_id=test_user.id, **foreign) is None
    assert crud.get_for_user(db_session, user_id=test_user.id, **own) is not None


# --- ledger source, notices and migration -------------------------------------------


def test_directory_grants_are_independent_of_other_sources(
    db_session: Session,
    connection: models.AccountSsoConnection,
    test_user: models.User,
) -> None:
    role = crud_role.create(
        db_session,
        obj_in={
            "name": f"mapped-{uuid4().hex}",
            "account_id": test_user.account_id,
            "is_system_role": False,
        },
    )

    def reconcile(source: str, *role_ids: object) -> grants.GrantDelta:
        return grants.reconcile_grants(
            db_session,
            account_id=test_user.account_id,
            connection_id=connection.id,
            membership_id=test_user.id,
            source=source,
            role_ids=set(role_ids),
        )

    assert reconcile("directory", role.id).roles_added == (role.id,)
    reconcile("oidc", role.id)
    assert reconcile("directory").roles_removed == ()
    assert reconcile("oidc").roles_removed == (role.id,)
    with pytest.raises(grants.GrantValidationError):
        reconcile("ldap", role.id)


def test_owner_notice_carries_its_own_text(
    db_session: Session, test_user: models.User
) -> None:
    def enqueue(**text: str) -> None:
        sso_enforcement.enqueue_owner_notices(
            db_session, user=test_user, recipients=[test_user], **text
        )

    enqueue(subject="Directory sync held", body_text="Review the preview.")
    enqueue()
    texts = {
        (notice.subject, notice.body_text)
        for notice in sso_enforcement.pending_notices(db_session)
    }
    assert texts == {("Directory sync held", "Review the preview."), (None, None)}
    for partial in ({"subject": "Only a subject"}, {"body_text": "Only a body"}):
        with pytest.raises(ValueError):
            enqueue(**partial)


def _migration() -> ModuleType:
    path = (
        Path(__file__).resolve().parents[2]
        / "preloop/models/alembic/versions/20270306_sso_directory.py"
    )
    spec = importlib.util.spec_from_file_location("sso_directory_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_down_and_up_withdraws_only_directory_access(
    db_session: Session,
    sync: models.SsoDirectorySync,
    test_user: models.User,
) -> None:
    roles = {
        name: crud_role.create(
            db_session,
            obj_in={
                "name": f"{name}-{uuid4().hex}",
                "account_id": test_user.account_id,
                "is_system_role": False,
            },
        ).id
        for name in ("directory", "shared", "manual")
    }
    crud_user_role.assign_role(
        db_session, user_id=test_user.id, role_id=roles["manual"]
    )
    for source, names in (
        ("directory", ("directory", "shared", "manual")),
        ("scim", ("shared",)),
    ):
        grants.reconcile_grants(
            db_session,
            account_id=test_user.account_id,
            connection_id=sync.connection_id,
            membership_id=test_user.id,
            source=source,
            role_ids={roles[name] for name in names},
        )
    sso_enforcement.enqueue_owner_notices(
        db_session,
        user=test_user,
        recipients=[test_user],
        subject="Directory sync held",
        body_text="Review the preview.",
    )
    db_session.flush()
    migration = _migration()
    connection = db_session.connection()
    tables = {"sso_directory_sync", "sso_directory_member"}
    with Operations.context(MigrationContext.configure(connection)):
        migration.downgrade()
        assert not tables & set(inspect(connection).get_table_names())
        migration.upgrade()
    assert tables <= set(inspect(connection).get_table_names())
    db_session.expire_all()
    held = {
        row.role_id
        for row in crud_user_role.get_by_user(db_session, user_id=test_user.id)
    }
    assert held & set(roles.values()) == {roles["shared"], roles["manual"]}
    assert set(db_session.scalars(select(models.SsoProvisioningGrant.source))) == {
        "scim"
    }
    assert sso_enforcement.pending_notices(db_session) == []
