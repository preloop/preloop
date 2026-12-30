"""Private result handles, including the final transport and replay boundaries."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import quote
from uuid import uuid4

import pytest
from pydantic import ValidationError

from preloop.models import models
from preloop.models.crud import crud_api_key
from preloop.models.db.session import get_session_factory
from preloop.models.schemas.rest_api import RestBody, RestOperation
from preloop.services import dynamic_fastmcp as gateway
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_client_pool import MCPClient
from preloop.services.policy.schema import SensitiveDataConfig
from preloop.services.policy_evaluator import _evaluate_rule_condition
from preloop.services.rest_api.client import RestApiClient
from preloop.services.sensitive_data import placeholders as handles
from preloop.services.sensitive_data.detectors import DetectorConfig
from preloop.services.sensitive_data.tool_policy import evaluate_tool_target
from tests.services.approval_replay_fixtures import approved_mcp_replay
from tests.services.test_consent_gated_tool_call_flow import owner
from tests.services.test_sensitive_data_live_redaction_flow import source

__all__ = ["owner", "source"]

ADDRESS = "jane+test@example.com"
SCHEMA = {
    "properties": {
        "email": {"type": "string"},
        "phone": {"type": "string"},
        "body": {
            "type": "object",
            "properties": {
                "recipients": {
                    "type": "array",
                    "items": {
                        "properties": {
                            "to": {"type": "string", "format": "email"},
                            "note": {"type": "string", "format": "email"},
                        }
                    },
                },
            },
        },
    }
}


def policy(**changes: Any) -> SensitiveDataConfig:
    """Create one rule with exact paths on one tool."""
    return SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "hide",
                    "action": "redact",
                    "on": ["tool.result"],
                    "types": ["email", "phone"],
                    "redact_upstream": True,
                    "restore_to": [
                        {
                            "server": "mail",
                            "tool": "send",
                            "arguments": [
                                "email",
                                "phone",
                                "body.recipients[].to",
                                "body.recipients[].note",
                            ],
                        }
                    ],
                    **changes,
                }
            ]
        }
    )


@pytest.fixture
def caller(owner: models.User) -> UserContext:
    """Use a committed credential visible on every connection."""
    with get_session_factory()() as db:
        key, _ = crud_api_key.issue(
            db,
            obj_in={
                "account_id": owner.account_id,
                "user_id": owner.id,
                "name": "fixture",
            },
        )
        return UserContext(
            str(owner.id),
            str(owner.account_id),
            "member",
            managed_agent_id=str(uuid4()),
            api_key_id=str(key.id),
            runtime_session_id=str(uuid4()),
        )


def issue(
    caller: UserContext, value: str = ADDRESS, config: SensitiveDataConfig | None = None
) -> str:
    """Issue only through a synthetic result."""
    config = config or policy()
    result = handles.rewrite_result(
        value,
        config=config,
        rules=config.rules,
        detectors=DetectorConfig(),
        caller=caller,
        tool="lookup",
        server="records",
    )
    assert isinstance(result, str)
    return result


def resolve(
    caller: UserContext, args: dict[str, Any], **options: Any
) -> tuple[dict[str, Any], handles.Restoration | None]:
    return handles.resolve(
        args,
        caller=caller,
        **{
            "config": policy(),
            "schema": SCHEMA,
            "server": "mail",
            "tool": "send",
            **options,
        },
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"action": "notify"},
        {"redact_upstream": False},
        {"types": ["credit_card"]},
        {"on": ["tool.args"]},
        {"on_detector_timeout": "allow"},
        {"restore_to": [{"server": "mail", "tool": "*", "arguments": ["email"]}]},
        {"restore_to": [{"server": "mail", "tool": "send", "arguments": ["a.*"]}]},
    ],
)
def test_bad_policy_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        policy(**changes)


@pytest.mark.parametrize(
    "attribute",
    [
        "account_id",
        "user_id",
        "managed_agent_id",
        "runtime_session_id",
        "api_key_id",
        "runtime_principal_id",
        "flow_execution_id",
    ],
)
def test_no_scope_inheritance(caller: UserContext, attribute: str) -> None:
    token = issue(caller)
    other = copy(caller)
    setattr(other, attribute, str(uuid4()))
    assert token != issue(other)
    with pytest.raises(handles.PlaceholderError, match="expired"):
        resolve(other, {"email": token})


def test_no_session_reference_only_and_retention(
    caller: UserContext,
) -> None:
    config = policy()
    config = SensitiveDataConfig.model_validate(
        {
            **config.model_dump(),
            "reference_only": [{"id": "ref", "scope": {"tools": ["lookup"]}}],
        }
    )
    assert issue(caller, config=config) == "[REDACTED:email]"
    token = issue(caller)
    from preloop.models.crud import placeholders as store

    with get_session_factory()() as db:
        scope = handles.scope_for(caller, db)
        assert scope
        row = store.read(db, scope, {token}, now=handles.time())[token]
        assert ADDRESS not in row.ciphertext
        assert ADDRESS not in str(row.to_dict())
    caller.runtime_session_id = None
    assert issue(caller).startswith("[email_")
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"note": token})
    caller.api_key_id = None
    assert issue(caller) == "[REDACTED:email]"
    with get_session_factory()() as db:
        assert (
            store.purge(db, now=handles.time() + 3601, account_id=caller.account_id)
            == 2
        )


@pytest.mark.parametrize("seconds", [0, -1, 86401, 1.5, True])
def test_invalid_lifetime(seconds: object) -> None:
    with pytest.raises(ValidationError):
        SensitiveDataConfig.model_validate({"placeholder_ttl_seconds": seconds})


def test_lifetime_and_caps(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.models.crud import placeholders as store

    monkeypatch.setattr(store, "SCOPE_CAP", 1)
    monkeypatch.setattr(store, "ACCOUNT_CAP", 2)
    config = policy()
    assert config.placeholder_ttl_seconds == 3600
    config.placeholder_ttl_seconds = 600
    now = handles.time()
    token = issue(caller, config=config)
    monkeypatch.setattr(handles, "time", lambda: now + 500)
    assert issue(caller, config=config) == token
    assert issue(caller, "second@example.com") == "[REDACTED:email]"
    other = copy(caller)
    other.runtime_session_id = str(uuid4())
    assert issue(other).startswith("[email_")
    other.runtime_session_id = str(uuid4())
    assert issue(other) == "[REDACTED:email]"
    monkeypatch.setattr(handles, "time", lambda: now + 601)
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"email": token}, config=config)
    assert issue(caller, config=config) != token


def test_revalidate_live_routes(caller: UserContext) -> None:
    token = issue(caller)
    args = {"email": token}
    config = policy(description="updated")
    config.rules.extend(policy(id="other", scope={"tools": ["unrelated"]}).rules)
    assert resolve(caller, args, config=config)[0]["email"] == ADDRESS
    changed = policy(
        restore_to=[{"server": "mail", "tool": "other", "arguments": ["email"]}]
    )
    for name in ("send", "other"):
        with pytest.raises(handles.PlaceholderError):
            resolve(caller, args, config=changed, tool=name)


def test_stable_and_confined_to_scalar(caller: UserContext) -> None:
    encoded = quote(quote(ADDRESS, safe=""), safe="")
    with ThreadPoolExecutor(max_workers=4) as pool:
        tokens = list(
            pool.map(lambda value: issue(caller, value), [ADDRESS, encoded] * 8)
        )
    assert len(set(tokens)) == 1
    token = tokens[0]
    assert resolve(caller, {"email": quote(token)})[0]["email"] == ADDRESS
    phone = issue(caller, "+14155550123")
    assert resolve(caller, {"phone": phone})[0]["phone"] == "+14155550123"
    for value in (phone, token + token, "cc " + token, "[email_1]", "[email_missing"):
        with pytest.raises(handles.PlaceholderError):
            resolve(caller, {"email": value})
    opts: dict[str, Any]
    for opts in (
        {"server": "elsewhere"},
        {"tool": "other"},
        {"config": None},
        {"schema": {}},
        {"rest": True},
    ):
        with pytest.raises(handles.PlaceholderError):
            resolve(caller, {"email": token}, **opts)
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"body.recipients[].to": token})
    assert resolve(caller, {"message": "Send " + token}) == (
        {"message": "Send " + token},
        None,
    )


def test_rules_see_value_but_approval_keeps_handle(caller: UserContext) -> None:
    args = {"email": issue(caller)}
    checked, binding = resolve(caller, args)
    assert binding
    assert _evaluate_rule_condition(
        expression=f"args.email == '{ADDRESS}'",
        condition_type="simple",
        tool_args=args,
        context={"_condition_arguments": checked},
    )
    scan = evaluate_tool_target(
        config=policy(),
        target="tool.args",
        tool_name="send",
        server_name="mail",
        managed_agent_id=caller.managed_agent_id,
        payload=checked,
        detector_config=None,
        presence_types=binding.types,
        record=False,
    )
    assert scan.bindings()["pii"]["types_found"] == ["email"]
    review = binding.review(
        {"held_spans": {}, "approver_view": "original_until_decided"}
    )
    assert review["approver_view"] == "redacted"
    assert "email to mail / send / email" in review["explanation"]
    assert ADDRESS not in json.dumps([review, args, scan.detector_summary()])


@pytest.mark.asyncio
async def test_rest_body_dispatch_and_late_expiry(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = issue(caller)
    args = {"body": {"recipients": [{"to": token, "note": token}] * 2}}
    _, binding = resolve(caller, args, rest=True)
    assert binding
    client = RestApiClient("https://example.com", transport="rest-api")
    operation = RestOperation(
        method="POST",
        name="send",
        path="/send",
        description=None,
        body=RestBody.model_validate({"schema": SCHEMA["properties"]["body"]}),
    )
    monkeypatch.setattr(client, "_operation", AsyncMock(return_value=operation))
    send = AsyncMock(return_value=[])
    monkeypatch.setattr(client, "_send", send)
    monkeypatch.setattr(
        gateway, "_load_sensitive_data_policy", lambda _: (policy(), None)
    )
    snapshot = gateway.GrantDispatchSnapshot(
        caller.account_id,
        "send",
        "mail",
        "send",
        {"transport": "rest-api", "server_id": str(uuid4())},
        restoration=binding,
        restore_schema=SCHEMA,
    )
    mcp = gateway.DynamicFastMCP(name="test")

    async def dispatch() -> Any:
        return await mcp._call_upstream_with_approval(
            client, snapshot, caller, args, ctx=None, correlation_id=None
        )

    await dispatch()
    assert send.await_args
    request = send.await_args.args[1]
    assert (
        json.loads(request.content)["recipients"]
        == [{"to": ADDRESS, "note": token}] * 2
    )
    assert ADDRESS not in json.dumps(args)
    now = handles.time()
    monkeypatch.setattr(handles, "time", lambda: now + 3601)
    assert (await dispatch()).is_error
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_replay_requires_original_destination(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.models.crud import approval_request

    args = {"email": issue(caller)}
    _, binding = resolve(caller, args)
    assert binding
    mcp = gateway.DynamicFastMCP(name="test")
    mcp.set_user_context_provider(lambda: caller)
    server_id = uuid4()
    snapshot = gateway.GrantDispatchSnapshot(
        caller.account_id,
        "send",
        "mail",
        "send",
        {"server_id": str(server_id)},
        restoration=binding,
        restore_schema=SCHEMA,
    )
    monkeypatch.setattr(
        gateway, "_load_sensitive_data_policy", lambda _: (policy(), None)
    )
    monkeypatch.setattr(gateway, "_shared_tool_ceiling", lambda *a, **k: "allow")
    internal = "account_" + caller.account_id.replace("-", "_") + "_send"
    grant = gateway._grant_dispatch_var.set(snapshot)
    route = gateway._approved_mcp_route.set(None)
    identity = gateway._approved_identity.set(None)
    try:
        with approved_mcp_replay(
            monkeypatch,
            mcp,
            account_id=caller.account_id,
            tool_name="send",
            server_id=server_id,
        ):
            lookup = approval_request.get_approval_request_async
            assert isinstance(lookup, AsyncMock)
            request = lookup.return_value
            request.rule_context = binding.review(None)
            assert (
                await mcp._approval_replay_denial(caller.account_id, internal, args)
                is None
            )
            request.rule_context = {}
            denial = await mcp._approval_replay_denial(
                caller.account_id, internal, args
            )
            assert denial and "not reviewed" in denial
    finally:
        gateway._grant_dispatch_var.reset(grant)
        gateway._approved_mcp_route.reset(route)
        gateway._approved_identity.reset(identity)


def test_an_independent_live_argument_rule_still_hides_the_address(
    caller: UserContext,
) -> None:
    """A destination cannot override another rule's irreversible redaction."""
    config = policy()
    block = config.model_dump()
    block["rules"].append(
        {
            "id": "no-egress",
            "on": ["tool.args"],
            "action": "redact",
            "types": ["email"],
            "redact_upstream": True,
        }
    )
    config = SensitiveDataConfig.model_validate(block)
    token = handles.rewrite_result(
        ADDRESS,
        caller=caller,
        config=config,
        rules=config.rules[:1],
        detectors=DetectorConfig(),
        tool="lookup",
        server="records",
    )
    assert token.startswith("[email_")
    with pytest.raises(handles.PlaceholderError, match="destination"):
        resolve(caller, {"email": token}, config=config)


