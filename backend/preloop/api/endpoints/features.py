"""System features and plugin detection endpoints."""

import os
from typing import Any, Dict

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from preloop.api.auth.bootstrap import (
    registration_state,
    reset_users_exist_cache,
)
from preloop.models.db.session import get_db_session
from preloop.models import models
from preloop.models.crud import crud_account_sso_connection
from preloop.api.auth import get_current_active_user
from preloop.services.configuration_gating import configuration_capabilities
from preloop.plugins.base import get_plugin_manager
from preloop.config import PRODUCT_VERSION, SERVER_VERSION
from preloop.services.instance_service import instance_edition

__all__ = [
    "router",
    "get_features",
    "reset_users_exist_cache",
    "policies_console_enabled",
]

router = APIRouter()


def policies_console_enabled() -> bool:
    """Whether the Policies console page is exposed (default on).

    Operators can hide it with ``PRELOOP_POLICIES_CONSOLE=false``.
    Instance admins see the
    page regardless: that check lives in the console, not here.

    Returns:
        True unless the environment disables the page.
    """
    return os.getenv("PRELOOP_POLICIES_CONSOLE", "true").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


@router.get("/features")
def get_features(db: Session = Depends(get_db_session)) -> Dict[str, Any]:
    """Get enabled features and plugins.

    Returns information about which plugins are installed and what features
    are available in the system. This allows the frontend to dynamically
    show/hide UI sections based on backend capabilities.

    Returns:
        Dictionary with:
        - edition: Runtime edition (oss, cloud, enterprise)
        - server_version: Running backend version
        - product_version: Installed product release, for display
        - plugins: List of enabled plugin metadata
        - features: Dict of feature flags (e.g., rbac, user_management, registration, etc.)
    """
    plugin_manager = get_plugin_manager()
    result = plugin_manager.get_enabled_features()
    # Edition is a runtime deployment property. Static plugin declarations
    # cannot relabel Cloud as Enterprise, or depend on plugin iteration order.
    from preloop.services.mcp_code_gateway import available

    result["features"]["mcp_code_mode"] = available()
    result["edition"] = instance_edition()
    result["server_version"] = SERVER_VERSION
    result["product_version"] = PRODUCT_VERSION

    # Installed plugins may declare OAuth support before the operator configures
    # an Atlassian app. The console uses these flags to show the consent buttons.
    for flag, env_prefix in (
        ("bitbucket_cloud_oauth", "BITBUCKET_OAUTH"),
        ("jira_cloud_oauth", "ATLASSIAN_OAUTH"),
    ):
        if flag in result["features"] and not all(
            os.getenv(f"{env_prefix}_{field}", "").strip()
            for field in ("CLIENT_ID", "CLIENT_SECRET")
        ):
            result["features"][flag] = False

    # Registration state comes from the SAME computed rule /register
    # enforces (preloop.api.auth.bootstrap): an unclaimed instance (zero
    # users + bootstrap token configured) keeps the signup form reachable —
    # with the setup link — regardless of REGISTRATION_ENABLED.
    state = registration_state(db)
    result["features"]["registration"] = state.registration_open

    # First-account context for the signup form: when no user exists yet the
    # console explains that the account being created becomes the admin
    # account. Cached process-wide once the first user exists (never flips
    # back).
    result["features"]["first_account_pending"] = state.first_account_pending

    # True while the instance is unclaimed (zero users + bootstrap token
    # configured): the signup form must ask for the setup link.
    result["features"]["registration_bootstrap_pending"] = state.bootstrap_pending

    # Session optimization ships in the open-source core (0.12.0): the
    # capability is always present, so the console must always show it.
    # Deployments that meter hosted-model analysis gate at request time via
    # the optimization_gating authorizer (402), never by hiding the UI.
    # setdefault so a plugin that already set the flag keeps its value.
    result["features"].setdefault("session_optimization", True)
    result["features"].setdefault("chat_connections", True)
    result["features"].setdefault("policy_simulation", True)

    # Policies console is available by default. Operators may hide the page;
    # backend policy APIs retain their permission checks. Instance
    # admins bypass the flag in the console shell.
    result["features"].setdefault("policies_console", policies_console_enabled())

    from preloop.utils.bitbucket_dc import bitbucket_dc_enabled
    from preloop.utils.email import email_is_configured

    from preloop.config import settings

    from preloop.services.builtin_conversation import instance_enabled

    result["features"]["preloop_agent"] = instance_enabled()
    result["features"]["registration_altcha"] = (
        settings.registration_altcha_enabled
        and state.registration_open
        and not state.bootstrap_pending
    )
    result["features"]["ticket_readiness"] = settings.ticket_readiness_enabled
    result["features"]["bitbucket_dc"] = bitbucket_dc_enabled()
    # Whether invitations can be emailed. Only the fact, never the host.
    result["features"]["email_delivery"] = email_is_configured()
    # Live desktop views (DESKTOP_VIEWS_ENABLED). The console asks for online
    # desktops on session and agent pages only when this is on; asking a
    # server with it off answered 404 on every visit.
    result["features"]["desktop_views"] = settings.desktop_views_enabled

    # Account capabilities (multiple accounts per person, parent and
    # subaccount trees, tag based access rules) are provided by an extension
    # plugin. The console and CLI gate their views and commands on these
    # flags, so they default to off; setdefault keeps a plugin's value.
    for capability in ("multi_account", "account_hierarchy", "abac_rules"):
        result["features"].setdefault(capability, False)
    # Provider inference-hook setup is served by a commercial plugin; the
    # console shows its settings page only when the plugin turns this on.
    result["features"].setdefault("anthropic_inference_hooks", False)
    # The live activity board (#1889) is served by an extension plugin; the
    # open-source edition reports it off explicitly.
    result["features"].setdefault("live_activity", False)

    # The email-first sign-in step is offered only when single sign-on is
    # actually configured: the plugin is on AND an enabled connection with a
    # verified domain exists. The plugin flag alone would send every user
    # through an email step that can never find a provider.
    result["features"]["sso_login"] = bool(
        result["features"].get("enterprise_sso") is True
        and crud_account_sso_connection.login_configured(db)
    )

    # Passkey (WebAuthn) support: PASSKEYS_ENABLED env, default true. The
    # login page uses this to decide whether to render "Sign in with passkey".
    # Import guarded so a missing/broken webauthn dependency degrades to
    # "passkeys: false" instead of breaking the whole features endpoint.
    try:
        from preloop.api.auth.webauthn_router import passkeys_enabled

        result["features"]["passkeys"] = passkeys_enabled()
    except Exception:
        result["features"]["passkeys"] = False

    from preloop.services.mfa import enabled as mfa_enabled

    result["features"]["mfa_totp"] = mfa_enabled()
    return result


@router.get("/configuration-capabilities")
def get_configuration_capabilities(
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, bool]:
    """Account-aware configuration choices, separate from installed plugin flags."""
    return configuration_capabilities(db, str(current_user.account_id))
