"""Compile a closed set of inspection intents into ordered rules and test cases."""

import json
import re
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from preloop.services.code_call_profiles import resolve_profile
from preloop.services.policy.schema import ConditionAction, ConditionType, ToolCondition
from preloop.services.policy_references import InventoryServer, InventoryTool
from preloop.services.rule_edit import ProposedRule, RuleEditError
from preloop.services.sql_inspection import SQL_TOOLS, sql_profile
from preloop.services.tool_access_intent import class_actions

SPLIT = {"read": "allow", "write": "require_approval"}
ASK = "require_approval"
Sample = tuple[str, dict[str, Any], str]


@dataclass
class InspectionDraft:
    """Trusted predicates plus independent examples of the requested behavior."""

    rules: list[ProposedRule]
    samples: list[Sample]


def capability(server: InventoryServer, tool: InventoryTool) -> tuple[str, str] | None:
    """Resolve the actual upstream interface. A tool name alone is insufficient."""
    name, schema = tool.upstream_name, tool.input_schema
    if tool.shadowed or not isinstance(schema, dict):
        return None
    if name in SQL_TOOLS or tool.sql_setting is not None:
        sql = sql_profile(name, schema, tool.sql_setting)
        return ("sql", sql.argument) if sql else None
    profile = resolve_profile(server.url, name, schema, tool.inspection_setting)
    if profile:
        return ("cloudflare" if profile.request else "fetch", profile.argument)
    host = urlsplit(server.url).hostname
    fields = schema.get("properties") or {}
    if not isinstance(fields, dict):
        return None
    if (
        host == "mcp.posthog.com"
        and name == "exec"
        and isinstance(fields.get("command"), dict)
        and fields["command"].get("type") == "string"
    ):
        return ("posthog", "command")
    if (
        host == "connect.composio.dev"
        and name == "COMPOSIO_MULTI_EXECUTE_TOOL"
        and isinstance(fields.get("tools"), dict)
        and fields["tools"].get("type") == "array"
    ):
        return ("composio", "tools")
    return None


_CHOICES = {
    "sql": 'For read-only SQL with writes or unknown functions requiring approval return {"intent":"strict_sql"}.',
    "posthog": 'For permitting only discovery (literal tools command) and reviewing other commands return {"intent":"discovery"}.',
    "composio": 'For allowing only nonempty batches of SLACK_SEND_MESSAGE to one named channel and reviewing everything else return {"intent":"slack_batch","channel":"<exact ID>"}.',
    "fetch": 'For only GET requests with other or unknown methods requiring approval return {"intent":"get_only"}. For an explicit path include "path" with the exact path. For read-only requests use {"intent":"reads"}. Add "deny_delete":true if deletes must be denied.',
}
_CHOICES["cloudflare"] = (
    _CHOICES["fetch"]
    + ' For listing zones use {"intent":"get_only","path":"/zones"}. Preserve any delete denial.'
)


def _intent(kind: str, complete: Callable[[str], str]) -> dict[str, Any]:
    instruction = (
        "Select one supported policy. Output a single JSON object only. "
        "Do not write source code, expressions, YAML or explanations. "
        + _CHOICES[kind]
        + ' If any restriction cannot be represented, including an extra scope, target, or exception, return {"intent":"unsupported"}.'
    )
    try:
        answer = json.loads(complete(instruction))
    except (ValueError, TypeError) as exc:
        raise RuleEditError(
            "Could not identify a supported inspection policy."
        ) from exc
    if not isinstance(answer, dict):
        raise RuleEditError("Expected an inspection policy.")
    return answer


