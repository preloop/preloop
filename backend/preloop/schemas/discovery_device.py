"""Responses for the devices that report discovery and the people behind them."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from preloop.schemas.discovery_evidence import CodexManagedPolicy

from preloop.models.models.discovery_device import DEVICE_LABEL_MAX_LENGTH

NameSource = Literal[
    "label",
    "reported_hostname",
    "runner_hostname",
    "runner_name",
    "enrollment_hostname",
]


class DevicePerson(BaseModel):
    """A member linked to a device, shown as on the Users page."""

    id: UUID
    name: str
    email: str | None = Field(
        default=None,
        description="Present only for viewers who may see the user list.",
    )
    claimed: bool = Field(
        default=False,
        description=(
            "Credited on this device only through a Claude seat that claimed "
            "the person's email; not verified yet."
        ),
    )


class EnrolledAgent(BaseModel):
    """A managed agent onboarded on a device."""

    id: UUID
    name: str
    role: str | None = Field(
        default=None, description="The agent's ``role`` tag, when set."
    )


class DeviceAgent(BaseModel):
    """An agent type seen on a device."""

    agent_kind: str
    version: str | None = None
    onboarded: bool
    enrolled: list[EnrolledAgent] = Field(default_factory=list)


class DiscoveryDevice(BaseModel):
    """One reporting device, named from what the server already holds."""

    model_config = ConfigDict(from_attributes=True)

    fingerprint: str
    name: str | None = Field(
        description=(
            "Admin label, else the hostname the device reported, else a "
            "runner's hostname or name, else the hostname recorded at "
            "onboarding; null when the server holds none."
        )
    )
    name_source: NameSource | None = None
    label: str | None = None
    hostname: str | None = Field(
        default=None, description="Hostname from the latest report."
    )
    os: str | None = Field(default=None, description="OS family.")
    os_version: str | None = None
    os_user: str | None = Field(
        default=None, description="Signed-in OS account that ran the CLI."
    )
    hardware_model: str | None = None
    serial_number: str | None = None
    cli_version: str | None = None
    reported_at: datetime | None = Field(
        default=None, description="When the latest report arrived."
    )
    people: list[DevicePerson] = Field(default_factory=list)
    agents: list[DeviceAgent] = Field(default_factory=list)
    codex_managed_policies: list[CodexManagedPolicy] = Field(
        default_factory=list, exclude_if=lambda policies: not policies
    )
    extension_count: int = 0
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    runner_ids: list[UUID] = Field(default_factory=list)


class DiscoveryDeviceList(BaseModel):
    """Every reporting device on the account."""

    items: list[DiscoveryDevice]
    versions_visible: bool = Field(
        description="False when runner-reported agent versions are hidden."
    )
    truncated: bool = Field(
        default=False,
        description="True when more devices exist than the list returns.",
    )


class DeviceLabelUpdate(BaseModel):
    """An admin-given name for a device; blank clears it."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=DEVICE_LABEL_MAX_LENGTH)
