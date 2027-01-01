"""Bounded extension metadata and account approval API contracts."""

import re
import unicodedata
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from preloop.schemas.extension_capabilities import ExtensionCapability

ExtensionKind = Literal["plugin", "skill", "hook", "command", "mcp_server", "subagent"]
ApprovalState = Literal["approved", "unapproved", "unknown"]
EffectiveState = Literal[
    "approved", "unapproved", "unknown", "content_changed", "content_unverified"
]
ContentHashStatus = Literal["ok", "too_large", "unreadable"]
SourceKind = Literal[
    "official_marketplace",
    "third_party_marketplace",
    "git",
    "local",
    "builtin",
    "unknown",
]
HASH_PATTERN = r"^sha256:[0-9a-f]{64}$"
IDENTIFIER_PATTERN = r"^[^\x00-\x1f\x7f/\\]{1,128}$"
VERSION_CONSTRAINT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9.+_\-]*(?:\.\*)?$"


DetailText = Annotated[str, Field(max_length=300)]


class ExtensionHookCommand(BaseModel):
    """Executable classification without arguments or source paths."""

    model_config = ConfigDict(extra="forbid")
    executable: str = Field(pattern=r"^[A-Za-z0-9_.+\-]{1,128}$")
    preloop_managed: bool
    script: bool = False
    in_project: bool = False


class ExtensionHookMatcher(BaseModel):
    """One matcher and the commands bound to it."""

    model_config = ConfigDict(extra="forbid")
    matcher: DetailText = ""
    matcher_withheld: bool = False
    count: int = Field(ge=1, le=10000)
    commands: list[ExtensionHookCommand] = Field(max_length=10000)

    @model_validator(mode="after")
    def consistent_count(self) -> "ExtensionHookMatcher":
        """Require one classification per command and withhold private matchers."""
        if self.count != len(self.commands) or (self.matcher_withheld and self.matcher):
            raise ValueError("Inconsistent hook matcher")
        validate_detail_text(self.matcher)
        return self


class ExtensionBundleCounts(BaseModel):
    """Observed components within an installed plugin."""

    model_config = ConfigDict(extra="forbid")
    skills: int = Field(ge=0, le=10000)
    commands: int = Field(ge=0, le=10000)
    hooks: int = Field(ge=0, le=10000)
    mcp_servers: int = Field(ge=0, le=10000)
    agents: int = Field(ge=0, le=10000)


BundleName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")]
EventName = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_\-]{0,31}$")]
ToolName = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.:*()| \-]{0,63}$")]
OPTIONAL_HOST_PATTERN = (
    r"^(?:localhost|[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?)+)?$"
)
OptionalHost = Annotated[str, Field(max_length=253, pattern=OPTIONAL_HOST_PATTERN)]


class ExtensionBundleNames(BaseModel):
    """Names of the components a plugin bundles, bounded for display."""

    model_config = ConfigDict(extra="forbid")
    skills: list[BundleName] = Field(default_factory=list, max_length=50)
    commands: list[BundleName] = Field(default_factory=list, max_length=50)
    agents: list[BundleName] = Field(default_factory=list, max_length=50)
    mcp_servers: list[BundleName] = Field(default_factory=list, max_length=50)


def validate_detail_text(value: str) -> str:
    """Reject paths, URLs, controls and noncanonical authored whitespace."""
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in value):
        raise ValueError("Control characters are not allowed")
    if " ".join(value.split()) != value:
        raise ValueError("Text must have normalized whitespace")
    if re.search(
        r"(?i)([a-z][a-z0-9+.-]*://|www\.|[a-z]:[\\/]|(^|[\s(\"'])[/\\~]|[\w.-]+/[^\s]+)",
        value,
    ):
        raise ValueError("Paths and URLs are not allowed")
    return value


SCHEMA5_DETAIL_FIELDS = (
    "skill_origin",
    "read_problem",
    "marketplace",
    "homepage_host",
    "repository_host",
    "license",
    "modified_at",
    "tools_declared",
    "allowed_tools",
    "hook_events",
    "bundle_names",
    "transport",
    "command",
    "url_host",
)