def _requested_grant(kind: str, prompt: str) -> dict[str, Any]:
    """Bound the model's authority to a complete, affirmative grant and fallback.

    Parse whole clauses, not keywords. In particular, "after approval" cannot
    qualify a grant. Unknown qualifiers or conflicting clauses need clarification.
    """
    invalid = RuleEditError(
        "Specify what may run without approval, then what needs review. "
        "For example, allow GET requests only. Require approval for everything else."
    )
    text = " ".join(prompt.split()).rstrip(".! ")
    clauses = re.split(
        r"(?:[.,;] *(?:and |but )?| (?:and|but) )(?=(?:deny|block|forbid|ask|require|review|hold|request)\b)",
        text,
        flags=re.I,
    )
    if len(clauses) not in (2, 3):
        raise invalid
    grant = re.fullmatch(
        r"(?:please )?(?:only )?(?:allow|permit|let agents) (?:only )?(.+?)"
        r"(?: only)?(?: without (?:approval|asking|review))?",
        clauses[0],
        re.I,
    )
    if not grant:
        raise invalid
    subject = grant[1]
    result: dict[str, Any]
    if kind == "sql" and re.fullmatch(
        r"(?:safe |strict )?read[- ]only (?:sql|queries|sql queries)", subject, re.I
    ):
        result = {"intent": "strict_sql"}
    elif kind == "posthog" and re.fullmatch(
        r"(?:tool )?discovery|the tools command", subject, re.I
    ):
        result = {"intent": "discovery"}
    elif kind == "composio":
        batch = re.fullmatch(
            r"(?:non[- ]?empty )?batches where every action (?:is|sends a slack message with) "
            r"SLACK_SEND_MESSAGE to (?:channel )?([CG][A-Z0-9_]{2,63})",
            subject,
            re.I,
        )
        if not batch:
            raise invalid
        result = {"intent": "slack_batch", "channel": batch[1]}
    elif kind in ("fetch", "cloudflare"):
        get = re.fullmatch(
            r"(?:scripts (?:that |which )?(?:only )?make )?GET(?: requests?)?(?: (?:to |on )?(/[a-zA-Z0-9_/-]{1,180}))?",
            subject,
            re.I,
        )
        if get:
            result = {"intent": "get_only"}
            if get[1]:
                result["path"] = get[1]
        elif kind == "cloudflare" and re.fullmatch(
            r"list(?:ing)? zones", subject, re.I
        ):
            result = {"intent": "get_only", "path": "/zones"}
        elif re.fullmatch(
            r"reads|read[- ]only (?:calls|requests|scripts)", subject, re.I
        ):
            result = {"intent": "reads"}
        else:
            raise invalid
    else:
        raise invalid

    review = False
    for clause in clauses[1:]:
        if kind in ("fetch", "cloudflare") and re.fullmatch(
            r"(?:deny|block|forbid) (?:all )?deletes?", clause, re.I
        ):
            result["deny_delete"] = True
        elif not review and re.fullmatch(
            r"(?:(?:ask for |require |request )(?:human )?(?:approval|review) (?:for|on) |ask for |review |hold )"
            r"(?:(?:anything|everything) else|(?:all )?other (?:calls|commands|operations|requests|methods|changes|or unknown methods)|others|writes|changes)"
            r"(?: (?:and|or) (?:anything (?:unclear|unknown)|unknown methods|unverified functions|(?:any function that is|functions that are) not known to be safe))?",
            clause,
            re.I,
        ):
            review = True
        else:
            raise invalid
    if not review:
        raise invalid
    return result


