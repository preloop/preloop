"""Read-only review of the original authenticated management proposal."""

from typing import Any
from uuid import UUID

from anyio import from_thread
from fastapi import HTTPException, Request
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.endpoints import effective_access as access
from preloop.models import models
from preloop.models.crud import (
    crud_flow,
    crud_user_invitation,
    tool_sets,
)
from preloop.plugins.account_hooks import (
    AuthorizationContext,
    VISIBLE_FLOW,
    authorize,
    filter_viewable,
)
from preloop.schemas.invitation import InvitationCreate
from preloop.services import agent_holds, builtin_management, multiuser
from preloop.services.management_tools import (
    ManagementBridge,
    intent_key,
    request_scope,
)
from preloop.services.operation_classifier import CORE_ROUTES
from preloop.services.policy_evaluator import evaluate_policy
from preloop.services.tool_set_access import builtin_enabled_for_replay
from preloop.tools.builtin_defs import CALL_OPERATION
from preloop.utils.permissions import current_mutation

INVITE = CORE_ROUTES["POST", "/api/v1/invitations"][0]
PAUSE = CORE_ROUTES["PUT", "/api/v1/flows/{flow_id}"][0]
CHANGED = "This request changed. Review the new request."


class Example(BaseModel):
    """Only sample inputs are editable. The held request supplies the identity."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    tool_id: str = Field(min_length=3, max_length=600)
    schema_revision: str = Field(pattern="^[0-9a-f]{64}$")
    arguments: dict[str, Any]


def bridge_for(request: Request) -> ManagementBridge:
    """Never create a bridge or start a runtime to review a card."""
    bridge: ManagementBridge | None = getattr(
        getattr(request.app.state, "dynamic_mcp", None), "management_bridge", None
    )
    if not bridge:
        raise HTTPException(409, "The agent is unavailable.")
    return bridge


def _invitation(
    db: Session, user: models.User, body: dict[str, Any]
) -> tuple[access.SamplesRequest, str]:
    """Bind the effective-access subject to the actual recipient and all limits."""
    invitation = InvitationCreate.model_validate(body)
    if (
        body.keys() - InvitationCreate.model_fields.keys()
        or invitation.email != body.get("email")
        or (invitation.tool_set_id and invitation.no_tools)
        or invitation.workflow_id
        or invitation.role_ids
        or multiuser.email_exists(
            db, email=invitation.email, account_id=user.account_id
        )
        or crud_user_invitation.get_by_email(
            db, email=invitation.email, account_id=user.account_id
        )
    ):
        raise HTTPException(409, CHANGED)
    planned = access.InviteeInput(
        tool_set_id=invitation.tool_set_id,
        no_tools=invitation.no_tools,
        team_ids=invitation.team_ids or [],
    )
    scope = crud_user_invitation.scope_digest(
        db,
        account_id=user.account_id,
        role_ids=[],
        team_ids=planned.team_ids,
        tool_set_id=planned.tool_set_id,
        workflow_id=None,
    )
    return access.SamplesRequest(
        subject=access.Subject(kind="invitee", id=invitation.email), invitee=planned
    ), scope


def review(
    db: Session,
    user: models.User,
    hold: models.AgentHold,
    bridge: ManagementBridge,
    proof: str,
    request: Request,
) -> dict[str, Any]:
    """Reauthorize the exact held operation and summarize its proposed access.

    An invitation is reviewed with its effective access. Every other change
    is projected again from the server's own read of the object.
    Never use the requester's tool history or permissions as the invitee's.
    """
    try:
        payload = hold.payload
        caller = builtin_management.runtime_caller(db, hold)
        grant = builtin_management.admission(
            db, caller, human_release=hold.request_id, session=proof, reviewing=True
        )
        if (
            not grant
            or not grant.enabled(caller, CALL_OPERATION)
            or hold.revision != grant.revision
        ):
            raise HTTPException(409, CHANGED)
        grant, allowed = bridge.http.authorize(db, caller, grant, bridge.manifest)
        op, args = payload["operation_id"], payload["arguments"]
        if op not in allowed:
            raise HTTPException(403, "You cannot review this change.")
        operation = bridge.checked_operation(op, allowed)
        # A change the agent proposed is rebuilt from its frozen request and
        # never from the person's current message.
        proposed = payload.get("proposer") == "agent"
        plan = None if proposed else grant.plans.get(intent_key(op, args))
        if plan is None and proposed and grant.proposals is not None:
            plan = grant.proposals.plan(db, bridge.manifest, operation, args)
        if not plan or plan.read_operation_id not in allowed:
            raise HTTPException(403, "You cannot review this change.")
        live = request_scope(caller, grant, operation, hold.request_id, args)
        if any(payload.get(k) != v for k, v in live.items()):
            raise HTTPException(409, CHANGED)
        preview = None
        scope = None
        can_decide = (
            payload["consent"] is True
            and authorize(
                AuthorizationContext(account_id=user.account_id, db=db, user=user),
                "decide_owner_consent",
            ).allowed
        )
        can_approve = can_decide
        if op == INVITE:
            draft, scope = _invitation(db, user, args["body"])
            if tool_sets.can_manage(db, user):
                preview = {
                    "subject": draft.subject.model_dump(),
                    "invitee": draft.invitee.model_dump(mode="json")
                    if draft.invitee
                    else None,
                    "samples": access.samples(draft, request, user, db).model_dump(
                        mode="json"
                    )["samples"],
                }
            else:
                can_approve = False
            # The exact account-scoped existence checks above establish absence.
            projection = plan.project({"invitations": []})
        elif op == PAUSE and plan.atomic:
            # A pause or a resume. Any other edit of a flow is projected
            # from the flow's whole read, below.
            flow = crud_flow.get(
                db,
                id=UUID(args["path"]["flow_id"]),
                account_id=user.account_id,
                refresh=True,
            )
            if not flow or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
                raise HTTPException(403, "You cannot review this flow.")
            projection = plan.project(
                dict(
                    id=str(flow.id),
                    name=flow.name,
                    revision=flow.config_revision,
                    is_enabled=flow.is_enabled,
                )
            )
        elif current_mutation.get(None) is not None:
            # Inside the handler that applies the change. The broker has just
            # read the object again and checked it against the frozen digest.
            projection = None
        else:
            read = bridge.manifest.operations[plan.read_operation_id]
            before = from_thread.run(
                bridge.http.dispatch,
                grant,
                read,
                {"path": plan.read_path, "query": plan.read_query},
            )
            projection = plan.project(before)
        if projection is not None:
            agent_holds.check_frozen(
                hold,
                {
                    **payload,
                    "changes": [c.preview() for c in projection.changes],
                    "state_digest": agent_holds.digest(
                        [[c.before, c.after] for c in projection.changes]
                    ),
                    "effect_digest": agent_holds.digest(
                        [effect.evidence() for effect in projection.effects]
                    ),
                },
            )

        # The MCP wrapper asks independent approvers before invoking the bridge.
        # A later owner decision carries no proof of a routed workflow quorum.
        if not builtin_enabled_for_replay(
            db,
            str(user.account_id),
            CALL_OPERATION,
            caller,
            scoped=caller.tool_surface is not None,
        ):
            raise HTTPException(403, "You cannot review this change.")
        trace: list[dict[str, Any]] = []
        policy = evaluate_policy(
            db,
            tool_name=CALL_OPERATION,
            tool_source="builtin",
            tool_args={"operation_id": op, "request_id": str(hold.request_id), **args},
            account_id=user.account_id,
            user_id=user.id,
            execution_id=UUID(caller.flow_execution_id),
            subject_context={
                "api_key_id": caller.api_key_id,
                "flow_id": caller.flow_id,
                "runtime_session_id": caller.runtime_session_id,
            },
            record=False,
            trace=trace,
        )
        if policy.action not in {"allow", "require_approval"} or any(
            row.get("error") for row in trace
        ):
            raise HTTPException(409, CHANGED)
        workflow_required = (
            policy.action == "require_approval"
            or bool(payload["workflows"])
            or bool(
                caller.tool_surface
                and caller.tool_surface.decision(None, CALL_OPERATION)[0]
                == "require_approval"
            )
        )
        return dict(
            revision=agent_holds.digest(
                [hold.digest, scope, preview, workflow_required, str(policy[1])]
            ),
            can_decide=can_decide,
            can_approve=can_approve and not workflow_required,
            owner_eligible=can_approve,
            workflow_required=workflow_required,
            preview=preview,
        )
    except (ToolError, ValueError, LookupError) as exc:
        raise HTTPException(409, CHANGED) from exc
