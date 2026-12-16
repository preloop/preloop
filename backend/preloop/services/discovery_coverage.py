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
