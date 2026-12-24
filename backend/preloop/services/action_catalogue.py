"""Curated console actions bound to the installed API's OpenAPI document."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

Schema = dict[str, Any]


class ActionBinding(BaseModel):
    """A domain operation and the wire fields required by this dialog."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    apply: str
    status: Literal["existing", "plugin-client", "new"]
    operation_id: str | None = None
    requires: tuple[str, ...]
    body_fields: tuple[str, ...] = ()
    query_fields: tuple[str, ...] = ()


class ActionPreview(BaseModel):
    """A consequence template for authorized values and policy samples."""

    sentence: str = Field(min_length=1)
    what_this_allows: bool


class Inverse(BaseModel):
    """An inverse action or related operation that a receipt can offer."""

    target: str
    seconds: int | None = Field(default=None, gt=0)
    until_accepted: bool = False
    condition: str | None = None


class Action(ActionBinding):
    """One shared definition for discovery, forms and previews."""

    id: str
    title: str
    phrases: tuple[str, ...] = Field(min_length=1)
    permission: str
    aliases: tuple[str, ...] = ()
    sources: tuple[str, ...]
    inputs: Schema
    preview: ActionPreview
    held_for_agent: bool
    addable: bool
    related: tuple[ActionBinding, ...] = ()
    undo: tuple[Inverse, ...] = ()


class ActionDefinitions(BaseModel):
    """Versioned dialog schemas with local JSON Schema references."""

    version: int
    definitions: dict[str, Schema] = Field(alias="$defs")
    actions: tuple[Action, ...]


class ActionCatalogue(ActionDefinitions):
    """Only the currently permitted, schema-backed actions."""

    visibility_revision: str

    def find(self, name: str) -> Action | None:
        """Resolve a visible id or alias without falling back to the full list."""
        return next(
            (a for a in self.actions if name == a.id or name in a.aliases), None
        )


@dataclass(frozen=True)
class ActionAccess:
    """The effective membership and live permission and capability snapshot."""

    account_id: str
    user_id: str
    permissions: frozenset[str]
    features: frozenset[str]

    def __post_init__(self) -> None:
        """Recognize legacy grants in cached membership snapshots."""
        from preloop.models.crud.permission import canonical_permission

        object.__setattr__(
            self, "permissions", frozenset(map(canonical_permission, self.permissions))
        )


# Aliases retain the originating page's additional permission.
ALIAS_PERMISSIONS = {"agent.create": "manage_agents", "rule.derive": "view_approvals"}
FEATURES = {
    "connection.signin": {"interactive_member"},
    "person.invite": {"user_management", "team_management"},
    "invitation.cancel": {"user_management", "team_management"},
    "person.deactivate": {"user_management"},
    "team.create": {"team_management"},
    "team.add": {"team_management"},
    "team.remove": {"team_management"},
    "role.assign": {"rbac"},
    "price.edit": {"model_price_overrides"},
    "subaccount.create": {"account_hierarchy"},
    "chat.connect": {"chat_connections"},
}


@cache
def definitions() -> ActionDefinitions:
    """Read the packaged catalogue once. Never store caller data here."""
    source = files("preloop").joinpath("catalog/actions.yaml").read_text("utf-8")
    return ActionDefinitions.model_validate(yaml.safe_load(source))


def _body_schema(operation: Schema, openapi: Schema) -> Schema:
    """Resolve the request object on the installed route, including plugins."""
    content = operation.get("requestBody", {}).get("content", {})
    media = content.get("application/json") or content.get("multipart/form-data", {})
    schema: Schema = media.get("schema", {})
    if "$ref" in schema:
        prefix = "#/components/schemas/"
        ref = schema["$ref"]
        if not ref.startswith(prefix):
            return {}
        schema = (
            openapi.get("components", {}).get("schemas", {}).get(ref[len(prefix) :], {})
        )
    return schema


def resolve_binding(binding: ActionBinding, openapi: Schema) -> str | None:
    """Verify a method, path, operation id and the fields used on the wire.

    Args:
        binding: Reviewed action or related domain method.
        openapi: Generated document including enabled extensions.

    Returns:
        The installation's operation id, or None for absent or drifted methods.
    """
    method, path = binding.apply.split()
    route = openapi["paths"].get(path, {})
    operation = route.get(method.lower(), {})
    key = operation.get("operationId")
    if (
        not isinstance(key, str)
        or not key
        or (binding.operation_id and key != binding.operation_id)
    ):
        return None
    parameters = {
        (p["in"], p["name"])
        for p in (*route.get("parameters", ()), *operation.get("parameters", ()))
        if p.get("schema")
    }
    if any(("path", name) not in parameters for name in re.findall(r"{(\w+)}", path)):
        return None
    if any(("query", name) not in parameters for name in binding.query_fields):
        return None
    body = _body_schema(operation, openapi)
    if binding.body_fields:
        if not all(body.get("properties", {}).get(k) for k in binding.body_fields):
            return None
    elif path == "/api/v1/flows/{flow_id}/trigger":
        choices = body.get("anyOf", [body])
        if not any(choice.get("type") == "object" for choice in choices):
            return None
    elif "requestBody" in operation and not body:
        return None
    return key


