"""Read-only checks shared by review setup and guided repair."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_tracker, review_scope
from preloop.models.crud.tracker import visible_project
from preloop.schemas.ai_model_pricing import AIModelPricingResponse
from preloop.schemas.ci_execution import (
    CiReviewBinding,
    ci_review_event,
    parse_stored_review_binding,
)
from preloop.services import effective_access as access
from preloop.services.action_catalogue import definitions
from preloop.services.flow_execution_limits import parse_execution_limits
from preloop.services.review_reference import REFERENCE, ReviewSize
from preloop.services.review_publication import (
    normalize_repository,
    parse_pull_request_url,
    trigger_pull_request,
)
from preloop.sync.exceptions import TrackerError

# How far back the account's own cache use still says what to expect.
CACHE_SHARE_WINDOW = timedelta(days=30)

# Public reasons shared by the preview, apply refusal and saved retry receipt.
REPAIR_RUNNER_UNAVAILABLE = (
    "The selected runner pool cannot run this flow. Check its capabilities."
)
REPAIR_READ_ONLY = (
    "Start this read-only review through its configured CI or pull request event."
)


def digest(*values: Any) -> str:
    """Bind reviewed inputs without sending credentials or raw policy facts."""
    data = json.dumps(values, sort_keys=True, default=str).encode()
    return hashlib.sha256(data).hexdigest()


def template(action_id: str) -> dict[str, Any]:
    """Get the catalogue consequence for an already authorized action."""
    return next(
        a.preview.model_dump() for a in definitions().actions if a.id == action_id
    )


def repository_name(project: models.Project) -> str:
    """Return the tracker's canonical project path, never a caller-supplied URL."""
    metadata = project.meta_data or {}
    if metadata.get("project_key") and metadata.get("repository_slug"):
        return normalize_repository(
            f"{metadata['project_key']}/{metadata['repository_slug']}"
        )
    return normalize_repository(
        metadata.get("full_name")
        or metadata.get("path_with_namespace")
        or (
            project.slug
            if "/" in (project.slug or "")
            else f"{project.organization.name}/{project.name}"
        )
    )


