"""Names and short, non-sensitive facts for the console's Find dialog."""

import unicodedata
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import case, func, literal_column, or_, select
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models import models
from preloop.models.crud.flow_list import listing_scope
from preloop.plugins import account_hooks

Kind = Literal["agent", "flow", "server", "model", "person"]
PER_KIND = 8


@dataclass(frozen=True)
class NameMatch:
    """A destination in this account. The client owns the route."""

    kind: Kind
    id: UUID
    label: str
    detail: str


def normalize_query(query: str) -> str:
    """Fold compatibility characters, case and whitespace before matching."""
    return " ".join(unicodedata.normalize("NFKC", query).lower().split())


def normalized(name: Any) -> Any:
    """Use the same compatibility and whitespace normalization as Find."""
    return func.lower(
        func.btrim(
            func.regexp_replace(
                func.normalize(name, literal_column("NFKC")), r"\s+", " ", "g"
            )
        )
    )


def matches_word(label: Any, word: str) -> Any:
    """A short alphanumeric query must start a word, as in the dialog."""
    if len(word) <= 3 and word.isalnum():
        return label.op("~")(r"(^|[^[:alnum:]])" + word)
    return label.contains(word, autoescape=True)


def find_names(
    db: Session,
    user: models.User,
    kinds: set[Kind],
    query: str,
) -> list[NameMatch]:
    """Find authorized names without searching prompts, URLs or credentials.

    Args:
        db: Request session.
        user: Effective account membership.
        kinds: Already authorized collections.
        query: Plain words from Find.

    Returns:
        Up to eight visible results per kind, with exact matches first.
    """
    text = normalize_query(query)
    if not text:
        return []
    matches: list[NameMatch] = []

    def order(name: Any) -> Any:
        return case(
            (name == text, 0),
            (name.istartswith(text, autoescape=True), 1),
            else_=2,
        )

    def resources(kind: Kind, model: Any, name: Any, fact: Any, resource: str) -> None:
        if kind not in kinds:
            return
        scope = (
            listing_scope(db, user.account_id, include_shared=True)
            if kind == "flow"
            else model.account_id == user.account_id
        )
        label = normalized(name)
        statement = (
            select(model)
            .options(lazyload("*"), load_only(model.id, model.account_id, name, fact))
            .where(
                scope,
                *(matches_word(label, word) for word in text.split()),
            )
            .order_by(order(label), label, model.id)
        )
        # Resource rules are evaluated on candidates, before the visible limit.
        # Read another batch only when the authorizer removed rows.
        offset = 0
        remaining = PER_KIND
        while remaining:
            rows = db.scalars(statement.limit(PER_KIND).offset(offset)).all()
            visible = account_hooks.filter_viewable(db, user, resource, rows)
            for row in visible[:remaining]:
                detail = getattr(row, fact.key)
                if kind == "flow":
                    detail = "Enabled" if detail else "Paused"
                matches.append(NameMatch(kind, row.id, getattr(row, name.key), detail))
                remaining -= 1
            if len(rows) < PER_KIND:
                break
            offset += PER_KIND

    agent = models.ManagedAgent
    resources(
        "agent",
        agent,
        agent.display_name,
        agent.agent_kind,
        account_hooks.VISIBLE_MANAGED_AGENT,
    )
    flow = models.Flow
    resources(
        "flow",
        flow,
        flow.name,
        flow.is_enabled,
        account_hooks.VISIBLE_FLOW,
    )
    server = models.MCPServer
    resources(
        "server",
        server,
        server.name,
        server.transport,
        account_hooks.VISIBLE_MCP_SERVER,
    )
    model = models.AIModel
    resources(
        "model", model, model.name, model.provider_name, account_hooks.VISIBLE_AI_MODEL
    )
    if "person" in kinds:
        member, person = models.User, models.Person
        label = func.coalesce(func.nullif(person.full_name, ""), person.username)
        people = (
            select(member.id, label, person.username)
            .join(person, person.id == member.person_id)
            .where(
                member.account_id == user.account_id,
                member.membership_kind == "direct",
                member.is_active.is_(True),
                person.identity_status != "quarantined",
                *(
                    or_(
                        matches_word(normalized(label), word),
                        matches_word(normalized(person.username), word),
                    )
                    for word in text.split()
                ),
            )
            .order_by(order(normalized(label)), label, member.id)
            .limit(PER_KIND)
        )
        for member_id, display, username in db.execute(people):
            matches.append(
                NameMatch("person", member_id, display, username or "Member")
            )
    return matches
