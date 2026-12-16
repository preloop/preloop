"""Read-only tracker scope and preset samples for the guided console."""

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.common import project_scope_denial
from preloop.flow_presets import PRESET_SLUGS
from preloop.models import crud, models
from preloop.models.crud.issue import visible_issue
from preloop.models.crud.tracker import visible_project
from preloop.models.schemas.flow import TRIAGE_BATCH_MAX, RunPresetTarget
from preloop.schemas.tracker import classify_token_expiry
from preloop.services.effective_access import FlowSubject, Outcome, preview_access
from preloop.services.flow_runtime_token import flow_runtime_owner
from preloop.services.managed_credentials import is_managed_tracker
from preloop.services.preset_runner import (
    ISSUE_PRESET_SLUGS,
    REVIEWER_SLUG,
    TRIAGE_SLUG,
    PresetRunnerError,
    resolve_or_create_flow,
    _repository_clone_fields,
    build_issue_trigger_payload,
)
from preloop.services.read_only_review import read_only_review


class ScopeRule(BaseModel, extra="forbid"):
    """Match the persisted string values used by project_scope_denial."""

    scope_type: Literal["ORGANIZATION", "PROJECT"]
    rule_type: Literal["INCLUDE", "EXCLUDE"]
    identifier: str = Field(min_length=1, max_length=255)


class ProjectSample(BaseModel, extra="forbid"):
    """An identity already returned by discovery, never looked up by name."""

    organization: str = Field(min_length=1, max_length=255)
    identifier: str = Field(min_length=1, max_length=255)
    slug: str | None = Field(default=None, max_length=255)


class TrackerDraft(BaseModel, extra="forbid"):
    """Only proposed identifiers cross this boundary, never tracker credentials."""

    provider: models.TrackerType
    tracker_id: UUID | None = None
    rules: list[ScopeRule] | None = Field(default=None, max_length=20000)
    samples: list[ProjectSample] = Field(default_factory=list, max_length=5)
    preferred: str = Field(default="", max_length=255)


class ScopeComparison(BaseModel):
    """Whether a supplied project falls within each scope."""

    saved: bool | None
    proposed: bool


class TrackerPreview(BaseModel):
    """Scope and grant version, independent of upstream permissions."""

    revision: str
    authorization: str | None
    samples: list[ScopeComparison]
    project: str | None = None
    saved_includes: int = 0
    saved_excludes: int = 0
    saved_organizations: int = 0
    flows: list[str] | None = None


def _revision(*inputs: Any) -> str:
    """Compare two reads without returning internal principal or grant IDs."""
    return hashlib.sha256(
        json.dumps(inputs, default=str, sort_keys=True).encode()
    ).hexdigest()


def _grant(db: Session, tracker: models.Tracker) -> tuple[str | None, str]:
    """Project saved status without using, refreshing or decrypting a credential."""
    from preloop.api.endpoints.trackers import _managed_states

    state = None
    generation: tuple[Any, ...] | None = None
    if is_managed_tracker(tracker):
        state = _managed_states(db, tracker.account_id, [tracker]).get(tracker.id)
        generation = crud.crud_managed_oauth.grant_revision(
            db, account_id=tracker.account_id, tracker_id=tracker.id
        )
    elif tracker.auth_type in {"github_app", "oauth_app"}:
        installation = tracker.oauth_installation
        if (
            not installation
            or installation.account_id != tracker.account_id
            or installation.is_suspended
        ):
            state = "reconnect_required"
        else:
            generation = (installation.id, installation.permissions)
    elif (
        classify_token_expiry(
            (tracker.connection_details or {}).get("token_expires_at")
        )
        == "expired"
    ):
        state = "expired"
    elif tracker.last_validation and not tracker.is_valid:
        state = "reconnect_required"
    return state, _revision(
        tracker.id,
        tracker.last_updated,
        tracker.auth_type,
        tracker.credentials_secret_id,
        state,
        generation,
    )


