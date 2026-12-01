"""Public representations of write-only Slack webhook destinations."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit


MASKED_WEBHOOK = "••••••••"


def public_webhook_url(value: str) -> str:
    """Hide the credential in Slack's commercial and government webhook URLs."""
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return value
    return (
        MASKED_WEBHOOK if host in {"hooks.slack.com", "hooks.slack-gov.com"} else value
    )


def workflow_urls(
    config: dict[str, Any] | None,
    *,
    channels: bool = False,
    stored: dict[str, Any] | None = None,
    writing: bool = False,
) -> dict[str, Any] | None:
    """Mask URL fields for reads or retain the same workflow's URL on update."""
    if config is None:
        return None
    result = dict(config)
    for key, value in config.items():
        previous = (stored or {}).get(key)
        if channels and isinstance(value, dict):
            result[key] = workflow_urls(value, stored=previous, writing=writing)
        elif key in {"url", "webhook_url"} and isinstance(value, str):
            if not writing:
                result[key] = public_webhook_url(value)
            elif value == MASKED_WEBHOOK:
                if (
                    not isinstance(previous, str)
                    or public_webhook_url(previous) != MASKED_WEBHOOK
                ):
                    raise ValueError("Enter the Slack webhook URL for this workflow")
                result[key] = previous
    return result
