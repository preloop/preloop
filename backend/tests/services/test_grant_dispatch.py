"""Grant firewall and immutable upstream dispatch identity."""

from copy import deepcopy
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import httpx
import pytest

from preloop.services import dynamic_fastmcp as gateway
from preloop.services.grant_introspection import GrantResult


CONFIG = {
    "endpoint": "https://issuer.test/introspect",
    "client_id": "gateway",
    "client_secret": "synthetic-secret",
    "required_scopes": ["read"],
}
BINDING = {
    "available": True,
    "active": True,
    "scope": ["read"],
    "sub": "subject",
    "client_id": "client",
    "exp": None,
    "consent_ref": "consent",
    "cached": False,
}


Runtime = tuple[
    gateway.DynamicFastMCP,
    gateway.UserContext,
    AsyncMock,
    MagicMock,
    MagicMock,
    Callable[..., Any],
]


def server() -> SimpleNamespace:
    return SimpleNamespace(
        id="server-a",
        name="First owner",
        url="https://upstream.test/mcp",
        transport="streamable-http",
        auth_type="bearer",
        tool_prefix="first",
        auth_config={"token": "synthetic-bearer", "introspection": deepcopy(CONFIG)},
    )


@pytest.mark.asyncio
async def test_snapshot_releases_db_before_introspection_and_copies_credentials() -> (
    None
):
    row = server()
    db = MagicMock()
    introspect = AsyncMock(return_value=GrantResult(deepcopy(BINDING)))

    async def evaluate(*args: Any, **kwargs: Any) -> GrantResult:
        db.close.assert_called_once()
        return await introspect(*args, **kwargs)

    with (
        patch.object(gateway, "get_db", return_value=iter([db])),
        patch.object(
            gateway, "_resolve_proxied_tool_server", return_value=row
        ) as resolve,
        patch.object(gateway.grant_introspector, "evaluate", side_effect=evaluate),
    ):
        snapshot, grant = await gateway._prepare_grant_dispatch("account", "first_read")
    resolve.assert_called_once_with(db, "account", "first_read", None)
    introspect.assert_awaited_once()
    assert introspect.await_args.args[0] == "synthetic-bearer"
    assert introspect.await_args.kwargs == {"server_id": "server-a"}
    row.auth_config["token"] = "rotated"
    row.auth_config["introspection"]["required_scopes"].append("admin")
    assert snapshot.client_config["auth_config"]["token"] == "synthetic-bearer"
    assert snapshot.client_config["auth_config"]["introspection"][
        "required_scopes"
    ] == ["read"]
    assert snapshot.upstream_name == "read"
    assert grant.binding == BINDING


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "auth_type,key", [("bearer", "token"), ("oauth", "access_token")]
)
async def test_introspection_uses_exact_forwarded_auth_token(
    auth_type: str, key: str
) -> None:
    row = server()
    row.id = "00000000-0000-0000-0000-000000000123"
    row.auth_type = auth_type
    row.auth_config = {
        key: "stale-stored" if auth_type == "oauth" else "actual-forwarded",
        "token" if key != "token" else "access_token": "other",
        "introspection": CONFIG,
    }
    db = MagicMock()

    async def current_credentials(server_id: UUID) -> SimpleNamespace:
        db.close.assert_called_once()
        assert server_id == UUID(row.id)
        return SimpleNamespace(
            config={**row.auth_config, "access_token": "actual-forwarded"}
        )

    with (
        patch.object(gateway, "get_db", return_value=iter([db])),
        patch.object(gateway, "_resolve_proxied_tool_server", return_value=row),
        patch.object(
            gateway.grant_introspector, "evaluate", new_callable=AsyncMock
        ) as evaluate,
        patch(
            "preloop.services.upstream_mcp_oauth.UpstreamMCPOAuthService.credentials",
            side_effect=current_credentials,
        ) as credentials,
    ):
        evaluate.return_value = GrantResult(deepcopy(BINDING))
        snapshot, _ = await gateway._prepare_grant_dispatch("account", "first_read")
    assert evaluate.await_args.args[0] == "actual-forwarded"
    assert snapshot.client_config["auth_config"][key] == "actual-forwarded"
    if auth_type == "oauth":
        credentials.assert_awaited_once_with(UUID(row.id))
    else:
        credentials.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_introspection_config_keeps_existing_server_behavior() -> None:
    row = server()
    row.auth_config.pop("introspection")
    with (
        patch.object(gateway, "get_db", return_value=iter([MagicMock()])),
        patch.object(gateway, "_resolve_proxied_tool_server", return_value=row),
        patch.object(
            gateway.grant_introspector, "evaluate", new_callable=AsyncMock
        ) as evaluate,
    ):
        snapshot, grant = await gateway._prepare_grant_dispatch("account", "first_read")
    assert snapshot.upstream_name == "read"
    assert grant is None
    evaluate.assert_not_awaited()


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> Runtime:
    """Isolate gateway guards while exercising actual grant/policy/dispatch wiring."""
    from uuid import uuid4
    from fastmcp.tools import Tool
    from preloop.services.dynamic_mcp_server import UserContext
    from preloop.services.policy.schema import SensitiveDataConfig
    from preloop.services.sensitive_data.storage import prime_cache

    user = UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="caller",
        has_tracker=True,
        enabled_default_tools=[],
        enabled_proxied_tools=[],
    )
    mcp = gateway.DynamicFastMCP("grant-test")
    mcp.set_user_context_provider(lambda: user)
    mcp._proxied_tool_servers["first_read"] = "server-a"
    mcp._proxied_tool_server_names["first_read"] = "stale-list-name"
    monkeypatch.setattr(
        mcp,
        "list_tools",
        AsyncMock(return_value=[Tool(name="first_read", parameters={})]),
    )
    monkeypatch.setattr(gateway, "get_db", lambda: iter([MagicMock()]))
    monkeypatch.setattr(gateway.kill_switch_service, "tools_halted", lambda *a: False)
    monkeypatch.setattr(
        gateway.crud_tool_configuration, "get_multi_by_account", lambda *a, **k: []
    )
    monkeypatch.setattr(gateway, "_load_sensitive_data_policy", lambda *a: (None, None))
    prime_cache(user.account_id, SensitiveDataConfig())
    monkeypatch.setattr(mcp, "_persist_tool_call_activity", MagicMock())
    monkeypatch.setattr(mcp, "_halt_dispatch_denial", AsyncMock(return_value=None))
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=MagicMock())
    session.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "preloop.models.db.session.get_async_db_session", lambda: session
    )
    policy = AsyncMock(return_value=("allow", None, None))
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async", policy
    )
    deny_audit = MagicMock()
    monkeypatch.setattr(
        "preloop.services.policy_evaluator._log_policy_decision_async", deny_audit
    )
    audit = MagicMock()
    monkeypatch.setattr(
        "preloop.plugins.base.get_plugin_manager",
        lambda: SimpleNamespace(get_service=lambda *a: audit),
    )
    wrapper = mcp._create_proxied_tool_wrapper(
        "first_read", user.account_id, "Read", {"properties": {}}
    )
    mcp.tool()(wrapper)
    mcp._registered_proxied_tools.add(
        f"account_{user.account_id.replace('-', '_')}_first_read"
    )
    return mcp, user, policy, deny_audit, audit, wrapper


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["grant_inactive", "scope_not_granted", "introspection_unavailable"]
)
async def test_central_hard_denial_before_policy_approval_or_upstream(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    mcp, user, policy, deny_audit, audit, _ = runtime
    user.api_key_id = "00000000-0000-4000-8000-000000000111"
    user.runtime_principal_type = "managed_agent"
    user.runtime_principal_id = "00000000-0000-4000-8000-000000000112"
    user.runtime_principal_name = "Example agent"
    row = server()
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: row)
    monkeypatch.setattr(
        gateway.grant_introspector,
        "evaluate",
        AsyncMock(return_value=GrantResult(deepcopy(BINDING), reason)),
    )
    pool = MagicMock(get_client=AsyncMock())
    monkeypatch.setattr(gateway, "get_mcp_client_pool", lambda: pool)
    approval = AsyncMock()
    monkeypatch.setattr("preloop.services.approval_helper.require_approval", approval)
    result = await mcp.call_tool("first_read", {})
    assert result.is_error and reason in result.content[0].text
    policy.assert_not_awaited()
    approval.assert_not_awaited()
    pool.get_client.assert_not_awaited()
    assert deny_audit.call_args.kwargs["extra_details"]["grant"] == BINDING
    assert deny_audit.call_args.kwargs["rule_description"] == reason
    for field in (
        "api_key_id",
        "runtime_principal_type",
        "runtime_principal_id",
        "runtime_principal_name",
    ):
        assert deny_audit.call_args.kwargs["extra_details"][field] == getattr(
            user, field
        )

    assert audit.log_tool_call_async.call_args.kwargs["grant"] == BINDING
    assert gateway._grant_dispatch_var.get() is None


