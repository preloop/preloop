"""Shapes of the Claude organization bootstrap exchange (issue #2866)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class ClaudeOrgBootstrapPolicy(BaseModel):
    """``GET /claude-org/devices/bootstrap``: what the CLI needs to enroll.

    Attributes:
        salt: The account's discovery salt for the workstation fingerprint.
        runner_allowed: False when the account forbids runners.
        discovery_interval_s: Report interval the runner should use.
        content_upload: Whether redacted extension content may be uploaded.
    """

    salt: str
    runner_allowed: bool
    discovery_interval_s: int
    content_upload: bool


class ClaudeOrgBootstrapDevice(BaseModel):
    """Device names, the same fields a discovery report sends."""

    model_config = ConfigDict(extra="ignore")

    hostname: Optional[str] = Field(None, max_length=255)
    os_user: Optional[str] = Field(None, max_length=255)
    os_version: Optional[str] = Field(None, max_length=255)
    hardware_model: Optional[str] = Field(None, max_length=255)


class ClaudeOrgBootstrapExchange(BaseModel):
    """``POST /claude-org/devices/bootstrap`` body."""

    model_config = ConfigDict(extra="forbid")

    workstation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    user_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    cli_version: str = Field(min_length=1, max_length=64)
    os: str = Field(min_length=1, max_length=16)
    arch: str = Field(min_length=1, max_length=16)
    device: Optional[ClaudeOrgBootstrapDevice] = None


class ClaudeOrgBootstrapResult(BaseModel):
    """The exchange result.

    ``runner_token`` is absent when a signed-in user's runner already covers
    the workstation; the CLI then records ``already_onboarded``.
    """

    runner_id: str
    runner_token: Optional[str] = None
    account_slug: Optional[str] = None
