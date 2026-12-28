"""Turn a reviewed definition and tool arguments into one HTTP request."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, quote_plus, unquote, urlencode

from preloop.models.schemas.rest_api import (
    METHOD_PARAMETER,
    PLACEHOLDER,
    RestOperation,
    RestParameter,
    is_credential_parameter,
)
from preloop.services.rest_api.errors import RestApiRefusedError

MAX_REQUEST_BYTES = 1024 * 1024
MAX_URL_LENGTH = 8192


@dataclass
class PreparedRequest:
    """A request without its credential."""

    method: str
    path: str
    query: list[tuple[str, str]] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes | None = None


@dataclass(frozen=True)
class Credential:
    """How a request authenticates. ``secrets`` are masked in answers."""

    headers: dict[str, str] = field(default_factory=dict, repr=False)
    query: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    secrets: tuple[str, ...] = field(default=(), repr=False)


def input_schema(operation: RestOperation) -> dict[str, Any]:
    """The tool's JSON schema: one property per parameter, plus ``body``."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for parameter in operation.parameters:
        name = parameter.arg or parameter.name
        schema = dict(parameter.value_schema)
        if parameter.description:
            schema["description"] = parameter.description
        properties[name] = schema
        if parameter.required:
            required.append(name)
    if operation.body is not None:
        schema = dict(operation.body.value_schema)
        if operation.body.description:
            schema["description"] = operation.body.description
        properties["body"] = schema
        if operation.body.required:
            required.append("body")
    result: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        result["required"] = required
    return result


