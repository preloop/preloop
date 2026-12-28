"""Controller-only policy and execution bindings. No agent-supplied capabilities."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from preloop.schemas.ci_execution import EventReviewBinding

from . import Commit, Record, Resolved

Revision = Annotated[int, Field(strict=True, gt=0)]
ProviderId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Audience(Record):
    """Exact reader-set digests from the authority, never visibility labels."""

    account_readers: Digest
    primary_readers: Digest | None
    retention_days: int = Field(strict=True, ge=0, le=365)
    quotes_approved: Literal[True]


class Route(Record):
    """Only an account-bound, metered destination is eligible."""

    account_id: UUID
    model_id: UUID
    credential_id: UUID
    destination: Digest
    runtime: Digest


class Policy(Record):
    """One independently revocable approval for one primary and flow revision."""

    version: Literal["repository-context/v1"]
    id: UUID
    revision: Revision
    owner_id: UUID
    account_id: UUID
    flow_id: UUID
    flow_revision: Revision
    selection: Resolved
    route: Route
    audience: Audience
    trusted_authors: frozenset[ProviderId] = frozenset()
    base_branches: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        proposal = self.selection.proposal
        review = proposal.mode == "event"
        if (
            not proposal.sources
            or self.route.account_id != self.account_id
            or bool(self.audience.primary_readers) != review
            or bool(self.trusted_authors) != review
            or bool(self.base_branches) != review
            or (review and not all(s.required for s in proposal.sources))
        ):
            raise ValueError("Check recipients, initiators, route and required files")
        return self


class Binding(Record):
    """Controller-derived facts for one run and its actual recipient."""

    policy: Policy
    execution_id: UUID
    event: EventReviewBinding | None = None
    author_id: ProviderId | None = None
    head_repository_id: ProviderId | None = None
    initiator_id: UUID | None = None

    @model_validator(mode="after")
    def provenance(self) -> Self:
        policy = self.policy
        primary = policy.selection.primary
        event = self.event
        if policy.selection.proposal.mode == "manual":
            if (
                event
                or self.author_id
                or self.head_repository_id
                or self.initiator_id != policy.owner_id
            ):
                raise ValueError("Start this analysis as the approving owner")
        elif (
            not event
            or self.initiator_id is not None
            or self.author_id not in policy.trusted_authors
            or self.head_repository_id != primary.repository_id
            or event.source != "tracker_event"
            or event.context_grant_id is not None
            or event.fork_label_event_id is not None
            or len(event.head_sha) != 40
            or len(event.base_sha) != 40
            or event.head_sha == "0" * 40
            or event.base_sha == "0" * 40
            or event.draft
            or event.action == "labeled"
            or event.account_id != policy.account_id
            or event.flow_id != policy.flow_id
            or event.project_id != primary.project_id
            or event.tracker_id != primary.tracker_id
            or event.installation_id != primary.installation_id
            or event.repository_identifier != primary.repository_id
            or event.repository_slug != primary.slug
            or event.base_branch not in policy.base_branches
        ):
            raise ValueError("Expected an approved same-repository event and author")
        return self

    @property
    def head(self) -> Commit:
        """Return the exact primary revision for pin verification."""
        head = (
            self.event.head_sha
            if self.event
            else self.policy.selection.proposal.primary_commit
        )
        if not head:
            raise ValueError("Missing primary commit")
        return head

    def digest(self) -> str:
        """Stable across controller restarts regardless of set iteration order."""
        data = self.model_dump(mode="json")
        for key in ("trusted_authors", "base_branches"):
            data["policy"][key].sort()
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


REQUIRED_CONTROLS = frozenset(
    {
        "hosted_isolation",
        "controller_only_tools",
        "no_command_access",
        "restricted_egress",
        "no_transcripts_or_restore",
        "metered_account_route",
        "verified_recipients",
        "observable_delivery",
    }
)


def blockers(controls: frozenset[str]) -> list[str]:
    """Only a trusted runtime adapter can establish a control."""
    return sorted(REQUIRED_CONTROLS - controls)


class Authority:
    """Re-resolve the complete binding, including live access and recipient sets.

    The controller must return None on removal, stale permissions, unknown
    readers, disabled rollout, changed primary, or an unverified model route.
    Never construct this from a flow setting or a tool argument.
    """

    def __init__(
        self,
        binding: Binding,
        controls: frozenset[str],
        refresh: Callable[[UUID], Binding | None],
    ) -> None:
        if blockers(controls):
            raise PermissionError("Runtime cannot isolate repository context")
        self.binding = Binding.model_validate(binding)
        self._refresh = refresh
        self.revoked = False
        self.check()

    def check(self) -> None:
        """An observed revocation is terminal even if access is restored later."""
        if self.revoked or self._refresh(self.binding.execution_id) != self.binding:
            self.revoked = True
            raise PermissionError("Repository context changed. Renew owner approval.")
