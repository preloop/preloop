"""Private review, the run, and one publication as the person who approved it.

An issue is either handed to GitHub's own form, or published here with the
person's authorisation. A pull request needs two approvals: the description
before a run starts, and the exact change before anything is published. The
authorisation is asked for at the last confirmation and used once.
"""

import hmac
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol
from urllib.parse import quote as quote_text, urlencode
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    access_request,
    contribution,
    crud_audit_log,
    flow_conversation,
    governance_review,
)
from preloop.services import (
    builtin_conversation as agent,
    contribution_app,
    contribution_github as github,
    contribution_publisher as public,
    contribution_text,
)
from preloop.services.agent_holds import digest

REVIEW = "Review the change again."
PRIVATE = "Remove the highlighted private text."
# An issue the person submits on GitHub's own form, as themselves.
BROWSER = "browser"
# Published from here, with the person's own GitHub authorisation.
PERSON = "person"
HANDED_OVER = "handed_over"
AUTHORIZING = "authorizing"
CHANGE_READY = "change_ready"
PENDING = "publication_pending"
KEEP = "Remove or keep each highlighted name."
LOGIN = "Enter the GitHub name you publish under."
ACCOUNT = "Confirm that you publish under another GitHub account than before."
DRAFTS = "You started twenty drafts today. Try again tomorrow."
EMPTY = "Write a title and a description."
# A GitHub login: letters, digits and single hyphens, at most 39 characters.
# A GitHub account name: letters, digits and single hyphens inside it.
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
# A link longer than this is cut off by some browsers and by GitHub.
MAX_LINK = 6000
MISSING = "This draft belongs to another person or an account you left."

# The most one run may cost, reserved before it starts.
CEILING = "PRELOOP_CONTRIBUTIONS_RUN_USD"
DEFAULT_CEILING = Decimal("2.00")
OPEN_PULLS = 1
DAILY_RUNS = 2
WEEKLY_ISSUES = 3
# Drafts one person, or their agent, may start in a day. Each is a row.
DAILY_DRAFTS = 20
# A run that was approved and did not start within this time is given up.
START_MINUTES = 30
# How long a prepared change waits for the person's second approval.
CHANGE_HOURS = 24


@dataclass(frozen=True)
class Resources:
    """Trusted local configuration, never supplied by a client or a model.

    Attributes:
        runner: Runs the reserved contribution flow in isolation.
        where: Where that run executes, in words the person reads.
        ceiling: The most one run may cost. None uses the installation's.
        pays: Who is charged for the attempt.
        estimate: What a run usually costs, where the price is known.
        budget_allowed: Whether the ceiling fits what the payer has left.
        egress: Hosts the run reaches besides the public ones: the model.
        reserve: Holds the ceiling before the run starts. False refuses it.
        settle: Ends the hold with the measured cost, or releases it.
    """

    runner: public.Runner | None = None
    where: str | None = None
    ceiling: Decimal | None = None
    pays: Literal["account", "installation", "own_model"] = "installation"
    estimate: str | None = None
    budget_allowed: bool = False
    egress: tuple[str, ...] = ()
    reserve: Callable[[models.User, UUID, Decimal], bool] | None = None
    settle: Callable[[UUID, Decimal | None, bool], None] | None = None


class Funding(Protocol):
    """Read local policy only. The selected runner must enforce its own budget."""

    def __call__(self, user: models.User, model_id: UUID) -> Resources: ...


def unavailable(user: models.User, model_id: UUID) -> Resources:
    """No installation implicitly enables a run or its funding."""
    return Resources()


def ceiling(resources: Resources) -> Decimal:
    """Return the most one run may cost on this installation."""
    chosen = resources.ceiling
    if isinstance(chosen, Decimal) and chosen.is_finite() and chosen > 0:
        return chosen
    try:
        chosen = Decimal(os.getenv(CEILING, "").strip())
    except InvalidOperation:
        return DEFAULT_CEILING
    return chosen if chosen.is_finite() and chosen > 0 else DEFAULT_CEILING


def access(
    db: Session, user: models.User, conversation_id: UUID, *, lock: bool = False
) -> dict[str, Any]:
    """Re-check frame, rollout, model, emergency stop, rights and ownership."""
    try:
        user = access_request.member(db, user.account_id, user.id, lock=lock)
    except LookupError as exc:
        raise HTTPException(404, MISSING) from exc
    state = agent.eligibility(db, user, lock=lock)
    if not state["available"]:
        raise HTTPException(403, "The Preloop agent is unavailable.")
    thread = flow_conversation.get(db, conversation_id, user.account_id, lock=lock)
    if (
        not thread
        or thread.owner_user_id != user.id
        or thread.flow_id != state["flow_id"]
    ):
        raise HTTPException(404, MISSING)
    return state


def private_words(user: models.User, state: dict[str, Any]) -> tuple[str, ...]:
    """Compare locally without placing identities in runner input."""
    return (
        user.full_name or "",
        user.username,
        user.email,
        state["account"] or "",
        str(user.id),
        str(user.account_id),
    )


