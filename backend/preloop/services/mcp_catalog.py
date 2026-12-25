"""Catalog of well-known remote MCP servers.

The catalog lives in ``preloop/catalog/mcp_servers.yaml`` and is data only:
endpoints, auth type, suggested prefix, starter rules, and hints that tell
the AI rule author which argument values mean a common intent ("refunds")
on servers that expose one generic tool for many operations.

Nothing here names a vendor in code. Adding a server is a YAML edit.
"""

from __future__ import annotations

import json
import math
import re
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, model_validator

CATALOG_PATH = Path(__file__).resolve().parent.parent / "catalog" / "mcp_servers.yaml"


class CatalogMatch(BaseModel):
    """How an account's server is recognised as a catalog entry."""

    hosts: List[str] = Field(default_factory=list)
    tools: List[str] = Field(default_factory=list)


class CatalogHint(BaseModel):
    """Argument values on one tool that mean a common intent."""

    intent: str
    label: str
    tool: str
    argument: str
    values: Optional[List[Any]] = None
    equals: Optional[Any] = None
    source: Optional[str] = None
    #: Word stems that name this intent in a request. Each inner list is
    #: all-of; the hint matches when any inner list does.
    keywords: List[List[str]] = Field(default_factory=list)

    def mentioned_in(self, text: str) -> bool:
        """True when ``text`` names this intent by one of its keyword groups."""
        lowered = text.lower()
        return any(
            group
            and all(
                re.search(rf"\b{re.escape(stem.lower())}", lowered) for stem in group
            )
            for group in self.keywords
        )

    @property
    def plural(self) -> str:
        """The label without its article, made plural: ``refunds``."""
        words = self.label.split(" ", 1)
        noun = words[1] if len(words) == 2 and words[0] in ("a", "an") else self.label
        return noun if noun.endswith("s") else f"{noun}s"

    def condition(self) -> str:
        """Return the rule condition for this intent over ``args``.

        Returns:
            A CEL ``in`` list for ``values`` or a simple equality.
        """
        if self.values:
            listed = ", ".join(json.dumps(value) for value in self.values)
            return f"args.{self.argument} in [{listed}]"
        return f"args.{self.argument} == {json.dumps(self.equals)}"


class CatalogAmount(BaseModel):
    """An argument that holds money in the smallest currency unit."""

    tool: str
    argument: str
    minor_units: int = 100
    units_label: str = "minor units"
    omission_examples: List[str] = Field(default_factory=list)

    def missing_tests(self) -> List[str]:
        """CEL presence checks from the first parent to the amount itself."""
        parts = self.argument.split(".")
        return [
            f"!has(args.{'.'.join(parts[:end])})" for end in range(1, len(parts) + 1)
        ]

    def prompt_line(self) -> str:
        """Tell the rule author how to turn "over 50 dollars" into a number."""
        example = 50 * self.minor_units
        comparison = f"args.{self.argument} > {example}"
        line = (
            f"Amounts: `args.{self.argument}` is in the smallest currency unit "
            f'({self.minor_units} per main unit). "over 50 dollars" means '
            f"`{comparison}`."
        )
        if self.omission_examples:
            missing = self.missing_tests()
            guard = " || ".join([*missing, comparison])
            present = " && ".join(test.removeprefix("!") for test in missing)
            cases = ", ".join(self.omission_examples)
            line += (
                f" Omitting this amount means the full amount in these cases: {cases}. "
                "For an over or at-least threshold, gate those calls too. "
                f"Keep the operation filter and use `({guard})` for the amount test. "
                "For an under or at-most threshold, check that the amount is present "
                f"with `{present}` before comparing."
            )
        return line


class CatalogExample(BaseModel):
    """A sample call the rule author evaluates every proposal against."""

    label: str
    tool: str
    args: Dict[str, Any] = Field(default_factory=dict)
    requires_arguments: List[str] = Field(default_factory=list)


class CatalogStarterRule(BaseModel):
    """A rule offered as a checkbox right after the server is added."""

    id: str
    label: str
    tool: str
    action: Literal["allow", "deny", "require_approval"]
    hint: Optional[str] = None
    condition: Optional[str] = None
    default: bool = False


class CatalogTool(BaseModel):
    """One of the server's main tools, as its vendor documents it."""

    name: str
    access: Literal["read", "change"]


