"""Definitions of REST API operations and the requests that manage them."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import unquote_plus, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from preloop.models.schemas.mcp_server import MCPServerResponse
from preloop.route_fields import RouteFields

#: ``mcp_server.transport`` of a REST API service.
REST_TRANSPORT = "rest-api"
REST_AUTH_TYPES = frozenset({"none", "bearer", "api_key", "basic"})
#: Methods that only read. Everything else is a write.
READ_METHODS = frozenset({"GET", "HEAD"})
MAX_OPERATIONS = 2000

Method = Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_ARGUMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_HEADER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
PLACEHOLDER = re.compile(r"\{([^{}/]+)\}")

#: Headers an argument may not set: they carry credentials, framing or identity.
_BLOCKED_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "authorization",
        "connection",
        "cookie",
        "expect",
        "forwarded",
        "host",
        "keep-alive",
        "origin",
        "referer",
        "set-cookie",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "user-agent",
        "via",
        # These turn a GET into another method on some servers, which would get
        # past the read-only switch.
        "x-http-method",
        "x-http-method-override",
        "x-method-override",
        # These replace the path that was reviewed.
        "x-original-url",
        "x-rewrite-url",
    }
)
_BLOCKED_HEADER_PREFIXES = (
    "content-",
    "mcp-",
    "proxy-",
    "sec-",
    "x-forwarded-",
    "x-preloop-",
)


#: A parameter that some frameworks take the HTTP method from.
METHOD_PARAMETER = "_method"
#: The first group ends any name (sessiontoken), the second only a whole word, because
#: other words end the same way (monkey).
_CREDENTIAL_PARAMETER = re.compile(
    r"(?:.*(?:token|secret|password|passwd|passphrase|pwd|jwt|signature|api_?key|"
    r"accesskey|secretkey|privatekey|credentials?)"
    r"|(?:.*[^a-z])?(?:key|sig|auth|authorization|bearer))(?:\[.*)?",
    re.IGNORECASE | re.DOTALL,
)
_CAMEL_CASE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def header_identity(name: str) -> str:
    """The name as a server may read it: many turn an underscore into a dash."""
    return name.lower().replace("_", "-")


def is_credential_parameter(name: str) -> bool:
    """Whether a query parameter of this name usually authenticates a request."""
    words = _CAMEL_CASE.sub("-", name[-512:])
    return _CREDENTIAL_PARAMETER.fullmatch(words) is not None


def check_document_address(url: str) -> str:
    """Refuse a credential in the address of a document.

    The address is shown to everyone who may view the service, and exported.

    Args:
        url: Address of an OpenAPI document.

    Returns:
        The address.

    Raises:
        ValueError: If it has a user name or a parameter that authenticates.
    """
    parts = urlsplit(url)
    # Some servers separate parameters with a semicolon. A fragment is not sent,
    # but it is shown.
    pairs = re.split("[&;]", f"{parts.query}&{parts.fragment}")
    if "@" in parts.netloc or any(
        is_credential_parameter(unquote_plus(pair.partition("=")[0]))
        for pair in pairs
        if "=" in pair
    ):
        raise ValueError(
            "The OpenAPI address holds a credential, and others can see it. "
            "Download the document and upload it instead."
        )
    return url


def is_blocked_header(name: str) -> bool:
    """Whether an operation argument may never set this header."""
    lowered = header_identity(name)
    return lowered in _BLOCKED_HEADERS or lowered.startswith(_BLOCKED_HEADER_PREFIXES)


def is_read(method: str) -> bool:
    """Whether the method only reads."""
    return method.upper() in READ_METHODS


class RestParameter(BaseModel):
    """One value an operation takes from the tool arguments."""

    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, serialize_by_alias=True
    )

    name: str = Field(min_length=1, max_length=256)
    location: Literal["path", "query", "header"] = Field(alias="in")
    arg: Optional[str] = Field(
        None, description="Tool argument name. Defaults to the parameter name."
    )
    required: bool = False
    description: Optional[str] = Field(None, max_length=4000)
    value_schema: Dict[str, Any] = Field(
        default_factory=lambda: {"type": "string"}, alias="schema"
    )
    style: Literal["form", "deepObject", "simple"] = "form"
    explode: bool = True

    @model_validator(mode="after")
    def _check(self) -> "RestParameter":
        if any(ord(char) < 32 for char in self.name):
            raise ValueError("Parameter names cannot contain control characters.")
        if self.location == "header" and (
            not _HEADER.fullmatch(self.name) or is_blocked_header(self.name)
        ):
            raise ValueError(f"The header {self.name!r} cannot be a tool argument.")
        if self.location == "query" and self.name.lower() == METHOD_PARAMETER:
            raise ValueError("The parameter _method cannot be a tool argument.")
        if self.location == "path":
            self.required = True
        if self.arg is not None and not _ARGUMENT.fullmatch(self.arg):
            raise ValueError(
                "Argument names use letters, digits and underscores, at most 64."
            )
        return self


class RestBody(BaseModel):
    """The request body of an operation, passed as the ``body`` argument."""

    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, serialize_by_alias=True
    )

    required: bool = False
    description: Optional[str] = Field(None, max_length=4000)
    content_type: Literal["application/json", "application/x-www-form-urlencoded"] = (
        "application/json"
    )
    value_schema: Dict[str, Any] = Field(
        default_factory=lambda: {"type": "object"}, alias="schema"
    )


class RestOperation(BaseModel):
    """A fixed method and path, and how tool arguments fill them."""

    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, serialize_by_alias=True
    )

    method: Method
    path: str = Field(max_length=1024)
    name: str = Field(description="Tool name agents see, before the server prefix.")
    description: Optional[str] = Field(None, max_length=8000)
    parameters: List[RestParameter] = Field(default_factory=list, max_length=200)
    body: Optional[RestBody] = None

    @field_validator("method", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        """Keep the path inside the service: no other host, query or traversal."""
        if (
            not value.startswith("/")
            or any(char in value for char in "?#\\%")
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
            or any(segment in {".", ".."} for segment in value.split("/"))
        ):
            raise ValueError(
                "Enter a path that starts with / and has no query, fragment, "
                "spaces, percent signs or dot segments."
            )
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not TOOL_NAME.fullmatch(value):
            raise ValueError(
                "Tool names start with a letter and use letters, digits, "
                "underscores and dashes, at most 64 characters."
            )
        return value

    @model_validator(mode="after")
    def _complete(self) -> "RestOperation":
        """Declare every placeholder and give each argument a unique name."""
        placeholders = list(dict.fromkeys(PLACEHOLDER.findall(self.path)))
        if "{" in PLACEHOLDER.sub("", self.path) or "}" in PLACEHOLDER.sub(
            "", self.path
        ):
            raise ValueError("Path placeholders look like {id}.")
        declared = {p.name for p in self.parameters if p.location == "path"}
        if declared - set(placeholders):
            raise ValueError("A path parameter is not part of the path.")
        self.parameters = [
            *(
                RestParameter.model_validate(
                    {"name": name, "in": "path", "required": True}
                )
                for name in placeholders
                if name not in declared
            ),
            *self.parameters,
        ]
        identities = [(p.location, p.name.lower()) for p in self.parameters]
        if len(set(identities)) != len(identities):
            raise ValueError("A parameter is declared twice.")
        if self.body is not None and is_read(self.method):
            raise ValueError("GET and HEAD operations cannot send a body.")
        taken = {p.arg for p in self.parameters if p.arg}
        if len(taken) != sum(1 for p in self.parameters if p.arg):
            raise ValueError("Two parameters use the same argument name.")
        # Preloop adds its own ``justification`` argument to governed tools.
        reserved = {"justification", "ctx"} | ({"body"} if self.body else set())
        if taken & reserved:
            raise ValueError(
                "The argument names body, ctx and justification are reserved."
            )
        for parameter in self.parameters:
            if parameter.arg is None:
                parameter.arg = argument_name(
                    parameter.name, parameter.location, taken | reserved
                )
                taken.add(parameter.arg)
        return self

    @property
    def key(self) -> str:
        """``METHOD /path``, the identity an administrator selects by."""
        return operation_key(self.method, self.path)

    def stored(self) -> Dict[str, Any]:
        """The JSON form kept in the database and in policy files."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def operation_key(method: str, path: str) -> str:
    """``METHOD /path``, the identity an administrator selects by."""
    return f"{method.upper()} {path}"