def publishing(state: dict[str, Any]) -> contribution_app.App | None:
    """Return the app to publish with, when operator and account both allow."""
    return contribution_app.app() if state.get("publish") else None


def _waiting(row: models.Contribution, now: datetime) -> bool:
    """Whether GitHub may still answer for the code this row waits on."""
    if row.status != AUTHORIZING:
        return False
    waiting = row.result.get("grant")
    if waiting:
        return contribution_app.pending(waiting, now)
    # The code was not issued yet. It is asked for on the next check.
    asked = row.result.get("authorizing_at")
    return bool(
        asked
        and datetime.fromisoformat(asked)
        + timedelta(seconds=contribution_app.MAX_SECONDS)
        > now
    )


def _counts(
    db: Session,
    user: models.User,
    now: datetime,
    skip: UUID | None,
    reserved: bool = True,
) -> tuple[int, int]:
    """Count this person's runs of the last day and issues of the last week.

    Each is one statement over its window. Drafts are not read at all, so
    their number cannot hide a publication or a run from the count.

    Args:
        db: Session to read with.
        user: The person.
        now: The time of the count.
        skip: A row that does not count against itself.
        reserved: Also count issues that wait for the person's code on
            GitHub, so that confirming several drafts cannot pass the limit.

    Returns:
        The runs and the issues.
    """
    runs = contribution.runs_started(db, user, now - timedelta(days=1), skip)
    issues = contribution.issues_published(db, user, now - timedelta(days=7), skip)
    if reserved:
        recent = now - timedelta(seconds=contribution_app.MAX_SECONDS + 60)
        issues += sum(
            row.id != skip and row.review.get("kind") == "issue" and _waiting(row, now)
            for row in contribution.waiting(db, user, recent)
        )
    return runs, issues


def room(db: Session, user: models.User) -> None:
    """Refuse another draft once a person started the day's number of them.

    Raises:
        HTTPException: The day's drafts are used up.
    """
    since = datetime.now(UTC) - timedelta(days=1)
    if contribution.drafts_started(db, user, since) >= DAILY_DRAFTS:
        raise HTTPException(429, DRAFTS)


def funding(
    db: Session,
    user: models.User,
    state: dict[str, Any],
    resources: Resources,
    kind: public.Kind,
    now: datetime,
    via: str = BROWSER,
    skip: UUID | None = None,
) -> dict[str, Any]:
    """Quote the path, the cost and the limits. Reserve and send nothing.

    Args:
        db: Session to read with.
        user: The person the draft belongs to.
        state: The agent's current state for this person.
        resources: The installation's local policy.
        kind: An issue or a pull request.
        now: The time of the quote.
        via: How the person wants an issue to get there.
        skip: The draft being quoted, which does not count against itself.

    Returns:
        What the review shows, and ``blocked`` with the reason when the
        person cannot confirm.
    """
    mode = governance_review.deployment_mode()
    known = publishing(state)
    quote: dict[str, Any] = {"mode": mode, "publish": bool(known)}
    if kind == "issue" and (via != PERSON or not known):
        # The person submits it on GitHub themselves. Nothing is sent from
        # here, so nothing has to be configured or funded.
        return dict(**quote, path=BROWSER, blocked=None)
    quote["path"] = PERSON
    reason = None
    runs, issues = _counts(db, user, now, skip) if known else (0, 0)
    if not known:
        reason = "publishing_off"
    elif kind == "issue":
        if issues >= WEEKLY_ISSUES:
            reason = "weekly_issues"
    else:
        quote.update(
            where=resources.where,
            model=state["model"],
            ceiling=f"{ceiling(resources):.2f}",
            pays=resources.pays,
            estimate=resources.estimate if state["can_cost"] else None,
        )
        if not resources.runner or not resources.where:
            reason = "runner"
        elif contribution.open_pull(db, user, skip):
            reason = "open_pull"
        elif runs >= DAILY_RUNS:
            reason = "daily_runs"
        elif resources.budget_allowed is not True:
            reason = "ceiling"
    return dict(**quote, blocked=reason)


def public_names(
    db: Session, user: models.User, state: dict[str, Any]
) -> dict[str, str]:
    """List the names a person decides about, by what each one is.

    Built from this account and compared on this server only.
    """
    names = {}
    for name in (user.full_name, user.username):
        if name:
            names[name] = "Your name"
    if state["account"]:
        names[state["account"]] = "Your organization"
    for name, kind in contribution.account_names(db, user.account_id).items():
        names.setdefault(name, kind)
    return names


def findings(
    db: Session, user: models.User, state: dict[str, Any], text: dict[str, Any]
) -> tuple[list[contribution_text.Finding], list[contribution_text.Finding]]:
    """Scan the exact title and description for what is blocked or flagged."""
    blocked = contribution_text.blocked(text["title"])
    blocked += [
        item
        for item in contribution_text.blocked(text["description"])
        if item not in blocked
    ]
    if "\n" in text["title"]:
        blocked.append(contribution_text.Finding("A title of more than one line", ""))
    flagged = contribution_text.flagged(
        text["title"] + "\n" + text["description"], public_names(db, user, state)
    )
    return blocked, flagged


