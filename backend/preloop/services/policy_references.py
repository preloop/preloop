"""The account's real MCP tools, as the AI rule author sees and checks them.

Three jobs:

1. ``build_tool_inventory`` reads the account's active MCP servers and their
   discovered tools (names agents see, descriptions, input schemas).
2. ``render_inventory_block`` turns that into prompt context, including the
   catalog hints for well-known servers ("refunds" means these operation
   ids on this argument).
3. ``find_reference_problems`` rejects a proposal that names a server, tool
   or argument the account does not have, and ``describe_changes`` says in
   plain words what a proposal would do.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml
from sqlalchemy.orm import Session

from preloop.services.tool_access_intent import (
    Action,
    ToolAccess,
    class_action,
    classify_tool,
)
from preloop.models.crud import crud_mcp_server, crud_mcp_tool, crud_tool_configuration
from preloop.services.mcp_catalog import (
    CatalogAmount,
    CatalogExample,
    CatalogHint,
    CatalogServer,
    match_catalog_server,
)
from preloop.services.mcp_tool_collisions import exposed_tool_name
from preloop.services.policy.schema import (
    PolicyDocument,
    ToolCondition,
    ToolDefinition,
    is_known_tool_source,
)

from preloop.services.policy.yaml_loader import load_policy_yaml

#: Longest tool description sent to the model, in characters.
DESCRIPTION_LIMIT = 300

#: ``args.a.b`` references in a condition (CEL or simple).
_ARG_PATH_RE = re.compile(r"\bargs\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")

#: ``args.x in [...]`` with a literal list.
_IN_LIST_RE = re.compile(r"^args\.([\w.]+)\s+in\s+\[(.*)\]$", re.DOTALL)

#: ``args.x > 5000`` and the other order comparisons with a number.
_ORDER_RE = re.compile(r"^args\.([\w.]+)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)$")

_ORDER_WORDS = {">": "over", ">=": "at least", "<": "under", "<=": "at most"}

#: ``args.x == value`` or ``!=``.
_EQUALS_RE = re.compile(r"^args\.([\w.]+)\s*(==|!=)\s*(.+)$")


@dataclass
class InventoryTool:
    """One tool an agent can call through the gateway."""

    name: str
    upstream_name: str
    description: str
    input_schema: Dict[str, Any]
    annotations: Optional[Dict[str, Any]] = None
    inspection_setting: str | None = None
    sql_setting: Any = None
    shadowed: bool = False

    @property
    def read_only_hint(self) -> bool | None:
        """Return only explicit boolean hints from the server."""
        if not isinstance(self.annotations, dict):
            return None
        hint = self.annotations.get("readOnlyHint")
        return hint if isinstance(hint, bool) else None

    @property
    def is_executor(self) -> bool:
        """A single tool may perform both reads and writes, regardless of hints."""
        from preloop.services.code_call_profiles import EXECUTOR_NAMES
        from preloop.services.sql_inspection import SQL_TOOLS

        return (
            self.upstream_name in EXECUTOR_NAMES | SQL_TOOLS
            or self.sql_setting is not None
        )

    @property
    def access(self) -> ToolAccess:
        """Classify the operation independently of the server prefix."""
        return classify_tool(self.upstream_name, self.annotations)


@dataclass
class InventoryServer:
    """One active MCP server and the tools it exposes."""

    name: str
    url: str
    tool_prefix: Optional[str]
    catalog: Optional[CatalogServer]
    tools: Dict[str, InventoryTool] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        """Name a person reads: the catalog name when recognised."""
        return self.catalog.name if self.catalog else self.name

    def class_decisions(self, actions: dict[str, Action]) -> dict[str, Action | None]:
        """Use the server's read-only preset for a full read/write split.

        Once the server supplies hints, an unannotated tool needs approval
        even when its name starts with a read verb.
        """
        preset = actions == {"read": "allow", "write": "require_approval"} and any(
            tool.read_only_hint is not None for tool in self.tools.values()
        )

        def decision(tool: InventoryTool) -> Action | None:
            if tool.is_executor:
                # A partial class grant must never turn into an every-call grant.
                # A supported inspection pair can refine this conservative default.
                if actions.get("read") == actions.get("write"):
                    return actions.get("read")
                if "deny" in actions.values():
                    return "deny"
                return (
                    "require_approval"
                    if "require_approval" in actions.values()
                    else None
                )
            if preset:
                return (
                    "allow"
                    if tool.read_only_hint is True and tool.access.kind == "read"
                    else "require_approval"
                )
            return class_action(actions, tool.access.kind)

        return {name: decision(tool) for name, tool in self.tools.items()}

    def hints_for(self, tool_name: str) -> List[CatalogHint]:
        """Catalog hints that apply to an exposed tool name."""
        if not self.catalog:
            return []
        upstream = (
            self.tools[tool_name].upstream_name
            if tool_name in self.tools
            else tool_name
        )
        return [h for h in self.catalog.hints if h.tool == upstream]

    def amounts_for(self, tool_name: str) -> List[CatalogAmount]:
        """Money arguments of an exposed tool name, from the catalog."""
        if not self.catalog:
            return []
        upstream = (
            self.tools[tool_name].upstream_name
            if tool_name in self.tools
            else tool_name
        )
        return [a for a in self.catalog.amounts if a.tool == upstream]

    def examples(self) -> List[CatalogExample]:
        """Catalog calls this connection can express, using exposed tool names."""
        if self.catalog is None:
            return []
        by_upstream = {t.upstream_name: t for t in self.tools.values()}
        return [
            example.model_copy(update={"tool": tool.name})
            for example in self.catalog.examples
            if (tool := by_upstream.get(example.tool)) is not None
            and all(
                _schema_has_path(tool.input_schema, path.split("."))
                for path in example.requires_arguments
            )
        ]


@dataclass
class ToolInventory:
    """All MCP servers and tools of an account."""

    servers: Dict[str, InventoryServer] = field(default_factory=dict)

    def find(
        self, source: str, name: str
    ) -> Tuple[Optional[InventoryServer], Optional[InventoryTool]]:
        """Resolve a policy tool reference.

        Args:
            source: A server name, or ``mcp`` for any server.
            name: The exposed tool name.

        Returns:
            ``(server, tool)``; either may be ``None`` when unknown.
        """
        if source.lower() == "mcp":
            for server in self.servers.values():
                if name in server.tools and not server.tools[name].shadowed:
                    return server, server.tools[name]
            return None, None
        server = self._server(source)
        if server is None:
            return None, None
        return server, server.tools.get(name)

    def _server(self, name: str) -> Optional[InventoryServer]:
        if name in self.servers:
            return self.servers[name]
        lowered = name.lower()
        return next(
            (s for key, s in self.servers.items() if key.lower() == lowered), None
        )


@dataclass
class ReferenceProblem:
    """Something a proposal named that the account does not have."""

    kind: str
    message: str
    server: Optional[str] = None
    tool: Optional[str] = None
    argument: Optional[str] = None

    def as_dict(self) -> Dict[str, Optional[str]]:
        """JSON shape for the API."""
        return {
            "kind": self.kind,
            "message": self.message,
            "server": self.server,
            "tool": self.tool,
            "argument": self.argument,
        }


def build_tool_inventory(
    db: Session,
    account_id: str,
    *,
    include_shadowed: bool = False,
    reviewed_server: Any = None,
) -> ToolInventory:
    """Read the account's active MCP servers and their callable tools.

    By default, omit duplicate names shadowed by an older server. A policy
    scoped to a specific server can still target those tools.

    Args:
        db: Database session.
        account_id: Account id.
        include_shadowed: Include tools hidden by a name collision.
        reviewed_server: An already authorized server for single-server rule edits.

    Returns:
        The account's tool inventory.
    """
    from preloop.services.runner_mcp import private

    servers = [
        server
        for server in crud_mcp_server.get_active_by_account(db, account_id=account_id)
        if not private(server) or server.id == reviewed_server
    ]
    tools = crud_mcp_tool.get_by_servers_for_account(
        db, account_id=account_id, server_ids=[s.id for s in servers]
    )
    by_server: Dict[str, List[Any]] = {}
    for tool in tools:
        by_server.setdefault(str(tool.mcp_server_id), []).append(tool)

    settings = (
        {
            (str(config.mcp_server_id), config.tool_name): config.custom_config
            for config in crud_tool_configuration.get_multi_by_account(
                db, account_id=account_id, limit=None, account_wide_only=True
            )
            if config.mcp_server_id is not None
            and isinstance(config.custom_config, dict)
        }
        if by_server
        else {}
    )
    inventory = ToolInventory()
    for server in servers:
        server_tools = by_server.get(str(server.id), [])
        entry = InventoryServer(
            name=server.name,
            url=server.url or "",
            tool_prefix=server.tool_prefix,
            catalog=match_catalog_server(server.url, [t.name for t in server_tools]),
        )
        for tool in sorted(server_tools, key=lambda t: t.name):
            shadowed = bool(getattr(tool, "shadowed", False))
            if shadowed and not include_shadowed:
                continue
            exposed = exposed_tool_name(server.tool_prefix, tool.name)
            config = settings.get((str(server.id), exposed), {})
            entry.tools[exposed] = InventoryTool(
                name=exposed,
                upstream_name=tool.name,
                description=(tool.description or "").strip(),
                input_schema=tool.input_schema or {},
                annotations=getattr(tool, "annotations", None),
                inspection_setting=config.get("code_inspection"),
                sql_setting=config.get("sql_inspection"),
                shadowed=shadowed,
            )
        inventory.servers[server.name] = entry
    return inventory


def _compact_schema(schema: Dict[str, Any], depth: int = 0) -> Dict[str, Any]:
    """Keep what a rule author needs from a JSON schema: names, types, values."""
    if not isinstance(schema, dict):
        return {}
    out: Dict[str, Any] = {}
    for key in ("type", "enum", "examples", "const"):
        if key in schema:
            out[key] = schema[key]
    description = schema.get("description")
    if isinstance(description, str) and description:
        out["description"] = description.strip().splitlines()[0][:160]
    properties = schema.get("properties")
    # Include array elements and their nested arguments within a bounded depth.
    if depth < 4 and isinstance(schema.get("items"), dict):
        out["items"] = _compact_schema(schema["items"], depth + 1)
    if isinstance(properties, dict) and depth < 4:
        out["properties"] = {
            name: _compact_schema(child, depth + 1)
            for name, child in properties.items()
            if isinstance(child, dict)
        }
    if isinstance(schema.get("required"), list):
        out["required"] = schema["required"]
    return out


def render_inventory_block(
    inventory: ToolInventory,
    *,
    scope_server: Optional[str] = None,
    scope_tool: Optional[str] = None,
) -> str:
    """Render the account's servers, tools, schemas and hints for the prompt.

    Args:
        inventory: The account's tool inventory.
        scope_server: Only this server, when set.
        scope_tool: Only this exposed tool name, when set.

    Returns:
        Prompt text, empty when the account has no MCP tools.
    """
    lines: List[str] = []
    for server in inventory.servers.values():
        if scope_server and server.name.lower() != scope_server.lower():
            continue
        tools = [
            t for t in server.tools.values() if not scope_tool or t.name == scope_tool
        ]
        if not tools:
            continue
        lines.append(f"\n## MCP server `{server.name}`")
        lines.append(f"Use `source: {server.name}` for these tools.")
        if server.tool_prefix:
            lines.append(
                f"Tool names already include the `{server.tool_prefix}_` prefix. "
                "Copy them exactly."
            )
        for tool in tools:
            description = tool.description[:DESCRIPTION_LIMIT].replace("\n", " ")
            lines.append(f"\n### tool `{tool.name}`")
            lines.append(f"Access class: {tool.access.kind}")
            if description:
                lines.append(f"Description: {description}")
            schema = json.dumps(_compact_schema(tool.input_schema), sort_keys=True)
            lines.append(f"Input schema: {schema}")
            for amount in server.amounts_for(tool.name):
                lines.append(amount.prompt_line())
            for hint in server.hints_for(tool.name):
                condition = hint.condition()
                lines.append(
                    f'Known intent "{hint.intent}" ({hint.label}): condition '
                    f"`{condition}`"
                )
    if not lines:
        return ""
    return (
        "\n\n--- MCP TOOLS THIS ACCOUNT HAS ---\n"
        "These are the only MCP servers, tools and arguments that exist. A "
        "tool entry or condition that names anything else is rejected.\n"
        "Use the access class for read/write requests. Never infer read-only "
        "access for an unknown tool or use name patterns for these classes.\n"
        + "\n".join(lines)
        + "\n--- END MCP TOOLS ---\n"
    )


def _schema_has_path(
    schema: Dict[str, Any], path: Sequence[str], *, listed: bool = False
) -> bool:
    """True when ``path`` can exist under ``schema``.

    A schema that does not list properties (a free-form object such as
    ``parameters``) accepts any path below it unless explicitly listed keys are required.
    """
    node: Any = schema
    for part in path:
        if not isinstance(node, dict):
            return False
        if part == "[]":
            if node.get("type") != "array" and "items" not in node:
                return False
            if listed and "items" not in node:
                return False
            node = node.get("items", {})
            continue
        properties = node.get("properties")
        if isinstance(properties, dict) and properties:
            if part in properties:
                node = properties[part]
                continue
            return not listed and bool(node.get("additionalProperties"))
        # No listed properties: only an object (or a schema that says
        # nothing about its type) can hold keys. A string cannot.
        if listed or node.get("additionalProperties") is False:
            return False
        node_type = node.get("type")
        return node_type in (None, "object") or bool(node.get("additionalProperties"))
    return True


def _unwrap(node: Any) -> Any:
    """Strip CEL grammar wrappers around one identifier, literal or member."""
    while len(node.children) == 1 and hasattr(node.children[0], "data"):
        node = node.children[0]
    return node


def _member_path(node: Any, bindings: dict[str, str]) -> str | None:
    """Resolve a CEL member chain relative to the root or a bound array item."""
    parts = []
    node = _unwrap(node)
    while node.data in {"member_dot", "member_index"}:
        receiver, key = node.children
        if node.data == "member_index":
            index = _unwrap(key)
            if index.data != "literal":
                return None
            try:
                key = ast.literal_eval(str(index.children[0]))
            except (ValueError, SyntaxError):
                return None
            if isinstance(key, int):
                key = "[]"
            elif not isinstance(key, str):
                return None
        parts.append(str(key))
        node = _unwrap(receiver)
    if node.data not in {"ident", "dot_ident"}:
        return None
    name = str(node.children[0])
    base = (
        bindings.get(name) if node.data == "ident" else ("" if name == "args" else None)
    )
    if base is None:
        return None
    return ".".join([base, *reversed(parts)]).lstrip(".")


def _condition_paths(expression: str) -> list[str]:
    """Track lexical macro variables without counting CEL methods as arguments."""
    import celpy
    from preloop.services.cel_programs import compile_cel_program

    try:
        tree = compile_cel_program(expression).ast
    except (celpy.CELParseError, RecursionError):
        # Legacy simple expressions can have a non-CEL grammar.
        return list(dict.fromkeys(_ARG_PATH_RE.findall(expression or "")))

    paths: dict[str, None] = {}
    stack: list[tuple[Any, dict[str, str]]] = [(tree, {"args": ""})]
    while stack:
        node, bindings = stack.pop()
        node = _unwrap(node)
        if node.data in {"member_dot", "member_index"}:
            path = _member_path(node, bindings)
            if path:
                paths[path] = None
                continue
        if node.data == "member_dot_arg" and len(node.children) == 3:
            receiver, method, args = node.children
            if (
                method in {"all", "exists", "exists_one", "filter", "map"}
                and args.children
            ):
                variable = _unwrap(args.children[0])
                if variable.data == "ident":
                    scope = bindings.copy()
                    name = str(variable.children[0])
                    parent = _member_path(receiver, bindings)
                    if parent:
                        scope[name] = parent + ".[]"
                        paths[scope[name]] = None
                    else:
                        scope.pop(name, None)
                        stack.append((receiver, bindings))
                    stack.extend(
                        (child, scope) for child in reversed(args.children[1:])
                    )
                    continue
        stack.extend(
            (child, bindings)
            for child in reversed(node.children)
            if hasattr(child, "data")
        )
    return list(paths)


def condition_arguments(expression: str) -> List[str]:
    """Return argument paths up to the first array, preserving type-probe samples."""
    return list(
        dict.fromkeys(p.split(".[]", 1)[0] for p in _condition_paths(expression))
    )


def _source(tool: ToolDefinition) -> str:
    """The tool's source; one the proposal left out is checked as MCP.

    ``ToolDefinition.source`` defaults to ``builtin``, so an invented MCP
    tool without a ``source`` would otherwise skip the check.
    """
    if "source" not in tool.model_fields_set:
        return "mcp"
    return tool.source or "mcp"


def fill_missing_sources(yaml_text: str, inventory: ToolInventory) -> str:
    """Write the MCP server into tool entries that left ``source`` out.

    ``ToolDefinition.source`` defaults to ``builtin``, so a proposal for a
    real MCP tool without ``source`` would be checked as MCP but saved as a
    built-in tool and never govern the MCP calls. An entry whose name exists
    on exactly one server gets that server's name; anything else is left for
    the reference check to reject.

    Args:
        yaml_text: Proposed policy YAML.
        inventory: The account's MCP tool inventory.

    Returns:
        The YAML with sources filled in, or the input unchanged.
    """
    try:
        data = load_policy_yaml(yaml_text)
    except yaml.YAMLError:
        return yaml_text
    if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
        return yaml_text
    changed = False
    for tool in data["tools"]:
        if not isinstance(tool, dict) or tool.get("source"):
            continue
        owners = [
            s
            for s in inventory.servers.values()
            if tool.get("name") in s.tools and not s.tools[tool["name"]].shadowed
        ]
        if len(owners) == 1:
            tool["source"] = owners[0].name
            changed = True
    if not changed:
        return yaml_text
    return yaml.dump(data, default_flow_style=False, sort_keys=False)


def _tool_key(tool: ToolDefinition) -> Tuple[str, str]:
    return ((tool.source or "").lower(), tool.name)


def _changed_tools(
    generated: PolicyDocument, current: Optional[PolicyDocument]
) -> List[ToolDefinition]:
    """Tools the proposal adds or edits compared with the current policy."""
    before = {_tool_key(t): t for t in (current.tools or [])} if current else {}
    changed: List[ToolDefinition] = []
    for tool in generated.tools or []:
        old = before.get(_tool_key(tool))
        if old is None or old.model_dump(exclude_none=True) != tool.model_dump(
            exclude_none=True
        ):
            changed.append(tool)
    return changed


def find_reference_problems(
    generated: PolicyDocument,
    current: Optional[PolicyDocument],
    inventory: ToolInventory,
) -> List[ReferenceProblem]:
    """Find servers, tools and arguments a proposal names but the account lacks.

    Only tools the proposal adds or edits are checked, so a stale entry the
    account already had does not block an unrelated change. Built-in, HTTP
    and agent tools are not MCP tools and are not checked here.

    Args:
        generated: The proposed policy.
        current: The account's current policy, if known.
        inventory: The account's MCP tool inventory.

    Returns:
        Problems, empty when every reference resolves.
    """
    problems: List[ReferenceProblem] = []
    for tool in _changed_tools(generated, current):
        source = _source(tool)
        if is_known_tool_source(source) and source.lower() != "mcp":
            continue
        server, found = inventory.find(source, tool.name)
        if source.lower() != "mcp" and server is None:
            problems.append(
                ReferenceProblem(
                    kind="unknown_server",
                    server=source,
                    tool=tool.name,
                    message=f'There is no MCP server named "{source}".',
                )
            )
            continue
        if found is None:
            where = f' on "{server.name}"' if server else ""
            problems.append(
                ReferenceProblem(
                    kind="unknown_tool",
                    server=server.name if server else None,
                    tool=tool.name,
                    message=f'There is no tool "{tool.name}"{where}.',
                )
            )
            continue
        for condition in tool.conditions or []:
            for path in _condition_paths(condition.expression):
                if not _schema_has_path(found.input_schema, path.split(".")):
                    path = path.replace(".[]", "[]")
                    problems.append(
                        ReferenceProblem(
                            kind="unknown_argument",
                            server=server.name if server else None,
                            tool=tool.name,
                            argument=path,
                            message=(f'"{tool.name}" has no argument "{path}".'),
                        )
                    )
    return problems


def unlisted_argument_warnings(
    generated: PolicyDocument,
    current: Optional[PolicyDocument],
    inventory: ToolInventory,
) -> List[str]:
    """Warn about conditions on keys inside free-form objects.

    Such keys pass the reference check (the schema does not list what a
    free-form object holds), but the model may have made them up. Keys the
    catalog knows (money arguments) are not warned about.

    Returns:
        One plain sentence per tool with unlisted keys.
    """
    warnings: List[str] = []
    for tool in _changed_tools(generated, current):
        server, found = inventory.find(_source(tool), tool.name)
        if found is None:
            continue
        known = {a.argument for a in server.amounts_for(tool.name)} if server else set()
        unlisted = sorted(
            {
                path.replace(".[]", "[]")
                for condition in tool.conditions or []
                for path in _condition_paths(condition.expression)
                if path not in known
                and not _schema_has_path(
                    found.input_schema, path.split("."), listed=True
                )
            }
        )
        if unlisted:
            warnings.append(
                f"{tool.name}: the tool's schema does not list "
                + ", ".join(unlisted)
                + ". Check that calls really send these, or the rule may "
                "never match or always match."
            )
    return warnings


def problems_feedback(
    problems: Iterable[ReferenceProblem], inventory: ToolInventory
) -> str:
    """Explain problems to the model so a retry can fix them."""
    lines = [p.message for p in problems]
    lines.append(
        "Use only the servers, tools and argument names listed under "
        "MCP TOOLS THIS ACCOUNT HAS. Tool names available: "
        + ", ".join(
            f"{s.name}/{t}" for s in inventory.servers.values() for t in s.tools
        )[:4000]
    )
    return "\n".join(lines)


# ----------------------------------------------------------------------
# Plain words
# ----------------------------------------------------------------------


def _literal_list(raw: str) -> Optional[List[Any]]:
    try:
        value = json.loads(f"[{raw}]".replace("'", '"'))
    except ValueError:
        return None
    return value if isinstance(value, list) else None


def _literal(raw: str) -> Any:
    try:
        return json.loads(raw.strip().replace("'", '"'))
    except ValueError:
        return raw.strip()


def _format_values(values: Sequence[Any], limit: int = 3) -> str:
    shown = [str(v) for v in values[:limit]]
    rest = len(values) - len(shown)
    text = ", ".join(shown)
    return f"{text} and {rest} more" if rest > 0 else text


def describe_condition(
    expression: str,
    hints: Sequence[CatalogHint] = (),
    amounts: Sequence[CatalogAmount] = (),
) -> str:
    """Say in plain words which calls a condition picks.

    Args:
        expression: A simple or CEL condition over ``args``.
        hints: Catalog hints for the tool, to name known intents.

    Returns:
        A phrase such as ``for a refund`` or ``when livemode is true``;
        empty for a condition that matches every call.
    """
    text = (expression or "").strip()
    if not text or text.lower() == "true":
        return ""
    for amount in amounts:
        guarded = split_guarded_amount(text, amount)
        if guarded is not None:
            prefix, comparison = guarded
            subject = describe_condition(prefix, hints, amounts)
            threshold = describe_condition(comparison, (), (amount,))
            return f"{subject} {threshold} or when no amount is provided".strip()
    if "&&" in text and "||" not in text and "(" not in text:
        phrases = [
            describe_condition(part, hints, amounts) for part in text.split("&&")
        ]
        sentence = phrases[0]
        for phrase in phrases[1:]:
            if sentence.startswith("for ") and phrase.startswith("when "):
                sentence = f"{sentence} {phrase}"
            else:
                sentence = f"{sentence} and {phrase.removeprefix('when ')}"
        return sentence
    order = _ORDER_RE.match(text)
    if order:
        argument, operator, raw = order.groups()
        amount = next((a for a in amounts if a.argument == argument), None)
        if amount:
            main = float(raw) / amount.minor_units
            return (
                f"when the amount is {_ORDER_WORDS[operator]} {main:,.2f} "
                f"in the payment's currency ({raw} {amount.units_label})"
            )
        return f"when {argument} is {_ORDER_WORDS[operator]} {raw}"
    in_list = _IN_LIST_RE.match(text)
    if in_list:
        argument, raw = in_list.group(1), in_list.group(2)
        values = _literal_list(raw)
        if values is not None:
            for hint in hints:
                if (
                    hint.argument == argument
                    and hint.values
                    and set(map(str, values)) == set(map(str, hint.values))
                ):
                    return f"for {hint.label}"
            return f"when {argument} is one of {_format_values(values)}"
    equals = _EQUALS_RE.match(text)
    if equals and "&&" not in text and "||" not in text:
        argument, operator, raw = equals.groups()
        value = _literal(raw)
        if operator == "==":
            for hint in hints:
                if (
                    hint.argument == argument
                    and hint.values is None
                    and (hint.equals == value)
                ):
                    return f"for {hint.label}"
            return f"when {argument} is {json.dumps(value) if not isinstance(value, str) else value}"
        return f"when {argument} is not {value}"
    return f"when {text}"


def split_guarded_amount(
    expression: str, amount: CatalogAmount
) -> Optional[Tuple[str, str]]:
    """Split a trailing amount test in the form recommended by the catalog."""
    if not amount.omission_examples:
        return None
    missing = r"\s*\|\|\s*".join(map(re.escape, amount.missing_tests()))
    match = re.fullmatch(
        rf"(?:(.+?)\s*&&\s*)?\(\s*{missing}\s*\|\|\s*([^|]+?)\s*\)",
        expression,
    )
    if match is None:
        return None
    order = _ORDER_RE.fullmatch(match[2])
    if order is None or order[1] != amount.argument or "||" in (match[1] or ""):
        return None
    return (match[1] or "").strip(), match[2]


def _action(condition: ToolCondition) -> str:
    """The condition's action as a plain string (the schema may keep enums)."""
    action = condition.action
    return str(getattr(action, "value", action))


