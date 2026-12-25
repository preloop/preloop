"""Project schemas for request and response validation."""

from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_serializer,
    field_validator,
)

from preloop.models.schemas.flow import (
    RepositoryBinding,
    validate_repository_bindings,
)

REPOSITORY_BINDINGS_SETTING = "repository_bindings"

_BINDINGS_ADAPTER = TypeAdapter(List[RepositoryBinding])


def normalize_project_settings(
    settings: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Validate the repository binding stored in project settings.

    ``settings["repository_bindings"]`` is the project-level default that
    every flow triggered by this (issue-only) project inherits. It uses the
    same entry shape as ``git_clone_config.repository_bindings``.

    Args:
        settings: Settings dict from a create or update request.

    Returns:
        The settings with the binding list normalized, or None.

    Raises:
        ValueError: The binding list is malformed.
    """
    if not settings or REPOSITORY_BINDINGS_SETTING not in settings:
        return settings
    raw = settings[REPOSITORY_BINDINGS_SETTING]
    if raw is None:
        return settings
    bindings = validate_repository_bindings(_BINDINGS_ADAPTER.validate_python(raw))
    return {
        **settings,
        REPOSITORY_BINDINGS_SETTING: [
            binding.model_dump(mode="json") for binding in bindings
        ],
    }


class ProjectBase(BaseModel):
    """Base model for project data."""

    name: str = Field(..., description="Project name")
    identifier: str = Field(..., description="Project identifier")
    description: Optional[str] = Field(None, description="Project description")
    settings: Optional[Dict] = Field(None, description="Project-specific settings")
    tracker_configurations: Optional[Dict] = Field(
        None, description="Issue tracker configurations"
    )


class ProjectCreate(ProjectBase):
    """Model for creating a new project."""

    organization_id: str = Field(..., description="Organization ID")

    @field_validator("settings")
    @classmethod
    def validate_settings(cls, value: Optional[Dict]) -> Optional[Dict]:
        """Validate the repository binding default when present."""
        return normalize_project_settings(value)


class ProjectUpdate(BaseModel):
    """Model for updating a project."""

    name: Optional[str] = Field(None, description="New project name")
    description: Optional[str] = Field(None, description="New project description")
    settings: Optional[Dict] = Field(None, description="Updated project settings")
    tracker_configurations: Optional[Dict] = Field(
        None, description="Updated issue tracker configurations"
    )

    @field_validator("settings")
    @classmethod
    def validate_settings(cls, value: Optional[Dict]) -> Optional[Dict]:
        """Validate the repository binding default when present."""
        return normalize_project_settings(value)


class ProjectRepositoryBinding(BaseModel):
    """The code repositories an issue project's flows work on."""

    repository_bindings: List[RepositoryBinding] = Field(
        max_length=50,
        description=(
            "Repositories on connected code trackers. An empty list removes "
            "the binding. With several entries, mark one as the default."
        ),
    )

    @field_validator("repository_bindings")
    @classmethod
    def validate_bindings(
        cls, value: List[RepositoryBinding]
    ) -> List[RepositoryBinding]:
        """Reject duplicate repositories and several defaults."""
        return validate_repository_bindings(value)


class ProjectRepositoryMetadata(BaseModel):
    """Repository identity and default branch verified by the provider."""

    repository_id: str = Field(description="Immutable provider repository ID")
    full_name: str = Field(description="Current provider repository full name")
    default_branch: str = Field(description="Current provider default branch")


class ProjectRepositoryMetadataError(BaseModel):
    """Why repository metadata could not be populated during registration."""

    code: str
    message: str


class ProjectResponse(ProjectBase):
    """Response model for project data."""

    id: UUID = Field(..., description="Project ID")
    organization_id: UUID = Field(..., description="Organization ID")
    created_at: str = Field(..., description="Creation timestamp")
    updated_at: str = Field(..., description="Last update timestamp")
    repository_slug: Optional[str] = Field(
        None, description="Current repository slug stored on the project"
    )
    repository_metadata: Optional[ProjectRepositoryMetadata] = None
    group: Optional[str] = Field(
        None,
        description=(
            "Grouping label inside the organization, for example the "
            "Bitbucket project a repository belongs to."
        ),
    )

    @field_serializer("id", "organization_id")
    def serialize_uuid(self, value: UUID) -> str:
        """Serialize UUID to string for JSON response."""
        return str(value)

    model_config = ConfigDict(from_attributes=True)


class ProjectRegistrationResponse(ProjectResponse):
    """Project registration and the outcome of its live repository lookup."""

    repository_metadata_error: Optional[ProjectRepositoryMetadataError] = None


class TestConnectionRequest(BaseModel):
    """Request model for testing a project connection."""

    organization: str = Field(..., description="Organization identifier (name or ID)")
    project: str = Field(..., description="Project identifier (name or ID)")


class TestConnectionResponse(BaseModel):
    """Response model for testing a project connection."""

    success: bool = Field(..., description="Whether the connection test was successful")
    message: str = Field(..., description="Connection test result message")
    details: Optional[Dict] = Field(
        None, description="Additional details about the connection"
    )


class ProjectTransferRequest(BaseModel):
    """Move a repository project to the organization that now owns it."""

    organization_id: str = Field(..., description="Destination organization ID")
    dry_run: bool = Field(
        True,
        description=(
            "Preview only (default). Set to false to apply the move. The "
            "preview runs every check the apply runs, including the live "
            "destination access check."
        ),
    )


class RepositoryLocation(BaseModel):
    """Where a repository project is bound."""

    organization_id: str
    organization_name: str
    tracker_id: str
    full_name: Optional[str] = None


class ProjectTransferReceipt(BaseModel):
    """Result of a repository project transfer or its preview."""

    project_id: str
    repository_id: str
    status: str = Field(
        ...,
        description="'preview', 'transferred' (moved organization), 'updated' (same organization, "
        "owner/name refreshed) or 'unchanged' (already bound)",
    )
    source: RepositoryLocation
    destination: RepositoryLocation
    changes: List[str] = Field(default_factory=list)
    not_carried_over: List[str] = Field(
        default_factory=list,
        description="Grants and settings that stay with the source and must be "
        "re-established deliberately in the destination, if wanted.",
    )
    manual_actions: List[str] = Field(default_factory=list)
