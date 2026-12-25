"""Read-only prerequisites for the New flow review and confirmed save."""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    access_samples,
    crud_account,
    crud_ai_model,
    crud_flow,
    crud_flow_runner,
    crud_managed_agent,
    crud_tracker,
    flow_creation,
    tool_sets,
)
from preloop.models.crud.tracker import visible_project
from preloop.models.schemas.flow import parse_callable_flows
from preloop.plugins.account_hooks import (
    VISIBLE_AI_MODEL,
    VISIBLE_FLOW,
    VISIBLE_MANAGED_AGENT,
    filter_viewable,
)
from preloop.services import effective_access as access
from preloop.services import review_checks, runner_service
from preloop.services.ai_model_pricing import get_effective_pricing
from preloop.services.built_in_models import (
    built_in_models_enabled,
    is_available_built_in_model,
    public_built_in_model,
)
from preloop.services.flow_config_warnings import _model_ids
from preloop.services.flow_delegation import resolve_callable_flow
from preloop.services.flow_edit_preview import (
    _reads,
    _tool_ids,
    choose_flow_samples,
    tool_names,
)
from preloop.services.host_exec import (
    HARNESS_FALLBACK_SERVER,
    harness_fallback_mode,
    host_exec_effective_profile,
    is_host_exec_agent_type,
)
from preloop.services.hosted_spend_guard import hosted_model_selectable
from preloop.services.instance_service import is_hosted_instance
from preloop.services.model_executor_eligibility import flow_executor_eligibility
from preloop.services.work_selection import holds_permission

TRACKER_RIGHTS = ("view_trackers", "view_organizations", "view_projects")
ISSUES = {
    "issue_opened",
    "issue_updated",
    "issue_closed",
    "issue_reopened",
    "issue_labeled",
    "issue_unlabeled",
}
COMMENTS = {"comment_created", "comment_updated"}
PULLS = {
    "pull_request_opened",
    "pull_request_updated",
    "pull_request_merged",
    "pull_request_closed",
}
EVENTS = {
    "github": ISSUES
    | COMMENTS
    | PULLS
    | {
        "pull_request_reopened",
        "pull_request_ready_for_review",
        "push",
        "release",
        "deployment",
        "check_run",
        "check_suite",
        "workflow_run",
    },
    "gitlab": ISSUES
    | COMMENTS
    | {
        "merge_request_opened",
        "merge_request_updated",
        "merge_request_closed",
        "merge_request_merged",
        "merge_request_approved",
        "merge_request_reopened",
        "push",
        "tag_push",
        "pipeline",
        "job",
        "deployment",
        "release",
    },
    "jira": (ISSUES - {"issue_closed", "issue_reopened"})
    | COMMENTS
    | {"issue_deleted", "issue_status_changed", "comment_deleted"},
    "azure_devops": (ISSUES - {"issue_closed", "issue_reopened"})
    | {
        "issue_status_changed",
        "comment_created",
        "pull_request_opened",
        "pull_request_updated",
    },
    "bitbucket": PULLS
    | COMMENTS
    | {
        "pull_request_approved",
        "pull_request_unapproved",
        "pull_request_changes_requested",
        "pull_request_changes_request_removed",
        "comment_deleted",
        "push",
    },
}


def require(db: Session, user: models.User, *rights: str) -> None:
    """Recheck the current membership and optional account policy."""
    if not all(holds_permission(db, user, right) for right in rights):
        raise HTTPException(403, "Access changed. Ask an admin for access.")


def model_choices(
    db: Session, user: models.User, ids: list[UUID] | None = None
) -> list[models.AIModel]:
    """Resolve visible, selectable registrations using the model directory rules."""
    require(db, user, "view_ai_models")
    built_in = built_in_models_enabled()
    rows = (
        list(crud_ai_model.get_by_ids(db, ids).values())
        if ids is not None
        else crud_ai_model.get_selectable_for_account(
            db, account_id=user.account_id, include_built_in=built_in
        )
    )
    visible = list(
        filter_viewable(
            db,
            user,
            VISIBLE_AI_MODEL,
            [m for m in rows if m.account_id == user.account_id],
        )
    )
    if built_in:
        visible.extend(
            m for m in rows if m.account_id is None and is_available_built_in_model(m)
        )
    return [m for m in visible if m.model_kind == "llm" and hosted_model_selectable(m)]