def hook_revision(
    db: Session, tracker: models.Tracker, account_id: UUID, user_id: UUID
) -> str:
    """Bind hook consent to this member, installation and live grant.

    Args:
        db: Database session.
        tracker: Tracker in the caller's account.
        account_id: Current account.
        user_id: Member who will confirm registration.

    Returns:
        An opaque revision for the signed continuation.

    Raises:
        HTTPException: The tracker is disconnected or needs authorization.
    """
    state, grant = _grant(db, tracker)
    if not tracker.is_active or state not in (None, "connected"):
        raise HTTPException(409, "Check the tracker connection.")
    return _revision(
        account_id,
        user_id,
        tracker.tracker_type,
        tracker.name,
        tracker.url,
        tracker.updated_at,
        grant,
    )


def tracker_preview(
    db: Session, user: models.User, draft: TrackerDraft
) -> TrackerPreview:
    """Project connection rules through the same gate as the tracker client."""
    editing = draft.tracker_id is not None
    if not has_permission(user, "edit_trackers" if editing else "create_trackers", db):
        raise HTTPException(403, "Tracker access required.")
    tracker = None
    saved = []
    state = generation = flows = None
    project_name = None
    if draft.tracker_id:
        tracker = crud.crud_tracker.get_by_id_and_account(
            db, id=str(draft.tracker_id), account_id=str(user.account_id)
        )
        if not tracker or tracker.tracker_type != draft.provider.value:
            raise HTTPException(404, "Tracker unavailable.")
        saved = crud.crud_tracker_scope_rule.get_by_tracker(
            db, tracker_id=str(tracker.id), account_id=str(user.account_id)
        )
        state, generation = _grant(db, tracker)
        if has_permission(user, "view_flows", db):
            flows = crud.crud_tracker.affected_flow_names(
                db, user.account_id, tracker.id
            )
    if draft.rules is None and not tracker:
        raise HTTPException(422, "Choose a scope.")
    if draft.rules is not None:
        valid, _ = crud.crud_tracker_scope_rule.validate_scope_rules(
            [rule.model_dump() for rule in draft.rules]
        )
        if not valid:
            raise HTTPException(422, "Conflicting scope rules.")
    proposed = saved if draft.rules is None else list(draft.rules)
    # A connection is a resource, not a member with MCP tools. Registration
    # and sync use the tracker scope directly. Provider grants are separate.
    subject = tracker or models.Tracker(tracker_type=draft.provider.value)
    comparisons = []
    for sample in draft.samples:
        org = models.Organization(identifier=sample.organization)
        project = models.Project(identifier=sample.identifier, slug=sample.slug)
        comparisons.append(
            ScopeComparison(
                saved=project_scope_denial(db, subject, org, project, saved) is None
                if editing
                else None,
                proposed=project_scope_denial(db, subject, org, project, proposed)
                is None,
            )
        )
    if tracker and draft.rules is None:
        chosen = crud.crud_tracker.preview_project(
            db, user.account_id, tracker.id, draft.preferred
        )
        if chosen:
            project_name = chosen.slug or chosen.name
            allowed = (
                project_scope_denial(db, tracker, chosen.organization, chosen, saved)
                is None
            )
            comparisons = [ScopeComparison(saved=allowed, proposed=allowed)]
    return TrackerPreview(
        revision=_revision(
            generation,
            project_name,
            sorted((r.scope_type, r.rule_type, r.identifier) for r in saved),
            draft.model_dump(),
            flows,
        ),
        saved_organizations=sum(
            r.scope_type == "ORGANIZATION" and r.rule_type == "INCLUDE" for r in saved
        ),
        saved_includes=sum(
            r.scope_type == "PROJECT" and r.rule_type == "INCLUDE" for r in saved
        ),
        saved_excludes=sum(
            r.scope_type == "PROJECT" and r.rule_type == "EXCLUDE" for r in saved
        ),
        authorization=state,
        samples=comparisons,
        project=project_name,
        flows=flows,
    )


class BoundTarget(RunPresetTarget):
    """Require the tracker displayed alongside the target."""

    model_config = ConfigDict(extra="forbid")
    tracker_id: UUID


class PresetDraft(BaseModel):
    """This request can never confirm dispatch or create a flow."""

    model_config = ConfigDict(extra="forbid")
    preset_slug: Literal[
        "pull-request-reviewer",
        "automated-issue-implementation",
        "issue-triage-assistant",
    ]
    target: BoundTarget | None = None
    targets: list[BoundTarget] | None = Field(
        default=None, min_length=1, max_length=TRIAGE_BATCH_MAX
    )
    confirm_create: Literal[False] = False

    @model_validator(mode="after")
    def check_targets(self) -> "PresetDraft":
        """Only issue triage can receive more than one target."""
        if (self.target is None) == (self.targets is None) or (
            self.targets and self.preset_slug != TRIAGE_SLUG
        ):
            raise ValueError("Choose one target or a triage batch.")
        return self


