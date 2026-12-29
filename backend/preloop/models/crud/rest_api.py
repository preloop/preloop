"""CRUD for REST API services: their document, operations and published tools."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models

#: Fields of a definition that a refresh compares. The name is Preloop's own.
_IGNORED = frozenset({"name"})


class RestReviewError(ValueError):
    """The reviewed operations cannot be saved as sent."""


class RestReviewConflictError(ValueError):
    """The operations changed after they were read."""


def _comparable(definition: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in definition.items() if key not in _IGNORED}


def _key(row: models.RestApiOperation) -> str:
    return f"{row.method} {row.path}"


class CRUDRestApi:
    """Operations of one REST API service. Callers check access and commit."""

    def service(self, db: Session, *, server_id: UUID) -> models.RestApiService | None:
        """The settings row of a service."""
        return db.scalar(
            select(models.RestApiService).where(
                models.RestApiService.mcp_server_id == server_id
            )
        )

    def operations(
        self, db: Session, *, server_id: UUID
    ) -> list[models.RestApiOperation]:
        """Every known operation, in a stable order."""
        model = models.RestApiOperation
        return list(
            db.scalars(
                select(model)
                .where(model.mcp_server_id == server_id)
                .order_by(model.path, model.method)
            )
        )

    def published(
        self, db: Session, *, server_id: UUID, tool_name: str
    ) -> tuple[str, bool, dict[str, Any]] | None:
        """What a call needs, as it is now.

        Returns:
            Base URL, read-only flag and definition, or None when the operation
            is not published or the server is not active.
        """
        server, service, operation = (
            models.MCPServer,
            models.RestApiService,
            models.RestApiOperation,
        )
        row = db.execute(
            select(server.url, service.read_only, operation.definition)
            .join(service, service.mcp_server_id == server.id)
            .join(operation, operation.mcp_server_id == server.id)
            .where(
                server.id == server_id,
                server.status == "active",
                operation.tool_name == tool_name,
                operation.selected.is_(True),
                operation.unsupported.is_(None),
            )
        ).one_or_none()
        return (row[0], row[1], row[2]) if row else None

    def published_methods(
        self, db: Session, *, server_ids: Sequence[UUID]
    ) -> dict[UUID, dict[str, tuple[bool, str]]]:
        """Read only the dispatch restrictions of already authorized servers.

        Keep a server with no published operations distinct from a non-REST
        server. Use the same definition as the proxy, never a discovery hint.
        """
        server, service, op = (
            models.MCPServer,
            models.RestApiService,
            models.RestApiOperation,
        )
        result: dict[UUID, dict[str, tuple[bool, str]]] = {}
        if server_ids:
            rows = db.execute(
                select(
                    server.id,
                    service.read_only,
                    op.tool_name,
                    op.definition["method"].as_string(),
                )
                .outerjoin(service, service.mcp_server_id == server.id)
                .outerjoin(
                    op,
                    (op.mcp_server_id == service.mcp_server_id)
                    & op.selected.is_(True)
                    & op.unsupported.is_(None),
                )
                .where(server.id.in_(server_ids), server.transport == "rest-api")
            )
            for key, read_only, name, method in rows:
                published = result.setdefault(key, {})
                if name and method:
                    published[name] = (read_only, method)
        return result

    def summaries(
        self, db: Session, *, server_ids: Sequence[UUID]
    ) -> dict[UUID, tuple[bool, int]]:
        """Read-only flag and number of unreviewed operations per service."""
        if not server_ids:
            return {}
        service, operation = models.RestApiService, models.RestApiOperation
        rows = db.execute(
            select(service.mcp_server_id, service.read_only, func.count(operation.id))
            .outerjoin(
                operation,
                (operation.mcp_server_id == service.mcp_server_id)
                & (operation.state != "current"),
            )
            .where(service.mcp_server_id.in_(server_ids))
            .group_by(service.mcp_server_id, service.read_only)
        )
        return {server_id: (flag, count) for server_id, flag, count in rows}

    def revision(
        self,
        service: models.RestApiService,
        operations: Sequence[models.RestApiOperation],
    ) -> str:
        """Digest of everything an administrator sees when reviewing."""
        payload = json.dumps(
            [
                service.read_only,
                sorted(service.spec_base_urls or []),
                [
                    [
                        _key(row),
                        row.tool_name,
                        row.origin,
                        row.definition,
                        row.pending,
                        row.selected,
                        row.state,
                        row.unsupported,
                    ]
                    for row in operations
                ],
            ],
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    def create_service(
        self,
        db: Session,
        *,
        server_id: UUID,
        read_only: bool,
        spec_source: str,
        spec: dict[str, Any] | None = None,
    ) -> models.RestApiService:
        """Add the settings row of a new service."""
        service = models.RestApiService(
            mcp_server_id=server_id,
            read_only=read_only,
            spec_source=spec_source,
            **(spec or {}),
        )
        if spec:
            service.refreshed_at = datetime.now(timezone.utc)
        db.add(service)
        db.flush()
        return service

    def merge_document(
        self,
        db: Session,
        *,
        server: models.MCPServer,
        spec_source: str,
        spec: dict[str, Any],
        parsed: Sequence[tuple[dict[str, Any], str | None]],
    ) -> dict[str, int]:
        """Record what a newly read document offers, without publishing anything.

        Args:
            db: Database session.
            server: The service's server row.
            spec_source: ``url`` or ``upload``.
            spec: ``spec_url``, ``spec_title``, ``spec_version``, ``spec_digest``
                and ``spec_base_urls``.
            parsed: Definitions of the document and why one is unsupported.

        Returns:
            Number of operations per review state.
        """
        self._lock(db, server.id)
        service = self.service(db, server_id=server.id)
        if service is None:
            raise RestReviewError("This server is not a REST API service.")
        rows = {_key(row): row for row in self.operations(db, server_id=server.id)}
        names = {row.tool_name for row in rows.values()}
        offered: set[str] = set()
        for definition, unsupported in parsed:
            key = f"{definition['method']} {definition['path']}"
            offered.add(key)
            row = rows.get(key)
            if row is None:
                name = _free_name(definition["name"], names)
                names.add(name)
                db.add(
                    models.RestApiOperation(
                        mcp_server_id=server.id,
                        method=definition["method"],
                        path=definition["path"],
                        tool_name=name,
                        origin="spec",
                        definition={**definition, "name": name},
                        state="new",
                        unsupported=unsupported,
                    )
                )
                continue
            if row.origin == "manual":
                # An administrator's own definition wins over the document.
                continue
            fresh = {**definition, "name": row.tool_name}
            same = _comparable(fresh) == _comparable(row.definition)
            if not row.selected:
                row.definition = fresh
                row.pending = None
                row.unsupported = unsupported
                row.state = "new" if row.state == "new" else "current"
            elif unsupported:
                # The published definition stays until someone reviews it.
                row.pending = None
                row.state = "removed"
            else:
                row.pending = None if same else fresh
                row.state = "current" if same else "changed"
        for key, row in rows.items():
            if key in offered or row.origin == "manual":
                continue
            if row.selected:
                row.pending = None
                row.state = "removed"
            else:
                db.delete(row)
        service.spec_source = spec_source
        for field in (
            "spec_url",
            "spec_title",
            "spec_version",
            "spec_digest",
            "spec_base_urls",
        ):
            setattr(service, field, spec.get(field))
        service.refreshed_at = datetime.now(timezone.utc)
        db.flush()
        return dict(
            Counter(row.state for row in self.operations(db, server_id=server.id))
        )

    def set_manual(
        self, db: Session, *, server_id: UUID, definitions: Sequence[dict[str, Any]]
    ) -> None:
        """Replace the operations an administrator defined.

        Raises:
            RestReviewError: If a definition repeats a route or tool name of the
                document.
        """
        rows = self.operations(db, server_id=server_id)
        manual = {_key(row): row for row in rows if row.origin == "manual"}
        names = {row.tool_name for row in rows if row.origin == "spec"}
        spec = {_key(row) for row in rows if row.origin == "spec"}
        wanted = {f"{d['method']} {d['path']}": d for d in definitions}
        for key, old in manual.items():
            if key not in wanted:
                db.delete(old)
        # Free the names first: two manual operations may swap them.
        db.flush()
        kept = [key for key in manual if key in wanted]
        for key in kept:
            manual[key].tool_name = f"tmp-{uuid4().hex}"
        db.flush()
        for key, definition in wanted.items():
            if key in spec:
                raise RestReviewError(f"{key} is already part of the API document.")
            if definition["name"] in names:
                raise RestReviewError(
                    f"The tool name {definition['name']} is already in use."
                )
            row = manual.get(key)
            if row is None:
                row = models.RestApiOperation(
                    mcp_server_id=server_id,
                    method=definition["method"],
                    path=definition["path"],
                    origin="manual",
                )
                db.add(row)
            row.tool_name = definition["name"]
            row.definition = definition
        db.flush()

    def review(
        self,
        db: Session,
        *,
        server: models.MCPServer,
        selected: Sequence[str],
        read_only: bool | None = None,
        manual: Sequence[dict[str, Any]] | None = None,
        expected_revision: str | None = None,
    ) -> None:
        """Publish exactly the selected operations.

        Changed operations take their pending definition, new ones are no longer
        marked, and removed ones disappear. The caller commits and recomputes
        name collisions.

        Args:
            db: Database session.
            server: The service's server row.
            selected: Operation keys to publish.
            read_only: New read-only flag, or None to keep it.
            manual: Replaces the manual definitions, or None to keep them.
            expected_revision: Revision the administrator reviewed.

        Raises:
            RestReviewConflictError: If the operations changed since then.
            RestReviewError: If a selected operation does not exist, was removed
                from the document or cannot be called.
        """
        self._lock(db, server.id)
        service = self.service(db, server_id=server.id)
        if service is None:
            raise RestReviewError("This server is not a REST API service.")
        before = self.operations(db, server_id=server.id)
        if expected_revision is not None and expected_revision != self.revision(
            service, before
        ):
            raise RestReviewConflictError(
                "The operations changed. Load them again and review the changes."
            )
        published_before = self._published_state(service, before)
        if manual is not None:
            self.set_manual(db, server_id=server.id, definitions=manual)
        rows = self.operations(db, server_id=server.id)
        wanted = set(selected)
        missing = wanted - {_key(row) for row in rows}
        if missing:
            raise RestReviewError(f"Unknown operation: {sorted(missing)[0][:200]}")
        if read_only is not None:
            service.read_only = read_only
        kept = []
        for row in rows:
            row.selected = _key(row) in wanted
            if row.selected and row.unsupported:
                raise RestReviewError(
                    f"{_key(row)} cannot be published. {row.unsupported}."
                )
            if row.state == "removed":
                if row.selected:
                    raise RestReviewError(
                        f"{_key(row)} is no longer in the API document or can no "
                        "longer be called. Leave it out to save."
                    )
                db.delete(row)
                continue
            if row.pending is not None:
                row.definition = row.pending
            row.state = "current"
            row.pending = None
            kept.append(row)
        db.flush()
        self._publish(db, server=server, rows=kept)
        if published_before != self._published_state(service, kept):
            # A call prepared against the old operations is refused at dispatch.
            server.grant_revision = uuid4()
        db.flush()

    def _published_state(
        self,
        service: models.RestApiService,
        rows: Sequence[models.RestApiOperation],
    ) -> str:
        return json.dumps(
            [service.read_only, [row.definition for row in rows if row.selected]],
            sort_keys=True,
        )

    def _publish(
        self,
        db: Session,
        *,
        server: models.MCPServer,
        rows: Sequence[models.RestApiOperation],
    ) -> None:
        """Copy the selected operations to the server's tool inventory."""
        from preloop.services.rest_api.service import tool_values

        from . import crud_mcp_tool

        now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        crud_mcp_tool.replace_inventory(
            db,
            server_id=server.id,
            tools=[
                {**tool_values(row.definition), "discovered_at": now}
                for row in rows
                if row.selected
            ],
        )
        server.last_scan_at = now

    def apply_definition(
        self, db: Session, *, server: models.MCPServer, definition: dict[str, Any]
    ) -> None:
        """Apply the ``rest_api`` section of a policy file.

        The listed operations become the published ones. Operations known from the
        API document but not listed stay unpublished.

        Args:
            db: Database session. The caller commits.
            server: The service's server row.
            definition: A dumped ``RestApiDefinition``.
        """
        self._lock(db, server.id)
        operations = definition.get("operations") or []
        service = self.service(db, server_id=server.id)
        spec_url = definition.get("spec_url")
        if service is None:
            service = self.create_service(
                db,
                server_id=server.id,
                read_only=definition["read_only"],
                spec_source="url" if spec_url else "manual",
                spec={"spec_url": spec_url} if spec_url else None,
            )
        elif spec_url and spec_url != service.spec_url:
            service.spec_url, service.spec_source = spec_url, "url"
            # They belong to the other document. A refresh reads the new ones.
            service.spec_base_urls = None
        rows = {_key(row): row for row in self.operations(db, server_id=server.id)}
        listed = {f"{item['method']} {item['path']}": item for item in operations}
        names = {item["name"] for item in operations}
        for key, old in rows.items():
            if key in listed:
                old.tool_name = f"tmp-{uuid4().hex}"
            elif old.tool_name in names:
                # An unlisted operation gives its name to a listed one.
                taken = names | {other.tool_name for other in rows.values()}
                old.tool_name = _free_name(old.tool_name, taken)
                old.definition = {**old.definition, "name": old.tool_name}
        db.flush()
        for key, item in listed.items():
            row = rows.get(key)
            if row is None:
                row = models.RestApiOperation(
                    mcp_server_id=server.id,
                    method=item["method"],
                    path=item["path"],
                    # A later refresh compares it with the document, if any.
                    origin="spec" if service.spec_source != "manual" else "manual",
                )
                db.add(row)
            row.tool_name = item["name"]
            row.definition = item
            row.pending = None
            row.state = "current"
            row.unsupported = None
        db.flush()
        self.review(
            db,
            server=server,
            selected=list(listed),
            read_only=definition["read_only"],
        )

    def _lock(self, db: Session, server_id: UUID) -> None:
        """Serialize changes with edits of the server row."""
        db.execute(
            select(models.MCPServer.id)
            .where(models.MCPServer.id == server_id)
            .with_for_update()
        ).scalar_one()


def _free_name(name: str, taken: set[str]) -> str:
    """A tool name that is not used yet, with a number when needed."""
    candidate, count = name, 2
    while candidate in taken:
        suffix = f"_{count}"
        candidate = name[: 64 - len(suffix)] + suffix
        count += 1
    return candidate


crud_rest_api = CRUDRestApi()
