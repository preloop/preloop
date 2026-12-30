"""Owner-only admission shared by the console, controller, MCP and gateway."""

import logging
import os
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from preloop.api.auth.jwt import decode_token
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    agent_reservation,
    agent_settings,
    console_preference,
    crud_account,
    crud_account_halt,
    crud_ai_model,
    crud_flow,
    crud_user,
    crud_user_role,
    flow_conversation,
)
from preloop.plugins.account_hooks import (
    ACTION_FLOW_RUN,
    VISIBLE_AI_MODEL,
    VISIBLE_FLOW,
    AuthorizationContext,
    authorize,
    filter_viewable,
)
from preloop.services.action_catalogue import definitions
from preloop.services.agent_holds import digest
from preloop.services.kill_switch import halted_scopes
from preloop.services.model_runtime_resolver import effective_gateway_alias
from preloop.tools.builtin_defs import COMPANIONS, FIND_OPERATIONS
from preloop.utils.permissions import user_holds_permission
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TOOLS = ("preloop_find_operations", "preloop_call", "preloop_code_mode")
AGENT = "preloop_agent"


def instance_enabled() -> bool:
    """An absent or unrecognized operator flag never opts in."""
    return os.getenv("PRELOOP_AGENT", "").lower() in {"true", "1", "on", "yes"}


def private_rollout() -> bool:
    """Use private conversation checks independently of ordinary flow access."""
    return os.getenv("PRELOOP_AGENT_ROLLOUT") in {"all", "selected"}


def personal(user: models.User) -> bool:
    """The console identity cannot be inherited by automation or delegation."""
    return not any(
        getattr(user, key, None)
        for key in (
            "_auth_api_key",
            "_auth_cli_session",
            "_auth_bound_channel_action",
            "_auth_impersonated",
        )
    )


def human(user: models.User, authorization: str) -> str:
    """Accept only the existing human session, never a runtime or delegated token."""
    from preloop.utils.permissions import current_mutation

    token = authorization.removeprefix("Bearer ")
    if not personal(user) or current_mutation.get(None) or token.count(".") != 2:
        raise HTTPException(403, "Use your own signed-in console session.")
    data = decode_token(token)
    if (
        data.sub != str(user.id)
        or data.refresh
        or not data.exp
        or any(
            data.claims.get(key)
            for key in (
                "purpose",
                "impersonated_by",
                "agent_id",
                "flow_execution_id",
                "client_id",
            )
        )
    ):
        raise HTTPException(403, "Only a person can do this in the console.")
    return token


# Who pays for a turn's model calls: the deployment, for a built-in model or
# one on the server's own cloud identity, or the account's own key.
DEPLOYMENT = "deployment"
ACCOUNT = "account"
# Starting amount per person per day until an account admin sets one, for
# what the deployment pays. A model on the account's own key has no amount.
STARTING_CAP = Decimal("1.00")


def default_cap(payer: str | None = None) -> Decimal | None:
    """Return the amount a person starts with before an admin sets one.

    Args:
        payer: ``DEPLOYMENT`` or ``ACCOUNT``, who pays for the default
            model, or None when there is no model.

    Returns:
        The account's amount for what the deployment pays: the operator's
        ``PRELOOP_AGENT_DAILY_USD`` when it is set, and then only if it is a
        usable positive amount, or else the starting amount when the
        deployment pays for the default model. A model on the account's own
        key adds no amount of its own, and none is ever applied to it:
        ``eligibility`` and the gateway cap only what the deployment pays.
    """
    configured = os.getenv("PRELOOP_AGENT_DAILY_USD")
    if configured is None:
        return STARTING_CAP if payer == DEPLOYMENT else None
    try:
        cap = Decimal(configured)
        if (
            cap.is_finite()
            and 0 < cap < 10**10
            and cap == cap.quantize(Decimal("0.00000001"))
        ):
            return cap
    except InvalidOperation:
        pass
    return None


