"""Policy loader for loading and validating YAML/JSON policy files.

This module provides functionality to:
- Load policy documents from YAML or JSON files/strings
- Validate policies against the schema
- Apply policies to the database (create/update entities)
- Export current configuration as a policy document
- Compute diffs between policies
"""

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar, Union
from uuid import UUID, uuid4

from preloop.models.schemas.route_credentials import (
    merge_channel_configs,
    public_channel_configs,
)

import yaml
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.audit_chain import postgres_sqlstate

from preloop.route_fields import DEFAULT_ROUTE, LEGACY_DEFAULT
from preloop.services.policy.defaults import POLICY_DEFAULTS_META_KEY, parse_defaults
from preloop.services.policy.schema import (
    ApprovalWorkflowDefinition,
    ConditionAction,
    ConditionType,
    DefaultsDefinition,
    MCPServerDefinition,
    ModelIORule,
    PolicyDiffItem,
    PolicyDiffResult,
    PolicyDocument,
    PolicyImportResult,
    PolicyMetadata,
    PolicyToolSet,
    PolicyValidationError,
    PolicyValidationResult,
    PolicyVersion,
    SensitiveDataConfig,
    SensitiveDataScope,
    ToolCondition,
    ToolDefinition,
    is_known_tool_source,
)
from preloop.services.policy.yaml_loader import load_policy_yaml

# CEL functions that indicate a complex expression requiring CEL evaluator
CEL_FUNCTIONS = [
    "contains(",
    "startsWith(",
    "endsWith(",
    "matches(",
    "exists(",
    "all(",
    "filter(",
    "map(",
    "size(",
    "type(",
    "has(",
    ".in(",
    " in ",
]

# CEL operators that indicate a complex expression requiring CEL evaluator
# These are distinct from simple Python-like comparisons (==, !=, >, <, >=, <=)
CEL_OPERATORS = [
    "&&",  # Logical AND
    "||",  # Logical OR
    "!",  # Logical NOT (but not !=)
    "?",  # Ternary operator (condition ? true : false)
    "[",  # List/map access
    "{",  # Map literal
]


def _detect_condition_type(expression: str) -> str:
    """Detect whether an expression is simple or requires CEL.

    Args:
        expression: The condition expression to analyze.

    Returns:
        'cel' if expression uses CEL-specific functions or operators, 'simple' otherwise.
    """
    if not expression:
        return "simple"

    from preloop.services.policy_evaluator import references_code

    if any(
        references_code(expression, members_only=True, name=name)
        for name in ("code", "sql")
    ):
        return "cel"
    expression_lower = expression.lower()

    # Check for CEL functions
    for func in CEL_FUNCTIONS:
        if func.lower() in expression_lower:
            return "cel"

    # Check for CEL operators
    for op in CEL_OPERATORS:
        if op == "!":
            # Match '!' but not '!=' (which is a simple operator)
            import re

            if re.search(r"(?<!=)!(?!=)", expression):
                return "cel"
        elif op in expression:
            return "cel"

    return "simple"


def _model_io_condition_type(condition: ToolCondition) -> str:
    """Return the condition type to persist for a model I/O condition.

    Model I/O conditions default to ``simple`` when the YAML omits
    ``condition_type``. The simple evaluator raises on CEL syntax, and a
    mis-typed deny rule then fails closed, so upgrade such a condition to
    ``cel`` instead of storing one that can never evaluate. This mirrors
    :meth:`PolicyApplier._apply_tool_conditions`; it also catches forms the
    simple parser rejects that ``_detect_condition_type`` does not know, such
    as a parenthesised comparison or a bare fact.

    Args:
        condition: Condition parsed from the policy document.

    Returns:
        ``"cel"`` or ``"simple"``.
    """
    from preloop.services.policy_evaluator import is_simple_expression

    explicit_raw: Any = condition.condition_type
    if hasattr(explicit_raw, "value"):
        explicit_raw = explicit_raw.value
    explicit = str(explicit_raw or "simple")

    if explicit == "cel":
        return "cel"
    if _detect_condition_type(condition.expression) == "cel":
        return "cel"
    if not is_simple_expression(condition.expression):
        return "cel"
    return explicit


def _get_cel_validation_service() -> Any:
    """Resolve optional CEL validation through the canonical plugin registry."""
    from preloop.plugins.base import get_plugin_manager

    return get_plugin_manager().get_service("cel_validation_service")


def _validate_cel_expressions_in_policy(
    policy: "PolicyDocument",
) -> List["PolicyValidationError"]:
    """Validate all CEL expressions in a policy document.

    This function checks all CEL expressions in tool conditions for syntax errors.
    It's called during policy loading to catch errors early.

    Args:
        policy: The policy document to validate.

    Returns:
        List of validation errors for invalid CEL expressions.
    """
    errors: List[PolicyValidationError] = []

    # Get the CEL validation service (if available)
    cel_service = _get_cel_validation_service()
    if cel_service is None:
        # CEL validation plugin not available, skip validation
        return errors

    if policy.model_io:
        for rule_idx, rule in enumerate(policy.model_io):
            for cond_idx, condition in enumerate(rule.conditions or []):
                condition_type = condition.condition_type
                if isinstance(condition_type, str):
                    is_cel = condition_type == "cel"
                else:
                    is_cel = condition_type.value == "cel"
                if not is_cel:
                    detected_type = _detect_condition_type(condition.expression)
                    is_cel = detected_type == "cel"
                if not is_cel:
                    continue
                is_valid, error_message = cel_service.validate_cel_expression(
                    condition.expression
                )
                if not is_valid:
                    errors.append(
                        PolicyValidationError(
                            path=(
                                f"$.model_io[{rule_idx}].conditions"
                                f"[{cond_idx}].expression"
                            ),
                            message=f"Invalid CEL expression: {error_message}",
                            value=condition.expression,
                        )
                    )

    if not policy.tools:
        return errors

    for tool_idx, tool in enumerate(policy.tools):
        if not tool.conditions:
            continue

        for cond_idx, condition in enumerate(tool.conditions):
            # Only validate CEL expressions
            # Check both explicit 'cel' type and auto-detected type
            condition_type = condition.condition_type
            if isinstance(condition_type, str):
                is_cel = condition_type == "cel"
            else:
                is_cel = condition_type.value == "cel"

            # Also check if expression uses CEL functions even if marked as simple
            if not is_cel:
                detected_type = _detect_condition_type(condition.expression)
                is_cel = detected_type == "cel"

            if not is_cel:
                continue

            # Validate the CEL expression
            is_valid, error_message = cel_service.validate_cel_expression(
                condition.expression
            )

            if not is_valid:
                errors.append(
                    PolicyValidationError(
                        path=f"$.tools[{tool_idx}].conditions[{cond_idx}].expression",
                        message=f"Invalid CEL expression: {error_message}",
                        value=condition.expression,
                    )
                )

    return errors


logger = logging.getLogger(__name__)


class PolicyLoadError(Exception):
    """Exception raised when policy loading fails."""

    def __init__(
        self, message: str, errors: Optional[List[PolicyValidationError]] = None
    ):
        super().__init__(message)
        self.errors = errors or []


def load_policy_from_string(
    content: str,
    format: str = "yaml",
) -> Tuple[Optional[PolicyDocument], PolicyValidationResult]:
    """Load a policy document from a string.

    Args:
        content: The policy content as a string.
        format: Format of the content ('yaml' or 'json').

    Returns:
        Tuple of (PolicyDocument or None, PolicyValidationResult).
        If validation fails, PolicyDocument will be None.
    """
    errors: List[PolicyValidationError] = []
    warnings: List[str] = []
    if re.search(r"\$\{[^{}]+\}", content):
        warnings.append(
            "Unresolved ${...} variable references are preserved literally. "
            "Use 'preloop policy apply' to resolve them from your local environment."
        )

    # Parse the content
    try:
        if format.lower() == "json":
            data = json.loads(content)
        else:
            data = load_policy_yaml(content)
    except json.JSONDecodeError as e:
        errors.append(
            PolicyValidationError(
                path="$",
                message=f"Invalid JSON: {e.msg} at line {e.lineno}, column {e.colno}",
                value=None,
            )
        )
        return None, PolicyValidationResult(
            is_valid=False, errors=errors, warnings=warnings
        )
    except yaml.YAMLError as e:
        error_msg = str(e)
        if hasattr(e, "problem_mark"):
            mark = e.problem_mark
            error_msg = (
                f"Invalid YAML at line {mark.line + 1}, "
                f"column {mark.column + 1}: {e.problem}"
            )
        errors.append(
            PolicyValidationError(
                path="$",
                message=error_msg,
                value=None,
            )
        )
        return None, PolicyValidationResult(
            is_valid=False, errors=errors, warnings=warnings
        )

    if data is None:
        errors.append(
            PolicyValidationError(
                path="$",
                message="Empty policy document",
                value=None,
            )
        )
        return None, PolicyValidationResult(
            is_valid=False, errors=errors, warnings=warnings
        )

    # Validate against schema
    try:
        policy = PolicyDocument.model_validate(data)
    except ValidationError as e:
        for error in e.errors(include_input=False, include_url=False):
            path = ".".join(str(loc) for loc in error["loc"])
            errors.append(
                PolicyValidationError(
                    path=f"$.{path}" if path else "$",
                    message=error["msg"],
                    error_code=error["type"]
                    if error["type"] == "approval_route_conflict"
                    else "policy_invalid",
                )
            )
        return None, PolicyValidationResult(
            is_valid=False, errors=errors, warnings=warnings
        )

    # Add warnings for deprecated or unusual configurations
    if policy.tools:
        for tool in policy.tools:
            requires_approval = any(
                condition.action == ConditionAction.REQUIRE_APPROVAL
                and not condition.approval_workflow
                for condition in (tool.conditions or [])
            )
            if requires_approval and not tool.approval_workflow:
                warnings.append(
                    f"Tool '{tool.name}' has a 'require_approval' condition but no "
                    "approval_route set. It uses the account default route; without one the call is blocked."
                )

    if policy.model_io:
        for rule in policy.model_io:
            has_require = any(
                (
                    condition.action == ConditionAction.REQUIRE_APPROVAL
                    or condition.action == "require_approval"
                )
                for condition in (rule.conditions or [])
            )
            if has_require and not rule.approval_workflow:
                warnings.append(
                    f"model_io rule '{rule.id}' has require_approval but no "
                    "approval_route set."
                )

    # Add warnings for AI-driven policies with escalate behavior but no escalation_workflow
    if policy.approval_workflows:
        for ap in policy.approval_workflows:
            if (
                ap.approval_type == "ai_driven"
                and ap.ai_fallback_behavior == "escalate"
                and not ap.escalation_workflow
            ):
                warnings.append(
                    f"AI-driven policy '{ap.name}' has fallback_behavior='escalate' "
                    "but no escalation_route specified. Requests will fail to escalate "
                    "when AI confidence is below threshold."
                )

    # Validate CEL expressions if the CEL validation plugin is available
    cel_errors = _validate_cel_expressions_in_policy(policy)
    if cel_errors:
        errors.extend(cel_errors)
        return None, PolicyValidationResult(
            is_valid=False, errors=errors, warnings=warnings
        )

    return policy, PolicyValidationResult(is_valid=True, errors=[], warnings=warnings)


