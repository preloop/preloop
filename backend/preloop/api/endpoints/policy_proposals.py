"""Human review of management-tool policy proposals."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_rules as editor
from preloop.api.endpoints.policies import (
    _record_applied_version,
    handle_policy_contention,
)
from preloop.models import models
from preloop.models.crud import policy_proposal as queue
from preloop.models.crud import approval_readiness, crud_user, tool_sets
from preloop.models.db.session import get_db_session
from preloop.route_fields import RouteFields
from preloop.schemas.management_tools import Change, RuleOperation
from preloop.services.policy import PolicyApplier, export_current_policy
from preloop.services.policy_changes import base_digest, canonical, digest, prepare
from preloop.services.policy.loader import PolicyExportOrigins
from preloop.services.policy.schema import (
    ModelIORule,
    PolicyDocument,
    is_known_tool_source,
)
from preloop.services.policy_proposals import display, review_change
from preloop.services.proposal_effect import scoped_effect, tool_revision, tool_effect
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

SCOPED_REVIEW_VERSION = 3

router = APIRouter(prefix="/policies/proposals")
Db = Annotated[Session, Depends(get_db_session)]


def human(
    request: Request, db: Db, user: models.User = Depends(get_current_active_user)
) -> models.User:
    """Require positive console sign-in proof regardless of account role."""
    flags = vars(user)
    if (
        not flags.get("_auth_session_digest")
        or flags.get("_auth_api_key") is not None
        or any(
            flags.get(key)
            for key in (
                "_auth_cli_session",
                "_auth_bound_channel_action",
                "_auth_oauth_client_id",
                "_auth_managed_agent_id",
            )
        )
    ):
        if pid := request.path_params.get("pid"):
            try:
                proposal_id = UUID(str(pid))
            except ValueError:
                pass
            else:
                queue.record_attempt(db, user.account_id, user.id, proposal_id)
        raise HTTPException(403, "A signed-in human console session is required")
    return user


Human = Annotated[models.User, Depends(human)]


class ReviewedRule(RouteFields, extra="forbid", from_attributes=True):
    """The rule or insertion anchor seen in the editor's tool inventory."""

    id: UUID
    priority: int
    action: str
    condition_expression: str | None
    condition_type: str
    is_enabled: bool
    approval_workflow_id: UUID | None = None
    approval_behavior: Literal["every_call", "attended_only"] | None = None
    description: str | None = None


class ReviewedTarget(BaseModel, extra="forbid"):
    """Identity behind one name-based policy operation."""

    server_id: UUID | None = None
    config_id: UUID | None = None
    rule: ReviewedRule | None = None


class ToolEdits(RouteFields, extra="forbid"):
    """Limit the rule editor to individual tool conditions."""

    operations: list[RuleOperation] = Field(min_length=1, max_length=100)
    expected_targets: list[ReviewedTarget] | None = Field(None, max_length=100)
    workflow_id: UUID | None = None


class MemberEdit(BaseModel, extra="forbid"):
    """Request a restriction for the signed-in member only."""

    member_rule: editor.rules.RuleChange
    replaces: UUID | None = None


class ScopedEdit(BaseModel, extra="forbid"):
    """Request a caller restriction for review by a rule manager."""

    scoped_rule: editor.rules.RuleChange
    replaces: UUID | None = None


class ModelEdit(RouteFields, extra="forbid"):
    """A single model rule edit against the current account document."""

    op: Literal["add", "replace", "remove"]
    model_id: str = Field(min_length=1)
    rule: ModelIORule | None = None
    expected_rule: ModelIORule | None = None
    workflow_id: UUID | None = None


