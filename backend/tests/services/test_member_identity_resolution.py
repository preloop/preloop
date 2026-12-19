"""Per-member upstream identity: who is selected, and why a call is refused.

Two members of one account share one per-member server and policy. Each has a
separate grant; a scoped API key belongs to the second member. All credentials
are synthetic and nothing leaves the process.
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import upstream_connections as connections
from preloop.services.member_connections import (
    SignInRequiredError,
    check_dispatch,
    select_connection,
)
from preloop.utils.encryption import encrypt_value

TOKENS = {"a": "synthetic-token-a", "b": "synthetic-token-b"}


def caller(user: models.User, **extra: Any) -> SimpleNamespace:
    """An authenticated principal as the MCP gateway sees it."""
    base: dict[str, Any] = {
        "account_id": user.account_id,
        "user_id": user.id,
        "api_key_id": None,
        "managed_agent_id": None,
        "runtime_principal_type": None,
        "runtime_principal_id": None,
        "flow_execution_id": None,
        "runtime_session_id": None,
        "credential_type": "legacy",
    }
    return SimpleNamespace(**{**base, **extra})


@pytest.fixture
def fixture(db_session: Session) -> SimpleNamespace:
    """Account with two members, one per-member server and personal grants."""
    db = db_session
    account = crud.crud_account.create(
        db, obj_in={"organization_name": "Example workspace"}
    )
    a, b = (
        crud.crud_user.create(
            db,
            obj_in={
                "username": f"member-{uuid4()}",
                "email": f"{uuid4()}@example.com",
                "hashed_password": "unused",
                "account_id": account.id,
                "email_verified": True,
            },
        )
        for _ in range(2)
    )
    server = crud.crud_mcp_server.create(
        db,
        obj_in={
            "account_id": account.id,
            "name": "Example",
            "url": "https://upstream.example.com/mcp",
            "auth_type": "bearer",
            "auth_config": {"token": "synthetic-discovery"},
        },
    )
    server.connection_mode = "per_member"
    for member, label in ((a, "a"), (b, "b")):
        row = connections.owned(db, server, {"user_id": member.id}, create=True)
        assert row is not None
        connections.write_token(server, row, TOKENS[label])
    personal, _ = crud.crud_api_key.issue(
        db,
        obj_in={
            "account_id": account.id,
            "user_id": b.id,
            "name": "Personal client",
            "scopes": ["mcp:read", "mcp:write"],
            "context_data": {"interactive_member_id": str(b.id)},
        },
    )
    scoped, _ = crud.crud_api_key.issue(
        db,
        obj_in={
            "account_id": account.id,
            "user_id": b.id,
            "name": "Scoped worker",
            "scopes": ["mcp:read", "mcp:write"],
            "context_data": {},
        },
    )
    db.flush()
    return SimpleNamespace(
        db=db, server=server, a=a, b=b, personal=personal, scoped=scoped
    )


def refusal(f: SimpleNamespace, who: Any) -> SignInRequiredError:
    """Return the refusal raised for this caller."""
    with pytest.raises(SignInRequiredError) as raised:
        select_connection(f.db, f.server, who)
    return raised.value


def token(f: SimpleNamespace, who: Any) -> str:
    """Return the outbound bearer selected for this caller."""
    return select_connection(f.db, f.server, who)[0]["token"]


def test_each_member_reads_with_only_their_own_grant(fixture: SimpleNamespace) -> None:
    """Members, and a member's interactive key, use exactly their own grant."""
    f = fixture
    assert token(f, caller(f.a)) == TOKENS["a"]
    assert token(f, caller(f.b)) == TOKENS["b"]
    assert token(f, caller(f.b, api_key_id=f.personal.id)) == TOKENS["b"]
    _, identity, _ = select_connection(f.db, f.server, caller(f.a))
    assert identity["user_id"] == str(f.a.id)
    assert TOKENS["a"] not in json.dumps(identity)


