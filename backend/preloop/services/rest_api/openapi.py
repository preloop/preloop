"""Read an OpenAPI 3.x document into operation definitions.

The document is untrusted input. Only local references are followed, and the
number of expanded schema nodes is bounded, so a small document cannot expand
into a large one.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import islice
from typing import Any
from urllib.parse import unquote, urljoin

import yaml
from pydantic import ValidationError

from preloop.models.schemas.rest_api import (
    MAX_OPERATIONS,
    METHOD_PARAMETER,
    RestAuthSuggestion,
    RestBody,
    RestOperation,
    RestParameter,
    is_blocked_header,
    is_read,
)
from preloop.services.rest_api.errors import RestApiError

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
#: Schema nodes one operation may expand to. Larger bodies become plain objects.
MAX_SCHEMA_NODES = 3000
MAX_SCHEMA_DEPTH = 24
#: Schema nodes the whole document may expand to before schemas are simplified.
MAX_DOCUMENT_NODES = 400_000

#: Nesting of the document. Deeper text could exhaust the stack of a C reader.
MAX_NESTING = 100
#: Size of the document with every YAML alias written out: characters and nodes.
MAX_WRITTEN_OUT = 4 * MAX_DOCUMENT_BYTES
#: Pairs that YAML merge keys may copy.
MAX_MERGED = 200_000
MAX_REFERENCE_CHARS = 1024
MAX_NUMBER_BITS = 1024
#: Entries read from one list or mapping that every operation can share.
MAX_SHARED = 500
MAX_ADDRESS_CHARS = 1024

_METHODS = ("get", "head", "post", "put", "patch", "delete", "options")
_BODY_TYPES = ("application/json", "application/x-www-form-urlencoded")
#: JSON Schema keywords kept in tool schemas. Everything else is documentation.
_KEYWORDS = frozenset(
    {
        "additionalProperties",
        "allOf",
        "anyOf",
        "const",
        "default",
        "description",
        "enum",
        "exclusiveMaximum",
        "exclusiveMinimum",
        "format",
        "items",
        "maxItems",
        "maxLength",
        "maximum",
        "minItems",
        "minLength",
        "minimum",
        "multipleOf",
        "not",
        "oneOf",
        "pattern",
        "properties",
        "required",
        "title",
        "type",
        "uniqueItems",
    }
)


_SafeLoader: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _Loader(_SafeLoader):  # type: ignore[misc]
    """Safe YAML that keeps dates as text, as JSON would, with bounded work."""

    merged = 0

    def flatten_mapping(self, node: Any) -> None:
        """Copy merged mappings, counting the pairs before they are copied."""
        for key, value in node.value:
            if key.tag != "tag:yaml.org,2002:merge":
                continue
            sources = value.value if isinstance(value, yaml.SequenceNode) else [value]
            for source in sources:
                self.merged += 1
                if isinstance(source, yaml.MappingNode):
                    self.flatten_mapping(source)
                    self.merged += len(source.value)
                if self.merged > MAX_MERGED:
                    raise yaml.YAMLError("Too many merged keys.")
        super().flatten_mapping(node)

    def construct_number(self, node: Any) -> Any:
        """Read a number of ordinary length. Base 60 is text, as in YAML 1.2."""
        if ":" in node.value or len(node.value) > 100:
            return node.value
        if node.tag == "tag:yaml.org,2002:int":
            return self.construct_yaml_int(node)
        return self.construct_yaml_float(node)


_Loader.yaml_implicit_resolvers = {
    key: [item for item in values if item[0] != "tag:yaml.org,2002:timestamp"]
    for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
for _tag in ("int", "float"):
    _Loader.add_constructor(f"tag:yaml.org,2002:{_tag}", _Loader.construct_number)


@dataclass
class ParsedOperation:
    """One operation of the document."""

    operation: RestOperation
    unsupported: str | None = None


@dataclass
class ParsedDocument:
    """What Preloop uses from an OpenAPI document."""

    title: str | None
    version: str | None
    digest: str
    base_urls: list[str]
    auth: RestAuthSuggestion
    operations: list[ParsedOperation] = field(default_factory=list)


class _Reader:
    """A document and how much of it may still be expanded."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.total = MAX_DOCUMENT_NODES
        self.left = 0

    def start(self) -> None:
        """Begin one schema with its own share of the document budget."""
        self.left = min(MAX_SCHEMA_NODES, self.total)

    def spend(self, nodes: int = 1) -> None:
        """Count expanded nodes and stop a schema that grows too large."""
        self.left -= nodes
        self.total -= nodes
        if self.left < 0:
            raise _TooLargeError


