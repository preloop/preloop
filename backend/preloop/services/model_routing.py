"""Per-flow ordered model/harness routing from current issue labels.

Policy lives on ``flow.agent_config.model_routing`` (no migration). The
flow's selected ``ai_model_id`` / ``agent_type`` remain the required default.
Assessment predicates are not read in this slice: matching uses only
controller-extracted label names, never webhook-supplied model ids.
"""

from __future__ import annotations

import logging
import re
from copy import deepcopy
from uuid import UUID
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_flow_execution,
)
from preloop.models.models.flow_execution import (
    MATRIX_OVERRIDES_KEY,
    ROUTING_RECORD_KEY,
    SUMMARY_SNAPSHOT,
    resolve_execution_agent_selection,
)
from preloop.models.schemas.flow import (
    ModelByLabelConfig,
    ModelByLabelRule,
    ModelFallbacks,
    ModelRoutingConfig,
    ModelRoutingRule,
)
from preloop.services.model_api_protocol import codex_model_configuration_error
from preloop.services.runner_service import (
    _account_default_runner_pool,
    _explicit_pool,
    _is_server_pool,
    unwrap_agent_config,
)

logger = logging.getLogger(__name__)

AGENT_CONFIG_ROUTING_KEY = "model_routing"

#: The short label-to-model shape (#851). Evaluated after ``model_routing``
#: by the same engine, so an operator who writes both gets one answer.
AGENT_CONFIG_BY_LABEL_KEY = "model_by_label"

#: Prefix for the rule id a desugared label rule reports on the execution.
#: It is not a stored id: ``model_by_label`` entries are keyed by their label.
#: An explicit ``model_routing`` rule may legitimately carry the same id, so
#: a match is attributed by object identity rather than by this string.
BY_LABEL_RULE_PREFIX = "by-label-"

#: ``agent_config.reasoning_effort``: the flow's own effort, used when no
#: label rule sets one. Same values a ``model_by_label`` rule accepts.
AGENT_CONFIG_EFFORT_KEY = "reasoning_effort"
FLOW_REASONING_EFFORTS = ("low", "medium", "high")

# Keys that must never be treated as authorized model/harness overrides when
# they arrive on an untrusted event body (webhook, tracker, or an
# authenticated trigger). Presence of ``_resume`` in JSON is also not a
# trust signal; only a controller-owned function argument may pin selection.
_UNTRUSTED_OVERRIDE_KEYS = (
    SUMMARY_SNAPSHOT,
    MATRIX_OVERRIDES_KEY,
    ROUTING_RECORD_KEY,
    "ai_model_id",
    "assessment",
)

_DEFAULT_REASON = "No routing rule matched; using the flow selected model and harness."


class ModelRoutingError(ValueError):
    """Invalid routing policy or unusable selected model. Fail closed."""


class FlowModelPrincipalError(ModelRoutingError):
    """The selected model cannot authorize this flow's runtime principal."""

    category = "model_config"


class ModelCredentialsRejectedError(ModelRoutingError):
    """A provider confirmed that a customer API key still fails authentication."""

    code = "model_credentials_rejected"

    category = "model_auth"

    def __init__(
        self,
        model_name: str,
        provider_message: str,
        *,
        provider: Optional[str] = None,
        first_rejected_at: Optional[str] = None,
    ) -> None:
        from preloop.services.model_gateway_errors import extract_upstream_error_detail
        from preloop.utils.secret_scrubbing import scrub_secrets

        self.model_name = (scrub_secrets(model_name) or "Model")[:200]
        self.provider = (scrub_secrets(provider or "") or "upstream")[:100]
        self.provider_message = extract_upstream_error_detail(provider_message).message
        self.first_rejected_at = first_rejected_at
        super().__init__(
            f"Provider {self.provider} rejected the API key for model "
            f"'{self.model_name}'. Provider message: {self.provider_message}. "
            "Replace the API key on this model."
        )

    def to_detail(self) -> dict[str, Any]:
        """Return the gateway's upstream error shape with actionable key context."""
        return {
            "code": self.code,
            "model_name": self.model_name,
            "message": str(self),
            "origin": "upstream",
            "provider": self.provider,
            "category": "upstream_auth",
            "upstream_status": 401,
            "provider_message": self.provider_message,
            "first_rejected_at": self.first_rejected_at,
        }


def validate_execution_model_credentials(
    db: Session, flow: models.Flow, details: Dict[str, Any]
) -> None:
    """Probe marked authentication failures before execution creation.

    Billing rejections never prevent a run: owners can add credits at the
    provider. Only a fresh provider authentication rejection refuses admission.
    """
    _, model_id = resolve_execution_agent_selection(
        details, flow_agent_type=flow.agent_type, flow_ai_model_id=flow.ai_model_id
    )
    if model_id is None:
        return
    model = crud_ai_model.get(db, id=str(model_id))
    if model is None or model.account_id is None or model.credential_type != "api_key":
        return
    from preloop.services.model_gateway_budget import is_built_in_hosted_model

    if is_built_in_hosted_model(model):
        return
    secret = model.credentials_secret
    rejection = secret.upstream_auth_rejection if secret is not None else None
    if not isinstance(rejection, dict):
        return
    from preloop.services.model_credential_probe import probe_rejected_model_credentials
    from preloop.utils.secret_scrubbing import scrub_secrets

    result = probe_rejected_model_credentials(db, model=model)
    if result.auth_rejected:
        record = details.get(ROUTING_RECORD_KEY) or {}
        if record.get("fallback_ids"):
            # Never resend the key just rejected by the admission probe.
            record["primary_rejected"] = str(model_id)
            return
        raise ModelCredentialsRejectedError(
            scrub_secrets(model.name) or "Model",
            result.message,
            provider=model.provider_name,
            first_rejected_at=rejection.get("first_rejected_at"),
        )


def model_has_credential_source(model: models.AIModel) -> bool:
    """True when an AI model row has some way to authenticate at run time."""
    if model.credentials_secret_id:
        return True
    meta_data = model.meta_data if isinstance(model.meta_data, dict) else {}
    gateway = meta_data.get("gateway")
    return bool(isinstance(gateway, dict) and gateway.get("enabled"))


