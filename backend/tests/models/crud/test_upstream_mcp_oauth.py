"""Real PostgreSQL worker isolation and atomic upstream OAuth lifecycle tests."""

import asyncio
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import sessionmaker

from preloop.models import models
from preloop.models.crud import crud_mcp_server
from preloop.models.crud.upstream_mcp_oauth import (
    CRUDUpstreamMCPOAuth,
    OAuthContextError,
)
from preloop.services.upstream_mcp_oauth import (
    OAuthHTTP,
    OAuthTokenError,
    UpstreamMCPOAuthService,
)

RESOURCE = "https://resource.example.com/mcp"
ISSUER = "https://identity.example.com"
CALLBACK = "https://console.example.com/api/v1/mcp-servers/oauth/callback"
CONFIG = {
    "issuer": ISSUER,
    "resource": RESOURCE,
    "client_id": "synthetic-client",
    "client_secret": "synthetic-client-secret",
    "token_endpoint": ISSUER + "/token",
    "authorization_endpoint": ISSUER + "/authorize",
    "redirect_uri": CALLBACK,
}


@pytest.fixture
def storage():
    from preloop.models import crud

    engine = create_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(engine)
    with factory() as db:
        account = models.Account(organization_name="Synthetic MCP OAuth")
        db.add(account)
        db.flush()
        user = models.User(
            account_id=account.id,
            username=str(uuid4()),
            email=f"{uuid4()}@example.com",
            hashed_password="synthetic",
            is_active=True,
        )
        db.add(user)
        db.flush()
        edit = crud.crud_permission.get_by_name(db, name="edit_mcp_servers")
        assert edit is not None and edit.is_active
        crud.crud_role.create(
            db,
            obj_in={
                "account_id": account.id,
                "name": "MCP server editor",
                "role_permissions": [models.RolePermission(permission_id=edit.id)],
                "user_roles": [models.UserRole(user_id=user.id)],
            },
            commit=False,
        )
        server = crud_mcp_server.create(
            db,
            obj_in=dict(
                account_id=account.id,
                name="Synthetic OAuth",
                url=RESOURCE,
                auth_type="oauth",
                auth_config=CONFIG,
                status="active",
            ),
        )
        ids = account.id, user.id, server.id
    yield factory, ids
    with factory() as db:
        crud_mcp_server.remove(db, id=ids[2], account_id=str(ids[0]))
        db.execute(delete(models.User).where(models.User.id == ids[1]))
        db.execute(delete(models.Account).where(models.Account.id == ids[0]))
        db.commit()
    engine.dispose()


def begin(storage):
    factory, (account, user, server) = storage
    store = CRUDUpstreamMCPOAuth()
    with factory() as db:
        snapshot = store.setup(db, server, account)
        store.begin(
            db,
            snapshot,
            user_id=user,
            state="synthetic-state",
            browser_nonce="synthetic-browser",
            verifier="synthetic-verifier",
            config=CONFIG,
        )
    return store


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("none", "connecting"),
        ("expired", "reconnect_required"),
        ("old_version", "reconnect_required"),
        ("changed_config", "disconnected"),
        ("wrong_account", "disconnected"),
        ("non_oauth", None),
    ],
)
def test_batch_states_preserve_handshake_and_owner_checks(
    storage, change: str, expected: str | None
) -> None:
    store = begin(storage)
    factory, (_, _, server_id) = storage
    with factory() as db:
        server = db.get(models.MCPServer, server_id)
        transaction = (
            db.query(models.UpstreamMCPOAuthTransaction)
            .filter_by(server_id=server_id)
            .one()
        )
        if change == "expired":
            transaction.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        elif change == "old_version":
            transaction.version -= 1
        elif change == "changed_config":
            server.url += "/changed"
        elif change == "wrong_account":
            # Use a detached row to test the requested owner without persisting
            # an invalid tenant relationship.
            db.expunge(server)
            server.account_id = uuid4()
        elif change == "non_oauth":
            server.auth_type = "none"
        assert store.states_for_servers(db, [server]) == {server_id: expected}
        if change in {"none", "expired"}:
            assert server.status == "error"
            assert server.last_error == "Sign-in not completed. Saved client ID."
        db.rollback()


def consume(store, db, **overrides):
    return store.consume(
        db,
        **{
            "state": "synthetic-state",
            "browser_nonce": "synthetic-browser",
            "redirect_uri": CALLBACK,
            **overrides,
        },
    )


def grant(storage, **overrides):
    store = begin(storage)
    factory, _ = storage
    with factory() as db:
        snapshot = consume(store, db)
        assert store.complete(
            db,
            snapshot,
            {
                **CONFIG,
                "access_token": "synthetic-old-access",
                "refresh_token": "synthetic-old-refresh",
                "expires_at": time.time() - 1,
                **overrides,
            },
        )
    return store


def test_cross_worker_authorization_is_encrypted_and_single_use(storage):
    begin(storage)
    factory, (_, _, server) = storage
    with factory() as db:
        row = db.query(models.UpstreamMCPOAuthTransaction).one()
        assert "synthetic" not in row.context_encrypted
        assert row.state_hash != "synthetic-state"
        assert row.to_dict().keys() == {"expires_at"}
        snapshot = consume(CRUDUpstreamMCPOAuth(), db)
        assert snapshot.verifier == "synthetic-verifier"
        assert "synthetic-client-secret" not in repr(snapshot)
        assert CRUDUpstreamMCPOAuth().complete(
            db, snapshot, {**CONFIG, "access_token": "synthetic-access"}
        )
        stored = db.get(models.MCPServer, server)
        assert "access_token" not in stored.auth_config
        assert "client_secret" not in stored.auth_config
        assert CRUDUpstreamMCPOAuth().state(db, stored) == "connected"
    with factory() as db, pytest.raises(OAuthContextError):
        consume(CRUDUpstreamMCPOAuth(), db)


