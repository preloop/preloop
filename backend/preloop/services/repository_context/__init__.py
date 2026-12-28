"""Read-only flow sources. Configuration and preview never confer authority."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from preloop.services.review_context import ContextPin

MAX_SOURCES = 4
MAX_FILES = 32
MAX_BYTES = 256 * 1024
MAX_RESULT = 8192
MAX_CALLS = 128
LEASE_SECONDS = 15
Commit = Annotated[str, AfterValidator(ContextPin.validate_commit)]
FilePath = Annotated[
    str, Field(max_length=240), AfterValidator(ContextPin.validate_path)
]
Line = Annotated[int, Field(strict=True, ge=1, le=32768)]


class Record(BaseModel):
    """Reject unknown grants and validate even preconstructed values."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", revalidate_instances="always"
    )


class RequiredRead(Record):
    """One file or an inclusive, one-based range of lines."""

    path: FilePath
    start: Line | None = None
    end: Line | None = None

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if (self.start is None) != (self.end is None) or (
            self.start and self.end and self.end < self.start
        ):
            raise ValueError("Provide both start and end in ascending order")
        return self


def contains(root: str, path: str) -> bool:
    """Compare complete path segments only."""
    return path == root or path.startswith(root + "/")


class Source(Record):
    """Every source must resolve, even one without additional read obligations."""

    project_id: UUID
    alias: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    roots: tuple[FilePath, ...] = Field(min_length=1, max_length=8)
    required: tuple[RequiredRead, ...] = Field(default=(), max_length=16)
    kind: Literal["fixed", "gitlink", "sha1_file"]
    commit: Commit
    path: FilePath | None = None

    @model_validator(mode="after")
    def unambiguous(self) -> Self:
        if self.alias == "primary" or (self.kind == "fixed") != (self.path is None):
            raise ValueError("Use a unique alias and a path only for primary-tree pins")
        for i, root in enumerate(self.roots):
            for other in self.roots[:i]:
                a, b = root.lower(), other.lower()
                if contains(a, b) or contains(b, a):
                    raise ValueError("Select distinct, non-overlapping roots")
        for i, read in enumerate(self.required):
            if not any(contains(root, read.path) for root in self.roots):
                raise ValueError("Required file is outside the selected roots")
            for previous in self.required[:i]:
                if previous.path.lower() == read.path.lower() and (
                    (read.start or 1) <= (previous.end or 32768)
                    and (previous.start or 1) <= (read.end or 32768)
                ):
                    raise ValueError("Duplicate or overlapping required reads")
        return self


class Proposal(Record):
    """A candidate for one primary. Empty sources preserve ordinary operation."""

    primary_id: UUID
    mode: Literal["manual", "event"]
    primary_commit: Commit | None = None
    sources: tuple[Source, ...] = Field(max_length=MAX_SOURCES)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if self.sources and (self.mode == "manual") != bool(self.primary_commit):
            raise ValueError("Manual analysis requires a fixed primary commit")
        projects = {self.primary_id}
        aliases: set[str] = set()
        pins: set[str] = set()
        for source in self.sources:
            if (
                source.project_id in projects
                or source.alias in aliases
                or (source.path and source.path.lower() in pins)
            ):
                raise ValueError("Duplicate project, alias or primary pin")
            projects.add(source.project_id)
            aliases.add(source.alias)
            if source.path:
                pins.add(source.path.lower())
        return self


class Repository(Record):
    """Provider identity resolved by the controller from a connected project."""

    project_id: UUID
    tracker_id: UUID
    installation_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    repository_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    slug: str = Field(pattern=r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}$")


class Resolved(Record):
    """Identities in the same order as the selected sources."""

    proposal: Proposal
    primary: Repository
    repositories: tuple[Repository, ...]

    @model_validator(mode="after")
    def identities(self) -> Self:
        repos = (self.primary, *self.repositories)
        ids = (self.proposal.primary_id, *(s.project_id for s in self.proposal.sources))
        if (
            tuple(r.project_id for r in repos) != ids
            or len({r.repository_id for r in repos}) != len(ids)
            or len({r.slug.lower() for r in repos}) != len(ids)
            or any(r.slug.split("/")[1] in (".", "..") for r in repos)
        ):
            raise ValueError("Missing or duplicate connected repository")
        return self
