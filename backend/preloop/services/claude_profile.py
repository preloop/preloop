"""Anthropic OAuth profile lookup shared by the gateway and stored logins."""

from dataclasses import dataclass
from typing import Any

import httpx

from preloop.services.model_gateway_errors import ModelGatewayAPIError

#: Anthropic's OAuth profile endpoint (what Claude Code calls for ``/status``).
PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
OAUTH_BETA = "oauth-2025-04-20"

PROFILE_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class SeatProfile:
    """Who a seat token belongs to, per Anthropic's profile endpoint.

    Attributes:
        account_uuid: The Claude account UUID (stable per person).
        email: The account email, lowercased; may be empty.
        organization_uuid: The Claude organization UUID, lowercased.
        plan_label: A recognized provider display name when present.
    """

    account_uuid: str
    email: str
    organization_uuid: str
    plan_label: str | None = None


#: Plan names for the observed ``organization.organization_type`` values. A Team
#: or Enterprise profile carries no ``plan_display_name``; the type names the
#: plan instead.
ORGANIZATION_PLANS = {
    "claude_team": "Team",
    "claude_enterprise": "Enterprise",
    "claude_max": "Max",
    "claude_pro": "Pro",
}

#: Display names the profile has been observed to report directly.
DISPLAY_PLANS = frozenset({"Ultra"})


class SeatTokenRejectedError(Exception):
    """Anthropic did not accept the seat token, or it named no organization."""


def _plan_label(account: dict[str, Any], organization: dict[str, Any]) -> str | None:
    """Name the plan from the profile's organization, then its account flags.

    Args:
        account: The profile's ``account`` object.
        organization: The profile's ``organization`` object.

    Returns:
        A known plan name, or None when the profile names no plan we recognize.
    """
    display = organization.get("plan_display_name")
    if isinstance(display, str) and display in DISPLAY_PLANS:
        return display
    plan = ORGANIZATION_PLANS.get(str(organization.get("organization_type") or ""))
    if plan:
        return plan
    if account.get("has_claude_max") is True:
        return "Max"
    if account.get("has_claude_pro") is True:
        return "Pro"
    return None


def parse_profile(payload: Any) -> SeatProfile:
    """Extract the seat identity from a profile response body.

    Args:
        payload: Decoded JSON body of ``GET /api/oauth/profile``.

    Returns:
        The parsed profile.

    Raises:
        SeatTokenRejectedError: The body names no account or organization.
    """
    if not isinstance(payload, dict):
        raise SeatTokenRejectedError("profile_malformed")
    account = payload.get("account")
    organization = payload.get("organization")
    if not isinstance(account, dict) or not isinstance(organization, dict):
        raise SeatTokenRejectedError("no_organization")
    account_uuid = account.get("uuid")
    org_uuid = organization.get("uuid")
    if not isinstance(account_uuid, str) or not account_uuid:
        raise SeatTokenRejectedError("profile_malformed")
    if not isinstance(org_uuid, str) or not org_uuid:
        raise SeatTokenRejectedError("no_organization")
    email = account.get("email") or account.get("email_address") or ""
    return SeatProfile(
        account_uuid=account_uuid,
        email=email.strip().lower() if isinstance(email, str) else "",
        organization_uuid=org_uuid.strip().lower(),
        plan_label=_plan_label(account, organization),
    )


def fetch_profile(token: str) -> SeatProfile:
    """Ask Anthropic who ``token`` belongs to.

    Args:
        token: The seat token.

    Returns:
        The seat's profile.

    Raises:
        SeatTokenRejectedError: Anthropic answered 401 or 403.
        ModelGatewayAPIError: 503 when Anthropic could not be asked.
    """
    try:
        response = httpx.get(
            PROFILE_URL,
            headers={
                "authorization": f"Bearer {token}",
                "anthropic-beta": OAUTH_BETA,
                "accept": "application/json",
            },
            timeout=PROFILE_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise _unavailable() from exc
    if response.status_code in (401, 403):
        raise SeatTokenRejectedError("token_rejected_upstream")
    if response.status_code >= 400:
        raise _unavailable()
    try:
        body = response.json()
    except ValueError as exc:
        raise _unavailable() from exc
    return parse_profile(body)


def _unavailable() -> ModelGatewayAPIError:
    return ModelGatewayAPIError(
        provider="anthropic",
        status_code=503,
        message="Could not verify the Claude seat with Anthropic; retry shortly",
        origin="gateway",
    )
