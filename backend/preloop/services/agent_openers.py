"""What the Preloop agent opens with: this account's facts and best next steps.

A greeting or "what can you do" is answered with concrete steps, never with a
question alone. The steps come from the account as this person may see it and
from what Preloop is for (``catalog/capabilities.yaml``). The server picks
them, so they do not depend on what a model says, and no model is called.

Counts, states and amounts, and the names nobody in the account typed: the
path of a repository, a preset that ships with Preloop and the name Preloop
gave this person's own agent. Never the name of a flow, a rule, a tracker, a
colleague's agent or a custom role.
"""

import json
import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import account_inventory, account_opening, crud_account
from preloop.services import agent_choices, agent_setup, agent_verdict, capabilities
from preloop.services.agent_reads import scan_text
from preloop.services.console_destinations import Destination
from preloop.services.member_scope import own_work_user_id
from preloop.services.subject_governance import (
    ACCOUNT_DEFAULTS_KEY,
    SUBJECT_TYPE_MANAGED_AGENTS,
    normalize_subject_governance_store,
)

logger = logging.getLogger(__name__)

# The one entry of a turn's record that holds what is prepared here: the
# ``account`` lines, the ``next`` steps, and whether they are a ``card``
# because the message only opens the conversation.
OPENING = "opening"
MOST, FEWEST = 4, 2
# Below this, an account without agents has not really started to spend.
NOTABLE_USD = 1.0
# The most names of one kind that travel, and the most budgets.
NAMES, BUDGETS = 12, 8
IMPLEMENTATION = "automated-issue-implementation"

# Agent products by the kind they enroll with. Any other kind is counted, not
# named, because a client may send one of its own.
KINDS: Mapping[str, str] = {
    "claude_code": "Claude Code",
    "codex": "Codex",
    "cursor": "Cursor",
    "opencode": "OpenCode",
    "gemini_cli": "Gemini CLI",
    "copilot": "Copilot",
    "copilot_studio": "Copilot Studio",
    "devin": "Devin",
    "deepseek": "DeepSeek",
}
# What a person may change, by the permission that decides it.
CHANGES: Mapping[str, str] = {
    "rules": "manage_policies",
    "budgets": "manage_budgets",
    "agents": "manage_own_agents",
    "flows": "edit_flows",
    "trackers": "create_trackers",
    "MCP servers": "create_mcp_servers",
    "models": "create_ai_models",
    "people": "invite_users",
}

# What a person must be allowed to see for each step's fact, beside being able
# to open where it leads. Checked when a step is chosen and at every later read.
SEES: Mapping[str, tuple[str, ...]] = {
    "waiting": ("view_approvals",),
    "inbox": (),
    "rules": ("view_agents", "view_policies"),
    "rule": ("view_policies",),
    "limit": ("view_cost",),
    "agent": ("view_agents",),
    "tracker": ("view_trackers",),
    "review": ("view_trackers", "view_flows"),
    "reviews": ("view_trackers", "view_flows"),
    "server": ("view_agents", "view_mcp_servers"),
    "budget": ("view_agents", "view_cost"),
    "implementation": ("view_trackers", "view_flows"),
    "spend": ("view_cost",),
    "sessions": (),
    "access": (),
}

# The same choices, as the facts name them.
GOALS: Mapping[str, str] = {
    "approve": "approve risky tool calls",
    "review": "have pull requests reviewed",
    "govern": "see and govern the agents they already run",
    "automate": "automate work with flows",
    "team": "roll out to a team",
}
# The steps that serve each choice on Start or at sign-up, best first.
SERVES: Mapping[str, tuple[str, ...]] = {
    "approve": ("rules", "rule", "server", "agent"),
    "review": ("tracker", "review", "reviews"),
    "govern": ("agent", "rules", "rule", "limit", "budget", "spend"),
    "automate": ("tracker", "implementation", "review"),
    "team": ("agent", "limit", "budget", "spend", "rules"),
}

