"""Shared metadata for builtin MCP/REST tools.

Keep tool names, descriptions, and JSON schemas here so the REST
``BUILTIN_TOOLS`` catalog and the FastMCP registrations cannot drift.
"""

from __future__ import annotations

from typing import Any, Dict, List

from preloop.schemas.connection_note import AgentNoteUpdate

READ_NOTE = "get_connection_note"
WRITE_NOTE = "update_connection_note"
READ_NOTE_TOOL: dict[str, Any] = {
    "name": READ_NOTE,
    "source": "builtin",
    "default_enabled": False,
    "description": "Read the note every agent receives on its next connection.",
    "schema": {"type": "object", "properties": {}, "additionalProperties": False},
}
WRITE_NOTE_TOOL: dict[str, Any] = {
    "name": WRITE_NOTE,
    "source": "builtin",
    "default_enabled": False,
    "description": (
        "Ask a tool manager to replace the note for all agents on their next "
        "connection. Supply a short reason. An empty note removes it."
    ),
    "schema": AgentNoteUpdate.model_json_schema(),
}

# Management tools are never implicit flow grants.
FIND_OPERATIONS = "preloop_find_operations"
CALL_OPERATION = "preloop_call"
CODE_MODE = "preloop_code_mode"
LOOKUP = "preloop_lookup"
ASSESS = "preloop_assess"
GUIDE = "preloop_guide"
PROPOSE_CONTRIBUTION = "preloop_propose_contribution"
# They come with the permission to find operations. None of them changes the
# account, reads its data beyond counts, or sends anything out.
COMPANIONS = (LOOKUP, ASSESS, GUIDE, PROPOSE_CONTRIBUTION)
_NONEMPTY = {"type": "string", "minLength": 1, "pattern": r"\S"}
_IDS = {
    "type": "array",
    "maxItems": 10,
    "uniqueItems": True,
    "items": {**_NONEMPTY, "maxLength": 200},
}
BRIDGE_SCHEMAS: dict[str, dict[str, Any]] = {
    FIND_OPERATIONS: {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "query": _NONEMPTY,
            "operation_id": _NONEMPTY,
            "schema": {"type": "boolean", "default": False},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            "cursor": _NONEMPTY,
        },
        "oneOf": [
            {"required": ["query"]},
            {"required": ["operation_id"]},
            {"required": ["cursor"]},
        ],
        "if": {"properties": {"schema": {"const": True}}, "required": ["schema"]},
        "then": {"required": ["operation_id"]},
    },
    CALL_OPERATION: {
        "type": "object",
        "additionalProperties": False,
        "required": ["operation_id"],
        "properties": {
            "operation_id": _NONEMPTY,
            "path": {"type": "object"},
            "query": {"type": "object"},
            "body": {},
            "request_id": {"type": "string", "format": "uuid"},
            "dry_run": {"type": "boolean", "default": False},
        },
    },
    CODE_MODE: {
        "type": "object",
        "additionalProperties": False,
        "required": ["source"],
        "properties": {"source": {**_NONEMPTY, "maxLength": 16384}},
    },
    LOOKUP: {
        "type": "object",
        "additionalProperties": False,
        "required": ["query"],
        "properties": {
            "query": {
                **_NONEMPTY,
                "maxLength": 200,
                "description": "A few plain words for what the person wants.",
            },
            "in": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"enum": ["capabilities", "documentation", "operations"]},
                "description": "Where to search. All three when left out.",
            },
        },
    },
    ASSESS: {
        "type": "object",
        "additionalProperties": False,
        "required": ["served", "scope"],
        "properties": {
            "served": {"enum": ["fully", "partly", "not_found"]},
            "scope": {
                "enum": ["in", "edge", "out"],
                "description": (
                    "out only for a deliberate limit that preloop_lookup returned."
                ),
            },
            "missing": {
                **_NONEMPTY,
                "maxLength": 200,
                "description": (
                    "Only for partly: the person's own words for the part you did "
                    "not find, copied exactly. The card quotes them."
                ),
            },
            "reasons": {
                "type": "array",
                "maxItems": 6,
                "uniqueItems": True,
                "items": {
                    "enum": [
                        "not_set_up",
                        "no_permission",
                        "other_plan",
                        "switched_off",
                        "newer_version",
                        "not_built",
                    ]
                },
                "description": "What is in the way. Checked against the live setup.",
            },
            "capabilities": {
                **_IDS,
                "description": "Ids of the capabilities that serve the goal.",
            },
            "documentation": {**_IDS, "description": "Ids of pages that show it."},
            "operations": _IDS,
            "setup": {**_IDS, "description": "Names of setup facts you relied on."},
            "limit": {
                **_NONEMPTY,
                "maxLength": 60,
                "description": "The deliberate limit, when scope is out.",
            },
            "ruled_out": {
                **_IDS,
                "maxItems": 200,
                "description": (
                    "Ids your lookups found that do not serve the goal after all."
                ),
            },
        },
    },
    GUIDE: {
        "type": "object",
        "additionalProperties": False,
        "required": ["steps"],
        "properties": {
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": 5,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["destination", "sentence"],
                    "properties": {
                        "destination": {
                            **_NONEMPTY,
                            "maxLength": 60,
                            "description": "An id from the list. Never a link.",
                        },
                        "fields": {
                            "type": "object",
                            "maxProperties": 10,
                            "additionalProperties": {
                                "type": "string",
                                "maxLength": 4000,
                            },
                            "description": "Values for fields the form accepts.",
                        },
                        "sentence": {
                            **_NONEMPTY,
                            "maxLength": 300,
                            "description": (
                                "What the person does there and what to press."
                            ),
                        },
                    },
                },
            }
        },
    },
    PROPOSE_CONTRIBUTION: {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "description"],
        "properties": {
            "title": {**_NONEMPTY, "maxLength": 180},
            "description": {**_NONEMPTY, "maxLength": 12000},
            # The gap is small and clear enough for a pull request.
            "implement": {"type": "boolean"},
        },
    },
}