def describe_action(action: str, workflow: Optional[str]) -> str:
    """Plain words for a rule action."""
    if action == "require_approval":
        return f"ask for approval using {workflow or 'the default approval route'}"
    if action == "deny":
        return "block the call"
    return "let it run without approval"


#: What an agent does when it calls a native tool, for rule sentences.
_NATIVE_VERBS = {
    "bash": ("runs a shell command", "command"),
    "shell": ("runs a shell command", "command"),
    "read": ("reads a file", "file"),
    "write": ("writes a file", "file"),
    "edit": ("edits a file", "file"),
    "multiedit": ("edits a file", "file"),
    "webfetch": ("fetches a web page", "address"),
    "websearch": ("searches the web", "search"),
    "glob": ("lists files", "pattern"),
    "grep": ("searches files", "search"),
}

#: ``args.x.contains('v')`` and its string-test siblings.
_STRING_TEST_RE = re.compile(
    r"""^args\.[\w.]+\.(contains|startsWith|endsWith|matches)\(\s*(['"])(.*)\2\s*\)$"""
)
_STRING_TEST_WORDS = {
    "contains": "contains",
    "startsWith": "starts with",
    "endsWith": "ends with",
    "matches": "matches the pattern",
}


def _native_phrase(expression: str) -> str:
    """Plain words for a condition on a native tool's argument."""
    text = (expression or "").strip()
    if not text or text.lower() == "true":
        return ""
    match = _STRING_TEST_RE.match(text)
    if match:
        return f"that {_STRING_TEST_WORDS[match.group(1)]} {match.group(3)}"
    equals = _EQUALS_RE.match(text)
    if equals and equals.group(2) == "==":
        return f"that is {_literal(equals.group(3))}"
    return "that matches the condition under Exact rule"