def compile_inspection(
    server: InventoryServer,
    tool: InventoryTool,
    prompt: str,
    complete: Callable[[str], str] | None,
) -> InspectionDraft | None:
    """Translate a scoped request without accepting model-authored predicates."""
    route = capability(server, tool)
    if not route:
        return None
    kind, arg = route
    actions = class_actions(prompt, server.name)
    text = " ".join(prompt.lower().split()).strip(".! ")
    if complete is None:
        # Multi-tool class expansion never calls a model per executor.
        if actions != SPLIT or kind not in ("sql", "fetch", "cloudflare"):
            return None
        answer: dict[str, Any] = {"intent": "strict_sql" if kind == "sql" else "reads"}
    elif re.fullmatch(
        r"(?:please )?(?:(?:require|ask for|request) (?:human )?(?:approval|review) (?:for|on|before)|review|hold) "
        r"(?:every|each|all|any) (?:calls?|requests?|operations?|invocations?)(?: (?:on|of|to) this tool)?",
        text,
    ):
        rule = ProposedRule(
            tool.name,
            server.name,
            ToolCondition(
                expression="true",
                action=ConditionAction.REQUIRE_APPROVAL,
                description="Require approval for every call",
                condition_type=ConditionType.SIMPLE,
            ),
        )
        return InspectionDraft(
            [rule],
            [("Every call", {arg: [] if kind == "composio" else "example"}, ASK)],
        )
    elif re.fullmatch(
        r"(?:please )?(?:deny|allow|block) (?:every|all) (?:calls?|requests?)", text
    ):
        return None
    else:
        grant = _requested_grant(kind, prompt)
        answer = _intent(kind, complete)
        if answer != grant:
            raise RuleEditError(
                "The suggested exception did not match the requested operation. Review the method, resource and approval conditions."
            )
    intent = answer.get("intent")
    samples: list[Sample] = []
    rules: list[ProposedRule] = []

    def add(expr: str, action: str, description: str) -> None:
        rules.append(
            ProposedRule(
                tool.name,
                server.name,
                ToolCondition(
                    expression=expr,
                    action=ConditionAction(action),
                    description=description,
                    condition_type=ConditionType.CEL,
                ),
            )
        )

    invalid = RuleEditError(
        "This request cannot be represented by the available inspection rules. Specify a supported read or approval policy."
    )
    if kind == "sql" and answer == {"intent": "strict_sql"}:
        predicate = "sql.strict_read_only"
        summary = "strictly read-only SQL"
        samples = [
            ("Count rows", {arg: "SELECT count(*) FROM orders"}, "allow"),
            ("Unverified function", {arg: "SELECT custom_report()"}, ASK),
            ("Update rows", {arg: "UPDATE orders SET status = 'paid'"}, ASK),
        ]
    elif kind == "posthog" and answer == {"intent": "discovery"}:
        predicate = 'args.command == "tools"'
        summary = "the exact tools discovery command"
        samples = [
            ("Discover tools", {arg: "tools"}, "allow"),
            ("Other command", {arg: "help"}, ASK),
        ]
    elif (
        kind == "composio"
        and intent == "slack_batch"
        and set(answer) == {"intent", "channel"}
    ):
        channel = answer["channel"]
        if (
            not isinstance(channel, str)
            or not re.fullmatch(r"[CG][A-Z0-9_]{2,63}", channel)
            or re.findall(r"\b[CG][A-Z0-9_]{2,63}\b", prompt) != [channel]
        ):
            raise invalid
        predicate = (
            'size(args.tools) > 0 && args.tools.all(t, t.tool_slug == "SLACK_SEND_MESSAGE" && t.arguments.channel == '
            + json.dumps(channel)
            + ")"
        )
        summary = f"Slack sends exclusively to {channel}"

        def send(target: str) -> dict[str, Any]:
            return {
                "tool_slug": "SLACK_SEND_MESSAGE",
                "arguments": {"channel": target, "text": "Example"},
            }

        samples = [
            ("Allowed channel", {arg: [send(channel)]}, "allow"),
            ("Mixed channels", {arg: [send(channel), send(channel + "X")]}, ASK),
            ("Empty batch", {arg: []}, ASK),
        ]
    elif (
        kind in ("cloudflare", "fetch")
        and intent in ("reads", "get_only")
        and set(answer) <= {"intent", "path", "deny_delete"}
    ):
        path = answer.get("path")
        deny = answer.get("deny_delete", False)
        if not isinstance(deny, bool):
            raise invalid
        if deny:
            add(
                'code.requests.exists(r, r.method == "DELETE")',
                "deny",
                "Block a detected DELETE",
            )
        predicate = "code.read_only"
        summary = "fully inspected reads"
        if intent == "get_only":
            predicate += ' && code.requests.all(r, r.method == "GET")'
            summary = "fully inspected GET requests"
        if path:
            predicate += f" && code.requests.all(r, r.path == {json.dumps(path)})"
            summary += f" to {path}"
        target = path or "/example"

        def request(method: str, url: str = target) -> str:
            if kind == "cloudflare":
                return f'cloudflare.request({{method:{method},path:"{url}"}})'
            return f'fetch("{url}",{{method:{method}}})'

        def script(*calls: str) -> dict[str, str]:
            return {
                arg: "async () => { "
                + "; ".join("await " + call for call in calls)
                + "; }"
            }

        read = request('"GET"')
        samples = [
            (f"GET {target}", script(read), "allow"),
            ("Read and update", script(read, request('"PUT"')), ASK),
            ("Delete", script(request('"DELETE"')), "deny" if deny else ASK),
            ("Unknown method", script(request("options.method")), ASK),
        ]
        if path:
            samples.append(
                (
                    "Another path in the same script",
                    script(read, request('"GET"', target + "/other")),
                    ASK,
                )
            )
    else:
        raise invalid
    add(f"!({predicate})", ASK, f"Require approval except for {summary}")
    add(predicate, "allow", f"Allow {summary}")
    return InspectionDraft(rules, samples)