def test_errors_never_issue_handles(caller: UserContext) -> None:
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    config = policy()
    error = ToolResult(
        content=[TextContent(type="text", text=ADDRESS)],
        structured_content={"error": ADDRESS},
        is_error=True,
    )
    result = handles.rewrite_result(
        error,
        caller=caller,
        config=config,
        rules=config.rules,
        detectors=DetectorConfig(),
        tool="lookup",
        server="records",
    )
    assert result.is_error
    assert result.structured_content == {"error": "[REDACTED:email]"}
    assert result.content[0].text == "[REDACTED:email]"


def test_literal_templates_are_not_handles(caller: UserContext) -> None:
    """Reserve issued handles even after policy removal, leaving templates alone."""
    args = {"note": "Hello [email_address] and [phone_number]"}
    assert resolve(caller, args, config=None) == (args, None)
    assert resolve(caller, args) == (args, None)
    with pytest.raises(handles.PlaceholderError, match="expired"):
        resolve(caller, {"note": issue(caller)}, config=None)


@pytest.mark.parametrize(
    "item",
    [
        {"type": ["null", "string"], "format": "email"},
        {"anyOf": [{"type": "string", "format": "email"}, {"type": "null"}]},
        {"oneOf": [{"type": "null"}, {"type": "string", "format": "email"}]},
    ],
)
def test_nullable_recipient(caller: UserContext, item: dict[str, Any]) -> None:
    """A nullable string in a list retains its format."""
    schema = {
        "properties": {
            "body": {
                "properties": {"recipients": {"items": {"properties": {"to": item}}}}
            }
        }
    }
    args = {"body": {"recipients": [{"to": issue(caller)}]}}
    assert (
        resolve(caller, args, schema=schema)[0]["body"]["recipients"][0]["to"]
        == ADDRESS
    )


