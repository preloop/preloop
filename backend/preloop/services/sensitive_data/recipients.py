"""Schema checks shared by placeholder dispatch and policy diagnostics."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

_FREE_TEXT = {"body", "message", "note", "notes", "text", "description", "subject"}
_MAIL_ONLY = {"cc", "bcc", "reply_to", "replyto"}
_RECIPIENT = {"to", "recipient", "recipients"}
_NUMERIC = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
_LEGACY = {
    "email": "email",
    "emails": "email",
    "email_address": "email",
    "recipient_email": "email",
    "recipientemail": "email",
    "phone": "phone",
    "phones": "phone",
    "phone_number": "phone",
    "phonenumber": "phone",
}
_FORMATS = {"email": "email", "phone": "phone", "tel": "phone"}
_BOUNDARY = re.compile(r"_|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


class DestinationError(ValueError):
    """A value-free explanation suitable for the policy editor and caller."""


def _words(name: str) -> set[str]:
    return {word.lower() for word in _BOUNDARY.split(name)}


def _member(raw: Any, *, granted: bool = True) -> dict[str, Any]:
    """Unwrap only a single concrete branch plus null, including on arrays."""
    if not isinstance(raw, dict):
        raise DestinationError("unsupported schema")
    spec: dict[str, Any] = raw
    if "x-mcp-header" in spec:
        raise DestinationError("headers cannot receive placeholders")
    unions = [key for key in ("anyOf", "oneOf") if key in spec]
    if unions:
        branches = spec[unions[0]]
        if (
            len(unions) != 1
            or not isinstance(branches, list)
            or len(branches) != 2
            or not all(isinstance(branch, dict) for branch in branches)
            or any("x-mcp-header" in branch for branch in branches)
            or "type" in spec
        ):
            raise DestinationError("ambiguous type")
        members = [b for b in branches if b.get("type") != "null"]
        permitted = ("string", "array", "object") if granted else ("string",)
        if len(members) != 1 or members[0].get("type") not in permitted:
            raise DestinationError("ambiguous type")
        member = members[0]
        outer = {k: v for k, v in spec.items() if k != unions[0]}
        for key in ("format", "items", "properties") if granted else ("format",):
            if key in outer and key in member and outer[key] != member[key]:
                raise DestinationError("conflicting schema declarations")
        spec = {**outer, **member}
    if not granted:
        return spec
    if any(
        key in spec
        for key in ("$ref", "allOf", "anyOf", "oneOf", "not", "if", "prefixItems")
    ):
        raise DestinationError("unsupported schema composition")
    types = spec.get("type")
    if isinstance(types, list) and len(types) == 2 and "null" in types:
        spec = {**spec, "type": types[1] if types[0] == "null" else types[0]}
    if "type" in spec and not isinstance(spec["type"], str):
        raise DestinationError("ambiguous type")
    if "type" not in spec and _NUMERIC.intersection(spec):
        raise DestinationError("numeric constraints on an untyped field")
    return spec


def _expected(name: str, spec: dict[str, Any], *, granted: bool) -> str | None:
    """Keep the original recognition rules unless this exact route is named."""
    words = _words(name)
    if name.lower() in _FREE_TEXT or (granted and words & _FREE_TEXT):
        return None
    kind = _LEGACY.get(name.lower())
    if granted:
        email = words & {"email", "emails"}
        phone = words & {"phone", "phones"}
        if email and phone:
            raise DestinationError("ambiguous email and phone name")
        if email or name.lower() in _MAIL_ONLY:
            kind = "email"
        if phone:
            kind = "phone"
    fmt = spec.get("format", "")
    if not isinstance(fmt, str) or (fmt and fmt not in _FORMATS):
        raise DestinationError("unsupported format")
    declared = _FORMATS.get(fmt)
    if declared and kind and declared != kind:
        raise DestinationError("format conflicts with the recipient name")
    if granted and name.lower() in _RECIPIENT:
        return declared or "email"
    return kind or declared


def ungranted_type(name: str, spec: dict[str, Any]) -> str | None:
    """Keep refusing attempts at existing typed destinations without a grant."""
    return _expected(name, _member(spec, granted=False), granted=False)


def destination_type(schema: dict[str, Any], path: str, rest: bool) -> str | None:
    """Check every schema step before accepting a granted scalar destination."""
    if rest and not path.startswith(("body.", "body[]")):
        raise DestinationError("only REST body fields can receive placeholders")
    spec = _member(schema)
    parts = path.split(".")
    for part in parts:
        name = part.split("[")[0]
        properties = spec.get("properties")
        if (
            spec.get("type", "object") != "object"
            or not isinstance(properties, dict)
            or name not in properties
        ):
            raise DestinationError("unknown path")
        if name.startswith("_preloop_"):
            raise DestinationError("reserved argument")
        if name == "arguments" and "tool_slug" in properties:
            raise DestinationError("generic executor arguments are unsupported")
        spec = _member(properties[name])
        for step in range(part.count("[]")):
            if step and "type" not in spec and "items" not in spec:
                raise DestinationError("unknown array step")
            if spec.get("type", "array") != "array" or any(
                k in spec
                for k in (
                    "properties",
                    "additionalProperties",
                    "format",
                    "enum",
                    "const",
                )
            ):
                raise DestinationError("expected an array of strings")
            spec = _member(spec.get("items", {}))
    if rest and path == "body[]":
        name = ""
    if name.lower() == "to" and any(
        _words(part.removesuffix("[]")) & {"range", "daterange", "tier", "tiers"}
        for part in parts[:-1]
    ):
        raise DestinationError("range endpoint is not a recipient")
    kind = _expected(name, spec, granted=True)
    if spec.get("type") == "array" or "items" in spec:
        raise DestinationError("array requires an explicit [] step")
    if spec.get("type", "string") != "string" or any(
        key in spec for key in ("properties", "additionalProperties", "enum", "const")
    ):
        raise DestinationError("unsupported type, expected a string")
    if kind and "type" not in spec and not _expected(name, {}, granted=True):
        raise DestinationError("expected a declared string")
    return kind


def declared_paths(schema: Any, prefix: str = "") -> Iterator[str]:
    """Enumerate possible steps for suggestions. Never invent object keys."""
    try:
        spec = _member(schema)
    except DestinationError:
        return
    if len(prefix) > 512:
        return
    if prefix:
        yield prefix
    props = spec.get("properties")
    if isinstance(props, dict):
        for key, child in props.items():
            if re.fullmatch(r"[a-zA-Z0-9_-]+", key):
                path = f"{prefix}.{key}" if prefix else key
                yield from declared_paths(child, path)
    if prefix and ("items" in spec or spec.get("type") == "array"):
        yield from declared_paths(spec.get("items", {}), prefix + "[]")
    elif prefix and not prefix.endswith("[]") and "type" not in spec and not props:
        yield prefix + "[]"
