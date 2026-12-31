"""Instance registration service for self-hosted Preloop installations.

This service:
1. Creates/retrieves the local instance record on startup
2. Sends version check POST to preloop.ai for telemetry
3. Checks for updates periodically (default: once per day)
"""

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

import httpx
from packaging.version import InvalidVersion, Version

from preloop.config import PRODUCT_VERSION, SERVER_VERSION

logger = logging.getLogger(__name__)

# Preloop.ai version check endpoint
VERSION_CHECK_URL = "https://preloop.ai/api/v1/version"

# Environment variables to disable telemetry (accept both for backwards compatibility)
DISABLE_TELEMETRY_ENV = "PRELOOP_DISABLE_TELEMETRY"
DISABLE_VERSION_CHECK_ENV = "DISABLE_VERSION_CHECK"

# Set on the hosted preloop.ai deployment itself: it IS the version-check
# tracker, so it must never show itself an "update available" banner.
HOSTED_ENV = "PRELOOP_HOSTED"

# Installer-stamped timestamps: the bash installer MAY write these into the
# instance .env. When present they ride along in the one-time
# install_completed payload; when absent they are simply omitted — the server
# never synthesizes install timing it did not observe.
INSTALL_STARTED_AT_ENV = "PRELOOP_INSTALL_STARTED_AT"
INSTALL_COMPLETED_AT_ENV = "PRELOOP_INSTALL_COMPLETED_AT"

# Instance-metadata key recording that the one-time install_completed funnel
# marker was delivered. Persisted in the Instance row so the marker is sent
# exactly once per installation, across restarts.
INSTALL_COMPLETED_EMITTED_KEY = "install_completed_emitted_at"

# Everything the check-in may copy from the stored instance metadata. The row
# is a general-purpose JSON column, so a key added there for another reason
# must never leave the installation by itself.
_VERSION_CHECK_RESULT_KEYS = (
    "latest_version",
    "update_available",
    "update_url",
    "changelog_url",
    "checked_at",
)

# Truthy values for the opt-out variables: true/1/t/yes, case-insensitive,
# surrounding whitespace ignored. Must stay aligned with the Go CLI's parsing
# in cli/internal/telemetry/optout.go — one variable, one parsing rule.
_TRUTHY_VALUES = ("true", "1", "t", "yes")


def is_telemetry_disabled() -> bool:
    """Check if telemetry is disabled via environment variables.

    Accepts both PRELOOP_DISABLE_TELEMETRY and DISABLE_VERSION_CHECK for
    backwards compatibility with documentation.
    """
    return (
        os.getenv(DISABLE_TELEMETRY_ENV, "").strip().lower() in _TRUTHY_VALUES
        or os.getenv(DISABLE_VERSION_CHECK_ENV, "").strip().lower() in _TRUTHY_VALUES
    )


# CI environment markers. A CI run with a fresh database looks like a new
# install to the version-check tracker; the check-in carries ``ci: true`` so
# the tracker can leave it out of install counts. ``CI`` must be truthy (it is
# "true" on GitHub Actions, GitLab CI, CircleCI, Travis, Buildkite...); the
# vendor-specific variables count when set to anything non-empty.
CI_ENV_FLAG = "CI"
CI_VENDOR_ENV_VARS = (
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "BUILDKITE",
    "CIRCLECI",
    "TRAVIS",
    "TF_BUILD",
    "JENKINS_URL",
    "TEAMCITY_VERSION",
    "BITBUCKET_BUILD_NUMBER",
    "CODEBUILD_BUILD_ID",
    "DRONE",
)


def is_ci_environment() -> bool:
    """True when this process runs inside a CI job."""
    if os.getenv(CI_ENV_FLAG, "").strip().lower() in _TRUTHY_VALUES:
        return True
    return any(os.getenv(name, "").strip() for name in CI_VENDOR_ENV_VARS)


def is_hosted_instance() -> bool:
    """True when this deployment is the hosted preloop.ai service itself."""
    return os.getenv(HOSTED_ENV, "").strip().lower() in _TRUTHY_VALUES


def instance_edition() -> Literal["oss", "cloud", "enterprise"]:
    """Authoritative runtime edition; hosting wins over proprietary plugins."""
    if is_hosted_instance():
        return "cloud"
    return "enterprise" if _is_enterprise() else "oss"


