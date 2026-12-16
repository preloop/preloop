"""One-time, scoped pending credentials and write destination preflight."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import crud_api_key, crud_managed_agent_credential
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tests.endpoints.test_pending_enrollment import (
    _credential,
    _make_agent,
    _pending,
    _resources,
)
from tests.test_discovery_progress import ROOT, enable


def test_preflight_loss_and_cancel(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Write failures, lost replies and retries leave at most one active key."""
    db, user = db_session, test_user
    agent = _make_agent(db, user.account_id, user.id)
    other = _credential(client, agent.id, name="unrelated")
    pending = _pending(client, agent.id)
    url = f"{ROOT}/{agent.id}/enrollments/{pending['id']}/setup"
    assert client.get(url).status_code == 403
    enable(db, user)
    db.commit()
    for destination in ("unknown", "locked", "read_only"):
        response = client.get(url, params=dict(destination=destination))
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        setup = response.json()
        assert not setup["can_issue"] and setup["credential_id"] is None
        assert (
            client.post(
                url,
                json=dict(
                    action="issue", destination=destination, preview=setup["preview"]
                ),
            ).status_code
            == 409
        )
    ready = client.get(url + "?destination=manual").json()
    assert ready["can_issue"]
    body = dict(action="issue", destination="manual", preview=ready["preview"])
    issued = client.post(url, json=body)
    assert issued.status_code == 201
    assert "no-store" in issued.headers["cache-control"]
    secret = issued.json()["token"]
    assert client.post(url, json=body).status_code == 409
    reload = client.get(url + "?destination=manual")
    assert secret not in reload.text and "token" not in reload.json()
    saved = reload.json()
    assert saved["credential_id"] == issued.json()["credential_id"]
    body.update(
        action="replace", preview=saved["preview"], credential_id=saved["credential_id"]
    )
    replaced = client.post(url, json=body)
    assert replaced.status_code == 201
    revoked = crud_api_key.get_by_key(db, key=secret)
    assert revoked is not None and not revoked.is_active
    assert secret not in replaced.text
    assert client.post(url, json=body).status_code == 409
    lost = client.get(url).json()
    cancel = dict(
        action="cancel",
        destination="unknown",
        preview=lost["preview"],
        credential_id=lost["credential_id"],
    )
    assert client.post(url, json=cancel).status_code == 200
    revoked = crud_api_key.get_by_key(db, key=replaced.json()["token"])
    assert revoked is not None and not revoked.is_active
    assert client.post(url, json=cancel).status_code == 409
    retained = crud_managed_agent_credential.get_for_agent(
        db,
        account_id=str(user.account_id),
        agent_id=str(agent.id),
        credential_id=other,
    )
    assert retained is not None and retained.status == "active"