class ToolSample(BaseModel):
    """Safe projection of the decision on a single sample call."""

    action: str
    outcome: Outcome
    rule: str
    workflow: str | None = None


class PresetPreview(BaseModel):
    """Execution identity and sample effects, without downstream writes."""

    revision: str
    mode: Literal["create", "run", "disabled"]
    flow_id: UUID | None
    flow_name: str
    sign_in: str
    target: str
    runner: str
    model: str
    model_missing: bool
    authorization: str | None
    samples: list[ToolSample]


def _target(
    db: Session, user: models.User, item: BoundTarget, slug: str
) -> tuple[models.Tracker, str, str, models.Issue | None]:
    """Validate joint membership before flow resolution, even for a batch."""
    if item.kind == "issue" and slug in ISSUE_PRESET_SLUGS:
        if not has_permission(user, "view_issues", db):
            raise HTTPException(403, "Issue access required.")
        issue = visible_issue(db, user.account_id, item.issue_id, item.tracker_id)
        if issue:
            return issue.tracker, str(issue.id), issue.key or issue.title, issue
    if (
        item.kind == "pull_request"
        and slug == REVIEWER_SLUG
        and item.number
        and item.number > 0
    ):
        project = visible_project(db, user.account_id, item.tracker_id, item.project_id)
        if project:
            tracker = project.organization.tracker
            if tracker.tracker_type not in {
                "github",
                "gitlab",
                "azure_devops",
                "bitbucket",
            }:
                raise HTTPException(422, "This preset cannot use this project.")
            repo = _repository_clone_fields(project, tracker)
            base = repo.get("html_url")
            if not base:
                raise HTTPException(422, "Repository binding unavailable.")
            path = {
                "github": "pull",
                "gitlab": "-/merge_requests",
                "bitbucket": "pull-requests",
                "azure_devops": "pullrequest",
            }[tracker.tracker_type]
            ref = f"{base}/{path}/{item.number}"
            return (
                tracker,
                ref,
                f"{project.slug or project.name} · #{item.number}",
                None,
            )
    raise HTTPException(404, "Target unavailable.")


