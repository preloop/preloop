"""Deleting an account removes every row it owns, whatever table it is in.

Deleting a subaccount (or purging an account) deletes the ``account`` row and
relies on foreign keys for the rest. A new table whose key has no ``ON
DELETE`` action, or a protective key the cascade reaches in the wrong order,
turns that delete into an ``IntegrityError``. Both tests below read the
migrated schema, so a new table is covered without editing them:

* the catalog test walks every key from ``account`` and ``user`` outwards;
* the seeded test commits one row in every table reachable from ``account``
  and deletes the account the way the subaccount route does.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import uuid
import warnings
from typing import Any, Callable, Iterator

import pytest
from sqlalchemy import Connection, Engine, MetaData, Table, inspect, text
from sqlalchemy import types as satypes
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.exc import IntegrityError, SAWarning
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_user_invitation
from preloop.models.crud.base import CRUDBase

logger = logging.getLogger(__name__)

#: Keys into account data that are allowed to refuse the delete, and why.
ALLOWED_BLOCKERS = {
    # A parent with subaccounts cannot be deleted; the route says so first.
    "fk_account_parent": "subaccounts must be deleted or detached first",
    # Only a root names itself; a subaccount's root is its parent.
    "fk_account_root": "self reference of a root account",
    # Inherited member rows are deleted before the account, by the route.
    "fk_user_access_grant": "inherited memberships are removed by the route",
}

#: Tables the generic seeder cannot fill on its own, with the reason. Keep
#: this short: a table listed here is not exercised by the seeded delete.
UNSEEDED = {
    "issueembedding": "pgvector column of a fixed dimension",
}

#: Values the generic seeder cannot derive: multi-column checks and keys to
#: tables outside the account (the permission catalog).
OVERRIDES: dict[str, Callable[[Connection, dict[str, dict]], dict[str, Any]]] = {
    # The generic fix tries quoted literals; the line is a number.
    "hosted_allowance_notice": lambda conn, seeded: {
        "basis": "monthly",
        "threshold": 50,
    },
    "access_rule": lambda conn, seeded: {"actions": ["tool:call"]},
    # Exercise the runner foreign key with a valid local server shape.
    "mcp_server": lambda conn, seeded: {
        "transport": "runner",
        "url": "",
        "auth_type": "none",
        "connection_mode": "shared",
        "runner_generation": "a" * 64,
    },
    "runner_share_grant": lambda conn, seeded: {"scopes": ["flows"]},
    "entitlement_enforcement_setting": lambda conn, seeded: {
        "scope": str(seeded["account"]["id"])
    },
    "upstream_connection": lambda conn, seeded: {"agent_id": None, "api_key_id": None},
    "upstream_assignment": lambda conn, seeded: {"api_key_id": None, "mode": "member"},
    "sso_provisioning_grant": lambda conn, seeded: {"team_membership_id": None},
    # A call belongs to a session or to a flow run, never both.
    "gateway_call_body": lambda conn, seeded: {"flow_execution_id": None},
    "scim_resource": lambda conn, seeded: {"kind": "Users", "mapping_id": None},
    "role_permission": lambda conn, seeded: {
        "permission_id": conn.execute(
            text("SELECT id FROM permission ORDER BY name LIMIT 1")
        ).scalar_one()
    },
}

_FKS = text(
    """
    SELECT c.conname, src.relname AS src, tgt.relname AS tgt,
           c.confdeltype, c.condeferrable, c.condeferred
    FROM pg_constraint c
    JOIN pg_class src ON src.oid = c.conrelid
    JOIN pg_class tgt ON tgt.oid = c.confrelid
    JOIN pg_namespace n ON n.oid = src.relnamespace
    WHERE c.contype = 'f' AND n.nspname = current_schema()
    """
)


def _cascade_closure(fks: list[Any]) -> set[str]:
    """Tables whose rows an account delete removes through cascading keys."""
    closure = {"account", "user"}
    grew = True
    while grew:
        grew = False
        for fk in fks:
            if fk.tgt in closure and fk.confdeltype == "c" and fk.src not in closure:
                closure.add(fk.src)
                grew = True
    return closure


def test_every_key_into_account_data_cascades_nulls_or_defers(
    db_session: Session,
) -> None:
    """No key refuses an account delete.

    A key that points into the rows an account delete removes must cascade,
    set null, or (for a key between two rows the account owns) be a
    deferrable ``NO ACTION`` key, which the delete checks at commit.
    """
    fks = list(db_session.execute(_FKS))
    closure = _cascade_closure(fks)
    offenders = []
    for fk in fks:
        if fk.tgt not in closure or fk.conname in ALLOWED_BLOCKERS:
            continue
        if fk.confdeltype in ("c", "n", "d"):
            continue
        if fk.confdeltype == "a" and fk.src in closure and fk.condeferrable:
            continue
        action = {"a": "NO ACTION", "r": "RESTRICT"}[fk.confdeltype]
        offenders.append(f"{fk.conname}: {fk.src} -> {fk.tgt} ({action})")
    assert offenders == [], (
        "These keys stop an account delete. Give them ON DELETE CASCADE or "
        "SET NULL, or make a key between two rows of one account DEFERRABLE "
        "INITIALLY IMMEDIATE:\n" + "\n".join(sorted(offenders))
    )


def test_rows_that_outlive_the_account_defer_their_keys(db_session: Session) -> None:
    """A row the delete keeps, with several keys into it, defers those keys.

    A usage row survives its account: each of its keys into the account's
    data is ``SET NULL``. When one delete nulls two of its columns, Postgres
    re-checks every key of a row this transaction already updated, and the
    second ``SET NULL`` finds the first column's parent (an API key, say)
    already gone. Deferred keys are checked at commit, once every column is
    null.
    """
    fks = list(db_session.execute(_FKS))
    closure = _cascade_closure(fks)
    into_closure: dict[str, list[Any]] = {}
    for fk in fks:
        if fk.tgt in closure and fk.src not in closure:
            into_closure.setdefault(fk.src, []).append(fk)
    offenders = [
        f"{fk.conname}: {fk.src} -> {fk.tgt}"
        for keys in into_closure.values()
        if len(keys) > 1
        for fk in keys
        if not fk.condeferrable or fk.condeferred
    ]
    assert offenders == [], (
        "Make these keys DEFERRABLE INITIALLY IMMEDIATE (other statements "
        "still check them at once):\n" + "\n".join(sorted(offenders))
    )


def test_protected_account_references_are_immediate_by_default() -> None:
    """The ORM must permit deferral only when the transaction requests it."""
    for column in (models.UserInvitation.tool_set_id, models.AgentSettings.flow_id):
        (key,) = column.foreign_keys
        assert key.ondelete in (None, "NO ACTION")
        assert key.deferrable is True
        assert key.initially == "IMMEDIATE"


def test_pending_invitation_protects_its_tool_set(
    db_session: Session, test_user: models.User
) -> None:
    """A standalone delete must fail even without the API's usage check."""
    sets = CRUDBase(models.ToolSet)
    tools = sets.create(
        db_session,
        obj_in={"account_id": test_user.account_id, "name": "Read", "slug": "read"},
    )
    crud_user_invitation.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "invited_by": test_user.id,
            "email": "invitee@example.com",
            "tool_set_id": tools.id,
        },
    )
    with pytest.raises(IntegrityError, match="fk_user_invitation_tool_set"):
        with db_session.begin_nested():
            sets.delete_where_in(db_session, column="id", values=[tools.id])