class ExtensionDetails(BaseModel):
    """Bounded descriptive metadata; bodies and command strings are forbidden."""

    model_config = ConfigDict(extra="forbid")
    skill_origin: Literal[
        "", ".agent", ".agents", ".claude", ".cursor", ".codex", "claude_shared", "kit"
    ] = ""
    read_problem: Literal["", "dangling", "outside_root", "other_device", "loop"] = ""
    name: DetailText = ""
    description: DetailText = ""
    description_withheld: bool = False
    invocation: DetailText = ""
    script_count: int | None = Field(default=None, ge=0, le=10000)
    plugin: DetailText = ""
    author: DetailText = ""
    bundles: ExtensionBundleCounts | None = None
    hook_matchers: list[ExtensionHookMatcher] = Field(
        default_factory=list, max_length=10000
    )
    # Schema 5 decision metadata: host names only, never URLs or paths.
    marketplace: DetailText = ""
    homepage_host: OptionalHost = ""
    repository_host: OptionalHost = ""
    license: str = Field(default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9.+\-]{0,63})?$")
    modified_at: str = Field(default="", pattern=r"^(?:\d{4}-\d{2}-\d{2})?$")
    tools_declared: bool = False
    allowed_tools: list[ToolName] = Field(default_factory=list, max_length=50)
    hook_events: list[EventName] = Field(default_factory=list, max_length=50)
    bundle_names: ExtensionBundleNames | None = None
    transport: Literal["", "stdio", "http", "sse"] = ""
    command: str = Field(default="", pattern=r"^(?:[A-Za-z0-9_.+\-]{1,128})?$")
    url_host: OptionalHost = ""

    @field_validator("name", "description", "plugin", "author", "marketplace")
    @classmethod
    def safe_text(cls, value: str) -> str:
        """Apply the authored-text boundary independently of the collector."""
        return validate_detail_text(value)

    @field_validator("invocation")
    @classmethod
    def safe_invocation(cls, value: str) -> str:
        """Allow only the documented generated invocation grammar."""
        if value and not re.fullmatch(
            r"(?:(?:/[A-Za-z0-9_:.-]+|\$[A-Za-z0-9_:.-]+ \(or /skills\))(?:; loaded by the model when relevant)?|loaded by the model when relevant|started by the model as a subagent"
            r"|Runs on [A-Za-z][A-Za-z0-9_-]{0,31})",
            value,
        ):
            raise ValueError("Invalid invocation")
        return value

    @model_validator(mode="after")
    def withheld_description(self) -> "ExtensionDetails":
        """A withheld description never accompanies authored text."""
        if self.description_withheld and self.description:
            raise ValueError("Withheld descriptions must be empty")
        return self