def _references(value: Any) -> set[str]:
    """Collect JSON Schema definitions used by the visible forms."""
    if isinstance(value, dict):
        if "$ref" in value:
            return {value["$ref"].removeprefix("#/$defs/")}
        value = value.values()
    elif not isinstance(value, list):
        return set()
    return {name for item in value for name in _references(item)}


def _dialog_inputs(
    action: Action,
    related: tuple[ActionBinding, ...],
    access: ActionAccess,
    openapi: Schema,
) -> Schema:
    """Keep optional grants within the available domain operations."""
    inputs = deepcopy(action.inputs)
    fields = inputs["properties"]
    can_bind = "tool_sets.can_manage" in access.permissions
    if action.id == "person.invite":
        if "rbac" not in access.features:
            del fields["role"]
            inputs["required"].remove("role")
        if "team_management" not in access.features:
            del fields["team"]
        invitation = openapi["paths"]["/api/v1/invitations"]["post"]
        if (
            not can_bind
            or "tool_set_id" not in _body_schema(invitation, openapi)["properties"]
        ):
            del fields["tools"]
    elif action.id == "team.create" and "manage_teams" not in access.permissions:
        fields["members"]["maxItems"] = 0
    elif action.id == "agent.add":
        if not can_bind:
            fields["owner"]["const"] = access.user_id
            del fields["tools"]
        if not related:
            del fields["workflow"]
    elif action.id == "access.give":
        if "team_management" not in access.features:
            fields["teams"]["maxItems"] = 0
        if "post" not in openapi["paths"].get("/api/v1/access-requests", {}):
            del fields["request"]
    elif action.id == "agent.connect":
        if not any("ci.can_manage" in binding.requires for binding in related):
            fields["auth"]["enum"].remove("ci")
        if not any("tool_sets.can_manage" in binding.requires for binding in related):
            del fields["tools"]
    return inputs


def _visible_action(
    action: Action, access: ActionAccess, openapi: Schema
) -> Action | None:
    """Apply static gates before resolving the target-specific checks at launch."""
    if not access.permissions.issuperset(action.requires):
        return None
    if action.id in FEATURES and FEATURES[action.id].isdisjoint(access.features):
        return None
    key = resolve_binding(action, openapi)
    if not key:
        return None
    aliases = tuple(
        alias
        for alias in action.aliases
        if alias not in ALIAS_PERMISSIONS
        or ALIAS_PERMISSIONS[alias] in access.permissions
    )
    related = tuple(
        binding.model_copy(update={"operation_id": operation_id})
        for binding in action.related
        if access.permissions.issuperset(binding.requires)
        and (operation_id := resolve_binding(binding, openapi))
    )
    if action.id == "flow.update" and not related:
        return None
    return action.model_copy(
        update={
            "operation_id": key,
            "aliases": aliases,
            "related": related,
            "inputs": _dialog_inputs(action, related, access, openapi),
        }
    )


def catalogue_for(openapi: Schema, access: ActionAccess) -> ActionCatalogue:
    """Project the registry for one caller without invoking any target handler.

    Args:
        openapi: The installed API document.
        access: Fresh authorization snapshot for the current membership.

    Returns:
        A private, revisioned projection. An inverse is advertised only when
        its own action or related method is available.
    """
    registry = definitions()
    visible = {
        entry.id: entry
        for action in registry.actions
        if (entry := _visible_action(action, access, openapi))
    }
    actions = []
    referenced: set[str] = set()
    for action in visible.values():
        undo = tuple(
            inverse
            for inverse in action.undo
            if inverse.target in visible
            or any(inverse.target == b.apply for b in action.related)
        )
        actions.append(action.model_copy(update={"undo": undo}))
        referenced.update(_references(action.inputs))
    schemas: dict[str, Schema] = {}
    while referenced:
        name = referenced.pop()
        schemas[name] = registry.definitions[name]
        referenced.update(_references(schemas[name]) - schemas.keys())
    revision = hashlib.sha256(
        json.dumps(
            [
                registry.version,
                access.account_id,
                access.user_id,
                sorted(access.permissions),
                sorted(access.features),
                [
                    (a.id, a.operation_id, [b.operation_id for b in a.related])
                    for a in actions
                ],
            ]
        ).encode()
    ).hexdigest()
    return ActionCatalogue(
        version=registry.version,
        actions=tuple(actions),
        visibility_revision=revision,
        **{"$defs": schemas},
    )
