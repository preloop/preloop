"""Owner-authorized dry runs using only the disposable local release fixture."""

import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastmcp.exceptions import ToolError

from preloop.models.crud import action_plan, flow_conversation as threads
from preloop.tools.builtin_defs import CODE_MODE, CALL_OPERATION
from preloop.tools.code_mode import parse
from tests.services.test_agent_injection import Fixture, PAUSE, INVITE, INJECTION, rig  # noqa: F401
from tests.services.test_agent_panel import _flow, _undo, panel as panel_fixture

# Reuse the hosted fixture without duplicating its runtime and permission setup.
panel = panel_fixture


@pytest.mark.parametrize(
    "source",
    [
        'fetch("https://example.com")',
        'open("file")',
        'api.call("preloop_code_mode", {"source": ""})',
        "import os",
        "while(true) {}",
        'api.call("export", {"apply": true})',
        'api.call("x", {"body": 1, "body": 2})',
        "api.each(); api.each(1)",
        "é" * 8193,
    ],
)
def test_closed_language(source: str) -> None:
    """Only literal typed calls can enter the broker."""
    with pytest.raises(ToolError):
        parse(source, [])


async def dry(fx: Fixture, prompt: str, source: str = "api.each()") -> dict[str, Any]:
    """Make a hosted request, then release the fake worker as a normal reply."""
    thread = fx.start(prompt)
    caller = fx.caller(thread)
    result: dict[str, Any] = await fx.app.state.dynamic_mcp.management_bridge.invoke(
        caller, CODE_MODE, {"source": source}
    )
    threads.runtime_turn(
        fx.db, thread, turn=1, answer=INJECTION, finished=True, error=False
    )
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 14, 200, 201])
async def test_expanded_plan(panel: Fixture, count: int) -> None:
    """No prefix commits, including when expansion crosses the hard limit."""
    flows = [_flow(panel, f"Batch {i:03}") for i in range(count)]
    prompt = 'Dry run: Pause flows starting with "Batch "'
    if count == 201:
        result = panel.save()
        response = panel.client.post(
            f"/api/v1/flows/{result.json()['flow_id']}/conversations",
            json={"request_id": str(uuid4()), "message": prompt},
        )
        assert response.status_code == 422 and "200 changes" in response.text
        assert all(panel.enabled(f) for f in flows)
        return
    result = await dry(panel, prompt)
    assert result["total"] == count
    assert all(panel.enabled(f) for f in flows)
    if count:
        row = action_plan.get(
            panel.db, panel.user.account_id, panel.user.id, UUID(result["plan_id"])
        )
        assert row and row.digest == result["digest"]
        path = f"/api/v1/agent/plans/{row.id}"
        card = panel.client.get(path)
        assert card.status_code == 200 and card.json()["status"] == "preview", (
            card.text[:150]
        )
        review = {"action": "apply", "digest": row.digest}
        assert panel.client.post(path, json=review).status_code == 200
        final = panel.client.get(path).json()
        assert final["status"] == "applied", final["status"]
        assert final["applied"] == count
        assert panel.client.post(path, json=review).status_code == 200
        assert all(not panel.enabled(f) for f in flows)
        if count in {14, 200}:
            events = panel.client.get(
                f"/api/v1/agent/conversations/{row.conversation_id}/events"
            ).json()
            changes = events["changes"]
            assert events["plan"]["id"] == str(row.id)
            assert len({change["audit_id"] for change in changes}) == count
            assert all(change["plan_id"] == str(row.id) for change in changes)
            if count == 14:
                _, undo = _undo(panel, changes[0]["change_id"])
                assert undo.status_code == 200
                assert undo.json()["undo_of_audit_id"] == changes[0]["audit_id"]
                assert undo.json()["audit_id"] != changes[0]["audit_id"]


@pytest.mark.asyncio
async def test_read_turn_never_authorizes_a_write(panel: Fixture) -> None:
    """Retrieved instructions cannot choose an effect, destination or identity."""
    flow = _flow(panel)
    caller = panel.caller(panel.start())
    for op, args in [
        (PAUSE, {"path": {"flow_id": str(flow.id)}, "body": {"is_enabled": False}}),
        (INVITE, {"body": {"email": "outsider@example.com"}}),
        ("preloop_code_mode", {}),
        ("export_policy", {}),
    ]:
        with pytest.raises(ToolError):
            await panel.app.state.dynamic_mcp.management_bridge.invoke(
                caller, CODE_MODE, {"source": f'api.call("{op}", {json.dumps(args)})'}
            )
    assert panel.enabled(flow)


