"""Contract tests for the management bridge, including unreviewed route drift."""

import re
from collections import Counter
from collections.abc import Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import yaml
from fastapi import APIRouter, Depends, FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.api.auth.jwt import create_access_token, get_current_active_user
from preloop.api.endpoints import account, teams
from preloop.models import models
from preloop.models.crud import agent_hold, crud_api_key, crud_audit_log, crud_team
from preloop.models.db.session import get_db_session
from preloop.services import management_auth, management_tools
from preloop.services.agent_guard import Change, Effect, effective_class
from preloop.services.agent_holds import Decisions, Projection, WritePlan
from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.management_auth import Admission
from preloop.services.management_tools import ManagementBridge, intent_key
from preloop.services.operation_classifier import (
    CORE_ROUTES,
    READ_KINDS,
    ReadKind,
    read_kind,
)
from preloop.services.operation_classifier import OperationClass as Kind
from preloop.services.operation_classifier import build_manifest, classify
from preloop.tools.builtin_defs import (
    CALL_OPERATION,
    CODE_MODE,
    COMPANIONS,
    FIND_OPERATIONS,
)
from preloop.utils import permissions
from preloop.utils.permissions import require_permission


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    """Read the repository contract independently of the reviewed route table."""
    path = Path(__file__).resolve().parents[3] / "openapi.yaml"
    source = path.read_text(encoding="utf-8")
    document: dict[str, Any]
    if hasattr(yaml, "CSafeLoader"):
        document = yaml.load(source, Loader=yaml.CSafeLoader)
    else:
        document = yaml.safe_load(source)
    return document


def test_all_routes_reviewed(schema: dict[str, Any]) -> None:
    """Every core operation has an exact reviewed method, template and id."""
    manifest = build_manifest(schema)
    manifest.require_coverage(exact=True)
    assert len(manifest.operations) == len(CORE_ROUTES)
    assert Counter(op.kind for op in manifest.operations.values()).keys() == set(Kind)


def test_every_read_has_one_reviewed_kind(schema: dict[str, Any]) -> None:
    """Each read has exactly one kind, and nothing else carries one."""
    manifest = build_manifest(schema)
    reads = {
        op.operation_id for op in manifest.operations.values() if op.kind == Kind.READ
    }
    assert sorted(reads - set(READ_KINDS)) == []
    assert sorted(set(READ_KINDS) - reads) == []
    assert set(READ_KINDS.values()) == set(ReadKind)
    for op in manifest.operations.values():
        expected = READ_KINDS[op.operation_id] if op.kind == Kind.READ else None
        assert op.read_kind is expected, op.operation_id


def test_read_without_a_reviewed_kind_is_closed(schema: dict[str, Any]) -> None:
    """A new read, a plugin read and an unknown id are never sent."""
    paths = dict(schema["paths"])
    paths["/api/v1/new"] = {"get": {"operationId": "unreviewed"}}
    candidate = build_manifest({**schema, "paths": paths})
    # An unreviewed route is not a read at all: it is protected and unusable.
    assert candidate.operations["unreviewed"].kind == Kind.PROTECTED
    assert not candidate.operations["unreviewed"].reviewed
    assert read_kind("unreviewed") is ReadKind.CLOSED
    paths = {"/api/v1/plugin/things": {"get": {"operationId": "plugin_things"}}}
    plugin = build_manifest(
        {"paths": paths},
        plugins={("GET", "/api/v1/plugin/things"): ("plugin_things", Kind.READ)},
    )
    assert plugin.operations["plugin_things"].reviewed
    assert plugin.operations["plugin_things"].read_kind is ReadKind.CLOSED


# Areas that are never sent to the agent, restated here apart from the table:
# sign-in, signing, telemetry, webhooks, exports, desktop and remote control,
# credentials and pairing, and raw logs and transcripts of sessions and runs.
_NEVER_SENT = re.compile(
    r"^/api/v1/(auth|signing|telemetry|desktop|event-webhooks|webhooks|exports)"
    r"(/|$)"
    r"|/(export|logs|credentials|machine-credentials|webhook|control|workspace"
    r"|interactions|enrollments?|device-overlay|managed-settings)(/|$)"
    r"|^/api/v1/runtime-sessions/\{runtime_session_id\}/."
    r"|telemetry"
)


def test_closed_areas_and_search_bodies_are_never_sent() -> None:
    """Closed areas stay closed, and so does every read that is not a GET."""
    reads = {
        (method, template): READ_KINDS[operation]
        for (method, template), (operation, kind) in CORE_ROUTES.items()
        if kind == Kind.READ
    }
    covered = [route for route in reads if _NEVER_SENT.search(route[1])]
    assert len(covered) > 50
    assert [route for route in covered if reads[route] != ReadKind.CLOSED] == []
    assert [
        route
        for route in reads
        if route[0] != "GET" and reads[route] != ReadKind.CLOSED
    ] == []


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("flows/summary", ReadKind.PLAIN),
        ("users", ReadKind.PLAIN),
        ("runtime-sessions", ReadKind.PLAIN),
        ("issues", ReadKind.CONTENT),
        ("issues/{issue_id}", ReadKind.CONTENT),
        ("flows/{flow_id}", ReadKind.CONTENT),
        ("approval-requests/{request_id}", ReadKind.CONTENT),
        ("audit-logs", ReadKind.CONTENT),
        # Names and details that come from sessions, runs or outside systems.
        ("artifacts", ReadKind.CONTENT),
        ("attention/extension-items", ReadKind.CONTENT),
        ("attention/spend-outliers", ReadKind.CONTENT),
        ("console/briefing/activity", ReadKind.CONTENT),
        ("cost/report-items", ReadKind.CONTENT),
        ("fleet/code-activity", ReadKind.CONTENT),
        ("flow-conversations/{conversation_id}/turns", ReadKind.CONTENT),
        ("flows/executions/{execution_id}/logs", ReadKind.CLOSED),
        ("runtime-sessions/{runtime_session_id}/turns", ReadKind.CLOSED),
        ("auth/api-keys", ReadKind.CLOSED),
        ("auth/users/me", ReadKind.CLOSED),
        ("event-webhooks/endpoints", ReadKind.CLOSED),
        ("signing/keys", ReadKind.CLOSED),
    ],
)
def test_read_kind_examples(path: str, expected: ReadKind) -> None:
    """One reviewed example of each kind per area the first release names."""
    assert READ_KINDS[CORE_ROUTES["GET", "/api/v1/" + path][0]] is expected