def model_page(
    db: Session, user: models.User, search: str, offset: int, count_only: bool
) -> int | list[dict[str, Any]]:
    """Page after applying model visibility, built-in aliases and price gates."""
    rows = model_choices(db, user)
    default = any(m.is_default for m in rows if m.account_id)
    values: list[dict[str, Any]] = []
    for model in rows:
        item = (
            model
            if model.account_id
            else public_built_in_model(model, account_has_default=default)
        )
        if search.casefold() in item.name.casefold():
            values.append(
                dict(
                    id=str(item.id),
                    name=item.name,
                    is_default=item.is_default,
                    provider_name=item.provider_name,
                )
            )
    if count_only:
        return len(values)
    values.sort(key=lambda m: (not m["is_default"], m["name"].casefold(), m["id"]))
    return values[offset : offset + 50]


def prerequisites(db: Session, user: models.User, draft: schemas.FlowCreate) -> None:
    """Reject hidden or foreign references before general validation names them."""
    require(db, user, "create_flows")
    if "is_enabled" not in draft.model_fields_set or draft.is_enabled is None:
        raise HTTPException(422, "Choose whether to enable the flow.")
    if draft.is_preset or not draft.name.strip() or not draft.prompt_template.strip():
        raise HTTPException(422, "Name this flow and enter a prompt.")
    if draft.source_preset_id:
        require(db, user, "view_flows")
        preset = crud_flow.get(db=db, id=draft.source_preset_id)
        if (
            not preset
            or not preset.is_preset
            or preset.account_id not in (None, user.account_id)
            or not filter_viewable(db, user, VISIBLE_FLOW, [preset])
        ):
            raise HTTPException(404, "Preset unavailable.")
    source = draft.trigger_event_source
    if not source:
        raise HTTPException(422, "Choose an event.")
    if source == "flow_execution" or draft.callable_flows:
        require(db, user, "view_flows")
    if source not in ("manual", "chat", "webhook", "schedule", "flow_execution"):
        require(db, user, *TRACKER_RIGHTS)
    elif draft.trigger_project_ids or draft.trigger_organization_id:
        raise HTTPException(422, "Only tracker events can select trigger repositories.")
    try:
        ids = {UUID(value) for value in _model_ids(draft)}
    except ValueError as exc:
        raise HTTPException(422, "Choose an available routing model.") from exc
    if ids and len(model_choices(db, user, list(ids))) != len(ids):
        raise HTTPException(422, "Choose a model available on this runner.")
    if draft.chat_alias and flow_creation.alias_taken(
        db, user.account_id, draft.chat_alias
    ):
        raise HTTPException(422, "Choose a different chat alias.")
    clone = draft.git_clone_config
    if clone and clone.enabled:
        if clone.repositories or clone.repository_bindings:
            require(db, user, *TRACKER_RIGHTS)
        for row in clone.repositories:
            if row.project_id and not visible_project(
                db, user.account_id, row.tracker_id, row.project_id
            ):
                raise HTTPException(
                    422, "Check access to the selected checkout repositories."
                )
        tracker_ids = {r.tracker_id for r in clone.repositories}
        tracker_ids.update(r.tracker_id for r in clone.repository_bindings)
        for tracker_id in tracker_ids:
            tracker = crud_tracker.get(
                db, id=tracker_id, account_id=str(user.account_id)
            )
            if (
                not tracker
                or tracker.is_deleted
                or not tracker.is_active
                or not tracker.is_valid
            ):
                raise HTTPException(422, "Check the repository connection first.")
    for target in parse_callable_flows(draft.callable_flows):
        if target.allow_self and target.flow.casefold() == draft.name.casefold():
            continue
        delegate = resolve_callable_flow(
            db, account_id=user.account_id, reference=target.flow
        )
        if not delegate or not filter_viewable(db, user, VISIBLE_FLOW, [delegate]):
            raise HTTPException(422, "Choose a delegated flow you can access.")


