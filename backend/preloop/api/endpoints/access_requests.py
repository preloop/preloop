"""Member-only requests, independent grant reviews and verified decisions."""

from dataclasses import asdict
from typing import Annotated, Any, Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.endpoints.approval_requests import (
    _check_approval_permission,
    check_global_approval_permission,
)
from preloop.api.endpoints.tool_sets import _translate_errors
from preloop.api.endpoints.upstream_connections import interactive, require_admin
from preloop.models import crud, models
from preloop.models.crud import access_request as requests
from preloop.models.crud import access_directory, tool_sets
from preloop.services import multiuser
from preloop.services.member_scope import can_view_others_work
from preloop.utils.permissions import require_permission, user_holds_permission
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, filter_viewable
from preloop.services.audit.outbox import enqueue_intent
from preloop.services.effective_access import ProposedSet, preview_access

router = APIRouter(tags=["Access requests"])
Reason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
User = Annotated[models.User, Depends(interactive)]
Database = Annotated[Session, Depends(get_db_session)]


class Ask(BaseModel):
    """The authenticated member and original case determine every other field."""

    model_config = ConfigDict(extra="forbid")
    target: UUID
    reason: Reason


class SelfScope(BaseModel):
    """No subject override, including by an administrator."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID | None = None
    case_id: UUID | None = None


class AccessDecision(BaseModel):
    """A reviewer can only accept the exact exception or give a reason."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(min_length=1)
    approved: bool
    reason: Reason | None = None


class BindingReview(BaseModel):
    """Clearing and refusing are deliberately different actions."""

    model_config = ConfigDict(extra="forbid")
    kind: tool_sets.PrincipalKind
    subject_id: UUID
    action: Literal["assign", "clear", "revoke"]
    tool_set_id: UUID | None = None


class BindingChange(BindingReview):
    """A confirmation always requires a fresh comparison."""

    revision: str = Field(min_length=1)


def _own_case(
    db: Session, user: models.User, case_id: UUID, *, lock: bool = False
) -> requests.Refusal:
    """Check visibility separately from ownership, including provider visibility."""
    _check_approval_permission(
        "view_approvals", request_id=case_id, current_user=user, db=db
    )
    target = requests.refusal(db, user, case_id, lock=lock)
    if target.server and not filter_viewable(
        db, user, VISIBLE_MCP_SERVER, [target.server]
    ):
        raise LookupError("Refusal unavailable")
    return target


def _check_agent_access(
    db: Session, actor: models.User, row: models.AccessRequest
) -> None:
    """Apply the same switch to the Inbox, direct status and withdrawal."""
    if row.agent_access:
        from preloop.services import builtin_conversation as agent

        if (
            not agent.instance_enabled()
            or not agent.new_console(db, actor)
            or not agent.personal(actor)
        ):
            raise HTTPException(404, "Request unavailable.")


def _status(row: models.AccessRequest) -> dict[str, Any]:
    """Return no other person's identity or call payload."""
    return dict(
        id=row.id,
        case_id=None if row.agent_access else row.case_id,
        agent_access=row.agent_access,
        state=row.state,
        revision=row.revision,
        decision_reason=row.decision_reason,
    )


@router.get("/me/effective-access")
def own_access(
    scope: Annotated[SelfScope, Query()], current_user: User, db: Database
) -> dict[str, Any]:
    """Return visible server choices, sign-in state and optionally an owned refusal."""
    with _translate_errors(db):
        user = requests.member(db, current_user.account_id, current_user.id)
        row = (
            requests.lookup(db, user.account_id, scope.request_id, owner=user.id)
            if scope.request_id
            else None
        )
        if row and scope.case_id and scope.case_id != row.case_id:
            raise HTTPException(404, "Request unavailable")
        case_id = row.case_id if row else scope.case_id
        result: dict[str, Any] = dict(
            member_id=user.id, can_manage=tool_sets.can_manage(db, user)
        )
        if row and row.agent_access:
            _check_agent_access(db, user, row)
            return {**result, "request": _status(row)}
        if case_id:
            row = row or requests.latest(db, user, case_id)
            if row:
                _check_agent_access(db, user, row)
                result["request"] = _status(row)
            try:
                target = _own_case(db, user, case_id)
            except (LookupError, HTTPException):
                if row:
                    return result
                raise
            result.update(
                tool=target.tool,
                server=target.server.name if target.server else None,
                case_id=case_id,
            )
            if target.server:
                surface = tool_sets.resolve(
                    db,
                    user.account_id,
                    target.binding,
                    None,
                    user_id=user.id,
                    agent_id=target.case.managed_agent_id,
                )
                result["limited"] = bool(
                    surface and not surface.allows(target.server.id, target.tool)
                )
                proposal = _exception(db, user, target)
                if (
                    proposal
                    and not target.case.managed_agent_id
                    and not target.case.api_key_id
                ):
                    after = _call(db, user, target, proposal)
                    # Only the outcomes cross the self-service boundary.
                    result.update(
                        after=after["outcome"], if_signed_in=after["if_signed_in"]
                    )
            return result
        servers = crud.crud_mcp_server.get_multi_by_account(
            db, str(user.account_id), limit=None
        )
        visible = filter_viewable(db, user, VISIBLE_MCP_SERVER, servers)
        result["servers"] = requests.signins(db, user, visible)
        return result