_WAITING = re.compile(
    r"(?:(?:is|are) (?:there )?|do i have )?"
    r"(?:any ?thing|something|what(?:'s| is)?|any (?:requests?|approvals?|decisions?))"
    r"(?: (?:is|are))?(?: still| currently)? ?"
    r"(?:waiting (?:for|on) (?:me|us|my (?:approval|decision|review))"
    r"|waiting|pending|needs? (?:me|my (?:approval|decision|attention|review))"
    r"|for me to (?:approve|decide|review)|to (?:approve|decide|review))"
    r"(?: (?:now|right now|today|here|for me|on me))?",
    re.I,
)
_GREETING = (
    r"(?:hi|hiya|hello|hey|yo|howdy|greetings|good (?:morning|afternoon|evening)|"
    r"hi there|hello there|hey there)"
)
_VAGUE = (
    r"help|help me|(?:can|could) you help(?: me)?|i need help|test|testing|start|"
    r"(?:so )?what can (?:you|preloop|i|we) do(?: (?:for (?:me|us)|here|with (?:you|"
    r"this|preloop)))?|what (?:do|does) (?:you|preloop|this) do|"
    r"what (?:are|is) (?:you|this|preloop)(?: for)?|who are you|"
    r"how (?:can|do|could) (?:you|preloop) help(?: (?:me|us))?|"
    r"how (?:do|can|should) (?:i|we) (?:get started|start|begin|use (?:you|this|"
    r"preloop)|get (?:value|the most) (?:from|out of) (?:this|preloop))|"
    r"where (?:do|should|can) (?:i|we) (?:start|begin)|"
    r"what (?:should|could|can) (?:i|we) do(?: (?:first|next|now|here))?|"
    r"what(?:'s| is)? next|get(?:ting)? started|"
    r"(?:any |some )?(?:ideas|suggestions)|suggest (?:something|some things)|"
    r"what do you (?:suggest|recommend)"
)
_OPEN = re.compile(
    rf"(?:{_GREETING})?(?:[\s,.!]*(?:preloop|there|agent))?"
    rf"(?:[\s,.!]*(?:{_VAGUE}))?(?: please)?",
    re.I,
)


def opens_only(text: str) -> bool:
    """Whether a message greets or asks what to do, and asks for nothing else."""
    words = " ".join(text.replace("’", "'").split()).strip(" .!?")
    return len(words) <= 120 and _OPEN.fullmatch(words) is not None


# "What is Preloop?" asks for an explanation. The next steps do not answer it.
_EXPLAIN = re.compile(
    r"\b(?:who are you|what (?:are|is) (?:you|this|preloop)|"
    r"what (?:do|does) (?:you|this|preloop) do)\b",
    re.I,
)


def greets(text: str) -> bool:
    """Whether the account's next steps are the whole answer to a message."""
    return opens_only(text) and not _EXPLAIN.search(text.replace("’", "'"))


def greeting(text: str, usage: Mapping[str, Any] | None) -> str:
    """Answer a greeting from the steps the person sees beside it.

    Args:
        text: The person's message.
        usage: The turn's record with the prepared steps.

    Returns:
        Two or three sentences about this account, or nothing when the
        account's facts could not be read. The model answers then.
    """
    steps = shown(usage)
    if not steps:
        return ""
    hello = re.match(rf"\s*{_GREETING}\b", text, re.I)
    first = f"{steps[0]['fact']} {steps[0]['action']}"
    more = (
        "The other suggestions fit this account too, or tell me in your own "
        "words what you want to get done."
        if len(steps) > 1
        else "Or tell me in your own words what you want to get done."
    )
    lead = "Hello. " if hello else ""
    return f"{lead}I would start here: {first[:1].lower() + first[1:] if first[:3] == 'No ' else first}\n\n{more}"


def asks_what_waits(text: str) -> bool:
    """Whether a message only asks what needs this person's decision."""
    words = " ".join(text.replace("’", "'").split()).strip(" .!?")
    return len(words) <= 120 and _WAITING.fullmatch(words) is not None


@dataclass(frozen=True)
class Step:
    """One suggestion: what is true now, what to do, and where."""

    id: str
    # The entry of the capability list this step puts to use.
    capability: str
    fact: str
    action: str
    destination: Destination
    fields: Mapping[str, str] = field(default_factory=dict)
    # The id behind each value that names an existing object.
    chosen: Mapping[str, str] = field(default_factory=dict)

    def entry(self) -> dict[str, Any]:
        """The stored form, kept with the turn it was shown in."""
        return {
            "id": self.id,
            "fact": self.fact,
            "action": self.action,
            "destination": self.destination,
            "fields": dict(self.fields),
            "chosen": dict(self.chosen),
        }