def test_personal_sign_in_never_authorizes_a_key_or_agent(
    fixture: SimpleNamespace,
) -> None:
    """A connected owner's scoped key needs an explicit assignment, not sign-in."""
    f = fixture
    error = refusal(f, caller(f.b, api_key_id=f.scoped.id))
    assert error.details["code"] == "upstream_assignment_required"
    assert "connect_url" not in error.details
    assert str(f.scoped.id) in error.details["assignment_url"]
    agent = refusal(
        f,
        caller(
            f.b,
            runtime_principal_type="managed_agent",
            runtime_principal_id=uuid4(),
        ),
    )
    assert agent.details["code"] == "upstream_assignment_required"
    assert "connect_url" not in agent.details
    # The interactive key cannot be borrowed by another member or a flow.
    for other in (
        caller(f.a, api_key_id=f.personal.id),
        caller(f.b, api_key_id=f.personal.id, flow_execution_id=uuid4()),
    ):
        assert refusal(f, other).reason == "assignment_required"


def test_account_separation(fixture: SimpleNamespace) -> None:
    """A caller from another account never resolves this server's grants."""
    f = fixture
    stranger = caller(f.a, account_id=uuid4())
    assert refusal(f, stranger).reason == "sign_in_required"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("disconnected", "sign_in_required"),
        ("connecting", "authorization_incomplete"),
        ("reconnect_required", "reconnect_required"),
    ],
)
def test_member_recovery_names_the_actual_state(
    fixture: SimpleNamespace, state: str, reason: str
) -> None:
    """Incomplete provider authorization is distinct from never signing in."""
    f = fixture
    row = connections.owned(f.db, f.server, {"user_id": f.b.id})
    assert row is not None
    row.state = state
    for who in (caller(f.b), caller(f.b, api_key_id=f.personal.id)):
        error = refusal(f, who)
        assert error.details["code"] == f"upstream_{reason}"
        assert error.identity == {"mode": "per_member", "state": reason}
        assert error.details["connect_url"].endswith(f"connect={f.server.id}")
    # The other member is unaffected.
    assert token(f, caller(f.a)) == TOKENS["a"]


def test_connected_row_without_token_is_incomplete(fixture: SimpleNamespace) -> None:
    """A grant the provider never finished is not reported as a missing sign-in."""
    f = fixture
    row = connections.owned(f.db, f.server, {"user_id": f.b.id})
    assert row is not None
    row.encrypted_config = encrypt_value(json.dumps({}))
    assert refusal(f, caller(f.b)).reason == "authorization_incomplete"


def test_member_assignment_waits_for_consent(fixture: SimpleNamespace) -> None:
    """A connected member is not asked to connect again while consent is pending."""
    f = fixture
    connections.assign(
        f.db,
        f.server,
        agent_id=None,
        key_id=f.scoped.id,
        mode="member",
        user_id=f.b.id,
        token=None,
    )
    f.db.flush()
    worker = caller(f.b, api_key_id=f.scoped.id)
    error = refusal(f, worker)
    assert error.details == {
        "code": "upstream_consent_required",
        "server_id": str(f.server.id),
    }
    (assignment,) = connections.assignments(f.db, f.server, api_key_id=f.scoped.id)
    connections.consent(f.db, f.server, assignment["id"], f.b.id)
    assert token(f, worker) == TOKENS["b"]


def test_membership_removal_refuses_without_a_sign_in_prompt(
    fixture: SimpleNamespace,
) -> None:
    """A deactivated member's grant is unusable, and signing in cannot help."""
    f = fixture
    connections.assign(
        f.db,
        f.server,
        agent_id=None,
        key_id=f.scoped.id,
        mode="member",
        user_id=f.b.id,
        token=None,
    )
    f.db.flush()
    (assignment,) = connections.assignments(f.db, f.server, api_key_id=f.scoped.id)
    connections.consent(f.db, f.server, assignment["id"], f.b.id)
    worker = caller(f.b, api_key_id=f.scoped.id)
    snapshot = SimpleNamespace(
        account_id=f.server.account_id,
        client_config={"server_id": str(f.server.id)},
        grant_revision=str(f.server.grant_revision),
        identity=select_connection(f.db, f.server, worker)[1],
        connection_version=select_connection(f.db, f.server, worker)[2],
    )
    # A held write is revalidated after the approval wait.
    assert check_dispatch(f.db, snapshot, worker)
    f.b.is_active = False
    f.db.flush()
    assert not check_dispatch(f.db, snapshot, worker)
    for who in (caller(f.b), worker):
        error = refusal(f, who)
        assert error.details["code"] == "upstream_member_unavailable"
        assert "connect_url" not in error.details
        assert error.link is None
    assert token(f, caller(f.a)) == TOKENS["a"]