class _TooLargeError(Exception):
    """A schema expands beyond the node budget."""


class _ExternalReferenceError(Exception):
    """A reference leaves the document."""


def parse_document(content: str, *, source_url: str | None = None) -> ParsedDocument:
    """Read a JSON or YAML OpenAPI 3.x document.

    Args:
        content: The document text.
        source_url: Where it came from, to resolve a relative server address.

    Returns:
        The operations in document order.

    Raises:
        RestApiError: If the text is not a usable OpenAPI 3.x document.
    """
    if len(content.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise RestApiError("The OpenAPI document is larger than 5 MB.")
    document = _load(content)
    version = document.get("openapi")
    if not isinstance(version, (str, int, float)) or not str(version).startswith("3"):
        raise RestApiError(
            "This is a Swagger 2.0 document. Convert it to OpenAPI 3 first."
            if "swagger" in document
            else "This is not an OpenAPI 3 document."
        )
    info = _mapping(document.get("info"))
    schemes = _security_schemes(document)
    parsed = ParsedDocument(
        title=_text(info.get("title"), 255),
        version=_text(info.get("version"), 128),
        digest=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        base_urls=_base_urls(document, source_url),
        auth=_suggested_auth(document, schemes),
    )
    reader = _Reader(document)
    names: set[str] = set()
    for path, method, item, raw in _routes(document):
        if len(parsed.operations) >= MAX_OPERATIONS:
            raise RestApiError(
                f"The document has more than {MAX_OPERATIONS} operations. "
                "Upload a smaller document with the operations you need."
            )
        operation = _operation(reader, path, method, item, raw, names, schemes)
        if operation is not None:
            names.add(operation.operation.name)
            parsed.operations.append(operation)
    if not parsed.operations:
        raise RestApiError("The document has no operations.")
    return parsed


def _load(content: str) -> dict[str, Any]:
    text = content.lstrip("\ufeff")
    try:
        document = (
            json.loads(text) if text.lstrip().startswith("{") else _load_yaml(text)
        )
    except (ValueError, yaml.YAMLError, RecursionError):
        raise RestApiError("The document is not valid JSON or YAML.") from None
    try:
        _written_out(document, {}, 0)
    except RestApiError:
        raise
    except ValueError:
        raise RestApiError(
            "The document is nested too deeply or repeats too much of itself."
        ) from None
    if not isinstance(document, dict):
        raise RestApiError("This is not an OpenAPI 3 document.")
    return document


def _load_yaml(text: str) -> Any:
    """Load YAML after its nesting was checked without recursion."""
    depth = 0
    for event in yaml.parse(text, Loader=_Loader):
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
            if depth > MAX_NESTING:
                raise yaml.YAMLError("Nested too deeply.")
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
    return yaml.load(text, Loader=_Loader)  # noqa: S506 - SafeLoader subclass


def _written_out(
    value: Any, known: dict[int, tuple[int, int]], depth: int
) -> tuple[int, int]:
    """Size and height of a value when each alias is written out in full.

    Args:
        value: Part of the document, which stays alive while this runs.
        known: Results by object identity, so shared parts are read once.
        depth: How deep the part is. A cycle never ends, so it is refused too.

    Returns:
        Number of characters and nodes, and levels of nesting.

    Raises:
        RestApiError: If a value has no JSON form, such as binary data.
        ValueError: If the document is nested too deeply or written out too large.
    """
    if isinstance(value, str):
        return len(value) + 1, 0
    if value is None or isinstance(value, (bool, float)):
        return 1, 0
    if isinstance(value, int) and value.bit_length() <= MAX_NUMBER_BITS:
        return 1, 0
    if not isinstance(value, (dict, list)):
        raise RestApiError("The document has values that JSON cannot hold.")
    # A shared part can be used again at a deeper place.
    size, height = known.get(id(value), (0, 1))
    if depth + height > MAX_NESTING:
        raise ValueError("Nested too deeply.")
    if size:
        return size, height
    size = 1
    items = [*value, *value.values()] if isinstance(value, dict) else value
    for item in items:
        inner, levels = _written_out(item, known, depth + 1)
        size += inner
        height = max(height, levels + 1)
    if size > MAX_WRITTEN_OUT:
        raise ValueError("Too large.")
    known[id(value)] = size, height
    return size, height


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any, limit: int) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    # Cut first, so that one long text shared by many operations stays cheap.
    return str(value)[: limit + 1000].strip()[:limit] or None


