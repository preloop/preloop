"""Connection checks shared by the agent directory and routed advisories."""

from datetime import datetime
from typing import Optional

from preloop.models.crud.managed_agent_enrollment import (
    CLOSED_PENDING_ENROLLMENT_STATUSES,
    ENROLLMENT_STATUS_PENDING_LOCAL_CONFIG,
)


def _enrollment_section(enrollment: dict, key: str) -> dict:
    """Return a dict section from an enrollment payload, or an empty dict."""
    value = enrollment.get(key)
    return value if isinstance(value, dict) else {}


def _servers_dict_contains_preloop(servers: object) -> bool:
    """Return True when a servers map includes the Preloop MCP entry."""
    return isinstance(servers, dict) and "preloop" in servers


def _validation_mcp_proxy_configured(validation: dict) -> bool:
    """Return True when validation flags confirm MCP proxy wiring."""
    return bool(
        validation.get("preloop_server_present")
        or validation.get("nested_mcp_servers_ok")
    )


def _managed_config_mcp_proxy_configured(managed_config: dict) -> bool:
    """Return True when managed config includes a Preloop MCP server entry."""
    if _servers_dict_contains_preloop(managed_config.get("servers")):
        return True
    if _servers_dict_contains_preloop(managed_config.get("mcpServers")):
        return True
    if _servers_dict_contains_preloop(managed_config.get("mcp_servers")):
        return True
    mcp = managed_config.get("mcp")
    if isinstance(mcp, dict):
        if _servers_dict_contains_preloop(mcp.get("servers")):
            return True
        if "preloop" in mcp:
            return True
    return False


def _validation_gateway_configured(validation: dict) -> bool:
    """Return True when validation flags confirm gateway routing."""
    return bool(
        validation.get("gateway_provider_ok") and validation.get("gateway_base_url_ok")
    )


def _hermes_managed_gateway_configured(managed_config: dict) -> bool:
    """Return True for Hermes-style managed model gateway config."""
    model = managed_config.get("model")
    if not isinstance(model, dict):
        return False
    base_url = model.get("base_url")
    return (
        model.get("provider") == "custom"
        and isinstance(base_url, str)
        and "/openai/v1" in base_url
        and (
            isinstance(model.get("api_key"), str)
            or isinstance(model.get("apiKey"), str)
        )
        and (
            isinstance(model.get("default"), str) or isinstance(model.get("model"), str)
        )
    )


def _openclaw_managed_gateway_configured(managed_config: dict) -> bool:
    """Return True for OpenClaw-style Anthropic gateway env wiring."""
    env = managed_config.get("env")
    return (
        isinstance(env, dict)
        and isinstance(env.get("ANTHROPIC_BASE_URL"), str)
        and isinstance(env.get("ANTHROPIC_MODEL"), str)
    )


def _generic_managed_gateway_configured(managed_config: dict) -> bool:
    """Return True for other adapter managed gateway config shapes."""
    preloop = managed_config.get("preloop")
    if isinstance(preloop, dict):
        model = preloop.get("model")
        if isinstance(model, dict):
            return bool(
                model.get("baseUrl") and model.get("apiKey") and model.get("models")
            )
    models = managed_config.get("models")
    if isinstance(models, dict) and isinstance(models.get("providers"), dict):
        if "preloop" in models["providers"]:
            return True
    if (
        managed_config.get("model_provider") == "preloop"
        and isinstance(managed_config.get("model_providers"), dict)
        and "preloop" in managed_config["model_providers"]
    ):
        return True
    provider = managed_config.get("provider")
    model = managed_config.get("model")
    if (
        isinstance(provider, dict)
        and "preloop" in provider
        and isinstance(model, str)
        and model.startswith("preloop/")
    ):
        return True
    base_url = managed_config.get("baseUrl")
    api_key = managed_config.get("apiKey")
    if isinstance(base_url, str) and isinstance(api_key, str):
        nested_model = managed_config.get("model")
        if isinstance(nested_model, dict) and isinstance(nested_model.get("name"), str):
            return True
        if isinstance(nested_model, str):
            return True
    return False


def _managed_config_gateway_configured(managed_config: dict) -> bool:
    """Return True when managed config routes models through Preloop."""
    return (
        _hermes_managed_gateway_configured(managed_config)
        or _openclaw_managed_gateway_configured(managed_config)
        or _generic_managed_gateway_configured(managed_config)
    )


