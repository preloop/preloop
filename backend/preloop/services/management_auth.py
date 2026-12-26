"""Bind management requests to live server authority and the ordinary HTTP API."""

import asyncio
import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Protocol
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session
from starlette.routing import Match

from preloop.api.auth.ci import get_current_actor
from preloop.api.auth.ci_policy import effective_routes, route_description
from preloop.api.auth.jwt import get_current_active_user, get_current_user
from preloop.api.auth.key_scopes import mcp_scope_allowed
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_flow_execution,
    flow_conversation,
)
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services.agent_holds import Mutation, WritePlan
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.kill_switch import tools_halted
from preloop.services.operation_classifier import Manifest, Operation
from preloop.services.operation_classifier import OperationClass as Kind
from preloop.utils import permissions

_dispatching: ContextVar[bool] = ContextVar("management_dispatch", default=False)


class Proposer(Protocol):
    """Host-supplied preview of a write that is outside the turn's grant."""

    def plan(
        self,
        db: Session,
        manifest: Manifest,
        op: Operation,
        arguments: dict[str, Any],
    ) -> WritePlan:
        """Return a plan that waits for the person, or refuse with a reason."""
        ...

    @property
    def typed(self) -> tuple[str, ...]:
        """The person's own messages in this conversation, and nothing else."""


class TurnLimits(Protocol):
    """Bounds the host sets for one admitted turn and one day."""

    @property
    def tools(self) -> int:
        """Tool calls in one turn."""

    @property
    def read_bytes(self) -> int:
        """Bytes of read results in one turn."""

    @property
    def direct_writes(self) -> int:
        """Changes without a card in one turn."""

    @property
    def cards(self) -> int:
        """Review cards opened in one turn."""

    @property
    def daily_changes(self) -> int:
        """Objects one person changes through the agent in a UTC day."""


@dataclass(frozen=True)
class Admission:
    """Live intersection of the owner's intent, tool set, rules and budget.

    The host resolves this on each request. The session is the owner's existing
    application session held by the broker. Never exchange an MCP key for it.
    Write plans are keyed by the digest of the exact authorized arguments.
    """

    account_id: UUID
    user_id: UUID
    agent_id: str
    conversation_id: UUID
    revision: str
    session: str = field(repr=False)
    operations: frozenset[str]
    plans: Mapping[str, WritePlan] = field(default_factory=dict)
    reserved: frozenset[str] = frozenset()
    attempt_id: UUID | None = None
    preloop_agent: bool = False
    account_enabled: bool = False
    new_console: bool = False
    human_release: UUID | None = None
    available_tools: frozenset[str] | None = None
    batch: dict[str, Any] | None = None
    turn: int | None = None
    runtime_key_id: UUID | None = None
    # A write outside ``plans`` is refused unless the host can preview it.
    proposals: Proposer | None = None
    limits: TurnLimits | None = None
    # Person-only operations this person could do in the console. Listed in
    # discovery with their form, never callable. Set by ``authorize``.
    redirects: frozenset[str] = frozenset()

    def runtime_id(self, caller: UserContext) -> str:
        """Serialize only the row ID verified for this caller and live attempt."""
        if not isinstance(self.runtime_key_id, UUID) or (
            str(self.runtime_key_id) != caller.api_key_id
        ):
            raise ToolError("Invalid runtime credential proof.")
        return str(self.runtime_key_id)

    def enabled(self, caller: UserContext, name: str) -> bool:
        """Require affirmative rollout, identity, scope and tool-set evidence."""
        return bool(
            self.preloop_agent is True
            and (self.available_tools is None or name in self.available_tools)
            and self.account_enabled is True
            and self.new_console is True
            and self.agent_id
            and self.revision
            and self.session
            and str(self.user_id) == caller.user_id
            and str(self.account_id) == caller.account_id
            and (
                not caller.managed_agent_id or caller.managed_agent_id == self.agent_id
            )
            and caller.credential_type != "restricted_runtime"
            and not caller.tool_set_unavailable
            and (caller.tool_surface is None or caller.tool_surface.allows(None, name))
            and (caller.allowed_flow_tools is None or name in caller.allowed_flow_tools)
            and mcp_scope_allowed(caller.api_key_scopes, "mcp:read")
        )

    def scope(self) -> dict[str, str]:
        """Return non-secret provenance for cursors, requests and receipts."""
        return {
            "account_id": str(self.account_id),
            "user_id": str(self.user_id),
            "agent_id": self.agent_id,
            "conversation_id": str(self.conversation_id),
            "attempt_id": str(self.attempt_id or ""),
            "revision": self.revision,
        }


