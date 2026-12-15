"""Bind a native review to one approved gateway route for its lifetime."""

from __future__ import annotations

from typing import Any

from preloop.models.crud import crud_ai_model
from preloop.models.models.flow_execution import (
    MATRIX_OVERRIDES_KEY,
    ROUTING_RECORD_KEY,
    SUMMARY_SNAPSHOT,
)
from preloop.services.model_runtime_resolver import (
    DEFAULT_GATEWAY_PROVIDER,
    DEFAULT_GATEWAY_TRANSPORT_MODE,
    default_model_gateway_url,
)
from sqlalchemy.orm import Session


SUMMARY_OPT_OUT = "disable_session_summaries"


def summaries_disabled(details: Any) -> bool:
    """Return the controller's decision at admission, including retries."""
    return isinstance(details, dict) and details.get(SUMMARY_SNAPSHOT) is True


def _config(flow: Any) -> dict[str, Any]:
    config = getattr(flow, "agent_config", None)
    if not isinstance(config, dict):
        return {}
    inner = config.get("agent_config")
    if isinstance(inner, dict) and ("require_zdr" in inner or "zdr_route" in inner):
        raise ValueError("Set require_zdr on the outer agent_config.")
    if isinstance(inner, dict) and SUMMARY_OPT_OUT in inner:
        raise ValueError("Set disable_session_summaries on the outer agent_config.")
    if SUMMARY_OPT_OUT in config and type(config[SUMMARY_OPT_OUT]) is not bool:
        raise ValueError("agent_config.disable_session_summaries must be a boolean.")
    if "require_zdr" in config and type(config["require_zdr"]) is not bool:
        raise ValueError("agent_config.require_zdr must be a boolean.")
    return config


def _validate_hosted(config: dict[str, Any], agent: Any, pool: Any) -> None:
    if agent != "codex" or config.get("native_result") is not True or pool != "server":
        raise ValueError(
            "Strict review privacy requires hosted Codex, native_result=true and runner_pool=server."
        )
    if config.get("execution_path", "ephemeral") != "ephemeral" or any(
        config.get(key)
        for key in (
            "agent_config",
            "target_agent_id",
            "host_exec_profile",
            "runner",
            "runner_id",
            "harness",
            "harness_fallback",
            "fallback_model_identifier",
            "model_routing",
            "model_by_label",
            "docker_image",
            "image",
        )
    ):
        raise ValueError(
            "Strict review privacy requires a single hosted route without model, runner or harness overrides."
        )
    retry = config.get("retry_on_no_progress")
    if retry and (not isinstance(retry, dict) or retry.get("enabled") is not False):
        raise ValueError("Disable model escalation for strict review privacy.")


def _fingerprint(model: Any, account_id: Any) -> str:
    from preloop.services.review_privacy import strict_route_fingerprint

    if model is None:
        raise ValueError(
            "Select an account-owned OpenRouter model for strict review privacy."
        )
    return strict_route_fingerprint(model, account_id)


def approve_review_route(
    db: Session, update: Any, account_id: Any, existing: Any = None
) -> None:
    """Stamp the server-computed fingerprint and preserve it across partial edits."""
    previous = _config(existing)
    config = dict(previous if update.agent_config is None else _config(update))
    if previous.get(SUMMARY_OPT_OUT) and SUMMARY_OPT_OUT not in config:
        config[SUMMARY_OPT_OUT] = True
    if previous.get("require_zdr") and "require_zdr" not in config:
        config["require_zdr"] = True
    supplied = "zdr_route" in config or "approve_zdr_route" in config
    approval = config.pop("approve_zdr_route", False)
    config.pop("zdr_route", None)
    if not config.get("require_zdr"):
        if (
            supplied
            or previous.get("require_zdr")
            or (
                previous.get(SUMMARY_OPT_OUT)
                and "agent_config" in update.model_fields_set
            )
        ):
            update.agent_config = config
        return

    def effective(field: str) -> Any:
        if existing is None or field in update.model_fields_set:
            return getattr(update, field)
        return getattr(existing, field)

    _validate_hosted(config, effective("agent_type"), effective("runner_pool"))
    model_id = effective("ai_model_id")
    model = crud_ai_model.get(db, id=str(model_id)) if model_id else None
    route = _fingerprint(model, account_id)
    if (
        previous.get("require_zdr")
        and approval is not True
        and (
            str(existing.ai_model_id) != str(model_id)
            or previous.get("zdr_route") != route
        )
    ):
        raise ValueError(
            "The approved route changed. Review the model and explicitly approve the updated route."
        )
    config["zdr_route"] = route
    if "agent_config" in update.model_fields_set or config != previous:
        update.agent_config = config