@pytest.mark.asyncio
async def test_optional_reason_uses_the_same_owner_as_dispatch(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An omitted optional reason must not trigger a second route lookup."""
    mcp, _, policy, _, _, _ = runtime
    row = server()
    resolve = MagicMock(side_effect=[row, None])
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", resolve)
    config = SimpleNamespace(
        tool_name="first_read",
        tool_source="mcp",
        mcp_server_id=row.id,
        upstream_name="read",
        managed_agent_id=None,
        justification_mode="optional",
    )
    monkeypatch.setattr(
        gateway.crud_tool_configuration,
        "get_multi_by_account",
        MagicMock(return_value=[config]),
    )
    monkeypatch.setattr(
        gateway.grant_introspector,
        "evaluate",
        AsyncMock(return_value=GrantResult(deepcopy(BINDING))),
    )
    policy.return_value = ("deny", None, None)
    await mcp.call_tool("first_read", {})
    resolve.assert_called_once()
    assert policy.await_args.kwargs["server_name"] == row.name


@pytest.mark.asyncio
async def test_rejected_personal_sign_in(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A rejected personal connection returns the member's reconnect link once."""
    from preloop.services.mcp_client_pool import MCPAuthenticationError

    mcp, user, _, _, _, wrapper = runtime
    snapshot = gateway.GrantDispatchSnapshot(
        account_id=user.account_id,
        tool_name="first_read",
        upstream_name="read",
        server_name="Example",
        client_config={"server_id": "server-a"},
        identity={"mode": "member", "connection_id": "private-member-connection"},
    )
    client = MagicMock(
        call_tool=AsyncMock(side_effect=MCPAuthenticationError(401, dispatched=True))
    )
    pool = MagicMock(get_client=AsyncMock(return_value=client))
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)
    monkeypatch.setattr(mcp, "_grant_dispatch_denial", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "preloop.services.approval_helper.require_approval",
        AsyncMock(return_value=(True, None)),
    )
    record_error = MagicMock()
    monkeypatch.setattr(gateway, "_record_mcp_server_error", record_error)
    token = gateway._grant_dispatch_var.set(snapshot)
    try:
        result = await wrapper()
    finally:
        gateway._grant_dispatch_var.reset(token)
    client.call_tool.assert_awaited_once()
    record_error.assert_not_called()
    assert result.is_error
    assert result.structured_content["code"] == "upstream_reconnect_required"
    assert result.structured_content["connect_url"].endswith(
        "/console/tools?connect=server-a"
    )
    assert "Reconnect" in result.content[0].text
    assert "dispatched=True" in caplog.text
    assert (
        "private-member-connection" not in repr(result.structured_content) + caplog.text
    )


