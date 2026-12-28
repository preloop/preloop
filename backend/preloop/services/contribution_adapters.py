"""Private host interfaces for contributions. No credentials or transports."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import FastAPI
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from preloop.models import models
from preloop.services import contribution_publisher as public, contribution_run as runs

VERSION = r"^v?[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?$"
Version = Annotated[str, Field(pattern=VERSION, max_length=64)]
Commit = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
Artifact = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Evidence(BaseModel):
    """Only trusted host code constructs these records from local observations."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Upstream(Evidence):
    """Operation readback and the actual change, including an explicit issue link."""

    opened: public.Opened
    sequence: int = Field(gt=0)
    state: Literal["opened", "closed", "declined", "merged"]
    change: int | None = Field(default=None, gt=0)
    linked_issue: int | None = Field(default=None, gt=0)
    merge_sha: Commit | None = None
    merged_at: AwareDatetime | None = None


class Inclusion(Evidence):
    """A verified release manifest entry for a particular merged commit."""

    repository: str
    change: int = Field(gt=0)
    merge_sha: Commit
    version: Version
    artifact: Artifact
    capability: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,128}$")
    released_at: AwareDatetime


class Running(Evidence):
    """Build currently serving the account, from the installation or rollout host."""

    account_id: UUID
    mode: Literal["cloud", "self-hosted"]
    version: Version
    artifact: Artifact
    generation: int = Field(gt=0)
    observed_at: AwareDatetime
    rolled_back: bool = False


class Access(Evidence):
    """Effective capability on this build for this exact membership."""

    account_id: UUID
    user_id: UUID
    artifact: Artifact
    generation: int = Field(gt=0)
    capability: str
    enabled: bool
    observed_at: AwareDatetime


# What a reader answers when the public text or change is not the approved one.
MISMATCH: Literal["mismatch"] = "mismatch"
# What it answers when nothing of the kind is public, well after the attempt.
NOT_FOUND: Literal["not_found"] = "not_found"
Lookup = Callable[
    [public.PublicRequest, Mapping[str, Any]],
    "Upstream | Literal['mismatch', 'not_found'] | None",
]


@dataclass(frozen=True)
class Adapters:
    """Operator-owned dependencies. All four observation readers are local only.

    Publishing needs none of them: it uses the person's own authorisation.
    ``funding`` supplies the runner for a pull request and who pays for it.
    Without ``forge`` the state of a publication is read from GitHub's public
    data. Only the two private readers receive membership identifiers.
    """

    funding: runs.Funding = runs.unavailable
    forge: Lookup | None = None
    release: Callable[[int, str], Inclusion | None] | None = None
    running: Callable[[UUID], Running | None] | None = None
    access: Callable[[UUID, UUID, str], Access | None] | None = None
    receipt_key: bytes | None = field(default=None, repr=False)

    def resources(self, user: models.User, model_id: UUID) -> runs.Resources:
        """Refuse a runner that could publish, and a ceiling that is no amount."""
        try:
            policy = self.funding(user, model_id)
        except (LookupError, OSError):
            return runs.Resources()
        if not isinstance(policy, runs.Resources):
            return runs.Resources()
        if policy.ceiling is not None and (
            not isinstance(policy.ceiling, Decimal)
            or not policy.ceiling.is_finite()
            or policy.ceiling <= 0
        ):
            return replace(policy, runner=None, ceiling=None)
        if (
            not callable(getattr(policy.runner, "start", None))
            or not callable(getattr(policy.runner, "lookup", None))
            # The worker has no way to publish.
            or hasattr(policy.runner, "open")
            or hasattr(policy.runner, "publish")
        ):
            return replace(policy, runner=None)
        return policy


def configured(app: FastAPI) -> Adapters:
    """Use only the server's explicitly installed contract.

    An embedding host passes it to the application factory. A plugin offers
    it as the service ``contribution_adapters``.
    """
    adapters = getattr(app.state, "contribution_adapters", None)
    if isinstance(adapters, Adapters):
        return adapters
    from preloop.plugins import get_plugin_manager

    offered = get_plugin_manager().get_service("contribution_adapters")
    return offered if isinstance(offered, Adapters) else Adapters()