def samples(
    db: Session,
    user: models.User,
    flow: models.Flow,
    project: models.Project,
    *,
    creating: bool,
    pull: str | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """Return the runtime principal id for binding and safe sample results."""
    account = crud_account.get(db, id=user.account_id)
    subject = (
        access.resolve_flow_subject(db, account, flow, future_clone=creating)
        if account
        else None
    )
    owner = subject.owner.id if subject else None
    repo = repository_name(project)
    rows = []
    for reason, tool, label in (
        ("read", "get_pull_request", f"Read the diff in {repo}"),
        ("write", "update_pull_request", f"Post a review in {repo}"),
        ("outside", "update_pull_request", "Start a review outside this selection"),
    ):
        target = repo if reason != "outside" else "example/unselected"
        arguments: dict[str, Any] = {
            "pull_request": pull if pull and reason != "outside" else f"{target}#1"
        }
        if reason == "read":
            arguments["include_diff"] = True
        else:
            arguments["review_action"] = "comment"
        try:
            if subject is None:
                raise access.PreviewNotFoundError("Flow owner unknown")
            preview = access.preview_access(
                db,
                account_id=user.account_id,
                subject_kind="flow",
                subject_id=str(subject.flow_id or ""),
                tool_id=f"builtin/{tool}",
                arguments=arguments,
                flow=subject,
            )
        except access.PreviewNotFoundError:
            stage = access.Stage(
                "flow", "Reviewer", "unknown", "Flow owner or tool unavailable"
            )
            preview = access.Preview("indeterminate", "proposed", stage, stages=[stage])
        # A person allowed to run a flow need not have directory access to
        # its execution identity or that member's inherited assignments.
        preview.assignments = []
        preview.scope = "proposed"
        preview.credential = {"upstream": {"mode": "shared", "auth_type": "tracker"}}
        if reason == "outside":
            limited = creating or bool(flow.trigger_project_ids)
            preview.stages.append(
                access.Stage(
                    "trigger",
                    "Repository",
                    "block" if limited else "unknown",
                    "Outside the event selection"
                    if limited
                    else "No repository filter on this flow",
                )
            )
        elif (reason == "write" or creating) and preview.outcome != "approval_required":
            preview.stages.append(
                access.Stage(
                    "provider",
                    "Tracker",
                    "unknown",
                    "Posting rights depend on the tracker"
                    if reason == "write"
                    else "The tracker decides read access",
                )
            )
        preview.outcome, preview.controlling = access.combine_stages(preview.stages)
        if preview.outcome == "approval_required":
            preview.unknowns.append(
                "The tracker checks its own permissions after approval."
            )
        rows.append(
            {
                "tool_id": f"builtin/{tool}",
                "tool_name": tool,
                "label": label,
                "server_name": "tracker",
                "read_only": reason == "read",
                "reason": reason,
                "preview": asdict(preview),
            }
        )
    return owner, rows


def access_problem(rows: list[dict[str, Any]]) -> str | None:
    """Distinguish unknown provider rights from a missing gateway evaluation."""
    for row in rows:
        if row["reason"] == "outside":
            continue
        preview = row["preview"]
        if preview["outcome"] == "blocked":
            return "A rule or tool restriction refuses this review. Check access and recheck."
        if any(
            stage["outcome"] == "unknown" and stage["key"] != "provider"
            for stage in preview["stages"]
        ):
            return (
                "Could not verify the reviewer’s access. Check the rules and recheck."
            )
    return None


def event_identity(event: dict[str, Any]) -> dict[str, str]:
    """Read the recorded PR, revision and target branch across webhook formats."""
    payload = event.get("payload") or {}
    attrs = payload.get("object_attributes") or {}
    pr = payload.get("pull_request") or {}
    bb = payload.get("pullrequest") or {}
    repo, number = trigger_pull_request(event)
    name = (payload.get("repository") or {}).get("full_name") or (
        payload.get("project") or {}
    ).get("path_with_namespace")
    return {
        "repository": normalize_repository(repo or name),
        "number": str(
            number or pr.get("number") or attrs.get("iid") or bb.get("id") or ""
        ),
        "head": str(
            (pr.get("head") or {}).get("sha")
            or (attrs.get("last_commit") or {}).get("id")
            or attrs.get("sha")
            or ((bb.get("source") or {}).get("commit") or {}).get("hash")
            or (bb.get("fromRef") or {}).get("latestCommit")
            or ""
        ).lower(),
        "branch": str(
            (pr.get("base") or {}).get("ref")
            or attrs.get("target_branch")
            or ((bb.get("destination") or {}).get("branch") or {}).get("name")
            or (bb.get("toRef") or {}).get("displayId")
            or ""
        ).removeprefix("refs/heads/"),
    }


async def _metadata(client: Any, kind: str, repo: str, number: str) -> dict[str, str]:
    """Read current provider metadata without running a tool or posting anything."""
    if kind in {"github", "gitlab"}:
        data = (
            await client.get_merge_request(number, metadata_only=True)
            if kind == "gitlab"
            else await client.get_pull_request(number, metadata_only=True)
        )
        path, identifier = parse_pull_request_url(data.get("url"))
        return {
            "repository": path or "",
            "number": identifier or "",
            "head": data.get("head_sha") or "",
            "branch": data.get("target_branch") or "",
            "state": data.get("state") or "",
        }
    data = await client.get_pull_request(int(number), repo)
    if kind == "azure_devops":
        repository = data.get("repository") or {}
        project = (repository.get("project") or {}).get("name")
        path = f"{client.organization}/{project}/{repository.get('name')}"
        return {
            "repository": normalize_repository(path),
            "number": str(data.get("pullRequestId")),
            "head": (data.get("lastMergeSourceCommit") or {}).get("commitId") or "",
            "branch": (data.get("targetRefName") or "").removeprefix("refs/heads/"),
            "state": data.get("status") or "",
        }
    source, dest = data.get("source") or {}, data.get("destination") or {}
    target = data.get("toRef") or {}
    repository = target.get("repository") or {}
    path = (dest.get("repository") or {}).get("full_name") or (
        f"{(repository.get('project') or {}).get('key')}/{repository.get('slug')}"
    )
    return {
        "repository": normalize_repository(path),
        "number": str(data.get("id")),
        "head": (source.get("commit") or {}).get("hash")
        or (data.get("fromRef") or {}).get("latestCommit")
        or "",
        "branch": (dest.get("branch") or {}).get("name")
        or target.get("displayId")
        or "",
        "state": data.get("state") or "",
    }


def _matches_ci_repository(
    binding: CiReviewBinding,
    flow: models.Flow,
    event: dict[str, Any],
) -> bool:
    """Check a server-owned CI snapshot against the current dedicated clone."""
    config = flow.git_clone_config or {}
    repositories = config.get("repositories") or []
    if not isinstance(repositories, list) or len(repositories) != 1:
        return False
    repo = repositories[0]
    return (
        binding.flow_id == flow.id
        and binding.account_id == flow.account_id
        and flow.trigger_event_source
        in (None, "", "manual", "webhook", str(binding.tracker_id))
        and flow.trigger_project_ids == [str(binding.project_id)]
        and config.get("enabled") is True
        and isinstance(repo, dict)
        and repo.get("tracker_id") == str(binding.tracker_id)
        and repo.get("project_id") == str(binding.project_id)
        and not repo.get("repository_url")
        and all(event.get(k) == v for k, v in ci_review_event(binding).items())
    )


async def repair_check(
    db: Session,
    user: models.User,
    flow: models.Flow,
    event: dict[str, Any],
    admission_blockers: list[str],
    *,
    check: str,
    target_issues: list[str] | None,
    stored_binding: Any,
) -> dict[str, Any]:
    """Verify the original tracked destination and return safe, digestible evidence."""
    from preloop.api.common import get_tracker_client
    from preloop.services.kill_switch import flows_halted
    from preloop.services.read_only_review import (
        ReadOnlyHumanTriggerError,
        reject_human_read_only_trigger,
    )
    from preloop.services.runner_service import (
        RunnerCapabilityError,
        validate_runner_capabilities,
    )

    from preloop.plugins.account_hooks import (
        ACTION_FLOW_RUN,
        AuthorizationContext,
        authorize,
        get_authorizer,
    )
    from preloop.api.auth.permissions import has_permission

    if get_authorizer() is not None:
        context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
        if not authorize(context, ACTION_FLOW_RUN, flow).allowed:
            admission_blockers.append("Run access was revoked.")
    if flows_halted(db, user.account_id):
        admission_blockers.append("Runs are halted for this account.")
    if flow.agent_type == "mcp_code":
        admission_blockers.append("Start a new run from the reviewed Code Mode flow.")
    if getattr(flow, "builtin_agent", False) is True:
        admission_blockers.append("Open the original conversation to continue.")
    try:
        reject_human_read_only_trigger(flow)
        validate_runner_capabilities(db, flow, {"trigger_event_data": event})
    except RunnerCapabilityError:
        admission_blockers.append(REPAIR_RUNNER_UNAVAILABLE)
    except ReadOnlyHumanTriggerError:
        admission_blockers.append(REPAIR_READ_ONLY)
    result: dict[str, Any] = {"check": check, "samples": [], "target": None}
    if admission_blockers or target_issues is None or target_issues:
        return result
    # Only edits require verified evidence. A sign-in or rule simulation
    # without edits reports its findings alongside the effects of retrying.
    blockers = target_issues
    kind = str(event.get("source") or "").lower()
    event_type = str(event.get("type") or event.get("event_type") or "")
    payload = event.get("payload") or {}
    fields = payload if isinstance(payload, dict) else {}
    attrs = fields.get("object_attributes")
    is_pr = (
        event_type.startswith(("pull_request", "merge_request"))
        or any(fields.get(k) for k in ("pull_request", "pullrequest"))
        or bool(
            isinstance(attrs, dict)
            and attrs.get("iid")
            and kind == "gitlab"
            and "merge" in event_type
        )
    )
    if not (is_pr or check in {"signin", "rule"}):
        return result
    if not isinstance(payload, dict) or any(
        payload.get(key) and not isinstance(payload[key], dict)
        for key in (
            "pull_request",
            "pullrequest",
            "object_attributes",
            "project",
            "repository",
        )
    ):
        blockers.append("The original event has no usable repository details.")
        return result
    if not all(
        has_permission(user, key, db)
        for key in ("view_trackers", "view_projects", "view_organizations")
    ):
        blockers.append("Ask a tracker owner to verify the original repository.")
        return result
    stale = "The original repository or pull request changed. Wait for a fresh event."
    binding = parse_stored_review_binding(stored_binding) if stored_binding else None
    if isinstance(binding, CiReviewBinding):
        # Restricted CI selects the dedicated clone, independently of webhook
        # filters. The event alone cannot opt into this path.
        if not _matches_ci_repository(binding, flow, event):
            blockers.append(stale)
            return result
        tid = binding.tracker_id
    else:
        try:
            tid = UUID(str(flow.trigger_event_source))
        except ValueError:
            blockers.append("This flow has no repository tracker. Connect one first.")
            return result
    if event.get("tracker_id") and str(event["tracker_id"]) != str(tid):
        blockers.append(stale)
        return result
    tracker = crud_tracker.get(db, id=tid, account_id=str(user.account_id))
    if not tracker or not tracker.is_active or not tracker.is_valid:
        blockers.append(
            "The flow’s tracker is missing or inactive. Reconnect it first."
        )
        return result
    recorded = payload.get("project" if kind == "gitlab" else "repository") or {}
    recorded_repo = recorded.get("path_with_namespace") or recorded.get("full_name")
    if recorded_repo and not isinstance(recorded_repo, str):
        blockers.append("The original repository path is invalid.")
        return result
    if kind in {"github", "gitlab"} and (
        not event.get("tracker_id")
        or not event.get("project_id")
        or recorded.get("id") is not None
    ):
        identifier = recorded.get("id")
        path = recorded_repo if isinstance(recorded_repo, str) else ""
        if identifier is not None and (
            type(identifier) not in (str, int) or not str(identifier).strip()
        ):
            blockers.append("The original repository ID is invalid.")
            return result
        if identifier is None and not path:
            blockers.append("The event is missing the repository ID and full path.")
            return result
        candidates = review_scope.repository_candidates(
            db,
            user.account_id,
            tid,
            str(identifier) if identifier is not None else "",
            path,
        )
        if len(candidates) != 1:
            blockers.append(
                "More than one repository matches this event on the flow’s tracker."
                if candidates
                else "The original repository was not found on the flow’s tracker."
            )
            return result
        pid = candidates[0]
        if event.get("project_id") and str(event["project_id"]) != str(pid):
            blockers.append(stale)
            return result
        if (
            not isinstance(binding, CiReviewBinding)
            and event_type
            and event_type not in (flow.trigger_event_types or [])
        ):
            blockers.append("This event is no longer selected. Wait for a fresh event.")
            return result
    else:
        try:
            pid = UUID(str(event.get("project_id")))
        except ValueError:
            blockers.append("The original repository ID is missing or invalid.")
            return result
    project = visible_project(db, user.account_id, tid, pid)
    if (
        not project
        or (
            flow.trigger_project_ids
            and str(pid) not in map(str, flow.trigger_project_ids)
        )
        or kind
        != str(getattr(tracker.tracker_type, "value", tracker.tracker_type)).lower()
        or (
            flow.trigger_organization_id
            and str(flow.trigger_organization_id) != str(project.organization_id)
        )
    ):
        blockers.append(stale)
        return result
    target = event_identity(event)
    repo = repository_name(project)
    result["project_id"] = str(pid)
    recorded_number = (
        (payload.get("pull_request") or {}).get("number")
        or (payload.get("object_attributes") or {}).get("iid")
        or (payload.get("pullrequest") or {}).get("id")
    )
    if (recorded_repo and normalize_repository(recorded_repo) != repo) or (
        recorded_number and str(recorded_number) != target["number"]
    ):
        blockers.append(stale)
        return result
    result["target"] = target
    result["tracker_revision"] = str(tracker.updated_at)
    if not is_pr and check == "signin":
        try:
            async with asyncio.timeout(8):
                client = await get_tracker_client(
                    project.organization_id, pid, db, user, request_timeout=5
                )
                await client.get_project_metadata(str(project.identifier))
        except (TrackerError, HTTPException, TimeoutError, OSError, ValueError):
            blockers.append("Check failed. Reconnect the tracker and recheck.")
        result["target"] = None
        return result
    if (
        not is_pr
        or not repo
        or repo != target["repository"]
        or not target["number"].isdigit()
        or not target["head"]
    ):
        blockers.append(stale)
        return result
    try:
        async with asyncio.timeout(8):
            client = await get_tracker_client(
                project.organization_id, pid, db, user, request_timeout=5
            )
            live = await _metadata(client, kind, repo, target["number"])
    except (
        TrackerError,
        HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ):
        blockers.append(
            "Could not verify the pull request. Check the tracker sign-in and recheck."
        )
        return result
    current = visible_project(db, user.account_id, tid, pid)
    if (
        current is None
        or repository_name(current) != repo
        or str(tracker.updated_at) != result["tracker_revision"]
    ):
        blockers.append(stale)
        return result
    if live["head"].lower() != target["head"]:
        blockers.append("The pull request head changed. Wait for a fresh event.")
    elif (
        live["state"].lower() not in {"open", "opened", "active"}
        or any(live[key] != target[key] for key in ("repository", "number"))
        or (target["branch"] and target["branch"] != live["branch"])
    ):
        blockers.append(stale)
    else:
        target["branch"] = live["branch"]
        reference = (payload.get("pull_request") or {}).get("html_url") or (
            payload.get("object_attributes") or {}
        ).get("url")
        if parse_pull_request_url(reference) != (repo, target["number"]):
            reference = f"{repo}#{target['number']}"
        result["principal"], result["samples"] = samples(
            db, user, flow, current, creating=False, pull=reference
        )
        problem = access_problem(result["samples"])
        if problem:
            blockers.append(problem)
    return result


def _supports_review(model: models.AIModel) -> bool:
    """Check the protocol required by the hosted reviewer."""
    meta = model.meta_data or {}
    if not isinstance(meta, dict):
        return False
    gateway = meta.get("gateway") or {}
    if not isinstance(gateway, dict):
        return False
    provider = model.provider_name.strip().lower()
    native = gateway.get("responses_api", meta.get("responses_api")) == "native"
    return (
        gateway.get("enabled") is True
        or provider == "openai"
        or (native and provider in {"openai-codex", "openai-compatible", "custom"})
    )


def _complete_quote(quote: AIModelPricingResponse) -> bool:
    """Accept zero, but never silently substitute zero for a missing token rate."""
    rates = quote.price
    if (
        quote.source == "none"
        or len(quote.currency or "") != 3
        or not quote.currency.isascii()
        or not quote.currency.isalpha()
        or any(
            not math.isfinite(price) or price < 0
            for price in rates.model_dump(exclude_none=True).values()
        )
    ):
        return False
    if rates.input_per_1m is not None or rates.output_per_1m is not None:
        return rates.input_per_1m is not None and rates.output_per_1m is not None
    return rates.blended_per_1m is not None or (
        rates.request_price is not None and rates.cached_input_per_1m is None
    )


def _reviewers(
    db: Session,
    user: models.User,
    ids: list[UUID],
) -> dict[str, tuple[models.AIModel, AIModelPricingResponse]]:
    """Apply identical visibility, execution and price checks to choices and saves."""
    from preloop.models.crud import crud_ai_model
    from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable
    from preloop.services.ai_model_pricing import get_effective_pricing_bulk
    from preloop.services.built_in_models import (
        built_in_models_enabled,
        is_available_built_in_model,
    )
    from preloop.services.hosted_spend_guard import hosted_model_selectable
    from preloop.services.model_executor_eligibility import model_executor_eligibilities

    rows = crud_ai_model.get_by_ids(db, ids).values()
    visible = list(
        filter_viewable(
            db,
            user,
            VISIBLE_AI_MODEL,
            [row for row in rows if row.account_id == user.account_id],
        )
    )
    if built_in_models_enabled():
        visible.extend(
            row
            for row in rows
            if row.account_id is None and is_available_built_in_model(row)
        )
    candidates = [
        model
        for model in visible
        if model.model_kind == "llm"
        and hosted_model_selectable(model)
        and _supports_review(model)
    ]
    grants = model_executor_eligibilities(db, candidates, user)
    eligible = [
        model for model in candidates if grants[str(model.id)]["hosted"].eligible
    ]
    prices = get_effective_pricing_bulk(
        db, account_id=user.account_id, ai_models=eligible
    )
    return {str(model.id): (model, prices[str(model.id)]) for model in eligible}


def reviewer_price(
    db: Session, user: models.User, model_id: UUID
) -> tuple[models.AIModel, AIModelPricingResponse]:
    """Revalidate the selected registration and current price before use."""
    selection = _reviewers(db, user, [model_id]).get(str(model_id))
    if not selection or not _complete_quote(selection[1]):
        raise HTTPException(422, "Choose a priced model available for hosted review.")
    return selection


def _attempts(db: Session, user: models.User, preset: models.Flow) -> list[Any]:
    """Read usage only from visible reviewer flows in the caller's account."""
    from preloop.models.crud import review_scope
    from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable

    flows = review_scope.flows_from_preset(
        db, account_id=user.account_id, preset_id=preset.id
    )
    ids = [row.id for row in filter_viewable(db, user, VISIBLE_FLOW, flows)]
    return review_scope.comparable_usage(db, user.account_id, ids)


def _cache_shares(db: Session, user: models.User, ids: list[UUID]) -> dict[str, float]:
    """Return the share of input this account's requests read from cache."""
    from preloop.models.crud import crud_api_usage

    return crud_api_usage.observed_cache_shares(
        db,
        account_id=user.account_id,
        ai_model_ids=ids,
        since=datetime.now(timezone.utc) - CACHE_SHARE_WINDOW,
    )


def reviewer_choices(
    db: Session, user: models.User, preset: models.Flow, ids: list[UUID]
) -> dict[str, Any]:
    """Return only eligible IDs, with a price when the caller can see costs."""
    from preloop.services.work_selection import holds_permission

    eligible = _reviewers(db, user, ids)
    if not eligible or not holds_permission(db, user, "view_cost"):
        return {
            key: None for key, (_, quote) in eligible.items() if _complete_quote(quote)
        }
    attempts = _attempts(db, user, preset)
    shares = _cache_shares(db, user, [model.id for model, _ in eligible.values()])
    return {
        key: _quoted_estimate(
            attempts,
            quote,
            parse_execution_limits(preset.agent_config).max_usd,
            shares.get(key),
        )
        for key, (_, quote) in eligible.items()
    }


def estimate(
    db: Session,
    user: models.User,
    preset: models.Flow,
    quote: AIModelPricingResponse | None,
) -> dict[str, Any]:
    """Reprice complete, visible reviewer attempts at the selected model's rates."""
    from preloop.services.work_selection import holds_permission

    if not holds_permission(db, user, "view_cost"):
        return {"per_review": None, "samples": 0, "basis": "Cost access required."}
    attempts = _attempts(db, user, preset)
    if quote is None:
        # Legacy callers request coverage before selecting a model.
        costs = [
            float(attempt.cost)
            for attempt in attempts
            if attempt.requests and attempt.priced == attempt.requests
        ]
        return {
            "per_review": sum(costs) / len(costs) if costs else None,
            "samples": len(costs),
            "basis": (
                f"Average of {len(costs)} recent reviews at their original prices."
                if costs
                else "Estimate unavailable. No fully priced reviews to compare."
            ),
        }
    model_id = str(quote.ai_model_id)
    return _quoted_estimate(
        attempts,
        quote,
        parse_execution_limits(preset.agent_config).max_usd,
        _cache_shares(db, user, [UUID(model_id)]).get(model_id),
    )


def _quoted_estimate(
    attempts: list[Any],
    quote: AIModelPricingResponse,
    limit_usd: float | None = None,
    cached_share: float | None = None,
) -> dict[str, Any]:
    """Estimate one review from visible attempts or reference usage.

    Reviews this model ran carry their own cached input. For any other source
    the cached part comes from what the account has seen this model do, and
    without that history nothing is taken as cached: how much a provider caches
    differs too much between models to promise a saving.

    Args:
        attempts: Up to a hundred recent attempts in this account.
        quote: Selected registration's effective rates.
        limit_usd: Stop limit copied from the preset at creation.
        cached_share: Cached part of this account's input on this model, or
            None when it has too little use of it to tell.

    Returns:
        An estimate with its basis, range and sample size.
    """
    rate = quote.price
    result: dict[str, Any] = dict(
        tier="unavailable",
        per_review=None,
        low=None,
        high=None,
        samples=0,
        attempts=len(attempts),
        currency=quote.currency,
        limit_usd=limit_usd,
        sizes=None,
        reference_version=None,
        cached_share=None,
        basis="This model has no complete price set.",
    )
    if not _complete_quote(quote):
        return result
    result["rate"] = rate.model_dump(exclude_none=True)
    in_rate = (
        rate.input_per_1m if rate.input_per_1m is not None else rate.blended_per_1m or 0
    )
    out_rate = (
        rate.output_per_1m
        if rate.output_per_1m is not None
        else rate.blended_per_1m or 0
    )
    cache_rate = (
        in_rate if rate.cached_input_per_1m is None else rate.cached_input_per_1m
    )

    def price(size: ReviewSize) -> float:
        """Apply the registration's rates to metered units."""
        return (rate.request_price or 0) * size.requests + (
            (size.prompt - size.cached) * in_rate
            + size.cached * cache_rate
            + size.completion * out_rate
        ) / 1e6

    def recached(prompt: int) -> int:
        """Return the cached part to expect of this much input."""
        return round(prompt * (cached_share or 0))

    same, complete = [], []
    for row in attempts:
        if not row.requests or row.status == "FAILED" or row.incomplete:
            continue
        tokens = row.inputs == row.outputs == row.requests
        if not tokens and (in_rate or out_rate or cache_rate):
            continue
        own_row = row.models == 1 and row.model_id == quote.ai_model_id
        prompt = row.prompt or 0
        value = price(
            ReviewSize(
                prompt,
                (row.cached or 0) if own_row else recached(prompt),
                row.completion or 0,
                row.requests,
            )
        )
        if not value and any(result["rate"].values()):
            continue
        if tokens:
            complete.append(value)
        if own_row:
            same.append(value)
    own = len(same) >= 5
    prices = sorted(same if own else complete)
    n = len(prices)
    result["samples"] = n
    caching = (
        f"with {cached_share:.0%} of input cached, as in your recent requests on "
        "this model"
        if cached_share is not None
        else "with no input cached, because this account has too little use of this "
        "model to tell. Caching can make it cost less"
    )
    if n >= 5:
        return dict(
            result,
            cached_share=None if own else cached_share,
            tier="own_model" if own else "own_repriced",
            per_review=sum(prices) / n,
            low=prices[math.ceil(n / 10) - 1],
            high=prices[math.ceil(9 * n / 10) - 1],
            basis=f"Your last {n} reviews on this model."
            if own
            else f"Your last {n} reviews, at this model's prices {caching}. They ran on another model, so this one may read more or less.",
        )
    version, reference = REFERENCE
    sizes = {
        name: price(size._replace(cached=recached(size.prompt)))
        for name, size in reference.items()
    }
    history = (
        f"{n} comparable reviews are too few to estimate from."
        if n
        else "No complete reviews to compare yet."
        if attempts
        else "No reviews have run in this account yet."
    )
    typical = reference["typical"]
    return dict(
        result,
        tier="reference",
        reference_version=version,
        cached_share=cached_share,
        sizes=sizes,
        per_review=sizes["typical"],
        low=sizes["small"],
        high=sizes["large"],
        basis=f"From a reference review at this model's prices: about {typical.prompt / 1e6:.2g}M input tokens, "
        f"{caching}. {history}",
    )


def _approved_connection(tracker: models.Tracker) -> list[Any]:
    """What identifies the connection and sign-in a person approved.

    The row also carries bookkeeping (validation time, ignored deliveries,
    poll status) that background work rewrites, so its ``updated_at`` moves
    without anyone changing the connection. A provider grant refreshes its own
    token; only a credential a person replaces is a different sign-in.
    """
    secret = tracker.credentials_secret
    rotates_itself = tracker.auth_type == "managed_oauth"
    return [
        tracker.id,
        tracker.tracker_type,
        tracker.url,
        tracker.auth_type,
        tracker.is_active,
        tracker.oauth_installation_id,
        tracker.credentials_secret_id,
        secret.version if secret is not None and not rotates_itself else None,
    ]


def setup_plan(
    db: Session,
    user: models.User,
    tracker: models.Tracker,
    project: models.Project,
    preset: models.Flow,
    events: list[str],
    model: models.AIModel,
    quote: AIModelPricingResponse,
) -> dict[str, Any]:
    """Bind the reviewer, sign-in, trigger, model price and evaluated policy to one scope.

    The digest covers only what the person approved. Quote provenance and row
    timestamps stay out: a native tariff records when it was read, so
    including it would refuse every confirmation.
    """
    from preloop.models.crud import review_scope

    hook = review_scope.hook(db, tracker.id, project.id)
    denied = bool(hook and hook.subscription == "denied")
    owner, rows = samples(db, user, preset, project, creating=True)
    problem = access_problem(rows)
    return {
        "name": repository_name(project),
        "samples": rows,
        "blocker": "Tracker hook access was refused." if denied else problem,
        "plan_digest": digest(
            user.id,
            owner,
            _approved_connection(tracker),
            project.id,
            repository_name(project),
            preset.id,
            preset.config_revision,
            events,
            model.id,
            model.provider_name,
            model.model_identifier,
            model.api_endpoint,
            quote.price.model_dump(),
            quote.currency,
            rows,
            denied,
        ),
    }


def first_post(
    db: Session,
    flow: models.Flow,
    tracker: models.Tracker,
    project: models.Project,
    *,
    execution_id: UUID | None = None,
) -> dict[str, Any] | None:
    """Match worker proof to repository, pull request, head and provider handle."""
    from urllib.parse import quote, urlsplit

    from preloop.models.crud import review_scope

    kind = str(getattr(tracker.tracker_type, "value", tracker.tracker_type)).lower()
    repo = repository_name(project)
    for row, event in review_scope.published_candidates(
        db,
        account_id=UUID(str(flow.account_id)),
        flow_id=flow.id,
        provider="bitbucket" if kind == "bitbucket_dc" else kind,
        execution_id=execution_id,
    ):
        target = event_identity(event or {})
        if (
            not event
            or str(event.get("source") or "").lower() != kind
            or row.repository != repo
            or target["repository"] != repo
            or not target["number"].isdigit()
            or target["number"] != row.pull_request
            or not target["head"]
            or row.head_sha
            and row.head_sha.lower() != target["head"]
            or str((event or {}).get("tracker_id")) != str(tracker.id)
            or str((event or {}).get("project_id")) != str(project.id)
        ):
            continue
        link = None
        try:
            host = urlsplit(tracker.url or "")
            if (
                host.scheme == "https"
                and host.hostname
                and not host.username
                and not host.password
            ):
                origin = "https://" + host.netloc
                handle = quote(row.provider_review_id, safe="")
                path = quote(repo, safe="/")
                if kind == "github" and handle.isdecimal():
                    if host.hostname == "api.github.com":
                        origin = "https://github.com"
                    link = f"{origin}/{path}/pull/{row.pull_request}#pullrequestreview-{handle}"
                elif kind == "azure_devops" and host.hostname == "dev.azure.com":
                    from preloop.utils.azure_devops import pull_request_web_url

                    parts = repo.split("/")
                    thread = row.provider_review_id.split(":")[0]
                    if len(parts) == 3 and thread.isdecimal():
                        url = pull_request_web_url(
                            parts[0], parts[1], parts[2], int(row.pull_request)
                        )
                        link = f"{url}?discussionId={thread}"
                elif kind == "bitbucket" and handle.isdecimal():
                    if host.hostname == "api.bitbucket.org":
                        origin = "https://bitbucket.org"
                    link = f"{origin}/{path}/pull-requests/{row.pull_request}#comment-{handle}"
        except ValueError:
            link = None
        return {
            "execution_id": str(row.execution_id),
            "repository": repo,
            "pull_request": row.pull_request,
            "provider_review_id": row.provider_review_id,
            "created_at": row.created_at.isoformat(),
            "review_url": link,
        }
    return None