#: The form vocabulary, described once and shared by ask_user and
#: request_approval. Both tools render the same console form, so their tool
#: definitions must document the same subset (see
#: services/question_schema.py for the authoritative grammar).
QUESTION_ITEMS_SCHEMA: Dict[str, Any] = {
    "type": "array",
    "description": (
        "Optional rows the question is about (findings, files, hosts). The "
        "console renders them as a table with a checkbox per row, so the "
        "human reads the finding instead of matching an opaque id against "
        "prose. Each row: id (required, the value an answer refers to), "
        "title (or label), description, severity, badges, href. Any other "
        "string key (e.g. linkedin, lead_file) is shown on the row as a "
        "labelled detail; http(s) URLs in text render as links."
    ),
    "items": {
        "type": "object",
        "properties": {
            "id": {
                "type": "string",
                "description": (
                    "Stable id an answer refers to. At most 200 characters; "
                    "longer ids are refused."
                ),
            },
            "title": {"type": "string", "description": "One-line label for the row"},
            "label": {
                "type": "string",
                "description": "Alias for title; title wins when both are set",
            },
            "description": {"type": "string", "description": "Supporting detail"},
            "severity": {
                "type": "string",
                "description": (
                    "Optional display chip: critical | high | medium | low | "
                    "info | unknown. Known values are lowercased; other values "
                    "are kept and rendered as a neutral chip. Not a reason to "
                    "refuse the question."
                ),
            },
            "badges": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Short labels shown on the row (e.g. KEV, pip)",
            },
            "href": {"type": "string", "description": "http(s) link to the source"},
        },
        "required": ["id"],
    },
}

QUESTION_INPUT_SCHEMA_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "description": (
        "Optional JSON Schema subset describing the SHAPE of the answer. The "
        "console renders it as a form and the server validates the submitted "
        "answer against it, so the human never types JSON. Root must be "
        '{"type": "object", "properties": {...}, "required": [...]}. Field '
        "types: string (with optional enum, format date/date-time/textarea, "
        "minLength/maxLength), number, integer, boolean, array of "
        '{"enum": [...]} for a multi-select, array of {"type": "object", '
        '"properties": {...}} for per-row fields (give the row an "id" '
        "property whose enum lists the item ids to get the item table with a "
        "reason per row), and object for a named group of scalars. If an enum "
        "value matches an item id, every value of that enum must name an item "
        "row; a non-overlapping enum is a plain choice list. A string "
        'field may carry "x-autofill": "author" or "date"; the platform fills '
        "those from the deciding identity and the decision time and the human "
        "cannot type them. The answer comes back as validated JSON."
    ),
}


REQUEST_APPROVAL_TOOL: Dict[str, Any] = {
    "name": "request_approval",
    "description": (
        "Request approval for an operation before executing it. For isolated "
        "publication, pass publication_candidates with the exact repository "
        "URL, destination branch, base branch, and frozen head SHA for each "
        "write. Those tuples are the only publication authority; text in "
        "context cannot authorize a writer lease."
    ),
    "source": "builtin",
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "description": "Description of the operation requiring approval",
            },
            "context": {
                "type": "string",
                "description": "Additional context about the situation",
            },
            "reasoning": {
                "type": "string",
                "description": "Explanation of why this operation is needed",
            },
            "caller": {
                "type": "string",
                "description": (
                    "Optional: Name of the agent or flow requesting approval "
                    "(auto-populated if not specified)"
                ),
            },
            "approval_workflow": {
                "type": "string",
                "deprecated": True,
                "description": "Deprecated alias for approval_route",
            },
            "approval_route": {
                "type": "string",
                "description": "Optional name of the approval route to use",
            },
            "items": QUESTION_ITEMS_SCHEMA,
            "input_schema": QUESTION_INPUT_SCHEMA_SCHEMA,
            "timeout_seconds": {
                "type": "integer",
                "description": (
                    "Your maximum wait in seconds. Long waits return early or park a flow. "
                    "People have seven days by default, subject to flow, route, account "
                    "and cap. Your wait can extend that window but never shorten it. "
                    "While open, keep polling get_approval_status at the returned interval."
                ),
            },
            "publication_candidates": {
                "type": "array",
                "description": (
                    "Optional isolated-publication destinations. Each item is "
                    "one frozen write: repository_url, branch, base, and "
                    "head_sha. Required when git_clone_config."
                    "publication_approval is set. Context JSON is not used."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "repository_url": {
                            "type": "string",
                            "description": "Repository that would receive the writer lease",
                        },
                        "branch": {
                            "type": "string",
                            "description": "Destination branch that would be pushed",
                        },
                        "base": {
                            "type": "string",
                            "description": "Base branch for the publication",
                        },
                        "head_sha": {
                            "type": "string",
                            "description": "Frozen 40-character commit SHA that would be pushed",
                        },
                    },
                    "required": [
                        "repository_url",
                        "branch",
                        "base",
                        "head_sha",
                    ],
                },
            },
        },
        "required": ["operation", "context", "reasoning"],
    },
}


ASK_USER_TOOL: Dict[str, Any] = {
    "name": "ask_user",
    "description": (
        "Ask the human a question and wait for their answer. Offer "
        "multiple-choice options and/or let them type a free-text reply, or "
        "pass items (rows to pick from) and input_schema (the shape of the "
        "answer) to get a real form: a table with checkboxes and per-row "
        "fields instead of a request to type JSON. Returns the answer as "
        "text, or as validated JSON when input_schema was given."
    ),
    "source": "builtin",
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "The question to ask the human",
            },
            "options": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list of answer options to offer",
            },
            "allow_free_text": {
                "type": "boolean",
                "description": (
                    "Whether the user may type a free-text answer (default true)"
                ),
            },
            "items": QUESTION_ITEMS_SCHEMA,
            "input_schema": QUESTION_INPUT_SCHEMA_SCHEMA,
            "context": {
                "type": "string",
                "description": "Optional additional context shown to the human",
            },
            "approval_workflow": {
                "type": "string",
                "deprecated": True,
                "description": "Deprecated alias for approval_route",
            },
            "approval_route": {
                "type": "string",
                "description": (
                    "Optional name of the approval route for this question"
                ),
            },
            "timeout_seconds": {
                "type": "integer",
                "description": (
                    "Your maximum wait in seconds. Long waits return early or park a flow. "
                    "People have seven days by default, subject to flow, route, account "
                    "and cap. Your wait can extend that window but never shorten it. "
                    "While open, keep polling get_approval_status at the returned interval."
                ),
            },
            "default_option": {
                "type": "string",
                "description": (
                    "Optional: the option to go ahead with when nobody answers "
                    "within timeout_seconds (at least 120). Name one of options, "
                    "and only a choice that is safe without a person. The human "
                    "sees it with the deadline. The result then says that "
                    "nobody answered. It applies only when a person allowed "
                    "defaults for the approval route or the account; otherwise "
                    "the question is still asked and the result says why the "
                    "default was not applied."
                ),
            },
        },
        "required": ["question"],
    },
}


