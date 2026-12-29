"""Public representations of write-only Slack webhook destinations."""

from __future__ import annotations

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


def public_route_webhook_url(value: str) -> str:
    """Name only the host an approval route posts to.

    The route itself never returns the address, so the endpoint list that
    mirrors it does not either.
    """
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        return MASKED_WEBHOOK
    if not host or public_webhook_url(value) == MASKED_WEBHOOK:
        return MASKED_WEBHOOK
    host = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}/{MASKED_WEBHOOK}"
