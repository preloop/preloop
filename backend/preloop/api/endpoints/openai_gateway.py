"""OpenAI-compatible gateway endpoints."""

from __future__ import annotations

from typing import Any, Dict, Iterator, Optional

from fastapi import APIRouter, Body, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from preloop.models.db.session import get_db_session
from preloop.services.agent_session_headers import (
    native_parent_session_id_from_headers,
    native_session_id_from_headers,
)
from preloop.api.gateway_auth_dependency import get_model_gateway_auth_context
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.api.deps import get_budget_enforcer
from preloop.services.gateway_streaming import GatewayStreamingResponse
from preloop.services import private_review
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import (
    OpenAIGatewayService,
    runtime_session_response_headers,
)

router = APIRouter(include_in_schema=False)


_WARNING_HEADER_MAX_LEN = 256


def _sanitize_header_value(value: str, max_len: int = _WARNING_HEADER_MAX_LEN) -> str:
    """Make an arbitrary string safe to emit as an HTTP header value.

    The warning text embeds client-controlled input (the requested model
    spelling) and model names that may contain anything a user or an
    agent-onboarding import wrote. Three hazards are neutralized:

    * CR/LF would split the header (response-splitting/injection class);
    * non-latin-1 characters (CJK/emoji in a model name) raise
      ``UnicodeEncodeError`` inside Starlette's ``Response.init_headers``,
      turning a successful completion into a 500 on exactly the collision
      path this header exists to make visible;
    * unbounded model inventories could inflate the header past proxy
      limits, so the value is capped.
    """
    cleaned = value.replace("\r", " ").replace("\n", " ")
    cleaned = cleaned.encode("ascii", "replace").decode("ascii")
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def _codex_relay_headers(service: OpenAIGatewayService) -> Dict[str, str]:
    """Upstream Codex headers the client must see to keep sticky routing.

    The ChatGPT Codex backend returns ``x-codex-turn-state``; Codex captures
    it from the response and replays it on every request in the same turn.
    The value was already bounded to printable ASCII by the service.
    """
    if isinstance(getattr(service, "private_review_pin", None), str):
        return {
            "Cache-Control": "no-store",
            "X-Preloop-Gateway-Request-Id": str(service._gateway_request_id),
        }
    turn_state = getattr(service, "codex_turn_state", None)
    if isinstance(turn_state, str) and turn_state:
        return {"x-codex-turn-state": turn_state}
    return {}


def _with_gateway_warnings(
    result: Dict[str, Any], service: OpenAIGatewayService
) -> Any:
    """Attach the request's warning header to a non-streaming result.

    The service records non-fatal warnings while serving a request: the
    requested alias matched more than one binding, or a configured budget
    could not be enforced because the model has no known price. Surfacing
    them as ``X-Preloop-Warning`` keeps the body OpenAI-compatible while
    making the condition visible to the caller.

    The id of the usage row written for the request is returned as
    ``X-Preloop-Usage-Id`` so a caller (``preloop models smoke``) can name
    the exact row the Cost page counts.
    """
    headers: Dict[str, str] = {}
    warning = service.response_warning
    if warning:
        headers["X-Preloop-Warning"] = _sanitize_header_value(warning)
    usage_id = getattr(service, "last_usage_id", None)
    if isinstance(usage_id, str) and usage_id:
        headers["X-Preloop-Usage-Id"] = _sanitize_header_value(usage_id)
    headers.update(_codex_relay_headers(service))
    headers.update(runtime_session_response_headers(service))
    if headers:
        return JSONResponse(content=result, headers=headers)
    return result


def _streaming_with_gateway_warnings(
    events: Iterator[str], service: OpenAIGatewayService
) -> GatewayStreamingResponse:
    """Attach the request's warning header to a streaming result.

    The service's ``stream_*`` methods are plain functions, not generators:
    they resolve the model, run budget preflight and open the upstream stream
    before handing back the body generator. So by the time ``events`` exists
    every pre-dispatch warning is already recorded on ``service`` and the
    headers have not been sent yet. Reading ``response_warning`` here, after
    the argument was evaluated, is what puts the warning on the wire for
    ``stream: true`` callers (issue #810).
    """
    warning = service.response_warning
    headers: Dict[str, str] = {}
    if warning:
        headers["X-Preloop-Warning"] = _sanitize_header_value(warning)
    headers.update(_codex_relay_headers(service))
    headers.update(runtime_session_response_headers(service))
    return GatewayStreamingResponse(
        events,
        media_type="text/event-stream",
        headers=headers or None,
        on_complete=service.flush_deferred_stream_record,
        max_seconds=service.agent_seconds_left(),
    )


@router.get("/models")
def list_models(
    client_version: Optional[str] = None,
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_model_gateway_auth_context),
) -> Dict[str, Any]:
    """List models available via the Preloop gateway."""
    return OpenAIGatewayService(db, auth_context, owns_db_session=True).list_models(
        codex_client_version=client_version
    )