class CatalogServer(BaseModel):
    """One well-known remote MCP server."""

    id: str
    name: str
    description: str
    url: str
    transport: str = "http-streaming"
    code_mode: bool = False
    auth_type: str = "oauth"
    suggested_prefix: Optional[str] = None
    prefix_note: Optional[str] = None
    auth_note: Optional[str] = None
    bearer_auth_note: Optional[str] = None
    docs_url: str
    publisher: Optional[str] = None
    category: Optional[Literal["docs", "code", "data", "planning", "customers"]] = None
    #: A public server without sign-in, run by its publisher, to try things with.
    sample: bool = False
    tools: List[CatalogTool] = Field(default_factory=list)
    #: The day ``tools`` was compared with the vendor's documentation.
    tools_as_of: Optional[date] = None
    endpoint_options: dict[str, str] = Field(default_factory=dict)
    match: CatalogMatch = Field(default_factory=CatalogMatch)
    starter_rules: List[CatalogStarterRule] = Field(default_factory=list)
    hints: List[CatalogHint] = Field(default_factory=list)
    amounts: List[CatalogAmount] = Field(default_factory=list)
    examples: List[CatalogExample] = Field(default_factory=list)

    @model_validator(mode="after")
    def _dated_tools(self) -> "CatalogServer":
        """A tool list without a date would read as current forever."""
        if self.tools and not self.tools_as_of:
            raise ValueError(f"{self.id}: tools need tools_as_of")
        return self

    def hint(self, intent: str) -> Optional[CatalogHint]:
        """Return the hint for ``intent``, if the entry has one."""
        return next((h for h in self.hints if h.intent == intent), None)

    def starter_condition(self, rule: CatalogStarterRule) -> Optional[str]:
        """Return the condition a starter rule applies, ``None`` for every call."""
        if rule.condition:
            return rule.condition
        if rule.hint:
            hint = self.hint(rule.hint)
            return hint.condition() if hint else None
        return None


class McpCatalog(BaseModel):
    """The parsed catalog file."""

    servers: List[CatalogServer]


@lru_cache(maxsize=1)
def load_catalog(path: Optional[str] = None) -> McpCatalog:
    """Load and validate the catalog file once per process.

    Args:
        path: Optional override path, for tests.

    Returns:
        The parsed catalog.
    """
    source = Path(path) if path else CATALOG_PATH
    with source.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return McpCatalog(**data)


def get_catalog_server(catalog_id: str) -> Optional[CatalogServer]:
    """Return the catalog entry with ``catalog_id``."""
    return next((s for s in load_catalog().servers if s.id == catalog_id), None)


def match_catalog_server(
    url: Optional[str], tool_names: Iterable[str]
) -> Optional[CatalogServer]:
    """Recognise an account's server as a catalog entry.

    A server matches by URL host, or when it advertises every tool name the
    entry lists under ``match.tools`` (a proxy or self-hosted copy of the
    same server).

    Args:
        url: The server URL.
        tool_names: Upstream tool names the server advertises.

    Returns:
        The matching entry, or ``None``.
    """
    host = (urlparse(url or "").hostname or "").lower()
    names = set(tool_names)
    for entry in load_catalog().servers:
        if host and host in {h.lower() for h in entry.match.hosts}:
            return entry
        if entry.match.tools and set(entry.match.tools) <= names:
            return entry
    return None


def amount_phrases(tool_name: str, args: Dict[str, Any]) -> List[tuple[str, str]]:
    """Money arguments of a call in words, from the catalog's unit knowledge.

    A tool matches a catalog amount by its upstream name, or by an exposed
    name that ends in ``_<upstream name>`` (a prefixed server).

    Args:
        tool_name: The tool name the call used.
        args: The call's arguments.

    Returns:
        ``(argument path, phrase)`` pairs such as
        ``("parameters.amount", "amount 80.00 (sent as 8000 cents)")``.
    """
    phrases: List[tuple[str, str]] = []
    for entry in load_catalog().servers:
        for amount in entry.amounts:
            if tool_name != amount.tool and not tool_name.endswith(f"_{amount.tool}"):
                continue
            node: Any = args
            for part in amount.argument.split("."):
                node = node.get(part) if isinstance(node, dict) else None
            if isinstance(node, bool) or not isinstance(node, (int, float)):
                continue
            if isinstance(node, float) and not math.isfinite(node):
                continue
            main = Decimal(str(node)) / amount.minor_units
            sent = int(node) if isinstance(node, float) and node.is_integer() else node
            last = amount.argument.rsplit(".", 1)[-1]
            phrases.append(
                (
                    amount.argument,
                    f"{last} {main:,.2f} (sent as {sent} {amount.units_label})",
                )
            )
    return phrases


def action_phrase(
    tool_name: str, args: Dict[str, Any]
) -> Optional[tuple[str, str, str]]:
    """Name what a call does, from the catalog's intent hints.

    One generic tool can carry many operations (``stripe_api_write`` with
    ``stripe_api_operation_id=PostRefunds``). When an argument holds one of
    a hint's listed values, the hint's label says what the call is.

    Args:
        tool_name: The tool name the call used.
        args: The call's arguments.

    Returns:
        ``(argument, label, server name)`` such as
        ``("stripe_api_operation_id", "a refund", "Stripe")``, or ``None``.
    """
    if not isinstance(args, dict):
        return None
    # A named operation ("a refund") says more than a qualifier ("a
    # live-mode write"), so ``values`` hints are tried before ``equals``.
    for listed in (True, False):
        for entry in load_catalog().servers:
            for hint in entry.hints:
                if bool(hint.values) != listed:
                    continue
                if tool_name != hint.tool and not tool_name.endswith(f"_{hint.tool}"):
                    continue
                if hint.argument not in args:
                    continue
                value = args[hint.argument]
                if listed:
                    if isinstance(value, str) and value in {
                        str(v) for v in hint.values or []
                    }:
                        return hint.argument, hint.label, entry.name
                elif hint.equals is not None and value == hint.equals:
                    # Typed compare: ``True`` matches ``true``, not ``1``.
                    if type(value) is type(hint.equals):
                        return hint.argument, hint.label, entry.name
    return None