def preset_preview(db: Session, user: models.User, draft: PresetDraft) -> PresetPreview:
    """Resolve the runner's exact clone or future preset and simulate its tools."""
    from preloop.services.dynamic_fastmcp import flow_tool_names

    slug = draft.preset_slug
    if not has_permission(user, "view_trackers", db):
        raise HTTPException(403, "Tracker access required.")
    if not has_permission(user, "view_flows", db):
        raise HTTPException(403, "Flow access required.")
    items = [draft.target] if draft.target else draft.targets or []
    targets = [_target(db, user, item, slug) for item in items]
    tracker, ref, label, _ = targets[0]
    account_id = user.account_id
    mode: Literal["create", "run", "disabled"] = "run"
    try:
        flow, _ = resolve_or_create_flow(
            db,
            account_id=account_id,
            preset_slug=slug,
            confirm_create=False,
            current_user=user,
        )
    except PresetRunnerError as exc:
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        if code == "flow_missing":
            if not has_permission(user, "create_flows", db):
                raise HTTPException(
                    403, "Creating this flow requires an admin."
                ) from exc
            mode = "create"
            flow = crud.crud_flow.get_global_preset_by_name(db, name=PRESET_SLUGS[slug])
        elif code == "flow_disabled":
            mode = "disabled"
            flow = crud.crud_flow.get(
                db, id=exc.detail["flow_id"], account_id=account_id
            )
        else:
            raise HTTPException(404, "Preset unavailable.") from exc
    if (
        not flow
        or flow.builtin_agent
        or flow.retired_at
        or (mode != "create" and flow.account_id != account_id)
    ):
        raise HTTPException(404, "Flow unavailable.")
    if read_only_review(flow.git_clone_config):
        raise HTTPException(409, "This review cannot be started manually.")
    for source, _, _, issue in targets:
        if issue:
            try:
                build_issue_trigger_payload(
                    issue,
                    issue.project,
                    source,
                    git_only=slug != TRIAGE_SLUG,
                    flow_git_clone_config=flow.git_clone_config,
                )
            except PresetRunnerError as exc:
                raise HTTPException(
                    422, "This preset cannot use this project."
                ) from exc
    account = crud.crud_account.get(db, id=account_id)
    if not account:
        raise HTTPException(404, "Account unavailable.")
    owner = flow_runtime_owner(db, account)
    if not owner or owner.account_id != account_id:
        raise HTTPException(409, "Execution identity unavailable.")
    flow_id = None if mode == "create" else flow.id
    agent_id = None
    if isinstance((flow.trigger_config or {}).get("employee_events"), dict):
        agent = crud.crud_managed_agent.get_for_account(
            db,
            account_id=str(account_id),
            agent_id=str((flow.agent_config or {}).get("target_agent_id") or ""),
        )
        if not agent or agent.lifecycle_state != "active":
            raise HTTPException(409, "Execution identity unavailable.")
        agent_id = agent.id
    subject = FlowSubject(
        owner,
        flow_id,
        flow.name,
        flow_tool_names(flow.allowed_mcp_tools or []),
        agent_id,
    )
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("Read pull request", "get_pull_request", {"pull_request": ref})
        if slug == REVIEWER_SLUG
        else ("Read issue", "get_issue", {"issue": ref}),
        (
            "Post review comment" if slug == REVIEWER_SLUG else "Post comment",
            "add_comment",
            {"target": ref, "comment": "Example comment"},
        ),
    ]
    if slug == TRIAGE_SLUG and "update_issue" in subject.tools:
        calls.append(
            ("Update issue", "update_issue", {"issue": ref, "labels": ["triage"]})
        )
    samples = []
    rules_visible = crud.tool_sets.can_manage(db, user) and has_permission(
        user, "view_policies", db
    )
    for action, tool, args in calls:
        if not rules_visible:
            samples.append(
                ToolSample(
                    action=action,
                    outcome="indeterminate",
                    rule="Ask an admin to check the flow’s rules.",
                )
            )
            continue
        result = preview_access(
            db,
            account_id=account_id,
            subject_kind="flow",
            subject_id=str(flow_id or ""),
            flow=subject,
            tool_id="builtin/" + tool,
            arguments=args,
        )
        stage = result.controlling or result.stages[-1]
        samples.append(
            ToolSample(
                action=action,
                outcome=result.outcome,
                rule=stage.detail,
                workflow=(result.approval_route or {}).get("workflow_name"),
            )
        )
    sources = {t.id: t for t, _, _, _ in targets}
    grants = [_grant(db, t) for t in sources.values()]
    state = next(
        (status for status, _ in grants if status and status != "connected"), None
    )
    runner = flow.runner_pool or account.default_runner_pool or "Default pool"
    model_id = flow.ai_model_id
    missing = False
    if mode == "create":
        from preloop.api.endpoints.flows import _resolve_clone_model_binding

        try:
            model_id = _resolve_clone_model_binding(db, flow, account_id)
        except HTTPException as exc:
            if exc.status_code != 422:
                raise
            missing = True
    model = "Unavailable" if missing else "Flow settings"
    if model_id and not missing and has_permission(user, "view_ai_models", db):
        row = crud.crud_ai_model.get(db, id=model_id)
        if row and row.account_id == account_id:
            model = row.name
    return PresetPreview(
        revision=_revision(
            draft.model_dump(),
            flow.id,
            flow_id,
            flow.name,
            flow.config_revision,
            mode,
            [
                (ref, label, issue.project_id if issue else None)
                for _, ref, label, issue in targets
            ],
            model_id,
            model,
            missing,
            agent_id,
            runner,
            owner.id,
            subject.tools,
            grants,
            [s.model_dump() for s in samples],
        ),
        mode=mode,
        flow_id=flow_id,
        flow_name=flow.name,
        sign_in=", ".join(t.name for t in sources.values()),
        target=label,
        runner=runner,
        model=model,
        model_missing=missing,
        authorization=state,
        samples=samples,
    )