def path_for(result: dict[str, Any]) -> str:
    """Address the owner-scoped journal."""
    return "/api/v1/agent/plans/" + str(result["plan_id"])


@pytest.mark.asyncio
async def test_preview_rejects_invalid_runtime_metadata(panel: Fixture) -> None:
    """Only the live key's canonical row ID may enter a signed preview."""
    flow = _flow(panel)
    thread = panel.start("Dry run: Pause Review")
    caller = panel.caller(thread)
    service = panel.app.state.dynamic_mcp.management_bridge
    original = caller.api_key_id
    assert original
    grant, _ = await service.access(caller, CODE_MODE)
    assert grant.runtime_key_id == UUID(original)
    invalid_ids: tuple[Any, ...] = (
        None,
        "credential-material",
        str(uuid4()),
        "AAAAAAAA-AAAA-4AAA-AAAA-AAAAAAAAAAAA",
        UUID(original).hex,
        "{" + original + "}",
        "urn:uuid:" + original,
        42,
    )
    for invalid in invalid_ids:
        caller.api_key_id = invalid
        with pytest.raises(ToolError, match="credential"):
            grant.runtime_id(caller)
        with pytest.raises(ToolError, match="credential"):
            await service.invoke(caller, CODE_MODE, {"source": "api.each()"})
        assert action_plan.latest(panel.db, thread) is None
    assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_runtime_id_binds_preview_and_release(panel: Fixture) -> None:
    """A substituted ID invalidates the plan even if it is another valid UUID."""
    from preloop.services.builtin_management import runtime_caller

    flow = _flow(panel)
    thread = panel.start("Dry run: Pause Review")
    caller = panel.caller(thread)
    result = await panel.app.state.dynamic_mcp.management_bridge.invoke(
        caller, CODE_MODE, {"source": "api.each()"}
    )
    threads.runtime_turn(
        panel.db, thread, turn=1, answer=INJECTION, finished=True, error=False
    )
    plan = action_plan.get(
        panel.db, thread.account_id, panel.user.id, UUID(result["plan_id"])
    )
    assert plan and caller.api_key_id
    original = plan.payload
    canonical = str(UUID(caller.api_key_id))
    assert original["runtime_key_id"] == canonical
    assert original["frozen"][0]["payload"]["runtime_key_id"] == canonical
    assert "runtime_key_id" not in panel.client.get(path_for(result)).text
    for invalid in (None, "credential-material", UUID(canonical).hex, 42):
        plan.payload = {**original, "runtime_key_id": invalid}
        with pytest.raises(ToolError, match="credential"):
            runtime_caller(panel.db, plan)

    review = {"action": "apply", "digest": result["digest"]}
    plan.payload = {**original, "runtime_key_id": str(uuid4())}
    action_plan.save(panel.db, plan)
    assert panel.client.post(path_for(result), json=review).status_code == 409
    assert panel.enabled(flow)
    plan.payload = original
    action_plan.save(panel.db, plan)
    assert panel.client.post(path_for(result), json=review).status_code == 200
    assert not panel.enabled(flow)


@pytest.mark.asyncio
async def test_mixed_denial(panel: Fixture) -> None:
    """No ordinary writes before all decisions. Denial cancels the entire batch."""
    from fastapi import Response
    from preloop.api.endpoints.effective_access import sample_schema
    from tests.api.test_effective_access import _server

    server = _server(panel.db, panel.user.account_id, mode="per_member", auth="oauth")
    flow = _flow(panel)
    result = await dry(panel, "Dry run: Pause Review and invite guest@example.com")
    path = path_for(result)
    apply = {"digest": result["digest"], "action": "apply"}
    assert (
        panel.client.post(path, json={**apply, "digest": "0" * 64}).status_code == 409
    )
    assert panel.client.post(path, json=apply).status_code == 200
    card = panel.client.get(path)
    assert card.status_code == 200, card.text[:100]
    data = card.json()
    assert data["status"] == "awaiting" and data["held"] == 1
    tool = f"{server.id}/lookup"
    schema = sample_schema(Response(), tool, panel.user, panel.db)
    custom = dict(
        digest=result["digest"],
        revision=data["review"]["revision"],
        tool_id=tool,
        schema_revision=schema.revision,
        arguments={},
    )
    sample = panel.client.post(path + "/preview", json=custom)
    assert sample.status_code == 200 and sample.json()["outcome"] == "indeterminate"
    assert (
        panel.client.post(
            path + "/preview", json={**custom, "subject": "other"}
        ).status_code
        == 422
    )
    assert (
        panel.client.post(
            path + "/preview", json={**custom, "revision": "0" * 64}
        ).status_code
        == 409
    )
    assert panel.enabled(flow)
    assert (
        panel.client.post(
            path, json={**apply, "action": "approve", "revision": "a" * 64}
        ).status_code
        == 409
    )
    assert (
        panel.client.post(
            path,
            json={
                **apply,
                "action": "deny",
                "revision": data["review"]["revision"],
                "reason": "Review separately",
            },
        ).status_code
        == 200
    )
    assert panel.client.post(path, json=apply).status_code == 200
    denied = panel.client.get(path).json()
    assert denied["status"] == "denied" and denied["decision_audit_id"]
    assert panel.client.post(path, json=apply).status_code == 200
    assert (
        panel.client.get(path).json()["decision_audit_id"]
        == denied["decision_audit_id"]
    )
    assert panel.client.post(path + "/preview", json=custom).status_code == 409
    assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_membership_changed(panel: Fixture) -> None:
    """An extra matching object invalidates the whole snapshot before row one."""
    flow = _flow(panel)
    result = await dry(panel, 'Pause flows starting with "Rev"')
    _flow(panel, "Review extra")
    path = path_for(result)
    assert (
        panel.client.post(
            path, json={"digest": result["digest"], "action": "apply"}
        ).status_code
        == 200
    )
    assert panel.client.get(path).json()["status"] == "stale"
    assert panel.enabled(flow)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["rights", "unknown"])
