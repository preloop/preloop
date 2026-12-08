"""Hard deletion of a user's retired agent key and credential metadata."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from tests.services.test_subscription_owner_flow_use import _agent


def test_delete_revoked_durable_key(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Both the key and its required one-to-one metadata disappear atomically."""
    agent = _agent(db_session, test_user.account_id, test_user.id, "example")
    key, _ = crud.crud_api_key.create_runtime_key(
        db_session,
        name="Test key",
        account_id=test_user.account_id,
        user_id=test_user.id,
    )
    credential = crud.crud_managed_agent_credential.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        api_key_id=key.id,
        created_by_user_id=test_user.id,
        name="Test credential",
    )
    crud.crud_managed_agent_credential.revoke_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        credential_id=credential.id,
        reason="retired",
    )
    key_id, credential_id = key.id, credential.id
    path = f"/api/v1/auth/api-keys/{key_id}"
    assert client.delete(path).status_code == 204
    assert db_session.get(models.ApiKey, key_id) is None
    assert db_session.get(models.ManagedAgentCredential, credential_id) is None
    assert client.delete(path).status_code == 404
