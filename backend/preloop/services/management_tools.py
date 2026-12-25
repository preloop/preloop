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
    crud_account,
    crud_audit_log,
    crud_user,
    tool_sets,
)
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.models.db.session import get_session_factory
from preloop.schemas.management_tools import AuditSearch
from preloop.services import agent_holds
from preloop.services.agent_guard import (
    effective_class,
    redact,
    secret_field,
    validate_input,
)
from preloop.services.agent_holds import Decisions, Mutation, digest
from preloop.services.approval_helper import require_approval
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
    Review,
    Route,
    argument_schema,
    build_manifest,
)
from preloop.services.policy import export_current_policy, export_policy_to_yaml
from preloop.tools.builtin_defs import (
    BRIDGE_SCHEMAS,
    CALL_OPERATION,
    CODE_MODE,
    FIND_OPERATIONS,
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
    """Register the existing reads and the three management bridge tools."""
    _register_bridge(mcp)

    @mcp.tool()
    async def search_audit_log(filters: AuditSearch, ctx: Context | None = None) -> Any:
        """Read a filtered page of the account audit log."""
        return await _read("search_audit_log", filters, ctx)

    from preloop.services.policy_management_tools import register_policy_tools

    register_policy_tools(mcp)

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
        if exact and exact not in allowed:
            raise ToolError("Your role or tool set does not allow this operation.")
        key = digest([grant.scope(), self.manifest.version, sorted(allowed)])
        query, start = args.get("query", "").strip().casefold(), 0
        if "cursor" in args:
            query, start = _resume(key, args["cursor"])
        matches = []
        for operation_id in allowed:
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
                "action_ids": [],
            }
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
            raise ToolError("Only a person can do this in the console.")
        if operation_id not in allowed:
            raise ToolError("Your role or tool set does not allow this operation.")
        return op

    def _arguments(self, operation_id: str, arguments: dict[str, Any]) -> None:
        """Validate all parameter locations before transport or projection."""
        op = self.manifest.operations[operation_id]
        try:
            schema = argument_schema(self.manifest, op)
        except ValueError:
            raise ToolError("Use the secure console form for this operation.") from None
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
        if name == FIND_OPERATIONS:
            return self._find(grant, allowed, args)
        if name == CODE_MODE:
            from preloop.services.code_planner import preview

            return await preview(self, caller, grant, allowed, args["source"])
        return await self._call(caller, grant, allowed, args)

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
            raise ToolError("Only a person can do this in the console.")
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
        op = self.checked_operation(operation_id, allowed)
        arguments: dict[str, Any] = {
            key: args[key] for key in ("path", "query", "body") if key in args
        }
        self._arguments(operation_id, arguments)
        if op.kind == Kind.READ:
            if args.get("dry_run"):
                return {"status": "preview", "operation_id": operation_id}
            data = await self.http.dispatch(grant, op, arguments)
            return {"origin": operation_id, "untrusted": True, "data": redact(data)}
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
        plan = grant.plans.get(intent_key(operation_id, arguments))
        if not plan or plan.read_operation_id not in allowed:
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
            if prior.expires_at <= datetime.now(UTC):
                raise ToolError("This request has expired.")
        read_args = {"path": plan.read_path, "query": plan.read_query}
        self._arguments(read.operation_id, read_args)
        before = await self.http.dispatch(grant, read, read_args)
        projection, payload = self.project(grant, op, arguments, scope, plan, before)
        if payload is None:
            if prior or frozen_call:
                raise ToolError("The target has changed. Review it again.")
            return {"status": "no_change"}
        changes, consent = payload["changes"], payload["consent"]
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
        if prior:
            agent_holds.check_frozen(prior, payload)
        if args.get("dry_run"):
            return {
                "status": "preview",
                "method": op.method,
                "changes": changes,
                "digest": digest(payload),
                "requires_consent": consent,
            }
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
        if (consent or projection.workflows) and decisions is None:
            current_hold = await run_db_async(lookup)
            if current_hold and current_hold.denied:
                return {"status": "denied", "request_id": str(request_id)}
            return {"status": "held", "request_id": str(request_id), "digest": frozen}
        live, current = await self.access(caller, CALL_OPERATION)
        live_plan = live.plans.get(intent_key(operation_id, arguments))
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
            # The same request may have been applied by a parallel call, which
            # this one then lost to. Report that receipt instead of an error.
            applied = await run_db_async(lookup)
            if (
                not applied
                or applied.status != "committed"
                or not hmac.compare_digest(applied.digest, frozen)
            ):
                raise
        committed = await run_db_async(lookup)
        if not committed or committed.status != "committed":
            raise ToolError("Could not verify the operation outcome.")
        return {
            "status": "committed",
            "receipts": committed.receipts,
            "changes": changes,
        }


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
                validate_input(arguments)
            _, allowed = await bridge.access(caller, self.name)
            if self.name == CALL_OPERATION:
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