@pytest.mark.asyncio
async def test_policy_and_approval_share_exact_prefix_owner_and_token_snapshot(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp, user, policy, _, audit, wrapper = runtime
    row = server()
    resolve = MagicMock(return_value=row)
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", resolve)
    monkeypatch.setattr(
        gateway.grant_introspector,
        "evaluate",
        AsyncMock(return_value=GrantResult(deepcopy(BINDING))),
    )
    pool = MagicMock(get_client=AsyncMock())
    client = MagicMock(call_tool=AsyncMock(return_value=[]))
    pool.get_client.return_value = client
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)
    monkeypatch.setattr(gateway, "get_mcp_client_pool", lambda: pool)

    async def approve(**kwargs: Any) -> tuple[bool, str]:
        assert kwargs["server_name"] == "First owner"
        row.id = "replacement-owner"
        row.auth_config["token"] = "rotated-token"
        row.tool_prefix = "replacement"
        return True, ""

    monkeypatch.setattr("preloop.services.approval_helper.require_approval", approve)
    await mcp.call_tool("first_read", {})
    resolve.assert_called_once()
    assert policy.await_args.kwargs["extra_bindings"]["grant"] == BINDING
    assert policy.await_args.kwargs["server_name"] == "First owner"
    assert policy.await_args.kwargs["extra_details"]["grant"] == BINDING
    assert pool.get_client.await_args.kwargs["server_id"] == "server-a"
    assert (
        pool.get_client.await_args.kwargs["auth_config"]["token"] == "synthetic-bearer"
    )
    client.call_tool.assert_awaited_once_with(
        "read",
        {},
        correlation_id=audit.log_tool_call_async.call_args.kwargs["correlation_id"],
    )
    assert audit.log_tool_call_async.call_args.kwargs["grant"] == BINDING
    assert gateway._grant_dispatch_var.get() is None