def _model_problem(db: Session, user: models.User, model: models.AIModel) -> str | None:
    """Name the first reason the agent cannot run this model.

    A model needs a price and known token limits only when the deployment pays:
    a built-in one, or one on the server's own cloud identity. They have no use
    for a model on the account's own key.

    Args:
        db: Database session.
        user: The person who would own the conversation.
        model: A default already selected for that person.

    Returns:
        A short reason code, or None when the agent can use the model.
    """
    from preloop.services.model_gateway_budget_enforcer import (
        maximum_agent_cost,
        pays_for_own_model,
    )
    from preloop.services.pricing_overrides import resolve_pricing_override

    alias = effective_gateway_alias(model)
    if not alias:
        return "no_alias"
    if model.runner_id:
        return "runner_hosted"
    if model.is_principal_bound_oauth:
        return "personal_sign_in"
    if not model.has_api_key:
        return "no_key"
    if model.credentials_rejected:
        return "credentials_rejected"
    if pays_for_own_model(model, user.account_id):
        return None
    override = None
    if model.account_id is not None:
        override = resolve_pricing_override(
            db, account_id=user.account_id, ai_model=model, requested_alias=alias
        )
    try:
        maximum_agent_cost(model, {}, dict(override) if override else None)
    except ValueError:
        return "unpriced"
    return None


def _opening_cost(
    db: Session, user: models.User, model: models.AIModel, message: str = ""
) -> Decimal:
    """The most the first request of a conversation can cost on this model."""
    from preloop.services.model_gateway_budget_enforcer import opening_agent_cost
    from preloop.services.pricing_overrides import resolve_pricing_override

    override = None
    if model.account_id is not None:
        override = resolve_pricing_override(
            db,
            account_id=user.account_id,
            ai_model=model,
            requested_alias=effective_gateway_alias(model),
        )
    return opening_agent_cost(
        model, dict(override) if override else None, message=message
    )


def _status(problem: str | None) -> str:
    """Project a reason code onto the coarser public model status."""
    if problem is None:
        return "ready"
    return "unpriced" if problem == "unpriced" else "incompatible"


def _built_in_default(
    db: Session, user: models.User, rows: list[models.AIModel]
) -> tuple[models.AIModel | None, str]:
    """Resolve the deployment's one available, priced and unshadowed default."""
    from preloop.services.built_in_models import is_available_built_in_model
    from preloop.services.hosted_spend_guard import hosted_model_selectable

    found = [m for m in rows if m.account_id is None and is_available_built_in_model(m)]
    if len(found) != 1:
        return None, "ambiguous" if found else "missing"
    model = found[0]
    if not hosted_model_selectable(model):
        return None, "unpriced"
    # The gateway resolves an alias to the account's own (or shared) model
    # before a built-in one. A shadowed built-in would be routed to that
    # other model, which the reservation pin then refuses, so it is never
    # offered and never booked in its place.
    alias = effective_gateway_alias(model)
    if any(
        m.account_id is not None and effective_gateway_alias(m) == alias
        for m in crud_ai_model.get_selectable_for_account(
            db, account_id=user.account_id, include_built_in=False
        )
    ):
        return None, "incompatible"
    status = _status(_model_problem(db, user, model))
    return (model if status == "ready" else None), status


def choose_model(
    db: Session, user: models.User
) -> tuple[models.AIModel | None, str, str | None]:
    """Resolve the agent's model without provider I/O.

    The account's own default wins whenever the agent can use it. Otherwise the
    deployment's built-in default serves the turn, and the reason the account's
    own default was passed over is returned so the choice is never silent.

    Args:
        db: Database session.
        user: The person who would own the conversation.

    Returns:
        The model or None, its status, and why the account's own default was
        passed over (only when the built-in model replaces it).
    """
    from preloop.services.built_in_models import built_in_models_enabled

    ctx = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    if (
        not user_holds_permission(db, user, "view_ai_models")
        or not authorize(ctx, "view_ai_models").allowed
    ):
        return None, "inaccessible", None
    built_in = built_in_models_enabled()
    rows = [
        m
        for m in crud_ai_model.get_selectable_for_account(
            db, account_id=user.account_id, include_built_in=built_in
        )
        if m.is_default and m.model_kind == "llm"
    ]
    own = [m for m in rows if m.account_id == user.account_id]
    if not own:
        if not built_in:
            return None, "missing", None
        return (*_built_in_default(db, user, rows), None)
    visible = list(filter_viewable(db, user, VISIBLE_AI_MODEL, own))
    problem: str | None
    # A shared host must have one account-wide binding even if different
    # members can each see only one of several defaults.
    if len(visible) > 1 or (private_rollout() and len(own) > 1):
        problem, status = "ambiguous", "ambiguous"
    elif not visible:
        problem, status = "hidden", "missing"
    else:
        problem = _model_problem(db, user, visible[0])
        status = _status(problem)
        if problem is None:
            return visible[0], status, None
    if built_in:
        model, _ = _built_in_default(db, user, rows)
        if model is not None:
            return model, "ready", problem
    return None, status, None