@dataclass(frozen=True)
class Inventory:
    """What the lists of the console hold, by kind. None means hidden."""

    # Listed on Home and on the Agents page, but no longer connected.
    decommissioned: int = 0
    # Connected agents with a rule of their own. None: rules reach every agent.
    ruled: int | None = 0
    mine: tuple[str, ...] = ()
    # This account's own presets, which Home and the Flows page list as flows.
    presets: int = 0
    flow_kinds: tuple[tuple[str, int], ...] = ()
    tracker_kinds: tuple[tuple[str, int], ...] = ()
    repositories: tuple[str, ...] = ()
    repository_count: int | None = None
    # Of the named repositories, those a flow already starts from.
    in_flows: tuple[str, ...] = ()
    budgets: tuple[str, ...] = ()


@dataclass(frozen=True)
class Account:
    """The account as one person may see it. None means not visible to them."""

    setup: agent_setup.Setup
    role: str | None
    kinds: tuple[str, ...]
    # Whether any rule or approval applies to tool calls.
    guarded: bool | None
    spent: float | None
    # Requests that need their decision, as Home counts them.
    waiting: int | None
    has: Inventory = field(default_factory=Inventory)
    # The repository to start with, when there is only one.
    repository: agent_choices.Choice | None = None
    # Of those waiting, the ones the Approvals page does not list.
    elsewhere: int = 0
    # Proposed rule changes. Home lists them beside the requests.
    reviews: int = 0
    # What this person came for, one of the choices on Start.
    goals: tuple[str, ...] = ()


def visible(setup: agent_setup.Setup, step: str, destination: str) -> bool:
    """Whether a person may see a step's fact and open where it leads, now."""
    needs = SEES.get(step)
    return (
        needs is not None
        and all(setup.allowed(permission) for permission in needs)
        and setup.opens(destination)
    )


def _number(count: int, exact: bool = False) -> str:
    """Write a count. Counting some kinds stops at a bound."""
    if exact or count < account_opening.MANY:
        return f"{count:,}"
    return "100 or more"


def _many(count: int, one: str, exact: bool = False) -> str:
    """Write a count with its noun."""
    return f"{_number(count, exact)} {one if count == 1 else one + 's'}"


def _usd(amount: float) -> str:
    """Write an amount the way the console does."""
    return f"${amount:,.2f}" if amount >= 0.01 else "less than $0.01"


