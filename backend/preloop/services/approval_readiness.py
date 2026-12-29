"""Explain native approval readiness using execution's routing and channel rules."""

from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.models import models
from preloop.models.crud import approval_readiness as crud_readiness
from preloop.models.crud import crud_approval_workflow, crud_chat
from preloop.models.crud.approval_workflow import workflow_label
from preloop.schemas.approval_readiness import ApprovalReadiness
from preloop.services.approval_workflow_service import new_native_approval_workflow
from preloop.services.approval_window import resolve_approval_window
from preloop.services.event_webhooks.approval_shim import resolve_webhook_target
from preloop.services.external_approval import uses_external_link
from preloop.services.subject_governance import (
    get_account_governance_defaults,
    get_subject_governance,
    SUBJECT_TYPE_MANAGED_AGENTS,
)
from preloop.utils.email import email_is_configured
from preloop.services.push_notifications import get_apns_service, is_fcm_configured
from preloop.services.push_proxy import is_push_proxy_configured


def native_workflow(
    db: Session,
    *,
    account: models.Account,
    agent_id: UUID | None = None,
    workflow_id: UUID | None = None,
) -> models.ApprovalWorkflow | None:
    """Preview the native resolver's pins, default and first-existing fallback.

    A read must not create the fallback workflow or change enforcement.
    """
    defaults = get_account_governance_defaults(account.meta_data or {})
    agent = (
        get_subject_governance(
            account.meta_data or {},
            subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
            subject_id=str(agent_id),
        )
        if agent_id
        else {}
    )
    for value in (
        workflow_id,
        agent.get("approval_workflow_id"),
        defaults.get("approval_workflow_id"),
    ):
        if not value:
            continue
        try:
            id = UUID(str(value))
        except ValueError:
            continue
        workflow = crud_approval_workflow.get(db, id=id, account_id=str(account.id))
        if workflow:
            return workflow
    default = crud_approval_workflow.get_default(db, account_id=str(account.id))
    if default:
        return default
    workflows = crud_approval_workflow.get_multi_by_account(
        db, account_id=str(account.id), limit=1
    )
    return workflows[0] if workflows else None