def _check_targets(
    body: ToolEdits, live: PolicyDocument, origins: PolicyExportOrigins
) -> None:
    """Bind the editor's positions to the same rows the policy export used."""
    if body.expected_targets is not None and len(body.expected_targets) != len(
        body.operations
    ):
        raise HTTPException(409, "Review each selected tool again.")
    seen: set[tuple[str, str]] = set()
    for i, op in enumerate(body.operations):
        source = op.server or "builtin"
        key = (source, op.tool or "")
        label = f"Rule {i + 1} ({source}/{op.tool})"
        if key in seen:
            raise HTTPException(422, f"{label} repeats a selected tool.")
        seen.add(key)
        if body.expected_targets is None:
            continue
        target = body.expected_targets[i]
        stale = HTTPException(409, f"{label} changed. Reopen the editor to review it.")
        if source in ("agent", "builtin"):
            if target.server_id is not None:
                raise stale
        elif (
            is_known_tool_source(source)
            or not target.server_id
            or [s.server_id for s in live.mcp_servers or [] if s.name == source]
            != [target.server_id]
        ):
            raise stale
        config_id, rules = origins.tools.get(key, (None, []))
        if config_id != target.config_id:
            raise stale
        if op.index is None:
            if target.rule is not None:
                raise stale
        else:
            if (
                not target.rule
                or op.index >= len(rules)
                or ReviewedRule.model_validate(rules[op.index]) != target.rule
                or sum(r.priority == target.rule.priority for r in rules) != 1
            ):
                raise stale
        if op.rule and op.rule.get("action") == "require_approval":
            try:
                _check_workflow(
                    origins, body.workflow_id, op.rule.get("approval_workflow")
                )
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"{label}. {exc.detail}") from exc


def _check_workflow(
    origins: PolicyExportOrigins, workflow_id: UUID | None, name: str | None
) -> None:
    """Reject a renamed or recreated destination for an explicit approval."""
    if not isinstance(name, str) or not name or not workflow_id:
        raise HTTPException(422, "Choose an approval route.")
    if origins.workflows.get(name) != workflow_id:
        raise HTTPException(409, "Approval route changed. Review the destination.")


