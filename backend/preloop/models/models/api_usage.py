"""API usage tracking model for analytics."""

import uuid
from datetime import datetime

# Use TYPE_CHECKING to avoid circular imports
from typing import TYPE_CHECKING, Optional

from sqlalchemy import CheckConstraint, ForeignKey, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Boolean, DateTime, Float, Integer, String

from preloop.models.gateway_usage import (
    AGENT_GATEWAY_INDEX_PREDICATE,
    CUSTOMER_GATEWAY_PREDICATE,
    MODEL_ALIAS_MAX_LENGTH,
)

from .base import Base

# Columns the gateway window aggregates read, carried in
# ix_api_usage_gateway_totals so those reads skip the heap.
GATEWAY_TOTALS_INCLUDE = [
    "id",
    "status_code",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "estimated_cost",
    "cache_read_tokens",
    "cache_creation_tokens",
    "model_alias",
    "provider_name",
    "ai_model_id",
    "flow_id",
]

if TYPE_CHECKING:
    from .account import Account
    from .ai_model import AIModel
    from .api_key import ApiKey
    from .flow import Flow
    from .flow_execution import FlowExecution
    from .gateway_usage_search_document import GatewayUsageSearchDocument
    from .runtime_session import RuntimeSession
    from .user import User

# A run named by the principal alone. Queries repeat this text so that
# PostgreSQL can prove the partial index applies.
RUN_PRINCIPAL_PREDICATE = (
    "runtime_session_id IS NOT NULL "
    "AND runtime_principal_type = 'flow_execution' "
    "AND flow_execution_id::text IS DISTINCT FROM "
    'lower("left"(runtime_principal_id::text, 36))'
)