def execution_zdr_route(details: Any) -> str | None:
    """Read only the controller-owned routing record."""
    record = details.get(ROUTING_RECORD_KEY) if isinstance(details, dict) else None
    if not isinstance(record, dict) or "zdr_route" not in record:
        return None
    route = record["zdr_route"]
    if not isinstance(route, str) or not route:
        raise ValueError("Invalid execution privacy route.")
    return route


def check_review_route(
    flow: Any, details: dict[str, Any], model: Any, *, admitting: bool = False
) -> str | None:
    """Prevent re-routing a queued review, retry, or continuation after edits."""
    config = _config(flow)
    pinned = execution_zdr_route(details)
    if not pinned and not config.get("require_zdr") and "zdr_route" not in config:
        return None
    _validate_hosted(config, flow.agent_type, flow.runner_pool)
    record = details.get(ROUTING_RECORD_KEY) or {}
    payload = details.get("payload")
    if (
        not config.get("require_zdr")
        or not config.get("zdr_route")
        or (not admitting and not pinned)
        or (pinned and pinned != config["zdr_route"])
        or MATRIX_OVERRIDES_KEY in details
        or details.get("_runner")
        or (isinstance(payload, dict) and payload.get("_runner"))
        or record.get("agent_type") != "codex"
        or record.get("source") not in {"default", "pinned", "retry"}
        or str(record.get("ai_model_id")) != str(flow.ai_model_id)
        or model is None
        or str(model.id) != str(flow.ai_model_id)
        or _fingerprint(model, flow.account_id) != config["zdr_route"]
    ):
        raise ValueError(
            "Strict review privacy route changed or is unavailable. Review blocked."
        )
    return str(config["zdr_route"])


def pin_review_route(
    db: Session, flow: Any, details: dict[str, Any], source: Any
) -> None:
    """Carry the approved fingerprint through admission and source-linked retries."""
    original = getattr(source, "trigger_event_details", None)
    prior = execution_zdr_route(original)
    config = _config(flow)
    if config.get(SUMMARY_OPT_OUT) or summaries_disabled(original):
        details[SUMMARY_SNAPSHOT] = True
    if not prior and not config.get("require_zdr") and "zdr_route" not in config:
        return
    if prior and prior != config.get("zdr_route"):
        raise ValueError("The original review requires its approved privacy route.")
    model = (
        crud_ai_model.get(db, id=str(flow.ai_model_id)) if flow.ai_model_id else None
    )
    route = check_review_route(flow, details, model, admitting=True)
    details[ROUTING_RECORD_KEY]["zdr_route"] = route


def validate_gateway_context(context: dict[str, Any]) -> None:
    """Refuse direct credentials or an incomplete runtime token before launch."""
    if (
        context.get("agent_type") != "codex"
        or (context.get("agent_config") or {}).get("native_result") is not True
        or context.get("model_gateway_enabled") is not True
        or context.get("model_gateway_provider") != DEFAULT_GATEWAY_PROVIDER
        or context.get("model_transport_mode") != DEFAULT_GATEWAY_TRANSPORT_MODE
        or not context.get("model_gateway_model_alias")
        or context.get("model_gateway_url") != default_model_gateway_url()
        or not context.get("model_gateway_token")
        or context.get("model_gateway_token") != context.get("account_api_token")
        or context.get("model_api_key")
        or context.get("model_auth_payload")
    ):
        raise ValueError(
            "Strict review privacy requires a scoped Preloop gateway token."
        )
