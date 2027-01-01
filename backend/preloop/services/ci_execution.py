"""Trusted provider admission and narrow projections for CI review executions."""

import asyncio
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote
from uuid import UUID

import gitlab
import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.models import crud, models
from preloop.models.crud.ci_execution import context_from_binding
from preloop.models.crud.ci_principal import CiAuthorizationContext
from preloop.models.schemas.flow_revision import RevisionCondition
from preloop.schemas.ci_execution import (
    CiReviewBinding,
    CiReviewRequest,
    ci_review_event,
    gitlab_review_url,
)
from preloop.schemas.ci_principal import CiAction
from preloop.services.flow_feedback import feedback_policy
from preloop.services.flow_feedback_provider import feedback_tracker_options
from preloop.services.issue_triage_controller import is_triage_flow
from preloop.services.kill_switch import FlowHaltActiveError, flows_halted
from preloop.services.model_routing import prepare_execution_routing
from preloop.services.no_progress_guard import parse_retry_config
from preloop.services.outbound import guard_session
from preloop.services.read_only_review import (
    public_startup_receipt,
    startup_receipt_status,
)
from preloop.sync.event_normalizer import attach_trigger_subject
from preloop.sync.exceptions import TrackerError, TrackerResponseError
from preloop.sync.trackers.github import GitHubTracker
from preloop.sync.trackers.gitlab import GitLabTracker


class CiReviewDeniedError(PermissionError):
    """Inputs or current authority cannot admit a restricted review."""


class CiReviewUnavailableError(RuntimeError):
    """Trusted provider verification or execution dispatch is unavailable."""

    def __init__(self, execution_id: UUID | None = None) -> None:
        super().__init__("Restricted CI review verification unavailable")
        self.execution_id = execution_id


@dataclass(frozen=True)
class _ProviderRead:
    context: CiAuthorizationContext
    request: CiReviewRequest
    tracker_key: str = field(repr=False)
    tracker_options: dict[str, Any] = field(repr=False)


def _review_flow(db: Session, context: CiAuthorizationContext) -> models.Flow:
    flow = crud.crud_flow.get(db, id=context.flow_id, account_id=context.account_id)
    if (
        flow is None
        or is_triage_flow(db, flow)
        or flow.callable_flows
        or feedback_policy(flow)
        or parse_retry_config(getattr(flow, "agent_config", None)).enabled
    ):
        raise CiReviewDeniedError("Restricted CI requires a single review execution")
    if flows_halted(db, context.account_id):
        raise FlowHaltActiveError("Account flow executions are halted")
    return flow


def _provider_url(provider: str, raw_url: str | None) -> str:
    """Normalize only conventional endpoints; never silently switch hosts."""
    if provider == "github":
        url = (raw_url or "https://github.com").rstrip("/")
        if url not in {"https://github.com", "https://api.github.com"}:
            raise CiReviewDeniedError("Restricted CI GitHub host unsupported")
        return "https://github.com"
    url = (raw_url or "https://gitlab.com").rstrip("/")
    return url[:-7] if url.endswith("/api/v4") else url


def _bound_provider_options(
    context: CiAuthorizationContext,
    options: dict[str, Any],
) -> dict[str, Any]:
    expected = _provider_url(context.tracker_type, context.tracker_url)
    if _provider_url(context.tracker_type, options.get("url")) != expected:
        raise CiReviewDeniedError("Restricted CI provider host binding denied")
    return {**options, "url": expected}


def _provider_source(
    db: Session, context: CiAuthorizationContext, request: CiReviewRequest
) -> _ProviderRead:
    _review_flow(db, context)
    if context.tracker_type not in {"github", "gitlab"}:
        raise CiReviewDeniedError("Restricted CI provider is unsupported")
    tracker = crud.crud_tracker.get(
        db, id=context.tracker_id, account_id=str(context.account_id)
    )
    if tracker is None:
        raise CiReviewDeniedError("Restricted CI integration unavailable")
    try:
        source = _ProviderRead(
            context=context,
            request=request,
            tracker_key=tracker.resolved_api_key or "",
            tracker_options=_bound_provider_options(
                context,
                feedback_tracker_options(db, tracker),
            ),
        )
    except ValueError:
        raise CiReviewUnavailableError() from None
    crud.crud_ci_execution.release_read(db)
    return source