PERMISSION_PROMPT_TOOL: Dict[str, Any] = {
    "name": "permission_prompt",
    "description": (
        "Claude Code --permission-prompt-tool adapter. Decides whether a "
        "native tool call may proceed by routing it through Preloop's "
        "approval routes, and returns Claude's required behavior schema "
        'as a JSON string: {"behavior": "allow", "updatedInput": {...}} '
        'or {"behavior": "deny", "message": "..."}. A deny message '
        "starting with PRELOOP_APPROVAL_PENDING means the human has not "
        "decided yet. Follow the polling instructions and retry the same tool "
        "call only after approval. Intended for "
        "headless runs (claude -p --permission-prompt-tool "
        "mcp__preloop__permission_prompt); not for direct agent use."
    ),
    "source": "builtin",
    # Default-off: only headless Claude Code runs that pass
    # --permission-prompt-tool need this tool, so accounts should not pay
    # its tools/list context tax (issue #128) unless they opt in.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "properties": {
            "tool_name": {
                "type": "string",
                "description": "Name of the native tool Claude wants to run",
            },
            "input": {
                "type": "object",
                "description": "Arguments of the native tool call",
            },
            "tool_use_id": {
                "type": "string",
                "description": "Claude's tool use id (recorded for audit)",
            },
        },
        "required": ["tool_name", "input"],
    },
}


SEND_NOTE_TOOL: Dict[str, Any] = {
    "name": "send_note",
    "description": (
        "Steer a running agent you started (worker, subagent, flow run) "
        "without restarting it. Target its runtime_session_id (from "
        "list_sessions, or the id printed at spawn), its spawn-time alias "
        "(PRELOOP_SESSION_ALIAS), its external session id "
        "(the harness's own session id, e.g. the Claude Code session_id), or "
        "children='latest' / 'all' for the live runs your session started. "
        "Delivered at its next turn boundary, recorded with you as author. "
        "Name exactly one target; none or two is refused and writes nothing. "
        "Scope: your own run and the runs you started, at any depth. Other "
        "runs require your human's approval when that human can control them; "
        "tool access rules can change this. Other accounts are never reachable. "
        "Rate limited per author, per target, "
        "per hour."
    ),
    "source": "builtin",
    # Default-off: most agents never need to talk to a sibling, and every
    # agent would otherwise pay this schema's tools/list context tax
    # (cf. issue #128). A flow opts in through its tool allow-list, and an
    # account through the Tools page.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "preloop_caller_session_id": {
                "type": "string",
                "maxLength": 200,
                "description": "Harness session id supplied by the Preloop hook; validated against your credential.",
            },
            "text": {
                "type": "string",
                "description": (
                    "What the target should be told, in your own words. Say "
                    "what changed and what you want done about it; the "
                    "reader has none of your context."
                ),
                "minLength": 1,
                "maxLength": 4096,
            },
            "agent_id": {
                "type": "string",
                "description": (
                    "Target managed agent. Delivered at its current session's "
                    "next turn, or at the start of the next session it opens."
                ),
            },
            "runtime_session_id": {
                "type": "string",
                "description": (
                    "Target runtime session, and only that session. "
                    "list_sessions returns it, and the SessionStart hook "
                    "prints it at spawn."
                ),
            },
            "alias": {
                "type": "string",
                "maxLength": 64,
                "description": "Spawn-time session alias, set with PRELOOP_SESSION_ALIAS.",
            },
            "external_session_id": {
                "type": "string",
                "description": (
                    "Target named by the harness's own session id (the Claude "
                    "Code session_id, also its transcript file name). "
                    "Resolved to the runtime session carrying it; refused "
                    "when more than one does."
                ),
                "maxLength": 200,
            },
            "children": {
                "type": "string",
                "enum": ["latest", "all"],
                "description": (
                    "The live runs your session started: 'latest' is the "
                    "newest one, 'all' writes one note to each (at most 20)."
                ),
            },
            "execution_id": {
                "type": "string",
                "description": (
                    "Target flow execution, resolved to the runtime session "
                    "it is running on. Deliverable once the run has made a "
                    "governed call."
                ),
            },
        },
        "required": ["text"],
    },
}


RESOLVE_SBOM_UPSTREAMS_TOOL: Dict[str, Any] = {
    "name": "resolve_sbom_upstreams",
    "description": (
        "Resolve vendored Arduino/PlatformIO SBOM components (name + "
        "version) to their upstream git repository URL and version-shaped "
        "tag candidates via the public library registries (Arduino library "
        "index, PlatformIO registry). Read-only lookup: a component "
        "resolves only when a registry entry matches its name AND version "
        "and carries a repository URL; everything else comes back "
        "unresolved with a reason — a resolution is never fabricated. "
        "Returns JSON with resolved[] (repository_url, ref_candidates, "
        "enriched_purl), unresolved[] (reason), stats, and per-registry "
        "status."
    ),
    "source": "builtin",
    # Default-off: only SBOM security flows need this lookup, so regular
    # sessions should not pay its tools/list context tax (cf. issue #128).
    # Flow executions opt in via their allowed_mcp_tools allow-list, which
    # bypasses the default-enable filter.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "properties": {
            "components": {
                "type": "array",
                "description": (
                    "Components to resolve. Each entry carries the SBOM's "
                    "name and version, plus optionally its purl (echoed "
                    "back enriched with a vcs_url qualifier on success)."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Component name from the SBOM",
                        },
                        "version": {
                            "type": "string",
                            "description": "Component version from the SBOM",
                        },
                        "purl": {
                            "type": "string",
                            "description": "Optional original purl",
                        },
                    },
                    "required": ["name", "version"],
                },
            },
        },
        "required": ["components"],
    },
}