def test_held_write_revalidates_the_same_identity(fixture: SimpleNamespace) -> None:
    """An approval resumes only for the grant that was selected when it was held."""
    f = fixture
    for member in (f.a, f.b):
        who = caller(member)
        _, identity, version = select_connection(f.db, f.server, who)
        snapshot = SimpleNamespace(
            account_id=f.server.account_id,
            client_config={"server_id": str(f.server.id)},
            grant_revision=str(f.server.grant_revision),
            identity=identity,
            connection_version=version,
        )
        assert check_dispatch(f.db, snapshot, who)
        other = f.b if member is f.a else f.a
        assert not check_dispatch(f.db, snapshot, caller(other))
    # Revocation and re-sign-in invalidate a held write from the old grant.
    who = caller(f.b)
    _, identity, version = select_connection(f.db, f.server, who)
    snapshot = SimpleNamespace(
        account_id=f.server.account_id,
        client_config={"server_id": str(f.server.id)},
        grant_revision=str(f.server.grant_revision),
        identity=identity,
        connection_version=version,
    )
    connections.revoke_member(f.db, f.server, f.b.id)
    assert not check_dispatch(f.db, snapshot, who)
    assert refusal(f, who).reason == "reconnect_required"
    row = connections.owned(f.db, f.server, {"user_id": f.b.id})
    assert row is not None
    connections.write_token(f.server, row, "synthetic-token-b2")
    assert not check_dispatch(f.db, snapshot, who)
    assert token(f, who) == "synthetic-token-b2"


def test_refusals_never_carry_credentials(fixture: SimpleNamespace) -> None:
    """Messages, details and audit identity hold no token material."""
    f = fixture
    row = connections.owned(f.db, f.server, {"user_id": f.b.id})
    assert row is not None
    row.state = "reconnect_required"
    for who in (caller(f.b), caller(f.b, api_key_id=f.scoped.id)):
        error = refusal(f, who)
        public = json.dumps([str(error), error.details, error.identity])
        for secret in (*TOKENS.values(), "synthetic-discovery"):
            assert secret not in public


@pytest.mark.parametrize(
    ("reason", "code", "link"),
    [
        ("retry_later", "upstream_retry_later", False),
        ("reconnect_required", "upstream_reconnect_required", True),
        ("unknown", "upstream_sign_in_required", True),
    ],
)
def test_dispatch_refresh_failures_map_to_recovery(
    reason: str, code: str, link: bool
) -> None:
    """A provider backoff asks for a retry, not a fresh sign-in."""
    error = SignInRequiredError(str(UUID(int=1)), "Example", reason=reason)
    assert error.details["code"] == code
    assert ("connect_url" in error.details) is link