def _agents(db: Session, user: models.User) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Read the kinds of the connected agents, and which of them have rules."""
    rows = account_inventory.agents(db, user, own_work_user_id(db, user))
    live = [row for row in rows if row.lifecycle_state != "decommissioned"]
    ruled = account_inventory.ruled(db, user.account_id)
    account = crud_account.get(db, id=user.account_id)
    scoped = normalize_subject_governance_store(account.meta_data if account else None)
    own = {
        key
        for key, config in scoped[SUBJECT_TYPE_MANAGED_AGENTS].items()
        if isinstance(config, dict) and any((config.get("tool_rules") or {}).values())
    }
    everyone = ruled.everyone or any(
        (scoped[ACCOUNT_DEFAULTS_KEY].get("tool_rules") or {}).values()
    )
    mine = [
        " ".join(scan_text(row.display_name).split())[:80]
        for row in live
        # The name Preloop gave it. One that somebody typed is not said.
        if row.owner_user_id == user.id and row.name_is_default
    ]
    return tuple(row.agent_kind for row in live), {
        "decommissioned": len(rows) - len(live),
        "ruled": None
        if everyone
        else sum(row.id in ruled.agents or str(row.id) in own for row in live),
        "mine": tuple(mine[:NAMES]),
    }


def _flows(rows: Sequence[models.Flow], shipped: Mapping[UUID, str]) -> dict[str, Any]:
    """Count the listed flows by the shipped preset they were made from."""
    kinds = Counter(
        shipped.get(row.source_preset_id, "another preset")
        if row.source_preset_id
        else "made without a preset"
        for row in rows
        if not row.is_preset
    )
    return {
        "presets": sum(bool(row.is_preset) for row in rows),
        "flow_kinds": tuple(kinds.most_common(NAMES)),
    }


def _inventory(
    db: Session, user: models.User, setup: agent_setup.Setup
) -> tuple[tuple[str, ...], Inventory]:
    """Read what the lists hold, each part only where this person may see it."""
    allowed = setup.allowed
    kinds: tuple[str, ...] = ()
    found: dict[str, Any] = {}
    if allowed("view_agents"):
        kinds, found = _agents(db, user)
    flows: Sequence[models.Flow] = ()
    if allowed("view_flows"):
        flows = account_inventory.flows(db, user)
        sources = {row.source_preset_id for row in flows if row.source_preset_id}
        found |= _flows(flows, account_inventory.shipped_presets(db, sources))
    if allowed("view_trackers"):
        trackers = Counter(
            agent_choices.PROVIDERS.get(row.tracker_type, "another kind")
            for row in account_inventory.trackers(db, user.account_id)
        )
        found["tracker_kinds"] = tuple(trackers.most_common(NAMES))
    if all(allowed(needed) for needed in agent_choices.SEES["repository"]):
        rows, total = agent_choices.repository_names(db, user.account_id, limit=NAMES)
        used = {str(key) for row in flows for key in row.trigger_project_ids or ()}
        found["repositories"] = tuple(row.name for row in rows)
        found["repository_count"] = total
        found["in_flows"] = tuple(row.name for row in rows if str(row.id) in used)
    if allowed("view_cost"):
        found["budgets"] = tuple(
            _budget(row)
            for row in account_inventory.budgets(
                db, user.account_id, now=datetime.now(UTC), limit=BUDGETS
            )
        )
    return kinds, Inventory(**found)


def _budget(row: account_inventory.Budget) -> str:
    """Write one budget: what it covers, its amounts and what it has counted."""
    parts = [
        f"{word} {_usd(amount)}"
        for word, amount in (("warns at", row.warn_usd), ("limit", row.limit_usd))
        if amount is not None
    ]
    spent = _usd(row.spent_usd) if row.spent_usd > 0 else "nothing"
    return f"{agent_choices.budget_name(row)}: {', '.join([*parts, spent + ' so far'])}"


def read(db: Session, user: models.User) -> Account:
    """Read the facts as this person: their permissions decide each one."""
    from preloop.api.endpoints.console_inbox import inbox_access

    setup = agent_setup.read(db, user)
    facts = account_opening.read(db, user, now=datetime.now(UTC))
    kinds, has = _inventory(db, user, setup)
    waits = account_opening.waiting(
        db,
        user,
        inbox_access(db, user),
        review_rules=setup.allowed("manage_policies"),
    )
    return Account(
        setup=setup,
        role=facts.role,
        kinds=kinds,
        guarded=facts.guarded if setup.allowed("view_policies") else None,
        spent=facts.spent_usd if setup.allowed("view_cost") else None,
        waiting=waits.decisions,
        elsewhere=waits.access,
        reviews=waits.reviews,
        goals=account_opening.goals(db, user),
        has=has,
        repository=agent_choices.only_repository(db, user, setup.allowed),
    )


def _starting(found: Account, preset: str | None = None) -> dict[str, Any]:
    """Make the choices a new flow opens with: its preset and its repository."""
    picks: dict[str, agent_choices.Choice] = {}
    if preset and (row := found.setup.preset(preset)):
        picks["preset"] = row
    if found.repository:
        picks["repository"] = found.repository
        if found.repository.tracker:
            picks["tracker"] = found.repository.tracker
    return {
        "fields": {name: choice.name for name, choice in picks.items()},
        "chosen": {name: str(choice.id) for name, choice in picks.items()},
    }


def steps(found: Account) -> list[Step]:
    """Pick two to four next steps, the most useful first.

    What waits for a decision comes first, then what serves the reason this
    person came for, then what the account has not set up yet. A step is
    offered only when its fact is known to this person and they may open where
    it leads.
    """
    counts = found.setup.counts
    agents, flows = counts.get("agents"), counts.get("flows")
    trackers, budgets = counts.get("trackers"), counts.get("budgets")
    spent = found.spent or 0.0
    wanted: list[Step] = []

    def add(when: bool, step: Step) -> None:
        """Keep a step this person can take."""
        if when and visible(found.setup, step.id, step.destination):
            wanted.append(step)

    waiting = found.waiting or 0
    add(
        waiting > found.elsewhere,
        Step(
            "waiting",
            "approvals",
            f"{_many(waiting, 'request')} {'waits' if waiting == 1 else 'wait'} "
            "for your decision.",
            "Decide what may run.",
            "page.inbox" if found.elsewhere else "page.approvals",
        ),
    )
    other = [
        text
        for count, text in (
            (found.elsewhere, _many(found.elsewhere, "access request")),
            (found.reviews, _many(found.reviews, "rule change")),
        )
        if count
    ]
    add(
        bool(other) and waiting <= found.elsewhere,
        Step(
            "inbox",
            "approvals",
            f"{' and '.join(other)} "
            f"{'waits' if found.elsewhere + found.reviews == 1 else 'wait'} "
            "for your decision.",
            "Decide in your Inbox.",
            "page.inbox",
        ),
    )
    gone, presets = found.has.decommissioned, found.has.presets
    # Home counts these too, so the sentence says which is which.
    connected = (
        f"{_many(agents or 0, 'agent', True)} {'is' if agents == 1 else 'are'} "
        "connected"
    )
    if gone:
        connected += f" ({gone:,} more {'is' if gone == 1 else 'are'} decommissioned)"
    own = f", {_many(presets, 'preset', True)} of your own" if presets else ""
    add(
        bool(agents) and found.guarded is False,
        Step(
            "rules",
            "rules",
            f"{connected} and no rule says what they may do."
            if agents != 1
            else f"{connected} and no rule says what it may do.",
            "Write a rule that holds risky tool calls until you approve them.",
            "draft.rule.create",
        ),
    )
    add(
        found.guarded is True and bool({"approve", "govern"} & set(found.goals)),
        Step(
            "rule",
            "rules",
            "Rules or approvals already apply to tool calls.",
            "Add one for the next call you want to decide yourself.",
            "draft.rule.create",
        ),
    )
    limitless = budgets == 0 and spent > 0 and (bool(agents) or spent >= NOTABLE_USD)
    limit = {"applies_to": "account"}
    add(
        limitless,
        Step(
            "limit",
            "budgets",
            f"This account spent {_usd(spent)} on models this month and no budget "
            "limits it.",
            "Set a limit, so spending stops where you decide.",
            "draft.budget.set",
            limit,
        ),
    )
    add(
        agents == 0,
        Step(
            "agent",
            "agents",
            "No agent is connected yet.",
            "Add the one you already use, to see its tool and model calls and "
            "hold the risky ones.",
            "draft.agent.add",
        ),
    )
    add(
        trackers == 0,
        Step(
            "tracker",
            "trackers",
            "No repository is connected yet.",
            "Connect one, then have an agent review every pull request.",
            "draft.tracker.connect",
        ),
    )
    add(
        bool(trackers) and flows == 0,
        Step(
            "review",
            "review",
            f"{_many(trackers or 0, 'tracker')} "
            f"{'is' if trackers == 1 else 'are'} connected and no flow uses "
            f"{'it' if trackers == 1 else 'them'} yet.",
            "Have an agent review every new pull request.",
            "draft.review.setup",
            **_starting(found),
        ),
    )
    add(
        bool(trackers) and bool(flows) and "review" in found.goals,
        Step(
            "reviews",
            "review",
            f"{_many(trackers or 0, 'tracker')} "
            f"{'is' if trackers == 1 else 'are'} connected.",
            "Choose the repositories where an agent reviews every pull request.",
            "draft.review.setup",
            **_starting(found),
        ),
    )
    add(
        bool(agents) and counts.get("servers") == 0,
        Step(
            "server",
            "mcp-servers",
            "No MCP server is connected yet.",
            "Connect one, so calls to its tools follow your rules.",
            "draft.server.connect",
        ),
    )
    add(
        bool(agents) and budgets == 0 and not limitless,
        Step(
            "budget",
            "budgets",
            "No budget is set.",
            "Set a limit before your agents spend.",
            "draft.budget.set",
            limit,
        ),
    )
    add(
        bool(trackers) and bool(flows),
        Step(
            "implementation",
            "implementation",
            f"{_many(flows or 0, 'flow', True)}{own}"
            f" and {_many(trackers or 0, 'tracker')} are set up.",
            "Add a flow that turns ready issues into pull requests.",
            "draft.flow.create",
            **_starting(found, IMPLEMENTATION),
        ),
    )
    add(
        spent > 0 and bool(budgets),
        Step(
            "spend",
            "spend",
            f"This account spent {_usd(spent)} on models this month.",
            "See which agents and flows it came from.",
            "page.spend",
        ),
    )
    if len(wanted) < FEWEST:
        # Someone who may set up little still gets somewhere to go.
        add(
            True,
            Step(
                "sessions",
                "sessions",
                "Sessions show what each agent did, call by call.",
                "Open them to see what ran and what it cost.",
                "page.sessions",
            ),
        )
    if len(wanted) < FEWEST:
        add(
            True,
            Step(
                "access",
                "account",
                "Your role decides what you can set up here.",
                "See what you may do and ask for more if you need it.",
                "page.settings.access",
            ),
        )
    serving = list(
        dict.fromkeys(name for goal in found.goals for name in SERVES.get(goal, ()))
    )
    first = ["waiting", "inbox", *serving]
    # Sorting is stable: what serves no known goal keeps the order from above.
    wanted.sort(
        key=lambda step: first.index(step.id) if step.id in first else len(first)
    )
    return wanted[:MOST]


def lines(found: Account) -> list[str]:
    """Write the facts for the model, a line for each part of the account."""
    counts = found.setup.counts

    has = found.has

    def said(name: str) -> str:
        """Write one count. Hidden is never written as none."""
        value = counts.get(name)
        if value is None:
            return "not visible to this person"
        exact = name in {"agents", "flows"}
        return "none" if value == 0 else _number(value, exact)

    def listed(rows: tuple[tuple[str, int], ...]) -> str:
        """Write how many there are of each kind."""
        return ", ".join(f"{name} {n:,}" for name, n in rows)

    kinds = Counter(KINDS[kind] for kind in found.kinds if kind in KINDS)
    named = ", ".join(f"{name} {n}" for name, n in kinds.most_common(5))
    may = [name for name, needs in CHANGES.items() if found.setup.allowed(needs)]
    guarded = {
        None: "not visible to this person",
        True: "set",
        False: "none",
    }[found.guarded]
    agents = counts.get("agents")
    if found.guarded and agents:
        guarded += (
            ", and some reach every agent"
            if has.ruled is None
            else f". {has.ruled:,} of {agents:,} connected agents "
            f"{'has' if has.ruled == 1 else 'have'} their own"
        )
    spent = (
        "not visible to this person"
        if found.spent is None
        else _usd(found.spent)
        if found.spent > 0
        else "none"
    )
    waiting = (
        "not visible to this person"
        if found.waiting is None
        else str(found.waiting or "none")
    )
    counted = (
        f"Requests that wait for this person's decision, as Home counts them "
        f"(approvals, questions and access requests): {waiting}. Rule changes to "
        f"review, listed beside them: {found.reviews or 'none'}. Both are in the "
        "Inbox."
    )
    came = [GOALS[goal] for goal in found.goals if goal in GOALS]
    agent_line = f"Agents connected: {said('agents')}{f' ({named})' if named else ''}."
    if has.decommissioned:
        agent_line += (
            f" Home lists {(agents or 0) + has.decommissioned:,}, with "
            f"{has.decommissioned:,} decommissioned."
        )
    if has.mine:
        agent_line += f" This person's own: {', '.join(has.mine)}."
    flow_line = f"Flows: {said('flows')}."
    if has.presets:
        flow_line += (
            f" Home lists {(counts.get('flows') or 0) + has.presets:,}, with "
            f"{has.presets:,} {'preset' if has.presets == 1 else 'presets'} of this "
            "account."
        )
    if has.flow_kinds:
        flow_line += f" By preset: {listed(has.flow_kinds)}."
    tracker_line = f"Trackers: {said('trackers')}"
    if has.tracker_kinds:
        tracker_line += f" ({listed(has.tracker_kinds)})"
    tracker_line += ". Repositories: "
    if has.repository_count is None:
        tracker_line += "not visible to this person."
    elif not has.repository_count:
        tracker_line += "none."
    else:
        more = has.repository_count > len(has.repositories)
        tracker_line += f"{has.repository_count:,}"
        if has.repositories:
            tracker_line += (", for example " if more else ": ") + ", ".join(
                has.repositories
            )
        tracker_line += "."
        if has.in_flows:
            tracker_line += f" Already used by a flow: {', '.join(has.in_flows)}."
    budget_line = f"Model spend this month: {spent}. Budgets: {said('budgets')}."
    if has.budgets:
        budget_line += f" {'; '.join(has.budgets)}."
    return [
        f"Role: {found.role or 'custom'}. May change: {', '.join(may) or 'nothing'}.",
        agent_line,
        f"Rules or approvals on tool calls: {guarded}.",
        budget_line,
        tracker_line,
        flow_line,
        f"Runners: {said('runners')}. Models: {said('models')}. MCP servers: "
        f"{said('servers')}. Chat connections: {said('chat')}.",
        counted,
        *_switched_off(found.setup),
        *([f"This person came to: {'; '.join(came)}."] if came else []),
    ]


def _switched_off(setup: agent_setup.Setup) -> list[str]:
    """Name what this release has and the operator switched off here, if any."""
    names = [
        item.title
        for item in capabilities.capabilities().values()
        if setup.switched_off(item)
    ]
    if not names:
        return []
    return [
        "Part of Preloop but switched off on this server, so never call them "
        f"missing: {'; '.join(names)}."
    ]


def prepare(db: Session, user: models.User, text: str, *, first: bool) -> dict:
    """Collect what goes with a turn that opens a conversation or is vague.

    A failure here never stops the message: the turn then runs without it.

    Args:
        db: The session of the admission. Nothing is written.
        user: The person who sent the message.
        text: Their message.
        first: Whether it is the first of the conversation.

    Returns:
        Entries for the turn's server-kept record, empty when not needed.
    """
    opening = opens_only(text)
    if not first and not opening and not asks_what_waits(text):
        return {}
    try:
        with db.begin_nested():
            found = read(db, user)
            chosen = steps(found)
            fits = [
                agent_verdict.state_of(found.setup, key)
                for key in ([] if opening else capabilities.suggested(text))
            ]
    except SQLAlchemyError:
        logger.warning("Account facts could not be read for an agent turn")
        return {}
    return {
        OPENING: {
            "account": lines(found),
            "next": [step.entry() for step in chosen],
            "card": opening and bool(chosen),
            **({"fits": fits} if fits else {}),
        }
    }


def shown(usage: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The steps the person sees as a card in this turn, if any."""
    kept = (usage or {}).get(OPENING) or {}
    return list(kept["next"]) if kept.get("card") else []


