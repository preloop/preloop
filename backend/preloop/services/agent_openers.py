"""What the Preloop agent opens with: this account's facts and best next steps.

A greeting or "what can you do" is answered with concrete steps, never with a
question alone. The steps come from the account as this person may see it and
from what Preloop is for (``catalog/capabilities.yaml``). The server picks
them, so they do not depend on what a model says, and no model is called.

Counts, states and amounts only. Nothing a member typed is ever included: no
name of an agent, a flow, a rule or a custom role.
"""

import logging
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import account_opening
from preloop.services import agent_setup
from preloop.services.console_destinations import Destination

logger = logging.getLogger(__name__)

# The one entry of a turn's record that holds what is prepared here: the
# ``account`` lines, the ``next`` steps, and whether they are a ``card``
# because the message only opens the conversation.
OPENING = "opening"
MOST, FEWEST = 4, 2
# Below this, an account without agents has not really started to spend.
NOTABLE_USD = 1.0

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
    "rules": ("view_agents", "view_policies"),
    "limit": ("view_cost",),
    "agent": ("view_agents",),
    "tracker": ("view_trackers",),
    "review": ("view_trackers", "view_flows"),
    "server": ("view_agents", "view_mcp_servers"),
    "budget": ("view_agents", "view_cost"),
    "implementation": ("view_trackers", "view_flows"),
    "spend": ("view_cost",),
    "sessions": (),
    "access": (),
}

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

    def entry(self) -> dict[str, Any]:
        """The stored form, kept with the turn it was shown in."""
        return {
            "id": self.id,
            "fact": self.fact,
            "action": self.action,
            "destination": self.destination,
            "fields": dict(self.fields),
        }


@dataclass(frozen=True)
class Account:
    """The account as one person may see it. None means not visible to them."""

    setup: agent_setup.Setup
    role: str | None
    kinds: tuple[str, ...]
    # Whether any rule or approval applies to tool calls.
    guarded: bool | None
    spent: float | None
    waiting: int | None


def visible(setup: agent_setup.Setup, step: str, destination: str) -> bool:
    """Whether a person may see a step's fact and open where it leads, now."""
    needs = SEES.get(step)
    return (
        needs is not None
        and all(setup.allowed(permission) for permission in needs)
        and setup.opens(destination)
    )


def _number(count: int) -> str:
    """Write a count. Counting stops at a bound."""
    return "100 or more" if count >= account_opening.MANY else str(count)


def _many(count: int, one: str) -> str:
    """Write a count with its noun."""
    return f"{_number(count)} {one if count == 1 else one + 's'}"


def _usd(amount: float) -> str:
    """Write an amount the way the console does."""
    return f"${amount:,.2f}" if amount >= 0.01 else "less than $0.01"


def read(db: Session, user: models.User) -> Account:
    """Read the facts as this person: their permissions decide each one."""
    from preloop.api.endpoints.console_inbox import inbox_access

    setup = agent_setup.read(db, user)
    facts = account_opening.read(db, user, now=datetime.now(UTC))
    return Account(
        setup=setup,
        role=facts.role,
        kinds=facts.agent_kinds if setup.allowed("view_agents") else (),
        guarded=facts.guarded if setup.allowed("view_policies") else None,
        spent=facts.spent_usd if setup.allowed("view_cost") else None,
        waiting=account_opening.waiting(db, user, inbox_access(db, user)),
    )


def steps(found: Account) -> list[Step]:
    """Pick two to four next steps, the most useful first.

    A step is offered only when its fact is known to this person and they may
    open where it leads.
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
        waiting > 0,
        Step(
            "waiting",
            "approvals",
            f"{_many(waiting, 'request')} {'waits' if waiting == 1 else 'wait'} "
            "for your decision.",
            "Decide what may run.",
            "page.approvals",
        ),
    )
    connected = (
        f"{_many(agents or 0, 'agent')} {'is' if agents == 1 else 'are'} connected"
    )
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
            f"{_many(flows or 0, 'flow')} and {_many(trackers or 0, 'tracker')} "
            "are set up.",
            "Add a flow that turns ready issues into pull requests.",
            "draft.flow.create",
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
    return wanted[:MOST]


def lines(found: Account) -> list[str]:
    """Write the facts for the model, a line for each part of the account."""
    counts = found.setup.counts

    def said(name: str) -> str:
        """Write one count. Hidden is never written as none."""
        value = counts.get(name)
        if value is None:
            return "not visible to this person"
        return "none" if value == 0 else _number(value)

    kinds = Counter(KINDS[kind] for kind in found.kinds if kind in KINDS)
    named = ", ".join(f"{name} {n}" for name, n in kinds.most_common(5))
    may = [name for name, needs in CHANGES.items() if found.setup.allowed(needs)]
    guarded = {
        None: "not visible to this person",
        True: "set",
        False: "none",
    }[found.guarded]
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
    return [
        f"Role: {found.role or 'custom'}. May change: {', '.join(may) or 'nothing'}.",
        f"Agents connected: {said('agents')}{f' ({named})' if named else ''}.",
        f"Rules or approvals on tool calls: {guarded}.",
        f"Model spend this month: {spent}. Budgets: {said('budgets')}.",
        f"Trackers: {said('trackers')}. Flows: {said('flows')}. "
        f"Runners: {said('runners')}.",
        f"Models: {said('models')}. MCP servers: {said('servers')}. "
        f"Chat connections: {said('chat')}.",
        f"Waiting for this person's decision: {waiting}.",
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
    if not first and not opening:
        return {}
    try:
        with db.begin_nested():
            found = read(db, user)
            chosen = steps(found)
    except SQLAlchemyError:
        logger.warning("Account facts could not be read for an agent turn")
        return {}
    return {
        OPENING: {
            "account": lines(found),
            "next": [step.entry() for step in chosen],
            "card": opening and bool(chosen),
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
    return (
        "What the Preloop server knows about this account, as this person may "
        f"see it:\n{facts}\n\nBest next steps for this account:\n{offered}\n{how}"
    )