def load_policy_from_file(
    file_path: str,
) -> Tuple[Optional[PolicyDocument], PolicyValidationResult]:
    """Load a policy document from a file.

    Args:
        file_path: Path to the policy file.

    Returns:
        Tuple of (PolicyDocument or None, PolicyValidationResult).

    Raises:
        PolicyLoadError: If the file cannot be read.
    """
    if not os.path.exists(file_path):
        return None, PolicyValidationResult(
            is_valid=False,
            errors=[
                PolicyValidationError(
                    path="$",
                    message=f"File not found: {file_path}",
                    value=None,
                )
            ],
        )

    # Determine format from extension
    ext = os.path.splitext(file_path)[1].lower()
    if ext in [".json"]:
        format = "json"
    elif ext in [".yaml", ".yml"]:
        format = "yaml"
    else:
        format = "yaml"  # Default to YAML

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
    except IOError as e:
        return None, PolicyValidationResult(
            is_valid=False,
            errors=[
                PolicyValidationError(
                    path="$",
                    message=f"Failed to read file: {e}",
                    value=None,
                )
            ],
        )

    return load_policy_from_string(content, format=format)


def export_policy_to_yaml(
    policy: PolicyDocument,
    account_name: Optional[str] = None,
    include_mcp_servers: bool = True,
) -> str:
    """Export a policy document to YAML string.

    Args:
        policy: The policy document to export.
        account_name: Optional account name for header comment.
        include_mcp_servers: Whether MCP servers were included (affects header comment).

    Returns:
        YAML string representation with header comments.
    """
    from datetime import datetime, timezone

    # Convert to dict, excluding None values for cleaner output
    # mode='json' ensures enums are serialized as their values, not Python objects
    data = policy.model_dump(exclude_none=True, mode="json", context="policy_export")

    # Use safe_dump to avoid Python-specific YAML tags
    yaml_content = yaml.safe_dump(
        data,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        width=120,
    )

    # Build header comment
    header_lines = [
        "# Preloop Policy Export",
        f"# Exported at: {datetime.now(timezone.utc).isoformat()}",
    ]

    if account_name:
        header_lines.append(f"# Account: {account_name}")

    header_lines.append("#")

    if include_mcp_servers:
        header_lines.extend(
            [
                "# NOTE: MCP server credentials have been redacted for security.",
                "# Configure auth_config before importing.",
            ]
        )
    else:
        header_lines.extend(
            [
                "# NOTE: MCP server definitions were excluded from this export.",
                "# Add mcp_servers section if needed.",
            ]
        )

    header_lines.append("")  # Empty line before content

    header = "\n".join(header_lines)
    return header + yaml_content


def export_policy_to_json(policy: PolicyDocument, indent: int = 2) -> str:
    """Export a policy document to JSON string.

    Args:
        policy: The policy document to export.
        indent: Indentation level for pretty printing.

    Returns:
        JSON string representation.
    """
    return policy.model_dump_json(
        exclude_none=True, indent=indent, context="policy_export"
    )


def compute_policy_diff(
    current: PolicyDocument,
    incoming: PolicyDocument,
    *,
    include_tool_removals: bool = True,
) -> PolicyDiffResult:
    """Compute the diff between two policy documents.

    Args:
        current: The current/existing policy.
        incoming: The incoming/new policy.
        include_tool_removals: Include configurations removed by explicit pruning.

    Returns:
        PolicyDiffResult with list of changes.
    """
    changes: List[PolicyDiffItem] = []

    # Helper to compare lists by name
    def diff_named_lists(
        path: str,
        current_items: Optional[List[Any]],
        incoming_items: Optional[List[Any]],
        name_field: str = "name",
        *,
        replace: bool = True,
    ) -> None:
        def item_path(item: Any) -> str:
            name = getattr(item, name_field)
            if path == "$.tools":
                return f"{path}[name={name},source={item.source}]"
            return f"{path}[name={name}]"

        current_map = {item_path(item): item for item in current_items or []}
        incoming_map = {item_path(item): item for item in incoming_items or []}

        # Removed items
        for name in (set(current_map) - set(incoming_map)) if replace else ():
            changes.append(
                PolicyDiffItem(
                    path=name,
                    operation="remove",
                    old_value=current_map[name].model_dump(exclude_none=True),
                    new_value=None,
                )
            )

        # Added items
        for name in set(incoming_map.keys()) - set(current_map.keys()):
            changes.append(
                PolicyDiffItem(
                    path=name,
                    operation="add",
                    old_value=None,
                    new_value=incoming_map[name].model_dump(exclude_none=True),
                )
            )

        # Modified items
        for name in set(current_map.keys()) & set(incoming_map.keys()):
            current_dict = current_map[name].model_dump(exclude_none=True)
            incoming_dict = incoming_map[name].model_dump(exclude_none=True)
            if current_dict != incoming_dict:
                changes.append(
                    PolicyDiffItem(
                        path=name,
                        operation="modify",
                        old_value=current_dict,
                        new_value=incoming_dict,
                    )
                )

    # Compare metadata
    if current.metadata.model_dump(exclude_none=True) != incoming.metadata.model_dump(
        exclude_none=True
    ):
        changes.append(
            PolicyDiffItem(
                path="$.metadata",
                operation="modify",
                old_value=current.metadata.model_dump(exclude_none=True),
                new_value=incoming.metadata.model_dump(exclude_none=True),
            )
        )

    # These sections upsert named entries; import never deletes unlisted entries.
    # Omitted, null, and empty lists therefore all preserve existing items.
    # Compare MCP servers
    diff_named_lists(
        "$.mcp_servers", current.mcp_servers, incoming.mcp_servers, replace=False
    )

    diff_named_lists(
        "$.tool_sets",
        current.tool_sets,
        incoming.tool_sets,
        name_field="slug",
        replace=False,
    )

    # Compare approval workflows
    diff_named_lists(
        "$.approval_workflows",
        current.approval_workflows,
        incoming.approval_workflows,
        replace=False,
    )

    # Compare tools
    diff_named_lists(
        "$.tools", current.tools, incoming.tools, replace=include_tool_removals
    )
    diff_named_lists(
        "$.access_rules",
        current.access_rules,
        current.access_rules
        if incoming.access_rules is None
        else incoming.access_rules,
    )
    diff_named_lists(
        "$.resource_shares",
        current.resource_shares,
        current.resource_shares
        if incoming.resource_shares is None
        else incoming.resource_shares,
        name_field="id",
    )
    if (
        incoming.access_rule_mode is not None
        and current.access_rule_mode != incoming.access_rule_mode
    ):
        changes.append(
            PolicyDiffItem(
                path="$.access_rule_mode",
                operation="modify",
                old_value=current.access_rule_mode,
                new_value=incoming.access_rule_mode,
            )
        )

    if (
        incoming.resource_access is not None
        and current.resource_access != incoming.resource_access
    ):
        changes.append(
            PolicyDiffItem(
                path="$.resource_access",
                operation="modify",
                old_value=[
                    item.model_dump(mode="json")
                    for item in current.resource_access or []
                ],
                new_value=[
                    item.model_dump(mode="json")
                    for item in incoming.resource_access or []
                ],
            )
        )

    # Compare model I/O rules by id
    def _model_io_name(item: Any) -> str:
        return item.id

    current_map = {_model_io_name(item): item for item in (current.model_io or [])}
    # Import preserves existing model I/O rules when the section is omitted.
    # Only an explicit list (including []) replaces it; preview the same plan.
    incoming_model_io = (
        current.model_io if incoming.model_io is None else incoming.model_io
    )
    incoming_map = {_model_io_name(item): item for item in (incoming_model_io or [])}
    for name in set(current_map.keys()) - set(incoming_map.keys()):
        changes.append(
            PolicyDiffItem(
                path=f"$.model_io[id={name}]",
                operation="remove",
                old_value=current_map[name].model_dump(exclude_none=True),
                new_value=None,
            )
        )
    for name in set(incoming_map.keys()) - set(current_map.keys()):
        changes.append(
            PolicyDiffItem(
                path=f"$.model_io[id={name}]",
                operation="add",
                old_value=None,
                new_value=incoming_map[name].model_dump(exclude_none=True),
            )
        )
    for name in set(current_map.keys()) & set(incoming_map.keys()):
        current_dict = current_map[name].model_dump(exclude_none=True)
        incoming_dict = incoming_map[name].model_dump(exclude_none=True)
        if current_dict != incoming_dict:
            changes.append(
                PolicyDiffItem(
                    path=f"$.model_io[id={name}]",
                    operation="modify",
                    old_value=current_dict,
                    new_value=incoming_dict,
                )
            )

    # Compare the sensitive_data block as one unit
    current_sensitive = (
        current.sensitive_data.model_dump(exclude_none=True)
        if current.sensitive_data
        else {}
    )
    incoming_sensitive = (
        incoming.sensitive_data.model_dump(exclude_none=True)
        if incoming.sensitive_data
        else current_sensitive
    )
    if current_sensitive != incoming_sensitive:
        if not incoming_sensitive:
            operation = "remove"
        elif not current_sensitive:
            operation = "add"
        else:
            operation = "modify"
        changes.append(
            PolicyDiffItem(
                path="$.sensitive_data",
                operation=operation,
                old_value=current_sensitive or None,
                new_value=incoming_sensitive or None,
            )
        )

    # Compare defaults
    current_defaults = (
        current.defaults.model_dump(exclude_none=True) if current.defaults else {}
    )
    incoming_defaults = (
        incoming.defaults.model_dump(exclude_none=True)
        if incoming.defaults is not None
        else current_defaults
    )
    if current_defaults != incoming_defaults:
        changes.append(
            PolicyDiffItem(
                path="$.defaults",
                operation="modify" if current_defaults else "add",
                old_value=current_defaults or None,
                new_value=incoming_defaults or None,
            )
        )

    # Generate summary
    add_count = sum(1 for c in changes if c.operation == "add")
    remove_count = sum(1 for c in changes if c.operation == "remove")
    modify_count = sum(1 for c in changes if c.operation == "modify")

    summary_parts = []
    if add_count:
        summary_parts.append(f"{add_count} addition(s)")
    if remove_count:
        summary_parts.append(f"{remove_count} removal(s)")
    if modify_count:
        summary_parts.append(f"{modify_count} modification(s)")

    summary = ", ".join(summary_parts) if summary_parts else "No changes"

    return PolicyDiffResult(
        has_changes=len(changes) > 0,
        changes=changes,
        summary=summary,
    )


