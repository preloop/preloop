"""Display the recorded originating session and turn model without guessing."""

from typing import Any, Optional


#: Server-set marker naming whether a hook-recorded approval is for a native
#: harness tool (``"native"``) or an MCP tool the harness observed (``"mcp"``).
#: Callers cannot set it: a call that uses a reserved name is refused (see
#: ``preloop.utils.reserved_arguments``).
TOOL_ORIGIN_MARKER = "_preloop_tool_origin"


#: Server-set marker on an approval that is a one-time grant for one tool call
#: of an external runtime. Value: ``{"fingerprint": str, "source": str}``. Only
#: ``decide_external_tool_call`` writes it; a caller that sends it is refused.
EXTERNAL_GRANT_MARKER = "_preloop_external_grant"


#: Server-set marker on an approval a native permission hook recorded for a
#: session that is not a flow run. Value: ``{"fingerprint": str}``, the
#: fingerprint of the exact call. A person who approves after the caller has
#: gone turns it into one single-use grant (see ``services/session_grant.py``).
#: A caller that sends it is refused, as for every reserved name.
SESSION_GRANT_MARKER = "_preloop_session_grant"


def recorded_tool_source(context: dict[str, Any] | None) -> str | None:
    """Read the gateway route captured even for requests without a tool config."""
    source = context.get("tool_source") if isinstance(context, dict) else None
    return source if isinstance(source, str) and source in ("builtin", "mcp") else None


def hook_recorded_tool_origin(tool_args: Any) -> Optional[str]:
    """Origin of an approval the harness permission hook recorded, if any.

    A hook-recorded approval is a decision for the harness, not a call
    Preloop can run (#2595): the hook has returned by the time a late
    decision lands, and its stored arguments carry hook bookkeeping. The
    server-set :data:`TOOL_ORIGIN_MARKER` names the origin. Rows recorded
    before the marker existed are recognised by the hook's own
    ``_preloop_source`` / ``_preloop_origin`` stamps and reported as
    ``"native"``; the MCP approval path refuses a call that sends any of the
    three keys, so its rows never match.

    Args:
        tool_args: The approval request's stored ``tool_args``.

    Returns:
        ``"native"`` or ``"mcp"`` for a hook-recorded approval, else ``None``.
    """
    if not isinstance(tool_args, dict):
        return None
    marker = tool_args.get(TOOL_ORIGIN_MARKER)
    if marker in ("native", "mcp"):
        return str(marker)
    if tool_args.get("_preloop_source") or isinstance(
        tool_args.get("_preloop_origin"), dict
    ):
        return "native"
    return None


#: Preloop's own tools that put something to a person. A tool of somebody else
#: may have the same name: some coding agents ship a native ``ask_user``, and an
#: MCP server can publish one.
ASKING_TOOLS = frozenset({"ask_user", "request_approval"})

#: Tool source of native agent tools, distinct from "mcp" and "builtin" so that
#: policy rules can target them.
AGENT_TOOL_SOURCE = "agent"

#: Rule source of a request about a route in the MCP tool registry.
REGISTRY_SOURCE = "registry"

#: Stamps of the routes that record another program's call.
FOREIGN_CALL_MARKERS = (
    TOOL_ORIGIN_MARKER,
    EXTERNAL_GRANT_MARKER,
    "_preloop_source",
    "_preloop_origin",
)


def is_own_tool(tool_args: Any, rule_context: Any) -> bool:
    """Tell whether a stored request is for a tool that Preloop serves itself.

    The name cannot tell. New requests for a name in :data:`ASKING_TOOLS`
    always carry ``rule_context["tool_source"]``; older ones are told apart by
    the stamps of the route that stored them.
    ``crud_approval_request.asks_question`` is the SQL twin.

    Args:
        tool_args: The stored arguments, with the server's stamps.
        rule_context: The stored rule context.

    Returns:
        False when an agent's hook, another runtime or an upstream MCP server
        named the tool.
    """
    context = rule_context if isinstance(rule_context, dict) else {}
    if source := context.get("tool_source"):
        return bool(source == "builtin")
    if context.get("source") == REGISTRY_SOURCE:
        return False
    args = tool_args if isinstance(tool_args, dict) else {}
    return not any(marker in args for marker in FOREIGN_CALL_MARKERS)


