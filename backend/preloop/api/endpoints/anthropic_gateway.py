"""Anthropic-compatible gateway endpoints.

Serves Claude Code, Claude Desktop in gateway mode (``inferenceProvider:
gateway``) and a customer-run Claude apps gateway that uses Preloop as its
``provider: anthropic`` upstream. A trusted upstream key
(``model_gateway:trusted_upstream``) may name the developer behind each
request in identity headers; see
:mod:`preloop.services.gateway_upstream_identity`.
"""

from __future__ import annotations

import dataclasses

from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from preloop.api.deps import get_budget_enforcer
from preloop.models.db.session import get_db_session
from preloop.services.agent_session_headers import (
    CLAUDE_CODE_AGENT_ID_HEADER,
    claude_code_session_lineage,
)
from preloop.services.gateway_streaming import GatewayStreamingResponse
from preloop.services.gateway_upstream_identity import (
    CLIENT_UNKNOWN,
    GATEWAY_SOURCE_APPS_GATEWAY,
    GATEWAY_SOURCE_DIRECT,
    apply_trusted_upstream,
    detect_client,
    fallback_session_id,
    to_trusted_upstream_error,
)
from preloop.services.gateway_claude_seat_auth import (
    AUTH_METHOD_CLAUDE_SEAT,
    audit_seat_rejection,
    authenticate_seat_bearer,
)
from preloop.services.gateway_claude_seat_auth import (
    CONNECTION_HEADER as SEAT_CONNECTION_HEADER,
)
from preloop.services.gateway_idp_auth import authenticate_idp_bearer
from preloop.services.model_gateway_auth import (
    ModelGatewayAuthContext,
    authenticate_bearer_token,
)
from preloop.services.model_allowlist import MODEL_NOT_ALLOWED_ERROR_CODE
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import (
    OpenAIGatewayService,
    runtime_session_response_headers,
)

router = APIRouter(include_in_schema=False)

#: Request headers Preloop already handles itself; every other ``anthropic-*``
#: header is relayed verbatim.
_HANDLED_ANTHROPIC_HEADERS = frozenset({"anthropic-version", "anthropic-beta"})


async def get_anthropic_gateway_auth_context(
    request: Request,
    x_api_key: Optional[str] = Header(None, alias="x-api-key"),
    authorization: Optional[str] = Header(None),
    anthropic_version: Optional[str] = Header(None, alias="anthropic-version"),
    db: Session = Depends(get_db_session),
) -> ModelGatewayAuthContext:
    """Authenticate an Anthropic-compatible gateway request.

    On a trusted upstream key the upstream secret is checked (401 when
    configured and missing or wrong) and the identity headers resolve the
    gateway subject. On any other credential the identity headers are
    ignored.
    """
    if not anthropic_version:
        raise ModelGatewayAPIError(
            provider="anthropic",
            status_code=400,
            message="Missing anthropic-version header",
        )

    token = x_api_key
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:]
    if not token:
        raise ModelGatewayAPIError(
            provider="anthropic",
            status_code=401,
            message="Missing API key",
            origin="gateway",
        )

    if not x_api_key:
        # Only a bearer can be a customer IdP token; ``x-api-key`` never is.
        idp_context = await authenticate_idp_bearer(token, db)
        if idp_context is not None:
            return idp_context
        # A Claude seat's own subscription token, sent because the Claude
        # organization pushed this gateway as ANTHROPIC_BASE_URL.
        seat_context = await authenticate_seat_bearer(
            token,
            db,
            request.headers.get(SEAT_CONNECTION_HEADER),
            endpoint=request.url.path,
            session_id=request.headers.get("X-Claude-Code-Session-Id"),
        )
        if seat_context is not None:
            return seat_context

    auth_context = await authenticate_bearer_token(
        token, db, owns_db_session=True, allow_read_only_review=True
    )
    if not auth_context:
        raise ModelGatewayAPIError(
            provider="anthropic",
            status_code=401,
            message="Invalid authentication credentials",
            origin="gateway",
        )
    auth_context = await apply_trusted_upstream(auth_context, request.headers, db)
    from preloop.services.host_exec_gateway import (
        EXECUTION_MARKER_HEADER,
        attach_execution_marker,
    )

    return await attach_execution_marker(
        auth_context,
        request.headers.get(EXECUTION_MARKER_HEADER),
        db,
        provider="anthropic",
    )


def _extra_anthropic_headers(request: Request) -> Dict[str, str]:
    """Client ``anthropic-*`` headers other than version and beta."""
    return {
        name.lower(): value
        for name, value in request.headers.items()
        if name.lower().startswith("anthropic-")
        and name.lower() not in _HANDLED_ANTHROPIC_HEADERS
    }