def test_only_a_read_carries_a_kind(tmp_path: Path) -> None:
    """A kind on a write, a second kind or an unknown kind is rejected."""
    from preloop.services import operation_classifier

    assert operation_classifier._row("R GET /api/v1/a a_get plain")[2] == "plain"
    assert operation_classifier._row("R GET /api/v1/a a_get")[2] is None
    for row in (
        "W POST /api/v1/a a_post plain",
        "R GET /api/v1/a a_get plain content",
        "R GET /api/v1/a a_get open",
    ):
        with pytest.raises(ValueError):
            operation_classifier._row(row)


@pytest.mark.parametrize(
    ("path", "method"),
    [("new", "get"), ("flows", "patch"), ("flows/{flow_id}/extra", "post")],
)
def test_drift(schema: dict[str, Any], path: str, method: str) -> None:
    """New prefixes, methods and children fail even inside ordinary groups."""
    path = f"/api/v1/{path}"
    paths = dict(schema["paths"])
    paths[path] = {**paths.get(path, {}), method: {"operationId": "unreviewed"}}
    candidate = build_manifest({**schema, "paths": paths})
    with pytest.raises(ValueError, match="unreviewed"):
        candidate.require_coverage()
    assert classify(method, path) == Kind.PROTECTED
    assert candidate.operations["unreviewed"].kind == Kind.PROTECTED
    assert not candidate.operations["unreviewed"].reviewed


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/agents/{agent_id}/credentials/{credential_id}/first-use"),
        ("POST", "/api/v1/invitations/accept/existing"),
        ("POST", "/api/v1/policies/proposals"),
        ("POST", "/api/v1/policies/proposals/{pid}/resubmit"),
        ("POST", "/api/v1/scoped-rules/apply"),
        ("POST", "/api/v1/scoped-rules/review"),
        ("DELETE", "/api/v1/scoped-rules/clients/{rule_id}"),
        ("GET", "/api/v1/scoped-rules/agents"),
        ("GET", "/api/v1/scoped-rules/members"),
        (
            "POST",
            "/api/v1/upstream-connections/{server_id}/assignments/{kind}/{principal_id}/confirm",
        ),
        ("POST", "/api/v1/runners/{runner_id}/mcp"),
        ("PUT", "/api/v1/runners/{runner_id}/mcp"),
        ("PUT", "/api/v1/mcp-servers/{server_id}/runner-access"),
        ("GET", "/api/v1/upstream-connections/{server_id}/machines"),
        ("GET", "/api/v1/upstream-connections/{server_id}/mode-change"),
    ],
)
def test_console_decisions_are_person_only(method: str, path: str) -> None:
    """Membership, caller and proposal decisions stay human-only."""
    assert classify(method, path) == Kind.PERSON_ONLY


def test_deployed_schema() -> None:
    """Check application routes, including any installed plugin routes."""
    build_manifest(create_app().openapi()).require_coverage()


def test_reviewed_console_writes_are_person_only() -> None:
    """Even explicit operation grants cannot dispatch reviewed console writes."""
    from preloop.api.endpoints import (
        cost,
        flow_conversations,
        invitations,
        mcp_servers,
        upstream_connections,
    )
    from preloop.api.auth.ci_policy import restricted_route_inventory

    app = FastAPI()
    for module in (
        cost,
        flow_conversations,
        invitations,
        mcp_servers,
        upstream_connections,
    ):
        app.include_router(module.router, prefix="/api/v1")
    bridge = ManagementBridge(app, AsyncMock())
    inventory = restricted_route_inventory(app)
    assignment = (
        "/api/v1/upstream-connections/{server_id}/assignments/{kind}/{principal_id}"
        "/reviewed"
    )
    for method, path in (
        ("POST", "/api/v1/agent/conversations"),
        ("POST", "/api/v1/agent/conversations/{conversation_id}/messages"),
        ("POST", "/api/v1/agent/conversations/{conversation_id}/end"),
        ("POST", "/api/v1/agent/conversations/{conversation_id}/stop"),
        ("POST", "/api/v1/agent/workspace"),
        ("POST", "/api/v1/invitations/reviewed/create"),
        ("POST", "/api/v1/cost/reprice/reviewed"),
        ("POST", "/api/v1/mcp-servers/reviewed/create"),
        ("PUT", "/api/v1/mcp-servers/{server_id}/reviewed"),
        ("PUT", assignment),
        ("POST", assignment + "/authorize-token"),
    ):
        operation, kind = CORE_ROUTES[method, path]
        assert inventory[f"{method} {path}"] == "deny"
        assert kind == Kind.PERSON_ONLY
        assert operation not in bridge.http.handlers
        with pytest.raises(ToolError, match="Only a person"):
            bridge.checked_operation(operation, frozenset({operation}))