def handover(row: models.Contribution) -> dict[str, Any]:
    """Build GitHub's own new-issue page from the approved bytes.

    Returns:
        The address, and whether the text was too long for it. The person
        then pastes the text, which the console puts on their clipboard.
    """
    data = row.review
    base = f"https://github.com/{data['repository']}/issues/new?"
    whole = base + urlencode(
        {"title": data["title"], "body": data["body"]}, quote_via=quote_text
    )
    if len(whole) <= MAX_LINK:
        return {"url": whole, "paste": False}
    return {
        "url": base + urlencode({"title": data["title"]}, quote_via=quote_text),
        "paste": True,
    }


def report_link(db: Session, row: models.Contribution, url: str) -> None:
    """Keep the link a person pasted back. Nothing is read from GitHub.

    Raises:
        HTTPException: The proposal was not handed over, or the link is not
            an issue of the public repository.
    """
    if row.status != HANDED_OVER:
        raise HTTPException(409, REVIEW)
    repository = row.review["repository"]
    match = re.fullmatch(
        rf"https://github\.com/{re.escape(repository)}/issues/(\d{{1,9}})/?(?:#[\w-]*)?",
        url.strip(),
    )
    if not match:
        raise HTTPException(
            422, f"Paste a link that starts with github.com/{repository}/issues/"
        )
    row.result = {**row.result, "reported": int(match[1])}
    contribution.save(db, row)
    db.commit()


def signature(row: models.Contribution) -> str:
    """Bind the final UTF-8 bytes, quote, operation key, identity and expiry.

    Once a change is ready it also binds every file, the commit it starts
    from and the names the person chose to keep in it.
    """
    parts: list[Any] = [
        "contribution.v1",
        str(row.id),
        str(row.account_id),
        str(row.user_id),
        str(row.conversation_id),
        row.expires_at.astimezone(UTC).isoformat(),
        row.review,
    ]
    change = (row.result or {}).get("prepared")
    if change:
        parts += [
            "change",
            change["digest"],
            sorted(change["keep"]),
            row.result["commit"],
        ]
    return digest(parts)


def _identity(
    db: Session,
    user: models.User,
    row: models.Contribution,
    login: str | None,
    other_account: bool,
) -> dict[str, Any]:
    """Describe the GitHub account a person says they publish under.

    The account of the person's last publication is remembered. Naming
    another one, or having entered the code as another one, has to be
    confirmed again in the review.

    Returns:
        The login, or None when it is not a GitHub name, and what changed.
    """
    before = contribution.last_identity(db, user)
    # Without a name the one of the last publication is offered. It is shown
    # in the review and signed like one the person typed.
    name = (login or "").strip().removeprefix("@") or (before[1] if before else "")
    name = name if _LOGIN.fullmatch(name) and "--" not in name else ""
    refused = ((row.result or {}).get("refusal") or {}).get("reason")
    changed = bool(
        before
        and name
        and (before[1].casefold() != name.casefold() or refused == "account_changed")
    )
    return {
        "login": name or None,
        "account": {
            "was": before[1] if before else None,
            "changed": changed,
            "accepted": changed and other_account,
        },
    }


def preview(
    db: Session,
    user: models.User,
    row: models.Contribution,
    state: dict[str, Any],
    resources: Resources,
    title: str,
    description: str,
    kind: public.Kind,
    keep: Sequence[str] = (),
    via: str = BROWSER,
    login: str | None = None,
    other_account: bool = False,
) -> None:
    """Replace a private draft. Each edit invalidates every earlier review.

    A draft with blocked text is stored so the person can see and fix it. It
    cannot be confirmed. Only names that are really in the text can be kept.
    The title is brought to one line with single spaces, and the description
    loses the empty space around it, before anything is signed: what GitHub
    stores is then what the person approved.

    Raises:
        HTTPException: Nothing is left of the title or the description.
    """
    now = datetime.now(UTC)
    private_run = row.review.get("private_run")
    if private_run and kind != "issue":
        raise HTTPException(409, "Private code requires a separate public issue.")
    quoted = funding(db, user, state, resources, kind, now, via, row.id)
    title = " ".join(title.split())
    description = description.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not title or not description:
        raise HTTPException(422, EMPTY)
    text = {"title": title, "description": description}
    blocked, flagged = findings(db, user, state, text)
    wanted = {name.lower() for name in keep}
    person = quoted["path"] == PERSON
    identity = (
        _identity(db, user, row, login, other_account)
        if person
        else {"login": None, "account": None}
    )
    row.expires_at = now + timedelta(minutes=15)
    row.review = dict(
        **text,
        # What Preloop publishes says how it was prepared. What the person
        # posts on GitHub's form is theirs alone.
        body=description + ("\n\n" + public.LINE if person else ""),
        private_run=private_run,
        prepared_by=row.review.get("prepared_by", "person"),
        suggested=row.review.get("suggested"),
        repository=public.destination(),
        kind=kind,
        key=uuid4().hex,
        scope=state["revision"],
        funding=quoted,
        blocked=[asdict(item) for item in blocked],
        flagged=[asdict(item) for item in flagged],
        keep=[item.text for item in flagged if item.text.lower() in wanted],
        **identity,
        # Read by the previous release while both serve. Always empty now.
        # To be removed with the release after this one.
        credit=None,
        bot=None,
    )
    row.revision = signature(row)
    contribution.save(db, row)