@pytest.mark.parametrize(
    "other",
    [
        {"type": "string", "format": "phone"},
        {"type": "number"},
        {"type": "null", "x-mcp-header": "X-Recipient"},
    ],
)
def test_ambiguous_schema_fails_closed(
    caller: UserContext, other: dict[str, Any]
) -> None:
    """Unions must not bypass the destination checks."""
    schema = {"properties": {"email": {"anyOf": [{"type": "string"}, other]}}}
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"email": issue(caller)}, schema=schema)


def test_rest_scalar_array_requires_item_format(caller: UserContext) -> None:
    """The REST body container is distinct from a message body."""
    config = policy(
        restore_to=[{"server": "mail", "tool": "send", "arguments": ["body[]"]}]
    )
    args = {"body": [issue(caller, config=config)]}
    schema: dict[str, Any] = {
        "properties": {
            "body": {"type": "array", "items": {"type": "string", "format": "email"}}
        }
    }
    assert resolve(caller, args, config=config, schema=schema, rest=True)[0] == {
        "body": [ADDRESS]
    }
    assert resolve(caller, args, config=config, schema=schema) == (args, None)
    del schema["properties"]["body"]["items"]["format"]
    assert resolve(caller, args, config=config, schema=schema, rest=True) == (
        args,
        None,
    )