def test_agent_settings_protect_the_bound_flow(
    db_session: Session, test_user: models.User
) -> None:
    """A standalone delete must fail while the agent still names this flow."""
    flows = CRUDBase(models.Flow)
    flow = flows.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "builtin_agent": True,
            "name": "System flow",
            "prompt_template": "Example",
            "agent_config": {},
        },
    )
    CRUDBase(models.AgentSettings).create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "flow_id": flow.id,
            "tools": [],
            "held": [],
        },
    )
    with pytest.raises(IntegrityError, match="agent_settings_flow_id_fkey"):
        with db_session.begin_nested():
            flows.delete_where_in(db_session, column="id", values=[flow.id])


# ---------------------------------------------------------------------------
# Seeded delete
# ---------------------------------------------------------------------------


def _value(column: Any, n: int) -> Any:
    """A synthetic value for a required column of ``column``'s type."""
    kind = column.type
    if isinstance(kind, satypes.Enum) and kind.enums:
        return kind.enums[0]
    if isinstance(kind, (pg.UUID, satypes.Uuid)):
        return uuid.uuid4()
    if isinstance(kind, pg.ARRAY):
        return []
    if isinstance(kind, (pg.JSONB, satypes.JSON)):
        return {}
    if isinstance(kind, satypes.Boolean):
        return False
    if isinstance(kind, (satypes.Integer, satypes.Numeric, satypes.Float)):
        return 1
    if isinstance(kind, satypes.DateTime):
        return dt.datetime.now(dt.UTC)
    if isinstance(kind, satypes.Date):
        return dt.date.today()
    if isinstance(kind, satypes.Interval):
        return dt.timedelta(days=1)
    if isinstance(kind, satypes.LargeBinary):
        return b"x"
    if isinstance(kind, pg.INET):
        return "192.0.2.1"
    if isinstance(kind, satypes.String):
        return f"seed-{n}-{uuid.uuid4().hex[:8]}"[: kind.length or 64]
    return None