def _live_validation_disables_gateway(validation: dict) -> bool:
    """Return True when live validation results invalidate gateway onboarding."""
    live_validation_status = str(validation.get("live_validation_status") or "").strip()
    # "throttled" and "upstream_unavailable" are deliberately NOT treated as
    # failed: an upstream 429, or a refusal for billing/quota, proves the
    # credential authenticated at the gateway and the request reached the
    # provider. The wiring works even though the probe was rejected, so the
    # agent must not be downgraded to "mcp_proxy_only" over an empty wallet at
    # the provider.
    live_validation_failed = live_validation_status == "failed"
    live_validation_missing_gateway = (
        live_validation_status == "not_run"
        and isinstance(validation.get("live_validation_skip_reason"), str)
        and "gateway token" in validation["live_validation_skip_reason"].lower()
    )
    explicit_gateway_unavailable = (
        validation.get("gateway_provider_ok") is False
        or validation.get("gateway_base_url_ok") is False
        or validation.get("gateway_token_ok") is False
        or validation.get("model_provider_rewritten") is False
        or validation.get("gateway_model_configured") is False
    )
    return (live_validation_failed or live_validation_missing_gateway) and (
        explicit_gateway_unavailable
        or validation.get("live_validation_attempted") is True
    )


def _managed_agent_onboarding_flags(
    latest_enrollment: Optional[dict],
    *,
    gateway_traffic_verified: bool = False,
    session_source_type: Optional[str] = None,
) -> tuple[bool, bool, str]:
    """Prefer explicit enrollment evidence over organization inventory."""
    if not latest_enrollment:
        # A plugin report establishes inventory, but proves neither route.
        if session_source_type == "claude_org_device":
            return False, False, "organization_managed"
        return False, False, "incomplete"
    enrollment_status = latest_enrollment.get("status")
    if enrollment_status == ENROLLMENT_STATUS_PENDING_LOCAL_CONFIG:
        # Manual mode: the server side exists, the local config is not applied
        # yet, so nothing is routed through Preloop.
        return False, False, "waiting_for_local_config"
    if enrollment_status in CLOSED_PENDING_ENROLLMENT_STATUSES:
        # The planned config of a cancelled or expired setup was never applied.
        return False, False, "incomplete"

    validation = _enrollment_section(latest_enrollment, "validation_result")
    managed_config = _enrollment_section(latest_enrollment, "managed_config")

    mcp_proxy_configured = _validation_mcp_proxy_configured(
        validation
    ) or _managed_config_mcp_proxy_configured(managed_config)
    cli_gateway_configured = _validation_gateway_configured(validation)
    model_gateway_configured = cli_gateway_configured or (
        bool(validation.get("gateway_model_configured"))
        or _managed_config_gateway_configured(managed_config)
    )
    if _live_validation_disables_gateway(validation):
        model_gateway_configured = False
    if gateway_traffic_verified:
        model_gateway_configured = True

    if mcp_proxy_configured and model_gateway_configured:
        return True, True, "fully_onboarded"
    if mcp_proxy_configured:
        return True, False, "mcp_proxy_only"
    if model_gateway_configured:
        return False, True, "gateway_only"
    return False, False, "incomplete"


def onboarding_with_calls(
    flags: tuple[bool, bool, str], routes: set[str] | None
) -> tuple[bool, bool, str]:
    """End an unproven setup once the agent's own key carried a call.

    Args:
        flags: Result of :func:`_managed_agent_onboarding_flags`.
        routes: What the key already reached, from ``recorded_routes``.

    Returns:
        The flags unchanged when setup is proven or nothing was recorded.
    """
    if flags[2] != "incomplete" or not routes:
        return flags
    tools, gateway = "tools" in routes, "models" in routes
    if tools and gateway:
        return True, True, "fully_onboarded"
    return tools, gateway, "mcp_proxy_only" if tools else "gateway_only"


def _managed_agent_live_validation_state(
    latest_enrollment: Optional[dict],
) -> tuple[bool, Optional[bool], str, Optional[datetime]]:
    """Normalize current and legacy live check results and the check time."""
    if not latest_enrollment:
        return False, None, "unsupported", None

    validation = _enrollment_section(latest_enrollment, "validation_result")
    supported = bool(validation.get("live_validation_supported"))
    status = str(validation.get("live_validation_status") or "").strip()
    if not supported:
        return (
            False,
            None,
            status or "unsupported",
            latest_enrollment.get("last_validated_at"),
        )

    passed = validation.get("live_validation_passed")
    normalized_passed = passed if isinstance(passed, bool) else None
    if not status:
        if normalized_passed is True:
            status = "passed"
        elif normalized_passed is False:
            status = "failed"
        else:
            status = "not_run"
    return True, normalized_passed, status, latest_enrollment.get("last_validated_at")