def _trigger(
    db: Session, user: models.User, draft: schemas.FlowCreate
) -> tuple[str, list[str]]:
    """Validate the source, events and explicit repository selection together."""
    source = draft.trigger_event_source or ""
    if source == "manual" and not draft.trigger_event_types:
        return "Manual · Run on demand", []
    if (
        source == "chat"
        and draft.chat_alias
        and draft.trigger_event_types == ["chat_question"]
    ):
        return f"Chat · {draft.chat_alias}", []
    if source == "webhook":
        return "Webhook · An authenticated call", []
    if source == "flow_execution":
        upstream_id = (
            (draft.trigger_config or {})
            .get("flow_execution", {})
            .get("upstream_flow_id")
        )
        row = crud_flow.get(db=db, id=upstream_id, account_id=user.account_id)
        if not row or not filter_viewable(db, user, VISIBLE_FLOW, [row]):
            raise HTTPException(422, "Choose an upstream flow you can access.")
        return f"Flow result · A matching run of {row.name} finishes", []
    if source == "schedule" and draft.schedule_config:
        schedule = draft.schedule_config
        label = schedule.describe()
        if schedule.timezone not in label:
            label += f" · {schedule.timezone}"
        return label, []
    try:
        tracker_id = UUID(source)
    except ValueError as exc:
        raise HTTPException(422, "Check the selected event and chat alias.") from exc
    org = draft.trigger_organization_id
    ids = draft.trigger_project_ids
    if not ids or not org:
        raise HTTPException(422, "Choose the organization and at least one repository.")
    tracker = crud_tracker.get(db, id=tracker_id, account_id=str(user.account_id))
    if (
        not tracker
        or tracker.is_deleted
        or not tracker.is_active
        or not tracker.is_valid
    ):
        raise HTTPException(422, "Check the connection first.")
    events = draft.trigger_event_types or []
    if not events or not set(events) <= EVENTS.get(
        getattr(tracker.tracker_type, "value", tracker.tracker_type), set()
    ):
        raise HTTPException(422, "Choose events this tracker sends.")
    rows = flow_creation.projects(db, user, tracker_id, org, ids=ids)
    if isinstance(rows, int) or len(rows) != len(ids):
        raise HTTPException(422, "Choose repositories still available on this tracker.")
    return f"{tracker.name} · " + ", ".join(e.replace("_", " ") for e in events), [
        p.slug or p.name for p in rows
    ]


def _access(
    db: Session, user: models.User, flow: models.Flow, repo: str | None
) -> tuple[Any, list[dict[str, Any]], list[str]]:
    """Evaluate the future runtime identity without issuing a token or calling a tool."""
    from preloop.api.endpoints.effective_access import _view
    from preloop.api.endpoints.tools import BUILTIN_TOOLS

    if not (
        tool_sets.can_manage(db, user)
        and holds_permission(db, user, "view_tools")
        and holds_permission(db, user, "view_policies")
    ):
        return None, [], ["Ask an admin to check the flow’s tool rules."]
    account = crud_account.get(db, id=user.account_id)
    subject = (
        access.resolve_flow_subject(db, account, flow, future_clone=True)
        if account
        else None
    )
    if not subject:
        return None, [], ["The execution identity could not be verified."]
    builtin = {str(t["name"]) for t in BUILTIN_TOOLS}
    ids = {
        **{n: f"builtin/{n}" for n in builtin},
        **_tool_ids(flow.allowed_mcp_tools, builtin),
    }
    names = tool_names(flow.allowed_mcp_tools)
    if not names and not repo:
        return subject.owner.id, [], ["No tools selected for this flow."]
    tools: Any = flow.allowed_mcp_tools
    unresolved = [
        t
        for t in (tools or [])
        if isinstance(t, dict)
        and t.get("server_name") not in (None, "preloop-mcp")
        and not t.get("server_id")
    ]
    if unresolved:
        servers = {
            (server, name): sid
            for sid, server, name in access_samples.tool_choices(db, user.account_id)
        }
        for tool in unresolved:
            name = tool.get("tool_name") or tool.get("name")
            if not isinstance(name, str):
                continue
            server = servers.get((tool["server_name"], name))
            if server:
                ids[name] = f"{server}/{name}"
            else:
                ids.pop(name, None)
    rules = [n for _, n in access_samples.rule_targets(db, user.account_id)]
    calls = choose_flow_samples(
        recent=[],
        rule_names=rules,
        before=[],
        after=names,
        reviewing=False,
        known=set(ids),
    )
    # Keep one boundary example even if several rules matched.
    if repo:
        calls = [call for call in calls if call[1] != "outside"][:4]
        outside = next(
            (name for name in names if name in ids and _reads(name)), "get_pull_request"
        )
        if outside in ids:
            calls.append((outside, "outside"))
    rows = []
    for name, reason in calls:
        target = "example/unselected" if reason == "outside" else repo
        args = {"repository": target, "pull_request": f"{target}#1"} if target else {}
        try:
            preview = access.preview_access(
                db,
                account_id=user.account_id,
                subject_kind="flow",
                subject_id="",
                tool_id=ids[name],
                arguments=args,
                flow=subject,
            )
        except (ValueError, LookupError):
            continue
        preview.scope = "proposed"
        preview.assignments = []
        label = name.replace("_", " ").capitalize()
        tracker_tool = ids[name].startswith("builtin/") and any(
            part in name
            for part in (
                "pull_request",
                "issue",
                "comment",
                "merge_request",
                "repository",
            )
        )
        if tracker_tool:
            preview.credential = {
                "upstream": {"mode": "shared", "auth_type": "tracker"}
            }
            if preview.outcome == "approval_required":
                preview.unknowns.append(
                    "The tracker checks its own permissions after approval."
                )
            elif reason != "outside":
                preview.stages.append(
                    access.Stage(
                        "provider",
                        "Tracker",
                        "unknown",
                        "The tracker decides access to this repository",
                    )
                )
        if reason == "outside" and repo:
            label = "Start from a repository outside this selection"
            preview.stages.append(
                access.Stage(
                    "trigger", "Repository", "block", "Outside the event selection"
                )
            )
        elif repo and tracker_tool:
            label += f" in {repo}"
        preview.outcome, preview.controlling = access.combine_stages(preview.stages)
        rows.append(
            dict(
                tool_id=ids[name],
                tool_name=name,
                label=label,
                server_name="Preloop"
                if ids[name].startswith("builtin/")
                else "Connected server",
                reason=reason,
                read_only=_reads(name),
                preview=_view(db, user, preview).model_dump(mode="json"),
            )
        )
    return (
        subject.owner.id,
        rows,
        (
            ["Some tools could not be evaluated."]
            if len(rows) < len(calls) or set(names) - set(ids)
            else []
        ),
    )