# PostgreSQL prints a migrated list as ``ARRAY['a'::...]`` and the same list
# loaded from a dump as ``ARRAY[('a'::...)::text]``.
_CHECK_CHOICES = (
    re.compile(r"\(?(\w+)\)?(?:::[\w ]+)? = ANY \(\(?ARRAY\[\(?'([^']*)'"),
    re.compile(r"\(?(\w+)\)?(?:::[\w ]+)? = '([^']*)'"),
)


def _check_fix(conn: Connection, table: Table, row: dict, message: str) -> bool:
    """Pick a value a failed check constraint allows; False when none fits."""
    found = re.search(r'violates check constraint "([^"]+)"', message)
    if not found:
        return False
    definition = conn.execute(
        # A partition repeats its parent's constraints under the same name.
        text(
            "SELECT DISTINCT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conname=:n"
        ),
        {"n": found.group(1)},
    ).scalar_one()
    for pattern in _CHECK_CHOICES:
        for column, choice in pattern.findall(definition):
            if column in table.c and row.get(column) != choice:
                row[column] = choice
                return True
    return False


def _insert(
    conn: Connection, table: Table, seeded: dict[str, dict], failures: dict
) -> bool:
    """Insert one row into ``table`` pointing at rows already seeded."""
    row: dict[str, Any] = {}
    for fk in table.foreign_key_constraints:
        parent = seeded.get(fk.referred_table.name)
        if parent is None:
            continue
        for element in fk.elements:
            if element.column.name in parent:
                row.setdefault(element.parent.name, parent[element.column.name])
    if table.name in OVERRIDES:
        row.update(OVERRIDES[table.name](conn, seeded))
    for column in table.columns:
        if column.name in row:
            continue
        if column.nullable or column.server_default is not None:
            continue
        if column.foreign_keys:
            failures[table.name] = f"needs an unseeded parent for {column.name}"
            return False
        value = _value(column, len(seeded))
        if value is None:
            failures[table.name] = f"no synthetic value for {column.type!r}"
            return False
        row[column.name] = value
    for _ in range(16):
        savepoint = conn.begin_nested()
        try:
            inserted = conn.execute(
                table.insert().values(**row).returning(*table.columns)
            )
            seeded[table.name] = dict(inserted.mappings().one())
            savepoint.commit()
            failures.pop(table.name, None)
            return True
        except Exception as exc:  # noqa: BLE001 - reported below
            savepoint.rollback()
            message = str(getattr(exc, "orig", exc))
            failures[table.name] = message.splitlines()[0]
            if not _check_fix(conn, table, row, message):
                return False
    return False


def _reachable(metadata: MetaData) -> set[str]:
    """Tables with a foreign key path to ``account``."""
    reach = {"account"}
    grew = True
    while grew:
        grew = False
        for table in metadata.tables.values():
            if table.name in reach:
                continue
            if any(fk.column.table.name in reach for fk in table.foreign_keys):
                reach.add(table.name)
                grew = True
    return reach


def _account_row(account_id: uuid.UUID, path: list[uuid.UUID]) -> dict:
    return {
        "id": account_id,
        "organization_name": f"Example {account_id.hex[:8]}",
        "is_active": True,
        "email_verified": True,
        "is_superuser": False,
        "root_account_id": path[0],
        "parent_account_id": path[-2] if len(path) > 1 else None,
        "hierarchy_path": path,
        "hierarchy_depth": len(path) - 1,
    }