def describe_native_rule(
    tool_name: str, condition: Optional[ToolCondition], workflow: Optional[str]
) -> str:
    """One sentence for a rule on a tool the agent runs itself.

    Example: ``When an agent runs a shell command that contains
    api.stripe.com: block it.``
    """
    verb, _ = _NATIVE_VERBS.get(
        tool_name.lower(), (f"uses its {tool_name} tool", "call")
    )
    phrase = _native_phrase(condition.expression if condition else "")
    action = _action(condition) if condition else "require_approval"
    outcome = {
        "deny": "block it",
        "allow": "let it run",
    }.get(action, f"ask for approval using {workflow or 'the default approval route'}")
    head = f"When an agent {verb}"
    if phrase:
        head = f"{head} {phrase}"
    return f"{head}: {outcome}."


def describe_rule(
    *,
    server_label: str,
    tool_name: str,
    condition: Optional[ToolCondition],
    workflow: Optional[str],
    hints: Sequence[CatalogHint] = (),
    amounts: Sequence[CatalogAmount] = (),
) -> str:
    """One sentence for one rule.

    Example: ``When any agent calls Stripe stripe_api_write for a refund:
    ask for approval using Default Approval Route.``
    """
    if is_known_tool_source(server_label) and server_label.lower() != "mcp":
        return describe_native_rule(tool_name, condition, workflow)
    phrase = describe_condition(
        condition.expression if condition else "", hints, amounts
    )
    action = _action(condition) if condition else "require_approval"
    subject = f"When any agent calls {server_label} {tool_name}"
    if phrase:
        subject = f"{subject} {phrase}"
    return f"{subject}: {describe_action(action, workflow)}."