@router.post("/chat/completions")
def create_chat_completion(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_model_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
    x_preloop_session_id: Optional[str] = Header(None, alias="X-Preloop-Session-Id"),
) -> Any:
    """Create an OpenAI-compatible chat completion.

    OpenCode (``x-session-id``) and Codex (``session-id``/``thread-id``) both
    stamp their own conversation id on every request; reading it is what stops
    every conversation on a machine collapsing onto one eternal runtime session.
    Preloop's own header still wins, and agent-native headers are only trusted
    for the agent the credential identifies — see
    :mod:`preloop.services.agent_session_headers`.

    OpenCode additionally names the session that spawned a subagent's session
    (``x-parent-session-id``); it is read on the same terms and only when the
    session id came from the harness, so an operator-supplied
    ``X-Preloop-Session-Id`` is never given a parent it did not ask for.
    """
    service = OpenAIGatewayService(
        db,
        auth_context,
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
        # Only the Codex routing set; the identity relay stays /responses-only.
        codex_routing_headers=request.headers,
        client_session_id=x_preloop_session_id
        or native_session_id_from_headers(request.headers, auth_context=auth_context),
        # Only the explicit Preloop header opts a plain API key into a
        # runtime session; a vendor-native header must not.
        client_session_id_is_explicit=bool(x_preloop_session_id),
        client_parent_session_id=(
            None
            if x_preloop_session_id
            else native_parent_session_id_from_headers(
                request.headers, auth_context=auth_context
            )
        ),
    )
    if payload.get("stream"):
        return _streaming_with_gateway_warnings(
            service.stream_chat_completion(payload), service
        )
    return _with_gateway_warnings(service.create_chat_completion(payload), service)


@router.get("/private-review")
def private_review_preflight(
    model: str,
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_model_gateway_auth_context),
) -> JSONResponse:
    """Preview a private review binding without submitting content."""
    service = OpenAIGatewayService(db, auth_context, owns_db_session=True)
    return JSONResponse(
        service.private_review_preflight(model), headers={"Cache-Control": "no-store"}
    )


@router.post("/private-review/responses")
def private_review_response(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_model_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
) -> Any:
    """Require the reviewed route on every call, including retries."""
    return _serve_response(
        request,
        payload,
        db,
        auth_context,
        budget_enforcer,
        request.headers.get("X-Preloop-Session-Id"),
        request.headers.getlist("X-Preloop-Review-Pin"),
    )


@router.post("/responses")
def create_response(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_model_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
    x_preloop_session_id: Optional[str] = Header(None, alias="X-Preloop-Session-Id"),
) -> Any:
    """Create an OpenAI-compatible response.

    This is the route Codex uses (``wire_api = "responses"``). Codex sends its
    conversation uuid as ``session-id``/``thread-id`` headers and again as the
    body's ``prompt_cache_key``; both are read, so the fix survives either
    signal being dropped. See :func:`create_chat_completion` for precedence.
    """
    if "X-Preloop-Review-Pin" in request.headers:
        raise private_review.denied()
    return _serve_response(
        request, payload, db, auth_context, budget_enforcer, x_preloop_session_id, None
    )


def _serve_response(
    request: Request,
    payload: Dict[str, Any],
    db: Session,
    auth_context: ModelGatewayAuthContext,
    budget_enforcer: Any,
    x_preloop_session_id: Optional[str],
    pins: list[str] | None,
) -> Any:
    """Apply identical identity, policy and budget handling on both routes."""
    service = OpenAIGatewayService(
        db,
        auth_context,
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
        client_identity_headers=request.headers,
        client_session_id=x_preloop_session_id
        or native_session_id_from_headers(request.headers, auth_context=auth_context),
        # Only the explicit Preloop header opts a plain API key into a
        # runtime session; a vendor-native header must not.
        client_session_id_is_explicit=bool(x_preloop_session_id),
        client_parent_session_id=(
            None
            if x_preloop_session_id
            else native_parent_session_id_from_headers(
                request.headers, auth_context=auth_context
            )
        ),
    )
    try:
        if pins is not None:
            service.private_review_pin = private_review.validate_request(pins, payload)
        if payload.get("stream"):
            return _streaming_with_gateway_warnings(
                service.stream_response(payload), service
            )
        return _with_gateway_warnings(service.create_response(payload), service)
    except ModelGatewayAPIError as exc:
        if pins is not None and exc.code == "private_review_denied":
            request_id = service.record_private_review_refusal()
            exc.extra_response_headers = {  # type: ignore[attr-defined]
                "Cache-Control": "no-store",
                "X-Preloop-Gateway-Request-Id": request_id,
            }
        raise


@router.post("/embeddings")
def create_embedding(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_model_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
    x_preloop_session_id: Optional[str] = Header(None, alias="X-Preloop-Session-Id"),
) -> Any:
    """Create OpenAI-compatible embeddings.

    Same authentication, account scoping, budget preflight and usage
    accounting as the completions routes; embeddings carry no stream, so
    there is no SSE branch here. Parent lineage is read on the same terms
    as chat and responses: a subagent whose first request is an embedding
    must still record who spawned it.
    """
    service = OpenAIGatewayService(
        db,
        auth_context,
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
        client_session_id=x_preloop_session_id
        or native_session_id_from_headers(request.headers, auth_context=auth_context),
        # Only the explicit Preloop header opts a plain API key into a
        # runtime session; a vendor-native header must not.
        client_session_id_is_explicit=bool(x_preloop_session_id),
        client_parent_session_id=(
            None
            if x_preloop_session_id
            else native_parent_session_id_from_headers(
                request.headers, auth_context=auth_context
            )
        ),
    )
    return _with_gateway_warnings(service.create_embedding(payload), service)