class ExtensionMetadata(BaseModel):
    """Identifiers, hashes and optional bounded descriptive metadata."""

    model_config = ConfigDict(extra="forbid")

    kind: ExtensionKind
    id: str = Field(pattern=IDENTIFIER_PATTERN)
    version: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$"
    )
    source_kind: SourceKind
    source_ref_hash: str | None = Field(default=None, pattern=HASH_PATTERN)
    scope: Literal["user", "project", "managed"]
    project_ref_hash: str | None = Field(default=None, pattern=HASH_PATTERN)
    load_state: Literal["installed_but_not_loaded"] | None = None
    enabled: Literal["true", "false", "unknown"] = "unknown"
    content_hash: str | None = Field(default=None, pattern=HASH_PATTERN)
    content_hash_status: ContentHashStatus = "ok"
    event: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_\-]{0,31}$")
    count: int | None = Field(default=None, ge=1, le=10000)
    id_hashed: bool = False
    details: ExtensionDetails | None = None

    @model_serializer(mode="wrap")
    def serialize_optional_details(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Keep historical v3 replay bytes stable when details are absent."""
        data: dict[str, Any] = handler(self)
        if self.load_state is None:
            data.pop("load_state", None)
        if self.details is None:
            data.pop("details", None)
            return data
        # Empty schema 5 fields are not written, so a replayed observation
        # validates as the version it was sent as, with its original bytes.
        details = data.get("details") or {}
        for key in SCHEMA5_DETAIL_FIELDS:
            if key in details and not details[key]:
                details.pop(key)
        for matcher in details.get("hook_matchers") or []:
            for command in matcher.get("commands") or []:
                for key in ("script", "in_project"):
                    if not command.get(key):
                        command.pop(key, None)
        return data

    def uses_schema5(self) -> bool:
        """Whether these details carry decision metadata added in schema 5."""
        details = self.details
        if details is None:
            return False
        if self.kind in {"mcp_server", "plugin"} and (
            self.kind == "mcp_server" or details.script_count is not None
        ):
            return True
        # A field sent explicitly is schema 5 even when it is empty or false.
        if details.model_fields_set.intersection(SCHEMA5_DETAIL_FIELDS):
            return True
        return any(
            command.model_fields_set & {"script", "in_project"}
            for matcher in details.hook_matchers
            for command in matcher.commands
        )

    @field_validator("id")
    @classmethod
    def bounded_identifier(cls, value: str) -> str:
        """Bound UTF-8 bytes as well as characters."""
        if len(value.encode("utf-8")) > 128:
            raise ValueError("Extension identifier exceeds 128 bytes")
        return value

    @model_validator(mode="after")
    def consistent_scope(self) -> "ExtensionMetadata":
        """Do not alias projects or accept ambiguous hook aggregates."""
        if self.scope == "managed" and self.kind not in {"hook", "mcp_server"}:
            raise ValueError("Managed scope applies only to hooks and MCP servers")
        if (self.scope == "project") != (self.project_ref_hash is not None):
            raise ValueError("Only project scope requires a project hash")
        if self.content_hash_status != "ok" and self.content_hash is not None:
            raise ValueError("A bounded or unreadable extension has no content hash")
        if self.kind == "hook" and (self.event is None or self.count is None):
            raise ValueError("Hooks require event and count")
        if self.kind != "hook" and (self.event is not None or self.count is not None):
            raise ValueError("Only hooks have event and count")
        if self.details is not None:
            details = self.details
            if (
                self.kind not in {"skill", "plugin"}
                and details.script_count is not None
            ):
                raise ValueError("Only skills and plugins have script counts")
            if self.kind != "plugin" and (
                details.bundles is not None
                or details.author
                or details.bundle_names is not None
                or details.homepage_host
                or details.repository_host
            ):
                raise ValueError("Only plugins have author and bundle contents")
            if self.kind != "mcp_server" and (
                details.transport or details.command or details.url_host
            ):
                raise ValueError("Only MCP servers have a transport")
            if self.kind not in {"skill", "command", "subagent", "plugin"} and (
                details.tools_declared or details.allowed_tools
            ):
                raise ValueError(
                    "Only skills, commands, subagents and plugins declare tools"
                )
            if self.kind not in {"skill", "command", "plugin"} and details.hook_events:
                raise ValueError(
                    "Only skills, commands and plugins register hook events"
                )
            if details.hook_matchers:
                if (
                    self.kind != "hook"
                    or sum(item.count for item in details.hook_matchers) != self.count
                ):
                    raise ValueError("Hook matcher counts must match the event count")
        return self


class ExtensionPinCreate(BaseModel):
    """Pin an approval to one reviewed content hash."""

    model_config = ConfigDict(extra="forbid")

    content_hash: str = Field(pattern=HASH_PATTERN)
    version: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$"
    )
    note: str | None = Field(default=None, max_length=512)


class ExtensionPinSummary(BaseModel):
    """A pinned hash with who pinned it and when."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    content_hash: str
    version: str | None
    note: str | None
    pinned_by_user_id: UUID | None
    pinned_by: str | None = None
    pinned_at: datetime


ContentScope = Literal["exact", "any"]
#: How an approved decision treats content. ``pinned``: only reviewed hashes
#: run; ``any_version``: chosen explicitly for a trusted source;
#: ``legacy_any_version``: a name approval from before Approve pinned content.
ApprovalMode = Literal["pinned", "any_version", "legacy_any_version"]


class ExtensionApprovalFields(BaseModel):
    """Decision fields stored on the approval row."""

    model_config = ConfigDict(extra="forbid")

    approval_state: ApprovalState
    version_constraint: str | None = Field(
        default=None, max_length=64, pattern=VERSION_CONSTRAINT_PATTERN
    )
    note: str | None = Field(default=None, max_length=512)


class ExtensionIdentity(BaseModel):
    """Natural key for one account-wide extension decision."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    agent_kind: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    extension_kind: ExtensionKind
    extension_id: str = Field(pattern=IDENTIFIER_PATTERN)

    @field_validator("extension_id")
    @classmethod
    def bounded_identifier(cls, value: str) -> str:
        """Enforce the same byte limit as individual decisions."""
        return ExtensionMetadata.bounded_identifier(value)


class BulkExtensionApproval(BaseModel):
    """A bounded decision over explicit identities.

    Approving pins each item's current content, as a single Approve does.
    """

    model_config = ConfigDict(extra="forbid")
    extensions: list[ExtensionIdentity] = Field(min_length=1, max_length=500)
    approval_state: Literal["approved", "unapproved"]
    only_undecided: bool = False


class ExtensionApprovalUpdate(ExtensionApprovalFields):
    """Replace a decision; null version constraint means any version.

    Approving pins content by default (``content_scope="exact"``): with
    ``pin`` only that hash, otherwise every hash the server holds for the
    extension at decision time. Pins outside that set are replaced unless
    ``keep_existing_pins`` is set. ``content_scope="any"`` records a name
    approval that accepts any content and clears the pins. Both are written
    in one transaction.
    """

    pin: ExtensionPinCreate | None = None
    content_scope: ContentScope | None = None
    keep_existing_pins: bool = False
    expected_revision: int | None = Field(default=None, ge=0)
    evidence_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    hashes: list[Annotated[str, Field(pattern=HASH_PATTERN)]] | None = Field(
        default=None, max_length=50
    )
    idempotency_key: UUID | None = None
    review_id: UUID | None = None
    remove_pin: str | None = Field(default=None, pattern=HASH_PATTERN)

    @model_validator(mode="after")
    def reviewed_scope(self) -> "ExtensionApprovalUpdate":
        """Reject partial review envelopes instead of falling back to classic."""
        parts = (
            self.expected_revision,
            self.evidence_revision,
            self.hashes,
            self.idempotency_key,
        )
        if (
            all(v is None for v in parts)
            and self.remove_pin is None
            and self.review_id is None
        ):
            return self
        if any(v is None for v in parts) or self.pin:
            raise ValueError("Provide the complete reviewed decision")
        if self.content_scope == "any" and not (self.note or "").strip():
            raise ValueError("Give a reason to include future versions")
        if self.approval_state != "approved" or self.content_scope == "any":
            if self.hashes or self.keep_existing_pins or self.remove_pin:
                raise ValueError("Only exact approvals can name or retain pins")
        elif self.remove_pin:
            if self.keep_existing_pins:
                raise ValueError("List only the remaining pins")
        elif not self.hashes or len(set(self.hashes)) != len(self.hashes):
            raise ValueError("Select distinct reviewed content hashes")
        return self

    @model_validator(mode="after")
    def pin_requires_approval(self) -> "ExtensionApprovalUpdate":
        """Only an approved decision can be pinned or opened to any version."""
        if self.pin is not None and self.approval_state != "approved":
            raise ValueError("A pin requires approval_state 'approved'")
        if self.content_scope == "any":
            if self.approval_state != "approved":
                raise ValueError("Any version requires approval_state 'approved'")
            if self.pin is not None:
                raise ValueError("Any version cannot also pin a content hash")
        return self


class ExtensionApprovalSummary(ExtensionApprovalFields):
    """A decision, its audit attribution and its content pins."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")

    id: UUID
    agent_kind: str
    extension_kind: ExtensionKind
    extension_id: str
    revision: int = 1
    previous_hashes: list[str] | None = None
    decided_by_user_id: UUID | None
    decided_at: datetime | None
    pins: list[ExtensionPinSummary] = Field(default_factory=list)
    content_scope: ContentScope | None = None
    approval_mode: ApprovalMode | None = None