class MissingServerError:
    """Details about a missing MCP server reference."""

    def __init__(self, tool_name: str, server_name: str, suggestion: str):
        self.tool_name = tool_name
        self.server_name = server_name
        self.suggestion = suggestion

    def to_message(self) -> str:
        """Format as a user-friendly error message."""
        return (
            f"Tool '{self.tool_name}' references MCP server '{self.server_name}' "
            f"which is not configured. {self.suggestion}"
        )


class MissingWorkflowError:
    """Details about a missing approval workflow reference."""

    def __init__(self, tool_name: str, workflow_name: str, suggestion: str):
        self.tool_name = tool_name
        self.workflow_name = workflow_name
        self.suggestion = suggestion

    def to_message(self) -> str:
        """Format as a user-friendly error message."""
        return (
            f"Tool '{self.tool_name}' references approval route '{self.workflow_name}' "
            f"which is not defined. {self.suggestion}"
        )


def invalid_default_settings(
    defaults: DefaultsDefinition,
    available_workflows: Optional[set[str]] = None,
) -> List[str]:
    """Return invalid defaults, using the same check for validate and apply.

    Args:
        defaults: Account-level defaults to check.
        available_workflows: Resolvable workflow names, when known.

    Returns:
        Errors naming each field that cannot be enforced.
    """
    errors: List[str] = []
    workflow = defaults.default_approval_workflow
    if (
        defaults.unknown_tools == "require_approval"
        or defaults.require_approval_for_new_tools
    ) and not workflow:
        errors.append(
            "defaults.default_approval_route is required when "
            "defaults.unknown_tools=require_approval or defaults.require_approval_for_new_tools=true"
        )
    if (
        workflow
        and available_workflows is not None
        and workflow not in available_workflows
    ):
        errors.append(f"defaults.default_approval_route='{workflow}' does not exist")
    return errors


def policy_write_conflict(error: BaseException) -> bool:
    """Identify lock contention, deadlock and serialization failures."""
    return isinstance(error, DBAPIError) and postgres_sqlstate(error) in {
        "55P03",
        "40P01",
        "40001",
    }


