"""Plugin reports from Claude organization devices (issue #2865).

The plugin's thin listing becomes the rows Compliance already shows: the
report is rebuilt as a :class:`DiscoveryReportRequest` with one Claude Code
application and passed to ``record_discovery_report`` with the device as
its source. Upsert, removal by ``kind_completeness``, events and fleet
findings therefore behave exactly as for a CLI report.

Mapping:

* ``workstation_fingerprint``: the device's CLI fingerprint once the CLI
  layer linked it, otherwise its ``plugin_device_ref``.
* ``profile_ref`` and ``config_path_hash``: the device's ``user_ref``.
* ``project_ref`` becomes ``project_ref_hash`` (``sha256:`` prefixed).
* ``agent_kind`` is ``claude_code``; ``source_kind`` is ``unknown`` (the
  shell layer cannot tell a marketplace's provenance).
* ``kind_completeness``: the discovery models prove removals for plugin,
  skill, hook, command and mcp_server, so those are passed on; the app is
  ``complete`` only when it lists all of those kinds and every kind it lists
  is complete.

Once the device has a runner (the CLI layer, #2866) it is the reporter of
record: plugin reports store no extension rows and still get policy.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_claude_org_device
from preloop.schemas.agent_discovery import DiscoveryReportRequest
from preloop.schemas.claude_org_device import (
    LocalSetupTarget,
    PluginBlockRef,
    PluginBootstrapInstruction,
    PluginDecisionsRef,
    PluginNotice,
    PluginPolicy,
    PluginReport,
    PluginReportResult,
)
from preloop.services import extension_decision_set
from preloop.services.extension_policy_render import RenderRefusalError
from preloop.services.claude_org_settings import (
    compose_connection_block,
    CompositionError,
)

AGENT_KIND = extension_decision_set.AGENT_KIND
#: Kinds whose removals a complete listing proves in the discovery models.
REMOVAL_KINDS = ("plugin", "skill", "hook", "command", "mcp_server")
#: After a failure, no new bootstrap attempt for this long.
RETRY_WINDOW = timedelta(hours=6)
#: Skip reasons that do not pass on their own.
PERMANENT_SKIPS = frozenset(
    {
        "container",
        "read_only",
        "unsupported_platform",
        "no_sha_tool",
        "no_service_manager",
        "already_onboarded",
    }
)
#: Failures that wait for a manifest or policy change instead of the window.
STICKY_FAILURES = frozenset({"checksum_mismatch", "binary_guarded"})

_OS = {"darwin": "darwin", "linux": "linux", "windows": "windows"}


def policy_revision(connection: models.ClaudeOrgConnection) -> str:
    """Revision of the connection policy the pasted block encodes.

    The composed block (#2868) carries it as the ``rev`` option; a seat whose
    ``rev`` differs is running an outdated block.

    Args:
        connection: The connection.

    Returns:
        ``sha256:<hex>``.
    """
    fields = {
        "connection": str(connection.id),
        "discovery": bool(connection.discovery_enabled),
        "bootstrap_mode": connection.bootstrap_mode,
        "fail_mode": connection.hook_fail_mode,
        "allow_opt_out": bool(connection.allow_device_opt_out),
        "decision_max_age_s": int(connection.decision_max_age_seconds),
    }
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def bootstrap_action(
    connection: models.ClaudeOrgConnection,
    device: models.ClaudeOrgDevice,
    now: datetime,
) -> str:
    """What the plugin's bootstrap starter should do.

    Args:
        connection: The device's connection.
        device: The device.
        now: Current time.

    Returns:
        ``remove`` while an offboarding is pending; ``start`` in ``auto`` mode
        for a device with no runner that is not opted out, permanently
        skipped, offboarded, already enrolled, running, or inside a failure's
        retry window; otherwise ``none``.
    """
    state, reason = device.bootstrap_state, device.bootstrap_reason
    if state == "offboarding":
        return "remove"
    if connection.bootstrap_mode != "auto" or device.runner_id is not None:
        return "none"
    if state in ("opted_out", "offboarded", "enrolled"):
        return "none"
    changed = _aware(device.bootstrap_changed_at)
    recent = changed is not None and now - changed < RETRY_WINDOW
    if state == "skipped" and (reason in PERMANENT_SKIPS or recent):
        return "none"
    if state == "failed" and (reason in STICKY_FAILURES or recent):
        return "none"
    if state == "running" and recent:
        return "none"
    return "start"


def discovery_on(connection: models.ClaudeOrgConnection, account: Any) -> bool:
    """Whether plugin reports are stored for this connection.

    Args:
        connection: The connection.
        account: Its account (the account-wide inventory switch applies too).

    Returns:
        True when the connection is enabled with discovery on and the account
        collects inventory.
    """
    from preloop.api.endpoints.agent_discovery import inventory_collection_enabled

    return bool(
        connection.enabled
        and connection.discovery_enabled
        and inventory_collection_enabled(account)
    )


def to_discovery_request(
    device: models.ClaudeOrgDevice, report: PluginReport, now: datetime
) -> DiscoveryReportRequest:
    """Rebuild a plugin report as a discovery report for one Claude Code app.

    Args:
        device: The reporting device.
        report: The plugin's report.
        now: Collection time.

    Returns:
        A validated ``DiscoveryReportRequest`` (evidence schema 3).
    """
    extensions = [
        {
            "kind": ext.kind,
            "id": ext.id,
            "version": ext.version,
            "source_kind": "unknown",
            "scope": ext.scope,
            "project_ref_hash": f"sha256:{ext.project_ref}"
            if ext.project_ref
            else None,
            "content_hash": ext.content_hash,
            "content_hash_status": ext.content_hash_status,
        }
        for ext in report.extensions
    ]
    listed = report.kind_completeness
    # The app claims completeness only when every kind that proves removals
    # was listed: a complete app proves absence for every kind, so a report
    # listing a subset must not hide the kinds it never enumerated.
    all_complete = set(listed) >= set(REMOVAL_KINDS) and all(
        v == "complete" for v in listed.values()
    )
    completeness = "complete" if all_complete else "partial"
    kinds = {k: v for k, v in listed.items() if k in REMOVAL_KINDS}
    app: dict[str, Any] = {
        "agent_kind": AGENT_KIND,
        "config_path_hash": device.user_ref,
        "profile_ref": device.user_ref,
        "extensions": extensions,
        "completeness": completeness,
        "kind_completeness": kinds or None,
        "app_version": report.claude_code_version,
        "surface": "cli",
        "installed": "true",
    }
    evidence = {
        "schema_version": 3,
        "observation_id": str(uuid.uuid4()),
        "started_at": now.isoformat(),
        "ended_at": now.isoformat(),
        "scan_scope": ["user_config"],
        "completeness": completeness,
        "extension_completeness": completeness,
        "os_family": _OS.get(device.os or "", "other") if device.os else None,
        "profiles": [{"profile_ref": device.user_ref, "completeness": "complete"}],
        "applications": [app],
    }
    return DiscoveryReportRequest.model_validate(
        {
            "workstation_fingerprint": extension_decision_set.device_fingerprint(
                device
            ),
            "os": _OS.get(device.os or "") if device.os else None,
            "evidence": evidence,
            "candidates": [
                {
                    "agent_kind": AGENT_KIND,
                    "agent_version": report.claude_code_version,
                    "config_path_hash": device.user_ref,
                    "extensions": extensions,
                }
            ],
        }
    )


def respond(
    db: Session,
    *,
    connection: models.ClaudeOrgConnection,
    device: models.ClaudeOrgDevice,
    discovery: bool,
    first_report: bool,
    seat_rev: Optional[str],
    base_url: str,
    now: datetime,
) -> PluginReportResult:
    """The policy, decision revision and bootstrap instruction for a device.

    Args:
        db: Database session.
        connection: The device's connection.
        device: The device.
        discovery: Whether discovery is on for it.
        first_report: Whether this is the device's first report (the
            notice is pending until the plugin has shown it once).
        seat_rev: The ``rev`` option the seat sent.
        now: Current time.

    Returns:
        The report response.
    """
    decisions = extension_decision_set.build(
        db,
        device=device,
        org_name=connection.name,
        discovery=discovery,
        base_url=base_url,
    )
    try:
        block, _ = compose_connection_block(db, connection, base_url)
        current_rev = block.revision
        stale = bool(seat_rev) and seat_rev != current_rev
    except (CompositionError, RenderRefusalError):
        # A conflicting draft in the admin composer must not interrupt inventory.
        current_rev = connection.block_copied_revision or policy_revision(connection)
        stale = True
    mode = connection.bootstrap_mode
    action = bootstrap_action(connection, device, now)
    if not discovery and action == "start":
        action = "none"
    target = None
    if (
        connection.enabled
        and discovery
        and mode == "auto"
        and action == "none"
        and {"discovery", "local_setup"}.issubset(connection.block_sections or [])
        and device.identity_state == "verified"
        and device.member_user_id
        and device.bootstrap_state == "enrolled"
        and device.runner_id
        and not device.stateless
        and not device.offboard_requested_at
        and device.account_id == connection.account_id
        and device.connection_id == connection.id
    ):
        target = LocalSetupTarget(
            account_id=device.account_id,
            member_id=device.member_user_id,
            connection_id=connection.id,
            runner_id=device.runner_id,
        )
    return PluginReportResult(
        policy=PluginPolicy(
            local_setup=target,
            discovery=discovery,
            fail_mode=connection.hook_fail_mode,
            decision_max_age_s=connection.decision_max_age_seconds,
            unknown_policy=decisions.unknown,
            allow_opt_out=connection.allow_device_opt_out,
            notice=PluginNotice(
                pending=bool(discovery and first_report and mode != "off"),
                org_name=connection.name,
                mode=mode,
            ),
        ),
        decisions=PluginDecisionsRef(
            revision=decisions.revision,
            changed=device.decision_revision != decisions.revision,
        ),
        bootstrap=PluginBootstrapInstruction(action=action, mode=mode),
        block=PluginBlockRef(
            current_rev=current_rev,
            stale=stale,
        ),
    )


def touch_from_report(
    db: Session, *, device: models.ClaudeOrgDevice, report: PluginReport, now: datetime
) -> None:
    """Record what a report says about the device itself.

    Args:
        db: Database session.
        device: The device.
        report: The report.
        now: Current time.
    """
    fields: dict[str, Any] = {"last_report_at": now, "stateless": report.stateless}
    if report.session_id:
        fields["last_session_id"] = report.session_id
    if report.rev:
        fields["policy_revision"] = report.rev
    if report.plugin_version:
        fields["plugin_version"] = report.plugin_version
    if report.bootstrap and report.bootstrap.cli_version:
        fields["cli_version"] = report.bootstrap.cli_version
    crud_claude_org_device.touch(db, device=device, now=now, fields=fields)