def default_model(db: Session, user: models.User) -> tuple[models.AIModel | None, str]:
    """Resolve the usable own default, else the built-in one, with its status."""
    model, status, _ = choose_model(db, user)
    return model, status


def account_included(account_id: UUID | str) -> bool:
    """Whether the rollout covers this account's owners and administrators."""
    cohort = os.getenv("PRELOOP_AGENT_ROLLOUT", "internal")
    if cohort == "opt-in":
        return str(account_id) in os.getenv("PRELOOP_AGENT_ACCOUNTS", "").split(",")
    return cohort in {"admins", "selected"}


def rollout(db: Session, user: models.User) -> bool:
    """Use explicit membership roles even in installations with permissive OSS defaults."""
    account = crud_account.get(db, id=user.account_id)
    if not account or not account.is_active or not user.is_active:
        return False
    cohort = os.getenv("PRELOOP_AGENT_ROLLOUT", "internal")
    if cohort == "all":
        return True
    if cohort == "selected":
        # User.id is the UUID primary key of one account membership. Compare
        # its canonical form directly so malformed entries never match.
        entries = os.getenv("PRELOOP_AGENT_USER_IDS", "").split(",")
        if isinstance(user.id, UUID) and any(
            str(user.id) == item.strip() for item in entries
        ):
            return True
    if cohort == "internal":
        return user.is_superuser is True
    if not account_included(account.id):
        return False
    return _administrator(db, user, account)


def _administrator(db: Session, user: models.User, account: models.Account) -> bool:
    """Keep control of account policy with the original administrator cohort."""
    return bool(
        user.is_superuser
        or account.primary_user_id == user.id
        or any(
            role.is_system_role
            and role.name in {"owner", "admin"}
            and role.account_id in (None, account.id)
            for role in crud_user_role.get_user_roles(db, user_id=user.id)
        )
    )


def new_console(db: Session, user: models.User) -> bool:
    """Check the persisted choice, independently of any client-provided flag."""
    frame = console_preference.get(db, user).frame
    return bool(frame and frame.new_console is True)


def _readable_history(
    db: Session, user: models.User, flow: models.Flow | None
) -> UUID | None:
    """Apply both endpoint permissions and resource policy to the bound host."""
    if not flow or not flow.builtin_agent or flow.account_id != user.account_id:
        return None
    ctx = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    for permission in ("view_flows", "view_runtime_sessions"):
        if (
            not user_holds_permission(db, user, permission)
            or not authorize(ctx, permission, None).allowed
        ):
            return None
    if not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        return None
    return flow.id


def history_flow_id(db: Session, user: models.User) -> UUID | None:
    """Resolve the current reader's private host without model or budget lookups."""
    if not instance_enabled() or not personal(user) or not new_console(db, user):
        return None
    policy = agent_settings.get(db, user.account_id)
    # Account disablement stops new turns. Existing records keep the same
    # read policy as the agent panel until the person or instance opts out.
    if not policy or not policy.flow_id or not rollout(db, user):
        return None
    flow = crud_flow.get(
        db, id=policy.flow_id, account_id=user.account_id, include_builtin=True
    )
    return _readable_history(db, user, flow)