@pytest.mark.parametrize("principal", ["key", "agent"])
def test_removed_member_wins_over_pending_consent(
    fixture: SimpleNamespace, principal: str
) -> None:
    """A removed owner can never consent, so the caller is told to reassign."""
    f = fixture
    if principal == "agent":
        ref = f"agent-{uuid4()}"
        agent = models.ManagedAgent(
            account_id=f.server.account_id,
            agent_kind="custom",
            session_source_type="custom",
            session_source_id=ref,
            session_reference=ref,
            enrolled_via="runtime_session_token",
            last_seen_at=datetime.now(timezone.utc),
            lifecycle_updated_at=datetime.now(timezone.utc),
            owner_user_id=f.b.id,
            display_name="Example agent",
        )
        f.db.add(agent)
        f.db.flush()
        ids: dict[str, Any] = {"agent_id": agent.id, "key_id": None}
        who = caller(
            f.b, runtime_principal_type="managed_agent", runtime_principal_id=agent.id
        )
    else:
        ids = {"agent_id": None, "key_id": f.scoped.id}
        who = caller(f.b, api_key_id=f.scoped.id)
    connections.assign(f.db, f.server, mode="member", user_id=f.b.id, token=None, **ids)
    f.db.flush()
    pending = refusal(f, who)
    assert pending.reason == "consent_required"
    assert (
        str(pending)
        == f"Waiting for the member to allow this caller on {f.server.name}."
    )
    f.b.is_active = False
    f.db.flush()
    assert refusal(f, who).details["code"] == "upstream_member_unavailable"


def test_owner_consent_legacy_transfer_and_held_call(fixture: SimpleNamespace) -> None:
    """New owner requests require consent, legacy grants follow no transfer."""
    f = fixture
    worker = caller(f.b, api_key_id=f.scoped.id)

    def assign_owner() -> models.UpstreamAssignment:
        """Simulate an older console asking for the key owner."""
        connections.assign(
            f.db,
            f.server,
            agent_id=None,
            key_id=f.scoped.id,
            mode="owner",
            user_id=f.a.id,
            token=None,
        )
        f.db.flush()
        db: Session = f.db
        return (
            db.query(models.UpstreamAssignment).filter_by(api_key_id=f.scoped.id).one()
        )

    assignment = assign_owner()
    assert assignment.mode == "member"
    assert refusal(f, worker).reason == "consent_required"
    connections.consent(f.db, f.server, assignment.id, f.b.id)
    _, identity, version = select_connection(f.db, f.server, worker)
    assert identity["source"] == "assigned_member"
    assert identity["owner_id"] == str(f.b.id)
    assert identity["assignment_id"] == str(assignment.id)
    held = SimpleNamespace(
        account_id=f.server.account_id,
        client_config={"server_id": str(f.server.id)},
        grant_revision=str(f.server.grant_revision),
        identity=identity,
        connection_version=version,
    )
    assert check_dispatch(f.db, held, worker)
    replacement = assign_owner()
    connections.consent(f.db, f.server, replacement.id, f.b.id)
    assert not check_dispatch(f.db, held, worker)
    replacement.mode = "owner"
    replacement.consented_at = None
    f.db.flush()
    assert token(f, worker) == TOKENS["b"]
    f.scoped.user_id = f.a.id
    f.db.flush()
    assert refusal(f, worker).reason == "assignment_required"


@pytest.mark.parametrize(
    "operation", ["unassign", "revoke", "delegate", "bulk", "deactivate"]
)
def test_clear_machine_authority(fixture: SimpleNamespace, operation: str) -> None:
    """Discard only the dedicated grant when a key stops using it."""
    f = fixture

    def assign(mode: str) -> None:
        """Choose a connection for the scoped key."""
        connections.assign(
            f.db,
            f.server,
            agent_id=None,
            key_id=f.scoped.id,
            mode=mode,
            user_id=f.b.id,
            token="restricted" if mode == "service" else None,
        )
        f.db.flush()

    assign("service")
    worker = caller(f.b, api_key_id=f.scoped.id)
    assert token(f, worker) == "restricted"
    grant = connections.owned(f.db, f.server, {"api_key_id": f.scoped.id})
    assert grant
    grant.state = "reconnect_required"
    f.db.flush()
    error = refusal(f, worker)
    assert error.reason == "reconnect_required"
    assert "connect_url" not in error.details
    if operation == "bulk":
        assert (
            crud.crud_api_key.deactivate_ids(
                f.db, account_id=uuid4(), key_ids=[f.scoped.id]
            )
            == 0
        )
        assert connections.owned(f.db, f.server, {"api_key_id": f.scoped.id})
        assert (
            crud.crud_api_key.deactivate_ids(
                f.db, account_id=f.server.account_id, key_ids=[f.scoped.id]
            )
            == 1
        )
    elif operation == "deactivate":
        crud.crud_api_key.update(f.db, db_obj=f.scoped, obj_in={"is_active": False})
    elif operation == "revoke":
        crud.crud_api_key.deactivate(f.db, key_id=f.scoped.id)
    else:
        assign("member" if operation == "delegate" else "unassigned")
    assert connections.owned(f.db, f.server, {"api_key_id": f.scoped.id}) is None
    assert refusal(f, worker).reason in {"consent_required", "assignment_required"}
    assert token(f, caller(f.b)) == TOKENS["b"]