def model_usable_for_agent(model: models.AIModel, agent_type: str) -> bool:
    """True when the agent harness can actually reach this model.

    Codex needs Responses: native OpenAI, the gateway, or an explicit
    Responses-capable custom endpoint. Other harnesses take the endpoint
    from the model row as-is, so the credential check suffices.
    """
    if not model_has_credential_source(model):
        return False
    if getattr(model, "model_kind", "llm") != "llm":
        return False
    if (agent_type or "").lower() == "codex":
        provider = (model.provider_name or "").strip().lower()
        if provider in ("openai", ""):
            return True
        meta_data = model.meta_data if isinstance(model.meta_data, dict) else {}
        gateway = meta_data.get("gateway")
        gateway_enabled = isinstance(gateway, dict) and gateway.get("enabled")
        return bool(model.api_endpoint or gateway_enabled) and not (
            codex_model_configuration_error(model)
        )
    return True


def parse_model_routing(agent_config: Any) -> Optional[ModelRoutingConfig]:
    """Parse ``agent_config.model_routing`` or return None when absent.

    Raises:
        ModelRoutingError: If the stored document is present but invalid.
    """
    if not isinstance(agent_config, dict):
        return None
    raw = agent_config.get(AGENT_CONFIG_ROUTING_KEY)
    if raw is None:
        return None
    try:
        config = ModelRoutingConfig.model_validate(raw)
    except ValidationError as exc:
        raise ModelRoutingError(
            f"agent_config.model_routing is invalid: {exc}"
        ) from exc
    return config


def parse_model_by_label(agent_config: Any) -> Optional[ModelByLabelConfig]:
    """Parse ``agent_config.model_by_label`` or return None when absent.

    Raises:
        ModelRoutingError: If the stored document is present but invalid.
    """
    if not isinstance(agent_config, dict):
        return None
    raw = agent_config.get(AGENT_CONFIG_BY_LABEL_KEY)
    if raw is None:
        return None
    try:
        return ModelByLabelConfig.model_validate(raw)
    except ValidationError as exc:
        raise ModelRoutingError(
            f"agent_config.model_by_label is invalid: {exc}"
        ) from exc


def parse_flow_reasoning_effort(agent_config: Any) -> Optional[str]:
    """Parse ``agent_config.reasoning_effort`` or return None when absent.

    Args:
        agent_config: The flow's stored or submitted ``agent_config``.

    Returns:
        ``low``, ``medium`` or ``high``, or None when unset.

    Raises:
        ModelRoutingError: If the value is present but not an accepted effort.
    """
    if not isinstance(agent_config, dict):
        return None
    raw = agent_config.get(AGENT_CONFIG_EFFORT_KEY)
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in FLOW_REASONING_EFFORTS:
        raise ModelRoutingError(
            f"agent_config.reasoning_effort must be one of "
            f"{', '.join(FLOW_REASONING_EFFORTS)}; got {raw!r}"
        )
    return raw


def by_label_rules(
    config: Optional[ModelByLabelConfig], flow: models.Flow
) -> List[tuple[ModelRoutingRule, ModelByLabelRule]]:
    """Desugar ``model_by_label`` entries into ordinary routing rules (#851).

    The short shape says "this label, that model, that effort". It is the
    same decision the ``model_routing`` engine already makes, so it is turned
    into rules and handed to that engine rather than being matched by a
    second implementation that could disagree with it. An entry that omits
    the model or the harness inherits the flow's selection, which is what
    "run the flow's model but think harder" has to mean.

    Args:
        config: Parsed ``model_by_label`` list, or None.
        flow: Flow whose selection fills in what an entry leaves out.

    Returns:
        Pairs of (desugared rule, original entry), in stored order.

    Raises:
        ModelRoutingError: An entry has nothing to run on, because it names
            no model and the flow selected none either.
    """
    if config is None:
        return []
    default_model_id = flow.ai_model_id
    default_type = (getattr(flow, "agent_type", "") or "").strip().lower() or None
    desugared: List[tuple[ModelRoutingRule, ModelByLabelRule]] = []
    for index, entry in enumerate(config.root, start=1):
        model_id = entry.ai_model_id or default_model_id
        if not model_id or not default_type:
            raise ModelRoutingError(
                f"model_by_label rule '{entry.label}' cannot run: it names "
                "no model and the flow has no selected model and harness to "
                "fall back on"
            )
        desugared.append(
            (
                ModelRoutingRule(
                    id=f"{BY_LABEL_RULE_PREFIX}{index}",
                    labels={"any": [entry.label]},
                    ai_model_id=model_id,
                    agent_type=default_type,
                ),
                entry,
            )
        )
    return desugared


def rule_matches_labels(rule: ModelRoutingRule, current_labels: Sequence[str]) -> bool:
    """Return True when ``rule`` matches the current label set (any AND all)."""
    present = {label for label in current_labels if label}
    any_labels = rule.labels.any or []
    all_labels = rule.labels.all or []
    if all_labels and not set(all_labels).issubset(present):
        return False
    if any_labels and not present.intersection(any_labels):
        return False
    if not any_labels and not all_labels:
        return False
    return True


def first_matching_rule(
    rules: Sequence[ModelRoutingRule], current_labels: Sequence[str]
) -> Optional[ModelRoutingRule]:
    """Return the first matching rule, or None when none match."""
    for rule in rules:
        if rule_matches_labels(rule, current_labels):
            return rule
    return None


def _label_name(item: Any) -> Optional[str]:
    """Return a label title from a string or GitHub/GitLab label object."""
    if isinstance(item, str) and item.strip():
        return item
    if isinstance(item, dict):
        name = item.get("name") or item.get("title")
        if isinstance(name, str) and name.strip():
            return name
    return None