def test_pre_document_transaction_finishes_without_registration(
    storage: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pending legacy browser grant has no proof for dynamic registration."""
    import json

    from preloop.models.crud import upstream_mcp_oauth

    encrypt = upstream_mcp_oauth.encrypt_value

    def legacy_context(value: str) -> str:
        """Encode the earlier transaction layout without new optional fields."""
        context = json.loads(value)
        if "verifier" in context:
            context.pop("fallback_metadata")
            context.pop("connection_mode")
        return encrypt(json.dumps(context))

    with monkeypatch.context() as legacy:
        legacy.setattr(upstream_mcp_oauth, "encrypt_value", legacy_context)
        store = begin(storage)
    factory, (_, user_id, _) = storage
    with factory() as db:
        attempt = consume(store, db)
        assert attempt.initiator_id == user_id and attempt.fallback_metadata is None
        assert store.complete(db, attempt, {**CONFIG, "access_token": "fixture"})
        with pytest.raises(OAuthContextError):
            consume(store, db)


def test_concurrent_consumption_has_one_winner(storage):
    begin(storage)
    factory, _ = storage
    barrier = threading.Barrier(2)

    def worker():
        with factory() as db:
            barrier.wait()
            try:
                return consume(CRUDUpstreamMCPOAuth(), db)
            except OAuthContextError:
                return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: worker(), range(2)))
    assert sum(result is not None for result in results) == 1


@pytest.mark.parametrize(
    "override",
    [
        {"browser_nonce": "wrong"},
        {"account_id": uuid4()},
        {"server_id": uuid4()},
        {"issuer": "https://other.example.com"},
        {"redirect_uri": CALLBACK + "/wrong"},
    ],
)
def test_mismatched_binding_cannot_consume(storage, override):
    store = begin(storage)
    with storage[0]() as db, pytest.raises(OAuthContextError):
        consume(store, db, **override)
    with storage[0]() as db:
        assert consume(store, db).server_id == storage[1][2]


def test_expired_and_revoked_principal_cannot_consume(storage):
    store = begin(storage)
    with storage[0]() as db:
        transaction = db.query(models.UpstreamMCPOAuthTransaction).one()
        transaction.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        with pytest.raises(OAuthContextError):
            consume(store, db)
        db.rollback()
        assert store.cleanup(db) == 1
        db.commit()
    begin(storage)
    with storage[0]() as db:
        db.get(models.User, storage[1][1]).auth_generation = 1
        db.commit()
        with pytest.raises(OAuthContextError):
            consume(store, db)


@pytest.mark.parametrize("action", ["replacement", "remove", "disconnect"])
def test_configuration_change_invalidates_pending_state(storage, action):
    store = begin(storage)
    factory, (account, _, server) = storage
    with factory() as db:
        if action == "replacement":
            crud_mcp_server.update(
                db,
                db_obj=db.get(models.MCPServer, server),
                obj_in={"auth_config": {**CONFIG, "client_id": "replacement"}},
            )
        elif action == "remove":
            crud_mcp_server.remove(db, id=server, account_id=str(account))
        else:
            store.disconnect(db, server, account)
        if action != "remove":
            saved = crud_mcp_server.get(db, id=server, account_id=str(account))
            assert saved.last_error is None
            assert saved.status == "active"
    with factory() as db, pytest.raises(OAuthContextError):
        consume(store, db)


@pytest.mark.asyncio
async def test_two_workers_refresh_once_and_rotate_atomically(storage):
    grant(storage, expires_at=time.time() + 30)
    factory, (_, _, server) = storage
    calls = []

    class Provider(OAuthHTTP):
        async def post(self, url, **kwargs):
            calls.append(kwargs["data"])
            await asyncio.sleep(0.1)
            return {
                "access_token": "synthetic-new-access",
                "refresh_token": "synthetic-new-refresh",
                "expires_in": 3600,
            }

    services = [
        UpstreamMCPOAuthService(session_factory=factory, http_factory=Provider)
        for _ in range(2)
    ]
    results = await asyncio.gather(
        *(service.credentials(server) for service in services)
    )
    assert len(calls) == 1
    assert {result.version for result in results} == {results[0].version}
    assert all(
        result.config["access_token"] == "synthetic-new-access"
        and result.config["refresh_token"] == "synthetic-new-refresh"
        for result in results
    )
    with factory() as db:
        row = db.query(models.UpstreamMCPOAuthConnection).one()
        assert row.lease_id is None
        secret = db.get(models.SecretReference, row.secret_id)
        assert "synthetic-new-access" not in secret.encrypted_value
        assert "synthetic-new-refresh" not in str(
            db.get(models.MCPServer, server).auth_config
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expires,refresh,expected",
    [
        (None, None, "connected"),
        (time.time() + 3600, None, "connected"),
        (time.time() - 1, None, "reconnect_required"),
    ],
    # Stable ids: pytest-xdist workers must collect identical node ids.
    ids=["no-expiry", "future-expiry", "past-expiry"],
)
async def test_expiry_and_missing_refresh(storage, expires, refresh, expected):
    grant(storage, expires_at=expires, refresh_token=refresh)
    service = UpstreamMCPOAuthService(session_factory=storage[0])
    if expected == "connected":
        assert (await service.credentials(storage[1][2])).lease_id is None
    else:
        with pytest.raises(OAuthContextError, match="expired"):
            await service.credentials(storage[1][2])


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_after", [None, 20])
async def test_failed_refresh_releases_lease_without_blind_retry(storage, retry_after):
    grant(storage)
    calls = []

    class Provider(OAuthHTTP):
        async def post(self, url, **kwargs):
            calls.append(1)
            raise OAuthTokenError("Synthetic failure", retry_after=retry_after)

    service = UpstreamMCPOAuthService(session_factory=storage[0], http_factory=Provider)
    for _ in range(2):
        with pytest.raises(ValueError):
            await service.credentials(storage[1][2])
    assert calls == [1]
    with storage[0]() as db:
        row = db.query(models.UpstreamMCPOAuthConnection).one()
        assert row.lease_id is None
        assert row.state == ("connected" if retry_after else "reconnect_required")


def test_abandoned_refresh_does_not_reuse_possibly_consumed_token(storage):
    store = grant(storage)
    with storage[0]() as db:
        assert store.prepare(db, storage[1][2]).lease_id
        row = db.query(models.UpstreamMCPOAuthConnection).one()
        row.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        with pytest.raises(OAuthContextError):
            store.prepare(db, storage[1][2])
        assert db.query(models.UpstreamMCPOAuthConnection).one().lease_id is None


def test_refresh_cannot_overwrite_reconnected_credential(storage):
    store = grant(storage)
    with storage[0]() as db:
        old = store.prepare(db, storage[1][2])
    # A new authorization replaces the version while the old request is in flight.
    grant(storage, access_token="reconnected", expires_at=time.time() + 3600)
    with storage[0]() as db:
        assert not store.complete(db, old, {**CONFIG, "access_token": "stale"})
        assert store.prepare(db, storage[1][2]).config["access_token"] == "reconnected"


def test_stale_redacted_edit_preserves_newer_rotated_tokens(storage):
    from preloop.models.schemas.mcp_server import redact_auth_config

    store = grant(storage)
    with storage[0]() as db:
        server = db.get(models.MCPServer, storage[1][2])
        echoed = redact_auth_config(store.config_for_edit(db, server))
        snapshot = store.prepare(db, server.id)
        store.complete(
            db,
            snapshot,
            {
                **CONFIG,
                "access_token": "rotated-access",
                "refresh_token": "rotated-refresh",
                "expires_at": time.time() + 3600,
            },
        )
        # The edit was based on the previous version's markers, not its secrets.
        server = crud_mcp_server.update(
            db, db_obj=server, obj_in={"auth_config": echoed}
        )
        config = store.config_for_edit(db, server)
        assert config["access_token"] == "rotated-access"
        assert config["refresh_token"] == "rotated-refresh"
        assert config["expires_at"] > time.time() + 3500


def test_setup_and_disconnect_are_account_scoped(storage):
    store = grant(storage, expires_at=time.time() + 3600)
    for method in ("setup", "disconnect"):
        with storage[0]() as db, pytest.raises(OAuthContextError):
            getattr(store, method)(db, storage[1][2], uuid4())
    with storage[0]() as db:
        assert (
            store.prepare(db, storage[1][2]).config["access_token"]
            == "synthetic-old-access"
        )


def test_nested_introspection_secrets_stay_encrypted(storage):
    store = grant(
        storage,
        expires_at=time.time() + 3600,
        introspection={
            "endpoint": ISSUER + "/introspect",
            "client_id": "synthetic",
            "client_secret": "synthetic-introspection-secret",
        },
    )
    with storage[0]() as db:
        server = db.get(models.MCPServer, storage[1][2])
        assert "synthetic-introspection-secret" not in str(server.auth_config)
        assert (
            store.prepare(db, server.id).config["introspection"]["client_secret"]
            == "synthetic-introspection-secret"
        )


def test_name_edit_does_not_revive_rejected_refresh(storage):
    store = grant(storage)
    with storage[0]() as db:
        lease = store.prepare(db, storage[1][2])
        store.fail(db, lease)
        server = db.get(models.MCPServer, storage[1][2])
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"name": "Renamed", "url": RESOURCE}
        )
        assert store.state(db, server) == "reconnect_required"
        with pytest.raises(OAuthContextError):
            store.prepare(db, server.id)


def test_oauth_json_writes_never_contain_plaintext_even_during_flush(storage):
    from sqlalchemy import event

    factory, (account, _, server_id) = storage
    writes = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith(("UPDATE mcp_server ", "INSERT INTO mcp_server ")):
            writes.append(str(parameters))

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", capture)
    try:
        with factory() as db:
            server = db.get(models.MCPServer, server_id)
            crud_mcp_server.update(
                db,
                db_obj=server,
                obj_in={
                    "auth_config": {
                        **CONFIG,
                        "client_secret": "synthetic-replacement-secret",
                    }
                },
            )
            extra = crud_mcp_server.create(
                db,
                obj_in={
                    "account_id": account,
                    "name": "Other",
                    "url": RESOURCE,
                    "auth_type": "oauth",
                    "auth_config": {**CONFIG, "access_token": "synthetic-new-secret"},
                },
            )
            crud_mcp_server.remove(db, id=extra.id, account_id=str(account))
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert writes
    assert all(
        "synthetic-replacement-secret" not in write
        and "synthetic-new-secret" not in write
        and "synthetic-client-secret" not in write
        for write in writes
    )


def test_switching_away_from_oauth_never_stores_the_grant_in_plaintext(storage):
    from preloop.models.schemas.mcp_server import redact_auth_config

    store = grant(storage, expires_at=time.time() + 3600)
    with storage[0]() as db:
        server = db.get(models.MCPServer, storage[1][2])
        # A read-modify-write client echoes the redacted OAuth config.
        echoed = redact_auth_config(store.config_for_edit(db, server))
        server = crud_mcp_server.update(
            db,
            db_obj=server,
            obj_in={
                "auth_type": "bearer",
                "auth_config": {**echoed, "token": "synthetic-bearer"},
            },
        )
        stored = str(server.auth_config)
        for secret in (
            "synthetic-old-access",
            "synthetic-old-refresh",
            "synthetic-client-secret",
        ):
            assert secret not in stored
        assert server.auth_config["token"] == "synthetic-bearer"
        assert server.auth_config["client_id"] == "synthetic-client"


def test_disabling_drops_the_grant_and_reports_disconnected(storage):
    store = grant(storage, expires_at=time.time() + 3600)
    with storage[0]() as db:
        server = db.get(models.MCPServer, storage[1][2])
        server = crud_mcp_server.update(
            db, db_obj=server, obj_in={"status": "disabled"}
        )
        assert store.state(db, server) == "disconnected"
        server = crud_mcp_server.update(db, db_obj=server, obj_in={"status": "active"})
        assert store.state(db, server) == "disconnected"
        config = store.config_for_edit(db, server)
        assert "access_token" not in config
        assert "refresh_token" not in config
        assert config["client_secret"] == "synthetic-client-secret"


def test_policy_apply_keeps_oauth_secrets_in_the_encrypted_store(storage):
    from preloop.services.policy.loader import PolicyApplier
    from preloop.services.policy.schema import MCPServerDefinition

    store = grant(storage, expires_at=time.time() + 3600)
    factory, (account, _, server_id) = storage
    with factory() as db:
        applier = PolicyApplier(db, account)
        applier._apply_mcp_servers(
            [
                MCPServerDefinition(
                    name="Synthetic OAuth",
                    url=RESOURCE,
                    auth_type="oauth",
                    auth_config={**CONFIG, "client_secret": "synthetic-policy-secret"},
                ),
                MCPServerDefinition(
                    name="Policy OAuth",
                    url=RESOURCE,
                    auth_type="oauth",
                    auth_config={**CONFIG, "client_secret": "synthetic-new-secret"},
                ),
            ],
            dry_run=False,
        )
        db.commit()
        updated = db.get(models.MCPServer, server_id)
        created = crud_mcp_server.get_by_name(
            db, account_id=str(account), name="Policy OAuth"
        )
        try:
            for server, secret in (
                (updated, "synthetic-policy-secret"),
                (created, "synthetic-new-secret"),
            ):
                assert secret not in str(server.auth_config)
                assert store.config_for_edit(db, server)["client_secret"] == secret
        finally:
            crud_mcp_server.remove(db, id=created.id, account_id=str(account))


def test_policy_snapshot_round_trip_keeps_the_oauth_connection(storage):
    from preloop.services.policy.loader import PolicyApplier, export_current_policy

    store = grant(storage, expires_at=time.time() + 3600)
    factory, (account, _, server_id) = storage
    with factory() as db:
        snapshot = export_current_policy(
            db, account_id=str(account), include_credentials=True
        )
        PolicyApplier(db, account)._apply_mcp_servers(
            snapshot.mcp_servers, dry_run=False
        )
        db.commit()
        server = db.get(models.MCPServer, server_id)
        assert store.state(db, server) == "connected"
        assert store.prepare(db, server_id).config["access_token"] == (
            "synthetic-old-access"
        )


def test_reapplying_an_oauth_policy_keeps_the_grant(storage):
    from preloop.services.policy.loader import PolicyApplier
    from preloop.services.policy.schema import MCPServerDefinition

    store = grant(storage, expires_at=time.time() + 3600)
    factory, (account, _, server_id) = storage
    with factory() as db:
        PolicyApplier(db, account)._apply_mcp_servers(
            [
                MCPServerDefinition(
                    name="Synthetic OAuth",
                    url=RESOURCE,
                    auth_type="oauth",
                    auth_config=CONFIG,
                )
            ],
            dry_run=False,
        )
        db.commit()
        server = db.get(models.MCPServer, server_id)
        assert store.state(db, server) == "connected"
        assert store.prepare(db, server_id).config["access_token"] == (
            "synthetic-old-access"
        )


def test_snapshot_from_before_a_refresh_keeps_the_rotated_grant(storage):
    from preloop.services.policy.loader import PolicyApplier, export_current_policy

    store = grant(storage)
    factory, (account, _, server_id) = storage
    with factory() as db:
        snapshot = export_current_policy(
            db, account_id=str(account), include_credentials=True
        )
        lease = store.prepare(db, server_id)
        store.complete(
            db,
            lease,
            {
                **CONFIG,
                "access_token": "rotated-access",
                "refresh_token": "rotated-refresh",
                "expires_at": time.time() + 3600,
            },
        )
        PolicyApplier(db, account)._apply_mcp_servers(
            snapshot.mcp_servers, dry_run=False
        )
        db.commit()
        server = db.get(models.MCPServer, server_id)
        assert store.state(db, server) == "connected"
        config = store.config_for_edit(db, server)
        assert config["access_token"] == "rotated-access"
        assert config["expires_at"] > time.time() + 3500


def edit_form_config(store, db, server):
    """The redacted auth_config the console sends back on an edit."""
    from preloop.models.schemas.mcp_server import redact_auth_config

    return redact_auth_config(store.config_for_edit(db, server))


@pytest.mark.parametrize(
    "flag", [{"send_identity_headers": False}, {"send_instance_id": True}]
)
def test_identity_header_flags_keep_the_oauth_grant(storage, flag):
    store = grant(storage)
    factory, (_, _, server_id) = storage
    with factory() as db:
        row = (
            db.query(models.UpstreamMCPOAuthConnection)
            .filter_by(server_id=server_id)
            .one()
        )
        version, secret_id = row.version, row.secret_id
        server = db.get(models.MCPServer, server_id)
        state = store.state(db, server)
        crud_mcp_server.update(
            db,
            db_obj=server,
            obj_in={"auth_config": {**edit_form_config(store, db, server), **flag}},
        )
    with factory() as db:
        server = db.get(models.MCPServer, server_id)
        row = (
            db.query(models.UpstreamMCPOAuthConnection)
            .filter_by(server_id=server_id)
            .one()
        )
        assert (row.version, row.secret_id) == (version, secret_id)
        assert store.state(db, server) == state
        assert server.auth_config[next(iter(flag))] == next(iter(flag.values()))


def test_identity_header_flags_keep_pending_authorization(storage):
    store = begin(storage)
    factory, (_, _, server_id) = storage
    with factory() as db:
        server = db.get(models.MCPServer, server_id)
        crud_mcp_server.update(
            db,
            db_obj=server,
            obj_in={
                "auth_config": {
                    **edit_form_config(store, db, server),
                    "send_instance_id": True,
                }
            },
        )
    with factory() as db:
        snapshot = consume(store, db)
        assert snapshot is not None
        # The authorization started before the edit; completing it keeps it.
        assert store.complete(
            db, snapshot, {**CONFIG, "access_token": "synthetic-new-access"}
        )
    with factory() as db:
        server = db.get(models.MCPServer, server_id)
        assert server.auth_config["send_instance_id"] is True
        assert store.prepare(db, server_id).config["send_instance_id"] is True


def test_identity_header_flag_edit_survives_an_in_flight_refresh(storage):
    store = grant(storage)
    factory, (_, _, server_id) = storage
    with factory() as db:
        lease = store.prepare(db, server_id)
    with factory() as db:
        server = db.get(models.MCPServer, server_id)
        crud_mcp_server.update(
            db,
            db_obj=server,
            obj_in={
                "auth_config": {
                    **edit_form_config(store, db, server),
                    "send_identity_headers": False,
                }
            },
        )
    with factory() as db:
        assert store.complete(
            db,
            lease,
            {**lease.config, "access_token": "synthetic-refreshed"},
        )
    with factory() as db:
        server = db.get(models.MCPServer, server_id)
        assert server.auth_config["send_identity_headers"] is False
        snapshot = store.prepare(db, server_id)
        assert snapshot.config["send_identity_headers"] is False
        assert snapshot.config["access_token"] == "synthetic-refreshed"


def test_member_handshakes_and_refresh_remain_bound_to_one_grant(
    storage: tuple,
) -> None:
    """Competing sign-ins, refresh failure and discovery have independent lifecycles."""
    from preloop.models import crud

    factory, (account_id, user_id, server_id) = storage
    store = grant(storage, access_token="discovery", expires_at=time.time() + 3600)
    with factory() as db:
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"connection_mode": "per_member"}
        )
        b = crud.crud_user.create(
            db,
            obj_in={
                "account_id": account_id,
                "username": str(uuid4()),
                "email": f"{uuid4()}@example.com",
                "hashed_password": "unused",
            },
        )
        ids = {}
        for label, owner in [("A", user_id), ("B", b.id)]:
            snapshot = store.member_setup(db, server_id, account_id, owner)
            assert "access_token" not in snapshot.config
            assert "refresh_token" not in snapshot.config
            assert snapshot.config["client_id"] == CONFIG["client_id"]
            store.begin(
                db,
                snapshot,
                user_id=owner,
                state=label,
                browser_nonce=label,
                verifier=label,
                config=CONFIG,
            )
            ids[label] = snapshot.connection_id
        for label in ("B", "A"):
            with pytest.raises(OAuthContextError):
                store.consume(
                    db, state=label, browser_nonce="other", redirect_uri=CALLBACK
                )
            snapshot = store.consume(
                db, state=label, browser_nonce=label, redirect_uri=CALLBACK
            )
            assert snapshot.connection_id == ids[label]
            assert store.complete(
                db,
                snapshot,
                {
                    **CONFIG,
                    "access_token": label,
                    "refresh_token": "refresh-" + label,
                    "expires_at": time.time() + 3600,
                },
            )
        current_b = store.prepare(db, server_id, connection_id=ids["B"])
        lease = store.prepare(
            db, server_id, connection_id=ids["B"], force_version=current_b.version
        )
        assert lease.lease_id and lease.config["refresh_token"] == "refresh-B"
        store.fail(db, lease, retry_after=1)
        with pytest.raises(OAuthContextError):
            store.prepare(db, server_id, connection_id=ids["B"])
        assert (
            store.prepare(db, server_id, connection_id=ids["A"]).config["access_token"]
            == "A"
        )
        assert store.prepare(db, server_id).config["access_token"] == "discovery"
        crud.crud_user.hard_delete(db, user_id=b.id)


def test_service_authorization_and_abandoned_member_sign_in(storage: tuple) -> None:
    """The dedicated grant has its own browser binding and refresh state."""
    from preloop.models import crud
    from preloop.models.crud import upstream_connections as connections

    factory, (account_id, user_id, server_id) = storage
    store = grant(storage, access_token="discovery", expires_at=time.time() + 3600)
    with factory() as db:
        account = crud.crud_account.get(db, id=account_id)
        crud.crud_account.update(
            db, db_obj=account, obj_in={"primary_user_id": user_id}
        )
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"connection_mode": "per_member"}
        )
        key, _ = crud.crud_api_key.issue(
            db,
            obj_in={
                "name": "Example service",
                "account_id": account_id,
                "user_id": user_id,
                "scopes": ["mcp:read", "mcp:write"],
            },
        )
        connections.assign(
            db,
            server,
            agent_id=None,
            key_id=key.id,
            mode="service",
            user_id=None,
            token=None,
        )
        db.commit()
        service = connections.owned(db, server, {"api_key_id": key.id})
        snapshot = store.member_setup(
            db, server_id, account_id, user_id, service_id=service.id
        )
        assert not snapshot.config.get("access_token")
        store.begin(
            db,
            snapshot,
            user_id=user_id,
            state="service",
            browser_nonce="browser",
            verifier="verifier",
            config=CONFIG,
        )
        callback = store.consume(
            db, state="service", browser_nonce="browser", redirect_uri=CALLBACK
        )
        exchanging = connections.assignments(db, server, api_key_id=key.id)[0]
        assert exchanging["state"] == "connecting"
        assert exchanging["sign_in_error"] is None
        store.fail(db, callback, provider_error="invalid_scope")
        failed = connections.assignments(db, server, api_key_id=key.id)[0]
        assert failed["state"] == "reconnect_required"
        assert failed["sign_in_error"] == "invalid_scope"
        assert (
            connections.member_metadata(db, server, user_id)["state"] == "disconnected"
        )
        retry = store.member_setup(
            db, server_id, account_id, user_id, service_id=service.id
        )
        store.begin(
            db,
            retry,
            user_id=user_id,
            state="retry",
            browser_nonce="browser",
            verifier="verifier",
            config=CONFIG,
        )
        store.fail(db, callback, provider_error="access_denied")
        pending = connections.assignments(db, server, api_key_id=key.id)[0]
        assert pending["state"] == "connecting"
        assert pending["sign_in_error"] is None
        callback = store.consume(
            db, state="retry", browser_nonce="browser", redirect_uri=CALLBACK
        )
        assert store.complete(
            db,
            callback,
            {
                **CONFIG,
                "access_token": "service",
                "provider_identity": "Operator",
                "expires_at": time.time() + 3600,
            },
        )
        from fastapi import HTTPException
        from preloop.api.endpoints.upstream_connections import (
            Confirmation,
            confirm_service,
        )

        assert service is not None and server is not None
        assert service.state == "confirmation_required"
        assert service.provider_identity == "Operator"
        with pytest.raises(OAuthContextError):
            store.prepare(db, server_id, connection_id=service.id)
        admin = crud.crud_user.get(db, id=user_id)
        assert admin is not None
        with pytest.raises(HTTPException):
            confirm_service(
                Confirmation(authorization_id=uuid4()), "key", key.id, server, admin, db
            )
        confirm_service(
            Confirmation(authorization_id=service.authorization_id),
            "key",
            key.id,
            server,
            admin,
            db,
        )
        assert service.state == "connected"
        assert (
            store.prepare(db, server_id, connection_id=service.id).config[
                "access_token"
            ]
            == "service"
        )
        # Replacing a sign-in removes its authority, including pending refreshes.
        previous_id = service.id
        connections.assign(
            db,
            server,
            agent_id=None,
            key_id=key.id,
            mode="service",
            user_id=None,
            token="restricted",
        )
        db.commit()
        replacement = connections.owned(db, server, {"api_key_id": key.id})
        assert replacement and replacement.id != previous_id
        for connection_id in (previous_id, replacement.id):
            with pytest.raises(OAuthContextError):
                store.prepare(db, server_id, connection_id=connection_id)
            with pytest.raises(OAuthContextError):
                store.member_setup(
                    db, server_id, account_id, user_id, service_id=connection_id
                )
        member = store.member_setup(db, server_id, account_id, user_id)
        store.begin(
            db,
            member,
            user_id=user_id,
            state="member",
            browser_nonce="browser",
            verifier="verifier",
            config=CONFIG,
        )
        assert connections.member_metadata(db, server, user_id)["state"] == "connecting"
        transaction = (
            db.query(models.UpstreamMCPOAuthTransaction)
            .filter_by(connection_id=member.connection_id)
            .one()
        )
        transaction.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        assert (
            connections.member_metadata(db, server, user_id)["state"]
            == "reconnect_required"
        )
        store.cleanup(db)
        assert (
            connections.member_metadata(db, server, user_id)["sign_in_error"]
            == "expired"
        )
        user = crud.crud_user.get(db, id=user_id)
        assert user is not None
        assert (
            connections.member_states(db, user, [server.id])[server.id].sign_in_error
            == "expired"
        )
        assigned = connections.assignments(db, server, api_key_id=key.id)[0]
        assert assigned["state"] == "connected"
        assert assigned["sign_in_error"] is None
        assert store.prepare(db, server_id).config["access_token"] == "discovery"


@pytest.mark.asyncio
async def test_connected_member_uses_current_introspection_on_every_call(
    storage: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing the verifier applies to existing grants and never selects discovery."""
    from unittest.mock import AsyncMock
    from preloop.services import dynamic_fastmcp as gateway
    from preloop.services.dynamic_mcp_server import UserContext
    from preloop.services.grant_introspection import GrantResult

    factory, (account_id, user_id, server_id) = storage
    store = grant(storage, access_token="discovery", expires_at=time.time() + 3600)
    with factory() as db:
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"connection_mode": "per_member"}
        )
        member = store.member_setup(db, server_id, account_id, user_id)
        store.begin(
            db,
            member,
            user_id=user_id,
            state="member",
            browser_nonce="browser",
            verifier="verifier",
            config=CONFIG,
        )
        callback = store.consume(
            db, state="member", browser_nonce="browser", redirect_uri=CALLBACK
        )
        assert store.complete(
            db,
            callback,
            {**CONFIG, "access_token": "member", "expires_at": time.time() + 3600},
        )
        from preloop.models import crud
        from preloop.models.crud import upstream_connections as connections

        machine, _ = crud.crud_api_key.issue(
            db,
            obj_in={
                "name": "Example service",
                "account_id": account_id,
                "user_id": user_id,
                "scopes": ["mcp:read", "mcp:write"],
            },
        )
        machine_id = machine.id
        connections.assign(
            db,
            server,
            agent_id=None,
            key_id=machine_id,
            mode="service",
            user_id=None,
            token="restricted",
        )
        db.commit()
    monkeypatch.setattr(
        gateway,
        "_resolve_proxied_tool_server",
        lambda db, account, name, caller: crud_mcp_server.get(
            db, id=server_id, account_id=account
        ),
    )
    check = AsyncMock(return_value=GrantResult({"active": False}, "grant_inactive"))
    monkeypatch.setattr(gateway.grant_introspector, "evaluate", check)
    caller = UserContext(str(user_id), str(account_id), "Member")
    worker = UserContext(
        str(user_id), str(account_id), "Worker", api_key_id=str(machine_id)
    )
    for revision, header in (("first", "Authorization"), ("second", "X-API-Key")):
        with factory() as db:
            server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
            current = store.config_for_edit(db, server)
            verifier = {
                "endpoint": "https://verifier.example.com/" + revision,
                "client_id": "verifier",
                "client_secret": "example-" + revision,
            }
            crud_mcp_server.update(
                db,
                db_obj=server,
                obj_in={
                    "auth_config": {**current, "introspection": verifier},
                    "agent_key_header": header,
                },
            )
        for principal, expected in [(caller, "member"), (worker, "restricted")]:
            snapshot, result = await gateway._prepare_grant_dispatch(
                str(account_id), "read", caller=principal
            )
            assert snapshot and result
            if principal is caller:
                assert snapshot.identity["connection_id"] == str(member.connection_id)
            assert result.deny_reason == "grant_inactive"
            bearer, applied = check.await_args.args
            assert bearer == expected
            assert str(applied.endpoint) == verifier["endpoint"]
            assert applied.client_secret.get_secret_value() == verifier["client_secret"]