@router.post("/access-requests")
def ask(payload: Ask, current_user: User, db: Database) -> dict[str, Any]:
    """Create one pending request and one Inbox event, including on retry."""
    with _translate_errors(db):
        requests.lock_account(db, current_user.account_id)
        user = requests.member(db, current_user.account_id, current_user.id, lock=True)
        target = _own_case(db, user, payload.target, lock=True)
        row = requests.submit(db, user, target, payload.reason)
        result = _status(row)
        db.commit()
        return result


@router.get("/access-requests/{request_id}")
def status(request_id: UUID, current_user: User, db: Database) -> dict[str, Any]:
    """Only the owning membership can read this status."""
    with _translate_errors(db):
        requests.member(db, current_user.account_id, current_user.id)
        row = requests.lookup(
            db, current_user.account_id, request_id, owner=current_user.id
        )
        _check_agent_access(db, current_user, row)
        return _status(row)


@router.post("/access-requests/{request_id}/withdraw")
def withdraw(request_id: UUID, current_user: User, db: Database) -> dict[str, Any]:
    """Withdraw while still pending, serialized with both decision paths."""
    with _translate_errors(db):
        requests.member(db, current_user.account_id, current_user.id)
        row = requests.lookup(
            db, current_user.account_id, request_id, owner=current_user.id, lock=True
        )
        _check_agent_access(db, current_user, row)
        requests.finish(db, row, current_user.id, "withdrawn")
        result = _status(row)
        db.commit()
        return result


def _exception(
    db: Session, user: models.User, target: requests.Refusal
) -> ProposedSet | None:
    """Compare the same private copy for both participants without saving it."""
    old = (
        tool_sets.get_set(db, user.account_id, user.tool_set_id)
        if user.tool_set_id
        else None
    )
    if (
        target.server
        and old
        and old.enabled
        and not tool_sets.snapshot(db, old).allows(target.server.id, target.tool)
    ):
        return ProposedSet(
            uuid5(target.case.id, "private"),
            "Private selection",
            True,
            old.include_builtins,
            old.read_only,
            {(m.mcp_server_id, m.tool_name) for m in old.members}
            | {(target.server.id, target.tool)},
            {(r.mcp_server_id, r.tool_name): r.decision for r in old.rules},
            approve_changes=old.approve_changes,
            presets=tool_sets.rule_presets(old),
        )
    return None