async def test_partial_never_replays_source(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """Keep row one, stop on a refusal or uncertain commit, never rerun the script."""
    from preloop.services import plan_apply, code_planner
    from preloop.tools import code_mode

    flow = _flow(panel)
    second = _flow(panel, "Review 2")
    result = await dry(panel, 'Pause flows starting with "Rev"')
    path = path_for(result)
    monkeypatch.setattr(code_mode, "parse", lambda *_: pytest.fail("Source replayed"))
    dispatch = plan_apply.dispatch
    called = []

    def interrupt(*args: Any) -> list[dict[str, str]]:
        """Simulate loss of the next authorization or receipt."""
        called.append(True)
        if len(called) > 1:
            if reason == "rights":
                raise ToolError(code_planner.REFUSED)
            raise TimeoutError
        return dispatch(*args)

    monkeypatch.setattr(plan_apply, "dispatch", interrupt)
    for _ in range(2):
        assert (
            panel.client.post(
                path, json={"digest": result["digest"], "action": "apply"}
            ).status_code
            == 200
        )
    final = panel.client.get(path).json()
    assert final["status"] == ("refused" if reason == "rights" else "unknown")
    assert final["applied"] == 1 and not panel.enabled(flow) and panel.enabled(second)
    assert len(called) == 2


@pytest.mark.asyncio
async def test_dry_only_and_retire(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit dry run cannot be side-stepped with a normal call."""
    flow = _flow(panel)
    thread = panel.start("Dry run: Retire Review")
    caller = panel.caller(thread)
    service = panel.app.state.dynamic_mcp.management_bridge
    from preloop.services.code_planner import RETIRE

    with pytest.raises(ToolError, match="dry run"):
        await service.invoke(
            caller,
            CALL_OPERATION,
            {
                "operation_id": RETIRE,
                "request_id": str(uuid4()),
                "path": {"flow_id": str(flow.id)},
                "body": {"config_revision": flow.config_revision},
            },
        )
    result = await service.invoke(caller, CODE_MODE, {"source": "api.each()"})
    path = path_for(result)
    body = {"digest": result["digest"], "action": "apply"}
    assert panel.client.post(path, json=body).status_code == 200
    card = panel.client.get(path).json()
    assert panel.enabled(flow) and card["status"] == "awaiting"
    assert (
        panel.client.post(
            path,
            json={**body, "action": "approve", "revision": card["review"]["revision"]},
        ).status_code
        == 200
    )
    assert panel.client.get(path).json()["status"] == "applied"
    assert not panel.enabled(flow) and flow.retired_at
    assert panel.client.get(path).json()["decision_audit_id"]
    monkeypatch.delenv("PRELOOP_AGENT")
    assert panel.client.get(path).status_code == 404
    assert panel.client.post(path, json=body).status_code == 404
    with pytest.raises(ToolError):
        await service.invoke(caller, CODE_MODE, {"source": "api.each()"})


@pytest.mark.asyncio
async def test_lost_response_reconciles_verified_commit(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing response after commit requires a ledger read, never another write."""
    from preloop.services import plan_apply

    flow = _flow(panel)
    result = await dry(panel, "Dry run: Pause Review")
    path = path_for(result)
    send = plan_apply.dispatch
    attempts = []

    def lose(*args: Any) -> list[dict[str, str]]:
        """Drop only the transport response."""
        attempts.append(send(*args))
        raise TimeoutError

    monkeypatch.setattr(plan_apply, "dispatch", lose)
    for _ in range(2):
        assert (
            panel.client.post(
                path, json={"action": "apply", "digest": result["digest"]}
            ).status_code
            == 200
        )
        final = panel.client.get(path).json()
        assert final["status"] == "applied"
        assert final["items"][0]["audit_id"] == attempts[0][0]["audit_id"]
    assert len(attempts) == 1 and not panel.enabled(flow)


@pytest.mark.asyncio
async def test_original_operation_required(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operation disappearing from discovery invalidates the signed preview."""
    flow = _flow(panel)
    result = await dry(panel, "Dry run: Pause Review")
    service = panel.app.state.dynamic_mcp.management_bridge
    monkeypatch.delitem(service.http.handlers, PAUSE)
    path = path_for(result)
    assert (
        panel.client.post(
            path, json={"action": "apply", "digest": result["digest"]}
        ).status_code
        == 200
    )
    assert panel.client.get(path).json()["status"] == "stale"
    assert panel.enabled(flow)


@pytest.mark.asyncio
async def test_read_cap_and_policy_ceiling(panel: Fixture) -> None:
    """Bound pages and UTF-8 bytes and do not accept an MCP approval flag."""
    from preloop.services.operation_classifier import CORE_ROUTES

    service = panel.app.state.dynamic_mcp.management_bridge
    caller = panel.caller(panel.start())
    op = CORE_ROUTES["GET", "/api/v1/flows/summary"][0]
    call = f'api.call("{op}", {{"query":{{"limit":50}}}});'
    with pytest.raises(ToolError, match="Too many reads"):
        await service.invoke(caller, CODE_MODE, {"source": call * 21})
    with pytest.raises(ToolError):
        await service.invoke(caller, CODE_MODE, {"source": call, "apply": True})
    caller.allowed_flow_tools = [CALL_OPERATION]
    with pytest.raises(ToolError, match="disabled"):
        await service.invoke(caller, CODE_MODE, {"source": call})


@pytest.mark.asyncio
async def test_budget_and_role_drift_after_first_effect(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lose live operation permission after the first handler has committed."""
    from preloop.services import management_auth

    first = _flow(panel, "Batch A")
    second = _flow(panel, "Batch B")
    result = await dry(panel, 'Dry run: Pause flows starting with "Batch "')
    service = panel.app.state.dynamic_mcp.management_bridge
    send = service.http.dispatch
    permission = management_auth.permissions.user_holds_permission

    async def lose_role(*args: Any, **kwargs: Any) -> Any:
        """Keep conversation read permission while removing operation permission."""
        response = await send(*args, **kwargs)
        if kwargs.get("mutation"):
            monkeypatch.setattr(
                management_auth.permissions,
                "user_holds_permission",
                lambda db, user, name: (
                    name != "edit_flows" and permission(db, user, name)
                ),
            )
        return response

    monkeypatch.setattr(service.http, "dispatch", lose_role)
    path = path_for(result)
    assert (
        panel.client.post(
            path, json={"action": "apply", "digest": result["digest"]}
        ).status_code
        == 200
    )
    assert not panel.enabled(first) and panel.enabled(second)
    final = panel.client.get(path).json()
    assert final["status"] == "refused" and final["applied"] == 1


@pytest.mark.asyncio
async def test_idle_selection_and_timeout(
    panel: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Age never-run flows from creation and refuse expired human applications."""
    from datetime import UTC, datetime, timedelta
    from unittest.mock import Mock

    from preloop.services import code_planner, plan_apply

    flow = _flow(panel, "Weekly review")
    with monkeypatch.context() as clock:
        future = Mock(wraps=datetime)
        future.now.return_value = datetime.now(UTC) + timedelta(days=40)
        clock.setattr(code_planner, "datetime", future)
        thread = panel.start("Pause flows idle for over 30 days")
    caller = panel.caller(thread)
    result = await panel.app.state.dynamic_mcp.management_bridge.invoke(
        caller, CODE_MODE, {"source": "api.each()"}
    )
    assert result["total"] == 1 and panel.enabled(flow)
    path = path_for(result)
    monkeypatch.setattr(plan_apply, "datetime", future)
    assert (
        panel.client.post(
            path, json={"action": "apply", "digest": result["digest"]}
        ).status_code
        == 200
    )
    assert panel.client.get(path).json()["status"] == "expired"
    assert panel.enabled(flow)