@pytest.mark.parametrize("registration", [{}, CONFIG], ids=["token", "registration"])
def test_raw_shared_switch_preserves_oauth_grants(
    storage: tuple, registration: dict[str, str]
) -> None:
    """Only a successful shared OAuth callback can replace member mode."""
    from preloop.models.crud.mcp_server import MCPServerAuthConfigError

    factory, (account_id, user_id, server_id) = storage
    store = grant(storage, access_token="discovery", expires_at=time.time() + 3600)
    with factory() as db:
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"connection_mode": "per_member"}
        )
        member = store.member_setup(db, server_id, account_id, user_id)
        store.begin(
            db,
            member,
            user_id=user_id,
            state="member",
            browser_nonce="browser",
            verifier="verifier",
            config=CONFIG,
        )
        callback = store.consume(
            db, state="member", browser_nonce="browser", redirect_uri=CALLBACK
        )
        assert store.complete(
            db,
            callback,
            {
                **CONFIG,
                "access_token": "personal",
                "expires_at": time.time() + 3600,
            },
        )
        with pytest.raises(MCPServerAuthConfigError, match="OAuth"):
            crud_mcp_server.update(
                db,
                db_obj=server,
                obj_in={
                    "connection_mode": "shared",
                    "auth_config": {**registration, "access_token": "replacement"},
                },
            )
        db.rollback()
        assert server.connection_mode == "per_member"
        assert store.prepare(db, server_id).config["access_token"] == "discovery"
        current = store.prepare(db, server_id, connection_id=member.connection_id)
        assert current.config["access_token"] == "personal"