def _scalar(name: str, value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    raise RestApiRefusedError(f"The argument {name} must be text, a number or a flag.")


def _path_value(name: str, value: Any) -> str:
    """Encode one value so that it stays one path segment."""
    text = (
        ",".join(_scalar(name, item) for item in value)
        if isinstance(value, list)
        else _scalar(name, value)
    )
    decoded = text
    for _ in range(3):
        decoded = unquote(decoded)
    if (
        not text
        or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
        or any(part in {".", ".."} for part in decoded.replace("\\", "/").split("/"))
    ):
        raise RestApiRefusedError(f"The argument {name} is not a valid path value.")
    return quote(text, safe="")


def _check_exploded(
    parameter: RestParameter, value: dict[str, Any], names: set[str]
) -> None:
    """Refuse keys that would become query parameters nobody reviewed.

    Raises:
        RestApiRefusedError: If a key is not part of the reviewed schema, names
            another parameter, or usually carries a credential or the method.
    """
    schema = parameter.value_schema
    properties = schema.get("properties")
    declared = properties if isinstance(properties, dict) else {}
    # Without a statement, declared properties are taken as the complete list.
    extra = schema.get("additionalProperties", not declared)
    closed = extra is False
    for key in map(str, value):
        if key in declared and key.lower() not in names | {METHOD_PARAMETER}:
            continue
        if (
            closed
            or key.lower() in names | {METHOD_PARAMETER}
            or is_credential_parameter(key)
        ):
            raise RestApiRefusedError(
                f"The argument {parameter.arg or parameter.name} cannot set {key[:80]}."
            )


def _query_values(parameter: RestParameter, value: Any) -> list[tuple[str, str]]:
    name, arg = parameter.name, parameter.arg or parameter.name
    if isinstance(value, list):
        items = [_scalar(arg, item) for item in value]
        if parameter.explode:
            return [(name, item) for item in items]
        return [(name, ",".join(items))] if items else []
    if isinstance(value, dict):
        pairs = [(str(key), _scalar(arg, item)) for key, item in value.items()]
        if parameter.style == "deepObject":
            return [(f"{name}[{key}]", item) for key, item in pairs]
        if parameter.explode:
            return pairs
        return [(name, ",".join(part for pair in pairs for part in pair))]
    return [(name, _scalar(arg, value))]


def prepare(operation: RestOperation, arguments: dict[str, Any]) -> PreparedRequest:
    """Fill a definition with arguments.

    Args:
        operation: The reviewed definition.
        arguments: Tool arguments. Unknown names are refused.

    Returns:
        The request, still without a credential.

    Raises:
        RestApiRefusedError: If an argument is missing, unknown or unsafe.
    """
    known = {p.arg or p.name for p in operation.parameters}
    if operation.body is not None:
        known.add("body")
    unknown = sorted(set(arguments) - known)
    if unknown:
        raise RestApiRefusedError(f"Unknown argument: {unknown[0][:80]}")
    path_values: dict[str, str] = {}
    query_names = {
        p.name.lower() for p in operation.parameters if p.location == "query"
    }
    request = PreparedRequest(method=operation.method, path=operation.path)
    for parameter in operation.parameters:
        arg = parameter.arg or parameter.name
        value = arguments.get(arg)
        if value is None:
            if parameter.required:
                raise RestApiRefusedError(f"The argument {arg} is required.")
            continue
        if parameter.location == "path":
            path_values[parameter.name] = _path_value(arg, value)
        elif parameter.location == "query":
            if (
                isinstance(value, dict)
                and parameter.explode
                and parameter.style != "deepObject"
            ):
                _check_exploded(parameter, value, query_names - {parameter.name})
            request.query.extend(_query_values(parameter, value))
        else:
            text = (
                ",".join(_scalar(arg, item) for item in value)
                if isinstance(value, list)
                else _scalar(arg, value)
            )
            if not text.isascii() or not text.isprintable():
                raise RestApiRefusedError(
                    f"The argument {arg} is not a valid header value."
                )
            request.headers[parameter.name] = text.strip()
    # The split alternates literal text, which may hold characters a URL encodes,
    # with placeholder names.
    request.path = "".join(
        path_values[part] if index % 2 else quote(part, safe="/:@!$&'()*+,;=~-._")
        for index, part in enumerate(PLACEHOLDER.split(operation.path))
    )
    # Values that are harmless alone can still form a dot segment together.
    if any(unquote(part) in {".", ".."} for part in request.path.split("/")):
        raise RestApiRefusedError("The arguments form an invalid path.")
    if operation.body is not None:
        body = arguments.get("body")
        if body is None and operation.body.required:
            raise RestApiRefusedError("The argument body is required.")
        if body is not None:
            # Refused even when the document declares it: the method is fixed.
            if isinstance(body, dict) and any(
                str(key).lower() == METHOD_PARAMETER for key in body
            ):
                raise RestApiRefusedError("The argument body cannot set _method.")
            request.content = _encode_body(operation.body.content_type, body)
            request.headers["Content-Type"] = operation.body.content_type
    return request


def _encode_body(content_type: str, body: Any) -> bytes:
    if content_type == "application/json":
        try:
            content = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        except (TypeError, ValueError):
            raise RestApiRefusedError("The argument body is not valid JSON.") from None
    else:
        if not isinstance(body, dict):
            raise RestApiRefusedError("The argument body must be an object.")
        pairs = [pair for key, item in body.items() for pair in _form(str(key), item)]
        content = urlencode(pairs).encode()
    if len(content) > MAX_REQUEST_BYTES:
        raise RestApiRefusedError("The argument body is larger than 1 MB.")
    return content


def _form(name: str, value: Any) -> list[tuple[str, str]]:
    """Flatten a form value with the common ``name[key]`` notation."""
    if value is None:
        return []
    if isinstance(value, dict):
        return [
            pair
            for key, item in value.items()
            for pair in _form(f"{name}[{key}]", item)
        ]
    if isinstance(value, list):
        return [pair for item in value for pair in _form(f"{name}[]", item)]
    return [(name, _scalar(name, value))]


def credential(auth_type: str, config: dict[str, Any] | None) -> Credential:
    """Read the credential of the selected connection.

    Args:
        auth_type: ``none``, ``bearer``, ``api_key`` or ``basic``.
        config: Decrypted authentication settings of that connection.

    Returns:
        Headers or query values that authenticate a request.

    Raises:
        RestApiRefusedError: If the connection has no usable credential.
    """
    config = config or {}
    if auth_type == "none":
        return Credential()
    if auth_type == "basic":
        # A member connection stores one "user:password" value.
        pair = config.get("basic_credentials")
        if not pair and config.get("username"):
            pair = f"{config['username']}:{config.get('password') or ''}"
        if isinstance(pair, str) and ":" in pair:
            encoded = base64.b64encode(pair.encode()).decode()
            return Credential(
                headers={"Authorization": f"Basic {encoded}"},
                secrets=_maskable(pair, encoded, pair.split(":", 1)[1]),
            )
    secret = config.get({"bearer": "token", "api_key": "api_key"}.get(auth_type, ""))
    if not isinstance(secret, str) or not secret.strip():
        raise RestApiRefusedError(
            "This service has no credential. An administrator can add one."
        )
    secret = secret.strip()
    if not secret.isascii() or not secret.isprintable():
        raise RestApiRefusedError("The saved credential has invalid characters.")
    masks = _maskable(secret)
    if auth_type == "bearer":
        return Credential(headers={"Authorization": f"Bearer {secret}"}, secrets=masks)
    name = config.get("key_name") or "X-API-Key"
    if config.get("key_in") == "query":
        return Credential(query=((name, secret),), secrets=masks)
    return Credential(headers={name: secret}, secrets=masks)


def _maskable(*values: str) -> tuple[str, ...]:
    """Every form an answer may repeat a secret in.

    Short values are left out, because masking them would garble ordinary text.
    """
    unique = {
        form
        for value in values
        if len(value) >= 6
        for escaped in (
            json.dumps(value)[1:-1],
            json.dumps(value, ensure_ascii=False)[1:-1],
        )
        for form in (
            value,
            escaped,
            escaped.replace("/", "\\/"),
            quote(value, safe=""),
            quote(value),
            quote_plus(value),
        )
    }
    return tuple(sorted(unique, key=len, reverse=True))


def build_url(base_url: str, request: PreparedRequest, auth: Credential) -> str:
    """Join the base URL, the path and the query.

    A credential in the query is left out, so that the address can be logged. It
    is added by ``credential_query`` when the request is sent, and wins its name.
    """
    own = {name.lower() for name, _ in auth.query}
    query = [pair for pair in request.query if pair[0].lower() not in own]
    encoded = urlencode(query, quote_via=quote, safe="")
    url = base_url.rstrip("/") + request.path + (f"?{encoded}" if encoded else "")
    if len(url) + len(credential_query(auth)) >= MAX_URL_LENGTH:
        raise RestApiRefusedError("The arguments make the address too long.")
    return url


def credential_query(auth: Credential) -> str:
    """The encoded query that authenticates a request, or an empty text."""
    return urlencode(auth.query, quote_via=quote, safe="")