RUN_FLOW_TOOL: Dict[str, Any] = {
    "name": "run_flow",
    "description": (
        "Run another flow of this account as a child of the current "
        "Run another flow of this account as a child of the current "
        "execution. Asynchronous by default: the call returns as soon as the "
        "child execution row exists. Pass wait=true on the last call of a fan "
        "out to wait for every child this execution started; if they are not "
        "all done within a short window this execution is parked, holds no "
        "container while they run, and resumes with one completion record per "
        "child. The target must be named on the calling flow's callable flows "
        "allowlist; depth, cycles, the number of direct children and what "
        "the delegation tree may spend are capped server side. Returns one "
        "A2A shaped task record as JSON. A refusal is a record too: state "
        "TASK_STATE_REJECTED with 'preloop.ai/refusalReason' naming the rule "
        "that declined the call (flow_not_found, flow_not_callable, "
        "tool_not_allowed, depth_exceeded, cycle_detected, fanout_exceeded, "
        "budget_exceeded), not an error to parse out of prose."
    ),
    "source": "builtin",
    # Default-off: delegation spends an account's budget from inside an
    # agent turn, so a flow opts in by selecting the tool (cf. issue #128
    # for the context tax argument, #630 for the authority one). A flow
    # execution's allowed_mcp_tools allow-list bypasses the default-enable
    # filter, which is the only way this tool is meant to be reached.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "flow": {
                "type": "string",
                "description": (
                    "Slug or name of the flow to run, resolved inside this "
                    "account. A reference naming nothing in the account is "
                    "refused with flow_not_found."
                ),
            },
            "payload": {
                "type": "object",
                "description": (
                    "Trigger payload for the child. Readable in the child's "
                    "prompt as {{trigger_event.payload.<key>}}. Model and "
                    "harness overrides in here are stripped: a child runs on "
                    "its own flow's routing."
                ),
            },
            "label": {
                "type": "string",
                "description": (
                    "Short label for this child, recorded on the child so a "
                    "human reading the execution tree can tell siblings apart."
                ),
            },
            "timeout_seconds": {
                "type": "integer",
                "description": (
                    "Optional window for the child, clamped to the calling "
                    "execution's own remaining time. Recorded on the child."
                ),
            },
            "shared_artifact_ids": {
                "type": "array",
                "maxItems": 16,
                "items": {"type": "string", "format": "uuid"},
                "description": (
                    "Share selected screenshots or documents from this execution "
                    "or earlier executions in its park/resume chain with this "
                    "direct child via get_artifact. No search access."
                ),
            },
            "wait": {
                "type": "boolean",
                "description": (
                    "Wait for every child this execution has started, not "
                    "only this one, then stop working: if they are all done "
                    "within a short in process window their completion "
                    "records are returned here, otherwise this execution is "
                    "parked and resumes when the last child finishes (or when "
                    "the child wait deadline passes, with the unfinished ones "
                    "marked expired). The results arrive as the next turn of "
                    "this run, not as the return value of this call. Defaults "
                    "to false."
                ),
            },
            "max_cost_usd": {
                "type": "number",
                "exclusiveMinimum": 0,
                "description": (
                    "Most this child, and anything it delegates in turn, may "
                    "cost in USD. Lowered to the calling flow's per child "
                    "ceiling when that is smaller. A child that does not fit "
                    "in what the delegation tree has left is refused with "
                    "budget_exceeded before it starts, and the refusal says "
                    "how much is left; children already running are never "
                    "killed to make room. Omit it to take the instance "
                    "default."
                ),
            },
        },
        "required": ["flow"],
    },
}


GET_EXECUTION_TOOL: Dict[str, Any] = {
    "name": "get_execution",
    "description": (
        "Read the state, cost and result of an execution this execution "
        "started, or of this execution itself. Use it to poll a child "
        "created with run_flow: the id to pass is the one that call "
        "returned. Scope is enforced on the server and is exactly this "
        "execution and its descendants; anything else, including an "
        "execution that does not exist, comes back as a record with state "
        "TASK_STATE_REJECTED and 'preloop.ai/refusalReason' set to "
        "execution_not_found. Returns one A2A shaped task record as JSON: "
        "the state, the Preloop status it was mapped from, the depth, the "
        "cost and tokens spent so far, and, when the execution has finished "
        "and include_result is true, its result as an artifact. A failed "
        "execution carries its failure category on the status message. A "
        "result larger than the size cap comes back truncated, flagged with "
        "'preloop.ai/truncated', and with the path that serves the whole "
        "document."
    ),
    "source": "builtin",
    # Default-off, like run_flow: a tool that reads execution rows is only
    # useful to a flow that delegates, and every unused tool in a prompt is
    # a context tax on every other flow (cf. issue #128).
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "execution_id": {
                "type": "string",
                "description": (
                    "Execution to read, as returned by run_flow. Must be "
                    "this execution or one it started, directly or through "
                    "another child."
                ),
            },
            "include_result": {
                "type": "boolean",
                "description": (
                    "Whether to return the execution's result payload. "
                    "Defaults to false, because a result is only there once "
                    "the execution has finished and it is the expensive part "
                    "of the answer. A result is never returned for an "
                    "execution that is still running."
                ),
            },
        },
        "required": ["execution_id"],
    },
}


#: Sessions one ``search_sessions`` call returns when the caller says nothing.
#: Five is a handful an agent can actually read; a wider question is answered
#: by ``total``, which says how many sessions matched, not by a longer page.
SEARCH_SESSIONS_DEFAULT_LIMIT = 5

#: Most sessions one call may ask for. The response size cap is the real
#: bound (see services/agent_session_search.py); this one keeps a caller from
#: paying for ranking work whose results the cap would drop anyway.
SEARCH_SESSIONS_MAX_LIMIT = 20

#: Scope vocabulary. ``own`` is the calling agent's own sessions and is the
#: default; ``account`` is every session of the account and needs the grant
#: the tool refuses without.
SEARCH_SESSIONS_SCOPE_OWN = "own"
SEARCH_SESSIONS_SCOPE_ACCOUNT = "account"
SEARCH_SESSIONS_SCOPES = (
    SEARCH_SESSIONS_SCOPE_OWN,
    SEARCH_SESSIONS_SCOPE_ACCOUNT,
)


#: Sessions one ``list_sessions`` call returns by default, and at most.
LIST_SESSIONS_DEFAULT_LIMIT = 10
LIST_SESSIONS_MAX_LIMIT = 50


