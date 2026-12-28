"""Finite choices understood by each list's route reader.

Run this module as a script to refresh the browser copy. Prefix * means a
set, + an ordered multi-column sort, and @ a reference requiring a current
resource check. Every other value names a literal choice.
"""

import json
from pathlib import Path

AGENTS = (
    "claude_code claude_desktop codex openclaw gemini_cli geminicli opencode pi "
    "deepseek hermes cursor windsurf vscode copilot_cli antigravity devin "
    "desktop_agent custom api"
)
ARTIFACTS = (
    "screenshot transcript document audio recording screencast generated_file trace"
)
SEEN = "last_10_minutes last_1_hour last_24_hours last_7_days"
MODEL = {
    "health": "Healthy Failing Pending Unknown",
    "range": "last-24h last-7 last-30 last-90 last-365",
    "unpriced": "true",
}
PEOPLE = {
    "state": "active pending expired inactive history",
    "descending": "true",
    "role": "owner admin member viewer",
    "team_id": "@team",
    "tool_set_id": "@set",
}


def sorts(columns: str) -> str:
    """Allow the ascending and descending forms of the same column ids."""
    return " ".join(v for key in columns.split() for v in (key, "-" + key))


ISSUES = {"sort": "name -name state -updated", "status": "open closed"}
ANALYSIS = {**ISSUES, "projects": "* @project"}
TRACKER_STATE = "verified registered manual pending disconnected"

# Keep saved and implicit defaults identical across old and new list links.
DEFAULTS = {
    "activity": {"range": "30d"},
    "delivery": {"range": "30d"},
    "objects": {"range": "30d"},
    "agents": {"sort": "-seen"},
    "connections": {"state": "active", "sort": "-seen"},
    "extensions": {"view": "definitions", "sort": "name"},
    "tools-seen": {"sort": "-last"},
    "files": {"sort": "-name"},
    "sensitive-data": {"sort": "name"},
    "access-rules": {"sort": "name"},
    "ci": {"sort": "name"},
    "sessions": {"sort": "live"},
    "map": {"window": "30d", "idle": "1", "view": "map"},
    "invitations": {"state": "pending"},
    "models": {"range": "last-30", "sort": "name"},
    "providers": {"range": "last-30", "sort": "name"},
    "tools": {"mcp_sort": "name"},
    "runs": {"group": "flow", "range": "30d", "sort": "-started"},
    "runners": {"group": "pool"},
    "flows": {"group": "none", "range": "month", "sort": "-last_run", "view": "list"},
    "spend": {"range": "period", "group": "person", "sort": "amount"},
    "gateway": {"range": "24h"},
    "budgets": {"sort": "scope"},
    "audit": {"range": "24h"},
    "reports": {"days": "all"},
    "keys": {"state": "active", "sort": "-created"},
    "proposals": {"order": "pending", "status": "pending"},
    **{
        page: {"sort": "name"}
        for page in (
            "teams",
            "grants",
            "rules",
            "workflows",
            "sets",
            "native",
            "trackers",
        )
    },
}