def _runtime(
    db: Session, user: models.User, flow: models.Flow, needs: list[str]
) -> tuple[str, bool]:
    """Check execution identity, compatibility and current runner availability.

    Args:
        db: Database session.
        user: The person creating the flow.
        flow: The flow about to be created, not yet stored.
        needs: Collects what is missing before the flow can run.

    Returns:
        Where the flow runs, in words, and whether it runs there with the
        server fallback's model instead of its own.
    """
    from preloop.api.endpoints.flows import _caller_may_use_runner
    from preloop.services.agent_control_dispatch import control_offline_reason
    from preloop.services.host_exec import (
        harness_pinned_runner_id,
        runner_has_host_exec_profile,
    )

    config: Any = flow.agent_config or {}
    if config.get("chat_account_assistant"):
        defaults = [m for m in model_choices(db, user) if m.is_default and m.account_id]
        if len(defaults) != 1:
            needs.append("Choose one account default model for chat.")
        return "Chat assistant · Account default model", False
    if config.get("execution_path") == "persistent" or config.get("chat_agent_relay"):
        require(db, user, "view_agents")
        try:
            agent_id = UUID(str(config.get("target_agent_id")))
        except ValueError as exc:
            raise HTTPException(422, "Choose a connected agent.") from exc
        agent = crud_managed_agent.get_for_account(
            db, account_id=str(user.account_id), agent_id=str(agent_id)
        )
        if (
            not agent
            or agent.lifecycle_state != "active"
            or not filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent])
        ):
            raise HTTPException(422, "Choose an available agent.")
        if control_offline_reason(db, agent):
            needs.append("Connect this agent before enabling the flow.")
        return "Connected agent", False
    harness = config.get("harness")
    host = is_host_exec_agent_type(flow.agent_type) or host_exec_effective_profile(
        flow.agent_type, config
    )
    if not (host or harness or flow.ai_model_id):
        needs.append("Choose a compatible runner and model.")
    grant = flow_executor_eligibility(db, flow)
    if not grant.eligible:
        needs.append(grant.message or "Choose a model available on this runner.")
    pool = runner_service.resolve_runner_pool(flow, db=db)
    if host or harness or pool:
        pin = harness_pinned_runner_id(config)
        choices = crud_flow_runner.find_matching(
            db, account_id=user.account_id, pool=pool or "auto"
        )

        def eligible(runner: Any) -> bool:
            if not _caller_may_use_runner(db, user, runner, harness=harness):
                return False
            if harness:
                return runner_service.runner_eligible_for_harness(
                    db,
                    runner,
                    account_id=user.account_id,
                    harness=harness,
                    model=config.get("harness_model"),
                    pool=pool,
                    pinned_runner_id=pin,
                )[0]
            if host:
                profile = host_exec_effective_profile(flow.agent_type, config)
                return bool(
                    profile
                    and runner_has_host_exec_profile(
                        runner, profile, agent_type=flow.agent_type
                    )
                )
            return (runner.capabilities or {}).get("docker_available") is True

        if any(eligible(r) for r in choices):
            return f"Private runner · {pool or 'automatic'}", False
        if harness_fallback_mode(config) != HARNESS_FALLBACK_SERVER:
            needs.append("No eligible private runner. Check the pool and profile.")
            return f"Private runner · {pool or 'automatic'}", False
    account = crud_account.get(db, id=user.account_id)
    minutes = getattr(account, "hosted_minutes_remaining", None)
    if minutes is not None and minutes <= 0:
        needs.append("No hosted minutes left. Select a compatible private pool.")
    fallback = bool(host or harness or pool)
    if not is_hosted_instance():
        return "This installation", fallback
    return "Hosted fallback" if fallback else "Hosted runner", fallback


