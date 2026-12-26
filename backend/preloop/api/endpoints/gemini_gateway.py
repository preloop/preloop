"""Gemini-compatible gateway endpoints."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, Query
from sqlalchemy.orm import Session
from fastapi.responses import JSONResponse
from starlette.responses import StreamingResponse

from preloop.api.deps import get_budget_enforcer
from preloop.models.db.session import get_db_session
from preloop.services.gateway_streaming import GatewayStreamingResponse
from preloop.services.gemini_gateway import GeminiGatewayService
from preloop.services.model_gateway_auth import (
    ModelGatewayAuthContext,
    authenticate_bearer_token,
)
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import runtime_session_response_headers

router = APIRouter(include_in_schema=False)


async def get_gemini_gateway_auth_context(
    x_goog_api_key: Optional[str] = Header(None, alias="x-goog-api-key"),
    api_key: Optional[str] = Header(None, alias="api-key"),
    authorization: Optional[str] = Header(None),
    key: Optional[str] = Query(None),
    db: Session = Depends(get_db_session),
) -> ModelGatewayAuthContext:
    """Authenticate a Gemini-compatible gateway request."""
    token = x_goog_api_key or key or api_key
    if not token and authorization:
        if authorization.lower().startswith("bearer "):
            token = authorization[7:]
        else:
            token = authorization
    if not token:
        raise ModelGatewayAPIError(
            provider="gemini",
            status_code=401,
            message="Missing API key",
            origin="gateway",
        )

    auth_context = await authenticate_bearer_token(
        token, db, owns_db_session=True, allow_read_only_review=True
    )
    if not auth_context:
        raise ModelGatewayAPIError(
            provider="gemini",
            status_code=401,
            message="Invalid API key",
            origin="gateway",
        )
    return auth_context


@router.get("/models")
def list_models(
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_gemini_gateway_auth_context),
) -> Dict[str, Any]:
    """List Gemini-compatible model aliases."""
    return GeminiGatewayService(db, auth_context, owns_db_session=True).list_models()


@router.get("/models/{model_name:path}")
def get_model(
    model_name: str,
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_gemini_gateway_auth_context),
) -> Dict[str, Any]:
    """Return Gemini-compatible metadata for one model alias."""
    return GeminiGatewayService(db, auth_context, owns_db_session=True).get_model(
        model_name
    )


@router.post("/models/{model_name:path}:generateContent")
def generate_content(
    model_name: str,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_gemini_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
    x_preloop_session_id: Optional[str] = Header(None, alias="X-Preloop-Session-Id"),
) -> Any:
    """Generate Gemini-compatible content from the shared gateway."""
    service = GeminiGatewayService(
        db,
        auth_context,
        client_session_id=x_preloop_session_id,
        client_session_id_is_explicit=bool(x_preloop_session_id),
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
    )
    result = service.generate_content(model_name, payload)
    headers = runtime_session_response_headers(service)
    if headers:
        return JSONResponse(content=result, headers=headers)
    return result


@router.post("/models/{model_name:path}:streamGenerateContent")
def stream_generate_content(
    model_name: str,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db_session),
    auth_context: ModelGatewayAuthContext = Depends(get_gemini_gateway_auth_context),
    budget_enforcer: Any = Depends(get_budget_enforcer),
    x_preloop_session_id: Optional[str] = Header(None, alias="X-Preloop-Session-Id"),
) -> StreamingResponse:
    """Stream Gemini-compatible content from the shared gateway."""
    service = GeminiGatewayService(
        db,
        auth_context,
        client_session_id=x_preloop_session_id,
        client_session_id_is_explicit=bool(x_preloop_session_id),
        budget_enforcer=budget_enforcer,
        owns_db_session=True,
    )
    return GatewayStreamingResponse(
        service.stream_generate_content(model_name, payload),
        media_type="text/event-stream",
        headers=runtime_session_response_headers(service) or None,
        on_complete=service.flush_deferred_stream_record,
        max_seconds=service.agent_seconds_left(),
    )