def describe_readiness(
    db: Session,
    *,
    account: models.Account,
    workflow: models.ApprovalWorkflow | None,
    agent_id: UUID | None = None,
    owner_id: UUID | None = None,
    pending: bool = False,
    fallback_user_id: UUID | None = None,
) -> ApprovalReadiness:
    """Describe configured destinations, not a guarantee that delivery succeeds."""
    from preloop.services import member_asks

    result = ApprovalReadiness()
    if (
        workflow
        and not pending
        and owner_id
        and member_asks.enabled(account.meta_data, owner_id)
    ):
        workflow = (
            member_asks.destination(db, account.id, owner_id, workflow.id) or workflow
        )
    if workflow is None:
        result.report(
            "approval_unavailable" if pending else "approval_route_missing",
            "This request's approval route is unavailable. Review it in Approvals and configure a route for future requests."
            if pending
            else "No approval route is configured. Choose a route and recipients before running. Until one exists, Claude Code and Codex hooks leave the decision to the agent's own prompt, and other agents create a route for the requester on their first request.",
        )
        if pending or fallback_user_id is None:
            return result
        workflow = new_native_approval_workflow(str(account.id), fallback_user_id)
    # A preview of a route that does not exist yet has no name either: a client
    # that sees one would report the route as set up.
    if workflow.id:
        result.workflow_name = (
            member_asks.LABEL
            if workflow.name == member_asks.LABEL
            else workflow_label(workflow)
        )
        result.workflow_id = str(workflow.id)
    # create_and_notify passes the workflow timeout as requested_seconds.
    result.timeout_seconds = resolve_approval_window(
        requested_seconds=workflow.timeout_seconds, account=account
    ).seconds
    result.external = uses_external_link(workflow)
    if result.external:
        target = resolve_webhook_target(workflow)
        if target:
            result.destinations = [target[0].capitalize()]
        else:
            result.report(
                "approval_webhook_missing",
                "The external approval service has no webhook destination. Configure it in the route before running.",
            )
        return result
    if not pending and workflow.approval_mode == "ai_driven":
        result.ai_fallback = workflow.ai_fallback_behavior or "escalate"
        if result.ai_fallback != "escalate":
            return result
        if workflow.escalation_workflow_id:
            escalation = crud_approval_workflow.get(
                db, id=workflow.escalation_workflow_id, account_id=str(account.id)
            )
            if escalation:
                workflow = escalation
                result.workflow_id = str(escalation.id)
                result.workflow_name = (
                    f"{result.workflow_name} (human fallback: {workflow.name})"
                )
    users = crud_readiness.members(db, account_id=account.id)
    permitted = crud_readiness.deciders(db, users)
    recipient_ids = crud_readiness.recipients(db, workflow)
    # A route that names approvers takes a decision from nobody else.
    routed = bool(workflow.approver_user_ids or workflow.approver_team_ids)
    deciders = [user for user in permitted if not routed or user.id in recipient_ids]
    result.deciders = [member_name(user) for user in deciders]
    recipients = [user for user in users if user.id in recipient_ids]
    result.recipients = [member_name(user) for user in recipients]
    destinations: set[str] = set()
    target = resolve_webhook_target(workflow)
    if target:
        destinations.add(target[0].capitalize())
    email_configured = email_is_configured()
    preferences = crud_readiness.preferences(
        db, account_id=account.id, user_ids=recipient_ids
    )
    for user in recipients:
        prefs = preferences.get(user.id)
        if prefs and prefs.enable_email and user.email and email_configured:
            destinations.add("Email")
        if prefs and prefs.enable_mobile_push and prefs.notify_when_needed:
            apns_available = get_apns_service() is not None
            use_proxy = not apns_available and is_push_proxy_configured()
            ios = bool(prefs.get_device_tokens(platform="ios")) and (
                apns_available or use_proxy
            )
            android = bool(prefs.get_device_tokens(platform="android")) and (
                is_fcm_configured() or use_proxy
            )
            if ios or android:
                destinations.add("Mobile push")
    eligible_ids = {user.id for user in deciders}
    chat = set(
        crud_readiness.chat_destinations(
            db, account_id=account.id, user_ids=eligible_ids
        )
    )
    slack = (workflow.channel_configs or {}).get("slack_bot")
    if slack:
        try:
            connection_id = UUID(str(slack["connection_id"]))
        except (KeyError, ValueError):
            connection_id = None
        connection = (
            crud_chat.connections.get(db, connection_id, account_id=str(account.id))
            if connection_id
            else None
        )
        if (
            connection
            and connection.enabled
            and connection.provider == "slack"
            and (
                slack.get("channel_id")
                or (
                    slack.get("dms")
                    and eligible_ids & crud_chat.linked_users(db, connection)
                )
            )
        ):
            destinations.add("Slack")
    destinations.update(
        {
            "slack": "Slack",
            "teams": "Microsoft Teams",
            "discord": "Discord",
            "mattermost": "Mattermost",
        }.get(provider, provider)
        for provider in chat
    )
    muted_ids = crud_readiness.muted_user_ids(
        db, account_id=account.id, user_ids=recipient_ids, agent_id=agent_id
    )
    muted_by_bypass = bool(recipient_ids) and recipient_ids <= muted_ids
    if muted_by_bypass:
        destinations.clear()
        result.report(
            "approval_notifications_muted",
            "Notifications are muted by an active approval bypass. Review the bypass before running.",
        )
    result.destinations = sorted(destinations)
    if not deciders and not target:
        result.report(
            "approval_decider_missing",
            "Nobody on this approval route can decide in the console. Add a person with permission to decide approvals to the route."
            if permitted
            else "No active account member can decide approvals in the console. Add a member with permission to decide approvals.",
        )
    if not recipients and not target and not chat:
        result.report(
            "approval_recipient_missing",
            "No active route recipients are configured. Choose people or a team in the approval route.",
        )
    if not destinations and not muted_by_bypass:
        if owner_id and {user.id for user in recipients} == {owner_id}:
            result.report(
                "approval_destination_missing",
                "Only the agent's owner receives requests, and no notification destination is available. Enable notifications or add another recipient.",
            )
        else:
            result.report(
                "approval_destination_missing",
                "No notification destination is available. Enable email or mobile notifications for a recipient, or configure a route destination.",
            )
    required = workflow.approvals_required or 1
    if required > len(deciders):
        result.report(
            "approval_quorum_unreachable",
            f"This route requires {required} approvals, but only {len(deciders)} active members can decide in the console.",
        )
    return result


NATIVE_DELIVERY_WARNING = "_preloop_native_delivery_warning"


def native_delivery_warning(
    account_id: str, workflow_id: UUID, agent_id: UUID | None
) -> str | None:
    """Describe a native approval with no mobile, chat or external destination.

    Email alone is not an interactive approver. Leave the request in the
    console and record notification guidance alongside the pending request.
    """
    from preloop.models.crud import crud_account
    from preloop.models.db.session import get_session_factory

    with get_session_factory()() as db:
        account = crud_account.get(db, id=account_id)
        workflow = crud_approval_workflow.get(
            db, id=workflow_id, account_id=account_id, include_member=True
        )
        if account is None or workflow is None:
            return None
        readiness = describe_readiness(
            db, account=account, workflow=workflow, agent_id=agent_id
        )
        if workflow.approval_mode == "ai_driven" or readiness.external:
            return None
        if set(readiness.destinations) - {"Email"}:
            return None
        return (
            "No mobile or chat approval destination is configured. "
            + (
                "Email is the only notification channel. "
                if "Email" in readiness.destinations
                else "No notification channel is available. "
            )
            + "Review the pending request in Preloop Console > Approvals."
        )