def argument_name(name: str, location: str, taken: set[str]) -> str:
    """A tool argument name for an API parameter such as ``page[size]``.

    Args:
        name: Parameter name in the API.
        location: Where the parameter goes, used to separate equal names.
        taken: Argument names already in use.

    Returns:
        An unused identifier that is not a Python keyword.
    """
    import keyword

    base = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_")[:48] or location
    if base[0].isdigit() or keyword.iskeyword(base):
        base = f"{location}_{base}"
    candidate, count = base, 2
    if candidate in taken:
        candidate = base = f"{base}_{location}"
    while candidate in taken:
        candidate = f"{base}_{count}"
        count += 1
    return candidate


class RestApiDefinition(BaseModel):
    """``rest_api`` section of a server in policy YAML."""

    model_config = ConfigDict(extra="forbid")

    read_only: bool = Field(
        True, description="Refuse every method except GET and HEAD at call time."
    )
    spec_url: Optional[str] = Field(
        None, max_length=2048, description="OpenAPI address used by a later refresh."
    )
    operations: List[RestOperation] = Field(
        default_factory=list,
        max_length=MAX_OPERATIONS,
        description="The published operations. Others stay unpublished.",
    )

    @field_validator("spec_url")
    @classmethod
    def _address(cls, value: Optional[str]) -> Optional[str]:
        return check_document_address(value) if value else value

    @model_validator(mode="after")
    def _unique(self) -> "RestApiDefinition":
        unique_operations(self.operations)
        return self


def unique_operations(operations: List[RestOperation]) -> None:
    """Refuse two definitions of one route or one tool name.

    Raises:
        ValueError: If a route or a name is used twice.
    """
    for values, what in (
        ([o.key for o in operations], "operation"),
        ([o.name for o in operations], "tool name"),
    ):
        repeated = [value for value, count in Counter(values).items() if count > 1]
        if repeated:
            raise ValueError(f"Duplicate {what}: {repeated[0]}")


