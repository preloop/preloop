"""Read-only gateway samples for the exact tool list in a pending proposal."""

from datetime import UTC, datetime, timedelta
from typing import Any
from types import SimpleNamespace

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import access_samples, crud_account, crud_flow_execution
from preloop.schemas.flow_change import VerifiedProposal
from preloop.services.effective_access import (
    HISTORY_DAYS,
    MAX_SAMPLES,
    resolve_flow_subject,
    choose_samples,
    PreviewNotFoundError,
    preview_access,
)
from preloop.utils.permissions import user_holds_permission


def proposal_samples(
    db: Session, user: models.User, flow: models.Flow, doc: VerifiedProposal
) -> list[dict[str, Any]]:
    """Preview retained calls and a removed tool as the target flow's run.

    Args:
        db: Request session.
        user: Human reviewer.
        flow: Current visible target.
        doc: Verified document matching the target revision.

    Returns:
        Up to five decisions without call arguments or credentials. An empty
        result means the sign-in or tool could not be established.
    """
    from preloop.api.endpoints.effective_access import _view

    if not user_holds_permission(db, user, "edit_flows"):
        return []
    account = crud_account.get(db, id=user.account_id)
    if not account:
        return []
    change = next((x for x in doc.diff if x.field == "allowed_mcp_tools"), None)
    if not change:
        return []
    from preloop.services.dynamic_fastmcp import BUILTIN_SERVER_NAME, BUILTIN_TOOLS
    from preloop.services.mcp_tool_collisions import exposed_tool_name
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    def identities(grants: list[dict[str, Any]]) -> set[tuple[str, str]]:
        return {
            (str(grant.get("server_id") or "builtin"), name)
            for grant in grants
            if (name := grant.get("tool_name") or grant.get("name"))
        }

    before = identities(change.before)
    after = identities(change.after)
    inventory: list[Any] = [
        SimpleNamespace(
            server_id=None,
            server_name=BUILTIN_SERVER_NAME,
            tool_prefix=None,
            tool_name=name,
            read_only=BUILTIN_TOOL_ANNOTATIONS.get(name, {}).get("readOnlyHint")
            is True,
        )
        for name in sorted(t["name"] for t in BUILTIN_TOOLS)
        if ("builtin", name) in before
    ]

    def granted(tool: Any, grants: set[tuple[str, str]]) -> bool:
        server = str(tool.server_id or "builtin")
        exposed = exposed_tool_name(tool.tool_prefix, tool.tool_name)
        return (server, tool.tool_name) in grants or (server, exposed) in grants

    if any(server != "builtin" for server, _ in before):
        inventory.extend(
            t
            for t in access_samples.inventory(db, user.account_id)
            if granted(t, before)
        )
    since = datetime.now(UTC) - timedelta(days=HISTORY_DAYS)
    principals = crud_flow_execution.recent_ids(
        db, account_id=user.account_id, flow_id=flow.id, since=since
    )
    recent = access_samples.recent_calls(
        db, user.account_id, principals, since, principal_type="flow_execution"
    )
    rules = access_samples.rule_targets(db, user.account_id)
    scope = resolve_flow_subject(
        db, account, flow, changes={field.field: field.after for field in doc.diff}
    )
    if scope is None:
        return []
    picks = choose_samples(recent, rules, inventory, lambda t: granted(t, after))
    # Keep one excluded call even when recent retained calls fill all five slots.
    outside = next((t for t in inventory if not granted(t, after)), None)
    if outside is not None and all(granted(t, after) for t, _ in picks):
        picks = picks[: MAX_SAMPLES - 1] + [(outside, "outside")]
    samples = []
    for tool, reason in picks:
        name = tool.tool_name
        tool_id = f"{tool.server_id or 'builtin'}/{name}"
        try:
            result = preview_access(
                db,
                account_id=user.account_id,
                subject_kind="flow",
                subject_id=str(flow.id),
                tool_id=tool_id,
                arguments={},
                arguments_known=False,
                flow=scope,
            )
        except (PreviewNotFoundError, ValueError):
            continue
        samples.append(
            dict(
                tool_id=tool_id,
                tool_name=name,
                server_name=tool.server_name if tool.server_id else "Preloop",
                reason=reason,
                read_only=tool.read_only,
                preview=_view(db, user, result).model_dump(mode="json"),
            )
        )
    return samples
