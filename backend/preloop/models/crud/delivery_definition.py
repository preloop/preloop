"""Account delivery definitions and their scoped source selectors."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal, get_args

from sqlalchemy import String, func, select

from preloop.models import models
from preloop.models.crud import briefing_inventory, overview_pulse
from preloop.models.crud.approval_workflow import MEMBER_RULE
from preloop.models.crud.console_briefing import Read, StalePageError
from preloop.models.crud.tracker import visible_projects

Kind = Literal["merge", "issue", "tool", "session", "artifact", "approval"]
DEFAULTS = [{"kind": "merge"}, {"kind": "issue"}]
STATIC = {
    "merge": {"pull_request": "Pull requests", "merge_request": "Merge requests"},
    "artifact": {
        key: key.replace("_", " ").capitalize()
        for key in overview_pulse.PUBLISHED_ARTIFACT_KINDS
    },
}
ALL = {"merge": "All pull and merge requests", "issue": "All visible projects"}


@dataclass
class Definition:
    """One snapshot, safe for the current membership."""

    revision: int
    rules: list[dict[str, Any]]
    available: list[str]
    can_manage: bool


def allowed(read: Read) -> list[str]:
    """Intersect each event stream with permission to read its selectors."""
    rights = read.rights
    checks = {
        "merge": "flows" in rights and read.owner is None,
        "issue": {"projects", "issues"} <= rights and read.owner is None,
        "tool": {"tools", "audit"} <= rights and read.owner is None,
        "session": {"agents", "sessions"} <= rights,
        "artifact": "sessions" in rights,
        "approval": read.inbox.view_approvals,
    }
    return [kind for kind in get_args(Kind) if checks[kind]]


def _selectors(read: Read, kind: str) -> Any:
    """Project only a stable key and the display name for each choice."""
    if kind == "issue":
        project = models.Project
        return (
            visible_projects(read.db, read.account)
            .with_entities(
                project.id.cast(String).label("target"),
                func.coalesce(project.slug, project.name).label("label"),
            )
            .statement.subquery()
        )
    if kind == "session":
        agent = models.ManagedAgent
        return (
            select(
                agent.id.cast(String).label("target"), agent.display_name.label("label")
            )
            .where(read.agents())
            .subquery()
        )
    if kind == "approval":
        workflow = models.ApprovalWorkflow
        return (
            select(
                workflow.id.cast(String).label("target"), workflow.name.label("label")
            )
            .where(
                workflow.account_id == read.account,
                workflow.workflow_type != MEMBER_RULE,
            )
            .subquery()
        )
    # The audit contract records the exposed name, including any tool prefix.
    tools = briefing_inventory.enabled_tools(read).subquery()
    return (
        select(
            func.encode(
                func.sha256(func.convert_to(tools.c.name, "UTF8")), "hex"
            ).label("target"),
            tools.c.name.label("label"),
        )
        .where(tools.c.name.op("~")("^[a-zA-Z0-9._:-]{1,255}$"))
        .distinct()
        .subquery()
    )


def options(read: Read, kind: Kind, search: str, offset: int, *, count: bool) -> Any:
    """Use one predicate for the independent count and the ordered page."""
    if kind not in allowed(read) or "manage_delivery" not in read.rights:
        raise PermissionError
    if kind in STATIC:
        choices = [
            {"target": key, "label": name}
            for key, name in STATIC[kind].items()
            if search.casefold() in name.casefold()
        ]
        return len(choices) if count else choices[offset : offset + 50]
    source = _selectors(read, kind)
    match = func.lower(source.c.label).contains(search.lower(), autoescape=True)
    if count:
        return read.db.scalar(select(func.count()).select_from(source).where(match))
    query = (
        select(source)
        .where(match)
        .order_by(func.lower(source.c.label), source.c.target)
        .offset(offset)
        .limit(50)
    )
    return [dict(row) for row in read.db.execute(query).mappings()]


def resolve(read: Read, revision: int, rules: list[dict[str, Any]]) -> Definition:
    """Resolve selectors in batches. Never return inaccessible names or ids."""
    available = allowed(read)
    targets: dict[str, set[str]] = defaultdict(set)
    for rule in rules:
        kind = rule["kind"]
        if kind in available and rule.get("target"):
            targets[kind].add(rule["target"])
    labels = {}
    for kind, keys in targets.items():
        if kind in STATIC:
            labels[kind] = STATIC[kind]
        else:
            source = _selectors(read, kind)
            labels[kind] = {
                target: label
                for target, label in read.db.execute(
                    select(source).where(source.c.target.in_(keys))
                )
            }
    rows: list[dict[str, Any]] = []
    restricted = False
    for rule in rules:
        kind, key = rule["kind"], rule.get("target")
        if kind not in available:
            restricted = True
            rows.append({"available": False})
            continue
        label = ALL.get(kind) if key is None else labels.get(kind, {}).get(key)
        rows.append(
            {
                "kind": kind,
                "target": key if label else None,
                "label": label,
                "available": bool(label),
            }
        )
    return Definition(
        revision, rows, available, not restricted and "manage_delivery" in read.rights
    )


def current(read: Read, *, lock: bool = False) -> Definition:
    """Serialize even competing first saves by locking the parent account."""
    if lock:
        read.db.execute(
            select(models.Account.id)
            .where(models.Account.id == read.account)
            .with_for_update()
        ).scalar_one()
    table = models.DeliveryDefinition
    row = read.db.execute(
        select(table.revision, table.rules).where(table.account_id == read.account)
    ).one_or_none()
    return resolve(read, row.revision if row else 0, row.rules if row else DEFAULTS)


def review(
    read: Read, revision: int, rules: list[dict[str, Any]], *, save: bool
) -> tuple[Definition, Definition]:
    """Validate the entire replacement under current access before saving."""
    if "manage_delivery" not in read.rights:
        raise PermissionError
    original = current(read, lock=save)
    if not original.can_manage:
        raise PermissionError
    if original.revision != revision:
        raise StalePageError
    draft = resolve(read, revision + int(save), rules)
    keys = {(r["kind"], r.get("target")) for r in rules}
    if (
        len(keys) != len(rules)
        or any(not r["available"] for r in draft.rules)
        or any(key and (kind, None) in keys for kind, key in keys)
    ):
        raise ValueError("Choose distinct, available sources.")
    if save:
        table = models.DeliveryDefinition
        row = read.db.scalar(select(table).where(table.account_id == read.account))
        if row is None:
            row = table(account_id=read.account)
            read.db.add(row)
        row.revision = draft.revision
        row.rules = rules
        row.updated_by = read.user.id
        read.db.commit()
    return original, draft
