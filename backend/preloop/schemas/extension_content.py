"""Bounded API contracts for extension content uploaded for review."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from preloop.schemas.agent_discovery import HEX_SHA256_PATTERN
from preloop.schemas.discovered_extension import HASH_PATTERN
from preloop.services import extension_content as policy

ContentKind = Literal["plugin", "skill", "hook", "command", "subagent"]

FileStatus = Literal[
    "stored",
    "binary",
    "too_large",
    "symlink",
    "private_key",
    "over_budget",
    "not_selected",
    "unreadable",
]
# How a file reached through a symlink was treated: "followed" when the link
# stayed inside the scanned home or project and its target was read, otherwise
# why the link was not followed (its target is then not part of the hash).
LinkState = Literal["followed", "outside_root", "other_device", "dangling", "loop"]
HookStatus = Literal["stored", "too_large", "private_key", "over_budget"]
WithheldReason = Literal["excluded", "too_large"]
Verification = Literal["verified", "partial", "unverified", "none"]
RedactionType = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
RedactionCounts = dict[RedactionType, Annotated[int, Field(ge=1, le=100_000)]]
VERSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$"


def _bounded_redactions(value: dict[str, int]) -> dict[str, int]:
    if len(value) > 64:
        raise ValueError("too many redaction types")
    return value


class ContentPair(BaseModel):
    """One extension content, named by kind and inventory hash."""

    model_config = ConfigDict(extra="forbid")

    extension_kind: ContentKind
    content_hash: str = Field(pattern=HASH_PATTERN)


class ContentQuery(BaseModel):
    """Collector question: which of these hashes does the account lack."""

    model_config = ConfigDict(extra="forbid")

    workstation_fingerprint: str | None = Field(
        default=None, pattern=HEX_SHA256_PATTERN
    )
    items: list[ContentPair] = Field(max_length=policy.MAX_QUERY_HASHES)


class ContentLimits(BaseModel):
    """Server-side caps, so a collector can stay under them."""

    text_bytes: int = policy.MAX_TEXT_BYTES
    item_bytes: int = policy.MAX_ITEM_BYTES
    item_entries: int = policy.MAX_ITEM_ENTRIES
    upload_items: int = policy.MAX_UPLOAD_ITEMS
    upload_bytes: int = policy.MAX_UPLOAD_BYTES


class ContentQueryResponse(BaseModel):
    """Whether the account collects content, and which hashes it lacks."""

    collect: bool
    reason: Literal["account_opt_out"] | None = None
    missing: list[ContentPair]
    retention_days: int
    limits: ContentLimits = Field(default_factory=ContentLimits)


class ContentFile(BaseModel):
    """One entry of an extension's file list, with text when it was sent."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    sha256: str | None = Field(default=None, pattern=HEX_SHA256_PATTERN)
    size: int | None = Field(default=None, ge=0, le=16 * 1024 * 1024)
    status: FileStatus
    text: str | None = Field(default=None, max_length=policy.MAX_TEXT_BYTES)
    redactions: RedactionCounts = Field(default_factory=dict)
    link: LinkState | None = None

    _bounded = field_validator("redactions")(_bounded_redactions)

    @model_validator(mode="after")
    def _link_matches_status(self) -> "ContentFile":
        """A followed link names a hashed file; any other link state a symlink.

        Returns:
            The validated entry.

        Raises:
            ValueError: when the link state contradicts the status.
        """
        if self.link is None:
            return self
        if (self.link == "followed") == (self.status == "symlink"):
            raise ValueError("link state does not match the file status")
        return self


class ContentHook(BaseModel):
    """One hook command with the matcher it runs under."""

    model_config = ConfigDict(extra="forbid")

    matcher: str | None = Field(default=None, max_length=256)
    command_hash: str = Field(pattern=HASH_PATTERN)
    status: HookStatus
    command: str | None = Field(default=None, max_length=policy.MAX_TEXT_BYTES)
    redactions: RedactionCounts = Field(default_factory=dict)
    matcher_redactions: RedactionCounts = Field(default_factory=dict)

    _bounded = field_validator("redactions", "matcher_redactions")(_bounded_redactions)


class ContentItem(ContentPair):
    """The content behind one inventory hash, redacted on the device."""

    files: list[ContentFile] = Field(
        default_factory=list, max_length=policy.MAX_ITEM_ENTRIES
    )
    hooks: list[ContentHook] = Field(
        default_factory=list, max_length=policy.MAX_ITEM_HOOKS
    )
    withheld: WithheldReason | None = None


class ContentUpload(BaseModel):
    """One batch of content from one device."""

    model_config = ConfigDict(extra="forbid")

    workstation_fingerprint: str = Field(pattern=HEX_SHA256_PATTERN)
    collector_version: str | None = Field(default=None, pattern=VERSION_PATTERN)
    redaction_rules: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$")
    items: list[ContentItem] = Field(min_length=1, max_length=policy.MAX_UPLOAD_ITEMS)


class ContentRejection(ContentPair):
    """An item the server did not store, with a fixed reason code."""

    reason: str


class ContentUploadResponse(BaseModel):
    """Counts of what happened to a batch. No text is echoed."""

    stored: int
    kept: int
    rejected: list[ContentRejection]


class StoredFile(BaseModel):
    """A file as an approver reads it."""

    path: str
    sha256: str | None = None
    size: int | None = None
    status: FileStatus
    text: str | None = None
    redactions: dict[str, int] = Field(default_factory=dict)
    verified: bool = False
    link: LinkState | None = None


class StoredHook(BaseModel):
    """A hook command as an approver reads it."""

    matcher: str | None = None
    command_hash: str
    status: HookStatus
    command: str | None = None
    redactions: dict[str, int] = Field(default_factory=dict)
    matcher_redactions: dict[str, int] = Field(default_factory=dict)
    verified: bool = False


class StoredMatcher(BaseModel):
    """The matcher one command runs under."""

    matcher: str | None = None
    command_hash: str


class StoredMatcherSet(BaseModel):
    """One reported assignment of matchers to a hook's commands.

    The content hash covers commands, not matchers. Every distinct
    assignment a device reports for the hash is kept, newest last.
    """

    digest: str
    matchers: list[StoredMatcher]
    first_seen_at: str | None = None
    last_seen_at: str | None = None


class ExtensionContentRead(ContentPair):
    """Stored content of one hash, decrypted for a permitted reader."""

    files: list[StoredFile]
    hooks: list[StoredHook]
    matcher_sets: list[StoredMatcherSet] = Field(default_factory=list)
    withheld: WithheldReason | None = None
    verification: Verification
    redacted: bool
    redaction_count: int
    withheld_count: int
    stored_bytes: int
    redaction_rules: str | None = None
    collector_version: str | None = None
    first_stored_at: datetime
    last_reported_at: datetime
    retention_days: int


class ExtensionContentSettingsResponse(BaseModel):
    """The account switch and what is stored under it."""

    collect_enabled: bool
    notice_pending: bool
    stored_contents: int
    stored_bytes: int
    retention_days: int
    updated_by_user_id: str | None = None
    updated_at: str | None = None


class ExtensionContentSettingsUpdate(BaseModel):
    """Change the switch, acknowledge the one-time notice, or both."""

    model_config = ConfigDict(extra="forbid")

    collect_enabled: bool | None = None
    acknowledge_notice: bool = False