def test_independent_results_keep_both_grants(caller: UserContext) -> None:
    """The same value retains each separately issued grant until first expiry."""
    data = policy().model_dump()
    data["rules"].append(
        {
            **data["rules"][0],
            "id": "second",
            "restore_to": [{"server": "mail", "tool": "draft", "arguments": ["email"]}],
        }
    )
    config = SensitiveDataConfig.model_validate(data)

    def lookup(index: int) -> str:
        result = handles.rewrite_result(
            ADDRESS,
            caller=caller,
            config=config,
            rules=[config.rules[index]],
            detectors=DetectorConfig(),
            tool="lookup",
            server="records",
        )
        assert isinstance(result, str)
        return result

    token = lookup(0)
    args = {"email": token}
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, args, tool="draft", config=config)
    assert lookup(1) == token
    for tool in ("send", "draft"):
        assert resolve(caller, args, config=config, tool=tool)[0]["email"] == ADDRESS
    assert issue(caller, config=config) == "[REDACTED:email]"


@pytest.mark.parametrize("union", ["anyOf", "oneOf"])
def test_nullable_note_keeps_multiple_handles(caller: UserContext, union: str) -> None:
    """Every handle in prose is checked, but none are restored."""
    schema = {
        "properties": {
            "note": {union: [{"type": "string"}, {"type": "null"}]},
            "other": {"oneOf": [{"type": "string"}, {"type": "number"}]},
        }
    }
    token = issue(caller)
    for text in (f"{token} and {token}", "[email_address] and [phone_number]"):
        args = {"note": text, "other": "plain"}
        assert resolve(caller, args, schema=schema) == (args, None)
    with pytest.raises(handles.PlaceholderError, match="expired"):
        resolve(caller, {"note": token + " [email_" + "0" * 32 + "]"}, schema=schema)


