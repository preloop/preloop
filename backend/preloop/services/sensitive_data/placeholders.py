"""Ephemeral handles issued exclusively while rewriting approved tool results."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock, Timer
from time import monotonic
from typing import Any
from urllib.parse import unquote

from preloop.services.policy.schema import SensitiveDataConfig, SensitiveDataRule
from preloop.services.sensitive_data.detectors import DetectorConfig, detect
from preloop.services.sensitive_data.percent_encoding import MAX_DECODE_DEPTH
from preloop.services.sensitive_data.redact import redaction_token
from preloop.services.sensitive_data.reference import reference_rule_for
from preloop.utils.encryption import decrypt_value, encrypt_value

TTL = 300
CAPACITY = 8192
_TYPES = {"email", "phone"}
_HANDLE = re.compile(r"\[(email|phone)_[a-f0-9]{32}\]")
_PREFIX = re.compile(r"\[(?:email|phone)_", re.IGNORECASE)
_NUMERIC_SUFFIX = re.compile(r"[0-9]+\]")
_INVALID = "Unknown or expired placeholder. Repeat the lookup in this session."
_DENIED = "Placeholder type or destination is not allowed for this argument."
_KEY = secrets.token_bytes(32)
Route = tuple[str, str, str]


class PlaceholderError(ValueError):
    """Safe, value-free message for the caller."""


def scope_for(caller: Any) -> bytes | None:
    """Bind to authenticated metadata only, never HTTP headers or tool input."""
    if not caller or not caller.account_id:
        return None
    if not (caller.runtime_session_id or caller.flow_execution_id):
        return None
    if not (caller.user_id or caller.managed_agent_id or caller.runtime_principal_id):
        return None
    identity = [
        caller.account_id,
        caller.user_id,
        caller.managed_agent_id,
        caller.runtime_principal_type,
        caller.runtime_principal_id,
        caller.api_key_id,
        caller.runtime_session_id,
        caller.flow_execution_id,
    ]
    return hmac.digest(_KEY, json.dumps(identity, default=str).encode(), "sha256")


def revision(config: SensitiveDataConfig) -> bytes:
    """Invalidate handles on any sensitive policy edit, including scope changes."""
    return hashlib.sha256(config.model_dump_json().encode()).digest()


@dataclass
class _Entry:
    scope: bytes
    revision: bytes
    fingerprint: bytes
    ciphertext: str = field(repr=False)
    expires: float
    routes: frozenset[Route]


# Fixed lifetime makes insertion order expiry order. A single daemon timer also
# clears idle workers. No plaintext, account identifiers or durable backups.
_entries: OrderedDict[str, _Entry] = OrderedDict()
_tokens: dict[bytes, str] = {}
_lock = Lock()
_timer: Timer | None = None


def _purge() -> None:
    while _entries:
        token = next(iter(_entries))
        entry = _entries[token]
        if entry.expires > monotonic():
            return
        del _entries[token]
        del _tokens[entry.fingerprint]


def _schedule() -> None:
    global _timer
    if _entries and _timer is None:
        delay = next(iter(_entries.values())).expires - monotonic()
        _timer = Timer(max(0, delay), _expire)
        _timer.daemon = True
        _timer.start()


def _expire() -> None:
    global _timer
    with _lock:
        _timer = None
        _purge()
        _schedule()


def _issue(
    scope: bytes, version: bytes, kind: str, value: str, routes: frozenset[Route]
) -> str:
    fingerprint = hmac.digest(
        _KEY, scope + version + kind.encode() + b"\0" + value.encode(), "sha256"
    )
    with _lock:
        _purge()
        if existing := _tokens.get(fingerprint):
            # Independent results grant their own destinations for this value.
            # _routes intersects rules on each result. Never extend the TTL.
            _entries[existing].routes |= routes
            return existing
        if len(_entries) >= CAPACITY:
            return redaction_token(kind)
        token = f"[{kind}_{secrets.token_hex(16)}]"
        _entries[token] = _Entry(
            scope, version, fingerprint, encrypt_value(value), monotonic() + TTL, routes
        )
        _tokens[fingerprint] = token
        _schedule()
        return token


def _decode(text: str) -> str:
    for _ in range(MAX_DECODE_DEPTH):
        if "%" not in text:
            break
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    return text


def _routes(
    config: SensitiveDataConfig, rules: list[SensitiveDataRule], kind: str
) -> frozenset[Route]:
    grants = [
        frozenset(
            (route.server, route.tool, path)
            for route in rule.restore_to or []
            for path in route.arguments
        )
        for rule in rules
        if kind in config.types_for_rule(rule)
    ]
    return frozenset.intersection(*grants) if grants else frozenset()


def rewrite_result(
    result: Any,
    *,
    caller: Any,
    config: SensitiveDataConfig,
    rules: list[SensitiveDataRule],
    detectors: DetectorConfig,
    tool: str,
    server: str,
    extra_types: tuple[str, ...] = (),
) -> Any:
    """Rewrite both MCP representations, including encoded spans, after policy."""
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    scope = scope_for(caller)
    if getattr(result, "is_error", False) or reference_rule_for(
        config,
        tool_name=tool,
        server_name=server,
        managed_agent_id=caller.managed_agent_id,
    ):
        scope = None
    version = revision(config)
    routes = {kind: _routes(config, rules, kind) for kind in _TYPES}
    types = {kind for rule in rules for kind in config.types_for_rule(rule)}
    scan = detectors.with_types(sorted(types.union(extra_types)))
    cache: dict[tuple[str, str], str] = {}

    def replace(kind: str, raw: str) -> str:
        if not scope or not routes.get(kind) or len(raw) > 1024:
            return redaction_token(kind)
        value = _decode(raw)
        key = (kind, value)
        if key not in cache:
            # Decoding a widened or ambiguous span must never add separators,
            # additional recipients or hidden control characters to a value.
            matches = detect(value, detectors.with_types([kind]))
            if (
                len(matches) != 1
                or matches[0].start != 0
                or matches[0].end != len(value)
                or any(ord(c) < 32 for c in value)
            ):
                return redaction_token(kind)
            cache[key] = _issue(scope, version, kind, value, routes[kind])
        return cache[key]

    def walk(item: Any) -> Any:
        if isinstance(item, dict):
            return {walk(key): walk(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [walk(child) for child in item]
        if not isinstance(item, str):
            if type(item) in (int, float) and detect(str(item), scan):
                # Numeric fields cannot accept a string handle on the way back.
                return redaction_token("number")
            return item
        parts = []
        start = 0
        for match in detect(item, scan):
            parts.append(item[start : match.start])
            parts.append(replace(match.type, item[match.start : match.end]))
            start = match.end
        return "".join(parts) + item[start:]

    if isinstance(result, (str, dict)):
        return walk(result)
    blocks = []
    for block in getattr(result, "content", result):
        text = block if isinstance(block, str) else getattr(block, "text", None)
        if isinstance(block, dict):
            text = block.get("text")
        if isinstance(text, str):
            blocks.append(TextContent(type="text", text=walk(text)))
        else:
            # Embedded resources and media annotations can also carry text.
            # Do not mint a handle from metadata or try to rewrite a URI.
            metadata = (
                block.model_dump(mode="json", exclude={"data"})
                if hasattr(block, "model_dump")
                else block
            )
            if detect(json.dumps(metadata, default=str), scan):
                blocks.append(
                    TextContent(type="text", text=redaction_token("resource"))
                )
            else:
                blocks.append(block)
    if isinstance(result, (list, tuple)):
        return blocks
    return ToolResult(
        content=blocks,
        structured_content=walk(result.structured_content),
        is_error=result.is_error,
    )


def contains(value: Any, pattern: re.Pattern[str] = _PREFIX) -> bool:
    """Find candidate handles, including encoded text and object keys."""
    if isinstance(value, dict):
        return any(
            contains(k, pattern) or contains(v, pattern) for k, v in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(contains(child, pattern) for child in value)
    return isinstance(value, str) and bool(pattern.search(_decode(value)))


def _string_schema(spec: dict[str, Any]) -> dict[str, Any]:
    """Accept an unambiguous string, optionally combined with null."""
    if "x-mcp-header" in spec:
        raise PlaceholderError(_DENIED)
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
            raise PlaceholderError(_DENIED)
        strings = [branch for branch in branches if branch.get("type") == "string"]
        if len(strings) != 1 or not any(b.get("type") == "null" for b in branches):
            raise PlaceholderError(_DENIED)
        member = strings[0]
        if "format" in spec and member.get("format", spec["format"]) != spec["format"]:
            raise PlaceholderError(_DENIED)
        return {**spec, **member}
    if spec.get("type") in (["null", "string"], ["string", "null"]):
        return {**spec, "type": "string"}
    return spec


def _expected(name: str, schema: dict[str, Any]) -> str | None:
    name = name.lower()
    if name in {"body", "message", "note", "notes", "text", "description", "subject"}:
        return None
    by_name = {
        "email": "email",
        "emails": "email",
        "email_address": "email",
        "recipient_email": "email",
        "recipientemail": "email",
        "phone": "phone",
        "phones": "phone",
        "phone_number": "phone",
        "phonenumber": "phone",
    }.get(name)
    fmt = schema.get("format", "")
    if not isinstance(fmt, str):
        raise PlaceholderError(_DENIED)
    by_format = {"email": "email", "phone": "phone", "tel": "phone"}.get(fmt)
    if (fmt and not by_format) or (by_format and by_name and by_name != by_format):
        raise PlaceholderError(_DENIED)
    return by_name or by_format


@dataclass(frozen=True)
class Restoration:
    """Value-free binding between the checked request and dispatch."""

    version: bytes
    destinations: tuple[str, ...]
    types: tuple[str, ...]
    digest: bytes = field(repr=False)

    def review(self, context: dict[str, Any] | None) -> dict[str, Any]:
        """Add the destination to the explanation used by approval surfaces."""
        base = dict(context or {})
        if not base.get("rule_name"):
            base["rule_name"] = "Private delivery"
        base["restoration_binding"] = self.digest.hex()
        note = "Restore " + ", ".join(self.destinations) + " before sending."
        base["explanation"] = f"{base.get('explanation', '')} {note}".strip()
        base["restorations"] = list(self.destinations)
        base["approver_view"] = "redacted"
        base.pop("held_spans", None)
        return base


def resolve(
    arguments: dict[str, Any],
    *,
    caller: Any,
    config: SensitiveDataConfig | None,
    server: str,
    tool: str,
    schema: dict[str, Any],
    rest: bool = False,
) -> tuple[dict[str, Any], Restoration | None]:
    """Build a transient policy or dispatch view. Never mutate the caller's copy."""
    if not contains(arguments):
        return arguments, None
    scope = scope_for(caller)
    if (
        not scope
        or not config
        or not any(rule.restore_to for rule in config.enabled_rules())
    ):
        # Only a complete handle stays reserved when a policy is removed.
        if contains(arguments, _HANDLE):
            raise PlaceholderError(_INVALID)
        return arguments, None
    version = revision(config)
    # A separate live tool.args rule can further restrict a result grant.
    argument_rules = [
        rule
        for rule in config.enabled_rules()
        if rule.redact_upstream
        and "tool.args" in rule.target_values()
        and rule.scope.matches(
            tool_name=tool, server_name=server, managed_agent_id=caller.managed_agent_id
        )
        and rule.scans_types()
    ]
    limits = {
        kind: _routes(config, argument_rules, kind)
        for kind in _TYPES
        if any(kind in config.types_for_rule(rule) for rule in argument_rules)
    }
    destinations: dict[str, str] = {}

    def walk(item: Any, spec: Any, path: str, name: str) -> Any:
        if not isinstance(spec, dict):
            spec = {}
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                if contains(key) or (
                    contains(child)
                    and (
                        not re.fullmatch(r"[a-zA-Z0-9_-]+", key)
                        or key.startswith("_preloop_")
                    )
                ):
                    raise PlaceholderError(_DENIED)
                result[key] = walk(
                    child,
                    (spec.get("properties") or {}).get(key),
                    f"{path}.{key}" if path else key,
                    key,
                )
            return result
        if isinstance(item, list):
            return [walk(child, spec.get("items"), path + "[]", name) for child in item]
        if not isinstance(item, str):
            return item
        text = _decode(item)
        if not _PREFIX.search(text):
            return item
        spec = _string_schema(spec)
        if rest and path == "body[]":
            name = ""
        expected = _expected(name, spec)
        for start in _PREFIX.finditer(text):
            match = _HANDLE.match(text, start.start())
            if not match:
                # A template such as [email_address] in prose is literal text.
                if expected or _NUMERIC_SUFFIX.match(text, start.end()):
                    raise PlaceholderError(_INVALID)
                continue
            with _lock:
                _purge()
                entry = _entries.get(match[0])
                if not entry or entry.scope != scope or entry.revision != version:
                    raise PlaceholderError(_INVALID)
                if not expected:
                    continue
                if (
                    expected != match[1]
                    or match[0] != text
                    or spec.get("type") != "string"
                    or (server, tool, path) not in entry.routes
                    or (
                        expected in limits
                        and (server, tool, path) not in limits[expected]
                    )
                    or (rest and not path.startswith(("body.", "body[]")))
                ):
                    raise PlaceholderError(_DENIED)
                destinations[f"{expected} to {server} / {tool} / {path}"] = expected
                try:
                    return decrypt_value(entry.ciphertext)
                except ValueError:
                    raise PlaceholderError(_INVALID) from None
        return item

    checked = walk(arguments, schema, "", "")
    if not destinations:
        return arguments, None
    digest = hmac.digest(_KEY, json.dumps(arguments, sort_keys=True).encode(), "sha256")
    return checked, Restoration(
        version,
        tuple(sorted(destinations)),
        tuple(sorted(set(destinations.values()))),
        digest,
    )