def _check(
    db: Session, user: models.User, row: models.Contribution, state: dict[str, Any]
) -> None:
    """Scan the approved bytes again. A new name in the account counts too.

    Raises:
        HTTPException: Something is blocked, or a name was not kept.
    """
    data = row.review
    blocked, flagged = findings(db, user, state, data)
    suffix = "\n\n" + public.LINE if data["funding"]["path"] == PERSON else ""
    if (
        blocked
        or data["body"] != data["description"] + suffix
        or data["repository"] != public.destination()
    ):
        raise HTTPException(422, PRIVATE)
    kept = {name.lower() for name in data["keep"]}
    if any(item.text.lower() not in kept for item in flagged):
        raise HTTPException(422, KEEP)
    if data["funding"]["path"] == PERSON:
        # Who publishes is part of what was approved.
        account = data.get("account") or {}
        if not data.get("login"):
            raise HTTPException(422, LOGIN)
        if account.get("changed") and not account.get("accepted"):
            raise HTTPException(422, ACCOUNT)


def keep_in_change(
    db: Session,
    user: models.User,
    row: models.Contribution,
    keep: Sequence[str],
    login: str | None = None,
    other_account: bool = False,
) -> None:
    """Record what can still be decided once a change is prepared.

    That is which account names stay in the changed files, and the GitHub
    account the person publishes under. Each is part of the approval, so it
    makes a new revision to review.
    """
    change = dict(row.result["prepared"])
    wanted = {name.lower() for name in keep}
    change["keep"] = [
        item["text"] for item in change["flagged"] if item["text"].lower() in wanted
    ]
    row.result = {**row.result, "prepared": change}
    if login is not None:
        row.review = {
            **row.review,
            **_identity(db, user, row, login, other_account),
        }
    row.revision = signature(row)
    contribution.save(db, row)


def confirm(
    db: Session,
    user: models.User,
    row: models.Contribution,
    revision: str,
    state: dict[str, Any],
    resources: Resources,
) -> bool:
    """Consume one signed review and commit a durable operation before dispatch.

    Returns:
        True when the caller continues the operation: starts the run, or asks
        GitHub for the code the person enters.
    """
    if not hmac.compare_digest(row.revision, revision) or not hmac.compare_digest(
        row.revision, signature(row)
    ):
        raise HTTPException(409, REVIEW)
    now = datetime.now(UTC)
    if row.status == CHANGE_READY:
        return _approve_change(db, user, row, state, now)
    if row.confirmed_at:
        return False
    data = row.review
    path = data["funding"]["path"]
    quote = funding(db, user, state, resources, data["kind"], now, path, row.id)
    if (
        row.status != "draft"
        or row.expires_at <= now
        or quote["blocked"]
        or quote != data["funding"]
        or state["revision"] != data["scope"]
    ):
        raise HTTPException(409, REVIEW)
    _check(db, user, row, state)
    if path == BROWSER:
        # The end of what this server does. The person submits it on GitHub.
        row.status, row.confirmed_at = HANDED_OVER, now
        contribution.save(db, row)
        db.commit()
        return False
    if data["kind"] == "pull":
        amount = ceiling(resources)
        if resources.reserve and not resources.reserve(user, row.id, amount):
            raise HTTPException(409, REVIEW)
        row.status = "confirmed"
        row.result = {**row.result, "run_at": now.isoformat(), "refusal": None}
    else:
        row.status = AUTHORIZING
        row.result = {
            **row.result,
            "refusal": None,
            "authorizing_at": now.isoformat(),
        }
    row.confirmed_at = now
    contribution.save(db, row)
    db.commit()
    return True


def _approve_change(
    db: Session,
    user: models.User,
    row: models.Contribution,
    state: dict[str, Any],
    now: datetime,
) -> bool:
    """Take the second approval: the exact files, scanned once more.

    Raises:
        HTTPException: The change expired, publishing was turned off, a name
            in it was not decided, or something in it may not be public.
    """
    change = row.result["prepared"]
    if row.expires_at <= now or not publishing(state):
        raise HTTPException(409, REVIEW)
    _check(db, user, row, state)
    kept = {name.lower() for name in change["keep"]}
    if any(item["text"].lower() not in kept for item in change["flagged"]):
        raise HTTPException(422, KEEP)
    private = private_words(user, state)
    if any(
        public.unsafe(item["path"] + "\n" + item["added"], private)
        for item in change["diff"]
    ):
        raise HTTPException(422, PRIVATE)
    row.status = AUTHORIZING
    row.result = {**row.result, "refusal": None, "authorizing_at": now.isoformat()}
    contribution.save(db, row)
    db.commit()
    return True