class PolicyApplier:
    """Apply a policy document to the database.

    This class handles the creation and update of database entities
    based on a policy document.
    """

    def __init__(
        self,
        db: Session,
        account_id: Union[str, UUID],
        actor_id: Optional[Union[str, UUID]] = None,
        restoring: bool = False,
        viewer: Any = None,
    ) -> None:
        """Initialize the policy applier.

        Args:
            db: SQLAlchemy database session.
            account_id: The account ID to apply the policy to.
            actor_id: The person applying it.
            viewer: Signed-in member allowed to reference their personal routes.
            restoring: The document is a stored snapshot with its credentials,
                so a channel is restored exactly instead of keeping values the
                document leaves out.
        """
        from preloop.services.runner_mcp import personal_id

        self.restoring = restoring
        member = personal_id(viewer)
        self.private_owner = (
            member
            if member
            and str(member) == str(actor_id)
            and str(viewer.account_id) == str(account_id)
            and not restoring
            else None
        )
        self.db = db
        self.account_id = str(account_id)
        self.actor_id = str(actor_id) if actor_id is not None else None
        self._resolved_workflows: Dict[str, Dict[str, Any]] = {}

        # Track created entities for rollback and reporting
        self._result = PolicyImportResult(
            success=False,
            policy_name="",
        )

        # Caches for lookups
        self._mcp_server_map: Dict[str, UUID] = {}
        self._rest_api_applied = False
        self._policy_map: Dict[str, UUID] = {}

        # Track skipped tools for reporting
        self._skipped_tools: List[str] = []

    def apply(
        self,
        policy: PolicyDocument,
        dry_run: bool = False,
        resolve_env: bool = False,
        skip_missing_servers: bool = False,
        prune: bool = False,
        commit: bool = True,
    ) -> PolicyImportResult:
        """Apply a policy document to the database.

        Args:
            policy: The policy document to apply.
            dry_run: If True, validate only without making changes.
            commit: Leave the transaction to the caller when False.
            resolve_env: Accepted for compatibility; references remain literal.
            skip_missing_servers: If True, skip tools that reference missing
                MCP servers instead of failing. Skipped tools are reported
                in warnings.

        Returns:
            PolicyImportResult with details of what was created/updated.
        """
        self._result.policy_name = policy.metadata.name
        self._skipped_tools = []

        try:
            if not dry_run:
                # Match proposal review's account-first lock order. No tool or
                # workflow write may precede the lock on the account defaults.
                from preloop.models.crud import crud_account

                crud_account.lock_for_update(self.db, account_id=self.account_id)
            policy = self._resolve_server_labels(policy)
            if policy.tool_sets:
                from preloop.models.crud import tool_sets

                stored = {
                    row["slug"]: PolicyToolSet.model_validate(row)
                    for row in tool_sets.export_policy_sets(
                        self.db, UUID(self.account_id)
                    )
                }
                # No-op tool sets in an export or snapshot require no write authority.
                changed = [
                    item for item in policy.tool_sets if stored.get(item.slug) != item
                ]
                policy = policy.model_copy(update={"tool_sets": changed})
            # Pre-validation phase: check all references before making changes
            validation_errors = self._validate_references(policy, skip_missing_servers)
            if validation_errors:
                for error in validation_errors:
                    self._result.errors.append(error)
                return self._result

            if (
                policy.access_rules is not None
                or policy.access_rule_mode is not None
                or policy.resource_access is not None
            ):
                from preloop.models.crud.access_rule import validate_policy_section

                validate_policy_section(
                    self.db,
                    UUID(self.account_id),
                    policy.access_rules,
                    policy.access_rule_mode,
                    policy.resource_access,
                )

            if policy.resource_shares is not None:
                from preloop.models.crud.resource_share import (
                    validate_policy_section as validate_shares,
                )

                validate_shares(
                    self.db,
                    UUID(self.account_id),
                    UUID(self.actor_id) if self.actor_id else None,
                    policy.resource_shares,
                )

            # Resolve and authorize every workflow before mutating any policy object.
            self._prepare_approval_workflows(policy)

            # Apply in order: servers, policies, tools, defaults
            if policy.mcp_servers:
                self._apply_mcp_servers(policy.mcp_servers, dry_run)

            if policy.tool_sets and not dry_run:
                from preloop.models.crud import tool_sets

                tool_sets.apply_policy_sets(
                    self.db,
                    UUID(self.account_id),
                    UUID(self.actor_id) if self.actor_id else None,
                    policy.tool_sets,
                    private_owner=self.private_owner,
                )

            if policy.approval_workflows:
                self._apply_approval_workflows(policy.approval_workflows, dry_run)

            kept = set()
            if policy.tools:
                kept = self._apply_tools(policy.tools, dry_run, skip_missing_servers)

            if prune:
                from preloop.models.crud.tool_configuration import prune_policy_tools

                self._result.tools_removed = prune_policy_tools(
                    self.db, self.account_id, kept, dry_run=dry_run
                )

            if policy.model_io is not None:
                self._apply_model_io(policy.model_io, dry_run)

            if policy.sensitive_data is not None:
                self._apply_sensitive_data(policy.sensitive_data, dry_run)

            if policy.defaults and not self._apply_defaults(policy.defaults, dry_run):
                return self._result

            if not dry_run and (
                policy.access_rules is not None
                or policy.access_rule_mode is not None
                or policy.resource_access is not None
            ):
                from preloop.models.crud.access_rule import apply_policy_section

                apply_policy_section(
                    self.db,
                    UUID(self.account_id),
                    UUID(self.actor_id) if self.actor_id else None,
                    policy.access_rules,
                    policy.access_rule_mode,
                    policy.resource_access,
                )

            if not dry_run and policy.resource_shares is not None:
                from preloop.models.crud.resource_share import (
                    apply_policy_section as apply_shares,
                )

                apply_shares(
                    self.db,
                    UUID(self.account_id),
                    UUID(self.actor_id),
                    policy.resource_shares,
                )

            if not dry_run and commit:
                self.db.commit()
                if self._rest_api_applied:
                    # Imported operations are tools at once, without a scan.
                    from preloop.services.mcp_tool_collisions import (
                        recompute_shadowing,
                    )

                    recompute_shadowing(self.db, self.account_id)

            self._result.success = True
            self._result.tools_skipped = len(self._skipped_tools)

        except Exception as e:
            if policy_write_conflict(e):
                raise
            logger.error(f"Failed to apply policy: {type(e).__name__}")
            self._result.errors.append(str(e))
            if not dry_run:
                self.db.rollback()

        return self._result

    def _permitted_server(self, server: Any) -> bool:
        """Scope policy references before name resolution or suggestions."""
        from preloop.services.runner_mcp import private

        return not private(server) or bool(
            self.private_owner and server.owner_user_id == self.private_owner
        )

    def _resolve_server_labels(self, policy: PolicyDocument) -> PolicyDocument:
        """Resolve local server IDs in exports, retaining portable names on import."""
        from preloop.models.crud import crud_mcp_server

        if not any(
            item.server_id
            for item in [*(policy.tools or []), *(policy.mcp_servers or [])]
        ):
            return policy
        rows = crud_mcp_server.get_all_by_account(self.db, account_id=self.account_id)
        names = {
            server.id: server.name for server in rows if self._permitted_server(server)
        }
        if self.restoring:
            ids = {
                item.server_id
                for item in [*(policy.tools or []), *(policy.mcp_servers or [])]
            }
            from preloop.services.runner_mcp import private

            if any(server.id in ids and private(server) for server in rows):
                raise ValueError("This version includes an unavailable server.")
        updates = {}
        if policy.mcp_servers:
            updates["mcp_servers"] = [
                server.model_copy(update={"name": names[server.server_id]})
                if server.server_id in names
                else server
                for server in policy.mcp_servers
            ]
        if policy.tools:
            updates["tools"] = [
                tool.model_copy(update={"source": names[tool.server_id]})
                if tool.server_id in names
                else tool
                for tool in policy.tools
            ]
        return policy.model_copy(update=updates)

    def _validate_references(
        self,
        policy: PolicyDocument,
        skip_missing_servers: bool = False,
    ) -> List[str]:
        """Validate all server and policy references before applying.

        This pre-check phase validates that:
        1. All MCP server references can be resolved (either defined in the
           policy file or already configured in the account)
        2. All approval workflow references can be resolved (either defined
           in the policy file or already configured in the account)
        3. ``sensitive_data`` tool scopes only name servers that resolve the
           same way, or the ``preloop-mcp`` pseudo server of builtin tools

        Args:
            policy: The policy document to validate.
            skip_missing_servers: If True, don't error on missing servers.
                Tools that use one are skipped during apply; a
                ``sensitive_data`` scope that names one is kept. Both are
                reported as warnings.

        Returns:
            List of error messages. Empty list if validation passes.
        """
        from preloop.models.crud import crud_approval_workflow, crud_mcp_server

        from preloop.models.schemas.grant_introspection import IntrospectionConfig
        from .schema import references_grant

        errors: List[str] = []

        # Build set of servers defined in the policy file
        policy_servers = set()
        if policy.mcp_servers:
            policy_servers = {server.name.lower() for server in policy.mcp_servers}

        # Build set of policies defined in the policy file
        policy_approval_workflows = set()
        if policy.approval_workflows:
            policy_approval_workflows = {p.name for p in policy.approval_workflows}

        # Get existing servers from the database
        existing_servers = crud_mcp_server.get_active_by_account(
            self.db, account_id=self.account_id
        )
        existing_servers = [s for s in existing_servers if self._permitted_server(s)]
        server_auth_configs = {s.name.lower(): s.auth_config for s in existing_servers}
        server_auth_configs.update(
            {s.name.lower(): s.auth_config for s in policy.mcp_servers or []}
        )
        existing_server_names = {s.name.lower() for s in existing_servers}
        all_available_servers = policy_servers | existing_server_names

        if policy.tool_sets:
            from preloop.models.crud import crud_user, tool_sets

            actor = (
                crud_user.get(self.db, id=self.actor_id, account_id=self.account_id)
                if self.actor_id
                else None
            )
            if actor is None or not tool_sets.can_manage(self.db, actor):
                errors.append("Account administrator required to import tool sets")
            servers = crud_mcp_server.get_all_by_account(
                self.db, account_id=self.account_id
            )
            server_names = {s.name for s in servers if self._permitted_server(s)} | {
                s.name for s in policy.mcp_servers or []
            }
            for item in policy.tool_sets:
                for reference in [*item.members, *item.rules]:
                    if (
                        reference.server is not None
                        and reference.server not in server_names
                    ):
                        errors.append(
                            f"Unknown server '{reference.server}' in tool set '{item.slug}'"
                        )

        # Get existing policies from the database
        existing_workflow_names = crud_approval_workflow.get_names_by_account(
            self.db, account_id=self.account_id
        )
        all_available_workflows = policy_approval_workflows | existing_workflow_names

        # Validate tool references
        if policy.tools:
            missing_servers: List[MissingServerError] = []
            missing_workflows: List[MissingWorkflowError] = []

            for tool in policy.tools:
                # Check MCP server references
                source_lower = tool.source.lower()
                if any(
                    references_grant(condition.expression)
                    for condition in tool.conditions or []
                ):
                    auth = server_auth_configs.get(source_lower) or {}
                    try:
                        IntrospectionConfig.model_validate(auth.get("introspection"))
                    except ValidationError:
                        errors.append(
                            f"Tool '{tool.name}' uses grant bindings but its named "
                            f"MCP server '{tool.source}' has no valid introspection configuration"
                        )
                if not is_known_tool_source(source_lower):
                    # It's a custom MCP server name reference
                    if source_lower not in all_available_servers:
                        suggestion = self._get_server_suggestion(
                            tool.source, all_available_servers
                        )
                        missing_servers.append(
                            MissingServerError(
                                tool_name=tool.name,
                                server_name=tool.source,
                                suggestion=suggestion,
                            )
                        )

                for condition in tool.conditions or []:
                    if (
                        condition.approval_workflow
                        and condition.approval_workflow not in all_available_workflows
                    ):
                        errors.append(
                            f"Unknown approval route '{condition.approval_workflow}'"
                        )
                # Check approval workflow references
                if tool.approval_workflow:
                    if tool.approval_workflow not in all_available_workflows:
                        suggestion = self._get_workflow_suggestion(
                            tool.approval_workflow, all_available_workflows
                        )
                        missing_workflows.append(
                            MissingWorkflowError(
                                tool_name=tool.name,
                                workflow_name=tool.approval_workflow,
                                suggestion=suggestion,
                            )
                        )

            # Handle missing servers
            if missing_servers:
                if skip_missing_servers:
                    # Add warnings instead of errors
                    for missing in missing_servers:
                        self._result.warnings.append(
                            f"Skipping tool '{missing.tool_name}': "
                            f"MCP server '{missing.server_name}' is not configured. "
                            f"Configure the server first to enable this tool."
                        )
                        self._skipped_tools.append(missing.tool_name)
                else:
                    # Add errors
                    for missing in missing_servers:
                        errors.append(missing.to_message())

            # Missing policies are always errors (can't be skipped)
            for missing in missing_workflows:
                errors.append(missing.to_message())

        if policy.model_io:
            for rule in policy.model_io:
                if rule.approval_workflow:
                    if rule.approval_workflow not in all_available_workflows:
                        suggestion = self._get_workflow_suggestion(
                            rule.approval_workflow, all_available_workflows
                        )
                        errors.append(
                            f"model_io rule '{rule.id}' references approval "
                            f"route '{rule.approval_workflow}' which is "
                            f"not defined. {suggestion}"
                        )

        if policy.sensitive_data is not None:
            for sensitive_rule in policy.sensitive_data.rules:
                if (
                    sensitive_rule.approval_workflow
                    and sensitive_rule.approval_workflow not in all_available_workflows
                ):
                    suggestion = self._get_workflow_suggestion(
                        sensitive_rule.approval_workflow, all_available_workflows
                    )
                    errors.append(
                        f"sensitive_data rule '{sensitive_rule.id}' references "
                        f"approval route '{sensitive_rule.approval_workflow}' "
                        f"which is not defined. {suggestion}"
                    )

            from preloop.services.sensitive_data.restore_warnings import (
                restore_warnings,
            )

            self._result.warnings.extend(
                restore_warnings(self.db, self.account_id, policy.sensitive_data)
            )
            # Missing servers are errors unless the caller skips them, as for
            # tools. Skipping keeps the entry: it matches once a server with
            # that name is configured.
            unknown_scope_servers = self._unknown_scope_servers(
                policy.sensitive_data, all_available_servers
            )
            if skip_missing_servers:
                self._result.warnings.extend(unknown_scope_servers)
            else:
                errors.extend(unknown_scope_servers)

        if policy.sensitive_data is not None and policy.model_io is None:
            # The block replaces the stored one while the stored model_io
            # rules stay. A rule that scans a custom type the new block no
            # longer declares would silently stop detecting and break export.
            errors.extend(self._stored_model_io_type_conflicts(policy.sensitive_data))

        from preloop.services.classifier_detector.validation import (
            check_policy_classifiers,
        )

        classifier_check = check_policy_classifiers(self.db, self.account_id, policy)
        errors.extend(
            f"{error.path}: {error.message}" for error in classifier_check.errors
        )
        self._result.warnings.extend(classifier_check.warnings)

        if policy.defaults:
            errors.extend(
                invalid_default_settings(policy.defaults, all_available_workflows)
            )

        # Validate escalation_workflow references on approval workflows
        for workflow in policy.approval_workflows or []:
            if (
                workflow.escalation_workflow
                and workflow.escalation_workflow not in all_available_workflows
            ):
                suggestion = self._get_workflow_suggestion(
                    workflow.escalation_workflow, all_available_workflows
                )
                errors.append(
                    f"Approval route '{workflow.name}' references escalation "
                    f"route '{workflow.escalation_workflow}' which is not "
                    f"defined. {suggestion}"
                )

        return errors

    def _stored_model_io_type_conflicts(self, block: SensitiveDataConfig) -> List[str]:
        """Stored model_io rules whose PII types the new block does not declare."""
        from preloop.services.model_content_policy import load_model_io_rules
        from preloop.services.policy.schema import PIIDetectorConfig

        known = set(block.known_types())
        conflicts: List[str] = []
        for rule in load_model_io_rules(self.db, self.account_id):
            detectors = rule.detectors
            if detectors is None or not isinstance(detectors.pii, PIIDetectorConfig):
                continue
            missing = [item for item in detectors.pii.types if item not in known]
            if missing:
                conflicts.append(
                    f"Stored model_io rule '{rule.id}' scans types {missing} that "
                    "the new sensitive_data block does not declare. Keep those "
                    "custom patterns or keyword lists, or import the model_io "
                    "rules in the same policy."
                )
        return conflicts

    def _unknown_scope_servers(
        self, block: SensitiveDataConfig, available_servers: set[str]
    ) -> List[str]:
        """Tool-path scopes that name an MCP server the account does not have.

        A scope matches on the called server's name: a server the account
        can call, including one another account shares with it (hook H3),
        or the ``preloop-mcp`` pseudo server of builtin tools. Any other
        name never matches, so a deny rule or a reference_only entry scoped
        to it applies to no call. Model targets ignore ``scope.servers``.

        Args:
            block: The policy's ``sensitive_data`` block.
            available_servers: Lowercased server names from the policy file
                and the account.

        Returns:
            One message per unknown server name.
        """
        from preloop.models.crud import crud_mcp_server
        from preloop.services.mcp_config_service import DEFAULT_TOOL_SERVER

        known = available_servers | {DEFAULT_TOOL_SERVER}
        scoped: List[Tuple[str, SensitiveDataScope]] = [
            (f"sensitive_data rule '{rule.id}'", rule.scope)
            for rule in block.rules
            if rule.has_tool_target()
        ]
        scoped += [
            (f"sensitive_data reference_only entry '{entry.id}'", entry.scope)
            for entry in block.reference_only
        ]
        unknown = [
            (owner, server_name)
            for owner, scope in scoped
            for server_name in scope.servers
            if server_name.lower() not in known
        ]
        if unknown:
            # Tool calls also reach the servers shared with this account.
            known |= {
                server.name.lower()
                for server in crud_mcp_server.get_active_visible_by_account(
                    self.db, account_id=self.account_id
                )
                if self._permitted_server(server)
            }
        messages: List[str] = []
        for owner, server_name in unknown:
            if server_name.lower() in known:
                continue
            suggestion = self._get_server_suggestion(server_name, known)
            messages.append(
                f"{owner} is scoped to MCP server '{server_name}', which is "
                "not configured, so it matches no call until a server with "
                f"that name exists. {suggestion}"
            )
        return messages

    def _get_server_suggestion(self, server_name: str, available_servers: set) -> str:
        """Generate a helpful suggestion for missing server references.

        Args:
            server_name: The missing server name.
            available_servers: Set of available server names.

        Returns:
            A suggestion string for how to fix the issue.
        """
        if available_servers:
            available_list = ", ".join(sorted(available_servers))
            return (
                f"Either add the server to your policy file under 'mcp_servers', "
                f"or configure it in the console first. "
                f"Available servers: [{available_list}]"
            )
        return (
            "Add the server to your policy file under 'mcp_servers', "
            "or configure it in the console first."
        )

    def _get_workflow_suggestion(
        self, workflow_name: str, available_workflows: set
    ) -> str:
        """Generate a helpful suggestion for missing policy references.

        Args:
            workflow_name: The missing approval workflow name.
            available_workflows: Set of available policy names.

        Returns:
            A suggestion string for how to fix the issue.
        """
        if available_workflows:
            available_list = ", ".join(sorted(available_workflows - {LEGACY_DEFAULT}))
            return (
                f"Either add the route to your policy file under 'approval_routes', "
                f"or configure it in the console first. "
                f"Available approval routes: [{available_list}]"
            )
        return (
            "Add the route to your policy file under 'approval_routes', "
            "or configure it in the console first."
        )

    def _apply_mcp_servers(
        self,
        servers: List[MCPServerDefinition],
        dry_run: bool,
    ) -> None:
        """Apply MCP server definitions."""
        from preloop.models.crud import crud_mcp_server
        from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth
        from preloop.models.schemas.mcp_server import merge_auth_config
        from preloop.utils.redaction import REDACTED_STRING

        for server_def in servers:
            # Check if server exists by name
            existing = crud_mcp_server.get_by_name(
                self.db,
                account_id=self.account_id,
                name=server_def.name,
                owner_id=self.private_owner,
            )

            if server_def.transport == "runner" and (
                not existing
                or existing.transport != "runner"
                or server_def.server_id != existing.id
                or server_def.runner_id != existing.runner_id
            ):
                raise ValueError(
                    "Register this local server on the runner before applying its policy."
                )
            if not dry_run and (
                server_def.connection_mode == "per_member"
                or (existing and existing.connection_mode == "per_member")
            ):
                from preloop.models.crud import crud_user, tool_sets

                actor = (
                    crud_user.get(self.db, id=self.actor_id) if self.actor_id else None
                )
                if (
                    actor is None
                    or str(actor.account_id) != self.account_id
                    or not tool_sets.can_manage(self.db, actor)
                ):
                    raise ValueError(
                        "An account administrator must configure member connections."
                    )
            # Check if auth_config is a redaction marker (from exported snapshots)
            # If so, we should NOT overwrite existing credentials
            auth_config_is_redacted = (
                isinstance(server_def.auth_config, dict)
                and server_def.auth_config.get("redacted") is True
            )

            if existing:
                # Update existing server
                if not dry_run:
                    changes: Dict[str, Any] = {
                        "url": server_def.url,
                        "transport": server_def.transport,
                        "auth_type": server_def.auth_type,
                    }
                    if "agent_key_header" in server_def.model_fields_set:
                        changes["agent_key_header"] = server_def.agent_key_header
                    if "connection_mode" in server_def.model_fields_set:
                        changes["connection_mode"] = server_def.connection_mode
                    if "tool_prefix" in server_def.model_fields_set:
                        changes["tool_prefix"] = server_def.tool_prefix
                    # Only update auth_config if:
                    # 1. It's provided AND
                    # 2. It's NOT a redaction marker
                    # This prevents rollbacks from wiping credentials
                    if server_def.auth_config and not auth_config_is_redacted:
                        incoming = server_def.auth_config
                        if existing.auth_type == "oauth" == server_def.auth_type:
                            # A policy or snapshot carries only the public OAuth
                            # fields: keep every stored key it leaves out (client
                            # secret, grant) so an unchanged binding stays
                            # connected, even after a token refresh.
                            stored = crud_upstream_mcp_oauth.config_for_edit(
                                self.db, existing
                            )
                            incoming = {
                                **{key: REDACTED_STRING for key in stored},
                                **incoming,
                            }
                        # Per-key markers keep the stored secret for that key.
                        changes["auth_config"] = incoming
                    elif auth_config_is_redacted:
                        logger.debug(
                            f"Skipping auth_config update for {server_def.name} "
                            "(redacted in snapshot, preserving existing credentials)"
                        )
                    # The CRUD keeps OAuth secrets encrypted and invalidates
                    # grants whose binding changed.
                    server = crud_mcp_server.update(
                        self.db, db_obj=existing, obj_in=changes, commit=False
                    )
                    self._apply_rest_api(server, server_def)
                self._mcp_server_map[server_def.name] = existing.id
                self._result.mcp_servers_updated += 1
                logger.info(f"Updated MCP server: {server_def.name}")
            else:
                # Create new server
                if not dry_run:
                    # For new servers with redacted auth, set to None
                    # (user will need to configure credentials)
                    actual_auth_config = (
                        None
                        if auth_config_is_redacted
                        else merge_auth_config(server_def.auth_config, None)
                    )
                    if auth_config_is_redacted:
                        logger.warning(
                            f"Creating MCP server {server_def.name} without credentials "
                            "(redacted in snapshot). Configure auth_config manually."
                        )
                    new_server = crud_mcp_server.create(
                        self.db,
                        obj_in={
                            "account_id": self.account_id,
                            "name": server_def.name,
                            "url": server_def.url,
                            "tool_prefix": server_def.tool_prefix,
                            "connection_mode": server_def.connection_mode,
                            "agent_key_header": server_def.agent_key_header,
                            "transport": server_def.transport,
                            "auth_type": server_def.auth_type,
                            "auth_config": actual_auth_config,
                            "status": "active",
                        },
                        commit=False,
                    )
                    self.db.flush()  # Get the ID
                    self._apply_rest_api(new_server, server_def)
                    self._mcp_server_map[server_def.name] = new_server.id
                self._result.mcp_servers_created += 1
                logger.info(f"Created MCP server: {server_def.name}")

    def _apply_rest_api(self, server: Any, definition: MCPServerDefinition) -> None:
        """Publish exactly the operations a policy lists for a REST API."""
        from preloop.models.crud import crud_rest_api
        from preloop.models.crud.rest_api import RestReviewError
        from preloop.services.rest_api.service import warnings as rest_api_warnings

        if definition.rest_api is None:
            return
        try:
            crud_rest_api.apply_definition(
                self.db,
                server=server,
                definition={
                    "read_only": definition.rest_api.read_only,
                    "spec_url": definition.rest_api.spec_url,
                    "operations": [
                        item.stored() for item in definition.rest_api.operations
                    ],
                },
            )
        except RestReviewError as error:
            raise ValueError(f"REST API '{definition.name}': {error}") from None
        service = crud_rest_api.service(self.db, server_id=server.id)
        self._result.warnings.extend(
            f"REST API '{definition.name}': {warning}"
            for warning in rest_api_warnings(server, service)
        )
        self._rest_api_applied = True

    def _prepare_approval_workflows(self, policy: PolicyDocument) -> None:
        """Resolve recipients and forward references, then authorize actual changes."""
        from preloop.models.crud import crud_account, crud_approval_workflow
        from preloop.services.approval_window import (
            PROTECTED_TIMEOUT_TOOLS,
            is_timeout_protected_tool,
            validate_timeout_decision,
        )
        from preloop.services.configuration_gating import (
            authorize_team_approval_configuration,
        )

        policies = policy.approval_workflows or []
        sensitive_bindings = {
            tool.approval_workflow
            for tool in policy.tools or []
            if is_timeout_protected_tool(tool.name)
        }
        sensitive_bindings.update(
            condition.approval_workflow
            for tool in policy.tools or []
            if is_timeout_protected_tool(tool.name)
            for condition in tool.conditions or []
            if condition.action == "require_approval"
        )
        if policy.sensitive_data is not None:
            sensitive_bindings.update(
                rule.approval_workflow
                for rule in policy.sensitive_data.rules
                if rule.action == "require_approval"
            )
        existing_by_name = {
            item.name: crud_approval_workflow.get_by_name(
                self.db, account_id=self.account_id, name=item.name
            )
            for item in policies
        }
        self._policy_map = {
            item.name: existing_by_name[item.name].id
            if existing_by_name[item.name]
            else uuid4()
            for item in policies
        }
        if len(set(self._policy_map.values())) != len(self._policy_map):
            raise ValueError(
                "Multiple approval route definitions target the same default"
            )
        self._resolved_workflows = {}
        for item in policies:
            existing = existing_by_name[item.name]
            data = {
                key: getattr(item, key)
                for key in (
                    "name",
                    "description",
                    "require_reason",
                    "is_default",
                    "workflow_type",
                    "approvals_required",
                    "ai_model",
                    "ai_guidelines",
                    "ai_context",
                    "ai_confidence_threshold",
                    "ai_fallback_behavior",
                )
            }
            if item.name == LEGACY_DEFAULT:
                if not item.is_default:
                    raise ValueError(
                        "The former seed name is reserved for the default route"
                    )
                data["name"] = existing.name if existing else DEFAULT_ROUTE
            external_options = {
                key: getattr(item, key)
                for key in (
                    "external_approval_link",
                    "external_approval_hosts",
                    "expose_comment_to_agent",
                )
                if getattr(item, key) is not None
            }
            if external_options:
                data["approval_config"] = {
                    **(existing.approval_config or {} if existing else {}),
                    **external_options,
                }
            if (
                "timeout_seconds" in item.model_fields_set
                or existing is None
                or self.restoring
            ):
                data["timeout_seconds"] = item.timeout_seconds
            if "blocking_wait_seconds" in item.model_fields_set or existing is None:
                data["blocking_wait_seconds"] = item.blocking_wait_seconds
            if "close_on_decline" in item.model_fields_set or existing is None:
                data["close_on_decline"] = item.close_on_decline
            if "wake_after_approval" in item.model_fields_set or existing is None:
                data["wake_after_approval"] = item.wake_after_approval
            if "question_defaults_on_timeout" in item.model_fields_set:
                data["question_defaults_on_timeout"] = item.question_defaults_on_timeout
            elif self.restoring:
                # A snapshot leaves an unset choice out: restore "not chosen".
                data["question_defaults_on_timeout"] = None
            # Older policy files leave an existing opt-in alone.
            data["timeout_decision"] = (
                item.timeout_decision
                if "timeout_decision" in item.model_fields_set or existing is None
                else existing.timeout_decision
            )
            data["timeout_decision_set"] = (
                "timeout_decision" in item.model_fields_set
                or getattr(existing, "timeout_decision_set", False) is True
            )
            data["approval_mode"] = item.approval_type
            data["async_approval_enabled"] = item.async_approval
            if item.channel_configs is not None:
                data["channel_configs"] = merge_channel_configs(
                    item.channel_configs,
                    existing.channel_configs if existing else None,
                    keep_omitted=not self.restoring,
                )
            data.update(
                crud_approval_workflow.resolve_import_recipients(
                    self.db,
                    account_id=self.account_id,
                    data=item.model_dump(),
                    existing=existing,
                    actor_id=self.actor_id,
                )
            )
            escalation_id = None
            if item.escalation_workflow:
                escalation_id = self._policy_map.get(item.escalation_workflow)
                if escalation_id is None:
                    target = crud_approval_workflow.get_by_name(
                        self.db,
                        account_id=self.account_id,
                        name=item.escalation_workflow,
                    )
                    if target is None:
                        raise ValueError(
                            f"Unknown escalation route: {item.escalation_workflow}"
                        )
                    escalation_id = target.id
            elif existing is not None:
                escalation_id = existing.escalation_workflow_id
            data["escalation_workflow_id"] = escalation_id
            authorize_team_approval_configuration(
                self.db, self.account_id, data, previous=existing
            )
            if data["timeout_decision"] == "approve":
                sensitive_binding = item.name in sensitive_bindings or (
                    existing is not None
                    and crud_approval_workflow.has_protected_tool_binding(
                        self.db,
                        workflow_id=existing.id,
                        account_id=self.account_id,
                        protected_tools=PROTECTED_TIMEOUT_TOOLS,
                    )
                )
                validate_timeout_decision(
                    data,
                    previous=existing,
                    account=crud_account.get(self.db, id=self.account_id),
                    sensitive_binding=sensitive_binding,
                )
            self._resolved_workflows[item.name] = data

    def _apply_approval_workflows(
        self, policies: List[ApprovalWorkflowDefinition], dry_run: bool
    ) -> None:
        """Persist validated routing through CRUD in the policy transaction."""
        from preloop.models.crud import crud_approval_workflow

        for item in policies:
            existing = crud_approval_workflow.get_by_name(
                self.db, account_id=self.account_id, name=item.name
            )
            if existing is None:
                self._result.policies_created += 1
            else:
                self._result.policies_updated += 1
            if not dry_run:
                data = self._resolved_workflows[item.name].copy()
                data.pop("escalation_workflow_id")
                crud_approval_workflow.stage_import(
                    self.db,
                    account_id=self.account_id,
                    workflow_id=self._policy_map[item.name],
                    data=data,
                )
        if not dry_run:
            for item in policies:
                crud_approval_workflow.stage_import(
                    self.db,
                    account_id=self.account_id,
                    workflow_id=self._policy_map[item.name],
                    data={
                        "escalation_workflow_id": self._resolved_workflows[item.name][
                            "escalation_workflow_id"
                        ]
                    },
                )

    def _apply_tools(
        self,
        tools: List[ToolDefinition],
        dry_run: bool,
        skip_missing_servers: bool = False,
    ) -> set[tuple[str, str]]:
        """Apply tool configuration definitions.

        Args:
            tools: List of tool definitions from the policy.
            dry_run: If True, don't make database changes.
            skip_missing_servers: If True, skip tools that reference
                missing MCP servers (they were validated in pre-check).
        """
        from preloop.models.crud.tool_configuration import (
            get_tool_config_for_route,
            get_or_create_tool_configuration_sync,
        )

        kept = set()
        for tool_def in tools:
            # Skip tools that were marked for skipping during validation
            if tool_def.name in self._skipped_tools:
                logger.info(
                    f"Skipping tool '{tool_def.name}' due to missing MCP server"
                )
                continue
            # Determine tool source and MCP server ID
            source_lower = tool_def.source.lower()
            if is_known_tool_source(source_lower) and source_lower != "mcp":
                tool_source = source_lower
                mcp_server_id = None
            elif source_lower == "mcp":
                # Generic MCP source (requires mcp_server_id to be set elsewhere)
                tool_source = "mcp"
                mcp_server_id = None
                self._result.warnings.append(
                    f"Tool '{tool_def.name}' has source 'mcp' but no server specified. "
                    "Use a specific server name instead."
                )
            else:
                # It's a server name reference
                tool_source = "mcp"
                if tool_def.source in self._mcp_server_map:
                    mcp_server_id = self._mcp_server_map[tool_def.source]
                else:
                    # Try to find in database
                    from preloop.models.crud import crud_mcp_server

                    server = crud_mcp_server.get_by_name(
                        self.db,
                        account_id=self.account_id,
                        name=tool_def.source,
                        owner_id=self.private_owner,
                    )
                    if server:
                        mcp_server_id = server.id
                    else:
                        self._result.warnings.append(
                            f"MCP server '{tool_def.source}' not found "
                            f"for tool '{tool_def.name}'"
                        )
                        mcp_server_id = None

            # Look up approval workflow ID
            approval_workflow_id = None
            if tool_def.approval_workflow:
                if tool_def.approval_workflow in self._policy_map:
                    approval_workflow_id = self._policy_map[tool_def.approval_workflow]
                else:
                    # Try to find in database
                    from preloop.models.crud import crud_approval_workflow

                    policy = crud_approval_workflow.get_by_name(
                        self.db,
                        account_id=self.account_id,
                        name=tool_def.approval_workflow,
                    )
                    if policy:
                        approval_workflow_id = policy.id
                    else:
                        self._result.warnings.append(
                            f"Approval route '{tool_def.approval_workflow}' not found "
                            f"for tool '{tool_def.name}'"
                        )

            published = tool_def.name
            identity = {}
            if tool_def.upstream_name and mcp_server_id:
                from preloop.models.crud import crud_mcp_server
                from preloop.services.mcp_tool_collisions import exposed_tool_name

                server = crud_mcp_server.get(
                    self.db, id=mcp_server_id, account_id=self.account_id
                )
                published = exposed_tool_name(
                    server.tool_prefix, tool_def.upstream_name
                )
                identity["upstream_name"] = tool_def.upstream_name
            kept.add((published, tool_def.source))
            # Check if tool config exists
            existing = get_tool_config_for_route(
                self.db,
                mcp_server_id=mcp_server_id,
                account_id=self.account_id,
                tool_name=published,
                tool_source=tool_source,
                **identity,
            )

            if existing:
                # Update existing config
                if not dry_run:
                    existing.is_enabled = tool_def.enabled
                    existing.approval_workflow_id = approval_workflow_id
                    # Always update tool_source and mcp_server_id to keep consistent
                    # with YAML (including None to clear old references)
                    existing.tool_source = tool_source
                    existing.mcp_server_id = mcp_server_id
                    if tool_def.description:
                        existing.tool_description = tool_def.description
                    if tool_def.custom_config:
                        existing.custom_config = tool_def.custom_config
                    existing.justification_mode = tool_def.justification

                    # Handle conditions - always apply to clear stale rules
                    # when conditions is empty/None
                    self._apply_tool_conditions(
                        existing.id, tool_def.conditions or [], dry_run
                    )

                self._result.tools_updated += 1
                logger.info(f"Updated tool config: {tool_def.name}")
            else:
                # Create new config
                if not dry_run:
                    values = {
                        "account_id": self.account_id,
                        "tool_name": published,
                        **identity,
                        "tool_source": tool_source,
                        "mcp_server_id": mcp_server_id,
                        "is_enabled": tool_def.enabled,
                        "approval_workflow_id": approval_workflow_id,
                        "tool_description": tool_def.description,
                        "custom_config": tool_def.custom_config,
                        "justification_mode": tool_def.justification,
                    }
                    # A concurrent writer may create the same row between the
                    # lookup and here; adopt it and apply this policy's values.
                    new_config, created = get_or_create_tool_configuration_sync(
                        self.db, values=values
                    )
                    if not created:
                        for key, value in values.items():
                            setattr(new_config, key, value)
                        self.db.flush()

                    # Handle conditions
                    if tool_def.conditions:
                        self._apply_tool_conditions(
                            new_config.id, tool_def.conditions, dry_run
                        )

                self._result.tools_created += 1
                logger.info(f"Created tool config: {tool_def.name}")
        return kept

    def _apply_tool_conditions(
        self,
        tool_config_id: UUID,
        conditions: List[ToolCondition],
        dry_run: bool,
    ) -> None:
        """Apply tool access rules for a tool configuration.

        Creates ToolAccessRule records for each condition defined in the policy.
        Each condition is stored as a separate rule with:
        - priority: Based on order in YAML (first = 0, second = 1, etc.)
        - action: The action to take (allow, deny, require_approval)
        - condition_type: 'simple' or 'cel' based on expression complexity
        - condition_expression: The CEL or simple expression

        Existing rules for the tool are replaced with the new set.

        Args:
            tool_config_id: The tool configuration ID to attach rules to.
            conditions: List of ToolCondition from the policy YAML.
            dry_run: If True, don't make database changes.
        """
        from preloop.models.models.tool_access_rule import ToolAccessRule

        if dry_run:
            return

        # Delete existing rules for this tool configuration
        existing_rules = (
            self.db.query(ToolAccessRule)
            .filter(
                ToolAccessRule.tool_configuration_id == tool_config_id,
                ToolAccessRule.account_id == self.account_id,
            )
            .all()
        )
        for rule in existing_rules:
            self.db.delete(rule)

        if not conditions:
            return

        # Create a new ToolAccessRule for each condition
        for priority, condition in enumerate(conditions):
            # Determine action string from enum or string value
            if isinstance(condition.action, ConditionAction):
                action = condition.action.value
            else:
                action = str(condition.action)

            # Determine condition type:
            # 1. If explicitly set to 'cel' in the policy, always honor it
            # 2. If 'simple' (or default), auto-detect and upgrade to 'cel' if needed
            # This prevents CEL expressions from being silently downgraded to 'simple'
            # which would cause them to fail parsing and fall back to default-allow
            explicit_type = getattr(condition, "condition_type", None)
            if isinstance(explicit_type, ConditionType):
                explicit_type = explicit_type.value

            detected_type = _detect_condition_type(condition.expression)

            if explicit_type == "cel":
                # Explicitly marked as CEL - always honor
                condition_type = "cel"
            elif detected_type == "cel":
                # Detection suggests CEL - upgrade to prevent policy bypass
                if explicit_type == "simple":
                    logger.warning(
                        "Condition appears to be CEL but was marked simple; upgrading to CEL"
                    )
                condition_type = "cel"
            else:
                # Use the explicit type or default to simple
                condition_type = explicit_type if explicit_type else "simple"

            new_rule = ToolAccessRule(
                account_id=self.account_id,
                tool_configuration_id=tool_config_id,
                condition_expression=condition.expression,
                condition_type=condition_type,
                action=action,
                priority=priority,
                description=condition.description,
                is_enabled=condition.enabled,
                approval_behavior=condition.approval_behavior,
                approval_workflow_id=self._condition_workflow(
                    condition.approval_workflow
                ),
            )
            self.db.add(new_rule)

    def _condition_workflow(self, name: Optional[str]) -> Optional[UUID]:
        """Resolve a rule-level workflow within this account."""
        if not name:
            return None
        if name in self._policy_map:
            return self._policy_map[name]
        from preloop.models.crud import crud_approval_workflow

        workflow = crud_approval_workflow.get_by_name(
            self.db, account_id=self.account_id, name=name
        )
        if workflow is None:
            raise ValueError(f"Unknown approval route '{name}'")
        return workflow.id

    def _apply_defaults(
        self,
        defaults: DefaultsDefinition,
        dry_run: bool,
    ) -> bool:
        """Persist validated account defaults; omitted blocks never reset them."""
        from preloop.models.crud import crud_approval_workflow

        available = set(self._policy_map)
        available |= crud_approval_workflow.get_names_by_account(
            self.db, account_id=self.account_id
        )
        errors = invalid_default_settings(defaults, available)
        if errors:
            self._result.errors.extend(errors)
            return False
        if not dry_run:
            from preloop.models.crud.policy_defaults import replace

            replace(self.db, self.account_id, defaults.model_dump(mode="json"))
        return True

    def _apply_model_io(
        self,
        rules: List[ModelIORule],
        dry_run: bool,
    ) -> None:
        """Persist model I/O rules onto account.meta_data.

        Conditions are normalised first so a YAML rule written in CEL but left
        with the default ``simple`` type is upgraded rather than stored in a
        form the evaluator cannot read.
        """
        from preloop.services.model_content_policy import replace_model_io_rules

        upgraded = [
            rule.model_copy(
                update={
                    "conditions": [
                        condition.model_copy(
                            update={
                                "condition_type": _model_io_condition_type(condition)
                            }
                        )
                        for condition in rule.conditions
                    ]
                }
            )
            for rule in rules
        ]

        if dry_run:
            self._result.model_io_rules_applied = len(upgraded)
            return
        replace_model_io_rules(self.db, self.account_id, upgraded)
        self._result.model_io_rules_applied = len(upgraded)
        logger.info("Applied %s model I/O content rules", len(upgraded))

    def _apply_sensitive_data(
        self,
        config: SensitiveDataConfig,
        dry_run: bool,
    ) -> None:
        """Persist the sensitive_data block onto account.meta_data."""
        from preloop.services.sensitive_data.policy_store import (
            replace_sensitive_data_config,
        )

        self._result.sensitive_data_applied = True
        if dry_run:
            return
        replace_sensitive_data_config(self.db, self.account_id, config)
        logger.info("Applied sensitive_data policy block")


