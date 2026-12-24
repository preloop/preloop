"""Ask an admin to connect an MCP server, and answer such a request."""

from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session

from preloop.api.endpoints.tool_sets import _translate_errors
from preloop.api.endpoints.upstream_connections import interactive
from preloop.models import crud, models
from preloop.models.crud import server_request as requests
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import (
    VISIBLE_MCP_SERVER,
    AuthorizationContext,
    authorize,
    filter_viewable,
)
from preloop.services.mcp_catalog import get_catalog_server
from preloop.services.rate_limit import SERVER_REQUEST, enforce
from preloop.utils.permissions import require_permission, user_holds_permission

router = APIRouter(prefix="/server-requests", tags=["Server requests"])
User = Annotated[models.User, Depends(interactive)]
Database = Annotated[Session, Depends(get_db_session)]
Line = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=300, pattern=r"^[^\r\n]*$"
    ),
]
Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\r\n]*$"
    ),
]


class ServerAsk(BaseModel):
    """A catalog server, or a name with an optional address, and one line why."""

    model_config = ConfigDict(extra="forbid")
    catalog_id: str | None = Field(default=None, max_length=64)
    name: Name | None = None
    url: str | None = Field(default=None, max_length=2048)
    reason: Line

    @model_validator(mode="after")
    def _one_target(self) -> "ServerAsk":
        """A catalog entry supplies its own name and address."""
        if self.catalog_id and (self.name or self.url):
            raise ValueError("Choose a listed server or name one, not both.")
        if not self.catalog_id and not self.name:
            raise ValueError("Name the server.")
        if self.url:
            self.url = _public_address(self.url)
        return self


class ServerAnswer(BaseModel):
    """Connected with a verified server, or declined with a reason."""

    model_config = ConfigDict(extra="forbid")
    server_id: UUID | None = None
    reason: Line | None = None

    @model_validator(mode="after")
    def _one_answer(self) -> "ServerAnswer":
        """The person always learns why a request was declined."""
        if (self.server_id is None) == (self.reason is None):
            raise ValueError("Give the connected server or a reason to decline.")
        return self


def _public_address(value: str) -> str:
    """Refuse an address that could carry a secret into the Inbox."""
    message = (
        "Enter an HTTP or HTTPS address without credentials, a query or a fragment."
    )
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError(message) from exc
    if (
        parts.scheme not in ("http", "https")
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or any(c.isspace() for c in value.strip())
    ):
        raise ValueError(message)
    # ``hostname`` drops the brackets an IPv6 address needs before a port.
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}{f':{port}' if port else ''}{parts.path}"


def _is_listed_server(row: models.ServerRequest, address: str | None) -> bool:
    """Whether ``address`` is on a host of the listed server someone asked for."""
    entry = get_catalog_server(row.catalog_id or "")
    hosts = {urlsplit(row.url or "").hostname}
    if entry:
        hosts |= {host.lower() for host in entry.match.hosts}
        hosts |= {
            urlsplit(url).hostname
            for url in (entry.url, *entry.endpoint_options.values())
        }
    host = urlsplit(address or "").hostname
    return host is not None and host in hosts


def _can_connect(db: Session, user: models.User) -> bool:
    """One rule decides who asks and who answers, so nobody can do both."""
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    return (
        user.is_superuser or user_holds_permission(db, user, "create_mcp_servers")
    ) and authorize(context, "create_mcp_servers").allowed


def _require_connector(db: Session, user: models.User) -> None:
    """Only someone who can connect a server reads and answers requests."""
    if not _can_connect(db, user):
        raise HTTPException(403, "Only an admin can answer server requests.")


