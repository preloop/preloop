"""Turn a name the Preloop agent gives into one object this person can choose.

A form can open with a choice already made: a preset, a tracker, a repository,
a budget or a tool. The agent only ever names it. The server looks among what this
person may see, keeps the id beside the step and hands it to the console,
which adds it to its own route. A name that matches nothing, or more than one
thing, is refused with the names that would work, so an answer never promises
a choice the form does not show.

``pick`` on a field of ``console-destinations.ts`` is all a form needs to
take part. Steps, openers, suggestions and verdict cards share this module.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from preloop.flow_presets import PRESET_SLUGS, PRESET_SLUGS_BY_NAME
from preloop.models import models
from preloop.models.crud import account_inventory, flow_creation
from preloop.services.console_destinations import PickKind, condition, registry

# Beside the values of a stored step: the chosen ids, by field.
CHOSEN = "@chosen"
REVIEWER = "pull-request-reviewer"
# What the console calls the reviewer in its list of presets.
REVIEWER_LABEL = "review every pull request"
FLOW, REVIEW = "draft.flow.create", "draft.review.setup"
RULE = "draft.rule.create"
BUDGET_NEW, BUDGET_EDIT = "draft.budget.set", "draft.budget.edit"
# Trackers that hold repositories an agent can review.
CODE_HOSTS: Mapping[str, str] = {
    "github": "GitHub",
    "gitlab": "GitLab",
    "azure_devops": "Azure DevOps",
    "bitbucket": "Bitbucket Cloud",
    "bitbucket_dc": "Bitbucket Data Center",
}
PROVIDERS: Mapping[str, str] = {**CODE_HOSTS, "jira": "Jira"}
SCOPES: Mapping[str, str] = {
    "account": "Account",
    "user": "One person",
    "managed_agent": "One agent",
    "api_key": "One API key",
    "team": "One team",
    "ai_model": "One model",
}
PERIODS: Mapping[str, str] = {
    "hourly": "hourly",
    "daily": "daily",
    "weekly": "weekly",
    "monthly": "monthly",
    "yearly": "yearly",
    "all_time": "all time",
}
# What a person must be allowed to see to choose from each list.
SEES: Mapping[str, tuple[str, ...]] = {
    "preset": ("view_flows",),
    "tracker": ("view_trackers",),
    "repository": ("view_trackers", "view_organizations", "view_projects"),
    "budget": ("view_cost",),
    "tool": ("manage_tools",),
}
# The most names a refusal repeats, and the most budgets that are compared.
NAMED = 12
MOST_BUDGETS = 200
# A repository path as code hosts allow it. Anything else is counted, not said.
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
_WORD = re.compile(r"[a-z0-9]+")
_NUMBER = re.compile(r"-?\d{1,15}(?:\.\d{1,6})?")
_BUDGET_WORDS: Mapping[str, str] = {
    "month": "monthly",
    "week": "weekly",
    "day": "daily",
    "hour": "hourly",
    "year": "yearly",
    "whole": "account",
}
_BUDGET_FILLER = frozenset(
    "a the an of for on our my per one budget limit cap s usd model models spend".split()
)


@dataclass(frozen=True)
class Choice:
    """One object a form opens with."""

    # A tool is known by its source and name, everything else by a UUID.
    id: UUID | str
    # As the console shows it.
    name: str
    # A repository names the tracker it belongs to.
    tracker: "Choice | None" = None
    # The shipped reviewer, which has a setup page of its own.
    reviewer: bool = False
    # The arguments of a tool a rule can compare, with the type of each.
    arguments: Mapping[str, str] | None = None


@dataclass(frozen=True)
class Resolved:
    """A form with its choices made."""

    destination: str
    fields: dict[str, str]
    # The id behind each chosen value, by field.
    chosen: dict[str, str]


def chosen(stored: Mapping[str, object]) -> dict[str, str]:
    """Read the chosen ids kept beside the values of a step."""
    kept = stored.get(CHOSEN)
    return dict(kept) if isinstance(kept, dict) else {}


def presets(db: Session, user: models.User) -> list[models.Flow]:
    """Read every preset the New flow page lists for this person."""
    found: list[models.Flow] = []
    while True:
        page = flow_creation.presets(db, user, "", len(found), False)
        assert isinstance(page, list)
        found += page
        if len(page) < 50:
            return found


def _preset(db: Session, user: models.User, wanted: str) -> Choice:
    """Find a preset by the name on the page or by its shipped id."""
    text = " ".join(wanted.split()).casefold()
    if text == REVIEWER_LABEL:
        text = REVIEWER
    title = PRESET_SLUGS.get(text, "").casefold()
    rows = presets(db, user)
    named = [row for row in rows if row.name.casefold() in {text, title}]
    if not named and title:
        # The account's own copy takes the place of the shipped one.
        sources = account_inventory.shipped_presets(
            db, {row.source_preset_id for row in rows if row.source_preset_id}
        )
        named = [
            row
            for row in rows
            if sources.get(row.source_preset_id, "").casefold() == title
        ]
    if not named:
        close = [row for row in rows if text in row.name.casefold()]
        named = close if len(close) == 1 else []
    if not named:
        shipped = sorted(row.name for row in rows if row.account_id is None)
        raise ToolError(
            "No preset has this name. The presets of this release are: "
            f"{', '.join(shipped)}."
        )
    # The account's own copy first, as the page lists it.
    row = next((row for row in named if row.account_id is not None), named[0])
    return Choice(
        id=row.id,
        name=row.name,
        reviewer=row.account_id is None
        and PRESET_SLUGS_BY_NAME.get(row.name) == REVIEWER,
    )


def _tracker(db: Session, user: models.User, wanted: str) -> Choice:
    """Find a tracker by its name, or by its provider when it is the only one."""
    text = " ".join(wanted.split()).casefold()
    rows = account_inventory.trackers(db, user.account_id)
    named = [row for row in rows if row.name.casefold() == text] or [
        row
        for row in rows
        if text in {row.tracker_type, PROVIDERS.get(row.tracker_type, "").casefold()}
    ]
    if len(named) != 1:
        kinds = ", ".join(
            sorted({PROVIDERS.get(row.tracker_type, "another kind") for row in rows})
        )
        raise ToolError(
            ("More than one tracker matches. " if named else "No tracker matches. ")
            + (f"Connected: {kinds}. " if kinds else "None is connected yet. ")
            + "Leave the field out, or name the repository instead."
        )
    return Choice(id=named[0].id, name=named[0].name)


def repository_names(
    db: Session, account_id: UUID, *, limit: int = NAMED
) -> tuple[list[account_inventory.Repository], int]:
    """Read the first repositories whose path can be said, and the whole count."""
    rows, total = account_inventory.repositories(db, account_id, limit=limit)
    return [row for row in rows if REPOSITORY.fullmatch(row.name)], total


def _repository(
    db: Session, user: models.User, wanted: str, tracker: Choice | None, review: bool
) -> Choice:
    """Find one repository by its path, or by the last part of it."""
    rows = account_inventory.find_repositories(
        db,
        user.account_id,
        wanted,
        tracker_id=UUID(str(tracker.id)) if tracker else None,
        limit=NAMED,
    )
    text = wanted.strip().casefold()
    whole = [row for row in rows if row.name.casefold() == text]
    rows = whole or rows
    if len(rows) != 1:
        known, total = repository_names(db, user.account_id)
        names = [row.name for row in rows if REPOSITORY.fullmatch(row.name)] or [
            row.name for row in known
        ]
        raise ToolError(
            (
                "More than one repository matches: "
                if rows
                else "No repository matches. "
                + (f"There are {total}, for example: " if total else "")
            )
            + (f"{', '.join(names)}." if names else "None is connected yet.")
            + " Use one of these names, or leave the field out."
        )
    row = rows[0]
    if review and row.tracker_type not in CODE_HOSTS:
        raise ToolError(
            f"Reviews run on {', '.join(CODE_HOSTS.values())}. This project is in "
            f"{PROVIDERS.get(row.tracker_type, 'another kind of tracker')}."
        )
    return Choice(row.id, row.name, Choice(row.tracker_id, row.tracker))


def budget_name(row: account_inventory.Budget) -> str:
    """Name a budget by what it covers. A name a member typed is not in it."""
    model = " for one model name" if row.alias and row.scope != "ai_model" else ""
    return f"{SCOPES.get(row.scope, 'Other')}{model}, {PERIODS[row.period]}"


def _budget(db: Session, user: models.User, wanted: str) -> Choice:
    """Find a budget by what it covers and its period, or by the name it shows."""
    rows = account_inventory.budgets(
        db, user.account_id, now=datetime.now(UTC), limit=MOST_BUDGETS
    )
    words = {
        _BUDGET_WORDS.get(word, word) for word in _WORD.findall(wanted.casefold())
    } - _BUDGET_FILLER

    def known(row: account_inventory.Budget) -> set[str]:
        """Every word this budget may be called by."""
        text = f"{budget_name(row)} {row.name} {row.alias}"
        return set(_WORD.findall(text.casefold()))

    named = [row for row in rows if words <= known(row)]
    if len(named) > 1:
        # "account" alone means the budget over everything the account spends.
        plain = [row for row in named if row.scope == "account" and not row.alias]
        named = plain if len(plain) == 1 and "account" in words else named
    if len(named) != 1:
        names = sorted({budget_name(row) for row in named or rows})[:NAMED]
        raise ToolError(
            ("More than one budget matches: " if named else "No budget matches. ")
            + (
                f"{'; '.join(names)}. Name what it covers and its period."
                if names
                else f"None is set. Use {BUDGET_NEW}."
            )
        )
    row = named[0]
    shown = row.name if row.scope != "account" else "Account"
    return Choice(row.id, f"{shown}, {PERIODS[row.period]}")


def _tool(db: Session, user: models.User, wanted: str) -> Choice:
    """Find the one tool with this name among those the rule editor lists."""
    from preloop.api.endpoints.console_rules import inventory

    text = wanted.strip()
    rows = [row for row in inventory(db, user) if not row["unavailable"]]
    named = [row for row in rows if text in (row["id"], row["name"])]
    if len(named) == 1:
        row = named[0]
        return Choice(row["id"], row["name"], arguments=row["fields"])
    words = set(_WORD.findall(text.casefold()))
    close = sorted(
        {row["name"] for row in rows if words & set(_WORD.findall(row["name"].lower()))}
    )[:NAMED]
    raise ToolError(
        (
            "More than one source has a tool with this name. "
            if named
            else "No tool the rule editor lists has this name. "
            + (f"Close names: {', '.join(close)}. " if close else "")
        )
        + "Use an exact name, or leave tool and condition out and say in "
        "not_covered what the person still has to choose."
    )


_NUMBERS = frozenset({"integer", "number"})
_ORDERED = frozenset({">", ">=", "<", "<="})
_PLAIN = frozenset({"==", "!="})


def _condition(text: str, tool: Choice | None) -> str:
    """Check a condition against the arguments of the tool it is for.

    Raises:
        ToolError: The editor cannot express it for this tool. It says what
            the tool can be asked about.
    """
    found = condition(registry()[RULE].fields["condition"], text)
    if tool is None or tool.arguments is None or found is None:
        raise ToolError("A condition needs the tool it is about. Send both.")
    otherwise = (
        " If none fits, leave condition out and say in not_covered what the "
        "person asked for."
    )
    kind = tool.arguments.get(found.argument)
    if kind is None:
        known = ", ".join(sorted(tool.arguments)[:NAMED])
        raise ToolError(
            "This tool has no such argument a rule can compare. "
            + (f"It has: {known}." if known else "It has none.")
            + otherwise
        )
    fits = _PLAIN
    if kind in _NUMBERS:
        fits = _PLAIN | _ORDERED
    elif kind == "string":
        fits = frozenset(registry()[RULE].fields["condition"].choices) - _ORDERED
    if found.comparison not in fits:
        raise ToolError(
            f"This argument is a {kind}. It takes: {', '.join(sorted(fits))}."
            + otherwise
        )
    if (kind in _NUMBERS and not _NUMBER.fullmatch(found.value)) or (
        kind == "integer" and "." in found.value
    ):
        raise ToolError(f"This argument is a {kind}. The value is not.")
    if kind == "boolean" and found.value not in {"true", "false"}:
        raise ToolError("This argument is true or false.")
    return found.text()


def _account_budget(db: Session, user: models.User) -> Choice | None:
    """The budget a new account budget would collide with: the monthly one."""
    for row in account_inventory.budgets(
        db, user.account_id, now=datetime.now(UTC), limit=MOST_BUDGETS
    ):
        if row.scope == "account" and not row.alias and row.period == "monthly":
            return Choice(row.id, "Account, monthly")
    return None


def _allowed(kind: PickKind, allowed: Callable[[str], bool]) -> bool:
    """Whether the person may see the list a field chooses from."""
    return all(allowed(permission) for permission in SEES[kind])


def shipped(
    db: Session, user: models.User, allowed: Callable[[str], bool], slug: str
) -> Choice | None:
    """Find a shipped preset for an offer the server itself makes."""
    if not _allowed("preset", allowed):
        return None
    try:
        return _preset(db, user, slug)
    except ToolError:
        return None


def only_repository(
    db: Session, user: models.User, allowed: Callable[[str], bool]
) -> Choice | None:
    """The repository to start with when the account has exactly one."""
    if not _allowed("repository", allowed):
        return None
    rows, total = account_inventory.repositories(db, user.account_id, limit=2)
    if total != 1 or rows[0].tracker_type not in CODE_HOSTS:
        return None
    row = rows[0]
    return Choice(row.id, row.name, Choice(row.tracker_id, row.tracker))


def resolve(
    db: Session,
    user: models.User,
    allowed: Callable[[str], bool],
    destination: str,
    fields: Mapping[str, str],
) -> Resolved:
    """Make the choices of a form, and move to the form that takes them.

    The shipped reviewer preset has a setup page of its own, and an account
    that already has a monthly budget edits it instead of adding a second.

    Args:
        db: Session to read with. Nothing is written.
        user: The person the form is for. Only what they may see is searched.
        allowed: Whether the person holds a permission now.
        destination: The form the agent named.
        fields: Its values, each already checked against the registry.

    Returns:
        The form to open, its values as the console shows them and the ids.

    Raises:
        ToolError: A name matches nothing or several things. It says which
            names work and never repeats the one that did not.
    """
    values = dict(fields)
    picks: dict[str, Choice] = {}
    for kind in ("preset", "tracker", "repository", "budget", "tool"):
        for name, field in registry()[destination].fields.items():
            if field.pick != kind or name not in values:
                continue
            if not _allowed(kind, allowed):
                raise ToolError(
                    f"This person cannot see the list for {name}. Leave it out."
                )
            wanted = values[name]
            if kind == "preset":
                if wanted.strip().casefold() in {"blank", "start blank"}:
                    raise ToolError("Leave the preset out for a blank flow.")
                picks[name] = _preset(db, user, wanted)
            elif kind == "tracker":
                picks[name] = _tracker(db, user, wanted)
            elif kind == "repository":
                review = destination == REVIEW or any(
                    choice.reviewer for choice in picks.values()
                )
                picks[name] = _repository(
                    db, user, wanted, picks.get("tracker"), review
                )
            elif kind == "budget":
                picks[name] = _budget(db, user, wanted)
            else:
                picks[name] = _tool(db, user, wanted)
    if "condition" in values:
        values["condition"] = _condition(values["condition"], picks.get("tool"))
    if destination == FLOW and (preset := picks.get("preset")) and preset.reviewer:
        destination = REVIEW
        del picks["preset"]
        values = {name: values[name] for name in picks}
    elif destination == BUDGET_NEW and values.get("applies_to") == "account":
        if _allowed("budget", allowed) and (existing := _account_budget(db, user)):
            destination, picks = BUDGET_EDIT, {"budget": existing}
            values.pop("applies_to")
    spec = registry()[destination]
    repository = picks.get("repository")
    if repository and repository.tracker and "tracker" in spec.fields:
        # The page needs both, and the repository already says which.
        picks["tracker"] = repository.tracker
    missing = [
        name
        for name, field in spec.fields.items()
        if field.required and name not in picks
    ]
    if missing:
        raise ToolError(f"This form needs {', '.join(missing)}.")
    values.update({name: choice.name for name, choice in picks.items()})
    return Resolved(
        destination,
        {name: values[name] for name in spec.fields if name in values},
        {name: str(choice.id) for name, choice in picks.items()},
    )