@pytest.mark.parametrize("array", [False, True])
@pytest.mark.asyncio
async def test_only_approved_request_outlives_first_expiry(
    caller: UserContext,
    monkeypatch: pytest.MonkeyPatch,
    approval_db_engine: Any,
    array: bool,
    source: tuple[list[dict[str, Any]], str],
) -> None:
    """An hour-old pending call can send once approved, within its own window."""

    from preloop.models.crud import crud_approval_request, crud_approval_workflow
    from preloop.models.crud import placeholders as store
    from preloop.models.db.session import get_async_db_session
    from preloop.services import dynamic_fastmcp_http
    from preloop.services.approval_service import ApprovalService

    now = handles.time()
    calls, url = source
    client = MCPClient(url)
    await client.connect()
    tool, path = ("send-email", "to[]") if array else ("send", "email")
    schema = next(
        item.input_schema for item in await client.list_tools() if item.name == tool
    )
    config = policy(restore_to=[{"server": "mail", "tool": tool, "arguments": [path]}])
    token = issue(caller, config=config)
    args: dict[str, Any]
    if array:
        for name in ("to", "cc", "bcc", "replyTo"):
            assert schema["properties"][name]["items"] == {
                "type": "string",
                "minLength": 1,
            }
        args = {"to": [token], "cc": [], "bcc": [], "replyTo": [], "subject": "Review"}
    else:
        args = {"email": token, "body": "Review"}
    _, binding = resolve(caller, args, tool=tool, config=config, schema=schema)
    assert binding
    with get_session_factory()() as db:
        workflow = crud_approval_workflow.create(
            db,
            account_id=caller.account_id,
            obj_in={
                "name": "Review",
                "approval_type": "manual",
            },
        )
        monkeypatch.setattr(
            dynamic_fastmcp_http, "get_current_user_context", lambda: caller
        )
        async with get_async_db_session() as session:
            service = ApprovalService(session, "https://example.com")
            monkeypatch.setattr(service, "_broadcast_approval_update", AsyncMock())
            request = await service.create_approval_request(
                account_id=caller.account_id,
                tool_name=tool,
                tool_args=args,
                tool_configuration_id=None,
                approval_workflow_id=workflow.id,
                rule_context=binding.review(None),
                timeout_seconds=7200,
            )
            assert request.tool_args == args
            assert ADDRESS not in json.dumps(request.rule_context)
        monkeypatch.setattr(handles, "time", lambda: now + 3700)
        assert not store.purge(db, now=handles.time(), account_id=caller.account_id)
        with pytest.raises(handles.PlaceholderError):
            resolve(caller, args, tool=tool, config=config, schema=schema)
        with pytest.raises(handles.PlaceholderError):
            resolve(
                caller,
                args,
                tool=tool,
                config=config,
                schema=schema,
                approval=str(request.id),
            )
        assert issue(caller, config=config) != token
        crud_approval_request.update(db, db_obj=request, obj_in={"status": "approved"})
        approval = gateway._approved_id_var.set(str(request.id))
        try:
            snapshot = gateway.GrantDispatchSnapshot(
                caller.account_id,
                tool,
                "mail",
                tool,
                {"server_id": str(uuid4())},
                restoration=binding,
                restore_schema=schema,
            )
            monkeypatch.setattr(
                gateway, "_load_sensitive_data_policy", lambda _: (config, None)
            )
            mcp = gateway.DynamicFastMCP(name="test")
            await mcp._call_upstream_with_approval(
                client, snapshot, caller, args, ctx=None, correlation_id=None
            )
            assert calls == [
                args | ({"to": [ADDRESS]} if array else {"email": ADDRESS})
            ]
            monkeypatch.setattr(handles, "time", lambda: now + 7201)
            assert (
                await mcp._call_upstream_with_approval(
                    client, snapshot, caller, args, ctx=None, correlation_id=None
                )
            ).is_error
            assert len(calls) == 1
        finally:
            gateway._approved_id_var.reset(approval)


