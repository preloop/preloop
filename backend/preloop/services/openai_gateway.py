"""OpenAI-compatible model gateway service."""

from __future__ import annotations

from preloop.services.model_gateway_budget import (
    is_built_in_hosted_model as model_billing_is_hosted,
)

import atexit
import asyncio
from copy import deepcopy
from difflib import SequenceMatcher
import hashlib
import json
import logging
import os
import random
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import StringIO
from functools import wraps
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import chain
from uuid import uuid4
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Literal,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
    TypeVar,
)
from types import SimpleNamespace
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import quote as urllib_quote
from urllib.parse import urlsplit

import httpx
import litellm
from sqlalchemy import inspect, text
from sqlalchemy.exc import (
    IntegrityError,
    SQLAlchemyError,
    TimeoutError as SQLAlchemyTimeoutError,
)
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.services.model_context_limits import resolve_model_context_limits
from preloop.utils.sentry_filters import gateway_upstream_call
from preloop.models.crud import (
    crud_account_milestone,
    crud_ai_model,
    crud_user,
    crud_api_key,
    crud_api_usage,
    crud_managed_agent,
    crud_managed_agent_ai_model_binding,
    crud_runtime_session,
    crud_runtime_session_activity,
    crud_session_summary_setting,
)
from preloop.models.crud.api_usage import consistent_total_tokens
from preloop.models.gateway_usage import GATEWAY_USAGE_PURPOSES
from preloop.models.crud.runtime_session import IDLE_GENERATION_INFIX
from preloop.models.db.gateway_session import (
    has_runtime_session_summary_columns,
    release_gateway_session,
)
from preloop.services import codex_upstream_ws as codex_ws
from preloop.services.codex_crosschat import (
    crosschat_chat_message,
    is_unsolicited_crosschat_output,
    describe_input_item,
    rewrite_crosschat_responses_input,
)
from preloop.services.codex_tool_compat import (
    unwrap_freeform_arguments,
    custom_tool_call_output,
    namespace_tool_aliases,
    normalize_custom_tool_call_item,
    qualify_namespace_call_history_item,
    restore_custom_tool_calls,
    restore_namespace_tool_calls,
    sanitize_codex_tools,
)
from preloop.models import models
from preloop.models.models.managed_agent_ai_model_binding import (
    AUTOREGISTER_CONFIG_KEY_PREFIX,
)
from preloop.services import private_review, review_privacy
from preloop.services.model_route import credential_reference, route_host
from preloop.services.gateway_execution import (
    GatewayModelSnapshot,
    GatewayModel,
    GatewayCodexCredentials,
)
from preloop.services.gateway_claude_seat_auth import AUTH_METHOD_CLAUDE_SEAT

from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_MANAGED_AGENTS,
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)
from preloop.services.account_governance_cache import get_cached_account_meta_data
from preloop.services.usage_token_details import (
    anthropic_cache_input_tokens,
    extract_token_details,
)
from preloop.services.reported_usage import ReportedUsage
from preloop.services.agent_session_headers import (
    normalize_session_id,
    runtime_principal_type,
)
from preloop.services import alibaba_pricing
from preloop.services import context_truncation
from preloop.services import kill_switch as kill_switch_service
from preloop.services.context_optimization import (
    ContextOptimizationStats,
    estimate_tokens,
    optimize_messages,
    resolve_context_optimization_settings,
    sanitize_tool_choice,
    strip_disabled_tools,
    subject_governance_affects_gateway_context,
    tool_choice_named_tool,
    tool_definition_name,
)
from preloop.services.deepseek_responses_reasoning import (
    MAX_ENCRYPTED_REASONING_CHARS,
    DeepSeekResponsesReasoning,
)
from preloop.services.event_webhooks.targets import outbound_targets_guarded
from preloop.services.model_gateway_auth import (
    ModelGatewayAuthContext,
    agent_follows_new_releases,
    collect_subject_model_policies,
    compute_authorized_model_ids,
    resolve_managed_agent_id_for_context,
)
from preloop.services.subscription_flow_use import OWNER_FLOW_SUBSCRIPTION_USE
from preloop.services.model_allowlist import (
    MODEL_NOT_ALLOWED_ERROR_CODE,
    REASON_FOLLOW_OFF,
    REASON_LISTED,
    REASON_NEWER_RELEASE,
    REASON_PINNED,
    ModelDecision,
    ModelDenial,
    ModelScopePolicy,
    evaluate_policies,
    evaluate_scope,
    is_model_not_allowed_detail,
    release_floor,
)
from preloop.services.model_access import (
    audit_admitted_release,
    bind_admitted_release,
    build_model_denial,
)
from preloop.services.model_release import parse_release
from preloop.services.model_gateway_budget import (
    BudgetCheckResult,
    ModelGatewayBudgetService,
    model_not_allowed_error,
)
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MANAGED_AGENTS,
    build_subject_context_from_api_key,
)
from preloop.services.model_credential_health import (
    record_gateway_credential_outcome,
)
from preloop.services.model_gateway_events import ModelGatewayEventEmitter
from preloop.services.gateway_upstream_identity import seconds_until
from preloop.services.model_gateway_denials import (
    BUDGET_LIMIT_EXCEEDED_CODE,
    EXECUTION_BUDGET_EXCEEDED_CODE,
    budget_denial_error,
    is_budget_denial,
)
from preloop.services.model_gateway_errors import (
    CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RENEWING_ERROR,
    ORIGIN_LABELLED_UPSTREAM_STATUSES,
    GatewayProvider,
    ModelGatewayAPIError,
    extract_upstream_error_detail,
    summarize_upstream_body_for_alert,
    upstream_origin_message,
)
from preloop.services.model_gateway_stream_observer import ObservedGatewayStream
from preloop.services.upstream_errors import (
    ERROR_CLASS_CLIENT_CANCELLED,
    ERROR_CLASS_GATEWAY_TRANSLATION,
    ERROR_CLASS_BUDGET_EXCEEDED,
    ERROR_CLASS_HOSTED_TARIFF_UNCONFIGURED,
    ERROR_CLASS_NETWORK,
    ERROR_CLASS_STREAM_ABANDONED,
    ERROR_CLASS_UPSTREAM_DISCONNECT,
    ERROR_CLASS_UPSTREAM_POLICY_REFUSAL,
    ERROR_CLASS_UPSTREAM_OVERLOADED,
    ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED,
    classify_recorded_error,
    classify_upstream_error,
    is_gateway_translation_error,
    is_retryable_passthrough_rejection,
    is_retryable_upstream_failure,
    provider_refused,
)
from preloop.services.gateway_error_alerts import (
    enqueue_gateway_5xx_alert,
    gateway_alert_key,
    gateway_outage_key,
    reserve_gateway_5xx_alert,
)
from preloop.services.model_price_catalog import schedule_price_lookup
from preloop.services.model_api_protocol import OPENCODE_ZEN_ENDPOINT
from preloop.services.unpriced_model_alert import (
    notify_unpriced_model,
    should_notify_unpriced_model,
)
from preloop.services.rate_limit_telemetry import (
    RateLimitSnapshot,
    classify_rate_limit_subtype,
    headers_from_exception,
    headers_from_litellm_response,
    parse_rate_limit_headers,
)
from preloop.services.model_pricing import (
    _estimate_cost_from_pricing,
    _iter_litellm_model_candidates,
    estimate_ai_model_usage_cost_detailed,
    normalize_gateway_model_alias,
)
from preloop.services.azure_entra import AzureEntraTokenError
from preloop.services.azure_openai import (
    azure_entra_auth_error,
    azure_request_kwargs,
    uses_azure_entra,
)
from preloop.services.litellm_routing import (
    BEDROCK_PROVIDERS,
    OPENAI_COMPATIBLE_PROVIDERS,
    apply_preloop_client_headers,
    is_openrouter_model,
    model_api_base,
    preloop_client_headers,
    strip_claude_context_window_suffix,
    to_litellm_model,
)
from preloop.schemas.openrouter import validate_provider_preferences
from preloop.services.upstream_request_summary import summarize_upstream_request
from preloop.services.openai_responses_passthrough import (
    RESPONSES_API_ABSENT_STATUS_CODES,
    build_passthrough_body,
    capability_cache_key,
    mark_responses_api_absent,
    passthrough_host,
    responses_passthrough_url,
    responses_tool_choice_named_tool,
    should_use_responses_passthrough,
)
from preloop.services.outbound import model_call, model_networks, sync_client
from preloop.services.tls_verify import ssl_verify_setting
from preloop.services.pricing_overrides import (
    pricing_account_id,
    resolve_pricing_override,
)
from preloop.services.model_runtime_resolver import (
    effective_gateway_alias,
    gateway_model_alias_candidates,
    is_agent_managed_model,
    previous_gateway_aliases,
    resolve_ai_model_runtime,
)
from preloop.services.gateway_stored_payload import stored_usage, usage_facts
from preloop.services.gateway_usage_index_queue import (
    get_gateway_usage_index_queue,
)
from preloop.services.gateway_usage_search import GatewayUsageSearchService
from preloop.services.session_search_index import index_gateway_interaction
from preloop.services.model_content_policy import (
    enforce_request_policy,
    enforce_response_policy,
    canonical_response_text,
    wrap_stream_for_response_policy,
)
from preloop.services import operator_notes
from preloop.services.flow_model_fallbacks import (
    FallbackRequest,
    ProviderEventError,
    event_error,
    stream_prefix,
    with_model_fallbacks,
    provider_failure,
)
from preloop.services.gateway_note_placement import classify_request
from preloop.services.gateway_upstream_identity import CLIENT_CLAUDE_CODE
from preloop.services import runtime_session_summary as summary_job
from preloop.services.session_summary_queue import get_session_summary_queue
from preloop.services.secret_service import (
    ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
    CredentialRefreshError,
    OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
    PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES,
    ResolvedModelCredentials,
    TERMINAL_OAUTH_REFRESH_CODES,
    get_secret_service,
)
from preloop.utils.audit import log_model_gateway_request
from preloop.utils.secret_scrubbing import scrub_secrets


#: Upstream response headers relayed to Anthropic gateway clients.
FORWARDED_RESPONSE_HEADER_PREFIX = "anthropic-ratelimit-unified-"
FORWARDED_RESPONSE_HEADERS = frozenset({"x-should-retry"})
logger = logging.getLogger(__name__)

#: Refusal of a run whose model calls keep failing identically (#1336). 424
#: (Failed Dependency) is a 4xx that OpenAI and Anthropic SDKs do not retry,
#: unlike 409 or 429.
REPEATED_UPSTREAM_FAILURE_STATUS_CODE = 424
REPEATED_UPSTREAM_FAILURE_CODE = "repeated_upstream_failure"

# Bound streamed provider data before final envelope encoding/encryption.
MAX_REASONING_BUFFER_BYTES = MAX_ENCRYPTED_REASONING_CHARS

_RUNTIME_SESSION_ACTIVITY_TOUCH_MIN_INTERVAL = timedelta(seconds=30)
_RUNTIME_SESSION_SUMMARY_REFRESH_EVERY_REQUESTS = 10
# Attribution keys that identify one client request, never copied onto rows
# for work Preloop does on the account's behalf.
_PER_REQUEST_ATTRIBUTION_KEYS = frozenset({"client_request_id"})


def _is_reserved_usage_purpose(purpose: str) -> bool:
    """Return whether only Preloop itself may tag usage with ``purpose``.

    Reserved purposes change how a row is counted (excluded from customer
    spend, budgets or agent traffic), so a request body can never claim one.
    Preloop sets them through ``internal_purpose`` or
    ``OpenAIGatewayService.trusted_usage_purpose``.

    Args:
        purpose: Candidate purpose string.

    Returns:
        ``True`` for every internal gateway purpose and any ``governance_``
        purpose.
    """
    return purpose in GATEWAY_USAGE_PURPOSES or purpose.startswith("governance_")


def _client_usage_purpose(request_payload: Optional[Dict[str, Any]]) -> Optional[str]:
    """Return the usage purpose a request body tagged, when it is usable.

    Request bodies are client-controlled: only a short, non-reserved string
    is kept. A reserved purpose would take the row out of customer spend and
    budget enforcement.

    Args:
        request_payload: Request body as received.

    Returns:
        The purpose, or ``None`` when absent, not a string, or reserved.
    """
    metadata = (request_payload or {}).get("metadata")
    if not isinstance(metadata, dict):
        return None
    purpose = metadata.get("purpose")
    if not isinstance(purpose, str) or _is_reserved_usage_purpose(purpose):
        return None
    return purpose[:64]


# Anthropic subscription-OAuth passthrough. Anthropic validates
# subscription-OAuth (Claude Code Pro/Max) requests structurally: the first
# ``system`` block must be exactly the Claude Code sentinel string, and
# violations are rejected with a disguised 429 ``rate_limit_error``. The
# litellm transcode path joins system blocks into a single string and drops
# ``cache_control``, which destroys that structure — so OAuth-backed
# Anthropic-protocol traffic is forwarded verbatim instead (see
# ``_anthropic_oauth_passthrough_token``).
ANTHROPIC_OAUTH_PASSTHROUGH_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_OAUTH_BETA_FLAG = "oauth-2025-04-20"
ANTHROPIC_DEFAULT_API_VERSION = "2023-06-01"
_ANTHROPIC_PASSTHROUGH_TIMEOUT_SECONDS = 600

# Native OpenAI Responses passthrough (issue #159). A request that arrives on
# ``/openai/v1/responses`` for an OpenAI-shaped API-key upstream is forwarded
# to that upstream's own ``/responses`` endpoint instead of being transcoded
# into chat completions. See
# :mod:`preloop.services.openai_responses_passthrough` for the routing rules
# and for why the fallback to the transcode has to stay.
_OPENAI_PASSTHROUGH_TIMEOUT_SECONDS = 600

# Best-effort "request started" NATS publish must not sit on the TTFB path
# when the caller has no running loop (sync StreamingResponse / tests).
# Matches the billing plugin entitlements notify pattern: create_task when
# a loop exists, otherwise a single-worker executor. wait=False so an
# in-flight publish cannot block interpreter exit. Cap pending work and
# drop-on-full: started events are telemetry, not billing.
_GATEWAY_STARTED_EMIT_MAX_PENDING = 32
# A completed call must keep its usage row when a peer still holds the only
# pool slot. The lifetime test checks out with a 0.2s timeout, which is
# shorter than insert-and-audit under CI load, and QueuePool then raises
# TimeoutError. Waiting out that peer is what records both rows; the cap
# stops a dead pool from pinning the worker. Production waits 5s per
# checkout, so one attempt usually covers a peer. The loop runs before a
# non-streaming response is returned, so this budget is also the worst-case
# delay added when the pool is exhausted: 10s covers two production
# checkouts, then the upstream response is returned either way.
_GATEWAY_USAGE_RECORD_POOL_WAIT_SECONDS = 10.0
_GATEWAY_USAGE_RECORD_MAX_ATTEMPTS = 64
_GATEWAY_STARTED_EMIT_PENDING = 0
_GATEWAY_STARTED_EMIT_PENDING_LOCK = threading.Lock()
_GATEWAY_STARTED_EMIT_EXECUTOR = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="gateway-started-emit"
)
atexit.register(_GATEWAY_STARTED_EMIT_EXECUTOR.shutdown, wait=False)


# Process-level passthrough clients. A fresh httpx.Client per request pays a
# new TLS handshake; reuse keeps the connection warm. One slot per passthrough
# so an upstream-specific timeout or a client reset cannot disturb the other.
class _PassthroughClientSlot:
    """Lazily built, process-level httpx client(s) shared across requests.

    Clients are keyed by TLS verify setting because ``verify`` is a
    ``httpx.Client`` constructor option, not a per-request kwarg. A
    private-CA custom upstream must not share a trust store with
    api.openai.com.
    """

    _DEFAULT_VERIFY = object()

    def __init__(self, timeout_seconds: float) -> None:
        self._timeout_seconds = timeout_seconds
        self._clients: Dict[Any, httpx.Client] = {}
        self._lock = threading.Lock()

    def get(self, *, verify: Optional[bool | str] = None) -> httpx.Client:
        """Return the shared client for this verify setting, building on first use."""
        key: Any = (
            self._DEFAULT_VERIFY if verify is None else verify,
            outbound_targets_guarded(),
        )
        client = self._clients.get(key)
        if client is not None and not client.is_closed:
            return client
        with self._lock:
            client = self._clients.get(key)
            if client is None or client.is_closed:
                kwargs: Dict[str, Any] = {
                    "timeout": self._timeout_seconds,
                    "limits": httpx.Limits(
                        max_keepalive_connections=20,
                        max_connections=40,
                    ),
                }
                if verify is not None:
                    kwargs["verify"] = verify
                client = sync_client(extra=model_networks(), **kwargs)
                self._clients[key] = client
            return client

    def close(self) -> None:
        """Close and forget every shared client (interpreter exit, tests)."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            for client in clients:
                if client is not None and not client.is_closed:
                    client.close()


_ANTHROPIC_PASSTHROUGH_CLIENT_SLOT = _PassthroughClientSlot(
    _ANTHROPIC_PASSTHROUGH_TIMEOUT_SECONDS
)
_OPENAI_PASSTHROUGH_CLIENT_SLOT = _PassthroughClientSlot(
    _OPENAI_PASSTHROUGH_TIMEOUT_SECONDS
)


def _anthropic_passthrough_http_client() -> httpx.Client:
    """Return the process-level Anthropic passthrough httpx client."""
    return _ANTHROPIC_PASSTHROUGH_CLIENT_SLOT.get()


def _close_anthropic_passthrough_http_client() -> None:
    """Close the process-level passthrough client (interpreter exit)."""
    _ANTHROPIC_PASSTHROUGH_CLIENT_SLOT.close()


def _openai_passthrough_http_client(
    ai_model: Optional[GatewayModel] = None,
) -> httpx.Client:
    """Return the process-level OpenAI Responses passthrough httpx client.

    ``verify`` belongs on the client, not on ``post`` / ``build_request``.
    Custom upstreams (those with ``api_endpoint``) inherit the operator's
    ``PRELOOP_SSL_VERIFY`` / CA-bundle setting; api.openai.com keeps the
    default public trust store.
    """
    verify = None
    if ai_model is not None and getattr(ai_model, "api_endpoint", None):
        verify = ssl_verify_setting()
    return _OPENAI_PASSTHROUGH_CLIENT_SLOT.get(verify=verify)


def _close_openai_passthrough_http_client() -> None:
    """Close the process-level Responses passthrough client (exit, tests)."""
    _OPENAI_PASSTHROUGH_CLIENT_SLOT.close()


atexit.register(_close_anthropic_passthrough_http_client)
atexit.register(_close_openai_passthrough_http_client)


# Claude family autoregister upstream verification (issue #950). Lazy
# registration must not turn a typo, a guessed snapshot date or a probe into a
# permanent catalog row. Before minting a sibling, ask Anthropic whether it
# actually serves the identifier, authenticated with the template model's
# subscription-OAuth token. The result is cached in process so the extra call
# is paid once per TTL per (credential, identifier): a positive answer for a
# day, a negative (404) answer for ten minutes, and an inconclusive answer not
# at all so an Anthropic outage is retried on the next request.
_ANTHROPIC_MODEL_VERIFY_TIMEOUT_SECONDS = 10.0
_CLAUDE_FAMILY_VERIFY_POSITIVE_TTL_SECONDS = 24 * 60 * 60
_CLAUDE_FAMILY_VERIFY_NEGATIVE_TTL_SECONDS = 10 * 60
_CLAUDE_FAMILY_VERIFY_CACHE_MAX_ENTRIES = 512
_CLAUDE_FAMILY_VERIFY_CACHE: Dict[Tuple[str, str], Tuple[str, float]] = {}
_CLAUDE_FAMILY_VERIFY_CACHE_LOCK = threading.Lock()


def _claude_family_verification_cache_get(key: Tuple[str, str]) -> Optional[str]:
    """Return a live cached outcome for ``key``, evicting an expired entry."""
    now = time.monotonic()
    with _CLAUDE_FAMILY_VERIFY_CACHE_LOCK:
        entry = _CLAUDE_FAMILY_VERIFY_CACHE.get(key)
        if entry is None:
            return None
        outcome, expires_at = entry
        if expires_at <= now:
            _CLAUDE_FAMILY_VERIFY_CACHE.pop(key, None)
            return None
        return outcome


def _claude_family_verification_cache_put(key: Tuple[str, str], outcome: str) -> None:
    """Remember a verification outcome, evicting the oldest key when full."""
    ttl = (
        _CLAUDE_FAMILY_VERIFY_POSITIVE_TTL_SECONDS
        if outcome == "verified"
        else _CLAUDE_FAMILY_VERIFY_NEGATIVE_TTL_SECONDS
    )
    expires_at = time.monotonic() + ttl
    with _CLAUDE_FAMILY_VERIFY_CACHE_LOCK:
        _CLAUDE_FAMILY_VERIFY_CACHE[key] = (outcome, expires_at)
        while (
            len(_CLAUDE_FAMILY_VERIFY_CACHE) > _CLAUDE_FAMILY_VERIFY_CACHE_MAX_ENTRIES
        ):
            oldest = next(iter(_CLAUDE_FAMILY_VERIFY_CACHE))
            if oldest == key:
                break
            _CLAUDE_FAMILY_VERIFY_CACHE.pop(oldest, None)


def _probe_anthropic_model_identifier(
    *, identifier: str, access_token: str, api_key: bool = False
) -> str:
    """Ask Anthropic whether a credential serves ``identifier``.

    Sends only the credential and the identifier in the URL: no client
    request body, and the token is never logged.

    Returns:
        ``"verified"`` when the models endpoint answers 200, ``"rejected"``
        when it answers 404, and ``"unknown"`` for any other status or a
        transport error. Never raises.
    """
    url = (
        f"{ANTHROPIC_OAUTH_PASSTHROUGH_BASE_URL}/v1/models/"
        f"{urllib_quote(identifier, safe='')}"
    )
    try:
        response = httpx.get(
            url,
            headers={
                "x-api-key": access_token,
                "anthropic-version": ANTHROPIC_DEFAULT_API_VERSION,
            }
            if api_key
            else {
                "Authorization": f"Bearer {access_token}",
                "anthropic-version": ANTHROPIC_DEFAULT_API_VERSION,
                "anthropic-beta": ANTHROPIC_OAUTH_BETA_FLAG,
            },
            timeout=_ANTHROPIC_MODEL_VERIFY_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError:
        return "unknown"
    if response.status_code == 200:
        return "verified"
    if response.status_code == 404:
        return "rejected"
    return "unknown"


def _emit_account_event_nonblocking(event: Dict[str, Any]) -> None:
    """Publish an account realtime event without blocking TTFB on NATS.

    ``emit_account_event`` is already create_task when a loop is running.
    The sync fallback uses ``run_async`` and waits for the publish. Started
    events are telemetry: queue that sync path on a worker instead.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _submit_gateway_started_emit(event)
        return
    emit_account_event(event)


def _submit_gateway_started_emit(event: Dict[str, Any]) -> None:
    """Queue a started-event publish, dropping it if the worker is backed up."""
    global _GATEWAY_STARTED_EMIT_PENDING
    with _GATEWAY_STARTED_EMIT_PENDING_LOCK:
        if _GATEWAY_STARTED_EMIT_PENDING >= _GATEWAY_STARTED_EMIT_MAX_PENDING:
            logger.debug("Dropping gateway request-started event; emit queue full")
            return
        _GATEWAY_STARTED_EMIT_PENDING += 1

    def _run() -> None:
        global _GATEWAY_STARTED_EMIT_PENDING
        try:
            emit_account_event(event)
        finally:
            with _GATEWAY_STARTED_EMIT_PENDING_LOCK:
                _GATEWAY_STARTED_EMIT_PENDING -= 1

    try:
        _GATEWAY_STARTED_EMIT_EXECUTOR.submit(_run)
    except RuntimeError:
        with _GATEWAY_STARTED_EMIT_PENDING_LOCK:
            _GATEWAY_STARTED_EMIT_PENDING -= 1


def _supports_ambient_provider_credentials(ai_model: GatewayModel) -> bool:
    """Whether the model's provider can authenticate from the AWS chain.

    Uses the same provider set as routing (``BEDROCK_PROVIDERS``): a model
    routed to Bedrock must also get its stored AWS JSON credential unpacked
    into ``aws_*`` kwargs, or the blob would be sent as an ``api_key``.
    """
    provider = (ai_model.provider_name or "").strip().lower()
    return provider in BEDROCK_PROVIDERS


def _azure_kwargs_or_auth_error(
    ai_model: GatewayModel, *, provider: GatewayProvider
) -> Dict[str, Any]:
    """Return the Azure LiteLLM kwargs, mapping token failures to a 401.

    A failed Entra ID token acquisition is an upstream authentication
    problem of the provider, so it is reported like a rejected key.
    """
    try:
        return azure_request_kwargs(ai_model)
    except AzureEntraTokenError as exc:
        raise azure_entra_auth_error(exc, provider=provider) from exc


def _openrouter_usage_accounting_enabled() -> bool:
    """Whether outbound OpenRouter requests should ask for usage accounting.

    Default ON: without ``usage: {"include": true}`` OpenRouter omits the
    request's actual cost from the response usage payload, and models with no
    catalog price (the Auto Router's list price is ``-1`` by design) record
    zero spend. Config-gated so an operator can switch it off if OpenRouter's
    accounting payload ever misbehaves.
    """
    return os.getenv("OPENROUTER_USAGE_ACCOUNTING", "true").strip().lower() not in {
        "false",
        "0",
        "no",
        "off",
    }


def _is_openrouter_upstream(ai_model: GatewayModel) -> bool:
    """Whether this model's traffic terminates at OpenRouter."""
    return is_openrouter_model(ai_model)


#: DeepSeek's thinking-mode guide
#: (https://api-docs.deepseek.com/guides/thinking_mode) documents a top-level
#: ``reasoning_effort`` of ``low``, ``high`` or ``max`` on its OpenAI-format
#: API, for the models listed on https://api-docs.deepseek.com/quick_start/pricing
#: (including the legacy flash names it still serves). ``medium`` is documented
#: to run as ``high``, so the value that actually applies is the one sent.
_DEEPSEEK_EFFORT_MODELS = frozenset(
    {
        "deepseek-flash",
        "deepseek-v4-pro",
        "deepseek-v4-flash",
        "deepseek-v4-flash-vision-exp",
    }
)
_DEEPSEEK_EFFORT_HOSTS = frozenset({"api.deepseek.com"})
_DEEPSEEK_EFFORTS = {"low": "low", "medium": "high", "high": "high"}


def _deepseek_reasoning_effort(
    ai_model: GatewayModel, payload: Dict[str, Any]
) -> Optional[str]:
    """The documented DeepSeek effort for this request, or None to send nothing.

    Only provider ``deepseek``, only models and the endpoint the provider's
    documentation covers: an effort the upstream rejects would turn every
    request into a 400, so anything outside that scope sends nothing.

    Args:
        ai_model: The resolved model row.
        payload: Client payload; chat ``reasoning_effort`` wins over the
            Responses ``reasoning.effort``.

    Returns:
        ``low`` or ``high``, or None.
    """
    if (getattr(ai_model, "provider_name", "") or "").strip().lower() != "deepseek":
        return None
    identifier = (getattr(ai_model, "model_identifier", "") or "").strip().lower()
    if identifier.rpartition("/")[2] not in _DEEPSEEK_EFFORT_MODELS:
        return None
    endpoint = (getattr(ai_model, "api_endpoint", None) or "").strip()
    if endpoint:
        try:
            host = (urlsplit(endpoint).hostname or "").lower()
        except ValueError:
            return None
        if host not in _DEEPSEEK_EFFORT_HOSTS:
            return None
    reasoning = payload.get("reasoning")
    reasoning = reasoning if isinstance(reasoning, dict) else {}
    effort = payload.get("reasoning_effort", reasoning.get("effort"))
    if not isinstance(effort, str):
        return None
    return _DEEPSEEK_EFFORTS.get(effort.strip().lower())


#: Hosts whose chat API accepts ``response_format={"type": "json_object"}``
#: but rejects ``json_schema`` with an HTTP 400 ("This response_format type is
#: unavailable now"), although LiteLLM's catalog lists schema support.
_JSON_OBJECT_ONLY_HOSTS = frozenset({"api.deepseek.com"})


def _upstream_supports_json_object_only(kwargs: Dict[str, Any]) -> bool:
    """Whether the resolved upstream supports JSON mode but not JSON schemas."""
    from preloop.services.model_family import is_deepseek_family

    if is_deepseek_family(str(kwargs.get("model") or "")):
        return True
    api_base = kwargs.get("api_base")
    if isinstance(api_base, str) and api_base.strip():
        try:
            host = urlsplit(api_base.strip()).hostname
        except ValueError:
            return False
        return (host or "").lower() in _JSON_OBJECT_ONLY_HOSTS
    return False


def _json_schema_as_json_mode(
    messages: List[Dict[str, Any]], json_schema: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Return ``messages`` with the schema stated as a system instruction.

    Used when an upstream only offers JSON mode: the model is told the exact
    schema, the provider guarantees syntactically valid JSON, and the flow's
    existing result validation still checks the document against the schema.
    The caller's list is never mutated.
    """
    schema = json_schema.get("schema") if isinstance(json_schema, dict) else None
    name = json_schema.get("name") if isinstance(json_schema, dict) else None
    instruction = (
        "Respond with a single JSON object only, no prose and no code fences. "
        "It must validate against this JSON Schema"
        + (f" ({name})" if isinstance(name, str) and name else "")
        + ":\n"
        + json.dumps(schema if schema is not None else {}, sort_keys=True)
    )
    return [{"role": "system", "content": instruction}, *messages]


def _bedrock_region(ai_model: GatewayModel) -> Optional[str]:
    raw_meta_data = getattr(ai_model, "meta_data", None)
    meta_data = raw_meta_data if isinstance(raw_meta_data, dict) else {}
    provider_runtime = (
        meta_data.get("provider_runtime")
        if isinstance(meta_data.get("provider_runtime"), dict)
        else {}
    )
    region = provider_runtime.get("region")
    return str(region).strip() if region else None


def _bedrock_credential_kwargs(secret_value: Optional[str]) -> Dict[str, Any]:
    raw_secret = (secret_value or "").strip()
    if not raw_secret:
        return {}

    try:
        payload = json.loads(raw_secret)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}

    if not isinstance(payload, dict):
        return {}

    if token := payload.get("aws_bearer_token_bedrock"):
        kwargs = {"api_key": str(token).strip()}
        if region := payload.get("aws_region_name"):
            kwargs["aws_region_name"] = str(region).strip()
        return kwargs

    kwargs: Dict[str, Any] = {}
    for source_key, target_key in (
        ("aws_access_key_id", "aws_access_key_id"),
        ("aws_secret_access_key", "aws_secret_access_key"),
        ("aws_session_token", "aws_session_token"),
        ("aws_region_name", "aws_region_name"),
    ):
        value = payload.get(source_key)
        if value:
            kwargs[target_key] = str(value).strip()
    return kwargs


class ModelGatewayBackend(Protocol):
    def completion(self, **kwargs: Any) -> Any:
        pass

    def embedding(self, **kwargs: Any) -> Any:
        pass


# Bounded retries for transient 502 / provider_unavailable /
# upstream_disconnect / MidStreamFallbackError. Default 1 initial + 2 retries.
# Not LiteLLM Router fallbacks; those would require a model list.
#
# The values are settings (MODEL_GATEWAY_UPSTREAM_RETRY_*) read through the
# helpers below rather than module constants, so an operator can tune or
# disable the retries without a redeploy of new code. The module-level names
# remain as the DEFAULTS the settings carry.
_UPSTREAM_RETRY_MAX_ATTEMPTS = 3
_UPSTREAM_RETRY_BASE_SECONDS = 0.2
# Cap provider Retry-After so a 429 hint cannot stall the gateway.
_UPSTREAM_RETRY_AFTER_CAP_SECONDS = 8.0


def _upstream_retry_max_attempts() -> int:
    """Configured attempt budget for one upstream call (never below 1)."""
    return max(
        1,
        int(
            getattr(
                settings,
                "model_gateway_upstream_retry_max_attempts",
                _UPSTREAM_RETRY_MAX_ATTEMPTS,
            )
        ),
    )


def _upstream_retry_base_seconds() -> float:
    """Configured backoff base for upstream retries."""
    return max(
        0.0,
        float(
            getattr(
                settings,
                "model_gateway_upstream_retry_base_seconds",
                _UPSTREAM_RETRY_BASE_SECONDS,
            )
        ),
    )


def _upstream_retry_after_cap_seconds() -> float:
    """Configured ceiling for a provider Retry-After hint."""
    return max(
        0.0,
        float(
            getattr(
                settings,
                "model_gateway_upstream_retry_after_cap_seconds",
                _UPSTREAM_RETRY_AFTER_CAP_SECONDS,
            )
        ),
    )


def _upstream_retry_after_hint_seconds(exc: Exception) -> Optional[int]:
    """Provider Retry-After from a mapped error or the raw exception."""
    hinted = getattr(exc, "retry_after_seconds", None)
    if isinstance(hinted, int) and hinted >= 0:
        return hinted
    classified = classify_upstream_error(exc)
    if classified is None:
        return None
    return classified.retry_after_seconds


def _upstream_retry_delay_seconds(
    attempt: int,
    retry_after_seconds: Optional[int] = None,
) -> float:
    """Exponential backoff plus jitter, raised to a capped Retry-After hint.

    Args:
        attempt: Zero-based index of the failure that just happened.
        retry_after_seconds: Provider Retry-After when the exception
            exposed one. Honored up to ``_UPSTREAM_RETRY_AFTER_CAP_SECONDS``.

    Returns:
        Seconds to wait before the next attempt.
    """
    base = _upstream_retry_base_seconds()
    backoff = (base * (2**attempt)) + random.uniform(0, base)
    if retry_after_seconds is None:
        return backoff
    hinted = min(
        float(max(retry_after_seconds, 0)), _upstream_retry_after_cap_seconds()
    )
    return max(backoff, hinted)


def _sleep_before_upstream_retry(seconds: float) -> None:
    """Sleep hook tests can patch without freezing the suite."""
    time.sleep(seconds)


_PassthroughResultT = TypeVar("_PassthroughResultT")


class _FirstUseRefusedError(Exception):
    """A new release refused before its row or binding was written."""

    def __init__(self, ai_model: GatewayModel, error: ModelGatewayAPIError) -> None:
        super().__init__(error.message)
        self.ai_model = ai_model
        self.error = error


class _AnthropicPassthroughRejectionError(Exception):
    """An Anthropic OAuth passthrough attempt answered with HTTP >= 400.

    Carries the raw rejection (status, body, headers) so the retry loop can
    decide before the error is normalized; normalization may raise an admin
    alert, which only the final attempt is allowed to do. The upstream
    response is already closed when this is raised.
    """

    def __init__(self, status_code: int, body_text: str, headers: Any) -> None:
        self.status_code = status_code
        self.body_text = body_text
        self.headers = headers
        # ``classify_upstream_error`` reads Retry-After from ``response``.
        self.response = SimpleNamespace(headers=headers)
        _, message, error_type = _parse_anthropic_passthrough_error_body(
            status_code, body_text
        )
        self.message = message
        self.error_type = error_type
        super().__init__(message)


def _parse_anthropic_passthrough_error_body(
    status_code: Any, body_text: str
) -> tuple[int, str, Optional[str]]:
    """Normalize an Anthropic error status and pull message/type from its body.

    Args:
        status_code: Upstream HTTP status (coerced to a 4xx/5xx int).
        body_text: Raw upstream response body.

    Returns:
        Tuple of (status code, message, error type or None).
    """
    try:
        status = int(status_code)
    except (TypeError, ValueError):
        status = 502
    if status < 400 or status > 599:
        status = 502
    message = (body_text or "").strip() or "Anthropic upstream error"
    error_type: Optional[str] = None
    try:
        parsed = json.loads(body_text)
        error = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message") or message)
            raw_type = error.get("type")
            error_type = str(raw_type) if raw_type else None
    except (TypeError, ValueError):
        # Body is not JSON; fall back to the generic upstream message.
        pass
    return status, message, error_type


_ANTHROPIC_OAUTH_ENV_LOCK = threading.Lock()


@contextmanager
def _anthropic_oauth_environment(auth_token: str) -> Iterator[None]:
    """Force LiteLLM's Anthropic client to use OAuth, not ambient API keys."""
    with _ANTHROPIC_OAUTH_ENV_LOCK:
        previous_api_key = os.environ.pop("ANTHROPIC_API_KEY", None)
        previous_auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
        os.environ["ANTHROPIC_AUTH_TOKEN"] = auth_token
        try:
            yield
        finally:
            if previous_api_key is not None:
                os.environ["ANTHROPIC_API_KEY"] = previous_api_key
            if previous_auth_token is None:
                os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
            else:
                os.environ["ANTHROPIC_AUTH_TOKEN"] = previous_auth_token


class LiteLLMModelGatewayBackend:
    def completion(self, **kwargs: Any) -> Any:
        # extra_headers is the source of truth for Preloop branding.
        # LITELLM_USER_AGENT is set once at process startup.
        apply_preloop_client_headers(kwargs)
        # The gateway owns the bounded retry budget, including stream prefetch.
        # LiteLLM and its provider SDK must not multiply each owned attempt.
        kwargs["num_retries"] = 0
        kwargs["max_retries"] = 0
        anthropic_auth_token = kwargs.pop("_preloop_anthropic_auth_token", None)
        if anthropic_auth_token:
            with _anthropic_oauth_environment(str(anthropic_auth_token)):
                return model_call(litellm.completion, **kwargs)
        return model_call(litellm.completion, **kwargs)

    def embedding(self, **kwargs: Any) -> Any:
        """Call the upstream embeddings endpoint with the gateway's retry policy.

        Same branding and retry ownership as :meth:`completion`: the gateway
        owns the retry budget, so the SDK must not multiply each attempt.
        Subscription OAuth has no embeddings surface, so the Anthropic auth
        token branch has no counterpart here.
        """
        apply_preloop_client_headers(kwargs)
        kwargs["num_retries"] = 0
        kwargs["max_retries"] = 0
        observer = kwargs.pop("logger_fn", None)
        if observer is not None:
            from litellm.integrations.custom_logger import CustomLogger
            from litellm.utils import Rules, function_setup

            class WireObserver(CustomLogger):
                """Observe only this invocation's synchronous wire events."""

                def log_pre_api_call(
                    self, model: Any, messages: Any, kwargs: Dict[str, Any]
                ) -> None:
                    """Project controls before transport."""
                    observer(kwargs)

                def log_post_api_call(
                    self,
                    kwargs: Dict[str, Any],
                    response_obj: Any,
                    start_time: Any,
                    end_time: Any,
                ) -> None:
                    """Capture reported identity before response conversion."""
                    observer(kwargs)

            # The pinned embedding adapter loses its named logger_fn when it
            # initializes logging. Initialize the normal request logger once
            # and attach a per-request input observer, never a global callback.
            kwargs.setdefault("litellm_call_id", str(uuid.uuid4()))
            logging_obj, kwargs = function_setup(
                "embedding", Rules(), datetime.now(), is_async_call=False, **kwargs
            )
            logging_obj.dynamic_input_callbacks = [
                *(logging_obj.dynamic_input_callbacks or []),
                WireObserver(),
            ]
            kwargs["litellm_logging_obj"] = logging_obj
        call: Callable[..., Any] = litellm.embedding
        return model_call(call, **kwargs)


class _PrefetchedUpstreamStream:
    """Iterator over a prefetched upstream stream keeping the raw handle.

    ``_prefetch_upstream_stream`` used to return a bare ``chain`` iterator,
    which hid the underlying litellm ``CustomStreamWrapper``. The accounting
    path needs that wrapper after the stream is drained to recover the
    provider-reported cost fields litellm's transcode drops from the yielded
    chunks (issue #219), so the raw stream object is exposed as ``.raw``.
    """

    def __init__(self, iterator: Iterator[Any], *, raw: Any) -> None:
        self._iterator = iterator
        self.raw = raw
        self._closed = False

    def close(self) -> None:
        """Release an upstream connection when policy prevents stream iteration."""
        if not self._closed:
            self._closed = True
            OpenAIGatewayService._close_failed_upstream_stream(self.raw)

    def __iter__(self) -> "_PrefetchedUpstreamStream":
        return self

    def __next__(self) -> Any:
        return next(self._iterator)


class _PrefetchedPassthroughResponse:
    """Keep the first decoded body chunk and the original response together."""

    def __init__(
        self, response: httpx.Response, text: Iterator[str], hosted_call: Any = None
    ) -> None:
        self.raw = response
        self._text = text
        self.hosted_call = hosted_call

    def iter_text(self) -> Iterator[str]:
        return self._text

    def close(self) -> None:
        try:
            self.raw.close()
        finally:
            if self.hosted_call is not None:
                self.hosted_call.finish()


def get_model_gateway_backend(
    backend_name: Optional[str] = None,
) -> ModelGatewayBackend:
    normalized_backend_name = (
        (backend_name or settings.model_gateway_upstream_backend or "litellm")
        .strip()
        .lower()
    )
    if normalized_backend_name == "litellm":
        return LiteLLMModelGatewayBackend()
    raise ValueError(
        f"Unsupported model gateway upstream backend: {normalized_backend_name}"
    )


# Per-run session id (X-Preloop-Session-Id) validation. The rules live in
# ``agent_session_headers`` because every path that can turn a client-supplied
# value into part of a session key has to apply the same ones: the session id,
# an agent-native equivalent, and (since subagent lineage) a parent session id.


# Preserve only caller identity, never ingress credentials or proxy headers.
_RESPONSES_CLIENT_IDENTITY_LIMITS = {
    "user-agent": 512,
    "x-opencode-client": 256,
    "x-opencode-request": 256,
    "x-opencode-session": 256,
    "x-opencode-project": 256,
}


def _bounded_client_identity_headers(
    headers: Optional[Mapping[str, str]],
) -> Dict[str, str]:
    """Copy bounded printable HTTP identity fields without inventing values."""
    identity: Dict[str, str] = {}
    for name, value in (headers or {}).items():
        key = name.lower()
        limit = _RESPONSES_CLIENT_IDENTITY_LIMITS.get(key)
        if (
            limit is not None
            and isinstance(value, str)
            and 0 < len(value) <= limit
            and all(32 <= ord(character) <= 126 for character in value)
        ):
            identity["User-Agent" if key == "user-agent" else key] = value
    return identity


# Codex routing headers relayed to chatgpt.com/backend-api/codex (issue
# #1440). The Codex CLI says "ChatGPT derives cache affinity from the
# Responses session-id header" (openai/codex codex-rs/core/src/client.rs), and
# ``x-codex-turn-state`` is a sticky-routing token the upstream hands out and
# expects replayed within a turn. Dropping them loses prompt-cache affinity.
# Values are copied verbatim when bounded and printable; never invented.
_CODEX_ROUTING_HEADER_LIMITS = {
    "session-id": 256,
    "thread-id": 256,
    "x-client-request-id": 256,
    "x-codex-turn-state": 8192,
    "x-codex-window-id": 256,
    "x-codex-turn-metadata": 8192,
    "x-codex-parent-thread-id": 256,
    "x-openai-subagent": 256,
}
CODEX_TURN_STATE_HEADER = "x-codex-turn-state"
#: Account ``meta_data`` key overriding ``CODEX_UPSTREAM_WEBSOCKET`` (#1454).
CODEX_UPSTREAM_WS_ACCOUNT_SETTING = "codex_upstream_websocket"


def _bounded_header_value(value: Any, limit: int) -> Optional[str]:
    if (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and all(32 <= ord(character) <= 126 for character in value)
    ):
        return value
    return None


def _bounded_codex_routing_headers(
    headers: Optional[Mapping[str, str]],
) -> Dict[str, str]:
    """Copy the Codex session/turn routing headers the client actually sent."""
    routing: Dict[str, str] = {}
    for name, value in (headers or {}).items():
        key = name.lower()
        limit = _CODEX_ROUTING_HEADER_LIMITS.get(key)
        if limit is None:
            continue
        bounded = _bounded_header_value(value, limit)
        if bounded is not None:
            routing[key] = bounded
    return routing


#: Response header naming the runtime session a gateway request was
#: attributed to, so an adapter can post browser steps and artifacts to the
#: same session as its model turns (#1358).
RUNTIME_SESSION_ID_HEADER = "X-Preloop-Runtime-Session-Id"


def runtime_session_response_headers(service: Any) -> Dict[str, str]:
    """Return the attributed-session header for a served gateway request.

    Empty when the request was not attributed to a runtime session, so the
    header only appears on session-attributed responses.
    """
    value = getattr(service, "resolved_runtime_session_id", None)
    if isinstance(value, str) and value:
        return {RUNTIME_SESSION_ID_HEADER: value}
    return {}


#: Validate and normalize a client-supplied per-run session id: the trimmed id
#: when it is non-empty, within the length cap and on the safe charset,
#: otherwise ``None`` (caller falls back to the existing source-keyed
#: behavior). Kept under the historical private name so the many call sites
#: below, and any out-of-tree importer, read unchanged.
_normalize_client_session_id = normalize_session_id


# Claude Code stamps its OWN session id on every Anthropic request in two
# places: the ``X-Claude-Code-Session-Id`` header and the Anthropic-native
# ``metadata.user_id`` field, which carries a JSON *string* shaped like
# ``{"device_id": ..., "account_uuid": ..., "session_id": "<uuid>"}``. That
# ``session_id`` is Claude Code's real conversation id — it is the filename of
# the transcript at ``~/.claude/projects/<slug>/<session-uuid>.jsonl``.
#
# Without reading it, every Claude Code run on one machine keys to the same
# durable-credential principal and collapses into a single eternal runtime
# session, so a brand-new conversation appends onto an old session row. Reading
# it lets the existing per-run session keying (see ``_resolve_runtime_session``)
# give each real Claude Code session its own runtime session.
#
# The metadata blob is bounded before parsing so a hostile client cannot make us
# parse an unbounded string, and every failure mode degrades to ``None`` (the
# pre-existing source-keyed behavior) rather than raising.
_NATIVE_SESSION_METADATA_MAX_LEN = 4096


def _session_id_from_anthropic_metadata(
    payload: Optional[Dict[str, Any]],
) -> Optional[str]:
    """Extract the agent's own session id from an Anthropic ``metadata`` block.

    Args:
        payload: The Anthropic Messages request payload (may be ``None``).

    Returns:
        The client's native session id when the payload carries a parseable
        ``metadata.user_id`` JSON object containing a ``session_id`` that
        passes :func:`_normalize_client_session_id`; otherwise ``None``.
    """
    if not isinstance(payload, dict):
        return None
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        return None
    user_id = metadata.get("user_id")
    if not isinstance(user_id, str) or len(user_id) > _NATIVE_SESSION_METADATA_MAX_LEN:
        return None
    try:
        decoded = json.loads(user_id)
    except (ValueError, TypeError):
        return None
    if not isinstance(decoded, dict):
        return None
    return _normalize_client_session_id(decoded.get("session_id"))


# OpenAI split the old overloaded ``user`` field in two, and the split maps
# exactly onto Preloop's session problem: ``safety_identifier`` is the stable
# per-install PRINCIPAL, while ``prompt_cache_key`` is per-CONVERSATION (that is
# what makes prefix caching work at all). The OpenAI spec is explicit that
# ``prompt_cache_key`` "Replaces the ``user`` field" and that ``user`` is
# deprecated in its favour, so it is the closest thing the OpenAI wire has to a
# conversation-id standard — and because agents populate it for their own cache
# hit rate, they send it without being asked. Verified empirically: Codex sets it
# to its session uuid, OpenClaw sets it to its session id.
#
# It is a *cache* key and not an identity key, so it ranks BELOW an explicit
# X-Preloop-Session-Id and below a vendor-namespaced session header: an agent may
# legitimately share one key across conversations with identical prefixes or
# rotate it on compaction. It is a strong signal, not a guarantee.
def _session_id_from_openai_payload(
    payload: Optional[Dict[str, Any]],
) -> Optional[str]:
    """Extract a conversation id from an OpenAI-shaped request body.

    Args:
        payload: A chat-completions or Responses request payload (may be
            ``None``).

    Returns:
        The normalized ``prompt_cache_key`` when present and valid; otherwise
        ``None`` (caller falls back to source keying).
    """
    if not isinstance(payload, dict):
        return None
    return _normalize_client_session_id(payload.get("prompt_cache_key"))


_GatewayCallPurpose = Literal["gateway", "runtime_session_summary"]


def nearest_model_aliases(
    requested: str, aliases: List[str], limit: int = 3
) -> List[str]:
    """Return the configured aliases most like the requested model name.

    The model's own name counts for more than its provider prefix, so
    ``claude-sonnet-4`` finds ``anthropic/claude-sonnet-4-5``.

    Args:
        requested: The model name the client sent.
        aliases: Aliases the credential may use.
        limit: How many to return.

    Returns:
        Up to ``limit`` aliases, closest first.
    """
    wanted = requested.strip().lower()
    wanted_tail = wanted.rsplit("/", 1)[-1]

    def similarity(alias: str) -> float:
        lowered = alias.lower()
        return max(
            SequenceMatcher(None, wanted, lowered).ratio(),
            SequenceMatcher(None, wanted_tail, lowered.rsplit("/", 1)[-1]).ratio(),
        )

    unique = sorted(set(aliases))
    return sorted(unique, key=lambda alias: -similarity(alias))[:limit]


def _unusable_credentials_message(resolved: Any) -> str:
    """Say why a model's stored credential cannot serve this request.

    Args:
        resolved: The resolved credential, or ``None`` when there is none.

    Returns:
        One sentence naming the cause and the next step.
    """
    credential_type = getattr(resolved, "credential_type", None)
    if credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE and getattr(
        resolved, "value", None
    ):
        return (
            "This model uses a Claude subscription, which only Claude Code can "
            "use. Choose a model with an API key, or add an Anthropic API key "
            "model in the Preloop console."
        )
    return (
        "Model credentials are not configured. Add an API key to this model in "
        "the Preloop console."
    )


def _tool_settings_unavailable(
    provider: GatewayProvider, exc: Exception
) -> ModelGatewayAPIError:
    """Refuse a request whose disabled tools could not be determined.

    Args:
        provider: The protocol the client speaks.
        exc: The failure.

    Returns:
        A 503 that clients retry. Nothing was sent to the model.
    """
    logger.warning("Tool settings unavailable: error_type=%s", type(exc).__name__)
    return ModelGatewayAPIError(
        provider=provider,
        status_code=503,
        message="Preloop could not check which tools are turned off for this "
        "agent, so the request was not sent. Try again.",
        code="tool_settings_unavailable",
        retry_after_seconds=1,
    )


def _refresh_failure_error(
    provider: GatewayProvider, exc: CredentialRefreshError
) -> ModelGatewayAPIError:
    """Turn a failed subscription refresh into the answer an agent can act on.

    A rejected Claude grant needs a new sign-in, so it stays a 401. A rejected
    Codex grant is a 403: Codex answers every 401 by renewing its own login, and
    each renewal spends a single-use token without helping. A refresh that got
    no answer, was throttled, or waits for Claude Code to renew its own login
    says nothing about the sign-in: a 401 there makes an agent ask its user to
    log in again minutes after they enrolled, so it is a 503 worth retrying.

    Args:
        provider: The protocol the client speaks.
        exc: The refresh failure.

    Returns:
        The gateway error to raise.
    """
    retry_after = None
    error_type = ""
    if exc.claude_login_renewing or (exc.status_code is None and exc.code is None):
        status_code, retry_after = 503, 1 if exc.claude_login_renewing else 5
    elif exc.status_code == 429:
        status_code, retry_after = 503, 30
    elif exc.status_code is not None and exc.status_code >= 500:
        status_code = 502
    elif exc.provider == "openai":
        status_code = 403
        if provider != "gemini":
            error_type = "authentication_error"
    else:
        status_code = 401
    return ModelGatewayAPIError(
        provider=provider,
        status_code=status_code,
        message=exc.recovery_message(),
        error_type=error_type,
        code=exc.code,
        error_class=_refresh_failure_class(exc),
        retry_after_seconds=retry_after,
    )


def _refresh_failure_class(exc: CredentialRefreshError) -> Optional[str]:
    """Class a failed refresh, so the owner can be told a login has expired."""
    if exc.claude_login_renewing:
        return SUBSCRIPTION_RENEWING_ERROR
    if exc.claude_reconnect_required:
        return CLAUDE_SUBSCRIPTION_RECONNECT_ERROR
    if exc.code in TERMINAL_OAUTH_REFRESH_CODES:
        return SUBSCRIPTION_RECONNECT_ERROR
    return None


def checked_model_api_base(ai_model: Any, *, provider: str) -> Optional[str]:
    """Return the upstream base URL, or reject one the process would dial itself.

    Args:
        ai_model: Resolved gateway model.
        provider: Gateway protocol name for the client error.

    Returns:
        The configured base URL, or ``None`` when the provider default applies.

    Raises:
        ModelGatewayAPIError: The stored endpoint is localhost, loopback, or
            link-local. Status 400 so the call is not retried or paged as an
            upstream 502.
    """
    if getattr(ai_model, "endpoint_type", "direct") == "runner":
        raise ModelGatewayAPIError(
            provider=provider,
            status_code=400,
            message="Runner models support chat completions only",
        )
    api_base = model_api_base(ai_model)
    if not api_base:
        return None
    if not isinstance(api_base, str):
        # Only stored strings are dialed; non-string stand-ins pass through.
        return api_base
    from preloop.services.ai_model_provider import (
        ProviderValidationError,
        validate_gateway_api_endpoint,
    )

    try:
        validate_gateway_api_endpoint(api_base)
    except ProviderValidationError as exc:
        raise ModelGatewayAPIError(
            provider=provider,
            status_code=400,
            message=str(exc),
            error_type="invalid_request_error",
        ) from exc
    return api_base


def gateway_database_scope(operation: Callable[..., Any]) -> Callable[..., Any]:
    """Close an HTTP entry phase even if preparation fails before provider I/O."""

    @wraps(operation)
    def scoped(self: OpenAIGatewayService, *args: Any, **kwargs: Any) -> Any:
        self._live_request_id = None
        self._fallback = None
        masker = None
        streaming = False
        try:
            from preloop.models.crud.execution_credentials import for_execution

            key = getattr(self.auth_context, "api_key", None)
            context = getattr(key, "context_data", None)
            execution_id = (
                context.get("flow_execution_id") if isinstance(context, dict) else None
            )
            if execution_id:
                masker = for_execution(self.db, execution_id)
                self._execution_credential_masker = masker
                args = masker.mask(args)
                kwargs = masker.mask(kwargs)
            result = operation(self, *args, **kwargs)
            # An open stream still uses its agent hold and ends it itself.
            streaming = hasattr(result, "__next__")
            self.release_db_for_wait()
            return result
        except ModelGatewayAPIError as exc:
            if masker is not None:
                for name, value in vars(exc).items():
                    setattr(exc, name, masker.mask(value))
                exc.args = masker.mask(exc.args)
            raise
        finally:
            if not streaming:
                self._end_agent_hold()
            self._close_owned_db()

    return scoped


@dataclass(frozen=True)
class _RuntimeSessionSummaryJob:
    """One due summary, detached from the request that made it due.

    It holds the engine, scalar snapshots and trimmed excerpts: no session,
    ORM row or body of the request survives in the queue.
    """

    bind: Any
    auth_context: ModelGatewayAuthContext
    upstream_backend: Any
    budget_enforcer: Any
    gateway_attribution: Dict[str, Any]
    runtime_session_id: Any
    flow_id: Any
    flow_execution_id: Any
    latest_request: Optional[Dict[str, Any]]
    latest_response: Optional[Dict[str, Any]]
    observed_at: datetime

    def __call__(self) -> None:
        """Make the attempt with a service and sessions of the worker's own."""
        with Session(bind=self.bind) as binding:
            service = OpenAIGatewayService(
                binding,
                self.auth_context,
                upstream_backend=self.upstream_backend,
                budget_enforcer=self.budget_enforcer,
                skip_runtime_session_resolution=True,
                owns_db_session=True,
            )
        service.gateway_attribution = self.gateway_attribution or None
        try:
            service._run_runtime_session_summary(self)
        finally:
            service._close_owned_db()


class OpenAIGatewayService:
    """Service for Preloop's OpenAI-compatible gateway."""

    # __new__ construction (tests, factories) skips __init__. Default keeps
    # release_db_for_wait from crashing on a missing attribute.
    _owns_db_session: bool = False
    # The protocol the client speaks when it is not the one a request is
    # sent with. The Gemini service translates onto the OpenAI path.
    client_protocol: Optional[GatewayProvider] = None
    _claude_setup_token: bool = False
    _claude_copied_expiry_ms: Optional[int] = None
    # The agent hold this service last settled, what the open one covers in
    # input and output tokens, whether its request may have reached the
    # provider, and when that request must be over (monotonic seconds).
    _agent_reservation: Optional[uuid.UUID] = None
    _agent_ended: Optional[uuid.UUID] = None
    _agent_bound: tuple[int, int] = (0, 0)
    _agent_dispatched: bool = False
    _agent_deadline: Optional[float] = None
    # Service instances are scoped to one HTTP request, including its stream.
    _fallback: FallbackRequest | None = None
    _live_request_id: Optional[str] = None
    # Usage ``meta_data`` attribution set by the Anthropic router:
    # ``gateway_source``, ``client``, ``gateway_subject_id`` and
    # ``gateway_subject_email`` (see gateway_upstream_identity).
    gateway_attribution: Optional[Dict[str, Any]] = None
    # Usage purpose set by in-process Preloop callers (replay validation,
    # session optimization) on a service they own. Never derived from a
    # request body; see ``_client_usage_purpose``.
    trusted_usage_purpose: Optional[str] = None
    # Name of Preloop's own work on the usage row, for a call that belongs to
    # no agent: ``type``, ``id`` and ``name``. Set like the purpose above.
    trusted_usage_principal: Optional[Dict[str, str]] = None
    # Client ``anthropic-*`` request headers other than version/beta, relayed
    # verbatim on the Anthropic passthrough (no allowlist).
    extra_anthropic_headers: Optional[Dict[str, str]] = None
    # Upstream response headers relayed to Anthropic clients (see
    # ``_stash_forwardable_response_headers``).
    upstream_response_headers: Optional[Dict[str, str]] = None
    # ``time.monotonic()`` by which an optional summary call must have ended,
    # retries included. None for client traffic.
    _call_deadline: Optional[float] = None

    # Operator notes in the request in flight, until it is recorded.
    _carried_notes: Optional[operator_notes.GatewayNotes] = None

    def __init__(
        self,
        db: Session,
        auth_context: ModelGatewayAuthContext,
        upstream_backend: Optional[ModelGatewayBackend] = None,
        budget_enforcer: Optional[Any] = None,
        client_session_id: Optional[str] = None,
        skip_runtime_session_resolution: bool = False,
        owns_db_session: bool = False,
        client_identity_headers: Optional[Mapping[str, str]] = None,
        client_parent_session_id: Optional[str] = None,
        client_session_id_is_explicit: Optional[bool] = None,
        codex_routing_headers: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.private_review_pin: str | None = None
        self._owns_db_session = owns_db_session
        # The request dependency supplies a binding only. Every owned Session
        # is created, used and closed by the worker performing that DB phase.
        self._db_bind = db.get_bind() if owns_db_session else None
        self._db: Optional[Session] = None if owns_db_session else db
        self.auth_context = auth_context.snapshot() if owns_db_session else auth_context
        self._client_identity_headers = _bounded_client_identity_headers(
            client_identity_headers
        )
        # Codex routing headers default to the identity headers (/responses)
        # but can be supplied alone (/chat/completions) without enabling the
        # identity relay used by other passthroughs.
        self._codex_routing_headers = _bounded_codex_routing_headers(
            codex_routing_headers
            if codex_routing_headers is not None
            else client_identity_headers
        )
        # Upstream ``x-codex-turn-state`` from the last Codex call, relayed to
        # the client by the /responses endpoint so it can replay it.
        self.codex_turn_state: Optional[str] = None
        self.upstream_backend = upstream_backend or get_model_gateway_backend()
        self.budget_enforcer = budget_enforcer
        # Per-run session id supplied by the client (X-Preloop-Session-Id, or
        # an agent-native equivalent such as X-Claude-Code-Session-Id).
        # Validated/normalized once; invalid values fall back to source keying.
        self._client_session_id = _normalize_client_session_id(client_session_id)
        # Whether the request opted in explicitly with X-Preloop-Session-Id. The
        # HTTP ingress passes this flag separately, because the Anthropic
        # ingress reads Claude Code's vendor header without a principal-type
        # gate: only the operator header may opt a plain API key into a runtime
        # session. Body-level ids (prompt_cache_key / metadata.user_id) are
        # adopted later through _adopt_* and never touch this flag. Direct
        # construction (tests, factories) that does not separate the two keeps
        # the historical reading and treats a bound id as the explicit opt-in.
        if client_session_id_is_explicit is None:
            self._client_session_id_is_explicit = self._client_session_id is not None
        else:
            self._client_session_id_is_explicit = (
                bool(client_session_id_is_explicit)
                and self._client_session_id is not None
            )
        # Session that spawned this one, when the harness said so (OpenCode's
        # X-Parent-Session-Id, Claude Code's agent id). Same validation as the
        # session id, so a hostile value simply leaves the lineage unknown. It
        # is only meaningful next to a per-run session id of our own, and a
        # session is never its own parent.
        self._client_parent_session_id = _normalize_client_session_id(
            client_parent_session_id
        )
        if (
            self._client_session_id is None
            or self._client_parent_session_id == self._client_session_id
        ):
            self._client_parent_session_id = None
        self._resolved_runtime_session_id: Optional[str] = None
        self._resolved_runtime_session_attempted = skip_runtime_session_resolution
        self._last_context_optimization: Optional[ContextOptimizationStats] = None
        self._last_tools_meta: Optional[List[Dict[str, Any]]] = None
        # Names of tools the client sent as freeform Codex ``custom`` tools on
        # THIS request. Set when the request tools are translated, read when
        # the response output items are built, so the model's ``function_call``
        # can be rendered back as the ``custom_tool_call`` Codex requires (it
        # aborts the run on the function shape). Reset per request so a
        # translated turn never leaks into an untranslated one.
        self._codex_freeform_tool_names: Set[str] = set()
        # Alias -> (namespace or None, call name) from THIS request's MCP
        # declarations. Namespace clients need namespace + short name; flat
        # clients keep their declared name. Reset alongside the freeform set.
        self._codex_namespace_tool_aliases: Dict[str, Tuple[Optional[str], str]] = {}
        # Upstream credential type ("oauth" | "api_key" | "ambient") of the
        # credential used to call the provider on THIS request, captured at
        # resolution time and read into the usage row at log time. Powers
        # subscription-vs-API-key savings denomination. None when never
        # resolved (error paths, unknown provider) -> non-dollar fallback,
        # never a false dollar claim. Set at both credential-resolution
        # choke points; reset there per request to avoid stale carryover.
        self._last_upstream_credential_type: Optional[str] = None
        self._last_upstream_parameters: Dict[str, Any] = {}
        self._last_upstream_provider: Optional[str] = None
        self._last_upstream_generation_id: Optional[str] = None
        self._upstream_is_openrouter = False
        # Rate-limit headers observed on the LAST upstream response (success
        # or failure) for this request, parsed into a snapshot at the point
        # where the raw response/exception is still in hand and consumed
        # (then cleared) by _record_gateway_request. Only ever holds values
        # parsed from a real provider response (#136).
        self._last_rate_limit_snapshot: Optional[RateLimitSnapshot] = None
        # How many times the upstream call for THIS request had to be
        # retried after a transient provider failure. Accumulated by
        # _run_with_upstream_retries (a request can run more than one
        # upstream operation: the completion handshake and the stream open),
        # consumed and cleared by _record_gateway_request. A request can also
        # end WITHOUT reaching that recording (a terminal upstream error
        # propagating out before the usage row is written), so every request
        # entry point re-arms it through _begin_request_accounting: a stale
        # count can then never be misattributed to a later request served by
        # this instance.
        self._last_upstream_retry_count: int = 0
        # Per-request memo of the authorized model-id set for this principal.
        # Computed once from the account inventory on first use so listing,
        # alias resolution, and default selection all consume the same set.
        self._authorized_model_ids_cache: Optional[frozenset[str]] = None
        # Human-readable warning set when the requested model alias matched
        # more than one binding. Endpoints surface it to the caller (e.g. as
        # an X-Preloop-Warning response header) so a silent misroute like the
        # zai/glm-5.3 collision is visible at the client, not just in logs.
        self.alias_collision_warning: Optional[str] = None
        # Set when a flow-execution credential was served by a model row
        # other than the flow's bound ``ai_model_id``. Surfaced the same way.
        self.flow_model_warning: Optional[str] = None
        # Human-readable warning set when a configured budget could not be
        # enforced for this request (the model has no known price, so the
        # hard limit has nothing to compare against). Surfaced beside the
        # alias-collision warning so "your limit did not apply here" reaches
        # the caller instead of only the admin mailbox.
        self.budget_warning: Optional[str] = None
        # Usage row stashed until the ASGI body has been finished
        # (``GatewayStreamingResponse.on_complete``). None when the generator
        # is still mid-stream or recording already ran.
        self._deferred_stream_record: Optional[Callable[[], None]] = None
        # Id of the usage row written for the current request. Non-streaming
        # endpoints return it as ``X-Preloop-Usage-Id`` so an operator smoke
        # check can point at the exact row the Cost page counts.
        self.last_usage_id: Optional[str] = None
        # Stable identity for the CURRENT request, minted in
        # ``_begin_request_accounting`` and carried on both the
        # ``model_gateway_request_started`` event and the usage row's
        # ``model_gateway_call`` event.
        #
        # A live console used to pair the two by arrival order ("the last start
        # belongs to the next completion"), which is wrong the moment two
        # requests overlap — a parallel tool call plus the next model turn is
        # the normal case, not an edge case. Both events carry this id, so a
        # consumer can pair them exactly and an unmatched start is visible as
        # an unmatched start instead of silently retarding some other request.
        # It is deliberately NOT the ApiUsage primary key: the started event is
        # published before the usage row exists.
        self._gateway_request_id: Optional[str] = None
        self._strict_dispatches: review_privacy.StrictDispatches | None = None
        self._private_dispatches = 0
        self._first_model_response_at: Optional[str] = None

    @property
    def db(self) -> Session:
        """Return this worker's current unit, opening a fresh one when needed."""
        if self._db is None:
            self._db = Session(bind=self._db_bind, expire_on_commit=False)
        return self._db

    @db.setter
    def db(self, session: Session) -> None:
        """Support caller-owned construction and existing service factories."""
        self._db = session

    @property
    def response_warning(self) -> Optional[str]:
        """Every non-fatal warning this request produced, as one header value.

        The budget warning comes first because it is the money-significant one:
        the header is capped at 256 characters, and a collision warning carries
        model UUIDs that would push the budget sentence past the cap.

        Returns:
            The warnings joined with ``" | "``, or ``None`` when the request
            produced none. The OpenAI-namespace endpoints emit this as
            ``X-Preloop-Warning`` on both non-streaming and ``stream: true``
            responses: the ``stream_*`` methods resolve the model and run
            budget preflight before returning the body generator, so the
            value is final before any header is sent. A warning first raised
            mid-stream would not be delivered; none is today.
        """
        warnings = [
            warning
            for warning in (
                self.budget_warning,
                # Before the collision warning: it names a billing-relevant
                # model substitution and must survive the header length cap.
                self.flow_model_warning,
                self.alias_collision_warning,
            )
            if warning
        ]
        return " | ".join(warnings) if warnings else None

    def _close_owned_db(self) -> None:
        """Roll back unfinished work without allocating another Session."""
        if self._owns_db_session and self._db is not None:
            session, self._db = self._db, None
            session.close()

    def release_db_for_wait(self, ai_model: Optional[GatewayModel] = None) -> None:
        """Finish a worker-owned DB phase before provider, retry or stream waits.

        The next database phase gets a different Session. Model and auth values
        retained by HTTP stream callbacks are immutable snapshots. Internal
        caller-owned transactions remain untouched.
        """
        if self._owns_db_session and self._db is not None:
            session, self._db = self._db, None
            release_gateway_session(session)

    def _begin_request_accounting(self) -> None:
        """Re-arm per-request counters at the start of a gateway request.

        The upstream retry count is consumed and cleared when the usage row is
        written, but not every request gets that far: a terminal upstream
        failure can propagate out of the handler before
        ``_record_gateway_request`` runs. Clearing here makes the count
        request-scoped no matter how the previous request ended, so a rescued
        request can never lend its ``retried: n`` to the next one.
        """
        self._last_upstream_retry_count = 0
        self._last_upstream_parameters = {}
        self._last_upstream_provider = None
        self._last_upstream_generation_id = None
        self._upstream_is_openrouter = False
        self._last_alibaba_cache_mode = None
        self._codex_transport_meta = None
        self._context_input_estimate: Optional[int] = None
        self._context_preflight_signal: Optional[Dict[str, Any]] = None
        self.last_usage_id = None
        # A fresh identity for every request, including one that never reaches
        # usage recording. Re-arming here (rather than minting at first use)
        # keeps it request-scoped under the same discipline as the retry count.
        # A fallback after the live start belongs to the same client request.
        if not self._fallback or self._live_request_id is None:
            self._gateway_request_id = uuid.uuid4().hex
        self._agent_reservation: uuid.UUID | None = None
        self._agent_ended: uuid.UUID | None = None
        self._agent_bound = (0, 0)
        self._agent_dispatched = False
        self._agent_deadline: float | None = None
        self._model_denial: Optional[ModelDenial] = None
        self._agent_hosted_id: uuid.UUID | None = None
        self._agent_reported_tokens: tuple[int, int] | None = None
        self._agent_converted_response = False
        self._agent_native_stream_completed = False
        self._agent_usage: ReportedUsage | None = None
        self._agent_rates: Dict[str, Any] = {}
        self._strict_dispatches = None
        self._private_dispatches = 0
        self._first_model_response_at = None
        # Per-hop latency for runner-bound models (usage meta_data).
        self._request_perf_start = time.perf_counter()
        self._runner_timings: Optional[Dict[str, Any]] = None

    def _observe_first_model_response(self) -> None:
        """Remember the first upstream body event, independently of completion."""
        if self._first_model_response_at is None:
            self._first_model_response_at = datetime.now(timezone.utc).isoformat()

    def _adopt_native_session_id(self, payload: Optional[Dict[str, Any]]) -> None:
        """Adopt the agent's own session id from an Anthropic request payload.

        Claude Code never sends ``X-Preloop-Session-Id``; it identifies its
        conversation in ``metadata.user_id`` instead. Without this, every run on
        one machine shares the durable credential's single principal id and all
        traffic collapses onto one eternal runtime session, so a new Claude Code
        conversation appends onto a previous session's logs.

        An explicit ``X-Preloop-Session-Id`` always wins, and this is a no-op
        once the runtime session has been resolved for the request, so the
        session identity of an in-flight request can never change mid-call.
        Body ids stay gated on a runtime principal. Model content policy reads
        the same client session id, so a plain key's vendor id is not copied
        into the policy context.

        Args:
            payload: The Anthropic Messages request payload.
        """
        if self._client_session_id or self._resolved_runtime_session_attempted:
            return
        if not self._credential_has_runtime_principal():
            return
        native_session_id = _session_id_from_anthropic_metadata(payload)
        if native_session_id:
            self._client_session_id = native_session_id

    def _adopt_openai_native_session_id(
        self, payload: Optional[Dict[str, Any]]
    ) -> None:
        """Adopt a conversation id from an OpenAI-shaped request body.

        Mirrors :meth:`_adopt_native_session_id` for the OpenAI wire, where the
        body-level signal is ``prompt_cache_key`` rather than Anthropic's
        ``metadata.user_id``. Codex populates it with its session uuid on every
        request; OpenClaw populates it with its session id once the CLI stops
        stripping it (see ``agents_openclaw.go``).

        Precedence is unchanged and strictly additive: an explicit
        ``X-Preloop-Session-Id`` or a vendor-namespaced session header was
        already folded into ``self._client_session_id`` by the endpoint, so this
        only fires when nothing better arrived. It is a no-op once the runtime
        session has been resolved, so an in-flight request can never change
        identity mid-call.

        Args:
            payload: The OpenAI chat-completions or Responses request payload.
        """
        if self._client_session_id or self._resolved_runtime_session_attempted:
            return
        if not self._credential_has_runtime_principal():
            return
        native_session_id = _session_id_from_openai_payload(payload)
        if native_session_id:
            self._client_session_id = native_session_id

    def _credential_has_runtime_principal(self) -> bool:
        """Return whether this credential carries a runtime principal block.

        Plain console keys have empty or missing ``context_data``. Body-level
        session ids are only adopted for principal-bearing credentials, so
        they cannot opt a plain key into a runtime session.
        """
        return runtime_principal_type(self.auth_context) is not None

    def _runtime_session_idle_cutoff(self) -> Optional[datetime]:
        """Return the timestamp before which an idle session is considered over.

        Returns:
            A naive-UTC cutoff, or ``None`` when the closer is disabled.
        """
        try:
            idle_minutes = int(
                getattr(settings, "runtime_session_idle_timeout_minutes", 0) or 0
            )
        except (TypeError, ValueError):
            return None
        if idle_minutes <= 0:
            return None
        return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            minutes=idle_minutes
        )

    @staticmethod
    def _is_runtime_session_idle(session: Any, cutoff: Optional[datetime]) -> bool:
        """Report whether a runtime session has been silent past the cutoff.

        Args:
            session: A ``RuntimeSession`` row (or ``None``).
            cutoff: The idle cutoff from :meth:`_runtime_session_idle_cutoff`.

        Returns:
            ``True`` when the session's last observed activity predates the
            cutoff, so a new request should open a fresh session row.
        """
        if session is None or cutoff is None:
            return False
        observed_at = session.last_activity_at or session.started_at
        if observed_at is None:
            return False
        if observed_at.tzinfo is not None:
            observed_at = observed_at.astimezone(timezone.utc).replace(tzinfo=None)
        return observed_at < cutoff

    def _close_idle_runtime_session(self, session: Any, *, base_source_id: str) -> str:
        """End an idle runtime session and return the next generation's key.

        The stale row is stamped ``ended_at`` at its own last observed activity
        (not "now"), so its duration reflects when the agent actually stopped
        rather than when we happened to notice.

        Args:
            session: The idle ``RuntimeSession`` row.
            base_source_id: The principal's base source id, without any
                generation suffix.

        Returns:
            The source id the next generation should be keyed by.
        """
        ended_at = session.last_activity_at or session.started_at
        try:
            session.ended_at = ended_at
            self.db.add(session)
            from preloop.services.event_webhooks.emitters import emit_session_ended

            emit_session_ended(self.db, session, reason="idle")
            self.db.flush()
        except SQLAlchemyError:
            self.db.rollback()
            logger.warning("Failed to close idle runtime session")
            # Fall through: we still roll to a new generation. A stale row left
            # open is a cosmetic defect; continuing to append a brand-new
            # conversation onto it is the bug this closer exists to prevent.
        stamp = int((ended_at or datetime.now(timezone.utc)).timestamp())
        return f"{base_source_id}{IDLE_GENERATION_INFIX}{stamp}"

    def _resolve_parent_runtime_session_id(
        self,
        *,
        session_source_type: str,
        principal_source_id: str,
        runtime_principal: Dict[str, Any],
        observed_at: datetime,
    ) -> Optional[Any]:
        """Return the row id of the session that spawned this one, if any.

        The parent is keyed exactly as the parent's own turns key it, so the
        link resolves to a real ``runtime_session`` row instead of a free-text
        id nothing can join to. A subagent's first turn can reach us before the
        parent's next one, so a missing parent row is created rather than
        skipped: the parent's own turn then finds that row instead of racing
        into a second one.

        Args:
            session_source_type: The principal type, used as the source type.
            principal_source_id: The principal's key without any per-run
                suffix.
            runtime_principal: The credential's runtime-principal block.
            observed_at: This request's timestamp, used only when the parent
                row has to be created.

        Returns:
            The parent ``runtime_session`` id, or ``None`` when the harness
            supplied no lineage or the lookup failed. ``None`` is a normal
            answer and never fails the request.
        """
        if not self._client_parent_session_id:
            return None
        parent_source_id = f"{principal_source_id}:{self._client_parent_session_id}"
        try:
            parent = crud_runtime_session.get_by_source(
                self.db,
                account_id=str(self.auth_context.account_id),
                session_source_type=session_source_type,
                session_source_id=parent_source_id,
            )
            if parent is None:
                parent = crud_runtime_session.upsert_by_source(
                    self.db,
                    account_id=str(self.auth_context.account_id),
                    session_source_type=session_source_type,
                    session_source_id=parent_source_id,
                    runtime_principal_type=session_source_type,
                    runtime_principal_id=parent_source_id,
                    runtime_principal_name=runtime_principal.get("name"),
                    started_at=observed_at,
                    last_activity_at=observed_at,
                )
            return parent.id
        except SQLAlchemyError:
            self.db.rollback()
            logger.warning(
                "Failed to resolve parent runtime session for gateway request"
            )
        except Exception:
            logger.debug(
                "Failed to resolve parent runtime session for gateway request",
                exc_info=True,
            )
        return None

    def _resolve_runtime_session(self) -> Optional[str]:
        if self._resolved_runtime_session_attempted:
            return self._resolved_runtime_session_id

        self._resolved_runtime_session_attempted = True

        runtime_context = (
            (self.auth_context.api_key.context_data or {})
            if self.auth_context.api_key
            else {}
        )
        runtime_principal = runtime_context.get("runtime_principal") or {}
        runtime_session_id = runtime_context.get("runtime_session_id")

        if not runtime_session_id and runtime_principal:
            session_source_type = runtime_principal.get("type")
            session_source_id = runtime_principal.get("id")
            # The principal's own key, before any per-run suffix: a parent
            # session is keyed by it exactly as this request's session is.
            principal_source_id = session_source_id
            # A static custom-agent credential reuses one source id for every
            # request, collapsing per-run ROI into one eternal session. When the
            # client supplies a per-run id via X-Preloop-Session-Id, fold it into
            # the source id so each distinct run gets its own session row. Absent
            # or malformed headers leave the source id untouched (no regression).
            if session_source_type and session_source_id and self._client_session_id:
                session_source_id = f"{session_source_id}:{self._client_session_id}"
            elif session_source_type and session_source_id:
                # Plugin agents (Hermes, OpenClaw, Claude Code, ...) send gateway
                # traffic on a durable credential that carries no per-run id, so
                # plain source keying piles every run onto one base session and
                # the per-run sessions the runtime lifecycle creates (session
                # token mint) stay empty. Attribute usage to the principal's
                # current run session instead, so per-run ROI is real. We only
                # adopt a *suffixed* (per-run) session, never the base row, and
                # only while it is open; otherwise we fall through to source
                # keying below (unchanged behavior, e.g. custom agents that have
                # not minted a per-run session). Custom agents that pass
                # X-Preloop-Session-Id took the branch above and skip this.
                try:
                    latest_run = crud_runtime_session.get_latest_by_principal(
                        self.db,
                        account_id=str(self.auth_context.account_id),
                        principal_type=session_source_type,
                        principal_id=session_source_id,
                    )
                    if (
                        latest_run is not None
                        and latest_run.ended_at is None
                        and latest_run.session_source_id != session_source_id
                    ):
                        runtime_session_id = str(latest_run.id)
                except Exception:
                    logger.debug(
                        "Failed to resolve latest run session for principal",
                        exc_info=True,
                    )
            if not runtime_session_id and session_source_type and session_source_id:
                try:
                    if self._client_session_id:
                        # Natively identified: the agent told us which
                        # conversation this is, so the exact source key is
                        # authoritative and the idle closer must not interfere.
                        # A conversation that resumes after a long pause keeps
                        # its own id and correctly reattaches to its own row.
                        rs = crud_runtime_session.get_by_source(
                            self.db,
                            account_id=str(self.auth_context.account_id),
                            session_source_type=session_source_type,
                            for_execution=runtime_context.get("builtin_agent") is True,
                            session_source_id=session_source_id,
                        )
                    else:
                        # Signal-less: only the clock can bound this session.
                        rs = crud_runtime_session.get_latest_idle_generation(
                            self.db,
                            account_id=str(self.auth_context.account_id),
                            session_source_type=session_source_type,
                            session_source_id=session_source_id,
                        )
                        if self._is_runtime_session_idle(
                            rs, self._runtime_session_idle_cutoff()
                        ):
                            # Close the stale generation and roll to a new one,
                            # so the next conversation starts on a fresh row
                            # instead of appending to hours-old history. The old
                            # row keeps its own traffic; nothing is rewritten.
                            session_source_id = self._close_idle_runtime_session(
                                rs,
                                base_source_id=session_source_id,
                            )
                            rs = None
                    if rs is None or rs.ended_at is not None:
                        observed_at = datetime.now(timezone.utc)
                        rs = crud_runtime_session.upsert_by_source(
                            self.db,
                            account_id=str(self.auth_context.account_id),
                            session_source_type=session_source_type,
                            for_execution=runtime_context.get("builtin_agent") is True,
                            session_source_id=session_source_id,
                            runtime_principal_type=session_source_type,
                            runtime_principal_id=session_source_id,
                            runtime_principal_name=runtime_principal.get("name"),
                            started_at=observed_at,
                            last_activity_at=observed_at,
                            reopen_if_ended=True,
                            parent_session_id=self._resolve_parent_runtime_session_id(
                                session_source_type=session_source_type,
                                principal_source_id=principal_source_id,
                                runtime_principal=runtime_principal,
                                observed_at=observed_at,
                            ),
                        )
                    elif (
                        rs.parent_session_id is None and self._client_parent_session_id
                    ):
                        # Fill a NULL lineage the way hook ingest does: rows
                        # created before this column landed, and rows whose
                        # parent lookup failed transiently. Lineage stays
                        # write-once on top.
                        observed_at = datetime.now(timezone.utc)
                        parent_session_id = self._resolve_parent_runtime_session_id(
                            session_source_type=session_source_type,
                            principal_source_id=principal_source_id,
                            runtime_principal=runtime_principal,
                            observed_at=observed_at,
                        )
                        if parent_session_id is not None:
                            rs = crud_runtime_session.upsert_by_source(
                                self.db,
                                account_id=str(self.auth_context.account_id),
                                session_source_type=session_source_type,
                                for_execution=runtime_context.get("builtin_agent")
                                is True,
                                session_source_id=session_source_id,
                                parent_session_id=parent_session_id,
                            )
                    runtime_session_id = str(rs.id)
                except SQLAlchemyError as e:
                    self.db.rollback()
                    logger.warning(
                        "Failed to resolve runtime session for gateway request"
                    )
                except Exception as e:
                    logger.debug(
                        f"Failed to auto-upsert runtime session for gateway request: {e}",
                        exc_info=True,
                    )

        if (
            not runtime_session_id
            and not runtime_principal
            and self.auth_context.api_key is not None
            and self._client_session_id_is_explicit
            and self._client_session_id
        ):
            # A plain console-created key has no runtime principal, so without
            # this branch its traffic records priced usage with
            # ``runtime_session_id`` NULL and session drill-down, Optimize and
            # replay have nothing to attach to. Opt in per request and only on
            # an explicit X-Preloop-Session-Id (normalized into
            # ``self._client_session_id`` at construction): the account and key
            # id are part of the source key, so a caller-supplied id can never
            # adopt another key's or account's session. Vendor session headers
            # and body-level ids never set the explicit flag, and there is no
            # idle bucketing here -- an explicit id is authoritative.
            api_key_id = self.auth_context.api_key.id
            session_source_id = f"{api_key_id}:{self._client_session_id}"
            raw_name = getattr(self.auth_context.api_key, "name", None)
            principal_name = (
                raw_name if isinstance(raw_name, str) and raw_name.strip() else None
            )
            observed_at = datetime.now(timezone.utc)
            try:
                rs = crud_runtime_session.get_by_source(
                    self.db,
                    account_id=str(self.auth_context.account_id),
                    session_source_type="api_key",
                    session_source_id=session_source_id,
                )
                if rs is None or rs.ended_at is not None:
                    rs = crud_runtime_session.upsert_by_source(
                        self.db,
                        account_id=str(self.auth_context.account_id),
                        session_source_type="api_key",
                        session_source_id=session_source_id,
                        runtime_principal_type="api_key",
                        runtime_principal_id=str(api_key_id),
                        runtime_principal_name=principal_name,
                        started_at=observed_at,
                        last_activity_at=observed_at,
                        reopen_if_ended=True,
                    )
                runtime_session_id = str(rs.id)
            except IntegrityError:
                # A losing racer still attaches to the winner. The re-read is
                # its own try: an exception here is not caught by the sibling
                # handlers below, and callers assume resolution degrades.
                self.db.rollback()
                try:
                    rs = crud_runtime_session.get_by_source(
                        self.db,
                        account_id=str(self.auth_context.account_id),
                        session_source_type="api_key",
                        session_source_id=session_source_id,
                    )
                except SQLAlchemyError:
                    self.db.rollback()
                    logger.warning(
                        "Failed to resolve runtime session for plain gateway key"
                    )
                else:
                    if rs is not None and rs.ended_at is None:
                        runtime_session_id = str(rs.id)
                    else:
                        logger.warning(
                            "Failed to resolve runtime session for plain gateway key"
                        )
            except SQLAlchemyError:
                self.db.rollback()
                logger.warning(
                    "Failed to resolve runtime session for plain gateway key"
                )
            except Exception:
                logger.debug(
                    "Failed to auto-upsert runtime session for plain gateway key",
                    exc_info=True,
                )

        self._resolved_runtime_session_id = runtime_session_id
        return runtime_session_id

    @property
    def resolved_runtime_session_id(self) -> Optional[str]:
        """Runtime session this request was attributed to, if resolved yet.

        Reading it never triggers resolution: a route that did not attribute
        the request to a session (``count_tokens``, model listing) reports
        ``None``. The gateway routes return it as
        ``X-Preloop-Runtime-Session-Id`` (#1358).
        """
        return self._resolved_runtime_session_id

    def _lookup_client_runtime_session(self) -> tuple[Optional[str], bool]:
        """Find the session the gateway would use for this client key.

        Same keying as :meth:`_resolve_runtime_session` for an explicit
        client session id, without creating, reopening or closing anything:
        a session-pinned key returns its pinned session; a principal key
        looks up ``<principal>:<client id>``; a plain key looks up
        ``<api key id>:<client id>``. Idle generations are keyed without a
        client id and are therefore never matched. Every lookup is scoped
        to the caller's account. The second value permits creating a missing row.
        """
        api_key = self.auth_context.api_key
        if api_key is None or self._client_session_id is None:
            return None, False
        context = api_key.context_data or {}
        account = str(self.auth_context.account_id)
        principal = context.get("runtime_principal") or {}
        if context.get("builtin_agent") or not crud_runtime_session.ordinary_source(
            self.db, account, principal.get("type"), principal.get("id")
        ):
            return None, False
        pinned = context.get("runtime_session_id")
        if pinned:
            try:
                session_id = uuid.UUID(str(pinned))
            except ValueError:
                return None, False
            visible = crud_runtime_session.ordinary_id(self.db, account, session_id)
            return (str(session_id) if visible else None), False
        if principal:
            source_type = principal.get("type")
            source_id = principal.get("id")
            if not (source_type and source_id):
                return None, False
            source_id = f"{source_id}:{self._client_session_id}"
        else:
            source_type = "api_key"
            source_id = f"{api_key.id}:{self._client_session_id}"
        return crud_runtime_session.client_source(
            self.db, account_id=account, kind=source_type, identity=source_id
        )

    def resolve_client_runtime_session(
        self, *, create: bool
    ) -> Tuple[Optional[str], bool]:
        """Resolve the client session key to a runtime session id (#1358).

        Lets an adapter learn the session UUID before its first model call,
        so its browser steps and the gateway's model turns share one row.

        Args:
            create: Create the row exactly as the gateway would when no
                session exists yet.

        Returns:
            ``(runtime_session_id, created)``; the id is ``None`` when no
            session exists and ``create`` is false, or when the credential
            cannot own a session.
        """
        found, available = self._lookup_client_runtime_session()
        if found is not None or not create:
            return found, False
        if not available or not self._client_session_id_is_explicit:
            return None, False
        created_id = self._resolve_runtime_session()
        return created_id, created_id is not None

    def _resolve_managed_agent_id(self) -> Optional[str]:
        return resolve_managed_agent_id_for_context(self.db, self.auth_context)

    def _deliver_operator_notes(
        self,
        *,
        payload: Dict[str, Any],
        messages: List[Dict[str, Any]],
        protocol: str,
    ) -> None:
        """Put this conversation's operator notes into this outbound request.

        Called once per protocol entry point, straight after the request
        policy has run. That is the single place per protocol where the body
        is final, the runtime session and managed agent are resolved, and
        nothing has gone upstream yet, so the note lands at a turn boundary
        and never inside a tool result or mid-stream.

        Costs two indexed lookups when no note exists, which is almost always.
        """
        # Private reviews cover only the supplied text. Leave pending notes for
        # the ordinary conversation, even when both share an agent credential.
        if self.private_review_pin is not None:
            return
        key = self.auth_context.api_key
        context = (key.context_data or {}) if key else {}
        principal = context.get("runtime_principal") or {}
        execution_id = context.get("flow_execution_id")
        execution_target = (
            {"flow_execution_id": str(execution_id)}
            if execution_id
            and principal.get("type") == "flow_execution"
            and str(principal.get("id")) == str(execution_id)
            else {}
        )
        self._carried_notes = operator_notes.deliver_gateway_notes(
            self.db,
            account_id=str(self.auth_context.account_id),
            managed_agent_id=self._resolve_managed_agent_id(),
            runtime_session_id=self._resolve_runtime_session(),
            protocol=protocol,
            payload=payload,
            messages=messages,
            request_kind=classify_request(
                payload,
                claude_code=protocol == operator_notes.PROTOCOL_ANTHROPIC
                and self._is_claude_code_request(payload),
                has_parent_session=self._client_parent_session_id is not None,
            ),
            **execution_target,
        )

    def _is_claude_code_request(self, payload: Dict[str, Any]) -> bool:
        """Whether an Anthropic request says it comes from Claude Code."""
        client = (getattr(self, "gateway_attribution", None) or {}).get("client")
        return (
            client == CLIENT_CLAUDE_CODE
            or _session_id_from_anthropic_metadata(payload) is not None
        )

    def _settle_operator_notes(self, status_code: int) -> None:
        """Tell the note store how the request that carried its notes ended.

        A client that disconnected (499) says nothing about what the model
        read. Its notes stay claimed, and the conversation's next request
        repeats and settles them.
        """
        carried, self._carried_notes = self._carried_notes, None
        if not carried or status_code == 499:
            return
        operator_notes.settle_gateway_notes(
            self.db,
            account_id=str(self.auth_context.account_id),
            carried=carried,
            answered=status_code < 400,
        )

    def _emit_gateway_request_started(
        self,
        ai_model: GatewayModel,
        requested_model: Optional[str],
        request_payload: Dict[str, Any],
        endpoint_kind: str,
    ) -> None:
        from datetime import datetime, timezone
        from preloop.services.model_gateway_events import build_account_event
        from preloop.services.account_realtime import ACCOUNT_TOPIC_GATEWAY_ACTIVITY

        if isinstance(self._live_request_id, str) and self._fallback:
            return
        self._live_request_id = str(uuid4())
        runtime_session_id = self._resolve_runtime_session()
        managed_agent_id = self._resolve_managed_agent_id()

        # There may be no runtime session or usage row at request start.
        # Keep the authenticated links for the realtime delivery check.
        key = self.auth_context.api_key
        context = (key.context_data or {}) if key else {}
        if (
            not isinstance(context, dict)
            or context.get("builtin_agent")
            or context.get("conversation_id")
        ):
            return
        principal = context.get("runtime_principal") or {}
        if not isinstance(principal, dict):
            return
        execution = context.get("flow_execution_id")
        if principal.get("type") == "flow_execution":
            if not principal.get("id") or (
                execution and str(execution) != str(principal["id"])
            ):
                return
            execution = principal["id"]

        _emit_account_event_nonblocking(
            build_account_event(
                account_id=str(self.auth_context.account_id),
                topic=ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
                event_type="model_gateway_request_started",
                payload={
                    "request_id": self._live_request_id,
                    "status_code": 202,  # accepted, waiting
                    "outcome": "pending",
                    "duration": 0,
                    "estimated_cost": 0,
                    "model_alias": requested_model,
                    "managed_agent_id": managed_agent_id,
                    "total_tokens": 0,
                    # Correlation id shared with the completion event. Consumers
                    # must pair the two by this and never by arrival order.
                    "gateway_request_id": self._gateway_request_id,
                    "meta_data": {
                        "endpoint_kind": endpoint_kind,
                        "requested_model": requested_model,
                    },
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
                runtime_session_id=runtime_session_id
                or context.get("runtime_session_id"),
                execution_id=execution,
                flow_id=context.get("flow_id"),
            )
        )

    @gateway_database_scope
    def list_models(
        self, *, codex_client_version: Optional[str] = None
    ) -> Dict[str, Any]:
        """List gateway-enabled models available to this gateway principal.

        The inventory is the principal's authorized set
        (``compute_authorized_model_ids``: principal-bound rules and the
        configured-models default) further filtered by the ``allowed_models``
        of every governance scope, so a model picker never offers a model the
        gateway would refuse. Same rule as :meth:`list_anthropic_models`.
        """
        gateway_models = self._authorized_gateway_inventory(self._get_account_models())
        codex_models = None
        if (
            codex_client_version
            and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", codex_client_version)
            and resolve_managed_agent_id_for_context(self.db, self.auth_context)
        ):
            template = self._codex_subscription_template(gateway_models)
            if template is not None:
                from preloop.services.codex_discovery import fetch_codex_catalog

                secret_id = template.credentials_secret_id
                credentials = self._resolve_openai_codex_credentials(template)
                self.release_db_for_wait()
                upstream_models = fetch_codex_catalog(
                    codex_client_version,
                    str(credentials.value),
                    str((credentials.payload or {})["account_id"]),
                )
                # Re-read bindings and account authorization after provider I/O.
                self._authorized_model_ids_cache = None
                account_models = self._get_account_models()
                gateway_models = self._authorized_gateway_inventory(account_models)
                current_template = self._codex_subscription_template(gateway_models)
                if (
                    current_template is None
                    or current_template.credentials_secret_id != secret_id
                ):
                    raise ModelGatewayAPIError(
                        provider="openai",
                        status_code=403,
                        message="The Codex subscription binding changed",
                        code="codex_catalog_binding_changed",
                    )
                codex_models = self._filter_codex_catalog(
                    upstream_models, current_template, gateway_models, account_models
                )
        policies = self._subject_model_policies()
        data = [
            {
                "id": alias,
                "object": "model",
                "created": int(ai_model.created_at.timestamp())
                if ai_model.created_at
                else 0,
                "owned_by": "preloop",
            }
            for ai_model, alias in gateway_models
            if self._policies_permit(ai_model, policies)
        ]
        payload = {
            "object": "list",
            "data": data,
            "models": data if codex_models is None else codex_models,
        }
        try:
            from preloop.services.otel_export import emit_list_models

            emit_list_models(
                account_id=(
                    str(self.auth_context.account_id)
                    if self.auth_context.user
                    else None
                )
            )
        except Exception:
            logger.debug("OTLP list_models export failed", exc_info=True)
        return payload

    def _authorized_gateway_inventory(
        self, account_models: List[models.AIModel]
    ) -> List[tuple[models.AIModel, str]]:
        authorized_ids = self._authorized_model_ids(account_models)
        inventory = []
        for model in account_models:
            if str(model.id) in authorized_ids:
                runtime = resolve_ai_model_runtime(model)
                if runtime.model_gateway_enabled and runtime.model_gateway_model_alias:
                    inventory.append((model, runtime.model_gateway_model_alias))
        return inventory

    def _filter_codex_catalog(
        self,
        upstream_models: List[Dict[str, Any]],
        template: models.AIModel,
        gateway_models: List[tuple[models.AIModel, str]],
        account_models: List[models.AIModel],
    ) -> List[Dict[str, Any]]:
        """Return Codex metadata for the agent's bound subscription and policy."""
        from preloop.plugins.account_hooks import (
            ACTION_MODEL_INVOKE,
            AuthorizationContext,
            authorize,
        )

        policies = self._subject_model_policies()
        # A registered row excluded by binding or account authorization
        # cannot reappear through the prospective-model policy check.
        registered: Dict[str, List[tuple[models.AIModel, str]]] = {
            model.model_identifier: []
            for model in account_models
            if model.credentials_secret_id == template.credentials_secret_id
        }
        for model, alias in gateway_models:
            if model.credentials_secret_id == template.credentials_secret_id:
                registered[model.model_identifier].append((model, alias))
        bound_model_id = self._flow_bound_model_id()

        def resolve_selector(selector: str) -> Optional[models.AIModel]:
            spellings, suffix = self._gateway_request_spellings(selector)
            candidates = self._matching_gateway_aliases(
                spellings, suffix, gateway_models
            )
            return (
                self._preferred_alias_candidate(candidates, bound_model_id)
                if candidates
                else None
            )

        result = []
        for entry in upstream_models:
            slug = entry.get("slug")
            if (
                not isinstance(slug, str)
                or not re.fullmatch(r"[a-zA-Z0-9][-a-zA-Z0-9._]{0,127}", slug)
                or self._codex_autoregister_identifier(slug) is None
            ):
                continue
            routed = resolve_selector(slug)
            if slug in registered:
                for model, alias in registered[slug]:
                    if not self._policies_permit(model, policies):
                        continue
                    if routed is model:
                        result.append(entry)
                    else:
                        # Keep upstream metadata but make the selector resolve
                        # to this credential even when an alias is shadowed.
                        selector = (
                            alias if resolve_selector(alias) is model else str(model.id)
                        )
                        result.append({**entry, "slug": selector})
                    break
                continue
            if (
                routed is not None
                or not settings.model_gateway_codex_family_autoregister_enabled
            ):
                continue
            # A first-use model has no registry id yet. Use the same name and
            # wire identity as its prospective gateway row for policy matching.
            alias = f"openai/{slug}"
            prospective = models.AIModel(
                account_id=self.auth_context.account_id,
                name=f"Codex CLI {alias}",
                provider_name="openai-codex",
                model_identifier=slug,
                credentials_secret_id=template.credentials_secret_id,
                meta_data={"gateway": {"enabled": True, "model_alias": alias}},
            )
            if (
                self._first_use_decision(prospective, slug).allowed
                and authorize(
                    AuthorizationContext(
                        account_id=self.auth_context.account_id,
                        db=self.db,
                        user=self.auth_context.user,
                        principal=self.auth_context,
                    ),
                    ACTION_MODEL_INVOKE,
                    prospective,
                ).allowed
            ):
                result.append(entry)
        return result

    @gateway_database_scope
    def list_anthropic_models(self) -> Dict[str, Any]:
        """List models for ``GET /anthropic/v1/models`` in Anthropic's shape.

        Same inventory as :meth:`list_models`, further filtered by the
        ``allowed_models`` of every governance scope of this request (the
        gateway subject on a trusted upstream request, then the API key and
        its agent), so a model picker never offers a model the gateway
        would refuse.
        """
        policies = self._subject_model_policies()
        data: List[Dict[str, Any]] = []
        account_models = self._get_account_models()
        authorized_ids = self._authorized_model_ids(account_models)
        for ai_model in account_models:
            if str(ai_model.id) not in authorized_ids:
                continue
            if (
                self._seat_oauth_token() is not None
                and ai_model.provider_name.strip().lower() != "anthropic"
            ):
                continue
            runtime = resolve_ai_model_runtime(ai_model)
            alias = runtime.model_gateway_model_alias
            if not runtime.model_gateway_enabled or not alias:
                continue
            if not self._policies_permit(ai_model, policies):
                continue
            created_at = ai_model.created_at
            if created_at is not None and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            data.append(
                {
                    "type": "model",
                    "id": alias,
                    "display_name": ai_model.name or alias,
                    "created_at": (
                        created_at.isoformat().replace("+00:00", "Z")
                        if created_at is not None
                        else "1970-01-01T00:00:00Z"
                    ),
                }
            )
        return {
            "data": data,
            "has_more": False,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
        }

    def _subject_model_policies(self) -> List[ModelScopePolicy]:
        """Model rules of every governance scope of this request.

        Shared with the authorization chokepoint and the budget preflight, so
        listing, first use and enforcement read the same policy.
        """
        return collect_subject_model_policies(self.db, self.auth_context)

    @staticmethod
    def _policies_permit(
        ai_model: models.AIModel, policies: List[ModelScopePolicy]
    ) -> bool:
        """True when every scope permits ``ai_model`` (no scope = all)."""
        return (
            not policies
            or evaluate_policies(
                policies, ai_model, gateway_model_alias_candidates(ai_model)
            ).allowed
        )

    @gateway_database_scope
    @with_model_fallbacks
    def create_chat_completion(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Handle OpenAI-compatible chat completions."""
        self._begin_request_accounting()
        self._adopt_openai_native_session_id(payload)
        if payload.get("stream"):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="Use stream_chat_completion for stream=true",
            )

        model = self._resolve_requested_model(
            payload.get("model"),
            provider="openai",
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions",
            request_payload=payload,
        )
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="messages must be a non-empty list",
            )
        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="openai",
        )
        budget_result = self._check_request_budget(
            model,
            payload,
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions",
            started_at=started_at,
            gateway_provider="openai",
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "openai", detail)
            self._record_gateway_request(
                endpoint="/openai/v1/chat/completions",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="chat_completions",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial

        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="chat_completions",
            )
            enforce_request_policy(
                self,
                payload=payload,
                ai_model=model,
                messages=messages,
                provider="openai",
            )
            if self._fallback:
                self._fallback.preflight(self, model)
            self._deliver_operator_notes(
                payload=payload,
                messages=messages,
                protocol=operator_notes.PROTOCOL_OPENAI_CHAT,
            )
            if self._is_openai_codex_model(model):
                # Codex bypasses _call_litellm, so capture tools_meta here too
                # (T11 finding). Codex tools are not governance-stripped.
                self._capture_tools_meta(payload.get("tools"))
                raw_codex_response = self._create_openai_codex_response(
                    model,
                    self._build_openai_codex_payload_from_chat_completion(
                        payload=payload,
                        messages=messages,
                        ai_model=model,
                    ),
                )
                response_dict = self._codex_response_to_chat_completion_dict(
                    raw_codex_response
                )
            else:
                response = self._call_litellm(
                    model,
                    messages=messages,
                    payload=payload,
                    provider="openai",
                )
                response_dict = self._response_to_dict(response)
            assistant_content = self._extract_assistant_text(response_dict)
            enforce_response_policy(
                self,
                payload=payload,
                ai_model=model,
                response_text=canonical_response_text(response_dict),
                provider="openai",
            )
            usage = self._normalize_usage(
                response_dict.get("usage"),
                prompt_key="prompt_tokens",
                completion_key="completion_tokens",
                # Codex OAuth returns Responses-shaped ``output_tokens``.
                output_names=("completion_tokens", "output_tokens"),
            )
            assistant_message = {
                "role": "assistant",
                "content": assistant_content,
            }
            upstream_message = (response_dict.get("choices") or [{}])[0].get(
                "message"
            ) or {}
            if (
                (model.provider_name or "").strip().lower() == "qwen"
                and not is_openrouter_model(model)
                and isinstance(upstream_message.get("reasoning_content"), str)
            ):
                assistant_message["reasoning_content"] = upstream_message[
                    "reasoning_content"
                ]
            tool_calls = self._extract_tool_calls(response_dict)
            if tool_calls:
                assistant_message["tool_calls"] = tool_calls
            response_payload = {
                "id": response_dict.get("id", f"chatcmpl_{int(time.time())}"),
                "object": "chat.completion",
                "created": response_dict.get("created", int(time.time())),
                "model": payload.get("model")
                or resolve_ai_model_runtime(model).model_gateway_model_alias,
                "choices": [
                    {
                        "index": 0,
                        "message": assistant_message,
                        "finish_reason": (
                            "tool_calls"
                            if tool_calls
                            and (model.provider_name or "").strip().lower() == "qwen"
                            and not is_openrouter_model(model)
                            and self._extract_finish_reason(response_dict) == "stop"
                            else self._extract_finish_reason(response_dict)
                        ),
                    }
                ],
                "usage": usage,
            }
            self._record_gateway_request(
                endpoint="/openai/v1/chat/completions",
                method="POST",
                status_code=200,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=response_payload,
                upstream_response=response_dict,
                endpoint_kind="chat_completions",
                budget_result=budget_result,
                request_payload=payload,
            )
            return response_payload
        except ModelGatewayAPIError as exc:
            self._consider_fallback(model, exc)
            self._record_gateway_request(
                endpoint="/openai/v1/chat/completions",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="chat_completions",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

    @staticmethod
    def _responses_output_budget(
        model: GatewayModel, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Bound hosted reasoning turns before both billing and chat translation.

        Some hosted chat endpoints default to 1024 output tokens, which can
        be exhausted by reasoning alone. Never silently expand a caller's
        explicit cap, a model ceiling, or a native Responses request.
        """
        if (
            any(
                payload.get(key) is not None
                for key in ("max_tokens", "max_completion_tokens", "max_output_tokens")
            )
            or not str(getattr(model, "model_identifier", "")).startswith("deepseek-")
            # These provider routes always transcode; custom/OpenAI-shaped
            # routes can optimistically probe native Responses then fall back.
            or str(getattr(model, "provider_name", "")).lower()
            not in {"qwen", "dashscope"}
            or not alibaba_pricing.is_alibaba(model)
            or not model_billing_is_hosted(model)
            or should_use_responses_passthrough(model)
        ):
            return payload
        allowance = settings.gateway_hosted_reasoning_max_output_tokens
        limits = resolve_model_context_limits(
            model_identifier=model.model_identifier,
            provider_name=model.provider_name,
            model_parameters=model.model_parameters,
        )
        if limits.max_output_tokens is not None:
            allowance = min(allowance, limits.max_output_tokens)
        return {**payload, "max_output_tokens": allowance}

    @gateway_database_scope
    @with_model_fallbacks
    def create_response(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Handle OpenAI Responses API-compatible requests."""
        self._begin_request_accounting()
        self._adopt_openai_native_session_id(payload)
        if payload.get("stream"):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="Use stream_response for stream=true",
            )

        model = self._resolve_requested_model(
            payload.get("model"),
            provider="openai",
            endpoint="/openai/v1/responses",
            endpoint_kind="responses",
            request_payload=payload,
        )
        payload = self._responses_output_budget(model, payload)
        messages = self._normalize_responses_input_recorded(
            payload, ai_model=model, endpoint_kind="responses"
        )
        payload = self._defer_codex_response_format(payload, messages)
        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/openai/v1/responses",
            endpoint_kind="responses",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="openai",
        )
        budget_result = self._check_request_budget(
            model,
            payload,
            endpoint="/openai/v1/responses",
            endpoint_kind="responses",
            started_at=started_at,
            gateway_provider="openai",
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "openai", detail)
            self._record_gateway_request(
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="responses",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial
        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="responses",
            )
            enforce_request_policy(
                self,
                payload=payload,
                ai_model=model,
                messages=messages,
                provider="openai",
            )
            if self._fallback:
                self._fallback.preflight(self, model)
            self._deliver_operator_notes(
                payload=payload,
                messages=messages,
                protocol=operator_notes.PROTOCOL_OPENAI_RESPONSES,
            )
            # A Responses request should leave Preloop as a Responses request
            # whenever the upstream can take one (#159). ``None`` back from the
            # passthrough means "this upstream has no /responses endpoint", so
            # the chat-completions transcode below still runs for the many
            # OpenAI-compatible upstreams that only implement chat completions.
            native_payload: Optional[Dict[str, Any]] = None
            response_dict: Optional[Dict[str, Any]] = None
            if self._is_openai_codex_model(model):
                # Codex bypasses _call_litellm (T11 finding); attribute here.
                self._capture_tools_meta(payload.get("tools"))
                response_dict = self._create_openai_codex_response(model, payload)
            elif should_use_responses_passthrough(model):
                native_payload = self._create_openai_responses_passthrough(
                    model, payload
                )
            if native_payload is None and response_dict is None:
                if self.private_review_pin is not None:
                    raise private_review.denied()
                response = self._call_litellm(
                    model,
                    messages=messages,
                    payload=payload,
                    provider="openai",
                )
                response_dict = self._response_to_dict(response)
            if native_payload is not None:
                # Forwarded verbatim: the client asked the Responses API and
                # gets the upstream's own Responses object back, reasoning
                # items and all.
                response_payload = native_payload
            else:
                response_payload = self._build_responses_api_payload(
                    ai_model=model,
                    requested_model=(
                        payload.get("model")
                        or resolve_ai_model_runtime(model).model_gateway_model_alias
                    ),
                    response_dict=response_dict or {},
                )
            enforce_response_policy(
                self,
                payload=payload,
                ai_model=model,
                response_text=canonical_response_text(response_payload),
                provider="openai",
            )
            self._record_gateway_request(
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=200,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=response_payload,
                # On the native path the upstream object IS the response, and
                # its ``usage`` (input_tokens/output_tokens) is what the
                # accounting layer must price.
                upstream_response=(
                    native_payload if native_payload is not None else response_dict
                ),
                endpoint_kind="responses",
                budget_result=budget_result,
                request_payload=payload,
            )
            return response_payload
        except ModelGatewayAPIError as exc:
            self._consider_fallback(model, exc)
            self._record_gateway_request(
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="responses",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

    @gateway_database_scope
    def create_embedding(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Handle OpenAI-compatible embeddings requests.

        Vectors are spend like any other model output: the call resolves and
        authorizes a model exactly as the completions routes do, passes the
        same kill-switch and budget preflight, and lands one usage row priced
        from the catalog. Embeddings have no stream and no tools, so the
        request is a single upstream call with no streaming counterpart.
        """
        if review_privacy.strict_context(self.auth_context) is not None:
            raise review_privacy.blocked()
        self._begin_request_accounting()
        if payload.get("stream"):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="The embeddings endpoint does not support stream=true",
            )

        model = self._resolve_requested_model(
            payload.get("model"),
            provider="openai",
            endpoint="/openai/v1/embeddings",
            endpoint_kind="embeddings",
            request_payload=payload,
        )
        embedding_input = payload.get("input")
        if embedding_input is None or (
            isinstance(embedding_input, (str, list)) and len(embedding_input) == 0
        ):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="input must be a non-empty string or list",
            )
        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/openai/v1/embeddings",
            endpoint_kind="embeddings",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="openai",
        )
        budget_result = self._check_request_budget(
            model,
            payload,
            endpoint="/openai/v1/embeddings",
            endpoint_kind="embeddings",
            started_at=started_at,
            gateway_provider="openai",
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "openai", detail)
            self._record_gateway_request(
                endpoint="/openai/v1/embeddings",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="embeddings",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial

        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="embeddings",
            )
            response = self._call_litellm_embedding(model, payload=payload)
            response_dict = self._response_to_dict(response)
            usage = self._normalize_usage(
                response_dict.get("usage"),
                prompt_key="prompt_tokens",
                completion_key="completion_tokens",
            )
            response_payload = {
                "object": "list",
                "data": self._embedding_data_items(response_dict),
                "model": payload.get("model")
                or resolve_ai_model_runtime(model).model_gateway_model_alias,
                "usage": usage,
            }
            self._record_gateway_request(
                endpoint="/openai/v1/embeddings",
                method="POST",
                status_code=200,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                # Recording, event emission and interaction indexing all read
                # this payload. The vectors are the one part of an embeddings
                # response that carries no accounting or debugging value and
                # would multiply the stored row size by the model's dimension
                # count, so they are summarized for the ledger while the
                # caller still receives them in full.
                response_payload=self._embedding_recording_payload(response_payload),
                upstream_response=response_dict,
                endpoint_kind="embeddings",
                budget_result=budget_result,
                request_payload=payload,
            )
            return response_payload
        except ModelGatewayAPIError as exc:
            self._record_gateway_request(
                endpoint="/openai/v1/embeddings",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="embeddings",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

    @staticmethod
    def _embedding_data_items(response_dict: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Return the upstream embedding objects in OpenAI's list shape.

        Args:
            response_dict: Upstream embeddings response as a plain dict.

        Returns:
            One ``{"object": "embedding", "index": n, "embedding": [...]}``
            entry per input, in upstream order. Upstream indexes are kept when
            present so callers can align vectors with their inputs.
        """
        items: List[Dict[str, Any]] = []
        raw_items = response_dict.get("data")
        for position, item in enumerate(
            raw_items if isinstance(raw_items, list) else []
        ):
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            items.append(
                {
                    "object": item.get("object") or "embedding",
                    "index": index if isinstance(index, int) else position,
                    "embedding": item.get("embedding"),
                }
            )
        return items

    @staticmethod
    def _embedding_recording_payload(
        response_payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Summarize an embeddings response for the accounting/event path.

        Keeps everything the ledger, events and search index need (model,
        usage, how many vectors of what width were returned) and drops the
        float arrays themselves.
        """
        summary = []
        for item in response_payload.get("data") or []:
            vector = item.get("embedding")
            summary.append(
                {
                    "object": item.get("object"),
                    "index": item.get("index"),
                    "dimensions": len(vector) if isinstance(vector, list) else None,
                }
            )
        return {
            "object": response_payload.get("object"),
            "model": response_payload.get("model"),
            "usage": response_payload.get("usage"),
            "embeddings": summary,
        }

    @gateway_database_scope
    @with_model_fallbacks
    def create_message(
        self,
        payload: Dict[str, Any],
        *,
        anthropic_version: Optional[str] = None,
        anthropic_beta: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle Anthropic Messages API-compatible requests."""
        self._begin_request_accounting()
        self._adopt_native_session_id(payload)
        if payload.get("stream"):
            raise ModelGatewayAPIError(
                provider="anthropic",
                status_code=400,
                message="Use stream_message for stream=true",
            )

        model = self._resolve_requested_model(
            payload.get("model"),
            provider="anthropic",
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages",
            request_payload=payload,
        )
        messages = self._normalize_anthropic_messages_input(payload)
        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="anthropic",
        )
        budget_result = self._check_request_budget(
            model,
            {**payload, "messages": messages},
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages",
            started_at=started_at,
            gateway_provider="anthropic",
            request_payload=payload,
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "anthropic", detail)
            self._record_gateway_request(
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="anthropic_messages",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial

        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="anthropic_messages",
            )
            enforce_request_policy(
                self,
                payload=payload,
                ai_model=model,
                messages=messages,
                provider="anthropic",
            )
            if self._fallback:
                self._fallback.preflight(self, model)
            self._deliver_operator_notes(
                payload=payload,
                messages=messages,
                protocol=operator_notes.PROTOCOL_ANTHROPIC,
            )
            oauth_token = self._anthropic_oauth_passthrough_token(model)
            if oauth_token is not None:
                # Subscription-OAuth: forward the client's Anthropic-native
                # payload verbatim (system blocks, cache_control, betas) —
                # the litellm transcode destroys the structure Anthropic
                # validates on OAuth traffic. See the passthrough section.
                url, headers, body = self._prepare_anthropic_passthrough(
                    ai_model=model,
                    payload=payload,
                    oauth_token=oauth_token,
                    anthropic_version=anthropic_version,
                    anthropic_beta=anthropic_beta,
                    stream=False,
                )
                response_payload = self._anthropic_oauth_passthrough_complete(
                    url=url, headers=headers, body=body, ai_model=model
                )
                upstream_usage = (
                    response_payload.get("usage")
                    if isinstance(response_payload.get("usage"), dict)
                    else {}
                )
                response_dict = {
                    "id": response_payload.get("id"),
                    "choices": [{"finish_reason": response_payload.get("stop_reason")}],
                    "usage": upstream_usage,
                }
            else:
                response = self._call_litellm(
                    model,
                    messages=messages,
                    payload=payload,
                    provider="anthropic",
                )
                response_dict = self._response_to_dict(response)
                assistant_text = self._extract_assistant_text(response_dict)
                usage = self._normalize_usage(
                    response_dict.get("usage"),
                    prompt_key="prompt_tokens",
                    completion_key="completion_tokens",
                    output_names=("completion_tokens", "output_tokens"),
                )
                response_payload = self._build_anthropic_message_payload(
                    response_id=response_dict.get("id", f"msg_{int(time.time())}"),
                    model_name=payload.get("model")
                    or resolve_ai_model_runtime(model).model_gateway_model_alias,
                    assistant_text=assistant_text,
                    stop_reason=self._to_anthropic_stop_reason(
                        self._extract_finish_reason(response_dict)
                    ),
                    usage=usage,
                    tool_calls=self._extract_tool_calls(response_dict),
                )
            enforce_response_policy(
                self,
                payload=payload,
                ai_model=model,
                response_text=canonical_response_text(response_payload),
                provider="anthropic",
            )
            self._record_gateway_request(
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=200,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=response_payload,
                upstream_response=response_dict,
                endpoint_kind="anthropic_messages",
                budget_result=budget_result,
                request_payload=payload,
            )
            return response_payload
        except ModelGatewayAPIError as exc:
            self._consider_fallback(model, exc)
            self._record_gateway_request(
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="anthropic_messages",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

    @gateway_database_scope
    def count_message_tokens(
        self,
        payload: Dict[str, Any],
        *,
        anthropic_version: Optional[str] = None,
        anthropic_beta: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle ``POST /anthropic/v1/messages/count_tokens``.

        Forwarded to the upstream Anthropic API when the resolved model is an
        Anthropic model with an API key or subscription-OAuth credential;
        otherwise answered with Preloop's preflight estimate. Token counting
        is free upstream, so no usage row is written and no budget is
        charged. Model authorization and the account kill switch still
        apply: a halted account forwards nothing upstream.
        """
        started_at = time.perf_counter()
        model = self._resolve_requested_model(
            payload.get("model"),
            provider="anthropic",
            endpoint="/anthropic/v1/messages/count_tokens",
            endpoint_kind="anthropic_count_tokens",
            request_payload=payload,
        )
        self._reject_if_gateway_halted(
            endpoint="/anthropic/v1/messages/count_tokens",
            endpoint_kind="anthropic_count_tokens",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="anthropic",
        )
        try:
            self._raise_if_model_not_allowed(model, payload)
        except ModelGatewayAPIError as exc:
            self._record_model_refusal(
                model,
                exc,
                requested_model=payload.get("model"),
                endpoint="/anthropic/v1/messages/count_tokens",
                endpoint_kind="anthropic_count_tokens",
                request_payload=payload,
                duration=time.perf_counter() - started_at,
            )
            raise
        upstream = self._anthropic_count_tokens_upstream(model)
        if upstream is None:
            estimate_payload = dict(payload)
            system = payload.get("system")
            if system:
                estimate_payload["instructions"] = (
                    system
                    if isinstance(system, str)
                    else ModelGatewayBudgetService._content_to_text(system)
                )
            return {
                "input_tokens": ModelGatewayBudgetService._estimate_input_tokens(
                    estimate_payload
                )
            }
        url, auth_headers = upstream
        body = dict(payload)
        body["model"] = self._passthrough_upstream_model_ref(
            model, payload.get("model")
        )
        headers: Dict[str, str] = {
            "content-type": "application/json",
            "accept": "application/json",
            "anthropic-version": (anthropic_version or "").strip()
            or ANTHROPIC_DEFAULT_API_VERSION,
            **auth_headers,
        }
        beta_flags = [
            flag.strip() for flag in (anthropic_beta or "").split(",") if flag.strip()
        ]
        if "authorization" in auth_headers and ANTHROPIC_OAUTH_BETA_FLAG not in (
            beta_flags
        ):
            beta_flags.insert(0, ANTHROPIC_OAUTH_BETA_FLAG)
        if beta_flags:
            headers["anthropic-beta"] = ",".join(beta_flags)
        for name, value in (self.extra_anthropic_headers or {}).items():
            headers.setdefault(name.lower(), value)
        self.release_db_for_wait()
        try:
            response = _anthropic_passthrough_http_client().post(
                url, headers=headers, json=body
            )
        except httpx.HTTPError as exc:
            raise ModelGatewayAPIError(
                provider="anthropic",
                status_code=502,
                message=f"Gateway upstream error: {exc}",
            ) from exc
        try:
            self._stash_forwardable_response_headers(response.headers)
            if response.status_code >= 400:
                raise self._anthropic_passthrough_upstream_error(
                    response.status_code,
                    response.text,
                    ai_model=model,
                    setup_token=self._claude_setup_token,
                    copied_expiry_ms=self._claude_copied_expiry_ms,
                )
            try:
                result = response.json()
            except ValueError as exc:
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=502,
                    message="Gateway upstream error: invalid JSON from upstream",
                ) from exc
            if not isinstance(result, dict):
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=502,
                    message="Gateway upstream error: unexpected upstream response",
                )
            return result
        finally:
            response.close()

    def _raise_if_model_not_allowed(
        self, ai_model: GatewayModel, payload: Dict[str, Any]
    ) -> None:
        """Apply the model rules without any budget check.

        Raises:
            ModelGatewayAPIError: 403 ``model_not_allowed`` when any scope
                does not permit the model.
        """
        requested = payload.get("model")
        decision = evaluate_policies(
            self._subject_model_policies(),
            ai_model,
            ModelGatewayBudgetService._governed_model_spellings(ai_model, payload),
        )
        if not decision.allowed:
            raise self._model_refusal(ai_model, requested, decision, "anthropic")
        self._note_followed_release(ai_model, requested, decision)

    def _model_refusal(
        self,
        ai_model: GatewayModel,
        requested_model: Optional[str],
        decision: ModelDecision,
        provider: GatewayProvider,
    ) -> ModelGatewayAPIError:
        """Build the client error for a refused model and keep its reason."""
        denial = build_model_denial(
            self.db, self.auth_context, ai_model, requested_model, decision
        )
        self._model_denial = denial
        return ModelGatewayAPIError(
            provider=provider,
            status_code=403,
            message=denial.message,
            code=MODEL_NOT_ALLOWED_ERROR_CODE,
            reason=denial.reason,
            allowed_models=denial.allowed_models,
        )

    def _note_followed_release(
        self,
        ai_model: GatewayModel,
        requested_model: Optional[str],
        decision: Optional[ModelDecision],
    ) -> None:
        """Date and audit an agent's first use of a release nobody listed."""
        if decision is None or decision.reason != REASON_NEWER_RELEASE:
            return
        agent_id = resolve_managed_agent_id_for_context(self.db, self.auth_context)
        if (
            agent_id is None
            or ai_model.id is None
            or not bind_admitted_release(
                self.db, self.auth_context, agent_id=agent_id, ai_model=ai_model
            )
        ):
            return
        audit_admitted_release(
            self.db,
            self.auth_context,
            agent_id=agent_id,
            ai_model=ai_model,
            requested_model=requested_model,
            via_entry=decision.via_entry,
        )

    def _anthropic_count_tokens_upstream(
        self, ai_model: GatewayModel
    ) -> Optional[tuple[str, Dict[str, str]]]:
        """Return the upstream count_tokens URL and auth headers, if any.

        Args:
            ai_model: The resolved gateway model.

        Returns:
            ``(url, auth_headers)`` for an Anthropic model with a usable
            credential, or ``None`` when the count must be estimated.
        """
        if (ai_model.provider_name or "").strip().lower() != "anthropic":
            return None
        oauth_token = self._anthropic_oauth_passthrough_token(ai_model)
        base_url = self._anthropic_passthrough_base_url(ai_model)
        if base_url.endswith("/v1"):
            base_url = base_url[: -len("/v1")]
        url = f"{base_url}/v1/messages/count_tokens"
        if oauth_token is not None:
            return url, {"authorization": f"Bearer {oauth_token}"}
        credential_model = (
            self._model_for_credentials(ai_model) if self._owns_db_session else ai_model
        )
        try:
            resolved = get_secret_service().resolve_ai_model_credentials(
                credential_model, db=self.db
            )
        except Exception:  # noqa: BLE001 - fall back to the local estimate
            logger.debug("count_tokens credential resolution failed", exc_info=True)
            return None
        if (
            resolved is None
            or resolved.credential_type != "api_key"
            or not resolved.value
        ):
            return None
        return url, {"x-api-key": str(resolved.value)}

    @gateway_database_scope
    @with_model_fallbacks
    def stream_message(
        self,
        payload: Dict[str, Any],
        *,
        anthropic_version: Optional[str] = None,
        anthropic_beta: Optional[str] = None,
    ) -> Iterator[str]:
        """Handle streaming Anthropic Messages API-compatible requests."""
        self._begin_request_accounting()
        self._adopt_native_session_id(payload)
        model = self._resolve_requested_model(
            payload.get("model"),
            provider="anthropic",
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages_stream",
            request_payload=payload,
        )
        messages = self._normalize_anthropic_messages_input(payload)
        budget_payload = {**payload, "messages": messages}
        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages_stream",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="anthropic",
        )
        budget_result = self._check_request_budget(
            model,
            budget_payload,
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages_stream",
            started_at=started_at,
            gateway_provider="anthropic",
            request_payload=payload,
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "anthropic", detail)
            self._record_gateway_request(
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="anthropic_messages_stream",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial

        passthrough_connection: Optional[
            tuple[httpx.Client, httpx.Response | _PrefetchedPassthroughResponse]
        ] = None
        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="anthropic_messages_stream",
            )
            enforce_request_policy(
                self,
                payload=payload,
                ai_model=model,
                messages=messages,
                provider="anthropic",
            )
            if self._fallback:
                self._fallback.preflight(self, model)
            self._deliver_operator_notes(
                payload=payload,
                messages=messages,
                protocol=operator_notes.PROTOCOL_ANTHROPIC,
            )
            oauth_token = self._anthropic_oauth_passthrough_token(model)
            if oauth_token is not None:
                # Subscription-OAuth: relay the Anthropic-native SSE stream
                # verbatim; see the passthrough section for rationale.
                url, headers, body = self._prepare_anthropic_passthrough(
                    ai_model=model,
                    payload=payload,
                    oauth_token=oauth_token,
                    anthropic_version=anthropic_version,
                    anthropic_beta=anthropic_beta,
                    stream=True,
                )
                passthrough_connection = self._open_anthropic_oauth_passthrough_stream(
                    url=url, headers=headers, body=body, ai_model=model
                )
            else:
                upstream_stream = self._open_upstream_stream(
                    model,
                    messages=messages,
                    payload=payload,
                    provider="anthropic",
                )
        except ModelGatewayAPIError as exc:
            self._consider_fallback(model, exc)
            self._record_gateway_request(
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="anthropic_messages_stream",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

        if passthrough_connection is not None:
            upstream_client, upstream_response = passthrough_connection
            return self._anthropic_passthrough_event_stream(
                upstream_client,
                upstream_response,
                ai_model=model,
                payload=payload,
                budget_result=budget_result,
                started_at=started_at,
            )

        requested_model = (
            payload.get("model")
            or resolve_ai_model_runtime(model).model_gateway_model_alias
        )

        def event_stream() -> Iterator[str]:
            assistant_parts: List[str] = []
            final_usage = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            final_usage_details: Dict[str, Any] = {}
            last_finish_reason: Optional[str] = None
            response_id: Optional[str] = None
            emitted_text_start = False
            emitted_text_stop = False
            recorded = False
            terminal_sent = False
            tool_call_states: Dict[int, Dict[str, Any]] = {}
            content_index = 0

            try:
                for chunk in upstream_stream:
                    chunk_dict = self._response_to_dict(chunk)
                    response_id = response_id or chunk_dict.get(
                        "id", f"msg_{int(time.time())}"
                    )
                    if chunk_dict.get("usage") is not None:
                        final_usage_details = self._merge_usage_dicts(
                            final_usage_details, chunk_dict.get("usage")
                        )
                        final_usage = self._normalize_usage(
                            final_usage_details,
                            prompt_key="prompt_tokens",
                            completion_key="completion_tokens",
                            output_names=("completion_tokens", "output_tokens"),
                        )
                    delta_text = self._extract_stream_delta_text(chunk_dict)
                    if delta_text:
                        if not emitted_text_start:
                            yield self._anthropic_sse_event(
                                "message_start",
                                {
                                    "type": "message_start",
                                    "message": self._build_anthropic_message_payload(
                                        response_id=response_id,
                                        model_name=requested_model,
                                        assistant_text="",
                                        stop_reason=None,
                                        usage=final_usage,
                                    ),
                                },
                            )
                            yield self._anthropic_sse_event(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": content_index,
                                    "content_block": {"type": "text", "text": ""},
                                },
                            )
                            emitted_text_start = True

                        assistant_parts.append(delta_text)
                        yield self._anthropic_sse_event(
                            "content_block_delta",
                            {
                                "type": "content_block_delta",
                                "index": content_index,
                                "delta": {"type": "text_delta", "text": delta_text},
                            },
                        )

                    for tool_delta in self._extract_stream_tool_call_deltas(chunk_dict):
                        if emitted_text_start and not emitted_text_stop:
                            yield self._anthropic_sse_event(
                                "content_block_stop",
                                {"type": "content_block_stop", "index": content_index},
                            )
                            content_index += 1
                            emitted_text_stop = True

                        index = int(tool_delta.get("index", 0) or 0)
                        state = tool_call_states.get(index)
                        if state is None:
                            if not emitted_text_start and not emitted_text_stop:
                                yield self._anthropic_sse_event(
                                    "message_start",
                                    {
                                        "type": "message_start",
                                        "message": self._build_anthropic_message_payload(
                                            response_id=response_id,
                                            model_name=requested_model,
                                            assistant_text="",
                                            stop_reason=None,
                                            usage=final_usage,
                                        ),
                                    },
                                )
                                emitted_text_start = True
                                emitted_text_stop = True

                            call_id = (
                                tool_delta.get("id") or f"call_{response_id}_{index}"
                            )
                            function_payload = tool_delta.get("function") or {}
                            state = {
                                "id": call_id,
                                "function": {
                                    "name": function_payload.get("name", ""),
                                    "arguments": "",
                                },
                                "content_index": content_index,
                            }
                            tool_call_states[index] = state
                            yield self._anthropic_sse_event(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": content_index,
                                    "content_block": {
                                        "type": "tool_use",
                                        "id": call_id,
                                        "name": state["function"]["name"],
                                        "input": {},
                                    },
                                },
                            )
                            content_index += 1

                        function_payload = tool_delta.get("function") or {}
                        if function_payload.get("name"):
                            state["function"]["name"] = function_payload["name"]
                        arguments_delta = function_payload.get("arguments")
                        if arguments_delta:
                            if isinstance(arguments_delta, dict):
                                arguments_delta = json.dumps(
                                    arguments_delta, ensure_ascii=False
                                )
                            elif isinstance(arguments_delta, str):
                                # LiteLLM sometimes calls str() on dictionary objects.
                                # Try to detect and fix this so we don't stream invalid JSON with single quotes.
                                try:
                                    import ast

                                    parsed = ast.literal_eval(arguments_delta)
                                    if isinstance(parsed, dict):
                                        arguments_delta = json.dumps(
                                            parsed, ensure_ascii=False
                                        )
                                except Exception:
                                    # Keep streaming if argument delta is not Python-literal JSON.
                                    pass

                            state["function"]["arguments"] += arguments_delta
                            yield self._anthropic_sse_event(
                                "content_block_delta",
                                {
                                    "type": "content_block_delta",
                                    "index": state["content_index"],
                                    "delta": {
                                        "type": "input_json_delta",
                                        "partial_json": arguments_delta,
                                    },
                                },
                            )

                    last_finish_reason = (
                        self._extract_finish_reason(chunk_dict) or last_finish_reason
                    )

                # Recover the OpenRouter usage-accounting cost fields litellm
                # drops from the transcoded chunks (#219).
                final_usage_details = self._merge_usage_dicts(
                    final_usage_details,
                    self._provider_cost_fields(upstream_stream),
                )

                response_id = response_id or f"msg_{int(time.time())}"
                if not emitted_text_start:
                    yield self._anthropic_sse_event(
                        "message_start",
                        {
                            "type": "message_start",
                            "message": self._build_anthropic_message_payload(
                                response_id=response_id,
                                model_name=requested_model,
                                assistant_text="",
                                stop_reason=None,
                                usage=final_usage,
                            ),
                        },
                    )
                    yield self._anthropic_sse_event(
                        "content_block_start",
                        {
                            "type": "content_block_start",
                            "index": content_index,
                            "content_block": {"type": "text", "text": ""},
                        },
                    )

                if not emitted_text_stop and not tool_call_states:
                    yield self._anthropic_sse_event(
                        "content_block_stop",
                        {"type": "content_block_stop", "index": content_index},
                    )

                for state in sorted(
                    tool_call_states.values(), key=lambda item: item["content_index"]
                ):
                    yield self._anthropic_sse_event(
                        "content_block_stop",
                        {
                            "type": "content_block_stop",
                            "index": state["content_index"],
                        },
                    )

                stop_reason = self._to_anthropic_stop_reason(last_finish_reason)

                final_tool_calls_payload = []
                for _, state in sorted(tool_call_states.items()):
                    final_tool_calls_payload.append(state)

                response_payload = self._build_anthropic_message_payload(
                    response_id=response_id,
                    model_name=requested_model,
                    assistant_text="".join(assistant_parts),
                    stop_reason=stop_reason,
                    usage=final_usage,
                    tool_calls=final_tool_calls_payload,
                )
                yield self._anthropic_sse_event(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {
                            "stop_reason": stop_reason,
                            "stop_sequence": None,
                        },
                        "usage": {
                            "output_tokens": final_usage["completion_tokens"],
                        },
                    },
                )
                # Terminal event first so usage bookkeeping cannot hold
                # message_stop on the client-visible stream. Mark complete
                # before the yield so a client close at message_stop records
                # 200 with captured usage, not 499/partial.
                terminal_sent = True
                self._defer_stream_record(
                    endpoint="/anthropic/v1/messages",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=model,
                    requested_model=payload.get("model"),
                    response_payload=response_payload,
                    upstream_response={
                        "id": response_id,
                        "choices": [{"finish_reason": last_finish_reason}],
                        "usage": final_usage_details,
                    },
                    endpoint_kind="anthropic_messages_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                    accumulated_output_text="".join(assistant_parts),
                )
                yield self._anthropic_sse_event(
                    "message_stop",
                    {"type": "message_stop"},
                )
            except Exception as exc:
                gateway_error = self._stream_error("anthropic", exc, ai_model=model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/anthropic/v1/messages",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=model,
                        requested_model=payload.get("model"),
                        response_payload=None,
                        upstream_response=None,
                        endpoint_kind="anthropic_messages_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                    )
                    recorded = True
                # Status 200 is already on the wire; emit an Anthropic-style
                # SSE error event instead of truncating silently (#109, #117).
                logger.warning(
                    "Gateway anthropic-messages stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(model, "provider_name", None),
                    payload.get("model"),
                    gateway_error.error_class,
                )
                yield self._anthropic_stream_error_event(exc, gateway_error)
            finally:
                # Client disconnect raises GeneratorExit (a BaseException) at the
                # paused yield, which the except above does not catch — so
                # already-consumed upstream tokens would go unbilled and let
                # cumulative budgets drift. Record a best-effort row here.
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/anthropic/v1/messages",
                        endpoint_kind="anthropic_messages_stream",
                        started_at=started_at,
                        ai_model=model,
                        payload=payload,
                        usage_details=final_usage_details or final_usage,
                        budget_result=budget_result,
                        accumulated_output_text="".join(assistant_parts),
                        stream_completed=terminal_sent,
                    )

        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=model,
                provider="anthropic",
            ),
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages_stream",
            started_at=started_at,
            ai_model=model,
            payload=payload,
            budget_result=budget_result,
            closes=(upstream_stream,),
        )

    @gateway_database_scope
    @with_model_fallbacks
    def stream_chat_completion(self, payload: Dict[str, Any]) -> Iterator[str]:
        """Handle streaming OpenAI-compatible chat completions."""
        self._begin_request_accounting()
        self._adopt_openai_native_session_id(payload)
        model = self._resolve_requested_model(
            payload.get("model"),
            provider="openai",
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions_stream",
            request_payload=payload,
        )
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="messages must be a non-empty list",
            )

        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions_stream",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="openai",
        )
        budget_result = self._check_request_budget(
            model,
            payload,
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions_stream",
            started_at=started_at,
            gateway_provider="openai",
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "openai", detail)
            self._record_gateway_request(
                endpoint="/openai/v1/chat/completions",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="chat_completions_stream",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial

        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="chat_completions_stream",
            )
            enforce_request_policy(
                self,
                payload=payload,
                ai_model=model,
                messages=messages,
                provider="openai",
            )
            if self._fallback:
                self._fallback.preflight(self, model)
            self._deliver_operator_notes(
                payload=payload,
                messages=messages,
                protocol=operator_notes.PROTOCOL_OPENAI_CHAT,
            )
            if self._is_openai_codex_model(model):
                # Codex bypasses _call_litellm (T11 finding); attribute here.
                self._capture_tools_meta(payload.get("tools"))
                return self._stream_openai_codex_chat_completion(
                    ai_model=model,
                    payload=payload,
                    messages=messages,
                    started_at=started_at,
                    budget_result=budget_result,
                )
            upstream_stream = self._open_upstream_stream(
                model,
                messages=messages,
                payload=payload,
                provider="openai",
            )
        except ModelGatewayAPIError as exc:
            self._consider_fallback(model, exc)
            self._record_gateway_request(
                endpoint="/openai/v1/chat/completions",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="chat_completions_stream",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

        requested_model = (
            payload.get("model")
            or resolve_ai_model_runtime(model).model_gateway_model_alias
        )

        client_included_usage = bool(
            (payload.get("stream_options") or {}).get("include_usage")
        )

        def event_stream() -> Iterator[str]:
            assistant_parts: List[str] = []
            final_usage = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            final_usage_details: Dict[str, Any] = {}
            last_finish_reason: Optional[str] = None
            response_id: Optional[str] = None
            created_at: Optional[int] = None
            recorded = False
            terminal_sent = False
            tool_call_states: Dict[int, Dict[str, Any]] = {}
            try:
                for chunk in upstream_stream:
                    chunk_dict = self._response_to_dict(chunk)
                    response_id = response_id or chunk_dict.get(
                        "id", f"chatcmpl_{int(time.time())}"
                    )
                    created_at = created_at or chunk_dict.get(
                        "created", int(time.time())
                    )
                    event_payload = self._normalize_chat_stream_chunk(
                        chunk_dict,
                        model_name=requested_model,
                        response_id=response_id,
                        created_at=created_at,
                    )
                    delta_text = self._extract_stream_delta_text(event_payload)
                    if delta_text:
                        assistant_parts.append(delta_text)
                    for tool_delta in self._extract_stream_tool_call_deltas(
                        event_payload
                    ):
                        index = int(tool_delta.get("index", 0) or 0)
                        state = tool_call_states.get(index)
                        if state is None:
                            state = {
                                "id": tool_delta.get("id")
                                or f"call_{response_id}_{index}",
                                "type": tool_delta.get("type") or "function",
                                "function": {"name": "", "arguments": ""},
                            }
                            tool_call_states[index] = state
                        elif tool_delta.get("id"):
                            state["id"] = tool_delta["id"]
                        if tool_delta.get("type"):
                            state["type"] = tool_delta["type"]

                        function_delta = tool_delta.get("function") or {}
                        if function_delta.get("name"):
                            state["function"]["name"] = function_delta["name"]
                        if function_delta.get("arguments"):
                            state["function"]["arguments"] += function_delta[
                                "arguments"
                            ]
                    # Model Studio can report stop with actual tool calls.
                    # Preserve the tool turn even when its final chunk has no
                    # tool delta of its own.
                    if (
                        (model.provider_name or "").strip().lower() == "qwen"
                        and not is_openrouter_model(model)
                        and tool_call_states
                    ):
                        for choice in event_payload.get("choices") or []:
                            if choice.get("finish_reason") == "stop":
                                choice["finish_reason"] = "tool_calls"
                    last_finish_reason = (
                        self._extract_finish_reason(event_payload) or last_finish_reason
                    )
                    if chunk_dict.get("usage") is not None:
                        final_usage_details = self._merge_usage_dicts(
                            final_usage_details, chunk_dict.get("usage")
                        )
                        final_usage = self._normalize_usage(
                            final_usage_details,
                            prompt_key="prompt_tokens",
                            completion_key="completion_tokens",
                        )
                        # The gateway always asks litellm for the final usage
                        # chunk (accounting). Clients that did not opt in via
                        # stream_options.include_usage must not receive the
                        # synthetic usage-only chunk.
                        if not client_included_usage and not (
                            delta_text
                            or self._extract_stream_tool_call_deltas(event_payload)
                            or self._extract_finish_reason(event_payload)
                        ):
                            continue
                    yield self._sse_event(event_payload)

                # Recover the OpenRouter usage-accounting cost fields litellm
                # drops from the transcoded chunks (#219).
                final_usage_details = self._merge_usage_dicts(
                    final_usage_details,
                    self._provider_cost_fields(upstream_stream),
                )

                assistant_message = {
                    "role": "assistant",
                    "content": "".join(assistant_parts),
                }
                tool_calls = [state for _, state in sorted(tool_call_states.items())]
                if tool_calls:
                    assistant_message["tool_calls"] = tool_calls
                response_payload = {
                    "id": response_id or f"chatcmpl_{int(time.time())}",
                    "object": "chat.completion",
                    "created": created_at or int(time.time()),
                    "model": requested_model,
                    "choices": [
                        {
                            "index": 0,
                            "message": assistant_message,
                            "finish_reason": last_finish_reason,
                        }
                    ],
                    "usage": final_usage,
                }
                # Terminal event first so usage bookkeeping cannot hold
                # [DONE] on the client-visible stream. Mark complete before
                # the yield so a client close at [DONE] records 200 with
                # captured usage, not 499/partial.
                terminal_sent = True
                self._defer_stream_record(
                    endpoint="/openai/v1/chat/completions",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=model,
                    requested_model=payload.get("model"),
                    response_payload=response_payload,
                    upstream_response={
                        **response_payload,
                        "usage": final_usage_details or response_payload.get("usage"),
                    },
                    endpoint_kind="chat_completions_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                    accumulated_output_text="".join(assistant_parts),
                )
                yield self._sse_done()
            except Exception as exc:
                gateway_error = self._stream_error("openai", exc, ai_model=model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/openai/v1/chat/completions",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=model,
                        requested_model=payload.get("model"),
                        response_payload=None,
                        upstream_response=None,
                        endpoint_kind="chat_completions_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                    )
                    recorded = True
                # The HTTP 200 status line is already committed once the ASGI
                # layer starts the stream, so re-raising here would hand the
                # client a silent, truncated body (#109). Emit a visible SSE
                # error event + [DONE] so clients can distinguish truncation
                # from completion (#117).
                logger.warning(
                    "Gateway chat-completions stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(model, "provider_name", None),
                    payload.get("model"),
                    gateway_error.error_class,
                )
                yield self._openai_stream_error_event(exc, gateway_error)
                yield self._sse_done()
            finally:
                # See stream_message: catch the client-disconnect GeneratorExit
                # so consumed tokens are still accounted.
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/openai/v1/chat/completions",
                        endpoint_kind="chat_completions_stream",
                        started_at=started_at,
                        ai_model=model,
                        payload=payload,
                        usage_details=final_usage_details or final_usage,
                        budget_result=budget_result,
                        accumulated_output_text="".join(assistant_parts),
                        stream_completed=terminal_sent,
                    )

        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=model,
                provider="openai",
            ),
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions_stream",
            started_at=started_at,
            ai_model=model,
            payload=payload,
            budget_result=budget_result,
            closes=(upstream_stream,),
        )

    @gateway_database_scope
    @with_model_fallbacks
    def stream_response(self, payload: Dict[str, Any]) -> Iterator[str]:
        """Handle streaming OpenAI Responses API-compatible requests."""
        self._begin_request_accounting()
        self._adopt_openai_native_session_id(payload)
        model = self._resolve_requested_model(
            payload.get("model"),
            provider="openai",
            endpoint="/openai/v1/responses",
            endpoint_kind="responses_stream",
            request_payload=payload,
        )
        payload = self._responses_output_budget(model, payload)
        messages = self._normalize_responses_input_recorded(
            payload, ai_model=model, endpoint_kind="responses_stream"
        )
        payload = self._defer_codex_response_format(payload, messages)
        started_at = time.perf_counter()
        self._reject_if_gateway_halted(
            endpoint="/openai/v1/responses",
            endpoint_kind="responses_stream",
            ai_model=model,
            requested_model=payload.get("model"),
            request_payload=payload,
            started_at=started_at,
            gateway_provider="openai",
        )
        budget_result = self._check_request_budget(
            model,
            payload,
            endpoint="/openai/v1/responses",
            endpoint_kind="responses_stream",
            started_at=started_at,
            gateway_provider="openai",
        )
        if budget_result and budget_result.hard_limit_exceeded:
            detail = self._budget_denial_detail(budget_result)
            denial = self._preflight_denial_error(budget_result, "openai", detail)
            self._record_gateway_request(
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=denial.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="responses_stream",
                budget_result=budget_result,
                error_detail=detail,
                request_payload=payload,
            )
            raise denial

        try:
            self._emit_gateway_request_started(
                ai_model=model,
                requested_model=payload.get("model"),
                request_payload=payload,
                endpoint_kind="responses_stream",
            )
            enforce_request_policy(
                self,
                payload=payload,
                ai_model=model,
                messages=messages,
                provider="openai",
            )
            if self._fallback:
                self._fallback.preflight(self, model)
            self._deliver_operator_notes(
                payload=payload,
                messages=messages,
                protocol=operator_notes.PROTOCOL_OPENAI_RESPONSES,
            )
            if self._is_openai_codex_model(model):
                # Codex bypasses _call_litellm (T11 finding); attribute here.
                self._capture_tools_meta(payload.get("tools"))
                return self._stream_openai_codex_response(
                    ai_model=model,
                    payload=payload,
                    started_at=started_at,
                    budget_result=budget_result,
                )
            if should_use_responses_passthrough(model):
                # Native relay: the client gets the upstream's own Responses
                # SSE sequence, not a re-synthesis of one (#159). ``None``
                # means the upstream has no /responses endpoint, so fall
                # through to the chat-completions transcode below.
                passthrough_response = self._open_openai_responses_passthrough_stream(
                    model, payload
                )
                if passthrough_response is not None:
                    return self._openai_responses_passthrough_event_stream(
                        passthrough_response,
                        ai_model=model,
                        payload=payload,
                        budget_result=budget_result,
                        started_at=started_at,
                    )
            upstream_stream = self._open_upstream_stream(
                model,
                messages=messages,
                payload=payload,
                provider="openai",
            )
        except ModelGatewayAPIError as exc:
            self._consider_fallback(model, exc)
            self._record_gateway_request(
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind="responses_stream",
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                budget_result=budget_result,
                request_payload=payload,
            )
            raise

        requested_model = (
            payload.get("model")
            or resolve_ai_model_runtime(model).model_gateway_model_alias
        )

        def event_stream() -> Iterator[str]:
            response_id = f"resp_{int(time.time())}"
            created_at = int(time.time())
            text_item_id = f"msg_{response_id}"
            assistant_parts: List[str] = []
            final_usage = self._responses_api_usage(
                None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            )
            final_usage_details: Dict[str, Any] = {}
            recorded = False
            terminal_sent = False
            text_output_index: Optional[int] = None
            output_items: List[Dict[str, Any]] = []
            tool_call_states: Dict[int, Dict[str, Any]] = {}
            reasoning_bridge = DeepSeekResponsesReasoning.for_model(
                model, self.auth_context.account_id
            )
            reasoning_buffer = StringIO()
            reasoning_bytes = 0
            upstream_finish_reason: Optional[str] = None
            upstream_response_id: Optional[str] = None
            reasoning_output_index: Optional[int] = None
            try:
                yield self._sse_event(
                    {
                        "type": "response.created",
                        "response": {
                            "id": response_id,
                            "object": "response",
                            "created_at": created_at,
                            "model": requested_model,
                            "status": "in_progress",
                        },
                    }
                )

                for chunk in upstream_stream:
                    chunk_dict = self._response_to_dict(chunk)
                    if isinstance(chunk_dict.get("id"), str):
                        upstream_response_id = chunk_dict["id"]
                    # Some upstreams (OpenRouter among them) report provider
                    # failures as an in-band `error` field on an otherwise
                    # well-formed chunk instead of failing the transport.
                    # Ignoring it used to fold such streams into a successful
                    # EMPTY `response.completed`, which Codex treats as a
                    # completed no-op turn and exits 0 without printing
                    # anything (staging executions 1ded95c8 / ffb122bd).
                    # Surface it as a stream error instead.
                    chunk_error = chunk_dict.get("error")
                    if chunk_error:
                        # Scrub before surfacing: upstream blobs can echo
                        # URLs and keys (same convention as _stream_error).
                        chunk_error_message = extract_upstream_error_detail(
                            json.dumps(chunk_error, default=str)
                        ).message
                        raise ModelGatewayAPIError(
                            provider="openai",
                            status_code=502,
                            message=(
                                "Upstream reported an in-stream error: "
                                f"{chunk_error_message}"
                            ),
                        )
                    choices = chunk_dict.get("choices") or []
                    if choices and choices[0].get("finish_reason"):
                        upstream_finish_reason = choices[0]["finish_reason"]
                    delta = (choices[0].get("delta") or {}) if choices else {}
                    reasoning_delta = delta.get("reasoning_content")
                    if (
                        reasoning_bridge is not None
                        and isinstance(reasoning_delta, str)
                        and reasoning_delta
                    ):
                        reasoning_bytes += len(reasoning_delta.encode("utf-8"))
                        if reasoning_bytes > MAX_REASONING_BUFFER_BYTES:
                            raise ModelGatewayAPIError(
                                provider="openai",
                                status_code=502,
                                code="reasoning_content_too_large",
                                message="Provider reasoning exceeds the supported buffer size.",
                            )
                        reasoning_buffer.write(reasoning_delta)
                        if reasoning_output_index is None:
                            reasoning_output_index = len(output_items)
                            item = {
                                "id": f"rs_{uuid4().hex}",
                                "type": "reasoning",
                                "status": "in_progress",
                                "summary": [],
                            }
                            output_items.append(item)
                            yield self._sse_event(
                                {
                                    "type": "response.output_item.added",
                                    "response_id": response_id,
                                    "output_index": reasoning_output_index,
                                    "item": item,
                                }
                            )
                    delta_text = self._extract_stream_delta_text(chunk_dict)
                    if delta_text:
                        if text_output_index is None:
                            text_output_index = len(output_items)
                            output_items.append(
                                {
                                    "id": text_item_id,
                                    "type": "message",
                                    "status": "in_progress",
                                    "role": "assistant",
                                    "content": [],
                                }
                            )
                            yield self._sse_event(
                                {
                                    "type": "response.output_item.added",
                                    "response_id": response_id,
                                    "output_index": text_output_index,
                                    "item": output_items[text_output_index],
                                }
                            )
                            yield self._sse_event(
                                {
                                    "type": "response.content_part.added",
                                    "item_id": text_item_id,
                                    "output_index": text_output_index,
                                    "content_index": 0,
                                    "part": {"type": "output_text", "text": ""},
                                }
                            )
                        assistant_parts.append(delta_text)
                        yield self._sse_event(
                            {
                                "type": "response.output_text.delta",
                                "item_id": text_item_id,
                                "output_index": text_output_index,
                                "content_index": 0,
                                "delta": delta_text,
                            }
                        )
                    for tool_delta in self._extract_stream_tool_call_deltas(chunk_dict):
                        index = int(tool_delta.get("index", 0) or 0)
                        state = tool_call_states.get(index)
                        if state is None:
                            call_id = (
                                tool_delta.get("id") or f"call_{response_id}_{index}"
                            )
                            item_id = f"fc_{response_id}_{index}"
                            state = {
                                "item": {
                                    "id": item_id,
                                    "type": "function_call",
                                    "status": "in_progress",
                                    "call_id": call_id,
                                    "name": "",
                                    "arguments": "",
                                },
                                "output_index": len(output_items),
                                # The item type depends on the tool NAME, which
                                # can arrive in a later chunk than the id. So
                                # the `output_item.added` event is deferred
                                # until the name is known: announcing a Codex
                                # freeform tool as `function_call` and
                                # correcting it later would make Codex abort.
                                "announced": False,
                                "arguments": "",
                            }
                            tool_call_states[index] = state
                            output_items.append(state["item"])
                        function_payload = tool_delta.get("function") or {}
                        if function_payload.get("name") and not state["announced"]:
                            state["item"]["name"] = function_payload["name"]
                        arguments_delta = function_payload.get("arguments")
                        if arguments_delta:
                            state["arguments"] += arguments_delta

                        name = state["item"]["name"]
                        is_freeform = name in self._codex_freeform_tool_names
                        if not state["announced"] and name:
                            if is_freeform:
                                # Codex freeform tools take raw text under
                                # `input`, not a JSON `arguments` string.
                                state["item"] = {
                                    "id": state["item"]["id"],
                                    "type": "custom_tool_call",
                                    "status": "in_progress",
                                    "call_id": state["item"]["call_id"],
                                    "name": name,
                                    "input": "",
                                }
                                output_items[state["output_index"]] = state["item"]
                            else:
                                # Restore the client's declared MCP shape before
                                # announcing the item, including dotted aliases.
                                state["item"] = restore_namespace_tool_calls(
                                    [state["item"]], self._codex_namespace_tool_aliases
                                )[0]
                                output_items[state["output_index"]] = state["item"]
                            state["announced"] = True
                            yield self._sse_event(
                                {
                                    "type": "response.output_item.added",
                                    "response_id": response_id,
                                    "output_index": state["output_index"],
                                    "item": state["item"],
                                }
                            )
                        if arguments_delta and state["announced"] and not is_freeform:
                            # Freeform tools emit no incremental deltas: the
                            # raw payload has to be unwrapped from the model's
                            # JSON envelope, which cannot be done on a partial
                            # string. The full value is sent at `.done` below.
                            state["item"]["arguments"] += arguments_delta
                            yield self._sse_event(
                                {
                                    "type": "response.function_call_arguments.delta",
                                    "item_id": state["item"]["id"],
                                    "output_index": state["output_index"],
                                    "delta": arguments_delta,
                                }
                            )
                    if chunk_dict.get("usage") is not None:
                        final_usage_details = self._merge_usage_dicts(
                            final_usage_details, chunk_dict.get("usage")
                        )
                        usage = self._normalize_usage(
                            final_usage_details,
                            prompt_key="prompt_tokens",
                            completion_key="completion_tokens",
                            output_names=("completion_tokens", "output_tokens"),
                        )
                        # Keep the cache/reasoning breakdown (#1472).
                        final_usage = self._responses_api_usage(
                            final_usage_details, usage
                        )

                # litellm's transcoded chunks never carry the OpenRouter
                # usage-accounting cost fields; recover them from the raw
                # stream so the persisted usage_details price the row (#219).
                final_usage_details = self._merge_usage_dicts(
                    final_usage_details,
                    self._provider_cost_fields(upstream_stream),
                )

                if not output_items or all(
                    item.get("type") == "reasoning" for item in output_items
                ):
                    # The upstream stream ended without a single output item:
                    # no text delta, no tool-call delta, nothing. A completed
                    # Responses stream whose `output` is empty is not a usable
                    # model turn — Codex renders nothing, makes no calls, and
                    # exits 0 as if the task were done (staging executions
                    # 1ded95c8 / ffb122bd: upstream billed 18,268 prompt /
                    # 0 completion tokens and the agent died silently, which
                    # the flow then failed as a missing success confirmation).
                    # Fail the stream loudly instead so the client retries or
                    # errors visibly; silent truncation is the #109/#117
                    # failure mode this path already guards against.
                    if upstream_finish_reason == "length":
                        raise ModelGatewayAPIError(
                            provider="openai",
                            status_code=502,
                            code="output_budget_exhausted",
                            message=(
                                "Upstream exhausted the output token budget before "
                                "producing text or tool calls. Increase the explicit "
                                "output limit or reduce reasoning effort; no review "
                                "or task completion was produced. "
                                f"Gateway request={self._gateway_request_id}; "
                                "effective upstream "
                                f"max_output_tokens={self._last_upstream_parameters.get('max_tokens', 'provider default')}; "
                                f"reasoning_effort={self._last_upstream_parameters.get('reasoning_effort', 'provider default')}."
                            ),
                        )
                    raise ModelGatewayAPIError(
                        provider="openai",
                        status_code=502,
                        message=(
                            "Upstream stream completed without any output "
                            "items (usage: "
                            f"{json.dumps(final_usage, default=str)})"
                        ),
                    )

                full_text = "".join(assistant_parts)
                output_incomplete = upstream_finish_reason == "length"
                output_status = "incomplete" if output_incomplete else "completed"
                if reasoning_bridge is not None and reasoning_output_index is not None:
                    reasoning_item = reasoning_bridge.output_item(
                        reasoning_buffer.getvalue(),
                        call_ids=[
                            str(state["item"]["call_id"])
                            for state in tool_call_states.values()
                        ],
                        assistant_text=full_text,
                        item_id=output_items[reasoning_output_index]["id"],
                    )
                    output_items[reasoning_output_index] = reasoning_item
                    yield self._sse_event(
                        {
                            "type": "response.output_item.done",
                            "output_index": reasoning_output_index,
                            "item": reasoning_item,
                        }
                    )
                if text_output_index is not None:
                    output_items[text_output_index] = {
                        "id": text_item_id,
                        "type": "message",
                        "status": output_status,
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": full_text}],
                    }
                    yield self._sse_event(
                        {
                            "type": "response.output_text.done",
                            "item_id": text_item_id,
                            "output_index": text_output_index,
                            "content_index": 0,
                            "text": full_text,
                        }
                    )
                    yield self._sse_event(
                        {
                            "type": "response.content_part.done",
                            "item_id": text_item_id,
                            "output_index": text_output_index,
                            "content_index": 0,
                            "part": {"type": "output_text", "text": full_text},
                        }
                    )
                    yield self._sse_event(
                        {
                            "type": "response.output_item.done",
                            "output_index": text_output_index,
                            "item": output_items[text_output_index],
                        }
                    )
                for state in sorted(
                    tool_call_states.values(), key=lambda item: item["output_index"]
                ):
                    if output_incomplete:
                        # Preserve partial arguments as evidence, but never
                        # dispatch a tool from an output-budget-truncated turn.
                        # Codex dispatches on output_item.done, not deltas.
                        state["item"]["status"] = "incomplete"
                        if state["item"]["type"] == "custom_tool_call":
                            state["item"]["input"] = state["arguments"]
                        else:
                            state["item"]["arguments"] = state["arguments"]
                        continue
                    if not state["announced"]:
                        # A tool call whose name never arrived. Announce it as
                        # it stands rather than dropping it silently.
                        state["item"]["arguments"] = state["arguments"]
                        state["announced"] = True
                        yield self._sse_event(
                            {
                                "type": "response.output_item.added",
                                "response_id": response_id,
                                "output_index": state["output_index"],
                                "item": state["item"],
                            }
                        )
                    state["item"]["status"] = "completed"
                    if state["item"]["type"] == "custom_tool_call":
                        state["item"]["input"] = unwrap_freeform_arguments(
                            state["arguments"]
                        )
                        yield self._sse_event(
                            {
                                "type": "response.custom_tool_call_input.done",
                                "item_id": state["item"]["id"],
                                "output_index": state["output_index"],
                                "input": state["item"]["input"],
                            }
                        )
                    else:
                        yield self._sse_event(
                            {
                                "type": "response.function_call_arguments.done",
                                "item_id": state["item"]["id"],
                                "output_index": state["output_index"],
                                "arguments": state["item"]["arguments"],
                            }
                        )
                    yield self._sse_event(
                        {
                            "type": "response.output_item.done",
                            "output_index": state["output_index"],
                            "item": state["item"],
                        }
                    )
                response_payload = {
                    "id": response_id,
                    "object": "response",
                    "created_at": created_at,
                    "model": requested_model,
                    "status": output_status,
                    "output": output_items,
                    "output_text": full_text,
                    "usage": final_usage,
                }
                if output_incomplete:
                    response_payload["incomplete_details"] = {
                        "reason": "max_output_tokens"
                    }
                yield self._sse_event(
                    {
                        "type": (
                            "response.incomplete"
                            if output_incomplete
                            else "response.completed"
                        ),
                        "response": response_payload,
                    }
                )
                # Terminal event first so usage bookkeeping cannot hold
                # [DONE] on the client-visible stream. Mark complete before
                # the yield so a client close at [DONE] records 200 with
                # captured usage, not 499/partial.
                terminal_sent = True
                self._defer_stream_record(
                    endpoint="/openai/v1/responses",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=model,
                    requested_model=payload.get("model"),
                    response_payload=response_payload,
                    upstream_response={
                        **response_payload,
                        "id": upstream_response_id,
                        "choices": [{"finish_reason": upstream_finish_reason}],
                        "usage": final_usage_details or response_payload.get("usage"),
                    },
                    endpoint_kind="responses_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                    accumulated_output_text="".join(assistant_parts),
                )
                yield self._sse_done()
            except Exception as exc:
                gateway_error = self._stream_error("openai", exc, ai_model=model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/openai/v1/responses",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=model,
                        requested_model=payload.get("model"),
                        response_payload=None,
                        upstream_response={
                            "id": upstream_response_id,
                            "choices": [{"finish_reason": upstream_finish_reason}],
                            "usage": final_usage_details,
                        },
                        endpoint_kind="responses_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                    )
                    recorded = True
                # Status 200 is already on the wire; surface the failure as an
                # SSE error event + [DONE] instead of silent truncation
                # (#109, #117).
                logger.warning(
                    "Gateway responses stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(model, "provider_name", None),
                    payload.get("model"),
                    gateway_error.error_class,
                )
                yield self._responses_stream_error_event(exc, gateway_error)
                yield self._sse_done()
            finally:
                # A consumed Responses stream owns the prefetched transport.
                # Closing it cancels runner work on disconnect or policy denial.
                self._close_failed_upstream_stream(upstream_stream)
                # See stream_message: account for tokens consumed before a
                # client disconnect (GeneratorExit).
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/openai/v1/responses",
                        endpoint_kind="responses_stream",
                        started_at=started_at,
                        ai_model=model,
                        payload=payload,
                        usage_details=final_usage_details or final_usage,
                        budget_result=budget_result,
                        accumulated_output_text="".join(assistant_parts),
                        stream_completed=terminal_sent,
                    )

        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=model,
                provider="openai",
            ),
            endpoint="/openai/v1/responses",
            endpoint_kind="responses_stream",
            started_at=started_at,
            ai_model=model,
            payload=payload,
            budget_result=budget_result,
            closes=(upstream_stream,),
        )

    def _get_account_models(self) -> List[models.AIModel]:
        account_id = self.auth_context.account_id
        from preloop.models.crud.ai_model import ai_model as crud_ai_model

        return crud_ai_model.get_all_for_account(self.db, account_id=account_id)

    def _authorized_model_ids(
        self, account_models: List[models.AIModel]
    ) -> frozenset[str]:
        """Return the model-id set this principal may use (memoized per request).

        Args:
            account_models: Full account model inventory.

        Returns:
            Frozen set of authorized ``models.AIModel`` id strings computed once per
            service instance so every surface (listing, alias resolution,
            default selection) consumes the same set.
        """
        if self._authorized_model_ids_cache is None:
            self._authorized_model_ids_cache = compute_authorized_model_ids(
                self.db, self.auth_context, account_models
            )
        return self._authorized_model_ids_cache

    @gateway_database_scope
    def record_private_review_refusal(self) -> str:
        """Record authenticated denials that precede normal usage accounting."""
        request_id = self._gateway_request_id or uuid.uuid4().hex
        if self.last_usage_id is not None:
            return request_id
        auth = self.auth_context
        principal = getattr(auth.user, "principal_id", None)
        crud_api_usage.log_gateway_request(
            self.db,
            endpoint="/openai/v1/private-review/responses",
            method="POST",
            status_code=403,
            duration=0,
            account_id=str(auth.account_id),
            user_id=str(auth.user.id) if auth.user.id else None,
            managed_agent_id=str(principal) if principal else None,
            api_key_id=str(auth.api_key_id) if auth.api_key_id else None,
            error_class="private_review_denied",
            meta_data={
                "gateway_request_id": request_id,
                "route_snapshot": {"private_review": True},
                "transport_attempts": self._private_dispatches,
            },
        )
        return request_id

    def _private_review_model(self, alias: str | None) -> models.AIModel:
        """Resolve only an exact authorized alias without implicit registration."""
        if not alias:
            raise private_review.denied()
        inventory = self._get_account_models()
        allowed = self._authorized_model_ids(inventory)
        matches = [
            model
            for model in inventory
            if str(model.id) in allowed and effective_gateway_alias(model) == alias
        ]
        if len(matches) != 1 or not self._policies_permit(
            matches[0], self._subject_model_policies()
        ):
            raise private_review.denied()
        return matches[0]

    @gateway_database_scope
    def private_review_preflight(self, alias: str) -> dict[str, Any]:
        """Describe the configured route without making an inference call."""
        return private_review.describe(
            self.auth_context, self._private_review_model(alias)
        )

    def _resolve_requested_model(
        self,
        requested_model: Optional[str],
        *,
        provider: GatewayProvider,
        endpoint: Optional[str] = None,
        endpoint_kind: Optional[str] = None,
        request_payload: Optional[Dict[str, Any]] = None,
    ) -> GatewayModel:
        """Resolve authorization and copy only immutable execution values.

        The first use of a new release can be refused here, before the caller
        reaches its own bookkeeping. ``endpoint`` and ``endpoint_kind`` let
        that refusal be recorded like any other.
        """
        started_at = time.perf_counter()
        if self._fallback and endpoint and endpoint_kind:
            self._fallback.endpoint = endpoint
            self._fallback.kind = endpoint_kind
        try:
            model = self._resolve_requested_model_snapshot(
                requested_model, provider=provider
            )
            if (
                self._fallback
                and self._fallback.current != self._fallback.primary
                and request_payload is not None
            ):
                # Governance accepts the wire spelling as an allowlist key.
                # Only expose this candidate's alias to policy and upstream.
                self._fallback.last_model = model
                request_payload["model"] = self._fallback.name()
            return model
        except _FirstUseRefusedError as refused:
            if endpoint and endpoint_kind:
                self._record_model_refusal(
                    refused.ai_model,
                    refused.error,
                    requested_model=requested_model,
                    endpoint=endpoint,
                    endpoint_kind=endpoint_kind,
                    request_payload=request_payload,
                    duration=time.perf_counter() - started_at,
                )
            raise refused.error from None

    def _consider_fallback(
        self, model: GatewayModel, error: ModelGatewayAPIError
    ) -> None:
        """Advance only while opening a request, never inside a live stream."""
        if self._fallback and (reason := provider_failure(error)):
            self._record_credential_health(
                model,
                status_code=error.status_code,
                error_class=reason,
                error_detail=error.recorded_message,
            )
            self._fallback.skip(reason)

    def _record_model_refusal(
        self,
        ai_model: GatewayModel,
        error: ModelGatewayAPIError,
        *,
        requested_model: Optional[str],
        endpoint: str,
        endpoint_kind: str,
        request_payload: Optional[Dict[str, Any]],
        duration: float,
    ) -> None:
        """Record a refusal decided before the budget preflight."""
        self._record_gateway_request(
            endpoint=endpoint,
            method="POST",
            status_code=error.status_code,
            duration=duration,
            ai_model=ai_model,
            requested_model=requested_model,
            response_payload=None,
            upstream_response=None,
            endpoint_kind=endpoint_kind,
            error_detail=error.recorded_message,
            error_class=error.error_class if self._fallback else None,
            request_payload=request_payload,
        )

    def _resolve_requested_model_snapshot(
        self, requested_model: Optional[str], *, provider: GatewayProvider
    ) -> GatewayModel:
        """Resolve the row, apply route rules and detach it from the session."""
        if (
            review_privacy.strict_context(self.auth_context) is not None
            and provider != "openai"
        ):
            raise review_privacy.blocked()
        if self.private_review_pin is not None:
            if provider != "openai":
                raise private_review.denied()
            model = self._private_review_model(requested_model)
            private_review.describe(self.auth_context, model, self.private_review_pin)
        else:
            model = self._resolve_requested_model_row(
                requested_model, provider=provider
            )
        review_privacy.enforce_route(self.auth_context, model)
        if provider == "anthropic" and self._seat_oauth_token() is not None:
            if model.provider_name.strip().lower() != "anthropic":
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=400,
                    message=(
                        "Claude organization seats can only use Anthropic "
                        "models on this gateway"
                    ),
                    code="model_not_authorized",
                    origin="gateway",
                )
            # Even an authorized registry match only supplies model policy and
            # pricing metadata. Its credential and endpoint are irrelevant.
            snapshot = GatewayModelSnapshot.from_model(model)
            metadata = snapshot.meta_data or {}
            metadata.pop("hosted", None)
            return replace(
                snapshot,
                account_id=snapshot.account_id or self.auth_context.account_id,
                api_endpoint=None,
                metadata_json=json.dumps(metadata),
                credential_type=ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
                uses_ambient_credentials=False,
                has_api_key=False,
                is_principal_bound_oauth=False,
                credentials_rejected=False,
                credentials_secret_id=None,
                credentials_version=None,
            )
        if self._fallback and self._fallback.current != str(model.id):
            # A harness may make auxiliary calls to a different alias.
            self._fallback = None
        if not self._fallback:
            self._note_flow_model_mismatch(model, requested_model)
        return (
            GatewayModelSnapshot.from_model(model) if self._owns_db_session else model
        )

    def _resolve_requested_model_row(
        self, requested_model: Optional[str], *, provider: GatewayProvider
    ) -> GatewayModel:
        seat_request = provider == "anthropic" and self._seat_oauth_token() is not None
        native_model_id = None
        if seat_request:
            if not isinstance(requested_model, str) or not requested_model.strip():
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=400,
                    message="Claude organization seats must specify an Anthropic model",
                    code="model_not_authorized",
                    origin="gateway",
                )
            model_ref = requested_model.strip().removeprefix("anthropic/")
            if len(model_ref) <= 128 and re.fullmatch(
                r"claude-[a-z0-9]+(?:-[a-z0-9]+)*(?:\[1[mM]\])?", model_ref
            ):
                native_model_id = self._strip_claude_variant_marker(model_ref)
        account_models = self._get_account_models()
        authorized_ids = self._authorized_model_ids(account_models)
        if self._fallback and self._fallback.current != self._fallback.primary:
            from preloop.services.model_routing import fallback_compatible

            target = self._fallback.current
            for candidate in account_models:
                if str(candidate.id) != target:
                    continue
                if target not in authorized_ids:
                    self._fallback.skip("model_not_authorized")
                if str(candidate.account_id) != str(
                    self.auth_context.account_id
                ) or not fallback_compatible(candidate):
                    self._fallback.skip("model_unavailable")
                if (
                    provider != "anthropic"
                    and candidate.credential_type
                    == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
                ):
                    self._fallback.skip("unsupported_protocol")
                if provider == "anthropic" and (
                    self._is_openai_codex_model(candidate)
                    or candidate.endpoint_type == "runner"
                ):
                    self._fallback.skip("unsupported_protocol")
                return candidate
            self._fallback.skip("model_unavailable")
        gateway_enabled_models: List[tuple[models.AIModel, str]] = []
        unauthorized_gateway_models: List[tuple[models.AIModel, str]] = []
        default_gateway_model: Optional[models.AIModel] = None
        for ai_model in account_models:
            if (
                native_model_id is not None
                and ai_model.provider_name.strip().lower() != "anthropic"
            ):
                # Another provider can share the native identifier as an alias tail.
                continue
            runtime = resolve_ai_model_runtime(ai_model)
            if runtime.model_gateway_enabled and runtime.model_gateway_model_alias:
                if str(ai_model.id) not in authorized_ids:
                    # Models outside this credential's authorized set (bound
                    # to another agent, or account models this agent has not
                    # configured) never match or become the default; they are
                    # kept only to distinguish 400 (exists, not authorized)
                    # from 404 (unknown model) below.
                    unauthorized_gateway_models.append(
                        (ai_model, runtime.model_gateway_model_alias)
                    )
                    continue
                gateway_enabled_models.append(
                    (ai_model, runtime.model_gateway_model_alias)
                )
                # The inventory lists the account's own rows first, so the
                # first default wins: an account default is never replaced by
                # a system default that happens to sort later.
                if ai_model.is_default and default_gateway_model is None:
                    default_gateway_model = ai_model
        bound_model_id = self._flow_bound_model_id()

        if requested_model:
            # Explicit registry IDs avoid alias collisions for first-party
            # clients selecting the current account default. The authorization
            # ceiling and gateway-enabled check are identical to alias routing.
            for ai_model, _alias in gateway_enabled_models:
                if str(ai_model.id) == str(requested_model):
                    return ai_model
            if any(
                str(model.id) == str(requested_model)
                for model, _ in unauthorized_gateway_models
            ):
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=403,
                    message="Requested model is not authorized",
                    code="model_not_authorized",
                )

        if requested_model:
            # Resolution must be deterministic: the resolved row decides which
            # ai_model_id the request is billed and priced against. Two rules,
            # in order:
            #   1. An exact alias match always wins, regardless of position,
            #      then the full previous alias of a renamed model.
            #   2. Otherwise the first provider-suffix match wins, in the stable
            #      order given by get_all_for_account (account models before
            #      system defaults, then oldest-first).
            # Without (1) a suffix match on an earlier row would beat an exact
            # match on a later one; without the stable ordering behind (2) a bare
            # "claude-sonnet-4-5" could resolve to anthropic/... on one request
            # and bedrock/... on the next, silently changing the price.
            # Context-window variant markers ("claude-fable-5[1m]") address
            # the same registry row as their base id; the variant selector
            # itself is preserved in the request payload and forwarded
            # verbatim on the Anthropic OAuth passthrough, so the user's 1M
            # selection keeps working while authorization and pricing key on
            # the base model.
            # Codex ChatGPT-OAuth rows are stored as ``openai/<id>`` (onboarding
            # already collapses ``openai-codex`` to ``openai``). The client may
            # send the bare id, ``openai/<id>``, or ``openai-codex/<id>``; all
            # three must address the same row so a second request does not mint
            # a duplicate.
            # On a tie (two bindings answering to the same spelling — e.g. a
            # user-created model and an agent-onboarding import that silently
            # took the same alias) the explicitly user-created binding wins:
            # it encodes routing intent, while imports are bookkeeping. Ties
            # within the same class fall back to the stable inventory order,
            # and every tie is logged + surfaced as a client warning.
            spellings, suffix_tail = self._gateway_request_spellings(
                str(requested_model)
            )
            candidates = self._matching_gateway_aliases(
                spellings, suffix_tail, gateway_enabled_models
            )
            if self._names_an_unauthorized_own_model(
                candidates, spellings, unauthorized_gateway_models
            ):
                candidates = []
            if len(candidates) == 1:
                return candidates[0]
            if candidates:
                chosen = self._preferred_alias_candidate(candidates, bound_model_id)
                shadowed = [
                    f"{model.id} ({model.name!r})"
                    for model in candidates
                    if model.id != chosen.id
                ]
                self.alias_collision_warning = (
                    f"gateway alias collision: '{requested_model}' matches "
                    f"{len(candidates)} model bindings; served by "
                    f"{chosen.id} ({chosen.name!r}), shadowing "
                    f"{', '.join(shadowed)}. Re-alias or remove the "
                    "duplicate binding(s)."
                )
                logger.warning(
                    "gateway_alias_collision account=%s requested=%r "
                    "chosen=%s chosen_name=%r shadowed=%s",
                    self.auth_context.account_id,
                    requested_model,
                    chosen.id,
                    chosen.name,
                    shadowed,
                )
                return chosen
            if seat_request:
                # A native Claude model id can use the seat's own subscription.
                # A registry UUID or an arbitrary alias still needs the normal
                # authorization above. Seats never rebind or register rows.
                if native_model_id is not None:
                    return GatewayModelSnapshot(
                        id=None,
                        account_id=self.auth_context.account_id,
                        name=native_model_id,
                        provider_name="anthropic",
                        model_identifier=native_model_id,
                        api_endpoint=None,
                        parameters_json="null",
                        metadata_json='{"gateway":{"enabled":true}}',
                        credential_type=ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
                        uses_ambient_credentials=False,
                        has_api_key=False,
                        is_principal_bound_oauth=False,
                        supports_server_side_generation=False,
                        is_default=False,
                        created_at=None,
                    )
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=400,
                    message="Requested model is unavailable to this Claude organization seat",
                    code="model_not_authorized",
                    origin="gateway",
                )
            unauthorized_matches = [
                ai_model
                for ai_model, alias in unauthorized_gateway_models
                if self._alias_match_rank(ai_model, alias, spellings, suffix_tail)
                is not None
            ]
            if unauthorized_matches:
                # The alias names a subscription-OAuth row this credential has
                # no active binding for. When the row shares its credential
                # secret with a model this principal IS authorized for, it is
                # the same OAuth lineage — typically a sibling the gateway
                # autoregistered earlier whose binding a re-onboard
                # deactivated — so re-bind it instead of refusing.
                rebound = self._maybe_rebind_same_lineage_sibling(
                    unauthorized_matches,
                    requested_model=str(requested_model),
                    gateway_enabled_models=gateway_enabled_models,
                    provider=provider,
                )
                if rebound is not None:
                    return rebound
            autoregistered = self._maybe_autoregister_claude_family_model(
                requested_model,
                provider=provider,
                gateway_enabled_models=gateway_enabled_models,
            )
            if autoregistered is not None:
                return autoregistered
            autoregistered = self._maybe_autoregister_codex_family_model(
                requested_model,
                provider=provider,
                gateway_enabled_models=gateway_enabled_models,
            )
            if autoregistered is not None:
                return autoregistered
            if unauthorized_matches:
                raise self._unauthorized_model_error(
                    unauthorized_matches,
                    requested_model=str(requested_model),
                    provider=provider,
                    gateway_enabled_models=gateway_enabled_models,
                )
            from preloop.models.crud.resource_share import crud_resource_share

            formerly_shared = crud_resource_share.formerly_shared_model_alias(
                self.db,
                account_id=self.auth_context.account_id,
                alias=str(requested_model),
            )
            self._record_first_call_failure(404, "model_not_found", recorded=False)
            raise ModelGatewayAPIError(
                provider=provider,
                status_code=404,
                message=(
                    f"Model '{requested_model}' is no longer shared with this "
                    "account. Choose another model or ask its owner to share it "
                    "again."
                )
                if formerly_shared
                else self._unknown_model_message(
                    str(requested_model), gateway_enabled_models
                ),
                code="model_not_found",
            )

        if bound_model_id is not None:
            for ai_model, _alias in gateway_enabled_models:
                if str(ai_model.id) == bound_model_id:
                    return ai_model
        if default_gateway_model:
            return default_gateway_model

        raise ModelGatewayAPIError(
            provider=provider,
            status_code=404,
            message=(
                "No gateway-enabled default model configured. Choose a model in "
                "the agent, or set a default model in the Preloop console."
            ),
        )

    @staticmethod
    def _matching_gateway_aliases(
        spellings: set[str],
        suffix_tail: str,
        gateway_models: List[tuple[models.AIModel, str]],
    ) -> List[models.AIModel]:
        """Return the rows one requested name addresses.

        The current alias wins, then the full previous alias of a renamed model,
        so a rename never moves existing clients to another model. A bare name
        says less: each owner contributes its best match, and
        ``_preferred_alias_candidate`` then puts an account's own row before a
        system row.
        """
        ranked = [
            (model, rank)
            for model, alias in gateway_models
            if (
                rank := OpenAIGatewayService._alias_match_rank(
                    model, alias, spellings, suffix_tail
                )
            )
            is not None
        ]
        for named in (0, 1):
            matches = [model for model, rank in ranked if rank == named]
            if matches:
                return matches
        best: Dict[str, int] = {}
        for model, rank in ranked:
            owner = str(getattr(model, "account_id", None))
            best[owner] = min(rank, best.get(owner, rank))
        return [
            model
            for model, rank in ranked
            if rank == best[str(getattr(model, "account_id", None))]
        ]

    @staticmethod
    def _alias_match_rank(
        model: models.AIModel, alias: str, spellings: set[str], suffix_tail: str
    ) -> Optional[int]:
        """Rank how a requested name addresses one row; None when it does not.

        0 is the current alias, 1 a full previous alias, 2 the bare tail of the
        current alias and 3 a bare previous name.
        """
        if alias in spellings:
            return 0
        named = [name for name in previous_gateway_aliases(model) if name in spellings]
        if any("/" in name for name in named):
            return 1
        tail = f"/{suffix_tail}"
        if suffix_tail and alias.endswith(tail):
            return 2
        if named or (
            suffix_tail
            and any(name.endswith(tail) for name in previous_gateway_aliases(model))
        ):
            return 3
        return None

    @staticmethod
    def _names_an_unauthorized_own_model(
        candidates: List[models.AIModel],
        spellings: set[str],
        unauthorized_models: List[tuple[models.AIModel, str]],
    ) -> bool:
        """Whether only system rows match a name that is the account's own model.

        The name can be the one that model has now or one it had before a rename.
        The caller may not use that model, so the request is refused rather than
        sent to, and billed as, a different one that shares its bare name.
        """
        if any(getattr(model, "account_id", None) is not None for model in candidates):
            return False
        if any(effective_gateway_alias(model) in spellings for model in candidates):
            return False
        return any(
            getattr(model, "account_id", None) is not None
            and not spellings.isdisjoint((alias, *previous_gateway_aliases(model)))
            for model, alias in unauthorized_models
        )

    def _preferred_alias_candidate(
        self, candidates: List[models.AIModel], bound_model_id: Optional[str]
    ) -> models.AIModel:
        """Pick one row among several answering to the same alias.

        Precedence, each rule breaking ties left by the previous one:

        1. The model bound to the calling flow (its ``ai_model_id``).
        2. The account's own rows, then rows shared from another account,
           then system rows (``account_id`` NULL, e.g. operator-paid hosted
           models). An account that registered its own key for an alias must
           never be silently served, and billed, by a system row.
        3. Explicitly user-created rows over agent-onboarding imports.
        4. The stable inventory order of ``get_all_for_account``.
        """
        own_account = str(self.auth_context.account_id)

        def rank(model: models.AIModel) -> tuple[int, int, int]:
            owner = getattr(model, "account_id", None)
            ownership = 2 if owner is None else 0 if str(owner) == own_account else 1
            return (
                0 if str(model.id) == bound_model_id else 1,
                ownership,
                1 if is_agent_managed_model(model) else 0,
            )

        # ``sorted`` is stable, so equal ranks keep the inventory order.
        return sorted(candidates, key=rank)[0]

    def _flow_bound_model_id(self) -> Optional[str]:
        """Return the ``ai_model_id`` bound to the calling flow, if any.

        Flow-execution credentials carry ``flow_id`` (and, when minted after
        this change, ``ai_model_id``) in their API key context. Agent and
        user credentials have no flow binding and return ``None``.
        """
        if not hasattr(self, "_flow_bound_model_id_cache"):
            self._flow_bound_model_id_cache = self._lookup_flow_bound_model_id()
        return self._flow_bound_model_id_cache

    def _lookup_flow_bound_model_id(self) -> Optional[str]:
        api_key = getattr(self.auth_context, "api_key", None)
        context_data = getattr(api_key, "context_data", None)
        if not isinstance(context_data, dict):
            return None
        bound = context_data.get("ai_model_id")
        if bound:
            return str(bound)
        flow_id = context_data.get("flow_id")
        if not flow_id:
            return None
        from preloop.models.crud import crud_flow

        try:
            flow = crud_flow.get(self.db, id=flow_id)
        except Exception:
            logger.debug("Flow lookup for model binding failed", exc_info=True)
            return None
        if flow is None or str(flow.account_id) != str(self.auth_context.account_id):
            return None
        from preloop.services.flow_runtime_token import execution_model_id

        execution_id = context_data.get("flow_execution_id")
        try:
            return execution_model_id(
                self.db,
                flow=flow,
                execution_id=execution_id if execution_id else None,
                ai_model_id=None,
            )
        except Exception:
            logger.debug("Execution model lookup failed", exc_info=True)
            return str(flow.ai_model_id) if flow.ai_model_id else None

    def _note_flow_model_mismatch(
        self, model: Any, requested_model: Optional[str]
    ) -> None:
        """Warn when a flow is served by a row other than its bound model."""
        bound_model_id = self._flow_bound_model_id()
        if bound_model_id is None or str(model.id) == bound_model_id:
            return
        self.flow_model_warning = (
            f"flow model mismatch: '{requested_model}' was served by "
            f"{model.id} ({model.name!r}), not the flow's bound model "
            f"{bound_model_id}."
        )
        logger.warning(
            "gateway_flow_model_mismatch account=%s requested=%r served=%s bound=%s",
            self.auth_context.account_id,
            requested_model,
            model.id,
            bound_model_id,
        )

    @staticmethod
    def _strip_claude_variant_marker(model_ref: str) -> str:
        """Strip a trailing bracketed context-window marker.

        Delegates to ``strip_claude_context_window_suffix`` so Bedrock routing
        and gateway registry lookup share one rule.
        """
        return strip_claude_context_window_suffix(model_ref)

    def _unknown_model_message(
        self,
        requested_model: str,
        gateway_enabled_models: List[tuple[models.AIModel, str]],
    ) -> str:
        """Say that a model is not set up and which ones come closest.

        Only models this credential may use are named, the same set the model
        listing endpoints return.

        Args:
            requested_model: The client's model string.
            gateway_enabled_models: Authorized (model, alias) pairs.

        Returns:
            The message for the 404.
        """
        name = requested_model[:120]
        policies = self._subject_model_policies()
        nearest = nearest_model_aliases(
            requested_model,
            [
                alias
                for ai_model, alias in gateway_enabled_models
                if self._policies_permit(ai_model, policies)
            ],
        )
        if not nearest:
            return (
                f"Model '{name}' is not set up in Preloop, and this agent has no "
                "other model to use. Add one in the Preloop console under Models."
            )
        return (
            f"Model '{name}' is not set up in Preloop. Closest configured models: "
            f"{', '.join(nearest)}. Choose one of these, or add the model in the "
            "Preloop console under Models."
        )

    def _unauthorized_model_error(
        self,
        unauthorized_matches: List[models.AIModel],
        *,
        requested_model: str,
        provider: GatewayProvider,
        gateway_enabled_models: List[tuple[models.AIModel, str]],
    ) -> ModelGatewayAPIError:
        """Build the 400 for an alias that exists but this credential may not use.

        Two causes share the ``model_not_authorized`` code and get distinct
        messages so the remedy is obvious: a subscription-OAuth row bound to
        another agent (re-onboard or pick an own model), or an account model
        this agent simply has not configured (add it under *Models & spend*
        or re-onboard with it). The enumeration of usable models is the same
        set the model listing endpoints return: authorized and allowlisted.

        Args:
            unauthorized_matches: Rows whose alias matched the request.
            requested_model: The client's model string.
            provider: Gateway protocol of the request.
            gateway_enabled_models: Authorized (model, alias) pairs.

        Returns:
            The error to raise.
        """
        policies = self._subject_model_policies()
        available = (
            ", ".join(
                alias
                for ai_model, alias in gateway_enabled_models
                if self._policies_permit(ai_model, policies)
            )
            or "none"
        )
        bound_match = any(
            bool(getattr(ai_model, "is_principal_bound_oauth", False))
            for ai_model in unauthorized_matches
        )
        if bound_match and self._is_flow_execution_credential():
            message = (
                f"Model '{requested_model}' uses subscription credentials. A "
                "flow execution may use it only when the subscription's owner "
                "turned on 'Use from my flows' for this model and owns the "
                f"flow. Models available to this credential: {available}."
            )
        elif bound_match:
            message = (
                f"Model '{requested_model}' is bound to another agent's "
                "subscription credentials and can't serve this credential. "
                f"Models available to this credential: {available}."
            )
        else:
            message = (
                f"Model '{requested_model}' is not configured for this agent. "
                f"Models available to this credential: {available}. Add it "
                "under the agent's Models & spend in the Preloop console, or "
                "re-run `preloop agents onboard` with it selected."
            )
        return ModelGatewayAPIError(
            provider=provider,
            status_code=400,
            message=message,
            code="model_not_authorized",
        )

    def _is_flow_execution_credential(self) -> bool:
        """Whether the bearer is a flow-execution runtime key with no agent."""
        api_key = self.auth_context.api_key
        context = getattr(api_key, "context_data", None) if api_key else None
        if not isinstance(context, dict) or context.get("managed_agent_id"):
            return False
        principal = context.get("runtime_principal") or {}
        return isinstance(principal, dict) and principal.get("type") == "flow_execution"

    def _maybe_rebind_same_lineage_sibling(
        self,
        unauthorized_matches: List[models.AIModel],
        *,
        requested_model: str,
        gateway_enabled_models: List[tuple[models.AIModel, str]],
        provider: GatewayProvider,
    ) -> Optional[models.AIModel]:
        """Re-bind a principal-bound row that shares an authorized model's secret.

        Subscription-OAuth rows are authorized per managed-agent binding. The
        gateway autoregisters sibling rows (``gpt-6.1-sol`` next to the
        onboarded ``gpt-6-astra``) on the *same* credential secret, and a
        later re-onboard replaces the agent's binding set with only the
        onboarded model, leaving those siblings with no active binding. They
        are still this agent's subscription — the secret is the proof — so
        the request is served and the binding reactivated rather than refused
        with "bound to another agent".

        Rows on a different secret are left alone: that is genuinely another
        agent's lineage and the caller decides between autoregistering an own
        sibling and the 400.

        Args:
            unauthorized_matches: Principal-bound rows whose alias matched the
                request but which this credential is not authorized for.
            requested_model: The client's model string, for logging.
            gateway_enabled_models: Authorized (model, alias) pairs for this
                principal.
            provider: Gateway protocol of the request.

        Returns:
            The re-bound model, or ``None`` when no match shares a secret
            with an authorized model or the credential names no managed agent.
        """
        authorized_secret_ids = {
            str(ai_model.credentials_secret_id)
            for ai_model, _alias in gateway_enabled_models
            if ai_model.credentials_secret_id is not None
        }
        if not authorized_secret_ids:
            return None
        candidate: Optional[models.AIModel] = None
        for ai_model in unauthorized_matches:
            if (
                bool(getattr(ai_model, "is_principal_bound_oauth", False))
                and ai_model.credentials_secret_id is not None
                and str(ai_model.credentials_secret_id) in authorized_secret_ids
            ):
                candidate = ai_model
                break
        if candidate is None:
            return None
        managed_agent_id = resolve_managed_agent_id_for_context(
            self.db, self.auth_context
        )
        if managed_agent_id is None:
            return None
        decision = self._admit_first_use(candidate, requested_model, provider)

        runtime = resolve_ai_model_runtime(candidate)
        alias = runtime.model_gateway_model_alias or str(requested_model)
        identifier = (candidate.model_identifier or "").strip() or alias.rpartition(
            "/"
        )[2]
        try:
            with self.db.begin_nested():
                crud_managed_agent_ai_model_binding.ensure_active_binding(
                    self.db,
                    account_id=str(self.auth_context.account_id),
                    agent_id=managed_agent_id,
                    ai_model_id=str(candidate.id),
                    gateway_alias=alias,
                    config_key=f"{AUTOREGISTER_CONFIG_KEY_PREFIX}{identifier}",
                    commit=False,
                )
            self.db.commit()
        except (SQLAlchemyError, ValueError):
            logger.warning(
                "gateway_sibling_rebind_failed account=%s agent=%s model=%s requested=%r",
                self.auth_context.account_id,
                managed_agent_id,
                candidate.id,
                requested_model,
            )
            return None
        logger.info(
            "gateway_sibling_rebound account=%s agent=%s model=%s alias=%r "
            "requested=%r",
            self.auth_context.account_id,
            managed_agent_id,
            candidate.id,
            alias,
            requested_model,
        )
        self._authorized_model_ids_cache = None
        audit_admitted_release(
            self.db,
            self.auth_context,
            agent_id=managed_agent_id,
            ai_model=candidate,
            requested_model=requested_model,
            via_entry=decision.via_entry,
        )
        return candidate

    def _first_use_decision(
        self, ai_model: models.AIModel, requested_model: str
    ) -> ModelDecision:
        """Decide whether first use may add a model to the requesting agent.

        Args:
            ai_model: The stored or prospective row.
            requested_model: The client's model string.

        Returns:
            The model rules' decision. An agent that does not follow new
            releases is refused a model its own list does not name.
        """
        policies = self._subject_model_policies()
        spellings = ModelGatewayBudgetService._governed_model_spellings(
            ai_model, {"model": requested_model}
        )
        decision = evaluate_policies(policies, ai_model, spellings)
        if not decision.allowed:
            return decision
        agent_id = resolve_managed_agent_id_for_context(self.db, self.auth_context)
        if agent_id is None or agent_follows_new_releases(
            self.db, self.auth_context, agent_id
        ):
            return decision
        own = next(
            (p for p in policies if p.scope_type == SUBJECT_TYPE_MANAGED_AGENTS), None
        )
        if own is not None and evaluate_scope(own, ai_model, spellings).reason in {
            REASON_LISTED,
            REASON_PINNED,
        }:
            return decision
        return ModelDecision(False, REASON_FOLLOW_OFF, policy=own)

    def _admit_first_use(
        self,
        ai_model: models.AIModel,
        requested_model: str,
        provider: GatewayProvider,
    ) -> ModelDecision:
        """Apply every rule to a first use before anything is written.

        Args:
            ai_model: The stored or prospective row.
            requested_model: The client's model string.
            provider: Gateway protocol of the request.

        Returns:
            The decision that admitted the model.

        Raises:
            _FirstUseRefusedError: A model rule or an organization rule
                refuses the model.
        """
        decision = self._first_use_decision(ai_model, requested_model)
        if not decision.allowed:
            raise _FirstUseRefusedError(
                ai_model,
                self._model_refusal(ai_model, requested_model, decision, provider),
            )
        self._check_invoke_policy(ai_model, requested_model, provider)
        return decision

    def _check_invoke_policy(
        self,
        model: models.AIModel,
        requested_model: str,
        provider: GatewayProvider,
    ) -> None:
        """Check account rules for a row outside the original authorized set.

        Args:
            model: Prospective, registered or rebound model.
            requested_model: The client's model string.
            provider: Gateway protocol of the request.

        Raises:
            _FirstUseRefusedError: The account disallows invoking this release.
        """
        from preloop.plugins.account_hooks import (
            ACTION_MODEL_INVOKE,
            AuthorizationContext,
            authorize,
        )

        context = AuthorizationContext(
            account_id=self.auth_context.account_id,
            db=self.db,
            user=self.auth_context.user,
            principal=self.auth_context,
        )
        if not authorize(context, ACTION_MODEL_INVOKE, model).allowed:
            raise _FirstUseRefusedError(
                model,
                ModelGatewayAPIError(
                    provider=provider,
                    status_code=403,
                    message=(
                        f"Model '{requested_model}' is not authorized: an "
                        "organization access rule refuses it."
                    ),
                    code="model_not_authorized",
                ),
            )

    def _sibling_row(
        self,
        *,
        identifier: str,
        alias: str,
        template: models.AIModel,
        provider_name: str,
        name_prefix: str,
    ) -> models.AIModel:
        """Return the row a first use would run on, without writing it.

        Args:
            identifier: The provider's model id.
            alias: Gateway alias of the release.
            template: Authorized model whose credential the row shares.
            provider_name: Provider of the row.
            name_prefix: Prefix of the display name.

        Returns:
            The stored row on the same credential, or an unsaved one.
        """
        for model in crud_ai_model.get_by_account(
            self.db, account_id=self.auth_context.account_id
        ):
            if (
                (model.model_identifier or "").strip() == identifier
                and model.credentials_secret_id == template.credentials_secret_id
            ):
                return model
        return models.AIModel(
            account_id=self.auth_context.account_id,
            name=f"{name_prefix} {alias}",
            provider_name=provider_name,
            model_identifier=identifier,
            credentials_secret_id=template.credentials_secret_id,
            meta_data={"gateway": {"enabled": True, "model_alias": alias}},
        )

    def _maybe_autoregister_claude_family_model(
        self,
        requested_model: Optional[str],
        *,
        provider: GatewayProvider,
        gateway_enabled_models: List[tuple[models.AIModel, str]],
    ) -> Optional[models.AIModel]:
        """Register a new Claude release on a managed agent credential.

        Claude Code updates ship new built-in dated model identifiers (and the
        family env pins may reference a family the onboarding import missed).
        With a registry snapshotted at onboard time those requests would 404
        until the user re-onboards — even though Anthropic itself authorizes
        whatever the subscription may use. When this account already holds an
        authorized Anthropic subscription-OAuth model, an unknown ``claude-*``
        request lazily creates a sibling ``models.AIModel`` row sharing the same
        credential secret (one live OAuth token lineage — never a copy), binds
        it to the requesting managed agent so principal-bound authorization
        admits it, and serves the request. Mirrors the self-healing price
        lookup pattern: first request pays a small write, every later request
        resolves normally.

        An agent-bound native Anthropic API key can also advance within its
        family after positive upstream verification and a policy check.

        Only the registry check is relaxed. Budget preflight, subject-scoped
        ``allowed_models``, attribution, and usage accounting run unchanged on
        the returned model. Before the row is written, the identifier is
        optionally verified against Anthropic's models endpoint with the
        template's OAuth token
        (``model_gateway_claude_family_autoregister_verify_upstream``); a 404
        blocks registration so a typo or a guessed snapshot date cannot become
        a permanent catalog row.

        Args:
            requested_model: The client's requested model string.
            provider: Gateway protocol of the request.
            gateway_enabled_models: Authorized (model, alias) pairs for this
                principal, from the caller's resolution pass.

        Returns:
            The newly registered model, or ``None`` when preconditions fail
            (feature disabled, non-Anthropic protocol, non-claude identifier,
            no subscription-OAuth template model to share credentials with,
            or Anthropic rejects the identifier) — the caller then raises its
            usual 404.
        """
        if not settings.model_gateway_claude_family_autoregister_enabled:
            return None
        if provider != "anthropic" or not requested_model:
            return None
        base_requested = self._strip_claude_variant_marker(str(requested_model))
        # Accept "anthropic/<id>" and bare "<id>" spellings; reject other
        # providers ("bedrock/...") — their identifiers are not reachable
        # through the shared Anthropic OAuth credential.
        prefix, separator, tail = base_requested.partition("/")
        if separator:
            if prefix.strip().lower() != "anthropic":
                return None
            base_requested = tail.strip()
        if not base_requested.lower().startswith("claude-"):
            return None

        release = parse_release("anthropic", base_requested)
        # Prefer the bound credential already serving this family. API keys
        # can only advance an existing binding on the native Anthropic endpoint.
        template: Optional[models.AIModel] = None
        fallback_oauth = None
        api_templates = []
        for ai_model, _alias in gateway_enabled_models:
            if (
                ai_model.provider_name or ""
            ).strip().lower() != "anthropic" or ai_model.credentials_secret_id is None:
                continue
            sibling = release is not None and release_floor(
                release, [ai_model.model_identifier]
            )
            if ai_model.credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE:
                if sibling:
                    template = ai_model
                    break
                if fallback_oauth is None:
                    fallback_oauth = ai_model
            elif (
                sibling
                and ai_model.credential_type == "api_key"
                and str(ai_model.account_id) == str(self.auth_context.account_id)
                and (ai_model.api_endpoint or "").rstrip("/")
                in {
                    "",
                    ANTHROPIC_OAUTH_PASSTHROUGH_BASE_URL,
                    ANTHROPIC_OAUTH_PASSTHROUGH_BASE_URL + "/v1",
                }
            ):
                api_templates.append(ai_model)
        if template is None and api_templates:
            agent_id = resolve_managed_agent_id_for_context(self.db, self.auth_context)
            if agent_id is None:
                return None
            bound = {
                str(binding.ai_model_id)
                for binding in crud_managed_agent_ai_model_binding.list_for_agent(
                    self.db,
                    account_id=str(self.auth_context.account_id),
                    agent_id=agent_id,
                )
            }
            candidates = [m for m in api_templates if str(m.id) in bound]
            if len({m.credentials_secret_id for m in candidates}) > 1:
                return None
            if candidates:
                template = candidates[0]
        if template is None:
            template = fallback_oauth
        if template is None:
            return None
        alias = f"anthropic/{base_requested}"
        candidate = self._sibling_row(
            identifier=base_requested,
            alias=alias,
            template=template,
            provider_name="anthropic",
            name_prefix="Claude Code",
        )
        if resolve_managed_agent_id_for_context(self.db, self.auth_context) is None:
            return None
        decision = self._admit_first_use(candidate, str(requested_model), provider)

        verification_outcome: Optional[str] = None
        if (
            template.credential_type == "api_key"
            or settings.model_gateway_claude_family_autoregister_verify_upstream
        ):
            verification = self._verify_claude_family_model_upstream(
                identifier=base_requested,
                template=template,
            )
            if verification == "rejected" or (
                template.credential_type == "api_key" and verification != "verified"
            ):
                # Anthropic answers 404 for this id: never mint a permanent
                # catalog row. The caller raises its usual 404, and the
                # negative answer is cached so a retry does not re-probe.
                return None
            verification_outcome = (
                "verified" if verification == "verified" else "unverified"
            )

        return self._autoregister_gateway_sibling(
            identifier=base_requested,
            alias=alias,
            template=template,
            requested_model=str(requested_model),
            via_entry=decision.via_entry,
            provider_name="anthropic",
            source_agent="claude_code",
            managed_by="model-gateway claude-family autoregister",
            name_prefix="Claude Code",
            description=(
                "Auto-registered by the model gateway for a Claude Code request."
            ),
            log_label="Claude family",
            verification_outcome=verification_outcome,
        )

    def _verify_claude_family_model_upstream(
        self, *, identifier: str, template: models.AIModel
    ) -> str:
        """Classify an unknown ``claude-*`` id against Anthropic's models API.

        The template model's credential secret is the same secret the new
        sibling will share, so probing with it authenticates exactly as the
        request would. The result is cached in process: a positive answer for
        a day, a rejection for ten minutes, and an inconclusive answer not at
        all.

        Args:
            identifier: The bare (unprefixed) ``claude-*`` identifier.
            template: An authorized Anthropic model whose credential
                secret the new sibling will share.

        Returns:
            ``"verified"`` (upstream 200), ``"rejected"`` (upstream 404), or
            ``"unknown"`` (any other status, transport error, or unusable
            credential). An API key requires a verified answer. OAuth
            permits an inconclusive answer.
        """
        secret_id = template.credentials_secret_id
        cache_key = (
            str(secret_id) if secret_id is not None else "",
            identifier,
        )
        cached = _claude_family_verification_cache_get(cache_key)
        if cached is not None:
            return cached
        try:
            resolved = get_secret_service().resolve_ai_model_credentials(
                template,
                db=self.db,
                allow_refresh=True,
            )
        except Exception:  # noqa: BLE001 - a probe must never fail the request
            logger.warning(
                "Claude family upstream verification could not resolve credentials for %s",
                identifier,
            )
            return "unknown"
        if (
            resolved is None
            or resolved.credential_type != template.credential_type
            or not resolved.value
        ):
            logger.warning(
                "Claude family upstream verification has no usable credential for %s",
                identifier,
            )
            return "unknown"
        if template.credential_type == "api_key":
            outcome = _probe_anthropic_model_identifier(
                identifier=identifier, access_token=str(resolved.value), api_key=True
            )
        else:
            outcome = _probe_anthropic_model_identifier(
                identifier=identifier, access_token=str(resolved.value)
            )
        if outcome in {"verified", "rejected"}:
            _claude_family_verification_cache_put(cache_key, outcome)
        else:
            logger.warning(
                "Claude family upstream verification was inconclusive for %s",
                identifier,
            )
        return outcome

    @staticmethod
    def _codex_autoregister_identifier(model_ref: str) -> Optional[str]:
        """Return the Codex/OpenAI model id if it is safe to auto-register.

        Codex CLI updates ship new built-in identifiers (``gpt-6-astra``,
        ``gpt-5.6-sol``, ``o4-mini``) that the ChatGPT subscription already
        authorizes. Accept the families Codex actually selects: ``gpt-*``,
        ``chatgpt-*``, and the o-series (``o`` followed by a digit). Reject
        other providers' prefixes so a stray ``bedrock/...`` or ``claude-*``
        request cannot mint an openai-codex row.
        """
        trimmed = (model_ref or "").strip()
        if not trimmed:
            return None
        prefix, separator, tail = trimmed.partition("/")
        if separator:
            if prefix.strip().lower() not in {"openai", "openai-codex"}:
                return None
            trimmed = tail.strip()
        if not trimmed or "/" in trimmed:
            return None
        lower = trimmed.lower()
        if lower.startswith("gpt-") or lower.startswith("chatgpt-"):
            return trimmed
        if len(lower) >= 2 and lower[0] == "o" and lower[1].isdigit():
            return trimmed
        return None

    def _gateway_request_spellings(self, requested_model: str) -> tuple[set[str], str]:
        """Equivalent alias spellings and suffix tail for one client model string.

        Returns:
            A set of strings an existing gateway alias may equal (exact match),
            and the bare identifier used for ``alias.endswith("/"+tail)``.
        """
        normalized = self._strip_claude_variant_marker(requested_model)
        spellings = {requested_model, normalized}
        # Clients such as OpenCode address every model as ``preloop/<alias>``.
        # Without the prefix the name is exact, so a model that only shares the
        # last segment cannot take it.
        unprefixed = normalize_gateway_model_alias(normalized)
        if unprefixed:
            spellings.add(unprefixed)
        suffix_tail = normalized.rpartition("/")[2].strip() or normalized
        codex_id = self._codex_autoregister_identifier(normalized)
        if codex_id:
            spellings.update(
                {codex_id, f"openai/{codex_id}", f"openai-codex/{codex_id}"}
            )
            suffix_tail = codex_id
        return spellings, suffix_tail

    @staticmethod
    def _codex_subscription_template(
        gateway_models: List[tuple[models.AIModel, str]],
    ) -> Optional[models.AIModel]:
        for model, _alias in gateway_models:
            if (
                (model.provider_name or "").strip().lower() == "openai-codex"
                and model.credential_type == OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
                and model.credentials_secret_id is not None
            ):
                return model
        return None

    def _maybe_autoregister_codex_family_model(
        self,
        requested_model: Optional[str],
        *,
        provider: GatewayProvider,
        gateway_enabled_models: List[tuple[models.AIModel, str]],
    ) -> Optional[models.AIModel]:
        """Auto-register an unknown Codex/OpenAI model for ChatGPT OAuth.

        Codex CLI ships a built-in picker (``gpt-6-astra``, dated gpt-5.6
        snapshots, o-series). ``preloop models sync`` cannot discover against
        principal-bound ChatGPT OAuth, so a registry snapshotted at onboard
        time 404s those requests until the user re-onboards — even though
        OpenAI itself authorizes whatever the subscription may use. When this
        account already holds an authorized openai-codex subscription-OAuth
        model, an unknown Codex-shaped request lazily creates a sibling
        ``models.AIModel`` sharing the same credential secret (one live OAuth token
        lineage — never a copy), binds it to the requesting managed agent,
        and serves the request.

        Only the registry check is relaxed. The model rules and the account's
        invoke rule run before anything is written; budget preflight,
        attribution, and usage accounting run unchanged.

        Args:
            requested_model: The client's requested model string.
            provider: Gateway protocol of the request.
            gateway_enabled_models: Authorized (model, alias) pairs for this
                principal, from the caller's resolution pass.

        Returns:
            The newly registered model, or ``None`` when preconditions fail
            (feature disabled, non-OpenAI protocol, non-Codex identifier, or
            no subscription-OAuth template) — the caller then raises 404.
        """
        if not settings.model_gateway_codex_family_autoregister_enabled:
            return None
        if provider != "openai" or not requested_model:
            return None
        base_requested = self._codex_autoregister_identifier(str(requested_model))
        if base_requested is None:
            return None

        template = self._codex_subscription_template(gateway_enabled_models)
        if (
            template is None
            or resolve_managed_agent_id_for_context(self.db, self.auth_context) is None
        ):
            return None
        alias = f"openai/{base_requested}"
        decision = self._admit_first_use(
            self._sibling_row(
                identifier=base_requested,
                alias=alias,
                template=template,
                provider_name="openai-codex",
                name_prefix="Codex CLI",
            ),
            str(requested_model),
            provider,
        )

        return self._autoregister_gateway_sibling(
            identifier=base_requested,
            alias=alias,
            template=template,
            requested_model=str(requested_model),
            via_entry=decision.via_entry,
            provider_name="openai-codex",
            source_agent="codex",
            managed_by="model-gateway codex-family autoregister",
            name_prefix="Codex CLI",
            description=(
                "Auto-registered by the model gateway for a Codex "
                "ChatGPT-OAuth request."
            ),
            log_label="Codex family",
        )

    def _autoregister_gateway_sibling(
        self,
        *,
        identifier: str,
        alias: str,
        template: models.AIModel,
        provider_name: str,
        source_agent: str,
        managed_by: str,
        name_prefix: str,
        description: str,
        log_label: str,
        requested_model: str,
        via_entry: Optional[str] = None,
        verification_outcome: Optional[str] = None,
    ) -> Optional[models.AIModel]:
        """Create a sibling models.AIModel + agent binding under a savepoint.

        A failure here must undo ONLY the auto-registration writes. A
        session-level rollback would also discard unrelated pending state
        from earlier in the request pipeline, so both rows flush inside one
        nested transaction (commit=False keeps the CRUD layer from committing
        the outer transaction mid-savepoint) and the final commit happens
        only after the savepoint released cleanly.

        ``verification_outcome`` records whether Anthropic was asked about the
        identifier and what it answered (``"verified"`` or ``"unverified"``
        for an inconclusive probe); ``None`` means verification was disabled.
        The value is written to ``meta_data.upstream_verification`` so an
        operator can tell a verified row from a fallback later.
        """
        managed_agent_id = resolve_managed_agent_id_for_context(
            self.db, self.auth_context
        )
        if managed_agent_id is None:
            # Principal-bound OAuth models are only authorized through an
            # agent binding; without an agent to bind, the new row would be
            # unauthorized for this credential on the very next request.
            return None

        account_id = self.auth_context.account_id
        for model in crud_ai_model.get_by_account(self.db, account_id=account_id):
            if (
                (model.model_identifier or "").strip() == identifier
                and model.credentials_secret_id == template.credentials_secret_id
            ):
                # Sequential retry / alternate spelling: the row already
                # exists. A unique index on the *effective* alias is
                # intentionally absent (see
                # ``CRUDAIModel._enforce_unique_gateway_alias``); this
                # lookup is the sequential idempotency so we do not
                # auto-suffix a duplicate sibling. Still bind this agent:
                # principal-bound OAuth is authorized per binding, and
                # another agent on the same secret must not 400. A slot a
                # re-onboard deactivated is reactivated in place.
                if bind_admitted_release(
                    self.db,
                    self.auth_context,
                    agent_id=managed_agent_id,
                    ai_model=model,
                ):
                    audit_admitted_release(
                        self.db,
                        self.auth_context,
                        agent_id=managed_agent_id,
                        ai_model=model,
                        requested_model=requested_model,
                        via_entry=via_entry,
                        upstream_verification=verification_outcome,
                    )
                self._authorized_model_ids_cache = None
                return model

        template_meta = (
            template.meta_data if isinstance(template.meta_data, dict) else {}
        )
        template_gateway = (
            template_meta.get("gateway")
            if isinstance(template_meta.get("gateway"), dict)
            else {}
        )
        created_meta: Dict[str, Any] = {
            "gateway": {
                "enabled": True,
                "url": template_gateway.get("url"),
                "provider_adapter": template_gateway.get("provider_adapter", "preloop"),
                "model_alias": alias,
            },
            "managed_by": managed_by,
            "source_agent": source_agent,
            "managed_agent_id": managed_agent_id,
            "autoregistered_from_ai_model_id": str(template.id),
        }
        if verification_outcome is not None:
            # Audit/catalog marker: "verified" means Anthropic answered 200 for
            # this id; "unverified" means the probe was inconclusive (other
            # status or transport error) and the row was registered as before.
            created_meta["upstream_verification"] = verification_outcome
        try:
            with self.db.begin_nested():
                created = crud_ai_model.create_with_account(
                    self.db,
                    obj_in={
                        "name": f"{name_prefix} {alias}",
                        "description": description,
                        "provider_name": provider_name,
                        "model_identifier": identifier,
                        "api_endpoint": template.api_endpoint,
                        "credentials_secret_id": template.credentials_secret_id,
                        "meta_data": created_meta,
                    },
                    account_id=account_id,
                    commit=False,
                )
                now = datetime.now(timezone.utc)
                crud_managed_agent_ai_model_binding.create(
                    self.db,
                    obj_in={
                        "account_id": account_id,
                        "managed_agent_id": managed_agent_id,
                        "ai_model_id": created.id,
                        "binding_type": "configured",
                        "config_key": f"{AUTOREGISTER_CONFIG_KEY_PREFIX}{identifier}",
                        "gateway_alias": alias,
                        "is_primary": False,
                        "status": "gateway_ready",
                        "first_seen_at": now,
                        "last_seen_at": now,
                    },
                    commit=False,
                )
            self.db.commit()
        except (SQLAlchemyError, ValueError):
            # begin_nested already rolled back to the savepoint; unrelated
            # pending session state from earlier in the pipeline survives.
            logger.warning("%s auto-registration failed for %s", log_label, identifier)
            return None
        # The memoized authorized-id set predates the new row and binding.
        self._authorized_model_ids_cache = None
        logger.info(
            "Auto-registered %s model %s for managed agent %s",
            log_label,
            alias,
            managed_agent_id,
        )
        audit_admitted_release(
            self.db,
            self.auth_context,
            agent_id=managed_agent_id,
            ai_model=created,
            requested_model=requested_model,
            via_entry=via_entry,
            row_created=True,
            upstream_verification=verification_outcome,
        )
        return created

    def _is_openai_codex_model(self, ai_model: GatewayModel) -> bool:
        return (ai_model.provider_name or "").strip().lower() == "openai-codex"

    def _resolve_openai_codex_credentials(
        self, ai_model: GatewayModel, *, rejected_access: Optional[str] = None
    ) -> ResolvedModelCredentials | GatewayCodexCredentials:
        # Reset per request (mirrors _build_completion_kwargs) so an errored
        # resolution never leaves a stale value on the usage row.
        self._last_upstream_credential_type = None
        self._last_alibaba_cache_mode = None
        if self._owns_db_session:
            ai_model = self._model_for_credentials(ai_model)
        if self.private_review_pin is not None:
            private_review.describe(
                self.auth_context, ai_model, self.private_review_pin
            )
        try:
            resolved = get_secret_service().resolve_ai_model_credentials(
                ai_model,
                db=self.db,
                allow_refresh=True,
                rejected_access=rejected_access,
            )
        except CredentialRefreshError as exc:
            raise _refresh_failure_error("openai", exc) from exc
        if (
            not resolved
            or resolved.credential_type != OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
        ):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="OpenAI Codex OAuth credentials are not configured",
            )
        if self.private_review_pin is not None and str(
            resolved.secret_reference_id
        ) != str(ai_model.credentials_secret_id):
            raise private_review.denied()
        # Codex always authenticates upstream via subscription OAuth: no
        # marginal dollar cost, so savings denominate as rate-limit window.
        self._last_upstream_credential_type = "oauth"
        payload = resolved.payload or {}
        if not resolved.value or not payload.get("account_id"):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="OpenAI Codex OAuth credentials are incomplete",
            )
        if self._owns_db_session:
            return GatewayCodexCredentials(
                value=str(resolved.value), account_id=str(payload["account_id"])
            )
        return resolved

    # Parameters the ChatGPT Codex backend accepts, measured empirically
    # against ``chatgpt.com/backend-api/codex/responses`` (2026-07-30).
    # The backend rejects EVERY other top-level key with HTTP 400
    # ``{"detail": "Unsupported parameter: <name>"}``, including standard
    # Responses-API tunables such as ``max_output_tokens``, ``temperature``
    # and ``top_p``, so there is no translation target for token limits:
    # they must be dropped. ``store`` must be present and exactly ``false``
    # (absent or ``true`` both fail with "Store must be set to false").
    _CODEX_SUPPORTED_PARAMS = frozenset(
        {
            "model",
            "instructions",
            "input",
            "store",
            "stream",
            "tools",
            "tool_choice",
            "parallel_tool_calls",
            "reasoning",
            "include",
            "prompt_cache_key",
            "text",
        }
    )

    def _sanitize_openai_codex_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Reduce a payload to the parameter set the Codex backend accepts.

        The subscription-OAuth Codex backend is strict: any top-level key
        outside ``_CODEX_SUPPORTED_PARAMS`` fails the whole request with
        HTTP 400 ``Unsupported parameter: <name>`` (prod failure 2026-07-29
        22:22 UTC: Hermes sent ``max_completion_tokens`` and every request
        died; follow-up to issue #109). ``max_completion_tokens`` has no
        accepted equivalent (``max_output_tokens`` and ``max_tokens`` are
        rejected too), so unsupported tunables are dropped rather than
        translated. The one translation we can do: ``reasoning_effort``
        (chat-completions form) becomes ``reasoning: {"effort": ...}``.

        Args:
            payload: The candidate upstream payload (already deep-copied).

        Returns:
            The payload containing only supported keys, with ``store``
            forced to ``False``.
        """
        sanitized: Dict[str, Any] = {}
        dropped: List[str] = []
        for key, value in payload.items():
            if key in self._CODEX_SUPPORTED_PARAMS:
                sanitized[key] = value
                continue
            if (
                key == "reasoning_effort"
                and isinstance(value, str)
                and not isinstance(payload.get("reasoning"), dict)
            ):
                sanitized["reasoning"] = {"effort": value}
                continue
            dropped.append(key)
        # Codex rejects requests without ``store: false`` (HTTP 400 "Store
        # must be set to false"); force it regardless of client input.
        sanitized["store"] = False
        if dropped:
            # Count only: client-chosen key names can carry credentials
            # (``api_key``, custom headers) and must not reach logs.
            logger.debug(
                "Dropped %d parameter(s) unsupported by the OpenAI Codex backend",
                len(dropped),
            )
        return sanitized

    def _build_openai_codex_payload(
        self, ai_model: GatewayModel, payload: Dict[str, Any], *, stream: bool = False
    ) -> Dict[str, Any]:
        # The ChatGPT Codex backend receives the client's raw ``input``, so
        # call_id-less cross-chat deliveries need the same rewrite as the
        # native passthrough (#1113).
        upstream_payload = self._sanitize_openai_codex_payload(
            json.loads(json.dumps(rewrite_crosschat_responses_input(payload)))
        )
        upstream_payload["model"] = ai_model.model_identifier
        if stream:
            upstream_payload["stream"] = True
        self._upstream_is_openrouter = False
        self._record_effective_request_parameters(upstream_payload)
        self._check_context_window(
            ai_model, upstream_payload, gateway_provider="openai"
        )
        return upstream_payload

    # Default ``instructions`` used when a chat-completions request targets a
    # Codex OAuth model but provides no system message. Codex requires the
    # ``instructions`` field to be a non-empty string, so we always supply one.
    _DEFAULT_CODEX_INSTRUCTIONS = (
        "You are a helpful assistant operating through the Preloop model "
        "gateway. Follow the user's instructions carefully and use the "
        "provided tools when appropriate."
    )

    def _build_openai_codex_payload_from_chat_completion(
        self,
        *,
        payload: Dict[str, Any],
        messages: List[Dict[str, Any]],
        ai_model: Optional[GatewayModel] = None,
    ) -> Dict[str, Any]:
        """Translate a chat-completions payload into a Codex Responses-API one.

        The OpenAI Codex backend exposes a Responses-API style endpoint, which
        differs from chat-completions in three important ways:

        1. System prompts are passed via the top-level ``instructions`` field,
           not as a ``role: system`` message inside ``input``. The endpoint
           rejects requests without ``instructions`` (HTTP 400 "Instructions
           are required").
        2. Tool calls produced by the assistant must be encoded as
           ``function_call`` items, and tool results as ``function_call_output``
           items, rather than as ``role: assistant``/``role: tool`` messages.
        3. Assistant text must use the ``output_text`` content type while user
           text uses ``input_text``.

        This helper performs the lossless translation so chat-completions
        clients (e.g. Hermes via ``provider: custom``) can transparently target
        a Codex OAuth model, including across multi-turn tool conversations.
        """

        instructions_parts: List[str] = []
        input_items: List[Dict[str, Any]] = []

        for message in messages:
            role = message.get("role")
            text = self._content_to_text(message.get("content", ""))

            if role == "system":
                if text:
                    instructions_parts.append(text)
                continue

            if role == "tool":
                call_id = message.get("tool_call_id")
                if not call_id:
                    # Without a call_id we cannot link the result back to a
                    # function_call, so drop it rather than send an item
                    # Codex would reject.
                    continue
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": str(call_id),
                        "output": text,
                    }
                )
                continue

            if role == "assistant":
                tool_calls = message.get("tool_calls") or []
                if text:
                    input_items.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [
                                {"type": "output_text", "text": text},
                            ],
                        }
                    )
                for tool_call in tool_calls:
                    if not isinstance(tool_call, dict):
                        continue
                    function = tool_call.get("function") or {}
                    call_id = tool_call.get("id") or function.get("id")
                    if not call_id:
                        continue
                    arguments = function.get("arguments", "")
                    if not isinstance(arguments, str):
                        try:
                            arguments = json.dumps(arguments)
                        except (TypeError, ValueError):
                            arguments = str(arguments)
                    input_items.append(
                        {
                            "type": "function_call",
                            "call_id": str(call_id),
                            "name": function.get("name", ""),
                            "arguments": arguments,
                        }
                    )
                continue

            # user / developer / function / unknown roles → input message
            input_items.append(
                {
                    "type": "message",
                    "role": role or "user",
                    "content": [
                        {"type": "input_text", "text": text},
                    ],
                }
            )

        # ``instructions`` is required by the Codex Responses endpoint. Prefer
        # any explicit value passed through, then any synthesised system
        # messages, and finally fall back to a generic default.
        explicit_instructions = payload.get("instructions")
        if isinstance(explicit_instructions, str) and explicit_instructions.strip():
            instructions = explicit_instructions
        elif instructions_parts:
            instructions = "\n\n".join(instructions_parts)
        else:
            instructions = self._DEFAULT_CODEX_INSTRUCTIONS

        upstream_payload: Dict[str, Any] = {
            # The Codex Responses backend identifies models by the upstream
            # provider's identifier (e.g. ``gpt-5-codex``), not the gateway
            # alias the chat-completions client passed in.
            "model": (
                ai_model.model_identifier
                if ai_model is not None
                else payload.get("model")
            ),
            "input": input_items,
            "instructions": instructions,
            # Codex rejects requests without ``store: false`` (HTTP 400 "Store
            # must be set to false"). The native codex-cli always sends this
            # flag; we must replicate it for chat-completion clients too.
            "store": False,
        }
        # Only ``parallel_tool_calls`` survives among the chat-completions
        # tunables: the Codex backend rejects ``temperature``, ``top_p``,
        # ``max_completion_tokens``, ``max_output_tokens`` and ``max_tokens``
        # outright with HTTP 400 ``Unsupported parameter`` (measured
        # 2026-07-30; prod failure 2026-07-29 22:22 UTC when Hermes sent
        # ``max_completion_tokens``). There is no accepted token-limit
        # parameter to translate to, so they are dropped and logged.
        if payload.get("parallel_tool_calls") is not None:
            upstream_payload["parallel_tool_calls"] = payload["parallel_tool_calls"]
        if isinstance(payload.get("reasoning"), dict):
            upstream_payload["reasoning"] = payload["reasoning"]
        elif isinstance(payload.get("reasoning_effort"), str):
            # chat-completions ``reasoning_effort`` maps onto the accepted
            # Responses-API ``reasoning.effort`` field.
            upstream_payload["reasoning"] = {"effort": payload["reasoning_effort"]}
        dropped = sorted(
            key
            for key in payload
            if key not in self._CODEX_SUPPORTED_PARAMS
            and key
            not in {
                # Consumed by this translation (or intentionally mapped).
                "messages",
                "reasoning_effort",
                # Belong to the chat-completions envelope, not the upstream.
                "stream",
                "stream_options",
            }
            and payload.get(key) is not None
        )
        if dropped:
            logger.debug(
                "Dropped chat-completion parameters unsupported by the "
                "OpenAI Codex backend: %s",
                dropped,
            )

        # Tools and tool_choice need shape translation: chat-completions nests
        # the function spec under a ``function`` key, while the Codex Responses
        # API expects the function fields (``name``, ``description``,
        # ``parameters``, ``strict``) to be flattened onto the tool entry
        # itself. Sending the chat-completions shape unchanged triggers
        # ``HTTP 400: Missing required parameter: 'tools[0].name'``.
        translated_tools = self._translate_chat_tools_to_codex(payload.get("tools"))
        if translated_tools is not None:
            upstream_payload["tools"] = translated_tools
        translated_tool_choice = self._translate_chat_tool_choice_to_codex(
            payload.get("tool_choice")
        )
        if translated_tool_choice is not None:
            upstream_payload["tool_choice"] = translated_tool_choice

        return upstream_payload

    @staticmethod
    def _translate_chat_tools_to_codex(
        tools: Any,
    ) -> Optional[List[Dict[str, Any]]]:
        """Convert chat-completions ``tools`` into Codex Responses-API form.

        Chat-completions tools look like::

            {"type": "function",
             "function": {"name": ..., "description": ..., "parameters": ...}}

        Codex (and the OpenAI Responses API in general) expects the function
        spec to be flattened onto the tool entry itself::

            {"type": "function", "name": ..., "description": ...,
             "parameters": ..., "strict": ...}

        Non-function tools (already in Responses-API form, or any other
        ``type``) are passed through verbatim so we don't break any
        future-Codex tool kind we don't yet know about.
        """
        if tools is None:
            return None
        if not isinstance(tools, list):
            return tools  # type: ignore[return-value]

        translated: List[Dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                translated.append(tool)
                continue
            function = tool.get("function")
            if tool.get("type") == "function" and isinstance(function, dict):
                flattened: Dict[str, Any] = {"type": "function"}
                if "name" in function:
                    flattened["name"] = function["name"]
                if "description" in function:
                    flattened["description"] = function["description"]
                if "parameters" in function:
                    flattened["parameters"] = function["parameters"]
                if "strict" in function:
                    flattened["strict"] = function["strict"]
                # Preserve any additional top-level fields the caller set
                # directly on the tool entry (e.g. ``strict`` at the top
                # level), but never let ``function`` leak through.
                for key, value in tool.items():
                    if key in {"function", "type"}:
                        continue
                    flattened.setdefault(key, value)
                translated.append(flattened)
            else:
                translated.append(tool)
        return translated

    @staticmethod
    def _translate_chat_tool_choice_to_codex(tool_choice: Any) -> Any:
        """Convert chat-completions ``tool_choice`` into Codex/Responses form.

        Chat-completions encodes a forced function call as
        ``{"type": "function", "function": {"name": "foo"}}``. The Codex
        Responses API expects ``{"type": "function", "name": "foo"}``. Plain
        string values (``"auto"``, ``"none"``, ``"required"``) and any unknown
        shapes are returned untouched.
        """
        if tool_choice is None:
            return None
        if not isinstance(tool_choice, dict):
            return tool_choice
        function = tool_choice.get("function")
        if tool_choice.get("type") == "function" and isinstance(function, dict):
            flattened: Dict[str, Any] = {"type": "function"}
            if "name" in function:
                flattened["name"] = function["name"]
            return flattened
        return tool_choice

    def _codex_response_to_chat_completion_dict(
        self, response_dict: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Convert a Codex/Responses-API response into chat-completion shape.

        The OpenAI Codex backend returns Responses-API style payloads regardless
        of the gateway endpoint we surface to clients. When a chat-completions
        client (e.g. Hermes via ``provider: custom``) targets a Codex OAuth
        model, we still need to emit an OpenAI chat-completions response. This
        helper performs the lossless transcoding so downstream extractors that
        expect ``choices[0].message`` continue to work.
        """

        assistant_text_parts: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        output_items = response_dict.get("output") or []
        if isinstance(output_items, list):
            for item in output_items:
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type")
                if item_type == "message" and item.get("role") == "assistant":
                    for part in item.get("content") or []:
                        if not isinstance(part, dict):
                            continue
                        if part.get("type") in {"output_text", "text"}:
                            assistant_text_parts.append(str(part.get("text", "")))
                elif item_type == "function_call":
                    call_id = (
                        item.get("call_id")
                        or item.get("id")
                        or f"call_{len(tool_calls)}"
                    )
                    tool_calls.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": item.get("name", ""),
                                "arguments": item.get("arguments", ""),
                            },
                        }
                    )

        assistant_text = "".join(assistant_text_parts)
        if not assistant_text:
            fallback = response_dict.get("output_text")
            if fallback:
                assistant_text = str(fallback).strip()

        message: Dict[str, Any] = {"role": "assistant", "content": assistant_text}
        if tool_calls:
            message["tool_calls"] = tool_calls

        finish_reason = "tool_calls" if tool_calls and not assistant_text else "stop"

        return {
            "id": response_dict.get("id", f"chatcmpl_{int(time.time())}"),
            "object": "chat.completion",
            "created": response_dict.get(
                "created", response_dict.get("created_at", int(time.time()))
            ),
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": response_dict.get("usage", {}),
        }

    def _create_openai_codex_response(
        self, ai_model: GatewayModel, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Call the Codex Responses backend and return the final response dict.

        The Codex Responses backend now rejects non-streaming requests with
        ``HTTP 400: Stream must be set to true``. We therefore always send
        ``stream: true`` and consume the SSE stream until the terminal
        ``response.completed`` event, whose ``response`` field contains the
        fully assembled response object. Callers continue to receive a single
        Responses-API style ``dict`` so the surrounding code is unchanged.
        """
        credentials = self._resolve_openai_codex_credentials(ai_model)
        upstream_payload = self._build_openai_codex_payload(
            ai_model, payload, stream=True
        )
        headers = {
            "Authorization": f"Bearer {credentials.value}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "OpenAI-Beta": "responses=experimental",
            "chatgpt-account-id": str(credentials.payload.get("account_id")),
            "originator": "preloop",
            "User-Agent": "Preloop/1.0",
        }
        routing = dict(getattr(self, "_codex_routing_headers", None) or {})
        if "session-id" not in routing:
            # Mirror codex-rs client.rs: the Responses session-id defaults to
            # the prompt_cache_key, which is what ChatGPT keys affinity on.
            fallback = _bounded_header_value(
                upstream_payload.get("prompt_cache_key"),
                _CODEX_ROUTING_HEADER_LIMITS["session-id"],
            )
            if fallback is not None:
                routing["session-id"] = fallback
        headers.update(routing)
        from preloop.services.hosted_spend_guard import guard_unmetered_hosted_call

        with self._meter_refusals("openai"):
            guard_unmetered_hosted_call(
                ai_model, account_id=self.auth_context.account_id
            )
        self._refuse_unbounded_agent_call()
        self._codex_transport_meta = {"transport": "http"}
        # Resolved while the DB phase is still open (account override).
        self._codex_ws_override_source = None
        if self.private_review_pin is not None:
            private_review.validate_request([self.private_review_pin], upstream_payload)
            if (
                upstream_payload.get("store") is not False
                or upstream_payload.get("model") != ai_model.model_identifier
            ):
                raise private_review.denied()
        use_websocket = (
            self.private_review_pin is None
            and self._codex_upstream_ws_enabled(ai_model)
        )
        # Which switch decided the transport (model | account | global).
        override_source = getattr(self, "_codex_ws_override_source", None)
        if override_source:
            self._codex_transport_meta["ws_override_source"] = override_source
        self.release_db_for_wait(ai_model)
        if use_websocket:
            ws_response = self._create_openai_codex_response_ws(
                credentials=credentials,
                upstream_payload=upstream_payload,
                routing=routing,
            )
            if ws_response is not None:
                return ws_response
        req = urllib_request.Request(
            "https://chatgpt.com/backend-api/codex/responses",
            data=json.dumps(upstream_payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        refreshed = False

        def _open_response() -> Any:
            nonlocal refreshed
            while True:
                try:
                    if self.private_review_pin is not None:
                        self._private_dispatches += 1
                        return private_review.dispatch(req)
                    return urllib_request.urlopen(req, timeout=600)
                except urllib_error.HTTPError as exc:
                    try:
                        detail = exc.read().decode("utf-8", "ignore")
                    finally:
                        exc.close()
                    if (
                        exc.code == 401
                        and not refreshed
                        and (
                            "authentication token has expired" in detail.lower()
                            or "token_expired" in detail.lower()
                        )
                    ):
                        refreshed = True
                        try:
                            current = self._resolve_openai_codex_credentials(
                                ai_model, rejected_access=credentials.value
                            )
                        finally:
                            self.release_db_for_wait(ai_model)
                        if current.value != credentials.value and current.payload.get(
                            "account_id"
                        ) == credentials.payload.get("account_id"):
                            req.add_header("Authorization", f"Bearer {current.value}")
                            continue
                    raise self._openai_passthrough_raw_error(
                        exc.code,
                        detail,
                        httpx.Headers(list((exc.headers or {}).items())),
                    ) from exc

        # Only the handshake can be replayed safely. Once a body is opened,
        # aggregation stays outside the retry boundary to avoid duplicate turns.
        response = self._run_with_upstream_retries(
            "openai", _open_response, ai_model=ai_model
        )
        try:
            with response as stream_response:
                self._capture_rate_limit_headers(
                    getattr(stream_response, "headers", None)
                )
                self._capture_codex_turn_state(
                    getattr(stream_response, "headers", None)
                )
                return self._aggregate_codex_sse_stream(stream_response)
        except urllib_error.HTTPError as exc:
            self._capture_rate_limit_headers(getattr(exc, "headers", None))
            detail = exc.read().decode("utf-8", "ignore")
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=exc.code,
                message=detail or "OpenAI Codex upstream request failed",
            ) from exc
        except (urllib_error.URLError, ConnectionError, TimeoutError) as exc:
            if self._fallback:
                raise self._normalize_upstream_error(
                    "openai", exc, ai_model=ai_model
                ) from exc
            if not isinstance(exc, urllib_error.URLError):
                raise
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=502,
                message=f"OpenAI Codex upstream request failed: {exc.reason}",
            ) from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=502,
                message="OpenAI Codex upstream returned invalid JSON",
            ) from exc

    def _codex_upstream_ws_enabled(self, ai_model: Any = None) -> bool:
        """Whether this call may use the upstream Responses WebSocket (#1454).

        Precedence (first boolean wins): the model's
        ``meta_data.codex_upstream_websocket`` (openai-codex models only),
        then the account's ``meta_data.codex_upstream_websocket``, then the
        global ``CODEX_UPSTREAM_WEBSOCKET`` setting. The switch that applied
        is kept in ``self._codex_ws_override_source`` for the usage row.
        """
        model_override = None
        if (
            ai_model is not None
            and str(getattr(ai_model, "provider_name", "") or "").strip().lower()
            == "openai-codex"
        ):
            model_meta = getattr(ai_model, "meta_data", None)
            if isinstance(model_meta, dict):
                model_override = model_meta.get(CODEX_UPSTREAM_WS_ACCOUNT_SETTING)
        if isinstance(model_override, bool):
            self._codex_ws_override_source = "model"
            return model_override
        enabled = bool(getattr(settings, "codex_upstream_websocket", False))
        source = "global"
        try:
            from preloop.models.crud import crud_account

            account = crud_account.get(self.db, id=self.auth_context.account_id)
            meta = getattr(account, "meta_data", None) if account else None
            override = (
                meta.get(CODEX_UPSTREAM_WS_ACCOUNT_SETTING)
                if isinstance(meta, dict)
                else None
            )
            if isinstance(override, bool):
                enabled = override
                source = "account"
        except Exception:  # noqa: BLE001 - the flag lookup must never fail a call
            logger.debug("Codex WS account override lookup failed", exc_info=True)
        self._codex_ws_override_source = source
        return enabled

    def _codex_ws_fallback(self, reason: str, action: str) -> None:
        """Count and log one transport fallback (reason only; no bodies/tokens)."""
        codex_ws.count(f"fallback_{reason}")
        logger.info(
            "Codex upstream WS fallback: reason=%s action=%s account=%s",
            reason,
            action,
            self.auth_context.account_id,
        )

    def _iter_codex_ws_events(
        self, entry: "codex_ws.WsEntry", frame: Dict[str, Any]
    ) -> Iterator[Dict[str, Any]]:
        """Relay WS events, capturing turn state and rate limits on the way."""
        for event in codex_ws.iter_frame_events(entry.socket, frame, timeout=600):
            if event.get("type") in {"codex.response.metadata", "response.metadata"}:
                meta_headers = event.get("headers")
                if isinstance(meta_headers, dict):
                    self._capture_rate_limit_headers(meta_headers)
                    lowered = {str(k).lower(): v for k, v in meta_headers.items()}
                    self._capture_codex_turn_state(lowered)
            yield event

    def _create_openai_codex_response_ws(
        self,
        *,
        credentials: Any,
        upstream_payload: Dict[str, Any],
        routing: Mapping[str, str],
    ) -> Optional[Dict[str, Any]]:
        """Send one Codex call over the warm upstream WebSocket.

        Returns the aggregated response, or ``None`` when this call must use
        the HTTP path instead (no session id, socket busy, handshake refused,
        transport failure on a fresh socket). Raises ``ModelGatewayAPIError``
        for upstream errors the HTTP path would also have surfaced.
        """
        session_id = routing.get("session-id")
        if not session_id:
            self._codex_ws_fallback("no_session_id", "http")
            return None
        registry = codex_ws.REGISTRY
        registry.configure(
            max_entries=getattr(settings, "codex_upstream_websocket_max_sockets", None),
            idle_timeout_s=getattr(
                settings, "codex_upstream_websocket_idle_seconds", None
            ),
            http_only_ttl_s=getattr(
                settings, "codex_upstream_websocket_http_only_seconds", None
            ),
        )
        registry.sweep()
        key = (str(self.auth_context.account_id), session_id)
        http_only = registry.http_only_reason(key)
        if http_only is not None:
            codex_ws.count("http_only_skip")
            return None
        upstream_account = str(credentials.payload.get("account_id"))
        digest = codex_ws.auth_digest(str(credentials.value), upstream_account)
        handshake_headers = {
            "Authorization": f"Bearer {credentials.value}",
            "chatgpt-account-id": upstream_account,
            "OpenAI-Beta": codex_ws.CODEX_WS_BETA,
            "originator": "preloop",
            "User-Agent": "Preloop/1.0",
        }
        handshake_headers.update(
            {k: v for k, v in routing.items() if k != CODEX_TURN_STATE_HEADER}
        )
        # The client's replayed turn state rides in client_metadata on WS.
        turn_state = routing.get(CODEX_TURN_STATE_HEADER)

        for attempt in (0, 1):
            entry = registry.get(key)
            if entry is not None:
                drop_reason = (
                    "auth_changed"
                    if entry.auth_digest != digest
                    else registry.expiry_reason(entry)
                )
                if drop_reason is not None and entry.lock.acquire(blocking=False):
                    try:
                        # Retire under the lock so no request can pick it up.
                        registry.drop(entry)
                    finally:
                        entry.lock.release()
                    self._codex_ws_fallback(drop_reason, "reconnect_full")
                    entry = None
            warm = entry is not None
            if entry is None:
                try:
                    socket, handshake_turn_state = codex_ws.default_connect(
                        dict(handshake_headers), open_timeout=20
                    )
                except codex_ws.CodexWsHandshakeError as exc:
                    codex_ws.count("handshake_failure")
                    registry.mark_http_only(key, exc.reason)
                    self._codex_ws_fallback(f"handshake_{exc.reason}", "http")
                    return None
                if handshake_turn_state:
                    self._capture_codex_turn_state(
                        {CODEX_TURN_STATE_HEADER: handshake_turn_state}
                    )
                now = registry.clock()
                entry = codex_ws.WsEntry(
                    key=key,
                    socket=socket,
                    auth_digest=digest,
                    opened_at=now,
                    last_used=now,
                )
                registry.put(entry)
                codex_ws.count("socket_opened")
            if not entry.lock.acquire(blocking=False):
                # Another request of this session is in flight on the socket.
                self._codex_ws_fallback("socket_busy", "http")
                return None
            if entry.retired:
                # Evicted or replaced between lookup and lock; never reuse.
                # Close here too: put() leaves a replaced in-flight entry to
                # its lock holder, and that may be this request.
                entry.close()
                entry.lock.release()
                self._codex_ws_fallback("socket_retired", "http")
                return None
            try:
                codex_ws.count("socket_reused" if warm else "socket_new")
                plan = codex_ws.plan_request(entry, upstream_payload)
                frame = codex_ws.build_frame(upstream_payload, plan, turn_state)
                try:
                    response = self._aggregate_codex_events(
                        self._iter_codex_ws_events(entry, frame)
                    )
                except codex_ws.CodexWsTransportError as exc:
                    registry.drop(entry)
                    if warm and attempt == 0:
                        self._codex_ws_fallback("socket_closed", "reconnect_full")
                        continue
                    self._codex_ws_fallback(f"transport_{exc}", "http")
                    return None
                except (codex_ws.CodexWsUpstreamError, ModelGatewayAPIError) as exc:
                    registry.drop(entry)
                    status = getattr(exc, "status", None) or getattr(
                        exc, "status_code", 502
                    )
                    code = getattr(exc, "code", None)
                    if plan.mode == "incremental" and attempt == 0 and status != 429:
                        self._codex_ws_fallback(
                            code
                            if code == codex_ws.PREVIOUS_RESPONSE_NOT_FOUND
                            else "continuation_error",
                            "reconnect_full",
                        )
                        continue
                    if isinstance(exc, ModelGatewayAPIError):
                        raise
                    raise ModelGatewayAPIError(
                        provider="openai",
                        status_code=status,
                        message=exc.message,
                    ) from exc
                entry.fingerprint = codex_ws.request_fingerprint(upstream_payload)
                sent_input = upstream_payload.get("input")
                # Only a list input can anchor a continuation.
                entry.last_input = (
                    list(sent_input) if isinstance(sent_input, list) else None
                )
                entry.last_response_id = response.get("id")
                entry.last_output = list(response.get("output") or [])
                entry.last_used = registry.clock()
                codex_ws.count(f"mode_{plan.mode}")
                if plan.mode == "full":
                    codex_ws.count(f"full_reason_{plan.reason}")
                self._codex_transport_meta = {
                    **(self._codex_transport_meta or {}),
                    "transport": "ws",
                    "ws_mode": plan.mode,
                }
                return response
            finally:
                if entry.retired:
                    entry.close()
                entry.lock.release()
        return None

    def _capture_codex_turn_state(self, headers: Any) -> None:
        """Remember the upstream sticky-routing token for the client."""
        if headers is None or not hasattr(headers, "get"):
            return
        value = _bounded_header_value(
            headers.get(CODEX_TURN_STATE_HEADER),
            _CODEX_ROUTING_HEADER_LIMITS[CODEX_TURN_STATE_HEADER],
        )
        if value is not None:
            self.codex_turn_state = value

    def _aggregate_codex_sse_stream(self, response: Any) -> Dict[str, Any]:
        """Aggregate a Codex Responses SSE stream into a final response dict."""
        return self._aggregate_codex_events(self._iter_sse_events(response))

    def _aggregate_codex_events(
        self, events: Iterable[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Aggregate Codex Responses events (SSE or WebSocket) into a response.

        Codex (``chatgpt.com/backend-api/codex/responses``) emits typed SSE
        events. We deliberately avoid trusting the terminal
        ``response.completed`` event as the source of truth: that event is
        known to embed the full ~30 KB system prompt and is therefore both
        slow and prone to truncation across SSE buffers (see vercel/ai#14473
        and the OpenAI Codex CLI's own SSE strategy of *skipping* truncated
        ``response.*`` status events). Instead we incrementally build the
        output from the small, reliable streaming events:

        * ``response.output_item.added`` / ``response.output_item.done``
          announce ``message`` and ``function_call`` items.
        * ``response.output_text.delta`` / ``response.output_text.done``
          carry assistant text per item.
        * ``response.function_call_arguments.delta`` /
          ``response.function_call_arguments.done`` carry the arguments JSON
          per ``function_call`` item.
        * ``response.failed`` / ``response.error`` carry upstream errors.

        This matches the official Codex CLI behaviour and means tool-only
        turns (which produce zero text deltas, only function-call argument
        deltas) still surface their tool calls — the original failure mode
        Hermes hit when asking ``pay $6 to Joe``.
        """
        items_by_id: Dict[str, Dict[str, Any]] = {}
        item_order: List[str] = []
        text_by_item: Dict[str, List[str]] = {}
        args_by_item: Dict[str, List[str]] = {}
        last_response_id: Optional[str] = None
        usage: Optional[Dict[str, Any]] = None
        completed_response: Optional[Dict[str, Any]] = None
        upstream_error: Optional[Dict[str, Any]] = None

        def _ensure_item(item_id: Optional[str], default: Dict[str, Any]) -> str:
            key = item_id or f"_synthetic_{len(item_order)}"
            if key not in items_by_id:
                items_by_id[key] = default
                item_order.append(key)
            return key

        for event in events:
            self._observe_first_model_response()
            event_type = event.get("type")

            if event_type in {"response.created", "response.in_progress"}:
                resp = event.get("response")
                if isinstance(resp, dict):
                    last_response_id = resp.get("id") or last_response_id
                    maybe_usage = resp.get("usage")
                    if isinstance(maybe_usage, dict):
                        usage = maybe_usage
                continue

            if event_type in {
                "response.output_item.added",
                "response.output_item.done",
            }:
                item = event.get("item")
                if not isinstance(item, dict):
                    continue
                item_id = item.get("id")
                key = _ensure_item(item_id, item.copy())
                # On ``done`` the item carries the complete state (e.g. final
                # arguments string for a ``function_call``); merge it in.
                if event_type == "response.output_item.done":
                    items_by_id[key] = {**items_by_id[key], **item}
                continue

            if event_type == "response.output_text.delta":
                item_id = event.get("item_id")
                if not item_id:
                    continue
                delta = event.get("delta")
                if isinstance(delta, str) and delta:
                    text_by_item.setdefault(item_id, []).append(delta)
                continue

            if event_type == "response.output_text.done":
                item_id = event.get("item_id")
                final_text = event.get("text")
                if item_id and isinstance(final_text, str):
                    # Replace any deltas with the authoritative final text.
                    text_by_item[item_id] = [final_text]
                continue

            if event_type == "response.function_call_arguments.delta":
                item_id = event.get("item_id")
                if not item_id:
                    continue
                delta = event.get("delta")
                if isinstance(delta, str) and delta:
                    args_by_item.setdefault(item_id, []).append(delta)
                continue

            if event_type == "response.function_call_arguments.done":
                item_id = event.get("item_id")
                final_args = event.get("arguments")
                if item_id and isinstance(final_args, str):
                    args_by_item[item_id] = [final_args]
                continue

            if event_type == "response.completed":
                resp = event.get("response")
                if isinstance(resp, dict):
                    completed_response = resp
                    last_response_id = resp.get("id") or last_response_id
                    maybe_usage = resp.get("usage")
                    if isinstance(maybe_usage, dict):
                        usage = maybe_usage
                break

            if event_type in {"response.failed", "response.error", "error"}:
                resp = event.get("response") or event
                if isinstance(resp, dict):
                    upstream_error = resp.get("error") or resp
                continue

            # Unknown event type — ignore to stay forward-compatible with
            # future Codex event kinds (reasoning summaries, web search, …).

        if upstream_error is not None:
            if self._fallback and (failure := event_error(upstream_error)):
                raise self._normalize_upstream_error("openai", failure) from failure
            message = "Codex upstream returned an error"
            if isinstance(upstream_error, dict):
                message = (
                    upstream_error.get("message")
                    or upstream_error.get("detail")
                    or message
                )
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=502,
                message=str(message),
            )

        # Never promote an unfinished tool call to response.completed. Codex
        # persists these items and replays them on resume; an empty or partial
        # arguments string can then make every subsequent request fail.
        # Inspect both sources: a statusless streamed item must not hide an
        # explicitly unfinished item in the terminal response.
        candidate_items = list(items_by_id.values())
        terminal_output = (completed_response or {}).get("output")
        if isinstance(terminal_output, list):
            candidate_items.extend(terminal_output)
        for item in candidate_items:
            if not isinstance(item, dict):
                continue
            if item.get("type") in {"function_call", "custom_tool_call"} and item.get(
                "status"
            ) in {"in_progress", "incomplete"}:
                raise ModelGatewayAPIError(
                    provider="openai",
                    status_code=502,
                    message="Codex upstream returned an unfinished tool call",
                )

        # Materialise final ``output`` items from the per-item buffers.
        output: List[Dict[str, Any]] = []
        aggregate_text_parts: List[str] = []
        for key in item_order:
            item = dict(items_by_id[key])
            item_type = item.get("type")
            if item_type == "message":
                text = "".join(text_by_item.get(item.get("id") or key, []))
                if text:
                    item["content"] = [{"type": "output_text", "text": text}]
                    aggregate_text_parts.append(text)
                else:
                    item.setdefault("content", item.get("content") or [])
                output.append(item)
            elif item_type == "function_call":
                args = "".join(args_by_item.get(item.get("id") or key, []))
                if args or not item.get("arguments"):
                    item["arguments"] = args
                output.append(item)
            else:
                output.append(item)

        # If we somehow never observed any items but ``response.completed``
        # gave us a populated payload, prefer that as a last-resort fallback.
        if not output and completed_response is not None:
            return completed_response

        aggregate_text = "".join(aggregate_text_parts)
        return {
            "id": last_response_id
            or (completed_response or {}).get("id")
            or f"resp_{int(time.time())}",
            "output": output,
            "output_text": aggregate_text,
            "usage": usage or (completed_response or {}).get("usage") or {},
        }

    @staticmethod
    def _iter_sse_events(response: Any) -> Iterator[Dict[str, Any]]:
        """Yield decoded JSON event payloads from a Codex SSE stream.

        Codex emits standard ``text/event-stream`` records: blank-line
        delimited blocks of ``event:`` and ``data:`` fields. For our purposes
        we only care about the JSON ``data:`` payload (the ``event:`` line
        duplicates ``data.type`` so we read the type from the JSON).

        Per the official Codex CLI strategy, JSON parse failures on individual
        events are *skipped* rather than fatal — large ``response.completed``
        events occasionally arrive truncated and we must keep consuming the
        smaller delta events that follow.
        """
        data_lines: List[str] = []
        for raw_line in response:
            if isinstance(raw_line, bytes):
                line = raw_line.decode("utf-8", "ignore")
            else:
                line = str(raw_line)
            line = line.rstrip("\r\n")
            if not line:
                if data_lines:
                    payload_text = "\n".join(data_lines).strip()
                    data_lines = []
                    if payload_text and payload_text != "[DONE]":
                        try:
                            yield json.loads(payload_text)
                        except json.JSONDecodeError:
                            logger.debug(
                                "Skipping unparseable Codex SSE event (%d bytes)",
                                len(payload_text),
                            )
                            continue
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            # Ignore ``event:``, ``id:``, comments, etc. — we read the type
            # from the JSON payload itself.

        if data_lines:
            payload_text = "\n".join(data_lines).strip()
            if payload_text and payload_text != "[DONE]":
                try:
                    yield json.loads(payload_text)
                except json.JSONDecodeError:
                    logger.debug(
                        "Skipping unparseable trailing Codex SSE event (%d bytes)",
                        len(payload_text),
                    )
                    return

    def _stream_openai_codex_response(
        self,
        *,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        started_at: float,
        budget_result: Optional[BudgetCheckResult],
    ) -> Iterator[str]:
        requested_model = (
            payload.get("model")
            or resolve_ai_model_runtime(ai_model).model_gateway_model_alias
        )

        # Call the upstream BEFORE handing the generator to the ASGI layer so
        # upstream failures surface as real error responses instead of empty
        # HTTP 200 streams (issue #109); see _stream_openai_codex_chat_completion.
        try:
            response_dict = self._create_openai_codex_response(ai_model, payload)
        except ModelGatewayAPIError:
            # Recorded by the caller's pre-stream error handler.
            raise
        except Exception as exc:
            raise self._normalize_upstream_error(
                "openai",
                exc,
                ai_model=ai_model,
                request_id=getattr(self, "_gateway_request_id", None),
            ) from exc

        def event_stream() -> Iterator[str]:
            response_payload = self._build_responses_api_payload(
                ai_model=ai_model,
                requested_model=requested_model,
                response_dict=response_dict,
            )
            response_id = response_payload["id"]
            created_at = response_payload["created_at"]
            output_items = response_payload["output"]
            assistant_text = response_payload["output_text"]
            text_item = next(
                (
                    item
                    for item in output_items
                    if item.get("type") == "message" and item.get("role") == "assistant"
                ),
                None,
            )
            text_output_index = output_items.index(text_item) if text_item else None
            recorded = False
            terminal_sent = False
            try:
                yield self._sse_event(
                    {
                        "type": "response.created",
                        "response": {
                            "id": response_id,
                            "object": "response",
                            "created_at": created_at,
                            "model": requested_model,
                            "status": "in_progress",
                        },
                    }
                )
                for index, item in enumerate(output_items):
                    yield self._sse_event(
                        {
                            "type": "response.output_item.added",
                            "response_id": response_id,
                            "output_index": index,
                            "item": item,
                        }
                    )
                if text_item and text_output_index is not None:
                    item_id = text_item.get("id", f"msg_{response_id}")
                    yield self._sse_event(
                        {
                            "type": "response.content_part.added",
                            "item_id": item_id,
                            "output_index": text_output_index,
                            "content_index": 0,
                            "part": {"type": "output_text", "text": ""},
                        }
                    )
                    if assistant_text:
                        yield self._sse_event(
                            {
                                "type": "response.output_text.delta",
                                "item_id": item_id,
                                "output_index": text_output_index,
                                "content_index": 0,
                                "delta": assistant_text,
                            }
                        )
                    yield self._sse_event(
                        {
                            "type": "response.output_text.done",
                            "item_id": item_id,
                            "output_index": text_output_index,
                            "content_index": 0,
                            "text": assistant_text,
                        }
                    )
                    yield self._sse_event(
                        {
                            "type": "response.content_part.done",
                            "item_id": item_id,
                            "output_index": text_output_index,
                            "content_index": 0,
                            "part": {"type": "output_text", "text": assistant_text},
                        }
                    )
                for index, item in enumerate(output_items):
                    yield self._sse_event(
                        {
                            "type": "response.output_item.done",
                            "output_index": index,
                            "item": item,
                        }
                    )
                yield self._sse_event(
                    {
                        "type": "response.completed",
                        "response": response_payload,
                    }
                )
                # Terminal event first so usage bookkeeping cannot hold
                # [DONE] on the client-visible stream. Mark complete before
                # the yield so a client close at [DONE] records 200 with
                # captured usage, not 499/partial.
                terminal_sent = True
                self._defer_stream_record(
                    endpoint="/openai/v1/responses",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=payload.get("model"),
                    response_payload=response_payload,
                    upstream_response=response_dict,
                    endpoint_kind="responses_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                )
                yield "data: [DONE]\n\n"
            except Exception as exc:
                gateway_error = self._stream_error("openai", exc, ai_model=ai_model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/openai/v1/responses",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=ai_model,
                        requested_model=payload.get("model"),
                        response_payload=None,
                        upstream_response=None,
                        endpoint_kind="responses_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                    )
                    recorded = True
                # Status 200 is already on the wire; emit an SSE error event
                # + [DONE] instead of truncating silently (#109, #117).
                logger.warning(
                    "Gateway codex responses stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(ai_model, "provider_name", None),
                    payload.get("model"),
                    gateway_error.error_class,
                )
                yield self._responses_stream_error_event(exc, gateway_error)
                yield "data: [DONE]\n\n"
            finally:
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/openai/v1/responses",
                        endpoint_kind="responses_stream",
                        started_at=started_at,
                        ai_model=ai_model,
                        payload=payload,
                        usage_details=response_payload.get("usage"),
                        budget_result=budget_result,
                        accumulated_output_text=assistant_text,
                        stream_completed=terminal_sent,
                    )

        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=ai_model,
                provider="openai",
            ),
            endpoint="/openai/v1/responses",
            endpoint_kind="responses_stream",
            started_at=started_at,
            ai_model=ai_model,
            payload=payload,
            budget_result=budget_result,
        )

    def _stream_openai_codex_chat_completion(
        self,
        *,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        messages: List[Dict[str, Any]],
        started_at: float,
        budget_result: Optional[BudgetCheckResult],
    ) -> Iterator[str]:
        """Fake-stream a Codex OAuth response as chat-completion SSE chunks.

        The OpenAI Codex backend only exposes a synchronous Responses-style
        endpoint, so we materialize the full reply once and emit it as a small
        sequence of OpenAI-compatible ``chat.completion.chunk`` events. This
        keeps clients that opt into ``stream=true`` against ``/openai/v1/chat/
        completions`` (e.g. Hermes' ``provider: custom``) functional even when
        the bound model uses ChatGPT OAuth credentials.
        """

        requested_model = (
            payload.get("model")
            or resolve_ai_model_runtime(ai_model).model_gateway_model_alias
        )

        # Call the upstream BEFORE handing the generator to the ASGI layer.
        # StreamingResponse commits the HTTP 200 status line before pulling the
        # first chunk, so an upstream failure raised inside the generator would
        # reach the client as an empty 200 stream with no error event (issue
        # #109: deterministic empty streams for tool-bearing requests when the
        # Codex upstream rejected them). Raising here instead surfaces the real
        # status code through the normal gateway error path.
        try:
            upstream_payload = self._build_openai_codex_payload_from_chat_completion(
                payload=payload,
                messages=messages,
                ai_model=ai_model,
            )
            raw_codex_response = self._create_openai_codex_response(
                ai_model, upstream_payload
            )
            response_dict = self._codex_response_to_chat_completion_dict(
                raw_codex_response
            )
        except ModelGatewayAPIError:
            # Recorded by the caller's pre-stream error handler.
            raise
        except Exception as exc:
            raise self._normalize_upstream_error(
                "openai",
                exc,
                ai_model=ai_model,
                request_id=getattr(self, "_gateway_request_id", None),
            ) from exc

        def event_stream() -> Iterator[str]:
            recorded = False
            terminal_sent = False
            assistant_text = ""
            usage: Dict[str, Any] = {}
            try:
                response_id = response_dict.get("id", f"chatcmpl_{int(time.time())}")
                created_at = int(response_dict.get("created", time.time()))
                message = (response_dict.get("choices") or [{}])[0].get("message") or {}
                assistant_text = self._content_to_text(message.get("content", ""))
                tool_calls = message.get("tool_calls") or []
                finish_reason = self._extract_finish_reason(response_dict) or "stop"
                usage = self._normalize_usage(
                    response_dict.get("usage"),
                    prompt_key="prompt_tokens",
                    completion_key="completion_tokens",
                    output_names=("completion_tokens", "output_tokens"),
                )

                yield self._sse_event(
                    {
                        "id": response_id,
                        "object": "chat.completion.chunk",
                        "created": created_at,
                        "model": requested_model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": ""},
                                "finish_reason": None,
                            }
                        ],
                    }
                )

                if assistant_text:
                    yield self._sse_event(
                        {
                            "id": response_id,
                            "object": "chat.completion.chunk",
                            "created": created_at,
                            "model": requested_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": assistant_text},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )

                if tool_calls:
                    tool_call_deltas = []
                    for index, tool_call in enumerate(tool_calls):
                        function_payload = tool_call.get("function") or {}
                        tool_call_deltas.append(
                            {
                                "index": index,
                                "id": tool_call.get("id"),
                                "type": "function",
                                "function": {
                                    "name": function_payload.get("name", ""),
                                    "arguments": function_payload.get("arguments", ""),
                                },
                            }
                        )
                    yield self._sse_event(
                        {
                            "id": response_id,
                            "object": "chat.completion.chunk",
                            "created": created_at,
                            "model": requested_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"tool_calls": tool_call_deltas},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )

                yield self._sse_event(
                    {
                        "id": response_id,
                        "object": "chat.completion.chunk",
                        "created": created_at,
                        "model": requested_model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": finish_reason,
                            }
                        ],
                        "usage": usage,
                    }
                )

                response_payload = {
                    "id": response_id,
                    "object": "chat.completion",
                    "created": created_at,
                    "model": requested_model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": assistant_text,
                                **({"tool_calls": tool_calls} if tool_calls else {}),
                            },
                            "finish_reason": finish_reason,
                        }
                    ],
                    "usage": usage,
                }
                # Terminal event first so usage bookkeeping cannot hold
                # [DONE] on the client-visible stream. Mark complete before
                # the yield so a client close at [DONE] records 200 with
                # captured usage, not 499/partial.
                terminal_sent = True
                self._defer_stream_record(
                    endpoint="/openai/v1/chat/completions",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=payload.get("model"),
                    response_payload=response_payload,
                    upstream_response=raw_codex_response,
                    endpoint_kind="chat_completions_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                )
                yield self._sse_done()
            except Exception as exc:
                gateway_error = self._stream_error("openai", exc, ai_model=ai_model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/openai/v1/chat/completions",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=ai_model,
                        requested_model=payload.get("model"),
                        response_payload=None,
                        upstream_response=None,
                        endpoint_kind="chat_completions_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                    )
                    recorded = True
                # Status 200 is already on the wire; emit an SSE error event
                # + [DONE] instead of truncating silently (#109, #117).
                logger.warning(
                    "Gateway codex chat stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(ai_model, "provider_name", None),
                    payload.get("model"),
                    gateway_error.error_class,
                )
                yield self._openai_stream_error_event(exc, gateway_error)
                yield self._sse_done()
            finally:
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/openai/v1/chat/completions",
                        endpoint_kind="chat_completions_stream",
                        started_at=started_at,
                        ai_model=ai_model,
                        payload=payload,
                        usage_details=usage,
                        budget_result=budget_result,
                        accumulated_output_text=assistant_text,
                        stream_completed=terminal_sent,
                    )

        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=ai_model,
                provider="openai",
            ),
            endpoint="/openai/v1/chat/completions",
            endpoint_kind="chat_completions_stream",
            started_at=started_at,
            ai_model=ai_model,
            payload=payload,
            budget_result=budget_result,
        )

    def _build_responses_api_payload(
        self,
        *,
        ai_model: GatewayModel,
        requested_model: str,
        response_dict: Dict[str, Any],
    ) -> Dict[str, Any]:
        output_items = self._build_response_output_items(response_dict)
        reasoning_bridge = DeepSeekResponsesReasoning.for_model(
            ai_model, self.auth_context.account_id
        )
        choices = response_dict.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        if (
            reasoning_bridge is not None
            and isinstance(message.get("reasoning_content"), str)
            and message["reasoning_content"]
        ):
            output_items.insert(
                0,
                reasoning_bridge.output_item(
                    message["reasoning_content"],
                    call_ids=[
                        str(item["call_id"])
                        for item in output_items
                        if item.get("type") in {"function_call", "custom_tool_call"}
                    ],
                    assistant_text=self._response_output_text(output_items),
                ),
            )
        assistant_text = self._response_output_text(output_items)
        if not assistant_text:
            assistant_text = str(response_dict.get("output_text") or "").strip()
        if not assistant_text:
            assistant_text = self._extract_assistant_text(response_dict)
        usage = self._normalize_usage(
            response_dict.get("usage"),
            prompt_key="prompt_tokens",
            completion_key="completion_tokens",
            output_names=("completion_tokens", "output_tokens"),
        )
        return {
            "id": response_dict.get("id", f"resp_{int(time.time())}"),
            "object": "response",
            "created_at": response_dict.get(
                "created_at", response_dict.get("created", int(time.time()))
            ),
            "model": requested_model
            or resolve_ai_model_runtime(ai_model).model_gateway_model_alias,
            "status": "completed",
            "output": output_items,
            "output_text": assistant_text,
            "usage": self._responses_api_usage(response_dict.get("usage"), usage),
        }

    @staticmethod
    def _responses_api_usage(
        raw_usage: Any, normalized: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Build the client-facing Responses ``usage`` without losing detail.

        A Responses-shaped upstream usage (Codex OAuth) is passed through
        verbatim, including ``input_tokens_details.cached_tokens``,
        ``output_tokens_details`` and any provider extras; Preloop's
        normalized totals only fill keys the upstream did not send. A Chat
        Completions-shaped usage (providers bridged through chat) is renamed
        to the Responses shape, ``*_tokens_details`` included.

        Args:
            raw_usage: The upstream usage object, any shape or None.
            normalized: Output of :meth:`_normalize_usage` for the same usage.

        Returns:
            A new Responses API usage dict; ``raw_usage`` is not mutated.
        """
        totals = {
            "input_tokens": normalized["prompt_tokens"],
            "output_tokens": normalized["completion_tokens"],
            "total_tokens": normalized["total_tokens"],
        }

        def complete_details(usage: Dict[str, Any]) -> Dict[str, Any]:
            # Responses clients require these nested counters even when a chat
            # provider omits them. Fill only the client-facing copy; raw usage
            # remains unchanged for accounting's unknown-versus-zero handling.
            reported = extract_token_details(raw_usage)
            for key, counter, reported_key in (
                ("input_tokens_details", "cached_tokens", "cache_read_tokens"),
                ("output_tokens_details", "reasoning_tokens", "reasoning_tokens"),
            ):
                details = usage.get(key)
                details = dict(details) if isinstance(details, dict) else {}
                if details.get(counter) is None:
                    details[counter] = reported[reported_key] or 0
                usage[key] = details
            return usage

        if not isinstance(raw_usage, dict):
            return complete_details(totals)
        if "input_tokens" in raw_usage or "output_tokens" in raw_usage:
            merged = deepcopy(raw_usage)
            for key, value in totals.items():
                if merged.get(key) is None:
                    merged[key] = value
            return complete_details(merged)
        renamed = {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "prompt_tokens_details": "input_tokens_details",
            "completion_tokens_details": "output_tokens_details",
        }
        bridged: Dict[str, Any] = dict(totals)
        for key, value in raw_usage.items():
            if key not in renamed:
                bridged.setdefault(key, deepcopy(value))
            elif renamed[key] and isinstance(value, dict):
                bridged[renamed[key]] = deepcopy(value)
        return complete_details(bridged)

    # ------------------------------------------------------------------
    # Anthropic subscription-OAuth passthrough.
    #
    # Rationale (0.12.2): Anthropic enforces that subscription-OAuth
    # requests carry the Claude Code sentinel as the *entire first system
    # block* (exact match) and rejects violations with a disguised 429
    # ``rate_limit_error``. The litellm path re-serializes the request
    # through OpenAI chat format: system blocks are joined with "\n",
    # ``cache_control`` markers are dropped, and the client's
    # ``anthropic-beta`` header is discarded — exactly the failing shape.
    # litellm's ``completion()`` cannot carry the Anthropic-native request
    # faithfully (its adapter rebuilds message/system blocks), so this
    # branch forwards the client's original JSON directly with httpx at
    # the one point where fidelity matters, while budget preflight,
    # governance tool-stripping, attribution, and usage recording keep
    # running exactly as on the litellm path.
    # ------------------------------------------------------------------
    def _seat_oauth_token(self) -> Optional[str]:
        """The Claude seat token on this request's auth context, if any."""
        if getattr(self.auth_context, "auth_method", None) != AUTH_METHOD_CLAUDE_SEAT:
            return None
        token = getattr(self.auth_context, "seat_oauth_token", None)
        return token if isinstance(token, str) and token else None

    def _anthropic_passthrough_base_url(self, ai_model: GatewayModel) -> str:
        """Upstream base URL for the Anthropic passthrough.

        Seat and dedicated setup tokens are scoped to Anthropic's API.
        """
        if (
            not self._claude_setup_token
            and self._seat_oauth_token() is None
            and ai_model.api_endpoint
        ):
            return str(ai_model.api_endpoint).rstrip("/")
        return ANTHROPIC_OAUTH_PASSTHROUGH_BASE_URL

    def _anthropic_oauth_passthrough_token(
        self, ai_model: GatewayModel
    ) -> Optional[str]:
        """Resolve the Claude Code subscription-OAuth token for ``ai_model``.

        Args:
            ai_model: The resolved gateway model for the request.

        Returns:
            The OAuth access token when the model authenticates upstream with
            the Claude Code subscription-OAuth credential type; ``None`` for
            API-key/ambient credentials (those keep using the litellm path).

        Raises:
            ModelGatewayAPIError: When the stored OAuth credential exists but
                could not be refreshed.
        """
        if (ai_model.provider_name or "").strip().lower() != "anthropic":
            if self._seat_oauth_token() is not None:
                # Never spend the account's own provider credential on a seat
                # that authenticated with its Claude subscription.
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=400,
                    message=(
                        "Claude organization seats can only use Anthropic "
                        "models on this gateway"
                    ),
                    error_type="invalid_request_error",
                )
            return None
        self._last_upstream_credential_type = None
        self._claude_setup_token = False
        self._claude_copied_expiry_ms = None
        seat_token = self._seat_oauth_token()
        if seat_token is not None:
            # A connected Claude seat brought its own subscription token: the
            # request runs on that seat, never on the model's stored key.
            self._last_upstream_credential_type = "oauth"
            return seat_token
        if self._owns_db_session:
            ai_model = self._model_for_credentials(ai_model)
        try:
            resolved = get_secret_service().resolve_ai_model_credentials(
                ai_model,
                db=self.db,
                allow_refresh=True,
            )
        except CredentialRefreshError as exc:
            reconnect = exc.claude_reconnect_required
            raise ModelGatewayAPIError(
                provider="anthropic",
                status_code=503
                if exc.claude_login_renewing
                else (401 if reconnect else 502),
                message=exc.recovery_message(),
                code=exc.code,
                retry_after_seconds=1 if exc.claude_login_renewing else None,
                error_class=_refresh_failure_class(exc),
                terminal=reconnect,
            ) from exc
        if (
            resolved is not None
            and resolved.credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
            and bool(resolved.value)
        ):
            self._last_upstream_credential_type = "oauth"
            payload = getattr(resolved, "payload", None) or {}
            self._claude_setup_token = payload.get("setup_token") is True
            if (
                not self._claude_setup_token
                and payload.get("refresh_owner") != "gateway"
            ):
                self._claude_copied_expiry_ms = (
                    get_secret_service()._coerce_epoch_millis(payload.get("expires"))
                )
            return str(resolved.value)
        return None

    def _without_disabled_tools(
        self, payload: Dict[str, Any]
    ) -> tuple[List[Any], List[str]]:
        """Split the tools of a request into kept ones and disabled names.

        Args:
            payload: The client's request payload, in any provider's shape.

        Returns:
            Tuple of (kept tool definitions, removed tool names). The second is
            empty when no setting of this caller touches a tool.
        """
        raw_tools = payload.get("tools")
        if not isinstance(raw_tools, list) or not raw_tools:
            return [], []
        meta_data = get_cached_account_meta_data(
            self.db, str(self.auth_context.account_id)
        )
        if meta_data is None:
            return raw_tools, []
        subject_context = build_subject_context_from_api_key(self.auth_context.api_key)
        if not subject_governance_affects_gateway_context(
            meta_data, subject_context=subject_context, has_tools=True
        ):
            return raw_tools, []
        return strip_disabled_tools(
            raw_tools, meta_data=meta_data, subject_context=subject_context
        )

    def _strip_anthropic_passthrough_tools(
        self, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Apply governance tool-stripping without touching anything else.

        Only the ``tools`` array (and a dangling ``tool_choice``) may change;
        ``system`` blocks, message content, and every ``cache_control``
        marker are forwarded verbatim so the upstream's structural
        validation and prompt caching stay intact. Message-level context
        optimization is intentionally NOT applied on this path: rewriting
        blocks would break byte-fidelity and destroy the cache prefix.

        Args:
            payload: The original Anthropic-protocol request payload.

        Returns:
            The payload, replaced with a shallow-copied variant only when
            governance actually stripped a tool.
        """
        self._last_context_optimization = None
        if not self.auth_context.api_key:
            return payload
        try:
            kept_tools, removed_names = self._without_disabled_tools(payload)
            if not removed_names:
                return payload
            optimized: Dict[str, Any] = {**payload, "tools": kept_tools}
            if not kept_tools:
                optimized.pop("tools", None)
                optimized.pop("tool_choice", None)
            elif tool_choice_named_tool(optimized.get("tool_choice")) in set(
                removed_names
            ):
                # Anthropic shape: a forced {"type": "tool", "name": ...}
                # naming a stripped tool would 400 upstream; fall back to auto.
                optimized["tool_choice"] = {"type": "auto"}
            self._last_context_optimization = ContextOptimizationStats(
                stripped_tools=removed_names
            )
            return optimized
        except Exception as exc:
            self._last_context_optimization = None
            raise _tool_settings_unavailable("anthropic", exc) from exc

    def _passthrough_upstream_model_ref(
        self, ai_model: GatewayModel, requested_model: Any
    ) -> str:
        """Choose the upstream model string for the OAuth passthrough.

        Normally the account model's identifier. When the client requested a
        context-window variant of that same model ("claude-fable-5[1m]"),
        forward the variant verbatim: the bracket marker is a real Anthropic
        selector (the 1M-context form) that authorization and pricing key on
        the base id, but silently dropping it would downgrade the user's
        selected context window.
        """
        requested = str(requested_model or "").strip()
        base_identifier = (ai_model.model_identifier or "").strip()
        if requested and requested != base_identifier:
            requested_tail = requested.rpartition("/")[2]
            if (
                requested_tail != base_identifier
                and self._strip_claude_variant_marker(requested_tail) == base_identifier
            ):
                return requested_tail
        return base_identifier

    # OpenAI-protocol parameters that the Anthropic Messages API rejects
    # with HTTP 400 ``invalid_request_error`` ("Extra inputs are not
    # permitted") when forwarded verbatim. Clients speaking the OpenAI
    # dialect (or generic SDKs with provider-agnostic knobs) leak these into
    # Anthropic-protocol requests; one stray key fails the whole request.
    # This is a denylist (not an allowlist) on purpose: the passthrough must
    # keep forwarding unknown Anthropic-native fields verbatim so new
    # Anthropic features work without a gateway release.
    _ANTHROPIC_PASSTHROUGH_DROP_PARAMS = frozenset(
        {
            "frequency_penalty",
            "presence_penalty",
            "seed",
            "logprobs",
            "top_logprobs",
            "logit_bias",
            "n",
            "response_format",
            "stop",
            "user",
            "stream_options",
            "reasoning_effort",
            "parallel_tool_calls",
            "modalities",
            "prediction",
            "store",
            "instructions",
            "input",
        }
    )

    def _sanitize_anthropic_passthrough_payload(
        self, body: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Remove OpenAI-protocol strays before the OAuth passthrough.

        Only top-level OpenAI-dialect keys are touched; ``system``,
        ``messages``, ``tools`` and every nested ``cache_control`` marker
        stay byte-identical (the whole point of the passthrough). The OpenAI
        token-limit spellings (``max_completion_tokens``,
        ``max_output_tokens``) are translated to Anthropic's ``max_tokens``
        when the client did not send it; everything else on the denylist is
        dropped and logged at debug level.

        Args:
            body: A shallow copy of the client payload (safe to mutate).

        Returns:
            The same dict, with stray keys removed.
        """
        dropped: List[str] = []
        for alias in ("max_completion_tokens", "max_output_tokens"):
            if alias not in body:
                continue
            value = body.pop(alias)
            if body.get("max_tokens") is None and isinstance(value, int):
                body["max_tokens"] = value
            else:
                dropped.append(alias)
        for key in self._ANTHROPIC_PASSTHROUGH_DROP_PARAMS:
            if key in body:
                body.pop(key)
                dropped.append(key)
        if dropped:
            logger.debug(
                "Dropped parameters unsupported by the Anthropic Messages "
                "API from the OAuth passthrough: %s",
                sorted(dropped),
            )
        return body

    def _prepare_anthropic_passthrough(
        self,
        *,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        oauth_token: str,
        anthropic_version: Optional[str],
        anthropic_beta: Optional[str],
        stream: bool,
    ) -> tuple[str, Dict[str, str], Dict[str, Any]]:
        """Build the outbound URL, headers, and body for the OAuth passthrough.

        The body is a shallow copy of the client payload: ``system``,
        ``messages``, ``tools`` and all nested ``cache_control`` blocks are
        the client's own objects, forwarded untouched. Preloop sets
        ``model`` (the account model's upstream identifier) and ``stream``,
        and strips top-level OpenAI-dialect strays the upstream would 400
        on (see ``_sanitize_anthropic_passthrough_payload``).

        Args:
            ai_model: The resolved gateway model.
            payload: Original Anthropic-protocol request payload
                (post governance tool-strip).
            oauth_token: The Claude Code subscription-OAuth access token.
            anthropic_version: The client's ``anthropic-version`` header.
            anthropic_beta: The client's ``anthropic-beta`` header, merged
                with the OAuth beta flag (client flags preserved so e.g.
                prompt-caching betas survive).
            stream: Whether the upstream call streams.

        Returns:
            Tuple of (url, headers, body).
        """
        original_tools = payload.get("tools")
        payload = self._strip_anthropic_passthrough_tools(payload)
        self._capture_tools_meta(original_tools)

        body: Dict[str, Any] = self._sanitize_anthropic_passthrough_payload(
            dict(payload)
        )
        body["model"] = self._passthrough_upstream_model_ref(
            ai_model, payload.get("model")
        )
        body["stream"] = bool(stream)
        self._context_input_estimate = context_truncation.estimate_request_input(body)
        self._check_context_window(ai_model, body, gateway_provider="anthropic")
        self._upstream_is_openrouter = False
        self._record_effective_request_parameters(body)

        base_url = self._anthropic_passthrough_base_url(ai_model)
        url = f"{base_url}/v1/messages"

        beta_flags = [ANTHROPIC_OAUTH_BETA_FLAG]
        for flag in (anthropic_beta or "").split(","):
            flag = flag.strip()
            if flag and flag not in beta_flags:
                beta_flags.append(flag)
        headers = {
            "content-type": "application/json",
            "accept": "text/event-stream" if stream else "application/json",
            "authorization": f"Bearer {oauth_token}",
            "anthropic-version": (anthropic_version or "").strip()
            or ANTHROPIC_DEFAULT_API_VERSION,
            "anthropic-beta": ",".join(beta_flags),
            "anthropic-client-platform": "claude-code",
        }
        for name, value in (self.extra_anthropic_headers or {}).items():
            # Client ``anthropic-*`` headers pass through verbatim; the ones
            # Preloop sets above (version, beta merge, platform) win.
            headers.setdefault(name.lower(), value)
        return url, headers, body

    @staticmethod
    def _anthropic_passthrough_upstream_error(
        status_code: int,
        body_text: str,
        *,
        ai_model: Optional[GatewayModel] = None,
        setup_token: bool = False,
        copied_expiry_ms: Optional[int] = None,
    ) -> ModelGatewayAPIError:
        """Map an upstream Anthropic error body to a gateway error."""
        status_code, message, error_type = _parse_anthropic_passthrough_error_body(
            status_code, body_text
        )
        if (
            status_code == 401
            and copied_expiry_ms is not None
            and copied_expiry_ms <= int(time.time() * 1000) + 600_000
        ):
            pending = CredentialRefreshError(
                "Waiting for Claude Code to renew the stored login",
                provider="anthropic",
                code="missing_refresh_token",
                copied_expiry_ms=copied_expiry_ms,
            )
            return ModelGatewayAPIError(
                provider="anthropic",
                status_code=503,
                message=pending.recovery_message(),
                code=pending.code,
                error_class=SUBSCRIPTION_RENEWING_ERROR,
                retry_after_seconds=1,
            )
        # A native renewal can invalidate the gateway's access token before
        # the hook uploads the newer login.
        if (
            status_code == 401
            and getattr(ai_model, "credential_type", None)
            in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
            and getattr(ai_model, "is_principal_bound_oauth", True)
        ):
            credential_type = getattr(ai_model, "credential_type", None)
            message = CredentialRefreshError(
                message,
                provider="anthropic"
                if credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
                else "openai",
                status_code=401,
                code="setup_token_expired" if setup_token else "invalid_grant",
            ).recovery_message()
            if credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE:
                return ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=401,
                    message=message,
                    error_type=error_type,
                    error_class=CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
                    terminal=True,
                    origin="upstream",
                )

        class _PassthroughUpstreamError(Exception):
            """Carrier so classify_upstream_error sees status/type/message."""

            def __init__(self) -> None:
                self.status_code = status_code
                self.message = message
                self.error_type = error_type
                super().__init__(message)

        # Prefer the shared classifier (#118) when the body is provider-side.
        classified_error = OpenAIGatewayService._normalize_upstream_error(
            "anthropic", _PassthroughUpstreamError(), ai_model=ai_model
        )
        if classified_error.error_class is not None:
            if error_type:
                classified_error.error_type = error_type
            return classified_error

        return ModelGatewayAPIError(
            provider="anthropic",
            status_code=status_code,
            message=message,
            error_type=error_type,
        )

    def _anthropic_oauth_passthrough_complete(
        self,
        *,
        url: str,
        headers: Dict[str, str],
        body: Dict[str, Any],
        ai_model: Optional[GatewayModel] = None,
    ) -> Dict[str, Any]:
        """Execute a non-streaming passthrough request.

        Args:
            url: Upstream messages URL.
            headers: Outbound headers (auth + merged beta flags).
            body: The faithful Anthropic-native request body.

        Returns:
            The upstream response JSON, returned to the client verbatim.

        Raises:
            ModelGatewayAPIError: On transport failure or upstream >=400.
        """
        from preloop.services.hosted_spend_guard import guard_unmetered_hosted_call

        with self._meter_refusals("anthropic"):
            guard_unmetered_hosted_call(
                ai_model, account_id=self.auth_context.account_id
            )
        self._refuse_unbounded_agent_call()
        self.release_db_for_wait()

        def _attempt() -> Dict[str, Any]:
            try:
                response = _anthropic_passthrough_http_client().post(
                    url,
                    headers=headers,
                    json=body,
                )
            except httpx.HTTPError as exc:
                if self._fallback:
                    raise self._normalize_upstream_error(
                        "anthropic", exc, ai_model=ai_model
                    ) from exc
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=502,
                    message=f"Gateway upstream error: {exc}",
                ) from exc
            try:
                # Anthropic sends ratelimit headers on successes too; that
                # success signal is the subscription headroom observation (#136).
                self._capture_rate_limit_headers(response.headers)
                if response.status_code >= 400:
                    raise _AnthropicPassthroughRejectionError(
                        response.status_code, response.text, response.headers
                    )
                try:
                    response_payload = response.json()
                except ValueError as exc:
                    raise ModelGatewayAPIError(
                        provider="anthropic",
                        status_code=502,
                        message="Gateway upstream error: invalid JSON from upstream",
                    ) from exc
                if not isinstance(response_payload, dict):
                    raise ModelGatewayAPIError(
                        provider="anthropic",
                        status_code=502,
                        message=(
                            "Gateway upstream error: unexpected upstream response shape"
                        ),
                    )
                self._observe_first_model_response()
                return response_payload
            finally:
                response.close()

        return self._run_anthropic_oauth_passthrough_attempts(
            _attempt, ai_model=ai_model
        )

    def _open_anthropic_oauth_passthrough_stream(
        self,
        *,
        url: str,
        headers: Dict[str, str],
        body: Dict[str, Any],
        ai_model: Optional[GatewayModel] = None,
    ) -> tuple[httpx.Client, httpx.Response | _PrefetchedPassthroughResponse]:
        """Open a streaming passthrough request, eagerly checking the status.

        The connection is opened before the response generator is handed to
        the ASGI layer so upstream auth/validation errors surface as normal
        gateway errors (and get recorded) instead of dying mid-stream.

        Returns:
            Tuple of (shared client, response). Close the response after
            use; the client is process-level and must stay open.

        Raises:
            ModelGatewayAPIError: On transport failure or upstream >=400.
        """
        from preloop.services.hosted_spend_guard import guard_unmetered_hosted_call

        with self._meter_refusals("anthropic"):
            guard_unmetered_hosted_call(
                ai_model, account_id=self.auth_context.account_id
            )
        self._refuse_unbounded_agent_call()
        self.release_db_for_wait()
        client = _anthropic_passthrough_http_client()

        def _attempt() -> tuple[
            httpx.Client, httpx.Response | _PrefetchedPassthroughResponse
        ]:
            try:
                request = client.build_request("POST", url, headers=headers, json=body)
                response = client.send(request, stream=True)
            except httpx.HTTPError as exc:
                if self._fallback:
                    raise self._normalize_upstream_error(
                        "anthropic", exc, ai_model=ai_model
                    ) from exc
                raise ModelGatewayAPIError(
                    provider="anthropic",
                    status_code=502,
                    message=f"Gateway upstream error: {exc}",
                ) from exc
            self._capture_rate_limit_headers(response.headers)
            if response.status_code >= 400:
                try:
                    body_text = response.read().decode("utf-8", errors="replace")
                except Exception:
                    body_text = ""
                finally:
                    response.close()
                raise _AnthropicPassthroughRejectionError(
                    response.status_code, body_text, response.headers
                )
            if self._fallback:
                try:
                    text = response.iter_text()
                    try:
                        first = stream_prefix(text)
                    except StopIteration:
                        raise httpx.RemoteProtocolError(
                            "Empty Anthropic stream"
                        ) from None
                    except ProviderEventError as exc:
                        raise _AnthropicPassthroughRejectionError(
                            exc.status_code, str(exc), response.headers
                        ) from exc
                    return client, _PrefetchedPassthroughResponse(
                        response, chain([first], text)
                    )
                except httpx.TransportError as exc:
                    response.close()
                    raise self._normalize_upstream_error(
                        "anthropic", exc, ai_model=ai_model
                    ) from exc
                except BaseException:
                    response.close()
                    raise
            # Accepted: from here on the stream is never reopened, so a
            # first-read failure or in-band error cannot replay output.
            return client, response

        return self._run_anthropic_oauth_passthrough_attempts(
            _attempt, ai_model=ai_model
        )

    def _run_anthropic_oauth_passthrough_attempts(
        self,
        attempt: Callable[[], _PassthroughResultT],
        *,
        ai_model: Optional[GatewayModel] = None,
    ) -> _PassthroughResultT:
        """Run one passthrough attempt budget, retrying explicit transient rejections.

        Retries only HTTP 502/503/504/529 rejections that
        ``is_retryable_passthrough_rejection`` allows, within the shared
        ``MODEL_GATEWAY_UPSTREAM_RETRY_*`` budget and backoff. Transport
        failures and every other error surface on the first occurrence (the
        upstream may already have processed the request). Intermediate
        rejections are never normalized, so they raise no admin alert; the
        final one goes through the usual mapper and alert path.

        Args:
            attempt: Zero-arg callable that performs one upstream request and
                raises ``_AnthropicPassthroughRejectionError`` on HTTP >= 400.
            ai_model: Resolved upstream model for error mapping.

        Returns:
            The value returned by the first accepted attempt.

        Raises:
            ModelGatewayAPIError: The final attempt's mapped error.
        """
        max_attempts = _upstream_retry_max_attempts()
        for attempt_index in range(max_attempts):
            if attempt_index:
                # A later attempt's outcome must not carry the failed
                # attempt's relayed headers or rate-limit observation.
                self.upstream_response_headers = None
                self._last_rate_limit_snapshot = None
            try:
                result = attempt()
            except _AnthropicPassthroughRejectionError as rejection:
                if attempt_index >= max_attempts - 1 or (
                    not is_retryable_passthrough_rejection(rejection, rejection.headers)
                ):
                    self._last_upstream_retry_count += attempt_index
                    raise self._anthropic_passthrough_upstream_error(
                        rejection.status_code,
                        rejection.body_text,
                        ai_model=ai_model,
                        setup_token=self._claude_setup_token,
                        copied_expiry_ms=self._claude_copied_expiry_ms,
                    ) from None
                delay = _upstream_retry_delay_seconds(
                    attempt_index,
                    retry_after_seconds=_upstream_retry_after_hint_seconds(rejection),
                )
                logger.warning(
                    "Retrying Anthropic OAuth passthrough after transient upstream rejection (attempt %s/%s, status=%s, error_type=%s, delay=%.2fs)",
                    attempt_index + 1,
                    max_attempts,
                    rejection.status_code,
                    type(rejection).__name__,
                    delay,
                )
                self.release_db_for_wait(ai_model)
                _sleep_before_upstream_retry(delay)
                continue
            except Exception:
                self._last_upstream_retry_count += attempt_index
                raise
            self._last_upstream_retry_count += attempt_index
            return result
        raise AssertionError("unreachable: passthrough attempt budget exhausted")

    def _anthropic_passthrough_event_stream(
        self,
        upstream_client: httpx.Client,
        upstream_response: httpx.Response | _PrefetchedPassthroughResponse,
        *,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        budget_result: Optional[BudgetCheckResult],
        started_at: float,
    ) -> Iterator[str]:
        """Relay upstream SSE verbatim while accumulating usage for accounting.

        Chunks are yielded exactly as received (Claude Code consumes
        Anthropic-native SSE directly). A line parser watches the ``data:``
        events on the side to collect the response id, usage (including
        cache token breakdown), stop reason, and assistant text for the
        usage record — mirroring what the litellm stream path records.
        """
        requested_model = payload.get("model")

        def _consume_sse_line(
            line: str,
            state: Dict[str, Any],
        ) -> None:
            line = line.strip()
            if not line.startswith("data:"):
                return
            try:
                event = json.loads(line[len("data:") :].strip())
            except ValueError:
                return
            if not isinstance(event, dict):
                return
            event_type = event.get("type")
            if event_type == "message_start":
                message = event.get("message")
                if isinstance(message, dict):
                    if message.get("id"):
                        state["response_id"] = message["id"]
                    if isinstance(message.get("usage"), dict):
                        state["usage"] = self._merge_usage_dicts(
                            state["usage"], message["usage"]
                        )
            elif event_type == "message_delta":
                delta = event.get("delta")
                if isinstance(delta, dict) and delta.get("stop_reason"):
                    state["stop_reason"] = delta["stop_reason"]
                if isinstance(event.get("usage"), dict):
                    state["usage"] = self._merge_usage_dicts(
                        state["usage"], event["usage"]
                    )
            elif event_type == "content_block_delta":
                delta = event.get("delta")
                if (
                    isinstance(delta, dict)
                    and delta.get("type") == "text_delta"
                    and isinstance(delta.get("text"), str)
                ):
                    state["text_parts"].append(delta["text"])
            elif event_type == "message_stop":
                state["saw_stop"] = True

        def event_stream() -> Iterator[str]:
            state: Dict[str, Any] = {
                "response_id": None,
                "stop_reason": None,
                "usage": {},
                "text_parts": [],
                "saw_stop": False,
            }
            buffer = ""
            recorded = False
            terminal_sent = False
            try:
                for chunk in upstream_response.iter_text():
                    if not chunk:
                        continue
                    self._observe_first_model_response()
                    buffer += chunk
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        _consume_sse_line(line, state)
                    if state["saw_stop"]:
                        terminal_sent = True
                    yield chunk
                if buffer:
                    _consume_sse_line(buffer, state)
                    if state["saw_stop"]:
                        terminal_sent = True

                response_id = state["response_id"] or f"msg_{int(time.time())}"
                normalized_usage = self._normalize_usage(
                    state["usage"],
                    prompt_key="input_tokens",
                    completion_key="output_tokens",
                    output_names=("output_tokens", "completion_tokens"),
                )
                accumulated_text = "".join(state["text_parts"])
                response_payload = self._build_anthropic_message_payload(
                    response_id=response_id,
                    model_name=requested_model,
                    assistant_text=accumulated_text,
                    stop_reason=state["stop_reason"],
                    usage=normalized_usage,
                )
                self._defer_stream_record(
                    endpoint="/anthropic/v1/messages",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=requested_model,
                    response_payload=response_payload,
                    upstream_response={
                        "id": response_id,
                        "choices": [{"finish_reason": state["stop_reason"]}],
                        "usage": state["usage"],
                    },
                    endpoint_kind="anthropic_messages_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                    accumulated_output_text=accumulated_text,
                )
            except Exception as exc:
                gateway_error = self._stream_error("anthropic", exc, ai_model=ai_model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/anthropic/v1/messages",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=ai_model,
                        requested_model=requested_model,
                        response_payload=None,
                        upstream_response=None,
                        endpoint_kind="anthropic_messages_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                    )
                    recorded = True
                # Status 200 is already on the wire; emit an Anthropic-style
                # SSE error event instead of truncating silently (#109, #117).
                logger.warning(
                    "Gateway anthropic passthrough stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(ai_model, "provider_name", None),
                    requested_model,
                    gateway_error.error_class,
                )
                yield self._anthropic_stream_error_event(exc, gateway_error)
            finally:
                # GeneratorExit (client disconnect) bypasses the except above;
                # bill already-consumed upstream tokens best-effort.
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/anthropic/v1/messages",
                        endpoint_kind="anthropic_messages_stream",
                        started_at=started_at,
                        ai_model=ai_model,
                        payload=payload,
                        usage_details=state["usage"],
                        budget_result=budget_result,
                        accumulated_output_text="".join(state["text_parts"]),
                        stream_completed=terminal_sent,
                    )
                upstream_response.close()
                # Shared process-level client: do not close.

        # The upstream HTTP response is closed in the generator's finally,
        # which never runs for a stream nobody consumed — hand it to the
        # observer so an abandoned passthrough does not leak a connection.
        # The httpx client is process-level and must not be closed here.
        _ = upstream_client
        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=ai_model,
                provider="anthropic",
            ),
            endpoint="/anthropic/v1/messages",
            endpoint_kind="anthropic_messages_stream",
            started_at=started_at,
            ai_model=ai_model,
            payload=payload,
            budget_result=budget_result,
            closes=(upstream_response,),
        )

    # ------------------------------------------------------------------
    # Native OpenAI Responses passthrough (issue #159).
    #
    # ``/openai/v1/responses`` used to have exactly one non-Codex
    # implementation: transcode the Responses payload into chat messages and
    # let LiteLLM call the upstream's CHAT COMPLETIONS endpoint. A request
    # that entered on the Responses API therefore left on a different API.
    # That is lossy (``instructions``, ``reasoning``, ``include``, ``store``,
    # ``prompt_cache_key`` and the typed ``input`` history are all dropped)
    # and it is fatal when the upstream implements Responses but not chat
    # completions for that model, which is the OpenCode Zen case reported on
    # #159. These methods forward the payload to the upstream's own
    # ``/responses`` endpoint instead. Preloop still owns auth, model
    # authorization, request/response policy, governance tool-stripping,
    # budget checks and usage accounting; only the translation is gone.
    #
    # Routing (which models, and the fallback for upstreams with no
    # Responses endpoint) lives in
    # :mod:`preloop.services.openai_responses_passthrough`.
    # ------------------------------------------------------------------
    def _resolve_openai_passthrough_api_key(self, ai_model: GatewayModel) -> str:
        """Resolve the API key for a native Responses passthrough request.

        Mirrors the credential half of ``_build_completion_kwargs``, including
        resetting and then stamping ``_last_upstream_credential_type`` so the
        usage row denominates savings the same way on both paths.

        Args:
            ai_model: The resolved model row.

        Returns:
            The upstream API key.

        Raises:
            ModelGatewayAPIError: When no usable API-key credential exists.
        """
        self._last_upstream_credential_type = None
        if self._owns_db_session:
            ai_model = self._model_for_credentials(ai_model)
        try:
            resolved = get_secret_service().resolve_ai_model_credentials(
                ai_model,
                db=self.db,
                allow_refresh=True,
            )
        except CredentialRefreshError as exc:
            raise _refresh_failure_error("openai", exc) from exc
        if (
            resolved is None
            or resolved.credential_type != "api_key"
            or not resolved.value
        ):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message=_unusable_credentials_message(resolved),
            )
        self._last_upstream_credential_type = "api_key"
        return str(resolved.value)

    def _strip_openai_passthrough_tools(
        self, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Apply governance tool-stripping to a Responses payload.

        The MCP firewall's tool disabling is a control, not an optimization,
        so it must survive the switch to the passthrough. Everything else is
        forwarded verbatim: message-level context optimization is NOT applied
        here for the same reason it is skipped on the Anthropic passthrough
        (rewriting content would break payload fidelity and the upstream's
        prompt cache prefix).

        Responses-shaped tools carry their name at the top level, which
        ``tool_definition_name`` already handles, so the same
        ``strip_disabled_tools`` used by the transcode path applies unchanged.

        Args:
            payload: The client's Responses request payload.

        Returns:
            The payload, shallow-copied only when a tool was actually removed.
        """
        self._last_context_optimization = None
        if not self.auth_context.api_key:
            return payload
        try:
            kept_tools, removed_names = self._without_disabled_tools(payload)
            if not removed_names:
                return payload
            optimized: Dict[str, Any] = {**payload, "tools": kept_tools}
            if not kept_tools:
                optimized.pop("tools", None)
                optimized.pop("tool_choice", None)
            elif responses_tool_choice_named_tool(optimized.get("tool_choice")) in set(
                removed_names
            ):
                # A forced tool_choice naming a stripped tool would 400
                # upstream; the Responses API accepts the "auto" string.
                # Responses names the tool at the top level, which is why this
                # uses the Responses-aware resolver and not the chat one.
                optimized["tool_choice"] = "auto"
            self._last_context_optimization = ContextOptimizationStats(
                stripped_tools=removed_names
            )
            return optimized
        except Exception as exc:
            self._last_context_optimization = None
            raise _tool_settings_unavailable("openai", exc) from exc

    def _prepare_openai_responses_passthrough(
        self, ai_model: GatewayModel, payload: Dict[str, Any], *, stream: bool
    ) -> tuple[str, Dict[str, str], Dict[str, Any]]:
        """Build the URL, headers and body for a native Responses request.

        Args:
            ai_model: The resolved model row.
            payload: The client's Responses request payload.
            stream: Whether the client asked for a streaming response.

        Returns:
            Tuple of (url, headers, body).

        Raises:
            ModelGatewayAPIError: When credentials are missing or unusable.
        """
        api_key = self._resolve_openai_passthrough_api_key(ai_model)
        governed_payload = self._strip_openai_passthrough_tools(payload)
        # Attribution is computed from the tools the CLIENT sent, before the
        # strip, so a stripped tool is still reported (with stripped=True).
        self._capture_tools_meta(payload.get("tools"))
        # Codex cross-chat deliveries carry no call_id; native upstreams
        # reject them, so send them as labelled user context instead (#1113).
        governed_payload = rewrite_crosschat_responses_input(governed_payload)
        body = build_passthrough_body(ai_model, governed_payload, stream=stream)
        self._upstream_is_openrouter = _is_openrouter_upstream(ai_model)
        body.pop("provider", None)
        if self._upstream_is_openrouter:
            routing = self._openrouter_routing(ai_model, payload, provider="openai")
            if routing is not None:
                body["provider"] = routing
        self._record_effective_request_parameters(body)
        self._check_context_window(ai_model, body, gateway_provider="openai")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
            **preloop_client_headers(),
        }
        if responses_passthrough_url(ai_model) == f"{OPENCODE_ZEN_ENDPOINT}/responses":
            # Zen uses caller identity for client eligibility. Relay only what
            # the caller actually sent, including a non-OpenCode User-Agent;
            # the provider still decides whether that client is eligible.
            headers.update(getattr(self, "_client_identity_headers", {}))
        return responses_passthrough_url(ai_model), headers, body

    @staticmethod
    def _openai_passthrough_raw_error(
        status_code: int, body_text: str, headers: httpx.Headers
    ) -> Exception:
        """Preserve provider status and headers until the retry budget is spent.

        Normalizing inside an attempt loses the real status (500 becomes 502)
        and alerts before recovery can succeed. The outer retry wrapper alone
        normalizes the final failure, with the resolved model for attribution.
        """
        try:
            status_code = int(status_code)
        except (TypeError, ValueError):
            status_code = 502
        if status_code < 400 or status_code > 599:
            status_code = 502
        # Scrub before surfacing: upstream blobs can echo URLs and keys.
        message = (
            extract_upstream_error_detail(body_text or "").full_message
            or "OpenAI Responses upstream error"
        )
        error_type: Optional[str] = None
        parsed: Any = None
        try:
            parsed = json.loads(body_text)
            error = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(error, dict) and error.get("type"):
                error_type = str(error["type"])
        except (TypeError, ValueError):
            # Body is not JSON; the scrubbed text above is the best we have.
            pass

        class _PassthroughUpstreamError(Exception):
            """Carrier so classify_upstream_error sees status/type/message."""

            def __init__(self) -> None:
                self.status_code = status_code
                self.message = message
                self.error_type = error_type
                self.body = parsed
                self.response = httpx.Response(status_code, headers=headers)
                self.provider_answered = True
                super().__init__(message)

        return _PassthroughUpstreamError()

    def _note_responses_api_absent(
        self, ai_model: GatewayModel, status_code: int
    ) -> None:
        """Remember that this upstream has no Responses endpoint."""
        # Nothing was generated, so the chat fallback can use the same hold.
        self._agent_dispatched = False
        mark_responses_api_absent(capability_cache_key(ai_model))
        logger.info(
            "Upstream has no Responses endpoint (HTTP %s at host %s); "
            "falling back to the chat-completions transcode for this upstream",
            status_code,
            passthrough_host(ai_model),
        )

    def _create_openai_responses_passthrough(
        self, ai_model: GatewayModel, payload: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Execute a non-streaming native Responses request.

        Args:
            ai_model: The resolved model row.
            payload: The client's Responses request payload.

        Returns:
            The upstream Responses object, forwarded to the client verbatim,
            or ``None`` when the upstream has no Responses endpoint and the
            caller must fall back to the chat-completions transcode.

        Raises:
            ModelGatewayAPIError: On transport failure or a real upstream error.
        """
        url, headers, body = self._prepare_openai_responses_passthrough(
            ai_model, payload, stream=False
        )
        self.release_db_for_wait(ai_model)

        def _perform() -> Optional[Dict[str, Any]]:
            self._agent_dispatched = True
            response = _openai_passthrough_http_client(ai_model).post(
                url,
                headers=headers,
                json=body,
                **self._agent_timeout(),
            )
            try:
                self._capture_rate_limit_headers(response.headers)
                if response.status_code in RESPONSES_API_ABSENT_STATUS_CODES:
                    self._note_responses_api_absent(ai_model, response.status_code)
                    return None
                if response.status_code >= 400:
                    raise self._openai_passthrough_raw_error(
                        response.status_code, response.text, response.headers
                    )
                try:
                    response_payload = response.json()
                except ValueError as exc:
                    raise ModelGatewayAPIError(
                        provider="openai",
                        status_code=502,
                        message="Gateway upstream error: invalid JSON from upstream",
                    ) from exc
                if not isinstance(response_payload, dict):
                    raise ModelGatewayAPIError(
                        provider="openai",
                        status_code=502,
                        message=(
                            "Gateway upstream error: unexpected upstream response shape"
                        ),
                    )
                self._observe_first_model_response()
                return response_payload
            finally:
                response.close()

        def _attempt() -> Any:
            from preloop.plugins import get_plugin_manager

            self._prepare_agent_attempt(ai_model, body, "max_output_tokens")
            self.release_db_for_wait(ai_model)
            meter = get_plugin_manager().get_service("hosted_spend")
            # ``with`` adds no frame: the meter still sees this one as its
            # caller, which is how it knows who sends the native body.
            with self._meter_refusals("openai"):
                call = (
                    meter.prepare_native(
                        self.db,
                        account_id=self.auth_context.account_id,
                        model=ai_model,
                        body=body,
                        url=url,
                        owns_session=self._owns_db_session,
                    )
                    if meter is not None
                    else None
                )
            self._bind_agent_hosted_call(ai_model, call)
            return (
                call.invoke(_perform, stream=False) if call is not None else _perform()
            )

        return self._run_with_upstream_retries("openai", _attempt, ai_model=ai_model)

    def _open_openai_responses_passthrough_stream(
        self, ai_model: GatewayModel, payload: Dict[str, Any]
    ) -> Optional[_PrefetchedPassthroughResponse]:
        """Open a streaming native Responses request, checking status eagerly.

        The connection is opened before the generator reaches the ASGI layer
        so upstream auth/validation failures surface as normal gateway errors
        with a real status code instead of an empty HTTP 200 stream (#109).
        The first nonempty body chunk is also read inside the retry attempt:
        an HTTP 200 handshake alone does not mean the provider can stream.
        Later reads never retry, even if the first chunk was only a heartbeat
        or an incomplete SSE frame.

        Returns:
            The prefetched streaming response, or ``None`` when the upstream has no
            Responses endpoint and the caller must fall back.

        Raises:
            ModelGatewayAPIError: On transport failure or a real upstream error.
        """
        url, headers, body = self._prepare_openai_responses_passthrough(
            ai_model, payload, stream=True
        )
        self.release_db_for_wait(ai_model)

        def _perform(
            hosted_call: Any = None,
        ) -> Optional[_PrefetchedPassthroughResponse]:
            client = _openai_passthrough_http_client(ai_model)
            request = client.build_request(
                "POST",
                url,
                headers=headers,
                json=body,
                **self._agent_timeout(),
            )
            self._agent_dispatched = True
            response = client.send(request, stream=True)
            self._capture_rate_limit_headers(response.headers)
            if response.status_code < 400:
                try:
                    text = response.iter_text()
                    first_chunk = (
                        stream_prefix(text)
                        if self._fallback
                        else next(chunk for chunk in text if chunk)
                    )
                except StopIteration:
                    # An empty successful handshake is not a model response.
                    self._close_failed_upstream_stream(response)
                    raise httpx.RemoteProtocolError(
                        "Upstream closed Responses stream before any body data"
                    ) from None
                except BaseException:
                    # Cancellation is never retried, but still owns cleanup.
                    self._close_failed_upstream_stream(response)
                    raise
                self._observe_first_model_response()
                return _PrefetchedPassthroughResponse(
                    response, chain([first_chunk], text), hosted_call=hosted_call
                )
            try:
                body_text = response.read().decode("utf-8", errors="replace")
            except Exception:
                body_text = ""
            finally:
                response.close()
            if response.status_code in RESPONSES_API_ABSENT_STATUS_CODES:
                self._note_responses_api_absent(ai_model, response.status_code)
                return None
            raise self._openai_passthrough_raw_error(
                response.status_code, body_text, response.headers
            )

        def _attempt() -> Any:
            from preloop.plugins import get_plugin_manager

            self._prepare_agent_attempt(ai_model, body, "max_output_tokens")
            self.release_db_for_wait(ai_model)
            meter = get_plugin_manager().get_service("hosted_spend")
            # ``with`` adds no frame: the meter still sees this one as its
            # caller, which is how it knows who sends the native body.
            with self._meter_refusals("openai"):
                call = (
                    meter.prepare_native(
                        self.db,
                        account_id=self.auth_context.account_id,
                        model=ai_model,
                        body=body,
                        url=url,
                        owns_session=self._owns_db_session,
                    )
                    if meter is not None
                    else None
                )
            self._bind_agent_hosted_call(ai_model, call)
            try:
                response = _perform(call)
                if response is None and call is not None:
                    call.finish()
                return response
            except BaseException:
                if call is not None:
                    call.finish()
                raise

        return self._run_with_upstream_retries("openai", _attempt, ai_model=ai_model)

    def _openai_responses_passthrough_event_stream(
        self,
        upstream_response: httpx.Response | _PrefetchedPassthroughResponse,
        *,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        budget_result: Optional[BudgetCheckResult],
        started_at: float,
    ) -> Iterator[str]:
        """Relay upstream Responses SSE verbatim while accounting for usage.

        Frames are forwarded exactly as the upstream wrote them, which is the
        whole point: Codex (and anything else speaking the Responses wire
        protocol) gets the upstream's own event sequence, including reasoning
        summaries, typed tool-call items and terminal semantics that the
        transcode used to synthesize approximately. Relay happens at SSE frame
        boundaries so the response-policy wrapper sees whole ``data:`` events.

        A side parser watches the frames to collect the response id, usage and
        assistant text for the usage record.
        """
        requested_model = payload.get("model")

        def _consume_frame(frame: str, state: Dict[str, Any]) -> None:
            for line in frame.splitlines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                raw = line[len("data:") :].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                event_type = event.get("type")
                if event_type == "response.output_text.delta" and isinstance(
                    event.get("delta"), str
                ):
                    state["text_parts"].append(event["delta"])
                    continue
                if event_type in {
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                }:
                    response_obj = event.get("response")
                    if isinstance(response_obj, dict):
                        # A refused or failed one has no usage to rely on.
                        self._agent_native_stream_completed = (
                            event_type != "response.failed"
                            and response_obj.get("status", "completed")
                            in ("completed", "incomplete")
                        )
                        hosted_call = getattr(upstream_response, "hosted_call", None)
                        if hosted_call is not None:
                            hosted_call.observe(response_obj, terminal=True)
                        if response_obj.get("id"):
                            state["response_id"] = response_obj["id"]
                        if isinstance(response_obj.get("usage"), dict):
                            state["usage"] = self._merge_usage_dicts(
                                state["usage"], response_obj["usage"]
                            )
                        if snapshot := canonical_response_text(response_obj):
                            state["snapshot_text"] = snapshot
                        state["status"] = response_obj.get("status") or state["status"]
                    state["saw_terminal"] = True
                    continue
                if event_type == "response.created":
                    response_obj = event.get("response")
                    if isinstance(response_obj, dict):
                        hosted_call = getattr(upstream_response, "hosted_call", None)
                        if hosted_call is not None:
                            hosted_call.observe(response_obj, stream=True)
                        if response_obj.get("id"):
                            state["response_id"] = response_obj["id"]

        def event_stream() -> Iterator[str]:
            state: Dict[str, Any] = {
                "response_id": None,
                "usage": {},
                "text_parts": [],
                "snapshot_text": None,
                "status": None,
                "saw_terminal": False,
            }
            buffer = ""
            recorded = False
            terminal_sent = False

            def _accumulated_text() -> str:
                if state["snapshot_text"] is not None:
                    return str(state["snapshot_text"])
                return "".join(state["text_parts"])

            try:
                for chunk in upstream_response.iter_text():
                    if not chunk:
                        continue
                    self._observe_first_model_response()
                    buffer += chunk
                    # Relay whole SSE frames: concatenating them reproduces the
                    # upstream bytes, and the policy wrapper needs complete
                    # ``data:`` events to assemble the response text.
                    while separator := re.search(r"\r?\n\r?\n", buffer):
                        frame, buffer = (
                            buffer[: separator.end()],
                            buffer[separator.end() :],
                        )
                        _consume_frame(frame, state)
                        if state["saw_terminal"]:
                            terminal_sent = True
                        yield frame
                        if terminal_sent:
                            break
                    if terminal_sent:
                        buffer = ""
                        break
                if buffer:
                    _consume_frame(buffer, state)
                    if state["saw_terminal"]:
                        terminal_sent = True
                    yield buffer

                accumulated_text = _accumulated_text()
                response_id = state["response_id"] or f"resp_{int(time.time())}"
                normalized_usage = self._normalize_usage(
                    state["usage"],
                    prompt_key="input_tokens",
                    completion_key="output_tokens",
                    output_names=("output_tokens", "completion_tokens"),
                )
                response_payload = {
                    "id": response_id,
                    "object": "response",
                    "model": requested_model,
                    "status": state["status"] or "completed",
                    "output_text": accumulated_text,
                    "usage": {
                        "input_tokens": normalized_usage["prompt_tokens"],
                        "output_tokens": normalized_usage["completion_tokens"],
                        "total_tokens": normalized_usage["total_tokens"],
                    },
                }
                self._defer_stream_record(
                    endpoint="/openai/v1/responses",
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=requested_model,
                    response_payload=response_payload,
                    upstream_response={
                        **response_payload,
                        "usage": state["usage"] or response_payload["usage"],
                    },
                    endpoint_kind="responses_stream",
                    budget_result=budget_result,
                    request_payload=payload,
                    accumulated_output_text=accumulated_text,
                )
            except Exception as exc:
                gateway_error = self._stream_error("openai", exc, ai_model=ai_model)
                if not recorded:
                    self._record_gateway_request(
                        endpoint="/openai/v1/responses",
                        method="POST",
                        status_code=gateway_error.status_code,
                        duration=time.perf_counter() - started_at,
                        ai_model=ai_model,
                        requested_model=requested_model,
                        response_payload=None,
                        upstream_response={"usage": state["usage"]},
                        endpoint_kind="responses_stream",
                        budget_result=budget_result,
                        error_detail=gateway_error.recorded_message,
                        error_class=gateway_error.error_class,
                        request_payload=payload,
                        accumulated_output_text=_accumulated_text(),
                    )
                    recorded = True
                logger.warning(
                    "Gateway responses passthrough stream failed mid-stream: %s "
                    "provider=%s model=%s error_class=%s",
                    type(exc).__name__,
                    getattr(ai_model, "provider_name", None),
                    requested_model,
                    gateway_error.error_class,
                )
                # Status 200 is already on the wire; surface the failure as an
                # SSE error event instead of silent truncation (#109, #117).
                yield self._responses_stream_error_event(exc, gateway_error)
                yield self._sse_done()
            finally:
                # A close at the terminal yield records immediately. Finish
                # this hosted attempt before the recorder reads its charge.
                close_first = (
                    terminal_sent
                    and getattr(self, "_agent_hosted_id", None) is not None
                    and isinstance(sys.exc_info()[1], GeneratorExit)
                )
                if close_first:
                    self._close_failed_upstream_stream(upstream_response)
                if not recorded:
                    self._finish_stream_generator(
                        recorded=recorded,
                        endpoint="/openai/v1/responses",
                        endpoint_kind="responses_stream",
                        started_at=started_at,
                        ai_model=ai_model,
                        payload=payload,
                        usage_details=state["usage"],
                        budget_result=budget_result,
                        accumulated_output_text=_accumulated_text(),
                        stream_completed=terminal_sent,
                    )
                if not close_first:
                    upstream_response.close()
                # Shared process-level client: do not close.

        # The upstream response is closed in the generator's finally, which
        # never runs for a stream nobody consumed. Hand it to the observer so
        # an abandoned passthrough does not leak a connection.
        return self._observe_stream(
            wrap_stream_for_response_policy(
                event_stream(),
                gateway=self,
                payload=payload,
                ai_model=ai_model,
                provider="openai",
            ),
            endpoint="/openai/v1/responses",
            endpoint_kind="responses_stream",
            started_at=started_at,
            ai_model=ai_model,
            payload=payload,
            budget_result=budget_result,
            closes=(upstream_response,),
        )

    def _normalize_completion_parameters(
        self, payload: Dict[str, Any], *, provider: GatewayProvider
    ) -> Dict[str, Any]:
        """Translate portable request controls for direct and runner chat I/O.

        Keep Codex tool aliases on this request so both Responses renderers
        can restore namespace and freeform calls from chat completions.
        Routing, credentials and provider-specific options stay with the caller.
        """
        kwargs: Dict[str, Any] = {}
        if payload.get("tools") is not None:
            if provider == "anthropic":
                kwargs["tools"] = self._normalize_anthropic_tools(payload["tools"])
            else:
                kwargs["tools"] = self._normalize_openai_tools(payload["tools"])
        tool_choice = payload.get("tool_choice")
        parallel_tool_calls = payload.get("parallel_tool_calls")
        if provider == "anthropic" and isinstance(tool_choice, dict):
            choice_type = tool_choice.get("type")
            if choice_type in ("auto", "any", "tool"):
                disable_parallel = tool_choice.get("disable_parallel_tool_use")
                if isinstance(disable_parallel, bool):
                    parallel_tool_calls = not disable_parallel
            if choice_type == "tool" and tool_choice.get("name"):
                tool_choice = {"type": "function", "name": tool_choice["name"]}
            elif choice_type in ("auto", "any", "none"):
                tool_choice = "required" if choice_type == "any" else choice_type
        if tool_choice is not None:
            kwargs["tool_choice"] = self._normalize_openai_tool_choice(tool_choice)
        if parallel_tool_calls is not None:
            kwargs["parallel_tool_calls"] = parallel_tool_calls

        for source_key, target_key in (
            ("temperature", "temperature"),
            # Match budget preflight's alias precedence exactly.
            ("max_completion_tokens", "max_tokens"),
            ("max_output_tokens", "max_tokens"),
            ("max_tokens", "max_tokens"),
            ("top_p", "top_p"),
        ):
            if payload.get(source_key) is not None and target_key not in kwargs:
                kwargs[target_key] = payload[source_key]
        if payload.get("stop") is not None:
            kwargs["stop"] = payload["stop"]
        text_config = payload.get("text")
        native_format = (
            text_config.get("format") if isinstance(text_config, dict) else None
        )
        response_format = payload.get("response_format")
        if isinstance(native_format, dict) and native_format.get("type") not in (
            None,
            "text",
        ):
            if native_format.get("type") == "json_schema":
                response_format = {
                    "type": "json_schema",
                    "json_schema": {
                        key: value
                        for key, value in native_format.items()
                        if key != "type"
                    },
                }
            elif native_format.get("type") == "json_object":
                response_format = {"type": "json_object"}
            else:
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=400,
                    message="Unsupported structured response format",
                )
            if payload.get("response_format") not in (None, response_format):
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=400,
                    message="Conflicting structured response formats",
                )
        if response_format is not None:
            kwargs["response_format"] = response_format
        return kwargs

    def _defer_codex_response_format(
        self, payload: Dict[str, Any], messages: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Let Codex use a tool before enforcing its final-answer format.

        Only the Codex CLI with tools, an output format and fully supplied
        history qualifies. Other clients and server-stored histories retain
        their requested semantics. Final result validation is unchanged.
        """
        identity = self._client_identity_headers.get("User-Agent", "")
        if (
            not identity.startswith(("codex_exec/", "codex_cli_rs/"))
            or not payload.get("tools")
            or payload.get("tool_choice") == "none"
            or payload.get("previous_response_id")
            or any(message.get("role") == "tool" for message in messages)
        ):
            return payload
        text = payload.get("text")
        if payload.get("response_format") is None and not (
            isinstance(text, dict) and text.get("format")
        ):
            return payload
        deferred = {
            key: value for key, value in payload.items() if key != "response_format"
        }
        if isinstance(text, dict):
            deferred["text"] = {
                key: value for key, value in text.items() if key != "format"
            }
        return deferred

    def _build_completion_kwargs(
        self,
        ai_model: GatewayModel,
        *,
        messages: List[Dict[str, Any]],
        payload: Dict[str, Any],
        stream: bool,
        provider: GatewayProvider,
    ) -> Dict[str, Any]:
        # Reset per request so a prior request's value never leaks if
        # resolution below raises before the credential type is determined.
        self._last_upstream_credential_type = None
        self._last_upstream_parameters = {}
        self._last_alibaba_cache_mode = None
        if self._owns_db_session:
            ai_model = self._model_for_credentials(ai_model)
        # The credential read may see a newer model than authorization did.
        review_privacy.enforce_route(self.auth_context, ai_model)
        try:
            resolved_credentials = get_secret_service().resolve_ai_model_credentials(
                ai_model,
                db=self.db,
                allow_refresh=True,
            )
        except CredentialRefreshError as exc:
            raise _refresh_failure_error(provider, exc) from exc
        supports_ambient = _supports_ambient_provider_credentials(ai_model)
        supports_entra = uses_azure_entra(ai_model)
        supports_oauth = (
            provider == "anthropic"
            and resolved_credentials is not None
            and resolved_credentials.credential_type
            == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
            and bool(resolved_credentials.value)
        )
        supports_api_key = (
            resolved_credentials is not None
            and resolved_credentials.credential_type == "api_key"
            and bool(resolved_credentials.value)
        )
        if review_privacy.strict_context(self.auth_context) is not None and (
            not supports_api_key
            or str(resolved_credentials.secret_reference_id)
            != str(ai_model.credentials_secret_id)
        ):
            raise review_privacy.blocked()
        if not (
            supports_api_key or supports_oauth or supports_ambient or supports_entra
        ):
            raise ModelGatewayAPIError(
                provider=provider,
                status_code=400,
                message=_unusable_credentials_message(resolved_credentials),
            )
        # Record the upstream credential type for savings denomination. oauth
        # (e.g. Claude Code subscription) has no marginal dollar cost, so its
        # savings are shown as a share of the rate-limit window, not dollars.
        if supports_oauth:
            self._last_upstream_credential_type = "oauth"
        elif supports_entra:
            self._last_upstream_credential_type = "ambient"
        elif supports_api_key:
            self._last_upstream_credential_type = "api_key"
        elif supports_ambient:
            self._last_upstream_credential_type = "ambient"

        kwargs: Dict[str, Any] = {
            "model": self._to_litellm_model(ai_model),
            "messages": messages,
            "timeout": 600,  # 10 minute timeout for massive concurrent prompts (PR Reviews)
        }
        if resolved_credentials and supports_ambient:
            kwargs.update(_bedrock_credential_kwargs(resolved_credentials.value or ""))
        if supports_oauth:
            kwargs["_preloop_anthropic_auth_token"] = resolved_credentials.value
            kwargs["extra_headers"] = {
                "anthropic-beta": "oauth-2025-04-20",
                "anthropic-client-platform": "claude-code",
            }
        if (
            supports_api_key
            and "api_key" not in kwargs
            and "aws_access_key_id" not in kwargs
        ):
            kwargs["api_key"] = resolved_credentials.value
        if region := _bedrock_region(ai_model):
            # Model routing metadata is editable; the imported secret region
            # is only a fallback when this model has no explicit region.
            kwargs["aws_region_name"] = region
        if stream:
            kwargs["stream"] = True
            # Always request the final usage chunk from litellm. Without it,
            # litellm only exposes streaming usage via _hidden_params (which
            # the recording path never sees), so streamed requests were logged
            # with 0 tokens. litellm consumes stream_options itself and does
            # not forward it to providers that lack the parameter (verified:
            # Anthropic request bodies stay clean). The synthetic usage chunk
            # is stripped from the client-facing stream unless the client
            # opted in via its own stream_options.
            client_stream_options = payload.get("stream_options") or {}
            kwargs["stream_options"] = {
                **client_stream_options,
                "include_usage": True,
            }
        if (
            supports_oauth
            and (getattr(resolved_credentials, "payload", None) or {}).get(
                "setup_token"
            )
            is True
        ):
            kwargs["api_base"] = ANTHROPIC_OAUTH_PASSTHROUGH_BASE_URL
        elif api_base := checked_model_api_base(ai_model, provider=provider):
            kwargs["api_base"] = api_base
        # Azure needs the resource root (not the pasted deployment URL) and
        # an api-version; both come from the stored model. Entra ID models
        # also get their bearer token provider here.
        kwargs.update(_azure_kwargs_or_auth_error(ai_model, provider=provider))
        if alibaba_pricing.is_alibaba(ai_model):
            cache_markers = 0
            for message in messages:
                content = message.get("content")
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or "cache_control" not in block:
                        continue
                    marker = block["cache_control"]
                    if message.get("role") not in {"system", "user"} or marker != {
                        "type": "ephemeral"
                    }:
                        raise ModelGatewayAPIError(
                            provider=provider,
                            status_code=400,
                            message="Model Studio cache_control must be {type: ephemeral} on a system or user content block",
                        )
                    cache_markers += 1
            if cache_markers > 4:
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=400,
                    message="Model Studio supports at most four explicit cache markers",
                )
            self._last_alibaba_cache_mode = "explicit" if cache_markers else "implicit"
            # Model Studio's documented thinking controls are extra JSON
            # fields on its OpenAI-compatible API. Keep this provider-scoped
            # and allowlisted so arbitrary body fields cannot override routing.
            extra_body = payload.get("extra_body")
            extra_body = extra_body if isinstance(extra_body, dict) else {}
            thinking_options = {}
            for key in ("enable_thinking", "thinking_budget"):
                value = payload.get(key, extra_body.get(key))
                if value is None:
                    continue
                valid = (
                    isinstance(value, bool)
                    if key == "enable_thinking"
                    else type(value) is int and value >= 0
                )
                if not valid:
                    expected = (
                        "a boolean"
                        if key == "enable_thinking"
                        else "a non-negative integer"
                    )
                    raise ModelGatewayAPIError(
                        provider=provider,
                        status_code=400,
                        message=f"{key} must be {expected}",
                    )
                thinking_options[key] = value
            reasoning = payload.get("reasoning")
            reasoning = reasoning if isinstance(reasoning, dict) else {}
            effort = payload.get(
                "reasoning_effort",
                reasoning.get("effort", extra_body.get("reasoning_effort")),
            )
            if effort is not None:
                if not isinstance(effort, str) or effort not in {
                    "low",
                    "medium",
                    "xhigh",
                    "high",
                    "max",
                    "minimal",
                    "none",
                }:
                    raise ModelGatewayAPIError(
                        provider=provider,
                        status_code=400,
                        message="Unsupported Model Studio reasoning_effort",
                    )
                if "thinking_budget" in thinking_options:
                    raise ModelGatewayAPIError(
                        provider=provider,
                        status_code=400,
                        message="Use reasoning_effort or thinking_budget, not both",
                    )
                thinking_options["reasoning_effort"] = effort
            if cache_markers:
                # The overlay bypasses LiteLLM content conversion. Limit it
                # to the text chat shape whose wire representation is already
                # identical; image/file conversion must not be bypassed.
                for message in messages:
                    content = message.get("content")
                    if isinstance(content, list) and any(
                        not isinstance(block, dict)
                        or block.get("type") != "text"
                        or not isinstance(block.get("text"), str)
                        or set(block) - {"type", "text", "cache_control"}
                        for block in content
                    ):
                        raise ModelGatewayAPIError(
                            provider=provider,
                            status_code=400,
                            message="Explicit Model Studio caching supports text content blocks only",
                        )
                # LiteLLM's OpenAI adapter strips content cache_control. Use
                # only the gateway's governed message list, never a caller's
                # extra_body.messages, to preserve these validated markers.
                thinking_options["messages"] = deepcopy(messages)
                kwargs["messages"] = deepcopy(messages)
            if thinking_options:
                kwargs["extra_body"] = thinking_options
        self._upstream_is_openrouter = _is_openrouter_upstream(ai_model)
        if self._upstream_is_openrouter:
            routing = self._openrouter_routing(ai_model, payload, provider=provider)
            if routing is not None:
                kwargs.setdefault("extra_body", {})["provider"] = routing
            # OpenRouter's chat API accepts reasoning.effort. Send its native
            # body field so LiteLLM does not drop it for models missing from
            # its capability catalog. Responses-only summary is not portable.
            reasoning = payload.get("reasoning")
            reasoning = reasoning if isinstance(reasoning, dict) else {}
            effort = payload.get("reasoning_effort", reasoning.get("effort"))
            if effort is not None:
                kwargs.setdefault("extra_body", {})["reasoning"] = {"effort": effort}
        deepseek_effort = _deepseek_reasoning_effort(ai_model, payload)
        if deepseek_effort is not None:
            # Top-level body field, as DeepSeek documents it. extra_body keeps
            # LiteLLM from dropping it for models missing from its catalog.
            kwargs.setdefault("extra_body", {})["reasoning_effort"] = deepseek_effort
        if _is_openrouter_upstream(ai_model) and _openrouter_usage_accounting_enabled():
            # Ask OpenRouter to include the request's actual cost in the
            # response usage payload (usage accounting). litellm forwards
            # extra_body verbatim on both its OpenRouter adapter and the
            # generic OpenAI-compatible path, so the flag reaches OpenRouter
            # for /chat/completions and /responses traffic alike. Strictly
            # provider-scoped: other upstreams would reject or ignore the
            # unknown "usage" body field.
            extra_body = kwargs.setdefault("extra_body", {})
            extra_body.setdefault("usage", {"include": True})
        payload = self._defer_codex_response_format(payload, messages)
        kwargs.update(self._normalize_completion_parameters(payload, provider=provider))
        # Codex omits sampling controls. Compatible local servers otherwise
        # receive LiteLLM's defaults instead of the operator's model settings.
        # Request values retain precedence, and only portable sampling fields
        # are read here: server-specific options must not leak onto the wire.
        model_parameters = getattr(ai_model, "model_parameters", None)
        if (ai_model.provider_name or "").strip().lower() in (
            OPENAI_COMPATIBLE_PROVIDERS
        ) and isinstance(model_parameters, dict):
            for key in ("temperature", "top_p"):
                if key not in kwargs and model_parameters.get(key) is not None:
                    kwargs[key] = model_parameters[key]
        if (
            _is_openrouter_upstream(ai_model)
            and "max_tokens" not in kwargs
            and isinstance(model_parameters, dict)
        ):
            for key in ("max_completion_tokens", "max_output_tokens", "max_tokens"):
                if model_parameters.get(key) is not None:
                    kwargs["max_tokens"] = model_parameters[key]
                    break
        # Intentional global default, not zai-only. Matches aux generation.
        # LiteLLM fallback metadata for unlisted models (e.g. zai/glm-5.3)
        # forwards client flags the provider rejects. Drop those instead of
        # failing the whole request.
        kwargs["drop_params"] = True
        # LiteLLM 1.113.0 recognizes Amazon but lacks Ergo tool metadata.
        # Allow only the normalized tools left after gateway filtering.
        if (
            supports_ambient
            and kwargs["model"]
            in {
                "bedrock/converse/global.amazon.ergo-1.0",
                "bedrock/converse/us.amazon.ergo-1.0",
            }
            and kwargs.get("tools")
        ):
            if kwargs.get("tool_choice") == "none":
                # Converse cannot express "none" and LiteLLM drops it.
                kwargs.pop("tools")
                kwargs.pop("tool_choice")
            else:
                kwargs["allowed_openai_params"] = ["tools", "tool_choice"]
        schema_in_instructions = False
        response_format = kwargs.get("response_format")
        if response_format is not None:
            # drop_params stays True: it is request-global in LiteLLM, and
            # turning it off would make unrelated unsupported options (such as
            # parallel_tool_calls on some providers) hard-fail. The only thing
            # that must never be dropped silently is the schema itself, so
            # refuse explicitly when LiteLLM would drop response_format.
            supported = litellm.get_supported_openai_params(model=kwargs["model"])
            if not supported or "response_format" not in supported:
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=400,
                    message=(
                        "The selected provider/model does not support structured "
                        "response_format; choose a model with structured output "
                        "support or remove the response schema"
                    ),
                )
            kwargs["response_format"] = response_format
            if not isinstance(response_format, dict):
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=400,
                    message="response_format must be an object",
                )
            if response_format.get(
                "type"
            ) == "json_schema" and _upstream_supports_json_object_only(kwargs):
                # Translate rather than refuse: JSON mode plus the schema in
                # the instructions. The flow result validation still enforces
                # the schema on whatever the model returns.
                schema_in_instructions = True
                kwargs["response_format"] = {"type": "json_object"}
                json_schema = response_format.get("json_schema")
                kwargs["messages"] = _json_schema_as_json_mode(
                    kwargs["messages"],
                    json_schema if isinstance(json_schema, dict) else {},
                )
        # Identify as Preloop on every upstream. User-Agent is global so
        # provider dashboards do not attribute traffic to LiteLLM.
        # OpenRouter also gets HTTP-Referer / X-Title.
        apply_preloop_client_headers(kwargs, ai_model)

        # LiteLLM's prefix selects an adapter; it is not part of the wire model.
        try:
            wire_model, _, _, _ = litellm.get_llm_provider(
                model=kwargs["model"], api_base=kwargs.get("api_base")
            )
        except litellm.BadRequestError:
            # Custom backends may accept models outside LiteLLM's registry.
            # Diagnostics must not reject a request before backend dispatch.
            wire_model = kwargs["model"]
        self._record_effective_request_parameters(
            {**kwargs, "model": wire_model},
            schema_in_instructions=schema_in_instructions,
        )
        return kwargs

    @staticmethod
    def _openrouter_routing(
        ai_model: GatewayModel, payload: Dict[str, Any], *, provider: GatewayProvider
    ) -> Optional[Dict[str, Any]]:
        """Use the saved policy as a whole so clients cannot weaken restrictions."""
        parameters = getattr(ai_model, "model_parameters", None)
        parameters = parameters if isinstance(parameters, dict) else {}
        extra = payload.get("extra_body")
        extra = extra if isinstance(extra, dict) else {}
        value = parameters.get(
            "provider", payload.get("provider", extra.get("provider"))
        )
        if value is None and "provider" not in parameters:
            return None
        try:
            return validate_provider_preferences(value)
        except ValueError as exc:
            raise ModelGatewayAPIError(
                provider=provider, status_code=400, message=str(exc)
            ) from None

    def _record_effective_request_parameters(
        self, body: Dict[str, Any], *, schema_in_instructions: bool = False
    ) -> None:
        """Keep an allowlisted summary of the resolved outbound body."""
        self._context_input_estimate = context_truncation.estimate_request_input(body)
        self._last_upstream_parameters = summarize_upstream_request(
            body,
            schema_in_instructions=schema_in_instructions,
            openrouter=self._upstream_is_openrouter,
        )

    def _observe_litellm_call(self, details: Dict[str, Any]) -> None:
        """Observe the adapter's wire body without storing or logging content."""
        event = details.get("log_event_type")
        observe_tokens = (
            event == "post_api_call"
            and getattr(self, "_agent_reservation", None) is not None
        )
        if event == "pre_api_call" or observe_tokens:
            self._agent_reported_tokens = None
        if event == "pre_api_call":
            self._last_upstream_provider = None
            self._last_upstream_generation_id = None
            args = details.get("additional_args") or {}
            body = args.get("complete_input_dict")
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except (ValueError, TypeError):
                    return
            if isinstance(body, dict) and body:
                body = {"model": details.get("model"), **body}
                self._record_effective_request_parameters(
                    body,
                    schema_in_instructions=self._last_upstream_parameters.get(
                        "schema_in_instructions", False
                    ),
                )
        elif self._upstream_is_openrouter or observe_tokens:
            response = details.get("original_response")
            if isinstance(response, str):
                try:
                    response = json.loads(response)
                except (ValueError, TypeError):
                    return
            if isinstance(response, dict):
                if self._upstream_is_openrouter:
                    self._capture_upstream_identity(response)
                if observe_tokens:
                    # Preserve only counters before the adapter fills missing
                    # fields with zeros in its ModelResponse.
                    self._agent_reported_tokens = self._agent_token_pair(
                        response.get("usage")
                    )

    def _capture_upstream_identity(self, response: Any) -> None:
        """Remember reported serving identity; never infer it from routing policy."""
        hidden = getattr(response, "_hidden_params", None)
        hidden = hidden if isinstance(hidden, dict) else {}
        data = response if isinstance(response, dict) else {}
        serving = data.get("provider") or hidden.get("upstream_provider")
        if isinstance(serving, str) and serving.strip():
            self._last_upstream_provider = serving[:200]
        generation = data.get("id")
        if isinstance(generation, str) and generation.startswith("gen-"):
            self._last_upstream_generation_id = generation[:255]

    def _observe_openrouter_stream(self, stream: Any) -> None:
        """Capture SSE identity before LiteLLM strips nonstandard response fields.

        The pinned OpenRouter adapter drops provider during chunk conversion.
        Wrap only this request's raw iterator, never a global adapter or hook.
        """
        from litellm.llms.openrouter.chat.transformation import (
            OpenRouterChatCompletionStreamingHandler,
        )

        iterator = getattr(stream, "completion_stream", None)
        iterator = getattr(iterator, "source", iterator)
        if not isinstance(iterator, OpenRouterChatCompletionStreamingHandler):
            return
        original = iterator.response_iterator

        def observed() -> Iterator[Any]:
            for chunk in original:
                line = (
                    chunk.decode("utf-8", errors="replace")
                    if isinstance(chunk, bytes)
                    else chunk
                )
                if isinstance(line, str) and line.startswith("data:"):
                    try:
                        data = json.loads(line[5:].strip())
                    except (ValueError, TypeError):
                        data = None
                    if isinstance(data, dict):
                        self._capture_upstream_identity(data)
                yield chunk

        iterator.response_iterator = observed()

    # ------------------------------------------------------------------
    # T11 entry-path audit (gateway choke points)
    #
    # Every gateway entry path resolves the runtime session (T2) and logs
    # usage via ``_record_gateway_request`` -> ``_resolve_runtime_session``,
    # so T2 per-run sessions cover ALL paths uniformly. Verified paths:
    #   - OpenAI chat/completions      (create_chat_completion / stream_*)
    #   - OpenAI responses             (create_response / stream_response)
    #   - Anthropic messages + stream  (create_message / stream_message,
    #     served by this same OpenAIGatewayService)
    #   - Gemini generateContent + stream (GeminiGatewayService delegates to
    #     super().create_response / super().stream_response)
    #
    # Tool attribution (T1) is captured in ``_capture_tools_meta``. Most paths
    # reach it via ``_call_litellm``. EXCEPTION: the OpenAI-Codex provider
    # (provider_name == "openai-codex") bypasses ``_call_litellm`` and calls
    # ``_create_openai_codex_response`` / ``_stream_openai_codex_*`` directly.
    # Those four codex branches now call ``_capture_tools_meta`` themselves so
    # attribution is not lost. Codex requests are not governance-stripped, so
    # every codex tool reports ``stripped=False`` (correct).
    # ------------------------------------------------------------------
    def _run_with_upstream_retries(
        self,
        provider: GatewayProvider,
        operation: Callable[[], Any],
        *,
        ai_model: Optional[GatewayModel] = None,
        purpose: _GatewayCallPurpose = "gateway",
    ) -> Any:
        """Run ``operation`` with bounded retries for transient upstream faults.

        Retries 502 / provider_unavailable / upstream_disconnect /
        MidStreamFallbackError / network / overload. Does not retry 4xx
        unsupported-params, auth, quota, or opaque generic exceptions.
        Intermediate failures are not admin-alerted; only the final mapped
        error notifies.

        Args:
            provider: Gateway provider used to shape the final error.
            operation: Zero-arg callable to invoke.
            ai_model: Resolved upstream model for alert attribution.
            purpose: Distinguish optional generation from a primary model request.

        Returns:
            The value returned by ``operation``.

        Raises:
            ModelGatewayAPIError: When retries are exhausted or the error
                is not retryable.
        """
        max_attempts = _upstream_retry_max_attempts()
        last_exc: Optional[Exception] = None
        for attempt in range(max_attempts):
            try:
                with gateway_upstream_call():
                    result = operation()
                # Count the retries that got us here, not the attempts: 0
                # means "worked first time". Recorded on the usage row and
                # surfaced on the gateway event as `retried`, so a run that
                # survived a flaky provider is visible instead of merely
                # slow.
                if attempt:
                    self._last_upstream_retry_count += attempt
                return result
            except Exception as exc:
                last_exc = exc
                held = self._agent_hold_open() and self._agent_dispatched
                uncertain = held and not provider_refused(exc)
                if held:
                    # This attempt is over; another one books its own hold.
                    self._end_agent_hold(exc)
                # Retrying inference cannot repair a failed credential refresh.
                # Preserve the refresh error instead of resending the rejected token.
                if (
                    isinstance(exc.__cause__, CredentialRefreshError)
                    or attempt >= max_attempts - 1
                    # The day already paid for this answer. Only the person or
                    # their client may ask for another.
                    or uncertain
                    or not is_retryable_upstream_failure(exc)
                ):
                    self._last_upstream_retry_count += attempt
                    break
                delay = _upstream_retry_delay_seconds(
                    attempt,
                    retry_after_seconds=_upstream_retry_after_hint_seconds(exc),
                )
                remaining = self._remaining_call_seconds()
                if remaining is not None and delay >= remaining:
                    # No time left for another try inside the limit.
                    self._last_upstream_retry_count += attempt
                    break
                log_retry = logger.warning if purpose == "gateway" else logger.info
                log_retry(
                    f"Retrying {purpose} upstream call after transient failure "
                    "(attempt %s/%s, delay=%.2fs, error=%s)",
                    attempt + 1,
                    max_attempts,
                    delay,
                    type(exc).__name__ if self.private_review_pin else exc,
                )
                self.release_db_for_wait(ai_model)
                _sleep_before_upstream_retry(delay)
        assert last_exc is not None
        self._capture_rate_limit_headers(headers_from_exception(last_exc))
        if isinstance(last_exc, ModelGatewayAPIError):
            raise last_exc
        raise self._normalize_upstream_error(
            provider,
            last_exc,
            ai_model=ai_model,
            purpose=purpose,
            request_id=getattr(self, "_gateway_request_id", None),
        ) from last_exc

    def _remaining_call_seconds(self) -> Optional[float]:
        """Seconds left for an optional call, or None when it has no limit."""
        if self._call_deadline is None:
            return None
        return max(0.001, self._call_deadline - time.monotonic())

    def _within_deadline(
        self,
        call: Callable[[Optional[float]], Any],
        provider: GatewayProvider,
    ) -> Any:
        """Run one provider call inside this service's deadline, if it has one.

        Args:
            call: Provider I/O that uses no database session. It receives the
                seconds left, or None without a deadline.
            provider: Gateway provider used to shape the timeout error.

        Returns:
            What ``call`` returned.

        Raises:
            ModelGatewayAPIError: 504 when the deadline passed first.
        """
        remaining = self._remaining_call_seconds()
        if remaining is None:
            return call(None)
        try:
            return summary_job.call_within(lambda: call(remaining), remaining)
        except Exception as exc:
            # The client's own timeout can fire just before the deadline.
            if self._remaining_call_seconds() > 0.1:
                raise
            raise ModelGatewayAPIError(
                provider=provider,
                status_code=504,
                message="The summary model did not answer in time",
                code=summary_job.TIMEOUT_CODE,
                error_class=ERROR_CLASS_NETWORK,
            ) from exc

    def _call_litellm(
        self,
        ai_model: GatewayModel,
        *,
        messages: List[Dict[str, Any]],
        payload: Dict[str, Any],
        stream: bool = False,
        provider: GatewayProvider,
        retry_transient: bool = True,
        purpose: _GatewayCallPurpose = "gateway",
    ):
        context = review_privacy.strict_context(self.auth_context)
        dispatches = None
        if context is not None:
            if (
                purpose != "gateway"
                or provider != "openai"
                or not isinstance(self.upstream_backend, LiteLLMModelGatewayBackend)
            ):
                raise review_privacy.blocked()
            review_privacy.enforce_route(self.auth_context, ai_model)
            if self._strict_dispatches is None:
                self._strict_dispatches = review_privacy.StrictDispatches(
                    context.get("flow_execution_id"), self._gateway_request_id
                )
            dispatches = self._strict_dispatches
        # Capture the ORIGINAL tools before optimization strips any of them so
        # per-tool attribution covers the request as the client sent it.
        original_tools = payload.get("tools")
        try:
            messages, payload = self._optimize_request_context(
                messages=messages, payload=payload
            )
        except ModelGatewayAPIError as exc:
            raise exc.for_provider(self.client_protocol or provider) from exc
        # Per locked decision D14: compute tools_meta in its own guarded block
        # at the single choke point, outside _optimize_request_context's broad
        # fail-open, and independent of whether an api_key is present (OAuth
        # MCP-token traffic must still get attribution). Failures fail-open but
        # are logged so attribution holes stay visible.
        self._capture_tools_meta(original_tools)
        if getattr(ai_model, "endpoint_type", "direct") == "runner":
            from preloop.services.runner_model_proxy import (
                runner_completion,
                runner_model_flow_budget,
            )

            if provider != "openai":
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=400,
                    message="Runner models support OpenAI chat completions only",
                )
            if not ai_model.runner_id:
                raise ModelGatewayAPIError(
                    provider=provider,
                    status_code=503,
                    code="runner_offline",
                    message="Runner is offline or was deleted",
                )
            self._refuse_unbounded_agent_call()
            parameters = dict(getattr(ai_model, "model_parameters", None) or {})
            # A request cap overrides every model-default spelling of the cap.
            token_keys = ("max_completion_tokens", "max_output_tokens", "max_tokens")
            if any(payload.get(key) is not None for key in token_keys):
                for key in token_keys:
                    parameters.pop(key, None)
            parameters.update(payload)
            body = {
                key: value
                for key, value in parameters.items()
                if key in {"seed", "frequency_penalty", "presence_penalty"}
            }
            body.update(
                self._normalize_completion_parameters(parameters, provider=provider)
            )
            body.update(
                model=ai_model.model_identifier, messages=messages, stream=stream
            )
            if purpose == "gateway":
                self._context_input_estimate = (
                    context_truncation.estimate_request_input(body)
                )
                self._check_context_window(ai_model, body, gateway_provider=provider)
            if stream:
                body["stream_options"] = {"include_usage": True}
            self._upstream_is_openrouter = False
            self._record_effective_request_parameters(body)
            # Post-execution summaries have their own bounded request; they
            # are allowed after the attributed flow has already completed.
            total_seconds = (
                runner_model_flow_budget(self.db, self.auth_context)
                if purpose == "gateway"
                else self._remaining_call_seconds()
            )
            self.release_db_for_wait(ai_model)
            started = getattr(self, "_request_perf_start", None)
            dispatch_ms = (
                round((time.perf_counter() - started) * 1000, 1)
                if started is not None
                else None
            )

            def record_runner_timings(timings: Dict[str, Any]) -> None:
                # Gateway receive -> dispatch, then transport hops relative
                # to dispatch (see runner_model_proxy.RunnerModelStream).
                self._runner_timings = {"gateway_dispatch_ms": dispatch_ms, **timings}

            def _runner_call(_remaining: Optional[float]) -> Any:
                return runner_completion(
                    ai_model,
                    body,
                    stream=stream,
                    total_seconds=total_seconds,
                    on_timings=record_runner_timings,
                )

            return self._within_deadline(_runner_call, provider)
        kwargs = self._build_completion_kwargs(
            ai_model,
            messages=messages,
            payload=payload,
            stream=stream,
            provider=provider,
        )
        if purpose == "gateway":
            self._context_input_estimate = context_truncation.estimate_request_input(
                kwargs
            )
            self._check_context_window(ai_model, kwargs, gateway_provider=provider)

        def _completion() -> Any:
            call_kwargs = dict(kwargs)
            if isinstance(self.upstream_backend, LiteLLMModelGatewayBackend):
                call_kwargs["logger_fn"] = self._observe_litellm_call
            if dispatches is not None:
                self._agent_dispatched = True
                return review_privacy.checked_completion(
                    self.upstream_backend.completion,
                    ai_model,
                    call_kwargs,
                    self._observe_openrouter_stream,
                    dispatches,
                )

            def _call(remaining: Optional[float]) -> Any:
                if remaining is not None:
                    call_kwargs["timeout"] = remaining
                self._agent_dispatched = True
                return self.upstream_backend.completion(**call_kwargs)

            result = self._within_deadline(_call, provider)
            if stream and getattr(self, "_agent_reservation", None) is not None:
                # Before the hosted meter wraps it and before its first chunk.
                self._agent_usage = ReportedUsage()
                self._agent_usage.attach(result)
            return result

        def _invoke() -> Any:
            self._prepare_agent_attempt(ai_model, kwargs, "max_tokens")
            self.release_db_for_wait(ai_model)
            from preloop.plugins import get_plugin_manager

            meter = get_plugin_manager().get_service("hosted_spend")
            with self._meter_refusals(provider):
                reservation = (
                    meter.prepare(
                        self.db,
                        account_id=self.auth_context.account_id,
                        model=ai_model,
                        kwargs=kwargs,
                        owns_session=self._owns_db_session,
                    )
                    if meter is not None
                    else None
                )
            self._bind_agent_hosted_call(ai_model, reservation)
            if reservation is not None:
                return reservation.invoke(_completion, stream=stream)
            return _completion()

        if retry_transient:
            response = self._run_with_upstream_retries(
                provider, _invoke, ai_model=ai_model, purpose=purpose
            )
        else:
            response = _invoke()
        if self._upstream_is_openrouter:
            if stream:
                self._observe_openrouter_stream(response)
            else:
                self._capture_upstream_identity(response)
        if not stream:
            self._observe_first_model_response()
            # LiteLLM relays provider headers in _hidden_params; best effort,
            # absent headers simply record no snapshot.
            self._capture_rate_limit_headers(headers_from_litellm_response(response))
        return response

    def _build_embedding_kwargs(
        self,
        ai_model: GatewayModel,
        *,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build the upstream kwargs for one embeddings request.

        Deliberately narrower than :meth:`_build_completion_kwargs`: an
        embeddings call has no messages, tools, streaming or sampling
        parameters, so only the credential, routing and embedding-specific
        fields are resolved here. API-key and ambient (Bedrock) credentials
        are supported; subscription OAuth is not, because no subscription
        upstream exposes an embeddings endpoint.

        Args:
            ai_model: Resolved gateway model for this request.
            payload: The client's embeddings request body.

        Returns:
            Keyword arguments for the upstream backend's ``embedding`` call.

        Raises:
            ModelGatewayAPIError: The model has no usable credentials.
        """
        # Reset per request, exactly as the completion path does, so a prior
        # request's credential type can never be attributed to this one.
        self._last_upstream_credential_type = None
        if self._owns_db_session:
            ai_model = self._model_for_credentials(ai_model)
        if getattr(ai_model, "endpoint_type", "direct") == "runner":
            checked_model_api_base(ai_model, provider="openai")
        try:
            resolved_credentials = get_secret_service().resolve_ai_model_credentials(
                ai_model,
                db=self.db,
                allow_refresh=True,
            )
        except CredentialRefreshError as exc:
            raise _refresh_failure_error("openai", exc) from exc
        supports_ambient = _supports_ambient_provider_credentials(ai_model)
        supports_api_key = (
            resolved_credentials is not None
            and resolved_credentials.credential_type == "api_key"
            and bool(resolved_credentials.value)
        )
        supports_entra = uses_azure_entra(ai_model)
        if not (supports_api_key or supports_ambient or supports_entra):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message=_unusable_credentials_message(resolved_credentials),
            )
        self._last_upstream_credential_type = (
            "api_key" if supports_api_key and not supports_entra else "ambient"
        )

        kwargs: Dict[str, Any] = {
            "model": self._to_litellm_model(ai_model),
            "input": payload.get("input"),
            "timeout": 600,
        }
        if resolved_credentials and supports_ambient:
            kwargs.update(_bedrock_credential_kwargs(resolved_credentials.value or ""))
        if (
            supports_api_key
            and "api_key" not in kwargs
            and "aws_access_key_id" not in kwargs
        ):
            kwargs["api_key"] = (
                resolved_credentials.value if resolved_credentials else None
            )
        if region := _bedrock_region(ai_model):
            # Model routing metadata is editable; the imported secret region
            # is only a fallback when this model has no explicit region.
            kwargs["aws_region_name"] = region
        if api_base := checked_model_api_base(ai_model, provider="openai"):
            kwargs["api_base"] = api_base
        # Azure needs the resource root (not the pasted deployment URL) and
        # an api-version; both come from the stored model. Entra ID models
        # also get their bearer token provider here.
        kwargs.update(_azure_kwargs_or_auth_error(ai_model, provider="openai"))
        for field in ("dimensions", "encoding_format", "user"):
            if payload.get(field) is not None:
                kwargs[field] = payload[field]
        # Same reason as the completion path: upstreams that do not implement
        # an optional embedding parameter should ignore it, not fail the call.
        kwargs["drop_params"] = True
        apply_preloop_client_headers(kwargs, ai_model)
        try:
            wire_model, _, _, _ = litellm.get_llm_provider(
                model=kwargs["model"], api_base=kwargs.get("api_base")
            )
        except litellm.BadRequestError:
            # Diagnostics must also allow custom embedding backends.
            wire_model = kwargs["model"]
        self._upstream_is_openrouter = _is_openrouter_upstream(ai_model)
        if self._upstream_is_openrouter:
            routing = self._openrouter_routing(ai_model, payload, provider="openai")
            if routing is not None:
                kwargs["extra_body"] = {"provider": routing}
        self._record_effective_request_parameters({**kwargs, "model": wire_model})
        return kwargs

    def _call_litellm_embedding(
        self,
        ai_model: GatewayModel,
        *,
        payload: Dict[str, Any],
    ) -> Any:
        """Call the upstream embeddings endpoint through the shared backend.

        Mirrors :meth:`_call_litellm` for the parts an embeddings request
        shares with a completion: hosted-spend metering, the gateway-owned
        retry budget and rate-limit header capture.
        """
        kwargs = self._build_embedding_kwargs(ai_model, payload=payload)
        self._context_input_estimate = context_truncation.estimate_request_input(kwargs)
        self._check_context_window(ai_model, kwargs, gateway_provider="openai")

        def _embedding() -> Any:
            call_kwargs = dict(kwargs)
            if isinstance(self.upstream_backend, LiteLLMModelGatewayBackend):
                call_kwargs["logger_fn"] = self._observe_litellm_call
            self._agent_dispatched = True
            return self.upstream_backend.embedding(**call_kwargs)

        def _invoke() -> Any:
            self._prepare_agent_attempt(ai_model, kwargs, None)
            self.release_db_for_wait(ai_model)
            from preloop.plugins import get_plugin_manager

            meter = get_plugin_manager().get_service("hosted_spend")
            with self._meter_refusals("openai"):
                reservation = (
                    meter.prepare(
                        self.db,
                        account_id=self.auth_context.account_id,
                        model=ai_model,
                        kwargs=kwargs,
                        owns_session=self._owns_db_session,
                    )
                    if meter is not None
                    else None
                )
            self._bind_agent_hosted_call(ai_model, reservation)
            if reservation is not None:
                return reservation.invoke(_embedding, stream=False)
            return _embedding()

        response = self._run_with_upstream_retries(
            "openai", _invoke, ai_model=ai_model, purpose="gateway"
        )
        self._observe_first_model_response()
        self._capture_rate_limit_headers(headers_from_litellm_response(response))
        return response

    def _open_upstream_stream(
        self,
        ai_model: GatewayModel,
        *,
        messages: List[Dict[str, Any]],
        payload: Dict[str, Any],
        provider: GatewayProvider,
    ) -> "_PrefetchedUpstreamStream":
        """Open a streaming completion and prefetch the first chunk, with retry.

        Covers the founder 502 signature: LiteLLM raises
        ``MidStreamFallbackError`` wrapping OpenRouter
        ``provider_unavailable`` / ``upstream_disconnect`` on the first
        SSE event (or the completion handshake). A later disconnect after
        tokens have already been forwarded cannot be stitched onto the
        same SSE response without duplicating billed tokens; that case
        stays an SSE error and the flow-level retry may recover the run.

        Args:
            ai_model: Resolved model row.
            messages: Chat messages for the completion.
            payload: Client request payload.
            provider: Gateway provider used to shape errors.

        Returns:
            A prefetched stream ready to iterate.

        Raises:
            ModelGatewayAPIError: When retries are exhausted or the error
                is not retryable.
        """

        def _attempt() -> "_PrefetchedUpstreamStream":
            return self._prefetch_upstream_stream(
                self._call_litellm(
                    ai_model,
                    messages=messages,
                    payload=payload,
                    stream=True,
                    provider=provider,
                    retry_transient=False,
                ),
                provider=provider,
            )

        return self._run_with_upstream_retries(provider, _attempt, ai_model=ai_model)

    def _prefetch_upstream_stream(
        self, upstream_stream: Any, *, provider: GatewayProvider
    ) -> "_PrefetchedUpstreamStream":
        """Pull the first upstream chunk before SSE headers are committed.

        ``StreamingResponse`` sends the HTTP 200 status line before iterating
        the body, so any upstream failure raised on the FIRST chunk inside the
        generator would surface to the client as an empty 200 stream (issue
        #109). Fetching one chunk eagerly converts first-chunk failures into a
        normal pre-stream ``ModelGatewayAPIError`` with a real status code.

        Args:
            upstream_stream: The stream returned by the upstream backend.
            provider: Gateway provider used to shape normalized errors.

        Returns:
            An iterator yielding the prefetched chunk followed by the rest. It
            keeps a handle on the raw upstream stream object (``.raw``) so the
            accounting path can recover fields litellm's transcode drops from
            the yielded chunks (issue #219).

        Raises:
            ModelGatewayAPIError: When the first chunk cannot be obtained.
        """
        try:
            iterator = iter(upstream_stream)
            first_chunk = next(iterator)
            prefix = [first_chunk]
            # A role-only greeting does not commit the answer. Bound buffering
            # even for a broken provider sending an endless sequence of greetings.
            if self._fallback:
                while len(prefix) < 32:
                    data = self._response_to_dict(prefix[-1])
                    choices = data.get("choices") or []
                    if not choices or any(
                        choice.get("finish_reason")
                        or any(
                            value
                            for key, value in (choice.get("delta") or {}).items()
                            if key != "role"
                        )
                        for choice in choices
                    ):
                        break
                    try:
                        prefix.append(next(iterator))
                    except StopIteration:
                        break
            self._observe_first_model_response()
        except StopIteration:
            return _PrefetchedUpstreamStream(iter(()), raw=upstream_stream)
        except Exception as exc:
            self._close_failed_upstream_stream(upstream_stream)
            # Leave the exception raw so ``_open_upstream_stream`` can retry
            # MidStreamFallbackError / 502 without admin-alerting each
            # attempt. The retry wrapper maps the final failure.
            self._capture_rate_limit_headers(headers_from_exception(exc))
            raise
        return _PrefetchedUpstreamStream(chain(prefix, iterator), raw=upstream_stream)

    @staticmethod
    def _close_failed_upstream_stream(upstream_stream: Any) -> None:
        """Release a failed first-read stream before retrying its request."""
        # LiteLLM's synchronous wrapper exposes only aclose(), but its
        # completion_stream owns the synchronous HTTP response/iterator.
        resource = upstream_stream
        closer = getattr(resource, "close", None)
        if not callable(closer):
            resource = getattr(upstream_stream, "completion_stream", None)
            closer = getattr(resource, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                logger.debug("Failed upstream stream cleanup failed", exc_info=True)

    @staticmethod
    def _provider_cost_fields(upstream_stream: Any) -> Dict[str, Any]:
        """Recover provider-reported cost fields from the raw litellm stream.

        OpenRouter's usage accounting puts the request's actual charge on the
        final streamed chunk (``usage.cost`` / ``usage.cost_details``), but
        litellm's ``CustomStreamWrapper`` never delivers those fields to its
        consumer: the synthetic final usage chunk it emits for
        ``stream_options.include_usage`` is rebuilt from token counts only
        (``stream_chunk_builder`` -> ``calculate_usage``), and mid-stream
        chunks have their usage stripped. The wrapper does retain every
        pre-strip chunk on ``.chunks`` (the list it feeds to
        ``stream_chunk_builder``), so the cost fields are recovered from
        there after the stream is drained (issue #219).

        Fail-open by design: when the stream is not a litellm wrapper (codex,
        passthrough, tests) or litellm's internals change shape, this returns
        ``{}`` and accounting proceeds without provider cost, exactly as
        before.

        Args:
            upstream_stream: The (possibly prefetch-wrapped) upstream stream.

        Returns:
            Dict with any recovered ``cost`` / ``cost_details`` values, else
            empty.
        """
        raw = getattr(upstream_stream, "raw", upstream_stream)
        chunks = getattr(raw, "chunks", None)
        if not isinstance(chunks, list):
            return {}
        recovered: Dict[str, Any] = {}
        try:
            for chunk in chunks:
                usage = getattr(chunk, "usage", None)
                if usage is None and isinstance(chunk, dict):
                    usage = chunk.get("usage")
                if usage is None:
                    continue
                if hasattr(usage, "model_dump"):
                    usage = usage.model_dump()
                if not isinstance(usage, dict):
                    continue
                for key in ("cost", "cost_details", "is_byok"):
                    value = usage.get(key)
                    if value is not None:
                        recovered[key] = value
            if not recovered:
                # A litellm stream retained chunks but none carried cost fields.
                # Either the upstream did not return usage accounting, or a
                # litellm upgrade changed the retained-chunk shape - log so the
                # invisible-failure mode #219 fixed cannot silently return.
                logger.debug(
                    "Provider cost recovery found no cost fields in %d "
                    "retained stream chunks",
                    len(chunks),
                )
            return recovered
        finally:
            # CustomStreamWrapper keeps every pre-strip chunk on ``.chunks``.
            # After cost fields are copied that list is only RSS.
            try:
                chunks.clear()
            except Exception:  # noqa: BLE001 - chunk list may be immutable
                logger.debug(
                    "Could not release retained litellm stream chunks",
                    exc_info=True,
                )

    def _stream_error(
        self,
        provider: GatewayProvider,
        exc: Exception,
        *,
        ai_model: Optional[GatewayModel] = None,
    ) -> ModelGatewayAPIError:
        """Coerce a mid-stream exception into a gateway error for SSE emission.

        Mid-stream transport failures are remapped to ``upstream_disconnect``
        so SSE clients can distinguish truncation from a clean completion
        (issue #117).
        """
        if isinstance(exc, ModelGatewayAPIError):
            error = exc
        else:
            self._capture_rate_limit_headers(headers_from_exception(exc))
            error = self._normalize_upstream_error(
                provider,
                exc,
                ai_model=ai_model,
                streaming=True,
                request_id=getattr(self, "_gateway_request_id", None),
            )
        if error.error_class in (
            ERROR_CLASS_NETWORK,
            ERROR_CLASS_UPSTREAM_DISCONNECT,
        ):
            # Keep the provider detail so SSE clients / tests can still see
            # the underlying fault (e.g. "connection reset"), while forcing
            # the disconnect taxonomy (#117).
            raw_detail = (
                getattr(exc, "message", None)
                if not isinstance(exc, ModelGatewayAPIError)
                else None
            ) or str(exc)
            # Same scrub/lift as _normalize_upstream_error: never surface raw
            # upstream blobs (which can echo URLs and keys) to SSE clients.
            detail = extract_upstream_error_detail(str(raw_detail)).message
            if error.error_class == ERROR_CLASS_UPSTREAM_DISCONNECT and (
                "disconnected mid-stream" in (error.message or "").lower()
            ):
                message = error.message
            else:
                message = f"Upstream provider disconnected mid-stream: {detail}"
            return ModelGatewayAPIError(
                provider=error.provider,
                status_code=502,
                message=message,
                error_type="upstream_disconnect",
                param=error.param,
                code=ERROR_CLASS_UPSTREAM_DISCONNECT,
                error_class=ERROR_CLASS_UPSTREAM_DISCONNECT,
                retry_after_seconds=error.retry_after_seconds,
                terminal=error.terminal,
                origin=error.origin,
                upstream_provider=error.upstream_provider,
                upstream_status=error.upstream_status,
                request_id=error.request_id,
            )
        return error

    def _openai_stream_error_event(
        self,
        exc: Exception,
        error: ModelGatewayAPIError | None = None,
        *,
        ai_model: Optional[GatewayModel] = None,
    ) -> str:
        """Render a mid-stream failure as an OpenAI-style SSE error event.

        Args:
            exc: The mid-stream exception.
            error: Error already classified by ``_stream_error``; pass it so
                the admin alert in ``_normalize_upstream_error`` fires once
                per failure instead of twice (#210).
            ai_model: Resolved upstream model for attribution when classifying here.
        """
        gateway_error = (
            error
            if error is not None
            else self._stream_error("openai", exc, ai_model=ai_model)
        )
        return self._sse_event(gateway_error.to_payload())

    def _responses_stream_error_event(
        self,
        exc: Exception,
        error: ModelGatewayAPIError | None = None,
        *,
        ai_model: Optional[GatewayModel] = None,
    ) -> str:
        """Render a mid-stream failure as a Responses-API SSE error event.

        Args:
            exc: The mid-stream exception.
            error: Error already classified by ``_stream_error``; pass it so
                the admin alert in ``_normalize_upstream_error`` fires once
                per failure instead of twice (#210).
            ai_model: Resolved upstream model for attribution when classifying here.
        """
        gateway_error = (
            error
            if error is not None
            else self._stream_error("openai", exc, ai_model=ai_model)
        )
        code = gateway_error.code or gateway_error.error_type
        if gateway_error.terminal:
            # A Responses client reads a stream that ends without a terminal
            # response event as a dropped connection and reconnects. A
            # billing or credential refusal must end the turn instead.
            return self._sse_event(
                {
                    "type": "response.failed",
                    "response": {
                        "status": "failed",
                        "error": {
                            "code": code,
                            "message": gateway_error.message,
                            **gateway_error.origin_fields(),
                        },
                    },
                }
            )
        return self._sse_event(
            {
                "type": "error",
                "code": code,
                "message": gateway_error.message,
                "param": gateway_error.param,
                **gateway_error.origin_fields(),
            }
        )

    def _anthropic_stream_error_event(
        self,
        exc: Exception,
        error: ModelGatewayAPIError | None = None,
        *,
        ai_model: Optional[GatewayModel] = None,
    ) -> str:
        """
        Render a mid-stream failure as an Anthropic-style SSE error event.

        Args:
            exc: The mid-stream exception.
            error: Error already classified by ``_stream_error``; pass it so
                the admin alert in ``_normalize_upstream_error`` fires once
                per failure instead of twice.
            ai_model: Resolved upstream model for attribution when classifying here.
        """
        gateway_error = (
            error
            if error is not None
            else self._stream_error("anthropic", exc, ai_model=ai_model)
        )
        return self._anthropic_sse_event("error", gateway_error.to_payload())

    def _capture_tools_meta(self, original_tools: Any) -> None:
        """Stash per-tool cost attribution for the usage row.

        Builds ``self._last_tools_meta``: one entry per tool in the original
        (pre-strip) request, recording the tool name, a token estimate of its
        serialized schema, whether governance stripped it, and a heuristic
        ``source`` label. Read into ``meta_data["tools_meta"]`` at log time.

        Args:
            original_tools: The request ``tools`` value before optimization.
        """
        self._last_tools_meta = None
        if not isinstance(original_tools, list) or not original_tools:
            return
        try:
            stripped_names: set[str] = set()
            if self._last_context_optimization is not None:
                stripped_names = set(self._last_context_optimization.stripped_tools)
            tools_meta: List[Dict[str, Any]] = []
            for definition in original_tools:
                name = tool_definition_name(definition)
                if not name:
                    # Malformed tool (no resolvable name): skip it but keep
                    # going so the rest of the request is still attributed.
                    continue
                try:
                    schema_json = json.dumps(definition, default=str, sort_keys=True)
                except (TypeError, ValueError):
                    schema_json = ""
                tools_meta.append(
                    {
                        "name": name,
                        # Heuristic: the request payload carries only tool
                        # names/schemas, never MCP server identity, so we cannot
                        # reliably distinguish mcp-served from inline tools here.
                        # Default to "payload"; true mcp/payload classification
                        # requires the MCP-serving-layer join (deferred).
                        "source": "payload",
                        "schema_tokens_estimate": estimate_tokens(schema_json),
                        "stripped": name in stripped_names,
                    }
                )
            self._last_tools_meta = tools_meta or None
        except Exception:
            self._last_tools_meta = None
            logger.warning(
                "Failed to compute tools_meta attribution; forwarding without it"
            )

    def _optimize_request_context(
        self,
        *,
        messages: List[Dict[str, Any]],
        payload: Dict[str, Any],
    ) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Apply governance-driven context optimization before the upstream call.

        Strips tools disabled via subject governance and runs the configured
        deterministic transforms (dedupe, noise stripping, tool-result cap)
        on tool messages. Measured savings are stashed for usage logging.

        Args:
            messages: Normalized chat messages for the upstream call.
            payload: Original request payload (read for ``tools``).

        Raises:
            ModelGatewayAPIError: 503 when the tool settings cannot be read.

        Returns:
            Tuple of (messages, payload), replaced with optimized copies only
            when a transform changed something.
        """
        self._last_context_optimization = None
        if not self.auth_context.api_key:
            return messages, payload
        # Turning a tool off is a control: without an answer nothing is sent.
        # The transforms below only save tokens, so they may be skipped.
        try:
            kept_tools, removed_names = self._without_disabled_tools(payload)
        except Exception as exc:
            raise _tool_settings_unavailable("openai", exc) from exc
        stats = ContextOptimizationStats(stripped_tools=removed_names)
        if removed_names:
            payload = {**payload, "tools": kept_tools}
            if not kept_tools:
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
            elif "tool_choice" in payload:
                # Partial strip: if tool_choice names a removed tool it
                # would dangle and the upstream rejects the request with
                # HTTP 400. Fall back to "auto" in that case only.
                sanitized_choice, choice_changed = sanitize_tool_choice(
                    payload["tool_choice"],
                    removed_tool_names=set(removed_names),
                )
                if choice_changed:
                    payload["tool_choice"] = sanitized_choice
        try:
            meta_data = get_cached_account_meta_data(
                self.db, str(self.auth_context.account_id)
            )
            if meta_data is not None:
                subject_context = build_subject_context_from_api_key(
                    self.auth_context.api_key
                )
                if subject_governance_affects_gateway_context(
                    meta_data, subject_context=subject_context, has_tools=False
                ):
                    messages, stats = optimize_messages(
                        messages,
                        resolve_context_optimization_settings(
                            meta_data, subject_context=subject_context
                        ),
                    )
                    stats.stripped_tools = removed_names
        except Exception:
            logger.warning("Context optimization pass failed; messages kept as sent")
        if stats.changed:
            self._last_context_optimization = stats
        return messages, payload

    def _normalize_responses_input_recorded(
        self,
        payload: Dict[str, Any],
        *,
        ai_model: GatewayModel,
        endpoint_kind: str,
    ) -> List[Dict[str, Any]]:
        """Normalize Responses input, auditing a rejection before raising.

        A malformed history is rejected here, before any upstream call, so
        without this the 400 left no ``model_gateway_request`` row and the
        console could not show it (#1113). The diagnostic names the
        offending item but never its content.
        """
        started_at = time.perf_counter()
        try:
            return self._normalize_responses_input(payload, ai_model=ai_model)
        except ModelGatewayAPIError as exc:
            self._record_gateway_request(
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=exc.status_code,
                duration=time.perf_counter() - started_at,
                ai_model=ai_model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind=endpoint_kind,
                error_detail=exc.recorded_message,
                error_class=exc.error_class,
                request_payload=payload,
            )
            raise

    def _normalize_responses_input(
        self, payload: Dict[str, Any], *, ai_model: Optional[GatewayModel] = None
    ) -> List[Dict[str, Any]]:
        messages: List[Dict[str, Any]] = []
        reasoning_bridge = (
            DeepSeekResponsesReasoning.for_model(ai_model, self.auth_context.account_id)
            if ai_model is not None
            else None
        )
        instructions = payload.get("instructions")
        if instructions:
            messages.append({"role": "system", "content": instructions})

        raw_input = payload.get("input")
        if isinstance(raw_input, str):
            messages.append({"role": "user", "content": raw_input})
        elif isinstance(raw_input, list):
            normalized_items = raw_input
            source_indices: Optional[List[int]] = None
            if reasoning_bridge is not None:
                source_indices = [
                    index
                    for index, item in enumerate(raw_input)
                    if not isinstance(item, dict) or item.get("type") != "reasoning"
                ]
                normalized_items = [raw_input[index] for index in source_indices]
            normalized_messages = self._normalize_responses_input_items(
                normalized_items,
                preserve_reasoning=reasoning_bridge is not None,
                source_indices=source_indices,
            )
            if reasoning_bridge is not None:
                normalized_messages = reasoning_bridge.restore(
                    normalized_messages, raw_input
                )
            messages.extend(normalized_messages)

        if not messages:
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message="input must be provided",
            )
        return messages

    def _normalize_responses_input_items(
        self,
        items: List[Any],
        *,
        preserve_reasoning: bool = False,
        source_indices: Optional[List[int]] = None,
    ) -> List[Dict[str, Any]]:
        """Convert Responses API history into valid chat-completions messages.

        Args:
            items: Responses ``input`` items.
            preserve_reasoning: Keep assistant ``reasoning_content``.
            source_indices: Position of each item in the client's original
                ``input`` when the caller filtered it, for diagnostics.
        """
        messages: List[Dict[str, Any]] = []
        staged_tool_calls: List[Dict[str, Any]] = []
        pending_tool_call_ids: set[str] = set()
        # Calls answered in the current tool turn, mapped to the index of
        # their tool message. Codex code-mode ``exec`` cells that yield and
        # later ``notify()`` record more than one output for one call id
        # (#2173); chat-completions allows one tool message per id, so later
        # outputs are appended to that message.
        answered_tool_messages: Dict[str, int] = {}
        # An exec cell may notify after another tool (e.g. wait) has run.
        # Remember the original custom call and fill in its message index
        # when its acknowledgement arrives.
        exec_message_indices: Dict[str, Optional[int]] = {}
        # Tool message index -> its output parts, joined once at the end so N
        # repeats cost O(total bytes) rather than re-copying per output.
        merged_tool_outputs: Dict[int, List[str]] = {}
        # Messages Codex records between a tool call and its result (#1557):
        # held until the pending calls are answered, because chat-completions
        # requires the tool messages to directly follow the assistant
        # ``tool_calls`` message. Relative order among them is preserved.
        deferred_messages: List[Dict[str, Any]] = []

        def tool_response_error(
            index: Optional[int] = None, reason: str = ""
        ) -> ModelGatewayAPIError:
            missing_ids_set = pending_tool_call_ids or {
                str(tool_call.get("id"))
                for tool_call in staged_tool_calls
                if tool_call.get("id")
            }
            missing_ids = ", ".join(sorted(missing_ids_set)) or "(none)"
            # Name the offending item (never its content) so a rejection is
            # diagnosable from the 400 and the audit row alone (#1113).
            if index is None:
                offender = f"end of input: {reason}"
            else:
                source_index = (
                    source_indices[index]
                    if source_indices is not None and index < len(source_indices)
                    else index
                )
                offender = (
                    f"{describe_input_item(items[index], source_index)}: {reason}"
                )
            return ModelGatewayAPIError(
                provider="openai",
                status_code=400,
                message=(
                    "An assistant message with 'tool_calls' must be followed by "
                    "tool messages responding to each 'tool_call_id'. "
                    f"The following tool_call_ids did not have response messages: {missing_ids}. "
                    f"Offending input item: {offender}"
                ),
            )

        def output_reason(call_id: Any) -> str:
            if not call_id:
                return "tool output without a call_id that is not a recognised Codex delivery"
            if pending_tool_call_ids:
                return "call_id does not match a pending tool call"
            return "call_id does not match any earlier tool call awaiting a result"

        def flush_staged_tool_calls() -> None:
            nonlocal staged_tool_calls, pending_tool_call_ids
            if not staged_tool_calls:
                return
            messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": staged_tool_calls,
                }
            )
            pending_tool_call_ids = {tool_call["id"] for tool_call in staged_tool_calls}
            staged_tool_calls = []

        def merge_tool_output(message_index: int, item: Dict[str, Any]) -> None:
            """Append a further output for an answered call (Codex notify)."""
            parts = merged_tool_outputs.setdefault(
                message_index, [messages[message_index]["content"]]
            )
            parts.append(self._content_to_text(item.get("output", "")))

        def release_deferred_messages() -> None:
            nonlocal deferred_messages
            if staged_tool_calls or pending_tool_call_ids or not deferred_messages:
                return
            messages.extend(deferred_messages)
            deferred_messages = []

        def normalize_message(item: Dict[str, Any]) -> List[Dict[str, Any]]:
            normalized = self._normalize_responses_message_item(item)
            if (
                preserve_reasoning
                and item.get("role") == "assistant"
                and "reasoning_content" in item
            ):
                for message in normalized:
                    message["reasoning_content"] = item["reasoning_content"]
            return normalized

        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue

            item_type = item.get("type")
            if item_type == "reasoning":
                # Responses reasoning is opaque protocol state, not a chat
                # message or a tool result. Codex may replay it anywhere in a
                # tool turn. DeepSeek's authenticated bridge restores its own
                # reasoning separately from the original unfiltered input.
                continue
            if item_type in ("function_call", "custom_tool_call"):
                if pending_tool_call_ids:
                    raise tool_response_error(
                        index, "tool call before earlier calls received results"
                    )
                # Codex echoes its freeform calls back as `custom_tool_call`
                # on every subsequent turn. Without this branch, turn 2 of any
                # Codex session 400s here, on our own gateway, before it ever
                # reaches an upstream.
                if item_type == "custom_tool_call":
                    normalized_tool_call = normalize_custom_tool_call_item(item)
                else:
                    normalized_tool_call = self._normalize_responses_tool_call_item(
                        item
                    )
                if normalized_tool_call:
                    staged_tool_calls.append(normalized_tool_call)
                    call_id = normalized_tool_call["id"]
                    if item_type == "custom_tool_call" and item.get("name") == "exec":
                        exec_message_indices[call_id] = None
                    else:
                        exec_message_indices.pop(call_id, None)
                answered_tool_messages.clear()
                continue

            if item_type == "custom_tool_call_output":
                flush_staged_tool_calls()
                call_id = custom_tool_call_output(item)
                message_index = answered_tool_messages.get(call_id) if call_id else None
                if message_index is None and call_id:
                    message_index = exec_message_indices.get(call_id)
                if message_index is not None:
                    merge_tool_output(message_index, item)
                    continue
                if not call_id or call_id not in pending_tool_call_ids:
                    raise tool_response_error(index, output_reason(call_id))
                if call_id in exec_message_indices:
                    exec_message_indices[call_id] = len(messages)
                answered_tool_messages[call_id] = len(messages)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": self._content_to_text(item.get("output", "")),
                    }
                )
                pending_tool_call_ids.discard(call_id)
                release_deferred_messages()
                continue

            if is_unsolicited_crosschat_output(item):
                # Codex cross-chat delivery (#1113): call_id-less context, not
                # a tool result. Contract in preloop.services.codex_crosschat.
                # It must not satisfy (or slip between) a pending tool call.
                if staged_tool_calls or pending_tool_call_ids:
                    flush_staged_tool_calls()
                    raise tool_response_error(
                        index,
                        "Codex delivery between a tool call and its result",
                    )
                messages.append(crosschat_chat_message(item))
                continue

            if item_type == "function_call_output":
                flush_staged_tool_calls()
                call_id = item.get("call_id")
                if call_id and call_id in answered_tool_messages:
                    merge_tool_output(answered_tool_messages[call_id], item)
                    continue
                if not call_id or call_id not in pending_tool_call_ids:
                    raise tool_response_error(index, output_reason(call_id))
                answered_tool_messages[call_id] = len(messages)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": self._content_to_text(item.get("output", "")),
                    }
                )
                pending_tool_call_ids.discard(call_id)
                release_deferred_messages()
                continue

            if staged_tool_calls or pending_tool_call_ids:
                # Codex records developer/user messages between a call and its
                # output when the turn context changes mid-turn (e.g. a
                # PreToolUse hook's additional context, a steer, a model or
                # permissions switch). The Responses API accepts that, so the
                # message is kept and the call stays pending (#1557).
                if item_type == "message" or (item_type is None and "role" in item):
                    deferred_messages.extend(normalize_message(item))
                    continue
                raise tool_response_error(
                    index, "item between a tool call and its result"
                )

            messages.extend(normalize_message(item))

        flush_staged_tool_calls()
        if pending_tool_call_ids:
            raise tool_response_error(reason="tool calls without results")
        for message_index, parts in merged_tool_outputs.items():
            messages[message_index]["content"] = "\n".join(parts)
        return messages

    def _normalize_responses_tool_call_item(
        self, item: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Convert one Responses API function call into chat tool_call format.

        Codex echoes MCP namespace tool calls back in the namespace form (a
        ``namespace`` field plus the SHORT tool name). Upstreams were declared
        the flattened ``mcp__<server>__<tool>`` name and reject unknown
        fields, so the history item is flattened back first.
        """
        item = qualify_namespace_call_history_item(item)
        function_name = item.get("name")
        call_id = item.get("call_id")
        if not function_name or not call_id:
            return None
        return {
            "id": call_id,
            "type": "function",
            "function": {
                "name": function_name,
                "arguments": item.get("arguments") or "",
            },
        }

    def _normalize_responses_message_item(
        self, item: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Convert one non-tool Responses item into chat-completions messages."""
        role = item.get("role", "user")
        content = item.get("content", "")
        return [{"role": role, "content": self._content_to_text(content)}]

    def _normalize_anthropic_messages_input(
        self, payload: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Normalize Anthropic messages input to the internal chat format."""
        raw_messages = payload.get("messages")
        if not isinstance(raw_messages, list) or not raw_messages:
            raise ModelGatewayAPIError(
                provider="anthropic",
                status_code=400,
                message="messages must be a non-empty list",
            )

        messages: List[Dict[str, Any]] = []
        system_prompt = payload.get("system")
        if system_prompt:
            messages.append(
                {"role": "system", "content": self._content_to_text(system_prompt)}
            )

        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = item.get("role", "user")
            content = item.get("content", "")

            if isinstance(content, str):
                messages.append({"role": role, "content": content})
                continue

            if isinstance(content, list):
                text_parts = []
                tool_calls = []
                has_tools = False

                for block in content:
                    if not isinstance(block, dict):
                        continue
                    block_type = block.get("type", "")
                    if block_type in ("text", "input_text", "output_text"):
                        text_val = block.get("text")
                        if isinstance(text_val, str):
                            text_parts.append(text_val)
                    elif block_type == "tool_use":
                        has_tools = True
                        input_val = block.get("input", {})
                        if isinstance(input_val, dict):
                            input_str = json.dumps(input_val)
                        elif isinstance(input_val, str):
                            try:
                                import ast

                                parsed = ast.literal_eval(input_val)
                                if isinstance(parsed, dict):
                                    input_str = json.dumps(parsed)
                                else:
                                    input_str = input_val
                            except Exception:
                                input_str = input_val
                        else:
                            input_str = "{}"

                        tool_calls.append(
                            {
                                "id": block.get("id") or f"call_{int(time.time())}",
                                "type": "function",
                                "function": {
                                    "name": block.get("name", "unknown_tool"),
                                    "arguments": input_str,
                                },
                            }
                        )
                    elif block_type == "tool_result":
                        has_tools = True
                        tool_content = block.get("content", "")
                        tool_content_str = (
                            self._content_to_text(tool_content)
                            if not isinstance(tool_content, str)
                            else tool_content
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": block.get("tool_use_id", "unknown_id"),
                                "name": "tool",
                                "content": tool_content_str,
                            }
                        )

                msg_content = "\n".join(text_parts) if text_parts else ""
                msg: Dict[str, Any] = {"role": role, "content": msg_content}
                if tool_calls:
                    msg["tool_calls"] = tool_calls

                # We append if it's an assistant message, or if it has text/tool_calls, or if it was empty block
                if msg_content or tool_calls or role == "assistant" or not has_tools:
                    messages.append(msg)

        if len(messages) == 0:
            raise ModelGatewayAPIError(
                provider="anthropic",
                status_code=400,
                message="messages must be a non-empty list",
            )
        return messages

    def _capture_rate_limit_headers(self, headers: Any) -> None:
        """Stash the rate-limit snapshot parsed from upstream headers.

        Called at every point where a raw upstream response (or exception
        carrying one) is in hand. Overwrites any earlier snapshot for this
        request so the usage row carries the freshest observation; no-op when
        the headers carry no rate-limit signal. Never raises: telemetry must
        not break request handling.

        Args:
            headers: Any headers-like object, or None.
        """
        self._stash_forwardable_response_headers(headers)
        try:
            snapshot = parse_rate_limit_headers(headers)
        except Exception:  # noqa: BLE001 - telemetry is strictly best-effort
            logger.debug("Failed to parse rate-limit headers", exc_info=True)
            return
        if snapshot is not None and snapshot.has_signal():
            self._last_rate_limit_snapshot = snapshot

    def _record_subscription_quota(
        self,
        ai_model: Any,
        headers: Dict[str, str],
        *,
        observed_at: datetime,
        agent_name: Optional[str],
    ) -> None:
        """Store the quota windows a subscription response reported.

        Args:
            ai_model: Model that served the request.
            headers: Rate-limit headers captured from the upstream response.
            observed_at: When those headers arrived, not when this runs.
            agent_name: Agent or principal that sent the request.
        """
        from preloop.services import subscription_quota

        observation = subscription_quota.parse_quota_headers(headers, now=observed_at)
        if observation is None or not observation.windows:
            return
        try:
            forwarded = self._seat_oauth_token() is not None
            profile = self.auth_context.seat_profile if forwarded else None
            if forwarded and (profile is None or observation.provider != "anthropic"):
                return
            secret_id = (
                None if forwarded else getattr(ai_model, "credentials_secret_id", None)
            )
            if profile is None and secret_id is None:
                return
            reading = subscription_quota.GatewayQuotaReading(
                account_id=self.auth_context.account_id,
                model_id=getattr(ai_model, "id", None),
                user_id=getattr(
                    self.auth_context.gateway_subject, "linked_user_id", None
                )
                if forwarded
                else getattr(self.auth_context.user, "id", None),
                agent_name=agent_name,
                observed_at=observed_at,
                observation=observation,
                profile=profile,
                secret_id=secret_id,
                secret_version=None
                if forwarded
                else getattr(ai_model, "credentials_version", None),
            )
            if self._owns_db_session:
                subscription_quota.submit(self._db_bind.engine, reading)
            else:
                reading.persist(self.db)
        except Exception as exc:
            logger.warning(
                "Could not capture subscription quota: error_type=%s",
                type(exc).__name__,
            )

    def _stash_forwardable_response_headers(self, headers: Any) -> None:
        """Keep upstream response headers Anthropic clients act on.

        ``anthropic-ratelimit-unified-*`` and ``x-should-retry`` drive
        Claude Code's retry and quota display, so the Anthropic router
        relays them to the client. Never raises.
        """
        try:
            items = headers.items() if headers is not None else ()
            forwardable = {
                str(name).lower(): str(value)
                for name, value in items
                if isinstance(name, str)
                and (
                    name.lower().startswith(FORWARDED_RESPONSE_HEADER_PREFIX)
                    or name.lower() in FORWARDED_RESPONSE_HEADERS
                )
            }
        except Exception:  # noqa: BLE001 - header relay is best-effort
            logger.debug("Failed to read forwardable response headers", exc_info=True)
            return
        if forwardable:
            self.upstream_response_headers = forwardable

    @staticmethod
    def _normalize_upstream_error(
        provider: GatewayProvider,
        exc: Exception,
        *,
        ai_model: Optional[GatewayModel] = None,
        streaming: bool = False,
        purpose: _GatewayCallPurpose = "gateway",
        request_id: Optional[str] = None,
    ) -> ModelGatewayAPIError:
        """Map an upstream exception to a classified ModelGatewayAPIError.

        Uses ``classify_upstream_error`` so connection-refused, rate-limit,
        quota-exhausted, overloaded, and auth failures get distinct HTTP
        statuses and ``error_class`` values (#116, #118, #114 gateway half).
        Provider-reported 401/402/403/404 messages name the upstream as their
        source, and every result carries ``origin`` fields (#2288).

        Args:
            provider: The client-facing gateway protocol.
            exc: The upstream (or translation) exception.
            ai_model: The resolved upstream model, for attribution.
            streaming: Whether the failure happened on a streaming call.
            purpose: ``gateway`` for client traffic; other purposes skip
                admin alerting.
            request_id: The gateway request id to expose for correlation.

        Returns:
            The classified, client-facing gateway error.
        """
        if is_gateway_translation_error(exc):
            # Our translation broke before the provider saw a request. Do
            # not page admins about the provider; log with the traceback so
            # the bug is visible, and tell the client it is a gateway fault.
            logger.error(
                "Gateway request translation failed before the upstream call: protocol=%s provider=%s model=%s error=%s",
                provider,
                getattr(ai_model, "provider_name", None),
                getattr(ai_model, "model_identifier", None),
                type(exc).__name__,
            )
            # Same scrub and length cap as every other client-facing
            # message in this function. The raw exception stays in the log
            # above; it must not reach the body, usage row, or audit text.
            surfaced = extract_upstream_error_detail(str(exc)).message
            return ModelGatewayAPIError(
                provider=provider,
                status_code=500,
                message=(
                    "Gateway could not translate this request for the "
                    f"configured model: {surfaced}"
                ),
                code=ERROR_CLASS_GATEWAY_TRANSLATION,
                error_class=ERROR_CLASS_GATEWAY_TRANSLATION,
                terminal=True,
                origin="gateway",
                upstream_provider=getattr(ai_model, "provider_name", None),
                request_id=request_id,
            )
        raw_message = (
            getattr(exc, "message", None)
            or getattr(exc, "detail", None)
            or str(exc)
            or "Gateway upstream error"
        )
        # Lift the upstream provider's own sentence out of litellm's wrapped
        # blob (scrubbed and length-capped) so users see the actionable text,
        # e.g. OpenRouter's "No allowed providers are available for the
        # selected model." rather than a generic gateway failure.
        upstream_detail = extract_upstream_error_detail(str(raw_message))
        surfaced_message = upstream_detail.message
        error_type = getattr(exc, "type", None) or getattr(exc, "error_type", None)
        code = getattr(exc, "code", None)
        # SDK bodies can carry the provider's class even when the wrapper is
        # a generic APIError. Keep that class on the client-facing envelope.
        body = getattr(exc, "body", None)
        body_detail = extract_upstream_error_detail(
            json.dumps(body, default=str)
            if isinstance(body, dict)
            else str(raw_message)
        )
        error_type = body_detail.error_type or upstream_detail.error_type or error_type
        code = body_detail.code or upstream_detail.code or code
        classified = classify_upstream_error(exc)

        # When the upstream did not give us its own HTTP status, a 5xx mapping
        # below is the gateway's inference (not a provider-reported code), so
        # the message is labeled a gateway upstream error instead of passing
        # provider wording through as if it were authoritative.
        status_is_inferred = not getattr(exc, "status_code", None)
        reported_status = getattr(exc, "status_code", None)
        if not isinstance(reported_status, int) or isinstance(reported_status, bool):
            reported_status = None
        provider_label = (
            getattr(ai_model, "provider_name", None) or upstream_detail.provider_name
        )
        # A principal-bound OAuth 401 already carries Preloop's own recovery
        # text (sync the shared login), not the provider's sentence; quoting
        # it as "Provider message" would misattribute it.
        keeps_recovery_text = provider == "anthropic" and (
            getattr(ai_model, "credential_type", None)
            in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
        )

        def _origin_labelled(status: int) -> Optional[str]:
            """The labelled message for a provider-reported 4xx, else None."""
            if status not in ORIGIN_LABELLED_UPSTREAM_STATUSES:
                return None
            if status == 401 and keeps_recovery_text:
                return None
            return upstream_origin_message(provider_label, status, surfaced_message)

        if classified is not None:
            status_code = classified.status_code
            if classified.error_class == ERROR_CLASS_NETWORK:
                message = (
                    "Upstream model provider unavailable. Please retry shortly. "
                    f"({surfaced_message})"
                )
            elif classified.error_class == ERROR_CLASS_UPSTREAM_DISCONNECT:
                message = (
                    f"Upstream provider disconnected mid-stream: {surfaced_message}"
                )
            elif (
                status_code >= 500
                and status_is_inferred
                and classified.error_class
                not in (
                    ERROR_CLASS_UPSTREAM_OVERLOADED,
                    ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED,
                )
            ):
                message = f"Gateway upstream error: {surfaced_message}"
            else:
                message = _origin_labelled(status_code) or surfaced_message

            if classified.error_class == ERROR_CLASS_UPSTREAM_POLICY_REFUSAL:
                if error_type in {
                    "provider_unavailable",
                    "upstream_disconnect",
                    "server_error",
                }:
                    error_type = None
                error_type = error_type or (
                    "invalid_request_error"
                    if provider != "gemini"
                    else "INVALID_ARGUMENT"
                )
                code = code or "content_policy_violation"
            elif classified.error_class == ERROR_CLASS_UPSTREAM_DISCONNECT:
                error_type = error_type or "upstream_disconnect"
                code = code or ERROR_CLASS_UPSTREAM_DISCONNECT
            elif classified.error_class == ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED:
                error_type = error_type or "insufficient_quota"
                code = code or "insufficient_quota"
            elif classified.error_class == ERROR_CLASS_UPSTREAM_OVERLOADED:
                if provider == "anthropic":
                    error_type = error_type or "overloaded_error"
                code = code or ERROR_CLASS_UPSTREAM_OVERLOADED
            elif classified.error_class == ERROR_CLASS_NETWORK:
                code = code or ERROR_CLASS_NETWORK
        else:
            status_code = (
                getattr(exc, "status_code", None) or getattr(exc, "status", None) or 502
            )
            try:
                status_code = int(status_code)
            except (TypeError, ValueError):
                status_code = 502
            if status_code < 400 or status_code > 599:
                status_code = 502
            message = surfaced_message
            if status_code >= 500 and status_is_inferred:
                message = f"Gateway upstream error: {message}"
            elif not status_is_inferred:
                message = _origin_labelled(status_code) or message

        is_disconnect = classified is not None and (
            classified.error_class == ERROR_CLASS_UPSTREAM_DISCONNECT
            or (streaming and classified.error_class == ERROR_CLASS_NETWORK)
        )
        if is_disconnect and classified is not None:
            # Disconnects remain visible to clients and accounting, but an
            # individual transport interruption is not an admin page. Preserve
            # the original class here; _stream_error maps network failures to
            # upstream_disconnect in the client-facing SSE error.
            log_disconnect = logger.warning if purpose == "gateway" else logger.info
            log_message = (
                "Gateway upstream disconnect: protocol=%s provider=%s model=%s "
                "error_class=%s"
                if purpose == "gateway"
                else "Optional session summary upstream disconnect: protocol=%s "
                "provider=%s model=%s error_class=%s"
            )
            log_disconnect(
                log_message,
                provider,
                getattr(ai_model, "provider_name", None),
                getattr(ai_model, "model_identifier", None),
                classified.error_class,
            )
        if status_code >= 500 and not is_disconnect and purpose == "gateway":
            try:
                from preloop.utils.secret_scrubbing import scrub_secrets

                # Local gating bounds broker traffic; background delivery
                # reserves the same notification budget across gateway replicas.
                upstream_status = getattr(exc, "status_code", None)
                if not isinstance(upstream_status, int):
                    upstream_status = None
                incident_key = gateway_alert_key(
                    str(provider),
                    status_code,
                    account_id=str(getattr(ai_model, "account_id", None) or ""),
                    upstream_provider=getattr(ai_model, "provider_name", None) or "",
                    model=getattr(ai_model, "model_identifier", None) or "",
                    model_id=str(getattr(ai_model, "id", None) or ""),
                    error_class=classified.error_class if classified else "",
                    upstream_status=upstream_status,
                )
                outage_key = gateway_outage_key(
                    getattr(ai_model, "provider_name", None) or str(provider),
                    upstream_status=upstream_status,
                    error_class=classified.error_class if classified else "",
                    endpoint=getattr(ai_model, "api_endpoint", None) or "",
                    account_id=str(getattr(ai_model, "account_id", None) or ""),
                    model_id=str(getattr(ai_model, "id", None) or ""),
                )
                notification_key = outage_key or incident_key
                send_alert, suppressed_alerts = reserve_gateway_5xx_alert(
                    str(provider), status_code, incident_key=notification_key
                )
                if send_alert:
                    # The upstream body is foreign text (possibly another
                    # service's multi-line traceback). Show one labelled line
                    # so operators do not read it as a Preloop stack; the
                    # usage/audit row keeps the full detail.
                    upstream_body = summarize_upstream_body_for_alert(str(exc))
                    alert_body = (
                        "The AI Gateway experienced an upstream failure.\n\n"
                        f"Gateway protocol: {provider}\n"
                        f"Upstream provider: {getattr(ai_model, 'provider_name', None) or 'unknown'}\n"
                        f"Upstream model: {getattr(ai_model, 'model_identifier', None) or 'unknown'}\n"
                        f"Status: {status_code}\n"
                        f"Message: {summarize_upstream_body_for_alert(message)}\n"
                        f"Type: {error_type}\nCode: {code}\n"
                        f"Class: {classified.error_class if classified else None}\n\n"
                        "Upstream response body (relayed from the provider, "
                        f"not a Preloop stack trace):\n{upstream_body}"
                    )
                    if outage_key:
                        alert_body = (
                            "This is a representative availability failure. "
                            "Public upstreams share an alert budget across accounts "
                            "and models using the same provider endpoint; private "
                            "endpoints retain configured-model scope.\n\n" + alert_body
                        )
                    if suppressed_alerts:
                        noun = "alert" if suppressed_alerts == 1 else "alerts"
                        alert_body += (
                            f"\n\nSuppressed {suppressed_alerts} similar {noun} "
                            "on this gateway process during its previous quiet window."
                        )
                    enqueue_gateway_5xx_alert(
                        subject=f"[Preloop Alert] AI Gateway HTTP {status_code} Error ({provider})",
                        message=scrub_secrets(alert_body) or "",
                        incident_key=notification_key,
                    )
            except Exception:
                # Admin alert is best-effort; never block error mapping. Logged
                # at debug so a systematically failing notifier (or a broken
                # lazy import above) leaves a breadcrumb instead of vanishing.
                logger.debug(
                    "Admin notification for gateway %s error failed",
                    status_code,
                    exc_info=True,
                )

        if status_code == 429 and error_type == "throttling_error":
            # litellm's own label, not a provider type: render the provider's
            # rate limit type instead (#1447 status contract).
            error_type = None
        return ModelGatewayAPIError(
            provider=provider,
            status_code=status_code,
            message=message,
            full_message=message.replace(
                surfaced_message, upstream_detail.full_message, 1
            ),
            error_type=str(error_type) if error_type is not None else None,
            code=str(code) if code is not None else None,
            error_class=classified.error_class if classified is not None else None,
            retry_after_seconds=(
                classified.retry_after_seconds if classified is not None else None
            ),
            terminal=classified.terminal if classified is not None else False,
            provider_detail=upstream_detail.provider_detail,
            origin="upstream",
            upstream_provider=provider_label,
            upstream_status=reported_status,
            request_id=request_id,
        )

    @staticmethod
    def _to_litellm_model(ai_model: GatewayModel) -> str:
        return to_litellm_model(ai_model)

    def _response_to_dict(self, response: Any) -> Dict[str, Any]:
        self._capture_upstream_identity(response)
        if getattr(self, "_agent_reservation", None) is not None and isinstance(
            response, litellm.ModelResponse
        ):
            self._agent_converted_response = True
        if hasattr(response, "model_dump"):
            result = response.model_dump()
        elif isinstance(response, dict):
            result = response
        else:
            result = dict(response)
        self._capture_upstream_identity(result)
        return result

    @staticmethod
    def _content_to_text(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") in {
                    "input_text",
                    "text",
                    "output_text",
                }:
                    text_value = item.get("text")
                    if isinstance(text_value, str):
                        texts.append(text_value)
            return "\n".join(filter(None, texts))
        return str(content)

    def _extract_assistant_text(self, response_dict: Dict[str, Any]) -> str:
        choices = response_dict.get("choices") or []
        if choices:
            message = choices[0].get("message") or {}
            content = message.get("content", "")
            return self._content_to_text(content)
        return ""

    def _extract_tool_calls(
        self, response_dict: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        choices = response_dict.get("choices") or []
        if not choices:
            return []
        message = choices[0].get("message") or {}
        tool_calls = message.get("tool_calls") or []
        return [tool_call for tool_call in tool_calls if isinstance(tool_call, dict)]

    def _extract_stream_delta_text(self, response_dict: Dict[str, Any]) -> str:
        """Extract text delta from a streamed chunk."""
        choices = response_dict.get("choices") or []
        if not choices:
            return ""
        delta = choices[0].get("delta") or {}
        content = delta.get("content", "")
        return self._content_to_text(content)

    def _extract_stream_tool_call_deltas(
        self, response_dict: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Extract streamed tool call deltas from one chunk."""
        choices = response_dict.get("choices") or []
        if not choices:
            return []
        delta = choices[0].get("delta") or {}
        tool_calls = delta.get("tool_calls") or []
        return [tool_call for tool_call in tool_calls if isinstance(tool_call, dict)]

    def _build_response_output_items(
        self, response_dict: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Build Responses API output items from one chat-completions payload.

        Calls to tools the client sent as freeform Codex ``custom`` tools are
        rendered back in the ``custom_tool_call`` shape before returning: Codex
        aborts the whole run with "invoked with incompatible payload" if it is
        answered with an ordinary ``function_call`` for those tools. This is a
        no-op for every request that did not carry such a tool.
        """
        return restore_namespace_tool_calls(
            restore_custom_tool_calls(
                self._build_response_output_items_raw(response_dict),
                self._codex_freeform_tool_names,
            ),
            self._codex_namespace_tool_aliases,
        )

    def _build_response_output_items_raw(
        self, response_dict: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Build Responses output items without the Codex tool translation."""
        output_items: List[Dict[str, Any]] = []
        assistant_text = self._extract_assistant_text(response_dict)
        if assistant_text:
            output_items.append(
                {
                    "id": response_dict.get("id", f"msg_{int(time.time())}"),
                    "type": "message",
                    "status": "completed",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": assistant_text}],
                }
            )
        for index, tool_call in enumerate(self._extract_tool_calls(response_dict)):
            function_payload = tool_call.get("function") or {}
            call_id = tool_call.get("id") or f"call_{index}"
            output_items.append(
                {
                    "id": f"fc_{call_id}",
                    "type": "function_call",
                    "status": "completed",
                    "call_id": call_id,
                    "name": function_payload.get("name", ""),
                    "arguments": function_payload.get("arguments", ""),
                }
            )
        if output_items:
            return output_items

        # No chat-completions `choices` were present. Some upstreams (notably
        # the Codex ChatGPT-OAuth backend) speak the Responses API natively and
        # return their reply under `output`/`output_text` instead. Pass those
        # `output` items through so clients that read the `output` array (Codex
        # reads `output`, NOT `output_text`) actually see the assistant reply.
        upstream_output = response_dict.get("output")
        if isinstance(upstream_output, list) and upstream_output:
            return upstream_output

        # Last resort: synthesize a single assistant message from `output_text`
        # so the `output` array is never empty when there IS assistant text.
        fallback_text = str(response_dict.get("output_text") or "").strip()
        if fallback_text:
            output_items.append(
                {
                    "id": response_dict.get("id", f"msg_{int(time.time())}"),
                    "type": "message",
                    "status": "completed",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": fallback_text}],
                }
            )
        return output_items

    @staticmethod
    def _response_output_text(output_items: List[Dict[str, Any]]) -> str:
        """Return the concatenated assistant text from response output items."""
        text_parts: List[str] = []
        for item in output_items:
            if item.get("type") != "message":
                continue
            for content in item.get("content") or []:
                if isinstance(content, dict) and content.get("type") == "output_text":
                    text_parts.append(content.get("text", ""))
        return "".join(text_parts)

    def _normalize_openai_tools(self, tools: Any) -> Any:
        """Normalize Responses API tools to chat-completions tool format.

        Runs the Codex compatibility translation first: the Codex CLI emits
        ``custom`` (freeform/lark), ``namespace`` (nested container) and
        host-executed tool entries that every upstream rejects outright, which
        is why every Codex flow used to die on its first model call. See
        :mod:`preloop.services.codex_tool_compat`. Requests without those
        shapes are returned by that step untouched.
        """
        # Capture the namespace alias map BEFORE sanitizing: it needs the
        # original ``namespace`` containers, which sanitization flattens.
        self._codex_namespace_tool_aliases = namespace_tool_aliases(tools)
        tools, freeform_names = sanitize_codex_tools(tools)
        self._codex_freeform_tool_names = freeform_names
        if not isinstance(tools, list):
            return tools
        normalized_tools = []
        for tool in tools:
            if not isinstance(tool, dict):
                normalized_tools.append(tool)
                continue
            tool_type = tool.get("type")
            if tool_type in {
                "web_search",
                "web_search_preview",
                "file_search",
                "code_interpreter",
                "computer_use_preview",
            }:
                # Hosted Responses tools are not supported by the LiteLLM
                # compatibility path used by the gateway today.
                continue
            if tool_type == "custom" and not isinstance(tool.get("custom"), dict):
                custom_payload = {
                    key: value for key, value in tool.items() if key not in {"type"}
                }
                normalized_tools.append(
                    {
                        "type": "custom",
                        "custom": OpenAIGatewayService._normalize_custom_tool_payload(
                            custom_payload
                        ),
                    }
                )
                continue
            if tool_type != "function":
                normalized_tools.append(tool)
                continue
            function_name = tool.get("name")
            if not function_name:
                normalized_tools.append(tool)
                continue
            normalized_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": function_name,
                        "description": tool.get("description"),
                        "parameters": tool.get("parameters") or {"type": "object"},
                    },
                }
            )
        return normalized_tools

    @staticmethod
    def _normalize_anthropic_tools(tools: Any) -> Any:
        """Normalize Anthropic tool declarations to chat-completions format."""
        if not isinstance(tools, list):
            return tools
        normalized_tools = []
        for tool in tools:
            if not isinstance(tool, dict):
                normalized_tools.append(tool)
                continue
            if tool.get("type") == "function" and isinstance(
                tool.get("function"), dict
            ):
                normalized_tools.append(tool)
                continue
            function_name = tool.get("name")
            if not function_name:
                normalized_tools.append(tool)
                continue
            normalized_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": function_name,
                        "description": tool.get("description"),
                        "parameters": tool.get("input_schema") or {"type": "object"},
                    },
                }
            )
        return normalized_tools

    @staticmethod
    def _normalize_custom_tool_payload(
        custom_payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Normalize flat custom tool payloads for LiteLLM/OpenAI compatibility."""
        normalized_payload = dict(custom_payload)
        custom_format = normalized_payload.get("format")
        if isinstance(custom_format, dict) and custom_format.get("type") == "grammar":
            grammar_payload = custom_format.get("grammar")
            if isinstance(grammar_payload, dict):
                normalized_grammar = dict(grammar_payload)
            else:
                normalized_grammar = {}

            if normalized_grammar.get("syntax") is None and custom_format.get("syntax"):
                normalized_grammar["syntax"] = custom_format["syntax"]
            if (
                normalized_grammar.get("definition") is None
                and custom_format.get("definition") is not None
            ):
                normalized_grammar["definition"] = custom_format["definition"]
            if normalized_grammar.get("definition") is None and isinstance(
                grammar_payload, str
            ):
                normalized_grammar["definition"] = grammar_payload

            normalized_payload["format"] = {
                "type": "grammar",
                "grammar": normalized_grammar,
            }
        return normalized_payload

    @staticmethod
    def _normalize_openai_tool_choice(tool_choice: Any) -> Any:
        """Normalize Responses API tool_choice to chat-completions format."""
        if not isinstance(tool_choice, dict) or tool_choice.get("type") != "function":
            return tool_choice
        function_name = tool_choice.get("name")
        if not function_name:
            return tool_choice
        return {
            "type": "function",
            "function": {"name": function_name},
        }

    @staticmethod
    def _extract_finish_reason(response_dict: Dict[str, Any]) -> Optional[str]:
        choices = response_dict.get("choices") or []
        if not choices:
            return None
        return choices[0].get("finish_reason")

    @staticmethod
    def _cache_inclusive_input_tokens(usage: Dict[str, Any]) -> int:
        """Return a usage payload's input total, cache inclusive (#1955).

        Args:
            usage: Client-facing or raw upstream usage payload.

        Returns:
            ``prompt_tokens`` (or ``input_tokens``) plus, for a raw Anthropic
            payload, the cache read and write it leaves out.
        """
        return int(
            usage.get("prompt_tokens") or usage.get("input_tokens") or 0
        ) + anthropic_cache_input_tokens(usage)

    @staticmethod
    def _normalize_usage(
        usage: Optional[Dict[str, Any]],
        *,
        prompt_key: str,
        completion_key: str,
        output_names: tuple[str, ...] = ("completion_tokens",),
    ) -> Dict[str, Any]:
        usage = usage or {}
        prompt_tokens = int(usage.get(prompt_key, usage.get("input_tokens", 0)) or 0)
        # Store input cache inclusive for every provider (#1955): raw
        # Anthropic ``input_tokens`` leaves the cache read and write out.
        prompt_tokens += anthropic_cache_input_tokens(usage)
        completion_tokens = 0
        for key in output_names:
            if usage.get(key) is not None:
                completion_tokens = int(usage.get(key) or 0)
                break
        total_tokens = int(
            usage.get("total_tokens", prompt_tokens + completion_tokens) or 0
        )
        normalized: Dict[str, Any] = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }
        # Preserve the provider cache-token breakdown so cost stays cache-aware
        # when recomputed from stored usage and so the cached split can be shown
        # in the UI. OpenAI nests cached input under
        # ``prompt_tokens_details.cached_tokens``; Anthropic reports
        # ``cache_read_input_tokens`` / ``cache_creation_input_tokens`` at the
        # top level. ``estimate_ai_model_usage_cost`` already reads these.
        # Responses-shaped usage (Codex OAuth) names the same breakdown
        # ``input_tokens_details`` / ``output_tokens_details``; read it when
        # the Chat Completions name is absent so chat clients keep it too.
        for details_key, responses_key in (
            ("prompt_tokens_details", "input_tokens_details"),
            ("completion_tokens_details", "output_tokens_details"),
        ):
            details = usage.get(details_key)
            if not isinstance(details, dict):
                details = usage.get(responses_key)
            if isinstance(details, dict):
                kept = {k: v for k, v in details.items() if v is not None}
                if kept:
                    normalized[details_key] = kept
        for cache_key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
            if usage.get(cache_key) is not None:
                normalized[cache_key] = int(usage.get(cache_key) or 0)
        return normalized

    @staticmethod
    def _usage_warnings(usage: Dict[str, Any]) -> List[str]:
        """Identify inconsistent adapter counters without inventing corrections.

        Reasoning is a subset of completion usage. Do not add it to the
        completion total or clamp reported evidence when the counts conflict.
        """
        reasoning = extract_token_details(usage)["reasoning_tokens"]
        completion = usage.get("completion_tokens", usage.get("output_tokens"))
        if (
            reasoning is not None
            and isinstance(completion, int)
            and not isinstance(completion, bool)
            and completion >= 0
            and reasoning > completion
        ):
            return ["reasoning_tokens_exceed_output_tokens"]
        return []

    @staticmethod
    def _merge_usage_dicts(
        base: Optional[Dict[str, Any]], new: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Merge streaming usage payloads without losing earlier detail.

        Providers may report usage across several chunks (e.g. Anthropic input
        tokens on message_start, output tokens on message_delta). A later
        sparse payload must not clobber earlier richer fields: a key from
        ``new`` wins only when it is non-null and, for numbers, non-zero
        (unless the base value is missing/zero). Nested dicts merge
        recursively.

        Args:
            base: Previously accumulated usage (may be None/empty).
            new: Usage payload from the latest chunk (may be None/empty).

        Returns:
            The merged usage dict (a new dict; inputs are not mutated).
        """
        merged: Dict[str, Any] = dict(base or {})
        for key, value in (new or {}).items():
            if value is None:
                continue
            existing = merged.get(key)
            if isinstance(value, dict):
                merged[key] = OpenAIGatewayService._merge_usage_dicts(
                    existing if isinstance(existing, dict) else {}, value
                )
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                if value != 0 or not existing:
                    merged[key] = value
            else:
                merged[key] = value
        return merged

    @staticmethod
    def _extract_token_details(
        usage_details: Optional[Dict[str, Any]],
    ) -> Dict[str, Optional[int]]:
        """Extract cache/reasoning token counts from a provider usage payload.

        Delegates to :func:`preloop.services.usage_token_details.extract_token_details`,
        which reads the Chat Completions, Responses and Anthropic shapes.

        Args:
            usage_details: Raw provider usage dict, possibly empty.

        Returns:
            Dict with ``cache_read_tokens``, ``cache_creation_tokens``, and
            ``reasoning_tokens`` (None when the provider reported nothing).
        """
        return extract_token_details(usage_details)

    def _estimate_usage_fallback(
        self,
        *,
        ai_model: GatewayModel,
        request_payload: Optional[Dict[str, Any]],
        output_text: Optional[str],
    ) -> Optional[tuple[int, int]]:
        """Estimate token usage locally when the provider reported none.

        Uses litellm's tokenizer over the request messages and accumulated
        output text. Only a fallback: provider-reported usage always wins.

        Args:
            ai_model: The model the request was routed to.
            request_payload: Original request body (messages/input extracted).
            output_text: Accumulated assistant text, if any.

        Returns:
            ``(prompt_tokens, completion_tokens)`` or None when nothing could
            be estimated.
        """
        messages = (request_payload or {}).get("messages")
        if not isinstance(messages, list) or not messages:
            raw_input = (request_payload or {}).get("input")
            if isinstance(raw_input, str) and raw_input:
                messages = [{"role": "user", "content": raw_input}]
            elif isinstance(raw_input, list) and raw_input:
                messages = [
                    item
                    for item in raw_input
                    if isinstance(item, dict) and item.get("role")
                ]
            else:
                messages = None

        candidates = list(_iter_litellm_model_candidates(ai_model)) or [
            ai_model.model_identifier
        ]
        prompt_tokens = 0
        if messages:
            for candidate in candidates:
                try:
                    prompt_tokens = int(
                        litellm.token_counter(model=candidate, messages=messages)
                    )
                    break
                except Exception:  # noqa: BLE001 - tokenizer/model lookup issues
                    continue
            if not prompt_tokens:
                # Last resort: char/4 heuristic over the serialized messages.
                try:
                    serialized = json.dumps(messages, default=str)
                    prompt_tokens = max(len(serialized) // 4, 1)
                except (TypeError, ValueError):
                    prompt_tokens = 0

        completion_tokens = 0
        if output_text:
            for candidate in candidates:
                try:
                    completion_tokens = int(
                        litellm.token_counter(
                            model=candidate,
                            text=output_text,
                            count_response_tokens=True,
                        )
                    )
                    break
                except Exception:  # noqa: BLE001
                    continue
            if not completion_tokens:
                completion_tokens = max(len(output_text) // 4, 1)

        if not prompt_tokens and not completion_tokens:
            return None
        return prompt_tokens, completion_tokens

    def _pricing_override_for_request(
        self, *, ai_model: GatewayModel, model_alias: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        """Resolve account-scoped pricing metadata for a gateway usage row."""
        return resolve_pricing_override(
            self.db,
            account_id=pricing_account_id(self.auth_context.account_id, ai_model),
            ai_model=ai_model,
            requested_alias=model_alias,
        )

    def _defer_stream_record(self, **kwargs: Any) -> None:
        """Stash a stream usage record until the HTTP body is finished.

        Starlette pulls the generator once more after the terminal SSE yield
        and only then sends ``more_body=False``. Recording in that pull holds
        ``[DONE]`` / ``message_stop`` on the wire. The route's
        ``GatewayStreamingResponse`` calls :meth:`flush_deferred_stream_record`
        after that frame.
        """
        self._deferred_stream_record = lambda: self._record_gateway_request(**kwargs)

    def flush_deferred_stream_record(self) -> None:
        """Write a stashed stream usage row. Safe to call more than once."""
        fn = self._deferred_stream_record
        self._deferred_stream_record = None
        try:
            if fn is not None:
                fn()
        finally:
            # The response is over, however it ended.
            self._end_agent_hold()

    def _finish_stream_generator(
        self,
        *,
        recorded: bool,
        **abort_kwargs: Any,
    ) -> None:
        """Generator teardown: abort, or leave a deferred success record.

        A normal return after the terminal yield leaves the stash for
        :meth:`flush_deferred_stream_record`. ``GeneratorExit`` at that yield
        (client closed) must record now, because the ASGI complete hook may
        not run.
        """
        if recorded:
            return
        if self._deferred_stream_record is not None:
            if isinstance(sys.exc_info()[1], GeneratorExit):
                self.flush_deferred_stream_record()
            return
        self._record_stream_abort(**abort_kwargs)

    def _record_stream_abort(
        self,
        *,
        endpoint: str,
        endpoint_kind: str,
        started_at: float,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        usage_details: Optional[Dict[str, Any]],
        budget_result: Optional[BudgetCheckResult],
        accumulated_output_text: Optional[str] = None,
        stream_completed: bool = False,
    ) -> None:
        """Best-effort usage record when a streaming client disconnects.

        Called from a ``finally`` during GeneratorExit, so it must never raise —
        a failure here would replace a clean disconnect with an error.

        If the terminal SSE event already went out (``stream_completed``), the
        stream finished successfully: record status 200 with captured usage.
        499/partial would mark completed spend as client-cancelled. Mid-stream
        disconnects still use 499 and ``usage_source="partial"``.
        """
        if stream_completed:
            try:
                self._record_gateway_request(
                    endpoint=endpoint,
                    method="POST",
                    status_code=200,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=payload.get("model"),
                    response_payload=None,
                    upstream_response={"usage": usage_details}
                    if isinstance(usage_details, dict)
                    else None,
                    endpoint_kind=endpoint_kind,
                    budget_result=budget_result,
                    request_payload=payload,
                    accumulated_output_text=accumulated_output_text,
                )
            except (
                Exception
            ) as exc:  # pragma: no cover - defensive; never break teardown
                self._rollback_activity_recording(
                    exc,
                    context="gateway usage recording after completed stream disconnect",
                )
            return

        has_partial_usage = isinstance(usage_details, dict) and any(
            usage_details.get(key)
            for key in (
                "prompt_tokens",
                "completion_tokens",
                "input_tokens",
                "output_tokens",
                "total_tokens",
            )
        )
        try:
            self._record_gateway_request(
                endpoint=endpoint,
                method="POST",
                status_code=499,
                duration=time.perf_counter() - started_at,
                ai_model=ai_model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response={"usage": usage_details}
                if isinstance(usage_details, dict)
                else None,
                endpoint_kind=endpoint_kind,
                budget_result=budget_result,
                error_detail="client disconnected before stream completion",
                error_class=ERROR_CLASS_CLIENT_CANCELLED,
                request_payload=payload,
                usage_source="partial" if has_partial_usage else None,
                accumulated_output_text=accumulated_output_text,
            )
        except Exception as exc:  # pragma: no cover - defensive; never break teardown
            # Catching alone is not enough: a failed flush poisons the session
            # for anything that runs after this teardown. Roll back too.
            self._rollback_activity_recording(
                exc, context="gateway usage recording after client disconnect"
            )

    def _observe_stream(
        self,
        stream: Iterator[str],
        *,
        endpoint: str,
        endpoint_kind: str,
        started_at: float,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        budget_result: Optional[BudgetCheckResult],
        closes: Sequence[Any] = (),
    ) -> Iterator[str]:
        """Wrap an SSE stream so an unconsumed one still records usage.

        The upstream provider is already generating by the time a streaming
        response is handed to the ASGI layer, so a stream that is torn down
        before its first chunk is a real, billable request that would
        otherwise leave no trace (see
        :mod:`preloop.services.model_gateway_stream_observer`). In production
        this is what a proxy read-timeout in front of the gateway looks like.

        Args:
            stream: The SSE iterator to wrap.
            endpoint: Client-facing endpoint path for the usage row.
            endpoint_kind: Gateway endpoint kind for the usage row.
            started_at: ``time.perf_counter()`` taken when the request began.
            ai_model: Model the request resolved to.
            payload: Client request payload, used for token estimation.
            budget_result: Budget decision recorded alongside the row.
            closes: Extra resources to close on teardown (an upstream HTTP
                response, a nested gateway stream) whose cleanup normally
                lives in the wrapped generator's ``finally``.

        Returns:
            An iterator yielding the same items as ``stream``.
        """

        def _on_abandoned() -> None:
            self._record_stream_abandoned(
                endpoint=endpoint,
                endpoint_kind=endpoint_kind,
                started_at=started_at,
                ai_model=ai_model,
                payload=payload,
                budget_result=budget_result,
            )

        def guarded_stream() -> Iterator[str]:
            emitted = False
            policy_failed = False
            try:
                for event in stream:
                    emitted = True
                    yield event
            except ModelGatewayAPIError as exc:
                # The fresh response gate runs before the provider event
                # generator starts. Its failure therefore has no inner
                # accounting/cleanup owner, even though HTTP headers are sent.
                if emitted or exc.code != "content_policy_unavailable":
                    raise
                policy_failed = True
                for resource in closes:
                    self._close_failed_upstream_stream(resource)
                self._defer_stream_record(
                    endpoint=endpoint,
                    method="POST",
                    status_code=503,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=payload.get("model"),
                    response_payload=None,
                    upstream_response=None,
                    endpoint_kind=endpoint_kind,
                    budget_result=budget_result,
                    error_detail=exc.recorded_message,
                    error_class="content_policy_unavailable",
                    request_payload=payload,
                )
                if endpoint == "/anthropic/v1/messages":
                    yield self._anthropic_stream_error_event(exc, exc)
                elif endpoint == "/openai/v1/responses":
                    yield self._responses_stream_error_event(exc, exc)
                    yield self._sse_done()
                else:
                    yield self._openai_stream_error_event(exc, exc)
                    yield self._sse_done()
            finally:
                if policy_failed and isinstance(sys.exc_info()[1], GeneratorExit):
                    self.flush_deferred_stream_record()
                close = getattr(stream, "close", None)
                if close is not None:
                    close()

        return ObservedGatewayStream(
            guarded_stream(), on_abandoned=_on_abandoned, closes=(stream, *closes)
        )

    def _record_stream_abandoned(
        self,
        *,
        endpoint: str,
        endpoint_kind: str,
        started_at: float,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        budget_result: Optional[BudgetCheckResult],
    ) -> None:
        """Record a streaming request whose response was never consumed.

        Status 499 ("client closed request") matches the mid-stream disconnect
        record; ``error_class`` is ``stream_abandoned`` so this is
        distinguishable from a client that cancelled a stream it was actively
        reading. Nothing was streamed, so there are no provider usage numbers:
        the shared record path falls back to a local estimate over the request
        payload, which keeps the request visible without inventing output
        tokens.

        Never raises — it runs during response teardown.
        """
        try:
            # HTTP callbacks retain scalar models. Internal callers may hand back
            # detached rows after their own cleanup; recover using their transaction.
            if not self._owns_db_session:
                ai_model = self._reattach_for_recording(ai_model)
            logger.warning(
                "Gateway stream abandoned before first chunk: "
                "endpoint=%s provider=%s model=%s",
                endpoint,
                getattr(ai_model, "provider_name", None),
                payload.get("model"),
            )
            self._record_gateway_request(
                endpoint=endpoint,
                method="POST",
                status_code=499,
                duration=time.perf_counter() - started_at,
                ai_model=ai_model,
                requested_model=payload.get("model"),
                response_payload=None,
                upstream_response=None,
                endpoint_kind=endpoint_kind,
                budget_result=budget_result,
                error_detail=(
                    "client was gone before the stream produced its first "
                    "chunk (upstream request had already been sent)"
                ),
                error_class=ERROR_CLASS_STREAM_ABANDONED,
                request_payload=payload,
            )
        except Exception as exc:  # pragma: no cover - defensive; never break teardown
            self._rollback_activity_recording(
                exc, context="gateway usage recording after stream abandonment"
            )

    def _rollback_activity_recording(
        self, exc: Exception, *, context: str, skipped: bool = True
    ) -> None:
        """Rollback the current bookkeeping unit after a failed write.

        HTTP accounting owns this short unit independently of request cleanup;
        internal callers deliberately retain their existing transaction. A
        failed activity write must not poison later bookkeeping or the response.

        Args:
            exc: The failure being recovered from.
            context: Short description included in the log line.
            skipped: When False, roll back without logging a dropped row. Pool
                timeouts retry; only the attempt that gives up is a skip.
        """
        try:
            self.db.rollback()
        except Exception:  # pragma: no cover - rollback of a dead connection
            logger.warning("Failed to roll back the session after %s failed", context)
        if not skipped:
            return
        logger.warning(
            "Skipped %s after %s; returning the upstream response unchanged",
            context,
            type(exc).__name__,
        )

    def _record_gateway_request(
        self,
        *,
        endpoint: str,
        method: str,
        status_code: int,
        duration: float,
        ai_model: GatewayModel,
        requested_model: Optional[str],
        response_payload: Optional[Dict[str, Any]],
        upstream_response: Optional[Dict[str, Any]],
        endpoint_kind: str,
        budget_result: Optional[BudgetCheckResult] = None,
        error_detail: Optional[str] = None,
        error_class: Optional[str] = None,
        request_payload: Optional[Dict[str, Any]] = None,
        usage_source: Optional[str] = None,
        accumulated_output_text: Optional[str] = None,
        internal_purpose: Optional[str] = None,
    ) -> None:
        """Persist one usage fact for a gateway request, never fatally.

        HTTP bookkeeping owns a fresh short Session on its current worker.
        Internal callers retain their transaction. A failure here (a rejected
        JSONB value or constraint violation) must not turn upstream success
        into a customer-visible 502. Every caller, streaming
        and non-streaming alike, gets that protection by going through this
        wrapper rather than each site wrapping itself and one being forgotten.

        A pool ``TimeoutError`` is retried until the peer that holds the slot
        releases it. Dropping the row there records a successful response as
        if it never happened. The wait is bounded so a stuck pool still
        returns the upstream response.
        """
        if self._carried_notes and internal_purpose is None:
            self._settle_operator_notes(status_code)
        deadline = time.monotonic() + _GATEWAY_USAGE_RECORD_POOL_WAIT_SECONDS
        attempts = 0
        usage_before = getattr(self, "last_usage_id", None)
        while True:
            attempts += 1
            try:
                # Account using the request's scalar identity/configuration. A
                # fresh worker Session cannot race request dependency teardown.
                if self._owns_db_session:
                    self.release_db_for_wait()
                else:
                    ai_model = self._reattach_for_recording(ai_model)
                    self.auth_context = replace(
                        self.auth_context,
                        user=self._reattach_for_recording(self.auth_context.user),
                        api_key=self._reattach_for_recording(self.auth_context.api_key),
                    )
                self._record_gateway_request_inner(
                    endpoint=endpoint,
                    method=method,
                    status_code=status_code,
                    duration=duration,
                    ai_model=ai_model,
                    requested_model=requested_model,
                    response_payload=response_payload,
                    upstream_response=upstream_response,
                    endpoint_kind=endpoint_kind,
                    budget_result=budget_result,
                    error_detail=error_detail,
                    error_class=error_class,
                    request_payload=request_payload,
                    usage_source=usage_source,
                    accumulated_output_text=accumulated_output_text,
                    internal_purpose=internal_purpose,
                )
                return
            except SQLAlchemyTimeoutError as exc:
                persisted = getattr(self, "last_usage_id", None) != usage_before
                give_up = (
                    persisted
                    or attempts >= _GATEWAY_USAGE_RECORD_MAX_ATTEMPTS
                    or time.monotonic() >= deadline
                )
                # The row is already committed. Retrying the insert would
                # double-bill; later bookkeeping can stop.
                self._rollback_activity_recording(
                    exc,
                    context="gateway usage recording",
                    skipped=give_up and not persisted,
                )
                if persisted:
                    logger.warning(
                        "Gateway usage %s was saved; bookkeeping stopped "
                        "after TimeoutError",
                        self.last_usage_id,
                    )
                if give_up:
                    return
                logger.debug("Retrying gateway usage recording after TimeoutError")
            except Exception as exc:
                self._rollback_activity_recording(
                    exc, context="gateway usage recording"
                )
                return
            finally:
                if self._owns_db_session:
                    try:
                        self.release_db_for_wait(ai_model)
                    except Exception as exc:
                        self._rollback_activity_recording(
                            exc, context="gateway accounting cleanup"
                        )
                        self._close_owned_db()

    def _reattach_for_recording(self, instance: Any) -> Any:
        """Recover an internal caller's detached identity using its transaction."""
        state = inspect(instance, raiseerr=False) if instance is not None else None
        if state is None or not state.detached or state.identity is None:
            return instance
        for model_type, crud in (
            (models.AIModel, crud_ai_model),
            (models.User, crud_user),
            (models.ApiKey, crud_api_key),
        ):
            if isinstance(instance, model_type):
                return crud.get(self.db, id=state.identity[0]) or instance
        return instance

    def _model_for_credentials(self, instance: GatewayModel) -> models.AIModel:
        """Resolve the current credential row inside its preparing worker.

        Refresh and its serialized OAuth lock keep their existing semantics.
        No credential-bearing ORM object escapes this preparation phase.
        """
        state = inspect(instance, raiseerr=False)
        if isinstance(instance, GatewayModelSnapshot) or (
            self._owns_db_session and state is not None and state.identity is not None
        ):
            model = crud_ai_model.get(self.db, id=instance.id)
            if model is None or model.account_id != instance.account_id:
                raise ModelGatewayAPIError(
                    provider="openai",
                    status_code=404,
                    message="Requested model not found",
                )
            return model
        # Internal callers deliberately keep their own transaction/model graph.
        return instance

    def _record_credential_health(
        self,
        ai_model: GatewayModel,
        *,
        status_code: int,
        error_class: Optional[str],
        error_detail: Optional[str],
    ) -> None:
        """Keep the provider's verdict on the model's API key, never fatally.

        An upstream 401 on an API-key credential is stored on the credential
        secret so the model reads as failing until the provider accepts the
        key again or it is replaced. Bookkeeping only: a failure here must
        not change the response the client already got.

        Only the HTTP gateway path, which owns a short bookkeeping session,
        records it. Internal callers keep their own transaction, and a row
        lock or rollback from here must not reach into it.
        """
        if not self._owns_db_session or self._seat_oauth_token() is not None:
            return
        try:
            record_gateway_credential_outcome(
                self.db,
                ai_model=ai_model,
                status_code=status_code,
                error_class=error_class,
                error_detail=error_detail,
                credential_type=self._last_upstream_credential_type,
                hosted=model_billing_is_hosted(ai_model),
                renewed_locally=getattr(self, "_claude_copied_expiry_ms", None)
                is not None,
            )
        except Exception as exc:  # noqa: BLE001 - never break recording
            self._rollback_activity_recording(
                exc, context="model credential health recording"
            )

    def _record_first_call_failure(
        self, status_code: int, error_class: Optional[str], *, recorded: bool = True
    ) -> None:
        """Note when the account's first model call failed, never fatally.

        A client that hung up (499) did not see a failure. Only the HTTP path,
        which owns a short bookkeeping session, records it.

        Args:
            status_code: HTTP status the agent received.
            error_class: The gateway's class for the failure.
            recorded: The call has a usage row (``last_usage_id``). A call for
                an unknown model has none.
        """
        if status_code < 400 or status_code == 499 or not self._owns_db_session:
            return
        usage_id = getattr(self, "last_usage_id", None) if recorded else None
        try:
            crud_account_milestone.record_first_call_failed(
                self.db,
                account_id=self.auth_context.account_id,
                status_code=status_code,
                error_class=error_class,
                usage_id=uuid.UUID(str(usage_id)) if usage_id else None,
            )
        except Exception as exc:  # noqa: BLE001 - never break recording
            self._rollback_activity_recording(
                exc, context="first call failure recording"
            )

    def _record_gateway_request_inner(
        self,
        *,
        endpoint: str,
        method: str,
        status_code: int,
        duration: float,
        ai_model: GatewayModel,
        requested_model: Optional[str],
        response_payload: Optional[Dict[str, Any]],
        upstream_response: Optional[Dict[str, Any]],
        endpoint_kind: str,
        budget_result: Optional[BudgetCheckResult] = None,
        error_detail: Optional[str] = None,
        error_class: Optional[str] = None,
        request_payload: Optional[Dict[str, Any]] = None,
        usage_source: Optional[str] = None,
        accumulated_output_text: Optional[str] = None,
        internal_purpose: Optional[str] = None,
    ) -> None:
        """Persist one usage fact for a gateway request.

        ``internal_purpose`` marks a call Preloop made on the account's behalf
        (for example the session summary). The row is priced, attributed and
        counted like any other gateway call, so it shows in spend and counts
        against budgets, but it is tagged with the purpose and skips the
        session activity, search and event side effects of agent traffic.
        """
        if getattr(self, "_withhold_request_payload", False):
            # A classifier flagged this request's text (or could not judge
            # it) and the request was denied or held: keep the text out of
            # the search documents written below (#2760 AC7).
            request_payload = None
        masker = getattr(self, "_execution_credential_masker", None)
        if masker is not None:
            error_detail = masker.mask(error_detail)
            request_payload = masker.mask(request_payload)
            response_payload = masker.mask(response_payload)
            upstream_response = masker.mask(upstream_response)
            accumulated_output_text = masker.mask(accumulated_output_text)
        if error_detail and (seat_token := self._seat_oauth_token()):
            error_detail = scrub_secrets(error_detail.replace(seat_token, "[REDACTED]"))
        if _is_openrouter_upstream(ai_model):
            self._capture_upstream_identity(upstream_response or {})
        if error_class is None and status_code >= 400:
            error_class = classify_recorded_error(status_code, error_detail)
        runtime = resolve_ai_model_runtime(ai_model)
        usage = response_payload.get("usage") if response_payload else {}
        usage_details = (
            upstream_response.get("usage")
            if upstream_response and isinstance(upstream_response.get("usage"), dict)
            else usage
            if isinstance(usage, dict)
            else {}
        )
        usage_details = stored_usage(usage_details)
        if cache_mode := getattr(self, "_last_alibaba_cache_mode", None):
            # Trusted routing metadata for tariff selection only. Copy the
            # provider usage so this annotation never enters the client stream.
            usage_details = {**usage_details, "_preloop_cache_mode": cache_mode}
        if not isinstance(usage, dict):
            usage = {}
        # Prefer the client-facing usage payload, but fall back to the raw
        # upstream usage so records without a response body (e.g. client
        # disconnects) still carry the tokens captured before the abort.
        # Input is stored cache inclusive for every provider (#1955). A raw
        # Anthropic payload reports ``input_tokens`` without the cache read
        # and write, so those are added back from the same payload; the raw
        # figures stay in ``meta_data.usage_details`` for audit.
        prompt_tokens = self._cache_inclusive_input_tokens(
            usage
        ) or self._cache_inclusive_input_tokens(usage_details)
        completion_tokens = (
            usage.get("completion_tokens")
            or usage.get("output_tokens")
            or usage_details.get("completion_tokens")
            or usage_details.get("output_tokens")
            or 0
        )
        reported_totals = [
            value
            for value in (usage.get("total_tokens"), usage_details.get("total_tokens"))
            if value is not None
        ]
        total_tokens = next((value for value in reported_totals if value), None)
        # The stored total is never below input plus output. A provider total
        # that is smaller, an explicit 0 included (it leaves the cached input
        # out, or a counter was mapped wrongly), is kept in
        # ``meta_data.usage_details`` and flagged, so the disagreement stays
        # visible instead of reaching billing. A missing total is not flagged.
        total_below_components = bool(reported_totals) and int(total_tokens or 0) < int(
            prompt_tokens or 0
        ) + int(completion_tokens or 0)
        if prompt_tokens or completion_tokens:
            total_tokens = consistent_total_tokens(
                prompt_tokens, completion_tokens, total_tokens
            )
        token_details = self._extract_token_details(usage_details)
        usage_estimated = False
        if (
            not prompt_tokens
            and not completion_tokens
            and (status_code in (200, 499) or accumulated_output_text)
        ):
            fallback = self._estimate_usage_fallback(
                ai_model=ai_model,
                request_payload=request_payload,
                output_text=accumulated_output_text,
            )
            if fallback:
                prompt_tokens, completion_tokens = fallback
                total_tokens = prompt_tokens + completion_tokens
                usage_source = "estimated"
                usage_estimated = True
        if usage_source is None and (prompt_tokens or completion_tokens):
            usage_source = "provider"

        runtime_context = (
            (self.auth_context.api_key.context_data or {})
            if self.auth_context.api_key
            else {}
        )
        runtime_principal = (
            runtime_context.get("runtime_principal")
            or self.trusted_usage_principal
            or {}
        )
        runtime_session_id = self._resolve_runtime_session()

        input_estimate = getattr(self, "_context_input_estimate", None)
        if input_estimate is None:
            input_estimate = context_truncation.estimate_request_input(
                request_payload or {}
            )
        truncation_signal = getattr(self, "_context_preflight_signal", None)
        if (
            prompt_tokens
            and ai_model.id is not None
            and input_estimate >= context_truncation.MIN_INPUT_ESTIMATE
            and not usage_estimated
            and usage_source != "estimated"
        ):
            previous_input = crud_api_usage.get_previous_gateway_input(
                self.db,
                account_id=str(self.auth_context.account_id),
                ai_model_id=str(ai_model.id),
                runtime_session_id=runtime_session_id,
                execution_id=runtime_context.get("flow_execution_id"),
            )
            truncation_signal = context_truncation.detect_truncation(
                estimated=input_estimate,
                reported=int(prompt_tokens),
                previous=previous_input,
            )

        model_alias = runtime.model_gateway_model_alias or requested_model
        request_fingerprint = self._gateway_request_fingerprint(
            endpoint_kind=endpoint_kind,
            model_alias=model_alias,
            request_payload=request_payload,
        )
        attempt_summary = crud_api_usage.get_gateway_attempt_summary(
            self.db,
            account_id=str(self.auth_context.account_id),
            runtime_session_id=runtime_session_id,
            request_fingerprint=request_fingerprint,
        )
        previous_attempt_count = int(attempt_summary.get("count") or 0)
        gateway_attempt = previous_attempt_count + 1
        is_retry = previous_attempt_count > 0
        retry_of_api_usage_id = (
            attempt_summary.get("first_api_usage_id") if is_retry else None
        )
        pricing_override = self._pricing_override_for_request(
            ai_model=ai_model,
            model_alias=model_alias,
        )
        # Estimate the request's start from the measured duration so crossing
        # a tariff boundary during a stream does not select completion-time rates.
        pricing_observed_at = datetime.now(timezone.utc) - timedelta(
            seconds=max(duration, 0.0)
        )
        cost_estimate = estimate_ai_model_usage_cost_detailed(
            ai_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens or 0,
            usage_details=usage_details,
            pricing_override=pricing_override,
            observed_at=pricing_observed_at,
        )
        estimated_cost = cost_estimate.cost
        cost_source = cost_estimate.source
        # Consume (and clear) the rate-limit snapshot captured while the raw
        # upstream response was in hand; clearing prevents a stale observation
        # from leaking onto a later request served by this instance (#136).
        rate_limit_snapshot = self._last_rate_limit_snapshot
        self._last_rate_limit_snapshot = None
        # Same consume-and-clear discipline for the upstream retry count.
        upstream_retries = self._last_upstream_retry_count
        if self._fallback and not internal_purpose:
            upstream_retries += self._fallback.retries
        self._last_upstream_retry_count = 0
        rate_limit_meta: Optional[Dict[str, Any]] = (
            rate_limit_snapshot.to_meta() if rate_limit_snapshot else None
        )
        if rate_limit_meta and rate_limit_snapshot and self._fallback:
            rate_limit_meta["observed_at"] = rate_limit_snapshot.observed_at.isoformat()
        rate_limit_retry_after_ms = (
            rate_limit_snapshot.retry_after_ms if rate_limit_snapshot else None
        )
        if status_code == 429:
            subtype, subtype_source = classify_rate_limit_subtype(
                status_code, error_detail
            )
            if subtype is not None:
                rate_limit_meta = dict(rate_limit_meta or {})
                rate_limit_meta["subtype"] = subtype
                rate_limit_meta["subtype_source"] = subtype_source
        api_equivalent_cost: Optional[float] = None
        if self._last_upstream_credential_type == "oauth" and not pricing_override:
            # Subscription-covered upstream (Claude Code Max / ChatGPT OAuth):
            # the call has no marginal API charge. Record $0 spend but keep
            # the API-equivalent value so analytics can show what the
            # subscription absorbed. An explicit price override still wins
            # (e.g. operators amortizing a subscription across usage).
            api_equivalent_cost = estimated_cost
            estimated_cost = 0.0
            cost_source = "subscription"
        # A subscription-OAuth row can reach a flow-execution credential only
        # through the owner opt-in, so tag those rows for "used by your flows".
        subscription_use = (
            OWNER_FLOW_SUBSCRIPTION_USE
            if bool(getattr(ai_model, "is_principal_bound_oauth", False))
            and runtime_context.get("flow_execution_id")
            and self._is_flow_execution_credential()
            else None
        )
        from preloop.services.analytics_detail_policy import (
            should_degrade_gateway_analytics,
        )

        ingest_degraded = not model_billing_is_hosted(ai_model) and (
            should_degrade_gateway_analytics(str(self.auth_context.account_id))
        )
        audit_error_type = (
            self._audit_error_type(status_code, error_detail, error_class)
            if status_code >= 400
            else None
        )
        audit_outcome = (
            "success"
            if status_code < 400
            else self._audit_outcome(status_code, error_detail)
        )
        strict_review = (
            review_privacy.strict_context(self.auth_context) is not None
            or runtime_context.get("builtin_agent") is True
        )
        private_request = self.private_review_pin is not None
        suppress_content = strict_review or private_request
        if suppress_content:
            # Provider diagnostics can echo request text. Keep the error class
            # and status for attribution without copying diagnostics to audit.
            error_detail = None
        gateway_subject = getattr(self.auth_context, "gateway_subject", None)
        refusal = getattr(self, "_model_denial", None)
        model_denial = (
            {"denial_reason": refusal.reason, "denying_scope": refusal.scope_type}
            if refusal is not None and status_code == 403
            else {}
        )
        fallback_meta = (
            self._fallback.record(self, status_code == 200)
            if self._fallback and not internal_purpose
            else {}
        )
        usage_row = crud_api_usage.log_gateway_request(
            self.db,
            endpoint=endpoint,
            method=method,
            status_code=status_code,
            duration=duration,
            # A managed-agent principal has no human membership id.
            user_id=(
                str(self.auth_context.user.id)
                if self.auth_context.user.id is not None
                else None
            ),
            account_id=str(self.auth_context.account_id),
            api_key_id=(
                str(self.auth_context.api_key.id) if self.auth_context.api_key else None
            ),
            # Known from authentication: spares a lookup for the user budget.
            api_key_user_id=getattr(self.auth_context.api_key, "user_id", None),
            auth_subject_type=(
                "api_key"
                if self.auth_context.api_key
                else "oauth_mcp_token"
                if self.auth_context.oauth_access_token
                else "user_token"
            ),
            ai_model_id=str(ai_model.id) if ai_model.id is not None else None,
            flow_id=runtime_context.get("flow_id"),
            flow_execution_id=runtime_context.get("flow_execution_id"),
            runtime_session_id=runtime_session_id,
            managed_agent_id=self._resolve_managed_agent_id(),
            model_alias=model_alias,
            provider_name=ai_model.provider_name,
            upstream_request_id=(
                self._last_upstream_generation_id
                if _is_openrouter_upstream(ai_model)
                and self._last_upstream_generation_id
                else upstream_response.get("id")
                if upstream_response
                else None
            ),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cache_read_tokens=token_details["cache_read_tokens"],
            cache_creation_tokens=token_details["cache_creation_tokens"],
            reasoning_tokens=token_details["reasoning_tokens"],
            estimated_cost=estimated_cost,
            cost_source=cost_source,
            usage_source=usage_source,
            is_retry=is_retry,
            error_class=error_class,
            runtime_principal_type=runtime_principal.get("type"),
            runtime_principal_id=runtime_principal.get("id"),
            runtime_principal_name=runtime_principal.get("name"),
            rate_limit_retry_after_ms=rate_limit_retry_after_ms,
            meta_data={
                **fallback_meta,
                "funding": "platform"
                if model_billing_is_hosted(ai_model)
                else "account",
                # Subscription (OAuth) traffic is neither the platform
                # allowance nor a customer API key; it uses the same name as
                # its cost_source.
                "billing_path": "subscription"
                if cost_source == "subscription"
                else "allowance"
                if model_billing_is_hosted(ai_model)
                else "your_key",
                "billing_model_id": str(ai_model.id)
                if ai_model.id is not None
                else None,
                "billing_model_name": ai_model.name,
                "request_id": getattr(self, "_live_request_id", None),
                "endpoint_kind": endpoint_kind,
                "requested_model": requested_model,
                "gateway_provider": runtime.model_gateway_provider,
                "error_detail": error_detail,
                "error_class": error_class,
                **(
                    {"budget_denied": True}
                    if suppress_content and audit_outcome == "budget_denied"
                    else {}
                ),
                "budget": self._budget_meta_data(budget_result),
                **model_denial,
                "finish_reason": self._extract_finish_reason(upstream_response or {})
                if upstream_response
                else None,
                "usage_details": usage_facts(usage_details) or None,
                "input_token_estimate": input_estimate,
                context_truncation.CONTEXT_TRUNCATED_SUSPECTED: truncation_signal,
                "upstream_parameters": dict(self._last_upstream_parameters) or None,
                "upstream_provider": (self._last_upstream_provider)
                if _is_openrouter_upstream(ai_model)
                else None,
                "first_response_at": self._first_model_response_at,
                "runner_timings": getattr(self, "_runner_timings", None),
                "usage_warnings": (
                    self._usage_warnings(usage_details)
                    + (
                        [context_truncation.CONTEXT_TRUNCATED_SUSPECTED]
                        if truncation_signal
                        else []
                    )
                    + (
                        ["total_tokens_below_components"]
                        if total_below_components
                        else []
                    )
                )
                or None,
                "pricing_snapshot": {
                    **cost_estimate.pricing_snapshot,
                    "timestamp_basis": "request_start_estimated_from_duration",
                }
                if cost_estimate.pricing_snapshot
                else None,
                "pricing_override_id": pricing_override.get("id")
                if pricing_override
                else None,
                "request_fingerprint": request_fingerprint,
                "gateway_attempt": gateway_attempt,
                "is_retry": is_retry,
                "retry_of_api_usage_id": retry_of_api_usage_id,
                # Same id the `model_gateway_request_started` event carried, so
                # a live surface can pair the start with THIS completion even
                # while other requests overlap.
                "gateway_request_id": self._gateway_request_id,
                **(
                    {"transport_attempts": self._strict_dispatches.count}
                    if strict_review and self._strict_dispatches is not None
                    else {"transport_attempts": self._private_dispatches}
                    if private_request
                    else {}
                ),
                # Retries the GATEWAY made inside this one request after a
                # transient upstream failure. Distinct from gateway_attempt /
                # is_retry, which describe the CLIENT resending a request.
                "upstream_retries": upstream_retries,
                "usage_estimated": usage_estimated or None,
                "api_equivalent_cost": api_equivalent_cost,
                "subscription_use": subscription_use,
                "context_optimization": (
                    self._last_context_optimization.to_meta()
                    if self._last_context_optimization
                    else None
                ),
                "tools_meta": None
                if ingest_degraded or suppress_content
                else self._last_tools_meta,
                "ingest_degraded": ingest_degraded,
                "upstream_credential_type": self._last_upstream_credential_type,
                "rate_limit": rate_limit_meta,
                "purpose": internal_purpose
                or self.trusted_usage_purpose
                or _client_usage_purpose(request_payload),
                **(self.gateway_attribution or {}),
                # Codex upstream transport (#1454): "http" or "ws", and on ws
                # whether the frame was "incremental" or a "full" resend.
                **(getattr(self, "_codex_transport_meta", None) or {}),
                "route_snapshot": {
                    "host": route_host(ai_model),
                    "credential_ref": credential_reference(
                        getattr(ai_model, "credentials_secret_id", None)
                    ),
                    "managed": getattr(ai_model, "account_id", None) is None,
                    "strict": strict_review,
                    **({"private_review": True} if private_request else {}),
                },
            },
            gateway_subject_id=(
                gateway_subject.id if gateway_subject is not None else None
            ),
            gateway_subject_user_id=(
                gateway_subject.linked_user_id if gateway_subject is not None else None
            ),
            internal=internal_purpose is not None,
        )
        # Identity does not lazy-load. A refresh that lost the pool expires
        # the row, and reading usage_row.id would check out another connection
        # and hide the fact that the insert already committed.
        usage_state = inspect(usage_row, raiseerr=False)
        usage_identity = usage_state.identity if usage_state is not None else None
        self.last_usage_id = (
            str(usage_identity[0]) if usage_identity is not None else str(usage_row.id)
        )
        observed_at = usage_row.timestamp
        if getattr(self, "_agent_reservation", None) is not None:
            self._end_agent_hold(
                measured=self._confirmed_agent_cost(
                    upstream_response or {},
                    endpoint_kind=endpoint_kind,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens or 0,
                )
                if status_code == 200 and usage_source == "provider"
                else None
            )

        if rate_limit_snapshot is not None and (
            self._last_upstream_credential_type == "oauth"
        ):
            self._record_subscription_quota(
                ai_model,
                rate_limit_snapshot.raw,
                observed_at=rate_limit_snapshot.observed_at,
                agent_name=runtime_principal.get("name"),
            )

        if truncation_signal and runtime_context.get("flow_execution_id"):
            context_truncation.record_execution_truncation(
                self.db,
                execution_id=runtime_context["flow_execution_id"],
                signal=truncation_signal,
            )

        self._record_credential_health(
            ai_model,
            status_code=status_code,
            error_class=error_class,
            error_detail=error_detail,
        )
        if internal_purpose is None:
            self._record_first_call_failure(status_code, error_class)

        late_execution_id = runtime_context.get("flow_execution_id")
        if late_execution_id:
            # A call recorded after the run finished must move the stored
            # rollup too, or /cost/by-issue lags the execution page (#1275).
            try:
                from preloop.services.execution_metrics import (
                    sync_finished_execution_cost_rollup,
                )

                sync_finished_execution_cost_rollup(
                    self.db,
                    late_execution_id,
                    account_id=self.auth_context.account_id,
                )
            except Exception:
                logger.warning(
                    "Could not refresh cost rollup for execution %s", late_execution_id
                )
                self.db.rollback()

        if cost_source == "unpriced" and (prompt_tokens or completion_tokens):
            usage_accounting_requested = (
                _is_openrouter_upstream(ai_model)
                and _openrouter_usage_accounting_enabled()
            )
            should_notify = should_notify_unpriced_model(
                usage_accounting_requested=usage_accounting_requested,
                usage_details=usage_details,
                completion_tokens=int(completion_tokens or 0),
                ai_model=ai_model,
            )
            recovery_scheduled = False
            refresh_status = "not_scheduled_or_throttled"
            try:
                recovery_scheduled = schedule_price_lookup(
                    ai_model_id=ai_model.id,
                    api_usage_id=str(usage_row.id),
                    notify_after_lookup=should_notify,
                )
            except Exception:  # noqa: BLE001 - never break recording
                refresh_status = "scheduling_failed"
                logger.debug("Scheduling live price lookup failed", exc_info=True)
            # Recovery rechecks the persisted cost before alerting. A queued
            # refresh is not yet evidence that catalog repair has failed.
            if should_notify and not recovery_scheduled:
                try:
                    notify_unpriced_model(
                        self.db,
                        account_id=str(self.auth_context.account_id),
                        model_alias=model_alias,
                        provider_name=ai_model.provider_name,
                        total_tokens=int(total_tokens or 0),
                        ai_model=ai_model,
                        usage_details=usage_details,
                        prompt_tokens=int(prompt_tokens or 0),
                        refresh_status=refresh_status,
                    )
                except Exception:  # noqa: BLE001 - never break recording
                    logger.debug("Unpriced-model admin alert failed", exc_info=True)

        log_model_gateway_request(
            self.db,
            account_id=self.auth_context.account_id,
            user_id=self.auth_context.user.id,
            api_usage_id=str(usage_row.id),
            endpoint=endpoint,
            endpoint_kind=endpoint_kind,
            status_code=status_code,
            outcome=audit_outcome,
            requested_model=requested_model,
            model_alias=runtime.model_gateway_model_alias or requested_model,
            provider_name=ai_model.provider_name,
            gateway_provider=runtime.model_gateway_provider,
            auth_subject_type=(
                AUTH_METHOD_CLAUDE_SEAT
                if self._seat_oauth_token() is not None
                else usage_row.auth_subject_type
            ),
            runtime_session_id=(
                str(usage_row.runtime_session_id)
                if usage_row.runtime_session_id
                else None
            ),
            runtime_principal_type=usage_row.runtime_principal_type,
            runtime_principal_id=usage_row.runtime_principal_id,
            runtime_principal_name=usage_row.runtime_principal_name,
            api_key_id=(
                str(self.auth_context.api_key.id) if self.auth_context.api_key else None
            ),
            api_key_name=self.auth_context.api_key.name
            if self.auth_context.api_key
            else None,
            flow_id=str(usage_row.flow_id) if usage_row.flow_id else None,
            flow_execution_id=(
                str(usage_row.flow_execution_id)
                if usage_row.flow_execution_id
                else None
            ),
            upstream_request_id=usage_row.upstream_request_id,
            request_fingerprint=request_fingerprint,
            gateway_attempt=gateway_attempt,
            is_retry=is_retry,
            retry_of_api_usage_id=retry_of_api_usage_id,
            error_detail=error_detail,
            error_type=audit_error_type,
            budget=self._budget_meta_data(budget_result),
            model_denial=model_denial or None,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            estimated_cost=float(usage_row.estimated_cost or 0.0),
            gateway_subject=(
                {
                    "id": str(gateway_subject.id),
                    "email": gateway_subject.email,
                    "external_subject": gateway_subject.external_subject,
                    "api_key_id": str(gateway_subject.api_key_id),
                }
                if gateway_subject is not None
                else None
            ),
        )
        try:
            from preloop.services.otel_export import emit_gateway_usage

            emit_gateway_usage(usage_row)
        except Exception:
            logger.debug("OTLP gateway export failed", exc_info=True)
        if internal_purpose is not None:
            # Not agent traffic: no activity event, search document, session
            # touch or summary refresh (which would recurse into itself).
            return
        try:
            ModelGatewayEventEmitter(self.db).emit_for_usage(
                usage=usage_row,
                suppress_previews=suppress_content,
                request_payload=None
                if ingest_degraded or private_request
                else request_payload,
                response_payload=None
                if ingest_degraded or private_request
                else response_payload,
            )
        except Exception as exc:
            # Bookkeeping must never turn a successful model call into a 502.
            # A failed flush leaves the shared session in a pending-rollback
            # state, so roll it back explicitly: catching the exception alone
            # would let the poisoned session break every later query on this
            # request. Log the exception TYPE only; the payload that triggered
            # this can contain customer content.
            self._rollback_activity_recording(exc, context="gateway activity event")
        if not ingest_degraded and not suppress_content:
            try:
                # Build the bounded document here, write it elsewhere. Building
                # reads the payloads once and keeps none of them, so the bodies
                # of a large response stop being referenced by indexing as soon
                # as this returns; the database write happens on the queue's own
                # worker with its own session (issue #670).
                index_document = GatewayUsageSearchService().build_index_document(
                    usage=usage_row,
                    request_payload=request_payload,
                    response_payload=response_payload,
                )
                if index_document is not None:
                    get_gateway_usage_index_queue().submit(index_document)
            except Exception:
                logger.error(
                    "Automatic gateway interaction indexing failed for usage %s",
                    usage_row.id,
                )
            # Session search corpus. Separate from the gateway document above: it
            # is chunked, session scoped and has its own kill switch. The write is
            # inline on this request's session (commit=True) on purpose: the
            # chunks share a transaction boundary with the usage row that was
            # just recorded, and a queue worker would need a second session plus
            # a copy of the already-derived text. That is the opposite of the
            # gateway document path (#670/#686), which builds here and writes on
            # a worker so indexing costs the request nothing but a submit. The
            # writer swallows its own failures, so there is nothing to catch
            # here.
            index_gateway_interaction(
                self.db,
                usage=usage_row,
                request_payload=request_payload,
                response_payload=response_payload,
                commit=True,
            )
        try:
            runtime_session = None
            if usage_row.runtime_session_id:
                runtime_session = crud_runtime_session.touch_activity(
                    self.db,
                    account_id=self.auth_context.account_id,
                    runtime_session_id=usage_row.runtime_session_id,
                    observed_at=observed_at,
                    min_update_interval=_RUNTIME_SESSION_ACTIVITY_TOUCH_MIN_INTERVAL,
                    commit=True,
                )
                if runtime_session is not None:
                    if (
                        not ingest_degraded
                        and not suppress_content
                        and self._seat_oauth_token() is None
                    ):
                        self._maybe_refresh_runtime_session_summary(
                            runtime_session=runtime_session,
                            usage=usage_row,
                            request_payload=request_payload,
                            response_payload=response_payload,
                            observed_at=observed_at,
                        )
                    self._emit_runtime_session_updated(
                        runtime_session,
                        observed_at=observed_at,
                        flow_id=usage_row.flow_id,
                        flow_execution_id=usage_row.flow_execution_id,
                    )

            managed_agent = None
            if usage_row.runtime_principal_type and usage_row.runtime_principal_id:
                managed_agent = crud_managed_agent.touch_last_seen_for_principal(
                    self.db,
                    account_id=self.auth_context.account_id,
                    session_source_type=usage_row.runtime_principal_type,
                    session_source_id=usage_row.runtime_principal_id,
                    runtime_session_id=usage_row.runtime_session_id,
                    observed_at=observed_at,
                    commit=True,
                )
                if managed_agent is not None:
                    emit_account_event(
                        build_account_event(
                            account_id=str(self.auth_context.account_id),
                            topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
                            event_type="managed_agent_updated",
                            payload={
                                "agent_id": str(managed_agent.id),
                                "runtime_session_id": str(
                                    managed_agent.runtime_session_id
                                )
                                if managed_agent.runtime_session_id
                                else None,
                                "display_name": managed_agent.display_name,
                                "session_source_type": managed_agent.session_source_type,
                                "session_source_id": managed_agent.session_source_id,
                                "session_reference": managed_agent.session_reference,
                                "last_seen_at": managed_agent.last_seen_at.isoformat(),
                            },
                            runtime_session_id=str(usage_row.runtime_session_id)
                            if usage_row.runtime_session_id
                            else None,
                            execution_id=str(usage_row.flow_execution_id)
                            if usage_row.flow_execution_id
                            else None,
                            flow_id=str(usage_row.flow_id)
                            if usage_row.flow_id
                            else None,
                        )
                    )
        except SQLAlchemyError:
            self.db.rollback()
            logger.warning(
                "Skipping gateway activity touch after usage %s was recorded",
                usage_row.id,
            )

    def _maybe_refresh_runtime_session_summary(
        self,
        *,
        runtime_session: Any,
        usage: Any,
        request_payload: Optional[Dict[str, Any]],
        response_payload: Optional[Dict[str, Any]],
        observed_at: datetime,
    ) -> None:
        """Queue an optional summary at successful call counts 1, 10, 20, ...

        This runs while the agent's own call is recorded, before a
        non-streaming response is returned. It only decides and queues; the
        summary model is called by a worker of ``session_summary_queue``.

        Persisted usage counts bound failed/empty initial summaries across
        service instances as well as successful refreshes. Concurrent records
        may observe the same boundary; this is cadence, not an in-flight lock.
        """
        # Decide before reading anything about the session or the account.
        context = getattr(
            getattr(self.auth_context, "api_key", None), "context_data", None
        )
        if (
            self.private_review_pin is not None
            or review_privacy.strict_context(self.auth_context) is not None
            or (
                isinstance(context, dict)
                and context.get("disable_session_summaries") is True
            )
        ):
            return
        status_code = getattr(usage, "status_code", None)
        if not isinstance(status_code, int) or not 200 <= status_code < 300:
            return
        request_count = crud_api_usage.count_successful_gateway_calls_for_session(
            self.db,
            account_id=self.auth_context.account_id,
            runtime_session_id=runtime_session.id,
        )
        if not isinstance(request_count, int) or request_count < 1:
            return
        if (
            request_count != 1
            and request_count % _RUNTIME_SESSION_SUMMARY_REFRESH_EVERY_REQUESTS != 0
        ):
            return
        try:
            if not crud_session_summary_setting.is_enabled(
                self.db, account_id=self.auth_context.account_id
            ):
                return
        except SQLAlchemyError:
            # A replica can serve before the migration of its release ran.
            self.db.rollback()
            logger.warning("Session summary setting could not be read; skipping")
            return
        # The excerpts are trimmed here, so the queue never holds a body.
        get_session_summary_queue().submit(
            _RuntimeSessionSummaryJob(
                bind=self._db_bind if self._owns_db_session else self.db.get_bind(),
                auth_context=self.auth_context.snapshot(),
                upstream_backend=self.upstream_backend,
                budget_enforcer=self.budget_enforcer,
                gateway_attribution=dict(self.gateway_attribution or {}),
                runtime_session_id=runtime_session.id,
                flow_id=getattr(usage, "flow_id", None),
                flow_execution_id=getattr(usage, "flow_execution_id", None),
                latest_request=self._compact_gateway_payload(request_payload),
                latest_response=self._compact_gateway_payload(response_payload),
                observed_at=observed_at,
            )
        )

    def _run_runtime_session_summary(self, job: "_RuntimeSessionSummaryJob") -> None:
        """Make one summary attempt on a worker and count how it ended.

        Args:
            job: What the request that made the summary due left behind.
        """
        account_id = self.auth_context.account_id
        setting = crud_session_summary_setting.get_for_account(
            self.db, account_id=account_id
        )
        if setting is not None and not setting.enabled:
            # Switched off while the job waited.
            return
        if not self._runtime_session_summary_columns_available():
            return
        summary_state = self._runtime_session_summary_state(job.runtime_session_id)
        if summary_state is None:
            return
        started_at = datetime.now(timezone.utc)
        summary_model = crud_session_summary_setting.resolve_model(
            self.db, account_id=account_id, setting=setting
        ).model
        model_name = summary_model.name if summary_model is not None else None
        summary: Optional[str] = None
        reason: Optional[str] = None
        try:
            if summary_model is None:
                raise summary_job.SummaryUnavailableError(
                    summary_job.REASON_NO_DEFAULT_MODEL
                )
            summary = self._generate_runtime_session_summary(
                summary_model=GatewayModelSnapshot.from_model(summary_model)
                if self._owns_db_session
                else summary_model,
                existing_summary=summary_state.get("summary"),
                latest_request=job.latest_request,
                latest_response=job.latest_response,
                recent_interactions=crud_runtime_session_activity.list_recent_model_gateway_call_payloads_for_session(
                    self.db,
                    account_id=account_id,
                    runtime_session_id=job.runtime_session_id,
                    limit=_RUNTIME_SESSION_SUMMARY_REFRESH_EVERY_REQUESTS,
                ),
                runtime_session_id=job.runtime_session_id,
            )
        except Exception as exc:
            reason = summary_job.failure_reason_for(exc)
            logger.info(
                "Optional runtime session summary refresh failed: session_id=%s reason=%s",
                job.runtime_session_id,
                reason,
            )
        updated = self._record_runtime_session_summary_outcome(
            job.runtime_session_id,
            summary=summary,
            failure_reason=reason,
            observed_at=job.observed_at,
        )
        self._count_runtime_session_summary_outcome(
            reason, model_name=model_name, started_at=started_at
        )
        if summary is not None and updated is not None:
            # The event of the agent's own call was sent before this text
            # existed. Tell open consoles to read the session again.
            self._emit_runtime_session_updated(
                updated,
                observed_at=job.observed_at,
                flow_id=job.flow_id,
                flow_execution_id=job.flow_execution_id,
            )

    def _count_runtime_session_summary_outcome(
        self, reason: Optional[str], *, model_name: Optional[str], started_at: datetime
    ) -> None:
        """Count one attempt for the account; repeated failures turn it off.

        Args:
            reason: Failure code, or None when a summary was written.
            model_name: Model that was asked, if there was one.
            started_at: When the attempt began.
        """
        account_id = self.auth_context.account_id
        try:
            if reason is None:
                crud_session_summary_setting.record_success(
                    self.db, account_id=account_id
                )
            elif crud_session_summary_setting.record_failure(
                self.db,
                account_id=account_id,
                reason=reason,
                model_name=model_name,
                threshold=settings.session_summary_failure_threshold,
                started_at=started_at,
            ):
                logger.warning(
                    "Session summaries switched off after repeated failures: "
                    "account=%s reason=%s",
                    account_id,
                    reason,
                )
        except Exception:  # noqa: BLE001 - optional work never fails
            self.db.rollback()
            logger.warning(
                "Session summary outcome not counted for account %s", account_id
            )

    def _emit_runtime_session_updated(
        self,
        runtime_session: Any,
        *,
        observed_at: datetime,
        flow_id: Any,
        flow_execution_id: Any,
    ) -> None:
        """Tell open consoles that a runtime session changed."""
        emit_account_event(
            build_account_event(
                account_id=str(self.auth_context.account_id),
                topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
                event_type="runtime_session_updated",
                payload={
                    "runtime_session_id": str(runtime_session.id),
                    "session_source_type": runtime_session.session_source_type,
                    "session_source_id": runtime_session.session_source_id,
                    "session_reference": runtime_session.session_reference,
                    "runtime_principal_type": runtime_session.runtime_principal_type,
                    "runtime_principal_id": runtime_session.runtime_principal_id,
                    "runtime_principal_name": runtime_session.runtime_principal_name,
                    "last_activity_at": runtime_session.last_activity_at.isoformat()
                    if runtime_session.last_activity_at
                    else None,
                    "last_request_at": observed_at.isoformat(),
                    "ended_at": runtime_session.ended_at.isoformat()
                    if runtime_session.ended_at
                    else None,
                },
                runtime_session_id=str(runtime_session.id),
                execution_id=str(flow_execution_id) if flow_execution_id else None,
                flow_id=str(flow_id) if flow_id else None,
            )
        )

    def _record_runtime_session_summary_outcome(
        self,
        runtime_session_id: Any,
        *,
        summary: Optional[str],
        failure_reason: Optional[str],
        observed_at: datetime,
    ) -> Optional[Any]:
        """Persist a summary or its failure reason without failing.

        Args:
            runtime_session_id: Session the attempt was for.
            summary: Generated text, or ``None`` when the attempt failed.
            failure_reason: Reason stored when ``summary`` is ``None``.
            observed_at: Time of the triggering gateway call.

        Returns:
            The updated session, or None when it was not stored.
        """
        try:
            return crud_runtime_session.record_summary_outcome(
                self.db,
                account_id=self.auth_context.account_id,
                runtime_session_id=runtime_session_id,
                summary=summary,
                failure_reason=failure_reason,
                observed_at=observed_at,
                max_chars=summary_job.SUMMARY_STORED_CHAR_CAP,
            )
        except Exception:  # noqa: BLE001 - optional work never fails the call
            self.db.rollback()
            logger.warning(
                "Runtime session summary outcome not stored for session %s",
                runtime_session_id,
            )
            return None

    def _runtime_session_summary_state(
        self, runtime_session_id: Any
    ) -> Optional[Dict[str, Any]]:
        """Fetch persisted summary state without requiring mapped columns."""
        try:
            row = (
                self.db.execute(
                    text(
                        "SELECT summary, summary_updated_at "
                        "FROM runtime_session WHERE id = :runtime_session_id"
                    ),
                    {"runtime_session_id": runtime_session_id},
                )
                .mappings()
                .first()
            )
        except Exception:
            return None
        return dict(row) if row is not None else None

    def _runtime_session_summary_columns_available(self) -> bool:
        """Return whether the runtime session summary migration has been applied."""
        try:
            return has_runtime_session_summary_columns(self.db)
        except Exception:
            return False

    def _generate_runtime_session_summary(
        self,
        *,
        summary_model: GatewayModel,
        existing_summary: Optional[str],
        latest_request: Optional[Dict[str, Any]],
        latest_response: Optional[Dict[str, Any]],
        recent_interactions: Optional[list[dict[str, Any]]] = None,
        runtime_session_id: Optional[Any] = None,
    ) -> Optional[str]:
        """Ask the account's summary model for a compact session summary.

        The call is admitted and recorded like client traffic: the account's
        budgets and plan are checked first, and every attempt (refused,
        failed or successful) writes one usage row tagged
        ``purpose=session_summary`` on the session it summarizes.

        Args:
            summary_model: Model the account chose, or its default model.
            existing_summary: Current stored summary, refined by the model.
            latest_request: Trimmed excerpt of the triggering request.
            latest_response: Trimmed excerpt of the triggering response.
            recent_interactions: Recent stored gateway call payloads.
            runtime_session_id: Session the usage row is attributed to.

        Returns:
            The summary text.

        Raises:
            SummaryUnavailableError: The plan or a budget refused the call, or
                the model returned no usable text.
            ModelGatewayAPIError: The upstream call failed.
        """
        context = {
            "existing_summary": existing_summary,
            "latest_request": latest_request,
            "latest_response": latest_response,
            "recent_interactions": [
                self._compact_gateway_event_payload(payload)
                for payload in (recent_interactions or [])
            ],
        }
        # Auxiliary work must not replace the primary request's retry count,
        # rate-limit snapshot, credential/context metadata or client identity.
        summary_gateway = OpenAIGatewayService(
            self.db,
            self.auth_context,
            upstream_backend=self.upstream_backend,
            budget_enforcer=self.budget_enforcer,
            skip_runtime_session_resolution=True,
            owns_db_session=self._owns_db_session,
        )
        # Same caller attribution (gateway source, IdP subject) as the request
        # that triggered the summary, so its usage row is attributed alike.
        # Per-request ids stay with the client's row: client telemetry finds
        # its gateway row by ``client_request_id``.
        summary_gateway.gateway_attribution = (
            {
                key: value
                for key, value in self.gateway_attribution.items()
                if key not in _PER_REQUEST_ATTRIBUTION_KEYS
            }
            if self.gateway_attribution
            else None
        )
        # Attribute the usage row to the summarized session without resolving
        # (and possibly creating) one from the credential.
        summary_gateway._resolved_runtime_session_attempted = True
        summary_gateway._resolved_runtime_session_id = (
            str(runtime_session_id) if runtime_session_id is not None else None
        )
        if self._owns_db_session:
            summary_model = GatewayModelSnapshot.from_model(summary_model)
            # The child works on its own Sessions; holding the primary's
            # connection meanwhile would need two per request.
            self.release_db_for_wait()
        response = summary_gateway.complete_internal(
            summary_model,
            messages=[
                {"role": "system", "content": summary_job.SUMMARY_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": summary_job.bounded_context_json(context),
                },
            ],
            payload={
                "temperature": 0.1,
                "max_tokens": summary_job.SUMMARY_OUTPUT_TOKEN_BUDGET,
            },
            usage_purpose=summary_job.USAGE_PURPOSE,
            usage_endpoint=summary_job.USAGE_ENDPOINT,
            call_purpose="runtime_session_summary",
            timeout_seconds=settings.session_summary_timeout_seconds,
        )
        return summary_job.summary_text_from_response(response)

    def complete_internal(
        self,
        model: GatewayModel,
        *,
        messages: list[dict[str, Any]],
        payload: Dict[str, Any],
        usage_purpose: str,
        usage_endpoint: str,
        call_purpose: str,
        timeout_seconds: float,
    ) -> Any:
        """Make one of Preloop's own model calls, admitted and metered.

        The account's budgets and plan are checked first, and every attempt
        (refused, failed or successful) writes one usage row with the purpose.
        The prompt and the answer are never stored or indexed. The service
        must be the caller's own: its accounting state is reset here.

        Args:
            model: Model to ask.
            messages: Chat messages.
            payload: Other request parameters, such as ``max_tokens``.
            usage_purpose: One of ``GATEWAY_USAGE_PURPOSES``.
            usage_endpoint: Endpoint name on the usage row.
            call_purpose: Name of the call in retry log lines.
            timeout_seconds: Longest wait for the answer, retries included.

        Returns:
            The chat completion response.

        Raises:
            SummaryUnavailableError: The plan or a budget refused the call.
            ModelGatewayAPIError: The upstream call failed.
        """
        self._begin_request_accounting()
        self._call_deadline = time.monotonic() + timeout_seconds
        provider: GatewayProvider = (
            "anthropic"
            if (model.provider_name or "").strip().lower() == "anthropic"
            else "openai"
        )
        started_at = time.perf_counter()
        requested_model = resolve_ai_model_runtime(model).model_gateway_model_alias

        def _record(
            status_code: int,
            *,
            response_dict: Optional[Dict[str, Any]] = None,
            budget_result: Optional[BudgetCheckResult] = None,
            error: Optional[ModelGatewayAPIError] = None,
        ) -> None:
            # The prompt is internal: only the counted shape is recorded, so
            # its text never lands in the session's search corpus.
            self._record_gateway_request(
                endpoint=usage_endpoint,
                method="POST",
                status_code=status_code,
                duration=time.perf_counter() - started_at,
                ai_model=model,
                requested_model=requested_model,
                response_payload=None,
                upstream_response=response_dict,
                endpoint_kind="chat_completions",
                budget_result=budget_result,
                error_detail=error.recorded_message if error is not None else None,
                error_class=error.error_class if error is not None else None,
                request_payload={"messages": messages, **payload},
                internal_purpose=usage_purpose,
            )

        try:
            try:
                budget_result = self._check_budget(
                    model,
                    {**payload, "messages": messages},
                    gateway_provider=provider,
                    internal_purpose=usage_purpose,
                )
            except ModelGatewayAPIError as exc:
                # The plan or an extension enforcer refused the call. Record
                # the refusal once; the next attempt waits for its own turn.
                _record(exc.status_code, error=exc)
                raise summary_job.SummaryUnavailableError(
                    summary_job.refusal_reason(exc.status_code, budget=False)
                ) from exc
            if budget_result and budget_result.hard_limit_exceeded:
                detail = self._budget_denial_detail(budget_result)
                denial = self._preflight_denial_error(budget_result, provider, detail)
                _record(denial.status_code, budget_result=budget_result, error=denial)
                raise summary_job.SummaryUnavailableError(
                    summary_job.refusal_reason(denial.status_code, budget=True)
                )
            # No connection is held across provider I/O.
            self.release_db_for_wait()
            try:
                response = self._call_litellm(
                    model,
                    messages=messages,
                    payload=payload,
                    provider=provider,
                    purpose=call_purpose,
                )
            except ModelGatewayAPIError as exc:
                _record(exc.status_code, budget_result=budget_result, error=exc)
                raise
            try:
                response_dict: Optional[Dict[str, Any]] = self._response_to_dict(
                    response
                )
            except Exception:  # noqa: BLE001 - a row without usage still counts
                response_dict = None
            _record(200, response_dict=response_dict, budget_result=budget_result)
        finally:
            self._close_owned_db()
        return response

    @classmethod
    def _compact_gateway_event_payload(cls, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Trim persisted gateway metadata down to the content useful for titles."""
        preview = payload.get("conversation_preview")
        messages = []
        if isinstance(preview, dict) and isinstance(preview.get("messages"), list):
            for message in preview["messages"][-4:]:
                if not isinstance(message, dict):
                    continue
                text_value = message.get("text")
                messages.append(
                    {
                        "role": message.get("role") or message.get("source"),
                        "text": str(text_value)[:1200]
                        if text_value is not None
                        else None,
                    }
                )
        return {
            "model": payload.get("model_alias") or payload.get("requested_model"),
            "provider": payload.get("provider_name") or payload.get("gateway_provider"),
            "outcome": payload.get("outcome"),
            "messages": messages,
        }

    @staticmethod
    def _compact_gateway_payload(payload: Optional[Dict[str, Any]]) -> Any:
        if not isinstance(payload, dict):
            return None
        compact: Dict[str, Any] = {}
        for key in ("model", "messages", "input", "output", "output_text"):
            value = payload.get(key)
            if value is None:
                continue
            text = json.dumps(value, ensure_ascii=False, default=str)
            compact[key] = text[:3000]
        return compact

    @staticmethod
    def _gateway_request_fingerprint(
        *,
        endpoint_kind: str,
        model_alias: Optional[str],
        request_payload: Optional[Dict[str, Any]],
    ) -> str:
        """Hash stable request content for retry grouping without storing raw text."""
        payload = dict(request_payload or {})
        payload.pop("stream", None)
        serialized = json.dumps(
            {
                "endpoint_kind": endpoint_kind,
                "model_alias": model_alias,
                "request": payload,
            },
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _reject_if_gateway_halted(
        self,
        *,
        endpoint: str,
        endpoint_kind: str,
        ai_model: GatewayModel,
        requested_model: Optional[str],
        request_payload: Optional[Dict[str, Any]],
        started_at: float,
        gateway_provider: GatewayProvider,
    ) -> None:
        """Reject the request when the account kill switch halts the gateway.

        Runs before budget preflight so an emergency halt is never shadowed
        by (or billed as) a budget denial. The rejection is recorded on the
        usage ledger with the dedicated ``kill_switch`` error class so every
        blocked request stays attributable to the halt, then raised as a 403
        carrying the distinct ``preloop_account_halted`` error code.
        """
        account_id = self.auth_context.account_id
        from preloop.models.crud.resource_share import crud_resource_share
        from preloop.services.model_gateway_auth import (
            resolve_managed_agent_id_for_context,
        )

        agent_id = resolve_managed_agent_id_for_context(self.db, self.auth_context)
        owner = (
            crud_resource_share.shared_agent_spend_owner(
                self.db, account_id=account_id, agent_id=agent_id
            )
            if agent_id
            else None
        )
        halt_account = account_id
        if not kill_switch_service.gateway_halted(self.db, account_id):
            if not owner or not kill_switch_service.gateway_halted(self.db, owner):
                return
            halt_account = owner
        reason = kill_switch_service.halt_reason(self.db, halt_account, "gateway")
        error = kill_switch_service.gateway_halt_error(
            provider=gateway_provider, reason=reason
        )
        logger.warning(
            "Gateway request rejected by account kill switch: account=%s "
            "endpoint=%s requested_model=%s",
            account_id,
            endpoint,
            requested_model,
        )
        self._record_gateway_request(
            endpoint=endpoint,
            method="POST",
            status_code=error.status_code,
            duration=time.perf_counter() - started_at,
            ai_model=ai_model,
            requested_model=requested_model,
            response_payload=None,
            upstream_response=None,
            endpoint_kind=endpoint_kind,
            error_detail=error.recorded_message,
            error_class=kill_switch_service.KILL_SWITCH_ERROR_CLASS,
            request_payload=request_payload,
        )
        raise error

    def _check_per_execution_limits(
        self,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        *,
        gateway_provider: GatewayProvider = "openai",
    ) -> None:
        """Refuse a request from a run that is already over its own ceiling.

        The execution id rides on the runtime API key's context
        (``flow_execution_id``), minted for one flow run. When that run has
        ``agent_config.limits`` and its attributed usage has reached a
        ceiling, the request is refused with the shared
        ``execution_budget_exceeded`` code and the execution is marked FAILED
        with the ``budget_exceeded`` category naming the ceiling. The crossing
        request itself was allowed, so the agent can finish its last response
        and emit a verdict; this method only refuses the request *after* the
        ceiling is known to be spent.

        Credentials with no execution context return immediately. When an
        execution id is present, the execution and its flow are loaded so a
        ceiling set mid-run is visible; the usage aggregate is skipped only
        when that flow has no ceilings configured.
        """
        if not self.auth_context.api_key:
            return
        context_data = self.auth_context.api_key.context_data or {}
        execution_id = context_data.get("flow_execution_id")
        if not execution_id:
            return

        from preloop.services.flow_execution_limits import (
            ExecutionBudgetExceededError,
            enforce_execution_limits_for_id,
        )

        try:
            enforce_execution_limits_for_id(self.db, execution_id=execution_id)
        except ExecutionBudgetExceededError as exc:
            logger.warning(
                "Gateway request refused by per-execution ceiling: "
                "execution=%s kind=%s limit=%s observed=%s",
                execution_id,
                exc.violation.kind,
                exc.violation.limit,
                exc.violation.observed,
            )
            # enforce_* already marked the execution FAILED on this session.
            # Commit that mark before raising: with owns_db_session the
            # gateway_database_scope finally closes without commit and would
            # otherwise roll the failure back, leaving the run RUNNING.
            # Do not _record_gateway_request here — a usage row would count as
            # another turn toward max_turns (turns == api_requests).
            if self._owns_db_session:
                self.release_db_for_wait()
            raise budget_denial_error(
                gateway_provider,
                EXECUTION_BUDGET_EXCEEDED_CODE,
                exc.message,
                None,
            ) from exc

        self._check_repeated_upstream_failures(
            execution_id, gateway_provider=gateway_provider
        )

    def _check_repeated_upstream_failures(
        self,
        execution_id: Any,
        *,
        gateway_provider: GatewayProvider = "openai",
    ) -> None:
        """Stop a run whose model calls keep failing identically (#1336).

        Reads the execution's newest attempts from the usage ledger; when they
        are a tripped streak (see
        :func:`preloop.services.flow_execution_limits.evaluate_failure_streak`)
        the request is refused before any upstream call with a terminal
        ``424`` carrying ``repeated_upstream_failure``, which SDKs do not
        retry. Like the ceiling refusal it is not recorded as usage, so the
        refusals themselves never extend or reset the streak.
        """
        from preloop.services.flow_execution_limits import (
            RepeatedUpstreamFailureError,
            enforce_failure_streak_for_id,
        )

        try:
            enforce_failure_streak_for_id(self.db, execution_id=execution_id)
        except RepeatedUpstreamFailureError as exc:
            logger.warning(
                "Gateway request refused after repeated identical upstream "
                "failures: execution=%s error_class=%s status=%s attempts=%s",
                execution_id,
                exc.streak.error_class,
                exc.streak.status_code,
                exc.streak.count,
            )
            if self._owns_db_session:
                self.release_db_for_wait()
            raise ModelGatewayAPIError(
                provider=gateway_provider,
                status_code=REPEATED_UPSTREAM_FAILURE_STATUS_CODE,
                message=exc.message,
                error_type="api_error",
                code=REPEATED_UPSTREAM_FAILURE_CODE,
                error_class=exc.streak.error_class,
                terminal=True,
                # Preloop refused this request; the upstream failure that
                # started the run is carried as the nested cause (#2288).
                origin="gateway",
                request_id=getattr(self, "_gateway_request_id", None),
                cause=exc.first_cause.to_dict() if exc.first_cause else None,
            ) from exc

    def _agent_hold_open(self) -> bool:
        """Whether a hold of this request still has to be settled."""
        return self._agent_reservation not in (None, self._agent_ended)

    def _reserve_agent_hold(
        self,
        model: GatewayModel,
        payload: dict[str, Any],
        *,
        extend: uuid.UUID | None = None,
    ) -> None:
        """Book what this request can cost, and start its deadline."""
        from preloop.services import model_gateway_budget_enforcer as budget

        key = budget.reserve_agent_request(
            self.db,
            self.auth_context,
            model,
            payload,
            extend=extend,
            repeat=self._agent_reservation is not None,
        )
        if key is None:
            if self._agent_reservation is not None:
                raise budget_denial_error(
                    "openai", None, "Cannot verify the agent budget."
                )
            return
        self._agent_reservation = key
        self._agent_dispatched = False
        self._agent_hosted_id = None
        self._agent_bound = budget.agent_request_bound(model, payload)
        self._agent_rates = budget.agent_request_rates(
            self.db, self.auth_context, model, payload
        )
        self._agent_usage = None
        if extend is None:
            self._agent_deadline = time.monotonic() + budget.AGENT_REQUEST_SECONDS

    def _prepare_agent_attempt(
        self, model: GatewayModel, body: dict[str, Any], output_key: str | None
    ) -> None:
        """Bound one physical attempt before it is metered and sent.

        The admitted body can still change on its way out, so the bound is
        checked again on ``body``, the one that is sent. A retry cannot reuse
        the hold of an attempt that is already settled.

        Args:
            model: The resolved model.
            body: The outbound request, updated in place.
            output_key: The field this protocol names its output limit with,
                or None when it generates nothing.

        Raises:
            BudgetDenialError: The attempt cannot be bounded or does not fit.
        """
        if self._agent_reservation is None:
            return
        from preloop.services import model_gateway_budget_enforcer as budget

        try:
            needed = budget.agent_request_bound(model, body)
        except ValueError as exc:
            raise budget_denial_error("openai", None, str(exc)) from exc
        for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
            body.pop(key, None)
        if output_key:
            body[output_key] = needed[1]
        if output_key != "max_output_tokens":
            # A native request takes its timeout beside its JSON body.
            body.update(self._agent_timeout())
        if output_key == "max_tokens":
            supported = litellm.get_supported_openai_params(model=body.get("model", ""))
            if supported and not {"max_tokens", "max_completion_tokens"} & set(
                supported
            ):
                # The adapter would drop the limit this hold relies on.
                raise budget_denial_error("openai", None, budget._AGENT_PRICE_REFUSAL)
        if self._agent_dispatched:
            self._end_agent_hold()
        if not self._agent_hold_open():
            self._reserve_agent_hold(model, body)
        elif any(
            need > held for need, held in zip(needed, self._agent_bound, strict=True)
        ):
            self._reserve_agent_hold(model, body, extend=self._agent_reservation)

    def _agent_timeout(self) -> dict[str, Any]:
        """Transport options that keep an agent request inside its deadline."""
        if self._agent_reservation is None:
            return {}
        from preloop.services.model_gateway_budget_enforcer import (
            AGENT_UPSTREAM_SECONDS,
        )

        return {"timeout": float(AGENT_UPSTREAM_SECONDS)}

    def agent_seconds_left(self) -> float | None:
        """Time left for this agent request, or None for any other request."""
        if self._agent_deadline is None:
            return None
        return max(0.0, self._agent_deadline - time.monotonic())

    def _refuse_unbounded_agent_call(self) -> None:
        """Refuse adapters that send neither the hold's limit nor its deadline."""
        if self._agent_hold_open():
            raise budget_denial_error("openai", None, "Cannot verify the agent budget.")

    def _end_agent_hold(
        self,
        failure: BaseException | None = None,
        *,
        measured: float | None = None,
    ) -> None:
        """Settle the hold of a request that is over, once.

        A request that was never sent, or that the provider refused, costs
        nothing. One whose usage the provider reported costs the committed
        hosted charge, or else that usage at the rates that bounded it. Any
        other one may have generated text nobody counted, and only the hold's
        bound is certain not to be low. Never raises: a hold that cannot be
        written stops counting after its short lifetime.

        Args:
            failure: What ended the attempt, if it failed.
            measured: The cost of the usage a complete response reported.
        """
        key = self._agent_reservation
        if key is None or key == self._agent_ended:
            return
        from preloop.models.crud import agent_reservation

        sent = self._agent_dispatched and not provider_refused(failure)
        # The request can have left a failed transaction behind, so try again.
        # A charge that still cannot be read is not a reason to forget it.
        for final in (False, False, True):
            try:
                charge = Decimal(0) if not sent else None
                if sent and not final:
                    charge = self._agent_charge(measured)
                if charge is None:
                    agent_reservation.settle(self.db, key, Decimal(0), unknown=True)
                else:
                    agent_reservation.settle(self.db, key, charge)
                break
            except Exception as exc:
                self._rollback_activity_recording(
                    exc, context="agent hold settlement", skipped=final
                )
                if final:
                    return
        self._agent_ended = key
        self._agent_dispatched = False

    def _agent_charge(self, measured: float | None) -> Decimal | None:
        """Return what a sent request cost, or None when nobody can tell."""
        from preloop.models.crud import agent_reservation
        from preloop.plugins.account_hooks import billing_account_id

        if self._agent_hosted_id is not None:
            actual = agent_reservation.hosted_actual(
                self.db,
                account_id=billing_account_id(self.db, self.auth_context.account_id),
                reservation_id=self._agent_hosted_id,
            )
            if actual is not None and actual.is_finite() and actual >= 0:
                return actual
        if measured is None and self._agent_usage is not None:
            measured = self._agent_usage.cost(self._agent_rates)
        charge = Decimal(str(measured)) if measured is not None else None
        return charge if charge is not None and charge.is_finite() else None

    @contextmanager
    def _meter_refusals(self, provider: GatewayProvider) -> Iterator[None]:
        """Answer a hosted meter refusal in the protocol the client speaks.

        The meter is not told which route a request came in on and builds
        every refusal for one protocol. Every call into it runs inside this
        block, so that a client is never answered in another route's format.

        Args:
            provider: The protocol of the route, unless the service itself
                translates from another one (``client_protocol``).

        Raises:
            ModelGatewayAPIError: The meter's refusal, with its status,
                message, code and error class unchanged.
        """
        try:
            yield
        except ModelGatewayAPIError as exc:
            refusal = exc.for_provider(self.client_protocol or provider)
            if refusal is exc:
                raise
            raise refusal from exc

    def _bind_agent_hosted_call(self, model: GatewayModel, call: Any) -> None:
        """Bind an agent hold only to the meter's own physical reservation."""
        if getattr(self, "_agent_reservation", None) is None:
            return
        from preloop.services.model_gateway_budget_enforcer import (
            uses_agent_hosted_tariff,
        )

        if not uses_agent_hosted_tariff(model) or call is None:
            # The deployment does not meter this account's hosted calls. The
            # daily hold still bounds the request, at the operator's tariff.
            return
        identifier = getattr(call, "identifier", None)
        if not isinstance(identifier, uuid.UUID):
            raise ModelGatewayAPIError(
                provider="openai",
                status_code=503,
                message="Cannot verify the hosted agent reservation.",
                terminal=True,
            )
        self._agent_hosted_id = identifier

    @staticmethod
    def _agent_token_pair(usage: Any) -> tuple[int, int] | None:
        """Require both counters, distinguishing reported zero from absence."""
        if not isinstance(usage, dict):
            return None
        inputs = usage.get("prompt_tokens", usage.get("input_tokens"))
        outputs = usage.get("completion_tokens", usage.get("output_tokens"))
        if (
            type(inputs) is not int
            or inputs < 0
            or type(outputs) is not int
            or outputs < 0
        ):
            return None
        return inputs, outputs

    def _confirmed_agent_cost(
        self,
        upstream: dict[str, Any],
        *,
        endpoint_kind: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
    ) -> float | None:
        """Price the usage of a complete response, if the provider reported it.

        A chat stream is counted by ``ReportedUsage`` instead: its rebuilt
        usage can hold defaults or a tokenizer's estimate.
        """
        usage = upstream.get("usage")
        counters = self._agent_token_pair(usage)
        if (
            counters is None
            or upstream.get("status", "completed") not in ("completed", "incomplete")
            or (
                endpoint_kind.endswith("_stream")
                and not self._agent_native_stream_completed
            )
            or (
                self._agent_converted_response
                and counters != self._agent_reported_tokens
            )
            or not prompt_tokens
            or counters[1] != completion_tokens
            or self._cache_inclusive_input_tokens(usage) != prompt_tokens
        ):
            return None
        return _estimate_cost_from_pricing(
            self._agent_rates,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            usage_details=usage,
        )

    def _check_request_budget(
        self,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        *,
        endpoint: str,
        endpoint_kind: str,
        started_at: float,
        gateway_provider: GatewayProvider,
        request_payload: Optional[Dict[str, Any]] = None,
    ) -> Optional[BudgetCheckResult]:
        """Check budgets for a client request and record a refusal.

        A refusal raised by the enforcer skips the caller's own recording, so
        without this the only trace of a stopped agent is its error message.
        A run past its own ceiling is not recorded here: the run is already
        marked failed with that cause, and a usage row would count as a turn.

        Args:
            ai_model: Model the request resolved to.
            payload: Request as budgets measure it.
            endpoint: Public path of the request.
            endpoint_kind: Ledger name of the request kind.
            started_at: ``time.perf_counter`` when the request started.
            gateway_provider: Error format of the active router.
            request_payload: Client payload, when ``payload`` differs from it.

        Returns:
            The preflight result, if any budget applies.

        Raises:
            ModelGatewayAPIError: The request is refused.
        """
        try:
            return self._check_budget(
                ai_model, payload, gateway_provider=gateway_provider
            )
        except ModelGatewayAPIError as exc:
            if is_budget_denial(exc) and exc.code != EXECUTION_BUDGET_EXCEEDED_CODE:
                client_payload = payload if request_payload is None else request_payload
                self._record_gateway_request(
                    endpoint=endpoint,
                    method="POST",
                    status_code=exc.status_code,
                    duration=time.perf_counter() - started_at,
                    ai_model=ai_model,
                    requested_model=client_payload.get("model"),
                    response_payload=None,
                    upstream_response=None,
                    endpoint_kind=endpoint_kind,
                    error_detail=exc.message,
                    error_class=exc.error_class,
                    request_payload=client_payload,
                )
            raise

    def _check_budget(
        self,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        *,
        gateway_provider: GatewayProvider = "openai",
        internal_purpose: Optional[str] = None,
    ) -> Optional[BudgetCheckResult]:
        """Check model rules and gateway budgets before the upstream call.

        Args:
            ai_model: The resolved model.
            payload: The gateway request body.
            gateway_provider: Protocol of the error to raise.
            internal_purpose: Purpose of a call Preloop makes itself. It is
                passed in process and never read from the request. A session
                summary is Preloop's work, not the agent's, so the agent's
                allowed and blocked models do not apply to it.

        Returns:
            The budget outcome.
        """
        self._check_context_failure(gateway_provider=gateway_provider)
        # The run's own per-execution ceiling is independent of the account
        # budget policies below: it applies even when no BudgetPolicy exists,
        # and it is refused before an extension enforcer can short-circuit.
        self._check_per_execution_limits(
            ai_model, payload, gateway_provider=gateway_provider
        )

        # Execute plugin budget enforcement (HTTP 403 on limit exceeded)
        if hasattr(self.budget_enforcer, "enforce_or_raise"):
            try:
                warning = self.budget_enforcer.enforce_or_raise(
                    self.db, self.auth_context, ai_model, payload
                )
                # Enforcers predating the unpriced-model ruling return None.
                if isinstance(warning, str) and warning:
                    self.budget_warning = warning
            except ModelGatewayAPIError as exc:
                raise self._normalize_budget_gateway_error(
                    exc, gateway_provider=gateway_provider
                ) from exc

        result = ModelGatewayBudgetService(self.db, self.auth_context).preflight_check(
            ai_model,
            payload,
            apply_model_rules=internal_purpose != summary_job.USAGE_PURPOSE,
        )
        if (
            result is not None
            and result.hard_limit_exceeded
            and result.enforcement_reason == "pricing_required_for_budget_enforcement"
        ):
            # The denial is recorded with zero tokens, and the on-miss lookup
            # only fires for unpriced rows that carry tokens. Without this a
            # model denied for lacking a price is never looked up, so every
            # retry is denied the same way (issue #801). Throttled by the
            # lookup's own dedupe and negative cache.
            try:
                schedule_price_lookup(ai_model_id=getattr(ai_model, "id", None))
            except Exception:  # noqa: BLE001 - never turn a 403 into a 500
                logger.debug(
                    "Scheduling price lookup after denial failed", exc_info=True
                )
        if result is not None:
            self._model_denial = result.model_denial
            if not result.hard_limit_exceeded:
                self._note_followed_release(
                    ai_model, payload.get("model"), result.model_decision
                )
        if not result or not result.hard_limit_exceeded:
            self._reserve_agent_hold(ai_model, payload)
        return result

    def _check_context_failure(
        self, *, gateway_provider: GatewayProvider
    ) -> Optional[str]:
        """Refuse further model work for an execution already stopped for input loss."""
        from preloop.models.crud import crud_flow_execution

        context = (
            self.auth_context.api_key.context_data if self.auth_context.api_key else {}
        )
        execution_id = (context or {}).get("flow_execution_id")
        if not execution_id:
            return None
        stored = crud_flow_execution.current_failure(self.db, execution_id=execution_id)
        if (
            stored
            and stored.get("failure_category")
            == context_truncation.CONTEXT_TRUNCATED_SUSPECTED
        ):
            if self._owns_db_session:
                self.release_db_for_wait()
            raise ModelGatewayAPIError(
                provider=gateway_provider,
                status_code=400,
                code=context_truncation.CONTEXT_TRUNCATED_SUSPECTED,
                error_class=context_truncation.CONTEXT_TRUNCATED_SUSPECTED,
                message=stored["error_message"],
                terminal=True,
                origin="gateway",
            )
        return str(execution_id)

    def _check_context_window(
        self,
        ai_model: GatewayModel,
        payload: Dict[str, Any],
        *,
        gateway_provider: GatewayProvider,
    ) -> None:
        """Check the final outbound body after optimization and tool stripping."""
        from preloop.services.model_context_limits import resolve_model_context_limits

        execution_id = self._check_context_failure(gateway_provider=gateway_provider)
        if not execution_id:
            return
        limits = resolve_model_context_limits(
            model_identifier=ai_model.model_identifier,
            provider_name=ai_model.provider_name,
            model_parameters=ai_model.model_parameters,
        )
        estimate = context_truncation.estimate_request_input(payload)
        if limits.context_window is None or estimate <= limits.context_window:
            return
        signal = {
            "signal": "registered_context_window_exceeded",
            "estimated_input_tokens": estimate,
            "context_window": limits.context_window,
            "context_window_source": limits.context_window_source,
        }
        self._context_preflight_signal = signal
        context_truncation.record_execution_truncation(
            self.db, execution_id=execution_id, signal=signal
        )
        if self._owns_db_session:
            self.release_db_for_wait()
        raise ModelGatewayAPIError(
            provider=gateway_provider,
            status_code=400,
            code=context_truncation.CONTEXT_TRUNCATED_SUSPECTED,
            error_class=context_truncation.CONTEXT_TRUNCATED_SUSPECTED,
            message=context_truncation.truncation_message(signal),
            terminal=True,
            origin="gateway",
        )

    @staticmethod
    def _normalize_budget_gateway_error(
        exc: ModelGatewayAPIError,
        *,
        gateway_provider: GatewayProvider,
    ) -> ModelGatewayAPIError:
        """Render budget denials in the client format for the active gateway.

        Extension enforcers may still raise the legacy ``403``; every budget
        denial leaves here as the ``429`` contract (#1447), keeping its
        machine code and window reset. Other errors pass through unchanged.
        """
        message = (exc.message or "").lower()
        if not (
            is_budget_denial(exc)
            or "model gateway budget exceeded" in message
            or "budget hard limit exceeded" in message
        ):
            return exc
        return budget_denial_error(
            gateway_provider,
            exc.code if exc.code == EXECUTION_BUDGET_EXCEEDED_CODE else None,
            exc.message,
            getattr(exc, "budget_reset_seconds", None) or exc.retry_after_seconds,
        )

    @staticmethod
    def _budget_meta_data(
        budget_result: Optional[BudgetCheckResult],
    ) -> Optional[Dict[str, Any]]:
        if not budget_result:
            return None
        return {
            "pricing_available": budget_result.pricing_available,
            "estimated_request_cost_usd": budget_result.estimated_request_cost_usd,
            "account_current_spend_usd": budget_result.account_current_spend_usd,
            "account_estimated_total_usd": budget_result.account_estimated_total_usd,
            "account_limit_usd": budget_result.account_limit_usd,
            "account_soft_limit_usd": budget_result.account_soft_limit_usd,
            "flow_current_spend_usd": budget_result.flow_current_spend_usd,
            "flow_estimated_total_usd": budget_result.flow_estimated_total_usd,
            "flow_limit_usd": budget_result.flow_limit_usd,
            "flow_soft_limit_usd": budget_result.flow_soft_limit_usd,
            "trial_hosted_model_limit_usd": budget_result.trial_hosted_model_limit_usd,
            "trial_hosted_model_current_spend_usd": budget_result.trial_hosted_model_current_spend_usd,
            "trial_hosted_model_estimated_total_usd": budget_result.trial_hosted_model_estimated_total_usd,
            "soft_limit_exceeded": budget_result.soft_limit_exceeded,
            "hard_limit_exceeded": budget_result.hard_limit_exceeded,
            "enforcement_reason": budget_result.enforcement_reason,
        }

    @staticmethod
    def _budget_denial_detail(budget_result: BudgetCheckResult) -> str:
        if budget_result.enforcement_reason == "subject_model_not_allowed":
            return model_not_allowed_error(budget_result, "openai").message
        if budget_result.enforcement_reason == "account_budget_exceeded":
            return "Model gateway budget exceeded: account monthly limit reached"
        if budget_result.enforcement_reason == "flow_budget_exceeded":
            return "Model gateway budget exceeded: flow monthly limit reached"
        if budget_result.enforcement_reason == "trial_hosted_model_budget_exceeded":
            return "Model gateway budget exceeded: trial hosted model limit reached"
        if budget_result.enforcement_reason == "free_hosted_model_budget_exceeded":
            return (
                "Model gateway budget exceeded: free-tier hosted model limit "
                "reached. Configure your own OpenAI/Anthropic API key or upgrade "
                "your plan."
            )
        if (
            budget_result.enforcement_reason
            == "pricing_required_for_budget_enforcement"
        ):
            return (
                "Model gateway budget enforcement requires pricing information for "
                "the selected gateway model"
            )
        return "Model gateway budget exceeded"

    @classmethod
    def _preflight_denial_error(
        cls,
        budget_result: BudgetCheckResult,
        provider: GatewayProvider,
        detail: str,
    ) -> ModelGatewayAPIError:
        """The error for a preflight hard-limit result (#1447).

        Allowlist denials are policy and stay ``403``; every spend reason is
        a ``429`` budget denial with the window reset in ``retry-after``.
        """
        if budget_result.enforcement_reason == "subject_model_not_allowed":
            return replace(
                model_not_allowed_error(budget_result, provider), message=detail
            )
        return budget_denial_error(
            provider,
            BUDGET_LIMIT_EXCEEDED_CODE,
            detail,
            seconds_until(budget_result.reset_at) if budget_result.reset_at else None,
        )

    @staticmethod
    def _audit_outcome(status_code: int, error_detail: Optional[str]) -> str:
        # Allowlist denials share the budget_denied outcome: that is the only
        # denial vocabulary the audit views and activity feeds understand.
        # Budget denials are 429 since #1447; 403 rows predate it.
        if (
            status_code in (403, 429)
            and error_detail
            and (
                "budget exceeded" in error_detail.lower()
                or "budget enforcement requires pricing information"
                in error_detail.lower()
                or "limit for hosted model" in error_detail.lower()
                or (status_code == 403 and is_model_not_allowed_detail(error_detail))
            )
        ):
            return "budget_denied"
        return "failed"

    @staticmethod
    def _audit_error_type(
        status_code: int,
        error_detail: Optional[str],
        error_class: Optional[str] = None,
    ) -> str:
        """Name the audit-visible kind of a failed gateway request.

        Args:
            status_code: Status returned to the client.
            error_detail: Message recorded with the failure.
            error_class: Shared upstream-error classification, when the
                caller had one. Deterministic classes win over the status
                code: a refusal the deployment caused is not an upstream
                fault just because it is 5xx-shaped.

        Returns:
            A stable audit ``error_type``.
        """
        if error_class == ERROR_CLASS_HOSTED_TARIFF_UNCONFIGURED:
            return ERROR_CLASS_HOSTED_TARIFF_UNCONFIGURED
        if error_class == ERROR_CLASS_GATEWAY_TRANSLATION:
            return ERROR_CLASS_GATEWAY_TRANSLATION
        if status_code == 403 and is_model_not_allowed_detail(error_detail):
            return MODEL_NOT_ALLOWED_ERROR_CODE
        if status_code in (403, 429) and error_class == ERROR_CLASS_BUDGET_EXCEEDED:
            return "budget_limit_exceeded"
        if (
            status_code in (403, 429)
            and error_detail
            and (
                "budget exceeded" in error_detail.lower()
                or "budget enforcement requires pricing information"
                in error_detail.lower()
                or "limit for hosted model" in error_detail.lower()
            )
        ):
            return "budget_limit_exceeded"
        if status_code == 400:
            return "validation_error"
        if status_code == 401:
            return "authentication_error"
        if status_code == 403:
            return "permission_error"
        if status_code == 404:
            return "not_found_error"
        if status_code == 429:
            return "rate_limit_error"
        if status_code >= 500:
            return "upstream_error"
        return "gateway_error"

    @staticmethod
    def _to_anthropic_stop_reason(finish_reason: Optional[str]) -> Optional[str]:
        mapping = {
            "stop": "end_turn",
            "length": "max_tokens",
            "content_filter": "stop_sequence",
            "tool_calls": "tool_use",
        }
        return mapping.get(finish_reason or "", "end_turn" if finish_reason else None)

    @staticmethod
    def _build_anthropic_message_payload(
        *,
        response_id: str,
        model_name: Optional[str],
        assistant_text: str,
        stop_reason: Optional[str],
        usage: Dict[str, int],
        tool_calls: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        content: List[Dict[str, Any]] = []
        if assistant_text:
            content.append({"type": "text", "text": assistant_text})
        if tool_calls:
            for tc in tool_calls:
                args_raw = tc.get("function", {}).get("arguments", "{}")
                try:
                    args = json.loads(args_raw)
                    # LiteLLM sometimes double stringifies: json.dumps(str(dict))
                    # json.loads un-escapes it into a Python string. We need a dict.
                    if isinstance(args, str):
                        try:
                            import ast

                            parsed = ast.literal_eval(args)
                            if isinstance(parsed, dict):
                                args = parsed
                        except Exception:
                            # Leave args as the raw string when literal_eval fails.
                            pass
                except ValueError:
                    args = {}
                    if isinstance(args_raw, str):
                        try:
                            import ast

                            parsed = ast.literal_eval(args_raw)
                            if isinstance(parsed, dict):
                                args = parsed
                        except Exception:
                            # Keep args empty when the payload is not valid JSON or Python literal.
                            pass
                content.append(
                    {
                        "type": "tool_use",
                        "id": tc.get("id"),
                        "name": tc.get("function", {}).get("name", ""),
                        "input": args,
                    }
                )
        if not content:
            content.append({"type": "text", "text": ""})

        return {
            "id": response_id,
            "type": "message",
            "role": "assistant",
            "content": content,
            "model": model_name,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": usage["prompt_tokens"],
                "output_tokens": usage["completion_tokens"],
            },
        }

    def _normalize_chat_stream_chunk(
        self,
        chunk_dict: Dict[str, Any],
        *,
        model_name: Optional[str],
        response_id: str,
        created_at: int,
    ) -> Dict[str, Any]:
        """Normalize one streamed chat chunk to OpenAI-compatible shape."""
        payload = {
            "id": chunk_dict.get("id", response_id),
            "object": chunk_dict.get("object", "chat.completion.chunk"),
            "created": chunk_dict.get("created", created_at),
            "model": model_name,
            "choices": [],
        }
        for choice in chunk_dict.get("choices") or []:
            delta = choice.get("delta") or {}
            if not delta and choice.get("message"):
                message = choice["message"]
                delta = {"content": self._content_to_text(message.get("content", ""))}
                if message.get("tool_calls"):
                    delta["tool_calls"] = message["tool_calls"]
            payload["choices"].append(
                {
                    "index": choice.get("index", 0),
                    "delta": delta,
                    "finish_reason": choice.get("finish_reason"),
                }
            )
        if chunk_dict.get("usage") is not None:
            payload["usage"] = self._normalize_usage(
                chunk_dict.get("usage"),
                prompt_key="prompt_tokens",
                completion_key="completion_tokens",
            )
        return payload

    @staticmethod
    def _sse_event(payload: Any) -> str:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _sse_done() -> str:
        return "data: [DONE]\n\n"

    @staticmethod
    def _anthropic_sse_event(event_name: str, payload: Any) -> str:
        return (
            f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        )
