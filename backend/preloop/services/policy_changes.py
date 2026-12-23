"""Translate management edits to the policy importer's validated upserts."""

import hashlib
import json
from difflib import SequenceMatcher
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.schemas.management_tools import Change, RuleOperation
from preloop.services.classifier_detector.validation import check_policy_classifiers
from preloop.services.policy import (
    PolicyApplier,
    compute_policy_diff,
    load_policy_from_string,
)
from preloop.services.policy.schema import (
    DefaultsDefinition,
    PolicyDocument,
    ToolCondition,
)
from preloop.services.policy_references import (
    InventoryServer,
    InventoryTool,
    ToolInventory,
    build_tool_inventory,
    condition_arguments,
    _schema_has_path,
)
from preloop.services.rule_edit import EditScope, run_examples, _decide
from preloop.services.server_rule_suggestions import (
    Action,
    DraftRule,
    rule_problem,
    _sample,
)

Json = dict[str, Any]
RANK = {"allow": 0, "require_approval": 1, "deny": 2}


class PolicyDraftError(ValueError):
    """A caller-correctable policy edit rejected before replay or submission."""


def canonical(value: Any) -> str:
    """Serialize immutable inputs independently of JSONB key order."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    """Fingerprint a review base or authenticated principal."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def base_digest(policy: PolicyDocument) -> str:
    """Ignore export timestamps and database ordering of independent routes."""
    data = policy.model_dump(mode="json", exclude={"metadata"})
    for key in (
        "tools",
        "mcp_servers",
        "tool_sets",
        "approval_workflows",
        "resource_shares",
    ):
        if data.get(key):
            data[key].sort(key=canonical)
    return digest(data)


def inventory_for_review(db: Session, account: UUID) -> ToolInventory:
    """Include built-in and native tool schemas in the editor inventory."""
    from preloop.api.endpoints.tools import BUILTIN_TOOLS
    from preloop.models.crud import crud_tool_configuration
    from preloop.tools.native_defs import NATIVE_TOOLS

    inventory = build_tool_inventory(db, str(account))
    inventory.servers["builtin"] = InventoryServer(
        name="builtin",
        url="",
        tool_prefix=None,
        catalog=None,
        tools={
            item["name"]: InventoryTool(
                item["name"], item["name"], "", item.get("schema") or {}
            )
            for item in BUILTIN_TOOLS
        },
    )
    native = InventoryServer(
        name="agent",
        url="",
        tool_prefix=None,
        catalog=None,
        tools={
            item["name"]: InventoryTool(
                item["name"],
                item["name"],
                item["description"],
                {"type": "object", "properties": item["parameters"]},
            )
            for item in NATIVE_TOOLS
        },
    )
    for config in crud_tool_configuration.get_by_source(db, str(account), "agent"):
        if config.managed_agent_id is None and config.tool_name not in native.tools:
            native.tools[config.tool_name] = InventoryTool(
                config.tool_name,
                config.tool_name,
                config.tool_description or "",
                config.tool_schema or {},
            )
    inventory.servers["agent"] = native
    return inventory


def edit(data: Json, operation: RuleOperation, inventory: ToolInventory) -> None:
    """Apply one ordered edit in memory, failing on missing or ambiguous targets."""
    if operation.server in ("agent", "builtin") and not operation.tool:
        raise PolicyDraftError("Select an individual built-in or native tool")
    if operation.defaults:
        if operation.defaults.keys() - DefaultsDefinition.model_fields.keys():
            raise PolicyDraftError("Unknown default")
        data.setdefault("defaults", {}).update(operation.defaults)
        return
    rule = operation.rule or {}
    if operation.tool_set:
        target = next(
            (s for s in data.get("tool_sets", []) if s["slug"] == operation.tool_set),
            None,
        )
        if not target:
            raise PolicyDraftError("Unknown tool set")
        key = {"server": operation.server, "tool_name": operation.tool}
        rules = target["rules"]
        prior = next(
            (r for r in rules if all(r.get(k) == v for k, v in key.items())), None
        )
        if (prior is None) != (operation.op == "add"):
            raise PolicyDraftError("Tool set rule already exists or is missing")
        if prior:
            rules.remove(prior)
        if operation.op != "remove":
            if rule.keys() != {"decision"}:
                raise PolicyDraftError("A set rule requires a decision")
            rules.append({**key, **rule})
        return
    server = inventory.servers.get(operation.server or "builtin")
    if not server or not server.tools:
        raise PolicyDraftError("Unknown server or no callable tools")
    if operation.rule is not None and (
        "action" not in rule or rule.keys() - ToolCondition.model_fields.keys()
    ):
        raise PolicyDraftError("Provide a tool condition with an explicit action")
    tools = data.setdefault("tools", [])
    for name in [operation.tool] if operation.tool else server.tools:
        if name not in server.tools:
            raise PolicyDraftError(f"Unknown tool {name}")
        tool = next(
            (t for t in tools if t["source"] == server.name and t["name"] == name), None
        )
        if tool is None:
            tool = {"name": name, "source": server.name}
            if server.name not in ("builtin", "agent"):
                tool["upstream_name"] = server.tools[name].upstream_name
            tools.append(tool)
        conditions = tool.setdefault("conditions", [])
        index = operation.index if operation.index is not None else len(conditions)
        if index > len(conditions) or (
            index == len(conditions) and operation.op != "add"
        ):
            raise PolicyDraftError(f"No condition at index {index} on {name}")
        if operation.op == "add":
            conditions.insert(index, rule)
        elif operation.op == "replace":
            conditions[index] = rule
        else:
            conditions.pop(index)