class ApiUsage(Base):
    """API usage model for tracking API requests and resource consumption.

    Attributes:
        id: The unique identifier for the usage record.
        user_id: The ID of the user making the request (nullable for anonymous requests).
        endpoint: The API endpoint being accessed.
        method: The HTTP method used (GET, POST, etc.).
        status_code: The HTTP status code of the response.
        duration: The time taken to process the request in seconds.
        action_type: The type of action (create_issue, update_issue, etc.).
        timestamp: When the request was made.
    """

    __tablename__ = "api_usage"

    # api_usage_pkey already indexes id; the shared Base column would add a
    # second, identical btree that every insert maintains.
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, index=False, default=uuid.uuid4
    )

    # Usage is billing history and outlives what it references: every key is
    # SET NULL. They are deferrable because one account delete can null
    # several of a row's columns, and Postgres re-checks the other keys of a
    # row the transaction already updated, whose parents are gone by then.
    # The account delete defers them to commit (see models.account).

    # Request details
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "user.id", ondelete="SET NULL", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
        index=True,
    )
    account_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "account.id", ondelete="SET NULL", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
        # No single-column index: the account-leading composites below serve
        # account-only filters and the FK lookup.
    )
    api_key_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "api_key.id", ondelete="SET NULL", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
        index=True,
    )
    endpoint: Mapped[str] = mapped_column(String(255), nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    duration: Mapped[float] = mapped_column(Float, nullable=False)
    action_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    auth_subject_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    ai_model_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "ai_model.id", ondelete="SET NULL", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
        index=True,
    )
    flow_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "flow.id", ondelete="SET NULL", deferrable=True, initially="IMMEDIATE"
        ),
        nullable=True,
        index=True,
    )
    flow_execution_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "flow_execution.id",
            ondelete="SET NULL",
            deferrable=True,
            initially="IMMEDIATE",
        ),
        nullable=True,
        index=True,
    )
    runtime_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "runtime_session.id",
            ondelete="SET NULL",
            deferrable=True,
            initially="IMMEDIATE",
        ),
        nullable=True,
        index=True,
    )
    model_alias: Mapped[Optional[str]] = mapped_column(
        String(MODEL_ALIAS_MAX_LENGTH), nullable=True
    )
    provider_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    upstream_request_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    prompt_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Unified cache semantics: cache_read_tokens covers OpenAI
    # prompt_tokens_details.cached_tokens and Anthropic cache_read_input_tokens;
    # the raw provider breakdown stays in meta_data["usage_details"].
    cache_read_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cache_creation_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reasoning_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    estimated_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # ISO-4217 code of estimated_cost; NULL on legacy rows means USD.
    currency: Mapped[Optional[str]] = mapped_column(String(3), nullable=True)
    # override | model_config | provider | catalog | subscription | unpriced
    # | reconciled | imported | telemetry_estimate. 'telemetry_estimate' = the
    # cost a Claude client reported in its own OTLP telemetry (cost_usd on an
    # api_request event or the cost.usage metric), issue #1412. 'provider' = the upstream reported the
    # request's actual cost in its usage payload (e.g. OpenRouter usage
    # accounting); authoritative over catalog estimates. 'reconciled' = the
    # cost was backfilled from the provider's daily activity ledger,
    # allocated proportionally by tokens (an honest approximation, not a
    # per-request figure; see meta_data["reconciled"]).
    cost_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # provider | estimated | partial | imported
    usage_source: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    is_retry: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    # Provider-advised Retry-After (milliseconds) observed on a rate-limited
    # upstream response; the full observed header snapshot is in
    # meta_data["rate_limit"] (#136). NULL when the provider sent no hint.
    rate_limit_retry_after_ms: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    # Stable upstream-failure taxonomy (network, upstream_overloaded, …).
    # NULL on successes and non-upstream failures (validation, budget denials).
    error_class: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    runtime_principal_type: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    runtime_principal_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    runtime_principal_name: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    # Source-side conversation attribution for imported usage (issue #123
    # push API): subagent workers billed on separate conversation ids roll
    # up under parent_conversation_id in Cost analytics.
    conversation_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    parent_conversation_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    # Growth tripwires reported by the source; never derived from tokens.
    message_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tool_call_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # estimated (hook/transcript-derived) | reconciled (billing export).
    # Reconciled rows supersede estimated rows with the same
    # (account, provider_name, conversation_id) in imported-cost sums; NULL
    # (legacy/CSV) rows never participate in supersession.
    cost_basis: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    meta_data: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, index=True
    )

    # Relationships
    account: Mapped[Optional["Account"]] = relationship("Account")
    api_key: Mapped[Optional["ApiKey"]] = relationship("ApiKey")
    ai_model: Mapped[Optional["AIModel"]] = relationship("AIModel")
    flow: Mapped[Optional["Flow"]] = relationship("Flow")
    flow_execution: Mapped[Optional["FlowExecution"]] = relationship("FlowExecution")
    runtime_session: Mapped[Optional["RuntimeSession"]] = relationship(
        "RuntimeSession", back_populates="api_usages"
    )
    gateway_search_document: Mapped[Optional["GatewayUsageSearchDocument"]] = (
        relationship(
            "GatewayUsageSearchDocument",
            back_populates="api_usage",
            uselist=False,
            cascade="all, delete-orphan",
        )
    )
    user: Mapped[Optional["User"]] = relationship("User", back_populates="api_usages")

    __table_args__ = (
        Index(
            "ix_console_positive_cost",
            "account_id",
            postgresql_where=text("estimated_cost > 0"),
        ),
        Index(
            "ix_console_model_traffic",
            "account_id",
            postgresql_where=text(
                "action_type = 'model_gateway' AND "
                "(total_tokens IS NOT NULL OR prompt_tokens IS NOT NULL OR "
                "completion_tokens IS NOT NULL OR cache_read_tokens IS NOT NULL OR "
                "cache_creation_tokens IS NOT NULL OR reasoning_tokens IS NOT NULL OR "
                "estimated_cost IS NOT NULL)"
            ),
        ),
        Index(
            "ix_api_usage_admin_platform",
            "timestamp",
            "account_id",
            postgresql_where=text(
                "action_type = 'model_gateway' AND meta_data ->> 'funding' = 'platform'"
            ),
        ),
        Index(
            "ix_api_usage_admin_legacy",
            "ai_model_id",
            "timestamp",
            postgresql_where=text(
                "action_type = 'model_gateway' AND meta_data ->> 'funding' IS NULL"
            ),
        ),
        Index(
            "ix_api_usage_governance_spend",
            "account_id",
            text("(meta_data ->> 'funding')"),
            "timestamp",
            postgresql_include=["id", "estimated_cost"],
            postgresql_where=text(
                "action_type = 'model_gateway' AND (meta_data ->> 'purpose') IN "
                "('governance_session_digest', 'governance_review')"
            ),
        ),
        Index(
            "ix_api_usage_governance_candidate",
            "account_id",
            "runtime_session_id",
            "timestamp",
            postgresql_where=text(AGENT_GATEWAY_INDEX_PREDICATE),
        ),
        # Visibility checks all receipt ages and sources, even outside the
        # report. Key columns allow B-tree deduplication of repeated links.
        # Avoid a principal-type predicate so generic plans can use it too.
        Index(
            "ix_api_usage_session_visibility",
            "account_id",
            "runtime_session_id",
            "api_key_id",
            "flow_id",
            "flow_execution_id",
            "runtime_principal_type",
            "runtime_principal_id",
            postgresql_where=text("runtime_session_id IS NOT NULL"),
        ),
        # Receipts whose principal names another run than the one they are
        # linked to. A few in a thousand, so the index stays small.
        Index(
            "ix_api_usage_run_principal",
            "account_id",
            text('lower("left"(runtime_principal_id::text, 36))'),
            postgresql_where=text(RUN_PRINCIPAL_PREDICATE),
        ),
        CheckConstraint(
            "cost_source IS NULL OR cost_source IN "
            "('override', 'model_config', 'provider', 'catalog', 'subscription', "
            "'unpriced', 'reconciled', 'imported', 'telemetry_estimate')",
            name="ck_api_usage_cost_source",
        ),
        CheckConstraint(
            "usage_source IS NULL OR usage_source IN "
            "('provider', 'estimated', 'partial', 'imported')",
            name="ck_api_usage_usage_source",
        ),
        CheckConstraint(
            "cost_basis IS NULL OR cost_basis IN ('estimated', 'reconciled')",
            name="ck_api_usage_cost_basis",
        ),
        Index(
            "ix_api_usage_account_action_ts",
            "account_id",
            "action_type",
            "timestamp",
            postgresql_ops={"timestamp": "DESC"},
        ),
        # Model detail lists the newest gateway rows for one model (#1688).
        # ``timestamp`` is the request time (there is no separate created_at
        # on this table). The tie-break on id lets a LIMIT stop in index
        # order, and runtime_session_id is included so the session page can
        # group without reading the heap. Partial on model-gateway rows that
        # name a model, which is the filter both lists apply.
        Index(
            "ix_api_usage_account_model_ts",
            "account_id",
            "ai_model_id",
            "timestamp",
            "id",
            postgresql_ops={"timestamp": "DESC", "id": "DESC"},
            postgresql_include=["runtime_session_id"],
            postgresql_where=text(
                "action_type = 'model_gateway' AND ai_model_id IS NOT NULL"
            ),
        ),
        Index(
            "ix_api_usage_account_principal_ts",
            "account_id",
            "runtime_principal_type",
            "runtime_principal_id",
            "timestamp",
            postgresql_ops={"timestamp": "DESC"},
        ),
        # Fleet groups direct principals across the whole time window. The
        # principal-leading index instead serves a single agent's history.
        # Only legacy zero-price receipts need an extra lookup by id.
        Index(
            "ix_api_usage_fleet_principal",
            "account_id",
            "timestamp",
            postgresql_include=[
                "runtime_principal_type",
                "runtime_principal_id",
                "prompt_tokens",
                "completion_tokens",
                "cache_read_tokens",
                "cache_creation_tokens",
                "estimated_cost",
                "currency",
                "cost_source",
                "id",
            ],
            postgresql_where=text(
                "action_type = 'model_gateway' AND "
                "((meta_data ->> 'purpose') IS NULL OR "
                "(meta_data ->> 'purpose') <> 'replay_validation') AND "
                "runtime_principal_id IS NOT NULL AND flow_id IS NULL "
                "AND flow_execution_id IS NULL"
            ),
        ),
        # Fleet needs identity and visibility columns on flow-linked receipts.
        # Its replay-only exclusion differs from the customer spend reports.
        Index(
            "ix_api_usage_fleet_linked",
            "account_id",
            "timestamp",
            postgresql_include=[
                "runtime_principal_type",
                "runtime_principal_id",
                "flow_id",
                "flow_execution_id",
                "runtime_session_id",
                "api_key_id",
                "ai_model_id",
                "user_id",
                "prompt_tokens",
                "completion_tokens",
                "cache_read_tokens",
                "cache_creation_tokens",
                "estimated_cost",
                "currency",
                "cost_source",
                "id",
            ],
            postgresql_where=text(
                "(flow_id IS NOT NULL OR flow_execution_id IS NOT NULL) AND "
                "action_type = 'model_gateway' AND "
                "((meta_data ->> 'purpose') IS NULL OR "
                "(meta_data ->> 'purpose') <> 'replay_validation')"
            ),
        ),
        # Agents list per-principal totals and latest request (#1694): both
        # LATERAL reads are index-only, so a cold cache does not fetch every
        # usage row from the heap. Migration 20261102_agent_usage_idx.
        Index(
            "ix_api_usage_principal_totals",
            "account_id",
            "runtime_principal_type",
            "runtime_principal_id",
            text("timestamp DESC"),
            text("id DESC"),
            postgresql_include=[
                "status_code",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "estimated_cost",
                "cache_read_tokens",
                "cache_creation_tokens",
                "model_alias",
                "provider_name",
            ],
            postgresql_where=text("action_type = 'model_gateway'"),
        ),
        # Per-user summaries filter runtime_principal_id without the principal
        # type, so the type-leading index above is not usable. This partial
        # index covers that filter for model-gateway rows.
        Index(
            "ix_api_usage_account_principal_id_ts",
            "account_id",
            "runtime_principal_id",
            "timestamp",
            postgresql_ops={"timestamp": "DESC"},
            postgresql_where=text("action_type = 'model_gateway'"),
        ),
        # Trailing gateway spend per account (admin accounts list, spend
        # sort). Covering + partial on the exact filter of
        # exclude_replay_usage_condition so the sum is an index-only scan and
        # never touches the wide meta_data column in the heap.
        Index(
            "ix_api_usage_gateway_spend",
            "account_id",
            "timestamp",
            postgresql_include=["estimated_cost"],
            postgresql_where=text(
                "action_type = 'model_gateway' AND "
                "((meta_data ->> 'purpose') IS NULL OR "
                "(meta_data ->> 'purpose') <> 'replay_validation')"
            ),
        ),
        # Gateway totals per account and window: Spend and Gateway traffic
        # summaries and the per-model, per-flow and per-day breakdowns.
        # Covering + partial on the exact filter of
        # exclude_replay_usage_condition, so those aggregates are index-only
        # scans and never touch the wide meta_data column in the heap (#1583).
        # Index-only for the account-wide window: an extra filter on a column
        # not carried here (principal, API key, session, execution, is_retry)
        # makes it a plain index scan with heap reads.
        Index(
            "ix_api_usage_gateway_totals",
            "account_id",
            "timestamp",
            postgresql_include=GATEWAY_TOTALS_INCLUDE,
            postgresql_where=text(
                "action_type = 'model_gateway' AND "
                "((meta_data ->> 'purpose') IS NULL OR "
                "(meta_data ->> 'purpose') <> 'replay_validation')"
            ),
        ),
        # Per-model gateway aggregate (Models overview) for the models on the
        # page: same key shape as ix_api_usage_account_model_ts, which the
        # planner picks for ``ai_model_id IN (...)``, but covering, so that
        # path is an index-only scan rather than a heap read per row.
        Index(
            "ix_api_usage_gateway_model_totals",
            "account_id",
            "ai_model_id",
            "timestamp",
            postgresql_include=[
                column
                for column in GATEWAY_TOTALS_INCLUDE
                if column not in ("ai_model_id", "flow_id")
            ],
            postgresql_where=text(
                "action_type = 'model_gateway' AND "
                "((meta_data ->> 'purpose') IS NULL OR "
                "(meta_data ->> 'purpose') <> 'replay_validation')"
            ),
        ),
        # Reporting excludes governance analysis without fetching wide metadata.
        # Old indexes remain for replay-only operational readers during rollout.
        Index(
            "ix_api_usage_customer_totals",
            "account_id",
            "timestamp",
            postgresql_include=GATEWAY_TOTALS_INCLUDE,
            postgresql_where=text(CUSTOMER_GATEWAY_PREDICATE),
        ),
        Index(
            "ix_api_usage_briefing_traffic",
            "account_id",
            "timestamp",
            postgresql_include=[
                "status_code",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "estimated_cost",
                "cache_read_tokens",
                "cache_creation_tokens",
                "cost_source",
                "currency",
                "reasoning_tokens",
            ],
            postgresql_where=text(CUSTOMER_GATEWAY_PREDICATE),
        ),
        Index(
            "ix_api_usage_customer_model_totals",
            "account_id",
            "ai_model_id",
            "timestamp",
            postgresql_include=[
                column
                for column in GATEWAY_TOTALS_INCLUDE
                if column not in ("ai_model_id", "flow_id")
            ],
            postgresql_where=text(CUSTOMER_GATEWAY_PREDICATE),
        ),
        # Per-flow totals check every populated resource link before grouping.
        # Keep the link columns off the shared model and headline indexes.
        Index(
            "ix_api_usage_customer_flow_totals",
            "account_id",
            "timestamp",
            postgresql_include=[
                "id",
                "flow_id",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "estimated_cost",
                "cache_read_tokens",
                "cache_creation_tokens",
                "flow_execution_id",
                "runtime_session_id",
                "runtime_principal_type",
                "runtime_principal_id",
            ],
            postgresql_where=text(CUSTOMER_GATEWAY_PREDICATE),
        ),
        # Spend groups by person, agent, flow and model, their counts and the
        # visibility pass, from the index alone. A large account's month of
        # gateway rows is spread over as many heap pages as it has rows.
        Index(
            "ix_api_usage_spend_groups",
            "account_id",
            "timestamp",
            postgresql_include=[
                "id",
                "user_id",
                "api_key_id",
                "flow_id",
                "flow_execution_id",
                "runtime_session_id",
                "runtime_principal_type",
                "runtime_principal_id",
                "runtime_principal_name",
                "model_alias",
                "estimated_cost",
                "cost_source",
                "total_tokens",
            ],
            postgresql_where=text(CUSTOMER_GATEWAY_PREDICATE),
        ),
        # Spend sessions: the newest-first session key walk and the distinct
        # session count. Without it the planner walked the global timestamp
        # index and filtered every tenant's rows (20261203_session_keys_idx).
        Index(
            "ix_api_usage_customer_session_keys",
            "account_id",
            "timestamp",
            postgresql_ops={"timestamp": "DESC"},
            postgresql_include=["runtime_session_id", "flow_execution_id"],
            postgresql_where=text(
                f"{CUSTOMER_GATEWAY_PREDICATE} AND "
                "(runtime_session_id IS NOT NULL OR flow_execution_id IS NOT NULL)"
            ),
        ),
        Index(
            "ix_api_usage_model_failures",
            "account_id",
            "timestamp",
            postgresql_include=[
                "id",
                "ai_model_id",
                "model_alias",
                "provider_name",
                "status_code",
                "error_class",
            ],
            postgresql_where=text("status_code >= 400"),
        ),
        Index(
            "ix_api_usage_customer_price_gap",
            "account_id",
            "timestamp",
            postgresql_include=["id", "ai_model_id", "model_alias", "provider_name"],
            postgresql_where=text(
                "estimated_cost IS NULL AND total_tokens > 0 AND "
                "cost_source IS DISTINCT FROM 'subscription' AND "
                f"{CUSTOMER_GATEWAY_PREDICATE}"
            ),
        ),
        # Requests priced at exactly $0 outside a subscription, per model
        # identity: the "priced at zero" count of the per-model breakdown
        # (Attention, Overview, Models). Covering and partial on exactly those
        # rows, so the count never walks the subscription zeros, which
        # outnumber them by orders of magnitude (20270223_zero_status).
        Index(
            "ix_api_usage_customer_zero_status",
            "account_id",
            "timestamp",
            postgresql_include=[
                "ai_model_id",
                "model_alias",
                "provider_name",
                "status_code",
            ],
            postgresql_where=text(
                f"{CUSTOMER_GATEWAY_PREDICATE} AND "
                "estimated_cost = 0 AND total_tokens > 0 AND "
                "cost_source IS DISTINCT FROM 'subscription'"
            ),
        ),
        # Subscription-billed gateway rows (Spend subscription block). Not a
        # covering index: on an account that routes subscriptions through the
        # gateway these are most of the traffic, so only read it for a bounded
        # window. Without it the block was a sequential scan of the table.
        Index(
            "ix_api_usage_gateway_subscription",
            "account_id",
            "timestamp",
            postgresql_where=text(
                "action_type = 'model_gateway' AND cost_source = 'subscription'"
            ),
        ),
        # The agents list reads subscription totals once per principal. The
        # account-wide subscription index cannot narrow that LATERAL lookup,
        # while the general principal index must visit every gateway row and
        # filter cost_source from the heap.
        Index(
            "ix_api_usage_principal_subscription",
            "account_id",
            "runtime_principal_type",
            "runtime_principal_id",
            "timestamp",
            postgresql_where=text(
                "action_type = 'model_gateway' AND cost_source = 'subscription'"
            ),
        ),
        # Latest rate-limit header snapshot per (provider, model): a skip
        # scan walks one entry per pair instead of every gateway row of the
        # account's history (#1582). NULL names are coalesced so the pairs
        # are an index range.
        Index(
            "ix_api_usage_rate_limit_snapshot",
            "account_id",
            text("(COALESCE(provider_name, ''))"),
            text("(COALESCE(model_alias, ''))"),
            "timestamp",
            postgresql_ops={"timestamp": "DESC"},
            postgresql_where=text(
                "action_type = 'model_gateway' AND "
                "(meta_data ->> 'rate_limit') IS NOT NULL AND "
                "((meta_data ->> 'purpose') IS NULL OR "
                "(meta_data ->> 'purpose') <> 'replay_validation')"
            ),
        ),
        Index(
            "ix_api_usage_rate_limited",
            "account_id",
            "timestamp",
            postgresql_where=text("status_code = 429"),
        ),
        # Imported-usage dedupe is enforced at the DB level: concurrent
        # imports of the same event race past the application-level
        # existence check under READ COMMITTED, so uniqueness of the
        # fingerprint per account is the source of truth. NULL fingerprints
        # are distinct, so fingerprint-less rows never conflict.
        Index(
            "ix_api_usage_imported_fingerprint_uniq",
            "account_id",
            text("(meta_data->>'import_fingerprint')"),
            unique=True,
            postgresql_where=text("action_type = 'imported_usage'"),
        ),
        # OTLP telemetry ingest (#1412). Gateway rows are matched to client
        # telemetry by the client's x-client-request-id (recorded in
        # meta_data) or by upstream_request_id; OTLP-created rows are found
        # by the same ids when a late gateway row supersedes them.
        Index(
            "ix_api_usage_account_upstream_request_id",
            "account_id",
            "upstream_request_id",
            postgresql_where=text("upstream_request_id IS NOT NULL"),
        ),
        Index(
            "ix_api_usage_gateway_client_request_id",
            "account_id",
            text("(meta_data->>'client_request_id')"),
            postgresql_where=text(
                "action_type = 'model_gateway' "
                "AND meta_data->>'client_request_id' IS NOT NULL"
            ),
        ),
        Index(
            "ix_api_usage_otlp_client_request_id",
            "account_id",
            text("(meta_data->>'otlp_client_request_id')"),
            postgresql_where=text(
                "action_type = 'imported_usage' "
                "AND meta_data->>'otlp_client_request_id' IS NOT NULL"
            ),
        ),
        Index(
            "ix_api_usage_otlp_request_id",
            "account_id",
            text("(meta_data->>'otlp_request_id')"),
            postgresql_where=text(
                "action_type = 'imported_usage' "
                "AND meta_data->>'otlp_request_id' IS NOT NULL"
            ),
        ),
        # Conversation rollup for imported usage: a partial index scoped to
        # imported rows keeps the gateway hot path unaffected while making
        # per-thread aggregation indexable.
        Index(
            "ix_api_usage_imported_conversation",
            "account_id",
            "conversation_id",
            postgresql_where=text(
                "action_type = 'imported_usage' AND conversation_id IS NOT NULL"
            ),
        ),
    )

    def __repr__(self) -> str:
        """Return a string representation of the usage record.

        Returns:
            String representation of the usage record.
        """
        return f"<ApiUsage {self.method} {self.endpoint} by user {self.user_id} at {self.timestamp}>"