@pytest.mark.parametrize("operation", ["delete", "decommission"])
def test_agent_grant_lifecycle(fixture: SimpleNamespace, operation: str) -> None:
    """A lifecycle change cannot silently restore a dedicated account."""
    f = fixture
    ref = str(uuid4())
    agent = models.ManagedAgent(
        account_id=f.server.account_id,
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=ref,
        session_reference=ref,
        enrolled_via="runtime_session_token",
        last_seen_at=datetime.now(timezone.utc),
        lifecycle_updated_at=datetime.now(timezone.utc),
        owner_user_id=f.a.id,
        display_name="Example",
    )
    f.db.add(agent)
    f.db.flush()
    uid = agent.id
    worker = caller(f.a, managed_agent_id=uid, api_key_id=f.scoped.id)
    connections.assign(
        f.db,
        f.server,
        agent_id=uid,
        key_id=None,
        mode="service",
        user_id=None,
        token="restricted",
    )
    f.db.flush()
    assert token(f, worker) == "restricted"
    conflict = caller(
        f.a,
        managed_agent_id=uid,
        runtime_principal_type="managed_agent",
        runtime_principal_id=uuid4(),
    )
    assert refusal(f, conflict).reason == "assignment_required"
    if operation == "delete":
        crud.crud_managed_agent.remove_registry_entry(f.db, agent=agent)
    else:
        crud.crud_managed_agent.update_operator_state(
            f.db,
            account_id=str(f.server.account_id),
            agent_id=str(uid),
            lifecycle_state="decommissioned",
        )
    assert not connections.owned(f.db, f.server, {"agent_id": uid})
    assert not connections.assignments(f.db, f.server, agent_id=uid)
    assert refusal(f, worker).reason == "assignment_required"
    assert token(f, caller(f.a)) == TOKENS["a"]


@pytest.mark.parametrize(
    ("selection", "affected"),
    [("server", True), ("named", True), ("disabled", False), ("unrelated", False)],
)
def test_mode_preview_before_discovery(
    fixture: SimpleNamespace, selection: str, affected: bool
) -> None:
    """An empty catalog must not hide a caller bound to this server."""
    from preloop.models.crud import tool_sets

    f = fixture
    binding = tool_sets.save(
        f.db,
        f.server.account_id,
        f.a.id,
        None,
        name="Example set",
        slug="example-set",
        description="",
        enabled=selection != "disabled",
        include_builtins=selection == "unrelated",
        members=set()
        if selection == "unrelated"
        else {(f.server.id, "lookup" if selection == "named" else None)},
        read_only=True,
        validate_inventory=False,
        commit=False,
    )
    f.scoped.tool_set_id = binding.id
    for mode in ("per_member", "shared"):
        f.server.connection_mode = mode
        f.db.flush()
        result = connections.mode_change(f.db, f.server.id, f.a)
        ids = {caller["principal_id"] for caller in result["callers"]}
        assert (f.scoped.id in ids) is affected