CHECKS_REQUIRED = (
    "Enter the test or lint command for this repository, or choose docs only for now."
)


def checks_undecided(draft: schemas.FlowCreate) -> bool:
    """Whether nobody has said how this flow checks the repository's code.

    The implementation presets ship a placeholder check that refuses every
    code change. Saving it unread means the first run does the work and then
    cannot publish it.

    Args:
        draft: The flow about to be created.

    Returns:
        True when the placeholder is still there without the explicit choice
        to publish documentation changes only.
    """
    clone = draft.git_clone_config
    policy = clone.verification if clone and clone.enabled else None
    return bool(policy and policy.needs_repository_checks and not policy.docs_only)


def plan(
    db: Session, user: models.User, draft: schemas.FlowCreate, fingerprint: str
) -> dict[str, Any]:
    """Bind visible consequences, current eligibility and sample decisions to a draft."""
    trigger, repositories = _trigger(db, user, draft)
    flow = models.Flow(
        **draft.model_dump(exclude={"account_id"}),
        account_id=user.account_id,
        created_by_user_id=user.id,
    )
    needs: list[str] = []
    if draft.chat_alias and not flow_creation.chat_ready(db, user.account_id):
        needs.append("Connect chat before enabling this alias.")
    runner, uses_fallback = _runtime(db, user, flow, needs)
    owner, samples, unknowns = _access(
        db, user, flow, repositories[0] if repositories else None
    )
    price = None
    model_name = None
    model_id = draft.ai_model_id
    if uses_fallback:
        config = runner_service.unwrap_agent_config(draft.agent_config)
        fallback = runner_service.resolve_fallback_server_model(
            db,
            account_id=user.account_id,
            wanted=config.get("fallback_model_identifier"),
        )
        if not fallback:
            raise HTTPException(422, "Choose an available fallback model.")
        model_id = fallback.id
    if model_id:
        current = model_choices(db, user, [model_id])
        if not current:
            raise HTTPException(422, "Choose an available model.")
        model = current[0]
        model_name = (
            model.name
            if model.account_id
            else public_built_in_model(model, account_has_default=False).name
        )
        if holds_permission(db, user, "view_cost"):
            quote = get_effective_pricing(
                db, account_id=user.account_id, ai_model=model
            )
            if quote.source != "none":
                price = dict(
                    currency=quote.currency, **quote.price.model_dump(exclude_none=True)
                )
    undecided = checks_undecided(draft)
    result = dict(
        trigger=trigger,
        repositories=repositories,
        runner=runner,
        model=model_name,
        price=price,
        requirements=needs,
        blockers=[
            # Also for a paused flow: nothing asks again when it is resumed.
            *([CHECKS_REQUIRED] if undecided else []),
            *(needs if draft.is_enabled else []),
        ],
        checks_required=undecided,
        samples=samples,
        unknowns=unknowns,
        tools=tool_names(draft.allowed_mcp_tools),
    )
    result["plan_digest"] = review_checks.digest(
        user.account_id, user.id, owner, fingerprint, result
    )
    return result


def preset_requirements(
    db: Session, user: models.User, rows: list[models.Flow]
) -> dict[UUID, str]:
    """Describe usable event connections without revealing hidden trackers."""
    notes: dict[UUID, str] = {}
    tracker_rows = [
        row
        for row in rows
        if row.trigger_event_source
        not in ("manual", "webhook", "schedule", "flow_execution", "chat")
        and row.trigger_event_types
        and row.trigger_event_types != ["webhook"]
    ]
    if tracker_rows:
        allowed = all(holds_permission(db, user, right) for right in TRACKER_RIGHTS)
        kinds = flow_creation.connected_kinds(db, user.account_id) if allowed else set()
        for row in tracker_rows:
            events = set(getattr(row, "trigger_event_types", []))
            if not allowed:
                notes[row.id] = "Tracker access required"
            elif any(events & EVENTS.get(kind, set()) for kind in kinds):
                notes[row.id] = "Tracker connected · Choose repositories"
            else:
                notes[row.id] = "Connect a compatible tracker"
    chat_rows = [row for row in rows if row.trigger_event_source == "chat"]
    if chat_rows:
        ready = flow_creation.chat_ready(db, user.account_id)
        for row in chat_rows:
            notes[row.id] = "Chat connected" if ready else "Connect chat"
    return notes