def eligibility(
    db: Session, user: models.User, *, lock: bool = False
) -> dict[str, Any]:
    """Project current controls and remaining spend for this account membership."""
    policy = agent_settings.get(db, user.account_id, lock=lock)
    default_on = os.getenv("PRELOOP_AGENT_DEFAULT_ON", "").lower() in {
        "true",
        "1",
        "on",
        "yes",
    }
    enabled = policy.enabled if policy else default_on
    flag = instance_enabled()
    from preloop.services import contribution_app

    offered = contribution_app.enabled()
    chosen = bool(policy and policy.publish)
    frame = new_console(db, user)
    member = frame and personal(user) and rollout(db, user)
    model, model_status, fallback_reason = (
        choose_model(db, user)
        if frame and flag and member
        else (None, "unavailable", None)
    )
    flow = (
        crud_flow.get(
            db, id=policy.flow_id, account_id=user.account_id, include_builtin=True
        )
        if policy and policy.flow_id
        else None
    )
    source = (
        None if model is None else "built_in" if model.account_id is None else "own"
    )
    # The cap limits what the deployment pays. It has no meaning while the
    # account's own key serves the conversation.
    from preloop.services.model_gateway_budget_enforcer import pays_for_own_model

    capped = model is None or not pays_for_own_model(model, user.account_id)
    payer = None if model is None else DEPLOYMENT if capped else ACCOUNT
    cap = policy.daily_usd if policy else default_cap(payer)
    now = datetime.now(UTC)
    # Confirmed spend and the worst case still held by running requests.
    spent, reserved = (
        agent_reservation.day_totals(db, user.account_id, user.id, now)
        if cap and capped
        else (Decimal(0), Decimal(0))
    )
    remaining = max(Decimal(0), cap - spent - reserved) if cap and capped else None
    from preloop.services.agent_plans import direct_writes_enabled

    direct = direct_writes_enabled()
    tools = policy.tools if policy else list(TOOLS)
    from preloop.models.crud import tool_sets

    effective = []
    if flag and member:
        try:
            surface = tool_sets.resolve(
                db, user.account_id, None, None, user_id=user.id
            )
            effective = [
                name
                for name in (*TOOLS, *COMPANIONS)
                if surface is None or surface.allows(None, name)
            ]
        except LookupError:
            effective = []
    actions = definitions().actions
    held = policy.held if policy else [a.id for a in actions if a.held_for_agent]
    authority = AuthorizationContext(account_id=user.account_id, db=db, user=user)

    def allowed(permission: str) -> bool:
        """Combine current permissions with deployment-specific authorization."""
        return (
            user_holds_permission(db, user, permission)
            and authorize(authority, permission, None).allowed
        )

    model_id = model.id if model else None
    stopped = bool(
        crud_account_halt.active_scopes(db, account_id=user.account_id)
        or halted_scopes(db, user.account_id)
    )
    private = private_rollout()
    account = crud_account.get(db, id=user.account_id)
    admin = (
        flag
        and member
        and (not private or (account is not None and _administrator(db, user, account)))
    )
    can_manage = admin and allowed("manage_account")
    can_rules = admin and allowed("manage_policies")
    # A rule edit can persist an enabled policy before the first Send.
    # Once present, that policy takes precedence over the instance default.
    needs_host = enabled and (not policy or not policy.flow_id)
    needs_model = bool(flow and flow.ai_model_id != model_id)
    reason = "available"
    cap_resets_at = None
    opening = Decimal(0)
    if not flag:
        reason = "instance_off"
    elif not frame:
        reason = "old_console"
    elif not member:
        # Someone here may already use it, so do not say the account cannot.
        reason = "admins_only" if account_included(user.account_id) else "rollout"
    elif stopped:
        reason = "emergency_stop"
    elif not enabled:
        reason = "account_off"
    elif not model:
        reason = "no_model"
    elif not settings.flow_artifact_direct_upload or (
        not needs_host
        and (
            not flow
            or not flow.builtin_agent
            or not flow.is_enabled
            or (needs_model and not private)
            or flow.agent_type != "opencode"
            or not flow.agent_config.get("management_only")
        )
    ):
        reason = "host_unavailable"
    elif not private and (
        not allowed("view_runtime_sessions")
        or not allowed("view_flows")
        or not allowed("execute_flows")
        or (
            flow
            and (
                not filter_viewable(db, user, VISIBLE_FLOW, [flow])
                or not authorize(authority, ACTION_FLOW_RUN, flow).allowed
            )
        )
    ):
        reason = "no_access"
    elif capped and not cap:
        reason = "cap_missing"
    elif (
        cap
        and remaining is not None
        and remaining < (opening := _opening_cost(db, user, model))
    ):
        # Ask before Send whether the day can still hold one request.
        reason = "daily_cap"
        if spent and cap - spent < opening <= cap:
            cap_resets_at = datetime.combine(
                now.date() + timedelta(days=1), time.min, UTC
            )
    history = _readable_history(db, user, flow) if flag and member else None
    return dict(
        account=account.organization_name if account else "",
        can_view=frame and member and allowed("view_agents"),
        can_sessions=member
        and allowed("view_runtime_sessions")
        and (
            not private or history is not None or (not flow and allowed("view_flows"))
        ),
        can_end=frame and member and allowed("execute_flows"),
        can_audit=frame and member and allowed("view_audit_logs"),
        can_cost=frame and member and allowed("view_cost"),
        can_decisions=frame and member and allowed("view_approvals"),
        can_pause="preloop_call" in effective
        and allowed("edit_flows")
        and allowed("view_flows"),
        can_invite="preloop_call" in effective
        and allowed("invite_users")
        and allowed("view_users"),
        available=reason == "available",
        reason=reason,
        instance_enabled=flag,
        enabled=enabled and frame and member,
        rollout=member,
        stopped=stopped,
        model=model.name if model else None,
        model_id=model_id,
        model_status=model_status,
        model_changed=reason == "available" and needs_model,
        # Who pays for a turn: the deployment's built-in model draws on the
        # account allowance, the account's own model on its own provider. The
        # gateway's metered reservation stays the authority on the allowance.
        model_source=source,
        # An own model on the server's cloud identity is capped as well.
        model_capped=capped,
        # Why the built-in model replaces the account's own default, if it does.
        model_fallback_reason=fallback_reason,
        effective_tools=[
            name
            for name in effective
            if (FIND_OPERATIONS if name in COMPANIONS else name) in tools
        ],
        daily_usd=cap if member else None,
        remaining_usd=remaining if member else None,
        # Shown apart: money that was spent, and money a running request
        # holds at its worst case until its real cost is known.
        # Never an amount where nothing is counted: the account's own key.
        spent_usd=spent if member and cap and capped else None,
        reserved_usd=reserved if member and cap and capped else None,
        # Set when only a new day makes room. Without it, requests in progress
        # hold the rest, or the limit is below the price of one request.
        cap_resets_at=cap_resets_at,
        # A full day that is only reserved frees up when requests finish.
        limit_cause=(
            None
            if reason != "daily_cap"
            else "reserved"
            if reserved and spent + opening <= (cap or 0)
            else "spent"
        ),
        # Preloop charges nothing for the account's own model, so its amounts
        # are estimates at the configured price.
        estimate=source == "own" and not capped,
        # Off: every change the agent makes waits for a review card.
        direct_writes=direct and member and flag,
        # Publishing to the public Preloop repository under the person's own
        # GitHub name: the operator offers it and the account turned it on.
        publish=bool(offered and chosen and member and flag),
        publish_offered=bool(offered and member and flag),
        publish_enabled=chosen,
        revision=digest(
            [
                str(user.account_id),
                str(user.id),
                policy.revision if policy else 0,
                enabled,
                str(cap),
                str(model_id),
                model_status,
                fallback_reason,
                effective,
                can_manage,
                can_rules,
                flag,
                frame,
                member,
                stopped,
                direct,
                offered,
                chosen,
            ]
        ),
        can_manage=can_manage,
        can_rules=can_rules,
        can_models=frame and allowed("view_ai_models"),
        can_choose_model=frame
        and allowed("view_ai_models")
        and allowed("edit_ai_models"),
        tools=tools if member and flag else [],
        held=held if member and flag else [],
        actions=[
            {"id": a.id, "title": a.title, "default": a.held_for_agent} for a in actions
        ]
        if member and flag
        else [],
        flow_id=(
            flow.id
            if flow and not needs_model and reason in {"daily_cap", "available"}
            else None
        ),
        # Only the panel may use this binding, after checking thread ownership.
        panel_flow_id=flow.id
        if private and flag and member and flow and flow.builtin_agent
        else None,
        history_flow_id=history,
        hosted=settings.flow_artifact_direct_upload,
    )