def test_member_cannot_change_shared_transport(storage: tuple) -> None:
    """Only account discovery can bind a corrected transport to the server."""
    factory, (account_id, user_id, server_id) = storage
    store = CRUDUpstreamMCPOAuth()
    with factory() as db:
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db,
            db_obj=server,
            obj_in={"connection_mode": "per_member", "url": RESOURCE + "/"},
        )
        snapshot = store.member_setup(db, server_id, account_id, user_id)
        with pytest.raises(OAuthContextError, match="administrator"):
            store.begin(
                db,
                snapshot,
                user_id=user_id,
                state="state",
                browser_nonce="nonce",
                verifier="verifier",
                config=CONFIG,
                server_url=RESOURCE,
            )


@pytest.mark.parametrize(
    "change", ["assignment", "role", "visibility", "scope", "unbound"]
)
def test_dedicated_sign_in_rechecks_binding_after_exchange(
    storage: tuple, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dedicated callback requires the same visible grant and current authority."""
    from preloop.models import crud
    from preloop.models.crud import upstream_connections as connections

    factory, (account_id, user_id, server_id) = storage
    store = grant(storage, access_token="discovery", expires_at=time.time() + 3600)
    with factory() as db:
        account = crud.crud_account.get(db, id=account_id)
        crud.crud_account.update(
            db, db_obj=account, obj_in={"primary_user_id": user_id}
        )
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"connection_mode": "per_member"}
        )
        key = crud.crud_api_key.create(
            db,
            obj_in={
                "name": "Example service",
                "account_id": account_id,
                "user_id": user_id,
                "scopes": ["mcp:read", "mcp:write"],
            },
        )

        def assign(mode: str) -> None:
            connections.assign(
                db,
                server,
                agent_id=None,
                key_id=key.id,
                mode=mode,
                user_id=None,
                token=None,
            )
            db.commit()

        assign("service")
        row = connections.owned(db, server, {"api_key_id": key.id})
        assert row is not None
        snapshot = store.member_setup(
            db, server_id, account_id, user_id, service_id=row.id
        )
        assert snapshot.assignment_id
        with monkeypatch.context() as legacy:
            if change == "unbound":
                import json
                from preloop.models.crud import upstream_mcp_oauth

                encrypt = upstream_mcp_oauth.encrypt_value

                def unbound(value: str) -> str:
                    """Emulate an older dedicated start lacking assignment proof."""
                    context = json.loads(value)
                    context.pop("assignment_id", None)
                    return encrypt(json.dumps(context))

                legacy.setattr(upstream_mcp_oauth, "encrypt_value", unbound)
            store.begin(
                db,
                snapshot,
                user_id=user_id,
                state="pending",
                browser_nonce="browser",
                verifier="verifier",
                config=CONFIG,
            )
        if change == "unbound":
            with pytest.raises(OAuthContextError, match="assignment missing"):
                store.consume(
                    db, state="pending", browser_nonce="browser", redirect_uri=CALLBACK
                )
            return
        callback = store.consume(
            db, state="pending", browser_nonce="browser", redirect_uri=CALLBACK
        )
        assert callback.api_key_id == key.id
        assert callback.assignment_id == snapshot.assignment_id
        if change == "assignment":
            previous_id = row.id
            assign("unassigned")
            assert connections.owned(db, server, {"api_key_id": key.id}) is None
            assign("service")
            row = connections.owned(db, server, {"api_key_id": key.id})
            assert row is not None and row.id != previous_id
            binding = connections.service_assignment_id(db, server, row)
            assert binding and str(binding) != snapshot.assignment_id
            with pytest.raises(OAuthContextError):
                store.member_setup(
                    db,
                    server_id,
                    account_id,
                    user_id,
                    service_id=row.id,
                    assignment_id=snapshot.assignment_id,
                )
        elif change == "scope":
            crud.crud_api_key.update(db, db_obj=key, obj_in={"scopes": ["mcp:read"]})
            assert connections.service_assignment_id(db, server, row) is None
        elif change == "visibility":
            monkeypatch.setattr(
                "preloop.plugins.account_hooks.filter_viewable", lambda *_: []
            )
        else:
            crud.crud_account.update(
                db, db_obj=account, obj_in={"primary_user_id": None}
            )
        with pytest.raises(OAuthContextError):
            store.complete(db, callback, {**CONFIG, "access_token": "fixture"})
        assert row.state == ("disconnected" if change == "assignment" else "connecting")


def test_creator_loses_server_edit_during_sign_in(
    storage: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old sign-in cannot reattach credentials after the owner loses access."""
    from preloop.utils import permissions

    factory, (account_id, user_id, server_id) = storage
    with factory() as db:
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(db, db_obj=server, obj_in={"owner_user_id": user_id})
    grants: set[str] = set()
    monkeypatch.setattr(
        permissions, "user_holds_permission", lambda db, user, action: action in grants
    )
    with pytest.raises(OAuthContextError):
        begin(storage)
    grants.add("manage_own_mcp_servers")
    store = begin(storage)
    grants.clear()
    with factory() as db:
        with pytest.raises(OAuthContextError):
            consume(store, db)
        db.rollback()
        grants.add("manage_own_mcp_servers")
        callback = consume(store, db)
        grants.clear()
        with pytest.raises(OAuthContextError):
            store.complete(db, callback, {**CONFIG, "access_token": "fixture"})
        db.rollback()
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        assert not store.config_for_edit(db, server).get("access_token")


def test_policy_header_preserves_grants_and_pending_sign_in(storage: tuple) -> None:
    """Policy round trip keeps the transport without exporting any caller grant."""
    from preloop.models import crud
    from preloop.models.crud import upstream_connections as connections
    from preloop.services.policy.loader import PolicyApplier, export_current_policy
    from preloop.services.policy.schema import MCPServerDefinition

    factory, (account_id, user_id, server_id) = storage
    store = grant(storage, access_token="discovery", expires_at=time.time() + 3600)
    with factory() as db:
        account = crud.crud_account.get(db, id=account_id)
        crud.crud_account.update(
            db, db_obj=account, obj_in={"primary_user_id": user_id}
        )
        server = crud_mcp_server.get(db, id=server_id, account_id=str(account_id))
        crud_mcp_server.update(
            db, db_obj=server, obj_in={"connection_mode": "per_member"}
        )
        key, _ = crud.crud_api_key.issue(
            db,
            obj_in={
                "name": "Example",
                "account_id": account_id,
                "user_id": user_id,
                "scopes": ["mcp:write"],
            },
        )
        connections.assign(
            db,
            server,
            agent_id=None,
            key_id=key.id,
            mode="service",
            user_id=None,
            token="restricted-service",
        )
        db.commit()
        snapshot = store.member_setup(db, server_id, account_id, user_id)
        store.begin(
            db,
            snapshot,
            user_id=user_id,
            state="pending",
            browser_nonce="browser",
            verifier="verifier",
            config=CONFIG,
        )
        revision = server.grant_revision
        applier = PolicyApplier(db, account_id, actor_id=user_id)
        definition = MCPServerDefinition(
            name=server.name,
            url=server.url,
            auth_type="oauth",
            transport=server.transport,
            agent_key_header="X-Example",
        )
        with pytest.raises(ValueError, match="administrator"):
            PolicyApplier(db, account_id)._apply_mcp_servers(
                [definition], dry_run=False
            )
        applier._apply_mcp_servers([definition], dry_run=False)
        db.commit()
        assert server.grant_revision != revision
        assert server.agent_key_header == "X-Example"
        omitted = MCPServerDefinition.model_validate(
            definition.model_dump(exclude={"agent_key_header"}, exclude_unset=True)
        )
        applier._apply_mcp_servers([omitted], dry_run=False)
        db.commit()
        assert server.agent_key_header == "X-Example"
        policy = export_current_policy(
            db, account_id=str(account_id), include_credentials=True
        )
        assert policy.mcp_servers[0].agent_key_header == "X-Example"
        assert "restricted-service" not in policy.model_dump_json()
        applier._apply_mcp_servers(policy.mcp_servers, dry_run=False)
        db.commit()
        row = connections.owned(db, server, {"api_key_id": key.id})
        assert row and row.is_service_key
        assert connections.credentials(row) == {"api_key": "restricted-service"}
        assert store.consume(
            db, state="pending", browser_nonce="browser", redirect_uri=CALLBACK
        )


@pytest.mark.asyncio
async def test_a_cancelled_caller_does_not_lose_the_rotated_token(
    storage: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old refresh token is spent once the provider answers, so store the new."""
    from preloop.services import upstream_mcp_oauth as oauth

    factory, (_, _, server_id) = storage
    grant(storage, access_token="old", refresh_token="spent", expires_at=1)
    answering, answer = asyncio.Event(), asyncio.Event()

    async def rotate(config: dict, _: object) -> dict:
        answering.set()
        await answer.wait()
        return {
            **config,
            "access_token": "new",
            "refresh_token": "next",
            "expires_at": time.time() + 3600,
        }

    monkeypatch.setattr(oauth, "request_tokens", rotate)
    service = oauth.UpstreamMCPOAuthService(session_factory=factory)
    caller = asyncio.create_task(service.credentials(server_id))
    await answering.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    answer.set()
    await asyncio.gather(*oauth._refreshes)
    current = await service.credentials(server_id)
    assert current.config["access_token"] == "new"
    assert current.config["refresh_token"] == "next"


@pytest.mark.asyncio
async def test_a_cancelled_caller_stops_waiting_for_another_refresh() -> None:
    """Only a claimed refresh outlives its caller, not the wait for one."""
    from preloop.services import upstream_mcp_oauth as oauth

    service = oauth.UpstreamMCPOAuthService()
    waiting = asyncio.Event()
    asked = 0

    async def leased_elsewhere(operation: str, *_: object, **__: object) -> None:
        nonlocal asked
        assert operation == "prepare"
        asked += 1
        waiting.set()

    service._db = leased_elsewhere  # type: ignore[method-assign]
    caller = asyncio.create_task(service.credentials(uuid4()))
    await waiting.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    before = asked
    await asyncio.sleep(0.2)
    assert asked - before <= 1
    assert not oauth._refreshes