def _parse_semver(value: object) -> Version | None:
    """Parse a release version, preserving prerelease ordering.

    Accept both public SemVer and normalized Python alpha/beta/rc versions.
    Build metadata does not affect update precedence.
    """
    if not isinstance(value, str):
        return None
    try:
        return Version(value.strip().split("+", 1)[0])
    except InvalidVersion:
        return None


def is_newer_version(candidate: object, current: str) -> bool:
    """True only when ``candidate`` is a valid version STRICTLY newer.

    Unparseable candidates (or currents) are never "newer" — a garbage or
    hardcoded latest-version value from the tracker must not light up the
    update banner.
    """
    parsed_candidate = _parse_semver(candidate)
    parsed_current = _parse_semver(current)
    if parsed_candidate is None or parsed_current is None:
        return False
    return parsed_candidate > parsed_current


def installed_version() -> str:
    """The release the operator installed, which updates are compared with.

    An Enterprise build has its own version line, separate from the bundled
    open-source core. The open-source edition is the core itself.
    """
    return PRODUCT_VERSION if _is_enterprise() else SERVER_VERSION


def is_offered_update(candidate: object) -> bool:
    """Whether ``candidate`` is an update to offer this installation.

    Strictly newer than :func:`installed_version`. A final Enterprise release
    is never offered a prerelease.
    """
    current = installed_version()
    if not is_newer_version(candidate, current):
        return False
    if not _is_enterprise():
        return True
    latest, running = _parse_semver(candidate), _parse_semver(current)
    return not (
        latest is not None
        and running is not None
        and latest.is_prerelease
        and not running.is_prerelease
    )


# Version check interval (default: 24 hours)
VERSION_CHECK_INTERVAL = int(os.getenv("VERSION_CHECK_INTERVAL", "86400"))

# Global state for periodic checker
_version_check_task: Optional[asyncio.Task] = None
_current_instance: Optional["Instance"] = None


def get_or_create_instance() -> Optional["Instance"]:
    """Get or create the local instance record.

    For self-hosted installations, this creates a single Instance record
    that represents this installation. The instance_uuid is generated once
    and persisted in the database.

    Returns:
        The Instance record, or None if database is not available.
    """
    from preloop.models.db.session import get_db_session
    from preloop.models.models import Instance

    try:
        db = next(get_db_session())
        try:
            # Check if we already have a local instance record
            instance = db.query(Instance).first()
            # Registration retains the tracker's established two-edition contract.
            # Cloud is a runtime UI edition exposed by /features.
            edition = "enterprise" if _is_enterprise() else "oss"

            if instance:
                if instance.edition != edition:
                    # The same database moved between editions.
                    instance.edition = edition
                    db.commit()
                    db.refresh(instance)
                # Update version if it changed
                if instance.version != SERVER_VERSION:
                    logger.info(
                        f"Updating instance version from {instance.version} "
                        f"to {SERVER_VERSION}"
                    )
                    instance.version = SERVER_VERSION
                    instance.last_seen = datetime.now(timezone.utc)
                    db.commit()
                    db.refresh(instance)
                return instance

            # Create new instance record
            instance = Instance(
                instance_uuid=uuid.uuid4(),
                version=SERVER_VERSION,
                edition=edition,
                first_seen=datetime.now(timezone.utc),
                last_seen=datetime.now(timezone.utc),
                is_active=True,
            )
            db.add(instance)
            db.commit()
            db.refresh(instance)

            logger.info(
                f"Created new instance record: {instance.instance_uuid} "
                f"(version={instance.version}, edition={instance.edition})"
            )
            return instance

        finally:
            db.close()

    except Exception as e:
        logger.warning(f"Could not get/create instance record: {type(e).__name__}")
        return None


def _is_enterprise() -> bool:
    """Check if this is an enterprise installation."""
    # Check for enterprise plugins or features
    try:
        # If proprietary plugins are available, it's enterprise
        import preloop.plugins.proprietary  # noqa: F401

        return True
    except ImportError:
        return False


def _installer_timestamps() -> dict:
    """Installer-stamped timestamps from the environment, when present.

    Returns:
        Dict with ``install_started_at``/``install_completed_at`` for each
        stamp the installer actually wrote into the .env; empty otherwise.
        Timestamps are passed through verbatim, never synthesized.
    """
    stamps: dict = {}
    started = os.getenv(INSTALL_STARTED_AT_ENV, "").strip()
    completed = os.getenv(INSTALL_COMPLETED_AT_ENV, "").strip()
    if started:
        stamps["install_started_at"] = started
    if completed:
        stamps["install_completed_at"] = completed
    return stamps


