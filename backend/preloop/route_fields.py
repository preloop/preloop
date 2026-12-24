"""Approval route names at the REST and policy boundaries."""

from typing import Any

from pydantic import BaseModel, GetCoreSchemaHandler, model_validator
from pydantic_core import PydanticCustomError, core_schema

LEGACY_DEFAULT = "Default Approval Workflow"
DEFAULT_ROUTE = "Default Approval Route"
ROUTE_FIELDS = {
    "approval_workflows": "approval_routes",
    "approval_workflow": "approval_route",
    "approval_workflow_id": "approval_route_id",
    "default_approval_workflow": "default_approval_route",
    "escalation_workflow": "escalation_route",
    "escalation_workflow_id": "escalation_route_id",
    "workflow": "route",
    "workflows": "routes",
    "workflow_name": "route_name",
    "workflow_id": "route_id",
    "workflow_type": "route_type",
    "workflow_config": "route_config",
}


def normalize_fields(data: dict[str, Any], fields: set[str]) -> dict[str, Any]:
    """Accept either spelling without letting an alias override an explicit null."""
    result = data.copy()
    for old in fields.intersection(ROUTE_FIELDS):
        new = ROUTE_FIELDS[old]
        if new in result:
            if old in result and result[old] != result[new]:
                raise PydanticCustomError(
                    "approval_route_conflict", f"Conflicting values for {new} and {old}"
                )
            result[old] = result.pop(new)
    return result


def route_output(data: dict[str, Any], *, policy: bool = False) -> dict[str, Any]:
    """Publish both REST spellings or only canonical policy keys at one level."""
    result = {}
    for key, value in data.items():
        if key in ROUTE_FIELDS:
            result[ROUTE_FIELDS[key]] = value
            if policy:
                continue
        result[key] = value
    return result


def tool_output(tool: dict[str, Any]) -> dict[str, Any]:
    """Publish both approval route names on a tool row and its nested rules.

    Args:
        tool: Tool row, with ``access_rules`` and ``caller_rules`` where loaded.

    Returns:
        A copy with both names at every level.
    """
    return route_output(tool) | {
        key: [route_output(rule) for rule in tool[key]]
        for key in ("access_rules", "caller_rules")
        if key in tool
    }


def policy_output(data: dict[str, Any]) -> dict[str, Any]:
    """Publish aliases only in known policy sections of redacted snapshots."""
    result = route_output(data)
    for key in (
        "tools",
        "conditions",
        "model_io",
        "rules",
        "approval_workflows",
        "mcp_servers",
    ):
        items = data.get(key)
        if isinstance(items, list):
            result[key] = [
                policy_output(item) if isinstance(item, dict) else item
                for item in items
            ]
            if key == "approval_workflows":
                result["approval_routes"] = result[key]
    for key in ("defaults", "sensitive_data", "auth_config"):
        if isinstance(data.get(key), dict):
            result[key] = policy_output(data[key])
    return result


def _serialize(
    value: BaseModel,
    handler: core_schema.SerializerFunctionWrapHandler,
    info: core_schema.SerializationInfo,
) -> Any:
    """Preserve internal dumps and apply aliases after all field redactions."""
    data = handler(value)
    policy = info.context == "policy_export"
    if not (info.by_alias or policy):
        return data
    if isinstance(data.get("auth_config"), dict):
        auth = data["auth_config"]
        if "approval_workflow" in auth:
            data["auth_config"] = route_output(auth, policy=policy)
    return route_output(data, policy=policy)


class RouteFields(BaseModel):
    """Limit aliases to declared routing fields, never arbitrary user payloads."""

    @model_validator(mode="before")
    @classmethod
    def _accept_route_names(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return normalize_fields(data, set(cls.model_fields))
        return data

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: type[Any], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        """Wrap serialization without replacing the typed OpenAPI output schema."""
        schema = handler(source)
        schema["serialization"] = core_schema.wrap_serializer_function_ser_schema(
            _serialize, info_arg=True
        )
        return schema