_ExportModel = TypeVar("_ExportModel", bound=BaseModel)


def _export_item(model_cls: Type[_ExportModel], **fields: Any) -> _ExportModel:
    """Build one exported item, keeping stored values the schema rejects.

    Rows written through the configuration API can hold values the policy
    schema rejects (for example a workflow with no timeout). Export shows the
    operator what is stored so it can be fixed, so a rejected row is kept as
    an unvalidated model instead of failing the whole export. A stored
    ``None`` in a required field is still omitted from the YAML, which drops
    ``None`` values, so it reads as the schema default there.

    Args:
        model_cls: Policy schema model for the item.
        **fields: Field values read from the stored row.

    Returns:
        The validated model, or an unvalidated one when validation fails.
    """
    try:
        return model_cls(**fields)
    except ValidationError as exc:
        logger.warning(
            "Exported %s %r does not validate: %s",
            model_cls.__name__,
            fields.get("name"),
            exc.error_count(),
        )
        return model_cls.model_construct(**fields)


def _export_rest_api(db: Session, server: Any) -> Optional[Dict[str, Any]]:
    """The published operations of a REST API service, or None for MCP servers."""
    from preloop.models.crud import crud_rest_api
    from preloop.models.schemas.rest_api import REST_TRANSPORT

    if server.transport != REST_TRANSPORT:
        return None
    service = crud_rest_api.service(db, server_id=server.id)
    return {
        "read_only": service.read_only if service else True,
        "spec_url": service.spec_url if service else None,
        "operations": [
            row.definition
            for row in crud_rest_api.operations(db, server_id=server.id)
            if row.selected
        ],
    }


