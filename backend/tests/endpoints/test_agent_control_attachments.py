"""Prompt attachments: upload, resolve for the envelope, plugin download."""

from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from preloop.api.endpoints.agent_control_attachments import (
    MAX_ATTACHMENT_BYTES,
    resolve_attachments,
)
from preloop.models.crud import crud_managed_agent
from tests.endpoints.test_agent_control import (
    _issue_runtime_token,
    _mark_agent_control_configured,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
CAPS = "preloop.api.endpoints.agent_control_attachments.plugin_reports_capability"


def _agent(client: Any, db_session: Any, test_user: Any, source_id: str) -> Any:
    token = _issue_runtime_token(client, session_source_id=source_id)["token"]
    agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id=source_id,
    )
    assert agent is not None
    _mark_agent_control_configured(db_session, test_user, agent)
    agent.token = token
    return agent


def _upload(client: Any, agent: Any, name: str, data: bytes, ctype: str) -> Any:
    return client.post(
        f"/api/v1/agents/{agent.id}/control/attachments",
        files={"file": (name, data, ctype)},
    )


def test_image_upload_resolves_and_plugin_downloads(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Upload, resolve into the envelope shape, then fetch with the bearer."""
    agent = _agent(client, db_session, test_user, "openclaw-attach-img")
    with patch(CAPS, return_value=True) as caps:
        response = _upload(client, agent, "shot.png", PNG, "image/png")
    assert response.status_code == 201, response.text
    assert caps.call_args.args[2] == "attachments_image"
    body = response.json()
    assert body["kind"] == "image" and body["size"] == len(PNG)

    [entry] = resolve_attachments(
        db_session, test_user.account_id, agent.id, [body["attachment_id"]]
    )
    assert set(entry) == {
        "attachment_id",
        "filename",
        "content_type",
        "kind",
        "size",
        "url",
    }
    assert entry["url"] == (
        f"/api/v1/agents/{agent.id}/control/attachments/{body['attachment_id']}/content"
    )

    download = client.get(
        entry["url"], headers={"Authorization": f"Bearer {agent.token}"}
    )
    assert download.status_code == 200
    assert download.content == PNG
    assert download.headers["content-type"] == "image/png"


def test_download_needs_the_agents_own_bearer(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """No bearer is 401; another agent's bearer cannot read the file."""
    agent = _agent(client, db_session, test_user, "openclaw-attach-own")
    other = _agent(client, db_session, test_user, "openclaw-attach-other")
    with patch(CAPS, return_value=True):
        attachment_id = _upload(client, agent, "a.txt", b"hi", "text/plain").json()[
            "attachment_id"
        ]
    url = f"/api/v1/agents/{agent.id}/control/attachments/{attachment_id}/content"
    assert client.get(url).status_code == 401
    foreign = client.get(url, headers={"Authorization": f"Bearer {other.token}"})
    assert foreign.status_code == 404
    other_url = f"/api/v1/agents/{other.id}/control/attachments/{attachment_id}/content"
    assert (
        client.get(
            other_url, headers={"Authorization": f"Bearer {other.token}"}
        ).status_code
        == 404
    )


def test_plain_file_needs_file_capability(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A non-image asks for attachments_file and is refused without it."""
    agent = _agent(client, db_session, test_user, "openclaw-attach-nocap")
    with patch(CAPS, return_value=False) as caps:
        response = _upload(client, agent, "notes.txt", b"hello", "text/plain")
    assert response.status_code == 409
    assert response.json()["detail"]["capability"] == "attachments_file"
    assert caps.call_args.args[2] == "attachments_file"


def test_mislabelled_image_is_refused(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Bytes that are not a PNG cannot be sent as image/png."""
    agent = _agent(client, db_session, test_user, "openclaw-attach-fake")
    with patch(CAPS, return_value=True):
        response = _upload(client, agent, "x.png", b"<svg/>", "image/png")
    assert response.status_code == 415


def test_oversized_upload_is_refused(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Over 10 MB is a 413."""
    agent = _agent(client, db_session, test_user, "openclaw-attach-big")
    with patch(CAPS, return_value=True):
        response = _upload(
            client,
            agent,
            "big.bin",
            b"\0" * (MAX_ATTACHMENT_BYTES + 1),
            "application/octet-stream",
        )
    assert response.status_code == 413


def test_resolve_rejects_unknown_foreign_and_too_many(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Ids must exist, belong to the target agent, and be at most five."""
    agent = _agent(client, db_session, test_user, "openclaw-attach-res")
    other = _agent(client, db_session, test_user, "openclaw-attach-res2")
    with patch(CAPS, return_value=True):
        attachment_id = _upload(client, agent, "a.txt", b"x", "text/plain").json()[
            "attachment_id"
        ]
    with pytest.raises(HTTPException) as unknown:
        resolve_attachments(db_session, test_user.account_id, agent.id, [uuid4()])
    assert unknown.value.status_code == 422
    with pytest.raises(HTTPException) as foreign:
        resolve_attachments(db_session, test_user.account_id, other.id, [attachment_id])
    assert foreign.value.status_code == 422
    with pytest.raises(HTTPException) as many:
        resolve_attachments(
            db_session, test_user.account_id, agent.id, [attachment_id] * 6
        )
    assert many.value.detail["code"] == "too_many_attachments"
    assert resolve_attachments(db_session, test_user.account_id, agent.id, []) == []


def test_reported_capability_ids_allow_upload_without_patching(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """The ids a plugin reports on its capabilities frame gate the upload."""
    from preloop.api.endpoints.agent_control import agent_control_manager

    agent = _agent(client, db_session, test_user, "openclaw-attach-live")
    refused = _upload(client, agent, "shot.png", PNG, "image/png")
    assert refused.status_code == 409, refused.text
    agent_control_manager.record_presence(
        str(agent.id), {"capability_ids": ["send_text_prompt", "attachments_image"]}
    )
    try:
        allowed = _upload(client, agent, "shot.png", PNG, "image/png")
        assert allowed.status_code == 201, allowed.text
        still_refused = _upload(client, agent, "notes.txt", b"hello", "text/plain")
        assert still_refused.status_code == 409, still_refused.text
    finally:
        agent_control_manager._presence.pop(str(agent.id), None)


def test_signed_in_viewer_gets_an_image_preview_for_the_prompt_bubble(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """The timeline row points at a preview the console can load itself."""
    from preloop.api.endpoints.agent_control import _timeline_attachments
    from preloop.utils.redaction import redact_dict

    agent = _agent(client, db_session, test_user, "openclaw-attach-preview")
    with patch(CAPS, return_value=True):
        image = _upload(client, agent, "shot.png", PNG, "image/png").json()
        text = _upload(client, agent, "notes.txt", b"hello", "text/plain").json()
    entries = resolve_attachments(
        db_session,
        test_user.account_id,
        agent.id,
        [image["attachment_id"], text["attachment_id"]],
    )
    stored = redact_dict({"attachments": _timeline_attachments(agent.id, entries)})
    [shown, plain] = stored["attachments"]
    assert shown["filename"] == "shot.png" and shown["kind"] == "image"
    assert plain["kind"] == "file" and plain["preview_url"] is None

    preview = client.get(shown["preview_url"])
    assert preview.status_code == 200
    assert preview.content == PNG
    not_image = (
        f"/api/v1/agents/{agent.id}/control/attachments/{text['attachment_id']}/preview"
    )
    assert client.get(not_image).status_code == 404


def test_preview_route_documents_every_served_image_type() -> None:
    """The OpenAPI response lists each image type the preview serves."""
    from preloop.api.endpoints.agent_control_attachments import (
        IMAGE_CONTENT_TYPES,
        router,
    )

    [route] = [
        r
        for r in router.routes
        if getattr(r, "path", "").endswith("/attachments/{attachment_id}/preview")
    ]
    assert set(route.responses[200]["content"]) == set(IMAGE_CONTENT_TYPES)