def _compare(
    db: Session, actor: models.User, row: models.AccessRequest, *, lock: bool
) -> tuple[dict[str, Any], requests.Refusal | None]:
    """Recompute the original call without executing it or returning arguments."""
    require_admin(db, actor)
    if row.agent_access:
        check_global_approval_permission("view_approvals", current_user=actor, db=db)
    else:
        _check_approval_permission(
            "view_approvals", request_id=row.case_id, current_user=actor, db=db
        )
    if not can_view_others_work(db, actor):
        raise HTTPException(403, "Cannot review another member's work.")
    if row.requester_id == actor.id:
        raise HTTPException(403, "Another administrator must review this request.")
    if row.state != "pending":
        raise ValueError("This request is no longer waiting.")
    user = requests.member(db, actor.account_id, row.requester_id, lock=lock)
    if row.agent_access:
        from preloop.services import builtin_conversation as agent

        _check_agent_access(db, actor, row)
        available = agent.eligibility(db, user)["available"]
        return dict(
            agent_access=True,
            request_id=row.id,
            name=member_name(user),
            reason=row.reason,
            tool=row.tool_name,
            can_grant=available,
            message=(
                "Access is now available. Confirm to notify the requester."
                if available
                else "Check their role and agent availability separately. This request cannot change either."
            ),
            revision=requests.digest(
                row.id, row.revision, user.id, actor.id, available
            ),
        ), None
    target = _own_case(db, user, row.case_id, lock=lock)
    if (
        target.server.id if target.server else None
    ) != row.server_id or target.tool != row.tool_name:
        raise ValueError("The original call has changed.")
    if target.server and not filter_viewable(
        db, actor, VISIBLE_MCP_SERVER, [target.server]
    ):
        raise LookupError("Server unavailable")
    review = requests.review(
        db, actor, "users", user.id, "extend", None, target=target, lock=lock
    )
    review.update(
        request_id=row.id,
        reason=row.reason,
        tool=row.tool_name,
        case_id=row.case_id,
        can_grant=False,
        message="This refusal needs a separate review. Changing a tool set cannot override a rule.",
    )
    proposal = _exception(db, user, target)
    if proposal and target.server:
        review.update(server=target.server.name)
        before = _call(db, user, target, None)
        after = _call(db, user, target, proposal)
        review.update(before=before, after=after)
        if review["blocked_by"]:
            review["message"] = f"{review['blocked_by']} still refuses this call."
        elif target.case.managed_agent_id or target.case.api_key_id:
            review["message"] = (
                "Review the original agent or key separately. A member assignment alone cannot verify this call."
            )
        elif after["outcome"] in ("allowed", "approval_required") or after[
            "if_signed_in"
        ] in ("allowed", "approval_required"):
            review.update(
                can_grant=True,
                message=f"Only {review['name']} gets a private copy with {target.tool}. Existing rules still apply.",
            )
        else:
            review["message"] = (after["controlling"] or {}).get(
                "detail"
            ) or "Cannot tell yet."
    review["revision"] = requests.digest(
        review,
        row.revision,
        target.case.updated_at,
        target.case.api_key_id,
        target.case.managed_agent_id,
    )
    return review, target


def _call(
    db: Session,
    user: models.User,
    target: requests.Refusal,
    proposal: ProposedSet | None,
) -> dict[str, Any]:
    """Use the shared runtime checks, with the original inputs kept on the server."""
    assert target.server
    return asdict(
        preview_access(
            db,
            account_id=user.account_id,
            subject_kind="member",
            subject_id=str(user.id),
            tool_id=f"{target.server.id}/{target.tool}",
            arguments=target.case.tool_args or {},
            proposal=proposal,
            private_copy=True,
            assign_proposal=proposal is not None,
        )
    )


@router.get("/access-requests/{request_id}/preview")
def compare(request_id: UUID, current_user: User, db: Database) -> dict[str, Any]:
    """Bind the reviewer, requester, refusal and current access to one revision."""
    require_admin(db, current_user)
    with _translate_errors(db):
        row = requests.lookup(db, current_user.account_id, request_id)
        return _compare(db, current_user, row, lock=False)[0]


@router.post("/access-requests/{request_id}/decision")
def decide(
    request_id: UUID, payload: AccessDecision, current_user: User, db: Database
) -> dict[str, Any]:
    """Commit grant, checked result, decision and notification together."""
    require_admin(db, current_user)
    with _translate_errors(db):
        requests.lock_account(db, current_user.account_id)
        row = requests.lookup(db, current_user.account_id, request_id, lock=True)
        review, target = _compare(db, current_user, row, lock=True)
        if payload.revision != review["revision"]:
            raise ValueError("Access changed. Review the current limits again.")
        if payload.approved and target is None:
            if not review["can_grant"]:
                raise ValueError(review["message"])
            state = "granted"
        elif payload.approved:
            assert target is not None
            if not review["can_grant"]:
                raise ValueError(review["message"])
            requests.apply_binding(
                db,
                current_user,
                "users",
                row.requester_id,
                "extend",
                None,
                target=target,
            )
            user = requests.member(db, row.account_id, row.requester_id)
            saved = _call(db, user, target, None)
            if saved["outcome"] not in ("allowed", "approval_required") and saved[
                "if_signed_in"
            ] not in ("allowed", "approval_required"):
                db.rollback()
                raise ValueError("The saved selection still refuses the call.")
            state = "sign_in_required" if saved["if_signed_in"] else "granted"
        else:
            if not payload.reason:
                raise HTTPException(422, "Enter a reason.")
            state = "declined"
        requests.finish(db, row, current_user.id, state, payload.reason)
        enqueue_intent(
            db,
            "log_policy_decision",
            dict(
                account_id=row.account_id,
                user_id=current_user.id,
                tool_name=row.tool_name,
                action="allow" if payload.approved else "deny",
                correlation_id=str(row.case_id),
                extra_details={"access_request_id": str(row.id), "state": state},
            ),
        )
        result = _status(row)
        db.commit()
        return result