def parse(text: str, *, draft: bool = False) -> PolicyDocument:
    """Use the same parser and CEL validation as console and CLI import."""
    policy, result = load_policy_from_string(text)
    if not policy or not result.is_valid:
        error_type = PolicyDraftError if draft else ValueError
        raise error_type(
            "; ".join(f"{e.path} {e.message}" for e in result.errors)[:1500]
        )
    return policy


def _identity(section: str, item: Json) -> tuple[str, ...]:
    """Use the identity fields of compute_policy_diff."""
    if section == "tool_sets":
        return (item["slug"],)
    return (item["name"], item.get("source", ""))


def prepare(
    db: Session, account: UUID, actor: UUID, current: PolicyDocument, change: Change
) -> tuple[PolicyDocument, PolicyDocument, Json]:
    """Return effective policy, minimal import and immutable review evidence."""
    inventory = inventory_for_review(db, account)
    data = current.model_dump(mode="json", exclude_none=True)
    operations = change.operations or []
    for index, operation in enumerate(operations, 1):
        try:
            if operation.tool and not operation.tool_set and operation.rule is not None:
                ToolCondition.model_validate(operation.rule)
            edit(data, operation, inventory)
        except (PolicyDraftError, ValidationError) as exc:
            if isinstance(exc, ValidationError):
                issue = exc.errors()[0]
                field = ".".join(map(str, issue["loc"]))
                detail = f"{field} — {issue['msg']}"
            else:
                detail = str(exc)
            source = operation.server or "builtin"
            raise PolicyDraftError(
                f"Rule {index} ({source}/{operation.tool or '*'}). {detail}"
            ) from exc
    # Only the incoming draft is caller input. Failure to validate the
    # merged policy or the generated import is an operational error.
    incoming = parse(change.yaml or canonical(data), draft=True)
    live = current.model_dump(mode="json", exclude_none=True)
    patch: Json = {"metadata": {"name": "Policy proposal"}}
    # CLI apply without --prune preserves omitted named entries. Never rewrite
    # untouched rules or workflows just because a client sent an entire export.
    for section, value in incoming.model_dump(mode="json", exclude_none=True).items():
        if section in ("metadata", "version"):
            continue
        if section in ("tools", "tool_sets", "mcp_servers", "approval_workflows"):
            items = {_identity(section, i): i for i in live.get(section, [])}
            updates = {_identity(section, i): i for i in value}
            if len(items) != len(live.get(section, [])):
                raise ValueError(f"Duplicate {section} identity")
            if len(updates) != len(value):
                raise PolicyDraftError(f"Duplicate {section} identity")
            changed = [v for k, v in updates.items() if items.get(k) != v]
            if changed:
                patch[section] = changed
                live[section] = list((items | updates).values())
        elif live.get(section) != value:
            patch[section] = live[section] = value
    # The importer resolves stable server IDs before names. Reject any alias
    # that would send a reviewed write to a different route.
    server_ids = {
        str(s.server_id): s.name for s in current.mcp_servers or [] if s.server_id
    }
    for entry in patch.get("tools", []) + patch.get("mcp_servers", []):
        if entry.get("server_id") and server_ids.get(entry["server_id"]) != entry.get(
            "source", entry["name"]
        ):
            raise PolicyDraftError("Server identity does not match the reviewed name")
    paths = {(i["name"], i["source"]) for i in live.get("tools", [])}
    if len({f"{name},source={source}" for name, source in paths}) != len(paths):
        raise ValueError("Ambiguous tool diff path")
    effective = parse(canonical(live))
    diff = compute_policy_diff(current, effective)
    if not diff.has_changes:
        raise PolicyDraftError("No policy changes")
    if any(
        s.get("auth_config") not in (None, {"redacted": True})
        for s in patch.get("mcp_servers", [])
    ):
        raise PolicyDraftError("Configure credentials separately in the console")
    # Keep dependent detectors and model rules together for schema validation.
    if "model_io" in patch and "sensitive_data" in live:
        patch["sensitive_data"] = live["sensitive_data"]
    document = parse(canonical(patch))
    check = check_policy_classifiers(db, account, effective)
    if check.errors:
        raise ValueError("; ".join(e.message for e in check.errors))
    result = PolicyApplier(db, account_id=account, actor_id=actor).apply(
        document, dry_run=True
    )
    if not result.success:
        raise ValueError("; ".join(result.errors))
    for group in document.tool_sets or []:
        for binding in group.rules:
            route = inventory.servers.get(binding.server or "builtin")
            if not route or not any(
                t.upstream_name == binding.tool_name for t in route.tools.values()
            ):
                raise PolicyDraftError(f"Unknown tool set route {binding.tool_name}")
    examples = []
    for source in sorted({t.source for t in document.tools or []}):
        server = inventory.servers.get(source)
        tools = [t for t in document.tools or [] if t.source == source]
        if not server:
            raise ValueError(f"No schema available for {source}")
        for tool in tools:
            if tool.name not in server.tools:
                raise PolicyDraftError(f"Unknown tool {tool.name}")
            if (
                tool.upstream_name
                and tool.upstream_name != server.tools[tool.name].upstream_name
            ):
                raise PolicyDraftError("Tool name does not match upstream route")
            for condition in tool.conditions or []:
                if source == "builtin":
                    for path in condition_arguments(condition.expression):
                        if not _schema_has_path(
                            server.tools[tool.name].input_schema, path.split(".")
                        ):
                            raise PolicyDraftError(
                                f"Unknown argument {path} on {tool.name}"
                            )
                draft = DraftRule(
                    tool=tool.name,
                    action=cast(Action, condition.action),
                    expression=condition.expression,
                )
                if error := rule_problem(draft, server, inventory):
                    raise PolicyDraftError(f"{source}/{tool.name}. {error}")
        scope = EditScope(server, [(source.lower(), t.name) for t in tools], broad=True)
        # A non-catalogue tool still gets a sample from its input schema.
        covered = {item.tool for item in server.examples()}
        for tool in tools:
            if tool.name not in covered:
                sample = _sample(server.tools[tool.name].input_schema)
                args = sample if isinstance(sample, dict) else {}
                key = (source.lower(), tool.name)
                examples.append(
                    {
                        "label": f"{tool.name} (schema sample)",
                        "before": _decide(current, key, args),
                        "after": _decide(effective, key, args),
                    }
                )
        for example in run_examples(current, effective, scope, {}):
            examples.append(
                {
                    "label": example.label,
                    "before": example.before,
                    "after": example.after,
                }
            )
    delta = diff.model_dump(mode="json")
    review = {
        "diff": delta,
        "summary": summarize(delta["changes"]),
        "checks": {
            "schema": "passed",
            "examples": examples,
            "warnings": result.warnings + check.warnings,
        },
    }
    return effective, document, review