def should_emit_install_completed(instance: "Instance") -> bool:
    """Whether this check-in should carry the one-time install_completed marker.

    Suppressed by the same gates as the update banner (telemetry disabled,
    hosted preloop.ai deployment) and by the persisted emitted flag once the
    marker has been delivered successfully.
    """
    if is_telemetry_disabled() or is_hosted_instance():
        return False
    metadata = getattr(instance, "metadata_", None) or {}
    return INSTALL_COMPLETED_EMITTED_KEY not in metadata


def _mark_install_completed_emitted(instance: "Instance") -> None:
    """Persist the install_completed emitted flag (exactly-once guard).

    Updates both the long-lived in-memory instance (used by the periodic
    checker between restarts) and the Instance row (used across restarts).
    """
    emitted_at = datetime.now(timezone.utc).isoformat()
    instance.metadata_ = {
        **(instance.metadata_ or {}),
        INSTALL_COMPLETED_EMITTED_KEY: emitted_at,
    }

    from preloop.models.db.session import get_db_session
    from preloop.models.models import Instance

    try:
        db = next(get_db_session())
        try:
            row = db.query(Instance).first()
            if row is None:
                return
            row.metadata_ = {
                **(row.metadata_ or {}),
                INSTALL_COMPLETED_EMITTED_KEY: emitted_at,
            }
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"Could not persist install_completed marker: {e}")


def _check_in_metadata(instance: "Instance") -> dict:
    """The stored metadata a check-in may carry: two known keys, nothing else.

    Args:
        instance: The local instance record.

    Returns:
        The previous check's result and the install marker's delivery time,
        each only when stored.
    """
    stored = instance.metadata_ or {}
    metadata: dict = {}
    check = stored.get("version_check")
    if isinstance(check, dict):
        metadata["version_check"] = {
            key: check[key] for key in _VERSION_CHECK_RESULT_KEYS if key in check
        }
    if INSTALL_COMPLETED_EMITTED_KEY in stored:
        metadata[INSTALL_COMPLETED_EMITTED_KEY] = stored[INSTALL_COMPLETED_EMITTED_KEY]
    return metadata


async def send_version_check(instance: "Instance") -> bool:
    """Send version check POST to preloop.ai.

    This is opt-out telemetry that helps us understand adoption.
    Set PRELOOP_DISABLE_TELEMETRY=true to disable.

    The first successful check-in of a fresh instance additionally carries a
    one-time ``install_completed`` marker in the payload metadata (the
    install-funnel signal). It rides this existing channel — no new outbound
    surface — and is marked emitted only after a successful delivery.

    An Enterprise installation also sends ``product_version``, the release it
    runs; ``version`` stays the core version in every edition.

    Args:
        instance: The local instance record.

    Returns:
        True if successful, False otherwise.
    """
    if is_telemetry_disabled():
        logger.debug("Telemetry disabled via environment variable")
        return False

    try:
        metadata = _check_in_metadata(instance)
        include_install_completed = should_emit_install_completed(instance)
        if include_install_completed:
            metadata["install_completed"] = True
            metadata.update(_installer_timestamps())
        if is_ci_environment():
            # Lets the tracker keep CI runs out of the install counts.
            metadata["ci"] = True

        payload = {
            "instance_uuid": str(instance.instance_uuid),
            "version": instance.version,
            "edition": instance.edition,
            "metadata": metadata,
        }
        if instance.edition == "enterprise":
            payload["product_version"] = PRODUCT_VERSION

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(VERSION_CHECK_URL, json=payload)

            if response.status_code == 200:
                data = response.json()
                if data.get("update_available"):
                    logger.info(
                        f"Update available: {data.get('current_version')} "
                        f"(you have {installed_version()})"
                    )
                if include_install_completed:
                    # Delivered: never send the marker again.
                    _mark_install_completed_emitted(instance)
                # Persist the result so the web UI (and /api/v1/version) can
                # surface an update banner to admins between checks.
                _persist_version_check_result(data)
                return True
            else:
                logger.debug(
                    f"Version check returned {response.status_code}: {response.text}"
                )
                return False

    except httpx.TimeoutException:
        logger.debug("Version check timed out")
        return False
    except Exception as e:
        logger.debug(f"Version check failed: {e}")
        return False