def describe_changes(
    generated: PolicyDocument,
    current: Optional[PolicyDocument],
    inventory: ToolInventory,
) -> List[Dict[str, Any]]:
    """Describe each tool a proposal adds or edits, in plain words.

    Args:
        generated: The proposed policy.
        current: The current policy.
        inventory: The account's MCP tool inventory.

    Returns:
        One entry per changed tool: server, tool, sentences and the exact
        rules (expression, action, workflow).
    """
    before = {_tool_key(t): t for t in (current.tools or [])} if current else {}
    changes: List[Dict[str, Any]] = []
    for tool in _changed_tools(generated, current):
        server, _ = inventory.find(_source(tool), tool.name)
        label = server.name if server else (tool.source or "")
        hints = server.hints_for(tool.name) if server else []
        amounts = server.amounts_for(tool.name) if server else []
        old = before.get(_tool_key(tool))
        old_conditions = {
            (c.expression, _action(c)) for c in ((old.conditions or []) if old else [])
        }
        sentences: List[str] = []
        rules: List[Dict[str, Any]] = []
        if old is not None and old.enabled and not tool.enabled:
            sentences.append(f"Turn off {label} {tool.name} for every agent.")
        for condition in tool.conditions or []:
            rule = {
                "expression": condition.expression,
                "action": _action(condition),
                "approval_workflow": tool.approval_workflow
                if _action(condition) == "require_approval"
                else None,
                "new": (condition.expression, _action(condition)) not in old_conditions,
                "summary": describe_rule(
                    server_label=label,
                    tool_name=tool.name,
                    condition=condition,
                    workflow=tool.approval_workflow,
                    hints=hints,
                    amounts=amounts,
                ),
            }
            rules.append(rule)
            if rule["new"]:
                sentences.append(rule["summary"])
        new_conditions = {(c.expression, _action(c)) for c in (tool.conditions or [])}
        for expression, action in old_conditions - new_conditions:
            removed = ToolCondition(expression=expression, action=action)
            sentences.append(
                "No longer: "
                + describe_rule(
                    server_label=label,
                    tool_name=tool.name,
                    condition=removed,
                    workflow=old.approval_workflow if old else None,
                    hints=hints,
                    amounts=amounts,
                )
            )
        if not tool.conditions and tool.approval_workflow and tool.enabled:
            sentences.append(
                describe_rule(
                    server_label=label,
                    tool_name=tool.name,
                    condition=None,
                    workflow=tool.approval_workflow,
                    hints=hints,
                    amounts=amounts,
                )
            )
        changes.append(
            {
                "server": server.name if server else tool.source,
                "server_label": label,
                "tool": tool.name,
                "sentences": sentences,
                "rules": rules,
            }
        )
    return changes