def summarize(changes: list[Json]) -> Json:
    """Count individual rule edits. Flag uncertain changes conservatively."""
    counts: Json = dict(added=0, changed=0, removed=0, loosens=False)

    def compare(old: list[Json], new: list[Json]) -> None:
        """Align unchanged conditions so insertions do not shift every rule."""
        matcher = SequenceMatcher(
            None, list(map(canonical, old)), list(map(canonical, new)), autojunk=False
        )
        for tag, i, j, k, l in matcher.get_opcodes():
            if tag == "equal":
                continue
            common = min(j - i, l - k)
            counts["changed"] += common
            counts["removed"] += j - i - common
            counts["added"] += l - k - common
            for a, b in zip(old[i:j], new[k:l], strict=False):
                action = "action" if "action" in a else "decision"
                if RANK.get(b.get(action, ""), 0) < RANK.get(
                    a.get(action, ""), 0
                ) or any(
                    a.get(key) != b.get(key)
                    for key in (a.keys() | b.keys()) - {action, "description"}
                ):
                    counts["loosens"] = True
            if j - i > common or any(
                r.get("action", r.get("decision")) == "allow"
                for r in new[k + common : l]
            ):
                counts["loosens"] = True

    for item in changes:
        path = item["path"]
        old, new = item["old_value"] or {}, item["new_value"] or {}
        if path.startswith(("$.tools[", "$.tool_sets[")):
            key = "rules" if path.startswith("$.tool_sets") else "conditions"
            compare(old.get(key, []), new.get(key, []))
            if (
                old
                and any(
                    old.get(k) != new.get(k)
                    for k in (old.keys() | new.keys()) - {key, "description", "enabled"}
                )
            ) or (not old.get("enabled", True) and new.get("enabled", True)):
                counts["loosens"] = True
        elif path == "$.defaults":
            counts["changed"] += 1
            if (
                RANK[new["unknown_tools"]] < RANK[old.get("unknown_tools", "allow")]
                or (
                    old.get("require_approval_for_new_tools")
                    and not new.get("require_approval_for_new_tools")
                )
                or old.get("default_approval_workflow")
                != new.get("default_approval_workflow")
            ):
                counts["loosens"] = True
        else:
            counts[
                {"add": "added", "modify": "changed", "remove": "removed"}[
                    item["operation"]
                ]
            ] += 1
            counts["loosens"] = True
    return counts