class RestSource(BaseModel):
    """Where the operations come from: an address or an uploaded document."""

    model_config = ConfigDict(extra="forbid")

    spec_url: Optional[str] = Field(None, max_length=2048)
    content: Optional[str] = Field(
        None, description="OpenAPI 3.x document as JSON or YAML text."
    )

    @model_validator(mode="after")
    def _one(self) -> "RestSource":
        if self.spec_url and self.content:
            raise ValueError("Send an address or a document, not both.")
        return self


class RestPreviewRequest(RestSource):
    """Read a document without saving anything."""

    @model_validator(mode="after")
    def _some(self) -> "RestPreviewRequest":
        if not self.spec_url and not self.content:
            raise ValueError("Send an OpenAPI address or document.")
        return self


class RestAuthSuggestion(BaseModel):
    """How the document says requests authenticate."""

    auth_type: Literal["none", "bearer", "api_key", "basic"] = "none"
    key_name: Optional[str] = None
    key_in: Optional[Literal["header", "query"]] = None


class RestOperationRead(BaseModel):
    """An operation as an administrator reviews it."""

    key: str
    method: str
    path: str
    tool_name: str
    description: Optional[str] = None
    read_only: bool
    selected: bool = False
    origin: Literal["spec", "manual"] = "spec"
    state: Literal["current", "new", "changed", "removed"] = "new"
    changes: List[str] = Field(default_factory=list)
    unsupported: Optional[str] = None
    arguments: List[str] = Field(default_factory=list)


class RestPreview(BaseModel):
    """What an OpenAPI document offers, before anything is saved."""

    title: Optional[str] = None
    version: Optional[str] = None
    digest: str
    base_urls: List[str]
    auth: RestAuthSuggestion
    operations: List[RestOperationRead]


class RestApiCreate(RestSource, RouteFields):
    """Create a REST API service and publish the selected operations."""

    name: str = Field(min_length=1, max_length=255)
    only_me: bool = False
    base_url: str = Field(max_length=1024)
    tool_prefix: Optional[str] = None
    connection_mode: Literal["shared", "per_member"] = "shared"
    auth_type: Literal["none", "bearer", "api_key", "basic"] = "none"
    auth_config: Optional[Dict[str, Any]] = Field(
        None,
        json_schema_extra={"writeOnly": True},
        description=(
            "bearer: token. api_key: api_key, key_name, key_in (header or "
            "query). basic: username, password."
        ),
    )
    read_only: bool = Field(
        True, description="Refuse every method except GET and HEAD at call time."
    )
    spec_digest: Optional[str] = Field(
        None, description="Digest from the preview, required with a document."
    )
    operations: List[str] = Field(
        default_factory=list,
        max_length=MAX_OPERATIONS,
        description="Operations to publish, as 'GET /v1/profiles'.",
    )
    manual_operations: List[RestOperation] = Field(
        default_factory=list, max_length=MAX_OPERATIONS
    )

    @field_validator("tool_prefix")
    @classmethod
    def _prefix(cls, value: Optional[str]) -> Optional[str]:
        from preloop.services.mcp_tool_collisions import validate_tool_prefix

        return validate_tool_prefix(value)

    @field_validator("manual_operations")
    @classmethod
    def _unique(cls, value: List[RestOperation]) -> List[RestOperation]:
        unique_operations(value)
        return value


class RestApiReview(BaseModel):
    """Publish exactly these operations."""

    model_config = ConfigDict(extra="forbid")

    revision: str = Field(description="Revision of the operations that were reviewed.")
    operations: List[str] = Field(max_length=MAX_OPERATIONS)
    read_only: Optional[bool] = None
    manual_operations: Optional[List[RestOperation]] = Field(
        None, description="Replaces all manual definitions. Omit to keep them."
    )

    @field_validator("manual_operations")
    @classmethod
    def _unique(
        cls, value: Optional[List[RestOperation]]
    ) -> Optional[List[RestOperation]]:
        if value is not None:
            unique_operations(value)
        return value


class RestApiRead(BaseModel):
    """A REST API service with every known operation."""

    server_id: UUID
    base_url: str
    read_only: bool
    spec_source: Literal["url", "upload", "manual"]
    spec_url: Optional[str] = None
    spec_title: Optional[str] = None
    spec_version: Optional[str] = None
    refreshed_at: Optional[datetime] = None
    revision: str
    pending_review: int = Field(
        description="New, changed and removed operations that wait for a review."
    )
    base_urls: Optional[List[str]] = Field(
        None,
        description=(
            "Base URLs the document names. Null without a document, and until a "
            "refresh when they were not read yet."
        ),
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Set when the document does not name the host of base_url.",
    )
    operations: List[RestOperationRead]
    manual_operations: List[RestOperation] = Field(default_factory=list)


class RestApiCreated(BaseModel):
    """The saved server and its operations."""

    server: MCPServerResponse
    rest_api: RestApiRead
