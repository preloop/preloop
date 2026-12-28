"""Controller-only checks for pinned read-only review dependencies."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from preloop.models import models
    from preloop.schemas.ci_execution import EventReviewBinding


_SHA = re.compile("[0-9a-f]{40}")
_SEGMENT = re.compile("[A-Za-z0-9_][A-Za-z0-9._-]*")
MAX_CONTEXT_REPOSITORIES = 8
RECEIPT_KEY = "_review_context"


def requires_context_evidence(execution: Any) -> bool:
    """Even a damaged private receipt precludes primary-only fallback."""
    stored = getattr(execution, "startup_receipt", None)
    binding = getattr(execution, "ci_review_binding", None)
    return (isinstance(stored, Mapping) and RECEIPT_KEY in stored) or (
        isinstance(binding, Mapping) and "context_grant_id" in binding
    )


def context_requested(repository: Mapping[str, Any]) -> bool:
    """Only absence and an explicit empty list retain primary-only semantics."""
    value = repository.get("context_repositories", [])
    return not isinstance(value, list) or bool(value)


def project_context_requested(config: Any, project_id: Any) -> bool:
    """A sibling's settings never require or authorize additional sources."""
    if not isinstance(config, Mapping):
        return False
    return context_requested(config) or any(
        isinstance(repo, Mapping)
        and str(repo.get("project_id")) == str(project_id)
        and context_requested(repo)
        for repo in config.get("repositories") or []
    )


def require_primary_only(repository: Mapping[str, Any]) -> None:
    """Never pass private context configuration to an ordinary checkout."""
    if context_requested(repository):
        raise ValueError("Pinned review context unavailable through ordinary checkout")


class ContextPin(BaseModel):
    """An administrator selects a source and its required primary-tree pin."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", revalidate_instances="always"
    )
    project_id: UUID
    commit: str
    kind: Literal["gitlink", "sha1_file"]
    path: str = Field(min_length=1, max_length=240)

    files: tuple[str, ...] = Field(default=(), max_length=8)

    @field_validator("files")
    @classmethod
    def validate_files(cls, files: tuple[str, ...]) -> tuple[str, ...]:
        """Accept unique literal text paths, never globs or directory traversal."""
        if len(files) != len(set(files)) or any(len(path) > 240 for path in files):
            raise ValueError("Invalid selected files")
        return tuple(sorted(cls.validate_path(path) for path in files))

    @model_validator(mode="before")
    @classmethod
    def reject_archive_requirements(cls, value: Any) -> Any:
        """A source manifest cannot establish a digest of separately packaged bytes."""
        if isinstance(value, Mapping) and (
            value.get("kind") == "archive"
            or any(str(key).startswith("archive_") for key in value)
        ):
            raise ValueError(
                "Archive verification unavailable. Verify the exact archive bytes separately."
            )
        return value

    @field_validator("commit")
    @classmethod
    def validate_commit(cls, value: str) -> str:
        """Accept only full nonzero GitHub commit object IDs."""
        if not _SHA.fullmatch(value) or value == "0" * 40:
            raise ValueError("Expected a full immutable commit")
        return value

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        """Keep tree lookups literal and relative to the admitted root."""
        if not all(_SEGMENT.fullmatch(part) for part in value.split("/")):
            raise ValueError("Invalid dependency pin path")
        return value


def pins_for_primary(
    repositories: list[dict[str, Any]], primary_id: UUID
) -> tuple[ContextPin, ...]:
    """Normalize only the uniquely bound primary's explicit configuration."""
    if not isinstance(repositories, list) or not all(
        isinstance(repo, dict) for repo in repositories
    ):
        raise ValueError("Invalid primary repository list")
    selected = [
        repo for repo in repositories if repo.get("project_id") == str(primary_id)
    ]
    if len(selected) != 1 or selected[0].get("repository_url"):
        raise ValueError("Expected one primary project binding")
    raw = selected[0].get("context_repositories", [])
    if not isinstance(raw, list) or len(raw) > MAX_CONTEXT_REPOSITORIES:
        raise ValueError("Invalid dependency list")
    pins = tuple(ContextPin.model_validate(entry) for entry in raw)
    if len({primary_id, *(pin.project_id for pin in pins)}) != len(pins) + 1 or len(
        {pin.path for pin in pins}
    ) != len(pins):
        raise ValueError("Duplicate dependency project or pin")
    return tuple(sorted(pins, key=lambda pin: pin.path))


@dataclass(frozen=True)
class ContextSource:
    """Immutable provider identity resolved from an administrator-selected project."""

    pin: ContextPin
    tracker_id: UUID
    installation_id: str
    repository_identifier: str
    repository_slug: str


@dataclass(frozen=True)
class ContextSnapshot:
    """Compare the complete snapshot on reauthorization, including flow revision."""

    primary: EventReviewBinding
    revision: int
    sources: tuple[ContextSource, ...]


