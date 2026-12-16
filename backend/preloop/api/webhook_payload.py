"""Parsing the body of a webhook-triggered flow delivery."""

import json
from typing import Any

from fastapi import HTTPException


def parse_webhook_payload(body: bytes) -> Any:
    """Return the JSON payload of a webhook delivery.

    An empty body is an empty payload. A body that is not valid JSON is refused with
    400, so a garbled delivery is reported to its sender instead of starting a flow
    run with no payload.
    """
    if not body.strip():
        return {}
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        # RecursionError is a RuntimeError, not a ValueError. Deeply nested
        # JSON (for example b"[" * 2000 + b"]" * 2000) raises it from
        # json.loads and would otherwise become a 500.
        raise HTTPException(status_code=400, detail="Webhook body is not valid JSON")
