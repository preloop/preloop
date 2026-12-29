"""Credentials of an approval route are write-only on every channel."""

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_preference,
    crud_account,
    crud_approval_workflow,
    crud_audit_log,
)
from preloop.models.schemas.route_credentials import (
    MASKED_CREDENTIAL,
    merge_approval_config,
    merge_channel_configs,
    public_approval_config,
    public_channel_configs,
)

BASE = "/api/v1/approval-routes"
SECRET = "example-credential"
CHANNELS = ("webhook", "slack", "mattermost", "teams", "slack_bot", "email", "future")


@pytest.fixture(autouse=True)
def _owner(db_session: Session, test_user: models.User) -> None:
    """Managing routes needs the account owner in the open source edition."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.flush()


@pytest.fixture
def route(db_session: Session, test_user: models.User) -> models.ApprovalWorkflow:
    """A stored route with a credential in every place that accepts one."""
    return crud_approval_workflow.create(
        db_session,
        account_id=str(test_user.account_id),
        obj_in={
            "name": "On call",
            "approval_type": "mattermost",
            "approver_user_ids": [test_user.id],
            "approval_config": {
                "webhook_url": f"https://chat.example.com/hooks/{SECRET}",
                "webhook_secret": f"{SECRET}-sign",
                "api_key": SECRET,
                "api_endpoint": f"https://user:{SECRET}@model.example.com",
                "unknown_setting": SECRET,
                "external_approval_hosts": ["consent.example.com"],
            },
            "channel_configs": {
                name: {
                    "channel": "on-call",
                    "bot_token": SECRET,
                    "url": f"https://chat.example.com/hooks/{SECRET}",
                    "headers": {"Authorization": SECRET},
                    "unknown_setting": SECRET,
                }
                for name in CHANNELS
            },
        },
    )


def _stored(db: Session, route_id: uuid.UUID, user: models.User) -> Any:
    db.expire_all()
    return crud_approval_workflow.get(db, route_id, str(user.account_id))


def test_no_read_returns_a_credential(
    client: TestClient, route: models.ApprovalWorkflow
) -> None:
    """List, detail, update, rotate, export and endpoint list show no value."""
    detail = client.get(f"{BASE}/{route.id}")
    bodies = [
        detail,
        client.get(BASE),
        client.get("/api/v1/approval-workflows"),
        client.put(f"{BASE}/{route.id}", json={"description": "New"}),
        client.post(f"{BASE}/{route.id}/webhook-secret/rotate"),
        client.get("/api/v1/policies/export"),
        client.get("/api/v1/event-webhooks/endpoints"),
    ]
    for response in bodies:
        assert response.status_code == 200, response.text
        assert SECRET not in response.text, response.request.url
    config = detail.json()["approval_config"]
    assert config["webhook_url"] == config["api_key"] == MASKED_CREDENTIAL
    assert config["external_approval_hosts"] == ["consent.example.com"]
    for name in CHANNELS:
        channel = detail.json()["channel_configs"][name]
        assert channel["bot_token"] == channel["url"] == MASKED_CREDENTIAL
        assert channel["unknown_setting"] == MASKED_CREDENTIAL
        assert channel["channel"] == "on-call"


def test_update_keeps_omitted_and_masked_credentials(
    client: TestClient,
    route: models.ApprovalWorkflow,
    db_session: Session,
    test_user: models.User,
) -> None:
    """The round trip, an omission and an unrelated edit all keep the value."""
    read = client.get(f"{BASE}/{route.id}").json()
    # slack_bot is a connection reference and validated as such.
    channels = {k: v for k, v in read["channel_configs"].items() if k != "slack_bot"}
    route.channel_configs = {k: route.channel_configs[k] for k in channels}
    db_session.commit()
    before = json.dumps([route.approval_config, route.channel_configs], sort_keys=True)
    for body in (
        {"name": "Renamed"},
        {"approval_config": read["approval_config"], "channel_configs": channels},
        {
            "approval_config": {"external_approval_hosts": ["consent.example.com"]},
            "channel_configs": {name: {"channel": "on-call"} for name in channels},
        },
    ):
        response = client.put(f"{BASE}/{route.id}", json=body)
        assert response.status_code == 200, response.text
        assert SECRET not in response.text
        stored = _stored(db_session, route.id, test_user)
        after = [stored.approval_config, stored.channel_configs]
        assert json.dumps(after, sort_keys=True) == before
    logged = crud_audit_log.get_by_account(db_session, account_id=test_user.account_id)
    assert SECRET not in str([row.details for row in logged])


def test_clearing_is_explicit(
    client: TestClient,
    route: models.ApprovalWorkflow,
    db_session: Session,
    test_user: models.User,
) -> None:
    """Null removes one value; leaving a channel out removes the channel."""
    response = client.put(
        f"{BASE}/{route.id}",
        json={
            "approval_config": {"api_key": None},
            "channel_configs": {"mattermost": {"channel": "ops", "bot_token": None}},
        },
    )
    assert response.status_code == 200, response.text
    stored = _stored(db_session, route.id, test_user)
    assert "api_key" not in stored.approval_config
    assert stored.approval_config["webhook_url"].endswith(SECRET)
    assert list(stored.channel_configs) == ["mattermost"]
    assert "bot_token" not in stored.channel_configs["mattermost"]
    assert stored.channel_configs["mattermost"]["url"].endswith(SECRET)
    assert "bot_token" not in response.json()["channel_configs"]["mattermost"]


@pytest.mark.parametrize(
    "body",
    [
        {"channel_configs": {"other": {"bot_token": MASKED_CREDENTIAL}}},
        {"channel_configs": {"webhook": {"url": f"{MASKED_CREDENTIAL}x"}}},
        {"approval_config": {"other": MASKED_CREDENTIAL}},
        {"approval_config": {"api_endpoint": "https://other.example.com"}},
    ],
)
def test_unusable_values_are_refused(
    client: TestClient, route: models.ApprovalWorkflow, body: dict[str, Any]
) -> None:
    """A placeholder without a value, or a key for a new address, is an error."""
    response = client.put(f"{BASE}/{route.id}", json=body)
    assert response.status_code == 422
    assert SECRET not in response.text


def test_create_refuses_the_placeholder(client: TestClient) -> None:
    """A copied route needs its own credentials."""
    response = client.post(
        BASE,
        json={
            "name": "Copy",
            "channel_configs": {"mattermost": {"url": MASKED_CREDENTIAL}},
        },
    )
    assert response.status_code == 422


def test_console_review_reads_the_stored_destination(
    client: TestClient,
    route: models.ApprovalWorkflow,
    db_session: Session,
    test_user: models.User,
) -> None:
    """The routing review sees the destination the save keeps, and hides it."""
    console_preference.update(
        db_session,
        test_user,
        revision=console_preference.get(db_session, test_user).revision,
        changes={"new_console": True},
    )
    route.channel_configs = None
    db_session.commit()
    settings = {
        "name": "On call",
        "timeout_seconds": 300,
        "approval_type": "mattermost",
        "approval_config": {},
    }
    body = {"workflow_id": str(route.id), "settings": settings}
    review = client.post("/api/v1/console/rules/routing", json=body)
    assert review.status_code == 200, review.text
    assert review.json()["webhook"] is True
    saved = client.post(
        "/api/v1/console/rules/routing",
        json={**body, "revision": review.json()["revision"]},
    )
    assert saved.status_code == 200, saved.text
    assert SECRET not in review.text + saved.text


def test_replacing_an_address_replaces_its_other_name() -> None:
    """``url`` and ``webhook_url`` name one destination."""
    stored = {"webhook": {"url": "https://old.example.com", "token": "a"}}
    new = {"webhook": {"webhook_url": "https://new.example.com"}}
    assert merge_channel_configs(new, stored) == {
        "webhook": {"webhook_url": "https://new.example.com", "token": "a"}
    }
    assert merge_channel_configs({"webhook": {"webhook_url": None}}, stored) == {
        "webhook": {"token": "a"}
    }
    # The placeholder finds the address under either name.
    for old, sent in (("url", "webhook_url"), ("webhook_url", "url")):
        assert merge_channel_configs(
            {"webhook": {sent: MASKED_CREDENTIAL}},
            {"webhook": {old: "https://old.example.com"}},
        ) == {"webhook": {sent: "https://old.example.com"}}
    # A snapshot is restored as it was saved.
    assert merge_channel_configs({"webhook": {}}, stored, keep_omitted=False) == {
        "webhook": {}
    }


def test_only_credentials_survive_being_left_out() -> None:
    """A read returns the other settings, so an update replaces them."""
    stored = {"slack": {"url": SECRET, "channel": "#old", "channel_name": "old"}}
    assert merge_channel_configs({"slack": {"channel": "#new"}}, stored) == {
        "slack": {"url": SECRET, "channel": "#new"}
    }


def test_masking_keeps_unset_values_and_hides_unusual_ones() -> None:
    """Unset stays visibly unset; a listed setting never publishes an address."""
    assert public_approval_config({"api_key": None, "webhook_url": ""}) == {
        "api_key": None,
        "webhook_url": "",
    }
    assert public_channel_configs(
        {
            "a": SECRET,
            "b": True,
            "c": None,
            "d": {"channel": f"https://x.example.com/{SECRET}"},
            "e": {"channel": {"token": SECRET}},
        }
    ) == {
        "a": MASKED_CREDENTIAL,
        "b": True,
        "c": None,
        "d": {"channel": MASKED_CREDENTIAL},
        "e": {"channel": MASKED_CREDENTIAL},
    }
    assert public_approval_config(None) is public_channel_configs(None) is None
    assert merge_approval_config(None, {"api_key": SECRET}) is None
    assert merge_channel_configs({"a": MASKED_CREDENTIAL}, {"a": SECRET}) == {
        "a": SECRET
    }


def test_new_provider_address_needs_its_key() -> None:
    """A key saved for one address is not sent to another."""
    stored = {"api_key": SECRET, "api_endpoint": "https://a.example.com"}
    for key in ({}, {"api_key": MASKED_CREDENTIAL}):
        with pytest.raises(ValueError):
            merge_approval_config(
                {"api_endpoint": "https://b.example.com", **key}, stored
            )
    for address in (None, ""):
        with pytest.raises(ValueError):
            merge_approval_config({"api_endpoint": address}, stored)
        # The key goes with its address, or the address was never set.
        merge_approval_config({"api_endpoint": address, "api_key": None}, stored)
        merge_approval_config({"api_endpoint": address}, {"api_key": SECRET})
    new = {"api_endpoint": "https://b.example.com", "api_key": "new"}
    assert merge_approval_config(new, stored) == new