def _follow(document: dict[str, Any], reference: Any) -> Any:
    """Resolve one local JSON pointer."""
    if (
        not isinstance(reference, str)
        or not reference.startswith("#/")
        or len(reference) > MAX_REFERENCE_CHARS
    ):
        raise _ExternalReferenceError
    node: Any = document
    for part in reference[2:].split("/"):
        key = unquote(part).replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or key not in node:
            raise _ExternalReferenceError
        node = node[key]
    return node


def _resolved(document: dict[str, Any], value: Any) -> dict[str, Any]:
    """Follow a chain of references to an object that is not a schema."""
    for _ in range(10):
        if not isinstance(value, dict):
            return {}
        if "$ref" not in value:
            return value
        value = _follow(document, value["$ref"])
    raise _ExternalReferenceError


def _routes(
    document: dict[str, Any],
) -> Iterator[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    for path, item in _mapping(document.get("paths")).items():
        if not isinstance(path, str):
            continue
        try:
            item = _resolved(document, item)
        except _ExternalReferenceError:
            continue
        for method in _METHODS:
            if isinstance(item.get(method), dict):
                yield path, method.upper(), item, item[method]


def _security_schemes(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    schemes = _mapping(_mapping(document.get("components")).get("securitySchemes"))
    found = {}
    for name, value in islice(schemes.items(), MAX_SHARED):
        try:
            found[str(name)] = _resolved(document, value)
        except _ExternalReferenceError:
            continue
    return found


def _suggested_auth(
    document: dict[str, Any], schemes: dict[str, dict[str, Any]]
) -> RestAuthSuggestion:
    """Use the scheme the document requires, or the first one it defines."""
    required = document.get("security")
    names = [
        str(name)
        for entry in (required if isinstance(required, list) else [])
        for name in _mapping(entry)
    ]
    for name in [*names, *schemes]:
        scheme = schemes.get(name)
        if not scheme:
            continue
        kind = str(scheme.get("type", "")).lower()
        http = str(scheme.get("scheme", "")).lower()
        if kind == "http" and http == "basic":
            return RestAuthSuggestion(auth_type="basic")
        if kind in {"oauth2", "openidconnect"} or (kind == "http" and http == "bearer"):
            return RestAuthSuggestion(auth_type="bearer")
        if kind == "apikey" and scheme.get("in") in {"header", "query"}:
            key = _text(scheme.get("name"), 128)
            if key and key.lower() == "authorization":
                return RestAuthSuggestion(auth_type="bearer")
            return RestAuthSuggestion(
                auth_type="api_key", key_name=key, key_in=scheme["in"]
            )
    return RestAuthSuggestion()


def _base_urls(document: dict[str, Any], source_url: str | None) -> list[str]:
    urls: list[str] = []
    servers = document.get("servers")
    for server in servers if isinstance(servers, list) else []:
        server = _mapping(server)
        url = _text(server.get("url"), 1024)
        if not url:
            continue
        for name, variable in _mapping(server.get("variables")).items():
            # Defaults can name other variables, so stop when the address grows.
            default = _text(_mapping(variable).get("default"), 255) or ""
            url = url.replace("{" + str(name) + "}", default)
            if len(url) > MAX_ADDRESS_CHARS:
                break
        if len(url) > MAX_ADDRESS_CHARS:
            continue
        if source_url:
            url = urljoin(source_url, url)
        if re.match(r"https?://", url) and "{" not in url and url not in urls:
            urls.append(url.rstrip("/"))
        if len(urls) == 20:
            break
    if not urls and source_url:
        urls.append(urljoin(source_url, "/").rstrip("/"))
    return urls


def _operation(
    reader: _Reader,
    path: str,
    method: str,
    item: dict[str, Any],
    raw: dict[str, Any],
    names: set[str],
    schemes: dict[str, dict[str, Any]],
) -> ParsedOperation | None:
    """Build one definition, or explain why Preloop cannot call it."""
    name = _tool_name(raw.get("operationId"), method, path, names)
    summary = _text(raw.get("summary"), 500)
    details = _text(raw.get("description"), 3000)
    description = "\n\n".join(
        dict.fromkeys(part for part in (summary, details) if part)
    )
    unsupported = None
    parameters: list[RestParameter] = []
    body = None
    if raw.get("servers") or item.get("servers"):
        unsupported = "Uses its own server address"
    try:
        parameters, problem = _parameters(reader, item, raw, schemes)
        unsupported = unsupported or problem
        body, problem = _body(reader, raw, method)
        unsupported = unsupported or problem
    except _ExternalReferenceError:
        unsupported = "Refers to another document"
        parameters, body = [], None
    except ValidationError:
        unsupported = unsupported or "Uses parameters Preloop cannot send"
        parameters, body = [], None
    try:
        operation = RestOperation(
            method=method,  # type: ignore[arg-type]
            path=path,
            name=name,
            description=description or None,
            parameters=parameters,
            body=body,
        )
    except ValidationError:
        try:
            operation = RestOperation(
                method=method,  # type: ignore[arg-type]
                path=path,
                name=name,
                description=description or None,
            )
        except ValidationError:
            # Without a valid path there is nothing to show or to call.
            return None
        unsupported = unsupported or "Uses parameters Preloop cannot send"
    return ParsedOperation(operation, unsupported)


def _tool_name(operation_id: Any, method: str, path: str, taken: set[str]) -> str:
    source = operation_id if isinstance(operation_id, str) and operation_id else ""
    if not source:
        source = f"{method.lower()}_{path}"
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", source[:1024])
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    name = re.sub(r"_+", "_", name).strip("_-")
    if not name or not name[0].isalpha():
        name = f"op_{name}".rstrip("_")
    name = name[:64].rstrip("_-")
    candidate, count = name, 2
    while candidate in taken:
        suffix = f"_{count}"
        candidate = name[: 64 - len(suffix)] + suffix
        count += 1
    return candidate


def _parameters(
    reader: _Reader,
    item: dict[str, Any],
    raw: dict[str, Any],
    schemes: dict[str, dict[str, Any]],
) -> tuple[list[RestParameter], str | None]:
    """Merge path and operation parameters, leaving out what Preloop sets."""
    credentials = {
        (scheme.get("in"), str(scheme.get("name", "")).lower())
        for scheme in schemes.values()
        if str(scheme.get("type", "")).lower() == "apikey"
    }
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (item.get("parameters"), raw.get("parameters")):
        entries = source if isinstance(source, list) else []
        if len(entries) > MAX_SHARED:
            return [], "Uses parameters Preloop cannot send"
        for value in entries:
            value = _resolved(reader.document, value)
            key = (str(value.get("in")), str(value.get("name")))
            merged[key] = value
    parameters: list[RestParameter] = []
    problem = None
    for (location, name), value in merged.items():
        required = value.get("required") is True
        skipped = (
            location not in {"path", "query", "header"}
            or (location, name.lower()) in credentials
            or (location == "header" and is_blocked_header(name))
            or (location == "query" and name.lower() == METHOD_PARAMETER)
        )
        content = _mapping(value.get("content"))
        if skipped or content:
            if required and (location, name.lower()) not in credentials:
                sets_itself = location == "header" and name.lower() in {
                    "accept",
                    "authorization",
                    "content-type",
                    "user-agent",
                }
                if not sets_itself:
                    problem = f"Requires the {location} parameter {name[:80]}"
            continue
        style = value.get("style") or ("form" if location == "query" else "simple")
        if style not in {"form", "deepObject", "simple"}:
            if required or location == "path":
                problem = f"Uses the {style} parameter style"
            continue
        explode = value.get("explode")
        parameters.append(
            RestParameter.model_validate(
                {
                    "name": name,
                    "in": location,
                    "required": required or location == "path",
                    "description": _text(value.get("description"), 1000),
                    "schema": _schema(reader, value.get("schema")),
                    "style": style,
                    "explode": explode
                    if isinstance(explode, bool)
                    else style != "simple",
                }
            )
        )
    return parameters, problem


def _body(
    reader: _Reader, raw: dict[str, Any], method: str
) -> tuple[RestBody | None, str | None]:
    if raw.get("requestBody") is None or is_read(method):
        return None, None
    body = _resolved(reader.document, raw["requestBody"])
    required = body.get("required") is True
    content = _mapping(body.get("content"))
    for name, media in islice(content.items(), MAX_SHARED):
        kind = str(name).split(";", 1)[0].strip().lower()
        if kind in _BODY_TYPES:
            return (
                RestBody.model_validate(
                    {
                        "required": required,
                        "description": _text(body.get("description"), 1000),
                        "content_type": kind,
                        "schema": _schema(
                            reader, _mapping(media).get("schema"), request=True
                        )
                        or {"type": "object"},
                    }
                ),
                None,
            )
    if not content:
        return None, None
    kinds = ", ".join(str(name)[:60] for name in islice(content, 3))
    return None, f"Sends {kinds}"


def _schema(reader: _Reader, schema: Any, *, request: bool = False) -> dict[str, Any]:
    """Inline a schema, falling back to its bare type when it is too large."""
    reader.start()
    try:
        expanded = _expand(reader, schema, (), request)
    except _TooLargeError:
        kind = _mapping(schema).get("type")
        return {"type": kind if isinstance(kind, str) else "object"}
    return expanded if isinstance(expanded, dict) else {}


def _plain(reader: _Reader, value: Any, depth: int = 0) -> Any:
    """Copy an example value as JSON, counting every node it holds."""
    reader.spend(1 + len(value) // 100 if isinstance(value, (str, dict)) else 1)
    if depth > MAX_SCHEMA_DEPTH:
        raise _TooLargeError
    if isinstance(value, dict):
        return {str(k): _plain(reader, v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(reader, item, depth + 1) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _expand(reader: _Reader, schema: Any, seen: tuple[str, ...], request: bool) -> Any:
    """Copy a schema with references inlined; a cycle becomes ``{}``."""
    reader.spend(1 + len(schema) // 100 if isinstance(schema, dict) else 1)
    if len(seen) > MAX_SCHEMA_DEPTH:
        raise _TooLargeError
    if isinstance(schema, bool):
        return schema
    if not isinstance(schema, dict):
        return {}
    if "$ref" in schema:
        reference = schema["$ref"]
        if reference in seen:
            return {}
        target = _follow(reader.document, reference)
        return _expand(reader, target, (*seen, reference), request)

    def child(value: Any) -> Any:
        return _expand(reader, value, (*seen, ""), request)

    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key not in _KEYWORDS:
            continue
        if key == "properties":
            reader.spend(sum(map(len, map(str, _mapping(value)))) // 100)
            result[key] = {
                str(name): child(item)
                for name, item in _mapping(value).items()
                if not (request and _mapping(item).get("readOnly") is True)
            }
        elif key in {"items", "not"} or (
            key == "additionalProperties" and isinstance(value, dict)
        ):
            result[key] = child(value)
        elif key in {"allOf", "anyOf", "oneOf"}:
            options = value if isinstance(value, list) else []
            result[key] = [child(item) for item in options]
        elif key in {"description", "title"}:
            text = _text(value, 1000)
            if text:
                reader.spend(len(text) // 100)
                result[key] = text
        else:
            result[key] = _plain(reader, value)
    if request and isinstance(result.get("required"), list):
        known = result.get("properties", {})
        result["required"] = [
            name
            for name in result["required"]
            if name in known or "properties" not in result
        ]
    # OpenAPI 3.0 forms that JSON Schema 2020-12 writes differently.
    if schema.get("nullable") is True and isinstance(result.get("type"), str):
        result["type"] = [result["type"], "null"]
    for bound, exclusive in (
        ("minimum", "exclusiveMinimum"),
        ("maximum", "exclusiveMaximum"),
    ):
        flag = result.get(exclusive)
        if isinstance(flag, bool):
            result.pop(exclusive)
            if flag and bound in result:
                result[exclusive] = result.pop(bound)
    return result