def initial_policy(user: models.User, state: dict[str, Any]) -> models.AgentSettings:
    """Construct the same initial policy for an admin review and first Send."""
    return models.AgentSettings(
        account_id=user.account_id,
        enabled=state["enabled"],
        daily_usd=state["daily_usd"],
        tools=state["tools"],
        held=state["held"],
        revision=0,
        publish=False,
    )


def _unavailable(state: dict[str, Any]) -> HTTPException:
    """Refuse a turn, in plain words when the day's amount is the reason."""
    if state["reason"] != "daily_cap":
        return HTTPException(403, "Preloop agent unavailable. " + state["reason"])
    if state["cap_resets_at"]:
        return HTTPException(403, flow_conversation.TURN_FAILURES["daily_cap"])
    if state["limit_cause"] == "reserved":
        return HTTPException(403, flow_conversation.TURN_FAILURES["daily_held"])
    return HTTPException(
        403,
        "The daily limit is lower than the price of one request. An account "
        "admin can raise it in the agent settings.",
    )


def reachable(state: dict[str, Any]) -> bool:
    """Whether what the agent already offered still opens.

    A page, a form or a finished step makes no model call, so a full day does
    not close it. The amount is checked last, after every permission.
    """
    return bool(state["available"] or state["reason"] == "daily_cap")