def _view(row: models.ServerRequest) -> dict[str, Any]:
    """What the requester and an admin may both read."""
    return dict(
        id=row.id,
        catalog_id=row.catalog_id,
        name=row.name,
        url=row.url,
        reason=row.reason,
        state=row.state,
        decision_reason=row.decision_reason,
        server_id=row.server_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _audit(db: Session, actor: models.User, action: str, row: Any, **more: Any) -> None:
    """Record who asked for or answered what, in the same transaction."""
    crud.crud_audit_log.log_action(
        db,
        account_id=row.account_id,
        user_id=actor.id,
        action=action,
        resource_type="server_request",
        resource_id=str(row.id),
        status="success",
        details={"server": row.name, **more},
        commit=False,
    )


@router.post("")
@require_permission("view_mcp_servers")
def ask_for_server(
    payload: ServerAsk, current_user: User, db: Database
) -> dict[str, Any]:
    """Save one request per person and server. Asking again changes nothing."""
    if _can_connect(db, current_user):
        raise HTTPException(409, "You can connect this server yourself.")
    enforce(SERVER_REQUEST, str(current_user.id))
    if payload.catalog_id:
        entry = get_catalog_server(payload.catalog_id)
        if entry is None:
            raise HTTPException(404, "This server is no longer listed.")
        target: dict[str, Any] = dict(
            server_key=f"catalog:{entry.id}",
            catalog_id=entry.id,
            name=entry.name,
            url=entry.url,
        )
    else:
        assert payload.name
        host = urlsplit(payload.url).hostname if payload.url else None
        target = dict(
            server_key=f"host:{host}" if host else f"name:{payload.name.casefold()}",
            catalog_id=None,
            name=payload.name,
            url=payload.url,
        )
    with _translate_errors(db):
        row, created = requests.submit(
            db, current_user, reason=payload.reason, **target
        )
        if created:
            _audit(db, current_user, "server.requested", row)
        result = _view(row)
        db.commit()
        return result


@router.get("")
def own_server_requests(current_user: User, db: Database) -> dict[str, Any]:
    """The caller's own requests with their answers."""
    return dict(items=[_view(row) for row in requests.mine(db, current_user)])


@router.get("/{request_id}")
@require_permission("create_mcp_servers")
def read_server_request(
    request_id: UUID, current_user: User, db: Database
) -> dict[str, Any]:
    """Fill the connect form for the admin who opens a waiting request."""
    _require_connector(db, current_user)
    with _translate_errors(db):
        return _view(requests.lookup(db, current_user.account_id, request_id))


@router.post("/{request_id}/withdraw")
def withdraw_server_request(
    request_id: UUID, current_user: User, db: Database
) -> dict[str, Any]:
    """Only the person who asked can take the request back."""
    with _translate_errors(db):
        row = requests.lookup(
            db, current_user.account_id, request_id, owner=current_user.id, lock=True
        )
        requests.withdraw(db, row)
        _audit(db, current_user, "server.request_withdrawn", row)
        result = _view(row)
        db.commit()
        return result


@router.post("/{request_id}/answer")
@require_permission("create_mcp_servers")
def answer_server_request(
    request_id: UUID, payload: ServerAnswer, current_user: User, db: Database
) -> dict[str, Any]:
    """Tell everyone who asked for this server what happened."""
    _require_connector(db, current_user)
    with _translate_errors(db):
        row = requests.lookup(db, current_user.account_id, request_id)
        if payload.server_id:
            server = crud.crud_mcp_server.get(
                db, id=payload.server_id, account_id=str(current_user.account_id)
            )
            if not server or not filter_viewable(
                db, current_user, VISIBLE_MCP_SERVER, [server]
            ):
                raise LookupError("Server unavailable")
            if server.status != "active" or not server.last_scan_at:
                raise ValueError("Finish connecting the server first.")
            # A named server may move: the admin decides which address it is.
            if row.catalog_id and not _is_listed_server(row, server.url):
                raise ValueError("This is not the server that was asked for.")
        people = requests.decide(
            db,
            row,
            current_user,
            "connected" if payload.server_id else "declined",
            reason=payload.reason,
            server_id=payload.server_id,
        )
        _audit(
            db,
            current_user,
            "server.request_answered",
            row,
            answer=row.state,
            people=people,
        )
        result = {**_view(row), "people": people}
        db.commit()
        return result