OPTIONS = {
    "activity": {
        "range": "24h 7d 30d 1y today this-month",
        "kind": "tool approval session run audit",
        "filter": "errors work",
        "agent_id": "@activity_agent",
    },
    "delivery": {
        "range": "24h 7d 30d 1y today this-month",
        "kind": "pull_request merge_request review artifact issue outcome tool session approval",
        "measure": "recorded definition",
        "outcome_id": "@outcome",
    },
    "objects": {
        "range": "24h 7d 30d 1y today this-month",
        "tab": "agents flows models tools people devices",
        "sort": (
            "name last-active requests spend last-run runs failures "
            "calls last-login last-seen agents"
        ),
        "direction": "asc desc",
    },
    "subscriptions": {},
    "chat": {},
    "roles": {},
    "workers": {
        "result": "exceptions needs_owner failed ended_without_outcome clean stopped",
        "parent": "@parent",
    },
    "webhooks": {"failed": "1"},
    "projects": {
        "tracker": "@tracker",
        "status": TRACKER_STATE,
        "sort": "name -name state group -sync",
    },
    "issues": {**ISSUES, "tracker": "@tracker", "project": "@project"},
    "pulls": {"tracker": "@tracker", "project": "@project"},
    "similar": {
        **ANALYSIS,
        "resolution": "unresolved resolved all",
        "threshold": "score",
    },
    "requirements": {**ANALYSIS, "prompt": "requirement"},
    "dependencies": ANALYSIS,
    "keys": {"state": "active retired all", "sort": sorts("name created expires")},
    "map": {
        "view": "map table",
        "kind": "person device expected agent discovered rule server model flow",
        "evidence": "configured effective observed",
        "person": "@person",
        "window": "24h 7d 30d 1y",
        "idle": "0 1",
    },
    "sessions": {
        "state": "live idle ended",
        "can_continue": "true",
        "agent_kind": AGENTS,
        "agent_id": "@session_agent",
        "workspace_id": "@workspace",
        "source": "cli desktop_agent flow_execution flow_conversation runtime_plugin hosted preloop_agent custom",
        "has_artifacts": "any " + ARTIFACTS,
        "relative_minutes": "minutes",
        "sort": "live started last_activity cost requests",
    },
    "agents": {
        "state": "active suspended decommissioned discovered onboarded ignored",
        "kinds": AGENTS,
        "source": "cli desktop_agent manual discovered managed discovery runtime_plugin "
        "mcp_config api mdm cli_managed_config",
        "coverage": "reported missing",
        "seen": SEEN,
        "group": "true",
        "sort": sorts("name state owner seen"),
    },
    "connections": {
        "state": "active inactive all revoked expired paused retired no_key",
        "kind": "app key ci",
        "seen": SEEN + " never",
        "agent": "@agent",
        "sort": sorts("name state subject kind seen"),
    },
    "ci": {
        "state": "active paused no_key expired retired",
        "action": "flow:trigger execution:read execution:result:read "
        "execution:evidence:read execution:result-export:read execution:stop "
        "execution:review:publish",
        "expiry": "soon expired none",
        "sort": sorts("name state repository expiry"),
    },
    "extensions": {
        "view": "definitions decisions",
        "state": "approved unapproved unknown content_changed content_unverified waiting legacy reported",
        "sort": sorts("name kind devices loaded seen decision"),
        "group": "kind",
        "scope": "user project managed",
        "agent_kind": AGENTS + " mcp_config",
        "agent_id": "@agent",
        "person_id": "@person",
        "attribution": "direct device type",
        "extension_kind": "plugin skill hook command mcp_server subagent",
        "source_kind": "official_marketplace third_party_marketplace git local builtin unknown",
        "capability": "shell files_read files_write network hooks mcp scripts unknown",
    },
    "people": PEOPLE,
    "invitations": {**PEOPLE, "state": PEOPLE["state"] + " all"},
    "teams": {"source": "unassigned", "sort": sorts("name")},
    "grants": {
        "source": "users teams agents direct inherited unassigned",
        "sort": sorts("name"),
    },
    "devices": {
        "runner": "online busy idle asleep offline never",
        "agents": "governed ungoverned none",
        "roster": "expected expected_missing not_on_roster",
        "inventory": "needs_decision not_allowed content_changed none",
        "attention": "offline open",
        "sort": "device last_seen",
        "desc": "1",
        "list": "last_seen",
        "view": "list canvas",
        "window": "5m 1h 24h 7d 30d 90d any",
        "idle": "0 1",
    },
    "tools": {
        "scope": "all",
        "mcp_status": "enabled disabled unavailable",
        "state": "active error disabled",
        "mode": "shared per_member",
        "mcp_rule": "no_rules with_rules require_approval disabled unknown",
        "hint": "read other",
        "mcp_server": "@server",
        "mcp_workflow": "@workflow",
        "mcp_outcome": "allowed approval blocked depends unknown",
        "mcp_kind": "read change unmarked",
        "mcp_sort": sorts("name status no_rule tools mode scan coverage server kind"),
    },
    "models": {
        **MODEL,
        "sort": sorts("name health price provider requests tokens cost gateway"),
        "gateway": "enabled disabled",
        "default_only": "true",
        "provider": "openai anthropic google azure_openai bedrock gemini ollama "
        "openai_compatible openrouter mistral vertex_ai groq azure",
    },
    "providers": {
        **MODEL,
        "sort": sorts("name health models credentials quote"),
        "credential": "Stored Missing Repair Ambient Managed",
    },
    "rules": {
        "state": "on off",
        "outcome": "deny allow require_approval",
        "server": "builtin agent mcp @server",
        "sort": sorts("name source action order"),
    },
    "tools-seen": {
        "state": "pending approved denied",
        "sort": sorts("name state source last count"),
    },
    "files": {"state": "active saved", "sort": sorts("name state time tag")},
    "sensitive-data": {
        "state": "tool.args tool.result model model.request model.response",
        "sort": sorts("name state types source"),
    },
    "access-rules": {"state": "permit forbid", "sort": sorts("name state source")},
    "sets": {"state": "active disabled", "sort": sorts("name selected assigned slug")},
    "native": {
        "native_rule": "with_rules no_rules require_approval allowed blocked",
        "native_agent": "claude-code codex-cli cursor openclaw hermes opencode pi deepseek seen",
        "sort": sorts("name state"),
    },
    "workflows": {
        "state": "Ready Needs_setup",
        "tool": "Inbox Slack Model Webhook Teams Mattermost",
        "sort": sorts("name state reviewers channel timeout used"),
    },
    "flows": {
        "status": "* enabled paused draft retired failing scheduled",
        "preset": "* custom @preset",
        "range": "day week month year",
        "group": "none preset tracker pool state",
        "sort": "+ " + sorts("flow trigger status last_run runs failed tokens cost"),
        "view": "cards list",
    },
    "proposals": {
        "status": "all pending applied rejected stale",
        "order": "pending newest oldest flow",
        "days": "1 7 30 90",
        "group": "true",
        "flow_id": "@flow",
    },
    "trackers": {
        "view": "cards list",
        "provider": "github gitlab jira bitbucket bitbucket_dc azure_devops",
        "sort": sorts("name state provider validation sync checked projects"),
        "status": TRACKER_STATE,
    },
    "runners": {
        "group": "pool owner",
        "state": "online offline paused retired",
        "availability": "available busy unknown",
        "retired": "shown",
    },
    "runs": {
        "group": "flow outcome cause all",
        "cause": (
            "runner_conflict runner_error launch_payload_too_large model_transient "
            "model_auth model_quota provider_billing budget_exceeded "
            "default_limit_reached repeated_upstream_failure model_config "
            "context_truncated_suspected no_confirmation agent_no_progress "
            "publication_missing publication_failed result_schema_invalid "
            "result_selection_failed review_binding_mismatch review_not_inspected "
            "review_degenerate review_not_posted setup_failed verification_failed "
            "verification_blocked repository_access tool_error agent_error "
            "model_stream_idle approval_denied approval_timeout "
            "approval_unavailable hook_binding_invalid resume_failed "
            "gateway_bypassed timeout cancelled unknown agent_tool_loop flow_config "
            "runner_unavailable ci_authorization agent_reported_failure "
            "orchestrator_error execution_error model_policy precheck_failed "
            "limit_turns limit_tokens limit_spend limit_budget limit_hosted "
            "limit_unpriced limit_unknown provider_rate_limit out_of_memory none "
        ),
        "status": "* waiting running succeeded failed cancelled skipped",
        "exact_status": "RUNNING PENDING WAITING_FOR_HUMAN SUCCEEDED FAILED "
        "TIMEOUT STOPPED CANCELLED SKIPPED",
        "skipped": "hidden",
        "range": "24h 7d 30d 90d 1y all",
        "sort": "+ "
        + sorts(
            "flow subject status started duration model tools "
            "tokens tokens-in tokens-out tokens-cached cost"
        ),
        "flow_id": "@flow",
        "runner_id": "@runner",
        "tracker_id": "@tracker",
    },
    "spend": {
        "range": "24h 7d 30d 1y period",
        "group": "person agent flow model",
        "sort": "amount name",
    },
    "gateway": {
        "range": "24h 7d 30d 90d 1y",
        "result": "allowed failed rate_limited unpriced",
    },
    "budgets": {
        "state": "Active Warning Refused Unchecked At_limit Inactive",
        "subject_id": "@subject",
        "subject_type": "account user managed_agent api_key ai_model team",
        "period": "monthly hourly daily weekly yearly all_time",
        "sort": sorts("scope state spend"),
    },
    "audit": {
        "range": "24h night 7d 30d all",
        "outcome": "* allow deny require_approval approved declined executed "
        "failed upstream_error budget_denied model_not_allowed expired",
        "decision": "approved declined expired pending",
        "order": "oldest",
        "event_type": "* tool_call query user.login audit_chain_verified approval_decision "
        "model_gateway_request runtime_session_created runtime_session_updated "
        "runtime_session_ended stopped_key_refused pull_request_opened "
        "config:tool_configuration config:tool_rule "
        "config:approval_workflow config:mcp_server config:tracker config:flow",
        "outcome_match": "any",
        "via_agent": "1",
    },
    "artifacts": {
        "range": "24h 7d 30d any",
        "agent": "@session_agent",
        "sessionId": "@session",
        "kind": "* " + ARTIFACTS,
        "availability": "available expired evicted unavailable",
        "held": "1",
        "order": "oldest",
        "view": "list gallery",
    },
    "records": {"state": "Active Protected Verified Unsigned Unchecked"},
    "reports": {
        "state": "Delivered SUCCEEDED FAILED TIMEOUT TIMED_OUT",
        "days": "30 90 365 all",
    },
    "weekly": {
        "state": "open reviewed dismissed",
        "kind": "anomaly violation inefficiency",
        "severity": "high medium low",
        "sort": "oldest title severity",
        "user_id": "@person",
        "run_id": "@week",
        "category": "unused_tools first_seen spend_outlier",
    },
    "inventory": {
        "inventory": "1",
        "tab": "needs-decision not-allowed approved",
        "kind": "agent plugin skill mcp_server command subagent hook",
        "agent": AGENTS,
        "sort": "devices people name agent first_seen",
        "legacy": "1",
    },
    "compliance": {
        "state": "Passed Needs_review Unknown",
        "check": "@check",
        "control": AGENTS + " Device_reporting",
    },
}

if __name__ == "__main__":
    target = Path(__file__).resolve().parents[4] / "frontend/src/console-pin-options.ts"
    target.write_text(
        "// Generated by console_pin_options.py.\n// prettier-ignore\nexport default "
        + json.dumps(OPTIONS, indent=2)
        + " as const;\n\n// prettier-ignore\nexport const defaults = "
        + json.dumps(DEFAULTS, indent=2)
        + " as const;\n"
    )