@pytest.mark.asyncio
async def test_direct_wrapper_and_async_approval_replay_do_not_bypass_grant(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp, user, policy, deny_audit, _, wrapper = runtime
    from tests.services.approval_replay_fixtures import approved_mcp_replay

    row = server()
    row.id = "00000000-0000-0000-0000-000000000123"
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: row)
    evaluate = AsyncMock(return_value=GrantResult(deepcopy(BINDING), "grant_inactive"))
    monkeypatch.setattr(gateway.grant_introspector, "evaluate", evaluate)
    approval = AsyncMock()
    monkeypatch.setattr("preloop.services.approval_helper.require_approval", approval)
    # Direct generated wrapper invocation and durable approval replay both gate.
    result = await wrapper()
    assert result.is_error and "grant_inactive" in result.content[0].text
    internal = f"account_{user.account_id.replace('-', '_')}_first_read"
    with approved_mcp_replay(
        monkeypatch,
        mcp,
        account_id=user.account_id,
        tool_name="first_read",
        upstream_name="read",
        server_id=UUID(row.id),
    ):
        result = await mcp.call_registered_tool_without_policy(
            internal, {}, account_id=user.account_id
        )
    assert result.is_error and "grant_inactive" in result.content[0].text
    assert evaluate.await_count == 2
    assert deny_audit.call_count == 2
    policy.assert_not_awaited()
    approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_revocation_during_human_wait_is_checked_on_same_snapshot(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp, user, policy, deny_audit, audit, wrapper = runtime
    row = server()
    resolve = MagicMock(return_value=row)
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", resolve)
    inactive = {**deepcopy(BINDING), "active": False}
    evaluate = AsyncMock(
        side_effect=[
            GrantResult(deepcopy(BINDING)),
            GrantResult(inactive, "grant_inactive"),
        ]
    )
    monkeypatch.setattr(gateway.grant_introspector, "evaluate", evaluate)
    pool = MagicMock(get_client=AsyncMock())
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)

    async def approve(**kwargs: Any) -> tuple[bool, str]:
        row.auth_config["token"] = "rotated-token"
        return True, ""

    monkeypatch.setattr("preloop.services.approval_helper.require_approval", approve)
    result = await mcp.call_tool("first_read", {})
    assert result.is_error and "grant_inactive" in result.content[0].text
    resolve.assert_called_once()
    assert evaluate.await_count == 2
    assert [call.args[0] for call in evaluate.await_args_list] == [
        "synthetic-bearer",
        "synthetic-bearer",
    ]
    pool.get_client.assert_not_awaited()
    assert deny_audit.call_args.kwargs["extra_details"]["grant"] == inactive
    assert audit.log_tool_call_async.call_args.kwargs["grant"] == inactive


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["timeout", "server_error", "inactive", "missing_scope"]
)
async def test_real_introspection_failure_never_forwards_runtime_tool(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from preloop.services.grant_introspection import GrantIntrospector

    mcp, _, policy, deny_audit, _, wrapper = runtime
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: server())

    def respond(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        if mode == "server_error":
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(
            200, json={"active": mode != "inactive", "scope": "other"}
        )

    transport = httpx.MockTransport(respond)
    introspector = GrantIntrospector(
        client_factory=lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs)
    )
    monkeypatch.setattr(gateway, "grant_introspector", introspector)
    pool = MagicMock(get_client=AsyncMock())
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)
    result = await mcp.call_tool("first_read", {})
    reason = (
        "grant_inactive"
        if mode == "inactive"
        else "scope_not_granted"
        if mode == "missing_scope"
        else "introspection_unavailable"
    )
    assert result.is_error and reason in result.content[0].text
    policy.assert_not_awaited()
    pool.get_client.assert_not_awaited()
    assert deny_audit.call_args.kwargs["rule_description"] == reason


@pytest.mark.asyncio
async def test_sensitive_server_scope_uses_snapshot_owner_over_stale_listing(
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services.policy.schema import SensitiveDataConfig
    from preloop.services.sensitive_data.detectors import DetectorConfig

    mcp, _, policy, _, _, wrapper = runtime
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: server())
    monkeypatch.setattr(
        gateway.grant_introspector,
        "evaluate",
        AsyncMock(return_value=GrantResult(deepcopy(BINDING))),
    )
    config = SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "owner-cards",
                    "on": ["tool.args"],
                    "types": ["credit_card"],
                    "action": "deny",
                    "scope": {"servers": ["First owner"]},
                }
            ]
        }
    )
    monkeypatch.setattr(
        gateway, "_load_sensitive_data_policy", lambda *a: (config, DetectorConfig())
    )
    pool = MagicMock(get_client=AsyncMock())
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)
    result = await mcp.call_tool(
        "first_read", {"note": "synthetic card 4111 1111 1111 1111"}
    )
    assert result.is_error and "owner-cards" in result.content[0].text
    policy.assert_not_awaited()
    pool.get_client.assert_not_awaited()