@pytest.fixture
def seeded_subaccount(
    db_engine: Engine,
) -> Iterator[tuple[uuid.UUID, dict[str, dict], dict[str, str]]]:
    """Commit a parent, a subaccount, and one subaccount row per table."""
    metadata = MetaData()
    with db_engine.connect() as conn:
        partitions = set(
            conn.execute(
                text("SELECT relname FROM pg_class WHERE relispartition")
            ).scalars()
        )
    # Rows reach a partition through the table it belongs to.
    metadata.reflect(db_engine, only=lambda name, _: name not in partitions)
    account = metadata.tables["account"]
    parent_id, child_id = uuid.uuid4(), uuid.uuid4()
    reachable = _reachable(metadata)
    seeded: dict[str, dict] = {}
    failures: dict[str, str] = {}
    with db_engine.begin() as conn:
        conn.execute(account.insert().values(**_account_row(parent_id, [parent_id])))
        conn.execute(
            account.insert().values(**_account_row(child_id, [parent_id, child_id]))
        )
        seeded["account"] = {"id": child_id}
        with warnings.catch_warnings():
            # Key cycles (account and user) cannot be sorted; handled below.
            warnings.simplefilter("ignore", SAWarning)
            pending = [
                t for t in metadata.sorted_tables if t.name in reachable - {"account"}
            ]
        # Several passes: key cycles leave some parents after their children.
        progress = True
        while pending and progress:
            progress = False
            for table in list(pending):
                if _insert(conn, table, seeded, failures):
                    pending.remove(table)
                    progress = True
    try:
        yield child_id, seeded, failures
    finally:
        # Best effort: when the delete under test failed, so may this one.
        try:
            with db_engine.begin() as conn:
                conn.execute(
                    text('DELETE FROM "user" WHERE account_id = :a'), {"a": child_id}
                )
                conn.execute(account.delete().where(account.c.id == child_id))
                conn.execute(account.delete().where(account.c.id == parent_id))
        except Exception:  # noqa: BLE001 - the test result already says why
            logger.warning("Could not remove seeded accounts", exc_info=True)


def _seed_gateway_usage(conn: Connection, seeded: dict[str, dict]) -> uuid.UUID:
    """Record a gateway request made with one of the subaccount's own keys.

    Shaped like real gateway traffic: account, key, model and session are
    set, and no flow. Unlike the generic row, no ORM relationship reaches it
    before the account goes, so its keys are nulled inside the delete.
    """
    usage_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO api_usage (id, account_id, api_key_id, ai_model_id,"
            " runtime_session_id, action_type, endpoint, method, status_code,"
            " duration, timestamp) VALUES (:id, :account, :key, :model,"
            " :session, 'model_gateway', '/v1/messages', 'POST', 200, 0.5, now())"
        ),
        {
            "id": usage_id,
            "account": seeded["account"]["id"],
            "key": seeded["api_key"]["id"],
            "model": seeded["ai_model"]["id"],
            "session": seeded["runtime_session"]["id"],
        },
    )
    return usage_id


def _delete_with_orm(db_engine: Engine, child_id: uuid.UUID) -> None:
    """As the subaccount route does it: member rows, then the account."""
    with Session(db_engine) as session:
        for user in session.query(models.User).filter_by(account_id=child_id):
            session.delete(user)
        session.flush()
        session.delete(session.get(models.Account, child_id))
        session.commit()


def _delete_with_sql(db_engine: Engine, child_id: uuid.UUID) -> None:
    """Without the ORM: every dependent row is left to the keys."""
    with db_engine.begin() as conn:
        conn.execute(text("SET CONSTRAINTS ALL DEFERRED"))
        conn.execute(text('DELETE FROM "user" WHERE account_id = :a'), {"a": child_id})
        conn.execute(text("DELETE FROM account WHERE id = :a"), {"a": child_id})


