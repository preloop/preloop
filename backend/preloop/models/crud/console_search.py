"""Names and short, non-sensitive facts for the console's Find dialog."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, case, func, literal_column, or_, select
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models.crud.member_display import member_label, INTERNAL_USERNAME
from preloop.models import models
from preloop.models.crud.flow_execution import RunGroupFilter, run_filter_clauses
from preloop.models.crud.flow_list import listing_scope
from preloop.models.models.flow_execution import TRIGGER_SUBJECT_KEY
from preloop.plugins import account_hooks

Kind = Literal["agent", "flow", "server", "model", "person", "run", "pull_request"]
PER_KIND = 8
#: Newest runs whose subject Find reads. The subject is part of the stored
#: trigger, which has no index, so this bound keeps a keystroke cheap. Older
#: runs are found by run id or by pull request, which have one.
RECENT_RUNS = 1000
#: Matching runs read to list the pull requests they worked on.
_MATCHED_RUNS = 200
_PULL_REQUEST_URL = r"/(pull|pulls|merge_requests|pull-requests|pullrequest)/[0-9]+"


@dataclass(frozen=True)
class NameMatch:
    """A destination in this account. The client owns the route."""

    kind: Kind
    id: UUID
    label: str
    detail: str
    #: Runs and pull requests: when the (newest) run started and its status.
    at: datetime | None = None
    state: str | None = None
    #: Pull requests: the words that list its runs in Runs.
    runs: str | None = None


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
        if kind == "server":
            from .server_access import visible_sql

            scope = scope & visible_sql(model, user)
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
        label = member_label(member)
        people = (
            select(
                member.id,
                label,
                case(
                    (
                        ~person.username.regexp_match(INTERNAL_USERNAME, flags="i"),
                        person.username,
                    )
                ),
            )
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


def _run_ids(query: str) -> tuple[UUID, UUID] | None:
    """Read a pasted run id, or its first eight or more characters, as a range."""
    digits = query.replace("-", "")
    if not re.fullmatch(r"[0-9a-f]{8,32}", digits):
        return None
    return UUID(digits.ljust(32, "0")), UUID(digits.ljust(32, "f"))


def find_runs(
    db: Session, scope: RunGroupFilter, kinds: set[Kind], query: str
) -> list[NameMatch]:
    """Find runs, and the pull requests they worked on, by what started them.

    A run matches by its subject (repository, number, title, event, commit and
    link) or by its id. The name of its flow is left out: that is the flow's
    own result.

    Args:
        db: Request session.
        scope: What the caller may see in Runs, from ``build_run_filter``.
        kinds: ``run``, ``pull_request`` or both; other kinds are ignored.
        query: Plain words from Find.

    Returns:
        Up to eight results per kind, newest first.
    """
    words = normalize_query(query).split()
    if not words or not kinds & {"run", "pull_request"}:
        return []
    run, flow = models.FlowExecution, models.Flow
    visible = and_(*run_filter_clauses(scope))
    # The stored trigger can be large: take the subject out of it once.
    readable = (
        select(
            run.id,
            run.start_time,
            run.status,
            flow.name.label("flow"),
            run.trigger_event_details[TRIGGER_SUBJECT_KEY].label("subject"),
        )
        .join(flow, flow.id == run.flow_id)
        .where(visible)
    )
    recent = (
        readable.order_by(run.start_time.desc(), run.id.desc())
        .limit(RECENT_RUNS)
        .subquery()
    )
    text, title, url = (
        recent.c.subject[key].astext for key in ("text", "title", "url")
    )
    pull = case((url.op("~")(_PULL_REQUEST_URL), "pr mr"), else_=None)
    searched = normalized(func.concat_ws(" ", text, title, url, pull))
    found = {
        row.id: row
        for row in db.execute(
            select(recent)
            .where(*(matches_word(searched, word) for word in words))
            .order_by(recent.c.start_time.desc(), recent.c.id.desc())
            .limit(_MATCHED_RUNS)
        )
    }

    def add(condition: Any) -> None:
        rows = readable.where(condition).order_by(run.start_time.desc(), run.id.desc())
        for row in db.execute(rows.limit(PER_KIND)):
            found.setdefault(row.id, row)

    if bounds := _run_ids("".join(words)):
        add(run.id.between(*bounds))
    if numbers := [word for word in words if re.fullmatch(r"[#!]?[0-9]+", word)]:
        # Older runs, through the index of the pull requests runs worked on.
        worked = models.IssueCostExecution
        others = [w for w in words if w not in numbers and w not in ("pr", "mr")]
        add(
            run.id.in_(
                select(worked.execution_id)
                .where(
                    worked.account_id == scope.account_id,
                    worked.pr_key.is_not(None),
                    *(worked.pr_key.endswith("/" + n.lstrip("#!")) for n in numbers),
                    *(
                        func.lower(worked.pr_key).contains(w, autoescape=True)
                        for w in others
                    ),
                )
                .order_by(worked.start_time.desc())
                .limit(_MATCHED_RUNS)
            )
        )
    rows = sorted(
        found.values(), key=lambda row: (row.start_time, row.id), reverse=True
    )
    result: list[NameMatch] = []
    if "pull_request" in kinds:
        pulls: dict[str, NameMatch] = {}
        for row in rows:
            fact = row.subject or {}
            number = fact.get("reference")
            name = " ".join(part for part in (fact.get("repo"), number) if part)
            if (
                name in pulls
                or not number
                or not re.search(_PULL_REQUEST_URL, fact.get("url") or "")
            ):
                continue
            pulls[name] = NameMatch(
                "pull_request",
                row.id,
                name,
                fact.get("title") or "",
                at=row.start_time,
                runs=name,
            )
        result += list(pulls.values())[:PER_KIND]
    if "run" in kinds:
        result += [
            NameMatch(
                "run",
                row.id,
                (row.subject or {}).get("text") or row.flow,
                row.flow,
                at=row.start_time,
                state=row.status,
            )
            for row in rows[:PER_KIND]
        ]
    return result