def extract_trusted_labels(event_data: Optional[Dict[str, Any]]) -> List[str]:
    """Read one authoritative current-label array, including an empty array.

    Normalized ``payload.labels`` wins over provider snapshots. The singular
    ``label`` is an event delta, not current state, and is never merged in.
    """
    payload = (event_data or {}).get("payload")
    if not isinstance(payload, dict):
        return []
    for source in (
        payload,
        payload.get("issue"),
        payload.get("pull_request"),
        payload.get("object_attributes"),
    ):
        if isinstance(source, dict) and isinstance(source.get("labels"), list):
            return list(
                dict.fromkeys(
                    name for item in source["labels"] if (name := _label_name(item))
                )
            )
    return []


def strip_untrusted_overrides(event_data: Dict[str, Any]) -> Dict[str, Any]:
    """Drop planted model/harness override keys from an event snapshot.

    Mutates and returns ``event_data``. Nested ``payload`` is stripped too so
    a webhook body cannot smuggle ``_matrix`` or ``ai_model_id``.
    """
    for key in _UNTRUSTED_OVERRIDE_KEYS:
        event_data.pop(key, None)
    payload = event_data.get("payload")
    if isinstance(payload, dict):
        for key in _UNTRUSTED_OVERRIDE_KEYS:
            payload.pop(key, None)
    return event_data


def _account_can_use_model(model: Optional[models.AIModel], account_id: Any) -> bool:
    if model is None:
        return False
    if model.account_id is None:
        return True
    if account_id is None:
        return False
    return str(model.account_id) == str(account_id)


def _model_uuid(value: Any) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ModelRoutingError("ai_model_id must be a valid UUID") from exc


def _require_hosted_routing_harness(agent_type: str) -> str:
    """Reject native host CLIs in rules/matrices; they are flow-default runtimes."""
    from preloop.agents.factory import SUPPORTED_AGENT_TYPES
    from preloop.services.host_exec import is_host_exec_agent_type

    harness = (agent_type or "").strip().lower()
    if is_host_exec_agent_type(harness):
        raise ModelRoutingError(
            "Routing rules and eval matrices cannot select agent_type "
            f"'{harness}'; native {harness} is the flow default with a named "
            "host profile on a private runner"
        )
    if harness not in SUPPORTED_AGENT_TYPES:
        raise ModelRoutingError(
            f"agent_type '{agent_type}' is not supported; "
            f"supported types: {sorted(SUPPORTED_AGENT_TYPES)}"
        )
    return harness


def load_usable_model(
    db: Session,
    *,
    ai_model_id: Any,
    agent_type: str,
    account_id: Any,
) -> models.AIModel:
    """Load an account-visible model that the harness can actually use.

    Raises:
        ModelRoutingError: Foreign, missing, or incompatible model.
    """
    harness = _require_hosted_routing_harness(agent_type)
    model = crud_ai_model.get(db, id=_model_uuid(ai_model_id))
    if not _account_can_use_model(model, account_id):
        raise ModelRoutingError(f"ai_model_id '{ai_model_id}' not found")
    assert model is not None
    if not model_usable_for_agent(model, harness):
        raise ModelRoutingError(
            f"ai_model_id '{ai_model_id}' is not usable with agent_type '{harness}'. "
            + (
                (codex_model_configuration_error(model) or "")
                if harness == "codex"
                else ""
            )
        )
    return model


def _require_environment_profile_harness(agent_config: Any, agent_type: str) -> None:
    """Reject a selected harness that cannot run the flow's environment profile."""
    if not isinstance(agent_config, dict) or not agent_config.get(
        "environment_profile"
    ):
        return
    from preloop.services.flow_environment import resolve_profile

    harness = (agent_type or "").strip().lower()
    try:
        resolve_profile(agent_config, agent_type=harness, runner="server")
    except ValueError as exc:
        if str(exc) == "environment_harness_mismatch":
            raise ModelRoutingError(
                "environment_profile "
                f"{agent_config['environment_profile']!r} does not support "
                f"agent_type {harness!r}"
            ) from exc
        raise ModelRoutingError(str(exc)) from exc