def test_explicit_plugin_reviews() -> None:
    """Only deployed, independently reviewed plugin operations are callable."""
    key = ("GET", "/api/v1/example")
    plugins = {key: ("extra", Kind.READ)}
    document = {"paths": {key[1]: {"get": {"operationId": "extra"}}}}
    build_manifest(document, plugins=plugins).require_coverage()
    assert not build_manifest({"paths": {}}, plugins=plugins).operations
    with pytest.raises(ValueError, match="Unreviewed"):
        build_manifest(document).require_coverage()
    with pytest.raises(ValueError, match="Conflicting"):
        build_manifest(
            document, plugins={("GET", "/api/v1/teams"): ("extra", Kind.READ)}
        )
    document["paths"][key[1]]["get"]["operationId"] = "renamed"
    with pytest.raises(ValueError, match="Unreviewed"):
        build_manifest(document, plugins=plugins).require_coverage()


def _extension_app() -> FastAPI:
    """Mount an inert extension with one FastAPI ID shared across five methods."""
    app = FastAPI()
    router = APIRouter()

    @router.api_route("/sample", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def sample() -> None:
        raise AssertionError("Unexpected request")

    app.include_router(router, prefix="/extension")
    return app


def test_bridge_excludes_unreviewed_multi_method_route() -> None:
    """No verb wins, even with an explicit allowlist containing the shared ID."""
    app = _extension_app()
    ordinary, kind = CORE_ROUTES["GET", "/api/v1/teams"]

    @app.get("/api/v1/teams", operation_id=ordinary)
    def teams() -> None:
        raise AssertionError("Unexpected request")

    schema = deepcopy(app.openapi())
    methods = schema["paths"]["/extension/sample"]
    assert set(methods) == {"get", "post", "put", "patch", "delete"}
    (shared,) = {spec["operationId"] for spec in methods.values()}
    with pytest.raises(ValueError, match="duplicate"):
        build_manifest(schema)

    admit = AsyncMock()
    bridge = ManagementBridge(app, admit)
    assert app.openapi() == schema
    assert set(bridge.manifest.operations) == {ordinary}
    assert shared not in bridge.http.handlers
    allowed = frozenset({ordinary, shared})
    assert bridge.checked_operation(ordinary, allowed).kind == kind
    with pytest.raises(ToolError, match="unsupported"):
        bridge.checked_operation(shared, allowed)
    for exact in (False, True):
        with pytest.raises(ValueError, match="Unreviewed") as error:
            bridge.manifest.require_coverage(exact=exact)
        assert shared in str(error.value)
    admit.assert_not_called()


def test_bridge_validates_excluded_methods() -> None:
    """Partial matches, missing IDs and dangling references still fail startup."""
    app = _extension_app()
    spec = app.openapi()["paths"]["/extension/sample"]["patch"]
    shared = spec["operationId"]
    spec["operationId"] = "different"
    with pytest.raises(ValueError, match="duplicate"):
        ManagementBridge(app, AsyncMock())
    spec["operationId"] = shared
    spec["responses"] = {"200": {"$ref": "#/components/schemas/Missing"}}
    with pytest.raises(ValueError, match="Unresolved"):
        ManagementBridge(app, AsyncMock())
    del spec["operationId"]
    with pytest.raises(ValueError, match="Missing or duplicate operation ID: PATCH"):
        ManagementBridge(app, AsyncMock())


def test_bridge_rejects_reviewed_ambiguity() -> None:
    """Review drift, protected methods and reserved IDs must fail closed."""
    app = _extension_app()
    path = "/extension/sample"
    shared = app.openapi()["paths"][path]["get"]["operationId"]
    for plugins in (
        {("POST", path): ("renamed", Kind.READ)},
        {("GET", "/other"): (shared, Kind.WRITE)},
        {("GET", path): (shared, Kind.PROTECTED)},
        {("GET", "/other"): ("reviewed", Kind.READ)},
    ):
        with pytest.raises(ValueError, match="duplicate"):
            ManagementBridge(app, AsyncMock(), plugins=plugins)

    protected = "/api/v1/access-bindings"
    reserved, kind = CORE_ROUTES["PUT", protected]
    assert kind == Kind.PROTECTED
    for template, operation_id in ((protected, "renamed"), (path, reserved)):
        app = FastAPI()

        @app.api_route(template, methods=["GET", "PUT"], operation_id=operation_id)
        def sample() -> None:
            raise AssertionError("Unexpected request")

        with pytest.raises(ValueError, match="duplicate"):
            ManagementBridge(app, AsyncMock())


@pytest.mark.parametrize("path", ["/extension/sample", "/other"])
def test_bridge_rejects_separate_routes_with_same_id(path: str) -> None:
    """A collision between handlers cannot be attributed to one api_route."""
    app = _extension_app()
    shared = app.openapi()["paths"]["/extension/sample"]["get"]["operationId"]

    @app.head(path, operation_id=shared)
    def other() -> None:
        raise AssertionError("Unexpected request")

    app.openapi_schema = None
    with pytest.raises(ValueError, match="duplicate"):
        ManagementBridge(app, AsyncMock())


def test_ambiguous_operation_or_missing_type() -> None:
    """Never pick one of two handlers or resolve a remote reference."""
    item = {"operationId": "example"}
    with pytest.raises(ValueError, match="duplicate"):
        build_manifest({"paths": {"/example": {"get": item, "post": item}}})
    with pytest.raises(ValueError, match="Unresolved"):
        build_manifest(
            {
                "paths": {
                    "/example": {
                        "get": {
                            **item,
                            "requestBody": {"$ref": "https://example.com/schema"},
                        }
                    }
                }
            }
        )


@pytest.mark.parametrize(
    ("expected", "route"),
    [
        (Kind.READ, "GET tool-sets/mine"),
        (Kind.READ, "POST runtime-sessions/search"),
        (Kind.READ, "POST sessions/query"),
        (Kind.READ, "GET sessions/resolve"),
        (Kind.READ, "POST effective-access/preview"),
        (Kind.READ, "GET auth/users/me/access"),
        (Kind.READ, "GET actions"),
        (Kind.READ, "GET console/me"),
        (Kind.PERSON_ONLY, "PATCH console/me"),
        (Kind.READ, "GET agents/{agent_id}/activity"),
        (Kind.READ, "GET agents/extension-policy/{agent_kind}/receipts"),
        (Kind.READ, "POST flows/{flow_id}/precheck/evaluate"),
        (Kind.WRITE, "PUT flows/{flow_id}"),
        (Kind.WRITE, "POST account/kill-switch/activate"),
        (Kind.PROTECTED, "GET runtime-sessions/settings/embedding"),
        (Kind.PROTECTED, "GET agents/discovery-salt"),
        (Kind.PROTECTED, "GET notification-preferences/me/qr-code"),
        (Kind.PROTECTED, "GET runtime-sessions/resolve"),
        (Kind.PROTECTED, "POST invitations"),
        (Kind.PERSON_ONLY, "GET flows/{flow_id}/review-grant"),
        (Kind.PERSON_ONLY, "GET flow-change-proposals"),
        (Kind.READ, "GET policies/current"),
        (Kind.READ, "GET policies/history"),
        (Kind.READ, "GET policies/access-directory"),
        (Kind.READ, "GET policies/sensitive-data/directory"),
        (Kind.READ, "GET tools/registry/directory"),
        (Kind.READ, "POST policies/access-preview"),
        (Kind.READ, "POST policies/review"),
        (Kind.PROTECTED, "POST policies/prune-plan"),
        (Kind.PROTECTED, "POST policies/apply-reviewed"),
        (Kind.PERSON_ONLY, "GET policies/proposals"),
        (Kind.PERSON_ONLY, "POST policies/proposals/{pid}/apply"),
        (Kind.PERSON_ONLY, "POST policies/proposals/{pid}/decline"),
        (Kind.PERSON_ONLY, "POST approval-requests/decide-batch"),
        (Kind.PERSON_ONLY, "POST approval-requests/{request_id}/approve"),
        (Kind.PERSON_ONLY, "POST approval-requests/{request_id}/desktop-delivery"),
        (Kind.PERSON_ONLY, "POST agents/items/{item_id}/terminal-answer"),
        (Kind.PERSON_ONLY, "POST tools/registry/{entry_id}/decision"),
        (Kind.PERSON_ONLY, "POST auth/mfa/disable"),
        (Kind.PERSON_ONLY, "POST invitations/accept/sso"),
        (Kind.PERSON_ONLY, "POST account/deletion-request/confirm"),
        (Kind.PERSON_ONLY, "POST account/kill-switch/deactivate"),
        (Kind.PERSON_ONLY, "POST projects/{project_id}/transfer"),
    ],
)
def test_sensitive_examples(expected: Kind, route: str) -> None:
    """Exercise reads with side effects, ordinary mutations and hard exclusions."""
    method, suffix = route.split()
    assert classify(method, f"/api/v1/{suffix}") == expected


def test_effect_precedence() -> None:
    """Alias, delegated, restored and nested effects cannot lower protection."""
    ordinary = Effect(frozenset({"other"}), "policy", "policy")
    reserved = frozenset({"self", "own-rule"})
    for key in ("owner_id", "sso", "mfa", "approval_decision", "resume_after_stop"):
        fields = {"children": [{"grant": True}, {key: False}]}
        assert (
            effective_class(Kind.PROTECTED, fields, (ordinary,), reserved)
            == Kind.PERSON_ONLY
        )
    for indirect in (
        replace(ordinary, governance_after="restored"),
        replace(ordinary, targets=frozenset({"own-rule"})),
        replace(ordinary, kind=Kind.PERSON_ONLY),
    ):
        delegated = replace(ordinary, children=(indirect,))
        assert (
            effective_class(Kind.WRITE, {}, (delegated,), reserved) == Kind.PERSON_ONLY
        )
    assert (
        effective_class(Kind.WRITE, {"name": "new"}, (ordinary,), reserved)
        == Kind.WRITE
    )
    for key in ("tool_set_id", "max_budget", "roles", "credentials", "recipients"):
        assert (
            effective_class(Kind.WRITE, {key: []}, (ordinary,), reserved)
            == Kind.PROTECTED
        )
    with pytest.raises(ToolError, match="verify"):
        effective_class(Kind.WRITE, {}, (), reserved)


def test_generic_consequence() -> None:
    """Distinguish missing, null, deletion, array replacement and masked rotation."""
    change = Change("a", "Team", "1", None, {"name": "Team"})
    preview = change.preview()
    assert preview is not None
    assert preview["changes"][0]["before"] == "Absent"
    deletion = replace(change, before={"name": "Team"}, after=None)
    preview = deletion.preview()
    assert preview is not None
    assert preview["changes"][0]["after"] == "Absent"
    assert replace(change, before=change.after).preview() is None
    rotation = replace(
        change,
        before={"token": "old", "nested": {"tags": ["first"]}},
        after={"token": "new", "nested": {"tags": []}, "value": None},
    )
    preview = rotation.preview()
    assert preview is not None
    assert preview["changes"] == [
        {"field": "nested.tags", "before": ["first"], "after": []},
        {"field": "token", "before": "Hidden", "after": "Replaced"},
        {"field": "value", "before": "Absent", "after": None},
    ]


LIST = CORE_ROUTES["GET", "/api/v1/teams"][0]
DETAIL = CORE_ROUTES["GET", "/api/v1/teams/{team_id}"][0]
EDIT = CORE_ROUTES["PATCH", "/api/v1/teams/{team_id}"][0]
DECIDE = CORE_ROUTES["POST", "/api/v1/approval-requests/decide-batch"][0]


@dataclass
class Host:
    """Synthetic live host with a real signed session and local REST handlers."""

    caller: UserContext
    grant: Admission
    bridge: ManagementBridge
    args: dict[str, Any]
    team_id: UUID

    async def find(self, **args: Any) -> dict[str, Any]:
        """Run discovery through the same admission path as direct calls."""
        return await self.bridge.invoke(self.caller, FIND_OPERATIONS, args)

    async def call(self, **args: Any) -> dict[str, Any]:
        """Run a named request without relying on discovery."""
        return await self.bridge.invoke(self.caller, CALL_OPERATION, args)


@pytest.fixture
def host(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> Host:
    """Set up an actual API, account and an exact server-selected team edit."""
    app = FastAPI()
    app.include_router(teams.router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    account, owner = test_user.account_id, test_user.id
    team = crud_team.create(
        db_session,
        obj_in={"account_id": account, "name": "Support", "description": "First"},
    )
    team_id = team.id
    caller = UserContext(
        str(owner), str(account), "member", api_key_scopes=("mcp:read", "mcp:write")
    )
    args = {"path": {"team_id": str(team_id)}, "body": {"description": "Second"}}

    def project(current: dict[str, Any]) -> Projection:
        """Resolve the target name, prior version and every changed field."""
        return Projection(
            (
                Change(
                    current["id"],
                    current["name"],
                    current["updated_at"],
                    {"description": current["description"]},
                    args["body"],
                ),
            ),
            (Effect(frozenset({current["id"]}), "same", "same"),),
            frozenset({"independent"}),
        )

    plan = WritePlan(DETAIL, args["path"], {}, project, lambda _db, _changes: True)
    grant = Admission(
        account,
        owner,
        "builtin",
        uuid4(),
        "v1",
        create_access_token({"sub": str(owner)}),
        frozenset({LIST, DETAIL, EDIT, DECIDE}),
        plans={intent_key(EDIT, args): plan},
        preloop_agent=True,
        account_enabled=True,
        new_console=True,
    )

    async def admit(_: UserContext) -> Admission:
        """Return the host's current authority on each check."""
        return result.grant

    async def same_session(operation: Callable[[Session], Any]) -> Any:
        """Keep API and broker writes in the test transaction."""
        return operation(db_session)

    monkeypatch.setattr(management_tools, "run_db_async", same_session)
    result = Host(
        caller,
        grant,
        ManagementBridge(app, admit),
        {"operation_id": EDIT, **args, "request_id": str(uuid4())},
        team_id,
    )
    return result


@pytest.mark.asyncio
async def test_first_use_is_unavailable_to_management(host: Host) -> None:
    """An explicit operation grant cannot expose a member's credential receipt."""
    app = FastAPI()
    app.include_router(account.router, prefix="/api/v1")
    host.bridge = ManagementBridge(app, host.bridge.admit)
    route = "/api/v1/agents/{agent_id}/credentials/{credential_id}/first-use"
    operation = CORE_ROUTES["GET", route][0]
    host.grant = replace(host.grant, operations=frozenset({operation}))
    with pytest.raises(ToolError, match="role"):
        await host.find(operation_id=operation, schema=True)
    with pytest.raises(ToolError, match="Only a person"):
        await host.call(
            operation_id=operation,
            path={"agent_id": str(uuid4()), "credential_id": str(uuid4())},
        )


@pytest.mark.asyncio
async def test_live_discovery(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """Role filtering precedes paging, including exact-id and schema lookup."""
    page = await host.find(query="team", limit=1)
    assert len(page["operations"]) == 1 and page["next_cursor"]
    assert "schema" not in page["operations"][0]
    assert len((await host.find(cursor=page["next_cursor"]))["operations"]) == 2
    schema = (await host.find(operation_id=EDIT, schema=True))["operations"][0][
        "schema"
    ]
    assert "TeamUpdate" in schema["components"]["schemas"]
    assert "TeamCreate" not in schema["components"]["schemas"]
    assert (
        schema["components"]["schemas"]["TeamUpdate"]["additionalProperties"] is False
    )
    monkeypatch.setattr(
        permissions,
        "user_holds_permission",
        lambda db, user, name: name == "view_teams",
    )
    assert len((await host.find(query="team"))["operations"]) == 2
    with pytest.raises(ToolError, match="cursor"):
        await host.find(cursor=page["next_cursor"])
    with pytest.raises(ToolError, match="role"):
        await host.find(operation_id=EDIT, schema=True)
    with pytest.raises(ToolError, match="role"):
        await host.call(**host.args)
    result = await host.call(operation_id=LIST)
    assert result["untrusted"] and result["data"]["teams"][0]["name"] == "Support"


@pytest.mark.asyncio
async def test_grouped_hold(host: Host, db_session: Session) -> None:
    """A verified human and every workflow are required on the same revision."""
    key = UUID(host.args["request_id"])
    grant = host.grant
    preview = await host.call(**host.args, dry_run=True)
    assert preview["status"] == "preview"
    assert agent_hold.get(db_session, grant.account_id, grant.user_id, key) is None
    held = await host.call(**host.args)
    assert held["status"] == "held" and held == await host.call(**host.args)
    team = crud_team.get(db_session, id=host.team_id)
    assert team is not None and team.description == "First"
    proof = Decisions(
        held["digest"],
        grant.user_id,
        frozenset({"independent"}),
        datetime.now(UTC) + timedelta(minutes=1),
    )
    for bad in (
        replace(proof, requester=uuid4()),
        replace(proof, workflows=frozenset()),
        replace(proof, expires_at=datetime.now(UTC)),
        replace(proof, digest="stale"),
    ):
        with pytest.raises(ToolError, match="authorize"):
            await host.bridge.release(host.caller, key, bad)
    result = await host.bridge.release(host.caller, key, proof)
    assert result["status"] == "committed" and len(result["receipts"]) == 1
    team = crud_team.get(db_session, id=host.team_id)
    assert team is not None and team.description == "Second"
    assert (await host.call(**host.args))["receipts"] == result["receipts"]
    receipt = crud_audit_log.get(db_session, id=UUID(result["receipts"][0]["audit_id"]))
    assert receipt is not None and receipt.details is not None
    assert receipt.user_id == grant.user_id
    assert receipt.details["conversation_id"] == str(grant.conversation_id)
    assert receipt.details["change"]["changes"] == [
        {"field": "description", "before": "First", "after": "Second"}
    ]


@pytest.mark.asyncio
async def test_feature_gates_and_scope(host: Host) -> None:
    """Changing one gate or losing either scope is effective on the next call."""
    grant = host.grant
    for disabled in (
        replace(grant, preloop_agent=False),
        replace(grant, new_console=False),
        replace(grant, account_enabled=False),
        replace(grant, session=""),
        replace(grant, user_id=uuid4()),
    ):
        host.grant = disabled
        with pytest.raises(ToolError, match="disabled"):
            await host.call(operation_id=LIST)
        with pytest.raises(ToolError, match="disabled"):
            await host.find(query="team")
    host.grant = grant
    host.caller.api_key_scopes = ("mcp:read",)
    assert (await host.call(operation_id=LIST))["untrusted"]
    with pytest.raises(ToolError, match="role"):
        await host.call(**host.args)
    host.caller.api_key_scopes = ("mcp:write",)
    with pytest.raises(ToolError, match="disabled"):
        await host.call(**host.args)


@pytest.mark.asyncio
async def test_untrusted_arguments_and_missing_intent(host: Host) -> None:
    """The broker accepts no raw URLs, control arguments, extra fields or consent."""
    for args in (
        {"operation_id": LIST, "headers": {}},
        {"operation_id": LIST, "query": {"extra": "value"}},
        {"operation_id": DETAIL, "path": {"team_id": "../teams"}},
        {**host.args, "body": {"description": "changed"}},
        {**host.args, "body": {"name": "new", "extra": "ignored"}},
        {**host.args, "apply": True},
        {**host.args, "proof": "untrusted"},
        {**host.args, "request_id": "invalid"},
        {"operation_id": EDIT, "path": host.args["path"], "body": host.args["body"]},
    ):
        with pytest.raises(ToolError):
            await host.call(**args)
    with pytest.raises(ToolError, match="unsupported"):
        await host.call(operation_id="unknown")
    for args in ({}, {"query": "team", "schema": True}, {"query": "x", "limit": 51}):
        with pytest.raises(ToolError):
            await host.find(**args)
    host.grant = replace(host.grant, operations=frozenset({EDIT}))
    with pytest.raises(ToolError, match="read"):
        await host.call(**host.args)


@pytest.mark.asyncio
async def test_owner_proof(
    host: Host, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    """No implicit account fallback for hosted calls or resumed stale attempts."""
    host.caller.flow_id = str(uuid4())
    host.caller.flow_execution_id = str(uuid4())
    with pytest.raises(ToolError, match="proof"):
        await host.call(operation_id=LIST)
    host.grant = replace(host.grant, attempt_id=uuid4())
    conversation = SimpleNamespace(
        flow_id=host.caller.flow_id,
        execution_id=host.caller.flow_execution_id,
        owner_user_id=uuid4(),
        end_requested=False,
        state="working",
    )
    monkeypatch.setattr(
        management_auth.flow_conversation, "get", lambda *_: conversation
    )
    with pytest.raises(ToolError, match="owner"):
        await host.call(operation_id=LIST)
    conversation.owner_user_id = host.grant.user_id
    run = SimpleNamespace(
        flow_id=conversation.flow_id, runtime_attempt_id=uuid4(), status="RUNNING"
    )
    monkeypatch.setattr(management_auth.crud_flow_execution, "get", lambda *a, **k: run)
    with pytest.raises(ToolError, match="attempt"):
        await host.call(operation_id=LIST)
    run.runtime_attempt_id = host.grant.attempt_id
    with pytest.raises(ToolError, match="credential"):
        await host.call(operation_id=LIST)
    flow = SimpleNamespace(
        id=UUID(host.caller.flow_id),
        account_id=host.grant.account_id,
        allowed_mcp_tools=[CALL_OPERATION],
    )
    host.caller.allowed_flow_tools = flow.allowed_mcp_tools
    for explicit in (False, True):
        _, key_id = create_flow_runtime_token(
            db_session,
            flow=flow,
            execution_id=UUID(host.caller.flow_execution_id),
            attempt_id=run.runtime_attempt_id,
            owner_user_id=host.grant.user_id if explicit else None,
        )
        assert key_id
        host.caller.api_key_id = str(key_id)
        if explicit:
            assert (await host.call(operation_id=LIST))["untrusted"]
        else:
            with pytest.raises(ToolError, match="credential"):
                await host.call(operation_id=LIST)
    key = crud_api_key.get(db_session, id=key_id)
    assert key
    key.is_active = False
    db_session.flush()
    with pytest.raises(ToolError, match="credential"):
        await host.call(operation_id=LIST)


@pytest.mark.asyncio
async def test_expiry_and_drift(host: Host, db_session: Session) -> None:
    """A changed target, expired hold or policy revision invalidates release."""
    key = UUID(host.args["request_id"])
    grant = host.grant
    held = await host.call(**host.args)
    proof = Decisions(
        held["digest"],
        grant.user_id,
        frozenset({"independent"}),
        datetime.now(UTC) + timedelta(minutes=5),
    )
    host.grant = replace(grant, revision="v2")
    with pytest.raises(ToolError, match="another change"):
        await host.bridge.release(host.caller, key, proof)
    host.grant = grant
    team = crud_team.get(db_session, id=host.team_id)
    assert team
    crud_team.update(db_session, db_obj=team, obj_in={"description": "Third"})
    with pytest.raises(ToolError, match="changed"):
        await host.bridge.release(host.caller, key, proof)
    hold = agent_hold.get(db_session, grant.account_id, grant.user_id, key)
    assert hold and not hold.receipts
    hold.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.flush()
    with pytest.raises(ToolError, match="expired"):
        await host.bridge.release(host.caller, key, proof)


@pytest.mark.asyncio
async def test_no_op_and_lock_conflict(
    host: Host, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not write a no-op or claim a receipt when a version changes under lock."""
    key, plan = next(iter(host.grant.plans.items()))
    host.grant = replace(
        host.grant, plans={key: replace(plan, lock_and_verify=lambda *_: False)}
    )
    result = await host.call(**host.args)
    proof = Decisions(
        result["digest"],
        host.grant.user_id,
        frozenset({"independent"}),
        datetime.now(UTC) + timedelta(minutes=5),
    )
    # Reloading the permission plugin replaces the decorator's context variable.
    monkeypatch.setattr(
        permissions, "current_mutation", ContextVar("new", default=None)
    )
    with pytest.raises(ToolError, match="changed"):
        await host.bridge.release(host.caller, UUID(host.args["request_id"]), proof)
    assert permissions.current_mutation.get() is None
    team = crud_team.get(db_session, id=host.team_id)
    assert team and team.description == "First"
    crud_team.update(db_session, db_obj=team, obj_in={"description": "Second"})
    args = {**host.args, "request_id": str(uuid4())}
    assert (await host.call(**args))["status"] == "no_change"


@pytest.mark.asyncio
async def test_mcp_registration(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide every management tool, even on cached replay."""
    server = DynamicFastMCP("Bridge")
    server.set_user_context_provider(lambda: host.caller)
    management_tools.register_management_tools(server)
    monkeypatch.setattr(
        management_tools, "get_current_user_context", lambda: host.caller
    )
    registry = {
        tool.name: tool
        for tool in await FastMCP.list_tools(server, run_middleware=False)
    }
    names = {FIND_OPERATIONS, CALL_OPERATION, CODE_MODE, *COMPANIONS}
    assert {name for name in registry if name.startswith("preloop_")} == names
    assert not names.intersection(tool.name for tool in await server.list_tools())
    for name in names:
        with pytest.raises(ToolError, match="disabled"):
            await registry[name].run({"operation_id": LIST})
    server.management_bridge = host.bridge
    assert names.issubset(tool.name for tool in await server.list_tools())
    gate = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(management_tools, "require_approval", gate)
    host.caller.api_key_scopes = ("mcp:read",)
    result = await server.call_tool(
        CALL_OPERATION, {"operation_id": LIST}, run_middleware=False
    )
    assert result.structured_content and result.structured_content["untrusted"]
    with pytest.raises(ToolError, match="role"):
        await registry[CALL_OPERATION].run(host.args)
    token = management_tools._rule_workflow_id_var.set(str(uuid4()))
    try:
        with pytest.raises(ToolError, match="independent approval"):
            await registry[CODE_MODE].run({"source": "api.each()"})
    finally:
        management_tools._rule_workflow_id_var.reset(token)
    gate.assert_awaited_once()
    host.grant = replace(host.grant, preloop_agent=False)
    assert not names.intersection(tool.name for tool in await server.list_tools())
    with pytest.raises(ToolError, match="disabled"):
        await registry[CALL_OPERATION].run({"operation_id": LIST})


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [True, False])
async def test_grouped_plugin_write(
    host: Host, db_session: Session, held: bool
) -> None:
    """One HTTP mutation, two objects and one linked receipt per changed object."""
    app = host.bridge.http.app
    operation = "update_descriptions"
    route = "/api/v1/example/descriptions"

    @app.post(route, operation_id=operation)
    @require_permission("edit_teams")
    async def update_descriptions(
        text: str,
        db: Session = Depends(get_db_session),
        current_user: models.User = Depends(get_current_active_user),
    ) -> None:
        """A synthetic single-transaction plugin handler."""
        for team in crud_team.get_multi(db, account_id=str(current_user.account_id)):
            team.description = text
        db.commit()

    app.openapi_schema = None
    kind = Kind.PROTECTED if held else Kind.WRITE
    host.bridge = ManagementBridge(
        app, host.bridge.admit, plugins={("POST", route): (operation, kind)}
    )
    crud_team.create(
        db_session, obj_in={"name": "Second", "account_id": host.grant.account_id}
    )
    args = {"query": {"text": "Updated"}}

    def project(collection: dict[str, Any]) -> Projection:
        """Expand the collection before classifying and storing the group."""
        changes = tuple(
            Change(
                row["id"],
                row["name"],
                row["updated_at"],
                {"description": row["description"]},
                {"description": "Updated"},
            )
            for row in collection["teams"]
        )
        return Projection(
            changes, (Effect(frozenset(c.target_id for c in changes), "v1", "v1"),)
        )

    host.grant = replace(
        host.grant,
        operations=frozenset({operation, LIST}),
        plans={
            intent_key(operation, args): WritePlan(
                LIST, {}, {}, project, lambda *_: True
            )
        },
    )
    request_id = uuid4()
    result = await host.call(operation_id=operation, request_id=str(request_id), **args)
    if held:
        assert result["status"] == "held"
        proof = Decisions(
            result["digest"],
            host.grant.user_id,
            frozenset(),
            datetime.now(UTC) + timedelta(minutes=1),
        )
        result = await host.bridge.release(host.caller, request_id, proof)
    assert result["status"] == "committed"
    assert len({receipt["audit_id"] for receipt in result["receipts"]}) == 2
    assert len({receipt["object_id"] for receipt in result["receipts"]}) == 2


@pytest.mark.asyncio
async def test_person_only_handler_and_alias(host: Host) -> None:
    """A second spelling of a person-only handler cannot create a delegation."""
    app = host.bridge.http.app
    canonical = "/api/v1/approval-requests/decide-batch"
    alias = "/api/v1/example/settle"

    @app.post(canonical, operation_id=DECIDE)
    @app.post(alias, operation_id="alias")
    @require_permission("decide_approvals")
    def decide(
        db: Session = Depends(get_db_session),
        current_user: models.User = Depends(get_current_active_user),
    ) -> None:
        """No invocation through either spelling is permitted."""
        pytest.fail("A person-only handler was reached.")

    app.openapi_schema = None
    host.bridge = ManagementBridge(
        app, host.bridge.admit, plugins={("POST", alias): ("alias", Kind.WRITE)}
    )
    host.grant = replace(host.grant, operations=frozenset({DECIDE, "alias"}))
    assert not (await host.find(query="settle"))["operations"]
    with pytest.raises(ToolError, match="person"):
        await host.call(operation_id=DECIDE)
    with pytest.raises(ToolError, match="role"):
        await host.call(operation_id="alias")


@pytest.mark.asyncio
async def test_receipt_rollback(host: Host, db_session: Session) -> None:
    """A handler transaction rollback leaves neither a receipt nor success state."""
    await host.call(**host.args)
    request_id = UUID(host.args["request_id"])
    grant = host.grant
    transaction = db_session.begin_nested()
    row = agent_hold.get(
        db_session, grant.account_id, grant.user_id, request_id, lock=True
    )
    assert row is not None
    agent_hold.stage_receipts(db_session, row)
    audit_id = UUID(row.receipts[0]["audit_id"])
    receipt = crud_audit_log.get(db_session, id=audit_id)
    assert receipt and receipt.user_id == grant.user_id and receipt.change_id
    assert receipt.timestamp <= datetime.now(UTC).replace(tzinfo=None)
    assert receipt.acting_agent_id == row.payload["agent_id"]
    assert str(receipt.conversation_id) == row.payload["conversation_id"]
    agent_hold.stage_receipts(db_session, row)
    assert UUID(row.receipts[0]["audit_id"]) == audit_id
    transaction.rollback()
    assert crud_audit_log.get(db_session, id=audit_id) is None
    assert row.status == "held" and not row.receipts


@pytest.mark.asyncio
async def test_real_role_visibility(
    host: Host, test_viewer_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use seeded owner and viewer roles to exercise schema and content isolation."""
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    assert (await host.find(operation_id=DETAIL, schema=True))["operations"]
    host.caller.user_id = str(test_viewer_user.id)
    host.caller.account_id = str(test_viewer_user.account_id)
    host.grant = replace(
        host.grant,
        account_id=test_viewer_user.account_id,
        user_id=test_viewer_user.id,
        session=create_access_token({"sub": str(test_viewer_user.id)}),
    )
    assert not (await host.find(query="team"))["operations"]
    with pytest.raises(ToolError, match="role"):
        await host.find(operation_id=DETAIL, schema=True)
    with pytest.raises(ToolError, match="role"):
        await host.call(operation_id=DETAIL, path=host.args["path"])