LIST_SESSIONS_TOOL: Dict[str, Any] = {
    "name": "list_sessions",
    "description": (
        "Find the runtime_session_id of a run you started, to steer it with "
        "send_note. With no arguments it returns your session's live "
        "children, newest first: id, started_at, agent_kind, cwd, "
        "parent_session_id, alias, title and is_active_now. Filter by "
        "alias, started_since, external_session_id, agent_kind, cwd or "
        "active_only=false to include ended runs. Listing another session's "
        "children, or every session in the account (parent_session_id "
        "'any'), needs the operator's account grant, the same one "
        "search_sessions scope 'account' needs, and is refused by name "
        "(account_scope_not_granted) without it. Compact and capped."
    ),
    "source": "builtin",
    # Default-off like search_sessions: only a conductor that spawns runs
    # needs it, and every other agent would pay the tools/list context tax.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "preloop_caller_session_id": {
                "type": "string",
                "maxLength": 200,
                "description": "Harness session id supplied by the Preloop hook; validated against your credential.",
            },
            "parent_session_id": {
                "type": "string",
                "description": (
                    "Whose children to list. Defaults to your own session. "
                    "'any' lists every session in the account (grant "
                    "required), as does another session's id."
                ),
            },
            "started_since": {
                "type": "string",
                "format": "date-time",
                "description": "Only runs started at or after this instant (ISO 8601).",
            },
            "alias": {
                "type": "string",
                "maxLength": 64,
                "description": "Spawn-time session alias, set with PRELOOP_SESSION_ALIAS.",
            },
            "external_session_id": {
                "type": "string",
                "maxLength": 200,
                "description": "Only the run carrying this harness session id.",
            },
            "agent_kind": {
                "type": "string",
                "description": "Only runs of this agent kind, e.g. claude_code.",
            },
            "cwd": {
                "type": "string",
                "description": "Only runs whose working directory starts with this path.",
            },
            "active_only": {
                "type": "boolean",
                "description": "Only runs that have not ended. Default true.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": LIST_SESSIONS_MAX_LIMIT,
                "description": (
                    f"Runs to return, {LIST_SESSIONS_DEFAULT_LIMIT} by default."
                ),
            },
        },
    },
}


SEARCH_SESSIONS_TOOL: Dict[str, Any] = {
    "name": "search_sessions",
    "description": (
        "Search past sessions before repeating work. Scope defaults "
        "to own sessions; account scope requires an operator grant. "
        "Results are compact, relevance-ranked, and capped."
    ),
    "source": "builtin",
    # Default-off, like the other read tools added since #128: an agent that
    # never asks the corpus a question should not pay this schema's
    # tools/list context tax, and the corpus itself is opt-in per deployment.
    # A flow opts in through its tool allow-list, an account through the
    # Tools page.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "description": "Keywords or quoted phrases to search.",
                "minLength": 1,
                "maxLength": 512,
            },
            "scope": {
                "type": "string",
                "enum": list(SEARCH_SESSIONS_SCOPES),
                "description": "Scope: 'own' (default) or 'account'.",
            },
            "mode": {
                "type": "string",
                "enum": ["keyword", "semantic", "hybrid"],
                "description": "Ranking: keyword, semantic, or hybrid.",
            },
            "start_date": {
                "type": "string",
                "format": "date-time",
                "description": "Earliest ISO 8601 timestamp.",
            },
            "end_date": {
                "type": "string",
                "format": "date-time",
                "description": "Latest ISO 8601 timestamp.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": SEARCH_SESSIONS_MAX_LIMIT,
                "description": f"Max sessions to return (default {SEARCH_SESSIONS_DEFAULT_LIMIT}).",
            },
        },
        "required": ["query"],
    },
}