def _slim(change: dict[str, Any] | None) -> dict[str, Any] | None:
    """Keep what the approval was signed over, and none of the file contents."""
    if not change:
        return None
    return {"digest": change["digest"], "keep": change["keep"]}


def discard(db: Session, row: models.Contribution, status: str) -> None:
    """Drop the prepared files, and the text when cancelled. Nothing is public."""
    row.status = status
    row.review = {} if status == "cancelled" else row.review
    row.result = {
        **{key: value for key, value in row.result.items() if key != "grant"},
        "prepared": _slim(row.result.get("prepared")),
    }
    contribution.save(db, row)
    db.commit()


def expire(db: Session, row: models.Contribution) -> bool:
    """Discard a prepared change nobody approved or published in time.

    A change whose second approval was given but whose code was never
    entered on GitHub is discarded at the same moment.

    Returns:
        True when the files were discarded now.
    """
    held = row.status == CHANGE_READY or (
        row.status == AUTHORIZING and "diff" in (row.result.get("prepared") or {})
    )
    if not held or row.expires_at > datetime.now(UTC):
        return False
    discard(db, row, "expired")
    return True


def stalled(db: Session, row: models.Contribution, policy: Funding) -> bool:
    """Give up a run that was approved and never started, or never came back.

    Without this the row would keep its place as the person's one open pull
    request, and the hold on the ceiling, for good.

    Returns:
        True when the row was ended now.
    """
    if row.status not in {"confirmed", "running"} or not row.result.get("run_at"):
        return False
    age = datetime.now(UTC) - datetime.fromisoformat(row.result["run_at"])
    dispatched = bool(row.result.get("dispatched"))
    if not dispatched and age >= timedelta(minutes=START_MINUTES):
        # Nothing was ever sent to a runner, so the hold is released whole.
        _settle(policy_resources(db, row, policy), row, None, False)
        _finish(db, row, "failed", refusal={"reason": "not_started"})
        return True
    if dispatched and age >= timedelta(hours=CHANGE_HOURS):
        _settle(policy_resources(db, row, policy), row, None, True)
        _finish(db, row, "failed", started=True, refusal={"reason": "run"})
        return True
    return False


def lapse(db: Session, row: models.Contribution) -> bool:
    """Return an authorisation nobody finished to the review.

    The code can no longer be entered, so nothing can be published with it.
    The approved text or change stays for another try.

    Returns:
        True when the row went back to the review now.
    """
    if row.status != AUTHORIZING or _waiting(row, datetime.now(UTC)):
        return False
    _back(db, row, "expired")
    return True


def audit(db: Session, row: models.Contribution, status: str, **details: Any) -> None:
    """Record one step of a publication in the account's audit log.

    Args:
        db: A session that holds the row. The caller commits.
        row: The contribution.
        status: ``pending`` before the write, then ``success`` once what is
            public was read back, ``refused`` or ``failed``.
        **details: What is known at this step. Never a credential.
    """
    crud_audit_log.log_action(
        db,
        account_id=row.account_id,
        user_id=row.user_id,
        action="contribution.publish",
        resource_type="contribution",
        resource_id=str(row.id),
        status=status,
        conversation_id=row.conversation_id,
        details={
            "kind": row.review.get("kind"),
            "repository": row.review.get("repository"),
            "github_id": row.result.get("github_id"),
            "github_login": row.result.get("login"),
            **details,
        },
        commit=False,
    )


def _finish(db: Session, row: models.Contribution, status: str, **facts: Any) -> None:
    """Commit a checkpoint before crossing either external boundary."""
    row.status = status
    row.result = {**row.result, **facts}
    contribution.save(db, row)
    db.commit()


def _authorize(
    db: Session, row: models.Contribution, policy: Funding
) -> tuple[Resources, tuple[str, ...], models.User, dict[str, Any]]:
    """Stop a queued operation if permission or reviewed resources changed."""
    try:
        user = access_request.member(db, row.account_id, row.user_id, lock=True)
    except LookupError as exc:
        raise HTTPException(403, MISSING) from exc
    state = access(db, user, row.conversation_id, lock=True)
    data = row.review
    resources = policy(user, state["model_id"])
    if (
        row.revision != signature(row)
        or data["funding"]["path"] != PERSON
        or not publishing(state)
        or data["repository"] != public.destination()
    ):
        raise HTTPException(409, REVIEW)
    if row.status in {"confirmed", "running"}:
        quote = funding(db, user, state, resources, "pull", datetime.now(UTC), PERSON)
        if (
            data["scope"] != state["revision"]
            or not resources.runner
            or any(
                quote.get(field) != data["funding"].get(field)
                for field in ("mode", "where", "model", "ceiling", "pays")
            )
        ):
            raise HTTPException(409, REVIEW)
    return resources, private_words(user, state), user, state