@pytest.mark.parametrize("delete", [_delete_with_orm, _delete_with_sql])
def test_deleting_a_subaccount_seeded_in_every_table(
    db_engine: Engine,
    seeded_subaccount: tuple[uuid.UUID, dict[str, dict], dict[str, str]],
    delete: Callable[[Engine, uuid.UUID], None],
) -> None:
    """Every account-scoped table is seeded, and the delete removes it all."""
    child_id, seeded, failures = seeded_subaccount
    unexpected = {t: why for t, why in failures.items() if t not in UNSEEDED}
    assert unexpected == {}, (
        "The seeder could not fill these tables; teach it how (or list the "
        f"table in UNSEEDED with a reason): {unexpected}"
    )
    # The tables behind the reported failure, by name.
    for table in (
        "policy_snapshot",
        "extension_decision_event",
        "discovered_extension",
        "claude_org_connection",
        "gateway_subject",
        "managed_agent",
        "client_version_logs",
        "discovery_device",
        "extension_enforcement_policy",
        "subscription_quota",
        "issuecomplianceresult",
        "gateway_call_body",
    ):
        assert table in seeded, table
    # The key that needs the deferral only counts when it points at a row.
    assert seeded["gateway_call_body"]["tools_context_id"] is not None

    # A protected row on its own still cannot go while a CI identity uses it.
    with db_engine.connect() as conn, conn.begin():
        with pytest.raises(IntegrityError, match="ci_principal_project_id_fkey"):
            conn.execute(
                text("DELETE FROM project WHERE id = :p"),
                {"p": seeded["ci_principal"]["project_id"]},
            )

    # Usage made with the subaccount's own keys (#2748 follow-up).
    assert seeded["api_usage"]["api_key_id"] == seeded["api_key"]["id"]
    with db_engine.begin() as conn:
        usage_ids = [seeded["api_usage"]["id"], _seed_gateway_usage(conn, seeded)]
        # The other rows that outlive the account, with every reference set.
        user_id = seeded["user"]["id"]
        conn.execute(
            text(
                "UPDATE person SET primary_user_id = :u, last_active_user_id = :u"
                " WHERE id = :p"
            ),
            {"u": user_id, "p": seeded["person"]["id"]},
        )
        conn.execute(
            text("UPDATE event SET account_id = :a, user_id = :u WHERE id = :e"),
            {"a": child_id, "u": user_id, "e": seeded["event"]["id"]},
        )

    try:
        delete(db_engine, child_id)

        # Usage is billing history: it outlives the account, detached from it.
        with db_engine.connect() as conn:
            kept = conn.execute(
                text(
                    "SELECT account_id, api_key_id, ai_model_id, runtime_session_id"
                    " FROM api_usage WHERE id = ANY(:ids)"
                ),
                {"ids": usage_ids},
            ).all()
            person = conn.execute(
                text(
                    "SELECT primary_user_id, last_active_user_id FROM person"
                    " WHERE id = :p"
                ),
                {"p": seeded["person"]["id"]},
            ).one()
            event = conn.execute(
                text("SELECT account_id, user_id FROM event WHERE id = :e"),
                {"e": seeded["event"]["id"]},
            ).one_or_none()
        assert [tuple(row) for row in kept] == [(None, None, None, None)] * 2
        assert tuple(person) == (None, None)
        # Account.events cascades in the ORM, so the route deletes the event;
        # without the ORM the key keeps it, detached.
        expected_event = None if delete is _delete_with_orm else (None, None)
        assert (event and tuple(event)) == expected_event
    finally:
        # Detached rows survive the account; do not leak them to other tests.
        with db_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM api_usage WHERE id = ANY(:ids)"), {"ids": usage_ids}
            )
            conn.execute(
                text("DELETE FROM event WHERE id = :e"), {"e": seeded["event"]["id"]}
            )
            conn.execute(
                text("DELETE FROM person WHERE id = :p"),
                {"p": seeded["person"]["id"]},
            )

    left = []
    with db_engine.connect() as conn:
        for fk in inspect(conn).get_multi_foreign_keys().items():
            (_, table), keys = fk
            for key in keys:
                if key["referred_table"] != "account":
                    continue
                for column in key["constrained_columns"]:
                    count = conn.execute(
                        text(f'SELECT count(*) FROM "{table}" WHERE "{column}" = :a'),
                        {"a": child_id},
                    ).scalar_one()
                    if count:
                        left.append(f"{table}.{column}: {count}")
    assert left == []