def builtin_tools_with_ask_user(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return ``tools`` with ``ASK_USER_TOOL`` inserted after request_approval."""
    result: List[Dict[str, Any]] = []
    inserted = False
    for tool in tools:
        result.append(tool)
        if tool.get("name") == "request_approval":
            result.append(dict(ASK_USER_TOOL))
            inserted = True
    if not inserted:
        result.append(dict(ASK_USER_TOOL))
    return result


# ``get_issue`` and ``update_issue`` carry the triage surface that
# ``get_issue_triage_context`` and ``apply_issue_triage`` used to own (issue
# #661). The description and schema live here so the REST catalogue
# (tools.py), the FastMCP registration (initialize_mcp.py) and the dynamic
# server (dynamic_mcp_server.py) cannot drift apart.

#: Issue reference forms every tool that takes an issue accepts.
ISSUE_REFERENCE_FORMS = (
    "Accepted forms: a key ('group/project#12' for GitLab, 'owner/repo#12' "
    "for GitHub, 'PROJ-12' for Jira); an issue URL (GitLab "
    "'.../group/project/-/issues/12' or '.../group/project/-/work_items/12', "
    "GitHub '.../owner/repo/issues/12', Jira '.../browse/PROJ-12'); a bare "
    "number '12', which must match exactly one synced issue; or the Preloop "
    "issue UUID. Missing issues can be fetched from GitHub, GitLab, Jira or "
    "Azure Boards when their project is already synced in this account "
    "(compliance batches remain database-only). GitLab epics, objectives and "
    "key results are not issues. Azure Boards accepts org/project#id and work item URLs."
)

PR_REFERENCE_FORMS = (
    "Accepted forms: a merge request reference 'group/project!12' (any "
    "subgroup depth) or 'group/project#12' for GitLab; 'owner/repo#12' for "
    "GitHub, Bitbucket and Azure Repos; a pull or merge request URL (GitLab "
    "'.../group/project/-/merge_requests/12', GitHub "
    "'.../owner/repo/pull/12', Bitbucket '.../workspace/repo/pull-requests/12',"
    " Azure Repos '.../_git/repo/pullrequest/12'; suffixes such as /diffs or "
    "#note_1 are ignored); or a bare number '12', '!12' or '#12', which "
    "resolves against the project that triggered the flow run, or else must "
    "name the only project in scope. A number may be passed as an integer."
)

PULL_REQUEST_PARAMETER_DESCRIPTION = "Pull or merge request. " + PR_REFERENCE_FORMS
REVIEWED_COMMIT_DESCRIPTION = (
    "With review_action approve on GitHub or GitLab: the commit you reviewed, "
    "from head_sha of get_pull_request. The approval is refused if the pull "
    "request has newer commits."
)
PR_PROJECT_PARAMETER_DESCRIPTION = (
    "Optional project path ('group/project' or 'owner/repo') that a bare "
    "number belongs to. Ignored when pull_request names its project."
)

GET_PULL_REQUEST_DESCRIPTION = (
    "Get details of a pull request (GitHub, Bitbucket, Azure Repos) or merge "
    "request (GitLab): metadata, comments and file changes. " + PR_REFERENCE_FORMS
)

GET_ISSUE_DESCRIPTION = (
    "Get detailed information about an issue by its identifier (URL, key, "
    "number or ID). "
    + ISSUE_REFERENCE_FORMS
    + " Returns the synchronized snapshot. Pass include to add blocks read "
    "live from the tracker: label_catalog for the complete project label "
    "catalogue and the recognized complexity, risk and readiness schemes, "
    "revision for the "
    "authoritative provider content and the expected_revision that a triage "
    "update_issue call must quote."
)

GET_ISSUE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "issue": {
            "type": "string",
            "description": "Issue identifier. " + ISSUE_REFERENCE_FORMS,
        },
        "include": {
            "type": "array",
            "description": (
                "Optional extra blocks, each read live from the tracker at "
                "the cost of one round trip. GitHub and GitLab only."
            ),
            "items": {"type": "string", "enum": ["label_catalog", "revision"]},
        },
    },
    "required": ["issue"],
}

UPDATE_ISSUE_DESCRIPTION = (
    "Update an existing issue's metadata, write a managed triage assessment, "
    "and/or manage GitHub issue reactions. To add or remove a reaction only, "
    "pass add_reaction or remove_reaction without other fields. To record a "
    "triage assessment, pass expected_revision (from get_issue with "
    'include=["revision"]) and assessment, optionally complexity_label, '
    "risk_label, readiness_label and title: that path preserves issue content "
    "outside the managed section, moves only labels in each recognized "
    "family, creates a standard family only when the project has none, and "
    "returns a "
    "truthful conflict or partial-write receipt instead of the plain update "
    "response. It cannot be combined with the other metadata fields."
)

UPDATE_ISSUE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "issue": {
            "type": "string",
            "description": "Issue identifier. " + ISSUE_REFERENCE_FORMS,
        },
        "title": {"type": "string", "description": "New title"},
        "description": {"type": "string", "description": "New description"},
        "status": {"type": "string", "description": "New status"},
        "priority": {"type": "string", "description": "New priority"},
        "assignee": {"type": "string", "description": "New assignee"},
        "labels": {"type": "array", "items": {"type": "string"}},
        "add_reaction": {
            "type": "string",
            "description": (
                "Reaction to add (GitHub: eyes, +1, heart, hooray, rocket, "
                "laugh, confused, -1). GitLab issues do not support reactions."
            ),
        },
        "remove_reaction": {
            "type": "string",
            "description": "Reaction to remove (same names as add_reaction)",
        },
        "expected_revision": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
            "description": (
                "Revision from get_issue include=revision. Required with "
                "assessment; a stale value returns a conflict receipt and "
                "writes nothing."
            ),
        },
        "assessment": {
            "type": "string",
            "minLength": 1,
            "maxLength": 16000,
            "description": (
                "Markdown for the managed triage section. Replaces only that "
                "section; human text around it is preserved."
            ),
        },
        "complexity_label": {
            "anyOf": [
                {"type": "string", "minLength": 1, "maxLength": 255},
                {"type": "null"},
            ],
            "default": None,
            "description": (
                "Exact name from the complexity scheme returned by get_issue "
                "include=label_catalog. Null leaves complexity unset."
            ),
        },
        "risk_label": {
            "anyOf": [
                {"type": "string", "minLength": 1, "maxLength": 255},
                {"type": "null"},
            ],
            "default": None,
            "description": (
                "Exact name from the risk scheme returned by get_issue "
                "include=label_catalog. Null leaves risk unset."
            ),
        },
        "readiness_label": {
            "anyOf": [
                {"type": "string", "minLength": 1, "maxLength": 255},
                {"type": "null"},
            ],
            "default": None,
            "description": (
                "Exact name from the readiness scheme returned by get_issue "
                "include=label_catalog. Null leaves readiness unset."
            ),
        },
    },
    "required": ["issue"],
}


#: Kinds a deposit may name. Mirrors ``services.artifact_media.ARTIFACT_KINDS``
#: (a test pins the two together); repeated here so this module stays free of
#: service imports.
DEPOSIT_ARTIFACT_KINDS = (
    "screenshot",
    "recording",
    "screencast",
    "audio",
    "transcript",
    "document",
    "generated_file",
    "trace",
)
DEPOSIT_ARTIFACT_BLOCK_TYPES = ("text", "image", "audio", "resource", "resource_link")


REPORT_OUTCOME_TOOL: Dict[str, Any] = {
    "name": "report_outcome",
    "description": (
        "Report one unit of delivered work (a resolved ticket, a sent "
        "proposal) so it counts on the account's Delivery figures. type is "
        "an outcome type the account defined; reference names what was "
        "delivered. An unknown type returns an error starting "
        "unknown_outcome_type: followed by the defined types."
    ),
    "source": "builtin",
    # Default-off: the first reported outcome an account defines turns it on
    # for that account, unless someone already set it on the Tools page.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "type": {"type": "string", "pattern": "^[a-z0-9_]{1,64}$"},
            "reference": {"type": "string", "minLength": 1, "maxLength": 255},
            "summary": {"type": "string", "maxLength": 500, "default": ""},
        },
        "required": ["type", "reference"],
    },
}


DEPOSIT_ARTIFACT_TOOL: Dict[str, Any] = {
    "name": "deposit_artifact",
    "description": (
        "Store a file, image, transcript or text you produced on your "
        "current session; it is visible in the Preloop session timeline. "
        "Pass one MCP content block. Returns a resource_link to the stored "
        "artifact. Errors are returned by code (for example "
        "artifact_too_large, artifact_no_session)."
    ),
    "source": "builtin",
    # Default-off, like send_note: most agents never deposit, and every agent
    # would otherwise pay this schema's tools/list context tax (#128). A flow
    # opts in through allowed_mcp_tools, an account through the Tools page.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "content": {
                "type": "object",
                "description": (
                    "MCP ContentBlock. resource_link only for an artifact "
                    "of this session (copies it with new labels, as child)."
                ),
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": list(DEPOSIT_ARTIFACT_BLOCK_TYPES),
                    }
                },
                "required": ["type"],
            },
            "name": {"type": "string", "minLength": 1, "maxLength": 255},
            "kind": {"type": "string", "enum": list(DEPOSIT_ARTIFACT_KINDS)},
            "labels": {
                "type": "object",
                "description": "labels.source_tool names the tool that made it.",
            },
            "media_timing": {
                "type": "object",
                "description": "Recording/screencast timebase: started_at (RFC3339), clock (agent/server), optional duration_ms and step_offsets (source_step_id, offset_ms).",
                "required": ["started_at", "clock"],
                "properties": {
                    "started_at": {"type": "string", "format": "date-time"},
                    "clock": {"type": "string", "enum": ["agent", "server"]},
                    "duration_ms": {"type": "integer", "minimum": 0},
                    "step_offsets": {
                        "type": "array",
                        "maxItems": 5000,
                        "items": {
                            "type": "object",
                            "required": ["source_step_id", "offset_ms"],
                            "properties": {
                                "source_step_id": {"type": "string"},
                                "offset_ms": {"type": "integer", "minimum": 0},
                            },
                        },
                    },
                },
            },
            "parent_artifact_id": {"type": "string"},
            "activity_id": {"type": "string"},
        },
        "required": ["content", "name"],
    },
}


#: Artifacts one ``search_artifacts`` call returns when the caller says
#: nothing, and the most it may ask for (#1104).
SEARCH_ARTIFACTS_DEFAULT_LIMIT = 20
SEARCH_ARTIFACTS_MAX_LIMIT = 50

#: ``get_artifact`` inlines text up to ``max_bytes`` (this default when the
#: caller says nothing) and binaries up to the blob cap; anything larger is
#: answered with a ``resource_link``.
GET_ARTIFACT_DEFAULT_MAX_BYTES = 64 * 1024
GET_ARTIFACT_BLOB_MAX_BYTES = 1024 * 1024

#: Same scope vocabulary as ``search_sessions``: ``own`` is the calling
#: agent's own sessions, ``account`` needs ``artifact_search.account_scope``.
ARTIFACT_READ_SCOPE_OWN = "own"
ARTIFACT_READ_SCOPE_ACCOUNT = "account"
ARTIFACT_READ_SCOPES = (ARTIFACT_READ_SCOPE_OWN, ARTIFACT_READ_SCOPE_ACCOUNT)

_ARTIFACT_SCOPE_PROPERTY: Dict[str, Any] = {
    "type": "string",
    "enum": list(ARTIFACT_READ_SCOPES),
    "description": (
        "'own' (default): artifacts of sessions you ran, across runs. "
        "'account': every artifact of the account; refused "
        "(account_scope_not_granted) unless an operator granted "
        "artifact_search.account_scope."
    ),
}


SEARCH_ARTIFACTS_TOOL: Dict[str, Any] = {
    "name": "search_artifacts",
    "description": (
        "Find stored artifacts (transcripts, documents, screenshots, "
        "recordings) by kind, labels and time window, newest first. Returns "
        "resource_link blocks and structuredContent.items with each "
        "artifact's descriptor and a short text excerpt. Read one with "
        "get_artifact. since is inclusive, until exclusive (created_at, ISO "
        "8601 with offset). Scope is your own sessions unless you ask for "
        "'account', which needs an operator grant and is refused by name "
        "without it."
    ),
    "source": "builtin",
    # Default-off like search_sessions and deposit_artifact (#128): a flow
    # opts in through allowed_mcp_tools, an account through the Tools page.
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "q": {
                "type": "string",
                "maxLength": 512,
                "description": (
                    "Words to find in the artifact's text (web search "
                    "syntax) or its name."
                ),
            },
            "kind": {
                "type": "array",
                "items": {"type": "string", "enum": list(DEPOSIT_ARTIFACT_KINDS)},
            },
            "labels": {
                "type": "object",
                "description": (
                    "Only artifacts whose labels contain all of these "
                    "key: value pairs. An empty value matches any."
                ),
            },
            "since": {"type": "string", "format": "date-time"},
            "until": {"type": "string", "format": "date-time"},
            "scope": _ARTIFACT_SCOPE_PROPERTY,
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": SEARCH_ARTIFACTS_MAX_LIMIT,
            },
            "cursor": {"type": "string", "description": "next_cursor of a page."},
        },
    },
}


GET_ARTIFACT_TOOL: Dict[str, Any] = {
    "name": "get_artifact",
    "description": (
        "Read one artifact by ID. Text kinds come back "
        "as an embedded resource with the first max_bytes (default 64 KiB; "
        "_meta['preloop.dev/artifact'].truncated says when it was cut); "
        "binaries up to 1 MiB inline, larger ones as a resource_link. "
        "In addition to search_artifacts scope, a direct parent may share "
        "screenshots or documents via run_flow shared_artifact_ids. This "
        "grant does not make them searchable. Other IDs return artifact_not_found."
    ),
    "source": "builtin",
    "default_enabled": False,
    "requires_tracker": False,
    "required_tracker_types": [],
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "artifact_id": {"type": "string", "format": "uuid"},
            "max_bytes": {
                "type": "integer",
                "minimum": 1,
                "maximum": GET_ARTIFACT_BLOB_MAX_BYTES,
            },
        },
        "required": ["artifact_id"],
    },
}

TOOL_NAME_ALIASES: Dict[str, str] = {
    "search": "search_issues",
    "search_issues": "search",
}


def _annotations(
    title: str,
    *,
    read_only: bool,
    open_world: bool,
    idempotent: bool = False,
    destructive: bool = False,
) -> Dict[str, Any]:
    """Build one MCP ``ToolAnnotations`` payload.

    Args:
        title: Human-readable tool title shown by MCP clients.
        read_only: True when the tool never modifies its environment.
        open_world: True when the tool reaches systems outside Preloop
            (issue trackers, code hosts, public registries, humans).
        idempotent: True when repeating a call with the same arguments has
            no additional effect. Always True for read-only tools.
        destructive: True when the tool may perform updates that are not
            purely additive (overwrite or delete existing data), per the MCP
            spec. Always False for read-only tools.

    Returns:
        A dict with the MCP annotation keys (camelCase, as on the wire).
    """
    return {
        "title": title,
        "readOnlyHint": read_only,
        "destructiveHint": False if read_only else destructive,
        "idempotentHint": True if read_only else idempotent,
        "openWorldHint": open_world,
    }


#: MCP tool annotations for every builtin tool, keyed by tool name. These are
#: used by clients and the read-only tool set shortcut. Proxied tools keep
#: their upstream annotations.
BUILTIN_TOOL_ANNOTATIONS: Dict[str, Dict[str, Any]] = {
    FIND_OPERATIONS: _annotations("Find operations", read_only=True, open_world=False),
    CALL_OPERATION: _annotations(
        "Call an operation", read_only=False, open_world=True, destructive=True
    ),
    CODE_MODE: _annotations("Dry run", read_only=False, open_world=False),
    LOOKUP: _annotations("Look up what Preloop does", read_only=True, open_world=False),
    ASSESS: _annotations("Judge a goal", read_only=False, open_world=False),
    GUIDE: _annotations("Guide to a page or form", read_only=False, open_world=False),
    PROPOSE_CONTRIBUTION: _annotations(
        "Draft a public issue", read_only=False, open_world=False
    ),
    "search_audit_log": _annotations(
        "Search audit log", read_only=True, open_world=False
    ),
    READ_NOTE: _annotations("Read note for agents", read_only=True, open_world=False),
    WRITE_NOTE: _annotations(
        "Replace note for agents", read_only=False, open_world=False, destructive=True
    ),
    "propose_policy_change": _annotations(
        "Propose policy change", read_only=False, open_world=True
    ),
    "simulate_policy": _annotations(
        "Simulate policy", read_only=True, open_world=False
    ),
    "get_policy_proposal": _annotations(
        "Get policy proposal", read_only=True, open_world=False
    ),
    "list_policy_proposals": _annotations(
        "List policy proposals", read_only=True, open_world=False
    ),
    "export_policy": _annotations("Export policy", read_only=True, open_world=False),
    # Issue trackers (external systems).
    "get_issue": _annotations("Get issue", read_only=True, open_world=True),
    "search_issues": _annotations("Search issues", read_only=True, open_world=True),
    "search": _annotations("Search issues", read_only=True, open_world=True),
    "create_issue": _annotations("Create issue", read_only=False, open_world=True),
    # Updates overwrite existing fields, so they are not additive-only and
    # carry destructiveHint per the MCP spec.
    "update_issue": _annotations(
        "Update issue", read_only=False, open_world=True, destructive=True
    ),
    "estimate_compliance": _annotations(
        "Estimate issue compliance", read_only=True, open_world=True
    ),
    "improve_compliance": _annotations(
        "Suggest issue compliance improvements", read_only=True, open_world=True
    ),
    # Code hosts (external systems).
    "add_comment": _annotations("Add comment", read_only=False, open_world=True),
    "update_comment": _annotations(
        "Update or resolve comment",
        read_only=False,
        open_world=True,
        idempotent=True,
        destructive=True,
    ),
    "get_pull_request": _annotations(
        "Get pull request", read_only=True, open_world=True
    ),
    "update_pull_request": _annotations(
        "Update pull request", read_only=False, open_world=True, destructive=True
    ),
    "create_pull_request": _annotations(
        "Create pull request", read_only=False, open_world=True
    ),
    # Humans in the loop (notifications leave Preloop).
    "request_approval": _annotations(
        "Request human approval", read_only=False, open_world=True
    ),
    "ask_user": _annotations("Ask a human", read_only=False, open_world=True),
    "permission_prompt": _annotations(
        "Permission prompt", read_only=False, open_world=True
    ),
    # Once the request is approved, this call executes the approved tool,
    # which may be any builtin or proxied tool, so it inherits the worst case.
    "get_approval_status": _annotations(
        "Get approval status",
        read_only=False,
        open_world=True,
        destructive=True,
    ),
    # Public package registries.
    "resolve_sbom_upstreams": _annotations(
        "Resolve SBOM upstreams", read_only=True, open_world=True
    ),
    # Agents, flows and sessions inside Preloop.
    "send_note": _annotations("Send note to agent", read_only=False, open_world=False),
    # A flow runs an agent whose own tools may overwrite or delete data.
    "run_flow": _annotations(
        "Run flow", read_only=False, open_world=True, destructive=True
    ),
    "list_flow_executions": _annotations(
        "List flow runs", read_only=True, open_world=False
    ),
    "get_flow_execution_summary": _annotations(
        "Read run summary", read_only=True, open_world=False
    ),
    "list_flow_change_decisions": _annotations(
        "Read proposal decisions", read_only=True, open_world=False
    ),
    "inspect_flows": _annotations(
        "Inspect project flows", read_only=True, open_world=False
    ),
    "propose_flow_change": _annotations(
        "Propose flow change", read_only=False, open_world=False, idempotent=True
    ),
    "get_flow_change_proposal": _annotations(
        "Read flow change proposal", read_only=True, open_world=False
    ),
    "get_execution": _annotations(
        "Get flow execution", read_only=True, open_world=False
    ),
    "list_sessions": _annotations("List sessions", read_only=True, open_world=False),
    "search_sessions": _annotations(
        "Search sessions", read_only=True, open_world=False
    ),
    # Artifacts stored by Preloop.
    "deposit_artifact": _annotations(
        "Deposit artifact", read_only=False, open_world=False
    ),
    "search_artifacts": _annotations(
        "Search artifacts", read_only=True, open_world=False
    ),
    "get_artifact": _annotations("Get artifact", read_only=True, open_world=False),
    # Outcomes counted by Preloop.
    "report_outcome": _annotations("Report outcome", read_only=False, open_world=False),
    # Reads CI from the code host and updates the flow's ledger (an
    # overwrite of a platform-owned flow state key).
    "ci_health_report": _annotations(
        "CI health report", read_only=False, open_world=True, destructive=True
    ),
    # Per-flow state stored by Preloop.
    "get_flow_state": _annotations("Get flow state", read_only=True, open_world=False),
    # Not idempotent: each write bumps the version, and a repeated
    # compare-and-set write fails with a version conflict.
    "put_flow_state": _annotations(
        "Put flow state", read_only=False, open_world=False, destructive=True
    ),
}

#: Writes a flow may make while its agent runs in the read-only sandbox
#: (``agent_config.sandbox_type: read-only``). Each touches only records the
#: running flow owns inside Preloop: ``put_flow_state`` writes the calling
#: flow's own state (the server binds the key to the execution's flow), and
#: ``propose_flow_change`` files a proposal that a person must approve before
#: anything changes. Harnesses that refuse every write under read-only (Codex
#: with ``approval_policy = "never"``) pre-approve exactly these tools; every
#: other write, and the shell, stay refused. Preloop's own approval policy
#: still runs on the server for each call.
READ_ONLY_SANDBOX_FLOW_WRITES: tuple[str, ...] = (
    "put_flow_state",
    "propose_flow_change",
)
