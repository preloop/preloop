"""The repository review feedback is bound to when no tracker event names one.

A run started by a webhook, a schedule or a person has no tracker event. When the
flow opens a pull request in its only configured repository, that configuration
says where the feedback comes from. Everything is read from the database under the
flow's account. The trigger payload is never consulted: it is written by a sender.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import crud_project, crud_tracker
from preloop.services.project_discovery import repository_web_host
from preloop.sync.trackers.factory import tracker_hosts_issues

CODE_HOSTS = frozenset({"github", "gitlab", "bitbucket"})
_PUBLIC_HOSTS = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "bitbucket": "bitbucket.org",
}
# Upper bound on the projects of one issue tracker checked for a binding.
_MAX_BINDING_PROJECTS = 1000

FEEDBACK_REPOSITORY_UNAVAILABLE = "feedback_repository_unavailable"
FEEDBACK_DOCS_URL = (
    "https://docs.preloop.ai/guide/flows/durable-implementation-feedback/"
)


class FeedbackRepositoryError(ValueError):
    """The flow's configuration does not name one repository for feedback."""


@dataclass(frozen=True)
class ConfiguredRepository:
    """The one repository a flow is configured to publish to.

    Attributes:
        provider: Code host name (``github``, ``gitlab`` or ``bitbucket``).
        tracker_id: Tracker that receives the repository's webhooks.
        repository: Shaped like the code host's webhook ``repository`` object.
        hosts: Web hosts of the repository: the tracker's own, and the one in
            the repository's synced web address when that differs.
    """

    provider: str
    tracker_id: str
    repository: dict[str, Any]
    hosts: frozenset[str]

    def owns(self, pr_url: str) -> bool:
        """Whether ``pr_url`` is a pull request of this repository."""
        from preloop.services.jira_pr_writeback import split_pull_request_url

        _, path, number = split_pull_request_url(pr_url)
        return (
            bool(number)
            and path.lower() == self.repository["full_name"].lower()
            and repository_web_host(pr_url) in self.hosts
        )


def _uuid(value: Any) -> str | None:
    """``value`` as a UUID string, or None when it is not one."""
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None


def configured_repository(db: Session, flow: Any) -> ConfiguredRepository:
    """Resolve the only configured repository of a flow that opens pull requests.

    Args:
        db: Database session.
        flow: The flow; its account must own the repository and the tracker.

    Returns:
        The repository identity used to find its feedback.

    Raises:
        FeedbackRepositoryError: The configuration does not name exactly one
            synced repository on a supported code host of the account.
    """
    config = getattr(flow, "git_clone_config", None)
    config = config if isinstance(config, dict) else {}
    if not config.get("enabled") or not config.get("create_pull_request"):
        raise FeedbackRepositoryError("the flow does not open a pull request itself")
    entries = config.get("repositories") or []
    if len(entries) != 1:
        raise FeedbackRepositoryError(
            f"it has {len(entries)} configured repositories, and exactly one is needed"
        )
    entry = entries[0] if isinstance(entries[0], dict) else {}
    account_id = str(flow.account_id)
    tracker_id = _uuid(entry.get("tracker_id"))
    project = None
    if entry.get("project_id"):
        if project_id := _uuid(entry["project_id"]):
            project = crud_project.get(db, id=project_id, account_id=account_id)
    elif tracker_id and entry.get("repository_url"):
        path = urlparse(str(entry["repository_url"])).path.strip("/")
        project = crud_project.get_for_tracker_by_path(
            db,
            tracker_id=tracker_id,
            account_id=account_id,
            path=path.removesuffix(".git"),
        )
    organization = getattr(project, "organization", None)
    if project is None or organization is None:
        raise FeedbackRepositoryError(
            "its repository is not synced from a tracker of this account"
        )
    if tracker_id and tracker_id != str(organization.tracker_id):
        raise FeedbackRepositoryError(
            "its repository belongs to another tracker than the one configured"
        )
    tracker = crud_tracker.get_by_id_and_account(
        db, id=str(organization.tracker_id), account_id=account_id
    )
    if tracker is None or not tracker.is_active:
        raise FeedbackRepositoryError("the tracker of its repository is not active")
    provider = str(tracker.tracker_type or "").lower()
    if provider not in CODE_HOSTS:
        raise FeedbackRepositoryError(
            "follow-up supports GitHub, GitLab and Bitbucket Cloud repositories"
        )
    identifier = str(project.identifier or "")
    # GitHub and GitLab webhooks carry a numeric id, and only that id finds the
    # pull request again. A project synced without it cannot receive feedback.
    if not project.slug or not (identifier.isdigit() or provider == "bitbucket"):
        raise FeedbackRepositoryError(
            "its repository has no stored provider id; sync the tracker again"
        )
    metadata = project.meta_data if isinstance(project.meta_data, dict) else {}
    hosts = (
        repository_web_host(tracker.url or _PUBLIC_HOSTS[provider]),
        repository_web_host(metadata.get("url")),
    )
    return ConfiguredRepository(
        provider=provider,
        tracker_id=str(tracker.id),
        repository={
            "full_name": str(project.slug),
            "uuid": identifier,
            "id": identifier,
        },
        hosts=frozenset(host for host in hosts if host),
    )