@pytest.mark.asyncio
async def test_code_mode_review_reserves_handle(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the live reviewed continuation can use an expired handle."""
    from preloop.services import dynamic_fastmcp_http
    from preloop.services import mcp_code_trace as traces
    from preloop.services.mcp_code_changes import FrozenCall

    monkeypatch.setattr(
        dynamic_fastmcp_http, "get_current_user_context", lambda: caller
    )
    config = policy()
    config.placeholder_ttl_seconds = 5
    args = {"email": issue(caller, config=config), "version": 1}
    _, binding = resolve(caller, args, config=config)
    assert binding
    trace = await traces.begin(caller, "source", {}, str(uuid4()), mode="plan")
    call = FrozenCall(
        id="send",
        name="send",
        server="mail",
        server_id=str(uuid4()),
        upstream="send",
        arguments=args,
        version_field="version",
        schema_digest="schema",
        restorations=binding.destinations,
    )
    digest = await trace.propose([call])
    from uuid import UUID

    human = UserContext(caller.user_id, caller.account_id, "console")
    assert await traces.decide(human, UUID(trace.execution_id), digest, True)
    now = handles.time()
    monkeypatch.setattr(handles, "time", lambda: now + 10)
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, args, config=config)
    assert (
        resolve(caller, args, config=config, approval="code:" + digest)[0]["email"]
        == ADDRESS
    )
    monkeypatch.setattr(handles, "time", lambda: now + 61)
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, args, config=config, approval="code:" + digest)


def test_batching_and_credential_removal(caller: UserContext) -> None:
    """Issue and resolve two thousand distinct emails with bounded queries."""
    from sqlalchemy import event

    from preloop.models.crud import placeholders as store
    from preloop.models.db.session import get_engine

    caller.runtime_session_id = None
    caller.managed_agent_id = None
    calls: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        calls.append(statement.split()[0])

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", count)
    try:
        text = "\n".join(f"user{i:04}@example.com".ljust(511) for i in range(2000))
        result = issue(caller, text)
        tokens = result.split()
        assert len(set(tokens)) == 2000
        assert all(t.startswith("[email_") for t in tokens)
        assert len(calls) <= 8
        calls.clear()
        assert issue(caller, text) == result
        assert len(calls) <= 5
        calls.clear()
        args = {"body": {"recipients": [{"to": token} for token in tokens]}}
        restored, _ = resolve(caller, args)
        assert [r["to"] for r in restored["body"]["recipients"]] == text.split()
        assert len(calls) <= 3
    finally:
        event.remove(engine, "before_cursor_execute", count)

    with get_session_factory()() as db:
        scope = handles.scope_for(caller, db)
        assert scope
        crud_api_key.deactivate(db, key_id=caller.api_key_id)
        assert not store.read(db, scope, set(tokens), now=handles.time())
    assert issue(caller) == "[REDACTED:email]"
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"email": tokens[0]})


def test_unavailable_store_and_old_worker_handle(
    caller: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old worker's local handle is never forwarded as an address."""
    from sqlalchemy.exc import OperationalError

    from preloop.models.crud import placeholders as store

    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"email": "[email_" + "a" * 32 + "]"})

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("lookup", {}, RuntimeError())

    token = issue(caller)
    monkeypatch.setattr(store, "credential", unavailable)
    assert issue(caller) == "[REDACTED:email]"
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"email": token})