def brief(usage: Mapping[str, Any] | None) -> str:
    """Write the facts and steps the agent receives before the message."""
    kept = (usage or {}).get(OPENING)
    if not kept:
        return ""
    facts = "\n".join(f"- {line}" for line in kept["account"])
    exact = "\n".join(f"- {line}" for line in capabilities.settled())
    offered = "\n".join(
        f"{number}. {step['fact']} {step['action']} ({step['destination']})"
        for number, step in enumerate(kept["next"], 1)
    )
    how = (
        "The person already sees these steps in a card, each with its button. "
        "Reply in two or three short sentences: say which one to start with and "
        "why it matters for this account, and that they can also describe any "
        "other need. Do not repeat the list and do not call a tool."
        if kept["card"]
        else "Offer them when the message is vague or asks what to do. Otherwise "
        "do what the message asks."
    )
    fits = kept.get("fits")
    found = (
        "\n\nWhat Preloop has that matches the message, searched already, with "
        "what stands in the way in this account. When it settles the goal, call "
        "preloop_assess and preloop_guide together now, without a lookup. Look "
        f"up only what it does not settle:\n{json.dumps(fits, ensure_ascii=False)}"
        if fits
        else ""
    )
    return (
        "What the Preloop server knows about this account, as this person may "
        "see it. Answer from it, with its names and numbers, and do not look the "
        f"same things up again:\n{facts}\n\n"
        "What Preloop does exactly. This is settled, so give the same answer "
        f"every time:\n{exact}\n\nBest next steps for this account:\n{offered}\n{how}{found}"
    )
