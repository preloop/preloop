"""Optional billing policy hook, retaining the environment fallback for core."""

from datetime import datetime, timezone
import logging
from typing import Any, Optional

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


def hosted_refusals_since(account_id: Any) -> Optional[datetime]:
    """The instant from which this account's built-in model use is counted.

    A cap that refuses must count from the day refusals began, not from
    whatever the account used while nothing was refused. The billing plugin
    publishes that day as the ``hosted_refusals_since`` service. Without the
    plugin, when it names no day, or when it fails, nothing is known and the
    caller counts as it did before.

    Args:
        account_id: The account that makes the call.

    Returns:
        The first counted instant, timezone-aware, or None when no day is set.
    """
    resolver = get_plugin_manager().get_service("hosted_refusals_since")
    if not callable(resolver):
        return None
    try:
        since = resolver(account_id)
    except Exception:
        # No exception text: it could contain connection details.
        logger.warning("Hosted refusal start unavailable; counting as before")
        return None
    if not isinstance(since, datetime):
        return None
    return since if since.tzinfo else since.replace(tzinfo=timezone.utc)
