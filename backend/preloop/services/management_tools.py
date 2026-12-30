"""Administrative reads, policy proposals and the caller-scoped OpenAPI broker."""

import asyncio
import base64
import binascii
import hmac
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.tools import Tool, ToolResult
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy.orm import Session

from preloop.api.auth.ci_policy import effective_routes
from preloop.api.endpoints.audit import AuditLogResponse
from preloop.models.crud import (
    agent_hold,
    crud_account,
    crud_audit_log,
    crud_user,
    flow_conversation,
    tool_sets,
)
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.models.db.session import get_session_factory
from preloop.schemas.management_tools import AuditSearch
from preloop.services import (
    agent_guide,
    agent_holds,
    agent_proposal,
    agent_reads,
    agent_setup,
    agent_verdict,
)
from preloop.services.action_catalogue import definitions
from preloop.services.agent_guard import (
    FormRequiredError,
    effective_class,
    secret_field,
    validate_input,
)
from preloop.services.agent_holds import Decisions, Mutation, digest
from preloop.services.approval_helper import require_approval
from preloop.services.console_destinations import registry
from preloop.services.db_executor import run_db_async
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    _correlation_id_var,
    _justification_var,
    _rule_workflow_id_var,
)
from preloop.services.dynamic_fastmcp_http import get_current_user_context
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.management_auth import (
    Admission,
    ManagementHTTP,
    parse_runtime_key_id,
)
from preloop.services.operation_classifier import OperationClass as Kind
from preloop.services.operation_classifier import (
    Operation,
    ReadKind,
    Review,
    Route,
    argument_schema,
    build_manifest,
)
from preloop.services.policy import export_current_policy, export_policy_to_yaml
from preloop.tools.builtin_defs import (
    ASSESS,
    BRIDGE_SCHEMAS,
    CALL_OPERATION,
    CODE_MODE,
    COMPANIONS,
    FIND_OPERATIONS,
    GUIDE,
    LOOKUP,
    PROPOSE_CONTRIBUTION,
)


async def _read(
    name: str, filters: AuditSearch | dict[str, Any] | None, ctx: Context | None
) -> Any:
    """Apply the approval workflow before reading from the authenticated account."""
    caller = get_current_user_context()
    if not caller or not caller.user_id:
        raise ToolError("An account administrator is required")
    if caller.tool_set_unavailable or (
        caller.tool_surface and not caller.tool_surface.allows(None, name)
    ):
        raise ToolError("Denied by tool set")
    arguments = (
        {"filters": filters.model_dump(mode="json")}
        if isinstance(filters, AuditSearch)
        else filters or {}
    )
    approved, reason = await require_approval(
        tool_name=name,
        tool_source="builtin",
        account_id=caller.account_id,
        arguments=arguments,
        ctx=ctx,
        workflow_id=_rule_workflow_id_var.get(None),
        correlation_id=_correlation_id_var.get(None),
        justification=_justification_var.get(None),
    )
    if not approved:
        raise ToolError(reason or "Approval required")

    def read() -> Any:
        with get_session_factory()() as db:
            user = crud_user.get(db, id=caller.user_id, account_id=caller.account_id)
            if not user or not user.is_active:
                raise ToolError("An account administrator is required")
            administrator = tool_sets.can_manage(db, user)
            if not administrator and name not in (
                "list_policy_proposals",
                "get_policy_proposal",
            ):
                raise ToolError("An account administrator is required")
            config = get_tool_config_for_route(
                db, account_id=caller.account_id, tool_source="builtin", tool_name=name
            )
            if config is None or not config.is_enabled:
                raise ToolError("This management tool is disabled")
            if name not in ("search_audit_log", "export_policy"):
                from preloop.services.policy_changes import PolicyDraftError
                from preloop.services.policy_proposals import manage

                try:
                    return manage(
                        db, caller, name, arguments, administrator=administrator
                    )
                except PolicyDraftError as exc:
                    # FastMCP logs only the tool name at this severity. Keep
                    # the validation detail in the caller's tool result.
                    raise ToolError(str(exc), log_level=logging.WARNING) from exc
                except ValueError as exc:
                    raise ToolError(str(exc)) from exc
            if name == "export_policy":
                account = crud_account.get(db, id=caller.account_id)
                if account is None:
                    raise ToolError("This account is unavailable.")
                policy = export_current_policy(
                    db, account_id=account.id, include_credentials=False
                )
                return export_policy_to_yaml(
                    policy, account_name=account.organization_name or str(account.id)
                )
            if not isinstance(filters, AuditSearch):
                raise ToolError("Audit filters required")
            rows = crud_audit_log.get_by_account(
                db,
                account_id=caller.account_id,
                skip=filters.offset,
                limit=filters.limit,
                start_date=filters.start,
                end_date=filters.end,
                tool=filters.tool,
                matched_rule=filters.matched_rule,
                decision=filters.decision,
                caller=filters.caller,
            )
            from preloop.services.audit.service import get_audit_service

            results = []
            for row in rows:
                response = AuditLogResponse.model_validate(row)
                details = dict(response.details or {})
                if isinstance(details.get("tool_args"), dict):
                    details["tool_args"] = get_audit_service()._sanitize_tool_args(
                        details["tool_args"]
                    )
                    response.details = details
                results.append(response.model_dump(mode="json"))
            return results

    return await asyncio.to_thread(read)