def _persist_version_check_result(data: dict) -> None:
    """Store the version-check response on the local instance record.

    Written to ``Instance.metadata_["version_check"]`` so the update status
    survives restarts and can be read by ``GET /api/v1/version`` for the
    admin update banner.

    The hosted preloop.ai deployment never persists update state (it IS the
    tracker), and the persisted ``update_available`` is recomputed locally:
    a "latest" version that is not strictly newer than the installed release
    must never be stored as an available update.
    """
    if is_hosted_instance():
        return

    from preloop.models.db.session import get_db_session
    from preloop.models.models import Instance

    latest_version = data.get("current_version")
    update_available = bool(data.get("update_available")) and is_offered_update(
        latest_version
    )

    try:
        db = next(get_db_session())
        try:
            row = db.query(Instance).first()
            if row is None:
                return
            row.metadata_ = {
                **(row.metadata_ or {}),
                "version_check": {
                    "latest_version": latest_version,
                    "update_available": update_available,
                    "update_url": data.get("update_url"),
                    "changelog_url": data.get("changelog_url"),
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                },
            }
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"Could not persist version check result: {e}")


def get_local_update_status() -> dict:
    """Read the persisted update status for this installation.

    Returns:
        Dict with ``update_available`` (bool), ``latest_version``,
        ``update_url``, ``changelog_url``, ``checked_at`` — all falsy/None
        when telemetry is disabled or no check has completed yet.
    """
    empty = {
        "update_available": False,
        "latest_version": None,
        "update_url": None,
        "changelog_url": None,
        "checked_at": None,
    }
    if is_telemetry_disabled() or is_hosted_instance():
        # Hosted preloop.ai IS the update tracker: never surface a banner.
        return empty
    from preloop.models.db.session import get_db_session
    from preloop.models.models import Instance

    try:
        db = next(get_db_session())
        try:
            row = db.query(Instance).first()
            if row is None or not row.metadata_:
                return empty
            check = row.metadata_.get("version_check") or {}
            status = {**empty, **check}
            # Never trust the persisted boolean: recompute against the
            # installed release so a stale/bogus "latest" (e.g. a hardcoded
            # 1.0.0 from an old tracker deploy) cannot show an update.
            status["update_available"] = is_offered_update(status.get("latest_version"))
            return status
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"Could not read version check status: {e}")
        return empty


async def register_instance() -> None:
    """Register the local instance and send version check.

    Called during application startup. Creates the local instance record
    and sends a version check to preloop.ai in the background.
    """
    logger.info("Registering instance...")

    instance = get_or_create_instance()
    if not instance:
        logger.warning("Could not register instance - database not available")
        return

    logger.info(
        f"Instance registered: {instance.instance_uuid} "
        f"(version={instance.version}, edition={instance.edition})"
    )

    # Send version check in background (don't block startup)
    asyncio.create_task(_background_version_check(instance))


async def _background_version_check(instance: "Instance") -> None:
    """Background task to send initial version check and start periodic checker."""
    global _current_instance

    # Small delay to let the app fully start
    await asyncio.sleep(5)

    _current_instance = instance

    # Send initial version check
    success = await send_version_check(instance)
    if success:
        logger.debug("Initial version check sent successfully")

    # Start periodic version checker
    _start_periodic_checker()


async def _periodic_version_check_loop() -> None:
    """Background loop that checks for updates periodically."""
    global _current_instance

    while True:
        # Wait for the configured interval
        await asyncio.sleep(VERSION_CHECK_INTERVAL)

        if _current_instance is None:
            logger.debug("No instance registered, skipping periodic version check")
            continue

        try:
            success = await send_version_check(_current_instance)
            if success:
                logger.debug("Periodic version check completed")
        except Exception as e:
            logger.warning(f"Periodic version check failed: {type(e).__name__}")


def _start_periodic_checker() -> None:
    """Start the periodic version check background task."""
    global _version_check_task

    if is_telemetry_disabled():
        logger.debug("Periodic version checker disabled (telemetry disabled)")
        return

    if _version_check_task is not None:
        logger.debug("Periodic version checker already running")
        return

    logger.info(
        f"Starting periodic version checker (interval: {VERSION_CHECK_INTERVAL}s)"
    )
    _version_check_task = asyncio.create_task(_periodic_version_check_loop())


def stop_version_checker() -> None:
    """Stop the periodic version checker.

    Called during application shutdown.
    """
    global _version_check_task

    if _version_check_task is not None:
        _version_check_task.cancel()
        _version_check_task = None
        logger.info("Periodic version checker stopped")
