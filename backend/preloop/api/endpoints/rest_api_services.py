"""REST APIs as services: read an OpenAPI document and publish its operations.

Name, address, credential, prefix and status are edited through the MCP server
endpoints. A REST API is a server row with the transport ``rest-api``.
"""

import logging
from collections.abc import Callable
from typing import Any, NoReturn
from uuid import UUID

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.mcp_servers import (
    VISIBLE_MCP_SERVER,
    _evict_mcp_client,
    _impact,
    _lock_server_for_edit,
    _server_response,
    _unregister_proxied_tools,
    filter_viewable,
)
from preloop.models import models
from preloop.models.crud import crud_mcp_server, crud_mcp_tool, crud_rest_api
from preloop.models.crud.mcp_server import MCPServerAuthConfigError
from preloop.models.crud.rest_api import RestReviewConflictError, RestReviewError
from preloop.models.db.session import get_db_session
from preloop.models.schemas.rest_api import (
    REST_TRANSPORT,
    RestApiCreate,
    RestApiCreated,
    RestApiRead,
    RestApiReview,
    RestPreview,
    RestPreviewRequest,
    RestSource,
)
from preloop.services.mcp_tool_collisions import exposed_tool_name, recompute_and_audit
from preloop.services.rest_api import service as rest_api
from preloop.services.rest_api.errors import RestApiError
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)
router = APIRouter()

_CONFLICT: dict[int | str, dict[str, Any]] = {
    409: {"description": "The document or the operations changed after the review."}
}


def _refuse(error: Exception) -> NoReturn:
    """Map a service error to the HTTP status that tells what to do next."""
    if isinstance(error, (RestReviewConflictError, rest_api.RestDocumentChangedError)):
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    raise HTTPException(422, str(error)) from None


_ERRORS = (
    MCPServerAuthConfigError,
    RestApiError,
    RestReviewConflictError,
    RestReviewError,
    rest_api.RestDocumentChangedError,
)


