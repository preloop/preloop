"""Approved OpenRouter routes for gateway-bound native reviews."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from uuid import UUID
from typing import Any, Callable, Iterator

import httpx

from preloop.schemas.openrouter import validate_provider_preferences
from preloop.services.model_gateway_errors import ModelGatewayAPIError

logger = logging.getLogger(__name__)

OPENROUTER_BASE = "https://openrouter.ai/api/v1"


def strict_route_fingerprint(model: Any, account_id: Any) -> str:
    """Bind the approved destination, credential generation and saved restrictions.

    No secret is resolved here. OpenRouter account settings, including exclusion
    of Safety Retention endpoints, must be verified by the credential owner.
    """
    metadata = getattr(model, "meta_data", None)
    gateway = metadata.get("gateway") if isinstance(metadata, dict) else None
    if (
        not isinstance(gateway, dict)
        or gateway.get("enabled") is not True
        or gateway.get("url")
        or gateway.get("provider_adapter", "preloop") != "preloop"
        or gateway.get("transport_mode", "preloop_gateway") != "preloop_gateway"
    ):
        raise ValueError("Strict review privacy requires the default Preloop gateway.")
    identifier = getattr(model, "model_identifier", None)
    version = getattr(model, "credentials_version", None)
    if (
        not account_id
        or not getattr(model, "id", None)
        or str(getattr(model, "account_id", None)) != str(account_id)
        or getattr(model, "provider_name", None) != "openrouter"
        or getattr(model, "api_endpoint", None)
        not in (OPENROUTER_BASE, OPENROUTER_BASE + "/")
        or getattr(model, "endpoint_type", "direct") != "direct"
        or getattr(model, "runner_id", None)
        or not getattr(model, "credentials_secret_id", None)
        or getattr(model, "credential_type", None) != "api_key"
        or type(version) is not int
        or version < 1
        or not isinstance(identifier, str)
        or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9._-]*/[a-zA-Z0-9][a-zA-Z0-9._-]*", identifier
        )
        or identifier.lower().startswith("openrouter/")
    ):
        raise ValueError(
            "Select an account-owned OpenRouter API key and a specific vendor/model at https://openrouter.ai/api/v1."
        )
    params = getattr(model, "model_parameters", None)
    policy = validate_provider_preferences(
        params.get("provider", {}) if isinstance(params, dict) else {}
    )
    if (
        not policy.get("only")
        or policy.get("zdr") is not True
        or policy.get("data_collection") != "deny"
        or policy.get("allow_fallbacks") is not False
    ):
        raise ValueError(
            "Set Only these providers, Zero data retention only and Deny data collection, and disable Allow fallbacks."
        )
    approved = [
        "review-zdr-v1",
        str(account_id),
        str(model.id),
        identifier,
        model.api_endpoint,
        str(model.credentials_secret_id),
        version,
        gateway,
        policy,
    ]
    return hashlib.sha256(json.dumps(approved, sort_keys=True).encode()).hexdigest()


def strict_context(auth: Any) -> dict[str, Any] | None:
    """Only controller-issued credential context can select the enforced route."""
    context = getattr(getattr(auth, "api_key", None), "context_data", None)
    return context if isinstance(context, dict) and "zdr_route" in context else None


def blocked() -> ModelGatewayAPIError:
    """Return a terminal, content-free local refusal."""
    return ModelGatewayAPIError(
        provider="openai",
        status_code=403,
        code="review_route_denied",
        origin="gateway",
        terminal=True,
        message="Strict review privacy blocked an unapproved model route. Check the saved model, credential and provider restrictions.",
    )


def enforce_route(auth: Any, model: Any) -> None:
    """Verify both the initial snapshot and the live row used for credentials."""
    context = strict_context(auth)
    if context is None:
        return
    try:
        fingerprint = strict_route_fingerprint(model, auth.account_id)
    except ValueError:
        raise blocked() from None
    if (
        not context.get("flow_execution_id")
        or context.get("ai_model_id") != str(model.id)
        or context["zdr_route"] != fingerprint
    ):
        raise blocked()


class _CheckedStream:
    """Keep the original adapter's billing chunks and close the per-call client."""

    def __init__(self, response: Any, http: httpx.Client) -> None:
        self.response = response
        self.http = http

    @property
    def chunks(self) -> Any:
        return getattr(self.response, "chunks", None)

    def close(self) -> None:
        self.http.close()

    def __iter__(self) -> Iterator[Any]:
        try:
            yield from self.response
        finally:
            self.close()


class StrictDispatches:
    """Track HTTP attempts across adapter clients for one gateway request."""

    def __init__(self, execution_id: object, request_id: str | None) -> None:
        try:
            self.execution = UUID(str(execution_id))
            self.request = UUID(str(request_id)).hex
        except ValueError:
            raise blocked() from None
        self.count = 0

    def record(self) -> None:
        """Emit before I/O, even when no response or usage row survives."""
        self.count += 1
        logger.info(
            "strict_review_dispatch execution_id=%s gateway_request_id=%s attempt=%d",
            self.execution,
            self.request,
            self.count,
        )


class _StrictTransport(httpx.HTTPTransport):
    """Observe dispatch after the serialized request passes policy checks."""

    def __init__(self, dispatches: StrictDispatches) -> None:
        super().__init__(trust_env=False, retries=0)
        self._dispatches = dispatches

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self._dispatches.record()
        return super().handle_request(request)


def checked_completion(
    complete: Callable[..., Any],
    model: Any,
    kwargs: dict[str, Any],
    observe_stream: Callable[[Any], None],
    dispatches: StrictDispatches,
) -> Any:
    """Check the final serialized request on each attempt, including streaming.

    Use a request-local HTTP client for the OpenRouter adapter. Never follow
    redirects or share credential-bearing state between models. The stream
    owns its client until the last chunk or a failed first read.
    """
    from litellm.llms.custom_httpx.http_handler import HTTPHandler

    policy = validate_provider_preferences(model.model_parameters["provider"])
    identifier = model.model_identifier
    if (
        kwargs.get("model") != "openrouter/" + identifier
        or kwargs.get("api_base") != model.api_endpoint
        or not kwargs.get("api_key")
        or kwargs.get("extra_body", {}).get("provider") != policy
    ):
        raise blocked()

    def before_send(request: httpx.Request) -> None:
        body = json.loads(request.content)
        if (
            request.method != "POST"
            or str(request.url) != OPENROUTER_BASE + "/chat/completions"
            or request.headers.get("authorization") != "Bearer " + kwargs["api_key"]
            or not isinstance(body, dict)
            or body.get("model") != identifier
            or body.get("provider") != policy
            or body.keys() & {"models", "route", "plugins", "transforms", "preset"}
        ):
            raise blocked()

    def client() -> httpx.Client:
        return httpx.Client(
            timeout=600,
            transport=_StrictTransport(dispatches),
            follow_redirects=False,
            trust_env=False,
            event_hooks={"request": [before_send]},
        )

    http = client()
    transferred = False
    try:
        response = complete(**kwargs, client=HTTPHandler(client=http))
        if not kwargs.get("stream"):
            return response
        observe_stream(response)
        transferred = True
        return _CheckedStream(response, http)
    finally:
        if not transferred:
            http.close()