def _repository_identity(
    project: models.Project, tracker: models.Tracker, account_id: UUID
) -> tuple[str, str, str]:
    """Require the same scoped GitHub identity rules for every source."""
    from preloop.services.publication_credentials import validate_publication_tracker

    validate_publication_tracker(tracker)
    installation = tracker.oauth_installation
    slug = project.slug or ""
    identifier = str(project.identifier)
    if (
        tracker.is_deleted
        or installation is None
        or installation.provider != "github"
        or installation.account_id != account_id
        or installation.suspended_at is not None
        or not re.fullmatch(r"[1-9][0-9]{0,18}", str(installation.external_id))
        or (tracker.url or "").rstrip("/")
        not in {"https://github.com", "https://api.github.com"}
        or not re.fullmatch(r"[1-9][0-9]{0,18}", identifier)
        or not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", slug)
        or slug.split("/")[1] in {".", ".."}
    ):
        raise ValueError("Review repository identity unavailable")
    return identifier, slug, str(installation.external_id)


def resolve_context(
    db: Session,
    primary: EventReviewBinding,
    *,
    proposed: list[dict[str, Any]] | None = None,
) -> ContextSnapshot | None:
    """Resolve candidate sources for an already authorized event review.

    The snapshot alone grants no permission to fetch or expose data. It requires
    separate administrator approval, audience checks and runtime enforcement.
    """
    from preloop.models import crud
    from preloop.schemas.ci_execution import EventReviewBinding
    from preloop.services.event_review import event_review_posting_configured
    from preloop.services.platform_review import project_in_posting_scope
    from preloop.services.read_only_review import validate_read_only_flow
    from preloop.services.review_integrity import inspection_required

    primary = EventReviewBinding.model_validate(primary)
    flow = crud.crud_flow.get(
        db, id=primary.flow_id, account_id=primary.account_id, refresh=True
    )
    if flow is None or not flow.is_enabled or flow.retired_at is not None:
        raise ValueError("Review flow unavailable")
    config = flow.git_clone_config
    if not isinstance(config, dict):
        raise ValueError("Invalid review configuration")
    repositories = config.get("repositories") or []
    if proposed is not None:
        if (
            not isinstance(repositories, list)
            or len(repositories) != 1
            or not isinstance(repositories[0], dict)
        ):
            raise ValueError("Pinned sources require a dedicated hosted review")
        repositories = [{**repositories[0], "context_repositories": proposed}]
    pins = pins_for_primary(repositories, primary.project_id)
    if not pins:
        return None
    validate_read_only_flow(flow)
    if (
        primary.source != "tracker_event"
        or primary.fork_label_event_id is not None
        or flow.runner_pool != "server"
        or not event_review_posting_configured(flow)
        or not project_in_posting_scope(config, primary.project_id)
        or flow.trigger_event_source != str(primary.tracker_id)
        or primary.event_type not in (flow.trigger_event_types or [])
        or not inspection_required(flow)
        or not flow.validate_result
        or not flow.result_schema
        or config.get("setup_commands")
        or config.get("ci_project_selection")
        or len(repositories) != 1
        or repositories[0].get("tracker_id") != str(primary.tracker_id)
        or flow.trigger_project_ids != [str(primary.project_id)]
    ):
        raise ValueError(
            "Pinned sources require a dedicated hosted same-repository event review"
        )
    known = crud.crud_ci_administration.active_account_projects(
        db,
        account_id=primary.account_id,
        project_ids=[primary.project_id, *(pin.project_id for pin in pins)],
    )
    owner = known.get(str(primary.project_id))
    if owner is None:
        raise ValueError("Primary repository unavailable")
    project, tracker = owner
    identifier, slug, installation_id = _repository_identity(
        project, tracker, primary.account_id
    )
    if (
        tracker.id != primary.tracker_id
        or installation_id != primary.installation_id
        or identifier != primary.repository_identifier
        or slug.lower() != primary.repository_slug.lower()
        or tracker.url != primary.tracker_url
    ):
        raise ValueError("Primary repository identity changed")
    revision: Any = flow.config_revision
    if type(revision) is not int or revision < 1:
        raise ValueError("Review flow revision unavailable")
    sources = []
    identifiers = {identifier}
    slugs = {slug.lower()}
    for pin in pins:
        match = known.get(str(pin.project_id))
        if match is None:
            raise ValueError("Dependency project unavailable")
        project, tracker = match
        identifier, slug, installation_id = _repository_identity(
            project, tracker, primary.account_id
        )
        if identifier in identifiers or slug.lower() in slugs:
            raise ValueError("Duplicate dependency repository identity")
        identifiers.add(identifier)
        slugs.add(slug.lower())
        sources.append(
            ContextSource(pin, tracker.id, installation_id, identifier, slug)
        )
    return ContextSnapshot(primary, revision, tuple(sources))
