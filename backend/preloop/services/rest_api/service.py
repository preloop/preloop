"""Create, read and refresh REST API services."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_mcp_server, crud_rest_api
from preloop.models.schemas.rest_api import (
    REST_TRANSPORT,
    RestApiCreate,
    RestApiRead,
    RestOperation,
    RestOperationRead,
    RestPreview,
    RestSource,
    check_document_address,
    is_read,
)
from preloop.services.rest_api.errors import RestApiError
from preloop.services.rest_api.hosts import host_warnings
from preloop.services.rest_api.network import fetch_document, normalize_base_url
from preloop.services.rest_api.openapi import ParsedDocument, parse_document
from preloop.services.rest_api.request import input_schema


class RestDocumentChangedError(ValueError):
    """The document is not the one that was reviewed."""


@dataclass(frozen=True)
class LoadedDocument:
    """A document with where it came from."""

    source: str
    url: str | None
    parsed: ParsedDocument

    @property
    def spec(self) -> dict[str, Any]:
        """Columns that describe the document."""
        return {
            "spec_url": self.url,
            "spec_title": self.parsed.title,
            "spec_version": self.parsed.version,
            "spec_digest": self.parsed.digest,
            "spec_base_urls": self.parsed.base_urls,
        }

    @property
    def definitions(self) -> list[tuple[dict[str, Any], str | None]]:
        """Stored form of every operation, and why one is unsupported."""
        return [
            (item.operation.stored(), item.unsupported)
            for item in self.parsed.operations
        ]


async def load_document(source: RestSource) -> LoadedDocument | None:
    """Fetch or take the document of a request.

    Args:
        source: An address, a document, or neither.

    Returns:
        The document, or None when the request has none.

    Raises:
        RestApiError: If it cannot be read.
    """
    import asyncio

    if source.spec_url:
        try:
            check_document_address(source.spec_url)
        except ValueError as error:
            raise RestApiError(str(error)) from None
        text, final_url = await fetch_document(source.spec_url)
        kind, url = "url", source.spec_url
    elif source.content:
        text, final_url, kind, url = source.content, None, "upload", None
    else:
        return None
    parsed = await asyncio.to_thread(parse_document, text, source_url=final_url)
    return LoadedDocument(source=kind, url=url, parsed=parsed)


def tool_values(definition: dict[str, Any]) -> dict[str, Any]:
    """The MCP tool of a published operation.

    Args:
        definition: Stored definition of the operation.

    Returns:
        Name, description, input schema and annotations. The method decides the
        read-only hint, so rules and tool sets can rely on it.
    """
    operation = RestOperation.model_validate(definition)
    reading = is_read(operation.method)
    annotations: dict[str, Any] = {
        "readOnlyHint": reading,
        "openWorldHint": True,
    }
    if not reading:
        # The method does not say what a write does, so assume the worst.
        annotations["destructiveHint"] = True
        annotations["idempotentHint"] = operation.method in {"PUT", "DELETE"}
    description = "\n\n".join(
        part for part in (operation.description, operation.key) if part
    )
    return {
        "name": operation.name,
        "description": description,
        "input_schema": input_schema(operation),
        "annotations": annotations,
    }


def describe_changes(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Say in words what a new definition changes for callers."""
    before = {(p["in"], p["name"]): p for p in old.get("parameters", [])}
    after = {(p["in"], p["name"]): p for p in new.get("parameters", [])}
    changes = [
        f"New {'required ' if after[key].get('required') else ''}"
        f"{key[0]} parameter {key[1]}"
        for key in after
        if key not in before
    ]
    changes += [f"No {key[0]} parameter {key[1]}" for key in before if key not in after]
    for key in after:
        if key not in before or before[key] == after[key]:
            continue
        if bool(before[key].get("required")) != bool(after[key].get("required")):
            word = "now required" if after[key].get("required") else "now optional"
            changes.append(f"Parameter {key[1]} is {word}")
        else:
            changes.append(f"Parameter {key[1]} changed")
    if old.get("body") != new.get("body"):
        if not old.get("body"):
            changes.append("New request body")
        elif not new.get("body"):
            changes.append("No request body")
        else:
            changes.append("Request body changed")
    if old.get("description") != new.get("description"):
        changes.append("Description changed")
    return changes[:20]


def _preview_row(definition: dict[str, Any], unsupported: str | None) -> dict[str, Any]:
    operation = RestOperation.model_validate(definition)
    return {
        "key": operation.key,
        "method": operation.method,
        "path": operation.path,
        "tool_name": operation.name,
        "description": operation.description,
        "read_only": is_read(operation.method),
        "unsupported": unsupported,
        "arguments": list(input_schema(operation)["properties"]),
    }


def preview(document: LoadedDocument) -> RestPreview:
    """Describe a document before anything is saved."""
    parsed = document.parsed
    return RestPreview(
        title=parsed.title,
        version=parsed.version,
        digest=parsed.digest,
        base_urls=parsed.base_urls,
        auth=parsed.auth,
        operations=[
            RestOperationRead(**_preview_row(definition, unsupported))
            for definition, unsupported in document.definitions
        ],
    )