def validate_default_selection(
    db: Session, flow: models.Flow, *, agent_type: str, ai_model_id: Any
) -> None:
    """Validate defaults/pinned identity without widening rule or matrix targets.

    A named private host CLI profile uses the runner's local
    credentials and model map. The pool check matches ``resolve_runner_pool`` for the
    flow-level and account-default steps (not the "any online runner" auto
    fallback): ``flow.runner_pool``, then ``account.default_runner_pool``.
    The runtime still owns native capability checks and rejection of
    unsupported resume/publication paths. This forward-compatible boundary has
    no dependency on the optional native-runner implementation.
    """
    from preloop.services.host_exec import is_host_exec_agent_type

    harness = (agent_type or "").strip().lower()
    config = flow.agent_config if isinstance(flow.agent_config, dict) else {}
    from preloop.services.host_exec import (
        host_exec_effective_profile,
        host_exec_harness,
    )

    native_profile = host_exec_harness(harness) and host_exec_effective_profile(
        harness, config
    )
    if not is_host_exec_agent_type(harness) and not native_profile:
        if ai_model_id is not None:
            load_usable_model(
                db,
                ai_model_id=ai_model_id,
                agent_type=harness,
                account_id=flow.account_id,
            )
        return
    config = flow.agent_config if isinstance(flow.agent_config, dict) else {}
    profile = config.get("host_exec_profile")
    pool = _explicit_pool(getattr(flow, "runner_pool", None))
    if pool is None:
        pool = _explicit_pool(_account_default_runner_pool(flow, db))
    from preloop.services.host_exec import host_exec_harness_selector

    if host_exec_harness_selector(harness, config):
        # Harness routing (#1481) picks an eligible runner from the
        # inventory; it needs no profile name and no named pool.
        if _is_server_pool(_explicit_pool(getattr(flow, "runner_pool", None))):
            raise ModelRoutingError("harness routing cannot run on hosted compute")
    elif (
        not isinstance(profile, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", profile.strip()) is None
        or pool is None
        or _is_server_pool(pool)
    ):
        from preloop.services.host_exec import HOST_EXEC_LABELS

        label = HOST_EXEC_LABELS[harness]
        raise ModelRoutingError(
            f"{label} defaults require a named host profile and a private "
            "runner pool (flow.runner_pool or account.default_runner_pool)"
        )
    if ai_model_id is None:
        return
    model = crud_ai_model.get(db, id=_model_uuid(ai_model_id))
    if not _account_can_use_model(model, flow.account_id):
        raise ModelRoutingError(f"ai_model_id '{ai_model_id}' not found")
    if getattr(model, "model_kind", "llm") != "llm":
        raise ModelRoutingError("Private host profile defaults require an LLM model")


def fallback_ids(config: Any) -> list[str]:
    """Read the bounded list from a saved policy, never from trigger input."""
    if not isinstance(config, dict) or "model_fallbacks" not in config:
        return []
    try:
        return [
            str(i)
            for i in ModelFallbacks.model_validate(config["model_fallbacks"]).models
        ]
    except ValidationError as exc:
        raise ModelRoutingError(f"Invalid model_fallbacks: {exc}") from exc


def fallback_compatible(model: models.AIModel) -> bool:
    """Require a language model with an adapter for gateway tool conversations."""
    from preloop.services.litellm_routing import (
        LITELLM_PROXY_PROVIDERS,
        OPENAI_COMPATIBLE_PROVIDERS,
        PROVIDER_PREFIX,
    )
    from preloop.services.model_runtime_resolver import effective_gateway_alias

    provider = (model.provider_name or "").lower().strip()
    return bool(
        effective_gateway_alias(model)
        and model.model_kind == "llm"
        and (
            model.has_api_key
            or model.account_id is None
            or model.endpoint_type == "runner"
        )
        and (
            provider in PROVIDER_PREFIX
            or provider in LITELLM_PROXY_PROVIDERS
            or (provider in OPENAI_COMPATIBLE_PROVIDERS and model.api_endpoint)
        )
    )


def validate_model_fallbacks(
    db: Session,
    config: Any,
    *,
    account_id: Any,
    creator_id: Any,
    agent_type: str | None,
    ai_model_id: Any,
) -> None:
    """Validate every possible primary and fallback at create and update."""
    ids = fallback_ids(config)
    if not ids:
        return
    from preloop.services.no_progress_guard import parse_retry_config
    from preloop.services.subscription_flow_use import flow_may_use_subscription

    if (
        config.get("execution_path") == "persistent"
        or config.get("host_exec_profile")
        or config.get("require_zdr")
    ):
        raise ModelRoutingError(
            "Fallback models require an ephemeral flow without a pinned private route."
        )
    harness = _require_hosted_routing_harness(agent_type or "openhands")

    def require_gateway_model(model_id: Any, agent: str) -> models.AIModel:
        """Hosted harnesses use Chat, Responses or Gemini via Responses."""
        from preloop.services.secret_service import (
            ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
        )

        model = load_usable_model(
            db, ai_model_id=model_id, agent_type=agent, account_id=account_id
        )
        if model.credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE:
            raise ModelRoutingError(
                "A Claude subscription requires Claude Code. Choose an Anthropic "
                f"API key model for {agent}."
            )
        if not fallback_compatible(model):
            raise ModelRoutingError(
                f"Fallback models require a supported gateway model for "
                f"{agent} ({model.provider_name})."
            )
        return model

    selections = [(ai_model_id, harness)]
    routing = parse_model_routing(config)
    if routing:
        selections.extend((rule.ai_model_id, rule.agent_type) for rule in routing.rules)
    labels = parse_model_by_label(config)
    if labels:
        selections.extend(
            (entry.ai_model_id, harness) for entry in labels.root if entry.ai_model_id
        )
    retry = parse_retry_config(config)
    if retry.ai_model_id:
        selections.append((retry.ai_model_id, harness))
    for primary, agent in selections:
        if not primary:
            raise ModelRoutingError(
                "Choose a primary AI model before adding fallback models."
            )
        if _model_uuid(primary) in ids:
            raise ModelRoutingError(
                "A fallback model cannot also be a primary, label or retry model."
            )
        require_gateway_model(primary, agent)
    owner = models.Flow(account_id=account_id, created_by_user_id=creator_id)
    for model_id in ids:
        model = require_gateway_model(model_id, harness)
        if model.account_id is None:
            raise ModelRoutingError("Choose an account model as a fallback.")
        if model.is_principal_bound_oauth and not flow_may_use_subscription(
            db, owner, model
        ):
            raise ModelRoutingError(
                "The flow owner must enable Use from my flows on the fallback subscription."
            )


def validate_stored_model_routing(
    db: Session, agent_config: Any, account_id: Any
) -> Optional[ModelRoutingConfig]:
    """Validate a stored policy, including model ownership and harness fit.

    Raises:
        ModelRoutingError: Invalid document or unusable rule target.
    """
    parse_flow_reasoning_effort(agent_config)
    by_label = parse_model_by_label(agent_config)
    if by_label is not None:
        # Validated without the flow's defaults, which a create request has
        # not stored yet: only the targets an entry names itself can be
        # checked here, and resolve time checks the rest.
        for entry in by_label.root:
            if entry.ai_model_id is None:
                continue
            # A label rule names no harness, so harness fit is the flow's
            # business at resolve time. Ownership is checked here: a model id
            # from another account must never be storable.
            model = crud_ai_model.get(db, id=_model_uuid(entry.ai_model_id))
            if not _account_can_use_model(model, account_id):
                raise ModelRoutingError(f"ai_model_id '{entry.ai_model_id}' not found")
    config = parse_model_routing(agent_config)
    if config is None:
        return None
    for rule in config.rules:
        load_usable_model(
            db,
            ai_model_id=rule.ai_model_id,
            agent_type=rule.agent_type,
            account_id=account_id,
        )
        _require_environment_profile_harness(agent_config, rule.agent_type)
    return config


def _record(
    *,
    ai_model_id: Any,
    agent_type: Optional[str],
    source: str,
    reason: str,
    label_snapshot: Iterable[str],
    rule_id: Optional[str] = None,
    handoff: Optional[str] = None,
    matched_label: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "schema_version": 1,
        "ai_model_id": str(ai_model_id) if ai_model_id is not None else None,
        "agent_type": agent_type,
        "source": source,
        "reason": reason,
        "label_snapshot": list(label_snapshot),
    }
    if rule_id:
        record["rule_id"] = rule_id
    if handoff:
        record["handoff"] = handoff
    if matched_label:
        record["matched_label"] = matched_label
    if reasoning_effort:
        record["reasoning_effort"] = reasoning_effort
    return record


def _is_routing_record(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("schema_version") == 1
        and bool(value.get("agent_type") or value.get("ai_model_id"))
    )


def load_source_execution_for_flow(
    db: Session, flow: models.Flow, execution_id: Any
) -> Optional[models.FlowExecution]:
    """Load a persisted execution that belongs to this flow and account.

    Caller-supplied ids that do not exist, belong to another flow, or
    belong to another account return None. JSON fields never authorize
    this lookup; the caller must pass a controller-owned id.

    Args:
        db: Database session.
        flow: Flow that must own the source execution.
        execution_id: Candidate persisted execution id.

    Returns:
        The matching execution, or None when lineage checks fail.
    """
    try:
        execution_id = UUID(str(execution_id))
    except (ValueError, TypeError, AttributeError):
        return None
    prior = crud_flow_execution.get(
        db, id=str(execution_id), account_id=getattr(flow, "account_id", None)
    )
    if prior is None or str(prior.flow_id) != str(flow.id):
        return None
    return prior


def _persisted_details(execution: models.FlowExecution) -> Dict[str, Any]:
    details = execution.trigger_event_details
    return details if isinstance(details, dict) else {}


def _persisted_routing_record(
    execution: models.FlowExecution,
) -> Optional[Dict[str, Any]]:
    record = _persisted_details(execution).get(ROUTING_RECORD_KEY)
    if not _is_routing_record(record):
        return None
    return dict(record)


def _persisted_matrix(execution: models.FlowExecution) -> Optional[Dict[str, Any]]:
    matrix = _persisted_details(execution).get(MATRIX_OVERRIDES_KEY)
    if not isinstance(matrix, dict):
        return None
    if matrix.get("agent_type") or matrix.get("ai_model_id") or "index" in matrix:
        return dict(matrix)
    return None


def is_model_usable_and_gateway_enabled(
    db: Session,
    flow: models.Flow,
    ai_model_id: Any,
    agent_type: str,
) -> bool:
    """Check whether a model exists, is account-visible, and usable by the harness.

    Also checks that if gateway is configured, gateway.enabled is not False.
    """
    if not ai_model_id:
        return False
    try:
        model_id = _model_uuid(ai_model_id)
    except ModelRoutingError:
        return False
    model = crud_ai_model.get(db, id=model_id)
    if model is None:
        return False
    if not _account_can_use_model(model, getattr(flow, "account_id", None)):
        return False
    meta_data = model.meta_data if isinstance(model.meta_data, dict) else {}
    gateway = meta_data.get("gateway")
    if isinstance(gateway, dict) and gateway.get("enabled") is False:
        return False
    from preloop.services.host_exec import is_host_exec_agent_type

    harness = (agent_type or "").strip().lower()
    if not is_host_exec_agent_type(harness):
        return model_usable_for_agent(model, harness)
    return getattr(model, "model_kind", "llm") == "llm"


def validate_authorized_matrix(
    db: Session, flow: models.Flow, cell: Dict[str, Any]
) -> Dict[str, Any]:
    """Re-check account/harness for a controller-validated eval matrix cell.

    Empty cells (flow defaults) are allowed. Foreign or missing models fail
    closed. Credential reachability is not required here: eval grids may
    include rows that obtain keys at runtime, matching ``_validate_matrix``.

    Args:
        db: Database session.
        flow: Flow that owns the batch.
        cell: Matrix cell already accepted by the controller.

    Returns:
        The same cell dict.

    Raises:
        ModelRoutingError: Unsupported harness or non-account-visible model.
    """
    if not isinstance(cell, dict):
        raise ModelRoutingError("authorized matrix cell must be an object")
    derived: List[str] = list(cell.get("derived") or [])
    if not cell.get("agent_type") and flow.agent_type:
        cell["agent_type"] = flow.agent_type
        if "agent_type" not in derived:
            derived.append("agent_type")
    if not cell.get("ai_model_id") and flow.ai_model_id:
        cell["ai_model_id"] = str(flow.ai_model_id)
        if "ai_model_id" not in derived:
            derived.append("ai_model_id")
    elif cell.get("ai_model_id"):
        cell["ai_model_id"] = str(cell["ai_model_id"])
    if derived:
        cell["derived"] = derived
    agent_type = cell.get("agent_type")
    if agent_type:
        harness = _require_hosted_routing_harness(agent_type)
        cell["agent_type"] = harness
        _require_environment_profile_harness(
            getattr(flow, "agent_config", None), harness
        )
    ai_model_id = cell.get("ai_model_id")
    if ai_model_id:
        model = crud_ai_model.get(db, id=_model_uuid(ai_model_id))
        if not _account_can_use_model(model, getattr(flow, "account_id", None)):
            raise ModelRoutingError(f"ai_model_id '{ai_model_id}' not found")
    return cell


def resolve_routing_record(
    db: Session,
    flow: models.Flow,
    event_data: Dict[str, Any],
) -> Dict[str, Any]:
    """Build the controller routing record for this execution.

    The flow default is recorded even without a policy so later retries can
    prove their identity. Routing never silently substitutes another model.
    """
    labels = extract_trusted_labels(event_data)
    agent_config = getattr(flow, "agent_config", None)
    config = parse_model_routing(agent_config)
    account_id = getattr(flow, "account_id", None)
    # One ordered list, one first-match decision. The explicit rules come
    # first because they are the richer shape an operator reached for on
    # purpose; the short label rules follow in stored order (#851).
    label_pairs = by_label_rules(parse_model_by_label(agent_config), flow)
    # Keyed by identity, not by id: an operator may name an explicit rule
    # "by-label-1", and it must not inherit a label rule's effort (#851).
    label_entries = {id(rule): entry for rule, entry in label_pairs}
    ordered_rules = list(config.rules if config else []) + [
        rule for rule, _ in label_pairs
    ]
    matched = first_matching_rule(ordered_rules, labels)
    # The flow's own effort applies whenever no label rule sets one.
    flow_effort = parse_flow_reasoning_effort(agent_config)
    if matched is not None:
        load_usable_model(
            db,
            ai_model_id=matched.ai_model_id,
            agent_type=matched.agent_type,
            account_id=account_id,
        )
        _require_environment_profile_harness(agent_config, matched.agent_type)
        entry = label_entries.get(id(matched))
        if entry is None:
            return _record(
                ai_model_id=matched.ai_model_id,
                agent_type=matched.agent_type.strip().lower(),
                source="rule",
                reason=f"Matched routing rule '{matched.id}'.",
                label_snapshot=labels,
                rule_id=matched.id,
                reasoning_effort=flow_effort,
            )
        reason = f"Matched label rule for '{entry.label}'."
        if entry.reasoning_effort:
            reason += f" Reasoning effort {entry.reasoning_effort}."
        elif flow_effort:
            reason += f" Flow reasoning effort {flow_effort}."
        return _record(
            ai_model_id=matched.ai_model_id,
            agent_type=matched.agent_type.strip().lower(),
            source="label",
            reason=reason,
            label_snapshot=labels,
            rule_id=matched.id,
            matched_label=entry.label,
            reasoning_effort=entry.reasoning_effort or flow_effort,
        )

    default_type = (flow.agent_type or "").strip().lower() or None
    default_model_id = flow.ai_model_id
    from preloop.services.host_exec import (
        host_exec_harness_selector,
        is_host_exec_agent_type,
    )

    if (
        is_host_exec_agent_type(default_type)
        or (
            isinstance(flow.agent_config, dict)
            and flow.agent_config.get("host_exec_profile")
        )
        or host_exec_harness_selector(default_type, flow.agent_config)
        or (ordered_rules and default_model_id is not None)
    ):
        validate_default_selection(
            db, flow, ai_model_id=default_model_id, agent_type=default_type or "codex"
        )
    elif ordered_rules and default_type:
        from preloop.agents.factory import SUPPORTED_AGENT_TYPES

        if default_type not in SUPPORTED_AGENT_TYPES:
            raise ModelRoutingError(
                f"agent_type '{default_type}' is not supported; "
                f"supported types: {sorted(SUPPORTED_AGENT_TYPES)}"
            )
    if default_type:
        _require_environment_profile_harness(
            getattr(flow, "agent_config", None), default_type
        )
    return _record(
        ai_model_id=default_model_id,
        agent_type=default_type,
        source="default",
        reason=_DEFAULT_REASON
        + (f" Flow reasoning effort {flow_effort}." if flow_effort else ""),
        label_snapshot=labels,
        reasoning_effort=flow_effort,
    )


def revalidate_routing_record(
    db: Session, flow: models.Flow, record: Dict[str, Any]
) -> Dict[str, Any]:
    """Fail closed if a pinned record's model is no longer usable."""
    require_persisted_identity(record)
    agent_type = record["agent_type"]
    ai_model_id = record.get("ai_model_id")
    if ai_model_id:
        validate_default_selection(
            db, flow, ai_model_id=ai_model_id, agent_type=agent_type
        )
    _require_environment_profile_harness(
        getattr(flow, "agent_config", None), agent_type
    )
    return record


def validate_execution_model_principal(
    db: Session, flow: models.Flow, details: Dict[str, Any]
) -> None:
    """Reject subscription credentials an ephemeral flow principal cannot use.

    A model registration and a runner pool do not bind the newly minted flow
    credential to a managed agent. Persistent agents and local host profiles
    keep their existing identity/credential admission. Employee event flows
    require persistent execution and are covered by that existing path.

    The one exception is the owner opt-in
    (:func:`preloop.services.subscription_flow_use.flow_may_use_subscription`):
    a subscription's owner may let flows they own use it.

    Raises:
        FlowModelPrincipalError: The selection is subscription-bound and the
            owner opt-in does not cover this flow.
    """
    from preloop.services.host_exec import (
        host_exec_effective_profile,
        host_exec_harness,
        is_host_exec_agent_type,
    )

    harness, model_id = resolve_execution_agent_selection(
        details, flow_agent_type=flow.agent_type, flow_ai_model_id=flow.ai_model_id
    )
    config = unwrap_agent_config(flow.agent_config)
    config = config if isinstance(config, dict) else {}
    if (
        model_id is None
        or config.get("execution_path") == "persistent"
        or is_host_exec_agent_type(harness)
        or (host_exec_harness(harness) and host_exec_effective_profile(harness, config))
    ):
        return
    model = crud_ai_model.get(db, id=str(model_id))
    if model is None or model.is_principal_bound_oauth is not True:
        return
    from preloop.services.model_executor_eligibility import hosted_model_eligibility

    if hosted_model_eligibility(db, model, flow).eligible:
        # The subscription's owner opted in and owns this flow. The gateway
        # re-checks the same rule for the execution's runtime credential.
        return
    raise FlowModelPrincipalError(
        "The selected model uses agent-bound subscription credentials, "
        "which cannot authorize an ephemeral flow's runtime credential "
        "unless the subscription's owner enabled 'Use from my flows' on the "
        "model and also owns this flow. Otherwise select a server-usable "
        "API-key or hosted model. Changing runner_pool or setting "
        "target_agent_id on an ephemeral flow does not transfer the owning "
        "agent's identity. A private runner host_exec_profile uses the host "
        "CLI's own login instead, including for restricted CI read-only review."
    )


def prepare_execution_routing(
    db: Session,
    flow: models.Flow,
    event_data: Optional[Dict[str, Any]],
    *,
    source_execution: Optional[models.FlowExecution] = None,
    authorized_matrix: Optional[Dict[str, Any]] = None,
    pin_kind: Optional[str] = None,
    check_credentials: bool = True,
) -> Dict[str, Any]:
    """Resolve routing and validate admission only for newly triggered work."""
    details = _prepare_execution_routing(
        db,
        flow,
        event_data,
        source_execution=source_execution,
        authorized_matrix=authorized_matrix,
        pin_kind=pin_kind,
    )
    from preloop.services.flow_review_privacy import pin_review_route

    try:
        pin_review_route(db, flow, details, source_execution)
    except ValueError as exc:
        raise ModelRoutingError(str(exc)) from exc
    # Controller-authorized continuations keep doing already-admitted work.
    # Retry creates new work and must still test a previously rejected key.
    continuation = source_execution is not None and pin_kind == "continuation"
    record = details.get(ROUTING_RECORD_KEY)
    if record and MATRIX_OVERRIDES_KEY not in details and not continuation:
        ids = fallback_ids(getattr(flow, "agent_config", None))
        if ids:
            record["fallback_ids"] = ids
            prior = (
                _persisted_routing_record(source_execution)
                if source_execution
                else None
            )
            if (
                prior
                and prior.get("ai_model_id") == record.get("ai_model_id")
                and prior.get("fallback_ids") == ids
                and prior.get("fallback", {}).get("answered")
            ):
                record["fallback"] = deepcopy(prior["fallback"])
    if check_credentials and not continuation:
        validate_execution_model_credentials(db, flow, details)
    validate_execution_model_principal(db, flow, details)
    return details


def _prepare_execution_routing(
    db: Session,
    flow: models.Flow,
    event_data: Optional[Dict[str, Any]],
    *,
    source_execution: Optional[models.FlowExecution] = None,
    authorized_matrix: Optional[Dict[str, Any]] = None,
    pin_kind: Optional[str] = None,
) -> Dict[str, Any]:
    """Strip untrusted overrides and attach a trusted routing record.

    Caller-controlled fields are always untrusted, including authenticated
    request bodies. ``_resume`` / ``_matrix`` / ``_model_routing`` in the
    snapshot never authorize a selection. Pinning requires a persisted
    ``source_execution`` already loaded with account and lineage checks.
    Eval cells must be passed as ``authorized_matrix`` after API validation.

    Args:
        db: Database session.
        flow: Flow whose ``agent_config.model_routing`` is consulted.
        event_data: Trigger snapshot to copy and sanitize.
        source_execution: Persisted prior execution to pin, or None.
        authorized_matrix: Controller-validated eval cell to store, or None.
        pin_kind: ``retry`` or ``continuation`` when pinning; ignored otherwise.

    Returns:
        A sanitized snapshot with a frozen model/harness selection, from an
        authorized matrix, a persisted source, a matching rule, or defaults.

    Raises:
        ModelRoutingError: Unusable pinned model or unauthorized matrix cell.
    """
    details: Dict[str, Any] = deepcopy(event_data or {})
    strip_untrusted_overrides(details)

    if authorized_matrix is not None:
        details[MATRIX_OVERRIDES_KEY] = validate_authorized_matrix(
            db, flow, dict(authorized_matrix)
        )
        return details

    if source_execution is not None:
        if str(source_execution.flow_id) != str(flow.id):
            raise ModelRoutingError("source execution does not belong to this flow")
        persisted_matrix = _persisted_matrix(source_execution)
        persisted_record = _persisted_routing_record(source_execution)
        if persisted_matrix is None and persisted_record is None:
            raise ModelRoutingError(
                "Prior execution model/harness identity is unavailable; start an explicit new execution."
            )

        if pin_kind == "retry":
            if persisted_matrix is not None:
                # Acceptance criteria 3, 4, 5:
                # Strip derived overrides so they re-resolve from the current flow.
                # Keep index, batch_id, and user-supplied agent_type.
                # If user-supplied ai_model_id is deleted or no longer gateway-enabled,
                # fall back to flow model with a note.
                matrix_retry = dict(persisted_matrix)
                # Pre-#803 cells have no derived marker and stay pinned.
                derived = set(matrix_retry.get("derived") or [])
                for key in derived:
                    matrix_retry.pop(key, None)
                matrix_retry.pop("derived", None)

                note = None
                if "ai_model_id" in matrix_retry:
                    candidate_model_id = matrix_retry["ai_model_id"]
                    candidate_harness = (
                        matrix_retry.get("agent_type") or flow.agent_type or "codex"
                    )
                    if not is_model_usable_and_gateway_enabled(
                        db, flow, candidate_model_id, candidate_harness
                    ):
                        matrix_retry["ai_model_id"] = (
                            str(flow.ai_model_id) if flow.ai_model_id else None
                        )
                        note = f"Matrix model override {candidate_model_id} unavailable or gateway-disabled; fell back to flow model."

                validated = validate_authorized_matrix(db, flow, matrix_retry)
                details[MATRIX_OVERRIDES_KEY] = validated

                reason = f"Retry of execution {source_execution.id}."
                if note:
                    reason += f" {note}"
                labels = extract_trusted_labels(details)
                details[ROUTING_RECORD_KEY] = _record(
                    ai_model_id=validated.get("ai_model_id"),
                    agent_type=validated.get("agent_type"),
                    source="retry",
                    reason=reason,
                    label_snapshot=labels,
                )
            else:
                # Acceptance criteria 1, 2, 6:
                # Re-resolve model and harness from current flow and write fresh _model_routing
                fresh_record = resolve_routing_record(db, flow, details)
                prior_model_id = (persisted_record or {}).get("ai_model_id")
                prior_note = None
                if prior_model_id:
                    try:
                        prior_uuid = _model_uuid(prior_model_id)
                        prior_model = crud_ai_model.get(db, id=prior_uuid)
                        if not _account_can_use_model(
                            prior_model, getattr(flow, "account_id", None)
                        ):
                            prior_note = f"Prior model {prior_model_id} is retired or unavailable."
                    except Exception:
                        prior_note = (
                            f"Prior model {prior_model_id} is retired or unavailable."
                        )

                fresh_record["source"] = "retry"
                reason = f"Retry of execution {source_execution.id}. Re-resolved model and harness from current flow."
                if fresh_record.get("rule_id"):
                    reason += f" Matched routing rule '{fresh_record['rule_id']}'."
                if prior_note:
                    reason += f" {prior_note}"
                fresh_record["reason"] = reason
                details[ROUTING_RECORD_KEY] = fresh_record

            return details

        # For continuation or other pin_kind
        if persisted_matrix is not None:
            require_persisted_identity(persisted_matrix)
            details[MATRIX_OVERRIDES_KEY] = validate_authorized_matrix(
                db, flow, persisted_matrix
            )
        if persisted_record is not None:
            pinned = dict(persisted_record)
            pinned["source"] = "pinned"
            if pin_kind == "continuation":
                pinned["handoff"] = "native_continue"
            details[ROUTING_RECORD_KEY] = revalidate_routing_record(db, flow, pinned)
        return details

    record = resolve_routing_record(db, flow, details)
    if record is not None:
        details[ROUTING_RECORD_KEY] = record
    return details


def native_handoff_required(
    current: tuple[Optional[str], Optional[str]],
    prior: tuple[Optional[str], Optional[str]],
) -> bool:
    """True when model or harness changed and native restore must not run."""
    current_type, current_model = current
    prior_type, prior_model = prior
    current_type = (current_type or "").strip().lower() or None
    prior_type = (prior_type or "").strip().lower() or None
    current_model = str(current_model) if current_model else None
    prior_model = str(prior_model) if prior_model else None
    return (current_type, current_model) != (prior_type, prior_model)


def require_persisted_identity(record: Dict[str, Any]) -> tuple[str, str]:
    """Require a complete proven selection without consulting live defaults."""
    if (
        not isinstance(record, dict)
        or not record.get("agent_type")
        or not record.get("ai_model_id")
    ):
        raise ModelRoutingError(
            "Prior execution model/harness identity is incomplete; start an explicit new execution."
        )
    return str(record["agent_type"]), _model_uuid(record["ai_model_id"])


def validate_native_resume_identity(
    db: Session, flow: models.Flow, details: Dict[str, Any], resume: Dict[str, Any]
) -> None:
    """Reject unproven or changed identities before any native session restore."""
    prior = load_source_execution_for_flow(db, flow, resume.get("execution_id"))
    if prior is None:
        raise ModelRoutingError(
            "Native resume source identity is unavailable for this flow"
        )
    prior_details = _persisted_details(prior)
    prior_selection = require_persisted_identity(
        prior_details.get(MATRIX_OVERRIDES_KEY)
        or prior_details.get(ROUTING_RECORD_KEY)
        or {}
    )
    current_selection = require_persisted_identity(
        details.get(MATRIX_OVERRIDES_KEY) or details.get(ROUTING_RECORD_KEY) or {}
    )
    if native_handoff_required(current_selection, prior_selection):
        raise ModelRoutingError(
            "Native resume model/harness identity changed; start an explicit new execution."
        )
    revalidate_routing_record(
        db,
        flow,
        {"agent_type": current_selection[0], "ai_model_id": current_selection[1]},
    )


def apply_no_progress_escalation(
    db: Session,
    flow: models.Flow,
    details: Dict[str, Any],
    *,
    escalation: Mapping[str, Any],
    retry_of_execution_id: Any,
) -> Dict[str, Any]:
    """Point one no-progress retry at a different model or effort (#851).

    Called after :func:`prepare_execution_routing` has already frozen a
    selection for the retry, so this only rewrites what the flow asked to
    escalate and leaves the rest of the pin intact. Both fields are optional:
    a policy that escalates only the reasoning effort keeps the model the
    original run used, which is the cheapest escalation there is.

    The recorded reason names the execution being retried, so the console can
    say "retry of <id> on <model>" without inferring it.

    Args:
        db: Database session.
        flow: Flow the retry belongs to.
        details: The trigger snapshot prepared for the retry. Mutated.
        escalation: ``{"ai_model_id", "reasoning_effort"}``, either may be
            None.
        retry_of_execution_id: The execution that made no progress.

    Returns:
        ``details``, with the escalated selection recorded.

    Raises:
        ModelRoutingError: The escalation names a model this account cannot
            use, or one the harness cannot reach. Fail closed: a retry on a
            model that will 400 is worse than no retry, and the original
            failure is already recorded.
    """
    ai_model_id = escalation.get("ai_model_id")
    reasoning_effort = escalation.get("reasoning_effort")
    if not ai_model_id and not reasoning_effort:
        validate_execution_model_credentials(db, flow, details)
        return details

    record = dict(details.get(ROUTING_RECORD_KEY) or {})
    matrix = details.get(MATRIX_OVERRIDES_KEY)
    matrix = dict(matrix) if isinstance(matrix, dict) else None
    agent_type = (
        record.get("agent_type")
        or (matrix or {}).get("agent_type")
        or flow.agent_type
        or "codex"
    )

    reason = f"Retry of execution {retry_of_execution_id}, which changed nothing."
    if ai_model_id:
        load_usable_model(
            db,
            ai_model_id=ai_model_id,
            agent_type=agent_type,
            account_id=getattr(flow, "account_id", None),
        )
        record.pop("fallback", None)
        record.pop("primary_rejected", None)
        record["ai_model_id"] = _model_uuid(ai_model_id)
        reason += " Escalated onto another model."
        if matrix is not None:
            # An eval cell outranks the routing record everywhere the
            # selection is read, so the escalation has to be written on both
            # or it would silently not happen.
            matrix["ai_model_id"] = record["ai_model_id"]
            matrix.pop("derived", None)
            details[MATRIX_OVERRIDES_KEY] = validate_authorized_matrix(db, flow, matrix)
    if reasoning_effort:
        record["reasoning_effort"] = str(reasoning_effort)
        reason += f" Reasoning effort raised to {reasoning_effort}."

    record.setdefault("schema_version", 1)
    record.setdefault("label_snapshot", extract_trusted_labels(details))
    record["agent_type"] = agent_type
    record.setdefault(
        "ai_model_id", str(flow.ai_model_id) if flow.ai_model_id else None
    )
    record["source"] = "no_progress_escalation"
    record["reason"] = reason
    details[ROUTING_RECORD_KEY] = record
    validate_execution_model_credentials(db, flow, details)
    validate_execution_model_principal(db, flow, details)
    logger.info(
        "No-progress retry of %s escalated: model=%s effort=%s",
        retry_of_execution_id,
        record.get("ai_model_id"),
        reasoning_effort or "unchanged",
    )
    return details