def _next_request_cost(
    db: Session,
    user: models.User,
    row: models.FlowConversation | None,
    model: models.AIModel,
    text: str,
) -> Decimal:
    """Bound the request that carries this message.

    Args:
        db: Database session.
        user: The person who sends the message.
        row: Its conversation, or None for a new one.
        model: The model that answers.
        text: The message.

    Returns:
        The most that request can cost, in USD.

    Raises:
        ValueError: The model has no usable price.
    """
    needed = _opening_cost(db, user, model, text)
    last = agent_reservation.last_maximum(db, row) if row and row.turns else None
    if row and last is not None:
        turn = flow_conversation.messages(db, row.id, after=row.turns - 1, limit=1)
        added = "".join(message.answer for message in turn) + text
        more = _opening_cost(db, user, model, added) - _opening_cost(db, user, model)
        needed = max(needed, last + more)
    return needed


def _short_of(
    db: Session,
    user: models.User,
    row: models.FlowConversation | None,
    state: dict[str, Any],
    text: str,
) -> str | None:
    """Name what stands in the way of the request that carries this message.

    A request sends the whole conversation, so the next one is bounded by at
    least as much as the last one, its answer and the new words. Checking that before Send
    spares a person the wait for a workspace that could only refuse them.
    """
    if state["remaining_usd"] is None or not state["model_capped"]:
        return None
    model = crud_ai_model.get(db, id=state["model_id"])
    if model is None:
        return None
    needed = _next_request_cost(db, user, row, model, text)
    if needed <= state["remaining_usd"]:
        return None
    fits = state["spent_usd"] + needed <= state["daily_usd"]
    return "daily_held" if fits else "daily_cap"


def has_room(
    db: Session,
    user: models.User,
    row: models.FlowConversation | None,
    state: dict[str, Any],
    text: str,
) -> bool:
    """Whether the day can hold the first request for this message."""
    return _short_of(db, user, row, state, text) is None