def register_management_tools(mcp: DynamicFastMCP) -> None:
    """Register the existing reads and the management bridge tools."""
    _register_bridge(mcp)

    @mcp.tool()
    async def search_audit_log(filters: AuditSearch, ctx: Context | None = None) -> Any:
        """Read a filtered page of the account audit log."""
        return await _read("search_audit_log", filters, ctx)

    from preloop.services.connection_note_tools import register_note_tools
    from preloop.services.policy_management_tools import register_policy_tools

    register_policy_tools(mcp)
    register_note_tools(mcp)

    @mcp.tool()
    async def export_policy(ctx: Context | None = None) -> Any:
        """Read the account's current policy as YAML with credentials redacted."""
        return await _read("export_policy", None, ctx)


def _validate(schema: dict[str, Any], value: Any) -> None:
    """Reject malformed input without echoing values or private schema details."""
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    if not validator.is_valid(value):
        raise ToolError("Invalid management arguments.")


def _safe_schema(value: Any) -> Any:
    """Exclude secrets, examples and defaults from the public schema view."""
    if isinstance(value, list):
        return [_safe_schema(child) for child in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, child in value.items():
        if key in {"default", "example", "examples", "description"}:
            continue
        if key == "properties":
            child = {
                name: prop
                for name, prop in child.items()
                if not secret_field(name) and not prop.get("writeOnly")
            }
        if key == "required":
            child = [name for name in child if not secret_field(name)]
        result[key] = _safe_schema(child)
    return result


def _cursor(key: str, query: str, offset: int) -> str:
    """Bind the continuation to the caller's current authorized operation set."""
    data = json.dumps([key, query, offset]).encode()
    return base64.urlsafe_b64encode(data).decode() + "." + digest([key, query, offset])


def _resume(key: str, cursor: str) -> tuple[str, int]:
    """Accept only a server-issued continuation for this principal and revision."""
    try:
        data, _ = cursor.split(".")
        _, query, offset = json.loads(base64.urlsafe_b64decode(data))
        if hmac.compare_digest(cursor, _cursor(key, query, offset)):
            return query, offset
    except (ValueError, TypeError, binascii.Error):
        pass
    raise ToolError("Invalid or expired operation cursor.")


def intent_key(operation_id: str, arguments: dict[str, Any]) -> str:
    """Bind exactly the path, query and body selected by the requesting person."""
    return digest([operation_id, arguments])


def request_scope(
    caller: UserContext,
    grant: Admission,
    op: Operation,
    request_id: UUID,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Bind preview and dispatch to the same runtime, operation and inputs."""
    builtin = caller.builtin_agent is True
    principal_id = None
    if builtin or grant.runtime_key_id is not None:
        principal_id = grant.runtime_id(caller)
    elif caller.api_key_id is not None:
        principal_id = str(parse_runtime_key_id(caller.api_key_id))
    scope: dict[str, Any] = {
        **grant.scope(),
        "caller": digest(
            [
                principal_id,
                caller.oauth_client_id,
                caller.flow_execution_id,
                caller.runtime_session_id,
                caller.credential_type,
                caller.tool_set_slug,
            ]
        ),
        "operation_id": op.operation_id,
        "method": op.method,
        "template": op.template,
        "request_id": str(request_id),
        "arguments": arguments,
    }

    if builtin:
        # A public key identifier, never the secret. The human dispatcher
        # re-resolves its validity, binding and current surface before use.
        scope["runtime_key_id"] = principal_id
        scope["tool_set"] = caller.tool_set_slug
    return scope


def _multi_method_routes(app: FastAPI) -> dict[str, frozenset[Route]]:
    """Identify IDs belonging to exactly one visible multi-method API route."""
    seen: set[str] = set()
    candidates: dict[str, frozenset[Route]] = {}
    for route in effective_routes(app):
        if not isinstance(getattr(route, "original_route", route), APIRoute):
            continue
        if not route.include_in_schema:
            continue
        if route.unique_id in seen:
            candidates.pop(route.unique_id, None)
        elif len(route.methods) > 1:
            candidates[route.unique_id] = frozenset(
                (method, route.path_format) for method in route.methods
            )
        seen.add(route.unique_id)
    return candidates


class ManagementBridge:
    """In-process broker. Only a trusted host can supply live admission."""

    def __init__(
        self,
        app: FastAPI,
        admit: Callable[[UserContext], Awaitable[Admission | None]],
        *,
        plugins: Mapping[Route, Review] | None = None,
    ) -> None:
        """Index the application's enabled routes and independent plugin reviews."""
        self.manifest = build_manifest(
            app.openapi(),
            plugins=plugins,
            runtime_multi_method_routes=_multi_method_routes(app),
        )
        self.http = ManagementHTTP(app, self.manifest)
        self.admit = admit

    async def access(
        self, caller: UserContext, name: str
    ) -> tuple[Admission, frozenset[str]]:
        """Reauthorize discovery, direct invocation and held release alike."""
        grant = await self.admit(caller)
        if not grant or not grant.enabled(caller, name):
            raise ToolError("The Preloop agent is disabled or unavailable.")
        return await run_db_async(
            lambda db: self.http.authorize(db, caller, grant, self.manifest)
        )

    def _find(
        self, grant: Admission, allowed: frozenset[str], args: dict[str, Any]
    ) -> dict[str, Any]:
        """Filter before ranking, schema expansion and pagination."""
        exact = args.get("operation_id")
        # Person-only operations are listed so the agent can name the form.
        # They stay outside ``allowed`` and can never be called.
        listed = allowed | grant.redirects
        if exact and exact not in listed:
            raise ToolError("Your role or tool set does not allow this operation.")
        key = digest([grant.scope(), self.manifest.version, sorted(listed)])
        query, start = args.get("query", "").strip().casefold(), 0
        if "cursor" in args:
            query, start = _resume(key, args["cursor"])
        actions: dict[str, list[str]] = {}
        for action in definitions().actions:
            if action.operation_id:
                actions.setdefault(action.operation_id, []).append(action.id)
        matches = []
        for operation_id in listed:
            if exact and exact != operation_id:
                continue
            op = self.manifest.operations[operation_id]
            terms = f"{op.title} {op.operation_id} {op.template}".casefold()
            if all(word in terms for word in query.split()):
                matches.append(op)
        matches.sort(
            key=lambda op: (not op.title.casefold().startswith(query), op.operation_id)
        )
        end = start + int(args.get("limit", 20))
        results = []
        for op in matches[start:end]:
            item: dict[str, Any] = {
                "operation_id": op.operation_id,
                "title": op.title,
                "method": op.method,
                "path": op.template,
                "class": op.kind.value,
                "action_ids": sorted(actions.get(op.operation_id, [])),
            }
            if op.read_kind is not None:
                item["read_kind"] = op.read_kind.value
            if op.operation_id in grant.redirects:
                # No schema: nothing here can be sent.
                item["person_only"] = True
                item["form"] = agent_reads.form_for(op)
                results.append(item)
                continue
            if args.get("schema"):
                schema = argument_schema(self.manifest, op)
                schema["responses"] = op.responses
                schema["components"]["schemas"].update(
                    self.manifest.referenced_types(op.responses)
                )
                item["schema"] = _safe_schema(schema)
            results.append(item)
        return {
            "version": self.manifest.version,
            "operations": results,
            "next_cursor": _cursor(key, query, end) if end < len(matches) else None,
        }

    def checked_operation(
        self, operation_id: str, allowed: frozenset[str]
    ) -> Operation:
        """Refuse before requesting approval and again before dispatch."""
        op = self.manifest.operations.get(operation_id)
        if not op or not op.reviewed:
            raise ToolError("This operation is unsupported. Use the console.")
        if op.kind == Kind.PERSON_ONLY:
            raise FormRequiredError("Only a person can do this in the console.")
        if operation_id not in allowed:
            raise ToolError("Your role or tool set does not allow this operation.")
        return op

    def _arguments(self, operation_id: str, arguments: dict[str, Any]) -> None:
        """Validate all parameter locations before transport or projection."""
        op = self.manifest.operations[operation_id]
        try:
            schema = argument_schema(self.manifest, op)
        except ValueError:
            raise FormRequiredError() from None
        _validate(schema, arguments)
        validate_input(arguments)

    async def invoke(
        self,
        caller: UserContext,
        name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Run an MCP call. No model argument carries identity or a decision."""
        if name not in BRIDGE_SCHEMAS:
            raise ToolError("This management tool is unavailable.")
        _validate(BRIDGE_SCHEMAS[name], args)
        grant, allowed = await self.access(caller, name)
        await self._count(
            grant, "tools", "tools", "This turn reached its limit of tool calls."
        )
        if name == FIND_OPERATIONS:
            return self._find(grant, allowed, args)
        if name in COMPANIONS:
            return await self._companion(grant, allowed, name, args)
        if name == CODE_MODE:
            from preloop.services.code_planner import preview

            return await preview(self, caller, grant, allowed, args["source"])
        return await self._call(caller, grant, allowed, args)

    async def _companion(
        self,
        grant: Admission,
        allowed: frozenset[str],
        name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Look up, judge, guide or draft. None of these changes the account.

        Each reads the person's live access first and stores only what the
        server checked. They exist in the person's own turn alone, never in a
        reviewed batch or a released request.
        """
        host, turn = grant.proposals, grant.turn
        if host is None or turn is None or grant.human_release:
            raise ToolError("This tool is not available for this request.")
        titles = {
            key: self.manifest.operations[key].title
            for key in allowed | grant.redirects
        }

        def run(db: Session) -> dict[str, Any]:
            user = crud_user.get(db, id=grant.user_id, account_id=str(grant.account_id))
            if not user:
                raise ToolError("The Preloop agent is disabled or unavailable.")
            if name == PROPOSE_CONTRIBUTION:
                return agent_proposal.propose(
                    db,
                    user,
                    grant.conversation_id,
                    turn,
                    args["title"],
                    args["description"],
                    args.get("implement") is True,
                )
            setup = agent_setup.read(db, user)
            if name == LOOKUP:
                return agent_verdict.lookup(
                    db, grant.conversation_id, turn, args, setup, titles
                )
            if name == ASSESS:
                return agent_verdict.assess(
                    db,
                    account_id=grant.account_id,
                    user_id=grant.user_id,
                    conversation_id=grant.conversation_id,
                    turn=turn,
                    args=args,
                    setup=setup,
                    titles=titles,
                    typed=host.typed,
                )
            return agent_guide.propose(
                db,
                user=user,
                conversation_id=grant.conversation_id,
                turn=turn,
                steps=args["steps"],
                setup=setup,
                typed=host.typed,
            )

        return await run_db_async(run)

    async def release(
        self, caller: UserContext, request_id: UUID, decisions: Decisions
    ) -> dict[str, Any]:
        """Replay the frozen arguments after independent human verification."""
        grant, allowed = await self.access(caller, CALL_OPERATION)
        row = await run_db_async(
            lambda db: agent_holds.read(db, grant.account_id, grant.user_id, request_id)
        )
        # A committed request goes on only to return its stored receipt.
        if (
            not row
            or not decisions.covers(row)
            or row.status not in {"held", "committed"}
        ):
            raise ToolError("This decision does not authorize the request.")
        args = {
            "operation_id": row.payload["operation_id"],
            **row.payload["arguments"],
            "request_id": str(request_id),
        }
        return await self._call(caller, grant, allowed, args, decisions)

    @staticmethod
    def project(
        grant: Admission,
        op: Operation,
        arguments: dict[str, Any],
        scope: dict[str, Any],
        plan: agent_holds.WritePlan,
        before: Any,
    ) -> tuple[agent_holds.Projection, dict[str, Any] | None]:
        """Resolve the same typed diff and effective protection for both tools."""
        projection = plan.project(before)
        if not projection.changes:
            raise ToolError("Cannot verify the changes.")
        changes = [row for c in projection.changes if (row := c.preview())]
        fields = {
            item["field"].split(".")[-1]: True
            for row in changes
            for item in row["changes"]
        }
        kind = effective_class(
            op.kind,
            [arguments, fields],
            projection.effects,
            grant.reserved | {grant.agent_id},
        )
        if kind == Kind.PERSON_ONLY:
            raise FormRequiredError("Only a person can do this in the console.")
        if not changes:
            return projection, None
        if len({c["id"] for c in changes}) != len(changes):
            raise ToolError("Ambiguous change targets.")
        targets = {target for effect in projection.effects for target in effect.targets}
        if not targets.issuperset(c["id"] for c in changes):
            raise ToolError("Cannot verify every change target.")
        consent = kind == Kind.PROTECTED or projection.requires_consent
        payload = {
            **scope,
            "changes": changes,
            "consent": consent,
            "workflows": sorted(projection.workflows),
            "effect_digest": digest(
                [effect.evidence() for effect in projection.effects]
            ),
            "state_digest": digest([[c.before, c.after] for c in projection.changes]),
        }
        return projection, payload

    async def _count(
        self, grant: Admission, bound: str, counter: str, refusal: str, amount: int = 1
    ) -> None:
        """Count against one bound of the admitted turn, or refuse at its number.

        A human release is not part of the turn and is never counted.
        """
        limits = grant.limits
        if limits is None or grant.turn is None or grant.human_release:
            return
        turn, limit = grant.turn, int(getattr(limits, bound))

        def count(db: Session) -> bool:
            return flow_conversation.count_turn(
                db, grant.conversation_id, turn, counter, limit=limit, amount=amount
            )

        if not await run_db_async(count):
            raise ToolError(refusal)

    async def _offer(
        self, grant: Admission, op: Operation, error: FormRequiredError
    ) -> dict[str, Any]:
        """Record a form for the person and tell the agent nothing was changed.

        The offer carries the operation's reviewed title, a destination from
        the console's own list and the kinds of value left empty. It never
        carries a value from the request.
        """
        offer = {
            "operation_id": op.operation_id,
            "title": op.title,
            "form": agent_reads.form_for(op),
            "withheld": list(error.withheld),
        }
        if grant.turn is not None and grant.limits is not None:
            turn = grant.turn

            def record(db: Session) -> None:
                flow_conversation.record_turn_entry(
                    db, grant.conversation_id, turn, "forms", offer, keep=5
                )

            await run_db_async(record)
        return {
            "status": "form",
            **offer,
            "note": (
                "Nothing was changed. The person can do this in the console "
                "form. They type any person, address, amount or credential."
            ),
        }

    async def redirect(
        self, caller: UserContext, args: dict[str, Any], error: FormRequiredError
    ) -> dict[str, Any]:
        """Turn a refused write input into a form offer for this person.

        Raises:
            ToolError: The operation is unknown, a read, or outside the
                person's role, so there is no form to offer.
        """
        try:
            grant, allowed = await self.access(caller, CALL_OPERATION)
        except ToolError:
            # A caller without the agent's access gets the refusal as before.
            raise error from None
        op = self.manifest.operations.get(str(args.get("operation_id")))
        if (
            not op
            or not op.reviewed
            or op.kind == Kind.READ
            or op.operation_id not in allowed | grant.redirects
            or grant.proposals is None
            or grant.batch is not None
        ):
            raise error
        await self._count(
            grant, "tools", "tools", "This turn reached its limit of tool calls."
        )
        return await self._offer(grant, op, error)

    async def _read_operation(
        self, grant: Admission, op: Operation, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Return one read in the form its reviewed kind allows."""

        def resolve(db: Session) -> ReadKind:
            return agent_reads.effective_kind(
                db, op, arguments, grant.account_id, grant.user_id
            )

        kind = await run_db_async(resolve)
        if kind == ReadKind.CLOSED:
            return agent_reads.closed(op, arguments)
        refused = agent_reads.refused_arguments(op, arguments)
        if refused:
            # Before the handler runs: a count of matching rows is an answer.
            return agent_reads.closed(op, arguments, refused)
        data = await self.http.dispatch(grant, op, arguments)

        # Whose each session named in the reply is, from the stored owner. A
        # read of one approval request is about the session it came from.
        named = agent_reads.named_sessions(op, data)
        request = agent_reads.request_named(op, arguments)
        own: frozenset[str] = frozenset()
        about: str | None = None
        if named or request:

            def owned(db: Session) -> tuple[frozenset[str], str | None]:
                session = (
                    agent_reads.request_session(db, grant.account_id, request)
                    if request
                    else None
                )
                asked = named | {session} if session else named
                return (
                    agent_reads.owned(db, grant.account_id, grant.user_id, asked),
                    session,
                )

            own, about = await run_db_async(owned)
        result = agent_reads.present(
            op, kind, arguments, data, grant.user_id, own, about
        )
        size = len(json.dumps(result).encode())
        if size > agent_reads.MAX_RESULT_BYTES:
            raise ToolError("Narrow the request or use the console.")
        await self._count(
            grant,
            "read_bytes",
            "read_bytes",
            "This turn reached its limit for read results.",
            size,
        )
        if grant.turn is not None and grant.limits is not None:
            # Every read that reached the model is recorded, plain data too:
            # a name or a description is as much outside text as an issue.
            # A turn holds no more reads than tool calls, so none is dropped.
            turn, entry = grant.turn, agent_reads.label(op, arguments)
            keep = int(grant.limits.tools)

            def record(db: Session) -> None:
                flow_conversation.record_turn_entry(
                    db, grant.conversation_id, turn, "reads", entry, keep=keep
                )

            await run_db_async(record)
        return result

    async def _proposed(
        self, grant: Admission, op: Operation, arguments: dict[str, Any]
    ) -> agent_holds.WritePlan:
        """Ask the host to preview a write that is outside the turn's grant."""
        proposals = grant.proposals
        if proposals is None:
            raise ToolError("Cannot verify intent or read the target. Use the console.")
        return await run_db_async(
            lambda db: proposals.plan(db, self.manifest, op, arguments)
        )

    async def _call(
        self,
        caller: UserContext,
        grant: Admission,
        allowed: frozenset[str],
        args: dict[str, Any],
        decisions: Decisions | None = None,
        *,
        frozen_call: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Pre-read, project, guard and recheck before each atomic dispatch."""
        operation_id = args["operation_id"]
        if grant.human_release and (
            not decisions or args.get("request_id") != str(grant.human_release)
        ):
            raise ToolError("A decision only authorizes its own frozen request.")
        arguments: dict[str, Any] = {
            key: args[key] for key in ("path", "query", "body") if key in args
        }
        listed = self.manifest.operations.get(operation_id)
        try:
            op = self.checked_operation(operation_id, allowed)
            self._arguments(operation_id, arguments)
        except FormRequiredError as exc:
            # Refused on every path. A person who could do this gets the form.
            if (
                listed is None
                or listed.kind == Kind.READ
                or decisions is not None
                or frozen_call is not None
                or grant.batch is not None
                or grant.proposals is None
                or operation_id not in allowed | grant.redirects
            ):
                raise
            offer = await self._offer(grant, listed, exc)
            if listed.kind == Kind.PERSON_ONLY:
                raise FormRequiredError(
                    f"Only a person can do this in the console. "
                    f"Offered the form {offer['form']}."
                ) from None
            return offer
        if op.kind == Kind.READ:
            if args.get("dry_run"):
                return {"status": "preview", "operation_id": operation_id}
            return await self._read_operation(grant, op, arguments)
        if grant.batch is not None and frozen_call is None:
            raise ToolError("Review this dry run in the console before applying.")
        if "request_id" not in args:
            raise ToolError("A stable request ID is required for writes.")
        request_id = UUID(args["request_id"])

        def lookup(db: Session) -> agent_holds.HoldRecord | None:
            """Read the scoped journal without trusting a client-supplied hold id."""
            return agent_holds.read(db, grant.account_id, grant.user_id, request_id)

        prior = await run_db_async(lookup)
        same = {
            "operation_id": operation_id,
            "arguments": arguments,
            "conversation_id": str(grant.conversation_id),
        }
        if (
            prior
            and prior.denied
            and "plan_id" not in prior.payload
            and all(prior.payload.get(key) == value for key, value in same.items())
        ):
            # The answer stays the same in a later turn. Only a new request
            # can ask the person again.
            return {"status": "denied", "request_id": str(request_id)}
        # A card the agent proposed is rebuilt from its frozen request, never
        # from the person's message, so a later grant cannot relabel it.
        proposer = (prior.payload.get("proposer") if prior else None) or "person"
        plan = (
            grant.plans.get(intent_key(operation_id, arguments))
            if proposer == "person"
            else None
        )
        if plan is None:
            if prior and proposer == "person" and "proposer" in prior.payload:
                raise ToolError("Access changed. Review the change again.")
            proposer = "agent"
            try:
                plan = await self._proposed(grant, op, arguments)
            except FormRequiredError as exc:
                if decisions is not None or frozen_call is not None or prior:
                    raise
                return await self._offer(grant, op, exc)
        if plan.read_operation_id not in allowed:
            raise ToolError("Cannot verify intent or read the target. Use the console.")
        read = self.manifest.operations[plan.read_operation_id]
        if read.kind != Kind.READ or read.method != "GET":
            raise ToolError("An authorized read is required.")
        scope = request_scope(caller, grant, op, request_id, arguments)
        if prior:
            if "plan_id" in prior.payload:
                raise ToolError("Review this change in its original batch.")
            if any(prior.payload.get(key) != value for key, value in scope.items()):
                raise ToolError("This request ID belongs to another change.")
            if prior.status == "committed":
                return {"status": "committed", "receipts": prior.receipts}
            if prior.status == "cancelled":
                raise ToolError("This request is closed. Nothing was changed.")
            if prior.status in {"applying", "failed"}:
                # Sent once already. It is never sent again.
                raise ToolError(
                    "This request was sent and its outcome could not be "
                    "verified. Check the object in the console."
                )
            if prior.expires_at <= datetime.now(UTC):
                raise ToolError("This request has expired.")
        read_args = {"path": plan.read_path, "query": plan.read_query}
        self._arguments(read.operation_id, read_args)
        before = await self.http.dispatch(grant, read, read_args)
        try:
            projection, payload = self.project(
                grant, op, arguments, scope, plan, before
            )
        except FormRequiredError as exc:
            if proposer != "agent" or decisions is not None or prior:
                raise
            return await self._offer(grant, op, exc)
        if payload is None:
            if prior or frozen_call:
                raise ToolError("The target has changed. Review it again.")
            return {"status": "no_change"}
        if frozen_call is not None:
            if not decisions or digest(payload) != frozen_call["digest"]:
                raise ToolError(
                    "The target or policy changed. Review the change again."
                )
            payload = agent_holds.batch_payload(
                frozen_call, payload, list(decisions.approval_ids)
            )
            expected = digest(
                {**payload, "expires_at": decisions.expires_at.isoformat()}
            )
            if (
                grant.human_release != request_id
                or decisions.requester != grant.user_id
                or decisions.expires_at <= datetime.now(UTC)
                or not hmac.compare_digest(decisions.digest, expected)
                or decisions.workflows != frozenset(payload["workflows"])
                or not decisions.verify_review
            ):
                raise ToolError("This decision does not authorize the request.")
        elif grant.proposals is not None and (
            prior is None or "proposer" in prior.payload
        ):
            # Signed with the change: who thought of it, the reviewed title
            # of the operation and what outside content the agent had read.
            if proposer == "agent":
                payload["consent"] = True
            payload["proposer"] = proposer
            payload["title"] = op.title
            payload["read"] = (
                prior.payload.get("read", []) if prior else await self._reads(grant)
            )
        changes, consent = payload["changes"], payload["consent"]
        shown = agent_reads.scan(changes)
        if prior:
            agent_holds.check_frozen(prior, payload)
        if args.get("dry_run"):
            if proposer == "agent":
                # The agent chose this target itself. The preview names the
                # fields that would change and returns nothing the server
                # read: values come only from a counted, labelled read.
                shown = [
                    {
                        "id": change["id"],
                        "fields": [field["field"] for field in change["changes"]],
                    }
                    for change in changes
                ]
            return {
                "status": "preview",
                "method": op.method,
                "changes": shown,
                "digest": digest(payload),
                "requires_consent": consent,
            }
        waits = bool(consent or projection.workflows)
        if waits and decisions is None and prior is None:
            await self._count(
                grant,
                "cards",
                "cards",
                "This turn already has its limit of review cards. "
                "The person can decide those first.",
            )
        frozen = await run_db_async(
            lambda db: agent_holds.freeze(
                db,
                grant.account_id,
                grant.user_id,
                request_id,
                payload,
                grant.revision,
                expires_at=decisions.expires_at
                if frozen_call is not None and decisions
                else None,
            )
        )
        if waits and decisions is None:
            current_hold = await run_db_async(lookup)
            if current_hold and current_hold.denied:
                return {"status": "denied", "request_id": str(request_id)}
            return {
                "status": "held",
                "request_id": str(request_id),
                "digest": frozen,
                "proposer": payload.get("proposer", "person"),
            }
        if proposer == "agent" and decisions is None:
            raise ToolError("Only the person can confirm this change.")
        live, current = await self.access(caller, CALL_OPERATION)
        live_plan = (
            live.plans.get(intent_key(operation_id, arguments))
            if proposer == "person"
            else None
        )
        if live_plan is None and proposer == "agent":
            try:
                live_plan = await self._proposed(live, op, arguments)
            except ToolError:
                live_plan = None
        if (
            live.scope() != grant.scope()
            or live.runtime_key_id != grant.runtime_key_id
            or operation_id not in current
            or read.operation_id not in current
            or live.reserved != grant.reserved
            or not live_plan
            or live_plan.read_operation_id != plan.read_operation_id
            or live_plan.read_path != plan.read_path
            or live_plan.read_query != plan.read_query
            or live_plan.project(before) != projection
        ):
            raise ToolError("Access changed. Review the change again.")
        limits = grant.limits
        if limits is not None:
            ceiling = int(limits.daily_changes)
            today = await run_db_async(
                lambda db: agent_hold.changes_today(db, grant.account_id, grant.user_id)
            )
            if today + len(changes) > ceiling:
                raise ToolError(
                    "You reached today's limit of changes through the Preloop "
                    "agent. Make this change in the console."
                )
        if decisions is None:
            await self._count(
                grant,
                "direct_writes",
                "direct",
                "This turn reached its limit of direct changes.",
            )
        mutation = Mutation(
            grant.account_id,
            grant.user_id,
            request_id,
            frozen,
            self.http.handlers[operation_id],
            decisions,
            live_plan,
            projection.changes,
        )
        try:
            await self.http.dispatch(live, op, arguments, mutation=mutation)
        except ToolError:
            await run_db_async(
                lambda db: agent_holds.finish(db, mutation, succeeded=False)
            )
            # The same request may have been applied by a parallel call, which
            # this one then lost to. Report that receipt instead of an error.
            applied = await run_db_async(lookup)
            if (
                not applied
                or applied.status != "committed"
                or not hmac.compare_digest(applied.digest, frozen)
            ):
                raise
        else:
            await run_db_async(
                lambda db: agent_holds.finish(db, mutation, succeeded=True)
            )
        committed = await run_db_async(lookup)
        if not committed or committed.status != "committed":
            raise ToolError("Could not verify the operation outcome.")
        return {
            "status": "committed",
            "receipts": committed.receipts,
            "changes": shown,
        }

    async def _reads(self, grant: Admission) -> list[dict[str, Any]]:
        """Everything the agent had read before the change was frozen.

        What was read in an earlier turn is still in front of the model, so
        the record spans the whole conversation, the latest turn first.
        """
        return await run_db_async(
            lambda db: flow_conversation.recorded(
                db, grant.conversation_id, "reads", keep=agent_reads.MAX_RECORDED_READS
            )
        )


def _guide_description() -> str:
    """List every destination and the fields it accepts, from the registry."""
    lines = []
    for key, spec in registry().items():
        accepted = ", ".join(
            name
            + (
                ": argument comparison value, with "
                if field.type == "condition"
                else "="
                if field.choices
                else ""
            )
            + "|".join(field.choices)
            + (" by its name" if field.pick else "")
            + (", required" if field.required else "")
            for name, field in spec.fields.items()
        )
        lines.append(f"{key}: {spec.label}" + (f" ({accepted})" if accepted else ""))
    return (
        "Send the person to one to five console pages or forms, in order. They "
        "see one step at a time. A form opens with its choices made and its "
        "fields filled, and only the person submits it. Give every choice you "
        "know: a preset, repository, tracker or budget is named as the console "
        "shows it, never by an id. When the person limits a rule to some calls, "
        "send the tool and the condition, like state == closed. Whatever they "
        "asked for that a form has no field for goes into not_covered, in a few "
        "words. Destinations, with the fields each accepts:\n" + "\n".join(lines)
    )


def _register_bridge(mcp: DynamicFastMCP) -> None:
    """Use one closed schema for validation and MCP discovery per public tool."""

    class BridgeTool(Tool):
        """Check raw input before any coercion or approval handling."""

        async def run(self, arguments: dict[str, Any]) -> ToolResult:
            """Deny unbound and disabled calls, including cached named replay."""
            bridge = mcp.management_bridge
            caller = get_current_user_context()
            if not bridge or not caller:
                raise ToolError("The Preloop agent is disabled.")
            _validate(BRIDGE_SCHEMAS[self.name], arguments)
            if self.name == CALL_OPERATION:
                try:
                    validate_input(arguments)
                except FormRequiredError as exc:
                    # The values never reach a rule, an approver or a card.
                    return ToolResult(
                        structured_content=await bridge.redirect(caller, arguments, exc)
                    )
            grant, allowed = await bridge.access(caller, self.name)
            if self.name == CALL_OPERATION:
                if arguments["operation_id"] in grant.redirects:
                    # Refused below, after the form is offered. No rule or
                    # approver is asked about a call that cannot be made.
                    return ToolResult(
                        structured_content=await bridge.invoke(
                            caller, self.name, arguments
                        )
                    )
                bridge.checked_operation(arguments["operation_id"], allowed)
            if self.name == CODE_MODE:
                # The planner checks policy without opening any workflows.
                if _rule_workflow_id_var.get(None):
                    raise ToolError("Dry run requires independent approval.")
                return ToolResult(
                    structured_content=await bridge.invoke(caller, self.name, arguments)
                )
            approved, reason = await require_approval(
                tool_name=self.name,
                tool_source="builtin",
                account_id=caller.account_id,
                arguments=arguments,
                workflow_id=_rule_workflow_id_var.get(None),
                correlation_id=_correlation_id_var.get(None),
                justification=_justification_var.get(None),
            )
            if not approved:
                raise ToolError(reason or "Approval required.")
            return ToolResult(
                structured_content=await bridge.invoke(caller, self.name, arguments)
            )

    for name, description in (
        (
            LOOKUP,
            "Search what this release of Preloop does: its capabilities, "
            "documentation and operations. Local only. Also returns what is in "
            "the way for this person, what is switched off on this server and "
            "counts of what is set up.",
        ),
        (
            ASSESS,
            "Judge whether Preloop serves a goal. The server checks the "
            "evidence, writes the card for the person and says what to offer.",
        ),
        (GUIDE, _guide_description()),
        (
            PROPOSE_CONTRIBUTION,
            "Store a private draft of a public issue for the Preloop "
            "repository, after a not found verdict and only if the person "
            "wants one. Markdown headings, lists and code are fine. Set "
            "implement when the missing part is small and clear enough that a "
            "pull request could add it: the person is then offered one beside "
            "the issue. It never publishes: the person reviews and decides.",
        ),
        (FIND_OPERATIONS, "Find available Preloop operations or inspect one schema."),
        (
            CODE_MODE,
            'Dry run only. Call api.each() for the ordered changes selected by the request, or api.call("operation_id", {"path": {}, "query": {}, "body": {}}) with JSON arguments. Only the person can apply the reviewed list.',
        ),
        (
            CALL_OPERATION,
            "Read, preview or request a change through a Preloop operation.",
        ),
    ):
        mcp.add_tool(
            BridgeTool(
                name=name, description=description, parameters=BRIDGE_SCHEMAS[name]
            )
        )
