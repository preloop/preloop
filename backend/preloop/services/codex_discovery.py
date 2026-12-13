"""Client for the ChatGPT subscription's Codex model catalog."""

import json
import logging
from typing import Any

import httpx

from preloop.services.model_gateway_errors import ModelGatewayAPIError

logger = logging.getLogger(__name__)

_CODEX_MODELS_URL = "https://chatgpt.com/backend-api/codex/models"
_MAX_CATALOG_BYTES = 2 * 1024 * 1024


def fetch_codex_catalog(
    client_version: str, access_token: str, account_id: str
) -> list[dict[str, Any]]:
    """Load model metadata for exactly one subscription and Codex version.

    A failed lookup is distinguishable from an empty authorized catalog so a
    client can keep a previously successful catalog during transient failures.
    """
    try:
        with httpx.stream(
            "GET",
            _CODEX_MODELS_URL,
            params={"client_version": client_version},
            headers={
                "Authorization": f"Bearer {access_token}",
                "chatgpt-account-id": account_id,
                "originator": "codex_cli_rs",
                "User-Agent": f"codex_cli_rs/{client_version}",
            },
            timeout=3.0,
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > _MAX_CATALOG_BYTES:
                    raise ValueError("Codex catalog exceeded response size limit")
                body.extend(chunk)
        payload = json.loads(body)
        entries = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(entries, list) or not all(
            isinstance(entry, dict) for entry in entries
        ):
            raise ValueError("Invalid Codex catalog")
        return entries
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Codex catalog lookup failed (%s)", type(exc).__name__)
        raise ModelGatewayAPIError(
            provider="openai",
            status_code=502,
            message="The upstream Codex model catalog is temporarily unavailable",
            code="codex_catalog_unavailable",
        ) from exc