@router.post("/access-bindings/preview")
def preview_binding(
    payload: BindingReview, current_user: User, db: Database
) -> dict[str, Any]:
    """Show direct and remaining assignments without changing the caller."""
    require_admin(db, current_user)
    with _translate_errors(db):
        return requests.review(
            db,
            current_user,
            payload.kind,
            payload.subject_id,
            payload.action,
            payload.tool_set_id,
        )


@router.put("/access-bindings")
def change_binding(
    payload: BindingChange, current_user: User, db: Database
) -> dict[str, Any]:
    """Compare under lock, apply the exact change and read back the saved limits."""
    require_admin(db, current_user)
    with _translate_errors(db):
        requests.lock_account(db, current_user.account_id)
        args = (
            db,
            current_user,
            payload.kind,
            payload.subject_id,
            payload.action,
            payload.tool_set_id,
        )
        review = requests.review(*args, lock=True)
        if payload.revision != review["revision"]:
            raise ValueError("Access changed. Review the current limits again.")
        requests.apply_binding(*args)
        result = requests.review(*args)
        db.commit()
        return result


class DirectoryQuery(BaseModel):
    """Server filters shared by independent count and page reads."""

    q: str = Field(default="", max_length=255)
    source: Literal[
        "", "users", "teams", "agents", "direct", "inherited", "unassigned"
    ] = ""
    descending: bool = False
    count: bool = False
    cursor: str | None = Field(default=None, max_length=2048)
    limit: int = Field(default=50, ge=1, le=50)


@router.get("/access-directory")
def assignments(
    filters: Annotated[DirectoryQuery, Query()], current_user: User, db: Database
) -> dict[str, Any]:
    """Ordinary assignments remain available without account hierarchy."""
    if not tool_sets.can_manage(db, current_user):
        # A refusal opens here for ordinary members too. Return no directory facts.
        if filters.count:
            return dict(matched=0, total=0)
        return dict(can_manage=False, items=[], next_cursor=None)
    with _translate_errors(db):
        page = access_directory.directory(
            db,
            current_user.account_id,
            teams=False,
            controls=False,
            **filters.model_dump(),
        )
        return {**page, "can_manage": True}


@router.get("/team-directory")
@require_permission("view_teams")
def teams(
    filters: Annotated[DirectoryQuery, Query()], current_user: User, db: Database
) -> dict[str, Any]:
    """Read team summaries without enumerating each team's members."""
    with _translate_errors(db):
        page = access_directory.directory(
            db,
            current_user.account_id,
            teams=True,
            controls=multiuser.access_control() is not None,
            **filters.model_dump(),
        )
        return {**page, "can_manage": tool_sets.can_manage(db, current_user)}


def _person(db: Session, viewer: models.User, member_id: UUID) -> models.User:
    """Self is fixed to this membership. Directory rights are checked independently."""
    if viewer.id != member_id:
        if not user_holds_permission(
            db, viewer, "view_users"
        ) or not tool_sets.can_manage(db, viewer):
            raise HTTPException(403, "You cannot view this member's access.")
    user = crud.crud_user.get(db, id=member_id, account_id=str(viewer.account_id))
    if not user or user.account_id != viewer.account_id:
        raise HTTPException(404, "Member unavailable")
    return user


@router.get("/person-access/{member_id}")
def person(member_id: UUID, current_user: User, db: Database) -> dict[str, Any]:
    """Give the member or a permitted manager a credential-free summary."""
    user = _person(db, current_user, member_id)
    result = access_directory.person(
        db, user, controls=multiuser.access_control() is not None
    )
    servers = crud.crud_mcp_server.get_multi_by_account(
        db, str(user.account_id), limit=None
    )
    visible = filter_viewable(db, current_user, VISIBLE_MCP_SERVER, servers)
    result.update(
        can_manage=tool_sets.can_manage(db, current_user),
        self=user.id == current_user.id,
        can_view_activity=user.id == current_user.id
        or can_view_others_work(db, current_user),
        servers=requests.signins(
            db, user, filter_viewable(db, user, VISIBLE_MCP_SERVER, visible)
        ),
    )
    return result


@router.get("/person-access/{member_id}/activity")
def activity(
    member_id: UUID,
    current_user: User,
    db: Database,
    count: bool = False,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=50),
) -> dict[str, Any]:
    """Include the first real call and a separate recent page for this subject."""
    user = _person(db, current_user, member_id)
    if user.id != current_user.id and not can_view_others_work(db, current_user):
        return dict(total=0, matched=0) if count else dict(items=[], next_cursor=None)
    with _translate_errors(db):
        return access_directory.activity(db, user, cursor, count, limit)