@router.post("", status_code=201)
@require_permission("view_policies")
def propose(
    body: ToolEdits | ModelEdit | MemberEdit | ScopedEdit, db: Db, current_user: Human
) -> dict[str, str]:
    """Queue an editor change without giving the submitter audit replay data."""
    ensure_permission_in_oss(db, current_user, "view_policies")
    account = current_user.account_id
    if isinstance(body, (MemberEdit, ScopedEdit)):
        change = body.member_rule if isinstance(body, MemberEdit) else body.scoped_rule
        original = None
        if body.replaces:
            original = queue.fetch(
                db, account, body.replaces, proposer_id=current_user.id, lock=True
            )
            if not original:
                raise HTTPException(404, "Proposal unavailable")
            draft = _recovery(db, original, current_user).get("reopen_rule")
            if (
                not draft
                or not change.rule_revision
                or draft["rule_id"] != str(change.rule_id)
                or draft["ids"] != change.ids
                or any(
                    draft[key] != value
                    for key, value in change.model_dump(
                        mode="json", include={"member_id", "agent_id", "client_id"}
                    ).items()
                )
            ):
                raise HTTPException(409, "Reopen the original proposal to try again.")
        return _propose_scoped(
            db,
            current_user,
            change,
            personal=isinstance(body, MemberEdit),
            replaces=original,
        )
    if isinstance(body, ToolEdits):
        if not user_holds_permission(db, current_user, "view_tools"):
            raise HTTPException(403, "Permission to view tools required")
        if any(not op.tool or op.tool_set or op.defaults for op in body.operations):
            raise HTTPException(422, "Choose an individual tool rule")
    origins = PolicyExportOrigins()
    live = export_current_policy(
        db, account_id=account, include_credentials=False, origins=origins
    )
    if isinstance(body, ModelEdit):
        rules = {rule.id: rule for rule in live.model_io or []}
        if (
            body.expected_rule is not None
            and rules.get(body.model_id) != body.expected_rule
        ):
            raise HTTPException(
                409, "Model rule changed. Reopen the editor to review it."
            )
        if body.workflow_id or (
            body.expected_rule
            and body.rule
            and body.rule.conditions
            and body.rule.conditions[0].action == "require_approval"
        ):
            _check_workflow(
                origins,
                body.workflow_id,
                body.rule.approval_workflow if body.rule else None,
            )
        if (body.op == "add") == (body.model_id in rules):
            raise HTTPException(409, "Model rule already exists or is missing")
        if body.op == "remove" and body.rule is None:
            del rules[body.model_id]
        elif body.op != "remove" and body.rule and body.rule.id == body.model_id:
            rules[body.model_id] = body.rule
        else:
            raise HTTPException(422, "Invalid model rule edit")
        updated = live.model_copy(update={"model_io": list(rules.values())})
        change = Change(
            yaml=canonical(updated.model_dump(mode="json", exclude_none=True)),
            operations=None,
        )
    else:
        _check_targets(body, live, origins)
        change = Change(yaml=None, operations=body.operations)
    try:
        result = review_change(
            db,
            account,
            {"user_id": str(current_user.id), "source": "console"},
            live,
            change,
            origins=origins,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": result["id"], "status": result["status"]}


def _own_proposal(row: models.PolicyProposal, user: models.User) -> bool:
    """Require independent review of batches and caller-specific requests."""
    return row.proposer.get("user_id") == str(user.id) and bool(
        row.review.get("bulk")
        or len(row.patch.get("tools") or []) > 1
        or "member_rule" in row.patch
        or "scoped_rule" in row.patch
    )


def _can_resubmit(row: models.PolicyProposal, user: models.User) -> bool:
    """Offer the original console proposer a fresh review of a scoped change."""
    return (
        row.proposer.get("user_id") == str(user.id)
        and row.proposer.get("source") == "console"
        and ("scoped_rule" in row.patch or "member_rule" in row.patch)
        and (
            row.status in ("conflict", "expired")
            or row.review.get("update_requested") is True
        )
        and "resubmitted_as" not in row.review
    )


def _recovery(
    db: Session, row: models.PolicyProposal, user: models.User
) -> dict[str, Any]:
    """Offer the original draft only to its author when its base rule changed."""
    eligible = _can_resubmit(row, user)
    patch = row.patch.get("scoped_rule") or row.patch.get("member_rule") or {}
    if (
        not (eligible or row.status == "conflict")
        or not patch.get("rule_id")
        or len(patch.get("ids", [])) != 1
    ):
        return {"can_resubmit": eligible}
    change = editor.rules.RuleChange.model_validate(patch)
    kind, key = change.subject
    config = editor.get_subject_governance(
        editor.account_for(db, user).meta_data, subject_type=kind, subject_id=key
    )
    matches = [
        rule
        for rules in (config.get("tool_rules") or {}).values()
        for rule in rules
        if rule.get("id") == patch["rule_id"]
    ]
    if len(matches) != 1:
        return {"can_resubmit": False, "rule_unavailable": True}
    if editor.rules.digest(matches[0]) == change.rule_revision:
        return {"can_resubmit": eligible}
    result: dict[str, Any] = {"can_resubmit": False, "rule_changed": True}
    if eligible and not change.remove:
        result["reopen_rule"] = change.model_dump(
            mode="json",
            include={
                "ids",
                "rule_id",
                "action",
                "condition_expression",
                "description",
                "approval_behavior",
                "is_enabled",
                "workflow_id",
                "member_decides",
                "member_id",
                "agent_id",
                "client_id",
            },
        )
    return result


@router.get("")
@require_permission("manage_policies")
def pending(
    db: Db,
    current_user: Human,
    offset: int = Query(0, ge=0),
    proposal: UUID | None = None,
    decidable: bool = False,
    prefix: str = Query("", pattern=r"^[a-fA-F0-9]{0,32}$"),
) -> list[dict[str, Any]]:
    """List pending reviews or follow a notification to the exact decision."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    if proposal:
        queue.expire(db, current_user.account_id)
        row = queue.fetch(db, current_user.account_id, proposal)
        rows = [row] if row else []
    else:
        rows = queue.page(
            db,
            current_user.account_id,
            offset=offset,
            prefix=prefix,
            reviewer=current_user.id if decidable else None,
        )
    if not rows:
        return []
    names = {
        str(u.id): member_name(u)
        for u in approval_readiness.members(db, account_id=current_user.account_id)
    }
    from preloop.models.crud import notification_delivery

    receipts = notification_delivery.receipts(
        db,
        current_user.account_id,
        current_user.id,
        [f"policy_proposal:{row.id}" for row in rows],
    )
    results = []
    for row in rows:
        item = display(row)
        if records := receipts.get(f"policy_proposal:{row.id}"):
            item["delivery"] = records
        item["can_withdraw"] = row.status == "pending" and row.proposer.get(
            "user_id"
        ) == str(current_user.id)
        item.update(_recovery(db, row, current_user))
        item["own_proposal"] = _own_proposal(row, current_user)
        item["proposer_name"] = names.get(row.proposer.get("user_id", ""))
        change = row.patch.get("scoped_rule") or row.patch.get("member_rule")
        if change and change.get("member_id") and item.get("effect"):
            item["effect"] = {
                **item["effect"],
                "caller": names.get(change["member_id"]),
            }
        results.append(item)
    return results


@router.get("/mine")
@require_permission("view_policies")
def mine(
    db: Db,
    current_user: Human,
    offset: int = Query(0, ge=0),
    proposal: UUID | None = None,
    prefix: str = Query("", pattern=r"^[a-fA-F0-9]{0,32}$"),
) -> list[dict[str, Any]]:
    """List my pending requests or follow a link to one of my past requests."""
    ensure_permission_in_oss(db, current_user, "view_policies")
    account, actor = current_user.account_id, current_user.id
    if proposal:
        queue.expire(db, account)
        row = queue.fetch(db, account, proposal, proposer_id=actor)
        rows = [row] if row else []
    else:
        rows = queue.page(db, account, proposer_id=actor, offset=offset, prefix=prefix)
    return [
        {
            **display(row, summary_only=True),
            "can_withdraw": row.status == "pending",
            **_recovery(db, row, current_user),
            "reason": row.review.get("reason"),
        }
        for row in rows
    ]


def _lock_pending(
    db: Session,
    user: models.User,
    pid: UUID,
    *,
    proposer_id: UUID | None = None,
    allow_conflict: bool = False,
) -> models.PolicyProposal:
    """Serialize review and withdrawal and check expiry after acquiring the lock."""
    row = queue.fetch(db, user.account_id, pid, proposer_id=proposer_id, lock=True)
    if not row:
        raise HTTPException(404, "Proposal unavailable")
    if row.status in ("pending", "conflict") and row.expires_at <= datetime.now(UTC):
        queue.finish(db, row, "expired", None)
    if row.status != "pending" and not (allow_conflict and row.status == "conflict"):
        raise HTTPException(409, f"Proposal already {row.status}")
    return row


@router.post("/{pid}/resubmit", status_code=201)
@require_permission("view_policies")
def resubmit(pid: UUID, db: Db, current_user: Human) -> dict[str, str]:
    """Revalidate the proposer's original change and queue a new independent review."""
    ensure_permission_in_oss(db, current_user, "view_policies")
    row = queue.fetch(
        db, current_user.account_id, pid, proposer_id=current_user.id, lock=True
    )
    if not row:
        raise HTTPException(404, "Proposal unavailable")
    if not _recovery(db, row, current_user)["can_resubmit"]:
        raise HTTPException(
            409, "This proposal cannot be resubmitted. Refresh the list."
        )
    personal = "member_rule" in row.patch
    change = editor.rules.RuleChange.model_validate(
        row.patch["member_rule" if personal else "scoped_rule"]
    )
    # Rebuild the tool comparison. Keep rule_revision so a changed original
    # rule still requires the proposer to reopen the editor.
    change.original_revision = None
    return _propose_scoped(db, current_user, change, personal=personal, replaces=row)


@router.post("/{pid}/withdraw")
@require_permission("view_policies")
def withdraw(pid: UUID, db: Db, current_user: Human) -> dict[str, Any]:
    """Cancel only the signed-in member's pending request without applying it."""
    from preloop.services.policy_proposal_delivery import notify

    ensure_permission_in_oss(db, current_user, "view_policies")
    row = _lock_pending(db, current_user, pid, proposer_id=current_user.id)
    queue.finish(db, row, "withdrawn", current_user.id)
    result = display(row, summary_only=True)
    notify(db, row, result["console_url"])
    return result


def locked(
    db: Session, user: models.User, pid: UUID, *, allow_conflict: bool = False
) -> models.PolicyProposal:
    """Require a manager and enforce independent review where necessary."""
    ensure_permission_in_oss(db, user, "manage_policies")
    row = _lock_pending(db, user, pid, allow_conflict=allow_conflict)
    if _own_proposal(row, user):
        queue.record_attempt(db, user.account_id, user.id, pid)
        raise HTTPException(403, "A different reviewer must decide this proposal.")
    return row


class DeclineReason(BaseModel, extra="forbid"):
    """Reviewer feedback for the proposer and audit trail."""

    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


@router.post("/{pid}/decline")
@require_permission("manage_policies")
def decline(
    pid: UUID, db: Db, current_user: Human, body: DeclineReason | None = None
) -> dict[str, Any]:
    """Decline without touching any policy objects."""
    from preloop.services.policy_proposal_delivery import notify

    row = locked(db, current_user, pid, allow_conflict=True)
    if row.status == "conflict" and (
        "scoped_rule" in row.patch or "member_rule" in row.patch
    ):
        row.review = {**row.review, "update_requested": True}
    if body:
        row.review = {**row.review, "reason": body.reason.strip()}
    queue.finish(db, row, "declined", current_user.id)
    notify(db, row, display(row)["console_url"])
    return display(row)


@router.post("/{pid}/apply")
@require_permission("manage_policies")
def apply(pid: UUID, db: Db, current_user: Human) -> dict[str, Any]:
    """Revalidate the exact reviewed change under lock and commit once."""
    with handle_policy_contention():
        return _apply(pid, db, current_user)


def _apply(pid: UUID, db: Session, current_user: models.User) -> dict[str, Any]:
    """Check reviewer authority before deciding whether the stored diff is stale."""
    row = locked(db, current_user, pid)
    account = current_user.account_id
    actor = current_user.id
    if "member_rule" in row.patch or "scoped_rule" in row.patch:
        return _apply_scoped(db, current_user, row)
    if (
        row.proposer.get("user_id") == str(actor)
        and row.patch.get("tools")
        and not editor.may_write_rules(db, current_user)
    ):
        queue.record_attempt(db, account, actor, pid)
        raise HTTPException(
            403, "A different rule manager must approve this tool proposal."
        )
    if row.patch.get("tool_sets") and not tool_sets.can_manage(db, current_user):
        queue.record_attempt(db, account, actor, pid)
        raise HTTPException(403, "Permission to manage tool sets required")
    if row.patch.get("approval_workflows"):
        if not current_user.is_superuser and not user_holds_permission(
            db, current_user, "manage_approval_routes"
        ):
            queue.record_attempt(db, account, actor, pid)
            raise HTTPException(403, "Permission to manage approval routes required")
    queue.lock_policy(db, account)
    proposer = crud_user.lock(db, user_id=UUID(row.proposer["user_id"]))
    if (
        not proposer
        or not proposer.is_active
        or proposer.account_id != account
        or (
            (
                not editor.may(db, proposer, "view_policies")
                or (
                    row.patch.get("tools")
                    and not editor.may(db, proposer, "view_tools")
                )
            )
            if row.proposer.get("source") == "console"
            else not tool_sets.can_manage(db, proposer)
        )
    ):
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(
            409, "The proposer no longer has permission to request these rules."
        )
    origins = PolicyExportOrigins()
    live = export_current_policy(
        db, account_id=account, include_credentials=False, origins=origins
    )
    if expected := row.review.get("tool_revision"):
        document = PolicyDocument.model_validate(row.patch)
        if tool_revision(db, proposer, live, document, origins) != expected:
            row.review = {**row.review, "current_effect": tool_effect(live, document)}
            queue.finish(db, row, "conflict", actor)
            raise HTTPException(409, "A selected tool, rule or approval route changed.")
    elif base_digest(live) != row.base_digest:
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(
            409, "Policy changed since this proposal. Request a fresh diff."
        )
    try:
        _, patch, review = prepare(
            db, account, actor, live, Change(yaml=canonical(row.patch), operations=None)
        )
    except ValueError as exc:
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(409, f"Revalidation failed. {exc}") from exc
    if sorted(map(canonical, review["diff"]["changes"])) != sorted(
        map(canonical, row.review["diff"]["changes"])
    ):
        queue.finish(db, row, "conflict", actor)
        raise HTTPException(409, "The reviewed diff changed. Request a fresh proposal.")
    if row.expires_at <= datetime.now(UTC):
        queue.finish(db, row, "expired", None)
        raise HTTPException(409, "Proposal expired")
    result = PolicyApplier(db, account_id=account, actor_id=actor).apply(
        patch, commit=False
    )
    if not result.success:
        queue.fail_import(db, row, actor)
        raise HTTPException(422, "Policy import failed. Review the current policy.")
    queue.finish(db, row, "applied", actor)
    _record_applied_version(db, str(account), actor, patch.metadata.name, result)
    return display(row)


def _propose_scoped(
    db: Session,
    user: models.User,
    change: editor.rules.RuleChange,
    *,
    personal: bool,
    replaces: models.PolicyProposal | None = None,
) -> dict[str, str]:
    """Freeze the authenticated scope and the reviewed tool and workflow revisions."""
    from preloop.services.policy_proposal_delivery import notify

    if len(change.ids) > 100:
        raise HTTPException(422, "Select up to 100 tools per proposal.")
    if len(set(change.ids)) != len(change.ids):
        raise HTTPException(422, "Select each tool only once.")
    account, targets, routing, _ = editor.review(
        db, user, change, proposal="personal" if personal else "scoped"
    )
    kind, label = (
        ("member", "requesting member")
        if personal
        else editor.proposal_subject(db, user, change)
    )
    subject = {f"{kind}_id": change.subject[1]}
    proposer = {"user_id": str(user.id), "source": "console"}
    chosen = [t for t in targets if editor.rules.match(t, change) == "Matched"]
    patch = change.model_dump(mode="json")
    revision, effect = scoped_effect(
        db,
        user,
        account,
        chosen,
        change,
        routing,
        member_name(user) if personal else label,
        patch=patch,
        version=SCOPED_REVIEW_VERSION,
    )
    operation = "remove" if change.remove else "replace" if change.rule_id else "add"
    changes = []
    for target in chosen:
        item: dict[str, Any] = {
            "operation": operation,
            "path": f"Only {kind} · {label} · {target['id']}",
        }
        if change.rule_id:
            config = editor.get_subject_governance(
                account.meta_data,
                subject_type=change.subject[0],
                subject_id=change.subject[1],
            )
            rules = (config.get("tool_rules") or {}).get(target["name"], [])
            previous = next(
                (r for r in rules if r.get("id") == str(change.rule_id)), None
            )
            if previous is None:
                raise HTTPException(409, "The original rule is no longer available.")
            item["old_value"] = {
                **subject,
                "condition": previous.get("condition_expression"),
                "action": previous["action"],
                "enabled": previous.get("is_enabled", True),
                "approval_behavior": previous.get("approval_behavior"),
                "description": previous.get("description"),
                "workflow": "The member this rule applies to"
                if previous.get("member_decides")
                else previous.get("approval_workflow_id"),
            }
        if not change.remove:
            item["new_value"] = {
                **subject,
                "condition": change.condition_expression or "true",
                "action": change.action,
                "enabled": change.is_enabled,
                "approval_behavior": change.approval_behavior,
                "description": change.description,
                "workflow": "The member this rule applies to"
                if change.member_decides
                else routing.flows[change.workflow_id].name
                if change.workflow_id
                else None,
            }
        changes.append(item)
    row = queue.create(
        db,
        replaces=replaces,
        account_id=user.account_id,
        proposer=proposer,
        author=digest(proposer),
        base_digest=revision,
        patch={("member_rule" if personal else "scoped_rule"): patch},
        review={
            "scoped_revision": SCOPED_REVIEW_VERSION,
            "effect": effect,
            "diff": {"changes": changes, "has_changes": True},
            "summary": {
                "added": len(changes) if operation == "add" else 0,
                "removed": int(change.remove),
                "changed": int(operation == "replace"),
                "loosens": effect["risk"] == "loosens",
                "impact_unknown": effect["risk"] == "unknown",
            },
            "checks": {
                "schema": "passed",
                "examples": [],
                "warnings": ["Only the account owner can approve this member rule."]
                if personal
                else [],
            },
            "simulation": {
                "days": 0,
                "compared": 0,
                "sampled": 0,
                "changed": 0,
                "changes": [],
            },
        },
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    notify(db, row, display(row)["console_url"])
    return {"id": str(row.id), "status": row.status}


def _apply_scoped(
    db: Session,
    reviewer: models.User,
    row: models.PolicyProposal,
) -> dict[str, Any]:
    """Recheck membership and authority and commit the exact proposal once."""
    personal = "member_rule" in row.patch
    if personal:
        editor.require_rule_write(db, reviewer)
    account = editor.account_for(db, reviewer, lock=True)
    patch = row.patch["member_rule" if personal else "scoped_rule"]
    change = editor.rules.RuleChange.model_validate(patch)
    version = row.review.get("scoped_revision", 1)
    if version in (2, 3):
        # The editor's timestamp-bound revision was checked on submission.
        # The scoped digest below now guards the selected schemas and rules.
        change.original_revision = None
    if personal:
        if not queue.is_owner(db, account, reviewer) or reviewer.id == change.member_id:
            queue.record_attempt(db, account.id, reviewer.id, row.id)
            raise HTTPException(
                403, "A different account owner must approve this proposal."
            )
    member = crud_user.lock(db, user_id=UUID(row.proposer["user_id"]))
    if not member or not member.is_active or member.account_id != account.id:
        queue.finish(db, row, "conflict", reviewer.id)
        raise HTTPException(409, "The requesting member is unavailable.")
    try:
        _, targets, routing, revision = editor.review(
            db, member, change, lock=True, proposal="personal" if personal else "scoped"
        )
        if "effect" in row.review:
            caller = (
                member_name(member)
                if personal
                else editor.proposal_subject(db, member, change)[1]
            )
            chosen = [t for t in targets if editor.rules.match(t, change) == "Matched"]
            revision, current = scoped_effect(
                db,
                member,
                account,
                chosen,
                change,
                routing,
                caller,
                patch=patch,
                version=version,
            )
            if revision != row.base_digest:
                row.review = {**row.review, "current_effect": current}
    except (HTTPException, ValueError, LookupError) as exc:
        queue.finish(db, row, "conflict", reviewer.id)
        recovery = _recovery(db, row, reviewer)
        if recovery.get("rule_unavailable"):
            raise HTTPException(
                409,
                "The original rule is no longer available.",
                headers={"X-Rule-Unavailable": "true"},
            ) from exc
        if recovery.get("rule_changed"):
            raise HTTPException(
                409, "The caller rule changed.", headers={"X-Rule-Changed": "true"}
            ) from exc
        raise HTTPException(409, "Review the caller and current rules again.") from exc
    if row.base_digest != revision:
        queue.finish(db, row, "conflict", reviewer.id)
        raise HTTPException(409, "The caller rule or its destination changed.")
    if row.expires_at <= datetime.now(UTC):
        queue.finish(db, row, "expired", None)
        raise HTTPException(409, "Proposal expired")
    ids = []
    for target in targets:
        if editor.rules.match(target, change) == "Matched":
            _, draft, _ = editor.rules.ordered(target, change, member)
            try:
                editor.stage_scoped(db, account, target, change, draft)
            except ValueError as exc:
                db.rollback()
                raise HTTPException(
                    409, "Review the member destination again."
                ) from exc
            ids.append(str(draft.id))
    queue.finish(db, row, "applied", reviewer.id)
    editor.invalidate_account_governance_cache(str(account.id))
    editor.log_config_change(
        db,
        user=reviewer,
        config_type="tool_rule",
        action="deleted"
        if change.remove
        else "updated"
        if change.rule_id
        else "created",
        new_value={
            "ids": ids,
            "subject_type": change.subject[0],
            "subject_id": change.subject[1],
            "proposal_id": str(row.id),
        },
    )
    return display(row)
