"""Optional billing policy hook, retaining the environment fallback for core."""

import logging
from typing import Any

from preloop.config import settings
from preloop.plugins import get_plugin_manager


logger = logging.getLogger(__name__)


def entitlements_enforced(account_id: Any) -> bool:
    """Ask billing for the account decision when installed; env off is absolute."""
    if not settings.billing_enforce_entitlements:
        return False
    resolver = get_plugin_manager().get_service("entitlement_enforcement")
    if not callable(resolver):
        return True
    try:
        return bool(resolver(account_id))
    except Exception:
        # Retain the pre-plugin policy when an optional extension fails. Do
        # not log exception text, which could contain connection details.
        logger.warning("Entitlement policy unavailable; using environment fallback")
        return bool(settings.billing_enforce_entitlements)


def hosted_refusals_active(account_id: Any) -> bool:
    """Whether calls to built-in models may be refused for this account now.

    The hosted service can meter built-in models for a while before it starts
    refusing them, so that what each account would meet is known first. The
    billing plugin owns that decision and publishes it as the
    ``hosted_refusals`` service. Without the plugin, or when it fails,
    refusals stay on, which is how it was before the service existed.

    Args:
        account_id: The account that makes the call.

    Returns:
        False only when billing says this account is metered but not refused.
    """
    resolver = get_plugin_manager().get_service("hosted_refusals")
    if not callable(resolver):
        return True
    try:
        return bool(resolver(account_id))
    except Exception:
        # No exception text: it could contain connection details.
        logger.warning("Hosted refusal policy unavailable; refusals stay on")
        return True