def _client_request_id(request: Request) -> Optional[str]:
    """The client's ``x-client-request-id`` when bounded and printable."""
    value = request.headers.get("x-client-request-id")
    if value and len(value) <= 255 and all(32 <= ord(c) <= 126 for c in value):
        return value
    return None


def _attribution(
    request: Request, auth_context: ModelGatewayAuthContext
) -> Dict[str, Any]:
    """Usage ``meta_data`` attribution fields for this request."""
    subject = auth_context.gateway_subject
    attribution = {
        "gateway_source": (
            GATEWAY_SOURCE_APPS_GATEWAY
            if auth_context.trusted_upstream
            else GATEWAY_SOURCE_DIRECT
        ),
        "client": detect_client(request.headers) or CLIENT_UNKNOWN,
        "gateway_subject_id": str(subject.id) if subject is not None else None,
        "gateway_subject_email": subject.email if subject is not None else None,
        # Claude clients report this id on their OTLP api_request events; it
        # is how telemetry finds this row (#1412).
        "client_request_id": _client_request_id(request),
    }
    if auth_context.auth_method is not None:
        attribution["auth_method"] = auth_context.auth_method
        if auth_context.idp_provider_id is not None:
            attribution["idp_provider_id"] = str(auth_context.idp_provider_id)
        if auth_context.claude_org_connection_id is not None:
            attribution["claude_org_connection_id"] = str(
                auth_context.claude_org_connection_id
            )
    return attribution


def _client_facing_allowlist_error(exc: ModelGatewayAPIError) -> ModelGatewayAPIError:
    """Answer an allowlist denial with 400 ``invalid_request_error`` (#2590).

    Claude Code treats any 403 from a custom ``ANTHROPIC_BASE_URL`` as an
    authentication failure and prefixes it with ``Failed to authenticate`` or
    ``Please run /login``; a 404 is replaced by its own "issue with the
    selected model" text. A 400 is printed as ``API Error: 400 <message>``,
    so the policy message reaches the user unchanged. Only the response to
    the client changes: usage and audit rows keep recording the denial as
    the 403 ``model_not_allowed`` policy outcome.

    Args:
        exc: The gateway error raised by the service.

    Returns:
        A 400 copy for an allowlist denial, otherwise ``exc`` itself.
    """
    if exc.status_code != 403 or exc.code != MODEL_NOT_ALLOWED_ERROR_CODE:
        return exc
    return dataclasses.replace(exc, status_code=400, error_type="invalid_request_error")


def _run(
    auth_context: ModelGatewayAuthContext,
    service: OpenAIGatewayService,
    request: Request,
    db: Session,
    call: Callable[[], Any],
) -> Any:
    """Run a service call, mapping denials to the trusted upstream contract.

    Only a trusted upstream request that named a developer gets the 429
    contract; every other request keeps its error unchanged (budget denials
    are already 429 there, #1447). Relayable upstream response headers ride on the error too.
    """
    try:
        return call()
    except ModelGatewayAPIError as exc:
        if (
            auth_context.auth_method == AUTH_METHOD_CLAUDE_SEAT
            and auth_context.api_key_id is not None
            and service.last_usage_id is None
        ):
            audit_seat_rejection(
                db,
                account_id=auth_context.account_id,
                api_key_id=auth_context.api_key_id,
                endpoint=request.url.path,
                error=exc,
                subject=auth_context.gateway_subject,
            )
        error = exc
        # A Claude seat is a direct client (Claude Code), not an apps gateway
        # that understands the trusted upstream 429 contract.
        if (
            auth_context.gateway_subject is not None
            and auth_context.auth_method != AUTH_METHOD_CLAUDE_SEAT
        ):
            error = to_trusted_upstream_error(exc, auth_context.gateway_subject)
        error = _client_facing_allowlist_error(error)
        if service.upstream_response_headers:
            error.extra_response_headers = dict(  # type: ignore[attr-defined]
                service.upstream_response_headers
            )
        if error is exc:
            raise
        raise error from exc


def _response_headers(service: OpenAIGatewayService) -> Dict[str, str]:
    """Relayable upstream headers plus the attributed runtime session."""
    headers = dict(service.upstream_response_headers or {})
    headers.update(runtime_session_response_headers(service))
    return headers


def _with_upstream_headers(result: Any, service: OpenAIGatewayService) -> Any:
    """Attach relayable upstream response headers to a JSON result."""
    headers = _response_headers(service)
    if headers and isinstance(result, dict):
        return JSONResponse(content=result, headers=headers)
    return result


