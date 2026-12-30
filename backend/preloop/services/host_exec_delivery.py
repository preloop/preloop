"""Transient flow inputs for host-exec runner leases.

A host-exec lease persists only data (prompt, profile, model alias). At
delivery time the control plane adds, in memory only:

* ``host_exec_mcp``: a flow-scoped runtime token for the Preloop MCP server,
  minted when the flow has MCP tools. The runner writes it into a per-job
  MCP config file for the local CLI. The token is revoked when the execution
  completes.
* ``host_exec_checkout``: the flow's ``git_clone_config`` resolved to clone
  URLs, refs, relative checkout paths and per-repository credentials. The
  runner clones only when its local profile opts in with ``allow_checkout``.
* ``host_exec_gateway``: for Codex and Claude Code, a signed execution
  marker the runner sends as ``X-Preloop-Execution`` on the CLI's gateway
  requests (``preloop.services.host_exec_gateway``). It names the
  execution and authenticates nothing on its own.
* ``host_exec_publication``: for a managed legacy publishing lease (#1069),
  the checkout path, managed branch and commit message. The push reuses the
  checkout credential of that single repository, which the runner sends as a
  URL-scoped header; no second credential is minted or stored.

None of these values is written to ``pending_job``.
"""

from __future__ import annotations

import logging
import posixpath
from functools import partial
from typing import Any, Dict, List, NamedTuple, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import crud_flow, crud_flow_execution, crud_runtime_session

logger = logging.getLogger(__name__)

#: Upper bound the runner also enforces.
HOST_EXEC_MAX_CHECKOUT_REPOSITORIES = 8


class HostExecDeliveryError(ValueError):
    """The control plane cannot prepare the flow inputs for a host lease."""


def host_exec_checkout_path(container_path: str) -> str:
    """Map a container clone path to a path relative to the execution dir.

    Flow configs use container paths such as ``/workspace`` or
    ``/workspace-2``. On a host the runner clones below its execution
    directory, so the leading slash is dropped.

    Args:
        container_path: Absolute container path from the clone resolver.

    Returns:
        A normalized relative POSIX path.

    Raises:
        HostExecDeliveryError: When the path escapes the execution directory.
    """
    raw = str(container_path or "")
    if ".." in raw.split("/"):
        raise HostExecDeliveryError("Host checkout path is not a repository path")
    relative = posixpath.normpath("/" + raw.lstrip("/")).lstrip("/")
    if not relative or relative == ".":
        raise HostExecDeliveryError("Host checkout path is not a repository path")
    return relative


def flow_uses_mcp(flow: Any) -> bool:
    """Return True when the flow grants any MCP server or tool.

    Args:
        flow: Flow row.

    Returns:
        True when the flow lists allowed MCP servers or tools.
    """
    return bool(
        getattr(flow, "allowed_mcp_tools", None)
        or getattr(flow, "allowed_mcp_servers", None)
    )