def test_existing_key(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replace only the pending key and roll back on failure."""
    db, user = db_session, test_user
    enable(db, user)
    db.commit()
    agent = _make_agent(db, user.account_id, user.id)
    old = _credential(client, agent.id)
    pending = _pending(client, agent.id, resources=_resources(credential_ids=[old]))
    url = f"{ROOT}/{agent.id}/enrollments/{pending['id']}/setup"
    info = client.get(url + "?destination=writable").json()
    assert info["credential_id"] == old
    body = dict(
        action="replace",
        credential_id=old,
        preview=info["preview"],
        destination="writable",
    )
    assert (
        client.post(url, json=dict(body, credential_id=str(uuid4()))).status_code == 409
    )
    assert (
        client.post(url.replace(str(agent.id), str(uuid4())), json=body).status_code
        == 404
    )

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(crud_api_key, "create_runtime_key", fail)
        assert client.post(url, json=body).status_code == 409
    assert client.get(url).json()["credential_id"] == old
    response = client.post(url, json=body)
    assert response.status_code == 201
    assert (
        client.post(url.removesuffix("/setup") + "/cancel", json={}).status_code == 200
    )
    revoked = crud_api_key.get_by_key(db, key=response.json()["token"])
    assert revoked is not None and not revoked.is_active


def test_concurrent_issue(db_engine: Engine) -> None:
    """Two independent transactions using one preview can mint only once."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from preloop.models.crud import (
        crud_account,
        crud_managed_agent_enrollment,
        crud_user,
        pending_setup,
    )

    with Session(db_engine) as db:
        account = crud_account.create(
            db, obj_in=dict(organization_name="Example", is_active=True)
        ).id
        user = crud_user.create(
            db,
            obj_in=dict(
                account_id=account,
                username=str(uuid4()),
                email=f"{uuid4()}@example.com",
                hashed_password="synthetic",
                is_active=True,
            ),
        )
        actor = user.id
        agent = _make_agent(db, account, actor).id
        enrollment = crud_managed_agent_enrollment.create_for_agent(
            db,
            account_id=account,
            agent_id=agent,
            created_by_user_id=actor,
            enrollment_type="cli_managed_config",
            status="pending_local_config",
        ).id
        preview = pending_setup.read(db, user, agent, enrollment, "writable").preview[
            "preview"
        ]
    ready = Barrier(2)

    def issue(_: int) -> str:
        """Compete on the account and enrollment locks."""
        with Session(db_engine) as session:
            user = crud_user.get(session, id=actor)
            assert user
            ready.wait(timeout=10)
            current = pending_setup.read(
                session, user, agent, enrollment, "writable", lock=True
            )
            try:
                pending_setup.apply(
                    session,
                    user,
                    current,
                    action="issue",
                    preview=preview,
                    credential_id=None,
                )
            except ValueError:
                session.rollback()
                return "conflict"
            session.commit()
            return "issued"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(issue, range(2))) == ["conflict", "issued"]
        with Session(db_engine) as db:
            assert (
                crud_managed_agent_credential.count_active_for_agent(
                    db, account_id=str(account), agent_id=str(agent)
                )
                == 1
            )
    finally:
        with Session(db_engine) as db:
            crud_account.delete(db, id=account)


def test_wrong_owner_and_permission_loss(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reload owner and permission on every attempt. Refuse mismatched resource IDs."""
    from preloop.models.crud import discovery_rule
    from preloop.services import member_scope

    db, user = db_session, test_user
    enable(db, user)
    agent = _make_agent(db, user.account_id, user.id)
    other = _make_agent(db, user.account_id, user.id)
    other_id = _credential(client, other.id)
    forged = _pending(client, agent.id, resources=_resources(credential_ids=[other_id]))
    prefix = f"{ROOT}/{agent.id}/enrollments/"
    assert client.get(prefix + forged["id"] + "/setup").status_code == 409
    url = prefix + _pending(client, agent.id)["id"] + "/setup"
    preview = client.get(url + "?destination=manual").json()["preview"]
    body = dict(action="issue", destination="manual", preview=preview)
    with monkeypatch.context() as patched:
        patched.setattr(discovery_rule, "eligible", lambda *_: False)
        assert client.post(url, json=body).status_code == 403
    agent.owner_user_id = None
    db.commit()
    monkeypatch.setattr(member_scope, "can_manage_any_agent", lambda *_: False)
    assert client.post(url, json=body).status_code == 403
    assert (
        crud_managed_agent_credential.count_active_for_agent(
            db, account_id=str(user.account_id), agent_id=str(agent.id)
        )
        == 0
    )


def test_used_or_stale_key(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """New restrictions and first use invalidate earlier replacement previews."""
    from datetime import UTC, datetime

    db, user = db_session, test_user
    enable(db, user)
    agent = _make_agent(db, user.account_id, user.id)
    pending = _pending(client, agent.id)
    url = f"{ROOT}/{agent.id}/enrollments/{pending['id']}/setup"
    draft = client.get(url + "?destination=manual").json()
    issue = client.post(
        url, json=dict(action="issue", preview=draft["preview"], destination="manual")
    ).json()
    old = crud_api_key.get_by_key(db, key=issue["token"])
    assert old
    preview = client.get(url + "?destination=manual").json()
    replace = dict(
        action="replace",
        preview=preview["preview"],
        destination="manual",
        credential_id=issue["credential_id"],
    )
    old.context_data = {**(old.context_data or {}), "allowed_mcp_tools": ["example"]}
    db.commit()
    assert client.post(url, json=replace).status_code == 409
    old.context_data = {
        k: v for k, v in (old.context_data or {}).items() if k != "allowed_mcp_tools"
    }
    old.last_used_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    assert client.get(url).status_code == 409
    assert client.post(url, json=replace).status_code == 409
    assert old.is_active