def test_explicit_recipient_names(caller: UserContext) -> None:
    """Match complete words, preserving the literal behavior of ungranted names."""
    names = [
        "to",
        "cc",
        "bcc",
        "replyTo",
        "reply_to",
        "recipient",
        "recipients",
        "contactEmail",
        "primaryEmail",
        "primary_user_email",
        "speaker_email",
        "participant_emails",
        "email_ccs",
        "email_bccs",
        "userEMAIL",
    ]
    phones = ["contactPhone", "primary_phones", "sms"]
    prose = ["emailBody", "email_subject", "phoneNotes", "voicemail", "smartphone"]
    config = policy(
        restore_to=[
            {"server": "mail", "tool": "send", "arguments": names + phones + prose}
        ]
    )
    schema = {"properties": {key: {"type": "string"} for key in names + phones + prose}}
    schema["properties"]["sms"]["format"] = "tel"
    token = issue(caller, config=config)
    number = "+14155550123"
    phone = issue(caller, number, config=config)
    args = dict.fromkeys(names + prose, token) | dict.fromkeys(phones, phone)
    assert resolve(caller, args, config=config, schema=schema)[0] == (
        dict.fromkeys(names, ADDRESS)
        | dict.fromkeys(phones, number)
        | dict.fromkeys(prose, token)
    )
    for value in (phone, "prefix " + token, token + token):
        with pytest.raises(handles.PlaceholderError):
            resolve(caller, {"to": value}, config=config, schema=schema)
    schema["properties"]["to"]["format"] = "phone"
    assert (
        resolve(caller, {"to": phone}, config=config, schema=schema)[0]["to"] == number
    )
    with pytest.raises(handles.PlaceholderError):
        resolve(caller, {"to": token}, config=config, schema=schema)
    schema["properties"]["cc"]["format"] = "tel"
    with pytest.raises(handles.PlaceholderError, match="format"):
        resolve(caller, {"cc": phone}, config=config, schema=schema)
    del schema["properties"]["cc"]["format"]
    ungranted = {"cc": issue(caller)}
    assert resolve(caller, ungranted, schema=schema) == (ungranted, None)


def test_draft_recipients(caller: UserContext) -> None:
    """Nullable and untyped declared recipients still require exact list steps."""
    config = policy(
        restore_to=[
            {
                "server": "mail",
                "tool": "send",
                "arguments": ["cc[]", "bcc[]", "replyTo", "to[]"],
            }
        ]
    )
    schema = {
        "properties": {
            "cc": {
                "anyOf": [
                    {"type": "array", "items": {"type": "string"}},
                    {"type": "null"},
                ]
            },
            "bcc": {"type": ["null", "array"], "items": {}},
            "replyTo": {},
            "to": {},
        }
    }
    token = issue(caller, config=config)
    args = {"cc": [token, "literal"], "bcc": [token], "replyTo": token, "to": [token]}
    assert resolve(caller, args, config=config, schema=schema)[0] == {
        "cc": [ADDRESS, "literal"],
        "bcc": [ADDRESS],
        "replyTo": ADDRESS,
        "to": [ADDRESS],
    }