def test_rebound_key_is_not_an_independent_assignment(fixture: SimpleNamespace) -> None:
    """A managed runtime cannot retain the previous key's setup or dedicated use."""
    f = fixture
    uid = f.scoped.id
    connections.assign(
        f.db,
        f.server,
        agent_id=None,
        key_id=uid,
        mode="service",
        user_id=None,
        token="restricted",
    )
    f.db.flush()
    grant = connections.owned(f.db, f.server, {"api_key_id": uid})
    assert grant and connections.service_assignment_id(f.db, f.server, grant)
    crud.crud_api_key.update(
        f.db,
        db_obj=f.scoped,
        obj_in={
            "context_data": {
                "runtime_principal": {"type": "managed_agent", "id": str(uuid4())}
            }
        },
    )
    assert connections.service_assignment_id(f.db, f.server, grant) is None
    assert not connections.machine_roster(
        f.db, f.server, f.a, kind="key", principal_id=uid
    )
    assert refusal(f, caller(f.b, api_key_id=uid)).reason == "assignment_required"


@pytest.mark.parametrize(
    ("scopes", "context", "allowed"),
    [
        (["mcp:read"], {}, False),
        (["mcp:write"], {"read_only_review": True}, False),
        (["view_mcp_servers"], {}, False),
        (["mcp:write"], {}, True),
        ([], {}, True),
    ],
)
def test_machine_eligibility_stays_consistent(
    fixture: SimpleNamespace, scopes: list[str], context: dict[str, bool], allowed: bool
) -> None:
    """A read-only key cannot keep, display or acquire dedicated authority."""
    f = fixture
    uid = f.scoped.id
    selector = {"api_key_id": uid}
    worker = caller(f.b, **selector)

    def assign() -> None:
        connections.assign(
            f.db,
            f.server,
            agent_id=None,
            key_id=uid,
            mode="service",
            user_id=None,
            token="restricted",
        )

    assign()
    grant = connections.owned(f.db, f.server, selector)
    assert grant
    f.scoped.scopes = scopes
    f.scoped.context_data = context
    f.db.flush()
    roster = connections.machine_roster(
        f.db, f.server, f.a, kind="key", principal_id=uid
    )
    assert bool(roster) is allowed
    assert bool(connections.service_assignment_id(f.db, f.server, grant)) is allowed
    if allowed:
        assert token(f, worker) == "restricted"
        assign()
    else:
        assert refusal(f, worker).reason == "assignment_required"
        with pytest.raises(connections.ConnectionUnavailableError):
            assign()


def test_service_key_held_dispatch_and_stale_rejection(
    fixture: SimpleNamespace,
) -> None:
    """A header change invalidates a held call and a late 401 cannot reject its replacement."""
    f = fixture
    f.server.auth_type = "oauth"
    f.server.auth_config = {}
    f.db.flush()
    uid = f.scoped.id
    worker = caller(f.b, api_key_id=uid)

    def assign(value: str) -> None:
        connections.assign(
            f.db,
            f.server,
            agent_id=None,
            key_id=uid,
            mode="service",
            user_id=None,
            token=value,
        )

    assign("first")
    auth, identity, version = select_connection(f.db, f.server, worker)
    assert auth == {"token": "first"}
    assert identity["credential_kind"] == "key"
    held = SimpleNamespace(
        account_id=f.server.account_id,
        client_config={"server_id": str(f.server.id)},
        grant_revision=str(f.server.grant_revision),
        identity=identity,
        connection_version=version,
    )
    assert check_dispatch(f.db, held, worker)
    crud.crud_mcp_server.update(
        f.db, db_obj=f.server, obj_in={"agent_key_header": "X-Example"}
    )
    assert not check_dispatch(f.db, held, worker)
    connections.mark_rejected(
        f.db,
        f.server.id,
        UUID(identity["connection_id"]),
        version,
        UUID(held.grant_revision),
    )
    auth, current, _ = select_connection(f.db, f.server, worker)
    assert current == identity
    assert auth == {"api_key": "first", "key_name": "X-Example"}
    held.grant_revision = str(f.server.grant_revision)
    assert check_dispatch(f.db, held, worker)
    assign("second")
    connections.mark_rejected(
        f.db, f.server.id, UUID(identity["connection_id"]), version
    )
    assert not check_dispatch(f.db, held, worker)
    assert select_connection(f.db, f.server, worker)[0] == {
        "api_key": "second",
        "key_name": "X-Example",
    }