def build_host_exec_checkout(context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Resolve the flow checkout into the plan a host runner executes.

    Uses the same resolvers as hosted and Docker runs so repository, branch,
    commit and credential selection stay identical. Credentials never enter
    a URL; each repository carries its own username and token.

    Args:
        context: Output of
            ``FlowExecutionOrchestrator.prepare_host_exec_checkout_context``.

    Returns:
        The checkout plan, or None when no repository applies.

    Raises:
        HostExecDeliveryError: When repositories are configured but none
            resolves to a clone URL, or when there are too many.
    """
    from preloop.agents.codex import CodexAgent
    from preloop.utils.git_credentials import strip_url_credentials

    agent = CodexAgent(config={})
    git_config = context.get("git_clone_config") or {}
    repositories = agent._resolve_git_clone_repositories(context, git_config)
    if not repositories:
        return None
    report = (context.get("agent_config") or {}).get("report_kind") == "delivery_report"
    if not report and len(repositories) > HOST_EXEC_MAX_CHECKOUT_REPOSITORIES:
        raise HostExecDeliveryError(
            "Host checkout supports at most "
            f"{HOST_EXEC_MAX_CHECKOUT_REPOSITORIES} repositories"
        )
    (
        source_branch,
        _target_branch,
        commit_sha,
        git_user_name,
        git_user_email,
    ) = agent._resolve_git_branch_plan(context, git_config)
    trigger_data = context.get("trigger_event_data") or {}
    merge_request_ref = agent._extract_merge_request_ref_from_trigger(
        trigger_data, context
    )
    planned: List[Dict[str, Any]] = []
    for index, repo_config in enumerate(repositories):
        repo_url = agent._resolve_repository_clone_url(
            repo_config, index, context, trigger_data
        )
        if not repo_url:
            continue
        credential = agent._build_git_credential(repo_url, repo_config, context)
        entry: Dict[str, Any] = {
            "url": strip_url_credentials(repo_url),
            "path": host_exec_checkout_path(
                agent._resolve_repository_clone_path(repo_config, index)
            ),
        }
        pin_sha = agent._repository_pin_sha(repo_config)
        if pin_sha:
            entry["commit"] = pin_sha
        else:
            repo_source = agent._repository_source_branch(
                repo_config,
                index,
                context.get("_git_explicit_source_branch", source_branch),
                trigger_data,
                only_repository=len(repositories) == 1,
            )
            entry["branch"] = agent._resolve_repository_clone_branch(
                repo_config,
                commit_sha=commit_sha,
                source_branch=repo_source,
                trigger_data=trigger_data,
                only_repository=len(repositories) == 1,
            )
            if commit_sha:
                entry["commit"] = commit_sha
                refs = [repo_source]
                if merge_request_ref:
                    refs.append(merge_request_ref)
                entry["fetch_refs"] = list(dict.fromkeys(ref for ref in refs if ref))
        if credential is not None:
            entry["username"] = credential.username
            entry["token"] = credential.token
        planned.append(entry)
    if not planned:
        raise HostExecDeliveryError(
            "Git clone is enabled but no repository URL could be resolved; set "
            "repository_url or trigger the flow from a project"
        )
    return {
        "repositories": planned,
        "git_user_name": git_user_name,
        "git_user_email": git_user_email,
        **({"report_kind": "delivery_report"} if report else {}),
    }


def host_exec_target_branch(context: Dict[str, Any]) -> str:
    """The managed branch a publishing run pushes.

    Same resolver as container runs (``_resolve_git_branch_plan``), so a
    Jira issue yields ``preloop/issue-<KEY>-<exec8>`` on both paths.
    """
    from preloop.agents.codex import CodexAgent

    agent = CodexAgent(config={})
    git_config = context.get("git_clone_config") or {}
    return str(agent._resolve_git_branch_plan(dict(context), git_config)[1] or "")


def host_exec_template_provider(context: Dict[str, Any]) -> Optional[str]:
    """The code host whose PR template conventions a publishing run uses.

    Same source as hosted runs: the bound tracker of the first repository,
    never the repository directory layout.

    Args:
        context: Output of
            ``FlowExecutionOrchestrator.prepare_host_exec_checkout_context``.

    Returns:
        The tracker type, or None when it cannot be resolved.
    """
    from preloop.agents.codex import CodexAgent

    repositories = (context.get("git_clone_config") or {}).get("repositories")
    first = repositories[0] if isinstance(repositories, list) and repositories else {}
    try:
        _, provider, _ = CodexAgent(config={})._resolve_repository_token(
            first if isinstance(first, dict) else {}, context
        )
    except Exception:
        logger.debug("Could not resolve the template provider", exc_info=True)
        return None
    return provider


def build_host_exec_publication(
    checkout: Optional[Dict[str, Any]],
    *,
    target_branch: str,
    flow_name: str,
    execution_id: str,
    continuation: bool = False,
    pull_request_template: Optional[str] = None,
    template_provider: Optional[str] = None,
) -> Dict[str, Any]:
    """The runner publication plan for a single-repository checkout.

    Args:
        checkout: Plan from ``build_host_exec_checkout``.
        target_branch: Branch from ``host_exec_target_branch``.
        flow_name: Flow name for the commit message.
        execution_id: Execution id for the commit message.
        continuation: Feedback continuation; the branch is the existing
            pull request branch, which is also the checked out branch.
        pull_request_template: The flow's configured repository-relative
            pull request template, when set.
        template_provider: Code host of the bound tracker. Selects the
            GitHub or GitLab template conventions, as hosted runs do.

    Returns:
        ``{"path", "branch", "commit_message"}``.

    Raises:
        HostExecDeliveryError: No single credentialed repository, or the
            planned branch is outside the managed namespace.
    """
    from preloop.services.host_exec_publication import (
        MULTI_REPOSITORY_PUBLICATION_UNAVAILABLE,
    )

    repositories = (checkout or {}).get("repositories") or []
    if len(repositories) != 1:
        raise HostExecDeliveryError(MULTI_REPOSITORY_PUBLICATION_UNAVAILABLE)
    repo = repositories[0]
    if not repo.get("token"):
        raise HostExecDeliveryError(
            "Host publication needs a repository credential; connect the "
            "bound code-host tracker"
        )
    branch = target_branch
    if continuation:
        if not branch.startswith("preloop/") or branch != repo.get("branch"):
            raise HostExecDeliveryError(
                "A host continuation pushes only the existing preloop/ pull "
                "request branch"
            )
        return {
            "path": repo["path"],
            "branch": branch,
            "commit_message": f"Preloop: address feedback ({execution_id[:8]})",
            "continuation": True,
        }
    if not branch.startswith("preloop/") or branch == repo.get("branch"):
        raise HostExecDeliveryError(
            "Host publication pushes only managed preloop/ branches; clear "
            "the flow's target_branch"
        )
    plan: Dict[str, Any] = {
        "path": repo["path"],
        "branch": branch,
        "commit_message": f"Preloop: {flow_name} ({execution_id[:8]})"[:200],
    }
    if pull_request_template:
        # The runner reads this repository-relative file from the pushed
        # commit and reports it, so the control plane fills the PR body the
        # way hosted runs do.
        plan["pull_request_template"] = str(pull_request_template)[:512]
    # Hosted runs fall back to GitHub conventions for any other host.
    plan["pull_request_provider"] = (
        "gitlab" if template_provider == "gitlab" else "github"
    )
    return plan


class _HostLease(NamedTuple):
    """What the database step of a host lease hands to the checkout step."""

    execution: Any
    flow: Any
    hydrated: Dict[str, Any]
    publishes: bool
    continuation: bool
    read_only: bool


def _prepare_host_lease(db: Session, job: Dict[str, Any]) -> _HostLease:
    """Validate a host lease and mint its MCP token.

    Blocking: minting waits for the account row lock, so an event loop must
    never run this directly.

    Args:
        db: Database session.
        job: Persisted host-exec lease (never modified).

    Returns:
        The rows and the lease copy, before its checkout is added.

    Raises:
        HostExecDeliveryError: When the lease cannot run on a host.
    """
    from preloop.services.flow_runtime_token import create_flow_runtime_token
    from preloop.services.host_exec import host_exec_unavailable_reason

    try:
        execution_id = UUID(str(job.get("execution_id")))
    except ValueError as exc:
        raise HostExecDeliveryError("Invalid host execution id") from exc
    execution = crud_flow_execution.get(db, id=execution_id)
    if execution is None or getattr(execution, "flow_id", None) is None:
        raise HostExecDeliveryError("Host execution no longer exists")
    flow = crud_flow.get(db, id=execution.flow_id, for_execution=True)
    if flow is None:
        raise HostExecDeliveryError("Host execution flow no longer exists")
    from preloop.services.host_exec_publication import (
        HOST_PUBLICATION_LEASE_KEY,
        host_publication_requested,
    )

    blocked = host_exec_unavailable_reason(
        git_clone_config=flow.git_clone_config,
        custom_commands=flow.custom_commands,
        agent_type=job.get("agent_type"),
    )
    if blocked:
        raise HostExecDeliveryError(blocked)
    publishes = bool(job.get(HOST_PUBLICATION_LEASE_KEY))
    continuation = bool(job.get("host_exec_resume"))
    trigger = getattr(execution, "trigger_event_details", None) or {}
    if continuation and not (
        publishes and isinstance(trigger, dict) and trigger.get("_resume")
    ):
        raise HostExecDeliveryError(
            "resume_unavailable: the continuation lease does not match its execution"
        )
    if publishes != host_publication_requested(flow.git_clone_config):
        raise HostExecDeliveryError(
            "The flow's pull request setting changed after this run was queued"
        )

    from preloop.services.read_only_review import (
        HOST_READ_ONLY_LEASE_KEY,
        read_only_review,
    )

    read_only = read_only_review(flow.git_clone_config)
    if read_only != bool(job.get(HOST_READ_ONLY_LEASE_KEY)):
        raise HostExecDeliveryError(
            "The flow's read-only review setting changed after this run was queued"
        )
    if read_only and (
        publishes
        or continuation
        or flow_uses_mcp(flow)
        or str(job.get("agent_type") or "").lower() != "codex"
    ):
        raise HostExecDeliveryError(
            "Read-only review runs Codex without MCP, publication or resume"
        )

    hydrated = dict(job)
    from preloop.services.host_exec import host_exec_harness
    from preloop.services.host_exec_gateway import (
        GATEWAY_ROUTABLE_HARNESSES,
        HOST_EXEC_GATEWAY_LEASE_KEY,
        host_gateway_delivery,
    )

    if host_exec_harness(job.get("agent_type")) in GATEWAY_ROUTABLE_HARNESSES:
        # Identifiers only, signed: the runner sends it next to the agent's
        # own gateway key so the traffic is attributed to this execution.
        hydrated[HOST_EXEC_GATEWAY_LEASE_KEY] = host_gateway_delivery(execution, flow)
    if flow_uses_mcp(flow):
        runtime_session = crud_runtime_session.get_by_source(
            db,
            account_id=flow.account_id,
            session_source_type="flow_execution",
            session_source_id=str(execution.id),
        )
        token, _ = create_flow_runtime_token(
            db,
            flow=flow,
            execution_id=execution.id,
            runtime_session_id=getattr(runtime_session, "id", None),
        )
        if not token:
            raise HostExecDeliveryError(
                "Could not mint the flow's MCP token for the host runner"
            )
        hydrated["host_exec_mcp"] = {"token": token}
    return _HostLease(execution, flow, hydrated, publishes, continuation, read_only)


async def hydrate_host_exec_job(db: Session, job: Dict[str, Any]) -> Dict[str, Any]:
    """Add transient MCP and checkout inputs to a host-exec lease copy.

    Args:
        db: Database session.
        job: Persisted host-exec lease (never modified).

    Returns:
        A copy of ``job`` with ``host_exec_mcp`` and ``host_exec_checkout``
        when the flow uses them.

    Raises:
        HostExecDeliveryError: When the execution or flow is gone, the flow
            now asks for something a host cannot run, or a required input
            cannot be prepared.
    """
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
    from preloop.services.host_exec_publication import HOST_PUBLICATION_LEASE_KEY
    from preloop.services.read_only_review import HOST_READ_ONLY_LEASE_KEY
    from preloop.services.repository_binding import RepositoryBindingError

    (
        execution,
        flow,
        hydrated,
        publishes,
        continuation,
        read_only,
    ) = await run_db_off_loop(partial(_prepare_host_lease, db, job), session=db)

    clone = flow.git_clone_config
    if isinstance(clone, dict) and clone.get("enabled"):
        orchestrator = FlowExecutionOrchestrator(
            db, execution.flow_id, execution.trigger_event_details or {}, None
        )
        orchestrator.execution_log = execution
        orchestrator._get_flow_details(selected_flow=flow)
        try:
            context = await orchestrator.prepare_host_exec_checkout_context()
        except RepositoryBindingError as exc:
            raise HostExecDeliveryError(
                f"Repository binding cannot be applied: {exc}"
            ) from exc
        checkout = build_host_exec_checkout(context) if context else None
        if read_only:
            hydrated[HOST_READ_ONLY_LEASE_KEY] = _read_only_delivery(
                orchestrator,
                context,
                checkout,
                execution.id,
                job.get(HOST_READ_ONLY_LEASE_KEY),
            )
        if publishes:
            hydrated[HOST_PUBLICATION_LEASE_KEY] = build_host_exec_publication(
                checkout,
                target_branch=host_exec_target_branch(context or {}),
                flow_name=str(getattr(flow, "name", None) or "flow"),
                execution_id=str(execution.id),
                continuation=continuation,
                pull_request_template=clone.get("pull_request_template"),
                template_provider=host_exec_template_provider(context or {}),
            )
        if checkout:
            hydrated["host_exec_checkout"] = checkout
    elif publishes or read_only:
        raise HostExecDeliveryError(
            "Host publication and read-only review require the flow to clone "
            "its repository"
        )
    from preloop.models.crud.execution_credentials import register
    from preloop.utils.execution_credentials import credential_values

    def record() -> None:
        crud_flow_execution.record_configuration(
            db, execution.id, flow, "runner_delivery"
        )
        register(db, execution.id, credential_values(hydrated))
        db.commit()

    await run_db_off_loop(record, session=db)
    return hydrated


def _read_only_delivery(
    orchestrator: Any,
    context: Optional[Dict[str, Any]],
    checkout: Optional[Dict[str, Any]],
    execution_id: Any,
    leased: Any,
) -> Dict[str, Any]:
    """Bind the delivered read lease to one exact-revision checkout.

    The orchestrator minted a repository-scoped ``contents:read`` lease while
    preparing ``context``. It is registered for revocation at completion and
    must be the only credential in the plan.

    Args:
        orchestrator: Orchestrator that prepared the checkout context.
        context: Checkout context from ``prepare_host_exec_checkout_context``.
        checkout: Plan from ``build_host_exec_checkout``.
        execution_id: Execution id.
        leased: Persisted lease marker naming the admitted commit.

    Returns:
        The runner read-only plan: ``{"mode", "commit"}``.

    Raises:
        HostExecDeliveryError: When the plan is not one leased repository at
            the admitted revision.
    """
    from preloop.services.read_only_review import register_delivered_read_lease

    leases = list(getattr(orchestrator, "_read_only_review_leases", []) or [])
    for lease in leases:
        register_delivered_read_lease(execution_id, lease)
    clone = (context or {}).get("git_clone_config") or {}
    admitted = (clone.get("repositories") or [{}])[0].get("commit")
    repositories = (checkout or {}).get("repositories") or []
    if (
        len(leases) != 1
        or not (context or {}).get("read_only_review")
        or len(repositories) != 1
        or not isinstance(admitted, str)
        or not isinstance(leased, dict)
        or leased.get("commit") != admitted
        or repositories[0].get("commit") != admitted
        or repositories[0].get("branch")
        or repositories[0].get("token") != leases[0].token
        or repositories[0].get("url") != leases[0].repository_url
    ):
        raise HostExecDeliveryError(
            "Read-only review requires one leased repository at the admitted revision"
        )
    return {"mode": "read_only", "commit": admitted}