@router.post("/messages")
def create_message(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_anthropic_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
    x_preloop_session_id: Optional[str] = Header(None, alias="X-Preloop-Session-Id"),
    x_claude_code_session_id: Optional[str] = Header(
        None, alias="X-Claude-Code-Session-Id"
    ),
    x_claude_code_agent_id: Optional[str] = Header(
        None, alias=CLAUDE_CODE_AGENT_ID_HEADER
    ),
    anthropic_version: Optional[str] = Header(None, alias="anthropic-version"),
    anthropic_beta: Optional[str] = Header(None, alias="anthropic-beta"),
) -> Any:
    """Create an Anthropic-compatible message.

    The ``anthropic-version`` and ``anthropic-beta`` headers, and any other
    ``anthropic-*`` header, are forwarded so the subscription-OAuth
    passthrough preserves the client's requested API surface (e.g.
    prompt-caching betas) upstream.

    Claude Code does not send ``X-Preloop-Session-Id``; it stamps its own
    conversation id on ``X-Claude-Code-Session-Id`` (and, redundantly, inside
    ``metadata.user_id``). Accepting it here means each real Claude Code session
    gets its own runtime session instead of every run on a machine collapsing
    onto one eternal session row. Preloop's own header still wins when both are
    present, so an explicit per-run id is never overridden.

    A subagent's turns carry the parent's session id plus their own
    ``X-Claude-Code-Agent-Id``, so they are keyed by both and record the
    session they were spawned from (see
    :func:`preloop.services.agent_session_headers.claude_code_session_lineage`).
    A turn without that header is a parent turn and is keyed exactly as before.

    A trusted upstream request that names a developer but carries no session
    header is grouped as ``gw:<gateway_subject_id>:<UTC date>``.
    """
    lineage = claude_code_session_lineage(
        x_claude_code_session_id, x_claude_code_agent_id
    )
    subject = auth_context.gateway_subject
    client_session_id = x_preloop_session_id or lineage.session_id
    if client_session_id is None and subject is not None:
        client_session_id = fallback_session_id(subject)
    service = OpenAIGatewayService(
        db,
        auth_context,
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
        client_session_id=client_session_id,
        # Claude Code's vendor header is read without a principal-type gate,
        # so a plain API key must not be opted in by it: only the explicit
        # Preloop header does that. A developer named by a trusted upstream
        # key is a known principal, so its sessions are recorded too.
        client_session_id_is_explicit=bool(x_preloop_session_id) or subject is not None,
        client_parent_session_id=(
            None if x_preloop_session_id else lineage.parent_session_id
        ),
    )
    service.gateway_attribution = _attribution(request, auth_context)
    service.extra_anthropic_headers = _extra_anthropic_headers(request)
    if payload.get("stream"):
        events = _run(
            auth_context,
            service,
            request,
            db,
            lambda: service.stream_message(
                payload,
                anthropic_version=anthropic_version,
                anthropic_beta=anthropic_beta,
            ),
        )
        return GatewayStreamingResponse(
            events,
            media_type="text/event-stream",
            headers=_response_headers(service) or None,
            on_complete=service.flush_deferred_stream_record,
            max_seconds=service.agent_seconds_left(),
        )
    result = _run(
        auth_context,
        service,
        request,
        db,
        lambda: service.create_message(
            payload,
            anthropic_version=anthropic_version,
            anthropic_beta=anthropic_beta,
        ),
    )
    return _with_upstream_headers(result, service)


@router.post("/messages/count_tokens")
def count_message_tokens(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_anthropic_gateway_auth_context),
    anthropic_version: Optional[str] = Header(None, alias="anthropic-version"),
    anthropic_beta: Optional[str] = Header(None, alias="anthropic-beta"),
) -> Any:
    """Count input tokens for a Messages request.

    Forwarded upstream for Anthropic models; no usage row is written and no
    budget is charged. Authentication and model authorization still apply.
    """
    service = OpenAIGatewayService(db, auth_context, owns_db_session=True)
    service.extra_anthropic_headers = _extra_anthropic_headers(request)
    result = _run(
        auth_context,
        service,
        request,
        db,
        lambda: service.count_message_tokens(
            payload,
            anthropic_version=anthropic_version,
            anthropic_beta=anthropic_beta,
        ),
    )
    return _with_upstream_headers(result, service)


@router.get("/models")
def list_models(
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_anthropic_gateway_auth_context),
) -> Dict[str, Any]:
    """List gateway models in Anthropic's shape, filtered by allowed models."""
    return OpenAIGatewayService(
        db, auth_context, owns_db_session=True
    ).list_anthropic_models()