def _load_request_source(
    db: Session, context: CiAuthorizationContext, request: CiReviewRequest
) -> _ProviderRead:
    context = crud.crud_ci_principal.authorize(
        db, context=context, action=CiAction.TRIGGER
    )
    return _provider_source(db, context, request)


def _accepted_binding(source: _ProviderRead, pr: Any) -> CiReviewBinding:
    """Never accept remote control fields, clone URLs or alternate repositories."""
    context, request = source.context, source.request
    if not isinstance(pr, dict):
        raise CiReviewDeniedError("Restricted CI pull request verification denied")
    if context.tracker_type == "github":
        head, base = pr.get("head"), pr.get("base")
        if not isinstance(head, dict) or not isinstance(base, dict):
            raise CiReviewDeniedError("Restricted CI pull request verification denied")
        repositories = [side.get("repo") for side in (head, base)]
        number, sha, branch = pr.get("number"), head.get("sha"), base.get("ref")
        open_pr = pr.get("state") == "open"
        valid = all(
            isinstance(repo, dict)
            and str(repo.get("id")) == context.repository_identifier
            and repo.get("full_name") == context.repository_slug
            for repo in repositories
        )
    else:
        number, sha, branch = pr.get("iid"), pr.get("sha"), pr.get("target_branch")
        open_pr = pr.get("state") == "opened"
        valid = all(
            str(pr.get(name)) == context.repository_identifier
            for name in ("source_project_id", "target_project_id")
        )
    if not open_pr:
        raise CiReviewDeniedError("Restricted CI pull request is not open")
    if not valid:
        raise CiReviewDeniedError("Restricted CI repository binding does not match")
    if sha != request.head_sha:
        raise CiReviewDeniedError("Restricted CI pull request head changed")
    provider_id = pr.get("id")
    if (
        not valid
        or type(number) is not int
        or number != request.pr_number
        or sha != request.head_sha
        or type(provider_id) not in (str, int)
        or not str(provider_id)
        or not isinstance(branch, str)
    ):
        raise CiReviewDeniedError("Restricted CI pull request verification denied")
    values = asdict(context)
    values.pop("actions")
    values.pop("credential_version")
    try:
        review_metadata: dict[str, str] = {}
        if context.tracker_type == "gitlab":
            author = pr.get("author")
            if isinstance(author, dict):
                author = author.get("username") or author.get("name")
            review_metadata = {
                "review_url": gitlab_review_url(
                    context.tracker_url, context.repository_slug, request.pr_number
                ),
                "review_title": _bounded_provider_text(pr.get("title"), 1024)
                or f"MR !{request.pr_number}",
                "review_description": _bounded_provider_text(
                    pr.get("description"), 16384
                ),
                "review_author": _bounded_provider_text(author, 255),
            }
            if pr.get("source_branch") is not None:
                review_metadata["review_source_branch"] = pr["source_branch"]
        base_sha = _provider_base_sha(context.tracker_type, pr)
        return CiReviewBinding(
            **values,
            version=1,
            pr_number=request.pr_number,
            head_sha=request.head_sha,
            provider_pr_id=str(provider_id),
            base_branch=branch,
            base_sha=base_sha,
            **review_metadata,
        )
    except ValueError:
        raise CiReviewDeniedError(
            "Restricted CI pull request verification denied"
        ) from None


def _provider_base_sha(tracker_type: str, pr: dict[str, Any]) -> str | None:
    """Return the provider-reported base commit, or None when it is not a SHA."""
    if tracker_type == "github":
        base = pr.get("base")
        sha = base.get("sha") if isinstance(base, dict) else None
    else:
        refs = pr.get("diff_refs")
        sha = refs.get("base_sha") if isinstance(refs, dict) else None
    if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", sha):
        return sha
    return None


def _bounded_provider_text(value: Any, limit: int) -> str:
    """Keep only bounded text from the verified provider response."""
    return value[:limit] if isinstance(value, str) else ""


class _ReviewGitHubTracker(GitHubTracker):
    """Avoid the general adapter's credential-bearing failure diagnostics."""

    async def _get_installation_token(self) -> str:
        if not self.github_installation_id:
            raise CiReviewUnavailableError()
        from preloop.plugins.proprietary.github_app.service import (
            get_github_app_service,
        )  # type: ignore[import-untyped]

        token = await get_github_app_service().get_installation_access_token(
            self.github_installation_id
        )
        if not isinstance(token, str) or not token:
            raise CiReviewUnavailableError()
        return token


async def _create_review_client(source: _ProviderRead) -> Any:
    """Build only the accepted provider, with no unbounded auth preflight."""
    context = source.context
    options = _bound_provider_options(context, source.tracker_options)
    if context.tracker_type == "github":
        auth_type = options.get("auth_type", "api_token")
        if auth_type == "api_token" and not source.tracker_key:
            raise CiReviewUnavailableError()
        return _ReviewGitHubTracker(
            str(context.tracker_id),
            source.tracker_key,
            options,
            auth_type=auth_type,
            github_installation_id=options.get("github_installation_id"),
        )
    client = GitLabTracker(
        str(context.tracker_id),
        source.tracker_key,
        options,
        initialize_client=False,
    )
    # Construction is local only; skip gl.auth() and bound the sole network read.
    client.gl = gitlab.Gitlab(client.url, private_token=source.tracker_key, timeout=20)
    guard_session(client.gl.session)
    return client


async def _read_provider(
    source: _ProviderRead, *, expected_base_sha: str | None = None
) -> CiReviewBinding:
    """One bounded immutable-ID read using the trusted integration snapshot."""
    context = source.context
    try:
        async with asyncio.timeout(25):
            client = await _create_review_client(source)
            if client is None:
                raise CiReviewUnavailableError()
            repository = quote(context.repository_identifier, safe="")
            number = source.request.pr_number
            if context.tracker_type == "github":
                pr = await client._request(
                    "GET", f"/repositories/{repository}/pulls/{number}"
                )
            else:
                client.gl.timeout = 20
                # Read directly: adapter error logs can contain response bodies.
                pr = await asyncio.to_thread(
                    client.gl.http_get,
                    f"/projects/{repository}/merge_requests/{number}",
                )
            binding = _accepted_binding(source, pr)
            if expected_base_sha is not None:
                revisions = pr.get(
                    "base" if context.tracker_type == "github" else "diff_refs"
                )
                key = "sha" if context.tracker_type == "github" else "base_sha"
                if (
                    not isinstance(revisions, dict)
                    or revisions.get(key) != expected_base_sha
                ):
                    raise CiReviewDeniedError("Result export base revision changed")
            return binding
    except TrackerResponseError as error:
        if error.status_code in {403, 404}:
            raise CiReviewDeniedError(
                "Restricted CI pull request verification denied"
            ) from None
        raise CiReviewUnavailableError() from None
    except (CiReviewDeniedError, CiReviewUnavailableError):
        raise
    except (TrackerError, gitlab.exceptions.GitlabError, httpx.HTTPError, TimeoutError):
        raise CiReviewUnavailableError() from None
    except Exception:  # Provider SDK errors may contain credentials or bodies.
        raise CiReviewUnavailableError() from None


def execution_projection(
    execution: models.FlowExecution,
    *,
    evidence: Mapping[str, Any] | None = None,
    with_evidence: bool = False,
) -> dict[str, Any]:
    """Expose correlation and readiness, never prompts, runtime keys or logs."""
    binding = CiReviewBinding.model_validate(execution.ci_review_binding)
    receipt = public_startup_receipt(execution)
    return {
        "id": str(execution.id),
        "flow_id": str(binding.flow_id),
        "project_id": str(binding.project_id),
        "repository_identifier": binding.repository_identifier,
        "pr_number": binding.pr_number,
        "provider_pr_id": binding.provider_pr_id,
        "head_sha": binding.head_sha,
        "base_sha": binding.base_sha,
        "status": execution.status,
        "start_time": execution.start_time,
        "end_time": execution.end_time,
        "failure_category": execution.failure_category,
        "flow_revision": execution.flow_revision,
        "startup_receipt": receipt,
        "startup_receipt_status": startup_receipt_status(execution, receipt),
        "platform_review": _platform_review(
            execution, evidence=evidence, with_evidence=with_evidence
        ),
    }


def _platform_review(
    execution: models.FlowExecution,
    *,
    evidence: Mapping[str, Any] | None = None,
    with_evidence: bool = False,
) -> dict[str, Any] | None:
    """What Preloop posted for this execution; null when the flow opted out.

    Args:
        execution: Flow execution row.
        evidence: Counts already computed for this request, when the caller
            has them.
        with_evidence: Include those counts. The execution list and a status
            poll leave this off so they do not decode every evidence record.
    """
    from sqlalchemy.orm import object_session

    from preloop.services.platform_review import platform_review_projection

    session = object_session(execution)
    if session is None:
        return None
    return platform_review_projection(
        session, execution, evidence=evidence, with_evidence=with_evidence
    )


def _prepare_execution(
    db: Session,
    context: CiAuthorizationContext,
    binding: CiReviewBinding,
    expected_revision: RevisionCondition | None = None,
) -> tuple[models.Flow, models.FlowExecution, dict[str, Any], dict[str, Any]]:
    crud.crud_ci_principal.authorize(db, context=context, action=CiAction.TRIGGER)
    flow = _review_flow(db, context)
    event = prepare_execution_routing(db, flow, ci_review_event(binding))
    event["test_mode"] = False
    attach_trigger_subject(event)
    execution = crud.crud_ci_execution.create(
        db,
        context=context,
        binding=binding,
        event=event,
        expected_revision=expected_revision,
    )
    # Refresh after the creation commit; avoid expired ORM reads on the loop.
    refreshed_flow = crud.crud_flow.get(
        db, id=context.flow_id, account_id=context.account_id
    )
    if refreshed_flow is None:
        raise CiReviewDeniedError("Restricted CI flow unavailable")
    return refreshed_flow, execution, execution_projection(execution), dict(event)


async def trigger_ci_review(
    db: Session,
    *,
    context: CiAuthorizationContext,
    request: CiReviewRequest,
    expected_revision: RevisionCondition | None = None,
) -> dict[str, Any]:
    """Validate before insert, then reuse the existing single-execution dispatch.

    Args:
        db: Database session.
        context: The restricted CI principal.
        request: Pull request number and exact head.
        expected_revision: The caller's ``If-Match``. The execution is
            created only while the flow is at that configuration revision.

    Returns:
        The CI status projection of the new execution.

    Raises:
        FlowRevisionMismatchError: ``expected_revision`` does not hold; no
            execution was created.
    """
    from preloop.services.flow_trigger_service import FlowTriggerService
    from preloop.sync.services.event_bus import get_nats_client

    try:
        source = await run_db_off_loop(
            lambda: _load_request_source(db, context, request)
        )
        binding = await _read_provider(source)
        flow, execution, projection, event = await run_db_off_loop(
            lambda: _prepare_execution(db, context, binding, expected_revision)
        )
    except SQLAlchemyError:
        raise CiReviewUnavailableError() from None
    try:
        # Current principal/binding, not the initiating key, governs accepted work.
        await run_db_off_loop(
            lambda: crud.crud_ci_execution.authorize_dispatch(db, execution=execution)
        )
        nats_client = await get_nats_client()
        await FlowTriggerService(db)._start_flow_execution(
            flow=flow,
            event_data=event,
            nats_client=nats_client,
            precreated_execution=execution,
        )
    except Exception:  # Existing dispatcher adapters have heterogeneous failures.
        await run_db_off_loop(
            lambda: crud.crud_ci_execution.reject_dispatch(db, execution=execution)
        )
        raise CiReviewUnavailableError(UUID(projection["id"])) from None
    return projection


def _load_dispatch_source(
    db: Session, execution: models.FlowExecution
) -> tuple[CiReviewBinding, _ProviderRead] | None:
    binding = crud.crud_ci_execution.authorize_dispatch(db, execution=execution)
    if binding is None:
        return None
    context = context_from_binding(binding)
    request = CiReviewRequest(pr_number=binding.pr_number, head_sha=binding.head_sha)
    return binding, _provider_source(db, context, request)


async def ensure_ci_dispatch_admission(
    db: Session, *, execution: models.FlowExecution
) -> None:
    """Reconcile accepted PR/head and current authority immediately before launch."""
    if (
        execution.ci_principal_id is None
        and execution.ci_review_binding is None
        and execution.initiating_ci_key_id is None
    ):
        return
    loaded = await run_db_off_loop(lambda: _load_dispatch_source(db, execution))
    if loaded is None:
        return
    expected, source = loaded
    current = await _read_provider(source)
    presentation_fields = {
        "review_url",
        "review_title",
        "review_description",
        "review_author",
        "review_source_branch",
        # The target branch may advance between acceptance and launch; the
        # recorded base is the one observed at acceptance.
        "base_sha",
    }
    if current.model_dump(exclude=presentation_fields) != expected.model_dump(
        exclude=presentation_fields
    ):
        raise CiReviewDeniedError(
            "Restricted CI accepted review changed before dispatch"
        )
    await run_db_off_loop(
        lambda: crud.crud_ci_execution.authorize_dispatch(db, execution=execution)
    )


# Result artifacts are agent-authored; controller-private/runtime material is
# never part of the machine result contract, even when nested inside a report.
_PRIVATE_RESULT_FIELDS = frozenset(
    {
        "credentials",
        "credential",
        "api_key",
        "access_token",
        "refresh_token",
        "authorization",
        "password",
        "secret",
        "secrets",
        "token",
        "env",
        "environment",
        "prompt",
        "prompt_template",
        "rendered_prompt",
        "mcp_logs",
        "mcp_config",
        "mcp_usage_logs",
        "resolved_prompt",
        "resolved_input_prompt",
        "auth_headers",
        "headers",
        "logs",
        "tool_calls",
        "mcp_servers",
        "environment_variables",
        "agent_config",
        "model_config",
        "runner_config",
        "git_clone_config",
        "workspace_seed",
        "workspace_files",
        "container_termination",
    }
)


def _canonical_result_key(key: str) -> str:
    """Match protected keys regardless of capitalization or separators."""
    return re.sub(r"[^a-z0-9]", "", key.lower())


_CANONICAL_PRIVATE_RESULT_FIELDS = frozenset(
    _canonical_result_key(key) for key in _PRIVATE_RESULT_FIELDS
)
_PRIVATE_RESULT_SUFFIXES = tuple(
    _canonical_result_key(key)
    for key in (
        "api_key",
        "access_token",
        "refresh_token",
        "password",
        "secret",
        "secrets",
        "token",
        "credential",
        "credentials",
        "authorization",
        "headers",
    )
)


def _private_result_key(key: Any) -> bool:
    """Whether a result key is withheld from the restricted projection."""
    if not isinstance(key, str):
        return True
    canonical = _canonical_result_key(key)
    return (
        key.startswith("_")
        or canonical in _CANONICAL_PRIVATE_RESULT_FIELDS
        or canonical.endswith(_PRIVATE_RESULT_SUFFIXES)
    )


def _pointer_token(key: Any) -> str:
    """Escape one JSON Pointer (RFC 6901) reference token."""
    return str(key).replace("~", "~0").replace("/", "~1")


def ci_result_withheld_paths(value: Any, prefix: str = "") -> list[str]:
    """JSON Pointers of the result members :func:`public_ci_result` drops.

    Lets the owning principal tell a complete document from one with
    withheld members without seeing their values.

    Args:
        value: Persisted result document.
        prefix: Pointer of ``value`` itself (empty for the root).

    Returns:
        Pointers in document order; empty when nothing was withheld.
    """
    paths: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            pointer = f"{prefix}/{_pointer_token(key)}"
            if _private_result_key(key):
                paths.append(pointer)
            else:
                paths.extend(ci_result_withheld_paths(item, pointer))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            paths.extend(ci_result_withheld_paths(item, f"{prefix}/{index}"))
    return paths


def public_ci_result(value: Any) -> Any:
    """Project persisted report data without private controller fields."""
    if isinstance(value, dict):
        return {
            key: public_ci_result(item)
            for key, item in value.items()
            if not _private_result_key(key)
        }
    if isinstance(value, list):
        return [public_ci_result(item) for item in value]
    return value
