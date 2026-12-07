"""Public installers.

CLI scripts install the latest published release. The OSS script pins this
instance. An explicit ``?version=`` redirects to that release asset.
"""

import logging
import os
import re
import shlex
from importlib.resources import files
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import (
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.config import SERVER_VERSION, settings
from preloop.installer import RELEASE_VERSION, render_installer
from preloop.models.crud import crud_audit_log
from preloop.models.db.session import get_db_session
from preloop.services import cli_manifest
from preloop.utils import get_client_ip_optional

router = APIRouter(include_in_schema=False)
logger = logging.getLogger(__name__)
_RELEASE_DOWNLOAD_URL = "https://github.com/preloop/preloop/releases/download/"
_ASSETS = {
    "/install/cli": ("cli", "install-cli.sh"),
    "/install/cli.ps1": ("cli_ps1", "install-cli.ps1"),
    "/install/oss": ("oss", "install-oss.sh"),
}


@router.get("/install/cli")
@router.get("/install/cli.ps1")
@router.get("/install/oss")
def get_installer(
    request: Request, version: str = "", db: Session = Depends(get_db_session)
) -> Response:
    """Serve the instance default or redirect an explicit pin to its release asset."""
    script, name = _ASSETS[request.scope["route"].path]
    if len(version) > 255 or (version and not RELEASE_VERSION.fullmatch(version)):
        raise HTTPException(400, "Installer version must be semantic versioning")

    if settings.installer_audit_account_id:
        try:
            crud_audit_log.log_action(
                db,
                account_id=settings.installer_audit_account_id,
                action="installer_download",
                resource_type="installer_script",
                resource_id=script,
                status="success",
                ip_address=get_client_ip_optional(request),
                user_agent=request.headers.get("user-agent"),
                details={
                    "path": request.url.path,
                    "requested_version": version or None,
                    "referer": request.headers.get("referer"),
                    **{
                        key: request.query_params.get(key)
                        for key in (
                            "source",
                            "ref",
                            "utm_source",
                            "utm_medium",
                            "utm_campaign",
                        )
                    },
                },
            )
        except SQLAlchemyError:
            logger.error("Failed to record installer download")
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if version:
        tag = quote(f"v{version}", safe="")
        return RedirectResponse(
            _RELEASE_DOWNLOAD_URL + f"{tag}/{name}",
            status_code=302,
            headers=headers,
        )
    template = files("preloop").joinpath("static", "installers", name)
    content = template.read_text(encoding="utf-8")
    # The CLI is the latest published release. Only the OSS bundle is pinned
    # to this instance; the server version does not choose the CLI.
    if script == "oss":
        content = render_installer(name, content, SERVER_VERSION)
    if script == "cli":
        instance_url = (os.getenv("PRELOOP_URL") or str(request.base_url)).rstrip("/")
        # Include only a public HTTP origin and optional deployment prefix.
        # Neither credentials nor query parameters belong in a public download.
        if not re.fullmatch(
            r"https?://(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])"
            r"(?::[0-9]+)?(?:/[A-Za-z0-9._~/%-]*)?",
            instance_url,
        ):
            raise HTTPException(400, "Invalid instance URL")
        content = content.replace(
            "installer_instance_url=''",
            f"installer_instance_url={shlex.quote(instance_url)}",
            1,
        )
    return PlainTextResponse(content, headers=headers)


@router.get("/install/cli-manifest.json")
def get_cli_manifest() -> Response:
    """The CLI manifest this instance pins: version, URLs and SHA-256 hashes.

    Public, for documentation and for verifying a download by hand. Devices
    use the same content at ``/api/v1/claude-org/devices/cli-manifest``.

    Returns:
        The manifest JSON.

    Raises:
        HTTPException: 404 when the build has no manifest (a development
            build) or the operator's override does not validate.
    """
    manifest = cli_manifest.load()
    if manifest is None:
        raise HTTPException(404, "This instance does not pin a CLI release")
    return JSONResponse(
        manifest,
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )
