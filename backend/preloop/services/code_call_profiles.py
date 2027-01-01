"""Resolve trusted, per-route inspection settings and sanitize decision evidence."""

import logging
from uuid import UUID
from dataclasses import replace
from functools import cache
from importlib.resources import files
from typing import Any, Literal, TypeAlias
from urllib.parse import urlsplit

import yaml
from sqlalchemy.orm import Session

from preloop.services.code_call_inspection import Profile
from preloop.services.sql_inspection import (
    SQL_ARGUMENTS,
    SQL_TOOLS,
    SqlProfile,
    sql_binding,
    sql_profile,
)
from preloop.utils.redaction import redact_agent_config, redact_dict

logger = logging.getLogger(__name__)

EXECUTOR_NAMES = {"exec", "execute", "execute_code", "run_code", "run_script"}


@cache
def known_profiles() -> dict[tuple[str, str], tuple[str, Profile]]:
    """Read the shipped profile registry once, independently of submitted code."""
    source = files("preloop").joinpath("catalog/code_call_profiles.yaml")
    catalog = yaml.safe_load(source.read_text(encoding="utf-8"))
    return {
        (host, name): (
            row["name"],
            Profile(
                client=row["client"],
                request=row["request"],
                fetch=row["fetch"],
                path_keys=tuple(row["path_keys"]),
                request_default=row["request_default"],
            ),
        )
        for host, tools in catalog.items()
        for name, row in tools.items()
    }


def code_argument(name: str, schema: Any) -> str | None:
    """Identify an execute tool with exactly one required source-string argument."""
    if (
        name not in EXECUTOR_NAMES
        or not isinstance(schema, dict)
        or schema.get("type") != "object"
    ):
        return None
    if any(key in schema for key in ("anyOf", "allOf", "oneOf")):
        return None
    required = schema.get("required")
    properties = schema.get("properties")
    if (
        not isinstance(required, list)
        or len(required) != 1
        or not isinstance(properties, dict)
    ):
        return None
    key = required[0]
    if key not in ("code", "script", "source") or not isinstance(
        properties.get(key), dict
    ):
        return None
    field = properties[key]
    return (
        key
        if field.get("type") == "string"
        and "enum" not in field
        and "const" not in field
        else None
    )


def resolve_profile(
    url: str, name: str, schema: Any, setting: Any = None
) -> Profile | None:
    """Match the server URL and original tool name, or an explicit tool setting."""
    arg = code_argument(name, schema)
    if not arg:
        return None
    catalog = known_profiles()
    known = catalog.get((urlsplit(url).hostname or "", name))
    if setting is None and known:
        return replace(known[1], argument=arg)
    if setting == "fetch":
        return Profile(argument=arg)
    for profile_name, profile in catalog.values():
        if profile_name == setting:
            return replace(profile, argument=arg)
    return None


JSProfileName: TypeAlias = Literal["cloudflare", "fetch", "unsupported"]


def js_profile_name(profile: Profile | None) -> JSProfileName:
    """Describe only the supported request patterns, never a provider URL."""
    if profile is None:
        return "unsupported"
    return "cloudflare" if profile.client == "cloudflare" else "fetch"


def inspection_profile_name(
    url: str, name: str, schema: Any, custom_config: Any = None
) -> JSProfileName | None:
    """Expose coverage for upstream executors with a single source input."""
    if not code_argument(name, schema):
        return None
    settings = custom_config if isinstance(custom_config, dict) else {}
    if name in SQL_TOOLS or "sql_inspection" in settings:
        return None
    return js_profile_name(
        resolve_profile(url, name, schema, settings.get("code_inspection"))
    )


InspectionProfile: TypeAlias = Profile | SqlProfile


def inspection_root(profile: InspectionProfile) -> str:
    """Return the reserved rule variable for a trusted route profile."""
    return "sql" if isinstance(profile, SqlProfile) else "code"


def empty_inspection(root: str) -> dict[str, Any]:
    """Represent an unavailable reading without disclosing the argument."""
    return {"complete": False, "statements" if root == "sql" else "requests": []}


def visible_inspection(
    binding: Any, original: Any, stored: Any, profile: InspectionProfile | None = None
) -> dict[str, Any] | None:
    """Withhold derived data whenever storage or credential handling hides input."""
    from preloop.services.sensitive_data.reference import is_reference_record

    if not binding or not original or stored != original or is_reference_record(stored):
        return None
    if redact_agent_config(redact_dict(original)) != original:
        return None
    key = "statements" if "statements" in binding else "requests"
    evidence = {"complete": binding["complete"], key: binding[key]}
    if key == "requests" and not binding["complete"] and binding.get("reason"):
        evidence["reason"] = binding["reason"]
    if profile:
        evidence["language"] = (
            "sql" if isinstance(profile, SqlProfile) else profile.language
        )
        evidence["argument"] = profile.argument
    result: dict[str, Any] = redact_agent_config(evidence)
    return result


INCOMPLETE_CODE = (
    "Preloop could not work out every request in this code, "
    "so read it before approving."
)


def request_label(request: dict[str, Any]) -> str:
    """Explain how GraphQL POSTs count without claiming to know their effects."""
    label = f"{request['method']} {request['path']}"
    return label + " (counts as a write)" if label == "POST /graphql" else label


def inspection_question(tool: str, reading: dict[str, Any]) -> str:
    """Describe the whole call in the decision bar and notification title."""
    if "statements" in reading:
        if not reading["complete"]:
            return f"Allow {tool}? The SQL could not be fully read."
        return (
            f"Allow {tool}? "
            + "; ".join(
                " ".join([row["kind"], ", ".join(row["relations"])]).strip()
                for row in reading["statements"]
            )[:240]
        )
    requests = reading["requests"]
    if not reading["complete"] or not requests:
        found = ", ".join(request_label(row) for row in requests)
        if len(found) > 240:
            found = found[:239] + "…"
        prefix = f"Found {found}. " if found else ""
        return f"Allow {tool}? {prefix}{INCOMPLETE_CODE}"
    first = request_label(requests[0])
    extra = f" and {len(requests) - 1} more" if len(requests) > 1 else ""
    return f"Allow {first[:160]}{extra}?"


def inspection_input(
    config: Any, server_id: UUID | None, name: str | None
) -> tuple[UUID, str, dict[str, Any] | None] | None:
    """Identify a candidate route without a database read for other tools."""
    name = name or getattr(config, "upstream_name", None)
    server_id = server_id or getattr(config, "mcp_server_id", None)
    settings = getattr(config, "custom_config", None)
    if not isinstance(settings, dict):
        settings = {}
    if not server_id or not name:
        return None
    if name not in EXECUTOR_NAMES | SQL_TOOLS and "sql_inspection" not in settings:
        return None
    return server_id, name, settings


def route_profile(
    db: Session, account_id: UUID, route: tuple[UUID, str, dict[str, Any] | None]
) -> InspectionProfile | None:
    """Resolve the current server URL and schema through the owning account."""
    from preloop.models.crud.mcp_tool import inspection_route

    server_id, name, settings = route
    settings = settings or {}
    identity = inspection_route(db, account_id, server_id, name)
    if not identity:
        return None
    url, schema = identity
    if name in SQL_TOOLS or "sql_inspection" in settings:
        return sql_profile(name, schema, settings.get("sql_inspection"))
    return resolve_profile(url, name, schema, settings.get("code_inspection"))


def inspect_arguments(
    profile: InspectionProfile | None, args: dict[str, Any]
) -> dict[str, Any] | None:
    """Keep the binding absent on an internal failure for action-specific matching."""
    from preloop.services.code_call_inspection import code_binding

    if profile is None:
        return None
    try:
        if isinstance(profile, SqlProfile):
            if (SQL_ARGUMENTS - {profile.argument}).intersection(args):
                return sql_binding(None)
            return sql_binding(args.get(profile.argument))
        source = args.get(profile.argument)
        return code_binding(source if isinstance(source, str) else "", profile)
    except Exception as exc:
        logger.warning("Code inspection failed (%s)", type(exc).__name__)
        return None
