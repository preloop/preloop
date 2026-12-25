"""Private Responses route identity and local, content-free refusals."""

import hashlib
import hmac
import json
import re
from typing import Any
from urllib import request

from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.model_route import credential_reference
from preloop.services.model_runtime_resolver import effective_gateway_alias
from preloop.services.secret_service import OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE


def denied() -> ModelGatewayAPIError:
    """Return a terminal refusal without reflecting client data."""
    return ModelGatewayAPIError(
        provider="openai",
        status_code=403,
        code="private_review_denied",
        origin="gateway",
        terminal=True,
        message="Private review requires an approved Codex route, a current review pin and no tools.",
    )


def validate_request(pins: list[str], payload: dict[str, Any]) -> str:
    """Reject ambiguous headers, server tools and unsupported request modes."""
    if (
        len(pins) != 1
        or not re.fullmatch("[a-f0-9]{64}", pins[0])
        or payload.get("tools", []) != []
        or payload.get("tool_choice", "auto") not in ("auto", "none")
        or payload.get("background", False) is not False
        or payload.get("store", False) is not False
    ):
        raise denied()
    return pins[0]


def describe(
    auth: ModelGatewayAuthContext, model: Any, pin: str | None = None
) -> dict[str, Any]:
    """Bind the authorized actor and route. The pin confers no permissions."""
    context = getattr(auth.api_key, "context_data", None) or {}
    principal = getattr(auth.user, "principal_id", None)
    alias = effective_gateway_alias(model)
    if (
        auth.trusted_upstream
        or auth.gateway_subject is not None
        or auth.auth_method is not None
        or not isinstance(context, dict)
        or {"flow_execution_id", "zdr_route", "flow_id"}.intersection(context)
        or not (auth.user.id or principal)
        or not auth.account_id
        or model.account_id != auth.account_id
        or not model.id
        or not model.model_identifier
        or model.provider_name != "openai-codex"
        or model.api_endpoint != "https://chatgpt.com/backend-api/codex"
        or model.runner_id is not None
        or model.endpoint_type != "direct"
        or model.credential_type != OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
        or not model.credentials_secret_id
        or model.credentials_version is None
        or not alias
    ):
        raise denied()
    facts = {
        "alias": alias,
        "provider": model.provider_name,
        "model": model.model_identifier,
        "endpoint": model.api_endpoint + "/responses",
        "credential_reference": credential_reference(model.credentials_secret_id),
        "store": False,
        "tools": False,
        "fallback": False,
        "gateway_content_previews": False,
        "automatic_summaries": False,
        "operator_notes": False,
        "zdr_verified": False,
    }
    identity = [
        auth.account_id,
        auth.user.id,
        principal,
        auth.api_key_id,
        getattr(auth.oauth_access_token, "id", None),
        model.id,
        model.credentials_secret_id,
        model.credentials_version,
        facts,
    ]
    digest = hashlib.sha256(
        json.dumps(identity, default=str, sort_keys=True).encode()
    ).hexdigest()
    if pin is not None and not hmac.compare_digest(digest, pin):
        raise denied()
    return {**facts, "pin": digest}


class _RejectRedirect(request.HTTPRedirectHandler):
    """Keep redirects from moving a review off its pinned endpoint."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        raise denied()


def dispatch(req: request.Request) -> Any:
    """Dispatch only to the pinned HTTPS origin without environment proxies."""
    return request.build_opener(request.ProxyHandler({}), _RejectRedirect()).open(
        req, timeout=600
    )