def public_request(row: models.Contribution) -> public.PublicRequest:
    """Copy the allowlisted public fields from the authenticated review."""
    data = row.review
    return public.PublicRequest(
        data["key"],
        data["kind"],
        data["title"],
        data["body"],
        data["repository"],
        row.result.get("commit"),
    )


def _settle(
    resources: Resources, row: models.Contribution, run: Any, started: bool
) -> None:
    """End the hold on the ceiling. A failed release is retried by the host."""
    if resources.settle:
        resources.settle(row.id, getattr(run, "cost", None), started)


def advance(db: Session, request_id: UUID, policy: Funding) -> None:
    """Start the approved run once, or read its result. Publish nothing.

    An operation checkpoint survives a lost response. No database lock is
    held during transport. A second worker may look up the same run but must
    acquire its lock again before recording the result.
    """
    row = contribution.by_operation(db, request_id)
    if not row or row.status not in {"confirmed", "running"}:
        return
    try:
        resources, _, _, _ = _authorize(db, row, policy)
    except HTTPException:
        if not row.result.get("dispatched"):
            _settle(policy_resources(db, row, policy), row, None, False)
            _finish(db, row, "failed", refusal={"reason": "access"})
        return
    if not row.result.get("commit"):
        repository = row.review["repository"]
        db.commit()
        with contribution_app.client() as http:
            commit = github.head_commit(repository, http)
        row = contribution.by_operation(db, request_id)
        if not row or row.status != "confirmed" or not commit:
            # GitHub may answer the next time the person checks.
            return
        _finish(db, row, row.status, commit=row.result.get("commit") or commit)
    request = public_request(row)
    runner = resources.runner
    assert runner is not None
    egress = public.PUBLIC_HOSTS + tuple(resources.egress)
    first = not row.result.get("dispatched")
    _finish(db, row, row.status, dispatched=True)
    try:
        run = (
            runner.start(request, ceiling=ceiling(resources), egress=egress)
            if first
            else runner.lookup(request.key)
        )
    except OSError:
        # Only a positive refusal can release the hold. The owner can look up
        # an ambiguous start without submitting the job again.
        return
    if not isinstance(run, public.RunReceipt) or run.key != request.key:
        return
    before: dict[str, str | None] = {}
    prepared: _Prepared | None = None
    if run.state == "ready" and public.shaped(run):
        try:
            with contribution_app.client() as http:
                for path, _ in run.files:
                    before[path] = github.source(
                        request.repository, str(request.commit), path, http
                    )
        except (OSError, httpx.HTTPError):
            return
        # A file the run returned unchanged is not part of the change.
        run = public.differing(run, before)
        # Compared and scanned once, here, while no row is locked: a large
        # change takes time, and the person's other requests must not wait.
        prepared = _prepare(db, row.account_id, row.user_id, run, before)
    row = contribution.by_operation(db, request_id)
    if not row or row.status not in {"confirmed", "running"}:
        return
    if run.state == "refused" and row.status == "running":
        return
    started = run.state != "refused"
    if run.state == "running":
        _finish(db, row, "running", started=True)
        return
    if run.state in {"refused", "failed", "private_code"}:
        _settle(resources, row, run, started)
        status = "private_code" if run.state == "private_code" else "failed"
        reason = "run" if started else "not_started"
        _finish(db, row, status, started=started, refusal={"reason": reason})
        return
    _settle(resources, row, run, True)
    try:
        resources, private, user, state = _authorize(db, row, policy)
    except HTTPException:
        _finish(db, row, "failed", started=True, refusal={"reason": "access"})
        return
    if not public.isolated(run, request, egress):
        _finish(db, row, "failed", started=True, refusal={"reason": "isolation"})
        return
    if isinstance(run.files, tuple) and not run.files:
        # Every returned file was the public one, byte for byte.
        _finish(db, row, "failed", started=True, refusal={"reason": "run"})
        return
    names = public_names(db, user, state)
    if not prepared or (prepared.private, prepared.names) != (private, names):
        # The account changed while the files were compared. Rare.
        prepared = _scan(run, before, private, names)
    if not prepared.passed:
        _finish(db, row, "failed", started=True, refusal={"reason": "checks"})
        return
    _offer(db, row, run.files, prepared)


@dataclass(frozen=True)
class _Prepared:
    """One result, compared and scanned once, with what it was scanned for."""

    changes: dict[str, public.Compared]
    private: tuple[str, ...]
    names: dict[str, str]
    passed: bool
    flagged: list[dict[str, str]]


def _scan(
    run: public.RunReceipt,
    before: dict[str, str | None],
    private: tuple[str, ...],
    names: dict[str, str],
) -> _Prepared:
    """Compare every file once, check it and find the account's names in it."""
    if not public.shaped(run):
        return _Prepared({}, private, names, False, [])
    changes = public.compared(run.files, before)
    passed = public.checked(run, private, before, changes)
    flagged = public.file_findings(run.files, before, names, changes) if passed else []
    return _Prepared(changes, private, names, passed, flagged)


