"""The operator's switches that decide whether a feature works on this server.

A capability names its switch by id in ``catalog/capabilities.yaml``. Each
entry here reads the state from the same place as the feature itself, so the
Preloop agent and the feature never disagree. Something that is built and
switched off is never called missing.

The state is the one of the process that asks. A deployment that gives its
workers other settings than its API is described by its API.
"""

import re
from collections.abc import Callable, Mapping
from typing import NamedTuple

from preloop.config import settings
from preloop.services.instance_service import is_hosted_instance

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


class Switch(NamedTuple):
    """One setting of the server and how to read it."""

    setting: str
    on: Callable[[], bool]
    #: The value that turns the feature on.
    value: str = "true"
    #: What is off, where that is less than the feature that names the switch.
    what: str | None = None


def _classifier() -> bool:
    from preloop.services.classifier_detector import classifier_detector_enabled

    return classifier_detector_enabled()


def _policies_console() -> bool:
    from preloop.api.endpoints.features import policies_console_enabled

    return policies_console_enabled()


def _bitbucket_dc() -> bool:
    from preloop.utils.bitbucket_dc import bitbucket_dc_enabled

    return bitbucket_dc_enabled()


def _agent_deployment() -> bool:
    from preloop.services.agent_deployment import deployment_capabilities

    return any(deployment_capabilities().values())


def _passkeys() -> bool:
    from preloop.api.auth.webauthn_router import passkeys_enabled

    return passkeys_enabled()


def _authenticator() -> bool:
    from preloop.services import mfa

    return mfa.enabled()


def _precheck() -> bool:
    from preloop.services.flow_precheck import precheck_enabled

    return precheck_enabled()


def _roles() -> bool:
    from preloop.utils.permissions import _rbac_checks_enabled

    return _rbac_checks_enabled()


SWITCHES: Mapping[str, Switch] = {
    "classifier_detector": Switch("PRELOOP_CLASSIFIER_DETECTOR", _classifier),
    "policies_console": Switch(
        "PRELOOP_POLICIES_CONSOLE", _policies_console, what="The Rules page"
    ),
    "bitbucket_dc": Switch("PRELOOP_BITBUCKET_DC_ENABLED", _bitbucket_dc),
    "ticket_readiness": Switch(
        "TICKET_READINESS_ENABLED", lambda: settings.ticket_readiness_enabled
    ),
    "desktop_views": Switch(
        "PRELOOP_DESKTOP_VIEWS_ENABLED", lambda: settings.desktop_views_enabled
    ),
    "agent_deployment": Switch("PRELOOP_AGENT_DEPLOYMENT_ENABLED", _agent_deployment),
    "passkeys": Switch("PASSKEYS_ENABLED", _passkeys),
    "authenticator": Switch("MFA_TOTP_ENABLED", _authenticator),
    "otlp": Switch("OTLP_ENABLED", lambda: settings.otlp.enabled),
    "webhook_delivery": Switch(
        "WEBHOOK_DELIVERY_ENABLED", lambda: settings.webhook_delivery_enabled
    ),
    "session_search": Switch(
        "SESSION_SEARCH_INDEX_ENABLED", lambda: settings.session_search_index_enabled
    ),
    "session_embedding": Switch(
        "SESSION_EMBEDDING_ENABLED", lambda: settings.session_embedding_enabled
    ),
    "content_capture": Switch(
        "MODEL_GATEWAY_CAPTURE_CONTENT", lambda: settings.model_gateway_capture_content
    ),
    "retention_purge": Switch(
        "RETENTION_PURGE_ENABLED", lambda: settings.retention_purge_enabled
    ),
    "audit_chain": Switch("AUDIT_CHAIN_ENABLED", lambda: settings.audit_chain_enabled),
    "flow_precheck": Switch("PRELOOP_FLOW_PRECHECK_ENABLED", _precheck),
    "copilot_usage": Switch(
        "COPILOT_USAGE_SYNC_ENABLED", lambda: settings.copilot_usage_sync_enabled
    ),
    "anthropic_usage": Switch(
        "ANTHROPIC_USAGE_SYNC_ENABLED", lambda: settings.anthropic_usage_sync_enabled
    ),
    "model_catalog_sync": Switch(
        "MODEL_CATALOG_SYNC_SCHEDULED_ENABLED",
        lambda: settings.model_catalog_sync_scheduled_enabled,
    ),
    "vault": Switch("VAULT_KV_V2_ENABLED", lambda: settings.vault_kv_v2.enabled),
    "roles": Switch("DISABLE_RBAC", _roles, value="false"),
}


def states() -> dict[str, bool]:
    """Read every switch now."""
    return {key: switch.on() for key, switch in SWITCHES.items()}


def off(title: str, key: str) -> str:
    """Say that a feature exists and is off here, and who can change that.

    A setting is named only where the reader's own organisation runs the
    server. On Preloop Cloud nobody who reads it could change it.

    Args:
        title: The feature, as the catalogue names it.
        key: The id of its switch.

    Returns:
        One or two sentences for a person.
    """
    switch = SWITCHES[key]
    what = switch.what or f"“{title}”"
    if is_hosted_instance():
        return f"{what} is part of Preloop but not available on this server."
    return (
        f"{what} is part of Preloop and switched off on this server. The "
        f"operator can turn it on with {switch.setting}={switch.value}."
    )


_NAMES = re.compile(
    "|".join(
        rf"\b{re.escape(name)}\b"
        for switch in SWITCHES.values()
        for name in (switch.setting, switch.setting.replace("_", ""))
    ),
    re.IGNORECASE,
)


def named(text: str) -> list[str]:
    """Return the settings a text names that turn a feature on."""
    return _NAMES.findall(text)


def excerpt(text: str, switches: Mapping[str, bool]) -> str:
    """Leave out of documentation what names a setting nobody has to change.

    A setting is worth reading only while it keeps something off and the
    reader's own organisation runs the server.
    """
    hosted = is_hosted_instance()

    def idle(sentence: str) -> bool:
        return any(
            (hosted or switches.get(key) is not False)
            and any(
                name in sentence
                for name in (switch.setting, switch.setting.replace("_", ""))
            )
            for key, switch in SWITCHES.items()
        )

    return " ".join(part for part in _SENTENCE.split(text) if not idle(part))
