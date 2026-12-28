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
from preloop.services import (
    configuration_gating,
    instance_service,
    public_issues,
    server_switches,
)
from preloop.services.agent_plans import Typed
from preloop.services.agent_setup import FACTS, Reason, Setup
from preloop.services.console_destinations import Destination, registry
from preloop.services.contribution_publisher import REPOSITORY

LOOKUPS = "lookups"
VERDICTS = "verdicts"
KEEP_LOOKUPS = 20
MAX_VERDICTS = 2
# The pages of one search whose feature has to be answered for.
TOP_PAGES = 3
# Before anything is called missing: this many different searches, together
# over every source.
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
    # Something is missing and there is no list to search: link the tracker.
    open_tracker: bool = False


def _query(text: str) -> str:
    """Keep the words of a search, short and without marks or addresses."""
    return " ".join(_CLEAN.sub(" ", text).split())[:60]


def state_of(setup: Setup, key: str) -> dict[str, Any]:
    """Describe a feature and what stands in its way for this person.

    A switch is mentioned only while it keeps the feature off.
    """
    item = catalogue.capabilities()[key]
    off = setup.switched_off(item)
    return {
        "id": item.id,
        "title": item.title,
        "summary": item.summary,
        **({"exactly": item.exactly} if item.exactly else {}),
        "in_the_way": list(setup.reasons(item)),
        **({"switched_off": off} if off else {}),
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
        result["capabilities"] = [state_of(setup, key) for key in hits]
        if not hits:
            # Other words would only guess at these names one search at a time.
            result["all_capabilities"] = [
                {"id": item.id, "title": item.title}
                for item in catalogue.capabilities().values()
            ]
        found += len(hits)
    nothing = "capabilities" in sources and not hits
    # What this search found and a verdict has to use or rule out.
    answer_for = [key for key in hits if key in catalogue.certain(query)]
    if "documentation" in sources:
        pages = [catalogue.pages()[key] for key in catalogue.find_pages(query)]
        # A page can describe a feature that the names alone did not match.
        described = catalogue.documented_parts(p.id for p in pages[:TOP_PAGES])
        answer_for += [key for key in described if key not in answer_for]
        shown = [key for key in described if key not in hits]
        if shown:
            result["described_in_documentation"] = [state_of(setup, k) for k in shown]
        result["documentation"] = [
            {
                "id": page.id,
                "title": page.title,
                "headings": list(page.headings)[:12],
                "text": server_switches.excerpt(page.text[:600], setup.switches),
            }
            for page in pages
        ]
        answer_for += catalogue.related(
            query, ((p.id, " ".join([p.title, *p.headings])) for p in pages)
        )
        found += len(pages)
    if "operations" in sources:
        keys = catalogue.find_operations(query, titles)
        result["operations"] = [{"id": key, "title": titles[key]} for key in keys]
        answer_for += catalogue.related(query, ((key, titles[key]) for key in keys))
        found += len(keys)
    if answer_for:
        # The verdict is checked against these, so they are named up front.
        result["use_or_rule_out"] = answer_for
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
        "answer_for": answer_for,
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
            f"Before anything is called missing, this turn needs at least "
            f"{MIN_LOOKUPS} different lookups that together cover capabilities, "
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
    if args["served"] != "fully" and args["scope"] != "out":
        live.append("not_built")
        if latest:
            live.append("newer_version")
    wrong = [reason for reason in args.get("reasons", []) if reason not in live]
    if wrong:
        raise ToolError(
            f"The live setup does not show {', '.join(wrong)} for this goal. "
            f"It shows: {', '.join(live) or 'nothing in the way'}."
        )
    return live


def _matches(db: Session, queries: list[str]) -> tuple[bool, list[dict[str, Any]]]:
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
    if not stored.issues:
        return False, []
    return True, catalogue.find_titles(queries, stored.issues)


def _missing(args: dict[str, Any], typed: tuple[str, ...]) -> str | None:
    """Return the missing part, in the person's own words.

    The card quotes it, so it is never the agent's text: it has to stand in
    what the person typed in this conversation.

    Raises:
        ToolError: It is absent, not needed, or not the person's own words.
    """
    given = " ".join(str(args.get("missing", "")).split())
    if args["served"] != "partly":
        if given:
            raise ToolError("Name a missing part only for a partly served goal.")
        return None
    if not given:
        raise ToolError(
            "Partly served needs missing: the words of the person's message "
            "that ask for the part you did not find."
        )
    for message in typed:
        said = " ".join(message.split())
        at = said.casefold().find(given.casefold())
        if at >= 0 and Typed((said,)).has(given):
            return said[at : at + len(given)]
    raise ToolError(
        "missing must be copied from the person's message, word for word. "
        "Take the shortest words that name the part."
    )


def _found_after_all(
    missing: str, titles: Mapping[str, str], known: set[str], seen: list[str]
) -> list[str]:
    """Search for the missing part in every source, whatever the agent did.

    Args:
        missing: The person's words for it.
        titles: Operations this person can reach, by id.
        known: What the agent used or ruled out already.
        seen: What its own lookups found, which decides between equals.

    Returns:
        The features that certainly are this part.

    Raises:
        ToolError: Documentation or an operation is named exactly like it.
            The agent has to read that first.
    """
    found = [key for key in catalogue.certain(missing) if key not in known]
    if found:
        return sorted(found, key=lambda key: key not in seen)[:1]
    named = [
        *catalogue.named_pages(missing),
        *catalogue.named_operations(missing, titles),
    ]
    unread = [key for key in named if key not in known]
    if unread:
        raise ToolError(
            "The missing part seems to exist. Read these and use them, or list "
            f"them under ruled_out: {', '.join(unread)}."
        )
    return []


def _serving(chosen: list[str], missing: str, typed: tuple[str, ...]) -> list[str]:
    """Leave out what only matches the missing part of a request.

    Chat has the word "Teams" in common with "Send the weekly report to
    Microsoft Teams", and does nothing for it. Its button would not serve the
    request.

    Args:
        chosen: The capabilities the agent named.
        missing: The person's words for the part that nothing covers.
        typed: The person's own messages.

    Returns:
        Those that match the rest of the request. All, when none does.
    """
    said = next(
        (text for text in reversed(typed) if missing in " ".join(text.split())), ""
    )
    rest = " ".join(said.split()).replace(missing, " ")
    kept = [
        key
        for key in chosen
        if catalogue.shares(key, rest) or not catalogue.shares(key, missing)
    ]
    return kept or chosen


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
    typed: tuple[str, ...] = (),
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
        typed: The person's own messages in this conversation.

    Returns:
        What the card offers. Titles of public issues are for the person only.

    Raises:
        ToolError: The verdict is not supported. The message says what to do.
    """
    served, scope = args["served"], args["scope"]
    chosen = list(args.get("capabilities", []))
    ruled_out = set(args.get("ruled_out", []))
    _known("capability", chosen, catalogue.capabilities())
    _known("documentation page", args.get("documentation", []), catalogue.pages())
    _known("operation", args.get("operations", []), titles)
    _known("setup fact", args.get("setup", []), FACTS)
    _known(
        "id under ruled_out",
        list(ruled_out),
        {
            **catalogue.capabilities(),
            **catalogue.boundaries(),
            **catalogue.pages(),
            **titles,
        },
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
        if any(e["served"] != "not_found" for e in usage.get(VERDICTS, [])):
            raise ToolError(
                "This turn already has a verdict that something serves the goal. "
                "One message gets one verdict: use served partly, with missing."
            )
    missing = _missing(args, typed)
    if served != "fully" and scope != "out":
        # One search that ran into a deliberate limit is its own evidence.
        _searched(lookups)
    if served == "not_found":
        found = {key for e in lookups for key in (*e["blocked"], *_answers(e))}
        limits = {key for entry in lookups for key in entry["limits"]}
        if scope != "out":
            found |= limits - {key for e in lookups for key in e.get("loose", [])}
        elif boundary not in limits:
            raise ToolError(
                "None of your lookups ran into this deliberate limit. Use one "
                "that preloop_lookup returned for this goal."
            )
        else:
            found = {key for entry in lookups for key in entry["blocked"]}
        _answered(found - ruled_out)
    elif missing:
        used = {*chosen, *ruled_out, *args.get("documentation", [])}
        used |= set(args.get("operations", []))
        _answered({key for entry in lookups for key in _answers(entry)} - used)
        # Only the agent's own use of a feature settles that it is another one.
        seen = [key for entry in lookups for key in _answers(entry)]
        read = {*chosen, *(ruled_out - set(catalogue.capabilities()))}
        read |= used - ruled_out
        extra = _found_after_all(missing, titles, read, seen)
        if extra:
            # It exists, so nothing is missing. The person reads one verdict.
            chosen = [*extra, *chosen]
            served, missing = "fully", None
            args = {**args, "served": served, "capabilities": chosen, "reasons": []}
    if missing:
        chosen = _serving(chosen, missing, typed)
        args = {**args, "capabilities": chosen}
    update = instance_service.get_local_update_status()
    latest = str(update["latest_version"]) if update["update_available"] else None
    reasons = _reasons(args, setup, latest)
    gone = served != "fully" and scope != "out"
    queries = [entry["query"] for entry in lookups]
    searched, matches = (
        _matches(db, [missing] if missing else queries) if gone else (False, [])
    )
    if gone and not searched:
        public_issues.report_missing()
    entry = {
        "id": str(uuid4()),
        "served": served,
        "scope": scope,
        "about": "goal",
        "turn": turn,
        "missing": missing,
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
        **(
            {"serves_the_missing_part": [state_of(setup, k) for k in extra]}
            if served == "fully" and args.get("missing")
            else {}
        ),
        "in_the_way": reasons,
        "offered": [action.destination for action in shown.actions],
        "may_propose_issue": shown.can_propose,
        "similar_public_issues": len(matches),
        **(
            {
                "offer": "In this answer, ask whether the person wants to propose "
                "the missing part."
            }
            if shown.can_propose
            else {}
        ),
        "note": (
            "The person sees the verdict card, written by the server. Add what "
            "to do next in one or two sentences. Do not repeat the card."
        ),
    }


def _answers(entry: dict[str, Any]) -> list[str]:
    """What one lookup found that a verdict has to answer for."""
    return list(entry.get("answer_for", []))


def _answered(open_hits: set[str]) -> None:
    """Refuse to call something missing while a finding was passed over.

    Raises:
        ToolError: Lookups found features, pages, operations or limits that the
            verdict leaves out.
    """
    if open_hits:
        raise ToolError(
            "Your lookups found something that may serve this goal, also where "
            "it still has to be set up, allowed or switched on, or a deliberate "
            f"limit. Use it, or list it under ruled_out: "
            f"{', '.join(sorted(open_hits))}."
        )


def settled(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Bring the verdicts of one turn to the one the person reads.

    The last one counts. An earlier release judged a missing part as a second
    verdict: such a pair reads as one, with what the search for it found.
    """
    if not entries:
        return None
    last = entries[-1]
    if last["about"] != "gap" or len(entries) < 2:
        return last
    first = entries[-2]
    if last["served"] != "not_found":
        # The part that was looked for exists.
        return {
            **first,
            "served": "fully" if last["served"] == "fully" else first["served"],
            "reasons": list(dict.fromkeys(first["reasons"] + last["reasons"])),
            "capabilities": list(
                dict.fromkeys(first["capabilities"] + last["capabilities"])
            ),
        }
    kept = ("checked", "latest", "issues_searched", "issues", "version")
    return {**first, **{key: last[key] for key in kept}}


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


def _absent(entry: dict[str, Any], scope: Scope, searched: bool) -> list[str]:
    """Say what is known about something missing, and what the person can do."""
    said = []
    if entry["latest"]:
        said.append(
            f"You run {entry['version']}. The latest is {entry['latest']}. "
            "This may exist there."
        )
    if scope == "edge":
        said.append("It is near the edge of what Preloop is for.")
    if entry["issues"] and searched:
        said.append("Someone may have asked for it already. See below.")
    elif searched:
        said.append("No open public issue asks for the same thing.")
    else:
        said.append(
            "The list of public issues is not loaded here, so I cannot check "
            "whether someone asked for it. Describe here what you need, and it "
            "can become a draft once the list is back. You can also open the "
            "public issue tracker yourself."
        )
    return said


def card(entry: dict[str, Any], setup: Setup) -> VerdictCard:
    """Write the card of a stored verdict from a fixed table of offers.

    Args:
        entry: A verdict the server stored.
        setup: The person's setup now, so an offer they lost disappears.

    Returns:
        The card. No text in it comes from the agent. A missing part is quoted
        from the person's own message.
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
    # The switch counts now, also for a verdict stored before it changed.
    searched = bool(entry["issues_searched"]) and public_issues.enabled()
    gone = served != "fully" and scope != "out"
    issues: list[dict[str, Any]] = entry["issues"] if gone and searched else []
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
        headline = f"I could not find this in Preloop {entry['version']}"
        sentences = _absent(entry, scope, searched)
        actions += _open("page.documentation", setup, "Search the documentation")
    else:
        whole = served == "fully"
        ready = not set(reasons) - {"not_built", "newer_version", "switched_off"}
        headline = (
            ("Preloop does this" if whole else "Preloop does part of this")
            if ready
            else ("Preloop can do this" if whole else "Preloop can do part of this")
        )
        sentences.append(f"Covered by: {names}.")
        # Read again: the operator may have changed a switch since.
        off = [text for item in chosen if (text := setup.switched_off(item))]
        sentences += list(dict.fromkeys(off))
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
            sentences.append(
                f"I could not find this part: “{entry['missing']}”."
                if entry.get("missing")
                else "I could not find one part of it."
            )
            sentences += _absent(entry, scope, searched)
        if "other_plan" not in reasons and "no_permission" not in reasons:
            for item in [i for i in chosen if not setup.switched_off(i)][:2]:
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
        about="goal",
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
        can_propose=gone and searched,
        open_tracker=gone and not searched,
    )


def may_propose(db: Session, conversation_id: UUID) -> bool:
    """Whether a checked verdict in this conversation allows a public draft.

    What a later verdict of the same turn found to exist allows none.
    """
    if not public_issues.enabled():
        return False
    turns: dict[Any, list[dict[str, Any]]] = {}
    for entry in flow_conversation.recorded(db, conversation_id, VERDICTS, keep=10):
        # Entries of an earlier release carry no turn. Each stands for itself.
        turns.setdefault(entry.get("turn", entry["id"]), []).append(entry)
    return any(
        last["served"] != "fully" and last["scope"] != "out" and last["issues_searched"]
        for entries in turns.values()
        if (last := settled(entries))
    )