def allowance_has_room(
    db: Session,
    user: models.User,
    row: models.FlowConversation | None,
    state: dict[str, Any],
    text: str,
) -> bool:
    """Whether a metered allowance can hold a reading and its turn's request.

    A message is read before its turn is admitted, and the reading is paid
    for. Where a deployment meters its built-in models against an allowance,
    a reading whose turn is then refused for that allowance would be charged
    for nothing. The metering service is asked first, when it can answer.
    Its answer is a snapshot: the turn's own reservation stays the authority.

    Args:
        db: Database session.
        user: The person who sends the message.
        row: Its conversation, or None for a new one.
        state: The person's eligibility, as ``eligibility`` returned it.
        text: The message.

    Returns:
        False only when the metering service says the allowance cannot hold
        both requests. True for a model it does not meter, without such a
        service, and when the amount cannot be worked out (the send reports
        that itself).
    """
    from preloop.plugins import get_plugin_manager
    from preloop.services import agent_request
    from preloop.services.model_gateway_budget_enforcer import (
        uses_agent_hosted_tariff,
    )

    model = crud_ai_model.get(db, id=state["model_id"]) if state["model_id"] else None
    if model is None or not uses_agent_hosted_tariff(model):
        return True
    ask = getattr(get_plugin_manager().get_service("hosted_spend"), "has_room", None)
    if not callable(ask):
        return True
    try:
        needed = _next_request_cost(db, user, row, model, text)
        needed += agent_request.maximum(model, text)
        return bool(ask(db, account_id=user.account_id, model=model, amount=needed))
    except Exception:  # noqa: BLE001 - no answer changes nothing
        # No exception text: it could contain connection details.
        logger.info("Allowance room could not be asked; the message is read")
        return True


def require_room(
    db: Session, user: models.User, row: models.FlowConversation | None, text: str
) -> None:
    """Refuse a message at once when the day cannot hold its first request.

    Args:
        db: Database session.
        user: The person who sends it.
        row: Its conversation, or None for a new one.
        text: The message.

    Raises:
        HTTPException: The day has no room for it.
    """
    if reason := _short_of(db, user, row, eligibility(db, user), text):
        raise HTTPException(403, flow_conversation.TURN_FAILURES[reason])


def release_unfunded(db: Session, row: models.FlowConversation) -> None:
    """Refuse this person's turns in line once a finished one filled the day.

    Args:
        db: A session with nothing uncommitted.
        row: The conversation whose turn just ended.
    """
    waiting = flow_conversation.waiting_in_line(db, row)
    user = crud_user.get(db, id=row.owner_user_id) if waiting else None
    if user:
        state = eligibility(db, user)
        if state["reason"] == "daily_cap" and state["limit_cause"] == "spent":
            for other in waiting:
                flow_conversation.refuse_unstarted(db, other, "daily_cap")
    db.commit()


def start_host(db: Session, user: models.User, model_id: UUID) -> models.Flow:
    """Resolve the host under the account lock, materializing only on Send."""
    policy = agent_settings.get(db, user.account_id, lock=True)
    state = eligibility(db, user)
    if not state["available"]:
        raise _unavailable(state)
    if model_id != state["model_id"]:
        raise HTTPException(409, "The default model changed. Review it before sending.")
    if state["flow_id"]:
        flow = crud_flow.get(
            db, id=state["flow_id"], account_id=user.account_id, include_builtin=True
        )
        if not flow or not flow.builtin_agent:
            raise HTTPException(409, "The agent host is unavailable.")
        if policy:
            agent_settings.refresh(db, policy, flow)
        return flow
    if policy and policy.flow_id:
        # Never resume a funded runtime against a different default.
        agent_settings.cancel(
            db, user.account_id, "The default model changed. Start a new conversation."
        )
    policy = policy or initial_policy(user, state)
    flow = agent_settings.provision(db, policy, model_id)
    agent_settings.store(db, policy, user.id, "agent.provision", commit=False)
    require_admission(db, user, flow.id)
    return flow


def workspace_host(db: Session, user: models.User, model_id: UUID) -> bool:
    """Whether a workspace may start for this person before they send anything.

    Holds the account lock. A changed default model ends conversations on the
    old one, and only a Send that shows the new payer may do that.
    """
    policy = agent_settings.get(db, user.account_id, lock=True)
    state = eligibility(db, user)
    return bool(
        state["available"]
        and state["model_id"] == model_id
        and (state["flow_id"] or not policy or not policy.flow_id)
    )


def require_admission(db: Session, user: models.User, flow_id: UUID) -> dict[str, Any]:
    """Reject direct admission, including stale callers after an emergency."""
    state = eligibility(db, user)
    if not state["available"]:
        raise _unavailable(state)
    if state["flow_id"] != flow_id:
        raise HTTPException(409, "The default model changed. Start a new conversation.")
    return state


