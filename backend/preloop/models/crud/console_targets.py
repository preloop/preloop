"""Read and validate the same account-owned resources for setup and resume."""

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models import models
from .server_access import visible_sql
from preloop.models.crud.console_setup import _review_flows
from preloop.plugins import account_hooks

PAGE_SIZE = 50
# The key is persisted. The label and name always come from the current read.
TARGETS = {
    "approve": ("server_id", "Server", "view_mcp_servers"),
    "review": ("flow_id", "Review flow", "view_flows"),
    "automate": ("flow_id", "Flow", "view_flows"),
    "govern": ("extension_id", "Reported item", "view_agents"),
}


def _query(user: models.User, choice: str) -> tuple[Any, Any, Any, str | None]:
    """Build the base selection for both the picker and single-ID lookups."""
    account_id = user.account_id
    if choice == "approve":
        server = models.MCPServer
        query: Any = select(server).where(
            server.account_id == account_id,
            server.status != "disabled",
            visible_sql(server, user),
        )
        return query, server, server.name, account_hooks.VISIBLE_MCP_SERVER
    if choice == "govern":
        item = models.DiscoveredExtension
        query = select(item).where(
            item.account_id == account_id, item.present.is_(True)
        )
        return query, item, item.extension_id, None
    flow = models.Flow
    query = select(flow).where(
        flow.account_id == account_id,
        flow.is_preset.is_(False),
        flow.builtin_agent.is_(False),
        flow.retired_at.is_(None),
    )
    if choice == "review":
        query = query.where(flow.id.in_(_review_flows(account_id)))
    return query, flow, flow.name, account_hooks.VISIBLE_FLOW


def initial_resource(db: Session, user: models.User, choice: str) -> tuple[Any, bool]:
    """Reuse only an unambiguous readable resource. Leave empty setup actionable."""
    query, _, _, kind = _query(user, choice)
    rows = db.scalars(query.options(lazyload("*")).limit(2)).all()
    if not rows:
        return None, False
    if len(rows) > 1 or (
        kind and not account_hooks.filter_viewable(db, user, kind, rows)
    ):
        return None, True
    return rows[0], False


def lookup(db: Session, user: models.User, choice: str, refs: dict[str, str]) -> Any:
    """Resolve a saved reference again, including resource-level authorization."""
    key = TARGETS[choice][0]
    if set(refs) != {key}:
        return None
    try:
        target_id = UUID(refs[key])
    except (ValueError, TypeError, AttributeError):
        return None
    query, model, _, kind = _query(user, choice)
    row = db.scalar(query.where(model.id == target_id).options(lazyload("*")))
    if row is None or (
        kind and not account_hooks.filter_viewable(db, user, kind, [row])
    ):
        return None
    return row


def describe(row: Any) -> dict[str, str]:
    """Expose the display identity only, without settings, tokens or paths."""
    if isinstance(row, models.DiscoveredExtension):
        name = f"{row.extension_id} · {row.extension_kind} · {row.agent_kind}"
        if row.version:
            name += f" · {row.version}"
    else:
        name = row.name
    return {"id": str(row.id), "name": name}


def page(
    db: Session, user: models.User, choice: str, q: str, offset: int
) -> dict[str, Any]:
    """Search the authorized inventory, counting independently of the page."""
    query, model, name, kind = _query(user, choice)
    if q.strip():
        query = query.where(name.icontains(q.strip(), autoescape=True))
    fields = [model.id, model.account_id, name]
    if choice == "govern":
        fields.extend([model.agent_kind, model.extension_kind, model.version])
    query = query.options(lazyload("*"), load_only(*fields))
    if kind and account_hooks.get_authorizer() is not None:
        # A plugin may apply a per-object decision. Never count denied rows.
        allowed: list[UUID] = []
        for batch in db.scalars(
            query.execution_options(yield_per=PAGE_SIZE)
        ).partitions():
            allowed.extend(
                row.id for row in account_hooks.filter_viewable(db, user, kind, batch)
            )
        query = query.where(model.id.in_(allowed))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(name, model.id).offset(offset).limit(PAGE_SIZE))
    return {"items": [describe(row) for row in rows], "total": total}