@require_permission("create_mcp_servers")
def _may_create(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Authorize before Preloop opens a connection for the caller."""
    ensure_permission_in_oss(db, current_user, "create_mcp_servers")


@router.post(
    "/mcp-servers/rest-api/preview",
    response_model=RestPreview,
    dependencies=[Depends(_may_create)],
)
def preview_rest_api(payload: RestPreviewRequest) -> RestPreview:
    """Read an OpenAPI 3.x document and list its operations.

    Nothing is saved and no credential is sent to the address.
    """
    try:
        document = from_thread.run(rest_api.load_document, payload)
    except RestApiError as error:
        _refuse(error)
    assert document is not None
    return rest_api.preview(document)


@router.post(
    "/mcp-servers/rest-api",
    status_code=status.HTTP_201_CREATED,
    response_model=RestApiCreated,
    responses=_CONFLICT,
)
@require_permission("create_mcp_servers")
def create_rest_api(
    payload: RestApiCreate,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RestApiCreated:
    """Add a REST API and publish only the operations named in the request.

    With a document, send the digest of its preview. A different document is
    refused, so an operation is never published without having been shown.
    """
    ensure_permission_in_oss(db, current_user, "create_mcp_servers")
    if payload.connection_mode == "per_member":
        from .upstream_connections import require_admin

        require_admin(db, current_user)
    _impact(db, current_user, payload.name, payload.tool_prefix)
    try:
        document = from_thread.run(rest_api.load_document, payload)
        _impact(db, current_user, payload.name, payload.tool_prefix, lock=True)
        if payload.only_me:
            from .mcp_servers import require_private

            require_private(db, current_user)
        server = rest_api.create(
            db,
            request=payload,
            document=document,
            account_id=current_user.account_id,
            user_id=current_user.id,
        )
        db.commit()
    except _ERRORS as error:
        db.rollback()
        _refuse(error)
    db.refresh(server)
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="created",
        new_value={
            "id": str(server.id),
            "name": server.name,
            "url": server.url,
            "transport": server.transport,
            "tool_prefix": server.tool_prefix,
            **_published(db, server),
        },
    )
    recompute_and_audit(db, str(current_user.account_id), current_user)
    return RestApiCreated(
        server=_server_response(db, server, current_user),
        rest_api=rest_api.read(db, server),
    )


def _published(db: Session, server: models.MCPServer) -> dict[str, Any]:
    """What an audit reader needs to know about a review."""
    service = crud_rest_api.service(db, server_id=server.id)
    return {
        "read_only": service.read_only if service else None,
        "operations": [
            f"{row.method} {row.path}"
            for row in crud_rest_api.operations(db, server_id=server.id)
            if row.selected
        ],
    }


@router.get("/mcp-servers/{server_id}/rest-api", response_model=RestApiRead)
@require_permission("view_mcp_servers")
def read_rest_api(
    server_id: UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RestApiRead:
    """List every known operation, which are published, and what changed."""
    from preloop.services.runner_mcp import can_use

    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )
    if (
        server is None
        or not can_use(server, current_user)
        or server.transport != REST_TRANSPORT
        or not filter_viewable(db, current_user, VISIBLE_MCP_SERVER, [server])
    ):
        raise HTTPException(404, "REST API not found or access denied")
    try:
        return rest_api.read(db, server)
    except RestApiError as error:
        raise HTTPException(404, str(error)) from None


def _editable(db: Session, current_user: models.User, server_id: UUID) -> Any:
    """Lock a REST API the caller may edit."""
    server = _lock_server_for_edit(db, current_user, server_id, impact_revision=None)
    if server.transport != REST_TRANSPORT:
        raise HTTPException(404, "REST API not found or access denied")
    if server.connection_mode == "per_member":
        from .upstream_connections import require_admin

        require_admin(db, current_user)
    return server


def _save(
    db: Session,
    current_user: models.User,
    server: models.MCPServer,
    change: Callable[[], None],
) -> RestApiRead:
    """Apply a change to the published operations and everything that follows it."""
    server_id, account_id = server.id, str(current_user.account_id)
    before = _published(db, server)
    names = {
        exposed_tool_name(server.tool_prefix, tool.name)
        for tool in crud_mcp_tool.get_by_server(db, server_id=server_id)
    }
    try:
        change()
        db.commit()
    except _ERRORS as error:
        db.rollback()
        _refuse(error)
    db.refresh(server)
    from_thread.run(_evict_mcp_client, server_id)
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="updated",
        old_value={"id": str(server_id), "name": server.name, **before},
        new_value={
            "id": str(server_id),
            "name": server.name,
            **_published(db, server),
        },
    )
    recompute_and_audit(db, account_id, current_user)
    kept = {
        exposed_tool_name(server.tool_prefix, tool.name)
        for tool in crud_mcp_tool.get_by_server(db, server_id=server_id)
    }
    # Definitions may have changed too, so every old wrapper is rebuilt.
    from_thread.run_sync(
        _unregister_proxied_tools, account_id, server_id, sorted(names | kept)
    )
    return rest_api.read(db, server)


@router.put(
    "/mcp-servers/{server_id}/rest-api",
    response_model=RestApiRead,
    responses=_CONFLICT,
)
@require_permission("edit_mcp_servers")
def review_rest_api(
    server_id: UUID,
    payload: RestApiReview,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RestApiRead:
    """Publish exactly the listed operations and set the read-only switch.

    Send the ``revision`` that was read. A refresh or another review in between
    is refused, so nobody publishes an operation they have not seen.
    """
    server = _editable(db, current_user, server_id)
    manual = (
        None
        if payload.manual_operations is None
        else [item.stored() for item in payload.manual_operations]
    )
    return _save(
        db,
        current_user,
        server,
        lambda: crud_rest_api.review(
            db,
            server=server,
            selected=payload.operations,
            read_only=payload.read_only,
            manual=manual,
            expected_revision=payload.revision,
        ),
    )


@router.post("/mcp-servers/{server_id}/rest-api/refresh", response_model=RestApiRead)
@require_permission("edit_mcp_servers")
def refresh_rest_api(
    server_id: UUID,
    payload: RestSource,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RestApiRead:
    """Read the saved address, a new address or an uploaded document again.

    What agents can call does not change until the differences are reviewed.
    """
    server = _editable(db, current_user, server_id)
    # Release the row while the document is downloaded.
    db.commit()
    try:
        from_thread.run(rest_api.refresh, db, server, payload)
    except _ERRORS as error:
        db.rollback()
        _refuse(error)
    db.refresh(server)
    return rest_api.read(db, server)
