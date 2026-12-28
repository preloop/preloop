"""Shared objects the read sweep needs before a read answers.

``test_agent_read_sweep.py`` seeds what each of two members typed. This
module seeds what belongs to the account as a whole (a tracker, a project, an
issue, a team, a tool server and so on), names the arguments a read needs,
and lists the reads the sweep cannot exercise, each with its reason.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from preloop.models import models
from preloop.models.crud import (
    crud_approval_workflow,
    crud_discovery_device,
    crud_extension_approval,
    crud_flow,
    crud_flow_execution,
    crud_flow_runner,
    crud_issue,
    crud_mcp_server,
    crud_organization,
    crud_project,
    crud_security_maintenance,
    crud_session_saved_search,
    crud_team,
    crud_tool_access_rule,
    crud_tracker,
    crud_tracker_scope_rule,
    crud_user_invitation,
    crud_work_selection,
)
from preloop.models.crud import flow_state as crud_flow_state
from preloop.models.crud.security_maintenance import item_identity_key
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.schemas.discovered_extension import ExtensionApprovalUpdate
from preloop.services.ci_health import ledger
from preloop.services.policy_version_service import PolicyVersionService

# Arguments a read needs before it answers, by route below ``/api/v1/``.
# ``{name}`` is filled from the seeded ids.
QUERY: dict[str, dict[str, str]] = {
    "operator-notes": {"agent_id": "{agent_id}"},
    "operator-notes/session-targets": {"agent_id": "{agent_id}"},
    "sessions/resolve": {"session_id": "{session_id}"},
    "tools/recent-calls": {"tool_name": "bash"},
    "agents/discovery-setup": {"source": "cli"},
    "audit-logs/events/group": {"reference": "{entry_id}"},
    "budget/subjects": {"kind": "user"},
    "cost/pull-request": {"run": "{execution_id}"},
    "flows/groups": {"by": "state"},
    "flows/lookup": {"purpose": "chat"},
    "flows/new/choices": {"kind": "model"},
    "flows/review-setup/coverage": {"tracker_id": "{tracker_id}"},
    "flows/review-setup/receipts": {"flow_id": "{flow_id}"},
    "issues": {"project_id": "{stored_project_id}"},
    "outcomes/definitions/draft": {"audit_event_id": "{entry_id}"},
    "overview/pulse": {
        "start_date": "2026-01-01T00:00:00Z",
        "end_date": "2026-01-08T00:00:00Z",
    },
    "projects/{project_id}/reviewer-week": {"reviewer_flow_id": "{flow_id}"},
    "runners/groups": {"by": "pool"},
    "runs/groups": {"by": "flow"},
}

# Path values that differ from the seeded id of the same name, by route.
PATH: dict[str, dict[str, str]] = {
    "flows/groups/{by}/{key}/flows": {"by": "state", "key": "enabled"},
    "runners/groups/{by}/{key}/runners": {"by": "pool", "key": "unlabelled"},
    "runs/groups/{by}/{key}/count": {"by": "flow", "key": "{flow_id}"},
    "runs/groups/{by}/{key}/runs": {"by": "flow", "key": "{flow_id}"},
    # The stored project and issue. ``project_id`` and ``issue_id`` themselves
    # stay unseeded: a project's pull requests and an issue's comments and
    # lifecycle are read from the tracker, and no read here leaves the process.
    "delivery-report/policy/projects/{project_id}": {
        "project_id": "{stored_project_id}"
    },
    "projects/{project_id}": {"project_id": "{stored_project_id}"},
    "projects/{project_id}/readiness-policy": {"project_id": "{stored_project_id}"},
    "projects/{project_id}/reviewer-week": {"project_id": "{stored_project_id}"},
    "issues/{issue_id}": {"issue_id": "{stored_issue_id}"},
    "work/trackers/{tracker_id}/issues/{issue_id}": {"issue_id": "{stored_issue_id}"},
    # The receipt of the flow's creation, not the approval request.
    "flows/creation/{request_id}": {"request_id": "{creation_request_id}"},
}

# Reads the sweep does not exercise, each with the reason. This list may only
# shrink: a new read is seeded here until it answers.
_TRACKER = "read from the tracker itself, and no read here leaves the process"
_KEY = "the broker refuses a path argument named key"
_LARGE = "the reply is larger than one read may be"
NOT_EXERCISED: dict[str, str] = {
    "cost/by-issue/readiness-observations/{observation_id}": (
        "needs a stored readiness observation of a pull request"
    ),
    "cost/pull-request": "needs a pull request with recorded runs",
    "delivery-reports/{execution_id}": "answers only for a delivery report run",
    "flows/executions/{execution_id}/continuation": (
        "the seeded runs have no continuation"
    ),
    "flows/executions/{execution_id}/outcome/configurations/{revision}": (
        "needs a run with a recorded outcome configuration"
    ),
    "flows/executions/{execution_id}/repairs/{request_id}": (
        "the seeded runs have no repair"
    ),
    "flows/executions/{execution_id}/result": (
        "the seeded runs reported no result artifact"
    ),
    "flows/groups/{by}/{key}/flows": _KEY,
    "flows/presets": _LARGE,
    "flows/review-setup/coverage": "needs a repository with working hooks",
    "issues/{issue_id}/comments": _TRACKER,
    "issues/{issue_id}/lifecycle": _TRACKER,
    "mcp-servers/{server_id}/rest-api": "the seeded server is not a REST API",
    "policies/access-directory": "access rules are a plugin feature, off here",
    "projects/{project_id}/pull-requests": _TRACKER,
    "projects/{project_id}/readiness-policy": (
        "readiness observations are off by default"
    ),
    "runners/groups/{by}/{key}/runners": _KEY,
    "runs/groups/{by}/{key}/count": _KEY,
    "runs/groups/{by}/{key}/runs": _KEY,
    "tools": _LARGE,
}

# One name for the organization and the project, so a read that takes an
# ``identifier`` finds either.
IDENTIFIER = "support"


def _tracked(desk: Any) -> dict[str, str]:
    """Seed one tracker with an organization, a project and an issue."""
    db, account = desk.rig.db, desk.rig.user.account_id
    tracker = crud_tracker.create(
        db,
        obj_in={
            "name": "Example tracker",
            "tracker_type": "github",
            "account_id": account,
            "api_key": "example-key",
            "url": "https://tracker.example.com",
            "is_active": True,
        },
    )
    organization = crud_organization.create(
        db,
        obj_in={
            "name": IDENTIFIER,
            "identifier": IDENTIFIER,
            "tracker_id": tracker.id,
            "is_active": True,
        },
    )
    crud_tracker_scope_rule.create(
        db,
        obj_in={
            "tracker_id": tracker.id,
            "identifier": IDENTIFIER,
            "scope_type": "ORGANIZATION",
            "rule_type": "INCLUDE",
        },
    )
    project = crud_project.create(
        db,
        obj_in={
            "name": IDENTIFIER,
            "identifier": IDENTIFIER,
            "slug": f"example/{IDENTIFIER}",
            "organization_id": organization.id,
            "is_active": True,
        },
    )
    issue = crud_issue.create(
        db,
        obj_in={
            "title": "Login fails",
            "description": "The sign-in page returns an error.",
            "project_id": str(project.id),
            "tracker_id": str(tracker.id),
            "external_id": "214",
            "key": f"{IDENTIFIER}#214",
            "status": "open",
        },
    )
    db.flush()
    return {
        "tracker_id": str(tracker.id),
        "organization_id": str(organization.id),
        "stored_project_id": str(project.id),
        "stored_issue_id": str(issue.id),
        "identifier": IDENTIFIER,
    }


def _people(desk: Any) -> dict[str, str]:
    """Seed a team with one member and a pending invitation."""
    db, user = desk.rig.db, desk.rig.user
    team = crud_team.create(
        db, obj_in={"account_id": user.account_id, "name": "Example team"}
    )
    crud_team.add_member(db, team_id=team.id, user_id=user.id, added_by=user.id)
    invitation = crud_user_invitation.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "email": "jane.doe@example.com",
            "invited_by": user.id,
        },
    )
    db.flush()
    return {
        "team_id": str(team.id),
        "invitation_id": str(invitation.id),
        "username": str(user.username),
    }


def _tools(desk: Any) -> dict[str, str]:
    """Seed a tool server with one tool, its configuration and a workflow."""
    db, user = desk.rig.db, desk.rig.user
    server = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "owner_user_id": user.id,
            "name": "Example tools",
            "url": "https://tools.example.com/mcp",
        },
        commit=False,
    )
    db.flush()
    tool = models.MCPTool(
        mcp_server_id=server.id,
        name="create_issue",
        description="Create an issue",
        input_schema={"type": "object", "properties": {}},
        discovered_at="2026-01-01T00:00:00Z",
    )
    db.add(tool)
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(name="Example review", approval_type="manual"),
        account_id=str(user.account_id),
    )
    db.flush()
    config = models.ToolConfiguration(
        tool_name="create_issue",
        tool_source="mcp",
        mcp_server_id=server.id,
        account_id=user.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    crud_tool_access_rule.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "tool_configuration_id": config.id,
            "action": "deny",
            "condition_expression": "true",
            "priority": 0,
        },
    )
    return {
        "server_id": str(server.id),
        "tool_id": str(tool.id),
        "config_id": str(config.id),
        "workflow_id": str(workflow.id),
    }


def _machines(desk: Any) -> dict[str, str]:
    """Seed one registered runner and one saved session search."""
    db, user = desk.rig.db, desk.rig.user
    runner = crud_flow_runner.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "registered_by_user_id": user.id,
            "name": "example-runner",
            "token_hash": uuid4().hex,
        },
        commit=False,
    )
    saved = crud_session_saved_search.create_for_user(
        db,
        account_id=user.account_id,
        owner_user_id=user.id,
        name="Example search",
        query="deploy",
        mode="keyword",
        filters={},
        ranking_identity="example",
        max_snippets_per_session=3,
        include_snippet_text=False,
    )
    db.flush()
    return {"runner_id": str(runner.id), "saved_search_id": str(saved.id)}


def _devices(desk: Any) -> dict[str, str]:
    """Seed one reporting device and one decision on an extension."""
    db, user = desk.rig.db, desk.rig.user
    fingerprint = "a" * 64
    crud_discovery_device.record_report(
        db,
        account_id=user.account_id,
        fingerprint=fingerprint,
        device={"hostname": "workstation-1", "platform": "linux"},
        cli_version="0.0.0",
        reported_by_user_id=user.id,
    )
    crud_extension_approval.set_state(
        db,
        account_id=user.account_id,
        agent_kind="claude_code",
        extension_kind="plugin",
        extension_id="reviewer",
        decided_by_user_id=user.id,
        payload=ExtensionApprovalUpdate(approval_state="approved"),
    )
    db.flush()
    return {
        "fingerprint": fingerprint,
        "agent_kind": "claude_code",
        "extension_kind": "plugin",
        "extension_id": "reviewer",
    }


def _flows(desk: Any, flow: models.Flow, project_id: str) -> dict[str, str]:
    """Seed what hangs off a flow: a batch, a preset, a ledger and a receipt."""
    db, user = desk.rig.db, desk.rig.user
    batch = uuid4()
    crud_flow_execution.create(
        db,
        obj_in=FlowExecutionCreate.model_validate(
            {
                "flow_id": flow.id,
                "status": "SUCCEEDED",
                "batch_id": batch,
                "trigger_event_details": {"trigger_type": "schedule"},
            }
        ),
    )
    preset = crud_flow.create(
        db,
        flow_in=FlowCreate(
            trigger_event_source=None,
            name="Example preset",
            prompt_template="Review",
            agent_type="opencode",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            is_preset=True,
        ),
        account_id=user.account_id,
    )
    crud_flow_state.put_state(
        db,
        account_id=user.account_id,
        flow_id=flow.id,
        key=ledger.LEDGER_KEY,
        value=ledger.empty(datetime.now(UTC)),
        commit=False,
    )
    creation = uuid4()
    db.add(
        models.FlowCreation(
            account_id=user.account_id,
            user_id=user.id,
            request_id=creation,
            digest="0" * 64,
            flow_id=flow.id,
        )
    )
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(name="Example release", approval_type="manual"),
        account_id=str(user.account_id),
    )
    db.flush()
    release = crud_security_maintenance.create_release(
        db,
        account_id=user.account_id,
        fields={
            "product_key": "product",
            "release_key": "1.0",
            "display_name": "Product 1.0",
            "project_id": project_id,
            "pinned_build_ref": "ref",
            "sbom_input_ref": "sbom",
            "audit_flow_id": flow.id,
            "implementation_flow_id": flow.id,
            "approval_workflow_id": workflow.id,
        },
    )
    item = crud_security_maintenance.create_item(
        db,
        account_id=user.account_id,
        fields={
            "release_id": release.id,
            "identity_key": item_identity_key(
                user.account_id, "product", "1.0", "EXAMPLE-0001", "libexample"
            ),
            "product_key": "product",
            "release_key": "1.0",
            "advisory_id": "EXAMPLE-0001",
            "component_id": "libexample",
            "state": "open",
            "scan_fingerprint": "a" * 64,
            "data": {},
        },
    )
    selection = crud_work_selection.create_with_items(
        db,
        account_id=user.account_id,
        actor_user_id=user.id,
        kind="flow",
        action="pause",
        query_hash="0" * 64,
        filters={},
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        items=[
            {
                "target_id": flow.id,
                "revision": None,
                "name": flow.name,
                "subject": None,
                "preview_outcome": "ready",
                "preview_reason": None,
            }
        ],
    )
    db.flush()
    return {
        "batch_id": str(batch),
        "preset_id": str(preset.id),
        "creation_request_id": str(creation),
        "release_id": str(release.id),
        "item_id": str(item.id),
        "selection_id": str(selection.id),
    }


def _records(desk: Any, tracker_id: str) -> dict[str, str]:
    """Seed one issue cost row and one saved version of the policy."""
    db, user = desk.rig.db, desk.rig.user
    rollup = models.IssueCostRollup(
        account_id=user.account_id,
        tracker_id=tracker_id,
        issue_key=f"{IDENTIFIER}#214",
        issue_url="https://tracker.example.com/support/issues/214",
    )
    db.add(rollup)
    db.flush()
    snapshot = PolicyVersionService(db, str(user.account_id)).create_snapshot(
        description="Example version", user_id=user.id
    )
    return {"rollup_id": str(rollup.id), "version_id": str(snapshot.id)}


def shared_ids(desk: Any, flow: models.Flow) -> dict[str, str]:
    """Seed the account's shared objects and return the ids reads take.

    Args:
        desk: The sweep's desk, with the rig's database session and user.
        flow: An ordinary flow of the account.

    Returns:
        Path and query ids by parameter name.
    """
    tracked = _tracked(desk)
    return {
        "model_id": str(desk.rig.model.id),
        "flow_id": str(flow.id),
        **tracked,
        **_people(desk),
        **_tools(desk),
        **_machines(desk),
        **_devices(desk),
        **_flows(desk, flow, tracked["stored_project_id"]),
        **_records(desk, tracked["tracker_id"]),
    }