def authorize_dispatch(
    db: Session, flow: models.Flow, execution: models.FlowExecution
) -> None:
    """Verify a worker handoff against the persisted owner and active binding."""
    event = execution.trigger_event_details
    if not isinstance(event, dict):
        raise PermissionError("Private conversation required.")
    try:
        thread_id = UUID(str(event.get("_conversation_id")))
    except ValueError as exc:
        raise PermissionError("Private conversation required.") from exc
    row = flow_conversation.get(db, thread_id, UUID(str(flow.account_id)))
    if (
        not row
        or row.flow_id != flow.id
        or execution.flow_id != flow.id
        or row.execution_id != execution.id
        or event.get("_session_thread_id") != str(row.id)
        or event.get("_conversation_owner_user_id") != str(row.owner_user_id)
    ):
        raise PermissionError("Private conversation required.")
    try:
        live_owner(db, row)
    except HTTPException as exc:
        raise PermissionError("Agent access changed.") from exc


def live_owner(
    db: Session, row: models.FlowConversation, *, attempt_id: UUID | None = None
) -> models.User:
    """Recheck permission and current attempt before a runtime uses its grant."""
    user = crud_user.get(db, id=row.owner_user_id)
    if (
        not user
        or not user.is_active
        or user.account_id != row.account_id
        or row.end_requested
        or row.state not in {"starting", "working", "waiting", flow_conversation.WARM}
    ):
        raise HTTPException(403, "The conversation has ended or access changed.")
    if attempt_id is not None:
        run = flow_conversation.current_execution(db, row)
        if (
            not run
            or run.flow_id != row.flow_id
            or run.runtime_attempt_id != attempt_id
            or run.stop_requested_at
            or run.status not in {"STARTING", "RUNNING", "INITIALIZING"}
        ):
            raise HTTPException(403, "The runtime attempt changed.")
    # A fully reserved day prevents new dispatch but cannot discard the
    # already-funded answer or prevent the controller from checkpointing.
    state = eligibility(db, user)
    if state["flow_id"] != row.flow_id or state["reason"] not in {
        "available",
        "daily_cap",
    }:
        raise HTTPException(403, "Agent access changed.")
    return user


def fixed_intent(db: Session, user: models.User, text: str) -> dict[str, Any]:
    """Resolve the fixed patterns, which cost nothing and are tried first."""
    import re

    from preloop.schemas.invitation import InvitationCreate
    from pydantic import ValidationError

    from preloop.services.code_planner import selection

    selected = selection(db, user, text.strip())
    if selected is not None:
        return selected
    pause = re.fullmatch(
        r'pause (?:the )?(?:flow )?"?([^"\n]+?)"?[.]?', text.strip(), re.I
    )
    if pause:
        candidates = agent_settings.flow_targets(db, user.account_id, pause[1])
        if len(candidates) == 1 and filter_viewable(db, user, VISIBLE_FLOW, candidates):
            target = candidates[0]
            return {
                "action": "flow.pause",
                "target": str(target.id),
                "name": target.name,
                "version": target.config_revision,
                "arguments": {
                    "path": {"flow_id": str(target.id)},
                    "body": {"is_enabled": False},
                },
            }
    invite = re.fullmatch(r"invite (\S+@\S+?)[.]?", text.strip(), re.I)
    if invite:
        try:
            address = InvitationCreate(email=invite[1]).email
        except ValidationError:
            return {}
        return {
            "action": "person.invite",
            "target": address,
            "arguments": {"body": {"email": address}},
        }
    return {}


def turn_intent(
    db: Session,
    user: models.User,
    text: str,
    reading: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fix the turn's grant once, before any retrieval or inference by the agent.

    Args:
        db: Session for resolving targets.
        user: The person who sent the message.
        text: Their message.
        reading: What the request reader resolved from the same message,
            already checked by the server. Used only when no fixed pattern
            matched.

    Returns:
        The intent stored with the message. Empty grants nothing.
    """
    fixed = fixed_intent(db, user, text)
    if fixed or not reading:
        return fixed
    return reading
