import uuid
from typing import Any, Dict, Optional
from sqlalchemy import (  # Added JSON
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    JSON,
    cast,
    event,
    func,
    text,
    UniqueConstraint,
)
from sqlalchemy import inspect as sa_inspect

from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH, UUID
from sqlalchemy.orm import Session, column_property, relationship

from preloop.models.db.encrypted_types import SecretFieldsJSON

from .base import Base


class Flow(Base):
    __tablename__ = "flow"
    __table_args__ = (
        UniqueConstraint("account_id", "chat_alias", name="uq_flow_chat_alias"),
        # Default flow lists leave retired flows out (work_37).
        Index("ix_flow_account_retired", "account_id", "retired_at"),
    )

    builtin_agent = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    chat_alias = Column(String(40), nullable=True)

    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    icon = Column(String, nullable=True)
    # For tracker triggers: source = tracker_id, type = event_type
    # For webhook triggers: source = 'webhook', type = 'webhook'
    trigger_event_source = Column(String, nullable=True)
    # Event types that trigger this flow (e.g., ['pull_request_created', 'pull_request_updated'])
    trigger_event_types = Column(ARRAY(String), nullable=True, default=None)
    # Organization to scope trigger
    trigger_organization_id = Column(String, nullable=True)
    # Project IDs that can trigger this flow (empty = all projects in org)
    trigger_project_ids = Column(ARRAY(String), nullable=True, default=None)
    review_grant = Column(JSONB, nullable=True)
    trigger_config = Column(JSON, nullable=True)  # Changed from JSONB
    # Webhook-specific configuration
    # Structure: {
    #     "webhook_secret": str - secret token for authenticating webhook requests
    # }
    webhook_config = Column(
        SecretFieldsJSON("webhook_secret"), nullable=True, default=None
    )
    # Nullable metadata only: existing credentials retain their stored values.
    webhook_secret_rotated_at = Column(DateTime(timezone=True), nullable=True)
    # Schedule-specific configuration (for trigger_event_source == 'schedule')
    # Discriminated on "type" (see schemas.flow.ScheduleConfig):
    #   {"type": "cron", "expr": "0 6 * * 1-5", "timezone": "Europe/Athens"}
    #   {"type": "interval", "every": 30, "unit": "minutes", "timezone": ...}
    #   {"type": "daily", "at": "06:30", "timezone": ...}
    #   {"type": "weekly", "days": ["mon", "fri"], "at": "09:00", "timezone": ...}
    # Legacy rows may lack "type" and use {"cron": ..., "timezone": ...}.
    schedule_config = Column(JSON, nullable=True, default=None)
    prompt_template = Column(Text, nullable=False)
    # Blocking review rules for the Pull Request Reviewer. Same content as
    # .preloop/review-policy.md, for a repository that cannot commit that
    # file. Injected as {{flow.review_instructions}}. NULL means unset.
    review_instructions = Column(Text, nullable=True)
    ai_model_id = Column(
        UUID(as_uuid=True),
        ForeignKey("ai_model.id", deferrable=True, initially="IMMEDIATE"),
        nullable=True,
    )
    agent_type = Column(String, nullable=False, default="openhands")
    agent_config = Column(JSON, nullable=False)  # Changed from JSONB
    # The model a forced model delete took from this flow, computed in SQL so
    # list reads can flag the flow without loading the agent configuration.
    orphaned_model_id = column_property(
        agent_config.op("->")("orphaned_model").op("->>")("id")
    )
    # Match deleted targets against the current policy so editing/removing a
    # reference clears its warning. Build only the selection fields as JSONB;
    # never cast the whole agent configuration (which can contain large payloads).
    # Lists load only the resulting scalar.
    orphaned_routing_model_id = column_property(
        func.jsonb_path_query_first(
            func.jsonb_build_object(
                "deleted",
                agent_config.op("->")("orphaned_model_ids"),
                "routed",
                agent_config.op("->")("model_routing").op("->")("rules"),
                "labels",
                agent_config.op("->")("model_by_label"),
                "retry_enabled",
                agent_config.op("->")("retry_on_no_progress").op("->")("enabled"),
                "retry_id",
                agent_config.op("->")("retry_on_no_progress").op("->")("ai_model_id"),
            ),
            cast(
                "$.deleted[*] ? ("
                "@ == $.routed[*].ai_model_id || @ == $.labels[*].ai_model_id || "
                "($.retry_enabled == true && @ == $.retry_id))",
                JSONPATH,
            ),
        ).op("#>>")(cast([], ARRAY(Text)))
    )
    allowed_mcp_servers = Column(
        JSON,
        nullable=False,
        default=[],  # Changed from JSONB
    )  # Assuming JSON Array of strings
    allowed_mcp_tools = Column(
        JSON,
        nullable=False,
        default=[],  # Changed from JSONB
    )  # Assuming JSON Array of objects

    # Delegation allowlist: which flows an execution of this flow is permitted
    # to run, with a per entry ceiling. NULL or [] means no delegation, so a
    # flow that has the delegation tool enabled but no allowlist can call
    # nothing at all. Nothing enforces this yet (issue #627 is the column).
    # It is a column rather than a field on the api key context an execution
    # carries because that context is minted at launch: an allowlist read from
    # it could not be revoked by an operator while a run is in flight.
    # Structure (see schemas.flow.CallableFlowEntry):
    # [
    #     {
    #         "flow": str - slug or name of a flow in this account,
    #         "max_children": int > 0 (optional) - children per execution,
    #         "max_usd_per_child": float > 0 (optional) - USD ceiling per child,
    #         "allow_self": bool - explicit opt in to a self reference
    #     }
    # ]
    callable_flows = Column(JSON, nullable=True, default=None)

    # Git clone configuration for flows that need source code
    # Structure: {
    #     "enabled": bool,
    #     "repositories": [
    #         {
    #             "tracker_id": str,
    #             "project_id": str (optional),
    #             "repository_url": str (optional - uses project's default if not specified),
    #             "clone_path": str (relative path where to clone, default: "workspace"),
    #             "branch": str (optional - branch to clone, for backwards compatibility)
    #         }
    #     ],
    #     "git_user_name": str (default: "Preloop"),
    #     "git_user_email": str (default: "git@preloop.ai"),
    #     "source_branch": str (base branch, default: the trigger branch, then the
    #         repository default branch),
    #     "target_branch": str (branch to create for commits, optional - auto-generated if empty),
    #     "create_pull_request": bool (create PR/MR after commits, default: False),
    #     "pull_request_title": str (optional - title for PR/MR),
    #     "pull_request_description": str (optional - description for PR/MR)
    # }
    git_clone_config = Column(JSON, nullable=True, default=None)
    # Just the publication mode, computed in SQL, so list reads can tell a
    # read-only review flow apart without loading the whole clone config.
    # Deferred: only queries that name it (the flow summaries) select it.
    publication_mode = column_property(
        git_clone_config.op("->>")("publication_mode"), deferred=True
    )

    # Custom commands to run before agent starts (admin-only feature)
    # Security: Only users with is_superuser=True can configure this
    # Structure: {
    #     "enabled": bool,
    #     "commands": List[str] - list of shell commands to execute
    # }
    custom_commands = Column(JSON, nullable=True, default=None)

    is_preset = Column(Boolean, default=False, nullable=False)
    is_enabled = Column(Boolean, default=True, nullable=False)
    account_id = Column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # User who created the flow. Hosted executions of this flow may use a
    # subscription-OAuth model only when this user owns the subscription and
    # opted in (``AIModel.owner_flow_use_user_id``). NULL: no recorded owner.
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Template tracking for flows cloned from presets
    # Allows auto-updating non-customized flows when presets change
    source_preset_id = Column(
        UUID(as_uuid=True),
        ForeignKey("flow.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Hash of the original prompt_template when cloned (for detecting changes)
    source_prompt_hash = Column(String(32), nullable=True)
    # Hash of the original allowed_mcp_tools when cloned
    source_tools_hash = Column(String(32), nullable=True)
    # Flags indicating if user customized these fields (prevents auto-update)
    prompt_customized = Column(Boolean, default=False, nullable=False)
    tools_customized = Column(Boolean, default=False, nullable=False)
    # Flag indicating if a newer preset version is available (for notifications)
    preset_update_available = Column(Boolean, default=False, nullable=False)
    # When set, executions lease to a matching self-hosted runner (id, name,
    # or label). The literal "server" opts into the hosted executor. NULL
    # inherits account.default_runner_pool, then any online private runner.
    runner_pool = Column(String(200), nullable=True)
    # Wall-clock budget for one execution of this flow, in seconds. NULL means
    # the global default (FLOW_EXECUTION_MAX_WAIT_SECONDS). A review flow that
    # should finish in minutes and a nightly audit that legitimately runs for
    # hours cannot share one ceiling: with a single global value, "stuck" and
    # "genuinely long" produce the same timeout row.
    timeout_seconds = Column(Integer, nullable=True)
    # How long a human has to answer an approval or question raised by an
    # execution of this flow, in seconds. NULL falls back to the approval
    # workflow's timeout and then to the deployment default (300s). A flow
    # whose questions are compliance decisions (a CRA waiver, a release
    # sign-off) sets days here: while the request is outstanding the run is
    # parked, so a long window costs nothing but calendar time.
    approval_window_seconds = Column(Integer, nullable=True)
    # Terminal-path notifications. NULL means no tracker comments.
    # Failed executions always surface as console attention items.
    # Shape:
    # {
    #     "on_failure": {
    #         "alert_after_consecutive_failures": int,  # unset -> default 3
    #     },
    #     "on_success": {
    #         "comment_on_trigger_issue": bool,
    #     },
    # }
    # The on_failure consecutive-failure alert is a safety net that runs for
    # every flow whether or not the notifications blob is set; the other
    # on_failure keys (comment_on_trigger_issue, attention_item) are ignored.
    # The column is JSONB, so there is nothing to migrate.
    notifications = Column(JSONB, nullable=True, default=None)
    # Optional JSON Schema (draft 2020-12) for the agent's result.json
    # (#868). When set and validate_result is on, a captured document that
    # does not conform fails the run with result_schema_invalid.
    result_schema = Column(JSONB, nullable=True, default=None)
    # Deterministic pre-check (#2541): read-only tracker checks evaluated on
    # the server before an execution is dispatched. NULL means no pre-check.
    # Shape: schemas.flow.FlowPrecheck. A configuration column, so a change
    # bumps config_revision.
    precheck = Column(JSONB, nullable=True, default=None)
    validate_result = Column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Configuration revision (#2375): starts at 1 and increases by one in the
    # same flush as any change to a configuration column (see
    # NON_CONFIGURATION_COLUMNS and _bump_config_revision below). Conditional
    # writes compare it under the row lock; executions record it at creation.
    # updated_at is not used for this: it also moves on non-configuration
    # writes (preset notices) and has no ordering guarantee between replicas.
    config_revision = Column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    # Retirement (work_37): a retired flow is paused and refused by every
    # start path; its runs and references are kept. Both columns are
    # configuration, so retiring or restoring bumps config_revision and a
    # selection previewed before the change sees it as changed.
    retired_at = Column(DateTime(timezone=True), nullable=True)
    retired_by = Column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL", name="fk_flow_retired_by"),
        nullable=True,
    )

    ai_model = relationship("AIModel", back_populates="flows")
    account = relationship("Account", back_populates="flows", foreign_keys=[account_id])
    executions = relationship(
        "FlowExecution", back_populates="flow", cascade="all, delete-orphan"
    )

    @property
    def ai_model_name(self) -> Optional[str]:
        return self.ai_model.name if self.ai_model else None

    @property
    def model_health(self) -> Optional[Dict[str, Optional[str]]]:
        """Report deleted configured models or the default model's credential error.

        ``missing`` when a delete removed the default model or a still-configured
        routing, label or enabled retry target; ``error`` when the default
        model's credential failed (``credentials_status: error``), with its error
        code; ``ok`` otherwise. ``None`` without a default or known missing target.
        """
        if self.orphaned_routing_model_id:
            return {
                "status": "missing",
                "code": "model_deleted",
                "model_id": self.orphaned_routing_model_id,
            }
        model = self.ai_model
        if model is None:
            if self.ai_model_id is None and self.orphaned_model_id:
                return {
                    "status": "missing",
                    "code": "model_deleted",
                    "model_id": self.orphaned_model_id,
                }
            return None
        if model.credentials_status == "error":
            return {
                "status": "error",
                "code": model.credentials_last_error_code,
                "model_id": str(model.id),
            }
        return {"status": "ok", "code": None, "model_id": str(model.id)}

    def __repr__(self) -> str:
        return f"<Flow(id={self.id}, name='{self.name}')>"


# Columns whose change is bookkeeping, not configuration: they never move
# config_revision. Every other column of the flow row is configuration, so a
# column added later is covered by default.
NON_CONFIGURATION_COLUMNS = frozenset(
    {
        "id",
        "created_at",
        "updated_at",
        "config_revision",
        # Operator authority is rechecked independently on each review call.
        "review_grant",
        # Preset sync bookkeeping: the "an update is available" notice, the
        # hashes it compares and the customization markers derived from them.
        # The content they describe (prompt, tools) is configuration.
        "preset_update_available",
        "source_prompt_hash",
        "source_tools_hash",
        "prompt_customized",
        "tools_customized",
        # Set together with a webhook secret change, which itself bumps.
        "webhook_secret_rotated_at",
    }
)


def configuration_changed(flow: Flow) -> bool:
    """Report whether a pending flush changes a configuration column's value.

    An assignment of the value already stored is not a change, so a write
    that resends the current configuration keeps the revision.

    Args:
        flow: A persistent flow in the session.

    Returns:
        True when at least one configuration column will change.
    """
    state = sa_inspect(flow)
    for attr in state.mapper.column_attrs:
        if attr.key in NON_CONFIGURATION_COLUMNS:
            continue
        history = state.attrs[attr.key].history
        if not history.added:
            continue
        if not history.deleted or [_comparable(v) for v in history.added] != [
            _comparable(v) for v in history.deleted
        ]:
            return True
    return False


def _comparable(value: Any) -> Any:
    """Compare ids by value, also inside lists and dicts.

    Writers assign ids as str or UUID (for example ``trigger_project_ids``
    arrives as UUIDs and is stored as strings), so both spellings of the
    same id are the same value.
    """
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_comparable(item) for item in value]
    if isinstance(value, dict):
        return {key: _comparable(item) for key, item in value.items()}
    return value


@event.listens_for(Session, "before_flush")
def _bump_config_revision(session: Session, flush_context: Any, instances: Any) -> None:
    """Increase config_revision in the same flush as a configuration change.

    The increment is written as ``config_revision + 1`` in the UPDATE, so it
    is relative to the stored row even for a writer that did not lock it.
    """
    for obj in session.dirty:
        if not isinstance(obj, Flow) or not configuration_changed(obj):
            continue
        if sa_inspect(obj).attrs.config_revision.history.added:
            continue  # already bumped (or set explicitly) in this flush
        obj.config_revision = Flow.config_revision + 1