def _prepare(
    db: Session,
    account_id: UUID,
    user_id: UUID,
    run: public.RunReceipt,
    before: dict[str, str | None],
) -> _Prepared | None:
    """Scan a result against the account as it is now, without any lock.

    Returns:
        The scan, or None when the owner cannot be read. The caller checks
        under its lock that the account is still the one scanned for.
    """
    try:
        user = access_request.member(db, account_id, user_id)
        state = agent.eligibility(db, user)
        if not state["available"]:
            return None
        private = private_words(user, state)
        names = public_names(db, user, state)
    except (LookupError, KeyError, HTTPException):
        return None
    return _scan(run, before, private, names)


def policy_resources(
    db: Session, row: models.Contribution, policy: Funding
) -> Resources:
    """Read the local policy for an operation whose owner may be gone."""
    try:
        user = access_request.member(db, row.account_id, row.user_id)
        return policy(user, agent.eligibility(db, user)["model_id"])
    except (LookupError, KeyError, HTTPException):
        return Resources()


def _offer(
    db: Session,
    row: models.Contribution,
    files: tuple[tuple[str, str], ...],
    prepared: _Prepared,
) -> None:
    """Store the checked files privately and sign them for the second approval."""
    now = datetime.now(UTC)
    row.expires_at = now + timedelta(hours=CHANGE_HOURS)
    row.status = CHANGE_READY
    row.result = {
        **row.result,
        "started": True,
        "refusal": None,
        "prepared": {
            "files": [list(item) for item in files],
            "diff": [
                {
                    "path": path,
                    "new": prepared.changes[path].new,
                    "diff": prepared.changes[path].diff,
                    "added": prepared.changes[path].added,
                    "notes": list(prepared.changes[path].notes),
                }
                for path, _ in files
            ],
            "flagged": prepared.flagged,
            "keep": [],
            "digest": public.files_digest(files),
            "blobs": github.blobs(files),
        },
    }
    row.revision = signature(row)
    contribution.save(db, row)
    db.commit()


def _back(
    db: Session,
    row: models.Contribution,
    reason: str,
    steps: Sequence[str] = (),
    **shown: Any,
) -> None:
    """Return to the review after a refusal. Nothing was opened.

    The authorisation is gone. The approved bytes are unchanged, so the
    person can confirm the same review again once the reason is dealt with.

    Args:
        db: A session that holds the row. This call commits.
        row: The contribution.
        reason: A fixed word the console turns into a sentence.
        steps: What the person still has to do on GitHub.
        **shown: What else the person is told about the refusal.
    """
    pull = bool(row.result.get("prepared"))
    result = {
        key: value
        for key, value in row.result.items()
        if key
        not in (
            "grant",
            "published_at",
            "blobs",
            "files_digest",
            "authorizing_at",
            "created",
        )
    }
    row.result = {
        **result,
        "refusal": {"reason": reason, "steps": list(steps), **shown},
    }
    row.status = CHANGE_READY if pull else "draft"
    if not pull:
        row.confirmed_at = None
    contribution.save(db, row)
    db.commit()


def cancel_authorization(db: Session, row: models.Contribution) -> None:
    """Stop waiting for GitHub because the person closed the step."""
    _back(db, row, "cancelled")


def authorize(
    db: Session, request_id: UUID, policy: Funding, secret: str | None = None
) -> None:
    """Ask GitHub for a code, or whether the person entered it, then publish.

    Each call talks to GitHub at most once before the token arrives. The
    token lives in this call only: it is used for one publication and
    dropped, whatever the outcome.

    Args:
        db: A session. This call commits.
        request_id: The contribution.
        policy: The installation's local policy.
        secret: The random key the person's open tab holds. The code GitHub
            is polled with is stored encrypted with it, so only a request
            from that tab can go on. Without it this call only tidies up.
    """
    row = contribution.by_operation(db, request_id)
    if not row or row.status != AUTHORIZING:
        return
    known = contribution_app.app()
    try:
        _authorize(db, row, policy)
    except HTTPException:
        _back(db, row, "access")
        return
    assert known is not None
    now = datetime.now(UTC)
    waiting = row.result.get("grant")
    if waiting and not contribution_app.pending(waiting, now):
        _back(db, row, "expired")
        return
    if not secret or (waiting and not contribution_app.opens(waiting, secret)):
        return
    if waiting and datetime.fromisoformat(waiting["next_at"]) > now:
        return
    asked_at = waiting["next_at"] if waiting else None
    if waiting:
        # One request at a time asks GitHub: the next waits a full interval.
        waiting = {
            **waiting,
            "next_at": (now + timedelta(seconds=waiting["interval"])).isoformat(),
        }
    # What this authorisation is asked for. If the person starts again in
    # the meantime, the token that arrives here is not used for the new try.
    asked = (row.revision, waiting["device"] if waiting else None)
    _finish(db, row, AUTHORIZING, **({"grant": waiting} if waiting else {}))
    with contribution_app.client() as http:
        if not waiting:
            try:
                started = contribution_app.begin(known, http, now, secret)
            except OSError:
                return
            row = contribution.by_operation(db, request_id)
            if row and row.status == AUTHORIZING and not row.result.get("grant"):
                _finish(db, row, AUTHORIZING, grant=started)
            return
        slower = {**waiting, "next_at": asked_at}
        try:
            grant = contribution_app.poll(known, slower, http, now, secret)
        except contribution_app.DeniedError as exc:
            row = contribution.by_operation(db, request_id)
            if row and row.status == AUTHORIZING:
                _back(db, row, str(exc))
            return
        if grant is None:
            if slower != waiting:
                row = contribution.by_operation(db, request_id)
                if row and row.status == AUTHORIZING:
                    _finish(db, row, AUTHORIZING, grant=slower)
            return
        try:
            _publish(db, request_id, known, grant, http, policy, asked)
        finally:
            grant.drop()


