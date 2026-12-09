"""Onboarding compares members without disclosing their email or grant."""

import hmac
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_managed_agent,
    crud_managed_agent_ai_model_binding,
    provider_subscription as subscriptions,
)
from preloop.plugins import account_hooks


@pytest.mark.parametrize(
    "local, matches", [("JANE@example.com", True), ("jo@example.com", False)]
)
def test_two_team_members(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    local: str,
    matches: bool,
) -> None:
    """protects: exact comparison and two seats / fails_when: masked collisions
    match or another seat replaces the first / no_claim: a live provider profile.
    """
    account = test_user.account_id
    logins = []
    agents = []
    row_ids = []
    for member in ("jane", "jo"):
        agent = crud_managed_agent.create_custom_agent(
            db_session,
            account_id=account,
            agent_kind="claude_code",
            display_name="Team member " + member,
        )
        agents.append(agent)
        model = crud_ai_model.create_with_account(
            db_session,
            account_id=account,
            obj_in={
                "name": member,
                "provider_name": "anthropic",
                "model_identifier": "claude-sonnet-4-5",
                "credential_type": "oauth_anthropic_claude_code",
                "credential_payload": {"access": "fixture-" + member},
                "meta_data": {
                    "managed_agent_id": str(agent.id),
                    "managed_by": "preloop agents onboard",
                    "gateway": {
                        "enabled": True,
                        "model_alias": "anthropic/claude-sonnet-4-5",
                    },
                },
            },
        )
        subscriptions.attach_login(
            db_session,
            account,
            model.credentials_secret_id,
            subscriptions.ProviderIdentity(
                "anthropic",
                "team",
                member,
                member + "@example.com",
                "provider_profile",
                "Claude Team",
            ),
        )
        row_ids.append(model.id)
        alias = model.meta_data["gateway"]["model_alias"]
        crud_managed_agent_ai_model_binding.ensure_active_binding(
            db_session,
            account_id=str(account),
            agent_id=str(agent.id),
            ai_model_id=str(model.id),
            gateway_alias=alias,
            config_key="env.ANTHROPIC_MODEL",
        )
        logins.append(model.credentials_secret_id)
    db_session.commit()
    assert len(set(logins)) == 2
    key = logins[0]
    comparison = hmac.digest(
        str(key).encode(), f"preloop-seat-compare:v1:{local.lower()}".encode(), "sha256"
    ).hex()
    path = "/api/v1/account/subscriptions/logins/"
    reply = client.get(
        f"{path}{key}/identity", headers={"X-Preloop-Seat-Email": comparison}
    )
    assert reply.status_code == 200
    assert reply.json() == {
        "masked_email": "j***@example.com",
        "subscription_label": "Claude Team",
        "matches_local": matches,
    }
    assert client.get(f"{path}{uuid4()}/identity").status_code == 404
    groups = client.get("/api/v1/account/subscriptions").json()[
        "provider_subscriptions"
    ]
    assert {tuple(s["login_ids"]) for s in groups[0]["seats"]} == {
        (str(k),) for k in logins
    }
    for index, agent in enumerate(agents):
        bindings = crud_managed_agent_ai_model_binding.list_for_agent(
            db_session, account_id=str(account), agent_id=str(agent.id)
        )
        assert [b.ai_model_id for b in bindings] == [row_ids[index]]
        assert (
            crud_ai_model.get(db_session, id=row_ids[index]).credentials_secret_id
            == logins[index]
        )

    # The same email in a different billing workspace is a different seat.
    reply = client.get(
        f"{path}{key}/identity",
        headers={
            "X-Preloop-Seat-Email": hmac.digest(
                str(key).encode(), b"preloop-seat-compare:v1:jane@example.com", "sha256"
            ).hex(),
            "X-Preloop-Seat-Account": hmac.digest(
                str(key).encode(), b"preloop-seat-compare:v1:another-team", "sha256"
            ).hex(),
        },
    )
    assert reply.json()["matches_local"] is False


def test_model_viewer_cannot_compare_seats(client: TestClient) -> None:
    """protects: seat visibility / fails_when: a model-only viewer can compare
    members / no_claim: role configuration of a particular deployment.
    """

    def model_viewer(
        context: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        if action in {"view_cost", "manage_own_agents"}:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(model_viewer)
    try:
        path = f"/api/v1/account/subscriptions/logins/{uuid4()}/identity"
        assert client.get(path).status_code == 403
    finally:
        account_hooks.register_authorizer(previous)


def test_device_email_without_resolved_workspace(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: an unverifiable workspace / fails_when: an email-only hint
    claims the same billing seat / no_claim: live identity resolution.
    """
    account = test_user.account_id
    model = crud_ai_model.create_with_account(
        db_session,
        account_id=account,
        obj_in={
            "name": "Unresolved seat",
            "provider_name": "anthropic",
            "model_identifier": "sample",
            "credential_type": "oauth_anthropic_claude_code",
            "credential_payload": {"access": "fixture-grant"},
            "credential_identity_hint": {
                "source": "claude_local_config",
                "email": "jane@example.com",
            },
        },
    )
    key = model.credentials_secret_id
    seat = subscriptions.attach_unresolved(db_session, account, key, "anthropic")
    assert seat.email == "jane@example.com"
    db_session.commit()
    path = f"/api/v1/account/subscriptions/logins/{key}/identity"
    email_header = hmac.digest(
        str(key).encode(), b"preloop-seat-compare:v1:jane@example.com", "sha256"
    ).hex()
    # The CLI omits the account digest when it cannot read the local workspace.
    reply = client.get(path, headers={"X-Preloop-Seat-Email": email_header})
    assert reply.status_code == 200
    assert reply.json()["masked_email"] == "j***@example.com"
    assert reply.json()["matches_local"] is None
    headers = {
        "X-Preloop-Seat-Email": email_header,
        "X-Preloop-Seat-Account": hmac.digest(
            str(key).encode(), b"preloop-seat-compare:v1:team", "sha256"
        ).hex(),
    }
    reply = client.get(path, headers=headers)
    assert reply.status_code == 200
    assert reply.json()["matches_local"] is None
    other = hmac.digest(
        str(key).encode(), b"preloop-seat-compare:v1:other@example.com", "sha256"
    ).hex()
    reply = client.get(path, headers={"X-Preloop-Seat-Email": other})
    assert reply.json()["matches_local"] is False