def warnings(
    server: models.MCPServer, service: models.RestApiService | None
) -> list[str]:
    """Say when requests go to a host that the document does not name.

    Args:
        server: The service's server row.
        service: Its settings row, if any.

    Returns:
        One warning, or nothing when the hosts agree or there is no document.
    """
    if service is None or service.spec_source == "manual":
        return []
    return host_warnings(server.url, service.spec_base_urls)


def read(db: Session, server: models.MCPServer) -> RestApiRead:
    """Every known operation of a service, as an administrator reviews it.

    Raises:
        RestApiError: If the server is not a REST API service.
    """
    service = crud_rest_api.service(db, server_id=server.id)
    if service is None:
        raise RestApiError("This server is not a REST API service.")
    rows = crud_rest_api.operations(db, server_id=server.id)
    return RestApiRead(
        server_id=server.id,
        base_url=server.url,
        read_only=service.read_only,
        spec_source=service.spec_source,  # type: ignore[arg-type]
        spec_url=service.spec_url,
        spec_title=service.spec_title,
        spec_version=service.spec_version,
        refreshed_at=service.refreshed_at,
        revision=crud_rest_api.revision(service, rows),
        pending_review=sum(row.state != "current" for row in rows),
        base_urls=service.spec_base_urls,
        warnings=warnings(server, service),
        operations=[
            RestOperationRead(
                **{
                    **_preview_row(row.pending or row.definition, row.unsupported),
                    "tool_name": row.tool_name,
                },
                selected=row.selected,
                origin=row.origin,  # type: ignore[arg-type]
                state=row.state,  # type: ignore[arg-type]
                changes=describe_changes(row.definition, row.pending)
                if row.pending
                else [],
            )
            for row in rows
        ],
        manual_operations=[
            RestOperation.model_validate(row.definition)
            for row in rows
            if row.origin == "manual"
        ],
    )


def create(
    db: Session,
    *,
    request: RestApiCreate,
    document: LoadedDocument | None,
    account_id: UUID,
    user_id: UUID | None,
) -> models.MCPServer:
    """Save a service and publish the selected operations. The caller commits.

    Args:
        db: Database session.
        request: Settings chosen by an administrator.
        document: The document, already read.
        account_id: Owning account.
        user_id: Who adds it.

    Returns:
        The new server row.

    Raises:
        RestDocumentChangedError: If the document differs from the reviewed one.
        RestApiError: If the base URL is refused.
        RestReviewError: If a selected operation cannot be published.
        MCPServerAuthConfigError: If the authentication settings cannot work.
    """
    from preloop.models.schemas.mcp_server import merge_auth_config

    if document and document.parsed.digest != request.spec_digest:
        raise RestDocumentChangedError(
            "The OpenAPI document changed. Load it again and review the operations."
        )
    if not document and not request.manual_operations:
        raise RestApiError("Add an OpenAPI document or define an operation.")
    server = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": account_id,
            "owner_user_id": user_id,
            "only_me": request.only_me,
            "name": request.name.strip(),
            "url": normalize_base_url(request.base_url),
            "transport": REST_TRANSPORT,
            "connection_mode": request.connection_mode,
            "auth_type": request.auth_type,
            "auth_config": merge_auth_config(request.auth_config, None),
            "tool_prefix": request.tool_prefix,
            "status": "active",
        },
        commit=False,
    )
    db.flush()
    crud_rest_api.create_service(
        db,
        server_id=server.id,
        read_only=request.read_only,
        spec_source=document.source if document else "manual",
    )
    if document:
        crud_rest_api.merge_document(
            db,
            server=server,
            spec_source=document.source,
            spec=document.spec,
            parsed=document.definitions,
        )
    manual = [item.stored() for item in request.manual_operations]
    crud_rest_api.review(
        db, server=server, selected=request.operations, manual=manual or None
    )
    return server


async def refresh(
    db: Session, server: models.MCPServer, source: RestSource
) -> dict[str, int]:
    """Read the document again and mark what changed. Commits.

    Args:
        db: Database session.
        server: The service's server row.
        source: A new address or document, or neither to use the saved address.

    Returns:
        Number of operations per review state.

    Raises:
        RestApiError: If there is nothing to read or it cannot be read. The
            published operations stay as they are.
    """
    from starlette.concurrency import run_in_threadpool

    server_id = server.id
    if not source.spec_url and not source.content:
        service = await run_in_threadpool(
            crud_rest_api.service, db, server_id=server_id
        )
        if service is None:
            raise RestApiError("This server is not a REST API service.")
        if not service.spec_url:
            raise RestApiError(
                "This service has no OpenAPI address. Upload a newer document."
            )
        source = RestSource(spec_url=service.spec_url, content=None)
    document = await load_document(source)
    assert document is not None

    def save() -> dict[str, int]:
        counts = crud_rest_api.merge_document(
            db,
            server=server,
            spec_source=document.source,
            spec=document.spec,
            parsed=document.definitions,
        )
        db.commit()
        return counts

    return await run_in_threadpool(save)
