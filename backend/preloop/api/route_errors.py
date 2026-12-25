"""Public error codes shared by both generations of the approval API."""

from starlette.exceptions import HTTPException


def route_error_code(path: str, exc: HTTPException) -> str | None:
    """Distinguish routing failures while preserving the original detail type."""
    if not isinstance(exc.detail, str):
        return None
    route_path = path.startswith(
        ("/api/v1/approval-routes", "/api/v1/approval-workflows")
    )
    if (
        not route_path
        and "approval route" not in exc.detail.lower()
        and not (
            "route" in exc.detail.lower()
            and path.startswith(("/api/v1/console/rules/", "/api/v1/chat/"))
        )
    ):
        return None
    if exc.status_code == 404 or exc.detail.startswith("Approval route not found"):
        return "approval_route_not_found"
    if exc.status_code == 403:
        return "approval_route_forbidden"
    if exc.detail.startswith("Approval route with name"):
        return "approval_route_duplicate"
    if exc.detail in {
        "This route has no active Slack webhook",
        "Approval route has no webhook configured",
    }:
        return "approval_webhook_missing"
    if exc.status_code == 409 or exc.detail.startswith("Conflicting approval route"):
        return "approval_route_conflict"
    if exc.status_code >= 500:
        return "approval_route_failed"
    return "approval_route_invalid"