#: Approval timeout bounds the policy schema accepts, in seconds.
_WORKFLOW_TIMEOUT_MIN = 300
_WORKFLOW_TIMEOUT_MAX = 2592000


def _export_workflow_timeout(workflow: Any) -> Optional[int]:
    """Return a workflow timeout the policy schema accepts.

    Workflows created through the configuration API before the policy
    schema bounded ``timeout_seconds`` can hold values outside five minutes to 30 days.
    Exporting them verbatim produced a document that failed validation,
    so export -> validate -> apply could not round-trip. The value is
    clamped to the nearest valid bound here, on read, with a warning; the
    stored row is untouched until an operator applies the exported policy,
    so no running workflow changes behaviour behind anyone's back.

    Args:
        workflow: Stored approval workflow row.

    Returns:
        The stored timeout, clamped into the schema range, or ``None``.
    """
    value = workflow.timeout_seconds
    if value is None:
        return None
    clamped = max(_WORKFLOW_TIMEOUT_MIN, min(_WORKFLOW_TIMEOUT_MAX, int(value)))
    if clamped != value:
        logger.warning(
            "Approval workflow %r timeout_seconds %s is outside [%s, %s]; "
            "exported as %s",
            workflow.name,
            value,
            _WORKFLOW_TIMEOUT_MIN,
            _WORKFLOW_TIMEOUT_MAX,
            clamped,
        )
    return clamped


@dataclass
class PolicyExportOrigins:
    """Optional row identities for checking an editor against this exact export.

    Keep database IDs out of portable conditions and the policy digest.
    """

    tools: dict[tuple[str, str], tuple[UUID, list[models.ToolAccessRule]]] = field(
        default_factory=dict
    )
    workflows: dict[str, UUID] = field(default_factory=dict)


def export_current_policy(
    db: Session,
    account_id: Union[str, UUID],
    policy_name: str = "Exported Policy",
    include_mcp_servers: bool = True,
    include_credentials: bool = False,
    *,
    origins: PolicyExportOrigins | None = None,
    viewer: Any = None,
) -> PolicyDocument:
    """Export the current configuration as a policy document.

    Args:
        db: SQLAlchemy database session.
        account_id: The account ID to export from.
        policy_name: Name for the exported policy.
        viewer: Include private routes only for their signed-in owner.
        origins: Collect the original rows in exported condition order when supplied.
        include_mcp_servers: Whether to include MCP server definitions.
            When True, servers are included but credentials are redacted by default.
            When False, the mcp_servers section is omitted entirely.
        include_credentials: Whether to include MCP server credentials.
            When False (default), auth_config is set to {"redacted": True}.
            When True, actual credentials are included (for internal snapshots).
            SECURITY: Only use True for internal operations like versioning.

    Returns:
        PolicyDocument representing the current configuration.
    """
    from datetime import datetime, timezone

    from preloop.models.crud import (
        crud_account,
        crud_approval_workflow,
        crud_mcp_server,
        crud_tool_configuration,
    )

    account_id_str = str(account_id)
    from preloop.services.runner_mcp import can_use, private

    def exportable(server: Any) -> bool:
        """Account snapshots never stand in for the owning member."""
        return not private(server) if viewer is None else can_use(server, viewer)

    # Export MCP servers (if requested)
    server_defs: Optional[List[MCPServerDefinition]] = None
    server_name_map: Dict[str, str] = {}

    if include_mcp_servers:
        mcp_servers = crud_mcp_server.get_active_by_account(
            db, account_id=account_id_str
        )
        server_defs = []
        for server in mcp_servers:
            if not exportable(server):
                continue
            if server.transport == "runner" and not server.runner_id:
                continue
            if include_credentials and server.connection_mode != "per_member":
                # Include actual credentials (for internal snapshots/versioning)
                auth_config = server.auth_config
            else:
                # Redact credentials for security - set to placeholder indicating
                # they need to be configured
                auth_config = {"redacted": True} if server.auth_config else None

            server_defs.append(
                _export_item(
                    MCPServerDefinition,
                    name=server.name,
                    url=server.url,
                    server_id=server.id,
                    **(
                        {"runner_id": server.runner_id}
                        if server.transport == "runner"
                        else {}
                    ),
                    tool_prefix=server.tool_prefix,
                    connection_mode=server.connection_mode,
                    agent_key_header=server.agent_key_header,
                    transport=server.transport,
                    auth_type=server.auth_type,
                    auth_config=auth_config,
                    rest_api=_export_rest_api(db, server),
                )
            )
    # Inactive servers still own tool configurations and retain their route names.
    all_servers = crud_mcp_server.get_all_by_account(db, account_id=account_id_str)
    hidden = {
        server.id
        for server in all_servers
        if (server.transport == "runner" and not server.runner_id)
        or not exportable(server)
    }
    server_name_map = {str(server.id): server.name for server in all_servers}

    # Export approval workflows
    policies = crud_approval_workflow.get_multi_by_account(
        db, account_id=account_id_str, limit=None
    )

    # Build workflow name lookup first (needed for escalation workflow resolution)
    workflow_name_map = {str(p.id): p.name for p in policies}
    if origins is not None:
        origins.workflows = {p.name: p.id for p in policies}

    policy_defs = []
    for policy in policies:
        # Map database approval_mode to YAML approval_type
        # approval_mode controls who approves: 'standard' (human) or 'ai_driven' (AI)
        yaml_approval_type = (
            "ai_driven"
            if getattr(policy, "approval_mode", None) == "ai_driven"
            else "standard"
        )

        # Resolve escalation workflow name from ID
        escalation_workflow_name = None
        escalation_workflow_id = getattr(policy, "escalation_workflow_id", None)
        if escalation_workflow_id:
            escalation_workflow_name = workflow_name_map.get(
                str(escalation_workflow_id)
            )

        policy_def = _export_item(
            ApprovalWorkflowDefinition,
            **crud_approval_workflow.export_recipient_names(db, workflow=policy),
            name=policy.name,
            description=policy.description,
            blocking_wait_seconds=getattr(policy, "blocking_wait_seconds", 100),
            timeout_seconds=_export_workflow_timeout(policy),
            close_on_decline=policy.close_on_decline,
            wake_after_approval=getattr(policy, "wake_after_approval", True),
            question_defaults_on_timeout=policy.question_defaults_on_timeout,
            timeout_decision=policy.timeout_decision or "decline",
            require_reason=policy.require_reason,
            is_default=policy.is_default,
            workflow_type=policy.workflow_type,
            approvals_required=policy.approvals_required,
            channel_configs=(
                policy.channel_configs
                if include_credentials
                else public_channel_configs(policy.channel_configs)
            ),
            **{
                key: (policy.approval_config or {}).get(key)
                for key in (
                    "external_approval_link",
                    "external_approval_hosts",
                    "expose_comment_to_agent",
                )
                if (policy.approval_config or {}).get(key) is not None
            },
            # AI-driven settings
            approval_type=yaml_approval_type,
            ai_model=getattr(policy, "ai_model", None),
            ai_guidelines=getattr(policy, "ai_guidelines", None),
            ai_context=getattr(policy, "ai_context", None),
            ai_confidence_threshold=getattr(policy, "ai_confidence_threshold", 0.8),
            ai_fallback_behavior=getattr(policy, "ai_fallback_behavior", "escalate"),
            escalation_workflow=escalation_workflow_name,
            async_approval=getattr(policy, "async_approval_enabled", False),
        )
        policy_defs.append(policy_def)

    # Export tool configurations
    tool_configs = crud_tool_configuration.get_multi_by_account(
        db, account_id=account_id_str, limit=None, account_wide_only=True
    )
    tool_defs = []

    for config in tool_configs:
        if config.mcp_server_id in hidden:
            continue
        # Determine source name
        if config.tool_source == "mcp" and config.mcp_server_id:
            source = server_name_map.get(str(config.mcp_server_id), "mcp")
        else:
            source = config.tool_source

        # Get access rules and convert to conditions
        # Rules are stored with priority, so sort by priority for consistent export
        conditions = []
        sorted_rules = sorted(config.access_rules or [], key=lambda r: r.priority)
        if origins is not None:
            origins.tools[(source, config.tool_name)] = (config.id, sorted_rules)
        if sorted_rules:
            for rule in sorted_rules:
                # A rule without a condition matches every call. Export it
                # as ``true`` so applying the export does not delete it.
                # Map action string to ConditionAction enum
                action_map = {
                    "allow": ConditionAction.ALLOW,
                    "deny": ConditionAction.DENY,
                    "require_approval": ConditionAction.REQUIRE_APPROVAL,
                }
                action = action_map.get(rule.action, ConditionAction.REQUIRE_APPROVAL)
                conditions.append(
                    _export_item(
                        ToolCondition,
                        expression=rule.condition_expression or "true",
                        action=action,
                        description=rule.description,
                        condition_type=rule.condition_type,
                        approval_behavior=rule.approval_behavior,
                        enabled=rule.is_enabled,
                        approval_workflow=workflow_name_map.get(
                            str(rule.approval_workflow_id)
                        ),
                    )
                )

        tool_def = _export_item(
            ToolDefinition,
            name=config.tool_name,
            server_id=config.mcp_server_id,
            upstream_name=config.upstream_name,
            source=source,
            enabled=config.is_enabled,
            approval_workflow=(
                workflow_name_map.get(str(config.approval_workflow_id))
                if config.approval_workflow_id
                else None
            ),
            conditions=conditions if conditions else None,
            description=config.tool_description,
            justification=getattr(config, "justification_mode", None),
            custom_config=config.custom_config,
        )
        tool_defs.append(tool_def)

    from preloop.services.model_content_policy import (
        MODEL_IO_META_KEY,
        parse_model_io_rules,
    )

    from preloop.services.sensitive_data.policy_store import (
        SENSITIVE_DATA_META_KEY,
        parse_sensitive_data_config,
    )

    account = crud_account.get(db, id=account_id_str)
    account_meta = ((account.meta_data or {}) if account else {}) or {}
    model_io_rules = parse_model_io_rules(account_meta.get(MODEL_IO_META_KEY))
    sensitive_data = parse_sensitive_data_config(
        account_meta.get(SENSITIVE_DATA_META_KEY)
    )
    has_sensitive_data = bool(
        sensitive_data.model_dump(exclude_none=True, exclude_defaults=True)
    )

    document_fields = dict(
        version=PolicyVersion.V1_0,
        metadata=PolicyMetadata(
            name=policy_name,
            description="Exported from current configuration",
            created_at=datetime.now(timezone.utc),
        ),
        mcp_servers=server_defs if server_defs else None,
        approval_workflows=policy_defs if policy_defs else None,
        tools=tool_defs if tool_defs else None,
        model_io=model_io_rules if model_io_rules else None,
        sensitive_data=sensitive_data if has_sensitive_data else None,
        defaults=parse_defaults(account_meta.get(POLICY_DEFAULTS_META_KEY)),
    )
    from preloop.models.crud.resource_share import policy_section as share_section

    if account:
        from preloop.models.crud import tool_sets

        sets = tool_sets.export_policy_sets(db, UUID(account_id_str), hidden=hidden)
        if sets:
            document_fields["tool_sets"] = sets
        resource_shares = share_section(db, UUID(account_id_str))
        if resource_shares:
            document_fields["resource_shares"] = resource_shares
    from preloop.models.crud.access_rule import policy_section

    account_access = policy_section(db, UUID(account_id_str)) if account else {}
    if account_access.get("access_rules"):
        document_fields["access_rules"] = account_access["access_rules"]
    if account_access.get("resource_access"):
        document_fields["resource_access"] = account_access["resource_access"]
    if account_access.get("access_rule_mode"):
        document_fields["access_rule_mode"] = account_access["access_rule_mode"]
    try:
        return PolicyDocument(**document_fields)
    except ValidationError as exc:
        # Stored state that no longer validates as one document (for example
        # a model_io rule naming a custom type the block has lost). Export
        # must still show the operator what is stored so it can be fixed.
        logger.warning(
            "Exported policy does not validate as a whole: %s",
            exc.error_count(),
        )
        return PolicyDocument.model_construct(**document_fields)