@pytest.fixture
def restricted_runtime(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> tuple[Runtime, MagicMock, SimpleNamespace]:
    """Use the actual restricted dispatch wiring with isolated authority state."""
    from uuid import uuid4
    from preloop.models.crud import crud_restricted_runtime

    mcp, user, *_ = runtime
    user.credential_type = "restricted_runtime"
    user.api_key_id = str(uuid4())
    row = server()
    row.id = str(uuid4())
    row.auth_config.pop("introspection")
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: row)
    current = SimpleNamespace(revoked=False)

    def check(*args: Any, **kwargs: Any) -> None:
        assert str(kwargs["account_id"]) == user.account_id
        assert str(kwargs["api_key_id"]) == user.api_key_id
        assert str(kwargs["server_id"]) == row.id
        assert kwargs["upstream_tool"] == "read"
        assert kwargs["scope"] == "mcp:write"
        if current.revoked:
            raise crud_restricted_runtime.RestrictedRuntimeDeniedError("revoked")

    authorize = MagicMock(side_effect=check)
    monkeypatch.setattr(crud_restricted_runtime, "authorize", authorize)
    return runtime, authorize, current


@pytest.mark.asyncio
async def test_restricted_denial_precedes_policy_approval_and_upstream(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, authorize, current = restricted_runtime
    mcp, _, policy, *_ = runtime
    current.revoked = True
    approval = AsyncMock()
    monkeypatch.setattr("preloop.services.approval_helper.require_approval", approval)
    pool = MagicMock(get_client=AsyncMock())
    monkeypatch.setattr(gateway, "get_mcp_client_pool", lambda: pool)
    result = await mcp.call_tool("first_read", {})
    assert result.is_error and "restricted runtime" in result.content[0].text
    authorize.assert_called_once()
    policy.assert_not_awaited()
    approval.assert_not_awaited()
    pool.get_client.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", ["approval", "connection"])
async def test_restricted_revocation_after_wait_never_dispatches(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
    wait: str,
) -> None:
    runtime, authorize, current = restricted_runtime
    mcp, _, _, _, _, wrapper = runtime
    client = MagicMock(call_tool=AsyncMock(return_value=[]))

    async def connect(**kwargs: Any) -> Any:
        if wait == "connection":
            current.revoked = True
        return client

    pool = MagicMock(get_client=AsyncMock(side_effect=connect))
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)

    async def approve(**kwargs: Any) -> tuple[bool, str]:
        if wait == "approval":
            current.revoked = True
        return True, ""

    monkeypatch.setattr("preloop.services.approval_helper.require_approval", approve)
    result = await mcp.call_tool("first_read", {})
    assert result.is_error and "restricted runtime" in result.content[0].text
    assert authorize.call_count >= 3
    if wait == "approval":
        pool.get_client.assert_not_awaited()
    else:
        pool.get_client.assert_awaited_once()
    client.call_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_restricted_builtin_and_unclaimed_replay_are_denied(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.tools import Tool

    runtime, authorize, _ = restricted_runtime
    mcp, user, policy, *_ = runtime
    user.allowed_flow_tools = ["search"]
    monkeypatch.setattr(
        mcp, "list_tools", AsyncMock(return_value=[Tool(name="search", parameters={})])
    )
    result = await mcp.call_tool("search", {})
    assert result.is_error and "exact MCP resource" in result.content[0].text
    authorize.assert_not_called()
    policy.assert_not_awaited()
    internal = f"account_{user.account_id.replace('-', '_')}_first_read"
    result = await mcp.call_registered_tool_without_policy(
        internal, {}, account_id=user.account_id
    )
    assert result.is_error and "approval replay unsupported" in result.content[0].text


@pytest.mark.asyncio
async def test_restricted_protocol_denies_resources_and_prompts_before_handlers(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
) -> None:
    runtime, _, _ = restricted_runtime
    mcp, _, _, _, _, _ = runtime
    handler = MagicMock(return_value="synthetic-protected-data")

    def protected_resource() -> str:
        return handler()

    mcp.resource("resource://protected")(protected_resource)
    assert await mcp.list_resources() == []
    assert await mcp.list_resource_templates() == []
    assert await mcp.list_prompts() == []
    with pytest.raises(PermissionError):
        await mcp.read_resource("resource://protected")
    with pytest.raises(PermissionError):
        await mcp.get_prompt("synthetic-protected-prompt")
    handler.assert_not_called()


@pytest.mark.asyncio
async def test_restricted_denial_precedes_upstream_introspection(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, _, current = restricted_runtime
    mcp, user, *_ = runtime
    current.revoked = True
    row = server()
    from uuid import uuid4

    row.id = str(uuid4())
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: row)
    introspect = AsyncMock(return_value=GrantResult(deepcopy(BINDING)))
    monkeypatch.setattr(gateway.grant_introspector, "evaluate", introspect)
    result = await mcp.call_tool("first_read", {})
    assert result.is_error
    introspect.assert_not_awaited()


@pytest.mark.asyncio
async def test_restricted_listing_cannot_reuse_cached_resource_authority(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.tools import Tool
    from preloop.models.crud import crud_account, crud_restricted_runtime

    runtime, _, _ = restricted_runtime
    mcp, user, *_ = runtime
    user.api_key_scopes = ("mcp:read", "mcp:write")
    mcp.add_tool(Tool(name="get_approval_status", parameters={}))
    mcp.add_tool(Tool(name="create_issue", parameters={}))
    user.mcp_tools_cache = [Tool(name="formerly_permitted", parameters={})]

    batch = MagicMock(
        side_effect=crud_restricted_runtime.RestrictedRuntimeDeniedError("narrowed")
    )
    monkeypatch.setattr(crud_restricted_runtime, "authorized_resources", batch)
    monkeypatch.setattr(
        "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
        lambda *a: [],
    )
    monkeypatch.setattr(
        crud_account, "get", lambda *a, **k: SimpleNamespace(meta_data={})
    )
    assert await gateway.DynamicFastMCP.list_tools(mcp, run_middleware=False) == []
    batch.assert_called_once()


@pytest.mark.asyncio
async def test_legacy_resource_protocol_still_executes_handlers(
    runtime: Runtime,
) -> None:
    mcp, *_ = runtime
    handler = MagicMock(return_value="synthetic-legacy-data")

    def protected_resource() -> str:
        return handler()

    mcp.resource("resource://legacy")(protected_resource)
    assert len(await mcp.list_resources()) == 1
    await mcp.read_resource("resource://legacy")
    handler.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["writable", "read_only", "collision"])
async def test_restricted_listing_batches_resources_and_denies_stale_cache(
    mode: str, runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uuid import UUID, uuid4
    from fastmcp.tools import Tool
    from preloop.models.crud import crud_account, crud_restricted_runtime

    mcp, user, *_ = runtime
    monkeypatch.delattr(mcp, "list_tools")
    user.credential_type = "restricted_runtime"
    user.api_key_id = str(uuid4())
    user.api_key_scopes = ("mcp:read", "mcp:write")
    mcp.add_tool(Tool(name="get_approval_status", parameters={}))
    mcp.add_tool(Tool(name="create_issue", parameters={}))
    user.mcp_tools_cache = [Tool(name="formerly_permitted", parameters={})]
    if mode == "read_only":
        user.api_key_scopes = ("mcp:read",)
    approved = server()
    approved.id = str(uuid4())
    replacement = server()
    replacement.id = str(uuid4())
    replacement.tool_prefix = "replacement"
    names = [f"read_{index}" for index in range(20)]
    if mode == "collision":
        approved.tool_prefix = ""
        names.append("get_approval_status")
    proxied = [
        (owner, SimpleNamespace(name=name, description="Fixture", input_schema={}))
        for owner in (approved, replacement)
        for name in names
    ]
    batch = MagicMock(
        side_effect=[
            [
                crud_restricted_runtime.ResourceScope(
                    server_id=UUID(approved.id), tools=names
                )
            ],
            crud_restricted_runtime.RestrictedRuntimeDeniedError("narrowed"),
        ]
    )
    monkeypatch.setattr(
        crud_restricted_runtime, "authorized_resources", batch, raising=False
    )
    monkeypatch.setattr(crud_restricted_runtime, "authorize", MagicMock())
    discovery = MagicMock(return_value=proxied)
    monkeypatch.setattr(
        "preloop.services.mcp_tool_discovery._get_proxied_tools_sync", discovery
    )
    monkeypatch.setattr(
        crud_account, "get", lambda *a, **k: SimpleNamespace(meta_data={})
    )
    opened = MagicMock(side_effect=lambda: iter([MagicMock()]))
    monkeypatch.setattr(gateway, "get_db", opened)
    snapshots = AsyncMock(side_effect=AssertionError("per-tool DB lookup"))
    monkeypatch.setattr(gateway, "_prepare_grant_dispatch", snapshots)
    listed = await gateway.DynamicFastMCP.list_tools(mcp)
    if mode == "collision":
        assert {tool.name for tool in listed} == set(names)
        assert "get_approval_status" in user.mcp_proxy_server_names
    else:
        assert {tool.name for tool in listed} == {f"first_{name}" for name in names} | (
            {"get_approval_status"} if mode == "writable" else set()
        )
    assert opened.call_count == 1
    batch.assert_called_once()
    snapshots.assert_not_awaited()
    assert await gateway.DynamicFastMCP.list_tools(mcp) == []
    assert opened.call_count == 2
    assert batch.call_count == 2
    discovery.assert_called_once()


@pytest.mark.asyncio
async def test_direct_wrapper_preparation_failure_keeps_principal_evidence(
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable introspector cannot make a direct-call denial anonymous."""
    _, user, _, deny_audit, _, wrapper = runtime
    user.api_key_id = "00000000-0000-4000-8000-000000000111"
    user.runtime_principal_id = "00000000-0000-4000-8000-000000000112"
    monkeypatch.setitem(
        wrapper.__globals__,
        "_prepare_grant_dispatch",
        AsyncMock(side_effect=RuntimeError("unavailable")),
    )
    result = await wrapper()
    assert result.is_error
    fields = deny_audit.call_args.kwargs
    assert fields["rule_description"] == "introspection_unavailable"
    assert fields["extra_details"]["api_key_id"] == user.api_key_id
    assert fields["extra_details"]["runtime_principal_id"] == user.runtime_principal_id


@pytest.mark.asyncio
async def test_oauth_grant_evidence_separates_credential_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refresh cannot inherit evidence from the preceding OAuth credential."""
    from uuid import uuid4

    snapshot = gateway.GrantDispatchSnapshot(
        "account",
        "read",
        "Example",
        "read",
        {
            "server_id": str(uuid4()),
            "auth_type": "oauth",
            "auth_config": {"introspection": CONFIG},
        },
        registry_revision="2026-11-17T00:00:00",
        grant_revision="example-credential-generation",
    )
    current = SimpleNamespace(
        version=1,
        config={
            "access_token": "synthetic-token",
            "introspection": CONFIG,
        },
    )
    monkeypatch.setattr(
        "preloop.services.upstream_mcp_oauth.UpstreamMCPOAuthService.credentials",
        AsyncMock(return_value=current),
    )
    monkeypatch.setattr(
        gateway.grant_introspector,
        "evaluate",
        AsyncMock(return_value=GrantResult(deepcopy(BINDING))),
    )
    first = await gateway._evaluate_snapshot_grant(snapshot)
    current.version = 2
    second = await gateway._evaluate_snapshot_grant(snapshot)
    assert first.binding["server_revision"] != second.binding["server_revision"]
    assert "server_revision" not in BINDING


@pytest.mark.asyncio
async def test_failed_consent_lookup_does_not_replace_grant_refusal(
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Historical evidence is optional even when its database lookup fails."""
    from preloop.models.crud import crud_audit_log

    mcp, user, policy, denial, _, wrapper = runtime
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *a: server())
    binding = {
        **BINDING,
        "active": False,
        "consent_ref": None,
        "server_id": "server-a",
        "server_revision": "revision-a",
    }
    monkeypatch.setattr(
        gateway.grant_introspector,
        "evaluate",
        AsyncMock(return_value=GrantResult(binding, "grant_inactive")),
    )
    monkeypatch.setattr(gateway, "_reference_only_in_scope", lambda *a, **kw: False)
    lookup = MagicMock(side_effect=RuntimeError("lookup unavailable"))
    monkeypatch.setattr(crud_audit_log, "get_last_grant_consent", lookup)
    pool = MagicMock(get_client=AsyncMock())
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)
    result = await mcp.call_tool("first_read", {})
    assert result.is_error and "grant_inactive" in result.content[0].text
    lookup.assert_called_once()
    assert (
        "last_known_consent_ref"
        not in denial.call_args.kwargs["extra_details"]["grant"]
    )
    pool.get_client.assert_not_awaited()
    policy.assert_not_awaited()


@pytest.mark.asyncio
async def test_member_refusal_in_direct_wrapper_and_approval_replay(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct tool helpers and poll replay refuse before calling policy."""
    mcp, user, policy, _, _, wrapper = runtime
    row = server()
    row.connection_mode = "per_member"
    monkeypatch.setattr(gateway, "_resolve_proxied_tool_server", lambda *args: row)
    monkeypatch.setattr(
        gateway,
        "select_connection",
        MagicMock(side_effect=gateway.SignInRequiredError(str(row.id), row.name)),
    )
    audit = MagicMock()
    monkeypatch.setattr(mcp, "_record_attributed_refusal", audit)
    client = AsyncMock()
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", client)
    internal = f"account_{user.account_id.replace('-', '_')}_first_read"
    for result in (
        await wrapper(),
        await mcp.call_registered_tool_without_policy(
            internal, {}, account_id=user.account_id
        ),
    ):
        assert result.is_error
        assert result.structured_content["code"] == "upstream_sign_in_required"
        assert result.structured_content["connect_url"].endswith(str(row.id))
    assert audit.call_count == 2
    policy.assert_not_awaited()
    client.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "route", "revoked", "policy"])
async def test_restricted_approved_dispatch(
    restricted_runtime: tuple[Runtime, MagicMock, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """An async claim is still subject to the live resource and policy checks."""
    from preloop.models.crud import approval_request
    from preloop.models.db.session import get_async_db_session
    from preloop.services import policy_evaluator
    from tests.services.approval_replay_fixtures import approved_mcp_replay

    runtime, _, current = restricted_runtime
    mcp, user, _, _, _, wrapper = runtime
    snapshot, _ = await gateway._prepare_grant_dispatch(
        user.account_id, "first_read", introspect=False, caller=user
    )
    assert snapshot
    server_id = snapshot.client_config["server_id"]
    client = MagicMock(call_tool=AsyncMock(return_value=[]))
    pool = MagicMock(get_client=AsyncMock(return_value=client))
    monkeypatch.setitem(wrapper.__globals__, "get_mcp_client_pool", lambda: pool)
    monkeypatch.setattr(mcp, "_observe_mcp_dispatch", AsyncMock())
    session = get_async_db_session()
    session.__aenter__.return_value.run_sync = AsyncMock(return_value=set())
    current.revoked = change == "revoked"
    with approved_mcp_replay(
        monkeypatch,
        mcp,
        account_id=user.account_id,
        tool_name="first_read",
        upstream_name="read",
        server_id=UUID(server_id),
    ):
        request = approval_request.get_approval_request_async.return_value
        request.rule_context = {
            "poll_resource": {
                "server_id": server_id,
                "tool": "other" if change == "route" else "read",
            }
        }
        if change == "policy":
            policy_evaluator.evaluate_policy_async.return_value = (
                policy_evaluator.PolicyDecision("deny", None, None, matched=True)
            )
        token = gateway._bypass_approval_var.set(True)
        try:
            result = await mcp.call_registered_tool_without_policy(
                f"account_{user.account_id.replace('-', '_')}_first_read",
                {},
                account_id=user.account_id,
            )
        finally:
            gateway._bypass_approval_var.reset(token)
            gateway._grant_dispatch_var.set(None)
    if change == "none":
        client.call_tool.assert_awaited_once()
        assert client.call_tool.await_args.args == ("read", {})
    else:
        assert result.is_error
        pool.get_client.assert_not_awaited()


@pytest.mark.asyncio
async def test_member_refresh_pools_the_current_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pool metadata must describe the token returned after refresh."""
    from uuid import uuid4

    row = server()
    row.id = uuid4()
    row.connection_mode = "per_member"
    row.auth_type = "oauth"
    identity = {"mode": "member", "connection_id": str(uuid4())}
    monkeypatch.setattr(gateway, "get_db", lambda: iter([MagicMock()]))
    monkeypatch.setattr(
        gateway, "_resolve_proxied_tool_server", MagicMock(return_value=row)
    )
    monkeypatch.setattr(
        gateway, "select_connection", MagicMock(return_value=({}, identity, 1))
    )
    current = SimpleNamespace(config={"access_token": "example"}, version=2)
    monkeypatch.setattr(
        "preloop.services.upstream_mcp_oauth.UpstreamMCPOAuthService.credentials",
        AsyncMock(return_value=current),
    )
    snapshot, _ = await gateway._prepare_grant_dispatch("account", "first_read")
    assert snapshot is not None
    assert (
        snapshot.connection_version == snapshot.client_config["connection_version"] == 2
    )
    assert snapshot.client_config["auth_config"] == current.config