class ExtensionLoaded(BaseModel):
    """Claude Code telemetry evidence for one extension (issue #2869).

    Reported by the seats' own clients through the ingest key, so it is a
    signal, never a verification.
    """

    seats: int = Field(
        description="Distinct seats whose sessions loaded it in the last 90 days"
    )
    last_loaded_at: datetime | None = Field(
        default=None, description="Latest load within the last 90 days"
    )


class DiscoveredExtensionSummary(BaseModel):
    """Device inventory joined to its account-wide decision."""

    details: ExtensionDetails | None = None
    fingerprint: str
    profile_ref: str
    agent_kind: str
    extension_kind: ExtensionKind
    extension_id: str
    id_hashed: bool
    version: str | None
    source_kind: SourceKind
    source_ref_hash: str | None
    scope: Literal["user", "project", "managed"]
    project_ref_hash: str | None
    load_state: Literal["installed_but_not_loaded"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    enabled: Literal["true", "false", "unknown"]
    present: bool
    first_seen_at: datetime
    last_seen_at: datetime
    approval_state: ApprovalState
    approval_mode: ApprovalMode | None = None
    effective_state: EffectiveState
    content_hash: str | None
    content_hash_status: ContentHashStatus
    capabilities: list[ExtensionCapability] = Field(default_factory=list)
    preloop_managed: bool = Field(
        default=False,
        description=(
            "A hook whose every command is Preloop's own hook. Approved by "
            "default: with no account decision it does not need one."
        ),
    )
    loaded: ExtensionLoaded | None = Field(
        default=None,
        description="Telemetry load evidence; null when the account has none",
    )


class CurrentContent(BaseModel):
    """One content an Approve would pin, in terms a person can check."""

    content_hash: str
    versions: list[str]
    device_count: int
    device: str | None = Field(
        description="Short device identifier when exactly one device reports it"
    )
    last_seen_at: datetime


class CurrentContentList(BaseModel):
    """What an Approve would pin right now."""

    content_hashes: list[str]
    contents: list[CurrentContent]


class ContentHashBucket(BaseModel):
    """Devices reporting one content hash, or the null bucket with its status."""

    content_hash: str | None
    status: ContentHashStatus = "ok"
    device_count: int
    pinned: bool
    scopes: list[Literal["user", "project", "managed"]] = Field(default_factory=list)


class ExtensionAggregate(BaseModel):
    """Distinct installed extensions across the account's devices."""

    agent_kind: str
    extension_kind: ExtensionKind
    extension_id: str
    details: ExtensionDetails | None = None
    device_count: int
    versions: list[str]
    source_kinds: list[SourceKind]
    approval_state: ApprovalState
    effective_state: EffectiveState = Field(
        description="Worst per-device state among the devices counted in this row"
    )
    pin_count: int = 0
    preloop_managed: bool = Field(
        default=False,
        description=(
            "A hook whose every command is Preloop's own hook. Approved by "
            "default: with no account decision it does not need one."
        ),
    )
    approval_mode: ApprovalMode | None = None
    content_hashes: list[ContentHashBucket] = Field(default_factory=list)
    capabilities: list[ExtensionCapability] = Field(default_factory=list)
    first_seen_at: datetime | None = None
    people_count: int = Field(
        default=0,
        description="Distinct people whose credentials reported this extension",
    )
    device_refs: list[str] = Field(
        default_factory=list,
        description="Up to 20 device fingerprints carrying it, to name inline.",
    )
    person_ids: list[UUID] = Field(
        default_factory=list,
        description="Up to 20 users whose reports include it.",
    )
    last_seen_at: datetime | None = None
    loaded: ExtensionLoaded | None = Field(
        default=None,
        description="Telemetry load evidence; null when the account has none",
    )
    evidence_only: bool = Field(
        default=False,
        description=(
            "Seen only in Claude Code telemetry: no device inventory lists it "
            "(device_count is 0)"
        ),
    )


class ExtensionCoverage(BaseModel):
    """Latest safe coverage metadata reported by one device."""

    fingerprint: str
    collector_version: str | None = None
    completeness: Literal["complete", "partial", "unknown"]
    reasons: list[str] = Field(default_factory=list)
    #: Extension kinds the latest report did not fully enumerate; None when
    #: the collector made no per-kind claims.
    partial_kinds: list[ExtensionKind] | None = None
    reported_at: datetime | None = None


class DiscoveredExtensionList(BaseModel):
    """Keyset-paginated device rows or account aggregates."""

    items: list[DiscoveredExtensionSummary] | list[ExtensionAggregate]
    coverage: list[ExtensionCoverage] = Field(default_factory=list)
    completeness: Literal["complete", "partial", "unknown"] = "unknown"
    next_cursor: str | None


class ExtensionApprovalList(BaseModel):
    """Keyset-paginated account approvals."""

    items: list[ExtensionApprovalSummary]
    next_cursor: str | None


class ExtensionPolicyEntry(BaseModel):
    """One offline decision. Notes and user ids never leave with the file."""

    model_config = ConfigDict(extra="forbid")

    agent_kind: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    extension_kind: ExtensionKind
    extension_id: str = Field(pattern=IDENTIFIER_PATTERN)
    approval_state: ApprovalState
    version_constraint: str | None = Field(
        default=None, max_length=64, pattern=VERSION_CONSTRAINT_PATTERN
    )
    content_hashes: list[Annotated[str, Field(pattern=HASH_PATTERN)]] = Field(
        default_factory=list
    )
    #: Present only when the export is asked for it (``content_scope=true``):
    #: older CLIs reject unknown fields. ``exact`` with no hashes still guards
    #: content; null is a name approval from before Approve pinned content.
    content_scope: ContentScope | None = None


class ExtensionPolicyFile(BaseModel):
    """Account policy a device can evaluate without uploading inventory."""

    model_config = ConfigDict(populate_by_name=True)

    policy_schema: Literal["preloop.extension-policy.v1"] = Field(
        default="preloop.extension-policy.v1",
        alias="schema",
        serialization_alias="schema",
    )
    account_ref: str = Field(pattern=r"^[0-9a-f]{16}$")
    generated_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
    entries: list[ExtensionPolicyEntry]


class ExtensionStateCounts(BaseModel):
    """Present extension identities counted by their account decision."""

    approved: int
    unapproved: int
    unknown: int
    total: int
    #: Identities with at least one device in each Compliance tab, from the
    #: per-device effective state (content pins applied). One identity can be
    #: in two tabs when its devices differ. Absent on older servers.
    verdicts: dict[str, int] | None = None
    #: Present identities approved by name before Approve pinned content.
    legacy_any_version: int = 0


ExtensionVerdict = Literal["needs_decision", "not_allowed", "approved"]


class DeviceExtensionCounts(BaseModel):
    """One device's present extensions, including actionable decisions."""

    fingerprint: str
    total: int
    #: Actionable items only. An unruled first scan can still reveal a stale pin.
    needs_decision: int
    not_allowed: int
    #: Content changed since approval; also counted in ``needs_decision``.
    changed: int


class DeviceExtensionCountList(BaseModel):
    """Per-device extension counts for the account; devices without any omitted."""

    items: list[DeviceExtensionCounts]


class ExtensionDecisionEvent(BaseModel):
    """One recorded change to an account extension decision."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    agent_kind: str
    extension_kind: str
    extension_id: str
    action: Literal["state_changed", "pin_added", "pin_removed"]
    previous_state: str | None
    new_state: str | None
    content_hash: str | None
    content_scope: ContentScope | None = None
    note: str | None
    decided_by_user_id: UUID | None
    decided_by: str | None


class ExtensionDecisionList(BaseModel):
    """Recent decisions, newest first."""

    items: list[ExtensionDecisionEvent]


class ExtensionReportIdentity(ExtensionIdentity):
    """Read names from telemetry even when discovery cannot collect the id."""

    extension_id: str = Field(pattern=r"^[^\x00-\x1f\x7f\\]{1,128}$")


class ReviewedItem(ExtensionIdentity):
    """One explicit, immutable member of a reviewed selection."""

    decision: ExtensionApprovalUpdate


class ReviewedBulk(BaseModel):
    """Never infer selected identities or hashes from filters at write time."""

    model_config = ConfigDict(extra="forbid")
    decisions: list[ReviewedItem] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_items(self) -> "ReviewedBulk":
        """Legacy and reviewed writes cannot share a batch."""
        keys = {
            (item.agent_kind, item.extension_kind, item.extension_id)
            for item in self.decisions
        }
        requests = {i.decision.idempotency_key for i in self.decisions}
        if (
            len(keys) != len(self.decisions)
            or len(requests) != len(keys)
            or None in requests
        ):
            raise ValueError("Require one reviewed request per identity")
        return self


class ExtensionDirectoryQuery(BaseModel):
    """A stable discovery, installation, event or saved-decision cursor."""

    review_id: UUID | None = None
    view: Literal[
        "definitions",
        "decisions",
        "review",
        "installations",
        "history",
        "loads",
        "coverage",
    ] = "definitions"
    query: str = Field(default="", max_length=300)
    sort: str = Field(
        default="name", pattern="^-?(name|kind|devices|loaded|seen|decision)$"
    )
    agent_kind: str | None = Field(default=None, max_length=64)
    extension_kind: ExtensionKind | None = None
    extension_id: str | None = Field(default=None, max_length=128)
    scope: Literal["user", "project", "managed"] | None = None
    source_kind: SourceKind | None = None
    #: The two parts of ``waiting``: installed on a device, or known only from
    #: reported loads. Agents and Devices count the first part.
    state: (
        EffectiveState
        | Literal[
            "waiting", "waiting_on_devices", "waiting_reported", "legacy", "reported"
        ]
        | None
    ) = None
    capability: str | None = Field(default=None, max_length=64)
    person_id: UUID | None = None
    fingerprint: str | None = Field(default=None, max_length=128)
    content_hash: str | None = Field(default=None, pattern=HASH_PATTERN)
    agent_id: UUID | None = None
    attribution: Literal["direct", "device", "type"] | None = None
    group: Literal["kind"] | None = None
    freeze: bool = False
    count: bool = False
    cursor: str | None = Field(default=None, max_length=8192)
    limit: int = Field(default=50, ge=1, le=50)