def _publish(
    db: Session,
    request_id: UUID,
    known: contribution_app.App,
    grant: contribution_app.Grant,
    http: httpx.Client,
    policy: Funding,
    asked: tuple[str, str | None],
) -> None:
    """Publish the approved bytes once, with a grant that is never stored."""
    from preloop.services import contribution_status
    from preloop.services.contribution_adapters import Upstream

    try:
        who = github.identify(known, grant, http)
    except github.RefusedError as exc:
        row = contribution.by_operation(db, request_id)
        if row and row.status == AUTHORIZING:
            _back(db, row, exc.reason)
        return
    row = contribution.by_operation(db, request_id)
    if (
        not row
        or row.status != AUTHORIZING
        or row.revision != asked[0]
        or (row.result.get("grant") or {}).get("device") != asked[1]
    ):
        return
    try:
        _, _, user, _ = _authorize(db, row, policy)
    except HTTPException:
        _back(db, row, "access")
        return
    # Who publishes is part of the approval. GitHub naming another account
    # than the one the person approved ends this before anything is written.
    wanted = str(row.review.get("login") or "")
    if not wanted or who.login.casefold() != wanted.casefold():
        audit(db, row, "refused", reason="other_account")
        _back(db, row, "other_account", login=who.login)
        return
    before = contribution.last_identity(db, user)
    accepted = (row.review.get("account") or {}).get("accepted")
    if before and before[0] != who.github_id and not accepted:
        audit(db, row, "refused", reason="account_changed")
        _back(db, row, "account_changed", login=who.login)
        return
    request = public_request(row)
    change = row.result.get("prepared") or {}
    files = tuple((path, text) for path, text in change.get("files", ()))
    if (request.kind == "pull") != bool(files):
        _back(db, row, "change")
        return
    now = datetime.now(UTC)
    # The person's row is locked here, so two publications of one person
    # cannot both take the last place of the week.
    if (
        request.kind == "issue"
        and _counts(db, user, now, row.id, reserved=False)[1] >= WEEKLY_ISSUES
    ):
        _back(db, row, "weekly_issues")
        return
    # The last checkpoint before a write. The code that led here is gone and
    # who published is on record, so a lost answer can be read back later.
    row.result = {
        **{key: value for key, value in row.result.items() if key != "grant"},
        "github_id": who.github_id,
        "login": who.login,
        "published_at": now.isoformat(),
        "files_digest": change.get("digest"),
        "blobs": change.get("blobs"),
    }
    row.status = PENDING
    contribution.save(db, row)
    # An attempt, not a publication: success is recorded once it is read back.
    audit(db, row, "pending")
    db.commit()

    def noted(number: int) -> None:
        """Keep where the post is, before it is read back."""
        held = contribution.by_operation(db, request_id)
        if held and held.status == PENDING:
            held.result = {**held.result, "created": number}
            contribution.save(db, held)
        db.commit()

    try:
        opened = github.publish(known, grant, who, request, files, http, noted)
    except github.RefusedError as exc:
        row = contribution.by_operation(db, request_id)
        if row and row.status == PENDING:
            audit(db, row, "refused", reason=exc.reason)
            _back(db, row, exc.reason, exc.steps)
        return
    except (github.UncertainError, ValueError):
        # Something may be public. It is read back from public data and
        # never sent again. Where GitHub named it, the person is shown that.
        return
    row = contribution.by_operation(db, request_id)
    if not row or row.status != PENDING:
        return
    # The files are public now. Only what the approval was signed over stays.
    row.result = {
        **row.result,
        "prepared": _slim(row.result.get("prepared")),
        "verified": True,
        "fork": opened.fork,
    }
    contribution.save(db, row)
    try:
        contribution_status.record(
            db,
            row,
            Upstream(
                opened=opened,
                sequence=1,
                state="opened",
                change=opened.number if request.kind == "pull" else None,
            ),
        )
    except ValueError:
        # Stays unconfirmed until the public data can be read independently.
        db.commit()
