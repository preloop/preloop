"""Optional device fleet bridge for authorized machine comparisons."""

import logging
import re
from dataclasses import dataclass, field

from preloop.models import models
from preloop.models.crud import discovery_progress
from preloop.plugins.base import get_plugin_manager
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass
class FleetCoverage:
    """Only explicit fingerprint joins may become fleet links."""

    keys: dict[str, str] = field(default_factory=dict)
    channels: dict[str, str] = field(default_factory=dict)
    source: str = "roster_import"
    unlinked: int | None = None
    unavailable: bool = False


#: Most available first: one free runner makes the machine reachable.
RUNNER_ORDER = ("online", "idle", "busy", "asleep", "offline")


@dataclass
class RunnerPresence:
    """Per machine presence from the runners this caller may view."""

    state: dict[str, str] = field(default_factory=dict)
    with_offline: set[str] = field(default_factory=set)


def runner_presence(db: Session, user: models.User) -> RunnerPresence:
    """Aggregate heartbeat presence by workstation fingerprint.

    Only unretired runners of the caller's own account count, after the
    runner view hook. A runner shared in from another account never marks
    a machine of this account. Machines without one read ``never``.
    """
    from preloop.models.crud import crud_flow_runner
    from preloop.plugins.account_hooks import VISIBLE_RUNNER, filter_viewable
    from preloop.services.runner_presence import derive_state

    rows = [
        row
        for row in crud_flow_runner.list_for_account(
            db, account_id=user.account_id, limit=None
        )
        if row.account_id == user.account_id
        and row.retired_at is None
        and row.workstation_fingerprint
    ]
    presence = RunnerPresence()
    for row in filter_viewable(db, user, VISIBLE_RUNNER, rows):
        fp = str(row.workstation_fingerprint)
        state = derive_state(row)
        if state in ("asleep", "offline"):
            presence.with_offline.add(fp)
        known = presence.state.get(fp)
        if known is None or RUNNER_ORDER.index(state) < RUNNER_ORDER.index(known):
            presence.state[fp] = state
    return presence


def fleet_coverage(db: Session, user: models.User) -> FleetCoverage:
    """Read optional enrichment after the caller has checked fleet visibility.

    Prefer a narrow projection if installed. Older providers expose a bounded
    inventory through read(). Never join names, people or partial projections.
    """
    service = get_plugin_manager().get_service("device_fleet")
    if service is None:
        return FleetCoverage()
    try:
        result = discovery_progress.fleet_projection(db, user, service)
        if result.get("truncated") or str(
            result.get("account_id", user.account_id)
        ) != str(user.account_id):
            return FleetCoverage(unavailable=True)
        fleet = FleetCoverage(unlinked=0)
        if result.get("roster_source") in (
            "pasted_list",
            "roster_import",
            "organization_devices",
        ):
            fleet.source = result["roster_source"]
        unlinked = set()
        for item in result["items"]:
            if str(item.get("account_id", user.account_id)) != str(user.account_id):
                continue
            key = item["device_key"]
            if not re.fullmatch(r"fp:[a-f0-9]{64}", key):
                unlinked.add(key)
                continue
            fp = key[3:]
            if item.get("fingerprint", fp) != fp:
                continue
            fleet.keys[fp] = key
            if item.get("channel") in (
                "mdm",
                "managed_settings",
                "organization",
                "cli",
            ):
                fleet.channels[fp] = item["channel"]
        fleet.unlinked = len(unlinked)
        return fleet
    except Exception:
        logger.warning("Device fleet projection unavailable")
        return FleetCoverage(unavailable=True)