@pytest.mark.parametrize(
    ("path", "args", "spec"),
    [
        ("to", "X", {"type": "integer"}),
        ("to", "X", {"minimum": 1}),
        ("to", "X", {"type": ["string", "number"]}),
        ("to", "X", {"type": "string", "enum": ["start", "end"]}),
        ("to[]", ["X"], {"properties": {}, "additionalProperties": True}),
        ("to", "X", {"type": "string", "format": "date-time"}),
        ("to", "X", {"type": "object"}),
        ("to", "X", {"anyOf": [{"type": "string"}, {"type": "number"}]}),
        ("to", "X", {"type": "string", "x-mcp-header": "To"}),
        (
            "to[]",
            ["X"],
            {"type": "array", "x-mcp-header": "To", "items": {"type": "string"}},
        ),
        ("to[]", ["X"], {"type": "array", "items": {"type": "number"}}),
        ("to[]", ["X"], {"type": "string"}),
        ("dateRange.to", {"to": "X"}, {"properties": {"to": {"type": "string"}}}),
        ("primaryEmail", "X", {"type": "string", "format": "phone"}),
        ("cc", "X", None),
        (
            "tools[].arguments.to",
            [{"arguments": {"to": "X"}}],
            {
                "type": "array",
                "items": {
                    "properties": {
                        "tool_slug": {"type": "string"},
                        "arguments": {"type": "object"},
                    }
                },
            },
        ),
    ],
)
def test_unusable_recipient_refused(
    caller: UserContext, path: str, args: Any, spec: Any
) -> None:
    """An unusable grant cannot pass a handle through to the provider."""
    config = policy(
        restore_to=[{"server": "mail", "tool": "send", "arguments": [path]}]
    )
    field = path.split(".")[0].removesuffix("[]")
    schema = {"properties": {field: spec} if spec is not None else {}}
    payload = json.loads(
        json.dumps({field: args}).replace("X", issue(caller, config=config))
    )
    with pytest.raises(handles.PlaceholderError, match="recipient|destination"):
        resolve(caller, payload, config=config, schema=schema)


def test_mail_from_is_not_a_range(caller: UserContext) -> None:
    """A sender may be declared alongside a recipient."""
    config = policy(
        restore_to=[{"server": "mail", "tool": "send", "arguments": ["to[]"]}]
    )
    schema = {
        "properties": {
            "from": {"type": "string"},
            "to": {"type": "array", "items": {"type": "string"}},
        }
    }
    token = issue(caller, config=config)
    restored, _ = resolve(
        caller, {"to": [token, "plain@example.com"]}, config=config, schema=schema
    )
    assert restored == {"to": [ADDRESS, "plain@example.com"]}


@pytest.mark.parametrize("grant", ["to", "to[]"])
def test_recipient_shape_mismatch(caller: UserContext, grant: str) -> None:
    """A missing array step must not send a handle as an address."""
    config = policy(
        restore_to=[{"server": "mail", "tool": "send", "arguments": [grant]}]
    )
    token = issue(caller, config=config)
    with pytest.raises(handles.PlaceholderError, match="destination"):
        resolve(
            caller,
            {"to": [token] if grant == "to" else token},
            config=config,
            schema={"properties": {"to": {}}},
        )


def test_warn_for_executor_and_unsupported_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool suggestions respect prefixes, blocked routes and the rule's types."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from preloop.services.sensitive_data import restore_warnings as diagnostics

    server = SimpleNamespace(
        id=uuid4(), name="mail", tool_prefix="out", transport="http"
    )
    schema = {
        "properties": {
            "tools": {
                "type": "array",
                "items": {
                    "properties": {
                        "tool_slug": {"type": "string"},
                        "arguments": {"type": "object", "additionalProperties": True},
                    }
                },
            },
            "to": {"type": "integer"},
            "headerEmail": {"type": "string", "x-mcp-header": "To"},
            "userPhone": {"type": "string"},
            "emailBody": {"type": "string", "format": "email"},
            "participant_emails": {"type": "array", "items": {"type": "string"}},
        }
    }
    tool = SimpleNamespace(mcp_server_id=server.id, name="run", input_schema=schema)
    monkeypatch.setattr(
        diagnostics.crud_mcp_server,
        "get_active_visible_by_account",
        Mock(return_value=[server]),
    )
    monkeypatch.setattr(
        diagnostics.crud_mcp_tool, "get_definitions", Mock(return_value=[tool])
    )
    config = policy(
        types=["email"],
        restore_to=[
            {
                "server": "mail",
                "tool": "out_run",
                "arguments": [
                    "tools[].arguments.to",
                    "to",
                    "headerEmail",
                    "userPhone",
                    "emailBody",
                    "participant_emails[]",
                ],
            }
        ],
    )
    warnings = diagnostics.restore_warnings(Mock(), str(uuid4()), config)
    reasons = [
        "generic executor",
        "unsupported type",
        "headers",
        "requires phone",
        "free-text",
    ]
    assert len(warnings) == len(reasons)
    for reason, warning in zip(reasons, warnings, strict=True):
        assert reason in warning
        assert warning.endswith("Supported paths: participant_emails[].")
