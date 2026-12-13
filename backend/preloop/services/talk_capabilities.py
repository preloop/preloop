"""Features announced by the currently connected native Talk sidecar."""

from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from sqlalchemy.orm import Session

from preloop.models.crud import crud_managed_agent_enrollment, crud_project
from preloop.models.crud.project import repository_host


class TalkCapabilityError(ValueError):
    """The connected sidecar cannot honor the requested Talk operation."""


def sidecar_features(db: Session, agent: Any) -> dict[str, Any]:
    """Read generation-bound features from the existing enrollment record."""
    reachable = getattr(agent, "control_reachable_session_ids", None)
    mode = getattr(agent, "control_session_mode", None)
    # A connected local launcher owns no SDK chats. Remote reachability may
    # include the launcher as well as the owned sessions.
    owned_count = 0 if mode == "local" or reachable == [] else None
    for kind in ("cli_managed_config", "runtime_plugin_control"):
        enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
            db,
            account_id=str(agent.account_id),
            agent_id=str(agent.id),
            enrollment_type=kind,
        )
        validation = getattr(enrollment, "validation_result", None)
        if not isinstance(validation, dict):
            continue
        if validation.get("talk_connection_id") != str(
            getattr(agent, "control_connection_id", None)
        ):
            continue
        return {
            "connected": True,
            "runtime": agent.session_source_type,
            "owned_count": validation.get("talk_owned_count")
            if isinstance(validation.get("talk_owned_count"), int)
            else owned_count,
            "owned_session_ids": validation.get("talk_owned_session_ids"),
            "daemon_thread_ids": validation.get("talk_daemon_thread_ids"),
            "capabilities": validation.get("talk_capabilities", {})
            if isinstance(validation.get("talk_capabilities"), dict)
            else {},
            "version": validation.get("talk_version"),
            "default_directory": validation.get("talk_default_directory"),
            "checkouts": clean_checkouts(validation.get("talk_checkouts")),
        }
    return {
        # A connected sidecar that has not reported is an old one; with no
        # connection at all the features are simply unknown until it returns.
        "connected": getattr(agent, "control_connection_id", None) is not None,
        "runtime": getattr(agent, "session_source_type", "claude_code"),
        "capabilities": {},
        "version": None,
        "owned_count": owned_count,
        "checkouts": [],
    }


def plugin_reports_capability(db: Session, agent: Any, capability: str) -> bool:
    """Whether the agent's connected plugin reported ``capability``.

    Args:
        db: Database session.
        agent: Managed agent row.
        capability: Capability id, for example ``set_model``.

    Returns:
        True when the plugin's ``capability_ids`` (live presence first, then
        the last persisted report) list the capability, or, for a plugin that
        predates ``capability_ids``, its legacy capabilities map enables it.
    """
    from preloop.api.endpoints.agent_control import agent_control_snapshot

    reported = agent_control_snapshot(str(agent.id)).get("capability_ids")
    if not isinstance(reported, list):
        for kind in ("cli_managed_config", "runtime_plugin_control"):
            enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
                db,
                account_id=str(agent.account_id),
                agent_id=str(agent.id),
                enrollment_type=kind,
            )
            validation = getattr(enrollment, "validation_result", None)
            if isinstance(validation, dict) and isinstance(
                validation.get("control_capability_ids"), list
            ):
                reported = validation["control_capability_ids"]
                break
    if isinstance(reported, list):
        return capability in reported
    capabilities = sidecar_features(db, agent).get("capabilities") or {}
    return bool(capabilities.get(capability))


def require_features(features: dict[str, Any], required: list[str]) -> None:
    """Refuse unsupported requests before persisting or sending a command.

    Features are only known while a sidecar is connected. With none connected
    (``connected`` is False) the prompt is queued for the next connection, so
    an empty feature map is not read as an outdated sidecar.

    Args:
        features: The result of :func:`sidecar_features`.
        required: Feature names the request needs.

    Raises:
        TalkCapabilityError: The connected sidecar lacks a required feature.
    """
    if features.get("connected") is False:
        return
    capabilities = features.get("capabilities") or {}
    labels = {
        "start_directory": "working directories",
        "command_session": "session binding",
        "followup_prompts": "follow-up prompts",
    }
    missing = [
        labels.get(name, name) for name in required if not capabilities.get(name)
    ]
    if missing:
        count = features.get("owned_count")
        impact = (
            f"Restarting will stop {count} owned session{'s' if count != 1 else ''}."
            if count is not None
            else "Restarting will stop all sessions owned by this sidecar. It has not reported a session count."
        )
        raise TalkCapabilityError(
            f"The connected sidecar needs an update for {', '.join(missing)}. "
            f"{impact} Run preloop update."
        )


def clean_checkouts(value: Any) -> list[dict[str, str]]:
    """Bound untrusted host inventory before comparing tracker identities."""
    if not isinstance(value, list):
        return []
    return [
        {"path": entry["path"], "remote": entry["remote"]}
        for entry in value[:100]
        if isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and isinstance(entry.get("remote"), str)
        and len(entry["path"]) <= 1024
        and len(entry["remote"]) <= 512
    ]


def project_choices(
    db: Session, account_id: Any, checkouts: list[dict[str, str]]
) -> list[dict[str, str]]:
    """Match only host-observed checkouts to this account's tracker projects."""
    projects = crud_project.list_active_for_tracker_types(
        db,
        account_id=account_id,
        tracker_types=["github", "gitlab", "bitbucket", "bitbucket_dc", "azure_devops"],
    )
    # Current sidecar inventory precedes newest-first hook history. A path
    # names one checkout, even if an older observation has a different origin.
    by_path: dict[str, dict[str, str]] = {}
    for checkout in checkouts:
        by_path.setdefault(checkout.get("path", ""), checkout)
    choices = []
    seen: set[tuple[str, str]] = set()
    for project in projects:
        tracker = project.organization.tracker
        host = repository_host(tracker)
        kind = getattr(tracker, "tracker_type", "github")
        if not getattr(tracker, "url", None):
            host = {
                "gitlab": "gitlab.com",
                "bitbucket": "bitbucket.org",
                "azure_devops": "dev.azure.com",
            }.get(kind, host)
        if host == "api.bitbucket.org":
            host = "bitbucket.org"
        identity = f"{host}/{project.slug}".lower()
        for checkout in by_path.values():
            directory = checkout.get("path", "")
            if (
                not (
                    PurePosixPath(directory).is_absolute()
                    or PureWindowsPath(directory).is_absolute()
                )
                or checkout.get("remote", "").lower() != identity
            ):
                continue
            key = (str(project.id), directory)
            if key not in seen:
                seen.add(key)
                choices.append(
                    {
                        "project_id": str(project.id),
                        "name": project.name,
                        "path": directory,
                    }
                )
    return choices