# ----------------------------------------------------------------------
# Starter rules
# ----------------------------------------------------------------------


def is_starter_allow(condition: Optional[str], description: Optional[str]) -> bool:
    """Whether an allow rule reads exactly as a catalog server offers it.

    An edited rule no longer matches, so it counts as the account's own.

    Args:
        condition: The rule's condition, ``None`` for every call.
        description: The rule's description.

    Returns:
        True for an unedited starter rule that allows.
    """
    return any(
        rule.action == "allow"
        and rule.label == description
        and server.starter_condition(rule) == (condition or None)
        for server in load_catalog().servers
        for rule in server.starter_rules
    )


class StarterRuleResult(BaseModel):
    """What applying one starter rule did."""

    id: str
    label: str
    tool: str
    action: str
    condition: Optional[str] = None
    status: Literal["created", "exists", "missing_tool"]
    summary: str


def apply_starter_rules(
    db: Any,
    *,
    account_id: str,
    server: Any,
    rule_ids: List[str],
    approval_workflow_id: Optional[str] = None,
) -> List[StarterRuleResult]:
    """Create the chosen starter rules of a catalog server on an account.

    Each rule becomes an access rule on the server's tool (the name agents
    see, so the server prefix is applied). Applying the same rule twice
    does not add a second copy.

    Args:
        db: Database session.
        account_id: Account id.
        server: The account's MCP server row.
        rule_ids: Starter rule ids the user ticked.
        approval_workflow_id: Workflow for approval rules; the account's
            default workflow when omitted.

    Returns:
        One result per requested rule id the catalog entry knows.

    Raises:
        ValueError: If the server is not a catalog server.
    """
    from preloop.models.crud import (
        crud_approval_workflow,
        crud_mcp_tool,
        crud_tool_access_rule,
        crud_tool_configuration,
    )
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
    from preloop.services.mcp_tool_collisions import exposed_tool_name
    from preloop.services.policy.loader import _detect_condition_type
    from preloop.services.policy.schema import ToolCondition
    from preloop.services.policy_references import describe_rule

    tools = crud_mcp_tool.get_by_server(db, server_id=server.id)
    upstream_names = {t.name for t in tools}
    entry = match_catalog_server(server.url, upstream_names)
    if entry is None:
        raise ValueError("This server has no starter rules.")

    workflow = None
    if approval_workflow_id:
        workflow = crud_approval_workflow.get(
            db, id=approval_workflow_id, account_id=account_id
        )
    if workflow is None:
        workflow = crud_approval_workflow.get_default(db, account_id=account_id)

    results: List[StarterRuleResult] = []
    wanted = [r for r in entry.starter_rules if r.id in set(rule_ids)]
    for rule in wanted:
        tool_name = exposed_tool_name(server.tool_prefix, rule.tool)
        condition = entry.starter_condition(rule)
        summary = describe_rule(
            server_label=entry.name,
            tool_name=tool_name,
            condition=ToolCondition(expression=condition or "true", action=rule.action),
            workflow=workflow.name if workflow else None,
            hints=entry.hints,
        )
        base = {
            "id": rule.id,
            "label": rule.label,
            "tool": tool_name,
            "action": rule.action,
            "condition": condition,
            "summary": summary,
        }
        if rule.tool not in upstream_names:
            results.append(StarterRuleResult(status="missing_tool", **base))
            continue
        config = crud_tool_configuration.get_for_scope(
            db,
            account_id=account_id,
            tool_name=tool_name,
            tool_source="mcp",
            mcp_server_id=str(server.id),
            managed_agent_id=None,
        )
        if config is None:
            config = crud_tool_configuration.create(
                db,
                config_in=ToolConfigurationCreate(
                    tool_name=tool_name,
                    upstream_name=rule.tool,
                    account_id=account_id,
                    tool_source="mcp",
                    mcp_server_id=str(server.id),
                    is_enabled=True,
                ),
            )
        existing = crud_tool_access_rule.get_multi_by_config(
            db, config_id=str(config.id), account_id=account_id
        )
        if any(
            (r.condition_expression or None) == condition and r.action == rule.action
            for r in existing
        ):
            results.append(StarterRuleResult(status="exists", **base))
            continue
        crud_tool_access_rule.create(
            db,
            obj_in={
                "tool_configuration_id": str(config.id),
                "account_id": account_id,
                "action": rule.action,
                "condition_expression": condition,
                "condition_type": _detect_condition_type(condition or ""),
                "priority": len(existing),
                "description": rule.label,
                "is_enabled": True,
                "approval_workflow_id": str(workflow.id)
                if workflow and rule.action == "require_approval"
                else None,
            },
        )
        results.append(StarterRuleResult(status="created", **base))
    return results