def parse_runtime_key_id(value: object) -> UUID:
    """Require the canonical UUID string used by authenticated key metadata."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value
    ):
        raise ToolError("Invalid runtime credential proof.")
    return UUID(value)


def verify_owner(db: Session, caller: UserContext, grant: Admission) -> UUID | None:
    """Return the live key row ID for a verified hosted identity."""
    if not (
        caller.builtin_agent
        or caller.flow_id
        or caller.flow_execution_id
        or grant.attempt_id
        or caller.runtime_principal_type == "flow_execution"
    ):
        return None
    if not (caller.flow_id and caller.flow_execution_id and grant.attempt_id):
        raise ToolError("Missing owner or runtime proof.")
    thread = flow_conversation.get(db, grant.conversation_id, grant.account_id)
    if (
        not thread
        or thread.owner_user_id != grant.user_id
        or str(thread.flow_id) != caller.flow_id
        or str(thread.execution_id) != caller.flow_execution_id
        or thread.end_requested
        or (
            thread.state not in {"starting", "working"}
            and not (thread.state == "waiting" and grant.human_release)
        )
    ):
        raise ToolError("The conversation owner or run has changed.")
    run = crud_flow_execution.get(
        db, id=thread.execution_id, account_id=caller.account_id, refresh=True
    )
    if (
        not run
        or run.flow_id != thread.flow_id
        or run.runtime_attempt_id != grant.attempt_id
        or run.status != "RUNNING"
    ):
        raise ToolError("The runtime attempt is no longer active.")
    key_id = parse_runtime_key_id(caller.api_key_id)
    key = crud_api_key.get(db, id=key_id, account_id=caller.account_id)
    context = key.context_data if key else None
    if (
        not key
        or key.id != key_id
        or not key.is_valid()
        or key.requires_machine_authorization
        or key.user_id != grant.user_id
        or not isinstance(context, dict)
        or tuple(key.scopes) != caller.api_key_scopes
        or context.get("read_only_review")
        or context.get("conversation_owner_user_id") != caller.user_id
        or context.get("flow_id") != caller.flow_id
        or context.get("flow_execution_id") != caller.flow_execution_id
        or context.get("runtime_attempt_id") != str(grant.attempt_id)
    ):
        raise ToolError("The runtime credential is no longer authorized.")
    return key.id


_CONVERTER = re.compile(r"\{(\w+):\w+\}")


def _template(path: str) -> str:
    """Write a route path the way the API description does.

    A route may declare a converter (``{issue_id:path}``). The description,
    and so the reviewed table, names the same parameter without it. Path
    values stay single segments: ``dispatch`` refuses anything else.
    """
    return _CONVERTER.sub(r"{\1}", path)


class ManagementHTTP:
    """Dispatch only exact, reviewed FastAPI handlers with declared human rights."""

    def __init__(self, app: FastAPI, manifest: Manifest) -> None:
        """Index decorated handlers and propagate the strictest alias class."""
        self.app = app
        self.routes = tuple(effective_routes(app))
        self.handlers: dict[str, Callable[..., Any]] = {}
        # Permission a person needs for each person-only operation.
        self.person_only: dict[str, str] = {}
        by_route = {(op.method, op.template): op for op in manifest.operations.values()}
        human: set[Callable[..., Any]] = set()
        for route in self.routes:
            path, methods, endpoint = route_description(route)
            path = _template(path)
            for method in methods:
                op = by_route.get((method, path))
                if not op or not op.reviewed:
                    continue
                if op.kind == Kind.PERSON_ONLY:
                    human.add(endpoint)
                    permission = getattr(endpoint, "_management_permission", None)
                    if permission and path.startswith("/api/v1/"):
                        self.person_only[op.operation_id] = permission
                    continue
                original = getattr(route, "original_route", route)
                dependencies = {
                    dep.name: dep.call
                    for dep in getattr(
                        getattr(original, "dependant", None), "dependencies", ()
                    )
                }
                if (
                    not path.startswith("/api/v1/")
                    or dependencies.get("current_user")
                    not in {
                        get_current_active_user,
                        get_current_actor,
                        get_current_user,
                    }
                    or dependencies.get("db") is not get_db_session
                    or (
                        op.request_body
                        and "application/json" not in op.request_body.get("content", {})
                    )
                    or any(
                        p.get("required") and p["in"] not in {"path", "query"}
                        for p in op.parameters
                    )
                ):
                    continue
                if getattr(endpoint, "_management_permission", None):
                    self.handlers[op.operation_id] = endpoint
        self.handlers = {
            key: fn for key, fn in self.handlers.items() if fn not in human
        }

    def authorize(
        self, db: Session, caller: UserContext, grant: Admission, manifest: Manifest
    ) -> tuple[Admission, frozenset[str]]:
        """Bind the verified runtime ID and current endpoint permissions together."""
        if grant.session.count(".") != 2:
            raise ToolError("Missing application session proof.")
        try:
            user = get_current_user(token=grant.session, db=db)
        except HTTPException:
            raise ToolError("The application session is no longer active.") from None
        account = crud_account.get(db, id=grant.account_id)
        if (
            not account
            or not account.is_active
            or not user.is_active
            or user.id != grant.user_id
            or user.account_id != grant.account_id
            or getattr(user, "_auth_api_key", None) is not None
            or tools_halted(db, grant.account_id)
        ):
            raise ToolError("The owner or account is unavailable.")
        runtime_key_id = verify_owner(db, caller, grant)
        ctx = AuthorizationContext(account_id=user.account_id, db=db, user=user)
        decisions: dict[str, bool] = {}

        def holds(permission: str) -> bool:
            """Ask once per permission, with the plugin's decision on top."""
            if permission not in decisions:
                decisions[permission] = (
                    permissions.user_holds_permission(db, user, permission)
                    and authorize(ctx, permission, None).allowed
                )
            return decisions[permission]

        result = set()
        for key in grant.operations.intersection(self.handlers):
            op = manifest.operations[key]
            if op.kind != Kind.READ and not mcp_scope_allowed(
                caller.api_key_scopes, "mcp:write"
            ):
                continue
            if holds(self.handlers[key].__dict__["_management_permission"]):
                result.add(key)
        redirects = frozenset(
            key
            for key, permission in self.person_only.items()
            if grant.proposals is not None and holds(permission)
        )
        return (
            replace(grant, runtime_key_id=runtime_key_id, redirects=redirects),
            frozenset(result),
        )

    async def dispatch(
        self,
        grant: Admission,
        op: Operation,
        arguments: dict[str, Any],
        *,
        mutation: Mutation | None = None,
    ) -> Any:
        """Reach the first matching route in-process, with no redirects or ambient I/O."""
        if (
            _dispatching.get()
            or (op.kind == Kind.READ) != (mutation is None)
            or op.operation_id not in self.handlers
            or not op.template.startswith("/api/v1/")
        ):
            raise ToolError("This operation is unavailable.")
        path = op.template
        for key, value in arguments.get("path", {}).items():
            segment = str(value)
            if not re.fullmatch(r"[a-zA-Z0-9._~-]+", segment) or segment in {".", ".."}:
                raise ToolError("Invalid path parameter.")
            path = path.replace("{" + key + "}", segment)
        if "{" in path or "}" in path:
            raise ToolError("Missing path parameter.")
        scope = {"type": "http", "method": op.method, "path": path, "root_path": ""}
        for route in self.routes:
            if route.matches(scope)[0] == Match.FULL:
                template, _, endpoint = route_description(route)
                if (
                    _template(template) != op.template
                    or endpoint is not self.handlers[op.operation_id]
                ):
                    raise ToolError("Ambiguous operation target.")
                break
        else:
            raise ToolError("This operation is unavailable.")

        in_progress = _dispatching.set(True)
        # Use the same context as the permission decorator after plugin reloads.
        current_mutation = permissions.current_mutation
        token = current_mutation.set(mutation)
        try:
            async with (
                asyncio.timeout(30),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(
                        app=self.app, raise_app_exceptions=False
                    ),
                    base_url="http://localhost",
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
            ):
                response = await client.request(
                    op.method,
                    path,
                    params=arguments.get("query"),
                    json=arguments.get("body"),
                    headers={"Authorization": f"Bearer {grant.session}"},
                )
        except (httpx.HTTPError, TimeoutError):
            raise ToolError("Could not verify the operation outcome.") from None
        finally:
            current_mutation.reset(token)
            _dispatching.reset(in_progress)
        if response.status_code in {409, 412}:
            raise ToolError("The target has changed. Review it again.")
        if not response.is_success:
            raise ToolError("The application refused the operation.")
        if mutation:
            return None
        if (
            len(response.content) > 65536
            or response.headers.get("content-type", "").split(";")[0]
            != "application/json"
        ):
            raise ToolError("Narrow the request or use the console.")
        try:
            return response.json()
        except ValueError:
            raise ToolError("Cannot verify the response.") from None
