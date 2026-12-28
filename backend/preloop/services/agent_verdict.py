"""Whether Preloop serves a goal: local lookups, checks and the verdict card.

The agent searches three sources that ship with the release and submits a
verdict. The server checks it against its own record of the searches and the
account's live setup, and writes every sentence the person reads. The agent
never writes the card, and its claim to have searched counts for nothing.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.config import PRODUCT_VERSION
from preloop.models.crud import agent_guide, crud_audit_log, flow_conversation
from preloop.services import capabilities as catalogue
from preloop.services import configuration_gating, instance_service, public_issues
from preloop.services.agent_setup import FACTS, Reason, Setup
from preloop.services.console_destinations import Destination, registry
from preloop.services.contribution_publisher import REPOSITORY

LOOKUPS = "lookups"
VERDICTS = "verdicts"
KEEP_LOOKUPS = 20
MAX_VERDICTS = 2
# A not found verdict needs this many different searches over every source.
MIN_LOOKUPS = 2
_CLEAN = re.compile(r"[^\w \-]+")

Served = Literal["fully", "partly", "not_found"]
Scope = Literal["in", "edge", "out"]


class CardAction(BaseModel):
    """A console destination the card offers. The console owns the route."""

    destination: Destination
    label: str
    fields: dict[str, str] = Field(default_factory=dict)
    # The object behind a value, by field, so the form opens with it chosen.
    chosen: dict[str, UUID] = Field(default_factory=dict)


class PublicIssue(BaseModel):
    """An open public issue. The console builds the link from the number."""

    number: int = Field(gt=0)
    title: str = Field(max_length=300)


class Checked(BaseModel):
    """One search the server ran, as it recorded it."""

    query: str
    sources: list[str]
    found: int


class VerdictCard(BaseModel):
    """A verdict as the person reads it. Every sentence is server-written."""

    id: UUID
    served: Served
    scope: Scope
    about: Literal["goal", "gap"]
    headline: str
    sentences: list[str]
    checked: list[Checked]
    pages: list[CardAction]
    actions: list[CardAction]
    issues: list[PublicIssue]
    # The person may ask for a draft of a public issue.
    can_propose: bool


def _query(text: str) -> str:
    """Keep the words of a search, short and without marks or addresses."""
    return " ".join(_CLEAN.sub(" ", text).split())[:60]


def _state(setup: Setup, key: str) -> dict[str, Any]:
    """Describe a capability and what stands in its way for this person."""
    item = catalogue.capabilities()[key]
    return {
        "id": item.id,
        "title": item.title,
        "summary": item.summary,
        **({"exactly": item.exactly} if item.exactly else {}),
        "in_the_way": list(setup.reasons(item)),
        "set_up_at": item.start,
        "open_at": item.open,
    }


def lookup(
    db: Session,
    conversation_id: UUID,
    turn: int,
    args: dict[str, Any],
    setup: Setup,
    titles: Mapping[str, str],
) -> dict[str, Any]:
    """Search the shipped sources and record that the search happened.

    Args:
        db: A session whose transaction this call commits.
        conversation_id: The conversation that asked.
        turn: The admitted turn number.
        args: The validated ``query`` and optional ``in``.
        setup: The person's live setup.
        titles: Operations this person can reach, by id.

    Returns:
        Ids and shipped text only. Nothing from the account but counts.
    """
    sources = args.get("in") or list(catalogue.SOURCES)
    query = args["query"]
    result: dict[str, Any] = {"version": PRODUCT_VERSION}
    hits: list[str] = []
    found = 0
    if "capabilities" in sources:
        hits = catalogue.find_capabilities(query)
        result["capabilities"] = [_state(setup, key) for key in hits]
        if not hits:
            # Other words would only guess at these names one search at a time.
            result["all_capabilities"] = [
                {"id": item.id, "title": item.title}
                for item in catalogue.capabilities().values()
            ]
        found += len(hits)
    nothing = "capabilities" in sources and not hits
    if "documentation" in sources:
        pages = [catalogue.pages()[key] for key in catalogue.find_pages(query)]
        result["documentation"] = [
            {
                "id": page.id,
                "title": page.title,
                "headings": list(page.headings)[:12],
                "text": page.text[:600],
            }
            for page in pages
        ]
        found += len(pages)
    if "operations" in sources:
        keys = catalogue.find_operations(query, titles)
        result["operations"] = [{"id": key, "title": titles[key]} for key in keys]
        found += len(keys)
    limits = catalogue.find_boundaries(query, nothing=nothing)
    result["deliberate_limits"] = [
        {
            "id": key,
            "summary": catalogue.boundaries()[key].summary,
            "nearest": list(catalogue.boundaries()[key].nearest),
        }
        for key in limits
    ]
    result["setup"] = {
        name: "unknown" if count is None else count
        for name, count in setup.counts.items()
    }
    entry = {
        "query": _query(query),
        "in": sorted(sources),
        "found": found,
        # Exists, but something the person can see now stands in the way.
        "blocked": [
            key for key in hits if setup.reasons(catalogue.capabilities()[key])
        ],
        "limits": limits,
        # A limit named only because nothing was found rules nothing out.
        "loose": [] if catalogue.find_boundaries(query) else limits,
    }
    flow_conversation.record_turn_entry(
        db, conversation_id, turn, LOOKUPS, entry, keep=KEEP_LOOKUPS
    )
    return result


def _known(kind: str, ids: list[str], known: Mapping[str, Any]) -> None:
    """Refuse evidence that does not exist in what this release ships."""
    if any(key not in known for key in ids):
        raise ToolError(
            f"Unknown {kind} in the evidence. Use only ids that preloop_lookup "
            "returned."
        )


def _searched(lookups: list[dict[str, Any]]) -> None:
    """Require enough different searches over every source.

    Raises:
        ToolError: The server's own record of this turn does not show them.
    """
    different = {frozenset(entry["query"].lower().split()) for entry in lookups}
    covered = {source for entry in lookups for source in entry["in"]}
    missing = [source for source in catalogue.SOURCES if source not in covered]
    if len(different) < MIN_LOOKUPS or missing:
        raise ToolError(
            f"A not found verdict needs at least {MIN_LOOKUPS} different "
            "lookups in this turn that together cover capabilities, "
            f"documentation and operations. Recorded: {len(different)}."
            + (f" Not searched yet: {', '.join(missing)}." if missing else "")
        )


def _reasons(args: dict[str, Any], setup: Setup, latest: str | None) -> list[Reason]:
    """Return what the live state shows, and refuse a reason it does not.

    Raises:
        ToolError: A claimed reason is not true for this person now.
    """
    live: list[Reason] = []
    for key in args.get("capabilities", []):
        for reason in setup.reasons(catalogue.capabilities()[key]):
            if reason not in live:
                live.append(reason)
    if args["served"] == "not_found" and args["scope"] != "out":
        live.append("not_built")
        if latest:
            live.append("newer_version")
    if args["served"] == "partly":
        # The missing part is named by the agent and judged as its own goal.
        live.append("not_built")
    wrong = [reason for reason in args.get("reasons", []) if reason not in live]
    if wrong:
        raise ToolError(
            f"The live setup does not show {', '.join(wrong)} for this goal. "
            f"It shows: {', '.join(live) or 'nothing in the way'}."
        )
    return live


def _matches(
    db: Session, lookups: list[dict[str, Any]]
) -> tuple[bool, list[dict[str, Any]]]:
    """Search the local copy of the public issue titles. Nothing is sent out.

    Returns:
        Whether there was a copy to search, and the best matches. A copy
        kept from before the switch was turned off is not searched.
    """
    if not public_issues.enabled():
        return False, []
    stored = agent_guide.public_issues(db, REPOSITORY)
    if stored is None:
        return False, []
    return True, catalogue.find_titles(
        [entry["query"] for entry in lookups], stored.issues
    )


def assess(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID,
    conversation_id: UUID,
    turn: int,
    args: dict[str, Any],
    setup: Setup,
    titles: Mapping[str, str],
) -> dict[str, Any]:
    """Check a verdict against the server's own records and store it.

    Args:
        db: A session whose transaction this call commits.
        account_id: The person's account.
        user_id: The person whose goal was judged.
        conversation_id: The conversation it belongs to.
        turn: The admitted turn number.
        args: The verdict, already checked against the tool's schema.
        setup: The person's live setup.
        titles: Operations this person can reach, by id.

    Returns:
        What the card offers. Titles of public issues are for the person only.

    Raises:
        ToolError: The verdict is not supported. The message says what to do.
    """
    served, scope = args["served"], args["scope"]
    chosen = args.get("capabilities", [])
    ruled_out = set(args.get("ruled_out", []))
    _known("capability", chosen, catalogue.capabilities())
    _known("documentation page", args.get("documentation", []), catalogue.pages())
    _known("operation", args.get("operations", []), titles)
    _known("setup fact", args.get("setup", []), FACTS)
    _known(
        "id under ruled_out",
        list(ruled_out),
        {**catalogue.capabilities(), **catalogue.boundaries()},
    )
    usage = flow_conversation.turn_usage(db, conversation_id, turn)
    lookups = usage.get(LOOKUPS, [])
    if len(usage.get(VERDICTS, [])) >= MAX_VERDICTS:
        raise ToolError("This turn already has its limit of verdicts.")
    boundary = args.get("limit")
    if scope == "out":
        if served != "not_found" or boundary not in catalogue.boundaries():
            raise ToolError(
                "Out of scope needs served not_found and the id of one "
                "deliberate limit from preloop_lookup."
            )
    elif boundary is not None:
        raise ToolError("Name a deliberate limit only when the goal is out of scope.")
    if served != "not_found" and not chosen:
        raise ToolError("Name at least one capability that serves the goal.")
    if served == "not_found":
        if chosen:
            raise ToolError(
                "A capability that serves part of the goal makes it partly served."
            )
        if scope != "out":
            # One search that ran into a deliberate limit is its own evidence.
            _searched(lookups)
        found = {key for entry in lookups for key in entry["blocked"]}
        limits = {key for entry in lookups for key in entry["limits"]}
        # What serves the rest of the goal was already judged in this turn.
        ruled_out |= {key for e in usage.get(VERDICTS, []) for key in e["capabilities"]}
        if scope != "out":
            found |= limits - {key for e in lookups for key in e.get("loose", [])}
        elif boundary not in limits:
            raise ToolError(
                "None of your lookups ran into this deliberate limit. Use one "
                "that preloop_lookup returned for this goal."
            )
        open_hits = sorted(found - ruled_out)
        if open_hits:
            raise ToolError(
                "Your lookups found something that may serve this goal once it "
                "is set up or allowed, or a deliberate limit. Use it, or list "
                f"it under ruled_out: {', '.join(open_hits)}."
            )
    update = instance_service.get_local_update_status()
    latest = str(update["latest_version"]) if update["update_available"] else None
    reasons = _reasons(args, setup, latest)
    propose = served == "not_found" and scope != "out"
    searched, matches = _matches(db, lookups) if propose else (False, [])
    entry = {
        "id": str(uuid4()),
        "served": served,
        "scope": scope,
        "about": args.get("about", "goal"),
        "reasons": reasons,
        "capabilities": chosen,
        "documentation": args.get("documentation", []),
        "limit": boundary,
        "checked": [
            {
                "query": item["query"],
                "sources": item["in"],
                "found": item["found"],
            }
            for item in lookups
        ],
        "version": PRODUCT_VERSION,
        "latest": latest,
        "issues_searched": searched,
        "issues": matches,
    }
    flow_conversation.record_turn_entry(
        db, conversation_id, turn, VERDICTS, entry, keep=MAX_VERDICTS
    )
    # Kept so a wrong "not found" can be measured later by its capabilities.
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=user_id,
        action="agent_verdict",
        resource_type="agent_verdict",
        resource_id=str(entry["id"]),
        status="success",
        conversation_id=conversation_id,
        details={
            "served": served,
            "scope": scope,
            "reasons": reasons,
            "capabilities": sorted(
                {*chosen, *ruled_out} & set(catalogue.capabilities())
            ),
            "at": datetime.now(UTC).isoformat(),
        },
    )
    shown = card(entry, setup)
    return {
        "status": "shown",
        "served": served,
        "in_the_way": reasons,
        "offered": [action.destination for action in shown.actions],
        "may_propose_issue": shown.can_propose,
        "similar_public_issues": len(matches),
        "note": (
            "The person sees the verdict card, written by the server. Add what "
            "to do next in one or two sentences. Do not repeat the card."
        ),
    }


def _join(parts: list[str]) -> str:
    """List names in a sentence."""
    if len(parts) < 2:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _product_gap(setup: Setup) -> str:
    """Say which kind of offering has the feature, without any pressure."""
    if configuration_gating._authorizer is not None or setup.plans:
        return "It is not part of your current plan."
    return "It is part of Preloop Enterprise, which this installation does not have."


def _open(
    destination: str,
    setup: Setup,
    label: str | None = None,
    preset: str | None = None,
) -> list[CardAction]:
    """Offer a destination only if this person may open it."""
    if not setup.opens(destination):
        return []
    made = setup.preset(preset) if preset else None
    return [
        CardAction(
            destination=destination,
            label=label or f"Open {registry()[destination].label}",
            fields={"preset": made.name} if made else {},
            chosen={"preset": UUID(str(made.id))} if made else {},
        )
    ]


def card(entry: dict[str, Any], setup: Setup) -> VerdictCard:
    """Write the card of a stored verdict from a fixed table of offers.

    Args:
        entry: A verdict the server stored.
        setup: The person's setup now, so an offer they lost disappears.

    Returns:
        The card. No text in it comes from the agent.
    """
    served, scope, reasons = entry["served"], entry["scope"], entry["reasons"]
    chosen = [
        catalogue.capabilities()[key]
        for key in entry["capabilities"]
        if key in catalogue.capabilities()
    ]
    names = _join([item.title for item in chosen])
    sentences: list[str] = []
    actions: list[CardAction] = []
    issues: list[dict[str, Any]] = []
    propose = False
    gap = entry["about"] == "gap"
    if scope == "out":
        limit = catalogue.boundaries()[entry["limit"]]
        nearest = [catalogue.capabilities()[key] for key in limit.nearest]
        headline = "Preloop is not meant for this"
        sentences = [
            limit.summary,
            f"The nearest thing it does: {_join([i.title for i in nearest])}.",
        ]
        for item in nearest[:1]:
            actions += _open(item.open, setup) if item.open else []
    elif served == "not_found":
        # The switch counts now, also for a verdict stored before it changed.
        searched = bool(entry["issues_searched"]) and public_issues.enabled()
        issues = entry["issues"] if searched else []
        part = "the missing part" if gap else "this"
        headline = f"I could not find {part} in Preloop {entry['version']}"
        if entry["latest"]:
            sentences.append(
                f"You run {entry['version']}. The latest is {entry['latest']}. "
                "This may exist there."
            )
        if scope == "edge":
            sentences.append("It is near the edge of what Preloop is for.")
        if issues:
            sentences.append("Someone may have asked for it already. See below.")
        elif searched:
            sentences.append("No open public issue asks for the same thing.")
        else:
            sentences.append(
                "The list of public issues is not loaded here, so I cannot offer "
                "to draft one."
            )
        propose = searched
        actions += _open("page.documentation", setup, "Search the documentation")
    else:
        whole = served == "fully"
        ready = not set(reasons) - {"not_built"}
        headline = (
            ("Preloop does this" if whole else "Preloop does part of this")
            if ready
            else ("Preloop can do this" if whole else "Preloop can do part of this")
        )
        sentences.append(f"Covered by: {names}.")
        if "other_plan" in reasons:
            sentences.append(_product_gap(setup))
            if setup.plans:
                actions += _open("page.settings.plan", setup, "See your plan")
        if "no_permission" in reasons:
            sentences.append(
                "Your role does not allow it. An account administrator can do it "
                "or give you access."
            )
            actions += _open("page.settings.access", setup, "See your access")
        if "not_set_up" in reasons:
            sentences.append("It is not set up in this account yet.")
        if not whole:
            sentences.append("One part is missing. The answer names it.")
        if "other_plan" not in reasons and "no_permission" not in reasons:
            for item in chosen[:2]:
                unset = "not_set_up" in setup.reasons(item)
                # The form that builds it, unless that form is what sets up
                # the account and the account has it already.
                build = item.setup is None or FACTS[item.setup].destination != (
                    item.start
                )
                target = item.start if item.start and (unset or build) else item.open
                if target:
                    preset = item.preset if target == item.start else None
                    actions += [
                        action
                        for action in _open(target, setup, preset=preset)
                        if action.destination not in {a.destination for a in actions}
                    ]
    return VerdictCard(
        id=UUID(entry["id"]),
        served=served,
        scope=scope,
        about=entry["about"],
        headline=headline,
        sentences=sentences,
        checked=[Checked(**item) for item in entry["checked"]],
        pages=[
            CardAction(
                destination="page.documentation",
                label=catalogue.pages()[key].title,
                fields={"page": key},
            )
            for key in entry["documentation"][:3]
            if key in catalogue.pages()
        ],
        actions=actions,
        issues=[PublicIssue(**item) for item in issues],
        can_propose=propose,
    )


def may_propose(db: Session, conversation_id: UUID) -> bool:
    """Whether a checked verdict in this conversation allows a public draft."""
    return public_issues.enabled() and any(
        entry["served"] == "not_found"
        and entry["scope"] in {"in", "edge"}
        and entry["issues_searched"]
        for entry in flow_conversation.recorded(db, conversation_id, VERDICTS, keep=10)
    )