def _has_repository_binding(db: Session, flow: Any, tracker_id: str | None) -> bool:
    """Whether an issue of this flow's tracker can lead to a bound repository.

    The flow's own binding applies to every issue. Otherwise one bound project
    among those the flow listens to is enough.
    """
    from preloop.services.flow_feedback import bound_repository

    trigger = {"tracker_id": tracker_id, "source": flow.trigger_event_source}
    if bound_repository(db, flow, trigger) is not None:
        return True
    project_ids = list(getattr(flow, "trigger_project_ids", None) or [])
    if not project_ids and tracker_id:
        project_ids = [
            project.id
            for project in crud_project.get_for_tracker(
                db,
                tracker_id=tracker_id,
                account_id=str(flow.account_id),
                limit=_MAX_BINDING_PROJECTS,
            )
            if (project.settings or {}).get("repository_bindings")
        ]
    return any(
        bound_repository(db, flow, {**trigger, "project_id": str(project_id)})
        is not None
        for project_id in project_ids
    )


def feedback_config_warnings(db: Session, flow: Any) -> list[dict[str, Any]]:
    """Say when enabled review feedback cannot reach a flow's pull requests.

    A flow triggered by a code host is bound by its events. One triggered by an
    issue tracker, without a repository of its own, needs a repository binding.
    Everything else needs the configured repository. A manual flow without one
    gets no warning: whoever starts a run can pass a code host event, which then
    names the repository, and that is not known when the flow is saved.

    Args:
        db: Database session.
        flow: The saved flow.

    Returns:
        One warning, or an empty list.
    """
    from preloop.services.flow_feedback import feedback_policy

    source = str(getattr(flow, "trigger_event_source", None) or "").lower()
    if not source or feedback_policy(flow) is None:
        return []
    kind = source
    tracker_id = _uuid(source)
    if tracker_id:
        tracker = crud_tracker.get_by_id_and_account(
            db, id=tracker_id, account_id=str(flow.account_id)
        )
        kind = str(getattr(tracker, "tracker_type", None) or "").lower()
    if kind in CODE_HOSTS:
        return []
    config = getattr(flow, "git_clone_config", None)
    has_repositories = isinstance(config, dict) and bool(config.get("repositories"))
    if not has_repositories and kind == "manual":
        return []
    try:
        if not has_repositories and tracker_hosts_issues(kind):
            if _has_repository_binding(db, flow, tracker_id):
                return []
            raise FeedbackRepositoryError(
                "it has no configured repository, and neither the flow nor a "
                "project it listens to has a working repository binding"
            )
        configured_repository(db, flow)
    except FeedbackRepositoryError as exc:
        return [
            {
                "code": FEEDBACK_REPOSITORY_UNAVAILABLE,
                "message": (
                    "PR review and CI follow-up is on but will not work for this "
                    f"flow: {exc}. Reviews and failing checks on its pull requests "
                    "will not start a run."
                ),
                "docs_url": FEEDBACK_DOCS_URL,
            }
        ]
    return []
