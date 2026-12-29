"""Reviewed mutations are eligible only after a side-effect-free policy check."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastmcp.tools import Tool

from preloop.models import models
from preloop.models.crud.tool_sets import ToolSurface
from preloop.services import dynamic_fastmcp as dispatch
from preloop.services import mcp_code_preflight as check
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.grant_introspection import GrantResult
from preloop.services.mcp_catalogue import CatalogueTool
from preloop.services.mcp_code_catalog import CodeEntry
from tests.services.test_consent_gated_tool_call_flow import owner

__all__ = ["owner"]


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    caller = UserContext(
        str(uuid4()), str(uuid4()), "member", managed_agent_id=str(uuid4())
    )
    server_id = str(uuid4())
    schema = {"properties": {"version": {"type": "integer"}}}
    entry = CodeEntry(
        "id",
        "update",
        "update",
        "demo",
        server_id,
        Tool(name="update", parameters=schema),
        "write",
        "update",
        "version",
    )
    caller.mcp_proxied_tools = {
        "update": CatalogueTool(
            SimpleNamespace(id=server_id),
            SimpleNamespace(name="update", description="", input_schema=schema),
        )
    }
    snapshot = dispatch.GrantDispatchSnapshot(
        caller.account_id,
        entry.name,
        entry.server,
        entry.upstream,
        {
            "server_id": server_id,
            "auth_type": "bearer",
            "auth_config": {"token": "private"},
        },
        registry_revision="first",
        grant_revision="grant",
        identity={"connection_id": str(uuid4())},
        connection_version=1,
    )
    gateway = MagicMock(spec=dispatch.DynamicFastMCP)
    gateway._halt_dispatch_denial.return_value = None
    gateway._restricted_runtime_denial.return_value = None
    prepare = AsyncMock(return_value=(snapshot, None))
    grant = AsyncMock(return_value=GrantResult({"active": True}))
    policy = AsyncMock(return_value=("allow", None, None))
    owner = MagicMock(return_value="allow")
    load = MagicMock(return_value=(None, None))
    monkeypatch.setattr(dispatch, "_prepare_grant_dispatch", prepare)
    monkeypatch.setattr(dispatch, "_evaluate_snapshot_grant", grant)
    monkeypatch.setattr(dispatch, "_shared_tool_ceiling", owner)
    monkeypatch.setattr(dispatch, "_load_sensitive_data_policy", load)
    monkeypatch.setattr(check, "get_async_db_session", MagicMock())
    monkeypatch.setattr(check, "evaluate_policy_async", policy)
    return SimpleNamespace(
        gateway=gateway,
        caller=caller,
        entry=entry,
        snapshot=snapshot,
        prepare=prepare,
        grant=grant,
        policy=policy,
        owner=owner,
        load=load,
    )


@pytest.mark.asyncio
async def test_exact_arguments_and_revision(case: SimpleNamespace) -> None:
    arguments = {"version": 1, "justification": "reviewed operation"}
    revision = await check.preflight(case.gateway, case.caller, case.entry, arguments)
    assert revision == check.identity_revision(case.snapshot)
    assert "private" not in revision
    for change in (
        {"registry_revision": "next"},
        {"grant_revision": "next"},
        {"connection_version": 2},
        {"identity": {"connection_id": str(uuid4())}},
        {
            "client_config": {
                **case.snapshot.client_config,
                "auth_config": {"token": "changed"},
            }
        },
    ):
        assert revision != check.identity_revision(replace(case.snapshot, **change))
    assert case.prepare.await_args.kwargs["check_justification"] is False
    case.grant.assert_awaited_once_with(case.snapshot, force=True)
    inputs = case.policy.await_args.kwargs
    assert inputs["record"] is False and inputs["record_denials"] is False
    assert inputs["tool_args"] == {"version": 1}
    assert inputs["extra_bindings"] == {"grant": {"active": True}}
    assert inputs["subject_context"]["upstream_identity"] == case.snapshot.identity
    assert inputs["subject_context"]["managed_agent_id"] == case.caller.managed_agent_id
    assert arguments["justification"] == "reviewed operation"
    case.gateway.call_tool.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "halt",
        "scope",
        "runtime",
        "grant",
        "justification",
        "collision",
        "route",
        "policy",
        "approval",
        "owner",
        "set",
        "sensitive",
        "outage",
    ],
)
async def test_denial_before_review(
    case: SimpleNamespace, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    match reason:
        case "halt":
            case.gateway._halt_dispatch_denial.return_value = "halted"
        case "scope":
            case.caller.api_key_scopes = ("mcp:read",)
        case "runtime":
            case.gateway._restricted_runtime_denial.return_value = "revoked"
        case "grant":
            case.grant.return_value = GrantResult({}, "expired")
        case "justification":
            case.prepare.side_effect = dispatch._JustificationError("required")
        case "collision":
            case.caller.mcp_proxied_tools["update"].input_schema["properties"][
                "justification"
            ] = {}
        case "route":
            case.prepare.return_value = (
                replace(case.snapshot, upstream_name="other"),
                None,
            )
        case "policy":
            case.policy.return_value = ("deny", None, "private rule")
        case "approval":
            case.policy.return_value = ("require_approval", uuid4(), "workflow")
        case "owner":
            case.owner.return_value = "require_approval"
        case "set":
            member = (UUID(case.entry.server_id), case.entry.upstream)
            case.caller.tool_surface = ToolSurface(
                True, False, frozenset({member}), rules={member: "require_approval"}
            )
        case "sensitive":
            case.load.return_value = (object(), None)
            scan = MagicMock(return_value=SimpleNamespace(action="redact"))
            monkeypatch.setattr(dispatch, "_evaluate_sensitive_tool_target", scan)
        case "outage":
            case.policy.side_effect = OSError("private")
    with pytest.raises(PermissionError) as denied:
        await check.preflight(case.gateway, case.caller, case.entry, {"version": 1})
    assert not str(denied.value)
    if reason == "justification":
        assert case.prepare.await_args.kwargs["check_justification"] is True
    if reason == "sensitive":
        assert scan.call_args.kwargs["record"] is False
    case.gateway.call_tool.assert_not_called()


@pytest.mark.asyncio
async def test_private_recipient_in_code_review(
    case: SimpleNamespace, owner: models.User
) -> None:
    """Preflight inspects the actual recipient and freezes only the handle."""
    from preloop.services.mcp_code_changes import FrozenCall
    from preloop.services.policy.schema import SensitiveDataConfig
    from preloop.services.sensitive_data import placeholders
    from preloop.services.sensitive_data.detectors import DetectorConfig

    caller, entry = case.caller, case.entry
    caller.runtime_session_id = str(uuid4())
    caller.account_id = str(owner.account_id)
    case.prepare.return_value = (
        replace(case.snapshot, account_id=caller.account_id),
        case.prepare.return_value[1],
    )
    caller.user_id = str(owner.id)
    for schema in (
        entry.tool.parameters,
        caller.mcp_proxied_tools["update"].input_schema,
    ):
        schema["properties"]["email"] = {"type": "string"}
    config = SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "redact",
                    "on": ["tool.result", "tool.args"],
                    "types": ["email"],
                    "action": "redact",
                    "redact_upstream": True,
                    "restore_to": [
                        {"server": "demo", "tool": "update", "arguments": ["email"]}
                    ],
                }
            ]
        }
    )
    case.load.return_value = (config, DetectorConfig())
    address = "jane@example.com"
    token = placeholders.rewrite_result(
        address,
        caller=caller,
        config=config,
        rules=config.rules,
        detectors=DetectorConfig(),
        tool="lookup",
        server="demo",
    )
    args = {"email": token, "version": 1}
    destinations: list[str] = []
    revision = await check.preflight(
        case.gateway, caller, entry, args, destinations=destinations
    )
    assert case.policy.await_args.kwargs["condition_arguments"]["email"] == address
    assert case.policy.await_args.kwargs["tool_args"] == args
    frozen = FrozenCall.from_entry(
        replace(entry, identity_revision=revision, restorations=tuple(destinations)),
        args,
    )
    assert frozen.preview()["restore_before_sending"] == [
        "email to demo / update / email"
    ]
    assert address not in frozen.model_dump_json()