def is_asking_tool(tool_name: Any, tool_args: Any, rule_context: Any) -> bool:
    """Tell whether a request came from Preloop's ``ask_user`` or ``request_approval``.

    Only these two take rows and an answer form from the agent. On any other
    call ``input_schema`` and ``items`` are arguments of the tool.

    Args:
        tool_name: The request's tool name.
        tool_args: Its stored arguments, with the server's stamps.
        rule_context: Its stored rule context.

    Returns:
        True when the arguments can describe a form for the approver.
    """
    return tool_name in ASKING_TOOLS and is_own_tool(tool_args, rule_context)


def with_tool_source(
    tool_name: str, rule_context: Optional[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """Record that a tool named like an asking tool of Preloop is not Preloop's.

    Preloop's own calls arrive with ``tool_source: "builtin"``. Any other
    caller that names such a tool is reporting somebody else's.

    Args:
        tool_name: The tool the request names.
        rule_context: The rule context its caller built.

    Returns:
        The rule context to store.
    """
    if tool_name not in ASKING_TOOLS or (rule_context or {}).get("tool_source"):
        return rule_context
    context = rule_context or {}
    source = "mcp" if context.get("source") == REGISTRY_SOURCE else AGENT_TOOL_SOURCE
    return {**context, "tool_source": source}


def shown_tool_name(tool_name: str, tool_args: Any, rule_context: Any) -> str:
    """Name a tool for a client that takes the name ``ask_user`` for a question.

    The phone apps draw a question whenever the name is ``ask_user``, whatever
    ``is_question`` says, and Android ignores the case.

    Args:
        tool_name: The stored tool name.
        tool_args: The stored arguments, with the server's stamps.
        rule_context: The stored rule context.

    Returns:
        ``mcp/ask_user`` or ``agent/ask_user`` for a tool of that name that is
        not Preloop's; any other name unchanged.
    """
    if not isinstance(tool_name, str) or tool_name.casefold() != "ask_user":
        return tool_name
    if tool_name == "ask_user" and is_own_tool(tool_args, rule_context):
        return tool_name
    context = rule_context if isinstance(rule_context, dict) else {}
    upstream = (
        context.get("tool_source") == "mcp" or context.get("source") == REGISTRY_SOURCE
    )
    return f"{'mcp' if upstream else AGENT_TOOL_SOURCE}/{tool_name}"


def hook_recorded_approval_note(tool_name: str, origin: str) -> str:
    """Explain what an approved hook-recorded request means for the agent.

    Args:
        tool_name: The tool the approval names.
        origin: ``"native"`` or ``"mcp"`` (see :func:`hook_recorded_tool_origin`).

    Returns:
        One paragraph for the ``get_approval_status`` response.
    """
    kind = (
        "a native tool of the agent harness"
        if origin == "native"
        else "an MCP tool call the agent harness reported"
    )
    return (
        f"'{tool_name}' is {kind}. Its permission hook recorded this "
        "request, so Preloop recorded the decision but does not run the "
        "call. The harness does not resume a call after its permission hook "
        "has returned: issue the call again in the session. It is checked "
        "against the rules again when it is issued."
    )


def approval_origin_text(
    tool_args: dict[str, Any], runtime_session_id: Optional[str] = None
) -> Optional[str]:
    """Format known origin context; shared credential sessions never replace it."""
    raw = tool_args.get("_preloop_origin")
    origin = raw if isinstance(raw, dict) else {}
    native = bool(tool_args.get("_preloop_source")) or bool(origin)
    if not native and not runtime_session_id:
        return None
    session = origin.get("session_id") if native else runtime_session_id
    model = origin.get("model")
    session = session.strip() if isinstance(session, str) else ""
    model = model.strip() if isinstance(model, str) else ""
    if len(session) > 16:
        session = f"{session[:8]}…{session[-8:]}"
    return f"Session: {session or 'Unknown'} · Model: {model or 'Unknown'}"


def called_tool_name(
    tool_name: str, tool_args: Any, rule_context: Any
) -> Optional[str]:
    """Return the real name of a tool that clients get under another name.

    Args:
        tool_name: The stored tool name.
        tool_args: The stored arguments, with the server's stamps.
        rule_context: The stored rule context.

    Returns:
        The stored name when ``shown_tool_name`` differs from it, else None.
    """
    shown = shown_tool_name(tool_name, tool_args, rule_context)
    return tool_name if shown != tool_name else None
