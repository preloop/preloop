"""Ephemeral handles issued exclusively while rewriting approved tool results."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC
from time import time
from typing import Any
from urllib.parse import unquote
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import placeholders as store
from preloop.models.db.session import get_session_factory
from preloop.services.policy.schema import SensitiveDataConfig, SensitiveDataRule
from preloop.services.sensitive_data.detectors import DetectorConfig, Match, detect
from preloop.services.sensitive_data.percent_encoding import MAX_DECODE_DEPTH
from preloop.services.sensitive_data.redact import redaction_token
from preloop.services.sensitive_data.reference import reference_rule_for
from preloop.utils.encryption import (
    decrypt_value,
    encrypt_value,
    placeholder_fingerprint_key,
)

logger = logging.getLogger(__name__)
_TYPES = ("email", "phone")
_HANDLE = re.compile(r"\[(email|phone)_[a-f0-9]{32}\]")
_PREFIX = re.compile(r"\[(?:email|phone)_", re.IGNORECASE)
_NUMERIC_SUFFIX = re.compile(r"[0-9]+\]")
_INVALID = "Unknown or expired placeholder. Repeat the lookup in this session."
_DENIED = "Placeholder type or destination is not allowed for this argument."
Route = tuple[str, str, str]
approved_code_review: ContextVar[str | None] = ContextVar(
    "approved_code_review", default=None
)


class PlaceholderError(ValueError):
    """Safe, value-free message for the caller."""


def _mac(data: bytes) -> bytes:
    return hmac.digest(placeholder_fingerprint_key(), data, "sha256")


def scope_for(caller: Any, db: Session) -> store.Scope | None:
    """Bind to server-authenticated credentials, narrowing by session and flow."""
    if not caller or not caller.account_id:
        return None
    access = getattr(caller, "oauth_token_id", None)
    client = getattr(caller, "oauth_client_id", None)
    if not (
        caller.runtime_session_id
        or caller.flow_execution_id
        or caller.api_key_id
        or (caller.user_id and client and access)
    ):
        return None
    if not (caller.user_id or caller.managed_agent_id or caller.runtime_principal_id):
        return None
    account = UUID(str(caller.account_id))
    user = UUID(str(caller.user_id)) if caller.user_id else None
    api_key = UUID(str(caller.api_key_id)) if caller.api_key_id else None
    active, family = store.credential(
        db,
        account=account,
        user=user,
        key=api_key,
        access=access,
        client=client,
        now=time(),
    )
    if not active:
        return None
    identity = [
        account,
        user,
        caller.managed_agent_id,
        caller.runtime_principal_type,
        caller.runtime_principal_id,
        api_key,
        client,
        family,
        caller.runtime_session_id,
        caller.flow_execution_id,
    ]
    return store.Scope(
        account,
        user,
        api_key,
        family,
        _mac(b"scope:" + json.dumps(identity, default=str).encode()),
    )


def _revision(
    config: SensitiveDataConfig, caller: Any, server: str, tool: str, target: str
) -> str:
    """Fingerprint only controls that could have governed this operation."""
    from preloop.services.sensitive_data.tool_policy import applicable_rules

    rules = applicable_rules(
        config,
        target,
        tool_name=tool,
        server_name=server,
        managed_agent_id=caller.managed_agent_id,
    )
    controls = [
        config.detectors.model_dump_json() if config.detectors else None,
        [rule.model_dump_json(exclude={"description"}) for rule in rules],
        bool(
            reference_rule_for(
                config,
                tool_name=tool,
                server_name=server,
                managed_agent_id=caller.managed_agent_id,
            )
        ),
    ]
    return hashlib.sha256(json.dumps(controls).encode()).hexdigest()


def _handles(value: Any) -> set[str]:
    """Collect all typed handles in the request for one read."""
    if isinstance(value, dict):
        value = list(value.keys()) + list(value.values())
    if isinstance(value, (list, tuple)):
        return {token for item in value for token in _handles(item)}
    if not isinstance(value, str):
        return set()
    return {match[0] for match in _HANDLE.finditer(_decode(value))}


def hold_for_approval(
    db: Session, caller: Any, request: models.ApprovalRequest, arguments: dict[str, Any]
) -> None:
    """Reserve values in the transaction that creates the approval."""
    if not (request.rule_context or {}).get("restoration_binding"):
        return
    if not request.expires_at:
        raise PlaceholderError(_INVALID)
    until = request.expires_at.replace(tzinfo=UTC).timestamp()
    reserve(
        db, caller, UUID(str(request.account_id)), arguments, str(request.id), until
    )


def reserve(
    db: Session, caller: Any, account: UUID, arguments: Any, approval: str, until: float
) -> None:
    """Keep live values only for the given approval, never for a new lookup."""
    scope = scope_for(caller, db)
    if (
        not scope
        or scope.account_id != account
        or not store.hold(
            db,
            scope,
            _handles(arguments),
            approval=approval,
            until=until,
            now=time(),
        )
    ):
        raise PlaceholderError(_INVALID)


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

    eligible = (
        caller
        and not getattr(result, "is_error", False)
        and not reference_rule_for(
            config,
            tool_name=tool,
            server_name=server,
            managed_agent_id=caller.managed_agent_id,
        )
    )
    routes = {kind: _routes(config, rules, kind) for kind in _TYPES}
    types = {kind for rule in rules for kind in config.types_for_rule(rule)}
    scan = detectors.with_types(sorted(types.union(extra_types)))
    cache: dict[tuple[str, str], str] = {}
    spans: dict[str, list[Match]] = {}
    collecting = True

    def replace(kind: str, raw: str) -> str:
        if not eligible or not routes.get(kind) or len(raw) > 1024:
            return redaction_token(kind)
        value = _decode(raw)
        key = (kind, value)
        if key not in cache:
            if not collecting or len(cache) >= store.SCOPE_CAP:
                return redaction_token(kind)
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
            cache[key] = redaction_token(kind)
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
        if collecting:
            if item not in spans:
                spans[item] = detect(item, scan)
                for match in spans[item]:
                    replace(match.type, item[match.start : match.end])
            return item
        parts = []
        start = 0
        for match in spans[item]:
            parts.append(item[start : match.start])
            parts.append(replace(match.type, item[match.start : match.end]))
            start = match.end
        return "".join(parts) + item[start:]

    def render() -> Any:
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

    # Collect first, without textual sentinels a hostile result could forge.
    render()
    collecting = False
    if cache:
        try:
            with get_session_factory()() as db:
                scope = scope_for(caller, db)
                if scope:
                    values = {
                        _mac(
                            b"value:"
                            + scope.digest
                            + kind.encode()
                            + b"\0"
                            + value.encode()
                        ): (kind, value)
                        for kind, value in cache
                    }
                    revision = _revision(config, caller, server, tool, "tool.result")
                    grant = {
                        "server": server,
                        "tool": tool,
                        "revision": revision,
                        "routes": {
                            k: [list(route) for route in sorted(v)]
                            for k, v in routes.items()
                        },
                    }
                    grant_key = hashlib.sha256(json.dumps(grant).encode()).hexdigest()

                    def seal(fp: bytes) -> tuple[str, str]:
                        kind, value = values[fp]
                        return f"[{kind}_{secrets.token_hex(16)}]", encrypt_value(value)

                    issued = store.issue(
                        db,
                        scope,
                        list(values),
                        seal,
                        {grant_key: grant},
                        now=time(),
                        ttl=config.placeholder_ttl_seconds,
                    )
                    db.commit()
                    cache.update({values[fp]: token for fp, token in issued.items()})
        except (SQLAlchemyError, ValueError):
            # A failed write must never expose the upstream result.
            logger.warning("Placeholder store unavailable, using ordinary redaction")
    return render()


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
    approval: str | None = None,
) -> tuple[dict[str, Any], Restoration | None]:
    """Build a transient policy or dispatch view. Never mutate the caller's copy."""
    if not contains(arguments):
        return arguments, None
    if (
        not caller
        or not config
        or not any(rule.restore_to for rule in config.enabled_rules())
    ):
        # Only a complete handle stays reserved when a policy is removed.
        if contains(arguments, _HANDLE):
            raise PlaceholderError(_INVALID)
        return arguments, None
    tokens = _handles(arguments)
    entries = {}
    if tokens:
        try:
            with get_session_factory()() as db:
                scope = scope_for(caller, db)
                if not scope:
                    raise PlaceholderError(_INVALID)
                entries = store.read(db, scope, tokens, now=time(), approval=approval)
        except (SQLAlchemyError, ValueError):
            raise PlaceholderError(_INVALID) from None
    version = bytes.fromhex(_revision(config, caller, server, tool, "tool.args"))
    revisions: dict[tuple[str, str], str] = {}

    def authorized(entry: models.ToolPlaceholder, kind: str, path: str) -> bool:
        for grant in entry.grants.values():
            origin, lookup = grant["server"], grant["tool"]
            if [server, tool, path] not in grant["routes"].get(kind, []):
                continue
            key = (origin, lookup)
            if key not in revisions:
                revisions[key] = _revision(
                    config, caller, origin, lookup, "tool.result"
                )
            if grant["revision"] == revisions[key]:
                return True
        return False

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
            entry = entries.get(match[0])
            if not entry:
                raise PlaceholderError(_INVALID)
            if not expected:
                continue
            if (
                expected != match[1]
                or match[0] != text
                or spec.get("type") != "string"
                or not authorized(entry, expected, path)
                or (expected in limits and (server, tool, path) not in limits[expected])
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
    digest = _mac(b"review:" + json.dumps(arguments, sort_keys=True).encode())
    return checked, Restoration(
        version,
        tuple(sorted(destinations)),
        tuple(sorted(set(destinations.values()))),
        digest,
    )
